import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from app.jobs import job_from_dict, Clock, Job, JobError, JobStore, validate  # noqa: E402
from app.parse import (ParseError, estimate, frame_count, parse_duration, parse_rate,  # noqa: E402
                       parse_start)
from app.runner import ts  # noqa: E402

UTC = timezone.utc
CAMS = ["front", "back"]


def test_durations():
    assert parse_duration("01:30:00") == 5400
    assert parse_duration("90m") == 5400
    assert parse_duration("1h30m") == 5400
    assert parse_duration("45s") == 45
    assert parse_duration("0") == 0
    with pytest.raises(ParseError):
        parse_duration("ninety")


def test_rates():
    assert parse_rate("x300", 30) == 10
    assert parse_rate("300x", 30) == 10
    assert parse_rate("sunset", 30) == 10
    assert parse_rate("10s", 30) == 10
    assert parse_rate("every 2s", 30) == 2
    assert parse_rate("24h", 30) == 86400
    assert parse_rate("x45", 30) == 1.5
    with pytest.raises(ParseError):
        parse_rate("x15", 30)          # 0.5 s is below the 1 s minimum


def test_frame_counts_match_presets():
    assert frame_count(5400, 10) == 540       # sunset: 90 min at x300
    assert frame_count(3600, 2) == 1800       # storm
    assert frame_count(7200, 5) == 1440       # clouds
    assert frame_count(36000, 30) == 1200     # daylight
    assert frame_count(1200, 1) == 1200       # rocket
    assert frame_count(0, 86400) == 1         # one series frame
    assert frame_count(10, 3) == 4            # slots at 0,3,6,9


def test_estimate_sunset():
    e = estimate(5400, 10, 30, 30, 280_000, True, False, "video")
    assert e["frames"] == 540 and e["video_seconds"] == 18.0
    assert e["video_max_bytes"] == 75_000_000          # 30 Mbps x (18 + 2) s / 8
    assert e["frames_total_bytes"] == 151_200_000
    assert e["video_typical_bytes"] is None and "max 75.0 MB" in e["summary"]
    e = estimate(5400, 10, 30, 30, 280_000, True, False, "video", typical_bps=25_000_000)
    assert e["video_typical_bytes"] == 56_250_000      # 25 Mbps x 18 s / 8
    assert "~56.2 MB (max 75.0 MB)" in e["summary"]


def test_rocket_preset_is_2s():
    assert parse_rate("rocket", 30) == 2


def test_start_specs():
    assert parse_start("now").kind == "now"
    s = parse_start("00:00Z")
    assert s.kind == "clock" and s.utc
    s = parse_start("sunset-45m")
    assert s.kind == "sun" and s.event == "sunset" and s.offset_s == -2700
    s = parse_start("2026-12-05 16:00")
    assert s.kind == "datetime" and s.day.isoformat() == "2026-12-05"
    assert parse_start("sunrise+1h").to_text() == "sunrise+1h"
    with pytest.raises(ParseError):
        parse_start("tomorrow-ish")


def la_clock():
    return Clock("America/Los_Angeles", 34.05, -118.25)


def test_daily_utc_occurrence():
    c = la_clock()
    j = validate(Job(slug="d", name="d", cameras=["front"], start="00:00Z", repeat="daily",
                     duration="0", rate="24h", output="frames"), CAMS, 30)
    now = datetime(2026, 12, 2, 0, 0, 30, tzinfo=UTC)
    assert c.latest_occurrence(j, now) == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    assert c.next_occurrence(j, now) == datetime(2026, 12, 3, 0, 0, tzinfo=UTC)


def test_sun_occurrence_la():
    c = la_clock()
    j = validate(Job(slug="s", name="s", cameras=["front"], start="sunset-45m", repeat="daily",
                     duration="01:30:00", rate="sunset"), CAMS, 30)
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)   # 17:00 PST Dec 1
    occ = c.latest_occurrence(j, now)
    local = occ.astimezone(c.tz)
    # LA sunset on 2026-12-01 is about 16:44 PST, so the run starts about 15:59
    assert local.date().isoformat() == "2026-12-01" and 15 <= local.hour <= 16


def test_validation_errors():
    with pytest.raises(JobError):
        validate(Job(slug="Bad Slug", name="x", cameras=["front"]), CAMS, 30)
    with pytest.raises(JobError):
        validate(Job(slug="x", name="x", cameras=["nope"]), CAMS, 30)
    with pytest.raises(JobError):
        validate(Job(slug="x", name="x", cameras=["front"], start="now", repeat="daily"), CAMS, 30)
    with pytest.raises(JobError):
        validate(Job(slug="x", name="x", cameras=["front"], duration="0", output="video"), CAMS, 30)


def test_store_starts_empty_pins_and_keeps_invalid(tmp_path):
    p = tmp_path / "jobs.yaml"
    st = JobStore(p, CAMS, 30, clock=la_clock())
    assert st.jobs == {} and p.exists()                                  # a new install has no jobs
    raw = yaml.safe_load(p.read_text())
    raw["jobs"].append({"slug": "quick", "name": "Quick", "camera": "back", "start": "now",
                        "duration": "00:01:00", "rate": "2s"})
    raw["jobs"].append({"slug": "broken", "camera": "nowhere"})
    p.write_text(yaml.safe_dump(raw))
    st.load()
    assert "quick" in st.jobs and st.jobs["quick"].start.endswith("Z")   # "now" pinned to a date
    assert any("broken" in e or "nowhere" in e for e in st.errors)
    st.remove("quick")
    raw2 = yaml.safe_load(p.read_text())
    assert any(d.get("slug") == "broken" for d in raw2["jobs"])         # invalid entry kept verbatim
    assert p.read_text().startswith("#")


def test_filename_regex():
    import re
    rx = re.compile(r"^(?P<slug>[a-z0-9-]+)__(?P<camera>[a-z0-9-]+)__(?P<ts>\d{8}T\d{6}Z)\.(jpg|mp4)$")
    name = f"daily-front-0000z__front__{ts(datetime(2026, 12, 2, tzinfo=UTC))}.jpg"
    m = rx.match(name)
    assert m and m["ts"] == "20261202T000000Z" and m["camera"] == "front"


def test_render_settings_and_clip_removed():
    with pytest.raises(JobError, match="removed"):
        job_from_dict({"slug": "c", "cameras": ["front"], "output": "clip"})
    f = validate(Job(slug="f", name="f", cameras=["front"], start="00:00Z", repeat="daily", duration="0",
                     rate="24h", output="frames"), CAMS, 30)
    assert f.render_schedule == "weekly" and "render" not in f.to_dict()
    v = validate(Job(slug="v", name="v", cameras=["front"], duration="01:00:00", rate="x300"), CAMS, 30)
    assert v.render_schedule == "off"
    v.render = "monthly"
    assert validate(v, CAMS, 30).render_schedule == "monthly"
    with pytest.raises(JobError):
        v.render = "daily"
        validate(v, CAMS, 30)


def test_multi_camera_and_flags():
    j = validate(job_from_dict({"slug": "m", "cameras": "front, back, front", "duration": "00:10:00"}), CAMS, 30)
    assert j.cameras == ["front", "back"] and j.notify_finished and j.notify_failed and not j.protected
    with pytest.raises(JobError):
        validate(Job(slug="x", name="x", cameras=[]), CAMS, 30)
    with pytest.raises(JobError, match="unknown camera"):
        validate(Job(slug="x", name="x", cameras=["front", "north9"]), CAMS, 30)


def test_retention_needs_ack_when_frames_are_saved():
    v = validate(Job(slug="v", name="v", cameras=["front"], keep_runs=10), CAMS, 30)
    assert v.keep_runs == 10 and v.has_retention
    with pytest.raises(JobError, match="I understand"):
        validate(Job(slug="f", name="f", cameras=["front"], output="frames", duration="0", rate="24h",
                     start="00:00Z", repeat="daily", keep_days=30), CAMS, 30)
    ok = validate(Job(slug="f", name="f", cameras=["front"], output="frames", duration="0", rate="24h",
                      start="00:00Z", repeat="daily", keep_days=30, series_rolling_ok=True), CAMS, 30)
    assert ok.keep_days == 30
    blank = validate(Job(slug="b", name="b", cameras=["front"], keep_runs="", keep_gb=0), CAMS, 30)
    assert blank.keep_runs is None and blank.keep_gb is None and not blank.has_retention


def test_migrate_04_jobs_file(tmp_path):
    p = tmp_path / "jobs.yaml"
    old = {"jobs": [
        {"slug": "sunset-front", "name": "W", "camera": "front", "start": "sunset-45m", "repeat": "daily",
         "duration": "01:30:00", "rate": "sunset"},
        {"slug": "daily-front-0000z", "name": "D", "camera": "front", "start": "00:00Z", "repeat": "daily",
         "duration": "0", "rate": "24h", "output": "frames"},
        {"slug": "old-clip", "camera": "back", "output": "clip", "duration": "00:10:00"},
    ]}
    p.write_text(yaml.safe_dump(old))
    st = JobStore(p, CAMS, 30, clock=la_clock())
    assert st.jobs["sunset-front"].cameras == ["front"] and st.jobs["sunset-front"].notify_finished
    d = st.jobs["daily-front-0000z"]
    assert d.protected and not d.notify_finished and d.notify_failed
    assert any("removed" in e for e in st.errors)                        # clip job reported, not crashed
    assert (tmp_path / "jobs.yaml.0.4-backup").exists()
    raw = yaml.safe_load(p.read_text())
    assert all("camera" not in e for e in raw["jobs"])                   # rewritten in the 0.5 format
    assert any(e.get("slug") == "old-clip" for e in raw["jobs"])         # invalid entry kept
    assert JobStore(p, CAMS, 30, clock=la_clock()).jobs.keys() == st.jobs.keys()


def test_catalog_and_retention(tmp_path):
    from datetime import timedelta
    from app.retention import build_catalog, would_delete
    from app.runner import Paths
    paths = Paths(tmp_path)
    paths.ensure()
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    # a video job with keep_frames: 3 daily runs on two cameras, 3 frames each 10 s apart
    for day in range(3):
        occ = t0 + timedelta(days=day)
        for cam in ("front", "back"):
            (paths.videos / f"sun__{cam}__{ts(occ)}.mp4").write_bytes(b"v" * 1000)
            (paths.posters / f"sun__{cam}__{ts(occ)}.jpg").write_bytes(b"p" * 10)
            for k in range(3):
                (paths.frames / f"sun__{cam}__{ts(occ + timedelta(seconds=10 * k))}.jpg").write_bytes(b"f" * 100)
    # still-frame series: one frame per day
    for day in range(5):
        (paths.frames / f"daily__front__{ts(t0 + timedelta(days=day))}.jpg").write_bytes(b"f" * 100)
    jobs = {
        "sun": validate(Job(slug="sun", name="Sun", cameras=["front", "back"], start="16:00", repeat="daily",
                            duration="00:00:30", rate="10s", keep_frames=True, keep_runs=2,
                            series_rolling_ok=True), CAMS, 30),
        "daily": validate(Job(slug="daily", name="D", cameras=["front"], start="00:00Z", repeat="daily",
                              duration="0", rate="24h", output="frames", protected=True, keep_runs=1,
                              series_rolling_ok=True), CAMS, 30),
    }
    cat = build_catalog(paths, jobs, [])
    sun = [r for r in cat.values() if r.slug == "sun"]
    assert len(sun) == 6 and all(len(r.frames) == 3 and r.video and r.poster for r in sun)
    assert len([r for r in cat.values() if r.slug == "daily"]) == 5
    now = t0 + timedelta(days=3)
    pend = would_delete(jobs, cat, keep=set(), running=set(), now=now)
    # keep_runs=2 per camera: the oldest run of each camera goes; protected 'daily' untouched
    assert sorted(pend) == [f"sun__back__{ts(t0)}", f"sun__front__{ts(t0)}"]
    kept = {f"sun__front__{ts(t0)}"}
    assert sorted(would_delete(jobs, cat, keep=kept, running=set(), now=now)) == [f"sun__back__{ts(t0)}"]
    jobs["sun"].keep_runs, jobs["sun"].keep_days = None, 1.5
    pend = would_delete(jobs, cat, keep=set(), running=set(), now=now)
    assert len(pend) == 4 and all("older than" in p.reasons[0] for p in pend.values())


def _run(slug, cam, day, status="done"):
    t = f"2026-12-{day:02d}T16:00:00Z"
    return {"slug": slug, "name": slug, "camera": cam, "occurrence": t, "at": t, "status": status}


def test_import_state_from_another_install():
    from app.service import HISTORY_KEPT, merge_state
    cur = {"done": {"a__front": "new"}, "runs": {}, "history": [_run("a", "front", 20, "failed"), _run("a", "front", 21)]}
    old = {"done": {"a__front": "old", "b__back": "old"}, "runs": {}, "renders": {"b__back": {"frames": 3}},
           "history": [_run("a", "front", 19), _run("a", "front", 20), {"junk": 1}], "cleanup_last": {"at": "x"}}
    assert merge_state(cur, old) == 1
    assert [h["occurrence"][8:10] for h in cur["history"]] == ["19", "20", "21"]      # oldest first, no duplicates
    assert cur["history"][1]["status"] == "failed"                                      # what we knew wins
    assert cur["done"] == {"a__front": "new", "b__back": "old"} and cur["renders"]["b__back"]["frames"] == 3
    assert merge_state(cur, old) == 0                                                   # harmless to repeat
    big = {"history": [{**_run("c", "front", 1), "occurrence": f"2025-01-01T00:{i // 60:02d}:{i % 60:02d}Z",
                        "at": f"2025-01-01T00:{i // 60:02d}:{i % 60:02d}Z"} for i in range(150)]}
    assert merge_state(cur, big) == HISTORY_KEPT - 3 and len(cur["history"]) == HISTORY_KEPT
    before = dict(cur)
    for bad in ([], {}, {"history": [], "done": []}):
        with pytest.raises(ValueError):
            merge_state(cur, bad)
    assert cur == before


def test_deleted_runs_are_remembered(tmp_path):
    from app.service import Service
    from app.storage import JsonFile
    svc = Service.__new__(Service)
    svc.state = JsonFile(tmp_path / "state.json", {"history": [{"run_id": "a"}, {"run_id": "b"}]})
    svc._mark_deleted(["b"])
    saved = JsonFile(tmp_path / "state.json", {}).data["history"]
    assert "deleted_at" not in saved[0] and saved[1]["deleted_at"].endswith("Z")


def test_fragmented_mp4_is_recognised(tmp_path):
    import struct
    from app.mp4 import is_fragmented

    def box(kind, n=0):
        return struct.pack(">I4s", 8 + n, kind) + b"\0" * n
    f = tmp_path / "v.mp4"
    f.write_bytes(box(b"ftyp", 20) + box(b"moov", 700) + box(b"moof", 90) + box(b"mdat", 50))
    assert is_fragmented(f)
    # hybrid, cut off while recording: its first frames come before the first moof
    f.write_bytes(box(b"ftyp", 20) + box(b"free") + box(b"moov", 700) + box(b"mdat", 50) + box(b"moof", 90) + box(b"mdat", 9)[:12])
    assert is_fragmented(f)
    f.write_bytes(box(b"ftyp", 20) + box(b"free") + box(b"mdat", 5000) + box(b"moov", 90))      # hybrid, finished
    assert not is_fragmented(f)
    f.write_bytes(box(b"ftyp", 20) + struct.pack(">I4sQ", 1, b"mdat", 16 + 40) + b"\0" * 40 + box(b"moov"))
    assert not is_fragmented(f)
    f.write_bytes(b"")
    assert not is_fragmented(f) and not is_fragmented(tmp_path / "missing.mp4")


def test_run_picture(tmp_path):
    from app.retention import build_catalog
    from app.runner import Paths
    p = Paths(tmp_path)
    p.ensure()
    (p.videos / "a__front__20261228T000000Z.mp4").write_bytes(b"x")
    (p.posters / "a__front__20261228T000000Z.jpg").write_bytes(b"x")
    (p.frames / "b__front__20261228T000000Z.jpg").write_bytes(b"x")
    cat = build_catalog(p, {}, [])
    assert cat["a__front__20261228T000000Z"].thumb == "posters/a__front__20261228T000000Z.jpg"
    assert cat["b__front__20261228T000000Z"].brief()["thumb"] == "frames/b__front__20261228T000000Z.jpg"
