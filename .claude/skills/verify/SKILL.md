---
name: verify
description: Runs the fast orc pre-commit hooks (ruff, mypy, import contracts, the pytest suites, node --check, JS tests) over the changed files so failures surface before committing; opengrep, pip-audit and the lock checks run only at commit. Use after editing Python, templates or JS in this repo, when the user asks to run the tests, check, or verify a change, and before any commit.
model: haiku
effort: low
context: fork
agent: general-purpose
background: false
---

# Verify a change in the orc repo

From the repo root, fast hooks over every changed file (staged or not) plus new untracked ones:

```sh
FILES="$({ git diff --name-only --diff-filter=d HEAD; git ls-files --others --exclude-standard; })"
[ -n "$FILES" ] || { echo "no changed files"; exit 0; }
for hook in check-merge-conflict end-of-file-fixer trailing-whitespace ruff-check ruff-format node-check mypy import-linter pytest js-tests; do printf '%s\n' "$FILES" | xargs pre-commit run "$hook" --files; done
```

`xargs`, not unquoted `$FILES`: zsh doesn't word-split, so `--files $FILES` passed one bogus name and every hook said "no files to check". The `[ -n ]` guard stops an empty `--files` running pre-commit on every file.

Each hook fires only for matching files (no `.py` → no mypy, pytest; node-check only `.js`; pytest `-n 8`). Commit-only (slower or rewrite locks): `opengrep`, `pip-audit` (lock changed), `pylock`, `uv-lock`. `.pre-commit-config.yaml` is the source of truth. To commit after: `commit` skill.

- Nothing changed / whole tree: `pre-commit run <hook> --all-files` per fast hook.
- One hook: `pre-commit run <id> --files ...`. Commit-only ids: `opengrep`, `betterleaks`, `betterleaks-config`, `protect-sample-config`, `uv-lock`, `pylock`, `pip-audit`.
- `ruff format` rewrites; "Failed — files were modified by this hook" means fixed: rerun, report changed files.
- `pytest` runs every suite under `tests/` in one `pytest -n 8`; `js-tests` runs `tests/js` with `node --test` (installs `tests/js/node_modules` first time) when `src/orc/static/` or `tests/js/` changed. `live` needs `--live CONFIG_DIR` (`live-house-devices/live-tests.md`). One failing test's full output: `uv run --extra test pytest -q <path>::<test>`.

## Tips
- `KeyError` on a dict a fixture never filled: a hand-built plugin state fixture likely needs a new field (`codebase/tests.md`).
- Templates and routes: tests only check rendered HTML via the Flask test client; see the page with `run-local-server`.
- Report each hook's result and any failure output; a skipped hook didn't "pass".

## CI
`.github/workflows/ci.yml` (pushes and PRs to main): `pre-commit run --all-files` via `uvx` on Python 3.14, then pytest (`-n 8`, JUnit) and JS tests as separate steps, which local hooks don't cover. It pins pre-commit, opengrep, pip-audit, tailwindcss and uv versions; local may differ. opengrep `--config auto` downloads `https://semgrep.dev/c/p/default`, served as YAML not JSON (a `jq` filter fails). `betterleaks` can't run in this shell, only CI; `betterleaks-config` only checks `.betterleaks.toml` exists.
