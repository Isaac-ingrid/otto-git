# Ship Gates, Risk Brakes & Self-Heal Budget (`otto-git` v1.1.0)

This reference governs `Ship` mode and `scripts/wait_and_merge.py`.

## 1. Trusted Policy Loading & Brake Separation

- `git_preflight.py` implements the shared `otto-dev` Profile v1 contract (validated against `tests/fixtures/profile-fixtures.json`):
  - Loads `AGENTS.md` / `CLAUDE.md` from the **trusted `<base_ref>`** first (`profile_trust: "trusted_base_ref"`), falling back to `HEAD` when no explicit `--base` was given and default branch resolution fails; an explicit nonexistent `--base` emits `explicit_base_unresolved` without silently swapping refs.
  - Emits `working_tree_profile_modified` when uncommitted changes touch `AGENTS.md` / `CLAUDE.md` while a trusted baseline profile is active.
  - If both `AGENTS.md` and `CLAUDE.md` define `otto-dev`, glob lists (`high_risk`, `do_not_edit`, `formal_watch`) are unioned fail-closed and command conflicts are reported in `profile.profile_conflicts`.
  - Matches `do-not-edit` **case-insensitively** and `high-risk` / `formal-watch` **case-sensitively** using bounded-time slash-segment DP, checking both `path` and `old_path` on staged and committed renames (`git log --no-renames`).
  - Undecidable `do-not-edit` rules (empty, `!` negation, absolute/drive/`~`, `..` traversal, unclosed `[`) emit `invalid_do_not_edit:<count>` in `preflight_blockers` and fail closed with exit code `2`.
- If a repo has no base policy yet (`profile_trust: "untrusted_working_tree"`), the agent must ask the user to confirm policy and validation commands before trusting them.
- `git_preflight.py` separates:
  - **`preflight_blockers`** (exit code `2`): secrets/sensitive files in index or push history, `do_not_edit`, `invalid_do_not_edit`, conflicts/in-progress ops, or `scan_incomplete` — hard stop in ALL modes.
  - **`risk_brakes`**: code, policy, or architectural risk — stops `Ship` at the PR and recommends `otto-code-review`.
  - **`capability_limits`**: non-GitHub platform or missing `gh` CLI — stops `Ship` at PR/MR (or `PUSHED_AWAITING_PR`) because automated verified merge is unavailable, not because the diff is risky.

## 2. Conditions That Stop `Ship` at the PR

Automatically stop right after creating the PR (and recommend `otto-code-review` whenever `risk_brakes` triggered):

1. **Policy, CI, or Submodule changes**: touches `AGENTS.md`, `CLAUDE.md`, `.github/workflows/**`, `.gitlab-ci.yml`, `.gitee/workflows/**`, `.gitattributes`, `.gitmodules`, or any submodule gitlink (`160000`).
2. **High-risk or verification assets**: touches `high_risk`, `formal_watch`, `formal/**`, `*.tla`, `.agents/skills/verify-*/**`, or `.opencodereview/**`.
3. **Diff scale & hygiene**: `> 12` changed files, `> 400` total added+deleted lines (excluding lockfiles), oversized blobs, junk files, or verified EOL mismatches.
4. **Boundary git states**: `initial_repo_no_commits`, `detached_head`, `base_ref_unresolved`, or `untrusted_dev_profile`.
5. **Cross-call self-heal circuit breaker**:
   - Production code edits made while resolving merge conflicts or CI failures exceed **`30` total added+deleted lines** (not net lines, so equal-length rewrites cannot slip past), alter public contracts, or spill outside the task scope.
   - **Retry budget**: the same failure fingerprint may be fixed at most **once**; at most **2 total self-heal push rounds** per Ship attempt. On repeated failure or budget exhaustion, stop at the PR immediately — never loop indefinitely or weaken test assertions.

### Explicit Post-Review Override

When the user says `"already reviewed, merge PR #N"`, the override binds strictly to that **exact host/repo, PR number, and reviewed full 40-char head SHA**. If `headRefOid` moved since review, pause and re-confirm. An override never bypasses secrets, `do_not_edit`, or remote branch protection.

## 3. `wait_and_merge.py` Contract & Exit-Code Matrix

Required invocation (all identity flags mandatory):

```text
<python> "$SKILL_DIR/scripts/wait_and_merge.py" <pr-number> --workspace "<repo>" --repo "<host_qualified_repo>" --expected-base "<base>" --expected-head "<full-40-sha>" --strategy squash --timeout 240
```

`wait_and_merge.py` is **purely a verifier & merger**:
- Never deletes remote or local branches (enable GitHub's native *Automatically delete head branches*; run explicit `Sync` / `Clean` locally).
- Never marks draft PRs ready automatically.
- `--dry-run` executes **zero write commands**.
- Shares **one global `--timeout` deadline** across all fetch retries, polls, settle waits, optional Vercel diagnostic probes, and post-merge verification.

| Exit Code | JSON `status` | Meaning & Agent Action |
| --- | --- | --- |
| `0` | `MERGED` (or `READY_TO_MERGE` with `--dry-run`) | GitHub confirmed `state == "MERGED"` for exact base & full head SHA; report final evidence and offer optional `Sync` |
| `1` | `ERROR` | Invalid arguments or CLI/JSON failure; inspect stderr and stop |
| `2` | `CLOSED` | PR was closed without merging; stop and report |
| `3` | `EXTERNAL_BLOCKER` | Draft PR (`pr_is_draft`), missing permission, required review, `CHANGES_REQUESTED`, or branch protection block; stop with one clear user action |
| `4` | `CONFLICT` | Merge conflict; sync base, resolve within self-heal budget, re-verify, push, retry with new full SHA |
| `5` | `BEHIND` | Branch is behind strict base; merge base, re-verify, push, retry with new full SHA |
| `6` | `CHECKS_FAILED` | Latest check attempt (or verified Vercel deployment) failed; inspect `gh run view --log-failed`, fix within self-heal budget |
| `7` | `CHECKS_TIMEOUT` | Global deadline exceeded (pending checks, missing `--require-check`, or `mergeable == UNKNOWN`); inspect diagnostics and stop |
| `8` | `QUEUED` / `AUTO_MERGE_ENABLED` / `MERGE_NOT_COMPLETED` | PR entered Merge Queue, enabled auto-merge, or stayed `OPEN`; report exact status and **NEVER declare `MERGED`**; query state without re-running `gh pr merge` |
| `9` | `HEAD_CHANGED` | PR `headRefOid` is missing or differs from `--expected-head`, or `--match-head-commit` failed; fetch & inspect new commits before re-verifying |
| `10` | `TARGET_MISMATCH` | PR `baseRefName` differs from `--expected-base`; stop immediately |

## 4. Check Verification & Optional Diagnostic Vercel Probing

- **Expected checks (`--require-check <name>`)**: repeatable flag forcing `wait_and_merge.py` to wait until every listed check appears and passes for the current SHA.
- **Settle grace (`--settle-grace`)**: when `.github/workflows` exists and `--require-check` is omitted, waits at least `10s` (even if 1 fast check finishes early) so late-registering CI checks are not skipped.
- **Rerun-aware classification**: keeps the latest attempt per `(kind, name, workflow/host)` so a passing rerun is not blocked by an older failed attempt, while distinct checks sharing a display name across different workflows/apps are never collapsed.
- **Optional Vercel probe (`--probe-vercel auto|on|off`, default `auto`)**:
  - Checks `vercel inspect` exit code `0` and extracts both `status` and deployment commit SHA.
  - Fails fast (`CHECKS_FAILED`) on verified `Error`/`Canceled`.
  - On `Ready`, emits **`vercelDiagnostics` only** — does **NOT** bypass pending GitHub checks by default.
  - Only bypasses pending Vercel GitHub status when the user explicitly passes `--allow-vercel-bypass` **AND** the deployment's commit SHA matches full `--expected-head`.
