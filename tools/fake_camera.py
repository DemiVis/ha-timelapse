"""Simulated Amcrest camera for testing without hardware.

Serves /cgi-bin/snapshot.cgi with HTTP digest auth (user/pass = test/test),
/cgi-bin/magicBox.cgi, and /control?delay_ms=..&fail=0|1 to inject problems.

    python tools/fake_camera.py --port 8081 --size 640x360
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from aiohttp import web

USER, PASSWORD, REALM = "test", "test", "Login to fake-amcrest"


def make_frames(size: str, n: int) -> list[bytes]:
    d = Path(tempfile.mkdtemp(prefix="fakecam_"))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=1",
                    "-frames:v", str(n), "-q:v", "3", str(d / "f%03d.jpg")], check=True)
    return [p.read_bytes() for p in sorted(d.glob("f*.jpg"))]


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def parse_auth(h: str) -> dict:
    out = {}
    for part in h[len("Digest "):].split(","):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v.strip('"')
    return out


class FakeCam:
    def __init__(self, frames: list[bytes]):
        self.frames, self.i = frames, 0
        self.delay_ms, self.fail = 0, False
        self.nonces: set[str] = set()
        self.requests = 0

    def check(self, req: web.Request) -> bool:
        h = req.headers.get("Authorization", "")
        if not h.startswith("Digest "):
            return False
        a = parse_auth(h)
        if a.get("nonce") not in self.nonces:
            return False
        ha1 = md5(f"{USER}:{REALM}:{PASSWORD}")
        ha2 = md5(f"{req.method}:{a.get('uri')}")
        if a.get("qop"):
            expect = md5(f"{ha1}:{a['nonce']}:{a['nc']}:{a['cnonce']}:{a['qop']}:{ha2}")
        else:
            expect = md5(f"{ha1}:{a['nonce']}:{ha2}")
        return a.get("username") == USER and a.get("response") == expect

    def challenge(self) -> web.Response:
        n = secrets.token_hex(16)
        self.nonces.add(n)
        return web.Response(status=401, headers={
            "WWW-Authenticate": f'Digest realm="{REALM}", qop="auth", nonce="{n}", opaque="x"'})

    async def snapshot(self, req: web.Request) -> web.Response:
        if not self.check(req):
            return self.challenge()
        self.requests += 1
        if self.delay_ms:
            await asyncio.sleep(self.delay_ms / 1000)
        if self.fail:
            return web.Response(status=500, text="Error")
        data = self.frames[self.i % len(self.frames)]
        self.i += 1
        return web.Response(body=data, content_type="image/jpeg")

    async def magicbox(self, req: web.Request) -> web.Response:
        if not self.check(req):
            return self.challenge()
        action = req.query.get("action")
        return web.Response(text={"getDeviceType": "type=FAKE-IP5M",
                                  "getSoftwareVersion": "version=0.0.fake"}.get(action, "Error"))

    async def control(self, req: web.Request) -> web.Response:
        if "delay_ms" in req.query:
            self.delay_ms = int(req.query["delay_ms"])
        if "fail" in req.query:
            self.fail = req.query["fail"] == "1"
        return web.json_response({"delay_ms": self.delay_ms, "fail": self.fail, "requests": self.requests})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--size", default="640x360")
    ap.add_argument("--frames", type=int, default=30)
    a = ap.parse_args()
    cam = FakeCam(make_frames(a.size, a.frames))
    app = web.Application()
    app.router.add_get("/cgi-bin/snapshot.cgi", cam.snapshot)
    app.router.add_get("/cgi-bin/magicBox.cgi", cam.magicbox)
    app.router.add_get("/control", cam.control)
    print(f"fake camera on :{a.port} ({a.size}), pid {os.getpid()}", flush=True)
    web.run_app(app, port=a.port, print=None)


if __name__ == "__main__":
    main()
