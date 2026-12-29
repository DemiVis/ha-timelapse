"""Retake the README's screenshots: run this for every release that changes how the page looks.

    pip install -r addon/requirements.txt playwright      (plus ffmpeg and a Chrome/Chromium)
    python tools/screenshots.py

Starts the app with made-up jobs and two simulated cameras showing a drawn scene, so nothing private can
end up in the pictures. Everything is in light mode. Set CHROME to use a browser that isn't on the default path.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from fake_camera import FakeCam  # noqa: E402

UTC = timezone.utc
PAGE = "http://localhost:8099"
STEPS = 24


def mix(a: str, b: str, t: float) -> str:
    return "#" + "".join(f"{round(int(a[i:i + 2], 16) * (1 - t) + int(b[i:i + 2], 16) * t):02x}" for i in (1, 3, 5))


def scene(sun_x: int, t: float) -> str:
    """A sunset over hills, t = 0 (day) to 1 (dusk)."""
    top, mid, low = mix("#4d8fd1", "#141b3f", t), mix("#bcdcf0", "#7d4a8c", t), mix("#fbe6b8", "#f0705a", t)
    far, near, front = (mix(a, b, t) for a, b in (("#7f9c86", "#4b3560"), ("#5d7f5f", "#33244c"), ("#3c5a3f", "#1b1430")))
    return f"""<body style="margin:0"><svg width="1536" height="1024"><defs>
<linearGradient id="s" x2="0" y2="1"><stop stop-color="{top}"/><stop offset=".45" stop-color="{mid}"/><stop offset=".75" stop-color="{low}"/></linearGradient>
<radialGradient id="r"><stop stop-color="#fff6d8"/><stop offset=".25" stop-color="#ffe6a0" stop-opacity=".9"/><stop offset="1" stop-color="#ffd080" stop-opacity="0"/></radialGradient></defs>
<rect width="1536" height="1024" fill="url(#s)"/><circle cx="{sun_x + 260 * t}" cy="{300 + 430 * t}" r="240" fill="url(#r)"/>
<g fill="#fff" opacity="{.55 - .35 * t}"><ellipse cx="{200 + 500 * t}" cy="230" rx="190" ry="26"/><ellipse cx="{900 + 400 * t}" cy="330" rx="240" ry="22"/></g>
<path d="M0 700C250 560 420 620 640 690S1100 560 1536 660V1024H0Z" fill="{far}"/><path d="M0 790C300 700 600 800 860 770S1300 690 1536 760V1024H0Z" fill="{near}"/>
<path d="M0 890C400 820 700 920 1000 880S1400 850 1536 880V1024H0Z" fill="{front}"/></svg>"""


def history(media: Path, frames: dict[str, list[bytes]]) -> list[dict]:
    """Four days of finished runs, with their files."""
    out = []

    def add(slug, name, cam, when, picture, video=True, deleted=False):
        rid = f"{slug}__{cam}__{when:%Y%m%dT%H%M%SZ}"
        iso = f"{when:%Y-%m-%dT%H:%M:%SZ}"
        h = {"slug": slug, "name": name, "camera": cam, "occurrence": iso, "run_id": rid, "status": "done",
             "output": "video" if video else "frames", "keep_frames": False, "duration_s": 5400 if video else 0,
             "interval_s": 10 if video else 86400, "frames": 540 if video else 1, "missed": 0,
             "at": f"{when + timedelta(minutes=90 if video else 0):%Y-%m-%dT%H:%M:%SZ}"}
        if video:
            h.update(video=rid + ".mp4", video_bytes=36_405_000, video_seconds=18.0)
        if deleted:
            h["deleted_at"] = f"{when + timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}"
        elif video:
            with open(media / "videos" / f"{rid}.mp4", "wb") as f:
                f.truncate(36_405_000)
            (media / "posters" / f"{rid}.jpg").write_bytes(picture)
        else:
            (media / "frames" / f"{rid}.jpg").write_bytes(picture)
        out.append(h)

    now = datetime.now(UTC)
    for d in range(4, 0, -1):
        day = (now - timedelta(days=d)).replace(hour=0, minute=4, second=0, microsecond=0) + timedelta(days=1)
        if day + timedelta(minutes=90) > now:
            continue
        add("garden-year", "Garden, one frame a day", "garden", day - timedelta(hours=4, minutes=4), frames["garden"][2 * d], False)
        add("hill-sunset", "Hill sunset", "front", day, frames["front"][-1 - d], deleted=d == 4)
        add("hill-sunset", "Hill sunset", "garden", day, frames["garden"][-1 - d])
    return sorted(out, key=lambda h: h["at"])


def post(path: str, body: dict) -> None:
    req = urllib.request.Request(PAGE + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    reply = json.loads(urllib.request.urlopen(req).read())
    if not reply.get("ok"):
        raise SystemExit(f"{path}: {reply}")


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="timelapse_shots_"))
    media = tmp / "media" / "timelapse"
    for d in ("media/timelapse/videos", "media/timelapse/posters", "media/timelapse/frames", "config", "data"):
        (tmp / d).mkdir(parents=True)
    async with async_playwright() as pw:
        chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
        browser = await pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        draw = await browser.new_page(viewport={"width": 1536, "height": 1024})
        frames: dict[str, list[bytes]] = {"front": [], "garden": []}
        for cam, x in (("front", 900), ("garden", 420)):
            for i in range(STEPS):
                await draw.set_content(scene(x, i / (STEPS - 1)))
                frames[cam].append(await draw.screenshot(type="jpeg", quality=88))
        await draw.close()

        for port, cam in ((8081, "front"), (8082, "garden")):
            server = web.Application()
            server.router.add_get("/cgi-bin/snapshot.cgi", FakeCam(frames[cam][4:]).snapshot)
            runner = web.AppRunner(server, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", port).start()
        (tmp / "data" / "state.json").write_text(json.dumps({"done": {}, "runs": {}, "history": history(media, frames)}))
        camera = {"host": "127.0.0.1", "username": "test", "password": "test"}
        (tmp / "options.json").write_text(json.dumps({
            "cameras": [{"id": "front", "name": "Front camera", "port": 8081, **camera},
                        {"id": "garden", "name": "Garden camera", "port": 8082, **camera}],
            "mqtt": {"host": "127.0.0.1", "port": 1}, "min_free_gb_start": 0, "min_free_gb_running": 0,
            "location": {"latitude": 34.0, "longitude": -118.0, "time_zone": "America/Los_Angeles"}}))
        app = subprocess.Popen(
            [sys.executable, "-m", "app", "run"], cwd=ROOT / "addon", stderr=(tmp / "app.log").open("w"),
            env={**os.environ, "APP_OPTIONS": str(tmp / "options.json"), "APP_MEDIA_ROOT": str(tmp / "media"),
                 "APP_CONFIG_DIR": str(tmp / "config"), "APP_DATA_DIR": str(tmp / "data"), "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            await asyncio.sleep(5)
            job = lambda **k: asyncio.to_thread(post, "/api/jobs", k)      # noqa: E731
            await job(cameras=["front", "garden"], name="Hill sunset", slug="hill-sunset", start="sunset-45m",
                      repeat="daily", duration="01:30:00", rate="x300", keep_runs="2")
            await job(cameras=["front"], name="Sunrise", slug="sunrise", start="sunrise-45m", repeat="daily",
                      duration="01:30:00", rate="x300")
            await job(cameras=["garden"], name="Garden, one frame a day", slug="garden-year", start="20:00Z",
                      repeat="daily", duration="0", rate="24h", output="frames", protected=True)
            await job(cameras=["front"], name="Afternoon clouds", slug="afternoon-clouds", start="now",
                      duration="00:03:00", rate="2s")
            await asyncio.sleep(50)
            await take(browser)
        finally:
            app.terminate()
            app.wait()
        await browser.close()
    shutil.rmtree(tmp)


async def take(browser) -> None:
    async def page(width, height):
        ctx = await browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1.5,
                                        color_scheme="light", locale="en-US", timezone_id="America/Los_Angeles")
        p = await ctx.new_page()
        await p.goto(PAGE)
        await p.wait_for_timeout(1500)
        return p

    async def save(p, name):
        await p.wait_for_timeout(800)
        raw = await p.screenshot()
        out = ROOT / "images" / f"{name}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "png_pipe", "-i", "pipe:0", "-vf",
                        "split[a][b];[a]palettegen=max_colors=192[p];[b][p]paletteuse=dither=none", str(out)],
                       input=raw, check=True)
        print("saved", out.relative_to(ROOT), out.stat().st_size, "bytes")

    p = await page(900, 470)
    await save(p, "jobs")
    await p.set_viewport_size({"width": 900, "height": 860})
    await p.click("[data-new]:visible")
    await p.fill("#form [name=name]", "Storm")
    await p.click('[data-q="now"]')
    await p.click('[data-rate="x60"]')
    await save(p, "new-job")
    await p.click('#form button[value="cancel"]')
    await p.set_viewport_size({"width": 900, "height": 640})
    await p.click('[data-tab="runs"]')
    await p.click("#runs .row:has(a[data-play]) .sum")
    await save(p, "runs")
    await p.click('[data-tab="files"]')
    await save(p, "files")
    p = await page(390, 760)
    await p.click('[data-tab="runs"]')
    await save(p, "runs-phone")


if __name__ == "__main__":
    asyncio.run(main())
