"""Format and integrity validator for sb-mem-v2 daily files."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from .writer import ID_LINE_RE

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclasses.dataclass(frozen=True)
class ValidationReport:
    ok: bool
    files_checked: int
    entries_checked: int
    errors: list[str]


def validate_file(path: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    if text.endswith("\n"):
        text = text[:-1]
    lines = [
        (ln[:-1] if ln.endswith("\r") else ln)
        for ln in (text.split("\n") if text else [])
    ]

    if len(lines) < 5 or lines[0] != "---":
        return 0, [f"{path.name}: missing YAML frontmatter"]

    try:
        end_idx = lines.index("---", 1)
    except ValueError:
        return 0, [f"{path.name}: unclosed YAML frontmatter"]

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()

    if meta.get("schema") != "sb-mem-v2":
        errors.append(f"{path.name}: expected schema sb-mem-v2, got {meta.get('schema')!r}")
    if not DATE_RE.match(meta.get("date", "")):
        errors.append(f"{path.name}: invalid date {meta.get('date')!r}")
    if not meta.get("source"):
        errors.append(f"{path.name}: missing source in frontmatter")

    seen_ids: set[str] = set()
    entry_count = 0
    for idx, line in enumerate(lines[end_idx + 1 :], start=end_idx + 2):
        # Only canonical entry headings delimit entries; verbatim colliding lines
        # inside bodies are bijectively escaped at write time and restored on read.
        m = ID_LINE_RE.match(line)
        if m:
            eid = m.group(1)
            if eid in seen_ids:
                errors.append(f"{path.name}:{idx}: duplicate entry id: {eid}")
            seen_ids.add(eid)
            entry_count += 1

    if entry_count == 0:
        errors.append(f"{path.name}: no entries found")

    return entry_count, errors


def validate_memory_dir(memory_dir: Path) -> ValidationReport:
    if not memory_dir.is_dir():
        return ValidationReport(ok=True, files_checked=0, entries_checked=0, errors=[])

    files_checked = 0
    entries_checked = 0
    all_errors: list[str] = []

    for md in sorted(memory_dir.rglob("*.md")):
        files_checked += 1
        count, errs = validate_file(md)
        entries_checked += count
        all_errors.extend(errs)

    return ValidationReport(
        ok=len(all_errors) == 0,
        files_checked=files_checked,
        entries_checked=entries_checked,
        errors=all_errors,
    )
