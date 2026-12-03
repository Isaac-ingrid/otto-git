from __future__ import annotations

import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "git_preflight.py"
SPEC = importlib.util.spec_from_file_location("otto_git_preflight", SCRIPT_PATH)
assert SPEC and SPEC.loader
gp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gp)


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


def _init_repo(root: Path, *, remote_url: str = "git@github.com:Isaac-ingrid/demo-repo.git") -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "config", "core.autocrlf", "false")
    if remote_url:
        _git(root, "remote", "add", "origin", remote_url)


class GitPreflightTests(unittest.TestCase):
    def test_clean_low_risk_github_repo_is_auto_ship_eligible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            (root / "src" / "app.py").write_text("def hello():\n    return 'hello'\n", encoding="utf-8")
            with mock.patch.object(gp.shutil, "which", side_effect=lambda name: "/usr/bin/gh" if name == "gh" else None):
                report = gp.collect_preflight(root)

            self.assertEqual(report["status"], "OK")
            self.assertEqual(report["remote"]["platform"], "github")
            self.assertTrue(report["profile"]["has_ci_workflows"])
            self.assertEqual(report["risk"]["ship_recommendation"], "AUTO_SHIP_ELIGIBLE")
            self.assertFalse(report["risk"]["recommend_code_review"])

    def test_multi_platform_remote_detection_and_pr_urls(self) -> None:
        cases = [
            (
                "git@github.com:Isaac-ingrid/otto-git.git",
                "github",
                "Isaac-ingrid/otto-git",
                "https://github.com/Isaac-ingrid/otto-git/compare/main...feat%2Fnew?expand=1",
            ),
            (
                "https://gitlab.corp.internal/team/service.git",
                "gitlab",
                "team/service",
                "https://gitlab.corp.internal/team/service/-/merge_requests/new?merge_request[source_branch]=feat%2Fnew&merge_request[target_branch]=main",
            ),
            (
                "git@gitee.com:otto/demo.git",
                "gitee",
                "otto/demo",
                "https://gitee.com/otto/demo/pull/new/feat%2Fnew...main",
            ),
            (
                "https://git.internal.local/org/app.git",
                "generic",
                "org/app",
                "https://git.internal.local/org/app",
            ),
        ]
        for url, expected_platform, expected_path, expected_pr_url in cases:
            info = gp.parse_remote_url(url)
            self.assertEqual(info["platform"], expected_platform)
            self.assertEqual(info["repo_path"], expected_path)
            self.assertEqual(gp.build_pr_create_url(info, "main", "feat/new"), expected_pr_url)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root, remote_url="git@gitee.com:otto/demo.git")
            (root / "README.md").write_text("# Demo\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")
            (root / "README.md").write_text("# Demo v2\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertEqual(report["remote"]["platform"], "gitee")
            self.assertEqual(report["risk"]["ship_recommendation"], "STOP_AT_PR_AND_REVIEW")
            self.assertIn("non_github_platform:gitee", report["risk"]["ship_brake_reasons"])

    def test_otto_dev_profile_high_risk_and_do_not_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "AGENTS.md").write_text(
                "# Project Rules\n\n"
                "## otto-dev\n"
                "- 快测：`python -m unittest`\n"
                "- 合并门禁：`python -m unittest discover -v`\n"
                "- 高风险目录：`src/auth/**`\n"
                "- 禁改目录：`vendor/**`\n",
                encoding="utf-8",
            )
            (root / "src" / "auth").mkdir(parents=True)
            (root / "src" / "auth" / "token.py").write_text("TOKEN_TTL = 60\n", encoding="utf-8")
            (root / "vendor").mkdir()
            (root / "vendor" / "lib.py").write_text("V = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Touch high-risk path -> STOP_AT_PR_AND_REVIEW + recommend otto-code-review
            (root / "src" / "auth" / "token.py").write_text("TOKEN_TTL = 120\n", encoding="utf-8")
            with mock.patch.object(gp.shutil, "which", side_effect=lambda name: "/usr/bin/gh" if name == "gh" else None):
                report = gp.collect_preflight(root)

            self.assertIsNotNone(report["profile"]["otto_dev"])
            self.assertEqual(report["profile"]["otto_dev"]["quick_test"], ["python -m unittest"])
            self.assertEqual(report["risk"]["high_risk_hits"], ["src/auth/token.py"])
            self.assertEqual(report["risk"]["ship_recommendation"], "STOP_AT_PR_AND_REVIEW")
            self.assertTrue(report["risk"]["recommend_code_review"])

            # Also touch do_not_edit path -> BLOCK_PREFLIGHT
            (root / "vendor" / "lib.py").write_text("V = 2\n", encoding="utf-8")
            report_blocked = gp.collect_preflight(root)
            self.assertEqual(report_blocked["risk"]["do_not_edit_hits"], ["vendor/lib.py"])
            self.assertEqual(report_blocked["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

    def test_secret_files_and_secret_content_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "README.md").write_text("hello\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # .env.example is allowed
            (root / ".env.example").write_text("API_URL=https://example.com\n", encoding="utf-8")
            with mock.patch.object(gp.shutil, "which", side_effect=lambda name: "/usr/bin/gh" if name == "gh" else None):
                ok_report = gp.collect_preflight(root)
            self.assertEqual(ok_report["hygiene"]["sensitive_files"], [])
            self.assertEqual(ok_report["risk"]["ship_recommendation"], "AUTO_SHIP_ELIGIBLE")

            # .env and high-confidence token pattern must block
            (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
            fake_pat = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
            (root / "leak.txt").write_text(f"token = '{fake_pat}'\n", encoding="utf-8")
            blocked = gp.collect_preflight(root)
            self.assertEqual(blocked["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertTrue(any(item["file"] == ".env" for item in blocked["hygiene"]["sensitive_files"]))
            self.assertTrue(any(item["rule"] == "github_token" for item in blocked["hygiene"]["secret_pattern_hits"]))

    def test_committed_secret_on_feature_branch_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "README.md").write_text("init\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            _git(root, "checkout", "-b", "feat/secret-leak")
            fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
            (root / "config.py").write_text(f"AWS_KEY = '{fake_aws}'\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "feat: add config")

            report = gp.collect_preflight(root)
            self.assertEqual(report["repository"]["ahead_of_base"], 1)
            self.assertEqual(report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertTrue(any(h["rule"] == "aws_access_key" for h in report["hygiene"]["secret_pattern_hits"]))

    def test_crlf_whole_file_flip_and_untracked_bloat_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            lf_content = "\n".join(f"line_{i} = {i}" for i in range(30)) + "\n"
            (root / "module.py").write_bytes(lf_content.encode("utf-8"))
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Rewrite identical content with CRLF
            (root / "module.py").write_bytes(lf_content.replace("\n", "\r\n").encode("utf-8"))
            # Add a huge untracked code file (> 400 lines)
            (root / "giant.py").write_text("\n".join(f"x_{i} = {i}" for i in range(420)) + "\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertEqual(report["hygiene"]["crlf_flip_files"], ["module.py"])
            self.assertGreaterEqual(report["changes"]["changed_code_lines"], 420)
            self.assertTrue(any(h["file"] == "giant.py" for h in report["risk"]["file_bloat_hits"]))
            self.assertEqual(report["risk"]["ship_recommendation"], "STOP_AT_PR_AND_REVIEW")
            self.assertTrue(report["risk"]["recommend_code_review"])

    def test_utf8_cjk_paths_and_in_progress_merge_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "docs").mkdir()
            cjk_file = root / "docs" / "中文 笔记.md"
            cjk_file.write_text("line 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: add note")

            _git(root, "checkout", "-b", "feat/side")
            cjk_file.write_text("side change\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: side edit")

            _git(root, "checkout", "main")
            cjk_file.write_text("main change\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: main edit")

            merge_proc = _git(root, "merge", "feat/side", check=False)
            self.assertNotEqual(merge_proc.returncode, 0)

            report = gp.collect_preflight(root)
            self.assertIn("merge", report["repository"]["in_progress_ops"])
            self.assertIn("docs/中文 笔记.md", report["changes"]["unmerged"])
            self.assertEqual(report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

    def test_secondary_worktree_and_safe_merged_branch_listing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_tmp = Path(tmp)
            main_repo = base_tmp / "main-repo"
            wt_repo = base_tmp / "wt-feature"
            main_repo.mkdir()
            _init_repo(main_repo)

            (main_repo / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "chore: init")

            # Create a merged branch and an unmerged branch
            _git(main_repo, "checkout", "-b", "feat/already-merged")
            _git(main_repo, "checkout", "main")

            _git(main_repo, "checkout", "-b", "feat/unmerged")
            (main_repo / "app.py").write_text("v = 2\n", encoding="utf-8")
            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "feat: unmerged work")
            _git(main_repo, "checkout", "main")

            # Create a secondary worktree on its own branch
            _git(main_repo, "worktree", "add", "-b", "feat/wt-active", str(wt_repo), "main")
            try:
                report = gp.collect_preflight(wt_repo, list_merged=True)
                self.assertTrue(report["repository"]["is_secondary_worktree"])
                self.assertTrue(report["repository"]["base_checked_out_elsewhere"])
                self.assertEqual(report["merged_local_branches"], ["feat/already-merged"])
            finally:
                _git(main_repo, "worktree", "remove", "--force", str(wt_repo), check=False)


if __name__ == "__main__":
    unittest.main()
