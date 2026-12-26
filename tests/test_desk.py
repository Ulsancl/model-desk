"""Local desk integration tests using temporary SQLite and simulated engines."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import center
from guard import GLIMMER_FILES
from vault import Vault


class DeskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="모델 보관함 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        folders = {name: str(self.root / name) for name in center.MODELS}
        for path in folders.values():
            Path(path).mkdir()
        glimmer_dir = self.root / "glimmer"
        for rel in GLIMMER_FILES:
            path = glimmer_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"gufo.exe":"mock"}' if path.name == "verified.json" else "test",
                            encoding="utf-8")
        for name in ("run", "logs"):
            (glimmer_dir / name).mkdir()
        self.owned, self.external = set(), set()
        self.calls = []
        self.hosts, self.glimmer, self.tools = Mock(), Mock(), Mock()
        self.hosts.status.side_effect = lambda name, path: dict(
            installed=True, online=name in self.owned | self.external,
            owned=name in self.owned, detail="test")
        self.hosts.start.side_effect = lambda name, path: self.owned.add(name)
        self.hosts.stop.side_effect = lambda name, path: self.owned.remove(name)
        self.hosts.chat.side_effect = self.reply
        self.glimmer.start.side_effect = lambda path: self.owned.add("glimmer")
        self.glimmer.stop.side_effect = lambda: self.owned.remove("glimmer")
        self.glimmer.running.side_effect = lambda: "glimmer" in self.owned
        self.glimmer.chat.side_effect = lambda *a, **kw: self.reply("glimmer", *a, **kw)
        self.glimmer.bench_config.return_value = {"port": 19023, "api_key": "private-bench-key"}
        self.tools.status.return_value = {}
        self.tools.index_status.return_value = {"folder": "", "stale": False, "reason": ""}
        self.tools.run.return_value = "결과"
        with patch.object(center, "defaults", return_value=folders), \
             patch.object(center, "Hosts", return_value=self.hosts), \
             patch.object(center, "GlimmerBridge", return_value=self.glimmer), \
             patch.object(center, "SharedTools", return_value=self.tools):
            self.desk = center.Desk(self.root)
        self.addCleanup(self.desk.close)

    def reply(self, name, messages, effort, max_tokens, native=False, *, on_event=None, cancel=None):
        if on_event:
            on_event({'delta': '울산'})
        self.calls.append((name, messages, effort, max_tokens))
        return {"text": "울산", "prompt_tokens": 24, "completion_tokens": 2}

    def finish_job(self, task):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.desk.dispatch("job", {})
            self.assertEqual(job["id"], task["id"])
            if not job["active"]:
                self.assertNotIn("error", job["result"])
                return job
            time.sleep(0.01)
        self.fail("Desk job did not complete")

    def test_shared_materials_reach_all_models_and_history_survives_restart(self):
        pk = self.desk.dispatch("save", {"title": "현장 노트", "body": "항구는 울산에 있습니다."})["id"]
        self.desk.dispatch("save", {"title": "개인 노트", "body": "선택하지 않은 문장"})
        question = "항구가 어디에 있나요?"
        thread = 0
        for name in ("qwen", "mistral", "glimmer"):
            self.desk.execute("start", {"model": name, "switch": True})
            self.assertEqual(self.owned, {name})
            result = self.desk.execute("chat", dict(model=name, question=question,
                                                    thread=thread, ids=[pk, pk], effort="low"))
            thread = result["thread"]
            called, messages, effort, _ = self.calls[-1]
            self.assertEqual((called, effort), (name, "low"))
            prompt = messages[-1]["content"]
            # 동일 자료는 첫 요청의 위치를 보존하고 이후에는 자료 번호만 전달한다.
            self.assertEqual(sum(m["content"].count("항구는 울산에 있습니다.") for m in messages), 1)
            self.assertIn("항구는 울산에 있습니다.", messages[1]["content"])
            if name != "qwen":
                self.assertIn(f"[앞에서 제공한 자료 재사용] {pk}", prompt)
            self.assertNotIn("선택하지 않은 문장", prompt)
            self.assertIn(question, prompt)
            if name != "qwen":
                self.assertEqual(messages[-2], {"role": "assistant", "content": "울산"})

        reopened = Vault(self.root)
        turns = reopened.history(thread)
        self.assertEqual([t["model"] for t in turns], ["qwen", "mistral", "glimmer"])
        self.assertEqual(turns[-1]["sources"], [{"id": pk, "title": "현장 노트"}])
        self.assertEqual((turns[-1]["prompt"], turns[-1]["completion"]), (24, 2))
        self.assertEqual(len(reopened.summary()["stats"]), 3)
        self.assertEqual(reopened.list_materials("항구")[0]["id"], pk)
        self.desk.dispatch("delete", {"table": "threads", "id": thread})
        self.assertEqual(reopened.summary()["logs"], [])
        self.assertEqual(reopened.material(pk)["title"], "현장 노트")

    def test_only_switch_confirmed_owned_models(self):
        self.desk.start("qwen", False)
        for switch in (False, "true", 1):
            with self.assertRaises(ValueError):
                self.desk.execute("start", {"model": "glimmer", "switch": switch})
            self.assertEqual(self.owned, {"qwen"})
        self.desk.start("glimmer", True)
        self.assertEqual(self.owned, {"glimmer"})
        self.desk.stop("glimmer")
        self.external.add("mistral")
        self.hosts.stop.reset_mock()
        with self.assertRaises(ValueError):
            self.desk.start("qwen", True)
        self.desk.close()
        self.hosts.stop.assert_not_called()
        self.assertEqual(self.owned, set())

    def test_private_benchmark_endpoint_only_reaches_the_benchmark(self):
        request = {"action": "bench", "model": "glimmer", "api_key": "caller", "port": 99}
        with self.assertRaises(ValueError):
            self.desk.run_tool(request)
        self.tools.run.assert_not_called()
        self.desk.start("glimmer", False)
        job = self.finish_job(self.desk.dispatch("tool", request))
        self.assertEqual(job["result"]["text"], "결과")
        name, args = self.tools.run.call_args.args
        self.assertEqual(name, "bench")
        self.assertEqual(args["port"], 19023)
        self.assertEqual(args["api_key"], "private-bench-key")
        for op in ("job", "state", "pulse"):
            response = json.dumps(self.desk.dispatch(op, {}))
            self.assertNotIn("private-bench-key", response)
            self.assertNotIn("api_key", response)
        self.desk.run_tool({**request, "action": "repomix", "path": str(self.root)})
        args = self.tools.run.call_args.args[1]
        self.assertNotIn("api_key", args)
        self.assertNotIn("port", args)

    def test_config_rejects_invalid_values_and_protects_running_path(self):
        initial = self.desk.cfg.copy()
        for change in ({"max_tokens": 127}, {"max_tokens": 131073},
                       {"qwen": "relative"}, {"glimmer": "//other/share/model"}):
            with self.assertRaises(ValueError):
                self.desk.dispatch("config", {**initial, **change})
        self.assertEqual(self.desk.cfg, initial)
        self.desk.start("qwen", False)
        with self.assertRaises(ValueError):
            self.desk.dispatch("config", dict(initial, qwen=str(self.root / "other")))
        updated = dict(initial, max_tokens=2048, native=True)
        self.desk.dispatch("config", updated)
        self.assertEqual(Vault(self.root).settings({}), updated)

    def test_evaluation_requires_khat_bundle_and_excludes_gold(self):
        self.desk.start('qwen', False)
        item = dict(qa_id="a11", question="장소?", bundle_id="first", answer="정답 비공개")
        req = dict(model='qwen', effort='high', cases=[item])
        with self.assertRaises(ValueError):
            self.desk.evaluate(req)
        req['material'] = self.desk.db.save('원문','근거는 여기.')['id']
        self.desk.evaluate(req)
        self.assertIn('근거는 여기.', self.calls[-1][1][0]['content'])
        self.assertNotIn('정답 비공개', self.calls[-1][1][0]['content'])
        req['cases'].append(dict(item,bundle_id='other'))
        with self.assertRaises(ValueError):
            self.desk.evaluate(req)

    def test_external_glimmer_prevents_switch_before_any_stop(self):
        self.desk.start('qwen', False)
        with patch.object(center, 'external_glimmer', return_value=True):
            with self.assertRaises(ValueError):
                self.desk.start('mistral',True)
            self.assertEqual(self.owned,{'qwen'})
            self.hosts.stop.assert_not_called()

    def test_evaluation_keeps_answers_out_of_prompts_and_chat_history(self):
        self.desk.start("mistral", False)
        cases = [
            {"question": "어디?", "context": "자료 1", "answer": ["울산", "비공개 정답"]},
            {"question": "도시 이름?", "gold_answer": "부산"},
            {"question": "자유 응답"},
        ]
        result = self.desk.execute("evaluate", dict(model="mistral", effort="high", cases=cases))
        self.assertEqual([row["match"] for row in json.loads(result["text"])], [True, False, None])
        prompts = [call[1][-1]["content"] for call in self.calls]
        self.assertIn("자료 1", prompts[0])
        for answer in ("울산", "비공개 정답", "부산"):
            self.assertNotIn(answer, "".join(prompts))
        self.assertEqual(self.desk.db.summary()["threads"], [])
        with self.assertRaises(ValueError):
            self.desk.evaluate({"cases": cases * 7})

    def test_jobs_exclude_concurrent_generation_and_config_changes(self):
        active, release = threading.Event(), threading.Event()

        def wait_for_release(name, args):
            active.set()
            if not release.wait(timeout=5):
                raise TimeoutError
            return "done"

        self.tools.run.side_effect = wait_for_release
        task = self.desk.dispatch("tool", {"action": "kordoc", "path": str(self.root)})
        try:
            self.assertTrue(active.wait(timeout=3))
            with self.assertRaises(ValueError):
                self.desk.dispatch("start", {"model": "glimmer"})
            with self.assertRaises(ValueError):
                self.desk.dispatch("config", self.desk.cfg)
        finally:
            release.set()
        self.assertEqual(self.finish_job(task)["result"]["text"], "done")

    def test_http_requires_session_key_and_loopback_host(self):
        server = center.make_server(self.desk, 0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        host, port = server.server_address[:2]
        self.assertEqual(host, "127.0.0.1")

        def post(**headers):
            conn = http.client.HTTPConnection(host, port, timeout=3)
            try:
                payload = json.dumps({"title": "HTTP", "body": "안녕하세요"}).encode()
                conn.request("POST", "/api/save", payload,
                             {"Content-Type": "application/json", **headers})
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        key = {"X-Desk-Key": server.key}
        for headers in ({}, {"X-Desk-Key": "invalid"}, {**key, "Host": "invalid.example"},
                        {**key, "Origin": "https://invalid.example"}, {**key, "Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(post(**headers), 403)
        self.assertEqual(self.desk.db.list_materials(), [])
        self.assertEqual(post(**key), 200)
        self.assertEqual(len(self.desk.db.list_materials()), 1)


if __name__ == "__main__":
    unittest.main()
