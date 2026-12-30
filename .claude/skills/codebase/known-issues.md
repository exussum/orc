# Known issues and deliberate behaviour

Suspected bugs that proved deliberate or were knowingly left, each with its reason. Check the code before relying on one.

## Not bugs
- **Unknown queue in `/api/schedule/<queue>/...`.** `Scheduler.run_now` and `Scheduler.jobs` (the pause route looks the job up through `api.fetch_jobs` first) do `self._queues[queue]`, so an unregistered name raises `KeyError` (500). Queues are a closed set (`adhoc`, `fetch`, `iot`, `presence`, plus plugin queues like `calendar`) and every caller uses one; only a hand-typed URL hits it. `cancel` goes through the coordinator, unchecked.
- **`api.py` re-exports of sqlite functions** (`init_db`, `load_durations`): a thin pass-through used by an outer layer is a boundary, not dead code.

## Known and left alone
- **`m.fuzzy_eq` is loose; `==`/`__hash__` on `AcState` and `LightState` are exact.** Unsaid fields match anything (except an AC's power: unsaid never matches) and colour temperature matches within the mired tolerance, so `ON/None` matches `ON/cool` and `ON/heat`, which don't match each other; hence exact `==`/hash. `fuzzy_eq` users: `thinq`, `hubitat`, react `Transition`/`AcIs`, the engine's `changed` via `Runtime(same=m.fuzzy_eq)`; engine `Eq` uses `==`. A constant `__hash__` was rejected: react watches differing by an unsaid field collapse to one `{watch: name}` key and `squish` stops logging `CONFLICTING_ARMS`.
- **Separate MQTT messages don't share a log thread (2026-11-26, corrected 2026-12-14).** `broker.receive` builds a new `Broker` per message and handles each status with no log thread; trigger equality is uuid only (owner decision). Later messages stay standalone unless a plugin carries a thread (entrance sensor's visit, `plugins.md`). Nested runs join the outer thread; external changes are one standalone line each. See `model/triggers.md`.
- **LG AC tests can time out on a busy machine (2026-12-29).** `ca_pem` in `tests/extras/test_lg_ac.py` creates an RSA key, and finding its primes takes a random amount of time: under 0.2s alone, now and then over the 1s limit in a full parallel run. The tests that use it then error in setup with `Timeout (>1.0s)`; run them again. Left out of `_SECONDS` in `tests/conftest.py` by choice.
- **React joins a visit only if the entrance `plugin` line precedes React (2026-12-14).** Listeners fire in setup order; entrance sets the visit thread in `ActiveThread` for react to read on the same status. React first: its arrival line is standalone. `test_arrival_react_line_joins_visit` pins the working order.
- **Real pychromecast adapter has little CI coverage (2026-11-29).** Unit-tested: `fetch_state`'s unresolvable-host path, volume rounding, the idle-cast check that stops a read chiming (`test_cast_read_skips_idle_media_query`, autospec'd `MediaController` via `_fake_cast`), `_strip_googlevideo_params`. Everything else uses the stub; the live suite covers real hardware.
- **A single long YoLink disconnect isn't announced (2026-12-29).** `connect` in `yolink/dal/yosmart.py` waits for three drops within a minute, so brief ones stay quiet; a long one counts once, because paho's retries don't call `on_disconnect` again.

## Open design items
- **Base theme pair is hardcoded.** `api._base_theme` picks `m.THEME_DAY_OFF` on weekends and NYSE holidays, else `m.THEME_WORK_DAY`; `validate` requires both. Weekday-named themes (`saturday`) win over the pair; calendar compares via `api.calculate_theme`, naming no theme. Making the pair config-defined is an open design conversation: discuss the shape before changing it.
