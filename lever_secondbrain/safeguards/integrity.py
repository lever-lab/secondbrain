"""Append-only plaintext prefix SHA-256 integrity chain for ``vault/01-memory/``.

Strictly scoped to plain ``.md`` files under ``vault/01-memory/`` (skipping
protected paths and symlinks escaping ``memory_dir``). Never modifies any file
under ``vault/01-memory/``. Never hashes external ``media://`` binaries or
mutable upper-layer spaces (``02-spaces/``, ``live-notes/``).

External runtime artifacts (mode ``0o600``, exclusive lock via
``.runtime/locks/integrity.lock``):
  * ``.runtime/state/memory_integrity.json``: current sealed prefix/full hashes
    and chain tip (``schema_version=1``).
  * ``.runtime/state/integrity_chain.jsonl``: append-only hash-chained audit log
    of ``INIT``, ``CHECKPOINT``, and ``RESEAL`` events.

Pure Python 3.9+ stdlib only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import memory_dir, repo_root_of
from lever_secondbrain.runtime.privacy import is_protected_path

SCHEMA_VERSION = 1
GENESIS_PREV_HASH = "0" * 64
CHUNK_SIZE = 64 * 1024

STATE_REL = Path(".runtime") / "state" / "memory_integrity.json"
CHAIN_REL = Path(".runtime") / "state" / "integrity_chain.jsonl"
LOCK_REL = Path(".runtime") / "locks" / "integrity.lock"

VALID_EVENTS = frozenset({"INIT", "CHECKPOINT", "RESEAL"})


class IntegrityError(RuntimeError):
    """Raised when an integrity operation fails validation or preconditions."""


def state_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / STATE_REL


def chain_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / CHAIN_REL


def lock_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / LOCK_REL


def _now_iso(now: dt.datetime | None = None) -> str:
    cur = now if now is not None else dt.datetime.now().astimezone()
    if cur.tzinfo is None:
        cur = cur.astimezone()
    return cur.isoformat(timespec="seconds")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_snapshot_root(files: dict[str, dict[str, Any]]) -> str:
    """Deterministic SHA-256 over sorted ``(rel_posix, checked_bytes, full_sha256)`` tuples."""
    entries = [
        [rel_posix, int(rec["checked_bytes"]), str(rec["full_sha256"])]
        for rel_posix, rec in sorted(files.items())
    ]
    return hashlib.sha256(_canonical_json(entries).encode("utf-8")).hexdigest()


def compute_chain_hash(record: dict[str, Any]) -> str:
    """Deterministic SHA-256 over chain-linking fields so seq 0..tip is verifiable."""
    payload = {
        "seq": int(record["seq"]),
        "ts": str(record["ts"]),
        "event": str(record["event"]),
        "prev_chain_hash": str(record["prev_chain_hash"]),
        "snapshot_root": str(record["snapshot_root"]),
        "reason": record.get("reason"),
        "resealed": record.get("resealed"),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _atomic_write_text(path, text, mode=mode)


def _append_chain_record(path: Path, record: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, mode)
    try:
        try:
            os.fchmod(fd, mode)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        raise


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _symlink_escapes(path: Path, mdir_resolved: Path) -> bool:
    if not path.is_symlink():
        return False
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return True
    return not _is_within(resolved, mdir_resolved)


def _scan_memory_files(mdir: Path) -> dict[str, Path]:
    """Return ``{rel_posix: path}`` for eligible plain ``.md`` files under ``mdir``."""
    found: dict[str, Path] = {}
    if not mdir.is_dir():
        return found
    try:
        mdir_resolved = mdir.resolve()
    except OSError:
        return found

    for cur_dir, dirnames, filenames in os.walk(mdir, followlinks=False):
        cur_path = Path(cur_dir)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            cand = cur_path / d
            if cand.is_symlink():
                continue
            if is_protected_path(cand, base=mdir):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in sorted(filenames):
            if fn.startswith(".") or not fn.lower().endswith(".md"):
                continue
            fp = cur_path / fn
            if is_protected_path(fp, base=mdir):
                continue
            if fp.is_symlink():
                if _symlink_escapes(fp, mdir_resolved):
                    continue
                try:
                    resolved = fp.resolve(strict=True)
                except OSError:
                    continue
                if not resolved.is_file() or is_protected_path(resolved, base=mdir_resolved):
                    continue
            elif not fp.is_file():
                continue
            rel_posix = fp.relative_to(mdir).as_posix()
            found[rel_posix] = fp
    return found


def _hash_file_full(path: Path) -> tuple[int, str]:
    """Stream-hash an entire file; return ``(byte_size, sha256_hex)``."""
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return total, h.hexdigest()


def _hash_file_prefix_and_full(path: Path, prefix_bytes: int) -> tuple[int, str, str]:
    """Stream-hash the first ``prefix_bytes`` AND the full file in a single pass.

    Returns ``(actual_bytes, prefix_sha256_hex, full_sha256_hex)``.
    Caller should check ``actual_bytes >= prefix_bytes`` before trusting ``prefix_sha256_hex``.
    """
    prefix_h = hashlib.sha256()
    full_h = hashlib.sha256()
    remaining = max(0, int(prefix_bytes))
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            full_h.update(chunk)
            total += len(chunk)
            if remaining > 0:
                if len(chunk) <= remaining:
                    prefix_h.update(chunk)
                    remaining -= len(chunk)
                else:
                    prefix_h.update(chunk[:remaining])
                    remaining = 0
    return total, prefix_h.hexdigest(), full_h.hexdigest()


def _validate_rel_posix(raw_path: str, mdir: Path) -> str:
    """Normalize and validate a POSIX relative path under ``01-memory/``."""
    cleaned = str(raw_path or "").strip().replace("\\", "/")
    if not cleaned:
        raise IntegrityError("reseal path must not be empty")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise IntegrityError(f"reseal path must be relative to 01-memory/: {raw_path!r}")
    parts = [p for p in cleaned.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise IntegrityError(f"invalid path traversal in reseal path: {raw_path!r}")
    if any(p.startswith(".") for p in parts):
        raise IntegrityError(f"hidden path segment is not allowed in reseal path: {raw_path!r}")
    rel = "/".join(parts)
    if not rel.lower().endswith(".md"):
        raise IntegrityError(f"integrity tracks only .md files under 01-memory/: {rel!r}")
    cand = mdir / Path(rel)
    if is_protected_path(cand, base=mdir):
        raise IntegrityError(f"refusing to reseal protected path: {rel!r}")
    return rel


def _load_state_dict(spath: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not spath.is_file():
        return None, "integrity baseline is not initialized"
    try:
        data = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"corrupt memory_integrity.json: {exc}"
    if not isinstance(data, dict):
        return None, "memory_integrity.json root must be a JSON object"
    if data.get("schema_version") != SCHEMA_VERSION:
        return None, f"unsupported memory_integrity.json schema_version: {data.get('schema_version')!r}"
    if not isinstance(data.get("files"), dict):
        return None, "memory_integrity.json missing 'files' object"
    if not isinstance(data.get("chain_seq"), int) or isinstance(data.get("chain_seq"), bool) or data["chain_seq"] < 0:
        return None, "memory_integrity.json invalid 'chain_seq'"
    if not isinstance(data.get("chain_hash"), str) or len(data["chain_hash"]) != 64:
        return None, "memory_integrity.json invalid 'chain_hash'"
    if not isinstance(data.get("snapshot_root"), str) or len(data["snapshot_root"]) != 64:
        return None, "memory_integrity.json invalid 'snapshot_root'"
    for rel, rec in data["files"].items():
        if not isinstance(rel, str) or not isinstance(rec, dict):
            return None, f"invalid file entry in memory_integrity.json: {rel!r}"
        cb = rec.get("checked_bytes")
        if not isinstance(cb, int) or isinstance(cb, bool) or cb < 0:
            return None, f"invalid checked_bytes for {rel!r}"
        if not isinstance(rec.get("prefix_sha256"), str) or len(rec["prefix_sha256"]) != 64:
            return None, f"invalid prefix_sha256 for {rel!r}"
        if not isinstance(rec.get("full_sha256"), str) or len(rec["full_sha256"]) != 64:
            return None, f"invalid full_sha256 for {rel!r}"
    return data, None


def _read_jsonl_lines(path: Path) -> list[str]:
    """Read UTF-8 JSONL lines split strictly on LF/CRLF (preserving U+2028/U+2029/U+0085 and bare CR)."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    if not text:
        return []
    has_trailing_lf = text.endswith("\n")
    if has_trailing_lf:
        text = text[:-1]
    parts = text.split("\n")
    last_idx = len(parts) - 1
    return [
        part[:-1] if part.endswith("\r") and (idx < last_idx or has_trailing_lf) else part
        for idx, part in enumerate(parts)
    ]


def _verify_chain(cpath: Path, state: dict[str, Any]) -> tuple[bool, list[str], int]:
    """Verify ``integrity_chain.jsonl`` from seq 0 to tip and cross-check against ``state``."""
    errors: list[str] = []
    if not cpath.is_file():
        return False, ["integrity_chain.jsonl is missing"], 0

    try:
        raw_lines = _read_jsonl_lines(cpath)
    except (OSError, UnicodeDecodeError) as exc:
        return False, [f"failed to read integrity_chain.jsonl: {exc}"], 0

    lines = [ln for ln in raw_lines if ln.strip()]
    if not lines:
        return False, ["integrity_chain.jsonl is empty"], 0

    prev_hash = GENESIS_PREV_HASH
    last_rec: dict[str, Any] | None = None

    for idx, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except ValueError as exc:
            errors.append(f"chain line {idx + 1}: invalid JSON ({exc})")
            break
        if not isinstance(rec, dict):
            errors.append(f"chain line {idx + 1}: record must be a JSON object")
            break
        seq = rec.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq != idx:
            errors.append(f"chain line {idx + 1}: expected seq={idx}, got {seq!r}")
            break
        event = rec.get("event")
        if event not in VALID_EVENTS:
            errors.append(f"chain seq {idx}: unknown event {event!r}")
            break
        if idx == 0 and event != "INIT":
            errors.append(f"chain seq 0: expected event 'INIT', got {event!r}")
            break
        if rec.get("prev_chain_hash") != prev_hash:
            errors.append(f"chain seq {idx}: prev_chain_hash mismatch")
            break
        if event == "RESEAL":
            if not isinstance(rec.get("reason"), str) or not rec["reason"].strip():
                errors.append(f"chain seq {idx}: RESEAL record missing non-empty reason")
                break
            if not isinstance(rec.get("resealed"), list) or not rec["resealed"]:
                errors.append(f"chain seq {idx}: RESEAL record missing resealed list")
                break
        try:
            expected_hash = compute_chain_hash(rec)
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"chain seq {idx}: cannot compute chain_hash ({exc})")
            break
        if rec.get("chain_hash") != expected_hash:
            errors.append(f"chain seq {idx}: chain_hash mismatch")
            break
        prev_hash = expected_hash
        last_rec = rec

    if not errors and last_rec is not None:
        if last_rec["seq"] != state["chain_seq"]:
            errors.append(
                f"state/chain tip seq mismatch: state={state['chain_seq']}, chain={last_rec['seq']}"
            )
        if last_rec["chain_hash"] != state["chain_hash"]:
            errors.append("state/chain tip chain_hash mismatch")
        if last_rec["snapshot_root"] != state["snapshot_root"]:
            errors.append("state/chain tip snapshot_root mismatch")

    recomputed_root = compute_snapshot_root(state["files"])
    if recomputed_root != state["snapshot_root"]:
        errors.append("memory_integrity.json files do not match stored snapshot_root")

    return (len(errors) == 0), errors, len(lines)


def _check_files(
    mdir: Path,
    tracked_files: dict[str, dict[str, Any]],
    *,
    skip_tracked: set[str] | None = None,
) -> dict[str, Any]:
    """Read-only verification of all tracked files and discovery of untracked ``.md`` files."""
    skip = skip_tracked or set()
    mdir_resolved = mdir.resolve() if mdir.exists() else mdir
    disk_files = _scan_memory_files(mdir)

    unchanged_ok: list[str] = []
    appended_ok: list[dict[str, Any]] = []
    tampered_prefix: list[dict[str, Any]] = []
    truncated: list[dict[str, Any]] = []
    deleted: list[str] = []

    for rel in sorted(tracked_files):
        if rel in skip:
            continue
        rec = tracked_files[rel]
        checked_bytes = int(rec["checked_bytes"])
        expected_prefix = str(rec["prefix_sha256"])
        expected_full = str(rec["full_sha256"])

        parts = rel.split("/")
        if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
            tampered_prefix.append({"path": rel, "reason": "invalid_tracked_path"})
            continue

        fp = mdir / Path(rel)
        if fp.is_symlink() and _symlink_escapes(fp, mdir_resolved):
            tampered_prefix.append({"path": rel, "reason": "symlink_escapes_memory_dir"})
            continue
        if not fp.is_file():
            deleted.append(rel)
            continue

        try:
            st_size = fp.stat().st_size
        except OSError as exc:
            tampered_prefix.append({"path": rel, "reason": f"stat_error: {exc}"})
            continue

        if st_size < checked_bytes:
            truncated.append({
                "path": rel,
                "expected_min_bytes": checked_bytes,
                "actual_bytes": int(st_size),
            })
            continue

        try:
            actual_bytes, actual_prefix, actual_full = _hash_file_prefix_and_full(fp, checked_bytes)
        except OSError as exc:
            tampered_prefix.append({"path": rel, "reason": f"read_error: {exc}"})
            continue

        if actual_bytes < checked_bytes:
            truncated.append({
                "path": rel,
                "expected_min_bytes": checked_bytes,
                "actual_bytes": actual_bytes,
            })
            continue

        if actual_prefix != expected_prefix:
            tampered_prefix.append({
                "path": rel,
                "checked_bytes": checked_bytes,
                "expected_prefix_sha256": expected_prefix,
                "actual_prefix_sha256": actual_prefix,
                "actual_bytes": actual_bytes,
            })
            continue

        if actual_bytes == checked_bytes:
            if actual_full != expected_full:
                tampered_prefix.append({
                    "path": rel,
                    "checked_bytes": checked_bytes,
                    "expected_full_sha256": expected_full,
                    "actual_full_sha256": actual_full,
                    "reason": "full_sha256_mismatch",
                })
                continue
            unchanged_ok.append(rel)
        else:
            appended_ok.append({
                "path": rel,
                "checked_bytes": checked_bytes,
                "actual_bytes": actual_bytes,
                "added_bytes": actual_bytes - checked_bytes,
                "new_full_sha256": actual_full,
            })

    new_files = sorted(rel for rel in disk_files if rel not in tracked_files)
    return {
        "disk_files": disk_files,
        "unchanged_ok": unchanged_ok,
        "appended_ok": appended_ok,
        "new_files": new_files,
        "tampered_prefix": tampered_prefix,
        "truncated": truncated,
        "deleted": deleted,
    }


def init_integrity(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    force: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Create the Genesis (seq 0) integrity baseline for ``vault/01-memory/``."""
    root = repo_root_of(repo_root)
    mdir = memory_dir(root, vault)
    spath = state_path(root)
    cpath = chain_path(root)

    with file_lock(lock_path(root)):
        if (spath.exists() or cpath.exists()) and not force:
            raise IntegrityError(
                "integrity baseline already exists; pass --force to reinitialize Genesis baseline"
            )

        now_iso = _now_iso(now)
        disk_files = _scan_memory_files(mdir)
        files_map: dict[str, dict[str, Any]] = {}
        for rel, fp in sorted(disk_files.items()):
            size, sha = _hash_file_full(fp)
            files_map[rel] = {
                "checked_bytes": size,
                "prefix_sha256": sha,
                "full_sha256": sha,
                "sealed_at": now_iso,
            }

        snap_root = compute_snapshot_root(files_map)
        genesis_rec: dict[str, Any] = {
            "seq": 0,
            "ts": now_iso,
            "event": "INIT",
            "prev_chain_hash": GENESIS_PREV_HASH,
            "snapshot_root": snap_root,
            "summary": {
                "files_tracked": len(files_map),
                "new_files": len(files_map),
                "appended_files": 0,
            },
        }
        genesis_rec["chain_hash"] = compute_chain_hash(genesis_rec)

        state_payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "initialized_at": now_iso,
            "updated_at": now_iso,
            "chain_seq": 0,
            "chain_hash": genesis_rec["chain_hash"],
            "snapshot_root": snap_root,
            "files": files_map,
        }

        chain_line = json.dumps(genesis_rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        _atomic_write_text(cpath, chain_line, mode=0o600)
        _atomic_write_json(spath, state_payload, mode=0o600)

    return {
        "ok": True,
        "initialized": True,
        "event": "INIT",
        "force": force,
        "memory_dir": str(mdir),
        "state_path": str(spath),
        "chain_path": str(cpath),
        "chain_seq": 0,
        "chain_hash": genesis_rec["chain_hash"],
        "snapshot_root": snap_root,
        "files_tracked": len(files_map),
        "initialized_at": now_iso,
    }


def _verify_unlocked(
    root: Path,
    mdir: Path,
    spath: Path,
    cpath: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Path]]:
    if not spath.exists():
        return (
            {
                "ok": False,
                "initialized": False,
                "memory_dir": str(mdir),
                "state_path": str(spath),
                "chain_path": str(cpath),
                "chain_ok": False,
                "chain_errors": [],
                "files_tracked": 0,
                "unchanged_ok": [],
                "appended_ok": [],
                "new_files": [],
                "tampered_prefix": [],
                "truncated": [],
                "deleted": [],
                "error": "integrity baseline is not initialized",
            },
            None,
            {},
        )

    state, load_err = _load_state_dict(spath)
    if state is None:
        return (
            {
                "ok": False,
                "initialized": True,
                "memory_dir": str(mdir),
                "state_path": str(spath),
                "chain_path": str(cpath),
                "chain_ok": False,
                "chain_errors": [load_err or "invalid state file"],
                "files_tracked": 0,
                "unchanged_ok": [],
                "appended_ok": [],
                "new_files": [],
                "tampered_prefix": [],
                "truncated": [],
                "deleted": [],
                "error": load_err,
            },
            None,
            {},
        )

    chain_ok, chain_errors, chain_len = _verify_chain(cpath, state)
    file_res = _check_files(mdir, state["files"])

    clean = (
        chain_ok
        and not file_res["tampered_prefix"]
        and not file_res["truncated"]
        and not file_res["deleted"]
    )
    report: dict[str, Any] = {
        "ok": clean,
        "initialized": True,
        "memory_dir": str(mdir),
        "state_path": str(spath),
        "chain_path": str(cpath),
        "chain_seq": state["chain_seq"],
        "chain_hash": state["chain_hash"],
        "chain_records": chain_len,
        "snapshot_root": state["snapshot_root"],
        "updated_at": state.get("updated_at"),
        "chain_ok": chain_ok,
        "chain_errors": chain_errors,
        "files_tracked": len(state["files"]),
        "unchanged_ok": file_res["unchanged_ok"],
        "appended_ok": file_res["appended_ok"],
        "new_files": file_res["new_files"],
        "tampered_prefix": file_res["tampered_prefix"],
        "truncated": file_res["truncated"],
        "deleted": file_res["deleted"],
        "error": None if clean else "integrity verification failed",
    }
    return report, state, file_res["disk_files"]


def verify_integrity(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    advance: bool = False,
    force_checkpoint: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Verify ``vault/01-memory/`` integrity; optionally advance checkpoint.

    When ``advance=False``, this function is strictly read-only: it creates no
    directories, opens no lock files, and performs zero disk writes.

    When ``advance=True`` (checkpoint mode), it acquires the exclusive lock,
    runs full verification first, fails closed (writes nothing, returns
    ``ok=False``) on any tampering/truncation/deletion/chain error, and only
    seals new/appended files when verification is 100% clean.
    """
    root = repo_root_of(repo_root)
    mdir = memory_dir(root, vault)
    spath = state_path(root)
    cpath = chain_path(root)

    if not advance:
        report, _state, _disk = _verify_unlocked(root, mdir, spath, cpath)
        return report

    if not spath.exists():
        report, _state, _disk = _verify_unlocked(root, mdir, spath, cpath)
        report["advanced"] = False
        return report

    with file_lock(lock_path(root)):
        report, state, disk_files = _verify_unlocked(root, mdir, spath, cpath)
        if not report["ok"] or state is None:
            report["advanced"] = False
            return report

        appended_items = report["appended_ok"]
        new_rel_list = report["new_files"]
        if not appended_items and not new_rel_list and not force_checkpoint:
            report["advanced"] = False
            report["sealed_appended"] = []
            report["sealed_new"] = []
            return report

        now_iso = _now_iso(now)
        new_files_map: dict[str, dict[str, Any]] = {
            rel: dict(rec) for rel, rec in state["files"].items()
        }

        sealed_appended: list[str] = []
        for item in appended_items:
            rel = item["path"]
            new_size = int(item["actual_bytes"])
            new_sha = str(item["new_full_sha256"])
            new_files_map[rel] = {
                "checked_bytes": new_size,
                "prefix_sha256": new_sha,
                "full_sha256": new_sha,
                "sealed_at": now_iso,
            }
            sealed_appended.append(rel)

        sealed_new: list[str] = []
        for rel in new_rel_list:
            fp = disk_files[rel]
            size, sha = _hash_file_full(fp)
            new_files_map[rel] = {
                "checked_bytes": size,
                "prefix_sha256": sha,
                "full_sha256": sha,
                "sealed_at": now_iso,
            }
            sealed_new.append(rel)

        new_seq = int(state["chain_seq"]) + 1
        new_snap_root = compute_snapshot_root(new_files_map)
        cp_rec: dict[str, Any] = {
            "seq": new_seq,
            "ts": now_iso,
            "event": "CHECKPOINT",
            "prev_chain_hash": str(state["chain_hash"]),
            "snapshot_root": new_snap_root,
            "summary": {
                "files_tracked": len(new_files_map),
                "appended_files": len(sealed_appended),
                "new_files": len(sealed_new),
            },
        }
        cp_rec["chain_hash"] = compute_chain_hash(cp_rec)

        new_state: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "initialized_at": state.get("initialized_at") or now_iso,
            "updated_at": now_iso,
            "chain_seq": new_seq,
            "chain_hash": cp_rec["chain_hash"],
            "snapshot_root": new_snap_root,
            "files": new_files_map,
        }

        _append_chain_record(cpath, cp_rec, mode=0o600)
        _atomic_write_json(spath, new_state, mode=0o600)

    report["advanced"] = True
    report["event"] = "CHECKPOINT"
    report["chain_seq"] = new_seq
    report["chain_hash"] = cp_rec["chain_hash"]
    report["chain_records"] = int(report.get("chain_records") or 0) + 1
    report["snapshot_root"] = new_snap_root
    report["updated_at"] = now_iso
    report["files_tracked"] = len(new_files_map)
    report["sealed_appended"] = sealed_appended
    report["sealed_new"] = sealed_new
    return report


def reseal_paths(
    repo_root: Path | None,
    rel_paths: Iterable[str],
    reason: str,
    *,
    vault: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Explicit one-way-door surgery command to reseal named ``01-memory/`` path(s).

    Fails closed if the chain is broken or if any untouched tracked file fails
    prefix verification. Appends a ``RESEAL`` audit record containing ``reason``
    and old/new hashes to ``integrity_chain.jsonl``.
    """
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise IntegrityError("reseal requires a non-empty --reason")

    root = repo_root_of(repo_root)
    mdir = memory_dir(root, vault)
    spath = state_path(root)
    cpath = chain_path(root)

    raw_list = list(rel_paths or [])
    if not raw_list:
        raise IntegrityError("reseal requires at least one --path relative to 01-memory/")

    target_paths = sorted({_validate_rel_posix(p, mdir) for p in raw_list})
    target_set = set(target_paths)

    with file_lock(lock_path(root)):
        state, load_err = _load_state_dict(spath)
        if state is None:
            raise IntegrityError(load_err or "integrity baseline is not initialized")

        chain_ok, chain_errors, _ = _verify_chain(cpath, state)
        if not chain_ok:
            raise IntegrityError("cannot reseal while integrity chain is broken: " + "; ".join(chain_errors))

        untouched = _check_files(mdir, state["files"], skip_tracked=target_set)
        untouched_issues: list[str] = []
        for item in untouched["tampered_prefix"]:
            untouched_issues.append(f"tampered:{item['path']}")
        for item in untouched["truncated"]:
            untouched_issues.append(f"truncated:{item['path']}")
        for rel in untouched["deleted"]:
            untouched_issues.append(f"deleted:{rel}")
        if untouched_issues:
            raise IntegrityError(
                "refusing to reseal because untouched tracked file(s) failed verification: "
                + ", ".join(untouched_issues)
            )

        mdir_resolved = mdir.resolve() if mdir.exists() else mdir
        now_iso = _now_iso(now)
        new_files_map: dict[str, dict[str, Any]] = {
            rel: dict(rec) for rel, rec in state["files"].items()
        }
        resealed_details: list[dict[str, Any]] = []

        for rel in target_paths:
            fp = mdir / Path(rel)
            if fp.is_symlink() and _symlink_escapes(fp, mdir_resolved):
                raise IntegrityError(f"refusing to reseal symlink escaping 01-memory/: {rel}")
            if is_protected_path(fp, base=mdir):
                raise IntegrityError(f"refusing to reseal protected path: {rel}")

            old_rec = state["files"].get(rel)
            if fp.is_file():
                new_size, new_sha = _hash_file_full(fp)
                action = "modified" if old_rec is not None else "added"
                new_files_map[rel] = {
                    "checked_bytes": new_size,
                    "prefix_sha256": new_sha,
                    "full_sha256": new_sha,
                    "sealed_at": now_iso,
                }
                resealed_details.append({
                    "path": rel,
                    "action": action,
                    "old_bytes": int(old_rec["checked_bytes"]) if old_rec is not None else None,
                    "old_sha256": str(old_rec["full_sha256"]) if old_rec is not None else None,
                    "new_bytes": new_size,
                    "new_sha256": new_sha,
                })
            else:
                if old_rec is None:
                    raise IntegrityError(f"reseal path not found on disk and not tracked: {rel}")
                new_files_map.pop(rel, None)
                resealed_details.append({
                    "path": rel,
                    "action": "deleted",
                    "old_bytes": int(old_rec["checked_bytes"]),
                    "old_sha256": str(old_rec["full_sha256"]),
                    "new_bytes": None,
                    "new_sha256": None,
                })

        new_seq = int(state["chain_seq"]) + 1
        new_snap_root = compute_snapshot_root(new_files_map)
        reseal_rec: dict[str, Any] = {
            "seq": new_seq,
            "ts": now_iso,
            "event": "RESEAL",
            "prev_chain_hash": str(state["chain_hash"]),
            "snapshot_root": new_snap_root,
            "reason": clean_reason,
            "resealed": resealed_details,
            "summary": {
                "files_tracked": len(new_files_map),
                "resealed_count": len(resealed_details),
            },
        }
        reseal_rec["chain_hash"] = compute_chain_hash(reseal_rec)

        new_state: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "initialized_at": state.get("initialized_at") or now_iso,
            "updated_at": now_iso,
            "chain_seq": new_seq,
            "chain_hash": reseal_rec["chain_hash"],
            "snapshot_root": new_snap_root,
            "files": new_files_map,
        }

        _append_chain_record(cpath, reseal_rec, mode=0o600)
        _atomic_write_json(spath, new_state, mode=0o600)

    return {
        "ok": True,
        "event": "RESEAL",
        "chain_seq": new_seq,
        "chain_hash": reseal_rec["chain_hash"],
        "snapshot_root": new_snap_root,
        "reason": clean_reason,
        "resealed": resealed_details,
        "files_tracked": len(new_files_map),
        "updated_at": now_iso,
    }


def integrity_status(repo_root: Path | None = None) -> dict[str, Any]:
    """Lightweight strictly read-only status loader for ``backup`` and CLI ``status``."""
    root = repo_root_of(repo_root)
    spath = state_path(root)
    cpath = chain_path(root)
    if not spath.exists():
        return {
            "initialized": False,
            "exists": False,
            "ok": None,
            "chain_exists": cpath.is_file(),
            "state_path": str(spath),
            "chain_path": str(cpath),
        }

    state, load_err = _load_state_dict(spath)
    if state is None:
        return {
            "initialized": True,
            "exists": True,
            "ok": False,
            "chain_exists": cpath.is_file(),
            "error": load_err,
            "state_path": str(spath),
            "chain_path": str(cpath),
        }

    chain_exists = cpath.is_file()
    return {
        "initialized": True,
        "exists": True,
        "ok": chain_exists,
        "chain_exists": chain_exists,
        "schema_version": state["schema_version"],
        "initialized_at": state.get("initialized_at"),
        "updated_at": state.get("updated_at"),
        "chain_seq": state["chain_seq"],
        "chain_hash": state["chain_hash"],
        "snapshot_root": state["snapshot_root"],
        "files_tracked": len(state["files"]),
        "error": None if chain_exists else "integrity_chain.jsonl is missing",
        "state_path": str(spath),
        "chain_path": str(cpath),
    }
