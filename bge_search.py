"""On-demand BGE retrieval. No ML packages are imported by the desktop server."""
from __future__ import annotations

import gc
import json
import math
import os
from pathlib import Path
import platform
import re
import sys
import tempfile

_WINDOW = 480
_STRIDE = 400
_LIMIT = 96
_CANDIDATES = 12
_RESULTS = 5
_ENCODER = "BAAI/bge-m3"
_RERANKER = "BAAI/bge-reranker-v2-m3"
# Use the CPU wheel for torch alone. Resolve the remaining dependencies on PyPI.
_CPU_WHEELS = {
    "win32": ("win_amd64", "a4e06b4f441675d26b462123c8a83e77c55f1ec8ebc081203be2db1ea8054add"),
    "linux": ("manylinux_2_28_x86_64", "7417d8c565f219d3455654cb431c6d892a3eb40246055e14d645422de13b9ea1"),
}
# Pin both models and request only the files needed for CPU inference.
_WEIGHTS = {
    _ENCODER: ("5617a9f61b028005a4858fdac845db406aefb181",
               ("1_Pooling/config.json", "config_sentence_transformers.json",
                "modules.json", "sentence_bert_config.json", "pytorch_model.bin")),
    _RERANKER: ("953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e", ("model.safetensors",)),
}


def _windows(text: str) -> int:
    return 1 + max(0, math.ceil((len(text) - _WINDOW) / _STRIDE))


def _offsets(text: str, query: str, slots: int) -> list[int]:
    total = _windows(text)
    if total <= slots:
        return [i * _STRIDE for i in range(total)]
    # Keep exact matches even very late in large files, leaving space for
    # semantic matches whose wording differs from the query.
    chosen = set()
    folded = text.lower()
    for term in [query.lower(), *re.findall(r"\w{2,}", query.lower())[:8]]:
        hit = folded.find(term)
        if hit >= 0:
            chosen.add(min(total - 1, hit // _STRIDE))
        if len(chosen) >= (slots + 1) // 2:
            break
    remaining = slots - len(chosen)
    for i in range(remaining):
        chosen.add(round((total - 1) * i / max(1, remaining - 1)))
    for index in range(total):
        if len(chosen) >= slots:
            break
        chosen.add(index)
    return [i * _STRIDE for i in sorted(chosen)]


def _prepare(query: str, materials: list[dict]) -> tuple[list[tuple], int]:
    docs = [(str(item["title"])[:180], item["body"]) for item in materials
            if isinstance(item.get("body"), str) and item["body"].strip()]
    if not docs or len(docs) > _LIMIT:
        raise ValueError(f"내용이 있는 자료를 1~{_LIMIT}개 선택하세요.")
    sizes = [_windows(body) for _, body in docs]
    # Split the budget evenly, redistributing unused slots from short documents.
    slots = [0] * len(docs)
    for _ in range(min(sum(sizes), _LIMIT)):
        i = min((j for j in range(len(docs)) if slots[j] < sizes[j]), key=slots.__getitem__)
        slots[i] += 1
    chunks = []
    for (title, body), budget in zip(docs, slots):
        for start in _offsets(body, query, budget):
            piece = body[start:start + _WINDOW]
            if piece.strip():
                chunks.append((title, start, piece))
    if not chunks:
        raise ValueError("검색할 본문이 없습니다. 자료 범위를 좁혀 주세요.")
    return chunks, sum(sizes)


def _snapshot(repo: str) -> str:
    from huggingface_hub import hf_hub_download

    revision, files = _WEIGHTS[repo]
    for name in ("config.json", "tokenizer.json", "tokenizer_config.json",
                 "special_tokens_map.json", "sentencepiece.bpe.model", *files):
        # An exact revision and file name permit a cache hit without a network request.
        path = hf_hub_download(repo_id=repo, filename=name, revision=revision, token=False)
    return str(Path(path).parent)  # The last file is always a top-level weight.


def _rank(query: str, texts: list[str]) -> list[int]:
    from sentence_transformers import SentenceTransformer, CrossEncoder

    opts = dict(device="cpu", trust_remote_code=False, local_files_only=True)
    encoder = SentenceTransformer(_snapshot(_ENCODER), **opts)
    encoder.max_seq_length = 768
    vectors = encoder.encode([query, *texts], batch_size=4, normalize_embeddings=True,
                             show_progress_bar=False)
    # Normalized vectors make the inner product equal to cosine similarity.
    scores = vectors[1:] @ vectors[0]
    picks = sorted(range(len(texts)), key=scores.__getitem__, reverse=True)[:_CANDIDATES]
    del encoder, vectors
    gc.collect()
    reranker = CrossEncoder(_snapshot(_RERANKER), max_length=1024, **opts)
    scores = reranker.predict([(query, texts[i]) for i in picks], batch_size=2,
                              show_progress_bar=False)
    return [picks[i] for i in sorted(range(len(picks)), key=scores.__getitem__,
                                     reverse=True)[:_RESULTS]]


def _run(query: str, texts: list[str]) -> list[int]:
    from shared_tools import _native, _process

    uv = _native("uv")
    if not uv:
        raise RuntimeError("BGE 검색에는 uv가 필요합니다. 설치 후 앱을 다시 여세요.")
    torch = "torch==2.9.1"
    if sys.platform in _CPU_WHEELS and platform.machine().lower() in {"amd64", "x86_64"}:
        tag, digest = _CPU_WHEELS[sys.platform]
        torch = ("torch @ https://download-r2.pytorch.org/whl/cpu/"
                 f"torch-2.9.1%2Bcpu-cp312-cp312-{tag}.whl#sha256={digest}")
    # The isolated child receives document text over stdin only. It loads
    # pinned public weights and never needs a Hugging Face account or API key.
    cmd = [uv, "run", "--no-project", "--no-config", "--isolated", "--python", "3.12",
           "--with", torch,
           "--with", "sentence-transformers==5.1.2", "--with", "transformers==4.57.3",
           "--with", "sentencepiece==0.2.1", "python", "-I", "-B", "-X", "utf8",
           str(Path(__file__).resolve()), "--worker"]
    env = dict(HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
               HF_HUB_DISABLE_PROGRESS_BARS="1", TOKENIZERS_PARALLELISM="false",
               CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS=str(min(os.cpu_count() or 1, 8)))
    payload = json.dumps([query, texts], ensure_ascii=False).encode()
    with tempfile.TemporaryDirectory(prefix="center-bge-") as work:
        with _process(cmd, Path(work), 3600, env, interactive=True) as proc:
            proc.stdin.write(payload)
            proc.stdin.close()
            output = proc.stdout.read(4097)
            if len(output) > 4096:
                raise RuntimeError("BGE 응답 형식을 확인하세요.")
    try:
        indices = json.loads(output)
    except ValueError as exc:
        raise RuntimeError("BGE 검색 순위를 읽을 수 없습니다.") from exc
    if (not isinstance(indices, list) or not 1 <= len(indices) <= _RESULTS
            or any(type(i) is not int or not 0 <= i < len(texts) for i in indices)):
        raise RuntimeError("BGE 검색 순위가 유효하지 않습니다.")
    return indices


def search(query: str, materials: list[dict]) -> str:
    """Find up to five passages, preserving source titles and 1-based positions."""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ValueError("검색어를 1~500자로 입력하세요.")
    query = query.strip()
    chunks, total = _prepare(query, materials)
    results = _run(query, [f"{title}\n{text}" for title, _, text in chunks])
    coverage = f"전체 {total}개 구간 중 {len(chunks)}개 검색"
    if total > len(chunks):
        coverage += " (검색어 일치 위치와 문서 전반에서 표본 추출)"
    sections = [f"BGE-M3 · {coverage} · 상위 {min(_CANDIDATES, len(chunks))}개 재정렬"]
    for rank, index in enumerate(results, 1):
        title, start, text = chunks[index]
        sections.append(f"[{rank}] {title} · {start + 1:,}~{start + len(text):,}번째 문자\n{text.strip()}")
    return "\n\n".join(sections)


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    print(json.dumps(_rank(*json.load(sys.stdin))))
