"""Generic dialogue JSONL / JSON array adapter exposed through the unified registry."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from lever_secondbrain.capture.adapters.dialogue import load_records, record_to_entry

from .common import ParseResult, iter_files, read_jsonl_text


class GenericDialogueAdapter:
    name = "dialogue"
    description = "Generic dialogue JSONL / JSON array (timestamp, content, source, role, id, session)"
    default_source = "dialogue"
    suffixes = (".jsonl", ".json")

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        for file in iter_files(path, self.suffixes):
            result.files_scanned += 1
            try:
                records = load_records(read_jsonl_text(file))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                result.errors.append(f"{file.name}: {exc}")
                continue
            for i, rec in enumerate(records, start=1):
                try:
                    entry = record_to_entry(rec, source or self.default_source)
                except (ValueError, TypeError) as exc:
                    result.errors.append(f"{file.name}:{i}: {exc}")
                    continue
                if source or machine_id:
                    entry = dataclasses.replace(entry, source=source or entry.source,
                                                machine_id=machine_id or entry.machine_id)
                result.entries.append(entry)
        return result
