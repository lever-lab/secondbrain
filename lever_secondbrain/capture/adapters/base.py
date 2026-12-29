"""Minimal protocol and source-kind metadata for capture adapters."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Literal, Protocol

from lever_secondbrain.capture.writer import CaptureEntry, WriteResult, append_entry

SourceKind = Literal["stream", "snapshot_diff", "batch_import", "summary_pointer"]
SOURCE_KINDS: tuple[str, ...] = ("stream", "snapshot_diff", "batch_import", "summary_pointer")
DEFAULT_SOURCE_KIND: SourceKind = "stream"


def normalize_source_kind(value: object) -> SourceKind:
    """Validate and return a canonical adapter source_kind (default: 'stream')."""
    if value is None:
        return DEFAULT_SOURCE_KIND
    if isinstance(value, str) and value in SOURCE_KINDS:
        return value  # type: ignore[return-value]
    raise ValueError(
        f"invalid source_kind {value!r}; expected one of {', '.join(SOURCE_KINDS)}"
    )


class CaptureAdapter(Protocol):
    """Any DIY adapter only needs to yield CaptureEntry objects."""

    name: str
    source_kind: SourceKind

    def iter_entries(self) -> Iterable[CaptureEntry]:
        ...


def ingest_from_adapter(adapter: CaptureAdapter, repo_root: Path | None = None) -> list[WriteResult]:
    """Run any DIY adapter through the single unified capture socket."""
    results: list[WriteResult] = []
    for entry in adapter.iter_entries():
        results.append(append_entry(entry, repo_root=repo_root))
    return results
