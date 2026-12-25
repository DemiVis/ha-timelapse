"""Tiny JPEG helpers: sanity check, read dimensions, add a comment segment."""

from __future__ import annotations

import struct


def looks_like_jpeg(data: bytes) -> bool:
    return len(data) > 4 and data[:2] == b"\xff\xd8" and data.rstrip(b"\x00")[-2:] == b"\xff\xd9"


def dimensions(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) from the first SOF marker, or None."""
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + seg_len
    return None


def with_comment(data: bytes, text: str) -> bytes:
    """Insert a COM (comment) segment right after SOI. The image data is untouched."""
    payload = text.encode("utf-8")[:65533]
    seg = b"\xff\xfe" + struct.pack(">H", len(payload) + 2) + payload
    return data[:2] + seg + data[2:]


def read_comments(data: bytes) -> list[str]:
    out, i, n = [], 2, len(data)
    while i + 4 <= n and data[i] == 0xFF:
        marker = data[i + 1]
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker == 0xFE:
            out.append(data[i + 4:i + 2 + seg_len].decode("utf-8", "replace"))
        if marker == 0xDA:  # start of scan: no more headers
            break
        i += 2 + seg_len
    return out
