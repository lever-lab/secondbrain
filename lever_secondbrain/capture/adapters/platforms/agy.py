"""Google Antigravity (AGY) local conversation logs (transcript_full.jsonl).

Directory layout:
  ~/.gemini/antigravity/brain/<conversation-uuid>/.system_generated/logs/transcript_full.jsonl

Rows: {step_index, source, type, status, created_at, content, tool_calls, thinking, ...}.
- Directory scans match ``transcript_full.jsonl`` only, avoiding truncated compact
  ``transcript.jsonl`` files and duplicate copies under ``chunks/``.
- Internal child sessions (subagents and automated workflow children) are filtered
  before emission:
  1. When ``<agy_root>/conversation_summaries.db`` exists, read-only lookup checks
     ``parent_conversation_id``, ``nesting_depth``, and nested protobuf UUID paths
     ``17.5`` / ``17.12.1.1`` in ``raw_summary``. Fresh transcripts missing from both
     the DB and ``<agy_root>/presence/<cid>.lock`` are held back briefly without
     advancing the cursor so in-flight children never leak at Step 0.
  2. Transcript fallback skips sessions with no ``USER_INPUT`` or whose
     ``PLANNER_RESPONSE`` invokes the structured ``finish`` tool with a ``result``
     argument.
- ``USER_INPUT`` rows unwrap the ``<USER_REQUEST>`` runtime envelope and map to ``user``.
  Consecutive identical ``USER_INPUT`` retries (with no intervening planner reply) keep
  the first occurrence so incremental captures stay idempotent.
- ``PLANNER_RESPONSE`` rows with non-empty ``content`` map to ``assistant`` when they
  have no ``tool_calls`` and to ``record`` when paired with ``tool_calls``.
- ``GENERIC``, ``SYSTEM_MESSAGE``, ``ERROR_MESSAGE``, and non-``DONE`` rows are skipped.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

from lever_secondbrain.capture.noise import is_injected_user_noise

from .common import ParseResult, iter_files, make_entry, read_jsonl_from_offset, to_local

_USER_OPEN = "<USER_REQUEST>"
_USER_CLOSE = "</USER_REQUEST>"
_TRAILING_RUNTIME_RE = re.compile(
    r"^(?:\s*<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</\1>)*\s*$",
    re.DOTALL,
)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SHA256_HEX_RE = re.compile(r"[0-9a-fA-F]{64}")
DEFAULT_SETTLE_SECONDS = 180.0


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def unwrap_user_request(content: str) -> str:
    """Strip AGY runtime XML envelopes around a user message while keeping inner bytes intact."""
    if not content.startswith(_USER_OPEN):
        return content
    end = content.rfind(_USER_CLOSE)
    if end < len(_USER_OPEN):
        return content
    tail = content[end + len(_USER_CLOSE) :]
    if not _TRAILING_RUNTIME_RE.match(tail):
        return content
    inner = content[len(_USER_OPEN) : end]
    if inner.startswith("\r\n"):
        inner = inner[2:]
    elif inner.startswith("\n"):
        inner = inner[1:]
    if inner.endswith("\r\n"):
        inner = inner[:-2]
    elif inner.endswith("\n"):
        inner = inner[:-1]
    return inner


def _session_id_for(file: Path) -> str:
    parents = file.parents
    if file.parent.name == "logs" and len(parents) >= 3 and parents[1].name == ".system_generated":
        return parents[2].name
    if file.stem in ("transcript_full", "transcript") and file.parent.name:
        return file.parent.name
    return file.stem


def _agy_root_for(file: Path) -> Path | None:
    parents = file.resolve().parents
    if (
        len(parents) >= 5
        and parents[0].name == "logs"
        and parents[1].name == ".system_generated"
        and parents[3].name == "brain"
    ):
        return parents[4]
    return None


def _is_chunk_copy(file: Path) -> bool:
    return file.parent.name == "chunks" or (len(file.parents) >= 2 and file.parents[1].name == "chunks")


def _has_truncated_content(row: dict[str, Any]) -> bool:
    truncated = row.get("truncated_fields")
    return isinstance(truncated, list) and "content" in truncated


def _is_done(row: dict[str, Any]) -> bool:
    return row.get("status") in (None, "DONE")


def _eof_offset(file: Path, start_offset: int) -> int:
    try:
        return max(start_offset, int(file.stat().st_size))
    except OSError:
        return start_offset


def _calls_finish_tool(row: dict[str, Any]) -> bool:
    if row.get("type") != "PLANNER_RESPONSE":
        return False
    tool_calls = row.get("tool_calls")
    if not isinstance(tool_calls, list):
        return False
    for tc in tool_calls:
        if not isinstance(tc, dict) or tc.get("name") != "finish":
            continue
        args = tc.get("args")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                continue
        if isinstance(args, dict) and "result" in args:
            return True
    return False


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    end = len(buf)
    while pos < end:
        byte = buf[pos]
        pos += 1
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return val, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint overflow")
    raise ValueError("truncated varint")


def _iter_proto_fields(buf: bytes) -> Iterator[tuple[int, int, Any]]:
    pos = 0
    end = len(buf)
    while pos < end:
        try:
            tag, pos = _decode_varint(buf, pos)
        except ValueError:
            return
        field = tag >> 3
        wire = tag & 7
        if field == 0:
            return
        if wire == 0:
            try:
                val, pos = _decode_varint(buf, pos)
            except ValueError:
                return
            yield field, wire, val
        elif wire == 1:
            if pos + 8 > end:
                return
            yield field, wire, buf[pos : pos + 8]
            pos += 8
        elif wire == 2:
            try:
                length, pos = _decode_varint(buf, pos)
            except ValueError:
                return
            if pos + length > end:
                return
            yield field, wire, buf[pos : pos + length]
            pos += length
        elif wire == 5:
            if pos + 4 > end:
                return
            yield field, wire, buf[pos : pos + 4]
            pos += 4
        else:
            return


def _is_other_uuid(raw: bytes, self_cid: str) -> bool:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return bool(_UUID_RE.match(text)) and text.lower() != self_cid.lower()


def _proto_has_parent_uuid(blob: Any, self_cid: str) -> bool:
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    elif isinstance(blob, bytearray):
        blob = bytes(blob)
    if not isinstance(blob, bytes) or not blob:
        return False
    for f1, w1, v1 in _iter_proto_fields(blob):
        if f1 != 17 or w1 != 2:
            continue
        for f2, w2, v2 in _iter_proto_fields(v1):
            if f2 == 5 and w2 == 2 and _is_other_uuid(v2, self_cid):
                return True
            if f2 == 12 and w2 == 2:
                for f3, w3, v3 in _iter_proto_fields(v2):
                    if f3 == 1 and w3 == 2:
                        for f4, w4, v4 in _iter_proto_fields(v3):
                            if f4 == 1 and w4 == 2 and _is_other_uuid(v4, self_cid):
                                return True
    return False


def _db_signature(db_path: Path) -> tuple[int, int, bytes, int, int, str]:
    db_st = db_path.stat()
    try:
        with db_path.open("rb") as fh:
            hdr = fh.read(100)
        # SQLite file change counter (bytes 24..28) + version-valid-for (92..96)
        db_hdr_sig = hdr[24:28] + hdr[92:96]
    except OSError:
        db_hdr_sig = b""
    wal_path = Path(str(db_path) + "-wal")
    try:
        wal_st = wal_path.stat()
        wal_size = int(wal_st.st_size)
        wal_mtime = int(wal_st.st_mtime_ns)
        h = hashlib.sha256()
        with wal_path.open("rb") as wfh:
            if wal_size <= 2 * 1024 * 1024:
                h.update(wfh.read())
            else:
                h.update(wfh.read(4096))
                wfh.seek(max(0, wal_size - 4096))
                h.update(wfh.read(4096))
        wal_digest = h.hexdigest()
    except OSError:
        wal_mtime, wal_size, wal_digest = 0, 0, ""
    return (int(db_st.st_mtime_ns), int(db_st.st_size), db_hdr_sig, wal_mtime, wal_size, wal_digest)


def _load_summary_index(db_path: Path) -> dict[str, bool] | None:
    base_uri = db_path.resolve().as_uri()
    rows = None
    for uri in (f"{base_uri}?mode=ro", f"{base_uri}?mode=ro&immutable=1"):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            rows = conn.execute(
                "SELECT conversation_id, parent_conversation_id, nesting_depth, raw_summary "
                "FROM conversation_summaries"
            ).fetchall()
            break
        except sqlite3.OperationalError:
            rows = None
        except sqlite3.Error:
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    if rows is None:
        return None
    index: dict[str, bool] = {}
    for cid, parent_id, nesting_depth, raw_summary in rows:
        if not isinstance(cid, str) or not cid:
            continue
        is_child = (
            bool(isinstance(parent_id, str) and parent_id.strip())
            or bool(isinstance(nesting_depth, int) and not isinstance(nesting_depth, bool) and nesting_depth > 0)
            or _proto_has_parent_uuid(raw_summary, cid)
        )
        index[cid] = is_child
    return index


def _native_step_id(row: dict[str, Any]) -> str | None:
    step_index = row.get("step_index")
    if isinstance(step_index, int) and not isinstance(step_index, bool):
        return f"step-{step_index}"
    return None


class AgyAdapter:
    name = "agy"
    description = "Google Antigravity (AGY) local conversation logs (transcript_full.jsonl)"
    default_source = "agy"
    suffixes = ("transcript_full.jsonl",)

    def __init__(self, *, settle_seconds: float = DEFAULT_SETTLE_SECONDS) -> None:
        self.settle_seconds = float(settle_seconds)
        self._summary_cache: dict[Path, tuple[tuple[int, int, bytes, int, int, str], dict[str, bool]]] = {}

    def _summary_status(self, file: Path, cid: str) -> str:
        """Return 'child', 'top', 'hold', 'db_error', or 'unknown' from sibling summary DB & presence lock."""
        agy_root = _agy_root_for(file)
        if agy_root is None:
            return "unknown"
        db_path = agy_root / "conversation_summaries.db"
        if not db_path.is_file():
            return "unknown"
        try:
            sig = _db_signature(db_path)
        except OSError:
            return "db_error"
        cached = self._summary_cache.get(db_path)
        used_cache = False
        if cached is not None and cached[0] == sig:
            index: dict[str, bool] | None = cached[1]
            used_cache = True
        else:
            index = _load_summary_index(db_path)
            if index is not None:
                self._summary_cache[db_path] = (sig, index)
        if index is None:
            return "db_error"
        # If a cache hit does not contain `cid`, force one fresh DB read to prevent
        # stale-cache false holds on coarse-mtime filesystems (e.g. Linux ext4).
        if used_cache and cid not in index:
            fresh = _load_summary_index(db_path)
            if fresh is not None:
                try:
                    sig = _db_signature(db_path)
                except OSError:
                    pass
                self._summary_cache[db_path] = (sig, fresh)
                index = fresh
        if cid in index:
            return "child" if index[cid] else "top"
        presence_lock = agy_root / "presence" / f"{cid}.lock"
        if presence_lock.exists():
            return "top"
        try:
            age = time.time() - file.stat().st_mtime
        except OSError:
            return "unknown"
        if age < self.settle_seconds:
            return "hold"
        return "unknown"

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
        src = source or self.default_source
        if _is_chunk_copy(file):
            return result, start_offset, dict(prev_meta or {})
        meta = dict(prev_meta or {})
        session = _session_id_for(file)

        def _strip_legacy_user_meta(src_meta: dict[str, Any]) -> dict[str, Any]:
            cleaned = dict(src_meta)
            raw_legacy = cleaned.pop("last_user_content", None)
            existing_sha = cleaned.get("last_user_sha256")
            if _valid_sha256(existing_sha):
                cleaned["last_user_sha256"] = existing_sha.lower()
            else:
                cleaned.pop("last_user_sha256", None)
                if isinstance(raw_legacy, str) and raw_legacy:
                    cleaned["last_user_sha256"] = hashlib.sha256(raw_legacy.encode("utf-8")).hexdigest()
            return cleaned

        if meta.get("is_internal_workflow"):
            result.files_scanned += 1
            result.ignored_files += 1
            new_meta = _strip_legacy_user_meta(meta)
            new_meta["is_internal_workflow"] = True
            return result, _eof_offset(file, start_offset), new_meta

        db_status = self._summary_status(file, session)
        if db_status == "child":
            result.files_scanned += 1
            result.ignored_files += 1
            new_meta = _strip_legacy_user_meta(meta)
            new_meta["is_internal_workflow"] = True
            return result, _eof_offset(file, start_offset), new_meta
        if db_status == "hold":
            # Keep files_scanned=0 and offset unchanged so capture holds this fresh
            # unindexed transcript until DB/presence/finish resolves its origin.
            return result, start_offset, _strip_legacy_user_meta(meta)
        if db_status == "db_error":
            result.errors.append(f"{file.name}: agy summary DB unreadable; child filter degraded")

        result.files_scanned += 1
        start_lineno = int(meta.get("lineno", 1)) if start_offset > 0 else 1
        rows, next_offset, next_lineno = read_jsonl_from_offset(
            file, result.errors, start_offset=start_offset, start_lineno=start_lineno
        )
        prev_user_sha: str | None = None
        if start_offset > 0:
            raw_sha = meta.get("last_user_sha256")
            if _valid_sha256(raw_sha):
                prev_user_sha = raw_sha.lower()
            else:
                legacy_text = meta.get("last_user_content")
                if isinstance(legacy_text, str) and legacy_text:
                    prev_user_sha = hashlib.sha256(legacy_text.encode("utf-8")).hexdigest()

        new_meta: dict[str, Any] = {
            "lineno": next_lineno,
            "has_user_input": bool(meta.get("has_user_input")) if start_offset > 0 else False,
            "is_internal_workflow": bool(meta.get("is_internal_workflow")) if start_offset > 0 else False,
        }
        if prev_user_sha is not None:
            new_meta["last_user_sha256"] = prev_user_sha

        if not rows:
            if (not new_meta["has_user_input"] or new_meta["is_internal_workflow"]) and start_offset > 0:
                result.ignored_files += 1
            return result, next_offset, new_meta

        is_internal_workflow = bool(new_meta["is_internal_workflow"]) or any(
            _calls_finish_tool(row) for _, row in rows
        )
        new_meta["is_internal_workflow"] = is_internal_workflow
        if is_internal_workflow:
            result.ignored_files += 1
            return result, next_offset, new_meta

        has_user_input = bool(new_meta["has_user_input"]) or any(
            row.get("type") == "USER_INPUT" and _is_done(row) and row.get("source") != "SYSTEM"
            for _, row in rows
        )
        new_meta["has_user_input"] = has_user_input
        if not has_user_input:
            # Subagent transcripts contain only SYSTEM_MESSAGE / internal steps; skip while
            # keeping files_scanned=1 and marking ignored_files=1 so probes do not false-alarm.
            result.ignored_files += 1
            return result, next_offset, new_meta

        seen: set[str] = set()
        last_user_sha256: str | None = prev_user_sha
        filtered_noise = 0

        for lineno, row in rows:
            if not _is_done(row):
                continue
            typ = row.get("type")
            if typ == "USER_INPUT":
                if row.get("source") == "SYSTEM":
                    continue
                raw = row.get("content")
                if not isinstance(raw, str):
                    continue
                if _has_truncated_content(row):
                    result.errors.append(
                        f"{file.name}:{lineno}: truncated USER_INPUT content (use transcript_full.jsonl)"
                    )
                    continue
                content = unwrap_user_request(raw)
                if not content.strip():
                    continue
                if is_injected_user_noise(content):
                    filtered_noise += 1
                    continue
                content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
                if content_sha == last_user_sha256:
                    continue
                ts = to_local(row.get("created_at", row.get("timestamp")))
                if ts is None:
                    result.errors.append(f"{file.name}:{lineno}: missing or invalid created_at")
                    continue
                entry = make_entry(
                    platform="agy",
                    source=src,
                    session=session,
                    native_id=_native_step_id(row),
                    role="user",
                    timestamp=ts,
                    content=content,
                    machine_id=machine_id,
                )
                if entry.entry_id in seen:
                    continue
                seen.add(entry.entry_id or "")
                result.entries.append(entry)
                last_user_sha256 = content_sha
            elif typ == "PLANNER_RESPONSE":
                raw = row.get("content")
                if not isinstance(raw, str) or not raw.strip():
                    continue
                if _has_truncated_content(row):
                    result.errors.append(
                        f"{file.name}:{lineno}: truncated PLANNER_RESPONSE content (use transcript_full.jsonl)"
                    )
                    continue
                ts = to_local(row.get("created_at", row.get("timestamp")))
                if ts is None:
                    result.errors.append(f"{file.name}:{lineno}: missing or invalid created_at")
                    continue
                tool_calls = row.get("tool_calls")
                role = "record" if isinstance(tool_calls, list) and len(tool_calls) > 0 else "assistant"
                entry = make_entry(
                    platform="agy",
                    source=src,
                    session=session,
                    native_id=_native_step_id(row),
                    role=role,
                    timestamp=ts,
                    content=raw,
                    machine_id=machine_id,
                )
                if entry.entry_id in seen:
                    continue
                seen.add(entry.entry_id or "")
                result.entries.append(entry)
                last_user_sha256 = None

        if last_user_sha256 is not None:
            new_meta["last_user_sha256"] = last_user_sha256
        else:
            new_meta.pop("last_user_sha256", None)
        setattr(result, "filtered_noise", filtered_noise)
        return result, next_offset, new_meta

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        total_filtered = 0
        for file in iter_files(path, self.suffixes):
            sub, _, _ = self.parse_file_incremental(file, start_offset=0, source=source, machine_id=machine_id)
            result.files_scanned += sub.files_scanned
            result.ignored_files += sub.ignored_files
            total_filtered += int(getattr(sub, "filtered_noise", 0) or 0)
            result.entries.extend(sub.entries)
            result.errors.extend(sub.errors)
        setattr(result, "filtered_noise", total_filtered)
        return result
