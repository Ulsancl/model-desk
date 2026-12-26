"""세션·모델·네트워크를 격리한 개발판 회귀 검사."""
import http.client
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import patch
import unittest

import capacity
import model_hosts
import review_run
import source_context
from streaming import stream_chat
from mock_lab import serve
import test_desk


def request(port,path,data=None):
    con=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
    try:
        con.request('GET' if data is None else 'POST',path,json.dumps(data).encode() if data is not None else None)
        res=con.getresponse()
        return res.status,json.loads(res.read())
    finally:
        con.close()


class SocketTests(unittest.TestCase):
    def test_three_engines_status_chat_responses_count_cache_stream(self):
        for model in review_run.NAMES:
            with self.subTest(model=model),serve(model,['녹화 발췌','다음']) as (engine,port):
                payload=dict(model=engine.alias,messages=[dict(role='user',content='데이터')],reasoning_effort='low')
                self.assertTrue(request(port,'/health')[1]['mock'])
                self.assertTrue(request(port,'/mock/gpu')[1]['mock'])
                count=request(port,'/v1/chat/completions/input_tokens',payload)[1]['input_tokens']
                events=[]
                answer=stream_chat(port,payload,on_event=events.append)
                self.assertEqual((answer['text'],answer['prompt_tokens'],answer['cached_tokens']),('녹화 발췌',count,0))
                self.assertIn({'prefill_ratio':1.0},events)
                self.assertEqual(stream_chat(port,payload)['cached_tokens'],count)
                self.assertEqual(request(port,'/v1/responses',dict(model=engine.alias,input='비교'))[1]['object'],'response')
                self.assertEqual(request(port,'/v1/responses/input_tokens',dict(model=engine.alias,input='비교'))[0],200)
                self.assertEqual(request(port,'/v1/chat/completions',dict(model='다른 모델'))[0],400)

    def test_tool_schema_lora_image_and_mcp_contract(self):
        with serve() as (_,port):
            req={'model':'qwen','messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,AA=='}}]}]}
            route='/v1/chat/completions'
            status,resp=request(port,route,dict(req,tools=[dict(function=dict(name='inspect'))]))
            self.assertEqual(resp['choices'][0]['message']['tool_calls'][0]['function']['name'],'inspect')
            schema=dict(type='json_schema',json_schema={'name':'result','schema':{'type':'object','properties':{'ok':{'type':'boolean'}}}})
            self.assertEqual(json.loads(request(port,route,dict(req,response_format=schema))[1]['choices'][0]['message']['content']),{'ok':True})
            request(port,'/lora-adapters',[{'id':3,'scale':1}])
            self.assertEqual(request(port,'/lora-adapters')[1][0]['id'],3)
            for i,method in enumerate(('initialize','tools/list','tools/call')):
                r=request(port,'/mcp',dict(jsonrpc='2.0',id=i,method=method,params={'name':'inspect'}))[1]
                self.assertEqual(r['id'],i)
                self.assertIn('result',r)

    def test_faults_cancel_restart_and_recover(self):
        with serve() as (engine,port):
            payload={'model':'qwen','messages':[]}
            for fault in ('cut-stream','bad-json','disconnect','oom'):
                engine.fault=fault
                with self.assertRaises(RuntimeError):
                    stream_chat(port,payload)
            engine.fault='truncated'
            self.assertEqual(stream_chat(port,payload)['finish'],'length')
            engine.fault='delayed'
            engine.started.clear()
            responses=[]
            t=threading.Thread(target=lambda:responses.append(request(port,'/v1/chat/completions',payload)[0]))
            t.start()
            self.assertTrue(engine.started.wait(2))
            request(port,'/mock/cancel',{})
            t.join(3)
            self.assertEqual(responses,[409])
        with serve() as (_,port):
            self.assertTrue(stream_chat(port,payload)['text'])

    def test_capacity_never_contacts_external_or_unowned_model(self):
        with serve() as (engine,port),patch.dict(model_hosts._PORT,qwen=port):
            host=model_hosts.Hosts()
            req=[dict(role='user',content='한글 코드')]
            for owned in (False,True):
                row=capacity.count('qwen',req,'high',host=host,status=dict(owned=owned,online=True))
                self.assertEqual(len(engine.requests),int(owned))
                if owned:
                    self.assertEqual(row['remaining_tokens'],4096-row['input_tokens'])
                else:
                    self.assertIsNone(row['input_tokens'])


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.f=test_desk.DeskTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.d=self.f.desk
        self.f.owned.add('qwen')

    def test_compare_independent_sequential_restore_and_no_db_writes(self):
        observed=[]
        def reply(name,msgs,*a,**kw):
            self.assertEqual(self.f.owned,{name})
            observed.append(json.dumps(msgs,ensure_ascii=False))
            return dict(text='모의 '+name+' '+str(len(observed))+' [1]')
        self.f.hosts.chat.side_effect=reply
        self.f.glimmer.chat.side_effect=lambda *a,**kw: reply('glimmer',*a,**kw)
        resp=self.d.execute('compare',dict(question='코드 검토',approved=True,synthesize=True))
        self.assertEqual(len(observed),4)
        self.assertEqual(len(set(observed[:3])),1)
        self.assertIn('모의 qwen',observed[3])
        self.assertTrue(resp['different_numbers'])
        self.assertIsNotNone(resp['synthesis'])
        self.assertEqual(self.f.owned,{'qwen'})
        self.assertFalse(self.d.db.summary()['threads'])
        with self.assertRaises(ValueError):
            self.d.execute('compare',dict(question='미승인'))

    def test_compare_failure_continues_external_refused_and_cancel_restores(self):
        def reply(name,*a,**kw):
            if name=='mistral':
                raise RuntimeError('시험 오류')
            return dict(text='계속')
        self.f.hosts.chat.side_effect=reply
        self.f.glimmer.chat.side_effect=lambda *a,**kw: reply('glimmer',*a,**kw)
        result=self.d.execute('compare',dict(question='검산',approved=True))
        self.assertEqual(sum('answer' in row for row in result['results']),2)
        self.assertEqual(self.f.owned,{'qwen'})
        self.f.external.add('mistral')
        with self.assertRaises(ValueError):
            self.d.execute('compare',dict(question='검산',approved=True))
        self.f.external.clear()
        def cancel(name,*a,**kw):
            if name!='qwen':
                self.d.cancel.set()
            return {'text':'중단'}
        self.f.hosts.chat.side_effect=cancel
        with self.assertRaises(InterruptedError):
            self.d.execute('compare',dict(question='검산',approved=True))
        self.assertEqual(self.f.owned,{'qwen'})

    def test_classify_and_use_measured_override(self):
        for q,k in [('코드 수정','qwen'),('검산','mistral'),('짧은 요약','glimmer')]:
            self.assertEqual(self.d.dispatch('recommend',dict(question=q))['model'],k)
        items=[dict(model=m,kind='code',match=m=='glimmer') for m in review_run.NAMES for _ in range(6)]
        self.assertEqual(review_run.recommend('코드',records=items)['model'],'glimmer')
        self.assertEqual(review_run.recommend('코드',dict(code='mistral'),items)['model'],'mistral')

    def test_evaluation_resume_at_seven_without_gold_or_cross_contamination(self):
        questions=[]
        def fake(name,messages,*a,**kw):
            text=messages[-1]['content']
            self.assertNotIn('비밀정답',text)
            questions.append(text)
            if len(questions)==7:
                self.d.cancel.set()
            return dict(text='모의')
        self.f.hosts.chat.side_effect=fake
        req=dict(cases=[dict(question=f'질문-{i}',answer='비밀정답') for i in range(10)],model='qwen',effort='high',resume=True)
        with self.assertRaises(InterruptedError):
            self.d.evaluate(req)
        self.d.cancel.clear()
        rows=json.loads(self.d.evaluate(req)['text'])
        self.assertEqual(len(rows),10)
        self.assertEqual(len(questions),11)
        self.assertEqual(questions[6],questions[7])
        self.assertFalse(self.d.db.summary()['threads'])
        self.d.evaluate(req)
        self.assertEqual(len(questions),11)

    def test_d2_docs_path_uses_tools_not_model_only(self):
        case=next(r for r in map(json.loads,(Path(__file__).parents[1]/'examples/check-ko.jsonl').read_text('utf-8-sig').splitlines()) if r['qa_id']=='d2')
        for path in ('model','docs','agent'):
            result=self.d.evaluate(dict(model='qwen',effort='high',cases=[case],pathway=path))
            row=json.loads(result['text'])[0]
            self.assertEqual(bool(row['evidence']),path!='model')
            if path!='model':
                self.assertIn('합계 25',row['evidence'][0]['excerpt'])
        self.assertFalse(self.d.db.summary()['threads'])

    def test_large_file_includes_line_definition_tail_and_exact_snapshot(self):
        data='import json\n'+'pass\n'*6000+'def boundary():\n    return 110\n'+'# comment\n'*4000+'return 87\n'
        snippet=source_context.excerpt(data,'main.py:6003 boundary 확인',8000)
        self.assertLessEqual(len(snippet),8000)
        for item in ['import json','def boundary','return 110','return 87']:
            self.assertIn(item,snippet)
        self.assertEqual(source_context.related_tests({'src/main.py','tests/test_main.py'},['src/main.py']),['tests/test_main.py'])

    def test_hardware_profiles_require_production_marker_and_model_valid_effort(self):
        file=self.d.db.path.parent/'tuned-profiles.json'
        self.d.hardware_id='a'*64
        for mock,effort,device,expected in [(True,'low','a','high'),(False,'max','a','high'),
                                             (False,'low','b','high'),(False,'low','a','low')]:
            file.write_text(json.dumps(dict(schema=1,mock=mock,hardware=device*64,profiles={'qwen':{'effort':effort}})))
            self.assertEqual(self.d.model_profiles()['qwen']['default'],expected)
        self.d.hardware_id=None
        self.assertEqual(self.d.model_profiles()['qwen']['default'],'high')

    def test_starting_thread_failure_restores_previous_result_and_allows_retry(self):
        old=self.d.job={'id':'old','active':False,'result':{'text':'완료'}}
        event=self.d.cancel
        self.d.parts=['이전 답변']
        with patch.object(threading.Thread,'start',side_effect=RuntimeError('시작 실패')):
            with self.assertRaises(RuntimeError):
                self.d.submit('chat',dict(question='첫 시도',model='qwen'))
        self.assertIs(self.d.job,old)
        self.assertIs(self.d.cancel,event)
        self.assertEqual(self.d.parts,['이전 답변'])
        self.f.finish_job(self.d.submit('chat',dict(question='다시 시도',model='qwen')))

    def test_temporary_only_the_requester_can_read_once_and_no_history(self):
        import time
        self.d.dispatch('memory_save',dict(text='항상 적용할 선호',pinned=True))
        before=self.d.db.summary()
        task=self.d.dispatch('temporary',dict(question='한 번만 질문합니다.',model='qwen'))
        for _ in range(200):
            state=self.d.dispatch('job',{})
            self.assertNotIn('id',state)
            self.assertNotIn('result',state)
            if not state.get('active'):
                break
            time.sleep(.01)
        result=self.d.dispatch('job',task)
        self.assertEqual(result['result']['text'],'울산')
        self.assertFalse(self.d.dispatch('job',task))
        self.assertEqual(self.d.db.summary(),before)
        self.assertEqual(self.f.calls[-1][1],[{'role':'user','content':'한 번만 질문합니다.'}])
        with self.assertRaises(ValueError):
            self.d.execute('temporary',dict(model='qwen',question='질문',ids=[1]))
        self.f.owned.clear()
        self.f.external.add('qwen')
        with self.assertRaises(ValueError):
            self.d.execute('temporary',dict(model='qwen',question='외부 금지'))

    def test_memory_source_trace_deleted_citation_cannot_be_reopened(self):
        self.d.dispatch('memory_save',dict(text='유압 펌프는 필터를 확인',pinned=False))
        self.d.dispatch('memory_save',dict(text='일정은 무조건 수요일',pinned=False))
        pk=self.d.db.save('점검','유압 펌프의 필터를 모두 확인한다.')['id']
        r=self.d.execute('chat',dict(question='유압 펌프 필터',model='qwen',ids=[pk],mode='docs'))
        details=self.d.db.history(r['thread'])[-1]['details']
        self.assertEqual(len(details['memories']),1)
        location=details['locations'][0]
        self.assertIn('유압',self.d.dispatch('citation',dict(location=location))['quote'])
        self.d.db.delete('materials',pk)
        with self.assertRaises(ValueError):
            self.d.dispatch('citation',dict(location=location))
