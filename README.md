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

![The Timelapse page: jobs with their next start times](images/jobs.png)

A Home Assistant app (formerly "add-on"). It takes frames from each camera's snapshot URL and encodes them
straight into a video, so no picture files pile up on disk unless you ask for them. You set up and watch
everything from its own page in the sidebar.

## Features

- One-time, daily and sunrise/sunset-relative timelapses, on one or several cameras
- Still-frame series (for example one frame a day for a year), turned into a video automatically
- Play, download and step through your recordings, on a computer or a phone
- Keep rules per job, and nothing is deleted until you confirm it
- Events for your own notifications, and scripts to start timelapses from automations (with MQTT)
- Keeps recording while Home Assistant restarts

## The Timelapse page

Everything happens on one page with four tabs. Tap any row to see its details and buttons.

### Jobs: what gets recorded, and when

<img src="images/new-job.png" width="640" alt="The New job form">

A job is one timelapse: which cameras, when it starts, how long it runs and how fast it plays. The form has
buttons for the usual choices and shows how long and how large the video will be before you save. While a
job runs you can preview the newest frame and the video so far.

### Runs: what has been recorded

<img src="images/runs.png" width="640" alt="The Runs tab with one run opened">

Every recording, newest first, one row per camera. Pick a job to see only its runs. Play or download the video, step through its saved
frames, mark it *Keep* so it's never cleaned up, or delete its files.

### Cameras: is everything reachable?

Shows whether each camera answers, how fast, and the last error if there was one.

### Files: clean-up and saved frames

<img src="images/files.png" width="640" alt="The Files tab with runs waiting to be cleaned up">

Recordings your keep rules want to delete wait here for your OK. Below them are your saved frames, which you
can step through or turn into a video.

### On your phone

<img src="images/runs-phone.png" width="260" alt="The Runs tab on a phone">

## Compatibility

| | Tested with | Should also work with |
|---|---|---|
| **Home Assistant** | Home Assistant OS 2026.12 | 2026.2 or newer, on any installation with apps (needs the Supervisor) |
| **Hardware** | Raspberry Pi 5 | Any 64-bit ARM or x86 system (`aarch64`, `amd64`) |
| **Cameras** | Amcrest IP5M-T1179EW-AI-V3 | Most cameras with a snapshot address (see below) |

**Hardware:** making videos (with ffmpeg) is heavy work for a small computer. Less powerful ones, including
older Raspberry Pi models, are untested and may not keep up. If yours struggles, record one camera at a
time, use a slower rate, or set `encoder_preset` to `ultrafast`.

**Cameras:** the camera needs a web address that gives a single JPEG picture. **Only the Amcrest model above has
been tested.** The other addresses are copied from the makers' own pages and haven't been tried with Timelapse;
if you use one, [tell us how it went](https://github.com/DemiVis/ha-timelapse/issues/new/choose).

| Camera | `snapshot_path` | Known from |
|---|---|---|
| Amcrest | `/cgi-bin/snapshot.cgi?channel=1` (the default) | our own tests |
| Hikvision | `/ISAPI/Streaming/channels/1/picture` | [Hikvision](https://www.hikvision.com/content/dam/hikvision/en/support/download/how-to/ipc/How%20to%20Get%20IPC%20MJPEG%20Stream%20via%20HTTP%20Commands.pdf) |
| Reolink | `/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=timelapse&user={username}&password={password}` | [Reolink](https://support.reolink.com/articles/360007011233-How-to-Capture-Live-JPEG-Image-of-Reolink-Cameras-via-Web-Browsers/): turn on HTTP or HTTPS first; the page also lists models without snapshots |
| Axis | `/axis-cgi/jpg/image.cgi` | [Axis](https://developer.axis.com/vapix/network-video/video-streaming/) |

For another camera, look for its "snapshot URL" or "JPEG URL". Try the address in a browser first: you should see one
still picture. Cameras with only a video stream (`rtsp://`), such as TP-Link Tapo, don't work.

The tested cameras deliver about one snapshot per second, so 2 seconds between frames (x60) is the fastest
reliable rate with them. Yours may differ.

**MQTT (optional):** adds [entities](docs/automations.md#entities) and lets automations start timelapses. It needs a
broker, such as the **Mosquitto broker** app, and Home Assistant's MQTT integration.

## Install

1. Press the blue **Add repository** button at the top of this page. That's the easiest way. (By hand:
   Settings → Apps → **Install app** → ⋮ → **Repositories**, and add
   `https://github.com/DemiVis/ha-timelapse`.)
2. Open **Timelapse** in the app store and press **Install**. This takes a few minutes.
3. On the **Configuration** tab, fill in your cameras (see below) and save.
4. On the **Info** tab, turn on *Start on boot*, *Watchdog* and *Show in sidebar*, then press **Start**.
5. Open **Timelapse** in the sidebar and press **+ New job**.

Only Home Assistant administrators can open the Timelapse page.

Updates appear in Home Assistant like any other app's. Your settings, jobs and recordings are kept.

If something doesn't work, look at the app's **Log** tab first.

## Configuration

For each camera:

| Option | What to enter |
|---|---|
| `id` | A short permanent name, such as `front` (a-z, 0-9 and -). It becomes part of every file name. |
| `name` | The name you want to see. |
| `host` | The camera's IP address. |
| `username`, `password` | The camera's login. A view-only account is best. Leave both empty if it has none. |
| `https` | Turn on if the camera's own web page starts with `https`. Its certificate isn't checked. |
| `port` | The port of the camera's web page, usually 80 (or 443 with `https`). |
| `snapshot_path` | The camera's snapshot address, see [Compatibility](#compatibility). If it contains `{username}` and `{password}`, type them exactly like that: the app fills in your login. |
| `auth` | How to log in: `auto` (default) does what the camera asks for. `digest` or `basic` allows only that one. |

For all videos:

| Option | Default | What it does |
|---|---|---|
| `playback_fps` | 30 | Frames per second of the finished video. |
| `max_bitrate_mbps` | 30 | Limits file size. Lower means smaller files. |
| `crf` | 20 | Quality target. Lower means better and bigger. |
| `encoder_preset` | `veryfast` | Faster presets need less computing power and make slightly bigger files. |
| `encoder_threads` | 2 | Processor threads per running video. |
| `min_free_gb_start` | 10 | A job doesn't start with less free space than this (GB). |
| `min_free_gb_running` | 5 | A running job stops, and keeps its video so far, below this (GB). |
| `history_runs` | 1000 | How many finished runs the Runs tab remembers. |
| `log_level` | `info` | Use `debug` when looking for a problem. |

Your location, your time zone and the MQTT broker come from Home Assistant. If you don't use the
Mosquitto broker app, enter the broker that Home Assistant's MQTT integration uses as `mqtt_host`, `mqtt_port`,
`mqtt_username` and `mqtt_password` (shown with the unused optional options).

## How it works

### Start, duration and rate

| Field | Examples |
|---|---|
| Start | `now`, `16:00`, `2026-12-05 16:00`, `sunset-45m`, `sunrise+10m`, `00:00Z` (UTC) |
| Duration | `01:30:00`, `90m`, `1h30m`, or `0` for a single frame |
| Rate | `x300` (how much faster than real time), or the time between frames: `10s`, `2m`, `24h` |

At the default 30 frames per second:

| Rate | Good for | One frame every | One hour becomes |
|---|---|---|---|
| x60 | storms | 2 s | 60 s |
| x150 | clouds | 5 s | 24 s |
| x300 | sunrise and sunset | 10 s | 12 s |
| x900 | a whole day | 30 s | 4 s |

### Where files go

Everything is in `/media/timelapse/`, so it also shows up in Home Assistant's **Media** panel:

- `videos/`: finished timelapses
- `frames/`: saved frames
- `series/`: videos made from saved frames
- `posters/`: the last frame of each video, for previews and notifications

File names contain the job, the camera and the start time in UTC, for example
`hill-sunset__front__20261229T000400Z.mp4`.

Backups that include Home Assistant's *Media* folder contain all your recordings and can get very large.

### Video size

A video is never larger than `max_bitrate_mbps` × (seconds + 2) ÷ 8 megabytes. An 18-second sunset at the
default 30 is at most 75 MB. The New job form shows this maximum, and also a typical size once a camera has
made a video of 5 seconds or more.

### Videos from saved frames

Jobs that save frames can turn all of them into one video, which is replaced each time it's made. For
frames-only jobs that happens every week; you can choose weekly, monthly or only when you ask. Frames whose
job is gone can still be turned into a video on the **Files** tab.

### Keep rules and clean-up

Recordings are kept forever unless you set keep rules on a job. A run is deleted when it breaks **any** of them:

- keep the newest runs (counted per camera)
- keep runs newer than a number of days
- keep up to a number of GB (all the job's cameras together)

The first clean-up, and any new or changed rule, always waits for your OK on the **Files** tab. After that you can
let confirmed rules delete by themselves every day at 04:00.

Never deleted: runs marked *Keep*, jobs marked *Protected*, runs of jobs that no longer exist, and videos made from
saved frames. Low disk space only stops recording; it never deletes anything.

### When something goes wrong

- **A frame is missed:** the previous one is repeated, so the video keeps its pace.
- **The app restarts during a run:** it carries on and joins the parts into one video.
- **The app was off at the start time:** the job starts late and records the rest. A single-frame job skips that day.
- **The camera doesn't answer for 10 minutes or more:** the run fails, and the video so far is kept.
- **A camera is removed or gets another `id`:** its jobs show *needs attention*. They keep recording on their other
  cameras, if they have any.
- **The camera rejects the login:** the app stops trying after two attempts, so the camera doesn't lock the
  account. Correct the login and restart the app.

## Notifications and automations

The app fires an event when a timelapse starts, finishes or fails. Ready-made examples are in [`ha/`](ha/):

- [`automations_example.yaml`](ha/automations_example.yaml): phone notifications with a picture
- [`timelapse_package.yaml`](ha/timelapse_package.yaml): scripts to start and stop timelapses from automations
- [`dashboard_view.yaml`](ha/dashboard_view.yaml): a dashboard view

Events, entities and commands: [Automations](docs/automations.md).

## Contributing

Bug reports and ideas are welcome: [open an issue](https://github.com/DemiVis/ha-timelapse/issues/new/choose).
For code, see [CONTRIBUTING](CONTRIBUTING.md).

## License

MIT, see [LICENSE](LICENSE).
