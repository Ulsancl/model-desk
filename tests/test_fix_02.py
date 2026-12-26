"""이전 평가의 취소 요청이 재개 후 도착하는 순서를 모의 작업으로 재현한다."""
import threading
import unittest
from types import SimpleNamespace

from job_queue import EvaluationQueue


class QueueCancellationTests(unittest.TestCase):
    def setUp(self):
        self.desk = SimpleNamespace(
            lock=threading.RLock(), closing=False, cfg={}, job={}, cancel=threading.Event(),
            status=lambda model: {"owned": True, "online": True}, submit=self.submit,
        )
        self.queue = EvaluationQueue(self.desk)
        item = self.queue.dispatch(dict(action="add", request=dict(
            model="qwen", effort="high", cases=[{"question": "모의 질문"}])))["item"]
        self.key = item["id"]

    def submit(self, op, request):
        job_id = "second" if self.desk.job else "first"
        self.desk.cancel = threading.Event()
        self.desk.job = dict(id=job_id, op=op, active=True)
        return {"id": job_id}

    def test_delayed_cancel_after_resume(self):
        first = self.queue.dispatch(dict(action="next", approved=True, after=None))
        cancel = dict(action="cancel", id=self.key, job_id=first["id"])
        self.queue.dispatch(cancel)
        self.assertTrue(self.desk.cancel.is_set())
        self.desk.job.update(active=False, result={"cancelled": True})
        self.queue.finished(self.desk.job)
        resumed = self.queue.dispatch(dict(action="resume", id=self.key))["item"]
        self.assertEqual(resumed["status"], "waiting")
        self.assertIsNone(resumed["job_id"])

        with self.assertRaises(ValueError):
            self.queue.dispatch(cancel)
        self.assertEqual(self.queue.dispatch({})["items"], [resumed])
        second = self.queue.dispatch(dict(action="next", approved=True, after=first["id"]))
        with self.assertRaises(ValueError):
            self.queue.dispatch(cancel)
        self.assertFalse(self.desk.cancel.is_set())
        self.queue.dispatch(dict(cancel, job_id=second["id"]))
        self.assertTrue(self.desk.cancel.is_set())

    def test_waiting_cancel_accepts_only_missing_or_null_job_id(self):
        cancel = dict(action="cancel", id=self.key)
        for invalid in ("other", "", False, 0):
            with self.subTest(job_id=invalid), self.assertRaises(ValueError):
                self.queue.dispatch(dict(cancel, job_id=invalid))
        for request in (cancel, dict(cancel, job_id=None)):
            self.assertEqual(self.queue.dispatch(request)["item"]["status"], "cancelled")
            self.queue.dispatch(dict(action="resume", id=self.key))
        self.assertFalse(self.desk.cancel.is_set())
