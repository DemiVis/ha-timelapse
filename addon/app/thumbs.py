"""Small pictures for the page's lists, made on demand and kept in memory only (no disk writes)."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from pathlib import Path

KEEP = 400          # about 10 kB each
LOWRES = 3          # decode the JPEG at 1/8 size: 3072x2048 -> 384x256, a fraction of the work


class Thumbs:
    def __init__(self) -> None:
        self._cache: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self._slots = asyncio.Semaphore(2)

    async def get(self, path: Path) -> bytes | None:
        try:
            key = (str(path), path.stat().st_mtime_ns)
        except OSError:
            return None
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        async with self._slots:
            if key not in self._cache:
                data = await self._make(path, LOWRES) or await self._make(path, 0)
                if not data:
                    return None
                self._cache[key] = data
                while len(self._cache) > KEEP:
                    self._cache.popitem(last=False)
        return self._cache.get(key)

    @staticmethod
    async def _make(path: Path, lowres: int) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            "nice", "-n", "10", "ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "1",
            *(["-lowres", str(lowres)] if lowres else []), "-c:v", "mjpeg", "-i", str(path),
            "-vf", "scale=192:-2", "-frames:v", "1", "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return out if proc.returncode == 0 else b""
