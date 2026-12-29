"""MQTT discovery entities, state publishing and command handling."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

import aiomqtt

from . import naming
from .storage import JsonFile

log = logging.getLogger(__name__)
DISCOVERY = "homeassistant"

Handler = Callable[[str, str], Awaitable[None]]


def oid(*parts: str) -> str:
    """Object id for entity ids: hyphens are not allowed there."""
    return "_".join(p.replace("-", "_") for p in parts if p)


class Bridge:
    def __init__(self, host: str, port: int, username: str | None, password: str | None,
                 version: str, registry: JsonFile):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.version = version
        self.root = naming.TOPIC_ROOT
        self.avail = f"{self.root}/status"
        self.client: aiomqtt.Client | None = None
        self.connected = asyncio.Event()
        self.registry = registry                  # discovery topics we own (for cleanup)
        self.registry.data.setdefault("topics", [])
        self.on_form: Handler | None = None       # (field, value)
        self.on_cmd: Handler | None = None        # (command, payload)
        self.on_job: Handler | None = None        # ("slug/action", payload)
        self.on_camera: Handler | None = None     # ("camera/action", payload)
        self.on_rediscover: Callable[[], Awaitable[None]] | None = None

    # ----------------------------------------------------------- plumbing
    @property
    def device(self) -> dict:
        return {"identifiers": [naming.DEVICE_ID], "name": naming.DISPLAY_NAME,
                "manufacturer": "Timelapse for Home Assistant", "model": naming.APP_NAME, "sw_version": self.version}

    async def run_forever(self, ask_login: Callable[[], Awaitable[tuple | None]] | None = None) -> None:
        """Stay connected. ask_login returns the broker's present host, port, username and password: they
        change when the broker app is installed again."""
        will = aiomqtt.Will(self.avail, "offline", retain=True)
        last_error = None
        while True:
            try:
                async with aiomqtt.Client(self.host, self.port, username=self.username,
                                          password=self.password, will=will,
                                          identifier=f"{naming.ID}-addon") as client:
                    self.client = client
                    await client.subscribe(f"{self.root}/form/+/set")
                    await client.subscribe(f"{self.root}/cmd/+")
                    await client.subscribe(f"{self.root}/job/+/+/set")
                    await client.subscribe(f"{self.root}/camera/+/+/set")
                    await client.subscribe(f"{DISCOVERY}/status")
                    await client.publish(self.avail, "online", retain=True)
                    self.connected.set()
                    last_error = None
                    log.info("MQTT connected to %s:%s", self.host, self.port)
                    if self.on_rediscover:
                        await self.on_rediscover()
                    async for msg in client.messages:
                        await self._dispatch(str(msg.topic), msg.payload.decode("utf-8", "replace"))
            except Exception as e:  # noqa: BLE001
                self.connected.clear()
                self.client = None
                if str(e) != last_error:              # a broker that stays away: say it once
                    log.error("No MQTT connection to %s:%s (%s); trying again every 10 s", self.host, self.port, e)
                last_error = str(e)
                await asyncio.sleep(10)
                if ask_login and (now := await ask_login()):
                    self.host, self.port, self.username, self.password = now

    async def _dispatch(self, topic: str, payload: str) -> None:
        try:
            parts = topic.split("/")
            if topic == f"{DISCOVERY}/status":
                if payload == "online" and self.on_rediscover:
                    await asyncio.sleep(2)
                    await self.on_rediscover()
            elif parts[1] == "form" and self.on_form:
                await self.on_form(parts[2], payload)
            elif parts[1] == "cmd" and self.on_cmd and parts[2] != "result":
                await self.on_cmd(parts[2], payload)
            elif parts[1] == "job" and self.on_job:
                await self.on_job(f"{parts[2]}/{parts[3]}", payload)
            elif parts[1] == "camera" and self.on_camera:
                await self.on_camera(f"{parts[2]}/{parts[3]}", payload)
        except Exception:  # noqa: BLE001
            log.exception("Error handling MQTT message on %s", topic)

    async def publish(self, topic: str, payload, retain: bool = False) -> None:
        if self.client is None:
            return
        if not isinstance(payload, (str, bytes)):
            payload = json.dumps(payload, default=str)
        try:
            await self.client.publish(topic, payload, retain=retain)
        except aiomqtt.MqttError as e:
            log.warning("MQTT publish to %s failed: %s", topic, e)

    # ---------------------------------------------------------- discovery
    async def discover(self, component: str, object_id: str, name: str, extra: dict) -> None:
        topic = f"{DISCOVERY}/{component}/{naming.ID}/{object_id}/config"
        cfg = {
            "name": name,
            "unique_id": f"{naming.ID}_{object_id}",
            "default_entity_id": f"{component}.{naming.ENTITY_PREFIX}_{object_id}",
            "availability_topic": self.avail,
            "device": self.device,
            **extra,
        }
        await self.publish(topic, cfg, retain=True)
        if topic not in self.registry.data["topics"]:
            self.registry.data["topics"].append(topic)
            self.registry.save()

    async def undiscover(self, *object_ids: str) -> None:
        """Remove the entities with exactly these object ids."""
        drop = set(object_ids)
        keep = []
        for t in self.registry.data["topics"]:
            if t.split("/")[3] in drop:
                await self.publish(t, "", retain=True)
            else:
                keep.append(t)
        if keep != self.registry.data["topics"]:
            self.registry.data["topics"] = keep
            self.registry.save()

    async def purge_all(self) -> int:
        n = 0
        for t in self.registry.data["topics"]:
            await self.publish(t, "", retain=True)
            n += 1
        self.registry.data["topics"] = []
        self.registry.save()
        await self.publish(self.avail, "", retain=True)
        return n

    def state_topic(self, object_id: str) -> str:
        return f"{self.root}/state/{object_id}"

    def attr_topic(self, object_id: str) -> str:
        return f"{self.root}/attr/{object_id}"
