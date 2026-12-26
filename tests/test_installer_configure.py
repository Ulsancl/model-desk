"""Offline installer fixtures. No external executable or model is launched."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from guard import GLIMMER_FILES, glimmer_missing
from installer.configure import configure, verify, _REQUIRED
from model_hosts import _FILES


SETUP = os.environ.get("MODELDESK_SETUP_SOURCES")
REPOS = {"qwen": "qwen4-local-setup", "mistral": "mistral-5-nano-setup",
         "glimmer": "glimmer-1.5-setup"}


def put(path, content=b"fixture"):
    path.parent.mkdir(exist_ok=True, parents=True)
    if isinstance(content, dict):
        content = json.dumps(content, ensure_ascii=False).encode()
    path.write_bytes(content)
    return path


def load(path):
    return json.loads(path.read_bytes().decode("utf-8"))


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.source = base / "unpacked"
        home = base / "한글 user"
        docs = home / "Documents"
        local = home / "AppData" / "Local"
        models = docs / "ChatGPT" / "로컬 모델"
        self.r = dict(home=home, docs=docs, local=local, models_root=models,
                      atomic=local / "AtomicChat-Qwen4", codex_io=home / "Tools/codex-io/v1.0.0",
                      fast=models / "Mistral-5-Nano-Fast", m95=models / "Mistral-5-Nano-95B-Uncensored",
                      glimmer=models / "Glimmer-1.5-Turbo")

    def fake_glimmer(self):
        app = self.source / "app"
        payload = put(self.r["glimmer"] / "models/Glimmer-OpenUncensored-Q4_U.gguf", b"GGUF")
        self.stamp = 1797914672045806500
        put(app / "models/Q4_U.json", {"valid": True, "size": 4, "mtime": self.stamp,
                                       "sha256": "a" * 64})
        put(app / "config/selected.json", {"fast": {"quant": "Q4_U", "engine": "gufo2"},
                                            "weights": {"Q4_U": "a" * 64}})
        put(app / "glimmer.py")
        return payload

    def test_desk_detection_paths_remain_in_sync(self):
        required = _REQUIRED["qwen"]["atomic"]
        self.assertFalse(set(_FILES["qwen"]) - set(required))
        self.assertFalse(set(GLIMMER_FILES) - set(_REQUIRED["glimmer"]["glimmer"]))
        m5 = _REQUIRED["mistral"]
        for item in _FILES["mistral"]:
            installed = (self.r["fast"] / item).resolve()
            self.assertTrue(any(installed == self.r[k] / rel for k in m5 for rel in m5[k]), item)

    def test_glimmer_restores_mtime_and_preserves_customized_source(self):
        payload = self.fake_glimmer()
        original = put(self.r["glimmer"] / "glimmer.py", b"previous customized launcher")
        warnings = configure("glimmer", self.source, self.r)
        self.assertIn("glimmer.py", "".join(warnings))
        self.assertEqual(original.read_bytes(), b"previous customized launcher")
        self.assertEqual(payload.stat().st_mtime_ns, self.stamp)
        self.assertEqual(payload.read_bytes(), b"GGUF")
        for sub in ("logs", "run"):
            self.assertTrue((self.r["glimmer"] / sub).is_dir())

    def test_glimmer_rejects_metadata_mismatch_before_changing_timestamp(self):
        payload = self.fake_glimmer()
        payload.write_bytes(b"wrong size")
        when = payload.stat().st_mtime_ns
        with self.assertRaisesRegex(ValueError, "Q4_U"):
            configure("glimmer", self.source, self.r)
        self.assertEqual(payload.stat().st_mtime_ns, when)

    def test_does_not_follow_symlink_or_hardlink(self):
        payload = self.fake_glimmer()
        linked = self.source / "app/alias.txt"
        outside = put(self.source.parent / "outside.txt")
        os.link(outside, linked)
        with self.assertRaises(ValueError):
            configure("glimmer", self.source, self.r)
        linked.unlink()
        outside_dir = self.source.parent / "other"
        outside_dir.mkdir()
        link = self.r["glimmer"] / "logs"
        if link.exists():
            link.rmdir()
        try:
            link.symlink_to(outside_dir, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            configure("glimmer", self.source, self.r)
        self.assertEqual(list(outside_dir.iterdir()), [])
        self.assertEqual(payload.read_bytes(), b"GGUF")

    def test_missing_runtime_is_reported_by_path(self):
        self.fake_glimmer()
        configure("glimmer", self.source, self.r)
        with self.assertRaisesRegex(ValueError, "python.exe|py"):
            verify("glimmer", self.r)
        with self.assertRaises(ValueError):
            configure("unknown", self.source, self.r)

    def stage(self, model):
        source = self.source / REPOS[model]
        shutil.copytree(Path(SETUP) / REPOS[model], source, ignore=shutil.ignore_patterns(".git"))
        manifest = load(source / "release-manifest.json")
        for archive in manifest["archives"]:
            put(self.r[archive["target_root"]] / archive.get("dest_subdir", "") / archive["check_file"])
        for weight in manifest["files"]:
            put(self.r[weight["target_root"]] / weight["dest_rel"], b"GGUF")
        if model == "glimmer":
            meta = source / "app/models/Q4_U.json"
            put(meta, dict(load(meta), size=4))
            for name in ("native/gufo/tokenizer.json", "native/gufo/tokenizer_config.json"):
                put(self.r["glimmer"] / name)
            runtime = self.r["glimmer"] / "native/gufo2-long/runtime"
            put(runtime / "verified.json", {"gufo.exe": "mock", "library.dll": "mock"})
            put(runtime / "library.dll")
        if model != "qwen":
            put(self.r["fast" if model == "mistral" else "glimmer"] / "py/python.exe")
        return source

    @unittest.skipUnless(SETUP, "Set MODELDESK_SETUP_SOURCES to test the pinned launcher trees")
    def test_real_qwen_and_m5_templates_relocation_and_reinstall(self):
        qwen = self.stage("qwen")
        m5 = self.stage("mistral")
        dist = self.r["codex_io"] / "chrome-io/dist"
        manifest = put(dist / "com.local.chrome_io.json", {"path": "old", "type": "stdio"})
        host = put(dist / "chrome-io-host-1.exe")
        warnings = configure("qwen", qwen, self.r)
        self.assertTrue(any("백업" in w for w in warnings))
        self.assertEqual(load(manifest), {"type": "stdio", "path": str(host)})
        backup, = dist.glob("*.bak")
        self.assertEqual(load(backup)["path"], "old")
        self.assertEqual(configure("mistral", m5, self.r), [])
        verify("qwen", self.r)
        verify("mistral", self.r)
        atomic, fast = self.r["atomic"], self.r["fast"]
        self.assertTrue((self.r["models_root"] / "검색자료").is_dir())
        self.assertEqual(len(list((self.r["local"] / "q4adapter").glob("*.gguf"))), 5)
        project = self.r["local"] / "QwenMarketDesk/project.txt"
        self.assertEqual(project.read_text(encoding="utf-8"), str(self.r["docs"] / "Qwen4 작업"))
        for rel in ("server.args", "agent/github/qwen.gitconfig"):
            data = (atomic / rel).read_text(encoding="utf-8")
            self.assertNotIn("{{", data)
            self.assertIn("한글 user", data)
        settings = atomic / "agent/qwen-code/state/settings.json"
        for file, model in [(settings, "atomic-qwen4"),
                            (fast / "center/code/state/settings.json", "m5-code-high"),
                            (fast / "center/code-tor/state/settings.json", "m5-tor-high")]:
            obj = load(file)
            self.assertEqual(obj["model"]["name"], model)
            self.assertNotIn("{{", file.read_text(encoding="utf-8"))
            command = obj["ui"]["statusLine"]["command"]
            self.assertTrue(command.startswith(f'"{atomic / "agent/bin/node.exe"}" "'))
            self.assertTrue(command.endswith('status.cjs"'))
        self.assertEqual(configure("qwen", qwen, self.r), [])
        put(settings, {"personal": True})
        put(project, b"custom")
        warnings = configure("qwen", qwen, self.r)
        self.assertTrue(any("settings.json" in w for w in warnings))
        self.assertEqual(load(settings), {"personal": True})
        self.assertEqual(project.read_bytes(), b"custom")
        self.assertEqual(list(dist.glob("*.bak")), [backup])

    @unittest.skipUnless(SETUP, "Set MODELDESK_SETUP_SOURCES to test the pinned launcher trees")
    def test_real_glimmer_satisfies_desk_guard_and_rechecks_metadata(self):
        source = self.stage("glimmer")
        self.assertEqual(configure("glimmer", source, self.r), [])
        app = self.r["glimmer"]
        verify("glimmer", self.r)
        self.assertEqual(glimmer_missing(app), "")
        payload = app / "models/Glimmer-OpenUncensored-Q4_U.gguf"
        os.utime(payload, (60, 60))
        with self.assertRaisesRegex(ValueError, "시각"):
            verify("glimmer", self.r)
        configure("glimmer", source, self.r)
        verify("glimmer", self.r)
        pins = app / "native/gufo2-long/runtime/verified.json"
        put(pins, {"gufo.exe": "mock", "../escape": "mock"})
        with self.assertRaises(ValueError):
            verify("glimmer", self.r)


if __name__ == "__main__":
    unittest.main()
