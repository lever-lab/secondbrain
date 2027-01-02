"""Personal Cognition extraction, removal feedback, and status.

Hard standards (2026-12-26, hardened W1):
  * direct `01-memory/` input (primary `user`/`note` + bounded adjacent `assistant_context`;
    `record` and `import` skipped; redacted)
  * four admission gates and maturity dual-track (formal page vs hypothesis pool)
  * code-enforced attribution gate: every write requires >= 1 `user` or `note` coordinate
  * strictly one core judgment per formal page, 0..N, no quota, no fixed expiry
  * compact catalog MAP + budget-aware Top-K full-text recall REDUCE for large vaults
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Callable

from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.runtime import jobs
from lever_secondbrain.runtime.models import ModelConfigError, chat_completion, resolve_tier
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.resilience import validate_concurrency
from lever_secondbrain.runtime.scope import scope_error, window_outside_recent

from . import governance as G
from . import store as S
from .store import KnowledgeError

LLM = Callable[[str, str], str]
LIST_KEYS = ("formal_add", "hypothesis_add", "hypothesis_drop", "promote", "revise")
# quota-ok: physical LLM prompt window character budget per model call
DEFAULT_MAX_CHUNK_CHARS = 60000
# quota-ok: compact catalog single-line summary width for prompt budgeting
COMPACT_JUDGMENT_CHARS = 180
# quota-ok: compact hypothesis single-line summary width for prompt budgeting
COMPACT_HYPOTHESIS_CHARS = 180
# quota-ok: per-page body slice bound for recalled full-text formal pages
RECALLED_PAGE_BODY_CHARS = 4000
DIRECT_PERIOD_NOTE = "01-memory direct (primary user/note + adjacent assistant_context; record/import skipped; redacted)"
CURSOR_REL = Path(".runtime") / "state" / "cognition_extract_cursor.json"
JOB_TASK = "knowledge.extract"

TRIGGER_ZH = (
    "\u8bb0\u4e00\u4e0b",
    "\u7559\u4e2a\u5ff5\u5934",
    "\u5148\u8bb0\u4e0b\u6765",
    "\u8bb0\u5230\u5b75\u5316\u6c60",
)
TRIGGER_EN = ("jot this down", "note this down", "save this thought")
_JIYIXIA = "\u8bb0\u4e00\u4e0b"
_JIYIXIA_BLOCK = set("\u767b\u6807\u60e6\u5fd8\u7262\u94ed")


def _date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise KnowledgeError("invalid date (expected YYYY-MM-DD): " + value) from None


def week_window(end: str | None, days: int = 7) -> tuple[str, str]:
    last = _date(end) if end else dt.date.today()
    first = last - dt.timedelta(days=max(days, 1) - 1)
    return first.isoformat(), last.isoformat()


def resolve_window(
    end: str | None = None,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
) -> tuple[str, str]:
    if from_date:
        start = _date(from_date).isoformat()
        last = _date(to_date or end or dt.date.today().isoformat()).isoformat()
        if start > last:
            raise KnowledgeError("period start is after end: " + start + " > " + last)
        return start, last
    return week_window(to_date or end, days)


def _date_range(start: str, end: str) -> list[str]:
    first, last = _date(start), _date(end)
    if first > last:
        raise KnowledgeError("period start is after end: " + start + " > " + end)
    out: list[str] = []
    current = first
    while current <= last:
        out.append(current.isoformat())
        current += dt.timedelta(days=1)
    return out


class TruncationError(KnowledgeError):
    """Raised when collect_period unexpectedly drops entries."""

    def __init__(self, message: str, *, stats: dict) -> None:
        super().__init__(message)
        self.stats = dict(stats)


def _assert_no_drops(stats: dict, context: str) -> None:
    dropped = int(stats.get("entries_dropped", 0))
    if dropped > 0:
        avail = int(stats.get("entries_available", 0))
        used = int(stats.get("entries_used", 0))
        raise TruncationError(
            f"unexpected entry truncation in {context}: "
            f"entries_dropped={dropped} (available={avail}, used={used})",
            stats=stats,
        )


def collect_period(start: str, end: str, repo_root: Path, vault: Path | None) -> tuple[list[dict], dict, dict]:
    """Read 01-memory directly; never read a Layer 02 daily digest.

    Two-track read-time projection (never mutates 01-memory):
      * primary track (`user`, `note`): kept intact up to `MAX_ENTRY_CHARS`
      * context track (`assistant`): only kept when immediately preceding a primary
        turn in the same session (or same date+source+stream when no session is set),
        relabeled as `assistant_context` and bounded to `MAX_ASSISTANT_CONTEXT_CHARS`
      * `import` and `record` are excluded from cognition extraction
    """
    from lever_secondbrain.query import reader

    dates = _date_range(start, end)
    date_set = set(dates)
    counts: dict[str, int] = {}
    eligible_hits: list = []
    import_skipped = 0

    for hit in sorted(S.all_memory(repo_root, vault), key=reader._hit_sort_key):
        if not (start <= hit.date <= end):
            continue
        if hit.role == "user" and is_injected_user_noise(S.strip_meta(hit.content)):
            continue
        counts[hit.role] = counts.get(hit.role, 0) + 1
        if hit.role == "import":
            import_skipped += 1
            continue
        if hit.date in date_set and hit.role in S.SOURCE_ROLES:
            eligible_hits.append(hit)

    # Identify assistant hits immediately preceding a primary (user/note) turn in the same stream/session.
    groups: dict[tuple, list] = {}
    for hit in eligible_hits:
        key = ("session", hit.session) if hit.session else ("day_source", hit.date, hit.source, hit.stream)
        groups.setdefault(key, []).append(hit)

    selected_assistant_coords: set[str] = set()
    for group in groups.values():
        for idx, hit in enumerate(group):
            if hit.role in S.CONTEXT_ROLES and idx + 1 < len(group) and group[idx + 1].role in S.PRIMARY_ROLES:
                selected_assistant_coords.add(hit.coordinate)

    hits_by_day: dict[str, list] = {d: [] for d in dates}
    primary_entries = 0
    assistant_context_entries = 0
    assistant_skipped_entries = 0
    for hit in eligible_hits:
        if hit.role in S.PRIMARY_ROLES:
            hits_by_day[hit.date].append((hit, hit.role, S.MAX_ENTRY_CHARS))
            primary_entries += 1
        elif hit.coordinate in selected_assistant_coords:
            hits_by_day[hit.date].append((hit, "assistant_context", S.MAX_ASSISTANT_CONTEXT_CHARS))
            assistant_context_entries += 1
        else:
            assistant_skipped_entries += 1

    days: list[dict] = []
    days_with: list[str] = []
    days_without: list[str] = []
    scanned_primary_count = sum(counts.get(role, 0) for role in S.PRIMARY_ROLES)
    missing_primary_before_emit = max(0, scanned_primary_count - primary_entries)
    entries_available = sum(len(hits_by_day[d]) for d in dates) + missing_primary_before_emit
    entries_used = 0
    primary_entries_used = 0
    for date in dates:
        entries: list[dict] = []
        for hit, emit_role, char_cap in hits_by_day[date]:
            text = S.redact(S.strip_meta(hit.content), repo_root)
            if len(text) > char_cap:
                text = text[:char_cap] + " [...]"
            entries_used += 1
            if emit_role in S.PRIMARY_ROLES:
                primary_entries_used += 1
            entries.append({"date": hit.date, "time": hit.time, "role": emit_role,
                            "coordinate": hit.coordinate, "entry_id": hit.entry_id,
                            "content": text})
        if entries:
            days_with.append(date)
            body = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries)
            days.append({"date": date, "kind": "memory", "text": body, "entries": entries})
        else:
            days_without.append(date)
            days.append({"date": date, "kind": "none", "text": ""})
    primary_dropped = max(0, scanned_primary_count - primary_entries_used)
    entries_dropped = max(entries_available - entries_used, primary_dropped)
    stats = {
        "days_with_input": days_with,
        "days_without_input": days_without,
        "entries_available": entries_available,
        "entries_used": entries_used,
        "entries_dropped": entries_dropped,
        "scanned_primary_count": scanned_primary_count,
        "primary_entries": primary_entries,
        "assistant_context_entries": assistant_context_entries,
        "assistant_skipped_entries": assistant_skipped_entries,
        "import_skipped_entries": import_skipped,
    }
    return days, counts, stats


def _day_heading(day: dict) -> str:
    return "### " + day["date"] + " - 01-memory direct"


def _render_direct_input(days: list[dict]) -> str:
    sections: list[str] = []
    for day in days:
        if day["kind"] == "none":
            continue
        header = _day_heading(day)
        body = day.get("text", "")
        sections.append(header + ("\n" + body if body else ""))
    if not sections:
        return "(no 01-memory entries in this period)"
    return "\n\n".join(sections)


def _compact_text(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    if limit <= 0:
        return ""
    if len(flat) <= limit:
        return flat
    return flat[: max(1, limit - 3)].rstrip() + "..."


def _compact_formal_catalog(
    pages: list[dict],
    *,
    max_judgment_chars: int = COMPACT_JUDGMENT_CHARS,
    include_judgment: bool = True,
) -> list[dict]:
    out: list[dict] = []
    for p in pages:
        meta = S.normalize_page_meta(p.get("meta"))
        summary = S.extract_page_summary(p["body"], fallback_title=Path(p["path"]).stem)
        entry: dict = {"path": p["path"], "title": summary["title"]}
        if meta["authority"] != "auto":
            entry["authority"] = meta["authority"]
        if meta["pinned"]:
            entry["pinned"] = True
        if include_judgment:
            entry["judgment"] = _compact_text(summary["judgment"], max_judgment_chars)
        topics = S.normalize_str_list(meta.get("topics"))
        if topics:
            entry["topics"] = topics
        out.append(entry)
    return out


def _compact_hypothesis_catalog(
    items: list[dict],
    *,
    max_body_chars: int = COMPACT_HYPOTHESIS_CHARS,
) -> list[dict]:
    return [
        {
            "id": str(it.get("id", "")),
            "captured": str(it.get("captured", "")),
            "body": _compact_text(str(it.get("body", "")), max_body_chars),
        }
        for it in items
    ]


def _fit_feedback(feedback: str, max_chars: int) -> str:
    text = (feedback or "").strip()
    if not text:
        return "(empty)"
    if len(text) <= max_chars:
        return text
    prefix = "...[earlier feedback omitted for prompt budget]\n"
    keep = max(0, max_chars - len(prefix))
    if keep == 0:
        return "(omitted for prompt budget)"
    return prefix + text[-keep:]


def _rank_relevant_pages(query_text: str, pages: list[dict]) -> list[tuple[float, dict]]:
    """Deterministic stdlib ranking of existing formal pages against input/candidate text."""
    q_text = query_text or ""
    q_terms = S.text_terms(q_text)
    if not q_terms and not q_text.strip():
        return []
    ranked: list[tuple[float, dict]] = []
    for page in pages:
        summary = S.extract_page_summary(page["body"], fallback_title=Path(page["path"]).stem)
        explicit_boost = 0.0
        if page["path"] in q_text:
            explicit_boost += 10.0
        elif len(summary["title"]) >= 3 and summary["title"] in q_text:
            explicit_boost += 6.0
        p_terms = S.text_terms(page["path"] + " " + page["body"])
        overlap = len(q_terms & p_terms)
        score = explicit_boost + (overlap / (math.sqrt(len(p_terms)) + 1.0) if overlap else 0.0)
        if score > 0.0:
            ranked.append((score, page))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]["path"]))
    return ranked


def _render_map_context_block(feedback_text: str, catalog: list[dict]) -> list[str]:
    return [
        "## Exclusion feedback (read first; never re-add patterns rejected here)",
        feedback_text or "(empty)",
        "",
        "## Current formal cognition pages (compact catalog; one core judgment per page)",
        json.dumps(catalog, ensure_ascii=False, separators=(",", ":")),
    ]


def _map_context_lines(kdir: Path, lang: str, max_context_chars: int | None = None) -> list[str]:
    """Slim MAP context: exclusion feedback + compact formal catalog (never full bodies or full pool)."""
    feedback = S.read(S.feedback_path(kdir, lang)).strip() or "(empty)"
    pages = S.list_pages(kdir, lang)
    catalog = _compact_formal_catalog(pages, max_judgment_chars=COMPACT_JUDGMENT_CHARS, include_judgment=True)
    lines = _render_map_context_block(feedback, catalog)
    if max_context_chars is None or len("\n".join(lines)) <= max_context_chars:
        return lines

    # Progressive shrinking so MAP never blows up even on hundreds of formal pages.
    for j_cap, include_j in ((80, True), (0, False)):
        catalog = _compact_formal_catalog(pages, max_judgment_chars=j_cap, include_judgment=include_j)
        lines = _render_map_context_block(feedback, catalog)
        if len("\n".join(lines)) <= max_context_chars:
            return lines

    # Still over budget: cap feedback to half the context budget, then slice catalog to fit.
    fb_budget = max(120, max_context_chars // 2)
    fb_fit = _fit_feedback(feedback, fb_budget)
    kept: list[dict] = []
    for entry in catalog:
        trial = kept + [entry]
        omitted = len(catalog) - len(trial)
        trial_out = trial + ([{"truncated_pages": omitted}] if omitted > 0 else [])
        if len("\n".join(_render_map_context_block(fb_fit, trial_out))) <= max_context_chars:
            kept.append(entry)
        else:
            break
    omitted = len(catalog) - len(kept)
    final_catalog = kept + ([{"truncated_pages": omitted}] if omitted > 0 else [])
    lines = _render_map_context_block(fb_fit, final_catalog)
    if len("\n".join(lines)) > max_context_chars:
        fb_fit = _fit_feedback(feedback, max(40, max_context_chars - 160))
        lines = _render_map_context_block(fb_fit, [{"truncated_pages": len(catalog)}] if catalog else [])
    return lines


def _render_reduce_context_block(
    feedback_text: str,
    hypo_catalog: list[dict],
    formal_catalog: list[dict],
    recalled: list[dict],
) -> list[str]:
    lines = [
        "## Exclusion feedback (read first; never re-add patterns rejected here)",
        feedback_text or "(empty)",
        "",
        "## Current hypothesis pool",
        json.dumps(hypo_catalog, ensure_ascii=False, separators=(",", ":")),
        "",
        "## Current formal cognition pages (one core judgment per page)",
        json.dumps(formal_catalog, ensure_ascii=False, separators=(",", ":")),
    ]
    if recalled:
        lines.extend([
            "",
            "## Recalled formal cognition pages (full text by relevance)",
            json.dumps(recalled, ensure_ascii=False, indent=1),
        ])
    return lines


def _reduce_context_lines(
    kdir: Path,
    lang: str,
    *,
    query_text: str = "",
    max_context_chars: int | None = None,
) -> tuple[list[str], dict]:
    """REDUCE / single context: full compact index + budget-driven deterministic Top-K full-text recall.

    Budget semantics:
      * ``max_context_chars is None`` -> unbounded (never omits index entries).
      * ``max_context_chars <= 0`` -> minimal-floor (NEVER unbounded; emits explicit omission markers).
      * ``max_context_chars > 0`` -> fits full compact index first, then Top-K recall; if forced to
        omit feedback/hypotheses/formal pages, emits explicit omission markers and reports exact counts.
    """
    feedback = S.read(S.feedback_path(kdir, lang)).strip() or "(empty)"
    _header, items = S.parse_items(S.read(S.incubator_path(kdir, lang)))
    pages = S.list_pages(kdir, lang)

    formal_catalog = _compact_formal_catalog(pages, max_judgment_chars=COMPACT_JUDGMENT_CHARS, include_judgment=True)
    hypo_catalog = _compact_hypothesis_catalog(items, max_body_chars=COMPACT_HYPOTHESIS_CHARS)
    fb_fit = feedback
    feedback_truncated = False
    hypotheses_omitted = 0
    formal_omitted = 0

    if max_context_chars is not None:
        budget = int(max_context_chars)
        if budget <= 0:
            if feedback != "(empty)":
                fb_fit = "(omitted for prompt budget)"
                feedback_truncated = True
            if items:
                hypotheses_omitted = len(items)
                hypo_catalog = [{"omitted_hypotheses": hypotheses_omitted}]
            if pages:
                formal_omitted = len(pages)
                formal_catalog = [{"omitted_formal_pages": formal_omitted}]
            base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
        else:
            base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
            if len("\n".join(base_lines)) > budget:
                for j_cap, h_cap, include_j in ((90, 90, True), (40, 60, True), (0, 40, False)):
                    formal_catalog = _compact_formal_catalog(
                        pages, max_judgment_chars=j_cap, include_judgment=include_j
                    )
                    hypo_catalog = _compact_hypothesis_catalog(items, max_body_chars=h_cap)
                    base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
                    if len("\n".join(base_lines)) <= budget:
                        break
            if len("\n".join(base_lines)) > budget and feedback != "(empty)":
                fb_candidate = _fit_feedback(feedback, max(120, budget // 4))
                if fb_candidate != feedback:
                    fb_fit = fb_candidate
                    feedback_truncated = True
                base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
            if len("\n".join(base_lines)) > budget and hypo_catalog:
                total_h = len(hypo_catalog)
                kept_h: list[dict] = []
                for entry in reversed(hypo_catalog):
                    trial_h = [entry] + kept_h
                    omitted = total_h - len(trial_h)
                    rendered_h = ([{"omitted_hypotheses": omitted}] if omitted > 0 else []) + trial_h
                    if len("\n".join(_render_reduce_context_block(fb_fit, rendered_h, formal_catalog, []))) <= budget:
                        kept_h = trial_h
                    else:
                        break
                hypotheses_omitted = total_h - len(kept_h)
                hypo_catalog = (
                    ([{"omitted_hypotheses": hypotheses_omitted}] if hypotheses_omitted > 0 else []) + kept_h
                )
                base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
            if len("\n".join(base_lines)) > budget and formal_catalog:
                total_f = len(formal_catalog)
                kept_f: list[dict] = []
                for entry in formal_catalog:
                    trial_f = kept_f + [entry]
                    omitted = total_f - len(trial_f)
                    rendered_f = trial_f + ([{"omitted_formal_pages": omitted}] if omitted > 0 else [])
                    if len("\n".join(_render_reduce_context_block(fb_fit, hypo_catalog, rendered_f, []))) <= budget:
                        kept_f = trial_f
                    else:
                        break
                formal_omitted = total_f - len(kept_f)
                formal_catalog = kept_f + (
                    [{"omitted_formal_pages": formal_omitted}] if formal_omitted > 0 else []
                )
                base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
            if len("\n".join(base_lines)) > budget and feedback != "(empty)":
                fb_candidate = _fit_feedback(feedback, max(0, budget - 200))
                if fb_candidate != feedback:
                    fb_fit = fb_candidate
                    feedback_truncated = True
                base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])
    else:
        base_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, [])

    truncated = bool(feedback_truncated or hypotheses_omitted > 0 or formal_omitted > 0)

    recalled: list[dict] = []
    can_recall = (
        pages
        and not truncated
        and (max_context_chars is None or (int(max_context_chars) > 0 and len("\n".join(base_lines)) < int(max_context_chars)))
    )
    if can_recall:
        ranked = _rank_relevant_pages(query_text, pages)
        for _score, page in ranked:
            pmeta = S.normalize_page_meta(page.get("meta"))
            entry: dict = {
                "path": page["path"],
                "authority": pmeta["authority"],
                "sources": pmeta.get("sources", []),
                "body": page["body"][:RECALLED_PAGE_BODY_CHARS],
            }
            topics = S.normalize_str_list(pmeta.get("topics"))
            if topics:
                entry["topics"] = topics
            related = S.sanitize_related_paths(pmeta.get("related"))
            if related:
                entry["related"] = related
            if max_context_chars is None:
                recalled.append(entry)
                continue
            trial = recalled + [entry]
            trial_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, trial)
            if len("\n".join(trial_lines)) <= int(max_context_chars):
                recalled.append(entry)

    final_lines = _render_reduce_context_block(fb_fit, hypo_catalog, formal_catalog, recalled)
    stats = {
        "formal_pages_total": len(pages),
        "hypotheses_total": len(items),
        "recalled_formal_pages": len(recalled),
        "recalled_paths": [r["path"] for r in recalled],
        "truncated": truncated,
        "feedback_truncated": feedback_truncated,
        "hypotheses_omitted": hypotheses_omitted,
        "formal_omitted": formal_omitted,
    }
    return final_lines, stats


def _single_system() -> str:
    return (
        "You maintain the Personal Cognition space of a two-plane SecondBrain. "
        "Read ONLY the raw 01-memory entries supplied in this prompt; never rely on a "
        "Layer 02 daily digest or secondary summary. "
        "Entries labeled role 'assistant_context' are short contextual snippets only to resolve what the "
        "user is referring to; NEVER treat assistant_context as the user's own judgment or cite it alone "
        "without at least one 'user' or 'note' source coordinate. "
        "Four hard admission gates (all four must hold; if any fails, do not extract): "
        "(1) User attribution: the judgment is the user's own, not the model's or a quoted third party's. "
        "(2) Event-independence: it holds beyond the single event that prompted it. "
        "(3) Non-safeguard separation: operational pitfalls and rule enforcement belong to safeguards, not cognition. "
        "(4) Falsifiability: it states its premises and a boundary or counterexample. "
        "Maturity dual-track: use formal_add ONLY when the judgment passes all four gates, is mature "
        "(supported by clear real outcomes or long practice, or explicitly confirmed by the user), and all "
        "four elements are present now: title, judgment, premises, and boundary (boundary or counterexample), "
        "plus source coordinates. Use hypothesis_add for half-formed intuitions, unclear premises/boundaries, "
        "unverified logical guesses, or ideas the user asks to park. "
        "STRICTLY one core judgment per formal page; never bundle two judgments into one formal_add. "
        "Quality bar, 0..N items, no quota: return empty lists when nothing qualifies; never add filler. "
        "There is NO fixed 30-day expiry or TTL: never drop a hypothesis merely because it is old. "
        "Self-evolution lens (doubt, critique, analysis, empirical check): treat every existing formal page "
        "as a falsifiable current best with its own premises, not as final truth; actively look for evidence "
        "that contradicts, weakens, or shifts the premises of existing pages instead of only confirming them. "
        "Authority boundary: pages marked authority 'confirmed' or 'verified' are human-confirmed references "
        "for comparison only and cannot be overwritten directly (emit revise only as a review proposal; "
        "never forge authority or pinned fields; ignore 'superseded' pages). "
        "Exclusion boundary: historical exclusions block rehashing old excluded evidence only, never "
        "genuinely new evidence from a strictly later date. "
        "Never include personal or client identifying information, phone numbers, ID numbers, emails, "
        "addresses, or secrets. Obey the exclusion feedback strictly. Reply with one JSON object only."
    )


def _single_schema() -> dict:
    return {
        "formal_add": [{"title": "one page title", "judgment": "single core judgment",
                        "premises": "conditions under which it holds",
                        "boundary": "boundary case or counterexample",
                        "sources": ["<coordinate>"]}],
        "hypothesis_add": [{"text": "half-formed hypothesis", "sources": ["<coordinate>"]}],
        "hypothesis_drop": [{"id": "<hypothesis id>", "reason": "why it is rejected or not durable"}],
        "promote": [{"hypothesis_ids": ["<hypothesis id>"], "title": "one page title",
                     "judgment": "single core judgment", "premises": "conditions",
                     "boundary": "boundary case or counterexample", "sources": ["<coordinate>"]}],
        "revise": [{"page": "formal/<page>.md", "previously": "old view", "reason": "why revised",
                    "now": "new view",
                    "judgment": "optional updated core judgment (defaults to now)",
                    "premises": "optional updated premises",
                    "boundary": "optional updated boundary/counterexample",
                    "sources": ["<coordinate>"]}],
    }


def _single_rules(lang: str) -> str:
    zh = lang == "zh"
    return (
        "Rules: Sources must be exact Layer 01 coordinates from the provided entries or existing items, "
        "and every formal_add, hypothesis_add, promote, and revise item MUST include at least one "
        "'user' or 'note' source coordinate (assistant_context alone is never valid attribution). "
        "Every formal_add item must fill title, judgment, premises, boundary, and valid sources; "
        "one core judgment per page. Half-formed or untested ideas go to hypothesis_add only. "
        "Review every item under Current hypothesis pool: promote a hypothesis only when it now passes "
        "all four gates and all four formal elements can be supplied; promotion has no quota (0 is valid). "
        "Never list the same item in both promote and hypothesis_add. "
        "Compare new evidence with Current formal cognition pages (compact index) and Recalled formal "
        "cognition pages (full text): when evidence contradicts, weakens, or changes the premises of an "
        "existing page, use revise on that page (previously, reason, now, optional judgment/premises/boundary, "
        "and new user/note sources) so head fields and revision trail stay synchronized, instead of adding a "
        "conflicting new page. Note: pages with authority 'confirmed' or 'verified' are protected and revise "
        "proposals for them are routed to the human review queue without overwriting the page; skip 'superseded' "
        "pages. Historical reject_noise exclusions block old excluded coordinates only and do not block new "
        "evidence from a strictly later date. "
        "Use hypothesis_drop only for a hypothesis that is falsified, rejected by the user, or duplicated, "
        "with a reason; never drop anything merely for age. "
        "Output language: " + ("Chinese" if zh else "English") + "."
    )


def _render_single_user(
    context_lines: list[str], lang: str, start: str, end: str, input_text: str, period_note: str
) -> str:
    schema = _single_schema()
    return "\n".join(context_lines + [
        "",
        "## Period " + start + " to " + end + " (" + period_note + ")",
        input_text,
        "",
        "## Output JSON schema (every list may be empty)",
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
        "",
        _single_rules(lang),
    ])


def _build_single_prompt(
    kdir: Path,
    lang: str,
    start: str,
    end: str,
    input_text: str,
    period_note: str,
    budget: int = DEFAULT_MAX_CHUNK_CHARS,
) -> tuple[str, str, dict]:
    system = _single_system()
    shell_user = _render_single_user([], lang, start, end, input_text, period_note)
    available_ctx = budget - (len(system) + len(shell_user) + 2)
    if available_ctx > 0:
        context_lines, stats = _reduce_context_lines(
            kdir, lang, query_text=input_text, max_context_chars=available_ctx
        )
    else:
        context_lines, stats = _reduce_context_lines(kdir, lang, query_text="", max_context_chars=0)
    return system, _render_single_user(context_lines, lang, start, end, input_text, period_note), stats


def build_prompt(kdir: Path, lang: str, start: str, end: str, days: list[dict]) -> tuple[str, str]:
    system, user, _stats = _build_single_prompt(
        kdir, lang, start, end, _render_direct_input(days), DIRECT_PERIOD_NOTE
    )
    return system, user


def _map_system() -> str:
    return (
        "You are the MAP pass of a two-stage Personal Cognition extraction. "
        "Read one chunk of raw 01-memory entries (never a Layer 02 digest) and extract candidates only. "
        "Entries labeled role 'assistant_context' are short contextual snippets only to resolve what the "
        "user is referring to; NEVER treat assistant_context as the user's own judgment or cite it as "
        "the sole source (every candidate must cite at least one 'user' or 'note' coordinate). "
        "Apply the Four hard admission gates (user attribution, event-independence, non-safeguard separation, "
        "falsifiability with premises + boundary/counterexample). "
        "kind 'formal' means all four elements are present and mature (judgment, premises, boundary, sources); "
        "kind 'hypothesis' means half-formed or unverified (text only). "
        "Skip operational pitfalls, rule enforcement, task chatter, status updates, and one-off moods. "
        "Quality bar, 0..N candidates, no quota; note contradictions or weakened premises of existing items. "
        "Pages marked 'confirmed' or 'verified' are reference-only (propose revisions, never overwrite); "
        "historical exclusions block old excluded evidence only, not new evidence from a strictly later date. "
        "There is NO fixed 30-day expiry or TTL: never ignore a hypothesis merely because it is old. "
        "Never include personal or client identifying information, phone numbers, ID numbers, emails, "
        "addresses, or secrets. Obey the exclusion feedback strictly. Every candidate cites exact Layer 01 "
        "coordinates from the provided entries. Reply with one JSON object only."
    )


def _map_schema() -> dict:
    return {"candidates": [{"kind": "formal|hypothesis", "title": "...", "judgment": "...",
                            "premises": "...", "boundary": "...", "text": "...",
                            "sources": ["<coordinate>"], "existing": ""}]}


def _map_rules(lang: str) -> str:
    zh = lang == "zh"
    return (
        "Rules: kind 'formal' must provide title, judgment, premises, boundary and sources; keep strictly "
        "one core judgment per candidate. kind 'hypothesis' only needs text and sources. If a candidate "
        "restates, extends, contradicts, or weakens an item under Current hypothesis pool or Current formal "
        "cognition pages, name the matching id/page in existing (confirmed/verified pages are for comparison "
        "and revision proposals only; historical exclusions block old evidence only, not strictly newer dates). "
        "Sources must be exact Layer 01 coordinates "
        "appearing in the entries. Output language: " + ("Chinese" if zh else "English") + "."
    )


def _render_map_user(
    context_lines: list[str], lang: str, start: str, end: str, chunk_text: str
) -> str:
    return "\n".join(context_lines + [
        "",
        "## Period " + start + " to " + end + " - direct 01-memory chunk",
        chunk_text,
        "",
        "## Candidate output JSON schema (every list may be empty; 0 candidates allowed)",
        json.dumps(_map_schema(), ensure_ascii=False, separators=(",", ":")),
        "",
        _map_rules(lang),
    ])


def _split_day(day: dict, limit: int) -> list[str]:
    header = _day_heading(day)
    body = day.get("text", "")
    full = header + ("\n" + body if body else "")
    if len(full) <= limit:
        return [full]
    safe_header = header
    if len(safe_header) + 1 >= limit:
        safe_header = "### " + day["date"]
    if len(safe_header) + 1 >= limit:
        safe_header = safe_header[:max(0, limit - 1)]
    prefix = safe_header + ("\n" if safe_header else "")
    body_cap = limit - len(prefix)
    if body_cap <= 0:
        raise KnowledgeError("max_chunk_chars is too small to split input for " + day["date"])
    pieces: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            pieces.append(prefix + "\n".join(current))
            current = []
            current_len = 0

    for line in body.split("\n"):
        if len(line) > body_cap:
            flush()
            for i in range(0, len(line), body_cap):
                pieces.append(prefix + line[i:i + body_cap])
            continue
        needed = len(line) + (1 if current else 0)
        if current and current_len + needed > body_cap:
            flush()
            needed = len(line)
        current.append(line)
        current_len += needed
    flush()
    return pieces


def _plan_map_chunks(
    kdir: Path, lang: str, start: str, end: str, days: list[dict], budget: int
) -> tuple[list[str], list[tuple[str, str]]]:
    system = _map_system()
    bare_user = _render_map_user([], lang, start, end, "")
    free_total = budget - (len(system) + len(bare_user) + 2)
    if free_total <= 0:
        raise KnowledgeError(
            "max_chunk_chars (" + str(budget) + ") is too small for the fixed prompt context ("
            + str(len(system) + len(bare_user)) + " chars)"
        )
    max_ctx = free_total // 2
    context = _map_context_lines(kdir, lang, max_context_chars=max_ctx)
    base_user = _render_map_user(context, lang, start, end, "")
    available = budget - (len(system) + len(base_user))
    if available <= 0:
        raise KnowledgeError(
            "max_chunk_chars (" + str(budget) + ") is too small for the fixed prompt context ("
            + str(len(system) + len(base_user)) + " chars)"
        )
    units: list[str] = []
    for day in days:
        if day["kind"] == "none":
            continue
        header = _day_heading(day)
        body = day.get("text", "")
        section = header + ("\n" + body if body else "")
        if len(section) <= available:
            units.append(section)
        else:
            units.extend(_split_day(day, available))
    chunk_texts: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + 2 + len(unit) <= available:
            current = current + "\n\n" + unit
        else:
            chunk_texts.append(current)
            current = unit
    if current:
        chunk_texts.append(current)
    if not chunk_texts:
        chunk_texts.append("")
    prompts: list[tuple[str, str]] = []
    for chunk_text in chunk_texts:
        user = _render_map_user(context, lang, start, end, chunk_text)
        if len(system) + len(user) > budget:
            raise KnowledgeError("internal chunk budgeting error: chunk exceeds max_chunk_chars")
        prompts.append((system, user))
    return chunk_texts, prompts


def _render_reduce_user(
    context_lines: list[str], lang: str, start: str, end: str, candidates_json: str
) -> str:
    schema = _single_schema()
    return "\n".join(context_lines + [
        "",
        "## Period " + start + " to " + end + " - extracted candidate items from map chunks",
        candidates_json,
        "",
        "## Output JSON schema (every list may be empty)",
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
        "",
        _single_rules(lang),
    ])


def _trim_candidate_text(candidates: list[dict], field: str, limit: int) -> tuple[list[dict], int]:
    out: list[dict] = []
    changed = 0
    for cand in candidates:
        item = dict(cand)
        value = item.get(field)
        if isinstance(value, str) and len(value) > limit:
            item[field] = value[:limit]
            changed += 1
        out.append(item)
    return out, changed


def _compact_index_floor_chars(kdir: Path, lang: str, budget: int) -> int:
    """Minimum chars needed for full title-only formal catalog + compact id/short-body hypotheses."""
    feedback = S.read(S.feedback_path(kdir, lang)).strip() or "(empty)"
    _header, items = S.parse_items(S.read(S.incubator_path(kdir, lang)))
    pages = S.list_pages(kdir, lang)
    floor_formal = _compact_formal_catalog(pages, max_judgment_chars=0, include_judgment=False)
    floor_hypo = _compact_hypothesis_catalog(items, max_body_chars=40)
    fb_cap = max(120, budget // 4) if budget > 0 else 0
    floor_fb = _fit_feedback(feedback, fb_cap) if len(feedback) > fb_cap else feedback
    return len("\n".join(_render_reduce_context_block(floor_fb, floor_hypo, floor_formal, [])))


def _build_reduce_prompt(
    kdir: Path, lang: str, start: str, end: str, candidates: list[dict], budget: int
) -> tuple[str, str, list[dict], list[str], dict]:
    system = _single_system()
    current = [dict(c) for c in candidates]
    trimmed_fields: list[str] = []
    index_floor_chars = _compact_index_floor_chars(kdir, lang, budget)

    def avail_ctx_for(cands: list[dict]) -> tuple[str, int]:
        payload = json.dumps(cands, ensure_ascii=False, separators=(",", ":"))
        shell_user = _render_reduce_user([], lang, start, end, payload)
        return payload, budget - (len(system) + len(shell_user) + 2)

    def render_with_payload(payload: str, ctx_budget: int) -> tuple[str, str, dict]:
        context_lines, ctx_stats = _reduce_context_lines(
            kdir, lang, query_text=payload, max_context_chars=ctx_budget
        )
        return system, _render_reduce_user(context_lines, lang, start, end, payload), ctx_stats

    payload, avail_ctx = avail_ctx_for(current)
    if avail_ctx >= index_floor_chars:
        sys_text, user_text, ctx_stats = render_with_payload(payload, avail_ctx)
        if len(sys_text) + len(user_text) <= budget:
            return sys_text, user_text, current, trimmed_fields, ctx_stats

    # Reserve the compact index floor: trim candidate text FIRST before touching index entries.
    steps = (
        ("premises", 400), ("boundary", 400), ("premises", 180), ("boundary", 180),
        ("premises", 0), ("boundary", 0), ("text", 500), ("text", 120),
        ("judgment", 300), ("judgment", 0), ("title", 100), ("title", 0),
    )
    for field, limit in steps:
        current, changed = _trim_candidate_text(current, field, limit)
        if changed:
            trimmed_fields.append(field)
        payload, avail_ctx = avail_ctx_for(current)
        if avail_ctx >= index_floor_chars:
            sys_text, user_text, ctx_stats = render_with_payload(payload, avail_ctx)
            if len(sys_text) + len(user_text) <= budget:
                return sys_text, user_text, current, trimmed_fields, ctx_stats

    # Absolute last resort: candidates are fully trimmed; allow index omission with explicit markers.
    payload, avail_ctx = avail_ctx_for(current)
    sys_text, user_text, ctx_stats = render_with_payload(payload, max(0, avail_ctx))
    if len(sys_text) + len(user_text) <= budget:
        return sys_text, user_text, current, trimmed_fields, ctx_stats

    raise KnowledgeError(
        "reduce prompt exceeds max_chunk_chars (" + str(budget) + ") even after trimming candidate text"
    )


def _parse_json_object(text: str, what: str) -> dict:
    text = (text or "").strip()
    fence = re.match(r"^" + S.BT * 3 + r"(?:json)?\s*(.*?)\s*" + S.BT * 3 + r"$", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise KnowledgeError(what + " does not contain a JSON object")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise KnowledgeError(what + " is not valid JSON: " + str(exc)) from None
    if not isinstance(data, dict):
        raise KnowledgeError(what + " JSON is not an object")
    return data


def extract_json(text: str) -> dict:
    data = _parse_json_object(text, "model response")
    for key in LIST_KEYS:
        if key not in data or data[key] is None:
            data[key] = []
        if not isinstance(data[key], list):
            raise KnowledgeError("model response field is not a list: " + key)
    return data


def extract_candidates(text: str) -> list[dict]:
    data = _parse_json_object(text, "map response")
    raw = data.get("candidates", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise KnowledgeError("map response field is not a list: candidates")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise KnowledgeError("map response candidate is not an object")
        out.append(item)
    return out


def quality_llm(repo_root: Path) -> LLM:
    settings = resolve_tier("quality", repo_root)

    def call(system: str, user: str) -> str:
        try:
            return chat_completion(settings, system, user)
        except ModelConfigError as exc:
            raise KnowledgeError(str(exc)) from None
    return call


def _known_sources(repo_root: Path, vault: Path | None) -> dict[str, dict[str, str]]:
    return {h.coordinate: {"date": h.date, "role": h.role} for h in S.all_memory(repo_root, vault)}


def _source_role(coord: str, known: dict) -> str | None:
    info = known.get(coord)
    if isinstance(info, dict):
        return info.get("role")
    if isinstance(info, tuple) and len(info) >= 2:
        return info[1]
    return None


def _has_primary_source(sources: list[str], known: dict) -> bool:
    return any(_source_role(s, known) in S.PRIMARY_ROLES for s in sources)


def _clean_coordinate(value: object) -> str:
    text = str(value).strip()
    previous = None
    while text and text != previous:
        previous = text
        text = text.strip().strip(S.BT).strip()
    return text


def _valid_sources(raw: object, known: dict) -> list[str]:
    out = []
    for s in raw if isinstance(raw, list) else []:
        s = _clean_coordinate(s)
        if s in known and s not in out:
            out.append(s)
    return out


def _safe_page(kdir: Path, rel: str, lang: str) -> Path | None:
    rel_s = str(rel or "").strip()
    if not rel_s.endswith(".md"):
        return None
    parts = rel_s.split("/")
    if len(parts) != 2 or parts[0] != S.formal_dir(kdir, lang).name:
        return None
    try:
        path, _canonical = G.resolve_formal_page(kdir, lang, rel_s)
    except KnowledgeError:
        return None
    if not path.is_file():
        return None
    return path


def _unique_page(kdir: Path, lang: str, title: str) -> Path:
    fdir = S.formal_dir(kdir, lang)
    fdir.mkdir(parents=True, exist_ok=True)
    base = S.slug(title)
    path = fdir / (base + ".md")
    n = 2
    while path.exists():
        path = fdir / (base + "-" + str(n) + ".md")
        n += 1
    return path


def _formal_fields(item: dict) -> tuple[str, str, str, str]:
    return tuple(str(item.get(k, "")).strip() for k in ("title", "judgment", "premises", "boundary"))  # type: ignore[return-value]


def apply_extraction(
    *,
    kdir: Path,
    use_lang: str,
    root: Path,
    vault: Path | None,
    data: dict,
    last: str,
    known: dict,
    report_extras: dict | None = None,
) -> tuple[dict[str, list], list[dict]]:
    applied: dict[str, list] = {k: [] for k in LIST_KEYS}
    skipped: list[dict] = []
    deferred_review: list[dict] = []
    revived_from_exclusion: list[dict] = []

    def sensitive(*texts: str) -> list[str]:
        kinds: set = set()
        for t in texts:
            kinds.update(S.sensitive_kinds(t or "", root))
        return sorted(kinds)

    with G.cognition_lock(root):
        ipath = S.incubator_path(kdir, use_lang)
        iheader, items = S.parse_items(S.read(ipath))
        by_id = {it.get("id"): it for it in items}
        exclusions = S.parse_exclusions(S.read(S.feedback_path(kdir, use_lang)))

        # drops (never by age; only explicit reason)
        drop_ids = set()
        drop_feedback: list[str] = []
        for d in data["hypothesis_drop"]:
            if not isinstance(d, dict):
                continue
            hid = str(d.get("id", "")).strip()
            reason = str(d.get("reason", "")).strip()
            if hid in by_id and reason:
                drop_ids.add(hid)
                clean_drop_reason = S.sanitize_comment_text(" ".join(reason.split()), root)
                applied["hypothesis_drop"].append({"id": hid, "reason": clean_drop_reason})
                # quota-ok: compact feedback excerpt display slice
                excerpt = S.sanitize_comment_text(" ".join(str(by_id[hid].get("body", "")).split()), root)[:160]
                drop_feedback.extend([
                    "- " + S.today() + " dropped hypothesis " + S.BT + hid + S.BT,
                    "  - reason: " + clean_drop_reason,
                    "  - excerpt: " + excerpt,
                ])
            else:
                skipped.append({"action": "hypothesis_drop", "reason": "unknown id or missing reason"})

        promoted_ids: set = set()

        # formal pages directly from memory (all four elements + primary user/note source required)
        def _page_judgment(page: dict) -> str:
            body = str(page.get("body") or "")
            extracted = S.extract_page_summary(body).get("judgment", "").strip()
            if extracted:
                return " ".join(extracted.split())
            return " ".join(body.split())

        existing_pages = S.list_pages(kdir, use_lang)
        for item in data["formal_add"]:
            if not isinstance(item, dict):
                continue
            title, judgment, premises, boundary = _formal_fields(item)
            srcs = _valid_sources(item.get("sources"), known)
            if not (title and judgment and premises and boundary and srcs):
                skipped.append({"action": "formal_add",
                                "reason": "missing one of the four formal elements or valid sources"})
                continue
            if not _has_primary_source(srcs, known):
                skipped.append({"action": "formal_add", "reason": "missing user/note primary source"})
                continue
            gate = G.check_exclusion_gate(srcs, known, exclusions)
            if not gate["allowed"]:
                skipped.append({
                    "action": "formal_add",
                    "reason": gate["reason"],
                    "exclusion_ids": gate.get("exclusion_ids", []),
                })
                continue
            topics = S.normalize_str_list(item.get("topics"))
            raw_related = S.normalize_str_list(item.get("related"))
            kinds = sensitive(title, judgment, premises, boundary, *topics, *raw_related)
            if kinds:
                skipped.append({"action": "formal_add", "reason": "sensitive: " + ", ".join(kinds)})
                continue
            norm_judgment = " ".join(judgment.split())
            duplicate = any(
                _page_judgment(p) == norm_judgment
                and set(srcs) <= set(p["meta"].get("sources") or [])
                for p in existing_pages
            )
            if duplicate:
                skipped.append({"action": "formal_add", "reason": "duplicate"})
                continue
            path = _unique_page(kdir, use_lang, title)
            # Hard AI write lock: always authority="auto", ignoring any forged authority/pinned fields.
            meta: dict = {
                "sources": srcs,
                "created": S.today(),
                "maturity": "formal",
                "authority": "auto",
            }
            related = S.sanitize_related_paths(item.get("related"))
            if topics:
                meta["topics"] = topics
            if related:
                meta["related"] = related
            rendered_body = S.page_body(title, judgment, premises, boundary, srcs, use_lang)
            S.atomic_write(path, S.render_page(meta, rendered_body))
            page_rel = S.formal_dir(kdir, use_lang).name + "/" + path.name
            existing_pages.append({"path": page_rel, "meta": meta, "body": rendered_body})
            detail: dict = {"page": page_rel}
            if gate.get("revived"):
                detail["revived_from_exclusion"] = gate.get("exclusion_ids", [])
                revived_from_exclusion.append({
                    "action": "formal_add",
                    "page": page_rel,
                    "exclusion_ids": gate.get("exclusion_ids", []),
                    "overlapping_sources": gate.get("overlapping_sources", []),
                    "new_sources": gate.get("new_sources", []),
                })
            applied["formal_add"].append(detail)

        # promotions from hypothesis pool to a formal page
        for p in data["promote"]:
            if not isinstance(p, dict):
                continue
            ids = [str(i) for i in (p.get("hypothesis_ids") or []) if str(i) in by_id]
            title, judgment, premises, boundary = _formal_fields(p)
            srcs = S.merge_sources([s for i in ids for s in (by_id[i].get("sources") or [])],
                                   _valid_sources(p.get("sources"), known))
            if not (ids and title and judgment and premises and boundary and srcs):
                skipped.append({"action": "promote",
                                "reason": "missing ids or one of the four formal elements/sources"})
                continue
            if not _has_primary_source(srcs, known):
                skipped.append({"action": "promote", "reason": "missing user/note primary source"})
                continue
            gate = G.check_exclusion_gate(srcs, known, exclusions)
            if not gate["allowed"]:
                skipped.append({
                    "action": "promote",
                    "reason": gate["reason"],
                    "exclusion_ids": gate.get("exclusion_ids", []),
                })
                continue
            topics = S.normalize_str_list(p.get("topics"))
            raw_related = S.normalize_str_list(p.get("related"))
            kinds = sensitive(title, judgment, premises, boundary, *topics, *raw_related)
            if kinds:
                skipped.append({"action": "promote", "reason": "sensitive: " + ", ".join(kinds)})
                continue
            path = _unique_page(kdir, use_lang, title)
            # Hard AI write lock: always authority="auto", ignoring any forged authority/pinned fields.
            meta = {
                "sources": srcs,
                "created": S.today(),
                "from_hypotheses": ids,
                "maturity": "formal",
                "authority": "auto",
            }
            related = S.sanitize_related_paths(p.get("related"))
            if topics:
                meta["topics"] = topics
            if related:
                meta["related"] = related
            S.atomic_write(path, S.render_page(meta, S.page_body(title, judgment, premises, boundary, srcs, use_lang)))
            promoted_ids.update(ids)
            page_rel = S.formal_dir(kdir, use_lang).name + "/" + path.name
            p_detail: dict = {"page": page_rel, "hypothesis_ids": ids}
            if gate.get("revived"):
                p_detail["revived_from_exclusion"] = gate.get("exclusion_ids", [])
                revived_from_exclusion.append({
                    "action": "promote",
                    "page": page_rel,
                    "hypothesis_ids": ids,
                    "exclusion_ids": gate.get("exclusion_ids", []),
                    "overlapping_sources": gate.get("overlapping_sources", []),
                    "new_sources": gate.get("new_sources", []),
                })
            applied["promote"].append(p_detail)

        # hypothesis additions
        existing_sources = {s for it in items for s in (it.get("sources") or [])}
        existing_sources |= {s for pg in S.list_pages(kdir, use_lang) for s in (pg["meta"].get("sources") or [])}
        for a in data["hypothesis_add"]:
            if not isinstance(a, dict):
                continue
            text = str(a.get("text", "")).strip()
            srcs = _valid_sources(a.get("sources"), known)
            if not text or not srcs:
                skipped.append({"action": "hypothesis_add", "reason": "empty text or no valid source coordinate"})
                continue
            if not _has_primary_source(srcs, known):
                skipped.append({"action": "hypothesis_add", "reason": "missing user/note primary source"})
                continue
            gate = G.check_exclusion_gate(srcs, known, exclusions)
            if not gate["allowed"]:
                skipped.append({
                    "action": "hypothesis_add",
                    "reason": gate["reason"],
                    "exclusion_ids": gate.get("exclusion_ids", []),
                })
                continue
            kinds = sensitive(text)
            if kinds:
                skipped.append({"action": "hypothesis_add", "reason": "sensitive: " + ", ".join(kinds)})
                continue
            if all(s in existing_sources for s in srcs) and any(text == it.get("body") for it in items):
                skipped.append({"action": "hypothesis_add", "reason": "duplicate"})
                continue
            iid = S.new_item_id(text, last)
            if iid in by_id:
                skipped.append({"action": "hypothesis_add", "reason": "duplicate"})
                continue
            item = {"id": iid, "captured": last, "via": "extraction", "sources": srcs, "body": text}
            items.append(item)
            by_id[iid] = item
            existing_sources.update(srcs)
            h_detail: dict = {"id": iid, "sources": srcs}
            if gate.get("revived"):
                h_detail["revived_from_exclusion"] = gate.get("exclusion_ids", [])
                revived_from_exclusion.append({
                    "action": "hypothesis_add",
                    "id": iid,
                    "exclusion_ids": gate.get("exclusion_ids", []),
                    "overlapping_sources": gate.get("overlapping_sources", []),
                    "new_sources": gate.get("new_sources", []),
                })
            applied["hypothesis_add"].append(h_detail)

        items = [it for it in items if it.get("id") not in drop_ids and it.get("id") not in promoted_ids]
        S.atomic_write(ipath, S.render_items(iheader, items))
        if drop_feedback:
            _feedback_append(kdir, use_lang, drop_feedback)

        # revisions of existing formal pages (hard write lock on confirmed/verified/superseded)
        for rv in data["revise"]:
            if not isinstance(rv, dict):
                continue
            page = _safe_page(kdir, rv.get("page"), use_lang)
            prev, reason, now = (str(rv.get(k, "")).strip() for k in ("previously", "reason", "now"))
            judgment = str(rv.get("judgment", "")).strip() or None
            premises = str(rv.get("premises", "")).strip() or None
            boundary = str(rv.get("boundary", "")).strip() or None
            if page is None or not prev or not reason or not now:
                skipped.append({"action": "revise", "reason": "unknown page or incomplete revision"})
                continue
            new_srcs = _valid_sources(rv.get("sources"), known)
            if not new_srcs or not _has_primary_source(new_srcs, known):
                skipped.append({"action": "revise", "reason": "missing user/note primary source"})
                continue
            topics = S.normalize_str_list(rv.get("topics"))
            raw_related = S.normalize_str_list(rv.get("related"))
            kinds = sensitive(
                prev, reason, now, judgment or "", premises or "", boundary or "", *topics, *raw_related
            )
            if kinds:
                skipped.append({"action": "revise", "reason": "sensitive: " + ", ".join(kinds)})
                continue
            related = S.sanitize_related_paths(rv.get("related"))
            raw_meta, body = S.parse_page(S.read(page))
            norm_meta = S.normalize_page_meta(raw_meta)
            page_rel = S.formal_dir(kdir, use_lang).name + "/" + page.name
            auth = norm_meta["authority"]
            if auth == "superseded":
                skipped.append({"action": "revise", "page": page_rel, "reason": "superseded_page"})
                continue
            if auth in S.PROTECTED_AUTHORITIES:
                prop = G.append_review_proposal_unlocked(
                    kdir,
                    use_lang,
                    root,
                    page_rel=page_rel,
                    authority=auth,
                    previously=prev,
                    reason=reason,
                    now=now,
                    judgment=judgment or "",
                    premises=premises or "",
                    boundary=boundary or "",
                    sources=new_srcs,
                    proposed_at=S.today(),
                )
                deferred_review.append(prop)
                skipped.append({
                    "action": "revise",
                    "page": page_rel,
                    "reason": "protected_confirmed_page_queued",
                    "review_id": prop["id"],
                    "duplicate": bool(prop.get("duplicate")),
                })
                continue
            updated_meta, updated_body = S.apply_page_revision(
                raw_meta,
                body,
                previously=prev,
                reason=reason,
                now=now,
                lang=use_lang,
                date=S.today(),
                judgment=judgment,
                premises=premises,
                boundary=boundary,
                new_sources=new_srcs,
                topics=topics,
                related=related,
            )
            S.atomic_write(page, S.render_page(updated_meta, updated_body))
            applied["revise"].append({"page": page_rel})

    if report_extras is not None:
        report_extras["deferred_review"] = deferred_review
        report_extras["revived_from_exclusion"] = revived_from_exclusion
    if deferred_review:
        G.sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
    return applied, skipped


def _extract_window(
    *,
    root: Path,
    kdir: Path,
    vault: Path | None,
    lang: str | None,
    start: str,
    last: str,
    max_chunk_chars: int,
    dry_run: bool,
    llm: LLM | None,
    workers: int = 1,
) -> dict:
    days_data, counts, stats = collect_period(start, last, root, vault)
    _assert_no_drops(stats, f"extract {start}..{last}")
    if not dry_run:
        S.init_layout(root, vault, lang)
    use_lang = S.detect_lang(kdir, lang)
    direct_input = _render_direct_input(days_data)
    single_system, single_user, single_ctx_stats = _build_single_prompt(
        kdir, use_lang, start, last, direct_input, DIRECT_PERIOD_NOTE,
        budget=max_chunk_chars,
    )
    single_chars = len(single_system) + len(single_user)
    single_ctx_truncated = bool(single_ctx_stats.get("truncated"))
    single_pass = (single_chars <= max_chunk_chars) and not single_ctx_truncated
    map_prompts: list[tuple[str, str]] = []
    if single_pass:
        chunk_prompt_chars = [single_chars]
        planned_calls = 1
        report_context_stats = dict(single_ctx_stats)
    else:
        _chunk_texts, map_prompts = _plan_map_chunks(kdir, use_lang, start, last, days_data, max_chunk_chars)
        chunk_prompt_chars = [len(system) + len(user) for system, user in map_prompts]
        planned_calls = len(map_prompts) + 1
        bare_reduce_user = _render_reduce_user([], use_lang, start, last, "<INSERT_CANDIDATES_JSON_ARRAY>")
        free_reduce = max(0, max_chunk_chars - (len(single_system) + len(bare_reduce_user) + 2))
        _, report_context_stats = _reduce_context_lines(
            kdir, use_lang, query_text=direct_input, max_context_chars=(free_reduce * 2) // 3
        )
    chunk_count = len(chunk_prompt_chars)
    max_prompt = max(chunk_prompt_chars) if chunk_prompt_chars else 0
    report: dict = {
        "period": [start, last],
        "knowledge_dir": str(kdir),
        "lang": use_lang,
        "entries_available": stats["entries_available"],
        "entries_used": stats["entries_used"],
        "entries_dropped": stats["entries_dropped"],
        "role_counts": counts,
        "dry_run": dry_run,
        "days_with_input": stats["days_with_input"],
        "days_without_input": stats["days_without_input"],
        "chunk_count": chunk_count,
        "chunk_prompt_chars": chunk_prompt_chars,
        "max_chunk_prompt_chars": max_prompt,
        "max_chunk_chars": max_chunk_chars,
        "all_chunks_within_budget": all(c <= max_chunk_chars for c in chunk_prompt_chars),
        "planned_model_calls": planned_calls,
        "full_prompt_chars": single_chars,
        "mode": "single" if single_pass else "map-reduce",
        "context_stats": report_context_stats,
    }
    if dry_run:
        report["layout_exists"] = kdir.is_dir()
        report["feedback_chars"] = len(S.read(S.feedback_path(kdir, use_lang)))
        report["prompt_chars"] = single_chars if single_pass else max_prompt
        report["quality_model"] = resolve_tier("quality", root).public()
        return report
    if stats["entries_used"] == 0:
        report["applied"] = {k: 0 for k in LIST_KEYS}
        report["details"] = {k: [] for k in LIST_KEYS}
        report["skipped"] = []
        report["deferred_review"] = []
        report["revived_from_exclusion"] = []
        report["empty"] = True
        report["model"] = ""
        report["quality_model"] = resolve_tier("quality", root).public()
        return report

    call = llm or quality_llm(root)
    if single_pass:
        raw = call(single_system, single_user)
        data = extract_json(raw)
    else:
        candidates: list[dict] = []
        if int(workers) > 1 and len(map_prompts) > 1:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=int(workers)) as pool:
                raw_maps = list(pool.map(lambda pair: call(pair[0], pair[1]), map_prompts))
            for raw_map in raw_maps:
                candidates.extend(extract_candidates(raw_map))
        else:
            for system, user in map_prompts:
                candidates.extend(extract_candidates(call(system, user)))
        reduce_system, reduce_user, _trimmed, trimmed_fields, reduce_ctx_stats = _build_reduce_prompt(
            kdir, use_lang, start, last, candidates, max_chunk_chars
        )
        report["map_candidates"] = len(candidates)
        report["reduce_prompt_chars"] = len(reduce_system) + len(reduce_user)
        report["context_stats"] = reduce_ctx_stats
        if trimmed_fields:
            report["reduce_trimmed_fields"] = sorted(set(trimmed_fields))
        raw = call(reduce_system, reduce_user)
        data = extract_json(raw)

    known = _known_sources(root, vault)
    extras: dict = {}
    applied, skipped = apply_extraction(
        kdir=kdir,
        use_lang=use_lang,
        root=root,
        vault=vault,
        data=data,
        last=last,
        known=known,
        report_extras=extras,
    )
    report["applied"] = {k: len(applied[k]) for k in LIST_KEYS}
    report["details"] = applied
    report["skipped"] = skipped
    report["deferred_review"] = extras.get("deferred_review", [])
    report["revived_from_exclusion"] = extras.get("revived_from_exclusion", [])
    report["model"] = "injected" if llm else resolve_tier("quality", root).public().get("model", "")
    report["quality_model"] = resolve_tier("quality", root).public()
    return report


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
    tmp.replace(path)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_prepare_out_dir(out_dir: Path, root: Path, vault: Path | None) -> Path:
    """Refuse writing prepared extraction bundles inside tracked repo dirs or vault/."""
    from lever_secondbrain.runtime.paths import memory_dir

    out = Path(out_dir).expanduser().resolve()
    resolved_root = root.resolve()
    kdir = S.knowledge_dir(root, vault).resolve()
    mdir = memory_dir(root, vault).resolve()
    vault_root = Path(vault).expanduser().resolve() if vault else (resolved_root / "vault").resolve()

    for forbidden in (vault_root, mdir, kdir):
        if _is_within(out, forbidden):
            raise KnowledgeError("refusing to write --out inside vault/: " + str(out))

    runtime_dir = (resolved_root / ".runtime").resolve()
    if out == resolved_root or (_is_within(out, resolved_root) and not _is_within(out, runtime_dir)):
        raise KnowledgeError("refusing to write --out inside repository directory: " + str(out))
    if out.exists():
        if not out.is_dir():
            raise KnowledgeError("--out exists and is not a directory: " + str(out))
        if any(out.iterdir()):
            raise KnowledgeError("--out directory must be empty: " + str(out))
    return out


def _entries_snapshot(days_data: list[dict]) -> tuple[list[str], str]:
    coords = sorted(e["coordinate"] for d in days_data for e in d.get("entries", []))
    fingerprint = hashlib.sha256("\n".join(coords).encode("utf-8")).hexdigest()
    return coords, fingerprint


def prepare_extraction(
    *,
    end: str | None = None,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
    out_dir: Path,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    full_backfill: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict:
    """Export sanitized 01-memory chunks, cognition context, and official MAP/REDUCE prompts."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    if max_chunk_chars is None:
        max_chunk_chars = DEFAULT_MAX_CHUNK_CHARS
    if int(max_chunk_chars) < 1:
        raise KnowledgeError("--max-chunk-chars must be a positive integer")
    max_chunk_chars = int(max_chunk_chars)
    start, last = resolve_window(end, days, from_date, to_date)
    if (from_date or to_date) and not full_backfill and window_outside_recent(start, last):
        raise KnowledgeError(scope_error("knowledge prepare", start, last))

    target = _validate_prepare_out_dir(out_dir, root, vault)
    days_data, counts, stats = collect_period(start, last, root, vault)
    _assert_no_drops(stats, f"prepare {start}..{last}")
    use_lang = S.detect_lang(kdir, lang)

    direct_input = _render_direct_input(days_data)
    single_system, single_user, single_ctx_stats = _build_single_prompt(
        kdir, use_lang, start, last, direct_input, DIRECT_PERIOD_NOTE, budget=max_chunk_chars
    )
    single_ctx_truncated = bool(single_ctx_stats.get("truncated"))
    single_pass = ((len(single_system) + len(single_user)) <= max_chunk_chars) and not single_ctx_truncated

    map_system = _map_system()
    reduce_system = _single_system()
    placeholder = "<INSERT_CANDIDATES_JSON_ARRAY>"
    bare_reduce_user = _render_reduce_user([], use_lang, start, last, placeholder)
    free_reduce = max(0, max_chunk_chars - (len(reduce_system) + len(bare_reduce_user) + 2))
    max_reduce_ctx = (free_reduce * 2) // 3
    reduce_context_lines, context_stats = _reduce_context_lines(
        kdir, use_lang, query_text=direct_input, max_context_chars=max_reduce_ctx
    )
    context_text = "\n".join(reduce_context_lines) + "\n"
    reduce_template = _render_reduce_user(
        reduce_context_lines, use_lang, start, last, placeholder
    )
    reduce_template_chars = len(reduce_system) + len(reduce_template)
    reduce_candidate_budget_chars = max(
        0, max_chunk_chars - (reduce_template_chars - len(placeholder))
    )
    context_stats["reduce_template_chars"] = reduce_template_chars
    context_stats["reduce_candidate_budget_chars"] = reduce_candidate_budget_chars

    chunks_dir = target / "chunks"
    prompts_dir = target / "prompts"
    target.mkdir(parents=True, exist_ok=True)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    prompts_dir.mkdir(parents=True, exist_ok=True)

    S.atomic_write(target / "context.md", context_text)
    S.atomic_write(prompts_dir / "map-system.txt", map_system)
    S.atomic_write(prompts_dir / "reduce-system.txt", reduce_system)
    S.atomic_write(prompts_dir / "reduce-template.txt", reduce_template)

    chunk_rels: list[str] = []
    map_user_rels: list[str] = []
    chunk_prompt_chars: list[int] = []
    if stats["entries_used"] > 0:
        chunk_texts, map_prompts = _plan_map_chunks(
            kdir, use_lang, start, last, days_data, max_chunk_chars
        )
        for idx, (chunk_text, (m_sys, m_user)) in enumerate(zip(chunk_texts, map_prompts), start=1):
            c_rel = f"chunks/chunk-{idx:03d}.txt"
            p_rel = f"prompts/map-chunk-{idx:03d}.txt"
            S.atomic_write(target / c_rel, chunk_text)
            S.atomic_write(target / p_rel, m_user)
            chunk_rels.append(c_rel)
            map_user_rels.append(p_rel)
            chunk_prompt_chars.append(len(m_sys) + len(m_user))

    prompt_files: dict = {
        "map_system": "prompts/map-system.txt",
        "map_users": map_user_rels,
        "reduce_system": "prompts/reduce-system.txt",
        "reduce_template": "prompts/reduce-template.txt",
    }
    if single_pass and stats["entries_used"] > 0:
        S.atomic_write(prompts_dir / "single-system.txt", single_system)
        S.atomic_write(prompts_dir / "single-user.txt", single_user)
        prompt_files["single_system"] = "prompts/single-system.txt"
        prompt_files["single_user"] = "prompts/single-user.txt"

    entries_coordinates, entries_fingerprint = _entries_snapshot(days_data)
    max_prompt_chars = max(chunk_prompt_chars) if chunk_prompt_chars else 0
    manifest: dict = {
        "version": 1,
        "period": {"start": start, "end": last},
        "out_dir": str(target),
        "lang": use_lang,
        "mode": "single" if single_pass else "map-reduce",
        "entries_available": stats["entries_available"],
        "entries_used": stats["entries_used"],
        "entries_dropped": stats["entries_dropped"],
        "primary_entries": stats.get("primary_entries", stats["entries_used"]),
        "assistant_context_entries": stats.get("assistant_context_entries", 0),
        "assistant_skipped_entries": stats.get("assistant_skipped_entries", 0),
        "import_skipped_entries": stats.get("import_skipped_entries", 0),
        "entries_coordinates": entries_coordinates,
        "entries_fingerprint": entries_fingerprint,
        "max_entry_chars": S.MAX_ENTRY_CHARS,
        "max_assistant_context_chars": S.MAX_ASSISTANT_CONTEXT_CHARS,
        "role_counts": counts,
        "days_with_input": stats["days_with_input"],
        "days_without_input": stats["days_without_input"],
        "max_chunk_chars": max_chunk_chars,
        "chunk_count": len(chunk_rels),
        "chunk_prompt_chars": chunk_prompt_chars,
        "max_chunk_prompt_chars": max_prompt_chars,
        "all_chunks_within_budget": all(c <= max_chunk_chars for c in chunk_prompt_chars),
        "reduce_candidate_budget_chars": reduce_candidate_budget_chars,
        "context_file": "context.md",
        "context_stats": context_stats,
        "chunks": chunk_rels,
        "prompts": prompt_files,
        "output_schema": _single_schema(),
        "map_schema": _map_schema(),
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    S.atomic_write(target / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def _load_and_verify_manifest(
    manifest_path: Path, start: str, last: str
) -> tuple[list[str], str, int]:
    if not manifest_path.is_file():
        raise KnowledgeError(
            "manifest.json not found (pass --manifest PATH or place manifest.json next to --input): "
            + str(manifest_path)
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KnowledgeError("cannot read manifest.json: " + str(exc)) from None
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object")

    raw_period = manifest.get("period")
    if isinstance(raw_period, dict):
        m_start = raw_period.get("start")
        m_end = raw_period.get("end")
    else:
        raise ValueError("manifest.json period must be an object with 'start' and 'end'")
    if m_start != start or m_end != last:
        raise ValueError(
            f"manifest period ({m_start}..{m_end}) does not match apply window ({start}..{last})"
        )

    coords = manifest.get("entries_coordinates")
    if not isinstance(coords, list) or not all(isinstance(c, str) for c in coords):
        raise ValueError("manifest.json must contain a list of string entries_coordinates")
    prepared_coords = sorted(coords)
    expected_fp = hashlib.sha256("\n".join(prepared_coords).encode("utf-8")).hexdigest()
    recorded_fp = manifest.get("entries_fingerprint")
    if recorded_fp != expected_fp:
        raise ValueError("manifest.json entries_fingerprint does not match entries_coordinates")

    used_raw = manifest.get("entries_used")
    if not isinstance(used_raw, int) or isinstance(used_raw, bool) or used_raw != len(prepared_coords):
        raise ValueError(
            f"manifest.json entries_used ({used_raw!r}) does not match entries_coordinates ({len(prepared_coords)})"
        )
    return prepared_coords, expected_fp, used_raw


def apply_prepared(
    *,
    end: str | None = None,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
    input_path: Path,
    manifest_path: Path | None = None,
    executor: str = "agent-hosted",
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Validate and apply an externally generated extraction JSON result bound to manifest.json."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    exec_name = str(executor or "").strip()
    if not exec_name:
        raise KnowledgeError("--executor must be non-empty")
    in_file = Path(input_path).expanduser().resolve()
    if not in_file.is_file():
        raise KnowledgeError("input JSON file not found: " + str(in_file))
    try:
        raw_text = in_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise KnowledgeError("cannot read input JSON file: " + str(exc)) from None
    data = extract_json(raw_text)

    start, last = resolve_window(end, days, from_date, to_date)
    m_path = Path(manifest_path).expanduser().resolve() if manifest_path else (in_file.parent / "manifest.json")
    prepared_coords, entries_fingerprint, entries_used = _load_and_verify_manifest(m_path, start, last)

    live_days, counts, stats = collect_period(start, last, root, vault)
    _assert_no_drops(stats, f"apply {start}..{last}")
    live_coords, _live_fp = _entries_snapshot(live_days)
    prepared_set = set(prepared_coords)
    live_set = set(live_coords)
    missing = sorted(prepared_set - live_set)
    if missing:
        raise ValueError(
            f"manifest snapshot invalidated: {len(missing)} prepared entry coordinate(s) missing from 01-memory "
            f"(first: {missing[0]})"
        )
    unprocessed = sorted(live_set - prepared_set)
    entries_unprocessed = len(unprocessed)

    use_lang = S.detect_lang(kdir, lang)
    is_empty = entries_used == 0 and entries_unprocessed == 0
    window_key = start + ".." + last
    if entries_unprocessed > 0:
        window_status = "partial"
    elif entries_used == 0:
        window_status = "empty"
    else:
        window_status = "done"

    if dry_run:
        return {
            "period": [start, last],
            "knowledge_dir": str(kdir),
            "lang": use_lang,
            "executor": exec_name,
            "dry_run": True,
            "entries_available": stats["entries_available"],
            "entries_used": entries_used,
            "entries_unprocessed": entries_unprocessed,
            "entries_dropped": stats["entries_dropped"],
            "entries_fingerprint": entries_fingerprint,
            "role_counts": counts,
            "cursor_key": window_key,
            "cursor_status": window_status,
            "parsed_counts": {k: len(data.get(k) or []) for k in LIST_KEYS},
        }

    jobs.mark_running(root, JOB_TASK)
    try:
        S.init_layout(root, vault, lang)
        use_lang = S.detect_lang(kdir, lang)
        known = _known_sources(root, vault)
        extras: dict = {}
        applied, skipped = apply_extraction(
            kdir=kdir,
            use_lang=use_lang,
            root=root,
            vault=vault,
            data=data,
            last=last,
            known=known,
            report_extras=extras,
        )
        applied_counts = {k: len(applied[k]) for k in LIST_KEYS}
        cursor_path = root / CURSOR_REL
        cursor = _load_cursor(cursor_path)
        windows = cursor.setdefault("windows", {})
        windows[window_key] = {
            "status": window_status,
            "entries_available": stats["entries_available"],
            "entries_used": entries_used,
            "entries_unprocessed": entries_unprocessed,
            "entries_dropped": stats["entries_dropped"],
            "entries_fingerprint": entries_fingerprint,
            "applied": applied_counts,
            "or_empty": is_empty,
            "executor": exec_name,
            "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _save_cursor(cursor_path, cursor)
    except Exception as exc:
        dropped = int(exc.stats.get("entries_dropped", 0)) if isinstance(exc, TruncationError) else stats["entries_dropped"]
        jobs.finish_job(
            root,
            JOB_TASK,
            "failed",
            message=str(exc)[:300],
            details={
                "period": [start, last],
                "executor": exec_name,
                "entries_used": entries_used,
                "entries_unprocessed": entries_unprocessed,
                "entries_dropped": dropped,
                "entries_fingerprint": entries_fingerprint,
            },
        )
        raise

    jobs.finish_job(
        root,
        JOB_TASK,
        "ok",
        message="status=" + window_status,
        details={
            "period": [start, last],
            "applied": applied_counts,
            "skipped": len(skipped),
            "entries_available": stats["entries_available"],
            "entries_used": entries_used,
            "entries_unprocessed": entries_unprocessed,
            "entries_dropped": stats["entries_dropped"],
            "entries_fingerprint": entries_fingerprint,
            "executor": exec_name,
        },
    )
    return {
        "period": [start, last],
        "knowledge_dir": str(kdir),
        "lang": use_lang,
        "executor": exec_name,
        "entries_available": stats["entries_available"],
        "entries_used": entries_used,
        "entries_unprocessed": entries_unprocessed,
        "entries_dropped": stats["entries_dropped"],
        "entries_fingerprint": entries_fingerprint,
        "role_counts": counts,
        "applied": applied_counts,
        "details": applied,
        "skipped": skipped,
        "deferred_review": extras.get("deferred_review", []),
        "revived_from_exclusion": extras.get("revived_from_exclusion", []),
        "empty": is_empty,
        "cursor_key": window_key,
        "cursor_status": window_status,
    }


def extract(
    *,
    end: str | None = None,
    days: int = 7,
    from_date: str | None = None,
    to_date: str | None = None,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    batch_days: int = 0,
    resume: bool = False,
    full_backfill: bool = False,
    workers: int = 1,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    dry_run: bool = False,
    llm: LLM | None = None,
) -> dict:
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    if max_chunk_chars is None:
        max_chunk_chars = DEFAULT_MAX_CHUNK_CHARS
    if int(max_chunk_chars) < 1:
        raise KnowledgeError("--max-chunk-chars must be a positive integer")
    max_chunk_chars = int(max_chunk_chars)
    try:
        workers = validate_concurrency(workers)
    except ValueError as exc:
        raise KnowledgeError(str(exc)) from None
    start, last = resolve_window(end, days, from_date, to_date)
    if (from_date or to_date) and not full_backfill and window_outside_recent(start, last):
        raise KnowledgeError(scope_error("knowledge extract", start, last))
    if int(batch_days or 0) <= 0:
        if dry_run:
            return _extract_window(root=root, kdir=kdir, vault=vault, lang=lang, start=start, last=last,
                                   max_chunk_chars=max_chunk_chars, dry_run=True, llm=llm, workers=workers)
        jobs.mark_running(root, JOB_TASK)
        try:
            report = _extract_window(root=root, kdir=kdir, vault=vault, lang=lang, start=start, last=last,
                                     max_chunk_chars=max_chunk_chars, dry_run=False, llm=llm, workers=workers)
        except Exception as exc:
            err_details: dict = {"period": [start, last], "executor": "api"}
            if isinstance(exc, TruncationError):
                err_details["entries_available"] = exc.stats.get("entries_available", 0)
                err_details["entries_used"] = exc.stats.get("entries_used", 0)
                err_details["entries_dropped"] = exc.stats.get("entries_dropped", 0)
            jobs.finish_job(root, JOB_TASK, "failed", message=str(exc)[:300], details=err_details)
            raise
        jobs.finish_job(
            root,
            JOB_TASK,
            "ok",
            message="status=done",
            details={
                "period": [start, last],
                "applied": report.get("applied"),
                "entries_available": report.get("entries_available", 0),
                "entries_used": report.get("entries_used", 0),
                "entries_dropped": report.get("entries_dropped", 0),
                "executor": "api",
            },
        )
        return report
    batch_days = int(batch_days)
    if not dry_run:
        jobs.mark_running(root, JOB_TASK)
    cursor_path = root / CURSOR_REL
    cursor = _load_cursor(cursor_path) if not dry_run else {}
    windows = cursor.setdefault("windows", {}) if not dry_run else {}
    batches: list[dict] = []
    errors: list[dict] = []
    all_dates = _date_range(start, last)
    idx = 0
    while idx < len(all_dates):
        w_start = all_dates[idx]
        w_end = all_dates[min(idx + batch_days - 1, len(all_dates) - 1)]
        key = w_start + ".." + w_end
        idx += batch_days
        if resume and isinstance(windows.get(key), dict) and windows[key].get("status") in {"done", "empty"}:
            batches.append({"period": [w_start, w_end], "status": "skipped_done"})
            continue
        try:
            rep = _extract_window(root=root, kdir=kdir, vault=vault, lang=lang, start=w_start, last=w_end,
                                  max_chunk_chars=max_chunk_chars, dry_run=dry_run, llm=llm, workers=workers)
        except Exception as exc:  # one bad batch must not crash the whole backfill
            dropped = int(exc.stats.get("entries_dropped", 0)) if isinstance(exc, TruncationError) else 0
            err = {"period": [w_start, w_end], "status": "failed", "error": str(exc),
                   "entries_dropped": dropped}
            errors.append(err)
            batches.append(dict(err))
            if not dry_run:
                windows[key] = {"status": "failed", "error": str(exc),
                                "entries_dropped": dropped,
                                "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
                _save_cursor(cursor_path, cursor)
            continue
        is_empty = bool(rep.get("empty")) or (rep.get("entries_used", 0) == 0)
        status = "empty" if is_empty else "done"
        batches.append({
            "period": [w_start, w_end],
            "status": status,
            "entries_available": rep.get("entries_available", 0),
            "entries_used": rep.get("entries_used", 0),
            "entries_dropped": rep.get("entries_dropped", 0),
            "applied": rep.get("applied", {}),
            "skipped": len(rep.get("skipped", [])),
            "chunk_count": rep.get("chunk_count", 0),
            "mode": rep.get("mode"),
        })
        if not dry_run:
            windows[key] = {
                "status": status,
                "entries_available": rep.get("entries_available", 0),
                "entries_used": rep.get("entries_used", 0),
                "entries_dropped": rep.get("entries_dropped", 0),
                "applied": rep.get("applied", {}),
                "or_empty": is_empty,
                "executor": "api",
                "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            _save_cursor(cursor_path, cursor)
    applied_total = {k: sum(int((b.get("applied") or {}).get(k, 0)) for b in batches
                            if isinstance(b.get("applied"), dict)) for k in LIST_KEYS}
    entries_available_total = sum(int(b.get("entries_available", 0)) for b in batches)
    entries_used_total = sum(int(b.get("entries_used", 0)) for b in batches)
    entries_dropped_total = sum(int(b.get("entries_dropped", 0)) for b in batches)
    if not dry_run:
        failed_items = [dict(e) for e in errors]
        if errors:
            done_batches = sum(1 for b in batches if b.get("status") in {"done", "empty", "skipped_done"})
            job_status = "degraded" if done_batches else "failed"
        else:
            job_status = "ok"
        jobs.finish_job(
            root,
            JOB_TASK,
            job_status,
            failed_items=failed_items,
            message="batches=%d errors=%d" % (len(batches), len(errors)),
            details={
                "period": [start, last],
                "batches": len(batches),
                "errors": len(errors),
                "applied": applied_total,
                "entries_available": entries_available_total,
                "entries_used": entries_used_total,
                "entries_dropped": entries_dropped_total,
                "executor": "api",
            },
        )
    return {
        "period": [start, last],
        "mode": "batched",
        "batch_days": batch_days,
        "resume": resume,
        "dry_run": dry_run,
        "entries_available": entries_available_total,
        "entries_used": entries_used_total,
        "entries_dropped": entries_dropped_total,
        "batches": batches,
        "errors": errors,
        "applied_total": applied_total,
        "quality_model": resolve_tier("quality", root).public(),
    }


def rep_summary(rep: dict, start: str, end: str) -> dict:
    return {"period": [start, end]}


def _feedback_append(kdir: Path, lang: str, lines: list[str]) -> Path:
    fpath = S.feedback_path(kdir, lang)
    text = S.read(fpath) or S._headers(lang)["feedback"]
    S.atomic_write(fpath, text.rstrip() + "\n\n" + "\n".join(lines) + "\n")
    return fpath


def remove_item(item_id: str, reason: str, *, repo_root: Path | None = None, vault: Path | None = None,
                lang: str | None = None) -> dict:
    """Remove a hypothesis id or unconfirmed formal page and record a structured exclusion."""
    root = repo_root_of(repo_root)
    if not reason or not reason.strip():
        raise KnowledgeError("removal needs a reason so the next extraction can learn from it")
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    clean_reason = S.sanitize_comment_text(reason, root)
    needs_brief_sync = False

    with G.cognition_lock(root):
        ipath = S.incubator_path(kdir, use_lang)
        header, items = S.parse_items(S.read(ipath))
        match = [it for it in items if it.get("id") == item_id]
        removed_kind = ""
        excerpt = ""
        srcs: list = []
        target_label = item_id
        page_to_unlink: Path | None = None
        remaining_items: list[dict] | None = None
        if match:
            remaining_items = [it for it in items if it.get("id") != item_id]
            removed_kind = "hypothesis"
            excerpt = str(match[0].get("body") or "")
            srcs = list(match[0].get("sources") or [])
        else:
            try:
                page, page_rel = G.resolve_formal_page(kdir, use_lang, item_id)
            except KnowledgeError:
                raise KnowledgeError("no hypothesis item or formal page with id: " + item_id) from None
            if page.suffix != ".md" or not page.is_file():
                raise KnowledgeError("no hypothesis item or formal page with id: " + item_id)
            raw_meta, body = S.parse_page(S.read(page))
            norm_meta = S.normalize_page_meta(raw_meta)
            auth = norm_meta["authority"]
            # Strict whitelist: ONLY authority=="auto" pages may be deleted.
            if auth != "auto":
                raise KnowledgeError(
                    f"cannot remove {auth} page {page_rel!r}; "
                    "only 'auto' pages can be removed (use 'feedback --kind defer' or 'supersede')"
                )
            needs_brief_sync = bool(norm_meta["pinned"])
            page_to_unlink = page
            removed_kind = "page"
            target_label = page_rel
            excerpt = body
            srcs = list(norm_meta.get("sources") or [])

        # quota-ok: compact feedback excerpt display slice
        safe_excerpt = S.sanitize_comment_text(" ".join(excerpt.split()), root)[:160]
        # Write exclusion audit FIRST before unlinking page or rewriting hypothesis pool.
        excl = G.append_exclusion_unlocked(
            kdir,
            use_lang,
            root,
            kind="reject_noise",
            target=target_label,
            reason=clean_reason,
            sources=srcs,
            excerpt=safe_excerpt,
            action_label="removed",
            target_kind=removed_kind,
        )
        if remaining_items is not None:
            S.atomic_write(ipath, S.render_items(header, remaining_items))
        elif page_to_unlink is not None:
            page_to_unlink.unlink()

    if needs_brief_sync:
        G.sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
    return {
        "status": "removed",
        "kind": removed_kind,
        "id": item_id,
        "exclusion_id": excl["id"],
        "feedback": excl["feedback_path"],
    }


def _trigger_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for phrase in TRIGGER_ZH:
        start = 0
        while True:
            idx = text.find(phrase, start)
            if idx < 0:
                break
            if phrase == _JIYIXIA and idx > 0 and text[idx - 1] in _JIYIXIA_BLOCK:
                start = idx + 1
                continue
            spans.append((idx, idx + len(phrase)))
            start = idx + len(phrase)
    lowered = text.lower()
    for phrase in TRIGGER_EN:
        needle = phrase.lower()
        start = 0
        while True:
            idx = lowered.find(needle, start)
            if idx < 0:
                break
            spans.append((idx, idx + len(needle)))
            start = idx + len(needle)
    spans.sort()
    return spans


def _quote_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for opener, closer in (("\u300c", "\u300d"), ("\u300e", "\u300f"), ("\u201c", "\u201d")):
        start = 0
        while True:
            left = text.find(opener, start)
            if left < 0:
                break
            right = text.find(closer, left + 1)
            if right < 0:
                break
            spans.append((left, right + 1))
            start = right + 1
    for quote in ('"', "'", "`"):
        positions = [i for i, ch in enumerate(text) if ch == quote]
        for i in range(0, len(positions) - 1, 2):
            spans.append((positions[i], positions[i + 1] + 1))
    return spans


def _inside_quotes(span: tuple[int, int], quote_spans: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(left < end and start < right for left, right in quote_spans)


def _looks_like_pasted_instructions(text: str) -> bool:
    if len(text) <= 1500:
        return False
    return any(token in text for token in ("AGENTS.md", "SKILL", "lever_secondbrain.", "engine."))


def capture_scan(
    *,
    date: str | None = None,
    days: int | None = None,
    end: str | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Fallback scanner for casual retention triggers in user entries of 01-memory."""
    root = repo_root_of(repo_root)
    if date:
        dates = [_date(date).isoformat()]
    else:
        last = _date(end).isoformat() if end else dt.date.today().isoformat()
        if days is not None:
            if int(days) < 1:
                raise KnowledgeError("--days must be a positive integer")
            last_day = _date(last)
            first = (last_day - dt.timedelta(days=int(days) - 1)).isoformat()
            dates = _date_range(first, last)
        else:
            dates = [last]
    date_set = set(dates)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)

    _header, items = S.parse_items(S.read(S.incubator_path(kdir, use_lang)))
    existing = set()
    for item in items:
        existing.update(item.get("sources") or [])
    for page in S.list_pages(kdir, use_lang):
        existing.update(page["meta"].get("sources") or [])
    feedback_text = S.read(S.feedback_path(kdir, use_lang))
    active_excluded_coords, legacy_feedback_text = G.active_excluded_coordinates(feedback_text)

    report: dict = {
        "scanned_dates": dates,
        "user_entries_scanned": 0,
        "matched": 0,
        "captured": [],
        "skipped_existing": 0,
        "skipped_meta": 0,
        "skipped_sensitive": 0,
        "dry_run": dry_run,
    }
    hits = sorted(S.all_memory(root, vault), key=lambda h: (h.date, h.time))
    for hit in hits:
        if hit.date not in date_set or hit.role != "user":
            continue
        body = S.strip_meta(hit.content)
        if is_injected_user_noise(body):
            continue
        report["user_entries_scanned"] += 1
        spans = _trigger_spans(body)
        if not spans:
            continue
        report["matched"] += 1
        if _looks_like_pasted_instructions(body):
            report["skipped_meta"] += 1
            continue
        quote_spans = _quote_spans(body)
        if not any(not _inside_quotes(span, quote_spans) for span in spans):
            report["skipped_meta"] += 1
            continue
        if (
            hit.coordinate in existing
            or hit.coordinate in active_excluded_coords
            or hit.coordinate in legacy_feedback_text
        ):
            report["skipped_existing"] += 1
            continue
        if dry_run:
            if S.sensitive_kinds(body, root):
                report["skipped_sensitive"] += 1
                continue
            report.setdefault("would_capture", []).append({"coordinate": hit.coordinate})
            continue
        try:
            result = S.capture_thought(
                coordinate=hit.coordinate, repo_root=root, vault=vault, lang=lang, source="capture-scan"
            )
        except KnowledgeError as exc:
            if "sensitive" in str(exc):
                report["skipped_sensitive"] += 1
                continue
            raise
        if result.get("status") == "captured":
            report["captured"].append({"coordinate": result.get("coordinate"), "id": result.get("id")})
            existing.add(hit.coordinate)
        else:
            report["skipped_existing"] += 1
    return report


def status(repo_root: Path | None = None, vault: Path | None = None, lang: str | None = None) -> dict:
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    _h, items = S.parse_items(S.read(S.incubator_path(kdir, use_lang)))
    pages = S.list_pages(kdir, use_lang)
    return {
        "knowledge_dir": str(kdir),
        "formal_dir": str(S.formal_dir(kdir, use_lang)),
        "exists": kdir.is_dir(),
        "hypothesis_items": [{"id": it.get("id"), "captured": it.get("captured"),
                              "sources": it.get("sources")} for it in items],
        "pages": [p["path"] for p in pages],
    }
