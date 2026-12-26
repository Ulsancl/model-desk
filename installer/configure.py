"""Install the pinned launcher sources after the verified release assets.

This module never imports installed code, executes setup scripts, or registers
browser extensions. The setup program verifies the archives and GGUFs separately.
"""
from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path
import re
import shlex
import stat
import tempfile

_Q8 = "models/Unbound-v1.3-Q8_0/Qwen4-35B-A3B-Unbound-Q8_0-0000{}-of-00002.gguf"
_Q4 = "models/Glimmer-OpenUncensored-Q4_U.gguf"
_META = "models/Q4_U.json"
_RUNTIME = "native/gufo2-long/runtime"
_QSETTINGS = "agent/qwen-code/state/settings.json"
_MSETTINGS = ("center/code/state/settings.json", "center/code-tor/state/settings.json")
# Keep these independent of the Desk executable. The installer can run before
# Desk is present. Integration tests compare this list to the live Desk checks.
_REQUIRED = {
    "qwen": {"atomic": (
        "gufo/q4-8060s-1224/gufo.exe", _Q8.format(1), _Q8.format(2),
        "gufo/draft/Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf",
        "server.args", _QSETTINGS, "agent/github/qwen.gitconfig",
        "Start-Qwen.ps1", "gufo/Start-GufoServer.ps1", "agent/qwen-code/Start-QwenCode.ps1",
    ), "docs": ("Qwen4-ControlCenter/QwenHub.exe",)},
    "mistral": {"fast": (
        "py/python.exe", "center/host_code.py", "center/m5_admission.py",
        "runtime.py", "web.py", "evidence.py", "code_inspect.py",
        "table_ops.py", "table_lookup.py", "sections.py", "native/gufo-turbo.exe",
        "mtp-NemoChonk-Nano-95B-A7B-Preview-Q8_0.gguf", "center/MistralCenter.exe",
        *_MSETTINGS,
    ), "m95": ("NemoChonk-Nano-95B-A7B-Uncensored-APEX-I-Quality.gguf",),
       "models_root": ("Mistral-5-Nano-MAX.cmd",)},
    "glimmer": {"glimmer": (
        "glimmer.py", "py/python.exe", "config/selected.json", _META, _Q4,
        "models/dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
        f"{_RUNTIME}/gufo.exe", f"{_RUNTIME}/verified.json",
        "native/gufo/tokenizer.json", "native/gufo/tokenizer_config.json",
        "Glimmer.cmd", "Glimmer-Code.cmd", "session.py",
    )},
}
_TOKEN = re.compile(r"\{\{([A-Z_]+)\}\}")


def _entry(path: Path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"연결된 경로나 정션은 사용할 수 없습니다. {path}")
    return st


def _directory(folder: Path, *, create=False):
    if (not folder.is_absolute() or ".." in folder.parts
            or str(folder).replace("\\", "/").startswith("//")):
        raise ValueError(f"로컬 절대 경로가 필요합니다. {folder}")
    for part in [*reversed(folder.parents), folder]:
        st = _entry(part)
        if st is None and create:
            part.mkdir(exist_ok=True)
            st = _entry(part)
        if st is None or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"설치 폴더를 확인하세요. {part}")


def _regular(path: Path, *, required=True):
    _directory(path.parent)
    st = _entry(path)
    if st is None:
        if required:
            raise ValueError(f"필수 설치 파일이 없습니다. {path}")
    elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f"독립된 일반 파일만 사용할 수 있습니다. {path}")
    elif required and st.st_size == 0:
        raise ValueError(f"설치 파일이 비어 있습니다. {path}")
    return st


def _json(path):
    _regular(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    raise ValueError(f"설정 JSON 형식을 확인하세요. {path}")


def _dump(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def _install(path, data, warnings, *, update=False):
    """Publish complete files only. Preserve user edits on rerun."""
    _directory(path.parent, create=True)
    previous = _regular(path, required=False)
    if previous:
        if previous.st_size == len(data) and path.read_bytes() == data:
            return
        if not update:
            warnings.append(f"내용이 달라 기존 파일을 유지했습니다. {path}")
            return
        # Only machine-specific generated manifests need an in-place change.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".bak",
                                         delete=False) as backup:
            backup.write(path.read_bytes())
        warnings.append(f"기존 설정을 백업했습니다. {backup.name}")
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".desk-install-")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if previous:
            current = _regular(path, required=False)
            if (not current or not os.path.samestat(current, previous)
                    or current.st_mtime_ns != previous.st_mtime_ns or current.st_size != previous.st_size):
                raise RuntimeError(f"설치 도중 파일이 변경되었습니다. {path}")
            os.replace(temp, path)
        elif os.name == "nt":
            os.rename(temp, path)  # On Windows, rename never replaces an existing file.
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _portable_source(item, data):
    # These two pinned scripts originally assumed the development machine's
    # paths. Modify only the installer-supplied copy, never arbitrary user code.
    if item.name == 'host_code.py' and item.parent.name == 'center':
        old = b'sys.path.insert(0, str(APP))'
        if old in data:
            return data.replace(old, old + b'\nsys.path.insert(0, str(HOME))', 1)
    if item.name == 'glimmer.py' and item.parent.name == 'app':
        old = b"homekit=Path.home()/'Documents/Codex/2026-12-07/new-chat-2/work/round3/gufo-native/therock'"
        data = data.replace(old, b"homekit=BASE/'native'/'therock'", 1)
        old = b"env['ROCM_KPACK_PATH']=str(homekit/'.kpack')"
        data = data.replace(old, b"if (homekit/'.kpack').is_dir():"+old, 1)
    return data


def _copy_tree(source, destination, warnings):
    _directory(source)
    _directory(destination, create=True)
    for item in sorted(source.iterdir()):
        name = item.name
        if name in (".git", "__pycache__") or item.suffix in (".pyc", ".pyo"):
            continue
        if ntpath.basename(name) != name or ":" in name or name.endswith((" ", ".")):
            raise ValueError(f"설치 파일 이름을 확인하세요. {name}")
        st = _entry(item)
        dest = destination / name
        if st and stat.S_ISDIR(st.st_mode):
            _copy_tree(item, dest, warnings)
        else:
            _regular(item)
            data = item.read_bytes()
            portable = _portable_source(item,data)
            # An unmodified upstream installation can be upgraded with backup.
            upgrade = (portable!=data and _regular(dest,required=False) and dest.read_bytes()==data)
            _install(dest, portable, warnings, update=bool(upgrade))


def _template(source, rel, roots):
    path = source / (rel + ".template")
    _regular(path)
    tokens = {}
    for name, key in (("LOCALAPPDATA", "local"), ("MODELS_ROOT", "models_root"),
                      ("CODEX_IO_ROOT", "codex_io"), ("USERPROFILE", "home")):
        value = str(roots[key])
        tokens[name] = value
        tokens[name + "_SLASH"] = value.replace("\\", "/")
        tokens[name + "_JSON"] = json.dumps(value, ensure_ascii=False)[1:-1]
    text = path.read_bytes().decode("utf-8-sig")
    unknown = set(_TOKEN.findall(text)) - set(tokens)
    if unknown:
        raise ValueError(f"알 수 없는 설정 변수입니다. {sorted(unknown)}")
    text = _TOKEN.sub(lambda match: tokens[match[1]], text)
    if rel.endswith(".json"):
        obj = json.loads(text)
        status = obj.get("ui", {}).get("statusLine", {})
        if "status.cjs" in status.get("command", ""):
            # These are command strings rather than argv arrays. Quote the node
            # path as well as the script for Windows accounts containing spaces.
            node = roots["atomic"] / "agent/bin/node.exe"
            script = (roots["atomic"] / "agent/qwen-code/local-harness/status.cjs"
                      if rel == _QSETTINGS else roots["fast"] / Path(rel).parents[1] / "status.cjs")
            status["command"] = f'"{node}" "{script}"'
        return _dump(obj)
    if rel.endswith(".gitconfig") and any(c in str(roots["local"]) for c in "'#;"):
        # The Git helper goes through both Git's config parser and its shell.
        exe = (roots["atomic"] / "agent/github/bin/gh.exe").as_posix()
        helper = json.dumps("!" + shlex.quote(exe) + " auth git-credential", ensure_ascii=False)
        text = re.sub(r"(?m)^([ \t]*helper[ \t]*=[ \t]*)![^\r\n]*",
                      lambda m: m[1] + helper, text)
    return text.encode()


def _chrome(root, warnings):
    dist = root / "chrome-io/dist"
    for folder in (root / "chrome-io", dist):
        if not _entry(folder):
            return
        _directory(folder)
    manifest = dist / "com.local.chrome_io.json"
    if not _regular(manifest, required=False):
        return
    hosts = sorted(dist.glob("chrome-io-host-*.exe"))
    if not hosts:
        warnings.append("Chrome IO 호스트가 없어 기존 매니페스트를 유지했습니다.")
        return
    for host in hosts:
        _regular(host)
    obj = _json(manifest)
    if obj.get("path") in {str(path) for path in hosts}:
        return
    obj["path"] = str(hosts[0])
    _install(manifest, _dump(obj), warnings, update=True)


def _glimmer_metadata(app, *, synchronize):
    weight = app / _Q4
    st = _regular(weight)
    meta = _json(app / _META)
    selected = _json(app / "config/selected.json")
    profile = selected.get("fast") or {}
    if (not isinstance(profile, dict) or profile.get("engine") != "gufo2"
            or profile.get("quant") != "Q4_U"):
        raise ValueError("Glimmer fast 설정이 Gufo2 Q4_U 프로필과 다릅니다.")
    when = meta.get("mtime")
    if (meta.get("valid") is not True or meta.get("size") != st.st_size
            or type(when) is not int or not 0 < when < 2**63
            or not meta.get("sha256") or meta.get("sha256") != selected.get("weights", {}).get("Q4_U")):
        raise ValueError(f"Glimmer Q4_U 가중치와 설치 메타데이터가 일치하지 않습니다. {weight}")
    if synchronize and st.st_mtime_ns != when:
        os.utime(weight, ns=(st.st_atime_ns, when))
        st = _regular(weight)
    if st.st_mtime_ns != when:
        raise ValueError(f"Glimmer 파일 시각이 일치하지 않습니다. NTFS 드라이브에 다시 설치하세요. {weight}")


def configure(model: str, source: Path, roots: dict[str, Path]) -> list[str]:
    """Copy pinned integration files and materialize machine-local settings."""
    if model not in _REQUIRED:
        raise ValueError("설치할 모델을 확인하세요.")
    source = Path(source)
    _directory(source)
    warnings = []
    if model == "glimmer":
        app = roots["glimmer"]
        for name in ("run", "logs"):
            _directory(app / name, create=True)
        _copy_tree(source / "app", app, warnings)
        _glimmer_metadata(app, synchronize=True)
        return warnings

    _directory(roots["codex_io"], create=True)
    if model == "qwen":
        target, origin = roots["atomic"], source / "atomic"
        local, docs = roots["local"], roots["docs"]
        project = docs / "Qwen4 작업"
        market = local / "QwenMarketDesk"
        for path in (project, market, roots["models_root"] / "검색자료", target / "state",
                     target / "gufo/state", target / "agent/github/account",
                     target / "agent/qwen-code/local-harness/state"):
            _directory(path, create=True)
        _copy_tree(origin, target, warnings)
        _copy_tree(source / "q4adapter", local / "q4adapter", warnings)
        _copy_tree(source / "center", docs / "Qwen4-ControlCenter", warnings)
        if not _regular(market / "project.txt", required=False):
            _install(market / "project.txt", str(project).encode(), warnings)
        templates = ("server.args", _QSETTINGS, "agent/github/qwen.gitconfig")
    else:
        target, origin = roots["fast"], source / "Mistral-5-Nano-Fast"
        for path in (roots["atomic"], target / "logs/tor", target / "center/code/local-harness/state",
                     target / "center/code-tor/local-harness/state"):
            _directory(path, create=True)
        _copy_tree(source / "launchers", roots["models_root"], warnings)
        _copy_tree(origin, target, warnings)
        _copy_tree(source / "Mistral-5-Nano-95B-Uncensored", roots["m95"], warnings)
        templates = _MSETTINGS
    for rel in templates:
        _install(target / rel, _template(origin, rel, roots), warnings)
    _chrome(roots["codex_io"], warnings)
    return warnings


def verify(model: str, roots: dict[str, Path]) -> None:
    """Check the files needed for Desk detection and the original launchers."""
    if model not in _REQUIRED:
        raise ValueError("설치할 모델을 확인하세요.")
    for key, names in _REQUIRED[model].items():
        for rel in names:
            _regular(roots[key] / rel)
    if model == "glimmer":
        app = roots["glimmer"]
        for name in ("run", "logs"):
            _directory(app / name)
        runtime = app / _RUNTIME
        pins = _json(runtime / "verified.json")
        if "gufo.exe" not in pins:
            raise ValueError("Glimmer 실행 파일 목록에 gufo.exe가 없습니다.")
        for name in pins:
            if (not name or name in (".", "..") or ":" in name or ntpath.basename(name) != name
                    or name.endswith((" ", "."))):
                raise ValueError("Glimmer 실행 파일 목록에 올바르지 않은 경로가 있습니다.")
            _regular(runtime / name)
        _glimmer_metadata(app, synchronize=False)
    else:
        for rel in ((_QSETTINGS,) if model == "qwen" else _MSETTINGS):
            _json(roots["atomic" if model == "qwen" else "fast"] / rel)
