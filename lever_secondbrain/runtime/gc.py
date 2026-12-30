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
import stat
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
from lever_secondbrain.runtime.filelock import (
    file_lock,
    lock_file,
    try_lock_exclusive,
    unlock_file,
)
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
_TEMP_BACKUP_EXTS: tuple[str, ...] = (
    ".age",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.zst",
    ".zst",
    ".zip",
    ".bak",
)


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


def _repo_stop_ancestor(path: Path, repo_root: Path | None) -> Path | None:
    """Return the outermost ancestor of ``path`` resolving to ``repo_root`` (tolerates OS ancestor symlinks like /var)."""
    if repo_root is None:
        return None
    resolved_root = repo_root.resolve(strict=False)
    for anc in reversed((path, *path.parents)):
        try:
            if anc == repo_root or anc.resolve(strict=False) == resolved_root:
                return anc
        except OSError:
            continue
    return None


def _has_symlink_component(path: Path, stop_at: Path | None = None) -> bool:
    """Check ``path`` and parents strictly below ``stop_at`` for symlinks BEFORE calling ``resolve()``."""
    cur = path
    while True:
        if stop_at is not None and cur == stop_at:
            break
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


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

    Fails closed (raises ``GCError``) when ``backup.toml`` exists (including dirs/symlinks/unreadable)
    and is malformed. Only ``FileNotFoundError`` is treated as absent.
    """
    cfg_path = root / ".runtime" / "backup.toml"
    try:
        st = os.lstat(cfg_path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GCError(f"cannot stat backup.toml ({exc}); refusing GC backup operations") from exc
    if stat.S_ISLNK(st.st_mode):
        raise GCError("malformed backup.toml: symlinked backup.toml is forbidden")
    if not stat.S_ISREG(st.st_mode):
        raise GCError("malformed backup.toml: regular file expected")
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
    if _has_symlink_component(path, _repo_stop_ancestor(path, policy.repo_root)):
        return True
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


def _tree_stats_no_follow(
    path: Path,
    *,
    policy: planes.PlanePolicy | None = None,
    formal_backup_dir: Path | None = None,
    require_ephemeral: bool = False,
) -> tuple[int, float, bool]:
    """Return ``(total_bytes, newest_mtime, complete)`` without following symlinks.

    Prunes protected paths and formal backup directories BEFORE descending.
    When ``require_ephemeral=True``, any symlink, protected path, non-ephemeral node,
    or unreadable directory/file marks ``complete=False``.
    """
    try:
        st = path.lstat()
    except OSError:
        return 0, 0.0, False
    if path.is_symlink():
        return 0, float(st.st_mtime), False
    if policy is not None:
        if privacy.is_protected_path(path, policy.vault_dir) or privacy.is_protected_path(path, policy.repo_root):
            return 0, float(st.st_mtime), False
        if formal_backup_dir is not None and _is_under_or_equal(path.resolve(strict=False), formal_backup_dir):
            return 0, float(st.st_mtime), False
        if require_ephemeral:
            try:
                if planes.classify_path(path, policy=policy) != "ephemeral":
                    return 0, float(st.st_mtime), False
            except (planes.PlaneViolationError, ValueError, OSError):
                return 0, float(st.st_mtime), False
    if path.is_file():
        return int(st.st_size), float(st.st_mtime), True

    total = 0
    newest = float(st.st_mtime)
    complete = True
    stack: list[Path] = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    epath = Path(entry.path)
                    try:
                        if entry.is_symlink():
                            if require_ephemeral:
                                complete = False
                            continue
                        if policy is not None:
                            if privacy.is_protected_path(epath, policy.vault_dir) or privacy.is_protected_path(
                                epath, policy.repo_root
                            ):
                                if require_ephemeral:
                                    complete = False
                                continue
                            if formal_backup_dir is not None and _is_under_or_equal(
                                epath.resolve(strict=False), formal_backup_dir
                            ):
                                if require_ephemeral:
                                    complete = False
                                continue
                            if require_ephemeral:
                                try:
                                    if planes.classify_path(epath, policy=policy) != "ephemeral":
                                        complete = False
                                        continue
                                except (planes.PlaneViolationError, ValueError, OSError):
                                    complete = False
                                    continue
                        est = entry.stat(follow_symlinks=False)
                        if float(est.st_mtime) > newest:
                            newest = float(est.st_mtime)
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(epath)
                        elif entry.is_file(follow_symlinks=False):
                            total += int(est.st_size)
                    except OSError:
                        complete = False
                        continue
        except OSError:
            complete = False
            continue
    return total, newest, complete


def _inspect_ephemeral_tree(
    target: Path,
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Pre-flight scan entire target tree BEFORE any unlink/rmdir.

    Rejects the ENTIRE candidate if any node (or parent) is a symlink, protected path,
    non-ephemeral (immutable/curated), overlaps ``formal_backup_dir``, or is unreadable.
    """
    stop = _repo_stop_ancestor(target, policy.repo_root)
    if _has_symlink_component(target, stop):
        return False, "symlink_in_path", {}
    if _is_protected_target(target, policy=policy, formal_backup_dir=formal_backup_dir):
        return False, "protected_or_non_ephemeral", {}
    try:
        root_st = target.lstat()
    except OSError as exc:
        return False, f"unreadable:{exc}", {}

    resolved = target.resolve(strict=False)
    if formal_backup_dir is not None and (
        _is_under_or_equal(resolved, formal_backup_dir)
        or _is_under_or_equal(formal_backup_dir, resolved)
    ):
        return False, "overlaps_formal_backup_dir", {}

    if stat.S_ISREG(root_st.st_mode):
        try:
            with target.open("rb") as fh:
                fh.read(0)
        except OSError as exc:
            return False, f"unreadable:{exc}", {}
        return True, None, {
            "is_dir": False,
            "dev": int(root_st.st_dev),
            "ino": int(root_st.st_ino),
            "mtime_ns": int(root_st.st_mtime_ns),
            "newest_mtime_ns": int(root_st.st_mtime_ns),
            "bytes": int(root_st.st_size),
        }

    if not stat.S_ISDIR(root_st.st_mode):
        return False, "unsupported_file_type", {}

    newest_ns = int(root_st.st_mtime_ns)
    total_bytes = 0
    walk_error: list[str] = []

    def _on_err(exc: OSError) -> None:
        walk_error.append(str(exc))

    for dirpath, dirnames, filenames in os.walk(
        target, topdown=True, followlinks=False, onerror=_on_err
    ):
        if walk_error:
            return False, f"unreadable_dir:{walk_error[0]}", {}
        cur = Path(dirpath)
        for dname in dirnames:
            dp = cur / dname
            if dp.is_symlink():
                return False, f"nested_symlink:{dp}", {}
            if _is_protected_target(dp, policy=policy, formal_backup_dir=formal_backup_dir):
                return False, f"nested_protected_or_non_ephemeral:{dp}", {}
            try:
                dst = dp.lstat()
                if not stat.S_ISDIR(dst.st_mode):
                    return False, f"non_directory_dir_entry:{dp}", {}
                if int(dst.st_mtime_ns) > newest_ns:
                    newest_ns = int(dst.st_mtime_ns)
            except OSError as exc:
                return False, f"unreadable_dir:{exc}", {}
        for fname in filenames:
            fp = cur / fname
            if fp.is_symlink():
                return False, f"nested_symlink:{fp}", {}
            if _is_protected_target(fp, policy=policy, formal_backup_dir=formal_backup_dir):
                return False, f"nested_protected_or_non_ephemeral:{fp}", {}
            try:
                fst = fp.lstat()
                if not stat.S_ISREG(fst.st_mode):
                    return False, f"non_regular_file:{fp}", {}
                with fp.open("rb") as fh:
                    fh.read(0)
                total_bytes += int(fst.st_size)
                if int(fst.st_mtime_ns) > newest_ns:
                    newest_ns = int(fst.st_mtime_ns)
            except OSError as exc:
                return False, f"unreadable_file:{exc}", {}

    if walk_error:
        return False, f"unreadable_dir:{walk_error[0]}", {}

    return True, None, {
        "is_dir": True,
        "dev": int(root_st.st_dev),
        "ino": int(root_st.st_ino),
        "mtime_ns": int(root_st.st_mtime_ns),
        "newest_mtime_ns": newest_ns,
        "bytes": total_bytes,
    }


def log_lock_path(path: Path) -> Path:
    target = Path(path)
    return target.with_name(f".{target.name}.rotate.lock")


def _infer_repo_root_for_path(target: Path) -> Path | None:
    resolved = target.resolve(strict=False)
    for parent in (resolved.parent, *resolved.parents):
        if (parent / ".runtime").is_dir() or (parent / "lever_secondbrain" / "paths.toml").is_file():
            return parent
    return None


def _resolve_log_protection_context(
    target: Path,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    policy: planes.PlanePolicy | None = None,
    formal_backup_dir: Path | None = None,
) -> tuple[planes.PlanePolicy | None, Path | None]:
    pol = policy
    inferred_root = repo_root_of(repo_root) if repo_root is not None else _infer_repo_root_for_path(target)
    if pol is None and inferred_root is not None:
        pol = planes.resolve_planes(inferred_root, vault)
    fb = formal_backup_dir
    if fb is None:
        if pol is not None:
            fb = _resolve_formal_backup_dir(pol.repo_root)
        elif inferred_root is not None:
            fb = _resolve_formal_backup_dir(inferred_root)
    return pol, fb


def _assert_ephemeral_log_path(
    cand: Path,
    *,
    policy: planes.PlanePolicy | None,
    formal_backup_dir: Path | None,
) -> None:
    stop = _repo_stop_ancestor(cand, policy.repo_root) if policy is not None else None
    if _has_symlink_component(cand, stop):
        raise GCError(f"refusing to rotate symlink log path: {cand}")
    if formal_backup_dir is not None and _is_under_or_equal(
        cand.resolve(strict=False), formal_backup_dir
    ):
        raise planes.PlaneViolationError(
            f"refusing to rotate log path inside formal backup dir: {cand}"
        )
    if policy is None:
        raise planes.PlaneViolationError(
            f"refusing log operation without established ephemeral plane policy: {cand}"
        )
    if privacy.is_protected_path(cand, policy.vault_dir) or privacy.is_protected_path(
        cand, policy.repo_root
    ):
        raise planes.PlaneViolationError(f"refusing to rotate protected log path: {cand}")
    planes.assert_not_immutable(cand, action="rotate log", policy=policy)
    if planes.classify_path(cand, policy=policy) != "ephemeral":
        raise planes.PlaneViolationError(
            f"refusing to rotate non-ephemeral log path: {cand}"
        )


def _assert_regular_log_participant(
    cand: Path,
    *,
    policy: planes.PlanePolicy | None,
    formal_backup_dir: Path | None,
) -> None:
    _assert_ephemeral_log_path(cand, policy=policy, formal_backup_dir=formal_backup_dir)
    if cand.exists() or cand.is_symlink():
        try:
            st = cand.lstat()
        except OSError as exc:
            raise GCError(f"cannot stat log participant {cand}: {exc}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise GCError(f"refusing to rotate non-regular log participant: {cand}")


def _excess_log_generations(target: Path, keep: int) -> list[Path]:
    prefix = target.name + "."
    out: list[Path] = []
    try:
        for sibling in sorted(target.parent.iterdir()):
            if not sibling.name.startswith(prefix):
                continue
            tail = sibling.name[len(prefix) :]
            if tail.isdigit() and int(tail) > keep:
                out.append(sibling)
    except OSError:
        pass
    return out


def _open_regular_lock_file(lock_path: Path, *, stop: Path | None) -> Any:
    if _has_symlink_component(lock_path, stop):
        raise GCError(f"refusing symlink log lock path: {lock_path}")
    try:
        st = os.lstat(lock_path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise GCError(f"refusing non-regular log lock path: {lock_path}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    return lock_path.open("a+", encoding="utf-8")


def _reconcile_log_recovery_artifacts(
    target: Path,
    *,
    stage: Path,
    keep_bak: Path,
    keep: int,
) -> None:
    """Reconcile any pre-existing ``.rotating`` / ``.bak`` recovery files under lock."""
    first = target.with_name(f"{target.name}.1")
    top_dst = target.with_name(f"{target.name}.{keep}")

    def _restore_shifted_gap() -> None:
        for idx in range(2, keep):
            cur_slot = target.with_name(f"{target.name}.{idx}")
            nxt_slot = target.with_name(f"{target.name}.{idx + 1}")
            if not cur_slot.exists() and nxt_slot.exists():
                os.replace(nxt_slot, cur_slot)
        if not top_dst.exists() and keep_bak.exists():
            os.replace(keep_bak, top_dst)
        elif keep_bak.exists():
            keep_bak.unlink()

    if stage.exists():
        if not first.exists():
            os.replace(stage, first)
            if keep_bak.exists():
                keep_bak.unlink()
        elif keep_bak.exists():
            _restore_shifted_gap()
            if not target.exists():
                os.replace(stage, target)
            else:
                raise GCError(
                    f"ambiguous pre-existing rotation artifact {stage} alongside {target} and {first}"
                )
        elif not target.exists():
            os.replace(stage, target)
        else:
            raise GCError(
                f"ambiguous pre-existing rotation artifact {stage} alongside {target} and {first}"
            )
    elif keep_bak.exists():
        _restore_shifted_gap()


def _rotate_log_file_unlocked(
    target: Path,
    *,
    max_bytes: int,
    keep: int,
    policy: planes.PlanePolicy | None,
    formal_backup_dir: Path | None,
) -> bool:
    """Recoverable multi-generation rotation (must be called under ``log_lock_path``)."""
    stage = target.with_name(f".{target.name}.rotating")
    keep_bak = target.with_name(f".{target.name}.{keep}.bak")
    excess = _excess_log_generations(target, keep)

    paths_to_verify: list[Path] = [target, stage, keep_bak, *excess]
    for gen in range(1, keep + 1):
        paths_to_verify.append(target.with_name(f"{target.name}.{gen}"))
    for cand in paths_to_verify:
        _assert_regular_log_participant(cand, policy=policy, formal_backup_dir=formal_backup_dir)

    _reconcile_log_recovery_artifacts(target, stage=stage, keep_bak=keep_bak, keep=keep)

    if not target.is_file():
        return False
    if target.stat().st_size < max_bytes:
        return False

    # Step 1: Detach active log to staging path BEFORE touching .1..keep.
    # If this fails (e.g. PermissionError / WinError 32), .1..keep remain 100% intact.
    os.replace(target, stage)

    moved: list[tuple[Path, Path]] = []
    bak_created = False
    try:
        top_dst = target.with_name(f"{target.name}.{keep}")
        if top_dst.exists():
            os.replace(top_dst, keep_bak)
            bak_created = True

        for gen in range(keep, 1, -1):
            src = target.with_name(f"{target.name}.{gen - 1}")
            dst = target.with_name(f"{target.name}.{gen}")
            if src.exists():
                os.replace(src, dst)
                moved.append((dst, src))

        first = target.with_name(f"{target.name}.1")
        os.replace(stage, first)
    except BaseException as exc:
        rollback_errors: list[str] = []
        for dst, src in reversed(moved):
            try:
                if dst.exists() and not src.exists():
                    os.replace(dst, src)
            except OSError as rb_exc:
                rollback_errors.append(f"{dst.name}->{src.name}: {rb_exc}")
        if bak_created:
            try:
                top_dst = target.with_name(f"{target.name}.{keep}")
                if keep_bak.exists() and not top_dst.exists():
                    os.replace(keep_bak, top_dst)
            except OSError as rb_exc:
                rollback_errors.append(f"{keep_bak.name}->{target.name}.{keep}: {rb_exc}")
        try:
            if stage.exists() and not target.exists():
                os.replace(stage, target)
        except OSError as rb_exc:
            rollback_errors.append(f"{stage.name}->{target.name}: {rb_exc}")
        if rollback_errors:
            raise GCError(
                f"log rotation failed ({exc}) and rollback was incomplete: {'; '.join(rollback_errors)}"
            ) from exc
        raise

    if bak_created and keep_bak.exists():
        try:
            keep_bak.unlink()
        except OSError:
            pass
    for old_gen in excess:
        try:
            if old_gen.is_file() and not old_gen.is_symlink():
                old_gen.unlink()
        except OSError:
            pass
    return True


def rotate_log_file(
    path: Path,
    *,
    max_bytes: int,
    keep: int,
    repo_root: Path | None = None,
    vault: Path | None = None,
    policy: planes.PlanePolicy | None = None,
    formal_backup_dir: Path | None = None,
    blocking: bool = False,
) -> bool:
    """Recoverable, plane-checked multi-generation log rotation (``.1`` .. ``.<keep>``)."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if keep < 1:
        raise ValueError("keep must be >= 1")
    target = Path(path)

    pol, fb = _resolve_log_protection_context(
        target,
        repo_root=repo_root,
        vault=vault,
        policy=policy,
        formal_backup_dir=formal_backup_dir,
    )
    stage = target.with_name(f".{target.name}.rotating")
    keep_bak = target.with_name(f".{target.name}.{keep}.bak")
    for cand in [target, stage, keep_bak, *_excess_log_generations(target, keep)]:
        _assert_regular_log_participant(cand, policy=pol, formal_backup_dir=fb)
    for gen in range(1, keep + 1):
        _assert_regular_log_participant(
            target.with_name(f"{target.name}.{gen}"), policy=pol, formal_backup_dir=fb
        )

    if not target.is_file() and not stage.exists() and not keep_bak.exists():
        return False
    if target.is_file() and not stage.exists() and not keep_bak.exists():
        try:
            if target.stat().st_size < max_bytes:
                return False
        except OSError:
            return False

    lock_path = log_lock_path(target)
    stop = _repo_stop_ancestor(lock_path, pol.repo_root) if pol is not None else None
    fh = _open_regular_lock_file(lock_path, stop=stop)
    locked = False
    try:
        if blocking:
            lock_file(fh, exclusive=True, blocking=True)
            locked = True
        else:
            if not try_lock_exclusive(fh):
                return False
            locked = True
        return _rotate_log_file_unlocked(
            target,
            max_bytes=max_bytes,
            keep=keep,
            policy=pol,
            formal_backup_dir=fb,
        )
    finally:
        if locked:
            try:
                unlock_file(fh)
            except OSError:
                pass
        fh.close()


def _write_append_bytes(target: Path, payload: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    fd = os.open(str(target), flags, 0o644)
    try:
        view = memoryview(payload)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
    finally:
        os.close(fd)


def append_log_with_rotation(
    path: Path,
    payload: bytes,
    *,
    repo_root: Path | None = None,
) -> bool:
    """Append ``payload`` to ``path`` while coordinating best-effort, non-blocking rotation."""
    target = Path(path)

    pol: planes.PlanePolicy | None = None
    fb: Path | None = None
    corrupt_hardening = False
    try:
        pol, fb = _resolve_log_protection_context(target, repo_root=repo_root)
    except ValueError:
        corrupt_hardening = True

    if not corrupt_hardening:
        _assert_regular_log_participant(target, policy=pol, formal_backup_dir=fb)
    else:
        if repo_root is None:
            raise planes.PlaneViolationError(
                f"refusing log operation without established ephemeral plane policy: {target}"
            )
        root_p = repo_root_of(Path(repo_root))
        fb = _resolve_formal_backup_dir(root_p)
        if _has_symlink_component(target, _repo_stop_ancestor(target, root_p)):
            raise GCError(f"refusing to rotate symlink log path: {target}")
        if fb is not None and _is_under_or_equal(target.resolve(strict=False), fb):
            raise planes.PlaneViolationError(
                f"refusing to rotate log path inside formal backup dir: {target}"
            )
        if privacy.is_protected_path(target, root_p) or privacy.is_protected_path(target):
            raise planes.PlaneViolationError(f"refusing protected log path: {target}")
        logs_dir = load_paths(root_p)["logs"].resolve(strict=False)
        if not _is_under_or_equal(target.resolve(strict=False), logs_dir):
            raise planes.PlaneViolationError(
                f"refusing log write outside logs dir under malformed config: {target}"
            )

    defaults = GCConfig()
    max_bytes = defaults.log_max_bytes
    keep = defaults.log_rotations
    if repo_root is not None:
        try:
            cfg = load_gc_config(Path(repo_root))
            max_bytes, keep = cfg.log_max_bytes, cfg.log_rotations
        except (OSError, ValueError):
            pass

    lock_path = log_lock_path(target)
    stage = target.with_name(f".{target.name}.rotating")
    keep_bak = target.with_name(f".{target.name}.{keep}.bak")
    try:
        cur_size = int(target.stat().st_size) if target.is_file() else 0
    except OSError:
        cur_size = 0

    if not lock_path.exists() and not stage.exists() and not keep_bak.exists() and cur_size < max_bytes:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_append_bytes(target, payload)
        return True

    stop_lock = _repo_stop_ancestor(lock_path, pol.repo_root if pol is not None else repo_root_of(Path(repo_root)))
    fh = _open_regular_lock_file(lock_path, stop=stop_lock)
    locked = False
    try:
        if try_lock_exclusive(fh):
            locked = True
            if not corrupt_hardening:
                _assert_regular_log_participant(target, policy=pol, formal_backup_dir=fb)
            if not corrupt_hardening and (target.is_file() or stage.exists() or keep_bak.exists()):
                try:
                    _rotate_log_file_unlocked(
                        target,
                        max_bytes=max_bytes,
                        keep=keep,
                        policy=pol,
                        formal_backup_dir=fb,
                    )
                except (OSError, GCError, ValueError, planes.PlaneViolationError):
                    pass
            _write_append_bytes(target, payload)
            return True
    finally:
        if locked:
            try:
                unlock_file(fh)
            except OSError:
                pass
        fh.close()

    # Non-blocking fallback if rotation lock is currently busy: re-verify target before writing.
    if not corrupt_hardening:
        _assert_regular_log_participant(target, policy=pol, formal_backup_dir=fb)
    _write_append_bytes(target, payload)
    return True


def _scan_oversized_logs(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> list[dict[str, Any]]:
    logs_dir = load_paths(root)["logs"]
    if _has_symlink_component(logs_dir, root) or not logs_dir.is_dir():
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
    return name == "backups" or (
        name.startswith("tmp") and name != "tmp" and not name.endswith(".lock")
    )


def _is_temp_backup_name(name: str) -> bool:
    low = name.lower()
    if "backup" in low:
        return True
    return low.endswith(_TEMP_BACKUP_EXTS)


def _is_temp_backup_path(path: Path, runtime_raw: Path) -> bool:
    try:
        rel = path.relative_to(runtime_raw)
    except ValueError:
        return False
    parts = rel.parts
    if not parts:
        return False
    if _is_temp_backup_root_child(parts[0]):
        return True
    if parts[0] == "tmp":
        return any(_is_temp_backup_name(seg) for seg in parts[1:])
    return False


def _validated_runtime_and_tmp(root: Path) -> tuple[Path | None, Path | None]:
    runtime_raw = load_paths(root)["runtime"]
    if _has_symlink_component(runtime_raw, root) or not runtime_raw.is_dir():
        return None, None
    tmp_raw = runtime_raw / "tmp"
    tmp_valid = (
        tmp_raw.exists()
        and not _has_symlink_component(tmp_raw, runtime_raw)
        and tmp_raw.is_dir()
    )
    return runtime_raw, (tmp_raw if tmp_valid else None)


def _scan_temp_items(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    *,
    now_ts: float,
) -> list[dict[str, Any]]:
    runtime_raw, tmp_raw = _validated_runtime_and_tmp(root)
    if runtime_raw is None:
        return []
    cutoff = now_ts - float(cfg.temp_ttl_days) * 86400.0
    items: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(runtime_raw, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur / dname
            if dpath.is_symlink():
                continue
            if cur == runtime_raw and dname == "tmp" and tmp_raw is None:
                continue
            if _is_temp_backup_path(dpath, runtime_raw):
                continue
            if _is_protected_target(dpath, policy=policy, formal_backup_dir=formal_backup_dir):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            if _is_temp_backup_path(fpath, runtime_raw):
                continue
            in_tmp_dir = tmp_raw is not None and _is_under_or_equal(fpath, tmp_raw)
            matches_temp_pattern = fname.endswith(".tmp") or fname.startswith(_REBUILD_PREFIXES)
            if not (in_tmp_dir or matches_temp_pattern):
                continue
            ok, _, meta = _inspect_ephemeral_tree(
                fpath, policy=policy, formal_backup_dir=formal_backup_dir
            )
            if not ok:
                continue
            mtime_s = float(meta["mtime_ns"]) / 1_000_000_000.0
            if mtime_s < cutoff:
                items.append({
                    "path": _rel_to_root(fpath, root),
                    "bytes": int(meta["bytes"]),
                    "age_days": round((now_ts - mtime_s) / 86400.0, 2),
                    "kind": "temp_dir_item" if in_tmp_dir else "temp_artifact",
                    "dev": meta["dev"],
                    "ino": meta["ino"],
                    "mtime_ns": meta["mtime_ns"],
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
    runtime_raw, tmp_raw = _validated_runtime_and_tmp(root)
    if runtime_raw is None:
        return [], []
    cutoff = now_ts - float(cfg.temp_backup_ttl_days) * 86400.0

    candidates: list[Path] = []
    backups_dir = runtime_raw / "backups"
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
        for child in sorted(runtime_raw.iterdir()):
            if child.is_symlink() or child.name == "backups":
                continue
            if _is_temp_backup_root_child(child.name):
                candidates.append(child)
    except OSError:
        pass

    # Also catch backup-like items placed inside .runtime/tmp/ (e.g., pre-backup.tar)
    if tmp_raw is not None:
        for dirpath, dirnames, filenames in os.walk(tmp_raw, topdown=True, followlinks=False):
            cur = Path(dirpath)
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                dp = cur / dname
                if dp.is_symlink():
                    continue
                if _is_temp_backup_name(dname):
                    candidates.append(dp)
                else:
                    kept_dirs.append(dname)
            dirnames[:] = kept_dirs
            for fname in sorted(filenames):
                fp = cur / fname
                if not fp.is_symlink() and _is_temp_backup_name(fname):
                    candidates.append(fp)

    eligible: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for cand in candidates:
        ok, reject_reason, meta = _inspect_ephemeral_tree(
            cand, policy=policy, formal_backup_dir=formal_backup_dir
        )
        if not ok:
            continue
        newest_mtime = float(meta["newest_mtime_ns"]) / 1_000_000_000.0
        if newest_mtime <= 0 or newest_mtime >= cutoff:
            continue
        allowed, reason = _backup_allows_temp_prune(root, newest_mtime)
        rec = {
            "path": _rel_to_root(cand, root),
            "bytes": int(meta["bytes"]),
            "is_dir": bool(meta["is_dir"]),
            "age_days": round((now_ts - newest_mtime) / 86400.0, 2),
            "dev": meta["dev"],
            "ino": meta["ino"],
            "mtime_ns": meta["mtime_ns"],
            "newest_mtime_ns": meta["newest_mtime_ns"],
        }
        if allowed:
            eligible.append(rec)
        else:
            rec["reason"] = reason or reject_reason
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

    runtime_raw = load_paths(root)["runtime"]
    idle_dirs: list[dict[str, Any]] = []
    warn_bytes = int(cfg.idle_dir_warn_mb) * 1024 * 1024
    if not _has_symlink_component(runtime_raw, root) and runtime_raw.is_dir():
        try:
            children = sorted(runtime_raw.iterdir())
        except OSError:
            children = []
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            if privacy.is_protected_path(child, policy.vault_dir) or privacy.is_protected_path(
                child, policy.repo_root
            ):
                continue
            resolved_child = child.resolve(strict=False)
            if formal_backup_dir is not None and _is_under_or_equal(resolved_child, formal_backup_dir):
                continue
            total_bytes, _, _ = _tree_stats_no_follow(
                child, policy=policy, formal_backup_dir=formal_backup_dir
            )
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

    runtime_raw = load_paths(root)["runtime"]
    if not _has_symlink_component(runtime_raw, root) and runtime_raw.is_dir():
        runtime_bytes, _, _ = _tree_stats_no_follow(
            runtime_raw, policy=policy, formal_backup_dir=formal_backup_dir
        )
    else:
        runtime_bytes = 0

    cpath = capture_cursor.default_cursor_path(root)
    try:
        cursor_bytes = int(cpath.stat().st_size) if (not cpath.is_symlink() and cpath.is_file()) else 0
    except OSError:
        cursor_bytes = 0

    oversized_logs = _scan_oversized_logs(root, cfg, policy, formal_backup_dir)
    temp_items = _scan_temp_items(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
    if backup_cfg_ok:
        eligible_backups, _ = _scan_temp_backups(root, cfg, policy, formal_backup_dir, now_ts=now_ts)
    else:
        eligible_backups = []
    checklist = generate_checklist(root, vault=vault, now=now_ts)

    if _is_protected_target(cpath, policy=policy, formal_backup_dir=formal_backup_dir):
        compactable_entries = 0
    else:
        try:
            cursor_report = capture_cursor.compact_cursor(
                root,
                dry_run=True,
                max_field_bytes=cfg.cursor_meta_max_bytes,
            )
            compactable_entries = int(cursor_report.get("compacted_entries") or 0)
        except ValueError:
            compactable_entries = 0

    return {
        "runtime_bytes": int(runtime_bytes),
        "cursor_bytes": int(cursor_bytes),
        "oversized_logs": oversized_logs,
        "idle_dirs_over_threshold": list(checklist["idle_dirs"]),
        "temp_items_reclaimable": int(len(temp_items) + len(eligible_backups)),
        "checklist_count": int(checklist["count"]),
        "cursor_compactable_entries": compactable_entries,
    }


def _safe_remove_ephemeral_target(
    target: Path,
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    expected_identity: dict[str, Any] | None = None,
) -> None:
    ok, reason, current = _inspect_ephemeral_tree(
        target, policy=policy, formal_backup_dir=formal_backup_dir
    )
    if not ok:
        if reason and ("protected" in reason or "non_ephemeral" in reason):
            raise planes.PlaneViolationError(f"refusing to delete protected/curated target ({reason}): {target}")
        raise GCError(f"refusing to delete target ({reason}): {target}")

    if expected_identity is not None:
        if (
            current.get("dev") != expected_identity.get("dev")
            or current.get("ino") != expected_identity.get("ino")
            or current.get("newest_mtime_ns") != expected_identity.get("newest_mtime_ns")
            or current.get("is_dir") != expected_identity.get("is_dir")
        ):
            raise GCError(f"target modified or replaced since scan: {target}")

    if not current["is_dir"]:
        target.unlink()
        return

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
            if _is_protected_target(dp, policy=policy, formal_backup_dir=formal_backup_dir):
                raise planes.PlaneViolationError(f"refusing to delete protected dir: {dp}")
            dp.rmdir()
    target.rmdir()


def _collect_stale_tmp_subdirs(
    root: Path,
    cfg: GCConfig,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
    *,
    now_ts: float,
) -> list[dict[str, Any]]:
    _, tmp_raw = _validated_runtime_and_tmp(root)
    if tmp_raw is None:
        return []
    cutoff = now_ts - float(cfg.temp_ttl_days) * 86400.0
    stale_dirs: list[dict[str, Any]] = []
    for dirpath, dirnames, _ in os.walk(tmp_raw, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept: list[str] = []
        for dname in sorted(dirnames):
            dp = cur / dname
            if dp.is_symlink():
                continue
            if _is_temp_backup_name(dname):
                continue
            if _is_protected_target(dp, policy=policy, formal_backup_dir=formal_backup_dir):
                continue
            kept.append(dname)
            try:
                st = dp.lstat()
                if (float(st.st_mtime_ns) / 1_000_000_000.0) < cutoff:
                    stale_dirs.append({
                        "path": dp,
                        "dev": int(st.st_dev),
                        "ino": int(st.st_ino),
                    })
            except OSError:
                pass
        dirnames[:] = kept
    stale_dirs.sort(key=lambda item: len(item["path"].parts), reverse=True)
    return stale_dirs


def _prune_empty_tmp_subdirs(
    stale_dirs: list[dict[str, Any]],
    *,
    policy: planes.PlanePolicy,
    formal_backup_dir: Path | None,
) -> None:
    for item in stale_dirs:
        cur: Path = item["path"]
        if _has_symlink_component(cur, _repo_stop_ancestor(cur, policy.repo_root)):
            continue
        if not cur.is_dir():
            continue
        if _is_protected_target(cur, policy=policy, formal_backup_dir=formal_backup_dir):
            continue
        try:
            st = cur.lstat()
            if int(st.st_dev) != item["dev"] or int(st.st_ino) != item["ino"]:
                continue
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
    eligible_backups, skipped_backups = _scan_temp_backups(
        root, cfg, policy, formal_backup_dir, now_ts=now_ts
    )
    will_delete_paths = {
        (root / item["path"]).resolve(strict=False)
        for item in (*temp_items, *eligible_backups)
    }
    raw_stale_subdirs = _collect_stale_tmp_subdirs(
        root, cfg, policy, formal_backup_dir, now_ts=now_ts
    )
    stale_tmp_subdirs: list[dict[str, Any]] = []
    prunable_dir_set: set[Path] = set()
    for sd in raw_stale_subdirs:
        dp: Path = sd["path"]
        try:
            children = list(dp.iterdir())
        except OSError:
            continue
        all_gone = True
        for ch in children:
            ch_res = ch.resolve(strict=False)
            if ch_res not in will_delete_paths and ch_res not in prunable_dir_set:
                all_gone = False
                break
        if all_gone:
            stale_tmp_subdirs.append(sd)
            prunable_dir_set.add(dp.resolve(strict=False))

    cpath = capture_cursor.default_cursor_path(root)
    cursor_protected = _is_protected_target(cpath, policy=policy, formal_backup_dir=formal_backup_dir)
    errors: list[str] = []
    if cursor_protected:
        cursor_report: dict[str, Any] = {
            "exists": cpath.is_file(),
            "path": str(cpath),
            "dry_run": dry_run,
            "changed": False,
            "compacted_entries": 0,
            "before_bytes": 0,
            "after_bytes": 0,
            "saved_bytes": 0,
            "skipped": True,
            "reason": "protected_from_gc",
        }
        if apply and cpath.exists():
            errors.append(f"cursor {cpath}: protected/non-ephemeral path cannot be compacted")
    else:
        cursor_report = capture_cursor.compact_cursor(
            root,
            dry_run=dry_run,
            max_field_bytes=cfg.cursor_meta_max_bytes,
        )

    checklist = generate_checklist(root, vault=vault, now=now_ts)

    rotated_logs: list[dict[str, Any]] = []
    pruned_temp_items: list[dict[str, Any]] = []
    pruned_tmp_subdirs: list[str] = []
    pruned_temp_backups: list[dict[str, Any]] = []
    reclaimed_bytes = int(cursor_report.get("saved_bytes") or 0)

    if apply:
        gc_lock_path = load_paths(root)["cache"] / "locks" / "gc_prune.lock"
        with file_lock(gc_lock_path, exclusive=True):
            logs_dir = load_paths(root)["logs"]
            for item in oversized_logs:
                cand = logs_dir / item["name"]
                try:
                    planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
                    if _is_protected_target(cand, policy=policy, formal_backup_dir=formal_backup_dir):
                        continue
                    if rotate_log_file(
                        cand,
                        max_bytes=cfg.log_max_bytes,
                        keep=cfg.log_rotations,
                        repo_root=root,
                        vault=vault,
                        policy=policy,
                        formal_backup_dir=formal_backup_dir,
                        blocking=True,
                    ):
                        rotated_logs.append(item)
                except (OSError, GCError, ValueError, planes.PlaneViolationError) as exc:
                    errors.append(f"rotate {item['path']}: {exc}")

            temp_cutoff = now_ts - float(cfg.temp_ttl_days) * 86400.0
            for item in temp_items:
                cand = root / item["path"]
                try:
                    ok, reason, current = _inspect_ephemeral_tree(
                        cand, policy=policy, formal_backup_dir=formal_backup_dir
                    )
                    if not ok:
                        raise GCError(reason or "candidate rejected on re-check")
                    cur_mtime_s = float(current["mtime_ns"]) / 1_000_000_000.0
                    if cur_mtime_s >= temp_cutoff:
                        continue
                    _safe_remove_ephemeral_target(
                        cand,
                        policy=policy,
                        formal_backup_dir=formal_backup_dir,
                        expected_identity={
                            "is_dir": False,
                            "dev": item["dev"],
                            "ino": item["ino"],
                            "newest_mtime_ns": item["mtime_ns"],
                        },
                    )
                    pruned_temp_items.append(item)
                    reclaimed_bytes += int(item.get("bytes") or 0)
                except (OSError, GCError, planes.PlaneViolationError) as exc:
                    errors.append(f"prune temp {item['path']}: {exc}")

            _prune_empty_tmp_subdirs(
                stale_tmp_subdirs, policy=policy, formal_backup_dir=formal_backup_dir
            )
            for sd in stale_tmp_subdirs:
                if not sd["path"].exists():
                    pruned_tmp_subdirs.append(_rel_to_root(sd["path"], root))

            backup_cutoff = now_ts - float(cfg.temp_backup_ttl_days) * 86400.0
            for item in eligible_backups:
                cand = root / item["path"]
                try:
                    ok, reason, current = _inspect_ephemeral_tree(
                        cand, policy=policy, formal_backup_dir=formal_backup_dir
                    )
                    if not ok:
                        raise GCError(reason or "candidate rejected on re-check")
                    newest_s = float(current["newest_mtime_ns"]) / 1_000_000_000.0
                    if newest_s >= backup_cutoff:
                        continue
                    allowed, block_reason = _backup_allows_temp_prune(root, newest_s)
                    if not allowed:
                        raise GCError(block_reason or "backup gate rejected on re-check")
                    _safe_remove_ephemeral_target(
                        cand,
                        policy=policy,
                        formal_backup_dir=formal_backup_dir,
                        expected_identity={
                            "is_dir": item["is_dir"],
                            "dev": item["dev"],
                            "ino": item["ino"],
                            "newest_mtime_ns": item["newest_mtime_ns"],
                        },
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
        "stale_tmp_subdirs": [_rel_to_root(item["path"], root) for item in stale_tmp_subdirs],
        "pruned_tmp_subdirs": pruned_tmp_subdirs if apply else [],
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
    file: Path | None = None,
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

    rotated: list[dict[str, Any]] = []
    errors: list[str] = []

    if file is not None:
        raw_file = Path(file)
        cand = raw_file if raw_file.is_absolute() else (root / raw_file)
        if _has_symlink_component(cand, _repo_stop_ancestor(cand, root)):
            raise GCError(f"refusing to rotate symlink log path: {cand}")
        planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
        if _is_protected_target(cand, policy=policy, formal_backup_dir=formal_backup_dir):
            raise planes.PlaneViolationError(f"refusing to rotate protected/non-ephemeral log: {cand}")
        oversized: list[dict[str, Any]] = []
        if cand.is_file():
            size = int(cand.stat().st_size)
            if size >= eff_max:
                oversized.append({
                    "name": cand.name,
                    "path": _rel_to_root(cand, root),
                    "bytes": size,
                    "max_bytes": eff_max,
                })
        stage = cand.with_name(f".{cand.name}.rotating")
        keep_bak = cand.with_name(f".{cand.name}.{eff_keep}.bak")
        if apply and (oversized or stage.exists() or keep_bak.exists()):
            try:
                if rotate_log_file(
                    cand,
                    max_bytes=eff_max,
                    keep=eff_keep,
                    repo_root=root,
                    vault=vault,
                    policy=policy,
                    formal_backup_dir=formal_backup_dir,
                    blocking=True,
                ):
                    rotated.extend(oversized)
            except (OSError, GCError, ValueError, planes.PlaneViolationError) as exc:
                label = oversized[0]["path"] if oversized else _rel_to_root(cand, root)
                errors.append(f"rotate {label}: {exc}")
    else:
        oversized = _scan_oversized_logs(root, eff_cfg, policy, formal_backup_dir)
        if apply:
            logs_dir = load_paths(root)["logs"]
            seen_names: set[str] = set()
            for item in oversized:
                seen_names.add(item["name"])
                cand = logs_dir / item["name"]
                try:
                    planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
                    if rotate_log_file(
                        cand,
                        max_bytes=eff_max,
                        keep=eff_keep,
                        repo_root=root,
                        vault=vault,
                        policy=policy,
                        formal_backup_dir=formal_backup_dir,
                        blocking=True,
                    ):
                        rotated.append(item)
                except (OSError, GCError, ValueError, planes.PlaneViolationError) as exc:
                    errors.append(f"rotate {item['path']}: {exc}")
            if logs_dir.is_dir():
                for name in TARGET_LOG_NAMES:
                    if name in seen_names:
                        continue
                    cand = logs_dir / name
                    stage = cand.with_name(f".{cand.name}.rotating")
                    keep_bak = cand.with_name(f".{cand.name}.{eff_keep}.bak")
                    if stage.exists() or keep_bak.exists():
                        try:
                            planes.assert_not_immutable(cand, action="gc rotate log", policy=policy)
                            rotate_log_file(
                                cand,
                                max_bytes=eff_max,
                                keep=eff_keep,
                                repo_root=root,
                                vault=vault,
                                policy=policy,
                                formal_backup_dir=formal_backup_dir,
                                blocking=True,
                            )
                        except (OSError, GCError, ValueError, planes.PlaneViolationError) as exc:
                            errors.append(f"rotate {_rel_to_root(cand, root)}: {exc}")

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
    p_rot.add_argument("--file", type=Path, default=None, help="Specific log file to rotate")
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
                file=args.file,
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
