"""Lightweight incremental file cursor for local capture runs (stdlib only).

Cursor state lives at ``load_paths(repo_root)["runtime"] / "capture_cursor.json"``
(gitignored under ``.runtime/``) and records the last successfully processed
``(mtime_ns, size)`` signature for each ``<adapter>|<resolved absolute path>``.

A file is skipped only when its current signature still matches the stored one.
Entries are advanced only after that file was parsed and written without errors.
The file is written atomically (temp file in the same directory + os.replace).
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any, Callable, Iterator

from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.runtime.filelock import file_lock, lock_file, unlock_file

CURSOR_VERSION = 1
CURSOR_ENCODING_VERSION = 2
CURSOR_FILENAME = "capture_cursor.json"
HEAD_HASH_BYTES = 256
# quota-ok: per-cursor meta field byte ceiling matching GCConfig.cursor_meta_max_bytes
DEFAULT_META_MAX_BYTES = 4096
ZLIB_ENVELOPE_KEY = "__sb_zlib_b64__"
LITERAL_ESCAPE_KEY = "__sb_literal_v1__"
_SHA256_HEX_RE = re.compile(r"[0-9a-fA-F]{64}")


def cursor_lock_path(repo_root: Path | None = None) -> Path:
    return load_paths(repo_root)["cache"] / "locks" / "capture_cursor.lock"


def _validate_max_field_bytes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("cursor max_field_bytes must be a positive integer")
    return int(value)


def _resolve_meta_max_bytes(repo_root: Path | None = None) -> int:
    if repo_root is None:
        return DEFAULT_META_MAX_BYTES
    from lever_secondbrain.runtime.config import hardening_config_path, load_gc_config

    hpath = hardening_config_path(repo_root)
    try:
        return _validate_max_field_bytes(load_gc_config(repo_root).cursor_meta_max_bytes)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        print(
            f"WARNING: cannot read hardening config {hpath} ({exc}); "
            f"falling back to default cursor_meta_max_bytes={DEFAULT_META_MAX_BYTES}",
            file=sys.stderr,
        )
        return DEFAULT_META_MAX_BYTES


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _is_zlib_envelope(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and len(value) == 1
        and isinstance(value.get(ZLIB_ENVELOPE_KEY), str)
    )


def _is_literal_escape(value: Any) -> bool:
    return isinstance(value, dict) and len(value) == 1 and LITERAL_ESCAPE_KEY in value


def _needs_literal_escape(value: Any) -> bool:
    return isinstance(value, dict) and (ZLIB_ENVELOPE_KEY in value or LITERAL_ESCAPE_KEY in value)


def _decode_zlib_envelope(value: Any, *, strict: bool = False) -> tuple[Any, bool]:
    if isinstance(value, dict) and ZLIB_ENVELOPE_KEY in value:
        if len(value) != 1 or not isinstance(value.get(ZLIB_ENVELOPE_KEY), str):
            if strict:
                raise ValueError("corrupt reserved zlib envelope in v2 cursor")
            return value, False
        b64_text = value[ZLIB_ENVELOPE_KEY]
        try:
            compressed = base64.b64decode(b64_text.encode("ascii"), validate=True)
            decomp = zlib.decompressobj()
            raw = decomp.decompress(compressed)
            raw += decomp.flush()
            if not decomp.eof or decomp.unused_data or decomp.unconsumed_tail:
                raise ValueError("incomplete or trailing data in zlib stream")
            return json.loads(raw.decode("utf-8")), True
        except (ValueError, TypeError, zlib.error, UnicodeDecodeError) as exc:
            if strict:
                raise ValueError(f"corrupt reserved zlib envelope in v2 cursor: {exc}") from exc
            return value, False
    return value, False


def _serialized_field_bytes(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _compress_to_envelope(
    value: Any,
    limit: int,
    *,
    field_name: str = "",
    strict: bool = True,
) -> tuple[Any, bool]:
    raw_json = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw_json, level=9)
    envelope = {ZLIB_ENVELOPE_KEY: base64.b64encode(compressed).decode("ascii")}
    if _serialized_field_bytes(envelope) <= limit:
        return envelope, True
    if strict:
        raise ValueError(
            f"cursor meta field {field_name!r} cannot fit losslessly within {limit} bytes"
        )
    return value, False


def _bound_meta_value(
    value: Any,
    max_field_bytes: int,
    *,
    already_encoded: bool = False,
    field_name: str = "",
    strict: bool = True,
) -> tuple[Any, bool]:
    limit = _validate_max_field_bytes(max_field_bytes)
    if already_encoded:
        if isinstance(value, dict) and ZLIB_ENVELOPE_KEY in value:
            if _is_zlib_envelope(value) and _serialized_field_bytes(value) <= limit:
                # Validate envelope integrity even when within limit.
                _decode_zlib_envelope(value, strict=strict)
                return value, False
            restored, decoded = _decode_zlib_envelope(value, strict=strict)
            if decoded and _serialized_field_bytes(restored) <= limit:
                return restored, True
            if strict:
                raise ValueError(
                    f"cursor meta field {field_name!r} cannot fit losslessly within {limit} bytes"
                )
            return value, False
        if _is_literal_escape(value):
            if _serialized_field_bytes(value) <= limit:
                return value, False
            return _compress_to_envelope(value, limit, field_name=field_name, strict=strict)
        if _serialized_field_bytes(value) <= limit:
            return value, False
        return _compress_to_envelope(value, limit, field_name=field_name, strict=strict)

    # In-memory user/adapter value: unambiguously escape reserved envelope keys first.
    to_store = {LITERAL_ESCAPE_KEY: value} if _needs_literal_escape(value) else value
    escaped = to_store is not value
    if _serialized_field_bytes(to_store) <= limit:
        return to_store, escaped
    compressed, did_compress = _compress_to_envelope(
        to_store, limit, field_name=field_name, strict=strict
    )
    if did_compress:
        return compressed, True
    return to_store, escaped


def _migrate_user_sha_meta(meta: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Migrate legacy ``last_user_content`` -> normalized 64-hex ``last_user_sha256``."""
    out: dict[str, Any] = {}
    changed = False
    raw_user = meta.get("last_user_content")
    existing_sha = meta.get("last_user_sha256")
    valid_existing = _is_valid_sha256(existing_sha)

    if "last_user_content" in meta:
        changed = True
    if "last_user_sha256" in meta and not valid_existing:
        changed = True

    if valid_existing:
        norm_sha = existing_sha.lower()
        if norm_sha != existing_sha:
            changed = True
        out["last_user_sha256"] = norm_sha
    elif isinstance(raw_user, str) and raw_user:
        out["last_user_sha256"] = hashlib.sha256(raw_user.encode("utf-8")).hexdigest()
        changed = True

    for key, val in meta.items():
        if key in ("last_user_content", "last_user_sha256"):
            continue
        out[key] = val
    return out, changed


def _compact_meta_with_flag(
    meta: dict[str, Any],
    max_field_bytes: int = DEFAULT_META_MAX_BYTES,
    *,
    already_encoded: bool = False,
    strict: bool = True,
) -> tuple[dict[str, Any], bool]:
    """Compact cursor ``meta`` losslessly via SHA-256 migration and reversible zlib+b64 envelopes."""
    if not isinstance(meta, dict):
        return {}, False
    limit = _validate_max_field_bytes(max_field_bytes)
    migrated, changed = _migrate_user_sha_meta(meta)
    out: dict[str, Any] = {}

    for key, val in migrated.items():
        if key == "last_user_sha256":
            if _serialized_field_bytes(val) > limit:
                if strict:
                    raise ValueError(
                        f"cursor meta field 'last_user_sha256' ({_serialized_field_bytes(val)} bytes) "
                        f"exceeds max_field_bytes={limit}"
                    )
                bounded, field_changed = _bound_meta_value(
                    val,
                    limit,
                    already_encoded=already_encoded,
                    field_name="last_user_sha256",
                    strict=False,
                )
                if field_changed:
                    changed = True
                out[key] = bounded
            else:
                out[key] = val
            continue
        bounded, field_changed = _bound_meta_value(
            val,
            limit,
            already_encoded=already_encoded,
            field_name=str(key),
            strict=strict,
        )
        if field_changed:
            changed = True
        out[key] = bounded

    return out, changed


def _compact_meta(
    meta: dict[str, Any],
    max_field_bytes: int = DEFAULT_META_MAX_BYTES,
) -> dict[str, Any]:
    compacted, _ = _compact_meta_with_flag(meta, max_field_bytes, already_encoded=False)
    return compacted


def _restore_meta_for_load(
    meta: dict[str, Any],
    max_field_bytes: int = DEFAULT_META_MAX_BYTES,
    *,
    encoding_version: int = 1,
) -> dict[str, Any]:
    """Restore lossless zlib envelopes, unwrap literal escapes (when v2+), and migrate user hashes."""
    if not isinstance(meta, dict):
        return {}
    _validate_max_field_bytes(max_field_bytes)
    migrated, _ = _migrate_user_sha_meta(meta)
    if encoding_version < CURSOR_ENCODING_VERSION:
        # Legacy v1 cursor: treat reserved envelope keys strictly as literal user data.
        return migrated
    out: dict[str, Any] = {}
    for key, val in migrated.items():
        if key == "last_user_sha256":
            out[key] = val
            continue
        decoded, _ = _decode_zlib_envelope(val, strict=True)
        if _is_literal_escape(decoded):
            out[key] = decoded[LITERAL_ESCAPE_KEY]
        else:
            out[key] = decoded
    return out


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


def _state_encoding_version(state: Any) -> int:
    if not isinstance(state, dict) or "encoding_version" not in state:
        return 1
    raw = state["encoding_version"]
    if isinstance(raw, bool) or not isinstance(raw, int) or raw not in (1, CURSOR_ENCODING_VERSION):
        raise ValueError(
            f"unsupported capture cursor encoding_version: {raw!r} "
            f"(supported: 1, {CURSOR_ENCODING_VERSION})"
        )
    return raw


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


@contextlib.contextmanager
def _cursor_snapshot_read_lock(repo_root: Path | None = None) -> Iterator[None]:
    """Zero-write snapshot read guard for read-only callers (e.g. 0555 health checks)."""
    lpath = cursor_lock_path(repo_root)
    if not lpath.is_file():
        yield
        return
    try:
        fh = lpath.open("r", encoding="utf-8")
    except OSError:
        yield
        return
    locked = False
    try:
        try:
            lock_file(fh, exclusive=False, blocking=True)
            locked = True
        except OSError:
            pass
        yield
    finally:
        if locked:
            try:
                unlock_file(fh)
            except OSError:
                pass
        fh.close()


def _load_cursor_unlocked(
    repo_root: Path | None = None,
    *,
    max_field_bytes: int | None = None,
    fail_on_corrupt: bool = False,
) -> dict[str, Any]:
    path = default_cursor_path(repo_root)
    limit = (
        _validate_max_field_bytes(max_field_bytes)
        if max_field_bytes is not None
        else _resolve_meta_max_bytes(repo_root)
    )
    if not path.is_file():
        return empty_cursor()
    try:
        raw = path.read_text(encoding="utf-8")
        state = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        if fail_on_corrupt:
            raise ValueError(f"corrupt capture cursor {path}: {exc}") from exc
        print(
            f"WARNING: cannot read capture cursor {path} ({exc}); recovering with an empty cursor",
            file=sys.stderr,
        )
        return empty_cursor()
    if not _valid_state(state):
        if fail_on_corrupt:
            raise ValueError(f"invalid capture cursor shape in {path}")
        print(
            f"WARNING: invalid capture cursor shape in {path}; recovering with an empty cursor",
            file=sys.stderr,
        )
        return empty_cursor()
    # Normalize to a plain, editable state dict while preserving optional offset fields.
    enc_ver = _state_encoding_version(state)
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
            restored = _restore_meta_for_load(meta, limit, encoding_version=enc_ver)
            if restored:
                item["meta"] = restored
        files[key] = item
    return {"version": CURSOR_VERSION, "files": files}


def load_cursor(
    repo_root: Path | None = None,
    *,
    max_field_bytes: int | None = None,
    transactional: bool = False,
) -> dict[str, Any]:
    """Load cursor state; uses required ``file_lock`` when ``transactional=True`` else zero-write snapshot read."""
    if transactional:
        with file_lock(cursor_lock_path(repo_root), exclusive=False):
            return _load_cursor_unlocked(repo_root, max_field_bytes=max_field_bytes)
    with _cursor_snapshot_read_lock(repo_root):
        return _load_cursor_unlocked(repo_root, max_field_bytes=max_field_bytes)


def _compact_files_payload(
    raw_files: Any,
    max_field_bytes: int,
    *,
    already_encoded: bool = False,
    strict: bool = True,
) -> tuple[dict[str, Any], int]:
    limit = _validate_max_field_bytes(max_field_bytes)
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
            compacted_meta, changed = _compact_meta_with_flag(
                meta, limit, already_encoded=already_encoded, strict=strict
            )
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


def _save_cursor_unlocked(
    state: dict[str, Any],
    repo_root: Path | None = None,
    *,
    max_field_bytes: int | None = None,
) -> Path:
    path = default_cursor_path(repo_root)
    limit = (
        _validate_max_field_bytes(max_field_bytes)
        if max_field_bytes is not None
        else _resolve_meta_max_bytes(repo_root)
    )
    raw_files = state.get("files", {}) if isinstance(state, dict) else {}
    compacted_files, _ = _compact_files_payload(raw_files, limit, already_encoded=False, strict=True)
    payload = {
        "version": CURSOR_VERSION,
        "encoding_version": CURSOR_ENCODING_VERSION,
        "files": compacted_files,
    }
    _write_cursor_payload(path, payload)
    return path


def save_cursor(
    state: dict[str, Any],
    repo_root: Path | None = None,
    *,
    max_field_bytes: int | None = None,
) -> Path:
    """Atomically write cursor state as JSON under the cross-process cursor lock."""
    with file_lock(cursor_lock_path(repo_root), exclusive=True):
        return _save_cursor_unlocked(state, repo_root, max_field_bytes=max_field_bytes)


def update_cursor(
    repo_root: Path | None,
    mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    max_field_bytes: int | None = None,
    fail_on_corrupt: bool = True,
) -> dict[str, Any]:
    """Perform a locked read-modify-write cycle on ``capture_cursor.json``."""
    limit = (
        _validate_max_field_bytes(max_field_bytes)
        if max_field_bytes is not None
        else _resolve_meta_max_bytes(repo_root)
    )
    with file_lock(cursor_lock_path(repo_root), exclusive=True):
        state = _load_cursor_unlocked(
            repo_root, max_field_bytes=limit, fail_on_corrupt=fail_on_corrupt
        )
        res = mutator(state)
        next_state = res if isinstance(res, dict) else state
        _save_cursor_unlocked(next_state, repo_root, max_field_bytes=limit)
        return next_state


def _compact_cursor_body(
    repo_root: Path | None,
    *,
    dry_run: bool,
    limit: int,
    fail_on_corrupt: bool = True,
) -> dict[str, Any]:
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
        if fail_on_corrupt:
            raise ValueError(f"corrupt capture cursor {path}: {exc}") from exc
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
        if fail_on_corrupt:
            raise ValueError(f"invalid capture cursor shape in {path}")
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

    enc_ver = _state_encoding_version(state)
    compacted_files, compacted_entries = _compact_files_payload(
        state["files"], limit, already_encoded=(enc_ver >= CURSOR_ENCODING_VERSION), strict=True
    )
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
        "encoding_version": CURSOR_ENCODING_VERSION,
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


def compact_cursor(
    repo_root: Path | None = None,
    *,
    dry_run: bool = False,
    max_field_bytes: int | None = None,
    fail_on_corrupt: bool = True,
) -> dict[str, Any]:
    """Losslessly migrate legacy ``last_user_content`` to SHA-256 and bound oversized cursor ``meta`` fields."""
    limit = (
        _validate_max_field_bytes(max_field_bytes)
        if max_field_bytes is not None
        else _resolve_meta_max_bytes(repo_root)
    )
    if dry_run:
        with _cursor_snapshot_read_lock(repo_root):
            return _compact_cursor_body(
                repo_root, dry_run=True, limit=limit, fail_on_corrupt=fail_on_corrupt
            )
    with file_lock(cursor_lock_path(repo_root), exclusive=True):
        return _compact_cursor_body(
            repo_root, dry_run=False, limit=limit, fail_on_corrupt=fail_on_corrupt
        )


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
    repo_root: Path | None = None,
    max_field_bytes: int | None = None,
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
        if max_field_bytes is not None:
            limit = _validate_max_field_bytes(max_field_bytes)
            _compact_meta_with_flag(meta, limit, already_encoded=False, strict=True)
        elif repo_root is not None:
            limit = _resolve_meta_max_bytes(repo_root)
            _compact_meta_with_flag(meta, limit, already_encoded=False, strict=True)
        # Migrate legacy user text to SHA-256 in memory; defer field-size compression/escaping
        # to save_cursor(..., repo_root=...) when repo_root is omitted so we never shrink against 4096.
        migrated, _ = _migrate_user_sha_meta(meta)
        if migrated:
            rec["meta"] = migrated
    files[cursor_key(adapter, path)] = rec
    return state
