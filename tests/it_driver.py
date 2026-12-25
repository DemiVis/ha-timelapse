"""Integration driver: talks to a running service over MQTT like Home Assistant would."""
import asyncio, json, sys, time
import aiomqtt

ROOT = "timelapse_test"
LOG = []

async def main(step: str):
    async with aiomqtt.Client("127.0.0.1", 18830, identifier=f"driver-{step}") as c:
        await c.subscribe("#")
        async def reader():
            async for m in c.messages:
                LOG.append((time.time(), str(m.topic), m.payload.decode(errors="replace")))
        rt = asyncio.create_task(reader())
        async def pub(t, p): await c.publish(t, p if isinstance(p, str) else json.dumps(p))
        async def wait_for(pred, timeout):
            t0 = time.time()
            while time.time() - t0 < timeout:
                for _, t, p in LOG:
                    if pred(t, p): return t, p
                await asyncio.sleep(0.2)
            return None
        if step == "form":
            await asyncio.sleep(1.5)
            for f, v in [("camera", "all"), ("start", "now"), ("duration", "00:00:10"), ("rate", "1s"),
                         ("name", "Form test east"), ("keep_frames", "OFF"), ("notify_finished", "OFF")]:
                await pub(f"{ROOT}/form/{f}/set", v); await asyncio.sleep(0.3)
            est = [p for _, t, p in LOG if t == f"{ROOT}/form/estimate"]
            print("ESTIMATE:", est[-1] if est else None)
            print("ESTIMATE ATTR:", [p for _, t, p in LOG if t == f"{ROOT}/form/estimate/attr"][-1][:400])
            await pub(f"{ROOT}/form/submit/set", "PRESS")
            r = await wait_for(lambda t, p: t.endswith("event/timelapse_test_finished") and "form-test-east" in p, 30)
            print("FINISHED:", r[1][:400] if r else "TIMEOUT")
        elif step == "cancel":
            await pub(f"{ROOT}/cmd/schedule", {"camera": "front", "preset": "clouds", "duration": "00:00:30",
                                               "rate": "1s", "name": "Cancel me"})
            r = await wait_for(lambda t, p: t.endswith("cmd/result"), 5); print("RESULT:", r)
            await asyncio.sleep(5)
            await pub(f"{ROOT}/cmd/cancel", {"slug": "cancel-me"})
            r = await wait_for(lambda t, p: t.endswith("event/timelapse_test_finished") and "cancel-me" in p, 15)
            print("CANCELLED FINISH:", r[1][:300] if r else "TIMEOUT")
        elif step == "schedule_long":
            await pub(f"{ROOT}/cmd/schedule", {"camera": "front", "start": "now", "duration": "00:00:40",
                                               "rate": "1s", "name": "Resume test", "slug": "resume-test"})
            r = await wait_for(lambda t, p: t.endswith("cmd/result"), 5); print("RESULT:", r)
        elif step == "wait_resume":
            r = await wait_for(lambda t, p: t.endswith("event/timelapse_test_finished") and "resume-test" in p, 60)
            print("RESUME FINISH:", r[1][:500] if r else "TIMEOUT")
        elif step == "fail":
            await pub(f"{ROOT}/cmd/schedule", {"camera": "back", "start": "now", "duration": "00:01:00",
                                               "rate": "1s", "name": "Fail test", "slug": "fail-test"})
            r = await wait_for(lambda t, p: t.endswith("event/timelapse_test_failed") and "fail-test" in p, 40)
            print("FAILED EVENT:", r[1][:500] if r else "TIMEOUT")
        elif step == "bad":
            await pub(f"{ROOT}/cmd/schedule", {"camera": "front", "start": "whenever", "rate": "x5"})
            r = await wait_for(lambda t, p: t.endswith("cmd/result"), 5); print("BAD RESULT:", r)
        elif step == "dump":
            await asyncio.sleep(2)
            topics = sorted({t for _, t, _ in LOG if t.endswith("/config")})
            print(len(topics), "discovery topics"); print("\n".join(topics))
            for _, t, p in LOG:
                if t in (f"{ROOT}/state/next_job", f"{ROOT}/state/front_status", f"{ROOT}/attr/front_status",
                         f"{ROOT}/state/job_series_front", f"{ROOT}/attr/job_series_front", f"{ROOT}/form/estimate"):
                    print(t, "=>", p[:300])
        rt.cancel()

asyncio.run(main(sys.argv[1]))
