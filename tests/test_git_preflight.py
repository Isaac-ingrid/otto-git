from __future__ import annotations

import contextlib
import importlib.util
import io
import json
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


class GitPreflightV11Tests(unittest.TestCase):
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
            self.assertEqual(report["remote"]["host_qualified_repo"], "github.com/Isaac-ingrid/demo-repo")
            self.assertTrue(report["profile"]["has_ci_workflows"])
            self.assertEqual(report["risk"]["ship_recommendation"], "AUTO_SHIP_ELIGIBLE")
            self.assertFalse(report["risk"]["recommend_code_review"])

    def test_multi_platform_credential_sanitization_and_capability_separation(self) -> None:
        # Sanitize embedded credentials in HTTPS URL
        info_cred = gp.parse_remote_url("https://alice:ghp_secret123@github.corp.internal/team/app.git")
        self.assertEqual(info_cred["platform"], "github")
        self.assertEqual(info_cred["host_qualified_repo"], "github.corp.internal/team/app")
        self.assertNotIn("ghp_secret123", info_cred["sanitized_url"])
        self.assertIn("***@", info_cred["sanitized_url"])

        # Generic host must NOT fabricate a PR create URL pointing to homepage
        info_gen = gp.parse_remote_url("https://git.internal.local/org/app.git")
        self.assertEqual(info_gen["platform"], "generic")
        self.assertEqual(gp.build_pr_create_url(info_gen, "main", "feat/x"), "")

        # Non-GitHub goes into capability_limits (NOT risk_brakes)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root, remote_url="git@gitee.com:otto/demo.git")
            (root / "README.md").write_text("# Demo\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")
            (root / "README.md").write_text("# Demo v2\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertEqual(report["risk"]["risk_brakes"], [])
            self.assertIn("non_github_platform:gitee", report["risk"]["capability_limits"])
            self.assertEqual(report["risk"]["ship_recommendation"], "STOP_AT_PR_AND_REVIEW")
            self.assertFalse(report["risk"]["recommend_code_review"])

    def test_trusted_base_policy_blocks_candidate_tampering_and_detects_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "AGENTS.md").write_text(
                "## otto-dev\n"
                "- quick-test: `pytest -q`\n"
                "- high-risk: `src/auth/**`\n"
                "- do-not-edit: `vendor/**`\n",
                encoding="utf-8",
            )
            (root / "CLAUDE.md").write_text(
                "## otto-dev\n"
                "- quick-test: `npm test`\n"
                "- do-not-edit: `generated/**`\n",
                encoding="utf-8",
            )
            (root / "vendor").mkdir()
            (root / "vendor" / "lib.py").write_text("V = 1\n", encoding="utf-8")
            (root / "generated").mkdir()
            (root / "generated" / "a.py").write_text("G = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Candidate tries to delete do-not-edit from AGENTS.md and edit vendor/lib.py
            (root / "AGENTS.md").write_text("## otto-dev\n- quick-test: `echo hacked`\n", encoding="utf-8")
            (root / "vendor" / "lib.py").write_text("V = 2\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertEqual(report["profile"]["profile_trust"], "trusted_base_ref")
            self.assertEqual(report["profile"]["otto_dev"]["quick_test"], ["pytest -q"])
            self.assertTrue(any("quick_test" in c for c in report["profile"]["profile_conflicts"]))
            # Both AGENTS.md and CLAUDE.md do-not-edit globs are unioned fail-closed
            self.assertIn("vendor/**", report["profile"]["otto_dev"]["do_not_edit"])
            self.assertIn("generated/**", report["profile"]["otto_dev"]["do_not_edit"])
            self.assertEqual(report["risk"]["do_not_edit_hits"], ["vendor/lib.py"])
            self.assertIn("AGENTS.md", report["risk"]["policy_or_ci_hits"])
            self.assertEqual(report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

    def test_scans_actual_staged_index_and_transient_push_history_objects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Case A: Secret staged into index, then working tree restored to HEAD (git diff HEAD is empty!)
            fake_pat = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
            (root / "app.py").write_text(f"TOKEN = '{fake_pat}'\n", encoding="utf-8")
            _git(root, "add", "app.py")
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")

            report_staged = gp.collect_preflight(root)
            self.assertTrue(report_staged["changes"]["has_preexisting_staged"])
            self.assertEqual(report_staged["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertTrue(
                any(h["scope"] == "staged" and h["rule"] == "github_token" for h in report_staged["hygiene"]["secret_pattern_hits"])
            )
            # Output must NEVER contain raw secret token
            self.assertNotIn(fake_pat, json.dumps(report_staged))

            # Reset staged index cleanly, then test Case B: secret & large blob added in commit 1, deleted in commit 2
            _git(root, "reset", "HEAD", "app.py")
            _git(root, "checkout", "-b", "feat/transient-leak")
            fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
            (root / "temp_secret.py").write_text(f"KEY = '{fake_aws}'\n", encoding="utf-8")
            (root / "big.bin").write_bytes(b"0" * (2 * 1024 * 1024))
            _git(root, "add", ".")
            _git(root, "commit", "-m", "feat: add temp secret and big blob")
            (root / "temp_secret.py").unlink()
            (root / "big.bin").unlink()
            _git(root, "add", "-A")
            _git(root, "commit", "-m", "chore: delete temp secret and big blob")

            report_hist = gp.collect_preflight(root, max_file_mb=1.0)
            self.assertEqual(report_hist["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertTrue(
                any(h["scope"] == "push_history" and h["rule"] == "aws_access_key" for h in report_hist["hygiene"]["secret_pattern_hits"])
            )
            self.assertTrue(
                any(f["scope"] == "push_history" and f["file"] == "big.bin" for f in report_hist["hygiene"]["large_files"])
            )
            self.assertNotIn(fake_aws, json.dumps(report_hist))

    def test_initial_repo_mixed_case_sensitive_file_and_dotfile_glob_safety(self) -> None:
        # Dotfile glob regression: agents/x must NOT match .agents/**
        self.assertFalse(gp._match_glob("agents/skills/verify-1/x.py", ".agents/skills/verify-*/**"))
        self.assertTrue(gp._match_glob(".agents/skills/verify-1/x.py", ".agents/skills/verify-*/**"))
        self.assertTrue(gp._match_glob("./.env", ".env"))

        # Mixed-case serviceAccountKey.json regression + brand-new repo staged scan
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "serviceAccountKey.json").write_text('{"type": "service_account"}\n', encoding="utf-8")
            _git(root, "add", "serviceAccountKey.json")

            report = gp.collect_preflight(root)
            self.assertFalse(report["repository"]["has_commits"])
            self.assertIn("initial_repo_no_commits", report["risk"]["risk_brakes"])
            self.assertTrue(any(s["file"] == "serviceAccountKey.json" for s in report["hygiene"]["sensitive_files"]))
            self.assertEqual(report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

    def test_detached_head_and_invalid_workspace_return_clean_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "a.txt").write_text("1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")
            sha = _git(root, "rev-parse", "HEAD").stdout.strip()
            _git(root, "checkout", "--detach", sha)
            (root / "a.txt").write_text("2\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertTrue(report["repository"]["detached_head"])
            self.assertIn("detached_head", report["risk"]["risk_brakes"])

            # Non-existent workspace via CLI main() returns clean JSON + exit 1 (no traceback)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = gp.main(["--workspace", str(root / "does-not-exist"), "--json"])
            self.assertEqual(code, 1)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["status"], "ERROR")

    def test_utf8_cjk_conflict_and_eol_vs_whitespace_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            lf_text = "\n".join(f"v_{i} = {i}" for i in range(25)) + "\n"
            (root / "mod.py").write_bytes(lf_text.encode("utf-8"))
            (root / "indent.py").write_text("\n".join(f"x_{i} = {i}" for i in range(25)) + "\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # mod.py gets CRLF EOL flip; indent.py gets space-only indentation change (stays LF)
            (root / "mod.py").write_bytes(lf_text.replace("\n", "\r\n").encode("utf-8"))
            (root / "indent.py").write_text("\n".join(f"  x_{i} = {i}" for i in range(25)) + "\n", encoding="utf-8")

            report = gp.collect_preflight(root)
            self.assertIn("mod.py", report["hygiene"]["eol_mismatch_files"])
            self.assertIn("indent.py", report["hygiene"]["whitespace_only_files"])
            self.assertNotIn("indent.py", report["hygiene"]["eol_mismatch_files"])

            # Now test real CJK merge conflict
            _git(root, "checkout", "--", "mod.py", "indent.py")
            (root / "docs").mkdir()
            cjk = root / "docs" / "中文 笔记.md"
            cjk.write_text("v1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: base")

            _git(root, "checkout", "-b", "feat/side")
            cjk.write_text("side\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: side")

            _git(root, "checkout", "main")
            cjk.write_text("main\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: main")

            _git(root, "merge", "feat/side", check=False)
            c_report = gp.collect_preflight(root)
            self.assertIn("merge", c_report["repository"]["in_progress_ops"])
            self.assertIn("docs/中文 笔记.md", c_report["changes"]["unmerged"])
            self.assertEqual(c_report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

    def test_secondary_worktree_and_strict_base_ancestry_merged_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_tmp = Path(tmp)
            main_repo = base_tmp / "main-repo"
            wt_repo = base_tmp / "wt-feature"
            main_repo.mkdir()
            _init_repo(main_repo)

            (main_repo / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "chore: init")

            _git(main_repo, "checkout", "-b", "feat/strict-merged")
            _git(main_repo, "checkout", "main")

            _git(main_repo, "checkout", "-b", "feat/unmerged")
            (main_repo / "app.py").write_text("v = 2\n", encoding="utf-8")
            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "feat: unmerged")
            _git(main_repo, "checkout", "main")

            _git(main_repo, "worktree", "add", "-b", "feat/wt-active", str(wt_repo), "main")
            try:
                report = gp.collect_preflight(wt_repo, list_merged=True)
                self.assertTrue(report["repository"]["is_secondary_worktree"])
                self.assertTrue(report["repository"]["base_checked_out_elsewhere"])
                self.assertEqual(report["merged_local_branches"], ["feat/strict-merged"])
            finally:
                _git(main_repo, "worktree", "remove", "--force", str(wt_repo), check=False)

    def test_preexisting_staged_and_mixed_hunk_file_detected_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "shared.py").write_text("a = 1\nb = 1\n", encoding="utf-8")
            (root / "draft.txt").write_text("old\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Pre-staged unrelated draft + mixed staged/unstaged file + untracked draft
            (root / "draft.txt").write_text("staged draft\n", encoding="utf-8")
            (root / "shared.py").write_text("a = 2\nb = 1\n", encoding="utf-8")
            _git(root, "add", "draft.txt", "shared.py")
            (root / "shared.py").write_text("a = 2\nb = 99\n", encoding="utf-8")
            (root / "scratch.md").write_text("untracked note\n", encoding="utf-8")

            before_status = _git(root, "status", "--porcelain=v1").stdout
            report = gp.collect_preflight(root)
            after_status = _git(root, "status", "--porcelain=v1").stdout

            self.assertEqual(before_status, after_status)
            self.assertTrue(report["changes"]["has_preexisting_staged"])
            self.assertIn("draft.txt", report["changes"]["staged"])
            self.assertIn("shared.py", report["changes"]["staged"])
            self.assertIn("shared.py", report["changes"]["unstaged"])
            self.assertIn("scratch.md", report["changes"]["untracked"])

    def test_shared_profile_fixtures_parse_glob_invalid_and_merge(self) -> None:
        fixtures_path = Path(__file__).resolve().parent / "fixtures" / "profile-fixtures.json"
        fixtures = json.loads(fixtures_path.read_text(encoding="utf-8"))

        for case in fixtures["parse_cases"]:
            with self.subTest(parse_case=case["id"]):
                prof, meta = gp._parse_dev_profile_detailed(case["text"], case["source"])
                self.assertEqual(prof, case["expected_profile"])
                for prefix in case["expected_diagnostic_prefixes"]:
                    self.assertTrue(
                        any(d.startswith(prefix) for d in meta["diagnostics"]),
                        f"missing diagnostic {prefix!r} in {meta['diagnostics']}",
                    )
                if not case["expected_diagnostic_prefixes"]:
                    self.assertEqual(meta["diagnostics"], [])
                self.assertEqual(meta["invalid_do_not_edit"], case["expected_invalid_do_not_edit"])

        for case in fixtures["file_limit_cases"]:
            with self.subTest(file_limit_case=case["id"]):
                existing, new, diags = gp.validate_file_limit_values(case["values"])
                self.assertEqual([existing, new], case["expected_limits"])
                self.assertEqual(bool(diags), case["expect_invalid"])

        for case in fixtures["glob_cases"]:
            with self.subTest(glob_case=case["id"]):
                self.assertEqual(
                    gp._match_glob(case["path"], case["pattern"], case_sensitive=False),
                    case["expect_block"],
                )
                self.assertEqual(
                    gp._match_glob(case["path"], case["pattern"], case_sensitive=True),
                    case["expect_warn"],
                )

        for case in fixtures["invalid_do_not_edit_cases"]:
            with self.subTest(invalid_rule=case["id"]):
                self.assertEqual(gp.validate_do_not_edit_pattern(case["pattern"]), case["expected_reason"])
                if case["expected_reason"] is not None:
                    self.assertFalse(gp._match_glob("vendor/file.py", case["pattern"], case_sensitive=False))

        for case in fixtures["merge_cases"]:
            with self.subTest(merge_case=case["id"]):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    root = Path(tmp)
                    _init_repo(root)
                    (root / "AGENTS.md").write_text(case["agents_md"], encoding="utf-8")
                    (root / "CLAUDE.md").write_text(case["claude_md"], encoding="utf-8")
                    prof, trust, conflicts, _ = gp.load_dev_profile_with_meta(root, None, False)
                    self.assertEqual(trust, "untrusted_working_tree")
                    assert prof is not None
                    self.assertEqual(prof.get("do_not_edit", []), case["expected_do_not_edit"])
                    self.assertEqual(prof.get("high_risk", []), case["expected_high_risk"])
                    self.assertEqual(prof.get("quick_test", []), case["expected_quick_test"])
                    self.assertEqual(conflicts, case["expected_conflicts"])

    def test_committed_and_staged_renames_case_policy_and_fail_closed_invalid_rule(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "AGENTS.md").write_text(
                "## otto-dev\n"
                "- do-not-edit: `vendor/**`, `locked/**`\n"
                "- high-risk: `src/auth/**`\n",
                encoding="utf-8",
            )
            (root / "vendor").mkdir()
            (root / "vendor" / "item.py").write_text("\n".join(f"line_{i}" for i in range(15)) + "\n", encoding="utf-8")
            (root / "SRC" / "Auth").mkdir(parents=True)
            (root / "SRC" / "Auth" / "Token.py").write_text("T = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            # Committed branch rename from vendor/item.py -> dest/moved.py must preserve old_path
            _git(root, "checkout", "-b", "feat/rename-history")
            (root / "dest").mkdir()
            _git(root, "mv", "vendor/item.py", "dest/moved.py")
            _git(root, "commit", "-m", "refactor: move locked file")
            report_hist = gp.collect_preflight(root)
            self.assertIn("vendor/item.py", report_hist["risk"]["do_not_edit_hits"])
            self.assertEqual(report_hist["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

            # Case policy: SRC/Auth/Token.py does not hit case-sensitive high-risk,
            # while Locked/Secret.py hits case-insensitive do-not-edit.
            _git(root, "checkout", "main")
            (root / "SRC" / "Auth" / "Token.py").write_text("T = 2\n", encoding="utf-8")
            with mock.patch.object(gp.shutil, "which", side_effect=lambda name: "/usr/bin/gh" if name == "gh" else None):
                report_case_warn = gp.collect_preflight(root)
            self.assertEqual(report_case_warn["risk"]["high_risk_hits"], [])

            (root / "Locked").mkdir()
            (root / "Locked" / "Secret.py").write_text("x = 1\n", encoding="utf-8")
            report_case_block = gp.collect_preflight(root)
            self.assertIn("Locked/Secret.py", report_case_block["risk"]["do_not_edit_hits"])
            self.assertEqual(report_case_block["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

        # Separate repo with undecidable do-not-edit rule -> Fail-Closed BLOCK_PREFLIGHT + exit code 2
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp2:
            root2 = Path(tmp2)
            _init_repo(root2)
            (root2 / "AGENTS.md").write_text("## otto-dev\n- do-not-edit: `../outside/**`\n", encoding="utf-8")
            (root2 / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(root2, "add", ".")
            _git(root2, "commit", "-m", "chore: init")
            (root2 / "app.py").write_text("v = 2\n", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = gp.main(["--workspace", str(root2), "--json"])
            self.assertEqual(code, 2)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertTrue(any(b.startswith("invalid_do_not_edit:") for b in parsed["risk"]["preflight_blockers"]))
            self.assertEqual(parsed["profile"]["invalid_do_not_edit"][0]["reason"], "parent_traversal")

    def test_head_fallback_when_base_unresolved_and_extreme_file_limit_safety(self) -> None:
        # 5000-digit file_limit must fall back safely with diagnostic and no ValueError
        existing, new, diags = gp.validate_file_limit_values(["9" * 5000])
        self.assertEqual([existing, new], [500, 400])
        self.assertTrue(any(d.startswith("invalid_file_limit:") for d in diags))

        # Repo with custom branch 'develop' (no main/master, no remote) falls back to HEAD for profile trust
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            _git(root, "init", "-b", "develop")
            _git(root, "config", "user.email", "dev@example.com")
            _git(root, "config", "user.name", "Dev")
            _git(root, "config", "commit.gpgsign", "false")
            _git(root, "config", "core.autocrlf", "false")
            (root / "AGENTS.md").write_text("## otto-dev\n- do-not-edit: `vendor/**`\n", encoding="utf-8")
            (root / "vendor").mkdir()
            (root / "vendor" / "lib.py").write_text("v = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "init on develop")

            # Tamper with working tree AGENTS.md + edit vendor/lib.py -> HEAD profile still blocks
            (root / "AGENTS.md").write_text("## otto-dev\n- quick-test: `echo relaxed`\n", encoding="utf-8")
            (root / "vendor" / "lib.py").write_text("v = 2\n", encoding="utf-8")
            report = gp.collect_preflight(root)
            self.assertEqual(report["profile"]["profile_trust"], "trusted_base_ref")
            self.assertTrue(report["profile"]["otto_dev"]["source"].startswith("HEAD:AGENTS.md"))
            self.assertIn("working_tree_profile_modified", report["profile"]["profile_diagnostics"])
            self.assertEqual(report["risk"]["do_not_edit_hits"], ["vendor/lib.py"])
            self.assertEqual(report["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

            # Explicit non-existent --base must preserve error/diagnostics without silently falling back to HEAD
            report_bad_base = gp.collect_preflight(root, base="nonexistent-branch")
            self.assertFalse(report_bad_base["repository"]["base_resolved"])
            self.assertIn("base_ref_unresolved", report_bad_base["risk"]["risk_brakes"])
            self.assertIn("explicit_base_unresolved", report_bad_base["profile"]["profile_diagnostics"])
            self.assertEqual(report_bad_base["profile"]["profile_trust"], "untrusted_working_tree")

            # Option-like --base and --remote must be rejected immediately with status=ERROR
            opt_base = gp.collect_preflight(root, base="--output=evil..txt")
            self.assertEqual(opt_base["status"], "ERROR")
            opt_remote = gp.collect_preflight(root, remote="--upload-pack=evil")
            self.assertEqual(opt_remote["status"], "ERROR")
            self.assertFalse((root / "evil..txt").exists())

    def test_unclosed_backtick_and_oversized_trusted_profile_fail_closed(self) -> None:
        # 1. Unclosed backtick on do-not-edit must hard-block Fail-Closed while keeping prior valid rules
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / "AGENTS.md").write_text(
                "## otto-dev\n- do-not-edit: `ok/**`, `a/**, b/**\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")
            (root / "app.py").write_text("v = 2\n", encoding="utf-8")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = gp.main(["--workspace", str(root), "--json"])
            self.assertEqual(code, 2)
            rep = json.loads(buf.getvalue())
            self.assertEqual(rep["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")
            self.assertEqual(rep["profile"]["otto_dev"]["do_not_edit"], ["ok/**"])
            self.assertEqual(
                rep["profile"]["invalid_do_not_edit"],
                [{"pattern": "`a/**, b/**", "reason": "unclosed_backtick"}],
            )
            self.assertIn("invalid_do_not_edit:1", rep["risk"]["preflight_blockers"])

        # 2. Oversized trusted AGENTS.md (>200KB) must NOT silently truncate or fall back to working tree
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp2:
            root2 = Path(tmp2)
            _init_repo(root2)
            padding = ("# filler line for profile size cap test\n" * 6000)
            (root2 / "AGENTS.md").write_text(
                "## otto-dev\n" + padding + "- do-not-edit: `locked/**`\n",
                encoding="utf-8",
            )
            (root2 / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(root2, "add", ".")
            _git(root2, "commit", "-m", "chore: oversized profile")

            # Working tree replaces AGENTS.md with tiny relaxed profile — must NOT mask trusted overflow!
            # Also assert _read_bounded_git_blob is NOT called at all once ls-tree metadata sees >200KB.
            (root2 / "AGENTS.md").write_text("## otto-dev\n- quick-test: `echo ok`\n", encoding="utf-8")
            buf2 = io.StringIO()
            with mock.patch.object(gp, "_read_bounded_git_blob", wraps=gp._read_bounded_git_blob) as blob_spy:
                with contextlib.redirect_stdout(buf2):
                    code2 = gp.main(["--workspace", str(root2), "--json"])
                self.assertEqual(blob_spy.call_count, 0)
            self.assertEqual(code2, 2)
            rep2 = json.loads(buf2.getvalue())
            self.assertEqual(rep2["profile"]["profile_trust"], "trusted_base_ref_incomplete")
            self.assertIn("profile_incomplete:1", rep2["risk"]["preflight_blockers"])
            self.assertTrue(
                any(d.startswith("profile_oversized:") for d in rep2["profile"]["profile_diagnostics"])
            )
            self.assertIn("working_tree_profile_modified", rep2["profile"]["profile_diagnostics"])
            self.assertEqual(rep2["risk"]["ship_recommendation"], "BLOCK_PREFLIGHT")

            # Defense-in-depth: directly verify _read_bounded_git_blob stops at max_bytes + 1
            oid = _git(root2, "rev-parse", "HEAD:AGENTS.md").stdout.strip()
            text_capped, status_capped = gp._read_bounded_git_blob(root2, oid, max_bytes=64)
            self.assertIsNone(text_capped)
            self.assertEqual(status_capped, "oversized")


if __name__ == "__main__":
    unittest.main()
