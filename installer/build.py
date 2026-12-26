"""Build the stand-alone Windows setup with pinned, verified model integration files."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from urllib.request import urlopen
from zipfile import ZipFile

BASE = Path(__file__).resolve().parent
PINS = json.loads((BASE/'versions.json').read_text('utf-8'))


def fingerprint(source):
    digest = sha256()
    files = {p.relative_to(source).as_posix():p for p in source.rglob('*')
             if '.git' not in p.relative_to(source).parts and p.is_file()}
    for rel in sorted(files):
        if files[rel].is_symlink():
            raise ValueError(rel)
        digest.update(rel.encode()+b'\0'+sha256(files[rel].read_bytes()).digest())
    return digest.hexdigest()


def sources(folder):
    for key, spec in PINS.items():
        if key == 'desk':
            continue
        name = spec['repo']
        path = folder/name
        url = 'https://codeload.github.com/Ulsancl/'+name+'/zip/'+spec['commit']
        if not path.exists():
            print('Fetching',name,flush=True)
            with urlopen(url,timeout=120) as response:
                data = response.read(64*1024**2)
            with ZipFile(BytesIO(data)) as archive:
                for entry in archive.infolist():
                    if entry.is_dir():
                        continue
                    rel = entry.filename.split('/',1)[1]
                    dest = path / rel
                    if ('\\' in rel or ':' in rel or '..' in rel.split('/') or
                        not dest.resolve().is_relative_to(path.resolve()) or
                        stat.S_ISLNK(entry.external_attr >> 16)):
                        raise ValueError(rel)
                    dest.parent.mkdir(parents=True,exist_ok=True)
                    with dest.open('xb') as f:
                        f.write(archive.read(entry))
        if fingerprint(path) != spec['tree_sha256']:
            raise ValueError('Source mismatch: '+name)
        print('Verified',name,spec['commit'],flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare-only',action='store_true')
    args = parser.parse_args()
    folder = BASE.parent/'build'/'payload'
    sources(folder)
    if not args.prepare_only:
        if sys.platform!='win32' or sys.maxsize<2**32:
            raise RuntimeError('Use 64-bit Windows Python.')
        subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--clean','--onefile',
                        '--windowed','--noupx','--name','ModelDesk-Setup-windows-x64',
                        '--paths',str(BASE.parent),'--icon',str(BASE/'desk.ico'),
                        '--add-data',str(folder)+':payload',
                        '--add-data',str(BASE/'versions.json')+':installer',
                        str(BASE/'main.py')],cwd=BASE.parent,check=True)
