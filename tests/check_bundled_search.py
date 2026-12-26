"""Exercise the real packaged Desk + SearXNG from a temporary profile. Opt in to a public query."""
from argparse import ArgumentParser
import http.client
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from desk_cli import Client


def wait_ready(api):
    deadline = time.monotonic()+70
    while time.monotonic()<deadline:
        status = api('pulse')['search']
        if status['status']=='starting':
            time.sleep(.25)
            continue
        assert status['managed'] and status['status']=='ready',status
        address = status['endpoint']
        assert address.startswith('http://127.0.0.1:')
        port = int(address.rsplit(':',1)[-1])
        conn = http.client.HTTPConnection('127.0.0.1',port,timeout=5)
        try:
            conn.request('GET','/search?format=json&q=private')
            assert conn.getresponse().status==403
        finally:
            conn.close()
        return port
    raise TimeoutError('SearXNG startup')


def assert_stopped(port):
    for _ in range(60):
        with socket.socket() as sock:
            sock.settimeout(.25)
            if sock.connect_ex(('127.0.0.1',port)):
                return
        time.sleep(.1)
    raise AssertionError('Orphaned SearXNG')


def run(app, python, live):
    with tempfile.TemporaryDirectory() as temp, socket.socket() as occupied:
        try:
            occupied.bind(('127.0.0.1',8888))
            occupied.listen()
        except OSError:
            pass  # An existing local server already owns the conventional port.
        data = Path(temp)/'센터 테스트'
        for force in (False,True):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0))
                port = sock.getsockname()[1]
            process = subprocess.Popen([str(python),'-B','-I','-X','utf8',str(app/'center.py'),
                                        '--no-open','--data',str(data),'--port',str(port)], cwd=app)
            try:
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError('Center startup failed')
                    try:
                        api = Client(port)
                        break
                    except RuntimeError:
                        time.sleep(.15)
                else:
                    raise TimeoutError('Desk startup')
                state = api('state')
                assert state['prefs']['provider']=='searxng' and state['prefs']['managed_search']
                worker = wait_ready(api)
                assert worker!=8888
                if force:
                    process.kill()
                else:
                    if live:
                        task = api('tool',action='searxng',query='Python documentation')
                        for _ in range(100):
                            job = api('job',**task)
                            if not job['active']:
                                break
                            time.sleep(.25)
                        assert 'https://' in job['result'].get('text',''),job['result']
                        print('Search via the running center:',job['result']['text'][:140], flush=True)
                    api('prefs',managed_search=False,searxng='http://127.0.0.1:8888')
                    assert api('pulse')['search']['status']=='external'
                    assert_stopped(worker)
                    api('prefs',managed_search=True)
                    worker = wait_ready(api)
                    api('quit')
                process.wait(timeout=12)
                assert_stopped(worker)
                print('SearXNG exited with owner, forced =',force,flush=True)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=12)


if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('app', type=Path)
    parser.add_argument('--python',type=Path)
    parser.add_argument('--live',action='store_true',help='Submit a public sample query')
    args=parser.parse_args()
    app=args.app.resolve()
    run(app,args.python.absolute() if args.python else app/'runtime/python.exe',args.live)
