"""한국어 어휘 검색과 선택 자료만 사용하는 FTS5 후보 검증. 외부 모델 불필요."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zlib

import bge_search as bge
import search_index as index
from vault import Vault


class KoreanRetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.vault = Vault(self.folder)

    def save(self, body, title='목록'):
        return self.vault.save(title, body)['id']

    def require_fts(self):
        with self.vault.connection() as db:
            if not index._accelerated(db):
                self.skipTest('SQLite FTS5 trigram과 contentless_delete가 필요합니다.')

    def test_short_words_particles_and_compounds(self):
        ids = [self.save('측정값을 기록'), self.save('고강도너트에서도 균열'), self.save('잡음')]
        for query, answer in [('값', ids[0]), ('값을', ids[0]), ('너트', ids[1]),
                              ('너트를', ids[1]), ('너트에서는', ids[1]), ('너 트', ids[1])]:
            with self.subTest(query=query):
                hit, = self.vault.retrieve(query, ids)
                self.assertEqual(hit['material_id'], answer)
        self.assertFalse(self.vault.retrieve('원가', [self.save('원')]))
        self.assertTrue(self.vault.retrieve('공장', [self.save('가'*200 + '울산공장' + '나'*200)]))

    def test_spacing_rank_in_both_directions(self):
        for query, answer in [('울산 공장', '울산공장'), ('울산공장', '울산 공장'),
                              ('울산공장', '울 산 공 장')]:
            ids = [self.save('부산 공장'), self.save('울산 창고'), self.save(answer)]
            self.assertEqual(self.vault.retrieve(query, ids, 1)[0]['material_id'], ids[2])
            body = '부산 공장'.ljust(600) + answer
            self.assertEqual(bge._offsets(body, query, 1), [400])

    def test_product_code_never_stemmed_or_matched_in_title(self):
        ids = [self.save(x + ' 너트') for x in ('A-7', 'A-07', 'A-070', 'X.A-07', 'A-07_9')]
        ids.append(self.save('너트', 'A-07'))
        for q, answer in [('A-7은', ids[0]), ('Ａ－０７의 너트를', ids[1]), ('a-07_9', ids[4])]:
            hit, = self.vault.retrieve(q, ids)
            self.assertEqual(hit['material_id'], answer)
        self.assertFalse(self.vault.retrieve('A-07 너트', ids[2:]))

    def test_same_as_full_scan_with_scope_titles_and_query_syntax(self):
        self.require_fts()
        self.save('울산공장 A-07 비공개')
        ids = [self.save('조립 너트 A-07 배송비 500원'), self.save('부산공장'),
               self.save('울산 공장 원가', '영남 지역'), self.save('울산공장 A-7')]
        ids.reverse()
        for query in ('영남', '울산공장', '운송료', '너트', '원', 'A-07',
                      '절대없음', '" OR * MATCH (너트) -NEAR', ' '.join(f'x{i}' for i in range(100))):
            with self.subTest(query=query):
                fast = self.vault.retrieve(query, ids)
                with patch.object(index, '_accelerated', return_value=False):
                    self.assertEqual(fast, self.vault.retrieve(query, ids))
                self.assertTrue(all(h['material_id'] in ids for h in fast))

    def test_fts_decompresses_only_candidates(self):
        self.require_fts()
        pk = self.save('관계 없는 기록 ' * 1200 + 'LT-0907의 고유값')
        for query in ('LT-0907', '고유값', '유값', '값'):
            with self.subTest(query=query), patch.object(zlib, 'decompress', wraps=zlib.decompress) as dec:
                self.assertTrue(self.vault.retrieve(query, [pk]))
                self.assertLessEqual(dec.call_count, 2)

    def test_change_shrink_delete_and_rollback(self):
        self.require_fts()
        body = ' ' * 1250 + 'A-07' + ' ' * 800
        pk = self.save(body)
        hit = self.vault.retrieve('A-07', [pk])[0]
        changed = body.replace('A-07', 'A-08')
        with self.vault.connection() as db:
            db.execute('UPDATE materials SET body=? WHERE id=?', (changed, pk))
            self.assertEqual(index.update(db, pk, changed), 2)
            self.assertEqual(index.update(db, pk, changed), 0)
            db.rollback()
        self.assertTrue(self.vault.verify_quote(hit, 'A-07'))
        self.assertFalse(self.vault.retrieve('A-08', [pk]))
        with self.vault.connection() as db:
            db.execute('UPDATE materials SET body=? WHERE id=?', ('A-09', pk))
        self.assertFalse(Vault(self.folder).retrieve('A-07', [pk]))
        self.assertTrue(self.vault.retrieve('A-09', [pk]))
        self.assertFalse(self.vault.verify_quote(hit, 'A-07'))
        self.vault.delete('materials', pk)
        with self.vault.connection() as db:
            for table in ('rag_trigrams', 'rag_lengths', 'rag_passages', 'rag_sources'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_no_fts_and_later_reopen_with_fts(self):
        pk = self.save('A-07 너트')
        with patch.object(index, '_ensure_trigrams', return_value=False):
            fallback = Vault(self.folder)
            with fallback.connection() as db:
                self.assertFalse(index._accelerated(db))
                db.execute("UPDATE materials SET body='A-08 너트' WHERE id=?", (pk,))
            self.assertFalse(fallback.retrieve('A-07', [pk]))
            self.assertTrue(fallback.retrieve('A-08', [pk]))
            fallback.delete('materials', fallback.save('다른 문서', 'A-09')['id'])
        restored = Vault(self.folder)
        self.assertTrue(restored.retrieve('A-08', [pk]))
        self.assertFalse(restored.retrieve('A-07', [pk]))

    def test_unsupported_modules_fall_back_but_failures_propagate(self):
        class Unsupported:
            def execute(self, sql):
                raise sqlite3.OperationalError(message)

        for message in ('no such module: fts5', 'no such tokenizer: trigram',
                        'unrecognized option: "contentless_delete"'):
            self.assertFalse(index._ensure_trigrams(Unsupported()))
        message = 'disk I/O error'
        with self.assertRaises(sqlite3.OperationalError):
            index._ensure_trigrams(Unsupported())


if __name__ == '__main__':
    unittest.main()
