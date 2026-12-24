---
name: dev-server
description: Starts or stops the orc dev server on localhost:8000 with stub providers, and fixes the known first-run failures (MQTT discovery, Git LFS pointer files). Only preview-change uses it. The request is start (optionally followed by seed-snapshot) or stop. Reports the URL, status and log path; doesn't judge pages.
tools: Bash, Read
model: haiku
effort: low
---


# Manage the orc dev server

Do the action in the request, then report. The request says `start` or `stop`; `start` may add `seed-snapshot`. No action given: stop and report. Never edit repo files, and never judge whether a page looks right: the caller does that.

`uv run orc-dev` (Granian). Sample `src/config.ccfg` uses stub providers (stub broker) but sets no `adapter`, so the default Hubitat adapter gets empty discovery and boot dies with `mqtt: device discovery found no device documents`. Use a scratch copy; the sample takes no incidental edits.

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

## 4. Start
Always stops a running server first, so `start` is also the restart:

```sh
pkill -f "bin/orc-dev"; pkill -f "seed_launcher.py"; sleep 1
(ORC_CONFIG_DIR=$S/cfg nohup uv run orc-dev > $S/orc-dev.log 2>&1 &)
sleep 14
curl -s -o /dev/null -w "%{http_code}\n" localhost:8000/system/    # expect 200
```

- `seed-snapshot`: write it with Bash (a heredoc) from `.claude/skills/dev-server/seed-snapshot.md` to `$S/seed_launcher.py` and start it in place of `uv run orc-dev`: `(ORC_CONFIG_DIR=$S/cfg nohup uv run python $S/seed_launcher.py > $S/orc-dev.log 2>&1 &)`.
- Default port assumed; else `setting port` from the scratch config. First `lsof -nP -iTCP:8000 -sTCP:LISTEN`: a leftover holder makes the new server exit "Address already in use" while `curl` gets 200 from the old one. Check `$S/orc-dev.log` for that line; use another `setting port` if you may not kill it.
- Won't come up: `tail -20 $S/orc-dev.log`; known causes in sections 2 and 3.
- uv's `VIRTUAL_ENV=... does not match the project environment` warning is harmless.

## 5. Stop
`pkill -f "bin/orc-dev"; pkill -f "seed_launcher.py"`.

## Report
- What you did, the URL with its port, and the `/system/` status code.
- The log path (`$S/orc-dev.log`) and the scratch config dir.
- It didn't come up: the last 20 log lines and which known cause matched, if any.
