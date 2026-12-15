# Where things live

Generated: 2026-12-04

## Refresh if stale

Never refresh on your own. Before relying on it, compare `date +%F` with **Generated**; over 30 days older: say so and check each entry you use against the code. Refresh only when asked.

Refresh: list the layout (`ls src/orc src/orc/interfaces src/orc/dal src/orc/static src/orc/templates extras/src/orc_extras tests tests/core tests/extras tests/scenarios tests/live tests/js`); confirm every file and function named here, in `plugins.md` and `tests.md` exists (`ls`, `grep -rn "def <name>" src extras/src`); fix or delete stale entries; add new top-level modules, backends, plugins, pages and JS (one line each); set **Generated** to `date +%F`; say it was refreshed. Skills aren't in git; nothing to commit.

Within 30 days: answer from the map. Something named here gone: grep and fix this file.

## Core (`src/orc/`)

- `interfaces/`: core's edges, where callers enter and triggers are set (`model/triggers.md`). `web.py` (Flask), `inbound.py` (MQTT `on_message`, BLE `on_heard`, queue `on_expired`/`on_cancelled`, the four cron functions), `runner.py` (process start). Call `orc.api`, never `orc.dal`; sole exception: `runner`'s boot wiring (broker register/start, `net.presence`, constructing `Scheduler`).
- `interfaces/web.py`: pages `/` scene, `/device/`, `/schedule/`, `/system/` (function `cfg`), `/presence/`, `/log/` (`group_log` turns flat lines into thread rows and rollups; `LogRow(head, children)`; `log.html` reads `Line.link`, `Line.notified`, `Line.skipped` in `model.py`). JSON under `/api/`: `run/<id>`, `room/<id>`, `schedule/<queue>/<id>/{pause,run,cancel}`, `schedule/theme`, `presence/...`, `announce`, `alert.mp4`, `push/{key,subscribe,open}`, `actions`, `durations`, `device/<kind>/<name>`, `POST devices` (`devices_api_batch`: linked-device sends in one log row via `_devices_api`). `/hooks.js`: one bundle from `_hooks_bundle`. Helpers like `_scheduled_queues` (system page job table). Every response `Cache-Control: no-store`; 400/404 through one JSON error handler.
- `api.py`: logic behind routes. `run_action` resolves an id (system snapshot, plugin, schedule routine, ad hoc) and runs it; `dispatch` sends commands to device handlers; `rebuild_iot_schedule` queues the day's theme entries on `iot` as `carry_as(run_schedule_routine, Scheduled(routine_id))`; presence and tag keys (`check_presence`, `rescan_presence`, `mark_present`, `refresh_tag_keys`). `log_external` logs uncommanded changes (`Source.EXTERNAL`); observability only, nothing reverted.
- `api.py` snapshots: `override_scene` / `restore_scene`, capture and raw readers, `snapshot_counts` (💡/🔊 numbers shared by the log line and the system page's Snapshot State under collapsed Internals → Status; page names a snapshot by key, log by label). `model/snapshots.md`.
- `api.py` reaches the app through `context()`, so takes no `ctx`; plugin hooks get `ctx` and call `ctx.api.<fn>()`. `decorators.py`: sqlite `connection` / `connected`, `audio_lock`; separate from `api.py` to avoid a circular import.
- `plugins/`: core plugins enabled by `plugin` lines. `buttons.py` maps `remote` lines to `run_action`: `_on_event` only queues `_run_button` on `adhoc` with a `Button` trigger, so a held press never blocks the MQTT thread. `battery.py` logs a battery crossing into critical. `plugins/__init__.py`: callable plugins such as `light_test`.
- `model.py`: shared types (`Trigger` and subclasses, `Line` and its `LineAttr` metadata, `Routine`, `IotJob`, `BleKey`, `TagClock`, `Queue`, `Lane`, `AppContext`, `Scheduler` protocol, `DeviceEnum`, `AcState`, `LightState`).
- `alerts.py`: alert video behind `/api/alert.mp4` (`render_alert_video` from `_render_alert_image` and `_tts_mp3`).
- `security.py`: certificate helpers (`load_ca`, `sign`, `pem`, `pem_to_der`; `lg_ac`) and Find Hub FMDN crypto (`fmdn_parse`, `fmdn_eids`, `fmdn_identity_key`; `dal/net.py`, `dal/findhub/nova.py`).
- `collections.py`: `LockedDict`, `LockedDeque`, `of_type`, and `pack`, the polyomino packer for the scene page (`interfaces/web.py`).
- `_build.py`: `SHA`, `BUILD_TIME`. `scripts/upload.sh` writes them then restores the committed `dev` placeholder; `runner.py` passes them to templates as `build_sha`, `build_time`.
- `log.py`: `ActiveTrigger` (per-thread current trigger), `ActiveThread` (log thread slot: `open()`, `fresh()`, `carry*` wrappers), `Message` (text of every log line, e.g. `SNAPSHOT_TAKEN`), `Log` (newest lines up to `Log.SIZE`, in memory). Rules: `model/triggers.md`.
- `interfaces/runner.py`: `orc-dev` is `runner.flask` (builds `static/generated/` with `tailwindcss` and `scripts/build_mac.py`, then `_build_app`, `_start_services`, Flask on `setting port`); prod `web()` → `GunicornApp` (1 worker, 1 thread); `orc-secrets` is `secrets()` (fetches and checks every declared secret, a row each). `setup_scheduler` registers crons `iot`, `presence`, `findhub`, `stats` (times set there). Locally: `run-local-server`.
- `dal/scheduler.py`: wraps `orc_queue`. Queues (`m.Queue`): `adhoc`, `iot` on the devices lane; `fetch`, `presence` on background; only `iot` and `travel` persist to sqlite. Plugins add queues (e.g. `calendar`). `once` / `now` / `cron` / `run_now` / `pause_job` / `cancel`; `pause_queue(q)` defers each job of a queue that comes due, `release_queue(q)` re-adds them at their slots (entrance sensor holds `iot` during a walk-in). `orc_queue.api.run` calls `fn` with only the keyword args it declares of `ctx`, `payload`; `_Carried` keeps the wrapped signature via `__wrapped__`. Re-adding a job id replaces it with a fresh, unpaused job.
- `dal/sqlite.py`: core tables `orc_theme_override`, `orc_durations`, `orc_ble_tags`, `orc_push_subscriptions`; WAL. Plugin tables: `orc_lg_tv` (`lg_tv/dal/sqlite.py`), `orc_travel_places` (`travel/dal/sqlite.py`), `orc_gmail_sorter` (`gmail_sorter/sqlite.py`). Compatibility: `principles.md`. `update_avg` writes durations in batches of `_DURATION_BATCH` to spare the Pi's SD card.
- `dal/net.py`: LAN presence probe, BLE tag listener (EID matching on FMDN frames; clock trust constants at top).
- `dal/findhub/nova.py`: BLE tag keys from Google Find Hub (`stub.py` for dev; `provider findhub`).
- `dal/secrets/`: `bws.py` (decrypts what it fetches), `keepass.py`, `stub.py`; each has `fetch_secrets()`.
- `dal/system_volume.py`: ALSA mixer (`get_volume`, `set_volume` on `Master`, `PCM`, `Speaker`), USB audio card lookup (`list_usb_audio_devices`, `card_index_for_serial`). Called by the `pyaudio` backend.
- `dal/broker/`: broker connection as a provider. `paho.py` the one MQTT client, `readonly.py` same without publishing, `stub.py` no connection, drops publishes. `__init__.py` shared: adapter list, listener bus, `receive` (builds the per-message `Broker` trigger, routes by first topic segment to the adapter's `decode`, fires listeners), `adapter_for` (commands by device type).
- `dal/mqtt/`: `adapter` slot: `hubitat.py` (default; raises at boot when discovery finds no device documents), `stub.py` (canned states, all virtual), `none.py` (no hub).
- `dal/<capability>/` (`audio`, `blaster`, `chromecast`, `holiday`, `hubitat`, `push`, `secrets`, `weather`, `findhub`): real backend plus `stub.py`, picked by `provider` lines. `interfaces.py`: provider protocols; `_conformance.py` type-checks every backend against them. `dal/chromecast/pychromecast.py`: real Chromecast adapter (only live tests: `live-house-devices`).
- `dal/push/webpush.py`: Web Push. `static/push-sw.js` opens a notification's link, or `/api/push/open?url=…` for a meeting link on a Mac, which redirects Meet to `orc-chrome://…`; that scheme is a tiny AppleScript app built from `src/mac/` into `static/generated/meet-in-chrome.sh`, installed by the `curl … | sh` line on the System page.
- `kernel/`: config loading. `loader.py`: `GRAMMAR` (core `.ccfg` lines), `CONFIG_VERSION`, `parse_config` (a serializer per keyword), `validate`, `check_secrets`; `cast.py` turns device and state text into objects; `declarations.py` collects plugin `declare()` hooks, and `_check_contract` fails a load when a plugin module holds `orc`, the config object or `orc.api`. Meaning of lines: `model/`; version bumps: `commit`. A plugin's lines are declared in its `__init__.py`.
- `templates/` (Jinja; macros in `macros.html`) and `static/`: a script per page (`schedule.js`, `system.js`, `device.js`, `scene.js`, `presence.js`) plus `orc.js` (exports `get`, `wire`, `pauseJob`, `dialogFor`, `startProgress`, `hardRefresh`, `hooks`; wires `runAction` onto `.orc-runner` / `.orc-config-runner`). `dialogFor(templates, templateId, closeId)` clones a `<dialog>` from a template holder and wires its close button (react, travel, memleak). Core hooks `static/hooks/`; vendored libs `static/vendor/`; build output `static/generated/` (own `.gitignore`). No page script imports another's. `device.js` paints swatches from `data-*` (`swatchColour`, `paintSwatch`). Tailwind input: `src/css/tailwind.src.css`.
- Config: sample `src/config.ccfg` (stub providers except the adapter); tests `tests/core/config.ccfg`.

Plugins (`extras/src/orc_extras/`): `plugins.md`. Tests: `tests.md`. Rules engine: external `orc_engine` in `.venv/lib/python3.*/site-packages/orc_engine/`: `engine.md`.

## Searching

Odd behavior: check `known-issues.md` first; several things look wrong on purpose.

Exclude vendored and generated files from recursive greps or one hit dumps a minified file: `src/orc/static/vendor/` (minified JS; `iro.min.js` is one huge line), `src/orc/static/generated/` (built CSS), `tests/js/node_modules/`. Use `grep -rn --exclude-dir=vendor --exclude-dir=generated --exclude-dir=.venv --exclude-dir=node_modules ...` or search `*.py`/`templates/`; add `| cut -c1-200` when unsure.

## Around the repo

- One uv workspace: `orc` (`src/`), `orc_data` (`data/`, Git LFS: piper voice, skyfield's `de421.bsp`; non-editable install), `orc_extras` (`extras/`, plugins). `orc_extras` depends on `orc`; core never imports extras.
- Sibling repos: `../orc-engine` (rule evaluator, pinned by git tag in `pyproject.toml`), `../command-cfg` (config parser, pinned by tag; generic grammar features there, orc-specific here), `../<deploy-repo>` (private: deployed config, the Pi's Ansible roles; name kept out of notes), and arrow, a Stream Deck client calling orc over HTTP (`/api/run`, `/api/room`, `/api/announce`, `/api/durations`, `/api/presence/<name>/checkin`). A route with no caller here may be arrow's; ask before calling it dead.
- Deploys: `scripts/upload.sh [--full]` publishes the wheel to the private registry; `scripts/build-and-install.sh` runs `scripts/install.sh` on the Pi over ssh; targets from `scripts/deploy.env` (gitignored; template `deploy.env.example`). Deploys and prod reads go through the operator: Claude never SSHes to the Pi.
- Real house config: `../<deploy-repo>/roles/orc/files/config.ccfg` and `../<deploy-repo>/roles/orc/files/plugins/orc_extras/*.ccfg`; load with `ORC_CONFIG_DIR` at that dir. Its path and hostnames never go into orc's git. Real devices: `live-house-devices`.

## Not in git

`CLAUDE.md` and `.claude/` (`.claude/plans/`, these skills) are excluded via `.git/info/exclude`; never commit them.
