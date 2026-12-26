"""Real fixed-command regression tests on disposable local projects."""
from pathlib import Path
import json
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import project_checks
from projects import Projects


class RegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "한글 작업"
        shutil.copytree(Path(__file__).resolve().parents[1] / "examples/shipping-demo", self.root)
        self.projects = Projects(self.base / "storage")
        self.src = self.root / "shipping.py"
        self.src.write_bytes(self.src.read_bytes() + b"\n# uncommitted\n")
        self.initial = self.src.read_bytes()
        self.change = dict(path="shipping.py", before="amount > 50000", after="amount >= 50000")

    def propose(self, *extra):
        return self.projects.preview(self.root, [self.change, *extra])["id"]

    def compare(self, ident, kind="unittest"):
        return self.projects.compare_tests(self.root, ident, kind, approved=True)

    def test_approved_shipping_fix_uncommitted_edits_and_applied_form(self):
        ident = self.propose()
        result = self.compare(ident)
        self.assertTrue(result["ok"], result["text"])
        self.assertEqual(len(result["failures"]["resolved"]), 1, result)
        self.assertTrue(result["failures"]["resolved"][0].endswith(".test_at_threshold"))
        self.assertEqual(result["changes"]["modified"], ["shipping.py"])
        self.assertEqual(self.src.read_bytes(), self.initial)
        self.assertEqual(self.projects.review(self.root, ident)["status"], "pending")
        self.projects.apply(self.root, ident)
        self.assertEqual(self.compare(ident)["failures"], result["failures"])
        self.assertIn(b"# uncommitted", self.src.read_bytes())
        self.projects.undo(self.root, ident)
        self.assertEqual(self.src.read_bytes(), self.initial)
        with self.assertRaises(ValueError):
            self.compare(ident)

    def test_new_existing_and_fixed_failures_are_independent(self):
        tests = self.root / "tests" / "test_other.py"
        tests.write_text("import unittest\nfrom shipping import delivery_fee\n"
                         "class More(unittest.TestCase):\n"
                         "    def test_existing(self): self.fail('old')\n"
                         "    def test_new(self): self.assertEqual(delivery_fee(50000), 3000)\n")
        report = self.compare(self.propose())
        self.assertFalse(report["ok"])
        for label, case in [("existing", ".test_existing"), ("new", ".test_new"), ("resolved", ".test_at_threshold")]:
            self.assertEqual(len(report["failures"][label]), 1, report)
            self.assertTrue(report["failures"][label][0].endswith(case), report)

    def test_created_deleted_modified_and_renamed_by_tests_only_in_copies(self):
        for name in ("old.txt", "gone.txt", "edited.txt"):
            (self.root / name).write_text(name)
        (self.root / ".env").write_text("excluded")
        (self.root / "secret.json").write_text("excluded")
        (self.root / "ordinary.py").write_text("password = 'synthetic_1234567890'")
        (self.root / "tests" / "test_files.py").write_text(
            "from pathlib import Path\nimport unittest\n"
            "class Changes(unittest.TestCase):\n"
            "    def test_file_changes(self):\n"
            "        for name in ('.env','secret.json','ordinary.py'):\n"
            "            self.assertFalse(Path(name).exists())\n"
            "        Path('old.txt').rename('new.txt')\n"
            "        Path('gone.txt').unlink()\n"
            "        Path('added.txt').write_text('created')\n"
            "        Path('edited.txt').write_text('updated')\n")
        ident = self.propose(dict(path="src/new.py", before="", after="x = 1\n"))
        result = self.compare(ident)
        self.assertTrue(result["ok"], result["text"])
        self.assertEqual(result["changes"]["added"], ["src/new.py"])
        self.assertGreater(result["excluded"], 0)
        for branch in result["side_effects"].values():
            self.assertEqual(branch, dict(added=["added.txt"], deleted=["gone.txt"],
                                         modified=["edited.txt"], renamed=[{"from":"old.txt", "to":"new.txt"}]))
        for name in ("old.txt", "gone.txt", "edited.txt"):
            self.assertEqual((self.root / name).read_text(), name)
        self.assertFalse((self.root / "src").exists())
        self.assertNotIn("synthetic_", json.dumps(result))

    def test_bad_approval_stale_target_wrong_project_or_tampering_never_runs(self):
        ident = self.propose()
        with patch.object(self.projects, "test") as run:
            for approved in (False, 1, "yes"):
                with self.assertRaises(ValueError):
                    self.projects.compare_tests(self.root, ident, "syntax", approved=approved)
            with self.assertRaises(ValueError):
                self.compare(ident, "unittest && other")
            with self.assertRaises(ValueError):
                self.projects.compare_tests(self.base, ident, "unittest", approved=True)
            self.src.write_bytes(self.initial + b"# later change")
            with self.assertRaises(ValueError):
                self.compare(ident)
            self.src.write_bytes(self.initial)
            db = sqlite3.connect(self.projects.path)
            with db:
                db.execute("UPDATE backups SET edited=? WHERE proposal=?", (b"corrupted", ident))
            db.close()
            with self.assertRaises(ValueError):
                self.compare(ident)
            run.assert_not_called()

    def test_ambiguous_moves_are_not_reported_as_renames(self):
        delta = project_checks.file_changes({"a":"x","b":"x"}, {"c":"x"})
        self.assertEqual(delta["renamed"], [])
        self.assertEqual(delta["deleted"], ["a", "b"])

    def test_missing_baseline_is_inconclusive_even_when_candidate_passes(self):
        ident = self.propose()
        with patch.object(self.projects, "test", side_effect=[
                dict(ok=False, text="검사 시간 제한을 초과해 중단했습니다."),
                dict(ok=True, text="test_new (a.B.test_new) ... ok")]):
            report = self.compare(ident)
        self.assertFalse(report["ok"])
        self.assertEqual(report["baseline"]["reason"], "timeout")
        self.assertIn("확정하지 못했습니다", report["text"])

    def test_hardlinked_files_never_enter_test_copies(self):
        import os
        outside = self.base / "outside.md"
        outside.write_text("private")
        os.link(outside, self.root / "linked.md")
        ident = self.propose()
        def probe(folder, kind):
            self.assertFalse((folder / "linked.md").exists())
            return dict(ok=True, text="검사 통과")
        with patch.object(self.projects, "test", side_effect=probe) as run:
            self.assertTrue(self.compare(ident, "syntax")["ok"])
            self.assertEqual(run.call_count, 2)

    def test_missing_or_skipped_test_is_never_counted_as_resolved(self):
        first = dict(ok=False, text="test_x (a.A.test_x) ... FAIL\n")
        after = dict(ok=True, text="test_x (a.A.test_x) ... skipped 'removed'\n")
        labels = project_checks.differences(project_checks.classify(first, "unittest"),
                                            project_checks.classify(after, "unittest"), "unittest")
        self.assertEqual(labels["resolved"], [])
        self.assertEqual(labels["unconfirmed"], ["a.A.test_x"])

    def test_error_classification_and_reported_node_or_pytest_names(self):
        for value, reason in [("검사 시간 제한", "timeout"), ("128 KiB", "output_limit"),
                              ("ModuleNotFoundError: flask", "missing_dependency")]:
            report = project_checks.classify(dict(ok=False, text=value), "unittest")
            self.assertEqual(report["reason"], reason)
        for kind, value, name in [("node", "✖ edge condition (4.6ms)", "edge condition"),
                                  ("node", "not ok 1 - threshold", "threshold"),
                                  ("pytest", "FAILED tests/a.py::test_x - assert 1", "tests/a.py::test_x")]:
            self.assertEqual(project_checks.classify(dict(ok=False, text=value), kind)["failed"], [name])
