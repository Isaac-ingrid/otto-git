# Conflict Resolution, Draft Isolation & Recovery (`otto-git` v1.1.0)

## 1. Isolating Unrelated Local Drafts Safely

### Commit Mode
- Never stage blindly on top of an existing index. Inspect full `git diff --cached` first.
- If unrelated files are already staged, or a single file mixes intended edits with unrelated local drafts, **stop and ask the user** before touching the index.

### PR / Ship Mode (Isolated Worktree First)
When the current workspace holds unrelated drafts (staged, unstaged, or untracked) alongside changes to publish:

1. **Preferred: isolated temporary `git worktree`**
   - Create a temporary worktree directly from `<remote>/<base>` on the new release branch:
     `git worktree add -b <branch-name> <temp-worktree-path> <remote>/<base>`
   - Copy or apply ONLY the verified intended changes into that isolated worktree, run tests/preflight there, commit, and push from the clean worktree.
   - Remove the temporary worktree only after confirming push succeeded (`git worktree remove <temp-worktree-path>`), leaving the user's original workspace, index, and drafts completely untouched.
   - If clean isolation fails (e.g., mixed hunks in the same file cannot be separated unambiguously), **stop and ask** — never fall back to blind commits in the dirty tree.

2. **Fallback (only if worktree is unavailable and drafts are strictly separate whole files)**:
   - Record before-state: current worktree path, branch/ref, `git stash list` count, and whether drafts are staged/unstaged/untracked.
   - Use **literal pathspecs** (`:(literal)<path>`) so glob/magic characters in filenames are never misread (`--` alone does NOT disable pathspec magic):
     `git stash push --include-untracked -m "otto-git-drafts: <timestamp>" -- ":(literal)<draft-path>"`
   - Verify a new stash entry was actually created and capture its exact OID (`git rev-parse 'stash@{0}'`) — never assume `stash@{0}` belongs to this run if the stash count did not increment.
   - Restore drafts only after returning to the original branch/worktree, using `git stash apply --index <recorded-stash-oid>` (preserving staged/unstaged boundaries when clean).
   - Verify every restored file matches before dropping the specific stash entry; if `apply` conflicts or the run aborts, **keep the stash intact** and report its OID to the user.

## 2. Conflict Resolution Protocol

### Merge / Base-Sync Conflicts (against `<remote>/<base>`)
1. Gather facts:
   ```text
   git status --short
   git diff --name-only --diff-filter=U
   git log --oneline --left-right <remote>/<base>...HEAD
   ```
2. Inspect base, `<remote>/<base>`, and current branch alongside callers and tests. Never blindly pick `ours` or `theirs` for a whole file.
3. Preserve live `<remote>/<base>` behavior unless this task explicitly replaces it; preserve this task's intended behavior; regenerate lockfiles via the official package manager.
4. Confirm `git diff --name-only --diff-filter=U` is empty and no conflict markers remain, then re-run targeted + repo validation.
5. Check the **Ship self-heal circuit breaker** (`> 30` total added+deleted production lines, contract change, or mutually exclusive product intent -> stop at PR or ask user).

### Stash Apply Conflicts
- Do **not** apply remote-base three-way assumptions to stash conflicts: the two sides are the current checkout and the recorded stash snapshot (`<stash-oid>^1` base vs `<stash-oid>`). Keep the stash entry until the user confirms restoration is complete.

## 3. Sync, Clean & Recover (Strictly Separate Authorizations)

- **Sync** (fast-forward base):
  - `git fetch --prune <remote>`
  - If current branch is base and working tree is clean, verify ancestry `git merge-base --is-ancestor HEAD <remote>/<base>` before running `git merge --ff-only <remote>/<base>`.
  - Never overwrite diverged local base commits (`git reset --hard` is forbidden).
  - In a secondary worktree where `<base>` is checked out in another worktree, use `git checkout --detach <remote>/<base>` only when explicitly syncing that worktree.
- **Clean** (merged local branches — requires explicit user authorization):
  - Run `git_preflight.py --workspace "<repo>" --list-merged-branches --json`, which verifies strict ancestry against `<base_ref>` via `git merge-base --is-ancestor` and excludes current branch, base branch, and all branches checked out in other worktrees.
  - Never rely on `git branch -d` alone as proof of merging into `<base_ref>` (because `git branch -d` checks against upstream tracking branches when set).
  - Squash-merged local branches are preserved by default; delete one only after explicit user confirmation and verifying full 40-char SHA match with atomic `git update-ref -d refs/heads/<branch> <expected-full-sha>`.
- **Recover** (`in_progress_git_ops`):
  - Report which operation (`merge` / `rebase` / `cherry-pick` / `revert` / `bisect`) is paused and list conflicted/staged files.
  - Ask whether to continue or safely abort — never silently `--abort` partial resolution work, and never run branch cleanup during recovery.

## 4. Windows PowerShell 5.1 Safe Notes

- PowerShell 5.1 does **not** support `&&` command chaining. Run commands on separate lines and check `$LASTEXITCODE -ne 0` after critical Git/Python steps.
- Wrap reflog selectors containing `{}` in single quotes so PowerShell does not parse them as script blocks: `'stash@{0}'`, `'HEAD@{1}'`.
- Pass arguments via explicit arrays or quoted literal strings, and read UTF-8 JSON output directly via `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8` when piping.
