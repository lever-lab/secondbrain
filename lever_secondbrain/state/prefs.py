"""Fast-channel live preferences store (stdlib only, Python 3.9+).

Manages ``02-spaces/state/live-preferences.md`` (localized Chinese:
``02-上层空间/事实与状态/实时偏好与当前配置.md``) with:
  * exclusive cross-platform file locking (`.runtime/locks/live_preferences.lock`)
  * atomic file replacement (temp file in same dir + fsync + os.replace)
  * append-only change log (``h1``, ``h2``, ...) preserving every previous value
  * preservation of unrelated prose/header lines in the file
  * strict isolation: never reads or modifies ``00-principles/``
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import difflib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import repo_root_of, state_dir

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_-]+)*$")
HISTORY_ID_RE = re.compile(r"^h(\d+)$")

EN_FILENAME = "live-preferences.md"
ZH_FILENAME = "实时偏好与当前配置.md"
NONE_MARKERS = {"", "(none)", "（无）", "-", "—"}

ACTIVE_HEADINGS = ("## 当前偏好", "## Current Preferences")
HISTORY_HEADINGS = ("## 变更记录（只追加）", "## 变更记录", "## Change Log (Append-Only)", "## Change Log")


class PrefError(ValueError):
    """Validation or lookup error for live preferences."""


@dataclasses.dataclass
class ActivePref:
    key: str
    value: str
    effective_date: str
    source: str


@dataclasses.dataclass
class HistoryEntry:
    history_id: str
    timestamp: str
    key: str
    action: str
    old: str
    new: str
    source: str
    note: str


@dataclasses.dataclass
class PrefDoc:
    lang: str
    preamble: str
    active: list[ActivePref]
    history: list[HistoryEntry]
    trailer: str


def _detect_lang(sdir: Path) -> str:
    if (sdir / ZH_FILENAME).is_file():
        return "zh"
    if (sdir / EN_FILENAME).is_file():
        return "en"
    return "zh" if not sdir.name.isascii() else "en"


def prefs_path(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    sdir = state_dir(root, vault)
    lang = _detect_lang(sdir)
    return sdir / (ZH_FILENAME if lang == "zh" else EN_FILENAME)


def _none_label(lang: str) -> str:
    return "（无）" if lang == "zh" else "(none)"


def _default_preamble(lang: str) -> str:
    if lang == "zh":
        return (
            "# 实时偏好与当前配置\n\n"
            "> **定位**：高时效 · 双向门 · 快通道。保存随阶段和工具变化的当前运行偏好、工具与套餐策略、协作习惯。\n"
            "> **写法**：按 `key` 覆盖当前值；每次变更把旧值、时间戳与来源追加到底部「变更记录」，随时可回滚。\n"
            "> **优先级**：本文件不是原则底线；`00-原则层/` 的硬底线永不被本文件覆盖。\n"
        )
    return (
        "# Live Preferences and Current Config\n\n"
        "> **Role**: High time sensitivity · two-way door · fast channel. Stores current tool choices, workflow preferences, and active habits.\n"
        "> **Contract**: Keyed upsert with an append-only change log below for full rollback history.\n"
        "> **Precedence**: Never overrides hard floors in `00-principles/`.\n"
    )


def _validate_key(key: str) -> str:
    cleaned = str(key or "").strip()
    if not cleaned or not KEY_RE.fullmatch(cleaned):
        raise PrefError(
            f"invalid preference key {key!r}; expected lowercase dot-separated identifier (e.g. 'engineering.primary_engine')"
        )
    return cleaned


def _validate_non_empty(value: str, field: str) -> str:
    cleaned = " ".join(str(value or "").splitlines()).strip()
    if not cleaned:
        raise PrefError(f"{field} must not be empty")
    return cleaned


def _escape_cell(text: str) -> str:
    cleaned = " ".join(str(text).splitlines()).strip()
    return cleaned.replace("|", "\\|")


def _unescape_cell(text: str) -> str:
    return text.strip().replace("\\|", "|")


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in stripped:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            buf.append(ch)
            escaped = True
        elif ch == "|":
            cells.append(_unescape_cell("".join(buf)))
            buf = []
        else:
            buf.append(ch)
    cells.append(_unescape_cell("".join(buf)))
    return cells


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells)


def _strip_key_ticks(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s.startswith("`") and s.endswith("`"):
        return s[1:-1].strip()
    return s


def _normalize_optional(raw: str) -> str:
    s = raw.strip()
    return "" if s in NONE_MARKERS else s


def _find_heading_index(lines: list[str], headings: tuple[str, ...]) -> int | None:
    for idx, line in enumerate(lines):
        if line.strip() in headings:
            return idx
    return None


def _parse_table_after(lines: list[str], heading_idx: int) -> tuple[list[list[str]], int]:
    """Return (data_rows, end_line_idx_exclusive) for the Markdown table following heading_idx."""
    i = heading_idx + 1
    n = len(lines)
    while i < n and not lines[i].strip():
        i += 1
    if i >= n or not lines[i].lstrip().startswith("|"):
        return [], i
    rows: list[list[str]] = []
    header_seen = False
    sep_seen = False
    while i < n and lines[i].lstrip().startswith("|"):
        cells = _split_md_row(lines[i])
        if not header_seen:
            header_seen = True
        elif not sep_seen and _is_separator_row(cells):
            sep_seen = True
        else:
            rows.append(cells)
        i += 1
    return rows, i


def parse_document(text: str, lang: str) -> PrefDoc:
    if not text.strip():
        return PrefDoc(lang=lang, preamble=_default_preamble(lang), active=[], history=[], trailer="")
    lines = text.splitlines()
    active_idx = _find_heading_index(lines, ACTIVE_HEADINGS)
    history_idx = _find_heading_index(lines, HISTORY_HEADINGS)

    if active_idx is None and history_idx is None:
        preamble = text.rstrip("\n") + "\n"
        return PrefDoc(lang=lang, preamble=preamble, active=[], history=[], trailer="")

    first_sec = min(idx for idx in (active_idx, history_idx) if idx is not None)
    preamble = "\n".join(lines[:first_sec]).rstrip("\n") + "\n"

    active: list[ActivePref] = []
    history: list[HistoryEntry] = []
    last_end = first_sec

    if active_idx is not None:
        rows, end = _parse_table_after(lines, active_idx)
        last_end = max(last_end, end)
        for cells in rows:
            if len(cells) < 4:
                continue
            k = _strip_key_ticks(cells[0])
            if not k:
                continue
            active.append(ActivePref(key=k, value=cells[1], effective_date=cells[2], source=cells[3]))

    if history_idx is not None:
        rows, end = _parse_table_after(lines, history_idx)
        last_end = max(last_end, end)
        for cells in rows:
            padded = cells + [""] * (8 - len(cells))
            hid = padded[0].strip()
            if not hid:
                continue
            history.append(
                HistoryEntry(
                    history_id=hid,
                    timestamp=padded[1].strip(),
                    key=_strip_key_ticks(padded[2]),
                    action=padded[3].strip(),
                    old=_normalize_optional(padded[4]),
                    new=_normalize_optional(padded[5]),
                    source=padded[6].strip(),
                    note=_normalize_optional(padded[7]),
                )
            )

    trailer_lines = lines[last_end:]
    trailer = "\n".join(trailer_lines).strip("\n")
    return PrefDoc(lang=lang, preamble=preamble, active=active, history=history, trailer=trailer)


def render_document(doc: PrefDoc) -> str:
    none_lbl = _none_label(doc.lang)
    parts: list[str] = [doc.preamble.rstrip("\n")]

    if doc.lang == "zh":
        parts.append("\n\n## 当前偏好\n\n| key | 内容 | 生效日期 | 来源 |\n| --- | --- | --- | --- |")
    else:
        parts.append("\n\n## Current Preferences\n\n| key | value | effective_date | source |\n| --- | --- | --- | --- |")

    for item in doc.active:
        parts.append(
            f"\n| `{_escape_cell(item.key)}` | {_escape_cell(item.value)} | "
            f"{_escape_cell(item.effective_date)} | {_escape_cell(item.source)} |"
        )

    if doc.lang == "zh":
        parts.append(
            "\n\n## 变更记录（只追加）\n\n"
            "| 编号 | 时间 | key | 动作 | 旧值 | 新值 | 来源 | 备注 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |"
        )
    else:
        parts.append(
            "\n\n## Change Log (Append-Only)\n\n"
            "| id | timestamp | key | action | old | new | source | note |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |"
        )

    for entry in doc.history:
        old_s = _escape_cell(entry.old) if entry.old else none_lbl
        new_s = _escape_cell(entry.new) if entry.new else none_lbl
        note_s = _escape_cell(entry.note) if entry.note else none_lbl
        parts.append(
            f"\n| {_escape_cell(entry.history_id)} | {_escape_cell(entry.timestamp)} | "
            f"`{_escape_cell(entry.key)}` | {_escape_cell(entry.action)} | "
            f"{old_s} | {new_s} | {_escape_cell(entry.source)} | {note_s} |"
        )

    if doc.trailer.strip():
        parts.append("\n\n" + doc.trailer.strip())

    return "".join(parts) + "\n"


def _next_history_id(history: list[HistoryEntry]) -> str:
    max_num = 0
    for item in history:
        m = HISTORY_ID_RE.match(item.history_id.strip())
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"h{max_num + 1}"


def _now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


@contextlib.contextmanager
def _prefs_lock(repo_root: Path):
    lock_path = repo_root / ".runtime" / "locks" / "live_preferences.lock"
    with file_lock(lock_path):
        yield


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _unified_diff(before: str, after: str, filename: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def brief_path(repo_root: Path | None = None) -> Path:
    return repo_root_of(repo_root) / ".runtime" / "state" / "live-brief.md"


def render_brief(doc: PrefDoc, *, source_path: Path | None = None) -> str:
    """Compile a minimal single-file projection containing only active preferences."""
    now = _now_iso()
    if doc.lang == "zh":
        lines = [
            "# 活跃偏好极简投影（自动派生，只读）",
            f"<!-- generated_at: {now} | active: {len(doc.active)} -->",
            "",
        ]
        if not doc.active:
            lines.append("- （当前无活跃偏好）")
        else:
            for item in doc.active:
                lines.append(f"- `{item.key}`: {item.value}（{item.effective_date}，{item.source}）")
    else:
        lines = [
            "# Active Preferences Brief (Derived, Read-Only)",
            f"<!-- generated_at: {now} | active: {len(doc.active)} -->",
            "",
        ]
        if not doc.active:
            lines.append("- (no active preferences)")
        else:
            for item in doc.active:
                lines.append(f"- `{item.key}`: {item.value} ({item.effective_date}, {item.source})")
    if source_path is not None:
        lines.append("")
        lines.append(f"<!-- source: {source_path.name} -->")
    return "\n".join(lines) + "\n"


def _write_brief_unlocked(root: Path, src: Path, doc: PrefDoc) -> Path:
    target = brief_path(root)
    _atomic_write(target, render_brief(doc, source_path=src))
    return target


def sync_brief(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    out_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deterministically compile active preferences into `.runtime/state/live-brief.md`."""
    root = repo_root_of(repo_root)
    src = prefs_path(root, vault)
    _, doc = _load_doc(src)
    target = out_path if out_path is not None else brief_path(root)
    rendered = render_brief(doc, source_path=src)
    if not dry_run:
        _atomic_write(target, rendered)
    return {
        "status": "dry_run" if dry_run else "updated",
        "path": str(target),
        "source_path": str(src),
        "active_count": len(doc.active),
        "content": rendered,
        "dry_run": dry_run,
    }


def _load_doc(path: Path) -> tuple[str, PrefDoc]:
    lang = "zh" if path.name == ZH_FILENAME else "en"
    if not path.is_file():
        return "", PrefDoc(lang=lang, preamble=_default_preamble(lang), active=[], history=[], trailer="")
    raw = path.read_text(encoding="utf-8")
    return raw, parse_document(raw, lang)


def set_pref(
    key: str,
    value: str,
    *,
    source: str,
    note: str = "",
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    k = _validate_key(key)
    v = _validate_non_empty(value, "value")
    src = _validate_non_empty(source, "source")
    note_clean = " ".join(str(note or "").splitlines()).strip()
    root = repo_root_of(repo_root)
    path = prefs_path(root, vault)

    with _prefs_lock(root):
        before, doc = _load_doc(path)
        existing = next((item for item in doc.active if item.key == k), None)
        old_val = existing.value if existing is not None else None
        if existing is not None and existing.value == v:
            return {
                "status": "unchanged",
                "key": k,
                "old": old_val,
                "new": v,
                "history_id": None,
                "path": str(path),
                "dry_run": dry_run,
            }

        now = _now_iso()
        hid = _next_history_id(doc.history)
        if existing is not None:
            existing.value = v
            existing.effective_date = now
            existing.source = src
        else:
            doc.active.append(ActivePref(key=k, value=v, effective_date=now, source=src))

        doc.history.append(
            HistoryEntry(
                history_id=hid,
                timestamp=now,
                key=k,
                action="set",
                old=old_val or "",
                new=v,
                source=src,
                note=note_clean,
            )
        )
        after = render_document(doc)
        if not dry_run:
            _atomic_write(path, after)
            _write_brief_unlocked(root, path, doc)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "updated",
        "key": k,
        "old": old_val,
        "new": v,
        "history_id": hid,
        "timestamp": now,
        "source": src,
        "path": str(path),
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, path.name)
    return out


def get_pref(
    key: str,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    k = _validate_key(key)
    root = repo_root_of(repo_root)
    path = prefs_path(root, vault)
    _, doc = _load_doc(path)
    existing = next((item for item in doc.active if item.key == k), None)
    if existing is None:
        archived = any(h.key == k for h in doc.history)
        detail = "archived" if archived else "not found"
        raise PrefError(f"preference key {k!r} is {detail}")
    return {
        "status": "ok",
        "key": existing.key,
        "value": existing.value,
        "effective_date": existing.effective_date,
        "source": existing.source,
        "path": str(path),
    }


def list_prefs(
    *,
    include_all: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    path = prefs_path(root, vault)
    _, doc = _load_doc(path)
    items: list[dict[str, Any]] = [
        {
            "key": item.key,
            "value": item.value,
            "effective_date": item.effective_date,
            "source": item.source,
            "status": "active",
        }
        for item in doc.active
    ]
    if include_all:
        active_keys = {item.key for item in doc.active}
        last_by_key: dict[str, HistoryEntry] = {}
        for h in doc.history:
            if h.key and h.key not in active_keys:
                last_by_key[h.key] = h
        for k in sorted(last_by_key):
            h = last_by_key[k]
            items.append(
                {
                    "key": k,
                    "value": None,
                    "last_value": h.old or h.new or None,
                    "effective_date": h.timestamp,
                    "source": h.source,
                    "status": "archived",
                    "history_id": h.history_id,
                }
            )
    return {
        "status": "ok",
        "path": str(path),
        "count": len(items),
        "include_all": include_all,
        "preferences": items,
    }


def unset_pref(
    key: str,
    *,
    source: str,
    note: str = "",
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    k = _validate_key(key)
    src = _validate_non_empty(source, "source")
    note_clean = " ".join(str(note or "").splitlines()).strip()
    root = repo_root_of(repo_root)
    path = prefs_path(root, vault)

    with _prefs_lock(root):
        before, doc = _load_doc(path)
        existing = next((item for item in doc.active if item.key == k), None)
        if existing is None:
            raise PrefError(f"active preference key {k!r} not found")
        old_val = existing.value
        doc.active = [item for item in doc.active if item.key != k]
        now = _now_iso()
        hid = _next_history_id(doc.history)
        doc.history.append(
            HistoryEntry(
                history_id=hid,
                timestamp=now,
                key=k,
                action="unset",
                old=old_val,
                new="",
                source=src,
                note=note_clean,
            )
        )
        after = render_document(doc)
        if not dry_run:
            _atomic_write(path, after)
            _write_brief_unlocked(root, path, doc)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "archived",
        "key": k,
        "old": old_val,
        "new": None,
        "history_id": hid,
        "timestamp": now,
        "source": src,
        "path": str(path),
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, path.name)
    return out


def rollback_pref(
    key: str,
    *,
    source: str,
    to_history_id: str | None = None,
    note: str = "",
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    k = _validate_key(key)
    src = _validate_non_empty(source, "source")
    note_clean = " ".join(str(note or "").splitlines()).strip()
    root = repo_root_of(repo_root)
    path = prefs_path(root, vault)

    with _prefs_lock(root):
        before, doc = _load_doc(path)
        key_history = [h for h in doc.history if h.key == k]
        if not key_history:
            raise PrefError(f"no history found for preference key {k!r}")

        if to_history_id:
            target_id = to_history_id.strip()
            match = next((h for h in key_history if h.history_id == target_id), None)
            if match is None:
                raise PrefError(f"history id {target_id!r} not found for key {k!r}")
            target_val = match.new if match.new else match.old
            if not target_val:
                raise PrefError(f"history id {target_id!r} has no restorable value")
            ref_note = f"rollback to {target_id}"
        else:
            latest = key_history[-1]
            if not latest.old:
                raise PrefError(f"no previous value to roll back to for key {k!r}")
            target_val = latest.old
            ref_note = f"rollback from {latest.history_id}"

        existing = next((item for item in doc.active if item.key == k), None)
        old_val = existing.value if existing is not None else None
        if old_val == target_val:
            return {
                "status": "unchanged",
                "key": k,
                "old": old_val,
                "new": target_val,
                "history_id": None,
                "path": str(path),
                "dry_run": dry_run,
            }

        now = _now_iso()
        hid = _next_history_id(doc.history)
        if existing is not None:
            existing.value = target_val
            existing.effective_date = now
            existing.source = src
        else:
            doc.active.append(ActivePref(key=k, value=target_val, effective_date=now, source=src))

        combined_note = f"{ref_note}; {note_clean}" if note_clean else ref_note
        doc.history.append(
            HistoryEntry(
                history_id=hid,
                timestamp=now,
                key=k,
                action="rollback",
                old=old_val or "",
                new=target_val,
                source=src,
                note=combined_note,
            )
        )
        after = render_document(doc)
        if not dry_run:
            _atomic_write(path, after)
            _write_brief_unlocked(root, path, doc)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "rolled_back",
        "key": k,
        "old": old_val,
        "new": target_val,
        "history_id": hid,
        "timestamp": now,
        "source": src,
        "path": str(path),
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, path.name)
    return out
