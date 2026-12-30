"""Curated plane protection, controlled promotion to immutable, and opt-in Git init.

Pure Python 3.9+ stdlib. Provides:
  * ``promote_to_immutable(...)``: controlled one-way append from ``curated`` or
    ``ephemeral`` files into append-only ``01-memory`` (delegating to
    ``live_notes.freeze_live_note`` for ``sb-live-note-v1`` files, or appending
    via ``writer.append_entry`` + ``validator.validate_file``).
  * ``init_curated_git(...)``: opt-in standalone Git initialization inside
    ``spaces_dir`` with a strict ``.gitignore`` excluding ``01-memory/``,
    ``00-principles/``, ``.runtime/``, protected directory names, derived
    ephemeral views, and large binary extensions. Never auto-enabled.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

from lever_secondbrain.capture import validator, writer
from lever_secondbrain.runtime import planes
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import (
    live_notes_dir,
    memory_dir,
    principles_dir,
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

_PROMOTE_MARKER_RE = re.compile(r"^<!--\s*sb-promoted:\s*[^>\n]+-->\s*\n?", re.M)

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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise CuratedError(f"refusing to overwrite symlink: {path}")
    content = text if text.endswith("\n") else text + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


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


def _annotate_promoted_link(src: Path, raw_text: str, coordinate: str) -> None:
    cleaned = _PROMOTE_MARKER_RE.sub("", raw_text)
    marker = f"<!-- sb-promoted: {coordinate} -->"
    lines = cleaned.splitlines()
    if lines and lines[0].strip() == "---":
        end_idx: int | None = None
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                end_idx = idx
                break
        if end_idx is not None:
            head = "\n".join(lines[: end_idx + 1])
            tail = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
            updated = f"{head}\n{marker}\n" + (f"\n{tail}\n" if tail else "")
            _atomic_write_text(src, updated)
            return
    body = cleaned.lstrip("\n")
    updated = f"{marker}\n" + (f"\n{body}" if body else "")
    _atomic_write_text(src, updated)


def _archive_promoted_file(
    src: Path,
    raw_text: str,
    *,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> Path:
    if src.parent.name == live_notes.ARCHIVED_DIRNAME:
        return src
    arch_dir = src.parent / live_notes.ARCHIVED_DIRNAME
    if arch_dir.is_symlink() or is_protected_path(arch_dir, policy.vault_dir) or is_protected_path(arch_dir, root):
        raise CuratedError(f"refusing to archive into protected or symlinked directory: {arch_dir}")
    planes.assert_not_immutable(arch_dir, action="archive promoted file", policy=policy, repo_root=root, vault=vault)

    target = arch_dir / src.name
    if target.exists() or target.is_symlink():
        digest = hashlib.sha256(raw_text.encode("utf-8", errors="replace")).hexdigest()[:8]
        target = arch_dir / f"{src.stem}__{digest}{src.suffix}"
    _atomic_write_text(target, raw_text)
    src.unlink()
    return target


def _archive_live_note_file(
    src: Path,
    *,
    policy: planes.PlanePolicy,
    root: Path,
    vault: Path | None,
) -> Path:
    lndir = live_notes_dir(root, vault).resolve()
    arch_dir = lndir / live_notes.ARCHIVED_DIRNAME
    if src.parent.resolve() == arch_dir.resolve():
        return src
    planes.assert_not_immutable(arch_dir, action="archive live note", policy=policy, repo_root=root, vault=vault)
    raw = src.read_text(encoding="utf-8", errors="replace")
    meta, body = live_notes.parse_live_note_text(raw)
    meta = dict(meta)
    meta["status"] = "archived"
    meta["archived_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    target = arch_dir / src.name
    _atomic_write_text(target, live_notes.render_live_note(meta, body))
    src.unlink()
    return target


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

    try:
        raw_text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise CuratedError(f"cannot read source file {src}: {exc}") from exc

    if has_stop_marker(raw_text):
        raise CuratedError(f"refusing to promote stop-marked file: {source_path}")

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

    # Delegate sb-live-note-v1 files inside live_notes_dir to live_notes.freeze_live_note.
    fm_meta, _ = live_notes.parse_live_note_text(raw_text)
    lndir = live_notes_dir(root, vault).resolve()
    if fm_meta.get("schema") == live_notes.SCHEMA_NAME and _is_under(src.resolve(), lndir):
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

        archived_path: str | None = None
        if not dry_run and post_action == "archive":
            with file_lock(live_notes.lock_path(root)):
                if src.is_file():
                    arch_target = _archive_live_note_file(src, policy=policy, root=root, vault=vault)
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

    content = raw_text.strip()
    if not content:
        raise CuratedError(f"cannot promote empty file: {rel_path}")

    content_sha = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
    path_sha = hashlib.sha256(rel_path.encode("utf-8", errors="replace")).hexdigest()[:8]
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
    _, errs = validator.validate_file(res.path)
    if errs:
        raise CuratedError("promoted memory entry failed validation: " + "; ".join(errs))

    archived_path = None
    if post_action == "link":
        _annotate_promoted_link(src, raw_text, res.coordinate)
    elif post_action == "archive":
        arch_target = _archive_promoted_file(src, raw_text, policy=policy, root=root, vault=vault)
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


def _build_curated_gitignore(
    sdir: Path,
    root: Path,
    vault: Path | None,
    policy: planes.PlanePolicy,
) -> list[str]:
    lines: list[str] = [
        "# SecondBrain curated space .gitignore (generated by curated.init_curated_git)",
        "# Strictly exclude immutable ground truth, runtime state, protected zones,",
        "# derived ephemeral views, and large binaries.",
        "",
        "# Core immutable & runtime directories (never tracked in curated git)",
    ]

    mem_name = memory_dir(root, vault).name
    prin_name = principles_dir(root, vault).name
    core_dir_names: list[str] = []
    for name in ("01-memory", mem_name, "00-principles", prin_name, ".runtime"):
        if name and name not in core_dir_names:
            core_dir_names.append(name)
    for name in core_dir_names:
        lines.append(f"{name}/")
        lines.append(f"**/{name}/")

    lines.extend(["", "# Protected directories & stop-marker paths"])
    for pname in sorted(PROTECTED_DIR_NAMES):
        lines.append(f"{pname}/")
        lines.append(f"**/{pname}/")
    for marker in STOP_MARKERS:
        lines.append(f"*{marker}*")

    lines.extend(["", "# Derived ephemeral views inside spaces_dir"])
    ephemeral_patterns: list[str] = []
    for binding in planes.plane_paths("ephemeral", policy=policy):
        if _is_under(binding.path, sdir):
            rel = binding.path.relative_to(sdir).as_posix()
            if rel and rel != ".":
                pat = f"{rel}/" if binding.kind == "dir" else rel
                if pat not in ephemeral_patterns:
                    ephemeral_patterns.append(pat)
    for fallback_pat in (
        "state/daily/",
        "state/timeline/",
        "state/event-index.md",
        "state/hot-memory.md",
        "cognition/topic-index.md",
    ):
        if fallback_pat not in ephemeral_patterns:
            ephemeral_patterns.append(fallback_pat)
    lines.extend(ephemeral_patterns)

    lines.extend(["", "# Logs, temp files, OS artifacts, and large binaries"])
    lines.extend([
        "*.log",
        "*.tmp",
        ".DS_Store",
        "__pycache__/",
    ])
    lines.extend(_BINARY_EXT_EXCLUDES)
    return lines


def _merge_gitignore(existing_text: str, required_lines: list[str]) -> str:
    if not existing_text.strip():
        return "\n".join(required_lines) + "\n"
    existing_set = {ln.strip() for ln in existing_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")}
    additions = [
        ln for ln in required_lines
        if ln.strip() and not ln.lstrip().startswith("#") and ln.strip() not in existing_set
    ]
    if not additions:
        return existing_text if existing_text.endswith("\n") else existing_text + "\n"
    base = existing_text.rstrip("\n")
    return base + "\n\n# Added by curated.init_curated_git\n" + "\n".join(additions) + "\n"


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

    if sdir.is_symlink():
        raise CuratedError(f"refusing to initialize git on symlinked spaces_dir: {sdir}")
    if is_protected_path(sdir, policy.vault_dir) or is_protected_path(sdir, root):
        raise CuratedError(f"refusing to initialize git on protected spaces_dir: {sdir}")
    planes.assert_not_immutable(sdir, action="initialize curated git", policy=policy, repo_root=root, vault=vault)

    gitignore_path = sdir / ".gitignore"
    git_dir = sdir / ".git"
    already_initialized = git_dir.exists()
    required_lines = _build_curated_gitignore(sdir, root, vault, policy)
    existing_gi = gitignore_path.read_text(encoding="utf-8", errors="replace") if gitignore_path.is_file() else ""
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
    _atomic_write_text(gitignore_path, merged_gi)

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
