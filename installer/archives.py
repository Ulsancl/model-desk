"""Extract only verified release archives, preserving any existing PC data."""
from __future__ import annotations
import os
from pathlib import Path, PureWindowsPath
import stat
import tempfile
import zipfile

BLOCK = 1024**2


def check_cancel(cancel):
    if cancel.is_set():
        raise InterruptedError('일시정지했습니다. 같은 항목으로 다시 시작하면 이어받습니다.')


def checked_relative(name):
    parts = name.replace('\\','/').split('/')
    if any(not p or p in ('.','..') or p.endswith((' ','.')) or
           any(ord(c)<32 or c in ':*?"<>|' for c in p) or
           PureWindowsPath(p).is_reserved() for p in parts):
        raise ValueError('잘못된 파일 경로입니다. '+name)
    return Path(*parts)


def inspect_path(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0) & 0x400:
        raise ValueError('링크 또는 연결된 경로는 설치에 사용할 수 없습니다. '+str(path))
    return st


def directory(folder):
    for p in [*reversed(folder.parents),folder]:
        info = inspect_path(p)
        if info is None:
            p.mkdir(exist_ok=True)
            info = inspect_path(p)
        if info is None or not stat.S_ISDIR(info.st_mode):
            raise ValueError('폴더가 아닙니다. '+str(p))


def _same(source, dest, cancel):
    with dest.open('rb') as old:
        while True:
            check_cancel(cancel)
            chunk = source.read(BLOCK)
            if chunk != old.read(BLOCK):
                return False
            if not chunk:
                return True


def _extract(source, target, item, cancel):
    current = inspect_path(target)
    if current:
        if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
            raise ValueError('일반 파일이 아닙니다. '+str(target))
        if current.st_size == item.file_size and _same(source,target,cancel):
            return
        # The source installers localize this one file after extraction.
        if target.name == 'com.local.chrome_io.json':
            return
        raise ValueError('기존 파일과 설치본이 다릅니다. 파일을 백업한 후 해당 경로에서 옮겨 주세요. '+str(target))
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent,delete=False,prefix='.mdsetup-') as output:
            temp = Path(output.name)
            while True:
                check_cancel(cancel)
                chunk = source.read(BLOCK)
                if not chunk:
                    break
                output.write(chunk)
            if output.tell()!=item.file_size:
                raise ValueError('압축 파일 길이 오류 · '+item.filename)
        if os.name=='nt':
            temp.rename(target)  # Windows refuses to overwrite a racing creator.
        else:
            os.link(temp,target)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def unpack(archive, target, cancel, report, strip='', max_bytes=4*1024**3, select=None):
    directory(target)
    with zipfile.ZipFile(archive) as z:
        plan, names, size = [], set(), 0
        for item in z.infolist():
            check_cancel(cancel)
            if stat.S_ISLNK(item.external_attr>>16) or item.flag_bits & 1:
                raise ValueError('링크 또는 암호화된 항목이 있습니다.')
            if item.is_dir():
                continue
            if select is not None and not select(item.filename):
                continue
            if strip and not item.filename.startswith(strip):
                raise ValueError('압축 파일의 최상위 폴더가 다릅니다.')
            rel = checked_relative(item.filename[len(strip):])
            key = str(rel).casefold()
            size += item.file_size
            if key in names or size>max_bytes or len(names)>=50000:
                raise ValueError('압축 파일의 중복 경로나 용량을 확인해 주세요.')
            names.add(key)
            plan.append((item,target/rel))
        if not plan:
            raise ValueError('압축 파일이 비어 있습니다.')
        ready = set()
        for i,(item,path) in enumerate(plan,1):
            check_cancel(cancel)
            if path.parent not in ready:
                directory(path.parent)
                ready.add(path.parent)
            if i==1 or i%100==0 or i==len(plan):
                report(i,len(plan))
            with z.open(item) as stream:
                _extract(stream,path,item,cancel)
