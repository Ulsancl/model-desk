"""Optional desktop tests with an offline fixture. Set MODELDESK_TEST_UI=1 on a display."""
import os
import threading
import time
import unittest


class Fixture:
    def __init__(self):
        self.warnings = []
        self.errors = []
        self.installs = []
        self.threads = []
        self.launched = False

    def inspect(self):
        self.threads.append(threading.current_thread())
        models = [dict(id=key, title=key, path="C:\\설치\\" + key, size=1024**3)
                  for key in ("desk", "qwen", "mistral", "glimmer")]
        return dict(cpu="CPU", gpu="GPU", driver="1", ram=128, warnings=self.warnings,
                    models=models, log="test")

    def plan(self, selected):
        self.threads.append(threading.current_thread())
        return dict(download=len(selected) * 1024**3, disks=["C:\\"], errors=self.errors)

    def install(self, selected, emit, cancel):
        self.threads.append(threading.current_thread())
        self.installs.append((selected.copy(), cancel))
        emit(dict(id="desk", status="다운로드 중", file="test.zip", done=1, total=4))
        if len(self.installs) == 1:
            if cancel.wait(4):
                raise InterruptedError()
            raise TimeoutError()
        if len(self.installs) == 2:
            raise OSError("연결 실패")
        return ["바로가기를 확인하세요."]

    def launch(self):
        self.launched = True


@unittest.skipUnless(os.environ.get("MODELDESK_TEST_UI") == "1", "opt-in native window test")
class WindowTests(unittest.TestCase):
    def setUp(self):
        self.engine = Fixture()

    def show(self):
        import tkinter as tk
        from installer.window import _Window
        self.root = tk.Tk()
        self.view = _Window(self.root, self.engine)
        self.addCleanup(self.cleanup)
        self.root.geometry("560x430")
        self.wait_for("ready")

    def cleanup(self):
        import tkinter as tk
        try:
            if self.view.state in ("install", "pausing"):
                self.view.cancel.set()
            self.root.destroy()
        except tk.TclError:
            pass

    def wait_for(self, state):
        end = time.monotonic() + 6
        while self.view.state != state and time.monotonic() < end:
            self.root.update()
            if self.view.fatal:
                raise self.view.fatal
            time.sleep(.01)
        self.assertEqual(self.view.state, state)

    def test_compact_selection_consent_and_storage_errors(self):
        self.engine.warnings = ["호환성 확인 필요"]
        self.show()
        view = self.view
        self.assertTrue(view.scroll.winfo_ismapped())
        self.assertEqual(view.selected, ["desk", "qwen", "mistral", "glimmer"])
        self.assertEqual(view.action["state"], "disabled")
        view.consent.set(True)
        view.refresh()
        self.assertEqual(view.action["state"], "normal")
        self.engine.errors = ["용량 부족"]
        for value in view.checked.values():
            value.set(False)
            view.replan()
        self.wait_for("ready")
        self.assertEqual(view.selected, ["desk"])
        self.assertEqual(view.errors["text"], "용량 부족")
        self.engine.errors = []
        view.action.invoke()
        self.wait_for("ready")
        self.assertIn("1.0 GiB", view.summary["text"])
        self.assertEqual(self.engine.installs, [])
        view.close()

    def test_pause_resume_retry_launch(self):
        self.show()
        view = self.view
        view.action.invoke()
        self.wait_for("install")
        view.action.invoke()
        self.wait_for("paused")
        self.assertEqual(view.percent["text"], "25%")
        self.assertEqual(view.filename["text"], "test.zip")
        view.action.invoke()
        self.wait_for("retry")
        view.action.invoke()
        self.wait_for("done")
        self.assertFalse(self.engine.launched)
        view.action.invoke()
        self.assertTrue(self.engine.launched)
        self.assertEqual([ids for ids, _ in self.engine.installs], [view.selected] * 3)
        self.assertEqual([ev.is_set() for _, ev in self.engine.installs], [True, False, False])
        self.assertNotIn(threading.main_thread(), self.engine.threads)

    def test_smoke_never_installs_and_surfaces_errors(self):
        from installer.window import run
        run(self.engine, smoke=True)
        self.assertEqual(len(self.engine.threads), 2)
        self.assertEqual(self.engine.installs, [])

        def broken():
            raise ValueError("검사 실패")
        self.engine.inspect = broken
        with self.assertRaisesRegex(ValueError, "검사 실패"):
            run(self.engine, smoke=True)
