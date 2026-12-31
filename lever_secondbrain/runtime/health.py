#!/usr/bin/env python3
"""One-command read-only health check for a SecondBrain checkout (stdlib only).

  python3 -m lever_secondbrain.runtime.health [--root PATH] [--vault PATH] [--json] [--check-hindsight] [--recent-reads N]

Never mutates git, vault/, or .runtime/. Never runs network git fetches.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from lever_secondbrain.backup.config import default_config_path as backup_config_path
from lever_secondbrain.backup.core import load_backup_status
from lever_secondbrain.capture.cli import load_capture_sources_status
from lever_secondbrain.capture.cursor import load_cursor
from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.media.mounts import audit_memory_media_refs
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import audit as A
from lever_secondbrain.runtime import contracts as C
from lever_secondbrain.runtime import jobs as J
from lever_secondbrain.runtime import planes as PL
from lever_secondbrain.runtime import seal as SL
from lever_secondbrain.runtime.paths import _is_installed_wheel, memory_dir, repo_root_of
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file
from lever_secondbrain.safeguards import integrity as IG
from lever_secondbrain.state import fts as F


def _git_info(root: Path) -> dict[str, Any]:
    def run_git(*args: str) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            return proc.returncode, proc.stdout.strip()
        except OSError:
            return 1, ""

    rc, inside = run_git("rev-parse", "--is-inside-work-tree")
    if rc != 0 or inside != "true":
        return {"is_git_repo": False}

    _, branch = run_git("symbolic-ref", "--short", "HEAD")
    _, head = run_git("rev-parse", "--short", "HEAD")
    _, porcelain = run_git("status", "--porcelain")
    dirty_files = [line for line in porcelain.splitlines() if line.strip()]

    behind_origin = None
    ahead_origin = None
    rc_ab, ab = run_git("rev-list", "--left-right", "--count", "HEAD...origin/main")
    if rc_ab == 0 and "\t" in ab:
        left, right = ab.split("\t", 1)
        ahead_origin = int(left)
        behind_origin = int(right)

    return {
        "is_git_repo": True,
        "branch": branch or "DETACHED",
        "head": head,
        "dirty_count": len(dirty_files),
        "ahead_of_origin_main": ahead_origin,
        "behind_origin_main": behind_origin,
    }


def _memory_and_capture(root: Path, vault: Path | None) -> dict[str, Any]:
    paths = load_paths(root)
    mdir = memory_dir(root, vault)
    md_files = sorted(mdir.rglob("*.md")) if mdir.is_dir() else []
    latest_mtime = None
    if md_files:
        newest = max(md_files, key=lambda p: p.stat().st_mtime)
        latest_mtime = dt.datetime.fromtimestamp(newest.stat().st_mtime).astimezone().isoformat(timespec="seconds")

    cursor_error: str | None = None
    try:
        cursor = load_cursor(root)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        cursor = {}
        cursor_error = str(exc)
    cfiles = cursor.get("files", {}) if isinstance(cursor, dict) else {}
    last_capture_at = max((str(v.get("last_run_at") or "") for v in cfiles.values()), default=None) or None

    cfg_path = paths["runtime"] / "capture_sources.toml"
    configured_adapters: list[str] = []
    if cfg_path.is_file():
        try:
            data = load_toml_file(cfg_path)
            raw = data.get("source", [])
            if isinstance(raw, dict):
                raw = [raw]
            if isinstance(raw, list):
                configured_adapters = sorted(
                    {str(item.get("adapter")).strip() for item in raw if isinstance(item, dict) and item.get("adapter")}
                )
        except (OSError, ValueError):
            pass

    probe = load_capture_sources_status(root)
    result: dict[str, Any] = {
        "memory_dir": str(mdir),
        "memory_files": len(md_files),
        "latest_memory_mtime": latest_mtime,
        "cursor_tracked_files": len(cfiles),
        "last_capture_run_at": last_capture_at,
        "capture_sources_configured": cfg_path.is_file(),
        "configured_adapters": configured_adapters,
        "sources_probe_exists": bool(probe.get("exists")),
        "sources_status": probe.get("sources") or {},
        "source_alerts": probe.get("alerts") or [],
    }
    if cursor_error is not None:
        result["cursor_error"] = cursor_error
    return result


def _parse_iso_ts(raw: object) -> dt.datetime | None:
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
    return parsed


def _contract_job_checks(
    jobs_dict: dict[str, Any],
    *,
    now: dt.datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ref_now = now or dt.datetime.now().astimezone()
    stale_jobs: list[dict[str, Any]] = []
    for job in C.PERIODIC_JOBS:
        if job.max_age_hours is None:
            continue
        latest_ts: dt.datetime | None = None
        latest_key: str | None = None
        for key in job.task_keys:
            rec = jobs_dict.get(key)
            if not isinstance(rec, dict):
                continue
            ts = (
                _parse_iso_ts(rec.get("finished_at"))
                or _parse_iso_ts(rec.get("updated_at"))
                or _parse_iso_ts(rec.get("started_at"))
            )
            if ts is not None and (latest_ts is None or ts > latest_ts):
                latest_ts = ts
                latest_key = key
        if latest_ts is None:
            continue
        age_hours = (ref_now - latest_ts).total_seconds() / 3600.0
        if age_hours > float(job.max_age_hours):
            stale_jobs.append({
                "name": job.name,
                "pipeline": job.pipeline,
                "task_keys": list(job.task_keys),
                "last_task": latest_key,
                "last_run_at": latest_ts.isoformat(timespec="seconds"),
                "age_hours": round(age_hours, 1),
                "max_age_hours": job.max_age_hours,
            })

    dropped_entry_jobs: list[dict[str, Any]] = []
    for name, rec in sorted(jobs_dict.items()):
        if not isinstance(rec, dict):
            continue
        details = rec.get("details")
        if not isinstance(details, dict):
            continue
        dropped = details.get("entries_dropped")
        if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
            dropped_entry_jobs.append({"task": name, "entries_dropped": dropped})
    return stale_jobs, dropped_entry_jobs


def _collect_planes_health(root: Path, vault: Path | None) -> tuple[dict[str, Any], str | None]:
    try:
        policy = PL.resolve_planes(root, vault)
    except (PL.PlaneViolationError, ValueError, OSError) as exc:
        return {
            "overrides_configured": False,
            "immutable": [],
            "curated": [],
            "ephemeral": [],
            "error": str(exc),
        }, f"planes policy config error: {exc}"

    def _to_repo_rel(binding: PL.PlaneBinding) -> str:
        try:
            rel = binding.path.relative_to(policy.repo_root).as_posix()
            return rel if rel else "."
        except ValueError:
            return binding.rel_path

    grouped: dict[str, list[str]] = {"immutable": [], "curated": [], "ephemeral": []}
    for binding in policy.bindings:
        rel = _to_repo_rel(binding)
        if rel not in grouped[binding.plane]:
            grouped[binding.plane].append(rel)

    return {
        "overrides_configured": bool(policy.overrides_configured),
        "immutable": grouped["immutable"],
        "curated": grouped["curated"],
        "ephemeral": grouped["ephemeral"],
    }, None


def _collect_seal_health(root: Path, vault: Path | None) -> tuple[dict[str, Any], str | None]:
    try:
        raw = SL.seal_status(root, vault=vault)
    except (SL.SealError, PL.PlaneViolationError, ValueError, OSError) as exc:
        configured = False
        configured_mode = "off"
        grace_days = 0
        try:
            from lever_secondbrain.runtime import config as runtime_config

            scfg = runtime_config.load_seal_config(root)
            configured = bool(scfg.configured)
            configured_mode = str(scfg.mode or "off")
            grace_days = int(scfg.grace_days)
        except (ValueError, OSError):
            pass
        return {
            "configured": configured,
            "configured_mode": configured_mode,
            "effective_level": "off",
            "grace_days": grace_days,
            "immutable_files": 0,
            "sealed_readonly": 0,
            "sealed_append": 0,
            "unsealed": 0,
            "unsealed_outside_grace": 0,
            "unsupported_fs": False,
            "unsupported_reason": None,
            "error": str(exc),
        }, f"seal status check error: {exc}"

    return {
        "configured": bool(raw.get("configured")),
        "configured_mode": str(raw.get("configured_mode") or "off"),
        "effective_level": str(raw.get("effective_level") or "off"),
        "grace_days": int(raw.get("grace_days") or 0),
        "immutable_files": int(raw.get("immutable_files") or 0),
        "sealed_readonly": int(raw.get("sealed_readonly") or 0),
        "sealed_append": int(raw.get("sealed_append") or 0),
        "unsealed": int(raw.get("unsealed") or 0),
        "unsealed_outside_grace": int(raw.get("unsealed_outside_grace") or 0),
        "unsupported_fs": bool(raw.get("unsupported_fs")),
        "unsupported_reason": raw.get("unsupported_reason"),
    }, None


def _collect_gc_health(root: Path, vault: Path | None) -> tuple[dict[str, Any], str | None]:
    default_gc: dict[str, Any] = {
        "available": False,
        "runtime_bytes": 0,
        "cursor_bytes": 0,
        "oversized_logs": [],
        "idle_dirs_over_threshold": [],
        "temp_items_reclaimable": 0,
        "checklist_count": 0,
        "cursor_compactable_entries": 0,
    }
    try:
        from lever_secondbrain.runtime import gc as GC

        raw = GC.collect_gc_status(root, vault=vault)
    except ImportError as exc:
        err_gc = dict(default_gc)
        err_gc["error"] = str(exc)
        return err_gc, f"gc health unavailable: {exc}"
    except (OSError, ValueError, RuntimeError) as exc:
        err_gc = dict(default_gc)
        err_gc["error"] = str(exc)
        return err_gc, f"gc status check error: {exc}"

    return {
        "available": True,
        "runtime_bytes": int(raw.get("runtime_bytes") or 0),
        "cursor_bytes": int(raw.get("cursor_bytes") or 0),
        "oversized_logs": list(raw.get("oversized_logs") or []),
        "idle_dirs_over_threshold": list(raw.get("idle_dirs_over_threshold") or []),
        "temp_items_reclaimable": int(raw.get("temp_items_reclaimable") or 0),
        "checklist_count": int(raw.get("checklist_count") or 0),
        "cursor_compactable_entries": int(raw.get("cursor_compactable_entries") or 0),
    }, None


def collect_health(
    repo_root: Path | None = None,
    vault: Path | None = None,
    *,
    check_hindsight: bool = False,
    recent_reads: int = 5,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    git_info = _git_info(root)
    capture_info = _memory_and_capture(root, vault)
    fts_info = F.status(root, vault)
    upper_info = UI.status(root, vault)
    media_info = audit_memory_media_refs(repo_root=root, vault=vault)
    jobs_info = J.load_status(root)
    jobs_dict = jobs_info.get("jobs") or {}
    lock_tasks = set(jobs_dict.keys())
    locks_dir = root / ".runtime" / "locks"
    if locks_dir.is_dir():
        for lp in locks_dir.glob("*.lock"):
            lock_tasks.add(lp.stem)
    lock_map = {t: J.lock_status(root, t) for t in sorted(lock_tasks)}

    mem_files = int(capture_info["memory_files"])
    indexed_files = int(fts_info.get("files") or 0)
    fts_lag_files = max(0, mem_files - indexed_files) if fts_info.get("exists") else mem_files

    stale_locks = [
        name for name, info in lock_map.items()
        if isinstance(info, dict) and info.get("stale")
    ]
    job_alerts = list(jobs_info.get("alerts") or [])
    stale_jobs, dropped_entry_jobs = _contract_job_checks(jobs_dict)
    planes_info, planes_err = _collect_planes_health(root, vault)
    seal_info, seal_err = _collect_seal_health(root, vault)
    gc_info, gc_err = _collect_gc_health(root, vault)

    backup_configured = backup_config_path(root).is_file()
    backup_raw = load_backup_status(root)
    backup_info: dict[str, Any] = {
        "configured": backup_configured,
        "exists": bool(backup_raw.get("exists")),
        "ok": backup_raw.get("ok"),
        "last_run": backup_raw.get("last_run"),
        "snapshot": backup_raw.get("snapshot"),
        "archive_bytes": backup_raw.get("archive_bytes"),
        "remote_enabled": backup_raw.get("remote_enabled"),
        "remote_verified": backup_raw.get("remote_verified"),
        "error": backup_raw.get("error"),
    }

    integrity_exists = IG.state_path(root).exists()
    integrity_info: dict[str, Any] = {"initialized": False, "ok": None}
    integrity_failed = False
    if integrity_exists:
        iv = IG.verify_integrity(root, vault=vault, advance=False)
        tampered_list = list(iv.get("tampered_prefix") or [])
        truncated_list = list(iv.get("truncated") or [])
        deleted_list = list(iv.get("deleted") or [])
        chain_ok = bool(iv.get("chain_ok"))
        chain_errors = list(iv.get("chain_errors") or [])
        integrity_info = {
            "initialized": True,
            "ok": bool(iv.get("ok")),
            "chain_seq": iv.get("chain_seq"),
            "chain_hash": iv.get("chain_hash"),
            "snapshot_root": iv.get("snapshot_root"),
            "files_tracked": int(iv.get("files_tracked") or 0),
            "unchanged_count": len(iv.get("unchanged_ok") or []),
            "appended_count": len(iv.get("appended_ok") or []),
            "new_count": len(iv.get("new_files") or []),
            "tampered_count": len(tampered_list),
            "truncated_count": len(truncated_list),
            "deleted_count": len(deleted_list),
            "chain_ok": chain_ok,
            "chain_errors": chain_errors,
            "error": iv.get("error"),
        }
        if tampered_list or truncated_list or deleted_list or not chain_ok or iv.get("error"):
            integrity_failed = True

    warnings: list[str] = []
    backup_failed = False
    capture_probe_error = False
    if capture_info.get("cursor_error"):
        warnings.append(f"capture cursor read error: {capture_info['cursor_error']}")
    for alert in capture_info.get("source_alerts") or []:
        if not isinstance(alert, dict):
            continue
        msg = str(alert.get("message") or alert.get("code") or "capture source alert")
        warnings.append(f"capture probe: {msg}")
        if alert.get("severity") == "error":
            capture_probe_error = True
    if git_info.get("dirty_count", 0) > 0:
        warnings.append(f"git working tree has {git_info['dirty_count']} uncommitted change(s)")
    if git_info.get("behind_origin_main"):
        warnings.append(f"checkout is behind origin/main by {git_info['behind_origin_main']} commit(s)")
    if mem_files > 0 and not fts_info.get("exists"):
        state_index_cmd = (
            "secondbrain state index"
            if _is_installed_wheel()
            else "python3 -m lever_secondbrain.state.cli index"
        )
        warnings.append(f"FTS5 index does not exist yet (run `{state_index_cmd}`)")
    elif fts_lag_files > 0:
        warnings.append(f"FTS5 index lags behind memory dir by {fts_lag_files} file(s)")
    if stale_locks:
        warnings.append(f"stale job locks detected: {', '.join(sorted(stale_locks))}")
    if job_alerts:
        warnings.append(f"{len(job_alerts)} active job alert(s) in jobs_status.json")
    for item in stale_jobs:
        warnings.append(
            f"periodic job '{item['name']}' is stale "
            f"({item['age_hours']}h since last run; window {item['max_age_hours']}h)"
        )
    for item in dropped_entry_jobs:
        warnings.append(
            f"job '{item['task']}' reported entries_dropped={item['entries_dropped']} (silent truncation)"
        )
    if backup_configured:
        if not backup_info["exists"]:
            warnings.append("encrypted backup is configured (.runtime/backup.toml) but has not run yet")
        elif backup_info["ok"] is False:
            backup_failed = True
            warnings.append(f"last encrypted backup failed: {backup_info['error'] or 'unknown error'}")
        elif backup_info["remote_enabled"] and not backup_info["remote_verified"]:
            warnings.append("last encrypted backup did not verify remote mirror")
    if media_info.get("config_error"):
        warnings.append(f"media_mounts.toml invalid: {media_info['config_error']}")
    if media_info.get("missing_mounts"):
        warnings.append(f"missing media mount(s): {', '.join(media_info['missing_mounts'])}")
    if int(media_info.get("broken_count") or 0) > 0:
        media_check_cmd = (
            "secondbrain media check --scan-memory --json"
            if _is_installed_wheel()
            else "python3 -m lever_secondbrain.media.cli check --scan-memory --json"
        )
        warnings.append(
            f"{media_info['broken_count']} broken media:// pointer(s) in 01-memory "
            f"(run `{media_check_cmd}`)"
        )
    if integrity_info.get("initialized"):
        ig_warned = False
        if integrity_info.get("tampered_count", 0) > 0:
            warnings.append(
                f"01-memory integrity: {integrity_info['tampered_count']} file(s) have tampered prefix"
            )
            ig_warned = True
        if integrity_info.get("truncated_count", 0) > 0:
            warnings.append(
                f"01-memory integrity: {integrity_info['truncated_count']} file(s) truncated"
            )
            ig_warned = True
        if integrity_info.get("deleted_count", 0) > 0:
            warnings.append(
                f"01-memory integrity: {integrity_info['deleted_count']} tracked file(s) deleted"
            )
            ig_warned = True
        if not integrity_info.get("chain_ok"):
            err_detail = "; ".join(integrity_info.get("chain_errors") or []) or str(
                integrity_info.get("error") or "chain verification failed"
            )
            warnings.append(f"01-memory integrity chain broken: {err_detail}")
            ig_warned = True
        elif integrity_info.get("error") and not ig_warned:
            warnings.append(f"01-memory integrity error: {integrity_info['error']}")
    if planes_err:
        warnings.append(planes_err)
    hardening_exists = False
    try:
        from lever_secondbrain.runtime import config as runtime_config

        os.lstat(runtime_config.hardening_config_path(root))
        hardening_exists = True
    except FileNotFoundError:
        hardening_exists = False
    except OSError:
        hardening_exists = True
    if seal_err and (
        hardening_exists
        or (seal_info.get("configured") and seal_info.get("configured_mode") != "off")
    ):
        warnings.append(seal_err)
    elif seal_info.get("configured") and seal_info.get("configured_mode") != "off":
        if seal_info["unsupported_fs"]:
            reason = seal_info["unsupported_reason"] or "filesystem does not support OS sealing"
            warnings.append(f"OS seal unsupported on filesystem: {reason}")
        if int(seal_info.get("unsealed_outside_grace") or 0) > 0:
            warnings.append(
                f"OS seal: {seal_info['unsealed_outside_grace']} immutable file(s) unsealed outside grace window"
            )
    if gc_err:
        warnings.append(gc_err)
    else:
        if gc_info["oversized_logs"]:
            warnings.append(
                f"GC: {len(gc_info['oversized_logs'])} oversized log file(s) exceed rotation threshold"
            )
        # quota-ok: 5 MiB cursor size alert threshold matching GCConfig.log_max_bytes
        if int(gc_info.get("cursor_bytes") or 0) > 5 * 1024 * 1024:
            warnings.append(
                f"GC: capture_cursor.json size ({gc_info['cursor_bytes']} bytes) exceeds 5 MiB"
            )
        if gc_info["idle_dirs_over_threshold"]:
            warnings.append(
                f"GC: {len(gc_info['idle_dirs_over_threshold'])} idle .runtime directory(ies) exceed threshold"
            )

    status = "ok"
    if (
        job_alerts
        or stale_locks
        or backup_failed
        or capture_probe_error
        or stale_jobs
        or dropped_entry_jobs
        or integrity_failed
    ):
        status = "degraded"
    elif warnings:
        status = "attention"

    models_env_configured = (root / ".runtime" / "models.env").is_file()
    report: dict[str, Any] = {
        "status": status,
        "core_mode_ready": True,
        "models_env_configured": models_env_configured,
        "checked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "git": git_info,
        "capture": capture_info,
        "fts": {
            "exists": bool(fts_info.get("exists")),
            "files_indexed": indexed_files,
            "entries": int(fts_info.get("entries") or 0),
            "lag_files": fts_lag_files,
            "last_indexed_at": fts_info.get("last_indexed_at"),
            "size_bytes": int(fts_info.get("size_bytes") or 0),
        },
        "upper_index": {
            "exists": bool(upper_info.get("exists")),
            "doc_count": int(upper_info.get("doc_count") or 0),
            "indexed_at": upper_info.get("indexed_at"),
            "layer_counts": upper_info.get("layer_counts") or {},
            "size_bytes": int(upper_info.get("size_bytes") or 0),
        },
        "media": {
            "configured": bool(media_info.get("configured")),
            "ok": bool(media_info.get("ok")),
            "mount_count": int(media_info.get("count") or 0),
            "missing_mounts": list(media_info.get("missing_mounts") or []),
            "refs_total": int(media_info.get("refs_total") or 0),
            "refs_ok": int(media_info.get("refs_ok") or 0),
            "broken_count": int(media_info.get("broken_count") or 0),
            "broken_refs": list(media_info.get("broken_refs") or []),
            "config_error": media_info.get("config_error"),
        },
        "jobs": {
            "count": int(jobs_info.get("count") or 0),
            "alerts": job_alerts,
            "stale_locks": sorted(stale_locks),
            "stale_jobs": stale_jobs,
            "dropped_entry_jobs": dropped_entry_jobs,
            "statuses": {
                name: rec.get("status")
                for name, rec in sorted(jobs_dict.items())
                if isinstance(rec, dict)
            },
        },
        "contracts": {
            "pipelines": len(C.PIPELINES),
            "periodic_jobs": len(C.PERIODIC_JOBS),
        },
        "backup": backup_info,
        "integrity": integrity_info,
        "planes": planes_info,
        "seal": seal_info,
        "gc": gc_info,
        "recall_audit": A.summarize_access(root, hours=24, recent_limit=max(0, int(recent_reads))),
        "warnings": warnings,
    }

    if check_hindsight:
        from lever_secondbrain.state import hindsight as H

        report["hindsight"] = H.stats()
    return report


def _format_text(rep: dict[str, Any]) -> str:
    g = rep["git"]
    c = rep["capture"]
    f = rep["fts"]
    j = rep["jobs"]
    lines = [
        f"SecondBrain Health [{rep['status'].upper()}] @ {rep['checked_at']}",
        f"  root    : {rep['root']}",
    ]
    if g.get("is_git_repo"):
        lines.append(
            f"  git     : {g['branch']}@{g['head']} dirty={g['dirty_count']} "
            f"ahead={g['ahead_of_origin_main']} behind={g['behind_origin_main']}"
        )
    source_alerts = c.get("source_alerts") or []
    lines.append(
        f"  capture : files={c['memory_files']} cursor={c['cursor_tracked_files']} "
        f"adapters={','.join(c['configured_adapters']) or '(none)'} "
        f"probe_alerts={len(source_alerts)} last_run={c['last_capture_run_at'] or '-'}"
    )
    lines.append(
        f"  fts5    : exists={str(f['exists']).lower()} indexed={f['files_indexed']}/{c['memory_files']} "
        f"lag_files={f['lag_files']} entries={f['entries']} last_indexed={f['last_indexed_at'] or '-'}"
    )
    u = rep.get("upper_index") or {}
    lines.append(
        f"  upper   : exists={str(bool(u.get('exists'))).lower()} docs={int(u.get('doc_count') or 0)} "
        f"indexed_at={u.get('indexed_at') or '-'}"
    )
    m = rep.get("media") or {}
    if m.get("configured") or int(m.get("refs_total") or 0) > 0 or m.get("config_error"):
        lines.append(
            f"  media   : mounts={int(m.get('mount_count') or 0)} missing={len(m.get('missing_mounts') or [])} "
            f"refs={int(m.get('refs_total') or 0)} ok={int(m.get('refs_ok') or 0)} "
            f"broken={int(m.get('broken_count') or 0)}"
        )
    lines.append(
        f"  jobs    : count={j['count']} alerts={len(j['alerts'])} stale_locks={len(j['stale_locks'])} "
        f"stale_jobs={len(j.get('stale_jobs') or [])} dropped={len(j.get('dropped_entry_jobs') or [])} "
        f"statuses={json.dumps(j['statuses'], ensure_ascii=False)}"
    )
    b = rep.get("backup") or {}
    if b.get("configured") or b.get("exists"):
        lines.append(
            f"  backup  : configured={str(bool(b.get('configured'))).lower()} ok={b.get('ok')} "
            f"remote_verified={b.get('remote_verified')} snapshot={b.get('snapshot') or '-'} "
            f"last_run={b.get('last_run') or '-'}"
        )
    ig = rep.get("integrity") or {}
    if ig.get("initialized") or ig.get("error"):
        seq_val = ig.get("chain_seq")
        seq_str = str(seq_val) if seq_val is not None else "-"
        tampered_total = int(ig.get("tampered_count") or 0) + int(ig.get("truncated_count") or 0)
        chain_label = "ok" if ig.get("chain_ok") else "broken"
        lines.append(
            f"  integrity : seq={seq_str} files={int(ig.get('files_tracked') or 0)} "
            f"appended={int(ig.get('appended_count') or 0)} new={int(ig.get('new_count') or 0)} "
            f"tampered={tampered_total} deleted={int(ig.get('deleted_count') or 0)} chain={chain_label}"
        )
    pl = rep.get("planes") or {}
    if pl:
        lines.append(
            f"  planes  : overrides={str(bool(pl.get('overrides_configured'))).lower()} "
            f"immutable={len(pl.get('immutable') or [])} "
            f"curated={len(pl.get('curated') or [])} "
            f"ephemeral={len(pl.get('ephemeral') or [])}"
        )
    sl = rep.get("seal") or {}
    if sl:
        lines.append(
            f"  seal    : configured={str(bool(sl.get('configured'))).lower()} "
            f"mode={sl.get('configured_mode') or 'off'} effective={sl.get('effective_level') or 'off'} "
            f"files={int(sl.get('immutable_files') or 0)} ro={int(sl.get('sealed_readonly') or 0)} "
            f"append={int(sl.get('sealed_append') or 0)} unsealed={int(sl.get('unsealed') or 0)}"
        )
    gc = rep.get("gc") or {}
    if gc:
        avail_prefix = "available=false " if gc.get("available") is False else ""
        lines.append(
            f"  gc      : {avail_prefix}runtime_bytes={int(gc.get('runtime_bytes') or 0)} "
            f"cursor_bytes={int(gc.get('cursor_bytes') or 0)} "
            f"oversized_logs={len(gc.get('oversized_logs') or [])} "
            f"idle_dirs={len(gc.get('idle_dirs_over_threshold') or [])} "
            f"reclaimable_tmp={int(gc.get('temp_items_reclaimable') or 0)} "
            f"checklist={int(gc.get('checklist_count') or 0)}"
        )
    ra = rep.get("recall_audit") or {}
    if ra.get("exists") and (ra.get("total_in_window") or ra.get("total_lines_scanned")):
        callers = ",".join(f"{k}:{v}" for k, v in (ra.get("by_caller") or {}).items()) or "-"
        cmds = ",".join(f"{k}:{v}" for k, v in (ra.get("by_cmd") or {}).items()) or "-"
        zero_hits = int(ra.get("zero_hit_recalls") or 0)
        lines.append(
            f"  audit   : calls_24h={ra.get('total_in_window', 0)} zero_hits={zero_hits} "
            f"callers={callers} cmds={cmds}"
        )
        recent_items = ra.get("recent") or []
        if recent_items:
            parts: list[str] = []
            for item in recent_items:
                ts_short = str(item.get("ts") or "")[11:19] or str(item.get("ts") or "-")
                meta_bits: list[str] = []
                if item.get("mode"):
                    meta_bits.append(str(item["mode"]))
                if item.get("hits") is not None:
                    meta_bits.append(f"hits={item['hits']}")
                if item.get("fallback"):
                    meta_bits.append(f"fb={item['fallback']}")
                if item.get("ok") is False:
                    meta_bits.append("ok=false")
                suffix = f"[{','.join(meta_bits)}]" if meta_bits else ""
                parts.append(f"{ts_short} {item.get('caller')} {item.get('module')}.{item.get('cmd')}{suffix}")
            lines.append("  recent  : " + " | ".join(parts))
    else:
        lines.append("  audit   : no recall audit entries yet")
    if rep["warnings"]:
        lines.append("  warnings:")
        for w in rep["warnings"]:
            lines.append(f"    - {w}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Read-only SecondBrain health check")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    parser.add_argument("--check-hindsight", action="store_true", help="Also probe local Hindsight server")
    parser.add_argument(
        "--recent-reads",
        type=int,
        default=5,
        help="Number of recent CLI recall audit entries to include (default 5)",
    )
    args = parser.parse_args(argv)

    rep = collect_health(
        args.root,
        args.vault,
        check_hindsight=args.check_hindsight,
        recent_reads=args.recent_reads,
    )
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(_format_text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
