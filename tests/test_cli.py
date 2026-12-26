"""Use real Model Desk HTTP and temporary SQLite, with no model or remote requests."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import center
from desk_cli import Client, Terminal, approve, clean


class TerminalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.desk = center.Desk(self.folder / "local")
        self.desk.status = lambda name: dict(online=name == "qwen", owned=name == "qwen",
                                             installed=True, detail="준비")
        self.desk.hosts.chat = Mock(side_effect=self.reply)
        self.desk.tools.status = Mock(return_value={})
        server = center.make_server(self.desk, 0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.client = Client(self.port)
        self.api = Mock(wraps=self.client)
        self.shell = Terminal(self.api)
        self.out = StringIO()
        sink = redirect_stdout(self.out)
        sink.__enter__()
        self.addCleanup(sink.__exit__, None, None, None)

    @staticmethod
    def reply(name, messages, effort, limit, on_event, cancel):
        on_event({"phase": "prefill"})
        on_event({"delta": "첫 줄 "})
        on_event({"delta": "둘째 줄\x1b[31m"})
        return {"text": "첫 줄 둘째 줄", "completion_tokens": 9}

    def test_stream_and_shared_history(self):
        self.desk.cfg["max_tokens"] = 512
        item = self.client("save", title="공유 자료", body="제조원가")
        self.shell.command("/mode deep")
        self.shell.command(f"/attach {item['id']}")
        self.shell.command("총액은?")
        self.assertIn("첫 줄 둘째 줄", self.out.getvalue())
        self.assertNotIn("\x1b", self.out.getvalue())
        self.assertEqual(self.desk.hosts.chat.call_args.args[2:], ("xhigh", 512))
        self.assertIn("제조원가", self.desk.hosts.chat.call_args.args[1][-1]["content"])
        number = self.shell.thread
        self.assertEqual(self.client("history", thread=number)["turns"][0]["question"], "총액은?")
        self.shell.command("/new")
        self.assertFalse(self.shell.thread or self.shell.ids)
        self.shell.command(f"/resume {number}")
        self.assertEqual((self.shell.effort, self.shell.mode), ("xhigh", "deep"))
        self.assertEqual(self.shell.ids, [item["id"]])
        self.shell.command("/limit 0")
        self.shell.command("/effort low")
        self.shell.command("//another")
        self.assertEqual(self.desk.hosts.chat.call_args.args[2:], ("low", 0))
        self.assertEqual(self.desk.db.history(number)[-1]["question"], "/another")
        self.desk.db.delete("materials", item["id"])
        self.shell.command(f"/resume {number}")
        self.assertEqual(self.shell.ids, [])
        self.assertFalse(self.shell.command("/quit"))
        self.assertFalse(self.desk.closing)

    def test_folder_approval_and_shared_memory(self):
        project = self.folder / "테스트 폴더"
        project.mkdir()
        file = project / "hello.py"
        file.write_text("message = 'a'\n", encoding="utf8")
        self.shell.command('/project "' + str(project) + '"')
        plan = self.desk.projects.preview(project, [dict(path="hello.py", before="'a'", after="'b'")])
        self.shell.command("/review " + plan["id"])
        self.assertIn("+message = 'b'", self.out.getvalue())
        with patch("desk_cli.approve", return_value=False):
            self.shell.command("/apply")
            self.shell.command("/memory 규칙")
            self.shell.command("/test pytest")
        self.assertFalse(self.desk.job)
        self.assertEqual(file.read_text(), "message = 'a'\n")
        self.assertEqual(self.desk.projects.info(project)["memory"], "")
        with patch("desk_cli.approve", return_value=True):
            self.shell.command("/apply")
            self.assertEqual(file.read_text(), "message = 'b'\n")
            self.shell.command("/undo")
            self.assertEqual(file.read_text(), "message = 'a'\n")
            self.shell.command("/memory 한글")
            self.assertEqual(self.desk.projects.info(project)["memory"], "한글")
            with patch.object(self.desk.projects, "test", return_value=dict(ok=True, text="성공")) as test:
                self.shell.command("/test syntax")
                test.assert_called_once_with(str(project), "syntax")
        self.assertIn("검사 통과", self.out.getvalue())

    def test_model_switch_requires_confirmation_and_only_one_explicit_query_leaves_device(self):
        with patch("desk_cli.approve", return_value=False), patch.object(self.shell, "run") as run:
            self.shell.command("/model glimmer")
            self.assertEqual(self.shell.model, "qwen")
            run.assert_not_called()
        with patch("desk_cli.approve", return_value=True), patch.object(self.shell, "run") as run:
            self.shell.command("/model glimmer")
            run.assert_called_once_with("start", model="glimmer", switch=True)
            self.assertEqual(self.shell.effort, "low")
            self.shell.command("/model qwen")
        with (patch("desk_cli.approve", return_value=True),
              patch("assistant_tools._wiki", return_value=[]) as wiki,
              patch("assistant_tools._general", return_value=[]) as general):
            self.shell.command("/web --general 공개 검색어")
            self.shell.command("비공개 질문")
            self.shell.command("후속 질문")
            wiki.assert_called_once_with("공개 검색어")
            general.assert_called_once_with("공개 검색어")

    def test_control_c_cancels_only_current_chat_and_cursor_advances(self):
        api = Mock(side_effect=[
            {"id": "mine"},
            {"id": "mine", "active": True, "delta": "응답", "cursor": 2},
            KeyboardInterrupt(),
            {},
            {"id": "mine", "active": False, "delta": "", "cursor": 2, "result": {"cancelled": True}},
        ])
        self.shell.api = api
        with patch("desk_cli.time.sleep"), self.assertRaisesRegex(RuntimeError, "중지"):
            self.shell.run("chat", model="qwen")
        self.assertEqual(api.call_args_list[2].kwargs, {"id": "mine", "cursor": 2})
        self.assertEqual(api.call_args_list[3].args, ("cancel",))
        self.assertEqual(api.call_args_list[3].kwargs, {"id": "mine"})

    def test_single_prompt_qmd_and_serena_and_warning(self):
        with self.assertRaises(ValueError):
            self.shell.command("/serena")
        self.shell.command("/project " + str(self.folder))
        self.shell.command("/mode agent")
        with patch("desk_cli.approve", return_value=False):
            self.shell.command("/serena")
            self.shell.command("/qmd")
            self.assertFalse(self.shell.qmd or self.shell.serena)
        with patch("desk_cli.approve", return_value=True):
            self.shell.command("/serena")
            self.shell.command("/qmd")
        with patch.object(self.shell, "run", side_effect=RuntimeError("조회 중단")) as run:
            with self.assertRaises(RuntimeError):
                self.shell.chat("확인")
            options = run.call_args.kwargs["options"]
            self.assertTrue(options["qmd"] and options["serena"])
            self.assertFalse(self.shell.qmd or self.shell.serena)
        self.shell.api = Mock(side_effect=[
            {"id": "myjob"},
            {"id": "myjob", "active": False, "cursor": 0,
             "result": {"thread": 2, "warning": "출력 한도에 도달했습니다."}},
        ])
        self.shell.run("chat")
        self.assertIn("출력 한도에 도달했습니다.", self.out.getvalue())

    def test_isolated_launch_with_live_server(self):
        path = Path(__file__).resolve().parent.parent / "desk_cli.py"
        run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(path),
                              "--port", str(self.port)], input="/help\n/quit\n", encoding="utf8",
                             capture_output=True, timeout=8)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Model Desk 2.2", run.stdout)
        self.assertNotIn(self.client._key, run.stdout)

    def test_loopback_only_and_untrusted_control_codes(self):
        self.assertEqual(clean("a\x1b[2J\u202e\rb"), "ab")
        for value in (0, True, "18943", -1, 65536):
            with self.assertRaises(ValueError):
                Client(value)
        with patch("sys.stdin.isatty", return_value=False):
            with self.assertRaises(ValueError):
                approve("작업")
        with patch("desk_cli.http.client.HTTPConnection") as http:
            http.return_value.getresponse.return_value.__enter__.return_value.status = 302
            with self.assertRaisesRegex(RuntimeError, "세션"):
                Client()
            http.assert_called_once_with("127.0.0.1", 18943, timeout=20)


if __name__ == "__main__":
    unittest.main()
