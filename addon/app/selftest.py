"""One-off checks against the real cameras, MQTT broker and this machine's encoder.

Writes <media>/<subdir>/selftest/report.md and report.json, plus a short
test video per camera.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from datetime import datetime, timedelta, timezone

import aiomqtt

from . import naming
from .camera import CameraAuthError, CameraError, CameraGrabber
from .jpeg import dimensions
from .options import Options
from .parse import VBV_BUFFER_S
from .runner import Paths, free_gb

log = logging.getLogger(__name__)
UTC = timezone.utc


async def _camera(g: CameraGrabber, opts: Options, out_dir) -> dict:
    res: dict = {"id": g.opt.id, "host": g.opt.host}
    for key, path in (("device_type", "/cgi-bin/magicBox.cgi?action=getDeviceType"),
                      ("software", "/cgi-bin/magicBox.cgi?action=getSoftwareVersion")):
        try:
            res[key] = (await g.get_text(path)).strip().split("=", 1)[-1]
        except CameraAuthError as e:
            res[key] = f"login rejected: {e}"
        except Exception as e:  # noqa: BLE001
            res[key] = f"unavailable ({type(e).__name__})"
    if g.auth_failed:
        return {**res, "ok": False, "error": g.auth_failed}
    # 10 back-to-back snapshots
    lat, sizes, frames, errors = [], [], [], []
    for _ in range(10):
        try:
            f = await g.fetch_once()
            lat.append(f.latency_ms)
            sizes.append(len(f.data))
            frames.append(f.data)
        except CameraError as e:
            errors.append(str(e))
            if g.auth_failed:
                return {**res, "ok": False, "error": g.auth_failed, "snapshot_errors": errors}
    res["snapshot_errors"] = errors
    if not frames:
        res["ok"] = False
        return res
    dims = dimensions(frames[0])
    res.update(ok=True, resolution=f"{dims[0]}x{dims[1]}" if dims else "unknown",
               snapshot_ms={"min": round(min(lat)), "median": round(statistics.median(lat)),
                            "max": round(max(lat))},
               frame_bytes={"min": min(sizes), "mean": round(statistics.mean(sizes)), "max": max(sizes)})
    # 1-second grid for 30 s, the way a real x30 job captures
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
    missed = 0
    grid_frames = []
    for k in range(30):
        slot = start + timedelta(seconds=k)
        await asyncio.sleep(max(0.0, (slot - datetime.now(UTC)).total_seconds()))
        fr = await g.frame_for_slot(slot, slot + timedelta(seconds=0.9))
        if fr is None:
            missed += 1
        else:
            grid_frames.append(fr.data)
    res["one_second_grid"] = {"slots": 30, "missed": missed}
    # encoder speed with the add-on's real settings
    sample = (grid_frames or frames)
    seq = [sample[i % len(sample)] for i in range(60)]
    out = out_dir / f"{g.opt.id}_encode_test.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg",
           "-framerate", str(opts.playback_fps), "-i", "pipe:0",
           "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264",
           "-preset", opts.encoder_preset, "-crf", str(opts.crf), "-maxrate", f"{opts.max_bitrate_mbps:g}M",
           "-bufsize", f"{VBV_BUFFER_S * opts.max_bitrate_mbps:g}M", "-g", str(opts.playback_fps),
           "-threads", str(opts.encoder_threads),
           "-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", str(out)]
    t0 = time.perf_counter()
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate(b"".join(seq))
    secs = time.perf_counter() - t0
    res["encode"] = {"frames": len(seq), "seconds": round(secs, 2), "fps": round(len(seq) / secs, 2),
                     "ok": proc.returncode == 0, "error": err.decode()[-300:] if proc.returncode else None,
                     "output_bytes": out.stat().st_size if out.exists() else 0}
    return res


async def _mqtt(opts: Options) -> dict:
    if not opts.mqtt:
        return {"ok": None, "note": "no mqtt block in options"}
    m = opts.mqtt
    topic = f"{naming.TOPIC_ROOT}/selftest"
    try:
        async with aiomqtt.Client(m.host, m.port, username=m.username, password=m.password,
                                  identifier=f"{naming.ID}-selftest", timeout=10) as c:
            await c.subscribe(topic)
            await c.publish(topic, "ping")
            async with asyncio.timeout(10):
                async for msg in c.messages:
                    return {"ok": msg.payload == b"ping", "broker": f"{m.host}:{m.port}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "broker": f"{m.host}:{m.port}", "error": f"{type(e).__name__}: {e}"}
    return {"ok": False}


async def run_selftest(opts: Options) -> int:
    paths = Paths(opts.media_root / naming.MEDIA_SUBDIR)
    out_dir = paths.root / "selftest"
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"at": datetime.now(UTC).isoformat(), "free_gb": round(free_gb(paths.root), 2),
                    "settings": {"playback_fps": opts.playback_fps, "crf": opts.crf,
                                 "max_bitrate_mbps": opts.max_bitrate_mbps, "preset": opts.encoder_preset,
                                 "threads": opts.encoder_threads}}
    report["mqtt"] = await _mqtt(opts)
    log.info("MQTT: %s", report["mqtt"])
    cams = []
    for c in opts.cameras:
        g = CameraGrabber(c)
        log.info("Testing camera %s (%s)...", c.id, c.host)
        try:
            cams.append(await _camera(g, opts, out_dir))
        finally:
            await g.close()
        log.info("  %s", json.dumps(cams[-1]))
    report["cameras"] = cams
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [f"# {naming.APP_NAME} self-test", f"Run at {report['at']}", "",
             f"Free space: {report['free_gb']} GB", f"MQTT: {report['mqtt']}", ""]
    for c in cams:
        lines.append(f"## {c['id']} ({c['host']})")
        for k, v in c.items():
            if k not in ("id", "host"):
                lines.append(f"- **{k}**: {v}")
        lines.append("")
    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    ok = all(c.get("ok") for c in cams) and report["mqtt"].get("ok") is not False
    log.info("Self-test %s. Report: %s", "PASSED" if ok else "FOUND PROBLEMS", out_dir / "report.md")
    return 0 if ok else 1


# --------------------------------------------------------------- bitrate comparison
async def _capture(g: CameraGrabber, seconds: int, interval: float) -> list[bytes]:
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
    frames: list[bytes] = []
    for k in range(int(seconds / interval)):
        slot = start + timedelta(seconds=k * interval)
        await asyncio.sleep(max(0.0, (slot - datetime.now(UTC)).total_seconds()))
        fr = await g.frame_for_slot(slot, slot + timedelta(seconds=interval * 0.9))
        if fr is not None:
            frames.append(fr.data)
        elif frames:
            frames.append(frames[-1])
    return frames


async def _encode(frames: list[bytes], opts: Options, mbps: float, out) -> dict:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg",
           "-framerate", str(opts.playback_fps), "-i", "pipe:0",
           "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264",
           "-preset", opts.encoder_preset, "-crf", str(opts.crf), "-maxrate", f"{mbps:g}M",
           "-bufsize", f"{VBV_BUFFER_S * mbps:g}M", "-g", str(opts.playback_fps),
           "-threads", str(opts.encoder_threads), "-metadata", f"title=cap {mbps:g} Mbps",
           "-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", str(out)]
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate(b"".join(frames))
    size = out.stat().st_size if out.exists() else 0
    secs = len(frames) / opts.playback_fps
    return {"cap_mbps": mbps, "file": out.name, "bytes": size, "video_seconds": round(secs, 3),
            "actual_mbps": round(size * 8 / secs / 1e6, 2) if secs else 0, "ok": proc.returncode == 0,
            "error": err.decode()[-200:] if proc.returncode else None}


async def run_bitrate_test(opts: Options, seconds: int = 600, interval: float = 2.0,
                           caps: tuple[float, ...] = (15, 20, 30, 40, 60)) -> int:
    """Capture `seconds` of frames once per camera, then encode the SAME frames at several caps.

    The default 10 minutes at 2 s gives 300 frames = a 10 s video. It needs to be well over the
    2 s burst buffer, or every cap fits inside the buffer and the files come out identical.
    """
    out_dir = Paths(opts.media_root / naming.MEDIA_SUBDIR).root / "selftest" / "bitrate"
    out_dir.mkdir(parents=True, exist_ok=True)
    grabbers = [CameraGrabber(c) for c in opts.cameras]
    log.info("Capturing %d s at one frame every %g s from %d camera(s)...", seconds, interval, len(grabbers))
    try:
        captured = await asyncio.gather(*(_capture(g, seconds, interval) for g in grabbers))
    finally:
        for g in grabbers:
            await g.close()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [f"# Bitrate comparison {stamp}", "",
             f"Same {seconds} s capture (1 frame / {interval:g} s) encoded at each cap; CRF {opts.crf}, "
             f"preset {opts.encoder_preset}, {opts.playback_fps} fps. Compare the files full screen.", "",
             "| Camera | Cap (Mbps) | Actual (Mbps) | Size | File |", "|---|---|---|---|---|"]
    results = []
    for g, frames in zip(grabbers, captured):
        if not frames:
            lines.append(f"| {g.opt.id} | — | — | — | no frames captured |")
            continue
        for mbps in caps:
            r = await _encode(frames, opts, mbps, out_dir / f"{stamp}__{g.opt.id}__cap{mbps:g}mbps.mp4")
            r["camera"] = g.opt.id
            results.append(r)
            lines.append(f"| {g.opt.id} | {mbps:g} | {r['actual_mbps']} | {r['bytes'] / 1e6:.2f} MB | {r['file']} |")
            log.info("  %s cap %g Mbps -> %.2f Mbps actual, %.2f MB", g.opt.id, mbps, r["actual_mbps"],
                     r["bytes"] / 1e6)
    (out_dir / f"{stamp}__report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / f"{stamp}__report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    log.info("Bitrate comparison written to %s", out_dir)
    return 0 if results and all(r["ok"] for r in results) else 1
