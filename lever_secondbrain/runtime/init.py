#!/usr/bin/env python3
"""Deterministic bootstrap, discovery, demo sandbox, and lossless MCP installer (stdlib only, Python 3.9+).

Usage:
  python3 -m lever_secondbrain.runtime.init [--root PATH] [--lang auto|en|zh-CN] [--json]
  python3 -m lever_secondbrain.runtime.init --discover-summary [--scan-root PATH] [--json]
  python3 -m lever_secondbrain.runtime.init --demo [--demo-dir PATH] [--json]
  python3 -m lever_secondbrain.runtime.init --clean-demo [--demo-dir PATH] [--json]
  python3 -m lever_secondbrain.runtime.init --print-mcp HOST [--python PATH] [--json]
  python3 -m lever_secondbrain.runtime.init --install-mcp HOST [--config-path PATH] [--dry-run | --apply] [--json]
  python3 -m lever_secondbrain.runtime.init --install-scheduler [--interval-minutes 2] [--dry-run | --apply] [--json]
  python3 -m lever_secondbrain.runtime.init --uninstall-scheduler [--dry-run | --apply] [--json]

Guarantees:
  - Never overwrites existing user files in vault/ or .runtime/paths.local.toml.
  - --demo runs exclusively inside .runtime/demo-vault/ (or validated --demo-dir), never touching vault/.
  - --install-mcp defaults to --dry-run (zero disk writes), preserves 100% of other MCP servers and
    unrelated config keys, creates a .bak backup (mode 0600 on POSIX) before modifying an existing file,
    and writes atomically via mkstemp + fsync + os.replace.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import importlib.util
import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from lever_secondbrain.backup.config import find_binary
from lever_secondbrain.capture.adapters.platforms.common import iter_files
from lever_secondbrain.capture.discover import discover_sources
from lever_secondbrain.capture.registry import get_adapter
from lever_secondbrain.capture.writer import CaptureEntry, append_entry, load_paths, load_paths_config
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import health as HEALTH
from lever_secondbrain.runtime import privacy as privacy_mod
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import _is_installed_wheel, repo_root_of, resolve_template_path
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import loads as toml_loads
from lever_secondbrain.state import fts as FTS

SUPPORTED_HOSTS: tuple[str, ...] = (
    "workbuddy",
    "dsh",
    "codex",
    "claude_code",
    "agy",
    "qwen",
    "cursor",
)

HOST_CALLER_MAP: dict[str, str] = {
    "workbuddy": "workbuddy",
    "dsh": "dsh",
    "codex": "codex",
    "claude_code": "claude-code",
    "agy": "agy",
    "qwen": "qwen",
    "cursor": "cursor",
}

LARGE_HISTORY_FILES_THRESHOLD = 200
LARGE_HISTORY_BYTES_THRESHOLD = 50 * 1024 * 1024
DEMO_MARKER_FILENAME = ".sb-demo-marker"
DEMO_STOP_CANARY = "SB_DEMO_STOP_CANARY_9001"

DEFAULT_SCHEDULER_INTERVAL_MINUTES = 2
MIN_SCHEDULER_INTERVAL_MINUTES = 1
MAX_SCHEDULER_INTERVAL_MINUTES = 1440
MACOS_LAUNCHD_LABEL = "io.secondbrain.capture"
CRON_BLOCK_BEGIN = "# BEGIN secondbrain-capture"
CRON_BLOCK_END = "# END secondbrain-capture"
WINDOWS_SCHEDULER_TASK_NAME = "SecondBrain-Capture-Tick"


class InitError(RuntimeError):
    pass


def check_fts5_available() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _sb_fts5_probe USING fts5(content)")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def check_zstd_available() -> bool:
    try:
        if importlib.util.find_spec("compression.zstd") is not None:
            return True
    except (ImportError, ModuleNotFoundError, ValueError):
        pass
    try:
        if importlib.util.find_spec("zstandard") is not None:
            return True
    except (ImportError, ModuleNotFoundError, ValueError):
        pass
    return find_binary("zstd") is not None


def check_age_available() -> bool:
    return find_binary("age") is not None


def _version_sort_key(name: str) -> tuple[tuple[int, ...], str]:
    nums = tuple(int(part) for part in re.findall(r"\d+", name))
    return (nums, name)


def detect_workbuddy_python(home: Path | None = None) -> str | None:
    """Detect Windows WorkBuddy's bundled Python executable if present."""
    base_home = (home or Path.home()).expanduser()
    versions_dir = base_home / ".workbuddy" / "binaries" / "python" / "versions"
    if not versions_dir.is_dir():
        return None
    candidates: list[Path] = []
    for child in sorted(versions_dir.iterdir(), key=lambda p: _version_sort_key(p.name), reverse=True):
        if not child.is_dir():
            continue
        for exe_name in ("python.exe", "python3", "python"):
            exe = child / exe_name
            if exe.is_file():
                candidates.append(exe)
                break
    return str(candidates[0].resolve()) if candidates else None


def _normalize_python_executable(exe: str) -> str:
    """Normalize '..' segments via os.path.abspath without dereferencing venv symlinks."""
    raw = str(exe).strip()
    if not raw:
        return raw
    # Preserve foreign-OS absolute paths passed during cross-platform calls/tests.
    if os.name != "nt" and len(raw) >= 3 and raw[1] == ":" and raw[2] in ("\\", "/"):
        import ntpath
        return ntpath.normpath(raw)
    if os.name == "nt" and raw.startswith("/") and not raw.startswith("//"):
        import posixpath
        return posixpath.normpath(raw)
    if os.path.isabs(raw) or os.sep in raw or (os.altsep and os.altsep in raw):
        return os.path.abspath(raw)
    return raw


def resolve_python_for_host(
    host: str,
    *,
    python_override: str | None = None,
    home: Path | None = None,
    os_name: str | None = None,
) -> str:
    if python_override:
        return _normalize_python_executable(str(python_override))
    eff_os = (os_name or platform.system()).lower()
    if host == "workbuddy" and eff_os.startswith("win"):
        wb_py = detect_workbuddy_python(home=home)
        if wb_py:
            return _normalize_python_executable(wb_py)
    return _normalize_python_executable(sys.executable)


def default_host_config_path(host: str, *, home: Path | None = None) -> Path:
    if host not in SUPPORTED_HOSTS:
        raise InitError(f"unsupported host {host!r}; choose from: {', '.join(SUPPORTED_HOSTS)}")
    h = (home or Path.home()).expanduser().resolve()
    mapping: dict[str, Path] = {
        "workbuddy": h / ".workbuddy" / "mcp.json",
        "dsh": h / ".dsh" / "mcp.json",
        "codex": h / ".codex" / "config.toml",
        "claude_code": h / ".claude.json",
        "agy": h / ".gemini" / "antigravity" / "mcp_config.json",
        "qwen": h / ".qwen" / "settings.json",
        "cursor": h / ".cursor" / "mcp.json",
    }
    return mapping[host]


def _template_destination(rel_from_tpl: Path, root: Path, cfg: dict[str, Any]) -> Path:
    """Map a relative path inside templates/vault/ onto the active paths.toml / paths.local.toml layout."""
    text_cfg = cfg.get("text", {}) if isinstance(cfg.get("text"), dict) else {}
    streams_cfg = cfg.get("streams", {}) if isinstance(cfg.get("streams"), dict) else {}
    parts = rel_from_tpl.parts
    if not parts:
        return root / "vault"
    if parts == ("evolution-log.md",):
        return root / str(text_cfg.get("changelog", "vault/evolution-log.md"))
    if parts[0] == "00-principles":
        if len(parts) == 2 and parts[1] == "00-personal-principles.md":
            return root / str(text_cfg.get("principles", "vault/00-principles/00-personal-principles.md"))
        if len(parts) == 2 and parts[1] == "00-agent-rules.md":
            return root / str(text_cfg.get("agent_rules", "vault/00-principles/00-agent-rules.md"))
        if len(parts) >= 2 and parts[1] == "sub-principles":
            base = root / str(text_cfg.get("principle_books", "vault/00-principles/sub-principles"))
            return base.joinpath(*parts[2:])
        base = root / str(text_cfg.get("principles_layer", "vault/00-principles"))
        return base.joinpath(*parts[1:])
    if parts[0] == "01-memory":
        mem_root = root / str(text_cfg.get("memory", "vault/01-memory"))
        if len(parts) >= 2:
            stream_map = {
                "dialogue": str(streams_cfg.get("dialogue", "dialogue")),
                "notes": str(streams_cfg.get("note", "notes")),
                "writings": str(streams_cfg.get("writing", "writings")),
                "references": str(streams_cfg.get("reference", "references")),
            }
            mapped_sub = stream_map.get(parts[1], parts[1])
            return mem_root.joinpath(mapped_sub, *parts[2:])
        return mem_root
    if parts[0] == "02-spaces" and len(parts) >= 2:
        space_key = parts[1]
        space_base_str = text_cfg.get(space_key)
        if isinstance(space_base_str, str) and space_base_str.strip():
            return (root / space_base_str).joinpath(*parts[2:])
        spaces_root = root / str(text_cfg.get("spaces", "vault/02-spaces"))
        return spaces_root.joinpath(*parts[1:])
    vault_root = root / str(text_cfg.get("vault", "vault"))
    return vault_root.joinpath(*parts)


def init_workspace(
    *,
    repo_root: Path | None = None,
    lang: str = "auto",
    home: Path | None = None,
    template_source_root: Path | None = None,
) -> dict[str, Any]:
    """Idempotently initialize vault skeleton and return environment diagnostics."""
    if lang not in ("auto", "en", "zh-CN"):
        raise InitError(f"invalid --lang {lang!r}; expected auto, en, or zh-CN")
    root = repo_root_of(repo_root)
    src_root = repo_root_of(template_source_root) if template_source_root is not None else root
    tpl_vault = resolve_template_path(src_root, "vault")
    if tpl_vault is None or not tpl_vault.is_dir():
        raise InitError(f"template vault not found: {src_root / 'templates' / 'vault'}")

    runtime_dir = root / ".runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    paths_local = runtime_dir / "paths.local.toml"
    paths_local_written = False
    effective_lang = lang
    if lang == "zh-CN":
        if not paths_local.exists():
            zh_tpl = resolve_template_path(src_root, "paths.zh-CN.toml")
            if zh_tpl is None or not zh_tpl.is_file():
                raise InitError(f"Chinese paths template not found: {src_root / 'templates' / 'paths.zh-CN.toml'}")
            paths_local.write_text(zh_tpl.read_text(encoding="utf-8"), encoding="utf-8")
            paths_local_written = True
    elif lang == "auto":
        effective_lang = "zh-CN" if paths_local.is_file() else "en"

    cfg = load_paths_config(root)
    created_files: list[str] = []
    existing_files_preserved: list[str] = []

    for src_file in sorted(tpl_vault.rglob("*")):
        if not src_file.is_file() or src_file.name == ".DS_Store":
            continue
        rel_tpl = src_file.relative_to(tpl_vault)
        dest = _template_destination(rel_tpl, root, cfg)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            rel_dest = dest.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel_dest = dest.as_posix()
        if dest.exists():
            existing_files_preserved.append(rel_dest)
            continue
        shutil.copy2(src_file, dest)
        created_files.append(rel_dest)

    # Ensure core optional directories exist so health/recall work cleanly out of the box.
    for dir_key in ("memory", "state", "cognition", "safeguards"):
        raw = cfg.get("text", {}).get(dir_key)
        if isinstance(raw, str) and raw.strip():
            (root / raw).mkdir(parents=True, exist_ok=True)

    fts5_ok = check_fts5_available()
    zstd_ok = check_zstd_available()
    age_ok = check_age_available()
    wb_py = detect_workbuddy_python(home=home)
    models_configured = (runtime_dir / "models.env").is_file()
    core_ready = bool(fts5_ok and sys.version_info >= (3, 9))

    return {
        "ok": core_ready,
        "root": str(root),
        "lang": effective_lang,
        "os": platform.system().lower(),
        "os_detail": platform.platform(),
        "python_executable": _normalize_python_executable(sys.executable),
        "python_version": platform.python_version(),
        "fts5_available": fts5_ok,
        "zstd_available": zstd_ok,
        "age_available": age_ok,
        "workbuddy_python_detected": wb_py,
        "models_env_configured": models_configured,
        "core_mode_ready": core_ready,
        "paths_local_written": paths_local_written,
        "created_files": sorted(created_files),
        "existing_files_preserved": sorted(existing_files_preserved),
    }


def _estimate_source_bytes(adapter_name: str, src_path: Path, repo_root: Path) -> int:
    try:
        adapter = get_adapter(adapter_name, repo_root=repo_root)
    except (KeyError, ValueError):
        return 0
    files = iter_files(src_path, adapter.suffixes)
    if adapter_name in ("workbuddy", "qwen", "claude_code"):
        files = [f for f in files if not f.name.endswith(".ledger.jsonl")]
    total = 0
    for f in files:
        try:
            total += f.stat().st_size
        except OSError:
            continue
    return total


def discover_summary(
    *,
    repo_root: Path | None = None,
    home: Path | None = None,
    scan_root: Path | None = None,
) -> dict[str, Any]:
    """Read-only real-log discovery summary with large-history guardrail and empty-history guidance."""
    root = repo_root_of(repo_root)
    raw = discover_sources(
        repo_root=root,
        home=home,
        scan_root=scan_root,
        write_config=False,
    )
    items: list[dict[str, Any]] = []
    total_files = 0
    total_bytes = 0
    for entry in raw.get("discovered") or []:
        adapter_name = str(entry["adapter"])
        src_p = Path(str(entry["src"]))
        est_bytes = _estimate_source_bytes(adapter_name, src_p, root)
        matched = int(entry.get("matched_files") or 0)
        total_files += matched
        total_bytes += est_bytes
        enriched = dict(entry)
        enriched["estimated_bytes"] = est_bytes
        items.append(enriched)

    discovered_count = len(items)
    large_history_hint: str | None = None
    wheel_mode = _is_installed_wheel()
    if discovered_count > 0:
        recommended_mode = "real_log_first_hydrate"
        if total_files > LARGE_HISTORY_FILES_THRESHOLD or total_bytes > LARGE_HISTORY_BYTES_THRESHOLD:
            tick_since_cmd = (
                "secondbrain capture tick --with-index --since-days 30"
                if wheel_mode
                else "python3 -m lever_secondbrain.capture.cli tick --with-index --since-days 30"
            )
            large_history_hint = (
                f"Detected large local history ({total_files} files, {round(total_bytes / (1024 * 1024), 1)} MiB). "
                "Consider fast initial hydration with "
                f"`{tick_since_cmd}` "
                "and backfilling older history later."
            )
        if wheel_mode:
            next_step_hint = (
                "Review discovered sources and previews, confirm immutable 01-memory vs mutable 02-spaces routing, "
                "then run `secondbrain capture discover --write-config` and "
                "`secondbrain capture tick --with-index --json`."
            )
        else:
            next_step_hint = (
                "Review discovered sources and previews, confirm immutable 01-memory vs mutable 02-spaces routing, "
                "then run `python3 -m lever_secondbrain.capture.cli discover --write-config` and "
                "`python3 -m lever_secondbrain.capture.cli tick --with-index --json`."
            )
    else:
        recommended_mode = "empty_local_history"
        if wheel_mode:
            next_step_hint = (
                "No local agent logs found yet. Run `secondbrain init --demo --json` "
                "to try SecondBrain in an isolated sandbox (.runtime/demo-vault/), or connect MCP "
                "with `secondbrain init --install-mcp <host>` to accumulate memories starting from your next chat."
            )
        else:
            next_step_hint = (
                "No local agent logs found yet. Run `python3 -m lever_secondbrain.runtime.init --demo --json` "
                "to try SecondBrain in an isolated sandbox (.runtime/demo-vault/), or connect MCP "
                "with `--install-mcp <host>` to accumulate memories starting from your next chat."
            )

    return {
        "ok": True,
        "status": "ok",
        "root": str(root),
        "discovered_count": discovered_count,
        "total_matched_files": total_files,
        "total_estimated_bytes": total_bytes,
        "recommended_mode": recommended_mode,
        "large_history_hint": large_history_hint,
        "next_step_hint": next_step_hint,
        "discovered": items,
    }


def _snapshot_tree(path: Path) -> list[tuple[str, str, int, int]]:
    """Capture a lightweight sorted snapshot of a directory tree for isolation verification."""
    if not path.exists():
        return []
    snap: list[tuple[str, str, int, int]] = []
    for p in sorted(path.rglob("*")):
        rel = p.relative_to(path).as_posix()
        try:
            st = p.lstat()
        except OSError:
            continue
        kind = "d" if stat.S_ISDIR(st.st_mode) else ("l" if stat.S_ISLNK(st.st_mode) else "f")
        snap.append((rel, kind, int(st.st_size), int(st.st_mtime_ns)))
    return snap


def _resolve_safe_demo_dir(root: Path, demo_dir: Path | None) -> Path:
    repo_resolved = root.resolve()
    default_dir = (repo_resolved / ".runtime" / "demo-vault").resolve()
    target = default_dir if demo_dir is None else demo_dir.expanduser().resolve()
    vault_path = load_paths(root)["vault"].resolve()
    if target == target.parent:
        raise InitError(f"refusing to use filesystem root as demo directory: {target}")
    if target == repo_resolved:
        raise InitError("refusing to use repository root as demo directory")
    # Reject any ancestor of repository root or real vault (protects repo, .runtime/, and vault/).
    for protected_descendant, label in ((repo_resolved, "repository root"), (vault_path, "real vault")):
        try:
            protected_descendant.relative_to(target)
            raise InitError(f"refusing to use ancestor of {label} as demo directory: {target}")
        except ValueError:
            pass
    # Reject any path inside real vault/ (even when vault/ lives outside repo_root via paths.local.toml).
    try:
        target.relative_to(vault_path)
        raise InitError(f"refusing to place demo sandbox inside real vault: {target}")
    except ValueError:
        pass
    # Inside the repository, only the dedicated .runtime/demo-vault sandbox path is permitted
    # (rejects .runtime/, lever_secondbrain/, templates/, docs/, etc.).
    if target != default_dir:
        try:
            target.relative_to(repo_resolved)
            raise InitError(
                f"refusing to place custom demo directory inside repository ({target}); "
                f"use default {default_dir} or an external path"
            )
        except ValueError:
            pass
    return target


def run_demo(
    *,
    repo_root: Path | None = None,
    demo_dir: Path | None = None,
) -> dict[str, Any]:
    """Run an end-to-end isolated sandbox demo under .runtime/demo-vault/ without touching real vault/."""
    root = repo_root_of(repo_root)
    default_dir = (root.resolve() / ".runtime" / "demo-vault").resolve()
    target = _resolve_safe_demo_dir(root, demo_dir)
    real_vault = load_paths(root)["vault"].resolve()
    vault_before = _snapshot_tree(real_vault)

    if target.exists():
        if not target.is_dir():
            raise InitError(f"refusing to overwrite non-directory path as demo sandbox: {target}")
        has_marker = (target / DEMO_MARKER_FILENAME).is_file()
        is_empty = not any(target.iterdir())
        if target != default_dir and not has_marker and not is_empty:
            raise InitError(
                f"refusing to overwrite existing non-demo directory {target}: "
                f"missing {DEMO_MARKER_FILENAME}"
            )
        if target == default_dir and not has_marker and not is_empty:
            raise InitError(
                f"refusing to overwrite existing {target} without {DEMO_MARKER_FILENAME}"
            )
        shutil.rmtree(target)
    (target / "lever_secondbrain").mkdir(parents=True, exist_ok=True)
    (target / ".runtime").mkdir(parents=True, exist_ok=True)
    (target / DEMO_MARKER_FILENAME).write_text("secondbrain-isolated-demo\n", encoding="utf-8")

    pkg_root = Path(__file__).resolve().parents[2]
    paths_src = (root / "lever_secondbrain" / "paths.toml") if (root / "lever_secondbrain" / "paths.toml").is_file() else (pkg_root / "lever_secondbrain" / "paths.toml")
    shutil.copy2(paths_src, target / "lever_secondbrain" / "paths.toml")

    init_workspace(repo_root=target, lang="en", template_source_root=root)

    # 1. Principle entry
    principles_file = target / "vault" / "00-principles" / "00-personal-principles.md"
    principles_file.write_text(
        principles_file.read_text(encoding="utf-8").rstrip()
        + "\n\n## Demo Principle\n"
        "- Never rewrite raw immutable 01-memory logs; keep derived views recomputable in 02-spaces.\n",
        encoding="utf-8",
    )

    # 2. Two cross-day dialogues in 01-memory/dialogue/
    day1_ts = dt.datetime(2026, 12, 26, 10, 15, 0).astimezone()
    day2_ts = dt.datetime(2026, 12, 27, 14, 30, 0).astimezone()
    res_d1 = append_entry(
        CaptureEntry(
            timestamp=day1_ts,
            source="demo-host",
            role="user",
            kind="dialogue",
            session="demo-sess-01",
            entry_id="demo-u1",
            content="We decided that active retrieval practice beats passive rereading for long-term recall.",
        ),
        repo_root=target,
    )
    append_entry(
        CaptureEntry(
            timestamp=day1_ts + dt.timedelta(seconds=30),
            source="demo-host",
            role="assistant",
            kind="dialogue",
            session="demo-sess-01",
            entry_id="demo-a1",
            content="Logged: active retrieval beats rereading; linking to verifiable coordinates.",
        ),
        repo_root=target,
    )
    append_entry(
        CaptureEntry(
            timestamp=day2_ts,
            source="demo-host",
            role="user",
            kind="dialogue",
            session="demo-sess-02",
            entry_id="demo-u2",
            content="Follow-up next day: keep immutable logs append-only and never overwrite user files.",
        ),
        repo_root=target,
    )

    # 3. Confirmed cognition page referencing day-1 coordinate
    cognition_file = target / "vault" / "02-spaces" / "cognition" / "formal" / "retrieval-beats-rereading.md"
    cognition_file.parent.mkdir(parents=True, exist_ok=True)
    cognition_file.write_text(
        "---\n"
        "title: Active retrieval beats passive rereading\n"
        "authority: confirmed\n"
        "pinned: true\n"
        "updated: 2026-12-27\n"
        f"sources:\n  - {res_d1.coordinate}\n"
        "---\n\n"
        "# Active retrieval beats passive rereading\n\n"
        "## Core Judgment\n"
        "Active retrieval practice builds durable recall far better than passive rereading.\n\n"
        "## Source Coordinates\n"
        f"- `{res_d1.coordinate}`\n",
        encoding="utf-8",
    )

    # 4. ai-stop protected test note (must never leak into FTS5 or sb_recall)
    append_entry(
        CaptureEntry(
            timestamp=day2_ts + dt.timedelta(minutes=5),
            source="demo-note",
            role="note",
            kind="note",
            entry_id="demo-stop-1",
            content=f"ai-stop: true\nPrivate test note containing {DEMO_STOP_CANARY}",
        ),
        repo_root=target,
    )

    fts_res = FTS.index_memory(repo_root=target)
    upper_res = UI.index_upper(repo_root=target)

    recall_res = RS.recall(repo_root=target, query="retrieval", record_audit=False)
    preflight_res = RS.preflight(repo_root=target, target="rewrite immutable memory", record_audit=False)
    stop_recall = RS.recall(repo_root=target, query=DEMO_STOP_CANARY, record_audit=False)
    stop_fts = FTS.search(DEMO_STOP_CANARY, repo_root=target)
    ai_stop_leaked = bool(int(stop_recall.get("total_hits") or 0) > 0 or stop_fts.get("hits"))

    health_res = HEALTH.collect_health(repo_root=target)
    vault_after = _snapshot_tree(real_vault)
    real_vault_untouched = vault_before == vault_after
    return {
        "ok": (
            real_vault_untouched
            and (not ai_stop_leaked)
            and (health_res.get("status") == "ok")
            and int(recall_res.get("total_hits") or 0) > 0
        ),
        "mode": "demo_sandbox",
        "demo_dir": str(target),
        "real_vault_untouched": real_vault_untouched,
        "samples_written": {
            "principles": 1,
            "confirmed_cognition": 1,
            "ai_stop_notes": 1,
            "cross_day_dialogues": 2,
        },
        "fts_entries_indexed": int(fts_res.get("entries_indexed") or 0),
        "upper_docs_indexed": int(upper_res.get("doc_count") or 0),
        "recall_query": "retrieval",
        "recall_hits": int(recall_res.get("total_hits") or 0),
        "recall_sections": sorted((recall_res.get("sections") or {}).keys()),
        "preflight_query": "rewrite immutable memory",
        "preflight_hits": int(preflight_res.get("total_hits") or 0),
        "ai_stop_leaked": ai_stop_leaked,
        "health_status": health_res.get("status"),
        "cleanup_command": (
            "secondbrain init --clean-demo"
            if _is_installed_wheel()
            else "python3 -m lever_secondbrain.runtime.init --clean-demo"
        ),
    }


def clean_demo(
    *,
    repo_root: Path | None = None,
    demo_dir: Path | None = None,
) -> dict[str, Any]:
    """Safely remove the isolated demo sandbox directory."""
    root = repo_root_of(repo_root)
    target = _resolve_safe_demo_dir(root, demo_dir)
    if not target.exists():
        return {"ok": True, "removed": False, "demo_dir": str(target), "reason": "not_found"}
    if not target.is_dir():
        raise InitError(f"refusing to delete non-directory path: {target}")
    has_marker = (target / DEMO_MARKER_FILENAME).is_file()
    is_empty = not any(target.iterdir())
    if not has_marker and not is_empty:
        raise InitError(
            f"refusing to delete {target}: non-demo content present (missing {DEMO_MARKER_FILENAME})"
        )
    shutil.rmtree(target)
    return {"ok": True, "removed": True, "demo_dir": str(target)}


def build_mcp_server_entry(
    host: str,
    *,
    repo_root: Path,
    python_executable: str | None = None,
    home: Path | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    if host not in SUPPORTED_HOSTS:
        raise InitError(f"unsupported host {host!r}; choose from: {', '.join(SUPPORTED_HOSTS)}")
    root_str = str(repo_root.resolve())
    caller = HOST_CALLER_MAP[host]
    py_exe = resolve_python_for_host(host, python_override=python_executable, home=home, os_name=os_name)
    entry: dict[str, Any] = {
        "command": py_exe,
        "args": [
            "-m",
            "lever_secondbrain.mcp.server",
            "--root",
            root_str,
            "--caller",
            caller,
        ],
        "cwd": root_str,
        "env": {
            "SB_REPO_ROOT": root_str,
            "SB_CALLER": caller,
        },
    }
    if host == "workbuddy":
        entry = {
            "type": "stdio",
            **entry,
            "disabled": False,
        }
    return entry


def render_codex_toml_block(entry: dict[str, Any]) -> str:
    args_toml = ", ".join(json.dumps(str(a), ensure_ascii=False) for a in entry["args"])
    lines = [
        "[mcp_servers.secondbrain]",
        f'command = {json.dumps(str(entry["command"]), ensure_ascii=False)}',
        f"args = [{args_toml}]",
        f'cwd = {json.dumps(str(entry["cwd"]), ensure_ascii=False)}',
        "",
        "[mcp_servers.secondbrain.env]",
    ]
    for k, v in (entry.get("env") or {}).items():
        lines.append(f"{k} = {json.dumps(str(v), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def print_mcp_config(
    host: str,
    *,
    repo_root: Path | None = None,
    python_executable: str | None = None,
    home: Path | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    entry = build_mcp_server_entry(
        host,
        repo_root=root,
        python_executable=python_executable,
        home=home,
        os_name=os_name,
    )
    if host == "codex":
        rendered = render_codex_toml_block(entry)
        fmt = "toml"
    else:
        rendered = json.dumps({"mcpServers": {"secondbrain": entry}}, ensure_ascii=False, indent=2) + "\n"
        fmt = "json"
    return {
        "ok": True,
        "host": host,
        "format": fmt,
        "default_config_path": str(default_host_config_path(host, home=home)),
        "entry": entry,
        "rendered": rendered,
    }


def _merge_codex_toml(existing_text: str, entry: dict[str, Any]) -> tuple[str, list[str]]:
    """Upsert [mcp_servers.secondbrain] in a Codex config.toml while preserving all other sections."""
    preserved_servers: list[str] = []
    if existing_text.strip():
        try:
            parsed_before = toml_loads(existing_text)
        except ValueError as exc:
            raise InitError(f"existing Codex TOML config is invalid; refusing to modify: {exc}") from None
        mcp_tbl = parsed_before.get("mcp_servers")
        if isinstance(mcp_tbl, dict):
            preserved_servers = sorted(k for k in mcp_tbl.keys() if k != "secondbrain")

    eol = "\r\n" if "\r\n" in existing_text else "\n"
    normalized_existing = existing_text.replace("\r\n", "\n")

    kept_lines: list[str] = []
    skipping = False
    for line in normalized_existing.splitlines(keepends=True):
        parts = _parse_toml_header_parts(line)
        if parts is not None:
            if len(parts) >= 2 and parts[0] == "mcp_servers" and parts[1] == "secondbrain":
                skipping = True
                continue
            skipping = False
        if not skipping:
            kept_lines.append(line)

    prefix = "".join(kept_lines).rstrip()
    block = render_codex_toml_block(entry)
    merged_lf = (prefix + "\n\n" + block) if prefix else block

    try:
        parsed_after = toml_loads(merged_lf)
    except ValueError as exc:
        raise InitError(f"merged Codex TOML failed validation: {exc}") from None
    after_mcp = parsed_after.get("mcp_servers")
    if not isinstance(after_mcp, dict) or "secondbrain" not in after_mcp:
        raise InitError("merged Codex TOML missing [mcp_servers.secondbrain]")
    for prev_srv in preserved_servers:
        if prev_srv not in after_mcp:
            raise InitError(f"merged Codex TOML lost existing MCP server {prev_srv!r}")
    merged = merged_lf.replace("\n", "\r\n") if eol == "\r\n" else merged_lf
    return merged, preserved_servers


def _merge_json_mcp(existing_text: str, entry: dict[str, Any]) -> tuple[str, list[str]]:
    """Upsert mcpServers.secondbrain in a JSON host config while preserving all other keys & servers."""
    if existing_text.strip():
        try:
            data = json.loads(existing_text)
        except ValueError as exc:
            raise InitError(f"existing JSON MCP config is invalid; refusing to modify: {exc}") from None
        if not isinstance(data, dict):
            raise InitError("existing JSON MCP config must be a JSON object")
    else:
        data = {}

    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise InitError("existing JSON config field 'mcpServers' is not an object; refusing to modify")

    preserved_servers = sorted(k for k in servers.keys() if k != "secondbrain")
    servers["secondbrain"] = entry
    merged = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return merged, preserved_servers


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            try:
                os.chmod(tmp_path, mode if mode is not None else 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


_PREVIEW_SENSITIVE_KEY_RE = re.compile(
    r"(?:api[_-]?key|token|secret|password|passwd|pwd|auth|authorization|credential|cookie|bearer|private[_-]?key|session[_-]?key)",
    re.IGNORECASE,
)
_TOML_INLINE_KV_RE = re.compile(r'([A-Za-z0-9_.-]+|"[^"]+"|\'[^\']+\')\s*=\s*("(?:\\.|[^"\\])*"|\'[^\']*\')')
_TOML_KEY_EQ_RE = re.compile(r'^(\s*)([A-Za-z0-9_.-]+|"[^"]+"|\'[^\']+\')(\s*=\s*)(.*)$')


def _toml_section_parts(section: str) -> list[str]:
    """Split a TOML table header or dotted key into unquoted path segments."""
    parts: list[tuple[str, bool]] = []
    buf: list[str] = []
    was_quoted = False
    quote: str | None = None
    escaped = False
    saw_dot = False
    esc_map = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
    for ch in section.strip():
        if escaped:
            buf.append(esc_map.get(ch, ch))
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            continue
        if ch in ('"', "'"):
            quote = ch
            was_quoted = True
        elif ch == ".":
            seg = "".join(buf)
            if not was_quoted and not seg:
                return []
            parts.append((seg if was_quoted else seg.strip(), was_quoted))
            buf = []
            was_quoted = False
            saw_dot = True
        elif not ch.isspace():
            buf.append(ch)
    if quote is not None:
        return []
    seg = "".join(buf)
    if was_quoted or seg.strip():
        parts.append((seg if was_quoted else seg.strip(), was_quoted))
    elif saw_dot:
        return []
    return [part for part, quoted in parts if quoted or part]


def _parse_toml_header_parts(line: str) -> list[str] | None:
    """Parse `[table.path]` or `[[array.path]]` header into segments, respecting quotes."""
    s = line.strip()
    if not s.startswith("["):
        return None
    is_array = s.startswith("[[")
    idx = 2 if is_array else 1
    quote: str | None = None
    escaped = False
    n = len(s)
    close_pos = -1
    while idx < n:
        ch = s[idx]
        if escaped:
            escaped = False
            idx += 1
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            idx += 1
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            idx += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            idx += 1
            continue
        if ch == "]":
            if is_array:
                if idx + 1 < n and s[idx + 1] == "]":
                    close_pos = idx
                    break
                return None
            close_pos = idx
            break
        idx += 1
    if close_pos < 0 or quote is not None:
        return None
    after_start = close_pos + (2 if is_array else 1)
    trailing = s[after_start:].strip()
    if trailing and not trailing.startswith("#"):
        return None
    inner = s[2 if is_array else 1 : close_pos].strip()
    if not inner:
        return None
    in_q: str | None = None
    esc = False
    for ch in inner:
        if esc:
            esc = False
            continue
        if in_q == '"' and ch == "\\":
            esc = True
            continue
        if in_q is not None:
            if ch == in_q:
                in_q = None
            continue
        if ch in ('"', "'"):
            in_q = ch
        elif ch in (",", "=", "[", "]"):
            return None
    parts = _toml_section_parts(inner)
    return parts if parts else None


def _split_toml_value_and_comment(rhs: str) -> tuple[str, str]:
    """Split TOML RHS into (value, trailing_comment) respecting quoted strings."""
    quote: str | None = None
    escaped = False
    for i, ch in enumerate(rhs):
        if escaped:
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "#":
            val = rhs[:i].rstrip()
            comment = rhs[len(val):]
            return val, comment
    return rhs.rstrip(), ""


def _bracket_balance_delta(text: str) -> int:
    """Return net open bracket/brace delta outside quoted strings."""
    quote: str | None = None
    escaped = False
    delta = 0
    for ch in text:
        if escaped:
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch in ("[", "{"):
            delta += 1
        elif ch in ("]", "}"):
            delta -= 1
    return delta


def _redact_json_obj_for_preview(
    obj: Any,
    *,
    repo_root: Path,
    server_name: str | None = None,
    in_secret_map: bool = False,
) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            k_str = str(k)
            if k_str in ("mcpServers", "mcp", "mcp_servers") and isinstance(v, dict):
                out[k] = {
                    srv_k: _redact_json_obj_for_preview(
                        srv_v, repo_root=repo_root, server_name=str(srv_k), in_secret_map=False
                    )
                    for srv_k, srv_v in v.items()
                }
                continue
            is_other_secret_container = (
                server_name is not None
                and server_name != "secondbrain"
                and k_str.lower() in ("env", "headers")
            )
            key_sensitive = bool(_PREVIEW_SENSITIVE_KEY_RE.search(k_str))
            child_secret = in_secret_map or is_other_secret_container or key_sensitive
            if isinstance(v, dict):
                out[k] = _redact_json_obj_for_preview(
                    v,
                    repo_root=repo_root,
                    server_name=server_name,
                    in_secret_map=child_secret,
                )
            elif isinstance(v, list):
                out[k] = _redact_json_obj_for_preview(
                    v,
                    repo_root=repo_root,
                    server_name=server_name,
                    in_secret_map=child_secret,
                )
            elif child_secret:
                out[k] = "" if v == "" else ("<redacted>" if v is not None else None)
            elif isinstance(v, str):
                out[k] = privacy_mod.redact(v, repo_root)
            else:
                out[k] = v
        return out
    if isinstance(obj, list):
        return [
            _redact_json_obj_for_preview(
                item, repo_root=repo_root, server_name=server_name, in_secret_map=in_secret_map
            )
            for item in obj
        ]
    if in_secret_map:
        return "" if obj == "" else ("<redacted>" if obj is not None else None)
    if isinstance(obj, str):
        return privacy_mod.redact(obj, repo_root)
    return obj


def _redact_toml_for_preview(text: str, *, repo_root: Path) -> str:
    if not text:
        return text
    out_lines: list[str] = []
    cur_parts: list[str] = []
    multiline_bracket_depth = 0
    multiline_quote: str | None = None
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]

        if multiline_quote is not None:
            if multiline_quote in body:
                multiline_quote = None
            continue
        if multiline_bracket_depth > 0:
            val_part, _ = _split_toml_value_and_comment(body)
            multiline_bracket_depth = max(0, multiline_bracket_depth + _bracket_balance_delta(val_part))
            continue

        stripped = body.strip()
        header_parts = _parse_toml_header_parts(stripped)
        if header_parts is not None:
            cur_parts = header_parts
            out_lines.append(line)
            continue

        m_asg = _TOML_KEY_EQ_RE.match(body)
        if m_asg:
            indent, key_raw, eq, rhs_raw = m_asg.groups()
            key_parts = _toml_section_parts(key_raw)
            full_parts = cur_parts + key_parts
            val_part, comment = _split_toml_value_and_comment(rhs_raw)
            val_strip = val_part.strip()

            is_other_mcp = (
                len(full_parts) >= 2
                and full_parts[0] == "mcp_servers"
                and full_parts[1] != "secondbrain"
            )
            is_other_secret_container_leaf = (
                is_other_mcp
                and len(full_parts) >= 3
                and full_parts[2].lower() in ("env", "headers")
            )
            key_sensitive = any(_PREVIEW_SENSITIVE_KEY_RE.search(seg) for seg in key_parts)
            is_inline_secret_table = (
                is_other_secret_container_leaf
                and len(full_parts) == 3
                and val_strip.startswith("{")
            )

            if is_inline_secret_table:
                delta = _bracket_balance_delta(val_strip)
                safe_comment = privacy_mod.redact(comment, repo_root) if comment else ""
                if delta > 0:
                    multiline_bracket_depth = delta
                    out_lines.append(f'{indent}{key_raw}{eq}{{ "<redacted>" = "<redacted>" }}{safe_comment}{eol}')
                else:
                    red_inline = _TOML_INLINE_KV_RE.sub(r'\1 = "<redacted>"', val_part)
                    out_lines.append(f"{indent}{key_raw}{eq}{red_inline}{safe_comment}{eol}")
                continue

            if is_other_secret_container_leaf or key_sensitive:
                if val_strip.startswith('"""') and val_strip.count('"""') < 2:
                    multiline_quote = '"""'
                elif val_strip.startswith("'''") and val_strip.count("'''") < 2:
                    multiline_quote = "'''"
                else:
                    delta = _bracket_balance_delta(val_strip)
                    if delta > 0:
                        multiline_bracket_depth = delta
                safe_comment = privacy_mod.redact(comment, repo_root) if comment else ""
                out_lines.append(f'{indent}{key_raw}{eq}"<redacted>"{safe_comment}{eol}')
                continue

        out_lines.append(privacy_mod.redact(line, repo_root))
    return "".join(out_lines)


def _redact_mcp_preview_text(text: str, fmt: str, *, repo_root: Path) -> str:
    """Return a privacy-safe preview string with third-party MCP secrets redacted.

    Never used for actual disk writes; only used for stdout/JSON dry-run diffs & previews.
    """
    if not text.strip():
        return text
    if fmt == "json":
        try:
            parsed = json.loads(text)
            redacted = _redact_json_obj_for_preview(parsed, repo_root=repo_root)
            return json.dumps(redacted, indent=2, ensure_ascii=False) + "\n"
        except json.JSONDecodeError:
            return privacy_mod.redact(text, repo_root)
    return _redact_toml_for_preview(text, repo_root=repo_root)


def _choose_backup_path(target: Path) -> Path:
    """Return `<config>.bak` on first apply; never overwrite an existing initial `.bak`."""
    first = target.with_name(target.name + ".bak")
    if not first.exists():
        return first
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    cand = target.with_name(f"{target.name}.bak.{stamp}")
    if not cand.exists():
        return cand
    idx = 1
    while True:
        numbered = target.with_name(f"{target.name}.bak.{stamp}.{idx}")
        if not numbered.exists():
            return numbered
        idx += 1


def install_mcp_config(
    host: str,
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    apply: bool = False,
    python_executable: str | None = None,
    home: Path | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    """Losslessly merge SecondBrain MCP config into a host file (dry-run by default)."""
    if host not in SUPPORTED_HOSTS:
        raise InitError(f"unsupported host {host!r}; choose from: {', '.join(SUPPORTED_HOSTS)}")
    root = repo_root_of(repo_root)
    target = (
        config_path.expanduser().resolve()
        if config_path is not None
        else default_host_config_path(host, home=home)
    )
    entry = build_mcp_server_entry(
        host,
        repo_root=root,
        python_executable=python_executable,
        home=home,
        os_name=os_name,
    )
    existed = target.is_file()
    existing_bytes = target.read_bytes() if existed else b""
    try:
        existing_text = existing_bytes.decode("utf-8") if existed else ""
    except UnicodeDecodeError as exc:
        raise InitError(f"existing host config {target} is not valid UTF-8: {exc}") from None
    orig_mode = stat.S_IMODE(target.stat().st_mode) if existed else None

    if host == "codex":
        fmt = "toml"
        merged_text, preserved_servers = _merge_codex_toml(existing_text, entry)
    else:
        fmt = "json"
        merged_text, preserved_servers = _merge_json_mcp(existing_text, entry)

    backup_path = _choose_backup_path(target)
    before_preview = _redact_mcp_preview_text(existing_text, fmt, repo_root=root)
    after_preview = _redact_mcp_preview_text(merged_text, fmt, repo_root=root)
    diff_lines = list(
        difflib.unified_diff(
            before_preview.splitlines(keepends=True),
            after_preview.splitlines(keepends=True),
            fromfile=f"{target} (before, redacted preview)",
            tofile=f"{target} (after, redacted preview)",
        )
    )
    diff_text = "".join(diff_lines)

    backup_created = False
    if apply:
        target.parent.mkdir(parents=True, exist_ok=True)
        if existed:
            fd_bak, tmp_bak_name = tempfile.mkstemp(
                dir=str(target.parent), prefix=f".{backup_path.name}.", suffix=".tmp"
            )
            tmp_bak = Path(tmp_bak_name)
            try:
                if os.name != "nt":
                    try:
                        os.chmod(tmp_bak, 0o600)
                    except OSError:
                        pass
                with os.fdopen(fd_bak, "wb") as bf:
                    bf.write(existing_bytes)
                    bf.flush()
                    os.fsync(bf.fileno())
                os.replace(tmp_bak, backup_path)
            except BaseException:
                try:
                    tmp_bak.unlink()
                except OSError:
                    pass
                raise
            backup_created = True
        _atomic_write_text(target, merged_text, mode=orig_mode)

    return {
        "ok": True,
        "host": host,
        "format": fmt,
        "config_path": str(target),
        "existed": existed,
        "dry_run": not apply,
        "applied": bool(apply),
        "backup_path": str(backup_path) if existed else None,
        "backup_created": backup_created,
        "preserved_servers": preserved_servers,
        "preview_redacted": True,
        "entry": entry,
        "diff": diff_text,
        "merged_content": after_preview,
    }


def _normalize_platform(os_name: str | None = None) -> str:
    eff = (os_name or platform.system()).strip().lower()
    if eff == "darwin" or eff.startswith("mac"):
        return "darwin"
    if eff.startswith("linux"):
        return "linux"
    if eff.startswith("win"):
        return "windows"
    raise InitError(f"unsupported operating system for scheduler management: {os_name or platform.system()!r}")


def _validate_interval_minutes(interval_minutes: int) -> int:
    if isinstance(interval_minutes, bool) or not isinstance(interval_minutes, int):
        raise InitError("interval_minutes must be an integer")
    if interval_minutes < MIN_SCHEDULER_INTERVAL_MINUTES or interval_minutes > MAX_SCHEDULER_INTERVAL_MINUTES:
        raise InitError(
            f"interval_minutes must be between {MIN_SCHEDULER_INTERVAL_MINUTES} and "
            f"{MAX_SCHEDULER_INTERVAL_MINUTES}, got {interval_minutes}"
        )
    return interval_minutes


def _cron_schedule_expr(interval_minutes: int) -> str:
    mins = _validate_interval_minutes(interval_minutes)
    if mins == 1:
        return "* * * * *"
    if mins < 60:
        return f"*/{mins} * * * *"
    if mins == 60:
        return "0 * * * *"
    if mins == 1440:
        return "0 0 * * *"
    if mins % 60 == 0:
        hours = mins // 60
        return f"0 */{hours} * * *"
    raise InitError(
        f"cron scheduler requires interval_minutes in 1..59 or a multiple of 60 (up to 1440), got {mins}"
    )


def _escape_crontab_cmd(cmd: str) -> str:
    return cmd.replace("%", r"\%")


def _render_cron_block(repo_root: Path, python_exe: str, interval_minutes: int) -> str:
    expr = _cron_schedule_expr(interval_minutes)
    root_str = str(repo_root.resolve())
    log_path = str((repo_root.resolve() / ".runtime" / "logs" / "capture_tick.log"))
    cmd = (
        f"cd {shlex.quote(root_str)} && "
        f"{shlex.quote(python_exe)} -m lever_secondbrain.capture.cli tick --with-index --root {shlex.quote(root_str)} "
        f">> {shlex.quote(log_path)} 2>&1"
    )
    return f"{CRON_BLOCK_BEGIN}\n{expr} {_escape_crontab_cmd(cmd)}\n{CRON_BLOCK_END}\n"


def _merge_crontab_text(existing_text: str, block: str) -> tuple[str, bool]:
    """Losslessly upsert the marked secondbrain-capture crontab block while preserving all other entries."""
    normalized = existing_text.replace("\r\n", "\n")
    lines = normalized.splitlines(keepends=True)
    begin_indices = [i for i, ln in enumerate(lines) if ln.strip() == CRON_BLOCK_BEGIN]
    end_indices = [i for i, ln in enumerate(lines) if ln.strip() == CRON_BLOCK_END]

    if len(begin_indices) != len(end_indices) or len(begin_indices) > 1:
        raise InitError(
            "existing crontab has unbalanced or duplicate secondbrain-capture markers; refusing to modify"
        )
    if begin_indices:
        b_idx, e_idx = begin_indices[0], end_indices[0]
        if e_idx < b_idx:
            raise InitError("existing crontab has reversed secondbrain-capture markers; refusing to modify")
        block_lines = block.splitlines(keepends=True)
        merged_lines = lines[:b_idx] + block_lines + lines[e_idx + 1 :]
        merged = "".join(merged_lines)
        if merged and not merged.endswith("\n"):
            merged += "\n"
        return merged, True

    prefix = normalized.rstrip("\n")
    merged = (prefix + "\n\n" + block) if prefix else block
    return merged, False


def _remove_crontab_block(existing_text: str) -> tuple[str, bool]:
    """Remove only the marked secondbrain-capture block from crontab text."""
    normalized = existing_text.replace("\r\n", "\n")
    lines = normalized.splitlines(keepends=True)
    begin_indices = [i for i, ln in enumerate(lines) if ln.strip() == CRON_BLOCK_BEGIN]
    end_indices = [i for i, ln in enumerate(lines) if ln.strip() == CRON_BLOCK_END]

    if not begin_indices and not end_indices:
        return normalized, False
    if len(begin_indices) != len(end_indices) or len(begin_indices) > 1:
        raise InitError(
            "existing crontab has unbalanced or duplicate secondbrain-capture markers; refusing to modify"
        )
    b_idx, e_idx = begin_indices[0], end_indices[0]
    if e_idx < b_idx:
        raise InitError("existing crontab has reversed secondbrain-capture markers; refusing to modify")

    before = "".join(lines[:b_idx]).rstrip("\n")
    after = "".join(lines[e_idx + 1 :]).lstrip("\n")
    if before and after:
        remaining = before + "\n\n" + after
    elif before:
        remaining = before + "\n"
    elif after:
        remaining = after
    else:
        remaining = ""
    if remaining and not remaining.endswith("\n"):
        remaining += "\n"
    return remaining, True


def _read_current_crontab() -> str:
    try:
        proc = subprocess.run(
            ["crontab", "-l"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise InitError(f"crontab binary not found: {exc}") from None
    if proc.returncode == 0:
        return proc.stdout
    err = (proc.stderr or "").strip()
    if "no crontab" in err.lower():
        return ""
    raise InitError(f"failed to read current user crontab (exit {proc.returncode}): {err or 'unknown error'}")


def _write_current_crontab(content: str) -> None:
    try:
        proc = subprocess.run(
            ["crontab", "-"],
            input=content,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise InitError(f"crontab binary not found: {exc}") from None
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise InitError(f"failed to install updated crontab (exit {proc.returncode}): {err or 'unknown error'}")


def _render_launchd_plist(repo_root: Path, python_exe: str, interval_minutes: int) -> str:
    root_resolved = repo_root.resolve()
    log_dir = root_resolved / ".runtime" / "logs"
    plist_obj: dict[str, Any] = {
        "Label": MACOS_LAUNCHD_LABEL,
        "ProgramArguments": [
            python_exe,
            "-m",
            "lever_secondbrain.capture.cli",
            "tick",
            "--with-index",
            "--root",
            str(root_resolved),
            "--json",
        ],
        "WorkingDirectory": str(root_resolved),
        "StartInterval": _validate_interval_minutes(interval_minutes) * 60,
        "RunAtLoad": True,
        "StandardOutPath": str(log_dir / "scheduler.out.log"),
        "StandardErrorPath": str(log_dir / "scheduler.err.log"),
        "EnvironmentVariables": {
            "PYTHONUTF8": "1",
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    return plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")


def _is_managed_launchd_plist(plist_path: Path) -> bool:
    try:
        data = plistlib.loads(plist_path.read_bytes())
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if data.get("Label") != MACOS_LAUNCHD_LABEL:
        return False
    prog = data.get("ProgramArguments")
    return isinstance(prog, list) and any(
        ("lever_secondbrain.capture.cli" in str(arg) or "engine.capture.cli" in str(arg))
        for arg in prog
    )


def _macos_launchd_plist_path(home: Path | None = None) -> Path:
    h = (home or Path.home()).expanduser().resolve()
    return h / "Library" / "LaunchAgents" / f"{MACOS_LAUNCHD_LABEL}.plist"


def _run_launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["launchctl", *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise InitError(f"launchctl binary not found: {exc}") from None


def _is_launchd_not_loaded_error(proc: subprocess.CompletedProcess[str]) -> bool:
    combined = f"{proc.stderr or ''}\n{proc.stdout or ''}".lower()
    return any(
        needle in combined
        for needle in (
            "could not find service",
            "could not find specified service",
            "no such process",
            "not loaded",
            "service is not loaded",
        )
    )


def _apply_crontab_cas(
    repo_root: Path,
    *,
    expected_before: str,
    new_content: str,
) -> None:
    """Serialize crontab updates and reject concurrent external edits via CAS check."""
    lock_path = repo_root / ".runtime" / "locks" / "scheduler_crontab.lock"
    with file_lock(lock_path):
        latest = _read_current_crontab()
        if latest != expected_before:
            raise InitError(
                "user crontab changed concurrently while preparing update; "
                "refusing to overwrite with a stale snapshot"
            )
        _write_current_crontab(new_content)


def _resolve_windows_scheduler_script(repo_root: Path, script_name: str) -> Path:
    cand = resolve_template_path(repo_root, "windows", script_name)
    if cand is not None and cand.is_file():
        return cand
    raise InitError(f"Windows scheduler script not found: {repo_root.resolve() / 'templates' / 'windows' / script_name}")


def _windows_powershell_exe() -> str:
    return shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh") or "powershell.exe"


def install_scheduler(
    *,
    repo_root: Path | None = None,
    interval_minutes: int = DEFAULT_SCHEDULER_INTERVAL_MINUTES,
    apply: bool = False,
    python_executable: str | None = None,
    home: Path | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    """Install or preview a cross-platform background capture scheduler (dry-run by default)."""
    mins = _validate_interval_minutes(interval_minutes)
    plat = _normalize_platform(os_name)
    root = repo_root_of(repo_root).resolve()
    py_exe = _normalize_python_executable(str(python_executable) if python_executable else sys.executable)

    if plat == "darwin":
        plist_path = _macos_launchd_plist_path(home=home)
        if plist_path.is_symlink():
            raise InitError(f"refusing to write through symlinked launchd plist path: {plist_path}")
        existed = plist_path.exists()
        if existed and not _is_managed_launchd_plist(plist_path):
            raise InitError(
                f"refusing to overwrite unrelated launchd plist at {plist_path} "
                f"(expected managed label {MACOS_LAUNCHD_LABEL!r})"
            )
        existing_text = plist_path.read_text(encoding="utf-8") if existed else ""
        rendered = _render_launchd_plist(root, py_exe, mins)
        diff_text = "".join(
            difflib.unified_diff(
                existing_text.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile=f"{plist_path} (before)",
                tofile=f"{plist_path} (after)",
            )
        )
        uid = getattr(os, "getuid", lambda: 0)()
        domain_target = f"gui/{uid}"
        commands = [
            ["launchctl", "bootout", domain_target, str(plist_path)],
            ["launchctl", "bootstrap", domain_target, str(plist_path)],
        ]
        loaded = False
        if apply:
            (root / ".runtime" / "logs").mkdir(parents=True, exist_ok=True)
            _atomic_write_text(plist_path, rendered, mode=0o644)
            # Best-effort unload of any previous instance before bootstrapping.
            _run_launchctl(["bootout", domain_target, str(plist_path)])
            boot_proc = _run_launchctl(["bootstrap", domain_target, str(plist_path)])
            if boot_proc.returncode != 0:
                load_proc = _run_launchctl(["load", "-w", str(plist_path)])
                if load_proc.returncode != 0:
                    err = (boot_proc.stderr or load_proc.stderr or boot_proc.stdout or "").strip()
                    raise InitError(f"failed to load launchd plist {plist_path}: {err or 'launchctl failed'}")
            loaded = True
        return {
            "ok": True,
            "action": "install_scheduler",
            "platform": "darwin",
            "backend": "launchd",
            "label": MACOS_LAUNCHD_LABEL,
            "interval_minutes": mins,
            "target_path": str(plist_path),
            "python_executable": py_exe,
            "repo_root": str(root),
            "existed": existed,
            "dry_run": not apply,
            "applied": bool(apply),
            "loaded": loaded,
            "commands": commands,
            "diff": diff_text,
            "rendered": rendered,
        }

    if plat == "linux":
        block = _render_cron_block(root, py_exe, mins)
        crontab_available = True
        warning_msg: str | None = None
        try:
            existing_text = _read_current_crontab()
        except InitError as exc:
            if not apply and "crontab binary not found" in str(exc):
                existing_text = ""
                crontab_available = False
                warning_msg = (
                    "crontab binary not found in PATH; showing preview only. "
                    "Install cron (e.g. 'apt-get install cron' or 'apk add dcron') before running --apply."
                )
            else:
                raise
        merged_text, replaced = _merge_crontab_text(existing_text, block)
        diff_text = "".join(
            difflib.unified_diff(
                existing_text.splitlines(keepends=True),
                merged_text.splitlines(keepends=True),
                fromfile="crontab (before)",
                tofile="crontab (after)",
            )
        )
        if apply:
            (root / ".runtime" / "logs").mkdir(parents=True, exist_ok=True)
            _apply_crontab_cas(root, expected_before=existing_text, new_content=merged_text)
        out: dict[str, Any] = {
            "ok": True,
            "action": "install_scheduler",
            "platform": "linux",
            "backend": "crontab",
            "crontab_available": crontab_available,
            "markers": [CRON_BLOCK_BEGIN, CRON_BLOCK_END],
            "interval_minutes": mins,
            "python_executable": py_exe,
            "repo_root": str(root),
            "replaced_existing_block": replaced,
            "dry_run": not apply,
            "applied": bool(apply),
            "diff": diff_text,
            "rendered": block,
        }
        if warning_msg:
            out["warning"] = warning_msg
        return out

    # Windows
    script_path = _resolve_windows_scheduler_script(root, "register_capture_task.ps1")
    ps_exe = _windows_powershell_exe()
    cmd = [
        ps_exe,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        "-RepoRoot",
        str(root),
        "-PythonExe",
        py_exe,
        "-IntervalMinutes",
        str(mins),
        "-TaskName",
        WINDOWS_SCHEDULER_TASK_NAME,
    ]
    stdout_text = ""
    if apply:
        (root / ".runtime" / "logs").mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise InitError(f"PowerShell executable not found: {exc}") from None
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise InitError(f"failed to register Windows scheduled task (exit {proc.returncode}): {err or 'unknown error'}")
        stdout_text = (proc.stdout or "").strip()
    return {
        "ok": True,
        "action": "install_scheduler",
        "platform": "windows",
        "backend": "scheduled_task",
        "task_name": WINDOWS_SCHEDULER_TASK_NAME,
        "interval_minutes": mins,
        "script_path": str(script_path),
        "repo_root": str(root),
        "dry_run": not apply,
        "applied": bool(apply),
        "command": cmd,
        "output": stdout_text,
    }


def uninstall_scheduler(
    *,
    repo_root: Path | None = None,
    apply: bool = False,
    home: Path | None = None,
    os_name: str | None = None,
) -> dict[str, Any]:
    """Uninstall or preview removal of the SecondBrain background capture scheduler (dry-run by default)."""
    plat = _normalize_platform(os_name)
    root = repo_root_of(repo_root).resolve()

    if plat == "darwin":
        plist_path = _macos_launchd_plist_path(home=home)
        if plist_path.is_symlink():
            raise InitError(f"refusing to remove symlinked launchd plist path: {plist_path}")
        if not plist_path.exists():
            return {
                "ok": True,
                "action": "uninstall_scheduler",
                "platform": "darwin",
                "backend": "launchd",
                "label": MACOS_LAUNCHD_LABEL,
                "target_path": str(plist_path),
                "dry_run": not apply,
                "applied": False,
                "removed": False,
                "reason": "not_found",
                "commands": [],
            }
        if not _is_managed_launchd_plist(plist_path):
            raise InitError(
                f"refusing to remove unrelated launchd plist at {plist_path} "
                f"(expected managed label {MACOS_LAUNCHD_LABEL!r})"
            )
        uid = getattr(os, "getuid", lambda: 0)()
        domain_target = f"gui/{uid}"
        commands = [["launchctl", "bootout", domain_target, str(plist_path)]]
        removed = False
        if apply:
            boot_proc = _run_launchctl(["bootout", domain_target, str(plist_path)])
            if boot_proc.returncode != 0 and not _is_launchd_not_loaded_error(boot_proc):
                unload_proc = _run_launchctl(["unload", "-w", str(plist_path)])
                if unload_proc.returncode != 0 and not _is_launchd_not_loaded_error(unload_proc):
                    err = (
                        boot_proc.stderr
                        or unload_proc.stderr
                        or boot_proc.stdout
                        or unload_proc.stdout
                        or "launchctl failed"
                    ).strip()
                    raise InitError(
                        f"failed to unload launchd service {MACOS_LAUNCHD_LABEL}; "
                        f"retaining plist at {plist_path}: {err}"
                    )
            plist_path.unlink()
            removed = True
        return {
            "ok": True,
            "action": "uninstall_scheduler",
            "platform": "darwin",
            "backend": "launchd",
            "label": MACOS_LAUNCHD_LABEL,
            "target_path": str(plist_path),
            "dry_run": not apply,
            "applied": bool(apply),
            "removed": removed,
            "commands": commands,
        }

    if plat == "linux":
        crontab_available = True
        warning_msg: str | None = None
        try:
            existing_text = _read_current_crontab()
        except InitError as exc:
            if not apply and "crontab binary not found" in str(exc):
                existing_text = ""
                crontab_available = False
                warning_msg = (
                    "crontab binary not found in PATH; showing preview only. "
                    "Install cron before running --uninstall-scheduler --apply."
                )
            else:
                raise
        remaining_text, found = _remove_crontab_block(existing_text)
        diff_text = "".join(
            difflib.unified_diff(
                existing_text.splitlines(keepends=True),
                remaining_text.splitlines(keepends=True),
                fromfile="crontab (before)",
                tofile="crontab (after)",
            )
        )
        removed = False
        if apply and found:
            _apply_crontab_cas(root, expected_before=existing_text, new_content=remaining_text)
            removed = True
        out_un: dict[str, Any] = {
            "ok": True,
            "action": "uninstall_scheduler",
            "platform": "linux",
            "backend": "crontab",
            "crontab_available": crontab_available,
            "markers": [CRON_BLOCK_BEGIN, CRON_BLOCK_END],
            "found": found,
            "dry_run": not apply,
            "applied": bool(apply and found),
            "removed": removed,
            "reason": None if found else "not_found",
            "diff": diff_text,
        }
        if warning_msg:
            out_un["warning"] = warning_msg
        return out_un

    # Windows
    script_path = _resolve_windows_scheduler_script(root, "unregister_capture_task.ps1")
    ps_exe = _windows_powershell_exe()
    cmd = [
        ps_exe,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        "-TaskName",
        WINDOWS_SCHEDULER_TASK_NAME,
    ]
    stdout_text = ""
    removed = False
    if apply:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise InitError(f"PowerShell executable not found: {exc}") from None
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise InitError(
                f"failed to unregister Windows scheduled task (exit {proc.returncode}): {err or 'unknown error'}"
            )
        stdout_text = (proc.stdout or "").strip()
        removed = True
    return {
        "ok": True,
        "action": "uninstall_scheduler",
        "platform": "windows",
        "backend": "scheduled_task",
        "task_name": WINDOWS_SCHEDULER_TASK_NAME,
        "script_path": str(script_path),
        "dry_run": not apply,
        "applied": bool(apply),
        "removed": removed,
        "command": cmd,
        "output": stdout_text,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m lever_secondbrain.runtime.init",
        description="SecondBrain deterministic bootstrap, discovery summary, demo sandbox, and lossless MCP installer",
    )
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--home", type=Path, default=None, help="User home directory override (mainly for tests)")
    parser.add_argument(
        "--lang",
        choices=("auto", "en", "zh-CN"),
        default="auto",
        help="Vault skeleton layout language (default: auto)",
    )
    parser.add_argument(
        "--discover-summary",
        action="store_true",
        help="Read-only local agent log discovery summary with large-history & empty-history guidance",
    )
    parser.add_argument(
        "--scan-root",
        type=Path,
        default=None,
        help="Optional extra root directory for --discover-summary",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run an isolated sandbox demo inside .runtime/demo-vault/ (never writes real vault/)",
    )
    parser.add_argument(
        "--clean-demo",
        action="store_true",
        help="Safely remove the isolated .runtime/demo-vault/ sandbox",
    )
    parser.add_argument(
        "--demo-dir",
        type=Path,
        default=None,
        help="Optional isolated demo directory override (must not be inside real vault/)",
    )
    parser.add_argument(
        "--print-mcp",
        choices=SUPPORTED_HOSTS,
        default=None,
        help="Print ready-to-use MCP config block for a host with real repo & Python paths",
    )
    parser.add_argument(
        "--install-mcp",
        choices=SUPPORTED_HOSTS,
        default=None,
        help="Losslessly merge SecondBrain into a host MCP config file (defaults to --dry-run)",
    )
    parser.add_argument(
        "--config-path",
        type=Path,
        default=None,
        help="Explicit target host MCP config path for --install-mcp",
    )
    parser.add_argument(
        "--python",
        dest="python_executable",
        default=None,
        help="Explicit Python executable path for --print-mcp / --install-mcp / --install-scheduler",
    )
    parser.add_argument(
        "--install-scheduler",
        action="store_true",
        help="Install or preview background incremental capture scheduler (launchd / crontab / Windows Task Scheduler; defaults to --dry-run)",
    )
    parser.add_argument(
        "--uninstall-scheduler",
        action="store_true",
        help="Uninstall or preview removal of the SecondBrain background capture scheduler (defaults to --dry-run)",
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=DEFAULT_SCHEDULER_INTERVAL_MINUTES,
        help=f"Background capture scheduler interval in minutes (default: {DEFAULT_SCHEDULER_INTERVAL_MINUTES})",
    )
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--dry-run",
        dest="apply_changes",
        action="store_false",
        help="Preview --install-mcp / --install-scheduler / --uninstall-scheduler without writing (default)",
    )
    mode_grp.add_argument(
        "--apply",
        dest="apply_changes",
        action="store_true",
        help="Apply --install-mcp / --install-scheduler / --uninstall-scheduler changes",
    )
    parser.set_defaults(apply_changes=False)
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.install_scheduler and args.uninstall_scheduler:
            raise InitError("cannot combine --install-scheduler and --uninstall-scheduler")

        if args.install_scheduler:
            res = install_scheduler(
                repo_root=args.root,
                interval_minutes=args.interval_minutes,
                apply=bool(args.apply_changes),
                python_executable=args.python_executable,
                home=args.home,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                state = "APPLIED" if res["applied"] else "DRY-RUN"
                print(
                    f"[install-scheduler:{state}] platform={res['platform']} "
                    f"backend={res['backend']} interval={res['interval_minutes']}m"
                )
                if res.get("target_path"):
                    print(f"  target : {res['target_path']}")
                if res.get("command"):
                    print(f"  command: {' '.join(res['command'])}")
                if res.get("warning"):
                    print(f"  warning: {res['warning']}")
                if res.get("diff"):
                    print(res["diff"], end="")
            return 0

        if args.uninstall_scheduler:
            res = uninstall_scheduler(
                repo_root=args.root,
                apply=bool(args.apply_changes),
                home=args.home,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                state = "APPLIED" if res["applied"] else "DRY-RUN"
                print(
                    f"[uninstall-scheduler:{state}] platform={res['platform']} "
                    f"backend={res['backend']} removed={str(res['removed']).lower()}"
                )
                if res.get("target_path"):
                    print(f"  target : {res['target_path']}")
                if res.get("command"):
                    print(f"  command: {' '.join(res['command'])}")
                if res.get("warning"):
                    print(f"  warning: {res['warning']}")
                if res.get("diff"):
                    print(res["diff"], end="")
            return 0

        if args.print_mcp:
            res = print_mcp_config(
                args.print_mcp,
                repo_root=args.root,
                python_executable=args.python_executable,
                home=args.home,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(res["rendered"], end="")
            return 0

        if args.install_mcp:
            res = install_mcp_config(
                args.install_mcp,
                repo_root=args.root,
                config_path=args.config_path,
                apply=bool(args.apply_changes),
                python_executable=args.python_executable,
                home=args.home,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                state = "APPLIED" if res["applied"] else "DRY-RUN"
                print(f"[install-mcp:{state}] host={res['host']} target={res['config_path']}")
                if res["backup_path"]:
                    print(f"  backup    : {res['backup_path']} (created={str(res['backup_created']).lower()})")
                print(f"  preserved : {', '.join(res['preserved_servers']) or '(none)'}")
                if res["diff"]:
                    print(res["diff"], end="")
            return 0

        if args.clean_demo:
            res = clean_demo(repo_root=args.root, demo_dir=args.demo_dir)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"[clean-demo] removed={str(res['removed']).lower()} demo_dir={res['demo_dir']}")
            return 0

        if args.demo:
            res = run_demo(repo_root=args.root, demo_dir=args.demo_dir)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(
                    f"[demo] ok={str(res['ok']).lower()} demo_dir={res['demo_dir']} "
                    f"fts={res['fts_entries_indexed']} upper={res['upper_docs_indexed']} "
                    f"recall_hits={res['recall_hits']} preflight_hits={res['preflight_hits']} "
                    f"ai_stop_leaked={str(res['ai_stop_leaked']).lower()} health={res['health_status']}"
                )
            return 0 if res["ok"] else 1

        if args.discover_summary:
            res = discover_summary(repo_root=args.root, home=args.home, scan_root=args.scan_root)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(
                    f"[discover-summary] mode={res['recommended_mode']} "
                    f"sources={res['discovered_count']} files={res['total_matched_files']} "
                    f"bytes={res['total_estimated_bytes']}"
                )
                for item in res["discovered"]:
                    print(
                        f"  - {item['adapter']}: {item['src']} "
                        f"(files={item['matched_files']}, bytes={item['estimated_bytes']})"
                    )
                if res["large_history_hint"]:
                    print(f"HINT: {res['large_history_hint']}")
                print(f"NEXT: {res['next_step_hint']}")
            return 0

        res = init_workspace(repo_root=args.root, lang=args.lang, home=args.home)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(
                f"[init] ok={str(res['ok']).lower()} os={res['os']} python={res['python_version']} "
                f"fts5={str(res['fts5_available']).lower()} core_mode_ready={str(res['core_mode_ready']).lower()} "
                f"created={len(res['created_files'])} preserved={len(res['existing_files_preserved'])}"
            )
        return 0 if res["ok"] else 1
    except InitError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
