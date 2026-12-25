"""Rename the project in one step.

    python tools/rename.py <new_id> "<New Display Name>"
    e.g. python tools/rename.py skycam "SkyCam"

Changes exactly these places (nothing is found by searching for the old word):
  1. addon/app/naming.py  APP_ID / APP_NAME (every topic, entity id, event name, media folder derives from these)
  2. addon/config.yaml    `name:`, `slug:` and `panel_title:`
  3. ha/                  regenerated from ha_templates/ (package, dashboard, example automations)

new_id must be lowercase letters, digits and underscores (it becomes part of entity ids and event names).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from render_ha import current_name, render  # noqa: E402


def sub_once(path: Path, pattern: str, repl: str) -> None:
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(pattern, repl, text, count=1, flags=re.M)
    if n != 1:
        raise SystemExit(f"Could not find {pattern!r} in {path}")
    path.write_text(new, encoding="utf-8")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    new_id, new_name = sys.argv[1], sys.argv[2]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", new_id):
        raise SystemExit("new_id must match [a-z][a-z0-9_]*")
    old_id, old_name = current_name()
    sub_once(ROOT / "addon/app/naming.py", r'^APP_ID = ".*"$', f'APP_ID = "{new_id}"')
    sub_once(ROOT / "addon/app/naming.py", r'^APP_NAME = ".*"$', f'APP_NAME = "{new_name}"')
    sub_once(ROOT / "addon/config.yaml", r"^name: .*$", f"name: {new_name}")
    sub_once(ROOT / "addon/config.yaml", r"^slug: .*$", f"slug: {new_id}")
    sub_once(ROOT / "addon/config.yaml", r"^panel_title: .*$", f"panel_title: {new_name}")
    for p in render():
        print("regenerated", p.relative_to(ROOT))
    print(f"\nRenamed {old_id!r}/{old_name!r} -> {new_id!r}/{new_name!r}.")
    print("Before installing the renamed add-on on Home Assistant:")
    print(f"  - Run the OLD app's purge (or stop it) so the old MQTT entities are removed.")
    print(f"  - A new slug is a new app to HA: reinstall it, re-enter the camera settings, and move")
    print(f"    jobs.yaml from app_configs/<prefix>_{old_id}/ to app_configs/<prefix>_{new_id}/.")
    print(f"  - Media moves to /media/{new_id}/; existing files under /media/{old_id}/ are left alone.")
    print(f"  - Replace the HA package/dashboard/automations with the regenerated files in ha/.")


if __name__ == "__main__":
    main()
