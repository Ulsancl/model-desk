"""Own one process per Desk, never adopt another server or expose its credentials."""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time


@dataclass(frozen=True)
class LocalEndpoint:
    url: str
    token: str = field(repr=False)


@dataclass
class _Session:
    process: subprocess.Popen
    ready: threading.Event = field(default_factory=threading.Event)
    address: LocalEndpoint | None = None
    failed: bool = False


class SearchService:
    def __init__(self, root: Path, directory: Path, python=None):
        self.root = root
        self.directory = directory
        self.python = str(python or sys.executable)
        self._lock = threading.RLock()
        self._session = None
        self._external = ''
        self._closed = False
        self._failed = False

    def available(self):
        return ((self.root/'search_worker.py').is_file()
                and (self.root/'runtime/search/searx/__init__.py').is_file())

    def configure(self, prefs):
        with self._lock:
            if self._closed:
                return
            self._external = '' if prefs['managed_search'] else prefs['searxng']
            if self._external or not self.available():
                self._stop()
                return
            s = self._session
            if s and not s.failed and s.process.poll() is None:
                return
            self._stop()
            self._failed = False
            try:
                self.directory.mkdir(parents=True,exist_ok=True)
                tmp = tempfile.TemporaryDirectory(dir=self.directory, prefix='session-',ignore_cleanup_errors=True)
                env = dict(os.environ, TEMP=tmp.name, TMP=tmp.name, TMPDIR=tmp.name)
                try:
                    proc = subprocess.Popen(
                        [self.python,'-I','-B','-X','utf8',str(self.root/'search_worker.py')],
                        env=env,cwd=self.root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                except OSError:
                    tmp.cleanup()
                    raise
            except OSError:
                self._failed = True
                return
            self._session = _Session(proc)
            threading.Thread(target=self._monitor,args=(self._session,tmp),daemon=True).start()

    @staticmethod
    def _probe(address):
        port = int(address.url.rsplit(':',1)[-1])
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
        try:
            conn.request('GET','/healthz',headers={'X-Desk-Search':address.token})
            response = conn.getresponse()
            if response.status != 200 or response.read(3)!=b'OK':
                raise ValueError('Unexpected health response')
        finally:
            conn.close()

    def _monitor(self, session, tmp):
        proc = session.process

        def timeout():
            if not session.ready.is_set() and proc.poll() is None:
                proc.kill()

        timer = threading.Timer(60,timeout)
        timer.daemon = True
        timer.start()
        try:
            try:
                info = json.loads(proc.stdout.readline(512))
                port, token = info['port'],info['token']
                if type(port) is not int or not 1024<=port<=65535 or not re.fullmatch('[0-9a-f]{64}',token):
                    raise ValueError('Bad startup response')
                address = LocalEndpoint('http://127.0.0.1:'+str(port),token)
                self._probe(address)
                session.address = address
            except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):
                session.failed = True
                if proc.poll() is None:
                    proc.kill()
            finally:
                timer.cancel()
                session.ready.set()
            proc.wait()
        finally:
            proc.stdout.close()
            proc.stdin.close()
            tmp.cleanup()

    def view(self):
        with self._lock:
            s = self._session
            url = ''
            if self._external:
                state, text, url = 'external', '기존 로컬 서버 사용', self._external
            elif self._failed or (s and (s.failed or s.process.poll() is not None)):
                state, text = 'error', '내장 검색 시작 실패 · 검색 설정을 다시 저장하거나 제어센터를 재실행하세요.'
            elif not s:
                state, text = 'missing', '내장 검색이 포함된 Windows 패키지를 확인하세요.'
            elif not s.address:
                state, text = 'starting', '내장 SearXNG 시작 중'
            else:
                state, text, url = 'ready', '내장 SearXNG 실행 중', s.address.url
            return dict(status=state, detail=text, endpoint=url, managed=not self._external)

    def endpoint(self, cancel=None):
        with self._lock:
            if self._external:
                return self._external
            session = self._session
        if session:
            deadline = time.monotonic()+60
            while not session.ready.wait(.1):
                if cancel and cancel.is_set():
                    raise InterruptedError('웹 검색을 취소했습니다.')
                if time.monotonic()>deadline:
                    break
            if session.address and session.process.poll() is None:
                return session.address
        raise RuntimeError(self.view()['detail'])

    def _stop(self):
        current, self._session = self._session, None
        if current:
            proc = current.process
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)

    def close(self):
        with self._lock:
            self._closed = True
            self._stop()
