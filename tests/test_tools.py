"""Offline tests. No npm/uv installs, GPU sessions or downloads required."""
import json
from io import BytesIO
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import shared_tools as st


class ToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="도구 & tests ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "tools"
        self.docs = self.base / "문서 & %PATH%"
        self.docs.mkdir()
        self.tools = st.SharedTools(self.home)

    def test_status_is_passive(self):
        with patch.object(st.subprocess, "Popen", side_effect=AssertionError), \
             patch.object(st.shutil, "which", return_value=None):
            result = self.tools.status()
        self.assertEqual(set(result), {"kordoc", "repomix", "qmd", "serena", "bench"})
        self.assertFalse(any(item["ready"] for item in result.values()))
        self.assertFalse(self.home.exists())

    def test_validation_before_any_subprocess(self):
        with patch.object(st.subprocess, "Popen", side_effect=AssertionError):
            for action, args in (
                ("unknown", {}), ("repomix", {"path": "."}),
                ("kordoc", {"path": str(self.docs / "app.exe")}),
                ("qmd_index", {"path": "//server/docs"}),
                ("qmd_index", {"embedding": "unknown", "path": str(self.docs)}),
                ("qmd_search", {"query": "찾기"}),
                ("serena", {"path": str(self.docs), "query": "--output foo"}),
                ("bench", {"model": "qwen", "top_p": "--proxy"}),
                ("bench", {"model": "glimmer", "port": "8080/path", "api_key": "password"}),
            ):
                with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                    self.tools.run(action, args)

    def test_document_and_project_are_one_argv_never_sent_to_npx(self):
        doc = self.docs / "상담 & echo NO.xlsx"
        doc.write_text("test")
        pkg = self.base / "node_modules"
        folder = pkg / ".bin"
        folder.mkdir(parents=True)
        for tool, path in [("kordoc", doc), ("repomix", self.docs)]:
            name, version, binary = st._NPM[tool]
            js = pkg / name / binary
            js.parent.mkdir(parents=True)
            js.touch()
            (pkg / name / "package.json").write_text(json.dumps({"name": name, "version": version}))
            with patch.object(st, "_node_npx", return_value=("node", ["node", "npx-cli.js"])), \
                 patch.object(st, "_run", side_effect=[str(folder), "표 내용"]) as run:
                out = self.tools.run(tool, {"path": str(path)})
            bootstrap, cli = [call.args[0] for call in run.call_args_list]
            self.assertNotIn(str(path), " ".join(bootstrap))
            self.assertEqual(cli[:2], ["node", str(js)])
            self.assertEqual(cli[-1], str(path))
            self.assertIn("표 내용", out)
            self.assertIn("markdown", cli)
            if tool == "repomix":
                self.assertIn("--compress", cli)
                self.assertIn("--stdout", cli)
                self.assertIn("--config", cli)

    def test_bench_models_use_only_loopback(self):
        secret = "private-test-key"
        for model, port, alias, effort, top in [
            ("qwen", 18086, "atomic-qwen4", "high", "0.90"),
            ("mistral", 18284, "mistral-5-nano-local", "high", "1"),
            ("glimmer", 20202, "local-glimmer", "low", "0.95"),
        ]:
            report = json.dumps({"rating": "A", "final_score": 90, "msg": secret if model == "glimmer" else ""})
            with patch.object(st, "_native", return_value="uvx"), patch.object(st, "_run", return_value=report) as run:
                result = self.tools.run("bench", {"model": model, "api_key": secret, "port": 20202})
            cmd, _, _, env = run.call_args.args
            self.assertEqual(cmd[cmd.index("--base-url") + 1], f"http://127.0.0.1:{port}")
            self.assertIn(alias, cmd)
            self.assertEqual(json.loads(cmd[cmd.index("--backend-kwargs")+1]), {"reasoning_effort": effort})
            self.assertEqual(cmd[cmd.index("--top-p")+1], top)
            self.assertIn("--short", cmd)
            self.assertNotIn(secret, result)
            self.assertNotIn(secret, cmd)
            self.assertEqual(env.get("TOOL_EVAL_API_KEY"), secret if model == "glimmer" else None)

    def test_index_survives_restart_and_reindex(self):
        calls = []
        # A QMD hit is only valid while the original path and content hash agree.
        source = self.docs / "report.md"
        source.write_text("한글 검색\n문서 경로\n중간 결과",encoding="utf-8")
        digest = sha256(source.read_bytes()).hexdigest()

        def fake_run(cmd, cwd, timeout, env):
            calls.append(cmd)
            self.assertIn("Qwen3-Embedding", env["QMD_EMBED_MODEL"])
            if "collection" in cmd:
                (cwd / (cmd[cmd.index("--index")+1] + ".yml")).touch()
                with sqlite3.connect(env["INDEX_PATH"]) as c:
                    c.executescript("""CREATE TABLE documents(active INTEGER, hash TEXT, path TEXT);
                                       CREATE TABLE content_vectors(hash TEXT,total_chunks INTEGER);""")
                    c.execute("INSERT INTO documents VALUES (1,?,?)",(digest,source.name))
                    c.execute("INSERT INTO content_vectors VALUES (?,1)",(digest,))
                c.close()
            return "evidence/report.md:3 중간 결과"

        with patch.object(st.SharedTools, "_npm", return_value=["node", "qmd"]), \
             patch.object(st, "_embedding", side_effect=lambda path: path.touch()), \
             patch.object(st, "_run", side_effect=fake_run):
            for _ in range(2):
                self.tools.run("qmd_index", {"path": str(self.docs)})
            self.assertIn("update", calls[2])
            restarted=st.SharedTools(self.home)
            self.assertFalse(restarted.index_status()["stale"])
            out = restarted.run("qmd_search", {"query": "한글 검색"})
            source.write_text("변경된 원문",encoding="utf-8")
            self.assertTrue(restarted.index_status()["stale"])
            with self.assertRaises(ValueError):
                restarted.run("qmd_search", {"query": "한글 검색"})
        self.assertIn("report.md:3", out)
        self.assertIn("vec: 한글 검색", calls[-1])
        self.assertIn("5", calls[-1])
        self.assertIn("--no-rerank", calls[-1])

    def test_corrupt_embedding_never_becomes_active(self):
        target = self.base / st._EMBED
        with patch.object(st, "urlopen", return_value=BytesIO(b"not a model")), \
             self.assertRaisesRegex(RuntimeError, "SHA-256"):
            st._embedding(target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".part").exists())

    def test_serena_mcp_wire_protocol(self):
        program = """import json,sys
def receive(): return json.loads(sys.stdin.readline())
def reply(req, result):
    print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': result}),flush=True)
init = receive()
assert init['method']=='initialize'
reply(init, {})
assert receive()['method']=='notifications/initialized'
req = receive()
assert req['method']=='tools/call' and req['params']['name']=='find_symbol'
assert req['params']['arguments']['name_path_pattern']=='run'
reply(req, {'content':[{'type':'text','text':'code.py:12'}]})
"""
        with patch.object(st, "_native", return_value=sys.executable), \
             patch.object(st, "_process", side_effect=lambda argv,*a,**kw: real([sys.executable, "-c", program],*a,**kw)) as call:
            result = self.tools.run("serena", {"path": str(self.docs), "query": "run"})
        self.assertIn("planning", call.call_args.args[0])
        self.assertIn("code.py:12", result)
        self.assertFalse((self.docs / ".serena").exists())

    def test_timeout_output_limit_and_cleaning(self):
        cmd = [sys.executable, "-c"]
        with self.assertRaisesRegex(RuntimeError, "시간"):
            st._run([*cmd, "import time;time.sleep(5)"], self.base, .1)
        with patch.object(st, "_LIMIT", 16), self.assertRaisesRegex(RuntimeError, "MiB"):
            st._run([*cmd, "print('a'*120)"], self.base, 3)
        self.assertEqual(st._run([*cmd, r"print('\x1b[31mabc\x1b[0m')"], self.base, 3), "abc")


real = st._process
