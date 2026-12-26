"""원문 경계와 한국어 동의어 검색 회귀 검사. 모델과 사용자 DB를 쓰지 않는다."""
import sqlite3
import unittest
from unittest.mock import patch

import bge_search as bge
import search_index as index


class PassageTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE materials(id INTEGER PRIMARY KEY, title TEXT, body TEXT)')
        self.db.execute("INSERT INTO materials VALUES(1, '목록', '')")
        index.initialize(self.db)
        self.db.commit()

    def replace_body(self, body):
        with self.db:
            self.db.execute('UPDATE materials SET body=? WHERE id=1', (body,))

    def hits(self, query):
        with self.db:
            return index.retrieve(self.db, query, [1], 5)

    def test_no_truncated_code_in_either_backend(self):
        for other in ('3', 'X', '-3', '_a', '.7', '－３'):
            # 480자 끝과 400자 시작에서 각각 잘리는 경우
            for start, code in ((475, 'AB-12' + other), (400 - len(other), other[::-1] + 'AB-12')):
                with self.subTest(start=start, code=code):
                    body = ' ' * start + code + '의 가격 ' + ' ' * 100
                    self.replace_body(body)
                    self.assertFalse(self.hits('AB-12 가격'))
                    hit, = self.hits(code)
                    self.assertTrue(index.verify_quote(self.db, hit, code))
                    with patch.object(bge, '_run', side_effect=AssertionError) as rank:
                        result = bge.search('AB-12 가격', [dict(title='목록', body=body)])
                        self.assertIn('식별자', result)
                        rank.assert_not_called()

    def test_separator_inside_window_and_genuine_second_occurrence(self):
        body = 'AB-12의 가격'.ljust(474) + 'AB-12-3'
        self.assertEqual(bge.features(bge.passage_text(body, 0))['ab-12'], 1)
        self.replace_body(body)
        hit, = self.hits('AB-12')
        self.assertEqual(hit['quote'], body[:480])
        self.assertTrue(index.verify_quote(self.db, hit, 'AB-12의 가격'))
        with patch.object(bge, '_run', return_value=[0]) as rank:
            self.assertIn('1~480번째', bge.search('AB-12', [dict(title='목록', body=body)]))
            self.assertEqual(len(rank.call_args.args[1]), 1)

    def test_identical_windows_with_different_neighbors(self):
        piece = ' ' * 475 + 'AB-12'
        body = piece + '3' + ' ' * 319 + piece + '. '
        self.replace_body(body)
        self.assertEqual([h['start'] for h in self.hits('AB-12')], [800, 1200])
        self.assertEqual(bge._offsets(body, 'AB-12', 1), [800])

    def test_external_change_updates_digest_and_invalidates_quote(self):
        piece = ' ' * 475 + 'AB-12'
        self.replace_body(piece + '- ')
        old = self.hits('AB-12')[0]
        self.assertEqual(old['start'], 0)
        self.replace_body(piece + '-3')
        self.assertFalse(self.hits('AB-12'))
        self.assertFalse(index.verify_quote(self.db, old, 'AB-12'))
        self.assertEqual(self.hits('AB-12-3')[0]['start'], 400)
        self.replace_body(piece + '의')
        self.assertIn(0, [h['start'] for h in self.hits('AB-12')])

    def test_revision_one_is_rebuilt_once(self):
        self.replace_body('판매가 200원')
        self.hits('가격')
        with self.db:
            self.db.execute('UPDATE rag_sources SET revision=1')
            self.db.execute("UPDATE rag_passages SET terms=x'00'")
        with patch.object(index, 'update', wraps=index.update) as update:
            self.assertTrue(self.hits('가격'))
            self.assertTrue(self.hits('판매가는'))
            update.assert_called_once()

    def test_price_synonyms_and_particles(self):
        for word in ('판매가', '판매가는', '판매가가', '판매가의', '금액이', '가격은'):
            with self.subTest(word=word):
                self.assertEqual(bge.features(word), bge.features('가격'))
                self.replace_body(word + ' 300원')
                self.assertTrue(self.hits('가격'))
                self.assertFalse(self.hits('판매'))


if __name__ == '__main__':
    unittest.main()
