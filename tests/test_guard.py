"""Exercise Glimmer preflight and Windows process checks without starting an engine."""
import ctypes
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import guard


class GuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="글리머 설치 ")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()

    def test_preflight_checks_release_and_installed_runtime_files(self):
        for rel in guard.GLIMMER_FILES:
            self.assertEqual(guard.glimmer_missing(self.folder), rel)
            path = self.folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test", encoding="utf-8")
        for name in ("logs", "run"):
            self.assertEqual(guard.glimmer_missing(self.folder), name)
            (self.folder / name).mkdir()
        runtime = "native/gufo2-long/runtime"
        manifest = self.folder / runtime / "verified.json"
        for invalid in ("bad json", "{}", '{"gufo.exe":"mock","../outside":"other"}'):
            manifest.write_text(invalid, encoding="utf-8")
            self.assertEqual(guard.glimmer_missing(self.folder), f"{runtime}/verified.json")
        manifest.write_text(json.dumps({"gufo.exe": "mock", "amd_comgr.dll": "mock"}),
                            encoding="utf-8-sig")
        self.assertEqual(guard.glimmer_missing(self.folder), f"{runtime}/amd_comgr.dll")
        (self.folder / runtime / "amd_comgr.dll").touch()
        self.assertEqual(guard.glimmer_missing(self.folder), "")

    def test_only_exact_executable_locations_are_considered(self):
        dedicated = self.folder / "native/gufo2-long/runtime/gufo.exe"
        others = [self.folder / "gufo.exe", self.folder / "native/fake/gufo.exe",
                  self.folder.parent / "Glimmer-Qwen4-벤치마크/engine/llama-server.exe"]
        with patch.object(guard, "_windows_images", return_value=list(map(str, others))) as images:
            self.assertFalse(guard.external_glimmer(self.folder))
            images.return_value.append(str(dedicated).upper())
            self.assertTrue(guard.external_glimmer(self.folder))
            images.side_effect = PermissionError()
            self.assertFalse(guard.external_glimmer(self.folder))

    def test_win32_query_skips_unrelated_processes_and_closes_handles(self):
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 999
        items = iter([(21, "other.exe"), (22, "GUFO.EXE"), (23, "gufo.exe"),
                      (24, "llama-server.exe")])

        def advance(handle, cursor):
            item = next(items, None)
            if item is None:
                return False
            cursor._obj.th32ProcessID, cursor._obj.szExeFile = item
            return True

        def query(handle, flags, buffer, size):
            if handle == 124:
                return False
            buffer.value = str(self.folder / "native/gufo2-long/runtime/gufo.exe")
            return True

        kernel.Process32FirstW.side_effect = kernel.Process32NextW.side_effect = advance
        kernel.OpenProcess.side_effect = [None, 123, 124]
        kernel.QueryFullProcessImageNameW.side_effect = query
        with patch.object(guard, "os", SimpleNamespace(name="nt")), \
             patch.object(ctypes, "WinDLL", create=True, return_value=kernel):
            self.assertTrue(guard.external_glimmer(self.folder))
        self.assertEqual(kernel.OpenProcess.call_args_list,
                         [call(0x1000, False, pid) for pid in (22, 23, 24)])
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(123), call(124), call(999)])


if __name__ == "__main__":
    unittest.main()
