# orc_engine types (`em.*`)

Separate repo (`orc-engine` on GitHub, pinned in `pyproject.toml`), no README: read `.venv/lib/python3.*/site-packages/orc_engine/model.py` (types) and `engine.py` (`Runtime.evaluate`, the world a condition reads). Re-check before relying on a note. orc's types built on these: `model/`.

## Base types
`Command`, `Subject`, `World`, `Rule`, `Action`, `Step`, `Watch`, `SnapShot`, `Change`; conditions `Condition`, `Always`, `Never`, `And`, `Or`, `Not`, `Eq`, `In`, `Has`, `Changed`, `During`; outcomes `Report`, `Defer`, `Cancel`, `Drop`, `Cooldown`.
- `Rule[D]`: `steps: tuple[Step, ...]`, `name`, `tags: frozenset[str]`; derived `condition = Or(*steps)`; `rule.commands` reads `step.command`. `Step` = `(condition, command)`. `Action[D]`: only `commands`.
- `And()` is always true. `Always()` is too but is the override bypass (`Runtime(bypass=Always())`): during a scene override `apply_override` drops other commands on non-forced dispatches, lets `Always`-tagged ones through and folds them into the snapshot.
- `SnapShot(routine, end, label)`: restore commands plus expiry (`model/snapshots.md`). In memory only: `save_snapshot(key, s)` overwrites, `snapshot_active(key)` = present and `now <= end`, `pop_snapshot(key)` removes and returns `None` if expired, `snapshots()` = unexpired by key.

## Condition
- Object with `holds(world)`. `world.read(subject)` = current value; `world.changed(subject)` = `(old, new)` or `None`, using `Runtime(same=...)` (default `==`; orc passes `m.fuzzy_eq`, `model/devices-config.md`), which may get `old=None` for an unseen subject. `Eq` uses `==`.
- Level conditions (`Eq`, react `Range`) hold on every reading; edge ones (react `Transition`, `CrossedUp`/`CrossedDown`) only on the changing reading.
- Stateful conditions must be `eq=False`: a `Watch` is a frozen dataclass used as a dict key (cooldown, pending jobs), and identity hashing keeps identical lines from sharing state.

## Watch and evaluation
- `Runtime.evaluate(items, *, read, changes=())` returns one outcome per item; `world(read, changes)` builds the same world for a bare `holds`; `apply_override(commands)` is what non-forced `api.dispatch` calls.
- `Watch(condition, rule, delay, cooldown, cancel)`.
- `cooling_until(watch)` returns when the watch's cooldown ends, or `None` once it has; cancelling a `Defer` before its delay ends clears the cooldown. A watch in cooldown returns `Cooldown`, whose `count` is how many times a device reported the change since the rule ran (more than 1 is a repeat), and keeps its old readings, so an edge condition sees the same change again next time; stateful conditions must allow for that.
- Conditions only see the readings they are checked against. A sleeping react rule checks nothing (`plugins.md`), a watch in cooldown only its trigger, and `And`/`Or` stop at the first condition that decides. So a `CrossedUp`/`CrossedDown` in a react `if` can miss readings and not re-arm; if it must see them all, list it first and set no cooldown.
