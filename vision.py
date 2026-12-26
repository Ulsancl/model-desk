"""Local PNG/JPEG inputs, validated together. Cropping is explicit and optional."""
from __future__ import annotations

import base64
import binascii
import re
import struct

MAX_BYTES = 6 * 1024**2
MAX_IMAGES = 4
MAX_SIDE = 8192
MAX_PIXELS = 16_777_216
_PNG = "data:image/png;base64,"
_JPEG = "data:image/jpeg;base64,"
_BAD = "이미지 형식을 확인하세요. 현재 질문에 PNG·JPEG 최대 4장을 첨부할 수 있습니다."
_SIZE = "이미지 전체 용량은 6 MiB 이하여야 합니다."


def _dimensions(width, height):
    if not width or not height:
        raise ValueError(_BAD)
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise ValueError("이미지를 줄여 주세요. 한 변은 8192픽셀, 전체는 16,777,216픽셀까지 지원합니다.")


def _png(raw):
    # Check the container without expanding compressed raster or metadata.
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError(_BAD)
    pos, pixels = 8, 0
    for index in range(4096):
        if pos + 12 > len(raw):
            break
        size, tag = struct.unpack_from(">I4s", raw, pos)
        end = pos + 8 + size
        if end + 4 > len(raw) or tag in (b"acTL", b"fcTL", b"fdAT"):
            break
        if binascii.crc32(memoryview(raw)[pos+4:end]) != struct.unpack_from(">I", raw, end)[0]:
            break
        if index == 0:
            if tag != b"IHDR" or size != 13:
                break
            w, h, depth, color, comp, filt, interlace = struct.unpack_from(">IIBBBBB", raw, pos+8)
            _dimensions(w, h)
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if depth not in depths.get(color, ()) or comp or filt or interlace > 1:
                break
        elif tag == b"IHDR":
            break
        elif tag == b"IDAT":
            pixels += size
        elif tag == b"IEND":
            if pixels and not size and end + 4 == len(raw):
                return w, h
            break
        pos = end + 4
    raise ValueError(_BAD)


# In scan data FF00 is a stuffed byte, FFD0..FFD7 are restart markers.
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")


def _jpeg(raw):
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError(_BAD)
    pos, frame, scan = 2, False, False
    for _ in range(4096):
        if pos + 2 > len(raw) or raw[pos] != 255:
            break
        pos += 1
        while pos < len(raw) and raw[pos] == 255:
            pos += 1
        if pos >= len(raw):
            break
        marker = raw[pos]
        pos += 1
        if marker == 0xd9:
            if scan and pos == len(raw):
                return w, h
            break
        if marker < 0xc0 or 0xd0 <= marker <= 0xd8 or pos + 2 > len(raw):
            break
        size = struct.unpack_from(">H", raw, pos)[0]
        end = pos + size
        if size < 2 or end > len(raw):
            break
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            if frame or marker not in (0xc0, 0xc1, 0xc2) or size < 11:
                break
            depth, h, w, channels = struct.unpack_from(">BHHB", raw, pos+2)
            _dimensions(w, h)
            if depth != 8 or channels not in (1, 3, 4) or size != 8 + 3 * channels:
                break
            frame = True
        elif marker == 0xda:
            if not frame or size < 8 or size != 6 + 2 * raw[pos+2]:
                break
            match = _NEXT_MARKER.search(raw, end)
            if not match or match.start() == end:
                break
            scan, end = True, match.start()
        elif marker == 0xdc:  # Do not accept dimensions redefined after the frame.
            break
        pos = end
    raise ValueError(_BAD)


def _inspect(image):
    if not isinstance(image, str) or not image.startswith((_PNG, _JPEG)):
        raise ValueError(_BAD)
    prefix = _PNG if image.startswith(_PNG) else _JPEG
    if len(image) - len(prefix) > ((MAX_BYTES + 2) // 3) * 4:
        raise ValueError(_SIZE)
    try:
        raw = base64.b64decode(image[len(prefix):], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError(_BAD) from None
    if len(raw) > MAX_BYTES:
        raise ValueError(_SIZE)
    width, height = (_png if prefix == _PNG else _jpeg)(raw)
    return raw, width, height


def _photos(image):
    if image is None or image == "":
        return []
    if isinstance(image, str):
        return [image]
    if not isinstance(image, list) or not 1 <= len(image) <= MAX_IMAGES:
        raise ValueError(_BAD)
    if not all(isinstance(item, str) and item for item in image):
        raise ValueError(_BAD)
    return image


def image_count(image):
    return len(_photos(image))


def validate(model: str, image: str | list[str] | None) -> None:
    photos = _photos(image)
    if photos and model not in ("qwen", "mistral"):
        raise ValueError("Glimmer는 텍스트 전용입니다. 이미지를 제거하거나 Qwen4 또는 미스트랄을 선택하세요.")
    size = pixels = 0
    for data in photos:
        raw, width, height = _inspect(data)
        size += len(raw)
        pixels += width * height
        if size > MAX_BYTES:
            raise ValueError(_SIZE)
        if pixels > MAX_PIXELS:
            raise ValueError("여러 이미지의 총 픽셀 수는 16,777,216 이하여야 합니다.")


def screenshot(image: str, box: list[int]) -> list[str]:
    """Return a fresh 512px overview and a lossless detail. No filesystem or network input."""
    from io import BytesIO
    raw, width, height = _inspect(image)
    if (not isinstance(box, (list, tuple)) or len(box) != 4 or any(type(n) is not int for n in box)
            or not 0 <= box[0] < box[2] <= width or not 0 <= box[1] < box[3] <= height):
        raise ValueError("선택 영역은 이미지 안의 왼쪽·위·오른쪽·아래 픽셀 좌표로 입력하세요.")
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("이 환경에는 이미지 자르기에 필요한 Pillow가 없습니다.") from None
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as src:
            if src.size != (width, height) or getattr(src, "n_frames", 1) != 1:
                raise ValueError(_BAD)
            full = src.convert("RGBA")
            full.info.clear()
            detail = full.crop(tuple(box))
            full.thumbnail((512, 512), Image.Resampling.LANCZOS)
            urls = []
            for item in (full, detail):
                stream = BytesIO()
                item.save(stream, "PNG")
                if stream.tell() > MAX_BYTES:
                    raise ValueError(_SIZE)
                urls.append(_PNG + base64.b64encode(stream.getbuffer()).decode("ascii"))
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError(_BAD) from None
    validate("qwen", urls)
    return urls


def attach(model: str, messages: list[dict], image: str | list[str] | None) -> list[dict]:
    """Return a generation-only copy. Retain plain text in the caller's history."""
    validate(model, image)
    if not isinstance(messages, list) or not all(
            isinstance(m, dict) and isinstance(m.get("content"), str) for m in messages):
        raise ValueError("이미지는 현재 질문에만 첨부할 수 있습니다.")
    result = [m.copy() for m in messages]
    if image:
        if not result or result[-1].get("role") != "user":
            raise ValueError("이미지와 함께 질문을 입력하세요.")
        result[-1]["content"] = [
            *({"type": "image_url", "image_url": {"url": url}} for url in _photos(image)),
            {"type": "text", "text": result[-1]["content"]},
        ]
    return result


def has_image(model: str, messages: list[dict]) -> bool:
    """Validate rich input at the host boundary, even for direct Python callers."""
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError(_BAD)
    found = False
    for i, message in enumerate(messages):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if (i != len(messages) - 1 or message.get("role") != "user" or not 2 <= len(content) <= MAX_IMAGES + 1
                or not all(isinstance(part, dict) for part in content)):
            raise ValueError(_BAD)
        prompt = content[-1]
        if prompt.keys() != {"type", "text"} or prompt["type"] != "text" or not isinstance(prompt["text"], str):
            raise ValueError(_BAD)
        photos = []
        for photo in content[:-1]:
            url = photo.get("image_url")
            if (photo.keys() != {"type", "image_url"} or photo["type"] != "image_url"
                    or not isinstance(url, dict) or url.keys() != {"url"}):
                raise ValueError(_BAD)
            photos.append(url["url"])
        validate(model, photos)
        found = True
    return found
