"""Turn a job's saved frames into one video (e.g. a year of daily frames).

The video is rebuilt from all frames each time and replaces the previous one atomically:
    /media/<subdir>/series/<slug>__<camera>__series.mp4
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import naming
from .jpeg import dimensions
from .options import Options
from .parse import VBV_BUFFER_S
from .runner import Paths, iso, probe_duration

log = logging.getLogger(__name__)
UTC = timezone.utc


class RenderError(RuntimeError):
    pass


@dataclass
class SeriesInfo:
    frames: list[Path]

    @property
    def count(self) -> int:
        return len(self.frames)

    @staticmethod
    def ts_of(p: Path) -> str:
        return p.stem.rsplit("__", 1)[-1]


def series_frames(paths: Paths, slug: str, camera: str) -> SeriesInfo:
    return SeriesInfo(sorted(paths.frames.glob(f"{slug}__{camera}__*.jpg")))


def series_path(paths: Paths, slug: str, camera: str) -> Path:
    return paths.series / f"{slug}__{camera}__series.mp4"


async def render_series(slug: str, name: str, camera: str, opts: Options, paths: Paths) -> dict:
    info = series_frames(paths, slug, camera)
    if not info.count:
        raise RenderError(f"No saved frames for {slug} on {camera}")
    last = info.frames[-1].read_bytes()
    dims = dimensions(last)
    if not dims:
        raise RenderError(f"Can't read the size of {info.frames[-1].name}")
    w, h = dims[0] // 2 * 2, dims[1] // 2 * 2
    out = series_path(paths, slug, camera)
    tmp = paths.partial / f"{out.stem}.rendering.mp4"
    fps = opts.playback_fps
    # Every frame is scaled/padded to the newest frame's size, so a camera resolution change
    # part-way through a long series doesn't break the video.
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p")
    cmd = ["nice", "-n", "10", "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps), "-i", "pipe:0",
           "-vf", vf, "-c:v", "libx264", "-preset", opts.encoder_preset, "-crf", str(opts.crf),
           "-maxrate", f"{opts.max_bitrate_mbps:g}M", "-bufsize", f"{VBV_BUFFER_S * opts.max_bitrate_mbps:g}M",
           "-g", str(fps), "-threads", str(opts.encoder_threads),
           "-metadata", f"title={name} (series)",
           "-metadata", f"comment={naming.APP_NAME} {slug} {camera} {info.count} frames "
                        f"{SeriesInfo.ts_of(info.frames[0])}-{SeriesInfo.ts_of(info.frames[-1])}",
           "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    started = datetime.now(UTC)
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)

    async def feed() -> None:
        try:
            for p in info.frames:
                proc.stdin.write(await asyncio.to_thread(p.read_bytes))
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    feeder = asyncio.create_task(feed())
    err = await proc.stderr.read()
    await feeder
    rc = await proc.wait()
    if rc != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RenderError(f"ffmpeg exited with code {rc}: {err.decode('utf-8', 'replace').strip()[-300:]}")
    os.replace(tmp, out)                      # atomic: the old series video is replaced in one step
    secs = (datetime.now(UTC) - started).total_seconds()
    log.info("[%s] rendered %d frames into %s in %.1f s", slug, info.count, out.name, secs)
    return {
        "slug": slug, "name": name, "camera": camera, "frames": info.count,
        "first_frame": SeriesInfo.ts_of(info.frames[0]), "last_frame": SeriesInfo.ts_of(info.frames[-1]),
        "video_path": str(out), "media_url": paths.media_url(out),
        "media_content_id": "media-source://media_source/local/" + out.relative_to(paths.root.parent).as_posix(),
        "poster_url": paths.media_url(info.frames[-1]),
        "video_seconds": await probe_duration(out), "video_bytes": out.stat().st_size,
        "render_seconds": round(secs, 1), "rendered_at": iso(datetime.now(UTC)),
    }
