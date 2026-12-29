# Contributing

Bug reports, ideas and pull requests are welcome. Please use the issue templates.

## Working on the code

- `addon/` is the app; `ha/` is generated from `ha_templates/` with `python tools/render_ha.py`, so never edit it by hand.
- Tests: `pip install -r addon/requirements.txt pytest`, then `python -m pytest tests/test_parse_jobs.py`.
- To run the app without Home Assistant, see the notes at the top of `test.ps1` (Docker) and
  `tools/fake_camera.py` (a simulated camera).
- To rename the project, use `tools/rename.py`, never search-and-replace.

## Rules

- File names (`<job>__<camera>__<UTC time>`) and entity ids are permanent. Don't change them.
- Nothing may be deleted from disk without the user's confirmation (README, "Keep rules and clean-up").
- Never commit passwords, private addresses or real camera pictures.
- Say "app", not "add-on", in anything users read, and don't assume it runs on a Raspberry Pi.

## Releasing

1. Raise `version` in `addon/config.yaml` and add an entry to `addon/CHANGELOG.md`.
2. Bring the README up to date. If the page looks different, run `python tools/screenshots.py`.
3. Push to a `test/...` branch first. Home Assistant offers whatever is on `main` to every user, so merge only
   when the tests pass. The GitHub release is then published automatically.
