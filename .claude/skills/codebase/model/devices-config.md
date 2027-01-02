## Devices
- Device targets (`append`, `room`, `define ... <devices> <state>`, `setting *_device`) are Python expressions `eval`ed by `cast.resolve_device` with the sealed device types as namespace. Bare type (`Light`) = all members; `{…}` a set; `Light - {…}` via `DeviceEnumMeta.__sub__` (returns a set); `|` and `{*LGTV}` work. Set order is hash-based: compare commands as sets.
- `room <name> <devices> <state>` takes `Light` only; the loader raises otherwise (`_room`) because `run_room`'s `off` override (`squish(..., state_override=OFF)`) fails for Chromecast, AC, USB. `run_room`: `on` sends the room's commands, `off` overrides them to off, `follow` turns other rooms off and sends this one's.
- `AcState`/`LightState` `==` and `__hash__` are exact dataclass ones (`AcState.current_temperature` ignored). `m.fuzzy_eq(a, b)` (`model.py`) is the loose "already in that state" test; other values use `==`. For lights: any two `off` are equal, `None` on either side is ignored, colour temperature matches within the mired tolerance (`_within_a_mired`; the wire carries mireds), and 0 compares exactly.
- `DeviceEnum` members carry `capabilities`, `room`, `label`; `Devices(...)` wraps a tuple (`all()`, `one()`); `DeviceNamespace` (`registry.devices.Light`) resolves known-but-undeclared types to empty enums.
- `Presence` kind (`_dispatch_presence`, `api.py`): declared like any type (`device define Presence`, `device add Presence <id> <person>`, `device seal Presence`, or `device only`); value is the `person` name, checked against `person` lines in `validate`. State must be a positive whole number of minutes: checks the person in with the stamp N minutes ahead (an entrance delete keeps it) and a timer (`presence-<person>`, `_expire_presence_job`) forces expiry then; a new number replaces the timer. `on`, `off`, 0, negatives and other states raise. Not in `controllable_devices` (off the devices page); not captured by snapshots.
- Config: `device define <type>`, `device add` rows, `device seal`; or `device only` for one member. Hub types (`Light`, `Button`, `Sensor`) take ids from the zigbee config; members not in it land in `virtual_devices` ("virtual" = not on the hub, not a group).

## Named commands (`command`)
- `command define <name>`, `command append <name> <devices> <state>` build a tuple of `em.Command` (tag None) in `objects["command"]`. Its serializer runs right after `device`, so a command may be defined after lines that include it. Duplicate define, unknown name or non-`\w+` name raises.
- `ad_hoc include <id> <command>` appends the steps; `routine include <id> <command> [--trigger-*]` appends them with the trigger as each step's condition and tag. Includes are copies; nothing survives the loader.
- `NAME - <devices>` removes those members from every step, drops emptied steps; an include left empty raises. No `+`.
- Ditto wrinkle: an include line's trigger sits one token earlier than an append's, so `. .` after an include doesn't copy the trigger.

## Config syntax (command_cfg)
- A `.` token (not first) repeats the token at that position on the previous parsed line, whatever its command, across blank lines.
- Lines run in file order, so devices, people, commands and routines are defined above the lines that use them. `setting` lines run last.
- An indented line continues the previous command. `${NAME-default}` expands from the environment.
- Every complete config needs one `version <n>` line (`loader.CONFIG_VERSION`); `validate` rejects a missing one and the parser any number this orc doesn't read. When to bump it: `commit` skill.
- Config is hand-edited on purpose; the UI Configuration view stays read-only. Routines and ad hocs have an id (`ROUTINE_*`, `AD_HOC_*`) and a display name: references, run requests, job ids and arrow use the id; log and pages show the name.
- `src/config.ccfg` is the public contract: a grammar change migrates the sample, the tests and the house config in one change, no deprecation machinery; no incidental edits to the sample (`protect-sample-config` hook; `SKIP=protect-sample-config` is the deliberate gate).
