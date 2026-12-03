#!/usr/bin/env python3
"""Pure, globally-deadlined, identity-locked GitHub PR waiter and merger for otto-git v1.1.0.

Does NOT mutate branches, mark drafts ready, or switch local worktrees.
Remote branch deletion should be handled by repository settings; local sync/cleanup belongs to Sync & Clean.
"""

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
FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
VERCEL_TARGET_RE = re.compile(
    r"^https?://vercel\.com/[^/]+/[^/]+/([A-Za-z0-9_]+)(?:[/?#]|$)",
    re.IGNORECASE,
)
VERCEL_SHA_RE = re.compile(
    r"(?:commit|sha|gitCommitSha)\s*[:=\t ]+([0-9a-fA-F]{40})\b",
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
EXIT_TARGET_MISMATCH = 10

PASS_CONCLUSIONS = {"SUCCESS", "SKIPPED", "NEUTRAL"}
FAIL_CONCLUSIONS = {
    "FAILURE",
    "TIMED_OUT",
    "CANCELLED",
    "ACTION_REQUIRED",
    "STARTUP_FAILURE",
    "STALE",
}

PR_BASE_FIELDS = [
    "number",
    "state",
    "url",
    "isDraft",
    "headRefName",
    "headRefOid",
    "baseRefName",
    "mergeable",
    "mergeStateStatus",
    "reviewDecision",
    "statusCheckRollup",
    "mergedAt",
    "mergeCommit",
]
PR_EXTENDED_FIELDS = PR_BASE_FIELDS + ["mergeQueueEntry", "autoMergeRequest"]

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


def parse_iso_timestamp(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        cleaned = value.replace("Z", "+00:00")
        parsed = datetime.datetime.fromisoformat(cleaned)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def parse_iso_age_seconds(value: str | None, now_utc: datetime.datetime | None = None) -> float | None:
    ts = parse_iso_timestamp(value)
    if ts == 0.0:
        return None
    ref = (now_utc or datetime.datetime.now(datetime.timezone.utc)).timestamp()
    return max(0.0, ref - ts)


def workspace_has_github_workflows(workspace: Path | None) -> bool:
    if workspace is None:
        return False
    wf_dir = workspace / ".github" / "workflows"
    if not wf_dir.is_dir():
        return False
    return any(p.is_file() and p.suffix.lower() in {".yml", ".yaml"} for p in wf_dir.iterdir())


def _remaining_timeout(deadline: float, clock_fn: Callable[[], float], cap: int = 20) -> int:
    rem = deadline - clock_fn()
    if rem <= 0:
        raise TimeoutError("global timeout exceeded")
    return max(1, min(cap, int(rem) if rem >= 1 else 1))


def fetch_pr(
    pr: str,
    repo: str,
    run: Runner,
    *,
    deadline: float,
    clock_fn: Callable[[], float],
    sleep_fn: Callable[[float], None],
    retries: int = 3,
    use_extended_fields: list[bool] | None = None,
) -> dict[str, Any]:
    """Fetch PR JSON while strictly honoring the shared global deadline."""
    ext_flag = use_extended_fields if use_extended_fields is not None else [True]
    last_error = ""
    attempts = max(1, retries)

    for attempt in range(attempts):
        rem = deadline - clock_fn()
        if rem <= 0:
            raise TimeoutError("global timeout exceeded while fetching PR")
        fields = ",".join(PR_EXTENDED_FIELDS if ext_flag[0] else PR_BASE_FIELDS)
        cmd_timeout = _remaining_timeout(deadline, clock_fn, cap=20)
        try:
            proc = run(["gh", "pr", "view", str(pr), "--repo", repo, "--json", fields], cmd_timeout)
        except subprocess.TimeoutExpired:
            last_error = "gh pr view timed out"
        else:
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    return json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    last_error = f"invalid JSON from gh pr view: {exc}"
            else:
                last_error = (proc.stderr or proc.stdout).strip() or f"gh pr view exited {proc.returncode}"
                lowered = last_error.lower()
                # Fallback gracefully if older GHES lacks mergeQueueEntry / autoMergeRequest
                if ext_flag[0] and any(tok in lowered for tok in ("unknown json field", "mergequeueentry", "automergerequest")):
                    ext_flag[0] = False
                    continue
                if any(tok in lowered for tok in ("could not resolve", "not found", "not logged in", "authentication", "404")):
                    raise RuntimeError(f"gh pr view failed: {last_error}")

        if attempt + 1 < attempts:
            wait_s = min(2.0 * (attempt + 1), 5.0, max(0.0, deadline - clock_fn()))
            if wait_s <= 0:
                raise TimeoutError(f"global timeout exceeded after gh pr view failure: {last_error}")
            sleep_fn(wait_s)

    raise RuntimeError(f"gh pr view failed after {attempts} attempts: {last_error}")


def _check_source_key(item: dict[str, Any], kind: str, name: str) -> tuple[str, str, str]:
    """Scope deduplication by (kind, name, workflow_or_url_origin) so distinct apps never collide."""
    workflow = (item.get("workflowName") or "").strip().lower()
    if workflow:
        return (kind, name.lower(), f"wf:{workflow}")
    raw_url = (item.get("detailsUrl") or item.get("targetUrl") or item.get("url") or "").strip()
    if raw_url:
        parsed = urllib.parse.urlsplit(raw_url)
        host = (parsed.hostname or "").lower()
        # Keep GitHub Actions workflow/check suite prefix distinct from external apps
        if host:
            return (kind, name.lower(), f"host:{host}")
    return (kind, name.lower(), "")


def classify_checks(
    rollup: list[dict[str, Any]] | None,
    *,
    ignore_checks: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify checks, keeping only the latest attempt per (kind, name, source) for reruns."""
    ignored_lower = {name.strip().lower() for name in (ignore_checks or set()) if name.strip()}
    latest_by_key: dict[tuple[str, str, str], tuple[float, int, dict[str, Any]]] = {}

    for idx, item in enumerate(rollup or []):
        kind_raw = item.get("__typename")
        is_status = kind_raw == "StatusContext" or ("context" in item and "name" not in item)
        kind = "StatusContext" if is_status else "CheckRun"
        name = (item.get("context") if is_status else item.get("name")) or ("status" if is_status else "check")
        if name.lower() in ignored_lower:
            continue

        ts = max(
            parse_iso_timestamp(item.get("completedAt")),
            parse_iso_timestamp(item.get("startedAt")),
            parse_iso_timestamp(item.get("createdAt")),
        )
        key = _check_source_key(item, kind, name)
        prev = latest_by_key.get(key)
        # Keep newer timestamp; on tie/missing timestamp keep later list element
        if prev is None or (ts, idx) >= (prev[0], prev[1]):
            latest_by_key[key] = (ts, idx, item)

    passed: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for _, _, item in sorted(latest_by_key.values(), key=lambda x: x[1]):
        kind_raw = item.get("__typename")
        if kind_raw == "StatusContext" or ("context" in item and "name" not in item):
            name = item.get("context") or "status"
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


def probe_vercel_deployment(
    url: str,
    run: Runner,
    *,
    timeout: int = 15,
    vercel_bin: str | None = None,
) -> dict[str, Any] | None:
    """Inspect a Vercel deployment; requires exit code 0 and extracts both status and commit SHA if present."""
    binary = vercel_bin if vercel_bin is not None else shutil.which("vercel")
    if not binary:
        return None
    ref = extract_vercel_deployment_ref(url)
    if not ref:
        return None
    try:
        proc = run([binary, "inspect", ref], max(1, timeout))
    except subprocess.TimeoutExpired:
        return {"ref": ref, "status": "PROBE_TIMEOUT", "commitSha": None}
    if proc.returncode != 0:
        return {"ref": ref, "status": "PROBE_ERROR", "commitSha": None, "returncode": proc.returncode}
    output = strip_ansi(f"{proc.stdout}\n{proc.stderr}")
    status_m = re.search(
        r"^\s*status\s+(?:●\s*)?(Ready|Error|Canceled|Building|Queued|Initializing)\b",
        output,
        re.IGNORECASE | re.MULTILINE,
    )
    sha_m = VERCEL_SHA_RE.search(output)
    return {
        "ref": ref,
        "status": status_m.group(1).capitalize() if status_m else "UNKNOWN",
        "commitSha": sha_m.group(1).lower() if sha_m else None,
    }


def emit(payload: dict[str, Any], code: int) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


def wait_and_merge(
    pr: str,
    *,
    repo: str,
    expected_base: str,
    expected_head: str,
    strategy: str = "squash",
    timeout: int = 240,
    interval: int = 8,
    settle_grace: int = 0,
    stale_grace: int = 30,
    probe_vercel: str = "auto",
    allow_vercel_bypass: bool = False,
    require_checks: set[str] | None = None,
    ignore_checks: set[str] | None = None,
    dry_run: bool = False,
    run: Runner = default_runner,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    now_utc_fn: Callable[[], datetime.datetime] | None = None,
    vercel_bin: str | None = None,
    max_fetch_retries: int = 3,
) -> int:
    clean_repo = (repo or "").strip()
    clean_base = (expected_base or "").strip()
    clean_head = (expected_head or "").strip().lower()

    if not clean_repo or "/" not in clean_repo:
        return emit({"status": "ERROR", "detail": "--repo must be [host/]owner/repo"}, EXIT_ERROR)
    if not clean_base:
        return emit({"status": "ERROR", "detail": "--expected-base is required"}, EXIT_ERROR)
    if not FULL_SHA_RE.match(clean_head):
        return emit(
            {"status": "ERROR", "detail": "--expected-head must be a full 40-character commit SHA"},
            EXIT_ERROR,
        )

    required_lower = {c.strip().lower() for c in (require_checks or set()) if c.strip()}
    start = clock_fn()
    deadline = start + float(max(1, timeout))
    bypass_reason: str | None = None
    vercel_diagnostics: list[dict[str, Any]] = []
    ext_fields_flag = [True]
    snapshot: dict[str, Any] = {}

    while True:
        try:
            snapshot = fetch_pr(
                pr,
                clean_repo,
                run,
                deadline=deadline,
                clock_fn=clock_fn,
                sleep_fn=sleep_fn,
                retries=max_fetch_retries,
                use_extended_fields=ext_fields_flag,
            )
        except TimeoutError as exc:
            return emit(
                {
                    "status": "CHECKS_TIMEOUT",
                    "repository": clean_repo,
                    "pr": pr,
                    "detail": str(exc),
                    "elapsedSeconds": round(clock_fn() - start, 1),
                },
                EXIT_CHECKS_TIMEOUT,
            )

        state = (snapshot.get("state") or "").upper()
        pr_url = snapshot.get("url") or ""
        actual_base = (snapshot.get("baseRefName") or "").strip()
        actual_head = (snapshot.get("headRefOid") or "").strip().lower()

        # Identity checks run FIRST (even before MERGED / dry-run)
        if actual_base != clean_base:
            return emit(
                {
                    "status": "TARGET_MISMATCH",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "expectedBase": clean_base,
                    "actualBase": actual_base,
                    "url": pr_url,
                },
                EXIT_TARGET_MISMATCH,
            )

        if not FULL_SHA_RE.match(actual_head) or actual_head != clean_head:
            return emit(
                {
                    "status": "HEAD_CHANGED",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "expectedHeadOid": clean_head,
                    "actualHeadOid": actual_head,
                    "url": pr_url,
                    "detail": "PR headRefOid is missing or does not match verified --expected-head.",
                },
                EXIT_HEAD_CHANGED,
            )

        if state == "MERGED":
            return emit(
                {
                    "status": "MERGED",
                    "alreadyMerged": True,
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "headRefName": snapshot.get("headRefName"),
                    "headRefOid": actual_head,
                    "baseRefName": actual_base,
                    "mergeCommit": (snapshot.get("mergeCommit") or {}).get("oid"),
                    "mergedAt": snapshot.get("mergedAt"),
                },
                EXIT_MERGED,
            )

        if state == "CLOSED":
            return emit(
                {
                    "status": "CLOSED",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                },
                EXIT_CLOSED,
            )

        if snapshot.get("isDraft"):
            return emit(
                {
                    "status": "EXTERNAL_BLOCKER",
                    "reason": "pr_is_draft",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "detail": "PR is still a draft; mark it ready explicitly before merging.",
                },
                EXIT_EXTERNAL_BLOCKER,
            )

        mergeable = (snapshot.get("mergeable") or "").upper()
        merge_state = (snapshot.get("mergeStateStatus") or "").upper()
        review_decision = (snapshot.get("reviewDecision") or "").upper()
        in_queue = bool(snapshot.get("mergeQueueEntry"))
        auto_merge = bool(snapshot.get("autoMergeRequest"))

        if in_queue:
            return emit(
                {
                    "status": "QUEUED",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "mergeQueueEntry": snapshot.get("mergeQueueEntry"),
                },
                EXIT_MERGE_NOT_COMPLETED,
            )

        if mergeable == "CONFLICTING" or merge_state == "DIRTY":
            return emit(
                {
                    "status": "CONFLICT",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "baseRefName": actual_base,
                    "headRefName": snapshot.get("headRefName"),
                    "url": pr_url,
                },
                EXIT_CONFLICT,
            )

        if merge_state == "BEHIND":
            return emit(
                {
                    "status": "BEHIND",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "baseRefName": actual_base,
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
                    "repository": clean_repo,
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
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "url": pr_url,
                    "failedChecks": failed,
                },
                EXIT_CHECKS_FAILED,
            )

        elapsed = clock_fn() - start
        remaining = deadline - clock_fn()
        passed_names = {c["name"].lower() for c in passed}
        missing_required = sorted(required_lower - passed_names)

        if not pending and not missing_required:
            # Even if 1 fast check already passed, honor settle_grace when expected checks aren't explicitly pinned
            if not required_lower and settle_grace > 0 and elapsed < settle_grace and merge_state != "BLOCKED":
                wait_s = min(3.0, settle_grace - elapsed, max(0.0, remaining))
                if wait_s > 0:
                    sleep_fn(wait_s)
                    continue

            if mergeable == "UNKNOWN":
                if remaining > 0:
                    sleep_fn(min(3.0, remaining))
                if (deadline - clock_fn()) > 0:
                    continue
                return emit(
                    {
                        "status": "CHECKS_TIMEOUT",
                        "reason": "mergeable_unknown_timeout",
                        "repository": clean_repo,
                        "number": snapshot.get("number"),
                        "url": pr_url,
                        "elapsedSeconds": round(clock_fn() - start, 1),
                        "mergeable": mergeable,
                        "mergeStateStatus": merge_state,
                    },
                    EXIT_CHECKS_TIMEOUT,
                )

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

        # Optional Vercel diagnostic probe (fails fast on verified Error; only bypasses if explicitly opted-in + SHA matches)
        vercel_enabled = probe_vercel in {"auto", "on"}
        if (
            vercel_enabled
            and not missing_required
            and pending
            and all(is_vercel_status(item) for item in pending)
        ):
            now_utc = now_utc_fn() if now_utc_fn else datetime.datetime.now(datetime.timezone.utc)
            oldest_age = max(
                (parse_iso_age_seconds(item.get("startedAt"), now_utc) or 0.0 for item in pending),
                default=0.0,
            )
            if elapsed >= stale_grace or oldest_age >= 60.0:
                effective_bin = vercel_bin if vercel_bin is not None else shutil.which("vercel")
                if effective_bin and (deadline - clock_fn()) > 1.0:
                    probe_timeout = _remaining_timeout(deadline, clock_fn, cap=15)
                    probed = [
                        (item, probe_vercel_deployment(item.get("url") or "", run, timeout=probe_timeout, vercel_bin=effective_bin))
                        for item in pending
                    ]
                    vercel_diagnostics = [
                        {"check": item["name"], **(info or {"status": "UNAVAILABLE"})}
                        for item, info in probed
                    ]
                    failed_vercel = [
                        {**item, "vercelStatus": info["status"], "vercelCommitSha": info.get("commitSha")}
                        for item, info in probed
                        if info and info.get("status") in {"Error", "Canceled"}
                    ]
                    if failed_vercel:
                        return emit(
                            {
                                "status": "CHECKS_FAILED",
                                "repository": clean_repo,
                                "number": snapshot.get("number"),
                                "url": pr_url,
                                "failedChecks": failed_vercel,
                            },
                            EXIT_CHECKS_FAILED,
                        )
                    if (
                        allow_vercel_bypass
                        and mergeable == "MERGEABLE"
                        and merge_state != "BLOCKED"
                        and probed
                        and all(
                            info is not None
                            and info.get("status") == "Ready"
                            and info.get("commitSha") == clean_head
                            for _, info in probed
                        )
                    ):
                        bypass_reason = "vercel_ready_sha_verified_bypass"
                        break

        remaining = deadline - clock_fn()
        if remaining > 0:
            sleep_fn(min(float(interval), remaining))
            remaining = deadline - clock_fn()

        if remaining <= 0:
            payload: dict[str, Any] = {
                "status": "CHECKS_TIMEOUT",
                "repository": clean_repo,
                "number": snapshot.get("number"),
                "url": pr_url,
                "elapsedSeconds": round(clock_fn() - start, 1),
                "mergeable": mergeable,
                "mergeStateStatus": merge_state,
                "pendingChecks": pending,
                "missingRequiredChecks": missing_required,
                "passedCount": len(passed),
                "autoMergeEnabled": auto_merge,
            }
            if vercel_diagnostics:
                payload["vercelDiagnostics"] = vercel_diagnostics
            return emit(payload, EXIT_CHECKS_TIMEOUT)

    if dry_run:
        return emit(
            {
                "status": "READY_TO_MERGE",
                "repository": clean_repo,
                "number": snapshot.get("number"),
                "url": snapshot.get("url"),
                "baseRefName": clean_base,
                "headRefOid": clean_head,
                "bypassReason": bypass_reason,
                "vercelDiagnostics": vercel_diagnostics or None,
            },
            EXIT_MERGED,
        )

    if (deadline - clock_fn()) <= 0:
        return emit(
            {
                "status": "CHECKS_TIMEOUT",
                "reason": "deadline_exhausted_before_merge",
                "repository": clean_repo,
                "number": snapshot.get("number"),
                "url": snapshot.get("url"),
                "elapsedSeconds": round(clock_fn() - start, 1),
            },
            EXIT_CHECKS_TIMEOUT,
        )

    merge_timeout = _remaining_timeout(deadline, clock_fn, cap=30)
    merge_cmd = [
        "gh", "pr", "merge", str(pr),
        "--repo", clean_repo,
        f"--{strategy}",
        "--match-head-commit", clean_head,
    ]
    try:
        merge_proc = run(merge_cmd, merge_timeout)
    except subprocess.TimeoutExpired:
        return emit(
            {
                "status": "MERGE_NOT_COMPLETED",
                "repository": clean_repo,
                "number": snapshot.get("number"),
                "detail": "gh pr merge timed out; inspect remote PR state before retrying",
                "url": snapshot.get("url"),
            },
            EXIT_MERGE_NOT_COMPLETED,
        )

    if merge_proc.returncode != 0:
        detail = (merge_proc.stderr or merge_proc.stdout).strip()
        lowered = detail.lower()
        if any(tok in lowered for tok in ("head branch was modified", "match-head-commit", "does not match")):
            return emit(
                {
                    "status": "HEAD_CHANGED",
                    "repository": clean_repo,
                    "number": snapshot.get("number"),
                    "expectedHeadOid": clean_head,
                    "detail": detail,
                    "url": snapshot.get("url"),
                },
                EXIT_HEAD_CHANGED,
            )
        if any(tok in lowered for tok in ("out-of-date", "out of date", "behind", "base branch was modified")):
            return emit(
                {
                    "status": "BEHIND",
                    "repository": clean_repo,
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
                    "repository": clean_repo,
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
                "repository": clean_repo,
                "number": snapshot.get("number"),
                "detail": detail,
                "url": snapshot.get("url"),
            },
            EXIT_MERGE_NOT_COMPLETED,
        )

    # Verify terminal state within the SAME shared global deadline (capped at 30s)
    verify_deadline = min(deadline, clock_fn() + 30.0)
    verified = snapshot
    while True:
        try:
            verified = fetch_pr(
                pr,
                clean_repo,
                run,
                deadline=verify_deadline,
                clock_fn=clock_fn,
                sleep_fn=sleep_fn,
                retries=max_fetch_retries,
                use_extended_fields=ext_fields_flag,
            )
        except TimeoutError:
            break

        v_state = (verified.get("state") or "").upper()
        if v_state == "MERGED":
            return emit(
                {
                    "status": "MERGED",
                    "repository": clean_repo,
                    "number": verified.get("number"),
                    "url": verified.get("url"),
                    "headRefName": verified.get("headRefName"),
                    "headRefOid": verified.get("headRefOid"),
                    "baseRefName": verified.get("baseRefName"),
                    "mergeCommit": (verified.get("mergeCommit") or {}).get("oid"),
                    "mergedAt": verified.get("mergedAt"),
                    "bypassReason": bypass_reason,
                },
                EXIT_MERGED,
            )

        if verified.get("mergeQueueEntry"):
            return emit(
                {
                    "status": "QUEUED",
                    "repository": clean_repo,
                    "number": verified.get("number"),
                    "state": v_state,
                    "url": verified.get("url"),
                    "mergeQueueEntry": verified.get("mergeQueueEntry"),
                },
                EXIT_MERGE_NOT_COMPLETED,
            )

        if verified.get("autoMergeRequest"):
            return emit(
                {
                    "status": "AUTO_MERGE_ENABLED",
                    "repository": clean_repo,
                    "number": verified.get("number"),
                    "state": v_state,
                    "url": verified.get("url"),
                    "autoMergeRequest": verified.get("autoMergeRequest"),
                },
                EXIT_MERGE_NOT_COMPLETED,
            )

        rem = verify_deadline - clock_fn()
        if rem <= 0:
            break
        sleep_fn(min(2.0, rem))

    return emit(
        {
            "status": "MERGE_NOT_COMPLETED",
            "repository": clean_repo,
            "number": verified.get("number"),
            "state": verified.get("state"),
            "url": verified.get("url"),
            "detail": "gh pr merge returned 0 but PR state is not MERGED within deadline",
        },
        EXIT_MERGE_NOT_COMPLETED,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Identity-locked, globally-deadlined GitHub PR waiter and merger (no branch deletion or local checkout)."
    )
    parser.add_argument("pr", help="PR number or URL")
    parser.add_argument("--workspace", default=".", help="Workspace directory (used only for workflow detection & cwd)")
    parser.add_argument("--repo", required=True, help="Required host-qualified repository ([host/]owner/repo)")
    parser.add_argument("--expected-base", required=True, help="Required expected PR base branch name")
    parser.add_argument("--expected-head", required=True, help="Required verified full 40-char PR head commit SHA")
    parser.add_argument("--strategy", choices=("squash", "merge", "rebase"), default="squash", help="Merge strategy (default: squash)")
    parser.add_argument("--timeout", type=int, default=240, help="Global hard deadline in seconds across all retries/polls/merge (default: 240)")
    parser.add_argument("--interval", type=int, default=8, help="Polling interval in seconds (default: 8)")
    parser.add_argument(
        "--settle-grace",
        type=int,
        default=None,
        help="Seconds to wait for late-registering CI checks when --require-check is not set (default: 10 if .github/workflows exists, else 0)",
    )
    parser.add_argument("--stale-grace", type=int, default=30, help="Seconds before running optional Vercel diagnostic probe (default: 30)")
    parser.add_argument("--probe-vercel", choices=("auto", "on", "off"), default="auto", help="Optional Vercel CLI diagnostic probe (default: auto)")
    parser.add_argument(
        "--allow-vercel-bypass",
        action="store_true",
        help="Explicit opt-in: allow bypassing stale Vercel PENDING status ONLY when vercel inspect reports Ready AND commit SHA matches --expected-head",
    )
    parser.add_argument("--require-check", action="append", default=[], help="Expected check name that must appear and pass (repeatable)")
    parser.add_argument("--ignore-check", action="append", default=[], help="Non-required check name to ignore (repeatable; explicit authorization only)")
    parser.add_argument("--dry-run", action="store_true", help="Strict read-only readiness check (executes zero write commands)")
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
            expected_base=args.expected_base,
            expected_head=args.expected_head,
            strategy=args.strategy,
            timeout=args.timeout,
            interval=args.interval,
            settle_grace=settle_grace,
            stale_grace=args.stale_grace,
            probe_vercel=args.probe_vercel,
            allow_vercel_bypass=args.allow_vercel_bypass,
            require_checks=set(args.require_check),
            ignore_checks=set(args.ignore_check),
            dry_run=args.dry_run,
            run=runner,
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "ERROR", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
