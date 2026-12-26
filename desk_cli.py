"""Interactive Model Desk client. Only the running center touches models and files."""
from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
import time

MODELS = {"qwen": "Qwen4", "mistral": "Mistral 5 Nano", "glimmer": "Glimmer 1.5"}
MODES = ("chat", "deep", "code", "research", "docs", "agent")
TESTS = ("syntax", "unittest", "pytest", "node")
HELP = """질문을 입력하면 웹과 같은 대화 기록에 저장됩니다. 생성 중 Ctrl+C로 중지합니다.
  /model [qwen|mistral|glimmer]       상태 보기 또는 모델 선택 및 시작
  /mode chat|deep|code|research|docs|agent
  /effort [강도]                     모델별 추론 강도 보기 또는 선택
  /limit 0|128~131072|auto           출력 상한 설정 (0은 엔진 기본, auto는 웹 설정)
  /threads   /resume 번호   /new     최근 대화, 이어서 대화, 새 대화
  /attach [자료 번호들|clear]        공유 자료함 보기, 선택 또는 해제
  /project [절대 경로|off]           작업 폴더 보기, 연결 또는 해제
  /memory [메모|clear]               프로젝트 메모 조회, 교체 또는 삭제
  /web [--general] 검색어            다음 질문에 한 번만 위키백과 검색 사용
  /web off                          검색 취소 (--general은 DuckDuckGo도 사용)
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
        self.limit = None
        self.new()
        self.set_mode("chat")

    def refresh(self):
        self.state = self.api("state")
        if "profiles" not in self.state:
            raise RuntimeError("Model Desk 2.0 제어센터를 실행하세요.")

    @property
    def profile(self):
        return self.state["profiles"][self.model]

    def new(self):
        self.thread = 0
        self.ids = []
        self.record = ""
        self.clear_tools()

    def clear_tools(self):
        self.web = ""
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
        if self.web:
            say("다음 외부 검색어 · " + self.web)
        if self.qmd or self.serena:
            say("다음 질문에서 한 번 사용 · " + " + ".join(
                k for k, enabled in (("QMD", self.qmd), ("Serena", self.serena)) if enabled))

    def run(self, op, **payload):
        token = self.api(op, **payload)["id"]
        cursor = steps = 0
        interrupted = False
        while True:
            try:
                job = self.api("job", id=token, cursor=cursor)
                if job.get("id") != token:
                    raise RuntimeError("다른 작업이 시작됐습니다. /threads에서 기록을 확인하세요.")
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
                    return result
                time.sleep(.12 if op == "chat" else .5)
            except KeyboardInterrupt:
                if op != "chat" or interrupted:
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

    def chat(self, question):
        options = {"web_query": self.web, "web_general": bool(self.web and self.general),
                   "qmd": self.qmd, "serena": self.serena}
        self.clear_tools()  # One explicit search only, even on error or cancellation.
        self.refresh()
        if not self.state["models"][self.model]["online"]:
            raise ValueError(f"먼저 /model {self.model} 명령으로 모델을 시작하세요.")
        request = dict(model=self.model, question=question, thread=self.thread, ids=self.ids,
                       project=self.project, mode=self.mode, effort=self.effort, options=options)
        if self.limit is not None:
            request["max_tokens"] = self.limit
        say(f"{MODELS[self.model]} · 생성 중 Ctrl+C로 중지")
        result = self.run("chat", **request)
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
        elif op == "web":
            general = arg.startswith("--general ")
            query = arg.removeprefix("--general ").strip()
            self.web = ""
            if query and query != "off":
                if len(query) > 250 or query == "--general":
                    raise ValueError("외부 검색어를 1~250자로 입력하세요.")
                provider = "위키백과와 DuckDuckGo" if general else "위키백과"
                if approve(f"다음 질문 때 {provider}로 보낼 검색어 · {query}"):
                    self.set_mode("research")
                    self.web = query
                    self.general = general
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
    parser = argparse.ArgumentParser(description="실행 중인 Model Desk 2.0에 연결합니다.")
    parser.add_argument("--port", type=int, default=18943)
    args = parser.parse_args()
    try:
        desk = Terminal(Client(args.port))
    except (ValueError, RuntimeError) as exc:
        say(exc)
        return 1
    say("Model Desk 2.0 · 웹과 대화를 공유합니다. /help 도움말 · /quit 종료")
    desk.status()
    while True:
        try:
            line = input(f"\n{desk.model} · {desk.mode} > ").strip()
            if line and desk.command(line) is False:
                break
        except EOFError:
            break
        except KeyboardInterrupt:
            say("\n입력을 취소했습니다.")
        except (RuntimeError, ValueError) as exc:
            say(exc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
