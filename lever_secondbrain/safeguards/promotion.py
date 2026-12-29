"""Deterministic promotion-candidate scanner (GOVERNANCE_AND_CHANNELS.md section 8.2).

Strict safety boundaries:
- Read-only against ``00-principles/`` (used only for duplicate/conflict checks).
- Append-only against ``02-spaces/safeguards/principle-promotion-queue.md``
  (localized Chinese: ``02-上层空间/防呆与复盘/原则与偏好候选队列.md``).
- Produces 0..N evidence-backed candidates with zero arbitrary count or expiry quotas.
- Supports ``--dry-run`` without touching any vault file.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from lever_secondbrain.runtime.paths import repo_root_of, resolve_text_dir, safeguards_dir
from lever_secondbrain.state import prefs as P

EN_QUEUE_FILENAME = "principle-promotion-queue.md"
ZH_QUEUE_FILENAME = "原则与偏好候选队列.md"
CANDIDATE_ID_RE = re.compile(r"<!--\s*sb-promo\s+id=([^\s]+)\s+key=([^\s]+)\s+hash=([^\s]+)\s*-->")


def _detect_lang(sdir: Path, lang: str | None = None) -> str:
    if lang in ("zh", "en"):
        return lang
    if (sdir / ZH_QUEUE_FILENAME).is_file():
        return "zh"
    if (sdir / EN_QUEUE_FILENAME).is_file():
        return "en"
    return "zh" if not sdir.name.isascii() else "en"


def queue_path(repo_root: Path | None = None, vault: Path | None = None, lang: str | None = None) -> Path:
    sdir = safeguards_dir(repo_root, vault)
    chosen = _detect_lang(sdir, lang)
    return sdir / (ZH_QUEUE_FILENAME if chosen == "zh" else EN_QUEUE_FILENAME)


def _principles_dir(repo_root: Path, vault: Path | None) -> Path:
    return resolve_text_dir(repo_root, "principles_layer", "vault/00-principles", vault)


def _load_principles_corpus(pdir: Path) -> list[tuple[str, str]]:
    """Read-only load of tracked/local principle files for duplicate checking."""
    if not pdir.is_dir():
        return []
    docs: list[tuple[str, str]] = []
    for md in sorted(pdir.rglob("*.md")):
        try:
            docs.append((md.relative_to(pdir).as_posix(), md.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
    return docs


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def _check_principles_overlap(key: str, value: str, corpus: list[tuple[str, str]]) -> list[str]:
    hits: list[str] = []
    key_low = key.lower()
    val_norm = _normalize_text(value)
    snippet = val_norm[:24] if len(val_norm) >= 12 else val_norm
    for rel, content in corpus:
        c_low = content.lower()
        c_norm = _normalize_text(content)
        if key_low in c_low or (snippet and len(snippet) >= 12 and snippet in c_norm):
            hits.append(rel)
    return hits


def _existing_queue_signatures(qpath: Path) -> set[tuple[str, str]]:
    if not qpath.is_file():
        return set()
    sigs: set[tuple[str, str]] = set()
    for line in qpath.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = CANDIDATE_ID_RE.search(line)
        if m:
            sigs.add((m.group(2), m.group(3)))
    return sigs


def _suggest_target(key: str) -> str:
    prefix = key.split(".", 1)[0].lower()
    if prefix in {"collaboration", "governance", "workflow", "engineering", "safety", "communication", "operations"}:
        return "sub-principles"
    return "live-preferences-review"


def _queue_header(lang: str) -> str:
    if lang == "zh":
        return (
            "# 原则与偏好候选队列\n\n"
            "> **定位**：由引擎按证据只追加写入的晋升候选队列；绝不自动修改 `00-原则层/`。\n"
            "> 仅经单一治理入口（本人确认 diff）后，候选才可晋升至 `00-原则层/细分原则/`。\n"
        )
    return (
        "# Principle & Preference Promotion Queue\n\n"
        "> **Role**: Append-only queue of evidence-backed promotion candidates; never modifies `00-principles/`.\n"
        "> Candidates move into `00-principles/sub-principles/` only through the single governance entry after explicit user diff approval.\n"
    )


def _format_candidate_block(item: dict[str, Any], lang: str) -> str:
    marker = f"<!-- sb-promo id={item['id']} key={item['key']} hash={item['value_hash']} -->"
    if lang == "zh":
        return (
            f"\n{marker}\n"
            f"### {item['id']} · `{item['key']}`\n"
            f"- **状态**：`{item['status']}`\n"
            f"- **建议归属**：`{item['suggested_target']}`\n"
            f"- **来源坐标**：`{item['coordinate']}`（历史变更次数：{item['history_events']}，生效时间：{item['effective_date']}，来源：{item['source']}）\n"
            f"- **提炼内容**：{item['value']}\n"
            f"- **查重与冲突检查**：{item['dedup_check']}\n"
        )
    return (
        f"\n{marker}\n"
        f"### {item['id']} · `{item['key']}`\n"
        f"- **Status**: `{item['status']}`\n"
        f"- **Suggested Target**: `{item['suggested_target']}`\n"
        f"- **Coordinate**: `{item['coordinate']}` (history events: {item['history_events']}, effective: {item['effective_date']}, source: {item['source']})\n"
        f"- **Candidate**: {item['value']}\n"
        f"- **Duplicate/Conflict Check**: {item['dedup_check']}\n"
    )


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def scan_promotions(
    *,
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Scan active live preferences for promotion candidates and append deduplicated entries."""
    root = repo_root_of(repo_root)
    sdir = safeguards_dir(root, vault)
    chosen_lang = _detect_lang(sdir, lang)
    qpath = queue_path(root, vault, chosen_lang)
    ppath = P.prefs_path(root, vault)
    pdir = _principles_dir(root, vault)

    _, doc = P._load_doc(ppath)
    corpus = _load_principles_corpus(pdir)
    existing_sigs = _existing_queue_signatures(qpath)

    history_counts: dict[str, int] = {}
    for h in doc.history:
        history_counts[h.key] = history_counts.get(h.key, 0) + 1

    today_tag = dt.date.today().strftime("%Y%m%d")
    candidates: list[dict[str, Any]] = []
    skipped_duplicates: list[dict[str, Any]] = []

    try:
        prefs_rel = ppath.relative_to(root).as_posix()
    except ValueError:
        prefs_rel = ppath.name

    for item in doc.active:
        val_hash = hashlib.sha256(item.value.encode("utf-8")).hexdigest()[:10]
        if (item.key, val_hash) in existing_sigs:
            skipped_duplicates.append({"key": item.key, "reason": "already_in_queue"})
            continue
        overlap = _check_principles_overlap(item.key, item.value, corpus)
        if overlap:
            skipped_duplicates.append({"key": item.key, "reason": "covered_in_principles", "files": overlap})
            continue
        cid = f"P-{today_tag}-{val_hash[:6]}"
        dedup_note = (
            "未在 00-原则层/ 或候选队列发现重复项"
            if chosen_lang == "zh"
            else "no duplicate found in 00-principles/ or promotion queue"
        )
        candidates.append({
            "id": cid,
            "key": item.key,
            "value": item.value,
            "value_hash": val_hash,
            "effective_date": item.effective_date,
            "source": item.source,
            "history_events": history_counts.get(item.key, 1),
            "coordinate": f"{prefs_rel}#{item.key}",
            "suggested_target": _suggest_target(item.key),
            "dedup_check": dedup_note,
            "status": "pending",
        })

    appended = 0
    if candidates and not dry_run:
        base_text = qpath.read_text(encoding="utf-8") if qpath.is_file() else _queue_header(chosen_lang)
        chunks = [_format_candidate_block(c, chosen_lang) for c in candidates]
        updated = base_text.rstrip("\n") + "\n" + "".join(chunks)
        _atomic_write(qpath, updated)
        appended = len(candidates)

    return {
        "status": "dry_run" if dry_run else "ok",
        "dry_run": dry_run,
        "lang": chosen_lang,
        "queue_path": str(qpath),
        "prefs_path": str(ppath),
        "active_prefs_scanned": len(doc.active),
        "candidates_found": len(candidates),
        "appended": appended,
        "skipped_duplicates": skipped_duplicates,
        "candidates": candidates,
    }
