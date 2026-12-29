"""In-place live-notes mirror space (`02-spaces/state/live-notes/`) + one-way freeze.

Keeps mutable notes (e.g. Apple Notes checklists/drafts) out of the append-only
`01-memory/` ledger by mirroring each upstream note 1-to-1 as:

  <live_notes_dir>/<source_slug>__<id_hash>.md

Hard invariants (pure Python 3.9+ stdlib):
  * Exclusive file lock (`.runtime/locks/live_notes.lock`) + atomic writes
    (`mkstemp` + `fsync` + `os.replace`) for every mutation.
  * Zero disk writes when content, title, and folder are unchanged (and no
    freeze is triggered).
  * Upstream deletions during a full sync (`is_full_sync=True`) NEVER delete
    files physically; notes are atomically soft-archived into
    `<live_notes_dir>/_archived/` with `status: archived` and `archived_at`,
    and automatically restored if they reappear upstream.
  * One-way freeze into append-only `01-memory/` via `writer.append_entry()` +
    `validator.validate_file()` is deterministic and idempotent per
    `content_sha256` (either automatically via `freeze_folders` or explicitly
    via `freeze_live_note`).
  * Protected paths (`is_protected_path`), system trash folders, symlinks, and
    `ai-stop` / do-not-read markers are strictly blocked before write or freeze.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.capture.validator import validate_file
from lever_secondbrain.capture.writer import (
    CaptureEntry,
    append_entry,
    load_paths,
    load_stream_registry,
    sanitize_slug,
)
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import live_notes_dir, memory_dir, repo_root_of
from lever_secondbrain.runtime.privacy import (
    PROTECTED_DIR_NAMES,
    has_stop_marker,
    is_protected_path,
)

SCHEMA_NAME = "sb-live-note-v1"
ARCHIVED_DIRNAME = "_archived"
LOCK_REL = Path(".runtime") / "locks" / "live_notes.lock"
DEFAULT_FREEZE_STREAM = "writing"

_SYSTEM_TRASH_SEGMENTS: frozenset[str] = frozenset({
    "recently deleted",
    "\u6700\u8fd1\u5220\u9664",
})
_STOP_TEXT_RE = re.compile(r"(?:ai-stop|\u7981\u6b62\u8bfb\u53d6)", re.I)
_ID_HASH_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_FM_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


class LiveNoteError(ValueError):
    """Raised when a live-note operation fails validation, privacy, or lookup."""


def lock_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / LOCK_REL


def _now_iso(now: dt.datetime | None = None) -> str:
    cur = now if now is not None else dt.datetime.now().astimezone()
    if cur.tzinfo is None:
        cur = cur.astimezone()
    return cur.isoformat(timespec="seconds")


def _vault_base(root: Path, vault: Path | None) -> Path:
    return vault.resolve() if vault is not None else (root / "vault").resolve()


def _split_folder_segments(folder: str) -> tuple[str, ...]:
    if not folder:
        return ()
    cleaned = folder.encode("utf-8", errors="replace").decode("utf-8")
    return tuple(
        unicodedata.normalize("NFC", seg.strip()).casefold()
        for seg in re.split(r"[/\\]+", cleaned)
        if seg.strip()
    )


def normalize_folder_name(folder: str) -> str:
    """Normalize a folder path to lowercase slash-separated segments."""
    return "/".join(_split_folder_segments(folder))


def normalize_folder_set(folders: Iterable[str] | None) -> set[str]:
    if not folders:
        return set()
    out: set[str] = set()
    for item in folders:
        if isinstance(item, str):
            norm = normalize_folder_name(item)
            if norm:
                out.add(norm)
    return out


def folder_matches_any(norm_folder: str, patterns: set[str]) -> bool:
    if not norm_folder or not patterns:
        return False
    for pattern in patterns:
        if norm_folder == pattern or norm_folder.startswith(pattern + "/"):
            return True
    return False


def _folder_is_blocked(folder: str) -> bool:
    for seg in _split_folder_segments(folder):
        if seg in _SYSTEM_TRASH_SEGMENTS:
            return True
        if seg in PROTECTED_DIR_NAMES:
            return True
        if _STOP_TEXT_RE.search(seg) is not None:
            return True
    cleaned = folder.strip().lstrip("/\\")
    if cleaned and is_protected_path(Path(cleaned)):
        return True
    return False


def _note_is_blocked(folder: str, title: str, body: str) -> bool:
    if _folder_is_blocked(folder):
        return True
    if title and (has_stop_marker(title) or _STOP_TEXT_RE.search(title) is not None):
        return True
    if body and has_stop_marker(body):
        return True
    return False


def _clean_single_line(text: str) -> str:
    cleaned = str(text or "").encode("utf-8", errors="replace").decode("utf-8")
    return " ".join(cleaned.splitlines()).strip()


def _clean_session_label(folder: str) -> str:
    cleaned = _clean_single_line(folder).replace("|", "/").replace("-->", "-")
    return cleaned or "live-notes"


def _compute_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _normalize_id_hash(raw_hash: Any, raw_id: Any) -> str:
    if raw_hash is not None and str(raw_hash).strip():
        cand = str(raw_hash).strip()
        if not _ID_HASH_RE.fullmatch(cand):
            raise LiveNoteError(f"invalid note_id_hash: {cand!r}")
        return cand
    if raw_id is not None and str(raw_id).strip():
        return hashlib.sha256(str(raw_id).strip().encode("utf-8", errors="replace")).hexdigest()[:16]
    raise LiveNoteError("live note requires 'note_id_hash' or 'id'")


def _parse_iso_dt(value: Any, fallback: dt.datetime | None = None) -> dt.datetime:
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = dt.datetime.fromisoformat(text)
            return parsed.astimezone().replace(microsecond=0)
        except ValueError:
            pass
    base = fallback if fallback is not None else dt.datetime.now().astimezone()
    if base.tzinfo is None:
        base = base.astimezone()
    return base.replace(microsecond=0)


def _format_yaml_value(value: str) -> str:
    return json.dumps(str(value or ""), ensure_ascii=False)


def _parse_yaml_scalar(raw: str) -> str:
    val = raw.strip()
    if not val or val in ("null", "~"):
        return ""
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            decoded = json.loads(val)
            return str(decoded) if decoded is not None else ""
        except ValueError:
            return val[1:-1]
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def parse_live_note_text(raw: str) -> tuple[dict[str, str], str]:
    """Parse YAML frontmatter + markdown body from a live-note file."""
    text = raw or ""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text.strip()
    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        m = _FM_KEY_RE.match(line.strip())
        if not m:
            continue
        meta[m.group(1)] = _parse_yaml_scalar(m.group(2))
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def render_live_note(meta: dict[str, str], body: str) -> str:
    """Render deterministic `schema: sb-live-note-v1` YAML frontmatter + body."""
    ordered_keys = (
        "schema",
        "source",
        "note_id_hash",
        "folder",
        "title",
        "created_at",
        "modified_at",
        "content_sha256",
        "status",
        "frozen_coord",
    )
    lines = ["---"]
    emitted: set[str] = set()
    for key in ordered_keys:
        val = meta.get(key, "")
        if key == "schema" and not val:
            val = SCHEMA_NAME
        if key in ("schema", "source", "note_id_hash", "status"):
            lines.append(f"{key}: {val}")
        else:
            lines.append(f"{key}: {_format_yaml_value(val)}")
        emitted.add(key)
    for key in ("frozen_sha256", "archived_at"):
        val = (meta.get(key) or "").strip()
        if val:
            lines.append(f"{key}: {_format_yaml_value(val)}")
            emitted.add(key)
    for key in sorted(meta):
        if key in emitted:
            continue
        val = (meta.get(key) or "").strip()
        if val:
            lines.append(f"{key}: {_format_yaml_value(val)}")
    lines.append("---")
    clean_body = (body or "").strip()
    if clean_body:
        return "\n".join(lines) + "\n\n" + clean_body + "\n"
    return "\n".join(lines) + "\n"


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise LiveNoteError(f"refusing to overwrite symlink: {target.name}")
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _safe_read_note_file(path: Path, base_dir: Path, vault_base: Path) -> str | None:
    if path.is_symlink():
        return None
    if is_protected_path(path, base_dir) or is_protected_path(path, vault_base):
        return None
    try:
        resolved = path.resolve()
        resolved.relative_to(base_dir.resolve())
    except (OSError, ValueError):
        return None
    if is_protected_path(resolved, base_dir) or is_protected_path(resolved, vault_base):
        return None
    if not resolved.is_file():
        return None
    try:
        raw = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if has_stop_marker(raw):
        return None
    return raw


def _ensure_safe_dir(path: Path, vault_base: Path) -> None:
    if path.is_symlink() or is_protected_path(path, vault_base):
        raise LiveNoteError(f"refusing to write into protected or symlinked directory: {path.name}")


def _deterministic_freeze_entry_id(source_slug: str, id_hash: str, content_sha256: str) -> str:
    return f"frozen-{source_slug}-{id_hash}-{content_sha256[:12]}"


def _is_already_frozen(
    meta: dict[str, str],
    content_sha256: str,
    entry_id: str,
    *,
    required_stream_folder: str | None = None,
) -> bool:
    coord = (meta.get("frozen_coord") or "").strip()
    if not coord:
        return False
    if required_stream_folder:
        prefix = f"{required_stream_folder}/"
        if not coord.startswith(prefix):
            return False
    f_sha = (meta.get("frozen_sha256") or "").strip()
    if f_sha:
        return f_sha == content_sha256
    return coord.endswith(f"#{entry_id}") or coord.endswith(f"-{content_sha256[:12]}")


def _rel_to_vault(path: Path, root: Path, vault: Path | None) -> str:
    for base in (_vault_base(root, vault), root.resolve()):
        try:
            return path.resolve().relative_to(base).as_posix()
        except ValueError:
            continue
    return path.name


def _freeze_entry_to_memory(
    *,
    root: Path,
    vault: Path | None,
    source_slug: str,
    id_hash: str,
    folder: str,
    title: str,
    body: str,
    content_sha256: str,
    modified_at: str,
    created_at: str,
    stream: str,
    now: dt.datetime | None = None,
) -> tuple[str, Path, str]:
    """Append a frozen snapshot into 01-memory and validate the target daily file."""
    stream_slug = sanitize_slug(stream, field="stream")
    entry_id = _deterministic_freeze_entry_id(source_slug, id_hash, content_sha256)
    mdir = memory_dir(root, vault)
    if vault is not None and mdir != load_paths(root)["memory"].resolve():
        raise LiveNoteError(
            "--vault override pointing outside repo memory dir is not supported for freeze; use --root instead"
        )
    if is_protected_path(mdir, _vault_base(root, vault)):
        raise LiveNoteError("refusing to freeze into protected memory directory")
    ts = _parse_iso_dt(modified_at or created_at, fallback=now)
    content = (body or "").strip() or title.strip()
    if not content:
        raise LiveNoteError("cannot freeze empty live note")
    if _note_is_blocked(folder, title, content):
        raise LiveNoteError("refusing to freeze protected or ai-stop live note")
    entry = CaptureEntry(
        timestamp=ts,
        source=source_slug,
        role="note",
        content=content,
        kind=stream_slug,
        entry_id=entry_id,
        session=_clean_session_label(folder),
    )
    res = append_entry(entry, repo_root=root)
    _, errs = validate_file(res.path)
    if errs:
        raise LiveNoteError("frozen memory entry failed validation: " + "; ".join(errs))
    return res.coordinate, res.path, res.status


def sync_live_notes(
    repo_root: Path | None,
    notes: Iterable[dict[str, Any]],
    *,
    source: str = "apple-notes",
    is_full_sync: bool = True,
    freeze_folders: Iterable[str] | None = None,
    freeze_stream: str = DEFAULT_FREEZE_STREAM,
    dry_run: bool = False,
    vault: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Synchronize upstream live notes 1-to-1 into `<live_notes_dir>/`.

    Returns a structured summary dictionary with counts:
    ``created``, ``updated``, ``unchanged``, ``archived``, ``restored``,
    ``frozen``, ``skipped_privacy``, ``errors``, ``frozen_coords``.
    """
    root = repo_root_of(repo_root)
    source_slug = sanitize_slug(source or "apple-notes", field="source")
    freeze_stream_slug = sanitize_slug(freeze_stream or DEFAULT_FREEZE_STREAM, field="freeze_stream")
    freeze_set = normalize_folder_set(freeze_folders)
    vault_base = _vault_base(root, vault)
    active_dir = live_notes_dir(root, vault)
    archived_dir = active_dir / ARCHIVED_DIRNAME
    now_iso = _now_iso(now)

    _ensure_safe_dir(active_dir, vault_base)
    _ensure_safe_dir(archived_dir, vault_base)

    # Normalize & deduplicate incoming notes before acquiring any lock.
    normalized: dict[str, dict[str, str]] = {}
    skipped_privacy = 0
    errors: list[str] = []

    for idx, raw in enumerate(notes, start=1):
        if not isinstance(raw, dict):
            errors.append(f"live_notes[{idx}]: note entry must be a dict")
            continue
        item_source_raw = str(raw.get("source") or source_slug).strip()
        try:
            item_source = sanitize_slug(item_source_raw or source_slug, field="source")
        except ValueError as exc:
            errors.append(f"live_notes[{idx}]: {exc}")
            continue
        try:
            id_hash = _normalize_id_hash(raw.get("note_id_hash"), raw.get("id") or raw.get("note_id"))
        except LiveNoteError as exc:
            errors.append(f"live_notes[{idx}]: {exc}")
            continue

        folder = _clean_single_line(str(raw.get("folder") or "Notes")) or "Notes"
        title = _clean_single_line(str(raw.get("title") or ""))
        body = str(raw.get("content") if raw.get("content") is not None else raw.get("body") or "")
        body = body.encode("utf-8", errors="replace").decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").strip()

        if _note_is_blocked(folder, title, body):
            skipped_privacy += 1
            continue
        if not body and not title:
            continue
        if not body:
            body = title
        if not title:
            title = body.splitlines()[0].strip()[:120] or id_hash

        content_sha = _compute_sha256(body)
        mod_iso = _clean_single_line(str(raw.get("modified_at") or "")) or now_iso
        cre_iso = _clean_single_line(str(raw.get("created_at") or "")) or mod_iso
        filename = f"{item_source}__{id_hash}.md"

        normalized[filename] = {
            "filename": filename,
            "source": item_source,
            "note_id_hash": id_hash,
            "folder": folder,
            "title": title,
            "created_at": cre_iso,
            "modified_at": mod_iso,
            "content_sha256": content_sha,
            "body": body,
        }

    counts = {
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "archived": 0,
        "restored": 0,
        "frozen": 0,
        "skipped_privacy": skipped_privacy,
    }
    frozen_coords: list[str] = []

    def _run_sync() -> None:
        if not dry_run:
            active_dir.mkdir(parents=True, exist_ok=True)
            _ensure_safe_dir(active_dir, vault_base)

        seen_for_source: set[str] = set()
        for filename in sorted(normalized):
            item = normalized[filename]
            if item["source"] == source_slug:
                seen_for_source.add(filename)

            active_file = active_dir / filename
            archived_file = archived_dir / filename

            if active_file.is_symlink() or archived_file.is_symlink():
                counts["skipped_privacy"] += 1
                continue

            prev_meta: dict[str, str] = {}
            existed_active = active_file.is_file()
            existed_archived = (not existed_active) and archived_file.is_file()

            if existed_active:
                raw_prev = _safe_read_note_file(active_file, active_dir, vault_base)
                if raw_prev is None:
                    counts["skipped_privacy"] += 1
                    continue
                prev_meta, _ = parse_live_note_text(raw_prev)
            elif existed_archived:
                raw_prev = _safe_read_note_file(archived_file, archived_dir, vault_base)
                if raw_prev is None:
                    counts["skipped_privacy"] += 1
                    continue
                prev_meta, _ = parse_live_note_text(raw_prev)

            frozen_coord = (prev_meta.get("frozen_coord") or "").strip()
            frozen_sha = (prev_meta.get("frozen_sha256") or "").strip()
            entry_id = _deterministic_freeze_entry_id(
                item["source"], item["note_id_hash"], item["content_sha256"]
            )
            norm_folder = normalize_folder_name(item["folder"])
            should_freeze = bool(
                freeze_set
                and folder_matches_any(norm_folder, freeze_set)
                and not _is_already_frozen(prev_meta, item["content_sha256"], entry_id)
            )

            unchanged_active = (
                existed_active
                and prev_meta.get("status", "active") == "active"
                and prev_meta.get("content_sha256") == item["content_sha256"]
                and prev_meta.get("title") == item["title"]
                and prev_meta.get("folder") == item["folder"]
                and not should_freeze
            )
            if unchanged_active:
                counts["unchanged"] += 1
                continue

            created_at = item["created_at"] or (prev_meta.get("created_at") or "").strip() or item["modified_at"]

            if should_freeze:
                if dry_run:
                    counts["frozen"] += 1
                else:
                    try:
                        coord, _mem_path, _st = _freeze_entry_to_memory(
                            root=root,
                            vault=vault,
                            source_slug=item["source"],
                            id_hash=item["note_id_hash"],
                            folder=item["folder"],
                            title=item["title"],
                            body=item["body"],
                            content_sha256=item["content_sha256"],
                            modified_at=item["modified_at"],
                            created_at=created_at,
                            stream=freeze_stream_slug,
                            now=now,
                        )
                        frozen_coord = coord
                        frozen_sha = item["content_sha256"]
                        frozen_coords.append(coord)
                        counts["frozen"] += 1
                    except (LiveNoteError, ValueError, OSError) as exc:
                        errors.append(f"{filename}: freeze failed ({exc})")
                        continue

            new_meta: dict[str, str] = {
                "schema": SCHEMA_NAME,
                "source": item["source"],
                "note_id_hash": item["note_id_hash"],
                "folder": item["folder"],
                "title": item["title"],
                "created_at": created_at,
                "modified_at": item["modified_at"],
                "content_sha256": item["content_sha256"],
                "status": "active",
                "frozen_coord": frozen_coord,
            }
            if frozen_sha:
                new_meta["frozen_sha256"] = frozen_sha

            rendered = render_live_note(new_meta, item["body"])
            if not dry_run:
                _atomic_write_text(active_file, rendered)
                if existed_archived:
                    try:
                        archived_file.unlink()
                    except OSError:
                        pass

            if existed_archived:
                counts["restored"] += 1
            elif existed_active:
                counts["updated"] += 1
            else:
                counts["created"] += 1

        # Soft-archive disappeared notes for this source ONLY on clean full sync.
        if is_full_sync and not errors and active_dir.is_dir():
            prefix = f"{source_slug}__"
            for child in sorted(active_dir.iterdir()):
                if not child.is_file() or child.is_symlink() or child.suffix != ".md":
                    continue
                if not child.name.startswith(prefix):
                    continue
                if child.name in seen_for_source:
                    continue
                raw_old = _safe_read_note_file(child, active_dir, vault_base)
                if raw_old is None:
                    continue
                old_meta, old_body = parse_live_note_text(raw_old)
                if old_meta.get("schema") and old_meta.get("schema") != SCHEMA_NAME:
                    continue
                if not dry_run:
                    arch_meta = dict(old_meta)
                    arch_meta.setdefault("schema", SCHEMA_NAME)
                    arch_meta.setdefault("source", source_slug)
                    arch_meta["status"] = "archived"
                    arch_meta["archived_at"] = now_iso
                    arch_target = archived_dir / child.name
                    _ensure_safe_dir(archived_dir, vault_base)
                    _atomic_write_text(arch_target, render_live_note(arch_meta, old_body))
                    child.unlink()
                counts["archived"] += 1

    if dry_run:
        _run_sync()
    else:
        with file_lock(lock_path(root)):
            _run_sync()

    return {
        "dir": str(active_dir),
        "source": source_slug,
        "dry_run": dry_run,
        "is_full_sync": is_full_sync,
        **counts,
        "frozen_coords": frozen_coords,
        "errors": errors,
        "ok": not errors,
    }


def _iter_live_note_files(
    directory: Path,
    vault_base: Path,
    *,
    include_archived: bool = False,
) -> list[tuple[Path, str]]:
    """Return ``[(path, zone)]`` where zone is ``'active'`` or ``'archived'``."""
    out: list[tuple[Path, str]] = []
    if not directory.is_dir() or directory.is_symlink() or is_protected_path(directory, vault_base):
        return out
    for child in sorted(directory.iterdir()):
        if child.name.startswith(".") or child.is_symlink() or not child.is_file() or child.suffix != ".md":
            continue
        if is_protected_path(child, directory) or is_protected_path(child, vault_base):
            continue
        out.append((child, "active"))
    if include_archived:
        arch = directory / ARCHIVED_DIRNAME
        if arch.is_dir() and not arch.is_symlink() and not is_protected_path(arch, vault_base):
            for child in sorted(arch.iterdir()):
                if child.name.startswith(".") or child.is_symlink() or not child.is_file() or child.suffix != ".md":
                    continue
                if is_protected_path(child, arch) or is_protected_path(child, vault_base):
                    continue
                out.append((child, "archived"))
    return out


def list_live_notes(
    repo_root: Path | None = None,
    *,
    include_archived: bool = False,
    folder: str | None = None,
    source: str | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    """Read-only listing of live notes (active by default; `--all` includes `_archived/`)."""
    root = repo_root_of(repo_root)
    vault_base = _vault_base(root, vault)
    lndir = live_notes_dir(root, vault)
    folder_filter = normalize_folder_set([folder]) if folder and folder.strip() else set()
    source_filter = source.strip().lower() if source and source.strip() else None

    items: list[dict[str, Any]] = []
    active_count = 0
    archived_count = 0

    for path, zone in _iter_live_note_files(lndir, vault_base, include_archived=include_archived):
        base_dir = lndir if zone == "active" else (lndir / ARCHIVED_DIRNAME)
        raw = _safe_read_note_file(path, base_dir, vault_base)
        if raw is None:
            continue
        meta, body = parse_live_note_text(raw)
        note_folder = meta.get("folder") or ""
        note_title = meta.get("title") or path.stem
        if _note_is_blocked(note_folder, note_title, body):
            continue
        status_val = (meta.get("status") or ("archived" if zone == "archived" else "active")).strip().lower()
        if zone == "active" and status_val == "archived" and not include_archived:
            continue
        note_source = (meta.get("source") or "").strip()
        if source_filter and note_source.lower() != source_filter:
            continue
        if folder_filter and not folder_matches_any(normalize_folder_name(note_folder), folder_filter):
            continue
        if status_val == "archived" or zone == "archived":
            archived_count += 1
        else:
            active_count += 1
        row: dict[str, Any] = {
            "source": note_source,
            "note_id_hash": meta.get("note_id_hash") or "",
            "folder": note_folder,
            "title": note_title,
            "created_at": meta.get("created_at") or "",
            "modified_at": meta.get("modified_at") or "",
            "content_sha256": meta.get("content_sha256") or _compute_sha256(body),
            "status": status_val,
            "frozen_coord": meta.get("frozen_coord") or "",
            "file": path.name,
            "path": _rel_to_vault(path, root, vault),
        }
        if meta.get("archived_at"):
            row["archived_at"] = meta["archived_at"]
        items.append(row)

    items.sort(key=lambda r: (r["modified_at"], r["file"]), reverse=True)
    return {
        "dir": str(lndir),
        "exists": lndir.is_dir(),
        "count": len(items),
        "active_count": active_count,
        "archived_count": archived_count,
        "notes": items,
    }


def live_notes_status(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
) -> dict[str, Any]:
    """Read-only summary status for the live-notes mirror space."""
    rep = list_live_notes(repo_root, include_archived=True, vault=vault)
    notes = rep["notes"]
    frozen_count = sum(1 for n in notes if n.get("frozen_coord"))
    sources: dict[str, int] = {}
    for n in notes:
        if n.get("status") != "archived":
            src = n.get("source") or "unknown"
            sources[src] = sources.get(src, 0) + 1
    return {
        "dir": rep["dir"],
        "exists": rep["exists"],
        "active": rep["active_count"],
        "archived": rep["archived_count"],
        "frozen": frozen_count,
        "sources": dict(sorted(sources.items())),
    }


def _resolve_note_ref(
    lndir: Path,
    vault_base: Path,
    note_ref: str,
) -> tuple[Path, str]:
    """Locate a single live note by filename, stem, note_id_hash (or unique prefix), or safe path."""
    ref = (note_ref or "").strip()
    if not ref:
        raise LiveNoteError("note reference must not be empty")
    if not lndir.is_dir() or lndir.is_symlink() or is_protected_path(lndir, vault_base):
        raise LiveNoteError(f"live notes directory does not exist: {lndir}")

    candidates = _iter_live_note_files(lndir, vault_base, include_archived=True)

    # 1. Exact path / filename / stem match (active first, then archived).
    ref_path = Path(ref)
    for path, zone in candidates:
        if path.name == ref or path.stem == ref:
            return path, zone
        try:
            if ref_path.is_absolute() and path.resolve() == ref_path.resolve():
                return path, zone
        except OSError:
            pass
        if "/" in ref or "\\" in ref:
            rel_posix = path.relative_to(lndir).as_posix()
            if rel_posix == ref.replace("\\", "/").lstrip("./"):
                return path, zone

    # 2. Exact `note_id_hash` match or unique prefix match.
    exact_hash_matches: list[tuple[Path, str]] = []
    prefix_matches: list[tuple[Path, str]] = []
    ref_low = ref.lower()
    for path, zone in candidates:
        base_dir = lndir if zone == "active" else (lndir / ARCHIVED_DIRNAME)
        raw = _safe_read_note_file(path, base_dir, vault_base)
        if raw is None:
            continue
        meta, _ = parse_live_note_text(raw)
        nid = (meta.get("note_id_hash") or "").strip()
        if not nid and "__" in path.stem:
            nid = path.stem.split("__", 1)[1]
        if nid.lower() == ref_low:
            exact_hash_matches.append((path, zone))
        elif nid.lower().startswith(ref_low) or path.stem.lower().startswith(ref_low):
            prefix_matches.append((path, zone))

    if len(exact_hash_matches) == 1:
        return exact_hash_matches[0]
    if len(exact_hash_matches) > 1:
        names = ", ".join(p.name for p, _ in exact_hash_matches)
        raise LiveNoteError(f"ambiguous note reference {note_ref!r}; matches: {names}")
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    if len(prefix_matches) > 1:
        names = ", ".join(p.name for p, _ in prefix_matches)
        raise LiveNoteError(f"ambiguous note reference {note_ref!r}; matches: {names}")
    raise LiveNoteError(f"live note not found: {note_ref!r}")


def freeze_live_note(
    repo_root: Path | None,
    note_ref: str,
    *,
    stream: str = DEFAULT_FREEZE_STREAM,
    dry_run: bool = False,
    vault: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Explicitly freeze a single live note into append-only `01-memory/` (idempotent)."""
    root = repo_root_of(repo_root)
    stream_slug = sanitize_slug(stream or DEFAULT_FREEZE_STREAM, field="stream")
    vault_base = _vault_base(root, vault)
    lndir = live_notes_dir(root, vault)
    _ensure_safe_dir(lndir, vault_base)

    def _run_freeze() -> dict[str, Any]:
        target_path, zone = _resolve_note_ref(lndir, vault_base, note_ref)
        base_dir = lndir if zone == "active" else (lndir / ARCHIVED_DIRNAME)
        if target_path.is_symlink() or is_protected_path(target_path, base_dir) or is_protected_path(target_path, vault_base):
            raise LiveNoteError(f"refusing to freeze protected or symlinked note: {target_path.name}")
        try:
            raw = target_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise LiveNoteError(f"cannot read live note {target_path.name}: {exc}") from exc
        if has_stop_marker(raw):
            raise LiveNoteError(f"refusing to freeze note with ai-stop marker: {target_path.name}")

        meta, body = parse_live_note_text(raw)
        folder = meta.get("folder") or "Notes"
        title = meta.get("title") or target_path.stem
        if _note_is_blocked(folder, title, body):
            raise LiveNoteError(f"refusing to freeze protected or ai-stop note: {target_path.name}")

        source_raw = meta.get("source") or (target_path.stem.split("__", 1)[0] if "__" in target_path.stem else "live-notes")
        source_slug = sanitize_slug(source_raw, field="source")
        raw_hash = meta.get("note_id_hash") or (target_path.stem.split("__", 1)[1] if "__" in target_path.stem else None)
        id_hash = _normalize_id_hash(raw_hash, target_path.stem)
        content = body.strip() or title.strip()
        if not content:
            raise LiveNoteError(f"cannot freeze empty live note: {target_path.name}")
        content_sha = _compute_sha256(content)
        entry_id = _deterministic_freeze_entry_id(source_slug, id_hash, content_sha)

        mdir = memory_dir(root, vault)
        registry = load_stream_registry(mdir, root)
        target_stream_folder = registry.get(stream_slug, stream_slug)

        if _is_already_frozen(meta, content_sha, entry_id, required_stream_folder=target_stream_folder):
            return {
                "status": "already_frozen",
                "note_id_hash": id_hash,
                "source": source_slug,
                "folder": folder,
                "title": title,
                "stream": stream_slug,
                "entry_id": entry_id,
                "coordinate": meta.get("frozen_coord") or "",
                "path": _rel_to_vault(target_path, root, vault),
                "validated": True,
                "dry_run": dry_run,
            }

        if dry_run:
            return {
                "status": "dry_run",
                "note_id_hash": id_hash,
                "source": source_slug,
                "folder": folder,
                "title": title,
                "stream": stream_slug,
                "entry_id": entry_id,
                "coordinate": None,
                "path": _rel_to_vault(target_path, root, vault),
                "validated": False,
                "dry_run": True,
            }

        coord, mem_path, write_status = _freeze_entry_to_memory(
            root=root,
            vault=vault,
            source_slug=source_slug,
            id_hash=id_hash,
            folder=folder,
            title=title,
            body=content,
            content_sha256=content_sha,
            modified_at=meta.get("modified_at") or "",
            created_at=meta.get("created_at") or "",
            stream=stream_slug,
            now=now,
        )
        updated_meta = dict(meta)
        updated_meta.setdefault("schema", SCHEMA_NAME)
        updated_meta["source"] = source_slug
        updated_meta["note_id_hash"] = id_hash
        updated_meta["folder"] = folder
        updated_meta["title"] = title
        updated_meta["content_sha256"] = content_sha
        updated_meta.setdefault("status", "archived" if zone == "archived" else "active")
        updated_meta["frozen_coord"] = coord
        updated_meta["frozen_sha256"] = content_sha
        _atomic_write_text(target_path, render_live_note(updated_meta, content))

        return {
            "status": "frozen" if write_status == "written" else "already_frozen",
            "note_id_hash": id_hash,
            "source": source_slug,
            "folder": folder,
            "title": title,
            "stream": stream_slug,
            "entry_id": entry_id,
            "coordinate": coord,
            "memory_path": str(mem_path),
            "path": _rel_to_vault(target_path, root, vault),
            "validated": True,
            "dry_run": False,
        }

    if dry_run:
        return _run_freeze()
    with file_lock(lock_path(root)):
        return _run_freeze()
