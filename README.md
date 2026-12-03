<p align="right">
  <strong>English</strong> | <a href="./README.zh-CN.md">简体中文</a> | <a href="./SKILL.md">SKILL.md</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/en/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/en/hero-light.svg">
    <img src="./assets/readme/en/hero-light.svg" width="100%" alt="otto-git hero overview: four Git workflow modes on the left and a release gate card on the right showing BLOCK_PREFLIGHT, STOP AT PR handoff to otto-code-review, and verified AUTO_SHIP merge">
  </picture>
</p>

**`otto-git` is a multi-mode, risk-braked Git workflow Skill for coding agents.** It runs a read-only, fail-closed preflight script against your actual index and push history, enforces explicit authorization boundaries across `Commit`, `PR`, `Ship`, and `Sync / Clean / Recover`, and stops risky ships at the PR for review.

<p align="center">
  <a href="#what-it-prevents">What It Prevents</a> |
  <a href="#workflow-and-modes">Workflow</a> |
  <a href="#quick-start">Quick Start</a> |
  <a href="#usage-examples">Examples</a> |
  <a href="#boundaries-privacy-and-compatibility">Boundaries &amp; Privacy</a> |
  <a href="#directory-layout">Layout</a>
</p>

## What It Prevents

Generic "auto-ship" prompts fail quietly in real multi-repo engineering: checking only working-tree diffs misses secrets sitting in the staged index or buried in earlier commits; unpinned PR merges can land unverified commits pushed mid-wait; and automatic post-merge branch deletion or draft auto-ready can destroy work outside the current task.

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>1. Scoped, Fail-Closed Preflight</strong><br>
      <code>scripts/git_preflight.py</code> (Python 3.10+ stdlib) loads <code>otto-dev</code> policy from the trusted base ref, scans the staged index and unpushed commit blobs separately, sanitizes credentialed URLs, and returns <code>SCAN_INCOMPLETE</code> on probe errors.
    </td>
    <td width="50%" valign="top">
      <strong>2. Risk Brake + Review Handoff</strong><br>
      In <code>Ship</code> mode, editing policy/CI/submodules, hitting high-risk paths, <code>&gt;12</code> files, <code>&gt;400</code> added+deleted lines, or self-heal edits over <code>30</code> lines stops at the PR and prompts an <a href="https://github.com/Isaac-ingrid/otto-code-review"><code>otto-code-review</code></a> pass.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. Pure, Identity-Locked Merger</strong><br>
      <code>scripts/wait_and_merge.py</code> locks host-qualified <code>--repo</code>, <code>--expected-base</code>, and full 40-char <code>--expected-head</code> under one global deadline, handles Merge Queue and reruns, and executes zero branch deletions or worktree switches.
    </td>
    <td width="50%" valign="top">
      <strong>4. Multi-Host &amp; Windows Native</strong><br>
      Supports GitHub (<code>gh</code>), GitLab (<code>glab</code> or <code>PUSHED_AWAITING_PR</code>), Gitee, and self-hosted remotes with NUL-delimited UTF-8 parsing, PowerShell 5.1 safe rules, and English PR copy free of AI signatures.
    </td>
  </tr>
</table>

### Before vs After `otto-git`

| Common Auto-Ship Failure | With `otto-git` (`v1.1.0`) |
| --- | --- |
| Secret staged in index (working tree reverted) or deleted in commit 2 slips past `git diff HEAD`. | Scans actual `git diff --cached` + staged blobs AND every commit patch &amp; blob across `base..HEAD`; blocks with exit code `2`. |
| Candidate branch edits `AGENTS.md` to weaken `do_not_edit` or swap test commands. | Loads `otto-dev` from trusted `<base_ref>` first, flags `AGENTS.md`/`CLAUDE.md` conflicts, and stops policy/CI edits at the PR. |
| PR head or base drifts before merge, or `--dry-run` mutates a draft/merged PR. | Requires host-qualified `--repo`, `--expected-base`, and full 40-char `--expected-head`; `--dry-run` runs zero write commands. |
| `git add` silently includes pre-staged drafts or `mergeable=UNKNOWN` times out into a merge. | Requires full `git diff --cached` verification before commit, prefers isolated worktrees for PR/Ship, and fails closed on `UNKNOWN` timeout. |

### Preflight Readout Example

Before committing or branching, `scripts/git_preflight.py` outputs a deterministic status and gate summary:

```text
Workspace : ./my-service
Branch    : feat/auth-refresh @ 9a41e0c7b210 (base: origin/main, ahead +2 / behind -0)
Worktree  : primary
Remote    : github (github.com/org/my-service) | CLIs: gh
Changes   : staged=0, unstaged=2, untracked=0, unmerged=0, total_files=2, churn_lines=64
CI / Prof : ci_workflows=1, otto_dev=origin/main:AGENTS.md:14 (trusted_base_ref)
Ship Gate : STOP_AT_PR_AND_REVIEW
  [RISK]     high_risk_paths:1
  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.
```

## Workflow and Modes

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/en/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/en/workflow-light.svg">
    <img src="./assets/readme/en/workflow-light.svg" width="100%" alt="otto-git three-stage execution rail: Stage 1 trusted read-only preflight, Stage 2 explicit authorization routing across Commit, PR, Ship, and Sync/Clean/Recover, Stage 3 split between Risk Brake PR handoff to otto-code-review and pure head-locked wait_and_merge.py">
  </picture>
</p>

| Mode | Explicit authorization examples | Default stop boundary |
| --- | --- | --- |
| **Commit** | `commit`, `split atomic commits` | Full staged diff verified, local commit(s) created (never pushes) |
| **PR** | `create PR`, `open MR`, `release` | Branch pushed and English PR/MR created, or `PUSHED_AWAITING_PR` (never merges) |
| **Ship** | `ship`, `merge to main`, `open PR and merge` | Verified `MERGED` (or `QUEUED`), or **auto-stop at PR** when any risk brake trips |
| **Sync / Clean / Recover** | `sync main` / `clean merged branches` / `recover conflict` | Executes only the single authorized action (never mixes recovery with cleanup) |
| **Direct Push** *(explicit only)* | `direct push to main` (solo repos only) | Verifies `push_url` -> fetch &amp; fast-forward -> tests final tree -> explicit refspec push |

> [!IMPORTANT]
> **Pure merger, zero hidden branch mutations.** `wait_and_merge.py` never deletes remote/local branches, never flips draft PRs to ready, and never switches local checkouts. Use GitHub's native *Automatically delete head branches* setting remotely, and invoke `Sync` or `Clean` explicitly locally.

<details>
<summary><strong>Ship Risk Brakes &amp; <code>wait_and_merge.py</code> Exit-Code Matrix</strong></summary>

#### Conditions That Stop `Ship` at the PR

- **Preflight blockers (exit `2`, stops all modes):** secrets/sensitive files in index or push history, `do_not_edit`, conflicts/in-progress ops, or `scan_incomplete`.
- **Policy / CI / Submodule changes:** edits to `AGENTS.md`, `CLAUDE.md`, `.github/workflows/**`, `.gitlab-ci.yml`, `.gitattributes`, `.gitmodules`, or submodule gitlinks (`160000`).
- **Risk &amp; scale:** hits `high_risk` or `formal_watch`/verification assets, `>12` files, `>400` added+deleted lines (excluding lockfiles), oversized blobs, junk artifacts, or verified EOL mismatches.
- **Self-heal circuit breaker:** conflict/CI repairs exceed `30` total added+deleted production lines, alter public contracts, repeat the same failure fingerprint, or exceed 2 push rounds.
- **Capability limits:** non-GitHub remote host, missing `gh` CLI, or required human review under branch protection.

#### `wait_and_merge.py` Exit Codes

| Code | Status | Action |
| --- | --- | --- |
| `0` | `MERGED` / `READY_TO_MERGE` | Remote `MERGED` verified for exact base &amp; 40-char head SHA (`--dry-run` runs zero writes) |
| `1` | `ERROR` | Invalid arguments or CLI/JSON failure; stop and inspect stderr |
| `2` | `CLOSED` | PR closed without merge; stop and report |
| `3` | `EXTERNAL_BLOCKER` | Draft PR (`pr_is_draft`), permission, branch protection, or review requirement |
| `4` | `CONFLICT` | Merge conflict; sync base, resolve within self-heal budget, re-verify, push, retry with new full SHA |
| `5` | `BEHIND` | Branch behind strict base; sync base, re-verify, push, retry |
| `6` | `CHECKS_FAILED` | Latest check attempt (or verified Vercel `Error`/`Canceled`) failed; inspect `gh run view --log-failed` |
| `7` | `CHECKS_TIMEOUT` | Global deadline exceeded (pending checks, missing `--require-check`, or `mergeable == UNKNOWN`) |
| `8` | `QUEUED` / `AUTO_MERGE_ENABLED` / `MERGE_NOT_COMPLETED` | PR entered Merge Queue, enabled auto-merge, or stayed `OPEN`; never declare `MERGED` |
| `9` | `HEAD_CHANGED` | PR `headRefOid` missing or differs from `--expected-head`, or `--match-head-commit` rejected |
| `10` | `TARGET_MISMATCH` | PR `baseRefName` differs from `--expected-base`; stop immediately |

</details>

## Quick Start

**Prerequisites:** Git and Python 3.10+ (standard library only, no `pip install`). GitHub PR automation requires a logged-in [GitHub CLI (`gh`)](https://cli.github.com/). Optional: [`glab`](https://gitlab.com/gitlab-org/cli) for GitLab MR creation, and `vercel` CLI only if you want optional Vercel diagnostic probing (`--probe-vercel auto|on|off`).

### 1. Install the Skill

**Ask your coding agent (recommended):**

```text
Please install this skill: https://github.com/Isaac-ingrid/otto-git
```

**Or install via CLI:**

```bash
npx skills add Isaac-ingrid/otto-git
```

**Or clone manually** into your client's skills directory (`~/.claude/skills/`, `~/.codex/skills/`, or a directory listed in `~/.gemini/config/skills.json`):

```bash
git clone https://github.com/Isaac-ingrid/otto-git.git
```

### 2. Run Your First Read-Only Preflight

```bash
python scripts/git_preflight.py --workspace .
```

*Done when:* the command exits `0` (or `2` if a blocker/incomplete scan is found) and prints your current branch, host-qualified repository, trusted `otto-dev` source, and `Ship Gate` decision without modifying any file.

### 3. Optional Single-Source `otto-dev` Rules

`otto-git` reads the same `otto-dev` section in `AGENTS.md` or `CLAUDE.md` as [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review) (loaded from the trusted base ref when available):

```markdown
## otto-dev
- quick-test: `python -m unittest discover -s tests`
- merge-gate: `python -m unittest discover -s tests -v`
- high-risk: `src/auth/**`, `src/storage/**`
- do-not-edit: `vendor/**`
```

## Usage Examples

### Prompting Your Agent

```text
# Commit mode: verify full staged diff and create clean atomic English commits locally
Use otto-git to split these changes into clean atomic commits. Do not push.

# PR mode: isolate drafts via worktree, run merge gate, push, and open an English PR (no merge)
Use otto-git to open a PR for these changes.

# Ship mode: explicit merge grant; auto-brakes at PR for high-risk or policy/CI diffs
ship

# Sync / Clean / Recover (each authorized separately)
Use otto-git to sync main.
Use otto-git to clean merged local branches.

# Explicit solo direct push (never triggered implicitly)
Use otto-git to direct push this small doc fix to main.
```

### Direct Script Invocation

```bash
# JSON preflight for agent or CI consumption
python scripts/git_preflight.py --workspace "<repo>" --json

# Preview local branches verified as strict ancestors of base (skips worktree branches)
python scripts/git_preflight.py --workspace "<repo>" --list-merged-branches

# Read-only readiness check (zero write commands)
python scripts/wait_and_merge.py 42 --repo github.com/org/repo --expected-base main --expected-head "<40-char-sha>" --dry-run

# Identity-locked wait and merge with explicit required check under one 240s deadline
python scripts/wait_and_merge.py 42 --repo github.com/org/repo --expected-base main --expected-head "<40-char-sha>" --require-check tests --timeout 240
```

## Boundaries, Privacy, and Compatibility

### Multi-Platform Matrix

| Hosting Platform | Remote Detection | PR / MR Creation | Verified Auto-Merge |
| --- | --- | --- | --- |
| **GitHub / GHES** | `github.com`, `github.*` | `gh pr create --repo <host/owner/repo>` | Yes (`scripts/wait_and_merge.py`) |
| **GitLab** | `gitlab.com`, `*gitlab*` | `glab mr create` (or `PUSHED_AWAITING_PR` + MR URL &amp; English body) | Stops at MR |
| **Gitee / Bitbucket / Generic** | `gitee.com`, `bitbucket.org`, self-hosted | `PUSHED_AWAITING_PR` + English body (and creation URL where supported) | Stops at PR/MR |
| **Solo Repo Direct Push** | Explicit user instruction only | N/A | Check `push_url` -> fetch/ff-only -> test final tree -> refspec push |

### Explicit Non-Goals & Privacy

- **Clear tool boundaries:** Deep diff audits belong to [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review); concurrency proofs belong to [`otto-formal-verify`](https://github.com/Isaac-ingrid/otto-formal-verify); prose editing belongs to [`otto-humanize`](https://github.com/Isaac-ingrid/otto-humanize).
- **Local-only credential boundary:** Scripts collect zero API keys, send zero telemetry, sanitize credentials out of remote URLs, and delegate auth strictly to your local Git, `gh`, `glab`, or optional `vercel` CLI.
- **Verified locally (Windows, Python 3.10+):** `15` multi-scenario unit and real-Git tests pass, covering pre-staged/mixed-hunk detection, staged &amp; transient-history secret/blob scans, trusted base policy anti-tampering, dotfile globs, CJK conflicts, secondary worktrees, identity locking, zero-write `--dry-run`, reruns, Merge Queue, shared deadlines, and SHA-verified Vercel diagnostics.
- **Platform &amp; live-API boundary:** macOS and Linux use POSIX-safe stdlib paths; live remote GitHub/GHES/GitLab merges and Merge Queue behavior depend on your repo's active CLI login and branch protection rules.

## Directory Layout

```text
otto-git/
├── SKILL.md
├── LICENSE
├── README.md
├── README.zh-CN.md
├── assets/
│   └── readme/
│       ├── en/
│       │   ├── hero-light.svg / hero-dark.svg
│       │   └── workflow-light.svg / workflow-dark.svg
│       └── zh-CN/
│           ├── hero-light.svg / hero-dark.svg
│           └── workflow-light.svg / workflow-dark.svg
├── references/
│   ├── pr-and-commit-style.md
│   ├── ship-gates.md
│   └── conflict-and-recovery.md
├── scripts/
│   ├── git_preflight.py
│   └── wait_and_merge.py
└── tests/
    ├── test_git_preflight.py
    └── test_wait_and_merge.py
```

## Testing

```bash
python -m unittest discover -s tests -v
```

## License

[MIT](./LICENSE)
