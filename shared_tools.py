"""User-triggered, local-only tool adapters. Never evaluate model/tool output."""
from __future__ import annotations

from contextlib import contextmanager, closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from urllib.request import urlopen

_NPM = {
    "kordoc": ("kordoc", "4.26.15", "dist/cli.js"),
    "repomix": ("repomix", "1.19.0", "bin/repomix.cjs"),
    "qmd": ("@tobilu/qmd", "2.9.0", "bin/qmd"),
}
_EMBED = "Qwen3-Embedding-0.6B-Q8_0.gguf"
_URL = "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/main/" + _EMBED
_SIZE = 639150592
_SHA256 = "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439"
_DOCS = set(".hwp .hwpx .hml .pdf .xls .xlsx .docx .odt .ppt .pptx .png .jpg .jpeg .webp .tif .tiff .gif .bmp .avif .heic .pcx".split())
_LIMIT = 2 * 1024 * 1024
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean(text):
    return _ANSI.sub("", text).strip()


def _embedding(path):
    """Fetch only for a nonempty collection. Verify the HF LFS object before use."""
    if path.is_file() and path.stat().st_size == _SIZE:
        return
    part = path.with_suffix(".part")
    digest = sha256()
    deadline = time.monotonic() + 1200
    try:
        with urlopen(_URL, timeout=60) as remote, part.open("wb") as f:
            while chunk := remote.read(1024 * 1024):
                if time.monotonic() > deadline or f.tell() + len(chunk) > _SIZE:
                    raise RuntimeError("Qwen3 임베딩 다운로드 시간 또는 크기 한도를 넘었습니다.")
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != _SHA256:
            raise RuntimeError("Qwen3 임베딩 파일 SHA-256이 일치하지 않습니다. 네트워크 연결을 확인하세요.")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _query(args):
    value = args.get("query")
    if not isinstance(value, str) or not value.strip() or len(value) > 500 or any(ord(c) < 32 for c in value):
        raise ValueError("검색어를 한 줄로 1~500자 입력하세요.")
    if value.strip().startswith("-"):
        raise ValueError("검색어를 하이픈으로 시작할 수 없습니다.")
    return value.strip()


def _path(args, document=False):
    value = args.get("path")
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(c) < 32 for c in value) or value.startswith(("//", "\\\\"))
            or not Path(value).is_absolute()):
        raise ValueError("이 PC에 있는 파일이나 폴더의 절대 경로를 입력하세요.")
    p = Path(value).resolve()
    if str(p).startswith("\\\\") or p == p.parent:
        raise ValueError("로컬 드라이브의 하위 경로를 선택하세요.")
    if document:
        if not p.is_file() or p.suffix.lower() not in _DOCS:
            raise ValueError("지원하는 문서 파일을 지정하세요. HWP, HWPX, PDF, XLSX, DOCX, PPTX, 이미지 등을 지원합니다.")
        if p.stat().st_size > 100 * 1024 * 1024:
            raise ValueError("100 MiB 이하의 파일을 선택하세요.")
    elif not p.is_dir():
        raise ValueError("존재하는 로컬 폴더를 지정하세요.")
    return p


def _native(name):
    executable = shutil.which(name)
    if executable and (os.name != "nt" or executable.lower().endswith(".exe")):
        return executable
    return None


def _node_npx():
    node, npx = _native("node"), shutil.which("npx")
    if node:
        # Never pass a user path or query to npx.cmd or cmd.exe.
        for parent in (Path(node).parent, Path(npx).parent if npx else Path(node).parent):
            entry = parent / "node_modules/npm/bin/npx-cli.js"
            if entry.is_file():
                return node, [node, str(entry)]
        if npx and os.name != "nt":
            return node, [npx]
    return None, None


def _kill(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            kill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
            subprocess.run([str(kill), "/T", "/F", "/PID", str(proc.pid)], timeout=5,
                           creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, KeyError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()


@contextmanager
def _process(argv, cwd, timeout, extra=None, interactive=False):
    """Bounded diagnostics, independent process group, deadline including MCP reads."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("TOOL_EVAL_", "QMD_", "SERENA_", "OPENAI_", "ANTHROPIC_"))
           and k.upper() not in {"NODE_OPTIONS", "NODE_PATH", "INDEX_PATH", "LLAMA_API_KEY", "PYTHONPATH"}}
    env.update(NO_COLOR="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8", **(extra or {}))
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt"
               else {"start_new_session": True})
    errors = bytearray()
    expired = threading.Event()
    with subprocess.Popen(argv, cwd=cwd, env=env, shell=False, stdout=subprocess.PIPE,
                          stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,
                          stderr=subprocess.PIPE, **options) as proc:
        def deadline():
            expired.set()
            _kill(proc)

        def drain():
            while chunk := proc.stderr.read(16384):
                errors.extend(chunk)
                del errors[:-16384]

        reader = threading.Thread(target=drain, daemon=True)
        timer = threading.Timer(timeout, deadline)
        timer.daemon = True
        reader.start()
        timer.start()
        try:
            yield proc
            if interactive:
                proc.stdin.close()
            proc.wait()
            reader.join(1)
            if proc.returncode:
                error = _clean(errors.decode("utf-8", "replace"))[-1500:]
                if key := env.get("TOOL_EVAL_API_KEY"):
                    error = error.replace(key, "[비공개]")
                raise RuntimeError(error or f"도구가 오류 코드 {proc.returncode}로 종료됐습니다.")
        finally:
            timer.cancel()
            _kill(proc)
            reader.join(1)
            if expired.is_set():
                raise RuntimeError(f"도구 실행 제한 시간({timeout}초)을 넘겼습니다.")


def _run(argv, cwd, timeout, env=None):
    with _process(argv, cwd, timeout, env) as proc:
        data = proc.stdout.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise RuntimeError("출력이 2 MiB를 넘습니다. 자료를 나누거나 더 작은 폴더로 다시 시도하세요.")
    return _clean(data.decode("utf-8", "replace"))


def _rpc(proc, seq, method, params):
    request = {"jsonrpc": "2.0", "method": method, "params": params}
    if seq is not None:
        request["id"] = seq
    proc.stdin.write((json.dumps(request) + "\n").encode())
    proc.stdin.flush()
    if seq is None:
        return
    for _ in range(128):
        line = proc.stdout.readline(_LIMIT + 1)
        if not line:
            raise RuntimeError("Serena가 응답 없이 종료됐습니다. 프로젝트 언어와 언어 서버 설치를 확인하세요.")
        if len(line) > _LIMIT:
            raise RuntimeError("Serena 응답이 2 MiB를 넘습니다.")
        msg = json.loads(line)
        if msg.get("id") != seq or "method" in msg:
            continue
        if msg.get("error"):
            raise RuntimeError(_clean(str(msg["error"]))[:1000])
        return msg["result"]
    raise RuntimeError("Serena에서 요청에 맞는 응답을 받지 못했습니다.")


def _qmd_input(entry, query):
    """Only use the multiline contract with the verified, pinned CLI package."""
    semantic = "vec: " + query
    if not entry:
        return semantic
    try:
        path = Path(entry[-1])
        package = json.loads((path.parent.parent / "package.json").read_text("utf-8"))
        if (package.get("name"), package.get("version")) != ("@tobilu/qmd", "2.9.0"):
            return semantic
    except (OSError, ValueError, AttributeError):
        return semantic
    # Put identifiers first. Quoting makes a hyphen an identifier separator,
    # never a negation. Preserve the complete original text for the vector.
    exact = re.findall(r"(?<![A-Za-z0-9_])(?:[A-Za-z]+[-_./:]\w*?[0-9]+(?:[-_.][A-Za-z0-9]+)*"
                       r"|[A-Za-z]+[0-9]+|[A-Za-z_][A-Za-z0-9_]*(?=\())(?![A-Za-z0-9_])", query, re.ASCII)
    words = list(dict.fromkeys(exact or re.findall(r"[\w]+(?:[-.][\w]+)*", query)))[:20]
    if not words:
        return semantic
    return "lex: " + " ".join(f'"{w}"' for w in words) + "\n" + semantic


_QMD_STALE = "Markdown 원본이나 색인이 변경되었습니다. 도구함에서 해당 폴더를 다시 색인하세요."
_QMD_SCAN_BYTES = 512 * 1024**2
_QMD_SCAN_ENTRIES = 50_000


def _qmd_folder(value):
    from projects import _folder
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("Markdown 폴더 또는 프로젝트의 로컬 절대 경로를 입력하세요.")
    return _folder(value)


def _qmd_snapshot(folder):
    """Hash raw Markdown, including edits that preserve size and timestamp."""
    from projects import _link, _private
    deadline = time.monotonic() + 30
    pending, files = [folder], {}
    remaining, entries = _QMD_SCAN_BYTES, _QMD_SCAN_ENTRIES
    while pending:
        directory = pending.pop()
        if _link(directory.lstat()) or directory.resolve(strict=True) != directory:
            raise ValueError(_QMD_STALE)
        with os.scandir(directory) as children:
            for child in children:
                entries -= 1
                if entries < 0 or time.monotonic() > deadline:
                    raise ValueError("원본 확인 한도(5만 항목 또는 30초)를 넘었습니다. 폴더를 나눠 주세요.")
                # DirEntry.stat() on Windows may report zero links and inode.
                path = Path(child.path)
                info = path.lstat()
                # QMD walks this same folder independently. Skipping links here
                # would leave the CLI free to index untracked external content.
                if _link(info):
                    raise ValueError("링크나 정션이 없는 Markdown 폴더를 선택하세요.")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    continue
                if path.suffix.lower() != ".md":
                    continue
                rel = path.relative_to(folder)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or any(_private(part) for part in rel.parts)):
                    raise ValueError("비공개 경로나 링크가 포함된 Markdown 폴더는 색인할 수 없습니다.")
                remaining -= info.st_size
                if remaining < 0:
                    raise ValueError("Markdown 원본 합계가 512 MiB를 넘습니다. 폴더를 나눠 주세요.")
                digest = sha256()
                with path.open("rb") as stream:
                    if not os.path.samestat(info, os.fstat(stream.fileno())):
                        raise ValueError(_QMD_STALE)
                    while chunk := stream.read(1024**2):
                        if stream.tell() > info.st_size or time.monotonic() > deadline:
                            raise ValueError(_QMD_STALE)
                        digest.update(chunk)
                    if stream.tell() != info.st_size or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
                        raise ValueError(_QMD_STALE)
                files[rel.as_posix()] = digest.hexdigest()
    return files


def _qmd_write(path, text):
    out = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    pending = Path(out.name)
    try:
        with out:
            out.write(text)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _qmd_validate_rows(conn, files, scope):
    """Bind active QMD rows to their own paths, even when content is duplicated."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    if "path" not in columns:
        label = "프로젝트" if scope else "공통"
        raise ValueError(f"{label} 색인 경로를 확인할 수 없습니다. QMD 2.9.0으로 다시 색인하세요.")
    seen = set()
    for path, digest in conn.execute("SELECT path, hash FROM documents WHERE active=1"):
        if not isinstance(path, str):
            raise ValueError(_QMD_STALE)
        rel = path.replace("\\", "/")
        if rel in seen or rel not in files or files[rel] != digest:
            raise ValueError(_QMD_STALE)
        seen.add(rel)
    if not seen or seen != files.keys():
        raise ValueError("색인에서 일부 원본 경로가 누락되었습니다. Markdown 폴더를 확인하고 다시 색인하세요.")


def _qmd_marker_text(marker):
    from projects import _link
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return ""
    if _link(info) or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 16384:
        raise ValueError(_QMD_STALE)
    return marker.read_text("utf-8")


class _QmdIndex:
    """One source snapshot shared by status, query and refresh checks."""
    def __init__(self, home, scope, marker, folder):
        if folder.is_relative_to(home) or home.is_relative_to(folder):
            raise ValueError("도구 저장소와 분리된 Markdown 폴더를 선택하세요.")
        self.scope, self.marker, self.folder = scope, marker, folder
        identity = (scope + "\0" if scope else "") + str(folder)
        self.name = "docs-" + sha256(os.fsencode(identity)).hexdigest()[:16]
        self.db = home / f"{self.name}.sqlite"
        self.manifest = home / f"{self.name}.json"
        self.model = home / _EMBED
        self.files = _qmd_snapshot(folder)
        self.record = json.dumps({"version": 1, "scope": scope, "folder": str(folder), "files": self.files},
                                 ensure_ascii=False, sort_keys=True)

    def check(self):
        if _qmd_marker_text(self.marker) != str(self.folder):
            raise ValueError(_QMD_STALE)
        if not self.db.is_file() or not self.model.is_file():
            raise ValueError("검색 색인 또는 임베딩 파일을 찾을 수 없습니다. 다시 색인하세요.")
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            if not self.manifest.is_file():
                # The empty legacy store can exercise the CLI but never supply evidence.
                if not self.scope and not self.files and not conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    return False
                raise ValueError(_QMD_STALE)
            record = self.record.encode("utf-8")
            if self.manifest.stat().st_size != len(record) or self.manifest.read_bytes() != record:
                raise ValueError(_QMD_STALE)
            _qmd_validate_rows(conn, self.files, self.scope)
        return True


def _mcp_text(result):
    if not isinstance(result, dict):
        raise RuntimeError("Serena 응답 형식이 잘못되었습니다.")
    body = _clean("\n".join(item["text"] for item in result.get("content", [])
                             if isinstance(item, dict) and item.get("type") == "text"
                             and isinstance(item.get("text"), str)))
    if result.get("isError") or not body:
        raise RuntimeError(body or "Serena에서 결과를 가져오지 못했습니다.")
    return body


def _reference_target(text, symbol, folder):
    """Only a unique, local definition may lead to a second tool call."""
    from projects import _target
    try:
        result = json.loads(text)
        if isinstance(result, list) and len(result) == 1:
            result = result[0]
        if not isinstance(result, dict):
            return None
        name, rel = result.get("name_path"), result.get("relative_path")
        if (not isinstance(name, str) or not isinstance(rel, str) or len(name) > 512
                or not (name == symbol or name.endswith("/" + symbol))
                or not _target(folder, rel).is_file()):
            return None
        return {"name_path": name, "relative_path": rel}
    except (ValueError, OSError, RecursionError):
        return None


def _serena_query(proc, folder, symbol):
    init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "local-model-center", "version": "1.0"}})
    _rpc(proc, None, "notifications/initialized", {})
    # Older local servers do not advertise discovery. Preserve their definition-only path.
    capabilities = init.get("capabilities", {}) if isinstance(init, dict) else {}
    tools = None
    seq = 2
    if isinstance(capabilities, dict) and "tools" in capabilities:
        tools = set()
        params = {}
        for _ in range(4):
            page = _rpc(proc, seq, "tools/list", params)
            seq += 1
            if not isinstance(page, dict) or not isinstance(page.get("tools"), list):
                raise RuntimeError("Serena 도구 목록을 읽을 수 없습니다.")
            tools.update(t["name"] for t in page["tools"] if isinstance(t, dict) and isinstance(t.get("name"), str))
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or len(cursor) > 1024:
                break
            params = {"cursor": cursor}

    def call(name, args):
        nonlocal seq
        result = _rpc(proc, seq, "tools/call", {"name": name, "arguments": args})
        seq += 1
        return _mcp_text(result)

    body = ""
    if tools is None or "find_symbol" in tools:
        body = call("find_symbol", {"name_path_pattern": symbol, "include_body": False, "max_answer_chars": 32000})
    if tools is None:
        return body
    target = _reference_target(body, symbol, folder) if body else None
    if target and "find_referencing_symbols" in tools:
        refs = call("find_referencing_symbols", {**target, "max_answer_chars": 16000})
        return body + "\n\n참조 위치 · 호출 및 관련 테스트 후보\n" + refs[:16000]
    if "search_for_pattern" in tools and re.fullmatch(r"[\w./]+", symbol):
        # Literal lookup only, in non-ignored project source files. Never send a user regex.
        name = re.split(r"[./]", symbol)[-1]
        if name:
            refs = call("search_for_pattern", {"substring_pattern": r"\b" + re.escape(name) + r"\b",
                        "restrict_search_to_code_files": True, "skip_ignored_files": True,
                        "multiline": False, "max_answer_chars": 12000})
            return (body + "\n\n텍스트 일치 후보 · 동일 심볼의 호출로 확정하지 않음\n" + refs[:12000]).strip()
    if not body:
        raise RuntimeError("Serena가 심볼 또는 코드 검색 도구를 제공하지 않습니다.")
    return body + "\n\n참조 탐색 미지원 또는 정의가 여러 개여서 위치만 표시합니다."


class SharedTools:
    def __init__(self, data_dir: Path):
        self.home = Path(data_dir).resolve()
        self._entries = {}
        self._lock = threading.Lock()

    def status(self) -> dict:
        node = bool(_node_npx()[0])
        uvx = bool(_native("uvx"))
        serena = bool(_native("serena"))
        items = {key: {"ready": node, "detail": f"{name} {ver} · " +
                       ("첫 실행 시 npm 설치" if node else "Node.js 22 이상과 npm 필요")}
                 for key, (name, ver, _) in _NPM.items()}
        items["qmd"]["detail"] += " · Qwen3 Embedding Q8_0 약 610 MiB"
        items["serena"] = {"ready": serena or uvx,
                           "detail": "Serena MCP · 심볼 조회" if serena or uvx else "uvx 또는 serena 필요"}
        items["bench"] = {"ready": uvx, "detail": "tool-eval-bench 3.3.0 · 15문항" if uvx else "uvx 필요"}
        return items

    def _npm(self, key):
        """Use npx to locate the pinned package, then launch Node directly with argv."""
        if key in self._entries and Path(self._entries[key][1]).is_file():
            return self._entries[key]
        node, npx = _node_npx()
        if not node:
            raise RuntimeError("Node.js 22 이상과 npm을 설치한 뒤 제어센터를 다시 시작하세요.")
        name, version, binary = _NPM[key]
        search = _run([*npx, "--yes", "--prefer-offline", f"--package={name}@{version}",
                       "--", "node", "-p", "process.env.PATH"], self.home, 360)
        for folder in search.split(os.pathsep):
            root = Path(folder).parent / name
            if Path(folder).name != ".bin" or not (root / binary).is_file():
                continue
            metadata = json.loads((root / "package.json").read_text("utf-8"))
            if metadata.get("version") == version and metadata.get("name") == name:
                self._entries[key] = [node, str(root / binary)]
                return self._entries[key]
        raise RuntimeError(f"{name}@{version} 설치 경로를 확인하지 못했습니다. npm 캐시를 확인하세요.")

    def run(self, action: str, args: dict) -> str:
        if not isinstance(args, dict):
            raise ValueError("도구 설정이 올바르지 않습니다.")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("다른 도구가 실행 중입니다. 완료 후 다시 시도하세요.")
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            if action == "kordoc":
                doc = _path(args, document=True)
                opts = ["--ocr-mode", "on"] if args.get("ocr") is True else []
                body = _run([*self._npm(action), "--format", "markdown", *opts, str(doc)], self.home, 600)
                if not body:
                    raise RuntimeError("문서에서 텍스트를 찾지 못했습니다. 이미지나 스캔 문서는 OCR을 사용하세요.")
                return f"원본 문서 · {doc}\n\n{body}"
            if action == "repomix":
                project = _path(args)
                config = self.home / "repomix.json"
                config.write_text("{}", encoding="utf-8")
                opts = ["--config", str(config), "--compress", "--style", "markdown", "--stdout",
                        "--no-git-sort-by-changes", "--no-file-summary",
                        "--ignore", "**/.env*,**/*.pem,**/*.key,**/.ssh/**,**/secrets.*"]
                body = _run([*self._npm(action), *opts, str(project)], self.home, 420)
                return f"프로젝트 · {project}\n\n{body}"
            if action in ("qmd_index", "qmd_search"):
                return self._qmd(args, action == "qmd_index")
            if action == "serena":
                return self._serena(_path(args), _query(args))
            if action == "bench":
                return self._bench(args)
            raise ValueError("지원하지 않는 도구입니다.")
        except (OSError, sqlite3.Error) as exc:
            raise RuntimeError(f"로컬 도구 실행 오류 · {exc}") from exc
        finally:
            self._lock.release()

    def _index_marker(self, project):
        scope = ""
        if project != "":
            normalized = os.path.normcase(str(_qmd_folder(project)))
            scope = sha256(os.fsencode(normalized)).hexdigest()[:32]
        return scope, self.home / (f"active-index-{scope}.txt" if scope else "active-index.txt")

    def index_status(self, project=""):
        """Inspect only the selected scope. Never install tools or run a query."""
        scope, marker = self._index_marker(project)
        folder = ""
        try:
            path = _qmd_marker_text(marker)
            if not path:
                return {"folder": "", "stale": False, "reason": ""}
            folder = _qmd_folder(path)
            index = _QmdIndex(self.home, scope, marker, folder)
            if not index.check():
                raise ValueError(_QMD_STALE)
        except (OSError, sqlite3.Error, UnicodeError):
            return {"folder": str(folder), "stale": True, "reason": _QMD_STALE}
        except ValueError as exc:
            return {"folder": str(folder), "stale": True, "reason": str(exc)}
        return {"folder": str(folder), "stale": False, "reason": ""}

    def index_path(self, project=""):
        status = self.index_status(project)
        return "" if status["stale"] else status["folder"]

    def _qmd(self, args, indexing):
        """An explicitly selected external folder belongs to one project scope."""
        scope, marker = self._index_marker(args.get("project",""))
        if indexing:
            if args.get("embedding", "qwen") != "qwen":
                raise ValueError("이 버전은 Qwen3 Embedding만 지원합니다.")
            folder = _qmd_folder(args.get("path"))
        else:
            query = _query(args)
            path = _qmd_marker_text(marker)
            if not path:
                raise ValueError("이 프로젝트에서 먼저 Markdown 폴더를 색인하세요.")
            folder = _qmd_folder(path)
            if "path" in args and _qmd_folder(args["path"]) != folder:
                raise ValueError(_QMD_STALE)
        index = _QmdIndex(self.home, scope, marker, folder)
        name, db, model = index.name, index.db, index.model
        if not indexing:
            verified = index.check()
        env = {"QMD_EMBED_MODEL": str(model), "QMD_CONFIG_DIR": str(self.home),
               "XDG_CACHE_HOME": str(self.home / "cache"), "INDEX_PATH": str(db),
               "QMD_EMBED_PARALLELISM": "1"}
        cmd = [*self._npm("qmd"), "--index", name]
        if not indexing:
            # A typed lex + vec document invokes QMD's reciprocal rank fusion,
            # without loading a separate query expansion or reranking model.
            document = _qmd_input(cmd[:-2], query)
            flags = ["--no-rerank", "-c", "evidence", "-n", "5", "--format", "md"]
            try:
                body = _run([*cmd, "query", document, *flags], self.home, 300, env)
            except RuntimeError as exc:
                # Do not retry timeouts, resource errors or unrelated failures.
                if "\n" not in document or not re.search(
                        r"structured quer|query document|lex:|unexpected (?:line|newline)", str(exc), re.I):
                    raise
                document = "vec: " + query
                body = _run([*cmd, "query", document, *flags], self.home, 300, env)
            still_verified = index.check()
            if _qmd_snapshot(folder) != index.files:
                raise ValueError(_QMD_STALE)
            mode = "어휘 + 벡터" if "\n" in document else "벡터"
            if not verified or not still_verified:
                # Never expose a result from an empty legacy database without a baseline.
                body = _QMD_STALE
            return f"검색 폴더 · {folder} · {mode}\n\n" + (body or "일치하는 자료가 없습니다.")
        if not (self.home / f"{name}.yml").is_file():
            task = ["collection", "add", str(folder), "--name", "evidence", "--mask", "**/*.md"]
        else:
            task = ["update"]
        # A failed update may leave a partially modified database on disk.
        _qmd_write(index.manifest, "{}")
        _run([*cmd, *task], self.home, 600, env)
        if not db.is_file():
            raise RuntimeError("QMD가 색인 파일을 만들지 못했습니다.")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            count = conn.execute("SELECT count(*) FROM documents WHERE active=1").fetchone()[0]
            if not count:
                raise ValueError("폴더에 색인할 Markdown(.md) 파일이 없습니다.")
            _qmd_validate_rows(conn, index.files, scope)
            _embedding(model)
            _run([*cmd, "embed"], self.home, 1900, env)
            n = conn.execute("""SELECT count(*) FROM documents d WHERE active=1 AND EXISTS
                              (SELECT 1 FROM content_vectors v WHERE d.hash=v.hash
                               GROUP BY v.hash HAVING count(*) >= max(v.total_chunks))""").fetchone()[0]
            _qmd_validate_rows(conn, index.files, scope)
        if n != count:
            raise RuntimeError(f"임베딩 미완료 · 문서 {count}개 중 {n}개. 모델 다운로드를 확인한 뒤 다시 색인하세요.")
        if _qmd_snapshot(folder) != index.files:
            raise ValueError(_QMD_STALE)
        _qmd_write(index.manifest, index.record)
        _qmd_write(marker, str(folder))
        return f"색인 완료 · {folder}\nMarkdown {count}개 · Qwen3 Embedding 0.6B Q8_0"

    def _serena(self, folder, symbol):
        if binary := _native("serena"):
            cmd = [binary]
        elif uvx := _native("uvx"):
            cmd = [uvx, "--from", "serena-agent==2.1.0", "serena"]
        else:
            raise RuntimeError("uvx 또는 serena가 필요합니다.")
        # Keep all Serena-managed files outside the project, disable project hooks.
        home = self.home / "serena" / sha256(os.fsencode(str(folder))).hexdigest()[:16]
        metadata = home / "metadata"
        metadata.mkdir(parents=True, exist_ok=True)
        config = home / "serena_config.yml"
        if not config.exists():
            config.write_text("projects: []\ntrusted_project_path_patterns: []\n"
                              "project_serena_folder_location: " + json.dumps(str(metadata)) + "\n", "utf-8")
        cmd += ["start-mcp-server", "--project", str(folder), "--mode", "planning", "--mode", "no-onboarding",
                "--transport", "stdio", "--enable-web-dashboard", "false", "--open-web-dashboard", "false",
                "--enable-gui-log-window", "false", "--log-level", "ERROR"]
        with _process(cmd, self.home, 300, {"SERENA_HOME": str(home)}, interactive=True) as proc:
            body = _serena_query(proc, folder, symbol)
        return f"프로젝트 · {folder}\n심볼 · {symbol}\n\n{body}"

    def _bench(self, args):
        model = args.get("model")
        env = {"NO_PROXY": "127.0.0.1,localhost"}
        if os.name != "nt":
            env["no_proxy"] = env["NO_PROXY"]
        effort = "high"
        if model == "qwen":
            top_p = str(args.get("top_p", "0.90"))
            if top_p not in ("0.90", "0.9", "0.95"):
                raise ValueError("Qwen4 top_p는 0.90 또는 0.95를 선택하세요.")
            port, alias = 18086, "atomic-qwen4"
            sampling = ["--temperature", "0.7", "--top-p", top_p, "--top-k", "20"]
        elif model == "mistral":
            port, alias = 18284, "mistral-5-nano-local"
            sampling = ["--temperature", "1", "--top-p", "1", "--top-k", "0", "--min-p", "0.005"]
        elif model == "glimmer":
            port, key = args.get("port"), args.get("api_key")
            if (type(port) is not int or not 1024 <= port <= 65535
                    or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,256}", key)):
                raise ValueError("Glimmer 로컬 세션을 먼저 시작하세요.")
            alias, effort = "local-glimmer", "low"
            env["TOOL_EVAL_API_KEY"] = key
            sampling = ["--temperature", "1", "--top-p", "0.95", "--top-k", "64"]
        else:
            raise ValueError("평가할 모델을 선택하세요.")
        uvx = _native("uvx")
        if not uvx:
            raise RuntimeError("도구 평가에 uvx가 필요합니다.")
        cmd = [uvx, "tool-eval-bench@3.3.0", "run", "--short", "--json", "--base-url",
               f"http://127.0.0.1:{port}", "--model", alias, *sampling, "--backend-kwargs",
               json.dumps({"reasoning_effort": effort}), "--seed", "42"]
        body = _run(cmd, self.home, 3600, env)
        if model == "glimmer":
            body = body.replace(key, "[비공개]")
        report = json.loads(body)
        if report.get("error"):
            raise RuntimeError(str(report["error"])[:1000])
        return (f"{alias} · {effort} · top_p {sampling[3]} · seed 42\n"
                f"평가 점수 {report.get('final_score')} · 등급 {report.get('rating')}\n\n"
                + json.dumps(report, ensure_ascii=False, indent=2))
