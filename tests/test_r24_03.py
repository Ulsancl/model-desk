"""Only synthetic files, a temporary SQLite index and an offline QMD stub."""
from contextlib import closing, ExitStack
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import shared_tools as st


class QmdStatusTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "tools"
        self.docs = root / "문서"
        self.project = str(root / "사업")
        self.docs.mkdir()
        Path(self.project).mkdir()
        self.file = self.docs / "report.md"
        self.file.write_text("초안\n보고서\n중간 결과", "utf-8")
        self.npm = stack.enter_context(patch.object(st.SharedTools, "_npm", return_value=["node", "qmd"]))
        self.run = stack.enter_context(patch.object(st, "_run", side_effect=self.cli))
        self.embed = stack.enter_context(patch.object(st, "_embedding", side_effect=lambda p: p.touch()))

    def cli(self, cmd, cwd, timeout, env):
        op = cmd[4]
        self.db = Path(env["INDEX_PATH"])
        if op == "query":
            return "evidence/report.md:3 중간 결과"
        if op == "collection":
            self.db.with_suffix(".yml").touch()
        if op in ("collection", "update"):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS documents(path TEXT, hash TEXT, active INTEGER);
                    CREATE TABLE IF NOT EXISTS content_vectors(hash TEXT, total_chunks INTEGER);
                    DELETE FROM documents;
                    DELETE FROM content_vectors;
                """)
                if self.file.exists():
                    digest = sha256(self.file.read_bytes()).hexdigest()
                    conn.execute("INSERT INTO documents VALUES (?,?,1)", (self.file.name, digest))
                    conn.execute("INSERT INTO content_vectors VALUES (?,1)", (digest,))
        return ""

    def index(self, project=""):
        st.SharedTools(self.home).run("qmd_index", {"path": str(self.docs), "project": project})

    def status(self, project=""):
        calls = (self.npm.call_count, self.run.call_count, self.embed.call_count)
        info = st.SharedTools(self.home).index_status(project)
        self.assertEqual(calls, (self.npm.call_count, self.run.call_count, self.embed.call_count))
        return info

    def assert_stale(self, project="", folder_exists=True):
        info = self.status(project)
        self.assertIs(info["stale"], True)
        self.assertTrue(info["reason"])
        self.assertEqual(info["folder"], str(self.docs) if folder_exists else "")
        before = self.npm.call_count
        with self.assertRaises(ValueError):
            st.SharedTools(self.home).run("qmd_search", {"project": project, "query": "안내"})
        self.assertEqual(before, self.npm.call_count)

    def test_verified_global_update_and_restart(self):
        self.index()
        self.index()
        self.assertIn("update", self.run.call_args_list[2].args[0])
        self.assertEqual(self.status(), dict(folder=str(self.docs), stale=False, reason=""))
        output = st.SharedTools(self.home).run("qmd_search", {"query": "한글 검색"})
        cmd, _, _, env = self.run.call_args.args
        self.assertIn("Qwen3-Embedding", env["QMD_EMBED_MODEL"])
        self.assertIn("report.md:3", output)
        self.assertIn("vec: 한글 검색", cmd)
        self.assertIn("5", cmd)
        self.assertIn("--no-rerank", cmd)

    def test_restart_after_last_deletion_and_failed_update_then_recover(self):
        self.index(self.project)
        original = self.file.read_bytes()
        self.file.unlink()
        self.assert_stale(self.project)
        with self.assertRaisesRegex(ValueError, "Markdown"):
            self.index(self.project)
        self.assert_stale(self.project)
        self.file.write_bytes(original)
        self.assert_stale(self.project)
        self.index(self.project)
        self.assertEqual(self.status(self.project), dict(folder=str(self.docs), stale=False, reason=""))

    def test_scope_and_live_source_validation(self):
        none = dict(folder="", stale=False, reason="")
        self.assertEqual(self.status(), none)
        self.assertFalse(self.home.exists())
        self.index()
        self.assertEqual(self.status(self.project), none)
        old = self.file.stat()
        self.file.write_text("수정\n보고서\n중간 결과", "utf-8")
        os.utime(self.file, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.index(self.project)
        self.assert_stale()
        self.assertFalse(self.status(self.project)["stale"])
        self.docs.rename(self.docs.with_name("이동"))
        self.assert_stale(self.project, folder_exists=False)

    def test_missing_or_invalid_manifest_and_missing_model(self):
        self.index()
        manifest = self.db.with_suffix(".json")
        saved = manifest.read_bytes()
        manifest.unlink()
        self.assert_stale()
        manifest.write_bytes(b"!" * len(saved))
        self.assert_stale()
        manifest.write_bytes(saved)
        (self.home / st._EMBED).unlink()
        self.assert_stale()

    def test_pathless_global_index_rejected_even_with_matching_hash(self):
        self.index()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("ALTER TABLE documents DROP COLUMN path")
        self.assert_stale()

    def test_empty_legacy_store_never_discloses_query_result(self):
        self.index()
        self.file.unlink()
        self.db.with_suffix(".json").unlink()
        self.db.write_bytes(b"")
        self.assertTrue(self.status()["stale"])
        output = st.SharedTools(self.home).run("qmd_search", {"query": "이전 보고서"})
        self.assertNotIn("report.md", output)
        self.assertIn("다시 색인", output)

    def test_corrupt_marker_or_database_is_not_reported_as_connected(self):
        self.index()
        self.db.write_bytes(b"invalid SQLite file")
        self.assertTrue(self.status()["stale"])
        self.assertEqual(st.SharedTools(self.home).index_path(), "")
        marker = self.home / "active-index.txt"
        for data in (b"", b"\xff", b"x" * 16385):
            marker.write_bytes(data)
            self.assert_stale(folder_exists=False)

    def test_pathless_global_index_with_empty_source_never_published(self):
        self.file.unlink()

        def pathless(cmd, cwd, timeout, env):
            if cmd[4] == "collection":
                with closing(sqlite3.connect(env["INDEX_PATH"])) as conn, conn:
                    conn.executescript("""
                        CREATE TABLE documents(active INTEGER, hash TEXT);
                        INSERT INTO documents VALUES (1,'item');
                        CREATE TABLE content_vectors(hash TEXT,total_chunks INTEGER);
                        INSERT INTO content_vectors VALUES('item',1);
                    """)
            return "기존 검색 결과"

        self.run.side_effect = pathless
        with self.assertRaises(ValueError):
            self.index()
        self.embed.assert_not_called()
        self.assertFalse((self.home / "active-index.txt").exists())
