"""Lifecycle garbage collection, multi-generation log rotation, and monthly slimming checklist.

Pure Python 3.9+ stdlib. Enforces strict three-plane immunity:
  * ``immutable`` (``00-principles``, ``01-memory``, protected zones, custom ``immutable``)
    and formal ``backup.local_dir`` (read directly from ``.runtime/backup.toml`` without
    requiring ``age`` on PATH) are physically blocked from deletion.
  * ``curated`` items are checklist-only and NEVER auto-deleted even under ``--apply``.
  * Only ``ephemeral`` runtime artifacts (oversized logs, stale ``.runtime/tmp/`` /
    ``*.tmp`` / rebuild temp files, old temp backups gated by ``backup_status.json``,
    and bloated ``capture_cursor.json`` ``meta``) are auto-cleanable under ``--apply``.

Default mode is ``--dry-run``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from lever_secondbrain.backup.core import load_backup_status
from lever_secondbrain.capture import cursor as capture_cursor
from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.runtime import planes
from lever_secondbrain.runtime import privacy
from lever_secondbrain.runtime.config import GCConfig, load_gc_config
from lever_secondbrain.runtime.filelock import try_lock_exclusive, unlock_file
from lever_secondbrain.runtime.paths import (
    cognition_dir,
    live_notes_dir,
    repo_root_of,
)
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file

TARGET_LOG_NAMES: tuple[str, ...] = (
    "recall_audit.jsonl",
    "scheduled_nightly.log",
    "scheduled_weekly.log",
    "scheduled_monthly.log",
    "jobs.log",
    "capture_tick.log",
)

_REBUILD_PREFIXES: tuple[str, ...] = (".fts5.rebuild.", ".upper_fts.rebuild.")


class GCError(RuntimeError):
    """Raised when GC configuration or plane safety fails closed."""


def _is_under_or_equal(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _rel_to_root(path: Path, root: Path) -> str:
    try:
        return path.resolve(strict=False).relative_to(root.resolve(strict=False)).as_posix()
    except ValueError:
        return path.as_posix()


def _parse_iso_ts(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.timestamp()


def _resolve_formal_backup_dir(root: Path) -> Path | None:
    """Read ``backup.local_dir`` directly from ``.runtime/backup.toml`` (never requires ``age``).

    Fails closed (raises ``GCError``) when ``backup.toml`` exists and is malformed.
    """
    cfg_path = root / ".runtime" / "backup.toml"
    if not cfg_path.is_file():
        return None
    try:
        raw = load_toml_file(cfg_path)
    except (OSError, ValueError) as exc:
        raise GCError(f"malformed backup.toml ({exc}); refusing GC backup operations") from exc
    if not isinstance(raw, dict):
        raise GCError("malformed backup.toml: top-level table expected")
    sec = raw.get("backup") if "backup" in raw else raw
    if not isinstance(sec, dict):
        raise GCError("malformed backup.toml: [backup] must be a table")
    local_dir = sec.get("local_dir")
    if not isinstance(local_dir, str) or not local_dir.strip():
        raise GCError("malformed backup.toml: backup.local_dir is required")
    p = Path(local_dir.strip()).expanduser()
    if not p.is_absolute():
        return (root / p).resolve(strict=False)
    return p.resolve(strict=False)


def _is_protected_target(
    path: Path,
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> bool:
    if privacy.is_protected_path(path, policy.vault_dir) or privacy.is_protected_path(path, policy.repo_root):
        return True
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return True
    if formal_backup_dir is not None and _is_under_or_equal(resolved, formal_backup_dir):
        return True
    try:
        plane = planes.classify_path(path, policy=policy)
    except (planes.PlaneViolationError, ValueError, OSError):
        return True
    return plane != "ephemeral"


def _tree_stats_no_follow(path: Path) -> tuple[int, float]:
    """Return ``(total_bytes, newest_mtime)`` without following symlinks; 0555/OSError-safe."""
    try:
        st = path.lstat()
    except OSError:
        return 0, 0.0
    if path.is_symlink():
        return 0, float(st.st_mtime)
    if path.is_file():
        return int(st.st_size), float(st.st_mtime)
    total = 0
    newest = float(st.st_mtime)
    stack: list[Path] = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        est = entry.stat(follow_symlinks=False)
                        if float(est.st_mtime) > newest:
                            newest = float(est.st_mtime)
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += int(est.st_size)
                    except OSError:
                        continue
        except OSError:
            continue
    return total, newest


def rotate_log_file(path: Path, *, max_bytes: int, keep: int) -> bool:
    """Best-effort, non-blocking multi-generation log rotation (``.1`` .. ``.<keep>``).

    Returns ``True`` when ``path`` was rotated, ``False`` when below threshold,
    missing, symlinked, or skipped because another process holds the rotation lock.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if keep < 1:
        raise ValueError("keep must be >= 1")
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        return False
    try:
        if target.stat().st_size < max_bytes:
            return False
    except OSError:
        return False

    lock_file_path = target.with_name(f".{target.name}.rotate.lock")
    fh = lock_file_path.open("a+", encoding="utf-8")
    locked = False
    try:
        if not try_lock_exclusive(fh):
            return False
        locked = True
        if target.is_symlink() or not target.is_file():
            return False
        if target.stat().st_size < max_bytes:
            return False

        for gen in range(keep, 1, -1):
            src = target.with_name(f"{target.name}.{gen - 1}")
            dst = target.with_name(f"{target.name}.{gen}")
            if src.exists() and not src.is_symlink():
                if dst.is_symlink():
                    dst.unlink()
                os.replace(src, dst)

        first = target.with_name(f"{target.name}.1")
        if first.is_symlink():
            first.unlink()
        os.replace(target, first)

        prefix = target.name + "."
        try:
            for sibling in target.parent.iterdir():
                if sibling.is_symlink() or not sibling.is_file():
                    continue
                if not sibling.name.startswith(prefix):
                    continue
                tail = sibling.name[len(prefix) :]
                if tail.isdigit() and int(tail) > keep:
                    try:
                        sibling.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
        return True
    finally:
        if locked:
            try:
                unlock_file(fh)
            except OSError:
                pass
        fh.close()


def _scan_oversized_logs(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> list[dict[str, Any]]:
    logs_dir = load_paths(root)["logs"]
    if not logs_dir.is_dir():
        return []
    oversized: list[dict[str, Any]] = []
    for name in TARGET_LOG_NAMES:
        cand = logs_dir / name
        if cand.is_symlink() or not cand.is_file():
            continue
        if _is_protected_target(cand, policy=policy, formal_backup_dir=formal_backup_dir):
            continue
        try:
            size = int(cand.stat().st_size)
        except OSError:
            continue
        if size >= cfg.log_max_bytes:
            oversized.append({
                "name": name,
                "path": _rel_to_root(cand, root),
                "bytes": size,
                "max_bytes": cfg.log_max_bytes,
            })
    return oversized


def _is_temp_backup_root_child(name: str) -> bool:
    return name == "backups" or (name.startswith("tmp") and name != "tmp" and not name.endswith(".lock"))


def _scan_temp_items(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    *,
    now_ts: float,
) -> list[dict[str, Any]]:
    runtime_dir = load_paths(root)["runtime"].resolve(strict=False)
    if not runtime_dir.is_dir():
        return []
    tmp_dir = (runtime_dir / "tmp").resolve(strict=False)
    cutoff = now_ts - float(cfg.temp_ttl_days) * 86400.0
    items: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(runtime_dir, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur / dname
            if dpath.is_symlink():
                continue
            if cur == runtime_dir and _is_temp_backup_root_child(dname):
                continue
            if _is_protected_target(dpath, policy=policy, formal_backup_dir=formal_backup_dir):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            if cur == runtime_dir and _is_temp_backup_root_child(fname):
                continue
            in_tmp_dir = _is_under_or_equal(fpath.resolve(strict=False), tmp_dir)
            matches_temp_pattern = (
                fname.endswith(".tmp")
                or fname.startswith(_REBUILD_PREFIXES)
            )
            if not (in_tmp_dir or matches_temp_pattern):
                continue
            if _is_protected_target(fpath, policy=policy, formal_backup_dir=formal_backup_dir):
                continue
            try:
                st = fpath.lstat()
            except OSError:
                continue
            if float(st.st_mtime) < cutoff:
                items.append({
                    "path": _rel_to_root(fpath, root),
                    "bytes": int(st.st_size),
                    "age_days": round((now_ts - float(st.st_mtime)) / 86400.0, 2),
                    "kind": "temp_dir_item" if in_tmp_dir else "temp_artifact",
                })
    return items


def _backup_allows_temp_prune(root: Path, item_mtime: float) -> tuple[bool, str | None]:
    status = load_backup_status(root)
    if not status.get("exists"):
        return False, "missing_backup_status"
    if status.get("ok") is not True:
        return False, "last_formal_backup_not_ok"
    formal_ts = _parse_iso_ts(status.get("last_run"))
    if formal_ts is None:
        return False, "missing_formal_backup_timestamp"
    if formal_ts <= item_mtime:
        return False, "no_newer_formal_backup"
    return True, None


def _scan_temp_backups(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    *,
    now_ts: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    runtime_dir = load_paths(root)["runtime"].resolve(strict=False)
    if not runtime_dir.is_dir():
        return [], []
    cutoff = now_ts - float(cfg.temp_backup_ttl_days) * 86400.0

    candidates: list[Path] = []
    backups_dir = runtime_dir / "backups"
    if (
        backups_dir.is_dir()
        and not backups_dir.is_symlink()
        and not _is_protected_target(backups_dir, policy=policy, formal_backup_dir=formal_backup_dir)
    ):
        try:
            for child in sorted(backups_dir.iterdir()):
                if not child.is_symlink():
                    candidates.append(child)
        except OSError:
            pass

    try:
        for child in sorted(runtime_dir.iterdir()):
            if child.is_symlink() or child.name == "backups":
                continue
            if _is_temp_backup_root_child(child.name):
                candidates.append(child)
    except OSError:
        pass

    eligible: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for cand in candidates:
        if _is_protected_target(cand, policy=policy, formal_backup_dir=formal_backup_dir):
            continue
        if cand.is_dir():
            # Ensure no formal backup or non-ephemeral path is nested inside candidate directory.
            resolved_cand = cand.resolve(strict=False)
            if formal_backup_dir is not None and _is_under_or_equal(formal_backup_dir, resolved_cand):
                continue
        size_bytes, newest_mtime = _tree_stats_no_follow(cand)
        if newest_mtime <= 0 or newest_mtime >= cutoff:
            continue
        allowed, reason = _backup_allows_temp_prune(root, newest_mtime)
        rec = {
            "path": _rel_to_root(cand, root),
            "bytes": size_bytes,
            "is_dir": cand.is_dir(),
            "age_days": round((now_ts - newest_mtime) / 86400.0, 2),
        }
        if allowed:
            eligible.append(rec)
        else:
            rec["reason"] = reason
            skipped.append(rec)
    return eligible, skipped


def generate_checklist(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Strictly read-only monthly slimming checklist (curated/idle items are never auto-deleted)."""
    root = repo_root_of(repo_root)
    now_ts = time.time() if now is None else float(now)
    cfg = load_gc_config(root)
    policy = planes.resolve_planes(root, vault)
    backup_error: str | None = None
    formal_backup_dir: Path | None = None
    try:
        formal_backup_dir = _resolve_formal_backup_dir(root)
    except GCError as exc:
        backup_error = str(exc)

    runtime_dir = load_paths(root)["runtime"].resolve(strict=False)
    idle_dirs: list[dict[str, Any]] = []
    warn_bytes = int(cfg.idle_dir_warn_mb) * 1024 * 1024
    if runtime_dir.is_dir():
        try:
            children = sorted(runtime_dir.iterdir())
        except OSError:
            children = []
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            resolved_child = child.resolve(strict=False)
            if formal_backup_dir is not None and _is_under_or_equal(resolved_child, formal_backup_dir):
                continue
            total_bytes, _ = _tree_stats_no_follow(child)
            if total_bytes > warn_bytes:
                idle_dirs.append({
                    "kind": "idle_runtime_dir",
                    "name": child.name,
                    "path": _rel_to_root(child, root),
                    "bytes": total_bytes,
                    "mb": round(total_bytes / (1024 * 1024), 2),
                    "threshold_mb": cfg.idle_dir_warn_mb,
                    "plane": planes.classify_path(child, policy=policy),
                    "auto_deletable": False,
                    "action": "manual_review",
                })

    superseded_cognition: list[dict[str, Any]] = []
    try:
        from lever_secondbrain.knowledge import store as knowledge_store

        cdir = cognition_dir(root, policy.vault_dir)
        if cdir.is_dir():
            for page in knowledge_store.list_pages(cdir):
                meta = knowledge_store.normalize_page_meta(page.get("meta"))
                if meta.get("authority") == "superseded":
                    page_rel = str(page.get("path") or "")
                    superseded_cognition.append({
                        "kind": "superseded_cognition",
                        "path": _rel_to_root(cdir / page_rel, root) if page_rel else "",
                        "superseded_by": str(meta.get("superseded_by") or ""),
                        "superseded_at": str(meta.get("superseded_at") or ""),
                        "plane": "curated",
                        "auto_deletable": False,
                        "action": "manual_review",
                    })
    except (OSError, ValueError):
        pass

    retired_or_superseded_assets: list[dict[str, Any]] = []
    try:
        from lever_secondbrain.assets import registry as assets_registry

        asset_res = assets_registry.list_assets(
            repo_root=root,
            vault=policy.vault_dir,
            include_retired=True,
        )
        for asset in asset_res.get("assets") or []:
            status_val = str(asset.get("status") or "")
            if status_val in ("superseded", "retired"):
                retired_or_superseded_assets.append({
                    "kind": f"{status_val}_asset",
                    "id": str(asset.get("id") or ""),
                    "title": str(asset.get("title") or ""),
                    "status": status_val,
                    "uri": str(asset.get("uri") or ""),
                    "replaced_by": str(asset.get("replaced_by") or ""),
                    "plane": "curated",
                    "auto_deletable": False,
                    "action": "manual_review",
                })
    except (OSError, ValueError):
        pass

    archived_live_notes: list[dict[str, Any]] = []
    try:
        from lever_secondbrain.state import live_notes

        lndir = live_notes_dir(root, policy.vault_dir)
        arch_dir = lndir / live_notes.ARCHIVED_DIRNAME
        if (
            arch_dir.is_dir()
            and not arch_dir.is_symlink()
            and not privacy.is_protected_path(arch_dir, policy.vault_dir)
        ):
            for child in sorted(arch_dir.iterdir()):
                if child.name.startswith(".") or child.is_symlink() or not child.is_file() or child.suffix != ".md":
                    continue
                if privacy.is_protected_path(child, arch_dir) or privacy.is_protected_path(child, policy.vault_dir):
                    continue
                archived_ts: float | None = None
                archived_at_raw = ""
                try:
                    raw = child.read_text(encoding="utf-8", errors="replace")
                    if not privacy.has_stop_marker(raw):
                        meta, _ = live_notes.parse_live_note_text(raw)
                        archived_at_raw = str(meta.get("archived_at") or "").strip()
                        archived_ts = _parse_iso_ts(archived_at_raw)
                except OSError:
                    pass
                if archived_ts is None:
                    try:
                        archived_ts = float(child.lstat().st_mtime)
                    except OSError:
                        continue
                age_days = (now_ts - archived_ts) / 86400.0
                if age_days >= float(cfg.archive_review_days):
                    archived_live_notes.append({
                        "kind": "archived_live_note",
                        "path": _rel_to_root(child, root),
                        "archived_at": archived_at_raw or None,
                        "age_days": round(age_days, 1),
                        "threshold_days": cfg.archive_review_days,
                        "plane": "curated",
                        "auto_deletable": False,
                        "action": "manual_review",
                    })
    except (OSError, ValueError):
        pass

    items: list[dict[str, Any]] = [
        *idle_dirs,
        *superseded_cognition,
        *retired_or_superseded_assets,
        *archived_live_notes,
    ]
    out: dict[str, Any] = {
        "status": "ok",
        "read_only": True,
        "count": len(items),
        "idle_dirs": idle_dirs,
        "superseded_cognition": superseded_cognition,
        "retired_or_superseded_assets": retired_or_superseded_assets,
        "archived_live_notes": archived_live_notes,
        "items": items,
    }
    if backup_error:
        out["backup_config_error"] = backup_error
    return out


def collect_gc_status(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
) -> dict[str, Any]:
    """Strictly read-only GC health summary (0555-safe, zero disk writes)."""
    root = repo_root_of(repo_root)
    now_ts = time.time()
    cfg = load_gc_config(root)
    policy = planes.resolve_planes(root, vault)
    formal_backup_dir: Path | None = None
    backup_cfg_ok = True
    try:
        formal_backup_dir = _resolve_formal_backup_dir(root)
    except GCError:
        backup_cfg_ok = False

    runtime_dir = load_paths(root)["runtime"].resolve(strict=False)
    runtime_bytes, _ = _tree_stats_no_follow(runtime_dir) if runtime_dir.is_dir() else (0, 0.0)

    cpath = capture_cursor.default_cursor_path(root)
    try:
        cursor_bytes = int(cpath.stat().st_size) if cpath.is_file() else 0
    except OSError:
        cursor_bytes = 0

    oversized_logs = _scan_oversized_logs(root, cfg, policy, formal_backup_dir)
    temp_items = _scan_temp_items(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
    if backup_cfg_ok:
        eligible_backups, _ = _scan_temp_backups(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
    else:
        eligible_backups = []
    checklist = generate_checklist(root, vault=vault, now=now_ts)
    cursor_report = capture_cursor.compact_cursor(
        root,
        dry_run=True,
        max_field_bytes=cfg.cursor_meta_max_bytes,
    )

    return {
        "runtime_bytes": int(runtime_bytes),
        "cursor_bytes": int(cursor_bytes),
        "oversized_logs": oversized_logs,
        "idle_dirs_over_threshold": list(checklist["idle_dirs"]),
        "temp_items_reclaimable": int(len(temp_items) + len(eligible_backups)),
        "checklist_count": int(checklist["count"]),
        "cursor_compactable_entries": int(cursor_report.get("compacted_entries") or 0),
    }


def _safe_remove_ephemeral_target(
    target: Path,
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> None:
    if target.is_symlink():
        raise GCError(f"refusing to delete symlink target: {target}")
    planes.assert_not_immutable(target, action="gc delete", policy=policy)
    if _is_protected_target(target, policy=policy, formal_backup_dir=formal_backup_dir):
        raise planes.PlaneViolationError(f"refusing to delete protected/curated target: {target}")
    resolved = target.resolve(strict=False)
    if formal_backup_dir is not None and _is_under_or_equal(formal_backup_dir, resolved):
        raise GCError(f"refusing to delete directory containing formal backup_dir: {target}")

    if target.is_file():
        target.unlink()
        return

    if target.is_dir():
        for dirpath, dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
            cur = Path(dirpath)
            for fname in filenames:
                fp = cur / fname
                if fp.is_symlink():
                    raise GCError(f"refusing to delete symlink inside temp dir: {fp}")
                planes.assert_not_immutable(fp, action="gc delete", policy=policy)
                if _is_protected_target(fp, policy=policy, formal_backup_dir=formal_backup_dir):
                    raise planes.PlaneViolationError(f"refusing to delete protected file: {fp}")
                fp.unlink()
            for dname in dirnames:
                dp = cur / dname
                if dp.is_symlink():
                    raise GCError(f"refusing to delete symlink dir inside temp dir: {dp}")
                planes.assert_not_immutable(dp, action="gc delete", policy=policy)
                dp.rmdir()
        target.rmdir()


def _collect_stale_tmp_subdirs(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    *,
    now_ts: float,
) -> list[Path]:
    tmp_dir = (load_paths(root)["runtime"] / "tmp").resolve(strict=False)
    if not tmp_dir.is_dir() or tmp_dir.is_symlink():
        return []
    cutoff = now_ts - float(cfg.temp_ttl_days) * 86400.0
    stale_dirs: list[Path] = []
    for dirpath, dirnames, _ in os.walk(tmp_dir, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept: list[str] = []
        for dname in sorted(dirnames):
            dp = cur / dname
            if dp.is_symlink():
                continue
            if _is_protected_target(dp, policy=policy, formal_backup_dir=formal_backup_dir):
                continue
            kept.append(dname)
            try:
                st = dp.lstat()
                if float(st.st_mtime) < cutoff:
                    stale_dirs.append(dp)
            except OSError:
                pass
        dirnames[:] = kept
    stale_dirs.sort(key=lambda p: len(p.parts), reverse=True)
    return stale_dirs


def _prune_empty_tmp_subdirs(
    stale_dirs: list[Path],
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> None:
    for cur in stale_dirs:
        if not cur.is_dir() or cur.is_symlink():
            continue
        if _is_protected_target(cur, policy=policy, formal_backup_dir=formal_backup_dir):
            continue
        try:
            planes.assert_not_immutable(cur, action="gc rmdir", policy=policy)
            if not any(cur.iterdir()):
                cur.rmdir()
        except (OSError, planes.PlaneViolationError):
            pass


def run_gc(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    apply: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Execute lifecycle GC (dry-run by default; mutates only ephemeral targets when ``apply=True``)."""
    root = repo_root_of(repo_root)
    now_ts = time.time() if now is None else float(now)
    dry_run = not apply

    cfg = load_gc_config(root)
    policy = planes.resolve_planes(root, vault)
    formal_backup_dir = _resolve_formal_backup_dir(root)

    oversized_logs = _scan_oversized_logs(root, cfg, policy, formal_backup_dir)
    temp_items = _scan_temp_items(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
    stale_tmp_subdirs = (
        _collect_stale_tmp_subdirs(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
        if apply
        else []
    )
    eligible_backups, skipped_backups = _scan_temp_backups(
        root, cfg, policy, formal_backup_dir, now_ts=now_ts
    )
    cursor_report = capture_cursor.compact_cursor(
        root,
        dry_run=dry_run,
        max_field_bytes=cfg.cursor_meta_max_bytes,
    )
    checklist = generate_checklist(root, vault=vault, now=now_ts)

    rotated_logs: list[dict[str, Any]] = []
    pruned_temp_items: list[dict[str, Any]] = []
    pruned_temp_backups: list[dict[str, Any]] = []
    errors: list[str] = []
    reclaimed_bytes = int(cursor_report.get("saved_bytes") or 0)

    if apply:
        logs_dir = load_paths(root)["logs"]
        for item in oversized_logs:
            cand = logs_dir / item["name"]
            try:
                planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
                if _is_protected_target(cand, policy=policy, formal_backup_dir=formal_backup_dir):
                    continue
                if rotate_log_file(cand, max_bytes=cfg.log_max_bytes, keep=cfg.log_rotations):
                    rotated_logs.append(item)
            except (OSError, ValueError, planes.PlaneViolationError) as exc:
                errors.append(f"rotate {item['path']}: {exc}")

        for item in temp_items:
            cand = root / item["path"]
            try:
                _safe_remove_ephemeral_target(
                    cand, policy=policy, formal_backup_dir=formal_backup_dir
                )
                pruned_temp_items.append(item)
                reclaimed_bytes += int(item.get("bytes") or 0)
            except (OSError, GCError, planes.PlaneViolationError) as exc:
                errors.append(f"prune temp {item['path']}: {exc}")

        _prune_empty_tmp_subdirs(stale_tmp_subdirs, policy=policy, formal_backup_dir=formal_backup_dir)

        for item in eligible_backups:
            cand = root / item["path"]
            try:
                _safe_remove_ephemeral_target(
                    cand, policy=policy, formal_backup_dir=formal_backup_dir
                )
                pruned_temp_backups.append(item)
                reclaimed_bytes += int(item.get("bytes") or 0)
            except (OSError, GCError, planes.PlaneViolationError) as exc:
                errors.append(f"prune temp backup {item['path']}: {exc}")

    return {
        "status": "error" if errors else ("applied" if apply else "dry_run"),
        "ok": not errors,
        "dry_run": dry_run,
        "applied": bool(apply),
        "formal_backup_dir": str(formal_backup_dir) if formal_backup_dir is not None else None,
        "oversized_logs": oversized_logs,
        "rotated_logs": rotated_logs if apply else [],
        "temp_items": temp_items,
        "pruned_temp_items": pruned_temp_items if apply else [],
        "temp_backups": eligible_backups,
        "pruned_temp_backups": pruned_temp_backups if apply else [],
        "skipped_temp_backups": skipped_backups,
        "cursor_compaction": cursor_report,
        "checklist_count": int(checklist["count"]),
        "checklist": checklist,
        "reclaimed_bytes": reclaimed_bytes if apply else (
            int(cursor_report.get("saved_bytes") or 0)
            + sum(int(i.get("bytes") or 0) for i in temp_items)
            + sum(int(i.get("bytes") or 0) for i in eligible_backups)
        ),
        "errors": errors,
    }


def run_rotate_logs(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    max_bytes: int | None = None,
    keep: int | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    cfg = load_gc_config(root)
    eff_max = int(max_bytes) if max_bytes is not None else cfg.log_max_bytes
    eff_keep = int(keep) if keep is not None else cfg.log_rotations
    if eff_max <= 0:
        raise ValueError("--max-bytes must be a positive integer")
    if eff_keep < 1:
        raise ValueError("--keep must be >= 1")

    policy = planes.resolve_planes(root, vault)
    formal_backup_dir = _resolve_formal_backup_dir(root)
    eff_cfg = GCConfig(
        log_max_bytes=eff_max,
        log_rotations=eff_keep,
        temp_ttl_days=cfg.temp_ttl_days,
        temp_backup_ttl_days=cfg.temp_backup_ttl_days,
        idle_dir_warn_mb=cfg.idle_dir_warn_mb,
        archive_review_days=cfg.archive_review_days,
        cursor_meta_max_bytes=cfg.cursor_meta_max_bytes,
    )
    oversized = _scan_oversized_logs(root, eff_cfg, policy, formal_backup_dir)
    rotated: list[dict[str, Any]] = []
    errors: list[str] = []

    if apply:
        logs_dir = load_paths(root)["logs"]
        for item in oversized:
            cand = logs_dir / item["name"]
            try:
                planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
                if rotate_log_file(cand, max_bytes=eff_max, keep=eff_keep):
                    rotated.append(item)
            except (OSError, ValueError, planes.PlaneViolationError) as exc:
                errors.append(f"rotate {item['path']}: {exc}")

    return {
        "status": "error" if errors else ("applied" if apply else "dry_run"),
        "ok": not errors,
        "dry_run": not apply,
        "applied": bool(apply),
        "max_bytes": eff_max,
        "keep": eff_keep,
        "oversized_logs": oversized,
        "rotated_logs": rotated if apply else [],
        "errors": errors,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="SecondBrain lifecycle garbage collection, log rotation, and monthly slimming checklist"
    )
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, dest="as_json", help="Print JSON output")

    p_run = sub.add_parser("run", help="Run lifecycle GC (dry-run by default; pass --apply to mutate ephemeral files)")
    common(p_run)
    mode_grp = p_run.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", help="Preview GC candidates without modifying disk (default)")
    mode_grp.add_argument("--apply", action="store_true", help="Execute ephemeral deletions, log rotations, and cursor compaction")

    common(sub.add_parser("status", help="Show read-only GC health counters"))
    common(sub.add_parser("checklist", help="Generate read-only monthly slimming checklist"))

    p_rot = sub.add_parser("rotate-logs", help="Rotate oversized operational logs")
    common(p_rot)
    p_rot.add_argument("--max-bytes", type=int, default=None, help="Size threshold in bytes (defaults to GCConfig.log_max_bytes)")
    p_rot.add_argument("--keep", type=int, default=None, help="Rotated generations to keep (defaults to GCConfig.log_rotations)")
    rot_grp = p_rot.add_mutually_exclusive_group()
    rot_grp.add_argument("--dry-run", action="store_true", help="Preview log rotations without modifying disk (default)")
    rot_grp.add_argument("--apply", action="store_true", help="Apply log rotations")

    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.cmd == "status":
            rep = collect_gc_status(args.root, vault=args.vault)
            if as_json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(
                    f"runtime_bytes={rep['runtime_bytes']} cursor_bytes={rep['cursor_bytes']} "
                    f"oversized_logs={len(rep['oversized_logs'])} "
                    f"idle_dirs={len(rep['idle_dirs_over_threshold'])} "
                    f"temp_reclaimable={rep['temp_items_reclaimable']} "
                    f"cursor_compactable={rep['cursor_compactable_entries']} "
                    f"checklist={rep['checklist_count']}"
                )
            return 0

        if args.cmd == "checklist":
            rep = generate_checklist(args.root, vault=args.vault)
            if as_json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(f"Monthly Slimming Checklist ({rep['count']} item(s), read-only):")
                for item in rep["items"]:
                    label = item.get("path") or item.get("id") or item.get("name") or item.get("kind")
                    print(f"  - [{item['kind']}] {label} (action={item['action']})")
            return 0

        if args.cmd == "rotate-logs":
            rep = run_rotate_logs(
                args.root,
                vault=args.vault,
                max_bytes=args.max_bytes,
                keep=args.keep,
                apply=bool(args.apply),
            )
            if as_json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(
                    f"rotate-logs [{rep['status']}] oversized={len(rep['oversized_logs'])} "
                    f"rotated={len(rep['rotated_logs'])}"
                )
            return 0 if rep["ok"] else 1

        if args.cmd == "run":
            rep = run_gc(args.root, vault=args.vault, apply=bool(args.apply))
            if as_json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(
                    f"gc [{rep['status']}] oversized_logs={len(rep['oversized_logs'])} "
                    f"temp_items={len(rep['temp_items'])} temp_backups={len(rep['temp_backups'])} "
                    f"cursor_compacted={rep['cursor_compaction'].get('compacted_entries', 0)} "
                    f"checklist={rep['checklist_count']} reclaimed_bytes={rep['reclaimed_bytes']}"
                )
            return 0 if rep["ok"] else 1
    except (GCError, planes.PlaneViolationError, ValueError) as exc:
        if as_json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
