## When a hook fails during the commit

The commit runs every hook in `.pre-commit-config.yaml`, a superset of `verify`'s. Verify passed, so a failure usually means something changed after it, or a file was left unstaged. CI: "CI" in `verify`.

1. Read the failing hook's name; don't rerun blindly.
2. `ruff-format` rewrites in place, leaving files `MM` in `git status --short`: re-stage them by name, commit again. If the rewrite is ugly (a long trailing comment wrapped), move the comment onto its own line.
3. `ruff-check`, `mypy`, `pytest`: fix, rerun `verify`, re-stage, commit again.
4. `sample config staged` blocks commits touching `src/config.ccfg`. `SKIP=protect-sample-config` only when the user asked for that file to change.
5. New commit after a failure, never `--amend`: the failed commit never happened.
