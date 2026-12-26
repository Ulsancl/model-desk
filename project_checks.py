"""Compare fixed test commands and source fingerprints. Never execute test output."""
from __future__ import annotations

from collections import defaultdict
import re


def file_changes(old, new):
    """Report only exact, unique content moves. Ambiguous copies stay add/remove pairs."""
    added, removed = set(new) - set(old), set(old) - set(new)
    a, b = defaultdict(list), defaultdict(list)
    for name in added:
        a[new[name]].append(name)
    for name in removed:
        b[old[name]].append(name)
    moves = []
    for key in a.keys() & b.keys():
        if len(a[key]) == len(b[key]) == 1:
            src, dst = b[key][0], a[key][0]
            added.remove(dst)
            removed.remove(src)
            moves.append({"from": src, "to": dst})
    return dict(added=sorted(added), deleted=sorted(removed),
                modified=sorted(name for name in set(old) & set(new) if old[name] != new[name]),
                renamed=sorted(moves, key=lambda row: row["from"]))


def classify(result, kind):
    text = result["text"]
    passed, failed, skipped = set(), set(), set()
    problem = ""
    for needle, code in (("시간 제한", "timeout"), ("128 KiB", "output_limit"),
                         ("인증 정보", "redacted"), ("pytest가 설치", "missing_runner"),
                         ("테스트를 찾지 못", "no_tests"), ("검사할 Python 파일", "no_tests"),
                         ("ModuleNotFoundError:", "missing_dependency"),
                         ("ImportError:", "import_error"), ("SyntaxError:", "syntax_error"),
                         ("IndentationError:", "syntax_error")):
        if needle in text:
            problem = code
            break
    for line in text.splitlines():
        if len(line) > 700:
            continue
        if kind == "unittest":
            match = re.match(r"^(\S+) \(([^)]+)\)(?:.*?) \.\.\. (ok|FAIL|ERROR|skipped\b.*|expected failure|unexpected success)$", line)
            if match:
                name, test, outcome = match.groups()
                ident = test if test.endswith("." + name) else test + "." + name
                if outcome == "ok":
                    passed.add(ident)
                elif outcome in ("FAIL", "ERROR", "unexpected success"):
                    failed.add(ident)
                else:
                    skipped.add(ident)
            else:
                # Setup, teardown and subtest failures need not appear in the progress line.
                item = re.match(r"^(?:FAIL|ERROR): (\S+) \(([^)]+)\)", line)
                if item:
                    name, test = item.groups()
                    failed.add(test if test.endswith("." + name) else test + "." + name)
        elif kind == "pytest":
            item = re.match(r"^(?:FAILED|ERROR) (.+?)(?: - |$)", line)
            if item:
                failed.add(item[1])
        elif kind == "node":
            item = re.match(r"^\s*(ok \d+ - |not ok \d+ - |✔ |✖ )(.+?)(?: \([\d.]+ms\))?$", line)
            if item and not item[2].startswith(("failing tests", "test failed")):
                label = re.split(r"\s+# (?:SKIP|TODO)", item[2], maxsplit=1)[0]
                if label != item[2]:
                    skipped.add(label)
                elif item[1].startswith(("not ok", "✖")):
                    failed.add(label)
                else:
                    passed.add(label)
        elif kind == "syntax" and not result["ok"]:
            item = re.search(r'File "([^"]+\.pyi?)", line [0-9]+', line)
            if item:
                failed.add(item[1])
    if not result["ok"] and not problem:
        problem = "test_failure" if failed else "unclassified"
    return dict(ok=result["ok"], reason=problem if not result["ok"] else "",
                failed=sorted(failed), passed=sorted(passed - failed - skipped), skipped=sorted(skipped))


def differences(before, after, kind):
    old = set(before["failed"])
    now = set(after["failed"])
    clean = set(after["passed"])
    if kind == "syntax" and after["ok"]:
        clean |= old
    confirmed = (old - now) & clean
    before_known = before["ok"] or (bool(before["failed"]) and before["reason"] == "test_failure")
    new = now - old if before_known else (now - old) & set(before["passed"])
    return dict(existing=sorted(old & now), new=sorted(new), resolved=sorted(confirmed),
                unconfirmed=sorted((old ^ now) - confirmed - new),
                lost=sorted(set(before["passed"]) - now - clean))


def report(kind, baseline, candidate, changes, side_effects, excluded):
    before, after = classify(baseline, kind), classify(candidate, kind)
    diff = differences(before, after, kind)
    labels = {"timeout": "시간 초과", "output_limit": "출력 한도 초과", "redacted": "민감한 출력 제외",
              "missing_runner": "검사기 없음", "no_tests": "검사 대상 없음",
              "missing_dependency": "의존성 누락", "import_error": "모듈 로드 오류",
              "syntax_error": "구문 오류", "test_failure": "테스트 실패", "unclassified": "원인 미분류"}
    def title(r):
        return "통과" if r["ok"] else labels[r["reason"]]

    conclusive = before["ok"] or bool(before["failed"])
    lines = [f"기준본 {title(before)} · 수정안 {title(after)}",
             "허용된 텍스트 파일의 임시 복사본에서 같은 검사를 실행했습니다."]
    for key, label in (("existing", "기존 실패"), ("new", "새 실패"), ("resolved", "통과로 전환"),
                       ("unconfirmed", "대조 불가"), ("lost", "이전 통과 후 미확인")):
        names = diff[key]
        if names:
            lines.append(f"{label} {len(names)}건 · " + ", ".join(names[:12]))
    if excluded:
        lines.append("비공개·바이너리 또는 확인할 수 없는 파일은 복사하지 않았습니다.")
    if not conclusive:
        lines.append("기준 검사가 끝나지 않았거나 실패 항목을 식별할 수 없어 회귀 여부를 확정하지 못했습니다.")
    for label, paths in [("제안", changes), ("기준 검사", side_effects["baseline"]),
                         ("수정안 검사", side_effects["candidate"])]:
        for key, tag in (("added", "생성"), ("modified", "수정"), ("renamed", "이름 변경"), ("deleted", "삭제")):
            items = paths[key]
            if items:
                rendered = [f"{x['from']} → {x['to']}" if key == "renamed" else x for x in items[:8]]
                lines.append(f"{label} {tag} {len(items)}건 · " + ", ".join(rendered))
    if not candidate["ok"]:
        lines.extend(["", "수정안 검사 출력", candidate["text"][:12000]])
    return dict(ok=bool(conclusive and after["ok"] and not diff["lost"] and not diff["unconfirmed"]),
                text="\n".join(lines), baseline=before, candidate=after, failures=diff,
                changes=changes, side_effects=side_effects, excluded=excluded)
