# Contributing

Bug reports, ideas and pull requests are welcome. Please use the issue templates.

- Layout, tests and how to run the app on your PC: [Development](README.md#development).
- The project's name lives only in `addon/app/naming.py`; use `tools/rename.py`, never search-and-replace.
- `ha/` is generated: edit `ha_templates/`, then run `python tools/render_ha.py`.
- File names (`<slug>__<camera>__<UTC time>`) and entity ids are permanent. Don't change them.
- Nothing may be deleted from disk without the confirmation rules in the README, "Keep rules and clean-up".
- Never commit passwords, private addresses or real camera pictures.
- Say "app", not "add-on", in anything users read.
