## Grammar changes: bump the config version on merge to main

`version` line: `codebase/model/devices-config.md`; react `if` vocabulary: `codebase/plugins.md`.

**Feature branch: no bump.** Don't touch `CONFIG_VERSION` or any `version` line (keeps `protect-sample-config` quiet); say in the commit report that the branch changes the grammar or what a config may say.

**Merge to main: one bump per batch.** Before merging or rebasing onto main (or when asked to merge), check every incoming commit for the triggers. Any hit → one bump commit for the batch (+1, not per branch); tell the user the house config in the sibling deploy repo needs the new number. Drop a branch's own bump while rebasing so two never claim one number. Grammar merged without the bump isn't done: stop and ask.

Triggers (commit report and merge):
- `.ccfg` grammar changes: `GRAMMAR` in `src/orc/kernel/loader.py`, a plugin's config grammar, or an existing line's meaning.
- Config can say something new, which an older orc rejects: a name in an expression (react `if` like `CrossedUp`, a `VOCABULARY` entry in `extras/src/orc_extras/react/__init__.py`), a device target form, a `--flag`/option on a plugin line, an accepted value.
- The loader rejects a config that used to load (repeated `define`, non-light in `room`): only a new `raise ConfigError(...)` in `kernel/loader.py`. `ConfigError` is `command_cfg`'s, imported, so a new class isn't a trigger; `git log -p -- src/orc/kernel/loader.py` shows added raises.

Check `git diff --stat` for `VOCABULARY`, `GRAMMAR`, plugin `README.md` tables, argparse; the loader diff for raises.

Bump commit: `CONFIG_VERSION` + 1 in `src/orc/kernel/loader.py`, and the `version` line in every complete config: `src/config.ccfg`, `tests/core/config.ccfg`, `tests/scenarios/config.ccfg`, each `tests/core/fixture/*.ccfg` with one (`grep -l '^version' tests/core/fixture/*.ccfg`). `validate` requires `version`. Commit with `SKIP=protect-sample-config`.
