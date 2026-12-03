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

**`otto-git` is a multi-mode, risk-braked Git workflow Skill for coding agents.** It runs a zero-dependency preflight script before touching your repository, enforces strict stopping boundaries across `Commit`, `PR`, `Ship`, and `Sync & Clean`, and automatically brakes high-risk ships at the PR for human review.

<p align="center">
  <a href="#what-it-prevents">What It Prevents</a> |
  <a href="#workflow-and-modes">Workflow</a> |
  <a href="#quick-start">Quick Start</a> |
  <a href="#usage-examples">Examples</a> |
  <a href="#boundaries-privacy-and-compatibility">Boundaries &amp; Privacy</a> |
  <a href="#directory-layout">Layout</a>
</p>

## What It Prevents

Generic "auto-ship" prompts save time on trivial static sites, but they fail quietly in real multi-repo engineering: pushing right after opening a PR can merge before GitHub Actions registers a single check; blind `git add -A` leaks `.env` files or Windows CRLF line-ending flips; and unlimited self-healing can rewrite core logic and merge it straight into `main`.

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>1. Read-Only Preflight Guard</strong><br>
      <code>scripts/git_preflight.py</code> (Python 3.10+ stdlib) inspects remote host, worktree topology, <code>AGENTS.md</code> <code>otto-dev</code> rules, secrets, large binaries, CRLF whole-file flips, and forbidden paths before any write runs.
    </td>
    <td width="50%" valign="top">
      <strong>2. Risk Brake + Review Handoff</strong><br>
      In <code>Ship</code> mode, touching high-risk paths, formal/verification assets, file bloat, <code>&gt;12</code> files, <code>&gt;400</code> code lines, or non-trivial self-heal edits stops at the PR and prompts an <a href="https://github.com/Isaac-ingrid/otto-code-review"><code>otto-code-review</code></a> pass.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. Head-Locked Verified Merge</strong><br>
      <code>scripts/wait_and_merge.py</code> adds a CI launch settle window, locks <code>gh pr merge</code> with <code>--match-head-commit</code>, retries transient API blips, and confirms remote <code>state == "MERGED"</code> before syncing locally.
    </td>
    <td width="50%" valign="top">
      <strong>4. Multi-Host &amp; Windows Native</strong><br>
      Supports GitHub (<code>gh</code>), GitLab (<code>glab</code> or MR URL fallback), Gitee, and self-hosted remotes with UTF-8 subprocess handling, worktree-safe local sync, and English PR copy free of AI signatures.
    </td>
  </tr>
</table>

### Before vs After `otto-git`

| Common Auto-Ship Failure | With `otto-git` |
| --- | --- |
| PR merges 1 second after push while `statusCheckRollup` is still `[]`, skipping CI. | Detects `.github/workflows` and waits through `--settle-grace` (default `10s`) before treating an empty rollup as zero checks. |
| Someone pushes a commit between green CI and merge; unverified code lands in `main`. | Pins `headRefOid` during polling and passes `--match-head-commit`; exits with code `9` (`HEAD_CHANGED`) if the tip moves. |
| Agent rewrites 80 lines of business logic to make CI pass and squash-merges silently. | Trips the self-heal circuit breaker (`>30` net production lines or contract change), stops at the PR, and recommends `otto-code-review`. |
| `git add -A` commits `.env`, a 50-line CRLF flip, or drops untracked local drafts via `git checkout -- .`. | `git_preflight.py` blocks secrets with exit code `2`, flags CRLF flips via `git diff -w`, and isolates unrelated drafts with path-scoped stashes. |

### Preflight Readout Example

Before committing or branching, `scripts/git_preflight.py` outputs a deterministic status and gate summary:

```text
Workspace : ./my-service
Branch    : feat/auth-refresh @ 9a41e0c7b210 (base: origin/main, ahead +2 / behind -0)
Worktree  : primary
Remote    : github (org/my-service) | CLIs: gh
Changes   : staged=0, unstaged=2, untracked=0, unmerged=0, total_files=2, code_lines=64
CI / Prof : ci_workflows=1, otto_dev=AGENTS.md:14
Ship Gate : STOP_AT_PR_AND_REVIEW
  [BRAKES]   high_risk_paths:1
  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.
```

## Workflow and Modes

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/en/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/en/workflow-light.svg">
    <img src="./assets/readme/en/workflow-light.svg" width="100%" alt="otto-git three-stage execution rail: Stage 1 read-only git_preflight.py inspection, Stage 2 four-mode routing and stop boundaries, Stage 3 split outcome between Risk Brake PR handoff to otto-code-review and low-risk head-locked wait_and_merge.py verified merge">
  </picture>
</p>

| Mode | Trigger examples | Default stop boundary |
| --- | --- | --- |
| **Commit** | `commit`, `split atomic commits`, `clean up commits` | Local commit(s) created (never pushes) |
| **PR** | `create PR`, `open MR`, `push and open PR` | Branch pushed and English PR/MR created (never merges) |
| **Ship** | `ship`, `merge to main`, `release this change` | Verified `MERGED` + worktree-safe local sync, or **auto-stop at PR** when any risk brake trips |
| **Sync & Clean** | `sync main`, `clean merged branches`, `resolve conflict` | Safe fast-forward, merged-branch cleanup report, or non-destructive recovery |
| **Direct Push** *(explicit only)* | `direct push to main` (solo repos only) | Preflight + quick test + `pull --ff-only` + `push` (never `--force`) |

> [!IMPORTANT]
> **Non-destructive by default.** `otto-git` never runs `git push --force`, `git reset --hard`, `git clean -fd`, or `--no-verify`. After a verified GitHub squash merge, `--sync-local` removes the local head branch only when its exact local commit SHA matches the merged PR's `headRefOid`.

<details>
<summary><strong>Ship Risk Brakes &amp; <code>wait_and_merge.py</code> Exit-Code Matrix</strong></summary>

#### Conditions That Stop `Ship` at the PR

- Hits `do_not_edit` paths (blocks preflight with exit code `2` before commit).
- Hits `high_risk` paths or `formal_watch` / verification assets (`formal/**`, `*.tla`, `.agents/skills/verify-*/**`).
- File bloat (`>500` lines with `>=30` net growth on a code file, or `>400` lines on a new code file) or large diffs (`>12` files or `>400` code lines).
- Unresolved hygiene alerts (large files, junk artifacts, CRLF whole-file flips).
- Self-healing conflict/CI fixes exceed `30` net lines of production business logic or alter public contracts.
- Non-GitHub remote host, missing `gh` CLI, or required human approval under branch protection.

#### `wait_and_merge.py` Exit Codes

| Code | Status | Action |
| --- | --- | --- |
| `0` | `MERGED` / `READY_TO_MERGE` | Remote `MERGED` verified, remote branch cleaned (404/422 auto-delete tolerated), optional `--sync-local` completed |
| `2` | `CLOSED` | PR closed without merge; stop and report |
| `3` | `EXTERNAL_BLOCKER` | Permission, branch protection, or review requirement; stop with one clear user action |
| `4` | `CONFLICT` | Fetch/merge base, resolve conflict, check self-heal brake, re-verify, push, retry |
| `5` | `BEHIND` | Fetch/merge base, re-verify, push, retry |
| `6` | `CHECKS_FAILED` | Inspect `gh run view --log-failed`, fix root cause within circuit breaker, push, retry |
| `7` | `CHECKS_TIMEOUT` | Hard timeout reached; inspect stuck jobs or external platform status |
| `8` | `MERGE_NOT_COMPLETED` | Merge queue or auto-merge left PR `OPEN`; never declare done until `state == "MERGED"` |
| `9` | `HEAD_CHANGED` | PR tip moved mid-wait or failed `--match-head-commit`; inspect new commits and re-verify |

</details>

## Quick Start

**Prerequisites:** Git and Python 3.10+ (standard library only, no `pip install`). GitHub PR automation requires a logged-in [GitHub CLI (`gh`)](https://cli.github.com/). Optional: [`glab`](https://gitlab.com/gitlab-org/cli) for GitLab MR creation, and `vercel` CLI only if you want stale Vercel webhook probing (`--probe-vercel auto|on|off`).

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

*Done when:* the command exits `0` (or `2` if a blocker is found) and prints your current branch, detected hosting platform, `otto-dev` profile source (if present), and `Ship Gate` decision without modifying any file.

### 3. Optional Single-Source `otto-dev` Rules

`otto-git` reads the exact same `otto-dev` section in `AGENTS.md` or `CLAUDE.md` as [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review):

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
# Commit mode: group staged/unstaged files into atomic English commits locally
Use otto-git to split these working tree changes into clean atomic commits. Do not push.

# PR mode: sync main, branch, run merge gate, push, and open an English PR (no merge)
Use otto-git to open a PR for these changes.

# Ship mode: full verified merge for low-risk diffs, auto-brake at PR for high-risk diffs
ship

# Sync & Clean mode: fast-forward main and remove safely merged local branches
Use otto-git to sync main and clean up merged local branches.

# Explicit solo direct push (never triggered implicitly)
Use otto-git to direct push this small doc fix to main.
```

### Direct Script Invocation

```bash
# JSON preflight for agent or CI consumption
python scripts/git_preflight.py --workspace "<repo>" --json

# Preview local branches already merged into base (skips protected & worktree branches)
python scripts/git_preflight.py --workspace "<repo>" --list-merged-branches

# Bounded CI wait + head-commit lock + verified merge + worktree-safe local sync
python scripts/wait_and_merge.py 42 --workspace "<repo>" --strategy squash --timeout 240 --sync-local

# Disable optional Vercel webhook probing explicitly
python scripts/wait_and_merge.py 42 --workspace "<repo>" --probe-vercel off
```

## Boundaries, Privacy, and Compatibility

### Multi-Platform Matrix

| Hosting Platform | Remote Detection | PR / MR Creation | Verified Auto-Merge |
| --- | --- | --- | --- |
| **GitHub** | `github.com`, `github.*` | `gh pr create` | Yes (`scripts/wait_and_merge.py`) |
| **GitLab** | `gitlab.com`, `*gitlab*` | `glab mr create` (or push + MR URL & English body) | Stops at MR |
| **Gitee / Bitbucket / Generic** | `gitee.com`, `bitbucket.org`, self-hosted | Push branch + web PR/MR URL & English body | Stops at PR/MR |
| **Solo Repo Direct Push** | Explicit user instruction only | N/A | Preflight + quick test + `pull --ff-only` + `push` |

### Explicit Non-Goals & Privacy

- **Clear tool boundaries:** Deep diff audits belong to [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review); concurrency proofs belong to [`otto-formal-verify`](https://github.com/Isaac-ingrid/otto-formal-verify); prose editing belongs to [`otto-humanize`](https://github.com/Isaac-ingrid/otto-humanize).
- **Local-only credential boundary:** Scripts collect zero API keys, send zero telemetry, and delegate authentication strictly to your local Git, `gh`, `glab`, or optional `vercel` CLI session.
- **Verified locally (Windows, Python 3.10+):** `19` unit and real-Git tests pass, covering multi-host URLs, `otto-dev` gates, working-tree and committed secrets, CRLF flips, CJK paths, merge conflicts, worktrees, CI settle grace, `--match-head-commit`, retries, optional Vercel probing, and squash local sync.
- **Platform & live-API boundary:** macOS and Linux use POSIX-safe stdlib paths; live remote GitHub/GitLab merges depend on your repo's active CLI login and branch protection rules.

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
