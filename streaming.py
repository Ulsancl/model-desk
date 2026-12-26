"""Gufo Chat Completions over localhost, with cancellable SSE and usage updates."""
from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading

from vault import checked_metrics


class Cancelled(RuntimeError):
    """The caller cancelled the current response, not the server."""


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled("응답 생성을 중단했습니다.")


@contextlib.contextmanager
def interruptible(sock, cancel):
    """Interrupt even getresponse()/readline() blocked on a silent prefill."""
    if cancel is None:
        yield
        return
    check_cancel(cancel)
    finished = threading.Event()

    def watch():
        while not finished.wait(0.04):
            if cancel.is_set():
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                return

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()
    try:
        yield
    finally:
        finished.set()
        monitor.join()
        check_cancel(cancel)


def _obj(value):
    return value if isinstance(value, dict) else {}


def metrics(packet):
    """Prefer OpenAI usage; Gufo may also send progress and llama.cpp timings."""
    usage = _obj(packet.get("usage"))
    timings = _obj(packet.get("timings"))
    progress = _obj(packet.get("prompt_progress"))
    details = _obj(usage.get("prompt_tokens_details"))
    counters = checked_metrics({
        "completion_tokens": usage.get("completion_tokens", timings.get("predicted_n")),
        "prompt_tokens": usage.get("prompt_tokens", progress.get("total")),
        "cached_tokens": details.get("cached_tokens", timings.get("cache_n", progress.get("cache"))),
        "draft_tokens": usage.get("draft_tokens", timings.get("draft_n")),
        "accepted_tokens": usage.get("draft_tokens_accepted", timings.get("draft_n_accepted")),
        "decode_rate": usage.get("completion_tokens_per_second", timings.get("predicted_per_second")),
    })
    # prompt_n only counts newly evaluated tokens.
    fresh, cached = timings.get("prompt_n"), counters["cached_tokens"]
    if (counters["prompt_tokens"] is None and type(fresh) is int and cached is not None
            and 0 <= fresh < 2**63 - cached):
        counters["prompt_tokens"] = fresh + cached
    return counters


def _packets(response):
    if response.getheader("Content-Type", "").split(";")[0].strip() == "application/json":
        # Some compatible servers ignore the stream option.
        yield json.loads(response.read(32 * 1024**2 + 1))
        return
    # Gufo emits one JSON object per data line. Ignore SSE comments and
    # event metadata. Do not accept a partial answer on an unexpected EOF.
    while True:
        line = response.readline(2**20 + 1)
        if not line:
            raise RuntimeError("응답을 받는 도중 엔진 연결이 끊어졌습니다.")
        if len(line) > 2**20:
            raise RuntimeError("엔진의 스트리밍 메시지가 너무 큽니다.")
        if not line.startswith(b"data:"):
            continue
        raw = line[5:].strip()
        if raw == b"[DONE]":
            return
        if raw:
            yield json.loads(raw)


class _Visible:
    """Handle older servers that put a leading, possibly split <think> in content."""
    def __init__(self):
        self.pending = ""
        self.leading = True
        self.hidden = False

    def feed(self, text):
        if self.leading:
            self.pending += text
            start = self.pending.lstrip()
            if len(start) < 7 and "<think>".startswith(start):
                return ""
            self.leading = False
            self.hidden = start.startswith("<think>")
            text, self.pending = self.pending, ""
        if self.hidden:
            _, close, tail = (self.pending + text).partition("</think>")
            if not close:
                self.pending = (self.pending + text)[-7:]
                return ""
            self.hidden = False
            self.pending = ""
            return tail
        return text


def _consume(response, on_event, cancel):
    counters = checked_metrics({})
    visible = _Visible()
    parts = []
    reasoning = False
    echoed = None
    finish = None
    for packet in _packets(response):
        check_cancel(cancel)
        if not isinstance(packet, dict) or packet.get("error"):
            raise RuntimeError("로컬 엔진에서 응답을 생성하지 못했습니다.")
        # Per-response registration is only accepted from an explicit matching echo.
        # Keep only numeric fields and never propagate engine-local paths to the UI.
        if "lora" in packet:
            actual = packet["lora"]
            if not isinstance(actual, list) or len(actual)>512:
                raise RuntimeError("어댑터 응답 형식을 확인하세요.")
            safe=[]
            for item in actual:
                if (not isinstance(item, dict) or type(item.get("id")) is not int
                        or type(item.get("scale")) not in (int,float) or not -1e10 < item["scale"] < 1e10):
                    raise RuntimeError("어댑터 ID와 배율을 확인하세요.")
                safe.append({"id":item["id"],"scale":item["scale"]})
            if echoed is not None and echoed!=safe:
                raise RuntimeError("응답 도중 어댑터 적용값이 바뀌었습니다.")
            echoed=safe
        if any(key in packet for key in ("usage", "timings", "prompt_progress")):
            changed = {k: v for k, v in metrics(packet).items()
                       if v is not None and counters[k] != v}
            if changed:
                counters.update(changed)
                on_event(changed)
        progress = _obj(packet.get("prompt_progress"))
        total = progress.get('total')
        done = progress.get('processed',progress.get('done'))
        if type(total) is int and type(done) is int and 0 <= done <= total and total > 0:
            on_event({'prefill_ratio':round(done/total,4)})
        timings = _obj(packet.get('timings'))
        restore = timings.get('cache_restore_ms')
        if type(restore) in (int,float) and 0 <= restore < 86400000:
            on_event({'cache_restore_ms':restore})
        reason = timings.get('cache_miss_reason')
        if isinstance(reason,str) and reason in ('empty','evicted','prefix_changed','invalid','disabled'):
            on_event({'cache_miss':reason})
        choices = packet.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = _obj(choices[0])
        delta = _obj(choice.get("delta") or choice.get("message"))
        if delta.get("tool_calls") or delta.get("function_call"):
            finish = "tool_calls"
        elif choice.get("finish_reason") and choice["finish_reason"] != "stop":
            finish = str(choice["finish_reason"])[:60]
        content = delta.get("content")
        word = visible.feed(content) if isinstance(content, str) and content else ""
        if not reasoning and (delta.get("reasoning_content") or delta.get("reasoning") or visible.hidden):
            reasoning = True
            on_event({"phase": "reasoning"})
        if word:
            parts.append(word)
            on_event({"delta": word})
    if visible.leading and visible.pending:
        parts.append(visible.pending)
        on_event({"delta": visible.pending})
    text = "".join(parts).strip()
    if not text:
        raise RuntimeError("답변이 비어 있습니다. 출력 한도를 늘리거나 추론 강도를 낮춰 보세요.")
    if echoed is not None:
        counters['lora'] = echoed
    if finish:
        return dict(text=text, finish=finish, **counters)
    return dict(text=text, **counters)


def stream_chat(port: int, payload: dict, *, on_event=None, cancel=None, headers=None,
                timeout=21600) -> dict:
    """Only visible deltas, explicit phases and numeric metrics may reach the UI."""
    check_cancel(cancel)
    emit = on_event if on_event is not None else lambda event: None
    emit({"phase": "prefill"})
    body = json.dumps({**payload, "stream": True, "stream_options": {"include_usage": True}},
                      ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        check_cancel(cancel)
        conn.connect()
        conn.sock.settimeout(timeout)
        with interruptible(conn.sock, cancel):
            conn.request("POST", "/v1/chat/completions", body, headers={
                "Content-Type": "application/json", "Accept": "text/event-stream",
                **(headers or {}),
            })
            with conn.getresponse() as response:
                if response.status != 200:
                    # Never echo error bodies, request headers or private session keys.
                    raise RuntimeError(f"로컬 엔진이 요청을 처리하지 못했습니다. HTTP {response.status}")
                return _consume(response, emit, cancel)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        check_cancel(cancel)
        raise RuntimeError("로컬 엔진 연결 또는 응답 형식을 확인하세요.") from exc
    finally:
        conn.close()
