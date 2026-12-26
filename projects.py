"""Bounded project reads and user-reviewed local edits. No model-supplied commands."""
from __future__ import annotations

from contextlib import closing
from difflib import unified_diff
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time

from shared_tools import _kill


_APP = Path(__file__).resolve().parent
_MAX_FILE = 1024 * 1024
_MAX_PLAN = 4 * _MAX_FILE
_MAX_TEST_OUTPUT = 128 * 1024
_TEST_SECONDS = 120
_PRIVATE = {
    ".git", ".svn", ".hg", ".ssh", ".gnupg", ".aws", ".azure", ".docker", ".kube",
    ".config", ".npmrc", ".netrc", ".pypirc", ".keychain",
}
_SKIP = {
    ".venv", "venv",
    "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".next", ".cache",
    "dist", "build", "target", "vendor", "coverage", ".idea", ".vscode",
}
_TEXT = set("""
.py .pyi .js .jsx .ts .tsx .mjs .cjs .html .htm .css .scss .sass .vue .svelte .astro
.c .h .cc .cpp .cxx .hh .hpp .cs .java .go .rs .rb .php .kt .swift .dart .scala .lua
.sh .ps1 .bat .cmd .sql .md .mdx .txt .rst .json .jsonl .yaml .yml .toml .xml .ini
.cfg .csv .tsv .gradle .proto .cmake .r .jl .zig .ex .exs .fs .fsx .tsx .ipynb
""".split())
_NAMES = {"makefile", "dockerfile", "readme", "license", "gemfile", "rakefile", "procfile"}
_SECRET_NAME = re.compile(r"(?:^|[-_. ])(?:secrets?|credentials?|tokens?|passwords?|"
                          r"(?:private|api|access)[-_ ]?keys?|id_rsa|id_ed25519)(?:$|[-_. ])", re.I)
_SECRET = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|sk-)[\w-]{16,}|"
    r"\b(?:authorization|api[_-]?key|(?:access[_-]?)?token|password|client_secret)"
    r"""["']?\s*[:=]\s*["']?(?:bearer\s+)?[\w./+=-]{10,}""", re.I)
_DEVICE = re.compile(r"^(?:aux|con|conin\$|conout\$|prn|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.I)
_BAD = re.compile(r'[<>:"|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]')


def _private(part):
    lower = part.casefold()
    return (lower in _PRIVATE or lower.startswith(".env") or lower.endswith(".env")
            or bool(_SECRET_NAME.search(lower)))


def _link(st):
    if stat.S_ISLNK(st.st_mode):
        return True
    # OneDrive placeholders can also have FILE_ATTRIBUTE_REPARSE_POINT.
    # Only reject redirects (name surrogates), including junctions.
    if getattr(st, "st_file_attributes", 0) & 0x400:
        tag = getattr(st, "st_reparse_tag", 0)
        return not tag or bool(tag & 0x20000000)
    return False


def _folder(folder):
    if (not isinstance(folder, (str, Path)) or not str(folder).strip()
            or str(folder).replace("\\", "/").startswith("//")
            or re.search(r"[\x00-\x1f]", str(folder))):
        raise ValueError("로컬 프로젝트 폴더의 절대 경로를 입력하세요.")
    root = Path(folder)
    if not root.is_absolute() or root == root.parent or ".." in root.parts:
        raise ValueError("드라이브 루트 대신 프로젝트 폴더의 절대 경로를 지정하세요.")
    for path in [*reversed(root.parents), root]:
        if path.name and _private(path.name):
            raise ValueError("비공개 폴더나 의존성 폴더는 선택할 수 없습니다.")
        try:
            st = path.lstat()
        except OSError as exc:
            raise ValueError("프로젝트 폴더를 찾을 수 없습니다.") from exc
        if _link(st) or not stat.S_ISDIR(st.st_mode):
            raise ValueError("바로가기, 심볼릭 링크, 정션은 사용할 수 없습니다.")
    resolved = root.resolve(strict=True)
    if resolved == Path.home().resolve() or any(_private(p) for p in resolved.parts):
        raise ValueError("개인 홈이나 비공개 폴더 대신 개별 프로젝트를 선택하세요.")
    return resolved


def _relative(rel):
    if not isinstance(rel, str) or not rel or len(rel) > 512:
        raise ValueError("파일의 프로젝트 상대 경로를 입력하세요.")
    parts = rel.replace("\\", "/").split("/")
    if len(parts) > 32 or any(not p or p in (".", "..") or p.endswith((" ", "."))
                              or _BAD.search(p) or _DEVICE.match(p) or _private(p) or p.casefold() in _SKIP
                              for p in parts):
        raise ValueError("프로젝트 밖의 경로나 비공개 파일은 사용할 수 없습니다.")
    name = parts[-1].casefold()
    if Path(name).suffix not in _TEXT and name not in _NAMES:
        raise ValueError("지원되는 텍스트 소스 파일을 선택하세요.")
    return "/".join(parts)


def _target(root, rel):
    """Recheck each existing component, including dangling links and junctions."""
    path = root
    if _link(root.lstat()):
        raise ValueError("프로젝트 경로가 변경되었습니다.")
    for name in _relative(rel).split("/"):
        path /= name
        try:
            st = path.lstat()
        except FileNotFoundError:
            continue
        if _link(st) or (stat.S_ISREG(st.st_mode) and st.st_nlink != 1):
            raise ValueError("링크된 파일이나 디렉터리는 사용할 수 없습니다.")
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or resolved != path:
        raise ValueError("프로젝트 경계를 벗어난 경로입니다.")
    return path


def _content(root, rel):
    path = _target(root, rel)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_FILE:
        raise ValueError("파일은 1 MiB 이하인 일반 텍스트 파일이어야 합니다.")
    with path.open("rb") as fp:
        opened = os.fstat(fp.fileno())
        if opened.st_nlink != 1 or not os.path.samestat(st, opened):
            raise ValueError("파일이 변경되었습니다. 다시 읽어 주세요.")
        data = fp.read(_MAX_FILE + 1)
    _text(data)
    return data


def _text(data):
    if data is None:
        raise ValueError("프로젝트에서 파일을 찾을 수 없습니다.")
    if len(data) > _MAX_FILE or b"\0" in data:
        raise ValueError("1 MiB 이하의 UTF-8 텍스트만 사용할 수 있습니다.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("UTF-8 텍스트로 저장한 파일만 지원합니다.") from exc
    if _SECRET.search(text):
        raise ValueError("인증 정보로 보이는 내용이 있어 제외했습니다.")
    return text


def _walk(root, protected, *, complete=False):
    pending, seen = [root], 0
    while pending and seen < 12000:
        current = pending.pop()
        try:
            if (any(current.is_relative_to(p) for p in protected)
                    or _link(current.lstat()) or not current.resolve().is_relative_to(root)):
                continue
            with os.scandir(current) as entries:
                for entry in entries:
                    seen += 1
                    if seen > 12000:
                        if complete:
                            raise ValueError("프로젝트 항목이 12,000개를 초과해 대조할 수 없습니다.")
                        return
                    if _private(entry.name) or entry.name.casefold() in _SKIP:
                        continue
                    try:
                        # Windows DirEntry caches zero for st_nlink, even for ordinary files.
                        # Query the path without following links before filtering hard links.
                        st = (os.lstat(entry.path) if os.name == "nt"
                              else entry.stat(follow_symlinks=False))
                        if _link(st):
                            continue
                        path = Path(entry.path)
                        rel = path.relative_to(root).as_posix()
                        if stat.S_ISDIR(st.st_mode):
                            if rel.count("/") < 30:
                                pending.append(path)
                        elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= _MAX_FILE:
                            yield _relative(rel)
                    except (OSError, ValueError):
                        continue
        except OSError:
            if complete:
                raise ValueError("읽을 수 없는 폴더가 있어 비교를 중단했습니다.") from None
            continue
    if complete and pending:
        raise ValueError("프로젝트 항목이 너무 많아 전체를 대조할 수 없습니다.")


def _hash(blob):
    return hashlib.sha256(blob).hexdigest() if blob is not None else None


def _diff(rel, before, after):
    old = "" if before is None else _text(before)
    new = _text(after)
    if old == new or old.count("\n") + new.count("\n") > 100000:
        raise ValueError("검토할 변경이 없거나 비교할 줄 수가 너무 많습니다.")
    lines = unified_diff(old.splitlines(True), new.splitlines(True),
                         fromfile="/dev/null" if before is None else f"a/{rel}", tofile=f"b/{rel}")
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


def _replace(before, items):
    if before is None:
        if len(items) != 1 or items[0]["before"]:
            raise ValueError("새 파일은 before를 비워 한 번만 제안하세요.")
        result = items[0]["after"].encode()
    else:
        source = _text(before)
        spans = []
        for item in items:
            needle = item["before"]
            if not needle:
                raise ValueError("이미 존재하는 파일을 새 파일로 덮어쓸 수 없습니다.")
            start = source.find(needle)
            if start == -1 or source.find(needle, start + 1) != -1:
                raise ValueError("교체할 원문이 정확히 한 번 일치해야 합니다.")
            spans.append((start, start + len(needle), item["after"]))
        parts, prev = [], 0
        for start, end, replacement in sorted(spans):
            if start < prev:
                raise ValueError("한 파일에서 수정 범위가 겹칩니다.")
            parts.extend([source[prev:start], replacement])
            prev = end
        parts.append(source[prev:])
        prefix = b"\xef\xbb\xbf" if before.startswith(b"\xef\xbb\xbf") else b""
        result = prefix + "".join(parts).encode()
    _text(result)
    if before == result:
        raise ValueError("변경할 내용이 없습니다.")
    return result


def _check(root, rel, expected):
    if _hash(_content(root, rel)) != expected:
        raise ValueError(f"{rel} 파일이 변경되어 중단했습니다. 다시 검토하세요.")


def _ensure_parents(root, rel, created):
    parent = root
    for part in rel.split("/")[:-1]:
        _target(root, rel)
        parent /= part
        try:
            parent.mkdir()
        except FileExistsError:
            continue
        st = parent.lstat()
        created.append((parent.relative_to(root).as_posix(), f"{st.st_dev}:{st.st_ino}"))


def _remove_empty(root, created):
    # Keep directories that the user replaced or added files to.
    for rel, identity in reversed(created):
        try:
            path = _target(root, rel + "/child.txt").parent
            st = path.lstat()
            if st.st_ino and f"{st.st_dev}:{st.st_ino}" == identity:
                path.rmdir()
        except (ValueError, OSError):
            continue


def _write(root, rel, expected, data):
    path = _target(root, rel)
    _check(root, rel, expected)
    if data is None:
        # Undo a creation only after verifying the exact bytes above.
        path.unlink()
        return
    if expected is None:
        with path.open("xb") as fp:
            try:
                fp.write(data)
                fp.flush()
                os.fsync(fp.fileno())
            except BaseException:
                fp.close()
                path.unlink(missing_ok=True)
                raise
        return
    fd, tmp = tempfile.mkstemp(prefix=".desk-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        shutil.copymode(path, tmp)
        _check(root, rel, expected)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _now():
    return time.time_ns() // 1_000_000


class Projects:
    def __init__(self, data_dir: Path):
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = data_dir.resolve() / "projects.sqlite3"
        self.protected = [_APP, self.path.parent]
        if (self.path.parent.parent / "desk.sqlite3").is_file():
            self.protected.append(self.path.parent.parent / "tools")
        with closing(self._db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS memories(folder TEXT PRIMARY KEY, memory TEXT);
                CREATE TABLE IF NOT EXISTS proposals(
                    id TEXT PRIMARY KEY, folder TEXT, created INTEGER, updated INTEGER,
                    status TEXT, files TEXT, diff TEXT);
                CREATE INDEX IF NOT EXISTS recent ON proposals(folder, updated DESC);
                CREATE TABLE IF NOT EXISTS backups(
                    proposal TEXT REFERENCES proposals(id) ON DELETE CASCADE, path TEXT,
                    original BLOB, edited BLOB, original_hash TEXT, edited_hash TEXT,
                    PRIMARY KEY(proposal,path));
                CREATE TABLE IF NOT EXISTS created_dirs(
                    proposal TEXT REFERENCES proposals(id) ON DELETE CASCADE,
                    path TEXT, identity TEXT, PRIMARY KEY(proposal,path));
            """)

    def _allow(self, path):
        if any(path.is_relative_to(p) for p in self.protected):
            raise ValueError("실행 중인 앱이나 내부 저장 폴더는 선택할 수 없습니다.")
        return path

    def _root(self, folder):
        return self._allow(_folder(folder))

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _record(row):
        return dict(id=row["id"], files=json.loads(row["files"]), status=row["status"],
                    created=row["created"], updated=row["updated"])

    def info(self, folder):
        key = os.path.normcase(str(self._root(folder)))
        with closing(self._db()) as db:
            row = db.execute("SELECT memory FROM memories WHERE folder=?", (key,)).fetchone()
            records = db.execute("""SELECT id,files,status,created,updated FROM proposals
                WHERE folder=? ORDER BY updated DESC,rowid DESC LIMIT 30""", (key,))
            return dict(memory=row[0] if row else "", records=[self._record(r) for r in records])

    def remember(self, folder, text):
        key = os.path.normcase(str(self._root(folder)))
        if not isinstance(text, str) or len(text) > 16000 or _SECRET.search(text):
            raise ValueError("인증 정보 없이 프로젝트 메모를 16,000자 이하로 작성하세요.")
        with closing(self._db()) as db, db:
            db.execute("INSERT OR REPLACE INTO memories VALUES (?,?)", (key, text))
        return self.info(folder)

    def tree(self, folder):
        paths, size = [], 0
        for rel in _walk(self._root(folder), self.protected):
            size += len(rel) + 1
            if len(paths) >= 1500 or size > 96000:
                break
            paths.append(rel)
        return "\n".join(sorted(paths))

    def read(self, folder, rel):
        root = self._root(folder)
        self._allow(root / _relative(rel))
        return _text(_content(root, rel))

    def search(self, folder, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 300 or "\n" in query:
            raise ValueError("검색어를 한 줄로 1~300자 입력하세요.")
        root, matches, size = self._root(folder), [], 0
        needle = query.casefold()
        for index, rel in enumerate(_walk(root, self.protected)):
            if index >= 1500 or size >= 24 * _MAX_FILE:
                break
            try:
                data = _content(root, rel)
                text = _text(data)
                size += len(data)
            except (OSError, ValueError):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                at = line.casefold().find(needle)
                if at >= 0:
                    matches.append(f"{rel}:{i}: {line[max(0, at-100):at+320].strip()}")
                if len(matches) >= 100:
                    return "\n".join(matches)
        return "\n".join(matches) or "검색 결과가 없습니다."

    def preview(self, folder, changes, expected=None):
        root = self._root(folder)
        if expected is not None and not isinstance(expected, dict):
            raise ValueError("원문 기록을 확인하세요.")
        if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
            raise ValueError("한 번에 1~32개의 변경을 제안하세요.")
        groups, normalized, size = {}, [], 0
        for item in changes:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("path", "before", "after")):
                raise ValueError("각 변경에 path, before, after 문자열이 필요합니다.")
            rel = _relative(item["path"])
            self._allow(root / rel)
            before, after = item["before"], item["after"]
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", after):
                raise ValueError("변경문에 표시하기 어려운 제어 문자가 있습니다.")
            size += len(before.encode()) + len(after.encode())
            if size > _MAX_PLAN or before == after:
                raise ValueError("서로 다른 원문과 변경문을 총 4 MiB 이하로 입력하세요.")
            normalized.append(dict(path=rel, before=before, after=after))
            groups.setdefault(rel, []).append(normalized[-1])
        names = {p.casefold() for p in groups}
        if len(groups) > 12 or len(names) != len(groups):
            raise ValueError("대소문자 구분 없이 서로 다른 파일을 12개까지 선택하세요.")
        if any(p.startswith(other + "/") for p in names for other in names):
            raise ValueError("파일을 동시에 폴더로 사용할 수 없습니다.")
        key, proposal = os.path.normcase(str(root)), secrets.token_hex(16)
        backups, diffs, total = [], [], 0
        for rel, items in groups.items():
            old = _content(root, rel)
            if expected is not None and ((old is not None and expected.get(rel) != _text(old))
                                         or (old is None and rel in expected)):
                raise ValueError(f"{rel} 원문이 읽은 시점과 다릅니다. 다시 읽어 주세요.")
            new = _replace(old, items)
            total += len(old or b"") + len(new)
            if total > _MAX_PLAN:
                raise ValueError("원본과 변경본의 합계는 최대 4 MiB입니다.")
            diffs.append(_diff(rel, old, new))
            backups.append((proposal, rel, old, new, _hash(old), _hash(new)))
        diff = "".join(diffs)
        if len(diff.encode()) > _MAX_FILE:
            raise ValueError("검토할 변경 내용이 너무 큽니다. 1 MiB 이하로 나눠 주세요.")
        now = _now()
        # Persist the original bytes before any approval can touch a project file.
        with closing(self._db()) as db, db:
            db.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?,?)",
                       (proposal, key, now, now, "pending", json.dumps(list(groups)), diff))
            db.executemany("INSERT INTO backups VALUES (?,?,?,?,?,?)", backups)
        return dict(id=proposal, diff=diff, files=list(groups), changes=normalized, status="pending")

    @staticmethod
    def _lookup(db, root, proposal):
        if not isinstance(proposal, str):
            raise ValueError("변경 기록 번호가 필요합니다.")
        row = db.execute("SELECT * FROM proposals WHERE id=? AND folder=?",
                         (proposal, os.path.normcase(str(root)))).fetchone()
        if not row:
            raise ValueError("이 프로젝트의 변경 기록을 찾을 수 없습니다.")
        return row

    def review(self, folder, id):
        with closing(self._db()) as db:
            row = self._lookup(db, self._root(folder), id)
            return dict(self._record(row), diff=row["diff"])

    def apply(self, folder, id):
        return self._transition(folder, id, undo=False)

    def undo(self, folder, id):
        return self._transition(folder, id, undo=True)

    def _transition(self, folder, proposal, undo):
        root = self._root(folder)
        initial, final = ("applied", "undone") if undo else ("pending", "applied")
        source, dest = ("edited", "original") if undo else ("original", "edited")
        done, created = [], []
        with closing(self._db()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._lookup(db, root, proposal)
            if row["status"] != initial:
                raise ValueError("이 변경 기록은 현재 상태에서 처리할 수 없습니다.")
            edits = db.execute("SELECT * FROM backups WHERE proposal=? ORDER BY rowid",
                               (proposal,)).fetchall()
            if not edits or [r["path"] for r in edits] != json.loads(row["files"]):
                raise ValueError("백업 목록이 일치하지 않습니다.")
            for r in edits:
                self._allow(root / _relative(r["path"]))
                if any(_hash(r[k]) != r[k + "_hash"] for k in ("original", "edited")):
                    raise ValueError("백업의 무결성을 확인할 수 없습니다.")
                _check(root, r["path"], r[source + "_hash"])
            if "".join(_diff(r["path"], r["original"], r["edited"]) for r in edits) != row["diff"]:
                raise ValueError("검토한 변경 내용이 백업과 일치하지 않습니다.")
            if undo:
                created = db.execute("SELECT path,identity FROM created_dirs WHERE proposal=? ORDER BY rowid",
                                     (proposal,)).fetchall()
            try:
                for r in edits:
                    if not undo and r["original"] is None:
                        _ensure_parents(root, r["path"], created)
                    _write(root, r["path"], r[source + "_hash"], r[dest])
                    done.append(r)
                for r in edits:
                    _check(root, r["path"], r[dest + "_hash"])
                if not undo:
                    db.executemany("INSERT INTO created_dirs VALUES (?,?,?)",
                                   [(proposal, path, identity) for path, identity in created])
                db.execute("UPDATE proposals SET status=?, updated=? WHERE id=?", (final, _now(), proposal))
                db.commit()
            except BaseException as exc:
                failures = []
                for r in reversed(done):
                    try:
                        _write(root, r["path"], r[dest + "_hash"], r[source])
                    except (OSError, ValueError):
                        failures.append(r["path"])
                if not undo:
                    _remove_empty(root, created)
                if failures:
                    raise RuntimeError("자동 복구를 확인하세요. " + ", ".join(failures)) from exc
                raise
            if undo:
                _remove_empty(root, created)
        return dict(id=proposal, files=json.loads(row["files"]), status=final)

    def _source_snapshot(self, root):
        sources, total, excluded = {}, 0, 0
        for rel in _walk(root, self.protected, complete=True):
            try:
                self._allow(root / rel)
                data = _content(root, rel)
                if data is None:
                    raise ValueError("파일 변경")
            except (ValueError, OSError):
                excluded += 1
                continue
            total += len(data)
            if len(sources) >= 1500 or total > 24 * _MAX_FILE:
                raise ValueError("비교할 프로젝트를 1,500개 파일, 총 24 MiB 이하로 줄여 주세요.")
            sources[rel] = data
        return sources, excluded

    def compare_tests(self, folder, proposal, kind, *, approved=False):
        """Run the same approved action on two filtered copies. This is not a sandbox."""
        import project_checks
        if approved is not True:
            raise ValueError("기준본과 수정안의 검사 실행을 먼저 승인하세요.")
        if kind not in ("syntax", "unittest", "pytest", "node"):
            raise ValueError("지원하지 않는 검사입니다.")
        root = self._root(folder)
        with closing(self._db()) as db:
            db.execute("BEGIN")
            row = self._lookup(db, root, proposal)
            if row["status"] not in ("pending", "applied"):
                raise ValueError("검토 대기 중이거나 적용된 수정안이 필요합니다.")
            edits = db.execute("SELECT * FROM backups WHERE proposal=? ORDER BY rowid", (proposal,)).fetchall()
            if not edits or [e["path"] for e in edits] != json.loads(row["files"]):
                raise ValueError("백업 목록이 일치하지 않습니다.")
            for e in edits:
                self._allow(root / _relative(e["path"]))
                if any(_hash(e[k]) != e[k + "_hash"] for k in ("original", "edited")):
                    raise ValueError("백업 무결성 검사에 실패했습니다.")
            if "".join(_diff(e["path"], e["original"], e["edited"]) for e in edits) != row["diff"]:
                raise ValueError("검토한 변경 내용이 백업과 일치하지 않습니다.")
        snapshot, skipped = self._source_snapshot(root)
        baseline, candidate = snapshot.copy(), snapshot.copy()
        for edit in edits:
            rel = edit["path"]
            current = edit["original"] if row["status"] == "pending" else edit["edited"]
            _check(root, rel, _hash(current))
            if snapshot.get(rel) != current:
                raise ValueError("수정 대상이 바뀌었거나 복사할 수 없습니다.")
            if edit["original"] is None:
                baseline.pop(rel, None)
            else:
                baseline[rel] = edit["original"]
            candidate[rel] = edit["edited"]

        def fingerprints(data):
            return {key: _hash(value) for key, value in data.items()}

        def run_copy(data):
            with tempfile.TemporaryDirectory(prefix="desk-review-") as tmp:
                copy = Path(tmp).resolve()
                if copy.is_relative_to(root):
                    raise ValueError("임시 폴더가 원래 프로젝트 안에 있어 검사를 보류합니다.")
                for rel, blob in data.items():
                    path = _target(copy, rel)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(blob)
                result = self.test(copy, kind)
                observed, ignored = self._source_snapshot(copy)
                # An existing file that is now secret or excluded is not a deletion.
                old = fingerprints(data)
                for name in set(old) - set(observed):
                    try:
                        if _target(copy, name).exists():
                            old.pop(name)
                    except (OSError, ValueError):
                        old.pop(name)
                return result, project_checks.file_changes(old, fingerprints(observed)), ignored

        first, left, omit1 = run_copy(baseline)
        second, right, omit2 = run_copy(candidate)
        return project_checks.report(kind, first, second,
                                     project_checks.file_changes(fingerprints(baseline), fingerprints(candidate)),
                                     dict(baseline=left, candidate=right), skipped + omit1 + omit2)

    def test(self, folder, kind):
        """Run one of four fixed actions after explicit approval in the desk."""
        root = self._root(folder)
        if kind == "syntax":
            # Parse snapshots in an isolated interpreter. No imports of project
            # modules and no pyc files in the working directory.
            sources, size = [], 0
            for rel in _walk(root, self.protected):
                if not rel.endswith((".py", ".pyi")):
                    continue
                data = _content(root, rel)
                source = _text(data)
                size += len(data)
                if len(sources) >= 500 or size > 8 * _MAX_FILE:
                    raise ValueError("구문 검사는 Python 파일 500개, 총 8 MiB까지 가능합니다.")
                sources.append((rel, source))
            if not sources:
                return dict(ok=False, text="검사할 Python 파일이 없습니다.")
            script = ("import ast,json,sys\nitems=json.load(sys.stdin)\n"
                      "for name,text in items: ast.parse(text,filename=name)\n"
                      "print('Python 구문 검사 통과',len(items))")
            with tempfile.TemporaryFile("w+b") as data:
                data.write(json.dumps(sources, ensure_ascii=False).encode())
                data.seek(0)
                return _run_test(root, [sys.executable, "-I", "-B", "-X", "utf8", "-c", script], data)
        if kind == "node":
            argv = [_installed("node", root), "--test"]
        elif kind in ("unittest", "pytest"):
            python = [sys.executable]
            # The bundled CPython contains unittest, but no third-party modules.
            if kind == "pytest" and any(Path(sys.executable).parent.glob("python*._pth")):
                try:
                    python = [_installed("py", root), "-3"]
                except ValueError:
                    python = [_installed("python", root)]
            argv = [*python, "-I", "-B", "-X", "utf8"]
            if kind == "unittest":
                tests = root / "tests"
                if tests.is_dir() and not (tests / "__init__.py").is_file():
                    self._allow(tests)
                    _target(root, "tests/__init__.py")
                    # unittest will add the discovery root (tests), but -I and
                    # Windows ._pth omit the project root needed for imports.
                    bootstrap = ("import os,sys,unittest;sys.path.insert(0,os.getcwd());"
                                 "unittest.main(module=None)")
                    argv.extend(["-c", bootstrap, "discover", "-s", "tests", "-v"])
                else:
                    argv.extend(["-m", "unittest", "discover", "-v"])
            else:
                argv.extend(["-m", "pytest", "-q", "-p", "no:cacheprovider"])
        else:
            raise ValueError("unittest, pytest, node, syntax 중에서 선택하세요.")
        return _run_test(root, argv)


def _installed(name, root):
    executable = shutil.which(name)
    if (not executable or not Path(executable).is_absolute()
            or Path(executable).resolve().is_relative_to(root)
            or (os.name == "nt" and not executable.lower().endswith(".exe"))):
        raise ValueError(f"시스템 PATH에서 {name} 실행 파일을 찾지 못했습니다.")
    return executable


def _run_test(root, argv, stdin=subprocess.DEVNULL):
    # These are real project tests, not a sandbox. Keep API tokens and shell
    # customizations out of the child environment.
    allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "APPDATA",
               "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(NO_COLOR="1", PYTHONIOENCODING="utf-8")
    options = (dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == "nt"
               else dict(start_new_session=True))
    output = bytearray()
    too_large = threading.Event()
    with subprocess.Popen(argv, cwd=root, shell=False, stdin=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, env=env, bufsize=0, **options) as proc:
        def drain():
            try:
                while chunk := proc.stdout.read(16384):
                    output.extend(chunk)
                    if len(output) > _MAX_TEST_OUTPUT:
                        too_large.set()
                        _kill(proc)
                        return
            except (OSError, ValueError):
                return

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            code = proc.wait(timeout=_TEST_SECONDS)
        except subprocess.TimeoutExpired:
            _kill(proc)
            return dict(ok=False, text="검사 시간 제한을 초과해 중단했습니다.")
        finally:
            reader.join(timeout=2)
        if too_large.is_set():
            return dict(ok=False, text="검사 출력이 128 KiB를 넘어 중단했습니다.")
        text = output.decode("utf-8", "replace").strip()
        if _SECRET.search(text):
            text = "인증 정보가 포함된 것으로 보여 출력을 숨겼습니다."
        if "No module named pytest" in text:
            return dict(ok=False, text="검사용 Python에 pytest가 설치되어 있지 않습니다.")
        if code == 0 and re.search(r"(?m)^(?:Ran 0 tests\b|[ℹ#] tests 0\s*$)", text):
            return dict(ok=False, text="실행할 테스트를 찾지 못했습니다.\n" + text)
        return dict(ok=code == 0, text=f"종료 코드 {code}\n{text}")
