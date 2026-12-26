"""07. 명시한 조건과 XLSX 식별자가 원문대로 쓰이는지 확인한다."""
import unittest
from xml.etree.ElementTree import fromstring

from table_engine import query
from table_import import _cell


class LiteralConditions(unittest.TestCase):
    def test_explicit_values_keep_korean_endings(self):
        for label in ("일반인", "일반한", "일반만", "일반행", "일반주문"):
            rows = f"분류,금액\n일반,10\n{label},25"
            with self.subTest(label=label):
                out = query(rows, f"분류={label} 금액 합계")
                self.assertEqual(out["value"], "25")
                self.assertEqual(out["plan"]["filters"], [["분류", "=", label]])
                self.assertEqual(out["groups"][0]["lines"], [3])
                self.assertEqual(query(rows, "분류=일반 금액 합계")["value"], "10")

    def test_no_fallback_to_shorter_value(self):
        out = query("분류,금액\n일반,10", "분류=일반인 금액 합계")
        self.assertEqual((out["status"], out["value"], out["evidence"]), ("unsupported", "", []))

    def test_multiple_filters_and_natural_language(self):
        rows = "분류,ID,금액\n일반,Ab-001,10\n일반인,Ab-001,25\n일반인,AB-001,50"
        for condition, expected in (("분류=일반인, ID=Ab-001", "25"), ('ID = "Ab-001" AND 분류 = 일반인', "25"),
                                    ("분류가 일반인인 행의", "75"), ("분류='일반인'인 행의", "75")):
            with self.subTest(condition=condition):
                self.assertEqual(query(rows, f"{condition} 금액 합계")["value"], expected)
        self.assertEqual(query(rows, "분류가 일반인 금액 합계")["value"], "10")

    def test_group_keyword_in_literal(self):
        rows = "분류,지점,금액\n일반,동구,10\n지점별,남구,25"
        out = query(rows, "분류 = 지점별 지점별 금액 합계")
        self.assertEqual([(g["key"], g["sum"]) for g in out["groups"]], [("남구", "25")])


class ExcelIdentifiers(unittest.TestCase):
    @staticmethod
    def cell(raw, kind="n", fmt="0000"):
        node = fromstring(f'<c xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                          f't="{kind}" s="1"><v>{raw}</v></c>')
        return _cell(node, [], {1: fmt}, False)

    def test_integer_forms_and_lookup(self):
        for raw, expected in (("12", "0012"), ("12.0", "0012"), ("1.2E+1", "0012"),
                              ("0.000", "0000"), ("12345.0", "12345"), ("-12.0", "-0012")):
            with self.subTest(raw=raw):
                self.assertEqual(self.cell(raw), expected)
        rows = f"ID\t금액\n12\t10\n{self.cell('12.0')}\t25"
        self.assertEqual(query(rows, "ID=0012 금액 합계", delimiter="\t")["value"], "25")

    def test_no_rounding_or_text_conversion(self):
        for raw in ("12.5", "12.00000000000000000000000000001", "Ab-001", "1_2", "NaN",
                    "Infinity", "1E99999999"):
            with self.subTest(raw=raw):
                self.assertEqual(self.cell(raw), raw)
        self.assertEqual(self.cell("12.0", fmt="0.00"), "12.0")
        self.assertEqual(self.cell("1E2", kind="str"), "1E2")
        self.assertEqual(self.cell("12.0", kind="str"), "12.0")
