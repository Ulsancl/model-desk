"""실제 엔진과 저장소 없이 비교 절차와 복원을 검증한다."""
import json
import threading
import unittest
from unittest.mock import Mock, patch

import center
import review_run


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        records = patch('assessment.records', return_value=[])
        records.start()
        self.addCleanup(records.stop)
        self.desk = Mock(cancel=threading.Event())
        self.active = 'qwen'
        self.loading = None
        self.external = None
        self.answers = {name: name+' 독립 답변' for name in review_run.NAMES}
        self.desk.status.side_effect = self.status
        self.desk.all_status.side_effect = lambda: {k:self.status(k) for k in review_run.NAMES}
        self.desk.start.side_effect = self.start
        self.desk.stop.side_effect = lambda name: setattr(self, 'active', None)
        self.desk.generate.side_effect = self.generate

    def status(self, name):
        return dict(installed=True, online=name in (self.active, self.external),
                    owned=name in (self.active, self.loading), loading=name == self.loading)

    def start(self, name, switch):
        self.assertTrue(switch)
        self.active = name
        self.loading = None

    def generate(self, name, messages, effort, **kwargs):
        self.assertEqual(self.active, name)
        if messages[0]['role'] == 'system':
            return {'text':'교차 검토 완료'}, 1
        if not self.answers[name]:
            raise RuntimeError('모의 생성 실패')
        return {'text':self.answers[name]}, 1

    def compare(self, **options):
        return review_run.run(self.desk, dict(question='코드 작성', approved=True, **options))

    def test_loading_blocks_before_switch(self):
        self.active = None
        self.desk.cfg = {'mistral':'mock'}
        self.desk.closing = False
        self.desk.hosts.start.side_effect = lambda name, path: setattr(self, 'loading', name)
        with patch.object(center, 'time') as timer:
            timer.monotonic.side_effect = [0, 601]
            with self.assertRaisesRegex(RuntimeError, '대기 시간'):
                center.Desk.start(self.desk, 'mistral', True)
        with self.assertRaisesRegex(ValueError, '불러오는 중'):
            self.compare()
        self.desk.start.assert_not_called()
        self.desk.stop.assert_not_called()
        self.desk.generate.assert_not_called()

    def test_switch_timeout_restores_prior_model(self):
        def timeout(name, switch):
            if name == 'mistral':
                self.active, self.loading = None, name
                raise RuntimeError('대기 시간 초과')
            self.start(name, switch)
        self.desk.start.side_effect = timeout
        result = self.compare(models=['qwen','mistral'], synthesize=True)
        self.assertIsNone(result['synthesis'])
        self.assertEqual(result['results'][-1]['error'], '대기 시간 초과')
        self.assertTrue(result['restored'])
        self.assertEqual((self.active, self.loading), ('qwen', None))

    def test_silent_restore_failure_or_external_replacement(self):
        def replace(name, switch):
            if name == 'qwen' and self.active != name:
                self.active, self.external = None, name
            else:
                self.start(name, switch)
        self.desk.start.side_effect = replace
        result = self.compare()
        self.assertIn('복원', ' '.join(result['warnings']))
        self.assertFalse(result['restored'])

    def test_idle_restore_checks_stop_effect(self):
        self.active = None
        self.desk.stop.side_effect = None
        result = self.compare()
        self.assertIn('복원', ' '.join(result['warnings']))
        self.assertFalse(result['restored'])

    def test_all_failed_and_restore_failed_reports_both(self):
        self.active = None
        self.answers = dict.fromkeys(review_run.NAMES)
        self.desk.stop.side_effect = RuntimeError('정지 실패')
        with self.assertRaisesRegex(RuntimeError, '모의 생성 실패.*복원.*정지 실패'):
            self.compare()

    def test_cancel_restore_problem_remains_visible(self):
        self.active = None
        self.desk.stop.side_effect = None
        def cancel(*args, **kwargs):
            self.desk.cancel.set()
            raise InterruptedError('생성 중단')
        self.desk.generate.side_effect = cancel
        with self.assertRaises(InterruptedError):
            self.compare()
        self.assertIn('복원', self.desk.update_job.call_args.args[0]['step'])

    def test_reviewer_does_not_receive_own_answer(self):
        self.active = 'mistral'
        result = self.compare(synthesize=True, rules={'code':'glimmer'})
        calls = self.desk.generate.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertEqual([c.args[1] for c in calls[:3]], [[{'role':'user','content':'코드 작성'}]]*3)
        reviewer, messages, _ = calls[-1].args
        prompt = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn(self.answers[reviewer], prompt)
        self.assertIn(self.answers['glimmer'], prompt)
        self.assertEqual(result['writer'], 'glimmer')
        self.assertEqual(result['synthesis']['model'], reviewer)
        self.assertEqual(self.active, 'mistral')
        self.assertTrue(result['restored'])

    def test_two_models_review_only_the_other_candidate(self):
        result = self.compare(synthesize=True, models=['glimmer','qwen'])
        reviewer, messages, _ = self.desk.generate.call_args.args
        self.assertEqual(reviewer, 'glimmer')
        self.assertNotIn(self.answers[reviewer], str(messages))
        self.assertIn(self.answers['qwen'], str(messages))
        self.assertEqual(result['writer'], 'qwen')

    def test_failed_writer_uses_distinct_successful_models(self):
        self.answers['qwen'] = None
        result = self.compare(synthesize=True)
        self.assertEqual({result['writer'],result['synthesis']['model']}, {'glimmer','mistral'})
        self.assertEqual(self.active, 'qwen')
        self.assertTrue(result['restored'])

    def test_link_numbers_do_not_count_as_claims(self):
        self.answers['qwen'] = '총 1,200원 [1](https://example.org/2025?q=5)'
        self.answers['mistral'] = '총 1200원 [자료 1] https://example.org/2026?q=6.'
        result = self.compare(models=['qwen','mistral'])
        self.assertFalse(result['different_numbers'])
        self.assertTrue(result['different_sources'])
        for row in result['results']:
            self.assertEqual(row['numbers'], ['1200'])
            self.assertEqual(row['citations'], ['1'])
        self.assertEqual(result['results'][1]['links'], ['https://example.org/2026?q=6'])

    def test_link_change_alone_counts_as_source_difference(self):
        self.answers['qwen'] = '변화 -1.5% [1](https://example.org/a)'
        self.answers['mistral'] = '변화 -1.5% [1](https://example.org/b)'
        result = self.compare(models=['qwen','mistral'])
        self.assertTrue(result['different_sources'])
        self.assertFalse(result['different_numbers'])
        self.assertEqual(result['results'][0]['numbers'], ['-1.5%'])

    def test_source_title_and_markdown_delimiters_are_not_claims(self):
        self.answers['qwen'] = '[자료 10 · 2026년 보고서] [출처](https://example.org/a_(3))25원'
        self.answers['mistral'] = '[10] https://example.org/a_(3) 25원'
        result = self.compare(models=['qwen','mistral'])
        self.assertFalse(result['different_sources'])
        self.assertFalse(result['different_numbers'])
        for row in result['results']:
            self.assertEqual(row['citations'], ['10'])
            self.assertEqual(row['numbers'], ['25'])
            self.assertEqual(row['links'], ['https://example.org/a_(3)'])

    def test_difference_after_display_limit_is_detected(self):
        prefix = ' '.join(str(i) for i in range(100))
        self.answers['qwen'] = prefix+' 990'
        self.answers['mistral'] = prefix+' 991'
        result = self.compare(models=['qwen','mistral'])
        self.assertTrue(result['different_numbers'])
        self.assertEqual(len(result['results'][0]['numbers']), 100)
