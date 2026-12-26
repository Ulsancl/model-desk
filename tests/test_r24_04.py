"""독립 단위 캡션이 있는 연속 표를 합성 Docling 문서로 검증한다."""
from types import SimpleNamespace as Obj
import unittest

import document_tables as dt
if __package__:
    from .test_next_04 import BODY, END, HEAD, START, document, paragraph, table
else:
    from test_next_04 import BODY, END, HEAD, START, document, paragraph, table


def caption(text, *pages, parent=None):
    return Obj(label="caption", text=text, prov=[Obj(page_no=p) for p in pages],
               parent=Obj(cref=parent))


class PageUnits(unittest.TestCase):
    def setUp(self):
        self.first = table(2, "표 3 결산 (단위: 천원)", [HEAD, BODY], 1)
        self.following = table(3, "표 3 결산 (계속)", [("002", "-3.10"), ("003", "(200)")])

    def test_conflicting_caption_keeps_local_unit_and_original_rows(self):
        raw = START + "\n(단위: 원)\n표 3 결산 (계속)\n\n" + END
        doc = document(self.first, caption("(단위: 원)", 3),
                       caption("표 3 결산 (계속)", 3), self.following, markdown=raw)
        current = dt.extract_tables(doc)[1]
        self.assertEqual((current.unit, current.source, current.headers), ("원", 3, ()))
        result = dt.export_markdown(doc)
        self.assertIn("3쪽 · 표 #2 · 표 3 결산 (계속) · 단위 원", result)
        self.assertNotIn("쪽에서 계속", result)
        self.assertEqual(result.count("단위 천원"), 1)
        self.assertIn(START, result)
        self.assertTrue(result.endswith(END))

    def test_matching_unit_and_decorative_items_allow_continuation(self):
        self.following.self_ref = "#/tables/1"
        for mark in ("（단위： 천원）", "[Units: 천원]", "unit: 천원"):
            with self.subTest(mark=mark):
                marker = caption(mark, 3, parent=self.following.self_ref)
                self.assertEqual(dt.extract_tables(document(marker, self.following))[0].unit, "천원")
                doc = document(self.first, marker, Obj(label="page_header"),
                               paragraph("단위: 천원", 3), self.following)
                current = dt.extract_tables(doc)[1]
                self.assertTrue(current.inherited)
                self.assertEqual((current.unit, current.source, current.headers), ("천원", 2, (HEAD,)))

    def test_uncertain_unit_blocks_inheritance(self):
        for markers in (
            [caption("(단위: 원)")],
            [caption("(단위: 원)", 2)],
            [caption("(단위: 원)", 3, 4)],
            [caption("(단위: 원)", 3, parent="#/tables/other")],
            [caption("(단위: 천원)", 3), caption("그림 1", 3)],
            [caption("(단위: 원)", 3), paragraph("단위: 천원", 3)],
            [paragraph("단위: 천원", 3), caption("(단위: 원)", 3)],
            [caption("(단위: 원) (단위: 천원)", 3)],
            [caption("(단위: )", 3)],
        ):
            with self.subTest(markers=markers):
                current = dt.extract_tables(document(self.first, *markers, self.following))[1]
                self.assertEqual((current.unit, current.source, current.headers), ("", 3, ()))
                self.assertFalse(current.inherited)

    def test_multi_page_table_cannot_take_unit_from_just_one_page(self):
        self.following.prov.append(Obj(page_no=4))
        doc = document(self.first, caption("(단위: 원)", 3), self.following)
        current = dt.extract_tables(doc)[1]
        self.assertEqual((current.pages, current.unit, current.source), ((3, 4), "", 3))

    def test_inline_units_must_not_contradict_each_other(self):
        self.following.caption_text = lambda doc: "표 3 결산 (계속) (단위: 천원) (단위: 원)"
        result = dt.export_markdown(document(self.first, self.following, markdown=START + "\n" + END))
        self.assertTrue(result.endswith(END))
        self.assertEqual(result.count("단위 천원"), 1)

    def test_unit_does_not_cross_a_section_or_leak_to_another_table(self):
        other = table(3, "표 4", [HEAD, BODY], 1)
        doc = document(self.first, caption("(단위: 원)", 3), paragraph("다음 절", 3),
                       self.following, caption("(단위: 개)", 3), other, table(3, "표 5", [BODY]))
        self.assertEqual([t.unit for t in dt.extract_tables(doc)], ["천원", "", "개", ""])

    def test_local_inline_conflict_preserves_raw_markdown(self):
        self.following.caption_text = lambda doc: "표 3 결산 (계속) (단위: 천원)"
        raw = START + "\n(단위: 원)\n\n" + END
        doc = document(self.first, caption("(단위: 원)", 3), self.following, markdown=raw)
        result = dt.export_markdown(doc)
        self.assertTrue(result.endswith("\n(단위: 원)\n\n" + END))
        self.assertEqual(result.count("단위 천원"), 1)
