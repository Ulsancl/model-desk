"""오프라인 모의 엔진·MCP. 테스트에서만 사용하며 기본 포트와 사용자 DB를 쓰지 않는다."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import re


class Engine:
    def __init__(self, model, *, replay=()):
        self.model = model
        self.alias = {'qwen':'atomic-qwen4','mistral':'mistral-5-nano-local','glimmer':'glimmer'}[model]
        self.requests = []
        self.replay = iter(replay)
        self.cache = set()
        self.adapters = []
        self.fault = ''
        self.started = threading.Event()
        self.cancel = threading.Event()
        self.gpu = dict(mock=True, name='모의 장치', total_gib=128, used_gib=0)

    def generate(self, req):
        source = req.get('messages', req.get('input', []))
        serial = json.dumps(source,ensure_ascii=False,sort_keys=True)
        # 결정론적 대체 계수. 실제 모델 토큰 처리량과 절대로 비교하지 않는다.
        tokens = max(1,len(re.findall(r'\w+|[^\s\w]',serial)))
        hit = serial in self.cache
        self.cache.add(serial)
        reply = next(self.replay, self.model+' 모의 응답')
        if req.get('response_format',{}).get('type')=='json_schema' or req.get('text',{}).get('format',{}).get('type')=='json_schema':
            reply = json.dumps({'ok':True})
        usage = dict(prompt_tokens=tokens,completion_tokens=3,prompt_tokens_details={'cached_tokens':tokens if hit else 0})
        msg = dict(role='assistant',content=reply)
        if req.get('tools'):
            name=req['tools'][0].get('function',req['tools'][0])['name']
            msg['tool_calls']=[dict(id='demo',type='function',function=dict(name=name,arguments='{}'))]
        return msg,usage


@contextmanager
def serve(model='qwen', replay=()):
    engine = Engine(model,replay=replay)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def respond(self,data,status=200,kind='application/json'):
            data = data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def do_GET(self):
            info = {'/v1/models':dict(data=[dict(id=engine.alias,context_length=4096,input_modalities=['text','image'] if model!='glimmer' else ['text'])]),
                    '/lab/status':dict(model=engine.alias, service='nano-workbench-1',ready=True,context_length=4096),
                    '/health':dict(ready=True,mock=True),'/mock/gpu':engine.gpu,
                    '/lora-adapters':engine.adapters}
            return self.respond(info.get(self.path,{}),200 if self.path in info else 404)

        def do_POST(self):
            n=int(self.headers.get('Content-Length',0))
            if n<=0 or n>10*1024**2:
                return self.respond({},413)
            try:
                req=json.loads(self.rfile.read(n))
            except ValueError:
                return self.respond({},400)
            if self.path=='/mcp':
                result={'initialize':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'mock','version':'1'}},
                        'tools/list':{'tools':[dict(name='inspect',inputSchema={'type':'object'})]},
                        'tools/call':{'content':[{'type':'text','text':'모의 검사'}]}}.get(req.get('method'))
                if result is None:
                    return self.respond(dict(jsonrpc='2.0',id=req.get('id'),error={'code':-32601,'message':'메서드 미지원'}))
                return self.respond(dict(jsonrpc='2.0',id=req.get('id'),result=result))
            if self.path=='/mock/cancel':
                engine.cancel.set()
                return self.respond({'ok':True})
            if self.path=='/lora-adapters':
                engine.adapters=req
                return self.respond({'ok':True})
            if req.get('model') not in (engine.alias,model):
                return self.respond({'error':{'message':'모델 불일치'}},400)
            if self.path not in ('/v1/chat/completions','/v1/responses','/v1/chat/completions/input_tokens','/v1/responses/input_tokens'):
                return self.respond({},404)
            engine.requests.append((self.path,req))
            if self.path.endswith('/input_tokens'):
                serial=json.dumps(req.get('messages',req.get('input',[])),ensure_ascii=False,sort_keys=True)
                return self.respond(dict(input_tokens=max(1,len(re.findall(r'\w+|[^\s\w]',serial))),context_length=4096))
            engine.started.set()
            if engine.fault=='oom':
                return self.respond({'error':{'message':'모의 메모리 부족'}},507)
            if engine.fault=='bad-json':
                return self.respond(b'{')
            if engine.fault=='disconnect':
                self.close_connection=True
                return
            if engine.fault=='delayed' and engine.cancel.wait(1):
                return self.respond({'error':{'message':'취소됨'}},409)
            if model=='glimmer' and 'image_url' in json.dumps(req):
                return self.respond({'error':{'message':'이미지 미지원'}},400)
            msg,usage=engine.generate(req)
            ending='length' if engine.fault=='truncated' else 'stop'
            if self.path=='/v1/responses':
                output=[dict(type='message',role='assistant',content=[dict(type='output_text',text=msg['content'])])]
                return self.respond(dict(id='resp_mock',object='response',output=output,
                                         usage=dict(input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens'])))
            if not req.get('stream'):
                return self.respond(dict(choices=[dict(index=0,message=msg,finish_reason=ending)],usage=usage))
            packets=[dict(prompt_progress={'total':usage['prompt_tokens'],'processed':usage['prompt_tokens']}),
                     dict(choices=[dict(index=0,delta=msg)]),
                     dict(choices=[dict(index=0,delta={},finish_reason=ending)],usage=usage)]
            data=''.join('data: '+json.dumps(packet,ensure_ascii=False)+'\n\n' for packet in packets)
            if engine.fault!='cut-stream':
                data+='data: [DONE]\n\n'
            self.respond(data.encode(),kind='text/event-stream')
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,args=(.02,),daemon=True)
        thread.start()
        try:
            yield engine,server.server_port
        finally:
            engine.cancel.set()
            server.shutdown()
            thread.join(3)
