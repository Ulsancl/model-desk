"""분리된 바이트 상한과 엔진의 실제 토큰 계수. 확인한 로컬 모델에만 요청한다."""
import json
import secrets
from pathlib import Path
import model_hosts
from glimmer_bridge import CountInterrupted, GlimmerBridge
from guard import GLIMMER_FILES
from streaming import Cancelled, check_cancel


def describe(model, path, state):
    """Installed file sizes are not a claim about peak accelerator allocation."""
    if model == 'glimmer':
        paths, base = GLIMMER_FILES, Path(path)
    else:
        paths, base = model_hosts._FILES[model], model_hosts._folder(model,path)
    weights = [base / item for item in paths if item.endswith('.gguf')]
    try:
        sizes = [file.stat().st_size if file.is_file() else None for file in weights]
    except OSError:
        sizes = []
    measured = bool(sizes) and all(sizes)
    return dict(weights_bytes=sum(sizes) if measured else None,
                engine_online=bool(state.get('online')), managed=bool(state.get('owned')),
                vision=False if model=='glimmer' else state.get('vision'),
                context_tokens=state.get('context_tokens'),
                adapter_registry=None if model=='qwen' else False,
                generated_tokens=None, schema=None)


def _schema_test(desk, model, cancel):
    # The expected nonce is in the schema only. A generic JSON-shaped response is insufficient.
    witness = secrets.token_hex(6)
    schema = dict(type='object', additionalProperties=False, required=['check'],
                  properties={'check':{'type':'string','enum':[witness]}})
    observed = []
    def note(event):
        check_cancel(cancel)
        if 'prefill_ratio' in event:
            observed.append(event['prefill_ratio'])
    reply=desk.hosts.chat(model,[dict(role='user',content='정해진 형식에 맞게 한 항목만 출력하세요.')],
                          'low',512,on_event=note,cancel=cancel,response_schema=schema)
    try:
        valid = not reply.get('finish') and json.loads(reply['text'])=={'check':witness}
    except (KeyError,ValueError,TypeError):
        valid = False
    return valid, any(type(x) in (int,float) and 0<=x<=1 for x in observed)


def probe(desk, req):
    """One explicit, synthetic check against a currently idle managed engine."""
    model=req.get('model')
    if req.get('approved') is not True or model not in ('qwen','mistral','glimmer'):
        raise ValueError('모델과 기능 검사 승인을 확인하세요.')
    def ready():
        check_cancel(desk.cancel)
        state=desk.status(model)
        if (not state.get('online') or not state.get('owned') or state.get('loading')
                or state.get('external') or state.get('error')):
            raise ValueError('제어센터에서 직접 시작한 모델만 검사합니다.')
        return state
    status=ready()
    messages=[dict(role='user',content='답을 한글 한 단어로만 쓰세요. 사과는 과일입니까?')]
    counted=count(model,messages,'low',status=status,host=desk.hosts,glimmer=desk.glimmer,
                  max_tokens=512,native=desk.cfg['native'],cancel=desk.cancel)
    ready()
    progress=[]
    def observe(event):
        check_cancel(desk.cancel)
        if 'prefill_ratio' in event:
            progress.append(event['prefill_ratio'])
    reply,_=desk.generate(model,messages,'low',limit=512,cancel=desk.cancel,on_event=observe)
    usage=reply.get('prompt_tokens')
    if type(usage) is not int or usage<0:
        usage=None
    expected=counted['input_tokens']
    match=None if usage is None or expected is None else expected==usage
    schema=None
    seen=bool(progress)
    if model!='glimmer':
        ready()
        try:
            schema,signal=_schema_test(desk,model,desk.cancel)
            seen=seen or signal
        except (InterruptedError,Cancelled):
            raise
        except (OSError,ValueError,RuntimeError):
            check_cancel(desk.cancel)
    ready()
    return dict(model=model, input_tokens=expected, reported=usage, count_matches=match,
                context_tokens=counted.get('context_tokens'), schema=schema,
                progress=True if seen else None, complete=not reply.get('finish'))


def count(model, messages, effort, *, status, cancel=None, host=None, glimmer=None,
          max_tokens=0, native=False):
    check_cancel(cancel)
    raw_bytes = len(json.dumps(messages, ensure_ascii=False).encode())
    row = dict(bytes=raw_bytes, input_tokens=None, context_tokens=None, remaining_tokens=None,
               source="계수 미확인")
    if (status.get('online') is not True or status.get('owned') is not True
            or status.get('external') or status.get('loading')):
        return row
    try:
        if model == 'glimmer' and type(glimmer) is GlimmerBridge:
            info = {}
            result = glimmer.input_tokens(messages, effort, max_tokens, native, cancel=cancel)
        elif model in ('qwen', 'mistral') and type(host) is model_hosts.Hosts:
            info = model_hosts._probe(model, cancel)
            if info.get('ready') is not True:
                return row
            body = dict(model=model_hosts._ALIAS[model], messages=messages,
                        reasoning_effort='none' if effort == 'off' else effort)
            headers = {'X-Nano-Local':'1'} if model == 'mistral' else {}
            result = model_hosts._request(model, '/v1/chat/completions/input_tokens', body,
                                          timeout=10, headers=headers, cancel=cancel)
        else:
            return row
        check_cancel(cancel)
        if not isinstance(result, dict) or 'error' in result:
            return row
        total = result.get('input_tokens')
        if type(total) is not int or total < 0:
            return row
        row.update(input_tokens=total, source='엔진 사전 계수')
        for origin in (result, info):
            for key in ('context_length', 'n_ctx', 'max_model_len', 'context_window'):
                capacity = origin.get(key)
                if type(capacity) is int and capacity > 0:
                    return dict(row, context_tokens=capacity, remaining_tokens=max(0, capacity-total))
    except (InterruptedError, Cancelled, CountInterrupted):
        raise
    except TimeoutError:
        check_cancel(cancel)
        if model == 'glimmer':
            raise TimeoutError('Glimmer 사전 계수 시간이 초과되어 생성을 보류했습니다. 잠시 후 다시 시도하세요.') from None
    except (RuntimeError, OSError, ValueError, TypeError, RecursionError):
        check_cancel(cancel)
    return row
