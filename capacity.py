"""분리된 바이트 상한과 엔진의 실제 토큰 계수. 확인한 로컬 모델에만 요청한다."""
import json
from pathlib import Path
import model_hosts
from guard import GLIMMER_FILES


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


def count(model, messages, effort, *, status, cancel=None, host=None):
    raw_bytes = len(json.dumps(messages, ensure_ascii=False).encode())
    row = dict(bytes=raw_bytes, input_tokens=None, context_tokens=None, remaining_tokens=None,
               source="계수 미확인")
    if not status.get('online') or not status.get('owned'):
        return row
    if model not in ('qwen', 'mistral') or type(host) is not model_hosts.Hosts:
        return row
    try:
        info = model_hosts._probe(model, cancel)
        if info.get('ready') is not True:
            return row
        body = dict(model=model_hosts._ALIAS[model], messages=messages,
                    reasoning_effort='none' if effort == 'off' else effort)
        headers = {'X-Nano-Local':'1'} if model == 'mistral' else {}
        result = model_hosts._request(model, '/v1/chat/completions/input_tokens', body,
                                      timeout=10, headers=headers, cancel=cancel)
        if not isinstance(result, dict):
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
    except InterruptedError:
        raise
    except (RuntimeError, OSError, ValueError, TypeError):
        pass
    return row
