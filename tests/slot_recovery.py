"""T39 모의 전용. model-desk에서 python -B tests/slot_recovery.py --repeat 20

Desk의 취소 신호부터 다음 요청을 단일 슬롯 모의 엔진이 읽기까지 측정한다.
대기 시험에서는 취소가 대기열에서 빠지는 것을 관측한 뒤 정상 요청을 끝낸다.
따라서 대기 p95에는 대기열의 연결 확인 주기와 정상 요청의 종료 시간도 포함된다.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import perf_counter_ns, monotonic, sleep
import argparse
import json
import math
import secrets
import sys
import threading


DESK = Path(__file__).resolve().parents[1]
M5 = DESK.parent / "mistral-5-nano-setup" / "Mistral-5-Nano-Fast"
SIZES = (1024, 4096, 65536)
STAGES = ("waiting", "before_first", "streaming")
CASES = [(size, stage) for size in SIZES for stage in STAGES]
LOCAL = ("127.0.0.1", 0)
TIMEOUT = 4
CHAT = "/v1/chat/completions"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def until(check, reason):
    end = monotonic() + TIMEOUT
    while not check():
        require(monotonic() < end, reason)
        sleep(.002)


def payload(role, size):
    # streaming.stream_chat이 추가하는 필드와 UTF-8 직렬화 비용도 포함한다.
    message = dict(role="user", content=role + ":모의")
    data = dict(model="mistral-5-nano-local", messages=[message])
    wire = dict(data, stream=True, stream_options={"include_usage": True})
    message["content"] += "x" * (size - len(json.dumps(wire, ensure_ascii=False).encode()))
    return data


class Trial:
    def __init__(self, size, stage):
        self.size, self.stage = size, stage
        self.started = {}
        self.visible = {}
        self.cancel = threading.Event()
        self.finish_control = threading.Event()
        self.disconnected = None
        self.controls = 0
        self.unexpected_stops = 0

    def request(self, role, proxy, streaming):
        def emit(event):
            if event.get("delta") == role:
                self.visible.setdefault(role, perf_counter_ns())

        normal = role != "target"
        try:
            result = streaming.stream_chat(
                proxy.server_port, payload(role, self.size), on_event=emit,
                cancel=threading.Event() if normal else self.cancel, timeout=TIMEOUT + 2,
                headers={"X-M5-Cancel-Stream": "1", "X-Test-ID": proxy.test_id})
            require(result["text"] == role + "-end", "정상 스트림이 잘렸습니다.")
        except Exception:
            if normal:
                self.unexpected_stops += 1
            raise
        if normal:
            self.controls += 1


class Worker(BaseHTTPRequestHandler):
    """HTTPServer가 한 번에 한 요청만 처리한다. 실모델이나 외부 주소는 없다."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(TIMEOUT)
        n = int(self.headers.get("Content-Length", 0))
        if self.path != CHAT or not 0 < n <= max(SIZES) + 1024:
            return self.send_error(400)
        data = json.loads(self.rfile.read(n))
        role = data["messages"][0]["content"].partition(":")[0]
        trial = self.server.trial
        if (role not in ("target", "control", "next") or role in trial.started
                or data.get("stream") is not True
                or data["messages"] != payload(role, trial.size)["messages"]):
            return self.send_error(400)
        trial.started[role] = perf_counter_ns()
        if role != "target" or trial.stage == "streaming":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.delta(role)
        if role == "target":
            # 정상 종료를 보내지 않는다. 프록시가 실제로 연결을 닫아야 슬롯이 빈다.
            try:
                if self.connection.recv(1) != b"":
                    return
            except ConnectionError:
                pass
            except TimeoutError:
                return
            trial.disconnected = perf_counter_ns()
            return
        if role == "control":
            if trial.stage == "waiting":
                if not trial.finish_control.wait(TIMEOUT + 1):
                    return
            else:
                sleep(.06)  # 정상 요청도 StreamWatch 확인 주기를 넘긴다.
        self.delta("-end")
        self.wfile.write(b"data: [DONE]\n\n")

    def delta(self, word):
        frame = {"choices": [{"delta": {"content": word}}]}
        self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def measure(trial, proxy, worker, pool, streaming):
    worker.trial = proxy.trial = trial
    sample = proxy.engine.generation_queue.sample
    before = sample()
    waiting = trial.stage == "waiting"
    control = pool.submit(trial.request, "control", proxy, streaming)
    try:
        if waiting:
            until(lambda: "control" in trial.visible, "정상 요청이 슬롯을 점유하지 못했습니다.")
        else:
            control.result(TIMEOUT)
            until(lambda: not sample()["serving"], "정상 요청 슬롯 미반환")
        target = pool.submit(trial.request, "target", proxy, streaming)
        if waiting:
            until(lambda: sample()["waiting"] == 1, "대기열 진입 실패")
        elif trial.stage == "before_first":
            until(lambda: "target" in trial.started, "첫 본문 전 요청 미도착")
        else:
            until(lambda: "target" in trial.visible, "첫 본문 미도착")
        require(sample()["serving"] and not target.done(), "취소 전 요청이 종료됐습니다.")
        stop = perf_counter_ns()
        trial.cancel.set()
        try:
            target.result(TIMEOUT)
        except streaming.Cancelled:
            client_done = perf_counter_ns()
        else:
            raise RuntimeError("Desk 취소 신호 누락")

        # 클라이언트가 취소를 확인하는 즉시 다음 질문을 보낸다.
        follow = pool.submit(trial.request, "next", proxy, streaming)
        if waiting:
            until(lambda: sample()["withdrawn"] == before["withdrawn"] + 1, "대기 취소 누락")
            released = perf_counter_ns()
            require(not control.done() and "target" not in trial.started, "대기 취소가 정상 요청에 영향")
            trial.finish_control.set()
            control.result(TIMEOUT)
        follow.result(TIMEOUT)
        until(lambda: not sample()["serving"] and not sample()["waiting"], "슬롯 미반환")
        after = sample()
        require(after["withdrawn"] - before["withdrawn"] == int(waiting) and
                after["completed"] - before["completed"] == (2 if waiting else 3),
                "대기 취소 또는 완료 건수 불일치")
        if not waiting:
            require(trial.disconnected is not None, "모의 엔진 연결 종료 누락")
            released = trial.disconnected
        require(("target" in trial.visible) == (trial.stage == "streaming"), "취소 단계 불일치")
        started = trial.started["next"]
        visible = trial.visible["next"]
        require(stop < released <= started <= visible and stop < client_done <= started,
                "취소 확인, 슬롯 반환 또는 다음 요청 시간 순서 오류")
        return dict(client_cancel_ms=(client_done - stop) / 1e6,
                    release_ms=(released - stop) / 1e6, next_start_ms=(started - stop) / 1e6,
                    next_delta_ms=(visible - stop) / 1e6, controls=trial.controls,
                    unexpected_stops=trial.unexpected_stops)
    finally:
        trial.cancel.set()
        trial.finish_control.set()


def summarize(samples, repeat):
    require(set(samples) == set(CASES), "측정 조건 누락")
    results = []
    for size, stage in CASES:
        rows = samples[size, stage]
        require(len(rows) == repeat and repeat >= 2, "반복 측정 누락")
        require(all(row["controls"] == 2 and row["unexpected_stops"] == 0 for row in rows),
                "정상 요청 미완료")
        p95 = {}
        for key in ("client_cancel_ms", "release_ms", "next_start_ms", "next_delta_ms"):
            values = [row[key] for row in rows]
            require(all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values),
                    "시간 측정 누락")
            p95[key] = sorted(values)[math.ceil(.95 * repeat) - 1]
        results.append(dict(body_bytes=size, stage=stage, p95=p95, samples=rows,
                            release_event="queue_withdrawn" if stage == "waiting" else "worker_disconnect"))
    return dict(mock=True, model_loaded=False, proxy="M5 turbolong", repeat=repeat,
                controls=sum(r["controls"] for rows in samples.values() for r in rows),
                unexpected_stops=sum(r["unexpected_stops"] for rows in samples.values() for r in rows),
                cases=results)


def run(repeat):
    require(type(repeat) is int and 2 <= repeat <= 100, "반복 횟수는 2~100 사이 정수입니다.")
    # 독립 CLI 프로세스에서만 두 저장소의 모듈 경로를 합친다.
    for file in ("center/host_code.py", "center/m5_admission.py", "web.py", "runtime.py"):
        require((M5 / file).is_file(), f"M5 소스 누락 {file}")
    sys.path[:0] = [str(DESK), str(M5 / "center")]
    import streaming
    import host_code

    class Proxy(host_code.Handler):
        def do_GET(self):
            self.send_error(404)

        def do_POST(self):
            if (self.path != CHAT or self.headers.get("X-Test-ID") != self.server.test_id
                    or self.headers.get("Content-Length") != str(self.server.trial.size)
                    or self.headers.get("X-M5-Cancel-Stream") != "1"):
                return self.send_error(400)
            return super().do_POST()

    class Engine:
        profile = "turbolong"
        local_images = False

        @contextmanager
        def acquire(self, mode):
            yield worker.server_port, mode, "mock"

    samples = {case: [] for case in CASES}
    with (serving(HTTPServer(LOCAL, Worker)) as worker,
          serving(host_code.web.Server(LOCAL, Proxy)) as proxy, ThreadPoolExecutor(3) as pool):
        proxy.test_id = secrets.token_hex(16)
        proxy.engine = Engine()
        proxy.engine.generation_queue = host_code.GenerationQueue()
        for i in range(repeat):
            for case in CASES:
                trial = Trial(*case)
                try:
                    samples[case].append(measure(trial, proxy, worker, pool, streaming))
                except Exception as exc:
                    raise RuntimeError(f"{case} {i + 1}회차 실패, 정상 요청 중단 "
                                       f"{trial.unexpected_stops}건") from exc
    return summarize(samples, repeat)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=20, help="조건별 반복 횟수 (2~100)")
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):  # M5 대기열 진단과 모의 JSON을 분리한다.
        report = run(args.repeat)
    print(json.dumps(report, allow_nan=False))
