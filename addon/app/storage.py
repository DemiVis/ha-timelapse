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
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


def set_aside(path: Path, move: bool = False) -> str | None:
    """Copy a file that can't be read, before the app writes a new one in its place. Returns the copy's name."""
    copy = path.with_name(f"{path.name}.broken-{datetime.now():%Y%m%d-%H%M%S}")
    try:
        os.replace(path, copy) if move else shutil.copy2(path, copy)
    except OSError as e:
        log.error("Couldn't keep a copy of the unreadable %s: %s", path.name, e)
        return None
    log.warning("%s couldn't be read; its contents are kept in %s", path.name, copy.name)
    return copy.name


def why_unreadable(e: Exception) -> str:
    """What is wrong with a file, in one line; for YAML with the place."""
    mark = getattr(e, "problem_mark", None)
    if mark is not None:
        return f"line {mark.line + 1}, column {mark.column + 1}: {e.problem}"
    return " ".join(str(e).split())


class JsonFile:
    def __init__(self, path: Path, default: dict):
        self.path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            wrong = not isinstance(data, dict) or any(type(data[k]) is not type(v) for k, v in default.items()
                                                      if k in data and isinstance(v, (dict, list)))
            if wrong:
                raise ValueError("not what this file should hold")
            self.data = {**default, **data}
        except FileNotFoundError:
            self.data = default
        except (OSError, ValueError) as e:
            log.error("Can't read %s (%s); starting with an empty one", path.name, e)
            set_aside(path, move=True)              # or every start would make another copy
            self.data = default

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, self.path)
