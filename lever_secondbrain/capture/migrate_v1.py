"""One-time lossless converter: legacy v1 sb-day-1 / sb-row daily files -> sb-mem-v2.

Legacy layout (read-only input):
    # <day> · <family>
    <!-- sb-day-1 {...} -->
    ### <YYYY-MM-DD HH:MM:SS.mmm> · <role label> · ...
    <!-- sb-row {json} -->
    ~~~
    <verbatim body, exactly json["bytes"] UTF-8 bytes>
    ~~~

Bodies are sliced by the byte count, so code fences, headings or sb-row look-alikes
inside a message are preserved verbatim. Every write goes through writer.append_entry.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.validator import validate_file
from lever_secondbrain.capture.writer import CaptureEntry, append_entry, load_paths, sanitize_slug, target_file_path
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

V1_TZ = dt.timezone(dt.timedelta(hours=8))  # legacy daily files render times in UTC+8
DAY_HEADER = b"<!-- sb-day-1 "
ROW_DECL = re.compile(rb"<!-- sb-row (\{[^\n]+\}) -->\n(~{3,})\n")
ROW_MARK = b"<!-- sb-row "
HEADING_RE = re.compile(r"^### (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?) · ([^·\n]+?) ·", re.M)
FILE_DAY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
KIND_TO_ROLE = {"user": "user", "assistant": "assistant", "confirmation": "record", "progress": "record"}
LABEL_TO_ROLE = {"本人": "user", "Agent 答复": "assistant", "确认记录": "record", "确认问答": "record", "Agent 进度": "record"}


def _heading_before(raw: bytes, start: int) -> tuple[str | None, str | None]:
    """Return (timestamp text, role label) from the nearest '### ' heading above a row."""
    chunk = raw[max(0, start - 2000) : start].decode("utf-8", errors="replace")
    matches = list(HEADING_RE.finditer(chunk))
    if not matches:
        return None, None
    return matches[-1].group(1), matches[-1].group(2).strip()


def parse_v1_day(path: Path) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Parse one legacy file. Returns (is_sb_day_1, rows, errors)."""
    raw = path.read_bytes()
    hdr_idx = raw.find(DAY_HEADER, 0, 4096)
    if hdr_idx < 0:
        return False, [], []
    hdr_nl = raw.find(b"\n", hdr_idx)
    if hdr_nl > 0 and raw[hdr_nl - 1 : hdr_nl] == b"\r":
        # File itself uses CRLF line endings (e.g. Windows text write/checkout);
        # restore LF so original byte counts, fences, and sha256 remain valid.
        raw = raw.replace(b"\r\n", b"\n")
    errors: list[str] = []
    rows: list[dict[str, Any]] = []
    originals: dict[str, bytes] = {}
    offset = 0
    while True:
        start = raw.find(ROW_MARK, offset)
        if start < 0:
            break
        line_no = raw.count(b"\n", 0, start) + 1
        hit = ROW_DECL.match(raw, start)
        if hit is None:
            errors.append(f"{path.name}:{line_no}: malformed sb-row declaration")
            offset = start + len(ROW_MARK)
            continue
        try:
            meta = json.loads(hit.group(1))
            if not isinstance(meta, dict):
                raise ValueError("metadata is not an object")
        except ValueError as exc:
            errors.append(f"{path.name}:{line_no}: invalid sb-row JSON ({exc})")
            offset = hit.end()
            continue
        fence = hit.group(2)
        size = meta.get("bytes")
        alias = meta.get("same_body_as")
        if alias is not None:
            body = originals.get(alias) if isinstance(alias, str) else None
            if body is None:
                errors.append(f"{path.name}:{line_no}: same_body_as reference not found in this file")
                offset = hit.end()
                continue
            offset = hit.end()
        else:
            if type(size) is not int or size < 0 or hit.end() + size > len(raw):
                errors.append(f"{path.name}:{line_no}: invalid body byte count")
                offset = hit.end()
                continue
            body = raw[hit.end() : hit.end() + size]
            tail = raw[hit.end() + size : hit.end() + size + len(fence) + 1]
            if tail != b"\n" + fence:
                errors.append(f"{path.name}:{line_no}: closing fence mismatch (byte count drift)")
                offset = hit.end()
                continue
            offset = hit.end() + size
            if isinstance(meta.get("rev"), str):
                originals[meta["rev"]] = body
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{path.name}:{line_no}: body is not valid UTF-8")
            continue
        sha = meta.get("sha256")
        if isinstance(sha, str) and alias is None and hashlib.sha256(body).hexdigest() != sha:
            errors.append(f"{path.name}:{line_no}: body sha256 mismatch (content changed since archiving)")
            continue
        heading_ts, heading_label = _heading_before(raw, start)
        rows.append({"meta": meta, "text": text, "line": line_no, "heading_ts": heading_ts, "heading_label": heading_label})
    return True, rows, errors


def _row_timestamp(row: dict[str, Any], path: Path) -> dt.datetime | None:
    at = row["meta"].get("at")
    if type(at) is int:
        return dt.datetime.fromtimestamp(at / 1000, V1_TZ).replace(tzinfo=None)
    if row["heading_ts"]:
        return dt.datetime.fromisoformat(row["heading_ts"])
    day = row["meta"].get("archive_day")
    if not (isinstance(day, str) and FILE_DAY_RE.fullmatch(day)):
        m = FILE_DAY_RE.search(path.name)
        day = m.group(1) if m else None
    return dt.datetime.fromisoformat(day) if day else None


def row_to_entry(row: dict[str, Any], path: Path, src_root: Path) -> CaptureEntry:
    meta = row["meta"]
    ts = _row_timestamp(row, path)
    if ts is None:
        raise ValueError("no timestamp and no archive day")
    text = row["text"]
    if not text.strip():
        raise ValueError("empty body")
    source = meta.get("source") if isinstance(meta.get("source"), str) and meta.get("source") else "legacy-v1"
    kind = meta.get("kind")
    role = KIND_TO_ROLE.get(kind) or LABEL_TO_ROLE.get(row["heading_label"] or "") or "import"
    rev = meta.get("rev") if isinstance(meta.get("rev"), str) else None
    rid = meta.get("id") if isinstance(meta.get("id"), str) else None
    entry_id = "v1-" + (rev or rid or hashlib.sha256(text.encode("utf-8")).hexdigest())[:16]

    try:
        rel = path.relative_to(src_root).as_posix()
    except ValueError:
        rel = path.name
    origin = [f"v1: {rel}"]
    if isinstance(kind, str):
        origin.append(f"kind: {kind}")
    if type(meta.get("at")) is int:
        origin.append("at: " + dt.datetime.fromtimestamp(meta["at"] / 1000, V1_TZ).isoformat(timespec="milliseconds"))
    elif row["heading_ts"]:
        origin.append(f"at: {row['heading_ts']}")
    else:
        origin.append("at: unknown")
    if isinstance(meta.get("thread"), str):
        origin.append(f"thread: {meta['thread'][:20]}")
    if isinstance(meta.get("same_body_as"), str):
        origin.append(f"same_body_as: {meta['same_body_as'][:16]}")
    return CaptureEntry(
        timestamp=ts,
        source=source,
        role=role,  # type: ignore[arg-type]
        content=text,
        kind="dialogue",
        entry_id=entry_id,
        origin=" | ".join(origin),
        # Legacy thread id keeps a cross-day conversation reconstructable as one session.
        session=meta["thread"] if isinstance(meta.get("thread"), str) and meta.get("thread") else None,
    )


def _iter_sources(src: Path) -> list[Path]:
    if src.is_file():
        return [src]
    return sorted(p for p in src.rglob("*.md") if p.is_file())


def migrate(src: Path, repo_root: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    paths = load_paths(repo_root)
    src_root = src if src.is_dir() else src.parent
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "files_scanned": 0,
        "files_legacy": 0,
        "files_skipped_non_legacy": 0,
        "rows_parsed": 0,
        "rows_written": 0,
        "rows_would_write": 0,
        "duplicates_skipped": 0,
        "validation_passed": 0,
        "validation_failed": 0,
        "errors": [],
    }
    touched: set[Path] = set()
    seen_ids: dict[Path, set[str]] = {}
    for path in _iter_sources(src):
        report["files_scanned"] += 1
        try:
            is_legacy, rows, errors = parse_v1_day(path)
        except OSError as exc:
            report["errors"].append(f"{path.name}: read error ({exc})")
            continue
        if not is_legacy:
            report["files_skipped_non_legacy"] += 1
            continue
        report["files_legacy"] += 1
        report["errors"].extend(errors)
        for row in rows:
            report["rows_parsed"] += 1
            try:
                entry = row_to_entry(row, path, src_root)
                source_slug = sanitize_slug(entry.source)
                dest = target_file_path(paths, entry, source_slug)
            except ValueError as exc:
                report["errors"].append(f"{path.name}:{row['line']}: {exc}")
                continue
            if dest not in seen_ids:
                ids: set[str] = set()
                if dest.is_file():
                    from lever_secondbrain.capture.writer import ID_LINE_RE

                    ids = {m.group(1) for m in map(ID_LINE_RE.match, dest.read_text(encoding="utf-8").splitlines()) if m}
                seen_ids[dest] = ids
            if entry.entry_id in seen_ids[dest]:
                report["duplicates_skipped"] += 1
                continue
            seen_ids[dest].add(entry.entry_id or "")
            if dry_run:
                report["rows_would_write"] += 1
                continue
            result = append_entry(entry, repo_root=repo_root)
            if result.status == "written":
                report["rows_written"] += 1
                touched.add(result.path)
            else:
                report["duplicates_skipped"] += 1
    for dest in sorted(touched):
        _, errs = validate_file(dest)
        if errs:
            report["validation_failed"] += 1
            report["errors"].extend(errs)
        else:
            report["validation_passed"] += 1
    report["ok"] = not report["errors"] and report["validation_failed"] == 0
    return report


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Convert legacy v1 sb-day-1 daily files into sb-mem-v2")
    parser.add_argument("--src", type=Path, required=True, help="Legacy daily file or directory (read-only)")
    parser.add_argument("--dry-run", action="store_true", help="Parse and report without writing")
    parser.add_argument("--report-json", type=Path, default=None, help="Write the full report as JSON")
    parser.add_argument("--root", type=Path, default=None, help="Target repository root override")
    args = parser.parse_args(argv)
    if not args.src.exists():
        print(f"ERROR: source not found: {args.src}", file=sys.stderr)
        return 2
    report = migrate(args.src, repo_root=args.root, dry_run=args.dry_run)
    mode = "dry-run" if args.dry_run else "convert"
    print(
        f"[{mode}] files_scanned={report['files_scanned']} legacy={report['files_legacy']} "
        f"rows_parsed={report['rows_parsed']} written={report['rows_written']} "
        f"would_write={report['rows_would_write']} duplicates={report['duplicates_skipped']} "
        f"validation_passed={report['validation_passed']} validation_failed={report['validation_failed']} "
        f"errors={len(report['errors'])}"
    )
    for err in report["errors"][:20]:
        print(f"ERROR: {err}", file=sys.stderr)
    if args.report_json:
        args.report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
