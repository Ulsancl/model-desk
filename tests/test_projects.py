"""Project reads, durable user decisions, conflict handling, and fixed test commands."""
from pathlib import Path
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import projects
from projects import Projects


def edit(path, before, after):
    return {"path": path, "before": before, "after": after}


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="로컬 프로젝트 ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "소스 코드"
        self.root.mkdir()
        self.folder = str(self.root)
        self.data = self.base / "data"
        self.p = Projects(self.data)
        self.file = self.root / "main.py"
        self.file.write_bytes(b"def value():\r\n    return 1\r\n")
        self.update = edit("main.py", "return 1", "return 2")

    def test_project_memory_and_file_browser(self):
        self.p.remember(self.folder, "숫자 비교 규칙")
        self.assertEqual(Projects(self.data).info(self.folder)["memory"], "숫자 비교 규칙")
        sibling = self.base / "sibling"
        sibling.mkdir()
        self.assertEqual(self.p.info(sibling)["memory"], "")
        self.assertEqual(self.p.remember(self.folder, "")["memory"], "")
        sub = self.root / "문서"
        sub.mkdir()
        (sub / "README.md").write_text("첫줄\n검토할 단어\n", encoding="utf-8", newline="\n")
        (sub / "cat.png").write_bytes(b"binary")
        self.assertEqual(self.p.tree(self.folder).splitlines(), ["main.py", "문서/README.md"])
        self.assertIn("문서/README.md:2: 검토할 단어", self.p.search(self.folder, "단어"))
        self.assertIn("main.py:2: return 1", self.p.search(self.folder, "RETURN"))
        self.assertEqual(self.p.read(self.folder, "문서\\README.md"), "첫줄\n검토할 단어\n")
        self.assertIn("\r\n", self.p.read(self.folder, "main.py"))

    def test_protects_private_files_binary_and_unsupported_paths(self):
        for parent in (".git", ".ssh", "node_modules"):
            path = self.root / parent
            path.mkdir()
            (path / "example.py").write_text("hidden", encoding="utf-8")
        for rel in (".env", ".env.json", "credentials.json", "API_KEY.txt", "secret.toml"):
            (self.root / rel).write_text("hidden", encoding="utf-8")
        self.assertNotIn("hidden", self.p.search(self.folder, "hidden"))
        self.assertEqual(self.p.tree(self.folder), "main.py")
        for rel in (".env", ".env.json", "credentials.json", "api_key.txt", "secret.toml",
                    ".git/example.py", ".ssh/example.py", "../../escape.py", "..\\escape.py",
                    "src/../main.py", "/abs.py", "a.py:bad.py", "C:\\Windows\\test.py",
                    "C:relative.js", "//server/remote.py", "COM1.py", "name. /file.py"):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                self.p.preview(self.folder, [edit(rel, "", "hidden")])
        for bad in (".", "..", "//server/share", "C:relative"):
            with self.assertRaises(ValueError):
                self.p.info(bad)
        for blob in (b"\xff", b"text\0", b"a" * (1024**2 + 1),
                     b"api_key = 'abcde009923451234'"):
            self.file.write_bytes(blob)
            with self.assertRaises(ValueError):
                self.p.read(self.folder, "main.py")

    def test_app_storage_and_private_folders_are_not_project_inputs(self):
        private = self.base / ".git" / "hooks"
        private.mkdir(parents=True)
        for path in (projects._APP, projects._APP / "static", self.data, private, Path.home()):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.p.info(path)
        (self.data / "note.txt").write_text("hidden")
        self.assertIn("소스 코드/main.py", self.p.tree(self.base))
        self.assertNotIn("data/note.txt", self.p.tree(self.base))
        with self.assertRaises(ValueError):
            self.p.read(self.base, "data/note.txt")
        with self.assertRaises(ValueError):
            self.p.preview(self.base, [edit("data/new.txt", "", "new")])

    def test_snapshot_must_match_at_proposal_time_even_when_snippet_still_matches(self):
        expected = {"main.py": self.p.read(self.folder, "main.py")}
        self.file.write_bytes(self.file.read_bytes() + b"# new edit\r\n")
        with self.assertRaises(ValueError):
            self.p.preview(self.folder, [self.update], expected=expected)
        with self.assertRaises(ValueError):
            self.p.preview(self.folder, [self.update], expected={})
        expected["main.py"] = self.p.read(self.folder, "main.py")
        proposal = self.p.preview(self.folder, [self.update, edit("new.txt", "", "ok")],
                                  expected=expected)
        self.assertEqual(proposal["status"], "pending")

    def test_refuses_links_and_rechecks_after_preview(self):
        path = self.root / "nested"
        path.mkdir()
        pending = self.p.preview(self.folder, [edit("nested/new.py", "", "pass")])
        path.rmdir()
        external = self.base / "external"
        external.mkdir()
        try:
            path.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlink unavailable: {exc}")
        with self.assertRaises(ValueError):
            self.p.apply(self.folder, pending["id"])
        self.assertFalse((external / "new.py").exists())
        with self.assertRaises(ValueError):
            self.p.info(str(path))
        link = self.root / "link.py"
        link.symlink_to(self.file)
        with self.assertRaises(ValueError):
            self.p.read(self.folder, "link.py")
        self.assertNotIn("link.py", self.p.tree(self.folder))
        link.unlink()
        os.link(self.file, link)
        with self.assertRaises(ValueError):
            self.p.read(self.folder, "main.py")

    def test_preview_exact_replacements_and_creation_persist_across_restarts(self):
        original = b"\xef\xbb\xbf" + self.file.read_bytes()
        self.file.write_bytes(original)
        self.file.chmod(0o755)
        proposals = [self.update, edit("main.py", "value", "answer"),
                     edit("docs/문서.md", "", "추가\n")]
        record = self.p.preview(self.folder, proposals)
        self.assertEqual(record["changes"], proposals)
        self.assertEqual(record["files"], ["main.py", "docs/문서.md"])
        self.assertEqual(record["status"], "pending")
        self.assertIn("--- a/main.py", record["diff"])
        self.assertIn("+    return 2", record["diff"])
        self.assertIn("--- /dev/null", record["diff"])
        self.assertEqual(original, self.file.read_bytes())
        self.assertFalse((self.root / "docs").exists())
        other = Projects(self.data)
        ident = record["id"]
        self.assertEqual(other.review(self.folder, ident)["diff"], record["diff"])
        with self.assertRaises(ValueError):
            other.apply(self.data, ident)
        self.assertEqual(other.apply(self.folder, ident)["status"], "applied")
        self.assertEqual(self.file.read_bytes(), original.replace(b"value", b"answer").replace(b"1", b"2"))
        if os.name != "nt":
            self.assertTrue(os.access(self.file, os.X_OK))
        self.assertEqual((self.root / "docs/문서.md").read_text(encoding="utf-8"), "추가\n")
        with self.assertRaises(ValueError):
            other.apply(self.folder, ident)
        self.assertEqual(Projects(self.data).undo(self.folder, ident)["status"], "undone")
        self.assertEqual(self.file.read_bytes(), original)
        self.assertFalse((self.root / "docs/문서.md").exists())
        self.assertFalse((self.root / "docs").exists())
        self.assertEqual(self.p.info(self.folder)["records"][0]["status"], "undone")
        with self.assertRaises(ValueError):
            self.p.undo(self.folder, ident)

    def test_undo_preserves_existing_directories_and_unrelated_user_files(self):
        (self.root / "existing").mkdir()
        ident = self.p.preview(self.folder, [edit("extra/sub/file.txt", "", "new"),
                                             edit("existing/doc.md", "", "text")])["id"]
        self.p.apply(self.folder, ident)
        (self.root / "extra/another.txt").write_text("mine")
        self.p.undo(self.folder, ident)
        self.assertTrue((self.root / "existing").is_dir())
        self.assertEqual((self.root / "extra/another.txt").read_text(), "mine")
        self.assertFalse((self.root / "extra/sub").exists())

    def test_preflight_all_changes_before_writing_and_refuse_undo_conflicts(self):
        new = self.root / "new.txt"
        record = self.p.preview(self.folder, [self.update, edit("new.txt", "", "model")])
        new.write_text("external", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.p.apply(self.folder, record["id"])
        self.assertIn(b"return 1", self.file.read_bytes())
        self.assertEqual(new.read_text(), "external")
        new.unlink()
        self.p.apply(self.folder, record["id"])
        new.write_text("external", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.p.undo(self.folder, record["id"])
        self.assertIn(b"return 2", self.file.read_bytes())
        self.assertEqual(self.p.review(self.folder, record["id"])["status"], "applied")

    def test_overlapping_nonunique_and_missing_source_edits_are_rejected(self):
        self.file.write_bytes(b"aaaa\n12345")
        for changes in ([edit("main.py", "aaa", "foo")],
                        [edit("main.py", "123", "one"), edit("main.py", "345", "two")],
                        [edit("main.py", "missing", "foo")], [edit("main.py", "", "overwrite")],
                        [edit("main.py", "123", "123")], [edit("unknown.py", "abc", "def")], []):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.p.preview(self.folder, changes)
        self.assertEqual(self.p.info(self.folder)["records"], [])

    def test_io_failure_rolls_back_prior_file_without_marking_as_applied(self):
        ident = self.p.preview(self.folder, [self.update, edit("new.py", "", "pass")])["id"]
        write = projects._write

        def failing_write(root, path, expected, content):
            if path == "new.py":
                raise OSError("simulated failure")
            return write(root, path, expected, content)

        with patch.object(projects, "_write", side_effect=failing_write), self.assertRaises(OSError):
            self.p.apply(self.folder, ident)
        self.assertIn(b"return 1", self.file.read_bytes())
        self.assertEqual(self.p.review(self.folder, ident)["status"], "pending")

    def test_refuses_corrupted_backup_and_changed_source(self):
        ident = self.p.preview(self.folder, [self.update])["id"]
        original = self.file.read_bytes()
        self.file.write_bytes(b"new")
        with self.assertRaises(ValueError):
            self.p.apply(self.folder, ident)
        self.assertEqual(self.file.read_bytes(), b"new")
        self.file.write_bytes(original)
        db = sqlite3.connect(self.p.path)
        with db:
            db.execute("UPDATE backups SET edited=? WHERE proposal=?", (b"corrupted", ident))
        db.close()
        with self.assertRaises(ValueError):
            self.p.apply(self.folder, ident)
        self.assertEqual(self.file.read_bytes(), original)

    def test_fixed_runners_and_no_code_execution_during_syntax_check(self):
        with self.assertRaises(ValueError):
            self.p.test(self.folder, "unittest && more")
        self.file.write_text("open('called.txt','w').close()\n", encoding="utf-8")
        self.assertTrue(self.p.test(self.folder, "syntax")["ok"])
        self.assertFalse((self.root / "called.txt").exists())
        self.file.write_text("def (", encoding="utf-8")
        report = self.p.test(self.folder, "syntax")
        self.assertFalse(report["ok"])
        self.assertIn("main.py", report["text"])
        self.file.unlink()
        test = self.root / "test_simple.py"
        test.write_text("import unittest\nclass T(unittest.TestCase):\n"
                        "    def test_ok(self): self.assertEqual(3, 1+2)\n", encoding="utf-8")
        self.assertTrue(self.p.test(self.folder, "unittest")["ok"])
        with patch.object(projects, "_run_test", return_value={"ok": True, "text": ""}) as run:
            self.p.test(self.folder, "pytest")
            self.assertIn("pytest", run.call_args.args[1])
        if shutil.which("node"):
            (self.root / "ok.test.js").write_text("require('node:test')('ok', () => {});")
            self.assertTrue(self.p.test(self.folder, "node")["ok"])

    def test_runner_handles_timeout_and_large_output(self):
        test = self.root / "test_limit.py"
        test.write_text("import time\ntime.sleep(10)\n")
        with patch.object(projects, "_TEST_SECONDS", 0.2):
            result = self.p.test(self.folder, "unittest")
            self.assertFalse(result["ok"])
            self.assertIn("시간 제한", result["text"])
        test.write_text("print('y'*200000)\n")
        result = self.p.test(self.folder, "unittest")
        self.assertFalse(result["ok"])
        self.assertLess(len(result["text"]), 100)

    def test_embedded_python_uses_bundled_unittest_and_system_pytest(self):
        with patch.object(Path, "glob", return_value=["python314._pth"]), \
             patch.object(projects, "_installed", return_value="py.exe") as find, \
             patch.object(projects, "_run_test") as run:
            self.p.test(self.folder, "unittest")
            find.assert_not_called()
            self.assertEqual(run.call_args.args[1][0], projects.sys.executable)
            self.p.test(self.folder, "pytest")
            find.assert_called_once_with("py", self.root)
            self.assertEqual(run.call_args.args[1][:2], ["py.exe", "-3"])

    def test_unittest_discovers_imports_in_nonpackage_tests_directory(self):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_main.py").write_text(
            "import unittest\nfrom main import value\nclass Sample(unittest.TestCase):\n"
            "    def test_value(self): self.assertEqual(value(), 1)\n", encoding="utf-8")
        result = self.p.test(self.folder, "unittest")
        self.assertTrue(result["ok"], result["text"])
        self.assertIn("test_value", result["text"])


if __name__ == "__main__":
    unittest.main()
