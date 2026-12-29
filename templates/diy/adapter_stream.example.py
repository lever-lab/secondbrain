"""Tier-3 DIY template: append-only `stream` adapter (stdlib only, Python 3.9+).

Copy to `.runtime/adapters/my_stream.py` and test with:
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_stream --sample sample.jsonl --json

Expected sample JSONL rows:
  {"id": "evt-1", "timestamp": "2026-12-28T10:00:00+08:00", "role": "user", "session": "s1", "text": "Hello"}
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.platforms.common import (
    ParseResult,
    iter_files,
    make_entry,
    read_jsonl_from_offset,
    to_local,
)
from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path


class ExampleStreamAdapter:
    name = "example_stream"
    description = "DIY example stream adapter with incremental offset parsing and noise filtering"
    default_source = "example-stream"
    source_kind = "stream"
    suffixes = (".jsonl",)

    def parse_file_incremental(
        self,
        file: Path,
        *,
        start_offset: int = 0,
        prev_meta: dict[str, Any] | None = None,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> tuple[ParseResult, int, dict[str, Any]]:
        result = ParseResult()
        meta = dict(prev_meta or {})
        if is_protected_path(file):
            result.ignored_files += 1
            return result, start_offset, meta

        src = source or self.default_source
        result.files_scanned += 1
        start_lineno = int(meta.get("lineno", 1)) if start_offset > 0 else 1
        rows, next_offset, next_lineno = read_jsonl_from_offset(
            file, result.errors, start_offset=start_offset, start_lineno=start_lineno
        )

        filtered_noise = 0
        seen: set[str] = set()
        for lineno, row in rows:
            role = str(row.get("role") or "user").strip()
            if role not in ("user", "assistant", "note", "import", "record"):
                continue
            text = str(row.get("text") or row.get("content") or "")
            if not text.strip():
                continue
            if has_stop_marker(text):
                continue
            if role == "user" and is_injected_user_noise(text):
                filtered_noise += 1
                continue
            ts = to_local(row.get("timestamp"))
            if ts is None:
                result.errors.append(f"{file.name}:{lineno}: missing or invalid timestamp")
                continue
            session = str(row.get("session") or file.stem)
            native_id = str(row["id"]) if row.get("id") is not None else None
            entry = make_entry(
                platform="example_stream",
                source=src,
                session=session,
                native_id=native_id,
                role=role,
                timestamp=ts,
                content=text,
                machine_id=machine_id,
            )
            if entry.entry_id in seen:
                continue
            seen.add(entry.entry_id or "")
            result.entries.append(entry)

        setattr(result, "filtered_noise", filtered_noise)
        return result, next_offset, {"lineno": next_lineno}

    def parse_path(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> ParseResult:
        result = ParseResult()
        total_filtered = 0
        for file in iter_files(path, self.suffixes):
            sub, _, _ = self.parse_file_incremental(
                file, start_offset=0, source=source, machine_id=machine_id
            )
            result.files_scanned += sub.files_scanned
            result.ignored_files += sub.ignored_files
            total_filtered += int(getattr(sub, "filtered_noise", 0) or 0)
            result.entries.extend(sub.entries)
            result.errors.extend(sub.errors)
        setattr(result, "filtered_noise", total_filtered)
        return result


ADAPTER = ExampleStreamAdapter()
