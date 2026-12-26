"""Socket-level Gufo SSE tests with no external requests or model downloads."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import Mock, patch

import model_hosts
from glimmer_bridge import GlimmerBridge
from streaming import Cancelled, stream_chat


def frame(value):
    data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return ("data: " + data + "\r\n\r\n").encode("utf-8")


def token(**delta):
    return frame({"choices": [{"delta": delta, "index": 0}]})


@contextmanager
def engine(handler):
    requests = []

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            info = (dict(model="mistral-5-nano-local", service="nano-workbench-1", ready=True,
                         centerProfile="turbolong", codeReady=True) if self.path == "/lab/status"
                    else {"data": [{"id": "atomic-qwen4"}]})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(info).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers, body))
            handler(self)

    with ThreadingHTTPServer(("127.0.0.1", 0), Stub) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join()


def begin(client):
    client.send_response(200)
    client.send_header("Content-Type", "text/event-stream; charset=utf-8")
    client.end_headers()


class StreamingTests(unittest.TestCase):
    def test_gufo_chunked_stream_and_live_stats(self):
        visible = threading.Event()
        events = []

        def update(item):
            events.append(item)
            if item.get("delta") == "울산":
                visible.set()

        def chat(c):
            c.send_response(200)
            c.send_header("Content-Type", "text/event-stream")
            c.send_header("Transfer-Encoding", "chunked")
            c.end_headers()

            def chunk(data):
                c.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")

            chunk(b": heartbeat\r\n\r\n")
            chunk(frame({"prompt_progress": {"total": 120, "processed": 105, "cache": 60}}))
            chunk(token(reasoning_content="표시 금지"))
            chunk(token(reasoning="second secret"))
            data = token(content="울산")
            cut = data.index("울".encode()) + 1
            chunk(data[:cut])
            chunk(data[cut:])
            if not visible.wait(timeout=2):
                chunk(b"")
                return
            chunk(token(content="입니다."))
            chunk(frame({"choices": [{"finish_reason": "stop", "delta": {}}],
                         "timings": {"cache_n": 60, "predicted_n": 8, "predicted_per_second": 62}}))
            chunk(frame({"choices": [], "usage": {
                "prompt_tokens": 120, "prompt_tokens_details": {"cached_tokens": 60},
                "completion_tokens": 9, "completion_tokens_per_second": 63.2,
                "draft_tokens": 10, "draft_tokens_accepted": 6}}))
            chunk(frame("[DONE]"))
            chunk(b"")

        with engine(chat) as (port, requests), patch.dict(model_hosts._PORT, qwen=port):
            result = model_hosts.Hosts().chat("qwen", [{"role": "user", "content": "안녕"}],
                                              "xhigh", 0, on_event=update, cancel=threading.Event())
        path, _, body = requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertTrue(body["stream"] and body["stream_options"]["include_usage"])
        self.assertTrue(body["return_progress"])
        self.assertNotIn("max_tokens", body)
        self.assertEqual(body["reasoning_effort"], "xhigh")
        self.assertEqual((body["temperature"], body["top_p"], body["top_k"]), (.7, .9, 20))
        self.assertEqual(result, dict(text="울산입니다.", prompt_tokens=120, completion_tokens=9,
                                      cached_tokens=60, draft_tokens=10, accepted_tokens=6,
                                      decode_rate=63.2))
        self.assertEqual([i["phase"] for i in events if "phase" in i], ["prefill", "reasoning"])
        self.assertEqual([i["delta"] for i in events if "delta" in i], ["울산", "입니다."])
        self.assertIn({"prompt_tokens": 120, "cached_tokens": 60}, events)
        self.assertNotIn("표시 금지", str(events))
        self.assertNotIn("second secret", str(events))

    def test_mistral_alias_only_for_uncapped_high(self):
        def chat(c):
            begin(c)
            c.wfile.write(token(content="확인") + frame("[DONE]"))

        with engine(chat) as (port, requests), patch.dict(model_hosts._PORT, mistral=port):
            hosts = model_hosts.Hosts()
            for effort, cap, alias in (("high", 0, "m5-code-high"),
                                       ("max", 0, "mistral-5-nano-local"),
                                       ("high", 300, "mistral-5-nano-local")):
                hosts.chat("mistral", [], effort, cap, cancel=threading.Event())
                _, headers, payload = requests[-1]
                self.assertEqual(headers["X-M5-Cancel-Stream"], "1")
                self.assertEqual(headers["X-Nano-Mode"], "fast")
                self.assertEqual(payload["model"], alias)
                self.assertEqual(payload["reasoning_effort"], effort)
                self.assertEqual(payload["min_p"], .005)
                self.assertEqual(payload.get("max_tokens"), cap or None)

    def test_cancel_silent_headers_and_prefill_without_stopping_engine(self):
        for headers in (False, True):
            with self.subTest(headers=headers):
                ready, cancel, disconnected = threading.Event(), threading.Event(), threading.Event()

                def chat(c):
                    if headers:
                        begin(c)
                    ready.set()
                    c.connection.settimeout(3)
                    try:
                        if c.connection.recv(1) == b"":
                            disconnected.set()
                    except ConnectionResetError:
                        disconnected.set()

                with engine(chat) as (port, _), ThreadPoolExecutor(1) as pool:
                    future = pool.submit(stream_chat, port, {}, cancel=cancel)
                    self.assertTrue(ready.wait(2))
                    cancel.set()
                    with self.assertRaises(Cancelled):
                        future.result(timeout=1.5)
                    self.assertTrue(disconnected.wait(1))

    def test_glimmer_session_recovers_after_stream_cancel(self):
        def chat(c):
            begin(c)
            c.wfile.write(token(content="안녕하세요") + frame("[DONE]"))

        bridge = GlimmerBridge()
        events, cancel = [], threading.Event()

        def receive(event):
            events.append(event)
            if event.get("delta"):
                cancel.set()

        with engine(chat) as (port, requests):
            worker = Mock(ready=True, bench={"port": port, "api_key": "private"})
            worker.proc.poll.return_value = None
            bridge._worker = worker
            with self.assertRaises(Cancelled):
                bridge.chat([], "low", 0, on_event=receive, cancel=cancel)
            self.assertTrue(bridge.running())
            reply = bridge.chat([], "high", 512, on_event=events.append)
            self.assertEqual(reply["text"], "안녕하세요")
            self.assertNotIn("private", str(events))
            self.assertEqual(requests[0][1]["Authorization"], "Bearer private")
            self.assertEqual(requests[1][2]["max_tokens"], 512)

    def test_split_inline_thinking_and_timing_fallback(self):
        def chat(c):
            begin(c)
            c.wfile.write(token(content="<thi") + token(content="nk>비공개</thi") +
                          token(content="nk>결과") + frame({"timings": {
                              "prompt_n": 10, "cache_n": 8, "draft_n": 4, "draft_n_accepted": 2,
                              "predicted_n": 7, "predicted_per_second": 40.8}}) + frame("[DONE]"))

        events = []
        with engine(chat) as (port, req):
            result = stream_chat(port, {}, headers={"Authorization": "Bearer private"},
                                 on_event=events.append)
        self.assertNotIn("비공개", str(events))
        self.assertEqual(result["text"], "결과")
        self.assertEqual(result["prompt_tokens"], 18)
        self.assertEqual(result["draft_tokens"], 4)
        self.assertEqual(result["accepted_tokens"], 2)
        self.assertEqual(req[0][1]["Authorization"], "Bearer private")

    def test_truncated_stream_is_not_a_valid_response(self):
        def chat(c):
            begin(c)
            c.wfile.write(token(content="partial"))

        with engine(chat) as (port, _):
            with self.assertRaisesRegex(RuntimeError, "끊어"):
                stream_chat(port, {})

    def test_no_remote_redirect_or_auth_leak(self):
        def chat(c):
            c.send_response(307)
            c.send_header("Location", "/second")
            c.end_headers()
            c.wfile.write(c.headers["Authorization"].encode())

        with engine(chat) as (port, req):
            with self.assertRaisesRegex(RuntimeError, "307") as ex:
                stream_chat(port, {}, headers={"Authorization": "Bearer private"})
            self.assertEqual(len(req), 1)
            self.assertNotIn("private", str(ex.exception))


if __name__ == "__main__":
    unittest.main()
