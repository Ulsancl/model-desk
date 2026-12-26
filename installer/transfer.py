"""Stream pinned HTTPS assets directly into a single resumable sibling file."""
from __future__ import annotations

from contextlib import contextmanager, suppress
import hashlib
import http.client
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import threading
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

_BLOCK = 1024 * 1024
_RETRIES = 4
_TIMEOUT = 20
_TYPES = {"application/octet-stream", "application/zip", "application/x-zip-compressed",
          "binary/octet-stream", "application/x-gguf", "application/gguf"}


def partial_path(destination: Path) -> Path:
    return destination.with_name(destination.name + ".part")


def _manifest(spec):
    parts = spec.get("parts", [spec])
    if not isinstance(parts, list) or not parts:
        raise ValueError("파일 조각 목록이 비어 있습니다.")
    for item in [spec, *parts]:
        if (not isinstance(item, dict) or type(item.get("size")) is not int
                or not 0 < item["size"] < 2**63 or not isinstance(item.get("sha256"), str)
                or not re.fullmatch("[0-9a-fA-F]{64}", item["sha256"])):
            raise ValueError("파일 크기와 SHA-256 값을 확인하세요.")
    for item in parts:
        name = item.get("asset")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", name):
            raise ValueError("올바르지 않은 릴리스 파일 이름입니다.")
    if sum(p["size"] for p in parts) != spec["size"]:
        raise ValueError("조각 크기 합계가 전체 파일 크기와 다릅니다.")
    return parts


def _stat(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"바로가기나 연결된 경로에는 설치할 수 없습니다. {path}")
    return st


def _parents(path):
    if ".." in path.parts:
        raise ValueError("상위 폴더 이동이 포함된 설치 경로입니다.")
    for folder in reversed(path.parents):
        st = _stat(folder)
        if st is None:
            folder.mkdir(mode=0o700, exist_ok=True)
            st = _stat(folder)
        if st is None or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"설치 폴더를 확인하세요. {folder}")


@contextmanager
def _file(path, *, create=False):
    before = _stat(path)
    if before and not stat.S_ISREG(before.st_mode):
        raise ValueError(f"일반 파일이 아닙니다. {path}")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if create and not before:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags | (os.O_RDWR if create else os.O_RDONLY), 0o600)
    with os.fdopen(fd, "r+b" if create else "rb") as f:
        current = os.fstat(fd)
        after = _stat(path)
        if (not stat.S_ISREG(current.st_mode) or not after or not os.path.samestat(current, after)
                or (before and not os.path.samestat(before, current))):
            raise RuntimeError(f"파일이 변경되었습니다. {path}")
        if create:
            if current.st_nlink != 1:
                raise ValueError(f"다른 파일과 연결된 임시 파일입니다. {path}")
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError(f"다른 설치 작업에서 파일을 사용 중입니다. {path}") from exc
        yield f


class _Redirect(HTTPRedirectHandler):
    """Keep the Range header across GitHub's redirect to its signed CDN URL."""
    def __init__(self, local):
        self.local = local

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if self.local:
            allowed = url.scheme == "http" and url.netloc == self.local
        else:
            allowed = (url.scheme == "https" and url.port in (None, 443) and not url.username and
                       url.hostname in {"github.com", "objects.githubusercontent.com",
                                        "release-assets.githubusercontent.com", "stable.repo.amd.com"})
        if not allowed:
            fp.close()
            raise RuntimeError("파일의 다운로드 주소를 확인하세요.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(base_url):
    url = urlsplit(base_url)
    if url.query or url.fragment or url.username is not None or url.password is not None:
        raise ValueError("릴리스 주소를 확인하세요.")
    # A loopback mirror is also useful for offline fixture tests.
    if url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}:
        return build_opener(ProxyHandler({}), _Redirect(url.netloc))
    if url.scheme != "https" or url.hostname not in {"github.com", "stable.repo.amd.com"} or url.port not in (None, 443):
        raise ValueError("공식 HTTPS 다운로드 주소가 필요합니다.")
    return build_opener(_Redirect(None))


class _Retry(Exception):
    def __init__(self, delay=0):
        self.delay = delay


def _open(opener, url, offset):
    headers = {"User-Agent": "ModelDesk-Installer/2", "Accept-Encoding": "identity",
               "Accept": "application/octet-stream"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        return opener.open(Request(url, headers=headers), timeout=_TIMEOUT)
    except HTTPError as exc:
        exc.close()
        retry = exc.headers.get("Retry-After", "")
        if exc.code in (408, 425, 429, 500, 502, 503, 504) or (exc.code == 403 and retry):
            raise _Retry(min(int(retry), 60) if retry.isdigit() else 0) from None
        if exc.code == 416 and offset:
            # Retry the asset without Range, leaving all verified parts intact.
            return _open(opener, url, 0)
        raise RuntimeError(f"서버에서 파일을 받을 수 없습니다. HTTP {exc.code}") from None
    except (OSError, http.client.HTTPException) as exc:
        if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
            raise RuntimeError("서버의 HTTPS 인증서를 검증하지 못했습니다.") from None
        raise _Retry() from None


def _response_start(response, offset, size):
    h = response.headers
    mime = h.get("Content-Type", "").partition(";")[0].strip().lower()
    if mime not in _TYPES or h.get("Content-Encoding", "identity").lower() != "identity":
        raise RuntimeError("모델 또는 설치 파일 형식이 아닙니다. 다운로드 주소를 확인하세요.")
    if response.status == 206:
        if h.get("Content-Range") != f"bytes {offset}-{size-1}/{size}":
            raise RuntimeError("서버에서 보내온 파일 조각의 범위가 다릅니다.")
    elif response.status == 200 and not h.get("Content-Range"):
        offset = 0
    else:
        raise RuntimeError(f"파일을 다운로드할 수 없습니다. HTTP {response.status}")
    lengths = h.get_all("Content-Length", [])
    if lengths and (lengths != [str(size - offset)] or h.get("Transfer-Encoding")):
        raise RuntimeError("서버의 파일 크기가 설치 목록과 다릅니다.")
    return offset


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError("다운로드를 중지했습니다. 다음 실행 때 이어받습니다.")


@contextmanager
def _watch(response, cancel):
    # Aborting a blocked socket lets Cancel work even when the CDN stops sending.
    # Non-socket handlers fall back to the network timeout and block-level checks.
    raw = getattr(getattr(response, "fp", None), "raw", None)
    sock = getattr(raw, "_sock", None)
    if not sock:
        yield
        return
    finished = threading.Event()

    def watch():
        while not finished.wait(0.1):
            if cancel.is_set():
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                return

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()
    try:
        yield
    finally:
        finished.set()
        monitor.join()
        _check(cancel)


def _part(f, part, prefix, start, existing, report, cancel, url, opener):
    """Verify local bytes first. Hash snapshots let a retry rewind just this part."""
    size = part["size"]
    whole, piece = prefix.copy(), hashlib.sha256()
    offset = 0
    while offset < existing:
        _check(cancel)
        block = f.read(min(_BLOCK, existing - offset))
        if not block:
            raise RuntimeError("검증 중 파일 크기가 변경됐습니다.")
        whole.update(block)
        piece.update(block)
        offset += len(block)
        report(start + offset, "저장된 파일 검증 중")

    retries = corrupt = 0
    while True:
        _check(cancel)
        if offset == size:
            if piece.hexdigest() == part["sha256"].lower():
                return whole
            if not opener:
                return None
            # The existing unverified tail may be stale. Re-fetch this asset
            # once before treating repeated bad bytes as an integrity failure.
            corrupt += 1
            f.seek(start)
            f.truncate()
            offset, whole, piece = 0, prefix.copy(), hashlib.sha256()
            if corrupt >= 2:
                raise RuntimeError(f"다운로드 조각의 SHA-256 검증에 실패했습니다. {part['asset']}")
            report(start, "검증에 실패한 조각 다시 받는 중", True)
        try:
            with _open(opener, url, offset) as response, _watch(response, cancel):
                actual = _response_start(response, offset, size)
                if actual != offset:  # Server ignored Range and sent the entire part.
                    f.seek(start)
                    f.truncate()
                    offset, whole, piece = 0, prefix.copy(), hashlib.sha256()
                    report(start, "현재 조각을 처음부터 다시 받는 중", True)
                while True:
                    _check(cancel)
                    try:
                        block = response.read1(min(_BLOCK, size - offset + 1))
                    except (OSError, http.client.HTTPException):
                        raise _Retry() from None
                    if not block:
                        if offset != size:
                            raise _Retry()
                        break
                    if len(block) > size - offset:
                        raise RuntimeError("다운로드가 예상 파일 크기를 초과했습니다.")
                    if f.write(block) != len(block):
                        raise OSError("다운로드 데이터를 모두 기록하지 못했습니다.")
                    whole.update(block)
                    piece.update(block)
                    offset += len(block)
                    report(start + offset, "다운로드 중")
        except _Retry as issue:
            _check(cancel)
            if retries >= _RETRIES:
                raise RuntimeError("네트워크 연결을 확인하세요. 다시 실행하면 이어받습니다.") from None
            delay = max(2**retries, issue.delay)
            retries += 1
            report(start + offset, f"연결 재시도 {retries}/{_RETRIES} · {delay}초 후", True)
            cancel.wait(delay)


def fetch_file(base_url: str, spec: dict, destination: Path,
               progress: Callable[[int, str], None], cancel: threading.Event) -> None:
    """Verify or install one release file. Never replace an existing final file."""
    _check(cancel)
    parts = _manifest(spec)
    opener = _opener(base_url)
    dest = Path(destination).absolute()
    _parents(dest)
    exists = _stat(dest) is not None
    path = dest if exists else partial_path(dest)
    conflict = f"기존 파일이 설치 버전과 다릅니다. 다른 위치로 옮긴 후 다시 시도하세요. {dest}"
    last = 0.0
    label = ""

    def report(done, message, force=False):
        nonlocal last
        now = time.monotonic()
        if force or now - last >= 0.2:
            last = now
            progress(done, f"{label}{message}")
            _check(cancel)

    with _file(path, create=not exists) as f:
        st = os.fstat(f.fileno())
        if exists and st.st_size != spec["size"]:
            raise FileExistsError(conflict)
        if st.st_size > spec["size"]:
            raise RuntimeError(f"임시 파일 크기가 설치 목록보다 큽니다. 파일을 확인하세요. {path}")
        report(0, "저장된 파일 검증 중" if st.st_size else "다운로드 준비 중", True)
        whole, start = hashlib.sha256(), 0
        for i, part in enumerate(parts, 1):
            label = f"{i}/{len(parts)} · " if len(parts) > 1 else ""
            existing = max(0, min(part["size"], os.fstat(f.fileno()).st_size - start))
            url = base_url.rstrip("/") + "/" + quote(part["asset"], safe="")
            whole = _part(f, part, whole, start, existing, report, cancel, url,
                          None if exists else opener)
            if whole is None:
                raise FileExistsError(conflict)
            start += part["size"]
            report(start, "조각 검증 완료", True)
        if whole.hexdigest() != spec["sha256"].lower():
            if exists:
                raise FileExistsError(conflict)
            raise RuntimeError(f"전체 파일의 SHA-256 검증에 실패했습니다. {dest.name}")
        if not exists:
            f.flush()
            os.fsync(f.fileno())
    _check(cancel)
    _parents(dest)
    actual = _stat(path)
    if not actual or not os.path.samestat(st, actual) or actual.st_size != spec["size"]:
        raise RuntimeError(f"검증 중 파일이 변경되었습니다. {path}")
    if not exists:
        # Windows rename and POSIX link both publish atomically and fail if
        # another installer created the final path while we were downloading.
        try:
            if os.name == "nt":
                os.rename(path, dest)
            else:
                os.link(path, dest, follow_symlinks=False)
                path.unlink()
        except FileExistsError:
            raise FileExistsError(conflict) from None
    progress(spec["size"], "기존 파일 검증 완료" if exists else "다운로드 및 검증 완료")
