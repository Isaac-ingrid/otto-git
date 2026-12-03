#!/usr/bin/env python3
"""Read-only Git preflight inspector for otto-git (Python 3.10+ stdlib only)."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

if sys.version_info < (3, 10):
    sys.stderr.write("Error: Python 3.10 or higher is required.\n")
    raise SystemExit(2)

CONTRACT_VERSION = 1

# Shared with otto-code-review so repos keep a single source of truth in AGENTS.md / CLAUDE.md
DEV_PROFILE_FILES = ("AGENTS.md", "CLAUDE.md")
DEV_PROFILE_MARKERS = ("otto-dev", "oil-dev", "dev-profile")
DEV_PROFILE_KEYS = {
    "快测": "quick_test",
    "快测命令": "quick_test",
    "quick-test": "quick_test",
    "重测": "full_test",
    "重测命令": "full_test",
    "full-test": "full_test",
    "门禁": "merge_gate",
    "合并门禁": "merge_gate",
    "merge-gate": "merge_gate",
    "高风险": "high_risk",
    "高风险目录": "high_risk",
    "high-risk": "high_risk",
    "禁改": "do_not_edit",
    "禁改目录": "do_not_edit",
    "do-not-edit": "do_not_edit",
    "重构建": "heavy_build",
    "重构建触发": "heavy_build",
    "heavy-build": "heavy_build",
    "验证触发": "formal_watch",
    "形式化触发": "formal_watch",
    "formal-watch": "formal_watch",
    "文件上限": "file_limit",
    "file-limit": "file_limit",
}
DEV_PROFILE_GLOB_KEYS = {"high_risk", "do_not_edit", "heavy_build", "formal_watch"}
DEV_PROFILE_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
DEV_PROFILE_ITEM_RE = re.compile(r"^\s*[-*+]\s+([^:：]+?)\s*[:：]\s*(.*)$")
DEV_PROFILE_CODE_RE = re.compile(r"`([^`]+)`")

BUILTIN_VERIFICATION_PATTERNS = (
    "formal/**",
    "specs/**/*.tla",
    "specs/**/*.cfg",
    "tla/**/*.tla",
    "tla/**/*.cfg",
    ".agents/skills/verify-*/**",
    ".agent/skills/verify-*/**",
    "scripts/verification/**",
    ".opencodereview/**",
)

DATA_OR_DOC_EXTS = {
    ".md", ".mdx", ".json", ".lock", ".yaml", ".yml", ".toml",
    ".svg", ".txt", ".csv", ".strings", ".stringsdict",
}

SENSITIVE_BASENAME_EXACT = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    "id_dsa",
    "id_ecdsa",
    "credentials.json",
    "service-account.json",
    "serviceAccountKey.json",
}
SENSITIVE_ENV_ALLOW_SUFFIXES = (".example", ".sample", ".template", ".dist", ".schema")
SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}

JUNK_PATH_PATTERNS = (
    "**/__pycache__/**",
    "__pycache__/**",
    "**/*.pyc",
    "*.pyc",
    "**/.DS_Store",
    ".DS_Store",
    "**/Thumbs.db",
    "Thumbs.db",
    "node_modules/**",
    "**/node_modules/**",
)

SECRET_CONTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("gitlab_pat", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("openai_like_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{24,}\b")),
]

VALIDATION_MANIFESTS = (
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "README.md",
    "package.json",
    "pyproject.toml",
    "Makefile",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
)

DEFAULT_MAX_FILE_MB = 5.0
DEFAULT_MAX_SHIP_FILES = 12
DEFAULT_MAX_SHIP_LINES = 400
DEFAULT_FILE_LINE_LIMIT = 500
DEFAULT_NEW_FILE_LINE_LIMIT = 400
GROWTH_NET_LINES_THRESHOLD = 30
LINE_ENDING_FLIP_MIN_LINES = 20
MAX_SECRET_SCAN_BYTES = 262_144  # 256 KiB


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def run_git(cwd: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _match_glob(path: str, pattern: str) -> bool:
    norm_path = path.replace("\\", "/").lstrip("./")
    norm_pat = pattern.strip().replace("\\", "/").lstrip("./")
    if not norm_pat:
        return False
    if norm_pat.endswith("/"):
        norm_pat += "**"
    if fnmatch.fnmatch(norm_path, norm_pat):
        return True
    if norm_pat.startswith("**/") and fnmatch.fnmatch(norm_path, norm_pat[3:]):
        return True
    if "/**/" in norm_pat:
        collapsed = norm_pat.replace("/**/", "/")
        if fnmatch.fnmatch(norm_path, collapsed):
            return True
    if norm_pat.endswith("/**"):
        prefix = norm_pat[:-3]
        if norm_path == prefix or norm_path.startswith(prefix + "/"):
            return True
    return False


def _match_any_glob(path: str, patterns: list[str] | tuple[str, ...]) -> list[str]:
    return [pat for pat in patterns if _match_glob(path, pat)]


def load_dev_profile(root: Path) -> dict[str, Any] | None:
    """Read otto-dev / oil-dev / dev-profile section from AGENTS.md or CLAUDE.md."""
    for name in DEV_PROFILE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        lines = path.read_bytes()[:200_000].decode("utf-8", errors="ignore").splitlines()
        level = 0
        start_line = 0
        in_fence = False
        values: dict[str, list[str]] = {}
        for line_no, line in enumerate(lines, start=1):
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            heading = DEV_PROFILE_HEADING_RE.match(line)
            if heading:
                depth = len(heading.group(1))
                if start_line and depth <= level:
                    break
                title_lower = heading.group(2).lower()
                if not start_line and any(marker in title_lower for marker in DEV_PROFILE_MARKERS):
                    level, start_line = depth, line_no
                continue
            item = DEV_PROFILE_ITEM_RE.match(line) if start_line else None
            if not item:
                continue
            key = DEV_PROFILE_KEYS.get(re.sub(r"[*`_]", "", item.group(1)).strip().lower())
            if not key:
                continue
            raw = item.group(2).strip()
            found = DEV_PROFILE_CODE_RE.findall(raw)
            if not found and raw:
                found = re.split(r"[、,，]", raw) if key in DEV_PROFILE_GLOB_KEYS else [raw]
            values.setdefault(key, []).extend(v.strip() for v in found if v.strip())
        if start_line:
            return {"source": f"{name}:{start_line}", **values}
    return None


def parse_remote_url(url: str) -> dict[str, Any]:
    raw = (url or "").strip()
    if not raw:
        return {"platform": "none", "host": "", "repo_path": "", "web_base": ""}

    host = ""
    repo_path = ""
    scheme = "https"

    # SCP-like syntax: git@github.com:owner/repo.git
    scp_match = re.match(r"^(?:[^@]+@)?([^:/]+):(.+)$", raw)
    if "://" not in raw and scp_match:
        host = scp_match.group(1).strip()
        repo_path = scp_match.group(2).strip()
    else:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.hostname:
            host = parsed.hostname
            repo_path = parsed.path.lstrip("/")
            if parsed.scheme in {"http", "https"}:
                scheme = parsed.scheme
            if parsed.port and parsed.scheme in {"http", "https"}:
                host = f"{host}:{parsed.port}"
        else:
            # Local filesystem path remote
            return {"platform": "local", "host": "", "repo_path": raw, "web_base": ""}

    if repo_path.endswith(".git"):
        repo_path = repo_path[:-4]
    repo_path = repo_path.strip("/")

    host_only = host.split(":", 1)[0].lower()
    if host_only == "github.com" or host_only.startswith("github."):
        platform = "github"
    elif host_only == "gitlab.com" or "gitlab" in host_only:
        platform = "gitlab"
    elif host_only == "gitee.com" or host_only.endswith(".gitee.com"):
        platform = "gitee"
    elif host_only == "bitbucket.org" or "bitbucket" in host_only:
        platform = "bitbucket"
    elif "codeup.aliyun.com" in host_only:
        platform = "codeup"
    else:
        platform = "generic"

    web_base = f"{scheme}://{host}/{repo_path}" if host and repo_path else ""
    return {
        "platform": platform,
        "host": host,
        "repo_path": repo_path,
        "web_base": web_base,
    }


def build_pr_create_url(remote_info: dict[str, Any], base_branch: str, head_branch: str) -> str:
    web_base = remote_info.get("web_base") or ""
    platform = remote_info.get("platform") or ""
    if not web_base or not base_branch or not head_branch or base_branch == head_branch:
        return ""
    q_base = urllib.parse.quote(base_branch, safe="")
    q_head = urllib.parse.quote(head_branch, safe="")
    if platform == "github":
        return f"{web_base}/compare/{q_base}...{q_head}?expand=1"
    if platform == "gitlab":
        return (
            f"{web_base}/-/merge_requests/new"
            f"?merge_request[source_branch]={q_head}&merge_request[target_branch]={q_base}"
        )
    if platform == "gitee":
        return f"{web_base}/pull/new/{q_head}...{q_base}"
    if platform == "bitbucket":
        return f"{web_base}/pull-requests/new?source={q_head}&dest={q_base}"
    return web_base


def detect_in_progress_ops(git_dir: Path) -> list[str]:
    ops: list[str] = []
    if (git_dir / "MERGE_HEAD").exists():
        ops.append("merge")
    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists() or (git_dir / "REBASE_HEAD").exists():
        ops.append("rebase")
    if (git_dir / "CHERRY_PICK_HEAD").exists():
        ops.append("cherry-pick")
    if (git_dir / "REVERT_HEAD").exists():
        ops.append("revert")
    if (git_dir / "BISECT_LOG").exists():
        ops.append("bisect")
    return ops


def list_worktrees(root: Path) -> list[dict[str, Any]]:
    proc = run_git(root, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return []
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):].strip()
        elif line.startswith("branch "):
            ref = line[len("branch "):].strip()
            current["branch"] = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        elif line == "detached":
            current["detached"] = True
        elif line == "bare":
            current["bare"] = True
    if current:
        entries.append(current)
    return entries


def parse_porcelain_z(raw_stdout: str) -> dict[str, list[str]]:
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    unmerged: list[str] = []

    tokens = raw_stdout.split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry:
            continue
        if len(entry) < 3:
            continue
        xy = entry[:2]
        path = entry[3:].replace("\\", "/")
        x, y = xy[0], xy[1]

        # Rename / copy entries have a second NUL-terminated source path
        if x in {"R", "C"} or y in {"R", "C"}:
            if i < len(tokens):
                i += 1

        if xy == "??":
            untracked.append(path)
            continue
        if xy == "!!":
            continue
        if "U" in xy or xy in {"AA", "DD"}:
            unmerged.append(path)
            continue
        if x != " ":
            staged.append(path)
        if y != " ":
            unstaged.append(path)

    return {
        "staged": sorted(set(staged)),
        "unstaged": sorted(set(unstaged)),
        "untracked": sorted(set(untracked)),
        "unmerged": sorted(set(unmerged)),
    }


def resolve_default_branch(root: Path, remote: str, explicit_base: str | None) -> tuple[str, str]:
    """Return (base_branch_short_name, base_ref_for_comparison)."""
    if explicit_base:
        remote_candidate = f"refs/remotes/{remote}/{explicit_base}"
        if run_git(root, "show-ref", "--verify", "--quiet", remote_candidate).returncode == 0:
            return explicit_base, f"{remote}/{explicit_base}"
        return explicit_base, explicit_base

    sym = run_git(root, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    if sym.returncode == 0 and sym.stdout.strip():
        ref = sym.stdout.strip()
        short = ref[len(remote) + 1:] if ref.startswith(f"{remote}/") else ref
        return short, ref

    for candidate in ("main", "master", "develop"):
        if run_git(root, "show-ref", "--verify", "--quiet", f"refs/remotes/{remote}/{candidate}").returncode == 0:
            return candidate, f"{remote}/{candidate}"

    for candidate in ("main", "master", "develop"):
        if run_git(root, "show-ref", "--verify", "--quiet", f"refs/heads/{candidate}").returncode == 0:
            return candidate, candidate

    cur = run_git(root, "branch", "--show-current").stdout.strip() or "HEAD"
    return cur, cur


def count_ahead_behind(root: Path, left_ref: str, right_ref: str = "HEAD") -> tuple[int, int] | None:
    proc = run_git(root, "rev-list", "--left-right", "--count", f"{left_ref}...{right_ref}")
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split()
    if len(parts) != 2:
        return None
    try:
        behind = int(parts[0])
        ahead = int(parts[1])
        return ahead, behind
    except ValueError:
        return None


def parse_numstat(output: str) -> dict[str, tuple[int, int, bool]]:
    result: dict[str, tuple[int, int, bool]] = {}
    for line in output.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        add_s, del_s, path = parts
        norm = path.replace("\\", "/")
        if add_s == "-" or del_s == "-":
            result[norm] = (0, 0, True)
        else:
            try:
                result[norm] = (int(add_s), int(del_s), False)
            except ValueError:
                continue
    return result


def is_sensitive_filename(path: str) -> str | None:
    norm = path.replace("\\", "/")
    base = Path(norm).name
    lower = base.lower()
    if lower in SENSITIVE_BASENAME_EXACT:
        return f"sensitive_file:{base}"
    if lower.startswith(".env.") and not any(lower.endswith(suf) for suf in SENSITIVE_ENV_ALLOW_SUFFIXES):
        return f"sensitive_env:{base}"
    ext = Path(lower).suffix
    if ext in SENSITIVE_EXTENSIONS:
        return f"sensitive_key_ext:{ext}"
    return None


def scan_added_lines_for_secrets(diff_text: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    current_file = ""
    line_no = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if line.startswith("@@ "):
            m = hunk_re.match(line)
            if m:
                line_no = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            content = line[1:]
            for rule_name, pattern in SECRET_CONTENT_PATTERNS:
                if pattern.search(content):
                    hits.append({"file": current_file, "line": line_no, "rule": rule_name})
                    break
            line_no += 1
        elif not line.startswith("-"):
            line_no += 1
    return hits


def scan_untracked_file_for_secrets(root: Path, rel_path: str) -> list[dict[str, Any]]:
    full = root / rel_path
    if not full.is_file() or full.is_symlink():
        return []
    try:
        size = full.stat().st_size
        if size > MAX_SECRET_SCAN_BYTES:
            return []
        raw = full.read_bytes()
    except OSError:
        return []
    if b"\x00" in raw:
        return []
    text = raw.decode("utf-8", errors="ignore")
    hits: list[dict[str, Any]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in SECRET_CONTENT_PATTERNS:
            if pattern.search(line):
                hits.append({"file": rel_path, "line": idx, "rule": rule_name})
                break
    return hits


def discover_ci_workflows(root: Path) -> list[str]:
    found: list[str] = []
    gh_wf = root / ".github" / "workflows"
    if gh_wf.is_dir():
        for item in sorted(gh_wf.iterdir()):
            if item.is_file() and item.suffix.lower() in {".yml", ".yaml"}:
                found.append(f".github/workflows/{item.name}")
    for single in (".gitlab-ci.yml", ".circleci/config.yml", "azure-pipelines.yml"):
        if (root / single).is_file():
            found.append(single)
    gitee_wf = root / ".gitee" / "workflows"
    if gitee_wf.is_dir():
        for item in sorted(gitee_wf.iterdir()):
            if item.is_file() and item.suffix.lower() in {".yml", ".yaml"}:
                found.append(f".gitee/workflows/{item.name}")
    return found


def list_merged_local_branches(
    root: Path,
    base_ref: str,
    default_branch: str,
    current_branch: str,
    worktrees: list[dict[str, Any]],
) -> list[str]:
    proc = run_git(root, "branch", "--merged", base_ref, "--format=%(refname:short)")
    if proc.returncode != 0:
        return []
    protected = {default_branch, current_branch}
    for wt in worktrees:
        if wt.get("branch"):
            protected.add(wt["branch"])
    return sorted(
        b.strip()
        for b in proc.stdout.splitlines()
        if b.strip() and b.strip() not in protected
    )


def collect_preflight(
    workspace: Path,
    *,
    base: str | None = None,
    remote: str = "origin",
    max_file_mb: float = DEFAULT_MAX_FILE_MB,
    max_ship_files: int = DEFAULT_MAX_SHIP_FILES,
    max_ship_lines: int = DEFAULT_MAX_SHIP_LINES,
    list_merged: bool = False,
) -> dict[str, Any]:
    target = workspace.resolve()
    top = run_git(target, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or not top.stdout.strip():
        return {
            "contract_version": CONTRACT_VERSION,
            "status": "NOT_A_GIT_REPO",
            "workspace": str(target),
            "detail": (top.stderr or top.stdout).strip(),
        }

    root = Path(top.stdout.strip()).resolve()
    git_dir_p = run_git(root, "rev-parse", "--path-format=absolute", "--git-dir")
    git_common_p = run_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    git_dir = Path(git_dir_p.stdout.strip()).resolve() if git_dir_p.returncode == 0 and git_dir_p.stdout.strip() else root / ".git"
    git_common_dir = (
        Path(git_common_p.stdout.strip()).resolve()
        if git_common_p.returncode == 0 and git_common_p.stdout.strip()
        else git_dir
    )
    is_secondary_worktree = git_dir != git_common_dir

    in_progress_ops = detect_in_progress_ops(git_dir)
    current_branch = run_git(root, "branch", "--show-current").stdout.strip()
    head_proc = run_git(root, "rev-parse", "--short=12", "HEAD")
    has_commits = head_proc.returncode == 0 and bool(head_proc.stdout.strip())
    head_oid = head_proc.stdout.strip() if has_commits else ""
    detached_head = has_commits and not current_branch

    worktrees = list_worktrees(root)
    default_branch, base_ref = resolve_default_branch(root, remote, base)
    base_checked_out_elsewhere = any(
        wt.get("branch") == default_branch and Path(wt.get("path", "")).resolve() != root
        for wt in worktrees
        if wt.get("path")
    )

    # Remote & hosting platform
    remote_url_proc = run_git(root, "remote", "get-url", remote)
    remote_url = remote_url_proc.stdout.strip() if remote_url_proc.returncode == 0 else ""
    remote_info = parse_remote_url(remote_url)
    available_clis = {
        "gh": bool(shutil.which("gh")),
        "glab": bool(shutil.which("glab")),
        "tea": bool(shutil.which("tea")),
        "vercel": bool(shutil.which("vercel")),
    }
    pr_create_url = build_pr_create_url(remote_info, default_branch, current_branch)

    # Status & working tree files
    status_proc = run_git(root, "-c", "core.quotePath=false", "status", "--porcelain=v1", "-z", "-uall")
    tree = parse_porcelain_z(status_proc.stdout) if status_proc.returncode == 0 else {
        "staged": [], "unstaged": [], "untracked": [], "unmerged": []
    }
    dirty_files = sorted(set(tree["staged"] + tree["unstaged"] + tree["untracked"] + tree["unmerged"]))

    # Ahead / behind base
    ahead_base = 0
    behind_base = 0
    unmerged_commits: list[str] = []
    branch_changed_files: list[str] = []
    if has_commits and run_git(root, "rev-parse", "--verify", "--quiet", base_ref).returncode == 0:
        ab = count_ahead_behind(root, base_ref, "HEAD")
        if ab:
            ahead_base, behind_base = ab
        if ahead_base > 0:
            log_p = run_git(root, "log", "--oneline", f"{base_ref}..HEAD", "-n", "30")
            if log_p.returncode == 0:
                unmerged_commits = [ln.strip() for ln in log_p.stdout.splitlines() if ln.strip()]
            bdiff_p = run_git(root, "-c", "core.quotePath=false", "diff", "--name-only", f"{base_ref}...HEAD")
            if bdiff_p.returncode == 0:
                branch_changed_files = [ln.strip().replace("\\", "/") for ln in bdiff_p.stdout.splitlines() if ln.strip()]

    # Upstream tracking status
    ahead_upstream = 0
    behind_upstream = 0
    upstream_ref = ""
    up_proc = run_git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up_proc.returncode == 0 and up_proc.stdout.strip():
        upstream_ref = up_proc.stdout.strip()
        uab = count_ahead_behind(root, upstream_ref, "HEAD")
        if uab:
            ahead_upstream, behind_upstream = uab

    stash_proc = run_git(root, "stash", "list")
    stash_count = len([ln for ln in stash_proc.stdout.splitlines() if ln.strip()]) if stash_proc.returncode == 0 else 0

    all_changed_files = sorted(set(dirty_files + branch_changed_files))

    # Load otto-dev profile & manifests
    dev_profile = load_dev_profile(root)
    ci_workflows = discover_ci_workflows(root)
    validation_manifests = [name for name in VALIDATION_MANIFESTS if (root / name).is_file()]

    # Diff stats (working tree + branch commits if any)
    numstat_combined: dict[str, tuple[int, int, bool]] = {}
    if has_commits and dirty_files:
        ns_p = run_git(root, "-c", "core.quotePath=false", "diff", "--numstat", "HEAD")
        if ns_p.returncode == 0:
            numstat_combined.update(parse_numstat(ns_p.stdout))
    if has_commits and ahead_base > 0 and run_git(root, "rev-parse", "--verify", "--quiet", base_ref).returncode == 0:
        ns_b = run_git(root, "-c", "core.quotePath=false", "diff", "--numstat", f"{base_ref}...HEAD")
        if ns_b.returncode == 0:
            for k, v in parse_numstat(ns_b.stdout).items():
                if k not in numstat_combined:
                    numstat_combined[k] = v

    # CRLF whole-file flip detection (for working tree changes)
    crlf_flip_files: list[str] = []
    if has_commits and (tree["staged"] or tree["unstaged"]):
        ns_raw = parse_numstat(run_git(root, "-c", "core.quotePath=false", "diff", "--numstat", "HEAD").stdout)
        ns_nowhite = parse_numstat(run_git(root, "-c", "core.quotePath=false", "diff", "-w", "--numstat", "HEAD").stdout)
        for path, (adds, dels, is_bin) in ns_raw.items():
            if is_bin:
                continue
            if adds + dels >= LINE_ENDING_FLIP_MIN_LINES:
                w_adds, w_dels, _ = ns_nowhite.get(path, (0, 0, False))
                if w_adds == 0 and w_dels == 0:
                    crlf_flip_files.append(path)
    crlf_flip_files.sort()

    # Security & hygiene checks
    sensitive_files: list[dict[str, str]] = []
    junk_files: list[str] = []
    large_files: list[dict[str, Any]] = []
    secret_pattern_hits: list[dict[str, Any]] = []
    max_file_bytes = int(max_file_mb * 1024 * 1024)

    for rel in all_changed_files:
        sens = is_sensitive_filename(rel)
        if sens:
            sensitive_files.append({"file": rel, "reason": sens})
        if _match_any_glob(rel, JUNK_PATH_PATTERNS):
            junk_files.append(rel)
        full = root / rel
        if full.is_file() and not full.is_symlink():
            try:
                sz = full.stat().st_size
                if sz > max_file_bytes:
                    large_files.append({"file": rel, "size_mb": round(sz / (1024 * 1024), 2)})
            except OSError:
                pass

    # Scan diff added lines + untracked files for high-confidence secrets
    if has_commits and (tree["staged"] or tree["unstaged"]):
        diff_p = run_git(
            root, "-c", "core.quotePath=false",
            "diff", "--no-color", "--no-ext-diff", "--unified=0", "HEAD",
        )
        if diff_p.returncode == 0:
            secret_pattern_hits.extend(scan_added_lines_for_secrets(diff_p.stdout))
    elif tree["staged"]:
        diff_p = run_git(
            root, "-c", "core.quotePath=false",
            "diff", "--cached", "--no-color", "--no-ext-diff", "--unified=0",
        )
        if diff_p.returncode == 0:
            secret_pattern_hits.extend(scan_added_lines_for_secrets(diff_p.stdout))

    for rel in tree["untracked"]:
        secret_pattern_hits.extend(scan_untracked_file_for_secrets(root, rel))

    # Also scan already-committed changes on feature branch ahead of base
    if has_commits and ahead_base > 0 and run_git(root, "rev-parse", "--verify", "--quiet", base_ref).returncode == 0:
        b_secret_p = run_git(
            root, "-c", "core.quotePath=false",
            "diff", "--no-color", "--no-ext-diff", "--unified=0", f"{base_ref}...HEAD",
        )
        if b_secret_p.returncode == 0:
            secret_pattern_hits.extend(scan_added_lines_for_secrets(b_secret_p.stdout))

    # Deduplicate secret hits while preserving order
    seen_secrets: set[tuple[str, int, str]] = set()
    dedup_secrets: list[dict[str, Any]] = []
    for hit in secret_pattern_hits:
        key = (str(hit["file"]), int(hit["line"]), str(hit["rule"]))
        if key not in seen_secrets:
            seen_secrets.add(key)
            dedup_secrets.append(hit)
    secret_pattern_hits = dedup_secrets

    # Risk & otto-dev profile hits
    do_not_edit_patterns = (dev_profile or {}).get("do_not_edit", [])
    high_risk_patterns = (dev_profile or {}).get("high_risk", [])
    formal_patterns = list((dev_profile or {}).get("formal_watch", [])) + list(BUILTIN_VERIFICATION_PATTERNS)

    file_line_limit = DEFAULT_FILE_LINE_LIMIT
    if dev_profile and dev_profile.get("file_limit"):
        m = re.search(r"\d+", dev_profile["file_limit"][0])
        if m:
            file_line_limit = int(m.group(0))

    do_not_edit_hits: list[str] = []
    high_risk_hits: list[str] = []
    formal_asset_hits: list[str] = []
    file_bloat_hits: list[dict[str, Any]] = []

    total_code_lines = 0
    for rel in all_changed_files:
        if _match_any_glob(rel, do_not_edit_patterns):
            do_not_edit_hits.append(rel)
        if _match_any_glob(rel, high_risk_patterns):
            high_risk_hits.append(rel)
        if _match_any_glob(rel, formal_patterns):
            formal_asset_hits.append(rel)

        ext = Path(rel).suffix.lower()
        is_code = ext not in DATA_OR_DOC_EXTS
        adds, dels, is_bin = numstat_combined.get(rel, (0, 0, False))
        if is_code and not is_bin:
            total_code_lines += adds + dels
            full = root / rel
            if full.is_file() and not full.is_symlink():
                try:
                    raw = full.read_bytes()
                    if b"\x00" not in raw:
                        line_count = len(raw.splitlines())
                        if rel in tree["untracked"] and adds == 0 and dels == 0:
                            total_code_lines += line_count
                        net_growth = adds - dels
                        if rel in tree["untracked"] and line_count > DEFAULT_NEW_FILE_LINE_LIMIT:
                            file_bloat_hits.append({"file": rel, "lines": line_count, "reason": "new_file_bloat"})
                        elif line_count > file_line_limit and net_growth >= GROWTH_NET_LINES_THRESHOLD:
                            file_bloat_hits.append({
                                "file": rel,
                                "lines": line_count,
                                "net_growth": net_growth,
                                "reason": "existing_file_bloat",
                            })
                except OSError:
                    pass

    # Compute Ship risk brake recommendation
    preflight_blockers: list[str] = []
    ship_brake_reasons: list[str] = []

    if in_progress_ops:
        preflight_blockers.append(f"in_progress_git_ops:{','.join(in_progress_ops)}")
    if tree["unmerged"]:
        preflight_blockers.append(f"unmerged_conflicts:{len(tree['unmerged'])}")
    if sensitive_files:
        preflight_blockers.append(f"sensitive_files:{len(sensitive_files)}")
    if secret_pattern_hits:
        preflight_blockers.append(f"secret_pattern_hits:{len(secret_pattern_hits)}")
    if do_not_edit_hits:
        preflight_blockers.append(f"do_not_edit_hit:{len(do_not_edit_hits)}")

    if high_risk_hits:
        ship_brake_reasons.append(f"high_risk_paths:{len(high_risk_hits)}")
    if formal_asset_hits:
        ship_brake_reasons.append(f"verification_or_formal_assets:{len(formal_asset_hits)}")
    if file_bloat_hits:
        ship_brake_reasons.append(f"file_bloat:{len(file_bloat_hits)}")
    if len(all_changed_files) > max_ship_files:
        ship_brake_reasons.append(f"changed_files_gt_{max_ship_files}:{len(all_changed_files)}")
    if total_code_lines > max_ship_lines:
        ship_brake_reasons.append(f"changed_code_lines_gt_{max_ship_lines}:{total_code_lines}")
    if large_files:
        ship_brake_reasons.append(f"large_files:{len(large_files)}")
    if junk_files:
        ship_brake_reasons.append(f"junk_files:{len(junk_files)}")
    if crlf_flip_files:
        ship_brake_reasons.append(f"crlf_whole_file_flip:{len(crlf_flip_files)}")
    if remote_info["platform"] != "github":
        ship_brake_reasons.append(f"non_github_platform:{remote_info['platform']}")
    elif not available_clis["gh"]:
        ship_brake_reasons.append("gh_cli_missing")

    has_publishable = bool(dirty_files or ahead_base > 0)
    if not has_publishable and not preflight_blockers:
        ship_recommendation = "NOTHING_TO_PUBLISH"
    elif preflight_blockers:
        ship_recommendation = "BLOCK_PREFLIGHT"
    elif ship_brake_reasons:
        ship_recommendation = "STOP_AT_PR_AND_REVIEW"
    else:
        ship_recommendation = "AUTO_SHIP_ELIGIBLE"

    merged_branches = (
        list_merged_local_branches(root, base_ref, default_branch, current_branch, worktrees)
        if list_merged
        else []
    )

    return {
        "contract_version": CONTRACT_VERSION,
        "status": "OK",
        "workspace": str(root),
        "repository": {
            "current_branch": current_branch,
            "detached_head": detached_head,
            "head_oid": head_oid,
            "has_commits": has_commits,
            "default_branch": default_branch,
            "base_ref": base_ref,
            "on_default_branch": bool(current_branch and current_branch == default_branch),
            "is_secondary_worktree": is_secondary_worktree,
            "base_checked_out_elsewhere": base_checked_out_elsewhere,
            "in_progress_ops": in_progress_ops,
            "stash_count": stash_count,
            "ahead_of_base": ahead_base,
            "behind_base": behind_base,
            "upstream_ref": upstream_ref,
            "ahead_of_upstream": ahead_upstream,
            "behind_upstream": behind_upstream,
            "unmerged_commits": unmerged_commits,
        },
        "remote": {
            "name": remote,
            "url": remote_url,
            **remote_info,
            "pr_create_url": pr_create_url,
            "available_clis": available_clis,
        },
        "changes": {
            **tree,
            "branch_changed_files": branch_changed_files,
            "all_changed_files": all_changed_files,
            "changed_file_count": len(all_changed_files),
            "changed_code_lines": total_code_lines,
            "has_publishable_changes": has_publishable,
        },
        "hygiene": {
            "sensitive_files": sensitive_files,
            "secret_pattern_hits": secret_pattern_hits,
            "large_files": large_files,
            "junk_files": sorted(set(junk_files)),
            "crlf_flip_files": crlf_flip_files,
        },
        "profile": {
            "otto_dev": dev_profile,
            "ci_workflows": ci_workflows,
            "has_ci_workflows": bool(ci_workflows),
            "validation_manifests": validation_manifests,
        },
        "risk": {
            "do_not_edit_hits": do_not_edit_hits,
            "high_risk_hits": high_risk_hits,
            "formal_asset_hits": formal_asset_hits,
            "file_bloat_hits": file_bloat_hits,
            "preflight_blockers": preflight_blockers,
            "ship_brake_reasons": ship_brake_reasons,
            "ship_recommendation": ship_recommendation,
            "recommend_code_review": ship_recommendation == "STOP_AT_PR_AND_REVIEW"
            and any(
                r.startswith(("high_risk_paths:", "verification_or_formal_assets:", "file_bloat:", "changed_"))
                for r in ship_brake_reasons
            ),
        },
        "merged_local_branches": merged_branches,
    }


def format_human(report: dict[str, Any]) -> str:
    if report.get("status") != "OK":
        return f"[{report.get('status')}] {report.get('detail', '')}"

    repo = report["repository"]
    rem = report["remote"]
    chg = report["changes"]
    hyg = report["hygiene"]
    risk = report["risk"]
    prof = report["profile"]

    lines = [
        f"Workspace : {report['workspace']}",
        f"Branch    : {repo['current_branch'] or '(detached)'} @ {repo['head_oid'] or '(no commits)'} "
        f"(base: {repo['base_ref']}, ahead +{repo['ahead_of_base']} / behind -{repo['behind_base']})",
        f"Worktree  : {'secondary' if repo['is_secondary_worktree'] else 'primary'}"
        + (" [base checked out elsewhere]" if repo["base_checked_out_elsewhere"] else ""),
        f"Remote    : {rem['platform']} ({rem['repo_path'] or rem['url'] or 'none'}) | CLIs: "
        + ", ".join(k for k, v in rem["available_clis"].items() if v)
        if any(rem["available_clis"].values())
        else f"Remote    : {rem['platform']} ({rem['repo_path'] or rem['url'] or 'none'}) | CLIs: none",
        f"Changes   : staged={len(chg['staged'])}, unstaged={len(chg['unstaged'])}, "
        f"untracked={len(chg['untracked'])}, unmerged={len(chg['unmerged'])}, "
        f"total_files={chg['changed_file_count']}, code_lines={chg['changed_code_lines']}",
        f"CI / Prof : ci_workflows={len(prof['ci_workflows'])}, "
        f"otto_dev={prof['otto_dev']['source'] if prof['otto_dev'] else 'none'}",
        f"Ship Gate : {risk['ship_recommendation']}",
    ]
    if risk["preflight_blockers"]:
        lines.append(f"  [BLOCKERS] {', '.join(risk['preflight_blockers'])}")
    if risk["ship_brake_reasons"]:
        lines.append(f"  [BRAKES]   {', '.join(risk['ship_brake_reasons'])}")
    if risk["recommend_code_review"]:
        lines.append("  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.")
    if hyg["crlf_flip_files"]:
        lines.append(f"  [CRLF]     {', '.join(hyg['crlf_flip_files'])}")
    if hyg["junk_files"]:
        lines.append(f"  [JUNK]     {', '.join(hyg['junk_files'])}")
    if report["merged_local_branches"]:
        lines.append(f"  [MERGED]   {', '.join(report['merged_local_branches'])}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only Git preflight check for otto-git (platform, otto-dev profile, hygiene, and ship risk gates)."
    )
    parser.add_argument("--workspace", default=".", help="Target repository directory (default: current directory)")
    parser.add_argument("--base", help="Explicit base branch name (default: auto-detected from remote HEAD)")
    parser.add_argument("--remote", default="origin", help="Remote name to inspect (default: origin)")
    parser.add_argument(
        "--max-file-mb",
        type=float,
        default=DEFAULT_MAX_FILE_MB,
        help=f"Warn when a changed file exceeds this size in MB (default: {DEFAULT_MAX_FILE_MB})",
    )
    parser.add_argument(
        "--max-ship-files",
        type=int,
        default=DEFAULT_MAX_SHIP_FILES,
        help=f"Auto-ship file count brake threshold (default: {DEFAULT_MAX_SHIP_FILES})",
    )
    parser.add_argument(
        "--max-ship-lines",
        type=int,
        default=DEFAULT_MAX_SHIP_LINES,
        help=f"Auto-ship changed code lines brake threshold (default: {DEFAULT_MAX_SHIP_LINES})",
    )
    parser.add_argument(
        "--list-merged-branches",
        action="store_true",
        help="Also list local branches already merged into base (excluding protected/checked-out branches)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    report = collect_preflight(
        Path(args.workspace),
        base=args.base,
        remote=args.remote,
        max_file_mb=args.max_file_mb,
        max_ship_files=args.max_ship_files,
        max_ship_lines=args.max_ship_lines,
        list_merged=args.list_merged_branches,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_human(report))
    if report.get("status") != "OK":
        return 1
    if report["risk"]["preflight_blockers"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
