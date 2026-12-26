"""Image contracts without model weights or image libraries."""
import base64
import binascii
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch, Mock
import zlib

import model_hosts as hosts
import vision


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", binascii.crc32(tag + data))


def png(w=1, h=1, extra=b""):
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + extra + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(raw).decode()


# 1x1 grayscale image, baseline JPEG.
JPEG = ("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsL"
        "DBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFA"
        "ABAAAAAAAAAAAAAAAAAAAAAP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AP//Z")
QUESTION = [{"role": "system", "content": "맥락"}, {"role": "user", "content": "이 화면은?"}]


class VisionTests(unittest.TestCase):
    def test_one_image_and_original_text_are_separate(self):
        for model in ("qwen", "mistral"):
            for image in (png(), JPEG):
                result = vision.attach(model, QUESTION, image)
                self.assertIsNot(result, QUESTION)
                self.assertEqual(result[0], QUESTION[0])
                self.assertEqual(result[1]["content"], [
                    {"type": "image_url", "image_url": {"url": image}},
                    {"type": "text", "text": "이 화면은?"}])
                self.assertTrue(vision.has_image(model, result))
                self.assertEqual(QUESTION[1]["content"], "이 화면은?")
                with self.assertRaises(ValueError):
                    vision.attach(model, result, image)
        for empty in (None, ""):
            self.assertEqual(vision.attach("glimmer", QUESTION, empty), QUESTION)
        with self.assertRaisesRegex(ValueError, "텍스트 전용"):
            vision.attach("glimmer", QUESTION, JPEG)

    def test_invalid_data_never_reaches_the_model(self):
        for bad in (False, [], {}, 1, "file:///pic.png", "https://example.com/test.jpg",
                    "data:image/png;base64,!!!!", png()[:-8], JPEG[:-4], png().replace("png", "jpeg"),
                    JPEG.replace("jpeg", "png"), png(extra=chunk(b"acTL", b"anything"))):
            with self.subTest(image=bad), self.assertRaises(ValueError):
                vision.attach("mistral", QUESTION, bad)
        for msgs in ([], QUESTION[:1], [None], [{"role":"user", "content":{}}]):
            with self.assertRaises(ValueError):
                vision.attach("qwen", msgs, png())
        malicious = vision.attach("mistral", QUESTION, JPEG)
        malicious[-1]["content"][0]["image_url"]["url"] = "https://outside.invalid/"
        with patch.object(hosts, "_probe") as probe, self.assertRaises(ValueError):
            hosts.Hosts().chat("mistral", malicious, "high", 0)
        probe.assert_not_called()

    def test_pixel_byte_and_dimension_limits(self):
        raw = bytearray(base64.b64decode(JPEG.partition(",")[2]))
        pos = raw.index(b"\xff\xc0")
        raw[pos + 5:pos + 9] = struct.pack(">HH", 5000, 5000)
        big_jpeg = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
        for image in (png(0, 1), png(8193, 1), png(8192, 4096), big_jpeg):
            with self.assertRaises(ValueError):
                vision.validate("qwen", image)
        with self.assertRaisesRegex(ValueError, "6 MiB"):
            vision.validate("qwen", "data:image/png;base64," + "A" * (8 * 1024**2 + 1))

    def test_mistral_fast_and_fallback_keep_image_and_model_alias(self):
        for native, mode in ((True,"fast"), (False,"vision")):
            info = dict(ready=True, nativeVision=native, vision=True, codeReady=True,
                        centerProfile="turbolong")
            messages = vision.attach("mistral", QUESTION, png())
            with (patch.object(hosts, "_probe", return_value=info),
                  patch.object(hosts, "stream_chat", return_value={"text": "창"}) as stream):
                hosts.Hosts().chat("mistral", messages, "high", 0, on_event=lambda event: None)
                self.assertEqual(stream.call_args.kwargs["headers"]["X-Nano-Mode"], mode)
                payload = stream.call_args.args[1]
                self.assertEqual(payload["model"], "mistral-5-nano-local")
                self.assertEqual(payload["messages"], messages)
                self.assertFalse(payload["cache_prompt"])
                self.assertEqual(payload.get("cache_persist"), False if native else None)

    def test_missing_projection_prevents_upload(self):
        for model in ("qwen", "mistral"):
            messages = vision.attach(model, QUESTION, JPEG)
            with (patch.object(hosts, "_probe", return_value=dict(ready=True, vision=False)),
                  patch.object(hosts, "_request") as request, self.assertRaisesRegex(RuntimeError, "mmproj")):
                hosts.Hosts().chat(model, messages, "high", 0)
            request.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            child = hosts._Child(Mock(), Path(tmp))
            with self.assertRaisesRegex(RuntimeError, "mmproj"):
                hosts._image_mode("qwen", {}, child)
            projector = child.folder / hosts._PROJECTOR
            projector.parent.mkdir(parents=True)
            projector.touch()
            self.assertEqual(hosts._image_mode("qwen", {}, child), "fast")

    def test_qwen_uses_chat_endpoint_and_disables_cache(self):
        state = {"data": [{"id": "atomic-qwen4", "architecture": {"input_modalities":["image", "text"]}}]}
        messages = vision.attach("qwen", QUESTION, JPEG)
        with patch.object(hosts, "_request", side_effect=[
                state, {"choices": [{"message": {"content": "답"}}]}]) as request:
            self.assertEqual(hosts.Hosts().chat("qwen", messages, "low", 32)["text"], "답")
            _, route, payload = request.call_args.args
            self.assertEqual(route, "/v1/chat/completions")
            self.assertEqual(payload["messages"], messages)
            self.assertFalse(payload["cache_capture"])
            self.assertFalse(payload["cache_persist"])
        with patch.object(hosts, "_request", side_effect=[state, RuntimeError(JPEG)]):
            with self.assertRaises(RuntimeError) as error:
                hosts.Hosts().chat("qwen", messages, "high", 8)
            self.assertNotIn("base64", str(error.exception))


if __name__ == "__main__":
    unittest.main()
