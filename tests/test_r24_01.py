"""Exercise Glimmer preflight without a network, a model or a database."""
from contextlib import ExitStack
import http.client
import io
import json
import threading
import unittest
from unittest.mock import Mock, patch

import capacity
from center import Desk
from glimmer_bridge import GlimmerBridge
from streaming import Cancelled


def response(data, status=200, missing=0):
    body = json.dumps(data).encode()
    wire = f"HTTP/1.1 {status} Mock\r\nContent-Length: {len(body)+missing}\r\n\r\n".encode()
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(wire + body)
    result = http.client.HTTPResponse(sock)
    result.begin()
    return result


class GlimmerDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.desk = Mock(cfg=dict(native=False, max_tokens=512), job={}, lock=threading.RLock(),
                         prefs=dict(memory=False, searxng=''), cancel=threading.Event())
        self.desk.status.return_value = dict(online=True, owned=True)
        self.desk.model_profiles.return_value = dict(glimmer=dict(default='low'))
        self.desk.db.history.return_value = []
        self.desk.db.commit_turn.return_value = {}
        self.desk.generate.return_value = (dict(text='모의 응답'), 0.2)
        self.desk.glimmer = GlimmerBridge()
        worker = Mock(ready=True, bench=dict(port=12345, api_key='private-test-token'))
        worker.proc.poll.return_value = None
        self.desk.glimmer._worker = worker
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch('center.AutoTools')).return_value.run.return_value = dict(
            context='', references=[])
        self.conn = stack.enter_context(patch('glimmer_bridge.http.client.HTTPConnection')).return_value
        self.clock = stack.enter_context(patch('glimmer_bridge.time')).monotonic
        self.clock.return_value = 0
        self.poll = stack.enter_context(patch('glimmer_bridge.select.select', return_value=([1], [], [])))
        self.counted = dict(input_tokens=4000, context_length=4096)
        self.conn.getresponse.side_effect = lambda: response(self.counted)

    def chat(self):
        return Desk.chat(self.desk, 'glimmer', dict(question='비공개 질문'))

    def assert_held(self, error=TimeoutError):
        with self.assertRaisesRegex(error, '다시 시도') as caught:
            self.chat()
        self.assertNotIn('private-test-token', str(caught.exception))
        self.assertNotIn('비공개 질문', str(caught.exception))
        self.desk.generate.assert_not_called()
        self.desk.db.commit_turn.assert_not_called()
        self.conn.close.assert_called()

    def test_delayed_count_blocks_generation_even_if_readable_at_deadline(self):
        for readable in ([], [1]):
            with self.subTest(readable=bool(readable)):
                def late(*args):
                    self.clock.return_value += 10.01
                    return readable, [], []
                self.poll.side_effect = late
                self.assert_held()
        self.poll.side_effect = None
        with self.assertRaisesRegex(ValueError, '문맥'):
            self.chat()
        self.desk.generate.assert_not_called()
        self.counted['input_tokens'] = 3584
        self.chat()
        self.desk.generate.assert_called_once()

    def test_unsupported_endpoint_still_allows_chat(self):
        self.conn.getresponse.side_effect = lambda: response({}, 404)
        self.chat()
        self.desk.generate.assert_called_once()

    def test_complete_but_unsupported_metadata_does_not_disclose_server_text(self):
        self.conn.getresponse.side_effect = lambda: response(dict(error='private-test-token'))
        row = capacity.count('glimmer', [dict(role='user', content='비공개 질문')], 'low',
                             status=self.desk.status('glimmer'), glimmer=self.desk.glimmer)
        self.assertIsNone(row['input_tokens'])
        self.assertEqual(row['source'], '계수 미확인')
        self.assertNotIn('private-test-token', str(row))
        self.assertNotIn('비공개 질문', str(row))

    def test_socket_timeout_and_server_timeout(self):
        self.conn.getresponse.side_effect = TimeoutError('private-test-token 비공개 질문')
        self.assert_held()
        for code in (408, 504):
            self.conn.getresponse.side_effect = lambda: response({}, code)
            self.assert_held()

    def test_headers_arriving_after_deadline_do_not_start_body_read(self):
        result = response(self.counted)
        result.read = Mock(wraps=result.read)

        def slow_headers():
            self.clock.return_value = 10.01
            return result

        self.conn.getresponse.side_effect = slow_headers
        self.assert_held()
        result.read.assert_not_called()

    def test_body_finishing_after_deadline_cannot_approve_generation(self):
        result = response(dict(input_tokens=1, context_length=4096))
        read = result.read

        def slow_read(size):
            self.clock.return_value = 10.01
            return read(size)

        result.read = slow_read
        self.conn.getresponse.side_effect = [result]
        self.assert_held()

    def test_bridge_timeout_does_not_expose_engine_text(self):
        with patch.object(self.desk.glimmer, 'input_tokens',
                          side_effect=TimeoutError('private-test-token 비공개 질문')):
            with self.assertRaisesRegex(TimeoutError, '다시 시도') as caught:
                self.chat()
        self.assertNotIn('private-test-token', str(caught.exception))
        self.assertNotIn('비공개 질문', str(caught.exception))
        self.desk.generate.assert_not_called()

    def test_timeout_on_slot_lookup_also_prevents_probe_generation(self):
        self.conn.getresponse.side_effect = [response(dict(input_tokens=4000)), TimeoutError()]
        with self.assertRaisesRegex(TimeoutError, '다시 시도'):
            capacity.probe(self.desk, dict(model='glimmer', approved=True))
        self.desk.generate.assert_not_called()

    def test_transport_truncation_even_with_parseable_json(self):
        self.conn.getresponse.side_effect = lambda: response(self.counted, missing=3)
        self.assert_held(RuntimeError)
        self.conn.getresponse.side_effect = http.client.IncompleteRead(b'private-test-token')
        self.assert_held(RuntimeError)

    def test_cancel_wins_over_timeout_and_next_request_can_count(self):
        def abort():
            self.clock.return_value = 10.01
            self.desk.cancel.set()
            raise TimeoutError()
        self.conn.getresponse.side_effect = abort
        with self.assertRaises(Cancelled):
            self.chat()
        self.desk.cancel.clear()
        self.conn.getresponse.side_effect = lambda: response(self.counted)
        with self.assertRaisesRegex(ValueError, '문맥'):
            self.chat()
        self.desk.generate.assert_not_called()
