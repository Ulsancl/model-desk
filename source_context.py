"""읽기 승인된 파일 안에서만 문맥을 구성한다. 원본 스냅샷과 발췌를 분리한다."""
from __future__ import annotations

import ast
import builtins
import posixpath
import re
from pathlib import Path

SYMBOL = re.compile(r"(?<!\w)(?:async\s+)?(?:def|class|function|fn|func|interface|type)\s+([\w$]+)")
LINE = re.compile(r"(?:\bline\s+|:|제\s*)(\d{1,8})(?!\d)|(?<!\d)(\d{1,8})\s*(?:행|번째\s*줄|줄)", re.I)


def related_tests(paths, chosen):
    names = {Path(p).stem.lower() for p in chosen if p in paths}
    return [p for p in sorted(paths) if any(Path(p).stem.lower() in {
        "test_" + n, n + "_test", n + ".test", n + ".spec", "check_" + n
    } for n in names)]


_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*|\brequire\s*\(\s*)['"](\.{1,2}/[\w./-]{1,300})['"]""")
_JS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')
_CODE = _JS + ('.py', '.rs', '.go', '.cpp', '.java')
_CALL = re.compile(r'(?<!\w)([^\W\d]\w{1,79})\s*\(')
_DIRECTORY = re.compile(r'(?<![\w.-])[\w.-]+[/\\]+')


def _python_tree(path, text):
    if path.endswith('.py') and len(text) <= 200000:
        try:
            return ast.parse(text)
        except (SyntaxError, RecursionError, ValueError, OverflowError):
            pass
    return None


def _imports(path, tree):
    """후보 이름만 만든다. import를 실행하거나 실제 경로를 열지 않는다."""
    folder = posixpath.dirname(path)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for item in node.names:
            if isinstance(node, ast.Import):
                module = item.name.replace('.', '/')
                names = [module]
            else:
                module = (node.module or '').replace('.', '/')
                names = [posixpath.join(module, item.name), module]
            if getattr(node, 'level', 0):
                roots = [posixpath.join(folder, '../' * (node.level - 1))]
            else:
                roots = ['', folder, 'src']
            candidates = (posixpath.normpath(posixpath.join(root, name + ext))
                          for name in names if name for root in roots for ext in ('.py', '/__init__.py'))
            yield item.asname or item.name.split('.')[0], item.name.split('.')[-1], candidates


class FileRanking:
    """한 요청에서 읽은 원문과 기존 검색 결과만 이용하는 의존성 후보 지도."""

    def __init__(self, files, question, plan):
        self.paths = set(files)
        self.scores = {}
        self.links = {}
        self.symbols = {}
        self.calls = {}
        self.callers = {}
        self.lines = {}
        folded = question.casefold().replace('\\', '/')
        location = LINE.search(folded)
        self.default_line = int(location[1] or location[2]) if location else None
        # 경로 자체는 위의 folded로 대조하고, 두 검색 슬롯은 파일명과 식별자에 쓴다.
        keywords = _DIRECTORY.sub(' ', question)
        self.terms = re.findall(r'(?<![\w.])[a-zA-Z_][a-zA-Z_0-9]{2,79}', keywords)[:32]
        self.plan_terms = plan.get('search', [])
        self.words = {t.casefold() for t in self.terms + self.plan_terms}
        qualified = {posixpath.basename(path).casefold() for path in files
                     if '/' in path and path.casefold() in folded}
        for path in files:
            name = posixpath.basename(path).casefold()
            exact = path.casefold() in folded and ('/' in path or name not in qualified)
            if exact or (name not in qualified and name in folded):
                # traceback의 절대 경로도 목록 안의 상대 경로로만 연결한다.
                key = path.casefold() if exact else name
                match = re.search(re.escape(key) + r'(?:["\x27]?,?\s*line\s+|:|\s+)(\d{1,8})(?!\d)', folded)
                if match:
                    self.lines[path] = int(match[1])
                self._rank(path, (110 if exact else 95) + (10 if match else 0))
            elif path.endswith(_CODE):
                self._rank(path, 1)
        for path in ('README.md', 'pyproject.toml', 'package.json'):
            self._rank(path, 5)
        # 사용자 지정 경로와 프로젝트 지침 다음으로 검증된 계획의 순서를 지킨다.
        for i, path in enumerate(plan.get('files', [])):
            self._rank(path, 93 - i)
        self._rank('AGENTS.md', 94)

    def _rank(self, path, score):
        if path in self.paths:
            self.scores[path] = max(self.scores.get(path, 0), score)

    def next_file(self, attempted, *, explicit=False):
        minimum = 95 if explicit else 1
        return max((p for p, score in self.scores.items() if p not in attempted and score >= minimum),
                   key=self.scores.get, default=None)

    def _link(self, path, target, label, score):
        if target != path and target in self.paths:
            self._rank(target, score)
            if score > self.links.get((path, target), (0,))[0]:
                self.links[path, target] = (score, label)

    def observe(self, path, body):
        for test in related_tests(self.paths, [path]):
            self._link(path, test, '관련 시험', 74)
        tree = _python_tree(path, body)
        line = self.lines.get(path) if self.lines else self.default_line
        aliases = {}
        if tree is not None:
            self.symbols[path] = _symbols(tree)
            for index, (alias, original, candidates) in enumerate(_imports(path, tree)):
                if index == 128:
                    break
                target = next((p for p in candidates if p in self.paths), None)
                if target:
                    self._link(path, target, 'import', 50)
                    aliases[alias] = (target, original)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = getattr(func, 'id', None) or getattr(func, 'attr', '')
                owner = getattr(getattr(func, 'value', None), 'id', name)
                hot = line is not None and node.lineno <= line <= node.end_lineno
                if owner in aliases:
                    target, original = aliases[owner]
                    if isinstance(func, ast.Name):
                        name = original
                    self._link(path, target, '호출 후보 ' + name[:80], 87 if hot else 65)
                self._call(path, name, hot)
        else:
            if path.endswith(_JS):
                for match in _JS_IMPORT.finditer(body[:64000]):
                    stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), match[1]))
                    for ext in ('', *_JS, '/index.ts', '/index.js'):
                        if stem + ext in self.paths:
                            self._link(path, stem + ext, 'import', 78)
                            break
            if line and path.endswith(_CODE):
                lines = body.splitlines()
                if 1 <= line <= len(lines):
                    for name in _CALL.findall(lines[line-1][:4000]):
                        self._call(path, name, True)

    def _call(self, path, name, hot):
        if not 2 <= len(name) <= 80 or name in vars(builtins):
            return
        if name in self.calls or len(self.calls) < (128 if hot else 64):
            self.calls[name] = max(self.calls.get(name, 0), 3 if hot else 2 if name.casefold() in self.words else 1)
            self.callers.setdefault(name, set()).add(path)

    def search_terms(self):
        calls = sorted(self.calls, key=self.calls.get, reverse=True)
        hot = [name for name in calls if self.calls[name] >= 2]
        terms = [s for s in self.terms if s.lower() not in {'line', 'file', 'traceback', 'error'}]
        return list(dict.fromkeys([*hot, *self.plan_terms, *terms[:1], *calls, *terms]))[:2]

    def search_hits(self, term, results):
        # 검색기의 기존 상한(100행)을 지키며 앞쪽의 단순 언급보다 실제 정의를 우선한다.
        rows = []
        for row in results.splitlines()[:100]:
            parts = row.split(':', 2)
            if len(parts) != 3 or parts[0] not in self.paths or not parts[1].isdigit():
                continue
            path, _, text = parts
            rows.append(row)
            definition = SYMBOL.search(text[:400])
            if definition and definition[1].casefold() == term.casefold():
                self._rank(path, 85)
                for caller in sorted(self.callers.get(term, ())):
                    self._link(caller, path, '호출 후보 ' + term, 85)
            elif term in _CALL.findall(text[:400]):
                test = re.search(r'(^|/)(tests?/|test_)|[._](test|spec)\.', path)
                self._rank(path, 70 if test else 58)
            else:
                # 테스트 경로라도 주석이나 문자열에 언급만 되면 일반 검색 결과와 같다.
                self._rank(path, 25)
        return '\n'.join(rows)[:8000] or '검색 결과가 없습니다.'

    def describe(self, used):
        rows = [f'{p} → {q} ({label})' for (p, q), (_, label) in
                sorted(self.links.items(), key=lambda row: -row[1][0]) if p in used and q in used]
        return '\n'.join(rows[:24])[:3000]


def excerpt(body, question, limit=32000, terms=()):
    """Keep exact source lines around traceback locations, definitions, calls and file ends."""
    if limit <= 0:
        return ''
    if len(body) <= limit:
        return body
    lines = body.splitlines(keepends=True)
    count = len(lines)
    words = set(re.findall(r"[A-Za-z_]\w{2,}", _DIRECTORY.sub(' ', question.casefold()))[:32])
    words.update(t.casefold() for t in terms[:8] if t)
    cues = {}
    for match in LINE.finditer(question):
        number = match[1] or match[2]
        if 1 <= int(number) <= count:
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
    tree = _python_tree(path, text)
    return _symbols(tree) if tree is not None else []


def _symbols(tree):
    result = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            calls = sorted({getattr(n.func, "id", None) or getattr(n.func, "attr", "")
                            for n in ast.walk(node) if isinstance(n, ast.Call)} - {""})
            result.append(f"{node.name}@{node.lineno} → {', '.join(calls[:6]) or '호출 없음'}")
            if len(result) >= 20:
                break
    return result
