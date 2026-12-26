"""실제 엔진을 띄우지 않고 Glimmer 사전 계수와 응답 usage를 대조한다."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import Mock, patch

import capacity
from glimmer_bridge import GlimmerBridge
import model_hosts
from mock_lab import serve
from streaming import Cancelled, stream_chat
from test_vision import png
import vision


class CountHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, value):
        if self.headers.get("Authorization") != "Bearer mock-key":
            status, value = 401, {}
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.reply(200, self.server.slots)

    def do_POST(self):
        self.server.paths.append(self.path)
        self.server.received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.started.set()
        self.server.release.wait(4)
        self.reply(self.server.status, self.server.result)


class GlimmerCountTests(unittest.TestCase):
    def setUp(self):
        self.messages = [dict(role="system", content="간결하게 답하세요."),
                         dict(role="user", content="한글 코드\nprint('모의 질문')")]
        self.status = dict(owned=True, online=True)
        self.bridge = GlimmerBridge()
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), CountHandler)
        server.paths = []
        server.status, server.result, server.slots = 200, {"input_tokens": 37}, [{"n_ctx": 4096}]
        server.started, server.release = threading.Event(), threading.Event()
        server.release.set()
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        worker = Mock(ready=True, bench=dict(port=server.server_port, api_key="mock-key"))
        worker.proc.poll.return_value = None
        self.bridge._worker = worker

    def count(self, **kwargs):
        return capacity.count("glimmer", self.messages, "high", status=self.status,
                              glimmer=self.bridge, **kwargs)

    def test_context_from_slot_with_private_headers_and_exact_chat_body(self):
        row = self.count(native=True, max_tokens=256)
        self.assertEqual(self.server.paths, ["/v1/chat/completions/input_tokens", "/slots"])
        self.assertEqual(row, dict(bytes=len(json.dumps(self.messages, ensure_ascii=False).encode()),
                                   input_tokens=37, context_tokens=4096, remaining_tokens=4059,
                                   source="엔진 사전 계수"))
        with patch("streaming.stream_chat") as stream:
            self.bridge.chat(self.messages, "high", 256, True, on_event=lambda _: None)
        self.assertEqual(self.server.received, stream.call_args.args[1])
        self.assertEqual(self.server.received["model"], "local-glimmer")
        self.assertNotIn("mock-key", str(self.server.received))
        self.assertNotIn("stream", self.server.received)
        self.assertNotIn("stream_options", self.server.received)

    def test_missing_ambiguous_or_exhausted_context(self):
        for slots in ([], [{"n_ctx": True}], [{"n_ctx": 0}], [{"n_ctx": 512}] * 2, b"{"):
            self.server.slots = slots
            row = self.count()
            self.assertEqual(row["input_tokens"], 37)
            self.assertIsNone(row["context_tokens"])
            self.assertIsNone(row["remaining_tokens"])
        self.server.result = dict(input_tokens=513, context_length=512)
        self.assertEqual(self.count()["remaining_tokens"], 0)
        self.assertNotIn("max_tokens", self.server.received)

    def test_bad_or_unsupported_counts_disclose_no_response(self):
        for status, result in [(404, {"error": "mock-key 모의 질문"}), (200, b"{"),
                               (200, []), (200, b" " * 65537 + b"{}"),
                               (200, dict(input_tokens=1, error="mock-key 모의 질문"))] + [
                                   (200, dict(input_tokens=n)) for n in (True, -1, "23", 1.5, None)]:
            self.server.status, self.server.result = status, result
            row = self.count()
            self.assertEqual(row["source"], "계수 미확인")
            self.assertIsNone(row["input_tokens"])
            self.assertIsNone(row["remaining_tokens"])
            self.assertNotIn("mock-key", str(row))
            self.assertNotIn("모의 질문", str(row))

    def test_no_contact_without_live_ownership_or_for_images(self):
        with patch.object(self.bridge, "start") as start:
            for key in ("online", "owned"):
                with patch.dict(self.status, {key: False}):
                    self.assertIsNone(self.count()["input_tokens"])
            for key in ("external", "loading"):
                with patch.dict(self.status, {key: True}):
                    self.assertIsNone(self.count()["input_tokens"])
            with patch.dict(self.messages[-1], {"private_field": "미전송"}):
                self.assertIsNone(self.count()["input_tokens"])
            self.assertIsNone(capacity.count("glimmer", self.messages, "high",
                                             status=self.status, glimmer=Mock())["input_tokens"])
            self.bridge._worker.proc.poll.return_value = 1
            self.assertIsNone(self.count()["input_tokens"])
            self.bridge._worker.proc.poll.return_value = None
            self.messages[-1]["content"] = [{"type": "image_url", "image_url": {"url": "data:..."}}]
            self.assertIsNone(self.count()["input_tokens"])
            start.assert_not_called()
        self.assertEqual(self.server.paths, [])

    def test_invalid_request_settings_and_worker_credentials_stay_local(self):
        for key in ("", "mock-key\r\nX-Invalid: 1", 1234):
            with patch.dict(self.bridge._worker.bench, api_key=key):
                self.assertIsNone(self.count()["input_tokens"])
        for options in (dict(max_tokens=-1), dict(max_tokens=True), dict(native="false")):
            self.assertIsNone(self.count(**options)["input_tokens"])
        self.assertIsNone(capacity.count("glimmer", self.messages, "off", status=self.status,
                                         glimmer=self.bridge)["input_tokens"])
        self.assertEqual(self.server.paths, [])

    def test_discard_result_if_session_stops_during_request(self):
        self.server.release.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.count)
            try:
                self.assertTrue(self.server.started.wait(2))
                self.bridge._worker.ready = False
            finally:
                self.server.release.set()
            self.assertIsNone(future.result(timeout=2)["input_tokens"])
        self.assertEqual(self.server.paths, ["/v1/chat/completions/input_tokens"])

    def test_cancel_before_and_during_count_then_reuse(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            self.count(cancel=cancel)
        self.assertEqual(self.server.paths, [])
        cancel.clear()
        self.server.release.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.count, cancel=cancel)
            try:
                self.assertTrue(self.server.started.wait(2))
                cancel.set()
                with self.assertRaises(Cancelled) as failure:
                    future.result(timeout=2)
                self.assertNotIn("mock-key", str(failure.exception))
                self.assertNotIn("모의 질문", str(failure.exception))
            finally:
                self.server.release.set()
        self.assertEqual(self.count()["input_tokens"], 37)

    def test_mock_usage_matches_for_text_code_and_supported_images(self):
        for model in ("glimmer", "qwen", "mistral"):
            with self.subTest(model=model), serve(model) as (engine, port), \
                    patch.dict(model_hosts._PORT, {model: port}):
                if model == "glimmer":
                    engine.alias = "local-glimmer"
                    self.bridge._worker.bench["port"] = port
                prompts = [[dict(role="user", content=text)] for text in
                           ("한국어 질문", "def run(x):\n    return x + 1")]
                if model != "glimmer":
                    prompts.append(vision.attach(model, [dict(role="user", content="무엇인가요?")], png()))
                for messages in prompts:
                    row = capacity.count(model, messages, "high", host=model_hosts.Hosts(),
                                         status=self.status, glimmer=self.bridge)
                    if model == "glimmer":
                        answer = self.bridge.chat(messages, "high", 0, on_event=lambda _: None)
                    else:
                        answer = stream_chat(port, dict(model=engine.alias, messages=messages,
                                                       reasoning_effort="high"))
                    self.assertEqual(row["input_tokens"], answer["prompt_tokens"])
                    self.assertEqual(row["remaining_tokens"], 4096 - answer["prompt_tokens"])
