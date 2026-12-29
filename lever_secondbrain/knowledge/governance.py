"""Authority governance, structured feedback/exclusions, pinning, and brief projection.

Manages in-place relative authority states for formal cognition pages:
  * VALID_AUTHORITIES = ("auto", "confirmed", "verified", "needs_review", "superseded")
  * AI extraction may never elevate pages above "auto" or overwrite confirmed/verified/superseded pages
  * Structured reversible exclusions (`reject_noise` vs `defer`) with old-evidence-only blocking
  * Explicit pinning across formal cognition pages and external assets compiled to `.runtime/state/pinned-brief.md`

Pure Python 3.9+ stdlib, exclusive file locks, atomic temp-file replacement.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import repo_root_of

from . import store as S
from .store import (
    KnowledgeError,
    PROTECTED_AUTHORITIES,
    VALID_AUTHORITIES,
    VALID_EXCLUSION_KINDS,
    parse_exclusions,
    parse_review_queue,
)

VALID_FEEDBACK_KINDS: tuple[str, ...] = ("helpful", "reject_noise", "defer")
_DATE_IN_COORD_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_AUTHORITY_ORDER: dict[str, int] = {
    "verified": 0,
    "confirmed": 1,
    "needs_review": 2,
    "auto": 3,
    "superseded": 4,
}


@contextlib.contextmanager
def cognition_lock(repo_root: Path):
    lock_path = repo_root / ".runtime" / "locks" / "cognition.lock"
    with file_lock(lock_path):
        yield


@contextlib.contextmanager
def brief_lock(repo_root: Path):
    lock_path = repo_root / ".runtime" / "locks" / "brief.lock"
    with file_lock(lock_path):
        yield


def pinned_brief_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / ".runtime" / "state" / "pinned-brief.md"


def _validate_date(value: str | None) -> str:
    if value is None or not str(value).strip():
        return S.today()
    raw = str(value).strip()
    try:
        return dt.date.fromisoformat(raw).isoformat()
    except ValueError:
        raise KnowledgeError("invalid date (expected YYYY-MM-DD): " + raw) from None


def _clean_coord(value: str | None) -> str:
    text = str(value or "").strip()
    prev = None
    while text and text != prev:
        prev = text
        text = text.strip().strip(S.BT).strip()
    return S.sanitize_comment_text(text)


def resolve_formal_page(kdir: Path, lang: str, page_ref: str) -> tuple[Path, str]:
    """Resolve `formal/<name>.md` or `<name>.md` safely within `formal_dir` (no traversal/symlinks)."""
    if not isinstance(page_ref, str):
        raise KnowledgeError("page path must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in page_ref):
        raise KnowledgeError("invalid control character in page path")
    raw = page_ref.strip()
    if not raw or "\\" in raw or S.BT in raw:
        raise KnowledgeError("invalid formal page path: " + repr(page_ref))
    if raw.startswith(("/", "~")) or (len(raw) >= 2 and raw[1] == ":"):
        raise KnowledgeError("absolute or home-prefixed page path is forbidden: " + raw)
    if not raw.endswith(".md"):
        raise KnowledgeError("formal page path must end with .md: " + raw)

    parts = raw.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise KnowledgeError("unsafe path segment in formal page path: " + raw)

    fdir = S.formal_dir(kdir, lang)
    if len(parts) == 1:
        filename = parts[0]
    elif len(parts) == 2 and parts[0] == fdir.name:
        filename = parts[1]
    else:
        raise KnowledgeError(
            f"formal page path must be '<name>.md' or '{fdir.name}/<name>.md': {raw}"
        )

    if not fdir.is_dir():
        raise KnowledgeError("formal cognition page not found: " + raw)
    if fdir.is_symlink():
        raise KnowledgeError("refusing symlink formal directory: " + str(fdir))

    candidate = fdir / filename
    if candidate.is_symlink():
        raise KnowledgeError("refusing symlink formal page: " + raw)
    fdir_res = fdir.resolve()
    cand_res = candidate.resolve()
    try:
        rel = cand_res.relative_to(fdir_res)
    except ValueError:
        raise KnowledgeError("page path escapes formal directory: " + raw) from None
    if len(rel.parts) != 1 or cand_res.parent != fdir_res:
        raise KnowledgeError("page path must stay directly inside formal directory: " + raw)
    if not cand_res.is_file():
        raise KnowledgeError("formal cognition page not found: " + raw)
    return candidate, fdir.name + "/" + cand_res.name


def _evidence_counts(meta: dict) -> tuple[int, int]:
    """Count distinct dates and non-empty coordinates across confirmations and helpful feedback."""
    dates: set[str] = set()
    coords: set[str] = set()
    for item in meta.get("confirmations") or []:
        if not isinstance(item, dict):
            continue
        d = str(item.get("date") or "").strip()
        c = str(item.get("coord") or "").strip()
        if d:
            dates.add(d)
        if c:
            coords.add(c)
    for item in meta.get("feedback") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().lower() != "helpful":
            continue
        d = str(item.get("date") or "").strip()
        c = str(item.get("coord") or "").strip()
        if d:
            dates.add(d)
        if c:
            coords.add(c)
    return len(dates), len(coords)


def _new_unique_id(prefix: str, date_str: str, seed: str, existing_ids: set[str]) -> str:
    base = prefix + "-" + date_str.replace("-", "") + "-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8]
    if base not in existing_ids:
        return base
    n = 2
    while f"{base}-{n}" in existing_ids:
        n += 1
    return f"{base}-{n}"


def _sanitize_multiline_body(value: object, repo_root: Path) -> str:
    """Redact PII and strip HTML comment markers while preserving full multiline hypothesis body."""
    text = S.redact(str(value or ""), repo_root)
    text = text.replace("\u2028", "\n").replace("\u2029", "\n").replace("\x85", "\n")
    while "-->" in text or "<!--" in text:
        text = text.replace("-->", "").replace("<!--", "")
    return text.strip()


def append_exclusion_unlocked(
    kdir: Path,
    use_lang: str,
    root: Path,
    *,
    kind: str,
    target: str,
    reason: str,
    sources: list[str],
    excerpt: str = "",
    excluded_at: str | None = None,
    action_label: str = "removed",
    target_kind: str = "page",
    deferred_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a structured `<!-- sb-c exclusion: {...} -->` block to extraction-feedback.md."""
    clean_kind = str(kind or "reject_noise").strip().lower()
    if clean_kind not in VALID_EXCLUSION_KINDS:
        raise KnowledgeError("invalid exclusion kind: " + clean_kind)
    use_date = _validate_date(excluded_at)
    clean_reason = S.sanitize_comment_text(reason, root)
    clean_target = S.sanitize_comment_text(target)
    clean_srcs = S.merge_sources([], [_clean_coord(s) for s in (sources or []) if _clean_coord(s)])
    # quota-ok: compact feedback excerpt display slice
    clean_excerpt = S.sanitize_comment_text(excerpt, root)[:160]

    fpath = S.feedback_path(kdir, use_lang)
    existing_text = S.read(fpath)
    existing_ids = {str(ex.get("id") or "") for ex in parse_exclusions(existing_text)}
    seed = "|".join([clean_kind, clean_target, clean_reason, ",".join(sorted(clean_srcs))])
    excl_id = _new_unique_id("ex", use_date, seed, existing_ids)

    meta: dict[str, Any] = {
        "id": excl_id,
        "kind": clean_kind,
        "excluded_at": use_date,
        "target": clean_target,
        "sources": clean_srcs,
        "active": True,
        "reason": clean_reason,
    }
    if deferred_item is not None:
        meta["deferred_item"] = {
            "id": S.sanitize_comment_text(deferred_item.get("id") or clean_target),
            "captured": S.sanitize_comment_text(deferred_item.get("captured") or use_date),
            "via": S.sanitize_comment_text(deferred_item.get("via") or "extraction"),
            "sources": S.merge_sources(
                [], [_clean_coord(s) for s in (deferred_item.get("sources") or []) if _clean_coord(s)]
            ),
            "body": _sanitize_multiline_body(deferred_item.get("body") or "", root),
        }
    body_lines = [
        f"- {use_date} {action_label} {target_kind} {S.BT}{clean_target}{S.BT} [{clean_kind}] ({S.BT}{excl_id}{S.BT})",
        f"  - reason: {clean_reason}",
    ]
    if clean_excerpt:
        body_lines.append(f"  - excerpt: {clean_excerpt}")
    src_display = ", ".join(S.BT + s + S.BT for s in clean_srcs) if clean_srcs else "(none)"
    body_lines.append(f"  - sources: {src_display}")

    block = S.render_exclusion_block(meta, body_lines)
    base_text = existing_text if existing_text.strip() else S._headers(use_lang)["feedback"]
    S.atomic_write(fpath, base_text.rstrip() + "\n\n" + block + "\n")
    return {"id": excl_id, "meta": meta, "feedback_path": str(fpath)}


def append_review_proposal_unlocked(
    kdir: Path,
    use_lang: str,
    root: Path,
    *,
    page_rel: str,
    authority: str,
    previously: str,
    reason: str,
    now: str,
    judgment: str = "",
    premises: str = "",
    boundary: str = "",
    sources: list[str] | None = None,
    proposed_at: str | None = None,
) -> dict[str, Any]:
    """Idempotently append a sanitized AI revision proposal to review-queue.md."""
    use_date = _validate_date(proposed_at)
    clean_page = S.sanitize_comment_text(page_rel)
    clean_prev = S.sanitize_comment_text(previously, root)
    clean_reason = S.sanitize_comment_text(reason, root)
    clean_now = S.sanitize_comment_text(now, root)
    clean_judg = S.sanitize_comment_text(judgment, root)
    clean_prem = S.sanitize_comment_text(premises, root)
    clean_bound = S.sanitize_comment_text(boundary, root)
    clean_srcs = S.merge_sources([], [_clean_coord(s) for s in (sources or []) if _clean_coord(s)])

    qpath = S.review_queue_path(kdir, use_lang)
    existing_text = S.read(qpath)
    existing_proposals = parse_review_queue(existing_text)

    def _sig(item: dict) -> tuple:
        return (
            str(item.get("page") or ""),
            str(item.get("previously") or ""),
            str(item.get("reason") or ""),
            str(item.get("now") or ""),
            str(item.get("judgment") or ""),
            str(item.get("premises") or ""),
            str(item.get("boundary") or ""),
            tuple(sorted(str(s) for s in (item.get("sources") or []))),
        )

    candidate_sig = (
        clean_page,
        clean_prev,
        clean_reason,
        clean_now,
        clean_judg,
        clean_prem,
        clean_bound,
        tuple(sorted(clean_srcs)),
    )
    for ex in existing_proposals:
        if _sig(ex) == candidate_sig:
            out = dict(ex)
            out["duplicate"] = True
            out["queue_path"] = str(qpath)
            return out

    existing_ids = {str(ex.get("id") or "") for ex in existing_proposals}
    seed = "|".join([clean_page, clean_prev, clean_reason, clean_now, ",".join(sorted(clean_srcs))])
    prop_id = _new_unique_id("rq", use_date, seed, existing_ids)
    proposal = {
        "id": prop_id,
        "page": clean_page,
        "authority": authority,
        "previously": clean_prev,
        "reason": clean_reason,
        "now": clean_now,
        "judgment": clean_judg,
        "premises": clean_prem,
        "boundary": clean_bound,
        "sources": clean_srcs,
        "proposed_at": use_date,
    }
    block = S.render_review_block(proposal, use_lang)
    base_text = existing_text if existing_text.strip() else S._headers(use_lang)["review_queue"]
    S.atomic_write(qpath, base_text.rstrip() + "\n\n" + block + "\n")
    out = dict(proposal)
    out["duplicate"] = False
    out["queue_path"] = str(qpath)
    return out


def _source_date(coord: str, known: dict) -> str:
    info = known.get(coord)
    if isinstance(info, dict) and info.get("date"):
        return str(info["date"]).strip()
    if isinstance(info, tuple) and info:
        return str(info[0]).strip()
    m = _DATE_IN_COORD_RE.search(coord or "")
    return m.group(1) if m else ""


def check_exclusion_gate(
    srcs: list[str],
    known: dict,
    exclusions: list[dict],
) -> dict[str, Any]:
    """Deterministic old-evidence exclusion check with new-date revival."""
    clean_srcs = [str(s).strip() for s in (srcs or []) if str(s).strip()]
    if not clean_srcs:
        return {"allowed": True, "revived": False}
    active_rejections = [
        ex for ex in (exclusions or [])
        if ex.get("active", True)
        and str(ex.get("kind") or "reject_noise").strip().lower() == "reject_noise"
        and ex.get("sources")
    ]
    if not active_rejections:
        return {"allowed": True, "revived": False}

    excluded_by_coord: dict[str, list[dict]] = {}
    for ex in active_rejections:
        for coord in ex.get("sources") or []:
            c = str(coord).strip()
            if c:
                excluded_by_coord.setdefault(c, []).append(ex)

    overlapping_coords = [s for s in clean_srcs if s in excluded_by_coord]
    if not overlapping_coords:
        return {"allowed": True, "revived": False}

    overlapping_ex_map: dict[str, dict] = {}
    for c in overlapping_coords:
        for ex in excluded_by_coord[c]:
            eid = str(ex.get("id") or "")
            overlapping_ex_map[eid or str(id(ex))] = ex
    overlapping_ex = list(overlapping_ex_map.values())
    ex_ids = sorted(str(ex.get("id") or "") for ex in overlapping_ex if ex.get("id"))

    fresh_coords = [s for s in clean_srcs if s not in excluded_by_coord]
    if not fresh_coords:
        return {
            "allowed": False,
            "reason": "excluded_old_evidence",
            "exclusion_ids": ex_ids,
            "overlapping_sources": overlapping_coords,
        }

    cutoff_dates = [str(ex.get("excluded_at") or "").strip() for ex in overlapping_ex if ex.get("excluded_at")]
    cutoff = max(cutoff_dates) if cutoff_dates else ""
    newer_coords = [
        s for s in fresh_coords
        if (not cutoff) or (_source_date(s, known) > cutoff)
    ]
    if newer_coords:
        return {
            "allowed": True,
            "revived": True,
            "exclusion_ids": ex_ids,
            "overlapping_sources": overlapping_coords,
            "new_sources": newer_coords,
            "cutoff_date": cutoff,
        }
    return {
        "allowed": False,
        "reason": "excluded_old_evidence",
        "exclusion_ids": ex_ids,
        "overlapping_sources": overlapping_coords,
    }


def active_excluded_coordinates(feedback_text: str) -> tuple[set[str], str]:
    """Return active structured excluded coordinates and remaining legacy plain-text feedback."""
    coords: set[str] = set()
    for ex in parse_exclusions(feedback_text):
        if ex.get("active", True):
            for c in ex.get("sources") or []:
                if c:
                    coords.add(str(c))
    legacy_text = S.legacy_feedback_outside_structured(feedback_text)
    return coords, legacy_text


def confirm_page(
    page: str,
    *,
    coord: str = "",
    date: str | None = None,
    note: str = "",
    pin: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Human confirmation of a formal cognition page (auto/needs_review -> confirmed -> verified)."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    use_date = _validate_date(date)
    clean_coord = _clean_coord(coord)
    clean_note = S.sanitize_comment_text(note, root)

    with cognition_lock(root):
        page_path, page_rel = resolve_formal_page(kdir, use_lang, page)
        raw_meta, body = S.parse_page(S.read(page_path))
        meta = S.normalize_page_meta(raw_meta)
        prev_auth = meta["authority"]
        if prev_auth == "superseded":
            raise KnowledgeError(
                "cannot confirm a superseded page; create a new page or restore explicitly: " + page_rel
            )

        confs = list(meta.get("confirmations") or [])
        deduped = any(
            str(c.get("date") or "").strip() == use_date
            and str(c.get("coord") or "").strip() == clean_coord
            for c in confs
            if isinstance(c, dict)
        )
        if not deduped:
            confs.append({"date": use_date, "coord": clean_coord, "note": clean_note})
        meta["confirmations"] = confs

        distinct_dates, distinct_coords = _evidence_counts(meta)
        if distinct_dates >= 2 or distinct_coords >= 2:
            meta["authority"] = "verified"
        elif prev_auth in {"auto", "needs_review"}:
            meta["authority"] = "confirmed"

        if pin:
            meta["pinned"] = True

        S.atomic_write(page_path, S.render_page(meta, body))

    brief_res = sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
    return {
        "status": "confirmed",
        "page": page_rel,
        "previous_authority": prev_auth,
        "authority": meta["authority"],
        "pinned": bool(meta["pinned"]),
        "confirmations_count": len(meta["confirmations"]),
        "distinct_dates": distinct_dates,
        "distinct_coords": distinct_coords,
        "deduped": deduped,
        "brief_path": brief_res["path"],
        "brief_asset_error": brief_res.get("asset_error"),
    }


def supersede_page(
    page: str,
    *,
    by: str,
    reason: str,
    date: str | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Mark a formal cognition page superseded in place (never deletes file; clears pin)."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    use_date = _validate_date(date)
    clean_reason = S.sanitize_comment_text(reason, root)
    if not clean_reason:
        raise KnowledgeError("supersede requires a non-empty --reason")

    with cognition_lock(root):
        page_path, page_rel = resolve_formal_page(kdir, use_lang, page)
        target_path, target_rel = resolve_formal_page(kdir, use_lang, by)
        if target_rel == page_rel or target_path.resolve() == page_path.resolve():
            raise KnowledgeError("a page cannot supersede itself: " + page_rel)

        raw_meta, body = S.parse_page(S.read(page_path))
        meta = S.normalize_page_meta(raw_meta)
        prev_auth = meta["authority"]
        prev_pinned = bool(meta["pinned"])
        meta["authority"] = "superseded"
        meta["pinned"] = False
        meta["superseded_by"] = target_rel
        meta["superseded_reason"] = clean_reason
        meta["superseded_at"] = use_date
        S.atomic_write(page_path, S.render_page(meta, body))

    brief_res = sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
    return {
        "status": "superseded",
        "page": page_rel,
        "previous_authority": prev_auth,
        "authority": "superseded",
        "previous_pinned": prev_pinned,
        "pinned": False,
        "superseded_by": target_rel,
        "superseded_reason": clean_reason,
        "superseded_at": use_date,
        "brief_path": brief_res["path"],
        "brief_asset_error": brief_res.get("asset_error"),
    }


def record_feedback(
    target: str,
    *,
    kind: str,
    reason: str,
    coord: str = "",
    date: str | None = None,
    pin: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Record structured human feedback (`helpful`, `reject_noise`, or `defer`)."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in VALID_FEEDBACK_KINDS:
        raise KnowledgeError("invalid feedback kind (expected helpful|reject_noise|defer): " + str(kind))
    root = repo_root_of(repo_root)
    clean_reason = S.sanitize_comment_text(reason, root)
    if not clean_reason:
        raise KnowledgeError("feedback requires a non-empty --reason")
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    use_date = _validate_date(date)
    clean_coord = _clean_coord(coord)

    needs_brief_sync = False
    result: dict[str, Any]

    with cognition_lock(root):
        if clean_kind == "helpful":
            page_path, page_rel = resolve_formal_page(kdir, use_lang, target)
            raw_meta, body = S.parse_page(S.read(page_path))
            meta = S.normalize_page_meta(raw_meta)
            prev_auth = meta["authority"]
            if pin and prev_auth == "superseded":
                raise KnowledgeError("cannot pin a superseded page: " + page_rel)
            fb_list = list(meta.get("feedback") or [])
            entry = {
                "date": use_date,
                "kind": "helpful",
                "coord": clean_coord,
                "reason": clean_reason,
            }
            if entry not in fb_list:
                fb_list.append(entry)
            meta["feedback"] = fb_list

            suggest_confirm = False
            distinct_dates, distinct_coords = _evidence_counts(meta)
            if prev_auth == "confirmed":
                if distinct_dates >= 2 or distinct_coords >= 2:
                    meta["authority"] = "verified"
            elif prev_auth == "auto":
                # Hard invariant: `helpful` never auto-elevates `auto` to `confirmed`.
                suggest_confirm = True

            if pin and meta["authority"] != "superseded":
                meta["pinned"] = True

            S.atomic_write(page_path, S.render_page(meta, body))
            needs_brief_sync = True
            result = {
                "status": "recorded",
                "kind": "helpful",
                "target_type": "page",
                "target": page_rel,
                "previous_authority": prev_auth,
                "authority": meta["authority"],
                "pinned": bool(meta["pinned"]),
                "suggest_confirm": suggest_confirm,
                "feedback_count": len(meta["feedback"]),
                "distinct_dates": distinct_dates,
                "distinct_coords": distinct_coords,
            }
        else:
            # Check hypothesis pool first for reject_noise / defer.
            ipath = S.incubator_path(kdir, use_lang)
            header, items = S.parse_items(S.read(ipath))
            match = [it for it in items if it.get("id") == target]
            if match:
                matched_item = match[0]
                remaining = [it for it in items if it.get("id") != target]
                srcs = list(matched_item.get("sources") or [])
                excerpt = str(matched_item.get("body") or "")
                deferred_snapshot = dict(matched_item) if clean_kind == "defer" else None
                # Write exclusion audit FIRST before mutating hypothesis pool (crash-safe ordering).
                excl = append_exclusion_unlocked(
                    kdir,
                    use_lang,
                    root,
                    kind=clean_kind,
                    target=target,
                    reason=clean_reason,
                    sources=srcs,
                    excerpt=excerpt,
                    excluded_at=use_date,
                    action_label="removed" if clean_kind == "reject_noise" else "deferred",
                    target_kind="hypothesis",
                    deferred_item=deferred_snapshot,
                )
                S.atomic_write(ipath, S.render_items(header, remaining))
                result = {
                    "status": "excluded" if clean_kind == "reject_noise" else "deferred",
                    "kind": clean_kind,
                    "target_type": "hypothesis",
                    "target": target,
                    "exclusion_id": excl["id"],
                    "sources": excl["meta"]["sources"],
                    "feedback_path": excl["feedback_path"],
                }
            else:
                page_path, page_rel = resolve_formal_page(kdir, use_lang, target)
                raw_meta, body = S.parse_page(S.read(page_path))
                meta = S.normalize_page_meta(raw_meta)
                prev_auth = meta["authority"]
                if clean_kind == "reject_noise":
                    # Strict whitelist: ONLY authority=="auto" pages may be deleted.
                    if prev_auth != "auto":
                        raise KnowledgeError(
                            f"cannot delete {prev_auth} page {page_rel!r} with reject_noise; "
                            "only 'auto' pages can be deleted (use 'feedback --kind defer' or 'supersede')"
                        )
                    srcs = list(meta.get("sources") or [])
                    # Write exclusion audit FIRST before unlinking page (crash-safe ordering).
                    excl = append_exclusion_unlocked(
                        kdir,
                        use_lang,
                        root,
                        kind="reject_noise",
                        target=page_rel,
                        reason=clean_reason,
                        sources=srcs,
                        excerpt=body,
                        excluded_at=use_date,
                        action_label="removed",
                        target_kind="page",
                    )
                    page_path.unlink()
                    needs_brief_sync = True
                    result = {
                        "status": "excluded",
                        "kind": "reject_noise",
                        "target_type": "page",
                        "target": page_rel,
                        "previous_authority": prev_auth,
                        "exclusion_id": excl["id"],
                        "sources": excl["meta"]["sources"],
                        "feedback_path": excl["feedback_path"],
                    }
                else:
                    # kind == "defer" on a formal page: NEVER delete file; mark needs_review in place.
                    if prev_auth == "superseded":
                        raise KnowledgeError("cannot defer a superseded page: " + page_rel)
                    fb_list = list(meta.get("feedback") or [])
                    entry = {
                        "date": use_date,
                        "kind": "defer",
                        "coord": clean_coord,
                        "reason": clean_reason,
                    }
                    if entry not in fb_list:
                        fb_list.append(entry)
                    meta["feedback"] = fb_list
                    meta["authority"] = "needs_review"
                    S.atomic_write(page_path, S.render_page(meta, body))
                    needs_brief_sync = True
                    result = {
                        "status": "deferred",
                        "kind": "defer",
                        "target_type": "page",
                        "target": page_rel,
                        "previous_authority": prev_auth,
                        "authority": "needs_review",
                        "pinned": bool(meta["pinned"]),
                        "feedback_count": len(meta["feedback"]),
                    }

    if needs_brief_sync:
        brief_res = sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
        result["brief_path"] = brief_res["path"]
        result["brief_asset_error"] = brief_res.get("asset_error")
    else:
        result.setdefault("brief_asset_error", None)
    return result


def _restore_deferred_hypothesis_unlocked(
    kdir: Path,
    use_lang: str,
    meta: dict[str, Any],
    fallback_date: str,
) -> tuple[bool, str]:
    """Idempotently restore a deferred hypothesis snapshot back into hypothesis-pool.md."""
    if str(meta.get("kind") or "").strip().lower() != "defer":
        return False, ""
    snap = meta.get("deferred_item")
    if not isinstance(snap, dict):
        return False, ""
    hid = str(snap.get("id") or meta.get("target") or "").strip()
    if not hid:
        return False, ""
    ipath = S.incubator_path(kdir, use_lang)
    raw_pool = S.read(ipath)
    header, items = S.parse_items(raw_pool)
    if any(str(it.get("id") or "") == hid for it in items):
        return False, hid
    if not header.strip():
        header = S._headers(use_lang)["pool"]
    restored_entry = {
        "id": hid,
        "captured": str(snap.get("captured") or fallback_date),
        "via": str(snap.get("via") or "extraction"),
        "sources": list(snap.get("sources") or []),
        "body": str(snap.get("body") or ""),
    }
    items.append(restored_entry)
    S.atomic_write(ipath, S.render_items(header, items))
    return True, hid


def unexclude_item(
    excl_id: str,
    *,
    reason: str = "",
    date: str | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Reversibly deactivate a structured or legacy exclusion while preserving audit history."""
    target_id = str(excl_id or "").strip()
    if not target_id:
        raise KnowledgeError("exclusion id is required")
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    use_date = _validate_date(date)
    clean_reason = S.sanitize_comment_text(reason, root)

    restored_hypo = False
    restored_hypo_id = ""
    legacy_converted = False

    with cognition_lock(root):
        fpath = S.feedback_path(kdir, use_lang)
        raw_text = S.read(fpath)
        if not raw_text:
            raise KnowledgeError("exclusion id not found: " + target_id)

        lines = raw_text.splitlines()
        out_lines: list[str] = []
        found_meta: dict | None = None
        activated_metas: list[dict] = []
        changed = False
        i = 0
        n = len(lines)
        while i < n:
            meta = S.parse_meta(lines[i], S.EXCLUSION_START)
            if meta is None or str(meta.get("id") or "").strip() != target_id:
                out_lines.append(lines[i])
                i += 1
                continue

            # Look ahead for matching `<!-- /sb-c -->` before next structured exclusion header.
            scan = i + 1
            found_end = -1
            while scan < n:
                if lines[scan].strip() == S.BLOCK_END:
                    found_end = scan
                    break
                if S.parse_meta(lines[scan], S.EXCLUSION_START) is not None:
                    break
                scan += 1

            updated = dict(meta)
            if not bool(updated.get("active", True)):
                found_meta = updated
                out_lines.append(S.meta_line(S.EXCLUSION_START, updated))
                if found_end >= 0:
                    out_lines.extend(lines[i + 1 : found_end + 1])
                    i = found_end + 1
                else:
                    i += 1
                continue

            updated["active"] = False
            updated["restored_at"] = use_date
            updated["restore_reason"] = clean_reason if clean_reason else str(updated.get("restore_reason") or "")
            found_meta = updated
            activated_metas.append(updated)
            changed = True

            if found_end >= 0:
                body_lines = list(lines[i + 1 : found_end])
                restore_note = f"  - restored: {use_date}" + (f" ({clean_reason})" if clean_reason else "")
                body_lines.append(restore_note)
                out_lines.append(S.render_exclusion_block(updated, body_lines))
                i = found_end + 1
            else:
                # Malformed unclosed block: ONLY update header line, never swallow following lines!
                out_lines.append(S.meta_line(S.EXCLUSION_START, updated))
                i += 1

        if found_meta is None:
            # Support reversible unexclude of legacy plain-text `legacy-*` entries in place.
            legacy_hits = [
                leg for leg in S.iter_legacy_exclusions(raw_text)
                if leg["id"] == target_id
            ]
            if not legacy_hits:
                raise KnowledgeError("exclusion id not found: " + target_id)
            leg = legacy_hits[0]
            converted_meta: dict[str, Any] = {
                "id": target_id,
                "kind": "reject_noise",
                "excluded_at": leg["excluded_at"],
                "target": S.sanitize_comment_text(leg["target"]),
                "sources": list(leg["sources"]),
                "active": False,
                "reason": S.sanitize_comment_text(leg["reason"], root),
                "legacy_converted": True,
                "restored_at": use_date,
                "restore_reason": clean_reason,
            }
            restore_note = f"  - restored: {use_date}" + (f" ({clean_reason})" if clean_reason else "")
            body_lines = list(leg["raw_lines"]) + [restore_note]
            replacement_block = S.render_exclusion_block(converted_meta, body_lines)
            new_lines = lines[: leg["start_line"]] + [replacement_block] + lines[leg["end_line"] :]
            S.atomic_write(fpath, "\n".join(new_lines) + "\n")
            found_meta = converted_meta
            legacy_converted = True
            changed = True
        elif changed:
            # Restore deferred hypothesis BEFORE marking inactive on disk:
            # crash-safe on retry AND prevents re-running unexclude on an already-inactive
            # record from resurrecting a hypothesis that was later rejected or promoted.
            for active_meta in activated_metas:
                did_restore, rid = _restore_deferred_hypothesis_unlocked(
                    kdir, use_lang, active_meta, use_date
                )
                if did_restore:
                    restored_hypo = True
                    restored_hypo_id = rid
            S.atomic_write(fpath, "\n".join(out_lines) + "\n")

    return {
        "status": "restored" if changed else "unchanged",
        "id": target_id,
        "active": False,
        "target": str(found_meta.get("target") or ""),
        "sources": list(found_meta.get("sources") or []),
        "restored_at": str(found_meta.get("restored_at") or ""),
        "restore_reason": str(found_meta.get("restore_reason") or ""),
        "restored_hypothesis": restored_hypo,
        "restored_hypothesis_id": restored_hypo_id,
        "legacy_converted": legacy_converted,
        "feedback_path": str(fpath),
    }


def set_pin(
    page: str,
    *,
    pinned: bool,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Toggle `pinned` on a formal cognition page (refuses pinning `superseded` pages)."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)

    with cognition_lock(root):
        page_path, page_rel = resolve_formal_page(kdir, use_lang, page)
        raw_meta, body = S.parse_page(S.read(page_path))
        meta = S.normalize_page_meta(raw_meta)
        if pinned and meta["authority"] == "superseded":
            raise KnowledgeError("cannot pin a superseded page: " + page_rel)
        prev_pinned = bool(meta["pinned"])
        meta["pinned"] = bool(pinned)
        if prev_pinned != bool(pinned):
            S.atomic_write(page_path, S.render_page(meta, body))

    brief_res = sync_pinned_brief(repo_root=root, vault=vault, lang=use_lang)
    return {
        "status": "pinned" if pinned else "unpinned",
        "page": page_rel,
        "previous_pinned": prev_pinned,
        "pinned": bool(pinned),
        "authority": meta["authority"],
        "brief_path": brief_res["path"],
        "brief_asset_error": brief_res.get("asset_error"),
    }


def list_cognition(
    *,
    authority: str | None = None,
    pinned_only: bool = False,
    include_superseded: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Read-only authority-partitioned listing of formal cognition pages."""
    if authority is not None:
        auth_filter = str(authority).strip().lower()
        if auth_filter not in VALID_AUTHORITIES:
            raise KnowledgeError(
                f"invalid authority {authority!r}; expected one of: {', '.join(VALID_AUTHORITIES)}"
            )
    else:
        auth_filter = None

    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    pages = S.list_pages(kdir, use_lang)

    counts: dict[str, int] = {
        "total": len(pages),
        "active": 0,
        "verified": 0,
        "confirmed": 0,
        "needs_review": 0,
        "auto": 0,
        "superseded": 0,
        "pinned": 0,
    }
    confirmed_and_verified: list[dict[str, Any]] = []
    needs_review: list[dict[str, Any]] = []
    auto_items: list[dict[str, Any]] = []
    superseded_items: list[dict[str, Any]] = []

    show_superseded = include_superseded or auth_filter == "superseded"

    for p in pages:
        meta = S.normalize_page_meta(p.get("meta"))
        auth = meta["authority"]
        is_pinned = bool(meta["pinned"])
        counts[auth] = counts.get(auth, 0) + 1
        if auth != "superseded":
            counts["active"] += 1
        if is_pinned:
            counts["pinned"] += 1

        if auth_filter is not None and auth != auth_filter:
            continue
        if auth == "superseded" and not show_superseded:
            continue
        if pinned_only and not is_pinned:
            continue

        summary = S.extract_page_summary(p["body"], fallback_title=Path(p["path"]).stem)
        rec: dict[str, Any] = {
            "path": p["path"],
            "title": summary["title"],
            "judgment": summary["judgment"],
            "authority": auth,
            "pinned": is_pinned,
            "confirmations_count": len(meta.get("confirmations") or []),
            "feedback_count": len(meta.get("feedback") or []),
            "topics": S.normalize_str_list(meta.get("topics")),
            "sources": list(meta.get("sources") or []),
        }
        if meta.get("superseded_by"):
            rec["superseded_by"] = str(meta["superseded_by"])
        if meta.get("superseded_at"):
            rec["superseded_at"] = str(meta["superseded_at"])
        if meta.get("superseded_reason"):
            rec["superseded_reason"] = str(meta["superseded_reason"])

        if auth in {"verified", "confirmed"}:
            confirmed_and_verified.append(rec)
        elif auth == "needs_review":
            needs_review.append(rec)
        elif auth == "auto":
            auto_items.append(rec)
        else:
            superseded_items.append(rec)

    confirmed_and_verified.sort(
        key=lambda r: (-int(r["pinned"]), _AUTHORITY_ORDER[r["authority"]], r["path"])
    )
    needs_review.sort(key=lambda r: (-int(r["pinned"]), r["path"]))
    auto_items.sort(key=lambda r: (-int(r["pinned"]), r["path"]))
    superseded_items.sort(key=lambda r: r["path"])

    return {
        "knowledge_dir": str(kdir),
        "lang": use_lang,
        "counts": counts,
        "confirmed_and_verified": confirmed_and_verified,
        "needs_review": needs_review,
        "auto": auto_items,
        "superseded": superseded_items,
    }


def _one_line(text: str, width: int = 140) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    return flat[: max(1, width - 3)].rstrip() + "..."


def _is_within_root(path: Path, parent: Path) -> bool:
    try:
        resolved = path.resolve()
        parent_resolved = parent.resolve()
    except OSError:
        return False
    try:
        resolved.relative_to(parent_resolved)
        return True
    except ValueError:
        pass
    # Filesystem-identity check (handles case-insensitive macOS APFS / exFAT paths like `VAULT/`).
    if parent_resolved.exists():
        for anc in (resolved, *resolved.parents):
            if not anc.exists():
                continue
            try:
                if os.path.samefile(anc, parent_resolved):
                    return True
            except OSError:
                continue
    return False


def _validate_brief_out_path(target: Path, root: Path, kdir: Path, vault: Path | None) -> Path:
    """Reject writing derived brief files into `vault/` or through symlinks."""
    if target.is_symlink():
        raise KnowledgeError("brief --out must not be a symlink: " + str(target))
    for anc in target.parents:
        if anc.is_symlink():
            # Allow OS-level temp root symlinks like /var -> /private/var only if resolved target stays outside vault.
            break
    resolved = target.resolve()
    forbidden: list[Path] = [kdir.resolve(), (root / "vault").resolve()]
    if vault is not None:
        forbidden.append(vault.resolve())
    try:
        from lever_secondbrain.runtime.paths import vault_dir as resolve_vault_dir

        forbidden.append(resolve_vault_dir(root, vault).resolve())
    except Exception:
        pass
    for bad_root in forbidden:
        if _is_within_root(resolved, bad_root):
            raise KnowledgeError(
                "brief --out must stay outside vault/ and cognition directory: " + str(target)
            )
    return target


def sync_pinned_brief(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    out_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Compile read-only projection `.runtime/state/pinned-brief.md` (never mutates `vault/`)."""
    root = repo_root_of(repo_root)
    kdir = S.knowledge_dir(root, vault)
    use_lang = S.detect_lang(kdir, lang)
    target = Path(out_path) if out_path is not None else pinned_brief_path(root)
    _validate_brief_out_path(target, root, kdir, vault)

    with brief_lock(root):
        pages = S.list_pages(kdir, use_lang)

        pinned_pages: list[dict[str, Any]] = []
        needs_review_pages: list[dict[str, Any]] = []
        for p in pages:
            meta = S.normalize_page_meta(p.get("meta"))
            auth = meta["authority"]
            summary = S.extract_page_summary(p["body"], fallback_title=Path(p["path"]).stem)
            entry = {
                "path": p["path"],
                "title": summary["title"],
                "judgment": _one_line(summary["judgment"]),
                "authority": auth,
                "pinned": bool(meta["pinned"]),
            }
            if auth == "needs_review":
                needs_review_pages.append(entry)
            if meta["pinned"] and auth != "superseded":
                pinned_pages.append(entry)

        pinned_pages.sort(key=lambda r: (_AUTHORITY_ORDER.get(r["authority"], 9), r["path"]))
        needs_review_pages.sort(key=lambda r: r["path"])

        review_proposals = parse_review_queue(S.read(S.review_queue_path(kdir, use_lang)))

        pinned_assets: list[dict[str, Any]] = []
        asset_error: str | None = None
        try:
            from lever_secondbrain.assets import registry as asset_registry

            asset_rep = asset_registry.list_assets(
                include_retired=False,
                pinned_only=True,
                repo_root=root,
                vault=vault,
            )
            pinned_assets = [
                a for a in (asset_rep.get("assets") or [])
                if a.get("pinned") and a.get("status") not in ("retired", "superseded")
            ]
        except Exception as exc:
            pinned_assets = []
            asset_error = S.sanitize_comment_text(str(exc), root) or exc.__class__.__name__

        now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        error_flag = " | asset_error: true" if asset_error else ""
        header_comment = (
            f"<!-- sb-pinned-brief: v1 | updated_at: {now_iso}"
            f" | pinned_pages: {len(pinned_pages)}"
            f" | pinned_assets: {len(pinned_assets)}"
            f" | needs_review: {len(needs_review_pages)}"
            f" | review_queue: {len(review_proposals)}{error_flag} -->"
        )

        if use_lang == "zh":
            lines = [
                "# \u7f6e\u9876\u4e0e\u5f85\u590d\u6838\u6781\u7b80\u6295\u5f71\uff08\u81ea\u52a8\u6d3e\u751f\uff0c\u53ea\u8bfb\uff09",
                header_comment,
                "",
                "## \u7f6e\u9876\u8ba4\u77e5\u9875",
                "",
            ]
            if not pinned_pages:
                lines.append("- \uff08\u6682\u65e0\u7f6e\u9876\u8ba4\u77e5\u9875\uff09")
            else:
                for r in pinned_pages:
                    tail = f" \u2014 {r['judgment']}" if r["judgment"] else ""
                    lines.append(f"- [{r['authority']}] {S.BT}{r['path']}{S.BT} ({r['title']}){tail}")

            lines.extend(["", "## \u7f6e\u9876\u5916\u90e8\u8d44\u4ea7", ""])
            if asset_error:
                lines.append(
                    f"- [\u9519\u8bef] \u8d44\u4ea7\u6ce8\u518c\u8868\u4e0d\u53ef\u7528\uff1a{_one_line(asset_error, 160)}"
                )
            elif not pinned_assets:
                lines.append("- \uff08\u6682\u65e0\u7f6e\u9876\u5916\u90e8\u8d44\u4ea7\uff09")
            else:
                for a in pinned_assets:
                    lines.append(
                        f"- [{a['status']}] {S.BT}{a['id']}{S.BT} {a['title']} ({a['category']}) -> {S.BT}{a['uri']}{S.BT}"
                    )

            lines.extend([
                "",
                "## \u5f85\u590d\u6838\u6982\u89c8",
                "",
                f"- \u5f85\u590d\u6838\u8ba4\u77e5\u9875 (`needs_review`): {len(needs_review_pages)}",
                f"- AI \u4fee\u8ba2\u5efa\u8bae\u961f\u5217 (`review-queue`): {len(review_proposals)}",
            ])
            for r in needs_review_pages:
                lines.append(f"  - [needs_review] {S.BT}{r['path']}{S.BT} ({r['title']})")
        else:
            lines = [
                "# Pinned & Review Brief (Derived, Read-Only)",
                header_comment,
                "",
                "## Pinned Cognition Pages",
                "",
            ]
            if not pinned_pages:
                lines.append("- (no pinned cognition pages)")
            else:
                for r in pinned_pages:
                    tail = f" -- {r['judgment']}" if r["judgment"] else ""
                    lines.append(f"- [{r['authority']}] {S.BT}{r['path']}{S.BT} ({r['title']}){tail}")

            lines.extend(["", "## Pinned External Assets", ""])
            if asset_error:
                lines.append(
                    f"- [error] Asset registry unavailable: {_one_line(asset_error, 160)}"
                )
            elif not pinned_assets:
                lines.append("- (no pinned external assets)")
            else:
                for a in pinned_assets:
                    lines.append(
                        f"- [{a['status']}] {S.BT}{a['id']}{S.BT} {a['title']} ({a['category']}) -> {S.BT}{a['uri']}{S.BT}"
                    )

            lines.extend([
                "",
                "## Review Overview",
                "",
                f"- Pages marked `needs_review`: {len(needs_review_pages)}",
                f"- Pending AI proposals in `review-queue`: {len(review_proposals)}",
            ])
            for r in needs_review_pages:
                lines.append(f"  - [needs_review] {S.BT}{r['path']}{S.BT} ({r['title']})")

        rendered = "\n".join(lines) + "\n"
        if not dry_run:
            S.atomic_write(target, rendered)

    return {
        "status": "dry_run" if dry_run else "updated",
        "path": str(target),
        "lang": use_lang,
        "pinned_pages_count": len(pinned_pages),
        "pinned_assets_count": len(pinned_assets),
        "needs_review_count": len(needs_review_pages),
        "review_queue_count": len(review_proposals),
        "asset_error": asset_error,
        "content": rendered,
        "dry_run": dry_run,
    }
