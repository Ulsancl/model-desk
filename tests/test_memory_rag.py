"""Offline regressions for shared memories and full-document retrieval."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import bge_search
import conversation
import search_index
from vault import Vault


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='자료 검색 ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.v = Vault(self.home)

    def save(self, body, title='시험 자료'):
        return self.v.save(title, body)['id']

    def test_migrate_lazy_and_preserve_history(self):
        path = self.home / '이전'
        path.mkdir()
        conn = sqlite3.connect(path / 'desk.sqlite3')
        conn.executescript("""
          CREATE TABLE memories(id INTEGER PRIMARY KEY,text TEXT UNIQUE,updated INTEGER);
          INSERT INTO memories VALUES (3,'단위는 원',1);
          CREATE TABLE materials(id INTEGER PRIMARY KEY,title TEXT,kind TEXT,body TEXT,created INTEGER);
          INSERT INTO materials VALUES (4,'옛 자료','file','배송비 500원',1);
          CREATE TABLE threads(id INTEGER PRIMARY KEY,title TEXT,updated INTEGER);
          INSERT INTO threads VALUES (1,'기록',1);
          CREATE TABLE turns(id INTEGER PRIMARY KEY, thread INTEGER, model TEXT,
            question TEXT, sources TEXT, answer TEXT, seconds REAL, prompt INTEGER,
            completion INTEGER, created INTEGER);
          INSERT INTO turns VALUES(5,1,'qwen','질문','[]','옛 답변',2,1,2,1);
        """)
        conn.close()
        old = Vault(path)
        self.assertEqual(old.history(1)[0]['answer'], '옛 답변')
        self.assertEqual(old.memories(True), [dict(id=3, text='단위는 원', pinned=True, importance=0)])
        self.assertEqual(old.retrieve('운송료', [4])[0]['quote'], '배송비 500원')
        with patch.object(search_index, 'update', side_effect=AssertionError('re-index')):
            self.assertTrue(Vault(path).retrieve('택배비', [4]))

    def test_zero_overlap_pinning_importance_and_mem0(self):
        notes = [dict(id=i, text=f'차트 색상은 파랑 {i}') for i in range(20)]
        self.assertEqual(conversation.rank('배송비 계산', notes, notes[:8]), [])
        pk = self.v.save_memory('단위는 원', pinned=True)['id']
        self.v.save_memory('배송비 = 500원', pinned=False, importance=4)
        self.v.save_memory('배송비 = 700원', pinned=False, importance=2)
        self.v.save_memory('단위는 천원', pk)
        records = Vault(self.home).memories(True)
        selected = conversation.rank('오늘 날씨', records)
        self.assertEqual([n['id'] for n in selected], [pk])
        active = conversation.rank('운송료는?', records)
        self.assertEqual([n['importance'] for n in active], [0, 4, 2])
        self.assertEqual(active[1]['conflicts'], [active[2]['id']])
        self.assertEqual(conversation.memory_prompt(active, pinned=True),
                         conversation.memory_prompt(selected, pinned=True))
        self.assertNotIn('단위는', conversation.memory_prompt(active, pinned=False))
        self.assertTrue(all('text' not in n for n in conversation.memory_trace(active)))
        self.assertEqual(conversation.memory_prompt([], pinned=True), '')
        self.v.forget(pk)
        self.assertEqual(conversation.rank('오늘 날씨', self.v.memories(True)), [])
        for args in [dict(pinned=1), dict(importance=True), dict(importance=8)]:
            with self.assertRaises(ValueError):
                self.v.save_memory('테스트', **args)

    def test_ko_identifiers_title_and_citation(self):
        p1 = self.save('# 규격\n울산 공장 너트는 A-07 제품이고 보증 기한은 36개월이다.')
        p2 = self.save('부산공장 너트는 A-7 이다.')
        p3 = self.save('산업용', '영남권 운송료')
        for query in ('울산공장', '너트를', '무상 수리 기간', '무상수리기간'):
            self.assertTrue(self.v.retrieve(query, [p1]), query)
        for query, expected in [('A-07의 너트', p1), ('A-7 제품', p2), ('배송비', p3)]:
            self.assertEqual([h['material_id'] for h in self.v.retrieve(query, [p1, p2, p3])], [expected])
        self.assertEqual(self.v.retrieve('A-07 너트', [p2]), [])
        self.assertEqual(self.v.retrieve('기상예보', [p1]), [])
        self.assertEqual(self.v.retrieve('너트', []), [])
        hit = self.v.retrieve('A-07', [p1])[0]
        self.assertEqual((hit['heading'], hit['line'], hit['end_line']), ('규격', 1, 2))
        self.assertTrue(self.v.verify_quote(hit, '36개월'))
        self.assertFalse(self.v.verify_quote(hit, '38개월'))
        self.assertFalse(self.v.verify_quote(dict(hit, start=1), '36개월'))
        self.v.delete('materials', p1)
        self.assertFalse(self.v.verify_quote(hit, '36개월'))
        with self.v.connection() as db:
            for table in ('rag_sources', 'rag_passages'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE material=?', (p1,)).fetchone()[0], 0)
        with self.assertRaises(ValueError):
            self.v.retrieve('A-07', [p1])

    def test_title_cannot_masquerade_as_a_matching_identifier(self):
        pk = self.save('LT-9048의 보증 기한은 72개월입니다.', 'LT-9047 자료')
        self.assertEqual(self.v.retrieve('LT-9047 보증 기한', [pk]), [])
        self.assertEqual(self.v.retrieve('LT-9048 보증 기한', [pk])[0]['material_id'], pk)
        with patch.object(bge_search, '_run') as rank:
            self.assertIn('식별자', bge_search.search('LT-9047 보증 기한', [self.v.material(pk)]))
            rank.assert_not_called()

    def test_change_only_one_window_and_invalidate_quote(self):
        body = ' ' * 1250 + 'LT-9047 ' + ' ' * 760
        pk = self.save(body)
        hit = self.v.retrieve('LT-9047', [pk])[0]
        updated = body.replace('9047', '9048')
        with self.v.connection() as db:
            db.execute('UPDATE materials SET body=? WHERE id=?', (updated, pk))
            self.assertEqual(search_index.update(db, pk, updated), 2)  # overlap near offset 1200
            self.assertEqual(search_index.update(db, pk, updated), 0)
        self.assertFalse(self.v.verify_quote(hit, 'LT-9047'))
        self.assertFalse(self.v.retrieve('LT-9047', [pk]))
        self.assertTrue(self.v.retrieve('LT-9048', [pk]))
        with self.v.connection() as db:
            db.execute('UPDATE materials SET body=? WHERE id=?', ('A-11', pk))
        self.assertFalse(self.v.retrieve('LT-9048', [pk]))
        self.assertTrue(self.v.retrieve('A-11', [pk]))

    def test_all_100_positions_and_first_five_lexical_hits(self):
        hint = '전용부품 LT-9047의 보증 기한은 36개월이다.'
        for start in range(1000, 200000, 2000):
            body = '가' * start + hint + '나' * (200000 - start - len(hint))
            pk = self.save(body, '규격')
            for q in ('LT-9047 보증 기한', '무상 수리 기간'):
                chunks, count = bge_search._prepare(q, [dict(title='규격', body=body)])
                self.assertEqual((count, len(chunks)), (500, 96))
                self.assertTrue(any(hint in c[2] for c in chunks), (q, start))
                hits = self.v.retrieve(q, [pk], limit=5)
                self.assertTrue(any(self.v.verify_quote(h, hint) for h in hits), (q, start))
            self.v.delete('materials', pk)

    def test_summary_carries_decisions_but_not_secret_or_attachment(self):
        history = [dict(role='user', content='예산 확정 120원\n예외 api_key=123456789012345678'),
                   dict(role='user', content='아래 내용은 참고할 데이터입니다.\n확정 900원\n[사용자 질문]\n정정 130원')]
        # 최초 입력과 첨부를 섞지 않는다. 두 번째 요약도 보관한 질문에서만 결정 문장을 복구한다.
        turns = [dict(question=history[0]['content']), dict(question='정정 130원')]
        def compact(h):
            records = conversation.user_decisions(turns)
            return conversation.compact(h, lambda msgs: '요약', lambda event: None, None, decisions=records)
        first = compact(history)
        turns.append(dict(question='예외 도서산간 10원 추가'))
        second = compact([dict(role='assistant', content='[이전 대화 요약]\n' + first + '\nAI 확정 999원'),
                          dict(role='user', content=turns[-1]['question'])])
        self.assertNotIn('999원', second)
        for part in ('120원', '130원', '도서산간'):
            self.assertIn(part, second)
        for part in ('900원', '123456789012'):
            self.assertNotIn(part, second)


if __name__ == '__main__':
    unittest.main()
