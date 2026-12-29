"""Shown instead of the Timelapse page while the settings can't be used, for example right after installing.

Stopping would leave a new user with a page that doesn't open and one line in the log.
"""

from __future__ import annotations

import asyncio
import html
import logging
import signal

from aiohttp import web

from . import naming

log = logging.getLogger(__name__)
PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{name}</title><style>
:root {{ color-scheme: light dark; }}
body {{ font: 16px/1.6 Roboto, system-ui, sans-serif; max-width: 560px; margin: 8vh auto; padding: 0 20px; }}
.why {{ border-left: 4px solid #ffa600; padding: 8px 14px; background: rgba(127,127,127,.12); border-radius: 6px; }}
</style></head><body><h1>Almost ready</h1>
<p>{name} needs its settings before it can start:</p><p class="why">{why}</p>
<ol><li>Go to <b>Settings → Apps → {name} → Configuration</b>.</li>
<li>Fill in your camera's <b>host</b> (its IP address), and its username and password if it has a login.</li>
<li>Save, and restart the app when Home Assistant asks.</li></ol></body></html>"""


def page(problem: str) -> str:
    return PAGE.format(name=html.escape(naming.DISPLAY_NAME), why=html.escape(problem))


async def serve(problem: str) -> None:
    """Show what's missing until the app is restarted with other settings."""
    from .web import PORT, only_ingress

    async def index(_: web.Request) -> web.Response:
        return web.Response(text=page(problem), content_type="text/html", headers={"Cache-Control": "no-store"})

    app = web.Application(middlewares=[only_ingress])
    app.router.add_get("/", index)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.error("Not started: %s. Correct the Configuration tab, then restart the app", problem)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()
    await runner.cleanup()
