## Remove restating comments before staging

Hooks don't check this; read `git diff` plus new files.

- Remove a comment or docstring that says what the code, its name or type hints say: `"""(lights on, sounds resuming)"""` over a `tuple[int, int]` return, `# loop over the lights`.
- Keep only a non-obvious *why*: a constraint, surprising device behavior, a workaround.
- Python, Jinja and JS; only comments added in this change.
- Design rationale goes in the report, not the code, even when true. Unsure: leave it out.
- Fix before committing, not after.

## Past failures: do it literally

- Scan **every** changed file, tests and docs included: `git diff -U0 | grep '^+' | grep '#\|"""'`.
- A trailing comment paraphrasing its line is restating, even naming the purpose (`# either order works` after a `max`/`min` swap). If the code, test name or a neighbouring test says it, delete it.
- A test-case label is restating (`# the next rise fires` under an assertion, `# re-arms after dropping below low` after an expected list). Keep a test comment only for a *why* the name and values don't show: a behavior deliberately given up, a hardware quirk.
- A comment using a term the code no longer has is wrong ("armed" after the rename to `_above`): reword or remove.
- A class docstring says what the code doesn't: why the class exists, what state it keeps, what it deliberately doesn't do. Not a retelling of its methods.
