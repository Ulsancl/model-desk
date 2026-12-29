"""Local API clients and process ownership for the installed Ulsancl engines.

The center owns only live Popen handles it created. A pre-existing engine can
answer chat requests but is never adopted, even if its folder matches.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import vision
import qwen_profiles
from streaming import check_cancel, interruptible, metrics, stream_chat

_LOOPBACK = "127.0.0.1"
_PORT = {"qwen": 18086, "mistral": 18284}
_ALIAS = {"qwen": "atomic-qwen4", "mistral": "mistral-5-nano-local"}
_DIR = {"qwen": "AtomicChat-Qwen4", "mistral": "Mistral-5-Nano-Fast",
        "glimmer": "Glimmer-1.5-Turbo"}
_QWEN = "models/Unbound-v1.3-Q8_0/Qwen4-35B-A3B-Unbound-Q8_0-0000{}-of-00002.gguf"
_DRAFT = "gufo/draft/Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf"
_ENGINE = "gufo/q4-8060s-1224/gufo.exe"
_PROJECTOR = "gufo/vision/mmproj-Qwen4-35B-A3B-BF16.gguf"
_FILES = {
    "qwen": (_ENGINE, _QWEN.format(1), _QWEN.format(2), _DRAFT),
    "mistral": (
        "py/python.exe", "center/host_code.py", "center/m5_admission.py",
        "runtime.py", "web.py", "evidence.py", "code_inspect.py",
        "table_ops.py", "table_lookup.py", "sections.py", "native/gufo-turbo.exe",
        "mtp-NemoChonk-Nano-95B-A7B-Preview-Q8_0.gguf",
        "../Mistral-5-Nano-95B-Uncensored/NemoChonk-Nano-95B-A7B-Uncensored-APEX-I-Quality.gguf",
    ),
}
_SAMPLING = {
    "qwen": dict(temperature=0.7, top_p=0.90, top_k=20, min_p=0, presence_penalty=0),
    "mistral": dict(temperature=1.0, top_p=1.0, top_k=0, min_p=0.005),
}


def _documents() -> Path:
    if sys.platform == "win32":
        # CSIDL_PERSONAL follows redirected Documents folders, including OneDrive.
        import ctypes
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, path) == 0 and path.value:
            return Path(path.value)
    return Path.home() / "Documents"


def defaults() -> dict[str, str]:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    root = _documents() / "ChatGPT" / "로컬 모델"
    return {key: str(((local if key == "qwen" else root) / name).absolute())
            for key, name in _DIR.items()}


def _folder(model: str, folder: Path) -> Path:
    if model not in _FILES:
        raise ValueError("지원하지 않는 모델입니다.")
    base = Path(os.path.expandvars(str(folder))).expanduser().absolute()
    # Also accept LocalAppData or the ModelsRoot folder used by Install.ps1.
    if not (base / _FILES[model][0]).is_file() and (base / _DIR[model]).is_dir():
        base /= _DIR[model]
    return base


class _Loading(RuntimeError):
    """Gufo reports an explicit 503 loading stage before publishing model IDs."""


def _request(model: str, route: str, body: dict | None = None, *,
             timeout: float = 0.8, headers: dict | None = None, cancel=None):
    # No environment proxies, redirects, cookies, or caller-controlled destinations.
    # On Windows a refused TCP connection may otherwise take several seconds.
    conn = http.client.HTTPConnection(_LOOPBACK, _PORT[model], timeout=0.12)
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        with interruptible(conn.sock, cancel):
            payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
            conn.request("GET" if payload is None else "POST", route, body=payload,
                         headers={"Content-Type": "application/json", **(headers or {})})
            res = conn.getresponse()
            limit = 32 * 1024**2 if route == "/v1/chat/completions" else 1024**2
            raw = res.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeError("엔진 응답이 너무 큽니다.")
            if res.status != 200:
                try:
                    error = json.loads(raw)["error"]
                    if res.status == 503 and isinstance(error, dict) and error.get("code") == "loading":
                        raise _Loading("모델을 불러오는 중")
                    reason = error["message"]
                except (KeyError, TypeError, ValueError):
                    reason = res.reason
                raise RuntimeError(f"엔진 HTTP {res.status} · {str(reason)[:240]}")
            return json.loads(raw)
    except (ValueError, http.client.HTTPException) as exc:
        raise RuntimeError("로컬 엔진의 응답 형식을 확인하세요.") from exc
    finally:
        conn.close()


def _probe(model: str, cancel=None) -> dict:
    options = {"cancel": cancel} if cancel is not None else {}
    if model == "mistral":
        data = _request(model, "/lab/status", **options)
        if (isinstance(data, dict) and data.get("service") == "nano-workbench-1"
                and data.get("model") == _ALIAS[model]):
            # Older M5 centers only publish 'context'. Normalize the validated
            # service response here so status and generation use the same limit.
            limit = data.get("context")
            if (type(limit) is int and limit > 0 and
                    (type(data.get("context_length")) is not int or data["context_length"] <= 0)):
                return dict(data, context_length=limit)
            return data
    else:
        try:
            data = _request(model, "/v1/models", **options)
        except _Loading:
            return {"ready": False}
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            for item in data["data"]:
                if isinstance(item, dict) and item.get("id") == _ALIAS[model]:
                    arch = item.get("architecture")
                    modalities = (arch if isinstance(arch, dict) else item).get("input_modalities")
                    info = {"ready": True}
                    if isinstance(modalities, list) and modalities:
                        info["vision"] = "image" in modalities
                    for key in ("context_length", "n_ctx", "max_model_len", "context_window"):
                        if type(item.get(key)) is int and item[key] > 0:
                            info["context_length"] = item[key]
                            break
                    return info
    raise RuntimeError(f"{_PORT[model]} 포트에서 다른 서비스가 응답했습니다.")


def _port_free(model: str) -> bool:
    try:
        with socket.socket() as probe:
            probe.bind((_LOOPBACK, _PORT[model]))
        return True
    except OSError:
        return False


def _launch(model: str, folder: Path) -> subprocess.Popen:
    if sys.platform != "win32":
        raise RuntimeError("설치된 엔진의 자동 실행은 Windows에서 지원합니다.")
    if model == "mistral":
        # With -I the script folder may be absent from sys.path, depending on
        # the embedded Python ._pth file. host_code imports m5_admission there.
        cwd = folder / "center"
        args = [folder / "py/python.exe", "-I", "-B", "-S", "-u", "-X", "utf8",
                "-c", "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
                      "runpy.run_path(sys.argv.pop(1),run_name='__main__')",
                cwd, cwd / "host_code.py", "turbolong"]
        log = folder / "logs/center-launch.log"
    else:
        # Match Start-GufoServer.ps1's stock configuration, but keep the process
        # handle directly. Its normal stop script can also close unrelated chat.
        cwd = (folder / _ENGINE).parent
        args = [folder / _ENGINE, "serve", "--host", _LOOPBACK, "--port", str(_PORT[model]),
                "llm", "--model", folder / _QWEN.format(1), "--served-model-name", _ALIAS[model],
                "--context", "1048576", "--sessions", "1", "--speculative", "dflash2",
                "--dflash-model", folder / _DRAFT, "--think", "on", "--reasoning-effort", "high",
                "--reasoning-budget", "-1", "--max-tokens", "-1", "--max-request-bytes",
                "134217728", "--max-output-bytes", "1073741824", "--temperature", "0.7",
                "--top-k", "20", "--top-p", "0.90", "--min-p", "0", "--presence-penalty", "0",
                "--repeat-penalty", "1", "--cache-ram-bytes", "0", "--cache-ram-reserve-bytes",
                "6442450944", "--cache-disk", folder / "gufo/continuation-cache-q4-8060s-v1",
                "--cache-disk-bytes", "17179869184"]
        args.extend(qwen_profiles.launch_args())
        projector = folder / _PROJECTOR
        if projector.is_file():
            args.extend(["--mmproj", projector])
        log = folder / "gufo/state/center-launch.log"
    log.parent.mkdir(exist_ok=True, parents=True)
    with log.open("wb") as output:
        return subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)


@dataclass
class _Child:
    process: subprocess.Popen
    folder: Path
    ready_once: bool = False


def _image_mode(model, info, child):
    if model == "qwen":
        if info.get("vision") is False or (child and not (child.folder / _PROJECTOR).is_file()):
            raise RuntimeError("Qwen4 이미지 프로젝터(mmproj)를 설치하고 모델을 다시 시작하세요.")
        return "fast"
    # M5 web.py handles both modes at the same Chat Completions endpoint.
    # Only the fallback needs a switch to the separate Vulkan engine.
    if info.get("nativeVision") is True:
        return "fast"
    if info.get("vision") is True:
        return "vision"
    raise RuntimeError("미스트랄 이미지 프로젝터(mmproj)와 비전 엔진 설치를 확인하세요.")


class Hosts:
    def __init__(self):
        self._children: dict[str, _Child] = {}
        self._busy: set[str] = set()
        self._lock = threading.RLock()

    def _child(self, model: str) -> _Child | None:
        child = self._children.get(model)
        return child if child and child.process.poll() is None else None

    def status(self, model: str, folder: Path) -> dict:
        base = _folder(model, folder)
        missing = next((p for p in _FILES[model] if not (base / p).is_file()), None)
        with self._lock:
            child = self._child(model)
            online = False
            info = {}
            error = ""
            loading = bool(child and not child.ready_once)
            try:
                info = _probe(model)
                online = info.get("ready") is True
                loading = not online and not info.get("error")
                if child and online:
                    child.ready_once = True
                if not online:
                    error = str(info.get("error") or "")[:240]
                    detail = error or "모델을 불러오는 중"
                elif model in self._busy or info.get("active"):
                    detail = "응답 생성 중"
                else:
                    detail = "사용 가능" if child else "외부 서버 연결됨"
            except OSError:
                if child:
                    detail = "서버 응답 대기 중" if child.ready_once else "모델을 불러오는 중"
                elif self._children.get(model):
                    detail = "엔진이 종료됐습니다. center-launch.log를 확인하세요."
                elif missing:
                    detail = f"파일 없음 · {missing}"
                else:
                    detail = "시작 대기"
            except RuntimeError as exc:
                detail = str(exc)
            result = dict(installed=not missing, online=online, owned=bool(child),
                          loading=loading, detail=detail)
            if online:
                advertised = info.get("vision")
                if model == "mistral" and info.get("nativeVision") is True:
                    advertised = True
                if model == "qwen" and child and not (base / _PROJECTOR).is_file():
                    advertised = False
                result["vision"] = advertised if type(advertised) is bool else None
                for key in ("context_length","n_ctx","max_model_len","context_window"):
                    if type(info.get(key)) is int and info[key] > 0:
                        result["context_tokens"] = info[key]
                        break
            if error:
                result["error"] = error
            return result

    def start(self, model: str, folder: Path) -> dict:
        base = _folder(model, folder)
        with self._lock:
            status = self.status(model, base)
            if status["online"] or status["owned"] or status["loading"]:
                return status
            if not status["installed"]:
                raise RuntimeError(status["detail"])
            # An occupied port may belong to an engine that is still loading.
            if not _port_free(model):
                raise RuntimeError(f"{_PORT[model]} 포트가 이미 사용 중입니다.")
            try:
                self._children[model] = _Child(_launch(model, base), base)
            except OSError as exc:
                raise RuntimeError(f"엔진 시작 실패 · {exc}") from exc
            return dict(installed=True, online=False, owned=True, loading=True,
                        detail="모델을 불러오는 중")

    def stop(self, model: str, folder: Path) -> None:
        base = _folder(model, folder)
        with self._lock:
            child = self._child(model)
            if child is None:
                return
            if child.folder != base:
                raise RuntimeError("실행할 때 지정한 모델 폴더를 확인하세요.")
            if model in self._busy:
                raise RuntimeError("답변 생성이 끝난 뒤 종료하세요.")
            proc = child.process
            try:
                if model == "mistral":
                    state = _probe(model)
                    token = state.get("centerInstance")
                    if (state.get("centerPid") != proc.pid or not isinstance(token, str)
                            or not token or proc.poll() is not None):
                        raise RuntimeError("미스트랄 서버가 변경되어 종료하지 않았습니다.")
                    if state.get("active") != 0:
                        raise RuntimeError("진행 중인 요청이 끝난 뒤 종료하세요.")
                    _request(model, "/lab/center-stop", {}, timeout=5,
                             headers={"X-Nano-Local": "1", "X-Center-Instance": token})
                else:
                    slots = _request(model, "/slots", timeout=4)
                    if not (isinstance(slots, list) and slots and all(
                            isinstance(s, dict) and s.get("is_processing") is False for s in slots)):
                        raise RuntimeError("처리 중인 요청이나 슬롯 상태를 확인하세요.")
                    proc.terminate()
            except (OSError, _Loading) as exc:
                if child.ready_once or not (isinstance(exc, _Loading) or _port_free(model)):
                    raise RuntimeError("서버의 유휴 상태를 확인할 수 없습니다.") from exc
                # If the app closes before the listener starts, terminate the
                # exact child only. Mistral puts its own worker in a Win32 Job.
                proc.terminate()
            try:
                proc.wait(timeout=35)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("서버 종료를 기다리고 있습니다.") from exc
            self._children.pop(model, None)

    def qwen_adapters(self, cancel=None):
        if _probe("qwen", cancel).get("ready") is not True:
            raise RuntimeError("Qwen4 엔진이 아직 준비되지 않았습니다.")
        return qwen_profiles.registry(_request("qwen", "/lora-adapters", cancel=cancel))

    def chat(self, model: str, messages: list[dict], effort: str, max_tokens: int,
             native: bool = True, *, on_event=None, cancel=None, qwen_profile=None, response_schema=None) -> dict:
        if model not in _PORT:
            raise ValueError("지원하지 않는 모델입니다.")
        levels = {"qwen": ("off", "low", "high", "xhigh"), "mistral": ("low", "high", "max")}
        if effort not in levels[model] or type(max_tokens) is not int or max_tokens < 0:
            raise ValueError("추론 강도와 출력 토큰 수를 확인하세요.")
        payload = dict(model=_ALIAS[model], messages=messages, stream=False,
                       reasoning_effort=effort, **_SAMPLING[model])
        if qwen_profile is not None and model != "qwen":
            raise ValueError("Qwen4 프로필은 Qwen4에만 사용할 수 있습니다.")
        if response_schema is not None:
            payload['response_format'] = {'type':'json_schema','json_schema':{
                'name':'desk_result','strict':True,'schema':response_schema}}
        adapter = None
        visual = vision.has_image(model, messages)
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if not native:
            payload["temperature"] = 0
        with self._lock:
            if model in self._busy:
                raise RuntimeError("이미 답변을 생성 중입니다.")
            self._busy.add(model)
        try:
            check_cancel(cancel)
            info = _probe(model, cancel)
            if info.get("ready") is not True:
                raise RuntimeError(info.get("error") or "엔진이 아직 준비되지 않았습니다.")
            mode = _image_mode(model, info, self._child(model)) if visual else "fast"
            if model == "qwen":
                if qwen_profile is not None:
                    registry = qwen_profiles.registry(_request(model, "/lora-adapters", cancel=cancel))
                    adapter = qwen_profiles.configure(payload, qwen_profile, registry)
                    if not native:
                        payload["temperature"] = 0
                elif effort == "off":
                    payload["reasoning_effort"] = "none"
            if visual:
                # Do not capture an image turn in Gufo's continuation cache.
                payload["cache_prompt"] = False
                if mode == "fast":
                    payload.update(cache_capture=False, cache_persist=False)
            headers = {}
            if model == "mistral":
                headers = {"X-Nano-Local": "1", "X-Nano-Mode": mode}
            if on_event is not None or cancel is not None:
                # M5's web proxy uses these flags to propagate client disconnects
                # even while Gufo is still preparing the prompt.
                if model == "mistral":
                    headers["X-M5-Cancel-Stream"] = "1"
                    # Only the M5 Code alias activates its short-prompt
                    # disconnect monitor. It always forces HIGH and no cap.
                    if (not visual and effort == "high" and not max_tokens and info.get("codeReady")
                            and info.get("centerProfile") == "turbolong"):
                        payload["model"] = "m5-code-high"
                payload["return_progress"] = True
                answer = stream_chat(_PORT[model], payload, on_event=on_event, cancel=cancel,
                                     headers=headers)
                if adapter is not None:
                    answer["qwen_adapter"] = qwen_profiles.confirm_selection(adapter, answer)
                answer.pop('lora',None)
                return answer
            if visual:
                try:
                    data = _request(model, "/v1/chat/completions", payload, timeout=21600,
                                    headers=headers)
                except RuntimeError:
                    # Upstream HTTP errors may quote the image URL.
                    raise RuntimeError("이미지 처리 실패. 형식과 비전 엔진 설치를 확인하세요.") from None
            else:
                data = _request(model, "/v1/chat/completions", payload, timeout=21600)
            try:
                choice = data["choices"][0]
                text = choice["message"]["content"]
            except (KeyError, TypeError, IndexError) as exc:
                raise RuntimeError("엔진의 답변 형식을 확인하세요.") from exc
            if choice.get("finish_reason") not in (None,"stop"):
                raise RuntimeError("생성이 완료되지 않았습니다. 출력 한도와 엔진 설정을 확인하세요.")
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("답변이 비어 있습니다. 출력 토큰 수를 늘리거나 추론 강도를 낮춰 보세요.")
            answer = dict(text=text.strip(), **metrics(data))
            if adapter is not None:
                answer["qwen_adapter"] = qwen_profiles.confirm_selection(adapter, data)
            return answer
        except OSError as exc:
            raise RuntimeError(f"로컬 모델 서버에 연결할 수 없습니다. 포트 {_PORT[model]}") from exc
        finally:
            with self._lock:
                self._busy.discard(model)
