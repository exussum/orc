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

Keep `xargs` (zsh doesn't word-split `$FILES`) and the `[ -n ]` guard (an empty `--files` runs every file).

Each hook fires only for matching files (no `.py` → no mypy, pytest; node-check only `.js`; pytest `-n auto`). Commit-only (slower, rewrite locks, or can't run here): `opengrep`, `pip-audit` (lock changed), `pylock`, `uv-lock`, `betterleaks`, `betterleaks-config`, `protect-sample-config`. `.pre-commit-config.yaml` is the source of truth.

- Nothing changed / whole tree: `pre-commit run <hook> --all-files` per fast hook.
- One hook: `pre-commit run <id> --files ...`.
- `ruff format` rewrites; "Failed — files were modified by this hook" means fixed: rerun, report changed files.
- One failing test's full output: `uv run --extra test pytest -q <path>::<test>`. Suites: `codebase/tests.md`.

## Tips
- Templates and routes: tests only check rendered HTML via the Flask test client; see the page with `preview-change`.
- Report each hook's result and any failure output; a skipped hook didn't "pass".

## CI
`.github/workflows/ci.yml` (pushes and PRs to main): pytest (`-n auto`, JUnit; first, so its timings are a fresh install's), `pre-commit run --all-files` via `uvx`, then JS tests, as separate steps, which local hooks don't cover. It pins pre-commit, opengrep, pip-audit, tailwindcss and uv versions; local may differ. `betterleaks` can't run in this shell, only CI; `betterleaks-config` only checks `.betterleaks.toml` exists.
