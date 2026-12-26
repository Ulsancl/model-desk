"""2.4 회귀 검사 · 임시 TypeScript 프로젝트의 읽기 순위와 승인 대기 수정안."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from projects import Projects
import workflows


class DependencyContextTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / '예제'
        self.projects = Projects(self.root.parent / 'data')
        self.write('src/main.ts', 'import { sum } from "./totals";\nexport const total = sum();')
        self.original = 'export function sum() { return 1; }\r\n'
        self.write('src/totals.ts', self.original)
        for i in range(8):
            self.write(f'tests/noise{i}.spec.ts', '// src')

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())

    def context(self, question, files=None, search=(), selected=()):
        plan = json.dumps(dict(plan=['합계 점검'], files=files, search=search))
        return workflows.project_context(
            self.projects, str(self.root), question, 'code' if files is None else 'agent',
            [dict(role='system', content='검토')], lambda _: plan, Mock(), None, selected=selected)

    def preview(self, used):
        changes = [dict(path='src/totals.ts', before='return 1', after='return 2')]
        reply = dict(text='```desk-edit\n' + json.dumps(dict(changes=changes)) + '\n```')
        self.steps = []
        return workflows.preview_reply(self.projects, str(self.root), reply, used, self.steps)

    def test_planned_import_is_read_and_previewed_without_applying(self):
        evidence, used = self.context('src/main.ts 수정', ['src/totals.ts'])
        self.assertEqual(list(used)[:2], ['src/main.ts', 'src/totals.ts'])
        self.assertEqual(len(used), 8)
        self.assertNotIn('[프로젝트 검색 · src]', evidence)
        self.assertIn('src/main.ts → src/totals.ts (import)', evidence)
        self.assertEqual(used['src/totals.ts'], self.original)
        proposal = self.preview(used)
        self.assertIsNotNone(proposal, self.steps)
        self.assertEqual(self.projects.review(str(self.root), proposal)['status'], 'pending')
        self.assertEqual((self.root / 'src/totals.ts').read_bytes(), self.original.encode())

        # 교체 문자열이 여전히 한 번 일치해도 원문 전체가 달라졌으면 거절한다.
        self.write('src/totals.ts', self.original + '// 추가\n')
        self.assertIsNone(self.preview(used))
        self.assertIn('읽은 시점', self.steps[-1])
        self.assertEqual(len(self.projects.info(str(self.root))['records']), 1)

    def test_windows_directories_do_not_consume_search_slots(self):
        evidence, used = self.context(r'C:\sample-app\src\main.ts sum')
        self.assertIn('[프로젝트 검색 · sum]', evidence)
        for directory in ('sample', 'app', 'src'):
            self.assertNotIn(f'[프로젝트 검색 · {directory}]', evidence)
        self.assertIn('src/totals.ts', used)

    def test_mentions_do_not_displace_unplanned_import_or_planned_nonimport(self):
        self.write('docs/sums.md', '합계 규칙')
        self.write('tests/verify.spec.ts', 'expect(label()).toBe("합계");')
        for i in range(8):
            self.write(f'tests/noise{i}.spec.ts', '// unrelated reference: label')
        evidence, used = self.context('src/main.ts 확인', ['docs/sums.md'], ['label'])
        self.assertIn('[프로젝트 검색 · label]', evidence)
        self.assertEqual(list(used)[:4], ['src/main.ts', 'docs/sums.md', 'src/totals.ts', 'tests/verify.spec.ts'])
        self.assertEqual(len(used), 8)

    def test_plan_order_and_guidance_survive_competing_definitions(self):
        self.write('AGENTS.md', '프로젝트 지침')
        files = [f'docs/rule{i}.md' for i in reversed(range(5))] + ['src/totals.ts']
        for path in files[:-1]:
            self.write(path, '점검 항목')
        self.write('tests/helper.spec.ts', 'function label() {}')
        _, used = self.context('src/main.ts', files, ['label'])
        self.assertEqual(list(used), ['src/main.ts', 'AGENTS.md', *files])

    def test_eight_selected_files_leave_no_slot_for_a_planned_import(self):
        selected = ['src/main.ts', *(f'tests/noise{i}.spec.ts' for i in range(7))]
        _, used = self.context('확인', ['src/totals.ts'], selected=selected)
        self.assertEqual(list(used), selected)
        self.assertIsNone(self.preview(used))
        self.assertIn('읽지 않은 파일', self.steps[-1])
        self.assertEqual(self.projects.info(str(self.root))['records'], [])
