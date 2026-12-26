"""Exercise the real pipe protocol and worker without requiring ROCm or weights."""
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from glimmer_bridge import GlimmerBridge


MOCK_GLIMMER = '''
from pathlib import Path
import contextlib
import sys
import time

assert sys.flags.isolated
assert sys.flags.dont_write_bytecode
assert Path.cwd() == Path(__file__).resolve().parent
print("초기 안내 문구")

def get_profile(name):
    assert name == "fast"
    if Path("wrong").exists():
        return dict(quant="bf16", engine="stock")
    return dict(quant="Q4_U", engine="gufo2", draft="meta")

class Local:
    port = 12345
    key = "temporary-key"

    def __init__(self):
        self.process = self

    def poll(self):
        return 3 if Path("crash").exists() else None

    def ask(self, messages, effort, limit, temp, show):
        assert show is False
        print("진행 상황도 응답에 섞이지 않아야 합니다.")
        content = messages[-1]["content"]
        if content == "fail":
            raise RuntimeError("요청이 잘못되었습니다. " + self.key)
        if content == "wait":
            Path("inference").touch()
            while not Path("closed").exists():
                time.sleep(0.02)
            raise RuntimeError("취소")
        if content == "empty":
            return {}, "  ", []
        if content == "no_counts":
            return {}, content, []
        if content == "bad_counts":
            return dict(cached=False, drafted=-1, accepted="15", tps=float("inf")), content, []
        return (dict(tokens=8, prompt=93, secret=self.key, cached=11,
                     drafted=6, accepted=3, tps=25.5),
                f"{content} / {effort} / {limit} / {temp}", [])

@contextlib.contextmanager
def server(profile, label):
    assert profile["draft"] == "meta"
    if Path("busy").exists():
        raise RuntimeError("다른 모델 서버가 실행 중입니다.")
    with Path("started").open("a") as f:
        f.write("1")
    try:
        print("worker ready")
        yield Local()
    finally:
        Path("closed").touch()
'''


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Worker state change timed out")
        time.sleep(0.025)


class GlimmerBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="모델 테스트 ")
        self.addCleanup(temp.cleanup)
        self.app = Path(temp.name).resolve()
        self.python = self.app / "py" / "python.exe"
        self.python.parent.mkdir()
        if os.name == "nt":
            # Symlinks may require elevation on Windows. Substitute the host
            # interpreter only after checking which executable was selected.
            self.python.touch()
            popen = subprocess.Popen

            def launch(cmd, **kwargs):
                self.assertEqual(str(self.python), cmd[0])
                return popen([sys.executable, *cmd[1:]], **kwargs)
            patcher = patch("glimmer_bridge.subprocess.Popen", side_effect=launch)
            patcher.start()
            self.addCleanup(patcher.stop)
        else:
            self.python.symlink_to(sys.executable)
        (self.app / "glimmer.py").write_text(MOCK_GLIMMER, encoding="utf-8")
        (self.app / "session.py").write_text("raise AssertionError()", encoding="utf-8")
        self.bridge = GlimmerBridge()
        self.addCleanup(self.bridge.stop)

    def ask(self, text, **kwargs):
        return self.bridge.chat([{"role": "user", "content": text}],
                                "xhigh", 4096, **kwargs)

    def test_unicode_and_session_lifecycle(self):
        self.assertFalse(self.bridge.running())
        with self.assertRaises(RuntimeError):
            self.ask("inactive")
        self.bridge.start(self.app)
        self.bridge.start(self.app)
        self.assertEqual((self.app / "started").read_text(), "1")
        self.assertTrue(self.bridge.running())
        self.assertEqual(self.bridge.bench_config(),
                         {"port": 12345, "api_key": "temporary-key"})
        self.bridge.bench_config().clear()
        self.assertEqual(self.bridge.bench_config()["port"], 12345)
        message = '한글 📄 "hello"\r\n' + "긴 입력 " * 25000
        self.assertEqual(self.ask(message, native=True),
                         {"text": message + " / xhigh / 4096 / 1.0",
                          "completion_tokens": 8, "prompt_tokens": 93, "cached_tokens": 11,
                          "draft_tokens": 6, "accepted_tokens": 3, "decode_rate": 25.5})
        for case in ("no_counts", "bad_counts"):
            self.assertEqual(self.ask(case),
                             {"text": case, "completion_tokens": None, "prompt_tokens": None,
                              "cached_tokens": None, "draft_tokens": None,
                              "accepted_tokens": None, "decode_rate": None})
        self.bridge.stop()
        self.bridge.stop()
        self.assertTrue((self.app / "closed").exists())
        self.assertFalse(self.bridge.running())
        with self.assertRaises(RuntimeError):
            self.bridge.bench_config()

    def test_declines_unavailable_install_or_another_server(self):
        for marker, error in (("busy", "다른 모델"), ("wrong", "Q4_U")):
            flag = self.app / marker
            flag.touch()
            with self.assertRaisesRegex(RuntimeError, error):
                self.bridge.start(self.app)
            self.assertFalse(self.bridge.running())
            self.assertFalse((self.app / "started").exists())
            self.assertTrue(flag.exists())
            flag.unlink()
        self.python.unlink()
        with self.assertRaises(FileNotFoundError):
            self.bridge.start(self.app)

    def test_recoverable_request_errors(self):
        self.bridge.start(self.app)
        for effort, limit in (("none", 10), ("high", -1), ("high", True)):
            with self.assertRaises(ValueError):
                self.bridge.chat([], effort, limit)
        with self.assertRaisesRegex(RuntimeError, "잘못") as failure:
            self.ask("fail")
        self.assertNotIn("temporary-key", str(failure.exception))
        with self.assertRaisesRegex(RuntimeError, "비어"):
            self.ask("empty")
        self.assertEqual(self.ask("again")["text"], "again / xhigh / 4096 / 0.0")

    def test_uncapped_worker_and_private_stream_settings(self):
        self.bridge.start(self.app)
        messages = [{"role": "user", "content": "무제한"}]
        plain = self.bridge.chat(messages, "low", 0)
        self.assertIn("/ low / None / 0.0", plain["text"])
        for sample, temp, top_p, k, limit in [(False, 0, 1, 1, 0), (True, 1, .95, 64, 512)]:
            with patch("streaming.stream_chat", return_value={"text": "완료"}) as stream:
                response = self.bridge.chat(messages, "medium", limit, sample, on_event=lambda _: None)
                self.assertEqual(response["text"], "완료")
                port, payload = stream.call_args.args
                options = stream.call_args.kwargs
                self.assertEqual(port, 12345)
                self.assertEqual(options["headers"]["Authorization"], "Bearer temporary-key")
                self.assertEqual(payload["model"], "local-glimmer")
                self.assertEqual(payload["reasoning_effort"], "medium")
                self.assertEqual((payload["temperature"], payload["top_p"], payload["top_k"]),
                                 (temp, top_p, k))
                self.assertEqual(payload["seed"], 5501)
                self.assertTrue(payload["cache_capture"] and payload["cache_prompt"])
                self.assertFalse(payload["cache_persist"])
                self.assertEqual(payload.get("max_tokens"), limit or None)
                self.assertNotIn("temporary-key", str(payload))

    def test_stop_interrupts_active_generation(self):
        self.bridge.start(self.app)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            generation = pool.submit(self.ask, "wait")
            try:
                wait_for((self.app / "inference").exists)
            finally:
                self.bridge.stop()
            with self.assertRaises(RuntimeError):
                generation.result(timeout=5)
        self.assertTrue((self.app / "closed").exists())

    def test_runtime_failure_and_restart(self):
        self.bridge.start(self.app)
        crash = self.app / "crash"
        crash.touch()
        wait_for(lambda: not self.bridge.running())
        self.assertTrue((self.app / "closed").exists())
        crash.unlink()
        self.bridge.start(self.app)
        self.assertTrue(self.bridge.running())
        self.assertIn("복구", self.ask("복구")["text"])


if __name__ == "__main__":
    unittest.main()
