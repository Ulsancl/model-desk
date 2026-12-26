"""Temporary Desk and fake engines. No model launch, user database or network I/O."""
import json
import threading
import time
import unittest
from unittest.mock import patch

import test_desk


def request(n=2):
    return dict(model="qwen", effort="high",
                cases=[dict(qa_id=str(i), question=f"모의 문항 {i}", answer="비밀 정답") for i in range(n)])


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_desk.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.desk = self.fixture.desk
        self.fixture.owned.add("qwen")

    def call(self, action, **params):
        return self.desk.dispatch("queue", dict(action=action, **params))

    def add(self, n=2, priority=0, **overrides):
        return self.call("add", request={**request(n), **overrides}, priority=priority)["item"]

    def begin(self, **more):
        return self.call("next", approved=True, after=self.call("list")["after"], **more)

    def wait(self, task):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.desk.dispatch("job", dict(id=task["id"]))
            self.assertEqual(job["id"], task["id"])
            if not job["active"]:
                return job["result"]
            time.sleep(0.005)
        self.fail("queue worker timed out")

    def test_fair_manual_order_and_summary_excludes_contents(self):
        source = request()
        a = self.call("add", request=source)["item"]
        b = self.add(priority=3)
        c = self.add(priority=3)
        source["cases"].clear()
        view = self.call("list")
        self.assertEqual([i["id"] for i in view["items"]], [b["id"], c["id"], a["id"]])
        self.assertNotIn("모의 문항", str(view))
        self.assertNotIn("비밀 정답", str(view))
        self.assertFalse(self.desk.job)
        self.call("priority", id=a["id"], priority=9)
        with self.assertRaises(ValueError):
            self.begin(id=b["id"])
        task = self.begin(id=a["id"])
        self.assertEqual(task["queue_id"], a["id"])
        result = self.wait(task)
        self.assertEqual(len(json.loads(result["text"])), 2)
        self.assertTrue(result["checkpoint"])
        self.assertEqual(len(self.fixture.calls), 2)
        self.assertNotIn("비밀 정답", str(self.fixture.calls))
        self.assertCountEqual([e["status"] for e in self.call("list")["items"]], ["waiting","waiting","done"])
        self.assertEqual(self.call("clear"), {"removed": 1})
        self.assertEqual(len(self.call("list")["items"]), 2)
        self.assertEqual(self.call("remove", id=c["id"]), {"removed": 1})
        self.assertFalse(self.desk.db.summary()["threads"])

    def test_invalid_and_unapproved_requests_do_not_take_slot(self):
        for bad in ({"model": "missing"}, {"effort": "max"}, {"cases": []}, {"cases": [{}]},
                    {"pathway": "web"}, {"material": True}, {"qwen_profile": {"adapter": "unknown"}},
                    {"cases": [{"question": "a", "qa_id": 1}, {"question": "b", "qa_id": 1}]},
                    {"cases": [{"question": "a", "context": [1]}]},
                    {"cases": [{"question": "a", "bundle_id": "shared"}]},
                    {"cases": [{"question": "a", "answer": float("nan")}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.add(**bad)
        for number in (-1, True, 10):
            with self.assertRaises(ValueError):
                self.add(priority=number)
        self.add()
        for kwargs in ({"after": None}, {"approved": 1, "after": None}, {"approved": True},
                       {"approved": True, "after": "old"}):
            with self.assertRaises(ValueError):
                self.call("next", **kwargs)
        self.assertFalse(self.desk.job)
        self.fixture.hosts.chat.assert_not_called()

    def test_size_limits_and_waiting_cancel_resume(self):
        with patch("job_queue._MAX_REQUEST", 10), self.assertRaises(ValueError):
            self.add()
        with patch("job_queue._MAX_TOTAL", 10), self.assertRaises(ValueError):
            self.add()
        item = self.add()
        with patch("job_queue._MAX_ITEMS", 1), self.assertRaises(ValueError):
            self.add()
        self.assertEqual(self.call("cancel", id=item["id"])["item"]["status"], "cancelled")
        with self.assertRaises(ValueError):
            self.begin()
        self.assertEqual(self.call("resume", id=item["id"])["item"]["status"], "waiting")
        self.assertFalse(self.desk.job)

    def test_external_or_disconnected_models_are_never_started_or_adopted(self):
        self.add()
        self.fixture.owned.clear()
        for online in (False, True):
            if online:
                self.fixture.external.add("qwen")
            with self.assertRaisesRegex(ValueError, "직접 실행"):
                self.begin()
        self.fixture.hosts.start.assert_not_called()
        self.fixture.hosts.stop.assert_not_called()
        self.fixture.hosts.chat.assert_not_called()

    def test_cancel_seventh_resume_without_duplicate_or_wrong_job(self):
        entered = threading.Event()
        seen = []
        def respond(name, messages, *args, **kw):
            seen.append(messages[-1]["content"])
            if len(seen) == 7:
                entered.set()
                if not kw["cancel"].wait(4):
                    raise RuntimeError("cancellation missing")
            return dict(text="모의")
        self.fixture.hosts.chat.side_effect = respond
        item = self.add(n=10)
        task = self.begin()
        self.assertTrue(entered.wait(3))
        for action in ("priority", "remove", "cancel", "resume"):
            with self.assertRaises(ValueError):
                self.call(action, id=item["id"], job_id="other", priority=9)
        self.assertFalse(self.desk.cancel.is_set())
        self.assertEqual(self.call("clear")["removed"], 0)
        with self.assertRaises(ValueError):
            self.begin()
        self.call("cancel", id=item["id"], job_id=task["id"])
        self.assertTrue(self.wait(task)["cancelled"])
        self.call("resume", id=item["id"])
        resumed = self.begin()
        self.assertNotEqual(resumed["id"], task["id"])
        self.assertEqual(len(json.loads(self.wait(resumed)["text"])), 10)
        self.assertEqual(len(seen), 11)
        self.assertEqual(seen[6], seen[7])
        self.assertNotIn("비밀 정답", str(seen))

    def test_chat_owns_slot_and_stale_client_cannot_overwrite_it(self):
        item = self.add()
        old = self.call("list")["after"]
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def respond(*args, **kwargs):
            entered.set()
            release.wait(4)
            return dict(text="대화 완료")
        self.fixture.hosts.chat.side_effect = respond
        chat = self.desk.dispatch("chat", dict(model="qwen", question="대화 먼저", effort="high"))
        self.assertTrue(entered.wait(3))
        with self.assertRaises(ValueError):
            self.begin()
        self.call("cancel", id=item["id"])
        self.assertFalse(self.desk.cancel.is_set())
        release.set()
        self.assertIn("thread", self.wait(chat))
        self.call("resume", id=item["id"])
        with self.assertRaisesRegex(ValueError, "새로고침"):
            self.call("next", after=old, approved=True)
        self.assertEqual(self.desk.job["id"], chat["id"])

    def test_engine_replaced_after_first_case_blocks_further_calls(self):
        def replace(*args, **kwargs):
            self.fixture.owned.clear()
            self.fixture.external.add("qwen")
            return dict(text="1")
        self.fixture.hosts.chat.side_effect = replace
        item = self.add()
        self.assertIn("error", self.wait(self.begin()))
        self.assertEqual(self.fixture.hosts.chat.call_count, 1)
        self.assertEqual(self.call("list")["items"][0]["status"], "failed")
        self.call("resume", id=item["id"])
        self.fixture.external.clear()
        self.fixture.owned.add("qwen")
        self.fixture.hosts.chat.side_effect = self.fixture.reply
        self.assertEqual(len(json.loads(self.wait(self.begin())["text"])), 2)
        self.assertEqual(self.fixture.hosts.chat.call_count, 2)

    def test_configuration_or_deleted_material_invalidates_submission(self):
        self.add()
        self.desk.cfg["max_tokens"] = 77
        with self.assertRaisesRegex(ValueError, "설정"):
            self.begin()
        self.call("remove", id=self.call("list")["items"][0]["id"])
        material = self.desk.db.save("검사", "문서 본문", "note")["id"]
        self.add(material=material)
        self.desk.db.delete("materials", material)
        with self.assertRaises(ValueError):
            self.begin()
        self.assertFalse(self.desk.job)

    def test_concurrent_next_only_one_submission_and_close_releases_worker(self):
        self.add()
        self.add()
        entered = threading.Event()
        def respond(*args, **kw):
            entered.set()
            kw["cancel"].wait(4)
            return dict(text="중단")
        self.fixture.hosts.chat.side_effect = respond
        barrier = threading.Barrier(3)
        outcomes = []
        def start():
            barrier.wait()
            try:
                outcomes.append(self.call("next", approved=True, after=None))
            except ValueError:
                outcomes.append(None)
        threads = [threading.Thread(target=start) for _ in range(2)]
        for worker in threads:
            worker.start()
        barrier.wait()
        for worker in threads:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(sum(r is not None for r in outcomes), 1)
        self.assertTrue(entered.wait(3))
        self.assertTrue(self.desk.queue.close(timeout=2))
        self.assertFalse(self.desk.job["active"])
        self.assertEqual(self.fixture.hosts.chat.call_count, 1)
        with self.assertRaises(ValueError):
            self.call("list")
