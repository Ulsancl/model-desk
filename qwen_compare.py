"""Opt-in, loopback-only Qwen4 comparison using local QA files, with no chat persistence."""
import argparse
import hashlib
import json
from pathlib import Path
import time

from model_hosts import Hosts
from qwen_profiles import ADAPTERS, normalize_profile


def load_cases(source):
    if source.stat().st_size > 8 * 1024**2:
        raise ValueError("평가 파일이 8 MiB를 넘습니다.")
    cases = [json.loads(row) for row in source.read_text(encoding="utf-8-sig").splitlines() if row.strip()]
    if not 1 <= len(cases) <= 20:
        raise ValueError("1~20개 문항을 선택하세요.")
    for c in cases:
        if (not isinstance(c, dict) or any(not isinstance(c.get(k), str) or not c[k].strip()
                                          for k in ("question", "answer", "qa_id"))
                or not isinstance(c.get("context", ""), str) or len(c["qa_id"]) > 80):
            raise ValueError("평가 문항 형식을 확인하세요.")
    if len({c["qa_id"] for c in cases}) != len(cases):
        raise ValueError("중복 문항 ID입니다.")
    return cases


def compare(hosts, cases, *, effort="high", sampling="stock", budget=-1, limit=0):
    available = {r["adapter"] for r in hosts.qwen_adapters()["registered"] if r["verified"]}
    for name in ("stock", *ADAPTERS):
        profile = normalize_profile(dict(adapter=name, sampling=sampling, budget=budget))
        for c in cases:
            record = dict(qa_id=c["qa_id"], profile=profile, effort=effort, max_tokens=limit)
            if name != "stock" and name not in available:
                yield dict(record, status="unavailable")
                continue
            prompt = c.get("context", "") + "\n\n" + c["question"]
            start = time.monotonic()
            try:
                reply = hosts.chat("qwen", [{"role": "user", "content": prompt}], effort, limit,
                                   qwen_profile=profile)
                result = reply["text"].strip()
                record.update(status="ok", match=result == c["answer"].strip(),
                              selection=reply["qwen_adapter"], lines=len(result.splitlines()),
                              output_sha256=hashlib.sha256(result.encode()).hexdigest())
                for key in ("prompt", "completion", "cached_tokens", "draft_tokens", "accepted_tokens"):
                    if type(reply.get(key)) is int:
                        record[key] = reply[key]
            except (RuntimeError, ValueError) as exc:
                # Do not persist server messages, which can echo prompts or identifiers.
                record.update(status="error", error=type(exc).__name__)
            yield dict(record, seconds=round(time.monotonic() - start, 4))


def main():
    p = argparse.ArgumentParser(description="실행 중인 로컬 Qwen4에서 원본과 등록된 어댑터를 순차 비교합니다.")
    p.add_argument("source", type=Path, help="qa_id, context, question, answer를 포함한 JSONL")
    p.add_argument("output", type=Path, help="새 측정 JSONL 파일")
    p.add_argument("--effort", choices=("off", "low", "high", "xhigh"), default="high")
    p.add_argument("--sampling", choices=("stock", "experimental"), default="stock")
    p.add_argument("--budget", type=int, default=-1)
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    if not 0 <= args.limit <= 1048576 or (args.limit and args.budget >= args.limit):
        p.error("출력 한도는 0~1048576이고 추론 예산보다 커야 합니다. 0은 별도 제한 없음입니다.")
    normalize_profile({"budget": args.budget})
    cases = load_cases(args.source)
    hosts = Hosts()
    hosts.qwen_adapters()
    digest = hashlib.sha256(args.source.read_bytes()).hexdigest()
    with args.output.open("x", encoding="utf-8") as f:
        for row in compare(hosts, cases, effort=args.effort, sampling=args.sampling,
                           budget=args.budget, limit=args.limit):
            print(json.dumps(dict(row, source_sha256=digest), ensure_ascii=False), file=f, flush=True)


if __name__ == "__main__":
    main()
