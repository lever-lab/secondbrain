"""Legacy sb-day-1 / sb-row daily Markdown archives -> sb-mem-v2 dialogue entries.

Reads daily files written by the legacy archive format (read-only input)::

    # <day> · <family>
    <!-- sb-day-1 {...} -->
    ### <YYYY-MM-DD HH:MM:SS.mmm> · <role label> · ...
    <!-- sb-row {json} -->
    ~~~
    <verbatim body>
    ~~~

Unlike the one-time ``migrate_v1`` converter, this adapter plugs into the normal
capture CLI (``run``) and the 2-minute ``tick``, so it supports the incremental
cursor and can be listed in ``.runtime/capture_sources.toml``.

Entry ids of ``user`` rows use the same scheme as ``migrate_v1`` (``v1-<rev[:16]>``),
so rows that were already migrated are recognised as duplicates and never written
twice. In legacy Grok archives a reply summary shares its ``rev`` with the user
row, so every non-``user`` role gets a role suffix (``v1-<rev[:16]>-<role>``,
for example ``v1-<rev[:16]>-assistant``) and is no longer dropped as a duplicate.

Options (environment variables, so the tick config needs no extra keys):
  SB_SBDAY1_SOURCE_PREFIX   only keep rows whose ``source`` starts with this prefix
                            (default: empty = keep every source)
  SB_SBDAY1_ROLES           comma-separated roles to keep (default: ``user``).
                            The default matches migrated Grok day files, where the
                            user row and its reply summary share one ``rev`` and
                            therefore one entry id, so only the user row was kept.
"""

from __future__ import annotations

import dataclasses
import re
import os
from pathlib import Path

from lever_secondbrain.capture.migrate_v1 import parse_v1_day, row_to_entry
from lever_secondbrain.capture.writer import CaptureEntry

from .common import ParseResult


def with_role_scoped_id(entry: CaptureEntry) -> CaptureEntry:
    """Keep user ids unchanged; give other roles a deterministic role suffix."""
    if entry.role == "user" or not entry.entry_id:
        return entry
    suffix = "-" + entry.role
    if entry.entry_id.endswith(suffix):
        return entry
    return dataclasses.replace(entry, entry_id=entry.entry_id + suffix)


class SbDay1Adapter:
    name = "sb_day1"
    description = "Legacy sb-day-1/sb-row daily Markdown archives (ids identical to migrate_v1)"
    default_source = "legacy-v1"
    suffixes = (".md",)

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        prefix = os.environ.get("SB_SBDAY1_SOURCE_PREFIX", "").strip()
        roles_raw = os.environ.get("SB_SBDAY1_ROLES", "user")
        roles = {r.strip() for r in roles_raw.split(",") if r.strip()}
        # Origin paths are relative to the scanned directory. The incremental tick
        # parses one file at a time, so anchor a single file at the directory three
        # levels up (<family>/<YYYY>/<MM>/<day>.md), matching a directory scan.
        src_root = path if path.is_dir() else self._file_root(path)
        seen: set[str] = set()
        for file in self._files(path):
            result.files_scanned += 1
            try:
                is_legacy, rows, errors = parse_v1_day(file)
            except OSError as exc:
                result.errors.append(f"{file.name}: read error ({exc})")
                continue
            if not is_legacy:
                continue
            result.errors.extend(errors)
            for row in rows:
                try:
                    entry = row_to_entry(row, file, src_root)
                except ValueError:
                    # Same rows migrate_v1 skips (for example an empty body).
                    continue
                if prefix and not entry.source.startswith(prefix):
                    continue
                if roles and entry.role not in roles:
                    continue
                entry = with_role_scoped_id(entry)
                if source:
                    entry = dataclasses.replace(entry, source=source)
                if machine_id:
                    entry = dataclasses.replace(entry, machine_id=machine_id)
                key = f"{entry.source}|{entry.entry_id}"
                if key in seen:
                    continue
                seen.add(key)
                result.entries.append(entry)
        return result

    @staticmethod
    def _file_root(file: Path) -> Path:
        parents = file.resolve().parents
        if len(parents) >= 4 and re.fullmatch(r"\d{4}", parents[1].name) and re.fullmatch(r"\d{2}", parents[0].name):
            return parents[3]
        return parents[0]

    @staticmethod
    def _files(path: Path) -> list[Path]:
        if path.is_file():
            return [path]
        if not path.is_dir():
            return []
        return [
            p
            for p in sorted(path.rglob("*.md"))
            if p.is_file() and not p.name.startswith("._")
        ]
