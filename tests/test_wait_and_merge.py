from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import subprocess
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "wait_and_merge.py"
SPEC = importlib.util.spec_from_file_location("otto_wait_and_merge", SCRIPT_PATH)
assert SPEC and SPEC.loader
wm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wm)

SHA_A = "a" * 40
SHA_B = "b" * 40
MERGE_SHA = "c" * 40


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.utc = datetime.datetime(2026, 12, 3, 12, 0, 0, tzinfo=datetime.timezone.utc)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.utc += datetime.timedelta(seconds=seconds)

    def now_utc(self) -> datetime.datetime:
        return self.utc


def make_pr(
    *,
    state: str = "OPEN",
    is_draft: bool = False,
    base_ref: str = "main",
    head_oid: str = SHA_A,
    mergeable: str = "MERGEABLE",
    merge_state: str = "CLEAN",
    review_decision: str = "",
    rollup: list | None = None,
    merge_oid: str | None = None,
    merge_queue_entry: dict | None = None,
    auto_merge_request: dict | None = None,
) -> dict:
    return {
        "number": 15,
        "state": state,
        "url": "https://github.com/Isaac-ingrid/demo-repo/pull/15",
        "isDraft": is_draft,
        "headRefName": "feat/demo-change",
        "headRefOid": head_oid,
        "baseRefName": base_ref,
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "reviewDecision": review_decision,
        "statusCheckRollup": rollup if rollup is not None else [],
        "mergedAt": "2026-12-03T12:05:00Z" if state == "MERGED" else None,
        "mergeCommit": {"oid": merge_oid or MERGE_SHA} if state == "MERGED" else None,
        "mergeQueueEntry": merge_queue_entry,
        "autoMergeRequest": auto_merge_request,
    }


class WaitAndMergeV11Tests(unittest.TestCase):
    def run_flow(self, runner, clock: FakeClock, **kwargs) -> tuple[int, dict]:
        defaults = {
            "pr": "15",
            "repo": "github.com/Isaac-ingrid/demo-repo",
            "expected_base": "main",
            "expected_head": SHA_A,
            "run": runner,
            "sleep_fn": clock.sleep,
            "clock_fn": clock.monotonic,
            "now_utc_fn": clock.now_utc,
        }
        defaults.update(kwargs)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = wm.wait_and_merge(**defaults)
        return code, json.loads(buf.getvalue())

    def test_identity_locks_reject_short_sha_head_drift_missing_head_and_base_mismatch(self) -> None:
        calls: list[list[str]] = []

        def no_write_runner(data: dict):
            def _r(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd[:3] == ["gh", "pr", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
                raise AssertionError(f"unexpected write command: {cmd}")
            return _r

        # Short SHA rejected before invoking gh
        code_short, out_short = self.run_flow(no_write_runner(make_pr()), FakeClock(), expected_head="abcdef12")
        self.assertEqual(code_short, wm.EXIT_ERROR)
        self.assertEqual(calls, [])

        # First poll sees different head SHA -> EXIT_HEAD_CHANGED, zero writes
        code_drift, out_drift = self.run_flow(no_write_runner(make_pr(head_oid=SHA_B)), FakeClock())
        self.assertEqual(code_drift, wm.EXIT_HEAD_CHANGED)
        self.assertEqual(out_drift["actualHeadOid"], SHA_B)

        # Missing headRefOid -> EXIT_HEAD_CHANGED, zero writes
        code_missing, _ = self.run_flow(no_write_runner(make_pr(head_oid="")), FakeClock())
        self.assertEqual(code_missing, wm.EXIT_HEAD_CHANGED)

        # Base branch drifted -> EXIT_TARGET_MISMATCH, zero writes
        code_base, out_base = self.run_flow(no_write_runner(make_pr(base_ref="develop")), FakeClock())
        self.assertEqual(code_base, wm.EXIT_TARGET_MISMATCH)
        self.assertEqual(out_base["actualBase"], "develop")

        # Host-qualified GHES repo passed verbatim
        calls.clear()
        self.run_flow(no_write_runner(make_pr()), FakeClock(), repo="ghe.corp.internal/team/app", dry_run=True)
        self.assertIn("ghe.corp.internal/team/app", calls[0])

    def test_dry_run_already_merged_and_draft_perform_zero_writes(self) -> None:
        calls: list[list[str]] = []

        def strict_read_only(data: dict):
            def _r(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd[:3] == ["gh", "pr", "view"]:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
                raise AssertionError(f"write command forbidden: {cmd}")
            return _r

        # dry-run on open PR -> READY_TO_MERGE, zero writes
        code_dry, out_dry = self.run_flow(strict_read_only(make_pr()), FakeClock(), dry_run=True)
        self.assertEqual(code_dry, wm.EXIT_MERGED)
        self.assertEqual(out_dry["status"], "READY_TO_MERGE")

        # Already MERGED PR with matching SHA -> MERGED, zero DELETE / git calls
        code_merged, out_merged = self.run_flow(strict_read_only(make_pr(state="MERGED")), FakeClock(), dry_run=True)
        self.assertEqual(code_merged, wm.EXIT_MERGED)
        self.assertTrue(out_merged["alreadyMerged"])

        # Already MERGED PR with mismatched SHA -> EXIT_HEAD_CHANGED, zero writes
        code_bad, _ = self.run_flow(strict_read_only(make_pr(state="MERGED", head_oid=SHA_B)), FakeClock())
        self.assertEqual(code_bad, wm.EXIT_HEAD_CHANGED)

        # Draft PR -> EXTERNAL_BLOCKER, never calls gh pr ready
        code_draft, out_draft = self.run_flow(strict_read_only(make_pr(is_draft=True)), FakeClock())
        self.assertEqual(code_draft, wm.EXIT_EXTERNAL_BLOCKER)
        self.assertEqual(out_draft["reason"], "pr_is_draft")

    def test_clean_merge_locks_full_sha_and_executes_no_branch_deletion(self) -> None:
        clock = FakeClock()
        calls: list[list[str]] = []
        merged = False

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="MERGED") if merged else make_pr()
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "Merged", "")
            raise AssertionError(f"unexpected command (no branch delete/git sync allowed): {cmd}")

        code, out = self.run_flow(runner, clock)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertEqual(out["status"], "MERGED")
        merge_cmds = [c for c in calls if c[:3] == ["gh", "pr", "merge"]]
        self.assertEqual(len(merge_cmds), 1)
        self.assertIn("--match-head-commit", merge_cmds[0])
        self.assertIn(SHA_A, merge_cmds[0])

    def test_ci_fast_check_settle_grace_require_check_rerun_and_unknown_timeout(self) -> None:
        # 1. Fast check passes at t=0, slow check registers at t=6 and passes at t=12 -> waits through settle_grace
        clock = FakeClock()
        merged = False

        def settle_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            if cmd[:3] == ["gh", "pr", "view"]:
                if merged:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(state="MERGED")), "")
                if clock.now < 6:
                    rollup = [{"__typename": "CheckRun", "name": "fast-lint", "status": "COMPLETED", "conclusion": "SUCCESS"}]
                elif clock.now < 12:
                    rollup = [
                        {"__typename": "CheckRun", "name": "fast-lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
                        {"__typename": "CheckRun", "name": "slow-test", "status": "IN_PROGRESS", "conclusion": ""},
                    ]
                else:
                    rollup = [
                        {"__typename": "CheckRun", "name": "fast-lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
                        {"__typename": "CheckRun", "name": "slow-test", "status": "COMPLETED", "conclusion": "SUCCESS"},
                    ]
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=rollup)), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, _ = self.run_flow(settle_runner, clock, settle_grace=10, interval=6)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertGreaterEqual(clock.now, 12.0)

        # 2. --require-check missing hits timeout cleanly
        def missing_req_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            rollup = [{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"}]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=rollup)), "")

        code_req, out_req = self.run_flow(
            missing_req_runner, FakeClock(), require_checks={"unit-tests"}, timeout=10, interval=5
        )
        self.assertEqual(code_req, wm.EXIT_CHECKS_TIMEOUT)
        self.assertEqual(out_req["missingRequiredChecks"], ["unit-tests"])

        # 3. Old failed attempt + newer successful rerun of same check -> passes!
        rerun_rollup = [
            {
                "__typename": "CheckRun",
                "name": "unit-tests",
                "workflowName": "CI",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "startedAt": "2026-12-03T11:50:00Z",
                "completedAt": "2026-12-03T11:52:00Z",
            },
            {
                "__typename": "CheckRun",
                "name": "unit-tests",
                "workflowName": "CI",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
                "startedAt": "2026-12-03T11:55:00Z",
                "completedAt": "2026-12-03T11:57:00Z",
            },
        ]
        code_rerun, out_rerun = self.run_flow(
            lambda cmd, timeout=30: subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=rerun_rollup)), ""),
            FakeClock(),
            dry_run=True,
        )
        self.assertEqual(code_rerun, wm.EXIT_MERGED)
        self.assertEqual(out_rerun["status"], "READY_TO_MERGE")

        # 4. mergeable == UNKNOWN reaching deadline MUST timeout (never break into merge!)
        def unknown_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(mergeable="UNKNOWN")), "")
            raise AssertionError(f"must never call merge when UNKNOWN timed out: {cmd}")

        code_unk, out_unk = self.run_flow(unknown_runner, FakeClock(), timeout=6, interval=3)
        self.assertEqual(code_unk, wm.EXIT_CHECKS_TIMEOUT)
        self.assertEqual(out_unk["reason"], "mergeable_unknown_timeout")

    def test_merge_queue_and_auto_merge_and_shared_deadline(self) -> None:
        # Merge queue -> status QUEUED (exit 8)
        enqueued = False

        def queue_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal enqueued
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="OPEN", merge_queue_entry={"position": 1}) if enqueued else make_pr()
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                enqueued = True
                return subprocess.CompletedProcess(cmd, 0, "Added to merge queue", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_q, out_q = self.run_flow(queue_runner, FakeClock())
        self.assertEqual(code_q, wm.EXIT_MERGE_NOT_COMPLETED)
        self.assertEqual(out_q["status"], "QUEUED")

        # Auto-merge enabled -> status AUTO_MERGE_ENABLED (exit 8)
        auto_set = False

        def auto_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal auto_set
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="OPEN", auto_merge_request={"mergeMethod": "SQUASH"}) if auto_set else make_pr()
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                auto_set = True
                return subprocess.CompletedProcess(cmd, 0, "Auto-merge enabled", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_a, out_a = self.run_flow(auto_runner, FakeClock())
        self.assertEqual(code_a, wm.EXIT_MERGE_NOT_COMPLETED)
        self.assertEqual(out_a["status"], "AUTO_MERGE_ENABLED")

        # Shared global deadline across fetch retries never exceeds timeout
        clock = FakeClock()

        def flaky_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 502 Bad Gateway")

        code_t, out_t = self.run_flow(flaky_runner, clock, timeout=3, max_fetch_retries=5)
        self.assertEqual(code_t, wm.EXIT_CHECKS_TIMEOUT)
        self.assertLessEqual(clock.now, 3.0)

    def test_optional_vercel_diagnostic_only_by_default_and_sha_verified_bypass(self) -> None:
        rollup = [
            {
                "__typename": "StatusContext",
                "context": "Vercel",
                "state": "PENDING",
                "startedAt": "2026-12-03T10:00:00Z",
                "targetUrl": "https://vercel.com/team/app/yGUT2c871dAJdkB2pDEp1fJ22Mnd",
            }
        ]

        # 1. Default (allow_vercel_bypass=False): Ready emits vercelDiagnostics, does NOT bypass pending
        def diag_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, f"  status\t● Ready\n  commit\t{SHA_A}\n", "")
            raise AssertionError(f"must not merge without --allow-vercel-bypass: {cmd}")

        code_d, out_d = self.run_flow(
            diag_runner, FakeClock(), probe_vercel="auto", timeout=10, interval=5, vercel_bin="/usr/bin/vercel"
        )
        self.assertEqual(code_d, wm.EXIT_CHECKS_TIMEOUT)
        self.assertEqual(out_d["vercelDiagnostics"][0]["status"], "Ready")

        # 2. allow_vercel_bypass=True with MISMATCHED SHA refuses bypass
        def mismatch_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, f"  status\t● Ready\n  commit\t{SHA_B}\n", "")
            raise AssertionError(f"must not bypass on mismatched SHA: {cmd}")

        code_m, _ = self.run_flow(
            mismatch_runner, FakeClock(), allow_vercel_bypass=True, timeout=10, interval=5, vercel_bin="/usr/bin/vercel"
        )
        self.assertEqual(code_m, wm.EXIT_CHECKS_TIMEOUT)

        # 3. allow_vercel_bypass=True with non-zero vercel CLI exit code refuses bypass
        def bad_rc_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 1, f"  status\t● Ready\n  commit\t{SHA_A}\n", "auth error")
            raise AssertionError(f"must not bypass on non-zero returncode: {cmd}")

        code_rc, out_rc = self.run_flow(
            bad_rc_runner, FakeClock(), allow_vercel_bypass=True, timeout=10, interval=5, vercel_bin="/usr/bin/vercel"
        )
        self.assertEqual(code_rc, wm.EXIT_CHECKS_TIMEOUT)
        self.assertEqual(out_rc["vercelDiagnostics"][0]["status"], "PROBE_ERROR")

        # 4. allow_vercel_bypass=True with rc=0 + Ready + EXACT matching SHA -> bypasses and merges
        merged = False

        def verified_bypass_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="MERGED") if merged else make_pr(merge_state="UNSTABLE", rollup=rollup)
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, f"  status\t● Ready\n  commit\t{SHA_A}\n", "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_ok, out_ok = self.run_flow(
            verified_bypass_runner, FakeClock(), allow_vercel_bypass=True, vercel_bin="/usr/bin/vercel"
        )
        self.assertEqual(code_ok, wm.EXIT_MERGED)
        self.assertEqual(out_ok["bypassReason"], "vercel_ready_sha_verified_bypass")

        # 5. Verified Vercel Error fails fast even without allow_vercel_bypass
        def err_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, f"  status\t● Error\n  commit\t{SHA_A}\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_e, out_e = self.run_flow(err_runner, FakeClock(), vercel_bin="/usr/bin/vercel")
        self.assertEqual(code_e, wm.EXIT_CHECKS_FAILED)
        self.assertEqual(out_e["failedChecks"][0]["vercelStatus"], "Error")


if __name__ == "__main__":
    unittest.main()
