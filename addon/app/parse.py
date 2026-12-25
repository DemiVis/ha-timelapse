"""Parsing of the human-friendly fields: durations, rates, start times, presets.

Accepted forms
--------------
duration : "01:30:00" (hh:mm:ss), "90m", "1h30m", "45s", "0" (single frame)
rate     : preset name ("sunset"), "x300" (speed-up at playback fps),
           "10s" / "every 10s" / "2m" / "24h" (capture interval)
start    : "now", "16:00", "16:00:30", "2026-12-05 16:00", "00:00Z",
           "00:00 UTC", "sunset", "sunset-45m", "sunrise+1h"
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time

MIN_INTERVAL_S = 1.0
# The encoder may run above max_bitrate_mbps for short bursts, using a buffer this many
# seconds deep; so the true ceiling of a video is max_bitrate x (seconds + VBV_BUFFER_S).
VBV_BUFFER_S = 2

PRESETS: dict[str, dict] = {
    # name: speed-up (at playback fps), default duration, default start, notes
    "sunset":      {"label": "Sunset",           "rate": "x300", "duration": "01:30:00", "start": "sunset-45m"},
    "sunrise":     {"label": "Sunrise",          "rate": "x300", "duration": "01:30:00", "start": "sunrise-45m"},
    "storm":       {"label": "Storm rolling in", "rate": "x60",  "duration": "01:00:00", "start": "now"},
    "clouds":      {"label": "Clouds",           "rate": "x150", "duration": "02:00:00", "start": "now"},
    "daylight":    {"label": "Full daylight",    "rate": "x900", "duration": "10:00:00", "start": "sunrise"},
    "daily-frame": {"label": "Daily frame (series)", "rate": "24h", "duration": "0", "start": "00:00Z",
                    "repeat": "daily", "output": "frames"},
}
# Rate names still read from older jobs.yaml files, but no longer offered.
RATE_ALIASES = {"rocket": "x60"}


class ParseError(ValueError):
    pass


# ---------------------------------------------------------------- durations
_HMS = re.compile(r"^(\d+):([0-5]?\d):([0-5]?\d)$")
_UNITS = re.compile(r"(\d+(?:\.\d+)?)\s*(h|m|s)")


def parse_duration(text: str | int | float) -> int:
    """Return whole seconds."""
    if isinstance(text, (int, float)):
        if text < 0:
            raise ParseError("Duration cannot be negative")
        return int(text)
    t = str(text).strip().lower()
    if t in ("", "0", "0s"):
        return 0
    m = _HMS.match(t)
    if m:
        h, mi, s = (int(x) for x in m.groups())
        return h * 3600 + mi * 60 + s
    pos, total = 0, 0.0
    for um in _UNITS.finditer(t.replace(" ", "")):
        if um.start() != pos:
            break
        val, unit = float(um.group(1)), um.group(2)
        total += val * {"h": 3600, "m": 60, "s": 1}[unit]
        pos = um.end()
    if pos and pos == len(t.replace(" ", "")):
        return int(round(total))
    raise ParseError(f"Can't read duration {text!r}; use hh:mm:ss, e.g. 01:30:00")


def format_duration(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


# -------------------------------------------------------------------- rates
_SPEEDUP = re.compile(r"^(?:x\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*x)$")


def parse_rate(text: str, fps: int) -> float:
    """Return the capture interval in seconds."""
    t = str(text).strip().lower()
    if t in PRESETS:
        return parse_rate(PRESETS[t]["rate"], fps)
    if t in RATE_ALIASES:
        return parse_rate(RATE_ALIASES[t], fps)
    m = _SPEEDUP.match(t)
    if m:
        speed = float(m.group(1) or m.group(2))
        interval = speed / fps
    else:
        t2 = t[len("every"):].strip() if t.startswith("every") else t
        try:
            interval = float(parse_duration(t2)) if not re.fullmatch(r"\d+(\.\d+)?", t2) else float(t2)
        except ParseError:
            raise ParseError(f"Can't read rate {text!r}; use a preset, x300, or an interval like 10s") from None
    if interval < MIN_INTERVAL_S:
        raise ParseError(f"Rate {text!r} means a frame every {interval:g} s; the minimum is {MIN_INTERVAL_S:g} s")
    return interval


def describe_rate(interval_s: float, fps: int) -> str:
    speed = interval_s * fps
    speed_s = f"{speed:.0f}" if abs(speed - round(speed)) < 1e-9 else f"{speed:g}"
    if interval_s >= 3600 and interval_s % 3600 == 0:
        every = f"{interval_s / 3600:g} h"
    elif interval_s >= 60 and interval_s % 60 == 0:
        every = f"{interval_s / 60:g} min"
    else:
        every = f"{interval_s:g} s"
    return f"x{speed_s} (1 frame every {every})"


# -------------------------------------------------------------- start specs
@dataclass(frozen=True)
class StartSpec:
    kind: str                     # now | clock | datetime | sun
    clock: time | None = None     # for clock / datetime
    day: date | None = None       # for datetime
    utc: bool = False             # clock/datetime given in UTC
    event: str | None = None      # sunrise | sunset
    offset_s: int = 0             # sun offset

    def to_text(self) -> str:
        if self.kind == "now":
            return "now"
        if self.kind == "sun":
            if not self.offset_s:
                return self.event
            sign = "+" if self.offset_s > 0 else "-"
            return f"{self.event}{sign}{_compact(abs(self.offset_s))}"
        z = "Z" if self.utc else ""
        c = self.clock.strftime("%H:%M:%S" if self.clock.second else "%H:%M")
        if self.kind == "clock":
            return f"{c}{z}"
        return f"{self.day.isoformat()} {c}{z}"


def _compact(sec: int) -> str:
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    out = (f"{h}h" if h else "") + (f"{m}m" if m else "") + (f"{s}s" if s else "")
    return out or "0s"


_CLOCK = r"(\d{1,2}):(\d{2})(?::(\d{2}))?"
_UTC_SUFFIX = r"\s*(z|utc)?"
_RE_CLOCK = re.compile(rf"^{_CLOCK}{_UTC_SUFFIX}$")
_RE_DT = re.compile(rf"^(\d{{4}})-(\d{{2}})-(\d{{2}})[ t]{_CLOCK}{_UTC_SUFFIX}$")
_RE_SUN = re.compile(r"^(sunrise|sunset)\s*(?:([+-])\s*(.+))?$")


def parse_start(text: str) -> StartSpec:
    t = str(text or "now").strip().lower()
    if t in ("", "now"):
        return StartSpec("now")
    m = _RE_SUN.match(t)
    if m:
        off = parse_duration(m.group(3)) if m.group(3) else 0
        return StartSpec("sun", event=m.group(1), offset_s=-off if m.group(2) == "-" else off)
    m = _RE_CLOCK.match(t)
    if m:
        return StartSpec("clock", clock=_mk_time(m.group(1), m.group(2), m.group(3)), utc=bool(m.group(4)))
    m = _RE_DT.match(t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            day = date(y, mo, d)
        except ValueError as e:
            raise ParseError(f"Bad date in {text!r}: {e}") from None
        return StartSpec("datetime", day=day, clock=_mk_time(m.group(4), m.group(5), m.group(6)),
                         utc=bool(m.group(7)))
    raise ParseError(f"Can't read start {text!r}; try now, 16:00, 2026-12-05 16:00, 00:00Z or sunset-45m")


def _mk_time(h: str, m: str, s: str | None) -> time:
    try:
        return time(int(h), int(m), int(s or 0))
    except ValueError as e:
        raise ParseError(str(e)) from None


# ----------------------------------------------------------------- estimate
def frame_count(duration_s: int, interval_s: float) -> int:
    """Frames captured at start + k*interval for every k with k*interval < duration.

    A duration of 0 means a single frame.
    """
    if duration_s <= 0:
        return 1
    return max(1, math.ceil(duration_s / interval_s - 1e-9))


def fmt_bytes(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.2f} GB"
    return f"{n / 1e6:.1f} MB"


def estimate(duration_s: int, interval_s: float, fps: int, max_bitrate_mbps: float,
             frame_bytes: float, frame_bytes_measured: bool, keep_frames: bool, output: str,
             typical_bps: float | None = None) -> dict:
    """Size estimate. `typical_bps` is this camera's measured average video bitrate, if known."""
    frames = frame_count(duration_s, interval_s)
    video_s = frames / fps
    video_max = max_bitrate_mbps * 1e6 * (video_s + VBV_BUFFER_S) / 8 if output == "video" else 0.0
    video_typ = min(typical_bps * video_s / 8, video_max) if (typical_bps and output == "video") else None
    frames_total = frames * frame_bytes
    stores_frames = keep_frames or output == "frames"
    parts = [f"{frames:,} frames"]
    if output == "video":
        size = (f"video ~{fmt_bytes(video_typ)} (max {fmt_bytes(video_max)})" if video_typ is not None
                else f"video max {fmt_bytes(video_max)}")
        parts += [f"{video_s:.1f} s video", size]
        if keep_frames:                      # frame storage only matters when frames are saved
            parts.append(f"frames {fmt_bytes(frames_total)}")
    else:
        parts.append(f"frames only, {fmt_bytes(frames_total)}")
    if stores_frames and not frame_bytes_measured:
        parts[-1] += " (frame size not measured yet)"
    return {
        "summary": " · ".join(parts),
        "frames": frames,
        "video_seconds": round(video_s, 3),
        "video_max_bytes": int(video_max),
        "video_typical_bytes": int(video_typ) if video_typ is not None else None,
        "frame_bytes_each": int(frame_bytes),
        "frame_bytes_measured": frame_bytes_measured,
        "frames_total_bytes": int(frames_total),
        "disk_bytes_written_max": int(video_max + (frames_total if stores_frames else 0)),
        "interval_s": interval_s,
        "speedup": round(interval_s * fps, 3),
    }
