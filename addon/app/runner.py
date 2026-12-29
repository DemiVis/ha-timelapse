"""Executes one occurrence of a job: capture on a fixed time grid, encode, finish."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

from . import naming
from .camera import CameraGrabber, Frame
from .jobs import Job
from .jpeg import with_comment
from .mp4 import is_fragmented, recording_movflags
from .options import Options
from .parse import VBV_BUFFER_S

log = logging.getLogger(__name__)
UTC = timezone.utc
SERIES_GRACE_S = 60          # a series frame may be taken at most this late
UNREACHABLE_AFTER_S = float(os.environ.get("APP_UNREACHABLE_AFTER_S", 600))  # fail after this long with no frame
DISK_CHECK_EVERY_S = 30
QUEUE_WARN = 60


def ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


@dataclass
class Paths:
    root: Path

    @property
    def videos(self) -> Path: return self.root / "videos"
    @property
    def frames(self) -> Path: return self.root / "frames"
    @property
    def posters(self) -> Path: return self.root / "posters"
    @property
    def partial(self) -> Path: return self.root / ".partial"
    @property
    def series(self) -> Path: return self.root / "series"

    def ensure(self) -> None:
        for p in (self.videos, self.frames, self.posters, self.partial, self.series):
            p.mkdir(parents=True, exist_ok=True)

    def media_url(self, path: Path) -> str:
        rel = path.relative_to(self.root.parent).as_posix()
        return f"/media/local/{rel}"


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


async def probe_duration(path: Path) -> float:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    try:
        return round(float(out.decode().strip()), 3)
    except ValueError:
        return 0.0


class RunFailed(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason, self.message = reason, message


@dataclass
class Run:
    job: Job
    camera: str                  # one camera of the job (a multi-camera job has one Run per camera)
    occurrence: datetime
    grabber: CameraGrabber
    opts: Options
    paths: Paths
    emit: Callable[[str, dict], Awaitable[None]]
    save_state: Callable[["Run"], None]
    part: int = 1
    frames_fed: int = 0          # frames sent to the encoder (incl. repeats)
    frames_ok: int = 0           # real frames captured
    frames_missed: int = 0
    frames_saved: int = 0
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    status: str = "starting"
    cancelled: bool = False
    _last: Frame | None = None
    _queue: asyncio.Queue | None = None
    _proc: asyncio.subprocess.Process | None = None
    _ffmpeg_err: bytes = b""
    _cancel_evt: asyncio.Event = field(default_factory=asyncio.Event)
    result: dict | None = None          # finished/failed event data (file paths for the run record)

    def cancel(self) -> None:
        self.cancelled = True
        self._cancel_evt.set()

    # ---------------------------------------------------------- properties
    @property
    def key(self) -> str:
        """Run key: job slug + camera (one of these runs at a time)."""
        return f"{self.job.slug}__{self.camera}"

    @property
    def base(self) -> str:
        return f"{self.job.slug}__{self.camera}__{ts(self.occurrence)}"

    @property
    def end(self) -> datetime:
        return self.occurrence + timedelta(seconds=self.job.duration_s)

    @property
    def total_slots(self) -> int:
        return self.job.frames_planned

    @property
    def latest_frame(self) -> bytes | None:
        """Newest captured frame, kept in memory (no disk writes)."""
        return self._last.data if self._last is not None else None

    @property
    def video_so_far(self) -> Path | None:
        """The part file being written now (fragmented MP4: playable while it grows). The encoder
        holds back ~20 frames for look-ahead, so this trails the newest frame. Below 4 kB the file
        is only the header."""
        p = self.part_path(self.part)
        return p if p.exists() and p.stat().st_size > 4096 else None

    def part_path(self, n: int) -> Path:
        return self.paths.partial / f"{self.base}.part{n}.mp4"

    def summary(self) -> dict:
        return {
            "slug": self.job.slug, "name": self.job.name, "camera": self.camera,
            "status": self.status, "occurrence": iso(self.occurrence), "ends": iso(self.end),
            "frames": self.frames_ok, "missed_frames": self.frames_missed,
            "frames_planned": self.total_slots, "part": self.part, "output": self.job.output,
            "duration_s": self.job.duration_s,
            "elapsed_s": round(max(0.0, min((datetime.now(UTC) - self.occurrence).total_seconds(),
                                            self.job.duration_s)), 1),
        }

    # --------------------------------------------------------------- main
    async def execute(self) -> None:
        job = self.job
        self.grabber.stats.active_jobs.add(job.slug)
        try:
            if self.grabber.auth_failed:
                raise RunFailed("auth_failed", self.grabber.auth_failed)
            # a run that goes on after a restart has already started: the lower limit counts
            need = self.opts.min_free_gb_running if self.part > 1 else self.opts.min_free_gb_start
            if free_gb(self.paths.root) < need:
                raise RunFailed("disk_low", f"Only {free_gb(self.paths.root):.2f} GB free; "
                                            f"jobs need {need:g} GB to {'go on' if self.part > 1 else 'start'}")
            if self.part == 1:
                await self.emit(naming.EVENT_STARTED, self._event_base())
            # The encoder starts on the first real frame (see _feed), so a camera that never
            # answers leaves no empty ffmpeg process or part file behind.
            self.status = "capturing"
            self.save_state(self)
            await self._capture_loop()
            self.status = "finishing"
            result = await self._finish()
            self.status = "done"
            self.result = result
            await self.emit(naming.EVENT_FINISHED, result)
        except asyncio.CancelledError:
            # Add-on stopping: close this part cleanly so the next start resumes as a new part.
            self.status = "suspended"
            await asyncio.shield(self._close_encoder())
            self.save_state(self)
            log.info("[%s] suspended at part %d (%d frames so far)", self.key, self.part, self.frames_ok)
            raise
        except RunFailed as f:
            self.status = "failed"
            partial = await self._salvage()
            log.error("[%s] failed (%s): %s", self.key, f.reason, f.message)
            self.result = {**self._event_base(), "reason": f.reason, "message": f.message,
                           "frames": self.frames_ok, **partial}
            await self.emit(naming.EVENT_FAILED, self.result)
        finally:
            self.grabber.stats.active_jobs.discard(job.slug)

    async def finalize_only(self) -> None:
        """The window ended while the add-on was stopped: turn the saved parts into the video."""
        self.status = "finishing"
        try:
            parts = [self.part_path(i) for i in range(1, self.part + 1) if self.part_path(i).exists()]
            if self.job.output != "video" or not parts:
                raise RunFailed("camera_unreachable", "Run was interrupted and its window has ended")
            final = await self._assemble()
            self.status = "done"
            self.result = {"video_path": str(final)}
            await self.emit(naming.EVENT_FINISHED, {
                **self._event_base(), "ended_at": iso(datetime.now(UTC)), "frames": self.frames_ok,
                "missed_frames": self.frames_missed, "cancelled": False, "interrupted": True,
                "video_path": str(final), "media_url": self.paths.media_url(final),
                "media_content_id": "media-source://media_source/local/" +
                                    final.relative_to(self.paths.root.parent).as_posix(),
                "poster_url": None, "video_seconds": await probe_duration(final),
                "video_bytes": final.stat().st_size, "parts": self.part})
        except RunFailed as f:
            self.status = "failed"
            await self.emit(naming.EVENT_FAILED, {**self._event_base(), "reason": f.reason,
                                                  "message": f.message, "frames": self.frames_ok,
                                                  "partial_video_path": None, "partial_media_url": None})

    def _event_base(self) -> dict:
        return {"slug": self.job.slug, "name": self.job.name, "camera": self.camera,
                "output": self.job.output, "started_at": iso(self.started_at),
                "occurrence": iso(self.occurrence)}

    # ------------------------------------------------------------- capture
    async def _capture_loop(self) -> None:
        job = self.job
        interval = job.interval_s
        now = datetime.now(UTC)
        n = self.total_slots
        # First slot whose capture window has not closed yet (a slot may be taken up to
        # min(0.9 x interval, 60 s) late, so starting a fraction of a second late keeps slot 0).
        window = min(interval * 0.9, 60.0)
        late = (now - self.occurrence).total_seconds()
        k0 = 0 if (n == 1 or late <= window) else math.floor((late - window) / interval) + 1
        last_good = now
        next_disk_check = now
        next_state_save = now + timedelta(seconds=60)
        for k in range(k0, n):
            slot = self.occurrence + timedelta(seconds=k * interval)
            delay = (slot - datetime.now(UTC)).total_seconds()
            if delay > 0:
                try:
                    await asyncio.wait_for(self._cancel_evt.wait(), delay)
                except TimeoutError:
                    pass
            if self.cancelled:
                break
            if n == 1:
                deadline = max(slot, datetime.now(UTC)) + timedelta(seconds=SERIES_GRACE_S)
            else:
                deadline = slot + timedelta(seconds=min(interval * 0.9, 60.0))
            frame = await self.grabber.frame_for_slot(slot, deadline)
            now = datetime.now(UTC)
            if frame is not None:
                last_good = now
                self.frames_ok += 1
                self._last = frame
                await self._feed(frame.data)
                if job.keep_frames or job.output == "frames":
                    await self._save_frame(frame, slot)
            else:
                if self.grabber.auth_failed:
                    raise RunFailed("auth_failed", self.grabber.auth_failed)
                self.frames_missed += 1
                if self._last is not None:
                    await self._feed(self._last.data)   # keep the video's pacing even
                if n == 1:
                    raise RunFailed("camera_unreachable",
                                    f"No frame within {SERIES_GRACE_S} s: {self.grabber.stats.last_error}")
                if (now - last_good).total_seconds() > max(UNREACHABLE_AFTER_S, 3 * interval):
                    raise RunFailed("camera_unreachable",
                                    f"No frame for {(now - last_good).total_seconds():.0f} s: "
                                    f"{self.grabber.stats.last_error}")
            if now >= next_state_save:
                next_state_save = now + timedelta(seconds=60)
                self.save_state(self)
            if now >= next_disk_check:
                next_disk_check = now + timedelta(seconds=DISK_CHECK_EVERY_S)
                free = free_gb(self.paths.root)
                if free < self.opts.min_free_gb_running:
                    raise RunFailed("disk_low", f"Free space fell to {free:.2f} GB "
                                                f"(limit {self.opts.min_free_gb_running:g} GB)")
                if self._proc is not None and self._proc.returncode is not None:
                    raise RunFailed("encoder_error", self._encoder_error())

    async def _save_frame(self, frame: Frame, slot: datetime) -> None:
        name = f"{self.job.slug}__{self.camera}__{ts(slot)}.jpg"
        comment = (f"{naming.APP_NAME} | job: {self.job.name} | slug: {self.job.slug} | "
                   f"camera: {self.camera} | scheduled: {iso(slot)} | "
                   f"captured: {frame.captured_at.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z")
        data = with_comment(frame.data, comment)
        path = self.paths.frames / name
        await asyncio.to_thread(path.write_bytes, data)
        self.frames_saved += 1

    # ------------------------------------------------------------- encoder
    async def _start_encoder(self) -> None:
        o = self.opts
        out = self.part_path(self.part)
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            # Tiny probe: start encoding on the first frame instead of buffering ~5 MB of input first.
            "-probesize", "32", "-analyzeduration", "0",
            "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(o.playback_fps), "-i", "pipe:0",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
            "-c:v", "libx264", "-preset", o.encoder_preset, "-crf", str(o.crf),
            "-maxrate", f"{o.max_bitrate_mbps:g}M", "-bufsize", f"{VBV_BUFFER_S * o.max_bitrate_mbps:g}M",
            "-g", str(o.playback_fps), "-threads", str(o.encoder_threads),
            "-metadata", f"title={self.job.name}",
            "-metadata", f"comment={naming.APP_NAME} {self.job.slug} {self.camera} {iso(self.occurrence)}",
            # One fragment per frame and no output buffering: the file on disk is always playable up
            # to the newest frames (crash safety + "video so far" preview). See mp4.py.
            "-movflags", await asyncio.to_thread(recording_movflags), "-flush_packets", "1",
            "-f", "mp4", str(out),
        ]
        self._proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE)
        self._queue = asyncio.Queue()
        self._feeder = asyncio.create_task(self._feed_encoder())
        self._stderr_task = asyncio.create_task(self._read_stderr())
        log.info("[%s] encoding part %d -> %s", self.key, self.part, out.name)

    async def _read_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        self._ffmpeg_err = (await self._proc.stderr.read())[-4000:]

    def _encoder_error(self) -> str:
        msg = self._ffmpeg_err.decode("utf-8", "replace").strip().splitlines()
        return f"ffmpeg exited with code {self._proc.returncode}: " + (msg[-1] if msg else "no message")

    async def _feed(self, data: bytes) -> None:
        if self.job.output != "video":
            return
        if self._queue is None:
            await self._start_encoder()
        self._queue.put_nowait(data)
        self.frames_fed += 1
        if self._queue.qsize() == QUEUE_WARN:
            log.warning("[%s] encoder is %d frames behind capture", self.key, QUEUE_WARN)

    async def _feed_encoder(self) -> None:
        assert self._proc and self._proc.stdin
        while True:
            data = await self._queue.get()
            if data is None:
                break
            try:
                self._proc.stdin.write(data)
                await self._proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                break
        try:
            self._proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass

    async def _close_encoder(self) -> int:
        if self._proc is None:
            return 0
        if self._queue is None:
            return 0
        self._queue.put_nowait(None)
        await self._feeder
        rc = await self._proc.wait()
        await self._stderr_task
        return rc

    # -------------------------------------------------------------- finish
    async def _finish(self) -> dict:
        base = {**self._event_base(), "ended_at": iso(datetime.now(UTC)), "frames": self.frames_ok,
                "missed_frames": self.frames_missed, "cancelled": self.cancelled}
        if self.job.output == "frames":
            if self.frames_ok == 0:
                raise RunFailed("camera_unreachable", "No frames captured")
            return {**base, "frames_saved": self.frames_saved,
                    "frames_dir": str(self.paths.frames), "video_path": None, "media_url": None,
                    "poster_url": None, "video_seconds": 0, "video_bytes": 0}
        if self._proc is None and not any(self.part_path(i).exists() for i in range(1, self.part + 1)):
            raise RunFailed("camera_unreachable", f"No frames captured: {self.grabber.stats.last_error}")
        rc = await self._close_encoder()
        if rc != 0:
            raise RunFailed("encoder_error", self._encoder_error())
        final = await self._assemble()
        poster = self.paths.posters / f"{self.base}.jpg"
        if self._last is not None:
            await asyncio.to_thread(poster.write_bytes, self._last.data)
        size = final.stat().st_size
        return {**base, "video_path": str(final), "media_url": self.paths.media_url(final),
                "media_content_id": "media-source://media_source/local/" +
                                    final.relative_to(self.paths.root.parent).as_posix(),
                "poster_url": self.paths.media_url(poster) if self._last is not None else None,
                "video_seconds": await probe_duration(final),
                "video_bytes": size, "parts": self.part}

    async def _assemble(self) -> Path:
        final = self.paths.videos / f"{self.base}.mp4"
        parts = [self.part_path(i) for i in range(1, self.part + 1) if self.part_path(i).exists()]
        if not parts:
            raise RunFailed("encoder_error", "No video parts were written")
        if len(parts) == 1:
            if not await asyncio.to_thread(is_fragmented, parts[0]):
                os.replace(parts[0], final)      # rename only: no data rewritten
                return final
            # The encoder never got to finish the file (power cut, crash): rewrite it once below, so
            # that the video states its length. If that fails, the part itself is still playable.
            log.info("[%s] finishing an interrupted video", self.key)
        listing = self.paths.partial / f"{self.base}.concat.txt"
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
            "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(final),
            stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        listing.unlink(missing_ok=True)
        if proc.returncode != 0:
            if len(parts) == 1:
                log.warning("[%s] kept as recorded: %s", self.key, err.decode()[-300:])
                os.replace(parts[0], final)
                return final
            raise RunFailed("encoder_error", "Joining parts failed: " + err.decode()[-300:])
        for p in parts:
            p.unlink(missing_ok=True)            # our own temporary part files
        if len(parts) > 1:
            log.info("[%s] joined %d parts", self.key, len(parts))
        return final

    async def _salvage(self) -> dict:
        """After a failure keep whatever video exists."""
        if self.job.output != "video" or (
                self._proc is None and not any(self.part_path(i).exists() for i in range(1, self.part + 1))):
            return {"partial_video_path": None, "partial_media_url": None}
        try:
            await self._close_encoder()
            final = await self._assemble()
            return {"partial_video_path": str(final), "partial_media_url": self.paths.media_url(final)}
        except Exception as e:  # noqa: BLE001
            log.error("[%s] could not salvage partial video: %s", self.key, e)
            return {"partial_video_path": None, "partial_media_url": None}
