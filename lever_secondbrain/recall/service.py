"""Unified read-only recall facade over SecondBrain (stdlib only, Python 3.9+).

Exposes the 5 semantic read primitives (`brief`, `recall`, `preflight`, `trace`,
`manifest`) plus `index`, all strictly read-only on `vault/` and recorded through
privacy-safe best-effort `lever_secondbrain.runtime.audit.record_access(root, module="recall", ...)`.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.assets import registry as asset_registry
from lever_secondbrain.knowledge import governance as KG
from lever_secondbrain.query import reader as QR
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.paths import memory_dir, repo_root_of, state_dir
from lever_secondbrain.runtime.planes import is_entry_suppressed, load_suppressed_entries, suppressed_state_hash
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path, redact
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import hindsight as H
from lever_secondbrain.state import prefs as P
from lever_secondbrain.state import unified_query as UQ
from lever_secondbrain.views import timeline as TL

from . import manifest as M
from . import upper_index as UI

SECTION_ORDER: tuple[str, ...] = (
    "principles",
    "cognition",
    "hypotheses",
    "safeguards",
    "knowledge_and_assets",
    "timeline",
    "leverage",
    "live_notes",
    "memory_evidence",
)

TRACE_MODES: tuple[str, ...] = ("session", "range", "date", "daily", "get", "timeline")

_EMPTY_BRIEF_MARKERS = frozenset(
    {
        "- (no active preferences)",
        "- \uff08\u5f53\u524d\u65e0\u6d3b\u8dc3\u504f\u597d\uff09",
        "- (no pinned cognition pages)",
        "- \uff08\u6682\u65e0\u7f6e\u9876\u8ba4\u77e5\u9875\uff09",
        "- (no pinned external assets)",
        "- \uff08\u6682\u65e0\u7f6e\u9876\u5916\u90e8\u8d44\u4ea7\uff09",
    }
)

# quota-ok: compact line display cap for brief projection lines
_BRIEF_LINE_CHARS = 180
# quota-ok: physical MCP/HTTP tool-response payload safety cap preventing client truncation retry loops
DEFAULT_RANGE_TRACE_LIMIT = 50
# quota-ok: physical upper ceiling for a single range trace response payload
MAX_RANGE_TRACE_LIMIT = 500
# quota-ok: physical MCP/HTTP tool-response payload safety cap preventing context overflow
DEFAULT_DATE_TRACE_LIMIT = 50
# quota-ok: physical MCP/HTTP tool-response payload safety cap preventing context overflow
MAX_DATE_TRACE_LIMIT = 500
# quota-ok: compact session navigation list cap when range trace is truncated
_RANGE_SESSION_SUMMARY_CAP = 30
# quota-ok: physical per-request fan-out cap preventing slow multi-query MCP/HTTP bursts
MAX_RECALL_QUERIES = 6
# quota-ok: physical adjacent-turn snippet window cap preventing MCP/HTTP payload bloat
MAX_RECALL_CONTEXT = 3

_DATE_YYYY_MM_DD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_recall_queries(
    query: str | None = None,
    queries: Iterable[str] | None = None,
) -> list[str]:
    """Combine, trim, deduplicate, and bound recall query variants (1..MAX_RECALL_QUERIES)."""
    raw: list[str] = []
    if query is not None:
        if not isinstance(query, str):
            raise ValueError("parameter 'query' must be a string")
        q = query.strip()
        if q:
            raw.append(q)
    if queries is not None:
        if isinstance(queries, (str, bytes)):
            raise ValueError("parameter 'queries' must be a list of strings")
        for item in queries:
            if not isinstance(item, str):
                raise ValueError("parameter 'queries' items must be strings")
            s = item.strip()
            if s:
                raw.append(s)
    deduped: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    if not deduped:
        raise ValueError("recall requires 'query' or at least one non-empty variant in 'queries'")
    if len(deduped) > MAX_RECALL_QUERIES:
        raise ValueError(
            f"recall accepts at most {MAX_RECALL_QUERIES} unique non-empty queries (got {len(deduped)})"
        )
    return deduped


def validate_iso_date(value: str | None, name: str) -> str | None:
    """Validate optional YYYY-MM-DD date string strictly."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"parameter '{name}' must be a YYYY-MM-DD string")
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _DATE_YYYY_MM_DD_RE.fullmatch(cleaned):
        raise ValueError(f"parameter '{name}' must be a valid YYYY-MM-DD date")
    try:
        dt.date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"parameter '{name}' must be a valid YYYY-MM-DD date") from exc
    return cleaned


def validate_recall_context(context: object) -> int:
    """Validate optional adjacent-turn context window (non-bool int in 0..MAX_RECALL_CONTEXT)."""
    if context is None:
        return 0
    if isinstance(context, bool) or not isinstance(context, int):
        raise ValueError(f"parameter 'context' must be an integer between 0 and {MAX_RECALL_CONTEXT}")
    if context < 0 or context > MAX_RECALL_CONTEXT:
        raise ValueError(f"parameter 'context' must be between 0 and {MAX_RECALL_CONTEXT}")
    return context


def _duration_ms(t0: float) -> int:
    return max(0, int((time.perf_counter() - t0) * 1000))


def _trim_line(text: str, width: int = _BRIEF_LINE_CHARS) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    return flat[: max(1, width - 3)].rstrip() + "..."


def _read_live_preferences_lines(root: Path, vault: Path | None) -> list[str]:
    if vault is None:
        bpath = P.brief_path(root)
        if bpath.is_file():
            try:
                raw = bpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw = ""
            if raw and not has_stop_marker(raw):
                lines: list[str] = []
                for ln in raw.splitlines():
                    s = ln.strip()
                    if not s or s.startswith("#") or s.startswith("<!--"):
                        continue
                    if s in _EMPTY_BRIEF_MARKERS:
                        continue
                    if s.startswith("- "):
                        lines.append(_trim_line(redact(s, root)))
                return lines

    try:
        rep = P.list_prefs(include_all=False, repo_root=root, vault=vault)
    except Exception:
        return []
    out: list[str] = []
    for item in rep.get("preferences") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        val = str(item.get("value") or "").strip()
        if key and val:
            out.append(_trim_line(redact(f"- `{key}`: {val}", root)))
    return out


def _read_pinned_brief_lines(root: Path, vault: Path | None) -> list[str]:
    if vault is None:
        pb = KG.pinned_brief_path(root)
        if pb.is_file():
            try:
                raw = pb.read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw = ""
            if raw and not has_stop_marker(raw):
                lines: list[str] = []
                for ln in raw.splitlines():
                    s = ln.strip()
                    if not s or s.startswith("#") or s.startswith("<!--"):
                        continue
                    if s in _EMPTY_BRIEF_MARKERS:
                        continue
                    if s.startswith("- "):
                        lines.append(_trim_line(redact(s, root)))
                return lines

    lines = []
    try:
        cog = KG.list_cognition(pinned_only=True, include_superseded=False, repo_root=root, vault=vault)
        for group_key in ("confirmed_and_verified", "needs_review", "auto"):
            for item in cog.get(group_key) or []:
                auth = str(item.get("authority") or "auto")
                path = str(item.get("path") or "")
                title = str(item.get("title") or path)
                lines.append(_trim_line(redact(f"- [{auth}] `{path}` ({title})", root)))
    except Exception:
        pass

    try:
        areg = asset_registry.list_assets(
            include_retired=False,
            pinned_only=True,
            repo_root=root,
            vault=vault,
        )
        for item in areg.get("assets") or []:
            if not isinstance(item, dict):
                continue
            status_val = str(item.get("status") or "").lower()
            if status_val not in ("working", "evergreen") or not item.get("pinned"):
                continue
            lines.append(
                _trim_line(
                    redact(
                        f"- [{status_val}] `{item.get('id')}` {item.get('title')} -> `{item.get('uri')}`",
                        root,
                    )
                )
            )
    except Exception:
        pass
    return lines


def _hot_memory_matches(root: Path, vault: Path | None, query: str) -> list[str]:
    sdir = state_dir(root, vault)
    vault_base = vault.resolve() if vault is not None else (root / "vault").resolve()
    if not sdir.is_dir() or is_protected_path(sdir, vault_base):
        return []
    q = (query or "").strip()
    if not q:
        return []
    _, raw_terms = F.build_relaxed_terms(q)
    terms = [t.lower() for t in raw_terms if t.strip()]
    if not terms:
        terms = [q.lower()]

    matches: list[str] = []
    for fname in ("hot-memory.md", "\u70ed\u8bb0\u5fc6\u5361.md"):
        p = sdir / fname
        if not p.is_file():
            continue
        raw = UI._safe_read_markdown(p, sdir, vault_base)
        if not raw:
            continue
        for line in raw.splitlines():
            s = line.strip()
            if not s or s.startswith("<!--") or s == "---":
                continue
            low = s.lower()
            if any(t in low for t in terms):
                cleaned = _trim_line(redact(s, root))
                if cleaned not in matches:
                    matches.append(cleaned)
    return matches


def brief(
    repo_root: Path | None = None,
    vault: Path | None = None,
    *,
    domain: str | None = None,
    topic: str | None = None,
    record_audit: bool = True,
) -> dict[str, Any]:
    """Return a compact session-startup or domain-scoped orientation brief."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    dom = (domain or "").strip() or None
    top = (topic or "").strip() or None

    mf = M.build_manifest(root, vault)
    live_prefs = _read_live_preferences_lines(root, vault)
    pinned = _read_pinned_brief_lines(root, vault)

    result: dict[str, Any] = {
        "manifest_one_liner": mf["one_liner"],
        "live_preferences": live_prefs,
        "pinned_brief": pinned,
    }

    hits_count = len(live_prefs) + len(pinned)
    fallback_code: str | None = None

    if dom or top:
        search_q = " ".join(part for part in (top, dom) if part)
        # If only domain is given, combine domain-scoped browse and keyword match for high recall.
        res_primary = UI.search_upper(
            root,
            query=top or "",
            vault=vault,
            layers=("principles", "cognition", "safeguards"),
            domain=dom,
            limit_per_layer=5,
        )
        by_layer = dict(res_primary.get("by_layer") or {})
        fallback_code = res_primary.get("source") if res_primary.get("source") == "memory_fallback" else None

        if dom and not top:
            res_kw = UI.search_upper(
                root,
                query=dom,
                vault=vault,
                layers=("principles", "cognition", "safeguards"),
                domain=None,
                limit_per_layer=5,
            )
            if fallback_code is None and res_kw.get("source") == "memory_fallback":
                fallback_code = "memory_fallback"
            for layer_name, items in (res_kw.get("by_layer") or {}).items():
                existing = by_layer.setdefault(layer_name, [])
                seen_paths = {it.get("path") for it in existing}
                for it in items:
                    if it.get("path") not in seen_paths:
                        existing.append(it)
                        seen_paths.add(it.get("path"))

        def compact_rows(items: list[dict[str, Any]], *, include_auth: bool = False) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for it in items:
                row: dict[str, Any] = {
                    "title": it.get("title", ""),
                    "path": it.get("path", ""),
                    "snippet": _trim_line(str(it.get("snippet") or "")),
                }
                if include_auth:
                    row["authority"] = it.get("authority", "")
                    row["pinned"] = bool(it.get("pinned"))
                out.append(row)
            return out

        scoped: dict[str, Any] = {}
        if by_layer.get("principles"):
            scoped["principles"] = compact_rows(by_layer["principles"])
        if by_layer.get("cognition"):
            scoped["cognition"] = compact_rows(by_layer["cognition"], include_auth=True)
        if by_layer.get("safeguards"):
            scoped["safeguards"] = compact_rows(by_layer["safeguards"], include_auth=True)
        hot = _hot_memory_matches(root, vault, search_q)
        if hot:
            scoped["hot_memory"] = hot

        result["scope"] = {"domain": dom, "topic": top}
        result["scoped"] = scoped
        hits_count += sum(len(v) for v in scoped.values())

    if record_audit:
        AUDIT.record_access(
            root,
            module="recall",
            cmd="brief",
            mode="scoped" if (dom or top) else "compact",
            fallback=fallback_code,
            hits=hits_count,
            ok=True,
            duration_ms=_duration_ms(t0),
        )
    return result


def format_brief_text(data: dict[str, Any], *, max_chars: int | None = None) -> str:
    """Render `brief()` payload into compact text (~100-350 tokens when unscoped)."""
    lines: list[str] = [f"[Manifest] {data.get('manifest_one_liner', '')}"]

    prefs = data.get("live_preferences") or []
    if prefs:
        lines.append("")
        lines.append("[Live Preferences]")
        lines.extend(prefs)

    pinned = data.get("pinned_brief") or []
    if pinned:
        lines.append("")
        lines.append("[Pinned]")
        lines.extend(pinned)

    scoped = data.get("scoped") or {}
    if scoped:
        scope = data.get("scope") or {}
        label = " / ".join(
            f"{k}={v}" for k, v in (("domain", scope.get("domain")), ("topic", scope.get("topic"))) if v
        )
        lines.append("")
        lines.append(f"[Scoped: {label}]")
        for key in ("principles", "cognition", "safeguards"):
            items = scoped.get(key) or []
            if not items:
                continue
            lines.append(f"  {key}:")
            for it in items:
                badge = f"[{it['authority']}] " if it.get("authority") else ""
                lines.append(f"  - {badge}{it.get('title')} (`{it.get('path')}`)")
        hot = scoped.get("hot_memory") or []
        if hot:
            lines.append("  hot_memory:")
            for h in hot:
                lines.append(f"  - {h}")
    text = "\n".join(lines)
    if max_chars is not None:
        cap = max(1, int(max_chars))
        if len(text) > cap:
            if cap <= 3:
                return text[:cap]
            return text[: cap - 3].rstrip() + "..."
    return text


def _parse_requested_sections(layers: Iterable[str] | str | None) -> tuple[list[str] | None, bool]:
    """Return (upper_layers_or_None, include_memory_evidence)."""
    if layers is None:
        return None, True
    raw: list[str] = []
    if isinstance(layers, str):
        raw = [p.strip().lower() for p in layers.split(",") if p.strip()]
    else:
        for item in layers:
            for p in str(item or "").split(","):
                if p.strip():
                    raw.append(p.strip().lower())
    if not raw or "all" in raw:
        return None, True

    include_memory = False
    upper_tokens: list[str] = []
    for tok in raw:
        if tok in ("memory_evidence", "memory", "01-memory"):
            include_memory = True
        else:
            upper_tokens.append(tok)
    upper_layers = UI._normalize_layers(upper_tokens) if upper_tokens else []
    return upper_layers, include_memory


def _redact_context_window(
    raw_ctx: Any,
    root: Path,
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    def _clean_items(items: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            coord = item.get("coordinate")
            if suppressed is not None and is_entry_suppressed(
                None, str(coord) if coord else None, suppressed
            ):
                continue
            out.append(
                {
                    "coordinate": coord,
                    "date": item.get("date"),
                    "time": item.get("time"),
                    "role": item.get("role"),
                    "snippet": redact(str(item.get("snippet") or ""), root),
                }
            )
        return out

    if not isinstance(raw_ctx, dict):
        return {"before": [], "after": []}
    return {
        "before": _clean_items(raw_ctx.get("before")),
        "after": _clean_items(raw_ctx.get("after")),
    }


def _memory_hit_rank(hit: dict[str, Any]) -> tuple[int, float]:
    stage = str(hit.get("match_stage") or "")
    exact_priority = 1 if stage == "exact" else 0
    raw_score = hit.get("score")
    score_val = float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else 0.0
    return (exact_priority, score_val)


def recall(
    repo_root: Path | None = None,
    query: str = "",
    *,
    queries: Iterable[str] | None = None,
    vault: Path | None = None,
    layers: Iterable[str] | str | None = None,
    domain: str | None = None,
    role: str | None = None,
    source: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    stream: str | None = None,
    context: int = 0,
    limit_per_layer: int = 5,
    memory_limit: int = 5,
    mode: str = "auto",
    record_audit: bool = True,
) -> dict[str, Any]:
    """Strictly partitioned multi-layer recall across upper spaces and 01-memory."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    try:
        queries_list = normalize_recall_queries(query, queries)
        d_from = validate_iso_date(date_from, "date_from")
        d_to = validate_iso_date(date_to, "date_to")
        if d_from and d_to and d_from > d_to:
            raise ValueError("parameter 'date_from' must not be later than 'date_to'")
        ctx_win = validate_recall_context(context)
        norm_mode = (mode or "auto").strip().lower()
        if norm_mode not in UQ.MODES:
            raise ValueError("parameter 'mode' must be one of: " + ", ".join(UQ.MODES))
    except ValueError:
        if record_audit:
            AUDIT.record_access(
                root,
                module="recall",
                cmd="recall",
                mode=mode,
                fallback="invalid_params",
                hits=0,
                ok=False,
                duration_ms=_duration_ms(t0),
            )
        raise

    primary_q = queries_list[0]
    upper_layers, include_memory = _parse_requested_sections(layers)
    lim_upper = max(1, int(limit_per_layer))
    lim_mem = max(1, int(memory_limit))
    dom = (domain or "").strip() or None
    role_val = (role or "").strip() or None
    source_val = (source or "").strip() or None
    stream_val = (stream or "").strip() or None

    upper_source = "skipped"
    by_layer: dict[str, list[dict[str, Any]]] = {}
    if upper_layers is None or len(upper_layers) > 0:
        ures = UI.search_upper(
            root,
            primary_q,
            queries=queries_list,
            vault=vault,
            layers=upper_layers,
            domain=dom,
            limit_per_layer=lim_upper,
        )
        upper_source = str(ures.get("source") or "disk")
        by_layer = ures.get("by_layer") or {}

    memory_status = "skipped"
    memory_engine: str | None = None
    memory_hits: list[dict[str, Any]] = []
    fallback_reasons: list[str] = []
    if upper_source == "memory_fallback":
        fallback_reasons.append("upper_memory_fallback")

    if include_memory:
        suppressed = load_suppressed_entries(root)
        best_mem: dict[str, tuple[tuple[int, float], int, dict[str, Any]]] = {}
        order_seq = 0
        try:
            for vq in queries_list:
                mrep = UQ.query(
                    vq,
                    mode=norm_mode,
                    limit=lim_mem,
                    date_from=d_from,
                    date_to=d_to,
                    role=role_val,
                    source=source_val,
                    stream=stream_val,
                    context=ctx_win,
                    repo_root=root,
                    vault=vault,
                )
                memory_status = "ok"
                if memory_engine is None:
                    memory_engine = mrep.get("engine_used")
                for hit in mrep.get("results") or []:
                    if not isinstance(hit, dict):
                        continue
                    raw_coord = hit.get("coordinate")
                    raw_eid = hit.get("entry_id")
                    hit_coord = str(raw_coord) if raw_coord else None
                    hit_eid = str(raw_eid) if raw_eid else None
                    if is_entry_suppressed(hit_eid, hit_coord, suppressed):
                        continue
                    extra_coords = hit.get("coordinates")
                    if isinstance(extra_coords, list) and any(
                        is_entry_suppressed(None, str(c), suppressed) for c in extra_coords if c
                    ):
                        continue
                    compact_hit: dict[str, Any] = {
                        "layer": "memory_evidence",
                        "coordinate": hit.get("coordinate"),
                        "date": hit.get("date"),
                        "time": hit.get("time"),
                        "role": hit.get("role"),
                        "source": hit.get("source"),
                        "stream": hit.get("stream"),
                        "session": hit.get("session"),
                        "score": hit.get("score"),
                        "match_stage": hit.get("match_stage"),
                        "snippet": redact(str(hit.get("snippet") or hit.get("text") or ""), root),
                    }
                    if ctx_win > 0 and isinstance(hit.get("context"), dict):
                        compact_hit["context"] = _redact_context_window(
                            hit["context"], root, suppressed=suppressed
                        )
                    order_seq += 1
                    coord = compact_hit.get("coordinate")
                    dedup_key = str(coord) if coord else f"__no_coord_{order_seq}"
                    rank = _memory_hit_rank(compact_hit)
                    prev = best_mem.get(dedup_key)
                    if prev is None or rank > prev[0]:
                        best_mem[dedup_key] = (rank, order_seq, compact_hit)
        except F.StateError:
            memory_status = "memory_index_missing"
            fallback_reasons.append("memory_index_missing")
            best_mem.clear()
        except H.HindsightError:
            memory_status = "hindsight_unavailable"
            fallback_reasons.append("hindsight_unavailable")
            best_mem.clear()
        except (sqlite3.Error, OSError):
            memory_status = "memory_index_missing"
            fallback_reasons.append("memory_index_unavailable")
            best_mem.clear()

        if best_mem:
            if len(queries_list) == 1:
                ordered = sorted(best_mem.values(), key=lambda tup: tup[1])
            else:
                ordered = sorted(
                    best_mem.values(),
                    key=lambda tup: (
                        -tup[0][0],
                        -tup[0][1],
                        str(tup[2].get("date") or ""),
                        str(tup[2].get("time") or ""),
                        str(tup[2].get("coordinate") or ""),
                    ),
                )
            memory_hits = [tup[2] for tup in ordered[:lim_mem]]

    sections: dict[str, list[dict[str, Any]]] = {}

    if by_layer.get("principles"):
        sections["principles"] = by_layer["principles"]
    if by_layer.get("cognition"):
        sections["cognition"] = by_layer["cognition"]
    if by_layer.get("hypothesis"):
        sections["hypotheses"] = by_layer["hypothesis"]
    if by_layer.get("safeguards"):
        sections["safeguards"] = by_layer["safeguards"]

    ka_items: list[dict[str, Any]] = []
    ka_items.extend(by_layer.get("knowledge") or [])
    ka_items.extend(by_layer.get("assets") or [])
    if ka_items:
        sections["knowledge_and_assets"] = ka_items

    if by_layer.get("timeline"):
        sections["timeline"] = by_layer["timeline"]
    if by_layer.get("leverage"):
        sections["leverage"] = by_layer["leverage"]
    if by_layer.get("live_notes"):
        sections["live_notes"] = by_layer["live_notes"]
    if memory_hits:
        sections["memory_evidence"] = memory_hits

    total_hits = sum(len(v) for v in sections.values())
    if record_audit:
        AUDIT.record_access(
            root,
            module="recall",
            cmd="recall",
            mode=norm_mode,
            fallback=fallback_reasons[0] if fallback_reasons else None,
            hits=total_hits,
            ok=True,
            duration_ms=_duration_ms(t0),
        )

    out: dict[str, Any] = {
        "query": primary_q,
        "upper_index_source": upper_source,
        "memory_status": memory_status,
        "memory_engine": memory_engine,
        "filters": {
            "layers": list(upper_layers) if upper_layers is not None else None,
            "include_memory": include_memory,
            "domain": dom,
            "mode": norm_mode,
            "role": role_val,
            "source": source_val,
            "date_from": d_from,
            "date_to": d_to,
            "stream": stream_val,
            "context": ctx_win,
        },
        "total_hits": total_hits,
        "section_counts": {k: len(v) for k, v in sections.items()},
        "sections": sections,
    }
    if len(queries_list) > 1:
        out["queries_used"] = queries_list
    return out


def preflight(
    repo_root: Path | None = None,
    target: str = "",
    *,
    vault: Path | None = None,
    limit: int = 8,
    record_audit: bool = True,
) -> dict[str, Any]:
    """Pre-action pitfall & redline check over safeguards checklist, ledger, and principles."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    q = (target or "").strip()
    if not q:
        if record_audit:
            AUDIT.record_access(
                root,
                module="recall",
                cmd="preflight",
                fallback="empty_target",
                hits=0,
                ok=False,
                duration_ms=_duration_ms(t0),
            )
        raise UI.UpperIndexError("preflight target is required")

    lim = max(1, int(limit))
    ures = UI.search_upper(
        root,
        q,
        vault=vault,
        layers=("safeguards", "principles"),
        limit_per_layer=lim * 2,
    )
    by_layer = ures.get("by_layer") or {}
    safeguard_hits = by_layer.get("safeguards") or []
    checklist_hits = [
        it for it in safeguard_hits if it.get("domain") == "checklist" or it.get("authority") == "floor"
    ][:lim]
    ledger_hits = [
        it for it in safeguard_hits if it.get("domain") != "checklist" and it.get("authority") != "floor"
    ][:lim]
    principle_hits = (by_layer.get("principles") or [])[:lim]
    total = len(checklist_hits) + len(ledger_hits) + len(principle_hits)
    source_mode = str(ures.get("source") or "disk")

    if record_audit:
        AUDIT.record_access(
            root,
            module="recall",
            cmd="preflight",
            mode="safeguards+principles",
            fallback="upper_memory_fallback" if source_mode == "memory_fallback" else None,
            hits=total,
            ok=True,
            duration_ms=_duration_ms(t0),
        )

    return {
        "target": q,
        "upper_index_source": source_mode,
        "checklist_hits": checklist_hits,
        "ledger_hits": ledger_hits,
        "principle_hits": principle_hits,
        "total_hits": total,
    }


def _iter_vault_entries(
    root: Path,
    vault: Path | None,
    *,
    stream: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[QR.MemoryHit]:
    if vault is None:
        return QR.iter_all_entries(stream=stream, repo_root=root, date_from=date_from, date_to=date_to)
    mdir = memory_dir(root, vault)
    suppressed = load_suppressed_entries(root)
    hits: list[QR.MemoryHit] = []
    for md in QR.iter_memory_files(mdir, stream=stream, repo_root=root, date_from=date_from, date_to=date_to):
        hits.extend(QR._parse_file(md, mdir, suppressed=suppressed))
    return sorted(hits, key=QR._hit_sort_key)


def _get_vault_coordinate(root: Path, vault: Path | None, coordinate: str) -> QR.MemoryHit | None:
    if vault is None:
        return QR.get_by_coordinate(coordinate, repo_root=root)
    if "#" not in coordinate:
        raise ValueError("coordinate must be '<rel_path>#<entry_id>'")
    rel_path, entry_id = coordinate.split("#", 1)
    if not rel_path or not entry_id:
        return None
    rel = Path(rel_path)
    if rel.is_absolute():
        return None
    mdir = memory_dir(root, vault).resolve()
    raw_target = mdir / rel
    if is_protected_path(rel, mdir) or is_protected_path(raw_target, mdir):
        return None
    try:
        target = raw_target.resolve()
        target.relative_to(mdir)
    except (OSError, ValueError):
        return None
    if is_protected_path(target, mdir) or not target.is_file():
        return None
    suppressed = load_suppressed_entries(root)
    if is_entry_suppressed(entry_id, coordinate, suppressed):
        return None
    for hit in QR._parse_file(target, mdir, suppressed=suppressed):
        if hit.entry_id == entry_id:
            if has_stop_marker(hit.content):
                return None
            return hit
    return None


def _valid_hhmm(hhmm: str) -> bool:
    if not hhmm.isascii() or not re.fullmatch(r"\d{2}:\d{2}", hhmm):
        return False
    hh, mm = int(hhmm[:2]), int(hhmm[3:])
    return 0 <= hh <= 23 and 0 <= mm <= 59


def _parse_daily_cutoff(raw_digest: str, day: str) -> tuple[str | None, str | None, str | None]:
    """Extract (cutoff_display, cutoff_date, cutoff_hhmm) in document order, failing on first invalid/mismatched cutoff."""
    for line in (raw_digest or "").splitlines():
        s = line.strip()
        if s.startswith("<!--"):
            header_body = s[4:].split("-->", 1)[0]
            if re.search(r"(?:^|\||\s)cutoff\s*:", header_body, re.I):
                m_seg = re.search(r"(?:^|\||\s)cutoff\s*:\s*([^|\n]*)", header_body, re.I)
                if m_seg:
                    seg = m_seg.group(1).strip()
                    m_dt = re.fullmatch(r"(?:(\d{4}-\d{2}-\d{2})\s+)?(\d{2}:\d{2})", seg)
                    if m_dt:
                        cdate = m_dt.group(1) or day
                        chhmm = m_dt.group(2)
                        if cdate == day and _valid_hhmm(chhmm):
                            try:
                                dt.date.fromisoformat(cdate)
                                return f"{cdate} {chhmm}", cdate, chhmm
                            except ValueError:
                                pass
                return None, None, None
            continue

        m_body_key = re.match(r"^\s*(?:[-*]\s*)?cutoff\s*:(.*)$", line, re.I)
        if m_body_key:
            rest = m_body_key.group(1).strip()
            m_body = re.fullmatch(r"(?:(\d{4}-\d{2}-\d{2})\s+)?(\d{2}:\d{2})", rest)
            if m_body:
                cdate = m_body.group(1) or day
                chhmm = m_body.group(2)
                if cdate == day and _valid_hhmm(chhmm):
                    try:
                        dt.date.fromisoformat(cdate)
                        return f"{cdate} {chhmm}", cdate, chhmm
                    except ValueError:
                        pass
            return None, None, None
    return None, None, None


def _parse_digest_suppressed_hash(raw_digest: str) -> str | None:
    found: list[str] = []
    for line in (raw_digest or "").splitlines()[:5]:
        s = line.strip()
        if not s.startswith("<!--"):
            continue
        header_body = s[4:].split("-->", 1)[0]
        if not re.search(r"(?:^|\||\s)suppressed_hash\s*:", header_body, re.I):
            continue
        matches = re.findall(r"(?:^|\||\s)suppressed_hash\s*:\s*([^\s|>]+)", header_body, re.I)
        if not matches:
            return None
        for raw_val in matches:
            val = raw_val.strip()
            if not re.fullmatch(r"[0-9a-fA-F]{12}", val):
                return None
            found.append(val.lower())
    if len(found) == 1:
        return found[0]
    return None


def _is_after_cutoff(hit: QR.MemoryHit, cutoff_date: str, cutoff_hhmm: str) -> bool:
    try:
        cutoff_end = dt.datetime.fromisoformat(f"{cutoff_date}T{cutoff_hhmm}:59")
    except ValueError:
        return True
    if hit.ts:
        try:
            parsed = dt.datetime.fromisoformat(hit.ts.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                entry_dt = parsed.replace(microsecond=0)
            elif parsed.strftime("%Y-%m-%d %H:%M") == f"{hit.date} {hit.time}":
                entry_dt = parsed.replace(tzinfo=None, microsecond=0)
            elif hit.date and hit.time:
                try:
                    wall_hm = dt.datetime.fromisoformat(f"{hit.date}T{hit.time}:00")
                    parsed_utc_hm = parsed.astimezone(dt.timezone.utc).replace(
                        tzinfo=None, second=0, microsecond=0
                    )
                    implied_offset = wall_hm - parsed_utc_hm
                    if dt.timedelta(hours=-12) <= implied_offset <= dt.timedelta(hours=14):
                        entry_dt = parsed.astimezone(dt.timezone(implied_offset)).replace(
                            tzinfo=None, microsecond=0
                        )
                    else:
                        entry_dt = wall_hm
                except ValueError:
                    entry_dt = parsed.replace(tzinfo=None, microsecond=0)
            else:
                entry_dt = parsed.replace(tzinfo=None, microsecond=0)
            return entry_dt > cutoff_end
        except ValueError:
            pass
    if hit.date and hit.time:
        return (hit.date, hit.time) > (cutoff_date, cutoff_hhmm)
    return True


def _summarize_sessions(
    hits: list[QR.MemoryHit],
    *,
    max_sessions: int = _RANGE_SESSION_SUMMARY_CAP,
) -> tuple[list[dict[str, Any]], int]:
    """Return compact session metadata (without entry bodies) plus total session count."""
    buckets: dict[str, list[QR.MemoryHit]] = {}
    order: list[str] = []
    for hit in hits:
        key = hit.session or "(no-session)"
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(hit)
    total_sessions = len(order)
    selected = order[-max_sessions:] if total_sessions > max_sessions else order
    summaries: list[dict[str, Any]] = []
    for key in selected:
        items = buckets[key]
        summaries.append(
            {
                "session": None if key == "(no-session)" else key,
                "count": len(items),
                "first": f"{items[0].date} {items[0].time}",
                "last": f"{items[-1].date} {items[-1].time}",
                "sources": sorted({h.source for h in items}),
            }
        )
    return summaries, total_sessions


def trace(
    repo_root: Path | None = None,
    mode: str = "",
    *,
    vault: Path | None = None,
    session_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
    date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    year: int | str | None = None,
    source: str | None = None,
    role: str | None = None,
    stream: str | None = None,
    group_by_session: bool = False,
    include_delta: bool = True,
    coordinate: str | None = None,
    domain: Iterable[str] | str | None = None,
    level: str = "all",
    with_metrics: bool = False,
    limit: int | None = None,
    record_audit: bool = True,
) -> dict[str, Any]:
    """Unified exact traceback router (`session`, `range`, `date`, `daily`, `get`, `timeline`)."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    norm_mode = (mode or "").strip().lower()
    if norm_mode not in TRACE_MODES:
        if record_audit:
            AUDIT.record_access(
                root,
                module="recall",
                cmd="trace",
                mode=norm_mode or "invalid",
                fallback="invalid_mode",
                hits=0,
                ok=False,
                duration_ms=_duration_ms(t0),
            )
        raise UI.UpperIndexError("trace mode must be one of: " + ", ".join(TRACE_MODES))

    roles_set = QR.parse_roles(role) if role is not None else None

    try:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit must be a positive integer")

        if norm_mode == "session":
            sid = (session_id or "").strip()
            if not sid:
                raise ValueError("session_id is required for trace mode='session'")
            if vault is None:
                hits = QR.get_session(sid, stream=stream, repo_root=root, roles=roles_set)
            else:
                all_hits = _iter_vault_entries(root, vault, stream=stream)
                hits = QR.filter_roles([h for h in all_hits if h.session == sid], roles_set)
            total_matched = len(hits)
            truncated = limit is not None and total_matched > limit
            sliced = hits[:limit] if truncated and limit is not None else hits
            payload: dict[str, Any] = {
                "mode": "session",
                "session_id": sid,
                "count": len(sliced),
                "entries": [dataclasses.asdict(h) for h in sliced],
            }
            if limit is not None:
                payload["total_matched"] = total_matched
                payload["limit"] = limit
                payload["truncated"] = truncated
                if truncated:
                    payload["hint"] = (
                        f"Matched {total_matched} entries in session; returned first {len(sliced)} "
                        f"(limit={limit}). Filter by role or raise limit if more turns are needed."
                    )
            hits_n = len(sliced)

        elif norm_mode == "range":
            if not start or not end:
                raise ValueError("start and end are required for trace mode='range'")
            if vault is None:
                hits = QR.list_by_range(
                    start,
                    end,
                    date=date,
                    stream=stream,
                    repo_root=root,
                    source=source,
                    session=session_id,
                    roles=roles_set,
                )
            else:
                start_dt = QR._parse_bound(start, default_date=date, is_end=False)
                end_dt = QR._parse_bound(end, default_date=date, is_end=True)
                if end_dt < start_dt:
                    raise ValueError(f"range end ({end}) must not be earlier than start ({start})")
                raw_hits = _iter_vault_entries(
                    root,
                    vault,
                    stream=stream,
                    date_from=start_dt.strftime("%Y-%m-%d"),
                    date_to=end_dt.strftime("%Y-%m-%d"),
                )
                hits = []
                for hit in raw_hits:
                    if source and hit.source != source:
                        continue
                    if session_id and hit.session != session_id:
                        continue
                    if roles_set is not None and hit.role not in roles_set:
                        continue
                    hdt = QR._hit_local_dt(hit)
                    if hdt is not None and start_dt <= hdt <= end_dt:
                        hits.append(hit)
            effective_limit = (
                min(limit, MAX_RANGE_TRACE_LIMIT) if limit is not None else DEFAULT_RANGE_TRACE_LIMIT
            )
            total_matched = len(hits)
            truncated = total_matched > effective_limit
            sliced = hits[:effective_limit] if truncated else hits
            if group_by_session:
                payload = {
                    "mode": "range",
                    "grouped": True,
                    "count": len(sliced),
                    "total_matched": total_matched,
                    "limit": effective_limit,
                    "truncated": truncated,
                    "sessions": QR.group_hits_by_session(sliced),
                }
            else:
                payload = {
                    "mode": "range",
                    "grouped": False,
                    "count": len(sliced),
                    "total_matched": total_matched,
                    "limit": effective_limit,
                    "truncated": truncated,
                    "entries": [dataclasses.asdict(h) for h in sliced],
                }
            if truncated:
                session_summary, total_sessions = _summarize_sessions(hits)
                payload["total_sessions"] = total_sessions
                payload["session_summary"] = session_summary
                payload["hint"] = (
                    f"Matched {total_matched} entries across {total_sessions} session(s); returned first "
                    f"{len(sliced)} (limit={effective_limit}). Do not retry the same wide range: narrow "
                    "start/end, filter by source/role/stream, use sb_recall for topic search, or inspect "
                    "session_summary and call sb_trace(mode='session', session_id=...)."
                )
            hits_n = len(sliced)

        elif norm_mode == "date":
            day = validate_iso_date(date, "date")
            if not day:
                raise ValueError("date is required for trace mode='date'")
            if vault is None:
                hits = QR.list_by_date(
                    day,
                    stream=stream,
                    repo_root=root,
                    source=source,
                    session=session_id,
                    roles=roles_set,
                )
            else:
                raw_hits = _iter_vault_entries(root, vault, stream=stream, date_from=day, date_to=day)
                hits = QR.filter_roles(
                    [
                        h
                        for h in raw_hits
                        if h.date == day
                        and (not source or h.source == source)
                        and (not session_id or h.session == session_id)
                    ],
                    roles_set,
                )
            effective_limit = (
                min(limit, MAX_DATE_TRACE_LIMIT) if limit is not None else DEFAULT_DATE_TRACE_LIMIT
            )
            total_matched = len(hits)
            truncated = total_matched > effective_limit
            sliced = hits[:effective_limit] if truncated else hits
            if group_by_session:
                payload = {
                    "mode": "date",
                    "date": day,
                    "grouped": True,
                    "count": len(sliced),
                    "total_matched": total_matched,
                    "limit": effective_limit,
                    "truncated": truncated,
                    "sessions": QR.group_hits_by_session(sliced),
                }
            else:
                payload = {
                    "mode": "date",
                    "date": day,
                    "grouped": False,
                    "count": len(sliced),
                    "total_matched": total_matched,
                    "limit": effective_limit,
                    "truncated": truncated,
                    "entries": [dataclasses.asdict(h) for h in sliced],
                }
            if truncated:
                session_summary, total_sessions = _summarize_sessions(hits)
                payload["total_sessions"] = total_sessions
                payload["session_summary"] = session_summary
                payload["hint"] = (
                    f"Matched {total_matched} entries on {day} across {total_sessions} session(s); "
                    f"returned first {len(sliced)} (limit={effective_limit}). Do not retry the same wide date: "
                    "filter by source/role/stream, use sb_trace(mode='daily') for a digest, use sb_recall for "
                    "topic search, or inspect session_summary and call sb_trace(mode='session', session_id=...)."
                )
            hits_n = len(sliced)

        elif norm_mode == "daily":
            day = validate_iso_date(date, "date") or dt.date.today().isoformat()
            effective_limit = (
                min(limit, MAX_DATE_TRACE_LIMIT) if limit is not None else DEFAULT_DATE_TRACE_LIMIT
            )
            sid_filter = (session_id or "").strip() or None
            src_filter = (source or "").strip() or None
            str_filter = (stream or "").strip() or None
            is_filtered = bool(sid_filter or src_filter or str_filter or roles_set)

            suppressed = load_suppressed_entries(root)
            current_supp_hash = suppressed_state_hash(root, suppressed)

            mdir = memory_dir(root, vault) if vault is not None else QR.load_paths(root)["memory"]
            raw_hits: list[QR.MemoryHit] = []
            for md in QR.iter_memory_files(
                mdir, stream=str_filter, repo_root=root, date_from=day, date_to=day
            ):
                raw_hits.extend(QR._parse_file(md, mdir, suppressed=suppressed))
            raw_hits.sort(key=QR._hit_sort_key)
            day_hits = QR.filter_roles(
                [
                    h
                    for h in raw_hits
                    if h.date == day
                    and (not src_filter or h.source == src_filter)
                    and (not sid_filter or h.session == sid_filter)
                ],
                roles_set,
            )

            raw_digest: str | None = None
            digest_rel_path: str | None = None
            fallback_reason: str | None = None
            corrupt_digest = False

            if is_filtered:
                fallback_reason = "filtered_daily_query"
            else:
                vault_base = vault.resolve() if vault is not None else QR.load_paths(root)["vault"].resolve()
                from lever_secondbrain.views import builder as VB

                vdir = VB.views_dir(root, vault)
                ddir = VB.daily_dir(vdir, repo_root=root)
                digest_file = ddir / f"{day}.md"

                if (
                    digest_file.is_file()
                    and not digest_file.is_symlink()
                    and not ddir.is_symlink()
                    and not is_protected_path(vdir, vault_base)
                    and not is_protected_path(ddir, vault_base)
                    and not is_protected_path(digest_file, vault_base)
                ):
                    try:
                        resolved_ddir = ddir.resolve()
                        resolved_digest = digest_file.resolve()
                        resolved_digest.relative_to(resolved_ddir)
                        candidate_text = resolved_digest.read_text(encoding="utf-8")
                        if candidate_text and not has_stop_marker(candidate_text):
                            raw_digest = candidate_text
                            try:
                                digest_rel_path = resolved_digest.relative_to(vault_base).as_posix()
                            except ValueError:
                                digest_rel_path = resolved_digest.name
                    except UnicodeDecodeError:
                        raw_digest = None
                        corrupt_digest = True
                    except (OSError, ValueError):
                        raw_digest = None

                if corrupt_digest:
                    fallback_reason = "corrupt_daily_digest"
                elif raw_digest is None:
                    fallback_reason = "daily_digest_missing"
                else:
                    digest_supp_hash = _parse_digest_suppressed_hash(raw_digest)
                    if (digest_supp_hash or None) != current_supp_hash:
                        raw_digest = None
                        fallback_reason = "suppressed_entries_active"

            if raw_digest is None:
                total_matched = len(day_hits)
                truncated = total_matched > effective_limit
                sliced = day_hits[:effective_limit] if truncated else day_hits
                session_summary, total_sessions = _summarize_sessions(day_hits)
                payload = {
                    "mode": "daily",
                    "date": day,
                    "status": "live_fallback",
                    "fallback": fallback_reason or "daily_digest_missing",
                    "digest": None,
                    "digest_path": None,
                    "cutoff": None,
                    "include_delta": include_delta,
                    "count": len(sliced),
                    "total_matched": total_matched,
                    "limit": effective_limit,
                    "truncated": truncated,
                    "total_sessions": total_sessions,
                    "session_summary": session_summary,
                    "entries": [dataclasses.asdict(h) for h in sliced],
                }
                if truncated:
                    if fallback_reason == "filtered_daily_query":
                        reason_label = f"Daily digest bypassed for filtered query on {day}"
                    elif fallback_reason == "corrupt_daily_digest":
                        reason_label = f"Daily digest for {day} is not valid UTF-8"
                    elif fallback_reason == "suppressed_entries_active":
                        reason_label = "Daily digest invalidated by active logical suppressions"
                    else:
                        reason_label = f"Daily digest is absent for {day}"
                    payload["hint"] = (
                        f"{reason_label}; live fallback matched {total_matched} entries "
                        f"across {total_sessions} session(s) and returned first {len(sliced)} "
                        f"(limit={effective_limit}). Inspect session_summary and call "
                        "sb_trace(mode='session', session_id=...) or filter by source/role/stream."
                    )
                hits_n = len(sliced)
            else:
                cutoff_display, cutoff_date, cutoff_hhmm = _parse_daily_cutoff(raw_digest, day)
                redacted_digest = redact(raw_digest, root)
                if cutoff_hhmm is None:
                    delta_hits = list(day_hits)
                else:
                    delta_hits = [
                        h for h in day_hits if _is_after_cutoff(h, cutoff_date or day, cutoff_hhmm)
                    ]

                is_complete = (
                    cutoff_hhmm is not None
                    and cutoff_hhmm >= "23:55"
                    and len(delta_hits) == 0
                )
                if is_complete:
                    payload = {
                        "mode": "daily",
                        "date": day,
                        "status": "complete",
                        "digest": redacted_digest,
                        "digest_path": digest_rel_path,
                        "cutoff": cutoff_display,
                        "include_delta": include_delta,
                        "count": 0,
                        "delta_entries": [],
                        "delta_count": 0,
                        "delta_session_summary": [],
                        "truncated": False,
                    }
                    hits_n = 1
                else:
                    delta_session_summary, total_delta_sessions = _summarize_sessions(delta_hits)
                    total_delta = len(delta_hits)
                    if include_delta:
                        truncated = total_delta > effective_limit
                        sliced_delta = delta_hits[:effective_limit] if truncated else delta_hits
                        delta_entries = [dataclasses.asdict(h) for h in sliced_delta]
                    else:
                        truncated = False
                        delta_entries = []
                    payload = {
                        "mode": "daily",
                        "date": day,
                        "status": "partial_with_delta",
                        "digest": redacted_digest,
                        "digest_path": digest_rel_path,
                        "cutoff": cutoff_display,
                        "delta_scope": "delta_from_start_of_day" if cutoff_hhmm is None else "after_cutoff",
                        "include_delta": include_delta,
                        "count": len(delta_entries),
                        "delta_entries": delta_entries,
                        "delta_count": total_delta,
                        "delta_total_sessions": total_delta_sessions,
                        "delta_session_summary": delta_session_summary,
                        "limit": effective_limit,
                        "truncated": truncated,
                    }
                    if truncated:
                        payload["hint"] = (
                            f"Matched {total_delta} post-cutoff entries on {day} across "
                            f"{total_delta_sessions} session(s); returned first {len(delta_entries)} "
                            f"(limit={effective_limit}). Inspect delta_session_summary and call "
                            "sb_trace(mode='session', session_id=...) or filter by source/role/stream."
                        )
                    hits_n = len(delta_entries) if include_delta else 1

        elif norm_mode == "get":
            coord = (coordinate or "").strip()
            if not coord:
                raise ValueError("coordinate is required for trace mode='get'")
            hit = _get_vault_coordinate(root, vault, coord)
            payload = {
                "mode": "get",
                "coordinate": coord,
                "found": hit is not None,
                "count": 1 if hit is not None else 0,
                "entry": dataclasses.asdict(hit) if hit is not None else None,
            }
            hits_n = 1 if hit is not None else 0

        else:  # timeline
            dom_list: list[str] | None
            if domain is None:
                dom_list = None
            elif isinstance(domain, str):
                dom_list = [domain] if domain.strip() else None
            else:
                dom_list = [str(d) for d in domain if str(d).strip()] or None
            tl_rep = TL.query_timeline(
                repo_root=root,
                vault=vault,
                date_from=date_from or start,
                date_to=date_to or end,
                year=year,
                domains=dom_list,
                level=level,
                with_metrics=with_metrics,
            )
            payload = {
                "mode": "timeline",
                **tl_rep,
            }
            if limit is not None and isinstance(payload.get("events"), list):
                events = payload["events"]
                total_matched = len(events)
                truncated = total_matched > limit
                if truncated:
                    payload["events"] = events[:limit]
                    payload["count"] = len(payload["events"])
                payload["total_matched"] = total_matched
                payload["limit"] = limit
                payload["truncated"] = truncated
            hits_n = int(payload.get("count") or 0)
    except (ValueError, TL.TimelineError) as exc:
        if record_audit:
            AUDIT.record_access(
                root,
                module="recall",
                cmd="trace",
                mode=norm_mode,
                fallback=exc.__class__.__name__,
                hits=0,
                ok=False,
                duration_ms=_duration_ms(t0),
            )
        raise UI.UpperIndexError(str(exc)) from exc

    if record_audit:
        AUDIT.record_access(
            root,
            module="recall",
            cmd="trace",
            mode=norm_mode,
            fallback="truncated" if payload.get("truncated") else payload.get("fallback"),
            hits=hits_n,
            ok=True,
            duration_ms=_duration_ms(t0),
        )
    return payload


def manifest(
    repo_root: Path | None = None,
    vault: Path | None = None,
    *,
    record_audit: bool = True,
) -> dict[str, Any]:
    """Return dynamic capability manifest and record privacy-safe audit metadata."""
    t0 = time.perf_counter()
    root = repo_root_of(repo_root)
    rep = M.build_manifest(root, vault)
    if record_audit:
        AUDIT.record_access(
            root,
            module="recall",
            cmd="manifest",
            mode="readonly",
            hits=len(rep.get("streams", {}).get("active") or []),
            ok=True,
            duration_ms=_duration_ms(t0),
        )
    return rep


def index(
    repo_root: Path | None = None,
    vault: Path | None = None,
    *,
    reset: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build or refresh `.runtime/state/upper_fts.sqlite`."""
    return UI.index_upper(repo_root=repo_root, vault=vault, reset=reset, dry_run=dry_run)
