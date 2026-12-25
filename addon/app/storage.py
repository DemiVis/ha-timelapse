"""Small persistent state in the add-on's private /data folder.

state.json  - which occurrence each job last completed, and any run in
              progress (so a restart can resume it as a new part)
stats.json  - measured average frame size per camera (for estimates)
form.json   - the values last entered in the Home Assistant form

All of these are a few KB and are rewritten rarely (per run start/end,
once a minute while running, and when the form changes).
"""

from __future__ import annotations

import json
import os
from pathlib import Path


class JsonFile:
    def __init__(self, path: Path, default: dict):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = default

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, self.path)
