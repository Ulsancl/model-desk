"""Run an installed Glimmer Turbo in its own Python, using private pipes and loopback HTTP."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import queue
import select
import subprocess
import sys
import threading
import time


def _payload(messages, effort, max_tokens, native):
    # Gufo2 Local.ask counts the same body it streams, minus the stream options.
    if effort not in ("low", "medium", "high", "xhigh"):
        raise ValueError("Glimmer 추론 강도를 확인하세요.")
    if type(max_tokens) is not int or max_tokens < 0:
        raise ValueError("출력 토큰 수는 0 이상의 정수여야 합니다.")
    body = dict(model="local-glimmer", messages=messages, reasoning_effort=effort,
                temperature=1.0 if native else 0.0, top_k=64 if native else 1,
                top_p=0.95 if native else 1.0, min_p=0, seed=5501,
                cache_prompt=True, cache_capture=True, cache_persist=False)
    if max_tokens:
        body["max_tokens"] = max_tokens
    return body


class CountInterrupted(RuntimeError):
    """The engine did not finish the count response."""


class _CountGuard:
    """Let the socket watcher interrupt slow headers and bodies as well as idle waits."""

    def __init__(self, cancel, seconds):
        self.cancel = cancel
        self.deadline = time.monotonic() + seconds

    def is_set(self):
        return ((self.cancel is not None and self.cancel.is_set())
                or time.monotonic() >= self.deadline)


def _count_request(worker, body, cancel):
    """Only the already running worker's private loopback endpoint is eligible."""
    from streaming import Cancelled, check_cancel, interruptible

    check_cancel(cancel)
    if worker.ready is not True or worker.proc.poll() is not None or not isinstance(worker.bench, dict):
        return None
    port, key = worker.bench.get("port"), worker.bench.get("api_key")
    if (type(port) is not int or not 1 <= port <= 65535 or not isinstance(key, str)
            or not key or not key.isascii() or not key.isprintable()):
        return None
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    guard = _CountGuard(cancel, 10 if body is not None else 2)
    try:
        conn.connect()
        with interruptible(conn.sock, guard):
            if worker.ready is not True or worker.proc.poll() is not None:
                return None
            conn.request("GET" if body is None else "POST",
                         "/slots" if body is None else "/v1/chat/completions/input_tokens",
                         body=data, headers={"Content-Type": "application/json",
                                             "Authorization": "Bearer " + key})
            # Windows shutdown alone may not wake a blocking receive until the
            # peer responds. Keep the wait for the first byte cancellable.
            while not select.select([conn.sock], [], [], 0.05)[0]:
                check_cancel(guard)
            check_cancel(guard)
            with conn.getresponse() as response:
                check_cancel(guard)
                if response.status in (408, 504):
                    raise TimeoutError
                if response.status != 200 or (response.length or 0) > 65536:
                    return None
                raw = response.read(65537)
                check_cancel(guard)
                if response.length:
                    raise http.client.IncompleteRead(raw)
                return json.loads(raw) if len(raw) <= 65536 else None
    except (Cancelled, TimeoutError):
        # A real user cancellation takes precedence over the local deadline.
        check_cancel(cancel)
        raise TimeoutError("Glimmer 사전 계수 시간 초과") from None
    except (OSError, http.client.HTTPException):
        check_cancel(cancel)
        raise CountInterrupted("Glimmer 사전 계수 응답이 끊겼습니다. 잠시 후 다시 시도하세요.") from None
    except (ValueError, RecursionError):
        check_cancel(cancel)
        return None
    finally:
        conn.close()


def _send(pipe, data):
    # Frame on LF only. A bad Unicode fragment must not strand a waiting caller.
    line = json.dumps(data, ensure_ascii=False) + "\n"
    pending = memoryview(line.encode("utf-8", errors="replace"))
    while pending:
        written = pipe.write(pending)
        if not written:
            raise BrokenPipeError
        pending = pending[written:]
    pipe.flush()


def _read_lines(pipe, inbox):
    try:
        for line in pipe:
            inbox.put(json.loads(line))
    except (ValueError, OSError):
        pass
    finally:
        inbox.put(None)


def _listen(pipe):
    inbox = queue.Queue()
    threading.Thread(target=_read_lines, args=(pipe, inbox), daemon=True).start()
    return inbox


def _error(exc, key=None):
    detail = str(exc) or type(exc).__name__
    if key:
        detail = detail.replace(key, "[redacted]")
    return {"error": detail[:800]}


def _answer(local, request, wire):
    try:
        stats, text, _ = local.ask(
            request["messages"], effort=request["effort"],
            limit=request["max_tokens"] or None, temp=1.0 if request["native"] else 0.0,
            show=False,
        )
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Glimmer 응답이 비어 있습니다. 출력 토큰 한도를 늘려 보세요.")
        stats = stats if isinstance(stats, dict) else {}
        result = {"text": text, "completion_tokens": stats.get("tokens"),
                  "prompt_tokens": stats.get("prompt"), "cached_tokens": stats.get("cached"),
                  "draft_tokens": stats.get("drafted"), "accepted_tokens": stats.get("accepted"),
                  "decode_rate": stats.get("tps")}
    except Exception as exc:
        result = _error(exc, local.key)
    with contextlib.suppress(OSError):
        _send(wire, result)


def _worker(app_dir):
    # Only this subprocess imports installed code. The regular session launcher
    # can switch off an existing M5, so use Glimmer's exclusive server directly.
    wire = sys.stdout.buffer
    with contextlib.redirect_stdout(sys.stderr):
        try:
            sys.path.insert(0, str(app_dir))
            import glimmer

            profile = glimmer.get_profile("fast")
            if profile.get("quant") != "Q4_U" or profile.get("engine") != "gufo2":
                raise RuntimeError("설치된 Glimmer의 fast 프로필이 Q4_U / Gufo2가 아닙니다.")
            with glimmer.server(profile, label="center") as local:
                _send(wire, {"ready": True, "port": local.port, "api_key": local.key})
                # Keep EOF observable even during a long prefill. A separate
                # buffer avoids holding the interpreter's stdin lock at exit.
                source = os.fdopen(sys.stdin.fileno(), "rb", closefd=False)
                inbox = _listen(source)
                active = None
                while local.process.poll() is None:
                    try:
                        request = inbox.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    if request is None:
                        break
                    if active is not None:
                        active.join()
                    active = threading.Thread(
                        target=_answer, args=(local, request, wire), daemon=True
                    )
                    active.start()
            # The installed context manager closes the owned engine, including
            # when the center closes its pipe during generation.
            if active is not None:
                active.join(timeout=2)
        except Exception as exc:
            with contextlib.suppress(OSError):
                _send(wire, _error(exc))
            return 1
    return 0


class _Worker:
    def __init__(self, app_dir):
        self.app_dir = app_dir
        self.ready = False
        self.bench = {}
        python = app_dir / "py" / "python.exe"
        for path in (app_dir / "glimmer.py", python):
            if not path.is_file():
                raise FileNotFoundError(f"Glimmer 설치 파일을 찾을 수 없습니다. {path}")
        self.proc = subprocess.Popen(
            [str(python), "-I", "-B", "-X", "utf8", "-u", str(Path(__file__).resolve()),
             "--worker", str(app_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=app_dir, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        self.inbox = _listen(self.proc.stdout)

    def receive(self, timeout):
        try:
            reply = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("Glimmer 응답 대기 시간이 초과되었습니다.") from None
        if not isinstance(reply, dict):
            raise RuntimeError("Glimmer 작업이 종료되었습니다. 설치 폴더의 logs를 확인하세요.")
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply

    def close(self):
        self.ready = False
        with contextlib.suppress(OSError):
            self.proc.stdin.close()
        try:
            # glimmer.server allows up to 25 + 8 seconds for engine shutdown.
            self.proc.wait(timeout=40)
        except subprocess.TimeoutExpired:
            # Limit forced cleanup to the worker we created and its children.
            if os.name == "nt":
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(
                        [str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                         "/PID", str(self.proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
                    )
            else:
                import signal
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.kill()
            self.proc.wait(timeout=10)
        finally:
            self.proc.stdout.close()


class GlimmerBridge:
    """Own a single Gufo2 session. Calls to chat are serialized."""

    def __init__(self):
        self._worker = None
        self._lifecycle = threading.Lock()
        self._requests = threading.Lock()

    def running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.ready and worker.proc.poll() is None

    def start(self, app_dir: Path) -> None:
        app_dir = Path(app_dir).resolve()
        with self._lifecycle:
            if self.running():
                if self._worker.app_dir != app_dir:
                    raise RuntimeError("다른 Glimmer 설치본을 사용 중입니다. 먼저 종료하세요.")
                return
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            worker = _Worker(app_dir)
            try:
                status = worker.receive(timeout=300)
                if status.get("ready") is not True:
                    raise RuntimeError("Glimmer 시작을 확인할 수 없습니다.")
                worker.bench = {"port": status["port"], "api_key": status["api_key"]}
            except BaseException:
                worker.close()
                raise
            worker.ready = True
            self._worker = worker

    def stop(self) -> None:
        with self._lifecycle:
            worker, self._worker = self._worker, None
            if worker is not None:
                worker.close()

    def bench_config(self) -> dict:
        """Backend use only. Never include these values in public status responses."""
        worker = self._worker
        if worker is None or not worker.ready or worker.proc.poll() is not None:
            raise RuntimeError("Glimmer가 실행 중이 아닙니다.")
        return worker.bench.copy()

    def input_tokens(self, messages, effort, max_tokens=0, native=False, *, cancel=None):
        """Return only validated numeric metadata, never a session key or server text."""
        from streaming import check_cancel

        check_cancel(cancel)
        if (not isinstance(messages, list) or not messages
                or not all(isinstance(m, dict) and m.keys() == {"role", "content"}
                           and isinstance(m["content"], str)
                           and m.get("role") in ("system", "user", "assistant") for m in messages)
                or type(native) is not bool):
            return None
        body = _payload(messages, effort, max_tokens, native)
        if not self._requests.acquire(blocking=False):
            return None
        try:
            worker = self._worker
            if worker is None:
                return None
            result = _count_request(worker, body, cancel)
            if not isinstance(result, dict) or "error" in result:
                return None
            total = result.get("input_tokens")
            if type(total) is not int or total < 0:
                return None
            context = next((result[k] for k in ("context_length", "n_ctx", "max_model_len", "context_window")
                            if type(result.get(k)) is int and result[k] > 0), None)
            if context is None:
                # Like glimmer.server, require the single active slot's real allocation.
                slots = _count_request(worker, None, cancel)
                if isinstance(slots, list) and len(slots) == 1 and isinstance(slots[0], dict):
                    size = slots[0].get("n_ctx")
                    if type(size) is int and size > 0:
                        context = size
            check_cancel(cancel)
            if worker is self._worker and self.running():
                return dict(input_tokens=total, context_length=context)
            return None
        finally:
            self._requests.release()

    def chat(self, messages: list[dict], effort: str, max_tokens: int,
             native: bool = False, *, on_event=None, cancel=None) -> dict:
        # The isolated Glimmer interpreter only executes _worker. Validate
        # its telemetry in the center so the worker needs no app modules.
        from vault import checked_metrics
        from streaming import check_cancel, stream_chat

        payload = _payload(messages, effort, max_tokens, native)
        check_cancel(cancel)
        with self._requests:
            worker = self._worker
            if worker is None or not worker.ready or worker.proc.poll() is not None:
                raise RuntimeError("Glimmer가 실행 중이 아닙니다.")
            if on_event is not None or cancel is not None:
                return stream_chat(worker.bench["port"], payload, on_event=on_event,
                                   cancel=cancel, timeout=86400,
                                   headers={"Authorization": "Bearer " + worker.bench["api_key"]})
            try:
                _send(worker.proc.stdin, {
                    "messages": messages, "effort": effort,
                    "max_tokens": max_tokens, "native": native,
                })
            except (OSError, ValueError) as exc:
                raise RuntimeError("Glimmer로 요청을 전달하지 못했습니다.") from exc
            try:
                result = worker.receive(timeout=86500)
                return dict(text=result["text"], **checked_metrics(result))
            except TimeoutError:
                # Discard the entire session so a late answer cannot be
                # mistaken for the next request's reply.
                with self._lifecycle:
                    if self._worker is worker:
                        self._worker = None
                        worker.close()
                raise


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--worker":
    raise SystemExit(_worker(Path(sys.argv[2])))
