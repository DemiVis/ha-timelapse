# Timelapse

Scheduled timelapses from your network cameras.

## Getting started

1. **Configuration** tab: add each camera's `host`, `username` and `password` (a view-only account is best; leave both empty if it has no login). Choose
   the `id` carefully: it's part of every file name and can't change later. Not an Amcrest camera? Then it
   probably needs another `snapshot_path`: https://github.com/DemiVis/ha-timelapse#compatibility
2. **Info** tab: turn on *Start on boot*, *Watchdog* and *Show in sidebar*, then press **Start**.
3. Open **Timelapse** in the sidebar and press **+ New job**.

## Good to know

- **Fastest rate:** many cameras deliver only about one snapshot per second. One frame every 2 seconds (x60) or
  slower is reliable.
- **Your files** are in `/media/timelapse/` and in Home Assistant's Media panel.
- **Deleting:** nothing is deleted unless you set keep rules on a job, and those wait for your OK on the Files tab.
- **Problems:** look at the **Log** tab first.

## Automations

To add one of these: Settings → Automations & scenes → **Create automation** → **Create new automation** → ⋮ →
**Edit in YAML**, then paste it.

**Notify your phone when a timelapse is done.** Change `notify.mobile_app_your_phone` to your phone's notify action.
Tapping the notification opens the Timelapse page.

```yaml
alias: Timelapse done
triggers:
  - trigger: event
    event_type: timelapse_finished
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.notify }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "Timelapse done: {{ trigger.event.data.name }}"
      message: "{{ trigger.event.data.frames }} frames from {{ trigger.event.data.camera }}"
      data:
        image: "{{ trigger.event.data.poster_url or '' }}"
        clickAction: /476d776f_timelapse
```

The condition skips jobs that have *When finished* turned off. For failed runs, use the event `timelapse_failed`;
its `message` says what went wrong.

**Start a timelapse from an automation.** This needs an MQTT broker, such as the Mosquitto broker app. This example records a storm when the weather turns; use your own
weather entity and camera `id`.

```yaml
alias: Record a storm
triggers:
  - trigger: state
    entity_id: weather.home
    to: lightning-rainy
actions:
  - action: mqtt.publish
    data:
      topic: timelapse/cmd/schedule
      payload: '{"camera": "front", "preset": "storm", "name": "Storm"}'
```

More events, entities and commands: https://github.com/DemiVis/ha-timelapse/blob/main/docs/automations.md

Pictures and all options: https://github.com/DemiVis/ha-timelapse
