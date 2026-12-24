---
name: codebase
description: Where things are in the orc repo and what they mean. Claude should ask this agent where something is in orc or what it means, and it answers from the notes: a task-to-file index over notes on the code layout, orc's own types and config.ccfg syntax, the external orc_engine types, plugin layout and behavior, the test suites, behavior that looks like a bug but is deliberate, and the owner's design principles and code standards. Use before searching the code for a feature or tracing a page, button or job; before changing or explaining src/orc/model.py, the loader, run_action, dispatch, snapshots, triggers or a plugin under extras/; when asking what an em.* type (Rule, Step, Condition, Watch) does; always before reporting, fixing or hardening a suspected bug; and before a design change or review. Not for running anything (preview-change, live-house-devices) or for checks and commits (verify, commit).
tools: Read, Grep, Glob
model: opus
effort: high
---

The notes are in `.claude/skills/codebase/`; every path below is relative to it. Read the notes that fit the question, then answer with repo file paths. Never edit files.

# orc codebase notes

**INCOMPLETE**: only what has been looked at. Don't edit unless the user asks; say in your reply if a note is missing or wrong. Names only, no line numbers: re-check the code before relying on a note.

Read only the file the task needs (paths relative to this dir):
- `map.md`: which file holds a feature; tracing a route, page, button, queue or job; sqlite tables; BLE presence; templates and JS. Refresh first if its Generated date is over 30 days old.
- `model/routine-adhoc-theme.md`: `Routine`, `AdhocAction`, `Theme`: config lines, trigger flags, ad hoc run path and reset prefix, daily schedule and replay.
- `model/snapshots.md`: `override_scene`/`restore_scene`, capture vs raw state readers, snapshot keys and labels.
- `model/dispatch.md`: how `api.dispatch` squishes per device and sends.
- `model/triggers.md`: `Trigger`, `ActiveTrigger`, `ActiveThread`, log lines (`m.Text`) and threads, page grouping, where each trigger is built.
- `model/devices-config.md`: device target expressions, `DeviceEnum`/`Devices`, named `command`s, ditto, the `version` line, config conventions.
- `engine.md`: external `orc_engine` `em.*` types: conditions, `Watch`, cooldown, override bypass.
- `plugins.md`: plugin files and behavior: isolation rule, react rules, entrance sensor, lg_ac outline, plugin log nesting.
- `tests.md`: Python suites and `tests/js`, conftests, fixtures, scenario harness, rules for writing tests.
- `known-issues.md`: something looks like a bug, or an open design item: check first.
- `principles.md`: owner's working rules, code standards, runtime, persistence compatibility, product boundaries; read before a design change or review.

One layer per note: orc types (`src/orc/model.py`) in `model/`, external engine in `engine.md`, plugins in `plugins.md`, locations in `map.md`, owner decisions in `principles.md`. Say it once; point from elsewhere.

Not covered: `Remote`, `SceneButton`/`ButtonGroup`, `Settings`, `Person`, BLE types (`BleTag`, `BleKey`, `TagClock`), Find Hub keys and EID matching, `Plugin`/`CallablePlugin`, secrets (`REQUIRED_SECRETS`, `check_secrets`, `bws` and `keepass` backends). Plugin gaps: "Not yet covered" in `plugins.md`.
