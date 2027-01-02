"""Unified read-only query facade over FTS5 and the optional Hindsight bridge.

Modes:
  auto       Probe local Hindsight with a short interactive timeout (1s by
             default is a physical latency budget for a user-facing query).
             Route exact quotes / filenames / ids / dates to FTS5 and
             semantic or timeline questions to Hindsight; fall back to FTS5
             with an explicit reason when Hindsight is unreachable or errors.
  fts        Force local SQLite FTS5/BM25 search.
  hindsight  Force Hindsight recall.
  hybrid     Query both engines and merge/dedupe by coordinate or chunk.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from lever_secondbrain.runtime.paths import repo_root_of

from . import fts as F
from . import hindsight as H

MODES = ("auto", "fts", "hindsight", "hybrid")
DEFAULT_HEALTH_TIMEOUT = 1.0
DEFAULT_QUERY_TIMEOUT = 300
_TRUTHY_FLAGS = frozenset({"1", "true", "yes", "on"})
_FALSY_FLAGS = frozenset({"0", "false", "no", "off"})


def _hindsight_auto_enabled(explicit_base: str | None) -> bool:
    """Return True when Hindsight probing is explicitly opted in for mode='auto'."""
    raw_flag = os.environ.get("SB_HINDSIGHT_ENABLED", "").strip().lower()
    if raw_flag in _FALSY_FLAGS:
        return False
    if raw_flag in _TRUTHY_FLAGS:
        return True
    env_base = os.environ.get("SB_HINDSIGHT_BASE", "").strip()
    return bool((explicit_base and explicit_base.strip()) or env_base)

_QUOTE_RE = re.compile(r"[\"'\u201c\u201d\u300c\u300d\u300e\u300f`]")
_FILENAME_RE = re.compile(r"\.md(?:\b|#)|[A-Za-z0-9_\-\u4e00-\u9fff]+/[A-Za-z0-9_\-\u4e00-\u9fff.#]+|\w+#\w+")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\u6708\d{1,2}\u65e5\b")
_ID_RE = re.compile(r"\bid\s*[:：]\s*\S+|\b[0-9]{8}-[0-9]{6}-[0-9a-fA-F]{4,}\b|(?:^|\s)[A-Za-z]{1,3}-[A-Za-z0-9_-]{1,}(?:\s|$)")
_EXACT_WORDS_RE = re.compile(r"(?i)\b(?:verbatim|exact quote|quote)\b|\u539f\u8bdd|\u539f\u6587")


def route_auto(query: str) -> tuple[str, str]:
    """Return (engine, reason) for the auto mode routing decision."""
    q = (query or "").strip()
    if _QUOTE_RE.search(q) or _EXACT_WORDS_RE.search(q):
        return "fts", "exact_quote"
    if _FILENAME_RE.search(q):
        return "fts", "filename_or_coordinate"
    if _ID_RE.search(q):
        return "fts", "identifier"
    if _DATE_RE.search(q):
        return "fts", "date"
    return "hindsight", "semantic_or_timeline"


def _normalize_fts(hit: dict) -> dict:
    item = dict(hit)
    item["engine"] = "fts"
    item.setdefault("session", None)
    item.setdefault("ts", None)
    item.setdefault("context", None)
    if "snippet" in item and "text" not in item:
        item["text"] = item["snippet"]
    return item


def _normalize_hindsight(hit: dict) -> dict:
    item = dict(hit)
    item["engine"] = "hindsight"
    item.setdefault("session", None)
    item.setdefault("ts", None)
    item.setdefault("context", None)
    text = item.get("text") if isinstance(item.get("text"), str) else ""
    coords = re.findall(r"[^\s`\"'\u201c\u201d\u300c\u300d]+\.md#[^\s`\"'\u201c\u201d\u300c\u300d,.;:]+", text)
    if item.get("coordinate") and item["coordinate"] not in coords:
        coords.insert(0, str(item["coordinate"]))
    if coords:
        item["coordinate"] = item.get("coordinate") or coords[0]
        item["coordinates"] = coords
    if "snippet" not in item:
        item["snippet"] = text[:320]
    return item


def _fts_search(
    query: str,
    limit: int,
    root: Path,
    vault: Path | None = None,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    role: str | None = None,
    source: str | None = None,
    stream: str | None = None,
    session: str | None = None,
    context: int = 0,
) -> list[dict]:
    rep = F.search(
        query,
        limit=limit,
        date_from=date_from,
        date_to=date_to,
        role=role,
        source=source,
        stream=stream,
        session=session,
        context=context,
        repo_root=root,
        vault=vault,
    )
    return [_normalize_fts(hit) for hit in rep.get("hits", [])[:limit]]


def _hindsight_search(query: str, limit: int, *, root: Path, base: str, bank: str,
                      timeout: int) -> list[dict]:
    rep = H.recall(query, base=base, bank=bank, limit=limit, repo_root=root, timeout=timeout)
    return [_normalize_hindsight(hit) for hit in rep.get("hits", [])[:limit]]


def _merge_hits(fts_hits: list[dict], hs_hits: list[dict], limit: int) -> list[dict]:
    merged: list[dict] = []
    index: dict[str, dict] = {}
    for hit in fts_hits + hs_hits:
        engine = hit.get("engine")
        key = hit.get("coordinate")
        if not key:
            source = hit.get("source")
            chunk = hit.get("chunk")
            if source is not None and chunk is not None:
                key = f"{source}#chunk-{chunk}"
            else:
                key = hit.get("document_id") or id(hit)
        key = str(key)
        if key in index:
            existing = index[key]
            engines = set(existing.get("engines") or [existing.get("engine")])
            if engine:
                engines.add(engine)
            existing["engines"] = sorted(e for e in engines if e)
            for k, v in hit.items():
                if k in ("engine", "engines"):
                    continue
                if k not in existing or existing.get(k) in (None, "", []):
                    existing[k] = v
            continue
        item = dict(hit)
        item["engines"] = [engine] if engine else []
        index[key] = item
        merged.append(item)
    return merged[:limit]


def query(
    query_text: str,
    *,
    mode: str = "auto",
    limit: int = 10,
    date_from: str | None = None,
    date_to: str | None = None,
    role: str | None = None,
    source: str | None = None,
    stream: str | None = None,
    session: str | None = None,
    context: int = 0,
    repo_root: Path | None = None,
    vault: Path | None = None,
    base: str | None = None,
    bank: str | None = None,
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    timeout: int = DEFAULT_QUERY_TIMEOUT,
) -> dict:
    q = (query_text or "").strip()
    if not q:
        raise F.StateError("query is required")
    if mode not in MODES:
        raise F.StateError("mode must be one of: " + ", ".join(MODES))
    root = repo_root_of(repo_root)
    explicit_base = base
    base = base or os.environ.get("SB_HINDSIGHT_BASE", H.DEFAULT_BASE)
    bank = bank or os.environ.get("SB_HINDSIGHT_BANK", H.DEFAULT_BANK)
    n = max(1, int(limit))
    fallback = {"used": False, "reason": None, "from": None}
    routing_reason: str | None = None

    has_fts_filters = any(
        (date_from, date_to, role, source, stream, session, int(context or 0) > 0)
    )

    def use_fts() -> list[dict]:
        return _fts_search(
            q,
            n,
            root,
            vault,
            date_from=date_from,
            date_to=date_to,
            role=role,
            source=source,
            stream=stream,
            session=session,
            context=int(context or 0),
        )

    hs_enabled = _hindsight_auto_enabled(explicit_base)

    if mode == "fts":
        engine_used = "fts"
        results = use_fts()
    elif mode == "hindsight":
        engine_used = "hindsight"
        results = _hindsight_search(q, n, root=root, base=base, bank=bank, timeout=timeout)
    elif mode == "hybrid":
        fts_hits: list[dict] = []
        fts_error: Exception | None = None
        try:
            fts_hits = use_fts()
        except F.StateError as exc:
            fts_error = exc
        try:
            hs_hits = _hindsight_search(q, n, root=root, base=base, bank=bank, timeout=timeout)
            results = _merge_hits(fts_hits, hs_hits, n)
            engine_used = "hybrid" if fts_error is None else "hindsight"
            if fts_error is not None:
                fallback = {"used": True, "reason": "fts_unavailable: " + str(fts_error), "from": "fts"}
        except H.HindsightError as exc:
            if fts_error is not None:
                raise fts_error
            results = fts_hits
            engine_used = "fts"
            fallback = {"used": True, "reason": "hindsight_error: " + str(exc)[:300], "from": "hindsight"}
    else:  # auto
        target, auto_reason = route_auto(q)
        if has_fts_filters:
            engine_used = "fts"
            routing_reason = "filtered_query"
            results = use_fts()
        elif target == "fts":
            engine_used = "fts"
            routing_reason = auto_reason
            results = use_fts()
        elif not hs_enabled:
            engine_used = "fts"
            routing_reason = "hindsight_disabled"
            results = use_fts()
        else:
            health = H.health(base, timeout=float(health_timeout))
            if not health.get("reachable"):
                reason = health.get("error") or ("HTTP " + str(health.get("status_code")))
                fallback = {"used": True, "reason": "hindsight_unreachable: " + str(reason)[:300],
                            "from": "hindsight"}
                engine_used = "fts"
                results = use_fts()
            else:
                routing_reason = auto_reason
                try:
                    results = _hindsight_search(q, n, root=root, base=base, bank=bank, timeout=timeout)
                    engine_used = "hindsight"
                except H.HindsightError as exc:
                    fallback = {"used": True, "reason": "hindsight_error: " + str(exc)[:300],
                                "from": "hindsight"}
                    engine_used = "fts"
                    results = use_fts()

    out: dict = {
        "query": q,
        "mode_requested": mode,
        "engine_used": engine_used,
        "fallback": fallback,
        "fallback_used": fallback["used"],
        "fallback_reason": fallback["reason"],
        "routing_reason": routing_reason,
        "count": len(results),
        "results": results,
    }
    return out
