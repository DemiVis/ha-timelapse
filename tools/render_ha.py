"""Render ha_templates/*.tmpl into ha/ using the name in addon/app/naming.py.

    python tools/render_ha.py
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def current_name() -> tuple[str, str]:
    text = (ROOT / "addon/app/naming.py").read_text(encoding="utf-8")
    app_id = re.search(r'^APP_ID = "([^"]+)"', text, re.M).group(1)
    app_name = re.search(r'^APP_NAME = "([^"]+)"', text, re.M).group(1)
    return app_id, app_name


def render() -> list[Path]:
    app_id, app_name = current_name()
    out_dir = ROOT / "ha"
    out_dir.mkdir(exist_ok=True)
    written = []
    for tmpl in sorted((ROOT / "ha_templates").glob("*.tmpl")):
        text = tmpl.read_text(encoding="utf-8").replace("__APP_NAME__", app_name).replace("__APP__", app_id)
        out = out_dir / tmpl.name.removesuffix(".tmpl")
        if out.name == "package.yaml":
            out = out_dir / f"{app_id}_package.yaml"
        for old in out_dir.glob("*_package.yaml"):
            if old != out:
                old.unlink()
        out.write_text(text, encoding="utf-8")
        written.append(out)
    return written


if __name__ == "__main__":
    for p in render():
        print("wrote", p.relative_to(ROOT))
