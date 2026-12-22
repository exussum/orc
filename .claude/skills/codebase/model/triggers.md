`Trigger` (`src/orc/model.py`) says what caused a log row and which part writes its lines. Used directly for most causes; two subclasses: `Broker(origin)` and `Button` (`api.run_action` checks for it to take the snapshot path).

## The type
- `Trigger(name, *, log_source, id=<uuid4>)`, frozen. `name` is the cause (`str(trigger)`; `Broker` prints `origin:name`): device id, routine id, person or a word like `"boot"`. `id` is keyword-only, a fresh `uuid.UUID` per instance; `__post_init__` raises `TypeError` otherwise (not a hex string).
- `==`/`hash` use `id` only. `__eq__` returns `NotImplemented` for non-triggers so a test matcher on the right can answer.
- `replace(t, log_source=..., name=..., origin=...)` keeps the id: same trigger, new badge or name.
- Tests needing equal triggers share `id=` (e.g. `UUID(int=1)`).

## The active trigger
`api`, `Log` and plugins read it rather than take one. `ActiveTrigger` (`src/orc/log.py`), per thread: `set(t)` (returns `t`), `get()`, `clear()` (to `DEFAULT`, `Trigger("unset")`), `update(**changes)` = `set(replace(get(), ...))`. Nothing clears it between jobs on its own. The log thread is a separate slot, `ActiveThread`.
- `Log.write` reads it for the badge (`log_source`) and `ActiveThread.get()` for the thread.
- `api.dispatch` reads it once and sets it in each pool worker, so per-device lines land in the caller's thread.
- `api.notify` titles a push with `log_source.capitalize()`.
- `api.run_action`'s only trigger type check: `isinstance(ActiveTrigger.get(), m.Button)` decides whether a snapshot ad hoc runs as a scene override.
- Queued and delayed jobs run under the trigger that queued them (`continue_run`, below).

## Lines and threads
`Log` keeps the newest `Log.SIZE` lines in one deque, newest first, as `m.Line(timestamp, text, source, thread, metadata)` (NamedTuple; read-only `notified`, `skipped`, `link`, `collapse`). `Log.write(text, *, notification=None, link=None, skipped=None) -> Line` takes `source` from the trigger and `thread` from `ActiveThread.get()`. `Log.lines()`, `Log.clear()`. No thread table: a thread is just the id its lines carry.
- `text` is an `m.Text(template, **values)`, never a `str`. Templates are constants (core `log.Message`, a plugin's own module constants), never built from data with an f-string. `{x!c}` marks a name: the `html` template filter (`interfaces/web.py`) renders it as `<code>` and escapes the rest; `Text.plain()` drops the mark (push titles, TTS). Free text (calendar summaries, announcements, exception strings) goes in as `m.Text.literal(s)`.
- `ActiveThread` (`log.py`), thread-local: `set`, `get`, `clear`, `open()` (context manager: joins the current thread or starts one with `uuid4()`), `fresh()` (clears it for the block). Both restore the previous value on exit, even on raise. Never touches `ActiveTrigger`, so a thread can span triggers.
- **The thread resets at the start of a unit of work, not at every edge.** Fresh threads start only: per broker status (`with ActiveThread.fresh():` in `dal/broker/__init__.py`; `test_status_clears_stale_thread`); in queue events `inbound.on_expired`/`on_cancelled` (bodies in `fresh()`; `test_expired_starts_fresh_thread`, `test_cancelled_starts_fresh_thread`); per web request (`app.before_request(ActiveThread.clear)` in `runner._build_flask`, plugin blueprints included). `fresh()` is tested for clearing, restoring and restoring on raise. A scheduled job runs on the thread active when queued (none if queued outside a run). Crons, routes, plugin edges and boot steps set their trigger without clearing. `on_heard` sets its trigger only when nothing is active (BLE below). `ActiveTrigger.update` keeps the slot.
- Scheduling wrappers in `log.py`: `continue_run(fn)` (one-shot `once`, `now`) captures trigger and thread at queue time (neither active: default trigger, no thread). `new_run(fn)` (recurring `cron`) captures only the trigger, so cron lines are standalone (`thread=None`). `new_run_as(fn, trigger)`: explicit trigger, no thread (`iot` routine jobs). Each returns a `LogContextJob` (frozen dataclass), which sets trigger and thread when run and clears both after. It pickles (persisted `iot` and `travel` queues) and exposes `fn` as `__wrapped__`, which `orc_queue` reads for `ctx` and `payload`. A trigger equal to `ActiveTrigger.DEFAULT` (an unpickled copy) runs under `ActiveTrigger.clear()`, which sets the `DEFAULT` object itself, since `on_heard` compares by identity. `dispatch` workers run under `continue_run` of the caller's trigger and thread.
- `metadata`: frozenset of `m.LineAttr`: `Notified()`, `Link(url)`, `Skipped(reason)` (`api._run_rule` passes the rule's detail), `Collapse()`; presence is the flag.
- `Log.write` adds `Collapse()` itself for an `EXTERNAL` `Broker` trigger (uncommanded changes, `api.log_external`).
- Collapse and thread are independent: the slot knows nothing of Collapse, `Log.write` decides Collapse from the trigger alone, and only `group_log` combines them. Don't couple them in `Log.write` or the slot.
- A nested run joins the outer thread (`open()` reuses it). `thread=None` is standalone: external changes and anything outside a run.
- `interfaces/web.py::group_log(lines)` builds `/log/`: pure function returning `LogRow(head, children)` newest first, as stored `Line`s. A thread is one row placed at its oldest surviving line, which heads it; the rest are children, oldest first. Standalone `Collapse` lines roll up under the first when they share its source and sit within `ROLLUP_WINDOW` of the previous one; thread lines never roll up. A row's bell shows when head or a child is notified.
- Skipped lines stay grouped. `log.html` computes `hideable` (a standalone skipped line, or a thread whose children are all skipped: header hidden too, even if not skipped itself; one visible child keeps the header) and the bell. Hideable rows and skipped children get `data-skipped`; "Hide skipped" hides them in the browser only, nothing stored.
- Eviction is per line: a thread shows whichever lines survive `Log.SIZE`.

## Where triggers are built (the edges)
**Rule:** build a trigger only where something outside orc calls in (paho loop, BLE scanner, Flask, `orc_queue`, process start), then set it active. Elsewhere use the active one and re-source with `ActiveTrigger.update`. Core builds triggers only in `src/orc/interfaces/`, `dal/broker/__init__.py`, `plugins/` and `api`; plugins build their own.
- **Boot** (`interfaces/runner.py`): `Boot` holds `Trigger("boot")` and one `thread`; `_step` sets both before and after each step body, so boot lines share the thread. Boot presence and tag-key checks are `now` jobs queued after `Trigger("presence")`/`Trigger("findhub")` are set, so carry the boot thread.
- **Crons** (`interfaces/inbound.py`, registered by `runner.setup_scheduler`): `rebuild_iot_cron` `Trigger("iot")`, `check_presence_cron` `Trigger("presence")`, `refresh_tag_keys_cron` `Trigger("findhub")`.
- **Queue events** (`inbound.on_expired`, `on_cancelled`, in `fresh()`): `Trigger("expired")`; `Trigger(job.id)` for a cancelled ad hoc.
- **MQTT**: paho -> `inbound.on_message(topic, payload)` -> `api.receive_mqtt` -> `broker.receive`: one `Broker(topic, origin="mqtt", log_source=EXTERNAL)` per message; per decoded status, inside `fresh()`, sets `replace(trigger, name=device.id, origin=device.source)` and calls `listener(status)` for each. All listeners for one message share an id.
- **BLE**: `inbound.on_heard(person, when)` sets `Trigger("ble")` only when nothing is active (trigger `DEFAULT`, no thread); inside a run it leaves both alone. `dal/net.py`'s listener calls it on its own service thread, so production sightings get `Trigger("ble")` with no thread, and that thread keeps it.
- **Web**: requests start threadless (`before_request`); routes set `Trigger(...)` (`Trigger("theme")` for the system page's theme read). Checkin, expire, devices and rescan routes write inside `with ActiveThread.open():`. Plugin `web.py` sets its own (`lg_ac` pairing sets a `Broker`).
- **Scheduled routines**: `api.rebuild_iot_schedule` queues each theme entry as `new_run_as(run_schedule_routine, Trigger(routine_id))`.
- **Buttons** (`plugins/buttons.py`): `_on_event` queues `_run_button` with `Button(device.id, id=<active id>)`, keeping the message's trigger; an unknown action re-sources to `SYSTEM`.
- **Plugins**: calendar, travel `Trigger(summary)`; gmail_sorter `Trigger(login)`; YoLink `dal/yosmart.py` `Broker(name, origin="yolink")` per connect, disconnect, report; react, battery, YoLink `_on_transition` re-source with `update(log_source=...)`; entrance sets the visit thread (`plugins.md`).
- **Holiday**: `_base_theme` logs a failed holiday check under `update(log_source=SYSTEM)`.

## In tests
- Autouse `reset_process_state` clears trigger and `ActiveThread` around every test.
- Scenario `House` (`tests/scenarios/conftest.py`) feeds `broker.receive`, so the app builds triggers; `_run` sets a queued job's trigger first. `house.log_rows()`/`house.activity()` read `group_log(log.lines())`: the grouped view (header = oldest line).
