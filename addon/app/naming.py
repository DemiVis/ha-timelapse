"""Single source of truth for the add-on's name.

Every identifier the outside world sees (MQTT topics, entity IDs, HA event
names, media folder, log prefix) is derived from APP_ID / APP_NAME below.
To rename the project, run `python tools/rename.py <new_id> "<New Name>"`
from the repo root instead of editing by hand; it also updates the add-on
manifest and regenerates the Home Assistant YAML.
"""

import os

# --- RENAME MARKERS: tools/rename.py rewrites the two lines below ---
APP_ID = "timelapse"
APP_NAME = "Timelapse"
# --- END RENAME MARKERS ---

# Test mode keeps a local Docker run from colliding with the real add-on.
TEST_MODE = os.environ.get("APP_TEST_MODE", "").lower() in ("1", "true", "yes")

ID = f"{APP_ID}_test" if TEST_MODE else APP_ID
DISPLAY_NAME = f"{APP_NAME} (test)" if TEST_MODE else APP_NAME

TOPIC_ROOT = ID                     # e.g. timelapse/...
ENTITY_PREFIX = ID                  # e.g. sensor.timelapse_front_status
EVENT_STARTED = f"{ID}_started"
EVENT_FINISHED = f"{ID}_finished"
EVENT_FAILED = f"{ID}_failed"
EVENT_RENDERED = f"{ID}_rendered"   # a frames series was (re)made into a video
EVENT_CLEANUP = f"{ID}_cleanup"     # daily: runs the keep rules deleted, or that wait for confirmation
MEDIA_SUBDIR = ID                   # /media/<this>/videos, /frames, /posters
DEVICE_ID = f"{ID}_addon"
