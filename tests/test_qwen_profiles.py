"""Only synthetic files and a throwaway, loopback-only Gufo fixture."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import model_hosts as mh
import qwen_profiles as q
from qwen_compare import compare


class QwenProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "한글 폴더" / "q4adapter"
        root.mkdir(parents=True)
        self.rows = []
        self.calls = []
        self.echo = True
        self.bad = False
        self.root = root
        known = {}
        for i, (key, (name, _)) in enumerate(q.ADAPTERS.items()):
            path = root / name
            path.write_bytes(key.encode())
            known[key] = (name, hashlib.sha256(key.encode()).hexdigest())
            self.rows.append(dict(id=17-i*2, path=str(path), scale=0))
        for mock in (patch.dict(os.environ, LOCALAPPDATA=str(root.parent)), patch.dict(q.ADAPTERS, known)):
            mock.start()
            self.addCleanup(mock.stop)
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, data):
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/v1/models":
                    self.send_json({"data": [{"id": "atomic-qwen4"}]})
                elif self.path == "/lora-adapters":
                    self.send_json(state.rows)
                else:
                    self.send_error(404)

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state.calls.append((self.path, data))
                if self.path != "/v1/chat/completions":
                    return self.send_error(405)
                result = {"choices": [{"finish_reason": "stop", "message": {"content": "정답"}}]}
                if state.echo:
                    result["lora"] = [{"id": 9, "scale": 1}] if state.bad else data.get("lora", [])
                self.send_json(result)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(server.shutdown)
        port = patch.dict(mh._PORT, qwen=server.server_port)
        port.start()
        self.addCleanup(port.stop)
        self.hosts = mh.Hosts()

    def ask(self, name, effort="high", **options):
        return self.hosts.chat("qwen", [{"role": "user", "content": "질문"}], effort, 1024,
                               qwen_profile={"adapter": name, **options})

    def test_verified_launch_then_switch_and_stock_override(self):
        self.assertEqual(q.launch_args(), ["--lora", ",".join(r["path"] for r in self.rows),
                                           "--lora-init-without-apply"])
        self.rows[0]["scale"] = 0.4
        self.assertEqual(self.hosts.qwen_adapters()["default"], "custom")
        for key, i in zip(q.ADAPTERS, (17, 15, 13, 11)):
            result = self.ask(key)
            self.assertTrue(result["qwen_adapter"]["confirmed"])
            self.assertEqual(self.calls[-1][1]["lora"], [{"id": i, "scale": 1}])
        self.rows[0]["id"] = 34
        self.ask("stock")
        self.assertEqual(self.calls[-1][1]["lora"], [{"id": 34, "scale": 0}])
        self.ask("r16")
        self.assertEqual(self.calls[-1][1]["lora"][0]["id"], 34)
        self.assertTrue(all(route == "/v1/chat/completions" for route, _ in self.calls))

    def test_tamper_and_foreign_and_duplicate_fail_before_generation(self):
        Path(self.rows[0]["path"]).write_bytes(b"forged")
        self.assertNotIn("r16", q.verified_files())
        with self.assertRaises(RuntimeError):
            self.ask("r16")
        self.rows[1]["path"] = str(self.root.parent / "external" / q.ADAPTERS["v2-r32"][0])
        with self.assertRaises(RuntimeError):
            self.ask("v2-r32")
        self.rows[1]["id"] = self.rows[0]["id"]
        with self.assertRaises(RuntimeError):
            self.ask("v3-main")
        self.assertEqual(self.calls, [])

    def test_unconfirmed_and_conflicting_echo(self):
        self.echo = False
        self.assertFalse(self.ask("v3-focus")["qwen_adapter"]["confirmed"])
        self.echo = self.bad = True
        with self.assertRaises(RuntimeError):
            self.ask("r16")
        self.rows.clear()
        self.assertEqual(self.ask("stock")["qwen_adapter"]["registered"], 0)
        with self.assertRaises(RuntimeError):
            self.ask("v2-r32")

    def test_sampling_and_budget(self):
        for effort, temp, top_p, penalty in [("off", .7, .8, 1.5), ("low", 1, .95, 0)]:
            self.ask("stock", effort, sampling="experimental", budget=384)
            payload = self.calls[-1][1]
            self.assertEqual((payload["temperature"], payload["top_p"], payload["presence_penalty"]),
                             (temp, top_p, penalty))
            self.assertEqual(payload["reasoning_effort"], "none" if effort == "off" else "low")
            self.assertEqual(payload.get("reasoning_budget_tokens"), None if effort == "off" else 384)
        self.ask("stock")
        self.assertEqual(self.calls[-1][1]["top_p"], .90)
        self.assertNotIn("reasoning_budget_tokens", self.calls[-1][1])
        for bad in (True, -2, 1024, 1048577, "512"):
            with self.assertRaises(ValueError):
                self.ask("stock", budget=bad)

    def test_thread_pin_and_new_branch(self):
        history = [dict(model="qwen", details={"qwen_profile": {"adapter": "r16"}}),
                   dict(model="mistral", details={})]
        self.assertEqual(q.thread_profile(history, {"budget": 0})["adapter"], "r16")
        with self.assertRaises(ValueError):
            q.thread_profile(history, {"adapter": "stock"})
        self.assertEqual(q.thread_profile(history, {"adapter": "stock"}, branch=5)["adapter"], "stock")
        self.assertEqual(q.thread_profile([]), q.DEFAULT)

    def test_compare_excludes_answers_and_no_response_retention(self):
        self.rows.pop()
        records = list(compare(self.hosts, [dict(qa_id="C01", context="본문", question="질문", answer="정답")]))
        self.assertEqual(len(records), 5)
        self.assertEqual(records[-1]["status"], "unavailable")
        self.assertTrue(all(row["match"] for row in records[:-1]))
        self.assertNotIn("정답", str(self.calls))
        self.assertNotIn("정답", str(records))
        self.assertNotIn("본문", str(records))
