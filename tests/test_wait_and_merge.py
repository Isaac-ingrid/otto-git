from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "wait_and_merge.py"
SPEC = importlib.util.spec_from_file_location("otto_wait_and_merge", SCRIPT_PATH)
assert SPEC and SPEC.loader
wm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wm)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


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
    mergeable: str = "MERGEABLE",
    merge_state: str = "CLEAN",
    review_decision: str = "",
    rollup: list | None = None,
    head_oid: str = "c8cd904abc1234",
    merge_oid: str | None = None,
) -> dict:
    return {
        "number": 15,
        "state": state,
        "url": "https://github.com/Isaac-ingrid/demo-repo/pull/15",
        "isDraft": False,
        "headRefName": "feat/demo-change",
        "headRefOid": head_oid,
        "headRepositoryOwner": {"login": "Isaac-ingrid"},
        "baseRefName": "main",
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "reviewDecision": review_decision,
        "statusCheckRollup": rollup if rollup is not None else [],
        "mergedAt": "2026-12-03T12:05:00Z" if state == "MERGED" else None,
        "mergeCommit": {"oid": merge_oid or "1b7e9ff1234567"} if state == "MERGED" else None,
    }


class WaitAndMergeUnitTests(unittest.TestCase):
    def run_flow(self, runner, clock: FakeClock, **kwargs) -> tuple[int, dict]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = wm.wait_and_merge(
                pr="15",
                repo="Isaac-ingrid/demo-repo",
                run=runner,
                sleep_fn=clock.sleep,
                clock_fn=clock.monotonic,
                now_utc_fn=clock.now_utc,
                **kwargs,
            )
        return code, json.loads(buf.getvalue())

    def test_clean_pr_merges_with_match_head_commit_and_deletes_remote_branch(self) -> None:
        clock = FakeClock()
        calls: list[list[str]] = []
        merged = False

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="MERGED", merge_oid="1b7e9ff1234567") if merged else make_pr()
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "Merged", "")
            if cmd[:3] == ["gh", "api", "-X"] and "DELETE" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertEqual(out["status"], "MERGED")
        self.assertTrue(out["remoteBranchDeleted"])
        self.assertEqual(out["remoteBranchDeleteNote"], "deleted")
        merge_calls = [c for c in calls if c[:3] == ["gh", "pr", "merge"]]
        self.assertEqual(len(merge_calls), 1)
        self.assertIn("--match-head-commit", merge_calls[0])
        self.assertIn("c8cd904abc1234", merge_calls[0])

    def test_settle_grace_prevents_premature_merge_before_ci_starts(self) -> None:
        clock = FakeClock()
        polls = 0
        merged = False

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal polls, merged
            if cmd[:3] == ["gh", "pr", "view"]:
                polls += 1
                if merged:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(state="MERGED")), "")
                if polls <= 2:
                    # CI has not registered checks yet
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=[])), "")
                if polls == 3:
                    rollup = [{"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS", "conclusion": ""}]
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=rollup)), "")
                rollup = [{"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}]
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(rollup=rollup)), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["gh", "api", "-X"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock, settle_grace=10, interval=5)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertGreaterEqual(polls, 5)
        self.assertGreater(clock.now, 0.0)

    def test_settle_grace_proceeds_when_no_ci_triggers(self) -> None:
        clock = FakeClock()
        merged = False

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="MERGED") if merged else make_pr(rollup=[])
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["gh", "api", "-X"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock, settle_grace=10)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertGreaterEqual(clock.now, 10.0)

    def test_head_changed_during_wait_aborts_merge(self) -> None:
        clock = FakeClock()
        polls = 0

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal polls
            if cmd[:3] == ["gh", "pr", "view"]:
                polls += 1
                rollup = [{"__typename": "CheckRun", "name": "ci", "status": "IN_PROGRESS", "conclusion": ""}]
                oid = "aaaa1111bbbb" if polls == 1 else "cccc2222dddd"
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(head_oid=oid, rollup=rollup)), "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock, interval=5)
        self.assertEqual(code, wm.EXIT_HEAD_CHANGED)
        self.assertEqual(out["status"], "HEAD_CHANGED")
        self.assertEqual(out["expectedHeadOid"], "aaaa1111bbbb")
        self.assertEqual(out["actualHeadOid"], "cccc2222dddd")

    def test_merge_error_distinguishes_behind_and_head_changed(self) -> None:
        clock = FakeClock()

        def behind_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr()), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 1, "", "Base branch was modified; branch is out-of-date")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(behind_runner, clock)
        self.assertEqual(code, wm.EXIT_BEHIND)
        self.assertEqual(out["status"], "BEHIND")

        def head_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr()), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 1, "", "Head branch was modified. Review and try the merge again.")
            raise AssertionError(f"unexpected command: {cmd}")

        code2, out2 = self.run_flow(head_runner, FakeClock())
        self.assertEqual(code2, wm.EXIT_HEAD_CHANGED)
        self.assertEqual(out2["status"], "HEAD_CHANGED")

    def test_transient_fetch_error_retries_and_auto_delete_422_tolerated(self) -> None:
        clock = FakeClock()
        attempts = 0
        merged = False

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal attempts, merged
            if cmd[:3] == ["gh", "pr", "view"]:
                attempts += 1
                if attempts == 1:
                    return subprocess.CompletedProcess(cmd, 1, "", "HTTP 502: Bad Gateway")
                data = make_pr(state="MERGED") if merged else make_pr()
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["gh", "api", "-X"] and "DELETE" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "gh: Reference does not exist (HTTP 422)")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock)
        self.assertEqual(code, wm.EXIT_MERGED)
        self.assertTrue(out["remoteBranchDeleted"])
        self.assertEqual(out["remoteBranchDeleteNote"], "already_deleted")

    def test_optional_vercel_probe_respects_off_and_auto_modes(self) -> None:
        rollup = [
            {
                "__typename": "StatusContext",
                "context": "Vercel",
                "state": "PENDING",
                "startedAt": "2026-12-03T10:00:00Z",
                "targetUrl": "https://vercel.com/team/app/yGUT2c871dAJdkB2pDEp1fJ22Mnd",
            }
        ]

        # probe_vercel="off" -> never invokes vercel CLI, hits hard timeout
        def off_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            raise AssertionError(f"unexpected command when probe_vercel=off: {cmd}")

        code_off, out_off = self.run_flow(
            off_runner, FakeClock(), probe_vercel="off", timeout=15, interval=5, vercel_bin="/usr/bin/vercel"
        )
        self.assertEqual(code_off, wm.EXIT_CHECKS_TIMEOUT)
        self.assertEqual(out_off["status"], "CHECKS_TIMEOUT")

        # probe_vercel="auto" with Ready -> bypasses stale webhook
        merged = False

        def ready_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            nonlocal merged
            if cmd[:3] == ["gh", "pr", "view"]:
                data = make_pr(state="MERGED") if merged else make_pr(merge_state="UNSTABLE", rollup=rollup)
                return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "  status\t● Ready\n", "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                merged = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["gh", "api", "-X"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_on, out_on = self.run_flow(ready_runner, FakeClock(), probe_vercel="auto", vercel_bin="/usr/bin/vercel")
        self.assertEqual(code_on, wm.EXIT_MERGED)
        self.assertEqual(out_on["bypassReason"], "vercel_ready_webhook_stale")

        # probe_vercel="auto" with Error -> fails fast
        def err_runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(merge_state="UNSTABLE", rollup=rollup)), "")
            if cmd[:2] == ["/usr/bin/vercel", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "  status\t● Error\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code_err, out_err = self.run_flow(err_runner, FakeClock(), probe_vercel="auto", vercel_bin="/usr/bin/vercel")
        self.assertEqual(code_err, wm.EXIT_CHECKS_FAILED)
        self.assertEqual(out_err["failedChecks"][0]["vercelStatus"], "Error")

    def test_refuses_false_positive_when_merge_command_leaves_pr_open(self) -> None:
        clock = FakeClock()

        def runner(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(make_pr(state="OPEN")), "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, "Auto-merge enabled", "")
            raise AssertionError(f"unexpected command: {cmd}")

        code, out = self.run_flow(runner, clock)
        self.assertEqual(code, wm.EXIT_MERGE_NOT_COMPLETED)
        self.assertEqual(out["status"], "MERGE_NOT_COMPLETED")


class LocalSyncRealGitTests(unittest.TestCase):
    def _setup_origin_and_clone(self, root: Path) -> tuple[Path, Path]:
        bare = root / "origin.git"
        local = root / "local"
        bare.mkdir()
        _git(bare, "init", "--bare", "-b", "main")
        _git(root, "clone", str(bare), str(local))
        _git(local, "config", "user.email", "dev@example.com")
        _git(local, "config", "user.name", "Dev")
        _git(local, "config", "commit.gpgsign", "false")
        (local / "app.txt").write_text("v1\n", encoding="utf-8")
        _git(local, "add", ".")
        _git(local, "commit", "-m", "chore: init")
        _git(local, "push", "-u", "origin", "main")
        return bare, local

    def test_sync_local_fast_forwards_and_safely_cleans_verified_squash_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare, local = self._setup_origin_and_clone(root)

            # Create feature branch with 2 commits
            _git(local, "checkout", "-b", "feat/squash-me")
            (local / "app.txt").write_text("v2\n", encoding="utf-8")
            _git(local, "add", ".")
            _git(local, "commit", "-m", "feat: step 1")
            (local / "app.txt").write_text("v3\n", encoding="utf-8")
            _git(local, "add", ".")
            _git(local, "commit", "-m", "feat: step 2")
            head_oid = _git(local, "rev-parse", "HEAD").stdout.strip()

            # Simulate remote GitHub squash merge into origin/main from a separate clone
            other = root / "other"
            _git(root, "clone", str(bare), str(other))
            _git(other, "config", "user.email", "gh@example.com")
            _git(other, "config", "user.name", "GitHub")
            _git(other, "config", "commit.gpgsign", "false")
            (other / "app.txt").write_text("v3\n", encoding="utf-8")
            _git(other, "add", ".")
            _git(other, "commit", "-m", "feat: squashed (#15)")
            _git(other, "push", "origin", "main")

            verified_pr = {
                "state": "MERGED",
                "baseRefName": "main",
                "headRefName": "feat/squash-me",
                "headRefOid": head_oid,
            }
            res = wm.sync_local_after_merge(verified_pr, wm.make_runner(local))
            self.assertEqual(res["baseSync"], "fast_forwarded")
            self.assertEqual(res["localBranchCleanup"], "deleted_verified_squash")
            self.assertEqual(_git(local, "branch", "--show-current").stdout.strip(), "main")
            self.assertEqual((local / "app.txt").read_text(encoding="utf-8"), "v3\n")

    def test_sync_local_preserves_unpushed_commits_and_diverged_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare, local = self._setup_origin_and_clone(root)

            # Make local main diverge with a local-only commit
            (local / "local-only.txt").write_text("keep me\n", encoding="utf-8")
            _git(local, "add", ".")
            _git(local, "commit", "-m", "chore: local main commit")

            # Feature branch has an extra local commit NOT matching merged head_oid
            _git(local, "checkout", "-b", "feat/extra-local", "origin/main")
            (local / "f.txt").write_text("pushed\n", encoding="utf-8")
            _git(local, "add", ".")
            _git(local, "commit", "-m", "feat: pushed")
            merged_oid = _git(local, "rev-parse", "HEAD").stdout.strip()
            (local / "f.txt").write_text("extra unpushed\n", encoding="utf-8")
            _git(local, "add", ".")
            _git(local, "commit", "-m", "feat: unpushed")

            # Push a commit to origin/main from another clone
            other = root / "other"
            _git(root, "clone", str(bare), str(other))
            _git(other, "config", "user.email", "gh@example.com")
            _git(other, "config", "user.name", "GitHub")
            _git(other, "config", "commit.gpgsign", "false")
            (other / "remote.txt").write_text("remote\n", encoding="utf-8")
            _git(other, "add", ".")
            _git(other, "commit", "-m", "feat: merged (#16)")
            _git(other, "push", "origin", "main")

            verified_pr = {
                "state": "MERGED",
                "baseRefName": "main",
                "headRefName": "feat/extra-local",
                "headRefOid": merged_oid,
            }
            res = wm.sync_local_after_merge(verified_pr, wm.make_runner(local))
            self.assertEqual(res["baseSync"], "diverged_preserved")
            self.assertEqual(res["localBranchCleanup"], "preserved_local_differs_from_merged_head")
            self.assertTrue((local / "local-only.txt").exists())
            # Feature branch must still exist because of unpushed commit
            chk = _git(local, "show-ref", "--verify", "refs/heads/feat/extra-local", check=False)
            self.assertEqual(chk.returncode, 0)

    def test_sync_local_handles_secondary_worktree_without_failing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, local = self._setup_origin_and_clone(root)
            wt = root / "wt-sec"
            _git(local, "worktree", "add", "-b", "feat/in-wt", str(wt), "origin/main")
            try:
                head_oid = _git(wt, "rev-parse", "HEAD").stdout.strip()
                verified_pr = {
                    "state": "MERGED",
                    "baseRefName": "main",
                    "headRefName": "feat/in-wt",
                    "headRefOid": head_oid,
                }
                res = wm.sync_local_after_merge(verified_pr, wm.make_runner(wt))
                self.assertEqual(res["baseSync"], "detached_worktree_synced")
                self.assertIn(res["localBranchCleanup"], {"deleted_merged", "deleted_verified_squash"})
            finally:
                _git(local, "worktree", "remove", "--force", str(wt), check=False)


if __name__ == "__main__":
    unittest.main()
