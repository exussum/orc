## Routine
- `Routine = em.Rule[Devices]` (`model.py`, alias). Fields and `Step`: `engine.md`.
- Step conditions from the config trigger flag (`loader._condition`):
  - none -> `em.And()` (always true)
  - `--trigger-person SYSTEM` -> `em.Always()`, the override bypass (`engine.md`). While the `ORC_SYSTEM_SNAPSHOT` override is active, scheduled theme runs (`force=False`) lose every command except `Always`-tagged ones.
  - `--trigger-person ANYONE` -> `m.Anyone()`; `<name>` -> `m.Present(name)`
  - `--trigger-weather X` -> `m.Weather(...)`; person and weather are exclusive on one line
- Only tag in use: `SKIP_REPLAY_TAG` (`routine define ... --skip-replay`).
- Config: `routine define <id> <name>`, then `routine append <id> <devices> <state> [trigger]`. A repeated `define` raises `ValueError` ("Routine ... is already defined").
- Readers of `config.routines`: `default_config` = `ROUTINE_DEFAULT` (restore fallback), `reset_config` = `ROUTINE_RESET` (ad hoc reset prefix), `settings.emergency_routine`, themes, entrance sensor's `_routine_commands`. `validate` requires `ROUTINE_DEFAULT`, `ROUTINE_RESET`, a routine named `Reset`, and the work day / day off themes. A routine none of these reach is dead config (`/api/run` only finds theme-placed routines).

## Ad hoc
- `AdhocAction(em.Action[Devices])` (`model.py`): inherits `commands`; adds `name`, `delay: timedelta`, `snapshot: timedelta | None`, `section: str | None`, `reset: bool = True`. `__post_init__` raises for `snapshot` with `delay` or with `reset=False`.
- Config: `ad_hoc define <id> <name> [--snapshot=] [--delay=] [--section=] [--no-reset] [<devices> <state>]`, then `ad_hoc append`. Stored in `config.ad_hoc_routines`. Repeated `define` raises `ValueError` ("Ad-hoc routine ... is already defined").
- `section`: `scene` (scene buttons, loader-validated) or `system` (system page).
- Run path (`api.run_action`): button trigger + `snapshot` + no active snapshot -> `override_scene` with the commands alone, after `_pause_not_stop` rewrites Chromecast `stop` to `pause`; otherwise `dispatch(reset_config.commands + commands, force=True)` (prefix only when `reset`), all sent after `delay`.
- `reset` means only that prefix: `ROUTINE_RESET`'s commands, not `AD_HOC_RESET`.
- A second press while a snapshot is active takes the other branch (prefix + commands), still pausing instead of stopping, so the restore can resume. So a `--snapshot` ad hoc runs two ways, and hand-written reset copies (lights off, `Chromecast stop`) in its commands make the button path work.
- The pages don't mark an ad hoc that has no commands; `no_func` marks only a plugin line with no function.

## Theme
- `Theme(name, entries)`; `ThemeEntry(when: time | str, routine: Routine, routine_id)`. The time (clock, `sunrise`, `sunset`) is on the entry.
- Config: `theme <name> <routine> <time>`. Looked up in routines only; an ad hoc id raises `Unknown routine`.
- Day's theme: `api._scheduled_theme(day)` = active override's theme, else a weekday-named theme (`monday`, ...), else `_base_theme` (weekend or market holiday -> day off, else work day). `calculate_theme` returns its name (shown on the system page and to calendar). If the holiday provider raises `OSError`, `RuntimeError`, `ValueError` or `KeyError`, `_base_theme` logs and treats the day as a work day.
- Day's jobs: `iot-cron` (`inbound.rebuild_iot_cron`) runs `api.rebuild_iot_schedule`, queuing each entry on the persistent `iot` queue as `run_schedule_routine` with payload `m.IotJob(rule, routine_id)` (its trigger: `model/triggers.md`). A theme override and the `rebuild_jobs` plugin re-derive on demand; a theme change rebuilds the forward schedule only.
- No catch-up: boot after an outage is idle for the elapsed day (owner decision). `replay_day(now)` re-applies today's elapsed entries for whoever is present, skipping `--skip-replay` routines; `back_on_schedule` calls it.
- `config.schedule_routines` holds only theme-placed routines, so `run_action` can't find e.g. Welcome or Emergency.

## Routine vs ad hoc
- An ad hoc is a routine whose steps always hold, plus run options. Its commands carry no tag (not `Always`); they run because `dispatch` gets `force=True`. Neither is a subset: routines have conditions and tags, ad hocs `delay`/`snapshot`/`section`/`reset`.
- Triggers attach from outside: theme entries, `remote`/`button` lines, `/api/run/<id>`.
