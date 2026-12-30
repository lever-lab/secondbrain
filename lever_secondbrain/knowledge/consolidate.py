"""Low-frequency horizontal consolidation and review for Personal Cognition.

Two strictly separated responsibilities:
  1. Read-only topic index (MOC) generation (`topic-index.md` / localized zh MOC)
     -- two-way-door derived view; NEVER edits any formal cognition page.
  2. Duplicate & conflict candidate review list (structured JSON)
     -- one-way-door advisory output; NEVER merges or deletes any formal page.

Pure Python 3.9+ stdlib, deterministic, zero external dependencies.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from pathlib import Path

from lever_secondbrain.runtime.paths import repo_root_of

from . import store as S

_NEGATION_EN = frozenset({
    "not", "never", "avoid", "stop", "cannot", "cant", "dont", "without",
    "against", "worse", "harmful", "false", "wrong", "forbid", "forbidden",
})
_NEGATION_ZH = (
    "\u4e0d\u8981",  # do not
    "\u4e0d\u5e94",  # should not
    "\u4e0d\u80fd",  # cannot
    "\u4e0d\u53ef",  # must not
    "\u5e76\u975e",  # is not
    "\u4e0d\u662f",  # not
    "\u907f\u514d",  # avoid
    "\u7981\u6b62",  # forbid
    "\u4e0d\u5982",  # worse than
    "\u53cd\u5bf9",  # oppose
    "\u4e0d\u5b9c",  # not advisable
    "\u614e\u7528",  # use with caution
    "\u65e0\u6548",  # invalid/ineffective
    "\u5931\u6548",  # ineffective
)
_ANTONYM_PAIRS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("fast", "quick", "speed", "\u5feb\u901f", "\u63d0\u901f"), ("slow", "deliberate", "\u6162\u901f", "\u653e\u6162")),
    (("automate", "automated", "automation", "\u81ea\u52a8\u5316"), ("manual", "manually", "\u624b\u52a8", "\u4eba\u5de5")),
    (("early", "\u63d0\u524d"), ("late", "defer", "\u540e\u7f6e", "\u63a8\u8fdf")),
    (("simple", "minimal", "\u6781\u7b80", "\u7b80\u5316"), ("complex", "heavy", "\u590d\u6742", "\u91cd\u578b")),
    (("centralize", "unified", "\u96c6\u4e2d", "\u7edf\u4e00"), ("decentralize", "separate", "isolated", "\u5206\u6563", "\u9694\u79bb")),
)
_EN_WORD_RE = re.compile(r"[a-z]+")
# Function characters that make mechanical CJK 2-gram fragments unreadable as auto-cluster labels.
_CJK_EDGE_STOPCHARS = frozenset({
    "\u7684", "\u4e86", "\u5728", "\u662f", "\u548c", "\u4e0e", "\u6216", "\u4e0d",
    "\u6709", "\u4e3a", "\u4ee5", "\u53ca", "\u5bf9", "\u628a", "\u88ab", "\u5c06",
    "\u800c", "\u4e14", "\u4f46", "\u4e4b", "\u4e2d", "\u4e0a", "\u4e0b", "\u91cc",
})
_INTERNAL_CLUSTER_STOPTERMS = frozenset({
    "from_incubator", "from-incubator", "legacy_incubator", "legacy-incubator",
    "instant_capture", "instant-capture", "hypothesis_pool", "hypothesis-pool",
    "sb-c", "sb-k", "sb_c", "sb_k", "todo", "tbd", "wip", "tmp", "temp",
    "none", "null", "unknown", "untitled", "draft", "note", "notes", "item", "items",
    "topic", "topics",
})
_ALLOWED_SHORT_ASCII_ANCHORS = frozenset({
    "ai", "ml", "ui", "ux", "os", "db", "io", "go", "ci", "cd",
})


def _is_usable_cluster_anchor(term: str) -> bool:
    """Filter unreadable function-word CJK 2-grams, tiny tokens, and internal placeholders."""
    if not term:
        return False
    low = term.lower()
    if low in _INTERNAL_CLUSTER_STOPTERMS or low.startswith(("from_", "from-", "sb_", "sb-")):
        return False
    if term.isascii():
        return len(term) >= 3 or low in _ALLOWED_SHORT_ASCII_ANCHORS
    if len(term) < 2:
        return False
    if term[0] in _CJK_EDGE_STOPCHARS or term[-1] in _CJK_EDGE_STOPCHARS:
        return False
    return True


def _has_negation(text: str) -> bool:
    raw = text or ""
    words = set(_EN_WORD_RE.findall(raw.lower().replace("'", "")))
    if words & _NEGATION_EN:
        return True
    return any(tok in raw for tok in _NEGATION_ZH)


def _antonym_hits(text_a: str, text_b: str) -> list[str]:
    low_a = (text_a or "").lower()
    low_b = (text_b or "").lower()
    words_a = set(_EN_WORD_RE.findall(low_a))
    words_b = set(_EN_WORD_RE.findall(low_b))

    def has_side(raw: str, words: set[str], cues: tuple[str, ...]) -> bool:
        for cue in cues:
            if cue.isascii():
                if cue in words:
                    return True
            elif cue in raw:
                return True
        return False

    hits: list[str] = []
    for left, right in _ANTONYM_PAIRS:
        a_left = has_side(low_a, words_a, left)
        a_right = has_side(low_a, words_a, right)
        b_left = has_side(low_b, words_b, left)
        b_right = has_side(low_b, words_b, right)
        if (a_left and b_right and not a_right and not b_left) or (
            a_right and b_left and not a_left and not b_right
        ):
            hits.append(f"{left[0]}/{right[0]}")
    return hits


def _page_record(page: dict) -> dict:
    meta = S.normalize_page_meta(page.get("meta"))
    summary = S.extract_page_summary(page["body"], fallback_title=Path(page["path"]).stem)
    title = summary["title"]
    judgment = summary["judgment"]
    premises = summary["premises"]
    boundary = summary["boundary"]
    core_text = title + " " + judgment
    full_text = " ".join(part for part in (title, judgment, premises, boundary) if part)
    return {
        "path": page["path"],
        "title": title,
        "judgment": judgment,
        "premises": premises,
        "boundary": boundary,
        "authority": meta["authority"],
        "pinned": bool(meta["pinned"]),
        "confirmations_count": len(meta.get("confirmations") or []),
        "feedback_count": len(meta.get("feedback") or []),
        "superseded_by": str(meta.get("superseded_by") or ""),
        "topics": S.normalize_str_list(meta.get("topics")),
        "related": S.sanitize_related_paths(meta.get("related")),
        "sources": list(meta.get("sources") or []),
        "core_terms": S.text_terms(core_text),
        "judgment_terms": S.text_terms(judgment),
        "boundary_terms": S.text_terms(boundary),
        "full_terms": S.text_terms(full_text),
    }


def _corpus_stop_terms(records: list[dict]) -> set[str]:
    """Identify overly broad corpus-wide terms that carry little topical discrimination."""
    if len(records) < 6:
        return set()
    df: Counter[str] = Counter()
    for rec in records:
        for term in rec["core_terms"]:
            df[term] += 1
    cap = max(3, int(len(records) * 0.25))
    return {t for t, cnt in df.items() if cnt > cap}


def _cluster_untagged(records: list[dict], lang: str) -> dict[str, list[dict]]:
    if not records:
        return {}
    uncat_label = "\u672a\u5206\u7c7b\u4e3b\u9898" if lang == "zh" else "Uncategorized"
    auto_prefix = "\u81ea\u52a8\u805a\u7c7b\uff1a" if lang == "zh" else "Auto-cluster: "

    stop = _corpus_stop_terms(records)
    df: Counter[str] = Counter()
    salient_by_idx: list[set[str]] = []
    for rec in records:
        salient = {t for t in (rec["core_terms"] - stop) if _is_usable_cluster_anchor(t)}
        salient_by_idx.append(salient)
        for term in salient:
            df[term] += 1

    # Assign each untagged page to its most informative shared term (avoids single-link snowballing).
    by_anchor: dict[str, list[dict]] = {}
    unmatched: list[dict] = []
    for rec, salient in zip(records, salient_by_idx):
        candidates = [t for t in salient if df[t] >= 2]
        if not candidates:
            unmatched.append(rec)
            continue
        # Prefer moderate-frequency distinctive terms (higher df up to cap, longer token, lexicographic tie-break).
        anchor = min(candidates, key=lambda t: (-df[t], -len(t), t))
        by_anchor.setdefault(anchor, []).append(rec)

    grouped: dict[str, list[dict]] = {}
    for anchor, members in by_anchor.items():
        if len(members) < 2:
            unmatched.extend(members)
        else:
            grouped[auto_prefix + anchor] = members
    if unmatched:
        grouped[uncat_label] = unmatched
    return grouped


def _group_by_topics(records: list[dict], lang: str) -> list[tuple[str, list[dict]]]:
    explicit: dict[str, list[dict]] = {}
    untagged: list[dict] = []
    for rec in records:
        if rec["topics"]:
            for topic in rec["topics"]:
                explicit.setdefault(topic, []).append(rec)
        else:
            untagged.append(rec)

    auto = _cluster_untagged(untagged, lang)
    merged: dict[str, list[dict]] = {}
    for topic, items in explicit.items():
        merged[topic] = sorted(items, key=lambda r: r["path"])
    for topic, items in auto.items():
        merged.setdefault(topic, []).extend(items)
        merged[topic] = sorted(merged[topic], key=lambda r: r["path"])

    uncat_label = "\u672a\u5206\u7c7b\u4e3b\u9898" if lang == "zh" else "Uncategorized"
    ordered_keys = sorted((k for k in merged if k != uncat_label), key=lambda s: s.lower())
    if uncat_label in merged:
        ordered_keys.append(uncat_label)
    return [(k, merged[k]) for k in ordered_keys]


def _one_line(text: str, width: int = 160) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    return flat[: max(1, width - 3)].rstrip() + "..."


def _escape_wiki_label(text: str) -> str:
    flat = " ".join((text or "").split())
    return flat.replace("|", "\\|").replace("]", "\\]")


_AUTHORITY_RANK = {
    "verified": 0,
    "confirmed": 1,
    "needs_review": 2,
    "auto": 3,
    "superseded": 4,
}


def _rec_authority(rec: dict) -> str:
    auth = str(rec.get("authority") or "auto").strip().lower()
    return auth if auth in S.VALID_AUTHORITIES else "auto"


def _rec_pinned(rec: dict) -> bool:
    return False if _rec_authority(rec) == "superseded" else bool(rec.get("pinned", False))


def _format_moc_bullet(rec: dict, lang: str, *, include_related: bool = True) -> list[str]:
    auth = _rec_authority(rec)
    pinned = _rec_pinned(rec)
    badges: list[str] = []
    if pinned:
        badges.append("[pin]")
    badges.append(f"[{auth}]")
    badge_prefix = " ".join(badges) + " "

    wiki_target = rec["path"][:-3] if rec["path"].endswith(".md") else rec["path"]
    safe_target = _escape_wiki_label(wiki_target)
    safe_title = _escape_wiki_label(rec["title"])
    summary = _one_line(rec.get("judgment", ""))
    superseded_by = str(rec.get("superseded_by") or "").strip()
    sup_tail = f" -> {S.BT}{superseded_by}{S.BT}" if (auth == "superseded" and superseded_by) else ""
    out = [
        f"- {badge_prefix}[[{safe_target}|{safe_title}]] ({S.BT}{rec['path']}{S.BT}){sup_tail}"
        + (f" \u2014 {summary}" if summary else "")
    ]
    if include_related and rec.get("related"):
        rel_label = "\u5173\u8054" if lang == "zh" else "Related"
        rel_links = ", ".join(S.BT + r + S.BT for r in rec["related"])
        out.append(f"  - {rel_label}: {rel_links}")
    return out


def _filter_grouped(
    grouped: list[tuple[str, list[dict]]],
    allowed_paths: set[str],
) -> list[tuple[str, list[dict]]]:
    out: list[tuple[str, list[dict]]] = []
    for topic, items in grouped:
        filtered = [r for r in items if r["path"] in allowed_paths]
        if filtered:
            filtered.sort(
                key=lambda r: (-int(_rec_pinned(r)), _AUTHORITY_RANK[_rec_authority(r)], r["path"])
            )
            out.append((topic, filtered))
    return out


def render_moc(grouped: list[tuple[str, list[dict]]], records: list[dict], lang: str) -> str:
    generated = dt.date.today().isoformat()
    related_pages = [r for r in records if r.get("related")]

    auth_counts: dict[str, int] = {a: 0 for a in S.VALID_AUTHORITIES}
    pinned_records: list[dict] = []
    confirmed_records: list[dict] = []
    needs_review_records: list[dict] = []
    auto_records: list[dict] = []
    superseded_records: list[dict] = []

    for rec in records:
        auth = _rec_authority(rec)
        auth_counts[auth] = auth_counts.get(auth, 0) + 1
        if _rec_pinned(rec):
            pinned_records.append(rec)
        if auth in {"verified", "confirmed"}:
            confirmed_records.append(rec)
        elif auth == "needs_review":
            needs_review_records.append(rec)
        elif auth == "superseded":
            superseded_records.append(rec)
        else:
            auto_records.append(rec)

    pinned_records.sort(key=lambda r: (_AUTHORITY_RANK[_rec_authority(r)], r["path"]))
    superseded_records.sort(key=lambda r: r["path"])

    auth_summary = (
        f"verified={auth_counts['verified']}, confirmed={auth_counts['confirmed']}, "
        f"needs_review={auth_counts['needs_review']}, auto={auth_counts['auto']}, "
        f"superseded={auth_counts['superseded']}"
    )
    moc_marker = "<!-- sb-cognition-moc-1 derived: read-only MOC generated by consolidate --write-moc -->"
    if lang == "zh":
        lines = [
            moc_marker,
            "# \u4e2a\u4eba\u8ba4\u77e5\u4e3b\u9898\u7d22\u5f15 (MOC)",
            "",
            "> \u672c\u6587\u4ef6\u4e3a `lever_secondbrain.knowledge.cli consolidate --write-moc` \u751f\u6210\u7684\u53ea\u8bfb\u6d3e\u751f\u89c6\u56fe\uff0c\u7edd\u4e0d\u4fee\u6539\u4efb\u4f55\u6b63\u5f0f\u8ba4\u77e5\u9875\u6b63\u6587\u3002",
            "",
            f"- \u66f4\u65b0\u65e5\u671f: {generated}",
            f"- \u6b63\u5f0f\u8ba4\u77e5\u603b\u6570: {len(records)}",
            f"- \u6743\u5a01\u72b6\u6001\u5206\u5e03: {auth_summary}",
            f"- \u7f6e\u9876\u5e38\u7528\u6570: {len(pinned_records)}",
            f"- \u4e3b\u9898\u5206\u7ec4\u6570: {len(grouped)}",
            f"- \u8de8\u6a21\u5757\u5173\u8054\u6307\u9488: {sum(len(r.get('related') or []) for r in related_pages)}",
        ]
    else:
        lines = [
            moc_marker,
            "# Personal Cognition Topic Index (MOC)",
            "",
            "> Read-only derived view generated by `lever_secondbrain.knowledge.cli consolidate --write-moc`. Formal cognition pages are never modified.",
            "",
            f"- Updated: {generated}",
            f"- Formal pages: {len(records)}",
            f"- Authority breakdown: {auth_summary}",
            f"- Pinned pages: {len(pinned_records)}",
            f"- Topic groups: {len(grouped)}",
            f"- Cross-module related links: {sum(len(r.get('related') or []) for r in related_pages)}",
        ]

    if not records:
        lines.extend(["", "(\u6682\u65e0\u6b63\u5f0f\u8ba4\u77e5\u9875)" if lang == "zh" else "(no formal cognition pages yet)"])
        return "\n".join(lines) + "\n"

    # Section 1: Pinned frequently used pages (when any exist)
    if pinned_records:
        lines.extend([
            "",
            "## \u7f6e\u9876\u5e38\u7528" if lang == "zh" else "## Pinned",
            "",
        ])
        for rec in pinned_records:
            lines.extend(_format_moc_bullet(rec, lang, include_related=False))

    # Section 2: Confirmed & Verified (Relative Conclusions)
    lines.extend([
        "",
        "## \u5df2\u786e\u8ba4\u4e0e\u590d\u9a8c\uff08\u76f8\u5bf9\u5b9a\u8bba\uff09"
        if lang == "zh"
        else "## Confirmed & Verified (Relative Conclusions)",
    ])
    confirmed_groups = _filter_grouped(grouped, {r["path"] for r in confirmed_records})
    if not confirmed_groups:
        lines.extend([
            "",
            "(\u6682\u65e0\u5df2\u786e\u8ba4\u6216\u590d\u9a8c\u8ba4\u77e5\u9875)" if lang == "zh" else "(none yet)",
        ])
    else:
        for topic, items in confirmed_groups:
            lines.extend(["", f"### {topic}", ""])
            for rec in items:
                lines.extend(_format_moc_bullet(rec, lang))

    # Section 2b: Needs Review (Unconfirmed - separated from Confirmed & Verified)
    if needs_review_records:
        lines.extend([
            "",
            "## \u5f85\u590d\u6838\uff08\u672a\u6838\u5b9a\uff09"
            if lang == "zh"
            else "## Needs Review (Unconfirmed)",
        ])
        review_groups = _filter_grouped(grouped, {r["path"] for r in needs_review_records})
        for topic, items in review_groups:
            lines.extend(["", f"### {topic}", ""])
            for rec in items:
                lines.extend(_format_moc_bullet(rec, lang))

    # Section 3: Auto-Extracted (AI Leads - Unconfirmed)
    lines.extend([
        "",
        "## \u81ea\u52a8\u6c89\u6dc0\uff08AI \u7ebf\u7d22 \u00b7 \u672a\u6838\u5b9a\uff09"
        if lang == "zh"
        else "## Auto-Extracted (AI Leads - Unconfirmed)",
    ])
    auto_groups = _filter_grouped(grouped, {r["path"] for r in auto_records})
    if not auto_groups:
        lines.extend([
            "",
            "(\u6682\u65e0\u81ea\u52a8\u6c89\u6dc0\u8ba4\u77e5\u9875)" if lang == "zh" else "(none)",
        ])
    else:
        for topic, items in auto_groups:
            lines.extend(["", f"### {topic}", ""])
            for rec in items:
                lines.extend(_format_moc_bullet(rec, lang))

    # Section 4: Collapsible Superseded / Retired section at bottom
    if superseded_records:
        summary_title = (
            f"\u5df2\u8fed\u4ee3/\u9000\u5f79\uff08superseded\uff0c{len(superseded_records)}\uff09"
            if lang == "zh"
            else f"Superseded / Retired ({len(superseded_records)})"
        )
        lines.extend(["", "<details>", f"<summary>{summary_title}</summary>", ""])
        for rec in superseded_records:
            lines.extend(_format_moc_bullet(rec, lang, include_related=False))
        lines.extend(["", "</details>"])

    if related_pages:
        lines.extend(["", "## \u8de8\u6a21\u5757\u5173\u8054\u6307\u9488" if lang == "zh" else "## Cross-Module Related Links", ""])
        for rec in related_pages:
            rel_links = ", ".join(S.BT + r + S.BT for r in rec["related"])
            clean_title = " ".join((rec["title"] or "").split())
            lines.append(f"- {S.BT}{rec['path']}{S.BT} ({clean_title}) -> {rel_links}")

    return "\n".join(lines) + "\n"


def detect_candidates(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Detect duplicate and potential conflict candidates across active formal pages (read-only)."""
    active_records = [r for r in records if _rec_authority(r) != "superseded"]
    duplicates: list[dict] = []
    conflicts: list[dict] = []
    stop = _corpus_stop_terms(active_records)

    for i in range(len(active_records)):
        a = active_records[i]
        a_core = a["core_terms"] - stop
        a_full = a["full_terms"] - stop
        a_judg = a["judgment_terms"] - stop
        a_bound = a["boundary_terms"] - stop
        for j in range(i + 1, len(active_records)):
            b = active_records[j]
            b_core = b["core_terms"] - stop
            b_full = b["full_terms"] - stop
            b_judg = b["judgment_terms"] - stop
            b_bound = b["boundary_terms"] - stop

            shared_core = sorted(a_core & b_core)
            core_sim = S.jaccard_similarity(a_core, b_core)
            full_sim = S.jaccard_similarity(a_full, b_full)
            shared_sources = sorted(set(a["sources"]) & set(b["sources"]))
            similarity = round(max(core_sim, full_sim), 3)

            # Check conflict cues only when pages share a genuine overlapping topic.
            topic_related = core_sim >= 0.22 or (len(shared_core) >= 4 and core_sim >= 0.14)
            conflict_reasons: list[str] = []
            if topic_related:
                if _has_negation(a["judgment"]) != _has_negation(b["judgment"]):
                    conflict_reasons.append("opposite negation polarity on overlapping topic")
                antonyms = _antonym_hits(
                    a["judgment"] + " " + a["premises"],
                    b["judgment"] + " " + b["premises"],
                )
                if antonyms:
                    conflict_reasons.append("contrasting cues: " + ", ".join(antonyms))

            # Judgment vs boundary collision: page A's core judgment hits page B's stated counterexample/boundary.
            jb_ab = a_judg & b_bound
            jb_ba = b_judg & a_bound
            jb_sim_ab = S.jaccard_similarity(a_judg, b_bound)
            jb_sim_ba = S.jaccard_similarity(b_judg, a_bound)
            if (len(jb_ab) >= 3 and jb_sim_ab >= 0.22) or (len(jb_ba) >= 3 and jb_sim_ba >= 0.22):
                conflict_reasons.append("judgment overlaps the other page's stated boundary/counterexample")

            if conflict_reasons:
                # quota-ok: compact shared-term display slice in review report
                conflicts.append({
                    "page_a": a["path"],
                    "page_b": b["path"],
                    "title_a": a["title"],
                    "title_b": b["title"],
                    "sources_a": a["sources"],
                    "sources_b": b["sources"],
                    "similarity": similarity,
                    "shared_terms": shared_core[:10],
                    "reason": "; ".join(conflict_reasons),
                })
                continue

            dup_reasons: list[str] = []
            if core_sim >= 0.35:
                dup_reasons.append(f"high title/judgment similarity ({core_sim:.2f})")
            elif full_sim >= 0.32:
                dup_reasons.append(f"high overall similarity ({full_sim:.2f})")
            if shared_sources and core_sim >= 0.20:
                dup_reasons.append(f"shared source coordinates ({len(shared_sources)}) with overlapping judgment")

            if dup_reasons:
                # quota-ok: compact shared-term display slice in review report
                duplicates.append({
                    "page_a": a["path"],
                    "page_b": b["path"],
                    "title_a": a["title"],
                    "title_b": b["title"],
                    "sources_a": a["sources"],
                    "sources_b": b["sources"],
                    "similarity": similarity,
                    "shared_sources": shared_sources,
                    "shared_terms": shared_core[:10],
                    "reason": "; ".join(dup_reasons),
                })

    duplicates.sort(key=lambda item: (-item["similarity"], item["page_a"], item["page_b"]))
    conflicts.sort(key=lambda item: (-item["similarity"], item["page_a"], item["page_b"]))
    return duplicates, conflicts


_MOC_MARKER_PREFIX = "<!-- sb-cognition-moc-1 "
_LEGACY_MOC_HEADER_EN = (
    "# Personal Cognition Topic Index (MOC)",
    "",
    "> Read-only derived view generated by `lever_secondbrain.knowledge.cli consolidate --write-moc`. Formal cognition pages are never modified.",
)
_LEGACY_MOC_HEADER_ZH = (
    "# \u4e2a\u4eba\u8ba4\u77e5\u4e3b\u9898\u7d22\u5f15 (MOC)",
    "",
    "> \u672c\u6587\u4ef6\u4e3a `lever_secondbrain.knowledge.cli consolidate --write-moc` \u751f\u6210\u7684\u53ea\u8bfb\u6d3e\u751f\u89c6\u56fe\uff0c\u7edd\u4e0d\u4fee\u6539\u4efb\u4f55\u6b63\u5f0f\u8ba4\u77e5\u9875\u6b63\u6587\u3002",
)


def _has_readonly_moc_header(text: str) -> bool:
    lines = (text or "").lstrip("\ufeff").splitlines()
    if not lines:
        return False
    first = lines[0].strip()
    if first.startswith(_MOC_MARKER_PREFIX) and first.endswith("-->"):
        return True
    if len(lines) >= 3:
        lead = (lines[0].strip(), lines[1].strip(), lines[2].strip())
        if lead == _LEGACY_MOC_HEADER_EN or lead == _LEGACY_MOC_HEADER_ZH:
            return True
    return False


def _assert_writable_moc_path(target: Path, *, repo_root: Path, vault: Path | None) -> None:
    from lever_secondbrain.runtime import planes

    if target.is_symlink():
        raise S.KnowledgeError(f"refusing to write MOC to symlink: {target}")
    plane = planes.classify_path(target, repo_root=repo_root, vault=vault)
    if plane == "immutable":
        raise S.KnowledgeError(f"refusing to write MOC to immutable or protected path: {target}")
    if plane == "curated" and target.exists():
        try:
            existing = target.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise S.KnowledgeError(
                f"refusing to overwrite unreadable or non-UTF-8 curated file: {target} ({exc})"
            ) from exc
        if not _has_readonly_moc_header(existing):
            raise S.KnowledgeError(
                f"refusing to overwrite curated file lacking read-only MOC header: {target}"
            )


def consolidate(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    write_moc: bool = False,
    dry_run: bool = False,
) -> dict:
    """Inspect formal cognition pages, optionally write read-only MOC, and report candidates."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    pages = S.list_pages(kdir, use_lang)
    records = [_page_record(p) for p in pages]
    active_records = [r for r in records if _rec_authority(r) != "superseded"]
    grouped = _group_by_topics(active_records, use_lang)
    moc_text = render_moc(grouped, records, use_lang)
    duplicates, conflicts = detect_candidates(records)
    target_moc = S.moc_path(kdir, use_lang)

    moc_written = False
    if write_moc and not dry_run:
        _assert_writable_moc_path(target_moc, repo_root=root, vault=vault)
        S.atomic_write(target_moc, moc_text)
        moc_written = True

    auth_counts: dict[str, int] = {a: 0 for a in S.VALID_AUTHORITIES}
    pinned_count = 0
    for r in records:
        auth = _rec_authority(r)
        auth_counts[auth] = auth_counts.get(auth, 0) + 1
        if _rec_pinned(r):
            pinned_count += 1

    return {
        "knowledge_dir": str(kdir),
        "lang": use_lang,
        "dry_run": dry_run,
        "write_moc": write_moc,
        "moc_path": str(target_moc),
        "moc_written": moc_written,
        "formal_pages_count": len(records),
        "authority_counts": auth_counts,
        "pinned_count": pinned_count,
        "topic_groups_count": len(grouped),
        "related_links_count": sum(len(r["related"]) for r in records),
        "duplicate_candidates": duplicates,
        "conflict_candidates": conflicts,
        "moc_preview": "" if moc_written else moc_text,
    }
