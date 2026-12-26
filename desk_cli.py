"""Interactive Model Desk client with optional offline Piper playback on Windows."""
from __future__ import annotations

import argparse
import base64
import os
from pathlib import Path
import http.client
import json
import queue
import re
import sys
import threading
import time

# Terminal.cmd의 격리 모드(-I)에서도 설치 폴더의 음성 처리 모듈을 찾는다.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from multimodal import checked_wav

MODELS = {"qwen": "Qwen4", "mistral": "Mistral 5 Nano", "glimmer": "Glimmer 1.5"}
MODES = ("chat", "deep", "code", "research", "docs", "agent")
TESTS = ("syntax", "unittest", "pytest", "node")
HELP = """질문을 입력하면 웹과 같은 대화 기록에 저장됩니다. 생성 중 Ctrl+C로 중지합니다.
  /model [qwen|mistral|glimmer]       상태 보기 또는 모델 선택 및 시작
  /probe                              현재 모델의 계수·진행률·스키마 확인
  /once 질문 · /capabilities          기록 없는 임시 질문 또는 모델 상태 확인
  /queue · /queue next               평가 대기열 보기 또는 다음 평가 승인
  /route 질문 · /compare 질문         추천 또는 세 모델의 독립 답변과 교차 검토
  /adapter [stock|r16|v2-r32|v3-main|v3-focus]  Qwen 등록 확인과 선택
  /lookup 질문 · /table 질문          첨부 원문 검색 또는 표 계산 미리보기
  /note 내용                        관련 질문에만 쓸 공통 기억
  /mode chat|deep|code|research|docs|agent
  /effort [강도]                     모델별 추론 강도 보기 또는 선택
  /limit 0|128~131072|auto           출력 상한 설정 (0은 엔진 기본, auto는 웹 설정)
  /threads   /resume 번호   /new     최근 대화, 이어서 대화, 새 대화
  /attach [자료 번호들|clear]        공유 자료함 보기, 선택 또는 해제
  /project [절대 경로|off]           작업 폴더 보기, 연결 또는 해제
  /memory [메모|clear]               프로젝트 메모 조회, 교체 또는 삭제
  /remember [내용] · /forget 번호     공통 기억 목록, 추가, 삭제
  /recall on|off|mem0                기억 사용, 중단, Mem0로 관련 기억 선택
  /web 검색어 · /web off             다음 질문에만 검색, 취소
  /web --searxng|--wiki|--duckduckgo 검색어
  /image 파일 · /image +파일 · /image off   한 번만 첨부, 추가(합계 4장), 해제
  @경로 또는 @"공백 포함 경로"        연결한 프로젝트 파일을 질문에 첨부
  /files [검색어] · /context          파일 목록, 문맥 사용량과 질문 번호
  /branch 질문번호 수정한질문          원본 대화를 보존하고 해당 질문부터 분기
  /compact                           다음 질문에서 이전 문맥 요약
  /docling 문서경로 · /whisper 음성경로   문서·음성 변환 후 자료 첨부 선택
  /piper 읽을문장 · /mem0 검색어       한국어 음성 듣기, 공통 기억 검색
  /speak on|off                     다음 답변 한 번만 문장별 낭독 또는 취소 (Windows, 오프라인 Piper)
  /crawl4ai URL · /playwright URL    공개 웹페이지 본문 또는 접근성 정보 읽기
  /searxng 검색어                     로컬 SearXNG로 즉시 검색
  /qmd-index [폴더]                  이 프로젝트의 색인 경로 확인 또는 갱신
  /qmd [off]    /serena [off]        다음 한 번만 색인 또는 프로젝트 심볼 조회
  /review [ID]   /apply [ID]   /undo [ID]   수정안 검토, 적용, 복원
  /test syntax|unittest|pytest|node  승인 후 프로젝트 검사
  /status   /help   /quit            설정 보기, 도움말, 터미널만 닫기
슬래시로 시작하는 질문은 //로 시작하세요. 웹에서 대화를 계속하려면 대화 목록을 여세요."""
# Strip terminal control sequences and bidi overrides from all server output.
_UNSAFE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text):
    return _UNSAFE.sub("", str(text))


def say(text="", *, end="\n"):
    print(clean(text), end=end, flush=True)


def approve(action):
    if not sys.stdin.isatty():
        raise ValueError("이 작업은 터미널에 직접 입력한 승인만 허용합니다.")
    say(action)
    return input("진행하려면 승인 또는 yes 입력 > ").strip().lower() in ("승인", "yes")


def decode_wav(uri):
    if not isinstance(uri, str) or not uri.startswith("data:audio/wav;base64,"):
        raise ValueError("WAV 음성 형식을 확인하세요.")
    return checked_wav(base64.b64decode(uri.partition(",")[2], validate=True))


class ReplySpeech:
    """대화 조회를 막지 않고 승인된 답변의 본문만 순서대로 낭독한다."""
    def __init__(self, model):
        self.model = model
        self.pending = queue.SimpleQueue()
        self.cancelled = threading.Event()
        self.playing = threading.Event()
        self.done = threading.Event()
        self.remaining = 1_048_576
        self.error = ""
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            import winsound
            from integrations import Integrations
            cache = Path(os.getenv("LOCALAPPDATA", Path.home()/".local/share")) / "ModelDesk/tools/local"
            tts = Integrations(cache, piper_offline=True)
            deltas = iter(self.pending.get, None)
            for packet in tts.speak_sentences(deltas, {"piper": self.model}, self.cancelled):
                audio = decode_wav(packet["audio"])
                self.playing.set()
                try:
                    if not self.cancelled.is_set():
                        winsound.PlaySound(audio, winsound.SND_MEMORY)
                finally:
                    self.playing.clear()
        except (ImportError, KeyError, ValueError, RuntimeError, OSError):
            self.error = "낭독을 중단했습니다. 로컬 Piper 모델과 실행 환경, 오디오 장치를 확인하세요."
        finally:
            self.done.set()

    def feed(self, text):
        if self.cancelled.is_set() or self.done.is_set():
            return
        self.remaining -= len(text)
        if self.remaining < 0:
            self.cancel()
            say("\n답변이 너무 길어 낭독을 중지했습니다.")
        else:
            self.pending.put(clean(text))

    def cancel(self):
        if self.cancelled.is_set() or self.done.is_set():
            return
        self.cancelled.set()
        self.pending.put(None)
        if self.playing.is_set():
            import winsound
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError:
                say("\n재생 중인 문장을 즉시 중지하지 못했습니다.")

    def finish(self):
        if self.cancelled.is_set():
            return
        self.pending.put(None)
        try:
            while not self.done.wait(.1):
                pass  # Windows에서도 Ctrl+C를 처리하도록 주기적으로 대기한다.
            if self.error:
                say(self.error)
        except KeyboardInterrupt:
            self.cancel()
            say("\n낭독을 중지했습니다.")


def reader(desk):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return input
    folder = Path(__file__).resolve().parent/'runtime'/'terminal'
    if folder.is_dir():
        sys.path.insert(0,str(folder))
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import Completer, Completion
    except ImportError:
        return input
    commands = sorted(set(re.findall(r"(?<!\S)/[a-z0-9]+", HELP)))

    class Suggestions(Completer):
        def get_completions(self, document, complete_event):
            left = document.text_before_cursor
            if left.startswith('/') and ' ' not in left:
                for cmd in commands:
                    if cmd.startswith(left):
                        yield Completion(cmd+' ', start_position=-len(left))
            elif desk.project and (token := re.search(r'(?:^|\s)@([^\s@]*)$',left)):
                term = token[1].casefold()
                for path in desk.paths:
                    if term in path.casefold():
                        yield Completion(file_tag(path)+' ', start_position=-1-len(token[1]))

    # In-memory history only. Re-fetch the file list after changing projects.
    session = PromptSession(completer=Suggestions(),complete_while_typing=True)
    return session.prompt


def file_tag(path):
    return '@"'+path+'"' if ' ' in path else '@'+path


def mentions(question, paths):
    tagged = [a or b for a,b in re.findall(r'(?:^|\s)@(?:"([^"]+)"|([^\s"]+))',question)]
    return list(dict.fromkeys(p for p in tagged if p in paths))


class Client:
    """No redirects or environment proxies. Never print the local session key."""

    def __init__(self, port=18943):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("포트는 1~65535 범위로 입력하세요.")
        self.port = port
        page = self._request("/")
        match = re.search(rb'<meta\s+name="session"\s+content="([a-f0-9]{64})"', page)
        if not match:
            raise RuntimeError("해당 포트에 Model Desk가 있는지 확인하세요.")
        self._key = match[1].decode("ascii")

    def _request(self, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            if body is None:
                conn.request("GET", path)
            else:
                conn.request("POST", path, body, {"Content-Type": "application/json",
                                                  "X-Desk-Key": self._key})
            with conn.getresponse() as reply:
                if 300 <= reply.status < 400 or reply.status == 403:
                    raise RuntimeError("로컬 세션을 확인하고 터미널을 다시 여세요.")
                limit = 1024**2 if body is None else 64 * 1024**2
                raw = reply.read(limit + 1)
                if len(raw) > limit:
                    raise RuntimeError("서버 응답 크기를 확인하세요.")
                if reply.status != 200:
                    raise RuntimeError(json.loads(raw).get("error") or f"HTTP {reply.status}")
                return raw
        except (OSError, http.client.HTTPException) as exc:
            raise RuntimeError(f"Start.cmd로 제어센터를 먼저 실행하세요. 연결 포트 {self.port}") from exc
        finally:
            conn.close()

    def __call__(self, op, **data):
        body = json.dumps(data, ensure_ascii=False).encode()
        return json.loads(self._request("/api/" + op, body))


class Terminal:
    def __init__(self, api):
        self.api = api
        self.refresh()
        self.model = next((k for k in MODELS if self.state["models"][k]["online"]), "qwen")
        self.project = ""
        self.paths = []
        self.limit = None
        self.new()
        self.set_mode("chat")

    def refresh(self):
        self.state = self.api("state")
        if "profiles" not in self.state:
            raise RuntimeError("Model Desk 2.2 제어센터를 실행하세요.")

    @property
    def profile(self):
        return self.state["profiles"][self.model]

    def new(self):
        self.qwen_profile = None
        self.voice = None
        self.thread = 0
        self.compact = False
        self.image = ""
        self.ids = []
        self.record = ""
        self.clear_tools()

    def clear_tools(self):
        self.web = ""
        self.provider = ""
        self.general = self.qmd = self.serena = False

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError("모드 선택 · " + " / ".join(MODES))
        self.mode = mode
        self.effort = (self.profile["efforts"][-1] if mode == "deep" else
                       "high" if mode in ("code", "agent") else self.profile["default"])
        self.clear_tools()

    def status(self):
        p = self.profile
        cap = self.state["config"]["max_tokens"] if self.limit is None else self.limit
        say(f"{MODELS[self.model]} · {self.mode} · {self.effort} · 최대 출력 {cap or '엔진 기본'}")
        say(f"temperature {p['temperature']} · top_p {p['top_p']} · top_k {p['top_k']} · min_p {p['min_p']}")
        say(f"대화 {self.thread or '새 대화'} · 프로젝트 {self.project or '없음'} · 첨부 {self.ids or '없음'}")
        prefs = self.state.get("prefs", {})
        if prefs:
            say("공통 기억 " + (str(len(self.state["memories"]))+"개" if prefs["memory"] else "사용 안 함"))
        if self.state.get("search"):
            say("웹 검색 · "+self.state["search"]["detail"])
        if self.image:
            say("다음 질문에 이미지 한 장 첨부")
        if self.voice is not None:
            say("다음 답변 한 번만 문장별 낭독")
        if self.web:
            say("다음 외부 검색어 · " + self.web)
        if self.qmd or self.serena:
            say("다음 질문에서 한 번 사용 · " + " + ".join(
                k for k, enabled in (("QMD", self.qmd), ("Serena", self.serena)) if enabled))

    def run(self, op, _job_id=None, **payload):
        voice = None
        if op == "chat":
            voice, self.voice = self.voice, None
        token = _job_id or self.api(op, **payload)["id"]
        speech = ReplySpeech(voice) if voice is not None else None
        try:
            return self._wait(op, token, speech)
        finally:
            if speech:
                speech.cancel()

    def _wait(self, op, token, speech):
        cursor = steps = 0
        interrupted = False
        while True:
            try:
                job = self.api("job", id=token, cursor=cursor)
                if job.get("id") != token:
                    raise RuntimeError("다른 작업이 시작됐습니다. /threads에서 기록을 확인하세요.")
                if speech and job.get("cancelling"):
                    speech.cancel()
                cursor = job["cursor"]
                for step in job.get("steps", [])[steps:]:
                    say("· " + step)
                    steps += 1
                if job.get("delta"):
                    say(job["delta"], end="")
                if not job["active"]:
                    if op == "chat":
                        say()
                    result = job["result"]
                    if result.get("error"):
                        raise RuntimeError(result["error"])
                    if result.get("cancelled"):
                        raise RuntimeError("생성을 중지했습니다.")
                    if result.get("warning"):
                        say("주의 · " + result["warning"])
                    if speech:
                        speech.feed(job.get("delta") or "")
                        speech.finish()
                    return result
                if speech and job.get("delta"):
                    speech.feed(job["delta"])
                time.sleep(.12 if op == "chat" else .5)
            except KeyboardInterrupt:
                if speech:
                    speech.cancel()
                if op not in ('chat','evaluate','compare','temporary','probe') or interrupted:
                    raise RuntimeError("대기만 종료했습니다. 웹에서 진행 상태를 확인하세요.")
                interrupted = True
                self.api("cancel", id=token)
                say("\n생성 중지 요청을 보냈습니다.")

    def choose_model(self, name):
        self.refresh()
        states = self.state["models"]
        if not name:
            for key in MODELS:
                say(f"{key} · {MODELS[key]} · {states[key]['detail']}")
            return
        if name not in MODELS:
            raise ValueError("qwen, mistral, glimmer 중 하나를 입력하세요.")
        if not states[name]["online"]:
            if not states[name]["installed"]:
                raise ValueError(states[name]["detail"])
            other = [MODELS[k] for k in MODELS if k != name and states[k]["owned"]]
            action = " · ".join(other) + " 종료 후 " if other else ""
            if not approve(action + MODELS[name] + " 모델을 시작합니다."):
                return
            say("모델을 불러오는 중입니다.")
            self.run("start", model=name, switch=bool(other))
        self.model = name
        self.set_mode(self.mode)
        self.status()

    def resume(self, number):
        self.refresh()
        turns = self.api("history", thread=number)["turns"]
        if not turns:
            raise ValueError("대화 번호를 확인하세요.")
        self.new()
        last = turns[-1]
        details = last["details"]
        self.limit = None
        self.thread = number
        self.model = last["model"]
        self.project = details.get("project", "")
        self.paths = []
        if self.project:
            try:
                self.paths = self.api("files",project=self.project)["paths"]
            except RuntimeError:
                say("프로젝트 파일을 불러오지 못했습니다. /project로 경로를 확인하세요.")
        available = {item["id"] for item in self.state["materials"]}
        self.ids = list(dict.fromkeys(src["id"] for src in last["sources"] if src["id"] in available))
        self.set_mode(details.get("mode", "chat"))
        if details.get("effort") in self.profile["efforts"]:
            self.effort = details["effort"]
        self.record = details.get("edit") or ""
        for t in turns[-3:]:
            say(f"\n나 > {t['question']}\n{MODELS[t['model']]} > {t['answer']}")
            if t["details"].get("warning"):
                say("주의 · " + t["details"]["warning"])
        self.status()
        if self.record:
            say("/review " + self.record)

    def chat(self, question, branch=0):
        options = {"web_query": self.web, "web_general": bool(self.web and self.general),
                   "qmd": self.qmd, "serena": self.serena}
        if self.provider:
            options["provider"] = self.provider
        self.clear_tools()  # One explicit search only, even on error or cancellation.
        self.refresh()
        if not self.state["models"][self.model]["online"]:
            raise ValueError(f"먼저 /model {self.model} 명령으로 모델을 시작하세요.")
        request = dict(model=self.model, question=question, thread=self.thread, ids=self.ids,
                       project=self.project, mode=self.mode, effort=self.effort, options=options)
        if self.model == "qwen" and self.qwen_profile is not None:
            request["qwen_profile"] = self.qwen_profile
        if self.image:
            request["image"] = self.image
        if self.compact:
            request["compact"] = True
        if branch:
            request["branch"] = branch
        if self.project and "@" in question:
            self.paths = self.api("files",project=self.project)["paths"]
            request["files"] = mentions(question,self.paths)
            for rel in request["files"]:
                say("파일 첨부 · "+rel)
        if self.limit is not None:
            request["max_tokens"] = self.limit
        say(f"{MODELS[self.model]} · 생성 중 Ctrl+C로 중지")
        result = self.run("chat", **request)
        self.image = ""
        self.compact = False
        self.thread = result["thread"]
        last = self.api("history", thread=self.thread)["turns"][-1]
        details = last["details"]
        for ref in details.get("references", []):
            say("· " + ref["title"] + " " + ref.get("url", ""))
        self.record = details.get("edit") or ""
        if self.record:
            say("파일 수정안이 준비됐습니다. /review " + self.record)
        elif details.get("steps") and "수정안 검증 실패" in details["steps"][-1]:
            say(details["steps"][-1])
        stats = [f"대화 {self.thread}", f"{last['seconds']}초"]
        if last.get("first_visible") is not None:
            stats.append(f"첫 응답 {last['first_visible']}초")
        if last.get("completion") is not None:
            stats.append(f"출력 {last['completion']}토큰")
        if last.get("decode_rate") is not None:
            stats.append(f"{last['decode_rate']:.1f}토큰/초")
        say(" · ".join(stats))

    def connect(self, path):
        folder = "" if path == "off" else (path.strip('"') or self.project)
        info = self.api("project", project=folder) if folder else None
        if folder != self.project:
            self.new()
            self.project = folder
        self.paths = self.api("files",project=folder)["paths"] if folder else []
        say("작업 폴더 · " + (self.project or "없음"))
        if self.project:
            say("코딩과 에이전트 모드에서는 이 폴더의 파일을 읽습니다.")
            for item in info["records"]:
                say(f"{item['id']} · {item['status']} · " + ", ".join(item["files"]))

    def project_action(self, op, arg):
        if not self.project:
            raise ValueError("/project 절대경로 명령으로 작업 폴더를 먼저 연결하세요.")
        if op == "memory":
            if not arg:
                say(self.api("project", project=self.project)["memory"] or "저장한 메모가 없습니다.")
            elif approve(f"{self.project}의 공용 메모를 {'삭제' if arg == 'clear' else '교체'}합니다."):
                self.api("remember", project=self.project, text="" if arg == "clear" else arg)
                say("메모를 변경했습니다.")
            return
        if op == "test":
            if arg not in TESTS:
                raise ValueError("검사 선택 · " + " / ".join(TESTS))
            if approve(f"{self.project} · {arg} 검사. 프로젝트 코드가 이 PC 권한으로 실행될 수 있습니다."):
                result = self.run("test", project=self.project, kind=arg, approved=True)
                say(("검사 통과" if result["ok"] else "검사 실패") + "\n" + result["text"])
            return
        record = arg or self.record
        if not record:
            self.connect("")
            return
        info = self.api("review", project=self.project, id=record)
        self.record = record
        # Make nonprinting changes visible during approval, including ANSI codes.
        diff = _UNSAFE.sub(lambda m: repr(m[0])[1:-1], info["diff"])
        say(f"{self.project} · {record} · {info['status']}\n{diff}")
        if op == "review":
            return
        if info["status"] != ("pending" if op == "apply" else "applied"):
            raise ValueError("수정안 상태를 확인하세요.")
        action = "적용" if op == "apply" else "복원"
        if approve(f"{self.project} · 위 변경 사항을 {action}합니다."):
            self.api(op, project=self.project, id=record, approved=True)
            say(action + " 완료")

    def one_shot(self, op, arg):
        if arg not in ("", "on", "off"):
            raise ValueError(f"/{op} 또는 /{op} off를 입력하세요.")
        if arg == "off":
            setattr(self, op, False)
            return self.status()
        if op == "qmd":
            mode = "agent" if self.mode == "agent" else "docs"
            text = "QMD에 다음 질문을 보내 로컬 색인을 조회합니다. 첫 사용 시 패키지를 받을 수 있습니다."
        else:
            if not self.project:
                raise ValueError("/project 절대경로 명령으로 작업 폴더를 먼저 연결하세요.")
            mode = "agent" if self.mode == "agent" else "code"
            text = (f"{self.project}에서 Serena로 심볼을 조회합니다. 질문에서 함수명을 백틱으로 감싸세요. "
                    "Serena와 언어 서버가 설치되거나 실행될 수 있습니다.")
        if approve(f"{mode} 모드 · {text}"):
            if mode != self.mode:
                self.set_mode(mode)
            setattr(self, op, True)
            self.status()

    def tool(self, name, arg):
        if not arg:
            raise ValueError("도구에 전달할 경로나 텍스트를 입력하세요.")
        key = ("path" if name in ("docling","whisper") else "url" if name in ("playwright","crawl4ai")
               else "text" if name=="piper" else "query")
        if name in ("playwright","crawl4ai","searxng") and not approve("외부 조회 · "+arg):
            return
        say("도구 실행 중 · 처음에는 실행 환경과 모델을 받을 수 있습니다.")
        result = self.run("tool", action=name, **{key:arg})
        say(result["text"])
        if name=="piper":
            audio = decode_wav(result["audio"])
            if os.name=="nt":
                import winsound
                winsound.PlaySound(audio,winsound.SND_MEMORY)
            else:
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".wav",delete=False) as output:
                    output.write(audio)
                say("WAV 저장 · "+output.name)
        elif name!="mem0" and approve("결과를 자료함에 저장하고 이 대화에 첨부합니다."):
            item = self.api("save",title=name+" · "+Path(arg).name[:120],kind=name,body=result["text"])
            self.ids = [*self.ids[:19],item["id"]]
            say("자료 첨부 · "+str(item["id"]))

    def additions(self, op, arg):
        if op=="image":
            if not arg or arg=="off":
                self.image = ""
                return say("이미지 첨부 해제")
            if self.model=="glimmer":
                raise ValueError("이미지는 Qwen4 또는 미스트랄에서 사용하세요.")
            append = arg.startswith('+')
            path = Path(arg.removeprefix('+').strip().strip('"')).expanduser()
            if (not path.is_file() or path.stat().st_size>6*1024**2 or
                    path.suffix.lower() not in (".png",".jpeg",".jpg")):
                raise ValueError("6 MiB 이하의 PNG 또는 JPEG 파일을 지정하세요.")
            mime = "png" if path.suffix.lower()==".png" else "jpeg"
            value = "data:image/"+mime+";base64,"+base64.b64encode(path.read_bytes()).decode()
            if append and self.image:
                previous = self.image if isinstance(self.image,list) else [self.image]
                import vision
                vision.validate(self.model, [*previous,value])
                self.image = [*previous,value]
            else:
                self.image = value
            say("다음 한 번만 첨부 · "+path.name)
        elif op=="files":
            if not self.project:
                raise ValueError("프로젝트를 먼저 연결하세요.")
            self.paths = self.api("files",project=self.project)["paths"]
            for path in self.paths:
                if arg.casefold() in path.casefold():
                    say(file_tag(path))
        elif op=="remember":
            if arg:
                self.api("memory_save",text=arg)
            self.refresh()
            for item in self.state["memories"]:
                say(str(item["id"])+" · "+item["text"])
            if not self.state["memories"]:
                say("저장한 공통 기억이 없습니다.")
        elif op=="forget":
            if arg.isdecimal() and approve("공통 기억 "+arg+" 삭제"):
                self.api("memory_delete",id=int(arg))
                say("삭제했습니다.")
        elif op=="recall":
            if arg not in ("on","off","mem0"):
                raise ValueError("/recall on|off|mem0")
            self.api("prefs",memory=arg!="off",mem0=arg=="mem0")
            self.refresh()
            self.status()
        elif op=="compact":
            if not self.thread:
                raise ValueError("먼저 대화를 시작하세요.")
            self.compact = not self.compact
            say("다음 질문에 요약합니다." if self.compact else "요약을 취소했습니다.")
        elif op=="context":
            info = self.api("history",thread=self.thread)
            context = info["context"]
            say(f"저장 문맥 {context['bytes']/1024:.1f} KiB / {context['limit']/1024**2:.0f} MiB")
            for turn in info["turns"]:
                say(f"{turn['id']} · {turn['model']} · {turn['question'][:80]}")
        elif op=="branch":
            number,_,question = arg.partition(" ")
            if not number.isdecimal() or int(number)<1 or not question:
                raise ValueError("/branch 질문번호 수정한질문")
            self.chat(question,branch=int(number))

    def command(self, line):
        if not line.startswith("/") or line.startswith("//"):
            self.chat(line[1:] if line.startswith("//") else line)
            return
        op, _, arg = line[1:].partition(" ")
        arg = arg.strip()
        if op == "quit":
            return False
        if op == "help":
            say(HELP)
        elif op == "speak":
            if arg not in ("on", "off"):
                raise ValueError("/speak on 또는 /speak off를 입력하세요.")
            self.voice = None
            if arg == "on":
                if sys.platform != "win32":
                    raise ValueError("문장별 낭독은 Windows에서 지원합니다.")
                model = self.state.get("prefs", {}).get("piper", "")
                if approve("다음 답변 한 번만 생성 중 소리 내어 읽습니다. Ctrl+C로 중지합니다. "
                           "오프라인 Piper · " + (model or "기본 캐시의 한국어 음성")):
                    self.voice = model
            say("다음 답변을 낭독합니다." if self.voice is not None else "낭독을 껐습니다.")
        elif op == 'once':
            if not arg:
                raise ValueError('한 번만 보낼 질문을 입력하세요.')
            say('제어센터 대화·성능 기록, 기억과 첨부를 사용하지 않습니다. 터미널 기록과 엔진 캐시는 별도입니다.')
            say(self.run('temporary',question=arg,model=self.model,effort=self.effort)['text'])
        elif op == 'probe':
            if approve('현재 모델에 합성 질문을 보내 기능을 확인합니다. 대화에는 저장하지 않으며 모델 캐시가 바뀔 수 있습니다.'):
                say(json.dumps(self.run('probe',model=self.model,approved=True),ensure_ascii=False,indent=2))
        elif op == 'capabilities':
            say(json.dumps(self.api('capabilities'),ensure_ascii=False,indent=2))
        elif op == 'queue':
            state = self.api('queue', action='list')
            for row in state['items']:
                say(f"{row['model']} · {row['pathway']} · {row['count']}문항 · {row['status']} · 우선순위 {row['priority']}")
            pending = next((r for r in state['items'] if r['status']=='waiting'),None)
            if not pending:
                say('대기 중인 평가가 없습니다.')
            elif arg == 'next' and approve(f"{MODELS[pending['model']]}에서 {pending['count']}문항을 실행합니다."):
                item = self.api('queue',action='next',approved=True,id=pending['id'],after=state['after'])
                say(self.run('evaluate',_job_id=item['id'])['text'])
        elif op == "route":
            item = self.api('recommend', question=arg)
            say(f"{MODELS[item['model']]} · {item['effort']} · {item['basis']}")
        elif op == 'note':
            self.api('memory_save', text=arg, pinned=False)
            say('관련된 질문에만 사용하도록 저장했습니다.')
        elif op == 'lookup':
            if not self.ids:
                raise ValueError('공유 자료를 먼저 선택하세요.')
            for hit in self.api('retrieve',query=arg,ids=self.ids)['hits']:
                say(f"{hit['title']} {hit['line']}~{hit['end_line']}행 · {hit['quote']}")
        elif op == 'table':
            if len(self.ids) != 1:
                raise ValueError('계산할 공유 자료 한 개를 선택하세요.')
            say(self.api('table_preview',id=self.ids[0],question=arg)['summary'])
        elif op == 'adapter':
            if not arg:
                say(json.dumps(self.api('qwen_adapters'),ensure_ascii=False,indent=2))
            elif arg in ('stock','r16','v2-r32','v3-main','v3-focus'):
                self.qwen_profile = {'adapter':arg}
                say('Qwen4 요청 설정 · '+arg+' · 실제 적용은 요청 시 확인합니다.')
            else:
                raise ValueError('지원하는 어댑터를 확인하세요.')
        elif op == 'compare':
            if not arg:
                raise ValueError('비교할 질문을 입력하세요.')
            if approve('모델을 순서대로 바꿔 질문과 선택 자료를 비교·검토하고 이전 모델을 복원합니다.'):
                value = self.run('compare',question=arg,ids=list(self.ids),approved=True,synthesize=True)
                for row in value['results']:
                    say(MODELS[row['model']]+' · '+(row.get('answer') or row.get('error','')))
                if value.get('synthesis'):
                    say('교차 검토 · '+value['synthesis']['answer'])
                for warning in value.get('warnings',[]):
                    say(warning)
        elif op == "model":
            self.choose_model(arg)
        elif op == "threads":
            self.refresh()
            for row in self.state["threads"]:
                say(f"{row['id']} · {row['title']}")
            if not self.state["threads"]:
                say("저장된 대화가 없습니다.")
        elif op == "resume":
            if not arg.isdecimal() or int(arg) < 1:
                raise ValueError("/threads에서 대화 번호를 확인하세요.")
            self.resume(int(arg))
        elif op == "project":
            self.connect(arg)
        elif op in ("memory", "review", "apply", "undo", "test"):
            self.project_action(op, arg)
        elif op == "qmd-index":
            if not arg:
                info=self.api("qmd_status",project=self.project)
                say('재색인 필요 · '+info['reason'] if info.get('stale') else 'QMD 색인 · '+(info.get('folder') or '연결한 색인 없음'))
            elif approve("선택한 폴더의 Markdown 파일을 이 프로젝트에 색인합니다. 처음에는 도구와 임베딩 모델을 내려받습니다."):
                row=self.run("tool",action="qmd_index",path=arg.strip('"'),project=self.project)
                say(row['text'])
        elif op in ("qmd", "serena"):
            self.one_shot(op, arg)
        elif op == "attach":
            if not arg:
                for row in self.api("find", query="")["items"]:
                    say(f"{row['id']} · {row['title']}")
            else:
                ids = [] if arg == "clear" else list(dict.fromkeys(map(int, arg.split())))
                if len(ids) > 20 or any(n < 1 for n in ids):
                    raise ValueError("자료 번호를 최대 20개까지 입력하세요.")
                self.ids = ids
            say(f"선택한 자료 · {self.ids or '없음'}")
        elif op in ("image","files","remember","forget","recall","compact","context","branch"):
            self.additions(op,arg)
        elif op in ("docling","whisper","piper","mem0","searxng","crawl4ai","playwright"):
            self.tool(op,arg)
        elif op == "web":
            general = arg.startswith("--general ")
            provider = self.state.get("prefs",{}).get("provider","auto")
            if arg.startswith("--") and not general:
                option,_,arg = arg.partition(" ")
                provider = option[2:]
                if provider not in ("wiki","duckduckgo","searxng","auto"):
                    raise ValueError("검색 서비스를 확인하세요.")
            query = arg.removeprefix("--general ").strip()
            self.web = ""
            if query and query != "off":
                if len(query) > 250 or query == "--general":
                    raise ValueError("외부 검색어를 1~250자로 입력하세요.")
                provider = "위키백과와 DuckDuckGo" if general else provider
                if approve(f"다음 질문 때 {provider}로 보낼 검색어 · {query}"):
                    self.set_mode("research")
                    self.web = query
                    self.general = general
                    self.provider = "" if general else provider
            self.status()
        elif op in ("mode", "effort", "status", "limit", "new"):
            if op == "mode":
                self.set_mode(arg)
            elif op == "effort":
                if not arg:
                    say("추론 강도 선택 · " + " / ".join(self.profile["efforts"]))
                    return self.status()
                if arg not in self.profile["efforts"]:
                    raise ValueError("추론 강도 선택 · " + " / ".join(self.profile["efforts"]))
                self.effort = arg
            elif op == "new":
                self.new()
            elif op == "limit":
                value = None if arg == "auto" else int(arg)
                if value and not 128 <= value <= 131072:
                    raise ValueError("0 또는 128~131072 사이로 입력하세요.")
                self.limit = value
            else:
                self.refresh()
            self.status()
        else:
            say("명령을 확인하세요. /help로 사용법을 볼 수 있습니다.")


def main():
    parser = argparse.ArgumentParser(description="실행 중인 Model Desk 2.2에 연결합니다.")
    parser.add_argument("--port", type=int, default=18943)
    args = parser.parse_args()
    try:
        desk = Terminal(Client(args.port))
    except (ValueError, RuntimeError) as exc:
        say(exc)
        return 1
    say("Model Desk 2.2 · 웹과 대화를 공유합니다. /help 도움말 · /quit 종료")
    desk.status()
    read = reader(desk)
    while True:
        try:
            line = read(f"\n{desk.model} · {desk.mode} > ").strip()
            if line and desk.command(line) is False:
                break
        except EOFError:
            break
        except KeyboardInterrupt:
            say("\n입력을 취소했습니다.")
        except (RuntimeError, ValueError, OSError) as exc:
            say(exc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
