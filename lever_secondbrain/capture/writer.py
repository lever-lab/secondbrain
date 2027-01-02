"""Single append-only ingestion socket for 01-memory (sb-mem-v2).

Supports built-in streams (dialogue -> dialogue/, note -> notes/) and extensible
user-defined DIY streams via local vault/01-memory/streams.toml or explicit stream_dir.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import errno
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Literal

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.toml_compat import load_toml_file

_LOGGER = logging.getLogger(__name__)

EntryRole = Literal["user", "assistant", "note", "import", "record"]

# Four core text & index streams, built in out of the box.
# Declared once in lever_secondbrain/paths.toml [streams]; local vault/01-memory/streams.toml
# adds on-demand personal DIY streams (health, device, schedule, finance, etc.).
FALLBACK_STREAMS: dict[str, str] = {
    "dialogue": "dialogue",
    "note": "notes",
    "writing": "writings",
    "reference": "references",
}
DEFAULT_STREAM_ROLES: dict[str, EntryRole] = {
    "note": "note",
    "writing": "note",
    "reference": "import",
}
CORE_KINDS = frozenset({"dialogue", "note"})


def _read_toml(path: Path, *, required: bool = False) -> dict:
    try:
        os.lstat(path)
    except FileNotFoundError as exc:
        if required:
            raise FileNotFoundError(
                errno.ENOENT,
                f"required path config file not found: {path}",
            ) from exc
        return {}
    except PermissionError as exc:
        raise PermissionError(
            exc.errno or errno.EACCES,
            f"cannot access path config file {path}: {exc.strerror or exc}",
        ) from exc
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"cannot access path config file {path}: {exc.strerror or exc}",
        ) from exc
    try:
        return load_toml_file(path)
    except PermissionError as exc:
        raise PermissionError(
            exc.errno or errno.EACCES,
            f"cannot read path config file {path}: {exc.strerror or exc}",
        ) from exc
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"cannot read path config file {path}: {exc.strerror or exc}",
        ) from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot parse path config file {path}: {exc}") from exc


def load_paths_config(repo_root: Path | None = None) -> dict:
    """lever_secondbrain/paths.toml merged with optional local .runtime/paths.local.toml (per section)."""
    from lever_secondbrain.runtime.paths import repo_root_of

    root = repo_root_of(repo_root)
    paths_toml = root / "lever_secondbrain" / "paths.toml"
    try:
        os.lstat(paths_toml)
    except FileNotFoundError:
        pkg_paths = Path(__file__).resolve().parents[1] / "paths.toml"
        if pkg_paths.is_file():
            paths_toml = pkg_paths
    except PermissionError as exc:
        raise PermissionError(
            exc.errno or errno.EACCES,
            f"cannot access path config file {paths_toml}: {exc.strerror or exc}",
        ) from exc
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"cannot access path config file {paths_toml}: {exc.strerror or exc}",
        ) from exc
    cfg = _read_toml(paths_toml, required=True)
    local = _read_toml(root / ".runtime" / "paths.local.toml", required=False)
    for section, values in local.items():
        if isinstance(values, dict):
            merged = dict(cfg.get(section, {})) if isinstance(cfg.get(section), dict) else {}
            merged.update(values)
            cfg[section] = merged
    return cfg


def load_builtin_streams(repo_root: Path | None = None) -> dict[str, str]:
    declared = load_paths_config(repo_root).get("streams", {})
    streams = {
        k: v for k, v in declared.items() if isinstance(k, str) and isinstance(v, str)
    } if isinstance(declared, dict) else {}
    return streams or dict(FALLBACK_STREAMS)


VALID_ROLES = {"user", "assistant", "note", "import", "record"}
ID_LINE_RE = re.compile(
    r"^## \[\d{2}:\d{2}\] (?:user|assistant|note|import|record) · id:([^\s]+)\s*$"
)
COLLIDING_BODY_LINE_RE = re.compile(
    r"^\\*## \[\d{2}:\d{2}\] (?:user|assistant|note|import|record) · id:[^\s]+\s*$"
)
ESCAPED_BODY_LINE_RE = re.compile(
    r"^\\(\\*## \[\d{2}:\d{2}\] (?:user|assistant|note|import|record) · id:[^\s]+\s*)$"
)
SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9\u4e00-\u9fff._-]+")


def escape_entry_body(body: str) -> str:
    """Bijectively escape body lines that collide with the canonical entry heading.

    Normalizes CRLF and bare CR to LF before line splitting so bare CR can never
    smuggle a canonical entry heading; preserves U+2028/U+2029/U+0085 verbatim.
    Stateless per line so unclosed Markdown fences in one entry can never swallow
    subsequent entry headers in the same daily archive.
    """
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(
        ("\\" + line) if COLLIDING_BODY_LINE_RE.match(line) else line
        for line in normalized.split("\n")
    )


def unescape_entry_body(body: str) -> str:
    """Inverse of escape_entry_body(); restores original bytes losslessly."""
    out: list[str] = []
    for line in body.split("\n"):
        m = ESCAPED_BODY_LINE_RE.match(line)
        out.append(m.group(1) if m else line)
    return "\n".join(out)


def format_entry_ts(ts: dt.datetime) -> str:
    """Format second-precision ISO-8601 timestamp with local timezone offset."""
    if ts.tzinfo is not None:
        return ts.isoformat(timespec="seconds")
    return ts.astimezone().isoformat(timespec="seconds")


@dataclasses.dataclass(frozen=True)
class CaptureEntry:
    timestamp: dt.datetime
    source: str
    role: EntryRole | None
    content: str
    kind: str = "dialogue"
    entry_id: str | None = None
    origin: str | None = None
    stream_dir: str | None = None
    session: str | None = None
    machine_id: str | None = None


@dataclasses.dataclass(frozen=True)
class WriteResult:
    status: Literal["written", "duplicate"]
    path: Path
    entry_id: str
    coordinate: str


def default_repo_root() -> Path:
    from lever_secondbrain.runtime.paths import repo_root_of

    return repo_root_of(None)


def load_paths(repo_root: Path | None = None) -> dict[str, Path]:
    root = (repo_root or default_repo_root()).resolve()
    cfg = load_paths_config(root)
    text_cfg = cfg.get("text")
    runtime_cfg = cfg.get("runtime")
    if not isinstance(text_cfg, dict) or not isinstance(runtime_cfg, dict):
        raise ValueError(
            f"invalid path config for {root}: missing required [text] or [runtime] section"
        )
    missing = [
        f"text.{k}" for k in ("vault", "memory") if not text_cfg.get(k)
    ] + [
        f"runtime.{k}" for k in ("root", "cursors", "logs", "cache") if not runtime_cfg.get(k)
    ]
    if missing:
        raise ValueError(
            f"invalid path config for {root}: missing required key(s): {', '.join(missing)}"
        )
    return {
        "root": root,
        "vault": root / text_cfg["vault"],
        "memory": root / text_cfg["memory"],
        "runtime": root / runtime_cfg["root"],
        "cursors": root / runtime_cfg["cursors"],
        "logs": root / runtime_cfg["logs"],
        "cache": root / runtime_cfg["cache"],
    }


def _root_for_memory_dir(memory_dir: Path) -> Path | None:
    """Best-effort repo root for callers that only know the memory directory."""
    for candidate in [memory_dir, *memory_dir.parents]:
        if (candidate / "lever_secondbrain" / "paths.toml").is_file():
            return candidate
    return None


def load_stream_configs(
    memory_dir: Path, repo_root: Path | None = None
) -> dict[str, dict[str, str | None]]:
    """Load built-in streams merged with optional local DIY streams.toml.

    In ``streams.toml`` under ``[streams]``, each entry may be either:
    - shorthand string: ``health = "health"``
    - table with optional default role: ``[streams.health]`` with ``dir = "health"``
      and optional ``default_role = "record"``.
    """
    builtin = load_builtin_streams(repo_root if repo_root is not None else _root_for_memory_dir(memory_dir))
    configs: dict[str, dict[str, str | None]] = {
        key: {"dir": folder, "default_role": DEFAULT_STREAM_ROLES.get(key)}
        for key, folder in builtin.items()
    }
    custom_toml = memory_dir / "streams.toml"
    if custom_toml.is_file():
        data = load_toml_file(custom_toml)
        raw_streams = data.get("streams", {})
        if isinstance(raw_streams, dict):
            for key, spec in raw_streams.items():
                if not isinstance(key, str):
                    continue
                k = sanitize_slug(key, field="stream key")
                if isinstance(spec, str):
                    fld = sanitize_slug(spec, field="stream folder")
                    prev_role = configs.get(k, {}).get("default_role")
                    configs[k] = {"dir": fld, "default_role": prev_role}
                elif isinstance(spec, dict):
                    raw_dir = spec.get("dir") if spec.get("dir") is not None else spec.get("folder")
                    fld = sanitize_slug(str(raw_dir) if raw_dir else k, field="stream folder")
                    prev_role = configs.get(k, {}).get("default_role")
                    raw_role = spec.get("default_role")
                    default_role: str | None = prev_role
                    if raw_role is not None:
                        if isinstance(raw_role, str) and raw_role.strip() in VALID_ROLES:
                            default_role = raw_role.strip()
                    configs[k] = {"dir": fld, "default_role": default_role}
    return configs


def _stream_registry_from_configs(configs: dict[str, dict[str, str | None]]) -> dict[str, str]:
    registry: dict[str, str] = {}
    for key, meta in configs.items():
        folder = str(meta["dir"])
        registry[key] = folder
        registry.setdefault(folder, folder)
    return registry


def resolve_stream_default_role(
    kind: str,
    memory_dir: Path,
    repo_root: Path | None = None,
    *,
    stream_configs: dict[str, dict[str, str | None]] | None = None,
) -> EntryRole | None:
    """Resolve optional default_role declared for a stream key or folder name."""
    kind_slug = sanitize_slug(kind, field="kind")
    configs = stream_configs if stream_configs is not None else load_stream_configs(memory_dir, repo_root)
    if kind_slug in configs:
        role = configs[kind_slug].get("default_role")
        return role if role in VALID_ROLES else None  # type: ignore[return-value]
    for meta in configs.values():
        if meta.get("dir") == kind_slug:
            role = meta.get("default_role")
            return role if role in VALID_ROLES else None  # type: ignore[return-value]
    return None


def load_stream_registry(memory_dir: Path, repo_root: Path | None = None) -> dict[str, str]:
    """Load built-in streams merged with optional local DIY streams.toml."""
    return _stream_registry_from_configs(load_stream_configs(memory_dir, repo_root))


def sanitize_slug(value: str, field: str = "source") -> str:
    cleaned = SAFE_SLUG_RE.sub("-", value.strip()).strip("-")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"{field} must be a non-empty safe name")
    return cleaned


def clean_meta_value(value: str, field: str) -> str:
    """Metadata comment values must stay on one line and not break the ` | ` / `-->` syntax."""
    text = " ".join(str(value).split())
    if not text or "|" in text or "-->" in text:
        raise ValueError(f"{field} must be non-empty, single-line, and contain no '|' or '-->'")
    return text


def compute_entry_id(entry: CaptureEntry, source_slug: str) -> str:
    if entry.entry_id:
        eid = entry.entry_id.strip()
        if not eid or any(ch.isspace() for ch in eid):
            raise ValueError("entry_id must be non-empty and contain no whitespace")
        return eid
    stamp = entry.timestamp.strftime("%Y%m%d-%H%M%S")
    digest = hashlib.sha256(
        f"{stamp}|{entry.kind}|{source_slug}|{entry.role}|{entry.content}".encode("utf-8")
    ).hexdigest()[:8]
    return f"{stamp}-{digest}"


def target_file_path(
    paths: dict[str, Path],
    entry: CaptureEntry,
    source_slug: str,
    *,
    stream_registry: dict[str, str] | None = None,
) -> Path:
    day = entry.timestamp.strftime("%Y-%m-%d")
    kind_slug = sanitize_slug(entry.kind, field="kind")
    registry = (
        stream_registry
        if stream_registry is not None
        else load_stream_registry(paths["memory"], paths["root"])
    )

    if entry.stream_dir:
        folder = sanitize_slug(entry.stream_dir, field="stream_dir")
    elif kind_slug in registry:
        folder = registry[kind_slug]
    else:
        # Allow direct DIY stream creation by kind name without touching core code
        folder = kind_slug

    if kind_slug == "note":
        return paths["memory"] / folder / f"{day}.md"
    return paths["memory"] / folder / f"{day}__{source_slug}.md"


def _existing_ids(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    ids: set[str] = set()
    with path.open("r", encoding="utf-8", newline="") as f:
        text = f.read()
    for raw_line in text.split("\n"):
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        m = ID_LINE_RE.match(line)
        if m:
            ids.add(m.group(1))
    return ids


def _format_header(day: str, source_slug: str, kind_slug: str) -> str:
    source_label = "notes" if kind_slug == "note" else source_slug
    return (
        "---\n"
        "schema: sb-mem-v2\n"
        f"date: {day}\n"
        f"source: {source_label}\n"
        f"stream: {kind_slug}\n"
        "---\n"
    )


def _format_entry(entry: CaptureEntry, entry_id: str, source_slug: str, kind_slug: str) -> str:
    hhmm = entry.timestamp.strftime("%H:%M")
    body = escape_entry_body(entry.content.strip("\n"))
    lines = [f"\n## [{hhmm}] {entry.role} · id:{entry_id}"]
    meta_parts: list[str] = []
    if kind_slug == "note":
        meta_parts.append(f"source: {source_slug}")
    if entry.session:
        meta_parts.append(f"session: {clean_meta_value(entry.session, 'session')}")
    if entry.machine_id:
        meta_parts.append(f"machine: {clean_meta_value(entry.machine_id, 'machine_id')}")
    if entry.origin:
        meta_parts.append(f"origin: {entry.origin.strip()}")
    meta_parts.append(f"ts: {format_entry_ts(entry.timestamp)}")
    if meta_parts:
        lines.append(f"<!-- {' | '.join(meta_parts)} -->")
    lines.append(body)
    lines.append("")
    return "\n".join(lines)


def _update_cursors_batch(
    cursors_dir: Path, updates: dict[str, tuple[str, str, dt.datetime]]
) -> None:
    if not updates:
        return
    cursors_dir.mkdir(parents=True, exist_ok=True)
    state_path = cursors_dir / "capture-state.json"
    lock_path = cursors_dir / "capture-state.lock"
    with file_lock(lock_path):
        state: dict[str, dict[str, str]] = {}
        if state_path.is_file():
            try:
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state = loaded
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                state = {}
        for cursor_key, (entry_id, rel_file, ts) in updates.items():
            state[cursor_key] = {
                "last_entry_id": entry_id,
                "last_file": rel_file,
                "last_timestamp": ts.isoformat(),
            }
        fd, tmp_name = tempfile.mkstemp(
            dir=str(cursors_dir),
            prefix=".capture-state.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, state_path)
        except BaseException:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise


SUPPRESSED_IDS_FILENAME = "capture_suppressed_ids.txt"


def load_suppressed_ids(paths: dict[str, Path]) -> set[str]:
    """Entry ids and coordinates already captured or logically withdrawn.

    Optional runtime file ``<runtime>/capture_suppressed_ids.txt`` (one entry_id or
    ``<rel_file>#<entry_id>`` coordinate per line, ``#`` comments allowed).
    A missing file means no suppression; permission/IO/symlink/encoding errors
    fail closed instead of silently bypassing suppression.
    """
    path = paths["runtime"] / SUPPRESSED_IDS_FILENAME
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return set()
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, f"refusing symlinked suppression file: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    from lever_secondbrain.runtime import planes as runtime_planes

    ids, coords = runtime_planes._parse_suppressed_lines(lines)
    return set(ids | coords)


def append_entries(entries: list[CaptureEntry], repo_root: Path | None = None) -> list[WriteResult]:
    """Batch-append entries grouped by destination file (1 lock, 1 dedup read, 1 fsync per file)."""
    if not entries:
        return []

    paths = load_paths(repo_root)
    stream_configs = load_stream_configs(paths["memory"], paths["root"])
    stream_registry = _stream_registry_from_configs(stream_configs)
    prepared: list[tuple[int, CaptureEntry, str, str, str, Path, str, str]] = []
    for idx, entry in enumerate(entries):
        if entry.role is None or entry.role == "":
            resolved_role = resolve_stream_default_role(
                entry.kind, paths["memory"], paths["root"], stream_configs=stream_configs
            )
            if resolved_role is not None:
                entry = dataclasses.replace(entry, role=resolved_role)
        if entry.role not in VALID_ROLES:
            raise ValueError(f"invalid role: {entry.role}")
        if not entry.content or not entry.content.strip():
            raise ValueError("content must not be empty")
        source_slug = sanitize_slug(entry.source, field="source")
        kind_slug = sanitize_slug(entry.kind, field="kind")
        entry_id = compute_entry_id(entry, source_slug)
        dest = target_file_path(paths, entry, source_slug, stream_registry=stream_registry)
        rel_file = dest.relative_to(paths["memory"]).as_posix()
        coordinate = f"{rel_file}#{entry_id}"
        prepared.append((idx, entry, source_slug, kind_slug, entry_id, dest, rel_file, coordinate))

    lock_dir = paths["cache"] / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    suppressed = load_suppressed_ids(paths)

    by_dest: dict[Path, list[tuple[int, CaptureEntry, str, str, str, Path, str, str]]] = {}
    for item in prepared:
        by_dest.setdefault(item[5], []).append(item)

    results: list[WriteResult | None] = [None] * len(entries)
    for dest, group in by_dest.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        lock_key = hashlib.sha256(str(dest.resolve(strict=False)).encode("utf-8")).hexdigest()[:16]
        lock_path = lock_dir / f"capture-{lock_key}.lock"
        with file_lock(lock_path):
            existing = _existing_ids(dest)
            chunks: list[str] = []
            cursor_updates: dict[str, tuple[str, str, dt.datetime]] = {}
            first_header: str | None = None
            needs_header = not dest.exists() or dest.stat().st_size == 0

            for idx, entry, source_slug, kind_slug, entry_id, _, rel_file, coordinate in group:
                if entry_id in existing or entry_id in suppressed or coordinate in suppressed:
                    results[idx] = WriteResult(
                        status="duplicate",
                        path=dest,
                        entry_id=entry_id,
                        coordinate=coordinate,
                    )
                    continue
                existing.add(entry_id)
                if needs_header and first_header is None:
                    day = entry.timestamp.strftime("%Y-%m-%d")
                    first_header = _format_header(day, source_slug, kind_slug)
                chunks.append(_format_entry(entry, entry_id, source_slug, kind_slug))
                cursor_key = source_slug if kind_slug in CORE_KINDS else f"{kind_slug}:{source_slug}"
                cursor_updates[cursor_key] = (entry_id, rel_file, entry.timestamp)
                results[idx] = WriteResult(
                    status="written",
                    path=dest,
                    entry_id=entry_id,
                    coordinate=coordinate,
                )

            if chunks:
                with dest.open("a", encoding="utf-8", newline="\n") as out:
                    if first_header is not None:
                        out.write(first_header)
                    out.write("".join(chunks))
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    from lever_secondbrain.runtime import config as runtime_config
                    from lever_secondbrain.runtime import seal as runtime_seal

                    seal_cfg = runtime_config.load_seal_config(paths["root"])
                    if seal_cfg.configured and seal_cfg.mode == "soft":
                        runtime_seal.apply_soft_after_write(dest, repo_root=paths["root"])
                except Exception as exc:  # noqa: BLE001 - best-effort soft seal must never abort capture
                    _LOGGER.warning("soft-seal after write failed for %s: %s", dest, exc)
                _update_cursors_batch(paths["cursors"], cursor_updates)

    return [r for r in results if r is not None]


def append_entry(entry: CaptureEntry, repo_root: Path | None = None) -> WriteResult:
    """Append one entry to 01-memory with file lock, idempotent dedup, and runtime cursor update."""
    return append_entries([entry], repo_root=repo_root)[0]
