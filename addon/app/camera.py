"""One frame grabber per camera, shared by every job using that camera.

Frames come from the camera's HTTP snapshot URL (Amcrest/Dahua:
/cgi-bin/snapshot.cgi), one request per frame, so this app never decodes a
continuous video stream. Jobs ask for a frame for a given scheduled slot; if
two jobs ask for the same slot, they share one request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from .jpeg import dimensions, looks_like_jpeg
from .options import CameraOpt

log = logging.getLogger(__name__)
UTC = timezone.utc
REQUEST_TIMEOUT_S = 10.0   # whole request (the camera may take ~1 s to produce a snapshot)
CONNECT_TIMEOUT_S = 2.0    # LAN connect; give up fast so the slot can retry


class CameraError(RuntimeError):
    pass


class CameraAuthError(CameraError):
    """The camera rejected the username/password."""


# Each rejected login counts toward the camera's lockout (Amcrest/Dahua lock an account after a few
# failures and then answer with errors). Stop after this many rejections and stay stopped until the
# login is fixed (restarting the app, or the "Retry camera login" button).
AUTH_MAX_REJECTIONS = 2


@dataclass
class Frame:
    data: bytes
    captured_at: datetime   # when the request was sent (UTC)
    latency_ms: float


@dataclass
class CameraStats:
    frames_ok: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    avg_bytes: float = 0.0          # exponential moving average
    avg_latency_ms: float = 0.0
    max_latency_ms: float = 0.0
    last_ok: datetime | None = None
    last_error: str | None = None
    last_fail: datetime | None = None
    last_latency_ms: float = 0.0
    resolution: tuple[int, int] | None = None
    active_jobs: set[str] = field(default_factory=set)

    def record_ok(self, frame: Frame) -> None:
        a = 0.1 if self.frames_ok else 1.0
        self.avg_bytes += a * (len(frame.data) - self.avg_bytes)
        self.avg_latency_ms += a * (frame.latency_ms - self.avg_latency_ms)
        self.max_latency_ms = max(self.max_latency_ms, frame.latency_ms)
        self.frames_ok += 1
        self.consecutive_failures = 0
        self.last_latency_ms = frame.latency_ms
        self.last_ok = frame.captured_at
        self.last_error = None
        dims = dimensions(frame.data)
        if dims:
            self.resolution = dims

    def record_fail(self, err: str) -> None:
        self.last_fail = datetime.now(UTC)
        self.failures += 1
        self.consecutive_failures += 1
        self.last_error = err


class CameraGrabber:
    def __init__(self, opt: CameraOpt, initial_avg_bytes: float = 0.0):
        self.opt = opt
        self.stats = CameraStats(avg_bytes=initial_avg_bytes)
        auth = None if not opt.username else httpx.DigestAuth(opt.username, opt.password) \
            if opt.auth == "digest" else httpx.BasicAuth(opt.username, opt.password)
        # trust_env=False: camera traffic is LAN-only; never route it through a proxy from the environment
        # verify=False: cameras make their own https certificates, which can't be checked
        self._client = httpx.AsyncClient(auth=auth, timeout=self._timeout(REQUEST_TIMEOUT_S), trust_env=False,
                                         verify=False)
        self._slots: dict[int, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self.auth_failed: str | None = None   # set once the login is definitely wrong
        self.check: str = "not checked"       # result of the last startup/retry check
        self.check_at: datetime | None = None
        self._auth_rejections = 0

    def reset_auth(self) -> None:
        self.auth_failed = None
        self._auth_rejections = 0

    async def _get(self, url: str, timeout: float) -> httpx.Response:
        if self.auth_failed:
            raise CameraAuthError(self.auth_failed)
        try:
            r = await self._client.get(url, timeout=self._timeout(timeout))
        except httpx.HTTPError as e:
            raise CameraError(f"{type(e).__name__}: {e}") from None
        if r.status_code == 401:
            self._auth_rejections += 1
            msg = (f"Login rejected by {self.opt.host}:{self.opt.port} (HTTP 401, {self._auth_rejections} of "
                   f"{AUTH_MAX_REJECTIONS} attempts). Check username/password in the app configuration")
            if self._auth_rejections >= AUTH_MAX_REJECTIONS:
                self.auth_failed = (f"Login rejected {AUTH_MAX_REJECTIONS} times by {self.opt.host}:"
                                    f"{self.opt.port}; stopped to avoid locking the camera account. "
                                    f"Fix username/password, then restart the app or press 'Retry camera login'")
                log.error("[%s] %s", self.opt.id, self.auth_failed)
                raise CameraAuthError(self.auth_failed)
            raise CameraAuthError(msg)
        self._auth_rejections = 0
        return r

    @staticmethod
    def _timeout(total: float) -> httpx.Timeout:
        return httpx.Timeout(total, connect=min(CONNECT_TIMEOUT_S, total))

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_once(self, timeout: float = REQUEST_TIMEOUT_S) -> Frame:
        sent = datetime.now(UTC)
        t0 = time.perf_counter()
        r = await self._get(self.opt.snapshot_url, timeout)
        latency = (time.perf_counter() - t0) * 1000
        if r.status_code != 200:
            raise CameraError(f"HTTP {r.status_code}")
        if not looks_like_jpeg(r.content):
            raise CameraError(f"Response is not a JPEG ({len(r.content)} bytes)")
        return Frame(r.content, sent, latency)

    async def get_text(self, path: str) -> str:
        r = await self._get(self.opt.base_url + path, REQUEST_TIMEOUT_S)
        if r.status_code != 200:
            raise CameraError(f"HTTP {r.status_code}")
        return r.text

    async def frame_for_slot(self, slot: datetime, deadline: datetime) -> Frame | None:
        """Fetch (or share) the frame for a scheduled slot.

        Attempts start only before `deadline`; returns None if none succeeded.
        """
        key = int(slot.timestamp() * 1000)
        async with self._lock:
            fut = self._slots.get(key)
            if fut is None:
                fut = asyncio.ensure_future(self._fetch_until(deadline))
                self._slots[key] = fut
                fut.add_done_callback(lambda _f, k=key: asyncio.get_running_loop().call_later(
                    5.0, self._slots.pop, k, None))
        return await asyncio.shield(fut)

    async def _fetch_until(self, deadline: datetime) -> Frame | None:
        attempt = 0
        while True:
            if self.auth_failed:
                return None                      # never retry a rejected login
            remaining = (deadline - datetime.now(UTC)).total_seconds()
            if remaining <= 0.05:
                return None
            attempt += 1
            try:
                # A request already in flight may finish after the deadline (a slow camera
                # then yields fewer frames instead of none); new attempts stop at the deadline.
                frame = await self.fetch_once(timeout=REQUEST_TIMEOUT_S)
                self.stats.record_ok(frame)
                return frame
            except CameraAuthError as e:
                self.stats.record_fail(str(e))
                if self.auth_failed:
                    return None
                log.warning("[%s] %s; retrying once in 2 s", self.opt.id, e)
                await asyncio.sleep(min(2.0, max(0.05, remaining)))
            except CameraError as e:
                self.stats.record_fail(str(e))
                if self.stats.consecutive_failures == 1 or self.stats.consecutive_failures % 20 == 0:
                    log.warning("[%s] snapshot failed (%d in a row): %s",
                                self.opt.id, self.stats.consecutive_failures, e)
                # back off 0.5 s, 1 s, 2 s, ... (max 5 s) but never past the deadline
                await asyncio.sleep(min(0.5 * 2 ** min(attempt - 1, 4), 5.0, max(0.05, remaining)))
