"""Generic dialogue archive adapter: JSONL / JSON array -> 01-memory/dialogue/YYYY-MM-DD__<source>.md.

Accepted record fields: timestamp (required), content (required), source, role, id,
session_id/session, machine_id, metadata. Aliases: time/at for timestamp, text/message for content.
Writes only through the single socket lever_secondbrain.capture.writer.append_entry.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.capture.adapters.platforms.common import (
    read_jsonl_stream,
    read_jsonl_text,
    split_jsonl_lines,
)
from lever_secondbrain.capture.writer import VALID_ROLES, CaptureEntry, WriteResult, append_entry
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

DEFAULT_SOURCE = "dialogue"
ROLE_ALIASES = {
    "human": "user",
    "me": "user",
    "本人": "user",
    "ai": "assistant",
    "bot": "assistant",
    "model": "assistant",
    "agent": "assistant",
}


def parse_timestamp(value: Any) -> dt.datetime:
    """ISO string (aware values converted to local time) or epoch seconds / milliseconds."""
    if isinstance(value, bool) or value is None:
        raise ValueError("missing timestamp")
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return dt.datetime.fromtimestamp(seconds).replace(microsecond=0)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    text = value.strip().replace("Z", "+00:00") if value.strip().endswith("Z") else value.strip()
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def load_records(text: str) -> list[Any]:
    """Parse a JSON array, a single JSON object, or JSON Lines."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        data = json.loads(stripped)
        if not isinstance(data, list):
            raise ValueError("JSON input must be an array of records")
        return data
    records: list[Any] = []
    for lineno, line in enumerate(split_jsonl_lines(stripped), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {lineno}: invalid JSON ({exc.msg})") from exc
    return records


def record_to_entry(record: Any, default_source: str = DEFAULT_SOURCE) -> CaptureEntry:
    if not isinstance(record, dict):
        raise ValueError("record must be a JSON object")
    ts_raw = next((record[k] for k in ("timestamp", "time", "at") if k in record), None)
    content = next((record[k] for k in ("content", "text", "message") if k in record), None)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("missing content")
    role = str(record.get("role") or "user").strip()
    role = ROLE_ALIASES.get(role.lower(), role)
    if role not in VALID_ROLES:
        raise ValueError(f"unsupported role {role!r}")
    source = str(record.get("source") or default_source)
    entry_id = record.get("id")
    if entry_id is not None and not isinstance(entry_id, str):
        entry_id = str(entry_id)

    origin_parts: list[str] = []
    metadata = record.get("metadata")
    if isinstance(metadata, dict) and metadata:
        origin_parts.append("meta: " + json.dumps(metadata, ensure_ascii=False, sort_keys=True))
    elif isinstance(metadata, str) and metadata.strip():
        origin_parts.append("meta: " + metadata.strip())
    origin = " | ".join(p.replace("\n", " ") for p in origin_parts) or None

    return CaptureEntry(
        timestamp=parse_timestamp(ts_raw),
        source=source,
        role=role,  # type: ignore[arg-type]
        content=content,
        kind="dialogue",
        entry_id=entry_id,
        origin=origin,
        session=str(record.get("session") or record.get("session_id") or "").strip() or None,
        machine_id=str(record.get("machine_id") or "").strip() or None,
    )


def ingest_records(
    records: Iterable[Any],
    default_source: str = DEFAULT_SOURCE,
    repo_root: Path | None = None,
) -> tuple[list[WriteResult], list[str]]:
    results: list[WriteResult] = []
    errors: list[str] = []
    for index, record in enumerate(records, start=1):
        try:
            entry = record_to_entry(record, default_source)
            results.append(append_entry(entry, repo_root=repo_root))
        except (ValueError, TypeError) as exc:
            errors.append(f"record {index}: {exc}")
    return results, errors


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio(include_stdin=True)
    parser = argparse.ArgumentParser(description="Ingest JSONL / JSON dialogue records into 01-memory/dialogue/")
    parser.add_argument("input", nargs="?", default="-", help="JSONL or JSON array file ('-' or omitted: stdin)")
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="Default source when a record has none")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    args = parser.parse_args(argv)

    text = read_jsonl_stream(sys.stdin) if args.input == "-" else read_jsonl_text(Path(args.input))
    try:
        records = load_records(text)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    results, errors = ingest_records(records, args.source, args.root)
    written = sum(r.status == "written" for r in results)
    duplicates = sum(r.status == "duplicate" for r in results)
    print(f"records={len(records)} written={written} duplicates={duplicates} errors={len(errors)}")
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
