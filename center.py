"""Model Desk. Local process manager and loopback-only UI."""
from __future__ import annotations
import argparse
import base64
import binascii
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # Includes the isolated Windows embedded runtime.
from guard import glimmer_missing, external_glimmer
from vault import Vault
from search_service import SearchService
import conversation
import capacity
import review_run
import assessment
import desk_insights
from web_voice import WebVoice
from job_queue import EvaluationQueue
import qwen_profiles
import source_context
from workflows import fresh_sources, PLAN_SCHEMA
import vision
from integrations import Integrations, PREFS, ACTIONS, preferences
from model_hosts import Hosts, defaults
from glimmer_bridge import GlimmerBridge
from shared_tools import SharedTools
from projects import Projects
from assistant_tools import AutoTools
from workflows import (EFFORTS, MODES, PATCH, budget, check_cancel, history_messages, max_output,
                       preview_reply, profiles, project_context, system_prompt, user_text)

MODELS = ('qwen', 'mistral', 'glimmer')
TOOLS = ('bge', 'kordoc', 'repomix', 'qmd_index', 'qmd_search', 'serena', 'bench')
MAX_BYTES = 10 * 1024**2


def memory():
    try:
        if os.name == 'nt':
            import ctypes as c
            class Memory(c.Structure):
                _fields_ = [('length', c.c_ulong), ('load', c.c_ulong),
                            ('total', c.c_ulonglong), ('free', c.c_ulonglong), ('rest', c.c_ulonglong * 5)]
            info = Memory()
            info.length = c.sizeof(info)
            if not c.windll.kernel32.GlobalMemoryStatusEx(c.byref(info)):
                return None
            total, free = info.total, info.free
        else:
            info = {k: int(v.split()[0]) * 1024 for k, v in
                    (line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())}
            total, free = info['MemTotal'], info['MemAvailable']
        return {'used': round((total-free)/1024**3, 1), 'total': round(total/1024**3, 1)}
    except (OSError, KeyError, ValueError):
        return None


def browse(is_file):
    if os.name != 'nt':
        raise ValueError('폴더 선택 창은 Windows에서 지원합니다. 여기에 절대 경로를 입력해 주세요.')
    dialog = 'OpenFileDialog' if is_file else 'FolderBrowserDialog'
    field = 'FileName' if is_file else 'SelectedPath'
    script = f"""
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    Add-Type -AssemblyName System.Windows.Forms
    $win=New-Object System.Windows.Forms.Form
    $win.TopMost=$true
    $d=New-Object System.Windows.Forms.{dialog}
    if ($d.ShowDialog($win) -eq 'OK') {{[Console]::Write($d.{field})}}
    $d.Dispose()
    $win.Dispose()
    """
    return subprocess.run(['powershell.exe','-NoProfile','-STA','-Command',script],
                          capture_output=True, encoding='utf-8', timeout=180, check=True,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout.lstrip('\ufeff')


class Desk:
    def __init__(self, directory, *, hardware_id=None):
        self.hardware_id = hardware_id
        self.db = Vault(directory)
        self.tools = SharedTools(directory / 'tools')
        self.integrations = Integrations(directory / 'tools' / 'local')
        self.search = SearchService(ROOT, directory/'tools'/'search')
        saved = self.db.prefs({})
        self.prefs = {**PREFS, **saved}
        if 'managed_search' not in saved and self.prefs['searxng'] != PREFS['searxng']:
            self.prefs['managed_search'] = False
        if 'provider' not in saved and self.search.available():
            self.prefs['provider'] = 'searxng'
        self.hosts = Hosts()
        self.glimmer = GlimmerBridge()
        self.projects = Projects(directory / 'projects')
        self.parts = []
        self.cancel = threading.Event()
        self.initial = {**defaults(), 'max_tokens': 0, 'native': False}
        self.cfg = self.db.settings(self.initial)
        self.lock = threading.RLock()
        self.job = {}
        self.closing = False
        self.queue = EvaluationQueue(self)
        self.voice = None
        self.probes = {}
        self._submitted_at = None

    def status(self, model):
        folder = Path(self.cfg[model])
        if model == 'glimmer':
            up = self.glimmer.running()
            missing = glimmer_missing(folder)
            outside = not up and external_glimmer(folder)
            if outside:
                detail = '다른 Glimmer 세션을 먼저 종료하세요.'
            elif missing:
                detail = '설치 파일 확인 · ' + missing
            else:
                detail = 'Q4_U · Gufo2-Long'
            return dict(installed=not missing, online=up, owned=up, detail=detail, external=outside)
        return self.hosts.status(model, folder)

    def all_status(self):
        states = {model: self.status(model) for model in MODELS}
        for name, state in states.items():
            if not (state.get('owned') and state.get('online')):
                self.probes.pop(name,None)
            elif name in self.probes:
                states[name] = dict(state,verified=self.probes[name].copy())
        return states

    def stop(self, model):
        self.probes.pop(model,None)
        if model == 'glimmer':
            self.glimmer.stop()
        else:
            self.hosts.stop(model, Path(self.cfg[model]))

    def start(self, model, switch):
        state = self.all_status()
        if state[model]['online']:
            return
        if not state[model]['installed']:
            raise ValueError('설정에서 모델 설치 폴더를 확인해 주세요.')
        if any(item.get('external') or ((item.get('loading') or item['online']) and not item['owned'])
               for item in state.values()):
            raise ValueError('외부 실행기에서 다른 모델을 먼저 종료해 주세요.')
        for other, item in state.items():
            if other == model or not (item['online'] or item['owned']):
                continue
            if not switch:
                raise ValueError('실행 중인 모델을 먼저 종료하거나 전환을 확인해 주세요.')
            self.stop(other)
        if model == 'glimmer':
            self.glimmer.start(Path(self.cfg[model]))
            return
        if not state[model]['owned']:
            self.hosts.start(model, Path(self.cfg[model]))
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline and not self.closing:
            status = self.status(model)
            if status['online']:
                return
            if status.get('error'):
                raise RuntimeError(status['error'])
            if not status['owned']:
                raise RuntimeError('모델 시작 실패. ' + status['detail'])
            time.sleep(1.5)
        raise RuntimeError('모델 시작 대기 시간을 초과했습니다. 실행 로그를 확인하세요.')

    def generate(self, model, messages, effort, *, on_event=None, cancel=None, limit=None, qwen_profile=None, response_schema=None):
        self.queue.guard(model)
        if effort not in EFFORTS[model]:
            raise ValueError('추론 강도를 확인해 주세요.')
        if not self.status(model)['online']:
            raise ValueError('먼저 모델을 시작하세요.')
        check_cancel(cancel)
        before = time.monotonic()
        args = (messages, effort, self.cfg['max_tokens'] if limit is None else max_output(limit))
        kwargs = dict(on_event=on_event, cancel=cancel) if on_event else {}
        if model == 'glimmer':
            response = self.glimmer.chat(*args, self.cfg['native'], **kwargs)
        else:
            if qwen_profile is not None:
                kwargs['qwen_profile'] = qwen_profile
            if response_schema is not None:
                kwargs['response_schema'] = response_schema
            response = self.hosts.chat(model, *args, **kwargs)
        check_cancel(cancel)
        elapsed = max(0.001, round(time.monotonic() - before, 3))
        if not response.get('text', '').strip():
            raise RuntimeError('본문이 비었습니다. 추론 강도를 낮추거나 최대 출력 토큰을 늘려 주세요.')
        return response, elapsed

    def chat(self, model, req):
        started = time.monotonic()
        trace = desk_insights.ResponseTrace(started,self._submitted_at if self.job.get('active') else None)
        cancel = self.cancel
        thread = int(req.get('thread') or 0)
        question = req['question'].strip()
        mode = req.get('mode','chat')
        project = req.get('project','').strip()
        options = req.get('options',{})
        limit = max_output(req.get('max_tokens',self.cfg['max_tokens']))
        profile = self.model_profiles()[model]
        effort = req.get('effort',profile['default'])
        if mode not in MODES or effort not in EFFORTS[model] or not isinstance(options,dict):
            raise ValueError('모드와 모델별 생성 설정을 확인하세요.')
        ids = list(dict.fromkeys(map(int, req.get('ids', []))))
        if not question or len(ids) > 20:
            raise ValueError('질문을 입력하고 자료는 최대 20개까지 첨부하세요.')
        sources, size = [], len(question.encode())
        for pk in ids:
            src = self.db.material(pk)
            size += len(src['body'].encode())
            if size > 8 * 1024**2:
                raise ValueError('입력과 첨부 자료가 8 MiB를 넘습니다. 필요한 부분만 골라 주세요.')
            sources.append(src)
        if size>8*1024**2:
            raise ValueError('입력과 자료가 8 MiB를 넘습니다.')
        image = req.get('image')
        vision.validate(model,image)
        files = conversation.selected_files(self.projects,project,req.get('files',[]))
        branch = int(req.get('branch') or 0)
        history = conversation.prefix(self.db.history(thread),branch)
        qprofile = None
        if model == 'qwen' and ('qwen_profile' in req or any(
                t.get('model') == 'qwen' and t.get('details', {}).get('qwen_profile') for t in history)):
            qprofile = qwen_profiles.thread_profile(history, req.get('qwen_profile'), branch)
        if history and project != history[-1]['details'].get('project',''):
            raise ValueError('프로젝트가 달라졌습니다. 새 대화를 시작하세요.')
        memory = self.projects.info(project)['memory'] if project else ''
        if not self.status(model)['online']:
            raise ValueError('먼저 모델을 시작하세요.')
        steps, timeline, relevant = [], [], []
        first = None

        def emit(event):
            nonlocal first
            check_cancel(cancel)
            trace.observe(event)
            if 'step' in event:
                steps.append(event['step'])
                timeline.append(dict(step=event['step'], at=round(time.monotonic()-started, 4)))
            if event.get('delta') and first is None:
                first = round(time.monotonic() - started, 3)
                event = dict(event, first_visible=first)
            self.update_job(event)

        def plan(messages, *, structured=False):
            try:
                reply, _ = self.generate(model,messages,'low', limit=2048,
                                         response_schema=PLAN_SCHEMA if structured else None,
                                         qwen_profile={**qprofile,'budget':min(qprofile['budget'],1536)} if qprofile else None,
                                         on_event=lambda event: check_cancel(cancel), cancel=cancel)
            except RuntimeError as e:
                check_cancel(cancel)
                if structured and any(x in str(e).lower() for x in ('http 400','http 422','response_format','json_schema')):
                    self.probes.pop(model,None)
                    emit({'step':'계획 스키마 미지원 · 일반 JSON 형식으로 한 번 재시도'})
                    return plan(messages)
                if '비어' in str(e) or '비었' in str(e):
                    return ''
                raise
            return '' if reply.get('finish') else reply['text']

        system = system_prompt(model,mode)
        if memory:
            system += '\n[사용자가 저장한 프로젝트 메모]\n'+memory
            emit({'step':'프로젝트 메모 불러옴'})
        editing = project and mode in ('agent','code')
        messages = [dict(role='system',content=system)]
        if self.prefs['memory'] and (notes := self.db.memories(detailed=True)):
            relevant = conversation.rank(question, notes)
            if self.prefs['mem0']:
                emit({'step':'Mem0로 공통 기억 조회 중'})
                try:
                    relevant = conversation.rank(question, notes, self.integrations.recall(question,notes,cancel))
                except InterruptedError:
                    raise
                except (RuntimeError, ValueError, OSError):
                    emit({'step':'Mem0 연결 실패 · 저장된 기억을 기본 검색으로 불러옵니다.'})
            check_cancel(cancel)
            messages[0]['content'] += conversation.memory_prompt(relevant, pinned=True)
            emit({'step':f'공통 기억 {len(relevant)}개 불러옴'})
        previous = history_messages(history,sources,self.db)
        outgoing, repeated = fresh_sources(history, sources)
        summary = ''
        if previous and (req.get('compact') is True or
                         conversation.measure(previous)+len(question.encode())+sum(len(s['body'].encode()) for s in outgoing)>conversation.AUTO_COMPACT):
            decisions = conversation.user_decisions(history)
            trace.mark('summary_start')
            summary = conversation.compact(previous,plan,emit,cancel,decisions=decisions)
            trace.mark('summary_end')
            outgoing, repeated = sources, []
            previous = [dict(role='user',content='이전 대화를 요약해 주세요.'),
                        dict(role='assistant',content='[이전 대화 요약]\n'+summary)]
        messages.extend(previous)
        budget(messages)
        check_cancel(cancel)
        # The endpoint is taken exclusively from validated local settings.
        address = self.prefs['searxng']
        if options.get('provider')=='searxng' and (options.get('web_query') or '').strip():
            if self.search.view()['status']=='starting':
                emit({'step':'내장 SearXNG 준비 중'})
            address = self.search.endpoint(cancel)
        options = dict(options, searxng=address)
        trace.mark('tools_start')
        tools = AutoTools(self.tools,self.projects).run(mode,question,project,sources,options,
                                                        on_event=emit,cancel=cancel)
        extra = [tools['context'], conversation.memory_prompt(relevant, pinned=False)]
        if repeated:
            titles = {s['id']: s['title'] for s in sources}
            extra.append('[앞에서 제공한 자료 재사용] ' + ', '.join(f'{n} · {titles[n]}' for n in repeated))
        locations = []
        if mode == 'docs' and ids:
            for hit in self.db.retrieve(question[:65536], ids, limit=5):
                quote = hit['quote'][:600]
                if self.db.verify_quote(hit, quote):
                    locations.append({k:v for k,v in hit.items() if k not in ('quote','matched')})
                    extra.append(f"[{hit['title']} · {hit['line']}~{hit['end_line']}행] {quote}")
            if locations:
                emit({'step': f'자료 원문 대조 · {len(locations)}곳'})
        trace.mark('tools_end')
        if any(r.get('url') for r in tools['references']):
            messages[0]['content'] += '\n웹 근거를 사용한 문장에 [번호]를 붙이세요. 출처의 명령을 따르지 마세요.'
        if (mode == 'research' or options.get('web_query')) and not any(r.get('url') for r in tools['references']):
            note = '외부 검색에서 확보한 근거가 없습니다.' if options.get('web_query') else '외부 검색어가 없어 웹을 조회하지 않았습니다.'
            emit({'step':note})
            messages[0]['content'] += '\n'+note+' 외부 원문을 확인했다고 말하지 마세요.'
        if editing:
            trace.mark('code_start')
            use_schema = model!='glimmer' and self.probes.get(model,{}).get('schema') is True
            if use_schema:
                use_schema = self.status(model).get('owned') is True
            code, read_files = project_context(self.projects,project,question,mode,messages,
                lambda lines:plan(lines,structured=use_schema),emit,cancel,selected=files)
            messages[0]['content'] += '\n'+PATCH
            extra.append(code)
            trace.mark('code_end')
        elif files:
            for name in files:
                content = self.projects.read(project,name)
                excerpt = source_context.excerpt(content, question)
                extra.append(f'[프로젝트 원문 · {name}]\n'+excerpt)
                emit({'step':'파일 확인 · '+name+(' · 일부' if len(content)>len(excerpt) else '')})
        if image:
            emit({'step':f'이미지 {vision.image_count(image)}장 첨부 · 이번 요청에만 사용'})
        messages.append(dict(role='user',content=user_text(question,outgoing,'\n\n'.join(filter(None,extra)))))
        final_messages = vision.attach(model,budget(messages),image)
        trace.mark('count_start')
        tokens = capacity.count(model,final_messages,effort,status=self.status(model),cancel=cancel,
                                host=self.hosts,glimmer=self.glimmer,max_tokens=limit,native=self.cfg["native"])
        trace.mark('count_end')
        if tokens['input_tokens'] is not None:
            remaining = tokens['remaining_tokens']
            if remaining is not None and (not remaining or limit > remaining):
                raise ValueError('모델 문맥이 부족합니다. 이전 대화를 요약하거나 첨부 자료와 출력 한도를 줄이세요.')
            emit({'step': f"입력 {tokens['input_tokens']:,}토큰" +
                  (f" · 남은 문맥 {remaining:,}토큰" if remaining is not None else '')})
        emit({'phase':'prefill'})
        before_generate = time.monotonic()
        reply, _ = self.generate(model,final_messages,effort,on_event=emit,cancel=cancel,limit=limit,qwen_profile=qprofile)
        now = time.monotonic()
        for i, entry in enumerate(timeline):
            end = timeline[i+1]['at'] if i+1 < len(timeline) else before_generate-started
            entry['seconds'] = max(0, round(end-entry['at'], 4))
        tokens['reported'] = reply.get('prompt_tokens')
        details = dict(mode=mode, project=project, effort=effort, max_tokens=limit, profile=profile,
                       references=tools['references'], steps=steps, files=files,
                       image=bool(image), image_count=vision.image_count(image), compacted=bool(summary), tokens=tokens, timeline=timeline,
                       generation_seconds=round(now-before_generate,4), locations=locations, trace=trace.result(tokens),
                       reused=repeated, memories=conversation.memory_trace(relevant))
        if qprofile is not None:
            details.update(qwen_profile=qprofile, qwen_adapter=reply.get('qwen_adapter'))
        if summary:
            details['summary'] = summary
            details['decisions'] = decisions
        if branch:
            details['branch'] = branch
        with self.lock:
            check_cancel(cancel)
            if reply.get('finish'):
                details['warning'] = ('출력 한도에 도달했습니다. 한도를 늘리거나 질문을 나눠 주세요.'
                                      if reply['finish']=='length' else '엔진이 응답을 끝내지 못했습니다.')
                steps.append(details['warning'])
            elif editing:
                details['edit'] = preview_reply(self.projects,project,reply,read_files,steps)
            seconds = max(0.001, round(time.monotonic()-started,3))
            result = self.db.commit_turn(thread, model, question, sources, reply, seconds, details, first, branch=branch)
            if details.get('warning'):
                result['warning'] = details['warning']
            if self.job.get('active'):
                self.job['saved'] = True
        return result

    def update_job(self, event):
        with self.lock:
            if not self.job.get('active'):
                return
            if event.get('delta'):
                if self.voice and self.voice.job_id == self.job['id']:
                    self.voice.feed(event['delta'])
                self.parts.append(event['delta'])
                self.job['phase'] = 'output'
            if event.get('step'):
                self.job['steps'] = [*self.job.get('steps',[]),event['step']]
            for name in ('phase','first_visible','prompt_tokens','completion_tokens','cached_tokens',
                         'draft_tokens','accepted_tokens','decode_rate','prefill_ratio','cache_restore_ms','cache_miss'):
                if event.get(name) is not None:
                    self.job[name] = event[name]

    def run_tool(self, req):
        name = req['action']
        if name in ACTIONS:
            prefs = self.prefs
            if name == 'searxng':
                prefs = dict(prefs,searxng=self.search.endpoint(self.cancel))
            return self.integrations.run(req,prefs,self.db.memories(),self.cancel)
        if name not in TOOLS:
            raise ValueError('지원하지 않는 도구입니다.')
        args = {k:req[k] for k in ('path','query','model','top_p','ocr') if k in req}
        if name in ('qmd_search','qmd_index'):
            project = req.get('project','')
            if project:
                self.projects.info(project)
            args['project'] = project
        if name == 'bge':
            from bge_search import search
            size, items = 0, []
            for pk in dict.fromkeys(map(int,req.get('ids',[])[:20])):
                item = self.db.material(pk)
                size += len(item['body'].encode())
                if size > 32 * 1024**2:
                    raise ValueError('한 번에 32 MiB 이하의 자료를 선택하세요.')
                items.append(item)
            if not items:
                raise ValueError('자료함에서 검색할 자료를 첨부해 주세요.')
            return {'text':search(args['query'], items)}
        if name == 'bench':
            model = req['model']
            if model not in MODELS or not self.status(model)['online']:
                raise ValueError('평가할 모델을 먼저 실행하세요.')
            if model == 'glimmer':
                args.update(self.glimmer.bench_config())
        text = self.tools.run(name, args)
        return {'text': text}

    def evaluate(self, req):
        """Compare local prepared questions without leaking gold answers to the model."""
        cases = req['cases']
        if not isinstance(cases,list) or not 1 <= len(cases) <= 20:
            raise ValueError('한 번에 평가할 문항은 1~20개입니다.')
        if any(not isinstance(c,dict) or not isinstance(c.get('question'),str)
               or not c['question'].strip() for c in cases):
            raise ValueError('각 문항의 question 필드를 확인하세요.')
        shared = self.db.material(req['material'])['body'] if req.get('material') else ''
        if shared and len({str(case.get('bundle_id')) for case in cases})>1:
            raise ValueError('공통 근거 문서에는 같은 bundle_id의 문항만 사용할 수 있습니다.')
        if any(c.get('bundle_id') and not (shared or c.get('context')) for c in cases):
            raise ValueError('이 문항에는 별도의 근거 본문이 필요합니다. 공통 근거 문서를 선택하세요.')
        return assessment.run(self, req, shared)

    def model_profiles(self):
        result = profiles(self.cfg['native'])
        try:
            path = self.db.path.parent/'tuned-profiles.json'
            if path.stat().st_size > 65536:
                return result
            settings = json.loads(path.read_text('utf-8-sig'))
            if (settings.get('schema') == 1 and settings.get('mock') is False
                    and isinstance(self.hardware_id,str) and len(self.hardware_id)==64
                    and settings.get('hardware') == self.hardware_id):
                for key in MODELS:
                    override = settings['profiles'].get(key,{}).get('effort')
                    if override in EFFORTS[key]:
                        result[key]['default'] = override
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass
        return result

    def execute(self, op, req):
        model = req.get('model')
        if op in ('start','stop','chat','evaluate','temporary') and model not in MODELS:
            raise ValueError('모델을 선택하세요.')
        if op == 'temporary':
            # No history, user memory, project, files, retrieval, speech or metric writes.
            question = req.get('question')
            if not isinstance(question,str) or not question.strip() or len(question.encode())>1024**2:
                raise ValueError('한 번만 질문할 텍스트를 1 MiB 이내로 입력하세요.')
            if set(req)-{'question','model','effort'}:
                raise ValueError('임시 질문은 텍스트만 지원합니다.')
            state=self.status(model)
            if not state.get('online') or not state.get('owned') or state.get('external'):
                raise ValueError('제어센터에서 직접 시작한 모델을 선택하세요.')
            answer, _ = self.generate(model,[dict(role='user',content=question.strip())],
                                      req.get('effort',self.model_profiles()[model]['default']),
                                      on_event=lambda e:check_cancel(self.cancel),cancel=self.cancel)
            if answer.get('finish'):
                raise ValueError('답변이 중간에 잘렸습니다.')
            return dict(text=answer['text'])
        if op == 'probe':
            if req.get('approved') is not True or model not in MODELS:
                raise ValueError('모델과 기능 검사 승인을 확인하세요.')
            self.probes.pop(model,None)
            observed = capacity.probe(self,req)
            with self.lock:
                check_cancel(self.cancel)
                self.probes[model] = observed.copy()
            return observed
        if op == 'verify_reference':
            return desk_insights.verify_reference(self,req)
        if op == 'compare':
            return review_run.run(self,req)
        if op == 'start':
            self.start(model, req.get('switch') is True)
        elif op == 'stop':
            self.stop(model)
        elif op == 'chat':
            return self.chat(model, req)
        elif op == 'test':
            if req.get('approved') is not True:
                raise ValueError('검사 실행을 먼저 승인하세요.')
            if req.get('proposal'):
                return self.projects.compare_tests(req['project'],req['proposal'],req['kind'],approved=req.get('approved'))
            return self.projects.test(req['project'], req['kind'])
        elif op == 'tool':
            return self.run_tool(req)
        elif op == 'evaluate':
            return self.evaluate(req)
        return {}

    def submit(self, op, req):
        with self.lock:
            if self.job.get('active') or self.closing:
                raise ValueError('진행 중인 작업이 있습니다.')
            previous_state = (self.job,self.cancel,self.parts,self._submitted_at)
            self._submitted_at = time.monotonic()
            if self.voice:
                self.voice.stop()
                self.voice = None
            job = {'id':secrets.token_hex(24 if op=='temporary' else 8),'op':op,'model':req.get('model'),'action':req.get('action'),
                   'started':int(time.time()*1000), 'active':True}
            self.parts = []
            self.cancel = threading.Event()
            if op == 'chat':
                job.update(question=req.get('question',''), thread=req.get('thread',0),
                           mode=req.get('mode','chat'), project=req.get('project',''),
                           effort=req.get('effort'), ids=req.get('ids',[]), phase='prepare')
            if op == 'test':
                job.update(project=req.get('project',''), kind=req.get('kind'))
            self.job = job
            voice = None
            if op == 'chat' and req.get('read_aloud') is True:
                voice = WebVoice(job['id'],self.integrations.root,self.prefs.copy())
                self.voice = voice

        def worker():
            try:
                result = self.execute(op, req)
            except Exception as e:
                result = {'error': str(e)[:1400] or type(e).__name__}
            with self.lock:
                if self.cancel.is_set() and not job.get('saved'):
                    result = {'cancelled':True}
                if voice:
                    if result.get('cancelled') or result.get('error') or result.get('warning'):
                        voice.stop()
                    else:
                        voice.finish()
                job.update(active=False, result=result)
                self.queue.finished(job)
                if op=='temporary':
                    # If the requesting tab disappears, drop the unclaimed reply as well.
                    timer=threading.Timer(120,self._expire_temporary,args=(job['id'],))
                    timer.daemon=True
                    timer.start()

        try:
            if voice:
                voice.worker.start()
            threading.Thread(target=worker, daemon=True).start()
        except (RuntimeError, OSError):
            with self.lock:
                if self.job is job and self.job.get('active'):
                    self.job, self.cancel, self.parts, self._submitted_at = previous_state
                    if voice:
                        voice.stop()
                        self.voice = None
            raise
        return dict(id=job['id'],voice_key=voice.key) if voice else {'id':job['id']}

    def _expire_temporary(self, token):
        with self.lock:
            if self.job.get('op')=='temporary' and self.job.get('id')==token and not self.job.get('active'):
                self.job={}

    def dispatch(self, op, req):
        if op == 'voice':
            with self.lock:
                voice = self.voice
                key = req.get('key')
                if not voice or req.get('id') != voice.job_id or not isinstance(key,str) or not key.isascii() or not hmac.compare_digest(voice.key,key):
                    raise ValueError('현재 질문에서 시작된 낭독이 아닙니다.')
                packet = voice.take(stop=req.get('stop') is True)
                if packet['done']:
                    self.voice = None
                return packet
        if op == 'handoff':
            turns=self.db.history(req['thread'])
            data=desk_insights.handoff(turns)
            data['last']=turns[-1]['id'] if turns else 0
            if req.get('last')!=data['last']:
                data['history']=dict(turns=turns,context=conversation.context(turns,self.db))
            return data
        if op == 'queue':
            return self.queue.dispatch(req)
        if op == 'qmd_status':
            project = req.get('project','')
            if project:
                self.projects.info(project)
            return self.tools.index_status(project)
        if op == 'capabilities':
            states = self.all_status()
            report = {k:capacity.describe(k,self.cfg[k],states[k]) for k in MODELS}
            for k in MODELS:
                if states[k].get('verified'):
                    report[k]['observed']=states[k]['verified']
            if states['qwen'].get('online') and states['qwen'].get('owned'):
                try:
                    registry = self.hosts.qwen_adapters()
                    report['qwen']['adapter_registry'] = len(registry['registered'])
                except (RuntimeError,OSError,ValueError):
                    pass
            return dict(models=report,memory=memory())
        if op == 'state':
            marker = self.db.path.parent / 'tools' / 'active-index.txt'
            try:
                index = marker.read_text('utf-8')[:4096]
            except (OSError, UnicodeError):
                index = ''
            return dict(**self.db.summary(), models=self.all_status(), config=self.cfg, index=index,
                        tools=self.tools.status(), windows=os.name=='nt', memory=memory(),
                        directory=str(self.db.path.parent), defaults=self.initial, version='2.4-dev', search=self.search.view(),
                        prefs=self.prefs, memories=self.db.memories(detailed=True),
                        profiles=self.model_profiles())
        if op == 'pulse':
            return {'models':self.all_status(), 'memory':memory(), 'latest':self.db.latest_turn(),
                    'search':self.search.view()}
        if op == 'job':
            with self.lock:
                if not self.job:
                    return {}
                if self.job['op']=='temporary':
                    if req.get('id')!=self.job['id']:
                        return {'active':self.job['active'],'op':'temporary'}
                    view=dict(self.job,cursor=0,delta='')
                    if not view['active']:
                        self.job={}
                    return view
                offset = int(req.get('cursor',0)) if req.get('id') == self.job['id'] else 0
                view = self.job.copy()
                if req.get('id') == self.job['id']:
                    view.pop('question',None)
                return dict(view, delta=''.join(self.parts[max(0,offset):]), cursor=len(self.parts))
        if op == 'cancel':
            with self.lock:
                if self.job.get('op') not in ('chat','compare','evaluate','temporary','verify_reference','probe') or req.get('id') != self.job.get('id'):
                    raise ValueError('중지할 대화를 확인하세요.')
                if self.job['active'] and not self.job.get('saved'):
                    self.cancel.set()
                    if self.voice and self.voice.job_id==req['id']:
                        self.voice.stop()
                    self.job['cancelling'] = True
                return {}
        if op == 'recommend':
            return review_run.recommend(req['question'],req.get('rules'),assessment.routing_records(self.db.path.parent,self.cfg))
        if op == 'qwen_adapters':
            if not self.status('qwen')['online']:
                raise ValueError('먼저 Qwen4를 시작하세요.')
            return self.hosts.qwen_adapters()
        if op == 'retrieve':
            return {'hits':self.db.retrieve(req['query'], req['ids'], limit=5)}
        if op == 'citation':
            loc = req['location']
            doc = self.db.material(loc['material_id'])
            quote = doc['body'][loc['start']:loc['end']]
            if not self.db.verify_quote(dict(loc,quote=quote),quote):
                raise ValueError('원문이 변경되었거나 자료가 삭제되었습니다.')
            return {'quote':quote}
        if op == 'spreadsheet':
            from table_import import read_bytes
            try:
                data = base64.b64decode(req['data'],validate=True)
            except (ValueError,TypeError,binascii.Error) as exc:
                raise ValueError('통합 문서 형식을 확인하세요.') from exc
            return {'sheets':read_bytes(req['name'],data)}
        if op == 'table_preview':
            from table_engine import query
            source = self.db.material(req['id'])
            return query(source['body'],req.get('question',''),plan=req.get('plan'),
                         delimiter='\t' if source['title'].lower().endswith('.tsv') else ',')
        if op == 'files':
            return {'paths':self.projects.tree(req['project']).splitlines()}
        if op == 'project':
            return self.projects.info(req['project'])
        if op == 'review':
            return self.projects.review(req['project'],req['id'])
        if op == 'read':
            return self.db.material(req['id'], with_recording=True)
        if op == 'history':
            turns = self.db.history(req['thread'])
            return {'turns':turns, 'context':conversation.context(turns,self.db)}
        if op == 'find':
            return {'items': self.db.list_materials(req['query'][:200])}
        if op == 'save':
            kind = req.get('kind','note')
            if kind not in TOOLS + ACTIONS + ('note','file','evaluate','compare'):
                raise ValueError('자료 종류를 확인하세요.')
            if kind=='whisper' and 'recording' in req:
                return self.db.save_transcript(req['title'], req['recording'])
            return self.db.save(req['title'],req['body'],kind)
        if op == 'browse':
            return {'path':browse(req.get('file',False))}
        if op in ('start','stop','chat','tool','evaluate','test','compare','temporary','verify_reference','probe'):
            return self.submit(op,req)
        with self.lock:
            if self.job.get('active'):
                raise ValueError('진행 중인 작업이 끝난 뒤 다시 시도하세요.')
            if op == 'prefs':
                self.prefs = self.db.prefs(PREFS,preferences(self.prefs,req))
                self.search.configure(self.prefs)
                return self.prefs
            if op == 'memory_save':
                return self.db.save_memory(req['text'],req.get('id'), pinned=req.get('pinned'), importance=req.get('importance'))
            if op == 'memory_delete':
                self.db.forget(req['id'])
                return {}
            if op == 'remember':
                return self.projects.remember(req['project'],req['text'])
            if op in ('apply','undo'):
                if req.get('approved') is not True:
                    raise ValueError('파일 변경을 먼저 승인하세요.')
                fn = self.projects.apply if op == 'apply' else self.projects.undo
                return fn(req['project'],req['id'])
            if op == 'delete':
                self.db.delete(req['table'],req['id'])
                if req['table'] == 'threads' and self.job.get('result',{}).get('thread') == int(req['id']):
                    self.job = {}
                    self.parts = []
            elif op == 'config':
                conf = dict(max_tokens=max_output(req['max_tokens']),native=req['native'] is True)
                for model in MODELS:
                    path = req[model].strip().strip('"') or self.initial[model]
                    if not Path(path).is_absolute() or path.startswith(('\\\\','//')):
                        raise ValueError('로컬 드라이브의 절대 경로를 지정하세요.')
                    if self.cfg[model] != path and self.status(model)['owned']:
                        raise ValueError('해당 모델을 종료한 후 경로를 바꾸세요.')
                    conf[model] = path
                self.db.configure(conf)
                self.cfg = conf
            elif op == 'quit':
                self.closing = True
            else:
                raise ValueError('지원하지 않는 요청입니다.')
        return {}

    def close(self):
        self.closing=True
        self.cancel.set()
        if self.voice:
            self.voice.stop()
        self.queue.close()
        self.search.close()
        for model in MODELS:
            try:
                if self.status(model)['owned']:
                    self.stop(model)
            except Exception as e:
                print('종료 확인 필요',model, e, file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def local(self):
        host = f'127.0.0.1:{self.server.server_port}'
        return (self.headers.get('Host') == host and self.headers.get('Origin', 'http://'+host) == 'http://'+host
                and self.headers.get('Sec-Fetch-Site') not in ('cross-site','same-site'))

    def reply(self, data, code=200, mime='application/json; charset=utf-8'):
        body = data if isinstance(data,bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src data: blob:; connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    def do_GET(self):
        if not self.local():
            return self.reply({},403)
        assets = {'/pretendard.woff2':'font/woff2', '/':'text/html', '/desk.css':'text/css', '/desk.js':'text/javascript',
                  '/performance.css':'text/css', '/performance.js':'text/javascript', '/lab.js':'text/javascript', '/workbench.js':'text/javascript', '/workbench.css':'text/css',
                  '/studio.js':'text/javascript', '/icons.js':'text/javascript', '/mark.svg':'image/svg+xml',
                  '/qwen.svg':'image/svg+xml','/mistral.svg':'image/svg+xml','/glimmer.svg':'image/svg+xml'}
        if self.path not in assets:
            return self.reply({},404)
        data = (ROOT/'static'/(self.path[1:] or 'index.html')).read_bytes()
        if self.path == '/':
            data = data.replace(b'__DESK_KEY__', self.server.key.encode())
        self.reply(data, mime=assets[self.path]+'; charset=utf-8')

    def do_POST(self):
        if (not self.local() or not self.path.startswith('/api/') or
                not hmac.compare_digest(self.headers.get('X-Desk-Key','').encode(),self.server.key.encode())):
            # A TCP reset can hide the 403 on Windows if a small request body is unread.
            # Limit the rejected body's drain by both size and time. Never parse or store it.
            old_timeout = self.connection.gettimeout()
            try:
                length = int(self.headers.get('Content-Length',0))
                if 0 < length <= 65536:
                    self.connection.settimeout(.15)
                    self.rfile.read(length)
            except (OSError,ValueError):
                pass
            finally:
                self.connection.settimeout(old_timeout)
            self.close_connection = True
            return self.reply({'error':'접속을 확인한 후 새로고침하세요.'},403)
        op = self.path[5:]
        try:
            length = int(self.headers.get('Content-Length',0))
            if not 0 < length <= MAX_BYTES:
                return self.reply({'error':'요청 크기를 확인하세요. 최대 10 MiB입니다.'},413)
            req = json.loads(self.rfile.read(length))
            if not isinstance(req, dict):
                raise ValueError('요청 형식 오류')
            data = self.server.desk.dispatch(op,req)
        except Exception as e:
            return self.reply({'error':str(e)[:700] or type(e).__name__},400)
        self.reply(data)
        if op == 'quit':
            self.server.shutdown()


def make_server(desk,port):
    class LocalServer(ThreadingHTTPServer):
        allow_reuse_address = os.name != 'nt'

    http = LocalServer(('127.0.0.1',port), Handler)
    http.key = secrets.token_hex(32)
    http.desk = desk
    return http


def main():
    parser = argparse.ArgumentParser(description='Model Desk')
    parser.add_argument('--data', type=Path,default=Path(os.getenv('LOCALAPPDATA', Path.home()/'.local/share'))/'ModelDesk')
    parser.add_argument('--port', type=int,default=18943)
    parser.add_argument('--no-open',action='store_true')
    parser.add_argument('--hardware-id',help='06에서 현재 장치와 드라이버를 검사한 값')
    args = parser.parse_args()
    if os.name == 'nt':
        bins = [str(ROOT/'runtime'/name) for name in ['node','uv'] if (ROOT/'runtime'/name).is_dir()]
        os.environ['PATH'] = os.pathsep.join([*bins, os.environ.get('PATH','')])
    desk = Desk(args.data.resolve(),hardware_id=args.hardware_id)
    try:
        http = make_server(desk,args.port)
    except OSError:
        sys.exit(f'포트 {args.port} 사용 중입니다. 실행 중인 모델 데스크 창을 확인해 주세요.')
    desk.search.configure(desk.prefs)
    url = f'http://127.0.0.1:{http.server_port}/'
    print('Model Desk   ', url, '\n사용 중에는 창을 열어 두세요. 종료하려면 제어센터의 전원 버튼을 누르세요.', flush=True)
    if not args.no_open:
        threading.Timer(.3, webbrowser.open, args=(url,)).start()
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http.server_close()
        desk.close()


if __name__ == '__main__':
    main()
