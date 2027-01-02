"""Lightweight independent SQLite FTS5 index over upper spaces (`00-principles/` + `02-spaces/`).

Index location: ``.runtime/state/upper_fts.sqlite`` (strictly separate from the
01-memory ``fts5.sqlite`` index so builds are atomic, lock-free on reads, and
rebuildable from scratch in milliseconds).

Hard invariants:
  * Every file passes ``privacy.is_protected_path`` + containment + ``has_stop_marker``.
  * All indexed titles, snippets, content, and ``search_text`` pass ``privacy.redact``.
  * ``cognition`` pages with ``authority == "superseded"`` are strictly excluded.
  * ``assets`` index only active registry metadata (``working`` / ``evergreen``) and
    never traverse or read external asset file bodies.
  * Read-only queries open SQLite with ``mode=ro`` and transparently fall back to an
    in-memory ``:memory:`` FTS5 index when ``upper_fts.sqlite`` is absent or unreadable.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Iterable, Iterator

from lever_secondbrain.assets import registry as asset_registry
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.runtime.filelock import lock_file, unlock_file
from lever_secondbrain.runtime.paths import (
    assets_dir,
    cognition_dir,
    knowledge_space_dir,
    leverage_dir,
    live_notes_dir,
    principles_dir,
    repo_root_of,
    safeguards_dir,
    state_dir,
)
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path, redact
from lever_secondbrain.safeguards import store as SS
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import live_notes as LN

UPPER_DB_REL = Path(".runtime") / "state" / "upper_fts.sqlite"
# Kept distinct from `.runtime/locks/upper-index.lock` held by `scripts/run_locked_job.sh upper-index`.
UPPER_LOCK_REL = Path(".runtime") / "locks" / "upper_fts.lock"
SCHEMA_VERSION = "2"

VALID_LAYERS: tuple[str, ...] = (
    "principles",
    "cognition",
    "hypothesis",
    "safeguards",
    "knowledge",
    "assets",
    "timeline",
    "leverage",
    "live_notes",
)

# quota-ok: compact snippet display window for read-only recall responses
SNIPPET_WIDTH = 260
# quota-ok: concise heading display slice for derived titles
TITLE_MAX_CHARS = 120

_H1_RE = re.compile(r"^#\s+(.+?)\s*$")
_BULLET_PREFIX_RE = re.compile(r"^(?:[-*+]\s+(?:\[[ xX]\]\s*)?|#+\s+)")
_YEAR_FILE_RE = re.compile(r"^\d{4}\.md$")
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.I,
)
_PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*", re.I)
_SKIP_KNOWLEDGE_NAMES = frozenset({"_categories.md", "INDEX.md", "index.md"})
_SKIP_PRINCIPLE_NAMES = frozenset({"INDEX.md", "index.md"})
_PRINCIPLES_SUBDIRS = frozenset({"sub-principles", "\u7ec6\u5206\u539f\u5219"})

_STATE_TIMELINE_FILES = (
    "event-index.md",
    "\u4e8b\u4ef6\u603b\u68c0\u7d22\u8868.md",
    "hot-memory.md",
    "\u70ed\u8bb0\u5fc6\u5361.md",
)
_TIMELINE_DIR_NAMES = ("timeline", "\u65f6\u95f4\u8f74")
_MILESTONE_NAMES = ("milestones.md", "\u5927\u4e8b\u8bb0.md")

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS upper_entries USING fts5(
    doc_id UNINDEXED,
    layer UNINDEXED,
    space UNINDEXED,
    authority UNINDEXED,
    pinned UNINDEXED,
    domain UNINDEXED,
    title UNINDEXED,
    path UNINDEXED,
    updated_at UNINDEXED,
    snippet UNINDEXED,
    content UNINDEXED,
    domain_search,
    title_search,
    path_search,
    search_text,
    tokenize='unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS upper_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class UpperIndexError(RuntimeError):
    """Error raised during upper-space index build or query."""


@dataclasses.dataclass(frozen=True)
class UpperDoc:
    doc_id: str
    layer: str
    space: str
    authority: str
    pinned: int
    domain: str
    title: str
    path: str
    updated_at: str
    snippet: str
    content: str


def db_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / UPPER_DB_REL


def lock_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / UPPER_LOCK_REL


def _now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _mtime_iso(path: Path) -> str:
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        return ""


def _vault_fingerprint(root: Path, vault: Path | None) -> str:
    if vault is not None:
        base = str(vault.resolve())
    else:
        base = str((root / "vault").resolve())
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def _rel_display(path: Path, root: Path, vault: Path | None) -> str:
    candidates: list[Path] = []
    if vault is not None:
        candidates.append(vault.resolve())
    candidates.append((root / "vault").resolve())
    candidates.append(root.resolve())
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    for base in candidates:
        for target in (path, resolved):
            try:
                return target.relative_to(base).as_posix()
            except ValueError:
                continue
    return path.name


def _safe_read_markdown(path: Path, base_dir: Path, vault_base: Path) -> str | None:
    if path.is_symlink():
        return None
    if is_protected_path(path, base_dir) or is_protected_path(path, vault_base):
        return None
    try:
        resolved = path.resolve()
        resolved.relative_to(base_dir.resolve())
    except (OSError, ValueError):
        return None
    if is_protected_path(resolved, base_dir) or is_protected_path(resolved, vault_base):
        return None
    if not resolved.is_file():
        return None
    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if has_stop_marker(text):
        return None
    return text


def _iter_safe_md_files(base_dir: Path, vault_base: Path) -> list[Path]:
    if not base_dir.is_dir() or base_dir.is_symlink():
        return []
    if is_protected_path(base_dir, vault_base):
        return []
    resolved_base = base_dir.resolve()
    found: list[Path] = []
    for cur_dir, dirnames, filenames in os.walk(base_dir, followlinks=False):
        cur_path = Path(cur_dir)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            cand = cur_path / d
            if cand.is_symlink():
                continue
            if is_protected_path(cand, base_dir) or is_protected_path(cand, vault_base):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            if fn.startswith(".") or not fn.endswith(".md"):
                continue
            md = cur_path / fn
            if md.is_symlink():
                continue
            if is_protected_path(md, base_dir) or is_protected_path(md, vault_base):
                continue
            try:
                md.resolve().relative_to(resolved_base)
            except (OSError, ValueError):
                continue
            found.append(md)
    found.sort()
    return found


def _redact_upper(text: str, root: Path) -> str:
    """Scrub multiline PEM private key blocks and shared PII/secret patterns."""
    cleaned = _PEM_BLOCK_RE.sub("[redacted]", text or "")
    cleaned = _PEM_HEADER_RE.sub("[redacted]", cleaned)
    return redact(cleaned, root)


def _extract_title(text: str, fallback: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        m = _H1_RE.match(stripped)
        if m:
            return m.group(1).strip()
    return fallback


def _compact_snippet(text: str, width: int = SNIPPET_WIDTH) -> str:
    lines: list[str] = []
    in_comment = False
    for raw in (text or "").splitlines():
        s = raw.strip()
        if in_comment:
            if "-->" in s:
                in_comment = False
            continue
        if s.startswith("<!--"):
            if "-->" not in s:
                in_comment = True
            continue
        if not s or s == "---":
            continue
        if s.startswith("# "):
            continue
        lines.append(s)
    flat = " ".join(" ".join(lines).split())
    if len(flat) <= width:
        return flat
    return flat[: max(1, width - 3)].rstrip() + "..."


def _make_doc(
    *,
    root: Path,
    layer: str,
    space: str,
    authority: str,
    pinned: int,
    domain: str,
    title: str,
    path: str,
    updated_at: str,
    snippet: str,
    content: str,
    doc_key: str | None = None,
) -> UpperDoc | None:
    clean_title = _redact_upper(" ".join((title or "").split()), root)[:TITLE_MAX_CHARS]
    clean_content = _redact_upper((content or "").strip(), root)
    if not clean_content and not clean_title:
        return None
    raw_snippet_src = _redact_upper(snippet, root) if snippet else clean_content
    clean_snippet = _redact_upper(_compact_snippet(raw_snippet_src), root)
    clean_domain = _redact_upper(" ".join((domain or "").split()), root)
    key_seed = doc_key or f"{layer}|{path}|{clean_title}"
    doc_id = f"{layer}:{hashlib.sha1(key_seed.encode('utf-8')).hexdigest()[:12]}"
    return UpperDoc(
        doc_id=doc_id,
        layer=layer,
        space=space,
        authority=authority,
        pinned=1 if pinned else 0,
        domain=clean_domain,
        title=clean_title,
        path=path,
        updated_at=updated_at or "",
        snippet=clean_snippet,
        content=clean_content,
    )


def _collect_principles(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    pdir = principles_dir(root, vault)
    docs: list[UpperDoc] = []
    for md in _iter_safe_md_files(pdir, vault_base):
        if md.name in _SKIP_PRINCIPLE_NAMES:
            continue
        raw = _safe_read_markdown(md, pdir, vault_base)
        if raw is None or not raw.strip():
            continue
        rel_parts = md.relative_to(pdir).parts
        if len(rel_parts) >= 3 and rel_parts[0] in _PRINCIPLES_SUBDIRS:
            domain = rel_parts[1]
        elif len(rel_parts) == 2 and rel_parts[0] in _PRINCIPLES_SUBDIRS:
            domain = md.stem
        elif len(rel_parts) >= 2:
            domain = rel_parts[0]
        else:
            domain = "core"
        doc = _make_doc(
            root=root,
            layer="principles",
            space="00-principles",
            authority="floor",
            pinned=0,
            domain=domain,
            title=_extract_title(raw, md.stem),
            path=_rel_display(md, root, vault),
            updated_at=_mtime_iso(md),
            snippet=raw,
            content=raw,
        )
        if doc is not None:
            docs.append(doc)
    return docs


def _cognition_updated_at(meta: dict[str, Any], md: Path) -> str:
    candidates: list[str] = []
    for key in ("updated_at", "updated", "created"):
        val = str(meta.get(key) or "").strip()
        if val:
            candidates.append(val)
    for item in (meta.get("confirmations") or []):
        if isinstance(item, dict) and item.get("date"):
            candidates.append(str(item["date"]).strip())
    for item in (meta.get("feedback") or []):
        if isinstance(item, dict) and item.get("date"):
            candidates.append(str(item["date"]).strip())
    if candidates:
        return max(candidates)
    return _mtime_iso(md)


def _collect_cognition_and_hypotheses(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    cdir = cognition_dir(root, vault)
    if not cdir.is_dir() or cdir.is_symlink() or is_protected_path(cdir, vault_base):
        return []
    docs: list[UpperDoc] = []

    # 1. Formal cognition pages (scan both English and Chinese folder names if present).
    seen_formal: set[Path] = set()
    for fname in KS.FORMAL_NAMES:
        fdir = cdir / fname
        if not fdir.is_dir() or fdir.is_symlink():
            continue
        for md in _iter_safe_md_files(fdir, vault_base):
            resolved = md.resolve()
            if resolved in seen_formal:
                continue
            seen_formal.add(resolved)
            raw = _safe_read_markdown(md, fdir, vault_base)
            if raw is None or not raw.strip():
                continue
            raw_meta, body = KS.parse_page(raw)
            meta = KS.normalize_page_meta(raw_meta)
            # Hard invariant: superseded cognition pages never enter the index.
            if meta["authority"] == "superseded":
                continue
            summary = KS.extract_page_summary(body, fallback_title=md.stem)
            topics = KS.normalize_str_list(meta.get("topics"))
            domain = ", ".join(topics)
            content_parts = [body.strip()]
            if topics:
                content_parts.append("topics: " + ", ".join(topics))
            doc = _make_doc(
                root=root,
                layer="cognition",
                space="cognition",
                authority=meta["authority"],
                pinned=1 if meta["pinned"] else 0,
                domain=domain,
                title=summary["title"] or md.stem,
                path=_rel_display(md, root, vault),
                updated_at=_cognition_updated_at(meta, md),
                snippet=summary["judgment"] or body,
                content="\n".join(p for p in content_parts if p),
            )
            if doc is not None:
                docs.append(doc)

    # 2. Hypothesis pool entries (split per item).
    use_lang = KS.detect_lang(cdir)
    pool_file = KS.incubator_path(cdir, use_lang)
    if pool_file.is_file():
        raw_pool = _safe_read_markdown(pool_file, cdir, vault_base)
        if raw_pool:
            rel_pool = _rel_display(pool_file, root, vault)
            mtime = _mtime_iso(pool_file)
            _, items = KS.parse_items(raw_pool)
            if items:
                for idx, item in enumerate(items):
                    body = str(item.get("body") or "").strip()
                    if not body or has_stop_marker(body):
                        continue
                    item_id = str(item.get("id") or f"item-{idx + 1}").strip()
                    first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), item_id)
                    title = _BULLET_PREFIX_RE.sub("", first_line).strip() or item_id
                    captured = str(item.get("captured") or "").strip() or mtime
                    doc = _make_doc(
                        root=root,
                        layer="hypothesis",
                        space="cognition",
                        authority="unverified",
                        pinned=0,
                        domain="",
                        title=title,
                        path=f"{rel_pool}#{item_id}",
                        updated_at=captured,
                        snippet=body,
                        content=body,
                        doc_key=f"hypothesis|{rel_pool}#{item_id}",
                    )
                    if doc is not None:
                        docs.append(doc)
            else:
                # Fallback for plain-markdown hypothesis bullet lists without sb-c comments.
                idx = 0
                for raw_line in raw_pool.splitlines():
                    stripped = raw_line.strip()
                    if not stripped.startswith(("- ", "* ")):
                        continue
                    body = _BULLET_PREFIX_RE.sub("", stripped).strip()
                    if not body or has_stop_marker(body):
                        continue
                    idx += 1
                    doc = _make_doc(
                        root=root,
                        layer="hypothesis",
                        space="cognition",
                        authority="unverified",
                        pinned=0,
                        domain="",
                        title=body,
                        path=f"{rel_pool}#line-{idx}",
                        updated_at=mtime,
                        snippet=body,
                        content=body,
                        doc_key=f"hypothesis|{rel_pool}#line-{idx}",
                    )
                    if doc is not None:
                        docs.append(doc)
    return docs


def _lines_outside_sb_blocks(text: str, start_prefix: str) -> list[str]:
    lines = (text or "").splitlines()
    out: list[str] = []
    in_block = False
    for line in lines:
        s = line.strip()
        if SS._meta_of(line, start_prefix) is not None:
            in_block = True
            continue
        if in_block:
            if s == SS.BLOCK_END:
                in_block = False
            continue
        out.append(line)
    return out


def _collect_safeguards(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    sdir = safeguards_dir(root, vault)
    if not sdir.is_dir() or sdir.is_symlink() or is_protected_path(sdir, vault_base):
        return []
    slang = SS.detect_lang(sdir)
    docs: list[UpperDoc] = []

    # 1. Checklist (`authority="floor"`, `domain="checklist"`).
    chk_path = SS.checklist_path(sdir, slang)
    if chk_path.is_file():
        raw_chk = _safe_read_markdown(chk_path, sdir, vault_base)
        if raw_chk:
            rel_chk = _rel_display(chk_path, root, vault)
            mtime = _mtime_iso(chk_path)
            blocks = SS._blocks(raw_chk, SS.CHECK_START)
            for idx, blk in enumerate(blocks):
                if has_stop_marker(blk["text"]):
                    continue
                meta = blk["meta"]
                cid = str(meta.get("id") or f"C-{idx + 1}").strip()
                title = str(meta.get("title") or cid).strip()
                body_parts = [title]
                if meta.get("why"):
                    body_parts.append(str(meta["why"]))
                if meta.get("ledger"):
                    body_parts.append(f"ledger: {meta['ledger']}")
                body = "\n".join(body_parts)
                doc = _make_doc(
                    root=root,
                    layer="safeguards",
                    space="safeguards",
                    authority="floor",
                    pinned=0,
                    domain="checklist",
                    title=title,
                    path=f"{rel_chk}#{cid}",
                    updated_at=str(meta.get("date") or "") or mtime,
                    snippet=body,
                    content=body,
                    doc_key=f"safeguards|checklist|{rel_chk}#{cid}",
                )
                if doc is not None:
                    docs.append(doc)

            # Plain free-form checklist bullets outside structured blocks.
            outside = _lines_outside_sb_blocks(raw_chk, SS.CHECK_START)
            plain_idx = 0
            for line in outside:
                s = line.strip()
                if not s.startswith(("- ", "* ")):
                    continue
                if s.startswith(("- [x]", "- [X]")):
                    continue
                body = _BULLET_PREFIX_RE.sub("", s).strip()
                if not body or has_stop_marker(body):
                    continue
                plain_idx += 1
                doc = _make_doc(
                    root=root,
                    layer="safeguards",
                    space="safeguards",
                    authority="floor",
                    pinned=0,
                    domain="checklist",
                    title=body,
                    path=f"{rel_chk}#item-{plain_idx}",
                    updated_at=mtime,
                    snippet=body,
                    content=body,
                    doc_key=f"safeguards|checklist-plain|{rel_chk}#item-{plain_idx}",
                )
                if doc is not None:
                    docs.append(doc)

    # 2. Review ledger (`authority="record"`, `domain="ledger"`).
    led_path = SS.ledger_path(sdir, slang)
    if led_path.is_file():
        raw_led = _safe_read_markdown(led_path, sdir, vault_base)
        if raw_led:
            rel_led = _rel_display(led_path, root, vault)
            mtime = _mtime_iso(led_path)
            blocks = SS._blocks(raw_led, SS.ENTRY_START)
            for idx, blk in enumerate(blocks):
                if has_stop_marker(blk["text"]):
                    continue
                meta = blk["meta"]
                eid = str(meta.get("id") or f"S-{idx + 1}").strip()
                fact = str(meta.get("fact") or "").strip()
                cause = str(meta.get("cause") or "").strip()
                title = str(meta.get("title") or fact or eid).strip()
                parts = [title]
                if fact and fact != title:
                    parts.append(fact)
                if cause:
                    parts.append(cause)
                if meta.get("failure_class"):
                    parts.append(f"failure_class: {meta['failure_class']}")
                if meta.get("evidence"):
                    parts.append(str(meta["evidence"]))
                body = "\n".join(parts)
                updated = str(meta.get("closed_on") or meta.get("date") or "") or mtime
                doc = _make_doc(
                    root=root,
                    layer="safeguards",
                    space="safeguards",
                    authority="record",
                    pinned=0,
                    domain="ledger",
                    title=title,
                    path=f"{rel_led}#{eid}",
                    updated_at=updated,
                    snippet=body,
                    content=body,
                    doc_key=f"safeguards|ledger|{rel_led}#{eid}",
                )
                if doc is not None:
                    docs.append(doc)

            # Legacy open items outside structured blocks.
            seen_legacy_titles: set[str] = set()
            for leg in SS._legacy_open(raw_led):
                title = str(leg.get("title") or "").strip()
                if not title or has_stop_marker(title):
                    continue
                seen_legacy_titles.add(title)
                lid = str(leg.get("id") or "legacy")
                doc = _make_doc(
                    root=root,
                    layer="safeguards",
                    space="safeguards",
                    authority="record",
                    pinned=0,
                    domain="ledger",
                    title=title,
                    path=f"{rel_led}#{lid}",
                    updated_at=str(leg.get("date") or "") or mtime,
                    snippet=title,
                    content=title,
                    doc_key=f"safeguards|ledger-legacy|{rel_led}#{lid}",
                )
                if doc is not None:
                    docs.append(doc)

            # Free-form `### ...` ledger sections outside structured blocks.
            outside_led = _lines_outside_sb_blocks(raw_led, SS.ENTRY_START)
            cur_head: str | None = None
            cur_body: list[str] = []
            sec_idx = 0

            def _flush_free_section() -> None:
                nonlocal sec_idx
                if not cur_head:
                    return
                body_text = "\n".join(cur_body).strip()
                full = (cur_head + ("\n" + body_text if body_text else "")).strip()
                if not full or has_stop_marker(full) or cur_head in seen_legacy_titles:
                    return
                sec_idx += 1
                doc = _make_doc(
                    root=root,
                    layer="safeguards",
                    space="safeguards",
                    authority="record",
                    pinned=0,
                    domain="ledger",
                    title=cur_head,
                    path=f"{rel_led}#sec-{sec_idx}",
                    updated_at=mtime,
                    snippet=full,
                    content=full,
                    doc_key=f"safeguards|ledger-sec|{rel_led}#sec-{sec_idx}",
                )
                if doc is not None:
                    docs.append(doc)

            for line in outside_led:
                s = line.strip()
                if s.startswith("### "):
                    _flush_free_section()
                    cur_head = s[4:].strip()
                    cur_body = []
                elif s.startswith("## "):
                    _flush_free_section()
                    cur_head = None
                    cur_body = []
                elif cur_head is not None and s:
                    cur_body.append(s)
            _flush_free_section()
    return docs


def _collect_knowledge(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    kspace = knowledge_space_dir(root, vault)
    docs: list[UpperDoc] = []
    for md in _iter_safe_md_files(kspace, vault_base):
        if md.name in _SKIP_KNOWLEDGE_NAMES or md.name.startswith("_"):
            continue
        raw = _safe_read_markdown(md, kspace, vault_base)
        if raw is None or not raw.strip():
            continue
        rel_parts = md.relative_to(kspace).parts
        domain = rel_parts[0] if len(rel_parts) >= 2 else ""
        doc = _make_doc(
            root=root,
            layer="knowledge",
            space="knowledge",
            authority="curated",
            pinned=0,
            domain=domain,
            title=_extract_title(raw, md.stem),
            path=_rel_display(md, root, vault),
            updated_at=_mtime_iso(md),
            snippet=raw,
            content=raw,
        )
        if doc is not None:
            docs.append(doc)
    return docs


def _collect_assets(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    adir = assets_dir(root, vault)
    if adir.is_symlink() or is_protected_path(adir, vault_base):
        return []
    reg_path = asset_registry.registry_path(root, vault)
    if not reg_path.is_file():
        return []
    if _safe_read_markdown(reg_path, adir, vault_base) is None:
        return []
    try:
        rep = asset_registry.list_assets(include_retired=False, repo_root=root, vault=vault)
    except Exception:
        return []

    docs: list[UpperDoc] = []
    for item in rep.get("assets") or []:
        if not isinstance(item, dict):
            continue
        status_val = str(item.get("status") or "").strip().lower()
        # Hard invariant: strictly exclude retired and superseded assets.
        if status_val not in ("working", "evergreen"):
            continue
        aid = str(item.get("id") or "").strip()
        title = str(item.get("title") or aid).strip()
        category = str(item.get("category") or "").strip()
        uri = str(item.get("uri") or "").strip()
        topics = [str(t).strip() for t in (item.get("topics") or []) if str(t).strip()]
        summary = str(item.get("summary") or "").strip()
        meta_text = "\n".join(
            part
            for part in (
                aid,
                title,
                f"category: {category}" if category else "",
                f"topics: {', '.join(topics)}" if topics else "",
                summary,
                uri,
            )
            if part
        )
        if has_stop_marker(meta_text):
            continue
        snippet = summary or (f"{title} ({category})" + (f" [{', '.join(topics)}]" if topics else ""))
        doc = _make_doc(
            root=root,
            layer="assets",
            space="assets",
            authority=status_val,
            pinned=1 if item.get("pinned") else 0,
            domain=category,
            title=title,
            path=uri or aid,
            updated_at=str(item.get("updated_at") or ""),
            snippet=snippet,
            content=meta_text,
            doc_key=f"assets|{aid}|{uri}",
        )
        if doc is not None:
            docs.append(doc)
    return docs


def _collect_timeline(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    sdir = state_dir(root, vault)
    if not sdir.is_dir() or sdir.is_symlink() or is_protected_path(sdir, vault_base):
        return []
    docs: list[UpperDoc] = []
    seen: set[Path] = set()

    def add_file(md: Path, domain: str) -> None:
        if not md.is_file() or md.is_symlink():
            return
        try:
            resolved = md.resolve()
        except OSError:
            return
        if resolved in seen:
            return
        seen.add(resolved)
        raw = _safe_read_markdown(md, sdir, vault_base)
        if raw is None or not raw.strip():
            return
        doc = _make_doc(
            root=root,
            layer="timeline",
            space="state",
            authority="derived",
            pinned=0,
            domain=domain,
            title=_extract_title(raw, md.stem),
            path=_rel_display(md, root, vault),
            updated_at=_mtime_iso(md),
            snippet=raw,
            content=raw,
        )
        if doc is not None:
            docs.append(doc)

    for fname in _STATE_TIMELINE_FILES:
        add_file(sdir / fname, "state")

    for tname in _TIMELINE_DIR_NAMES:
        tdir = sdir / tname
        if not tdir.is_dir() or tdir.is_symlink() or is_protected_path(tdir, vault_base):
            continue
        for mname in _MILESTONE_NAMES:
            add_file(tdir / mname, "milestones")
        for child in sorted(tdir.iterdir()):
            if child.is_file() and _YEAR_FILE_RE.fullmatch(child.name):
                add_file(child, "timeline")
    return docs


def _collect_leverage(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    ldir = leverage_dir(root, vault)
    docs: list[UpperDoc] = []
    for md in _iter_safe_md_files(ldir, vault_base):
        raw = _safe_read_markdown(md, ldir, vault_base)
        if raw is None or not raw.strip():
            continue
        rel_parts = md.relative_to(ldir).parts
        domain = rel_parts[0] if len(rel_parts) >= 2 else ""
        doc = _make_doc(
            root=root,
            layer="leverage",
            space="leverage",
            authority="working",
            pinned=0,
            domain=domain,
            title=_extract_title(raw, md.stem),
            path=_rel_display(md, root, vault),
            updated_at=_mtime_iso(md),
            snippet=raw,
            content=raw,
        )
        if doc is not None:
            docs.append(doc)
    return docs


def _collect_live_notes(root: Path, vault: Path | None, vault_base: Path) -> list[UpperDoc]:
    """Collect active live notes only (strictly skipping _archived/, protected paths, and ai-stop)."""
    lndir = live_notes_dir(root, vault)
    if not lndir.is_dir() or lndir.is_symlink() or is_protected_path(lndir, vault_base):
        return []
    docs: list[UpperDoc] = []
    for child in sorted(lndir.iterdir()):
        if child.name.startswith((".", "_")):
            continue
        if child.is_symlink() or not child.is_file() or child.suffix != ".md":
            continue
        raw = _safe_read_markdown(child, lndir, vault_base)
        if raw is None or not raw.strip():
            continue
        meta, body = LN.parse_live_note_text(raw)
        if (meta.get("status") or "active").strip().lower() == "archived":
            continue
        folder = (meta.get("folder") or "").strip()
        title = (meta.get("title") or "").strip() or _extract_title(body, child.stem)
        if LN._note_is_blocked(folder, title, body):
            continue
        content = body.strip() or title
        updated = (meta.get("modified_at") or meta.get("created_at") or "").strip() or _mtime_iso(child)
        doc = _make_doc(
            root=root,
            layer="live_notes",
            space="state",
            authority="working",
            pinned=0,
            domain=folder,
            title=title,
            path=_rel_display(child, root, vault),
            updated_at=updated,
            snippet=content,
            content=content,
        )
        if doc is not None:
            docs.append(doc)
    return docs


def collect_upper_docs(repo_root: Path | None = None, vault: Path | None = None) -> list[UpperDoc]:
    """Collect all privacy-filtered upper-space documents across all upper layers."""
    root = repo_root_of(repo_root)
    vault_base = vault.resolve() if vault is not None else (root / "vault").resolve()
    docs: list[UpperDoc] = []
    docs.extend(_collect_principles(root, vault, vault_base))
    docs.extend(_collect_cognition_and_hypotheses(root, vault, vault_base))
    docs.extend(_collect_safeguards(root, vault, vault_base))
    docs.extend(_collect_knowledge(root, vault, vault_base))
    docs.extend(_collect_assets(root, vault, vault_base))
    docs.extend(_collect_timeline(root, vault, vault_base))
    docs.extend(_collect_leverage(root, vault, vault_base))
    docs.extend(_collect_live_notes(root, vault, vault_base))
    return docs


def _layer_counts(docs: Iterable[UpperDoc]) -> dict[str, int]:
    counts: dict[str, int] = {layer: 0 for layer in VALID_LAYERS}
    for doc in docs:
        counts[doc.layer] = counts.get(doc.layer, 0) + 1
    return counts


def _populate_conn(
    conn: sqlite3.Connection,
    docs: list[UpperDoc],
    *,
    vault_fp: str,
) -> dict[str, Any]:
    conn.executescript(SCHEMA)
    rows = []
    for d in docs:
        rows.append(
            (
                d.doc_id,
                d.layer,
                d.space,
                d.authority,
                str(d.pinned),
                d.domain,
                d.title,
                d.path,
                d.updated_at,
                d.snippet,
                d.content,
                F.tokenize_zh(d.domain),
                F.tokenize_zh(d.title),
                F.tokenize_zh(d.path),
                F.tokenize_zh(d.content),
            )
        )
    if rows:
        conn.executemany(
            "INSERT INTO upper_entries("
            "doc_id, layer, space, authority, pinned, domain, title, path, "
            "updated_at, snippet, content, domain_search, title_search, path_search, search_text"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    indexed_at = _now_iso()
    counts = _layer_counts(docs)
    meta_rows = [
        ("schema_version", SCHEMA_VERSION),
        ("indexed_at", indexed_at),
        ("doc_count", str(len(docs))),
        ("layer_counts_json", json.dumps(counts, ensure_ascii=False, sort_keys=True)),
        ("vault_fp", vault_fp),
    ]
    conn.executemany("INSERT OR REPLACE INTO upper_meta(key, value) VALUES (?, ?)", meta_rows)
    conn.commit()
    return {
        "schema_version": SCHEMA_VERSION,
        "indexed_at": indexed_at,
        "doc_count": len(docs),
        "layer_counts": counts,
    }


@contextlib.contextmanager
def _upper_write_lock(lpath: Path) -> Iterator[None]:
    lpath.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        lock_file(fd, exclusive=True, blocking=True)
        yield
    finally:
        try:
            unlock_file(fd)
        finally:
            os.close(fd)


@contextlib.contextmanager
def _upper_read_lock(root: Path) -> Iterator[None]:
    """Acquire a shared file lock only when the upper FTS lock file or DB already exists."""
    lpath = lock_path(root)
    db = db_path(root)
    if not lpath.exists() and not db.is_file():
        yield
        return
    try:
        if not lpath.exists():
            lpath.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDONLY if lpath.exists() else (os.O_CREAT | os.O_RDWR)
        fd = os.open(str(lpath), flags, 0o600)
    except OSError:
        yield
        return
    try:
        lock_file(fd, exclusive=False, blocking=True)
        yield
    finally:
        try:
            unlock_file(fd)
        finally:
            os.close(fd)


def _cleanup_sqlite_files(db: Path, *, include_main: bool = True) -> None:
    suffixes = ("", "-wal", "-shm") if include_main else ("-wal", "-shm")
    for suffix in suffixes:
        p = Path(str(db) + suffix)
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _sweep_stale_rebuild_files(db_dir: Path) -> None:
    if not db_dir.is_dir():
        return
    for p in db_dir.glob(".upper_fts.rebuild.*.sqlite*"):
        try:
            if p.is_file() or p.is_symlink():
                p.unlink()
        except OSError:
            pass


def index_upper(
    repo_root: Path | None = None,
    vault: Path | None = None,
    *,
    reset: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Atomically build or refresh `.runtime/state/upper_fts.sqlite`."""
    _ = reset  # Full atomic snapshot rebuild guarantees zero drift on every run.
    root = repo_root_of(repo_root)
    db = db_path(root)
    if dry_run:
        docs = collect_upper_docs(root, vault)
        counts = _layer_counts(docs)
        return {
            "db": str(db),
            "dry_run": True,
            "exists": db.is_file(),
            "doc_count": len(docs),
            "layer_counts": counts,
        }

    vault_fp = _vault_fingerprint(root, vault)
    with _upper_write_lock(lock_path(root)):
        docs = collect_upper_docs(root, vault)
        db.parent.mkdir(parents=True, exist_ok=True)
        _sweep_stale_rebuild_files(db.parent)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(db.parent),
            prefix=".upper_fts.rebuild.",
            suffix=".sqlite",
        )
        os.close(fd)
        tmp_db = Path(tmp_name)
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(tmp_db), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=DELETE")
            meta = _populate_conn(conn, docs, vault_fp=vault_fp)
            conn.close()
            conn = None
            os.chmod(tmp_db, 0o600)
            _cleanup_sqlite_files(tmp_db, include_main=False)
            os.replace(tmp_db, db)
            _cleanup_sqlite_files(db, include_main=False)
        except Exception:
            if conn is not None:
                conn.close()
            _cleanup_sqlite_files(tmp_db, include_main=True)
            raise

    return {
        "db": str(db),
        "dry_run": False,
        "exists": True,
        "size_bytes": db.stat().st_size if db.is_file() else 0,
        **meta,
    }


def _connect_readonly_uri(db: Path, *, immutable: bool = False) -> sqlite3.Connection:
    base_uri = db.resolve().as_uri()
    uri = f"{base_uri}?mode=ro" + ("&immutable=1" if immutable else "")
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM upper_meta").fetchall()
    return {str(r["key"]): str(r["value"]) for r in rows}


def status(repo_root: Path | None = None, vault: Path | None = None) -> dict[str, Any]:
    """Strictly read-only status summary of `.runtime/state/upper_fts.sqlite`."""
    root = repo_root_of(repo_root)
    db = db_path(root)
    out: dict[str, Any] = {
        "db": str(db),
        "exists": db.is_file(),
        "schema_version": None,
        "doc_count": 0,
        "indexed_at": None,
        "layer_counts": {},
        "size_bytes": 0,
    }
    if not db.is_file():
        return out
    with _upper_read_lock(root):
        try:
            out["size_bytes"] = db.stat().st_size
        except OSError:
            out["size_bytes"] = 0

        conn: sqlite3.Connection | None = None
        try:
            try:
                conn = _connect_readonly_uri(db, immutable=False)
                meta = _read_meta(conn)
            except sqlite3.Error:
                if conn is not None:
                    conn.close()
                conn = _connect_readonly_uri(db, immutable=True)
                meta = _read_meta(conn)
            out["schema_version"] = meta.get("schema_version")
            out["indexed_at"] = meta.get("indexed_at")
            try:
                out["doc_count"] = int(meta.get("doc_count") or 0)
            except ValueError:
                out["doc_count"] = 0
            try:
                parsed_counts = json.loads(meta.get("layer_counts_json") or "{}")
                out["layer_counts"] = parsed_counts if isinstance(parsed_counts, dict) else {}
            except ValueError:
                out["layer_counts"] = {}
        except (sqlite3.Error, OSError) as exc:
            out["error"] = exc.__class__.__name__
        finally:
            if conn is not None:
                conn.close()
    return out


def _open_query_conn(
    root: Path,
    vault: Path | None = None,
) -> tuple[sqlite3.Connection, str]:
    """Open disk upper_fts.sqlite read-only, or transparently build an in-memory FTS5 index."""
    db = db_path(root)
    expected_fp = _vault_fingerprint(root, vault)
    if db.is_file():
        for immutable in (False, True):
            conn: sqlite3.Connection | None = None
            try:
                conn = _connect_readonly_uri(db, immutable=immutable)
                meta = _read_meta(conn)
                if meta.get("schema_version") == SCHEMA_VERSION:
                    stored_fp = meta.get("vault_fp")
                    if not stored_fp or stored_fp == expected_fp:
                        return conn, "disk"
                conn.close()
                conn = None
                break
            except (sqlite3.Error, OSError):
                if conn is not None:
                    conn.close()

    # Zero-write fallback for read-only sandboxes or fresh checkouts without upper_fts.sqlite.
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    docs = collect_upper_docs(root, vault)
    _populate_conn(mem, docs, vault_fp=expected_fp)
    return mem, "memory_fallback"


def _cognition_authority_rank(authority: str, pinned: int) -> tuple[int, int]:
    """Order strictly as: verified > confirmed > pinned boost > auto > needs_review."""
    auth = (authority or "auto").strip().lower()
    is_pinned = 1 if pinned else 0
    if auth == "verified":
        return (0, -is_pinned)
    if auth == "confirmed":
        return (1, -is_pinned)
    if is_pinned:
        return (2, 0 if auth == "auto" else 1)
    if auth == "auto":
        return (3, 0)
    if auth == "needs_review":
        return (4, 0)
    return (5, 0)


def _layer_sort_key(layer: str, item: dict[str, Any], score: float, stage: str) -> tuple[Any, ...]:
    stage_rank = 0 if stage == "exact" else 1
    updated = str(item.get("updated_at") or "")
    path = str(item.get("path") or "")
    pinned = 1 if item.get("pinned") else 0
    authority = str(item.get("authority") or "")

    if layer == "cognition":
        tier, pin_tie = _cognition_authority_rank(authority, pinned)
        return (tier, pin_tie, stage_rank, -score, _desc_str(updated), path)
    if layer == "safeguards":
        auth_rank = 0 if authority == "floor" else 1
        return (auth_rank, stage_rank, -score, _desc_str(updated), path)
    if layer == "assets":
        auth_rank = 0 if authority == "evergreen" else 1
        return (-pinned, auth_rank, stage_rank, -score, _desc_str(updated), path)
    return (stage_rank, -score, _desc_str(updated), path)


def _desc_str(value: str) -> tuple[int, ...]:
    """Invert characters for deterministic descending string ordering inside an ascending tuple."""
    if not value:
        return (1,)
    return tuple(-ord(ch) for ch in value) + (0,)


def _focused_snippet(content: str, fallback_snippet: str, query: str, root: Path) -> str:
    safe_content = _redact_upper(content or "", root)
    safe_fallback = _redact_upper(fallback_snippet or "", root)
    base = safe_content or safe_fallback
    if query and base:
        snip = F._snippet(base, query, width=SNIPPET_WIDTH)
    else:
        snip = safe_fallback or _compact_snippet(base, width=SNIPPET_WIDTH)
    return _redact_upper(snip, root)


def _normalize_layers(layers: Iterable[str] | str | None) -> list[str] | None:
    if layers is None:
        return None
    raw_items: list[str] = []
    if isinstance(layers, str):
        raw_items = [p.strip().lower() for p in layers.split(",") if p.strip()]
    else:
        for item in layers:
            for p in str(item or "").split(","):
                if p.strip():
                    raw_items.append(p.strip().lower())
    if not raw_items:
        return None
    alias_map = {
        "hypotheses": ["hypothesis"],
        "knowledge_and_assets": ["knowledge", "assets"],
        "live-notes": ["live_notes"],
    }
    out: list[str] = []
    for tok in raw_items:
        mapped = alias_map.get(tok, [tok])
        for layer in mapped:
            if layer in VALID_LAYERS and layer not in out:
                out.append(layer)
    return out


def _domain_matches(domain_filter: str, row_domain: str, row_path: str) -> bool:
    needle = domain_filter.strip().lower()
    if not needle:
        return True
    dom_low = (row_domain or "").lower()
    path_low = (row_path or "").lower()
    if needle in dom_low or needle in path_low:
        return True
    tokens = [t.strip() for t in re.split(r"[,;\s/]+", dom_low) if t.strip()]
    return needle in tokens


def search_upper(
    repo_root: Path | None = None,
    query: str = "",
    *,
    queries: Iterable[str] | None = None,
    vault: Path | None = None,
    layers: Iterable[str] | str | None = None,
    domain: str | None = None,
    limit_per_layer: int = 5,
) -> dict[str, Any]:
    """Search upper spaces via FTS5 (exact + 2-gram fallback) with per-layer authority ranking.

    When multiple ``queries`` are supplied, executes all variants on a single read-only
    connection (preserving single-build ``:memory:`` fallback), deduplicates hits by
    ``(layer, path)``, and ranks strictly by ``_layer_sort_key`` so authority hierarchy
    and ``exact > relaxed_2gram`` are never degraded.
    """
    root = repo_root_of(repo_root)
    query_list: list[str] = []
    seen_q: set[str] = set()
    if query and str(query).strip():
        q0 = str(query).strip()
        seen_q.add(q0)
        query_list.append(q0)
    if queries is not None:
        if isinstance(queries, (str, bytes)):
            raise ValueError("parameter 'queries' must be an iterable of strings")
        for raw_q in queries:
            s = str(raw_q or "").strip()
            if s and s not in seen_q:
                seen_q.add(s)
                query_list.append(s)

    primary_q = query_list[0] if query_list else ""
    dom_filter = (domain or "").strip() or None
    norm_layers = _normalize_layers(layers)
    lim = max(1, int(limit_per_layer))

    if not query_list and not dom_filter:
        return {
            "query": primary_q,
            "source": "none",
            "by_layer": {},
            "total_hits": 0,
        }

    best_by_layer_path: dict[tuple[str, str], tuple[tuple[Any, ...], dict[str, Any]]] = {}
    with _upper_read_lock(root):
        conn, source_mode = _open_query_conn(root, vault)
        try:
            if not query_list and dom_filter:
                # Domain-scoped browse without a keyword query.
                where = ["authority != 'superseded'"]
                params: list[Any] = []
                if norm_layers is not None:
                    if not norm_layers:
                        return {"query": primary_q, "source": source_mode, "by_layer": {}, "total_hits": 0}
                    placeholders = ",".join("?" for _ in norm_layers)
                    where.append(f"layer IN ({placeholders})")
                    params.extend(norm_layers)
                sql = (
                    "SELECT doc_id, layer, space, authority, pinned, domain, title, path, "
                    "updated_at, snippet, content FROM upper_entries WHERE " + " AND ".join(where)
                )
                rows = conn.execute(sql, params).fetchall()
                grouped: dict[str, list[tuple[tuple[Any, ...], dict[str, Any]]]] = {}
                for row in rows:
                    if not _domain_matches(dom_filter, str(row["domain"] or ""), str(row["path"] or "")):
                        continue
                    layer = str(row["layer"])
                    pinned_bool = str(row["pinned"]) in ("1", "true", "True")
                    item: dict[str, Any] = {
                        "layer": layer,
                        "authority": str(row["authority"] or ""),
                        "pinned": pinned_bool,
                        "title": _redact_upper(str(row["title"] or ""), root),
                        "path": str(row["path"] or ""),
                        "updated_at": str(row["updated_at"] or ""),
                        "snippet": _focused_snippet(
                            str(row["content"] or ""), str(row["snippet"] or ""), "", root
                        ),
                    }
                    if str(row["domain"] or ""):
                        item["domain"] = str(row["domain"])
                    key = _layer_sort_key(layer, item, 1.0, "exact")
                    grouped.setdefault(layer, []).append((key, item))
                by_layer: dict[str, list[dict[str, Any]]] = {}
                for layer, entries in grouped.items():
                    entries.sort(key=lambda pair: pair[0])
                    by_layer[layer] = [pair[1] for pair in entries[:lim]]
                return {
                    "query": primary_q,
                    "source": source_mode,
                    "by_layer": by_layer,
                    "total_hits": sum(len(v) for v in by_layer.values()),
                }

            target_layers = list(norm_layers) if norm_layers is not None else list(VALID_LAYERS)
            if not target_layers:
                return {"query": primary_q, "source": source_mode, "by_layer": {}, "total_hits": 0}

            def run_layer_sql(layer_name: str, match_expr: str) -> list[sqlite3.Row]:
                # Query per layer without a premature global LIMIT so neither cross-layer
                # volume nor low-authority BM25 matches can starve verified/domain hits.
                sql = (
                    "SELECT doc_id, layer, space, authority, pinned, domain, title, path, "
                    "updated_at, snippet, content, "
                    "bm25(upper_entries, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2.0, 3.0, 1.5, 1.0) AS rank "
                    "FROM upper_entries "
                    "WHERE upper_entries MATCH ? AND layer = ? AND authority != 'superseded' "
                    "ORDER BY rank"
                )
                return conn.execute(sql, [match_expr, layer_name]).fetchall()

            for vq in query_list:
                match = F.build_match(vq)
                if not match:
                    continue
                fts_terms, raw_terms = F.build_relaxed_terms(vq)
                relaxed_match = " OR ".join(fts_terms) if len(fts_terms) >= 2 else ""
                if relaxed_match == match:
                    relaxed_match = ""
                min_cov = 2 if len(raw_terms) >= 3 else 1

                for layer in VALID_LAYERS:
                    if layer not in target_layers:
                        continue
                    exact_rows = run_layer_sql(layer, match)
                    relaxed_rows = run_layer_sql(layer, relaxed_match) if relaxed_match else []
                    if not exact_rows and not relaxed_rows:
                        continue

                    scored: dict[str, tuple[float, str, sqlite3.Row]] = {}
                    for row in exact_rows:
                        if dom_filter and not _domain_matches(
                            dom_filter, str(row["domain"] or ""), str(row["path"] or "")
                        ):
                            continue
                        doc_id = str(row["doc_id"])
                        base = max(1e-9, -float(row["rank"]))
                        scored[doc_id] = (base * 1.5, "exact", row)

                    if relaxed_rows and raw_terms:
                        for row in relaxed_rows:
                            doc_id = str(row["doc_id"])
                            if doc_id in scored:
                                continue
                            if dom_filter and not _domain_matches(
                                dom_filter, str(row["domain"] or ""), str(row["path"] or "")
                            ):
                                continue
                            hay = " ".join(
                                [
                                    str(row["title"] or ""),
                                    str(row["domain"] or ""),
                                    str(row["path"] or ""),
                                    str(row["content"] or ""),
                                ]
                            ).lower()
                            matched_terms = sum(1 for t in raw_terms if t.lower() in hay)
                            if matched_terms < min_cov:
                                continue
                            cov_ratio = matched_terms / float(len(raw_terms))
                            base = max(1e-9, -float(row["rank"]))
                            scored[doc_id] = (base * (0.5 + 0.5 * cov_ratio), "relaxed_2gram", row)

                    for score, stage, row in scored.values():
                        if str(row["authority"] or "").lower() == "superseded":
                            continue
                        pinned_bool = str(row["pinned"]) in ("1", "true", "True")
                        item = {
                            "layer": layer,
                            "authority": str(row["authority"] or ""),
                            "pinned": pinned_bool,
                            "title": _redact_upper(str(row["title"] or ""), root),
                            "path": str(row["path"] or ""),
                            "updated_at": str(row["updated_at"] or ""),
                            "snippet": _focused_snippet(
                                str(row["content"] or ""), str(row["snippet"] or ""), vq, root
                            ),
                        }
                        if str(row["domain"] or ""):
                            item["domain"] = str(row["domain"])
                        sort_key = _layer_sort_key(layer, item, score, stage)
                        dedup_key = (layer, item["path"])
                        prev = best_by_layer_path.get(dedup_key)
                        if prev is None or sort_key < prev[0]:
                            best_by_layer_path[dedup_key] = (sort_key, item)
        finally:
            conn.close()

    by_layer_out: dict[str, list[dict[str, Any]]] = {}
    for layer in VALID_LAYERS:
        bucket = [pair for (lay, _path), pair in best_by_layer_path.items() if lay == layer]
        if bucket:
            bucket.sort(key=lambda pair: pair[0])
            by_layer_out[layer] = [pair[1] for pair in bucket[:lim]]

    return {
        "query": primary_q,
        "source": source_mode,
        "by_layer": by_layer_out,
        "total_hits": sum(len(v) for v in by_layer_out.values()),
    }
