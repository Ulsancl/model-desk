"""Exercise the real managed search parent, worker and Desk without Internet or a GPU."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import center
from integrations import PREFS
from search_service import LocalEndpoint, SearchService
from search_worker import protected
from vault import Vault
import web_tools


# Stand in for only the two third-party modules. The isolated subprocess still
# runs production search_worker.py and serves real HTTP on an ephemeral port.
_WAITRESS = """
import socket
from wsgiref.simple_server import make_server

def create_server(app, *, host, port, **kwargs):
    assert host == '127.0.0.1' and port == 0
    socket.getfqdn = lambda machine: machine  # No reverse DNS in tests
    http = make_server(host, port, app)
    http.effective_port = http.server_port
    http.run = http.serve_forever
    return http
"""
_APP = """
import json, os, tempfile
from pathlib import Path
from urllib.parse import parse_qs

assert len(os.environ['SEARXNG_SECRET']) == 64
assert 'SEARXNG_PUBLIC_INSTANCE' not in os.environ
assert Path(tempfile.gettempdir()).name.startswith('session-')
Path(tempfile.gettempdir(), 'worker-cache').write_text('local')

def app(env, respond):
    assert 'HTTP_X_DESK_SEARCH' not in env
    if env['PATH_INFO'] == '/healthz':
        body = b'OK'
    else:
        assert env['PATH_INFO'] == '/search'
        query = parse_qs(env['QUERY_STRING'])['q'][0]
        row = dict(title=query, content='검색 결과', url='https://example.org/document')
        body = json.dumps(dict(results=[row])).encode()
    respond('200 OK', [('Content-Length', str(len(body))), ('Content-Type', 'application/json')])
    return [body]
"""


def request(address, path, token=None):
    conn = http.client.HTTPConnection('127.0.0.1', urlsplit(address.url).port, timeout=4)
    try:
        conn.request('GET', path, headers={'X-Desk-Search':token} if token else {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


class SearchServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='검색 환경 ')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base/'앱'
        self.data = self.base/'보관함'
        libraries = self.root/'runtime/search'
        self.searx = libraries/'searx'
        self.searx.mkdir(parents=True)
        shutil.copyfile(Path(__file__).resolve().parents[1]/'search_worker.py', self.root/'search_worker.py')
        (libraries/'waitress.py').write_text(_WAITRESS, encoding='utf-8')
        (self.searx/'__init__.py').touch()
        (self.searx/'engines.py').write_text("engines = {'fixture': True}", encoding='utf-8')
        (self.searx/'webapp.py').write_text(_APP, encoding='utf-8')
        self.service = SearchService(self.root, self.data/'sessions')
        self.addCleanup(self.close_service, self.service)

    def close_service(self, service):
        service.close()
        # The monitor removes its private temp folder after the process exits.
        deadline = time.monotonic() + 5
        while any(service.directory.glob('session-*')) and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertFalse(list(service.directory.glob('session-*')))

    def desk(self):
        with patch.object(center, 'ROOT', self.root):
            desk = center.Desk(self.data)
        self.addCleanup(self.close_service, desk.search)
        self.addCleanup(desk.close)
        desk.status = Mock(return_value=dict(installed=True, online=True, owned=False))
        desk.hosts.chat = Mock(return_value={'text': '답변'})
        desk.tools.status = Mock(return_value={})
        return desk

    def test_parent_authenticated_probe_query_and_cleanup(self):
        with patch.dict('os.environ', SEARXNG_PUBLIC_INSTANCE='true'):
            self.service.configure(PREFS)
        address = self.service.endpoint()
        self.assertIsInstance(address, LocalEndpoint)
        self.assertEqual(self.service.view()['status'], 'ready')
        self.assertNotIn(address.token, repr(address))
        self.assertNotIn(address.token, json.dumps(self.service.view()))
        self.assertEqual(request(address, '/healthz', address.token), (200, b'OK'))
        for path in ('/healthz', '/search?q=a&format=json'):
            for wrong in (None, 'wrong'):
                self.assertEqual(request(address, path, wrong)[0], 403)
        self.assertEqual(web_tools.search('서울 & 강릉', 'searxng', address)[0]['title'], '서울 & 강릉')
        self.assertEqual(len(list(self.service.directory.glob('session-*/worker-cache'))), 1)
        process = self.service._session.process
        self.close_service(self.service)
        self.assertIsNotNone(process.poll())
        self.service.configure(PREFS)
        self.assertIsNone(self.service._session)

    def test_worker_rejects_unrelated_client_method_path_or_query_shape(self):
        key = 'a'*64
        wsgi = Mock()
        handler = protected(wsgi, key)
        valid = dict(PATH_INFO='/search', QUERY_STRING='q=a&format=json', HTTP_X_DESK_SEARCH=key,
                     REQUEST_METHOD='GET', REMOTE_ADDR='127.0.0.1')
        for change in [dict(REMOTE_ADDR='192.0.2.1'), dict(REMOTE_ADDR='::1'), dict(REQUEST_METHOD='POST'),
                       dict(PATH_INFO='/query'), dict(PATH_INFO='/config'), dict(HTTP_X_DESK_SEARCH='한글'),
                       *[dict(QUERY_STRING=query) for query in (
                           'q=1', 'q=a&format=html', 'q=2&q=3&format=json', 'q=%20&format=json',
                           'q=a&format=json&engines=unsafe', 'q='+'x'*501+'&format=json')]]:
            with self.subTest(change=change):
                respond = Mock()
                handler(dict(valid, **change), respond)
                self.assertEqual(respond.call_args.args[0], '403 Forbidden')
        wsgi.assert_not_called()

    def test_switch_stops_only_our_worker_and_restarts_with_a_new_token(self):
        self.service.configure(PREFS)
        first = self.service.endpoint()
        owned = self.service._session.process
        self.service.configure(PREFS)
        self.assertIs(owned, self.service._session.process)
        # A separate session is stand-in for a pre-existing service.
        other = SearchService(self.root, self.data/'external')
        self.addCleanup(self.close_service, other)
        other.configure(PREFS)
        external = other.endpoint()
        self.service.configure(dict(PREFS, managed_search=False, searxng=external.url))
        self.assertIsNotNone(owned.poll())
        self.assertEqual(self.service.endpoint(), external.url)
        self.assertEqual(self.service.view()['status'], 'external')
        self.assertIsNone(self.service._session)
        self.service.configure(PREFS)
        self.assertNotEqual(first.token, self.service.endpoint().token)
        self.close_service(self.service)
        self.assertEqual(request(external, '/healthz', external.token)[0], 200)

    def test_bad_health_or_handshake_cannot_be_adopted(self):
        (self.searx/'webapp.py').write_text(_APP.replace("b'OK'", "b'wrong'"), encoding='utf-8')
        self.service.configure(PREFS)
        with self.assertRaises(RuntimeError):
            self.service.endpoint()
        self.assertEqual(self.service.view()['status'], 'error')
        for info in (dict(port=80,token='a'*64), dict(port=18888,token='bad')):
            (self.root/'search_worker.py').write_text(f"print({json.dumps(info)!r})", encoding='utf-8')
            with patch.object(self.service, '_probe') as probe:
                self.service.configure(PREFS)
                with self.assertRaises(RuntimeError):
                    self.service.endpoint()
                probe.assert_not_called()

    def test_startup_cancellation_and_missing_runtime(self):
        (self.root/'search_worker.py').write_text("import sys; sys.stdin.buffer.read(1)", encoding='utf-8')
        self.service.configure(PREFS)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            self.service.endpoint(cancel)
        (self.searx/'__init__.py').unlink()
        self.service.configure(PREFS)
        self.assertEqual(self.service.view()['status'], 'missing')
        with self.assertRaises(RuntimeError):
            self.service.endpoint()

    def test_external_settings_migrate_and_reject_nonlocal_endpoints(self):
        external = 'http://127.0.0.1:19090'
        Vault(self.data).prefs({}, dict(provider='searxng', searxng=external))
        desk = self.desk()
        desk.search.configure(desk.prefs)
        self.assertFalse(desk.prefs['managed_search'])
        self.assertEqual(desk.search.endpoint(), external)
        self.assertIsNone(desk.search._session)
        for bad in ('https://example.com:8888', 'http://127.0.0.1:8888@elsewhere.invalid', 'file:///private'):
            with self.assertRaises(ValueError):
                desk.dispatch('prefs', dict(managed_search=False, searxng=bad))
            with patch.object(web_tools, '_fetch') as fetch, self.assertRaises(ValueError):
                web_tools.search('query', 'searxng', LocalEndpoint(bad, 'b'*64))
            fetch.assert_not_called()
        self.assertEqual(desk.db.prefs({})['searxng'], external)

    def test_desk_web_answer_never_persists_session_key(self):
        desk = self.desk()
        self.assertEqual(desk.prefs['provider'], 'searxng')
        desk.dispatch('prefs', dict(managed_search=True))
        address = desk.search.endpoint()
        result = desk.chat('qwen', dict(question='내용?', options=dict(
            provider='searxng', web_query='웹 근거', searxng='https://ignored.invalid:8000')))
        self.assertIn('검색 결과', str(desk.hosts.chat.call_args))
        direct = desk.run_tool(dict(action='searxng', query='직접 조회'))
        self.assertIn('직접 조회', direct['text'])
        for obj in (result, direct, desk.db.history(result['thread']), desk.db.prefs({}),
                    *(desk.dispatch(op,{}) for op in ('job','state','pulse'))):
            self.assertNotIn(address.token, json.dumps(obj, ensure_ascii=False))
        self.assertNotIn(address.token, str(desk.hosts.chat.call_args))
        for db in self.data.glob('desk.sqlite3*'):
            self.assertNotIn(address.token.encode(), db.read_bytes())

    def test_failed_service_does_not_prevent_an_ordinary_chat(self):
        desk = self.desk()
        desk.search.python = str(self.root/'missing-python.exe')
        desk.dispatch('prefs', dict(managed_search=True))
        self.assertEqual(desk.search.view()['status'], 'error')
        result = desk.chat('qwen', dict(question='오프라인 질문'))
        self.assertEqual(desk.db.history(result['thread'])[0]['answer'], '답변')
        self.assertEqual(desk.hosts.chat.call_count, 1)


if __name__ == '__main__':
    unittest.main()
