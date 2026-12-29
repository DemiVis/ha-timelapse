"""What is on disk, per run, and what the keep rules would delete.

A *run* is one occurrence of a job on one camera. Its id is the file stem the run writes:
    <slug>__<camera>__<YYYYMMDDTHHMMSSZ>     (the occurrence, UTC)
Its files are videos/<id>.mp4, posters/<id>.jpg and the frames it saved:
    frames/<slug>__<camera>__<slot time>.jpg  (slot times from the occurrence to its end)
Series videos (series/) are not runs and are never deleted here.

Nothing in this module deletes anything except `delete_run`, which the service only calls for
runs the user confirmed (or rules the user confirmed, with automatic deletion switched on).

Retention per job (any limit exceeded = delete):
  keep_runs  newest N runs, counted per camera
  keep_days  runs whose occurrence is newer than N days
  keep_gb    newest runs up to N GB, counted over all the job's cameras together
Never deleted: runs marked Keep, runs of protected jobs, runs in progress, jobs without rules,
and runs whose job no longer exists.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .jobs import Job
from .runner import Paths
from .storage import why_unreadable

log = logging.getLogger(__name__)
UTC = timezone.utc
NAME_RE = re.compile(r"^([a-z0-9-]+)__([a-z0-9-]+)__(\d{8}T\d{6}Z)$")
UNKNOWN_GAP_S = 1800        # frames of a job we know nothing about: a 30 min gap starts a new run


def parse_ts(t: str) -> datetime:
    return datetime.strptime(t, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


@dataclass
class RunFiles:
    run_id: str
    slug: str
    camera: str
    occurrence: datetime
    video: str | None = None
    video_bytes: int = 0
    poster: str | None = None
    poster_bytes: int = 0
    frames: list[str] = field(default_factory=list)
    frames_bytes: int = 0

    @property
    def bytes(self) -> int:
        return self.video_bytes + self.poster_bytes + self.frames_bytes

    @property
    def thumb(self) -> str | None:
        """The picture that stands for this run: the video's last frame, else its newest saved frame."""
        return f"posters/{self.poster}" if self.poster else f"frames/{self.frames[-1]}" if self.frames else None

    def paths(self, p: Paths) -> list[Path]:
        out = []
        if self.video:
            out.append(p.videos / self.video)
        if self.poster:
            out.append(p.posters / self.poster)
        out += [p.frames / f for f in self.frames]
        return out

    def brief(self) -> dict:
        return {"run_id": self.run_id, "slug": self.slug, "camera": self.camera,
                "occurrence": self.occurrence.isoformat().replace("+00:00", "Z"),
                "video": self.video, "frames": len(self.frames), "bytes": self.bytes, "thumb": self.thumb}


def _scan(folder: Path, suffix: str) -> list[tuple[str, str, str, int]]:
    """(slug, camera, ts, size) for every well-named file in a folder."""
    out = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                if not e.name.endswith(suffix) or not e.is_file():
                    continue
                m = NAME_RE.match(e.name[: -len(suffix)])
                if m:
                    out.append((m.group(1), m.group(2), m.group(3), e.stat().st_size))
    except FileNotFoundError:
        pass
    return out


def build_catalog(paths: Paths, jobs: dict[str, Job], history: list[dict]) -> dict[str, RunFiles]:
    """Every run that has files on disk, keyed by run id."""
    runs: dict[str, RunFiles] = {}

    def get(slug: str, cam: str, t: str) -> RunFiles:
        rid = f"{slug}__{cam}__{t}"
        if rid not in runs:
            runs[rid] = RunFiles(rid, slug, cam, parse_ts(t))
        return runs[rid]

    for slug, cam, t, size in _scan(paths.videos, ".mp4"):
        r = get(slug, cam, t)
        r.video, r.video_bytes = f"{slug}__{cam}__{t}.mp4", size
    for slug, cam, t, size in _scan(paths.posters, ".jpg"):
        r = get(slug, cam, t)
        r.poster, r.poster_bytes = f"{slug}__{cam}__{t}.jpg", size

    # What we know about each slug/camera's runs: known occurrences and their length
    known: dict[tuple[str, str], dict[str, float]] = {}   # occurrence ts -> window seconds
    spacing: dict[str, tuple[float, float]] = {}            # slug -> (duration_s, interval_s)
    for h in history:
        if h.get("duration_s") is not None:
            spacing.setdefault(h["slug"], (float(h["duration_s"]), float(h.get("interval_s") or 0)))
    for slug, j in jobs.items():
        spacing[slug] = (float(j.duration_s), float(j.interval_s))
    for h in history:
        occ = h.get("occurrence")
        if not occ:
            continue
        t = datetime.fromisoformat(occ.replace("Z", "+00:00")).strftime("%Y%m%dT%H%M%SZ")
        dur, iv = spacing.get(h["slug"], (0.0, 0.0))
        known.setdefault((h["slug"], h["camera"]), {})[t] = dur + iv
    for r in runs.values():
        dur, iv = spacing.get(r.slug, (0.0, 0.0))
        known.setdefault((r.slug, r.camera), {})[r.occurrence.strftime("%Y%m%dT%H%M%SZ")] = dur + iv

    frames: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for slug, cam, t, size in _scan(paths.frames, ".jpg"):
        frames.setdefault((slug, cam), []).append((t, size))
    for (slug, cam), items in frames.items():
        items.sort()
        occs = sorted(known.get((slug, cam), {}).items())
        dur, iv = spacing.get(slug, (None, None))
        current: RunFiles | None = None
        last_t: datetime | None = None
        oi = 0
        for t, size in items:
            ft = parse_ts(t)
            # the newest known occurrence at or before this frame, if the frame lies in its window
            while oi + 1 < len(occs) and occs[oi + 1][0] <= t:
                oi += 1
            owner = None
            if occs and occs[oi][0] <= t:
                o_t, window = occs[oi]
                if (ft - parse_ts(o_t)).total_seconds() <= max(window, 0) + 61:
                    owner = get(slug, cam, o_t)
                    current = None
            if owner is None:
                # not a known run: a still-frame job's frame is its own run; otherwise group by gaps
                if dur == 0:
                    owner = get(slug, cam, t)
                else:
                    gap = max(3 * iv, 120.0) if iv else UNKNOWN_GAP_S
                    if current is None or last_t is None or (ft - last_t).total_seconds() > gap:
                        current = get(slug, cam, t)
                    owner = current
            owner.frames.append(f"{slug}__{cam}__{t}.jpg")
            owner.frames_bytes += size
            last_t = ft
    return runs


@dataclass
class Pending:
    run: RunFiles
    reasons: list[str]


def would_delete(jobs: dict[str, Job], catalog: dict[str, RunFiles], keep: set[str],
                 running: set[str], now: datetime) -> dict[str, Pending]:
    """Runs the keep rules would delete now (nothing is deleted here)."""
    out: dict[str, Pending] = {}
    by_job: dict[str, list[RunFiles]] = {}
    for r in catalog.values():
        by_job.setdefault(r.slug, []).append(r)
    for slug, rs in by_job.items():
        job = jobs.get(slug)
        if job is None or job.protected or not job.has_retention:
            continue
        rs = [r for r in rs if r.run_id not in keep and r.run_id not in running]
        rs.sort(key=lambda r: r.occurrence, reverse=True)       # newest first
        reasons: dict[str, list[str]] = {}
        if job.keep_runs:
            per_cam: dict[str, int] = {}
            for r in rs:
                per_cam[r.camera] = per_cam.get(r.camera, 0) + 1
                if per_cam[r.camera] > job.keep_runs:
                    reasons.setdefault(r.run_id, []).append(f"more than {job.keep_runs} runs")
        if job.keep_days:
            cutoff = now - timedelta(days=job.keep_days)
            for r in rs:
                if r.occurrence < cutoff:
                    reasons.setdefault(r.run_id, []).append(f"older than {job.keep_days:g} days")
        if job.keep_gb:
            total = 0
            for r in rs:
                total += r.bytes
                if total > job.keep_gb * 1e9:
                    reasons.setdefault(r.run_id, []).append(f"over {job.keep_gb:g} GB")
        for r in rs:
            if r.run_id in reasons:
                out[r.run_id] = Pending(r, reasons[r.run_id])
    return out


def delete_run(r: RunFiles, paths: Paths) -> int:
    """Delete one run's files. Returns bytes freed."""
    freed = 0
    for p in r.paths(paths):
        try:
            size = p.stat().st_size
            p.unlink()
            freed += size
        except FileNotFoundError:
            pass
    log.info("Deleted run %s (%d files, %.1f MB)", r.run_id, len(r.paths(paths)), freed / 1e6)
    return freed


class Settings:
    """retention.yaml beside jobs.yaml: Keep marks and the confirmation state. Small; rewritten only
    when the user changes something."""

    HEADER = ("# Keep marks and clean-up settings. Managed from the app's page; safe to edit.\n"
              "# auto_delete: after you've confirmed a job's keep rules once, let them delete without asking\n"
              "# keep: runs never deleted by keep rules (ids are the file names without extension)\n")

    def __init__(self, path: Path):
        self.path = path
        self.auto_delete = False
        self.first_delete_confirmed = False
        self.confirmed_rules: dict[str, str] = {}
        self.keep: set[str] = set()
        self.error: str | None = None      # set while the file can't be read: then nothing is selected for deletion
        self.load()

    def load(self) -> None:
        try:
            d = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            confirmed = {str(k): str(v) for k, v in (d.get("confirmed_rules") or {}).items()}
            keep = d.get("keep") or []
            if not isinstance(keep, list):
                raise ValueError("keep must be a list")
        except FileNotFoundError:
            return
        except (OSError, ValueError, AttributeError, yaml.YAMLError) as e:
            self.error = (f"{self.path.name} can't be read, so Keep marks and clean-up settings are missing and nothing "
                          f"is cleaned up. Correct or delete the file, then restart the app. ({why_unreadable(e)})")
            log.error(self.error)
            return
        self.auto_delete = bool(d.get("auto_delete", False))
        self.first_delete_confirmed = bool(d.get("first_delete_confirmed", False))
        self.confirmed_rules = confirmed
        self.keep = {str(x) for x in keep}

    def save(self) -> None:
        if self.error:
            raise OSError(self.error)          # never replace marks that couldn't be read
        body = yaml.safe_dump({"auto_delete": self.auto_delete,
                               "first_delete_confirmed": self.first_delete_confirmed,
                               "confirmed_rules": self.confirmed_rules,
                               "keep": sorted(self.keep)}, sort_keys=False)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(self.HEADER + body, encoding="utf-8")
        os.replace(tmp, self.path)

    def may_auto_delete(self, job: Job) -> bool:
        return (self.auto_delete and self.first_delete_confirmed
                and self.confirmed_rules.get(job.slug) == job.retention_signature)
