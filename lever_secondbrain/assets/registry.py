"""Governed external asset registry and admission/retirement lifecycle (stdlib only, Python 3.9+).

Stores a lightweight Markdown pointer registry at ``<assets_dir>/asset-registry.md``
(or localized Chinese ``\u8d44\u4ea7\u603b\u6e05\u5355.md``) while keeping raw deliverables outside
``vault/`` under either:

  * ``mode = "managed"`` mounts: owned external library where ``register --file``
    copies files to ``<mount_root>/<category>/<YYYY-MM-DD>__<safe_name>`` without
    removing the source file, and ``retire`` moves retired files into
    ``<mount_root>/_trash/YYYY-MM/<id>__<filename>`` (reversible two-way door).
  * ``mode = "readonly"`` mounts: in-place pointers to external directories or Git
    repositories registered via ``register --uri`` with zero duplication; ``retire``
    only updates the registry and NEVER moves, edits, or deletes the original file.

Physical deletion is NEVER performed by this module. ``gc-plan`` is strictly
read-only and summarizes ``_trash/`` contents for explicit human confirmation.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import difflib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.capture.writer import load_paths
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.media.mounts import (
    MediaError,
    check_mounts as _check_mounts,
    default_config_path as _default_mounts_config,
    ensure_within_mount,
    list_mounts as _list_mounts,
    load_mounts as _load_mounts,
    parse_scheme_uri,
    resolve_local_root,
    resolve_scheme_uri,
)
from lever_secondbrain.runtime.paths import assets_dir, repo_root_of
from lever_secondbrain.runtime.privacy import custom_asset_block_kinds, sensitive_kinds

ASSET_SCHEME = "asset://"
ASSETS_MOUNTS_REL = Path(".runtime") / "assets_mounts.toml"
MOUNT_EXTRA_FIELDS = ("mode",)

EN_FILENAME = "asset-registry.md"
ZH_FILENAME = "\u8d44\u4ea7\u603b\u6e05\u5355.md"

VALID_STATUSES = ("working", "evergreen", "superseded", "retired")
ADMISSION_STATUSES = ("working", "evergreen")
PROMOTE_TARGETS = ("working", "evergreen")

CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
ASSET_ID_RE = re.compile(r"^A-(\d{8})-(\d+)$")
SWALLOWED_ASSET_ROW_RE = re.compile(r"^\|\s*`?A-\d{8}-\d+`?\s*\|")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
SUMMARY_COMMENT_RE = re.compile(r"^<!--\s*sb-assets:\s*.*-->$")
META_COMMENT_PREFIX_RE = re.compile(r"^<!--\s*sb-assets-meta:")
META_COMMENT_RE = re.compile(r"^<!--\s*sb-assets-meta:\s*(\{.*\})\s*-->$")

SECTION_HEADINGS = ("## Assets", "## \u8d44\u4ea7\u6e05\u5355")
NONE_MARKERS = {"", "-", "(none)", "\uff08\u65e0\uff09"}

PROTECTED_KEYWORDS: tuple[str, ...] = (
    "\u6211\u7684\u8bb0\u5f55",
    "\u53d7\u4fdd\u62a4\u8d44\u6599",
    "\u5bc6\u5c01\u5e95\u7a3f",
    "\u65e7\u9605\u8bfb\u526f\u672c",
    "\u5bfc\u51fa",
    "\u5907\u4efd",
    "ai-stop",
    "\u7981\u6b62\u8bfb\u53d6",
)

_AI_STOP_LINE_RE = re.compile(
    r"(?i)(?:^|[\s#:/<>\[\](),.'\"`-])ai-stop(?:$|[\s:/<>\[\](),.'\"`-])"
)
_FILE_SCAN_BYTES = 262144  # 256 KiB physical read cap for admission scanning
_FILE_HEADER_LINES = 25


class AssetError(ValueError):
    """Validation, mount safety, admission gate, or lifecycle error for assets."""


@dataclasses.dataclass
class AssetRecord:
    id: str
    title: str
    category: str
    uri: str
    status: str
    origin: str
    source_coord: str = ""
    topics: list[str] = dataclasses.field(default_factory=list)
    summary: str = ""
    replaced_by: str = ""
    updated_at: str = ""
    retired_reason: str = ""
    trashed_path: str = ""
    pinned: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "uri": self.uri,
            "status": self.status,
            "origin": self.origin,
            "source_coord": self.source_coord,
            "topics": list(self.topics),
            "summary": self.summary,
            "replaced_by": self.replaced_by,
            "updated_at": self.updated_at,
            "retired_reason": self.retired_reason,
            "trashed_path": self.trashed_path,
            "pinned": bool(self.pinned),
        }


@dataclasses.dataclass
class AssetDoc:
    lang: str
    preamble: str
    assets: list[AssetRecord]
    trailer: str


def default_mounts_config(repo_root: Path | None = None) -> Path:
    return _default_mounts_config(repo_root, default_rel=ASSETS_MOUNTS_REL)


def _detect_lang(adir: Path) -> str:
    if (adir / ZH_FILENAME).is_file():
        return "zh"
    if (adir / EN_FILENAME).is_file():
        return "en"
    return "zh" if not adir.name.isascii() else "en"


def registry_path(repo_root: Path | None = None, vault: Path | None = None) -> Path:
    root = repo_root_of(repo_root)
    adir = assets_dir(root, vault)
    lang = _detect_lang(adir)
    return adir / (ZH_FILENAME if lang == "zh" else EN_FILENAME)


def _default_preamble(lang: str) -> str:
    if lang == "zh":
        return (
            "# \u8d44\u4ea7\u603b\u6e05\u5355\n\n"
            "> **\u5b9a\u4f4d**\uff1a\u5916\u90e8 AI \u751f\u4ea7\u8d44\u6599\u4e0e\u9879\u76ee\u53ea\u8bfb\u8d44\u4ea7\u7684\u8f7b\u91cf\u6307\u9488\u603b\u53f0\u8d26\u3002\n"
            "> **\u89c4\u5219**\uff1a\u4ec5\u8bb0\u5f55 `asset://<mount>/<rel_path>` \u903b\u8f91\u6307\u9488\u4e0e\u51c6\u5165/\u9000\u51fa\u72b6\u6001\uff1b"
            "\u5b9e\u4f53\u6587\u4ef6\u7edf\u4e00\u5b58\u4e8e `vault/` \u5916\u90e8\u6302\u8f7d\u76ee\u5f55\u3002\n"
        )
    return (
        "# Asset Registry\n\n"
        "> **Role**: Lightweight pointer catalog for external AI deliverables and read-only project artifacts.\n"
        "> **Contract**: Stores `asset://<mount>/<rel_path>` pointers and lifecycle metadata only; "
        "raw deliverables live outside `vault/`.\n"
    )


def _now_dt() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _now_iso(now: dt.datetime | None = None) -> str:
    return (now or _now_dt()).isoformat(timespec="seconds")


def _single_line(value: str) -> str:
    text = str(value or "")
    text = text.replace("\u2028", " ").replace("\u2029", " ").replace("\x85", " ")
    return " ".join(text.splitlines()).strip()


def _escape_cell(text: str) -> str:
    return _single_line(text).replace("\\", "\\\\").replace("|", "\\|")


def _unescape_cell(text: str) -> str:
    s = text.strip()
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n and s[i + 1] in ("\\", "|"):
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _strip_ticks(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s.startswith("`") and s.endswith("`"):
        return s[1:-1].strip()
    return s


def _normalize_optional(raw: str) -> str:
    s = raw.strip()
    return "" if s in NONE_MARKERS else s


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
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
    tail = "".join(buf)
    if tail.strip():
        cells.append(_unescape_cell(tail))
    return cells


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells)


def _parse_topics(raw: str | Iterable[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,;\uff0c\uff1b]+", raw)
    else:
        parts = [str(item) for item in raw]
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        cleaned = _single_line(part)
        if not cleaned or cleaned in NONE_MARKERS:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _validate_category(category: str) -> str:
    cleaned = str(category or "").strip().lower()
    if not cleaned or not CATEGORY_RE.fullmatch(cleaned):
        raise AssetError(
            f"invalid category {category!r}; expected lowercase slug matching [a-z0-9][a-z0-9_-]*"
        )
    if cleaned == "_trash" or cleaned.startswith("_"):
        raise AssetError(f"reserved category {category!r} is not allowed")
    return cleaned


def _validate_status(status: str, *, allowed: tuple[str, ...] = VALID_STATUSES) -> str:
    cleaned = str(status or "").strip().lower()
    if cleaned not in allowed:
        raise AssetError(f"invalid status {status!r}; expected one of: {', '.join(allowed)}")
    return cleaned


def _normalize_origin(origin: str | None, today_str: str) -> str:
    cleaned = _single_line(origin or "") or "manual"
    if DATE_RE.search(cleaned):
        return cleaned
    return f"{cleaned}@{today_str}"


def _safe_filename(raw_name: str) -> str:
    base = Path(raw_name).name
    if not base or base in (".", ".."):
        raise AssetError(f"invalid source filename {raw_name!r}")
    p = Path(base)
    suffix = re.sub(r"[^A-Za-z0-9.]", "", p.suffix)
    stem = p.stem
    stem = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "-", stem)
    stem = re.sub(r"-{2,}", "-", stem).strip(".-_")
    if not stem:
        stem = "asset"
    return f"{stem}{suffix}"


def _find_protected_keyword(text: str) -> str | None:
    raw = str(text or "")
    low = raw.lower()
    for kw in PROTECTED_KEYWORDS:
        if kw.isascii():
            if kw.lower() in low:
                return kw
        elif kw in raw:
            return kw
    return None


def _check_admission_gates(
    *,
    repo_root: Path,
    title: str,
    summary: str,
    topics: list[str],
    uri: str,
    origin: str,
    source_coord: str,
    source_file: Path | None = None,
    raw_source_file: Path | None = None,
    target_file: Path | None = None,
) -> None:
    fields: list[tuple[str, str]] = [
        ("title", title),
        ("summary", summary),
        ("uri", uri),
        ("origin", origin),
        ("source_coord", source_coord),
    ]
    for idx, topic in enumerate(topics):
        fields.append((f"topics[{idx}]", topic))

    for name, value in fields:
        if not value:
            continue
        kw = _find_protected_keyword(value)
        if kw is not None:
            raise AssetError(f"admission blocked: protected keyword {kw!r} found in {name}")
        kinds = sensitive_kinds(value, repo_root)
        if kinds:
            raise AssetError(
                f"admission blocked: sensitive content ({', '.join(kinds)}) found in {name}"
            )

    for path_label, checked_path in (
        ("source file", raw_source_file),
        ("source file", source_file),
        ("asset URI target", target_file),
    ):
        if checked_path is None:
            continue
        for seg in checked_path.parts:
            kw = _find_protected_keyword(seg)
            if kw is not None:
                raise AssetError(f"admission blocked: protected path segment {kw!r} in {path_label}")
        name_kinds = sensitive_kinds(checked_path.name, repo_root)
        if name_kinds:
            raise AssetError(
                f"admission blocked: sensitive pattern ({', '.join(name_kinds)}) in {path_label} name"
            )

    scan_path = source_file if source_file is not None else target_file
    if scan_path is not None and scan_path.is_file():
        try:
            with scan_path.open("rb") as fh:
                raw_bytes = fh.read(_FILE_SCAN_BYTES)
        except OSError as exc:
            raise AssetError(f"cannot read file for admission check: {exc}") from exc
        if b"\x00" not in raw_bytes[:4096]:
            text = raw_bytes.decode("utf-8", errors="ignore")
            lines = text.splitlines()
            in_frontmatter = bool(lines) and lines[0].strip() == "---"
            fm_end = len(lines)
            if in_frontmatter:
                for idx in range(1, min(len(lines), 80)):
                    if lines[idx].strip() == "---":
                        fm_end = idx
                        break
            header_limit = max(_FILE_HEADER_LINES, fm_end if in_frontmatter else 0)
            for idx, line in enumerate(lines[:header_limit]):
                if "\u7981\u6b62\u8bfb\u53d6" in line:
                    raise AssetError("admission blocked: file carries protected marker '\u7981\u6b62\u8bfb\u53d6'")
                if _AI_STOP_LINE_RE.search(line):
                    # Block explicit ai-stop directives/tags/frontmatter markers.
                    stripped = line.strip()
                    if (
                        (in_frontmatter and idx <= fm_end)
                        or stripped.lower() == "ai-stop"
                        or stripped.startswith("#")
                        or stripped.startswith("<!--")
                        or stripped.startswith(">")
                        or "ai-stop:" in stripped.lower()
                        or "#ai-stop" in stripped.lower()
                    ):
                        raise AssetError("admission blocked: file carries protected marker 'ai-stop'")

            file_kinds = sensitive_kinds(text, repo_root)
            block_set = frozenset({"secret"}) | custom_asset_block_kinds(repo_root)
            blocked_file_kinds = [k for k in file_kinds if k in block_set]
            if blocked_file_kinds:
                raise AssetError(
                    "admission blocked: sensitive content "
                    f"({', '.join(blocked_file_kinds)}) detected inside file"
                )


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no", ""):
        return False
    return False


def _format_governance(rec: AssetRecord) -> str:
    parts: list[str] = []
    if rec.pinned:
        parts.append("pinned=true")
    if rec.source_coord:
        parts.append(f"coord={rec.source_coord}")
    if rec.replaced_by:
        parts.append(f"replaced_by={rec.replaced_by}")
    if rec.retired_reason:
        parts.append(f"reason={rec.retired_reason}")
    if rec.trashed_path:
        parts.append(f"trash={rec.trashed_path}")
    return "; ".join(parts) if parts else "-"


def _parse_governance_fallback(cell: str) -> dict[str, Any]:
    cleaned = _normalize_optional(cell)
    out: dict[str, Any] = {}
    if not cleaned:
        return out
    for part in cleaned.split(";"):
        item = part.strip()
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k == "pinned":
            out["pinned"] = v.lower() == "true"
        elif k == "coord":
            out["source_coord"] = v
        elif k == "replaced_by":
            out["replaced_by"] = v
        elif k == "reason":
            out["retired_reason"] = v
        elif k == "trash":
            out["trashed_path"] = v
    return out


def _parse_meta_comment_line(stripped_line: str) -> dict[str, Any]:
    m = META_COMMENT_RE.match(stripped_line)
    if not m:
        raise AssetError(
            "malformed asset registry: invalid sb-assets-meta comment syntax"
        )
    try:
        parsed_meta = json.loads(m.group(1))
    except ValueError as exc:
        raise AssetError(
            f"malformed asset registry: invalid JSON in sb-assets-meta comment ({exc})"
        ) from exc
    if not isinstance(parsed_meta, dict):
        raise AssetError(
            "malformed asset registry: sb-assets-meta JSON payload must be an object"
        )
    return parsed_meta


def parse_document(text: str, lang: str) -> AssetDoc:
    if not text.strip():
        return AssetDoc(lang=lang, preamble=_default_preamble(lang), assets=[], trailer="")

    lines = text.splitlines()
    sec_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() in SECTION_HEADINGS:
            sec_idx = idx
            break

    if sec_idx is None:
        for line in lines:
            stripped = line.strip()
            if META_COMMENT_PREFIX_RE.match(stripped):
                _parse_meta_comment_line(stripped)
        return AssetDoc(lang=lang, preamble=text.rstrip("\n") + "\n", assets=[], trailer="")

    for line in lines[:sec_idx]:
        stripped = line.strip()
        if META_COMMENT_PREFIX_RE.match(stripped):
            _parse_meta_comment_line(stripped)

    preamble_end = sec_idx
    while preamble_end > 0 and not lines[preamble_end - 1].strip():
        preamble_end -= 1
    if preamble_end > 0 and SUMMARY_COMMENT_RE.match(lines[preamble_end - 1].strip()):
        preamble_end -= 1
    preamble = "\n".join(lines[:preamble_end]).rstrip("\n") + "\n"

    i = sec_idx + 1
    n = len(lines)
    while i < n and not lines[i].strip():
        i += 1
    rows: list[list[str]] = []
    if i < n and lines[i].lstrip().startswith("|"):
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

    meta_map: dict[str, dict[str, Any]] = {}
    trailer_start = i
    scan_i = i
    while scan_i < n and not lines[scan_i].strip():
        scan_i += 1
    if scan_i < n:
        stripped_meta_line = lines[scan_i].strip()
        if META_COMMENT_PREFIX_RE.match(stripped_meta_line):
            meta_map = _parse_meta_comment_line(stripped_meta_line)
            trailer_start = scan_i + 1

    for raw_tline in lines[trailer_start:]:
        tline = raw_tline.strip()
        if SWALLOWED_ASSET_ROW_RE.match(tline) or META_COMMENT_PREFIX_RE.match(tline):
            raise AssetError(
                "malformed asset registry: table interrupted before asset row or metadata comment "
                f"({tline[:60]!r} found in trailer); fix table formatting before continuing"
            )

    assets: list[AssetRecord] = []
    for cells in rows:
        padded = cells + [""] * (10 - len(cells))
        aid = _strip_ticks(padded[0])
        if not aid:
            continue
        meta = meta_map.get(aid) if isinstance(meta_map.get(aid), dict) else {}
        gov_fb = _parse_governance_fallback(padded[8])
        topics = (
            _parse_topics(meta.get("topics"))
            if "topics" in meta
            else _parse_topics(padded[6])
        )
        status_val = str(meta["status"]).lower() if "status" in meta else _single_line(padded[3]).lower()
        raw_pinned = _parse_bool(meta["pinned"]) if "pinned" in meta else _parse_bool(gov_fb.get("pinned"))
        pinned_val = False if status_val in ("retired", "superseded") else raw_pinned
        assets.append(
            AssetRecord(
                id=aid,
                title=str(meta["title"]) if "title" in meta else _single_line(padded[1]),
                category=str(meta["category"]) if "category" in meta else _single_line(padded[2]),
                status=status_val,
                uri=str(meta["uri"]) if "uri" in meta else _strip_ticks(padded[4]),
                origin=str(meta["origin"]) if "origin" in meta else _single_line(padded[5]),
                source_coord=str(meta["source_coord"]) if "source_coord" in meta else str(gov_fb.get("source_coord") or ""),
                topics=topics,
                summary=str(meta["summary"]) if "summary" in meta else _normalize_optional(padded[7]),
                replaced_by=str(meta["replaced_by"]) if "replaced_by" in meta else str(gov_fb.get("replaced_by") or ""),
                updated_at=str(meta["updated_at"]) if "updated_at" in meta else _normalize_optional(padded[9]),
                retired_reason=str(meta["retired_reason"]) if "retired_reason" in meta else str(gov_fb.get("retired_reason") or ""),
                trashed_path=str(meta["trashed_path"]) if "trashed_path" in meta else str(gov_fb.get("trashed_path") or ""),
                pinned=pinned_val,
            )
        )

    trailer = "\n".join(lines[trailer_start:]).strip("\n")
    return AssetDoc(lang=lang, preamble=preamble, assets=assets, trailer=trailer)


def render_document(doc: AssetDoc, *, now: dt.datetime | None = None) -> str:
    active_count = sum(1 for a in doc.assets if a.status in ADMISSION_STATUSES)
    ts = _now_iso(now)
    parts: list[str] = [
        doc.preamble.rstrip("\n"),
        f"\n\n<!-- sb-assets: v1 | updated_at: {ts} | active: {active_count} | total: {len(doc.assets)} -->",
    ]
    if doc.lang == "zh":
        parts.append(
            "\n\n## \u8d44\u4ea7\u6e05\u5355\n\n"
            "| ID | \u6807\u9898 | \u5206\u7c7b | \u72b6\u6001 | URI | \u6765\u6e90 | "
            "\u4e3b\u9898 | \u6458\u8981 | \u6cbb\u7406\u4fe1\u606f | \u66f4\u65b0\u65f6\u95f4 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"
        )
    else:
        parts.append(
            "\n\n## Assets\n\n"
            "| ID | Title | Category | Status | URI | Origin | Topics | Summary | Governance | Updated |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"
        )

    meta_map: dict[str, dict[str, Any]] = {}
    for rec in doc.assets:
        topics_cell = ", ".join(rec.topics) if rec.topics else "-"
        summary_cell = rec.summary if rec.summary else "-"
        gov_cell = _format_governance(rec)
        updated_cell = rec.updated_at if rec.updated_at else "-"
        parts.append(
            f"\n| `{_escape_cell(rec.id)}` | {_escape_cell(rec.title)} | {_escape_cell(rec.category)} | "
            f"{_escape_cell(rec.status)} | `{_escape_cell(rec.uri)}` | {_escape_cell(rec.origin)} | "
            f"{_escape_cell(topics_cell)} | {_escape_cell(summary_cell)} | "
            f"{_escape_cell(gov_cell)} | {_escape_cell(updated_cell)} |"
        )
        entry_meta: dict[str, Any] = {
            "title": rec.title,
            "category": rec.category,
            "status": rec.status,
            "uri": rec.uri,
            "origin": rec.origin,
            "topics": list(rec.topics),
            "summary": rec.summary,
            "updated_at": rec.updated_at,
        }
        if rec.source_coord:
            entry_meta["source_coord"] = rec.source_coord
        if rec.replaced_by:
            entry_meta["replaced_by"] = rec.replaced_by
        if rec.retired_reason:
            entry_meta["retired_reason"] = rec.retired_reason
        if rec.trashed_path:
            entry_meta["trashed_path"] = rec.trashed_path
        if rec.pinned:
            entry_meta["pinned"] = True
        meta_map[rec.id] = entry_meta

    meta_json = (
        json.dumps(meta_map, ensure_ascii=False, separators=(",", ":"))
        .replace("-->", "--\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\x85", "\\u0085")
    )
    parts.append(f"\n\n<!-- sb-assets-meta: {meta_json} -->")

    if doc.trailer.strip():
        parts.append("\n\n" + doc.trailer.strip())

    return "".join(parts) + "\n"


def _load_doc(path: Path) -> tuple[str, AssetDoc]:
    lang = "zh" if path.name == ZH_FILENAME else "en"
    if not path.is_file():
        return "", AssetDoc(lang=lang, preamble=_default_preamble(lang), assets=[], trailer="")
    raw = path.read_text(encoding="utf-8")
    return raw, parse_document(raw, lang)


@contextlib.contextmanager
def _assets_lock(repo_root: Path):
    lock_path = repo_root / ".runtime" / "locks" / "assets.lock"
    with file_lock(lock_path):
        yield


def _atomic_write_text(path: Path, content: str) -> None:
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


def _exclusive_copy_file(src: Path, dest: Path) -> None:
    """Copy ``src`` to ``dest`` atomically with ``O_CREAT | O_EXCL`` so existing files are never overwritten."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(dest), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with src.open("rb") as rfh, os.fdopen(fd, "wb") as wfh:
            shutil.copyfileobj(rfh, wfh)
            wfh.flush()
            os.fsync(wfh.fileno())
        shutil.copystat(src, dest)
    except BaseException:
        try:
            dest.unlink()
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


def _next_asset_id(assets: list[AssetRecord], today: dt.date) -> str:
    ymd = today.strftime("%Y%m%d")
    max_seq = 0
    for rec in assets:
        m = ASSET_ID_RE.match(rec.id.strip())
        if m and m.group(1) == ymd:
            max_seq = max(max_seq, int(m.group(2)))
    return f"A-{ymd}-{max_seq + 1:02d}"


def _unique_dest_in_dir(parent: Path, filename: str) -> Path:
    candidate = parent / filename
    if not candidate.exists():
        return candidate
    p = Path(filename)
    stem, suffix = p.stem, p.suffix
    idx = 2
    while True:
        alt = parent / f"{stem}-{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


def _is_within_dir(path: Path, parent: Path) -> bool:
    try:
        common = os.path.commonpath([str(path.resolve()), str(parent.resolve())])
    except ValueError:
        return False
    return common == str(parent.resolve())


def _forbidden_isolation_roots(
    repo_root: Path,
    vault: Path | None = None,
) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    candidates: list[tuple[str, Path]] = [
        ("vault/", load_paths(repo_root)["vault"].resolve()),
        (".runtime/", (repo_root / ".runtime").resolve()),
    ]
    if vault is not None:
        candidates.append(("vault/", vault.resolve()))
    for label, path in candidates:
        if path not in seen:
            seen.add(path)
            roots.append((label, path))
    return roots


def _validate_asset_mounts(
    repo_root: Path,
    mounts: dict[str, dict[str, str]],
    *,
    vault: Path | None = None,
) -> None:
    forbidden_roots = _forbidden_isolation_roots(repo_root, vault)
    local_mounts: list[tuple[str, str, Path]] = []

    for name, spec in mounts.items():
        if spec.get("type") != "local_dir":
            continue
        raw_root = Path(spec["root"]).expanduser()
        resolved_root = resolve_local_root(spec["root"], repo_root)
        for seg in (*raw_root.parts, *resolved_root.parts):
            kw = _find_protected_keyword(seg)
            if kw is not None:
                raise AssetError(
                    f"mount {name!r}: root path contains protected segment {kw!r} ({resolved_root})"
                )
        for label, froot in forbidden_roots:
            if _is_within_dir(resolved_root, froot) or _is_within_dir(froot, resolved_root):
                raise AssetError(
                    f"mount {name!r}: asset mount root must not overlap {label} ({resolved_root})"
                )
        local_mounts.append((name, spec.get("mode", "readonly"), resolved_root))

    for idx_a in range(len(local_mounts)):
        name_a, mode_a, root_a = local_mounts[idx_a]
        for idx_b in range(idx_a + 1, len(local_mounts)):
            name_b, mode_b, root_b = local_mounts[idx_b]
            if mode_a != "managed" and mode_b != "managed":
                continue
            if _is_within_dir(root_a, root_b) or _is_within_dir(root_b, root_a):
                raise AssetError(
                    f"mounts {name_a!r} ({mode_a}) and {name_b!r} ({mode_b}) have overlapping roots "
                    f"({root_a} vs {root_b}); managed mounts must be isolated"
                )


def _assert_safe_mutation_target(
    target: Path,
    *,
    repo_root: Path,
    mounts: dict[str, dict[str, str]],
    vault: Path | None = None,
    action: str = "write",
) -> None:
    target_res = target.resolve()
    for label, froot in _forbidden_isolation_roots(repo_root, vault):
        if _is_within_dir(target_res, froot):
            raise AssetError(
                f"{action} blocked: target path {target_res} lies inside {label}"
            )
    for mname, spec in mounts.items():
        if spec.get("type") != "local_dir" or spec.get("mode", "readonly") != "readonly":
            continue
        ro_root = resolve_local_root(spec["root"], repo_root)
        if _is_within_dir(target_res, ro_root):
            raise AssetError(
                f"{action} blocked: target path {target_res} lies inside readonly mount {mname!r}"
            )


def _load_asset_mounts(
    repo_root: Path,
    config_path: Path | None = None,
    *,
    vault: Path | None = None,
) -> dict[str, dict[str, str]]:
    try:
        mounts = _load_mounts(
            repo_root,
            config_path,
            default_rel=ASSETS_MOUNTS_REL,
            extra_fields=MOUNT_EXTRA_FIELDS,
        )
    except MediaError as exc:
        raise AssetError(str(exc)) from exc
    _validate_asset_mounts(repo_root, mounts, vault=vault)
    return mounts


def list_asset_mounts(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    _load_asset_mounts(root, config_path, vault=vault)
    try:
        return _list_mounts(
            repo_root=root,
            config_path=config_path,
            default_rel=ASSETS_MOUNTS_REL,
            extra_fields=MOUNT_EXTRA_FIELDS,
        )
    except MediaError as exc:
        raise AssetError(str(exc)) from exc


def check_asset_mounts(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    _load_asset_mounts(root, config_path, vault=vault)
    try:
        return _check_mounts(
            repo_root=root,
            config_path=config_path,
            default_rel=ASSETS_MOUNTS_REL,
            extra_fields=MOUNT_EXTRA_FIELDS,
        )
    except MediaError as exc:
        raise AssetError(str(exc)) from exc


def resolve_asset_uri(
    uri: str,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    _load_asset_mounts(root, config_path, vault=vault)
    try:
        return resolve_scheme_uri(
            uri,
            ASSET_SCHEME,
            repo_root=root,
            config_path=config_path,
            default_rel=ASSETS_MOUNTS_REL,
            extra_fields=MOUNT_EXTRA_FIELDS,
        )
    except MediaError as exc:
        raise AssetError(str(exc)) from exc


def register_asset(
    *,
    title: str,
    category: str,
    file_path: Path | str | None = None,
    uri: str | None = None,
    mount: str = "library",
    status: str = "working",
    origin: str = "manual",
    source_coord: str = "",
    topics: str | Iterable[str] | None = None,
    summary: str = "",
    replaces: str | None = None,
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    if bool(file_path) == bool(uri):
        raise AssetError("provide exactly one of --file or --uri")

    clean_title = _single_line(title)
    if not clean_title:
        raise AssetError("title must not be empty")
    clean_category = _validate_category(category)
    clean_status = _validate_status(status, allowed=ADMISSION_STATUSES)
    clean_coord = _single_line(source_coord)
    clean_topics = _parse_topics(topics)
    clean_summary = _single_line(summary)
    ts_now = now or _now_dt()
    today = ts_now.date()
    today_str = today.isoformat()
    clean_origin = _normalize_origin(origin, today_str)

    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    mounts = _load_asset_mounts(root, config_path, vault=vault)

    copy_src: Path | None = None
    raw_copy_src: Path | None = None
    copy_dest: Path | None = None
    resolved_uri: str = ""
    mount_mode: str = ""
    target_for_scan: Path | None = None
    file_mount_name: str = ""
    file_mount_root: Path | None = None
    file_prefixed_name: str = ""

    if file_path is not None:
        src = Path(file_path).expanduser()
        src_unexpanded = src.absolute()
        for seg in src_unexpanded.parts:
            kw = _find_protected_keyword(seg)
            if kw is not None:
                raise AssetError(
                    f"admission blocked: protected path segment {kw!r} in source file"
                )
        src_name_kinds = sensitive_kinds(src.name, root)
        if src_name_kinds:
            raise AssetError(
                f"admission blocked: sensitive pattern ({', '.join(src_name_kinds)}) in source file name"
            )
        if not src.exists():
            raise AssetError(f"source file not found: {src}")
        if not src.is_file():
            raise AssetError(f"source path is not a regular file: {src}")
        src_resolved = src.resolve()
        src_parent_resolved = src.parent.resolve()
        for label, froot in _forbidden_isolation_roots(root, vault):
            if _is_within_dir(src_resolved, froot) or _is_within_dir(src_parent_resolved, froot):
                raise AssetError(
                    f"admission blocked: source file must not reside inside {label} ({src_resolved})"
                )

        mount_name = str(mount or "library").strip()
        if mount_name not in mounts:
            cfg = config_path if config_path is not None else default_mounts_config(root)
            raise AssetError(f"unknown asset mount {mount_name!r} (configured in {cfg})")
        spec = mounts[mount_name]
        if spec.get("type") != "local_dir":
            raise AssetError(f"mount {mount_name!r}: --file copy-in requires type = 'local_dir'")
        mount_mode = spec.get("mode", "readonly")
        if mount_mode != "managed":
            raise AssetError(
                f"mount {mount_name!r} has mode={mount_mode!r}; --file copy-in is only allowed for mode='managed' mounts"
            )
        mount_root = resolve_local_root(spec["root"], root)
        if not mount_root.is_dir():
            raise AssetError(f"managed mount root directory does not exist: {mount_root}")

        safe_name = _safe_filename(src.name)
        prefixed_name = safe_name if safe_name.startswith(f"{today_str}__") else f"{today_str}__{safe_name}"
        try:
            ensure_within_mount(mount_root, clean_category, uri_label=f"{mount_name}/{clean_category}")
        except MediaError as exc:
            raise AssetError(str(exc)) from exc

        copy_src = src_resolved
        raw_copy_src = src_unexpanded
        file_mount_name = mount_name
        file_mount_root = mount_root
        file_prefixed_name = prefixed_name
        target_for_scan = None
    else:
        raw_uri = str(uri or "").strip()
        info = resolve_asset_uri(raw_uri, repo_root=root, vault=vault, config_path=config_path)
        mount_mode = str(info.get("mode") or "readonly")
        resolved_uri = str(info["uri"])
        if info["type"] == "local_dir":
            target_path = Path(info["resolved_path"])
            for seg in target_path.parts:
                kw = _find_protected_keyword(seg)
                if kw is not None:
                    raise AssetError(
                        f"admission blocked: protected path segment {kw!r} in asset URI target"
                    )
            if not info.get("exists"):
                raise AssetError(f"asset URI target does not exist: {resolved_uri} ({target_path})")
            if not target_path.is_file():
                raise AssetError(
                    f"asset URI target is not a regular file: {resolved_uri} ({target_path})"
                )
            target_for_scan = target_path

    _check_admission_gates(
        repo_root=root,
        title=clean_title,
        summary=clean_summary,
        topics=clean_topics,
        uri=resolved_uri,
        origin=clean_origin,
        source_coord=clean_coord,
        source_file=copy_src,
        raw_source_file=raw_copy_src,
        target_file=target_for_scan,
    )

    replaces_id = str(replaces or "").strip()

    with _assets_lock(root):
        if copy_src is not None and file_mount_root is not None:
            cat_dir = file_mount_root / clean_category
            planned_dest = _unique_dest_in_dir(cat_dir, file_prefixed_name)
            rel_path = f"{clean_category}/{planned_dest.name}"
            try:
                checked_dest = ensure_within_mount(
                    file_mount_root,
                    rel_path,
                    uri_label=f"{ASSET_SCHEME}{file_mount_name}/{rel_path}",
                )
            except MediaError as exc:
                raise AssetError(str(exc)) from exc
            resolved_uri = f"{ASSET_SCHEME}{file_mount_name}/{rel_path}"
            try:
                parse_scheme_uri(resolved_uri, ASSET_SCHEME)
            except MediaError as exc:
                raise AssetError(str(exc)) from exc
            kw_uri = _find_protected_keyword(resolved_uri)
            if kw_uri is not None:
                raise AssetError(f"admission blocked: protected keyword {kw_uri!r} found in uri")
            _assert_safe_mutation_target(
                checked_dest,
                repo_root=root,
                mounts=mounts,
                vault=vault,
                action="register copy",
            )
            copy_dest = checked_dest

        before, doc = _load_doc(reg_path)
        replaced_rec: AssetRecord | None = None
        if replaces_id:
            replaced_rec = next((a for a in doc.assets if a.id == replaces_id), None)
            if replaced_rec is None:
                raise AssetError(f"replaces target asset id {replaces_id!r} not found")
            if replaced_rec.status == "retired":
                raise AssetError(f"cannot replace already retired asset {replaces_id!r}")

        duplicate = next(
            (
                a
                for a in doc.assets
                if a.uri == resolved_uri
                and a.status in ADMISSION_STATUSES
                and a.id != replaces_id
            ),
            None,
        )
        if duplicate is not None:
            raise AssetError(
                f"active asset {duplicate.id!r} already points to {resolved_uri!r}; "
                "use --replaces to supersede it"
            )

        new_id = _next_asset_id(doc.assets, today)
        updated_at = _now_iso(ts_now)
        new_rec = AssetRecord(
            id=new_id,
            title=clean_title,
            category=clean_category,
            uri=resolved_uri,
            status=clean_status,
            origin=clean_origin,
            source_coord=clean_coord,
            topics=clean_topics,
            summary=clean_summary,
            updated_at=updated_at,
        )
        replaced_was_pinned = False
        if replaced_rec is not None:
            replaced_was_pinned = bool(replaced_rec.pinned)
            replaced_rec.status = "superseded"
            replaced_rec.pinned = False
            replaced_rec.replaced_by = new_id
            replaced_rec.updated_at = updated_at
        doc.assets.append(new_rec)
        after = render_document(doc, now=ts_now)

        if not dry_run:
            copied = False
            try:
                if copy_src is not None and copy_dest is not None:
                    _assert_safe_mutation_target(
                        copy_dest,
                        repo_root=root,
                        mounts=mounts,
                        vault=vault,
                        action="register copy",
                    )
                    _exclusive_copy_file(copy_src, copy_dest)
                    copied = True
                _atomic_write_text(reg_path, after)
            except BaseException:
                if copied and copy_dest is not None:
                    try:
                        copy_dest.unlink()
                    except OSError:
                        pass
                raise

    brief_error: str | None = None
    if not dry_run and replaced_was_pinned:
        _brief_path, brief_error = _refresh_pinned_brief(repo_root=root, vault=vault)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "registered",
        "asset": new_rec.to_dict(),
        "mode": mount_mode,
        "copied": bool(copy_src is not None and not dry_run),
        "would_copy_to": str(copy_dest) if copy_dest is not None else None,
        "replaces": replaced_rec.id if replaced_rec is not None else None,
        "registry_path": str(reg_path),
        "brief_error": brief_error,
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, reg_path.name)
    return out


def _refresh_pinned_brief(*, repo_root: Path, vault: Path | None = None) -> tuple[str | None, str | None]:
    try:
        from lever_secondbrain.knowledge.governance import sync_pinned_brief

        res = sync_pinned_brief(repo_root=repo_root, vault=vault)
        return str(res.get("path") or ""), res.get("asset_error")
    except Exception as exc:
        return None, str(exc)


def _prioritize_pinned_within_status(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep cross-status document positions intact while moving pinned=True first within each status."""
    slots_by_status: dict[str, list[int]] = {}
    for idx, item in enumerate(items):
        slots_by_status.setdefault(str(item.get("status") or ""), []).append(idx)
    reordered = list(items)
    for indices in slots_by_status.values():
        group = [items[i] for i in indices]
        pinned_first = [x for x in group if x.get("pinned")] + [x for x in group if not x.get("pinned")]
        for slot_idx, val in zip(indices, pinned_first):
            reordered[slot_idx] = val
    return reordered


def list_assets(
    *,
    status: str | None = None,
    category: str | None = None,
    include_retired: bool = False,
    pinned_only: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    _, doc = _load_doc(reg_path)

    status_filter = _validate_status(status) if status else None
    cat_filter = _validate_category(category) if category else None

    items: list[dict[str, Any]] = []
    for rec in doc.assets:
        if status_filter is not None:
            if rec.status != status_filter:
                continue
        elif not include_retired and rec.status == "retired":
            continue
        if cat_filter is not None and rec.category != cat_filter:
            continue
        if pinned_only and not rec.pinned:
            continue
        items.append(rec.to_dict())

    items = _prioritize_pinned_within_status(items)

    return {
        "status": "ok",
        "registry_path": str(reg_path),
        "exists": reg_path.is_file(),
        "count": len(items),
        "include_retired": include_retired,
        "pinned_only": pinned_only,
        "assets": items,
    }


def search_assets(
    query: str,
    *,
    include_retired: bool = False,
    limit: int | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> dict[str, Any]:
    q = _single_line(query)
    if not q:
        raise AssetError("search query must not be empty")
    tokens = [tok.lower() for tok in q.split() if tok]
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    _, doc = _load_doc(reg_path)

    scored: list[tuple[int, int, str, dict[str, Any]]] = []
    for rec in doc.assets:
        if not include_retired and rec.status in ("retired", "superseded"):
            continue
        haystack = "\n".join(
            [
                rec.id,
                rec.title,
                rec.category,
                " ".join(rec.topics),
                rec.summary,
                rec.origin,
                rec.uri,
            ]
        ).lower()
        if not all(tok in haystack for tok in tokens):
            continue

        score = 0
        q_low = q.lower()
        if rec.id.lower() == q_low:
            score += 100
        title_low = rec.title.lower()
        topics_low = " ".join(rec.topics).lower()
        cat_low = rec.category.lower()
        summary_low = rec.summary.lower()
        for tok in tokens:
            if tok in title_low:
                score += 20
            if tok in topics_low or tok in cat_low:
                score += 12
            if tok in summary_low:
                score += 6
            if tok in rec.uri.lower() or tok in rec.origin.lower():
                score += 3
        if rec.status == "evergreen":
            score += 2
        scored.append((score, 1 if rec.pinned else 0, rec.updated_at or "", rec.to_dict()))

    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    results = [item[3] for item in scored]
    if limit is not None and limit > 0:
        results = results[: int(limit)]

    return {
        "status": "ok",
        "query": q,
        "registry_path": str(reg_path),
        "exists": reg_path.is_file(),
        "include_retired": include_retired,
        "count": len(results),
        "results": results,
    }


def resolve_asset(
    id_or_uri: str,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    target = str(id_or_uri or "").strip()
    if not target:
        raise AssetError("asset id or URI is required")
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    _, doc = _load_doc(reg_path)

    rec: AssetRecord | None = None
    if target.startswith(ASSET_SCHEME):
        uri = target
        rec = next((a for a in doc.assets if a.uri == uri), None)
    else:
        rec = next((a for a in doc.assets if a.id == target), None)
        if rec is None:
            raise AssetError(f"asset id {target!r} not found in {reg_path}")
        uri = rec.uri

    resolved = resolve_asset_uri(uri, repo_root=root, vault=vault, config_path=config_path)
    if rec is not None:
        resolved["asset"] = rec.to_dict()
        if rec.trashed_path and resolved.get("mount_root"):
            mount_root = Path(resolved["mount_root"])
            try:
                trash_abs = ensure_within_mount(mount_root, rec.trashed_path, uri_label=rec.trashed_path)
                resolved["trashed_resolved_path"] = str(trash_abs)
                resolved["trashed_exists"] = trash_abs.exists()
            except MediaError as exc:
                raise AssetError(str(exc)) from exc
    return resolved


def promote_asset(
    asset_id: str,
    *,
    to_status: str,
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    aid = str(asset_id or "").strip()
    target = _validate_status(to_status, allowed=PROMOTE_TARGETS)
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    ts_now = now or _now_dt()

    with _assets_lock(root):
        before, doc = _load_doc(reg_path)
        rec = next((a for a in doc.assets if a.id == aid), None)
        if rec is None:
            raise AssetError(f"asset id {aid!r} not found")
        if rec.status in ("retired", "superseded"):
            raise AssetError(f"cannot promote asset {aid!r} with status {rec.status!r}")
        prev = rec.status
        if prev == target:
            return {
                "status": "unchanged",
                "id": aid,
                "previous_status": prev,
                "new_status": target,
                "registry_path": str(reg_path),
                "dry_run": dry_run,
            }
        rec.status = target
        rec.updated_at = _now_iso(ts_now)
        after = render_document(doc, now=ts_now)
        if not dry_run:
            _atomic_write_text(reg_path, after)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "updated",
        "id": aid,
        "previous_status": prev,
        "new_status": target,
        "asset": rec.to_dict(),
        "registry_path": str(reg_path),
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, reg_path.name)
    return out


def retire_asset(
    asset_id: str,
    *,
    reason: str = "",
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    aid = str(asset_id or "").strip()
    clean_reason = _single_line(reason)
    root = repo_root_of(repo_root)
    if clean_reason:
        kw = _find_protected_keyword(clean_reason)
        if kw is not None:
            raise AssetError(f"retire blocked: protected keyword {kw!r} found in reason")
        kinds = sensitive_kinds(clean_reason, root)
        if kinds:
            raise AssetError(
                f"retire blocked: sensitive content ({', '.join(kinds)}) found in reason"
            )
    reg_path = registry_path(root, vault)
    mounts = _load_asset_mounts(root, config_path, vault=vault)
    ts_now = now or _now_dt()

    with _assets_lock(root):
        before, doc = _load_doc(reg_path)
        rec = next((a for a in doc.assets if a.id == aid), None)
        if rec is None:
            raise AssetError(f"asset id {aid!r} not found")
        if rec.status == "retired":
            return {
                "status": "unchanged",
                "id": aid,
                "previous_status": "retired",
                "new_status": "retired",
                "file_action": "already_retired",
                "trashed_path": rec.trashed_path,
                "registry_path": str(reg_path),
                "dry_run": dry_run,
            }

        try:
            mount_name, rel_path = parse_scheme_uri(rec.uri, ASSET_SCHEME)
        except MediaError as exc:
            raise AssetError(str(exc)) from exc

        prev_status = rec.status
        mode = "unconfigured"
        file_action = "unmounted_or_external"
        trashed_rel = ""
        trashed_abs: Path | None = None
        move_src: Path | None = None
        move_dest: Path | None = None

        if mount_name in mounts:
            spec = mounts[mount_name]
            mode = spec.get("mode", "readonly")
            if spec.get("type") == "local_dir":
                # Always enforce traversal and symlink-escape checks before any action.
                resolved = resolve_asset_uri(rec.uri, repo_root=root, vault=vault, config_path=config_path)
                mount_root = Path(resolved["mount_root"])
                candidate = Path(resolved["resolved_path"])
                if mode == "readonly":
                    file_action = "untouched_readonly"
                elif mode == "managed":
                    shared_with_other = False
                    cand_str = str(candidate)
                    for other in doc.assets:
                        if other.id == rec.id or other.status == "retired":
                            continue
                        if other.uri == rec.uri:
                            shared_with_other = True
                            break
                        try:
                            o_mount, o_rel = parse_scheme_uri(other.uri, ASSET_SCHEME)
                            o_spec = mounts.get(o_mount)
                            if o_spec and o_spec.get("type") == "local_dir":
                                o_root = resolve_local_root(o_spec["root"], root)
                                o_path = ensure_within_mount(o_root, o_rel, uri_label=other.uri)
                                if str(o_path) == cand_str:
                                    shared_with_other = True
                                    break
                        except MediaError:
                            continue

                    raw_entry = mount_root / rel_path
                    if shared_with_other:
                        file_action = "shared_with_active"
                    elif not mount_root.is_dir():
                        file_action = "missing_mount_root"
                    elif raw_entry.is_symlink() or (candidate.exists() and not candidate.is_file()):
                        file_action = "not_regular_file"
                    elif candidate.is_file():
                        ym = ts_now.strftime("%Y-%m")
                        try:
                            trash_root = ensure_within_mount(
                                mount_root, "_trash", uri_label=f"{mount_name}/_trash"
                            )
                        except MediaError as exc:
                            raise AssetError(str(exc)) from exc
                        trash_ym_dir = trash_root / ym
                        raw_name = Path(rel_path).name
                        dest_base = f"{aid}__{raw_name}" if not raw_name.startswith(f"{aid}__") else raw_name
                        planned_dest = _unique_dest_in_dir(trash_ym_dir, dest_base)
                        trashed_rel = f"_trash/{ym}/{planned_dest.name}"
                        try:
                            checked_dest = ensure_within_mount(
                                mount_root,
                                trashed_rel,
                                uri_label=f"{ASSET_SCHEME}{mount_name}/{trashed_rel}",
                            )
                        except MediaError as exc:
                            raise AssetError(str(exc)) from exc
                        move_src = candidate
                        move_dest = checked_dest
                        trashed_abs = checked_dest
                        file_action = "would_move_to_trash" if dry_run else "moved_to_trash"
                    else:
                        file_action = "missing_managed_file"

        was_pinned = bool(rec.pinned)
        rec.status = "retired"
        rec.pinned = False
        if clean_reason:
            rec.retired_reason = clean_reason
        if trashed_rel:
            rec.trashed_path = trashed_rel
        rec.updated_at = _now_iso(ts_now)
        after = render_document(doc, now=ts_now)

        if not dry_run:
            moved = False
            try:
                if move_src is not None and move_dest is not None:
                    _assert_safe_mutation_target(
                        move_src,
                        repo_root=root,
                        mounts=mounts,
                        vault=vault,
                        action="retire move source",
                    )
                    _assert_safe_mutation_target(
                        move_dest,
                        repo_root=root,
                        mounts=mounts,
                        vault=vault,
                        action="retire move destination",
                    )
                    move_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(move_src), str(move_dest))
                    moved = True
                _atomic_write_text(reg_path, after)
            except BaseException:
                if moved and move_src is not None and move_dest is not None and move_dest.exists():
                    try:
                        shutil.move(str(move_dest), str(move_src))
                    except OSError:
                        pass
                raise

    brief_error: str | None = None
    if not dry_run and was_pinned:
        _brief_path, brief_error = _refresh_pinned_brief(repo_root=root, vault=vault)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else "retired",
        "id": aid,
        "previous_status": prev_status,
        "new_status": "retired",
        "mode": mode,
        "file_action": file_action,
        "trashed_path": trashed_rel,
        "trashed_resolved_path": str(trashed_abs) if trashed_abs is not None else None,
        "asset": rec.to_dict(),
        "registry_path": str(reg_path),
        "brief_error": brief_error,
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, reg_path.name)
    return out


def pin_asset(
    asset_id: str,
    *,
    pinned: bool = True,
    dry_run: bool = False,
    repo_root: Path | None = None,
    vault: Path | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Toggle `pinned` on an active external asset and refresh `.runtime/state/pinned-brief.md`."""
    aid = str(asset_id or "").strip()
    if not aid:
        raise AssetError("asset id is required")
    target_pinned = bool(pinned)
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    ts_now = now or _now_dt()

    with _assets_lock(root):
        before, doc = _load_doc(reg_path)
        rec = next((a for a in doc.assets if a.id == aid), None)
        if rec is None:
            raise AssetError(f"asset id {aid!r} not found")
        if target_pinned and rec.status in ("retired", "superseded"):
            raise AssetError(f"cannot pin asset {aid!r} with status {rec.status!r}")
        prev_pinned = bool(rec.pinned)
        if prev_pinned == target_pinned:
            return {
                "status": "unchanged",
                "id": aid,
                "previous_pinned": prev_pinned,
                "pinned": target_pinned,
                "asset": rec.to_dict(),
                "registry_path": str(reg_path),
                "brief_error": None,
                "dry_run": dry_run,
            }
        rec.pinned = target_pinned
        rec.updated_at = _now_iso(ts_now)
        after = render_document(doc, now=ts_now)
        if not dry_run:
            _atomic_write_text(reg_path, after)

    brief_path_str: str | None = None
    brief_error: str | None = None
    if not dry_run:
        brief_path_str, brief_error = _refresh_pinned_brief(repo_root=root, vault=vault)

    out: dict[str, Any] = {
        "status": "dry_run" if dry_run else ("pinned" if target_pinned else "unpinned"),
        "id": aid,
        "previous_pinned": prev_pinned,
        "pinned": target_pinned,
        "asset": rec.to_dict(),
        "registry_path": str(reg_path),
        "brief_path": brief_path_str,
        "brief_error": brief_error,
        "dry_run": dry_run,
    }
    if dry_run:
        out["diff"] = _unified_diff(before, after, reg_path.name)
    return out


def _scan_trash_items(
    root: Path,
    mounts: dict[str, dict[str, str]],
    assets: list[AssetRecord],
) -> tuple[list[str], list[dict[str, Any]], int]:
    by_trash_rel: dict[tuple[str, str], AssetRecord] = {}
    by_id: dict[str, AssetRecord] = {a.id: a for a in assets}
    for rec in assets:
        if rec.trashed_path:
            try:
                mname, _ = parse_scheme_uri(rec.uri, ASSET_SCHEME)
                by_trash_rel[(mname, rec.trashed_path)] = rec
            except MediaError:
                pass

    mounts_scanned: list[str] = []
    items: list[dict[str, Any]] = []
    total_bytes = 0

    for mount_name in sorted(mounts):
        spec = mounts[mount_name]
        if spec.get("type") != "local_dir" or spec.get("mode") != "managed":
            continue
        mount_root = resolve_local_root(spec["root"], root)
        if not mount_root.is_dir():
            continue
        mounts_scanned.append(mount_name)
        try:
            trash_dir = ensure_within_mount(mount_root, "_trash", uri_label=f"{mount_name}/_trash")
        except MediaError:
            continue
        if not trash_dir.is_dir():
            continue
        for entry in sorted(trash_dir.rglob("*")):
            if entry.is_dir():
                continue
            try:
                rel_from_mount = entry.relative_to(mount_root).as_posix()
                checked = ensure_within_mount(mount_root, rel_from_mount, uri_label=rel_from_mount)
            except (ValueError, MediaError):
                continue
            try:
                size_bytes = checked.stat().st_size if checked.exists() else 0
            except OSError:
                size_bytes = 0
            total_bytes += size_bytes

            matched = by_trash_rel.get((mount_name, rel_from_mount))
            asset_id = matched.id if matched is not None else ""
            if not asset_id and "__" in entry.name:
                prefix = entry.name.split("__", 1)[0]
                if prefix in by_id:
                    matched = by_id[prefix]
                    asset_id = matched.id
                elif ASSET_ID_RE.match(prefix):
                    asset_id = prefix

            items.append(
                {
                    "mount": mount_name,
                    "asset_id": asset_id or None,
                    "title": matched.title if matched is not None else None,
                    "retired_reason": matched.retired_reason if matched is not None else "",
                    "rel_path": rel_from_mount,
                    "resolved_path": str(checked),
                    "size_bytes": size_bytes,
                }
            )

    return mounts_scanned, items, total_bytes


def check_assets(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only health and objective exit-signal audit (zero arbitrary day thresholds)."""
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    cfg_path = config_path if config_path is not None else default_mounts_config(root)
    mounts = _load_asset_mounts(root, cfg_path, vault=vault)
    _, doc = _load_doc(reg_path)

    missing_mounts: list[dict[str, Any]] = []
    for name in sorted(mounts):
        spec = mounts[name]
        if spec.get("type") == "local_dir":
            mroot = resolve_local_root(spec["root"], root)
            if not mroot.is_dir():
                missing_mounts.append(
                    {"mount": name, "mode": spec.get("mode", "readonly"), "root": str(mroot)}
                )

    dangling: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    working: list[dict[str, Any]] = []

    for rec in doc.assets:
        if rec.status == "superseded":
            superseded.append(
                {
                    "id": rec.id,
                    "title": rec.title,
                    "uri": rec.uri,
                    "replaced_by": rec.replaced_by,
                    "updated_at": rec.updated_at,
                }
            )
        elif rec.status == "working":
            working.append(
                {
                    "id": rec.id,
                    "title": rec.title,
                    "category": rec.category,
                    "uri": rec.uri,
                    "origin": rec.origin,
                    "updated_at": rec.updated_at,
                }
            )

        if rec.status == "retired":
            continue

        try:
            resolved = resolve_asset_uri(rec.uri, repo_root=root, vault=vault, config_path=cfg_path)
            if resolved["type"] == "local_dir" and not resolved.get("exists"):
                dangling.append(
                    {
                        "id": rec.id,
                        "title": rec.title,
                        "status": rec.status,
                        "uri": rec.uri,
                        "reason": "missing_target_file",
                        "resolved_path": resolved.get("resolved_path"),
                    }
                )
        except AssetError as exc:
            dangling.append(
                {
                    "id": rec.id,
                    "title": rec.title,
                    "status": rec.status,
                    "uri": rec.uri,
                    "reason": str(exc),
                }
            )

    mounts_scanned, trashed, trashed_bytes = _scan_trash_items(root, mounts, doc.assets)

    attention_count = (
        len(missing_mounts)
        + len(dangling)
        + len(superseded)
        + len(working)
        + len(trashed)
    )
    return {
        "status": "attention" if attention_count > 0 else "ok",
        "ok": attention_count == 0,
        "exit_code": 3 if attention_count > 0 else 0,
        "registry_path": str(reg_path),
        "registry_exists": reg_path.is_file(),
        "mounts_config": str(cfg_path),
        "mounts_configured": cfg_path.is_file(),
        "mounts_scanned": mounts_scanned,
        "total_assets": len(doc.assets),
        "attention_count": attention_count,
        "counts": {
            "missing_mounts": len(missing_mounts),
            "dangling": len(dangling),
            "superseded": len(superseded),
            "working": len(working),
            "trashed": len(trashed),
            "trashed_bytes": trashed_bytes,
        },
        "missing_mounts": missing_mounts,
        "dangling": dangling,
        "superseded": superseded,
        "working": working,
        "trashed": trashed,
    }


def gc_plan(
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Strictly read-only inventory of managed ``_trash/`` contents for manual review."""
    root = repo_root_of(repo_root)
    reg_path = registry_path(root, vault)
    cfg_path = config_path if config_path is not None else default_mounts_config(root)
    mounts = _load_asset_mounts(root, cfg_path, vault=vault)
    _, doc = _load_doc(reg_path)
    mounts_scanned, items, total_bytes = _scan_trash_items(root, mounts, doc.assets)
    return {
        "status": "ok",
        "read_only": True,
        "registry_path": str(reg_path),
        "mounts_config": str(cfg_path),
        "mounts_configured": cfg_path.is_file(),
        "mounts_scanned": mounts_scanned,
        "total_files": len(items),
        "total_bytes": total_bytes,
        "items": items,
    }
