"""실제 모델·사용자 자료 없이 로컬 문항 대조와 추천 보류 조건을 검증한다."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import assessment
from review_run import NAMES, recommend


class PairedRoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.desk = SimpleNamespace(
            db=SimpleNamespace(path=self.root/'unused.db'), cfg={'max_tokens': 700},
            cancel=threading.Event(), update_job=Mock(), generate=Mock())
        self.cases = [dict(qa_id=i, question=f'코드 비공개문항 {i}', context='비공개자료',
                           answer='비공개정답') for i in range(5)]

    def evaluate(self, model, cases=None, hit=None, shared='', **kwargs):
        hit = model == 'glimmer' if hit is None else hit
        self.desk.generate.return_value = ({'text': '비공개정답' if hit else '비공개오답'}, 0.01)
        req = dict(model=model, cases=self.cases if cases is None else cases, resume=kwargs.pop('resume', True),
                   effort=kwargs.pop('effort', 'high'), **kwargs)
        return assessment.run(self.desk, req, shared)

    def route(self, **rules):
        records = assessment.routing_records(self.root, self.desk.cfg)
        return recommend('코드', rules, records)

    def assert_held(self, count=0):
        for records in (assessment.records(self.root), assessment.routing_records(self.root, self.desk.cfg)):
            route = recommend('코드', records=records)
            self.assertEqual(route['paired_count'], count)
            self.assertEqual(route['model'], 'qwen')
            self.assertTrue(route['hold_reason'])
            self.assertEqual(route['basis'], '작업 유형 기본값')

    def test_same_inputs_different_batches_and_order_are_comparable(self):
        self.evaluate('qwen', list(reversed(self.cases)))
        self.evaluate('mistral', self.cases[:3])
        self.evaluate('mistral', self.cases[3:])
        self.evaluate('glimmer')
        result = self.route()
        self.assertEqual(result, recommend('코드', records=assessment.records(self.root)))
        self.assertEqual(result['paired_count'], 5)
        self.assertEqual(result['scores'], dict(qwen=0.0, mistral=0.0, glimmer=1.0))
        self.assertEqual(result['model'], 'glimmer')
        self.assertIsNone(result['hold_reason'])
        self.assertEqual(self.route(code='mistral')['model'], 'mistral')
        projected = assessment.routing_records(self.root, self.desk.cfg)
        self.assertNotIn('비공개', str(projected) + str(result))
        for row in projected:
            for key in ('case_hash', 'input_hash', 'settings_hash'):
                self.assertNotIn(row[key], str(result))
        self.assertNotIn('비공개정답', str(self.desk.generate.call_args_list))
        self.desk.cfg['max_tokens'] += 1
        self.assertEqual(self.route()['paired_count'], 0)

    def test_unmatched_easy_questions_cannot_flip_winner(self):
        for model in NAMES:
            self.evaluate(model, hit=model == 'mistral')
        for model in NAMES:
            other = [dict(c, question=f"코드 {model} {c['qa_id']}") for c in self.cases*3]
            self.evaluate(model, other, hit=model != 'mistral')
        result = self.route()
        self.assertEqual(result['paired_count'], 5)
        self.assertEqual(result['model'], 'mistral')
        self.assertEqual(result['scores']['mistral'], 1.0)

    def test_missing_model_and_mismatched_configuration_do_not_complete_sample(self):
        self.evaluate('qwen')
        self.evaluate('mistral')
        self.assert_held()
        self.evaluate('glimmer', effort='low')
        self.evaluate('glimmer', qwen_profile={'budget': 1200})
        self.desk.cfg['max_tokens'] += 1
        self.evaluate('glimmer')
        self.assert_held()

    def test_context_question_case_id_and_grading_are_checked(self):
        self.evaluate('qwen')
        self.evaluate('mistral')
        self.evaluate('glimmer', shared='다른 공통 근거')
        for changes in (dict(question='코드 바뀐 문항'), dict(answer='다른 정답'),
                        dict(qa_id=500), dict(context='다른 문서')):
            self.evaluate('glimmer', [dict(c, **changes) for c in self.cases])
            self.assert_held()
        self.evaluate('glimmer', self.cases[:4])
        self.assert_held(4)

    def test_duplicate_questions_and_conflicting_retries_are_excluded(self):
        for model in NAMES:
            self.evaluate(model, [dict(self.cases[0], qa_id=i) for i in range(5)])
        self.assert_held(1)
        for model in NAMES:
            self.evaluate(model)
        self.evaluate('mistral', self.cases[:1], hit=True)
        self.assert_held(4)

    def test_tied_leaders_do_not_choose_by_model_order(self):
        for model in NAMES:
            self.evaluate(model, hit=model != 'qwen')
        self.assert_held(5)
        self.assertIn('동점', self.route()['hold_reason'])

    def test_multiple_settings_require_an_explicit_current_profile(self):
        for model in NAMES:
            self.evaluate(model)
        self.desk.cfg['max_tokens'] += 1
        for model in NAMES:
            self.evaluate(model, hit=model == 'mistral')
        result = recommend('코드', records=assessment.records(self.root))
        self.assertIn('여러 설정', result['hold_reason'])
        self.assertEqual(result['model'], 'qwen')
        self.assertEqual(self.route()['model'], 'mistral')

    def test_ungraded_wrong_path_and_invalid_fingerprints_are_not_samples(self):
        for model in NAMES:
            self.evaluate(model)
        rows = assessment.routing_records(self.root, self.desk.cfg)
        for invalid in (dict(match=None), dict(match=1), dict(pathway='docs'), dict(pathway='agent'),
                        dict(settings_hash=[]), dict(case_hash=''), dict(input_hash='x'*64)):
            with self.subTest(invalid=invalid):
                result = recommend('코드', records=[dict(rows[0], **invalid), *rows[1:]])
                self.assertEqual(result['paired_count'], 4)
                self.assertTrue(result['hold_reason'])
        with self.assertRaises(ValueError):
            recommend('코드', [], rows)

    def test_recomputed_checksum_cannot_rebind_input_or_settings(self):
        result = self.evaluate('qwen')
        path = self.root/'evaluations'/(result['checkpoint'] + '.json')
        saved = path.read_text('utf-8')
        for key in ('input_hash', 'case_hash', 'settings_hash'):
            item = json.loads(saved)
            item.pop('checksum')
            item['rows'][0][key] = '0'*64
            assessment._save(path, item)
            self.assertEqual(assessment.records(self.root), [])
            with self.assertRaises(ValueError):
                self.evaluate('qwen')

    def test_v2_resumes_unchanged_and_is_not_used_as_paired_evidence(self):
        for model in NAMES:
            rows = json.loads(self.evaluate(model, resume=False)['text'])
            scope = assessment._digest(['', self.cases, self.desk.cfg, None])
            key = assessment._key(scope, (model, 'high', 'model'), self.cases,
                                  [case['answer'] for case in self.cases])
            path = self.root/'evaluations'/(key + '.json')
            assessment._save(path, dict(key=key, scope=scope, rows=rows, status='완료', next=5, total=5))
            saved = path.read_bytes()
            self.desk.generate.reset_mock()
            self.assertEqual(self.evaluate(model)['checkpoint'], key)
            self.desk.generate.assert_not_called()
            self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(len(assessment.records(self.root)), 15)
        self.assert_held()


if __name__ == '__main__':
    unittest.main()
