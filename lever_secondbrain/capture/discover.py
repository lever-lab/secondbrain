"""One-shot interactive path discovery wizard for local capture sources (stdlib only).

Safety contract:
- NEVER invoked automatically by background `tick` jobs.
- Checks only declared cross-platform default locations, standard environment
  variables, and optional explicit `--scan-root` subdirectories.
- Samples at most the single newest matching file per discovered source and
  redacts any secret-like tokens before printing preview text.
- Never overwrites an existing `.runtime/capture_sources.toml` unless `--force`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.platforms.common import iter_files
from lever_secondbrain.capture.registry import get_adapter
from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.runtime.paths import _is_installed_wheel, repo_root_of
from lever_secondbrain.runtime.privacy import redact


def _candidate_specs(home: Path, scan_root: Path | None = None) -> list[tuple[str, list[Path]]]:
    """Return known cross-platform candidate source directories per built-in adapter."""
    codex_home = Path(os.environ["CODEX_HOME"]).expanduser() if os.environ.get("CODEX_HOME") else home / ".codex"
    specs: list[tuple[str, list[Path]]] = [
        ("agy", [home / ".gemini" / "antigravity" / "brain"]),
        ("codex", [codex_home / "sessions"]),
        ("claude_code", [home / ".claude" / "projects"]),
        ("dsh", [home / ".dsh" / "sessions", home / "dsh" / "sessions"]),
        (
            "workbuddy",
            [
                home / ".workbuddy" / "projects",
                home / "WorkBuddy" / "projects",
                home / ".workbuddy" / "sessions",
                home / "WorkBuddy" / "sessions",
            ],
        ),
        (
            "qwen",
            [
                home / ".qwen" / "projects",
                home / ".qwen" / "sessions",
                home / ".qwen" / "tmp",
            ],
        ),
        ("gemini", [home / ".gemini" / "tmp", home / ".gemini" / "sessions"]),
    ]
    if scan_root is not None:
        base = scan_root.expanduser().resolve()
        extra: dict[str, list[Path]] = {
            "agy": [base / "brain", base / ".gemini" / "antigravity" / "brain", base],
            "codex": [base / "codex" / "sessions", base / ".codex" / "sessions", base / "sessions"],
            "claude_code": [base / "claude" / "projects", base / ".claude" / "projects"],
            "dsh": [base / "dsh" / "sessions", base / ".dsh" / "sessions"],
            "workbuddy": [
                base / "workbuddy" / "projects",
                base / ".workbuddy" / "projects",
                base / "workbuddy" / "sessions",
                base / ".workbuddy" / "sessions",
            ],
            "qwen": [
                base / "qwen" / "projects",
                base / ".qwen" / "projects",
                base / "qwen" / "sessions",
                base / ".qwen" / "sessions",
                base / "qwen" / "tmp",
                base / ".qwen" / "tmp",
            ],
            "gemini": [base / "gemini" / "sessions", base / ".gemini" / "sessions"],
        }
        merged: list[tuple[str, list[Path]]] = []
        for name, defaults in specs:
            merged.append((name, extra.get(name, []) + defaults))
        return merged
    return specs


def _sample_preview(adapter_name: str, files: list[Path], repo_root: Path) -> dict[str, Any]:
    adapter = get_adapter(adapter_name, repo_root=repo_root)
    newest = max(files, key=lambda p: p.stat().st_mtime)
    parsed = adapter.parse_path(newest)
    preview = None
    sample_role = None
    for entry in parsed.entries:
        if entry.role == "user":
            preview = redact(" ".join(entry.content.split())[:120], repo_root)
            sample_role = entry.role
            break
    if preview is None and parsed.entries:
        first = parsed.entries[0]
        preview = redact(" ".join(first.content.split())[:120], repo_root)
        sample_role = first.role
    return {
        "sample_file": newest.name,
        "sample_entries": len(parsed.entries),
        "sample_errors": len(parsed.errors),
        "sample_role": sample_role,
        "sample_preview": preview,
    }


def _disambiguate_source_key(base_label: str, src: str, used: set[str]) -> str:
    """Keep the first occurrence as ``base_label``; disambiguate duplicate hits deterministically."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", str(base_label).strip()).strip("-") or "source"
    if base not in used:
        used.add(base)
        return base
    parts = [p for p in re.split(r"[\\/]+", str(src).strip()) if p and p not in (".", "..")]
    for raw_seg in reversed(parts[-3:]):
        seg = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_seg.lstrip(".")).strip("-")
        if seg and seg.lower() != base.lower():
            candidate = f"{base}-{seg}"
            if candidate not in used:
                used.add(candidate)
                return candidate
    idx = 2
    while True:
        candidate = f"{base}-{idx}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        idx += 1


def render_capture_sources_toml(discovered: list[dict[str, Any]], machine_id: str | None = None) -> str:
    cmd_hint = (
        "secondbrain capture discover"
        if _is_installed_wheel()
        else "python3 -m lever_secondbrain.capture.cli discover"
    )
    lines = [
        f"# Generated by `{cmd_hint}`.",
        "# Review every [[source]] before running background capture ticks.",
        "",
    ]
    if machine_id:
        lines.append(f"machine_id = {json.dumps(str(machine_id), ensure_ascii=False)}")
        lines.append("")
    used_sources: set[str] = set()
    for item in discovered:
        adapter_name = str(item["adapter"])
        src_val = str(item["src"])
        base_label = str(item.get("source") or adapter_name)
        source_key = _disambiguate_source_key(base_label, src_val, used_sources)
        lines.extend([
            "[[source]]",
            f'adapter = {json.dumps(adapter_name, ensure_ascii=False)}',
            f'src = {json.dumps(src_val, ensure_ascii=False)}',
            'sink = "local"',
            f'source = {json.dumps(source_key, ensure_ascii=False)}',
            "",
        ])
    return "\n".join(lines)


def discover_sources(
    *,
    repo_root: Path | None = None,
    home: Path | None = None,
    scan_root: Path | None = None,
    write_config: bool = False,
    force: bool = False,
    machine_id: str | None = None,
) -> dict[str, Any]:
    """Probe known default locations for supported adapters and optionally write config."""
    root = repo_root_of(repo_root)
    home_dir = (home or Path.home()).expanduser().resolve()
    discovered: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for adapter_name, candidates in _candidate_specs(home_dir, scan_root=scan_root):
        try:
            adapter = get_adapter(adapter_name, repo_root=root)
        except KeyError:
            continue
        for cand in candidates:
            resolved = cand.expanduser()
            if not resolved.exists():
                continue
            resolved = resolved.resolve()
            pair = (adapter_name, str(resolved))
            if pair in seen_pairs:
                continue
            files = iter_files(resolved, adapter.suffixes)
            if adapter_name in ("workbuddy", "qwen", "claude_code"):
                files = [f for f in files if not f.name.endswith(".ledger.jsonl")]
            if not files:
                continue
            sample = _sample_preview(adapter_name, files, root)
            if sample["sample_entries"] == 0 and scan_root is not None and resolved == scan_root.expanduser().resolve():
                continue
            seen_pairs.add(pair)
            discovered.append({
                "adapter": adapter_name,
                "src": str(resolved),
                "matched_files": len(files),
                **sample,
            })

    cfg_path = load_paths(root)["runtime"] / "capture_sources.toml"
    toml_preview = render_capture_sources_toml(discovered, machine_id=machine_id)
    written = False
    skipped_reason = None
    if write_config:
        if not discovered:
            skipped_reason = "no_sources_discovered"
        elif cfg_path.exists() and not force:
            skipped_reason = "config_exists_use_force"
        else:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(toml_preview, encoding="utf-8")
            written = True

    return {
        "status": "ok",
        "discovered_count": len(discovered),
        "discovered": discovered,
        "config_path": str(cfg_path),
        "config_written": written,
        "write_skipped_reason": skipped_reason,
        "toml_preview": toml_preview,
    }
