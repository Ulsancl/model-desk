"""Docling 설치나 실제 문서 없이 PDF 변환 경로와 격리 실행을 확인한다."""
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

import document_tables as dt
import local_worker


def cell(row, col, text, header=False, h=1, w=1):
    return Obj(text=text, start_row_offset_idx=row, end_row_offset_idx=row+h,
               start_col_offset_idx=col, end_col_offset_idx=col+w, column_header=header)


def table(page, title, rows, headers=0):
    data = Obj(num_rows=len(rows), num_cols=len(rows[0]),
               table_cells=[cell(i, j, value, i < headers)
                            for i, row in enumerate(rows) for j, value in enumerate(row)])
    return Obj(label="table", prov=[Obj(page_no=page)], parent=Obj(cref="#/body"), data=data,
               caption_text=lambda doc: title, footnotes=[])


def document(*items, markdown="기존 본문"):
    return Obj(tables=[item for item in items if item.label == "table"],
               iterate_items=lambda: ((item, 1) for item in items),
               export_to_markdown=Mock(return_value=markdown))


def paragraph(text, page):
    return Obj(label="text", prov=[Obj(page_no=page)], text=text)


HEAD = ("번호", "금액")
BODY = ("001", "-1,002.40")
START = "| 번호 | 금액 |\n|:----|------:|\n| 001 | -1,002.40 |\n"
END = "| 002 | -3.10 |\n|:----|------:|\n| 003 | (200) |\n"


class PdfTables(unittest.TestCase):
    def setUp(self):
        self.first = table(2, "표 3 결산 (단위: 천원)", [HEAD, BODY], 1)
        self.following = table(3, "표 3 결산 (계속)", [("002", "-3.10"), ("003", "(200)")])

    def test_page_header_unit_and_first_data_row(self):
        raw = "제목\n\n" + START + "\n표 3 결산 (계속)\n\n" + END + "\n결론"
        doc = document(self.first, self.following, markdown=raw)
        result = dt.export_markdown(doc)
        self.assertTrue(result.startswith("제목\n\n2쪽"))
        self.assertTrue(result.endswith("\n결론"))
        self.assertIn(START, result)
        self.assertIn("3쪽 · 표 #2 · 표 3 결산 · 단위 천원 · 2쪽에서 계속", result)
        self.assertIn("| 번호 | 금액 |\n|:----|------:|\n| 002 | -3.10 |\n| 003 | (200) |", result)
        self.assertEqual(result.count("-3.10"), 1)
        doc.export_to_markdown.assert_called_once_with()
        self.assertEqual(self.following.data.table_cells[0].text, "002")

    def test_multiple_header_rows_merged_cells_and_footnote_refs(self):
        first = table(1, "결산", [["", "", ""]] * 3)
        first.data.table_cells = [
            cell(0, 0, "구분", True, h=2), cell(0, 1, "합계", True, w=2),
            cell(1, 1, "수입", True), cell(1, 2, "지출", True),
            cell(2, 0, "가"), cell(2, 1, "01"), cell(2, 2, "-2")]
        next_page = table(2, "결산 (계속)", [("나", "02", "-4"), ("다", "10", "8")])
        ref = Obj(resolve=Mock(return_value=Obj(text="주1) 환불 포함")))
        first.footnotes = [ref]
        raw = ("앞 문장\n\n| 구분 | 합계 | 합계 |\n|---|---|---|\n| 구분 | 수입 | 지출 |\n"
               "| 가 | 01 | -2 |\n\n| 나 | 02 | -4 |\n|---|---|---|\n| 다 | 10 | 8 |\n\n끝 문장")
        doc = document(paragraph("(단위： 원)", 1), first, next_page, markdown=raw)
        result = dt.export_markdown(doc)
        self.assertIn("병합 R1C1:R2C1, R1C2:R1C3", result)
        self.assertEqual(result.count("단위 원"), 2)
        self.assertIn("각주 주1) 환불 포함", result)
        self.assertIn("| 구분 | 합계 / 수입 | 합계 / 지출 |\n|---|---|---|\n| 나 | 02 | -4 |", result)
        ref.resolve.assert_called_once_with(doc)

    def test_repeated_headings_once_per_page_and_three_pages(self):
        second = table(3, "표 3 결산", [HEAD, BODY], 1)
        third = table(4, "표 3 결산 (계속)", [HEAD, BODY])
        doc = document(self.first, second, third, markdown="\n".join([START] * 3))
        result = dt.export_markdown(doc)
        self.assertEqual(result.count(START), 3)
        self.assertEqual(result.count("번호"), 3)
        self.assertEqual(result.count("단위 천원"), 3)
        self.assertEqual(result.count("2쪽에서 계속"), 2)

    def test_do_not_infer_from_width_or_similar_title(self):
        for other in (
            table(2, "표 3 결산 (계속)", [BODY]),
            table(4, "표 3 결산 (계속)", [BODY]),
            table(3, "표 4 결산 (계속)", [BODY]),
            table(3, "표 3 결산", [BODY]),
            table(3, "", [BODY]),
            table(3, "표 3 결산 (계속)", [("코드", "이름")], 1),
            table(3, "표 3 결산 (계속)", [("1", "2", "3")]),
            table(3, "표 3 결산 (계속) (단위: 원)", [BODY]),
        ):
            with self.subTest(title=other.caption_text(None)):
                _, item = dt.extract_tables(document(self.first, other))
                self.assertFalse(item.inherited)
                self.assertNotEqual(item.unit, "천원")

    def test_new_section_or_parent_or_ambiguous_provenance_blocks_link(self):
        for between in [paragraph("다음 절", 3), Obj(label="picture")]:
            _, out = dt.extract_tables(document(self.first, between, self.following))
            self.assertFalse(out.inherited)
        self.first.parent.cref = "#/groups/0"
        self.assertFalse(dt.extract_tables(document(self.first, self.following))[1].inherited)
        self.first.parent.cref = "#/body"
        self.first.prov.append(Obj(page_no=1))
        first, second = dt.extract_tables(document(self.first, self.following))
        self.assertEqual(first.pages, (2, 1))
        self.assertFalse(second.inherited)

    def test_bad_ranges_and_unmatched_markdown_preserved(self):
        for n in (-2, 0, 10**12, True):
            self.first.data.table_cells[0].end_col_offset_idx = n
            self.assertEqual(dt.export_markdown(document(self.first, markdown=START)), START)
        self.first.data.table_cells[0].end_col_offset_idx = 1
        for raw in ("원문", END, START + "\n" + END, START.replace("001", "002")):
            self.assertEqual(dt.export_markdown(document(self.first, markdown=raw)), raw)
        with patch.object(dt, "_LIMIT", len(START.encode())):
            self.assertEqual(dt.export_markdown(document(self.first, markdown=START)), START)
        self.first.data.table_cells[1].start_col_offset_idx = 0
        self.assertEqual(dt.export_markdown(document(self.first, markdown=START)), START)

    def test_caption_refs_and_markup_escaping(self):
        del self.first.caption_text
        self.first.captions = [Obj(resolve=lambda doc: Obj(text="결산\n[참조](file:///test) <tag>"))]
        output = dt.export_markdown(document(self.first, markdown=START))
        self.assertIn(r"결산 \[참조\](file:///test) &lt;tag&gt;", output)
        self.assertTrue(output.endswith(START))

    def test_broken_middle_table_is_not_skipped_when_aligning(self):
        broken = table(3, "표 3 결산 (계속)", [HEAD, BODY], 1)
        broken.prov.clear()
        last = table(4, "표 3 결산 (계속)", [("002", "-3.10"), ("003", "(200)")])
        raw = START + "\n" + START + "\n" + END
        result = dt.export_markdown(document(self.first, broken, last, markdown=raw))
        self.assertEqual(result.count("단위 천원"), 1)
        self.assertIn("4쪽 · 표 #3", result)
        self.assertTrue(result.endswith(END))
        self.assertNotIn("쪽에서 계속", result)
        changed = START.replace("001", "XXX") + "\n" + END
        self.assertEqual(dt.export_markdown(document(self.first, self.following, markdown=changed)), changed)

    def test_text_markdown_with_newlines_and_pipes(self):
        source = table(1, "보고", [HEAD, ("A|B", "한 줄\n두 줄")], 1)
        raw = "| 번호 | 금액 |\n|---|---|\n| A\\|B | 한 줄<br>두 줄 |"
        result = dt.export_markdown(document(source, markdown=raw))
        self.assertIn("1쪽 · 표 #1 · 보고", result)
        self.assertTrue(result.endswith(raw))

    def test_no_tables_in_pdf(self):
        converter = Mock()
        converter.return_value.convert.return_value = Obj(document=document(markdown="  일반 문서\n"))
        with patch.dict(sys.modules, {"docling.document_converter": Obj(DocumentConverter=converter)}):
            self.assertEqual(local_worker.document("일반 문서.pdf"), "  일반 문서\n")

    def test_worker_preserves_limits_and_other_documents(self):
        for ext in (".PDF", ".docx", ".xlsx", ".txt"):
            converter = Mock()
            converter.return_value.convert.return_value = Obj(document=document(self.first, markdown=START))
            path = Path("한글 문서" + ext)
            with patch.dict(sys.modules, {"docling.document_converter": Obj(DocumentConverter=converter)}):
                out = local_worker.document(path)
            converter.return_value.convert.assert_called_once_with(
                path, max_num_pages=250, max_file_size=100 * 1024**2)
            if ext == ".PDF":
                self.assertIn("단위 천원", out)
            else:
                self.assertEqual(out, START)

    def test_isolated_worker_from_unrelated_directory(self):
        source = r"""
import json, runpy, sys
from types import SimpleNamespace as Obj
path, out = sys.argv[1:]
cell = Obj(start_row_offset_idx=0, start_col_offset_idx=0, end_row_offset_idx=1,
           end_col_offset_idx=1, text="이름", column_header=True)
data = Obj(num_rows=1, num_cols=1, table_cells=[cell])
item = Obj(prov=[Obj(page_no=7)], data=data)
doc = Obj(tables=[item], export_to_markdown=lambda: "| 이름 |\n|---|\n")
converter = Obj(convert=lambda *args, **kw: Obj(document=doc))
sys.modules["docling.document_converter"] = Obj(DocumentConverter=lambda: converter)
sys.argv = [path, out]
runpy.run_path(path, run_name="__main__")
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "document_tables.py").write_text("raise AssertionError()", encoding="utf-8")
            output = root / "결과"
            subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", source,
                            str(Path(local_worker.__file__).resolve()), str(output)], cwd=root,
                           input='{"action":"docling","path":"한글.pdf"}', encoding="utf-8",
                           check=True, timeout=15)
            self.assertIn("7쪽", output.read_text("utf-8"))
            self.assertFalse(output.with_suffix(".partial").exists())
