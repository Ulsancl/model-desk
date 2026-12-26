"""Read-only checks for the Glimmer 1.5 Turbo installation and its Windows engines."""
from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path


# Ulsancl/glimmer-1.5-setup v1.0.0. The fast profile passes native/gufo
# separately as the tokenizer directory even when running Gufo2-Long.
_RUNTIME = "native/gufo2-long/runtime"
_MANIFEST = f"{_RUNTIME}/verified.json"
GLIMMER_FILES = (
    "glimmer.py",
    "py/python.exe",
    "config/selected.json",
    "models/Q4_U.json",
    "models/Glimmer-OpenUncensored-Q4_U.gguf",
    "models/dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
    f"{_RUNTIME}/gufo.exe",
    _MANIFEST,
    "native/gufo/tokenizer.json",
    "native/gufo/tokenizer_config.json",
)


def glimmer_missing(folder: Path) -> str:
    """Check dependencies before switching. glimmer.server checks the actual hashes."""
    try:
        for name in GLIMMER_FILES:
            if not (folder / name).is_file():
                return name
        for name in ("logs", "run"):
            if not (folder / name).is_dir():
                return name
        name = _MANIFEST
        pins = json.loads((folder / name).read_text(encoding="utf-8-sig"))
        if not isinstance(pins, dict) or "gufo.exe" not in pins:
            return name
        for filename in pins:
            if (not filename or filename in (".", "..") or ":" in filename
                    or ntpath.basename(filename) != filename):
                return _MANIFEST
            name = f"{_RUNTIME}/{filename}"
            if not (folder / name).is_file():
                return name
    except (OSError, ValueError):
        return name
    return ""


# The sibling Vulkan engine is shared with M5. Its executable path alone
# cannot establish that it is running Glimmer.
_DEDICATED = (
    f"{_RUNTIME}/gufo.exe", "native/gufo2/runtime/gufo.exe",
    "native/gufo3/runtime/gufo.exe", "native/gufo/gufo.exe", "native/franz/gufo.exe",
    "native/hip/llama-server.exe", "native/adaptive/llama-server.exe",
)


def _windows_images() -> list[str]:
    """Read executable paths only for candidate names. No command-line access."""
    if os.name != "nt":
        return []
    import ctypes as c
    from ctypes import wintypes as w

    class ProcessEntry(c.Structure):
        _fields_ = [
            ("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
            ("th32DefaultHeapID", c.c_size_t), ("th32ModuleID", w.DWORD),
            ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
            ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD), ("szExeFile", w.WCHAR * 260),
        ]

    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    for func in (k.Process32FirstW, k.Process32NextW):
        func.argtypes = [w.HANDLE, c.POINTER(ProcessEntry)]
        func.restype = w.BOOL
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.OpenProcess.restype = w.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
    k.QueryFullProcessImageNameW.restype = w.BOOL
    k.CloseHandle.argtypes = [w.HANDLE]
    k.CloseHandle.restype = w.BOOL

    snapshot = k.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, c.c_void_p(-1).value):
        return []
    paths = []
    try:
        entry = ProcessEntry()
        entry.dwSize = c.sizeof(entry)
        found = k.Process32FirstW(snapshot, c.byref(entry))
        while found:
            if entry.szExeFile.lower() in ("gufo.exe", "llama-server.exe"):
                proc = k.OpenProcess(0x1000, False, entry.th32ProcessID)  # QUERY_LIMITED_INFORMATION
                if proc:
                    try:
                        buf = c.create_unicode_buffer(32768)
                        size = w.DWORD(len(buf))
                        if k.QueryFullProcessImageNameW(proc, 0, buf, c.byref(size)):
                            paths.append(buf.value)
                    finally:
                        k.CloseHandle(proc)
            found = k.Process32NextW(snapshot, c.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    return paths


def _canonical(path):
    value = ntpath.normcase(ntpath.normpath(str(path)))
    return value.removeprefix("\\\\?\\")


def external_glimmer(folder: Path) -> bool:
    """Best effort. Call only when the desk does not already own the session."""
    try:
        images = _windows_images()
        if not images:
            return False
        resolved = folder.resolve()
        expected = {_canonical(base / rel) for base in (folder, resolved) for rel in _DEDICATED}
        return any(_canonical(image) in expected for image in images)
    except (OSError, RuntimeError, ValueError):
        return False
