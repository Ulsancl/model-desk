"""Local, in-memory audio helpers. No new model, network or filesystem access."""
from __future__ import annotations
from io import BytesIO
import re
import struct
import wave


def checked_wav(raw: bytes) -> bytes:
    """Reject partial RIFF files and short PCM payloads before handing them to a player."""
    error = "음성이 비어 있거나 중간에 잘렸습니다. 더 짧은 문장으로 다시 시도하세요."
    if (len(raw) < 44 or len(raw) > 20 * 1024**2 or raw[:4] != b"RIFF"
            or struct.unpack_from("<I", raw, 4)[0] + 8 != len(raw)):
        raise ValueError(error)
    try:
        with wave.open(BytesIO(raw), "rb") as audio:
            count = audio.getnframes()
            size = audio.getnchannels() * audio.getsampwidth()
            if not count or not audio.getframerate():
                raise ValueError(error)
            # wave는 불완전한 마지막 프레임을 버리고 개수를 계산한다.
            # 부가 청크와 홀수 길이의 패딩을 건너뛰어 실제 data 선언값을 대조한다.
            offset = 12
            while True:
                tag, length = struct.unpack_from("<4sI", raw, offset)
                offset += 8
                if offset + length > len(raw):
                    raise ValueError(error)
                if tag == b"data":
                    if length != count * size:
                        raise ValueError(error)
                    break
                offset += length + (length & 1)
    except (wave.Error, EOFError, struct.error, RuntimeError):
        raise ValueError(error) from None
    return raw


class SpeechBuffer:
    """Consume text deltas in order; only send settled prose, never code or hyperlinks."""
    _boundary = re.compile(r'(?<=[.!?。！？])(?=\s)|\n')
    _skip = re.compile(r'https?://|www\.|mailto:|[<>\x60]|\]\(|^\s*(?:[#|]|[-*]\s)', re.I)

    def __init__(self):
        self.text = ""
        self.fence = ""
        self.closed = False

    def cancel(self):
        self.closed = True
        self.text = ""

    def feed(self, delta: str, *, final=False):
        if self.closed:
            return []
        if not isinstance(delta, str):
            raise ValueError("음성 변환에 필요한 문장 형식이 아닙니다.")
        self.text += delta
        if len(self.text) > 1_048_576:
            self.cancel()
            raise ValueError("문장이 너무 깁니다. 음성 변환을 중단했습니다.")
        output = []
        while self.text:
            marker = re.match(r'^[ \t]*(\x60{3,}|~{3,})', self.text)
            if marker or self.fence:
                end = self.text.find("\n")
                if end < 0:
                    break
                if marker:
                    token = marker[1]
                    if not self.fence:
                        self.fence = token
                    elif token.startswith(self.fence) and not self.text[marker.end():end].strip():
                        self.fence = ""
                self.text = self.text[end+1:]
                continue
            stop = self._boundary.search(self.text)
            if not stop and not final:
                break
            end = stop.end() if stop else len(self.text)
            sentence, self.text = self.text[:end].strip(), self.text[end:]
            if sentence and len(sentence) <= 1500 and not self._skip.search(sentence):
                output.append(sentence)
        if final:
            self.cancel()
        return output
