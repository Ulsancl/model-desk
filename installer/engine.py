"""Model Desk one-click bootstrapper. All versions, hosts and destinations are fixed."""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import sys

from installer import configure, system_info, transfer
from installer.archives import check_cancel, checked_relative, directory, inspect_path, unpack
from installer.system_info import GIB

HERE = Path(__file__).resolve().parent
VERSIONS = json.loads((HERE/'versions.json').read_text('utf-8'))
TITLES = {'desk':'Model Desk '+system_info.DESK_SERIES, 'qwen':'Qwen4 · 35B', 'mistral':'Mistral 5 Nano · 95B',
          'glimmer':'Glimmer 1.5 · 30B'}
FOLDERS = dict(desk='desk',qwen='atomic',mistral='fast',glimmer='glimmer')
# Unpacked release sizes rounded up, in MiB. Also allow for cluster rounding and extraction.
EXPANDED = {
    'ModelDesk-windows-x64.zip': 650, 'qwen4-gufo-8060s-runtime.zip': 1550,
    'qwen4-agent-tools.zip': 540, 'mistral-shared-agent-tools.zip': 500,
    'mistral-native-runtime.zip': 400, 'mistral-vulkan-engine.zip': 100,
    'glimmer-runtime.zip': 680, 'glimmer-stock-vulkan-engine.zip': 100,
    'codex-io-v1.0.0.zip': 180, VERSIONS['glimmer']['device_data']['asset']: 100
}


@dataclass
class Item:
    model: str
    url: str
    spec: dict
    path: Path
    unpack_to: Path | None = None
    support_only: bool = False

    @property
    def size(self):
        return self.spec['size']

    @property
    def name(self):
        return self.spec.get('asset',self.path.name)


def sources_root():
    if getattr(sys,'frozen',False):
        return Path(sys._MEIPASS)/'payload'
    return HERE.parent/'build'/'payload'


def _remaining(item):
    info = inspect_path(item.path)
    if info:
        if not stat.S_ISREG(info.st_mode) or info.st_size != item.size:
            raise ValueError('기존 파일의 크기가 다릅니다. 백업 후 옮겨 주세요. '+str(item.path))
        return 0
    info = inspect_path(transfer.partial_path(item.path))
    if info and (not stat.S_ISREG(info.st_mode) or info.st_size>item.size):
        raise ValueError('이어받을 임시 파일을 확인하세요. '+str(item.path))
    return item.size-(info.st_size if info else 0)


def verify_desk(folder):
    names = ['Start.cmd','Terminal.cmd','center.py','desk_cli.py','static/index.html',
             'runtime/python.exe','runtime/node/node.exe','runtime/uv/uv.exe',
             'search_worker.py','runtime/search/searx/__init__.py']
    for name in names:
        entry = inspect_path(folder/name)
        if not entry or not stat.S_ISREG(entry.st_mode) or not entry.st_size:
            raise ValueError('Model Desk 설치 확인이 필요합니다. '+name)


class Engine:
    def __init__(self, roots=None, payload=None):
        self.roots = roots or system_info.directories()
        self.payload = payload or sources_root()
        self.log = self.roots['cache']/'install.log'
        self.index = {key:self._items(key) for key in TITLES}
        self.gpu_archive = next(i for i in self.index['qwen'] if i.name=='qwen4-gufo-8060s-runtime.zip')
        self.ready = False

    def _items(self,key):
        version = VERSIONS[key]
        url = f"https://github.com/Ulsancl/{version['repo']}/releases/download/{version['tag']}"
        if key == 'desk':
            manifest = dict(archives=[dict(version,target_root='desk')],files=[])
        else:
            raw = self.payload/version['repo']/'release-manifest.json'
            manifest = json.loads(raw.read_text('utf-8-sig'))
            if manifest['repo']!='Ulsancl/'+version['repo'] or manifest['tag']!=version['tag']:
                raise ValueError('릴리스 버전을 확인하세요. '+key)
        result = []
        for spec in manifest['archives']:
            root = self.roots[spec['target_root']]
            if spec.get('dest_subdir'):
                root = root / checked_relative(spec['dest_subdir'])
            cache = self.roots['cache']/'packages'/spec['sha256']
            if not cache.name.isalnum() or len(cache.name)!=64 or spec['asset'] not in EXPANDED:
                raise ValueError('지원하지 않는 설치 파일입니다.')
            result.append(Item(key,url,spec,cache,root))
        if key=='glimmer':
            data = version['device_data']
            cache = self.roots['cache']/'packages'/data['sha256']
            result.append(Item(key,data['url'],data,cache,self.roots['glimmer']/'native/therock'))
        for spec in manifest['files']:
            final = self.roots[spec['target_root']]/checked_relative(spec['dest_rel'])
            result.append(Item(key,url,spec,final))
        return result

    def _selection(self,selected):
        choices = set(selected)
        if 'desk' not in choices or choices.difference(TITLES):
            raise ValueError('설치할 프로그램을 확인해 주세요.')
        result, markers = {},set()
        for key in TITLES:
            if key not in choices:
                continue
            result[key] = []
            # In a partial install, fetch only the shared runtime ZIP, never
            # an unselected model's weights or launcher.
            if key=='mistral' and 'qwen' not in choices:
                result[key].append(replace(self.gpu_archive,model=key,support_only=True))
            for item in self.index[key]:
                # Qwen's agent tools are a superset of M5's. Chrome IO and Vulkan
                # are also shared. Deduplicate by installation root and sentinel.
                if item.unpack_to and item.spec.get('check_file'):
                    marker = item.unpack_to/checked_relative(item.spec['check_file'])
                    if marker in markers:
                        continue
                    markers.add(marker)
                result[key].append(item)
        return result

    def inspect(self):
        models = [dict(id=k,title=t,path=str(self.roots[FOLDERS[k]]),
                       size=sum(i.size for i in self.index[k])+(self.gpu_archive.size if k=='mistral' else 0)) for k,t in TITLES.items()]
        return dict(models=models,log=str(self.log),**system_info.hardware(self.roots))

    def plan(self,selected):
        errors = system_info.platform_errors()
        required = defaultdict(int)
        download = 0
        disks = []
        try:
            for key,items in self._selection(selected).items():
                for item in items:
                    for folder in reversed(item.path.parents):
                        inspect_path(folder)
                    needed = _remaining(item)
                    download += needed
                    required[item.path.anchor] += needed
                    if item.unpack_to and not item.support_only:
                        for folder in [*reversed(item.unpack_to.parents), item.unpack_to]:
                            inspect_path(folder)
                        required[item.unpack_to.anchor] += EXPANDED[item.name]*1024**2
                required[self.roots[FOLDERS[key]].anchor] += 64*1024**2
            for anchor,amount in required.items():
                problem = system_info.volume_error(anchor,precise='glimmer' in selected and self.roots['glimmer'].anchor==anchor)
                if problem:
                    errors.append(problem)
                    continue
                free = shutil.disk_usage(anchor).free
                need = amount+2*GIB
                disks.append(f"{anchor}   여유 {free/GIB:,.1f} GiB   ·   필요 {need/GIB:,.1f} GiB")
                if need>free:
                    errors.append(f'{anchor} 드라이브에 {(need-free)/GIB:,.1f} GiB 이상 추가로 확보하세요.')
        except (ValueError,OSError) as e:
            errors.append(str(e))
        return dict(download=download,disks=disks,errors=errors)

    def install(self,selected,emit,cancel):
        self.ready = False
        jobs = self._selection(selected)
        errors = self.plan(selected)['errors']
        if errors:
            raise ValueError('\n'.join(errors))
        directory(self.log.parent)
        previous = inspect_path(self.log)
        if previous and (previous.st_nlink!=1 or not stat.S_ISREG(previous.st_mode)):
            raise ValueError('설치 기록 경로를 확인하세요.')
        with self.log.open('a',encoding='utf-8') as log:
            def record(text):
                print(datetime.now().isoformat(timespec='seconds'),text,file=log,flush=True)
            record('START '+' '.join(jobs))
            try:
                warnings = self._install(jobs,emit,cancel,record)
            except InterruptedError:
                record('PAUSED')
                raise
            except Exception as e:
                record(f'ERROR {type(e).__name__} {e}')
                raise
            for text in warnings:
                record('WARNING '+text)
            record('DONE')
            self.ready = True
            return warnings

    def _install(self,jobs,emit,cancel,record):
        total = sum(i.size for items in jobs.values() for i in items)
        offset = 0
        warnings = []
        for key,items in jobs.items():
            def report(done,status,file=''):
                emit(dict(id=key,done=offset+done,total=total,status=status,file=file))
            for item in items:
                check_cancel(cancel)
                record(f'{key} {item.name}')
                transfer.fetch_file(item.url,item.spec,item.path,
                                    lambda n,s: report(n,s,item.name),cancel)
                offset += item.size
                if item.unpack_to and not item.support_only:
                    check_cancel(cancel)
                    record('EXTRACT '+str(item.unpack_to))
                    strip = 'ModelDesk/' if key=='desk' else ''
                    select = None
                    if item.name==VERSIONS['glimmer']['device_data']['asset']:
                        # Treat this AMD wheel as a ZIP. No install, import or
                        # executable payload. Only the matching BLAS data.
                        strip = '_rocm_sdk_libraries/'
                        select = lambda name: name.startswith((
                            strip+'bin/rocblas/library/gfx1151/',
                            strip+'bin/hipblaslt/library/gfx1151/'
                        )) or name==strip+'.kpack/blas_lib_gfx1151.kpack'
                    unpack(item.path,item.unpack_to,cancel,
                           lambda i,n:report(0,f'압축 해제 및 확인 · {i:,}/{n:,}', item.name),
                           strip=strip,select=select)
                    if item.spec.get('check_file'):
                        if not (item.unpack_to/checked_relative(item.spec['check_file'])).is_file():
                            raise ValueError('설치 확인 실패 · '+item.name)
            check_cancel(cancel)
            report(0,'설치 경로와 실행 파일 확인 중')
            if key == 'desk':
                verify_desk(self.roots['desk'])
            else:
                if key in ('mistral','glimmer'):
                    self._shared_runtime(key,cancel,report)
                warnings.extend(configure.configure(key,self.payload/VERSIONS[key]['repo'],self.roots))
                configure.verify(key,self.roots)
            report(0,'설치 완료')
            record('OK '+key)
        check_cancel(cancel)
        warnings.extend(system_info.shortcuts(self.roots,jobs))
        return warnings

    def _shared_runtime(self, key, cancel, report):
        # These four VC++ files are identical in Qwen and Glimmer. Supply
        # local copies beside the shared Vulkan binaries and Mistral engine.
        names = ('msvcp140.dll','msvcp140_atomic_wait.dll','vcruntime140.dll','vcruntime140_1.dll')
        targets = [next(i.unpack_to for i in self.index[key] if 'vulkan-engine' in i.name)]
        if key=='mistral':
            archive, prefix = self.gpu_archive.path,'gufo/q4-8060s-1224/'
            targets.append(self.roots['fast']/'native')
        else:
            archive = next(i.path for i in self.index[key] if i.name=='glimmer-runtime.zip')
            prefix = 'native/gufo2-long/runtime/'
            kit = self.roots['glimmer']/'native/therock'
            for rel in ('.kpack/blas_lib_gfx1151.kpack','bin/rocblas/library/gfx1151',
                        'bin/hipblaslt/library/gfx1151'):
                if not (kit/rel).exists():
                    raise ValueError('AMD GPU 데이터 확인 실패 · '+str(kit/rel))
        for target in targets:
            unpack(archive,target,cancel,
                   lambda i,n:report(0,f'공용 실행 파일 확인 · {i}/{n}'),
                   strip=prefix,select=lambda name:name.removeprefix(prefix) in names and name.startswith(prefix))
            if any(not (target/rel).is_file() for rel in names):
                raise ValueError('필수 공용 실행 파일이 없습니다. '+str(target))

    def launch(self):
        if not self.ready:
            raise ValueError('먼저 설치를 완료하세요.')
        folder = self.roots['desk']
        verify_desk(folder)
        os.startfile(str(folder/'Start.cmd'),cwd=str(folder))

    def open_log(self):
        if not self.log.is_file():
            raise ValueError('아직 설치 기록이 없습니다.')
        os.startfile(str(self.log))
