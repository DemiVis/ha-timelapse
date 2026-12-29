"""Load and validate settings.

Inside Home Assistant the Supervisor writes the add-on's Configuration tab to
/data/options.json. For a standalone Docker test, point APP_OPTIONS at a YAML
file with the same fields plus `mqtt:` and `location:` blocks.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

import yaml

ID_RE = re.compile(r"^[a-z0-9-]+$")
DEFAULT_SNAPSHOT = "/cgi-bin/snapshot.cgi?channel=1"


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
    snapshot_path: str = DEFAULT_SNAPSHOT      # may contain {username} and {password}
    auth: str = "auto"  # auto | digest | basic
    https: bool = False

    @property
    def snapshot_url(self) -> str:
        return self.base_url + (self.snapshot_path.replace("{username}", quote(self.username, safe=""))
                                .replace("{password}", quote(self.password, safe="")))

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host       # IPv6
        return f"{'https' if self.https else 'http'}://{host}:{self.port}"

    @property
    def login_in_path(self) -> bool:
        return "{password}" in self.snapshot_path

    @property
    def secrets(self) -> set[str]:
        """What must not show up in the log or on the page."""
        return {s for s in (self.password, quote(self.password, safe="")) if s}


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
    mqtt: MqttOpt | None = None          # another broker; without it the app asks the Supervisor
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


def _camera_address(cid: str, c: dict) -> dict:
    """host, port, https and snapshot_path, also when a whole address was pasted into one of them."""
    host = str(c.get("host") or "").strip()
    path = str(c.get("snapshot_path") or "").strip() or DEFAULT_SNAPSHOT
    https, port = bool(c.get("https", False)), int(c.get("port") or 80)
    if not host:
        raise OptionsError(f"Camera {cid} has no host (IP address) yet")
    for text in (host, path):
        if re.match(r"(?i)(rtsps?|rtmp|onvif)://", text):
            raise OptionsError(f"Camera {cid}: {text.split(':')[0]}:// is the address of a video stream. {_NEEDS_HTTP}")

    def split(text: str):
        try:
            u = urlsplit(text)
            if u.scheme.lower() not in ("http", "https") or not u.hostname:
                raise ValueError
            u.port  # noqa: B018  (raises when it isn't a number)
        except ValueError:
            raise OptionsError(f"Camera {cid}: the address can't be read; enter only the camera's IP address as "
                               f"host") from None
        if "@" in u.netloc:
            raise OptionsError(f"Camera {cid}: enter the login as username and password, not in the address")
        return u

    if "://" in path:
        raise OptionsError(f"Camera {cid}: enter only the part after the IP address as snapshot_path, "
                           f"for example {DEFAULT_SNAPSHOT}")
    try:
        ipaddress.IPv6Address(host.strip("[]"))
        host = host.strip("[]")
    except ValueError:
        u = split(host if "://" in host else f"http://{host}")
        if "://" in host and u.scheme.lower() == "https":
            https = True
        if u.port and port not in (80, u.port):
            raise OptionsError(f"Camera {cid}: host says port {u.port}, but port is {port}")
        port = u.port or port
        if u.path not in ("", "/") or u.query:
            if path != DEFAULT_SNAPSHOT:
                raise OptionsError(f"Camera {cid}: enter only the IP address as host; the rest belongs in "
                                   f"snapshot_path")
            path = u.path + (f"?{u.query}" if u.query else "")
        host = u.hostname
        if re.search(r"[\s,\\]", host):
            raise OptionsError(f"Camera {cid}: {host!r} isn't an IP address or host name")
    if not path.startswith("/"):
        path = "/" + path
    if https and port == 80:                                  # 80 is pre-filled and never right for https
        port = 443
    return {"host": host, "port": port, "https": https, "snapshot_path": path}


_NEEDS_HTTP = "Timelapse needs an http or https address that gives a single picture"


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
        address = _camera_address(cid, c)
        if c.get("password") and not c.get("username"):
            raise OptionsError(f"Camera {cid} has a password but no username")
        auth = str(c.get("auth") or "auto").lower()
        if auth not in ("auto", "digest", "basic"):
            raise OptionsError(f"Camera {cid}: auth must be auto, digest or basic")
        cams.append(CameraOpt(
            id=cid,
            name=str(c.get("name") or cid),
            **address,
            username=str(c.get("username") or ""),
            password=str(c.get("password") or ""),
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

    m = raw.get("mqtt") or {k: raw.get(f"mqtt_{k}") or None for k in ("host", "port", "username", "password")}
    if m.get("host"):
        o.mqtt = MqttOpt(host=str(m["host"]), port=int(m.get("port") or 1883),
                         username=m.get("username"), password=m.get("password"))
    loc = raw.get("location")
    if loc:
        o.location = LocationOpt(latitude=float(loc["latitude"]), longitude=float(loc["longitude"]),
                                 time_zone=str(loc.get("time_zone", "UTC")))
    return o


def load_options() -> Options:
    return parse_options(_read_raw())
