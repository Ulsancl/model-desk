"""Backward compatibility and validation of optional engine performance counters."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from vault import Vault, checked_metrics


class VaultMetricsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_upgrades_existing_database_without_fabricating_counts(self):
        path = self.directory / "desk.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE threads (id INTEGER PRIMARY KEY, title TEXT, updated INTEGER);
                CREATE TABLE turns (
                    id INTEGER PRIMARY KEY, thread INTEGER REFERENCES threads(id) ON DELETE CASCADE,
                    model TEXT, question TEXT, sources TEXT, answer TEXT, seconds REAL,
                    prompt INTEGER, completion INTEGER, created INTEGER);
                INSERT INTO threads VALUES (1,'이전 대화',123);
                INSERT INTO turns VALUES (1,1,'qwen','질문','[]','답변',1.5,10,3,123);
            """)
        db = Vault(self.directory)
        self.assertEqual(db.history(1)[0]["answer"], "답변")
        metrics = dict(cached_tokens=0, draft_tokens=17, accepted_tokens=14, decode_rate=83.25)
        reply = dict(text="새 답변", prompt_tokens=111, completion_tokens=16, **metrics)
        db.commit_turn(1, "mistral", "후속 질문", [], reply, 2.25)
        db = Vault(self.directory)
        for older, newer in (db.history(1), db.summary()["logs"][::-1]):
            for key, expected in metrics.items():
                self.assertIsNone(older[key])
                self.assertEqual(newer[key], expected)
            self.assertEqual((older["prompt"], older["completion"]), (10, 3))
            self.assertEqual((newer["prompt"], newer["completion"]), (111, 16))
        self.assertEqual(len(db.summary()["threads"]), 1)

    def test_invalid_metrics_cannot_break_storage(self):
        db = Vault(self.directory)
        reply = dict(text="확인", prompt_tokens=True, completion_tokens=2**75, cached_tokens="21",
                     draft_tokens=-3, accepted_tokens=[], decode_rate=float("nan"))
        result = db.commit_turn(0, "glimmer", "작업", [], reply, 1.0)
        turn = db.history(result["thread"])[0]
        self.assertEqual(turn["answer"], "확인")
        for key in ("prompt", "completion", "cached_tokens", "draft_tokens",
                    "accepted_tokens", "decode_rate"):
            self.assertIsNone(turn[key])
        for bad in (True, -0.1, float("inf"), "23.5", 2**5000):
            self.assertIsNone(checked_metrics(dict(decode_rate=bad))["decode_rate"])


if __name__ == "__main__":
    unittest.main()
