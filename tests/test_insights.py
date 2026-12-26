"""개인 자료, 외부 통신과 음성 실행기 없이 확인하는 개발판 동작."""
from __future__ import annotations
import base64
import io
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

import desk_insights
from integrations import Integrations
import test_desk
import web_voice


def silent_audio():
    output=io.BytesIO()
    with wave.open(output,'wb') as wav:
        wav.setparams((1,2,8000,0,'NONE','PCM'))
        wav.writeframes(bytes(16000))
    return output.getvalue()


def turn(desk, *, answer='검토 결과', source='https://example.org/notice', question='배송비는?'):
    info=dict(references=[dict(title='배송 규정',url=source,excerpt='울산 지역의 기본 배송비는 3000원입니다.')])
    record=desk.db.commit_turn(0,'qwen',question,[],{'text':answer},0.2,info)
    row=desk.db.history(record['thread'])[-1]
    return dict(thread=row['thread'],turn=row['id'],reference=0,url=source,approved=True)


class InsightTests(unittest.TestCase):
    def setUp(self):
        self.f=test_desk.DeskTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.d=self.f.desk
        self.f.owned.add('qwen')

    def test_requires_confirmation_and_bound_link(self):
        req=turn(self.d)
        with patch('web_tools.read') as reader:
            for values in [dict(approved=False),dict(approved=1),dict(reference=-1),dict(reference=True),
                           dict(url='https://example.org/new'),dict(thread=0),dict(turn=99)]:
                with self.subTest(values=values),self.assertRaises(ValueError):
                    self.d.execute('verify_reference',{**req,**values})
            self.d.db.delete('threads',req['thread'])
            with self.assertRaises(ValueError):
                self.d.execute('verify_reference',req)
            reader.assert_not_called()

    def test_only_stored_url_reaches_reader(self):
        req=turn(self.d,question='로컬에서만 볼 비공개 질문')
        with patch('web_tools.read',return_value=dict(url=req['url'],title='규정',text='울산 지역의 기본 배송비는 4000원입니다.')) as reader:
            value=self.d.execute('verify_reference',req)
            reader.assert_called_once_with(req['url'],'crawl4ai',self.d.integrations.root,self.d.cancel)
            self.assertEqual(value['comparison']['status'],'different')
            self.assertEqual(value['comparison']['reason'],'numbers')
            self.assertNotIn('비공개',str(value))
        self.assertEqual(len(self.d.db.history(req['thread'])),1)

    def test_handoff_tracks_only_user_and_never_calls_model(self):
        first=turn(self.d,question='장비 수량 확정 10개',answer='수량 확정 900개')
        self.d.db.commit_turn(first['thread'],'qwen','정정 12개',[],{'text':'검토'},.1,{'summary':'정리'})
        result=self.d.dispatch('handoff',first)
        self.assertEqual([d['text'] for d in result['decisions']],['장비 수량 확정 10개','정정 12개'])
        self.assertEqual([d['since_summary'] for d in result['decisions']],[False,True])
        self.assertEqual(result['decisions'][0]['turn_id'],first['turn'])
        self.f.hosts.chat.assert_not_called()

    def test_cache_metadata_and_token_discrepancy(self):
        def reply(*a,**kw):
            emit=kw['on_event']
            for ev in ({'cache_restore_ms':0,'cache_miss':'prefix_changed','prefill_ratio':1.0},
                       {'phase':'reasoning'},{'delta':'확인'}):
                emit(ev)
            return {'text':'확인','prompt_tokens':32,'completion_tokens':2}
        self.f.hosts.chat.side_effect=reply
        with patch('capacity.count',return_value=dict(input_tokens=30,remaining_tokens=10000,source='test')) as count:
            result=self.d.execute('chat',dict(question='질문',model='qwen'))
            self.assertIs(count.call_args.kwargs['glimmer'],self.d.glimmer)
        trace=self.d.db.history(result['thread'])[-1]['details']['trace']
        self.assertEqual(trace['input_difference'],2)
        self.assertEqual(trace['cache'],dict(restore_ms=0,miss='prefix_changed'))
        stamps=trace['checkpoints_ms']
        self.assertLessEqual(stamps['prefill_complete'],stamps['first_text'])
        self.assertLessEqual(stamps['first_text'],stamps['complete'])

    def test_absent_metrics_and_invalid_events_are_not_estimates(self):
        trace=desk_insights.ResponseTrace(time.monotonic())
        for bad in (False,'100',float('nan'),-1,None,[]):
            trace.observe({'cache_restore_ms':bad,'cache_miss':bad,'prefill_ratio':bad})
        summary=trace.result({})
        self.assertFalse(summary['cache'])
        self.assertIsNone(summary['input_difference'])
        self.assertNotIn('prefill_complete',summary['checkpoints_ms'])

    def test_voice_off_by_default_and_session_bound(self):
        req=dict(model='qwen',question='질문')
        with patch.object(Integrations,'speak_sentences') as fake:
            task=self.d.dispatch('chat',req)
            self.f.finish_job(task)
            fake.assert_not_called()
            self.assertNotIn('voice_key',task)
        self.assertIsNone(self.d.voice)
        with self.assertRaises(ValueError):
            self.d.dispatch('voice',dict(id=task['id'],key='none'))

    def test_voice_starts_during_stream_and_is_omitted_from_history(self):
        began,release=threading.Event(),threading.Event()
        audio='data:audio/wav;base64,'+base64.b64encode(silent_audio()).decode()
        def reply(*a,**kw):
            kw['on_event'](dict(delta='먼저 보이는 문장입니다. '))
            began.set()
            if not release.wait(6):
                raise TimeoutError()
            return {'text':'먼저 보이는 문장입니다. '}
        self.f.hosts.chat.side_effect=reply
        def speak(instance,req,prefs,*args):
            self.assertTrue(instance.piper_offline)
            self.assertEqual(req['text'],'먼저 보이는 문장입니다.')
            return {'audio':audio}
        with patch.object(Integrations,'run',new=speak):
            task=self.d.dispatch('chat',dict(model='qwen',question='본문',read_aloud=True))
            try:
                self.assertTrue(began.wait(3))
                poll=dict(id=task['id'],key=task['voice_key'])
                with self.assertRaises(ValueError):
                    self.d.dispatch('voice',{**poll,'key':'잘못된 키'})
                self.assertNotIn('voice_key',self.d.dispatch('job',{}))
                for _ in range(200):
                    packet=self.d.dispatch('voice',poll)
                    if packet['audio']:
                        break
                    time.sleep(.005)
                self.assertEqual(packet['audio'],audio)
                self.assertTrue(self.d.dispatch('job',{})['active'])
                self.assertTrue(self.d.dispatch('voice',{**poll,'stop':True})['done'])
            finally:
                release.set()
            final=self.f.finish_job(task)
            self.assertNotIn('audio/wav',str(self.d.db.history(final['result']['thread'])))
        self.assertIsNone(self.d.voice)

    def test_cancelled_audio_cannot_reach_next_job(self):
        voice=web_voice.WebVoice('x',self.d.integrations.root,self.d.prefs)
        voice.feed('들려주지 않을 문장. ')
        voice.stop()
        self.assertTrue(voice.cancel.is_set())
        self.assertIsNone(voice.take()['audio'])

    def test_whisper_does_not_accept_modified_source(self):
        with tempfile.TemporaryDirectory() as folder:
            src=Path(folder)/'테스트.wav'
            model=Path(folder)/'모델.bin'
            src.write_bytes(silent_audio())
            model.write_bytes(b'test')
            def replace(*a):
                src.write_bytes(b'changed')
                return 'WHISPER1\n{"count":1,"segments":[{"start_ms":0,"end_ms":100,"text":"문장"}]}'
            with patch.object(self.d.integrations,'_worker',side_effect=replace),self.assertRaisesRegex(ValueError,'바뀌'):
                self.d.integrations.run(dict(action='whisper',path=str(src),playback_metadata=True),dict(whisper=str(model)),[])


if __name__=='__main__':
    unittest.main()
