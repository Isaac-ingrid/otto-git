#!/usr/bin/env python3
"""Hardened bounded PR check waiter, optional stale Vercel prober, verified merger, and safe local sync for otto-git."""

from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

if sys.version_info < (3, 10):
    sys.stderr.write("Error: Python 3.10 or higher is required.\n")
    raise SystemExit(2)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
VERCEL_TARGET_RE = re.compile(
    r"^https?://vercel\.com/[^/]+/[^/]+/([A-Za-z0-9_]+)(?:[/?#]|$)",
    re.IGNORECASE,
)

EXIT_MERGED = 0
EXIT_ERROR = 1
EXIT_CLOSED = 2
EXIT_EXTERNAL_BLOCKER = 3
EXIT_CONFLICT = 4
EXIT_BEHIND = 5
EXIT_CHECKS_FAILED = 6
EXIT_CHECKS_TIMEOUT = 7
EXIT_MERGE_NOT_COMPLETED = 8
EXIT_HEAD_CHANGED = 9

PASS_CONCLUSIONS = {"SUCCESS", "SKIPPED", "NEUTRAL"}
FAIL_CONCLUSIONS = {
    "FAILURE",
    "TIMED_OUT",
    "CANCELLED",
    "ACTION_REQUIRED",
    "STARTUP_FAILURE",
    "STALE",
}

Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def make_runner(workspace: Path | None = None) -> Runner:
    cwd = str(workspace.resolve()) if workspace else None

    def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
        )

    return _run


def default_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return make_runner(None)(cmd, timeout)


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_iso_age_seconds(value: str | None, now_utc: datetime.datetime | None = None) -> float | None:
    if not value:
        return None
    try:
        cleaned = value.replace("Z", "+00:00")
        parsed = datetime.datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    reference = now_utc or datetime.datetime.now(datetime.timezone.utc)
    return max(0.0, (reference - parsed).total_seconds())


def workspace_has_github_workflows(workspace: Path | None) -> bool:
    if workspace is None:
        return False
    wf_dir = workspace / ".github" / "workflows"
    if not wf_dir.is_dir():
        return False
    return any(p.is_file() and p.suffix.lower() in {".yml", ".yaml"} for p in wf_dir.iterdir())


def resolve_repo(repo: str | None, run: Runner) -> str:
    if repo:
        return repo
    proc = run(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], 15)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"failed to determine repository: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def fetch_pr(
    pr: str,
    repo: str,
    run: Runner,
    *,
    retries: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    fields = ",".join(
        [
            "number",
            "state",
            "url",
            "isDraft",
            "headRefName",
            "headRefOid",
            "headRepositoryOwner",
            "baseRefName",
            "mergeable",
            "mergeStateStatus",
            "reviewDecision",
            "statusCheckRollup",
            "mergedAt",
            "mergeCommit",
        ]
    )
    last_error = ""
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            proc = run(["gh", "pr", "view", str(pr), "--repo", repo, "--json", fields], 20)
        except subprocess.TimeoutExpired:
            last_error = "gh pr view timed out"
            if attempt + 1 < attempts:
                sleep_fn(min(2.0 * (attempt + 1), 5.0))
                continue
            raise RuntimeError(last_error)

        if proc.returncode == 0 and proc.stdout.strip():
            try:
                return json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                last_error = f"invalid JSON from gh pr view: {exc}"
        else:
            last_error = (proc.stderr or proc.stdout).strip() or f"gh pr view exited {proc.returncode}"
            lowered = last_error.lower()
            # Do not retry deterministic auth / not-found errors
            if any(tok in lowered for tok in ("could not resolve", "not found", "not logged in", "authentication", "404")):
                raise RuntimeError(f"gh pr view failed: {last_error}")

        if attempt + 1 < attempts:
            sleep_fn(min(2.0 * (attempt + 1), 5.0))

    raise RuntimeError(f"gh pr view failed after {attempts} attempts: {last_error}")


def classify_checks(
    rollup: list[dict[str, Any]] | None,
    *,
    ignore_checks: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    passed: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    ignored_lower = {name.strip().lower() for name in (ignore_checks or set()) if name.strip()}

    for item in rollup or []:
        kind = item.get("__typename")
        if kind == "StatusContext" or ("context" in item and "name" not in item):
            name = item.get("context") or "status"
            if name.lower() in ignored_lower:
                continue
            state = (item.get("state") or "").upper()
            entry = {
                "kind": "StatusContext",
                "name": name,
                "state": state,
                "url": item.get("targetUrl") or "",
                "startedAt": item.get("startedAt") or item.get("createdAt"),
            }
            if state == "SUCCESS":
                passed.append(entry)
            elif state in {"PENDING", "EXPECTED"}:
                pending.append(entry)
            else:
                failed.append(entry)
        else:
            name = item.get("name") or "check"
            if name.lower() in ignored_lower:
                continue
            status = (item.get("status") or "").upper()
            conclusion = (item.get("conclusion") or "").upper()
            entry = {
                "kind": "CheckRun",
                "name": name,
                "status": status,
                "conclusion": conclusion,
                "url": item.get("detailsUrl") or item.get("url") or "",
                "startedAt": item.get("startedAt"),
            }
            if status != "COMPLETED":
                pending.append(entry)
            elif conclusion in PASS_CONCLUSIONS:
                passed.append(entry)
            elif conclusion in FAIL_CONCLUSIONS or conclusion:
                failed.append(entry)
            else:
                pending.append(entry)

    return passed, pending, failed


def is_vercel_status(entry: dict[str, Any]) -> bool:
    if entry.get("kind") != "StatusContext":
        return False
    name = (entry.get("name") or "").lower()
    url = (entry.get("url") or "").lower()
    return "vercel" in name or "vercel.com/" in url or ".vercel.app" in url


def extract_vercel_deployment_ref(url: str) -> str | None:
    if not url:
        return None
    match = VERCEL_TARGET_RE.match(url.strip())
    if match:
        raw_id = match.group(1)
        return raw_id if raw_id.startswith("dpl_") else f"dpl_{raw_id}"
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.hostname and parsed.hostname.endswith(".vercel.app"):
        return f"{parsed.scheme}://{parsed.hostname}"
    return None


def probe_vercel_status(
    url: str,
    run: Runner,
    vercel_bin: str | None = None,
) -> str | None:
    binary = vercel_bin if vercel_bin is not None else shutil.which("vercel")
    if not binary:
        return None
    ref = extract_vercel_deployment_ref(url)
    if not ref:
        return None
    try:
        proc = run([binary, "inspect", ref], 15)
    except subprocess.TimeoutExpired:
        return None
    output = strip_ansi(f"{proc.stdout}\n{proc.stderr}")
    match = re.search(
        r"^\s*status\s+(?:●\s*)?(Ready|Error|Canceled|Building|Queued|Initializing)\b",
        output,
        re.IGNORECASE | re.MULTILINE,
    )
    if not match:
        return None
    return match.group(1).capitalize()


def delete_remote_branch_if_same_repo(pr_data: dict[str, Any], repo: str, run: Runner) -> tuple[bool, str]:
    head_ref = pr_data.get("headRefName") or ""
    base_ref = pr_data.get("baseRefName") or ""
    if not head_ref or head_ref == base_ref:
        return False, "skipped_invalid_or_base_ref"
    owner = repo.split("/", 1)[0]
    head_owner = (pr_data.get("headRepositoryOwner") or {}).get("login")
    if head_owner and head_owner.lower() != owner.lower():
        return False, "skipped_fork_branch"
    encoded_ref = urllib.parse.quote(head_ref, safe="/")
    proc = run(["gh", "api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{encoded_ref}"], 15)
    if proc.returncode == 0:
        return True, "deleted"
    detail = f"{proc.stderr}\n{proc.stdout}".lower()
    if any(tok in detail for tok in ("reference does not exist", "404", "422", "not found")):
        return True, "already_deleted"
    return False, (proc.stderr or proc.stdout).strip() or "delete_failed"


def _parse_worktree_branches(porcelain: str, current_root: str) -> set[str]:
    """Return branch short names checked out in OTHER worktrees."""
    other_branches: set[str] = set()
    norm_current = str(Path(current_root).resolve()).lower() if current_root else ""
    cur_path = ""
    cur_branch = ""
    for line in porcelain.splitlines() + [""]:
        if not line.strip():
            if cur_path and cur_branch:
                try:
                    norm_path = str(Path(cur_path).resolve()).lower()
                except OSError:
                    norm_path = cur_path.lower()
                if norm_path != norm_current:
                    other_branches.add(cur_branch)
            cur_path = ""
            cur_branch = ""
            continue
        if line.startswith("worktree "):
            cur_path = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            ref = line[len("branch "):].strip()
            cur_branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
    return other_branches


def sync_local_after_merge(
    verified_pr: dict[str, Any],
    run: Runner,
    *,
    remote: str = "origin",
) -> dict[str, Any]:
    """Cross-platform, worktree-aware, non-destructive local return to base branch after verified MERGED."""
    base_branch = verified_pr.get("baseRefName") or "main"
    head_branch = verified_pr.get("headRefName") or ""
    merged_head_oid = verified_pr.get("headRefOid") or ""
    result: dict[str, Any] = {
        "baseBranch": base_branch,
        "baseSync": "skipped",
        "localBranchCleanup": "skipped",
    }

    top_proc = run(["git", "rev-parse", "--show-toplevel"], 10)
    if top_proc.returncode != 0 or not top_proc.stdout.strip():
        result["baseSync"] = "not_a_git_repo"
        return result
    current_root = top_proc.stdout.strip()

    fetch_proc = run(["git", "fetch", "--prune", remote, base_branch], 30)
    if fetch_proc.returncode != 0:
        result["baseSync"] = "fetch_failed"
        result["detail"] = (fetch_proc.stderr or fetch_proc.stdout).strip()
        return result

    wt_proc = run(["git", "worktree", "list", "--porcelain"], 10)
    other_wt_branches = _parse_worktree_branches(wt_proc.stdout, current_root) if wt_proc.returncode == 0 else set()

    remote_base_ref = f"{remote}/{base_branch}"
    if base_branch in other_wt_branches:
        det_proc = run(["git", "checkout", "--detach", remote_base_ref], 15)
        result["baseSync"] = "detached_worktree_synced" if det_proc.returncode == 0 else "checkout_failed"
    else:
        co_proc = run(["git", "checkout", base_branch], 15)
        if co_proc.returncode != 0:
            det_proc = run(["git", "checkout", "--detach", remote_base_ref], 15)
            result["baseSync"] = "detached_fallback" if det_proc.returncode == 0 else "checkout_failed"
        else:
            anc = run(["git", "merge-base", "--is-ancestor", "HEAD", remote_base_ref], 10)
            if anc.returncode == 0:
                ff = run(["git", "merge", "--ff-only", remote_base_ref], 15)
                result["baseSync"] = "fast_forwarded" if ff.returncode == 0 else "ff_failed"
            else:
                # Never overwrite diverged local commits on base branch
                result["baseSync"] = "diverged_preserved"

    head_sha_proc = run(["git", "rev-parse", "--short=12", "HEAD"], 10)
    if head_sha_proc.returncode == 0 and head_sha_proc.stdout.strip():
        result["localHead"] = head_sha_proc.stdout.strip()

    # Safe local head branch cleanup
    if not head_branch or head_branch == base_branch:
        result["localBranchCleanup"] = "not_applicable"
        return result
    if head_branch in other_wt_branches:
        result["localBranchCleanup"] = "checked_out_elsewhere"
        return result

    local_ref_proc = run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{head_branch}"], 10)
    if local_ref_proc.returncode != 0 or not local_ref_proc.stdout.strip():
        result["localBranchCleanup"] = "not_present"
        return result
    local_head_oid = local_ref_proc.stdout.strip()

    # First try safe -d (succeeds for normal merge / rebase merge)
    del_safe = run(["git", "branch", "-d", head_branch], 10)
    if del_safe.returncode == 0:
        result["localBranchCleanup"] = "deleted_merged"
        return result

    # For verified squash merge: only delete if local tip == exact merged PR headRefOid (zero unpushed commits)
    if (
        (verified_pr.get("state") or "").upper() == "MERGED"
        and len(merged_head_oid) >= 7
        and (local_head_oid == merged_head_oid or local_head_oid.startswith(merged_head_oid))
    ):
        del_verified = run(["git", "branch", "-D", head_branch], 10)
        result["localBranchCleanup"] = "deleted_verified_squash" if del_verified.returncode == 0 else "delete_failed"
    else:
        result["localBranchCleanup"] = "preserved_local_differs_from_merged_head"

    return result


def emit(payload: dict[str, Any], code: int) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


def wait_and_merge(
    pr: str,
    repo: str | None = None,
    strategy: str = "squash",
    timeout: int = 240,
    interval: int = 8,
    settle_grace: int = 0,
    stale_grace: int = 30,
    probe_vercel: str = "auto",
    expected_head: str | None = None,
    ignore_checks: set[str] | None = None,
    dry_run: bool = False,
    sync_local: bool = False,
    remote: str = "origin",
    run: Runner = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    now_utc_fn: Callable[[], datetime.datetime] | None = None,
    vercel_bin: str | None = None,
    max_fetch_retries: int = 3,
) -> int:
    target_repo = resolve_repo(repo, run)
    start = clock_fn()
    marked_ready = False
    bypass_reason: str | None = None
    snapshot: dict[str, Any] = {}
    pinned_head = (expected_head or "").strip()

    while True:
        snapshot = fetch_pr(pr, target_repo, run, retries=max_fetch_retries, sleep_fn=sleep_fn)
        state = (snapshot.get("state") or "").upper()
        pr_url = snapshot.get("url") or ""
        current_head = (snapshot.get("headRefOid") or "").strip()

        if state == "MERGED":
            branch_deleted, delete_note = delete_remote_branch_if_same_repo(snapshot, target_repo, run)
            payload: dict[str, Any] = {
                "status": "MERGED",
                "repository": target_repo,
                "number": snapshot.get("number"),
                "url": pr_url,
                "headRefName": snapshot.get("headRefName"),
                "baseRefName": snapshot.get("baseRefName"),
                "mergeCommit": (snapshot.get("mergeCommit") or {}).get("oid"),
                "mergedAt": snapshot.get("mergedAt"),
                "remoteBranchDeleted": branch_deleted,
                "remoteBranchDeleteNote": delete_note,
            }
            if sync_local:
                payload["localSync"] = sync_local_after_merge(snapshot, run, remote=remote)
            return emit(payload, EXIT_MERGED)

        if state == "CLOSED":
            return emit(
                {
                    "status": "CLOSED",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                },
                EXIT_CLOSED,
            )

        if not pinned_head and current_head:
            pinned_head = current_head
        elif pinned_head and current_head and not current_head.startswith(pinned_head) and not pinned_head.startswith(current_head):
            return emit(
                {
                    "status": "HEAD_CHANGED",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "expectedHeadOid": pinned_head,
                    "actualHeadOid": current_head,
                    "detail": "PR head commit changed during wait; re-verify before merging.",
                },
                EXIT_HEAD_CHANGED,
            )

        if snapshot.get("isDraft") and not marked_ready:
            ready_proc = run(["gh", "pr", "ready", str(pr), "--repo", target_repo], 15)
            if ready_proc.returncode != 0:
                return emit(
                    {
                        "status": "EXTERNAL_BLOCKER",
                        "reason": "draft_cannot_be_marked_ready",
                        "detail": ready_proc.stderr.strip() or ready_proc.stdout.strip(),
                        "url": pr_url,
                    },
                    EXIT_EXTERNAL_BLOCKER,
                )
            marked_ready = True
            snapshot = fetch_pr(pr, target_repo, run, retries=max_fetch_retries, sleep_fn=sleep_fn)

        mergeable = (snapshot.get("mergeable") or "").upper()
        merge_state = (snapshot.get("mergeStateStatus") or "").upper()
        review_decision = (snapshot.get("reviewDecision") or "").upper()

        if mergeable == "CONFLICTING" or merge_state == "DIRTY":
            return emit(
                {
                    "status": "CONFLICT",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "baseRefName": snapshot.get("baseRefName"),
                    "headRefName": snapshot.get("headRefName"),
                    "url": pr_url,
                },
                EXIT_CONFLICT,
            )

        if merge_state == "BEHIND":
            return emit(
                {
                    "status": "BEHIND",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "baseRefName": snapshot.get("baseRefName"),
                    "headRefName": snapshot.get("headRefName"),
                    "url": pr_url,
                },
                EXIT_BEHIND,
            )

        if review_decision == "CHANGES_REQUESTED" or (
            merge_state == "BLOCKED" and review_decision == "REVIEW_REQUIRED"
        ):
            return emit(
                {
                    "status": "EXTERNAL_BLOCKER",
                    "reason": review_decision.lower(),
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                },
                EXIT_EXTERNAL_BLOCKER,
            )

        passed, pending, failed = classify_checks(
            snapshot.get("statusCheckRollup"),
            ignore_checks=ignore_checks,
        )

        if failed:
            return emit(
                {
                    "status": "CHECKS_FAILED",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "failedChecks": failed,
                },
                EXIT_CHECKS_FAILED,
            )

        elapsed = clock_fn() - start

        if not pending:
            # Prevent race condition where CI check runs have not yet registered right after push
            if (
                not passed
                and settle_grace > 0
                and elapsed < settle_grace
                and merge_state != "BLOCKED"
            ):
                sleep_fn(min(3.0, max(0.5, settle_grace - elapsed)))
                continue

            if mergeable == "UNKNOWN" and elapsed < timeout:
                sleep_fn(min(3.0, max(0.5, timeout - elapsed)))
                continue

            if merge_state == "BLOCKED":
                return emit(
                    {
                        "status": "EXTERNAL_BLOCKER",
                        "reason": "branch_protection_blocked",
                        "mergeStateStatus": merge_state,
                        "reviewDecision": review_decision,
                        "url": pr_url,
                    },
                    EXIT_EXTERNAL_BLOCKER,
                )
            break

        # Optional stale Vercel webhook verification (only when enabled and all pending checks are Vercel)
        vercel_enabled = probe_vercel in {"auto", "on"}
        if (
            vercel_enabled
            and mergeable == "MERGEABLE"
            and merge_state != "BLOCKED"
            and all(is_vercel_status(item) for item in pending)
        ):
            now_utc = now_utc_fn() if now_utc_fn else datetime.datetime.now(datetime.timezone.utc)
            oldest_age = max(
                (parse_iso_age_seconds(item.get("startedAt"), now_utc) or 0.0 for item in pending),
                default=0.0,
            )
            if elapsed >= stale_grace or oldest_age >= 60.0:
                effective_vercel_bin = vercel_bin if vercel_bin is not None else shutil.which("vercel")
                if effective_vercel_bin:
                    vercel_states = [
                        probe_vercel_status(item.get("url") or "", run, vercel_bin=effective_vercel_bin)
                        for item in pending
                    ]
                    failed_vercel = [
                        {**item, "vercelStatus": v_state}
                        for item, v_state in zip(pending, vercel_states)
                        if v_state in {"Error", "Canceled"}
                    ]
                    if failed_vercel:
                        return emit(
                            {
                                "status": "CHECKS_FAILED",
                                "repository": target_repo,
                                "number": snapshot.get("number"),
                                "url": pr_url,
                                "failedChecks": failed_vercel,
                            },
                            EXIT_CHECKS_FAILED,
                        )
                    if vercel_states and all(v_state == "Ready" for v_state in vercel_states):
                        bypass_reason = "vercel_ready_webhook_stale"
                        break

        if elapsed >= timeout:
            return emit(
                {
                    "status": "CHECKS_TIMEOUT",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "elapsedSeconds": round(elapsed, 1),
                    "mergeable": mergeable,
                    "mergeStateStatus": merge_state,
                    "pendingChecks": pending,
                    "passedCount": len(passed),
                },
                EXIT_CHECKS_TIMEOUT,
            )

        sleep_fn(min(float(interval), max(0.5, timeout - elapsed)))

    if dry_run:
        return emit(
            {
                "status": "READY_TO_MERGE",
                "repository": target_repo,
                "number": snapshot.get("number"),
                "url": snapshot.get("url"),
                "headRefOid": pinned_head or snapshot.get("headRefOid"),
                "bypassReason": bypass_reason,
            },
            EXIT_MERGED,
        )

    merge_cmd = ["gh", "pr", "merge", str(pr), "--repo", target_repo, f"--{strategy}"]
    if pinned_head:
        merge_cmd.extend(["--match-head-commit", pinned_head])

    merge_proc = run(merge_cmd, 30)
    if merge_proc.returncode != 0:
        detail = (merge_proc.stderr or merge_proc.stdout).strip()
        lowered = detail.lower()
        if any(tok in lowered for tok in ("head branch was modified", "match-head-commit", "does not match")):
            return emit(
                {
                    "status": "HEAD_CHANGED",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "expectedHeadOid": pinned_head,
                    "detail": detail,
                    "url": snapshot.get("url"),
                },
                EXIT_HEAD_CHANGED,
            )
        if any(tok in lowered for tok in ("out-of-date", "out of date", "behind", "base branch was modified")):
            return emit(
                {
                    "status": "BEHIND",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "detail": detail,
                    "url": snapshot.get("url"),
                },
                EXIT_BEHIND,
            )
        if any(tok in lowered for tok in ("conflict", "not mergeable", "dirty")):
            return emit(
                {
                    "status": "CONFLICT",
                    "repository": target_repo,
                    "number": snapshot.get("number"),
                    "detail": detail,
                    "url": snapshot.get("url"),
                },
                EXIT_CONFLICT,
            )
        if any(tok in lowered for tok in ("protected branch", "review", "permission", "authorized", "required status")):
            return emit(
                {
                    "status": "EXTERNAL_BLOCKER",
                    "reason": "merge_rejected",
                    "detail": detail,
                    "url": snapshot.get("url"),
                },
                EXIT_EXTERNAL_BLOCKER,
            )
        return emit(
            {
                "status": "MERGE_NOT_COMPLETED",
                "repository": target_repo,
                "number": snapshot.get("number"),
                "detail": detail,
                "url": snapshot.get("url"),
            },
            EXIT_MERGE_NOT_COMPLETED,
        )

    verify_deadline = clock_fn() + 30.0
    verified = snapshot
    while True:
        verified = fetch_pr(pr, target_repo, run, retries=max_fetch_retries, sleep_fn=sleep_fn)
        if (verified.get("state") or "").upper() == "MERGED":
            break
        if clock_fn() >= verify_deadline:
            return emit(
                {
                    "status": "MERGE_NOT_COMPLETED",
                    "repository": target_repo,
                    "number": verified.get("number"),
                    "state": verified.get("state"),
                    "url": verified.get("url"),
                    "detail": "gh pr merge returned 0 but PR state is not MERGED",
                },
                EXIT_MERGE_NOT_COMPLETED,
            )
        sleep_fn(2.0)

    branch_deleted, delete_note = delete_remote_branch_if_same_repo(verified, target_repo, run)
    payload = {
        "status": "MERGED",
        "repository": target_repo,
        "number": verified.get("number"),
        "url": verified.get("url"),
        "headRefName": verified.get("headRefName"),
        "headRefOid": verified.get("headRefOid"),
        "baseRefName": verified.get("baseRefName"),
        "mergeCommit": (verified.get("mergeCommit") or {}).get("oid"),
        "mergedAt": verified.get("mergedAt"),
        "remoteBranchDeleted": branch_deleted,
        "remoteBranchDeleteNote": delete_note,
        "bypassReason": bypass_reason,
    }
    if sync_local:
        payload["localSync"] = sync_local_after_merge(verified, run, remote=remote)
    return emit(payload, EXIT_MERGED)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Wait for PR checks with a hard timeout, head-commit lock, optional Vercel probe, verified merge, and safe local sync."
    )
    parser.add_argument("pr", help="PR number, branch name, or URL")
    parser.add_argument("--workspace", default=".", help="Target repository directory (default: current directory)")
    parser.add_argument("--repo", help="GitHub repository in owner/repo format")
    parser.add_argument(
        "--strategy",
        choices=("squash", "merge", "rebase"),
        default="squash",
        help="Merge strategy (default: squash)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=240,
        help="Maximum seconds to wait for pending checks before exiting (default: 240)",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=8,
        help="Polling interval in seconds (default: 8)",
    )
    parser.add_argument(
        "--settle-grace",
        type=int,
        default=None,
        help="Seconds to wait when 0 checks appear right after push (default: 10 if .github/workflows exists, else 0)",
    )
    parser.add_argument(
        "--stale-grace",
        type=int,
        default=30,
        help="Seconds before probing Vercel CLI for a pending Vercel Commit Status (default: 30)",
    )
    parser.add_argument(
        "--probe-vercel",
        choices=("auto", "on", "off"),
        default="auto",
        help="Optional stale Vercel webhook probing mode (default: auto, only active when vercel CLI is installed)",
    )
    parser.add_argument(
        "--expected-head",
        help="Optional expected PR head commit SHA to lock against mid-wait pushes",
    )
    parser.add_argument(
        "--ignore-check",
        action="append",
        default=[],
        help="Optional non-required check name to ignore (repeatable; use only with explicit authorization)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify readiness without executing gh pr merge",
    )
    parser.add_argument(
        "--sync-local",
        action="store_true",
        help="After verifying MERGED, safely return local repo/worktree to base branch and clean verified merged local branch",
    )
    parser.add_argument("--remote", default="origin", help="Git remote name for --sync-local (default: origin)")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    workspace = Path(args.workspace).resolve()
    settle_grace = (
        args.settle_grace
        if args.settle_grace is not None
        else (10 if workspace_has_github_workflows(workspace) else 0)
    )
    runner = make_runner(workspace)
    try:
        return wait_and_merge(
            pr=args.pr,
            repo=args.repo,
            strategy=args.strategy,
            timeout=args.timeout,
            interval=args.interval,
            settle_grace=settle_grace,
            stale_grace=args.stale_grace,
            probe_vercel=args.probe_vercel,
            expected_head=args.expected_head,
            ignore_checks=set(args.ignore_check),
            dry_run=args.dry_run,
            sync_local=args.sync_local,
            remote=args.remote,
            run=runner,
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "ERROR", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
