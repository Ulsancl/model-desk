"""In-memory OOXML protocol fixtures only. No spreadsheet engine or network."""
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

import table_import as imp
from table_engine import query
from assistant_tools import AutoTools


def package(target="worksheets/s1.xml", extra="", dtd="", hidden=False):
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:
        state = "hidden" if hidden else "visible"
        z.writestr("xl/workbook.xml", f'''{dtd}<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets>
           <sheet name="울산 판매" r:id="r1"/><sheet name="참조" r:id="r2" state="{state}"/>
           </sheets></workbook>''')
        z.writestr("xl/_rels/workbook.xml.rels", f'''<Relationships>
           <Relationship Id="r1" Type="{rel}/worksheet" Target="{target}"/>
           <Relationship Id="r2" Type="{rel}/worksheet" Target="/xl/worksheets/s2.xml"/>
           <Relationship Id="r3" Type="{rel}/externalLink" TargetMode="External" Target="https://example.invalid/file"/>
           </Relationships>''')
        z.writestr("xl/styles.xml", f'''<styleSheet xmlns="{ns}">
           <numFmts><numFmt numFmtId="164" formatCode="0000"/></numFmts>
           <cellXfs><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>''')
        z.writestr("xl/sharedStrings.xml", f'''<sst xmlns="{ns}">
           <si><t>코드</t></si><si><r><t>수</t></r><r><t>량</t></r></si>
           <si><t>상태</t></si><si><t>접수</t></si></sst>''')
        z.writestr("xl/worksheets/s1.xml", f'''<worksheet xmlns="{ns}"><sheetData>
           <row r="3"><c r="A3" t="s"><v>0</v></c><c r="B3" t="s"><v>1</v></c><c r="C3" t="s"><v>2</v></c></row>
           <row r="4"><c r="A4" s="1"><v>7</v></c><c r="B4"><v>14</v></c><c r="C4" t="s"><v>3</v></c></row>
           <row r="8"><c r="A8" t="inlineStr"><is><t>0070</t></is></c><c r="B8"><v>11</v></c><c r="C8" t="s"><v>3</v></c></row>
           {extra}</sheetData></worksheet>''')
        z.writestr("xl/worksheets/s2.xml", f'''<worksheet xmlns="{ns}"><sheetData>
           <row r="1"><c r="A1" t="s"><v>1</v></c></row>
           <row r="2"><c r="A2"><f>WEBSERVICE("https://example.invalid/")</f><v>123456</v></c></row>
           </sheetData></worksheet>''')
    return data.getvalue()


class ReadOnlyTables(unittest.TestCase):
    def test_multisheet_sparse_headers_and_source_rows(self):
        raw = package()
        with tempfile.TemporaryDirectory(prefix="업무 자료 ") as folder:
            path = Path(folder) / "자료 1.xlsx"
            path.write_bytes(raw)
            with patch("socket.socket", side_effect=AssertionError("network")):
                first, other = imp.read_tables(path)
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(first["sheet"], "울산 판매")
        self.assertIn("0007\t14", first["body"])
        self.assertIn("0070\t11", first["body"])
        out = query(first["body"], "접수 상태인 수량 합계", delimiter="\t")
        self.assertEqual(out["value"], "25")
        self.assertEqual(out["groups"][0]["lines"], [4, 8])
        context = AutoTools(None, None).run("docs", "접수 상태인 수량 합계", "", [first], {})["context"]
        self.assertIn("근거 행 4, 8", context)
        self.assertEqual(other["formulas"], 1)
        self.assertNotIn("123456", other["body"])
        self.assertNotIn("WEBSERVICE", other["body"])
        self.assertEqual(query(other["body"], "수량 합계", delimiter="\t")["status"], "unsupported")

    def test_subset_hidden_and_bad_names(self):
        self.assertEqual(len(imp.read_bytes("d.xlsx", package(), sheets=["참조"])), 1)
        self.assertEqual(len(imp.read_bytes("d.xlsx", package(hidden=True))), 1)
        for choice in ([], ["미등록"], ["참조"]):
            with self.assertRaises(ValueError):
                imp.read_bytes("d.xlsx", package(hidden=True), sheets=choice)

    def test_no_external_links_dtd_or_unsafe_locations(self):
        for t in ["https://example.invalid", "../a.xml", "//server/sheet.xml"]:
            with self.assertRaises(ValueError):
                imp.read_bytes("a.xlsx", package(target=t))
        with self.assertRaises(ValueError):
            imp.read_bytes("a.xlsx", package(dtd='<!DOCTYPE workbook [<!ENTITY x "a">]>'))
        for p in ("file.xlsx", "//host/test.xlsx", r"\\host\test.xlsx"):
            with self.assertRaises(ValueError):
                imp.read_tables(p)

    def test_invalid_or_oversized(self):
        with self.assertRaises(ValueError):
            imp.read_bytes("a.xlsx", b"not a zip")
        with patch.object(imp, "MAX_EXPANDED", 120):
            with self.assertRaises(ValueError):
                imp.read_bytes("a.xlsx", package())
        with self.assertRaises(ValueError):
            imp.read_bytes("a.tsv", b"x" * (imp.LIMIT + 1))
        with self.assertRaises(ValueError):
            imp.read_bytes("a.xlsx", package(extra='<row r="999999"><c r="B999999"><v>1</v></c></row>'))

    def test_formula_in_filter_never_gives_partial_total(self):
        extra = '<row r="9"><c r="B9"><v>45</v></c><c r="C9"><f>IF(1,1,0)</f><v>0</v></c></row>'
        table = imp.read_bytes("a.xlsx", package(extra=extra))[0]
        out = query(table["body"], "접수 상태인 수량 합계", delimiter="\t")
        self.assertEqual(out["status"], "unsupported")
        self.assertNotIn("합계 25", out["summary"])

    def test_calendar_epochs_and_1900_leap_bug(self):
        self.assertEqual(imp._excel_date("1", False, False), "1900-01-01")
        self.assertEqual(imp._excel_date("60", False, False), imp.ERROR)
        self.assertEqual(imp._excel_date("61.5", False, True), "1900-03-01 12:00:00")
        self.assertEqual(imp._excel_date("0", True, False), "1904-01-01")

    def test_delimited_text_and_cancel(self):
        for encoding in ("utf-8-sig", "cp949"):
            data = "코드\t수량\n0001\t11".encode(encoding)
            self.assertEqual(imp.read_bytes("a.tsv", data)[0]["body"], "코드\t수량\n0001\t11")
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            imp.read_bytes("a.xlsx", package(), cancel=stop)


if __name__ == "__main__":
    unittest.main()
