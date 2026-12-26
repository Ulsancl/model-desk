"""2.4의 웹·서버·엔진 간 경계 시험. 승인되지 않은 도구 호출이나 사용자 자료는 없다."""
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import capacity
import model_hosts
import test_desk
import test_qwen_profiles
import test_streaming
from vault import Vault
from assistant_tools import AutoTools
from streaming import stream_chat


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.f=test_desk.DeskTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.d=self.f.desk
        self.f.owned.add('qwen')

    def test_probe_refuses_unapproved_and_external_or_loading(self):
        self.assertFalse(self.d.probes)
        for approved,state in [
                (False,dict(online=True,owned=True)),
                (True,dict(online=True,owned=False)),
                (True,dict(online=True,owned=True,loading=True)),
                (True,dict(online=True,owned=True,external=True))]:
            with patch.object(self.d,'status',return_value=state),self.assertRaises(ValueError):
                self.d.execute('probe',dict(approved=approved,model='qwen'))
        self.f.hosts.chat.assert_not_called()

    def test_probe_does_not_accept_generic_json_or_persist_messages(self):
        initial=self.d.db.summary()
        def pretend(name,msg,effort,limit,**options):
            schema=options.get('response_schema')
            if schema:
                value=schema['properties']['check']['enum'][0]
                self.assertNotIn(value,str(msg))
                return {'text':json.dumps({'check':value})}
            return {'text':'네','prompt_tokens':12}
        self.f.hosts.chat.side_effect=pretend
        req=dict(approved=True,model='qwen')
        with patch.object(capacity,'count',return_value=dict(input_tokens=12,context_tokens=1024)):
            result=self.d.execute('probe',req)
            self.assertTrue(result['schema'])
            self.assertTrue(result['count_matches'])
            self.assertIn('verified',self.d.all_status()['qwen'])
            self.f.hosts.chat.side_effect=lambda *a,**k:dict(text='{"ok":true}',prompt_tokens=14)
            result=self.d.execute('probe',req)
            self.assertFalse(result['schema'])
            self.assertFalse(result['count_matches'])
        self.assertEqual(self.d.db.summary(),initial)
        self.d.stop('qwen')
        self.assertFalse(self.d.probes)

    def test_agent_plan_schema_only_after_verification(self):
        project=self.f.root/'코드 폴더'
        project.mkdir()
        (project/'main.py').write_text('x = 1\n')
        emitted=[]
        def produce(name,messages,*args,**kwargs):
            emitted.append('response_schema' in kwargs)
            if 'JSON 한 개' in messages[0]['content']:
                return dict(text='{"plan":["검토"],"files":["main.py"],"search":[]}')
            return dict(text='확인했습니다.')
        self.f.hosts.chat.side_effect=produce
        args=dict(question='main.py 점검',model='qwen',mode='agent',project=str(project))
        self.d.execute('chat',args)
        self.assertEqual(emitted,[False,False])
        emitted.clear()
        self.d.probes['qwen']=dict(schema=True)
        self.d.execute('chat',args)
        self.assertEqual(emitted,[True,False])

    def test_recording_version_saved_and_deleted_atomically(self):
        row=dict(segments=[dict(text='원래 문구',start_ms=50,end_ms=550)],
                 corrections=['교정 문구'],recording_sha256='a'*64)
        pk=self.d.dispatch('save',{'kind':'whisper','title':'회의','recording':row})['id']
        reopened=Vault(self.d.db.path.parent)
        self.assertEqual(reopened.material(pk,with_recording=True)['recording'],row)
        normal=reopened.material(pk)
        self.assertNotIn('recording',normal)
        self.assertEqual(normal['body'],'[00:00.050–00:00.550] 교정 문구')
        for invalid in (dict(row,corrections=[]),dict(row,audio='data:…'),dict(row,recording_sha256='bad')):
            with self.assertRaises(ValueError):
                reopened.save_transcript('오류',invalid)
        self.assertEqual(len(reopened.list_materials()),1)
        reopened.delete('materials',pk)
        with reopened.connection() as db:
            self.assertEqual(db.execute('select count(*) from recording_notes').fetchone()[0],0)

    def test_project_scope_flows_to_both_qmd_entrypoints(self):
        root=self.f.root/'프로젝트'
        root.mkdir()
        project=str(root)
        self.d.run_tool(dict(action='qmd_index',project=project,path=str(root)))
        self.f.tools.run.assert_called_with('qmd_index',dict(project=project,path=project))
        self.d.run_tool(dict(action='qmd_search',project=project,query='단가'))
        self.f.tools.run.assert_called_with('qmd_search',dict(project=project,query='단가'))
        AutoTools(self.d.tools,self.d.projects).run('docs','정산',project,[],{'qmd':True})
        self.f.tools.run.assert_called_with('qmd_search',dict(project=project,query='정산'))

    def test_qmd_reports_stale_instead_of_showing_a_usable_index(self):
        project=self.f.root/'프로젝트'
        project.mkdir()
        self.f.tools.index_status.return_value=dict(folder='문서',stale=True,reason='수정됨')
        info=self.d.dispatch('qmd_status',dict(project=str(project)))
        self.f.tools.index_status.assert_called_once_with(str(project))
        self.assertTrue(info['stale'])
        self.assertIn('수정',info['reason'])

    def test_real_sse_confirmed_and_conflicting_echo(self):
        def handler(c):
            test_streaming.begin(c)
            for part in items:
                c.wfile.write(test_streaming.frame(part))
            c.wfile.write(test_streaming.frame('[DONE]'))
        meta=dict(id=9,scale=1,path='비공개 파일')
        items=[{'lora':[meta]},dict(choices=[{'delta':dict(content='완료')}])]
        with test_streaming.engine(handler) as (port,_):
            reply=stream_chat(port,dict(model='qwen'))
            self.assertEqual(reply['lora'],[dict(id=9,scale=1)])
            items.append({'lora':[dict(id=10,scale=1)]})
            with self.assertRaisesRegex(RuntimeError,'적용값'):
                stream_chat(port,dict(model='qwen'))

    def test_qwen_streaming_reply_matches_registered_adapter(self):
        f=test_qwen_profiles.QwenProfileTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        # Validate the real SSE decoder with a synthetic registered adapter.
        def live(c):
            test_streaming.begin(c)
            c.wfile.write(test_streaming.frame(dict(lora=[dict(id=17,scale=1)],choices=[dict(delta=dict(content='확인'))])))
            c.wfile.write(test_streaming.frame('[DONE]'))
        with test_streaming.engine(live) as (port,_),patch.dict(model_hosts._PORT,qwen=port),\
                patch.object(model_hosts,'_request',return_value=f.rows),patch.object(model_hosts,'_probe',return_value={'ready':True}):
            reply=f.hosts.chat('qwen',[dict(role='user',content='검토')],'high',512,
                               qwen_profile=dict(adapter='r16'),on_event=lambda e:None)
            self.assertTrue(reply['qwen_adapter']['confirmed'])
            self.assertNotIn('lora',reply)
