"""Tier-3 DIY template: `summary_pointer` adapter via minimal CaptureAdapter.iter_entries().

Use `summary_pointer` for large external files, audio/video recordings, or binary
exports: store only a lightweight text summary + `origin` pointer in `01-memory/`
instead of bloating plain-text daily archives with raw blobs.

This template also demonstrates the minimal `iter_entries(path)` protocol, which
`lever_secondbrain.capture.registry` automatically adapts for `run`, `tick`, and `check-adapter`.

Copy to `.runtime/adapters/my_pointers.py` and test with:
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_pointers --sample pointers.json --json

Expected sample JSON:
  [{"id": "rec-1", "timestamp": "2026-12-28T14:20:00+08:00", "uri": "media://audio/2026/rec-1.m4a", "summary": "Key takeaways from design review"}]
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable

from lever_secondbrain.capture.adapters.platforms.common import iter_files, to_local
from lever_secondbrain.capture.writer import CaptureEntry
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path


class ExampleSummaryPointerAdapter:
    name = "example_summary_pointer"
    description = "DIY example summary_pointer adapter implementing minimal iter_entries(path)"
    default_source = "example-pointer"
    source_kind = "summary_pointer"
    suffixes = (".json",)

    def iter_entries(self, path: Path) -> Iterable[CaptureEntry]:
        for file in iter_files(path, self.suffixes):
            if is_protected_path(file):
                continue
            try:
                rows = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(rows, list):
                continue
            for idx, row in enumerate(rows, start=1):
                if not isinstance(row, dict):
                    continue
                summary = str(row.get("summary") or "").strip()
                uri = str(row.get("uri") or "").strip()
                if not summary or has_stop_marker(summary):
                    continue
                ts = to_local(row.get("timestamp"))
                if ts is None:
                    continue
                raw_id = str(row.get("id") or "").strip()
                if raw_id:
                    eid = f"ptr-{raw_id}"
                else:
                    digest = hashlib.sha256(f"{uri}|{summary}".encode("utf-8")).hexdigest()[:12]
                    eid = f"ptr-{digest}"
                yield CaptureEntry(
                    timestamp=ts,
                    source=self.default_source,
                    role="record",
                    kind="reference",
                    content=summary,
                    entry_id=eid,
                    origin=uri or f"file:{file.name}#{idx}",
                )


ADAPTER = ExampleSummaryPointerAdapter()
