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
import json
import pkgutil
import re
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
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


def _check_md_target(root: Path, md_path: Path, rel: str, raw_target: str, errors: list[str]) -> bool:
    raw_target = raw_target.strip()
    if not raw_target or raw_target.startswith(("#", "http://", "https://", "mailto:", "file://", "<")):
        return False
    # Strip optional Markdown link title: path "title"
    target_no_title = raw_target.split()[0].strip("<>")
    path_part = target_no_title.split("#", 1)[0].split("?", 1)[0]
    if not path_part:
        return False
    if path_part.startswith("/"):
        resolved = (root / path_part.lstrip("/")).resolve()
    else:
        resolved = (md_path.parent / path_part).resolve()
    if not resolved.exists():
        errors.append(f"broken relative link in {rel}: ({raw_target}) -> {path_part}")
    return True


def _gate_markdown_links(root: Path, files: list[str]) -> dict[str, Any]:
    errors: list[str] = []
    links_checked = 0
    md_files = [f for f in files if f.lower().endswith(".md") and (root / f).is_file()]
    for rel in md_files:
        md_path = root / rel
        cleaned = _strip_fences_and_html_comments(md_path.read_text(encoding="utf-8", errors="ignore"))
        for m in _MD_TOKEN_RE.finditer(cleaned):
            raw_target = m.group(2)
            if raw_target is None:
                continue
            if _check_md_target(root, md_path, rel, raw_target, errors):
                links_checked += 1
        for m in _MD_REF_DEF_RE.finditer(cleaned):
            raw_target = m.group(1)
            if _check_md_target(root, md_path, rel, raw_target, errors):
                links_checked += 1
    return {
        "ok": len(errors) == 0,
        "md_files_checked": len(md_files),
        "links_checked": links_checked,
        "errors": errors,
    }


def run_release_audit(*, repo_root: Path | None = None, with_tests: bool = False) -> dict[str, Any]:
    root = (repo_root or REPO_ROOT).resolve()
    files = _list_repo_files(root)

    g1 = _gate_privacy_and_boundaries(root, files)
    g2 = _gate_stdlib_only_ast(root)
    g3 = _gate_capability_doc_sync(root)
    g4 = _gate_markdown_links(root, files)

    gates: dict[str, Any] = {
        "privacy_and_boundaries": g1,
        "stdlib_only_ast": g2,
        "capability_doc_sync": g3,
        "markdown_links": g4,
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
