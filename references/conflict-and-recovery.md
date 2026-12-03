# Conflict Resolution, Partial-Tree Isolation & Recovery

## 1. Isolating Unrelated Local Drafts Safely

When the working tree contains BOTH files for the current Commit/PR/Ship AND unrelated work-in-progress drafts (modified or untracked):

- **NEVER** run `git add -A` followed by `git checkout -- .` or `git clean -fd` — `git checkout -- .` does not remove untracked drafts and cleanup commands risk permanent data loss.
- **Preferred path for `Commit` mode**: Stage ONLY the intended files with `git add -- <file1> <file2> ...`, verify `git diff --cached --stat`, commit, and leave unrelated files untouched in the working tree.
- **Preferred path when switching branches (`PR` / `Ship` from base branch)**:
  1. If unrelated drafts are modified tracked files or untracked files that do NOT conflict with `<remote>/<base>`, switch branch first ONLY if safe; otherwise use **path-scoped stash** so drafts and release files are never mixed:
     - Stash ONLY the unrelated draft paths with a unique timestamped message:
       `git stash push --include-untracked -m "otto-git-drafts: <timestamp>" -- <draft-path-1> <draft-path-2>`
     - Record the exact stash OID (`git rev-parse stash@{0}`).
     - Create the release branch from `<remote>/<base>` (if the release changes themselves need to move across base updates, stash them separately with `otto-git-release: <timestamp>` and apply on the new branch).
  2. Commit ONLY the release files on the new branch.
  3. After returning to the base branch (or if stopping at PR while keeping the working tree clean), restore the recorded draft stash (`git stash apply <recorded-draft-stash-oid>`), verify every draft file is back intact, and ONLY THEN drop that specific stash entry (`git stash drop <stash-ref>`).
  4. Never drop pre-existing user stashes (`stash_count` recorded by `git_preflight.py`).

## 2. Conflict Resolution Protocol

Applies to `git merge`, `git stash apply`, and PR conflicts against `<remote>/<base>`:

1. **Gather full context first**:
   ```text
   git status --short
   git diff --name-only --diff-filter=U
   git log --oneline --left-right <remote>/<base>...HEAD
   ```
2. **Inspect all three sides** (common ancestor, `<remote>/<base>`, and current branch) plus callers, tests, types, and recent commits. Never blindly pick `ours` or `theirs` for an entire file.
3. **Arbitration rules**:
   - `<remote>/<base>` represents current live behavior; preserve it unless the current task explicitly replaces it.
   - Current branch represents the current feature/fix goal; never silently drop it just to clear markers.
   - When both sides added valid capabilities, integrate interfaces, data flow, and edge cases so both hold.
   - Regenerate lockfiles and generated artifacts using the repo's official package manager/build tool rather than hand-editing them.
4. **Verify clean resolution**:
   - Ensure `git diff --name-only --diff-filter=U` is empty and no `<<<<<<<` / `=======` / `>>>>>>>` conflict markers remain.
   - Run targeted tests for conflicted files, then full repo validation.
5. **Check the Ship risk brake**:
   - If resolving the conflict required substantial production logic changes (`> 30` net lines) or resolving mutually exclusive product intentions, **stop at PR** (or ask the user with clear options and a recommended choice before merging).

## 3. Secondary Git Worktrees & Diverged Local Base Branch

- **Secondary worktree**: When `base_checked_out_elsewhere` is `true` (e.g., `main` is checked out in the primary worktree), `git checkout main` will fail. `wait_and_merge.py --sync-local` automatically switches the secondary worktree to `git checkout --detach <remote>/<base>` instead.
- **Diverged local `main`**: If local `main` has unpushed local commits (`git merge-base --is-ancestor HEAD origin/main` returns non-zero):
  - Never run `git reset --hard origin/main`.
  - Branch new PRs directly from `origin/main`.
  - After merge, keep local `main` commits intact and report `baseSync: "diverged_preserved"`.
- **Squash-merged local branch cleanup**:
  - `git branch -d <branch>` fails after a GitHub squash merge because the squash commit has a new SHA.
  - `wait_and_merge.py --sync-local` deletes the local branch ONLY AFTER confirming BOTH GitHub `state == "MERGED"` AND `local_branch_oid == verified_pr.headRefOid` (proving zero unpushed commits remain). Otherwise it preserves the local branch and reports why.

## 4. Interrupted Operation Recovery (`in_progress_git_ops`)

When `git_preflight.py` detects an unfinished `merge`, `rebase`, `cherry-pick`, `revert`, or `bisect`:

1. Inspect `git status` and explain to the user which operation is paused and which files are conflicted/staged.
2. Never blindly run `--abort` (which discards partial conflict resolution work) without checking whether the user wants to **continue** or **abort** safely.
3. Once resolved or aborted cleanly, re-run `git_preflight.py` to confirm a clean starting point before proceeding.
