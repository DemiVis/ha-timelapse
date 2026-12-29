"""MP4 container helpers.

While recording, a video must be readable at any moment (crash safety, "video so far"), so ffmpeg writes
it in fragments. A finished file must be an ordinary MP4: a fragmented one doesn't state its length, so
browsers have to read all of it first, and TV browsers just play the part they have. ffmpeg's hybrid mode
gives both: fragments while recording, turned into an ordinary MP4 at the end by writing only an index.
"""

from __future__ import annotations

import logging
import struct
import subprocess
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)
FRAGMENTED = "+frag_every_frame+empty_moov+default_base_moof"
HYBRID = "+hybrid_fragmented+frag_every_frame+default_base_moof"


@lru_cache(maxsize=1)
def recording_movflags() -> str:
    """Flags for a file that is played while it grows (ffmpeg without hybrid mode: plain fragments)."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-h", "muxer=mp4"], capture_output=True,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    if "hybrid_fragmented" in out:
        return HYBRID
    log.warning("This ffmpeg has no hybrid MP4 mode: finished videos are rewritten once instead")
    return FRAGMENTED


def is_fragmented(path: Path) -> bool:
    """True if the file is (still) made of fragments, i.e. has a top-level `moof` box."""
    try:
        with path.open("rb") as f:
            for _ in range(8):                       # a fragment shows up within the first few boxes
                pos = f.tell()
                head = f.read(8)
                if len(head) < 8:
                    return False
                size, kind = struct.unpack(">I4s", head)
                if kind == b"moof":
                    return True
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                if size < 8:
                    return False
                f.seek(pos + size)
    except (OSError, struct.error):
        pass
    return False
