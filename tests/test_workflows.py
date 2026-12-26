"""End-to-end application flows with a simulated local model and actual project files."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_desk
from test_streaming import engine, begin, frame, token
from streaming import stream_chat

PATCH = '값을 고칩니다.\n```desk-edit\n' + json.dumps({
    'changes': [dict(path='main.py',before='x = 1',after='x = 2')]}) + '\n```'


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        fixture = test_desk.DeskTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture,self.desk = fixture,fixture.desk
        self.project = fixture.root/'코드'
        self.project.mkdir()
        self.target = self.project/'main.py'
        self.target.write_text('x = 1\n')
        self.desk.start('qwen',False)
        self.request = dict(model='qwen', project=str(self.project), question='main.py의 x를 2로 바꿔줘')

    def call(self, **values):
        result = self.desk.execute('chat',{**self.request,**values})
        return self.desk.db.history(result['thread'])[-1]

    def test_mode_specific_levels_and_shared_project_memory(self):
        path = str(self.project)
        self.desk.dispatch('remember',dict(project=path,text='줄바꿈은 LF로 저장'))
        for model,level in [('qwen','off'),('mistral','max'),('glimmer','xhigh')]:
            self.desk.start(model,True)
            turn = self.call(model=model,mode='deep',effort=level,max_tokens=0)
            name,messages,effort,cap = self.fixture.calls[-1]
            self.assertEqual((name,effort,cap),(model,level,0))
            self.assertIn('줄바꿈은 LF로 저장',messages[0]['content'])
            self.assertEqual(turn['details']['mode'],'deep')
            self.assertIsNotNone(turn['first_visible'])
        with self.assertRaises(ValueError):
            self.call(model='glimmer',effort='max')
        with self.assertRaises(ValueError):
            self.call(model='glimmer',thread=turn['thread'],project='')

    def test_file_preview_requires_approval_and_undo_verifies_hash(self):
        requests = []
        def reply(name,msgs,*args,**kw):
            requests.append(msgs)
            if len(requests)==1:
                return {'text':'{"plan":["호출부 점검"],"files":["main.py"],"search":[]}'}
            kw['on_event']({'delta':PATCH})
            return {'text':PATCH}
        self.fixture.hosts.chat.side_effect=reply
        turn=self.call(mode='agent')
        self.assertIn('JSON',requests[0][0]['content'])
        self.assertIn('x = 1',requests[1][-1]['content'])
        self.assertIn('계획 · 호출부 점검',turn['details']['steps'])
        self.assertNotIn('desk-edit',turn['answer'])
        action=dict(project=str(self.project),id=turn['details']['edit'])
        view=self.desk.dispatch('review',action)
        self.assertIn('+x = 2',view['diff'])
        self.assertEqual(self.target.read_text(),'x = 1\n')
        with self.assertRaises(ValueError):
            self.desk.dispatch('apply',action)
        self.desk.dispatch('apply',dict(action,approved=True))
        self.assertEqual(self.target.read_text(),'x = 2\n')
        test=dict(project=str(self.project),kind='syntax')
        with self.assertRaises(ValueError):
            self.desk.execute('test',test)
        result=self.fixture.finish_job(self.desk.dispatch('test',dict(test,approved=True)))
        self.assertTrue(result['result']['ok'])
        self.desk.dispatch('undo',dict(action,approved=True))
        self.assertEqual(self.target.read_text(),'x = 1\n')

    def test_stale_and_partial_replies_cannot_be_applied(self):
        def stale(*args,**kw):
            self.target.write_text('x = 1\ny = 3\n')
            return {'text':PATCH}
        self.fixture.hosts.chat.side_effect=stale
        turn=self.call(mode='code')
        self.assertIn('수정안 검증 실패',turn['details']['steps'][-1])
        self.fixture.hosts.chat.side_effect=lambda *a,**kw:dict(text=PATCH,finish='length')
        turn=self.call(mode='code')
        self.assertIn('출력 한도',turn['details']['warning'])
        self.assertFalse(self.desk.projects.info(str(self.project))['records'])

    def test_live_cursor_and_stop_do_not_store_partial_reply(self):
        ready=threading.Event()
        def delay(*args,on_event,cancel,**kw):
            on_event({'delta':'일부','cached_tokens':4,'prompt_tokens':8})
            ready.set()
            cancel.wait(3)
            return {'text':'일부 답변'}
        self.fixture.hosts.chat.side_effect=delay
        task=self.desk.dispatch('chat',self.request)
        self.assertTrue(ready.wait(2))
        peek=self.desk.dispatch('job',task)
        self.assertEqual(peek['delta'],'일부')
        self.assertEqual(peek['cached_tokens'],4)
        self.assertIsNotNone(peek['first_visible'])
        self.assertEqual(self.desk.dispatch('job',dict(task,cursor=peek['cursor']))['delta'],'')
        with self.assertRaises(ValueError):
            self.desk.dispatch('cancel',{'id':'other'})
        self.desk.dispatch('cancel',task)
        self.assertTrue(self.fixture.finish_job(task)['result']['cancelled'])
        self.assertFalse(self.desk.db.summary()['threads'])

    def test_restore_deselected_attachment_and_drop_deleted_original(self):
        pk=self.desk.db.save('원문','문서에서만 나오는 문장')['id']
        first=self.call(ids=[pk])
        self.call(thread=first['thread'],question='이전 자료를 기억하니?')
        messages=self.fixture.calls[-1][1]
        self.assertIn('문서에서만 나오는 문장',messages[1]['content'])
        self.assertNotIn('문서에서만 나오는 문장',messages[-1]['content'])
        self.desk.db.delete('materials',pk)
        self.call(thread=first['thread'])
        self.assertNotIn('문서에서만 나오는 문장',str(self.fixture.calls[-1]))

    def test_external_query_is_separate_and_references_persist(self):
        with patch('assistant_tools._wiki',return_value=[('웹 원문','출처 예시','https://example.org')]) as wiki:
            turn=self.call(mode='research',options={'web_query':'울산'})
        wiki.assert_called_once_with('울산')
        self.assertEqual(turn['details']['references'][0]['url'],'https://example.org')
        self.assertIn('출처 예시',self.fixture.calls[-1][1][-1]['content'])

    def test_mark_length_finish_as_incomplete(self):
        def chat(c):
            begin(c)
            c.wfile.write(token(content='부분 답변')+frame({'choices':[{'finish_reason':'length'}]})+frame('[DONE]'))
        with engine(chat) as (port,_):
            result=stream_chat(port,{})
        self.assertEqual(result['finish'],'length')

    def test_csv_calculation_reaches_model_and_ui(self):
        pk=self.desk.db.save('매출.csv','제품,금액\nA,33\nB,10\n')['id']
        turn=self.call(mode='docs',ids=[pk],question='금액 총계는?')
        self.assertIn('합계 43',turn['details']['references'][0]['excerpt'])
        self.assertIn('합계 43',self.fixture.calls[-1][1][-1]['content'])


if __name__=='__main__':
    unittest.main()
