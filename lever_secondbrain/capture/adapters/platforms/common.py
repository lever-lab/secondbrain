"""Shared helpers for dialogue platform adapters (stdlib only)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Protocol

from lever_secondbrain.capture.adapters.base import SourceKind
from lever_secondbrain.capture.writer import CaptureEntry


@dataclass
class ParseResult:
    entries: list[CaptureEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    files_scanned: int = 0
    ignored_files: int = 0
    filtered_noise: int = 0


class DialogueAdapter(Protocol):
    name: str
    description: str
    default_source: str
    suffixes: tuple[str, ...]
    source_kind: SourceKind

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        ...


def iter_files(path: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    return sorted(p for p in path.rglob("*") if p.is_file() and p.name.endswith(suffixes))


def split_jsonl_lines(text: str) -> list[str]:
    """Split JSONL text strictly on LF/CRLF without splitting on Unicode line separators.

    Python's ``str.splitlines()`` splits on U+2028 (LS), U+2029 (PS), NEL, VT, FF,
    and bare CR, which breaks valid RFC 8259 JSON strings containing raw Unicode
    line/paragraph separators. Only CR immediately followed by LF (CRLF) is stripped;
    bare CR (including at EOF) is preserved verbatim.
    """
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


def read_jsonl_text(path: Path) -> str:
    """Read UTF-8 JSONL text with ``newline=''`` so bare CR is never translated to LF."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        return fh.read()


def read_jsonl_stream(stream: Any) -> str:
    """Read UTF-8 JSONL text from a stream without universal-newline CR translation."""
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        return buf.read().decode("utf-8")
    return str(stream.read())


def read_jsonl_from_offset(
    path: Path,
    errors: list[str],
    start_offset: int = 0,
    start_lineno: int = 1,
) -> tuple[list[tuple[int, dict[str, Any]]], int, int]:
    """Read complete JSONL objects starting at ``start_offset`` bytes.

    Stops before any incomplete trailing line (missing newline or trailing JSON error
    at EOF) so concurrent writers never cause partial-line data loss.
    Returns ``(rows, next_offset, next_lineno)``.
    """
    rows: list[tuple[int, dict[str, Any]]] = []
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, int(start_offset)))
            raw = fh.read()
    except OSError as exc:
        errors.append(f"{path.name}: cannot read ({exc})")
        return rows, start_offset, start_lineno

    if not raw:
        return rows, start_offset, start_lineno

    offset = max(0, int(start_offset))
    lineno = max(1, int(start_lineno))
    pos = 0
    total = len(raw)
    while pos < total:
        nl = raw.find(b"\n", pos)
        if nl == -1:
            # Handle complete JSON at EOF without trailing newline only when parsing
            # from offset 0 (fixture files) or when the line parses cleanly; otherwise
            # hold the offset before this incomplete line for the next tick.
            chunk = raw[pos:]
            if not chunk.strip():
                offset += len(chunk)
                break
            try:
                text = chunk.decode("utf-8")
                obj = json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                if start_offset == 0:
                    msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
                    errors.append(f"{path.name}:{lineno}: invalid JSON ({msg})")
                    offset += len(chunk)
                    lineno += 1
                break
            if isinstance(obj, dict):
                rows.append((lineno, obj))
            else:
                errors.append(f"{path.name}:{lineno}: line is not a JSON object")
            offset += len(chunk)
            lineno += 1
            break

        line_bytes = raw[pos : nl + 1]
        pos = nl + 1
        offset += len(line_bytes)
        cur_line = lineno
        lineno += 1
        if not line_bytes.strip():
            continue
        try:
            text = line_bytes.decode("utf-8")
            obj = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
            errors.append(f"{path.name}:{cur_line}: invalid JSON ({msg})")
            continue
        if not isinstance(obj, dict):
            errors.append(f"{path.name}:{cur_line}: line is not a JSON object")
            continue
        rows.append((cur_line, obj))

    return rows, offset, lineno


def read_jsonl(path: Path, errors: list[str]) -> list[tuple[int, dict[str, Any]]]:
    rows, _, _ = read_jsonl_from_offset(path, errors, start_offset=0, start_lineno=1)
    return rows


def read_json(path: Path, errors: list[str]) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"{path.name}: invalid JSON ({exc})")
        return None


def to_local(value: Any) -> dt.datetime | None:
    """ISO string (naive kept as-is, aware converted to local) or epoch seconds/milliseconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if abs(value) > 1e11 else value
        try:
            return dt.datetime.fromtimestamp(seconds).replace(microsecond=0)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.replace(microsecond=0)


def join_text(content: Any, text_types: Iterable[str] = ("text", "input_text", "output_text")) -> str:
    """Flatten a string or a list of content parts into verbatim text (parts joined by newline)."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = content.get("parts", content.get("text", ""))
        if isinstance(content, str):
            return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict):
            if part.get("type") in tuple(text_types) or ("type" not in part and "text" in part):
                value = part.get("text")
                if isinstance(value, str):
                    parts.append(value)
    return "\n".join(parts)


_BAD_ID = re.compile(r"\s+")


def stable_id(platform: str, session: str, native_id: str | None, role: str, timestamp: dt.datetime, content: str) -> str:
    """Deterministic id: native message id when present, else a content hash."""
    if native_id:
        key = _BAD_ID.sub("_", str(native_id).strip())
    else:
        key = hashlib.sha256(
            f"{session}|{role}|{timestamp.isoformat()}|{content}".encode("utf-8")
        ).hexdigest()[:16]
    sid = _BAD_ID.sub("_", session)
    return f"{platform}-{sid}-{key}"[:200] if sid not in key else f"{platform}-{key}"[:200]


def clean_session(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split()).replace("|", "/").replace("-->", "->")
    return text or None


def make_entry(
    *,
    platform: str,
    source: str,
    session: str,
    native_id: str | None,
    role: str,
    timestamp: dt.datetime,
    content: str,
    machine_id: str | None,
    origin: str | None = None,
) -> CaptureEntry:
    return CaptureEntry(
        timestamp=timestamp,
        source=source,
        role=role,  # type: ignore[arg-type]
        content=content,
        kind="dialogue",
        entry_id=stable_id(platform, session, native_id, role, timestamp, content),
        origin=origin,
        session=clean_session(session),
        machine_id=machine_id,
    )
