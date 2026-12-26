"""Small loopback release server. No real GitHub assets or model files required."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.server
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from installer import transfer


def entry(name, data):
    return dict(asset=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def manifest(items):
    data = b"".join(items.values())
    return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                parts=[entry(name, value) for name, value in items.items()])


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.dest = self.root / "가중치.gguf"
        self.partial = transfer.partial_path(self.dest)
        self.assets = {"weights.part001": b"12345678", "weights.part002": b"abcdefghijklm",
                       "weights.part003": b"last file"}
        self.data = b"".join(self.assets.values())
        self.spec = manifest(self.assets)
        self.cancel = threading.Event()
        self.updates, self.requests, self.actions = [], [], []
        self.waiting, self.release = threading.Event(), threading.Event()
        case = self

        class Stub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                name = self.path.rsplit("/", 1)[-1]
                data = case.assets[name]
                header = self.headers.get("Range")
                case.requests.append((name, header))
                action = case.actions.pop(0) if case.actions else "ok"
                if action == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/signed/" + name)
                    self.end_headers()
                    return
                if isinstance(action, int):
                    self.send_error(action)
                    return
                if action == "ignore":
                    header = None
                if header:
                    offset = int(header[6:-1])
                    self.send_response(206)
                    start = 0 if action == "bad-range" else offset
                    self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
                    data = data[offset:]
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "text/html" if action == "html"
                                 else "application/zip" if name.endswith(".zip")
                                 else "application/octet-stream")
                if action != "oversize":
                    self.send_header("Content-Length", str(len(data) + (action == "bad-length")))
                self.end_headers()
                if action == "stall":
                    case.waiting.set()
                    case.release.wait(4)
                    return
                if action == "drop":
                    data = data[:3]
                elif action == "oversize":
                    data += b"extra"
                elif action == "corrupt":
                    data = b"?" * len(data)
                self.wfile.write(data)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.base = f"http://127.0.0.1:{server.server_port}/Ulsancl/example/releases/download/v1.0.0"
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.release.set)

    def fetch(self):
        transfer.fetch_file(self.base, self.spec, self.dest,
                            lambda n, status: self.updates.append((n, status)), self.cancel)

    def test_multiple_assets_and_existing_verified_without_network(self):
        self.fetch()
        self.assertEqual(self.dest.read_bytes(), self.data)
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.requests, [(key, None) for key in self.assets])
        self.assertEqual(self.updates[-1][0], len(self.data))
        self.assertIn("검증", self.updates[-1][1])
        self.assertEqual([x for x, _ in self.updates], sorted(x for x, _ in self.updates))
        self.fetch()
        self.assertEqual(len(self.requests), 3)
        self.assertIn("기존", self.updates[-1][1])

    def test_zip_asset_and_nested_directories(self):
        self.assets = {"runtime.zip": b"zip-mock"}
        self.spec = entry("runtime.zip", b"zip-mock")
        self.dest = self.root / "runtime" / "설치" / "runtime.zip"
        self.fetch()
        self.assertEqual(self.dest.read_bytes(), b"zip-mock")

    def test_verified_prefix_and_range_survive_redirect(self):
        self.partial.write_bytes(self.data[:12])
        self.actions = ["redirect"]
        self.fetch()
        self.assertEqual(self.requests, [
            ("weights.part002", "bytes=4-"), ("weights.part002", "bytes=4-"),
            ("weights.part003", None)])
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_partial_already_complete_or_corrupt(self):
        self.partial.write_bytes(self.data)
        self.fetch()
        self.assertFalse(self.requests)
        self.dest.unlink()
        self.partial.write_bytes(self.data[:8] + b"?" + self.data[9:])
        self.fetch()
        self.assertEqual([name for name, _ in self.requests], ["weights.part002", "weights.part003"])
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_range_ignored_or_rejected_preserves_earlier_assets(self):
        for action in ("ignore", 416):
            with self.subTest(action=action):
                self.requests.clear()
                self.partial.write_bytes(self.data[:10])
                self.actions = [action]
                self.fetch()
                self.assertEqual(self.dest.read_bytes(), self.data)
                self.assertEqual(self.requests[0], ("weights.part002", "bytes=2-"))
                self.dest.unlink()

    def test_short_transfer_retries_with_partial_range(self):
        self.actions = [503, "drop"]
        with patch.object(self.cancel, "wait", return_value=False) as wait:
            self.fetch()
        self.assertEqual(wait.call_count, 2)
        self.assertEqual(self.requests[2], ("weights.part001", "bytes=3-"))
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_bad_response_never_published(self):
        for action in ("html", "bad-length", "oversize", "bad-range", 404):
            with self.subTest(action=action):
                self.partial.write_bytes(self.data[:3])
                self.actions = [action]
                with self.assertRaises(RuntimeError):
                    self.fetch()
                self.assertFalse(self.dest.exists())
                self.assertEqual(self.partial.read_bytes(), self.data[:3])

    def test_failed_piece_keeps_verified_prefix_and_allows_resume(self):
        self.actions = ["ok", "corrupt", "corrupt"]
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            self.fetch()
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.partial.read_bytes(), self.data[:8])
        self.fetch()
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_whole_digest_required_even_if_each_piece_passes(self):
        self.spec["sha256"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "전체"):
            self.fetch()
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.partial.read_bytes(), self.data)

    def test_cancelled_part_resumes_without_second_copy(self):
        def progress(size, status):
            if size == 8:
                self.cancel.set()

        with self.assertRaises(InterruptedError):
            transfer.fetch_file(self.base, self.spec, self.dest, progress, self.cancel)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.partial.read_bytes(), self.data[:8])
        self.cancel.clear()
        self.fetch()
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_cancel_interrupts_silent_response(self):
        self.actions = ["stall"]
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.fetch)
            self.assertTrue(self.waiting.wait(2))
            self.cancel.set()
            try:
                with self.assertRaises(InterruptedError):
                    task.result(2)
            finally:
                self.release.set()
        self.assertFalse(self.dest.exists())

    def test_no_clobber_before_or_during_download(self):
        for data in (b"existing", b"X" * len(self.data)):
            self.dest.write_bytes(data)
            with self.assertRaises(FileExistsError):
                self.fetch()
            self.assertEqual(self.dest.read_bytes(), data)
        self.assertFalse(self.requests)
        self.dest.unlink()

        def progress(size, status):
            if size == len(self.data):
                self.dest.write_bytes(b"new file")

        with self.assertRaises(FileExistsError):
            transfer.fetch_file(self.base, self.spec, self.dest, progress, self.cancel)
        self.assertEqual(self.dest.read_bytes(), b"new file")
        self.assertEqual(self.partial.read_bytes(), self.data)

    def test_reject_symlinks_and_linked_parents(self):
        target = self.root / "target"
        target.write_bytes(b"safe")
        try:
            self.partial.symlink_to(target)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            self.fetch()
        self.partial.unlink()
        self.dest.symlink_to(target)
        with self.assertRaises(ValueError):
            self.fetch()
        link = self.root / "folder"
        link.symlink_to(self.root, target_is_directory=True)
        self.dest = link / "other"
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertFalse(self.requests)
        self.assertEqual(target.read_bytes(), b"safe")

    def test_hardlinked_partial_and_invalid_manifest_are_rejected(self):
        target = self.root / "user-file"
        target.write_bytes(b"user")
        os.link(target, self.partial)
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertEqual(target.read_bytes(), b"user")
        self.partial.unlink()
        self.spec["parts"][1]["asset"] = "../malformed"
        with self.assertRaises(ValueError):
            self.fetch()
        self.assertFalse(self.requests)


if __name__ == "__main__":
    unittest.main()
