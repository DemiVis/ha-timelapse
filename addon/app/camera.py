"""One frame grabber per camera, shared by every job using that camera.

Frames come from the camera's HTTP snapshot URL (Amcrest/Dahua:
/cgi-bin/snapshot.cgi), one picture per frame, so this app never decodes a
continuous video stream. Jobs ask for a frame for a given scheduled slot; if
two jobs ask for the same slot, they share one request.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from .jpeg import complete, dimensions
from .options import CameraOpt

log = logging.getLogger(__name__)
UTC = timezone.utc
REQUEST_TIMEOUT_S = 10.0   # without any data (the camera may take ~1 s to produce a snapshot)
TOTAL_TIMEOUT_S = 20.0     # whole request, so an endless answer (a video stream) can't go on
MAX_BYTES = 30_000_000     # no snapshot is this big
MAX_REDIRECTS = 3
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


class AutoAuth(httpx.Auth):
    """Log in the way the camera asks for: digest if it offers that, else basic."""

    def __init__(self, username: str, password: str):
        self._digest = httpx.DigestAuth(username, password)
        self._basic = httpx.BasicAuth(username, password)
        self._use_basic = False

    def auth_flow(self, request: httpx.Request):
        if self._use_basic:
            response = yield from self._run(self._basic, request)
            if response.status_code != 401 or not self._offers(response, "digest"):
                return
            self._use_basic = False                 # it asks for digest now
            request.headers.pop("Authorization", None)
        response = yield from self._run(self._digest, request)
        if response.status_code == 401 and self._offers(response, "basic") and not self._offers(response, "digest"):
            self._use_basic = True
            yield from self._run(self._basic, request)

    @staticmethod
    def _run(auth: httpx.Auth, request: httpx.Request):
        """Run another login method and return the camera's last answer."""
        flow = auth.auth_flow(request)
        response = yield next(flow)
        while True:
            try:
                again = flow.send(response)
            except StopIteration:
                return response
            response = yield again

    @staticmethod
    def _offers(response: httpx.Response, scheme: str) -> bool:
        return any(h.lower().startswith(scheme) for h in response.headers.get_list("www-authenticate"))


@dataclass
class Reply:
    status: int
    content_type: str
    body: bytes


class CameraGrabber:
    def __init__(self, opt: CameraOpt, initial_avg_bytes: float = 0.0):
        self.opt = opt
        self.stats = CameraStats(avg_bytes=initial_avg_bytes)
        # trust_env=False: camera traffic is LAN-only; never route it through a proxy from the environment
        # verify=False: cameras make their own https certificates, which can't be checked
        self._client = httpx.AsyncClient(auth=self._login(), timeout=self._timeout(REQUEST_TIMEOUT_S), trust_env=False,
                                         verify=False)
        self._slots: dict[int, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self.auth_failed: str | None = None   # set once the login is definitely wrong
        self.check: str = "not checked"       # result of the last startup/retry check
        self.check_at: datetime | None = None
        self._auth_rejections = 0

    def _login(self) -> httpx.Auth | None:
        kind = {"digest": httpx.DigestAuth, "basic": httpx.BasicAuth}.get(self.opt.auth, AutoAuth)
        return kind(self.opt.username, self.opt.password) if self.opt.username else None

    def reset_auth(self) -> None:
        self.auth_failed = None
        self._auth_rejections = 0

    def _clean(self, text: str) -> str:
        """Text for the log and the page: no login in it, one line, not too long."""
        for secret in sorted(self.opt.secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
        return text[:160] + "…" if len(text) > 160 else text

    async def _get(self, url: str, timeout: float) -> Reply:
        if self.auth_failed:
            raise CameraAuthError(self.auth_failed)
        where = f"{self.opt.host}:{self.opt.port}"
        try:
            async with asyncio.timeout(max(timeout, TOTAL_TIMEOUT_S)):
                r = await self._fetch(url, timeout)
        except CameraError:
            raise
        except (httpx.ConnectTimeout, httpx.ConnectError) as e:
            raise CameraError(self._clean(f"Nothing answers at {where}: check host and port, and that the camera "
                                          f"is on ({type(e).__name__}{f': {e}' if str(e) else ''})")) from None
        except (TimeoutError, httpx.TimeoutException):
            raise CameraError(f"{where} was too slow to send a picture") from None
        except httpx.InvalidURL as e:
            raise CameraError(self._clean(f"The camera's address can't be used: {e}")) from None
        except Exception as e:  # noqa: BLE001  (cameras send all kinds of broken answers)
            raise CameraError(self._clean(f"{type(e).__name__}: {e}")) from None
        if r.status == 401 and not self.opt.username:
            self._reject("The camera needs a login: fill in username and password in the app's Configuration tab")
        if r.status == 401:
            self._reject(f"Login rejected by {where} (HTTP 401)")
        if r.status == 403:
            # not counted as a wrong login: some cameras also say this when they are only busy
            raise CameraError(f"{where} refused access (HTTP 403): the camera's user may not be allowed to take "
                              f"snapshots, or the account is locked")
        return r

    def _reject(self, why: str) -> None:
        most = AUTH_MAX_REJECTIONS
        # start afresh: with the old answer from the camera, one more try would send the login twice
        self._client.auth = self._login()
        self._auth_rejections += 1
        if self._auth_rejections >= most:
            self.auth_failed = (f"{why}. Stopped after {most} attempts, to avoid locking the camera account. Correct "
                                f"the settings (this restarts the app) or press 'Retry camera login'")
            log.error("[%s] %s", self.opt.id, self.auth_failed)
            raise CameraAuthError(self.auth_failed)
        raise CameraAuthError(f"{why}, attempt {self._auth_rejections} of {most}")

    async def _fetch(self, url: str, timeout: float) -> Reply:
        """One GET, following redirects on the camera itself (http to https, or to another path)."""
        request = self._client.build_request("GET", url, timeout=self._timeout(timeout))
        for _ in range(MAX_REDIRECTS + 1):
            r = await self._client.send(request, stream=True, follow_redirects=False)
            try:
                if r.next_request is None:
                    return Reply(r.status_code, r.headers.get("content-type", "").lower(), await self._read(r))
                request = r.next_request
                if request.url.host != httpx.URL(url).host:
                    raise CameraError(self._clean(f"The camera sent the app on to another address "
                                                  f"({request.url.host}); check host and snapshot_path"))
                if httpx.URL(url).scheme == "https" and request.url.scheme != "https":
                    raise CameraError("The camera sent the app on from https to http; turn off https for it")
                # the client's own login is used again; don't carry over the old request's
                request = self._client.build_request("GET", request.url, timeout=self._timeout(timeout))
            finally:
                await r.aclose()
        raise CameraError("The camera keeps redirecting; check snapshot_path")

    @staticmethod
    async def _read(r: httpx.Response) -> bytes:
        kind = r.headers.get("content-type", "").lower()
        if r.status_code == 200 and kind.startswith(("multipart/", "video/", "audio/", "application/x-rtsp")):
            raise CameraError("snapshot_path is the address of a video stream; it must be one that gives a "
                              "single picture")
        body = bytearray()
        async for chunk in r.aiter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise CameraError(f"The answer is larger than {MAX_BYTES // 1_000_000} MB, so it isn't a snapshot; "
                                  "check snapshot_path")
        return bytes(body)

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
        if r.status == 404:
            raise CameraError("The camera has no such address (HTTP 404); check snapshot_path")
        if r.status != 200:
            raise CameraError(f"The camera answered with an error (HTTP {r.status})")
        data = complete(r.body)
        if data is None:
            raise self._not_a_picture(r)
        self._auth_rejections = 0
        return Frame(data, sent, latency)

    def _not_a_picture(self, r: Reply) -> CameraError:
        """Why this answer can't be used. It isn't quoted: a camera may repeat the login in it."""
        if r.body[:2] == b"\xff\xd8":
            return CameraError(f"The picture is incomplete ({len(r.body)} bytes)")
        if not r.body:
            return CameraError("The camera sent an empty answer")
        if r.body[:4] in (b"\x89PNG", b"RIFF", b"GIF8"):
            return CameraError("The picture isn't a JPEG, the only kind that works")
        if self.opt.login_in_path and re.search(rb"login failed|please login first|invalid user", r.body[:2000], re.I):
            # Reolink says so with HTTP 200
            self._reject(f"Login rejected by {self.opt.host}:{self.opt.port}")
        kind = self._clean(r.content_type.split(";")[0]) or "unknown data"
        return CameraError(f"The answer isn't a picture ({len(r.body)} bytes of {kind}); check snapshot_path")

    async def get_text(self, path: str) -> str:
        r = await self._get(self.opt.base_url + path, REQUEST_TIMEOUT_S)
        if r.status != 200:
            raise CameraError(f"HTTP {r.status}")
        return r.body.decode("utf-8", "replace")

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
            except Exception as e:  # noqa: BLE001
                if not isinstance(e, CameraError):
                    log.exception("[%s] unexpected problem", self.opt.id)
                self.stats.record_fail(str(e))
                if self.stats.consecutive_failures == 1 or self.stats.consecutive_failures % 20 == 0:
                    log.warning("[%s] snapshot failed (%d in a row): %s",
                                self.opt.id, self.stats.consecutive_failures, e)
                # back off 0.5 s, 1 s, 2 s, ... (max 5 s) but never past the deadline
                await asyncio.sleep(min(0.5 * 2 ** min(attempt - 1, 4), 5.0, max(0.05, remaining)))
