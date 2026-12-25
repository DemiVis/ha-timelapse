<p align="center"><img src="images/icon.svg" width="128" alt="Timelapse icon: the sun moving across a dusk sky"></p>
<h1 align="center">Timelapse for Home Assistant</h1>
<p align="center">Scheduled timelapses from your network cameras, made and managed inside Home Assistant.</p>
<p align="center">
<a href="addon/CHANGELOG.md"><img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FDemiVis%2Fha-timelapse%2Fmain%2Faddon%2Fconfig.yaml&query=%24.version&label=version&color=41BDF5" alt="Version"></a>
<a href="https://github.com/DemiVis/ha-timelapse/actions/workflows/test.yaml"><img src="https://github.com/DemiVis/ha-timelapse/actions/workflows/test.yaml/badge.svg" alt="Tests"></a>
<img src="https://img.shields.io/badge/arch-aarch64%20%7C%20amd64-green.svg" alt="Architectures: aarch64, amd64">
<a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>
<p align="center"><a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FDemiVis%2Fha-timelapse"><img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Add this repository to Home Assistant"></a></p>

![Jobs in the Home Assistant sidebar](images/jobs.png)

A Home Assistant app (formerly "add-on"). It takes frames from each camera's HTTP snapshot URL and
encodes them straight into a video, so no frame files pile up on disk unless you ask for them. You
manage jobs, runs, cameras and files from a page in the sidebar.

## Features

- One-time, daily and sunrise/sunset-relative jobs, on one or several cameras
- Still-frame series (for example one frame a day for a year), turned into a video automatically
- Keep rules per job; nothing is deleted until you confirm it
- Events for your own notifications, MQTT entities, and scripts to schedule jobs from automations
- Survives Home Assistant restarts: it runs in its own container

Developed and tested with Amcrest IP5M-T1179EW-AI-V3 cameras. Other cameras with an HTTP snapshot URL
and digest or basic login should work but are untested.

| New job | Runs, on a phone |
|---|---|
| <img src="images/new-job.png" width="560" alt="The new job form"> | <img src="images/runs-phone.png" width="260" alt="The list of runs on a phone"> |

(Screenshots use a drawn demo scene, not a real camera.)

**Needs:** Home Assistant OS (or another install with apps) and the Mosquitto broker app with the MQTT
integration. The app is built on your device when you install or update it, which takes a few minutes.

## Install

1. Press the **Add repository** button at the top of this page, or: Settings → Apps → **Install app** → ⋮ → **Repositories** → add
   `https://github.com/DemiVis/ha-timelapse` (exactly like this, without `.git`: Home Assistant makes the
   app's id from this address).
2. Open **Timelapse** in the store and press **Install**.
3. **Configuration** tab: fill in each camera's `id`, `name`, `host`, `username` and `password` (a view-only
   camera account is best). The `id` is permanent: it is part of every file name. MQTT and your
   location and time zone come from Home Assistant.
4. **Info** tab: turn on *Start on boot*, *Watchdog* and *Show in sidebar*, then **Start**. Check the **Log** tab.
5. Open **Timelapse** in the sidebar and press **+ New job**.

Optional extras, in [`ha/`](ha/): `timelapse_package.yaml` (scripts to schedule and stop jobs from
automations), `automations_example.yaml` (phone notifications) and `dashboard_view.yaml`.

If the app doesn't appear: Settings → System → Logs → choose **Supervisor** (top right) for the reason.

## Update

Updates show up in Home Assistant like any other app's. Settings, jobs, history and files are kept.

## Moving from a local copy

An app installed from `/local_apps` and the same app installed from this repository are two different
apps to Home Assistant (`local_timelapse` and `476d776f_timelapse`). Videos, frames, entities, events
and scripts are shared; settings, jobs and history are not. **Never run both at once.** Pick a time
when no job is running or about to start.

1. Local app → Configuration → ⋮ → *Edit in YAML*: copy everything.
2. Install this version, paste that into its Configuration and save. **Don't start it yet.**
3. Stop the local app and turn off its *Start on boot* and *Watchdog*. Don't uninstall it yet.
4. In the Terminal & SSH app, copy the jobs and Keep marks, then the run history (a backup is the only
   way to reach it):
   ```sh
   mkdir -p /app_configs/476d776f_timelapse
   cp /app_configs/local_timelapse/*.yaml /app_configs/476d776f_timelapse/
   ha backups new --name timelapse-move --filename timelapse-move.tar --app local_timelapse --location=.local
   F=$(tar -tf /backup/timelapse-move.tar | grep local_timelapse.tar.gz)
   tar -xOf /backup/timelapse-move.tar "$F" | tar -xzOf - data/state.json > /app_configs/476d776f_timelapse/import-state.json
   ls -l /app_configs/476d776f_timelapse/
   ```
   `import-state.json` must not be 0 bytes.
5. Start the new app. Its log says `Imported N run(s) of history`.
6. Change `/local_timelapse` to `/476d776f_timelapse` in your notification automations.
7. When you're happy with it, uninstall the local app and delete the backup `timelapse-move` (it contains
   your camera passwords).

To go back: stop the new app, start the local one.

---

## Reference

### App configuration (Configuration tab)
| Option | Default / example | What it does |
|---|---|---|
| `cameras` → `id` | `front` | Permanent camera id, part of every file name. a-z 0-9 - only. |
| `cameras` → `name` | `Front camera` | Display name in HA. |
| `cameras` → `host` | `192.168.1.50` | Camera IP address. |
| `cameras` → `username` / `password` | a view-only camera account | Camera login. |
| `cameras` → `port` | 80 (pre-filled) | The camera's **web/HTTP** port, the one its web page opens on. |
| `cameras` → `snapshot_path` | pre-filled | Default `/cgi-bin/snapshot.cgi?channel=1` (Amcrest/Dahua). |
| `cameras` → `auth` | `digest` (pre-filled) | Amcrest uses digest login; `basic` only for other cameras. |
| `playback_fps` | 30 | Frame rate of finished videos; rates like x300 are relative to it. |
| `max_bitrate_mbps` | 30 | Video bitrate cap (see "Video size and quality"). |
| `crf` | 20 | Quality target; lower = better and bigger. |
| `encoder_preset` | veryfast | Encoder speed/size trade-off. |
| `encoder_threads` | 2 | CPU threads per running video. |
| `min_free_gb_start` / `min_free_gb_running` | 10 / 5 | Disk-space guard (GB). |
| `log_level` | info | `debug` adds per-request detail, including the HTTP library's own lines. |

As YAML (⋮ → Edit in YAML on the Configuration tab):
```yaml
cameras:
  - id: front
    name: Front camera
    host: 192.168.1.50
    port: 80
    username: YOUR_VIEW_ONLY_USER
    password: YOUR_PASSWORD
    snapshot_path: /cgi-bin/snapshot.cgi?channel=1
    auth: digest
playback_fps: 30
max_bitrate_mbps: 30
crf: 20
encoder_preset: veryfast
encoder_threads: 2
min_free_gb_start: 10
min_free_gb_running: 5
log_level: info
```
A rejected login is tried at most twice, then that camera is stopped (status `login_failed`, jobs
fail with `auth_failed`) so the camera doesn't lock the account. Fix the login and restart the app,
or press "<camera> retry camera login".

### jobs.yaml
```yaml
jobs:
- slug: sunset-front            # a-z 0-9 - ; used in file names
  name: Front sunset            # any text
  cameras: [front]              # one or more camera ids; each records its own video/frames
  start: sunset-45m             # see formats below
  repeat: daily                 # none | daily
  days: [mon, wed, fri]         # optional, daily only
  duration: "01:30:00"          # hh:mm:ss; "0" = one frame per occurrence
  rate: sunset                  # preset, x300, or interval (10s)
  output: video                 # video | frames
  render: auto                  # auto | off | weekly | monthly (videos from saved frames)
  keep_frames: false            # also save every frame of a video job
  enabled: true
  notify_finished: true         # passed to automations as `notify` on timelapse_finished
  notify_failed: true           # ... and on timelapse_failed
  protected: false              # true: the app never deletes this job's files
  keep_runs: 30                 # optional keep rules, see "Keep rules and clean-up"
  keep_days: 90
  keep_gb: 20
  series_rolling_ok: false      # needed with keep rules on a job that saves frames
```
A 0.4 file (single `camera:`) is converted on the first start of 0.5, with a copy kept as
`jobs.yaml.0.4-backup`. Daily frames-only jobs (the year series) are converted with
`notify_finished: false` and `protected: true`; everything else notifies and is unprotected.
The app reloads the file within 5 s of a change. Edits from HA are written back (comments
are not kept; invalid entries are kept as-is and reported in `sensor.timelapse_jobs`).
One-time jobs are removed from the file after they run; results stay in history.

| Field | Accepts |
|---|---|
| start | `now`, `16:00`, `2026-12-05 16:00`, `00:00Z` / `00:00 UTC`, `sunset`, `sunset-45m`, `sunrise+10m` |
| duration | `01:30:00`, `90m`, `1h30m`, `45s`, `0` |
| rate | preset name, `x300` (speed-up at playback fps), `10s`, `every 2s`, `24h`. Minimum 1 s, but see the camera limit below: use 2 s or slower. |

One-time starts like `now`, `16:00` or `sunset-45m` are pinned to a real date when saved.

### Presets (30 fps playback)
| Preset | Rate | Interval | Default run | Frames | Video |
|---|---|---|---|---|---|
| sunset / sunrise | x300 | 10 s | start sunset/sunrise −45 min, 1:30:00 | 540 | 18 s |
| storm | x60 | 2 s | 1:00:00 | 1,800 | 60 s |
| clouds | x150 | 5 s | 2:00:00 | 1,440 | 48 s |
| daylight | x900 | 30 s | from sunrise, 10:00:00 | 1,200 | 40 s |
| daily-frame | 1/day | 24 h | 00:00Z daily, frames only | 365/yr | — |

### Files (under /media/timelapse/)
```
videos/<slug>__<camera>__<YYYYMMDDTHHMMSSZ>.mp4     start time of the run, UTC
frames/<slug>__<camera>__<YYYYMMDDTHHMMSSZ>.jpg     scheduled time of that frame, UTC
posters/<same as video>.jpg                         last frame (for notifications)
```
Regex: `^(?P<slug>[a-z0-9-]+)__(?P<camera>[a-z0-9-]+)__(?P<ts>\d{8}T\d{6}Z)\.(jpg|mp4)$`
Each saved JPEG carries a comment with the job name, slug, camera, scheduled and actual capture
time (ms). Videos are fragmented MP4 (playable even if interrupted) with the job name as title.
The app deletes files only as described under "Keep rules and clean-up".

### Camera limit: one snapshot per second (use 2 s or slower)
Measured on both IP5M-T1179EW-AI-V3 cameras (firmware 2.880.00AC003.0.R, 2025-03-19) at 3072x2048:
back-to-back snapshot requests take a median of 994-1,001 ms (fastest 231 ms), i.e. the camera hands
out about one new snapshot per second. In a 30-second test at one frame per second, one camera missed 0
frames and the other 10. So **2 s is the shortest reliable interval with these cameras**, which
is why the fastest rate button (storm) is x60. This is a limit of the cameras' snapshot service, not of
the app. Faster rates would need frames pulled from the camera's video stream instead (not built;
it costs continuous video decoding on the Pi).

### Video size and quality
`max_bitrate_mbps` (default 30) caps the video bitrate, with a 2-second burst buffer, so a video's
true maximum size is `max_bitrate_mbps x (seconds + 2) / 8` MB; that is the "max" in the estimate
(sunset at 30 Mbps: 30 x (18 + 2) / 8 = 75 MB). After a camera has finished a video of 5 s or more,
the estimate also shows a typical size ("~") from that camera's measured bitrate. At 3072x2048 the
CRF 20 target needed 25-36 Mbps in testing, so the cap is what limits quality; `bitratetest`
shows the trade-off on your own scenes.

### Behaviour
- Frames are taken on a fixed grid: start + k × interval. A slot may be fetched up to
  min(0.9 × interval, 60 s) late; if it fails, the previous frame is repeated so the video's
  pacing stays even (counted as *missed*).
- Two jobs on the same camera at the same moment share one snapshot request.
- App down at a start time: a timed job starts late and runs the rest of its window; a
  single-frame job is taken only if less than 60 s late. Stopped mid-run: it resumes as a new
  part, and the parts are joined at the end.
- A daily job never overlaps itself (a new occurrence is skipped while the previous runs).
- Disk: a job won't start below `min_free_gb_start` (10 GB); a running job stops cleanly,
  keeping its partial video, below `min_free_gb_running` (5 GB).
- No frame for 10 min (or 3 intervals, whichever is longer): the run fails as `camera_unreachable`.

### Events (HA event bus, also on MQTT `timelapse/event/<type>`)
A job with several cameras fires each event once per camera.
- `timelapse_started`: slug, name, camera, output, started_at, occurrence
- `timelapse_finished`: + ended_at, frames, missed_frames, cancelled, video_path, media_url,
  media_content_id, poster_url, video_seconds, video_bytes, parts (frames jobs: frames_saved),
  notify (the job's "notify when finished" setting)
- `timelapse_rendered`: see "Videos from saved frames"
- `timelapse_failed`: + reason (`auth_failed` | `camera_unreachable` | `disk_low` | `encoder_error` | `render_error`), message,
  frames, partial_video_path, partial_media_url, notify (the job's "notify when it fails" setting)
- `timelapse_cleanup`: after a clean-up that deleted runs or left some waiting: at, reason,
  deleted_runs, deleted_bytes, pending_runs, pending_bytes, needs_confirmation, jobs

To skip notifications for jobs that have them off, add this condition to your automation
(events without the flag still notify):
```yaml
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.notify | default(true) }}"
```

### Entities (device "Timelapse")
Status: `sensor.timelapse_active_jobs`, `_jobs`, `_next_job`, `_free_space`, `_last_video`,
`_cleanup_pending` (runs waiting for your OK; attributes bytes, jobs, last clean-up);
per camera `_<cam>_status` (ok / capturing / unreachable / login_failed / not checked; attributes
`check`, `checked_at`, `last_error`; a failed startup check also raises an HA notification), `_<cam>_frame_size`,
`_<cam>_snapshot_time`, and `button.timelapse_<cam>_retry_login`.
Form: `select.timelapse_form_camera` (a camera or `all`), `_repeat`, `_output`,
`text.timelapse_form_start/duration/rate/name/slug/keep_runs/keep_days/keep_gb`,
`switch.timelapse_form_keep_frames/notify_finished/notify_failed/protected/series_rolling_ok`,
`sensor.timelapse_form_estimate`, `button.timelapse_form_submit`. (0.5 removed the preset select.)
Per job: `sensor.timelapse_job_<slug>`, `switch.…_enabled`, `button.…_cancel` (stop current run),
`button.…_delete` (disabled by default).

### MQTT commands (JSON)
`timelapse/cmd/schedule` (same fields as the script; `camera` takes one id, `"front, back"` or
`"all"`, or send `cameras` as a list), `timelapse/cmd/cancel` `{"slug": ...}`,
`timelapse/cmd/delete`, `timelapse/cmd/enable`, `timelapse/cmd/disable`, `timelapse/cmd/reload`.
Results on `timelapse/cmd/result`.

### Schedule page
"Timelapse" in the HA sidebar (turn on *Show in sidebar* on the app's Info tab). Four tabs, each a
list of one-line rows; tap a row for its details and buttons:
- **Jobs**: status, cameras and next start or progress. Expanded: schedule, notify and keep
  settings, per-camera progress, *Preview* (newest frame every 5 s, and *Video so far*, about 20
  frames behind because of the encoder's look-ahead), *Stop run*, *Make video now*, enable/disable,
  edit, duplicate, delete. The editor has quick buttons for start times and rates (or type your
  own), camera checkboxes with *All*, notify and keep settings, and the live estimate with the
  exact file names. A job's slug can't change after creation (it is in its file names). Deleting
  a job never deletes files it already made.
- **Runs**: the last 50 runs (running ones on top), one row per camera. Expanded: result, frames,
  size on disk, *Play* (browser player, new tab), *Download* (through Home Assistant's own media
  link, so it can be resumed), *Frames* (step through that run's
  saved frames, full size, ← → keys or swipe), *Keep* / *Remove Keep*, and *Delete files* (asks
  twice; not for protected jobs or runs marked Keep).
- **Cameras**: status from every snapshot the jobs take (last frame, response time, latest
  failure), and *Retry camera login* when a login was rejected.
- **Files**: clean-up (below), saved-frame sets with *View frames*, *Make video* and the series
  video's *Play* / *Download*, and *Open in HA media browser* (opens this app's media folder).
In the local Docker test the page is at http://localhost:8099.

### Keep rules and clean-up
Nothing is deleted unless you set keep rules on a job (or press *Delete files* on a run).
- Per job, optional: `keep_runs` (newest N runs, counted per camera), `keep_days` (runs newer
  than N days), `keep_gb` (newest runs up to N GB, all the job's cameras together). A run is
  deleted when it breaks **any** of them. A run's video, poster and frames go together.
- Never deleted: runs marked *Keep* (stored in `retention.yaml` beside jobs.yaml), every file of
  a `protected` job, runs still recording, runs of deleted jobs, and series videos.
- A job that saves frames and also has keep rules needs `series_rolling_ok: true` ("I
  understand" in the editor): its series video can then only cover the frames that are kept.
- Confirmation: the first deletion ever, and any new or changed rule that would delete
  something, always wait on the Files tab for you to press *Delete*. With *Delete
  automatically once I've confirmed a job's keep rules* on, rules you have confirmed then
  delete by themselves in the daily clean-up (04:00 local); with it off (the default) every
  clean-up waits for you. *Run clean-up now* does the same as the daily run.
- The free-space limits (10 GB to start, 5 GB while running) still only stop capture; they never
  delete anything.

### Videos from saved frames (series)
Any saved frames (frames-only jobs, or video jobs with *keep frames*) can be turned into one
video: `/media/timelapse/series/<slug>__<camera>__series.mp4`, rebuilt from all of that job's
frames each time and replaced in one step. Frames are scaled to the newest frame's size, so a
resolution change part-way through still works.
- Per job, `render:` `auto` (weekly for frames-only jobs, otherwise off) | `weekly` (Mondays 03:00
  local) | `monthly` (1st of the month, 03:00) | `off` (only on demand). An automatic render is
  skipped when no new frames arrived since the last one.
- On demand: "Make video now" on the job, "Make video" under *Saved frames* (also works for
  frames whose job was deleted or imported), the MQTT button "<job> make video from frames", or
  `timelapse/cmd/render` `{"slug": ..., "camera": ...}`.
- One render runs at a time, at lower CPU priority. Event `timelapse_rendered` (slug, name, camera,
  frames, first_frame, last_frame, video_path, media_url, poster_url, video_seconds, video_bytes).
- Writes: each render rewrites the whole series video. A year of daily frames at 30 fps is 12.17 s;
  weekly renders write roughly 52 videos of growing size per year (about 2.9 GB per
  year at 300 kB per frame).

---

## Development

```
repository.yaml        makes this a Home Assistant app repository
addon/                 the app itself
  app/naming.py        the ONLY place the project name lives (see "Renaming")
ha/                    generated HA YAML: package (scripts), dashboard view, example automations
ha_templates/          source for ha/ (edit these, then run tools/render_ha.py)
tools/                 rename.py, render_ha.py, fake_camera.py (simulated camera for testing)
tests/                 unit + integration tests (run against simulated cameras)
test.ps1               local Docker Desktop test on Windows
images/                pictures for this page
test_output/           created by test.ps1, not in git: logs, videos, frames, self-test report
```

Unit tests: `python -m pytest tests/test_parse_jobs.py`. Every release needs a higher `version` in
`addon/config.yaml` and an entry in `addon/CHANGELOG.md`; without them no update is offered. The
GitHub release is published automatically from that entry once the tests pass.

### Local test (Docker Desktop on Windows)

Your options file stays **outside** this folder (e.g. `C:\Users\you\timelapse-test\options.yaml`):

```yaml
cameras:
  - {id: front, name: Front camera, host: 192.168.x.x, username: timelapse, password: "..."}
mqtt: {host: 192.168.x.x, port: 1883, username: timelapse-test, password: "..."}
location: {latitude: 0.0, longitude: 0.0, time_zone: America/Los_Angeles}
```

Optional per camera: `port` (80), `snapshot_path` (`/cgi-bin/snapshot.cgi?channel=1`), `auth` (`digest` or `basic`).

From PowerShell in this folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode selftest   # ~1.5 min, then exits
powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode run        # the real service; Ctrl+C stops it
powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode purge      # removes the test entities from HA
powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode bitratetest # quality comparison, ~12 min
```
Add `-Options <path>` if your file is elsewhere, `-NoBuild` to skip rebuilding.

**selftest** checks, per camera: model/firmware, 10 snapshot timings, resolution, frame size,
a 30-second 1-frame-per-second capture (missed slots), and encode speed with the real settings.
It also checks the MQTT login. The report is at `test_output\media\timelapse_test\selftest\report.md`.

**bitratetest** captures 10 minutes (one frame every 2 s = 300 frames, a 10 s video) from each camera
once, then encodes those same frames with bitrate caps of 15, 20, 30, 40 and 60 Mbps into
`test_output\media\timelapse_test\selftest\bitrate\`, with a report of the actual bitrate and size
of each. Run it in daylight and compare the files full screen to choose `max_bitrate_mbps`. (It
needs a clip well over 2 s long: shorter clips fit inside the burst buffer at every cap.)

**run** connects to your Mosquitto as a separate *test* device ("Timelapse (test)", entities
`*.timelapse_test_*`), so it can't collide with the installed app. In HA, open
Settings → Devices → MQTT → "Timelapse (test)" to use the form: pick a camera (or `all`),
set start/duration/rate, check the estimate, press **schedule**. Test mode starts with no jobs.

### Renaming

```
python tools/rename.py <new_id> "<New Name>"      # e.g. python tools/rename.py skycam "SkyCam"
```
Changes `addon/app/naming.py` (every topic, entity id, event name and media folder derives from
it), `name`/`slug` in `addon/config.yaml`, and regenerates `ha/`. It prints what to do on HA
(purge old entities, reinstall under the new slug, move jobs.yaml). No search-and-replace needed.

## License

MIT, see [LICENSE](LICENSE).
