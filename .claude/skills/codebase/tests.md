# Test suites

All Python suites live under `tests/`; one `pytest` runs them (`testpaths = ["tests"]`). Running and hooks: `verify` skill.

- `tests/conftest.py` (shared): sets `ORC_CONFIG_DIR=tests/core` and `ORC_QUIET_STUBS=1` (no stub warnings), loads that config, declares `--live`. Autouse fixtures: `reset_process_state` (clears broker adapters and listeners, active trigger, `ActiveThread`, stub Chromecast and audio devices, before and after each test), `no_sleep` (patches `time.sleep`), `jobs_db` (fresh `:memory:` connection per test for `decorators.connection` and `orc.dal.sqlite.connection`, runs core `init_db`, closes at teardown; scenarios get it too, so `house` takes no `jobs_db` argument).
- `tests/core/`: orc's own tests. Its conftest autouse fixtures (`core_registry` with small test enums, `reset_presence`, `ctx`) apply only here. `test_view.py` (Flask client; `template_folder` relative to the test file), `test_api.py`, `test_dal.py`, `test_loader.py`, `test_mqtt.py` etc. Loader cases: one `tests/core/fixture/*.ccfg` each. Config dir: `tests/core/config.ccfg`, `tests/core/plugins/`.
- `tests/extras/`: plugin tests. Keeps `__init__.py` so its `test_plugins.py` doesn't collide with core's; shared helpers via `from .conftest import ...`. Fixture configs in `tests/extras/fixture/`. A hand-built state fixture (`ruleset` in `test_react.py`) may need a new state field set; symptom: `KeyError` on a dict it never filled.
- `tests/scenarios/`: plugins booted end to end from the directory's own `config.ccfg` (names the plugins) and `plugins/`, real `api`, fake scheduler (`Jobs`), controlled clock; one file per plugin or feature. Harness `house`: `house.report(device, attribute, value)` feeds `broker.receive`; `house.at`/`advance` move the clock (advance between events, never two at one instant); `run_next_job`/`drain_job_queue` run jobs; assert on `house.commands()`, `house.log_rows()` (source, head line, child lines), `house.activity()`. These are the owner's spec: never edit without authorization, even mechanically; fix code or harness, or report the failure.
- `tests/live/`: real hardware, opt-in `--live CONFIG_DIR`: `live-tests.md` in `live-house-devices`.
- `tests/js/`: JS unit tests for `src/orc/static/` (`orc.test.js`, `hooks.test.js`, `device.test.js` with vendored iro as a global, `dom.js` helper), `node --test` via `npm --prefix tests/js test`; the `js-tests` hook installs `node_modules` on first use.

## Writing tests (owner's rules)
- Configs are `.ccfg` fixture files, not strings in code; parametrize over (name, expectation) pairs.
- Cover logic worth protecting; plumbing and glue can ship bare. Suites are deterministic, so a failure is real.
- Short `subject_outcome` names.
- Fixtures are named for what they return, not how (`external_statuses`). A name shared with code means the same object (`ctx`); otherwise add a source/type qualifier (`flask_client`, `keepass_db`). Config-installing fixtures: `config_<field>` as the code spells it; autouse resets: `reset_<what>`; two fixtures doing one job are one. The code's vocabulary wins.
