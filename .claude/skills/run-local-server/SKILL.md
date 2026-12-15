---
name: run-local-server
description: Starts or restarts the orc dev server on localhost:8000 with stub providers, and fixes the known first-run failures (MQTT discovery, Git LFS pointer files). Use whenever the user asks to spin up, run, start, restart or check the local server, or wants to see a page or template change working in the app.
model: haiku
effort: low
---

# Run the orc dev server locally

`uv run orc-dev` (Flask). Sample `src/config.ccfg` uses stub providers (stub broker) but sets no `adapter`, so the default Hubitat adapter gets empty discovery and boot dies with `mqtt: device discovery found no device documents`. Use a scratch copy; the sample takes no incidental edits. Stubs only; real house: `live-house-devices`. Routes, pages, queues: `codebase` (`map.md`).

## 1. Prerequisites (check)
- `which tailwindcss git-lfs` (`brew install tailwindcss git-lfs`); every start runs `tailwindcss` and `scripts/build_mac.py`, writing `src/orc/static/generated/`.
- `.venv` missing: `uv sync --extra test --extra lint`.

## 2. Git LFS files real, in repo AND venv
`data/src/orc_data/de421.bsp` (and `.onnx` files) are LFS; pointers fail boot in `jplephem`: `file starts with b'VERSION', not "NAIF/DAF"`.
1. `git lfs install && git lfs pull`; `head -c 8 data/src/orc_data/de421.bsp` starts `DAF/SPK`.
2. `orc_data` is a **non-editable** install with its own copy: `ls -la .venv/lib/python3.*/site-packages/orc_data/de421.bsp`; small = pointer. Fix: `uv sync --extra test --extra lint --reinstall-package orc-data` (plain `uv sync` won't; version unchanged).

## 3. Scratch config (no MQTT)
Scratchpad, never `/tmp`:

```sh
S=<scratchpad dir>
mkdir -p $S/cfg && cp src/config.ccfg $S/cfg/
sed -i '' 's/^provider broker .*/&\nprovider adapter orc.dal.mqtt.none/' $S/cfg/config.ccfg
```

`orc.dal.mqtt.none` claims no devices: every `Light`, `Button`, `Sensor` is virtual; dispatch skips them.

## 4. Start / restart

```sh
pkill -f "bin/orc-dev"; sleep 1
(ORC_CONFIG_DIR=$S/cfg nohup uv run orc-dev > $S/orc-dev.log 2>&1 &)
sleep 14
curl -s -o /dev/null -w "%{http_code}\n" localhost:8000/system/    # expect 200
```

- After a UI or server change, look at the page and report what you saw; tests alone don't close a UI change.
- Default port assumed; else `setting port` from the scratch config. First `lsof -nP -iTCP:8000 -sTCP:LISTEN`: a leftover holder makes the new server exit "Address already in use" while `curl` gets 200 from the old one. Check `$S/orc-dev.log` for that line; use another `setting port` if you may not kill it. Pages: `/`, `/device/`, `/schedule/`, `/presence/`, `/system/`, `/log/`.
- No reloader: **restart after any template or Python change**. Static JS/CSS served from disk; stylesheet rebuilt only on start.
- Won't come up: `tail -20 $S/orc-dev.log`; known causes in sections 2 and 3.
- uv's `VIRTUAL_ENV=... does not match the project environment` warning is harmless.

## 5. Stop
`pkill -f "bin/orc-dev"`.

## Notes
- System page job ids: `iot-<routine_id>-<YYYY-MM-DDTHH:MM>`; queues `adhoc`, `fetch`, `iot`, `presence`, plus plugin queues like `calendar` (`codebase`, `map.md`).
- Pause/enable and run-now are plain GETs: `/api/schedule/<queue>/<id>/pause?paused=1|0`, `/api/schedule/<queue>/<id>/run`. Restore anything toggled.
- Snapshot on the system page or log with stubs: start through a launcher, `seed-snapshot.md`.
- Committing: `commit` skill.
