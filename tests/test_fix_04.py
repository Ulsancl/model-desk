"""임시 체크포인트와 모의 응답으로 재개·추천·취소 경로를 확인한다."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import assessment
from review_run import recommend


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.desk = SimpleNamespace(
            db=SimpleNamespace(path=self.root / 'desk.db'), cfg={}, cancel=threading.Event(),
            tools=None, projects=None, update_job=Mock(), generate=Mock(return_value=({'text': '울산'}, 0.1)))
        self.req = dict(model='qwen', effort='high', resume=True,
                        cases=[dict(question=f'코드 {i}', qa_id=i, answer='비공개 정답') for i in range(5)])

    def evaluate(self):
        return json.loads(assessment.run(self.desk, self.req, '')['text'])

    def checkpoint(self):
        path, = (self.root / 'evaluations').glob('*.json')
        return path, json.loads(path.read_text('utf-8'))

    def test_tampered_score_does_not_skip_inference(self):
        self.evaluate()
        path, item = self.checkpoint()
        item['rows'][0]['match'] = True
        path.write_text(json.dumps(item), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.evaluate()
        self.assertEqual(item, self.checkpoint()[1])

    def test_tampered_score_excludes_whole_file_from_routing(self):
        self.evaluate()
        self.assertEqual(recommend('코드', records=assessment.records(self.root))['scores'], {'qwen': 0.0})
        path, item = self.checkpoint()
        item['rows'][0]['match'] = True
        path.write_text(json.dumps(item), encoding='utf-8')
        self.assertEqual(assessment.records(self.root), [])

    def test_recalculated_checksum_is_not_a_grade(self):
        self.evaluate()
        path, item = self.checkpoint()
        for change in [dict(match=True), dict(match=0), dict(kind='chat'),
                       dict(expected='울산', match=True), dict(answer='', match=False)]:
            with self.subTest(change=change):
                rows = [dict(item['rows'][0], **change), *item['rows'][1:]]
                altered = dict(item, rows=rows)
                del altered['checksum']
                assessment._save(path, altered)
                with self.assertRaises(ValueError):
                    self.evaluate()
                self.assertEqual(assessment.records(self.root), [])

    def test_changed_reply_or_partial_completion_is_not_reusable(self):
        self.evaluate()
        path, item = self.checkpoint()
        for altered in [dict(item, rows=[dict(item['rows'][0], answer='다른 오답'), *item['rows'][1:]]),
                        dict(item, rows=item['rows'][:-1], next=4), dict(item, next=True), dict(item, key='다른 키')]:
            with self.subTest(next=altered['next'], key=altered['key']):
                path.write_text(json.dumps(altered), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.evaluate()
                self.assertEqual(assessment.records(self.root), [])

    def test_list_gold_answer_and_ungraded_round_trip(self):
        self.req['cases'] = [dict(question='어디?', answer=['비공개 정답', ' 울산 ']),
                             dict(question='지역?', gold_answer='부산'), dict(question='자유 응답')]
        expected = self.evaluate()
        self.assertEqual([r['match'] for r in expected], [True, False, None])
        self.assertEqual(self.evaluate(), expected)
        self.assertEqual(assessment.records(self.root), expected)
        self.assertEqual(self.desk.generate.call_count, 3)
        self.assertNotIn('비공개 정답', str(self.desk.generate.call_args_list))

    def test_legacy_file_preserved_but_not_used(self):
        key = assessment._digest(['qwen', 'high', 'model', '', self.req['cases'], {}, None])
        path = self.root / 'evaluations' / (key + '.json')
        path.parent.mkdir()
        legacy = json.dumps(dict(key=key, status='완료', next=1, rows=[
            dict(model='qwen', kind='code', pathway='model', match=True)]))
        path.write_text(legacy, encoding='utf-8')
        self.assertEqual(assessment.records(self.root), [])
        rows = self.evaluate()
        self.assertEqual(rows, assessment.records(self.root))
        self.assertEqual(self.desk.generate.call_count, 5)
        self.assertEqual(path.read_text('utf-8'), legacy)

    def test_cancel_between_cases_resumes_at_unanswered_question(self):
        save = assessment._save

        def cancel_after_first(path, item):
            save(path, item)
            if item['status'] == '진행 중':
                self.desk.cancel.set()

        with patch.object(assessment, '_save', cancel_after_first), self.assertRaises(InterruptedError):
            self.evaluate()
        self.assert_stopped()
        self.desk.cancel.clear()
        self.assertEqual(len(self.evaluate()), 5)
        self.assertEqual(self.desk.generate.call_count, 5)

    def assert_stopped(self):
        _, item = self.checkpoint()
        self.assertEqual((item['status'], item['next'], len(item['rows'])), ('중단', 1, 1))
        self.assertEqual(assessment.records(self.root), [])

    def test_cancel_inside_tool(self):
        self.req['pathway'] = 'docs'
        with patch.object(assessment.AutoTools, 'run', side_effect=[
                dict(references=[], context='근거'), InterruptedError('중단')]), self.assertRaises(InterruptedError):
            self.evaluate()
        self.assert_stopped()
        self.assertEqual(self.desk.generate.call_count, 1)

    def test_tool_returns_after_cancellation_without_raising(self):
        self.req['pathway'] = 'agent'

        def cancel(*args, **kwargs):
            self.desk.cancel.set()
            return dict(references=[], context='근거')

        with patch.object(assessment.AutoTools, 'run', cancel), self.assertRaises(InterruptedError):
            self.evaluate()
        self.desk.generate.assert_not_called()
        _, item = self.checkpoint()
        self.assertEqual((item['status'], item['next']), ('중단', 0))

    def test_tool_failure_stores_retry_position(self):
        self.req['pathway'] = 'agent'
        with patch.object(assessment.AutoTools, 'run', side_effect=RuntimeError('도구 오류')), \
                self.assertRaises(RuntimeError):
            self.evaluate()
        _, item = self.checkpoint()
        self.assertEqual((item['status'], item['next'], item['rows']), ('실패', 0, []))
        self.desk.generate.assert_not_called()
