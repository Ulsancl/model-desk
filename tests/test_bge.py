"""The ranking and subprocess protocols can be tested without downloading models."""
from contextlib import contextmanager
import io
import json
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

import bge_search as bge


class BgeTests(unittest.TestCase):
    def test_validation_precedes_optional_setup(self):
        with patch.object(bge, "_run") as run:
            for query, docs in [(" ", []), ("x" * 501, []), ("q", []),
                                ("q", [{"title": "1", "body": "  "}])]:
                with self.assertRaises(ValueError):
                    bge.search(query, docs)
            run.assert_not_called()

    def test_windows_are_bounded_and_cover_all_sources(self):
        terms = "매출 증감"
        text = "이전 항목" * 30000 + terms
        docs = [{"title": "큰 문서", "body": text}, {"title": "표", "body": "작은 자료"}]
        chunks, total = bge._prepare(terms, docs)
        self.assertGreater(total, bge._LIMIT)
        self.assertEqual(len(chunks), bge._LIMIT)
        self.assertTrue(any(terms in passage for _, _, passage in chunks))
        self.assertEqual(chunks[-1], ("표", 0, "작은 자료"))
        with patch.object(bge, "_run", return_value=[len(chunks) - 1]):
            out = bge.search(terms, docs)
        self.assertIn("표본 추출", out)
        self.assertIn("표 · 1~5번째 문자", out)
        self.assertIn("작은 자료", out)

    def test_dense_stage_then_cross_encoder(self):
        st = Mock()
        vec = MagicMock()
        vec.__getitem__.return_value.__matmul__.return_value = list(range(20))
        st.SentenceTransformer.return_value.encode.return_value = vec
        st.CrossEncoder.return_value.predict.return_value = list(range(12))
        with (patch.dict(sys.modules, {"sentence_transformers": st}),
              patch.object(bge, "_snapshot", side_effect=["a", "b"])):
            indices = bge._rank("query", [str(i) for i in range(20)])
        self.assertEqual(indices, [8, 9, 10, 11, 12])
        pairs = st.CrossEncoder.return_value.predict.call_args.args[0]
        self.assertEqual(len(pairs), 12)
        self.assertEqual(pairs[0], ("query", "19"))
        for loader in (st.SentenceTransformer, st.CrossEncoder):
            self.assertEqual(loader.call_args.kwargs["device"], "cpu")
            self.assertTrue(loader.call_args.kwargs["local_files_only"])
            self.assertFalse(loader.call_args.kwargs["trust_remote_code"])

    def test_downloads_only_pinned_files(self):
        hub = Mock()
        hub.hf_hub_download.return_value = "/cache/model/weights"
        with patch.dict(sys.modules, {"huggingface_hub": hub}):
            for model in (bge._ENCODER, bge._RERANKER):
                bge._snapshot(model)
        files = []
        for call in hub.hf_hub_download.call_args_list:
            args = call.kwargs
            files.append(args["filename"])
            self.assertRegex(args["revision"], "^[0-9a-f]{40}$")
            self.assertFalse(args["token"])
        self.assertIn("model.safetensors", files)
        self.assertIn("pytorch_model.bin", files)
        self.assertTrue(all("onnx" not in item for item in files))

    def test_stdin_only_and_isolated_worker(self):
        query = "내 자료 검색"
        passage = "비공개 기록"
        proc = Mock()
        proc.stdout = io.BytesIO(b"[0]")

        @contextmanager
        def isolated(cmd, cwd, deadline, env, interactive):
            self.assertTrue(interactive)
            self.assertTrue(cwd.is_dir())
            self.assertTrue({"--isolated", "--no-config", "--no-project"} <= set(cmd))
            self.assertEqual(env["HF_HUB_DISABLE_TELEMETRY"], "1")
            self.assertNotIn(query, str(cmd))
            self.assertNotIn(passage, str(cmd))
            yield proc

        with (patch("shared_tools._native", return_value="uv"),
              patch("shared_tools._process", isolated)):
            self.assertEqual(bge._run(query, [passage]), [0])
        self.assertEqual(json.loads(proc.stdin.write.call_args.args[0]), [query, [passage]])

    def test_missing_uv_gives_actionable_message(self):
        with patch("shared_tools._native", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "uv"):
                bge._run("query", ["document"])


if __name__ == "__main__":
    unittest.main()
