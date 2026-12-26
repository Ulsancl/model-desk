"""읽기 승인된 파일 안에서만 문맥을 구성한다. 원본 스냅샷과 발췌를 분리한다."""
from __future__ import annotations

import ast
import re
from pathlib import Path

SYMBOL = re.compile(r"(?<!\w)(?:async\s+)?(?:def|class|function|fn|func|interface|type)\s+([\w$]+)")
LINE = re.compile(r"(?:\bline\s+|:(?=\d)|제\s*)(\d+)|(\d+)\s*(?:행|번째\s*줄|줄)", re.I)


def related_tests(paths, chosen):
    names = {Path(p).stem.lower() for p in chosen if p in paths}
    return [p for p in sorted(paths) if any(Path(p).stem.lower() in {
        "test_" + n, n + "_test", n + ".test", n + ".spec", "check_" + n
    } for n in names)]


def excerpt(body, question, limit=32000, terms=()):
    """Keep exact source lines around traceback locations, definitions, calls and file ends."""
    if limit <= 0:
        return ''
    if len(body) <= limit:
        return body
    lines = body.splitlines(keepends=True)
    count = len(lines)
    words = set(re.findall(r"[A-Za-z_]\w{2,}", question.casefold())[:32])
    words.update(t.casefold() for t in terms[:8] if t)
    cues = {}
    for match in LINE.finditer(question):
        number = match[1] or match[2]
        if len(number) < 9 and 1 <= int(number) <= count:
            cues[int(number)-1] = 9
            if len(cues) >= max(1, limit // 64):
                break
    definitions, matches, others = [], [], []
    # Repeated identifiers must not unbound runtime or build a giant regex.
    pattern = re.compile(r"(?<!\w)(?:"+"|".join(re.escape(w[:80]) for w in sorted(words))+r")(?!\w)", re.I) if words else None
    for i, line in enumerate(lines):
        symbol = SYMBOL.search(line[:400])
        if symbol and symbol[1].casefold() in words and len(definitions) < 50:
            definitions.append((i, 12))
        elif pattern and len(matches) < 100 and pattern.search(line[:4000]):
            matches.append((i, 5))
        elif symbol and len(others) < 100:
            others.append((i, 2))
    # 지정 행과 정의, 파일 양 끝은 주변 행보다 먼저 확보한다.
    anchors = {}
    if cues:
        anchors[next(iter(cues))] = 9
    anchors.update(definitions[:1])
    anchors.setdefault(count-1, 7)
    anchors.setdefault(0, 5)
    anchors.update(cues)
    anchors.update(definitions)
    chunks = {}
    remaining = limit

    def heading(k):
        return f"\n[발췌 · {k+1}행부터]\n"

    def include(k, allowance):
        nonlocal remaining
        if not 0 <= k < count or k in chunks:
            return
        # 연속 구간을 합치면 바로 다음 행에 배정한 머리말이 필요 없어진다.
        overhead = 0 if k-1 in chunks else len(heading(k))
        if k+1 in chunks:
            overhead -= len(heading(k+1))
        size = min(allowance, remaining) - overhead
        line = lines[k]
        if len(line) > size:
            if size < 8:
                return
            head = (size-3)//2
            line = line[:head] + " … " + line[-(size-3-head):]
        chunks[k] = line
        remaining -= len(line) + overhead

    max_line = max(64, limit//6)
    reserved = min(len(anchors), max(4, limit//64))
    share = min(max_line, limit//reserved)
    for k in anchors:
        include(k, share)
    for group in (anchors.items(), matches, others):
        for distance in range(1 + max((span for _, span in group), default=0)):
            if remaining < 8:
                break
            for i, span in group:
                if distance <= span:
                    include(i+distance, max_line)
                    if distance:
                        include(i-distance, max_line)
    evidence = []
    last = -2
    for k in sorted(chunks):
        if k != last + 1:
            evidence.append(heading(k))
        evidence.append(chunks[k])
        last = k
    return "".join(evidence)


def symbols(path, text):
    """Read-only Python definition/call map. Syntax errors do not block context selection."""
    if not path.endswith(".py") or len(text) > 200000:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, RecursionError, ValueError):
        return []
    result = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            calls = sorted({getattr(n.func, "id", None) or getattr(n.func, "attr", "")
                            for n in ast.walk(node) if isinstance(n, ast.Call)} - {""})
            result.append(f"{node.name}@{node.lineno} → {', '.join(calls[:6]) or '호출 없음'}")
            if len(result) >= 20:
                break
    return result
