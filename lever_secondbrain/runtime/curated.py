"""Curated plane protection, controlled promotion to immutable, and opt-in Git init.

Pure Python 3.9+ stdlib. Provides:
  * ``promote_to_immutable(...)``: controlled one-way append from ``curated`` or
    ``ephemeral`` files into append-only ``01-memory`` (delegating to
    ``live_notes.freeze_live_note`` for ``sb-live-note-v1`` files, or appending
    via ``writer.append_entry`` + ``validator.validate_file``).
  * ``init_curated_git(...)``: opt-in standalone Git initialization inside
    ``spaces_dir`` with a strict ``.gitignore`` dynamically derived from
    ``PlanePolicy`` (immutable/ephemeral bindings, runtime root, protected
    directory names, stop-markers, and large binary extensions). Never auto-enabled.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

from lever_secondbrain.capture import validator, writer
from lever_secondbrain.query import reader
from lever_secondbrain.runtime import planes
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import (
    live_notes_dir,
    memory_dir,
    repo_root_of,
    spaces_dir,
)
from lever_secondbrain.runtime.privacy import (
    PROTECTED_DIR_NAMES,
    STOP_MARKERS,
    has_stop_marker,
    is_protected_path,
)
from lever_secondbrain.state import live_notes

PostAction = Literal["keep", "archive", "link"]
VALID_POST_ACTIONS: tuple[str, ...] = ("keep", "archive", "link")

_PROMOTE_MARKER_LINE_RE = re.compile(r"^<!--\s*sb-promoted:\s*[^>\n]+-->[ \t]*$")

_BINARY_EXT_EXCLUDES: tuple[str, ...] = (
    "*.bin",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.zip",
    "*.tar",
    "*.gz",
    "*.tgz",
    "*.7z",
    "*.rar",
    "*.age",
    "*.pdf",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.webp",
    "*.heic",
    "*.mp3",
    "*.m4a",
    "*.wav",
    "*.mp4",
    "*.mov",
    "*.mkv",
    "*.dmg",
    "*.iso",
    "*.pyc",
)


class CuratedError(RuntimeError):
    """Raised when a curated-plane promotion or git-init operation is invalid or blocked."""


def _is_under(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _assert_writable_target_path(
    target: Path,
    *,
    action: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> None:
    if target.is_symlink():
        raise CuratedError(f"refusing to {action} at symlink target: {target}")
    if is_protected_path(target, policy.vault_dir) or is_protected_path(target, root):
        raise CuratedError(f"refusing to {action} at protected target: {target}")
    planes.assert_not_immutable(
        target,
        action=action,
        policy=policy,
        repo_root=root,
        vault=vault,
    )


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    action: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
    expected_stat: tuple[int, int, int, int] | None = None,
    expected_sha: str | None = None,
    default_eol: str = "\n",
) -> None:
    _assert_writable_target_path(path, action=action, policy=policy, root=root, vault=vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = text if text.endswith(("\n", "\r\n")) else text + default_eol
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        _assert_writable_target_path(path, action=action, policy=policy, root=root, vault=vault)
        if expected_stat is not None or expected_sha is not None:
            cur_stat, _, cur_sha = _snapshot_source_bytes(path)
            if (expected_stat is not None and cur_stat != expected_stat) or (
                expected_sha is not None and cur_sha != expected_sha
            ):
                raise CuratedError(
                    f"conflict: source file {path} was modified concurrently before {action}; source preserved"
                )
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _write_exclusive_no_clobber(
    target_dir: Path,
    stem: str,
    suffix: str,
    payload: bytes,
    *,
    action: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> Path:
    _assert_writable_target_path(target_dir, action=action, policy=policy, root=root, vault=vault)
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()[:8]
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)

    def _candidate_names():
        yield f"{stem}{suffix}"
        yield f"{stem}__{digest}{suffix}"
        for idx in itertools.count(1):
            yield f"{stem}__{digest}_{idx}{suffix}"

    for name in _candidate_names():
        candidate = target_dir / name
        _assert_writable_target_path(candidate, action=action, policy=policy, root=root, vault=vault)
        try:
            fd = os.open(str(candidate), open_flags, 0o644)
        except FileExistsError:
            continue
        except OSError as exc:
            raise CuratedError(f"cannot create {action} target {candidate}: {exc}") from exc
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            if candidate.read_bytes() != payload:
                raise CuratedError(f"byte verification failed after writing {candidate}")
        except BaseException:
            try:
                candidate.unlink()
            except OSError:
                pass
            raise
        return candidate
    raise CuratedError(f"unable to allocate non-colliding {action} path under {target_dir}")


def _resolve_source_file(
    source_path: Path | str,
    root: Path,
    vault_dir: Path,
) -> Path:
    raw = Path(source_path)
    if raw.is_absolute():
        return raw
    candidates: list[Path] = [root / raw]
    parts = raw.parts
    if parts and parts[0] in {"vault", vault_dir.name}:
        suffix = Path(*parts[1:]) if len(parts) > 1 else Path(".")
        candidates.append(vault_dir / suffix)
    candidates.append(vault_dir / raw)
    for cand in candidates:
        if cand.exists() or cand.is_symlink():
            return cand
    return candidates[0]


def _rel_origin_path(src: Path, vault_dir: Path, root: Path) -> str:
    resolved = src.resolve()
    for base in (vault_dir.resolve(), root.resolve()):
        if _is_under(resolved, base):
            return resolved.relative_to(base).as_posix()
    return src.name


def _source_lock_path(root: Path, src: Path) -> Path:
    key = hashlib.sha256(str(src.resolve(strict=False)).encode("utf-8")).hexdigest()[:16]
    return root / ".runtime" / "locks" / f"curated-{key}.lock"


def _snapshot_source_bytes(src: Path) -> tuple[tuple[int, int, int, int], bytes, str]:
    try:
        st = src.lstat()
    except OSError as exc:
        raise CuratedError(f"cannot stat source file {src}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise CuratedError(f"refusing to promote symlinked file: {src}")
    if not stat.S_ISREG(st.st_mode):
        raise CuratedError(f"source path is not a regular file: {src}")
    try:
        raw_bytes = src.read_bytes()
    except OSError as exc:
        raise CuratedError(f"cannot read source file {src}: {exc}") from exc
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size), raw_bytes, digest


def _decode_strict_utf8(raw_bytes: bytes, source_label: Path | str) -> str:
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CuratedError(f"source file is not valid UTF-8: {source_label} ({exc})") from exc


def _detect_eol(text: str) -> str:
    idx = text.find("\n")
    if idx > 0 and text[idx - 1] == "\r":
        return "\r\n"
    return "\n"


def _strip_promote_markers(text: str) -> str:
    """Remove structural `<!-- sb-promoted: ... -->` markers line-preservingly."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return ""
    if lines[0].rstrip("\r\n").strip() == "---":
        end_idx: int | None = None
        for idx in range(1, len(lines)):
            if lines[idx].rstrip("\r\n").strip() == "---":
                end_idx = idx
                break
        if end_idx is not None:
            i = end_idx + 1
            if i < len(lines) and _PROMOTE_MARKER_LINE_RE.match(lines[i].rstrip("\r\n")):
                while i < len(lines) and _PROMOTE_MARKER_LINE_RE.match(lines[i].rstrip("\r\n")):
                    i += 1
                return "".join(lines[: end_idx + 1] + lines[i:])
            return text
    if _PROMOTE_MARKER_LINE_RE.match(lines[0].rstrip("\r\n")):
        i = 0
        while i < len(lines) and _PROMOTE_MARKER_LINE_RE.match(lines[i].rstrip("\r\n")):
            i += 1
        if i < len(lines) and not lines[i].rstrip("\r\n"):
            i += 1
        return "".join(lines[i:])
    return text


def _annotate_promoted_link(
    src: Path,
    raw_text: str,
    coordinate: str,
    *,
    expected_stat: tuple[int, int, int, int],
    expected_sha: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> None:
    eol = _detect_eol(raw_text)
    cleaned = _strip_promote_markers(raw_text)
    marker_line = f"<!-- sb-promoted: {coordinate} -->{eol}"
    lines = cleaned.splitlines(keepends=True)
    if lines and lines[0].rstrip("\r\n").strip() == "---":
        end_idx: int | None = None
        for idx in range(1, len(lines)):
            if lines[idx].rstrip("\r\n").strip() == "---":
                end_idx = idx
                break
        if end_idx is not None:
            head_lines = list(lines[: end_idx + 1])
            if not head_lines[-1].endswith(("\n", "\r\n")):
                head_lines[-1] = head_lines[-1] + eol
            head = "".join(head_lines)
            tail = "".join(lines[end_idx + 1 :])
            updated = f"{head}{marker_line}{tail}"
            _atomic_write_text(
                src,
                updated,
                action="annotate promoted link",
                policy=policy,
                root=root,
                vault=vault,
                expected_stat=expected_stat,
                expected_sha=expected_sha,
                default_eol=eol,
            )
            return
    updated = f"{marker_line}{eol}{cleaned}" if cleaned else marker_line
    _atomic_write_text(
        src,
        updated,
        action="annotate promoted link",
        policy=policy,
        root=root,
        vault=vault,
        expected_stat=expected_stat,
        expected_sha=expected_sha,
        default_eol=eol,
    )


def _archive_promoted_file(
    src: Path,
    raw_bytes: bytes,
    *,
    expected_stat: tuple[int, int, int, int],
    expected_sha: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> Path:
    if src.parent.name == live_notes.ARCHIVED_DIRNAME:
        return src
    arch_dir = src.parent / live_notes.ARCHIVED_DIRNAME
    cur_stat, cur_bytes, cur_sha = _snapshot_source_bytes(src)
    if cur_stat != expected_stat or cur_sha != expected_sha or cur_bytes != raw_bytes:
        raise CuratedError(
            f"conflict: source file {src} was modified concurrently during promotion; source preserved"
        )
    target = _write_exclusive_no_clobber(
        arch_dir,
        src.stem,
        src.suffix,
        raw_bytes,
        action="archive promoted file",
        policy=policy,
        root=root,
        vault=vault,
    )
    post_stat, post_bytes, post_sha = _snapshot_source_bytes(src)
    if post_stat != expected_stat or post_sha != expected_sha or post_bytes != raw_bytes:
        try:
            target.unlink()
        except OSError:
            pass
        raise CuratedError(
            f"conflict: source file {src} was modified concurrently before unlink; source preserved"
        )
    src.unlink()
    return target


def _archive_live_note_file(
    src: Path,
    *,
    expected_content_sha: str,
    expected_coordinate: str,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> Path:
    lndir = live_notes_dir(root, vault).resolve()
    arch_dir = lndir / live_notes.ARCHIVED_DIRNAME
    if src.parent.resolve() == arch_dir.resolve():
        return src
    auth_stat, auth_bytes, auth_sha = _snapshot_source_bytes(src)
    raw = _decode_strict_utf8(auth_bytes, src)
    meta, body = live_notes.parse_live_note_text(raw)
    title = meta.get("title") or src.stem
    content = body.strip() or title.strip()
    cur_content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    if cur_content_sha != expected_content_sha:
        raise CuratedError(
            f"conflict: live note {src} was modified concurrently during promotion; source preserved"
        )
    if expected_coordinate and (meta.get("frozen_coord") or "").strip() != expected_coordinate:
        raise CuratedError(
            f"conflict: live note {src} frozen coordinate mismatch ({meta.get('frozen_coord')!r} != {expected_coordinate!r}); source preserved"
        )
    pre_stat, pre_bytes, pre_sha = _snapshot_source_bytes(src)
    if pre_stat != auth_stat or pre_sha != auth_sha or pre_bytes != auth_bytes:
        raise CuratedError(
            f"conflict: live note {src} changed before archive write; source preserved"
        )
    target = _write_exclusive_no_clobber(
        arch_dir,
        src.stem,
        src.suffix,
        auth_bytes,
        action="archive live note",
        policy=policy,
        root=root,
        vault=vault,
    )
    final_stat, final_bytes, final_sha = _snapshot_source_bytes(src)
    if final_stat != auth_stat or final_sha != auth_sha or final_bytes != auth_bytes:
        try:
            target.unlink()
        except OSError:
            pass
        raise CuratedError(
            f"conflict: live note {src} was modified concurrently before unlink; source preserved"
        )
    src.unlink()
    return target


def _verify_memory_entry_present(
    memory_root: Path,
    mem_path: Path,
    entry_id: str,
    expected_content: str | None = None,
) -> tuple[bool, str]:
    if not mem_path.is_file():
        return False, "missing_target"
    hits = reader._parse_file(mem_path, memory_root)
    for hit in hits:
        if hit.entry_id == entry_id:
            if expected_content is not None:
                norm_hit = "\n".join(hit.content.splitlines()).strip()
                norm_exp = "\n".join(expected_content.splitlines()).strip()
                if norm_hit != norm_exp:
                    return False, "content_mismatch"
            return True, "ok"
    return False, "missing_target"


def promote_to_immutable(
    repo_root: Path | None,
    source_path: Path | str,
    *,
    stream: str = "writing",
    source: str = "curated-promote",
    post_action: PostAction = "keep",
    reason: str = "",
    dry_run: bool = False,
    vault: Path | None = None,
) -> dict[str, Any]:
    """Promote a curated/ephemeral Markdown note into append-only ``01-memory``.

    Delegates to ``live_notes.freeze_live_note`` when ``source_path`` is an
    ``sb-live-note-v1`` note under ``live_notes_dir``; otherwise appends via
    ``writer.append_entry(..., origin=<rel_path>)`` and validates via
    ``validator.validate_file()``.
    """
    if post_action not in VALID_POST_ACTIONS:
        raise ValueError(f"invalid post_action {post_action!r}; expected one of {VALID_POST_ACTIONS}")

    root = repo_root_of(repo_root)
    policy = planes.resolve_planes(root, vault)
    src = _resolve_source_file(source_path, root, policy.vault_dir)

    if src.is_symlink():
        raise CuratedError(f"refusing to promote symlinked file: {source_path}")
    if is_protected_path(src, policy.vault_dir) or is_protected_path(src, root):
        raise CuratedError(f"refusing to promote protected path: {source_path}")
    if not src.is_file():
        raise CuratedError(f"source file not found: {source_path}")

    plane = planes.classify_path(src, policy=policy)
    if plane == "immutable":
        raise CuratedError(f"refusing to promote file already in immutable plane: {source_path}")

    stream_slug = writer.sanitize_slug(stream or "writing", field="stream")
    source_slug = writer.sanitize_slug(source or "curated-promote", field="source")
    rel_path = _rel_origin_path(src, policy.vault_dir, root)
    clean_reason = " ".join(str(reason or "").splitlines()).strip()

    mdir = memory_dir(root, vault).resolve()
    repo_mdir = writer.load_paths(root)["memory"].resolve()
    if vault is not None and mdir != repo_mdir:
        raise CuratedError(
            "--vault override pointing outside repository memory dir is not supported for promotion; use --root instead"
        )
    if is_protected_path(mdir, policy.vault_dir):
        raise CuratedError("refusing to promote into protected memory directory")

    # Initial strict read to inspect schema/markers.
    orig_stat, orig_bytes, orig_sha = _snapshot_source_bytes(src)
    raw_text = _decode_strict_utf8(orig_bytes, source_path)
    if has_stop_marker(raw_text):
        raise CuratedError(f"refusing to promote stop-marked file: {source_path}")

    fm_meta, fm_body = live_notes.parse_live_note_text(raw_text)
    lndir = live_notes_dir(root, vault).resolve()
    if fm_meta.get("schema") == live_notes.SCHEMA_NAME and _is_under(src.resolve(), lndir):
        ln_title = fm_meta.get("title") or src.stem
        ln_content = (fm_body.strip() or ln_title.strip()).replace("\r\n", "\n").replace("\r", "\n")
        ln_content_sha = hashlib.sha256(ln_content.encode("utf-8")).hexdigest()
        try:
            freeze_rep = live_notes.freeze_live_note(
                root,
                str(src.resolve()),
                stream=stream_slug,
                dry_run=dry_run,
                vault=vault,
            )
        except (live_notes.LiveNoteError, ValueError, OSError) as exc:
            raise CuratedError(str(exc)) from exc

        eid = str(freeze_rep.get("entry_id") or "")
        coord = str(freeze_rep.get("coordinate") or "")
        suppressed = planes.load_suppressed_entries(root)
        if not dry_run:
            if planes.is_entry_suppressed(eid, coord, suppressed):
                return {
                    "ok": False,
                    "status": "suppressed",
                    "delegated_to": "live_notes.freeze_live_note",
                    "source_path": str(src),
                    "rel_path": rel_path,
                    "source_plane": plane,
                    "stream": stream_slug,
                    "post_action": post_action,
                    "reason": clean_reason,
                    "entry_id": eid,
                    "coordinate": coord,
                    "memory_path": freeze_rep.get("memory_path"),
                    "archived_path": None,
                    "validated": False,
                    "dry_run": False,
                }
            mem_file_str = freeze_rep.get("memory_path")
            if not mem_file_str and "#" in coord:
                mem_file_str = str(repo_mdir / coord.split("#", 1)[0])
            mem_ok, mem_reason = _verify_memory_entry_present(
                repo_mdir,
                Path(mem_file_str) if mem_file_str else repo_mdir / "__missing__",
                eid,
                ln_content,
            )
            if not mem_ok:
                return {
                    "ok": False,
                    "status": mem_reason,
                    "delegated_to": "live_notes.freeze_live_note",
                    "source_path": str(src),
                    "rel_path": rel_path,
                    "source_plane": plane,
                    "stream": stream_slug,
                    "post_action": post_action,
                    "reason": clean_reason,
                    "entry_id": eid,
                    "coordinate": coord,
                    "memory_path": mem_file_str,
                    "archived_path": None,
                    "validated": False,
                    "dry_run": False,
                }

        archived_path: str | None = None
        if not dry_run and post_action == "archive":
            with file_lock(live_notes.lock_path(root)):
                if not src.is_file():
                    return {
                        "ok": False,
                        "status": "conflict",
                        "delegated_to": "live_notes.freeze_live_note",
                        "source_path": str(src),
                        "rel_path": rel_path,
                        "source_plane": plane,
                        "stream": stream_slug,
                        "post_action": post_action,
                        "reason": clean_reason,
                        "entry_id": eid,
                        "coordinate": coord,
                        "memory_path": freeze_rep.get("memory_path"),
                        "archived_path": None,
                        "validated": False,
                        "dry_run": False,
                        "error": f"conflict: live note disappeared before archive: {rel_path}",
                    }
                arch_target = _archive_live_note_file(
                    src,
                    expected_content_sha=ln_content_sha,
                    expected_coordinate=coord,
                    policy=policy,
                    root=root,
                    vault=vault,
                )
                archived_path = str(arch_target)

        return {
            "ok": True,
            "status": freeze_rep["status"],
            "delegated_to": "live_notes.freeze_live_note",
            "source_path": str(src),
            "rel_path": rel_path,
            "source_plane": plane,
            "stream": stream_slug,
            "post_action": post_action,
            "reason": clean_reason,
            "entry_id": freeze_rep.get("entry_id"),
            "coordinate": freeze_rep.get("coordinate"),
            "memory_path": freeze_rep.get("memory_path"),
            "archived_path": archived_path,
            "validated": bool(freeze_rep.get("validated")),
            "dry_run": dry_run,
        }

    # Standard curated/ephemeral Markdown promotion under source lock.
    def _run_regular_promote() -> dict[str, Any]:
        snap_stat, snap_bytes, snap_sha = _snapshot_source_bytes(src)
        snap_text = _decode_strict_utf8(snap_bytes, source_path)
        if has_stop_marker(snap_text):
            raise CuratedError(f"refusing to promote stop-marked file: {source_path}")

        content = _strip_promote_markers(snap_text).replace("\r\n", "\n").replace("\r", "\n").strip()
        if not content:
            raise CuratedError(f"cannot promote empty file: {rel_path}")

        content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        path_sha = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:8]
        entry_id = f"promoted-{path_sha}-{content_sha[:12]}"

        if dry_run:
            return {
                "ok": True,
                "status": "dry_run",
                "delegated_to": None,
                "source_path": str(src),
                "rel_path": rel_path,
                "source_plane": plane,
                "stream": stream_slug,
                "post_action": post_action,
                "reason": clean_reason,
                "entry_id": entry_id,
                "coordinate": None,
                "memory_path": None,
                "archived_path": None,
                "validated": False,
                "dry_run": True,
            }

        now = dt.datetime.now().astimezone().replace(microsecond=0)
        entry = writer.CaptureEntry(
            timestamp=now,
            source=source_slug,
            role="note",
            content=content,
            kind=stream_slug,
            entry_id=entry_id,
            origin=rel_path,
        )
        res = writer.append_entry(entry, repo_root=root)

        suppressed = planes.load_suppressed_entries(root)
        is_suppressed = planes.is_entry_suppressed(res.entry_id, res.coordinate, suppressed)
        if is_suppressed:
            return {
                "ok": False,
                "status": "suppressed",
                "delegated_to": None,
                "source_path": str(src),
                "rel_path": rel_path,
                "source_plane": plane,
                "stream": stream_slug,
                "post_action": post_action,
                "reason": clean_reason,
                "entry_id": res.entry_id,
                "coordinate": res.coordinate,
                "memory_path": str(res.path),
                "archived_path": None,
                "validated": False,
                "dry_run": False,
            }

        mem_ok, mem_reason = _verify_memory_entry_present(repo_mdir, res.path, res.entry_id, content)
        if not mem_ok:
            if mem_reason == "content_mismatch":
                raise CuratedError(
                    f"conflict: existing memory entry {res.coordinate} has different content; source preserved"
                )
            return {
                "ok": False,
                "status": mem_reason,
                "delegated_to": None,
                "source_path": str(src),
                "rel_path": rel_path,
                "source_plane": plane,
                "stream": stream_slug,
                "post_action": post_action,
                "reason": clean_reason,
                "entry_id": res.entry_id,
                "coordinate": res.coordinate,
                "memory_path": str(res.path),
                "archived_path": None,
                "validated": False,
                "dry_run": False,
            }

        _, errs = validator.validate_file(res.path)
        if errs:
            raise CuratedError("promoted memory entry failed validation: " + "; ".join(errs))

        # Re-verify source file identity and content version before performing link or archive.
        if post_action in ("link", "archive"):
            cur_stat, cur_bytes, cur_sha = _snapshot_source_bytes(src)
            if cur_stat != snap_stat or cur_sha != snap_sha or cur_bytes != snap_bytes:
                raise CuratedError(
                    f"conflict: source file {rel_path} was modified concurrently during promotion; source preserved"
                )

        archived_path = None
        if post_action == "link":
            _annotate_promoted_link(
                src,
                snap_text,
                res.coordinate,
                expected_stat=snap_stat,
                expected_sha=snap_sha,
                policy=policy,
                root=root,
                vault=vault,
            )
        elif post_action == "archive":
            arch_target = _archive_promoted_file(
                src,
                snap_bytes,
                expected_stat=snap_stat,
                expected_sha=snap_sha,
                policy=policy,
                root=root,
                vault=vault,
            )
            archived_path = str(arch_target)

        return {
            "ok": True,
            "status": "promoted" if res.status == "written" else "already_promoted",
            "delegated_to": None,
            "source_path": str(src),
            "rel_path": rel_path,
            "source_plane": plane,
            "stream": stream_slug,
            "post_action": post_action,
            "reason": clean_reason,
            "entry_id": res.entry_id,
            "coordinate": res.coordinate,
            "memory_path": str(res.path),
            "archived_path": archived_path,
            "validated": True,
            "dry_run": False,
        }

    if dry_run:
        return _run_regular_promote()
    with file_lock(_source_lock_path(root, src)):
        return _run_regular_promote()


def _build_curated_gitignore(
    sdir: Path,
    root: Path,
    policy: planes.PlanePolicy,
) -> list[str]:
    lines: list[str] = [
        "# SecondBrain curated space .gitignore (generated by curated.init_curated_git)",
        "# Strictly exclude immutable bindings, runtime state, protected zones,",
        "# derived ephemeral views, and large binaries.",
        "",
        "# Dynamic immutable & runtime exclusions (resolved via PlanePolicy & paths)",
    ]

    seen_rules: set[str] = set()

    def _add_rule(rule: str) -> None:
        if rule and rule not in seen_rules:
            seen_rules.add(rule)
            lines.append(rule)

    runtime_dir = writer.load_paths(root)["runtime"].resolve()
    if _is_under(runtime_dir, sdir):
        rel_rt = runtime_dir.relative_to(sdir).as_posix()
        if rel_rt and rel_rt != ".":
            _add_rule(f"{rel_rt}/")
    elif runtime_dir.name:
        _add_rule(f"{runtime_dir.name}/")
        _add_rule(f"**/{runtime_dir.name}/")

    for binding in planes.plane_paths("immutable", policy=policy):
        if _is_under(binding.path, sdir):
            rel = binding.path.relative_to(sdir).as_posix()
            if rel and rel != ".":
                pat = f"{rel}/" if binding.kind == "dir" else rel
                _add_rule(f"/{pat}")
                _add_rule(pat)
        else:
            name = binding.path.name
            if name and name != ".":
                pat = f"{name}/" if binding.kind == "dir" else name
                _add_rule(pat)
                _add_rule(f"**/{pat}")

    lines.extend(["", "# Protected directories & stop-marker paths"])
    for pname in sorted(PROTECTED_DIR_NAMES):
        _add_rule(f"{pname}/")
        _add_rule(f"**/{pname}/")
    for marker in STOP_MARKERS:
        _add_rule(f"*{marker}*")

    lines.extend(["", "# Dynamic ephemeral views inside spaces_dir"])
    for binding in planes.plane_paths("ephemeral", policy=policy):
        if _is_under(binding.path, sdir):
            rel = binding.path.relative_to(sdir).as_posix()
            if rel and rel != ".":
                pat = f"{rel}/" if binding.kind == "dir" else rel
                _add_rule(f"/{pat}")
                _add_rule(pat)

    lines.extend(["", "# Logs, temp files, OS artifacts, and large binaries"])
    for misc in ("*.log", "*.tmp", ".DS_Store", "__pycache__/"):
        _add_rule(misc)
    for ext in _BINARY_EXT_EXCLUDES:
        _add_rule(ext)
    return lines


_GITIGNORE_BEGIN = "# BEGIN secondbrain-curated-gitignore"
_GITIGNORE_END = "# END secondbrain-curated-gitignore"


def _merge_gitignore(existing_text: str, required_lines: list[str]) -> str:
    managed_block = "\n".join([_GITIGNORE_BEGIN, *required_lines, _GITIGNORE_END])
    if not existing_text.strip():
        return managed_block + "\n"

    # Strip any previous managed block so the updated block always sits at the END
    # of .gitignore (overriding any earlier user `!negation` rules).
    preserved: list[str] = []
    in_managed = False
    for line in existing_text.splitlines():
        stripped = line.strip()
        if stripped == _GITIGNORE_BEGIN:
            in_managed = True
            continue
        if stripped == _GITIGNORE_END:
            in_managed = False
            continue
        if not in_managed:
            preserved.append(line)

    user_part = "\n".join(preserved).rstrip("\n")
    if not user_part.strip():
        return managed_block + "\n"
    return user_part + "\n\n" + managed_block + "\n"


def init_curated_git(
    repo_root: Path | None,
    *,
    vault: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Opt-in standalone Git initialization inside ``spaces_dir(root, vault)``."""
    root = repo_root_of(repo_root)
    policy = planes.resolve_planes(root, vault)
    sdir = spaces_dir(root, vault).resolve()

    _assert_writable_target_path(sdir, action="initialize curated git", policy=policy, root=root, vault=vault)

    gitignore_path = sdir / ".gitignore"
    git_dir = sdir / ".git"
    _assert_writable_target_path(
        gitignore_path,
        action="write curated .gitignore",
        policy=policy,
        root=root,
        vault=vault,
    )
    if git_dir.is_symlink():
        raise CuratedError(f"refusing to initialize git with symlinked .git: {git_dir}")

    already_initialized = git_dir.exists()
    required_lines = _build_curated_gitignore(sdir, root, policy)
    existing_gi = ""
    if gitignore_path.is_file():
        existing_gi = _decode_strict_utf8(gitignore_path.read_bytes(), gitignore_path)
    merged_gi = _merge_gitignore(existing_gi, required_lines)

    if dry_run:
        return {
            "ok": True,
            "status": "dry_run",
            "spaces_dir": str(sdir),
            "git_dir": str(git_dir),
            "gitignore_path": str(gitignore_path),
            "already_initialized": already_initialized,
            "gitignore_preview": merged_gi,
            "dry_run": True,
        }

    sdir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(
        gitignore_path,
        merged_gi,
        action="write curated .gitignore",
        policy=policy,
        root=root,
        vault=vault,
    )

    if not already_initialized:
        proc = subprocess.run(
            ["git", "init"],
            cwd=str(sdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise CuratedError(f"git init failed in {sdir}: {detail or proc.returncode}")
        status = "initialized"
    else:
        status = "already_initialized"

    return {
        "ok": True,
        "status": status,
        "spaces_dir": str(sdir),
        "git_dir": str(git_dir),
        "gitignore_path": str(gitignore_path),
        "already_initialized": already_initialized,
        "dry_run": False,
    }
