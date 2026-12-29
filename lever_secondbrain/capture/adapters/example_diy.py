"""Generic example of a DIY adapter (e.g. daily wellness or device metric summary)."""

from __future__ import annotations

import datetime as dt
from typing import Iterable

from lever_secondbrain.capture.writer import CaptureEntry


class DailyMetricAdapter:
    """Example adapter that turns structured daily metric rows into sb-mem-v2 records."""

    def __init__(self, name: str, stream_kind: str, rows: list[dict[str, str]]) -> None:
        self.name = name
        self.stream_kind = stream_kind
        self.rows = rows

    def iter_entries(self) -> Iterable[CaptureEntry]:
        for row in self.rows:
            ts = dt.datetime.fromisoformat(row["timestamp"])
            yield CaptureEntry(
                timestamp=ts,
                source=self.name,
                role="record",
                kind=self.stream_kind,
                content=row["summary"],
                entry_id=row.get("id"),
                origin=row.get("origin"),
            )
