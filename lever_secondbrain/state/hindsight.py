"""Hindsight bridge for `02-spaces/state/` (optional derived recall accelerator).

One-way, rebuildable feed from 01-memory into an unmodified local Hindsight
server at 127.0.0.1:19077. Chunks are sanitized (redacted) before leaving the
machine for extraction, cursor-checkpointed after every successful batch,
and retried on transient failures with exponential backoff and Retry-After.

Cursor granularity is per chunk: each file stores the sha256 of the chunk
content last accepted by Hindsight, so appends or local edits only resend new
or changed chunks. Trailing chunks left behind after a file shrinks are deleted
by document id through ``DELETE /v1/default/banks/{bank}/documents/{doc_id}``;
if the endpoint reports it is unsupported the stale ids are recorded under
``pending_cleanup`` instead of deleting anything else. Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from lever_secondbrain.query import reader
from lever_secondbrain.runtime import jobs
from lever_secondbrain.runtime.paths import memory_dir, repo_root_of
from lever_secondbrain.runtime.privacy import redact
from lever_secondbrain.runtime.resilience import (
    backoff_delay,
    header_value,
    is_retryable_status,
    parse_retry_after,
    validate_concurrency,
)

SOURCE_ROLES = {"user", "assistant", "note", "import"}
CURSOR_REL = Path(".runtime") / "state" / "hindsight_cursor.json"
DEFAULT_BASE = "http://127.0.0.1:19077"
DEFAULT_BANK = "secondbrain-live"
DEFAULT_CHUNK_CHARS = 10000
DEFAULT_BATCH_ITEMS = 8
DEFAULT_BATCH_CHARS = 70000
DEFAULT_TIMEOUT = 900
# Plausible legacy chunk sizes probed only when a cursor has no recorded
# chunk_chars. The legacy size is accepted only when it is the unique candidate
# whose chunk counts match every unchanged file's stored chunks_total.
_INFER_CHUNK_CANDIDATES = (
    40000, 20000, 30000, 50000, 60000, 80000, 100000, 120000,
    35000, 45000, 48000, 64000, 96000,
    1500, 2000, 3000, 4000, 5000, 6000, 8000, 12000, 16000, 24000, 32000,
)
JOB_TASK = "state.sync-hindsight"
_DOC_ID_RE = re.compile(r"^sb-([0-9a-f]{12})-(\d{4})$")
_COORD_RE = re.compile(r"([^\s`\"']+\.md#[^\s`\"']+)")


class HindsightError(RuntimeError):
    pass


class HttpResponse(tuple):
    """Two-item ``(status, body)`` tuple that also exposes response headers."""

    def __new__(cls, status: int, body: str, headers: dict | None = None):
        obj = super().__new__(cls, (int(status), body))
        obj.headers = dict(headers or {})
        return obj


def cursor_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / CURSOR_REL


def _load_cursor(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cursor(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _log(repo_root: Path, event: dict) -> None:
    log = repo_root / ".runtime" / "logs" / "hindsight_sync.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        entry = dict(event)
        entry.setdefault("at", dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def _http(method: str, url: str, payload: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> HttpResponse:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return HttpResponse(resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers.items()))
    except urllib.error.HTTPError as exc:
        return HttpResponse(exc.code, exc.read().decode("utf-8", "replace"),
                            dict(exc.headers.items()) if exc.headers else {})
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HindsightError(f"{type(exc).__name__}: {exc}") from None


def _retry(method: str, url: str, payload: dict | None = None, timeout: int = DEFAULT_TIMEOUT,
           attempts: int = 3) -> tuple[int, str]:
    total = max(1, int(attempts))
    last: Exception | None = None
    for attempt in range(total):
        try:
            result = _http(method, url, payload, timeout)
        except HindsightError as exc:
            last = exc
            if attempt < total - 1:
                time.sleep(backoff_delay(attempt))
                continue
            raise
        status = int(result[0])
        body = result[1] if len(result) > 1 else ""
        if is_retryable_status(status) and attempt < total - 1:
            headers = getattr(result, "headers", None)
            retry_after = parse_retry_after(header_value(headers, "Retry-After"))
            delay = retry_after if retry_after is not None else backoff_delay(attempt)
            time.sleep(delay)
            continue
        return status, body
    if last:
        raise last
    raise HindsightError("request failed")


def health(base: str = DEFAULT_BASE, timeout: float = 5) -> dict:
    try:
        status, body = _http("GET", base.rstrip("/") + "/health", None, timeout)
        return {"reachable": status == 200, "status_code": status,
                "body": body[:400] if body else ""}
    except HindsightError as exc:
        return {"reachable": False, "error": str(exc)}


def ensure_bank(base: str = DEFAULT_BASE, bank: str = DEFAULT_BANK, timeout: int = 60) -> dict:
    url = base.rstrip("/") + "/v1/default/banks/" + bank
    payload = {
        "name": bank,
        "retain_mission": ("Extract durable facts, decisions, project states, preferences, and dated events "
                           "from SecondBrain 01-memory chunks. Preserve dates and named entities."),
    }
    status, body = _retry("PUT", url, payload, timeout)
    if status not in (200, 201):
        raise HindsightError(f"could not create/update bank {bank}: HTTP {status} {body[:300]}")
    return {"bank": bank, "status_code": status}


def _chunk_file(md: Path, mdir: Path, root: Path, chunk_chars: int) -> tuple[list[dict], dict]:
    rel = md.relative_to(mdir).as_posix()
    stats = {"path": rel, "entries": 0, "skipped_record": 0, "chunks": 0}
    try:
        hits = reader._parse_file(md, mdir)
    except OSError:
        hits = []
    header_parts: list[str] = []
    chunks: list[dict] = []
    cur_parts: list[str] = []
    cur_len = 0
    cur_meta: dict | None = None
    prefix_hash = "sb-" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]

    def flush() -> None:
        nonlocal cur_parts, cur_len, cur_meta
        if not cur_parts or cur_meta is None:
            cur_parts, cur_len, cur_meta = [], 0, None
            return
        idx = len(chunks)
        content = "\n\n".join(cur_parts)
        date = cur_meta.get("date") or "1970-01-01"
        tm = cur_meta.get("time") or "09:00"
        doc_id = prefix_hash + f"-{idx:04d}"
        chunks.append({
            "document_id": doc_id,
            "timestamp": f"{date}T{tm}:00+08:00",
            "context": f"SecondBrain 01-memory · {rel} · part {idx + 1}",
            "content": content,
            "metadata": {"source": rel, "date": date, "chunk": str(idx)},
            "tags": ["secondbrain", "01-memory"],
            "update_mode": "replace",
        })
        cur_parts, cur_len, cur_meta = [], 0, None

    for hit in hits:
        if hit.role not in SOURCE_ROLES:
            stats["skipped_record"] += 1
            continue
        body = hit.content.splitlines()
        if body and body[0].strip().startswith("<!--") and body[0].strip().endswith("-->"):
            body = body[1:]
        text = redact("\n".join(body).strip(), root)
        if not text:
            continue
        stats["entries"] += 1
        prefix = f"### [{hit.time}] {hit.role} · {hit.coordinate}\n"
        piece = prefix + text
        # Split an oversized single entry into smaller pieces on the same coordinate.
        if len(piece) > chunk_chars:
            flush()
            body_cap = max(1000, chunk_chars - len(prefix))
            for off in range(0, len(text), body_cap):
                part = prefix + text[off:off + body_cap]
                cur_meta = {"date": hit.date, "time": hit.time}
                cur_parts = [part]
                cur_len = len(part)
                flush()
            continue
        if cur_parts and cur_len + 2 + len(piece) > chunk_chars:
            flush()
        if not cur_parts:
            cur_meta = {"date": hit.date, "time": hit.time}
        cur_parts.append(piece)
        cur_len += (2 if cur_len else 0) + len(piece)
    flush()
    stats["chunks"] = len(chunks)
    return chunks, stats


def _chunk_hash(chunk: dict) -> str:
    return hashlib.sha256(chunk["content"].encode("utf-8")).hexdigest()


def _document_id(rel: str, index: int) -> str:
    prefix = "sb-" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]
    return prefix + f"-{index:04d}"


def _done_count(synced: list, hashes: list) -> int:
    return sum(1 for i, h in enumerate(hashes) if i < len(synced) and synced[i] == h)


def _plan_entry(rel: str, md: Path, st: os.stat_result, state: dict | None,
                chunks: list[dict], stats: dict) -> dict:
    hashes = [_chunk_hash(c) for c in chunks]
    old_hashes = state.get("chunk_hashes") if isinstance(state, dict) else None
    if not isinstance(old_hashes, list):
        old_hashes = None
    old_total = 0
    if isinstance(state, dict):
        try:
            old_total = int(state.get("chunks_total", 0))
        except (TypeError, ValueError):
            old_total = 0
        if old_hashes is not None:
            old_total = max(old_total, len(old_hashes))
    same = bool(state and abs(float(state.get("size", -1)) - st.st_size) < 1e-6
                and abs(float(state.get("mtime", -1)) - st.st_mtime) < 1e-6)
    migration = None
    if old_hashes is not None:
        synced = [old_hashes[i] if i < len(old_hashes) and isinstance(old_hashes[i], str) else None
                  for i in range(len(chunks))]
        pending = [i for i, h in enumerate(hashes) if synced[i] != h]
        deletions = list(range(len(chunks), old_total)) if old_total > len(chunks) else []
    elif state:
        old_done = int(state.get("chunks_done", 0) or 0)
        if same and old_done >= old_total and old_done >= len(chunks):
            # Conservative migration: the legacy cursor says this file is fully
            # synced and untouched, so populate hashes from the current chunks
            # without resending anything.
            synced = list(hashes)
            pending = []
            deletions = list(range(len(chunks), old_total)) if old_total > len(chunks) else []
            migration = "filled_hashes_no_send"
        elif same:
            # Legacy partial cursor on an unchanged file: keep the old prefix
            # as synced and send only the remaining chunks.
            prefix = min(max(0, old_done), len(chunks))
            synced = [hashes[i] if i < prefix else None for i in range(len(chunks))]
            pending = list(range(prefix, len(chunks)))
            deletions = list(range(len(chunks), max(old_total, old_done))) if max(old_total, old_done) > len(chunks) else []
            migration = "prefix_resume"
        else:
            # Legacy cursor on a changed file: keep the old prefix logic (reset
            # to chunk 0 and resend), then the cursor becomes hash-aware.
            synced = [None for _ in chunks]
            pending = list(range(len(chunks)))
            deletions = list(range(len(chunks), old_total)) if old_total > len(chunks) else []
            migration = "legacy_changed_reset_prefix"
    else:
        synced = [None for _ in chunks]
        pending = list(range(len(chunks)))
        deletions = []
    return {
        "rel": rel, "path": md, "size": st.st_size, "mtime": st.st_mtime,
        "chunks": chunks, "hashes": hashes, "synced": synced,
        "pending": pending, "deletions": deletions, "stats": stats,
        "same": same, "migration": migration,
    }


def _pending_batches(entry: dict, batch_items: int, batch_chars: int) -> list[list[int]]:
    batches: list[list[int]] = []
    pending = list(entry["pending"])
    idx = 0
    chunks = entry["chunks"]
    while idx < len(pending):
        batch: list[int] = []
        batch_len = 0
        while idx < len(pending) and len(batch) < batch_items:
            ci = pending[idx]
            content_len = len(chunks[ci]["content"])
            if batch and batch_len + content_len > batch_chars:
                break
            batch.append(ci)
            batch_len += content_len
            idx += 1
        batches.append(batch)
    return batches


def _pending_after(files_state: dict, plan_files: list[dict]) -> int:
    remaining = 0
    for entry in plan_files:
        state = files_state.get(entry["rel"]) if isinstance(files_state.get(entry["rel"]), dict) else {}
        synced = state.get("chunk_hashes") if isinstance(state.get("chunk_hashes"), list) else []
        for i, h in enumerate(entry["hashes"]):
            if i >= len(synced) or synced[i] != h:
                remaining += 1
    return remaining


def _delete_document(base: str, bank: str, doc_id: str, timeout: int, retries: int) -> tuple[int, str]:
    url = (base.rstrip("/") + "/v1/default/banks/" + bank + "/documents/"
           + urllib.parse.quote(doc_id, safe=""))
    return _retry("DELETE", url, None, timeout, attempts=max(1, int(retries)))


def _try_cleanup_item(base: str, bank: str, item: dict, timeout: int, retries: int) -> tuple[bool, str | None]:
    doc_id = str(item.get("document_id") or "").strip()
    if not doc_id:
        return True, None
    try:
        status, body = _delete_document(base, bank, doc_id, timeout, retries)
    except HindsightError as exc:
        return False, str(exc)[:300]
    if status in (200, 202, 204, 404):
        return True, None
    if status in (405, 501):
        return False, f"delete_unsupported_HTTP_{status}"
    return False, f"HTTP {status}: {body[:200]}"


def _apply_cleanup(
    root: Path,
    base: str,
    bank: str,
    plan_files: list[dict],
    files_state: dict,
    timeout: int,
    retries: int,
    report: dict,
) -> None:
    """Delete trailing stale document ids and keep unsupported/failed ones queued."""
    attempted = 0
    done = 0
    unsupported = False
    for entry in plan_files:
        rel = entry["rel"]
        state = files_state.get(rel) if isinstance(files_state.get(rel), dict) else {}
        pending_cleanup = state.get("pending_cleanup")
        if not isinstance(pending_cleanup, list):
            pending_cleanup = []
        queued = [dict(item) for item in pending_cleanup if isinstance(item, dict)]
        remaining: list[dict] = []
        # Retry anything previously queued for this file first.
        for item in queued:
            attempted += 1
            ok, reason = _try_cleanup_item(base, bank, item, timeout, retries)
            if ok:
                done += 1
                _log(root, {"event": "document_deleted", "file": rel,
                            "document_id": item.get("document_id"), "chunk": item.get("chunk")})
            else:
                kept = dict(item)
                if reason:
                    kept["last_error"] = reason
                    if reason.startswith("delete_unsupported"):
                        unsupported = True
                remaining.append(kept)
                report["cleanup_failures"].append({
                    "file": rel, "document_id": item.get("document_id"), "reason": reason,
                })
        queued_ids = {str(item.get("document_id")) for item in queued if item.get("document_id")}
        for idx in entry["deletions"]:
            doc_id = _document_id(rel, idx)
            if doc_id in queued_ids:
                continue
            item = {"document_id": doc_id, "source": rel, "chunk": idx,
                    "reason": "trailing_chunk_removed"}
            attempted += 1
            ok, reason = _try_cleanup_item(base, bank, item, timeout, retries)
            if ok:
                done += 1
                _log(root, {"event": "document_deleted", "file": rel,
                            "document_id": doc_id, "chunk": idx})
            else:
                if reason:
                    item["last_error"] = reason
                    if reason.startswith("delete_unsupported"):
                        unsupported = True
                remaining.append(item)
                report["cleanup_failures"].append({
                    "file": rel, "document_id": doc_id, "reason": reason,
                })
        if queued or entry["deletions"]:
            state["pending_cleanup"] = remaining
            files_state[rel] = state
    report["deletions_attempted"] = attempted
    report["deletions_done"] = done
    if unsupported:
        report["delete_supported"] = False


def _flatten_pending(files_state: dict) -> list[dict]:
    out: list[dict] = []
    for rel, state in sorted(files_state.items()):
        if not isinstance(state, dict):
            continue
        for item in state.get("pending_cleanup") or []:
            if isinstance(item, dict):
                entry = dict(item)
                entry.setdefault("source", rel)
                out.append(entry)
    return out


def _cursor_chunk_chars(cursor: dict) -> int | None:
    value = cursor.get("chunk_chars") if isinstance(cursor, dict) else None
    if isinstance(value, bool):
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return None
    return iv if iv > 0 else None


def _legacy_chunk_comparables(mdir: Path, files_state: dict) -> list[dict]:
    """Unchanged cursor files whose legacy chunks_total can validate a size."""
    out: list[dict] = []
    for rel, state in sorted(files_state.items()):
        if not isinstance(rel, str) or not isinstance(state, dict):
            continue
        md = mdir / rel
        if not md.is_file():
            continue
        try:
            st = md.stat()
            same = bool(abs(float(state.get("size", -1)) - st.st_size) < 1e-6
                        and abs(float(state.get("mtime", -1)) - st.st_mtime) < 1e-6)
        except (OSError, TypeError, ValueError):
            continue
        if not same:
            continue
        try:
            old_total = int(state.get("chunks_total", 0) or 0)
        except (TypeError, ValueError):
            old_total = 0
        hashes = state.get("chunk_hashes")
        if isinstance(hashes, list):
            old_total = max(old_total, len(hashes))
        if old_total > 0:
            out.append({"rel": rel, "md": md, "old_total": old_total})
    return out


def _all_chunk_counts_match(mdir: Path, root: Path, comparable: list[dict], chunk_chars: int) -> bool:
    for item in comparable:
        chunks, _stats = _chunk_file(item["md"], mdir, root, chunk_chars)
        if len(chunks) != item["old_total"]:
            return False
    return True


def _chunk_count_mismatches(mdir: Path, root: Path, comparable: list[dict],
                            chunk_chars: int) -> list[dict]:
    out: list[dict] = []
    for item in comparable:
        chunks, _stats = _chunk_file(item["md"], mdir, root, chunk_chars)
        if len(chunks) != item["old_total"]:
            out.append({"file": item["rel"], "cursor_chunks_total": item["old_total"],
                        "computed_chunks_total": len(chunks)})
    return out


def _resolve_chunk_chars(
    *,
    mdir: Path,
    root: Path,
    files_state: dict,
    requested: int | None,
    cursor: dict,
) -> dict:
    recorded = _cursor_chunk_chars(cursor)
    default = max(1500, int(DEFAULT_CHUNK_CHARS))
    if requested is not None:
        actual = max(1500, int(requested))
        return {"chunk_chars": actual, "source": "explicit", "recorded": recorded,
                "changed": bool(recorded is not None and recorded != actual), "mismatch": None}
    if recorded is not None:
        return {"chunk_chars": max(1500, int(recorded)), "source": "cursor", "recorded": recorded,
                "changed": False, "mismatch": None}
    comparable = _legacy_chunk_comparables(mdir, files_state)
    if not comparable:
        return {"chunk_chars": default, "source": "default", "recorded": None,
                "changed": False, "mismatch": None}
    if _all_chunk_counts_match(mdir, root, comparable, default):
        return {"chunk_chars": default, "source": "default", "recorded": None,
                "changed": False, "mismatch": None}
    matched: list[int] = []
    for candidate in _INFER_CHUNK_CANDIDATES:
        cc = max(1500, int(candidate))
        if cc == default or cc in matched:
            continue
        if _all_chunk_counts_match(mdir, root, comparable, cc):
            matched.append(cc)
    if len(matched) == 1:
        return {"chunk_chars": matched[0], "source": "inferred", "recorded": None,
                "changed": False, "mismatch": None}
    mismatches = _chunk_count_mismatches(mdir, root, comparable, default)
    detail = {
        "message": ("cursor has no chunk_chars and legacy chunks_total does not match the default "
                    f"({default}) or a unique inferred size; pass --chunk-chars explicitly"),
        "comparable_files": len(comparable),
        "default_chunk_chars": default,
        "default_mismatched_files": len(mismatches),
        "sample_mismatches": mismatches[:5],
        "ambiguous_candidates": matched,
    }
    return {"chunk_chars": default, "source": "default", "recorded": None,
            "changed": False, "mismatch": detail}


def _mismatch_report(
    *,
    mdir: Path,
    cpath: Path,
    base: str,
    bank: str,
    files_state: dict,
    dry_run: bool,
    resolve: dict,
    batch_items: int,
    batch_chars: int,
) -> dict:
    return {
        "bank": bank, "base": base, "memory_dir": str(mdir), "cursor": str(cpath),
        "dry_run": dry_run, "files": len([p for p in mdir.rglob("*.md")]),
        "changed_or_pending_files": 0, "total_chunks": 0, "chunks_done_before": 0,
        "chunks_pending": 0, "chunks_pending_after": -1,
        "chunk_chars": resolve["chunk_chars"],
        "chunk_chars_source": resolve["source"],
        "chunk_chars_recorded": resolve["recorded"],
        "chunk_chars_changed": resolve["changed"],
        "chunk_chars_mismatch": resolve["mismatch"],
        "batch_items": batch_items, "batch_chars": batch_chars,
        "batches_sent": 0, "batches_ok": 0, "batches_failed": 0,
        "items_sent": 0, "errors": [], "elapsed_s": 0.0,
        "chunks_to_delete": 0, "deletions_attempted": 0, "deletions_done": 0,
        "delete_supported": True, "cleanup_failures": [],
        "pending_cleanup": _flatten_pending(files_state),
        "hash_migrations": [], "status": "chunk_chars_mismatch",
    }


def _sync_impl(
    *,
    root: Path,
    mdir: Path,
    base: str,
    bank: str,
    cpath: Path,
    cursor: dict,
    chunk_chars: int,
    batch_items: int,
    batch_chars: int,
    timeout: int,
    dry_run: bool,
    max_batches: int | None,
    retries: int,
    workers: int,
    chunk_chars_source: str = "explicit",
    chunk_chars_recorded: int | None = None,
    chunk_chars_changed: bool = False,
) -> dict:
    files_state = cursor.setdefault("files", {})
    md_files = sorted(mdir.rglob("*.md"))
    plan_files: list[dict] = []
    changed_files = 0
    total_chunks = 0
    pending_chunks = 0
    chunks_to_delete = 0
    migrations: list[dict] = []
    for md in md_files:
        st = md.stat()
        rel = md.relative_to(mdir).as_posix()
        state = files_state.get(rel) if isinstance(files_state.get(rel), dict) else None
        chunks, stats = _chunk_file(md, mdir, root, chunk_chars)
        entry = _plan_entry(rel, md, st, state, chunks, stats)
        total_chunks += len(chunks)
        pending_chunks += len(entry["pending"])
        chunks_to_delete += len(entry["deletions"])
        if entry["migration"]:
            migrations.append({"file": rel, "strategy": entry["migration"],
                               "chunks_total": len(chunks), "pending": len(entry["pending"]),
                               "deletions": len(entry["deletions"])})
        if (not entry["same"]) or entry["pending"] or entry["deletions"] or entry["migration"]:
            changed_files += 1
        plan_files.append(entry)

    report: dict = {
        "bank": bank, "base": base, "memory_dir": str(mdir), "cursor": str(cpath),
        "dry_run": dry_run, "files": len(md_files), "changed_or_pending_files": changed_files,
        "total_chunks": total_chunks, "chunks_done_before": total_chunks - pending_chunks,
        "chunks_pending": pending_chunks, "chunk_chars": chunk_chars,
        "chunk_chars_source": chunk_chars_source,
        "chunk_chars_recorded": chunk_chars_recorded,
        "chunk_chars_changed": chunk_chars_changed,
        "chunk_chars_mismatch": None,
        "batch_items": batch_items, "batch_chars": batch_chars,
        "batches_sent": 0, "batches_ok": 0, "batches_failed": 0,
        "items_sent": 0, "errors": [], "elapsed_s": 0.0,
        "chunks_to_delete": chunks_to_delete, "deletions_attempted": 0,
        "deletions_done": 0, "delete_supported": True,
        "cleanup_failures": [], "pending_cleanup": _flatten_pending(files_state),
        "hash_migrations": migrations,
    }
    if dry_run:
        return report

    # Record the actual chunking unit alongside the hash cursor so later runs
    # (including runs that omit --chunk-chars) do not silently re-chunk.
    cursor["chunk_chars"] = int(chunk_chars)

    # Initialise per-file cursor state from the plan (synced hashes reflect what
    # the remote index already holds; changed/new chunks stay pending until sent).
    for entry in plan_files:
        rel = entry["rel"]
        state = files_state.get(rel) if isinstance(files_state.get(rel), dict) else {}
        state.update({
            "size": entry["size"], "mtime": entry["mtime"],
            "chunks_total": len(entry["chunks"]),
            "chunk_hashes": list(entry["synced"]),
            "chunks_done": _done_count(entry["synced"], entry["hashes"]),
            "entries": entry["stats"]["entries"],
        })
        state.setdefault("pending_cleanup", [])
        files_state[rel] = state
    cursor["bank"] = bank
    cursor["base"] = base
    cursor["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    if pending_chunks == 0 and chunks_to_delete == 0 and not any(
            isinstance(s, dict) and s.get("pending_cleanup") for s in files_state.values()):
        _save_cursor(cpath, cursor)
        report["status"] = "up-to-date"
        report["chunks_pending_after"] = 0
        return report

    ensure_bank(base, bank, timeout=min(timeout, 120))

    t0 = time.perf_counter()
    if pending_chunks == 0:
        _save_cursor(cpath, cursor)

    # Handle deletions/pending cleanup before sending so the cursor's
    # chunks_total/truncated hash list are consistent with a shrunk file.
    if chunks_to_delete or any(isinstance(s, dict) and s.get("pending_cleanup") for s in files_state.values()):
        _apply_cleanup(root, base, bank, plan_files, files_state, timeout, retries, report)
        report["pending_cleanup"] = _flatten_pending(files_state)
        cursor["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        _save_cursor(cpath, cursor)

    if pending_chunks == 0:
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        report["chunks_pending_after"] = 0
        report["status"] = "up-to-date"
        return report

    if workers > 1:
        return _sync_parallel(
            root=root, base=base, bank=bank, cpath=cpath, cursor=cursor,
            files_state=files_state, plan_files=plan_files, batch_items=batch_items,
            batch_chars=batch_chars, timeout=timeout, max_batches=max_batches,
            retries=retries, workers=workers, report=report,
            total_chunks=total_chunks, pending_chunks=pending_chunks,
        )

    stop = False
    for entry in plan_files:
        if stop:
            break
        rel = entry["rel"]
        chunks = entry["chunks"]
        hashes = entry["hashes"]
        state = files_state[rel]
        for batch_indices in _pending_batches(entry, batch_items, batch_chars):
            if max_batches is not None and report["batches_sent"] >= int(max_batches):
                stop = True
                break
            if stop:
                break
            batch = [chunks[i] for i in batch_indices]
            payload = {"items": batch, "async": False}
            url = base.rstrip("/") + "/v1/default/banks/" + bank + "/memories"
            report["batches_sent"] += 1
            try:
                status, body = _retry("POST", url, payload, timeout, attempts=max(1, int(retries)))
            except HindsightError as exc:
                report["batches_failed"] += 1
                report["errors"].append({"file": rel, "from_chunk": min(batch_indices),
                                         "items": len(batch), "error": str(exc)})
                _log(root, {"event": "batch_failed", "file": rel, "items": len(batch), "error": str(exc)})
                state["last_error"] = str(exc)[:300]
                state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                cursor["bank"] = bank
                cursor["base"] = base
                _save_cursor(cpath, cursor)
                stop = True
                break
            if status not in (200, 201):
                report["batches_failed"] += 1
                err = f"HTTP {status}: {body[:300]}"
                report["errors"].append({"file": rel, "from_chunk": min(batch_indices),
                                         "items": len(batch), "error": err})
                _log(root, {"event": "batch_failed", "file": rel, "items": len(batch), "error": err})
                state["last_error"] = err
                state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                cursor["bank"] = bank
                cursor["base"] = base
                _save_cursor(cpath, cursor)
                stop = True
                break
            report["batches_ok"] += 1
            report["items_sent"] += len(batch)
            for ci in batch_indices:
                state["chunk_hashes"][ci] = hashes[ci]
            state["chunks_done"] = _done_count(state["chunk_hashes"], hashes)
            state["chunks_total"] = len(chunks)
            state.pop("last_error", None)
            state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            cursor["bank"] = bank
            cursor["base"] = base
            cursor["updated_at"] = state["updated_at"]
            _save_cursor(cpath, cursor)
            _log(root, {"event": "batch_ok", "file": rel, "from_chunk": min(batch_indices),
                        "items": len(batch), "cwd_done": state["chunks_done"]})
    report["elapsed_s"] = round(time.perf_counter() - t0, 2)
    remaining = _pending_after(files_state, plan_files)
    report["chunks_pending_after"] = remaining
    report["status"] = "done" if remaining == 0 and not report["errors"] else "partial"
    return report


def _sync_parallel(
    *,
    root: Path,
    base: str,
    bank: str,
    cpath: Path,
    cursor: dict,
    files_state: dict,
    plan_files: list[dict],
    batch_items: int,
    batch_chars: int,
    timeout: int,
    max_batches: int | None,
    retries: int,
    workers: int,
    report: dict,
    total_chunks: int,
    pending_chunks: int,
) -> dict:
    """Dispatch disjoint retain batches in parallel; advance synced chunk hashes."""
    import concurrent.futures
    import threading

    tasks: list[tuple[str, list[int], list[dict]]] = []
    for entry in plan_files:
        rel = entry["rel"]
        chunks = entry["chunks"]
        for batch_indices in _pending_batches(entry, batch_items, batch_chars):
            tasks.append((rel, batch_indices, [chunks[i] for i in batch_indices]))
            if max_batches is not None and len(tasks) >= int(max_batches):
                break
        if max_batches is not None and len(tasks) >= int(max_batches):
            break

    url = base.rstrip("/") + "/v1/default/banks/" + bank + "/memories"
    lock = threading.Lock()
    info_by_rel: dict[str, dict] = {e["rel"]: e for e in plan_files}

    def post_batch(task: tuple[str, list[int], list[dict]]):
        rel, indices, batch = task
        payload = {"items": batch, "async": False}
        try:
            status, body = _retry("POST", url, payload, timeout, attempts=max(1, int(retries)))
        except HindsightError as exc:
            return rel, indices, batch, None, str(exc)
        if status not in (200, 201):
            return rel, indices, batch, status, f"HTTP {status}: {body[:300]}"
        return rel, indices, batch, status, None

    t0 = time.perf_counter()
    max_workers = max(1, int(workers))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(post_batch, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futures):
            rel, indices, batch, _status, err = fut.result()
            with lock:
                report["batches_sent"] += 1
                entry = info_by_rel[rel]
                state = files_state.get(rel) if isinstance(files_state.get(rel), dict) else {}
                if err is not None:
                    report["batches_failed"] += 1
                    report["errors"].append({"file": rel, "from_chunk": min(indices) if indices else 0,
                                             "items": len(batch), "error": err})
                    _log(root, {"event": "batch_failed", "file": rel, "items": len(batch), "error": err})
                    state.setdefault("chunk_hashes", list(entry["synced"]))
                    state.setdefault("pending_cleanup", [])
                    state.setdefault("chunks_total", len(entry["chunks"]))
                    state["last_error"] = err[:300]
                    state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                    files_state[rel] = state
                    cursor["bank"] = bank
                    cursor["base"] = base
                    cursor["updated_at"] = state["updated_at"]
                    _save_cursor(cpath, cursor)
                    continue
                report["batches_ok"] += 1
                report["items_sent"] += len(batch)
                hashes = entry["hashes"]
                synced = state.get("chunk_hashes")
                if not isinstance(synced, list):
                    synced = list(entry["synced"])
                else:
                    synced = list(synced)
                for ci in indices:
                    synced[ci] = hashes[ci]
                state.update({"size": entry["size"], "mtime": entry["mtime"],
                              "chunks_total": len(entry["chunks"]), "chunk_hashes": synced,
                              "chunks_done": _done_count(synced, hashes),
                              "entries": entry["stats"]["entries"]})
                state.pop("last_error", None)
                state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                files_state[rel] = state
                cursor["bank"] = bank
                cursor["base"] = base
                cursor["updated_at"] = state["updated_at"]
                _save_cursor(cpath, cursor)
                _log(root, {"event": "batch_ok", "file": rel, "from_chunk": min(indices) if indices else 0,
                            "items": len(batch), "cwd_done": state["chunks_done"]})

    report["elapsed_s"] = round(time.perf_counter() - t0, 2)
    remaining = _pending_after(files_state, plan_files)
    report["chunks_pending_after"] = remaining
    report["status"] = "done" if remaining == 0 and not report["errors"] else "partial"
    return report


def sync(
    *,
    base: str = DEFAULT_BASE,
    bank: str = DEFAULT_BANK,
    repo_root: Path | None = None,
    vault: Path | None = None,
    chunk_chars: int | None = None,
    batch_items: int = DEFAULT_BATCH_ITEMS,
    batch_chars: int = DEFAULT_BATCH_CHARS,
    timeout: int = DEFAULT_TIMEOUT,
    dry_run: bool = False,
    max_batches: int | None = None,
    retries: int = 3,
    workers: int = 1,
) -> dict:
    root = repo_root_of(repo_root)
    mdir = memory_dir(root, vault)
    if not mdir.is_dir():
        raise HindsightError("01-memory directory not found: " + str(mdir))
    try:
        workers = validate_concurrency(workers)
    except ValueError as exc:
        raise HindsightError(str(exc)) from None
    cpath = cursor_path(root)
    cursor = _load_cursor(cpath)
    files_state = cursor.get("files") if isinstance(cursor.get("files"), dict) else {}
    resolve = _resolve_chunk_chars(
        mdir=mdir, root=root, files_state=files_state, requested=chunk_chars, cursor=cursor,
    )
    resolved_chunk_chars = int(resolve["chunk_chars"])
    batch_items = max(1, int(batch_items))
    batch_chars = max(resolved_chunk_chars, int(batch_chars))
    if resolve["mismatch"] is not None:
        return _mismatch_report(
            mdir=mdir, cpath=cpath, base=base, bank=bank, files_state=files_state,
            dry_run=dry_run, resolve=resolve, batch_items=batch_items, batch_chars=batch_chars,
        )
    meta = {
        "chunk_chars_source": resolve["source"],
        "chunk_chars_recorded": resolve["recorded"],
        "chunk_chars_changed": resolve["changed"],
    }
    if dry_run:
        return _sync_impl(
            root=root, mdir=mdir, base=base, bank=bank, cpath=cpath, cursor=cursor,
            chunk_chars=resolved_chunk_chars, batch_items=batch_items, batch_chars=batch_chars,
            timeout=timeout, dry_run=True, max_batches=max_batches, retries=retries,
            workers=workers, **meta,
        )
    jobs.mark_running(root, JOB_TASK)
    try:
        report = _sync_impl(
            root=root, mdir=mdir, base=base, bank=bank, cpath=cpath, cursor=cursor,
            chunk_chars=resolved_chunk_chars, batch_items=batch_items, batch_chars=batch_chars,
            timeout=timeout, dry_run=False, max_batches=max_batches, retries=retries,
            workers=workers, **meta,
        )
    except Exception as exc:
        jobs.finish_job(root, JOB_TASK, "failed", message=str(exc)[:300])
        raise
    status = report.get("status")
    failed_items = list(report.get("errors") or [])
    if status in ("done", "up-to-date") and not report.get("errors"):
        job_status = "ok"
    elif report.get("batches_ok", 0) == 0 and report.get("batches_failed", 0) > 0:
        job_status = "failed"
    else:
        job_status = "degraded"
    jobs.finish_job(
        root, JOB_TASK, job_status,
        failed_items=failed_items,
        message=("status=" + str(status)),
        details={"chunks_pending_after": report.get("chunks_pending_after"),
                 "items_sent": report.get("items_sent"),
                 "pending_cleanup": len(report.get("pending_cleanup") or [])},
    )
    return report


def _document_map(root: Path) -> dict[str, str]:
    cursor = _load_cursor(cursor_path(root))
    files = cursor.get("files") if isinstance(cursor.get("files"), dict) else {}
    out: dict[str, str] = {}
    for rel in files:
        if isinstance(rel, str):
            out["sb-" + hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]] = rel
    return out


def _enrich_hit(item: dict, doc_map: dict[str, str]) -> dict:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    doc_id = str(item.get("document_id") or "")
    m = _DOC_ID_RE.match(doc_id)
    prefix = m.group(1) if m else ""
    suffix_chunk = int(m.group(2)) if m else None
    source = metadata.get("source") or doc_map.get(prefix)
    chunk = metadata.get("chunk", suffix_chunk)
    date = metadata.get("date")
    text = item.get("text") if isinstance(item.get("text"), str) else ""
    context = item.get("context") if isinstance(item.get("context"), str) else ""
    if not date:
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", str(source or "") + " " + text + " " + context)
        if dm:
            date = dm.group(1)
    coord = metadata.get("coordinate")
    if not coord:
        cm = _COORD_RE.search(text) or _COORD_RE.search(context)
        if cm:
            coord = cm.group(1)
    hit = {
        "text": redact(text, Path("/")),
        "type": item.get("type"),
        "document_id": item.get("document_id"),
        "score": item.get("score"),
        "scores": item.get("scores") or {},
    }
    if source:
        hit["source"] = source
    if date:
        hit["date"] = date
    if chunk is not None and chunk != "":
        hit["chunk"] = chunk
    if coord:
        hit["coordinate"] = coord
    if metadata:
        hit["metadata"] = metadata
    return hit


def recall(
    query: str,
    *,
    base: str = DEFAULT_BASE,
    bank: str = DEFAULT_BANK,
    limit: int = 5,
    budget: str = "mid",
    max_tokens: int = 4096,
    repo_root: Path | None = None,
    timeout: int = 300,
) -> dict:
    if not (query or "").strip():
        raise HindsightError("recall query is required")
    root = repo_root_of(repo_root)
    url = base.rstrip("/") + "/v1/default/banks/" + bank + "/memories/recall"
    payload = {"query": query, "budget": budget, "max_tokens": max_tokens, "trace": False}
    t0 = time.perf_counter()
    status, body = _retry("POST", url, payload, timeout)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    if status != 200:
        raise HindsightError(f"Hindsight recall failed: HTTP {status} {body[:300]}")
    try:
        data = json.loads(body)
    except ValueError:
        raise HindsightError("Hindsight recall returned non-JSON body") from None
    raw = data.get("results", []) if isinstance(data, dict) else []
    doc_map = _document_map(root)
    hits = []
    for item in raw[:max(1, int(limit))]:
        if not isinstance(item, dict):
            continue
        scores = item.get("scores") or {}
        score = scores.get("final", scores.get("reranker", scores.get("semantic")))
        text = item.get("text") or ""
        if isinstance(text, str):
            text = redact(text, root)
        base_item = dict(item)
        base_item["text"] = text
        base_item["score"] = score
        base_item["scores"] = scores
        hit = _enrich_hit(base_item, doc_map)
        hit["text"] = text
        hit["score"] = score
        hits.append(hit)
    return {"query": query, "bank": bank, "status_code": status, "latency_ms": elapsed_ms,
            "count": len(hits), "hits": hits}


def stats(base: str = DEFAULT_BASE, bank: str = DEFAULT_BANK, timeout: int = 15) -> dict:
    h = health(base, timeout=timeout)
    out: dict = {"base": base, "bank": bank, "health": h}
    if h.get("reachable"):
        try:
            status, body = _http("GET", base.rstrip("/") + "/v1/default/banks/" + bank + "/stats", None, timeout)
            out["stats_status"] = status
            if status == 200:
                try:
                    out["stats"] = json.loads(body)
                except ValueError:
                    out["stats_raw"] = body[:300]
        except HindsightError as exc:
            out["stats_error"] = str(exc)
    return out
