# Automations

What you can use from your own automations, scripts and dashboards. Ready-made examples are in [`ha/`](../ha/).

## Events

Each event is fired once per camera, also when a job records several. They are also published on MQTT, as
`timelapse/event/<event>`.

| Event | When |
|---|---|
| `timelapse_started` | a run starts |
| `timelapse_finished` | a run is done, or was stopped by hand |
| `timelapse_failed` | a run or a series video failed |
| `timelapse_rendered` | a video was made from saved frames |
| `timelapse_cleanup` | a clean-up deleted runs, or some are waiting for your OK |

All but `timelapse_cleanup` carry `slug`, `name` and `camera`. The most useful other fields:

| Field | In | Meaning |
|---|---|---|
| `notify` | finished, failed | the job's own notification setting: check it in your automation |
| `media_url`, `poster_url` | finished, rendered | the video, and a picture for your notification |
| `video_seconds`, `video_bytes` | finished, rendered | length and size |
| `frames`, `missed_frames` | finished | how many frames were taken and missed |
| `reason`, `message` | failed | `auth_failed`, `camera_unreachable`, `disk_low`, `encoder_error` or `render_error`, and an explanation |
| `partial_media_url` | failed | what was recorded before it failed, if anything |
| `deleted_runs`, `pending_runs`, `needs_confirmation` | cleanup | what was deleted, and what waits for you |

The picture and media links need Home Assistant's standard media folder: if you set `media_dirs` yourself, keep
`local: /media` in it.

To see everything an event carries, listen to it under Developer tools → Events.

Skip jobs that have notifications turned off:

```yaml
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.notify }}"
```

## Entities

These need an MQTT broker. They belong to the *Timelapse* device of the MQTT integration. For automations, these matter most:

| Entity | Shows |
|---|---|
| `sensor.timelapse_active_jobs` | how many jobs are recording |
| `sensor.timelapse_next_job` | when the next one starts |
| `sensor.timelapse_last_video` | the newest video |
| `sensor.timelapse_cleanup_pending` | runs waiting for your OK |
| `sensor.timelapse_free_space` | free disk space |
| `sensor.timelapse_<camera>_status` | `ok`, `capturing`, `unreachable`, `login_failed` or `not checked` |

Every job also has a sensor (`running`, `scheduled`, `idle`, `disabled`, or `needs_attention` when its camera is gone), a switch to enable it, and buttons to stop it or make a video from its frames. The
*New job* entities are a form for your own dashboard.

## Starting a timelapse from an automation

This needs an MQTT broker too. Install the scripts from [`timelapse_package.yaml`](../ha/timelapse_package.yaml), then call
`script.timelapse_schedule`. Its fields are explained in Home Assistant's script editor. For example:

```yaml
action: script.timelapse_schedule
data:
  camera: front
  preset: storm
  name: Storm
```

A preset fills in everything you leave out:

| Preset | Rate | Starts | Runs for |
|---|---|---|---|
| `sunset`, `sunrise` | x300 | 45 minutes before | 1:30 hours |
| `storm` | x60 | now | 1 hour |
| `clouds` | x150 | now | 2 hours |
| `daylight` | x900 | at sunrise | 10 hours |
| `daily-frame` | one frame a day | 00:00 UTC, daily | frames only |

## MQTT commands

Send JSON to `timelapse/cmd/<command>`; the answer comes on `timelapse/cmd/result`.

| Command | Payload |
|---|---|
| `schedule` | the same fields as the script |
| `cancel`, `enable`, `disable`, `delete` | `{"slug": "hill-sunset"}` |
| `render` | `{"slug": "garden-year", "camera": "garden"}` makes a video from saved frames |
