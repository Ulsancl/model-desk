"""Build a reproducible Windows Desk ZIP from pinned runtime bytes and local sources."""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "ModelDesk-windows-x64.zip"
SEED_URL = "https://github.com/Ulsancl/model-desk/releases/download/v2.0.0/" + NAME
SEED_BYTES = 69_988_369
SEED_SHA256 = "216c5e1cf1b4504d57d0d5e3c33c419ac84ceec71dd2acabd42de4c7d70679fe"
STAMP = (2020, 1, 1, 0, 0, 0)


def seed_bytes(path):
    with (path.open("rb") if path else urlopen(SEED_URL, timeout=180)) as stream:
        data = stream.read(SEED_BYTES + 1)
    if len(data) != SEED_BYTES or sha256(data).hexdigest() != SEED_SHA256:
        raise ValueError("Model Desk v2.0.0 runtime seed failed size or SHA-256 verification")
    return data


# Pure Python line editor for Windows (including IME, completion and paste).
WHEELS = (
    ('84/03/0d3ce49e2505ae70cf43bc5bb3033955d2fc9f932163e84dc0779cc47f48/prompt_toolkit-3.0.52-py3-none-any.whl',
     '9aac639a3bbd33284347de5ad8d68ecc044b91a762dc39b7c21095fcd6a19955'),
    ('fd/84/fd2ba7aafacbad3c4201d395674fc6348826569da3c0937e75505ead3528/wcwidth-0.2.13-py2.py3-none-any.whl',
     '3da69048e4540d84af32131829ff948f1e022c1c6bdb8d6102117aac784f6859'),
)


def terminal_files():
    result = {}
    cache = ROOT/'build'/'terminal'
    cache.mkdir(parents=True,exist_ok=True)
    for ref,expected in WHEELS:
        path = cache/ref.split('/')[-1]
        if path.exists():
            data = path.read_bytes()
        else:
            with urlopen('https://files.pythonhosted.org/packages/'+ref,timeout=90) as response:
                data = response.read(1024**2)
        if sha256(data).hexdigest()!=expected:
            raise ValueError('Wheel SHA-256 mismatch '+path.name)
        if not path.exists():
            path.write_bytes(data)
        with ZipFile(BytesIO(data)) as wheel:
            for name in wheel.namelist():
                if not name.endswith('/') and '..' not in name.split('/') and not name.startswith('/'):
                    result['ModelDesk/runtime/terminal/'+name] = wheel.read(name)
    return result


def sources():
    files = [ROOT / "THIRD_PARTY.md", *ROOT.glob("*.py"), *ROOT.glob("*.cmd")]
    for name in ("static", "licenses", "examples"):
        base = ROOT / name
        if not base.is_dir() or base.is_symlink():
            raise ValueError(f"Missing or linked directory {base}")
        for path in base.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Linked source {path}")
            if any(p.startswith(".") or p == "__pycache__" for p in path.relative_to(base).parts):
                continue
            if path.is_file() and path.suffix.lower() not in (".pyc", ".pyo"):
                files.append(path)
    result = {}
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or linked source {path}")
        data = path.read_bytes()
        if path.suffix.lower() == ".cmd":
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        result["ModelDesk/" + path.relative_to(ROOT).as_posix()] = data
    return result


def copy_runtime(out: ZipFile, info: ZipInfo, raw: bytes, source: ZipInfo):
    """Reuse the seed's exact Deflate stream to avoid host-specific zlib output."""
    # All pinned runtime entries have ordinary local headers with no extra
    # fields, data descriptors, encryption or Zip64. Check before slicing.
    header = source.FileHeader()
    start = source.header_offset
    end = start + len(header)
    if (source.flag_bits or source.extra or source.compress_type != ZIP_DEFLATED
            or raw[start:end] != header):
        raise ValueError(f"Unexpected seed header {source.filename}")
    info.compress_type = ZIP_DEFLATED
    info.CRC = source.CRC
    info.compress_size = source.compress_size
    info.file_size = source.file_size
    # ZipFile has no public compressed-copy method. Write the local record
    # and register it for the standard central directory emitted on close.
    info.header_offset = out.fp.tell()
    out.fp.write(info.FileHeader())
    out.fp.write(memoryview(raw)[end:end + source.compress_size])
    out.start_dir = out.fp.tell()
    out.filelist.append(info)
    out.NameToInfo[info.filename] = info


def package(seed=None):
    raw = seed_bytes(seed)
    files = sources()
    files.update(terminal_files())
    if __package__:
        from . import package_search
    else:
        import package_search
    for name, data in package_search.files().items():
        files['ModelDesk/runtime/search/'+name] = data
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as old, ZipFile(output, "w", compression=ZIP_STORED) as new:
        runtime = {f.filename: f for f in old.infolist()
                   if f.filename.startswith("ModelDesk/runtime/") and not f.is_dir()}
        names = sorted(runtime.keys() | files.keys())
        for name in names:
            info = ZipInfo(name, STAMP)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            if name.startswith('ModelDesk/runtime/search/'):
                new.writestr(info,files[name],compress_type=ZIP_DEFLATED,compresslevel=6)
            elif name in runtime:
                copy_runtime(new, info, raw, runtime[name])
            else:
                new.writestr(info, files[name])
    output.seek(0)
    with ZipFile(output) as archive:
        if archive.namelist() != names or archive.testzip() is not None:
            raise ValueError("Generated ZIP failed verification")
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, help="Local copy of the original v2.0.0 release ZIP")
    args = parser.parse_args()
    data = package(args.seed)
    digest = sha256(data).hexdigest()
    target = ROOT / "dist" / NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    target.with_suffix(".zip.sha256").write_bytes(f"{digest}  {NAME}\n".encode("ascii"))
    print(f"{target}  {len(data)} bytes  SHA-256 {digest}")


if __name__ == "__main__":
    main()
