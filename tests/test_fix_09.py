"""네트워크, 실제 음성 출력, 모델 없이 검증하는 WAV와 CLI 회귀 시험."""
import base64
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch
import wave

import desk_cli
import integrations
from multimodal import checked_wav


def wav(size=4, channels=1, width=2):
    buf = BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((channels, width, 16000, 0, "NONE", ""))
        stream.writeframes(bytes(size))
    return buf.getvalue()


def packet(raw):
    return {"audio": "data:audio/wav;base64," + base64.b64encode(raw).decode()}


class WavTests(unittest.TestCase):
    def test_unaligned_data_with_valid_riff_size(self):
        for raw in (wav(3), wav(7, 2), wav(5, 1, 3)):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                checked_wav(raw)
        raw = wav(2)
        with self.assertRaises(ValueError):
            checked_wav(raw[:40] + struct.pack("<I", 3) + raw[44:])

    def test_odd_metadata_and_valid_8_bit_audio(self):
        raw = wav(3, width=1)
        junk = b"JUNK" + struct.pack("<I", 5) + b"data!\x00"
        raw = raw[:4] + struct.pack("<I", len(raw) + len(junk) - 8) + raw[8:36] + junk + raw[36:]
        self.assertEqual(checked_wav(raw), raw)

    def test_metadata_declared_past_end(self):
        raw = wav()
        malformed = raw[:12] + b"JUNK" + struct.pack("<I", 1024) + raw[20:]
        with self.assertRaisesRegex(ValueError, "잘렸습니다"):
            checked_wav(malformed)

    def test_offline_cache_miss_cannot_download_or_launch(self):
        with tempfile.TemporaryDirectory() as folder, patch("integrations.urlopen") as download, \
                patch("integrations._process") as process:
            handler = integrations.Integrations(folder, piper_offline=True)
            with self.assertRaisesRegex(ValueError, "로컬 Piper"):
                next(handler.speak_sentences(["테스트."], {"piper": ""}))
            download.assert_not_called()
            process.assert_not_called()

    def test_worker_enforces_offline_flags_and_rejects_partial_wav(self):
        with tempfile.TemporaryDirectory() as folder, patch("integrations._native", return_value="uv"), \
                patch("integrations._process") as process:
            proc = process.return_value.__enter__.return_value
            proc.stdout.read.return_value = b""
            def output():
                Path(process.call_args.args[0][-1]).write_bytes(wav(3))
            proc.stdin.close.side_effect = output
            handler = integrations.Integrations(folder, piper_offline=True)
            with self.assertRaisesRegex(ValueError, "잘렸습니다"):
                handler._worker({"action": "piper", "text": "모의 낭독"})
            argv = process.call_args.args[0]
            self.assertIn("--offline", argv)
            self.assertIn("--no-python-downloads", argv)
            self.assertNotIn("모의 낭독", argv)

    def test_cancel_during_synthesis_discard_packet(self):
        event = threading.Event()
        def cancel(*args):
            event.set()
            return packet(wav())
        handler = integrations.Integrations(".")
        with patch.object(handler, "run", side_effect=cancel), self.assertRaises(InterruptedError):
            next(handler.speak_sentences(["한 문장. "], {}, event))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.out = self.enterContext(redirect_stdout(StringIO()))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"LOCALAPPDATA": folder}))
        self.enterContext(patch("desk_cli.sys.platform", "win32"))
        self.sound = Mock(SND_MEMORY=4)
        self.enterContext(patch.dict("sys.modules", {"winsound": self.sound}))
        self.enterContext(patch("desk_cli.time.sleep"))
        self.approve = self.enterContext(patch("desk_cli.approve", return_value=True))
        self.tts = self.enterContext(patch.object(integrations.Integrations, "run", return_value=packet(wav())))
        self.api = Mock(return_value={"models": {"qwen": {"online": True}},
                                      "profiles": {"qwen": {"default": "low"}}})
        self.cli = desk_cli.Terminal(self.api)
        self.end = dict(id="mine", active=False, cursor=2, delta="마지막", result={"thread": 7})

    def test_opt_in_denial_off_and_single_use(self):
        self.api.side_effect = [{"id": "mine"}, self.end] * 5
        self.cli.run("chat")
        self.approve.return_value = False
        self.cli.command("/speak on")
        self.cli.run("chat")
        self.approve.return_value = True
        self.cli.command("/speak on")
        self.cli.command("/speak off")
        self.cli.run("chat")
        self.tts.assert_not_called()
        self.cli.command("/speak on")
        self.cli.run("chat")
        self.cli.run("chat")
        self.assertEqual(self.approve.call_count, 3)
        self.tts.assert_called_once()
        self.sound.PlaySound.assert_called_once_with(wav(), 4)

    def test_terminal_chat_plays_before_completion_and_flushes_once(self):
        played = threading.Event()
        self.sound.PlaySound.side_effect = lambda *_: played.set()
        def dispatch(op, **kwargs):
            if op == "state":
                return self.cli.state
            if op == "chat":
                return {"id": "mine"}
            if op == "history":
                return {"turns": [{"seconds": 1, "details": {}}]}
            self.assertEqual(op, "job")
            if kwargs["cursor"] == 0:
                return dict(id="mine", active=True, cursor=1, steps=["내부 단계"],
                            delta="첫 답변.\nhttps://example.test/\n둘")
            self.assertTrue(played.wait(2))
            return dict(self.end, delta="째! 마지막")
        self.api.side_effect = dispatch
        self.cli.command("/speak on")
        self.cli.command("질문")
        self.assertEqual(self.cli.thread, 7)
        self.assertEqual([c.args[0]["text"] for c in self.tts.call_args_list], ["첫 답변.", "둘째!", "마지막"])
        self.assertEqual(self.sound.PlaySound.call_count, 3)

    def test_ctrl_c_stops_playback_and_discards_queue(self):
        playing, stopped = threading.Event(), threading.Event()
        def play(audio, flags):
            if audio is None:
                stopped.set()
            else:
                playing.set()
                stopped.wait(2)
        self.sound.PlaySound.side_effect = play
        def dispatch(op, **kwargs):
            if op == "chat":
                return {"id": "mine"}
            if op == "cancel":
                self.assertTrue(stopped.is_set())
                return {}
            if kwargs["cursor"] == 0:
                return dict(id="mine", active=True, cursor=1, delta="첫 문장. 다음 문장. 보류")
            if not stopped.is_set():
                self.assertTrue(playing.wait(2))
                raise KeyboardInterrupt
            return dict(self.end, result={"cancelled": True})
        self.api.side_effect = dispatch
        self.cli.command("/speak on")
        with self.assertRaisesRegex(RuntimeError, "중지"):
            self.cli.run("chat")
        self.assertIn(call("cancel", id="mine"), self.api.call_args_list)
        self.assertTrue(self.tts.call_args.args[3].is_set())
        self.tts.assert_called_once()
        self.assertEqual(self.sound.PlaySound.call_args_list, [call(wav(), 4), call(None, 0)])

    def test_failed_or_replaced_job_never_flushes_pending_text(self):
        for job in (dict(self.end, result={"error": "실패"}), dict(self.end, id="other"),
                    dict(self.end, result={"cancelled": True})):
            self.api.side_effect = [{"id": "mine"}, dict(id="mine", active=True, cursor=1, delta="미완"), job]
            self.cli.command("/speak on")
            with self.assertRaises(RuntimeError):
                self.cli.run("chat")
        self.tts.assert_not_called()
        self.sound.PlaySound.assert_not_called()

    def test_broken_audio_cannot_break_chat_or_play(self):
        self.tts.return_value = packet(wav(3))
        self.api.side_effect = [{"id": "mine"}, self.end]
        self.cli.command("/speak on")
        self.assertEqual(self.cli.run("chat"), {"thread": 7})
        self.assertIn("낭독을 중단", self.out.getvalue())
        self.sound.PlaySound.assert_not_called()

    def test_interrupt_after_saved_answer_only_stops_audio(self):
        self.api.side_effect = [{"id": "mine"}, self.end]
        self.cli.command("/speak on")
        original = desk_cli.ReplySpeech
        def interrupt(model):
            speech = original(model)
            speech.done.wait = Mock(side_effect=KeyboardInterrupt)
            return speech
        with patch("desk_cli.ReplySpeech", side_effect=interrupt):
            self.assertEqual(self.cli.run("chat"), self.end["result"])
        self.assertNotIn(call("cancel", id="mine"), self.api.call_args_list)
        self.assertIn("낭독을 중지", self.out.getvalue())
