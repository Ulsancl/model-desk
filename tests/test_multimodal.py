"""Synthetic PNG, WAV and transcript checks, independent of GPUs or network services."""
import base64
import binascii
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave
import zlib

import integrations
import local_worker
import model_hosts
from multimodal import SpeechBuffer, checked_wav
import vision


def png(width=4, height=4):
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", binascii.crc32(tag + body))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress((b"\0" + b"\x00\xff\x00"*width)*height))
           + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(raw).decode()


class Pictures(unittest.TestCase):
    def test_two_and_four_ordered_images_once_and_no_persistence(self):
        for model in ("qwen", "mistral"):
            pictures = [png(5), png(6), png(7), png(8)]
            original = [{"role": "user", "content": "두 화면을 대조하세요."}]
            for n in (2, 4):
                payload = vision.attach(model, original, pictures[:n])
                self.assertEqual([p["image_url"]["url"] for p in payload[0]["content"][:-1]], pictures[:n])
                self.assertEqual(vision.image_count(pictures[:n]), n)
                self.assertTrue(vision.has_image(model, payload))
                with patch.object(model_hosts, "_probe", return_value={"ready": True, "nativeVision": True}), \
                        patch.object(model_hosts, "stream_chat", return_value={"text": "답변"}) as stream:
                    model_hosts.Hosts().chat(model, payload, "high", 0, on_event=lambda event: None)
                    args = stream.call_args.args[1]
                    self.assertEqual(args["messages"], payload)
                    for key in ("cache_prompt", "cache_capture", "cache_persist"):
                        self.assertIs(args[key], False)
                self.assertIsInstance(original[0]["content"], str)
            with self.assertRaises(ValueError):
                vision.validate("glimmer", pictures)

    def test_reject_whole_batch_and_untrusted_direct_requests(self):
        picture = png()
        for photos in ([], [picture] * 5, [picture, ""], [picture, "https://invalid/"], [[picture]]):
            with self.assertRaises(ValueError):
                vision.validate("qwen", photos)
        rich = vision.attach("qwen", [{"role": "user", "content": "검증"}], [picture, picture])
        rich[0]["content"][1]["image_url"]["url"] = "file:///private"
        with self.assertRaises(ValueError), patch.object(model_hosts, "_probe") as probe:
            model_hosts.Hosts().chat("qwen", rich, "low", 128)
        probe.assert_not_called()

    def test_aggregate_limits(self):
        picture = png()
        size = len(base64.b64decode(picture.partition(",")[2]))
        with patch.object(vision, "MAX_BYTES", size + 1), self.assertRaisesRegex(ValueError, "6 MiB"):
            vision.validate("qwen", [picture, picture])
        with patch.object(vision, "MAX_PIXELS", 17), self.assertRaisesRegex(ValueError, "픽셀"):
            vision.validate("qwen", [picture, picture])

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Optional Pillow")
    def test_real_screenshot_overview_and_detail(self):
        images = vision.screenshot(png(3200, 2400), [200, 150, 1200, 590])
        self.assertEqual([vision._inspect(x)[1:] for x in images], [(512, 384), (1000, 440)])
        self.assertTrue(vision.has_image("qwen", vision.attach(
            "qwen", [{"role": "user", "content": "작은 글자 확인"}], images)))

    def test_box_coordinates_are_strict_and_bounded(self):
        for box in ([0, 0, 0, 1], [True, 0, 4, 4], [-1, 0, 2, 2], [0, 0, 5, 4], None):
            with self.assertRaises(ValueError):
                vision.screenshot(png(), box)


class Speech(unittest.TestCase):
    def test_timestamp_units_and_untouched_original(self):
        segments = local_worker.timed_segments([SimpleNamespace(t0=3, t1=125, text=" 12월 28일 "),
                                                SimpleNamespace(t0=12345, t1=12465, text="금액은 1,500원입니다.")])
        raw = "WHISPER1\n" + json.dumps(dict(segments=segments, count=len(segments)))
        answer = integrations.transcript(raw)
        self.assertEqual(answer["segments"][0]["text"], " 12월 28일 ")
        self.assertIn("[00:00.030–00:01.250] 12월 28일", answer["text"])
        self.assertIn("[02:03.450–02:04.650]", answer["text"])
        self.assertEqual(integrations.transcript("이전 결과"), {"text": "이전 결과"})
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "한글 녹음.wav"
            model = Path(tmp) / "speech.bin"
            data.touch()
            model.touch()
            handler = integrations.Integrations(tmp)
            with patch.object(handler, "_worker", return_value=raw):
                self.assertEqual(handler.run(dict(action="whisper", path=str(data)),
                                             dict(whisper=str(model)), []), answer)

    def test_missing_malformed_and_truncated_segments(self):
        for raw in ("WHISPER1\n{", 'WHISPER1\n{"segments":[],"count":0}',
                    'WHISPER1\n{"count":1,"segments":[{"start_ms":50,"end_ms":20,"text":"불가"}]}',
                    'WHISPER1\n{"count":2,"segments":[{"start_ms":10,"end_ms":20,"text":"일부"}]}'):
            with self.assertRaises(ValueError):
                integrations.transcript(raw)
        for time in (-1, 180001, True):
            with self.assertRaises(ValueError):
                local_worker.timed_segments([SimpleNamespace(t0=time, t1=time, text="문장")])

    def test_partial_wav_is_rejected_even_with_repaired_riff_length(self):
        out = BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", ""))
            w.writeframes(b"\0\0" * 800)
        raw = out.getvalue()
        self.assertEqual(checked_wav(raw), raw)
        broken = raw[:4] + struct.pack("<I", len(raw)-10) + raw[8:-2]
        for sample in (raw[:-2], broken, b""):
            with self.assertRaises(ValueError):
                checked_wav(sample)

    def test_sentence_buffer_skips_fences_urls_and_unfinished_text(self):
        buf = SpeechBuffer()
        self.assertEqual(buf.feed("첫 값은 1."), [])
        self.assertEqual(buf.feed("25입니다. 다음 문장!\n" + chr(96)*2), ["첫 값은 1.25입니다.", "다음 문장!"])
        self.assertEqual(buf.feed(chr(96)+"js\nX();\n"+chr(96)*3+"\nhttps://example.test/\n보류"), [])
        self.assertEqual(buf.feed("", final=True), ["보류"])

    def test_explicit_speech_cancel_stops_queued_sentences(self):
        handler = integrations.Integrations(".")
        event = threading.Event()
        with patch.object(handler, "run", return_value={"audio": "fixture"}) as run:
            chunks = handler.speak_sentences(["첫 문장. 두 번째 문장. "], {}, event)
            self.assertEqual(next(chunks), {"audio": "fixture"})
            event.set()
            with self.assertRaises(InterruptedError):
                next(chunks)
            self.assertEqual(run.call_count, 1)
