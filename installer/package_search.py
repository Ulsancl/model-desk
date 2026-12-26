"""Assemble pinned Windows x64 SearXNG from published wheels and corresponding source."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import stat
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / 'build' / 'search'
COMMIT = '351ea65e19c2849dfb6538d44c242e0ac6a489d4'
SOURCE = 'https://codeload.github.com/searxng/searxng/zip/' + COMMIT
DIGEST = '537a6a19816c9c11afd0ff7fa97a5fbd311f4ee4b7cd7fb470b1a6dbcedbe530'
PATCH_NOTICE = b'# Model Desk, 2026-12-26: omit Unix-only account names from Valkey errors on Windows.\n'


def verified(name, url, digest):
    path = CACHE / name
    if path.is_file():
        data = path.read_bytes()
    else:
        with urlopen(url, timeout=120) as response:
            data = response.read(48 * 1024**2)
    if sha256(data).hexdigest() != digest:
        raise ValueError('SHA-256 mismatch: ' + name)
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=CACHE) as work:
            temporary = Path(work)/name
            temporary.write_bytes(data)
            temporary.replace(path)
    return data


def dependency(item):
    path = item['wheel']
    return verified(path.split('/')[-1], 'https://files.pythonhosted.org/packages/'+path, item['sha256'])


def portable(path, data):
    if path == 'searx/valkeydb.py':
        old = b'        _pw = pwd.getpwuid(os.getuid())\n'
        assert old in data
        data = data.replace(b'import pwd\n', PATCH_NOTICE).replace(old, b'')
        data = data.replace(b'[%s (%s)] ', b'').replace(b', _pw.pw_name, _pw.pw_uid', b'')
    return data


def files(windows=True):
    CACHE.mkdir(parents=True,exist_ok=True)
    files, paths = {}, set()

    def add(path, data):
        name = path.casefold()
        if (name in paths or '\\' in path or ':' in path or
                any(part in ('','.','..') or part.endswith((' ','.')) or PureWindowsPath(part).is_reserved()
                    for part in path.split('/'))):
            raise ValueError('Unsafe or duplicate package file: '+path)
        paths.add(name)
        files[path] = data

    source = verified('searxng-351ea65e.zip',SOURCE,DIGEST)
    # Include the complete corresponding upstream source, notices and modification
    # recipe. The worker is a separate GPL-compatible program, run over loopback.
    add('corresponding-source/searxng-351ea65e.zip',source)
    for name in ('package_search.py','search-lock.json','search-settings.yml'):
        add('corresponding-source/'+name,(HERE/name).read_bytes())
    with ZipFile(BytesIO(source)) as archive:
        for member in archive.infolist():
            rel = member.filename.removeprefix('searxng-'+COMMIT+'/')
            if member.is_dir() or not (rel.startswith('searx/') or rel in ('LICENSE','AUTHORS.rst')):
                continue
            if stat.S_ISLNK(member.external_attr>>16):
                raise ValueError('Unexpected symlink: '+rel)
            add(rel, portable(rel,archive.read(member)))
    add('searx/version_frozen.py', (
        '# SPDX-License-Identifier: AGPL-3.0-or-later\n'
        'VERSION_STRING = VERSION_TAG = "2026.12.26+351ea65e"\n'
        'DOCKER_TAG = "2026.12.26-351ea65e"\n'
        'GIT_URL = "https://github.com/searxng/searxng"\n'
        f'GIT_BRANCH = "{COMMIT}"\n').encode())
    add('desk-settings.yml',(HERE/'search-settings.yml').read_bytes())
    if windows:
        pins = json.loads((HERE/'search-lock.json').read_text('utf8'))
        with ThreadPoolExecutor(max_workers=6) as pool:
            for data in pool.map(dependency, pins):
                with ZipFile(BytesIO(data)) as wheel:
                    for member in wheel.infolist():
                        if member.is_dir():
                            continue
                        if stat.S_ISLNK(member.external_attr>>16) or '.data/' in member.filename:
                            raise ValueError('Unexpected wheel layout: '+member.filename)
                        add(member.filename,wheel.read(member))
    return files


if __name__=='__main__':
    entries = files()
    print('Verified SearXNG',COMMIT,len(entries),'files',sum(map(len,entries.values())),'bytes')
