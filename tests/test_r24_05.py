"""FTS5와 전체 검색의 한글 원형·부분 일치 회귀. 메모리 SQLite만 사용한다."""
import sqlite3
import unittest
from unittest.mock import patch
import zlib

import bge_search as bge
import search_index as index


class KoreanSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE materials(id INTEGER PRIMARY KEY, title TEXT, body TEXT)')
        index.initialize(self.db)
        self.db.commit()

    def add(self, body, title=''):
        with self.db:
            return self.db.execute('INSERT INTO materials(title,body) VALUES (?,?)',
                                   (title, body)).lastrowid

    def hits(self, query, ids, limit=5):
        with self.db:
            hits = index.retrieve(self.db, query, ids, limit)
        if index._accelerated(self.db):
            with self.db, patch.object(index, '_accelerated', return_value=False):
                self.assertEqual(hits, index.retrieve(self.db, query, ids, limit))
        return hits

    def test_original_before_single_letter(self):
        noise = [self.add(word) for word in ('가격', '가족', '가방', '가구', '가전')]
        target = self.add('이번 가을 단풍 소식')
        hit, = self.hits('가을', noise + [target])
        self.assertEqual(hit['material_id'], target)
        self.assertIn('가을', hit['matched'])
        self.assertTrue(index.verify_quote(self.db, hit, '가을'))
        body = ('가격 가족 가방 가구 가전 ' * 24).ljust(600) + '늦가을'
        self.assertEqual(bge._offsets(body, '가을', 1), [400])

    def test_particle_fallback_keeps_identifier_and_multiword_scope(self):
        pk = self.add('측정값을 기록')
        self.assertEqual(self.hits('값을', [pk])[0]['material_id'], pk)
        self.assertTrue(self.hits('값을', [self.add('본문', title='측정값')]))
        self.assertEqual(self.hits('차는', [self.add('자동차')])[0]['quote'], '자동차')
        self.assertFalse(self.hits('값을 A-07', [pk]))
        self.assertFalse(self.hits('값을 비교', [pk]))
        self.assertFalse(self.hits('원가', [self.add('원')]))

    def test_fts_avoids_expanding_when_original_exists(self):
        if not index._accelerated(self.db):
            self.skipTest('FTS5 trigram과 contentless_delete가 필요합니다.')
        pk = self.add('가격 가족 가방 가구 가전 ' * 1200 + '가을')
        with self.db, patch.object(zlib, 'decompress', wraps=zlib.decompress) as decompress:
            hits = index.retrieve(self.db, '가을', [pk], 5)
            self.assertIn('가을', hits[0]['quote'])
            self.assertLessEqual(decompress.call_count, 2)

    def test_character_keys_use_source_and_whole_word_synonyms_still_match(self):
        for source, aliases in [('금액', '가격'), ('판매가는', '가격'), ('운임', '배송비')]:
            with self.subTest(source=source):
                pk = self.add(source)
                self.assertTrue(self.hits(aliases, [pk]))
                for letter in set(source):
                    self.assertEqual(self.hits(letter, [pk])[0]['quote'], source)
                for letter in set(aliases) - set(source):
                    self.assertFalse(self.hits(letter, [pk]))
        titled = self.add('본문', title='금액')
        self.assertTrue(self.hits('금', [titled]))
        self.assertFalse(self.hits('격', [titled]))

    def test_revision_three_rebuilt_once_for_selected_material_only(self):
        selected, other = self.add('금액'), self.add('금액')
        with self.db, patch.object(index, '_REVISION', 3), patch.object(
                index, 'passage_features', return_value=bge.passage_features('가격')):
            for pk in (selected, other):
                index.update(self.db, pk, '금액')
        with patch.object(index, 'update', wraps=index.update) as update:
            self.assertTrue(self.hits('금', [selected]))
            self.assertFalse(self.hits('격', [selected]))
            update.assert_called_once_with(self.db, selected, '금액')
        revisions = dict(self.db.execute('SELECT material,revision FROM rag_sources'))
        self.assertEqual(revisions, {selected: index._REVISION, other: 3})


if __name__ == '__main__':
    unittest.main()
