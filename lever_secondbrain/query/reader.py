"""Read-only parser and query functions for sb-mem-v2 files across all streams."""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import re
from pathlib import Path

from lever_secondbrain.capture.writer import (
    ID_LINE_RE,
    load_paths,
    load_stream_registry,
    unescape_entry_body,
)
from lever_secondbrain.runtime.planes import is_entry_suppressed, load_suppressed_entries
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path

DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:__|\.md$)")


@dataclasses.dataclass(frozen=True)
class MemoryHit:
    coordinate: str
    date: str
    stream: str
    source: str
    time: str
    role: str
    entry_id: str
    content: str
    session: str | None = None
    machine_id: str | None = None
    ts: str | None = None


def parse_meta_comment(line: str) -> dict[str, str]:
    """Parse `<!-- key: value | key: value -->` written by writer.py (empty dict otherwise)."""
    text = line.strip()
    if not (text.startswith("<!-- ") and text.endswith(" -->")):
        return {}
    meta: dict[str, str] = {}
    for part in text[5:-4].split(" | "):
        if ": " in part:
            k, v = part.split(": ", 1)
            meta.setdefault(k.strip(), v.strip())
    return meta


def _split_lf_lines(text: str) -> list[str]:
    """Split strictly on LF (stripping trailing CR from CRLF), never on U+2028/U+2029/U+0085."""
    if not text:
        return []
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    return [part[:-1] if part.endswith("\r") else part for part in parts]


def _parse_file(
    md_path: Path,
    memory_dir: Path,
    *,
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> list[MemoryHit]:
    if is_protected_path(md_path, memory_dir):
        return []
    try:
        resolved_dir = memory_dir.resolve()
        resolved_md = md_path.resolve()
        resolved_md.relative_to(resolved_dir)
    except (OSError, ValueError):
        return []
    with md_path.open("r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    lines = _split_lf_lines(text)
    if len(lines) < 5 or lines[0] != "---":
        return []
    try:
        end_idx = lines.index("---", 1)
    except ValueError:
        return []

    if has_stop_marker("\n".join(lines[: end_idx + 1])):
        return []

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()

    try:
        rel_file = md_path.relative_to(memory_dir).as_posix()
    except ValueError:
        rel_file = resolved_md.relative_to(resolved_dir).as_posix()
    date = meta.get("date", "")
    source = meta.get("source", "")
    stream = meta.get("stream") or (md_path.parent.name if md_path.parent != memory_dir else "default")

    hits: list[MemoryHit] = []
    current_head: tuple[str, str, str] | None = None
    body_lines: list[str] = []

    def flush() -> None:
        if current_head is None:
            return
        hhmm, role, eid = current_head
        raw_block = "\n".join(body_lines)
        entry_meta = parse_meta_comment(body_lines[0]) if body_lines else {}
        if entry_meta and body_lines:
            full_content = unescape_entry_body("\n".join(body_lines[1:])).strip()
        else:
            full_content = unescape_entry_body(raw_block).strip()
        if has_stop_marker(raw_block) or has_stop_marker(full_content):
            return
        coord = f"{rel_file}#{eid}"
        if suppressed is not None and is_entry_suppressed(eid, coord, suppressed):
            return
        hits.append(
            MemoryHit(
                coordinate=coord,
                date=date,
                stream=stream,
                source=entry_meta.get("source") or source,
                time=hhmm,
                role=role,
                entry_id=eid,
                content=full_content,
                session=entry_meta.get("session"),
                machine_id=entry_meta.get("machine"),
                ts=entry_meta.get("ts"),
            )
        )

    for line in lines[end_idx + 1 :]:
        m = ID_LINE_RE.match(line)
        if m:
            flush()
            hhmm = line[4:9]
            role = line.split("] ", 1)[1].split(" · ", 1)[0]
            current_head = (hhmm, role, m.group(1))
            body_lines = []
        elif current_head is not None:
            body_lines.append(line)
    flush()
    return hits



def parse_roles(role: str | None) -> set[str] | None:
    """Parse a --role value into a set of roles, or None for no filtering.

    Accepts ``all`` (or empty), one role (``user``), or a comma-separated list
    (``user,assistant``). Unknown role names raise ValueError.
    """
    if role is None:
        return None
    parts = [part.strip().lower() for part in role.split(',') if part.strip()]
    if not parts or 'all' in parts:
        return None
    from lever_secondbrain.capture.writer import VALID_ROLES

    unknown = sorted(set(parts) - VALID_ROLES)
    if unknown:
        raise ValueError(
            'unknown role(s): ' + ', '.join(unknown) + '; expected all or any of ' + ', '.join(sorted(VALID_ROLES))
        )
    return set(parts)


def filter_roles(hits: list[MemoryHit], roles: set[str] | None) -> list[MemoryHit]:
    if roles is None:
        return hits
    return [h for h in hits if h.role in roles]

def iter_memory_files(
    memory_dir: Path,
    stream: str | None = None,
    repo_root: Path | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[Path]:
    """Enumerate readable Markdown files under 01-memory while pruning protected zones."""
    if not memory_dir.is_dir():
        return []
    resolved_root = memory_dir.resolve()
    files: list[Path] = []
    for cur_dir, dirnames, filenames in os.walk(memory_dir, followlinks=False):
        cur_path = Path(cur_dir)
        # Prune protected directories in-place so they are never traversed.
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if not is_protected_path(cur_path / d, memory_dir)
        ]
        for fn in sorted(filenames):
            if not fn.endswith(".md"):
                continue
            md = cur_path / fn
            if is_protected_path(md, memory_dir):
                continue
            try:
                md.resolve().relative_to(resolved_root)
            except (OSError, ValueError):
                continue
            files.append(md)
    files.sort()
    if stream:
        # Accept either a stream key (built-in or DIY streams.toml) or its folder name.
        folder = load_stream_registry(memory_dir, repo_root).get(stream, stream)
        files = [f for f in files if folder in f.relative_to(memory_dir).parts]
    if date_from or date_to:
        pruned: list[Path] = []
        for f in files:
            m = DATE_PREFIX_RE.match(f.name)
            if m:
                fdate = m.group(1)
                if date_from and fdate < date_from:
                    continue
                if date_to and fdate > date_to:
                    continue
            pruned.append(f)
        files = pruned
    return files


def _iter_memory_files(
    memory_dir: Path,
    stream: str | None = None,
    repo_root: Path | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[Path]:
    return iter_memory_files(
        memory_dir,
        stream=stream,
        repo_root=repo_root,
        date_from=date_from,
        date_to=date_to,
    )


def _hit_sort_key(hit: MemoryHit) -> tuple[str, str]:
    """Chronological sort key using second-precision ts when available, else (date, time)."""
    if hit.ts:
        try:
            parsed = dt.datetime.fromisoformat(hit.ts.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return (parsed.strftime("%Y-%m-%d"), parsed.strftime("%H:%M:%S"))
        except ValueError:
            pass
    return (hit.date, f"{hit.time}:00")


def iter_all_entries(
    stream: str | None = None,
    repo_root: Path | None = None,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[MemoryHit]:
    """All entries in chronological order: date, second-precision ts/time, then file order."""
    memory_dir = load_paths(repo_root)["memory"]
    suppressed = load_suppressed_entries(repo_root)
    hits: list[MemoryHit] = []
    for md in _iter_memory_files(
        memory_dir, stream=stream, repo_root=repo_root, date_from=date_from, date_to=date_to
    ):
        hits.extend(_parse_file(md, memory_dir, suppressed=suppressed))
    return sorted(hits, key=_hit_sort_key)  # stable: keeps file + in-file order


def _source_matches(hit: MemoryHit, source: str | None) -> bool:
    return not source or hit.source == source


def list_by_date(
    date: str,
    stream: str | None = None,
    repo_root: Path | None = None,
    source: str | None = None,
    session: str | None = None,
    roles: set[str] | None = None,
) -> list[MemoryHit]:
    """Return all entries on YYYY-MM-DD across built-in and DIY streams."""
    return filter_roles([
        h
        for h in iter_all_entries(stream, repo_root, date_from=date, date_to=date)
        if h.date == date and _source_matches(h, source) and (not session or h.session == session)
    ], roles)


def _parse_bound(raw: str, *, default_date: str | None = None, is_end: bool = False) -> dt.datetime:
    text = (raw or "").strip()
    if not text:
        raise ValueError("time range bound must not be empty")
    if re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", text):
        if not default_date:
            raise ValueError(f"HH:MM bound {text!r} requires --date YYYY-MM-DD")
        text = f"{default_date} {text}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text = f"{text} {'23:59:59' if is_end else '00:00:00'}"
    norm = text.replace(" ", "T")
    if norm.endswith(("Z", "z")):
        norm = norm[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    if is_end and len(text) <= 16 and parsed.second == 0:
        parsed = parsed.replace(second=59)
    return parsed.replace(microsecond=0)


def _hit_local_dt(hit: MemoryHit) -> dt.datetime | None:
    if hit.ts:
        try:
            parsed = dt.datetime.fromisoformat(hit.ts.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed.replace(microsecond=0)
        except ValueError:
            pass
    try:
        return dt.datetime.fromisoformat(f"{hit.date}T{hit.time}:00")
    except ValueError:
        return None


def list_by_range(
    start: str,
    end: str,
    *,
    date: str | None = None,
    stream: str | None = None,
    repo_root: Path | None = None,
    source: str | None = None,
    session: str | None = None,
    roles: set[str] | None = None,
) -> list[MemoryHit]:
    """Slice entries deterministically across a datetime window (supports cross-midnight)."""
    start_dt = _parse_bound(start, default_date=date, is_end=False)
    end_dt = _parse_bound(end, default_date=date, is_end=True)
    if end_dt < start_dt:
        raise ValueError(f"range end ({end}) must not be earlier than start ({start})")
    date_from = start_dt.strftime("%Y-%m-%d")
    date_to = end_dt.strftime("%Y-%m-%d")
    matched: list[MemoryHit] = []
    for hit in iter_all_entries(stream, repo_root, date_from=date_from, date_to=date_to):
        if not _source_matches(hit, source) or (session and hit.session != session):
            continue
        if roles is not None and hit.role not in roles:
            continue
        hdt = _hit_local_dt(hit)
        if hdt is None:
            continue
        if start_dt <= hdt <= end_dt:
            matched.append(hit)
    return matched


def group_hits_by_session(hits: list[MemoryHit]) -> list[dict[str, object]]:
    """Group sliced hits by session ID while preserving chronological order."""
    buckets: dict[str, list[MemoryHit]] = {}
    order: list[str] = []
    for hit in hits:
        key = hit.session or "(no-session)"
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(hit)
    out: list[dict[str, object]] = []
    for key in order:
        items = buckets[key]
        out.append({
            "session": None if key == "(no-session)" else key,
            "count": len(items),
            "first": f"{items[0].date} {items[0].time}",
            "last": f"{items[-1].date} {items[-1].time}",
            "sources": sorted({h.source for h in items}),
            "entries": [dataclasses.asdict(h) for h in items],
        })
    return out


def search_memory(
    keyword: str,
    stream: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    repo_root: Path | None = None,
    source: str | None = None,
    session: str | None = None,
    roles: set[str] | None = None,
) -> list[MemoryHit]:
    """Case-insensitive keyword search across all 01-memory Markdown files."""
    q = keyword.strip().lower()
    if not q:
        return []
    matches: list[MemoryHit] = []
    for hit in iter_all_entries(stream, repo_root, date_from=date_from, date_to=date_to):
        if (date_from and hit.date < date_from) or (date_to and hit.date > date_to):
            continue
        if not _source_matches(hit, source) or (session and hit.session != session):
            continue
        if roles is not None and hit.role not in roles:
            continue
        if q in hit.content.lower() or q in hit.source.lower():
            matches.append(hit)
            if len(matches) >= limit:
                break
    return matches


def query_entries(
    date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    stream: str | None = None,
    source: str | None = None,
    session: str | None = None,
    q: str | None = None,
    limit: int = 100,
    repo_root: Path | None = None,
) -> list[MemoryHit]:
    """Combined filter used by the read-only HTTP API."""
    needle = (q or "").strip().lower()
    eff_from = max(date, start) if (date and start) else (date or start)
    eff_to = min(date, end) if (date and end) else (date or end)
    file_from = eff_from[:10] if eff_from and len(eff_from) >= 10 else eff_from
    file_to = eff_to[:10] if eff_to and len(eff_to) >= 10 else eff_to
    out: list[MemoryHit] = []
    for hit in iter_all_entries(stream, repo_root, date_from=file_from, date_to=file_to):
        if date and hit.date != date:
            continue
        if (start and hit.date < start) or (end and hit.date > end):
            continue
        if not _source_matches(hit, source) or (session and hit.session != session):
            continue
        if needle and needle not in hit.content.lower() and needle not in hit.source.lower():
            continue
        out.append(hit)
        if len(out) >= limit:
            break
    return out


def get_session(
    session_id: str,
    stream: str | None = None,
    repo_root: Path | None = None,
    roles: set[str] | None = None,
) -> list[MemoryHit]:
    """Reconstruct one whole session across days and sources, isolated from other sessions."""
    sid = session_id.strip()
    if not sid:
        return []
    return filter_roles([h for h in iter_all_entries(stream, repo_root) if h.session == sid], roles)


def _preview_text(content: str, width: int = 48) -> str:
    lines = (content or "").splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    flat = " ".join(" ".join(lines).split())
    if len(flat) <= width:
        return flat
    return flat[: max(1, width - 3)].rstrip() + "..."


def list_sessions(
    date: str | None = None,
    source: str | None = None,
    stream: str | None = None,
    repo_root: Path | None = None,
    roles: set[str] | None = None,
) -> list[dict[str, object]]:
    """Summarize sessions (optionally limited to a date and/or source), ordered by first entry."""
    summary: dict[str, dict[str, object]] = {}
    entries = iter_all_entries(stream, repo_root, date_from=date, date_to=date)
    for hit in filter_roles(entries, roles):
        if not hit.session or (date and hit.date != date) or not _source_matches(hit, source):
            continue
        item = summary.get(hit.session)
        stamp = f"{hit.date} {hit.time}"
        preview = _preview_text(hit.content)
        if item is None:
            summary[hit.session] = {
                "session": hit.session,
                "entries": 1,
                "first": stamp,
                "last": stamp,
                "sources": [hit.source],
                "machines": [hit.machine_id] if hit.machine_id else [],
                "first_preview": preview,
                "last_preview": preview,
                "_has_user_preview": hit.role == "user",
            }
            continue
        item["entries"] = int(item["entries"]) + 1  # type: ignore[call-overload]
        item["last"] = stamp
        item["last_preview"] = preview
        if hit.role == "user" and not item.get("_has_user_preview"):
            item["first_preview"] = preview
            item["_has_user_preview"] = True
        if hit.source not in item["sources"]:  # type: ignore[operator]
            item["sources"].append(hit.source)  # type: ignore[attr-defined]
        if hit.machine_id and hit.machine_id not in item["machines"]:  # type: ignore[operator]
            item["machines"].append(hit.machine_id)  # type: ignore[attr-defined]
    out: list[dict[str, object]] = []
    for rec in summary.values():
        rec.pop("_has_user_preview", None)
        out.append(rec)
    return out


def get_by_coordinate(coordinate: str, repo_root: Path | None = None) -> MemoryHit | None:
    """Fetch one exact verbatim entry by '<rel_path>#<entry_id>'."""
    if "#" not in coordinate:
        raise ValueError("coordinate must be '<rel_path>#<entry_id>'")
    rel_path, entry_id = coordinate.split("#", 1)
    if not rel_path or not entry_id:
        return None
    rel = Path(rel_path)
    if rel.is_absolute():
        return None
    memory_dir = load_paths(repo_root)["memory"].resolve()
    raw_target = memory_dir / rel
    if is_protected_path(rel, memory_dir) or is_protected_path(raw_target, memory_dir):
        return None
    try:
        target = raw_target.resolve()
        target.relative_to(memory_dir)
    except (OSError, ValueError):
        return None
    if is_protected_path(target, memory_dir) or not target.is_file():
        return None
    suppressed = load_suppressed_entries(repo_root)
    if is_entry_suppressed(entry_id, coordinate, suppressed):
        return None
    for hit in _parse_file(target, memory_dir, suppressed=suppressed):
        if hit.entry_id == entry_id:
            if has_stop_marker(hit.content):
                return None
            return hit
    return None
