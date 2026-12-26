"""T29 변이 검사. 운영 파일과 사용자 설정을 건드리지 않는 별도 사본에서 실행한다."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "화면 변이 검사에는 Node.js가 필요합니다.")
class MutationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "화면 검사"
        for name in ("static/lab.js", "static/studio.js", "static/desk.js",
                     "tests/check_fix_08.py", "tests/mutation_check.cjs"):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

    def check(self, code):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        original = snapshot()
        temp = self.root / "임시"
        temp.mkdir()
        result = subprocess.run(
            [NODE, "tests/mutation_check.cjs"], cwd=self.root, encoding="utf-8",
            env=dict(os.environ, PYTHON=sys.executable, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp)),
            capture_output=True, timeout=90,
        )
        self.assertEqual(original, snapshot())
        self.assertEqual(list(temp.iterdir()), [])
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        if code == 2:
            self.assertFalse(result.stdout)
            return result.stderr
        return json.loads(result.stdout)

    def test_frontend_mutations(self):
        report = self.check(0)
        rows = report["results"]
        self.assertEqual(report["total"], 6)
        self.assertEqual(len(rows), report["total"])
        self.assertEqual(report["survived"], 0)
        self.assertEqual(report["combinedRate"], 1)
        self.assertGreaterEqual(report["existing"], 4)
        self.assertEqual(report["existingRate"], report["existing"] / len(rows))
        self.assertGreater(report["ms"], 0)
        self.assertTrue(report["node"].startswith("v"))
        self.assertEqual({r["scenario"] for r in rows}, {
            "일반 답변 이스케이프", "코드 답변 이스케이프", "링크 차이 표시",
            "변경 없는 시작과 다중 첨부", "이미지", "승인 거부 및 다시 전송",
        })
        for row in rows:
            self.assertIn(row["status"], ("detected", "detected_extra"))
            if row["status"] == "detected_extra":
                self.assertIn("이스케이프", row["scenario"])

    def test_broken_baseline_is_not_a_detection(self):
        (self.root / "static/lab.js").write_text("const =", encoding="utf-8")
        self.assertIn("기준 검사 실행 오류", self.check(2))

    def test_ambiguous_target_stops_without_reporting_a_score(self):
        with (self.root / "static/studio.js").open("a", encoding="utf-8") as file:
            file.write("\n// return esc(s).replace\n")
        self.assertIn("변이 위치 확인 필요", self.check(2))

    def test_survivor_is_reported_and_fails_the_check(self):
        # 사본에서 참인 경우만 먼저 처리하면 기존 '차이 있음' 시나리오가 거짓 분기의 오류를 놓친다.
        lab = self.root / "static/lab.js"
        source = lab.read_text(encoding="utf-8")
        target = "data.different_sources?"
        self.assertEqual(source.count(target), 1)
        lab.write_text(source.replace(target, "data.different_sources===true||" + target), encoding="utf-8")
        report = self.check(1)
        self.assertEqual(report["survived"], 1)
        self.assertAlmostEqual(report["combinedRate"], 5 / 6)
        self.assertEqual([r["scenario"] for r in report["results"] if r["status"] == "survived"],
                         ["링크 차이 표시"])
