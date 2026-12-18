## Merging a branch into main

- Before merging or rebasing onto main, check `grammar-version.md`: a batch with grammar changes needs one config-version bump commit.
- `git merge --no-ff` runs no pre-commit hooks: run `verify` on main after.
- `git merge --no-ff -m "<subject>" <branch>`, so each branch is one merge on main.
- Subject: usual commit rules (one line, ≤60 chars, no body), no "Merge branch ..." prefix. Take the branch commit's subject, keep what changed, drop any reason clause.

## After the merge

A branch checked out in a worktree can't be deleted, so in order:

1. `git worktree remove <path>`; refuses on uncommitted work, so look at it first.
2. `git branch -D <branch>`, only once `git merge-base --is-ancestor <branch> main` succeeds.
