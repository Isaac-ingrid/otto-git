# Ship Gates, Risk Brakes & Self-Heal Circuit Breakers

This reference governs `Ship` mode and `scripts/wait_and_merge.py`.

## 1. Risk Brake Line (Auto-Stop at PR + Recommend `otto-code-review`)

In `Ship` mode, low-risk changes proceed through verified merge. **Automatically stop right after creating the PR** (and explicitly recommend running `otto-code-review` before merging) whenever ANY of the following holds — unless the user explicitly overrides after review (e.g., `"already reviewed, merge PR #12"`):

1. **Preflight risk flags** (reported by `git_preflight.py`):
   - Hits `[do_not_edit]` (`BLOCK_PREFLIGHT` — requires explicit user authorization even before committing).
   - Hits `[high_risk]` paths from `AGENTS.md` / `CLAUDE.md` `otto-dev` profile.
   - Touches verification or formal assets (`formal_watch`, `formal/**`, `*.tla`, `.agents/skills/verify-*/**`, `.opencodereview/**`).
   - Triggers `[file_bloat]` (modified code file >500 lines with net growth >=30 lines, or new code file >400 lines).
   - Large diff: `> 12` changed files OR `> 400` changed code lines.
   - Hygiene issues unresolved: large binary files, junk files, or CRLF whole-file flips.
2. **Semantic / architectural risk**:
   - Modifies public CLI/API contracts, database schemas/migrations, auth/permissions, or billing/destructive flows.
3. **Self-healing circuit breaker**:
   - While resolving merge conflicts or fixing failing tests/CI, the agent had to modify **> 30 net lines of production business logic**, alter external contracts, or touch modules outside the original task scope.
   - Trivial mechanical fixes (formatting, lint autofix, import re-ordering, lockfile regeneration, obvious type annotation fixes, or updating stale test assertions for intentionally changed behavior) do NOT trip the circuit breaker.
4. **Platform / protection boundary**:
   - Remote platform is not GitHub (or `gh` CLI is unavailable), so verified automated PR merge is unsupported.
   - Branch protection requires human approval, signed commits, or elevated permissions.

When stopping at PR due to a risk brake, output:
- PR URL and branch name
- Exact brake triggers (from `git_preflight.py` or self-heal summary)
- Commands actually run and unverified boundaries
- Clear next step: suggest running `otto-code-review`, then replying to proceed with merge once satisfied.

## 2. `wait_and_merge.py` Exit-Code Handling Matrix

Command template:

```text
<python> "$SKILL_DIR/scripts/wait_and_merge.py" <pr-number> --workspace "<repo>" --strategy squash --timeout 240 --sync-local
```

| Exit Code | JSON `status` | Meaning | Agent Action |
| --- | --- | --- | --- |
| `0` | `MERGED` (or `READY_TO_MERGE` with `--dry-run`) | GitHub confirmed `state == "MERGED"`, remote branch cleaned (or already auto-deleted), and `--sync-local` synced base branch safely | Verify `mergeCommit` is non-empty and report final status + `localSync` result |
| `1` | `ERROR` | CLI/network/JSON failure after retries | Inspect stderr; fix auth/network issue or pause and report exact error |
| `2` | `CLOSED` | PR was closed without merging | Stop immediately and report PR URL |
| `3` | `EXTERNAL_BLOCKER` | Missing permission, required human review, `CHANGES_REQUESTED`, or branch protection block | Stop and present the single minimal user action required |
| `4` | `CONFLICT` | Merge conflict with base branch | `git fetch` + `git merge --no-edit <remote>/<base>`, resolve per `conflict-and-recovery.md`, re-verify, check self-heal breaker, push, re-run |
| `5` | `BEHIND` | Branch is behind strict base branch | `git fetch` + `git merge --no-edit <remote>/<base>`, re-verify, push, re-run |
| `6` | `CHECKS_FAILED` | One or more CI checks failed | Read logs via `gh run view --log-failed`, fix root cause within circuit breaker, re-verify locally, push, re-run |
| `7` | `CHECKS_TIMEOUT` | Hard timeout reached while checks stayed pending | Inspect pending checks; if a stuck GitHub Actions job can be rerun, rerun once and re-wait; otherwise report status and stop |
| `8` | `MERGE_NOT_COMPLETED` | `gh pr merge` exited 0 or returned non-terminal state (e.g., merge queue / auto-merge still `OPEN`) | Poll `gh pr view <pr> --json state,mergeCommit` briefly; NEVER declare done while `state != "MERGED"` |
| `9` | `HEAD_CHANGED` | PR `headRefOid` moved during wait or before `--match-head-commit` merge | Fetch remote branch, inspect unexpected new commits, re-verify before attempting merge again |

## 3. CI Launch Race Protection & Optional Vercel Probe

- **CI Settle Grace (`--settle-grace`)**: Right after `git push` + `gh pr create`, GitHub Actions may take several seconds to register `CheckRun` entries. When `.github/workflows/*.yml|yaml` exists in `--workspace`, `wait_and_merge.py` automatically waits up to `10` seconds before treating an empty check rollup as "no checks". Override with `--settle-grace <seconds>` if a repo uses slower external CI apps.
- **Head-Commit Lock (`--match-head-commit`)**: Enabled automatically using the PR's `headRefOid` (or `--expected-head <oid>`), preventing TOCTOU merges of unverified commits.
- **Optional Vercel Stale-Webhook Probing (`--probe-vercel`)**:
  - Default is `auto`: zero overhead when `vercel` CLI is not installed or no Vercel `StatusContext` is pending.
  - Only activates when ALL pending items are Vercel `StatusContext`, `mergeable == "MERGEABLE"`, `merge_state != "BLOCKED"`, grace elapsed, and `vercel` CLI is present.
  - Use `--probe-vercel off` to disable completely, or `--probe-vercel on` to require probing when Vercel checks hang.

## 4. Multi-Platform Capabilities

| Platform | Detection | Automated PR/MR | Automated Verified Merge |
| --- | --- | --- | --- |
| **GitHub** | `github.com` / `github.*` | `gh pr create` | Full (`wait_and_merge.py`) |
| **GitLab** | `gitlab.com` / `*gitlab*` | `glab mr create` (if installed), else push + MR URL & copy-paste body | Stop at MR (no blind merge without verified host script) |
| **Gitee / Bitbucket / Generic** | `gitee.com`, `bitbucket.org`, corporate hosts | Push branch + generate web PR/MR URL & copy-paste body | Stop at PR/MR |
| **Local / Solo Direct Push** | Explicit user request (`direct push` / `直推 main`) | N/A | Preflight + local quick-test + `git pull --ff-only` + `git push` (never `--force`) |
