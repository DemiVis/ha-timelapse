"""The long-running service: scheduler, form, MQTT entities, events."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

from . import ha_api, naming
from .camera import CameraGrabber
from .jobs import Clock, Job, JobError, JobStore, job_from_dict, validate
from .mqtt_bridge import Bridge, oid
from .options import Options, running_as_addon
from .parse import (PRESETS, ParseError, describe_rate, estimate, fmt_bytes, format_duration,
                    parse_duration, parse_rate, parse_start)
from .render import RenderError, render_series, series_frames
from .retention import Pending, RunFiles, Settings, build_catalog, delete_run, would_delete
from .runner import SERIES_GRACE_S, Paths, Run, free_gb, iso, ts
from .storage import JsonFile

log = logging.getLogger(__name__)
UTC = timezone.utc
VERSION = os.environ.get("APP_VERSION", "dev")
SAME_SUN_EVENT_S = 600              # a corrected home location moves sun times a little: still the same run
DEFAULT_FRAME_BYTES = 280_000.0     # until measured; IP5M-T1179EW at 3072x2048 measured 274-288 kB

FORM_DEFAULTS = {"camera": "", "start": "now", "duration": "01:00:00",
                 "rate": "x300", "repeat": "none", "output": "video", "keep_frames": False,
                 "name": "", "slug": "", "notify_finished": True, "notify_failed": True, "protected": False,
                 "keep_runs": "", "keep_days": "", "keep_gb": "", "series_rolling_ok": False}
TEXT_FIELDS = ("start", "duration", "rate", "name", "slug", "keep_runs", "keep_days", "keep_gb")
SWITCH_FIELDS = ("keep_frames", "notify_finished", "notify_failed", "protected", "series_rolling_ok")
ALL_CAMERAS = "all"
# What a blank field means when a job is built (same in job_from_fields and estimate_for).
JOB_DEFAULTS = {"camera": "", "preset": "", "start": "now", "duration": "01:00:00", "rate": "x300",
                "repeat": "none", "output": "video", "keep_frames": False, "name": "", "slug": "",
                "render": "auto"}
JOB_FLAGS = {"notify_finished": True, "notify_failed": True, "protected": False, "series_rolling_ok": False}


def rk(slug: str, camera: str) -> str:
    """Run key: one run of a job on one camera."""
    return f"{slug}__{camera}"


def truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "on", "yes")


def slugify(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:48]


class Service:
    def __init__(self, opts: Options):
        self.opts = opts
        self.paths = Paths(opts.media_root / naming.MEDIA_SUBDIR)
        self.state = JsonFile(opts.data_dir / "state.json", {"done": {}, "runs": {}})
        # In its own file: state.json is rewritten every minute while a job runs, this only when one ends.
        self.history = JsonFile(opts.data_dir / "history.json", {"runs": []})
        if "history" in self.state.data:               # until 0.5 it was part of state.json
            self.history.data["runs"] = self.state.data["history"] + self.history.data["runs"]
            self.history.save()
            del self.state.data["history"]
            self.state.save()
        self.home = JsonFile(opts.data_dir / "home.json", {})      # last known time zone and location
        self.stats = JsonFile(opts.data_dir / "stats.json", {"avg_frame_bytes": {}})
        self.stats.data.setdefault("video_bps", {})
        self.form = JsonFile(opts.data_dir / "form.json", dict(FORM_DEFAULTS))
        for k, v in FORM_DEFAULTS.items():
            self.form.data.setdefault(k, v)
        self.form.data.pop("preset", None)
        if self.form.data.get("output") not in ("video", "frames"):
            self.form.data["output"] = "video"
        if self.form.data["camera"] not in [c.id for c in opts.cameras] + [ALL_CAMERAS]:
            self.form.data["camera"] = opts.cameras[0].id
        self.grabbers = {c.id: CameraGrabber(c, self.stats.data["avg_frame_bytes"].get(c.id, 0.0))
                         for c in opts.cameras}
        self.runs: dict[str, Run] = {}
        self.tasks: set[asyncio.Task] = set()
        self.clock: Clock | None = None
        self.store: JobStore | None = None
        self.bridge: Bridge | None = None
        self._published_jobs: set[str] = set()
        self._warned: set[str] = set()
        self._problems: dict[str, float] = {}
        self._last_reload_check = datetime.min.replace(tzinfo=UTC)
        self.last_submit = ""
        self.render_lock = asyncio.Semaphore(1)     # one render at a time (CPU)
        self.rendering: set[str] = set()
        self._frame_counts: dict[str, tuple[float, int]] = {}
        self.retention = Settings(opts.config_dir / "retention.yaml")
        self._catalog: tuple[float, dict[str, RunFiles]] | None = None
        self.cleanup_lock = asyncio.Lock()

    # ---------------------------------------------------------------- setup
    async def start(self) -> None:
        self.paths.ensure()
        self.clock = Clock(*await self._home())
        if self.clock.observer is None:
            log.warning("No location set: sunrise/sunset jobs will not run")
        log.info("Time zone %s, location %s", self.clock.tz, "missing" if self.clock.observer is None else "set")
        self.store = JobStore(self.opts.config_dir / "jobs.yaml", [c.id for c in self.opts.cameras],
                              self.opts.playback_fps, clock=self.clock)
        log.info("Loaded %d job(s) from %s", len(self.store.jobs), self.store.path)
        self._migrate_state()
        await self._make_bridge()

    async def _home(self) -> tuple[str, float | None, float | None]:
        """Time zone and location: from Home Assistant, or the last known ones while it isn't answering."""
        if not running_as_addon():
            loc = self.opts.location
            return (loc.time_zone, loc.latitude, loc.longitude) if loc else ("UTC", None, None)
        wait = 5
        while True:
            try:
                return await self._ask_home()
            except Exception as e:  # noqa: BLE001  (not started yet, restarting, an incomplete answer)
                if home := self.home.data.get("time_zone"):
                    log.warning("Home Assistant doesn't answer yet (%s: %s); using the last known time zone and "
                                "location", type(e).__name__, e)
                    return home, self.home.data.get("latitude"), self.home.data.get("longitude")
                log.warning("Waiting for Home Assistant (%s: %s); trying again in %d s", type(e).__name__, e, wait)
            await asyncio.sleep(wait)
            wait = min(60, wait * 2)

    async def _ask_home(self) -> tuple[str, float | None, float | None]:
        cfg = await ha_api.core_config()
        home = (cfg["time_zone"], cfg.get("latitude"), cfg.get("longitude"))
        Clock(*home)                                   # raises if the time zone is unknown here
        new = dict(zip(("time_zone", "latitude", "longitude"), home))
        if new != self.home.data:
            self.home.data = new
            self.home.save()
        return home

    async def _home_loop(self) -> None:
        """Follow changes of the home location and time zone."""
        while running_as_addon():
            try:
                now = (str(self.clock.tz), getattr(self.clock.observer, "latitude", None),
                       getattr(self.clock.observer, "longitude", None))
                if (home := await self._ask_home()) != now:
                    self.clock.set(*home)
                    log.info("Time zone or location changed in Home Assistant: now %s", home[0])
                await asyncio.sleep(3600)
            except Exception as e:  # noqa: BLE001
                log.debug("Can't ask Home Assistant for its location: %s", e)
                await asyncio.sleep(60)

    async def _make_bridge(self) -> bool:
        """Set up MQTT if there is a broker. Without one everything works but the MQTT entities and commands."""
        mq = self.opts.mqtt
        if mq:
            mqtt = (mq.host, mq.port, mq.username, mq.password)
        elif running_as_addon():
            mqtt = await self._ask_mqtt()
            if not mqtt:
                return False
        else:
            return False
        self.bridge = Bridge(*mqtt, version=VERSION, registry=JsonFile(self.opts.data_dir / "discovery.json", {}))
        self.bridge.on_form = self.handle_form
        self.bridge.on_cmd = self.handle_cmd
        self.bridge.on_job = self.handle_job_cmd
        self.bridge.on_camera = self.handle_camera_cmd
        self.bridge.on_rediscover = self.publish_all_discovery
        return True

    async def _mqtt_loop(self) -> None:
        if self.bridge is None:
            log.info("No MQTT broker found: running without the Timelapse entities and MQTT commands. "
                     "Jobs, the Timelapse page and events work without it")
        while self.bridge is None:
            await asyncio.sleep(60)
            await self._make_bridge()
        await self.bridge.run_forever(None if self.opts.mqtt else self._ask_mqtt)

    async def _ask_mqtt(self) -> tuple | None:
        """Host, port, username and password of Home Assistant's broker app, if there is one now."""
        try:
            m = await ha_api.mqtt_service()
        except Exception as e:  # noqa: BLE001
            log.debug("Can't ask the Supervisor for the MQTT broker: %s", e)
            return None
        return (m["host"], int(m["port"]), m.get("username"), m.get("password")) if m else None

    def _migrate_state(self) -> None:
        """0.4 kept per-job scheduler state under the slug; 0.5 keys it per job + camera."""
        changed = False
        for section in ("done", "runs", "render_checks"):
            d = self.state.data.setdefault(section, {})
            for key in [k for k in d if "__" not in k]:
                job = self.store.jobs.get(key)
                val = d.pop(key)
                changed = True
                if job is not None:
                    for cam in job.cameras:
                        d.setdefault(rk(key, cam), val)
        if changed:
            self.state.save()
            log.info("Converted scheduler state to per-camera keys")

    def runs_of(self, slug: str) -> list[Run]:
        return [r for r in self.runs.values() if r.job.slug == slug]

    async def run(self) -> None:
        await self.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        self._spawn(self._mqtt_loop())
        self._spawn(self._home_loop())
        from .web import WebUI
        self.web = WebUI(self)
        await self.web.start()
        self._spawn(self.probe_cameras())          # in parallel: a dead camera must not delay jobs
        self._spawn(self._scheduler_loop())
        self._spawn(self._publish_loop())
        await stop.wait()
        await self.shutdown()

    async def probe_camera(self, cam_id: str) -> None:
        """One snapshot to confirm the camera answers and accepts the login (at most 2 login tries).

        The result shows on the camera's status sensor, and a failure also raises a Home Assistant
        notification (dismissed again once the camera checks out).
        """
        g = self.grabbers[cam_id]
        name = g.opt.name
        now = datetime.now(UTC)
        frame = await g.frame_for_slot(now, now + timedelta(seconds=5))
        g.check_at = datetime.now(UTC)
        nid = f"{naming.ID}_camera_{oid(cam_id)}"
        if frame is not None:
            dims = g.stats.resolution
            g.check = (f"OK: {dims[0]}x{dims[1]}" if dims else "OK") + f", snapshot {frame.latency_ms:.0f} ms"
            log.info("Camera %s %s, %d bytes", cam_id, g.check, len(frame.data))
            if running_as_addon():
                await ha_api.dismiss(nid)
            return
        if g.auth_failed:
            g.check = "login rejected"
            log.error("Camera %s: LOGIN REJECTED. Jobs on this camera will fail until it is fixed.", cam_id)
            msg = f"**{name}**: {g.auth_failed}."
        else:
            g.check = f"unreachable: {g.stats.last_error}"
            log.error("Camera %s not reachable: %s", cam_id, g.stats.last_error)
            msg = f"**{name}**: {g.stats.last_error}. Jobs will keep trying it."
        if running_as_addon():
            await ha_api.notify(nid, f"{naming.APP_NAME}: camera {cam_id} problem", msg)

    async def probe_cameras(self) -> None:
        await asyncio.gather(*(self.probe_camera(c) for c in self.grabbers))
        await self.publish_states()

    async def handle_camera_cmd(self, cam_action: str, payload: str) -> None:
        obj, action = cam_action.split("/")
        cam = next((c for c in self.grabbers if oid(c) == obj), None)
        if cam is None:
            return
        if action == "retry_login":
            log.info("Camera %s: retrying login", cam)
            self.grabbers[cam].reset_auth()
            await self.probe_camera(cam)
            await self.publish_states()

    # ------------------------------------------------------------ rendering
    def frames_on_disk(self, job: Job, cam: str) -> int:
        """Number of saved frames for a job on one camera (cached 10 s; the frames folder can be large)."""
        key = rk(job.slug, cam)
        now = time.monotonic()
        hit = self._frame_counts.get(key)
        if hit and now - hit[0] < 10:
            return hit[1]
        n = series_frames(self.paths, job.slug, cam).count
        self._frame_counts[key] = (now, n)
        return n

    def _render_due(self, job: Job, now: datetime) -> datetime | None:
        """Most recent weekly (Monday 03:00) or monthly (1st, 03:00) boundary, local time."""
        sched = job.render_schedule
        if sched == "off":
            return None
        local = now.astimezone(self.clock.tz)
        if sched == "weekly":
            d = local.date() - timedelta(days=local.weekday())
        else:
            d = local.date().replace(day=1)
        due = datetime.combine(d, datetime.min.time().replace(hour=3), self.clock.tz)
        if due > local:   # this period's boundary hasn't arrived yet: use the previous one
            if sched == "weekly":
                due -= timedelta(days=7)
            else:
                prev = (d - timedelta(days=1)).replace(day=1)
                due = datetime.combine(prev, due.timetz())
        return due.astimezone(UTC)

    def _check_renders(self, now: datetime) -> None:
        checks = self.state.data.setdefault("render_checks", {})
        for job in list(self.store.jobs.values()):
            due = self._render_due(job, now)
            if due is None:
                continue
            for cam in job.cameras:
                key = rk(job.slug, cam)
                if key in self.rendering or (checks.get(key) and checks[key] >= iso(due)):
                    continue
                checks[key] = iso(due)
                self.state.save()
                last = self.state.data.setdefault("renders", {}).get(key)
                n = self.frames_on_disk(job, cam)
                if n == 0 or (last and last.get("frames") == n):
                    log.info("[%s] %s render skipped: %s", key, job.render_schedule,
                             "no frames yet" if n == 0 else "no new frames since the last render")
                    continue
                self._spawn(self.render_job(job.slug, f"{job.render_schedule} schedule", camera=cam))

    def frame_sets(self) -> list[dict]:
        """Every slug+camera with saved frames (cached 10 s), whether or not a job still exists."""
        now = time.monotonic()
        if getattr(self, "_sets_cache", None) and now - self._sets_cache[0] < 10:
            return self._sets_cache[1]
        sets: dict[tuple[str, str], dict] = {}
        for p in self.paths.frames.glob("*__*__*.jpg"):
            parts = p.stem.split("__")
            if len(parts) != 3:
                continue
            slug, cam, ts = parts
            e = sets.setdefault((slug, cam), {"slug": slug, "camera": cam, "frames": 0, "first": ts, "last": ts})
            e["frames"] += 1
            e["first"], e["last"] = min(e["first"], ts), max(e["last"], ts)
        out = []
        renders = self.state.data.get("renders", {})
        for (slug, cam), e in sorted(sets.items()):
            job = self.store.jobs.get(slug)
            e.update(name=job.name if job else slug, has_job=job is not None,
                     rendering=f"{slug}__{cam}" in self.rendering,
                     protected=bool(job and job.protected),
                     last_render=renders.get(f"{slug}__{cam}") or (renders.get(slug) if job and cam in job.cameras else None))
            out.append(e)
        self._sets_cache = (now, out)
        return out

    async def render_job(self, slug: str, reason: str = "on demand", camera: str | None = None) -> None:
        """Make the series video(s) for a job: one camera, or every camera of the job that has frames."""
        job = self.store.jobs.get(slug)
        if camera is None:
            if job is None:
                raise JobError(f"No job {slug!r}; give the camera too")
            cams = [c for c in job.cameras if self.frames_on_disk(job, c) > 0] or job.cameras[:1]
            for c in cams:
                await self.render_job(slug, reason, camera=c)
            return
        key = rk(slug, camera)
        if key in self.rendering:
            raise JobError(f"{slug!r} is already rendering")
        name = job.name if job else slug
        self.rendering.add(key)
        self._sets_cache = None
        await self.after_change()
        try:
            async with self.render_lock:
                log.info("[%s] rendering %s frames into a video (%s)", slug, camera, reason)
                result = await render_series(slug, name, camera, self.opts, self.paths)
            result["reason"] = reason
            self.state.data.setdefault("renders", {})[key] = {
                k: result[k] for k in ("rendered_at", "frames", "first_frame", "last_frame", "video_path",
                                       "media_url", "video_seconds", "video_bytes", "render_seconds")}
            self.state.save()
            await self.emit(naming.EVENT_RENDERED, result)
        except RenderError as e:
            log.error("[%s] render failed: %s", slug, e)
            await self.emit(naming.EVENT_FAILED, {"slug": slug, "name": name, "camera": camera,
                                                  "reason": "render_error", "message": str(e), "frames": 0,
                                                  "partial_video_path": None, "partial_media_url": None})
        finally:
            self.rendering.discard(key)
            self._frame_counts.pop(key, None)
            self._sets_cache = None
            await self.after_change()

    # ------------------------------------------------------------ retention
    def invalidate_files(self) -> None:
        self._catalog = None
        self._sets_cache = None
        self._frame_counts.clear()

    def catalog(self) -> dict[str, RunFiles]:
        """Runs with files on disk (cached 30 s)."""
        now = time.monotonic()
        if self._catalog is None or now - self._catalog[0] > 30:
            self._catalog = (now, build_catalog(self.paths, self.store.jobs,
                                                self.history.data["runs"]))
        return self._catalog[1]

    def running_ids(self) -> set[str]:
        return {f"{r.key}__{ts(r.occurrence)}" for r in self.runs.values()}

    def pending_deletions(self) -> dict[str, Pending]:
        if self.retention.error:            # Keep marks unknown
            return {}
        return would_delete(self.store.jobs, self.catalog(), self.retention.keep, self.running_ids(),
                            datetime.now(UTC))

    def cleanup_view(self) -> dict:
        """What the page shows under "Clean-up"."""
        pend = self.pending_deletions()
        items = []
        for p in sorted(pend.values(), key=lambda p: (p.run.slug, p.run.occurrence)):
            job = self.store.jobs.get(p.run.slug)
            items.append({**p.run.brief(), "name": job.name if job else p.run.slug, "reasons": p.reasons,
                          "needs_confirmation": not (job and self.retention.may_auto_delete(job))})
        return {"auto_delete": self.retention.auto_delete,
                "first_delete_confirmed": self.retention.first_delete_confirmed,
                "pending": items, "pending_bytes": sum(i["bytes"] for i in items),
                "last": self.state.data.get("cleanup_last")}

    def _mark_deleted(self, run_ids: list[str]) -> None:
        """Remember in the run history that the app deleted these runs' files."""
        ids, now = set(run_ids), iso(datetime.now(UTC))
        for h in self.history.data["runs"]:
            if h.get("run_id") in ids:
                h["deleted_at"] = now
        self.history.save()

    async def confirm_deletions(self, run_ids: list[str]) -> dict:
        """Delete runs the user confirmed. Only runs the keep rules currently select are deleted."""
        async with self.cleanup_lock:
            self._catalog = None
            pend = self.pending_deletions()
            chosen = [pend[r] for r in run_ids if r in pend]
            freed = 0
            for p in chosen:
                freed += await asyncio.to_thread(delete_run, p.run, self.paths)
            if chosen:
                self._mark_deleted([p.run.run_id for p in chosen])
                self.retention.first_delete_confirmed = True
                for p in chosen:
                    job = self.store.jobs.get(p.run.slug)
                    if job:
                        self.retention.confirmed_rules[job.slug] = job.retention_signature
                self.retention.save()
            skipped = len(run_ids) - len(chosen)
            self.invalidate_files()
        log.info("Clean-up confirmed: deleted %d run(s), %.1f MB%s", len(chosen), freed / 1e6,
                 f"; {skipped} no longer selected by the rules, kept" if skipped else "")
        await self.after_change()
        return {"ok": True, "deleted": len(chosen), "bytes": freed, "skipped": skipped}

    async def run_cleanup(self, reason: str = "daily") -> dict:
        """Delete what confirmed rules allow (only with automatic deletion on); report the rest."""
        async with self.cleanup_lock:
            self._catalog = None
            pend = self.pending_deletions()
            deleted, freed, waiting = [], 0, []
            for p in pend.values():
                job = self.store.jobs.get(p.run.slug)
                if job and self.retention.may_auto_delete(job):
                    freed += await asyncio.to_thread(delete_run, p.run, self.paths)
                    deleted.append(p.run.run_id)
                else:
                    waiting.append(p)
            if deleted:
                self._mark_deleted(deleted)
            self.invalidate_files()
        summary = {"at": iso(datetime.now(UTC)), "reason": reason, "deleted_runs": len(deleted),
                   "deleted_bytes": freed, "pending_runs": len(waiting),
                   "pending_bytes": sum(p.run.bytes for p in waiting),
                   "needs_confirmation": bool(waiting),
                   "jobs": sorted({p.run.slug for p in waiting} | {r.split("__")[0] for r in deleted})}
        self.state.data["cleanup_last"] = summary
        self.state.save()
        if deleted or waiting:
            log.info("Clean-up (%s): deleted %d run(s) (%.1f MB), %d waiting for confirmation",
                     reason, len(deleted), freed / 1e6, len(waiting))
            await self.emit(naming.EVENT_CLEANUP, summary)
        await self.after_change()
        return summary

    def _check_cleanup(self, now: datetime) -> None:
        """Once a day at 04:00 local time."""
        local = now.astimezone(self.clock.tz)
        if local.hour < 4:
            return
        day = local.date().isoformat()
        if self.state.data.get("cleanup_checked") == day:
            return
        self.state.data["cleanup_checked"] = day
        self.state.save()
        if any(j.has_retention for j in self.store.jobs.values()):
            self._spawn(self.run_cleanup("daily"))

    def _need_keep_marks(self) -> None:
        if self.retention.error:
            raise JobError(self.retention.error)

    def set_keep(self, run_id: str, keep: bool) -> None:
        self._need_keep_marks()
        if keep:
            self.retention.keep.add(run_id)
        else:
            self.retention.keep.discard(run_id)
        self.retention.save()

    def set_auto_delete(self, on: bool) -> None:
        self._need_keep_marks()
        self.retention.auto_delete = bool(on)
        self.retention.save()
        log.info("Automatic clean-up %s", "on" if on else "off (every deletion waits for confirmation)")

    async def delete_run_now(self, run_id: str) -> dict:
        """The Delete button on one run (the page asks first)."""
        self._need_keep_marks()
        async with self.cleanup_lock:
            self._catalog = None
            r = self.catalog().get(run_id)
            if r is None:
                raise JobError("Nothing left on disk for this run")
            job = self.store.jobs.get(r.slug)
            if job and job.protected:
                raise JobError(f"“{job.name}” is protected; turn that off in the job first")
            if run_id in self.retention.keep:
                raise JobError("This run is marked Keep; remove the mark first")
            if run_id in self.running_ids():
                raise JobError("This run is still recording")
            freed = await asyncio.to_thread(delete_run, r, self.paths)
            self._mark_deleted([run_id])
            self.invalidate_files()
        await self.after_change()
        return {"ok": True, "bytes": freed}

    async def shutdown(self) -> None:
        log.info("Stopping: suspending %d running job(s)", len(self.runs))
        run_tasks = [t for t in self.tasks if t.get_name().startswith("run:")]
        for t in run_tasks:
            t.cancel()
        if run_tasks:
            await asyncio.wait(run_tasks, timeout=8)
        if getattr(self, "web", None):
            await self.web.stop()
        if self.bridge and self.bridge.client:
            await self.bridge.publish(self.bridge.avail, "offline", retain=True)
        for g in self.grabbers.values():
            await g.close()

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t: asyncio.Task) -> None:
        self.tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("Something went wrong in the background", exc_info=t.exception())

    # ------------------------------------------------------------ scheduler
    async def _scheduler_loop(self) -> None:
        while True:
            now = datetime.now(UTC)
            try:
                await self._scheduler_pass(now)
            except Exception as e:  # noqa: BLE001  (one problem must not stop all later jobs)
                self._log_problem("scheduler", "Problem in the scheduler", e)
            await asyncio.sleep(1.0 - (datetime.now(UTC).microsecond / 1e6) + 0.01)

    async def _scheduler_pass(self, now: datetime) -> None:
        if (now - self._last_reload_check).total_seconds() >= 5:
            self._last_reload_check = now
            if self.store.changed_on_disk() and self.store.load():
                log.info("jobs.yaml changed: %d job(s)", len(self.store.jobs))
                await self.publish_jobs()
        self._note_schedules(now)
        for job in list(self.store.jobs.values()):
            if job.enabled:
                for cam in job.usable_cameras:
                    try:
                        self._consider(job, cam, now)
                    except Exception as e:  # noqa: BLE001
                        self._log_problem(rk(job.slug, cam), f"[{rk(job.slug, cam)}] can't be scheduled", e)
        if now.second == 0 or not hasattr(self, "_renders_checked"):
            self._renders_checked = True
            self._check_renders(now)
            self._check_cleanup(now)

    def _log_problem(self, key: str, text: str, e: Exception) -> None:
        """Log a problem that may come back every second at most once an hour."""
        k, now = f"{key}:{type(e).__name__}", time.monotonic()
        if now - self._problems.get(k, -3600) >= 3600:
            self._problems[k] = now
            log.error(text, exc_info=e)

    def _note_schedules(self, now: datetime) -> None:
        """Remember since when each job has its present times, so that times from before aren't "missed"."""
        if self.store.unreadable:
            return                          # the jobs are still there, only not known now
        known = self.state.data.setdefault("schedules", {})
        first = not self.state.data.get("schedules_noted")
        new = dict(known) if self.store.errors else {}      # an entry with a mistake may come back
        for slug, job in self.store.jobs.items():
            old = known.get(slug)
            sig = f"{job.schedule_signature}|{self.clock.tz}"
            # the first time, jobs from an older version have had their times for longer
            new[slug] = old if old and old["sig"] == sig else {"sig": sig, "since": "" if first else iso(now)}
        if first or new != known:
            self.state.data.update(schedules=new, schedules_noted=True)
            self.state.save()

    def _same_sun_event(self, job: Job, k: str, occ: datetime) -> datetime:
        """The occurrence as it is already on record, if only a corrected location moved it a little."""
        if job.start_spec.kind == "sun":
            running, saved = self.runs.get(k), self.state.data["runs"].get(k) or {}
            for known in (running and iso(running.occurrence), saved.get("occurrence"), self.state.data["done"].get(k)):
                if known:
                    at = datetime.fromisoformat(known.replace("Z", "+00:00"))
                    if abs((at - occ).total_seconds()) < SAME_SUN_EVENT_S:
                        return at
        return occ

    def _consider(self, job: Job, cam: str, now: datetime) -> None:
        try:
            occ = self.clock.latest_occurrence(job, now)
        except JobError as e:
            self._warn_once(job.slug + "err", str(e))
            return
        if occ is None:
            if job.start_spec.kind == "sun" and self.clock.observer is None:
                self._warn_once(job.slug + "sun", f"[{job.slug}] needs a location for sun times")
            return
        k = rk(job.slug, cam)
        occ = self._same_sun_event(job, k, occ)
        key = iso(occ)
        done = self.state.data["done"]
        if done.get(k) == key:
            return
        if job.start_spec.kind == "sun" and done.get(k, "") > key:
            return                 # the location changed: the sun is later now, but the newest run is done
        running = self.runs.get(k)
        if running is not None:
            if iso(running.occurrence) != key:
                log.warning("[%s] previous run still going; skipping the %s run", k, key)
                done[k] = key
                self.state.save()
            return
        window_end = occ + timedelta(seconds=job.duration_s if job.duration_s > 0 else SERIES_GRACE_S)
        if now >= window_end and k not in done and job.repeat == "daily":
            done[k] = key          # new job (or camera): occurrences before it existed don't count
            self.state.save()
            return
        saved = self.state.data["runs"].get(k)
        if now >= window_end and saved and saved.get("occurrence") == key:
            log.warning("[%s] the %s run ended while stopped; saving what was captured", k, key)
            self._start_run(job, cam, occ, finalize_only=True)
            return
        since = self.state.data.get("schedules", {}).get(job.slug, {}).get("since")
        if now >= window_end and job.repeat == "daily" and since and key < since:
            done[k] = key          # over before the job got its present times, or was enabled again
            self.state.save()
            return
        if now >= window_end:
            log.warning("[%s] missed the %s run entirely (app was not running)", k, key)
            self._record_history(job, cam, key, "missed")
            done[k] = key
            self.state.save()
            self._drop_finished_once_job(job, key)
            return
        self._start_run(job, cam, occ)

    def _drop_finished_once_job(self, job: Job, key: str) -> None:
        """A one-time job is removed once every one of its cameras has finished (or missed) it."""
        if job.repeat != "none" or job.slug not in self.store.jobs or self.runs_of(job.slug):
            return
        done = self.state.data["done"]
        if all(done.get(rk(job.slug, c)) == key for c in job.usable_cameras):
            self.store.remove(job.slug)
            self._spawn(self.publish_jobs())

    def _start_run(self, job: Job, cam: str, occ: datetime, finalize_only: bool = False) -> None:
        k = rk(job.slug, cam)
        saved = self.state.data["runs"].get(k)
        run = Run(job=job, camera=cam, occurrence=occ, grabber=self.grabbers[cam], opts=self.opts,
                  paths=self.paths, emit=self.emit, save_state=self._save_run)
        if saved and saved.get("occurrence") == iso(occ):
            run.part = int(saved.get("part", 1)) + (0 if finalize_only else 1)
            run.frames_ok = int(saved.get("frames", 0))
            run.frames_missed = int(saved.get("missed", 0))
            run.frames_saved = int(saved.get("saved", 0))
            run.frames_fed = int(saved.get("fed", 0))
            log.info("[%s] resuming the %s run as part %d", k, iso(occ), run.part)
        else:
            late = (datetime.now(UTC) - occ).total_seconds()
            log.info("[%s] starting run for %s%s", k, iso(occ), f" ({late:.0f} s late)" if late > 2 else "")
        self.runs[k] = run
        self._spawn(self._execute(run, finalize_only)).set_name(f"run:{k}")

    async def _execute(self, run: Run, finalize_only: bool = False) -> None:
        try:
            await (run.finalize_only() if finalize_only else run.execute())
        except asyncio.CancelledError:
            self.runs.pop(run.key, None)   # suspended: state["runs"] is kept for resume
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("[%s] crashed", run.key)
            run.status = "failed"
            run.result = {"slug": run.job.slug, "name": run.job.name, "camera": run.camera,
                          "output": run.job.output, "occurrence": iso(run.occurrence),
                          "reason": "encoder_error", "message": f"Internal error: {e}", "frames": run.frames_ok,
                          "partial_video_path": None, "partial_media_url": None}
            await self.emit(naming.EVENT_FAILED, run.result)
        key = iso(run.occurrence)
        self.state.data["done"][run.key] = key
        self.state.data["runs"].pop(run.key, None)
        self._record_history(run.job, run.camera, key, run.status, run)
        self.state.save()
        self.runs.pop(run.key, None)
        self._persist_stats(run.camera)
        self._drop_finished_once_job(run.job, key)
        self.invalidate_files()
        await self.publish_jobs()
        await self.publish_states()

    def _save_run(self, run: Run) -> None:
        self.state.data["runs"][run.key] = {
            "occurrence": iso(run.occurrence), "part": run.part, "frames": run.frames_ok,
            "missed": run.frames_missed, "saved": run.frames_saved, "fed": run.frames_fed}
        self.state.save()

    def _record_history(self, job: Job, cam: str, key: str, status: str, run: Run | None = None) -> None:
        occ = datetime.fromisoformat(key.replace("Z", "+00:00"))
        entry = {"slug": job.slug, "name": job.name, "camera": cam, "occurrence": key,
                 "run_id": f"{rk(job.slug, cam)}__{occ:%Y%m%dT%H%M%SZ}",
                 "status": status, "output": job.output, "keep_frames": job.keep_frames,
                 "duration_s": job.duration_s, "interval_s": job.interval_s,
                 "fps": self.opts.playback_fps, "frames": run.frames_ok if run else 0,
                 "missed": run.frames_missed if run else 0, "at": iso(datetime.now(UTC))}
        r = (run.result or {}) if run else {}
        video = r.get("video_path") or r.get("partial_video_path")
        if video:
            entry["video"] = Path(video).name
            if r.get("video_bytes"):
                entry["video_bytes"] = r["video_bytes"]
            if r.get("video_seconds"):
                entry["video_seconds"] = r["video_seconds"]
        if r.get("reason"):
            entry["reason"] = r["reason"]
            entry["message"] = r.get("message")
        runs = self.history.data["runs"]
        runs.append(entry)
        del runs[:-self.opts.history_runs]
        self.history.save()

    def _persist_stats(self, cam: str) -> None:
        avg = self.grabbers[cam].stats.avg_bytes
        if avg:
            self.stats.data["avg_frame_bytes"][cam] = round(avg)
            self.stats.save()

    def _warn_once(self, key: str, msg: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(msg)

    # --------------------------------------------------------------- events
    async def emit(self, event_type: str, data: dict) -> None:
        if event_type in (naming.EVENT_FINISHED, naming.EVENT_FAILED):
            job = self.store.jobs.get(data.get("slug")) if self.store else None
            flag = "notify_finished" if event_type == naming.EVENT_FINISHED else "notify_failed"
            data = {**data, "notify": getattr(job, flag) if job else True}
        log.info("event %s: %s", event_type, {k: data.get(k) for k in ("slug", "camera", "reason", "frames",
                                                                         "video_path", "notify") if k in data})
        if running_as_addon():
            await ha_api.fire_event(event_type, data)
        if event_type == naming.EVENT_FINISHED and (data.get("video_seconds") or 0) >= 5:
            # learn this camera's real bitrate (short videos are skipped: the encoder's burst
            # allowance skews them)
            bps = data["video_bytes"] * 8 / data["video_seconds"]
            vb = self.stats.data.setdefault("video_bps", {})
            old = vb.get(data["camera"])
            vb[data["camera"]] = round(bps if old is None else old + 0.3 * (bps - old))
            self.stats.save()
        if self.bridge:
            await self.bridge.publish(f"{naming.TOPIC_ROOT}/event/{event_type}", data)
            if event_type == naming.EVENT_FINISHED and data.get("video_path"):
                await self.bridge.publish(self.bridge.state_topic("last_video"),
                                          os.path.basename(data["video_path"]), retain=True)
                await self.bridge.publish(self.bridge.attr_topic("last_video"), data, retain=True)
        await self.publish_states()

    # ------------------------------------------------------------- commands
    def cameras_from_fields(self, f: dict) -> list[str]:
        """`cameras` (list or "front,back") or `camera` (one id); "all" = every camera that exists now."""
        ids = [c.id for c in self.opts.cameras]
        raw = f.get("cameras")
        if raw == []:                      # the page's form, with nothing ticked
            return []
        if raw in (None, ""):
            raw = f.get("camera")
        if raw in (None, "", []):
            return ids[:1]
        if isinstance(raw, str):
            raw = [x.strip() for x in raw.split(",") if x.strip()]
        if any(str(x).lower() == ALL_CAMERAS for x in raw):
            return ids
        return [str(x) for x in raw]

    def job_from_fields(self, f: dict, edit_slug: str | None = None) -> Job:
        """Build a job from page/form/command fields (an optional preset fills anything missing).

        With edit_slug the job keeps that slug (it names the files) and its enabled state.
        """
        preset = PRESETS.get(str(f.get("preset") or "").lower(), {})
        g = lambda k, d=None: f.get(k) if f.get(k) not in (None, "") else preset.get(k, d)  # noqa: E731
        cams = self.cameras_from_fields(f)
        name = str(g("name") or "").strip()
        repeat = g("repeat", JOB_DEFAULTS["repeat"])
        when = datetime.now(UTC)
        if not name:
            label = preset.get("label", "Custom")
            name = f"{label} {'+'.join(cams)} {when.astimezone(self.clock.tz):%Y-%m-%d %H:%M}"
        slug = edit_slug or slugify(str(g("slug") or name))
        if not slug:
            raise JobError("Could not make a slug from the name")
        if edit_slug is None and slug in self.store.jobs:
            if f.get("slug"):
                raise JobError(f"A job with slug {slug!r} already exists")
            n = 2
            while f"{slug}-{n}" in self.store.jobs:
                n += 1
            slug = f"{slug}-{n}"
        D = JOB_DEFAULTS
        old = self.store.jobs.get(edit_slug) if edit_slug else None
        flags = {k: truthy(f[k]) if k in f and f[k] not in (None, "") else
                 (getattr(old, k) if old else dflt) for k, dflt in JOB_FLAGS.items()}
        keep = {k: (f[k] if k in f else (getattr(old, k) if old else None))
                for k in ("keep_runs", "keep_days", "keep_gb")}
        job = job_from_dict({
            "slug": slug, "name": name, "cameras": cams, "start": g("start", D["start"]),
            "repeat": repeat, "days": f.get("days") or [], "duration": g("duration", D["duration"]),
            "rate": g("rate", D["rate"]), "keep_frames": truthy(g("keep_frames", D["keep_frames"])),
            "output": g("output", D["output"]), "render": g("render", D["render"]),
            "enabled": old.enabled if old else True, **flags, **keep})
        validate(job, [c.id for c in self.opts.cameras], self.opts.playback_fps)
        if job.repeat == "none" and job.start_spec.kind != "datetime":
            job.start = self.clock.resolve_once(job.start_spec, when).strftime("%Y-%m-%d %H:%M:%SZ")
            validate(job, [c.id for c in self.opts.cameras], self.opts.playback_fps)
        if job.repeat == "none":
            over = self.clock.once_datetime(job) + timedelta(seconds=job.duration_s or SERIES_GRACE_S)
            if over <= when:
                raise JobError("That time is already over; choose a later start")
        return job

    async def handle_cmd(self, cmd: str, payload: str) -> None:
        import json
        try:
            data = json.loads(payload) if payload.strip() else {}
        except ValueError:
            data = {"slug": payload.strip()}
        result: dict = {"command": cmd, "ok": True}
        try:
            if not isinstance(data, dict):
                raise JobError("Send a JSON object, for example {\"slug\": \"hill-sunset\"}")
            if cmd == "schedule":
                job = self.job_from_fields(data)
                self.store.upsert(job)
                result.update(slug=job.slug, start=job.start, repeat=job.repeat)
                log.info("Scheduled %s (%s, start %s)", job.slug, job.repeat, job.start)
            elif cmd == "render":
                self._spawn(self.render_job(data["slug"], camera=data.get("camera")))
                result["slug"] = data["slug"]
            elif cmd in ("cancel", "delete", "enable", "disable"):
                await self._job_action(data["slug"], cmd)
                result["slug"] = data["slug"]
            elif cmd == "reload":
                self.store.load()
            else:
                raise JobError(f"Unknown command {cmd!r}")
        except Exception as e:  # noqa: BLE001  (whatever was sent, it gets an answer)
            expected = isinstance(e, (JobError, ParseError, KeyError))
            result.update(ok=False, error=str(e) if expected else f"{type(e).__name__}: {e}")
            log.error("Command %s failed: %s", cmd, result["error"])
        await self.bridge.publish(f"{naming.TOPIC_ROOT}/cmd/result", result)
        await self.publish_jobs()
        await self.publish_states()

    async def _job_action(self, slug: str, action: str) -> None:
        if slug not in self.store.jobs and action != "cancel":
            raise JobError(f"No job {slug!r}")
        if action == "cancel":
            runs = self.runs_of(slug)
            if not runs:
                raise JobError(f"{slug!r} is not running")
            for run in runs:
                run.cancel()
            log.info("[%s] cancel requested", slug)
        elif action == "delete":
            for run in self.runs_of(slug):
                run.cancel()
            self.store.remove(slug)
        elif action in ("enable", "disable"):
            self.store.set_enabled(slug, action == "enable")

    async def handle_job_cmd(self, slug_action: str, payload: str) -> None:
        obj, action = slug_action.split("/")
        slug = next((s for s in self.store.jobs if oid(s) == obj), obj)
        try:
            if action == "enabled":
                await self._job_action(slug, "enable" if payload.upper() == "ON" else "disable")
            elif action in ("cancel", "delete"):
                await self._job_action(slug, action)
            elif action == "render":
                self._spawn(self.render_job(slug))
        except JobError as e:
            log.error("%s", e)
        await self.publish_jobs()
        await self.publish_states()

    # ----------------------------------------------------------------- form
    async def handle_form(self, field: str, value: str) -> None:
        f = self.form.data
        if field == "submit":
            await self._submit_form()
        elif field in SWITCH_FIELDS:
            f[field] = value.upper() == "ON"
        elif field in f:
            f[field] = value
        self.form.save()
        await self.publish_form()

    def form_estimate(self) -> dict:
        return self.estimate_for(self.form.data)

    def estimate_for(self, fields: dict, edit_slug: str | None = None) -> dict:
        """Estimate + resolved start + the name/slug a job built from these fields would get."""
        preset = PRESETS.get(str(fields.get("preset") or "").lower(), {})
        f = {k: (fields.get(k) if fields.get(k) not in (None, "") else preset.get(k, JOB_DEFAULTS[k]))
             for k in JOB_DEFAULTS}
        cams = self.cameras_from_fields(fields)
        bad = [c for c in cams if c not in self.grabbers]
        if not cams or bad:
            msg = "Pick at least one camera" if not cams else f"Unknown camera {', '.join(bad)}"
            return {"summary": f"⚠ {msg}", "valid": False, "error": msg}
        try:
            dur = parse_duration(f["duration"])
            interval = parse_rate(f["rate"], self.opts.playback_fps)
            spec = parse_start(f["start"])
            if f["repeat"] == "daily" and spec.kind not in ("clock", "sun"):
                raise ParseError("Daily jobs need a clock time (16:00, 00:00Z) or sunrise/sunset start")
            if f["output"] == "video" and dur <= 0:
                raise ParseError("A video needs a duration above 0")
        except ParseError as e:
            return {"summary": f"⚠ {e}"[:255], "valid": False, "error": str(e)}
        per_cam = []
        for cam in cams:
            measured = self.grabbers[cam].stats.avg_bytes or self.stats.data["avg_frame_bytes"].get(cam)
            per_cam.append(estimate(dur, interval, self.opts.playback_fps, self.opts.max_bitrate_mbps,
                                    measured or DEFAULT_FRAME_BYTES, bool(measured), truthy(f["keep_frames"]),
                                    f["output"], typical_bps=self.stats.data["video_bps"].get(cam)))
        est = dict(per_cam[0])
        if len(cams) > 1:
            for k in ("video_max_bytes", "frames_total_bytes", "disk_bytes_written_max"):
                est[k] = sum(e[k] for e in per_cam)
            if all(e.get("video_typical_bytes") for e in per_cam):
                est["video_typical_bytes"] = sum(e["video_typical_bytes"] for e in per_cam)
            est["summary"] = (f"{len(cams)} cameras, each: {per_cam[0]['summary']} · "
                              f"all together max {fmt_bytes(est['disk_bytes_written_max'])}")
        est["cameras"] = cams
        when = ""
        try:
            if spec.kind == "now":
                when = "now"
            elif f["repeat"] == "none":
                when = self.clock.resolve_once(spec, datetime.now(UTC)).astimezone(self.clock.tz) \
                    .strftime("%a %Y-%m-%d %H:%M:%S %Z")
            else:
                probe = Job(slug="probe", name="probe", cameras=cams, start=f["start"], repeat="daily",
                            days=list(fields.get("days") or []), duration=f["duration"], rate=f["rate"],
                            output=f["output"])
                validate(probe, cams, self.opts.playback_fps)
                nxt = self.clock.next_occurrence(probe, datetime.now(UTC))
                when = nxt.astimezone(self.clock.tz).strftime("next %a %Y-%m-%d %H:%M:%S %Z") if nxt else "never"
        except JobError as e:
            when = f"? ({e})"
        try:   # what the job would be called, and the file names it will write
            preview = self.job_from_fields(dict(fields), edit_slug=edit_slug)
            est.update(will_be_named=preview.name, will_use_slug=preview.slug)
            now = datetime.now(UTC)
            occ = (self.clock.once_datetime(preview) if preview.repeat == "none"
                   else self.clock.next_occurrence(preview, now))
            if occ is not None:
                base = f"{preview.slug}__{cams[0]}__{occ.astimezone(UTC):%Y%m%dT%H%M%SZ}"
                more = f" (+ the same for {', '.join(cams[1:])})" if len(cams) > 1 else ""
                if preview.output == "video":
                    est["file_name"] = f"{base}.mp4"
                    est["file_more"] = more
                if preview.saves_frames:
                    est["frames_name"] = f"{base}.jpg"           # the first frame; one file per frame time
                    est["frames_files"] = preview.frames_planned
                    est["frames_more"] = more
        except (JobError, ParseError) as e:
            est.update(will_be_named=None, will_use_slug=None, name_error=str(e))
        est["warnings"] = self._space_warnings(est)
        est.update(valid=True, starts=when, rate=describe_rate(interval, self.opts.playback_fps),
                   duration=format_duration(dur), free_space_gb=round(free_gb(self.paths.root), 2),
                   last_submit=self.last_submit)
        return est

    def _space_warnings(self, est: dict) -> list[str]:
        """What the form should say about disk space."""
        free, o = free_gb(self.paths.root), self.opts
        if free < o.min_free_gb_start:
            return [f"Only {free:.1f} GB is free. Jobs don't start below {o.min_free_gb_start:g} GB "
                    f"(min_free_gb_start in the app's configuration)."]
        needed = (est.get("video_typical_bytes") or 0) + (est.get("frames_total_bytes") or 0)
        if free - needed / 1e9 < o.min_free_gb_running:
            return [f"This job may stop early: it needs about {fmt_bytes(needed)}, {free:.1f} GB is free, and jobs stop "
                    f"below {o.min_free_gb_running:g} GB."]
        return []

    def job_status(self, job: Job, next_start: datetime | None) -> str:
        if self.runs_of(job.slug):
            return "running"
        if not job.usable_cameras:
            return "needs_attention"
        return "disabled" if not job.enabled else "scheduled" if next_start else "idle"

    def next_start(self, job: Job, now: datetime) -> datetime | None:
        try:
            return self.clock.next_occurrence(job, now) if job.usable_cameras else None
        except JobError:
            return None

    async def after_change(self) -> None:
        await self.publish_jobs()
        await self.publish_states()

    async def _submit_form(self) -> None:
        f = self.form.data
        try:
            job = self.job_from_fields({k: f[k] for k in FORM_DEFAULTS})
            self.store.upsert(job)
            self.last_submit = f"✔ {job.slug} scheduled ({job.start})"
            f.update(name="", slug="")
            self.form.save()
            log.info("Form scheduled %s", job.slug)
        except (JobError, ParseError) as e:
            self.last_submit = f"✘ {e}"
            log.error("Form submit failed: %s", e)
        await self.publish_jobs()
        await self.publish_form()
        await self.publish_states()

    # ----------------------------------------------------------- publishing
    async def publish_all_discovery(self) -> None:
        b = self.bridge
        r = naming.TOPIC_ROOT
        # global sensors
        await b.discover("sensor", "active_jobs", "Active jobs", {
            "state_topic": b.state_topic("active_jobs"), "json_attributes_topic": b.attr_topic("active_jobs"),
            "icon": "mdi:camera-burst", "state_class": "measurement"})
        await b.discover("sensor", "jobs", "Jobs", {
            "state_topic": b.state_topic("jobs"), "json_attributes_topic": b.attr_topic("jobs"),
            "icon": "mdi:calendar-clock"})
        await b.discover("sensor", "next_job", "Next job", {
            "state_topic": b.state_topic("next_job"), "json_attributes_topic": b.attr_topic("next_job"),
            "device_class": "timestamp", "icon": "mdi:clock-start"})
        await b.discover("sensor", "free_space", "Free space", {
            "state_topic": b.state_topic("free_space"), "unit_of_measurement": "GB",
            "device_class": "data_size", "state_class": "measurement", "suggested_display_precision": 1,
            "icon": "mdi:harddisk"})
        await b.discover("sensor", "cleanup_pending", "Clean-up waiting for confirmation", {
            "state_topic": b.state_topic("cleanup_pending"), "json_attributes_topic": b.attr_topic("cleanup_pending"),
            "icon": "mdi:delete-clock", "unit_of_measurement": "runs", "state_class": "measurement"})
        await b.discover("sensor", "last_video", "Last video", {
            "state_topic": b.state_topic("last_video"), "json_attributes_topic": b.attr_topic("last_video"),
            "icon": "mdi:filmstrip"})
        # cameras
        for c in self.opts.cameras:
            o = oid(c.id)
            await b.discover("sensor", f"{o}_status", f"{c.name} status", {
                "state_topic": b.state_topic(f"{o}_status"), "json_attributes_topic": b.attr_topic(f"{o}_status"),
                "icon": "mdi:cctv"})
            await b.discover("sensor", f"{o}_frame_size", f"{c.name} average frame size", {
                "state_topic": b.state_topic(f"{o}_frame_size"), "unit_of_measurement": "kB",
                "device_class": "data_size", "state_class": "measurement", "entity_category": "diagnostic"})
            await b.discover("button", f"{o}_retry_login", f"{c.name} retry camera login", {
                "command_topic": f"{r}/camera/{o}/retry_login/set", "payload_press": "PRESS",
                "icon": "mdi:lock-reset", "entity_category": "config"})
            await b.discover("sensor", f"{o}_snapshot_time", f"{c.name} snapshot time", {
                "state_topic": b.state_topic(f"{o}_snapshot_time"), "unit_of_measurement": "ms",
                "device_class": "duration", "state_class": "measurement", "entity_category": "diagnostic"})
        # form
        ft = lambda fld: f"{r}/form/{fld}"  # noqa: E731
        await b.discover("select", "form_camera", "New job: camera", {
            "command_topic": ft("camera") + "/set", "state_topic": ft("camera"),
            "options": [c.id for c in self.opts.cameras] + [ALL_CAMERAS], "icon": "mdi:cctv"})
        await b.undiscover("form_preset")          # removed in 0.5
        await b.publish(f"homeassistant/select/{naming.ID}/form_preset/config", "", retain=True)
        await b.discover("select", "form_repeat", "New job: repeat", {
            "command_topic": ft("repeat") + "/set", "state_topic": ft("repeat"),
            "options": ["none", "daily"], "icon": "mdi:repeat"})
        await b.discover("select", "form_output", "New job: output", {
            "command_topic": ft("output") + "/set", "state_topic": ft("output"),
            "options": ["video", "frames"], "icon": "mdi:file-video"})
        labels = {"start": ("Start (now, 16:00, 2026-12-05 16:00, 00:00Z, sunset-45m)", "mdi:clock-start"),
                  "duration": ("Duration (hh:mm:ss)", "mdi:timer-sand"),
                  "rate": ("Rate (x300, or an interval like 10s)", "mdi:speedometer"),
                  "name": ("Name (blank = automatic)", "mdi:rename"),
                  "slug": ("Slug (blank = from name)", "mdi:identifier"),
                  "keep_runs": ("Keep newest N runs (blank = all)", "mdi:delete-clock"),
                  "keep_days": ("Keep runs newer than N days (blank = all)", "mdi:delete-clock"),
                  "keep_gb": ("Keep newest runs up to N GB (blank = all)", "mdi:delete-clock")}
        for fld, (label, icon) in labels.items():
            await b.discover("text", f"form_{fld}", f"New job: {label}", {
                "command_topic": ft(fld) + "/set", "state_topic": ft(fld), "max": 255, "icon": icon})
        switches = {"keep_frames": ("keep frames", "mdi:image-multiple"),
                    "notify_finished": ("notify when finished", "mdi:bell-check"),
                    "notify_failed": ("notify when failed", "mdi:bell-alert"),
                    "protected": ("protected (never delete)", "mdi:shield-lock"),
                    "series_rolling_ok": ("I understand keep rules trim the frames video", "mdi:check")}
        for fld, (label, icon) in switches.items():
            await b.discover("switch", f"form_{fld}", f"New job: {label}", {
                "command_topic": ft(fld) + "/set", "state_topic": ft(fld), "icon": icon})
        await b.discover("sensor", "form_estimate", "New job: estimate", {
            "state_topic": ft("estimate"), "json_attributes_topic": ft("estimate") + "/attr",
            "icon": "mdi:calculator-variant"})
        await b.discover("button", "form_submit", "New job: schedule", {
            "command_topic": ft("submit") + "/set", "payload_press": "PRESS", "icon": "mdi:calendar-plus"})
        self._published_jobs.clear()
        await self.publish_jobs()
        await self.publish_form()
        await self.publish_states()

    async def publish_form(self) -> None:
        if not self.bridge or not self.bridge.connected.is_set():
            return
        b, f, r = self.bridge, self.form.data, naming.TOPIC_ROOT
        for k in ("camera", "repeat", "output") + TEXT_FIELDS:
            await b.publish(f"{r}/form/{k}", str(f[k]), retain=True)
        for k in SWITCH_FIELDS:
            await b.publish(f"{r}/form/{k}", "ON" if f[k] else "OFF", retain=True)
        est = self.form_estimate()
        await b.publish(f"{r}/form/estimate", est["summary"][:255], retain=True)
        await b.publish(f"{r}/form/estimate/attr", est, retain=True)

    async def publish_jobs(self) -> None:
        if not self.bridge or not self.bridge.connected.is_set():
            return
        b = self.bridge
        current = {oid(s): j for s, j in self.store.jobs.items()}
        for gone in self._published_jobs - set(current):
            await b.undiscover(*(f"job_{gone}{x}" for x in ("", "_enabled", "_cancel", "_render", "_delete")))
            for t in (b.state_topic(f"job_{gone}"), b.attr_topic(f"job_{gone}"),
                      b.state_topic(f"job_{gone}_enabled")):
                await b.publish(t, "", retain=True)     # clear retained state of removed jobs
        for o, job in current.items():
            if o not in self._published_jobs:
                jt = f"{naming.TOPIC_ROOT}/job/{o}"
                await b.discover("sensor", f"job_{o}", job.name, {
                    "state_topic": b.state_topic(f"job_{o}"), "json_attributes_topic": b.attr_topic(f"job_{o}"),
                    "icon": "mdi:camera-timer"})
                await b.discover("switch", f"job_{o}_enabled", f"{job.name} enabled", {
                    "command_topic": f"{jt}/enabled/set", "state_topic": b.state_topic(f"job_{o}_enabled"),
                    "entity_category": "config"})
                await b.discover("button", f"job_{o}_cancel", f"{job.name} stop current run", {
                    "command_topic": f"{jt}/cancel/set", "payload_press": "PRESS", "icon": "mdi:stop"})
                if job.saves_frames:
                    await b.discover("button", f"job_{o}_render", f"{job.name} make video from frames", {
                        "command_topic": f"{jt}/render/set", "payload_press": "PRESS", "icon": "mdi:movie-roll"})
                await b.discover("button", f"job_{o}_delete", f"{job.name} delete job", {
                    "command_topic": f"{jt}/delete/set", "payload_press": "PRESS", "icon": "mdi:delete",
                    "entity_category": "config", "enabled_by_default": False})
        self._published_jobs = set(current)
        now = datetime.now(UTC)
        for o, job in current.items():
            runs = self.runs_of(job.slug)
            nxt = self.next_start(job, now)
            state = self.job_status(job, nxt)
            attrs = {**job.to_dict(), "missing_cameras": job.missing_cameras, "next_start": iso(nxt), "rate_described":
                     describe_rate(job.interval_s, self.opts.playback_fps),
                     "frames_planned": job.frames_planned,
                     "video_seconds": round(job.frames_planned / self.opts.playback_fps, 3)
                     if job.output == "video" else 0,
                     "runs": [r.summary() for r in runs],
                     "render_schedule": job.render_schedule,
                     "rendering": [c for c in job.cameras if rk(job.slug, c) in self.rendering],
                     "last_render": {c: self.state.data.get("renders", {}).get(rk(job.slug, c))
                                     for c in job.cameras},
                     "last": next((h for h in reversed(self.history.data["runs"])
                                   if h["slug"] == job.slug), None)}
            await b.publish(b.state_topic(f"job_{o}"), state, retain=True)
            await b.publish(b.attr_topic(f"job_{o}"), attrs, retain=True)
            await b.publish(b.state_topic(f"job_{o}_enabled"), "ON" if job.enabled else "OFF", retain=True)

    async def publish_states(self) -> None:
        if not self.bridge or not self.bridge.connected.is_set():
            return
        b = self.bridge
        now = datetime.now(UTC)
        runs = [r.summary() for r in self.runs.values()]
        await b.publish(b.state_topic("active_jobs"), str(len(runs)), retain=True)
        await b.publish(b.attr_topic("active_jobs"), {"runs": runs}, retain=True)
        await b.publish(b.state_topic("jobs"), str(len(self.store.jobs)), retain=True)
        await b.publish(b.attr_topic("jobs"), {"errors": self.store.errors, "file": str(self.store.path),
                                               "slugs": list(self.store.jobs)}, retain=True)
        upcoming = []
        for j in self.store.jobs.values():
            if j.enabled and not self.runs_of(j.slug):
                if n := self.next_start(j, now):
                    upcoming.append((n, j))
        if upcoming:
            n, j = min(upcoming, key=lambda x: x[0])
            await b.publish(b.state_topic("next_job"), iso(n), retain=True)
            await b.publish(b.attr_topic("next_job"), {"slug": j.slug, "name": j.name, "cameras": j.cameras},
                            retain=True)
        else:
            await b.publish(b.state_topic("next_job"), "None", retain=True)
        await b.publish(b.state_topic("free_space"), f"{free_gb(self.paths.root):.2f}", retain=True)
        try:
            cv = self.cleanup_view()
            waiting = [p for p in cv["pending"] if p["needs_confirmation"]]
            await b.publish(b.state_topic("cleanup_pending"), str(len(waiting)), retain=True)
            await b.publish(b.attr_topic("cleanup_pending"), {
                "bytes": sum(p["bytes"] for p in waiting), "auto_delete": cv["auto_delete"],
                "automatic_next": len(cv["pending"]) - len(waiting),
                "jobs": sorted({p["slug"] for p in waiting}), "last": cv["last"]}, retain=True)
        except OSError as e:
            log.warning("Could not list files for clean-up: %s", e)
        for cid, g in self.grabbers.items():
            s, o = g.stats, oid(cid)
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
            await b.publish(b.state_topic(f"{o}_status"), status, retain=True)
            await b.publish(b.attr_topic(f"{o}_status"), {
                "check": g.check, "checked_at": iso(g.check_at), "host": g.opt.host,
                "active_jobs": sorted(s.active_jobs), "frames_ok": s.frames_ok, "failures": s.failures,
                "consecutive_failures": s.consecutive_failures, "last_ok": iso(s.last_ok),
                "last_error": g.auth_failed or s.last_error,
                "resolution": f"{s.resolution[0]}x{s.resolution[1]}" if s.resolution else None,
                "avg_snapshot_ms": round(s.avg_latency_ms), "max_snapshot_ms": round(s.max_latency_ms)},
                retain=True)
            avg = s.avg_bytes or self.stats.data["avg_frame_bytes"].get(cid)
            if avg:
                await b.publish(b.state_topic(f"{o}_frame_size"), f"{avg / 1000:.0f}", retain=True)
            if s.frames_ok:
                await b.publish(b.state_topic(f"{o}_snapshot_time"), f"{s.avg_latency_ms:.0f}", retain=True)

    async def _publish_loop(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(10)
            tick += 1
            try:
                await self.publish_states()
                if tick % 6 == 0:                 # once a minute: job states, estimate, stats
                    await self.publish_jobs()
                    await self.publish_form()
                    for cid in self.grabbers:
                        if self.grabbers[cid].stats.active_jobs:
                            self._persist_stats(cid)
            except Exception as e:  # noqa: BLE001
                self._log_problem("publish", "Couldn't update the MQTT entities", e)
