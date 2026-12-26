"""한 번 승인한 웹 대화에만 적용하는 로컬 문장별 음성 합성."""
from __future__ import annotations

import secrets
import threading
import time
from collections import deque
from queue import Full, Queue

from integrations import Integrations


class WebVoice:
    MAX_AUDIO = 24*1024**2
    MAX_PACKETS = 10
    IDLE_SECONDS = 120

    def __init__(self, job_id, root, prefs):
        self.job_id = job_id
        self.key = secrets.token_urlsafe(24)
        self.tts = Integrations(root, piper_offline=True)
        self.prefs = {'piper':prefs.get('piper','')}
        self.input = Queue(maxsize=128)
        self.cancel = threading.Event()
        self.pending = deque()
        self.lock = threading.Condition()
        self.closed = self.done = False
        self.error = None
        self.bytes = 0
        self.last_access = time.monotonic()
        self.worker = threading.Thread(target=self._work,daemon=True)

    def feed(self, delta):
        with self.lock:
            if self.closed:
                return
            if delta is None:
                self.finish()
                return
            try:
                self.input.put_nowait(delta)
            except Full:
                self.stop('낭독이 답변 속도를 따라가지 못해 중단했습니다.')
            else:
                self.lock.notify_all()

    def finish(self):
        # 종료 표시는 입력 대기열의 빈 칸을 필요로 하지 않는다.
        with self.lock:
            self.closed = True
            self.lock.notify_all()

    def _clear_input(self):
        while not self.input.empty():
            self.input.get_nowait()
            self.input.task_done()

    def stop(self, reason=None):
        with self.lock:
            if self.cancel.is_set():
                return
            self.error = reason or self.error
            self.closed = self.done = True
            self.pending.clear()
            self.bytes = 0
            self._clear_input()
            self.cancel.set()
            self.lock.notify_all()

    def _watch_idle(self):
        # Piper 실행 중이거나 합성 완료 후 재생을 기다리는 동안에도 만료시킨다.
        with self.lock:
            while not self.done or self.pending:
                remaining = self.IDLE_SECONDS - (time.monotonic() - self.last_access)
                if remaining <= 0:
                    self.stop()
                    return
                self.lock.wait(remaining)

    def _deltas(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.closed or not self.input.empty())
                if self.input.empty():
                    return
                entry = self.input.get_nowait()
                self.input.task_done()
            yield entry

    def _work(self):
        try:
            if self.cancel.is_set():
                return
            threading.Thread(target=self._watch_idle, daemon=True).start()
            for packet in self.tts.speak_sentences(self._deltas(),self.prefs,self.cancel):
                audio = packet['audio']
                if not isinstance(audio,str) or not audio.startswith('data:audio/wav;base64,'):
                    raise ValueError('음성 형식 오류')
                if len(audio) > self.MAX_AUDIO:
                    self.stop('한 문장의 음성이 너무 깁니다. 문장을 나눠 주세요.')
                    return
                with self.lock:
                    # 재생 지연은 합성 스레드만 기다리게 한다. 답변 수신과 중지는 계속된다.
                    self.lock.wait_for(lambda: self.cancel.is_set() or (
                        self.bytes + len(audio) <= self.MAX_AUDIO and len(self.pending) < self.MAX_PACKETS))
                    if self.cancel.is_set():
                        return
                    self.pending.append(audio)
                    self.bytes += len(audio)
        except Exception:
            if not self.cancel.is_set():
                self.stop('낭독을 중단했습니다. 로컬 Piper 모델과 음성 실행 환경을 확인하세요.')
        finally:
            with self.lock:
                self.closed = self.done = True
                self._clear_input()
                self.lock.notify_all()

    def take(self, stop=False):
        with self.lock:
            now = time.monotonic()
            if stop or now - self.last_access >= self.IDLE_SECONDS:
                self.stop()
            elif not self.cancel.is_set():
                self.last_access = now
            audio = self.pending.popleft() if self.pending and not self.cancel.is_set() else None
            if audio:
                self.bytes -= len(audio)
                self.lock.notify_all()
            return dict(done=self.done and not self.pending,audio=audio,error=self.error)
