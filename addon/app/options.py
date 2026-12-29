"""Load and validate settings.

Inside Home Assistant the Supervisor writes the add-on's Configuration tab to
/data/options.json. For a standalone Docker test, point APP_OPTIONS at a YAML
file with the same fields plus `mqtt:` and `location:` blocks.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ID_RE = re.compile(r"^[a-z0-9-]+$")


class OptionsError(ValueError):
    pass


@dataclass
class CameraOpt:
    id: str
    name: str
    host: str
    username: str = ""           # empty: the camera has no login
    password: str = ""
    port: int = 80
    snapshot_path: str = "/cgi-bin/snapshot.cgi?channel=1"
    auth: str = "digest"  # digest | basic
    https: bool = False

    @property
    def snapshot_url(self) -> str:
        return self.base_url + self.snapshot_path

    @property
    def base_url(self) -> str:
        return f"{'https' if self.https else 'http'}://{self.host}:{self.port}"


@dataclass
class MqttOpt:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None


@dataclass
class LocationOpt:
    latitude: float
    longitude: float
    time_zone: str


@dataclass
class Options:
    cameras: list[CameraOpt]
    playback_fps: int = 30
    max_bitrate_mbps: float = 30.0
    crf: int = 20
    encoder_preset: str = "veryfast"
    encoder_threads: int = 2
    min_free_gb_start: float = 10.0
    min_free_gb_running: float = 5.0
    history_runs: int = 1000             # run records kept for the Runs tab
    log_level: str = "info"
    mqtt: MqttOpt | None = None          # standalone only; add-on asks Supervisor
    location: LocationOpt | None = None  # standalone only; add-on asks HA
    media_root: Path = field(default_factory=lambda: Path(os.environ.get("APP_MEDIA_ROOT", "/media")))
    config_dir: Path = field(default_factory=lambda: Path(os.environ.get("APP_CONFIG_DIR", "/config")))
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("APP_DATA_DIR", "/data")))

    def camera(self, cam_id: str) -> CameraOpt:
        for c in self.cameras:
            if c.id == cam_id:
                return c
        raise KeyError(cam_id)


def running_as_addon() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def _read_raw() -> dict:
    path = os.environ.get("APP_OPTIONS")
    if path:
        p = Path(path)
        text = p.read_text(encoding="utf-8")
        return (yaml.safe_load(text) if p.suffix in (".yaml", ".yml") else json.loads(text)) or {}
    p = Path("/data/options.json")
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    raise OptionsError("No options found: set APP_OPTIONS or run as a Home Assistant add-on")


def parse_options(raw: dict) -> Options:
    cams_raw = raw.get("cameras") or []
    if not cams_raw:
        raise OptionsError("At least one camera is required")
    cams: list[CameraOpt] = []
    seen: set[str] = set()
    for c in cams_raw:
        cid = str(c.get("id", "")).strip()
        if not ID_RE.match(cid):
            raise OptionsError(f"Camera id {cid!r} must use only a-z, 0-9 and '-'")
        if cid in seen:
            raise OptionsError(f"Duplicate camera id {cid!r}")
        seen.add(cid)
        if not c.get("host"):
            raise OptionsError(f"Camera {cid} has no host (IP address) yet")
        if bool(c.get("username")) != bool(c.get("password")):
            raise OptionsError(f"Camera {cid}: fill in both username and password, or neither if it has no login")
        https = bool(c.get("https", False))
        port = int(c.get("port") or 80)
        auth = str(c.get("auth", "digest")).lower()
        if auth not in ("digest", "basic"):
            raise OptionsError(f"Camera {cid}: auth must be digest or basic")
        cams.append(CameraOpt(
            id=cid,
            name=str(c.get("name") or cid),
            host=str(c["host"]),
            port=443 if https and port == 80 else port,      # 80 is pre-filled and never right for https
            https=https,
            username=str(c.get("username") or ""),
            password=str(c.get("password") or ""),
            snapshot_path=str(c.get("snapshot_path") or "/cgi-bin/snapshot.cgi?channel=1"),
            auth=auth,
        ))

    o = Options(cameras=cams)
    for key, cast in (("playback_fps", int), ("max_bitrate_mbps", float), ("crf", int),
                      ("encoder_preset", str), ("encoder_threads", int),
                      ("min_free_gb_start", float), ("min_free_gb_running", float),
                      ("history_runs", int), ("log_level", str)):
        if raw.get(key) is not None:
            setattr(o, key, cast(raw[key]))
    if not 1 <= o.playback_fps <= 120:
        raise OptionsError("playback_fps must be 1-120")
    if o.min_free_gb_running > o.min_free_gb_start:
        raise OptionsError("min_free_gb_running must not exceed min_free_gb_start")

    m = raw.get("mqtt")
    if m:
        o.mqtt = MqttOpt(host=str(m["host"]), port=int(m.get("port", 1883)),
                         username=m.get("username"), password=m.get("password"))
    loc = raw.get("location")
    if loc:
        o.location = LocationOpt(latitude=float(loc["latitude"]), longitude=float(loc["longitude"]),
                                 time_zone=str(loc.get("time_zone", "UTC")))
    return o


def load_options() -> Options:
    return parse_options(_read_raw())
