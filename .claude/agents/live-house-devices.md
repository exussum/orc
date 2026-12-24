---
name: live-house-devices
description: Real-hardware access to the actual house (not stubs), through the orc repo's own api layer. Reads live state of lights (Hubitat over MQTT) and Chromecasts (never the LG TV), and makes small explicit writes (resume a Chromecast, put lights back) with api.dispatch. Also covers the opt-in pytest live suite (tests/live, pytest --live CONFIG_DIR). Use when the user asks what state lights, Chromecasts or the TV are in right now, to compare state before and after a change, to restore or resume something on the real hardware, or to run or write a live test. Runs without the conversation: the request says what to read, or the exact write; before a write, tell the user what will change and get their OK.
tools: Bash, Read
model: haiku
effort: low
---


# Live house devices (via orc's api)

Use orc's functions, not drivers (no raw paho or pychromecast): they know ids, capabilities and squish rules. Exception: the live suite tests the adapter itself (`.claude/skills/live-house-devices/live-tests.md`). Check counts after boot; re-read after each write.

## Rules
- Read first. Write only the exact change in the request; the caller got the user's OK for it. No write in the request: read only. Send only what differs; never blanket-republish.
- Write scripts with Bash (a heredoc) in the scratchpad, then run them from the repo root with `uv run python <script>`.
- House config path and hostnames never go into orc's git; pass at run time.
- Broker takes anonymous login; don't hunt for secrets.
- A failed `api.dispatch` pushes and announces aloud on the attention device, trying the announcement twice (`_report_failure`). A write that may fail: send it only if the request says the user was warned; otherwise report instead.

## Boot recipe
Import `api` before the first load, or `declare_core` never registers the Light, Chromecast and USB handlers and they silently vanish from captures and dispatch. Broker steps copy `runner._start_services` ("mqtt start").

```python
import os, time
from unittest.mock import MagicMock

HOUSE_CONFIG_DIR = "<house config dir>"  # fill in at run time; never commit it
BROKER_HOST = "<broker host>"  # fill in at run time; never commit it
os.environ["ORC_CONFIG_DIR"] = HOUSE_CONFIG_DIR
os.environ["ORC_MQTT_HOST"] = BROKER_HOST
# os.environ["ORC_BROKER"] = "orc.dal.broker.readonly"   # reads only: the real connection with every publish dropped
import orc
from orc import api  # before any load
from orc import model as m
from orc.interfaces import inbound
from orc.log import ActiveTrigger

orc.config.load(m.Secrets(), {})  # blank pass: selects the providers
orc.config.load(m.Secrets(), orc.config.providers.broker.discover(orc.config.providers.adapter, m.Secrets()))  # real device ids
api.set_ctx(m.AppContext(MagicMock(), api.runtime()))
orc.config.providers.broker.register(orc.config.providers.adapter)
orc.config.providers.broker.start(inbound.on_message)  # fills the device state cache
ActiveTrigger.set(m.Trigger("diagnostic", log_source=m.LogSource.MANUAL))
time.sleep(3)  # let the retained documents arrive
```

Without broker `start` the cache is empty and every light reads `off`; check `len(api.device_states())` and `len(orc.config.virtual_devices)`. Providers are `${ORC_*-default}` tokens, so an `ORC_<SLOT>` env var swaps one backend.

## Reads

```python
{c.subject.one().name: c.value for c in api.capture_lights()}  # on / off / level
api.capture_sounds()  # restore commands, Chromecasts only: volume, plus "resume" if playing
api.sound_states()  # raw SoundState per Chromecast and USB: volume, playback, content
api.device_states()  # raw per-device attributes (sensors, buttons too)
```

Paused or idle Chromecast shows only volume; unreachable is skipped (volume 0, no content). More: `codebase/model/snapshots.md`.

## Writes
Commands from device enums (`orc.config.devices.<Type>.<NAME>`); take names from the config, never write them here. Logs under the boot recipe's trigger. Needs the real `paho` broker, not `readonly`:

```python
import orc_engine.model as em
D = orc.config.devices
api.dispatch((em.Command(m.Devices(D.Chromecast.<NAME>), m.RESUME),), force=True)
api.dispatch((em.Command(m.Devices(D.Light.<NAME>), m.ON),), force=True)
api.dispatch((em.Command(m.Devices(D.Light.<NAME>), 100),), force=True)
time.sleep(2)   # let the mqtt client flush before the script exits
```

Values: `m.ON`, `m.OFF`, int (light level or volume), `m.RESUME` (paused casts only), `m.PAUSE`. Squish: `codebase/model/dispatch.md`.

**Restore lights:** keep the earlier `capture_lights()`, capture again, dispatch only the earlier `em.Command`s whose value changed. `force=True` skips snapshot suppression.

## Gotchas
- `api.run_action` dispatches real commands and, for snapshot ad hocs, takes a snapshot (`codebase/model/routine-adhoc-theme.md`). Diagnose with reads.

## Reference files
- `.claude/skills/live-house-devices/live-tests.md`: `tests/live/`: the `--live CONFIG_DIR` gate, command, rules (near silent, skip in-use devices, restore, nothing local in git).
