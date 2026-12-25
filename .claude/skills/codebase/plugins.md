# Plugins (`extras/src/orc_extras/<plugin>/`)

Re-check the source before relying on a note.

## Layout
- Files: `__init__.py` (config grammar, `setup`), `api.py` (everything the plugin does), usually `model.py`, `web.py` (Flask blueprint), `static/`, `README.md`.
- Plugins: `react`, `calendar`, `entrance_sensor`, `gmail_sorter`, `lg_ac`, `lg_tv`, `memleak`, `travel`, `yolink`. Tests: `tests/extras/`, `tests/scenarios/` (`tests.md`). Example configs: `examples/configs/`.
- **Isolation:** a plugin never imports another (`orc_extras.<other>`) or names one in Python, JS or HTML. The only shared dependency is core (`orc.api`, `orc.model`); core never names a plugin. Shared helpers go into core, or each plugin keeps a copy. `tests/extras/` modules may import several plugins. The `import-linter` hook enforces imports (contracts in `pyproject.toml`); JS/HTML naming is left to review.

## Conventions (target, not yet applied everywhere)
Follow them when touching a plugin; don't move code just to match unless asked.
- `__init__.py`: `CONFIG`, `GRAMMAR`, `declare`, `setup`, and an import of each function a `plugin` line names (`pair_tv`), which core looks up on the package. No handlers or logic.
- `declare` and `setup` parse config themselves with `load_plugin_config(CONFIG, <config or ctx.config>, GRAMMAR, SERIALIZERS)` (lg_tv and yolink have no config). A job needing config at run time reads what `setup` stored in `ctx.plugin_state` (gmail_sorter) or re-parses (calendar's `schedule_events`), so calendar alone defines `CONFIG`, `GRAMMAR`, `SERIALIZERS` in `api.py` and imports them into `__init__.py`. Parsed types `api.py` also uses go in `model.py`.
- `ctx.plugin_state` has one tuple of hashable values per plugin, in memory, first stored by `setup`. It is a NamedTuple, `State` or `Config`, with the parsed settings and what changes: React's `delayed` and `sleeping`, Gmail's `notified`, Memory Leak's `history`, LG AC's captured `frames`. Entrance's `visit`, YoLink's `connected`. `orc.plugins.state_of(ctx, <plugin module>, State)` reads it, web routes included; `orc.plugins.without(rows, key)` drops the row whose first field is `key` (React, Gmail). To change a value that depends on the old one, read and write inside `with ctx.plugin_state as states:`, which holds the lock; nothing slow in there. calendar, lg_tv: none.
- `model.py` only for a type (NamedTuple, dataclass, enum, log source) used by more than one module. Present: gmail_sorter, lg_ac, memleak, react, travel.
- `api.py`: everything the plugin does after startup, both what core calls and what the plugin's own files share. Every plugin has one; none has a `plugins.py`. Core uses only what `declare()` and `setup` hand it and the functions that `plugin` lines name. Listeners `_on_<thing>`, scheduled jobs `_run_<thing>`, entry points public verbs (`pair`, `sleep`, `wake`). Helpers `_private` unless another module uses them.
- `web.py`: blueprint `bp`, `@bp.get`/`@bp.post`; imported as `<plugin>_bp`. Routes get `ctx` from `context()` in `orc.interfaces.web`.
- A test that also needs orc's own `api` imports it as `orc_api`.
- travel's queue is saved to disk with the function's path (`orc_extras.travel.api.run_job`): moving or renaming it drops the saved trips at the next start.
- `dal/` only with a real backend and a stub; interface in `interfaces.py`. The module's `Services` class has a field per service, its real module as the default (`drive: DriveService = tomtom`), handed over as `services=Services` in the `Declaration` that `declare` returns and read with `ctx.config.services_for(Services).drive`; a `provider orc_extras.travel drive orc_extras.travel.dal.drive.stub` line picks another. orc's own `Services` is in `src/orc/dal/interfaces.py`, declared by `collect_declarations`; its lines start `provider orc`.
- Module docstrings go in `README.md`. Process-wide side effects (tracing, threads) start in `setup`, not `declare`.
- A `Declaration` names handlers through their module (`api._dispatch`), not re-exports from `__init__.py`.
- `Log` (the plugin's `LogSourceEnum`) is defined once, in `model.py` when it exists.

## React (`react/`)
- `model.py`: condition classes. `__init__.py`: grammar, the `if` vocabulary (`VOCABULARY`), compiling a line to a `Watch`. `api.py`: `_on_event` only queues `_run_event`, which feeds the report to `ctx.engine.evaluate`; sleep/wake; `_recheck`. README: the vocabulary for config authors; change both together. A new name needs a config version bump (`commit` skill).
- A line compiles to one `em.Watch` per source device (`engine.md`). `turns <to>` makes the trigger a `Transition` (attribute just changed to that state, old value present); without it the trigger is `Changed(Device)`, so the rule runs on every report and its `if` decides. `Transition` and `AcIs` compare with `m.fuzzy_eq` (`model/devices-config.md`). The command is the only step; the `if` text is its guard.
- `if` text and `phrase` lines are `eval`ed against the sealed `VOCABULARY` into `em.Condition`s. Bare names mean the rule's own device attribute. `CrossedUp`/`CrossedDown` are edge conditions with hysteresis; they keep state, so `eq=False`.
- Log line (`api.py::_line`): ``Running `<rule name>` `` with the `react` badge. `_log` sets the badge to `Log.REACT` and writes the first fired rule's line, other rules fired by the same report add theirs, then all commands go in one squished `dispatch`. A delayed rule's job payload is the `em.Defer`; `_run_react` logs when it runs.
- A sleeping (paused) rule is skipped, so stateful conditions miss readings; on wake `_recheck` re-runs the watch once against the current value (a trigger that still holds fires, one that reverted doesn't). Options on every line: `--delay=<seconds> --pause=<minutes> --cooldown=<seconds>`. Cooldown (default `model.COOLDOWN`) and sleep (default `model.DEFAULT_PAUSE`, per rule name, started from the System page) are separate.

## Entrance sensor (`entrance_sensor/`)
- Config: `rules` lines naming the `inside`, `present`, `absent`, `shutdown` routines; `timed` lines.
- Shutdown (nobody present after the cleanup delay): drops the remote snapshot (`ORC_SYSTEM_SNAPSHOT`) so the next arrival isn't held back, then `override_scene` (`model/snapshots.md`) with the shutdown ad hoc's commands alone, key `entrance_sensor`, living `setting snapshot` minutes.
- Next arrival (`_run_motion`, sensor `active`): holds the `IOT` queue (`scheduler.pause_queue`), pauses presence, purges every stamp, pops the snapshot and replays it except devices the `inside` ad hoc touches (so sounds replay too), then applies timed rules. The dispatch is not forced, so an active remote snapshot (`ORC_SYSTEM_SNAPSHOT`) drops both the replay and the timed rules. An expired snapshot pops `None` and `_restorable` returns `()`: nothing replays. The visitor-left `restore_scene(SNAPSHOT_NAME, ())` has no fallback either.
- Cleanup job (`_run_trigger_sensor_off`, fixed id, `cleanup_delay_minutes` after the last motion, so a re-trigger pushes it out): `check_presence(probe=True)`, resumes presence, releases `IOT`, then decides present / visitor left / shutdown. Nobody present before or after: writes `log_nobody` with a push.
- Skipping `inside`'s devices on replay (the snapshot was taken after `inside` ran) is specific to this sensor; don't generalize to "plugin effects are transient" without asking (owner rule).
- `timed` rows build the ad hoc reset prefix like `run_action`. `_routine_commands` (`__init__.py`) reads any routine by name, all commands, conditions ignored.
- React rule `Pause playback when someone comes or goes` pauses every Chromecast shortly after the sensor goes active.

## Listener order and log threads
Mechanics: `model/triggers.md`. Plugin specifics:
- Each `setup` registers its status listener with `ctx.api.add_listener`. Setup runs in `plugin` line order (`kernel/declarations.py::collect_declarations`), so listeners fire in that order. orc's `api.log_external` is added after all plugins (`runner.start_devices`), so fires last.
- `ActiveTrigger.update(...)` or `ActiveThread.set(...)` in a listener changes them for later listeners of the same status.
- Entrance keeps `State(visit)` in `plugin_state`: a `Visit(thread, present_before)`, or `None` between visits. `_on_event` reuses the stored thread or starts one (`uuid7()`), `update(log_source=ENTRANCE)`, `ActiveThread.set(thread)`, writes `TRIGGER_MSG` only for a new visit, queues `_run_motion`. Later motion writes into the same visit.
- The visit ends in `_run_trigger_sensor_off`: stores an empty `State()`; its job carries the visit's thread (`_run_motion` scheduled it). Next motion starts a new visit.
- YoLink: `dal/yosmart.py`'s `YoLink` is an `Adapter` that keeps the readings; its `start` logs in to YoLink's cloud on its own thread. `stub.py`'s `YoLink` extends it, with a `start` that needs no thread. Both pass reports to orc's `ctx.api.receive_mqtt`, so they never touch the house's broker. Whether the cloud is connected is not a reading: it is `State(connected)` in `ctx.plugin_state`, set and announced by `api._on_connection`. `api.py` has the wet and dry rules; low battery is `orc.plugins.battery`.

## LG AC (`lg_ac/`)
- Local control over reverse-engineered ThinQ2, no LG cloud: the AC enrols over HTTPS and holds an MQTT session to orc's broker (plugin README). `dal/protocol.py` is the message format, temperatures and certificates; `dal/mqtt/thinq.py` is the `Thinq` adapter; `stub.py` beside it has a `Thinq` whose ACs obey at once. Registered in setup with `ctx.api.register_adapter`; it rides the shared broker connection and builds no trigger (the listener sees the per-message `Broker`).
- The AC is the core `AC` device; `m.AcState` and `fuzzy_eq`: `model/devices-config.md`.
- `lg-ac-calibrate` (`calibrate.py`, console script in `extras/pyproject.toml`) is rerun after drift or an AC reset: keep it working.
- Secrets: `LG_THINQ_CA_CERT`, `LG_THINQ_CA_KEY` (made by `gen_certs.py`).

## gmail_sorter
- Files: `__init__.py` (`CONFIG`, `GRAMMAR`, `SERIALIZERS`, `declare`, `setup`), `model.py` (`Rule`, `Classify`, `Log`, `Settings`, `Account`, `State`), `api.py` (`schedule_cron`, `_run_cycle` on `setting cron`, `cycle`, sorting), `imap.py` (`Mailbox`, `session`), `sqlite.py`. `setup` parses config once, checks every `rule`/`classify` line names a configured account, stores `State` in `ctx.plugin_state`.
- `api.cycle`: one IMAP session per account (`imap.session`), All Mail selected read-write; `Mailbox` calls work on UIDs in batches (`apply`: one STORE per batch).
- Age is INTERNALDATE (received). `cutoff = ctx.api.local_now() - archive_after_days`. Inbox mail at or before it with any user label is archived, whoever labelled it; unlabelled old mail is never touched.
- Younger unlabelled mail is labelled (first matching rule, else a classifier guess for unread mail if a `classify` line allows) and tracked in `orc_gmail_sorter` (`jobs_db`): one `(address, msgid, label)` row while young and in the inbox. The row stops relabelling after you remove the label, and keeps it out of training while still on the message.
- Classifier (`_train`, `_predict`) runs only when unread fresh mail matched no rule; sklearn is imported inside `_train` to keep boot fast.
- Unread notification is per account: `<account>: N unread`, linking to `https://mail.google.com/mail/?authuser=<address>`, not `/log/`.
- `label_archive` fetches the sender of every unlabelled archived mail on each run, 500 per call. The search leaves out mail you sent (`-from:me`).

## Not yet covered
`calendar`, `lg_tv`, `memleak`, `travel`, `yolink` behavior; lg_ac protocol and pairing; react's `State`/`ReactRule` bookkeeping and web endpoints.
