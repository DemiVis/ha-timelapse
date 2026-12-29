"""Schedule page: a small web UI + JSON API, shown in the HA sidebar through ingress.

Inside Home Assistant the page is only reachable through ingress (HA's own login); requests
from anywhere else are refused. In a standalone Docker test it listens on port 8099.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from . import naming
from .jobs import JobError
from .options import running_as_addon
from .parse import PRESETS, ParseError, describe_rate, format_duration
from .runner import free_gb, iso
from .thumbs import Thumbs

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)
UTC = timezone.utc
PORT = 8099
INGRESS_IP = "172.30.32.2"       # the Supervisor's ingress proxy
STATIC = Path(__file__).parent / "web"
FIELDS = ("camera", "cameras", "preset", "start", "duration", "rate", "repeat", "days", "output",
          "keep_frames", "name", "slug", "render", "notify_finished", "notify_failed", "protected",
          "keep_runs", "keep_days", "keep_gb", "series_rolling_ok")


@web.middleware
async def only_ingress(request: web.Request, handler):
    if running_as_addon() and request.remote != INGRESS_IP:
        return web.Response(status=403, text="Open this page from the Home Assistant sidebar.")
    return await handler(request)


def _fields(data: dict) -> dict:
    out = {k: data.get(k) for k in FIELDS if k in data}
    if isinstance(out.get("days"), str):
        out["days"] = [d for d in out["days"].split(",") if d]
    return out


class WebUI:
    def __init__(self, svc: "Service"):
        self.svc = svc
        self.thumbs = Thumbs()
        app = web.Application(middlewares=[only_ingress])
        app.add_routes([
            web.get("/", self.index),
            web.get("/api/state", self.state),
            web.get("/api/runs", self.runs),
            web.post("/api/estimate", self.estimate),
            web.post("/api/jobs", self.create),
            web.put("/api/jobs/{slug}", self.update),
            web.delete("/api/jobs/{slug}", self.delete),
            web.post("/api/jobs/{slug}/{action}", self.action),
            web.post("/api/cameras/{cam}/retry_login", self.retry_login),
            web.post("/api/frames/{slug}/{cam}/render", self.render_set),
            web.get("/api/files/{kind}/{name}", self.file),
            web.get("/api/thumb/{kind}/{name}", self.thumb),
            web.get("/api/runs/{key}/latest.jpg", self.latest_frame),
            web.get("/api/runs/{key}/sofar.mp4", self.video_so_far),
            web.get("/api/runs/{run_id}/frames", self.run_frames),
            web.post("/api/runs/{run_id}/keep", self.keep_run),
            web.post("/api/runs/{run_id}/delete", self.delete_run),
            web.get("/api/frames/{slug}/{cam}/list", self.set_frames),
            web.get("/api/cleanup", self.cleanup),
            web.post("/api/cleanup/confirm", self.cleanup_confirm),
            web.post("/api/cleanup/settings", self.cleanup_settings),
            web.post("/api/cleanup/run", self.cleanup_run),
        ])
        self.app = app
        self.runner: web.AppRunner | None = None

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "0.0.0.0", PORT).start()
        log.info("Schedule page listening on port %d%s", PORT, " (ingress only)" if running_as_addon() else "")

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()

    # ---------------------------------------------------------------- pages
    async def index(self, request: web.Request) -> web.Response:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("__APP_NAME__", naming.DISPLAY_NAME)
        return web.Response(text=html, content_type="text/html")

    async def state(self, request: web.Request) -> web.Response:
        svc = self.svc
        now = datetime.now(UTC)
        tz = svc.clock.tz
        fps = svc.opts.playback_fps
        hist = svc.history.data["runs"]
        jobs = []
        for j in svc.store.jobs.values():
            runs = svc.runs_of(j.slug)
            nxt = svc.next_start(j, now)
            renders = svc.state.data.get("renders", {})
            jobs.append({
                **j.to_dict(), "days": j.days, "keep_runs": j.keep_runs, "keep_days": j.keep_days,
                "keep_gb": j.keep_gb, "series_rolling_ok": j.series_rolling_ok,
                "status": svc.job_status(j, nxt), "missing_cameras": j.missing_cameras,
                "sun": j.start_spec.event if j.start_spec.kind == "sun" else None,
                "next_start": iso(nxt), "rate_described": describe_rate(j.interval_s, fps),
                "duration_hms": format_duration(j.duration_s), "frames_planned": j.frames_planned,
                "video_seconds": round(j.frames_planned / fps, 3) if j.output == "video" else 0,
                "runs": [{**r.summary(), "key": r.key} for r in runs],
                "last": next((h for h in reversed(hist) if h["slug"] == j.slug), None),
                "saves_frames": j.saves_frames,
                "frames_on_disk": sum(svc.frames_on_disk(j, c) for c in j.cameras) if j.saves_frames else 0,
                "render_schedule": j.render_schedule,
                "rendering": [c for c in j.cameras if f"{j.slug}__{c}" in svc.rendering],
                "last_render": {c: renders.get(f"{j.slug}__{c}") for c in j.cameras},
            })
        jobs.sort(key=lambda x: (x["status"] != "running", x["next_start"] or "9999"))
        cams = []
        for cid, g in svc.grabbers.items():
            s = g.stats
            if g.auth_failed:
                status = "login_failed"
            elif s.consecutive_failures >= 3 or (s.frames_ok == 0 and g.check.startswith("unreachable")):
                status = "unreachable"
            elif s.active_jobs:
                status = "capturing"
            elif s.frames_ok:
                status = "ok"
            else:
                status = "not checked"
            cams.append({"id": cid, "name": g.opt.name, "host": g.opt.host, "status": status,
                         "check": g.check, "checked_at": iso(g.check_at), "login_failed": bool(g.auth_failed),
                         "last_error": g.auth_failed or s.last_error, "frames_ok": s.frames_ok,
                         "failures": s.failures, "consecutive_failures": s.consecutive_failures,
                         "active_jobs": sorted(s.active_jobs), "last_ok": iso(s.last_ok),
                         "last_fail": iso(s.last_fail), "last_ms": round(s.last_latency_ms),
                         "avg_ms": round(s.avg_latency_ms), "frame_kb": round(s.avg_bytes / 1000),
                         "resolution": f"{s.resolution[0]}x{s.resolution[1]}" if s.resolution else None})
        return web.json_response({
            "app": naming.DISPLAY_NAME, "time_zone": str(tz), "now": iso(now),
            "free_gb": round(free_gb(svc.paths.root), 2), "jobs": jobs, "cameras": cams,
            "file_errors": svc.store.errors, "problems": [e for e in (svc.store.notice, svc.retention.error) if e],
            "has_location": svc.clock.observer is not None,
            "running": [{**r.summary(), "key": r.key, "speed": describe_rate(r.job.interval_s, fps), "has_frame": r.latest_frame is not None,
                         "has_video": r.video_so_far is not None} for r in svc.runs.values()],
            "frame_sets": svc.frame_sets(),
            "cleanup": svc.cleanup_view(),
            "media_dir": naming.MEDIA_SUBDIR,
            "presets": {k: {**v} for k, v in PRESETS.items()},
            "settings": {"playback_fps": fps, "max_bitrate_mbps": svc.opts.max_bitrate_mbps,
                         "min_free_gb_start": svc.opts.min_free_gb_start},
        })

    async def runs(self, request: web.Request) -> web.Response:
        """Finished runs, newest first: ?job=<slug> for one job, ?limit=N for the first N."""
        try:
            limit = max(1, int(request.query.get("limit", 25)))
        except ValueError:
            return self._err(ValueError("limit must be a number"))
        rows = self._all_runs()
        jobs: dict[str, dict] = {}
        for h in rows:                                   # newest first, so the newest name wins
            jobs.setdefault(h["slug"], {"slug": h["slug"], "name": h["name"], "runs": 0})["runs"] += 1
        if job := request.query.get("job"):
            rows = [h for h in rows if h["slug"] == job]
        return web.json_response({"runs": self._describe(rows[:limit]), "total": len(rows),
                                  "jobs": sorted(jobs.values(), key=lambda j: j["name"].lower())})

    def _all_runs(self) -> list[dict]:
        """The run history plus runs that only exist as files (older than the history, or copied in)."""
        svc = self.svc
        rows, known = [], svc.running_ids()
        for h in svc.history.data["runs"]:
            rid = h.get("run_id")
            if not rid and h.get("occurrence"):
                t = datetime.fromisoformat(h["occurrence"].replace("Z", "+00:00")).strftime("%Y%m%dT%H%M%SZ")
                rid = f"{h['slug']}__{h['camera']}__{t}"
            rows.append({**h, "run_id": rid})
            known.add(rid)
        for rid, r in svc.catalog().items():
            if rid not in known:
                job = svc.store.jobs.get(r.slug)
                rows.append({"slug": r.slug, "name": job.name if job else r.slug, "camera": r.camera, "run_id": rid,
                             "occurrence": iso(r.occurrence), "status": "done", "files_only": True,
                             "video_bytes": r.video_bytes})
        rows.sort(key=lambda h: h.get("occurrence") or h.get("at") or "", reverse=True)
        return rows

    def _describe(self, rows: list[dict]) -> list[dict]:
        """Runs with what is still on disk for each."""
        cat, pending = self.svc.catalog(), self.svc.pending_deletions()
        return [self._describe_one(h, cat.get(h["run_id"]), h["run_id"] in pending) for h in rows]

    def _describe_one(self, h: dict, r, pending: bool) -> dict:
        svc, job = self.svc, self.svc.store.jobs.get(h["slug"])
        one_frame = not h.get("duration_s")
        return {**h, "video": r.video if r else None, "on_disk": r is not None, "thumb": r.thumb if r else None,
                # it made files, and they are gone (deleted here, or outside the app)
                "files_deleted": r is None and bool(h.get("deleted_at") or h.get("video_bytes")
                                                    or (h.get("output") == "frames" and h.get("frames"))),
                "speed": None if one_frame or not h.get("interval_s")
                else describe_rate(h["interval_s"], h.get("fps") or svc.opts.playback_fps),
                "frames_on_disk": len(r.frames) if r else 0, "bytes_on_disk": r.bytes if r else 0,
                "kept": h["run_id"] in svc.retention.keep, "protected": bool(job and job.protected),
                "pending_delete": pending}

    # ---------------------------------------------------------------- files
    KINDS = {"videos": "video/mp4", "series": "video/mp4", "posters": "image/jpeg", "frames": "image/jpeg"}

    def _path(self, kind: str, name: str) -> Path:
        if kind not in self.KINDS or "/" in name or "\\" in name or name.startswith("."):
            raise web.HTTPNotFound()
        path = self.svc.paths.root / kind / name
        if not path.is_file():
            raise web.HTTPNotFound()
        return path

    async def thumb(self, request: web.Request) -> web.Response:
        """A small version of a poster or saved frame, for the lists."""
        kind = request.match_info["kind"]
        if self.KINDS.get(kind) != "image/jpeg":
            raise web.HTTPNotFound()
        data = await self.thumbs.get(self._path(kind, request.match_info["name"]))
        if data is None:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=86400"})

    async def file(self, request: web.Request) -> web.StreamResponse:
        """Play (inline) or download (?download=1) a finished file; Range requests allow seeking."""
        kind, name = request.match_info["kind"], request.match_info["name"]
        path = self._path(kind, name)
        disp = "attachment" if request.query.get("download") else "inline"
        return web.FileResponse(path, headers={"Content-Type": self.KINDS[kind],
                                               "Content-Disposition": f'{disp}; filename="{name}"',
                                               "Cache-Control": "private, max-age=300"})

    async def latest_frame(self, request: web.Request) -> web.Response:
        run = self.svc.runs.get(request.match_info["key"])
        data = run.latest_frame if run else None
        if data is None:
            raise web.HTTPNotFound(text="No frame yet")
        return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def video_so_far(self, request: web.Request) -> web.StreamResponse:
        run = self.svc.runs.get(request.match_info["key"])
        path = run.video_so_far if run else None
        if path is None:
            raise web.HTTPNotFound(text="No video yet")
        return web.FileResponse(path, headers={"Content-Type": "video/mp4", "Cache-Control": "no-store",
                                               "Content-Disposition": f'inline; filename="{path.name}"'})

    async def run_frames(self, request: web.Request) -> web.Response:
        r = self.svc.catalog().get(request.match_info["run_id"])
        return web.json_response({"frames": sorted(r.frames) if r else []})

    async def set_frames(self, request: web.Request) -> web.Response:
        slug, cam = request.match_info["slug"], request.match_info["cam"]
        names = []
        for r in self.svc.catalog().values():
            if r.slug == slug and r.camera == cam:
                names += r.frames
        return web.json_response({"frames": sorted(names)})

    async def keep_run(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        try:
            self.svc.set_keep(request.match_info["run_id"], bool(body.get("keep", True)))
        except JobError as e:
            return self._err(e)
        await self.svc.after_change()
        return web.json_response({"ok": True})

    async def delete_run(self, request: web.Request) -> web.Response:
        try:
            return web.json_response(await self.svc.delete_run_now(request.match_info["run_id"]))
        except JobError as e:
            return self._err(e)

    async def cleanup(self, request: web.Request) -> web.Response:
        self.svc._catalog = None
        return web.json_response(self.svc.cleanup_view())

    async def cleanup_confirm(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        ids = body.get("run_ids")
        if not isinstance(ids, list):
            return self._err(ValueError("run_ids must be a list"))
        return web.json_response(await self.svc.confirm_deletions([str(x) for x in ids]))

    async def cleanup_run(self, request: web.Request) -> web.Response:
        """Same as the daily clean-up: confirmed rules delete (automatic mode only), the rest waits."""
        return web.json_response(await self.svc.run_cleanup("on demand"))

    async def cleanup_settings(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        if "auto_delete" in body:
            try:
                self.svc.set_auto_delete(bool(body["auto_delete"]))
            except JobError as e:
                return self._err(e)
        return web.json_response({"ok": True, **self.svc.cleanup_view()})

    # ------------------------------------------------------------------ API
    async def _body(self, request: web.Request) -> dict:
        try:
            return await request.json()
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest(text="Expected JSON") from None

    def _err(self, e: Exception, status: int = 400) -> web.Response:
        return web.json_response({"ok": False, "error": str(e)}, status=status)

    async def estimate(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        return web.json_response(self.svc.estimate_for(_fields(body), edit_slug=body.get("edit_slug")))

    async def create(self, request: web.Request) -> web.Response:
        try:
            job = self.svc.job_from_fields(_fields(await self._body(request)))
            self.svc.store.upsert(job)
        except (JobError, ParseError) as e:
            return self._err(e)
        log.info("Schedule page: created %s", job.slug)
        await self.svc.after_change()
        return web.json_response({"ok": True, "slug": job.slug, "start": job.start})

    async def update(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        if slug not in self.svc.store.jobs:
            return self._err(JobError(f"No job {slug!r}"), 404)
        try:
            job = self.svc.job_from_fields(_fields(await self._body(request)), edit_slug=slug)
            self.svc.store.upsert(job)
        except (JobError, ParseError) as e:
            return self._err(e)
        log.info("Schedule page: updated %s", slug)
        await self.svc.after_change()
        return web.json_response({"ok": True, "slug": slug, "start": job.start})

    async def delete(self, request: web.Request) -> web.Response:
        try:
            await self.svc._job_action(request.match_info["slug"], "delete")
        except JobError as e:
            return self._err(e, 404)
        await self.svc.after_change()
        return web.json_response({"ok": True})

    async def action(self, request: web.Request) -> web.Response:
        slug, action = request.match_info["slug"], request.match_info["action"]
        if action not in ("enable", "disable", "cancel", "render"):
            return self._err(ValueError(f"Unknown action {action!r}"), 404)
        try:
            if action == "render":
                if slug not in self.svc.store.jobs:
                    raise JobError(f"No job {slug!r}")
                job = self.svc.store.jobs[slug]
                sets = {fs["camera"] for fs in self.svc.frame_sets() if fs["slug"] == slug}
                cams = [c for c in job.cameras if c in sets]
                if not cams:
                    raise JobError("No saved frames for this job yet")
                for c in cams:
                    if f"{slug}__{c}" not in self.svc.rendering:
                        self.svc._spawn(self.svc.render_job(slug, camera=c))
                return web.json_response({"ok": True, "cameras": cams})
            await self.svc._job_action(slug, action)
        except JobError as e:
            return self._err(e)
        await self.svc.after_change()
        return web.json_response({"ok": True})

    async def _start_render(self, slug: str, cam: str) -> web.Response:
        if f"{slug}__{cam}" in self.svc.rendering:
            return self._err(JobError("Already rendering"))
        if not any(fs["slug"] == slug and fs["camera"] == cam for fs in self.svc.frame_sets()):
            self.svc._sets_cache = None
            if not any(fs["slug"] == slug and fs["camera"] == cam for fs in self.svc.frame_sets()):
                return self._err(JobError("No saved frames for this job yet"))
        self.svc._spawn(self.svc.render_job(slug, camera=cam))
        return web.json_response({"ok": True})

    async def render_set(self, request: web.Request) -> web.Response:
        return await self._start_render(request.match_info["slug"], request.match_info["cam"])

    async def retry_login(self, request: web.Request) -> web.Response:
        cam = request.match_info["cam"]
        if cam not in self.svc.grabbers:
            return self._err(KeyError(cam), 404)
        await self.svc.handle_camera_cmd(f"{cam.replace('-', '_')}/retry_login", "")
        g = self.svc.grabbers[cam]
        return web.json_response({"ok": not g.auth_failed, "check": g.check})
