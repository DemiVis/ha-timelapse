## 0.7.0
- MQTT is now optional. Without a broker you only miss the entities and starting timelapses from automations.
  Another broker than the Mosquitto broker app can be entered (`mqtt_host`).
- Better chances with other camera brands: Timelapse can log in the way the camera asks for (`auth: auto`), follows
  redirects, and can put the login into the address for cameras that want it there. This was tried with simulated
  cameras only. Cameras you already set up keep `digest`; choose `auto` if the login fails.
- Camera problems are explained better, for example when an address is a video stream or doesn't exist.
- Jobs whose camera was renamed or removed stay in the list as *needs attention*. Before, they disappeared.
- One faulty job no longer affects the others. Settings files that can't be read are kept instead of
  overwritten, and the page says so; without readable Keep marks nothing is cleaned up.
- The New job form warns when there is little disk space, and doesn't accept a time that is already over.
- Moving a daily job to an earlier time, or enabling it again, no longer adds a *missed* run.
- After a restart, a running job goes on until the lower free-space limit.
- Sunrise and sunset jobs no longer skip days in places such as Iceland.
- The app waits when Home Assistant is slow to start, and follows changes of your home location and time zone.
- Passwords inside camera addresses no longer show up in the debug log.
- The page works with a keyboard and has labels for screen readers. Enter in the job form saves; before,
  it closed the form without saving.
- Needs Home Assistant 2026.2 or newer, the version that renamed add-ons to apps.

## 0.6.0
- The Runs tab remembers the last 1,000 runs instead of 100 (option `history_runs`) and shows them all, 25 at a
  time. Recordings that are on disk but no longer in the history are listed too.
- Show only one job's runs, with the list at the top of the Runs tab or the *Runs* button on a job.
- A run's details show its speed, for example x300 (1 frame every 10 s).
- Cameras without a login and cameras that use https (new option `https`) can be added.
- When a setting is missing, for example right after installing, the page now says what to fill in. Before, the
  app just stopped.
- Removed: importing `import-state.json`.

## 0.5.3
- Videos now play everywhere. A finished video states its full length, so browsers can start right away;
  before, TV browsers played only the first seconds, and other browsers waited until all of it had
  loaded. Videos made by older versions stay as they were.
- Play uses Home Assistant's own media link, like Download.
- Runs, the clean-up list and saved frames show a small picture.
- Runs whose files were deleted are dimmed and marked *files deleted*, with the date.
- The clean-up list has Play and Frames, so you can look before you delete.
- Frames viewer: *Close* is at the top, and on phones the buttons fit on one row.

## 0.5.2
- Download uses Home Assistant's own media link instead of going through this app's page. The browser
  now knows the file size and can resume. This is meant to fix downloads that failed over remote access
  or did nothing in the Home Assistant mobile app.
- The app has its own icon and logo.

## 0.5.1
- First release from the GitHub repository, https://github.com/DemiVis/ha-timelapse.
- Moving from a copy in `/local_apps`: the run history can be brought along. Put the old app's
  `state.json` in the new app's config folder as `import-state.json`; it is merged at the next start.
- A new installation starts with no jobs and one example camera.

## 0.5.0
Upgrading from 0.4: jobs.yaml and the scheduler state are converted on the first start (a copy of
the old file is kept as `jobs.yaml.0.4-backup`). Real-time clips are gone: a job with
`output: clip` is reported as invalid and kept in the file untouched.
- Jobs can use several cameras: `cameras: [front, back]` (the editor has a checkbox per camera
  and *All*; the MQTT form and scripts take `all` or a comma list). Each camera records its own
  video/frames independently, with its own events, progress, preview and Recent-runs row.
- Per-job notify settings, `notify_finished` and `notify_failed`, passed as `notify` in the
  finished/failed events for your automation to check. Converted daily frames-only jobs start
  with `notify_finished: false`.
- Keep rules and clean-up: optional per-job `keep_runs` (per camera), `keep_days`, `keep_gb`;
  `protected` jobs (converted daily frames-only jobs are protected); *Keep* marks on runs;
  *Delete files* on a run. Nothing is deleted without confirmation the first time or after a
  rule changes; optionally, confirmed rules then delete by themselves in a daily clean-up at
  04:00. New event `timelapse_cleanup`, new sensor `…_cleanup_pending`. A job that saves frames
  and has keep rules needs `series_rolling_ok: true` (its series video only covers kept frames).
- Frames viewer: step through a run's saved frames (Runs tab) or a whole saved-frame set
  (Files tab), full size, with ← → keys and swipe.
- Schedule page reorganised into tabs (Jobs / Runs / Cameras / Files) of one-line rows that
  expand on tap; much easier to read on a phone. *+ New job* uses the accent colour.
- *Open in HA media browser* opens this app's media folder instead of the top level.
- Rate buttons now read "x150 (clouds)" etc.; "rocket" is no longer offered (still accepted in
  jobs.yaml as x60).
- Removed: real-time clips, the camera options `rtsp_port`, `rtsp_path`, `rtsp_url` (left-over
  values are dropped by Home Assistant with a warning in the Supervisor log), and the MQTT form's
  preset select.
- The example notification automation opens the page at `/local_timelapse` (HA 2026.12 moved
  app pages from `/hassio/ingress/<slug>`).

## 0.4.0
- New-job form reworked: no whole-form preset. Name and slug share the top line; camera and
  output; start with its quick buttons; rate with its own quick buttons (x60 storm/rocket,
  x150 clouds, x300 sunrise/sunset, x900 full daylight, 24h daily frame), still typeable;
  repeat (day boxes underneath) and duration at the bottom. "Also keep every frame" sits under
  Output and only shows for videos. The estimate shows the real file name, and the frames line
  and frames size only when frames are saved. (The MQTT form entities keep their preset select.)
- Camera cards update from every snapshot a job takes, not just the startup check: last frame
  time, its response time and the average, frame size, and the latest failure with how many in a
  row.
- Recent runs: Play (the browser's own player, new tab) and Download for each finished video,
  and for series videos under Saved frames. "Open HA media browser" link (top level; HA has no
  documented deep link to a file).
- Preview of a running job (job card and the running row at the top of Recent runs): the newest
  frame, refreshed every 5 s, and "Video so far" (the part file being written). The video trails
  the newest frame by about 20 frames (encoder look-ahead).
- Encoder writes one MP4 fragment per frame and flushes it (about 100 bytes per frame extra);
  encoding starts on the first frame instead of after ~5 MB of input. Same quality settings.
- Recent runs keep the video name, length and size; failed and missed runs show the reason.

## 0.3.0
- Videos from saved frames ("series"): any job that saves frames can be turned into one video,
  rebuilt from all its frames, in /media/timelapse/series/<slug>__<camera>__series.mp4.
  Per job: automatic weekly (Mondays 03:00) or monthly (1st, 03:00), or only on demand;
  frames-only jobs default to weekly. Skipped when there are no new frames. On demand from the
  schedule page ("Make video now", or "Saved frames" for frames whose job is gone), the MQTT
  button "<job> make video from frames", or the `render` command. New event `timelapse_rendered`;
  failures fire `timelapse_failed` with reason `render_error`.
- Real-time clips: output `clip` records the camera's own video stream (RTSP, stream copy, no
  re-encoding, video only) for the duration; a dropped connection is retried into a new part and
  the parts are joined. New `clip` preset (10 min). Camera options `rtsp_port` (554), `rtsp_path`
  (main stream) and optional `rtsp_url`. The estimate learns each camera's clip bitrate.
- Schedule page now uses the Home Assistant theme (colours, light/dark, header), works on phones
  (single column, full-screen editor, no double header inside the HA app), shows saved-frame sets
  and render status, and the editor handles clips and render schedules.

## 0.2.0
- Schedule page in the Home Assistant sidebar ("Timelapse"): camera status with retry-login,
  every job with its schedule, next start, progress of a running job and last result; create,
  edit, duplicate, enable/disable, stop and delete jobs, with the live size/length estimate and
  the name/slug the job will get. Only reachable through Home Assistant (ingress).
- Recent runs list (last 30).

## 0.1.4
- Camera `port`, `snapshot_path` and `auth` now appear in the default configuration with their
  default values (80, /cgi-bin/snapshot.cgi?channel=1, digest).
- Camera status sensor now shows the startup check: ok / capturing / unreachable / login_failed,
  with `check` and `checked_at` attributes. A failed check also creates a Home Assistant
  notification (cleared automatically once the camera checks out).
- Form: "Name (blank = automatic)"; the estimate sensor shows the name and slug the job will get.

## 0.1.3
- The encoder now starts on the first real frame. Before, a camera that never answered left ffmpeg
  waiting with no input until it exited, and the run was wrongly reported as `encoder_error`
  ("Error opening output files: Invalid argument"); it is now `camera_unreachable`.
- The startup camera check runs alongside the scheduler, so a dead camera no longer delays jobs.

## 0.1.2
- A rejected camera login now stops that camera after 2 attempts (instead of retrying every frame,
  which locks Amcrest accounts). Jobs on it fail with reason `auth_failed`; the camera status shows
  `login_failed`. Fix the login, then restart the app or press "<camera> retry camera login".
- Each camera is checked once at startup and the result is logged.

## 0.1.1
- Default bitrate cap raised to 30 Mbps.
- Size estimate now shows the true maximum (cap x (seconds + 2 s burst buffer)) and, once a camera
  has finished a video of 5 s or more, its typical size from measured bitrate.
- Snapshot connections give up after 2 s (was 10 s) so a network blip costs one retry, not 5+ frames.
- Rocket preset is now x60 (one frame every 2 s): these cameras serve about one snapshot per second.
- New `bitratetest` mode for comparing quality at several bitrate caps.
- Default frame-size estimate 280 kB (measured on IP5M-T1179EW at 3072x2048).
- Base image set in the Dockerfile (python:3.13-alpine); build.yaml removed (deprecated by the
  Supervisor, which fell back to an image without Python).

## 0.1.0
- First version: snapshot capture on a fixed time grid, direct-to-video encoding, frames series,
  one-time/daily/sun-relative schedules, MQTT form with live estimate, events, restart resume,
  disk-space guard, self-test.
