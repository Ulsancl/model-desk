"""T39. 실모델 없이 M5 취소 전달과 단일 슬롯 후속 요청을 함께 검사한다."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import slot_recovery as recovery


class SlotRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # M5의 web/runtime 모듈과 다른 Desk 시험의 sys.path를 분리한다.
        command = [sys.executable, "-I", "-B", "-X", "utf8", recovery.__file__, "--repeat", "2"]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=50)
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.report = json.loads(result.stdout)
        cls.rows = {(c["body_bytes"], c["stage"]): c["samples"] for c in cls.report["cases"]}

    def test_all_sizes_and_stages_reach_next_answer(self):
        self.assertIs(self.report["mock"], True)
        self.assertIs(self.report["model_loaded"], False)
        self.assertEqual(self.report["repeat"], 2)
        self.assertEqual(len(self.report["cases"]), 9)
        self.assertEqual(set(self.rows), {
            (size, stage) for size in (1024, 4096, 65536)
            for stage in ("waiting", "before_first", "streaming")})
        self.assertEqual(self.report["controls"], 36)
        self.assertEqual(self.report["unexpected_stops"], 0)
        for case in self.report["cases"]:
            with self.subTest(size=case["body_bytes"], stage=case["stage"]):
                expected = "queue_withdrawn" if case["stage"] == "waiting" else "worker_disconnect"
                self.assertEqual(case["release_event"], expected)
                self.assertEqual(len(case["samples"]), 2)
                for row in case["samples"]:
                    self.assertGreater(row["client_cancel_ms"], 0)
                    self.assertLessEqual(row["client_cancel_ms"], row["next_start_ms"])
                    self.assertGreater(row["release_ms"], 0)
                    self.assertLessEqual(row["release_ms"], row["next_start_ms"])
                    self.assertLessEqual(row["next_start_ms"], row["next_delta_ms"])
                    self.assertEqual((row["controls"], row["unexpected_stops"]), (2, 0))
                self.assertEqual(case["p95"]["next_start_ms"],
                                 max(row["next_start_ms"] for row in case["samples"]))

    def test_missing_case_or_repeat_fails(self):
        rows = self.rows.copy()
        key = (1024, "waiting")
        missing = rows.pop(key)
        with self.assertRaisesRegex(RuntimeError, "조건 누락"):
            recovery.summarize(rows, 2)
        rows[key] = missing[:1]
        with self.assertRaisesRegex(RuntimeError, "반복 측정 누락"):
            recovery.summarize(rows, 2)

    def test_invalid_observation_or_control_fails(self):
        key = (65536, "streaming")
        for change in ({"client_cancel_ms": None}, {"next_start_ms": None}, {"next_delta_ms": float("nan")},
                       {"release_ms": 0}, {"controls": 1}, {"unexpected_stops": 1}):
            with self.subTest(change=change):
                rows = self.rows.copy()
                first, second = rows[key]
                rows[key] = [dict(first, **change), second]
                with self.assertRaises(RuntimeError):
                    recovery.summarize(rows, 2)

    def test_missing_proxy_never_substitutes_a_fake(self):
        with patch.object(recovery, "M5", Path(__file__)):
            with self.assertRaisesRegex(RuntimeError, "M5 소스 누락"):
                recovery.run(2)

    def test_repeat_limits_checked_before_starting_servers(self):
        for invalid in (0, 1, True, 2.5, 101):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "반복 횟수"):
                recovery.run(invalid)


if __name__ == "__main__":
    unittest.main()
