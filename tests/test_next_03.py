"""Offline QMD 2.9 contract. Only temporary source files and SQLite fixtures."""
from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import shared_tools as st


class QmdProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="QMD 모의 & ")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.home = root / "tools"
        self.a, self.b, self.docs = (root / name for name in ("가", "나", "외부 문서"))
        for folder in (self.a, self.b, self.docs):
            folder.mkdir()
        self.source = self.docs / "원본 문서.md"
        self.source.write_text("초안", "utf-8")
        self.calls = []
        self.skip_update = False
        self.during = {}
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.npm = stack.enter_context(patch.object(st.SharedTools, "_npm", return_value=["node", "qmd"]))
        stack.enter_context(patch.object(st, "_embedding", side_effect=lambda p: p.touch()))
        stack.enter_context(patch.object(st, "_run", side_effect=self.cli))

    def cli(self, cmd, cwd, timeout, env):
        self.assertEqual(cmd[:3], ["node", "qmd", "--index"])
        name, op = cmd[3:5]
        db = Path(env["INDEX_PATH"])
        self.assertEqual(db, self.home / (name + ".sqlite"))
        config = self.home / (name + ".yml")
        self.calls.append((op, db))
        if op in self.during:
            self.during[op]()
        with closing(sqlite3.connect(db)) as conn, conn:
            if op == "collection":
                self.assertEqual(cmd[5:], ["add", str(self.docs), "--name", "evidence", "--mask", "**/*.md"])
                config.write_text(cmd[6], "utf-8")
                conn.executescript("""
                    CREATE TABLE documents(path TEXT, hash TEXT, active INTEGER);
                    CREATE TABLE content_vectors(hash TEXT PRIMARY KEY, total_chunks INTEGER);
                """)
            if op in ("collection", "update") and not self.skip_update:
                folder = Path(config.read_text("utf-8"))
                conn.execute("UPDATE documents SET active=0")
                for path in folder.rglob("*.md"):
                    conn.execute("INSERT INTO documents VALUES (?,?,1)",
                                 (path.relative_to(folder).as_posix(), sha256(path.read_bytes()).hexdigest()))
            if op == "embed":
                conn.execute("INSERT OR IGNORE INTO content_vectors SELECT hash,1 FROM documents WHERE active=1")
            if op == "query":
                self.assertIn("--no-rerank", cmd)
                return "\n".join(path for path, in conn.execute("SELECT path FROM documents WHERE active=1"))
        return ""

    def index(self, project):
        return st.SharedTools(self.home).run("qmd_index", {"path": str(self.docs), "project": str(project)})

    def search(self, project):
        return st.SharedTools(self.home).run("qmd_search", {"query": "안내", "project": str(project)})

    def stale(self, project):
        before = self.npm.call_count
        with self.assertRaises(ValueError):
            self.search(project)
        self.assertEqual(before, self.npm.call_count)

    def test_restart_edit_preserving_size_and_timestamp_add_rename_delete(self):
        self.index(self.a)
        first_db = self.calls[0][1]
        record = json.loads(first_db.with_suffix(".json").read_text("utf-8"))
        self.assertEqual(record["files"], {self.source.name: sha256(self.source.read_bytes()).hexdigest()})
        self.assertNotIn("초안", str(record))
        self.assertIn(self.source.name, self.search(self.a))
        old = self.source.stat()
        self.source.write_text("수정", "utf-8")
        os.utime(self.source, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.stale(self.a)
        self.index(self.a)
        second = self.docs / "하위" / "복사.md"
        second.parent.mkdir()
        second.write_text("수정", "utf-8")
        self.stale(self.a)
        self.index(self.a)
        self.assertIn("하위/복사.md", self.search(self.a))
        renamed = second.rename(second.with_name("변경.md"))
        self.stale(self.a)
        self.index(self.a)
        self.assertNotIn("복사.md", self.search(self.a))
        renamed.unlink()
        self.stale(self.a)
        self.index(self.a)
        self.assertNotIn("변경.md", self.search(self.a))
        self.assertEqual(self.source.read_text("utf-8"), "수정")
        self.assertEqual({db for op, db in self.calls}, {first_db})
        self.assertEqual(sum(op == "update" for op, db in self.calls), 4)
        self.source.unlink()
        self.stale(self.a)
        with self.assertRaisesRegex(ValueError, "Markdown"):
            self.index(self.a)
        self.stale(self.a)

    def test_scope_never_falls_back_to_global_or_another_project(self):
        self.index("")
        self.stale(self.a)
        self.index(self.a)
        self.stale(self.b)
        self.index(self.b)
        self.assertEqual(len({db for _, db in self.calls}), 3)
        self.source.rename(self.source.with_name("새 파일.md"))
        self.index(self.b)
        self.assertIn("새 파일.md", self.search(self.b))
        self.stale(self.a)
        self.stale("")

    def test_stale_cli_row_after_same_content_rename_is_rejected(self):
        self.index(self.a)
        self.source.rename(self.source.with_name("수정.md"))
        self.skip_update = True
        with self.assertRaisesRegex(ValueError, "다시 색인"):
            self.index(self.a)
        self.stale(self.a)
        self.skip_update = False
        self.index(self.a)
        self.assertIn("수정.md", self.search(self.a))

    def test_mid_query_and_mid_embedding_changes_do_not_escape(self):
        self.index(self.a)
        self.during["query"] = lambda: self.source.write_text("검색 중 변경", "utf-8")
        with self.assertRaisesRegex(ValueError, "다시 색인"):
            self.search(self.a)
        self.during["embed"] = self.source.unlink
        with self.assertRaisesRegex(ValueError, "다시 색인"):
            self.index(self.a)
        self.stale(self.a)

    def test_failed_refresh_invalidates_previous_snapshot_even_after_source_revert(self):
        self.index(self.a)
        self.source.write_text("다른 내용", "utf-8")
        self.during["embed"] = self.fail_embed
        with self.assertRaisesRegex(RuntimeError, "실패"):
            self.index(self.a)
        self.source.write_text("초안", "utf-8")
        self.stale(self.a)
        self.during.clear()
        self.index(self.a)
        self.assertIn(self.source.name, self.search(self.a))

    @staticmethod
    def fail_embed():
        raise RuntimeError("모의 실패")

    def test_limits_and_invalid_projects_precede_install(self):
        for project in (None, 0, False, ".", "//server/share", str(self.docs / "..")):
            with self.subTest(project=project), self.assertRaises(ValueError):
                st.SharedTools(self.home).run("qmd_index", {"path": str(self.docs), "project": project})
        with patch.object(st, "_QMD_SCAN_BYTES", 2), self.assertRaises(ValueError):
            self.index(self.a)
        with patch.object(st.time, "monotonic", side_effect=[0, 31]), self.assertRaises(ValueError):
            self.index(self.a)
        self.npm.assert_not_called()

    def test_external_hardlink_rejected_and_original_intact(self):
        linked = self.b / "링크.md"
        try:
            os.link(self.source, linked)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            self.index(self.a)
        self.npm.assert_not_called()
        self.assertEqual(linked.read_text("utf-8"), "초안")

    def test_missing_snapshot_mismatched_folder_and_stale_index_block_before_query(self):
        self.index(self.a)
        db = self.calls[0][1]
        manifest = db.with_suffix(".json")
        saved = manifest.read_bytes()
        manifest.unlink()
        self.stale(self.a)
        manifest.write_bytes(saved)
        with self.assertRaises(ValueError):
            st.SharedTools(self.home).run("qmd_search", {"project": str(self.a), "query": "문서",
                                                       "path": str(self.b)})
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE documents SET hash='old' WHERE active=1")
        self.stale(self.a)
        self.assertNotIn("query", [op for op, db in self.calls])

    def test_legacy_global_index_with_documents_requires_reindex(self):
        self.index("")
        self.calls[0][1].with_suffix(".json").unlink()
        self.stale("")
        self.index("")
        self.assertIn(self.source.name, self.search(""))

    def test_missing_source_folder_and_unindexed_addition(self):
        self.index(self.a)
        (self.docs / "추가.md").write_text("추가 내용", "utf-8")
        self.skip_update = True
        with self.assertRaisesRegex(ValueError, "다시 색인"):
            self.index(self.a)
        self.docs.rename(self.docs.with_name("옮긴 폴더"))
        self.stale(self.a)


if __name__ == "__main__":
    unittest.main()
