"""End-to-end installer check. Real runtimes, small model stand-ins. No GPU use."""
from __future__ import annotations
from argparse import ArgumentParser
from pathlib import Path
from unittest.mock import patch
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from installer import engine, system_info
from desk_cli import Client
from guard import glimmer_missing
from model_hosts import _FILES


def check_server(roots):
    app = roots['desk']
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    python = app/'runtime/python.exe' if os.name=='nt' else sys.executable
    # Only start the center on loopback. Engine startup requires the real weights.
    proc = subprocess.Popen([str(python),'-B','-I','-X','utf8',str(app/'center.py'),'--port',str(port),
                             '--data',str(roots['local']/'ModelDesk'),'--no-open'],
                            env={**os.environ, 'LOCALAPPDATA':str(roots['local'])},cwd=app)
    try:
        for _ in range(120):
            if proc.poll() is not None:
                raise RuntimeError('Model Desk failed to start')
            try:
                api = Client(port)
                break
            except RuntimeError:
                time.sleep(.15)
        else:
            raise TimeoutError('No response')
        state = api('state')
        assert state['version']=='2.2.0'
        if os.name=='nt':
            from check_bundled_search import wait_ready
            search_port = wait_ready(api)
            assert state['prefs']['provider']=='searxng'
            print('Auto-started the installed SearXNG worker',flush=True)
        assert state['prefs']['memory'] and not state['memories']
        pk = api('memory_save', text='새 PC 테스트')['id']
        assert api('state')['memories'][0]['text']=='새 PC 테스트'
        api('memory_delete',id=pk)
        assert not api('state')['memories']
        subprocess.run([str(python),'-I','-B','-X','utf8','-c',
                        'import sys;sys.path.insert(0,sys.argv[1]);from prompt_toolkit import PromptSession',
                        str(app/'runtime/terminal')],cwd=app,timeout=40,check=True)
        session = subprocess.run([str(python),'-I','-B','-X','utf8',str(app/'desk_cli.py'),'--port',str(port)],
                       input='/help\n/quit\n',text=True,encoding='utf-8',capture_output=True,
                       cwd=app,timeout=40,check=True)
        assert '/image' in session.stdout,session.stdout
        # Windows Known Folders differ from the temporary profile used in this test.
        custom = {k:str(roots[engine.FOLDERS[k]]) for k in ('qwen','mistral','glimmer')}
        api('config',**{**state['config'],**custom})
        status = api('state')['models']
        assert all(s['installed'] for s in status.values()), status
        print('Model Desk boot and detection:',list(status),flush=True)
        api('quit')
        assert proc.wait(timeout=20)==0
        if os.name=='nt':
            from check_bundled_search import assert_stopped
            assert_stopped(search_port)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def run(folder, archives=None, desk_archive=None):
    home = folder/'테스트 PC'
    roots = system_info.directories(home,home/'Local',home/'Documents',home/'Desktop')
    roots['desktop'].mkdir(parents=True)
    payload = folder/'sources'
    shutil.copytree(engine.sources_root(),payload)
    app = engine.Engine(roots,payload)
    # Only the large GGUF files are substituted. All archives retain their
    # original release hashes, extraction and normal verification routines.
    meta = payload/engine.VERSIONS['glimmer']['repo']/'app/models/Q4_U.json'
    meta.write_text(json.dumps(dict(json.loads(meta.read_text('utf-8-sig')),size=4)),encoding='utf-8')
    for items in app._selection(engine.TITLES).values():
        for item in items:
            item.path.parent.mkdir(parents=True,exist_ok=True)
            if item.unpack_to is None:
                digest = hashlib.sha256(b'GGUF').hexdigest()
                item.spec.update(size=4,sha256=digest,parts=[dict(asset='fixture.gguf',size=4,sha256=digest)])
                item.path.write_bytes(b'GGUF')
            elif item.model == 'desk' and desk_archive:
                # Seed the regular installer cache. Keep the expected size and
                # digest from versions.json, even when testing before release.
                shutil.copyfile(desk_archive,item.path)
            elif archives:
                shutil.copyfile(archives/item.spec['sha256'],item.path)
    logged = set()
    def emit(event):
        key = event['id'],event['file']
        if key not in logged:
            print('Processing',key,flush=True)
            logged.add(key)
    with patch.object(system_info,'platform_errors',return_value=[]):
        warnings = app.install(list(engine.TITLES), emit, threading.Event())
        print('Warnings:',warnings,flush=True)
        assert all('com.local.chrome_io.json' in w and '.bak' in w for w in warnings), warnings
        assert (roots['fast']/'native/msvcp140.dll').is_file()
        assert b'sys.path.insert(0, str(HOME))' in (roots['fast']/'center/host_code.py').read_bytes()
        assert b'homekit=BASE' in (roots['glimmer']/'glimmer.py').read_bytes()
        assert (roots['glimmer']/'native/therock/bin/rocblas/library/gfx1151').is_dir()
        assert (roots['glimmer']/'native/therock/.kpack/blas_lib_gfx1151.kpack').stat().st_size==5073905
        assert (roots['models_root']/'Glimmer-Qwen4-벤치마크/engine/msvcp140.dll').is_file()
        if os.name=='nt':
            for root,name in [(roots['fast'],'center/host_code.py'),(roots['glimmer'],'glimmer.py')]:
                subprocess.run([str(root/'py/python.exe'),'-I','-B','-X','utf8','-c',
                                'import runpy,sys; runpy.run_path(sys.argv[1])',str(root/name)],
                               check=True,cwd=root,timeout=45)
        assert app.plan(engine.TITLES)['download']==0
        if os.name=='nt':
            assert (roots['desktop']/'Model Desk.lnk').is_file()
            assert (roots['desktop']/'Model Desk Terminal.lnk').is_file()
        assert not glimmer_missing(roots['glimmer'])
        for k,paths in _FILES.items():
            assert all((roots[engine.FOLDERS[k]]/p).is_file() for p in paths)
        check_server(roots)
        assert not app.install(list(engine.TITLES),emit,threading.Event())
        print('Repeat installation with cached releases passed.',flush=True)


if __name__=='__main__':
    parser = ArgumentParser()
    parser.add_argument('--archives',type=Path)
    parser.add_argument('--desk-archive',type=Path,help='Pre-release ZIP matching installer/versions.json')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp).resolve(),args.archives,args.desk_archive)
