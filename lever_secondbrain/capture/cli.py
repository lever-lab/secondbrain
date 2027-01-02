#!/usr/bin/env python3
"""Unified capture entry + unified exit.

  python3 -m lever_secondbrain.capture.cli list [--include-local] [--json]
  python3 -m lever_secondbrain.capture.cli run <adapter> --src <file_or_dir> [--sink local|outbox|remote|live_notes] ...
  python3 -m lever_secondbrain.capture.cli tick [--config PATH] [--with-index] [--json] [--no-cursor]
  python3 -m lever_secondbrain.capture.cli discover [--scan-root DIR] [--write-config] [--force] [--json]
  python3 -m lever_secondbrain.capture.cli append [--stream STREAM] [--source SRC] [--role ROLE] [--file PATH | TEXT] ...
  python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream STREAM] [--default-role ROLE] ...
  python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample PATH [--stream STREAM] [--json]

local      -> writer.append_entry (idempotent) + validator
outbox     -> sync.emit_outbox packets for the hub to ingest
remote     -> hub POST /v1/ingest with outbox fallback
live_notes -> state.live_notes 1-to-1 in-place mirror (with optional freeze_folders)

`run` and `tick` use the incremental file cursor by default: files whose
(mtime_ns, size) signature is unchanged since a successful run are skipped.
Pass `--no-cursor` / `--full` to force a full rescan.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import errno
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.note import parse_time
from lever_secondbrain.capture.adapters.platforms.common import (
    iter_files,
    read_jsonl_stream,
    read_jsonl_text,
    split_jsonl_lines,
    to_local,
)
from lever_secondbrain.capture.cursor import (
    file_identity,
    file_signature,
    is_unchanged,
    load_cursor,
    mark_done,
    safe_incremental_state,
    update_cursor,
)
from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.capture.registry import (
    DEFAULT_SOURCE_KIND,
    LOCAL_ADAPTER_PREFIX,
    adapter_source_kind,
    get_adapter,
    list_adapters,
    resolve_local_adapter_path,
)
from lever_secondbrain.runtime.filelock import LockBusyError, lock_file, unlock_file
from lever_secondbrain.capture.sync import emit_outbox, entry_to_packet, make_packet, send_or_queue
from lever_secondbrain.capture.validator import validate_file, validate_memory_dir
from lever_secondbrain.capture.writer import (
    VALID_ROLES,
    CaptureEntry,
    append_entries,
    append_entry,
    clean_meta_value,
    compute_entry_id,
    format_entry_ts,
    load_paths,
    load_stream_configs,
    resolve_stream_default_role,
    sanitize_slug,
    target_file_path,
)
from lever_secondbrain.runtime.config import load_config
from lever_secondbrain.runtime.paths import _is_installed_wheel, repo_root_of
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file

SOURCES_STATUS_REL = Path(".runtime") / "state" / "capture_sources_status.json"
ZERO_PARSE_ALERT_TICKS = 2


def sources_status_path(repo_root: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    return root / SOURCES_STATUS_REL


def load_capture_sources_status(repo_root: Path | None = None) -> dict[str, Any]:
    """Read-only loader for per-source silent-drop probe state."""
    path = sources_status_path(repo_root)
    if not path.is_file():
        return {"exists": False, "path": str(path), "sources": {}, "alerts": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"exists": False, "path": str(path), "sources": {}, "alerts": []}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"exists": False, "path": str(path), "sources": {}, "alerts": []}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    alerts = data.get("alerts") if isinstance(data.get("alerts"), list) else []
    return {
        "exists": True,
        "path": str(path),
        "updated_at": data.get("updated_at"),
        "sources": sources,
        "alerts": alerts,
    }


def _save_capture_sources_status(repo_root: Path, payload: dict[str, Any]) -> Path:
    path = sources_status_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return path


def _save_report_json(report_path: Path, payload: dict[str, Any]) -> Path:
    target = Path(report_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


def _filter_stream_noise(
    entries: list[CaptureEntry],
    *,
    source_kind: str,
    stream: str | None = None,
    default_role: str | None = None,
) -> tuple[list[CaptureEntry], int]:
    """Filter harness-injected user noise for stream adapters before persistence."""
    if source_kind != "stream" or not entries:
        return entries, 0
    kept: list[CaptureEntry] = []
    dropped = 0
    for entry in entries:
        eff_role = entry.role or default_role
        eff_kind = stream or entry.kind
        if (
            eff_role == "user"
            and eff_kind == "dialogue"
            and is_injected_user_noise(entry.content)
        ):
            dropped += 1
            continue
        kept.append(entry)
    return kept, dropped


def _allocate_probe_key(
    base_key: str,
    used_keys: set[str],
    *,
    src_path: Path | None = None,
) -> str:
    """Keep the first/unique probe key backward-compatible; disambiguate duplicates."""
    if base_key not in used_keys:
        used_keys.add(base_key)
        return base_key
    if src_path is not None:
        seg = re.sub(r"[^A-Za-z0-9._-]+", "_", src_path.name.strip()).strip("_")
        if seg and not base_key.endswith(f":{seg}"):
            candidate = f"{base_key}:{seg}"
            if candidate not in used_keys:
                used_keys.add(candidate)
                return candidate
    suffix = 2
    while True:
        candidate = f"{base_key}#{suffix}"
        if candidate not in used_keys:
            used_keys.add(candidate)
            return candidate
        suffix += 1


def _filter_entries_since_days(
    entries: list[CaptureEntry],
    since_days: int | float | None,
    *,
    now_utc: dt.datetime | None = None,
) -> tuple[list[CaptureEntry], int]:
    if since_days is None or not entries:
        return entries, 0
    ref_now = now_utc or dt.datetime.now(dt.timezone.utc)
    cutoff = ref_now - dt.timedelta(days=float(since_days))
    kept: list[CaptureEntry] = []
    dropped = 0
    for entry in entries:
        ts = getattr(entry, "timestamp", None)
        if isinstance(ts, dt.datetime):
            if _to_utc_datetime(ts) < cutoff:
                dropped += 1
                continue
        kept.append(entry)
    return kept, dropped


def _apply_source_overrides(
    entries: list[CaptureEntry],
    *,
    stream: str | None = None,
    default_role: str | None = None,
) -> list[CaptureEntry]:
    if not stream and not default_role:
        return entries
    out: list[CaptureEntry] = []
    for entry in entries:
        updates: dict[str, Any] = {}
        if stream:
            updates["kind"] = stream
        if default_role and not entry.role:
            updates["role"] = default_role
        out.append(dataclasses.replace(entry, **updates) if updates else entry)
    return out


def run_adapter(
    adapter_name: str,
    src: Path | str,
    *,
    sink: str = "local",
    source: str | None = None,
    machine_id: str | None = None,
    outbox_dir: Path | None = None,
    dry_run: bool = False,
    repo_root: Path | None = None,
    hub_url: str | None = None,
    ingest_token: str | None = None,
    use_cursor: bool = True,
    stream: str | None = None,
    default_role: str | None = None,
    exclude_folders: list[str] | None = None,
    include_folders: list[str] | None = None,
    since_days: int | float | None = None,
    osascript_timeout: float | None = None,
    rules_path: Path | str | None = None,
    media_mount: str | None = None,
    report_json: Path | str | None = None,
    freeze_folders: list[str] | None = None,
    freeze_stream: str | None = None,
) -> dict[str, Any]:
    adapter = get_adapter(adapter_name, repo_root=repo_root)
    source_kind = adapter_source_kind(adapter)
    if sink not in ("local", "outbox", "remote", "live_notes"):
        raise ValueError("sink must be local, outbox, remote or live_notes")
    if stream is not None:
        stream = sanitize_slug(stream, field="stream")
    if freeze_stream is not None:
        freeze_stream = sanitize_slug(freeze_stream, field="freeze_stream")
    if default_role is not None:
        clean_role = default_role.strip()
        if clean_role not in VALID_ROLES:
            raise ValueError(f"invalid default_role: {default_role}")
        default_role = clean_role
    if since_days is not None:
        if (
            isinstance(since_days, bool)
            or not isinstance(since_days, (int, float))
            or not math.isfinite(since_days)
            or since_days <= 0
        ):
            raise ValueError("since_days must be a positive finite number")
    if osascript_timeout is not None:
        if (
            isinstance(osascript_timeout, bool)
            or not isinstance(osascript_timeout, (int, float))
            or not math.isfinite(osascript_timeout)
            or osascript_timeout <= 0
        ):
            raise ValueError("osascript_timeout must be a positive finite number")
    cfg = load_config(
        {"hub_url": hub_url, "ingest_token": ingest_token, "machine_id": machine_id}, repo_root=repo_root
    )
    machine_id = cfg["machine_id"]
    if sink in ("outbox", "remote") and not machine_id and not dry_run:
        raise ValueError("--machine is required for --sink outbox/remote (or set machine_id)")
    if sink == "remote" and not cfg["hub_url"] and not dry_run:
        raise ValueError("--remote <url> is required for --sink remote (or set hub_url)")

    is_virtual_fn = getattr(adapter, "is_virtual_source", None)
    is_virtual = bool(callable(is_virtual_fn) and is_virtual_fn(src))
    if is_virtual:
        canon_fn = getattr(adapter, "canonical_virtual_source", None)
        src_value: Path | str = canon_fn(src) if callable(canon_fn) else str(src)
    else:
        src_path = Path(src)
        if not src_path.exists():
            raise ValueError(f"source not found: {src_path}")
        src_value = src_path

    batch_import_fn = getattr(adapter, "parse_batch", None)
    is_batch_import = source_kind == "batch_import" and callable(batch_import_fn)
    report: dict[str, Any] = {
        "adapter": adapter.name,
        "source_kind": source_kind,
        "sink": sink,
        "dry_run": dry_run,
        "cursor": False if is_batch_import else use_cursor,
        "files_scanned": 0,
        "files_skipped": 0,
        "ignored_files": 0,
        "filtered_noise": 0,
        "parsed": 0,
        "written": 0,
        "duplicates": 0,
        "queued": 0,
        "fallback_to_outbox": False,
        "errors": [],
        "validated": {"passed": 0, "failed": 0},
        "sessions": [],
    }
    if stream is not None:
        report["stream"] = stream
    if default_role is not None:
        report["default_role"] = default_role
    touched: set[Path] = set()
    remote_packets: list[dict[str, Any]] = []
    sessions: set[str] = set()
    cursor_state = load_cursor(repo_root) if (use_cursor and not is_batch_import) else None
    pending_local: list[tuple[Path, tuple[int, int], tuple[Path, ...], dict[str, Any]]] = []
    pending_remote: list[tuple[Path, tuple[int, int], dict[str, Any]]] = []

    def write_entries_batch(entries: list[Any], file_touched: list[Path]) -> int:
        """Write entries to configured sink using batch local append; return error count."""
        if not entries:
            return 0
        entries = _apply_source_overrides(entries, stream=stream, default_role=default_role)
        if sink == "local":
            try:
                results = append_entries(entries, repo_root=repo_root)
                for res in results:
                    if res.status == "written":
                        report["written"] += 1
                        touched.add(res.path)
                        file_touched.append(res.path)
                    else:
                        report["duplicates"] += 1
                return 0
            except (ValueError, OSError):
                # Fall back to per-entry writes so one bad entry does not block valid siblings.
                err_count = 0
                for entry in entries:
                    try:
                        res = append_entry(entry, repo_root=repo_root)
                        if res.status == "written":
                            report["written"] += 1
                            touched.add(res.path)
                            file_touched.append(res.path)
                        else:
                            report["duplicates"] += 1
                    except (ValueError, OSError) as exc:
                        report["errors"].append(f"{entry.entry_id}: {exc}")
                        err_count += 1
                return err_count

        err_count = 0
        for entry in entries:
            try:
                if sink == "outbox":
                    emit_outbox(make_packet(
                        machine_id=machine_id or "",
                        content=entry.content,
                        timestamp=entry.timestamp,
                        stream=entry.kind,
                        source=entry.source,
                        role=entry.role,
                        session=entry.session,
                        entry_id=entry.entry_id,
                        origin=entry.origin,
                    ), outbox_dir, repo_root)
                    report["queued"] += 1
                else:
                    remote_packets.append(entry_to_packet(entry, machine_id or ""))
            except (ValueError, OSError) as exc:
                report["errors"].append(f"{entry.entry_id}: {exc}")
                err_count += 1
        return err_count

    incremental_fn = getattr(adapter, "parse_file_incremental", None)
    snapshot_diff_fn = getattr(adapter, "parse_snapshot_diff", None)
    fetch_live_notes_fn = getattr(adapter, "fetch_live_notes", None)
    pending_snapshot_updates: dict[str, Any] = {}
    snapshot_parse_errors = 0
    snapshot_write_errors = 0

    if sink == "live_notes":
        if not callable(fetch_live_notes_fn):
            raise ValueError(f"adapter {adapter.name!r} does not support sink='live_notes'")
        from lever_secondbrain.state import live_notes as LN

        notes, fetch_errors, files_scanned = fetch_live_notes_fn(
            src_value,
            source=source,
            exclude_folders=exclude_folders,
            include_folders=include_folders,
            since_days=since_days,
            osascript_timeout=osascript_timeout,
        )
        report["cursor"] = False
        report["files_scanned"] = files_scanned
        report["parsed"] = len(notes)
        report["errors"].extend(fetch_errors)
        sessions.update(
            str(n.get("folder") or "").strip() for n in notes if str(n.get("folder") or "").strip()
        )
        is_full_sync = (since_days is None) and (len(fetch_errors) == 0)
        eff_source = source or getattr(adapter, "default_source", adapter.name)
        eff_freeze_stream = freeze_stream or LN.DEFAULT_FREEZE_STREAM
        sync_res = LN.sync_live_notes(
            repo_root,
            notes,
            source=eff_source,
            is_full_sync=is_full_sync,
            freeze_folders=freeze_folders,
            freeze_stream=eff_freeze_stream,
            dry_run=dry_run,
        )
        report["live_notes"] = {
            "dir": sync_res["dir"],
            "source": sync_res["source"],
            "is_full_sync": sync_res["is_full_sync"],
            "created": sync_res["created"],
            "updated": sync_res["updated"],
            "unchanged": sync_res["unchanged"],
            "archived": sync_res["archived"],
            "restored": sync_res["restored"],
            "frozen": sync_res["frozen"],
            "skipped_privacy": sync_res["skipped_privacy"],
            "frozen_coords": sync_res["frozen_coords"],
        }
        if not dry_run and sync_res["frozen"] > 0:
            report["written"] = sync_res["frozen"]
            report["validated"]["passed"] = sync_res["frozen"]
        if sync_res.get("errors"):
            report["errors"].extend(sync_res["errors"])
        report["sessions"] = sorted(sessions)
        report["ok"] = not report["errors"]
        if report_json is not None:
            try:
                _save_report_json(Path(report_json), report)
            except OSError as exc:
                raise ValueError(f"cannot write --report-json {report_json}: {exc}") from exc
        return report

    if is_batch_import:
        assert isinstance(src_value, Path)
        import inspect

        batch_kwargs: dict[str, Any] = {
            "source": source,
            "machine_id": machine_id,
            "rules_path": Path(rules_path) if rules_path is not None else None,
            "media_mount": media_mount,
        }
        try:
            sig = inspect.signature(batch_import_fn)
            if "repo_root" in sig.parameters:
                batch_kwargs["repo_root"] = repo_root
        except (TypeError, ValueError):
            pass
        parsed, batch_summary = batch_import_fn(src_value, **batch_kwargs)
        report["files_scanned"] = parsed.files_scanned
        report["files_skipped"] = int(batch_summary.get("skipped_total", 0) or 0)
        report["ignored_files"] = getattr(parsed, "ignored_files", 0)
        report["parsed"] = len(parsed.entries)
        report["errors"].extend(parsed.errors)
        report["batch_summary"] = batch_summary
        sessions.update(e.session for e in parsed.entries if e.session)
        if not dry_run:
            write_entries_batch(parsed.entries, [])
    elif callable(snapshot_diff_fn):
        prev_snapshot_state = adapter.load_snapshot_state(repo_root) if use_cursor else None
        parsed, pending_snapshot_updates, snap_skipped = snapshot_diff_fn(
            src_value,
            source=source,
            machine_id=machine_id,
            exclude_folders=exclude_folders,
            include_folders=include_folders,
            since_days=since_days,
            prev_state=prev_snapshot_state,
            use_cursor=use_cursor,
            osascript_timeout=osascript_timeout,
        )
        report["files_scanned"] = parsed.files_scanned
        report["files_skipped"] = snap_skipped
        report["ignored_files"] = getattr(parsed, "ignored_files", 0)
        report["filtered_noise"] = int(getattr(parsed, "filtered_noise", 0) or 0)
        report["parsed"] = len(parsed.entries)
        report["errors"].extend(parsed.errors)
        sessions.update(e.session for e in parsed.entries if e.session)
        snapshot_parse_errors = len(parsed.errors)
        if not dry_run:
            snapshot_write_errors = write_entries_batch(parsed.entries, [])
    elif not use_cursor:
        assert isinstance(src_value, Path)
        parsed = adapter.parse_path(src_value, source=source, machine_id=machine_id)
        entries, extra_filtered = _filter_stream_noise(
            parsed.entries, source_kind=source_kind, stream=stream, default_role=default_role
        )
        entries, _ = _filter_entries_since_days(entries, since_days)
        report["files_scanned"] = parsed.files_scanned
        report["ignored_files"] = getattr(parsed, "ignored_files", 0)
        report["filtered_noise"] = int(getattr(parsed, "filtered_noise", 0) or 0) + extra_filtered
        report["parsed"] = len(entries)
        report["errors"].extend(parsed.errors)
        sessions.update(e.session for e in entries if e.session)
        if not dry_run:
            write_entries_batch(entries, [])
    else:
        assert cursor_state is not None
        assert isinstance(src_value, Path)
        cutoff_dt = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=float(since_days))
            if since_days is not None
            else None
        )
        cutoff_epoch = cutoff_dt.timestamp() if cutoff_dt is not None else None
        for file in iter_files(src_value, adapter.suffixes):
            try:
                signature = file_signature(file)
            except OSError as exc:
                report["errors"].append(f"{file.name}: cannot stat ({exc})")
                continue
            if cutoff_epoch is not None and (signature[0] / 1_000_000_000.0) < cutoff_epoch:
                report["files_skipped"] += 1
                continue
            if is_unchanged(cursor_state, adapter.name, file, signature):
                report["files_skipped"] += 1
                continue
            cursor_extra: dict[str, Any] = {}
            if callable(incremental_fn):
                try:
                    ident = file_identity(file)
                except OSError as exc:
                    report["errors"].append(f"{file.name}: cannot read head ({exc})")
                    continue
                start_offset, prev_meta = safe_incremental_state(
                    cursor_state, adapter.name, file, identity=ident
                )
                parsed, next_offset, next_meta = incremental_fn(
                    file,
                    start_offset=start_offset,
                    prev_meta=prev_meta,
                    source=source,
                    machine_id=machine_id,
                )
                if next_offset > 0:
                    cursor_extra = {
                        "inode": ident["inode"],
                        "head_sha256": ident["head_sha256"],
                        "byte_offset": next_offset,
                        "meta": next_meta,
                    }
            else:
                parsed = adapter.parse_path(file, source=source, machine_id=machine_id)
            entries, extra_filtered = _filter_stream_noise(
                parsed.entries, source_kind=source_kind, stream=stream, default_role=default_role
            )
            dropped_by_since_days = 0
            if cutoff_dt is not None:
                entries, dropped_by_since_days = _filter_entries_since_days(
                    entries, since_days, now_utc=cutoff_dt + dt.timedelta(days=float(since_days))
                )
            report["files_scanned"] += parsed.files_scanned
            report["ignored_files"] += getattr(parsed, "ignored_files", 0)
            report["filtered_noise"] += int(getattr(parsed, "filtered_noise", 0) or 0) + extra_filtered
            report["parsed"] += len(entries)
            report["errors"].extend(parsed.errors)
            sessions.update(e.session for e in entries if e.session)
            file_parse_errors = len(parsed.errors)
            file_touched: list[Path] = []
            file_write_errors = 0 if dry_run else write_entries_batch(entries, file_touched)
            # Do not advance the cursor when --since-days excluded older entries from this file,
            # so a subsequent unfiltered backfill tick will still ingest the excluded history
            # (writer entry-id deduplication prevents duplicating already-ingested recent entries).
            if (
                not dry_run
                and parsed.files_scanned > 0
                and file_parse_errors == 0
                and file_write_errors == 0
                and dropped_by_since_days == 0
            ):
                if sink == "remote":
                    pending_remote.append((file, signature, cursor_extra))
                else:
                    pending_local.append((file, signature, tuple(file_touched), cursor_extra))

    remote_ok_for_cursor = False
    if sink == "remote" and remote_packets:
        outcome = send_or_queue(
            remote_packets,
            hub_url=cfg["hub_url"] or "",
            machine_id=machine_id or "",
            ingest_token=cfg["ingest_token"],
            outbox_dir=outbox_dir,
            repo_root=repo_root,
        )
        report.update({k: v for k, v in outcome.items() if k != "errors"})
        if outcome.get("errors"):
            report["errors"].extend(str(e) for e in outcome["errors"])
        if outcome.get("fallback_to_outbox"):
            report["queued"] = outcome.get("queued", 0)
        remote_ok_for_cursor = (
            not outcome.get("errors")
            and bool(outcome.get("remote_ok") or outcome.get("fallback_to_outbox"))
        )
    elif sink == "remote":
        # No remote packets to send (for example files with zero entries).
        remote_ok_for_cursor = True

    invalid_touched: set[Path] = set()
    for path in sorted(touched):
        _, errs = validate_file(path)
        if errs:
            report["validated"]["failed"] += 1
            report["errors"].extend(errs)
            invalid_touched.add(path)
        else:
            report["validated"]["passed"] += 1

    if use_cursor and not dry_run and not is_batch_import:
        if callable(snapshot_diff_fn):
            if (
                pending_snapshot_updates
                and snapshot_parse_errors == 0
                and snapshot_write_errors == 0
                and not invalid_touched
                and (sink != "remote" or remote_ok_for_cursor)
            ):
                adapter.save_snapshot_updates(repo_root, pending_snapshot_updates)
        else:
            to_mark: list[tuple[Path, tuple[int, int], dict[str, Any]]] = []
            if sink == "remote":
                if remote_ok_for_cursor:
                    to_mark.extend(pending_remote)
            else:
                for file, signature, file_touched, extra in pending_local:
                    if any(path in invalid_touched for path in file_touched):
                        continue
                    to_mark.append((file, signature, extra))
            if to_mark:
                def _apply_marks(fresh_state: dict[str, Any]) -> dict[str, Any]:
                    for file, signature, extra in to_mark:
                        mark_done(fresh_state, adapter.name, file, signature, **extra)
                    return fresh_state

                update_cursor(repo_root, _apply_marks, fail_on_corrupt=False)

    report["sessions"] = sorted(sessions)
    report["ok"] = not report["errors"]
    if report_json is not None:
        try:
            _save_report_json(Path(report_json), report)
        except OSError as exc:
            raise ValueError(f"cannot write --report-json {report_json}: {exc}") from exc
    return report


def _to_utc_datetime(value: dt.datetime) -> dt.datetime:
    """Convert aware or naive-local datetime (from to_local/parse_timestamp) to UTC."""
    if value.tzinfo is None:
        return value.astimezone().astimezone(dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _utc_or_naive_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _should_skip_interval(
    prev_rec: dict[str, Any],
    now_dt: dt.datetime,
    interval_seconds: float,
) -> bool:
    """Return True only when a previously healthy source is still within its interval."""
    if (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, (int, float))
        or not math.isfinite(interval_seconds)
        or interval_seconds <= 0
        or not prev_rec
    ):
        return False
    prev_status = str(prev_rec.get("status") or "")
    if prev_status in ("error", "missing_source"):
        return False
    if int(prev_rec.get("parse_errors") or 0) > 0:
        return False
    last_ok_raw = prev_rec.get("last_ok_at")
    if not isinstance(last_ok_raw, str) or not last_ok_raw.strip():
        return False
    try:
        last_ok_dt = dt.datetime.fromisoformat(last_ok_raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    elapsed = (_utc_or_naive_utc(now_dt) - _utc_or_naive_utc(last_ok_dt)).total_seconds()
    return 0.0 <= elapsed < float(interval_seconds)


def _safe_source_kind(adapter_name: str, repo_root: Path | None = None) -> str:
    try:
        return adapter_source_kind(get_adapter(adapter_name, repo_root=repo_root))
    except (KeyError, ValueError):
        return DEFAULT_SOURCE_KIND


def _is_virtual_tick_source(
    adapter_name: str, raw_src_text: str, repo_root: Path | None = None
) -> tuple[bool, str]:
    try:
        adapter = get_adapter(adapter_name, repo_root=repo_root)
    except (KeyError, ValueError):
        return False, raw_src_text
    is_virtual_fn = getattr(adapter, "is_virtual_source", None)
    if callable(is_virtual_fn) and is_virtual_fn(raw_src_text):
        canon_fn = getattr(adapter, "canonical_virtual_source", None)
        return True, (canon_fn(raw_src_text) if callable(canon_fn) else raw_src_text)
    return False, raw_src_text


def _parse_optional_str_list(item: dict[str, Any], key: str, index: int) -> tuple[list[str] | None, str | None]:
    raw = item.get(key)
    if raw is None:
        return None, None
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        return None, f"source[{index}]: '{key}' must be an array of strings"
    cleaned = [v.strip() for v in raw if v.strip()]
    return cleaned, None


def _resolve_tick_source(raw: str, repo_root: Path) -> Path:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    return candidate.resolve()


def _empty_source_report(
    adapter_name: str,
    src_path: Path | str,
    sink: str,
    use_cursor: bool,
    *,
    status: str,
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "adapter": adapter_name,
        "src": str(src_path),
        "sink": sink,
        "status": status,
        "cursor": use_cursor,
        "dry_run": False,
        "files_scanned": 0,
        "files_skipped": 0,
        "filtered_noise": 0,
        "parsed": 0,
        "written": 0,
        "duplicates": 0,
        "queued": 0,
        "fallback_to_outbox": False,
        "errors": list(errors or []),
        "warnings": list(warnings or []),
        "validated": {"passed": 0, "failed": 0},
        "sessions": [],
        "ok": not errors,
    }


def _tick_totals(source_reports: list[dict[str, Any]], errors: list[str], warnings: list[str]) -> dict[str, Any]:
    keys = ("files_scanned", "files_skipped", "filtered_noise", "parsed", "written", "duplicates", "queued")
    totals: dict[str, Any] = {
        key: sum(int(r.get(key, 0) or 0) for r in source_reports) for key in keys
    }
    totals["sources"] = len(source_reports)
    totals["errors"] = len(errors)
    totals["errors_count"] = len(errors)
    totals["warnings"] = len(warnings)
    return totals


def _print_tick_report(report: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    fts_suffix = ""
    fts_info = report.get("fts_index")
    if isinstance(fts_info, dict):
        if fts_info.get("ran"):
            fts_suffix = f" fts_indexed={fts_info.get('entries_indexed', 0)}"
        else:
            fts_suffix = f" fts_skipped={fts_info.get('reason', 'skipped')}"
    print(
        f"[tick] status={report['status']} locked={str(report['locked']).lower()} "
        f"sources={len(report['sources'])} files_scanned={report['files_scanned']} "
        f"files_skipped={report['files_skipped']} written={report['written']} "
        f"duplicates={report['duplicates']} errors={report['errors_count']}{fts_suffix} "
        f"elapsed_ms={report['elapsed_ms']}"
    )
    for warning in report.get("warnings", [])[:20]:
        print(f"WARNING: {warning}", file=sys.stderr)
    for err in report.get("errors", [])[:20]:
        print(f"ERROR: {err}", file=sys.stderr)
    if report.get("hint"):
        print(f"HINT: {report['hint']}", file=sys.stderr)


def run_tick(
    *,
    config_path: Path | None = None,
    repo_root: Path | None = None,
    use_cursor: bool = True,
    with_index: bool = False,
    since_days: int | float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run one incremental capture tick over all configured local sources.

    Returns ``(exit_code, report)``. Config-missing/invalid returns exit code 2;
    a held lock returns ``(0, report_with_skipped_locked)``.
    """
    root = repo_root_of(repo_root)
    runtime_dir = load_paths(root)["runtime"]
    cfg_path = config_path if config_path is not None else runtime_dir / "capture_sources.toml"
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    started_mono = time.monotonic()

    def base_report() -> dict[str, Any]:
        return {
            "command": "tick",
            "status": "ok",
            "ok": True,
            "locked": False,
            "config": str(cfg_path),
            "machine_id": None,
            "cursor": use_cursor,
            "use_cursor": use_cursor,
            "since_days": float(since_days) if since_days is not None and not isinstance(since_days, bool) and isinstance(since_days, (int, float)) and math.isfinite(since_days) and since_days > 0 else None,
            "started_at": started_at,
            "elapsed_ms": 0,
            "sources": [],
            "warnings": [],
            "errors": [],
            "errors_count": 0,
            "files_scanned": 0,
            "files_skipped": 0,
            "filtered_noise": 0,
            "parsed": 0,
            "written": 0,
            "duplicates": 0,
            "queued": 0,
            "totals": {
                "files_scanned": 0,
                "files_skipped": 0,
                "filtered_noise": 0,
                "parsed": 0,
                "written": 0,
                "duplicates": 0,
                "queued": 0,
                "sources": 0,
                "errors": 0,
                "errors_count": 0,
                "warnings": 0,
            },
        }

    if since_days is not None:
        if (
            isinstance(since_days, bool)
            or not isinstance(since_days, (int, float))
            or not math.isfinite(since_days)
            or since_days <= 0
        ):
            report = base_report()
            report.update({
                "status": "invalid_args",
                "ok": False,
                "errors": ["--since-days must be a positive finite number"],
                "errors_count": 1,
                "totals": dict(report["totals"], errors=1, errors_count=1),
            })
            return 2, report
    if not cfg_path.is_file():
        discover_cmd = (
            "secondbrain capture discover --write-config"
            if _is_installed_wheel()
            else "python3 -m lever_secondbrain.capture.cli discover --write-config"
        )
        demo_cmd = (
            "secondbrain init --demo"
            if _is_installed_wheel()
            else "python3 -m lever_secondbrain.runtime.init --demo"
        )
        report = base_report()
        report.update({
            "status": "config_missing",
            "ok": False,
            "errors": [f"capture sources config not found: {cfg_path}"],
            "errors_count": 1,
            "hint": (
                f"Run '{discover_cmd}' to detect local agent logs, or try the isolated sandbox with "
                f"'{demo_cmd}' on a machine with zero local history."
            ),
            "totals": dict(report["totals"], errors=1, errors_count=1),
        })
        return 2, report
    try:
        data = load_toml_file(cfg_path)
    except (OSError, ValueError) as exc:
        report = base_report()
        report.update({
            "status": "config_invalid",
            "ok": False,
            "errors": [f"cannot parse capture sources config {cfg_path}: {exc}"],
            "errors_count": 1,
            "totals": dict(report["totals"], errors=1, errors_count=1),
        })
        return 2, report
    if not isinstance(data, dict):
        report = base_report()
        report.update({
            "status": "config_invalid",
            "ok": False,
            "errors": [f"capture sources config must be a TOML table: {cfg_path}"],
            "errors_count": 1,
            "totals": dict(report["totals"], errors=1, errors_count=1),
        })
        return 2, report

    raw_sources = data.get("source", [])
    if isinstance(raw_sources, dict):
        raw_sources = [raw_sources]
    if not isinstance(raw_sources, list):
        report = base_report()
        report.update({
            "status": "config_invalid",
            "ok": False,
            "errors": [f"capture_sources.toml: [[source]] must be an array of tables"],
            "errors_count": 1,
            "totals": dict(report["totals"], errors=1, errors_count=1),
        })
        return 2, report

    machine_raw = data.get("machine_id")
    machine_id = machine_raw.strip() if isinstance(machine_raw, str) and machine_raw.strip() else None

    runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_path = runtime_dir / "capture_tick.lock"
    lock_handle = None
    lock_acquired = False
    try:
        lock_handle = lock_path.open("a+", encoding="utf-8")
        try:
            lock_file(lock_handle, exclusive=True, blocking=False)
            lock_acquired = True
        except LockBusyError:
            report = base_report()
            report.update({"status": "skipped_locked", "locked": True, "machine_id": machine_id})
            report["elapsed_ms"] = int(round((time.monotonic() - started_mono) * 1000))
            return 0, report
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            report = base_report()
            report.update({"status": "skipped_locked", "locked": True, "machine_id": machine_id})
            report["elapsed_ms"] = int(round((time.monotonic() - started_mono) * 1000))
            return 0, report

        source_reports: list[dict[str, Any]] = []
        warnings: list[str] = []
        errors: list[str] = []
        prev_probe = load_capture_sources_status(root).get("sources", {})
        next_probe_sources: dict[str, dict[str, Any]] = {}
        used_probe_keys: set[str] = set()
        probe_alerts: list[dict[str, Any]] = []
        now_dt = dt.datetime.now(dt.timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")

        for index, item in enumerate(raw_sources, start=1):
            if not isinstance(item, dict):
                message = f"source[{index}]: entry must be a TOML table"
                errors.append(message)
                source_reports.append(_empty_source_report(
                    "?", "?", "local", use_cursor, status="invalid_config", errors=[message],
                ))
                continue
            adapter_raw = item.get("adapter")
            src_raw = item.get("src") if item.get("src") is not None else item.get("path")
            adapter_name = adapter_raw.strip() if isinstance(adapter_raw, str) else ""
            raw_src_text = src_raw.strip() if isinstance(src_raw, str) else ""
            sink_raw = item.get("sink", "local")
            sink = sink_raw.strip() if isinstance(sink_raw, str) and sink_raw.strip() else "local"
            label_raw = item.get("source")
            label = label_raw.strip() if isinstance(label_raw, str) and label_raw.strip() else None
            stale_hours_raw = item.get("stale_after_hours")
            stale_after_hours: float | None = None
            if (
                isinstance(stale_hours_raw, (int, float))
                and not isinstance(stale_hours_raw, bool)
                and math.isfinite(stale_hours_raw)
                and stale_hours_raw > 0
            ):
                stale_after_hours = float(stale_hours_raw)
            interval_raw = item.get("interval_seconds", 0)
            if (
                isinstance(interval_raw, bool)
                or not isinstance(interval_raw, (int, float))
                or not math.isfinite(interval_raw)
                or interval_raw < 0
            ):
                message = f"source[{index}]: 'interval_seconds' must be a finite non-negative number"
                errors.append(message)
                source_reports.append(_empty_source_report(
                    adapter_name or "?", raw_src_text or "?", sink, use_cursor,
                    status="invalid_config", errors=[message],
                ))
                continue
            interval_seconds = float(interval_raw)
            stream_raw = item.get("stream")
            stream: str | None = None
            if stream_raw is not None:
                if not isinstance(stream_raw, str) or not stream_raw.strip():
                    message = f"source[{index}]: 'stream' must be a non-empty string"
                    errors.append(message)
                    source_reports.append(_empty_source_report(
                        adapter_name or "?", raw_src_text or "?", sink, use_cursor,
                        status="invalid_config", errors=[message],
                    ))
                    continue
                stream = stream_raw.strip()
            role_raw = item.get("default_role")
            default_role: str | None = None
            if role_raw is not None:
                if not isinstance(role_raw, str) or role_raw.strip() not in VALID_ROLES:
                    message = (
                        f"source[{index}]: 'default_role' must be one of "
                        f"{', '.join(sorted(VALID_ROLES))}"
                    )
                    errors.append(message)
                    source_reports.append(_empty_source_report(
                        adapter_name or "?", raw_src_text or "?", sink, use_cursor,
                        status="invalid_config", errors=[message],
                    ))
                    continue
                default_role = role_raw.strip()
            if not adapter_name or not raw_src_text:
                message = f"source[{index}]: both 'adapter' and 'src' are required"
                errors.append(message)
                source_reports.append(_empty_source_report(
                    adapter_name or "?", raw_src_text or "?", sink, use_cursor,
                    status="invalid_config", errors=[message],
                ))
                continue
            exclude_folders, ex_err = _parse_optional_str_list(item, "exclude_folders", index)
            if ex_err:
                errors.append(ex_err)
                source_reports.append(_empty_source_report(
                    adapter_name, raw_src_text, sink, use_cursor,
                    status="invalid_config", errors=[ex_err],
                ))
                continue
            include_folders, in_err = _parse_optional_str_list(item, "include_folders", index)
            if in_err:
                errors.append(in_err)
                source_reports.append(_empty_source_report(
                    adapter_name, raw_src_text, sink, use_cursor,
                    status="invalid_config", errors=[in_err],
                ))
                continue
            freeze_folders, fr_err = _parse_optional_str_list(item, "freeze_folders", index)
            if fr_err:
                errors.append(fr_err)
                source_reports.append(_empty_source_report(
                    adapter_name, raw_src_text, sink, use_cursor,
                    status="invalid_config", errors=[fr_err],
                ))
                continue
            freeze_stream_raw = item.get("freeze_stream")
            freeze_stream: str | None = None
            if freeze_stream_raw is not None:
                if not isinstance(freeze_stream_raw, str) or not freeze_stream_raw.strip():
                    message = f"source[{index}]: 'freeze_stream' must be a non-empty string"
                    errors.append(message)
                    source_reports.append(_empty_source_report(
                        adapter_name, raw_src_text, sink, use_cursor,
                        status="invalid_config", errors=[message],
                    ))
                    continue
                freeze_stream = freeze_stream_raw.strip()
            since_days_raw = item.get("since_days")
            item_since_days: float | None = None
            if since_days_raw is not None:
                if (
                    isinstance(since_days_raw, bool)
                    or not isinstance(since_days_raw, (int, float))
                    or not math.isfinite(since_days_raw)
                    or since_days_raw <= 0
                ):
                    message = f"source[{index}]: 'since_days' must be a positive finite number"
                    errors.append(message)
                    source_reports.append(_empty_source_report(
                        adapter_name, raw_src_text, sink, use_cursor,
                        status="invalid_config", errors=[message],
                    ))
                    continue
                item_since_days = float(since_days_raw)
            timeout_raw = item.get("osascript_timeout")
            osascript_timeout: float | None = None
            if timeout_raw is not None:
                if (
                    isinstance(timeout_raw, bool)
                    or not isinstance(timeout_raw, (int, float))
                    or not math.isfinite(timeout_raw)
                    or timeout_raw <= 0
                ):
                    message = f"source[{index}]: 'osascript_timeout' must be a positive finite number"
                    errors.append(message)
                    source_reports.append(_empty_source_report(
                        adapter_name, raw_src_text, sink, use_cursor,
                        status="invalid_config", errors=[message],
                    ))
                    continue
                osascript_timeout = float(timeout_raw)

            is_virtual_src, virtual_uri = _is_virtual_tick_source(adapter_name, raw_src_text, repo_root=root)
            if is_virtual_src:
                src_arg: Path | str = virtual_uri
                src_display = virtual_uri
                base_skey = f"{adapter_name}:{label or 'local'}"
                skey = _allocate_probe_key(base_skey, used_probe_keys)
            else:
                src_path = _resolve_tick_source(raw_src_text, root)
                src_arg = src_path
                src_display = str(src_path)
                base_skey = f"{adapter_name}:{label or src_path.name or index}"
                skey = _allocate_probe_key(base_skey, used_probe_keys, src_path=src_path)
            prev_rec = prev_probe.get(skey) if isinstance(prev_probe.get(skey), dict) else {}
            src_kind = _safe_source_kind(adapter_name, repo_root=root)

            if src_kind == "batch_import":
                run_cmd = (
                    "secondbrain capture run"
                    if _is_installed_wheel()
                    else "python3 -m lever_secondbrain.capture.cli run"
                )
                message = (
                    f"source[{index}]: adapter {adapter_name!r} has source_kind='batch_import' "
                    f"and cannot run in scheduled tick; run it explicitly via `{run_cmd}`"
                )
                errors.append(message)
                err_report = _empty_source_report(
                    adapter_name, src_display, sink, use_cursor,
                    status="invalid_config", errors=[message],
                )
                err_report["source_key"] = skey
                err_report["source_kind"] = src_kind
                source_reports.append(err_report)
                continue

            if use_cursor and _should_skip_interval(prev_rec, now_dt, interval_seconds):
                skipped_report = _empty_source_report(
                    adapter_name, src_display, sink, use_cursor,
                    status="skipped_interval",
                )
                skipped_report["source_key"] = skey
                skipped_report["source_kind"] = src_kind
                skipped_report["interval_seconds"] = interval_seconds
                if stream is not None:
                    skipped_report["stream"] = stream
                if default_role is not None:
                    skipped_report["default_role"] = default_role
                source_reports.append(skipped_report)
                prev_alerts = list(prev_rec.get("alerts") or [])
                probe_alerts.extend(prev_alerts)
                next_probe_sources[skey] = {
                    "source_key": skey,
                    "adapter": adapter_name,
                    "source_kind": src_kind,
                    "source_label": label or adapter_name,
                    "src": src_display,
                    "src_exists": bool(prev_rec.get("src_exists", True)),
                    "status": "skipped_interval",
                    "last_run_at": prev_rec.get("last_run_at"),
                    "last_ok_at": prev_rec.get("last_ok_at"),
                    "last_written_at": prev_rec.get("last_written_at"),
                    "files_scanned": 0,
                    "files_skipped": 0,
                    "ignored_files": 0,
                    "filtered_noise": 0,
                    "parsed": 0,
                    "written": 0,
                    "duplicates": 0,
                    "parse_errors": 0,
                    "consecutive_zero_parse": int(prev_rec.get("consecutive_zero_parse") or 0),
                    "stale_after_hours": stale_after_hours,
                    "interval_seconds": interval_seconds,
                    "stream": stream,
                    "default_role": default_role,
                    "alerts": prev_alerts,
                }
                continue

            if not is_virtual_src and not isinstance(src_arg, str) and not src_arg.exists():
                warning = f"source not found for {adapter_name}: {src_display}"
                warnings.append(warning)
                missing_report = _empty_source_report(
                    adapter_name, src_display, sink, use_cursor,
                    status="skipped_missing_source", warnings=[warning],
                )
                missing_report["source_key"] = skey
                source_reports.append(missing_report)
                alert = {
                    "source_key": skey,
                    "adapter": adapter_name,
                    "severity": "error",
                    "code": "missing_source",
                    "message": warning,
                }
                probe_alerts.append(alert)
                next_probe_sources[skey] = {
                    "source_key": skey,
                    "adapter": adapter_name,
                    "source_kind": src_kind,
                    "source_label": label or adapter_name,
                    "src": src_display,
                    "src_exists": False,
                    "status": "missing_source",
                    "last_run_at": now_iso,
                    "last_ok_at": prev_rec.get("last_ok_at"),
                    "last_written_at": prev_rec.get("last_written_at"),
                    "files_scanned": 0,
                    "files_skipped": 0,
                    "ignored_files": 0,
                    "filtered_noise": 0,
                    "parsed": 0,
                    "written": 0,
                    "duplicates": 0,
                    "parse_errors": 0,
                    "consecutive_zero_parse": int(prev_rec.get("consecutive_zero_parse") or 0),
                    "stale_after_hours": stale_after_hours,
                    "interval_seconds": interval_seconds,
                    "stream": stream,
                    "default_role": default_role,
                    "alerts": [alert],
                }
                continue
            try:
                source_report = run_adapter(
                    adapter_name,
                    src_arg,
                    sink=sink,
                    source=label,
                    machine_id=machine_id,
                    repo_root=root,
                    use_cursor=use_cursor,
                    stream=stream,
                    default_role=default_role,
                    exclude_folders=exclude_folders,
                    include_folders=include_folders,
                    since_days=since_days if since_days is not None else item_since_days,
                    osascript_timeout=osascript_timeout,
                    freeze_folders=freeze_folders,
                    freeze_stream=freeze_stream,
                )
            except (KeyError, ValueError) as exc:
                message = f"{adapter_name}: {exc.args[0] if exc.args else exc}"
                errors.append(message)
                err_report = _empty_source_report(
                    adapter_name, src_display, sink, use_cursor,
                    status="error", errors=[message],
                )
                err_report["source_key"] = skey
                source_reports.append(err_report)
                alert = {
                    "source_key": skey,
                    "adapter": adapter_name,
                    "severity": "error",
                    "code": "adapter_error",
                    "message": message,
                }
                probe_alerts.append(alert)
                next_probe_sources[skey] = {
                    "source_key": skey,
                    "adapter": adapter_name,
                    "source_kind": src_kind,
                    "source_label": label or adapter_name,
                    "src": src_display,
                    "src_exists": True,
                    "status": "error",
                    "last_run_at": now_iso,
                    "last_ok_at": prev_rec.get("last_ok_at"),
                    "last_written_at": prev_rec.get("last_written_at"),
                    "files_scanned": 0,
                    "files_skipped": 0,
                    "ignored_files": 0,
                    "filtered_noise": 0,
                    "parsed": 0,
                    "written": 0,
                    "duplicates": 0,
                    "parse_errors": 1,
                    "consecutive_zero_parse": int(prev_rec.get("consecutive_zero_parse") or 0),
                    "stale_after_hours": stale_after_hours,
                    "interval_seconds": interval_seconds,
                    "stream": stream,
                    "default_role": default_role,
                    "alerts": [alert],
                }
                continue
            source_report = dict(source_report)
            source_report["source_key"] = skey
            source_report["src"] = src_display
            source_report["warnings"] = []
            source_report["status"] = "ok" if source_report.get("ok") else "error"
            source_report["interval_seconds"] = interval_seconds
            source_reports.append(source_report)
            if source_report.get("errors"):
                errors.extend(f"{adapter_name}: {err}" for err in source_report["errors"])

            files_scanned = int(source_report.get("files_scanned") or 0)
            ignored_files = int(source_report.get("ignored_files") or 0)
            filtered_noise_n = int(source_report.get("filtered_noise") or 0)
            parsed_n = int(source_report.get("parsed") or 0)
            written_n = int(source_report.get("written") or 0)
            dup_n = int(source_report.get("duplicates") or 0)
            err_n = len(source_report.get("errors") or [])
            effective_scanned = max(0, files_scanned - ignored_files)

            source_kind_eff = str(source_report.get("source_kind") or src_kind)
            prev_zero = int(prev_rec.get("consecutive_zero_parse") or 0)
            if source_kind_eff == "snapshot_diff":
                # Zero diff entries without errors is normal steady state for snapshot_diff sources.
                consec_zero = 0
            elif parsed_n > 0 or dup_n > 0 or filtered_noise_n > 0:
                consec_zero = 0
            elif effective_scanned > 0 and err_n == 0:
                consec_zero = prev_zero + 1
            else:
                consec_zero = prev_zero

            last_written_at = now_iso if written_n > 0 else prev_rec.get("last_written_at")
            last_ok_at = now_iso if err_n == 0 else prev_rec.get("last_ok_at")
            src_alerts: list[dict[str, Any]] = []
            if err_n > 0:
                src_alerts.append({
                    "source_key": skey,
                    "adapter": adapter_name,
                    "severity": "error",
                    "code": "parse_errors",
                    "message": f"{skey}: {err_n} parse/write error(s) on latest tick",
                })
            if consec_zero >= ZERO_PARSE_ALERT_TICKS:
                msg = (
                    f"{skey}: files changed on {consec_zero} consecutive tick(s) with 0 parsed entries "
                    "(possible upstream format change)"
                )
                src_alerts.append({
                    "source_key": skey,
                    "adapter": adapter_name,
                    "severity": "warning",
                    "code": "files_moving_zero_parsed",
                    "message": msg,
                })
                source_report["warnings"].append(msg)
                warnings.append(msg)
            if stale_after_hours is not None and last_written_at and source_kind_eff != "snapshot_diff":
                try:
                    last_dt = dt.datetime.fromisoformat(str(last_written_at).replace("Z", "+00:00"))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=dt.timezone.utc)
                    age_h = (now_dt - last_dt).total_seconds() / 3600.0
                    if age_h > stale_after_hours:
                        msg = (
                            f"{skey}: no new entries written for {age_h:.1f}h "
                            f"(threshold {stale_after_hours:g}h)"
                        )
                        src_alerts.append({
                            "source_key": skey,
                            "adapter": adapter_name,
                            "severity": "warning",
                            "code": "stale_source",
                            "message": msg,
                        })
                        source_report["warnings"].append(msg)
                        warnings.append(msg)
                except ValueError:
                    pass

            probe_alerts.extend(src_alerts)
            next_probe_sources[skey] = {
                "source_key": skey,
                "adapter": adapter_name,
                "source_kind": source_kind_eff,
                "source_label": label or adapter_name,
                "src": src_display,
                "src_exists": True,
                "status": "error" if any(a["severity"] == "error" for a in src_alerts) else (
                    "warning" if src_alerts else "ok"
                ),
                "last_run_at": now_iso,
                "last_ok_at": last_ok_at,
                "last_written_at": last_written_at,
                "files_scanned": files_scanned,
                "files_skipped": int(source_report.get("files_skipped") or 0),
                "ignored_files": ignored_files,
                "filtered_noise": filtered_noise_n,
                "parsed": parsed_n,
                "written": written_n,
                "duplicates": dup_n,
                "parse_errors": err_n,
                "consecutive_zero_parse": consec_zero,
                "stale_after_hours": stale_after_hours,
                "interval_seconds": interval_seconds,
                "stream": stream,
                "default_role": default_role,
                "alerts": src_alerts,
            }

        try:
            _save_capture_sources_status(
                root,
                {
                    "version": 1,
                    "updated_at": now_iso,
                    "sources": next_probe_sources,
                    "alerts": probe_alerts,
                },
            )
        except OSError:
            pass

        totals = _tick_totals(source_reports, errors, warnings)
        fts_index_report: dict[str, Any] | None = None
        if with_index:
            from lever_secondbrain.state import fts as fts_mod

            db_file = fts_mod.db_path(root)
            mem_dir = load_paths(root)["memory"]
            should_index = totals["written"] > 0 or not db_file.is_file()
            if should_index and mem_dir.is_dir():
                try:
                    idx_stats = fts_mod.index_memory(repo_root=root)
                    fts_index_report = {"ran": True, "ok": True, **idx_stats}
                except (fts_mod.StateError, OSError, sqlite3.Error) as exc:
                    msg = f"fts_index: {exc}"
                    errors.append(msg)
                    fts_index_report = {"ran": True, "ok": False, "error": str(exc)}
            elif should_index:
                fts_index_report = {"ran": False, "reason": "memory_dir_missing", "db": str(db_file)}
            else:
                fts_index_report = {"ran": False, "reason": "no_new_writes", "db": str(db_file)}
            totals = _tick_totals(source_reports, errors, warnings)

        report = base_report()
        report.update({
            "status": "ok" if not errors else "error",
            "ok": not errors,
            "locked": False,
            "machine_id": machine_id,
            "sources": source_reports,
            "probe_alerts": probe_alerts,
            "warnings": warnings,
            "errors": errors,
            "errors_count": len(errors),
            "files_scanned": totals["files_scanned"],
            "files_skipped": totals["files_skipped"],
            "filtered_noise": totals["filtered_noise"],
            "parsed": totals["parsed"],
            "written": totals["written"],
            "duplicates": totals["duplicates"],
            "queued": totals["queued"],
            "totals": totals,
        })
        if fts_index_report is not None:
            report["fts_index"] = fts_index_report
        report["elapsed_ms"] = int(round((time.monotonic() - started_mono) * 1000))
        return (0 if not errors else 1), report
    finally:
        if lock_handle is not None:
            if lock_acquired:
                try:
                    unlock_file(lock_handle)
                except OSError:
                    pass
            lock_handle.close()


_ISO_TZ_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)$")


def _parse_entry_timestamp(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value.replace(microsecond=0)
    parsed = to_local(value)
    if parsed is not None:
        return parsed
    if isinstance(value, str) and value.strip():
        try:
            return parse_time(value)
        except ValueError:
            return None
    return None


def append_one(
    *,
    content: str | None = None,
    file_path: Path | None = None,
    stream: str = "note",
    source: str = "manual",
    role: str | None = None,
    time_value: str | dt.datetime | None = None,
    entry_id: str | None = None,
    origin: str | None = None,
    session: str | None = None,
    machine_id: str | None = None,
    dry_run: bool = False,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Tier-1 DIY single-entry append through writer.append_entry + validator."""
    root = repo_root_of(repo_root)
    paths = load_paths(root)

    if file_path is not None:
        fpath = Path(file_path).expanduser()
        if is_protected_path(fpath):
            raise ValueError(f"refusing to read protected path: {fpath}")
        if not fpath.is_file():
            raise ValueError(f"input file not found: {fpath}")
        try:
            body = fpath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"cannot read input file {fpath}: {exc}") from exc
    else:
        body = content or ""

    if not body.strip():
        raise ValueError("content must not be empty")
    if has_stop_marker(body):
        raise ValueError("refusing to append content containing an ai-stop / do-not-read marker")

    stream_slug = sanitize_slug(stream or "note", field="stream")
    source_slug = sanitize_slug(source or "manual", field="source")
    stream_configs = load_stream_configs(paths["memory"], paths["root"])

    if role is not None and role.strip():
        eff_role = role.strip()
        if eff_role not in VALID_ROLES:
            raise ValueError(f"invalid role {role!r}; expected one of {', '.join(sorted(VALID_ROLES))}")
    else:
        eff_role = (
            resolve_stream_default_role(
                stream_slug, paths["memory"], paths["root"], stream_configs=stream_configs
            )
            or "note"
        )

    if isinstance(time_value, dt.datetime):
        ts = time_value.replace(microsecond=0)
    else:
        ts = parse_time(time_value)

    clean_origin = clean_meta_value(origin, "origin") if (origin is not None and str(origin).strip()) else None
    clean_session = clean_meta_value(session, "session") if (session is not None and str(session).strip()) else None
    clean_machine = (
        clean_meta_value(machine_id, "machine_id")
        if (machine_id is not None and str(machine_id).strip())
        else None
    )

    entry = CaptureEntry(
        timestamp=ts,
        source=source_slug,
        role=eff_role,  # type: ignore[arg-type]
        content=body,
        kind=stream_slug,
        entry_id=entry_id,
        origin=clean_origin,
        session=clean_session,
        machine_id=clean_machine,
    )

    if dry_run:
        eid = compute_entry_id(entry, source_slug)
        dest = target_file_path(paths, entry, source_slug)
        rel_file = dest.relative_to(paths["memory"]).as_posix()
        return {
            "command": "append",
            "ok": True,
            "status": "dry_run",
            "dry_run": True,
            "stream": stream_slug,
            "source": source_slug,
            "role": eff_role,
            "entry_id": eid,
            "coordinate": f"{rel_file}#{eid}",
            "path": str(dest),
            "ts": format_entry_ts(ts),
            "validated": {"ok": True, "entries": 0, "errors": []},
        }

    res = append_entry(entry, repo_root=root)
    count, errs = validate_file(res.path)
    return {
        "command": "append",
        "ok": len(errs) == 0,
        "status": res.status,
        "dry_run": False,
        "stream": stream_slug,
        "source": source_slug,
        "role": eff_role,
        "entry_id": res.entry_id,
        "coordinate": res.coordinate,
        "path": str(res.path),
        "ts": format_entry_ts(ts),
        "validated": {"ok": len(errs) == 0, "entries": count, "errors": errs},
    }


def ingest_jsonl(
    *,
    lines: list[str] | None = None,
    file_path: Path | None = None,
    stream: str | None = None,
    default_role: str | None = None,
    source: str | None = None,
    machine_id: str | None = None,
    dry_run: bool = False,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Tier-2 DIY cross-language sb-entry-v1 JSONL batch ingestion."""
    root = repo_root_of(repo_root)
    paths = load_paths(root)
    stream_configs = load_stream_configs(paths["memory"], paths["root"])

    stream_override = sanitize_slug(stream, field="stream") if (stream is not None and stream.strip()) else None
    if default_role is not None and default_role.strip():
        clean_default_role: str | None = default_role.strip()
        if clean_default_role not in VALID_ROLES:
            raise ValueError(
                f"invalid --default-role {default_role!r}; expected one of {', '.join(sorted(VALID_ROLES))}"
            )
    else:
        clean_default_role = None
    default_source = sanitize_slug(source, field="source") if (source is not None and source.strip()) else "jsonl-ingest"
    default_machine = (
        clean_meta_value(machine_id, "machine_id")
        if (machine_id is not None and str(machine_id).strip())
        else None
    )

    if file_path is not None:
        fpath = Path(file_path).expanduser()
        if is_protected_path(fpath):
            raise ValueError(f"refusing to read protected path: {fpath}")
        if not fpath.is_file():
            raise ValueError(f"input file not found: {fpath}")
        try:
            raw_lines = split_jsonl_lines(read_jsonl_text(fpath))
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"cannot read input file {fpath}: {exc}") from exc
    else:
        raw_lines = list(lines or [])

    entries: list[CaptureEntry] = []
    warnings: list[str] = []
    errors: list[str] = []
    lines_read = 0
    skipped_stop_marker = 0

    for lineno, raw_line in enumerate(raw_lines, start=1):
        if not raw_line.strip():
            continue
        lines_read += 1
        try:
            obj = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {lineno}: invalid JSON ({exc.msg})")
            continue
        if not isinstance(obj, dict):
            errors.append(f"line {lineno}: JSON line must be an object")
            continue

        raw_content = obj.get("content")
        if not isinstance(raw_content, str) or not raw_content.strip():
            errors.append(f"line {lineno}: missing or empty 'content'")
            continue
        if has_stop_marker(raw_content):
            skipped_stop_marker += 1
            warnings.append(f"line {lineno}: skipped entry containing ai-stop / do-not-read marker")
            continue

        ts = _parse_entry_timestamp(obj.get("timestamp"))
        if ts is None:
            errors.append(f"line {lineno}: missing or invalid 'timestamp'")
            continue

        raw_kind = stream_override if stream_override is not None else (obj.get("kind") or "note")
        try:
            kind_slug = sanitize_slug(str(raw_kind), field="kind")
        except ValueError as exc:
            errors.append(f"line {lineno}: {exc}")
            continue

        raw_source = obj.get("source") or default_source
        try:
            source_slug = sanitize_slug(str(raw_source), field="source")
        except ValueError as exc:
            errors.append(f"line {lineno}: {exc}")
            continue

        raw_role = obj.get("role")
        if isinstance(raw_role, str) and raw_role.strip():
            eff_role = raw_role.strip()
        elif clean_default_role is not None:
            eff_role = clean_default_role
        else:
            eff_role = (
                resolve_stream_default_role(
                    kind_slug, paths["memory"], paths["root"], stream_configs=stream_configs
                )
                or "note"
            )
        if eff_role not in VALID_ROLES:
            errors.append(f"line {lineno}: invalid role {eff_role!r}")
            continue

        raw_eid = obj.get("entry_id") if obj.get("entry_id") is not None else obj.get("id")
        eid_val = str(raw_eid).strip() if raw_eid is not None and str(raw_eid).strip() else None

        try:
            raw_origin = obj.get("origin")
            origin_val = clean_meta_value(str(raw_origin), "origin") if (raw_origin is not None and str(raw_origin).strip()) else None
            raw_session = obj.get("session")
            session_val = clean_meta_value(str(raw_session), "session") if (raw_session is not None and str(raw_session).strip()) else None
            raw_machine = obj.get("machine_id")
            machine_val = (
                clean_meta_value(str(raw_machine), "machine_id")
                if (raw_machine is not None and str(raw_machine).strip())
                else default_machine
            )
        except ValueError as exc:
            errors.append(f"line {lineno}: {exc}")
            continue

        entries.append(
            CaptureEntry(
                timestamp=ts,
                source=source_slug,
                role=eff_role,  # type: ignore[arg-type]
                content=raw_content,
                kind=kind_slug,
                entry_id=eid_val,
                origin=origin_val,
                session=session_val,
                machine_id=machine_val,
            )
        )

    written = 0
    duplicates = 0
    coordinates: list[str] = []
    touched: set[Path] = set()
    validated = {"passed": 0, "failed": 0}

    if dry_run:
        for entry in entries:
            src_slug = sanitize_slug(entry.source, field="source")
            eid = compute_entry_id(entry, src_slug)
            dest = target_file_path(paths, entry, src_slug)
            rel_file = dest.relative_to(paths["memory"]).as_posix()
            coordinates.append(f"{rel_file}#{eid}")
    elif entries:
        try:
            results = append_entries(entries, repo_root=root)
            for res in results:
                coordinates.append(res.coordinate)
                if res.status == "written":
                    written += 1
                    touched.add(res.path)
                else:
                    duplicates += 1
        except (ValueError, OSError):
            for entry in entries:
                try:
                    res = append_entry(entry, repo_root=root)
                    coordinates.append(res.coordinate)
                    if res.status == "written":
                        written += 1
                        touched.add(res.path)
                    else:
                        duplicates += 1
                except (ValueError, OSError) as exc:
                    errors.append(f"{entry.entry_id or 'entry'}: {exc}")

        for path in sorted(touched):
            _, errs = validate_file(path)
            if errs:
                validated["failed"] += 1
                errors.extend(errs)
            else:
                validated["passed"] += 1

    ok = len(errors) == 0 and validated["failed"] == 0
    return {
        "command": "ingest-jsonl",
        "protocol": "sb-entry-v1",
        "ok": ok,
        "dry_run": dry_run,
        "lines_read": lines_read,
        "parsed": len(entries),
        "written": written,
        "duplicates": duplicates,
        "skipped_stop_marker": skipped_stop_marker,
        "validated": validated,
        "coordinates": coordinates,
        "warnings": warnings,
        "errors": errors,
    }


def check_adapter(
    adapter_name: str,
    sample: Path | str,
    *,
    stream: str | None = None,
    source: str | None = None,
    repo_root: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Verify an adapter against the sb-mem-v2 contract inside a disposable sandbox."""
    from lever_secondbrain.query import reader as query_reader
    from lever_secondbrain.state import fts as fts_mod

    pkg_paths_toml = Path(__file__).resolve().parents[1] / "paths.toml"
    root = repo_root_of(repo_root)
    sample_str = str(sample)

    report: dict[str, Any] = {
        "command": "check-adapter",
        "adapter": adapter_name,
        "source_kind": None,
        "sample": sample_str,
        "ok": False,
        "status": "FAIL",
        "checks": {
            "format_and_validation": {"ok": False, "details": ""},
            "idempotency": {"ok": False, "details": ""},
            "privacy_and_stop_marker": {"ok": False, "details": ""},
            "metadata_and_timestamps": {"ok": False, "details": ""},
        },
        "summary": {
            "written_first_run": 0,
            "written_second_run": 0,
            "validated_files": 0,
            "validated_entries": 0,
        },
        "errors": [],
    }

    with tempfile.TemporaryDirectory(prefix="sb-check-adapter-") as tmp_dir:
        sandbox = Path(tmp_dir).resolve()
        (sandbox / "lever_secondbrain").mkdir(parents=True, exist_ok=True)
        (sandbox / ".runtime").mkdir(parents=True, exist_ok=True)
        paths_toml = (root / "lever_secondbrain" / "paths.toml") if (root / "lever_secondbrain" / "paths.toml").is_file() else pkg_paths_toml
        shutil.copy2(paths_toml, sandbox / "lever_secondbrain" / "paths.toml")

        from lever_secondbrain.runtime.paths import resolve_template_path

        tpl_vault = resolve_template_path(root, "vault")
        if tpl_vault is not None and tpl_vault.is_dir():
            shutil.copytree(tpl_vault, sandbox / "vault")
        else:
            (sandbox / "vault" / "01-memory").mkdir(parents=True, exist_ok=True)

        if adapter_name.startswith(LOCAL_ADAPTER_PREFIX):
            try:
                local_script = resolve_local_adapter_path(adapter_name, repo_root=root)
            except (KeyError, ValueError) as exc:
                report["errors"].append(str(exc))
                report["checks"]["format_and_validation"]["details"] = str(exc)
                return 1, report
            dest_dir = sandbox / ".runtime" / "adapters"
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_script, dest_dir / local_script.name)

        try:
            adapter = get_adapter(adapter_name, repo_root=sandbox)
            source_kind = adapter_source_kind(adapter)
            report["source_kind"] = source_kind
        except (KeyError, ValueError) as exc:
            report["errors"].append(str(exc))
            report["checks"]["format_and_validation"]["details"] = str(exc)
            return 1, report

        # 1. Format & validation check
        try:
            first = run_adapter(
                adapter_name,
                sample,
                sink="local",
                source=source,
                stream=stream,
                repo_root=sandbox,
                use_cursor=True,
            )
        except (KeyError, ValueError, OSError) as exc:
            report["errors"].append(f"first run failed: {exc}")
            report["checks"]["format_and_validation"]["details"] = f"first run failed: {exc}"
            return 1, report

        sandbox_memory = load_paths(sandbox)["memory"]
        val1 = validate_memory_dir(sandbox_memory)
        report["summary"]["written_first_run"] = int(first.get("written", 0))
        report["summary"]["validated_files"] = val1.files_checked
        report["summary"]["validated_entries"] = val1.entries_checked

        fmt_errs: list[str] = []
        if not first.get("ok"):
            fmt_errs.extend(str(e) for e in first.get("errors", []))
        if first.get("written", 0) <= 0:
            fmt_errs.append("sample produced 0 written entries")
        if not val1.ok:
            fmt_errs.extend(val1.errors)
        if val1.files_checked <= 0:
            fmt_errs.append("no sb-mem-v2 markdown files were produced")

        if fmt_errs:
            report["checks"]["format_and_validation"] = {"ok": False, "details": "; ".join(fmt_errs)}
            report["errors"].extend(fmt_errs)
        else:
            report["checks"]["format_and_validation"] = {
                "ok": True,
                "details": f"written={first['written']}, files={val1.files_checked}, entries={val1.entries_checked}",
            }

        # 2. Idempotency check (second run must write 0 duplicates)
        second_use_cursor = source_kind == "snapshot_diff"
        try:
            second = run_adapter(
                adapter_name,
                sample,
                sink="local",
                source=source,
                stream=stream,
                repo_root=sandbox,
                use_cursor=second_use_cursor,
            )
        except (KeyError, ValueError, OSError) as exc:
            second = {"ok": False, "written": -1, "errors": [str(exc)]}

        val2 = validate_memory_dir(sandbox_memory)
        report["summary"]["written_second_run"] = int(second.get("written", 0))
        idem_errs: list[str] = []
        if not second.get("ok"):
            idem_errs.extend(str(e) for e in second.get("errors", []))
        if second.get("written", 0) != 0:
            idem_errs.append(f"second run was not idempotent: written={second.get('written')}")
        if not val2.ok:
            idem_errs.extend(val2.errors)
        if val2.entries_checked != val1.entries_checked:
            idem_errs.append(
                f"entry count changed on rerun ({val1.entries_checked} -> {val2.entries_checked})"
            )

        if idem_errs:
            report["checks"]["idempotency"] = {"ok": False, "details": "; ".join(idem_errs)}
            report["errors"].extend(idem_errs)
        else:
            report["checks"]["idempotency"] = {
                "ok": True,
                "details": f"second_run_written=0, entries_unchanged={val2.entries_checked}",
            }

        # 4. Metadata & timestamp validity check (run on clean sample outputs before privacy probes)
        meta_errs: list[str] = []
        sample_hits: list[Any] = []
        for md in query_reader.iter_memory_files(sandbox_memory):
            raw_text = md.read_text(encoding="utf-8")
            for ln_no, line in enumerate(raw_text.splitlines(), start=1):
                if line.startswith("<!-- "):
                    if not line.endswith(" -->") or line.count("-->") != 1:
                        meta_errs.append(f"{md.name}:{ln_no}: malformed single-line metadata comment")
            sample_hits.extend(query_reader._parse_file(md, sandbox_memory))

        if not sample_hits and val1.entries_checked > 0:
            meta_errs.append("written entries were unreadable by lever_secondbrain.query.reader")
        for hit in sample_hits:
            if not hit.ts or not _ISO_TZ_TS_RE.match(hit.ts):
                meta_errs.append(f"{hit.coordinate}: missing or non-timezone ISO ts ({hit.ts!r})")
            if hit.role not in VALID_ROLES:
                meta_errs.append(f"{hit.coordinate}: invalid role ({hit.role!r})")
            if not hit.entry_id:
                meta_errs.append(f"{hit.coordinate}: empty entry_id")
            fetched = query_reader.get_by_coordinate(hit.coordinate, repo_root=sandbox)
            if fetched is None or fetched.content != hit.content:
                meta_errs.append(f"{hit.coordinate}: coordinate roundtrip mismatch")

        if meta_errs:
            report["checks"]["metadata_and_timestamps"] = {"ok": False, "details": "; ".join(meta_errs[:10])}
            report["errors"].extend(meta_errs[:10])
        else:
            report["checks"]["metadata_and_timestamps"] = {
                "ok": True,
                "details": f"verified {len(sample_hits)} entries (timezone ts, clean metadata, coordinate roundtrip)",
            }

        # 3. Privacy & ai-stop / protected-path isolation check
        priv_errs: list[str] = []
        for md in sorted(sandbox_memory.rglob("*.md")):
            raw_md = md.read_text(encoding="utf-8")
            if has_stop_marker(raw_md):
                priv_errs.append(f"{md.name}: adapter wrote content containing structural ai-stop marker")

        stop_canary = "SB_CHECK_ADAPTER_STOP_CANARY_9911"
        prot_canary = "SB_CHECK_ADAPTER_PROTECTED_CANARY_9922"
        probe_ts = dt.datetime(2026, 12, 28, 12, 0, 0).astimezone()
        append_entry(
            CaptureEntry(
                timestamp=probe_ts,
                source="privacy-probe",
                role="note",
                kind="note",
                content=f"ai-stop: true\n{stop_canary}",
                entry_id="sb-check-stop-probe",
            ),
            repo_root=sandbox,
        )
        protected_dir = sandbox_memory / "\u53d7\u4fdd\u62a4\u8d44\u6599"
        protected_dir.mkdir(parents=True, exist_ok=True)
        (protected_dir / "2026-12-28__probe.md").write_text(
            "---\n"
            "schema: sb-mem-v2\n"
            "date: 2026-12-28\n"
            "source: protected-probe\n"
            "stream: note\n"
            "---\n\n"
            "## [12:01] note · id:sb-check-prot-probe\n"
            f"<!-- ts: {format_entry_ts(probe_ts)} -->\n"
            f"{prot_canary}\n",
            encoding="utf-8",
        )

        reader_hits = [
            hit
            for md in query_reader.iter_memory_files(sandbox_memory)
            for hit in query_reader._parse_file(md, sandbox_memory)
        ]
        if any(stop_canary in h.content for h in reader_hits):
            priv_errs.append("ai-stop canary leaked into query.reader results")
        if any(prot_canary in h.content for h in reader_hits):
            priv_errs.append("protected directory canary leaked into query.reader results")

        fts_mod.index_memory(repo_root=sandbox)
        if fts_mod.search(stop_canary, repo_root=sandbox).get("hits"):
            priv_errs.append("ai-stop canary leaked into FTS5 search results")
        if fts_mod.search(prot_canary, repo_root=sandbox).get("hits"):
            priv_errs.append("protected directory canary leaked into FTS5 search results")

        if priv_errs:
            report["checks"]["privacy_and_stop_marker"] = {"ok": False, "details": "; ".join(priv_errs)}
            report["errors"].extend(priv_errs)
        else:
            report["checks"]["privacy_and_stop_marker"] = {
                "ok": True,
                "details": "0 ai-stop and 0 protected-path leaks in query.reader and FTS5",
            }

    all_ok = all(item["ok"] for item in report["checks"].values())
    report["ok"] = all_ok
    report["status"] = "PASS" if all_ok else "FAIL"
    return (0 if all_ok else 1), report


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio(include_stdin=True)
    parser = argparse.ArgumentParser(description="Unified SecondBrain capture CLI")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list", help="List registered adapters")
    p_list.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_list.add_argument("--include-local", action="store_true", help="Also include .runtime/adapters/*.py")
    p_list.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="Parse a platform export and write it to a sink")
    p_run.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_run.add_argument("adapter")
    p_run.add_argument("--src", type=str, required=True)
    p_run.add_argument("--sink", choices=("local", "outbox", "remote", "live_notes"), default="local")
    p_run.add_argument("--source", default=None, help="Override source label")
    p_run.add_argument("--stream", default=None, help="Override target 01-memory stream key")
    p_run.add_argument("--default-role", dest="default_role", default=None, help="Fallback role when an entry omits one")
    p_run.add_argument("--exclude-folder", dest="exclude_folders", action="append", default=None,
                       help="Folder name to exclude (repeatable, snapshot_diff adapters)")
    p_run.add_argument("--include-folder", dest="include_folders", action="append", default=None,
                       help="Optional folder name whitelist (repeatable, snapshot_diff adapters)")
    p_run.add_argument("--freeze-folder", dest="freeze_folders", action="append", default=None,
                       help="Folder prefix whose live notes auto-freeze into 01-memory (repeatable, --sink live_notes)")
    p_run.add_argument("--freeze-stream", dest="freeze_stream", default=None,
                       help="Target 01-memory stream for auto-frozen live notes (default: writing)")
    p_run.add_argument("--since-days", dest="since_days", type=float, default=None,
                       help="Only include notes modified within the last N days")
    p_run.add_argument("--osascript-timeout", dest="osascript_timeout", type=float, default=None,
                       help="Timeout in seconds for macOS osascript capture (default: 60)")
    p_run.add_argument("--rules", dest="rules_path", type=Path, default=None,
                       help="Optional TOML routing/filtering rules file (batch_import adapters)")
    p_run.add_argument("--media-mount", dest="media_mount", default=None,
                       help="Optional media:// mount name for companion audio pointers (batch_import adapters)")
    p_run.add_argument("--report-json", dest="report_json", type=Path, default=None,
                       help="Optional path to write full JSON preview/import report (mode 0600)")
    p_run.add_argument("--machine", default=None, help="Machine id (required for outbox)")
    p_run.add_argument("--outbox-dir", type=Path, default=None)
    p_run.add_argument("--remote", default=None, help="Hub base URL for --sink remote (default: config hub_url)")
    p_run.add_argument("--ingest-token", default=None, help="Ingest token for --sink remote (default: config)")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--json", action="store_true")
    cursor_group = p_run.add_mutually_exclusive_group()
    cursor_group.add_argument(
        "--use-cursor", dest="use_cursor", action="store_true",
        help="Skip files whose mtime/size signature is unchanged (default)",
    )
    cursor_group.add_argument(
        "--no-cursor", "--full", dest="use_cursor", action="store_false",
        help="Force a full rescan and leave the cursor untouched",
    )
    p_run.set_defaults(use_cursor=True)

    p_tick = sub.add_parser("tick", help="Run incremental capture for all configured local sources")
    p_tick.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_tick.add_argument("--config", type=Path, default=None,
                        help="Path to capture_sources.toml (default: .runtime/capture_sources.toml)")
    p_tick.add_argument("--with-index", dest="with_index", action="store_true",
                        help="Automatically update FTS5 index when new entries are written or index is absent")
    p_tick.add_argument("--since-days", dest="since_days", type=float, default=None,
                        help="Optional cutoff: only ingest files/entries modified within the last N days")
    p_tick.add_argument("--json", action="store_true")
    p_tick.add_argument("--no-cursor", dest="no_cursor", action="store_true",
                        help="Force a full rescan for every configured source")

    p_disc = sub.add_parser(
        "discover",
        help="One-shot discovery wizard for known local capture source locations (never runs in tick)",
    )
    p_disc.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_disc.add_argument("--scan-root", type=Path, default=None, help="Optional extra root directory to check")
    p_disc.add_argument("--write-config", action="store_true", help="Write .runtime/capture_sources.toml if absent")
    p_disc.add_argument("--force", action="store_true", help="Allow overwriting existing .runtime/capture_sources.toml")
    p_disc.add_argument("--machine", default=None, help="Optional machine_id for generated config")
    p_disc.add_argument("--json", action="store_true")

    p_app = sub.add_parser("append", help="Tier-1 DIY: append one entry through the unified sb-mem-v2 socket")
    p_app.add_argument("text", nargs="*", help="Entry text (omit to read from --file or stdin)")
    p_app.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_app.add_argument("--file", dest="file_path", type=Path, default=None, help="Read entry text from a file")
    p_app.add_argument("--stream", default="note", help="Target 01-memory stream key (default: note)")
    p_app.add_argument("--source", default="manual", help="Source label (default: manual)")
    p_app.add_argument("--role", default=None, help="Role (inferred from stream default_role or 'note' when omitted)")
    p_app.add_argument("--time", dest="time_value", default=None, help="HH:MM, YYYY-MM-DD, or ISO datetime (default: now)")
    p_app.add_argument("--id", dest="entry_id", default=None, help="Optional stable entry_id for idempotency")
    p_app.add_argument("--origin", default=None, help="Optional single-line origin pointer/metadata")
    p_app.add_argument("--session", default=None, help="Optional session identifier")
    p_app.add_argument("--machine", dest="machine_id", default=None, help="Optional machine identifier")
    p_app.add_argument("--dry-run", action="store_true", help="Validate and preview without writing")
    p_app.add_argument("--json", action="store_true")

    p_ing = sub.add_parser("ingest-jsonl", help="Tier-2 DIY: batch ingest sb-entry-v1 JSONL from --file or stdin")
    p_ing.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_ing.add_argument("--file", dest="file_path", type=Path, default=None, help="JSONL file path (omit to read stdin)")
    p_ing.add_argument("--stream", default=None, help="Override stream key for all rows (default: row.kind or 'note')")
    p_ing.add_argument("--default-role", dest="default_role", default=None, help="Fallback role when a row omits 'role'")
    p_ing.add_argument("--source", default=None, help="Fallback source when a row omits 'source'")
    p_ing.add_argument("--machine", dest="machine_id", default=None, help="Fallback machine_id when a row omits 'machine_id'")
    p_ing.add_argument("--dry-run", action="store_true", help="Parse and validate without writing")
    p_ing.add_argument("--json", action="store_true")

    p_chk = sub.add_parser(
        "check-adapter",
        help="Validate any built-in or local:<name> adapter against sb-mem-v2 contracts in an isolated sandbox",
    )
    p_chk.add_argument("adapter", help="Adapter name (built-in or local:<slug>)")
    p_chk.add_argument("--sample", type=Path, required=True, help="Sample input file or directory")
    p_chk.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p_chk.add_argument("--stream", default=None, help="Optional stream override for the test run")
    p_chk.add_argument("--source", default=None, help="Optional source override for the test run")
    p_chk.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "list":
        items = list_adapters(repo_root=args.root, include_local=args.include_local)
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
        else:
            for item in items:
                print(f"{item['name']:<14} [{item['source_kind']}] {item['description']}")
        return 0

    if args.cmd == "discover":
        from lever_secondbrain.capture.discover import discover_sources

        rep = discover_sources(
            repo_root=args.root,
            scan_root=args.scan_root,
            write_config=args.write_config,
            force=args.force,
            machine_id=args.machine,
        )
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(f"[discover] found={rep['discovered_count']} config_written={str(rep['config_written']).lower()}")
            for item in rep["discovered"]:
                print(
                    f"  - {item['adapter']}: {item['src']} "
                    f"(files={item['matched_files']}, sample_entries={item['sample_entries']})"
                )
            if rep.get("write_skipped_reason"):
                print(f"NOTE: config not written ({rep['write_skipped_reason']})", file=sys.stderr)
        return 0

    if args.cmd == "tick":
        code, report = run_tick(
            config_path=args.config,
            repo_root=args.root,
            use_cursor=not args.no_cursor,
            with_index=args.with_index,
            since_days=args.since_days,
        )
        if code == 2 and args.json:
            for err in report.get("errors", []):
                print(f"ERROR: {err}", file=sys.stderr)
        _print_tick_report(report, args.json)
        return code

    if args.cmd == "append":
        eff_root = args.root
        if args.file_path is not None and args.text:
            print("ERROR: pass either --file or positional text, not both", file=sys.stderr)
            return 2
        text_content = None if args.file_path is not None else (
            " ".join(args.text) if args.text else sys.stdin.read()
        )
        try:
            rep = append_one(
                content=text_content,
                file_path=args.file_path,
                stream=args.stream,
                source=args.source,
                role=args.role,
                time_value=args.time_value,
                entry_id=args.entry_id,
                origin=args.origin,
                session=args.session,
                machine_id=args.machine_id,
                dry_run=args.dry_run,
                repo_root=eff_root,
            )
        except ValueError as exc:
            if args.json:
                print(json.dumps({"command": "append", "ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            else:
                print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(f"{rep['status']}\t{rep['coordinate']}")
        return 0 if rep["ok"] else 1

    if args.cmd == "ingest-jsonl":
        eff_root = args.root
        try:
            in_lines = None if args.file_path is not None else split_jsonl_lines(read_jsonl_stream(sys.stdin))
        except (OSError, UnicodeDecodeError) as exc:
            err_msg = f"cannot read stdin: {exc}"
            if args.json:
                print(json.dumps({"command": "ingest-jsonl", "ok": False, "error": err_msg}, ensure_ascii=False, indent=2))
            else:
                print(f"ERROR: {err_msg}", file=sys.stderr)
            return 2
        try:
            rep = ingest_jsonl(
                lines=in_lines,
                file_path=args.file_path,
                stream=args.stream,
                default_role=args.default_role,
                source=args.source,
                machine_id=args.machine_id,
                dry_run=args.dry_run,
                repo_root=eff_root,
            )
        except ValueError as exc:
            if args.json:
                print(json.dumps({"command": "ingest-jsonl", "ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            else:
                print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(
                f"[ingest-jsonl{', dry-run' if rep['dry_run'] else ''}] "
                f"lines={rep['lines_read']} parsed={rep['parsed']} written={rep['written']} "
                f"duplicates={rep['duplicates']} skipped_stop_marker={rep['skipped_stop_marker']} "
                f"errors={len(rep['errors'])}"
            )
            for warning in rep.get("warnings", [])[:20]:
                print(f"WARNING: {warning}", file=sys.stderr)
            for err in rep.get("errors", [])[:20]:
                print(f"ERROR: {err}", file=sys.stderr)
        return 0 if rep["ok"] else 1

    if args.cmd == "check-adapter":
        eff_root = args.root
        code, rep = check_adapter(
            args.adapter,
            args.sample,
            stream=args.stream,
            source=args.source,
            repo_root=eff_root,
        )
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(f"[check-adapter] adapter={rep['adapter']} status={rep['status']} source_kind={rep['source_kind']}")
            for check_name, check_res in rep["checks"].items():
                mark = "PASS" if check_res["ok"] else "FAIL"
                print(f"  - {check_name}: {mark} ({check_res['details']})")
            for err in rep.get("errors", [])[:20]:
                print(f"ERROR: {err}", file=sys.stderr)
        return code

    try:
        report = run_adapter(
            args.adapter, args.src, sink=args.sink, source=args.source, machine_id=args.machine,
            outbox_dir=args.outbox_dir, dry_run=args.dry_run, repo_root=args.root,
            hub_url=args.remote, ingest_token=args.ingest_token, use_cursor=args.use_cursor,
            stream=args.stream, default_role=args.default_role,
            exclude_folders=args.exclude_folders, include_folders=args.include_folders,
            since_days=args.since_days, osascript_timeout=args.osascript_timeout,
            rules_path=args.rules_path, media_mount=args.media_mount,
            report_json=args.report_json,
            freeze_folders=args.freeze_folders, freeze_stream=args.freeze_stream,
        )
    except (KeyError, ValueError) as exc:
        print(f"ERROR: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report.get("live_notes") is not None:
        ln = report["live_notes"]
        print(
            f"[{report['adapter']} -> live_notes{', dry-run' if report['dry_run'] else ''}] "
            f"files_scanned={report['files_scanned']} parsed={report['parsed']} "
            f"created={ln['created']} updated={ln['updated']} unchanged={ln['unchanged']} "
            f"archived={ln['archived']} restored={ln['restored']} frozen={ln['frozen']} "
            f"errors={len(report['errors'])}"
        )
        for err in report["errors"][:20]:
            print(f"ERROR: {err}", file=sys.stderr)
    else:
        v = report["validated"]
        print(
            f"[{report['adapter']} -> {report['sink']}{', dry-run' if report['dry_run'] else ''}] "
            f"files_scanned={report['files_scanned']} files_skipped={report['files_skipped']} "
            f"parsed={report['parsed']} written={report['written']} "
            f"duplicates={report['duplicates']} queued={report['queued']} "
            f"validated={v['passed']}/{v['passed'] + v['failed']} errors={len(report['errors'])} "
            f"sessions={len(report['sessions'])}"
            + (f" remote_ok={report.get('remote_ok')} fallback_to_outbox={report['fallback_to_outbox']}"
               if report["sink"] == "remote" else "")
        )
        for err in report["errors"][:20]:
            print(f"ERROR: {err}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
