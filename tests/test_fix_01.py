"""코드 발췌 예산과 공유 자료 ID 회귀 검사."""
import unittest
from unittest.mock import Mock, patch

import source_context
import test_desk
import workflows


class ExcerptTests(unittest.TestCase):
    def test_long_neighbors_do_not_displace_core_lines(self):
        lines = ['# 시작\r\n'] + ['#' + '긴' * 6000 + '\r\n'] * 45 + ['# 마지막']
        lines[7] = 'raise LookupError()\r\n'
        lines[34] = 'def boundary():\r\n'
        body = ''.join(lines)
        for budget in (32000, 8000, 512):
            with self.subTest(budget=budget):
                result = source_context.excerpt(body, 'main.py:8 boundary', budget)
                self.assertLessEqual(len(result), budget)
                for i in (0, 7, 34, -1):
                    self.assertEqual(result.count(lines[i]), 1)
                self.assertIn(' … ', result)
                self.assertTrue(result.endswith('# 마지막'))

    def test_multiple_oversize_targets_and_overlapping_ranges(self):
        lines = [f'L{i:02} ' + 'x' * 7000 + f' END{i:02}\n' for i in range(1, 25)]
        lines[17] = 'async def boundary():' + lines[17]
        body = ''.join(lines)
        question = '3행, line 5, x.py:6, 8줄, 11행, 13행, 13행, 18행'
        result = source_context.excerpt(body, question, 4000, terms=['boundary'])
        self.assertLessEqual(len(result), 4000)
        for i in (1, 3, 5, 6, 8, 11, 13, 18, 24):
            self.assertEqual(result.count(f'L{i:02} '), 1)
            self.assertEqual(result.count(f' END{i:02}\n'), 1)
        self.assertIn('async def boundary():', result)
        self.assertIn('[발췌 · 5행부터]', result)
        self.assertNotIn('[발췌 · 6행부터]', result)

    def test_project_snapshot_stays_complete_and_small_input_is_verbatim(self):
        body = '# 파일\n' + ('#' + 'x' * 6400 + '\n') * 22 + 'def boundary():\n    pass\n'
        project = Mock()
        project.tree.return_value = 'main.py'
        project.search.return_value = ''
        project.read.return_value = body
        evidence, originals = workflows.project_context(
            project, '코드', 'main.py:9 boundary', 'code', [], None, Mock(), None,
            selected=['main.py'])
        self.assertEqual(originals, {'main.py': body})
        excerpt = evidence.split('[프로젝트 원문 · main.py · 일부]\n')[1]
        self.assertLessEqual(len(excerpt), 32000)
        self.assertIn('def boundary():\n    pass\n', excerpt)
        self.assertEqual(source_context.excerpt('가\r\n나', '질문', 4), '가\r\n나')
        for budget in (0, 1, 20, 79, 160):
            self.assertLessEqual(len(source_context.excerpt(body, '9행 boundary', budget)), budget)


class AttachmentTests(unittest.TestCase):
    def test_reselect_one_material_and_restore_its_history(self):
        self.enterContext(patch('center.external_glimmer', return_value=False))
        fixture = test_desk.DeskTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.owned.add('qwen')
        desk = fixture.desk
        desk.db.save('미선택', '보내지 않음')
        a = desk.db.save('노트', '첫 번째 원문')['id']
        b = desk.db.save('노트', '두 번째 원문')['id']
        req = dict(model='qwen', question='두 자료', ids=[b, a])
        thread = desk.execute('chat', req)['thread']
        first = fixture.calls[-1][1][-1]['content']
        self.assertIn(f'[자료 {b} · 노트]\n두 번째 원문', first)
        self.assertIn(f'[자료 {a} · 노트]\n첫 번째 원문', first)
        desk.execute('chat', dict(req, thread=thread, ids=[a], question='다시'))
        followup = fixture.calls[-1][1][-1]['content']
        self.assertIn(f'[앞에서 제공한 자료 재사용] {a} · 노트', followup)
        self.assertNotIn(f'{b} · 노트', followup)
        self.assertNotIn('첫 번째 원문', followup)
        self.assertEqual(desk.db.history(thread)[-1]['details']['reused'], [a])
        desk.execute('chat', dict(req, thread=thread, ids=[], question='다음'))
        messages = fixture.calls[-1][1]
        self.assertEqual(messages[1]['content'], first)
        self.assertEqual(messages[3]['content'], followup)
        self.assertEqual(str(messages).count('첫 번째 원문'), 1)
        self.assertNotIn('보내지 않음', str(messages))
        desk.db.delete('materials', a)
        restored = workflows.history_messages(desk.db.history(thread), [], desk.db)
        self.assertNotIn('첫 번째 원문', str(restored))
        self.assertNotIn(f'{a} · 노트', str(restored))

    def test_summary_restarts_first_placement_and_evaluation_has_no_vault_id(self):
        source = dict(id=42, title='첨부', body='원본')
        vault = Mock()
        vault.material.return_value = source
        turn = dict(question='질문', sources=[source], answer='답변')
        history = [turn, dict(turn, details=dict(summary='요약')), turn]
        restored = workflows.history_messages(history, [], vault)
        self.assertIn('[자료 42 · 첨부]\n원본', restored[2]['content'])
        self.assertIn('[앞에서 제공한 자료 재사용] 42 · 첨부', restored[4]['content'])
        self.assertEqual(str(restored).count('원본'), 1)
        vault.material.assert_called_once_with(42)
        temporary = workflows.user_text('질문', [dict(title='평가 자료', body='임시')])
        self.assertIn('[자료 1 · 평가 자료]\n임시', temporary)
