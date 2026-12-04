#!/usr/bin/env python3
"""Read-only, fail-closed Git preflight inspector for otto-git v1.1.0 (Python 3.10+ stdlib only)."""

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

CONTRACT_VERSION = 2

# Shared schema with otto-code-review (AGENTS.md / CLAUDE.md)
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
DEV_PROFILE_CODE_RE = re.compile(r"`([^`]*)`")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")
DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
FILE_LIMIT_VALUE_RE = re.compile(r"^(\d+)(?:\s*(?:行|lines?))?$", re.IGNORECASE)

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

POLICY_AND_CI_PATTERNS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".gitattributes",
    ".gitmodules",
    ".github/workflows/**",
    ".gitlab-ci.yml",
    ".gitee/workflows/**",
    ".circleci/config.yml",
    "azure-pipelines.yml",
)

LOCKFILE_BASENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "bun.lockb",
    "poetry.lock",
    "uv.lock",
    "cargo.lock",
    "go.sum",
}

# Strictly lowercase for case-insensitive basename matching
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
    "serviceaccountkey.json",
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
)

URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")
LEADING_DOTSLASH_RE = re.compile(r"^(?:\./)+")

DEFAULT_MAX_FILE_MB = 5.0
DEFAULT_MAX_SHIP_FILES = 12
DEFAULT_MAX_SHIP_LINES = 400
DEFAULT_FILE_LINE_LIMIT = 500
DEFAULT_NEW_FILE_LINE_LIMIT = 400
MAX_SCAN_OUTPUT_BYTES = 8 * 1024 * 1024  # 8 MiB hard cap for diff/log scans
MAX_UNTRACKED_SCAN_BYTES = 262_144  # 256 KiB per untracked file


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def sanitize_text(text: str) -> str:
    return URL_CREDS_RE.sub(r"\1***@", text or "")


def run_git_bytes(cwd: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def run_git(cwd: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    proc = run_git_bytes(cwd, *args, timeout=timeout)
    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        sanitize_text(proc.stderr.decode("utf-8", errors="replace")),
    )


def _norm_rel(path: str) -> str:
    return LEADING_DOTSLASH_RE.sub("", path.replace("\\", "/"))


def validate_do_not_edit_pattern(pattern: str) -> str | None:
    """Validate a do-not-edit glob rule against the shared undecidable enumerations."""
    raw = (pattern or "").strip()
    if not raw:
        return "empty_pattern"
    norm_slashes = raw.replace("\\", "/")
    if norm_slashes.startswith("!"):
        return "negated_pattern_unsupported"
    if norm_slashes.startswith("/") or norm_slashes.startswith("~") or DRIVE_PREFIX_RE.match(norm_slashes):
        return "absolute_path"
    if ".." in norm_slashes.split("/"):
        return "parent_traversal"
    norm_rel = LEADING_DOTSLASH_RE.sub("", norm_slashes)
    if not norm_rel or norm_rel == ".":
        return "empty_pattern"
    for seg in norm_rel.split("/"):
        i = 0
        n = len(seg)
        while i < n:
            if seg[i] == "[":
                j = i + 1
                if j < n and seg[j] in {"!", "^"}:
                    j += 1
                if j < n and seg[j] == "]":
                    j += 1
                close = seg.find("]", j)
                if close == -1:
                    return "unclosed_bracket"
                i = close + 1
            else:
                i += 1
    return None


def validate_file_limit_values(values: list[str] | tuple[str, ...]) -> tuple[int, int, list[str]]:
    """Validate optional file_limit values and emit non-blocking diagnostics when invalid."""
    diagnostics: list[str] = []
    for raw in values:
        text = str(raw).strip()
        match = FILE_LIMIT_VALUE_RE.fullmatch(text)
        if match and len(match.group(1)) <= 6:
            val = int(match.group(1))
            if 50 <= val <= 100_000:
                return val, val, diagnostics
        snippet = text[:32] + ("..." if len(text) > 32 else "")
        diagnostics.append(f"invalid_file_limit:{snippet}")
    return DEFAULT_FILE_LINE_LIMIT, DEFAULT_NEW_FILE_LINE_LIMIT, diagnostics


def _match_segments(path_segs: list[str], pat_segs: list[str]) -> bool:
    m, k = len(path_segs), len(pat_segs)
    dp = [False] * (k + 1)
    dp[0] = True
    for j in range(1, k + 1):
        if pat_segs[j - 1] == "**":
            dp[j] = dp[j - 1]
    for i in range(1, m + 1):
        nxt = [False] * (k + 1)
        p_seg = path_segs[i - 1]
        for j in range(1, k + 1):
            q_seg = pat_segs[j - 1]
            if q_seg == "**":
                nxt[j] = nxt[j - 1] or dp[j]
            elif dp[j - 1] and fnmatch.fnmatchcase(p_seg, q_seg):
                nxt[j] = True
        dp = nxt
    return dp[k]


def _match_glob(path: str, pattern: str, *, case_sensitive: bool = True) -> bool:
    if validate_do_not_edit_pattern(pattern) is not None:
        return False
    norm_path = _norm_rel(path)
    norm_pat = _norm_rel(pattern.strip())
    if not norm_pat:
        return False
    if norm_pat.endswith("/"):
        norm_pat += "**"
    if not case_sensitive:
        norm_path = norm_path.casefold()
        norm_pat = norm_pat.casefold()
    path_segs = [seg for seg in norm_path.split("/") if seg]
    pat_segs = [seg for seg in norm_pat.split("/") if seg]
    if not pat_segs:
        return False
    return _match_segments(path_segs, pat_segs)


def _match_any_glob(
    path: str,
    patterns: list[str] | tuple[str, ...],
    *,
    case_sensitive: bool = True,
) -> list[str]:
    return [pat for pat in patterns if _match_glob(path, pat, case_sensitive=case_sensitive)]


MAX_PROFILE_BYTES = 200_000


def _extract_profile_tokens_with_errors(raw_rhs: str, key: str) -> tuple[list[str], list[dict[str, str]]]:
    rhs = raw_rhs.strip()
    if not rhs:
        return [], []
    syntax_errors: list[dict[str, str]] = []
    if key in DEV_PROFILE_GLOB_KEYS:
        pieces: list[str] = []
        buf: list[str] = []
        in_bt = False
        for ch in rhs:
            if ch == "`":
                in_bt = not in_bt
                buf.append(ch)
            elif not in_bt and ch in {",", "，", "、"}:
                pieces.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        pieces.append("".join(buf).strip())

        out: list[str] = []
        for piece in pieces:
            if not piece:
                out.append("")
                continue
            if "`" not in piece:
                out.append(piece)
                continue
            pos = 0
            n = len(piece)
            while pos < n:
                if piece[pos].isspace():
                    pos += 1
                    continue
                if piece[pos] == "`":
                    close = piece.find("`", pos + 1)
                    if close == -1:
                        syntax_errors.append({"pattern": piece[pos:], "reason": "unclosed_backtick"})
                        break
                    out.append(piece[pos + 1 : close].strip())
                    pos = close + 1
                else:
                    next_bt = piece.find("`", pos)
                    if next_bt == -1:
                        bare = piece[pos:].strip()
                        if bare:
                            syntax_errors.append({"pattern": bare, "reason": "unconsumed_bare_text"})
                        break
                    bare = piece[pos:next_bt].strip()
                    if bare:
                        syntax_errors.append({"pattern": bare, "reason": "unconsumed_bare_text"})
                    pos = next_bt
        return out, syntax_errors

    if "`" in rhs:
        if rhs.count("`") % 2 != 0:
            return [], [{"pattern": rhs, "reason": "unclosed_backtick"}]
        spans = DEV_PROFILE_CODE_RE.findall(rhs)
        if spans:
            return [s.strip() for s in spans], []
    return [rhs], []


def _extract_profile_tokens(raw_rhs: str, key: str) -> list[str]:
    tokens, _ = _extract_profile_tokens_with_errors(raw_rhs, key)
    return tokens


def _parse_dev_profile_detailed(text: str, source_name: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    lines = text.lstrip("\ufeff").splitlines()
    level = 0
    start_line = 0
    in_section = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    values: dict[str, list[str]] = {}
    diagnostics: list[str] = []
    invalid_do_not_edit: list[dict[str, str]] = []

    for line_no, line in enumerate(lines, start=1):
        fence_match = FENCE_OPEN_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char, fence_len = marker[0], len(marker)
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and not line[fence_match.end() :].strip()
            ):
                in_fence = False
                fence_char, fence_len = "", 0
            continue
        if in_fence:
            continue

        heading = DEV_PROFILE_HEADING_RE.match(line)
        if heading:
            depth = len(heading.group(1))
            title_lower = heading.group(2).lower()
            is_profile_heading = any(marker in title_lower for marker in DEV_PROFILE_MARKERS)
            if in_section:
                if depth <= level:
                    in_section = False
                    if is_profile_heading:
                        diagnostics.append(f"duplicate_profile_section:{source_name}:{line_no}")
                elif is_profile_heading:
                    diagnostics.append(f"duplicate_profile_section:{source_name}:{line_no}")
                continue
            if start_line:
                if is_profile_heading:
                    diagnostics.append(f"duplicate_profile_section:{source_name}:{line_no}")
                continue
            if is_profile_heading:
                level, start_line, in_section = depth, line_no, True
            continue

        item = DEV_PROFILE_ITEM_RE.match(line) if in_section else None
        if not item:
            continue
        raw_label = re.sub(r"[*`_]", "", item.group(1)).strip()
        key = DEV_PROFILE_KEYS.get(raw_label.lower())
        if not key:
            if raw_label:
                diagnostics.append(f"unknown_profile_key:{raw_label}")
            continue
        tokens, syntax_errors = _extract_profile_tokens_with_errors(item.group(2), key)

        if key == "do_not_edit":
            if not tokens and not syntax_errors:
                invalid_do_not_edit.append({"pattern": "", "reason": "empty_pattern"})
                diagnostics.append("invalid_do_not_edit:empty_pattern")
                continue
            for pat in tokens:
                err = validate_do_not_edit_pattern(pat)
                if err:
                    invalid_do_not_edit.append({"pattern": pat, "reason": err})
                    diag = "invalid_do_not_edit:empty_pattern" if err == "empty_pattern" else f"invalid_do_not_edit:{err}:{pat}"
                    diagnostics.append(diag)
                else:
                    values.setdefault(key, []).append(pat)
            for serr in syntax_errors:
                invalid_do_not_edit.append(serr)
                diagnostics.append(f"invalid_do_not_edit:{serr['reason']}:{serr['pattern']}")
            continue

        for serr in syntax_errors:
            diagnostics.append(f"profile_syntax_error:{key}:{serr['reason']}:{serr['pattern']}")
        non_empty = [tok for tok in tokens if tok]
        if (not tokens and not syntax_errors) or any(not tok for tok in tokens):
            if key == "file_limit":
                diagnostics.append("invalid_file_limit:")
            else:
                diagnostics.append(f"empty_profile_value:{key}")
        if non_empty:
            values.setdefault(key, []).extend(non_empty)

    if not start_line:
        return None, {"diagnostics": [], "invalid_do_not_edit": []}
    if not values and not invalid_do_not_edit:
        diagnostics.append(f"empty_profile_section:{source_name}:{start_line}")
    return {"source": f"{source_name}:{start_line}", **values}, {
        "diagnostics": diagnostics,
        "invalid_do_not_edit": invalid_do_not_edit,
    }


def _parse_dev_profile_text(text: str, source_name: str) -> dict[str, Any] | None:
    profile, _ = _parse_dev_profile_detailed(text, source_name)
    return profile


def _read_bounded_git_blob(root: Path, oid: str, max_bytes: int = MAX_PROFILE_BYTES) -> tuple[str | None, str]:
    try:
        proc = subprocess.Popen(
            ["git", "cat-file", "blob", oid],
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError:
        return None, "read_error"
    assert proc.stdout is not None and proc.stderr is not None
    limit = max_bytes + 1
    chunks: list[bytes] = []
    total = 0
    try:
        while total < limit:
            chunk = proc.stdout.read(min(65_536, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        proc.stdout.close()
        if total > max_bytes:
            proc.stderr.close()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return None, "oversized"
        proc.stderr.read()
        proc.stderr.close()
        rc = proc.wait()
        if rc != 0:
            return None, "read_error"
        return b"".join(chunks).decode("utf-8", errors="replace"), "ok"
    except OSError:
        proc.kill()
        proc.wait()
        return None, "read_error"


def _read_profile_from_ref(root: Path, ref: str, rel_path: str) -> tuple[str | None, str]:
    meta_proc = run_git_bytes(root, "ls-tree", "-z", "-l", ref, "--", rel_path)
    if meta_proc.returncode != 0:
        return None, "read_error"
    entries = [e for e in meta_proc.stdout.split(b"\x00") if e]
    if not entries:
        return None, "missing"
    for entry in entries:
        if b"\t" not in entry:
            continue
        header_b, path_b = entry.split(b"\t", 1)
        if path_b.decode("utf-8", errors="replace") != rel_path:
            continue
        parts = header_b.decode("ascii", errors="replace").split()
        if len(parts) < 4:
            return None, "read_error"
        mode, obj_type, oid, size_str = parts[0], parts[1], parts[2], parts[3]
        if mode == "120000" or obj_type != "blob":
            return None, "missing"
        try:
            size = int(size_str)
        except ValueError:
            return None, "read_error"
        if size > MAX_PROFILE_BYTES:
            return None, "oversized"
        return _read_bounded_git_blob(root, oid, MAX_PROFILE_BYTES)
    return None, "missing"


def _read_profile_from_worktree(path: Path) -> tuple[str | None, str]:
    if not path.exists() or path.is_symlink() or not path.is_file():
        return None, "missing"
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_PROFILE_BYTES + 1)
    except OSError:
        return None, "read_error"
    if len(raw) > MAX_PROFILE_BYTES:
        return None, "oversized"
    return raw.decode("utf-8", errors="replace"), "ok"


def _read_file_from_ref(root: Path, ref: str, rel_path: str) -> str | None:
    text, status = _read_profile_from_ref(root, ref, rel_path)
    return text if status == "ok" else None


def load_dev_profile_with_meta(
    root: Path,
    base_ref: str | None,
    has_commits: bool,
) -> tuple[dict[str, Any] | None, str, list[str], dict[str, Any]]:
    """Load otto-dev profile from trusted base ref first; collect diagnostics, load errors & invalid rules."""
    trust = "none"
    found_profiles: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    load_errors: list[str] = []

    if has_commits and base_ref:
        for name in DEV_PROFILE_FILES:
            text, status = _read_profile_from_ref(root, base_ref, name)
            if status in {"oversized", "read_error"}:
                load_errors.append(f"profile_{status}:{base_ref}:{name}")
            elif text is not None:
                parsed, meta = _parse_dev_profile_detailed(text, f"{base_ref}:{name}")
                if parsed:
                    found_profiles.append((name, parsed, meta))
        if load_errors:
            trust = "trusted_base_ref_incomplete"
        elif found_profiles:
            trust = "trusted_base_ref"

    if not found_profiles and not load_errors:
        for name in DEV_PROFILE_FILES:
            text, status = _read_profile_from_worktree(root / name)
            if status in {"oversized", "read_error"}:
                load_errors.append(f"profile_{status}:{name}")
            elif text is not None:
                parsed, meta = _parse_dev_profile_detailed(text, name)
                if parsed:
                    found_profiles.append((name, parsed, meta))
        if load_errors:
            trust = "untrusted_working_tree_incomplete"
        elif found_profiles:
            trust = "untrusted_working_tree"

    diagnostics: list[str] = list(load_errors)
    invalid_do_not_edit: list[dict[str, str]] = []
    if not found_profiles:
        return None, trust, [], {
            "diagnostics": diagnostics,
            "invalid_do_not_edit": invalid_do_not_edit,
            "load_errors": load_errors,
        }

    for _, _, meta in found_profiles:
        for diag in meta.get("diagnostics", []):
            if diag not in diagnostics:
                diagnostics.append(diag)
        for inv in meta.get("invalid_do_not_edit", []):
            if inv not in invalid_do_not_edit:
                invalid_do_not_edit.append(inv)

    if len(found_profiles) == 1:
        merged = found_profiles[0][1]
        conflicts: list[str] = []
    else:
        conflicts = []
        merged = {"source": ", ".join(p["source"] for _, p, _ in found_profiles)}
        all_keys: set[str] = set()
        for _, prof, _ in found_profiles:
            all_keys.update(k for k in prof if k != "source")

        for key in sorted(all_keys):
            per_file = [(name, prof.get(key, [])) for name, prof, _ in found_profiles if prof.get(key)]
            if not per_file:
                continue
            if key in DEV_PROFILE_GLOB_KEYS:
                combined: list[str] = []
                for _, vals in per_file:
                    for v in vals:
                        if v not in combined:
                            combined.append(v)
                merged[key] = combined
            else:
                merged[key] = per_file[0][1]
                if len(per_file) > 1 and per_file[0][1] != per_file[1][1]:
                    conflicts.append(f"profile_conflict:{key}({per_file[0][0]}!={per_file[1][0]})")

    if merged.get("file_limit"):
        _, _, fl_diags = validate_file_limit_values(merged["file_limit"])
        for diag in fl_diags:
            if diag not in diagnostics:
                diagnostics.append(diag)

    return merged, trust, conflicts, {
        "diagnostics": diagnostics,
        "invalid_do_not_edit": invalid_do_not_edit,
        "load_errors": load_errors,
    }


def load_dev_profile_trusted(
    root: Path,
    base_ref: str | None,
    has_commits: bool,
) -> tuple[dict[str, Any] | None, str, list[str]]:
    """Backwards-compatible 3-tuple wrapper around load_dev_profile_with_meta."""
    merged, trust, conflicts, _ = load_dev_profile_with_meta(root, base_ref, has_commits)
    return merged, trust, conflicts


def parse_remote_url(url: str) -> dict[str, Any]:
    raw = (url or "").strip()
    if not raw:
        return {"platform": "none", "host": "", "repo_path": "", "host_qualified_repo": "", "web_base": "", "sanitized_url": ""}

    sanitized = sanitize_text(raw)
    host = ""
    repo_path = ""
    scheme = "https"

    scp_match = re.match(r"^(?:[^@]+@)?([^:/]+):(.+)$", raw)
    if "://" not in raw and scp_match:
        host = scp_match.group(1).strip()
        repo_path = scp_match.group(2).strip()
    else:
        try:
            parsed = urllib.parse.urlsplit(raw)
        except ValueError:
            return {"platform": "invalid", "host": "", "repo_path": "", "host_qualified_repo": "", "web_base": "", "sanitized_url": sanitized}
        if parsed.hostname:
            host = parsed.hostname
            repo_path = parsed.path.lstrip("/")
            if parsed.scheme in {"http", "https"}:
                scheme = parsed.scheme
            if parsed.port and parsed.scheme in {"http", "https"}:
                host = f"{host}:{parsed.port}"
        else:
            return {"platform": "local", "host": "", "repo_path": sanitized, "host_qualified_repo": "", "web_base": "", "sanitized_url": sanitized}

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
    else:
        platform = "generic"

    web_base = f"{scheme}://{host}/{repo_path}" if host and repo_path else ""
    host_qualified = f"{host_only}/{repo_path}" if host_only and repo_path else ""
    return {
        "platform": platform,
        "host": host,
        "repo_path": repo_path,
        "host_qualified_repo": host_qualified,
        "web_base": web_base,
        "sanitized_url": sanitized,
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
    # Do not fabricate a PR creation URL for unknown generic hosts
    return ""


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
    proc = run_git_bytes(root, "worktree", "list", "--porcelain", "-z")
    if proc.returncode != 0:
        return []
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for token_b in proc.stdout.split(b"\0"):
        token = token_b.decode("utf-8", errors="replace")
        if not token:
            if current:
                entries.append(current)
                current = {}
            continue
        if token.startswith("worktree "):
            current["path"] = token[len("worktree "):]
        elif token.startswith("HEAD "):
            current["head"] = token[len("HEAD "):]
        elif token.startswith("branch "):
            ref = token[len("branch "):]
            current["branch"] = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        elif token == "detached":
            current["detached"] = True
        elif token == "bare":
            current["bare"] = True
    if current:
        entries.append(current)
    return entries


def parse_porcelain_z_bytes(raw: bytes) -> dict[str, list[str]]:
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    unmerged: list[str] = []
    rename_pairs: list[tuple[str, str]] = []

    tokens = raw.split(b"\0")
    i = 0
    while i < len(tokens):
        entry_b = tokens[i]
        i += 1
        if len(entry_b) < 4:
            continue
        xy = entry_b[:2].decode("ascii", errors="replace")
        path = entry_b[3:].decode("utf-8", errors="replace")
        x, y = xy[0], xy[1]

        old_path: str | None = None
        if x in {"R", "C"} or y in {"R", "C"}:
            if i < len(tokens):
                old_path = tokens[i].decode("utf-8", errors="replace")
                i += 1
                if old_path:
                    rename_pairs.append((old_path, path))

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
            if old_path:
                staged.append(old_path)
        if y != " ":
            unstaged.append(path)
            if old_path and x == " ":
                unstaged.append(old_path)

    return {
        "staged": sorted(set(staged)),
        "unstaged": sorted(set(unstaged)),
        "untracked": sorted(set(untracked)),
        "unmerged": sorted(set(unmerged)),
    }


def resolve_base_ref(root: Path, remote: str, explicit_base: str | None) -> tuple[str, str, bool]:
    """Return (short_base_name, resolved_ref, base_resolved). Never silently guesses current branch."""
    if explicit_base is not None:
        if not explicit_base.strip() or explicit_base.startswith("-") or any(ch.isspace() or ch == "\x00" for ch in explicit_base):
            return explicit_base, "", False
        for ref_check, ref_name in (
            (f"refs/remotes/{remote}/{explicit_base}", f"{remote}/{explicit_base}"),
            (f"refs/heads/{explicit_base}", explicit_base),
            (explicit_base, explicit_base),
        ):
            if run_git(root, "rev-parse", "--verify", "--quiet", f"{ref_check}^{{commit}}").returncode == 0:
                return explicit_base, ref_name, True
        return explicit_base, "", False

    sym = run_git(root, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    if sym.returncode == 0 and sym.stdout.strip():
        ref = sym.stdout.strip()
        short = ref[len(remote) + 1:] if ref.startswith(f"{remote}/") else ref
        return short, ref, True

    for candidate in ("main", "master"):
        if run_git(root, "show-ref", "--verify", "--quiet", f"refs/remotes/{remote}/{candidate}").returncode == 0:
            return candidate, f"{remote}/{candidate}", True

    for candidate in ("main", "master"):
        if run_git(root, "show-ref", "--verify", "--quiet", f"refs/heads/{candidate}").returncode == 0:
            return candidate, candidate, True

    return "", "", False


def count_ahead_behind(root: Path, left_ref: str, right_ref: str = "HEAD") -> tuple[int, int] | None:
    proc = run_git(root, "rev-list", "--left-right", "--count", f"{left_ref}...{right_ref}")
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[1]), int(parts[0])  # (ahead, behind)
    except ValueError:
        return None


def parse_numstat_z(raw: bytes) -> dict[str, tuple[int, int, bool]]:
    """Parse `git diff --numstat -z` accurately, preserving renames and special characters."""
    result: dict[str, tuple[int, int, bool]] = {}
    tokens = raw.split(b"\0")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        parts = tok.split(b"\t", 2)
        if len(parts) < 3:
            continue
        add_b, del_b, path_b = parts
        is_bin = add_b == b"-" or del_b == b"-"
        adds = 0 if is_bin else int(add_b.decode("ascii", errors="replace") or "0")
        dels = 0 if is_bin else int(del_b.decode("ascii", errors="replace") or "0")
        if path_b == b"":
            # Rename in -z format: next two NUL-separated tokens are old_path, new_path
            if i + 1 < len(tokens):
                old_p = tokens[i].decode("utf-8", errors="replace")
                new_p = tokens[i + 1].decode("utf-8", errors="replace")
                i += 2
                result[new_p] = (adds, dels, is_bin)
                if old_p and old_p not in result:
                    result[old_p] = (0, 0, is_bin)
        else:
            path = path_b.decode("utf-8", errors="replace")
            result[path] = (adds, dels, is_bin)
    return result


def is_sensitive_filename(path: str) -> str | None:
    norm = _norm_rel(path)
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


def scan_patch_added_lines(diff_text: str, scope: str) -> list[dict[str, Any]]:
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
                    hits.append({"scope": scope, "file": current_file, "line": line_no, "rule": rule_name})
                    break
            line_no += 1
        elif not line.startswith("-"):
            line_no += 1
    return hits


def scan_untracked_file(root: Path, rel_path: str) -> tuple[list[dict[str, Any]], str | None]:
    full = root / rel_path
    if not full.is_file() or full.is_symlink():
        return [], None
    try:
        size = full.stat().st_size
        if size > MAX_UNTRACKED_SCAN_BYTES:
            return [], f"untracked_exceeds_scan_cap:{rel_path}"
        raw = full.read_bytes()
    except OSError:
        return [], f"untracked_read_error:{rel_path}"
    if b"\x00" in raw:
        return [], None
    text = raw.decode("utf-8", errors="replace")
    hits: list[dict[str, Any]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in SECRET_CONTENT_PATTERNS:
            if pattern.search(line):
                hits.append({"scope": "untracked", "file": rel_path, "line": idx, "rule": rule_name})
                break
    return hits, None


def inspect_staged_blobs(
    root: Path,
    staged_paths: list[str],
    max_file_bytes: int,
) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """Inspect actual index blob sizes and gitlink (160000) submodules."""
    if not staged_paths:
        return [], [], None
    ls_proc = run_git_bytes(root, "ls-files", "-s", "-z", "--", *staged_paths)
    if ls_proc.returncode != 0:
        return [], [], "staged_ls_files_failed"

    blobs_to_check: list[tuple[str, str]] = []
    submodules: list[str] = []
    for entry_b in ls_proc.stdout.split(b"\0"):
        if not entry_b or b"\t" not in entry_b:
            continue
        meta_b, path_b = entry_b.split(b"\t", 1)
        parts = meta_b.decode("ascii", errors="replace").split()
        if len(parts) < 2:
            continue
        mode, oid = parts[0], parts[1]
        path = path_b.decode("utf-8", errors="replace")
        if mode == "160000":
            submodules.append(path)
        else:
            blobs_to_check.append((oid, path))

    if not blobs_to_check:
        return [], sorted(set(submodules)), None

    stdin_data = "".join(f"{oid}\n" for oid, _ in blobs_to_check).encode("ascii")
    cat_proc = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectsize)"],
        cwd=str(root),
        input=stdin_data,
        capture_output=True,
        timeout=30,
    )
    if cat_proc.returncode != 0:
        return [], sorted(set(submodules)), "staged_blob_size_check_failed"

    large: list[dict[str, Any]] = []
    size_lines = cat_proc.stdout.decode("ascii", errors="replace").splitlines()
    for (_, path), sz_line in zip(blobs_to_check, size_lines):
        try:
            sz = int(sz_line.strip())
        except ValueError:
            continue
        if sz > max_file_bytes:
            large.append({"scope": "staged", "file": path, "size_mb": round(sz / (1024 * 1024), 2)})
    return large, sorted(set(submodules)), None


def inspect_push_history_objects(
    root: Path,
    base_ref: str,
    max_file_bytes: int,
) -> tuple[list[dict[str, Any]], list[str], list[str], str | None]:
    """Scan all commits in base_ref..HEAD for secrets, large blobs, touched filenames, and submodules."""
    # 1. All touched filenames across every commit in base_ref..HEAD (--no-renames preserves old_path)
    names_proc = run_git_bytes(root, "log", "--no-renames", "--name-only", "-z", "--format=", f"{base_ref}..HEAD")
    if names_proc.returncode != 0:
        return [], [], [], "push_history_names_failed"
    touched_files = sorted({
        tok.decode("utf-8", errors="replace").strip("\n")
        for tok in names_proc.stdout.split(b"\0")
        if tok.strip(b"\n")
    })

    # 2. Every commit patch for secrets (catches add-then-delete inside unpushed history)
    patch_proc = run_git_bytes(
        root, "log", "-p", "--no-color", "--no-ext-diff", "--unified=0", f"{base_ref}..HEAD"
    )
    if patch_proc.returncode != 0:
        return [], touched_files, [], "push_history_patch_failed"
    incomplete_reason: str | None = None
    raw_patch = patch_proc.stdout
    if len(raw_patch) > MAX_SCAN_OUTPUT_BYTES:
        raw_patch = raw_patch[:MAX_SCAN_OUTPUT_BYTES]
        incomplete_reason = "push_history_patch_exceeds_scan_cap"
    secret_hits = scan_patch_added_lines(raw_patch.decode("utf-8", errors="replace"), "push_history")

    # 3. All blob object sizes & gitlinks introduced in base_ref..HEAD
    rev_proc = run_git_bytes(root, "rev-list", "--objects", f"{base_ref}..HEAD")
    if rev_proc.returncode != 0:
        return secret_hits, touched_files, [], "push_history_revlist_failed"

    cat_proc = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objecttype) %(objectsize) %(rest)"],
        cwd=str(root),
        input=rev_proc.stdout,
        capture_output=True,
        timeout=30,
    )
    if cat_proc.returncode != 0:
        return secret_hits, touched_files, [], "push_history_blob_check_failed"

    large_blobs: list[dict[str, Any]] = []
    for line in cat_proc.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split(" ", 2)
        if len(parts) < 3 or parts[0] != "blob":
            continue
        try:
            sz = int(parts[1])
        except ValueError:
            continue
        if sz > max_file_bytes:
            large_blobs.append({"scope": "push_history", "file": parts[2], "size_mb": round(sz / (1024 * 1024), 2)})

    # 4. Check submodule gitlinks in diff base_ref..HEAD
    raw_diff = run_git_bytes(root, "diff", "--raw", "-z", f"{base_ref}..HEAD")
    submodules: list[str] = []
    if raw_diff.returncode == 0:
        tokens = raw_diff.stdout.split(b"\0")
        i = 0
        while i + 1 < len(tokens):
            meta = tokens[i].decode("ascii", errors="replace")
            path = tokens[i + 1].decode("utf-8", errors="replace")
            i += 2
            if "160000" in meta:
                submodules.append(path)

    return secret_hits, touched_files, large_blobs + [{"submodule": s} for s in sorted(set(submodules))], incomplete_reason


def detect_eol_and_whitespace_diffs(
    root: Path,
    staged: list[str],
    unstaged: list[str],
    has_commits: bool,
) -> tuple[list[str], list[str]]:
    """Distinguish verified EOL mismatches (via git ls-files --eol) from generic whitespace-only diffs."""
    eol_mismatch: list[str] = []
    whitespace_only: list[str] = []
    candidates = sorted(set(staged + unstaged))
    if not has_commits or not candidates:
        return eol_mismatch, whitespace_only

    ns_raw_p = run_git_bytes(root, "diff", "--numstat", "-z", "HEAD")
    ns_w_p = run_git_bytes(root, "diff", "-w", "--numstat", "-z", "HEAD")
    if ns_raw_p.returncode != 0 or ns_w_p.returncode != 0:
        return eol_mismatch, whitespace_only

    ns_raw = parse_numstat_z(ns_raw_p.stdout)
    ns_w = parse_numstat_z(ns_w_p.stdout)

    eol_map: dict[str, tuple[str, str]] = {}
    eol_p = run_git_bytes(root, "ls-files", "--eol", "-z", "--", *candidates)
    if eol_p.returncode == 0:
        for entry_b in eol_p.stdout.split(b"\0"):
            if not entry_b or b"\t" not in entry_b:
                continue
            meta_b, path_b = entry_b.split(b"\t", 1)
            meta = meta_b.decode("ascii", errors="replace").split()
            i_eol = next((m[2:] for m in meta if m.startswith("i/")), "")
            w_eol = next((m[2:] for m in meta if m.startswith("w/")), "")
            eol_map[path_b.decode("utf-8", errors="replace")] = (i_eol, w_eol)

    for path, (adds, dels, is_bin) in ns_raw.items():
        if is_bin or (adds + dels) < 10:
            continue
        w_adds, w_dels, _ = ns_w.get(path, (0, 0, False))
        if w_adds == 0 and w_dels == 0:
            i_eol, w_eol = eol_map.get(path, ("", ""))
            if i_eol and w_eol and i_eol != w_eol and "crlf" in (i_eol, w_eol):
                eol_mismatch.append(path)
            else:
                whitespace_only.append(path)

    return sorted(set(eol_mismatch)), sorted(set(whitespace_only))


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
    """List local branches verified as strict ancestors of explicit base_ref (never relies on upstream guess)."""
    if not base_ref:
        return []
    refs_proc = run_git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    if refs_proc.returncode != 0:
        return []
    protected = {default_branch, current_branch}
    for wt in worktrees:
        if wt.get("branch"):
            protected.add(wt["branch"])

    merged: list[str] = []
    for branch in (ln.strip() for ln in refs_proc.stdout.splitlines() if ln.strip()):
        if branch in protected:
            continue
        anc = run_git(root, "merge-base", "--is-ancestor", f"refs/heads/{branch}", base_ref)
        if anc.returncode == 0:
            merged.append(branch)
    return sorted(merged)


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
    if not target.exists():
        return {
            "contract_version": CONTRACT_VERSION,
            "status": "ERROR",
            "workspace": str(target),
            "detail": "workspace path does not exist",
        }

    if not remote or remote.startswith("-") or any(ch.isspace() or ch == "\x00" for ch in remote):
        return {
            "contract_version": CONTRACT_VERSION,
            "status": "ERROR",
            "workspace": str(target),
            "detail": f"invalid remote name: {remote!r}",
        }
    if base is not None and (not base.strip() or base.startswith("-") or any(ch.isspace() or ch == "\x00" for ch in base)):
        return {
            "contract_version": CONTRACT_VERSION,
            "status": "ERROR",
            "workspace": str(target),
            "detail": f"invalid base ref (must not start with '-'): {base!r}",
        }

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
    head_proc = run_git(root, "rev-parse", "HEAD")
    has_commits = head_proc.returncode == 0 and bool(head_proc.stdout.strip())
    head_oid_full = head_proc.stdout.strip() if has_commits else ""
    detached_head = has_commits and not current_branch

    worktrees = list_worktrees(root)
    default_branch, base_ref, base_resolved = resolve_base_ref(root, remote, base)
    base_checked_out_elsewhere = bool(
        default_branch
        and any(
            wt.get("branch") == default_branch and Path(wt.get("path", "")).resolve() != root
            for wt in worktrees
            if wt.get("path")
        )
    )

    # Remote fetch & push URLs (sanitized)
    fetch_url_proc = run_git(root, "remote", "get-url", remote)
    push_url_proc = run_git(root, "remote", "get-url", "--push", remote)
    raw_fetch_url = fetch_url_proc.stdout.strip() if fetch_url_proc.returncode == 0 else ""
    raw_push_url = push_url_proc.stdout.strip() if push_url_proc.returncode == 0 else raw_fetch_url
    remote_info = parse_remote_url(raw_fetch_url)
    push_remote_info = parse_remote_url(raw_push_url)
    available_clis = {
        "gh": bool(shutil.which("gh")),
        "glab": bool(shutil.which("glab")),
        "tea": bool(shutil.which("tea")),
        "vercel": bool(shutil.which("vercel")),
    }
    pr_create_url = build_pr_create_url(remote_info, default_branch, current_branch) if base_resolved else ""

    # Fail-closed status probe
    status_proc = run_git_bytes(root, "-c", "core.quotePath=false", "status", "--porcelain=v1", "-z", "-uall")
    if status_proc.returncode != 0:
        return {
            "contract_version": CONTRACT_VERSION,
            "status": "ERROR",
            "workspace": str(root),
            "detail": f"git status failed: {sanitize_text(status_proc.stderr.decode('utf-8', errors='replace')).strip()}",
        }
    tree = parse_porcelain_z_bytes(status_proc.stdout)
    dirty_files = sorted(set(tree["staged"] + tree["unstaged"] + tree["untracked"] + tree["unmerged"]))

    # Ahead / behind base
    ahead_base = 0
    behind_base = 0
    unmerged_commits: list[str] = []
    if has_commits and base_resolved:
        ab = count_ahead_behind(root, base_ref, "HEAD")
        if ab is not None:
            ahead_base, behind_base = ab
        if ahead_base > 0:
            log_p = run_git(root, "log", "--oneline", f"{base_ref}..HEAD", "-n", "30")
            if log_p.returncode == 0:
                unmerged_commits = [ln.strip() for ln in log_p.stdout.splitlines() if ln.strip()]

    # Upstream tracking
    ahead_upstream = 0
    behind_upstream = 0
    upstream_ref = ""
    up_proc = run_git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up_proc.returncode == 0 and up_proc.stdout.strip():
        upstream_ref = up_proc.stdout.strip()
        uab = count_ahead_behind(root, upstream_ref, "HEAD")
        if uab is not None:
            ahead_upstream, behind_upstream = uab

    stash_proc = run_git(root, "stash", "list")
    stash_count = len([ln for ln in stash_proc.stdout.splitlines() if ln.strip()]) if stash_proc.returncode == 0 else 0

    # Trusted otto-dev profile (base_ref if resolved, else HEAD when base omitted)
    profile_trust_ref = base_ref if base_resolved else ("HEAD" if (has_commits and base is None) else None)
    dev_profile, profile_trust, profile_conflicts, profile_meta = load_dev_profile_with_meta(
        root, profile_trust_ref, has_commits
    )
    profile_diagnostics: list[str] = list(profile_meta.get("diagnostics", []))
    profile_load_errors: list[str] = list(profile_meta.get("load_errors", []))
    if base is not None and not base_resolved and "explicit_base_unresolved" not in profile_diagnostics:
        profile_diagnostics.append("explicit_base_unresolved")
    invalid_do_not_edit: list[dict[str, str]] = list(profile_meta.get("invalid_do_not_edit", []))
    ci_workflows = discover_ci_workflows(root)
    validation_manifests = [name for name in VALIDATION_MANIFESTS if (root / name).is_file()]

    scan_incomplete: list[str] = []
    max_file_bytes = int(max_file_mb * 1024 * 1024)

    # --- OBJECT 1: Commit scope (actual staged index) ---
    staged_secret_hits: list[dict[str, Any]] = []
    if tree["staged"]:
        staged_diff_p = run_git_bytes(root, "diff", "--cached", "--no-color", "--no-ext-diff", "--unified=0")
        if staged_diff_p.returncode != 0:
            scan_incomplete.append("staged_diff_failed")
        else:
            raw_s = staged_diff_p.stdout
            if len(raw_s) > MAX_SCAN_OUTPUT_BYTES:
                raw_s = raw_s[:MAX_SCAN_OUTPUT_BYTES]
                scan_incomplete.append("staged_diff_exceeds_scan_cap")
            staged_secret_hits = scan_patch_added_lines(raw_s.decode("utf-8", errors="replace"), "staged")

    staged_large_blobs, staged_submodules, staged_blob_err = inspect_staged_blobs(root, tree["staged"], max_file_bytes)
    if staged_blob_err:
        scan_incomplete.append(staged_blob_err)

    # --- OBJECT 2: Push history scope (base_ref..HEAD every commit & blob) ---
    push_secret_hits: list[dict[str, Any]] = []
    push_touched_files: list[str] = []
    push_large_blobs: list[dict[str, Any]] = []
    push_submodules: list[str] = []
    if has_commits and base_resolved and ahead_base > 0:
        p_sec, p_files, p_objs, p_err = inspect_push_history_objects(root, base_ref, max_file_bytes)
        push_secret_hits = p_sec
        push_touched_files = p_files
        for item in p_objs:
            if "submodule" in item:
                push_submodules.append(item["submodule"])
            else:
                push_large_blobs.append(item)
        if p_err:
            scan_incomplete.append(p_err)

    # --- OBJECT 3: Working tree advisories (unstaged & untracked) ---
    wt_secret_hits: list[dict[str, Any]] = []
    if has_commits and tree["unstaged"]:
        u_diff_p = run_git_bytes(root, "diff", "--no-color", "--no-ext-diff", "--unified=0")
        if u_diff_p.returncode != 0:
            scan_incomplete.append("unstaged_diff_failed")
        else:
            raw_u = u_diff_p.stdout
            if len(raw_u) > MAX_SCAN_OUTPUT_BYTES:
                raw_u = raw_u[:MAX_SCAN_OUTPUT_BYTES]
                scan_incomplete.append("unstaged_diff_exceeds_scan_cap")
            wt_secret_hits.extend(scan_patch_added_lines(raw_u.decode("utf-8", errors="replace"), "unstaged"))

    wt_large_files: list[dict[str, Any]] = []
    for rel in tree["untracked"]:
        hits, cap_err = scan_untracked_file(root, rel)
        wt_secret_hits.extend(hits)
        if cap_err:
            scan_incomplete.append(cap_err)
        full = root / rel
        if full.is_file() and not full.is_symlink():
            try:
                sz = full.stat().st_size
                if sz > max_file_bytes:
                    wt_large_files.append({"scope": "untracked", "file": rel, "size_mb": round(sz / (1024 * 1024), 2)})
            except OSError:
                pass

    # Combine unique secret hits and large objects
    all_secret_hits: list[dict[str, Any]] = []
    seen_sec: set[tuple[str, str, int, str]] = set()
    for hit in staged_secret_hits + push_secret_hits + wt_secret_hits:
        key = (hit["scope"], hit["file"], int(hit["line"]), hit["rule"])
        if key not in seen_sec:
            seen_sec.add(key)
            all_secret_hits.append(hit)

    all_large_files = staged_large_blobs + push_large_blobs + wt_large_files
    submodule_hits = sorted(set(staged_submodules + push_submodules))

    # Candidate changed files for risk & hygiene assessment
    all_changed_files = sorted(set(dirty_files + push_touched_files))
    sensitive_files: list[dict[str, str]] = []
    junk_files: list[str] = []
    for rel in all_changed_files:
        sens = is_sensitive_filename(rel)
        if sens:
            sensitive_files.append({"file": rel, "reason": sens})
        if _match_any_glob(rel, JUNK_PATH_PATTERNS):
            junk_files.append(rel)

    eol_mismatch_files, whitespace_only_files = detect_eol_and_whitespace_diffs(
        root, tree["staged"], tree["unstaged"], has_commits
    )

    # Accurate churn count (added + deleted across candidate diff vs base_ref, or staged/untracked if no base)
    total_churn_lines = 0
    diff_numstat: dict[str, tuple[int, int, bool]] = {}
    if has_commits and base_resolved:
        ns_p = run_git_bytes(root, "diff", "--numstat", "-z", base_ref)
        if ns_p.returncode == 0:
            diff_numstat = parse_numstat_z(ns_p.stdout)
        else:
            scan_incomplete.append("base_diff_numstat_failed")
    elif has_commits:
        ns_p = run_git_bytes(root, "diff", "--numstat", "-z", "HEAD")
        if ns_p.returncode == 0:
            diff_numstat = parse_numstat_z(ns_p.stdout)
    elif tree["staged"]:
        ns_p = run_git_bytes(root, "diff", "--cached", "--numstat", "-z")
        if ns_p.returncode == 0:
            diff_numstat = parse_numstat_z(ns_p.stdout)

    for path, (adds, dels, is_bin) in diff_numstat.items():
        if is_bin or Path(path).name.lower() in LOCKFILE_BASENAMES:
            continue
        total_churn_lines += adds + dels

    for rel in tree["untracked"]:
        if Path(rel).name.lower() in LOCKFILE_BASENAMES:
            continue
        full = root / rel
        if full.is_file() and not full.is_symlink():
            try:
                raw = full.read_bytes()
                if b"\x00" not in raw:
                    total_churn_lines += len(raw.splitlines())
            except OSError:
                pass

    # Risk evaluation from trusted policy
    if profile_trust in {"trusted_base_ref", "trusted_base_ref_incomplete"} and any(f in DEV_PROFILE_FILES for f in all_changed_files):
        if "working_tree_profile_modified" not in profile_diagnostics:
            profile_diagnostics.append("working_tree_profile_modified")

    do_not_edit_patterns = (dev_profile or {}).get("do_not_edit", [])
    high_risk_patterns = (dev_profile or {}).get("high_risk", [])
    formal_patterns = list((dev_profile or {}).get("formal_watch", [])) + list(BUILTIN_VERIFICATION_PATTERNS)

    do_not_edit_hits = [f for f in all_changed_files if _match_any_glob(f, do_not_edit_patterns, case_sensitive=False)]
    high_risk_hits = [f for f in all_changed_files if _match_any_glob(f, high_risk_patterns, case_sensitive=True)]
    formal_asset_hits = [f for f in all_changed_files if _match_any_glob(f, formal_patterns, case_sensitive=True)]
    policy_or_ci_hits = sorted(set(
        [f for f in all_changed_files if _match_any_glob(f, POLICY_AND_CI_PATTERNS)] + submodule_hits
    ))

    # Blockers, Risk Brakes (code/security), and Capability Limits (platform)
    preflight_blockers: list[str] = []
    risk_brakes: list[str] = []
    capability_limits: list[str] = []

    if in_progress_ops:
        preflight_blockers.append(f"in_progress_git_ops:{','.join(in_progress_ops)}")
    if tree["unmerged"]:
        preflight_blockers.append(f"unmerged_conflicts:{len(tree['unmerged'])}")
    if sensitive_files:
        preflight_blockers.append(f"sensitive_files:{len(sensitive_files)}")
    if all_secret_hits:
        preflight_blockers.append(f"secret_pattern_hits:{len(all_secret_hits)}")
    if invalid_do_not_edit:
        preflight_blockers.append(f"invalid_do_not_edit:{len(invalid_do_not_edit)}")
    if profile_load_errors:
        preflight_blockers.append(f"profile_incomplete:{len(profile_load_errors)}")
    if do_not_edit_hits:
        preflight_blockers.append(f"do_not_edit_hit:{len(do_not_edit_hits)}")
    if scan_incomplete:
        preflight_blockers.append(f"scan_incomplete:{len(scan_incomplete)}")

    if not has_commits:
        risk_brakes.append("initial_repo_no_commits")
    if detached_head:
        risk_brakes.append("detached_head")
    if not base_resolved and has_commits:
        risk_brakes.append("base_ref_unresolved")
    if profile_trust in {"untrusted_working_tree", "untrusted_working_tree_incomplete"}:
        risk_brakes.append("untrusted_dev_profile")
    if profile_conflicts:
        risk_brakes.extend(profile_conflicts)
    if policy_or_ci_hits:
        risk_brakes.append(f"policy_ci_or_submodule:{len(policy_or_ci_hits)}")
    if high_risk_hits:
        risk_brakes.append(f"high_risk_paths:{len(high_risk_hits)}")
    if formal_asset_hits:
        risk_brakes.append(f"verification_or_formal_assets:{len(formal_asset_hits)}")
    if len(all_changed_files) > max_ship_files:
        risk_brakes.append(f"changed_files_gt_{max_ship_files}:{len(all_changed_files)}")
    if total_churn_lines > max_ship_lines:
        risk_brakes.append(f"changed_lines_gt_{max_ship_lines}:{total_churn_lines}")
    if all_large_files:
        risk_brakes.append(f"large_files:{len(all_large_files)}")
    if junk_files:
        risk_brakes.append(f"junk_files:{len(junk_files)}")
    if eol_mismatch_files:
        risk_brakes.append(f"eol_mismatch:{len(eol_mismatch_files)}")

    if remote_info["platform"] != "github":
        capability_limits.append(f"non_github_platform:{remote_info['platform']}")
    elif not available_clis["gh"]:
        capability_limits.append("gh_cli_missing")

    has_publishable = bool(dirty_files or ahead_base > 0)
    if preflight_blockers:
        ship_recommendation = "SCAN_INCOMPLETE" if scan_incomplete and len(preflight_blockers) == 1 else "BLOCK_PREFLIGHT"
    elif not has_publishable:
        ship_recommendation = "NOTHING_TO_PUBLISH"
    elif risk_brakes or capability_limits:
        ship_recommendation = "STOP_AT_PR_AND_REVIEW"
    else:
        ship_recommendation = "AUTO_SHIP_ELIGIBLE"

    merged_branches = (
        list_merged_local_branches(root, base_ref, default_branch, current_branch, worktrees)
        if list_merged and base_resolved
        else []
    )

    return {
        "contract_version": CONTRACT_VERSION,
        "status": "OK",
        "workspace": str(root),
        "repository": {
            "current_branch": current_branch,
            "detached_head": detached_head,
            "head_oid": head_oid_full,
            "has_commits": has_commits,
            "default_branch": default_branch,
            "base_ref": base_ref,
            "base_resolved": base_resolved,
            "on_default_branch": bool(current_branch and default_branch and current_branch == default_branch),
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
            "url": remote_info["sanitized_url"],
            "push_url": push_remote_info["sanitized_url"],
            "push_url_differs": push_remote_info["sanitized_url"] != remote_info["sanitized_url"],
            "platform": remote_info["platform"],
            "host": remote_info["host"],
            "repo_path": remote_info["repo_path"],
            "host_qualified_repo": remote_info["host_qualified_repo"],
            "web_base": remote_info["web_base"],
            "pr_create_url": pr_create_url,
            "available_clis": available_clis,
        },
        "changes": {
            **tree,
            "has_preexisting_staged": bool(tree["staged"]),
            "push_history_files": push_touched_files,
            "all_changed_files": all_changed_files,
            "changed_file_count": len(all_changed_files),
            "changed_churn_lines": total_churn_lines,
            "has_publishable_changes": has_publishable,
        },
        "hygiene": {
            "sensitive_files": sensitive_files,
            "secret_pattern_hits": all_secret_hits,
            "large_files": all_large_files,
            "junk_files": sorted(set(junk_files)),
            "eol_mismatch_files": eol_mismatch_files,
            "whitespace_only_files": whitespace_only_files,
            "scan_incomplete": scan_incomplete,
        },
        "profile": {
            "otto_dev": dev_profile,
            "profile_trust": profile_trust,
            "profile_conflicts": profile_conflicts,
            "profile_diagnostics": profile_diagnostics,
            "invalid_do_not_edit": invalid_do_not_edit,
            "ci_workflows": ci_workflows,
            "has_ci_workflows": bool(ci_workflows),
            "validation_manifests": validation_manifests,
        },
        "risk": {
            "do_not_edit_hits": do_not_edit_hits,
            "invalid_do_not_edit": invalid_do_not_edit,
            "high_risk_hits": high_risk_hits,
            "policy_or_ci_hits": policy_or_ci_hits,
            "formal_asset_hits": formal_asset_hits,
            "submodule_hits": submodule_hits,
            "preflight_blockers": preflight_blockers,
            "risk_brakes": risk_brakes,
            "capability_limits": capability_limits,
            "ship_recommendation": ship_recommendation,
            "recommend_code_review": bool(risk_brakes) and ship_recommendation == "STOP_AT_PR_AND_REVIEW",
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

    clis = ", ".join(k for k, v in rem["available_clis"].items() if v) or "none"
    lines = [
        f"Workspace : {report['workspace']}",
        f"Branch    : {repo['current_branch'] or '(detached)'} @ {repo['head_oid'][:12] or '(no commits)'} "
        f"(base: {repo['base_ref'] or 'unresolved'}, ahead +{repo['ahead_of_base']} / behind -{repo['behind_base']})",
        f"Worktree  : {'secondary' if repo['is_secondary_worktree'] else 'primary'}"
        + (" [base checked out elsewhere]" if repo["base_checked_out_elsewhere"] else ""),
        f"Remote    : {rem['platform']} ({rem['host_qualified_repo'] or rem['url'] or 'none'}) | CLIs: {clis}",
        f"Changes   : staged={len(chg['staged'])}, unstaged={len(chg['unstaged'])}, "
        f"untracked={len(chg['untracked'])}, unmerged={len(chg['unmerged'])}, "
        f"total_files={chg['changed_file_count']}, churn_lines={chg['changed_churn_lines']}",
        f"CI / Prof : ci_workflows={len(prof['ci_workflows'])}, "
        f"otto_dev={prof['otto_dev']['source'] if prof['otto_dev'] else 'none'} ({prof['profile_trust']})",
        f"Ship Gate : {risk['ship_recommendation']}",
    ]
    if risk["preflight_blockers"]:
        lines.append(f"  [BLOCKERS] {', '.join(risk['preflight_blockers'])}")
    if prof.get("profile_diagnostics"):
        lines.append(f"  [PROFILE]  {', '.join(prof['profile_diagnostics'])}")
    if risk["risk_brakes"]:
        lines.append(f"  [RISK]     {', '.join(risk['risk_brakes'])}")
    if risk["capability_limits"]:
        lines.append(f"  [PLATFORM] {', '.join(risk['capability_limits'])}")
    if risk["recommend_code_review"]:
        lines.append("  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.")
    if hyg["eol_mismatch_files"]:
        lines.append(f"  [EOL]      {', '.join(hyg['eol_mismatch_files'])}")
    if hyg["whitespace_only_files"]:
        lines.append(f"  [WSPACE]   {', '.join(hyg['whitespace_only_files'])}")
    if report["merged_local_branches"]:
        lines.append(f"  [MERGED]   {', '.join(report['merged_local_branches'])}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only, fail-closed Git preflight check for otto-git v1.1.0."
    )
    parser.add_argument("--workspace", default=".", help="Target repository directory (default: current directory)")
    parser.add_argument("--base", help="Explicit base branch or ref (default: remote HEAD or main/master)")
    parser.add_argument("--remote", default="origin", help="Remote name to inspect (default: origin)")
    parser.add_argument("--max-file-mb", type=float, default=DEFAULT_MAX_FILE_MB, help=f"Large blob threshold in MB (default: {DEFAULT_MAX_FILE_MB})")
    parser.add_argument("--max-ship-files", type=int, default=DEFAULT_MAX_SHIP_FILES, help=f"Changed file brake threshold (default: {DEFAULT_MAX_SHIP_FILES})")
    parser.add_argument("--max-ship-lines", type=int, default=DEFAULT_MAX_SHIP_LINES, help=f"Changed churn lines brake threshold (default: {DEFAULT_MAX_SHIP_LINES})")
    parser.add_argument("--list-merged-branches", action="store_true", help="List local branches verified as strict ancestors of base_ref")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        report = collect_preflight(
            Path(args.workspace),
            base=args.base,
            remote=args.remote,
            max_file_mb=args.max_file_mb,
            max_ship_files=args.max_ship_files,
            max_ship_lines=args.max_ship_lines,
            list_merged=args.list_merged_branches,
        )
    except Exception as exc:  # noqa: BLE001
        err = {"contract_version": CONTRACT_VERSION, "status": "ERROR", "detail": sanitize_text(str(exc))}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json else f"[ERROR] {err['detail']}", file=sys.stderr)
        return 1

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
