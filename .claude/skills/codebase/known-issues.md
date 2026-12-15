# Known issues and deliberate behaviour

When a suspected bug proves deliberate or knowingly left, add it with reason and date; correct entries when the code changes. Check the code before relying on one.

## Not bugs
- **Unknown queue in `/api/schedule/<queue>/...`.** `Scheduler.run_now` does `self._queues[queue]`, so an unregistered name raises `KeyError` (500). Queues are a closed set (`adhoc`, `fetch`, `iot`, `presence`, plus plugin queues like `calendar`) and every caller uses one; only a hand-typed URL hits it. Branch `fix/run-now-unknown-queue` dropped (2026-11-25). `pause` and `cancel` go through the coordinator, unchecked.
- **Hide skipped resets on reload (2026-12-14).** The log page's "Hide skipped" is browser-only; the page still marks skipped lines `data-skipped`.
- **`api.py` re-exports and sqlite imports** (`init_db`, `load_durations`) keep the layering: `interfaces/runner.py` and `interfaces/web.py` use `orc.api`, never `orc.dal`. A thin pass-through used by an outer layer is a boundary, not dead code.

## Known and left alone
- **`m.fuzzy_eq` is loose; `==`/`__hash__` on `AcState` and `LightState` are exact.** Unsaid fields match anything and colour temperature matches within the mired tolerance, so `ON/None` matches `ON/cool` and `ON/heat`, which don't match each other; hence exact `==`/hash. `fuzzy_eq` users: `thinq`, `hubitat`, react `Transition`/`AcIs`, the engine's `changed` via `Runtime(same=m.fuzzy_eq)`; engine `Eq` uses `==`. A constant `__hash__` was rejected: react watches differing by an unsaid field collapse to one `{watch: name}` key and `squish` stops logging `CONFLICTING_ARMS`.
- **Stale cached audio device after a USB card re-enumerates** (pyaudio): opening fails until the card is looked up again. Fix `1130f29` (`harden/pyaudio-stale-card`, clears the cache on open failure) dropped: hardware shouldn't be a moving target (2026-11-25). Restore: `git branch harden/pyaudio-stale-card 1130f29`.
- **Separate MQTT messages don't share a log thread (2026-11-26, corrected 2026-12-14).** `broker.receive` builds a new threadless `Broker` per message and trigger equality is uuid only (owner decision). Later messages stay standalone unless a plugin carries a thread (entrance sensor's visit, `plugins.md`). Nested runs join the outer thread; external changes are one standalone line each. See `model/triggers.md`.
- **React joins a visit only if the entrance `plugin` line precedes React (2026-12-14).** Listeners fire in setup order; entrance sets the visit thread in `ActiveThread` for react to read on the same status. React first: its arrival line is standalone. `test_arrival_react_line_joins_visit` pins the working order. See `plugins.md`.
- **Real pychromecast adapter has little CI coverage (2026-11-29).** Unit-tested: `fetch_state`'s unresolvable-host path, volume rounding, the idle-cast check that stops a read chiming (`test_cast_read_skips_idle_media_query`, autospec'd `MediaController` via `_fake_cast`), `_strip_googlevideo_params`. Everything else uses the stub; the live suite covers real hardware.

## Open design items
- **Base theme pair is hardcoded.** `api._base_theme` picks `m.THEME_DAY_OFF` on weekends and NYSE holidays, else `m.THEME_WORK_DAY`; `validate` requires both. Weekday-named themes (`saturday`) win over the pair; calendar compares via `api.calculate_theme`, naming no theme. Making the pair config-defined is an open design conversation: discuss the shape before changing it.
