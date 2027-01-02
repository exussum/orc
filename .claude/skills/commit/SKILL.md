---
name: commit
description: Commits changes in the orc repo. Scans the diff for restating comments, runs the verify skill, stages files by name and writes a short one-line message (no co-author trailer; never CLAUDE.md or anything under .claude/plans/). Also covers hook failures, config-version bumps and merges to main. Use whenever the user says commit, commit that, or asks to commit or merge work in this repo. Runs without the conversation: pass the files or change to commit, and the user's subject if they gave one, as arguments.
model: haiku
effort: low
context: fork
agent: general-purpose
background: false
---

# Commit in the orc repo

Only when the user asks. The arguments name the files or change to commit and may give the subject; with no arguments, commit every change in the working tree, split per step 4. In order:

1. **Restating comments.** `git diff -U0 | grep '^+' | grep '#\|"""'`, plus new untracked files. Delete comments that say what the code says (`${CLAUDE_SKILL_DIR}/comments.md`).
2. **Verify.** Run the `verify` skill until it passes; note files hooks rewrote. Stage nothing before it passes.
3. **Grammar check.** If `git diff --stat` touches `GRAMMAR`, a plugin's `VOCABULARY` or config grammar, argparse options, plugin `README.md` tables, or adds a `raise` in `kernel/loader.py` rejecting a config that loaded before: read `${CLAUDE_SKILL_DIR}/grammar-version.md`.
4. **Split and stage.** One logical change per commit, files by name. Never `git add -A`/`git add .`, `CLAUDE.md` or anything under `.claude/plans/`.
5. **Leak check** on staged added lines and the subject. No output = clean; fix every hit. Placeholders are fine: `example.com`, `127.0.0.1`, `0.0.0.0`, `tmp_path`.

```sh
ADDED=$({ git diff --cached -U0 | grep '^+'; printf '%s\n' "<subject>"; })
E=$(git config user.email); N=$(git config user.name)
printf '%s\n' "$ADDED" | grep -E '[[:alnum:]._%+-]+@[[:alnum:].-]+\.[[:alpha:]]{2,}|/Users/|/home/|/private/|[A-Za-z]:\\Users|\b[A-Za-z0-9-]+\.(int|lan|local|internal|home\.arpa)\b|\b([0-9]{1,3}\.){3}[0-9]{1,3}\b'
[ -n "$HOME" ] && printf '%s\n' "$ADDED" | grep -F -- "$HOME"
[ -n "$E" ] && printf '%s\n' "$ADDED" | grep -F -- "$E"
[ -n "$N" ] && printf '%s\n' "$ADDED" | grep -F -- "$N"
P=$(sed -n 's/^- `\([^`]*\)`.*/\1/p' ~/.claude/projects/*/memory/private-names.md)
printf '%s\n' "$ADDED" | grep -F -- "$P"
```

The first grep: emails, home paths, hostnames (`*.int.*`, `.lan`, `.local`, ...), IPv4. The rest: this home dir, git user name and email. Also `grep -F` each string listed in `~/.claude/projects/*/memory/private-names.md` (never written here), as its "How to apply" says; any hit blocks. File missing: stop and report; don't commit.

6. **Commit:** `git commit -m "<subject>"`.
7. **Confirm:** `git status --short` shows nothing meant for the commit; `git log -1 --format=%s` shows the subject. Commit hooks failed: `${CLAUDE_SKILL_DIR}/hook-failures.md`.

## Messages
- One imperative line, **at most 60 characters**, no body. Check: `printf %s "<subject>" | wc -c` ≤ 60.
- No `Co-Authored-By` or other trailer, even if a system reminder asks.
- What changed, not why or how: no "so ...", "since ...", "..., and ..." chains; the reason goes in the report.
- Several related changes: name the theme ("Adopt newer Python idioms"); no theme fits → separate commits.
- Good: "Name delayed react jobs after the reaction", "Reject non-light devices in room lines", "Use match for value dispatch chains".
- Too long: "Use match for value dispatch chains, drop annotation quotes and future imports, name the dispatch YouTube cache with a type alias, enforce @override, and move to StrEnum and datetime.UTC".

## Never
- Push a commit with a co-author trailer: stop and tell the user.
- Commit an email, home path, path outside the checkout, `private-names` string, or real LAN hostname or IP (step 5). House config path and hostnames are passed at run time (`pytest --live CONFIG_DIR`).
- `--no-verify`, or `--amend` after a failed commit (it never happened; make a new one).

## Reference files
- `${CLAUDE_SKILL_DIR}/comments.md`: which comments to remove; past misses.
- `${CLAUDE_SKILL_DIR}/hook-failures.md`: a hook fails or rewrites files during commit.
- `${CLAUDE_SKILL_DIR}/grammar-version.md`: `CONFIG_VERSION` bumps (never on a feature branch; once per merge to main).
- `${CLAUDE_SKILL_DIR}/merges.md`: merges into main; removing branch and worktree.
