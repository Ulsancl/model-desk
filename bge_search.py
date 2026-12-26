"""On-demand BGE retrieval. No ML packages are imported by the desktop server."""
from __future__ import annotations

from collections import Counter
import gc
import unicodedata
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


# Preserve ASCII identifiers, including punctuation and leading zeroes. No
# external tokenizer or model download is needed to index the whole document.
_ASCII_WORD = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*")
_WORDS = re.compile(_ASCII_WORD.pattern + r"|[가-힣]+")
_NEIGHBOR = re.compile(r"[a-z0-9][-_.]?\Z")
_PARTICLE = re.compile(
    r"(?<=[가-힣]{2})(?:으로부터|에서는|에서도|에서만|으로는|으로도|에게는|까지는|부터는|"
    r"에는|에도|와는|과는|만을|만은|에서|으로|까지|부터|에게|보다|처럼|은|는|이|가|을|를|와|과|의|에|도|만)$"
)
_STOP = frozenset("알려줘 알려주세요 무엇 무엇인가요 어떤 대해 대한 있나요 어떻게 질문 확인 the for and".split())
_ALIASES = {
    "보증": ("품질보증", "무상보증", "무상수리", "워런티", "warranty"),
    "기간": ("기한", "기간은", "유효기간"),
    "배송비": ("운임", "운송료", "배달료", "배송료", "택배비"),
    "반품": ("반송",), "가격": ("금액", "판매가"), "연락처": ("전화번호",),
    "규격": ("사양", "스펙"), "수량": ("개수",),
}
_CANONICAL = {word: key for key, words in _ALIASES.items() for word in words}
_PHRASES = re.compile(r"무상\s*수리|품질\s*보증|배송\s*비|전화\s*번호|유효\s*기간")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _crossing_length(neighbor, folded):
    # 구분자로 끝난 이웃은 다음 글자가 영숫자일 때만 같은 토큰이다.
    prefix = neighbor[0]
    return max(0, _ASCII_WORD.match(prefix + folded).end() - len(prefix))


def passage_text(body: str, start: int, width: int = _WINDOW) -> str:
    """색인·후보 선별용 본문. 양쪽에서 잘린 영숫자 토큰은 제외한다."""
    end = start + width
    piece = body[start:end]
    # AB-12|3, AB-12|-3, AB-12-|3 모두 검출한다. 오른쪽은 역순으로
    # 검사해 긴 토큰에서도 선형 시간을 유지한다. 인용에는 원문을 사용한다.
    left = _NEIGHBOR.search(_fold(body[max(0, start - 2):start]))
    right = _NEIGHBOR.search(_fold(body[end:end + 2])[::-1])
    if not left and not right:
        return piece
    folded = _fold(piece)
    first = _crossing_length(left, folded) if left else 0
    last = _crossing_length(right, folded[::-1]) if right else 0
    return folded[first:len(folded) - last]


def features(text: str, *, spacing=False) -> Counter:
    """Normalized sparse vector, with low-weight Korean spacing features."""
    folded = _fold(text)
    folded = _PHRASES.sub(lambda m: "".join(m[0].split()), folded)
    folded = re.sub(r"(무상수리|품질보증|보증|워런티)(기간|기한)", r"\1 \2", folded)
    counts = Counter()
    previous = None
    for match in _WORDS.finditer(folded):
        raw = match[0]
        # '판매가'의 '가'는 조사로 떼지 않는다. '판매가는'은 조사 제거 후 매핑한다.
        word = raw
        if not raw.isascii() and raw not in _CANONICAL and raw not in _ALIASES:
            word = _PARTICLE.sub("", raw)
        if word in _STOP or (len(word) > 128 and (not spacing or word.isascii())):
            previous = None
            continue
        word = _CANONICAL.get(word, word)
        if len(word) <= 128:
            counts[word] += 1
        if word.isascii():
            previous = None
            continue
        # 띄어쓰기만 다른 한글 복합어의 경계도 낮은 가중치로 비교한다.
        # 식별자, 구두점과 줄바꿈을 건너뛰어 단어를 합치지 않는다.
        if spacing and previous and re.fullmatch(r"[ \t]+", folded[previous[1]:match.start()]):
            counts["~" + previous[0] + word[0]] += 1
        previous = (word[-1], match.end()) if raw == word else None
        counts.update("~" + word[i:i+2] for i in range(len(word) - 1))
    return counts


def identifiers(terms):
    # Never stem or fuzz a product code, even when followed by a Korean particle.
    return {t for t in terms if re.search("[a-z]", t) and re.search("[0-9]", t)}


def passage_features(text):
    """한 글자 부분 검색용 보조 키는 자료 색인에만 추가한다."""
    counts = features(text, spacing=True)
    # 동의어·조사 처리 전 원문에서만 추출한다. '금액'의 대표어는 '가격'이지만
    # 한 글자 검색에서는 '금'과 '액'만 일치해야 한다.
    counts.update("~" + c for c in set(_fold(text)) if "가" <= c <= "힣")
    return counts


def query_terms(query):
    terms = features(passage_text(query, 0, 2048), spacing=True)
    anchors = [t for t in terms if not t.startswith("~")]
    if len(anchors) == 1 and re.fullmatch(r"[가-힣]", anchors[0]):
        terms["~" + anchors[0]] = 1
    return terms


def fallback_terms(terms):
    # '가을' 같은 명사를 먼저 그대로 찾는다. '값을', '차는'처럼 조사가
    # 붙었을 수 있는 단독 표현만 원형이 없을 때 한 글자로 다시 검색한다.
    anchors = [t for t in terms if not t.startswith("~")]
    if len(anchors) == 1 and re.fullmatch(r"[가-힣][은는을를]", anchors[0]):
        return query_terms(anchors[0][0])
    return Counter()


def lexical_scores(query, rows, *, corpus=None):
    """BM25 plus sparse cosine rank fusion. Rows supply counts for each passage."""
    terms = query_terms(query)
    if not terms:
        return {}
    fallback = fallback_terms(terms)
    candidates = terms.keys() | fallback.keys()
    stats, df = [], Counter()
    for i, counts in enumerate(rows):
        common = {t: counts[t] for t in candidates & counts.keys()}
        size = sum(counts.values())
        stats.append((i, size, common, math.sqrt(sum(v*v for v in counts.values()))))
        df.update(common.keys())
    if not stats:
        return {}
    if fallback and not terms.keys() & df.keys():
        terms = fallback
    codes = identifiers(terms)
    # 후보를 좁혀도 BM25의 문서 수와 평균 길이는 선택한 전체 자료 기준이다.
    n, total = corpus or (len(stats), sum(s for _, s, _, _ in stats))
    avg = max(1, total / n)
    idf = {t: math.log1p((n - f + .5) / (f + .5)) for t, f in df.items()}
    norm = math.sqrt(sum(v*v for v in terms.values()))
    scored = {}
    query_grams = {t for t in terms if t.startswith("~")}
    # '울산 공장'과 '울산공장'은 모든 두 글자 쌍이 같다. '부산 공장'처럼
    # 마지막 단어만 정확히 맞는 후보보다 전체가 맞는 구간을 우선한다.
    prefer_complete = len(query_grams) >= 2 and not codes
    for i, size, common, length in stats:
        if fallback:
            common = {t: f for t, f in common.items() if t in terms}
        if not common or (codes and not codes.intersection(common)):
            continue
        anchors = [t for t in common if not t.startswith("~")]
        grams = [t for t in common if t.startswith("~")]
        if not anchors and len(grams) < min(2, len(query_grams)):
            continue
        weights = {t: .25 if t.startswith("~") else 3 if t in codes else 1 for t in common}
        bm25 = sum(weights[t] * idf[t] * f * 2.2 / (f + 1.2 * (.25 + .75 * size / avg))
                   for t, f in common.items())
        cosine = sum(terms[t] * f for t, f in common.items()) / (norm * length)
        complete = prefer_complete and len(grams) == len(query_grams)
        scored[i] = (bm25, cosine, sorted(anchors or grams), complete)
    ranks = fuse(sorted(scored, key=lambda i: (not scored[i][3], -scored[i][0])),
                 sorted(scored, key=lambda i: (not scored[i][3], -scored[i][1])))
    return {i: (ranks[i], scored[i][2]) for i in sorted(ranks, key=ranks.get, reverse=True)}


def fuse(*rankings):
    scores = Counter()
    for order in rankings:
        for rank, index in enumerate(order, 1):
            scores[index] += 1 / (60 + rank)
    return scores


def _offsets(text: str, query: str, slots: int) -> list[int]:
    total = _windows(text)
    if total <= slots:
        return [i * _STRIDE for i in range(total)]
    # Score all windows before imposing the relatively expensive dense budget.
    # Keep the short-lived cache local to this document, never across users.
    cache = {}
    def rows():
        for start in range(0, total * _STRIDE, _STRIDE):
            piece = passage_text(text, start)
            if piece not in cache:
                if len(cache) == 128:
                    cache.clear()
                cache[piece] = passage_features(piece)
            yield cache[piece]
    scores = lexical_scores(query, rows())
    chosen = set(list(scores)[:slots])
    remaining = slots - len(chosen)
    for i in range(remaining):
        chosen.add(round((total - 1) * i / max(1, remaining - 1)))
    for index in range(total):
        if len(chosen) >= slots:
            break
        chosen.add(index)
    return [i * _STRIDE for i in sorted(chosen)]


def _prepare(query: str, materials: list[dict], *, codes=None) -> tuple[list[tuple], int]:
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
            if codes and not codes.intersection(features(passage_text(body, start))):
                continue
            piece = body[start:start + _WINDOW]
            if piece.strip():
                chunks.append((title, start, piece))
    if not chunks and not codes:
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
    dense = sorted(range(len(texts)), key=scores.__getitem__, reverse=True)
    lexical = lexical_scores(query, map(passage_features, texts))
    picks = fuse(dense, lexical).most_common(_CANDIDATES)
    picks = [i for i, _ in picks]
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
    codes = identifiers(features(query))
    chunks, total = _prepare(query, materials, codes=codes)
    if not chunks:
        return "원문에서 일치하는 식별자를 찾지 못했습니다."
    results = _run(query, [f"{title}\n{text}" for title, _, text in chunks])
    coverage = f"전체 {total}개 구간 중 {len(chunks)}개 검색"
    if total > len(chunks):
        coverage += " (전 구간 어휘 검색 후 상위 후보와 보완 표본 추출)"
    sections = [f"BGE-M3 · {coverage} · 상위 {min(_CANDIDATES, len(chunks))}개 재정렬"]
    for rank, index in enumerate(results, 1):
        title, start, text = chunks[index]
        sections.append(f"[{rank}] {title} · {start + 1:,}~{start + len(text):,}번째 문자\n{text.strip()}")
    return "\n\n".join(sections)


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    print(json.dumps(_rank(*json.load(sys.stdin))))
