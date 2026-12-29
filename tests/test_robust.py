"""Cameras, files and settings that aren't as they should be."""
import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "addon"), str(ROOT / "tools")]
from app.camera import CameraAuthError, CameraError, CameraGrabber  # noqa: E402
from app.jobs import Clock, JobError, JobStore  # noqa: E402
from app.jpeg import complete  # noqa: E402
from app.options import OptionsError, parse_options  # noqa: E402
from app.retention import Settings  # noqa: E402
from app.runner import iso  # noqa: E402
from app.service import Service  # noqa: E402
from app.storage import JsonFile  # noqa: E402
from fake_camera import FakeCam  # noqa: E402

UTC = timezone.utc
# a header segment that holds a thumbnail with its own end marker, then the picture
JPEG = b"\xff\xd8\xff\xe1\x00\x08ab\xff\xd9cd\xff\xda\x00\x02" + b"\x12\x34" * 50 + b"\xff\xd9"


def options(**camera):
    return parse_options({"cameras": [{"id": "front", "host": "10.0.0.5", **camera}]})


def cam(**camera):
    return options(**camera).cameras[0]


# ------------------------------------------------------------------ addresses
@pytest.mark.parametrize("given, url", [
    ({}, "http://10.0.0.5:80/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": " 10.0.0.5 "}, "http://10.0.0.5:80/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": "10.0.0.5:8080", "port": 80}, "http://10.0.0.5:8080/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": "https://cam.local/", "port": 80}, "https://cam.local:443/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": "http://10.0.0.5/snap.jpeg"}, "http://10.0.0.5:80/snap.jpeg"),
    ({"snapshot_path": "snap.jpeg"}, "http://10.0.0.5:80/snap.jpeg"),
    ({"host": "kamera-tür.local."}, "http://kamera-tür.local.:80/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": "fd00::5"}, "http://[fd00::5]:80/cgi-bin/snapshot.cgi?channel=1"),
    ({"host": "[fd00::5]:81"}, "http://[fd00::5]:81/cgi-bin/snapshot.cgi?channel=1"),
    ({"username": "me", "password": "a&b", "snapshot_path": "/s?u={username}&p={password}"},
     "http://10.0.0.5:80/s?u=me&p=a%26b"),
])
def test_addresses_are_understood(given, url):
    assert cam(**given).snapshot_url == url


@pytest.mark.parametrize("given, words", [
    ({"host": ""}, "no host"), ({"host": "10.0.0.5:81", "port": 82}, "port"),
    ({"host": "rtsp://10.0.0.5/live"}, "video stream"), ({"host": "http://me:pw@10.0.0.5"}, "login"),
    ({"host": "my camera"}, "isn't an IP address"), ({"host": "10.0.0.5:x"}, "can't be read"),
    ({"snapshot_path": "https://10.0.0.5:8443/snap.jpeg"}, "only the part after"), ({"password": "p"}, "username"), ({"auth": "none"}, "auth"),
])
def test_bad_addresses_are_explained(given, words):
    with pytest.raises(OptionsError, match=words) as e:
        cam(**given)
    assert "pw" not in str(e.value)


# -------------------------------------------------------------------- cameras
async def _against(handler, use, **camera):
    app = web.Application()
    app.router.add_get("/{path:.*}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    g = CameraGrabber(cam(host="127.0.0.1", port=port, **camera))
    try:
        return await use(g)
    finally:
        await g.close()
        await runner.cleanup()


def snapshot(handler, **camera):
    return asyncio.run(_against(handler, lambda g: g.fetch_once(), **camera))


def problem(handler, **camera):
    with pytest.raises(CameraError) as e:
        snapshot(handler, **camera)
    return str(e.value)


def answers(body, kind="image/jpeg", status=200):
    async def handler(_):
        return web.Response(body=body, content_type=kind, status=status)
    return handler


def test_jpeg_end():
    stray = JPEG[:12] + b"\x00\x01" + JPEG[12:]             # sloppy, but it plays
    assert complete(stray) == stray
    assert complete(JPEG) == JPEG == complete(JPEG + b"\r\nextra")
    assert complete(JPEG[:-2]) is None                    # cut off: the thumbnail's end doesn't count
    assert complete(b"") is None and complete(b"\xff\xd8") is None and complete(b"GIF8") is None


def test_picture_with_extra_bytes():
    assert snapshot(answers(JPEG + b"\r\n--end")).data == JPEG


def test_answers_that_are_not_a_picture():
    assert "incomplete" in problem(answers(JPEG[:-2]))
    assert "HTTP 404" in problem(answers(b"", status=404))
    assert "HTTP 403" in problem(answers(b"", status=403))
    assert "isn't a JPEG" in problem(answers(b"\x89PNG...."))
    said = problem(answers(b"<html>no s3cret</html>", "text/html"), username="u", password="s3cret")
    assert "22 bytes of text/html" in said and "s3cret" not in said     # a camera may repeat the login


def test_video_stream_is_refused():
    async def endless(request):
        r = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=x"})
        await r.prepare(request)
        while True:
            await r.write(b"x" * 100_000)
    assert "video stream" in problem(endless)

    async def unlabelled(request):
        r = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
        await r.prepare(request)
        while True:
            await r.write(b"x" * 1_000_000)
    assert "larger than 30 MB" in problem(unlabelled)


def test_redirects():
    def to(where):
        async def handler(request):
            if request.path == "/new":
                return web.Response(body=JPEG, content_type="image/jpeg")
            raise web.HTTPFound(where)
        return handler
    assert snapshot(to("/new")).data == JPEG
    assert "another address (example.com)" in problem(to("http://example.com/new"))
    assert "keeps redirecting" in problem(to("/again"))


def test_login_the_way_the_camera_asks():
    fake = FakeCam([JPEG])                                           # digest, test/test
    assert snapshot(fake.snapshot, username="test", password="test").data == JPEG

    seen = []

    async def basic(request):
        seen.append(request.headers.get("Authorization", ""))
        if request.headers.get("Authorization") == "Basic dGVzdDp0ZXN0":
            return web.Response(body=JPEG, content_type="image/jpeg")
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="x"'})

    async def twice(g):
        await g.fetch_once()
        return await g.fetch_once()
    assert asyncio.run(_against(basic, twice, username="test", password="test")).data == JPEG
    assert [bool(x) for x in seen] == [False, True, True]            # asked once, then remembered
    seen.clear()
    assert "rejected" in problem(basic, username="test", password="test", auth="digest")
    assert not any(seen)                                             # `digest` never sends the password as is


def test_wrong_login_stops_after_two():
    asked = []

    async def handler(request):
        asked.append(request.headers.get("Authorization"))
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="x"'})

    async def thrice(g):
        for _ in range(3):
            with pytest.raises(CameraAuthError):
                await g.fetch_once()
        return g.auth_failed
    assert "Stopped after 2" in asyncio.run(_against(handler, thrice, username="u", password="p"))
    assert len([a for a in asked if a]) == 2
    assert "needs a login" in problem(handler)


@pytest.mark.parametrize("auth", ["digest", "auto"])
def test_wrong_digest_login_is_sent_twice(auth):
    fake, sent = FakeCam([JPEG]), []

    async def handler(request):
        sent.append("Authorization" in request.headers)
        return await fake.snapshot(request)

    async def use(g):
        for attempts in (2, 4):                          # and twice more after "Retry camera login"
            for _ in range(3):
                with pytest.raises(CameraAuthError):
                    await g.fetch_once()
            assert sum(sent) == attempts
            g.reset_auth()
    asyncio.run(_against(handler, use, username="test", password="wrong", auth=auth))


def test_slow_drip_is_ended(monkeypatch):
    from app import camera
    monkeypatch.setattr(camera, "TOTAL_TIMEOUT_S", 0.3)

    async def drip(request):
        r = web.StreamResponse(headers={"Content-Type": "image/jpeg"})
        await r.prepare(request)
        for _ in range(100):
            await r.write(b"x")
            await asyncio.sleep(0.05)

    async def use(g):
        with pytest.raises(CameraError, match="too slow"):
            await g.fetch_once(timeout=0.2)
    asyncio.run(_against(drip, use))


def test_no_way_back_from_https():
    from app import camera

    async def go():
        g = CameraGrabber(cam(https=True, username="u", password="p"))
        seen = []

        def reply(request):
            seen.append(str(request.url))
            return camera.httpx.Response(302, headers={"Location": "http://10.0.0.5/snap"})
        g._client = camera.httpx.AsyncClient(transport=camera.httpx.MockTransport(reply))
        with pytest.raises(CameraError, match="from https to http"):
            await g.fetch_once()
        return seen
    assert len(asyncio.run(go())) == 1


def test_login_in_the_address():
    async def handler(request):
        if request.query.get("p") != "right":
            return web.json_response([{"error": {"detail": request.query.get("p") or "login failed"}}])
        return web.Response(body=JPEG, content_type="image/jpeg")
    path = "/api?u={username}&p={password}"
    assert snapshot(handler, username="u", password="right", snapshot_path=path).data == JPEG
    assert "Login rejected" in problem(handler, username="u", password="login failed", snapshot_path=path)
    # another problem is not a wrong login, which would stop the camera
    assert "isn't a picture" in problem(handler, username="u", password="max user number reached", snapshot_path=path)


def test_nothing_there():
    async def go():
        g = CameraGrabber(cam(host="127.0.0.1", port=9))
        try:
            await g.fetch_once()
        finally:
            await g.close()
    with pytest.raises(CameraError, match="Nothing answers at 127.0.0.1:9"):
        asyncio.run(go())


# ---------------------------------------------------------------------- files
def store(path, text, cams=("front", "back")):
    path.write_text(text, encoding="utf-8")
    return JobStore(path, list(cams), 30, clock=Clock("America/Los_Angeles", 34.0, -118.0))


GOOD = "  - {slug: good, cameras: [front], start: '16:00', repeat: daily}\n"


def test_unreadable_jobs_file_is_kept(tmp_path):
    p = tmp_path / "jobs.yaml"
    for text in ("jobs:\n  - {slug: a, cameras: [front\n", "- a\n- b\n", "jobs: 5\n"):
        st = store(p, text)
        assert st.jobs == {} and "can't be read" in st.errors[0] and not st.changed_on_disk()
        assert p.read_text() == text                         # nothing is written until a job is saved
        good = store(tmp_path / "other.yaml", "jobs:\n" + GOOD).jobs["good"]
        st.upsert(good)
        copies = list(tmp_path.glob("jobs.yaml.broken-*"))
        assert [c.read_text() for c in copies] == [text] and st.errors == []
        assert copies[0].name in st.notice                   # and the page says where
        copies[0].unlink()
    # broken while running: the jobs stay
    p.write_text("jobs: [")
    st.load()
    assert "good" in st.jobs and "still run" in st.errors[0]


def test_a_passing_read_error_is_tried_again(tmp_path, monkeypatch):
    st = store(tmp_path / "jobs.yaml", "jobs:\n" + GOOD)
    real, st._mtime = Path.read_text, 0
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: (_ for _ in ()).throw(OSError("I/O error")))
    st.load()
    assert "good" in st.jobs and st.changed_on_disk()
    monkeypatch.setattr(Path, "read_text", real)
    st.load()
    assert st.errors == [] and not st.unreadable


@pytest.mark.parametrize("value", [".nan", ".inf", "1e999"])
def test_keep_rules_need_real_numbers(tmp_path, value):
    st = store(tmp_path / "jobs.yaml", "jobs:\n  - {slug: a, cameras: [front], start: '16:00', repeat: daily, keep_days: %s}\n" % value)
    assert st.jobs == {} and st.errors


def test_one_bad_entry_does_not_stop_the_others(tmp_path):
    st = store(tmp_path / "jobs.yaml", "jobs:\n  - my job\n  - {slug: x, cameras: 5}\n  - {slug: y, days: 3}\n"
               "  - {slug: z, cameras: [front], start: '9999-12-31 10:00'}\n  - null\n" + GOOD)
    assert list(st.jobs) == ["good"] and len(st.errors) == 5


def test_time_without_quotes(tmp_path):
    st = store(tmp_path / "jobs.yaml", "jobs:\n  - {slug: a, cameras: [front], start: 16:05, repeat: daily, days: mon}\n")
    assert st.jobs["a"].start == "16:05" and st.jobs["a"].days == ["mon"]


def test_job_of_a_removed_camera(tmp_path):
    p = tmp_path / "jobs.yaml"
    st = store(p, "jobs:\n  - {slug: a, cameras: [front, old], start: '16:00', repeat: daily}\n"
                  "  - {slug: b, cameras: [old], start: '16:00', repeat: daily}\n")
    assert st.errors == [] and st.jobs["a"].usable_cameras == ["front"] and st.jobs["b"].usable_cameras == []
    st.set_enabled("a", False)
    assert "old" in p.read_text()                            # the camera may come back
    with pytest.raises(JobError, match="unknown camera"):
        st.upsert(st.jobs["b"])


def test_unreadable_app_files(tmp_path):
    p = tmp_path / "history.json"
    for text in ("[]", "null", "{", '{"runs": 3}'):
        p.write_text(text)
        assert JsonFile(p, {"runs": []}).data == {"runs": []}
        copies = list(tmp_path.glob("history.json.broken-*"))
        assert [c.read_text() for c in copies] == [text] and not p.exists()      # not copied again next time
        copies[0].unlink()
    p.write_text('{"other": 1}')
    assert JsonFile(p, {"runs": []}).data == {"runs": [], "other": 1}


def test_unreadable_keep_marks_are_never_replaced(tmp_path):
    for n, text in enumerate(("keep: [a\n", "- a\n", "keep: yes\n")):
        folder = tmp_path / str(n)
        folder.mkdir()
        svc = service(folder, "jobs:\n  - {slug: d, cameras: [front], start: '10:00Z', repeat: daily, keep_runs: 1}\n")
        asyncio.run(svc.start())
        for day in (1, 2, 3):
            (svc.paths.videos / f"d__front__2026120{day}T100000Z.mp4").write_bytes(b"x")
        assert len(svc.pending_deletions()) == 2
        path = svc.opts.config_dir / "retention.yaml"
        path.write_text(text)
        svc.retention = Settings(path)
        assert svc.pending_deletions() == {}                 # what to keep isn't known
        for act in (lambda: svc.set_keep("x", True), lambda: svc.set_auto_delete(True),
                    lambda: asyncio.run(svc.delete_run_now("d__front__20261201T100000Z"))):
            with pytest.raises(JobError, match="can't be read"):
                act()
        assert path.read_text() == text and len(list(svc.paths.videos.iterdir())) == 3


# ------------------------------------------------------------------- schedule
def test_sun_in_the_far_north():
    north = Clock("Atlantic/Reykjavik", 64.1, -21.9)
    for event in ("sunrise", "sunset"):
        found = [north.sun_event(date(2026, 1, 1) + timedelta(days=n), event) for n in range(365)]
        assert found.count(None) == 0
        times = [t for t in found if t]
        assert all(b - a > timedelta(hours=23) for a, b in zip(times, times[1:]))
    tromso = Clock("Europe/Oslo", 69.6, 18.9)
    assert tromso.sun_event(date(2026, 6, 20), "sunset") is None
    delhi = Clock("Asia/Kolkata", 28.6, 77.2)                # sunrise passes 00:00 UTC in May
    assert all(delhi.sun_event(date(2026, 5, 1) + timedelta(days=n), "sunrise") for n in range(31))
    # the other side of the date line: every local day has its own sunset
    east = Clock("Pacific/Kiritimati", 1.9, -157.4)
    assert east.sun_event(date(2026, 3, 1), "sunset").astimezone(east.tz).date() == date(2026, 3, 1)


def service(tmp_path, jobs="jobs: []\n"):
    for d in ("data", "config"):
        (tmp_path / d).mkdir()
    (tmp_path / "config" / "jobs.yaml").write_text(jobs)
    o = options()
    o.data_dir, o.config_dir, o.media_root = tmp_path / "data", tmp_path / "config", tmp_path / "media"
    o.min_free_gb_start = o.min_free_gb_running = 0
    return Service(o)


def started(svc):
    """The runs a scheduler pass would start, without starting them."""
    runs = []
    svc._start_run = lambda job, cam, occ, finalize_only=False: runs.append((job.slug, iso(occ)))
    return runs


DAILY = "jobs:\n  - {slug: d, cameras: [front], start: '%s', repeat: daily, duration: '01:00:00', enabled: %s}\n"


def test_moved_and_reenabled_jobs_have_not_missed(tmp_path):
    svc = service(tmp_path, DAILY % ("16:00Z", "true"))
    asyncio.run(svc.start())                                 # without any MQTT broker
    assert svc.bridge is None
    runs, statuses = started(svc), lambda: [h["status"] for h in svc.history.data["runs"]]

    def at(text):
        asyncio.run(svc._scheduler_pass(datetime.fromisoformat(text).replace(tzinfo=UTC)))

    def write(start, enabled="true"):
        svc.store.path.write_text(DAILY % (start, enabled))
        svc.store.load()
    at("2026-12-20T14:00:00")
    assert svc.state.data["done"]["d__front"] == "2026-12-19T16:00:00Z"
    write("10:00Z")                                          # moved to a time that has passed today
    at("2026-12-20T14:00:01")
    assert statuses() == [] and runs == []
    at("2026-12-21T10:00:00")                                # tomorrow it runs
    assert runs == [("d", "2026-12-21T10:00:00Z")]
    svc.state.data["done"]["d__front"] = "2026-12-21T10:00:00Z"
    write("10:00Z", "false")
    at("2026-12-22T14:00:00")
    write("10:00Z")
    at("2026-12-23T14:00:00")                                # enabled again after today's time
    assert statuses() == []
    at("2026-12-24T14:00:00")                                # but this one was really missed
    assert statuses() == ["missed"]


def test_first_start_after_an_update_still_sees_missed_runs(tmp_path):
    svc = service(tmp_path, DAILY % ("16:00Z", "true"))
    svc.state.data["done"]["d__front"] = "2026-12-19T16:00:00Z"
    asyncio.run(svc.start())
    asyncio.run(svc._scheduler_pass(datetime(2026, 12, 20, 18, tzinfo=UTC)))
    assert [h["status"] for h in svc.history.data["runs"]] == ["missed"]


def test_corrected_location_does_not_repeat_a_sunset(tmp_path):
    svc = service(tmp_path, "jobs:\n  - {slug: d, cameras: [front], start: sunset-45m, repeat: daily, duration: '01:30:00'}\n")
    asyncio.run(svc.start())
    runs = started(svc)
    svc.clock.set("America/Los_Angeles", 34.05, -118.24)
    due = svc.clock.sun_event(date(2026, 12, 20), "sunset") - timedelta(minutes=45)
    svc.state.data["done"]["d__front"] = iso(due)
    svc.clock.set("America/Los_Angeles", 34.10, -118.30)
    assert iso(svc.clock.sun_event(date(2026, 12, 20), "sunset") - timedelta(minutes=45)) != iso(due)
    asyncio.run(svc._scheduler_pass(due + timedelta(hours=1)))
    asyncio.run(svc._scheduler_pass(due + timedelta(hours=3)))
    assert runs == [] and svc.history.data["runs"] == []


def test_later_sun_after_a_short_run_is_not_a_new_run(tmp_path):
    svc = service(tmp_path, "jobs:\n  - {slug: d, cameras: [front], start: sunset, repeat: daily, duration: '0', output: frames}\n")
    asyncio.run(svc.start())
    runs = started(svc)
    svc.clock.set("America/Los_Angeles", 34.05, -118.24)
    due = svc.clock.sun_event(date(2026, 12, 20), "sunset")
    svc.state.data["done"]["d__front"] = iso(due)
    svc.clock.set("America/Los_Angeles", 34.05, -118.74)                  # sunset is 2 minutes later
    asyncio.run(svc._scheduler_pass(due + timedelta(seconds=30)))
    asyncio.run(svc._scheduler_pass(due + timedelta(minutes=5)))
    assert runs == [] and svc.history.data["runs"] == []


def test_missed_run_is_seen_after_the_file_is_corrected(tmp_path):
    good = DAILY % ("16:00Z", "true")
    svc = service(tmp_path, good)
    asyncio.run(svc.start())
    svc.state.data["done"]["d__front"] = "2026-12-19T16:00:00Z"
    asyncio.run(svc._scheduler_pass(datetime(2026, 12, 20, 12, tzinfo=UTC)))
    svc.store.path.write_text("jobs: [")                      # broken during a restart
    again = Service(svc.opts)
    asyncio.run(again.start())
    asyncio.run(again._scheduler_pass(datetime(2026, 12, 20, 17, tzinfo=UTC)))
    svc.store.path.write_text(good)
    again.store.load()
    asyncio.run(again._scheduler_pass(datetime(2026, 12, 20, 18, tzinfo=UTC)))
    assert [h["status"] for h in again.history.data["runs"]] == ["missed"]


def test_new_time_zone_or_camera_has_not_missed(tmp_path):
    svc = service(tmp_path, "jobs:\n  - {slug: d, cameras: [front, back], start: '16:00', repeat: daily, duration: '00:10:00'}\n")
    asyncio.run(svc.start())
    runs = started(svc)
    svc.clock.set("America/Los_Angeles", 34.0, -118.0)
    svc.state.data["done"].update(d__front="2026-12-20T00:00:00Z", d__back="2026-12-01T00:00:00Z")
    now = datetime(2026, 12, 20, 22, tzinfo=UTC)
    asyncio.run(svc._scheduler_pass(now))
    svc.clock.set("America/New_York", 40.7, -74.0)            # 16:00 there was an hour ago
    asyncio.run(svc._scheduler_pass(now + timedelta(seconds=1)))
    svc.store.camera_ids.append("back")                       # configured again after weeks
    svc.store.load()
    asyncio.run(svc._scheduler_pass(now + timedelta(seconds=2)))
    assert runs == [] and svc.history.data["runs"] == []


def test_job_with_a_missing_camera_goes_on(tmp_path):
    svc = service(tmp_path, "jobs:\n  - {slug: a, cameras: [front, old], start: '10:00Z', repeat: daily}\n"
                            "  - {slug: b, cameras: [old], start: '10:00Z', repeat: daily}\n"
                            "  - {slug: once, cameras: [front, old], start: '2026-12-20 10:00Z'}\n")
    asyncio.run(svc.start())
    runs = started(svc)
    now = datetime(2026, 12, 20, 10, 0, 5, tzinfo=UTC)
    svc.state.data["done"].update(a__front="x", a__old="x", b__old="x")
    asyncio.run(svc._scheduler_pass(now))
    assert [r[0] for r in runs] == ["a", "once"]
    jobs = svc.store.jobs
    assert svc.job_status(jobs["b"], svc.next_start(jobs["b"], now)) == "needs_attention"
    assert svc.job_status(jobs["a"], svc.next_start(jobs["a"], now)) == "scheduled"
    svc.state.data["done"]["once__front"] = "2026-12-20T10:00:00Z"

    async def drop():
        svc._drop_finished_once_job(jobs["once"], "2026-12-20T10:00:00Z")
    asyncio.run(drop())
    assert "once" not in svc.store.jobs


def test_resumed_run_has_the_lower_disk_limit(tmp_path, monkeypatch):
    from app import runner
    svc = service(tmp_path, DAILY % ("10:00Z", "true"))
    asyncio.run(svc.start())
    svc.opts.min_free_gb_start, svc.opts.min_free_gb_running = 10, 5
    monkeypatch.setattr(runner, "free_gb", lambda _: 7.0)
    events = []

    async def emit(kind, data):
        events.append(data.get("reason"))

    async def nothing(self):
        raise runner.RunFailed("stopped_by_test", "")
    monkeypatch.setattr(runner.Run, "_capture_loop", nothing)
    for part, reason in ((1, "disk_low"), (2, "stopped_by_test")):
        run = runner.Run(job=svc.store.jobs["d"], camera="front", occurrence=datetime.now(UTC), opts=svc.opts,
                         grabber=svc.grabbers["front"], paths=svc.paths, emit=emit, save_state=lambda r: None)
        run.part = part
        asyncio.run(run.execute())
        assert events[-1] == reason


def test_broker_that_comes_later_and_changes_its_login(tmp_path, monkeypatch):
    from app import ha_api, mqtt_bridge, service as mod
    svc = service(tmp_path)
    asyncio.run(svc.start())
    offers = [None, RuntimeError("busy"), {"host": "core-mosquitto", "port": 1883, "username": "a", "password": "old"},
              {"host": "core-mosquitto", "port": 1883, "username": "a", "password": "new"}]
    logins, real_sleep = [], asyncio.sleep

    async def mqtt_service():
        r = offers.pop(0) if offers else None
        if isinstance(r, Exception):
            raise r
        return r

    class Client:
        def __init__(self, host, port, username, password, **_):
            logins.append(password)

        async def __aenter__(self):
            raise ConnectionError("Not authorized")

        async def __aexit__(self, *_):
            pass
    monkeypatch.setattr(mod, "running_as_addon", lambda: True)
    monkeypatch.setattr(ha_api, "mqtt_service", mqtt_service)
    monkeypatch.setattr(mqtt_bridge.aiomqtt, "Client", Client)
    monkeypatch.setattr(asyncio, "sleep", lambda _: real_sleep(0))

    async def go():
        task = asyncio.create_task(svc._mqtt_loop())
        while len(logins) < 3:
            await real_sleep(0)
        task.cancel()
    asyncio.run(go())
    assert logins == ["old", "new", "new"]


def test_broker_from_the_options():
    base = {"cameras": [{"id": "a", "host": "x"}]}
    assert parse_options({**base, "mqtt_host": "", "mqtt_port": 1883}).mqtt is None
    m = parse_options({**base, "mqtt_host": "10.0.0.9", "mqtt_username": "u", "mqtt_password": "p"}).mqtt
    assert (m.host, m.port, m.username, m.password) == ("10.0.0.9", 1883, "u", "p")


@pytest.mark.parametrize("payload", ["[1]", "5", '{"name": 5, "start": [1]}', '{"cameras": 5}'])
def test_odd_commands_get_an_answer(tmp_path, payload):
    svc, sent = service(tmp_path), []
    asyncio.run(svc.start())

    class Bridge:
        connected = asyncio.Event()

        async def publish(self, topic, data, **_):
            sent.append(data)
    svc.bridge = Bridge()
    asyncio.run(svc.handle_cmd("schedule", payload))
    assert sent[0]["ok"] is False and sent[0]["error"]


def test_scheduler_loop_survives(tmp_path, monkeypatch):
    svc, passes, real_sleep = service(tmp_path), [], asyncio.sleep

    async def broken(now):
        passes.append(now)
        raise RuntimeError("boom")
    svc._scheduler_pass = broken
    monkeypatch.setattr(asyncio, "sleep", lambda _: real_sleep(0))

    async def go():
        task = asyncio.create_task(svc._scheduler_loop())
        while len(passes) < 3 and not task.done():
            await real_sleep(0)
        task.cancel()
    asyncio.run(go())
    assert len(passes) == 3


def test_scheduler_survives_a_job_it_cannot_handle(tmp_path):
    svc = service(tmp_path, "jobs:\n  - {slug: a, cameras: [front], start: '10:00Z', repeat: daily}\n" + GOOD)
    asyncio.run(svc.start())
    good = []

    def consider(job, cam, now):
        if job.slug == "a":
            raise RuntimeError("boom")
        good.append(job.slug)
    svc._consider = consider
    asyncio.run(svc._scheduler_pass(datetime.now(UTC)))
    assert good == ["good"]


def test_form_warnings(tmp_path):
    svc = service(tmp_path)
    asyncio.run(svc.start())
    form = {"cameras": ["front"], "start": "now", "duration": "01:00:00", "rate": "x300", "output": "video"}
    assert svc.estimate_for(form)["warnings"] == []
    svc.opts.min_free_gb_start = 1e9
    assert "Jobs don't start below" in svc.estimate_for(form)["warnings"][0]
    svc.opts.min_free_gb_start, svc.opts.min_free_gb_running = 0, 1e9
    assert "may stop early" in svc.estimate_for(form)["warnings"][0]
    assert not svc.estimate_for({**form, "cameras": []})["valid"]
    past = {**form, "start": "2020-01-01 10:00"}
    assert "already over" in svc.estimate_for(past)["name_error"]
    with pytest.raises(JobError, match="already over"):
        svc.job_from_fields(past)


def test_home_assistant_not_answering(tmp_path, monkeypatch):
    from app import ha_api, service as mod
    svc = service(tmp_path)
    replies = [RuntimeError("starting"), {"time_zone": "Europe/Oslo", "latitude": 60.0, "longitude": 10.0}]

    async def core_config():
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def sleep(_):
        pass
    monkeypatch.setattr(mod, "running_as_addon", lambda: True)
    monkeypatch.setattr(ha_api, "core_config", core_config)
    monkeypatch.setattr(mod.asyncio, "sleep", sleep)
    assert asyncio.run(svc._home())[0] == "Europe/Oslo"                 # waits for it the first time
    assert json.loads((tmp_path / "data" / "home.json").read_text())["latitude"] == 60.0
    replies.append(RuntimeError("starting"))
    assert asyncio.run(svc._home()) == ("Europe/Oslo", 60.0, 10.0)      # then uses what it knew

    async def follow(_):                                                 # and follows a move
        raise asyncio.CancelledError
    svc.clock = Clock("Europe/Oslo", 60.0, 10.0)
    replies.append({"time_zone": "Asia/Tokyo", "latitude": 35.0, "longitude": 139.0})
    monkeypatch.setattr(mod.asyncio, "sleep", follow)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(svc._home_loop())
    assert str(svc.clock.tz) == "Asia/Tokyo" and svc.clock.observer.latitude == 35.0


def test_password_stays_out_of_the_debug_log(monkeypatch, tmp_path, capfd):
    """Runs the app's own check of a camera with its login in the address, with everything logged."""
    from app import __main__ as main, selftest

    async def handler(request):
        return web.Response(body=b"no: " + request.query_string.encode(), content_type="text/html")

    async def snapshot_only(opts):
        async def use(g):
            await g.frame_for_slot(datetime.now(UTC), datetime.now(UTC) + timedelta(seconds=0.2))
            assert "isn't a picture" in g.stats.last_error and "s3cret" not in g.stats.last_error
        await _against(handler, use, username="u", password="s3cret", snapshot_path="/s?u={username}&p={password}")
        return 0
    monkeypatch.setenv("APP_OPTIONS", str(tmp_path / "o.json"))
    (tmp_path / "o.json").write_text(json.dumps({"log_level": "debug", "cameras": [{"id": "a", "host": "x"}]}))
    monkeypatch.setattr(sys, "argv", ["app", "selftest"])
    monkeypatch.setattr(selftest, "run_selftest", snapshot_only)
    import logging
    root = logging.getLogger()
    old, root.handlers, level = root.handlers, [], root.level
    try:
        main.main()
        for h in root.handlers:
            h.flush()
    finally:
        root.handlers = old
        root.setLevel(level)
    log = capfd.readouterr().err
    assert "snapshot failed" in log and "s3cret" not in log
