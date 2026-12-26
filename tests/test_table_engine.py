"""Offline, independent examples. No workbook paths, SQL, spreadsheets or GPU required."""
import json
from pathlib import Path
import threading
import unittest

import assistant_tools
from table_engine import query, export_csv


class TableTests(unittest.TestCase):
    rows = "코드,지점,상태,금액\n007,서면,접수,0.1\n07,울산,접수,0.2\n6,서면,취소,5"

    def test_d2_via_actual_tools(self):
        source = Path(__file__).resolve().parents[1] / "examples/check-ko.jsonl"
        case = next(x for x in map(json.loads, source.read_text("utf-8-sig").splitlines()) if x["qa_id"] == "d2")
        result = assistant_tools.AutoTools(None, None).run("docs", case["question"], "",
                         [{"title": "접수.csv", "body": case["context"]}], {})
        excerpt = result["references"][0]["excerpt"]
        self.assertIn("2행 선택", excerpt)
        self.assertIn("합계 25", excerpt)
        self.assertIn("근거 행 3, 4", excerpt)
        self.assertNotIn("합계 45", result["context"])

    def test_conditions(self):
        self.assertEqual(query(self.rows, "상태가 접수이고 지점이 서면인 금액 합계")["value"], "0.1")
        self.assertEqual(query(self.rows, "상태=접수, 금액이 0.2 이상 금액 합계")["value"], "0.2")
        self.assertEqual(query(self.rows, "접수 상태인 금액 합계")["value"], "0.3")
        self.assertEqual(query(self.rows, "코드 007의 지점")["value"], "서면")
        self.assertEqual(query(self.rows, "코드 07의 지점")["value"], "울산")
        self.assertEqual(query(self.rows, "코드 6의 금액")["value"], "5")

    def test_group_and_export(self):
        x = query(self.rows, "상태가 접수인 지점별 금액 합계")
        self.assertEqual([(g["key"], g["sum"]) for g in x["groups"]], [("서면", "0.1"), ("울산", "0.2")])
        self.assertEqual(x["value"], "")
        self.assertIn("울산,1,0,0.2", export_csv(x))
        x = query("지점,수량\n=CMD(),3", "지점별 수량 합계")
        self.assertIn("'=CMD()", export_csv(x))

    def test_reject_partial_results(self):
        for q in ["지난달 접수 상태인 금액 합계", "접수 또는 취소인 금액 합계", "코드 합계", "미정 상태인 금액 합계"]:
            with self.subTest(q=q):
                out = query(self.rows, q)
                self.assertEqual(out["status"], "unsupported")
                self.assertNotIn("합계", out["summary"])
        for s in ["1,7", "2원", "NaN", "1e6", "=SUM(A1)", "007"]:
            self.assertEqual(query(f"금액\n1\n{s}", "금액 합계")["status"], "unsupported")
        self.assertEqual(query(self.rows, plan={"sql": "select 1"})["status"], "unsupported")

    def test_precision_and_multiline_tsv(self):
        out = query('이름\t값\n"줄\n바꿈"\t-0.000001\nB\t2.2', "값 합계", delimiter="\t")
        self.assertEqual(out["value"], "2.199999")
        self.assertEqual(out["groups"][0]["lines"], [2, 4])
        self.assertEqual(out["groups"][0]["avg"], "1.1")
        self.assertEqual(query("값\n" + "9"*64 + "\n1", "값 합계")["value"], "1" + "0"*64)

    def test_missing_and_duplicate(self):
        self.assertEqual(query("번호,답\n1,가\n1,나", "번호 1의 답")["status"], "unsupported")
        out = query("값\n0\n-\n6", plan=dict(value="값", op="avg", missing=["", "-"]))
        self.assertEqual((out["value"], out["groups"][0]["missing"]), ("3", 1))

    def test_many_to_one(self):
        data = "코드,수량\n01,2\n01,3\n1,7"
        plan = dict(value="수량", multiply="단가")
        ref = "코드,단가\n01,1.1\n1,3"
        self.assertEqual(query(data, plan=plan, reference=ref, join_key="코드")["value"], "26.5")
        for bad in (ref + "\n01,3", "코드,단가\n01,1.1"):
            self.assertEqual(query(data, plan=plan, reference=bad, join_key="코드")["status"], "unsupported")

    def test_period_and_timezone(self):
        data = "일자,금액\n2024-02-28,5\n2024-02-29,10\n2024-03-01,30"
        plan = dict(value="금액", period=["일자", "2024-02-29", "2024-03-01"])
        self.assertEqual(query(data, plan=plan)["value"], "40")
        data = "시각UTC,금액\n2025-10-31 14:59,1\n2025-10-31 15:00,2\n2025-11-01 15:00,4"
        self.assertEqual(query(data, plan=dict(value="금액", kst=["시각UTC", "2025-11-01"]))["value"], "2")

    def test_cancel(self):
        token = threading.Event()
        token.set()
        with self.assertRaises(InterruptedError):
            query(self.rows, "금액 합계", cancel=token)


if __name__ == "__main__":
    unittest.main()
