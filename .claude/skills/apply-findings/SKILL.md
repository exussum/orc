---
name: apply-findings
description: Applies an already-decided list of code changes (review findings, an approved wart list, a step-by-step fix plan) to the orc repo exactly as written, then runs the verify skill (every fast pre-commit hook: ruff, mypy, the Python and JS tests) and reports each item as applied or skipped. Use when the findings are settled and only the mechanical edits remain; the caller passes the full list as the skill's arguments. Not for deciding what to change.
model: haiku
effort: low
context: fork
agent: general-purpose
background: false
---

# Apply findings

The caller decided. Make exactly those edits, check, report. Don't redesign, widen scope or "improve" nearby code.

**Input:** numbered list; each item names file(s) and the change (exact old → new, rename, function to add/delete, call site). Empty arguments or an item without a change: stop and report; don't guess.

## Rules
- Only the listed changes plus forced follow-through: imports, call sites, type hints, tests broken by a rename or signature change.
- Read before editing. Edit tool, not `sed` (macOS `sed` has no `\b`; a silent no-op looks like success).
- Never edit `tests/scenarios/` unless the item says the user authorized it; report breaks.
- No `getattr`; never treat a bool as an int.
- `src/orc/interfaces/*` call `orc.api`, never `orc.dal`; sole exception: runner's boot wiring (MQTT, BLE, constructing `Scheduler`).
- No restating comments. Don't commit, stage or push.
- Item not applicable as written (text missing, conflicts, check fails with no obvious fix): skip and say why; don't invent a fix.

## Checks
After all edits run `verify`. Fix failures your edits caused (same rules), rerun. Failing scenario test: report, don't edit unless authorized. Report failures the items don't explain.

## Report
`N. applied` or `N. skipped: <reason>` per item; then files touched that no item named; then each `verify` hook result. Quote failing output.
