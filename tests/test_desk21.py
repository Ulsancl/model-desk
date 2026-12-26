"""Model Desk 2.1 integration through temporary SQLite, the loopback API and CLI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import center
import conversation
from desk_cli import Client, Terminal
from vault import Vault


class Desk21Tests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / '한글 프로젝트'
        self.project.mkdir()
        self.desk = center.Desk(self.home / 'data')
        self.desk.status = lambda name: dict(online=name == 'qwen', owned=False,
                                             installed=True, detail='test')
        self.desk.tools.status = Mock(return_value={})
        self.desk.hosts.chat = Mock(side_effect=self.reply)
        self.addCleanup(self.desk.close)
        self.db = self.desk.db

    @staticmethod
    def reply(model, messages, effort, limit, on_event, cancel):
        note = '대화를 이후 대화를 위한 메모로 요약' in messages[0]['content']
        text = '요약 메모 123' if note else '테스트 응답'
        on_event(dict(delta=text))
        return dict(text=text, prompt_tokens=11, completion_tokens=3)

    def api(self, op, **req):
        return self.desk.dispatch(op, req)

    def ask(self, question, thread=0, **req):
        data = dict(model='qwen', question=question, thread=thread, **req)
        return self.desk.execute('chat', data)['thread']

    def prompt(self):
        return '\n'.join(m['content'] for m in self.desk.hosts.chat.call_args.args[1])

    def test_common_memory_crud_persistence_and_disable(self):
        with self.assertRaises(ValueError):
            self.api('memory_save', text='api_key=123456789012345678')
        pk = self.api('memory_save', text='메모 초안')['id']
        with self.assertRaises(ValueError):
            self.api('memory_save', text='메모 초안')
        self.api('memory_save', id=pk, text='보고서는 표로 작성')
        self.assertEqual(Vault(self.home/'data').memories(), [dict(id=pk, text='보고서는 표로 작성')])
        self.ask('형식 확인')
        self.assertIn('보고서는 표로 작성', self.prompt())
        self.api('prefs', memory=False)
        self.ask('새 대화')
        self.assertNotIn('보고서는 표로 작성', self.prompt())
        self.assertFalse(Vault(self.home/'data').prefs({})['memory'])
        self.api('prefs', memory=True)
        self.api('memory_delete', id=pk)
        self.assertFalse(self.api('state')['memories'])
        self.ask('삭제 확인')
        self.assertNotIn('보고서는 표로 작성', self.prompt())

    def test_only_explicit_query_sent_to_search(self):
        self.api('memory_save', text='내부 공통 기억')
        item = self.api('save', title='사내 자료', body='공개 금지 문서')
        thread = self.ask('이전 대화')
        row = dict(title='결과', url='https://example.org/', text='검색 내용')
        with patch('web_tools.search', return_value=[row]) as search:
            self.ask('비공개 질문', thread, ids=[item['id']], options=dict(
                web_query='공개할 검색어', provider='auto', searxng='https://other.example'))
            search.assert_called_once_with('공개할 검색어', 'auto', 'http://127.0.0.1:8888', self.desk.cancel)
            for text in ('내부 공통 기억', '공개 금지 문서', '이전 대화', '비공개 질문', '검색 내용'):
                self.assertIn(text, self.prompt())
            self.assertEqual(self.db.history(thread)[-1]['details']['references'][0]['url'], row['url'])
            self.ask('후속 질문', thread)
            self.assertEqual(search.call_count, 1)

    def test_manual_and_automatic_summary_preserve_original_turns(self):
        for manual in (True, False):
            with self.subTest(manual=manual):
                thread = self.ask('원래 질문')
                old = self.db.history(thread)
                with patch.object(conversation, 'AUTO_COMPACT', 100000 if manual else 1):
                    self.ask('요약 후 질문', thread, compact=manual)
                info = self.api('history', thread=thread)
                self.assertTrue(info['context']['compacted'])
                self.assertEqual(info['turns'][:-1], old)
                self.assertEqual(info['turns'][-1]['details']['summary'], '요약 메모 123')
                self.assertIn('요약 메모 123', self.prompt())
                self.assertNotIn('원래 질문', self.prompt())
                self.ask('요약 재사용', thread)
                self.assertIn('요약 메모 123', self.prompt())
                self.assertIn('요약 후 질문', self.prompt())
                self.assertNotIn('원래 질문', self.prompt())
                self.assertEqual(len(self.db.history(thread)), 3)

    def test_failed_summary_preserves_conversation(self):
        thread = self.ask('이전 질문')
        original = self.db.history(thread)
        self.desk.hosts.chat.side_effect = [dict(text='불완전한 요약', finish='length')]
        with self.assertRaises(ValueError):
            self.ask('다음 질문', thread, compact=True)
        self.assertEqual(self.db.history(thread), original)

    def test_branch_copies_earlier_turns_only_and_does_not_duplicate_stats(self):
        thread = self.ask('첫 번째')
        self.ask('교체 대상', thread)
        self.ask('원래 후속 질문', thread)
        original = self.db.history(thread)
        branch = original[1]['id']
        other = self.ask('수정한 질문', thread, branch=branch)
        self.assertNotEqual(thread, other)
        self.assertIn('첫 번째', self.prompt())
        self.assertNotIn('교체 대상', self.prompt())
        self.assertNotIn('원래 후속 질문', self.prompt())
        self.assertEqual(self.db.history(thread), original)
        turns = self.db.history(other)
        self.assertEqual([t['question'] for t in turns], ['첫 번째', '수정한 질문'])
        self.assertEqual(turns[-1]['details']['branch'], branch)
        self.assertEqual(self.db.summary()['stats'][0]['n'], 4)
        self.assertEqual(len(self.db.summary()['logs']), 4)
        with self.assertRaises(ValueError):
            self.ask('다른 대화의 질문', other, branch=branch)

    def test_branch_rolls_back_on_model_or_database_error(self):
        thread = self.ask('기존 대화')
        self.ask('분기할 곳', thread)
        original = self.db.history(thread)
        before = self.db.summary()
        with patch.object(self.desk.hosts, 'chat', side_effect=RuntimeError('모델 오류')):
            with self.assertRaises(RuntimeError):
                self.ask('실패', thread, branch=original[1]['id'])
        self.assertEqual(self.db.summary(), before)
        # Force failure after the new thread and its prefix were inserted.
        with self.db.connection() as db:
            db.execute("""CREATE TRIGGER reject_reply BEFORE INSERT ON turns
                        WHEN NEW.question='저장 오류' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ask('저장 오류', thread, branch=original[1]['id'])
        self.assertEqual(self.db.summary(), before)
        self.assertEqual(self.db.history(thread), original)

    def test_file_selection_and_project_boundaries(self):
        for path, body in {'선택.txt': '첨부할 본문', 'other.txt': '무관한 내용',
                           '.env': '내부 환경', 'secret.txt': '비공개 문서'}.items():
            (self.project/path).write_text(body, encoding='utf8')
        project = str(self.project)
        self.assertCountEqual(self.api('files', project=project)['paths'], ['선택.txt', 'other.txt'])
        for files in (['../outside.txt'], ['.env'], ['secret.txt'], ['선택.txt']*9, [42], '선택.txt'):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.ask('검사', project=project, files=files)
        (self.project/'config.txt').write_text('api_key=123456789012345678', encoding='utf8')
        with self.assertRaises(ValueError):
            self.ask('민감한 내용', project=project, files=['config.txt'])
        self.desk.hosts.chat.assert_not_called()
        thread = self.ask('본문 질문', project=project, files=['선택.txt', '선택.txt'])
        self.assertEqual(self.prompt().count('첨부할 본문'), 1)
        self.assertNotIn('무관한 내용', self.prompt())
        self.assertEqual(self.db.history(thread)[0]['details']['files'], ['선택.txt'])
        with self.assertRaises(ValueError):
            self.ask('폴더 분리', thread)

    def test_local_workers_use_validated_inputs_and_mem0_fallback(self):
        pk = self.api('memory_save', text='기억 자료')['id']
        self.api('prefs', mem0=True)
        doc = self.home/'file.pdf'
        doc.write_bytes(b'placeholder')
        with patch.object(self.desk.integrations, '_worker', return_value=json.dumps([pk])) as worker:
            self.ask('관련 질문')
            self.assertEqual(worker.call_args.args[0]['action'], 'mem0')
            self.assertIn('기억 자료', self.prompt())
            worker.side_effect = RuntimeError('오프라인')
            self.ask('기본 검색')
            self.assertIn('기억 자료', self.prompt())
            worker.side_effect = None
            worker.return_value = '문서 본문'
            value = self.desk.run_tool(dict(action='docling', path=str(doc), query='비공개', cmd='ignored'))
            self.assertEqual(value['text'], '문서 본문')
            self.assertEqual(worker.call_args.args[0], dict(action='docling', path=str(doc)))
            with self.assertRaises(ValueError):
                self.desk.run_tool(dict(action='docling', path=str(self.home/'fixture.exe')))

    def test_audio_workers_use_only_explicit_inputs_and_selected_models(self):
        paths = [self.home/x for x in ('input.wav', 'speech.bin', 'voice.onnx', 'voice.onnx.json')]
        for path in paths:
            path.write_bytes(b'fixture')
        speech, whisper, voice, _ = map(str, paths)
        self.api('prefs', whisper=whisper, piper=voice)
        self.api('memory_save', text='도구에 보낼 필요 없는 기억')
        with patch('integrations._weights') as weights, patch.object(self.desk.integrations, '_worker') as worker:
            worker.return_value = '받아쓰기'
            self.assertEqual(self.desk.run_tool(dict(action='whisper', path=speech, cmd='ignored')),
                             dict(text='받아쓰기'))
            self.assertEqual(worker.call_args.args[0], dict(action='whisper', path=speech, model=whisper))
            worker.return_value = 'data:audio/wav;base64,YWJj'
            answer = self.desk.run_tool(dict(action='piper', text=' 한글 ', model='ignored'))
            self.assertEqual(answer['audio'], worker.return_value)
            self.assertEqual(worker.call_args.args[0], dict(action='piper', text='한글', model=voice))
            with self.assertRaises(ValueError):
                self.desk.run_tool(dict(action='piper', text=''))
            self.assertEqual(worker.call_count, 2)
            weights.assert_not_called()

    def cli_api(self):
        server = center.make_server(self.desk, 0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return Client(server.server_port)

    def test_cli_external_calls_require_approval_and_are_one_shot(self):
        api = self.cli_api()
        result = dict(title='공개 자료', url='https://example.org/', text='결과')
        with redirect_stdout(StringIO()), patch('web_tools.search', return_value=[result]) as search, \
                patch('web_tools.read', return_value=result) as read:
            cli = Terminal(api)
            with patch('desk_cli.approve', return_value=False):
                cli.command('/web --wiki 승인 전')
                cli.command('/playwright https://example.org/')
                cli.command('내부 질문')
            search.assert_not_called()
            read.assert_not_called()
            with patch('desk_cli.approve', return_value=True):
                cli.command('/web --wiki 자료 검색')
                cli.command('내부 검토')
                cli.command('후속 검토')
            search.assert_called_once()
            self.assertEqual(search.call_args.args[:2], ('자료 검색','wiki'))
            with patch('desk_cli.approve', side_effect=[True, False]):
                cli.command('/crawl4ai https://example.org/')
            self.assertEqual(read.call_args.args[:2], (result['url'], 'crawl4ai'))
            self.assertFalse(cli.ids)
            self.assertFalse(self.db.list_materials())
            with patch('desk_cli.approve', side_effect=[True, True]):
                cli.command('/playwright https://example.org/')
            self.assertEqual(read.call_args.args[:2], (result['url'], 'playwright'))
            self.assertEqual(len(cli.ids), 1)
            self.assertIn(result['url'], self.db.material(cli.ids[0])['body'])

    def test_cli_http_shared_memory_branch_context_and_files(self):
        api = self.cli_api()
        (self.project/'my file.txt').write_text('파일 내용', encoding='utf8')
        out = StringIO()
        with redirect_stdout(out):
            cli = Terminal(api)
            cli.command('/remember 간결하게 답변')
            note = api('state')['memories'][0]
            cli.command('/recall off')
            self.assertFalse(api('state')['prefs']['memory'])
            cli.command('/recall on')
            cli.command('/project ' + str(self.project))
            cli.command('/files')
            cli.command('@"my file.txt" 확인')
            self.assertIn('파일 내용', self.prompt())
            self.assertIn('간결하게 답변', self.prompt())
            original = cli.thread
            cli.command('/compact')
            cli.command('두 번째')
            cli.command('/context')
            info = api('history', thread=original)
            self.assertTrue(info['context']['compacted'])
            cli.command(f"/branch {info['turns'][-1]['id']} 수정")
            self.assertNotEqual(cli.thread, original)
            self.assertEqual(api('history', thread=cli.thread)['turns'][-1]['question'], '수정')
            with patch('desk_cli.approve', return_value=False):
                cli.command(f"/forget {note['id']}")
            self.assertEqual(api('state')['memories'], [note])
            with patch('desk_cli.approve', return_value=True):
                cli.command(f"/forget {note['id']}")
            self.assertFalse(api('state')['memories'])
        self.assertIn('KiB', out.getvalue())


if __name__ == '__main__':
    unittest.main()
