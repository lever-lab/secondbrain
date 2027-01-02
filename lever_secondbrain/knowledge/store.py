"""Personal Cognition runtime (`02-spaces/cognition/`).

Hard standards (2026-12-26 redesign):
  * reads `01-memory/` directly, never a Layer 02 daily digest
  * four admission gates: user attribution, event-independence, non-safeguard
    separation, falsifiability (premises + boundary/counterexample)
  * maturity dual-track: a formal page with all four elements, or the
    `hypothesis-pool.md` (localized zh pool) pool
  * strictly one core judgment per formal page
  * 0..N items, no quota, no fixed expiry / TTL

Only stdlib, Python 3.9+.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from lever_secondbrain.runtime.paths import cognition_dir, repo_root_of
from lever_secondbrain.runtime.privacy import (
    personal_markers,
    redact,
    sensitive_kinds,
)

PRIMARY_ROLES = {"user", "note"}
CONTEXT_ROLES = {"assistant"}
SOURCE_ROLES = {"user", "assistant", "note"}
# quota-ok: per-entry memory projection window for primary user/note text
MAX_ENTRY_CHARS = 2000
# quota-ok: bounded short context snippet for adjacent assistant replies
MAX_ASSISTANT_CONTEXT_CHARS = 400

POOL_NAMES = (
    "hypothesis-pool.md",
    "\u5f85\u9a8c\u5047\u8bbe\u6c60.md",
    "thought-incubator.md",
    "\u5ff5\u5934\u5b75\u5316\u6c60.md",
)
FEEDBACK_NAMES = ("extraction-feedback.md", "\u63d0\u70bc\u6392\u9664\u4e0e\u504f\u597d.md")
FORMAL_NAMES = ("formal", "\u6b63\u5f0f\u8ba4\u77e5")
MOC_NAMES = ("topic-index.md", "\u4e3b\u9898\u7d22\u5f15.md")
REVIEW_QUEUE_NAMES = ("review-queue.md", "\u5f85\u590d\u6838\u5efa\u8bae.md")
BT = chr(96)

ITEM_START = "<!-- sb-c item:"
BLOCK_END = "<!-- /sb-c -->"
PAGE_START = "<!-- sb-c page:"
EXCLUSION_START = "<!-- sb-c exclusion:"
REVIEW_START = "<!-- sb-c review:"

VALID_AUTHORITIES: tuple[str, ...] = ("auto", "confirmed", "verified", "needs_review", "superseded")
PROTECTED_AUTHORITIES: frozenset[str] = frozenset({"confirmed", "verified"})
VALID_EXCLUSION_KINDS: tuple[str, ...] = ("reject_noise", "defer")


class KnowledgeError(RuntimeError):
    pass


def knowledge_dir(repo_root: Path, vault: Path | None = None) -> Path:
    return cognition_dir(repo_root, vault)


def detect_lang(kdir: Path, requested: str | None = None) -> str:
    if requested in {"zh", "en"}:
        return requested
    return "zh" if not kdir.name.isascii() else "en"


def _pick(kdir: Path, names: tuple, lang: str) -> Path:
    for name in names:
        if (kdir / name).exists():
            return kdir / name
    return kdir / (names[1] if lang == "zh" else names[0])


def incubator_path(kdir: Path, lang: str) -> Path:
    return _pick(kdir, POOL_NAMES, lang)


def feedback_path(kdir: Path, lang: str) -> Path:
    return _pick(kdir, FEEDBACK_NAMES, lang)


def formal_dir(kdir: Path, lang: str) -> Path:
    return _pick(kdir, FORMAL_NAMES, lang)


def moc_path(kdir: Path, lang: str) -> Path:
    return _pick(kdir, MOC_NAMES, lang)


def review_queue_path(kdir: Path, lang: str) -> Path:
    return _pick(kdir, REVIEW_QUEUE_NAMES, lang)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = text if text.endswith("\n") else text + "\n"
    try:
        target_mode = path.stat().st_mode & 0o777
    except OSError:
        target_mode = 0o644
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix="." + path.name + ".",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def today() -> str:
    return dt.date.today().isoformat()


def _headers(lang: str) -> dict:
    if lang == "zh":
        return {
            "pool": ("# \u5f85\u9a8c\u5047\u8bbe\u6c60\n\n"
                     "\u534a\u6210\u54c1\u5224\u65ad\u4e0e\u5c1a\u672a\u9a8c\u8bc1\u7684\u5047\u8bbe\u5148\u653e\u5728\u8fd9\u91cc\uff1b"
                     "\u6b63\u5f0f\u8ba4\u77e5\u5728 `\u6b63\u5f0f\u8ba4\u77e5/`\uff0c\u6bcf\u9875\u4e25\u683c\u53ea\u5199\u4e00\u4e2a\u6838\u5fc3\u5224\u65ad\u3002"
                     "\u6ca1\u6709 30 \u5929\u56fa\u5b9a\u671f\u9650\u3002\n"),
            "feedback": ("# \u63d0\u70bc\u6392\u9664\u4e0e\u504f\u597d\n\n"
                         "\u8bb0\u5f55\u88ab\u79fb\u9664\u7684\u5047\u8bbe\u4e0e\u8ba4\u77e5\u9875\u53ca\u539f\u56e0\u3002"
                         "\u6bcf\u6b21\u63d0\u70bc\u524d\u5148\u8bfb\u672c\u6587\u4ef6\u3002\n"),
            "review_queue": ("# \u5f85\u590d\u6838\u5efa\u8bae\n\n"
                             "\u8bb0\u5f55 AI \u9488\u5bf9\u5df2\u786e\u8ba4\uff08`confirmed`/`verified`\uff09\u6b63\u5f0f\u8ba4\u77e5\u9875\u63d0\u51fa\u7684\u4fee\u8ba2\u5efa\u8bae\uff1b"
                             "\u7edd\u4e0d\u81ea\u52a8\u8986\u5199\u539f\u9875\uff0c\u9700\u4eba\u5de5\u590d\u6838\u540e\u5904\u7406\u3002\n"),
        }
    return {
        "pool": ("# Hypothesis Pool\n\n"
                 "Half-formed judgments and unverified hypotheses wait here. Formal pages live in `formal/`, "
                 "strictly one core judgment per page. There is no fixed 30-day expiry.\n"),
        "feedback": ("# Extraction Feedback\n\n"
                     "Removed hypotheses and pages with their reasons. Every extraction reads this file first.\n"),
        "review_queue": ("# Pending Review Proposals\n\n"
                         "AI revision proposals targeting human-confirmed (`confirmed`/`verified`) formal pages. "
                         "Original pages are never overwritten automatically; review manually before applying.\n"),
    }


def init_layout(repo_root: Path | None = None, vault: Path | None = None, lang: str | None = None,
                category_names: list[str] | None = None) -> dict:
    root = repo_root_of(repo_root)
    kdir = knowledge_dir(root, vault)
    use_lang = detect_lang(kdir, lang)
    created: list[str] = []
    kdir.mkdir(parents=True, exist_ok=True)
    fdir = formal_dir(kdir, use_lang)
    if not fdir.is_dir():
        fdir.mkdir(parents=True)
        created.append(str(fdir))
    heads = _headers(use_lang)
    for path, key in ((incubator_path(kdir, use_lang), "pool"), (feedback_path(kdir, use_lang), "feedback")):
        if not path.exists():
            atomic_write(path, heads[key])
            created.append(str(path))
    from lever_secondbrain.runtime.paths import knowledge_space_dir

    wdir = knowledge_space_dir(root, vault)
    if not wdir.is_dir():
        wdir.mkdir(parents=True)
        created.append(str(wdir))
    for name in category_names or []:
        clean = str(name).strip()
        if not clean or "/" in clean or clean.startswith("."):
            continue
        target = wdir / clean
        if not target.is_dir():
            target.mkdir(parents=True)
            created.append(str(target))
    return {"knowledge_dir": str(kdir), "lang": use_lang, "created": created, "formal_dir": str(fdir),
            "domain_knowledge_dir": str(wdir)}


# PII redaction and personal-marker helpers are imported from lever_secondbrain.runtime.privacy.


def sanitize_comment_text(value: object, repo_root: Path | None = None) -> str:
    """Redact PII (when repo_root is provided), flatten line breaks, and strip HTML comment markers."""
    text = str(value or "")
    if repo_root is not None:
        text = redact(text, repo_root)
    text = text.replace("\u2028", " ").replace("\u2029", " ").replace("\x85", " ")
    text = " ".join(text.splitlines()).strip()
    while "-->" in text or "<!--" in text:
        text = text.replace("-->", "").replace("<!--", "")
    return " ".join(text.split())


def meta_line(prefix: str, meta: dict) -> str:
    payload = (
        json.dumps(meta, ensure_ascii=False, sort_keys=True)
        .replace("-->", "--\\u003e")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\x85", "\\u0085")
    )
    return prefix + " " + payload + " -->"


def parse_meta(line: str, prefix: str) -> dict | None:
    line = line.strip()
    if not line.startswith(prefix) or not line.endswith("-->"):
        return None
    try:
        data = json.loads(line[len(prefix):-3].strip())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def normalize_page_meta(meta: dict | None) -> dict:
    """Normalize formal page metadata with backward-compatible authority defaults."""
    out = dict(meta or {})
    raw_auth = str(out.get("authority") or "").strip().lower()
    authority = raw_auth if raw_auth in VALID_AUTHORITIES else "auto"
    out["authority"] = authority
    out["pinned"] = False if authority == "superseded" else bool(out.get("pinned", False))
    raw_confs = out.get("confirmations")
    out["confirmations"] = [dict(c) for c in raw_confs if isinstance(c, dict)] if isinstance(raw_confs, list) else []
    raw_fb = out.get("feedback")
    out["feedback"] = [dict(f) for f in raw_fb if isinstance(f, dict)] if isinstance(raw_fb, list) else []
    return out


def parse_items(text: str) -> tuple[str, list[dict]]:
    """Parse either the new sb-c pool blocks or legacy sb-k incubator blocks."""
    lines = text.splitlines()
    header: list[str] = []
    items: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        meta = parse_meta(line, ITEM_START)
        legacy = False
        if meta is None:
            meta = parse_meta(line, "<!-- sb-k item:")
            legacy = meta is not None
        if meta is None:
            if not items:
                header.append(line)
            i += 1
            continue
        body: list[str] = []
        i += 1
        while i < len(lines) and lines[i].strip() != BLOCK_END:
            body.append(lines[i])
            i += 1
        i += 1
        if legacy:
            meta.setdefault("via", "legacy-incubator")
        meta["body"] = "\n".join(body).strip()
        items.append(meta)
    return "\n".join(header).rstrip() + "\n", items


def render_items(header: str, items: list[dict]) -> str:
    parts = [header.rstrip() + "\n"]
    for item in items:
        meta = {k: v for k, v in item.items() if k != "body"}
        parts.append("\n" + meta_line(ITEM_START, meta) + "\n" + item.get("body", "").strip()
                     + "\n" + BLOCK_END + "\n")
    return "".join(parts)


def new_item_id(text: str, date: str) -> str:
    return "h-" + date.replace("-", "") + "-" + hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:8]


def all_memory(repo_root: Path, vault: Path | None) -> list:
    from lever_secondbrain.query import reader
    from lever_secondbrain.runtime.paths import memory_dir

    mdir = memory_dir(repo_root, vault)
    hits = []
    if mdir.is_dir():
        for md in reader.iter_memory_files(mdir):
            hits.extend(reader._parse_file(md, mdir))
    return hits


def strip_meta(content: str) -> str:
    lines = content.splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def find_entry(coordinate: str, repo_root: Path, vault: Path | None):
    if not isinstance(coordinate, str) or "#" not in coordinate:
        return None
    rel_path, entry_id = coordinate.split("#", 1)
    if not rel_path or not entry_id:
        return None
    from lever_secondbrain.query import reader

    if vault is None:
        return reader.get_by_coordinate(coordinate, repo_root=repo_root)

    from lever_secondbrain.runtime.paths import memory_dir
    from lever_secondbrain.runtime.planes import is_entry_suppressed, load_suppressed_entries
    from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path

    rel = Path(rel_path)
    if rel.is_absolute():
        return None
    mdir = memory_dir(repo_root, vault).resolve()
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
    suppressed = load_suppressed_entries(repo_root)
    if is_entry_suppressed(entry_id, coordinate, suppressed):
        return None
    for hit in reader._parse_file(target, mdir, suppressed=suppressed):
        if hit.entry_id == entry_id:
            if has_stop_marker(hit.content):
                return None
            return hit
    return None


def capture_thought(
    text: str | None = None,
    coordinate: str | None = None,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    source: str = "quick-note",
    dry_run: bool = False,
) -> dict:
    """Place a casually noted judgment or hypothesis in the pool right away."""
    root = repo_root_of(repo_root)
    if vault is not None and text and not coordinate:
        raise KnowledgeError("capture with --vault requires --coordinate of an existing 01-memory entry")
    if not (text and text.strip()) and not coordinate:
        raise KnowledgeError("capture needs thought text or --coordinate")
    if coordinate:
        hit = find_entry(coordinate, root, vault)
        if hit is None:
            raise KnowledgeError("coordinate not found in 01-memory: " + coordinate)
        body = text.strip() if text and text.strip() else strip_meta(hit.content)
        note_status = "existing"
        date = hit.date or today()
    elif dry_run:
        body = (text or "").strip()
        note_status = "dry_run"
        date = today()
    else:
        from lever_secondbrain.capture.adapters.note import capture_note

        result = capture_note(text or "", source=source, repo_root=root)
        coordinate = result.coordinate
        note_status = result.status
        body = (text or "").strip()
        date = today()
    kinds = sensitive_kinds(body, root)
    if kinds:
        raise KnowledgeError("thought looks sensitive (" + ", ".join(kinds) + "); kept in 01-memory, not placed in cognition")

    if dry_run:
        return {
            "status": "dry_run",
            "kind": "thought",
            "coordinate": coordinate,
            "source": source,
            "dry_run": True,
        }

    from . import governance as G

    with G.cognition_lock(root):
        init_layout(root, vault, lang)
        kdir = knowledge_dir(root, vault)
        use_lang = detect_lang(kdir, lang)
        ipath = incubator_path(kdir, use_lang)
        header, items = parse_items(read(ipath))
        for item in items:
            if coordinate in (item.get("sources") or []):
                return {"status": "duplicate", "id": item.get("id"), "note": note_status,
                        "coordinate": coordinate, "incubator": str(ipath)}
        item_id = new_item_id(body + str(coordinate), date)
        items.append({"id": item_id, "captured": date, "via": "instant-capture",
                      "sources": [coordinate], "body": body})
        atomic_write(ipath, render_items(header, items))
        return {"status": "captured", "id": item_id, "note": note_status, "coordinate": coordinate,
                "incubator": str(ipath)}


def parse_page(text: str) -> tuple[dict, str]:
    lines = text.splitlines()
    if lines:
        meta = parse_meta(lines[0], PAGE_START)
        if meta is not None:
            return meta, "\n".join(lines[1:]).strip() + "\n"
    return {}, text


def render_page(meta: dict, body: str) -> str:
    return meta_line(PAGE_START, meta) + "\n" + body.strip() + "\n"


_LEGACY_EXCLUSION_RE = re.compile(
    r"^-\s*(\d{4}-\d{2}-\d{2})\s+(removed|dropped)\s+(\w+)\s+" + BT + r"([^" + BT + r"]+)" + BT + r"\s*$"
)
_BACKTICK_TOKEN_RE = re.compile(BT + r"([^" + BT + r"]+)" + BT)


def _split_structured_blocks(text: str, prefix: str) -> tuple[list[dict], list[tuple[int, str]]]:
    """Extract structured `<!-- sb-c <kind>: {...} --> ... <!-- /sb-c -->` blocks and outside lines.

    If a structured header lacks a matching `<!-- /sb-c -->` terminator before the next
    structured header or EOF, only the header line itself is consumed so following legacy
    plain-text lines are never swallowed.
    """
    lines = (text or "").splitlines()
    blocks: list[dict] = []
    outside_lines: list[tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        meta = parse_meta(line, prefix)
        if meta is None:
            outside_lines.append((i, line))
            i += 1
            continue
        start_idx = i
        scan = i + 1
        found_end = -1
        while scan < n:
            if lines[scan].strip() == BLOCK_END:
                found_end = scan
                break
            if parse_meta(lines[scan], prefix) is not None:
                break
            scan += 1
        if found_end >= 0:
            body_lines = lines[start_idx + 1 : found_end]
            blocks.append({
                "meta": meta,
                "body": "\n".join(body_lines).strip(),
                "start_line": start_idx,
                "end_line": found_end + 1,
                "closed": True,
            })
            i = found_end + 1
        else:
            blocks.append({
                "meta": meta,
                "body": "",
                "start_line": start_idx,
                "end_line": start_idx + 1,
                "closed": False,
            })
            i = start_idx + 1
    return blocks, outside_lines


def iter_legacy_exclusions(feedback_text: str) -> list[dict]:
    """Return parsed legacy plain-text removal entries with original line spans."""
    _blocks, outside = _split_structured_blocks(feedback_text, EXCLUSION_START)
    results: list[dict] = []
    i = 0
    n = len(outside)
    while i < n:
        start_lineno, line_text = outside[i]
        m = _LEGACY_EXCLUSION_RE.match(line_text.strip())
        if not m:
            i += 1
            continue
        date_str, action_word, target_kind, target_str = m.groups()
        reason_str = ""
        sources: list[str] = []
        end_lineno = start_lineno + 1
        raw_lines = [line_text]
        i += 1
        while i < n:
            sub_lineno, sub_text = outside[i]
            if sub_lineno != end_lineno:
                break
            if not (sub_text.startswith("  ") or sub_text.startswith("\t")):
                break
            raw_lines.append(sub_text)
            end_lineno = sub_lineno + 1
            sub = sub_text.strip()
            if sub.startswith("- reason:"):
                reason_str = sub[len("- reason:"):].strip()
            elif sub.startswith("- sources:"):
                sources = merge_sources(sources, _BACKTICK_TOKEN_RE.findall(sub))
            i += 1
        if action_word == "removed":
            lid = "legacy-" + hashlib.sha1(
                (date_str + "|" + target_str + "|" + ",".join(sources)).encode("utf-8")
            ).hexdigest()[:8]
            results.append({
                "id": lid,
                "kind": "reject_noise",
                "excluded_at": date_str,
                "target": target_str,
                "target_kind": target_kind,
                "sources": sources,
                "active": True,
                "reason": reason_str,
                "legacy": True,
                "start_line": start_lineno,
                "end_line": end_lineno,
                "raw_lines": raw_lines,
            })
    return results


def parse_exclusions(feedback_text: str) -> list[dict]:
    """Parse structured `<!-- sb-c exclusion: {...} -->` blocks and legacy exclusion lines."""
    blocks, _outside = _split_structured_blocks(feedback_text, EXCLUSION_START)
    out: list[dict] = []
    for blk in blocks:
        raw = dict(blk["meta"])
        kind = str(raw.get("kind") or "reject_noise").strip().lower()
        if kind not in VALID_EXCLUSION_KINDS:
            kind = "reject_noise"
        sources = merge_sources([], raw.get("sources") if isinstance(raw.get("sources"), list) else [])
        entry: dict = {
            "id": str(raw.get("id") or "").strip(),
            "kind": kind,
            "excluded_at": str(raw.get("excluded_at") or "").strip(),
            "target": str(raw.get("target") or "").strip(),
            "sources": sources,
            "active": bool(raw.get("active", True)),
            "reason": str(raw.get("reason") or "").strip(),
            "legacy": False,
        }
        if raw.get("restored_at"):
            entry["restored_at"] = str(raw.get("restored_at"))
        if raw.get("restore_reason"):
            entry["restore_reason"] = str(raw.get("restore_reason"))
        if isinstance(raw.get("deferred_item"), dict):
            entry["deferred_item"] = dict(raw["deferred_item"])
        out.append(entry)

    for leg in iter_legacy_exclusions(feedback_text):
        out.append({
            "id": leg["id"],
            "kind": leg["kind"],
            "excluded_at": leg["excluded_at"],
            "target": leg["target"],
            "sources": leg["sources"],
            "active": True,
            "reason": leg["reason"],
            "legacy": True,
        })
    return out


def legacy_feedback_outside_structured(feedback_text: str) -> str:
    """Return only the text outside structured `<!-- sb-c exclusion: ... -->` blocks."""
    _blocks, outside = _split_structured_blocks(feedback_text, EXCLUSION_START)
    return "\n".join(line for _idx, line in outside)


def _sanitize_block_line(line: str) -> str:
    """Flatten line breaks and strip HTML comment delimiters while preserving leading indent."""
    raw = str(line or "")
    indent = raw[: len(raw) - len(raw.lstrip(" "))]
    cleaned = sanitize_comment_text(raw)
    return (indent + cleaned) if cleaned else ""


def render_exclusion_block(meta: dict, body_lines: list[str]) -> str:
    safe_lines = [
        _sanitize_block_line(line)
        for line in (body_lines or [])
        if line is not None
    ]
    clean_body = "\n".join(line for line in safe_lines if line.strip()).strip()
    return meta_line(EXCLUSION_START, meta) + "\n" + clean_body + "\n" + BLOCK_END


def parse_review_queue(text: str) -> list[dict]:
    """Parse structured `<!-- sb-c review: {...} -->` proposals from review-queue.md."""
    blocks, _outside = _split_structured_blocks(text, REVIEW_START)
    return [dict(blk["meta"]) for blk in blocks]


def render_review_block(proposal: dict, lang: str) -> str:
    safe_proposal = dict(proposal)
    for key in ("id", "page", "authority", "previously", "reason", "now", "judgment", "premises", "boundary", "proposed_at"):
        if key in safe_proposal:
            safe_proposal[key] = sanitize_comment_text(safe_proposal.get(key, ""))
    srcs = [sanitize_comment_text(s) for s in (safe_proposal.get("sources") or []) if sanitize_comment_text(s)]
    safe_proposal["sources"] = srcs
    src_text = ", ".join(BT + s + BT for s in srcs) if srcs else "(none)"
    lines = [
        "- " + str(safe_proposal.get("proposed_at") or "")
        + " " + BT + str(safe_proposal.get("id") or "") + BT
        + " -> " + BT + str(safe_proposal.get("page") or "") + BT
        + " [" + str(safe_proposal.get("authority") or "confirmed") + "]",
        "  - previously: " + str(safe_proposal.get("previously") or ""),
        "  - reason: " + str(safe_proposal.get("reason") or ""),
        "  - now: " + str(safe_proposal.get("now") or ""),
    ]
    if safe_proposal.get("judgment"):
        lines.append("  - judgment: " + str(safe_proposal["judgment"]))
    if safe_proposal.get("premises"):
        lines.append("  - premises: " + str(safe_proposal["premises"]))
    if safe_proposal.get("boundary"):
        lines.append("  - boundary: " + str(safe_proposal["boundary"]))
    lines.append("  - sources: " + src_text)
    return meta_line(REVIEW_START, safe_proposal) + "\n" + "\n".join(lines) + "\n" + BLOCK_END


def list_pages(kdir: Path, lang: str | None = None) -> list[dict]:
    use_lang = detect_lang(kdir, lang)
    fdir = formal_dir(kdir, use_lang)
    pages = []
    if not fdir.is_dir():
        return pages
    for md in sorted(fdir.glob("*.md")):
        meta, body = parse_page(read(md))
        pages.append({"path": fdir.name + "/" + md.name, "category": fdir.name,
                      "meta": meta, "body": body})
    return pages


def slug(title: str) -> str:
    text = re.sub(r"[\s/\\:\x00-\x1f]+", "-", (title or "").strip()).strip("-.")
    text = re.sub(r"[\[\]#|^<>?*\"'" + BT + r"]", "", text)
    return text[:60] or "topic"


def sources_line(sources: list[str], lang: str) -> str:
    label = "\u6765\u6e90" if lang == "zh" else "Sources"
    return "- " + label + ": " + ", ".join(BT + s + BT for s in sources)


def page_body(title: str, judgment: str, premises: str, boundary: str,
              sources: list[str], lang: str) -> str:
    if lang == "zh":
        labels = ("\u6838\u5fc3\u5224\u65ad", "\u6210\u7acb\u524d\u63d0", "\u8fb9\u754c\u4e0e\u53cd\u4f8b")
    else:
        labels = ("Core judgment", "Premises", "Boundary and counterexample")
    parts = [
        "# " + title.strip(),
        "",
        "**" + labels[0] + "**: " + judgment.strip(),
        "",
        "## " + labels[1],
        "",
        premises.strip(),
        "",
        "## " + labels[2],
        "",
        boundary.strip(),
        "",
        sources_line(sources, lang),
    ]
    return "\n".join(parts) + "\n"


def revision_line(prev: str, date: str, reason: str, now: str, lang: str) -> str:
    prev_flat = " ".join((prev or "").split())
    reason_flat = " ".join((reason or "").split())
    now_flat = " ".join((now or "").split())
    if lang == "zh":
        return ("- \u66fe\u8ba4\u4e3a " + prev_flat + " \u2192 " + date + " \u56e0 "
                + reason_flat + " \u4fee\u6b63\u4e3a " + now_flat)
    return ("- Previously held " + prev_flat + " -> revised on " + date
            + " because " + reason_flat + " -> now " + now_flat)


def append_revision(body: str, line: str, lang: str) -> str:
    heading = "## \u8ba4\u77e5\u6f14\u8fdb" if lang == "zh" else "## Revision trail"
    if heading in body:
        return body.rstrip() + "\n" + line + "\n"
    return body.rstrip() + "\n\n" + heading + "\n\n" + line + "\n"


def merge_sources(old: list, new: list) -> list[str]:
    out: list[str] = []
    for s in list(old or []) + list(new or []):
        s = str(s).strip()
        if s and s not in out:
            out.append(s)
    return out


def normalize_str_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item or "")
        while "-->" in text:
            text = text.replace("-->", "")
        text = " ".join(text.split())
        if text and text not in out:
            out.append(text)
    return out


def merge_str_lists(old: object, new: object) -> list[str]:
    return normalize_str_list(list(normalize_str_list(old)) + list(normalize_str_list(new)))


def is_safe_related_path(value: object) -> bool:
    """Accept only safe relative `.md` paths without traversal, backslashes, or control chars."""
    if not isinstance(value, str):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    text = value.strip()
    if not text or "\\" in text or BT in text:
        return False
    if text.startswith(("/", "~")) or (len(text) >= 2 and text[1] == ":"):
        return False
    if not text.endswith(".md"):
        return False
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if Path(text).is_absolute():
        return False
    return True


def sanitize_related_paths(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not is_safe_related_path(item):
            continue
        text = str(item).strip()
        if text not in out:
            out.append(text)
    return out


_EN_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "not", "but", "have", "has", "had", "you", "your", "can", "will", "into",
    "about", "when", "then", "than", "only", "also", "more", "some", "each",
    "such", "all", "any", "its", "our", "out", "one", "two", "use", "used",
    "using", "may", "should", "must", "could", "would", "page", "formal",
    "md", "sources", "core", "judgment", "premises", "boundary", "counterexample",
})
_CJK_STOPWORDS = frozenset({
    "\u7684\u662f", "\u4e0d\u662f", "\u53ef\u4ee5", "\u9700\u8981", "\u5e94\u8be5",
    "\u5fc5\u987b", "\u4e0d\u8981", "\u4e0d\u80fd", "\u6ca1\u6709", "\u5982\u679c",
    "\u56e0\u4e3a", "\u6240\u4ee5", "\u4f46\u662f", "\u800c\u662f", "\u4e00\u4e2a",
    "\u8fd9\u79cd", "\u8fd9\u4e2a", "\u81ea\u5df1", "\u65f6\u5019", "\u95ee\u9898",
    "\u65b9\u6cd5", "\u65b9\u5f0f", "\u8fc7\u7a0b", "\u7ed3\u679c", "\u6838\u5fc3",
    "\u5224\u65ad", "\u524d\u63d0", "\u8fb9\u754c", "\u53cd\u4f8b", "\u6765\u6e90",
    "\u6210\u7acb", "\u8ba4\u77e5", "\u6f14\u8fdb", "\u4e0d\u5e94", "\u4e0d\u53ef",
    "\u5e76\u975e", "\u907f\u514d", "\u7981\u6b62", "\u53ea\u8981", "\u53ea\u6709",
    "\u4efb\u4f55", "\u6240\u6709", "\u901a\u8fc7", "\u8fdb\u884c", "\u4f7f\u7528",
})
_EN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{1,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def text_terms(text: str) -> set[str]:
    """Extract deterministic English tokens and CJK 2-grams (pure stdlib)."""
    lowered = (text or "").lower()
    terms: set[str] = set()
    for tok in _EN_TOKEN_RE.findall(lowered):
        if tok not in _EN_STOPWORDS and not tok.isdigit():
            terms.add(tok)
    for run in _CJK_RUN_RE.findall(text or ""):
        n = len(run)
        if n >= 2:
            for i in range(n - 1):
                gram = run[i : i + 2]
                if gram not in _CJK_STOPWORDS:
                    terms.add(gram)
    return terms


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


_JUDGMENT_RE = re.compile(
    r"^\*\*(?:(?:\u6838\u5fc3\u5224\u65ad)|(?:Core judgment))(?:\s*[:\uff1a])?\*\*\s*(?:[:\uff1a]\s*)?(.*)$",
    re.I,
)
_PREMISES_HEAD_RE = re.compile(r"^##\s+(?:(?:\u6210\u7acb\u524d\u63d0)|(?:Premises))\s*$", re.I)
_BOUNDARY_HEAD_RE = re.compile(
    r"^##\s+(?:(?:\u8fb9\u754c\u4e0e\u53cd\u4f8b)|(?:Boundary and counterexample))\s*$",
    re.I,
)
_REVISION_HEAD_RE = re.compile(r"^##\s+(?:(?:\u8ba4\u77e5\u6f14\u8fdb)|(?:Revision trail))\s*$", re.I)
_SOURCES_LINE_RE = re.compile(
    r"^-\s*(?:(?:\u6765\u6e90)|(?:Sources))\s*[:\uff1a]\s*"
    + BT
    + r"[^"
    + BT
    + r"]+"
    + BT
    + r"(?:\s*,\s*"
    + BT
    + r"[^"
    + BT
    + r"]+"
    + BT
    + r")*\s*$",
    re.I,
)
_H2_RE = re.compile(r"^##\s+")


def _detect_page_lang(body: str, fallback: str) -> str:
    if any(tok in body for tok in ("**\u6838\u5fc3\u5224\u65ad**", "## \u6210\u7acb\u524d\u63d0", "- \u6765\u6e90:", "- \u6765\u6e90\uff1a", "## \u8ba4\u77e5\u6f14\u8fdb")):
        return "zh"
    if any(tok in body for tok in ("**Core judgment**", "## Premises", "- Sources:", "## Revision trail")):
        return "en"
    return fallback


def extract_page_summary(body: str, fallback_title: str = "") -> dict[str, str]:
    """Parse structured fields (title, judgment, premises, boundary) from a formal page body."""
    lines = (body or "").splitlines()
    title = ""
    judgment_lines: list[str] = []
    premises_lines: list[str] = []
    boundary_lines: list[str] = []
    fallback_para: list[str] = []

    section: str | None = None
    in_judgment = False
    in_html_comment = False
    for line in lines:
        stripped = line.strip()
        if in_html_comment:
            if "-->" in stripped:
                in_html_comment = False
            continue
        if stripped.startswith("<!--"):
            if "-->" not in stripped:
                in_html_comment = True
            continue
        if not title and stripped.startswith("# ") and not stripped.startswith("## "):
            title = stripped[2:].strip()
            continue
        if _REVISION_HEAD_RE.match(stripped):
            section = "revision"
            in_judgment = False
            continue
        if _PREMISES_HEAD_RE.match(stripped):
            section = "premises"
            in_judgment = False
            continue
        if _BOUNDARY_HEAD_RE.match(stripped):
            section = "boundary"
            in_judgment = False
            continue
        if _H2_RE.match(stripped):
            section = "other"
            in_judgment = False
            continue
        if _SOURCES_LINE_RE.match(line):
            in_judgment = False
            continue

        jm = _JUDGMENT_RE.match(stripped)
        if jm and not judgment_lines:
            first = jm.group(1).strip()
            if first:
                judgment_lines.append(first)
            in_judgment = True
            continue
        if in_judgment:
            if not stripped:
                if judgment_lines:
                    in_judgment = False
            else:
                judgment_lines.append(stripped)
            continue

        if section == "premises":
            premises_lines.append(line)
        elif section == "boundary":
            boundary_lines.append(line)
        elif section is None and stripped and not stripped.startswith("#"):
            if not fallback_para or not stripped.startswith("- "):
                fallback_para.append(stripped)

    judgment = " ".join(judgment_lines).strip()
    if not judgment and fallback_para:
        judgment = " ".join(fallback_para).strip()
    return {
        "title": title or fallback_title,
        "judgment": judgment,
        "premises": "\n".join(premises_lines).strip(),
        "boundary": "\n".join(boundary_lines).strip(),
    }


def _replace_section_body(lines: list[str], heading_re: re.Pattern[str], new_text: str) -> list[str]:
    """Replace the body under a specific H2 heading, stopping before the next H2."""
    for idx, line in enumerate(lines):
        if heading_re.match(line.strip()):
            end = idx + 1
            while end < len(lines):
                cur = lines[end]
                if _H2_RE.match(cur.strip()):
                    break
                end += 1
            replacement = ["", new_text.strip(), ""]
            return lines[: idx + 1] + replacement + lines[end:]
    return lines


def _split_trailing_footer_sources(lines: list[str]) -> tuple[list[str], bool]:
    """Separate trailing footer localized-sources / `- Sources:` lines from section content.

    Only unindented backticked source lines at the very end of the main body (before
    the revision trail) count as footer source lines, so prose bullets inside
    Premises or Boundary sections are never mistaken for the footer.
    """
    end = len(lines)
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    found_footer = False
    cursor = end
    while cursor > 0:
        if _SOURCES_LINE_RE.match(lines[cursor - 1]):
            found_footer = True
            cursor -= 1
            while cursor > 0 and not lines[cursor - 1].strip():
                cursor -= 1
        else:
            break
    if not found_footer:
        return list(lines), False
    return list(lines[:cursor]), True


def _normalize_blank_lines(lines: list[str]) -> str:
    out: list[str] = []
    blank = False
    for line in lines:
        if not line.strip():
            if out and not blank:
                out.append("")
            blank = True
        else:
            out.append(line.rstrip())
            blank = False
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def apply_page_revision(
    meta: dict,
    body: str,
    *,
    previously: str,
    reason: str,
    now: str,
    lang: str,
    date: str | None = None,
    judgment: str | None = None,
    premises: str | None = None,
    boundary: str | None = None,
    new_sources: list[str] | None = None,
    topics: list[str] | None = None,
    related: list[str] | None = None,
) -> tuple[dict, str]:
    """Atomically sync head judgment/premises/boundary/sources and append revision trail.

    Preserves all existing metadata (including `topics` and `related`) and never
    overwrites historical entries in the revision trail. Falls back conservatively
    when a page does not follow the standard formal template.
    """
    page_lang = _detect_page_lang(body, lang)
    use_date = date or today()

    updated_meta = dict(meta or {})
    merged_sources = merge_sources(updated_meta.get("sources") or [], new_sources or [])
    updated_meta["sources"] = merged_sources
    if topics:
        updated_meta["topics"] = merge_str_lists(updated_meta.get("topics"), topics)
    if related:
        safe_related = sanitize_related_paths(related)
        if safe_related:
            updated_meta["related"] = merge_str_lists(
                sanitize_related_paths(updated_meta.get("related")),
                safe_related,
            )

    lines = (body or "").splitlines()
    rev_idx: int | None = None
    for i, line in enumerate(lines):
        if _REVISION_HEAD_RE.match(line.strip()):
            rev_idx = i
            break

    if rev_idx is not None:
        main_lines = list(lines[:rev_idx])
        rev_end = rev_idx + 1
        while rev_end < len(lines) and not _H2_RE.match(lines[rev_end].strip()):
            rev_end += 1
        rev_section = list(lines[rev_idx:rev_end])
        post_rev_lines = list(lines[rev_end:])
    else:
        main_lines = list(lines)
        rev_section = []
        post_rev_lines = []

    content_lines, has_footer_sources = _split_trailing_footer_sources(main_lines)

    new_judgment = " ".join(((judgment or "").strip() or now.strip()).split())
    judgment_label = "\u6838\u5fc3\u5224\u65ad" if page_lang == "zh" else "Core judgment"

    # 1. Update core judgment line if standard marker exists (handles bare marker + blank line + text).
    standard_page = False
    for idx, line in enumerate(content_lines):
        jm = _JUDGMENT_RE.match(line.strip())
        if jm:
            standard_page = True
            first = jm.group(1).strip()
            end = idx + 1
            if not first:
                scan = end
                while scan < len(content_lines) and not content_lines[scan].strip():
                    scan += 1
                if scan < len(content_lines) and not _H2_RE.match(content_lines[scan].strip()):
                    end = scan
                    while end < len(content_lines):
                        nxt = content_lines[end]
                        if not nxt.strip() or _H2_RE.match(nxt.strip()):
                            break
                        end += 1
            else:
                while end < len(content_lines):
                    nxt = content_lines[end]
                    if not nxt.strip() or _H2_RE.match(nxt.strip()):
                        break
                    end += 1
            content_lines = content_lines[:idx] + [f"**{judgment_label}**: {new_judgment}"] + content_lines[end:]
            break

    # 2. Optionally update premises and boundary sections when explicitly provided.
    if standard_page and premises and premises.strip():
        content_lines = _replace_section_body(content_lines, _PREMISES_HEAD_RE, premises)
    if standard_page and boundary and boundary.strip():
        content_lines = _replace_section_body(content_lines, _BOUNDARY_HEAD_RE, boundary)

    # 3. Sync footer localized-sources / `- Sources:` line without creating duplicates or touching section bullets.
    src_line = sources_line(merged_sources, page_lang) if merged_sources else ""
    if src_line and (has_footer_sources or standard_page):
        main_lines = content_lines + ["", src_line]
    else:
        main_lines = content_lines

    # 4. Append new revision entry while preserving all existing revision history.
    rev_entry = revision_line(previously, use_date, reason, now, page_lang)
    if rev_section:
        while rev_section and not rev_section[-1].strip():
            rev_section.pop()
        rev_section.append(rev_entry)
    else:
        rev_heading = "## \u8ba4\u77e5\u6f14\u8fdb" if page_lang == "zh" else "## Revision trail"
        rev_section = [rev_heading, "", rev_entry]

    combined = main_lines + [""] + rev_section + ([""] + post_rev_lines if post_rev_lines else [])
    return updated_meta, _normalize_blank_lines(combined)
