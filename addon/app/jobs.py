"""Job definitions, the jobs.yaml store, and schedule maths."""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from astral import Observer
from astral.sun import sun

from . import naming
from .parse import (PRESETS, ParseError, StartSpec, frame_count, parse_duration, parse_rate,
                    parse_start)

log = logging.getLogger(__name__)
SLUG_RE = re.compile(r"^[a-z0-9-]+$")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
UTC = timezone.utc


@dataclass
class Job:
    slug: str
    name: str = ""
    cameras: list[str] = field(default_factory=list)   # one Run per camera, each on its own
    start: str = "now"
    repeat: str = "none"           # none | daily
    days: list[str] = field(default_factory=list)  # empty = every day
    duration: str = "01:00:00"
    rate: str = "x300"
    keep_frames: bool = False
    output: str = "video"          # video | frames
    render: str = "auto"           # frames -> video: auto (weekly for frames jobs, else off) | off | weekly | monthly
    enabled: bool = True
    notify_finished: bool = True   # passed to automations as "notify" on timelapse_finished
    notify_failed: bool = True     # ... and on timelapse_failed
    protected: bool = False        # the app never deletes this job's files (retention or delete buttons)
    keep_runs: int | None = None   # retention: keep the newest N runs
    keep_days: float | None = None # retention: keep runs newer than N days
    keep_gb: float | None = None   # retention: keep the newest runs up to N GB
    series_rolling_ok: bool = False  # acknowledged: retention also trims the series video's frames

    # derived, filled by validate()
    _start: StartSpec | None = field(default=None, repr=False, compare=False)
    _duration_s: int = field(default=0, repr=False, compare=False)
    _interval_s: float = field(default=0.0, repr=False, compare=False)

    @property
    def duration_s(self) -> int:
        return self._duration_s

    @property
    def interval_s(self) -> float:
        return self._interval_s

    @property
    def start_spec(self) -> StartSpec:
        return self._start

    @property
    def render_schedule(self) -> str:
        """Effective automatic render schedule (on-demand renders are always possible)."""
        if self.render == "auto":
            return "weekly" if self.output == "frames" else "off"
        return self.render

    @property
    def saves_frames(self) -> bool:
        return self.output == "frames" or self.keep_frames

    @property
    def has_retention(self) -> bool:
        return any(v is not None for v in (self.keep_runs, self.keep_days, self.keep_gb))

    @property
    def retention_signature(self) -> str:
        """Changes whenever the rules change (a changed rule needs a new confirmation)."""
        return f"runs={self.keep_runs};days={self.keep_days};gb={self.keep_gb}"

    @property
    def frames_planned(self) -> int:
        return frame_count(self._duration_s, self._interval_s)

    def to_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if not k.startswith("_")}
        if not d["days"]:
            d.pop("days")
        if d["render"] == "auto":
            d.pop("render")
        for k in ("keep_runs", "keep_days", "keep_gb"):
            if d[k] is None:
                d.pop(k)
        if not d["series_rolling_ok"]:
            d.pop("series_rolling_ok")
        return d


class JobError(ValueError):
    pass


def job_from_dict(d: dict) -> Job:
    """Build a Job from a jobs.yaml entry or form fields. Reads the 0.4 format too (single
    `camera:`); job_is_legacy() tells whether an entry needs migrating."""
    d = dict(d)
    if d.get("output") == "clip":
        raise JobError(f"Job {d.get('slug')}: real-time clips were removed in 0.5.0; "
                       f"change output to video or frames, or delete this job")
    if "camera" in d:
        cam = d.pop("camera")
        if "cameras" not in d:
            d["cameras"] = [cam] if cam else []
    if isinstance(d.get("cameras"), str):
        d["cameras"] = [c.strip() for c in d["cameras"].split(",") if c.strip()]
    known = {f for f in Job.__dataclass_fields__ if not f.startswith("_")}
    unknown = set(d) - known
    if unknown:
        raise JobError(f"Unknown job field(s): {', '.join(sorted(unknown))}")
    try:
        return Job(**{k: d[k] for k in d})
    except TypeError as e:
        raise JobError(str(e)) from None


def job_is_legacy(d: dict) -> bool:
    return isinstance(d, dict) and "camera" in d and "cameras" not in d


def migrate_legacy(d: dict) -> dict:
    """0.4 -> 0.5 defaults: still-frame series (daily frames jobs) don't notify when they finish
    and are protected from deletion; everything else notifies and is unprotected."""
    out = dict(d)
    cam = out.pop("camera", None)
    out = {"slug": out.pop("slug", None), "name": out.pop("name", ""), "cameras": [cam] if cam else [], **out}
    series = out.get("output") == "frames" and out.get("repeat") == "daily"
    out.setdefault("notify_finished", not series)
    out.setdefault("notify_failed", True)
    out.setdefault("protected", series)
    return out


def _opt_number(job: Job, name: str, cast, minimum: float) -> None:
    v = getattr(job, name)
    if v in (None, "", 0, "0"):
        setattr(job, name, None)
        return
    try:
        v = cast(v)
    except (TypeError, ValueError):
        raise JobError(f"Job {job.slug}: {name} must be a number") from None
    if v < minimum:
        raise JobError(f"Job {job.slug}: {name} must be at least {minimum:g}")
    setattr(job, name, v)


def validate(job: Job, camera_ids: list[str], fps: int) -> Job:
    if not SLUG_RE.match(job.slug or ""):
        raise JobError(f"Slug {job.slug!r} must use only a-z, 0-9 and '-'")
    if not job.name:
        job.name = job.slug
    cams = []
    for c in job.cameras or []:
        if c not in cams:
            cams.append(c)
    job.cameras = cams
    if not cams:
        raise JobError(f"Job {job.slug}: pick at least one camera")
    unknown = [c for c in cams if c not in camera_ids]
    if unknown:
        raise JobError(f"Job {job.slug}: unknown camera(s) {', '.join(unknown)} (have {', '.join(camera_ids)})")
    if job.repeat not in ("none", "daily"):
        raise JobError(f"Job {job.slug}: repeat must be none or daily")
    if job.output not in ("video", "frames"):
        raise JobError(f"Job {job.slug}: output must be video or frames")
    if job.render not in ("auto", "off", "weekly", "monthly"):
        raise JobError(f"Job {job.slug}: render must be auto, off, weekly or monthly")
    for b in ("keep_frames", "enabled", "notify_finished", "notify_failed", "protected", "series_rolling_ok"):
        setattr(job, b, bool(getattr(job, b)))
    _opt_number(job, "keep_runs", int, 1)
    _opt_number(job, "keep_days", float, 0.01)
    _opt_number(job, "keep_gb", float, 0.01)
    job.days = [str(x).lower()[:3] for x in (job.days or [])]
    bad = [x for x in job.days if x not in DAYS]
    if bad:
        raise JobError(f"Job {job.slug}: unknown day(s) {bad}; use mon..sun")
    try:
        job._start = parse_start(job.start)
        job._duration_s = parse_duration(job.duration)
        job._interval_s = parse_rate(job.rate, fps)
    except ParseError as e:
        raise JobError(f"Job {job.slug}: {e}") from None
    if job.repeat == "daily" and job._start.kind not in ("clock", "sun"):
        raise JobError(f"Job {job.slug}: a daily job needs a clock time or sunrise/sunset start")
    if job.output == "video" and job._duration_s <= 0:
        raise JobError(f"Job {job.slug}: a video needs a duration above 0")
    if job.repeat == "daily" and job._duration_s >= 86400:
        raise JobError(f"Job {job.slug}: a daily job must be shorter than 24 h")
    if job.has_retention and job.saves_frames and not job.series_rolling_ok:
        raise JobError(SERIES_ACK_MSG.format(slug=job.slug))
    return job


SERIES_ACK_MSG = ("Job {slug}: keep rules delete old frames too, so the video made from this job's frames "
                  "will only cover the frames that are kept. Tick \"I understand\" (series_rolling_ok: true) "
                  "to save it, or remove the keep rules.")


# ------------------------------------------------------------------ schedule
class Clock:
    """Time-zone and sun knowledge shared by the scheduler."""

    def __init__(self, tz_name: str, latitude: float | None, longitude: float | None):
        self.tz: tzinfo = ZoneInfo(tz_name)
        self.observer = Observer(latitude, longitude) if latitude is not None else None

    def sun_event(self, d: date, event: str) -> datetime | None:
        if self.observer is None:
            return None
        try:
            return sun(self.observer, date=d, tzinfo=self.tz)[event].astimezone(UTC)
        except ValueError:          # sun never rises/sets that day
            return None

    def resolve_once(self, spec: StartSpec, now: datetime) -> datetime:
        """Turn a one-time start spec into a concrete UTC datetime."""
        if spec.kind == "now":
            # next whole second, so the scheduler's next tick catches the very first frame
            return (now.astimezone(UTC) + timedelta(seconds=1)).replace(microsecond=0)
        if spec.kind == "datetime":
            tz = UTC if spec.utc else self.tz
            return datetime.combine(spec.day, spec.clock, tz).astimezone(UTC)
        # clock / sun: the next occurrence after now
        for occ in self._candidates(spec, [], now, days_back=0, days_fwd=2):
            if occ > now:
                return occ
        raise JobError("Could not resolve a start time (is the location set for sun times?)")

    def _candidates(self, spec: StartSpec, days: list[str], now: datetime,
                    days_back: int, days_fwd: int) -> list[datetime]:
        out = []
        base_tz = UTC if (spec.kind == "clock" and spec.utc) else self.tz
        today = now.astimezone(base_tz).date()
        for delta in range(-days_back, days_fwd + 1):
            d = today + timedelta(days=delta)
            if days and DAYS[d.weekday()] not in days:
                continue
            if spec.kind == "clock":
                out.append(datetime.combine(d, spec.clock, base_tz).astimezone(UTC))
            elif spec.kind == "sun":
                ev = self.sun_event(d, spec.event)
                if ev is not None:
                    out.append(ev + timedelta(seconds=spec.offset_s))
        return sorted(out)

    def once_datetime(self, job: Job) -> datetime:
        spec = job.start_spec
        if spec.kind != "datetime":
            raise JobError(f"Job {job.slug}: one-time start was not resolved to a date")
        return datetime.combine(spec.day, spec.clock, UTC if spec.utc else self.tz).astimezone(UTC)

    def latest_occurrence(self, job: Job, now: datetime) -> datetime | None:
        """Most recent scheduled start at or before now."""
        if job.repeat == "none":
            occ = self.once_datetime(job)
            return occ if occ <= now else None
        past = [o for o in self._candidates(job.start_spec, job.days, now, 8, 1) if o <= now]
        return past[-1] if past else None

    def next_occurrence(self, job: Job, now: datetime) -> datetime | None:
        if job.repeat == "none":
            occ = self.once_datetime(job)
            return occ if occ > now else None
        fut = [o for o in self._candidates(job.start_spec, job.days, now, 0, 9) if o > now]
        return fut[0] if fut else None


# --------------------------------------------------------------------- store
HEADER = f"""\
# {naming.APP_NAME} jobs. Edit freely: the app reloads this file within 5 seconds.
# Changes made from Home Assistant are written back here (comments are not kept).
#
# slug        a-z 0-9 - only; used in file names
# name        any friendly text
# cameras     camera ids from the app configuration: [front] or [front, back]
#             (each camera records its own video/frames, independently)
# start       one-time: "2026-12-05 16:00", "2026-12-05 00:00Z"
#             daily:    "16:00", "00:00Z" (UTC), "sunset-45m", "sunrise+10m"
# repeat      none | daily        days: [mon, tue, ...] (optional, daily only)
# duration    hh:mm:ss ("0" = one frame per occurrence)
# rate        preset ({', '.join(PRESETS)}), x300, or an interval like 10s
# output      video | frames
# keep_frames also save every frame of a video job
# render      auto | off | weekly | monthly: turn this job's saved frames into one video in series/
#             (auto = weekly for frames jobs, off otherwise; a render can always be started by hand)
# notify_finished / notify_failed   passed to your automations as `notify` in the event data
# protected   true = the app never deletes this job's files
# keep_runs / keep_days / keep_gb   optional retention (a run is deleted when any limit is exceeded;
#             runs marked Keep and protected jobs are never deleted). Jobs that save frames also
#             need series_rolling_ok: true (the series video then only covers the kept frames).
"""


class JobStore:
    def __init__(self, path: Path, camera_ids: list[str], fps: int, clock: Clock):
        self.path = path
        self.clock = clock
        self.camera_ids = camera_ids
        self.fps = fps
        self.jobs: dict[str, Job] = {}
        self.errors: list[str] = []
        self._mtime: float | None = None
        self._invalid_raw: list = []   # entries that failed validation are kept verbatim on rewrite
        if not path.exists():
            self._write([])
        self.load()

    def load(self) -> bool:
        """(Re)read the file. Returns True if the job set changed."""
        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            self.errors = [f"Can't read {self.path.name}: {e}"]
            log.error(self.errors[0])
            return False
        self._mtime = self.path.stat().st_mtime
        new: dict[str, Job] = {}
        errors: list[str] = []
        pinned = False
        invalid: list = []
        entries = raw.get("jobs") or []
        migrated = any(job_is_legacy(d) for d in entries)
        if migrated:
            backup = self.path.with_name(self.path.name + ".0.4-backup")
            if not backup.exists():
                shutil.copy2(self.path, backup)
                log.info("jobs.yaml uses the 0.4 format: converting (backup saved as %s)", backup.name)
            entries = [migrate_legacy(d) if job_is_legacy(d) else d for d in entries]
        for d in entries:
            try:
                j = validate(job_from_dict(d), self.camera_ids, self.fps)
                if j.repeat == "none" and j.start_spec.kind != "datetime":
                    # "now", "16:00", "sunset-45m" on a one-time job: pin it to a real date once
                    when = self.clock.resolve_once(j.start_spec, datetime.now(UTC))
                    j.start = when.strftime("%Y-%m-%d %H:%M:%SZ")
                    validate(j, self.camera_ids, self.fps)
                    pinned = True
            except JobError as e:
                errors.append(str(e))
                invalid.append(d)
                continue
            if j.slug in new:
                errors.append(f"Duplicate slug {j.slug!r}; second one ignored")
                invalid.append(d)
                continue
            new[j.slug] = j
        for e in errors:
            log.error("jobs.yaml: %s", e)
        changed = [j.to_dict() for j in new.values()] != [j.to_dict() for j in self.jobs.values()]
        self.jobs, self.errors, self._invalid_raw = new, errors, invalid
        if pinned or migrated:
            self._write(list(self.jobs.values()))
        return changed

    def changed_on_disk(self) -> bool:
        try:
            return self.path.stat().st_mtime != self._mtime
        except OSError:
            return False

    def _write(self, jobs: list[Job]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entries = [j.to_dict() for j in jobs] + list(self._invalid_raw)
        body = yaml.safe_dump({"jobs": entries}, sort_keys=False, allow_unicode=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(HEADER + "\n" + body, encoding="utf-8")
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime

    def upsert(self, job: Job) -> None:
        validate(job, self.camera_ids, self.fps)
        self.jobs[job.slug] = job
        self._write(list(self.jobs.values()))

    def remove(self, slug: str) -> bool:
        if self.jobs.pop(slug, None) is None:
            return False
        self._write(list(self.jobs.values()))
        return True

    def set_enabled(self, slug: str, enabled: bool) -> None:
        self.jobs[slug].enabled = enabled
        self._write(list(self.jobs.values()))
