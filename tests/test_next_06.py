"""T22·T23 오프라인 회귀 검사. 임시 프로젝트와 모의 응답만 사용한다."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from projects import Projects
import workflows


PLAN = dict(plan=['경계 확인'], files=['main.py'], search=['boundary'])
EDIT = dict(path='main.py', before='return 1', after='return 2')


def block(raw):
    return '설명\r\n```desk-edit\r\n' + raw + '\r\n```\r\n'


class JsonTests(unittest.TestCase):
    def test_plan_schema_and_legacy_fence(self):
        text = '```json\n' + json.dumps(PLAN) + '\n```'
        self.assertEqual(workflows.read_plan(text, {'main.py'}), PLAN)
        self.assertFalse(workflows.PLAN_SCHEMA['additionalProperties'])
        self.assertFalse(workflows.EDIT_SCHEMA['properties']['changes']['items']['additionalProperties'])

    def test_plan_rejects_entire_bad_payload(self):
        raw = json.dumps(PLAN)
        cases = [None, [], raw[:-1], raw + '{}', '[' * 2000 + ']' * 2000,
                 '{"plan": [],' + raw[1:], '```json\n' + raw, '[]', 'null']
        for bad in [dict(other=[]), dict(plan=None), dict(files='main.py'), dict(search=[0]),
                    dict(files=['../main.py']), dict(files=['missing.py']), dict(search=['bad\nterm']),
                    dict(search=['x', 'x']), dict(search=['x' * 81]), dict(plan=['a'] * 5),
                    dict(plan=[' ']), dict(search=['\ud800'])]:
            cases.append(json.dumps({**PLAN, **bad}))
        for value in cases:
            with self.subTest(value=str(value)[:90]):
                self.assertEqual(workflows.read_plan(value, {'main.py'}), {})

    def test_invalid_edit_never_creates_pending_proposal(self):
        projects = Mock()
        valid = json.dumps({'changes': [EDIT]})
        payloads = ['[]', '{}', valid[:-1], '{"changes":[],' + valid[1:],
                    valid.replace('"path":', '"path":"x.py","path":'),
                    '{"changes":[],"comment":"ok"}', '{"changes":true}', '{"changes":[null]}',
                    '{"changes":' + '[' * 2000 + ']' * 2000 + '}']
        for bad in [dict(extra=''), dict(before=False), dict(path=3), dict(after=None),
                    dict(after=EDIT['before']), dict(path='other.py'), dict(path='../new.py', before=''),
                    dict(path='.env.py', before=''), dict(before=''), dict(after='\ud800')]:
            payloads.append(json.dumps({'changes': [{**EDIT, **bad}]}))
        payloads.append(json.dumps({'changes': [EDIT, EDIT]}))
        for reply in [dict(text=block(p)) for p in payloads] + [
                dict(text=block(valid), finish='length'), dict(text=block(valid)[:-4]),
                dict(text=block(valid) + block(valid)), dict(text=block(valid) + '```desk-'),
                dict(text=42)]:
            steps = []
            with self.subTest(reply=str(reply)[:100]):
                self.assertIsNone(workflows.preview_reply(projects, 'p', reply, {'main.py': 'return 1'}, steps))
                self.assertIn('검증 실패', steps[-1])
        projects.preview.assert_not_called()

    def test_empty_change_list_keeps_explanation_and_does_not_write(self):
        projects, steps = Mock(), []
        reply = dict(text=block('{"changes":[]}'))
        self.assertIsNone(workflows.preview_reply(projects, 'p', reply, {}, steps))
        self.assertEqual(reply['text'], '설명')
        self.assertIn('변경 없음', steps[-1])
        projects.preview.assert_not_called()


class ContextTests(unittest.TestCase):
    def context(self, data, question, selected=(), plan=None, search=None):
        self.projects = Mock()
        self.projects.tree.return_value = '\n'.join(sorted(data))
        self.projects.read.side_effect = lambda _, path: data[path]
        self.projects.search.side_effect = search or (lambda *_: '')
        self.generate = Mock(return_value=plan)
        self.emit = Mock()
        return workflows.project_context(self.projects, 'p', question, 'code' if plan is None else 'agent',
                                         [dict(role='system', content='설명')], self.generate,
                                         self.emit, None, selected=selected)

    def test_traceback_alias_imports_and_tests_beat_alphabetical_noise(self):
        data = {f'a{i}.py': 'def unrelated(): pass' for i in range(15)}
        data.update({'src/main.py': 'from .logic import boundary as check\ncheck(7)\n',
                     'src/logic.py': 'import src.calc as c\ndef boundary(x): return c.add(x)',
                     'src/calc.py': 'def add(x): return x + 1',
                     'tests/test_logic.py': 'from src.logic import boundary',
                     'tests/test_main.py': '', 'selected.py': '# 사용자 지정'})
        evidence, used = self.context(data, 'File "C:\\work\\src\\main.py", line 2', ['selected.py'])
        self.assertEqual(list(used)[:2], ['selected.py', 'src/main.py'])
        self.assertTrue({'src/logic.py', 'src/calc.py', 'tests/test_logic.py', 'tests/test_main.py'} <= used.keys())
        self.assertIn('src/main.py → src/logic.py (호출 후보 boundary)', evidence)
        self.assertEqual(self.projects.search.call_args_list[0].args[1], 'boundary')
        self.assertLessEqual(self.projects.search.call_count, 2)
        self.assertEqual(self.projects.read.call_count, 8)

    def test_late_definition_and_test_from_error_call_outscore_first_mentions(self):
        data = {f'a{i}.py': '# calculate' for i in range(14)}
        hits = [f'{p}:1: # calculate' for p in data]
        data.update({'src/start.py': 'other()\ncalculate()\n', 'z/core.py': 'def calculate(): pass',
                     'tests/test_core.py': '', 'tests/test_totals.py': 'calculate()'})
        hits.extend(['z/core.py:1: def calculate(): pass', 'tests/test_totals.py:1: calculate()',
                     '../private.py:1: def calculate(): pass'])
        search = lambda _, term: '\n'.join(hits) if term == 'calculate' else ''
        evidence, used = self.context(data, 'src/start.py:2', search=search)
        self.assertEqual(self.projects.search.call_args_list[0].args[1], 'calculate')
        self.assertTrue({'z/core.py', 'tests/test_core.py', 'tests/test_totals.py'} <= used.keys())
        self.assertNotIn('../private.py', evidence)
        self.assertIn('src/start.py → z/core.py (호출 후보 calculate)', evidence)
        self.assertEqual(len(used), 8)

    def test_qualified_path_and_korean_line_numbers(self):
        data = {f'a{i}/start.py': '# 다른 모듈' for i in range(10)}
        data.update({'z/start.py': 'one()\ntwo()\nthree()', 'z/three.py': 'def three(): pass'})
        hits = lambda _, term: 'z/three.py:1: def three(): pass' if term == 'three' else ''
        for question, selected in [('z/start.py 3행', []), ('3번째 줄', ['z/start.py'])]:
            with self.subTest(question=question):
                _, used = self.context(data, question, selected, search=hits)
                self.assertEqual(list(used)[:2], ['z/start.py', 'z/three.py'])
                self.assertEqual(self.projects.search.call_args_list[0].args[1], 'three')

    def test_failed_reads_count_toward_bound_and_selected_failure_is_fatal(self):
        projects = Mock()
        projects.tree.return_value = '\n'.join(f'a{i}.py' for i in range(12))
        projects.read.side_effect = ValueError('비공개')
        args = projects, 'p', '확인', 'code', [], None, Mock(), None
        _, used = workflows.project_context(*args)
        self.assertEqual(used, {})
        self.assertEqual(projects.read.call_count, 8)
        with self.assertRaisesRegex(ValueError, '지정한 파일'):
            workflows.project_context(*args, selected=['a0.py'])

    def test_relative_js_import_and_invalid_plan_fallback(self):
        data = {f'a{i}.py': '' for i in range(12)}
        data.update({'src/main.ts': 'import {add} from "../lib/calc";\nimport "../../private";',
                     'lib/calc.ts': 'export function add() {}', 'lib/calc.spec.ts': ''})
        raw = json.dumps(dict(PLAN, files=['../outside.py'], search=['malformed']))
        evidence, used = self.context(data, '검토', ['src/main.ts'], raw)
        self.assertIn('lib/calc.spec.ts', used)
        self.assertIn('src/main.ts → lib/calc.ts', evidence)
        self.assertNotIn('경계 확인', evidence)
        self.assertIn('additionalProperties', self.generate.call_args.args[0][0]['content'])
        self.projects.search.assert_not_called()

    def test_eight_full_snapshots_even_when_excerpts_are_short(self):
        data = {f'{i}.py': '# 시작\r\n' + '# x\r\n' * 9000 + '# 끝' for i in range(9)}
        selected = list(data)[1:]
        evidence, used = self.context(data, '0.py:10', selected)
        self.assertEqual(list(used), selected)
        self.assertEqual(used, {p: data[p] for p in selected})
        self.assertEqual(evidence.count(' · 일부]'), 8)
        self.assertLess(len(evidence), 101000)
        with self.assertRaises(ValueError):
            self.context(data, 'test', ['../outside.py'])
        self.projects.read.assert_not_called()

    def test_preview_respects_exact_preimage_and_never_applies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / '소스'
            root.mkdir()
            projects = Projects(root.parent / 'data')
            file = root / 'main.py'
            original = 'def value():\r\n    return 1\r\n'
            file.write_bytes(original.encode())
            raw = block(json.dumps(dict(changes=[EDIT, dict(path='tests/new.py', before='', after='# 내용')])))
            proposal = workflows.preview_reply(projects, str(root), dict(text=raw), {'main.py': original}, [])
            self.assertEqual(projects.review(str(root), proposal)['status'], 'pending')
            self.assertEqual(file.read_bytes(), original.encode())
            self.assertFalse((root / 'tests').exists())
            file.write_bytes((original * 2).encode())
            for snapshot in [original, original * 2]:
                steps = []
                self.assertIsNone(workflows.preview_reply(projects, str(root), dict(text=raw),
                                                          {'main.py': snapshot}, steps))
                self.assertIn('검증 실패', steps[-1])
            self.assertEqual(len(projects.info(str(root))['records']), 1)


if __name__ == '__main__':
    unittest.main()
