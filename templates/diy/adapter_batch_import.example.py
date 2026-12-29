"""Tier-3 DIY template: `batch_import` adapter (stdlib only, Python 3.9+).

`batch_import` adapters are for deliberate, explicit historical imports via
`python3 -m lever_secondbrain.capture.cli run local:<slug> --src <dir>`. Scheduled `tick`
jobs intentionally refuse `batch_import` sources to prevent accidental bulk re-imports.

Copy to `.runtime/adapters/my_archive.py` and test with:
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_archive --sample ./archive_dir --json
"""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.adapters.platforms.common import ParseResult, iter_files
from lever_secondbrain.capture.writer import CaptureEntry
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path


class ExampleBatchImportAdapter:
    name = "example_batch_import"
    description = "DIY example batch_import adapter for one-shot plain-text/Markdown archive imports"
    default_source = "example-archive"
    source_kind = "batch_import"
    suffixes = (".md", ".txt")

    def parse_batch(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
        rules_path: Path | None = None,
        media_mount: str | None = None,
    ) -> tuple[ParseResult, dict[str, Any]]:
        del rules_path, media_mount  # Optional hooks available for custom routing
        result = ParseResult()
        src_label = source or self.default_source
        base = path if path.is_dir() else path.parent
        skipped_privacy = 0
        skipped_empty = 0

        for file in iter_files(path, self.suffixes):
            if is_protected_path(file, base):
                result.ignored_files += 1
                skipped_privacy += 1
                continue
            result.files_scanned += 1
            try:
                text = file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                result.errors.append(f"{file.name}: cannot read ({exc})")
                continue
            if not text.strip():
                skipped_empty += 1
                continue
            if has_stop_marker(text):
                result.ignored_files += 1
                skipped_privacy += 1
                continue

            rel = file.relative_to(base).as_posix() if path.is_dir() else file.name
            ts = dt.datetime.fromtimestamp(file.stat().st_mtime).astimezone().replace(microsecond=0)
            digest = hashlib.sha256(f"{rel}|{text}".encode("utf-8")).hexdigest()[:12]
            result.entries.append(
                CaptureEntry(
                    timestamp=ts,
                    source=src_label,
                    role="import",
                    kind="reference",
                    content=text.strip(),
                    entry_id=f"batch-{digest}",
                    origin=f"archive:{rel}",
                    machine_id=machine_id,
                )
            )

        summary = {
            "files_scanned": result.files_scanned,
            "entries_emitted": len(result.entries),
            "skipped_privacy": skipped_privacy,
            "skipped_empty": skipped_empty,
            "skipped_total": skipped_privacy + skipped_empty,
        }
        return result, summary

    def parse_path(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> ParseResult:
        parsed, _ = self.parse_batch(path, source=source, machine_id=machine_id)
        return parsed


ADAPTER = ExampleBatchImportAdapter()
