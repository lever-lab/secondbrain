#!/usr/bin/env python3
"""Dynamic pre-release audit gate for SecondBrain (stdlib only, Python 3.9+).

Automated gates:
  1. privacy_and_boundaries: check_boundaries.py (0 errors, 0 quota warnings) +
     full tracked-tree scan for leaked emails, machine absolute paths, private IPs,
     vendor-specific residue, and stray CJK in English-only templates/.gitignore.
  2. stdlib_only_ast: AST import audit over lever_secondbrain/ and scripts/ enforcing pure
     Python 3.9+ stdlib (allowing only explicit try/except ImportError optional
     whitelist: tomli, zstandard, compression).
  3. capability_doc_sync: verifies all built-in adapters and all 5 MCP tools are
     documented in README.md / docs/INTERFACES.md / docs/ADAPTER_AND_DIY_GUIDE.md,
     and required open-source root/CI files exist.
  4. markdown_links (+ optional --with-tests): checks 0 broken relative Markdown
     links across all tracked .md files (stripping code fences & inline code).

Usage:
  python3 scripts/release_audit.py [--root PATH] [--with-tests] [--json]
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import fnmatch
import importlib
import io
import json
import pkgutil
import posixpath
import re
import shlex
import subprocess
import sys
import sysconfig
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file
from lever_secondbrain.tests import check_boundaries as CB

OPTIONAL_STDLIB_FALLBACK_IMPORTS = frozenset({"tomli", "zstandard", "compression"})
INTERNAL_TOP_MODULES = frozenset({"lever_secondbrain", "scripts"})
TIER1_HOSTS = ("workbuddy", "dsh", "codex", "claude_code", "agy", "qwen")
REQUIRED_OSS_FILES = (
    "LICENSE",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "pyproject.toml",
    ".github/CODEOWNERS",
    ".github/workflows/ci.yml",
)

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_SAFE_EMAIL_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "example.invalid",
    "example.test",
    "hub.example.invalid",
    "users.noreply.github.com",
})
_ABS_PATH_RE = re.compile(
    r"(?:/Users/([A-Za-z0-9._-]+)/|/Volumes/([A-Za-z0-9._-]+)/|[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)\\)"
)
_SAFE_PATH_TOKENS = frozenset({
    "user",
    "username",
    "yourname",
    "you",
    "demo",
    "alice",
    "bob",
    "test",
    "runner",
    "example",
})
_PRIVATE_IP_RE = re.compile(
    r"\b(?:"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|169\.254\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")\b"
)
# Explicit synthetic test-only placeholder IPs allowed strictly inside lever_secondbrain/tests/.
_TEST_FIXTURE_IPS = frozenset({"10.8.0.1"})
_VENDOR_RESIDUE_TOKENS = (
    "opencode" + ".ai",
    "_opencode_" + "fallback",
    "x-opencode-" + "session",
)
_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")
_ENGLISH_ONLY_PREFIXES = (
    "templates/vault/",
    "templates/diy/",
    "templates/windows/",
    "templates/relay/",
    "templates/ci/",
)
_MD_TOKEN_RE = re.compile(r"`[^`]*`|!?\[([^\]]*)\]\(([^)]+)\)")
_MD_REF_DEF_RE = re.compile(r"(?m)^[ \t]{0,3}\[[^\]]+\]:[ \t]*(\S+)")


def _list_repo_files(root: Path) -> list[str]:
    try:
        out = subprocess.check_output(
            ["git", "ls-files"],
            cwd=str(root),
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.DEVNULL,
        )
        tracked = [ln.strip() for ln in out.splitlines() if ln.strip() and (root / ln.strip()).is_file()]
        if tracked:
            # Also include untracked non-ignored files in working tree when auditing pre-commit work.
            untracked_out = subprocess.check_output(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=str(root),
                text=True,
                encoding="utf-8",
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
            untracked = [
                ln.strip()
                for ln in untracked_out.splitlines()
                if ln.strip() and (root / ln.strip()).is_file()
            ]
            return sorted(set(tracked) | set(untracked))
    except (OSError, subprocess.SubprocessError):
        pass

    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        parts = Path(rel).parts
        if parts and parts[0] in {".git", "vault", ".runtime", "__pycache__", ".venv", "venv"}:
            continue
        if "__pycache__" in parts:
            continue
        files.append(rel)
    return files


def _stdlib_module_names() -> set[str]:
    names: set[str] = set(sys.builtin_module_names)
    if hasattr(sys, "stdlib_module_names"):
        names.update(sys.stdlib_module_names)
    stdlib_dir = sysconfig.get_paths().get("stdlib")
    if stdlib_dir and Path(stdlib_dir).is_dir():
        for mod in pkgutil.iter_modules([stdlib_dir]):
            names.add(mod.name)
        dynload = Path(stdlib_dir) / "lib-dynload"
        if dynload.is_dir():
            for mod in pkgutil.iter_modules([str(dynload)]):
                names.add(mod.name)
    dlls_dir = Path(sys.base_prefix) / "DLLs"
    if dlls_dir.is_dir():
        for mod in pkgutil.iter_modules([str(dlls_dir)]):
            names.add(mod.name)
    # Include platform-specific stdlib modules across POSIX/Windows so audits are OS-independent.
    names.update({
        "fcntl",
        "msvcrt",
        "winreg",
        "winsound",
        "termios",
        "tty",
        "pty",
        "pwd",
        "grp",
        "resource",
        "posix",
        "nt",
        "ctypes",
        "tomllib",
        "unicodedata",
        "zoneinfo",
        "__future__",
    })
    return names


def _gate_privacy_and_boundaries(root: Path, files: list[str]) -> dict[str, Any]:
    errors: list[str] = []

    # Check required files, template vault, English docs allowlist, pure ASCII, and markers.
    for rel in CB.REQUIRED:
        if not (root / rel).exists():
            errors.append(f"missing required file: {rel}")
    errors.extend(CB.check_template_vault(root))
    errors.extend(CB.check_english_docs_allowlist(root))

    markers = CB.load_markers()
    for rel in files:
        if not rel.isascii():
            errors.append(f"non-ASCII path: {rel}")
        parts = Path(rel).parts
        if parts and parts[0] in {"vault", ".runtime"}:
            errors.append(f"private/runtime path in repo file set: {rel}")

    # Quota linter (must be 0 warnings on target root).
    old_root = CB.ROOT
    try:
        CB.ROOT = root
        quota_warnings = CB.scan_quotas()
    finally:
        CB.ROOT = old_root
    for w in quota_warnings:
        errors.append(f"quota warning {w['file']}:{w['line']}: matched {w['match']!r}")

    for rel in files:
        path = root / rel
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")

        for marker in markers:
            if marker in text:
                errors.append(f"personal marker in {rel}")

        # Email leak check
        for m in _EMAIL_RE.finditer(text):
            domain = m.group(2).lower()
            if domain in _SAFE_EMAIL_DOMAINS or domain.endswith(".example.invalid") or domain.endswith(".example.test"):
                continue
            errors.append(f"potential leaked email in {rel}: {m.group(0)}")

        # Local absolute path leak check (skip self-regex definitions inside release_audit.py)
        if rel != "scripts/release_audit.py":
            for m in _ABS_PATH_RE.finditer(text):
                seg = next((g for g in m.groups() if g), "")
                if seg.lower() in _SAFE_PATH_TOKENS:
                    continue
                errors.append(f"machine-specific absolute path in {rel}: {m.group(0)}")

        # Private/tailnet IP leak check
        if rel != "scripts/release_audit.py":
            for m in _PRIVATE_IP_RE.finditer(text):
                ip = m.group(0)
                if rel.startswith("lever_secondbrain/tests/") and ip in _TEST_FIXTURE_IPS:
                    continue
                errors.append(f"private IP address in {rel}: {ip}")

        # Vendor-specific residue in code, templates, and MODEL_CONFIG.md
        if rel != "scripts/release_audit.py" and (
            rel.startswith(("lever_secondbrain/", "scripts/", "templates/")) or rel == "docs/zh-CN/MODEL_CONFIG.md"
        ):
            # Allow intentional negative-case test assertions in test_wave_o2_bootstrap_and_oss.py only when escaped.
            for token in _VENDOR_RESIDUE_TOKENS:
                if token in text:
                    errors.append(f"vendor-specific residue {token!r} in {rel}")

        # CJK check in .gitignore and English-only template directories
        if rel == ".gitignore" or rel.startswith(_ENGLISH_ONLY_PREFIXES):
            if _CJK_RE.search(text):
                errors.append(f"unexpected CJK text in English-only file: {rel}")

    return {"ok": len(errors) == 0, "files_scanned": len(files), "errors": errors}


def _collect_imports_with_try_guard(tree: ast.AST) -> list[tuple[str, int, bool]]:
    """Return (top_module, lineno, inside_import_error_try) for every non-relative import."""
    found: list[tuple[str, int, bool]] = []

    def handles_import_error(node: ast.Try) -> bool:
        for handler in node.handlers:
            htype = handler.type
            if htype is None:
                return True
            if isinstance(htype, ast.Name) and htype.id in {"ImportError", "ModuleNotFoundError", "Exception"}:
                return True
            if isinstance(htype, ast.Tuple):
                for elt in htype.elts:
                    if isinstance(elt, ast.Name) and elt.id in {"ImportError", "ModuleNotFoundError", "Exception"}:
                        return True
        return False

    def visit(node: ast.AST, in_guard: bool) -> None:
        if isinstance(node, ast.Try):
            guarded = in_guard or handles_import_error(node)
            for child in node.body:
                visit(child, guarded)
            for handler in node.handlers:
                visit(handler, in_guard)
            for child in node.orelse:
                visit(child, in_guard)
            for child in node.finalbody:
                visit(child, in_guard)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                found.append((top, node.lineno, in_guard))
            return
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                found.append((top, node.lineno, in_guard))
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_guard)

    visit(tree, False)
    return found


def _gate_stdlib_only_ast(root: Path) -> dict[str, Any]:
    stdlib = _stdlib_module_names()
    errors: list[str] = []
    files_checked = 0
    for top_dir in ("lever_secondbrain", "scripts"):
        base = root / top_dir
        if not base.is_dir():
            continue
        for py in sorted(base.rglob("*.py")):
            if "__pycache__" in py.parts:
                continue
            files_checked += 1
            rel = py.relative_to(root).as_posix()
            try:
                tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            except SyntaxError as exc:
                errors.append(f"syntax error in {rel}:{exc.lineno}: {exc.msg}")
                continue
            except (UnicodeDecodeError, OSError) as exc:
                errors.append(f"unreadable Python source {rel}: {exc}")
                continue
            for mod_name, lineno, guarded in _collect_imports_with_try_guard(tree):
                if mod_name in stdlib or mod_name in INTERNAL_TOP_MODULES:
                    continue
                if guarded and mod_name in OPTIONAL_STDLIB_FALLBACK_IMPORTS:
                    continue
                errors.append(
                    f"disallowed third-party import {mod_name!r} in {rel}:{lineno} "
                    f"(guarded={guarded})"
                )
    return {"ok": len(errors) == 0, "files_checked": files_checked, "errors": errors}


def _load_target_registries(root: Path) -> tuple[list[str], list[str], list[str]]:
    """Load adapter and MCP tool names from the target root without cross-repo leakage."""
    if root.resolve() == REPO_ROOT.resolve():
        try:
            from lever_secondbrain.capture.registry import ADAPTERS
            from lever_secondbrain.mcp import server as mcp_server
        except Exception as exc:  # noqa: BLE001
            return [], [], [f"failed to import registries from {root}: {exc}"]
        adapters = sorted(ADAPTERS.keys()) if isinstance(ADAPTERS, dict) else []
        raw_tools = getattr(mcp_server, "TOOL_DEFINITIONS", None)
        tools = [t["name"] for t in raw_tools if isinstance(t, dict) and t.get("name")] if isinstance(raw_tools, (list, tuple)) else []
        return adapters, tools, []

    probe = (
        "import json, sys; "
        "from lever_secondbrain.capture.registry import ADAPTERS; "
        "from lever_secondbrain.mcp import server as mcp_server; "
        "raw = getattr(mcp_server, 'TOOL_DEFINITIONS', None); "
        "tools = [t['name'] for t in raw if isinstance(t, dict) and t.get('name')] if isinstance(raw, (list, tuple)) else []; "
        "adapters = sorted(ADAPTERS.keys()) if isinstance(ADAPTERS, dict) else []; "
        "print(json.dumps({'adapters': adapters, 'tools': tools}))"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root.resolve())!r}); {probe}"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        msg = detail[-1] if detail else f"exit={proc.returncode}"
        return [], [], [f"failed to load target registries under {root}: {msg}"]
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        return [], [], [f"invalid registry probe output under {root}: {exc}"]
    return list(payload.get("adapters") or []), list(payload.get("tools") or []), []


def _gate_capability_doc_sync(root: Path) -> dict[str, Any]:
    errors: list[str] = []
    for rel in REQUIRED_OSS_FILES:
        if not (root / rel).is_file():
            errors.append(f"missing required open-source file: {rel}")

    readme_path = root / "README.md"
    interfaces_path = root / "docs" / "INTERFACES.md"
    diy_path = root / "docs" / "ADAPTER_AND_DIY_GUIDE.md"
    readme_text = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""
    interfaces_text = interfaces_path.read_text(encoding="utf-8") if interfaces_path.is_file() else ""
    diy_text = diy_path.read_text(encoding="utf-8") if diy_path.is_file() else ""
    combined_adapter_docs = readme_text + "\n" + diy_text + "\n" + interfaces_text

    for host in TIER1_HOSTS:
        if host not in readme_text:
            errors.append(f"Tier-1 host {host!r} missing from README.md")

    adapter_names, mcp_tools, load_errors = _load_target_registries(root)
    errors.extend(load_errors)
    if not load_errors and not adapter_names:
        errors.append("ADAPTERS registry missing or empty in lever_secondbrain.capture.registry")
    for adapter_name in adapter_names:
        if adapter_name not in combined_adapter_docs:
            errors.append(f"registered adapter {adapter_name!r} undocumented in README.md / ADAPTER_AND_DIY_GUIDE.md / INTERFACES.md")

    if not load_errors and not mcp_tools:
        errors.append("TOOL_DEFINITIONS registry missing or empty in lever_secondbrain.mcp.server")
    for tool_name in mcp_tools:
        if tool_name not in readme_text:
            errors.append(f"MCP tool {tool_name!r} missing from README.md")
        if tool_name not in interfaces_text:
            errors.append(f"MCP tool {tool_name!r} missing from docs/INTERFACES.md")

    return {
        "ok": len(errors) == 0,
        "adapters_checked": len(adapter_names),
        "mcp_tools_checked": len(mcp_tools),
        "errors": errors,
    }


def _strip_fences_and_html_comments(md_text: str) -> str:
    out_lines: list[str] = []
    in_fence = False
    fence_char = ""
    for line in md_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            ch = stripped[0]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif ch == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        out_lines.append(line)
    text = "\n".join(out_lines)
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


_MD_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
_MD_HTML_ANCHOR_RE = re.compile(r"""<a\b[^>]*\b(?:id|name)=["']([^"']+)["']""", re.I)
_MD_CUSTOM_ID_RE = re.compile(r"\s*\{#([A-Za-z0-9_.-]+)\}\s*$")


def _extract_markdown_anchors(md_text: str) -> set[str]:
    """Compute GitHub- and MkDocs-compatible heading/HTML anchor slugs (EN & CJK)."""
    cleaned = _strip_fences_and_html_comments(md_text)
    slugs: set[str] = set()
    counts: dict[str, int] = {}

    for m in _MD_HTML_ANCHOR_RE.finditer(cleaned):
        anchor_id = m.group(1).strip().lower()
        if anchor_id:
            slugs.add(anchor_id)

    for line in cleaned.splitlines():
        m = _MD_HEADING_RE.match(line)
        if not m:
            continue
        raw = m.group(1).strip()
        custom = _MD_CUSTOM_ID_RE.search(raw)
        if custom:
            slugs.add(custom.group(1).strip().lower())
            raw = raw[: custom.start()].strip()

        # Unwrap inline Markdown formatting: links/images, backticks, emphasis, HTML tags
        s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", raw)
        s = s.replace("`", "")
        s = re.sub(r"[*_~]", "", s)
        s = re.sub(r"<[^>]+>", "", s)
        s = s.strip().lower()

        out: list[str] = []
        for ch in s:
            if ch in (" ", "-"):
                out.append("-")
            elif ch == "_":
                out.append("_")
            else:
                cat = unicodedata.category(ch)
                if cat and cat[0] in ("L", "N", "M"):
                    out.append(ch)
        gh_slug = "".join(out)
        if not gh_slug:
            continue
        if gh_slug in counts:
            counts[gh_slug] += 1
            slugs.add(f"{gh_slug}-{counts[gh_slug]}")
        else:
            counts[gh_slug] = 0
            slugs.add(gh_slug)

        # Also accept collapsed-hyphen MkDocs toc variant
        mkdocs_slug = re.sub(r"-{2,}", "-", gh_slug).strip("-")
        if mkdocs_slug:
            slugs.add(mkdocs_slug)

    return slugs


def _get_anchors_cached(md_file: Path, anchor_cache: dict[Path, set[str]]) -> set[str]:
    key = md_file.resolve()
    cached = anchor_cache.get(key)
    if cached is None:
        cached = _extract_markdown_anchors(key.read_text(encoding="utf-8", errors="ignore"))
        anchor_cache[key] = cached
    return cached


def _check_md_target(
    root: Path,
    md_path: Path,
    rel: str,
    raw_target: str,
    errors: list[str],
    anchor_cache: dict[Path, set[str]] | None = None,
) -> tuple[bool, bool]:
    """Validate relative link target and optional Markdown #anchor fragment.

    Returns ``(link_checked, anchor_checked)``.
    """
    target = raw_target.strip()
    if not target:
        return False, False
    if target.startswith("<") and ">" in target:
        target_token = target[1 : target.index(">")].strip()
    else:
        target_token = target.split()[0]
    if not target_token or target_token.startswith(
        ("http://", "https://", "mailto:", "file://", "tel:", "data:", "media://", "asset://")
    ):
        return False, False

    if target_token.startswith("#"):
        frag = unquote(target_token[1:]).strip().lower()
        if not frag:
            return False, False
        cache = anchor_cache if anchor_cache is not None else {}
        anchors = _get_anchors_cached(md_path, cache)
        if frag not in anchors:
            errors.append(f"broken heading anchor in {rel}: ({raw_target}) -> #{frag}")
        return True, True

    before_frag, has_frag, raw_frag = target_token.partition("#")
    path_part = before_frag.split("?", 1)[0]
    if not path_part:
        return False, False
    if path_part.startswith("/"):
        resolved = (root / path_part.lstrip("/")).resolve()
    else:
        resolved = (md_path.parent / path_part).resolve()
    if not resolved.exists():
        errors.append(f"broken relative link in {rel}: ({raw_target}) -> {path_part}")
        return True, False

    anchor_checked = False
    if has_frag and resolved.is_file() and resolved.suffix.lower() == ".md":
        frag = unquote(raw_frag).strip().lower()
        if frag:
            anchor_checked = True
            cache = anchor_cache if anchor_cache is not None else {}
            anchors = _get_anchors_cached(resolved, cache)
            if frag not in anchors:
                errors.append(
                    f"broken heading anchor in {rel}: ({raw_target}) -> {path_part}#{frag}"
                )
    return True, anchor_checked


def _docs_site_urls(root: Path) -> set[str]:
    base = "https://lever-lab.github.io/secondbrain/"
    urls: set[str] = set()
    for name in ("README.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md"):
        if (root / name).is_file():
            if name == "README.md":
                urls.add(base)
            else:
                urls.add(f"{base}{name[:-3]}/")
    for sub in ("docs", "docs/zh-CN", "docs/archive", "docs/archive/zh-CN"):
        sub_dir = root / sub
        if not sub_dir.is_dir():
            continue
        for p in sorted(sub_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            rel = p.relative_to(root).as_posix()
            if rel.endswith("/README.md"):
                prefix = rel.rsplit("/", 1)[0]
                urls.add(f"{base}{prefix}/")
            else:
                urls.add(f"{base}{rel[:-3]}/")
    if (root / "llms.txt").is_file():
        urls.add(f"{base}llms.txt")
    return urls


def _gate_pypi_readme_links(root: Path) -> dict[str, Any]:
    """Verify every README.md body link (after line 1) is PyPI-safe and resolves to real repo/site targets."""
    errors: list[str] = []
    readme_path = root / "README.md"
    if not readme_path.is_file():
        return {"ok": False, "links_checked": 0, "errors": ["missing README.md"]}

    lines = readme_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if len(lines) <= 1:
        return {"ok": True, "links_checked": 0, "errors": []}

    body = _strip_fences_and_html_comments("\n".join(lines[1:]))
    raw_targets: list[str] = []
    for m in _MD_TOKEN_RE.finditer(body):
        if m.group(2) is not None:
            raw_targets.append(m.group(2))
    for m in _MD_REF_DEF_RE.finditer(body):
        raw_targets.append(m.group(1))

    valid_site_urls = _docs_site_urls(root)
    gh_blob_prefix = "https://github.com/lever-lab/secondbrain/blob/main/"
    gh_tree_prefix = "https://github.com/lever-lab/secondbrain/tree/main/"
    docs_site_prefix = "https://lever-lab.github.io/secondbrain"

    links_checked = 0
    for raw in raw_targets:
        links_checked += 1
        t = raw.strip()
        if t.startswith("<") and ">" in t:
            url = t[1 : t.index(">")].strip()
        else:
            url = t.split()[0]
        if not url.startswith(("https://", "http://", "#")):
            errors.append(f"README.md body link is not PyPI-safe absolute URL or anchor: {url!r}")
            continue
        url_no_frag = url.split("#", 1)[0].split("?", 1)[0]
        if url_no_frag.startswith(gh_blob_prefix):
            rel = url_no_frag[len(gh_blob_prefix) :].lstrip("/")
            if not rel or not (root / rel).is_file():
                errors.append(f"README.md GitHub blob URL target missing in repo: {url!r} -> {rel}")
        elif url_no_frag.startswith(gh_tree_prefix):
            rel = url_no_frag[len(gh_tree_prefix) :].strip("/")
            if not rel or not (root / rel).is_dir():
                errors.append(f"README.md GitHub tree URL target missing in repo: {url!r} -> {rel}")
        elif url_no_frag == docs_site_prefix or url_no_frag.startswith(docs_site_prefix + "/"):
            norm = url_no_frag if url_no_frag.endswith((".txt", ".xml")) else url_no_frag.rstrip("/") + "/"
            if norm not in valid_site_urls:
                errors.append(f"README.md Docs Site URL target missing from staged pages: {url!r} (normalized {norm!r})")

    return {"ok": len(errors) == 0, "links_checked": links_checked, "errors": errors}


def _match_package_data_glob(rel_posix: str, pattern: str) -> bool:
    """Match Python glob/setuptools package-data pattern (where `*` never matches leading `.`)."""
    rel_parts = [p for p in posixpath.normpath(rel_posix).split("/") if p and p != "."]
    pat_parts = [p for p in posixpath.normpath(pattern).split("/") if p and p != "."]

    def _seg_match(seg: str, pat_seg: str) -> bool:
        if seg.startswith(".") and not pat_seg.startswith("."):
            return False
        return fnmatch.fnmatchcase(seg, pat_seg)

    def _match(ri: int, pi: int) -> bool:
        while pi < len(pat_parts):
            if pat_parts[pi] == "**":
                while pi + 1 < len(pat_parts) and pat_parts[pi + 1] == "**":
                    pi += 1
                if pi == len(pat_parts) - 1:
                    return all(not rel_parts[k].startswith(".") for k in range(ri, len(rel_parts)))
                for k in range(ri, len(rel_parts) + 1):
                    if k > ri and rel_parts[k - 1].startswith("."):
                        break
                    if _match(k, pi + 1):
                        return True
                return False
            if ri >= len(rel_parts):
                return False
            if not _seg_match(rel_parts[ri], pat_parts[pi]):
                return False
            ri += 1
            pi += 1
        return ri == len(rel_parts)

    return _match(0, 0)


def _gate_package_data_completeness(root: Path, files: list[str]) -> dict[str, Any]:
    """Verify 100% of tracked/non-ignored files in templates/ match pyproject.toml package-data."""
    errors: list[str] = []
    pyproj_path = root / "pyproject.toml"
    if not pyproj_path.is_file():
        return {"ok": False, "templates_total": 0, "templates_matched": 0, "errors": ["missing pyproject.toml"]}

    try:
        pyproj = load_toml_file(pyproj_path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "templates_total": 0, "templates_matched": 0, "errors": [f"failed to parse pyproject.toml: {exc}"]}

    setuptools_cfg = pyproj.get("tool", {}).get("setuptools", {})
    pkg_data = setuptools_cfg.get("package-data", {})
    tpl_patterns = list(pkg_data.get("lever_secondbrain._templates") or [])
    if not tpl_patterns:
        errors.append("pyproject.toml missing [tool.setuptools.package-data].lever_secondbrain._templates")

    # Verify non-test Python packages under lever_secondbrain/
    listed_pkgs = set(setuptools_cfg.get("packages") or [])
    pkg_base = root / "lever_secondbrain"
    if pkg_base.is_dir():
        for py_file in sorted(pkg_base.rglob("*.py")):
            rel_parts = py_file.relative_to(root).parts[:-1]
            if "tests" in rel_parts or "__pycache__" in rel_parts:
                continue
            pkg_name = ".".join(rel_parts)
            if pkg_name not in listed_pkgs:
                errors.append(f"lever_secondbrain package missing from pyproject.toml packages: {pkg_name}")

    # Verify lever_secondbrain/paths.toml is covered
    core_patterns = list(pkg_data.get("lever_secondbrain") or [])
    if (root / "lever_secondbrain" / "paths.toml").is_file() and not any(
        _match_package_data_glob("paths.toml", pat) for pat in core_patterns
    ):
        errors.append("lever_secondbrain/paths.toml not matched by [tool.setuptools.package-data].lever_secondbrain")

    template_files = [
        f for f in files if f.startswith("templates/") and Path(f).name != ".DS_Store" and (root / f).is_file()
    ]
    if not template_files:
        errors.append("no template files discovered under templates/")

    matched = 0
    for rel in template_files:
        under_tpl = rel[len("templates/") :]
        if any(_match_package_data_glob(under_tpl, pat) for pat in tpl_patterns):
            matched += 1
        else:
            errors.append(f"template file missing from pyproject.toml package-data patterns: {rel}")

    return {
        "ok": len(errors) == 0,
        "templates_total": len(template_files),
        "templates_matched": matched,
        "errors": errors,
    }


_SHORTCUT_TO_MODULE: dict[str, str] = {
    "secondbrain": "lever_secondbrain.cli",
    "secondbrain-init": "lever_secondbrain.runtime.init",
    "secondbrain-mcp": "lever_secondbrain.mcp.server",
    "secondbrain-health": "lever_secondbrain.runtime.health",
    "secondbrain-capture": "lever_secondbrain.capture.cli",
    "secondbrain-recall": "lever_secondbrain.recall.cli",
}


def _strip_quoted_segments(cmd_str: str) -> str:
    return re.sub(r'"[^"]*"|\'[^\']*\'', "", cmd_str)


def _strip_unquoted_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and not in_single:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _extract_doc_cli_commands(doc_path: Path) -> list[dict[str, Any]]:
    """Extract concrete CLI invocations from a Markdown manual, skipping syntax summaries."""
    lines = doc_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    in_fence = False
    fence_char = ""
    fence_lang = ""
    buf = ""
    raw_items: list[tuple[int, bool, str]] = []

    for lineno, raw_line in enumerate(lines, 1):
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            ch = stripped[0]
            if not in_fence:
                in_fence = True
                fence_char = ch
                fence_lang = stripped[3:].strip().lower()
                buf = ""
            elif ch == fence_char:
                in_fence = False
                fence_char = ""
                fence_lang = ""
                buf = ""
            continue
        if in_fence:
            if fence_lang not in ("", "bash", "sh", "shell", "zsh"):
                continue
            cleaned = _strip_unquoted_comment(raw_line).strip()
            if not cleaned:
                if buf:
                    raw_items.append((lineno, True, buf.strip()))
                    buf = ""
                continue
            if cleaned.endswith("\\"):
                buf += " " + cleaned[:-1].strip()
                continue
            full = (buf + " " + cleaned).strip()
            buf = ""
            for part in re.split(r"\s*(?:&&|;)\s*", full):
                if part.strip():
                    raw_items.append((lineno, True, part.strip()))
        else:
            for m in re.finditer(r"`([^`]+)`", raw_line):
                code = m.group(1).strip()
                if code:
                    raw_items.append((lineno, False, code))

    commands: list[dict[str, Any]] = []
    for lineno, from_fence, cmd_str in raw_items:
        unquoted = _strip_quoted_segments(cmd_str)
        if any(tok in cmd_str for tok in ("<mod>", "<subcommand>", "<子命令>", "<模块>")):
            continue
        if "|" in unquoted or "..." in unquoted or re.search(r"\[[^\]]*\]", unquoted):
            continue
        try:
            tokens = shlex.split(cmd_str)
        except ValueError:
            continue
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens.pop(0)
        if not tokens:
            continue

        if tokens[0] in ("python3", "python") and len(tokens) >= 3 and tokens[1] == "-m" and tokens[2].startswith("lever_secondbrain."):
            mod_path = tokens[2]
            rest = tokens[3:]
        elif tokens[0] in _SHORTCUT_TO_MODULE:
            mod_path = _SHORTCUT_TO_MODULE[tokens[0]]
            rest = tokens[1:]
        else:
            continue

        if not from_fence and not rest:
            continue

        norm_rest = [
            re.sub(
                r"<([^>]+)>",
                lambda m: "1" if re.fullmatch(r"(?i)n|num|count|port|days|limit|minutes", m.group(1).strip()) else "dummy",
                tok,
            )
            for tok in rest
        ]
        commands.append({
            "line": lineno,
            "raw": cmd_str,
            "from_fence": from_fence,
            "module": mod_path,
            "argv": norm_rest,
        })
    return commands


def _validate_cli_commands_in_process(commands: list[dict[str, Any]]) -> list[str]:
    class _ParseOk(Exception):
        pass

    errors: list[str] = []
    orig_parse_args = argparse.ArgumentParser.parse_args

    def _intercept_parse_args(self: argparse.ArgumentParser, args: Any = None, namespace: Any = None) -> Any:
        orig_parse_args(self, args=args, namespace=namespace)
        raise _ParseOk()

    for item in commands:
        mod_path = item["module"]
        argv = list(item["argv"])
        raw = item["raw"]
        doc_rel = item["doc"]
        lineno = item["line"]
        from_fence = bool(item["from_fence"])

        try:
            mod = importlib.import_module(mod_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{doc_rel}:{lineno}: failed to import {mod_path}: {exc} ({raw})")
            continue

        buf_io = io.StringIO()
        argparse.ArgumentParser.parse_args = _intercept_parse_args  # type: ignore[method-assign]
        try:
            with contextlib.redirect_stdout(buf_io), contextlib.redirect_stderr(buf_io):
                if hasattr(mod, "_build_parser") and mod_path != "lever_secondbrain.cli":
                    mod._build_parser().parse_args(argv)
                else:
                    rc = int(mod.main(argv))
                    if rc != 0:
                        msg = buf_io.getvalue().strip().splitlines()
                        detail = msg[-1] if msg else f"exit={rc}"
                        errors.append(f"{doc_rel}:{lineno}: CLI command failed validation ({detail}): {raw}")
        except _ParseOk:
            pass
        except SystemExit as exc:
            if exc.code != 0:
                out_txt = buf_io.getvalue().strip()
                # Inline bare subcommand mention like `secondbrain state` (no sub-subcommand)
                if (
                    not from_fence
                    and mod_path == "lever_secondbrain.cli"
                    and len(argv) == 1
                    and "the following arguments are required:" in out_txt
                ):
                    continue
                detail = out_txt.splitlines()[-1] if out_txt else f"exit={exc.code}"
                errors.append(f"{doc_rel}:{lineno}: invalid CLI syntax/flag ({detail}): {raw}")
        finally:
            argparse.ArgumentParser.parse_args = orig_parse_args  # type: ignore[method-assign]

    return errors


def _gate_cli_flag_parity(root: Path) -> dict[str, Any]:
    """Validate runnable CLI commands in USER_MANUAL.md (EN & ZH) against live ArgumentParsers."""
    errors: list[str] = []
    all_cmds: list[dict[str, Any]] = []
    docs_checked = 0
    for rel in ("docs/USER_MANUAL.md", "docs/zh-CN/USER_MANUAL.md"):
        doc_path = root / rel
        if not doc_path.is_file():
            errors.append(f"missing manual for CLI parity gate: {rel}")
            continue
        docs_checked += 1
        for cmd in _extract_doc_cli_commands(doc_path):
            cmd["doc"] = rel
            all_cmds.append(cmd)

    if all_cmds:
        if root.resolve() == REPO_ROOT.resolve():
            errors.extend(_validate_cli_commands_in_process(all_cmds))
        else:
            runner = (
                "import argparse, contextlib, importlib, io, json, sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "cmds = json.loads(sys.stdin.read())\n"
                "class _ParseOk(Exception): pass\n"
                "orig = argparse.ArgumentParser.parse_args\n"
                "def fake(self, args=None, namespace=None):\n"
                "    orig(self, args=args, namespace=namespace)\n"
                "    raise _ParseOk()\n"
                "errs = []\n"
                "for item in cmds:\n"
                "    mod_path, argv, raw, doc_rel, lineno, from_fence = (\n"
                "        item['module'], list(item['argv']), item['raw'], item['doc'], item['line'], bool(item['from_fence'])\n"
                "    )\n"
                "    try:\n"
                "        mod = importlib.import_module(mod_path)\n"
                "    except Exception as exc:\n"
                "        errs.append(f'{doc_rel}:{lineno}: failed to import {mod_path}: {exc} ({raw})')\n"
                "        continue\n"
                "    buf_io = io.StringIO()\n"
                "    argparse.ArgumentParser.parse_args = fake\n"
                "    try:\n"
                "        with contextlib.redirect_stdout(buf_io), contextlib.redirect_stderr(buf_io):\n"
                "            if hasattr(mod, '_build_parser') and mod_path != 'lever_secondbrain.cli':\n"
                "                mod._build_parser().parse_args(argv)\n"
                "            else:\n"
                "                rc = int(mod.main(argv))\n"
                "                if rc != 0:\n"
                "                    msg = buf_io.getvalue().strip().splitlines()\n"
                "                    errs.append(f\"{doc_rel}:{lineno}: CLI command failed validation ({msg[-1] if msg else rc}): {raw}\")\n"
                "    except _ParseOk:\n"
                "        pass\n"
                "    except SystemExit as exc:\n"
                "        if exc.code != 0:\n"
                "            out_txt = buf_io.getvalue().strip()\n"
                "            if not from_fence and mod_path == 'lever_secondbrain.cli' and len(argv) == 1 and 'the following arguments are required:' in out_txt:\n"
                "                continue\n"
                "            detail = out_txt.splitlines()[-1] if out_txt else f'exit={exc.code}'\n"
                "            errs.append(f'{doc_rel}:{lineno}: invalid CLI syntax/flag ({detail}): {raw}')\n"
                "    finally:\n"
                "        argparse.ArgumentParser.parse_args = orig\n"
                "print(json.dumps(errs))\n"
            )
            proc = subprocess.run(
                [sys.executable, "-I", "-c", runner, str(root.resolve())],
                cwd=str(root),
                input=json.dumps(all_cmds),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip().splitlines()
                errors.append(f"CLI parity subprocess failed under {root}: {detail[-1] if detail else proc.returncode}")
            else:
                try:
                    errors.extend(json.loads(proc.stdout))
                except ValueError as exc:
                    errors.append(f"invalid CLI parity output under {root}: {exc}")

    return {
        "ok": len(errors) == 0,
        "docs_checked": docs_checked,
        "commands_checked": len(all_cmds),
        "errors": errors,
    }


def _gate_markdown_links(root: Path, files: list[str]) -> dict[str, Any]:
    errors: list[str] = []
    links_checked = 0
    anchors_checked = 0
    anchor_cache: dict[Path, set[str]] = {}
    md_files = [f for f in files if f.lower().endswith(".md") and (root / f).is_file()]
    for rel in md_files:
        md_path = root / rel
        cleaned = _strip_fences_and_html_comments(md_path.read_text(encoding="utf-8", errors="ignore"))
        for m in _MD_TOKEN_RE.finditer(cleaned):
            raw_target = m.group(2)
            if raw_target is None:
                continue
            link_ok, anchor_ok = _check_md_target(root, md_path, rel, raw_target, errors, anchor_cache)
            if link_ok:
                links_checked += 1
            if anchor_ok:
                anchors_checked += 1
        for m in _MD_REF_DEF_RE.finditer(cleaned):
            raw_target = m.group(1)
            link_ok, anchor_ok = _check_md_target(root, md_path, rel, raw_target, errors, anchor_cache)
            if link_ok:
                links_checked += 1
            if anchor_ok:
                anchors_checked += 1
    return {
        "ok": len(errors) == 0,
        "md_files_checked": len(md_files),
        "links_checked": links_checked,
        "anchors_checked": anchors_checked,
        "errors": errors,
    }


def run_release_audit(*, repo_root: Path | None = None, with_tests: bool = False) -> dict[str, Any]:
    root = (repo_root or REPO_ROOT).resolve()
    files = _list_repo_files(root)

    g1 = _gate_privacy_and_boundaries(root, files)
    g2 = _gate_stdlib_only_ast(root)
    g3 = _gate_capability_doc_sync(root)
    g4 = _gate_markdown_links(root, files)
    g5 = _gate_pypi_readme_links(root)
    g6 = _gate_package_data_completeness(root, files)
    g7 = _gate_cli_flag_parity(root)

    gates: dict[str, Any] = {
        "privacy_and_boundaries": g1,
        "stdlib_only_ast": g2,
        "capability_doc_sync": g3,
        "markdown_links": g4,
        "pypi_readme_links": g5,
        "package_data_completeness": g6,
        "cli_flag_parity": g7,
    }

    if with_tests:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "lever_secondbrain/tests"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        gates["unit_tests"] = {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "errors": [] if proc.returncode == 0 else [proc.stderr.splitlines()[-1] if proc.stderr.splitlines() else "unit tests failed"],
        }

    all_ok = all(g["ok"] for g in gates.values())
    total_errors = sum(len(g.get("errors") or []) for g in gates.values())
    return {
        "ok": all_ok,
        "status": "PASS" if all_ok else "FAIL",
        "root": str(root),
        "total_errors": total_errors,
        "gates": gates,
    }


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Dynamic pre-release audit gate for SecondBrain")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--with-tests", action="store_true", help="Also run full unittest suite")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print structured JSON")
    args = parser.parse_args(argv)

    rep = run_release_audit(repo_root=args.root, with_tests=args.with_tests)
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"[release_audit] {rep['status']} (errors={rep['total_errors']})")
        for name, gate in rep["gates"].items():
            mark = "PASS" if gate["ok"] else "FAIL"
            print(f"  - {name:<24} {mark}")
            for err in gate.get("errors") or []:
                print(f"      * {err}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
