"""2.4 검토 02. 임시 폴더의 모의 판정만으로 추천의 재현성을 확인한다."""
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import assessment
import review_run


class RoutingRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.desk = SimpleNamespace(
            cfg={'max_tokens': 512}, cancel=threading.Event(), update_job=Mock(), generate=Mock())
        self.cases = [dict(qa_id=i, question=f'코드 문제 {i}', context='모의 본문', answer='정답')
                      for i in range(8)]

    def save(self, root, model, cases, hits, **opts):
        self.desk.db = SimpleNamespace(path=root/'unused.db')
        self.desk.generate.side_effect = [({'text': '정답' if hit else '오답'}, 0.01) for hit in hits]
        req = dict(cases=cases, model=model, effort='high', resume=True, **opts)
        result = assessment.run(self.desk, req, '')
        return root/'evaluations'/(result['checkpoint'] + '.json')

    def route(self, root):
        return review_run.recommend('코드', records=assessment.routing_records(root, self.desk.cfg))

    def test_grouping_time_and_order_do_not_change_winner(self):
        grouped, split = self.root/'묶음', self.root/'분할'
        wins = {'qwen': [], 'mistral': [0, 1, 2, 3], 'glimmer': [4, 5, 6]}
        for name in review_run.NAMES:
            self.save(grouped, name, self.cases, [i in wins[name] for i in range(8)])
        files = [self.save(split, name, [case], [i in wins[name]])
                 for i, case in enumerate(self.cases) for name in review_run.NAMES]
        expected = self.route(grouped)
        self.assertEqual((expected['paired_count'], expected['model']), (8, 'mistral'))
        self.assertEqual(expected['scores'], dict(qwen=0, mistral=4/8, glimmer=3/8))
        for order in (files, files[::-1]):
            for i, path in enumerate(order):
                stamp = 1700000000 + i
                os.utime(path, (stamp, stamp))
            with self.subTest(first=order[0].stem):
                self.assertEqual(self.route(split), expected)
                raw = assessment.records(split)
                self.assertEqual(review_run.recommend('코드', records=raw[::-1]), expected)

    def test_conflicting_retry_under_another_id_disqualifies_the_input(self):
        for name in review_run.NAMES:
            self.save(self.root, name, self.cases[:5], [name == 'glimmer'] * 5)
        retry = [dict(self.cases[0], qa_id='새 ID')]
        self.save(self.root, 'glimmer', retry, [False])
        for rows in (assessment.routing_records(self.root, self.desk.cfg), assessment.records(self.root)):
            with self.subTest(projected=bool(rows and 'question' not in rows[0])):
                result = review_run.recommend('코드', records=rows)
                self.assertEqual(result['paired_count'], 4)
                self.assertTrue(result['hold_reason'])
                self.assertEqual(result['model'], 'qwen')

    def test_other_targets_profiles_and_incomplete_questions_do_not_consume_slots(self):
        for name in review_run.NAMES:
            self.save(self.root, name, self.cases[:5], [name == 'glimmer'] * 5)
        before = self.route(self.root)
        self.assertEqual(before['paired_count'], 5)
        for i in range(21):
            self.save(self.root, 'glimmer', [dict(self.cases[0], qa_id=i+20)], [False],
                      qwen_profile={'budget': 1200})
        self.save(self.root, 'glimmer', [dict(self.cases[1], answer='새 정답')], [False])
        self.save(self.root, 'glimmer', [dict(self.cases[2], answer='')], [False])
        self.save(self.root, 'qwen', self.cases[5:], [True] * 3)
        (self.root/'evaluations'/'손상.json').write_text('{', encoding='utf-8')
        self.assertEqual(self.route(self.root), before)
        self.assertEqual(review_run.recommend('코드', records=assessment.records(self.root)), before)

    def test_cap_is_applied_to_unique_valid_pairs_after_all_retries(self):
        for name in review_run.NAMES:
            self.save(self.root, name, self.cases, [name == 'mistral'] * 8)
            self.save(self.root, name, [dict(c, qa_id=f"복제 {c['qa_id']}") for c in self.cases],
                      [name == 'mistral'] * 8)
        self.assertEqual(self.route(self.root)['paired_count'], 8)
        raw = assessment.records(self.root)
        inputs = sorted({row['input_hash'] for row in raw})
        first = next(row for row in raw if row['input_hash'] == inputs[0] and type(row['qa_id']) is int)
        retry = dict(self.cases[first['qa_id']], qa_id='다시', answer=[' 정답 ', '정답'])
        self.save(self.root, 'mistral', [retry], [False])
        with patch.object(review_run, 'MAX_PAIRS', 5):
            rows = assessment.routing_records(self.root, self.desk.cfg)
            self.assertEqual(len(rows), 15)
            self.assertEqual(sorted({row['input_hash'] for row in rows}), inputs[1:6])
            self.assertNotIn('정답', str(rows))
            result = self.route(self.root)
            self.assertEqual((result['paired_count'], result['model']), (5, 'mistral'))
            self.assertEqual(result, review_run.recommend('코드', records=assessment.records(self.root)[::-1]))

    def test_missing_model_cannot_be_filled_by_a_different_id(self):
        for name in review_run.NAMES:
            self.save(self.root, name, self.cases[:5], [True] * 5)
        for name in review_run.NAMES:
            self.save(self.root, name, [dict(self.cases[5], qa_id=name)], [True])
        self.assertEqual(self.route(self.root)['paired_count'], 5)
