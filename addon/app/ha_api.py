"""Talking to the Supervisor / Home Assistant when running as an add-on."""

from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger(__name__)
SUPERVISOR = "http://supervisor"


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"}


async def mqtt_service() -> dict | None:
    """Broker details from the Supervisor, or None if there is no broker app (for example Mosquitto)."""
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{SUPERVISOR}/services/mqtt", headers=_headers())
        if r.status_code != 200:
            log.debug("The Supervisor has no MQTT service (HTTP %s)", r.status_code)
            return None
        return r.json().get("data")


async def core_config() -> dict:
    """Home Assistant's location and time zone."""
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{SUPERVISOR}/core/api/config", headers=_headers())
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        return r.json()


async def fire_event(event_type: str, data: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SUPERVISOR}/core/api/events/{event_type}", headers=_headers(), json=data)
            if r.status_code >= 300:
                log.error("Firing %s failed: HTTP %s %s", event_type, r.status_code, r.text[:200])
    except httpx.HTTPError as e:
        log.error("Firing %s failed: %s", event_type, e)


async def call_service(domain: str, service: str, data: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{SUPERVISOR}/core/api/services/{domain}/{service}", headers=_headers(), json=data)
            if r.status_code >= 300:
                log.error("Calling %s.%s failed: HTTP %s %s", domain, service, r.status_code, r.text[:200])
    except httpx.HTTPError as e:
        log.error("Calling %s.%s failed: %s", domain, service, e)


async def notify(notification_id: str, title: str, message: str) -> None:
    await call_service("persistent_notification", "create",
                       {"notification_id": notification_id, "title": title, "message": message})


async def dismiss(notification_id: str) -> None:
    await call_service("persistent_notification", "dismiss", {"notification_id": notification_id})
