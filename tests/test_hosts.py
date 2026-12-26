"""Run without model weights or a GPU using python -m unittest discover -s tests."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import model_hosts as hosts


class HostsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "로컬 모델 & 테스트"
        self.hosts = hosts.Hosts()

    def install(self, model):
        folder = self.root / hosts._DIR[model]
        for name in hosts._FILES[model]:
            p = folder / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        return folder

    def start_fake(self, model):
        folder = self.install(model)
        child = Mock(pid=342)
        child.poll.return_value = None
        with (patch.object(hosts, "_launch", return_value=child) as spawn,
              patch.object(hosts, "_probe", side_effect=ConnectionRefusedError),
              patch.dict(hosts._PORT, {model: 0})):
            status = self.hosts.start(model, self.root)
            self.assertTrue(status["owned"] and not status["online"])
            self.assertTrue(self.hosts.start(model, folder)["owned"])
            spawn.assert_called_once_with(model, folder)
        return folder, child

    def test_windows_default_paths_follow_documents_and_local_app_data(self):
        docs = self.root / "OneDrive" / "Documents"
        local = self.root / "AppData" / "Local"
        with (patch.object(hosts, "_documents", return_value=docs),
              patch.dict(os.environ, {"LOCALAPPDATA": str(local)})):
            self.assertEqual(hosts.defaults(), {
                "qwen": str(local / "AtomicChat-Qwen4"),
                "mistral": str(docs / "ChatGPT/로컬 모델/Mistral-5-Nano-Fast"),
                "glimmer": str(docs / "ChatGPT/로컬 모델/Glimmer-1.5-Turbo")})

    def test_launch_uses_stock_args_and_mistral_bootstrap(self):
        qwen, mistral = self.install("qwen"), self.install("mistral")
        with (patch.object(sys, "platform", "win32"),
              patch.object(subprocess, "CREATE_NO_WINDOW", 8, create=True),
              patch.object(subprocess, "Popen") as launch):
            hosts._launch("qwen", qwen)
            opts = launch.call_args.args[0]
            self.assertEqual(opts[opts.index("--host") + 1], "127.0.0.1")
            self.assertEqual(opts[opts.index("--speculative") + 1], "dflash2")
            self.assertEqual(opts[opts.index("--served-model-name") + 1], "atomic-qwen4")
            hosts._launch("mistral", mistral)
            cmd = launch.call_args.args[0]
        self.assertEqual(cmd[0], mistral / "py/python.exe")
        # Exercise the isolated import path and argument handling on a real interpreter.
        (mistral / "center/host_code.py").write_text(
            "import m5_admission, sys\nprint(__name__, sys.argv[1:])\n", encoding="utf-8")
        out = subprocess.check_output([sys.executable, *cmd[1:]], text=True)
        self.assertEqual(out.strip(), "__main__ ['turbolong']")

    def test_external_server_is_never_adopted(self):
        with (patch.object(hosts, "_request", return_value={"data": [{"id": "atomic-qwen4"}]}),
              patch.object(hosts, "_launch") as launch):
            state = self.hosts.start("qwen", self.root)
            self.assertTrue(state["online"])
            self.assertFalse(state["owned"] or state["installed"])
            self.hosts.stop("qwen", self.root)
            launch.assert_not_called()

    def test_missing_mistral_modules_are_reported_before_launch(self):
        base = self.install("mistral")
        with patch.object(hosts, "_probe", side_effect=ConnectionRefusedError):
            for name in ("evidence.py", "code_inspect.py", "table_ops.py",
                         "table_lookup.py", "sections.py"):
                (base / name).unlink()
                state = self.hosts.status("mistral", base)
                self.assertFalse(state["installed"])
                self.assertIn(name, state["detail"])
                (base / name).touch()

    def test_recognized_external_startup_blocks_launch_and_does_not_own(self):
        m5 = dict(service="nano-workbench-1", model="mistral-5-nano-local", ready=False)
        with (patch.object(hosts, "_request", return_value=m5),
              patch.object(hosts, "_launch") as launch):
            state = self.hosts.start("mistral", self.root)
            self.assertTrue(state["loading"])
            self.assertFalse(state["owned"] or state["online"])
            m5["error"] = "시작 오류"
            failed = self.hosts.status("mistral", self.root)
            self.assertFalse(failed["loading"])
            self.assertEqual(failed["error"], m5["error"])
            launch.assert_not_called()
        with patch.object(hosts.http.client, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 503
            response.read.return_value = b'{"error":{"message":"Loading model","code":"loading"}}'
            state = self.hosts.status("qwen", self.root)
            self.assertTrue(state["loading"])
            self.assertFalse(state["online"] or state["owned"])
            self.assertLessEqual(conn.call_args.kwargs["timeout"], 0.2)
            response.read.return_value = b'{"error":{"message":"GPU error","code":"device_lost"}}'
            self.assertFalse(self.hosts.status("qwen", self.root)["loading"])

    def test_wrong_identity_blocks_chat_even_if_http_works(self):
        with patch.object(hosts, "_request", return_value={"data": [{"id": "wrong"}]}) as call:
            with self.assertRaisesRegex(RuntimeError, "다른 서비스"):
                self.hosts.chat("qwen", [], "high", 64)
            call.assert_called_once_with("qwen", "/v1/models")

    def test_mistral_stop_needs_same_child_idle_and_token(self):
        folder, proc = self.start_fake("mistral")
        info = dict(service="nano-workbench-1", model="mistral-5-nano-local",
                    ready=False, centerPid=211, active=0, centerInstance="abcd")
        with patch.object(hosts, "_request", return_value=info) as call:
            self.assertFalse(self.hosts.status("mistral", folder)["online"])
            with self.assertRaises(RuntimeError):
                self.hosts.stop("mistral", folder)
            info.update(centerPid=proc.pid, active=1)
            with self.assertRaises(RuntimeError):
                self.hosts.stop("mistral", folder)
            info.update(active=0)
            self.hosts.stop("mistral", folder)
            call.assert_called_with("mistral", "/lab/center-stop", {}, timeout=5,
                                    headers={"X-Nano-Local": "1", "X-Center-Instance": "abcd"})
            proc.terminate.assert_not_called()
            proc.wait.assert_called_once()

    def test_busy_qwen_is_left_running(self):
        folder, proc = self.start_fake("qwen")
        for slots in ([], [{}], [{"is_processing": True}], [{"is_processing": False}, {}]):
            with patch.object(hosts, "_request", return_value=slots):
                with self.assertRaises(RuntimeError):
                    self.hosts.stop("qwen", folder)
                proc.terminate.assert_not_called()
        with patch.object(hosts, "_request", return_value=[{"is_processing": False}]):
            self.hosts.stop("qwen", folder)
            proc.terminate.assert_called_once()

    def test_stale_child_is_not_stopped(self):
        folder, proc = self.start_fake("qwen")
        proc.poll.return_value = 0
        self.hosts.stop("qwen", folder)
        proc.terminate.assert_not_called()

    def test_mistral_sampling_and_empty_answers(self):
        state = dict(service="nano-workbench-1", model="mistral-5-nano-local", ready=True)
        for content in ("", "  완료 "):
            result = {"choices": [{"message": {"content": content}}]}
            with patch.object(hosts, "_request", side_effect=[state, result]) as call:
                if not content:
                    with self.assertRaises(RuntimeError):
                        self.hosts.chat("mistral", [], "low", 128)
                    continue
                data = self.hosts.chat("mistral", [], "low", 128)
                self.assertEqual(data, dict(text="완료", completion_tokens=None, prompt_tokens=None,
                                            cached_tokens=None, draft_tokens=None,
                                            accepted_tokens=None, decode_rate=None))
                payload = call.call_args.args[2]
                self.assertEqual(call.call_args.kwargs["timeout"], 21600)
                self.assertEqual(payload["model"], state["model"])
                self.assertEqual(payload["temperature"], 1.0)
                self.assertEqual(payload["min_p"], 0.005)
                self.assertEqual(payload["reasoning_effort"], "low")

    def test_invalid_telemetry_does_not_discard_a_successful_reply(self):
        state = dict(service="nano-workbench-1", model="mistral-5-nano-local", ready=True)
        response = dict(choices=[dict(message=dict(content="본문"))],
                        usage=dict(prompt_tokens=100, completion_tokens=3, prompt_tokens_details=[],
                                   draft_tokens=True, draft_tokens_accepted=-1,
                                   completion_tokens_per_second=float("nan")))
        with patch.object(hosts, "_request", side_effect=[state, response]):
            self.assertEqual(self.hosts.chat("mistral", [], "low", 128),
                             dict(text="본문", completion_tokens=3, prompt_tokens=100,
                                  cached_tokens=None, draft_tokens=None,
                                  accepted_tokens=None, decode_rate=None))

    def test_real_loopback_without_redirects(self):
        received = []

        class Stub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/v1/models")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"atomic-qwen4"}]}')

            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"ok"}}],'
                                 b'"usage":{"prompt_tokens":7,"completion_tokens":2,'
                                 b'"prompt_tokens_details":{"cached_tokens":0},'
                                 b'"draft_tokens":5,"draft_tokens_accepted":1,'
                                 b'"completion_tokens_per_second":71.25}}')

        with http.server.HTTPServer(("127.0.0.1", 0), Stub) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            try:
                with patch.dict(hosts._PORT, qwen=server.server_port):
                    with self.assertRaisesRegex(RuntimeError, "302"):
                        hosts._request("qwen", "/redirect")
                    prompt = [{"role": "user", "content": "안녕하세요"}]
                    result = self.hosts.chat("qwen", prompt, "high", 512)
                    self.assertEqual(result, dict(text="ok", completion_tokens=2, prompt_tokens=7,
                                                  cached_tokens=0, draft_tokens=5,
                                                  accepted_tokens=1, decode_rate=71.25))
                    self.assertEqual(received[0]["messages"], prompt)
                    self.assertEqual(received[0]["model"], "atomic-qwen4")
                    self.assertEqual(received[0]["top_p"], 0.9)
                    self.assertEqual(received[0]["max_tokens"], 512)
                    self.hosts.chat("qwen", prompt, "low", 120, native=False)
                    self.assertEqual(received[1]["temperature"], 0)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
