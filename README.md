# RunWithMe

A Home Assistant custom integration that lets the people in your household
follow your run while you are out on it.

It tracks a runner through the Home Assistant Companion app, computes live
running metrics, pushes waypoint notifications with an ETA to a chosen set of
followers, and saves each finished run as a GPX file with splits and personal
records.

Everything stays inside Home Assistant. There is no public share link and
nothing is uploaded anywhere.

---

## What you get

**Three run modes**

| Mode | What bounds the run | ETA |
|---|---|---|
| Free run | Nothing — runs until you stop it | — |
| Distance target | A distance you set, e.g. 10 km | yes |
| GPX route | An imported route; progress is measured along it | yes |

**Live entities** (one set per runner)

Distance, remaining distance, progress, elapsed time, moving time, speed,
average speed, pace, average pace, last split pace, heart rate, average and max
heart rate, cadence, elevation gain, calories, ETA, remaining time, next
waypoint, splits — plus weekly and monthly totals, 5K and 10K personal records,
and your longest run.

Also a `device_tracker` that mirrors your filtered position (so the map trail is
clean), binary sensors for active/paused/stalled, buttons for start, pause,
stop and lap, selects for mode and route, numbers for the target and waypoint
interval, switches for muting followers, the Live Activity and high-accuracy
GPS, and an image entity holding a thumbnail of your last route.

Between runs, the run metrics read `unknown` — there is no pace when you are
not running, and showing the last run's numbers as if they were live would be
worse. Distance and the timers sit at zero, and history, records and the route
thumbnail stay populated. Your position is always current: the tracker follows
your phone when idle and switches to the filtered track once a run starts.

**Follower notifications**

```
🏃 Michael
5.0 km done
Pace 5:12 /km · avg 5:20 /km · HR 158
7.0 km to go · ETA 14:32 (37 min)
```

Sent at the start, at each waypoint, at halfway, in the final kilometre, and at
the finish with the full split table. The waypoint interval scales itself: every
1 km up to a 5 km target, 2 km up to 15 km, 5 km beyond — or set it yourself.

**Live Activity on the Lock Screen**

Off by default. Turn it on and the run is pinned to the Lock Screen and Dynamic
Island on iOS, or to the top of the notification shade on Android, updating
itself as you go:

```
Michael · 10.0 km          ETA 14:32
5.21 km · 5:12 /km · ♥ 158
▓▓▓▓▓▓▓▓▓▓▓▓░░░░░░░░░░░░
```

The header is fixed when the run starts — who is running and what they are
aiming at — because the app does not allow it to change. The body carries
distance, current pace and heart rate; the corner carries the ETA, or elapsed
time on a free run. The progress bar appears for distance and GPX runs, which
are the ones with a finish line. Pausing, stalling and finishing recolour it.

**Safety**

- **Stalled**: no movement for 5 minutes, or no location data at all, alerts
  your followers once. Twenty minutes of that and the run is saved and closed
  rather than left open forever.
- **Battery**: if you pick your phone's battery sensor, followers are warned
  once below 15% — before tracking dies with it.

---

## Installation

### HACS

1. HACS → three-dot menu → **Custom repositories**.
2. Repository: `https://github.com/Acedeuce4/HARunWithME`, category
   **Integration**. Paste the URL rather than typing it, and make sure the
   category is right — HACS reports a confusing error when a repository is
   added under the wrong one.
3. Install **RunWithMe**, then restart Home Assistant.

### Manual

Nothing here needs HACS. One directory has to end up in the right place:

```
config/
└── custom_components/
    └── run_with_me/          <- this
        ├── __init__.py
        ├── manifest.json
        └── ...
```

1. Download the repository: green **Code** button → **Download ZIP**, or
   `https://github.com/Acedeuce4/HARunWithME/archive/refs/heads/main.zip`.
2. Unzip it. Inside you want the `custom_components/run_with_me` folder — the
   one containing `manifest.json`, not its parents.
3. Copy that whole folder into `config/custom_components/` on your Home
   Assistant instance, creating `custom_components` if it is not there. Getting
   at `config/` depends on your install:
   - **Home Assistant OS / Supervised** — the *Samba share*, *Studio Code
     Server* or *Advanced SSH & Web Terminal* add-on. With Samba, `config` is a
     network share; with the terminal, `cd /config`.
   - **Container / Core** — it is the directory you already mount or pass as
     the config path.
4. **Restart Home Assistant** (Developer tools → **Restart**). The integration
   is only picked up on a restart, not a reload.
5. Settings → Devices & services → **Add integration** → search `RunWithMe`.

If it does not appear in that list, the files are in the wrong place. Check that
`config/custom_components/run_with_me/manifest.json` exists — a common slip is
ending up with `custom_components/HARunWithME-main/custom_components/run_with_me`
— and look in **Settings → System → Logs** for `run_with_me`.

Updating later means replacing that folder with a newer copy and restarting
again. `gpxpy`, the one dependency, is installed by Home Assistant on first
load, so the machine needs internet access the first time.

## Setup

**Settings → Devices & services → Add integration → RunWithMe.**

The flow has four steps. Add the integration once per runner — each entry gets
its own entities, followers and history.

1. **Runner** — a name, and the `person` or `device_tracker` entity fed by the
   Companion app.
2. **Followers** — the `notify` entities that receive updates. If a phone only
   exposes a legacy `notify.mobile_app_*` action and no notify entity, put its
   name (without the `notify.` prefix) in the legacy field instead. This step
   also holds the Live Activity toggle.
3. **Heart rate and extras** — all optional: heart-rate sensor, cadence sensor,
   phone battery sensor, and your Companion app's notify service name (for
   example `mobile_app_pixel_8`), which lets RunWithMe request a fresh fix and
   raise location accuracy for the duration of a run.
4. **Garmin LiveTrack** — optional, see below.

Everything else lives under **Configure** on the integration entry: run
defaults, safety thresholds, GPS filtering, and GPX route uploads.

### Turning on the Live Activity

Two ways: the checkbox in the **Followers** step, or `switch.<runner>_live_activity`
at any time — including mid-run, which picks the run up where it is rather than
waiting for the next one. Turning it off clears the card and leaves the run
going. It is independent of the **Notify followers** switch: one controls the
pinned card, the other the messages.

What it needs, and why the switch may be unavailable:

- **A `mobile_app` action to send it to.** This is the one that catches people
  out. The payload rides on a `notify.mobile_app_*` action, because the
  entity-based `notify.send_message` action takes a message and a title and
  nothing else. So the card goes to the **Legacy notify services** picked in
  step 2, plus the **Companion app service** picked in step 3 (your own phone).
  Both fields list the `mobile_app_*` actions your instance actually has, so
  there is no name to guess. A follower configured only as a notify *entity*
  gets the text updates but no card, and with neither field set the switch
  shows as **unavailable** — there is nothing to push to.
- **iOS 17.2+ with Home Assistant 2026.7 or newer**, and Live Activities
  allowed for Home Assistant in iOS Settings. The first one also asks for a
  one-time privacy confirmation.
- **Android 16+** for the pinned Live Update. On Samsung you may need
  *Live notifications for all apps* in developer options.

Updates are deliberately coarse — at most one every 30 seconds, plus one
whenever something actually happens (start, waypoint, pause, resume, stall,
finish). Apple throttles frequent Live Activity pushes and drops them, and
starting activities repeatedly spends a push-to-start budget that fails
silently once exhausted. The finished run stays up for two minutes, then
clears itself. A GPX replay is throttled on real time, so replaying a 50-minute
run at 20× does not send 20× the pushes.

---

## Using a Garmin watch

Your watch's start button can start a run here, and the watch can supply heart
rate, cadence, power and distance — but not directly. There are two ways to get
it, and only one is needed.

Garmin **LiveTrack** emails a session link the moment you press start, and the
session feed carries live position, heart rate, cadence, distance and speed from
the watch. The separate
[ha-garmin-livetrack-monitor](https://github.com/aikrana/ha-garmin-livetrack-monitor)
integration watches an inbox for those emails and polls the session.

### Option A: built in, reading the emails itself

No second integration. Home Assistant's own
[IMAP integration](https://www.home-assistant.io/integrations/imap/) watches the
mailbox; RunWithMe recognises the invitation and takes it from there.

1. In Garmin Connect, enable **LiveTrack auto-start** and add an email address
   as a recipient.
2. Add the **IMAP** integration pointed at that mailbox. The defaults are fine;
   RunWithMe does not need the message body in the event, because it fetches
   the full message itself when the link is not in there.
3. In RunWithMe's **Garmin LiveTrack** options, turn on **Read LiveTrack emails
   directly**.

Press start on the watch and the chain runs: Garmin emails
`Watch <name>'s LiveTrack`, the IMAP integration fires `imap_content`,
RunWithMe matches the subject, pulls the session link out of the body, and polls
the session every few seconds for as long as the activity lasts. Position, heart
rate, cadence, power and the watch's own distance all feed the normal entities —
there is a `power` sensor specifically because the watch reports it and a phone
cannot.

Three things worth knowing:

- **The runner's name is currently hardcoded** to `Michael`, in
  `WATCHED_RUNNER` in `custom_components/run_with_me/livetrack.py`. Matching is
  on words, not punctuation, so the apostrophe and the casing do not matter.
- **Only invitations from the last five minutes are acted on.** Garmin sends
  one when the activity starts, so anything older is a previous run or a replay.
  A message with no readable date counts as recent.
- **Nothing from an email is fetched as-is.** The session id and token are
  taken from a pattern that admits word characters only, and the request URL is
  rebuilt from a hardcoded `livetrack.garmin.com`. Anyone who can post to the
  watched mailbox controls that body, and this is what stops them pointing it
  somewhere else.

### Option B: installing the separate monitor

It is a separate integration with its own domain, `garmin_livetrack`, installed
the same way as this one.

- **HACS** — Custom repositories → `https://github.com/aikrana/ha-garmin-livetrack-monitor`,
  category **Integration** → install **Garmin LiveTrack Monitor** → restart.
- **Manual** — take `garmin_livetrack.zip` from its latest release and unpack it
  into `config/custom_components/garmin_livetrack/`, then restart. Same shape as
  the manual install above: `manifest.json` must land directly in that folder.

Then **Settings → Devices & services → Add integration → Garmin LiveTrack
Monitor**. It has a config flow; no YAML. Two modes:

- **IMAP email** — the one that makes the watch's start button work. LiveTrack
  emails a session link when you press start, and the monitor watches an inbox
  for it. You give it server, port (993), username, password, folder and an age
  threshold. Gmail needs an app password, not your account password.
- **Manual** — no email. You hand it a LiveTrack link with
  `garmin_livetrack.start_tracking`. Fine for testing, but it cannot react to
  the watch on its own.

Then add a tracked person: their **full name exactly as it appears in the
LiveTrack email**, an entity prefix, and a poll interval (6 s is the default).
Passcode-protected sessions are not supported.

### Wiring the monitor to RunWithMe

1. In Garmin Connect, enable LiveTrack auto-start and add the email address the
   monitor reads as a recipient.
2. Install and configure the monitor as above, and confirm
   `sensor.garmin_livetrack_<prefix>` exists and goes `active` when you start an
   activity.
3. In RunWithMe's **Garmin LiveTrack** options, enable the source, point it at
   that sensor, and set the prefix to the same entity prefix you gave the
   monitor. The prefix is what keeps two runners' sessions apart — it is matched
   against the `person_id` and `person_name` the monitor puts on its events, so
   a prefix of `alex` matches a person named `Alex Taylor`. Leave it
   blank if you only track one person.
4. Optionally turn on **Start a run from the watch** and **Trust the watch's
   distance**.

With that in place, pressing start on the watch starts a run within about 15
seconds, and the watch's distance replaces phone GPS — materially more accurate.

Caveats worth knowing before you rely on either option: LiveTrack is an
unofficial, undocumented Garmin API that can change without notice, it sits
behind Cloudflare, and it needs your phone's data connection during the run.
RunWithMe therefore treats it as an optional *source*. Everything works with the
phone alone; the Garmin path only adds to it. A Garmin Connect IQ app posting to
a Home Assistant webhook would be the robust alternative, and is not part of
this integration.

The built-in reader talks to the same endpoints the LiveTrack web viewer uses,
and lifts a CSRF token from the viewer's page the way the viewer does. If
Cloudflare starts challenging those requests, polling will fail with HTTP 403
and the log will say so; that is the known fragile point, and option B exists
partly because it carries a Cloudflare workaround this does not.

**Tested against** `ha-garmin-livetrack-monitor` as documented at the time of
writing: the events `garmin_livetrack_activity_started`, `_point_received` and
`_activity_ended`. Their payload shape is not a published contract, so RunWithMe
matches field names loosely (`heartrate`/`heart_rate`/`hr`, `distance_km`/
`distance_m`, …), treats an event that names nobody as this runner's, and falls
back to reading the sensor's attributes. If your version sends something
different, enable debug logging and open an issue.

---

## Why your distance is not your phone's distance

Raw `device_tracker` updates inflate distance by 5–15% if you just add up the
gaps between them. RunWithMe filters every sample before it counts, and these
thresholds are adjustable under **Configure → Run defaults, safety and GPS
filtering**:

| Rule | Default | What it stops |
|---|---|---|
| Reject fixes worse than | 30 m accuracy | Indoor and tunnel garbage |
| Ignore movement smaller than | 5 m (or half the reported accuracy) | Standing-still drift |
| Reject implied speed above | 10 m/s | Cell-tower teleports |
| Out-of-order timestamps | — | Duplicate and replayed updates |

Beyond that:

- **Moving time** only counts seconds where you were actually moving, so a red
  light does not wreck your average pace. **Elapsed time** counts everything
  except deliberate pauses.
- **Current pace** is averaged over the trailing 500 m. Instantaneous pace from
  consecutive GPS fixes is far too noisy to notify people about.
- **Elevation gain** ignores climbs smaller than 3 m, which is mostly
  barometric noise.
- **Calories** are a distance-and-weight estimate (`weight × km × 1.036`), not
  a heart-rate model. Treat it as indicative.

Pace sensors report **seconds** per km (or mile) so they graph properly, and
carry the human-readable `5:12` in their `formatted` attribute — which is what
the example dashboard displays.

---

## Testing it without going outside

The `run_with_me.replay_gpx` action replays a GPX file as simulated location
updates:

```yaml
action: run_with_me.replay_gpx
data:
  path: routes/test_10k.gpx
  speed_multiplier: 20
  inject_heart_rate: true
```

A 50-minute run plays through in two and a half minutes. Distance, pace and
splits still use the GPX's own timing, so the numbers come out exactly as they
would on the road — only the waiting is compressed. This is the fastest way to
check your dashboard, your notifications and your follower list actually work.

A relative path like the one above is taken as relative to
`config/run_with_me/`, so a route you already imported replays by name with no
configuration at all. Absolute paths are accepted inside that directory or
inside a directory listed in `allowlist_external_dirs` in `configuration.yaml`
— which is what you need if the file lives in `/media`.

---

## Dashboard

Don't hand-write one. Run the **Generate dashboard** action and it builds a
complete view for *your* runner name:

```yaml
action: run_with_me.generate_dashboard
```

Run it from Developer tools → Actions and the response contains ready-to-paste
YAML: live map with trail, a status header with pace and ETA, a pace and
heart-rate glance, control buttons, the split table, weekly totals, personal
records, the route thumbnail and a pace/HR graph.

Paste it into Settings → Dashboards → Add dashboard → New from scratch →
three-dot menu → Raw configuration editor.

Entity IDs come from the entity registry, not from guessing at your runner's
name, so the result is correct whether you called yourself Michael or Sofie —
and it stays correct if you later rename individual entities by hand. With two
runners configured, run it once per runner (or omit the Runner field to get
both in one response).

To save it straight to a file instead:

```yaml
action: run_with_me.generate_dashboard
data:
  path: dashboard.yaml
```

That lands in `config/run_with_me/dashboard.yaml` — relative paths are taken as
relative to that directory. An absolute path elsewhere must be inside
`allowlist_external_dirs`. The template itself lives at
`custom_components/run_with_me/dashboard_template.yaml` if you want to adapt
it — `<<key>>` placeholders are substituted with entity IDs, where `key` is an
entity's unique-id suffix such as `distance` or `start_run`.

---

## Actions

| Action | What it does |
|---|---|
| `run_with_me.start_run` | Start a run; optionally set mode, route, target and whether to notify |
| `run_with_me.stop_run` | Finish, save the GPX, send the summary |
| `run_with_me.pause_run` / `resume_run` | Pause and resume |
| `run_with_me.lap` | Close the current split early |
| `run_with_me.import_route` | Add a GPX route from an upload or a local path |
| `run_with_me.delete_run` | Remove a run from history |
| `run_with_me.replay_gpx` | Replay a GPX for testing |
| `run_with_me.generate_dashboard` | Build a dashboard wired to this runner's entities |

All of them take an optional `config_entry_id` (or any `entity_id` of the
runner). You can leave it out when only one runner is configured.

## Events

Use these to drive your own automations — TTS announcements, lights, whatever.

| Event | Fired when |
|---|---|
| `run_with_me_started` | A run begins, with mode, route and what triggered it |
| `run_with_me_waypoint` | A milestone is reached, with ETA, remaining distance and pace |
| `run_with_me_lap` | The lap button or action is used |
| `run_with_me_paused` / `run_with_me_resumed` | Pause state changes |
| `run_with_me_stalled` | No movement, or no location data, past the timeout |
| `run_with_me_finished` | A run ends, with totals and the saved GPX path |

---

## Where your data lives

| What | Where |
|---|---|
| Imported routes | `config/run_with_me/routes/*.gpx` |
| Finished runs | `config/run_with_me/runs/*.gpx` |
| Run history and records | `.storage/run_with_me.<entry>.history` |
| In-flight run | `.storage/run_with_me.<entry>.active` |

That last one is why restarting Home Assistant mid-run resumes the run instead
of losing it, with distance, splits and already-sent waypoints intact.

**On privacy:** route maps are exposed through an authenticated `image` entity.
Nothing is written to `config/www/` — files under `/local/` are served with no
authentication to anyone who can reach your Home Assistant URL, which would be
a poor place to put a map of where you run. The diagnostics download redacts
coordinates and tracks for the same reason.

---

## Development

Requires Home Assistant 2025.1 or newer, which is what it is built and tested
against.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

173 tests, split in two groups. The metric, route and waypoint tests only need
`homeassistant` importable. The config-flow, coordinator, dashboard and extras
tests drive a real instance through `pytest-homeassistant-custom-component` and
skip themselves without it.

Run `pytest tests/test_metrics.py` while changing the filtering or pace maths —
it checks that a synthetic 10 km track measures 10 km to within 1%, that jitter
and teleports are rejected, and that splits fire exactly once.

**On Windows**, `tests/conftest.py` disables the test harness's socket block.
The harness allows only AF_UNIX sockets to keep tests offline, but Windows
asyncio builds its event loop with an AF_INET `socketpair()`, so the block stops
any event loop from being created at all. Linux and CI keep the offline
guarantee.
