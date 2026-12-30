"""Quick note / fleeting thought capture adapter (kind=note -> 01-memory/notes/YYYY-MM-DD.md).

Writes only through the single socket lever_secondbrain.capture.writer.append_entry.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, WriteResult, append_entry
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

DEFAULT_SOURCE = "quick-note"


def parse_time(value: str | None, now: dt.datetime | None = None) -> dt.datetime:
    """Accept None (now), HH:MM[:SS] (today), YYYY-MM-DD (00:00) or full ISO datetime."""
    base = now or dt.datetime.now()
    if not value:
        return base.replace(microsecond=0)
    text = value.strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            t = dt.datetime.strptime(text, fmt)
            return base.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=0)
        except ValueError:
            pass
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid --time {value!r}: use HH:MM, YYYY-MM-DD or ISO datetime") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def capture_note(
    content: str,
    source: str = DEFAULT_SOURCE,
    tags: list[str] | None = None,
    timestamp: dt.datetime | None = None,
    entry_id: str | None = None,
    repo_root: Path | None = None,
) -> WriteResult:
    origin = None
    clean_tags = [t.strip().replace("|", "/") for t in (tags or []) if t.strip()]
    if clean_tags:
        origin = "tags: " + ", ".join(clean_tags)
    entry = CaptureEntry(
        timestamp=timestamp or parse_time(None),
        source=source or DEFAULT_SOURCE,
        role="note",
        content=content,
        kind="note",
        entry_id=entry_id,
        origin=origin,
    )
    return append_entry(entry, repo_root=repo_root)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio(include_stdin=True)
    parser = argparse.ArgumentParser(description="Append a quick note into 01-memory/notes/")
    parser.add_argument("text", nargs="*", help="Note text; omit to read from stdin")
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="Source label (default: quick-note)")
    parser.add_argument("--tags", default=None, help="Comma-separated tags, stored as origin metadata")
    parser.add_argument("--time", default=None, help="HH:MM, YYYY-MM-DD or ISO datetime (default: now)")
    parser.add_argument("--id", dest="entry_id", default=None, help="Optional stable id for idempotency")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    args = parser.parse_args(argv)

    content = " ".join(args.text) if args.text else sys.stdin.read()
    if not content.strip():
        print("ERROR: empty note", file=sys.stderr)
        return 2
    try:
        ts = parse_time(args.time)
        tags = args.tags.split(",") if args.tags else None
        result = capture_note(content, args.source, tags, ts, args.entry_id, args.root)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"{result.status}\t{result.coordinate}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
