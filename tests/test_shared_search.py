"""No package installs. Validate pinned QMD invocation and a real MCP stdio conversation."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import shared_tools as st

REAL = st._process


class SearchToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="공용 도구 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.docs = self.root / "프로젝트"
        self.docs.mkdir()
        (self.docs / "code.py").write_text("class A:\n    def run(self): pass\n", encoding="utf-8")
        self.home = self.root / "tools"
        self.home.mkdir()
        self.tools = st.SharedTools(self.home)
        self.qmd = self.root / "qmd"
        (self.qmd / "bin").mkdir(parents=True)
        self.entry = self.qmd / "bin/qmd"
        self.entry.touch()
        (self.qmd / "package.json").write_text('{"name":"@tobilu/qmd","version":"2.9.0"}')
        self.tools._entries["qmd"] = ["node", str(self.entry)]
        db = "docs-" + sha256(os.fsencode(str(self.docs))).hexdigest()[:16] + ".sqlite"
        (self.home / db).touch()
        (self.home / st._EMBED).touch()
        (self.home / "active-index.txt").write_text(str(self.docs), encoding="utf-8")

    def test_hybrid_and_identifier(self):
        for q, expected in [('LT-9047의 무상 수리 기간', '"LT-9047"'),
                            ('read_file() 호출', '"read_file"'), ('"서울 울산', '"서울" "울산"')]:
            with self.subTest(q=q), patch.object(st, "_run", return_value="hit") as run:
                output = self.tools.run("qmd_search", {"query": q})
                self.assertEqual(run.call_count, 1)
                argv = run.call_args.args[0]
                self.assertIn("lex: " + expected + "\nvec: " + q, argv)
                self.assertIn("--no-rerank", argv)
                self.assertIn("어휘 + 벡터", output)

    def test_no_implicit_expansion_or_query_injection(self):
        with patch.object(st, "_run", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                self.tools.run("qmd_search", {"query": "자료\nexpand: test"})
        (self.qmd / "package.json").write_text('{"name":"@tobilu/qmd","version":"1.0.0"}')
        with patch.object(st, "_run", return_value="ok") as run:
            self.tools.run("qmd_search", {"query": "자료"})
            self.assertIn("vec: 자료", run.call_args.args[0])

    def test_only_retry_known_contract_mismatch(self):
        with patch.object(st, "_run", side_effect=[RuntimeError("unsupported structured query"), "ok"]) as run:
            output = self.tools.run("qmd_search", {"query": "한글"})
            self.assertIn("vec: 한글", run.call_args.args[0])
            self.assertEqual(run.call_count, 2)
            self.assertNotIn("어휘 + 벡터", output)
        with patch.object(st, "_run", side_effect=RuntimeError("timeout")) as run:
            with self.assertRaisesRegex(RuntimeError, "timeout"):
                self.tools.run("qmd_search", {"query": "문서"})
            self.assertEqual(run.call_count, 1)

    def server(self, symbols, expected, listed):
        program = r"""
import json,sys
def receive():
    return json.loads(sys.stdin.readline())
def reply(req,result):
    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)),flush=True)
def answer(req,value):
    reply(req,{'content':[{'type':'text','text':value}]})
init=receive()
assert init['method']=='initialize'
reply(init,{'capabilities':{'tools':{}}})
assert receive()['method']=='notifications/initialized'
page=receive()
assert page['method']=='tools/list'
reply(page,{'tools':[{'name':'find_symbol'}], 'nextCursor':'next'})
page=receive()
assert page['params']=={'cursor':'next'}
reply(page,{'tools':[{'name':x} for x in listed]})
req=receive()
assert req['params']['name']=='find_symbol'
assert req['params']['arguments']['include_body'] is False
answer(req,json.dumps(symbols))
if expected:
    ref=receive()
    assert ref['method']=='tools/call'
    assert ref['params']['name']==expected
    args=ref['params']['arguments']
    if expected=='find_referencing_symbols':
        assert args['name_path']=='A/run' and args['relative_path']=='code.py'
    else:
        assert args['restrict_search_to_code_files'] and args['skip_ignored_files']
        assert args['substring_pattern']==r'\brun\b'
    answer(ref,'tests/test_a.py:14')
assert sys.stdin.readline()==''
"""
        prelude = f"symbols={symbols!r}\nexpected={expected!r}\nlisted={listed!r}\n"
        def fake(argv, cwd, timeout, env, interactive):
            self.assertIn("planning", argv)
            return REAL([sys.executable, "-c", prelude + program], cwd, 5, env, interactive)
        with patch.object(st, "_native", return_value=sys.executable), patch.object(st, "_process", side_effect=fake):
            return self.tools.run("serena", {"path": str(self.docs), "query": "run"})

    def test_one_hop_and_related_test(self):
        out = self.server([dict(name_path="A/run", relative_path="code.py")],
                          "find_referencing_symbols", ["find_referencing_symbols", "execute_shell_command"])
        self.assertIn("tests/test_a.py", out)

    def test_no_ambiguous_or_private_references(self):
        for results in [[dict(name_path="A/run", relative_path="code.py"), dict(name_path="B/run", relative_path="code.py")],
                        [dict(name_path="A/run", relative_path="../code.py")],
                        [dict(name_path="A/run", relative_path=".env")]]:
            out = self.server(results, None, ["find_referencing_symbols"])
            self.assertIn("위치만 표시", out)

    def test_literal_pattern_fallback(self):
        out = self.server([dict(name_path="A/run", relative_path="code.py")], "search_for_pattern",
                          ["search_for_pattern"])
        self.assertIn("확정하지 않음", out)


if __name__ == "__main__":
    unittest.main()
