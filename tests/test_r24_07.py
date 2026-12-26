"""07. 실제 Piper와 오디오 장치를 사용하지 않는 웹 낭독 회귀 시험."""
import threading
import time
import unittest

from web_voice import WebVoice


WAV = 'data:audio/wav;base64,AAAA'


class WebVoiceTests(unittest.TestCase):
    def voice(self):
        voice = WebVoice('job', '.', {})
        self.assertTrue(voice.tts.piper_offline)
        voice.tts.run = lambda *args: {'audio': WAV}
        self.addCleanup(self.close_voice, voice)
        return voice

    def close_voice(self, voice):
        voice.stop()
        if voice.worker.ident is not None:
            voice.worker.join(2)
            self.assertFalse(voice.worker.is_alive())

    def assert_empty(self, voice):
        self.assertFalse(voice.pending)
        self.assertEqual(voice.bytes, 0)
        self.assertTrue(voice.input.empty())
        self.assertIsNone(voice.take()['audio'])

    def test_late_first_poll_cannot_revive_completed_audio(self):
        voice = self.voice()
        voice.feed('첫 문장.')
        voice.finish()
        voice.worker.start()
        voice.worker.join(2)
        self.assertEqual(len(voice.pending), 1)
        with voice.lock:
            voice.last_access = time.monotonic() - 121
        self.assertIsNone(voice.take()['audio'])
        self.assertTrue(voice.cancel.is_set())
        self.assert_empty(voice)

    def test_abandoned_audio_expires_without_any_poll_after_worker_exit(self):
        voice = self.voice()
        voice.IDLE_SECONDS = .15
        voice.feed('마지막 문장.')
        voice.finish()
        voice.worker.start()
        voice.worker.join(2)
        self.assertFalse(voice.worker.is_alive())
        self.assertTrue(voice.cancel.wait(2))
        self.assert_empty(voice)

    def test_stop_and_expiry_discard_late_synthesis_and_queued_input(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                voice = self.voice()
                began = threading.Event()

                def delayed(req, prefs, memories, cancel):
                    began.set()
                    cancel.wait(3)
                    return {'audio': WAV}

                voice.tts.run = delayed
                voice.feed('한 문장. ')
                voice.feed('다음 문장. ')
                voice.worker.start()
                self.assertTrue(began.wait(2))
                if explicit:
                    self.assertEqual(voice.take(stop=True), dict(done=True, audio=None, error=None))
                else:
                    self.expire(voice)
                self.assertTrue(voice.cancel.wait(2))
                voice.feed('늦은 문장.')
                voice.finish()
                voice.worker.join(2)
                self.assertFalse(voice.worker.is_alive())
                self.assert_empty(voice)

    @staticmethod
    def expire(voice):
        with voice.lock:
            voice.last_access -= 121
            voice.lock.notify_all()

    def test_late_packet_from_uncooperative_synthesizer_is_never_delivered(self):
        voice = self.voice()
        began = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(*args):
            yield {'audio': WAV}
            began.set()
            release.wait(3)
            yield {'audio': WAV}

        voice.tts.speak_sentences = delayed
        voice.worker.start()
        self.assertTrue(began.wait(2))
        voice.stop()
        release.set()
        voice.worker.join(2)
        self.assertFalse(voice.worker.is_alive())
        self.assert_empty(voice)

    def test_input_overflow_stops_without_blocking_text_generation(self):
        voice = self.voice()
        for _ in range(voice.input.maxsize + 1):
            voice.feed('텍스트')
        self.assertTrue(voice.cancel.is_set())
        self.assertTrue(voice.take()['error'])
        self.assert_empty(voice)

    def test_full_input_can_finish_without_dropping_text(self):
        voice = self.voice()
        for _ in range(voice.input.maxsize):
            voice.feed('가')
        voice.finish()
        voice.finish()
        voice.feed('무시')
        texts = []

        def synthesize(req, *args):
            texts.append(req['text'])
            return {'audio': WAV}

        voice.tts.run = synthesize
        voice.worker.start()
        voice.worker.join(2)
        self.assertEqual(texts, ['가' * voice.input.maxsize])
        self.assertEqual(voice.take(), dict(done=True, audio=WAV, error=None))
        self.assert_empty(voice)

    def test_slow_player_drains_in_order_for_count_and_byte_limits(self):
        for count, limit in ((10, WebVoice.MAX_AUDIO), (2, 2 * len(WAV))):
            with self.subTest(count=count):
                voice = self.voice()
                voice.MAX_AUDIO = limit
                reached = threading.Event()
                packets = [WAV[:-1] + chr(65 + i) for i in range(count + 1)]

                def burst(*args):
                    for idx, audio in enumerate(packets):
                        if idx == count:
                            reached.set()
                        yield {'audio': audio}

                voice.tts.speak_sentences = burst
                voice.worker.start()
                self.assertTrue(reached.wait(2))
                self.assertEqual(len(voice.pending), count)
                self.assertEqual(voice.bytes, count * len(WAV))
                first = voice.take()
                self.assertFalse(first['done'])
                voice.worker.join(2)
                self.assertFalse(voice.worker.is_alive())
                results = [first] + [voice.take() for _ in range(count)]
                self.assertEqual([row['audio'] for row in results], packets)
                self.assertTrue(results[-1]['done'])
                self.assert_empty(voice)

    def test_stop_and_expiry_wake_blocked_producer(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                voice = self.voice()
                voice.MAX_AUDIO = len(WAV)
                reached = threading.Event()

                def burst(*args):
                    yield {'audio': WAV}
                    reached.set()
                    yield {'audio': WAV}

                voice.tts.speak_sentences = burst
                voice.worker.start()
                self.assertTrue(reached.wait(2))
                if explicit:
                    self.assertEqual(voice.take(stop=True), dict(done=True, audio=None, error=None))
                else:
                    self.expire(voice)
                voice.worker.join(2)
                self.assertFalse(voice.worker.is_alive())
                self.assertTrue(voice.cancel.is_set())
                self.assert_empty(voice)

    def test_impossible_packet_fails_immediately(self):
        voice = self.voice()
        voice.MAX_AUDIO = len(WAV) - 1
        voice.feed('문장.')
        voice.finish()
        voice.worker.start()
        voice.worker.join(2)
        self.assertFalse(voice.worker.is_alive())
        self.assertTrue(voice.take()['error'])
        self.assert_empty(voice)
