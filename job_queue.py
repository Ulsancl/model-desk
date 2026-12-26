"""Manual, in-memory evaluation queue sharing Desk's single job slot and RLock."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import secrets
import threading

from qwen_profiles import normalize_profile
from workflows import EFFORTS


_MAX_ITEMS = 16
_MAX_REQUEST = 8 * 1024**2
_MAX_TOTAL = 32 * 1024**2
_TERMINAL = ("done", "failed", "cancelled")


def _priority(value):
    if type(value) is not int or not 0 <= value <= 9:
        raise ValueError("우선순위는 0~9 사이의 정수입니다.")
    return value


def _encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("평가 요청의 JSON 형식을 확인하세요.") from None


def _validated(source):
    if not isinstance(source, dict):
        raise ValueError("평가 요청이 필요합니다.")
    model, effort = source.get("model"), source.get("effort")
    if not isinstance(model, str) or model not in EFFORTS or effort not in EFFORTS[model]:
        raise ValueError("평가 모델과 추론 강도를 확인하세요.")
    path = source.get("pathway", "model")
    if path not in ("model", "docs", "agent"):
        raise ValueError("평가 경로를 확인하세요.")
    material = source.get("material", 0)
    if type(material) is not int or not 0 <= material < 2**63:
        raise ValueError("공통 근거 문서 번호를 확인하세요.")
    cases = source.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 20:
        raise ValueError("한 번에 평가할 문항은 1~20개입니다.")
    seen = set()
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get("question"), str)
                or not case["question"].strip() or not isinstance(case.get("context", ""), str)):
            raise ValueError("평가 문항의 질문과 본문을 확인하세요.")
        key = case.get("qa_id")
        if key is not None:
            if type(key) not in (int, str) or not str(key).strip() or key in seen:
                raise ValueError("평가 문항 ID의 형식 또는 중복을 확인하세요.")
            seen.add(key)
        answer = case.get("answer", case.get("gold_answer", ""))
        answers = answer if isinstance(answer, list) else [answer]
        if not answers or any(type(a) not in (str, int, float, bool) for a in answers):
            raise ValueError("평가 답안 형식을 확인하세요.")
    # Do not inherit tool requests, switch flags, credentials or project paths.
    req = dict(model=model, effort=effort, cases=cases, material=material, pathway=path, resume=True)
    if source.get("qwen_profile") is not None:
        if model != "qwen":
            raise ValueError("Qwen4 전용 설정을 다른 모델에 사용할 수 없습니다.")
        req["qwen_profile"] = normalize_profile(source["qwen_profile"])
    raw = _encode(req)
    if len(raw) > _MAX_REQUEST:
        raise ValueError("평가 요청은 8 MiB 이하로 나누세요.")
    return json.loads(raw), len(raw)


@dataclass
class _Item:
    request: dict = field(repr=False)
    priority: int
    size: int
    scope: str = field(repr=False)
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    status: str = "waiting"
    job_id: str | None = None

    def public(self):
        r = self.request
        return dict(id=self.id, model=r["model"], effort=r["effort"], pathway=r["pathway"],
                    count=len(r["cases"]), priority=self.priority, status=self.status, job_id=self.job_id)


class EvaluationQueue:
    """No polling thread. One approved next action submits at most one evaluation."""
    def __init__(self, desk):
        self.desk = desk
        self._items = {}
        self._active = None
        self._closed = False
        self._idle = threading.Event()
        self._idle.set()

    def _scope(self, req):
        shared = self.desk.db.material(req["material"])["body"] if req["material"] else ""
        if shared and len({str(case.get("bundle_id")) for case in req["cases"]}) > 1:
            raise ValueError("공통 근거 문서에는 같은 bundle_id의 문항만 사용할 수 있습니다.")
        if any(c.get("bundle_id") and not (shared or c.get("context")) for c in req["cases"]):
            raise ValueError("별도 근거가 필요한 문항입니다. 공통 근거 문서를 선택하세요.")
        return hashlib.sha256(_encode([self.desk.cfg, shared])).hexdigest()

    def _ordered(self):
        # dict preserves submission order and sorted() keeps FIFO among equal priorities.
        return sorted(self._items.values(), key=lambda x: (x.status != "waiting", -x.priority))

    def _check_owner(self, model):
        state = self.desk.status(model)
        if (not state.get("owned") or not state.get("online") or state.get("external")
                or state.get("loading") or state.get("error")):
            raise ValueError("대기열은 Model Desk가 직접 실행한 준비 완료 모델만 사용합니다.")

    def guard(self, model):
        """Called by generate before each queued question, including after checkpoint recovery."""
        with self.desk.lock:
            current = self._active
            if current is None:
                return
            if (model != current.request["model"] or self.desk.job.get("id") != current.job_id
                    or self.desk.job.get("op") != "evaluate"):
                raise ValueError("평가 작업이 변경되었습니다.")
            if self._closed or self.desk.cancel.is_set():
                raise InterruptedError("평가를 중단했습니다.")
            self._check_owner(model)

    def _next(self, req):
        desk = self.desk
        if req.get("approved") is not True:
            raise ValueError("다음 평가 실행을 승인하세요.")
        if desk.job.get("active") or self._active:
            raise ValueError("진행 중인 작업이 끝난 뒤 다시 실행하세요.")
        if "after" not in req or req["after"] != desk.job.get("id"):
            raise ValueError("다른 창의 작업이 변경되었습니다. 대기열을 새로고침하세요.")
        selected = next((x for x in self._ordered() if x.status == "waiting"), None)
        if not selected:
            raise ValueError("실행 대기 중인 평가가 없습니다.")
        if "id" in req and req["id"] != selected.id:
            raise ValueError("평가 순서가 바뀌었습니다. 대기열을 다시 확인하세요.")
        if self._scope(selected.request) != selected.scope:
            raise ValueError("등록 후 설정이나 공통 자료가 변경되었습니다. 평가를 다시 등록하세요.")
        self._check_owner(selected.request["model"])
        # RLock covers selection, Desk.submit and ID binding. Even a cached response
        # cannot enter Desk's completion callback until this critical section ends.
        task = desk.submit("evaluate", json.loads(_encode(selected.request)))
        selected.job_id = task["id"]
        selected.status = "running"
        self._active = selected
        self._idle.clear()
        return dict(id=selected.job_id, queue_id=selected.id,
                    model=selected.request["model"], effort=selected.request["effort"])

    def _cancel(self, item, req):
        # 재개 시 항목 ID는 그대로이므로 이전 실행의 취소 요청을 구분한다.
        if item.status == "waiting" and req.get("job_id") is None:
            item.status = "cancelled"
        elif (item is self._active and item.status == "running"
              and req.get("job_id") == item.job_id == self.desk.job.get("id")
              and self.desk.job.get("op") == "evaluate" and self.desk.job.get("active")):
            self.desk.cancel.set()
            self.desk.job["cancelling"] = True
            item.status = "cancelling"
        else:
            raise ValueError("중지할 평가와 현재 작업 번호를 확인하세요.")

    def dispatch(self, req):
        if not isinstance(req, dict):
            raise ValueError("대기열 요청 형식을 확인하세요.")
        with self.desk.lock:
            if self._closed or self.desk.closing:
                raise ValueError("종료 중에는 대기열을 변경할 수 없습니다.")
            action = req.get("action", "list")
            if action == "list":
                return dict(items=[item.public() for item in self._ordered()], after=self.desk.job.get("id"))
            if action == "next":
                return self._next(req)
            if action == "add":
                if len(self._items) >= _MAX_ITEMS:
                    raise ValueError("대기열은 16개까지입니다. 완료된 항목을 먼저 정리하세요.")
                priority = _priority(req.get("priority", 0))
                data, size = _validated(req.get("request"))
                if size + sum(item.size for item in self._items.values()) > _MAX_TOTAL:
                    raise ValueError("대기열의 문항 데이터가 32 MiB를 넘습니다.")
                item = _Item(data, priority, size, self._scope(data))
                self._items[item.id] = item
                return {"item": item.public()}
            if action == "clear":
                ids = [key for key, item in self._items.items() if item.status in _TERMINAL]
                for key in ids:
                    self._items.pop(key)
                return {"removed": len(ids)}
            key = req.get("id")
            if not isinstance(key, str) or key not in self._items:
                raise ValueError("대기열 항목을 확인하세요.")
            item = self._items[key]
            if action == "cancel":
                self._cancel(item, req)
            elif action == "resume" and item.status in ("cancelled", "failed"):
                item.status = "waiting"
                item.job_id = None
            elif action == "priority" and item.status == "waiting":
                item.priority = _priority(req.get("priority"))
            elif action == "remove" and item is not self._active:
                del self._items[key]
                return {"removed": 1}
            else:
                raise ValueError("현재 평가 상태에서는 사용할 수 없는 작업입니다.")
            return {"item": item.public()}

    def finished(self, job):
        with self.desk.lock:
            item = self._active
            if (not item or item.job_id != job.get("id") or job.get("op") != "evaluate"
                    or job.get("active") or job is not self.desk.job):
                return
            result = job.get("result") or {}
            item.status = ("cancelled" if result.get("cancelled") else
                           "failed" if "error" in result or "text" not in result else "done")
            self._active = None
            self._idle.set()

    def close(self, timeout=5):
        """Cancel only our own evaluation. Let Desk's worker finish without holding its lock."""
        with self.desk.lock:
            self._closed = True
            active = self._active
            if (active and self.desk.job.get("id") == active.job_id
                    and self.desk.job.get("op") == "evaluate" and self.desk.job.get("active")):
                self.desk.cancel.set()
            self._items.clear()
        return self._idle.wait(timeout)
