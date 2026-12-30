"""Lightweight incremental file cursor for local capture runs (stdlib only).

Cursor state lives at ``load_paths(repo_root)["runtime"] / "capture_cursor.json"``
(gitignored under ``.runtime/``) and records the last successfully processed
``(mtime_ns, size)`` signature for each ``<adapter>|<resolved absolute path>``.

A file is skipped only when its current signature still matches the stored one.
Entries are advanced only after that file was parsed and written without errors.
The file is written atomically (temp file in the same directory + os.replace).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.writer import load_paths

CURSOR_VERSION = 1
CURSOR_FILENAME = "capture_cursor.json"
HEAD_HASH_BYTES = 256
# quota-ok: per-cursor meta field byte ceiling matching GCConfig.cursor_meta_max_bytes
DEFAULT_META_MAX_BYTES = 4096
_TRUNCATED_SUFFIX = "...[truncated]"


def _resolve_meta_max_bytes(repo_root: Path | None = None) -> int:
    if repo_root is None:
        return DEFAULT_META_MAX_BYTES
    try:
        from lever_secondbrain.runtime.config import load_gc_config

        return max(128, int(load_gc_config(repo_root).cursor_meta_max_bytes))
    except (OSError, ValueError):
        return DEFAULT_META_MAX_BYTES


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix_bytes = _TRUNCATED_SUFFIX.encode("utf-8")
    if max_bytes <= len(suffix_bytes):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    budget = max_bytes - len(suffix_bytes)
    head = encoded[:budget].decode("utf-8", errors="ignore")
    candidate = head + _TRUNCATED_SUFFIX
    while len(candidate.encode("utf-8")) > max_bytes and head:
        head = head[:-1]
        candidate = head + _TRUNCATED_SUFFIX
    return candidate


def _bound_meta_value(value: Any, max_field_bytes: int) -> tuple[Any, bool]:
    if isinstance(value, str):
        if len(value.encode("utf-8")) <= max_field_bytes:
            return value, False
        return _truncate_utf8(value, max_field_bytes), True
    if isinstance(value, (list, dict)):
        raw = json.dumps(value, ensure_ascii=False)
        raw_bytes = raw.encode("utf-8")
        if len(raw_bytes) <= max_field_bytes:
            return value, False
        summary: dict[str, Any] = {
            "_truncated": True,
            "original_bytes": len(raw_bytes),
            "sha256": hashlib.sha256(raw_bytes).hexdigest()[:16],
        }
        if len(json.dumps(summary, ensure_ascii=False).encode("utf-8")) <= max_field_bytes:
            return summary, True
        return _truncate_utf8(raw, max_field_bytes), True
    return value, False


def _compact_meta_with_flag(
    meta: dict[str, Any],
    max_field_bytes: int = DEFAULT_META_MAX_BYTES,
) -> tuple[dict[str, Any], bool]:
    """Compact cursor ``meta`` losslessly: migrate raw ``last_user_content`` to SHA-256 and bound oversized fields."""
    if not isinstance(meta, dict):
        return {}, False
    limit = max(64, int(max_field_bytes))
    out: dict[str, Any] = {}
    changed = False

    if "last_user_content" in meta:
        changed = True
        raw_user = meta.get("last_user_content")
        existing_sha = meta.get("last_user_sha256")
        if (
            isinstance(raw_user, str)
            and raw_user
            and not (isinstance(existing_sha, str) and existing_sha.strip())
        ):
            out["last_user_sha256"] = hashlib.sha256(raw_user.encode("utf-8")).hexdigest()

    for key, val in meta.items():
        if key == "last_user_content":
            continue
        if key == "last_user_sha256":
            if val is None or (isinstance(val, str) and not val.strip()):
                changed = True
                continue
            if "last_user_sha256" not in out:
                bounded, field_changed = _bound_meta_value(str(val).strip(), limit)
                if field_changed or bounded != val:
                    changed = True
                out["last_user_sha256"] = bounded
            continue
        bounded, field_changed = _bound_meta_value(val, limit)
        if field_changed:
            changed = True
        out[key] = bounded

    return out, changed


def _compact_meta(
    meta: dict[str, Any],
    max_field_bytes: int = DEFAULT_META_MAX_BYTES,
) -> dict[str, Any]:
    compacted, _ = _compact_meta_with_flag(meta, max_field_bytes)
    return compacted


def default_cursor_path(repo_root: Path | None = None) -> Path:
    return load_paths(repo_root)["runtime"] / CURSOR_FILENAME


def empty_cursor() -> dict[str, Any]:
    return {"version": CURSOR_VERSION, "files": {}}


def _valid_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    mtime_ns = entry.get("mtime_ns")
    size = entry.get("size")
    last_run_at = entry.get("last_run_at")
    return (
        isinstance(mtime_ns, int)
        and not isinstance(mtime_ns, bool)
        and isinstance(size, int)
        and not isinstance(size, bool)
        and isinstance(last_run_at, str)
    )


def _valid_state(state: Any) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("version") != CURSOR_VERSION:
        return False
    files = state.get("files")
    if not isinstance(files, dict):
        return False
    for key, entry in files.items():
        if not isinstance(key, str) or not _valid_entry(entry):
            return False
    return True


def cursor_key(adapter: str, path: Path) -> str:
    resolved = str(Path(path).expanduser().resolve())
    return f"{adapter}|{resolved}"


def load_cursor(repo_root: Path | None = None) -> dict[str, Any]:
    """Load cursor state; on missing/corrupt input warn and return an empty cursor."""
    path = default_cursor_path(repo_root)
    if not path.is_file():
        return empty_cursor()
    try:
        raw = path.read_text(encoding="utf-8")
        state = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(
            f"WARNING: cannot read capture cursor {path} ({exc}); recovering with an empty cursor",
            file=sys.stderr,
        )
        return empty_cursor()
    if not _valid_state(state):
        print(
            f"WARNING: invalid capture cursor shape in {path}; recovering with an empty cursor",
            file=sys.stderr,
        )
        return empty_cursor()
    # Normalize to a plain, editable state dict while preserving optional offset fields.
    max_field_bytes = _resolve_meta_max_bytes(repo_root)
    files: dict[str, Any] = {}
    for key, entry in state["files"].items():
        item: dict[str, Any] = {
            "mtime_ns": entry["mtime_ns"],
            "size": entry["size"],
            "last_run_at": entry["last_run_at"],
        }
        for opt in ("inode", "byte_offset"):
            val = entry.get(opt)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                item[opt] = val
        head_hash = entry.get("head_sha256")
        if isinstance(head_hash, str) and head_hash:
            item["head_sha256"] = head_hash
        meta = entry.get("meta")
        if isinstance(meta, dict):
            compacted = _compact_meta(meta, max_field_bytes)
            if compacted:
                item["meta"] = compacted
        files[key] = item
    return {"version": CURSOR_VERSION, "files": files}


def _compact_files_payload(
    raw_files: Any,
    max_field_bytes: int,
) -> tuple[dict[str, Any], int]:
    if not isinstance(raw_files, dict):
        return {}, 0
    compacted_files: dict[str, Any] = {}
    compacted_entries = 0
    for key, entry in raw_files.items():
        if not isinstance(entry, dict):
            compacted_files[key] = entry
            continue
        item = dict(entry)
        meta = entry.get("meta")
        if isinstance(meta, dict):
            compacted_meta, changed = _compact_meta_with_flag(meta, max_field_bytes)
            if changed:
                compacted_entries += 1
            if compacted_meta:
                item["meta"] = compacted_meta
            else:
                item.pop("meta", None)
        compacted_files[key] = item
    return compacted_files, compacted_entries


def _write_cursor_payload(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{CURSOR_FILENAME}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def save_cursor(state: dict[str, Any], repo_root: Path | None = None) -> Path:
    """Atomically write cursor state as JSON (temp file in the same dir + os.replace)."""
    path = default_cursor_path(repo_root)
    max_field_bytes = _resolve_meta_max_bytes(repo_root)
    raw_files = state.get("files", {}) if isinstance(state, dict) else {}
    compacted_files, _ = _compact_files_payload(raw_files, max_field_bytes)
    payload = {
        "version": CURSOR_VERSION,
        "files": compacted_files,
    }
    _write_cursor_payload(path, payload)
    return path


def compact_cursor(
    repo_root: Path | None = None,
    *,
    dry_run: bool = False,
    max_field_bytes: int | None = None,
) -> dict[str, Any]:
    """Losslessly migrate legacy ``last_user_content`` to SHA-256 and bound oversized cursor ``meta`` fields."""
    path = default_cursor_path(repo_root)
    if not path.is_file():
        return {
            "exists": False,
            "path": str(path),
            "dry_run": dry_run,
            "changed": False,
            "compacted_entries": 0,
            "before_bytes": 0,
            "after_bytes": 0,
            "saved_bytes": 0,
        }
    try:
        before_bytes = int(path.stat().st_size)
        raw = path.read_text(encoding="utf-8")
        state = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {
            "exists": True,
            "path": str(path),
            "dry_run": dry_run,
            "changed": False,
            "compacted_entries": 0,
            "before_bytes": 0,
            "after_bytes": 0,
            "saved_bytes": 0,
            "error": str(exc),
        }
    if not _valid_state(state):
        return {
            "exists": True,
            "path": str(path),
            "dry_run": dry_run,
            "changed": False,
            "compacted_entries": 0,
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "saved_bytes": 0,
            "error": "invalid cursor shape",
        }

    limit = max(64, int(max_field_bytes)) if max_field_bytes is not None else _resolve_meta_max_bytes(repo_root)
    compacted_files, compacted_entries = _compact_files_payload(state["files"], limit)
    if compacted_entries == 0:
        return {
            "exists": True,
            "path": str(path),
            "dry_run": dry_run,
            "changed": False,
            "compacted_entries": 0,
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "saved_bytes": 0,
        }

    payload = {
        "version": CURSOR_VERSION,
        "files": compacted_files,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    after_bytes = len(serialized.encode("utf-8"))
    if not dry_run:
        _write_cursor_payload(path, payload)
        try:
            after_bytes = int(path.stat().st_size)
        except OSError:
            pass

    return {
        "exists": True,
        "path": str(path),
        "dry_run": dry_run,
        "changed": True,
        "compacted_entries": compacted_entries,
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "saved_bytes": max(0, before_bytes - after_bytes),
    }


def file_signature(path: Path) -> tuple[int, int]:
    """Return ``(mtime_ns, size)`` for a source file."""
    stat = os.stat(path)
    return (int(stat.st_mtime_ns), int(stat.st_size))


def file_head_sha256(path: Path, nbytes: int = HEAD_HASH_BYTES) -> str:
    """Return SHA-256 hex digest of the first ``nbytes`` bytes of ``path``."""
    with path.open("rb") as fh:
        head = fh.read(nbytes)
    return hashlib.sha256(head).hexdigest()


def file_identity(path: Path) -> dict[str, Any]:
    """Return stat signature plus inode and head hash for safe byte-offset seeks."""
    stat = os.stat(path)
    return {
        "mtime_ns": int(stat.st_mtime_ns),
        "size": int(stat.st_size),
        "inode": int(stat.st_ino),
        "head_sha256": file_head_sha256(path),
    }


def safe_incremental_state(
    state: dict[str, Any],
    adapter: str,
    path: Path,
    identity: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return ``(start_offset, prev_meta)`` if safe to resume mid-file, else ``(0, {})``.

    Resumes only when inode matches, current file size >= saved byte_offset > 0, and
    the leading head hash still matches (guarding against rotation or truncation).
    """
    files = state.get("files") if isinstance(state, dict) else None
    if not isinstance(files, dict):
        return 0, {}
    entry = files.get(cursor_key(adapter, path))
    if not isinstance(entry, dict):
        return 0, {}
    saved_offset = entry.get("byte_offset")
    saved_inode = entry.get("inode")
    saved_head = entry.get("head_sha256")
    if (
        not isinstance(saved_offset, int)
        or isinstance(saved_offset, bool)
        or saved_offset <= 0
        or not isinstance(saved_inode, int)
        or isinstance(saved_inode, bool)
        or not isinstance(saved_head, str)
        or not saved_head
    ):
        return 0, {}
    ident = identity
    if ident is None:
        try:
            ident = file_identity(path)
        except OSError:
            return 0, {}
    if (
        ident.get("inode") == saved_inode
        and int(ident.get("size", 0)) >= saved_offset
        and ident.get("head_sha256") == saved_head
    ):
        meta = entry.get("meta")
        return saved_offset, (dict(meta) if isinstance(meta, dict) else {})
    return 0, {}


def is_unchanged(
    state: dict[str, Any],
    adapter: str,
    path: Path,
    signature: tuple[int, int] | None = None,
) -> bool:
    """True when the stored cursor signature matches the file's current signature."""
    files = state.get("files") if isinstance(state, dict) else None
    if not isinstance(files, dict):
        return False
    entry = files.get(cursor_key(adapter, path))
    if not isinstance(entry, dict):
        return False
    sig = signature
    if sig is None:
        try:
            sig = file_signature(path)
        except OSError:
            return False
    return entry.get("mtime_ns") == sig[0] and entry.get("size") == sig[1]


def mark_done(
    state: dict[str, Any],
    adapter: str,
    path: Path,
    signature: tuple[int, int],
    *,
    inode: int | None = None,
    head_sha256: str | None = None,
    byte_offset: int | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a successfully processed file signature in ``state`` (in memory)."""
    if not isinstance(state, dict):
        state = empty_cursor()
    if state.get("version") != CURSOR_VERSION:
        state["version"] = CURSOR_VERSION
    files = state.get("files")
    if not isinstance(files, dict):
        files = {}
        state["files"] = files
    rec: dict[str, Any] = {
        "mtime_ns": int(signature[0]),
        "size": int(signature[1]),
        "last_run_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if inode is not None:
        rec["inode"] = int(inode)
    if head_sha256:
        rec["head_sha256"] = str(head_sha256)
    if byte_offset is not None and byte_offset >= 0:
        rec["byte_offset"] = int(byte_offset)
    if meta:
        compacted = _compact_meta(meta, DEFAULT_META_MAX_BYTES)
        if compacted:
            rec["meta"] = compacted
    files[cursor_key(adapter, path)] = rec
    return state
