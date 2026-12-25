# Timelapse

Scheduled camera timelapses from HTTP snapshots, encoded straight to video.

**Configuration:** add each camera's `host`, `username` and `password` (a view-only camera account is
best). Camera `id`s are permanent because they are part of every file name. MQTT (the Mosquitto broker app)
and your location/time zone come from Home Assistant automatically.

**Schedule page:** turn on *Show in sidebar* on the Info tab, then open "Timelapse" in the sidebar
to see camera status and create, edit, enable/disable, stop or delete jobs, preview a running job,
play or download videos, step through saved frames, and confirm clean-ups from keep rules.

**Jobs** live in `jobs.yaml` in this app's config folder (`app_configs/476d776f_timelapse/`, or
`app_configs/local_timelapse/` for a copy in `/local_apps`). Edit it directly or
use the "New job" form entities on the *Timelapse* MQTT device. Output goes to `/media/timelapse/`
(videos, frames, posters) and shows up in the Media panel.

**Fastest rate:** Amcrest IP5M-T1179EW cameras serve about one snapshot per second, so use one frame
every 2 s (x60) or slower. This is a camera limit; see the full reference.

**Events:** `timelapse_started`, `timelapse_finished`, `timelapse_failed`, `timelapse_rendered`,
`timelapse_cleanup`. Finished/failed carry `notify` (the job's notify setting) for your automation to check.

**Deleting files:** only through keep rules you set per job (confirmed on the Files tab) or the
*Delete files* button on a run. Protected jobs and runs marked Keep are never deleted.

Full reference: https://github.com/DemiVis/ha-timelapse
