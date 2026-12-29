"""Generic historical Markdown archive batch importer (stdlib only, Python 3.9+).

Supports importing exported Markdown note archives (a plain Markdown directory or
an export bundle containing ``notes/``, ``.secondbrainignore``,
``metadata/sensitive-skip-manifest.json``, and ``audio/``) into SecondBrain
``01-memory`` streams with:
  - non-disableable multi-layer privacy & protected-zone hard gates
  - real creation date resolution (title/filename date override when earlier
    than bulk-migration ``created_at``, with strict no-fake-date gate)
  - optional local TOML routing rules separating authored writings (``note``)
    from clippings/references (``import``)
  - deterministic exact-content deduplication
  - optional companion audio ``media://`` logical pointers
  - stable idempotent ``entry_id`` and single-line metadata-safe ``origin``
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any

from lever_secondbrain.capture.adapters.base import SourceKind
from lever_secondbrain.capture.writer import (
    VALID_ROLES,
    CaptureEntry,
    clean_meta_value,
    sanitize_slug,
)
from lever_secondbrain.media.mounts import MOUNT_NAME_RE, parse_media_uri
from lever_secondbrain.runtime.privacy import (
    CustomPiiRule,
    PII_PATTERNS,
    has_stop_marker,
    is_protected_path,
    load_custom_pii_rules,
)
from lever_secondbrain.runtime.toml_compat import load_toml_file

from .common import ParseResult, to_local

AUDIO_EXTENSIONS: tuple[str, ...] = (".mp3", ".m4a", ".wav", ".ogg", ".aac")
DEFAULT_PII_BLOCK_KINDS: tuple[str, ...] = (
    "phone",
    "id_number",
    "bank_card",
    "secret",
)
MANDATORY_PII_BLOCK_KINDS: frozenset[str] = frozenset({"secret"})
KNOWN_PII_KINDS: frozenset[str] = frozenset(kind for kind, _ in PII_PATTERNS)

_SENSITIVE_INGEST_POLICIES: frozenset[str] = frozenset({
    "skip_never_send_to_llm",
    "skip",
    "never_ingest",
    "deny",
})
_MANIFEST_LIST_KEYS: tuple[str, ...] = (
    "entries",
    "sensitive_notes",
    "files",
    "derivative_copies",
    "items",
    "skipped",
    "paths",
)
_MANIFEST_PATH_FIELDS: tuple[str, ...] = (
    "path",
    "rel_path",
    "relative_path",
    "file",
    "filepath",
    "note_path",
    "markdown_path",
    "md_path",
    "target_path",
    "copy_path",
    "output_path",
    "export_path",
    "source_path",
)
_MANIFEST_NESTED_PATH_LISTS: tuple[str, ...] = (
    "derivative_copies",
    "copies",
    "paths",
    "files",
)
_MANIFEST_ID_FIELDS: tuple[str, ...] = (
    "youdao_file_id",
    "youdao_id",
    "file_id",
    "note_id",
    "id",
)

_MIN_VALID_YEAR = 1990
_MAX_VALID_YEAR = 2039

# Date patterns in title / filename (ordered from most explicit to compact).
_CJK_DATE_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)\s*\u5e74\s*(\d{1,2})\s*\u6708\s*(\d{1,2})\s*\u65e5"
)
_SEP_DATE_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)([-./])(\d{1,2})\2(\d{1,2})(?!\d)"
)
_SHORT_DOT_DATE_RE = re.compile(
    r"^\s*(\d{2})\.(\d{1,2})\.(\d{1,2})(?=$|[^\d.])"
)
_COMPACT_DATE_RE = re.compile(
    r"(?<!\d)(199\d|20[0-3]\d)(\d{2})(\d{2})(?!\d)"
)
_ISO_FRAC_RE = re.compile(r"(\.\d+)(?=(?:[+-]\d{2}:?\d{2}|[Zz])?$)")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
_TRAILING_NOTE_EXT_RE = re.compile(r"(?:\.(?:md|note|audio))+$", re.I)


@dataclasses.dataclass(frozen=True)
class RouteRule:
    match_exact: tuple[str, ...] = ()
    match_prefix: tuple[str, ...] = ()
    match_glob: tuple[str, ...] = ()
    match_category: tuple[str, ...] = ()
    action: str = "ingest"  # "ingest" or "skip"
    stream: str | None = None
    role: str | None = None


@dataclasses.dataclass(frozen=True)
class ArchiveRules:
    source: str | None = None
    media_mount: str | None = None
    default_stream: str = "writing"
    default_role: str = "note"
    prefer_title_date: bool = True
    skip_undated: bool = True
    dedupe_exact: bool = True
    pii_block_kinds: frozenset[str] = frozenset(DEFAULT_PII_BLOCK_KINDS)
    skip_paths: tuple[str, ...] = ()
    skip_prefixes: tuple[str, ...] = ()
    skip_globs: tuple[str, ...] = ()
    routes: tuple[RouteRule, ...] = ()


@dataclasses.dataclass
class _PreparedItem:
    rel_notes: str
    rel_archive: str
    entry: CaptureEntry
    body_sha256: str
    has_audio: bool
    date_override: dict[str, str] | None


def _norm_rel(raw: str) -> str:
    text = unicodedata.normalize("NFC", str(raw or "").strip().replace("\\", "/"))
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def _is_within_root(path: Path, root: Path) -> bool:
    try:
        resolved_root = root.resolve()
        resolved = path.resolve()
        resolved.relative_to(resolved_root)
        return True
    except (OSError, ValueError):
        return False


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a POSIX glob (supporting ``**``, ``*``, ``?``, ``[...]``) to a regex."""
    i = 0
    n = len(pattern)
    out: list[str] = ["^"]
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] in ("!", "^"):
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
            else:
                stuff = pattern[i + 1 : j].replace("\\", "\\\\")
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                out.append(f"[{stuff}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _match_glob(cand: str, raw_pattern: str) -> bool:
    pat = _norm_rel(raw_pattern)
    if not pat:
        return False
    if "/" not in pat:
        name = PurePosixPath(cand).name
        if fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(cand, pat):
            return True
    if _glob_to_regex(pat).match(cand) is not None:
        return True
    return fnmatch.fnmatchcase(cand, pat)


def _match_exact(candidates: tuple[str, ...], pattern: str) -> bool:
    norm = _norm_rel(pattern).rstrip("/")
    if not norm:
        return False
    return any(cand == norm for cand in candidates)


def _match_prefix(candidates: tuple[str, ...], pattern: str) -> bool:
    norm = _norm_rel(pattern).rstrip("/")
    if not norm:
        return False
    prefix_slash = norm + "/"
    return any(cand == norm or cand.startswith(prefix_slash) for cand in candidates)


def _match_ignore_pattern(candidates: tuple[str, ...], raw_pattern: str) -> bool:
    raw = unicodedata.normalize("NFC", raw_pattern.strip().replace("\\", "/"))
    if not raw or raw.startswith("#"):
        return False
    is_dir = raw.endswith("/")
    pat = _norm_rel(raw).rstrip("/")
    if not pat:
        return False
    has_glob = any(ch in pat for ch in ("*", "?", "["))
    if is_dir:
        for cand in candidates:
            if cand == pat or cand.startswith(pat + "/"):
                return True
            if "/" not in pat and pat in cand.split("/")[:-1]:
                return True
        return False
    if has_glob:
        return any(_match_glob(cand, pat) for cand in candidates)
    for cand in candidates:
        if cand == pat or cand.startswith(pat + "/"):
            return True
        if "/" not in pat and (PurePosixPath(cand).name == pat or pat in cand.split("/")[:-1]):
            return True
    return False


def _load_ignore_patterns(archive_root: Path) -> list[str]:
    ignore_file = archive_root / ".secondbrainignore"
    if not ignore_file.exists() and not ignore_file.is_symlink():
        return []
    if not _is_within_root(ignore_file, archive_root):
        raise OSError(".secondbrainignore symlink escapes archive root")
    lines = ignore_file.read_text(encoding="utf-8").splitlines()
    patterns: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        patterns.append(stripped)
    return patterns


def _collect_manifest_entry(item: Any, paths_out: set[str], ids_out: set[str]) -> None:
    if isinstance(item, str):
        norm = _norm_rel(item)
        if norm:
            paths_out.add(norm)
        return
    if isinstance(item, list):
        for sub in item:
            _collect_manifest_entry(sub, paths_out, ids_out)
        return
    if not isinstance(item, dict):
        return
    for key in _MANIFEST_PATH_FIELDS:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            norm = _norm_rel(val)
            if norm:
                paths_out.add(norm)
    for key in _MANIFEST_NESTED_PATH_LISTS:
        nested = item.get(key)
        if nested is not None:
            _collect_manifest_entry(nested, paths_out, ids_out)
    for key in _MANIFEST_ID_FIELDS:
        val = item.get(key)
        if val is not None and not isinstance(val, (bool, list, dict)):
            text = str(val).strip()
            if text:
                ids_out.add(text)


def _load_sensitive_manifest(archive_root: Path) -> tuple[frozenset[str], frozenset[str]]:
    manifest_path = archive_root / "metadata" / "sensitive-skip-manifest.json"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return frozenset(), frozenset()
    if not _is_within_root(manifest_path, archive_root):
        raise ValueError("sensitive-skip-manifest.json symlink escapes archive root")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    paths: set[str] = set()
    ids: set[str] = set()
    if isinstance(data, list):
        _collect_manifest_entry(data, paths, ids)
    elif isinstance(data, dict):
        for key in _MANIFEST_LIST_KEYS:
            if key in data:
                _collect_manifest_entry(data[key], paths, ids)
        for key in ("youdao_file_ids", "file_ids", "ids"):
            raw_ids = data.get(key)
            if isinstance(raw_ids, list):
                for val in raw_ids:
                    if val is not None and not isinstance(val, (bool, list, dict)):
                        text = str(val).strip()
                        if text:
                            ids.add(text)
    else:
        raise ValueError(f"sensitive manifest must be a JSON object or array: {manifest_path}")
    return frozenset(paths), frozenset(ids)


def _parse_str_list(raw: Any, field: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        cleaned = raw.strip()
        return (cleaned,) if cleaned else ()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ValueError(f"rules: '{field}' must be a string or array of strings")
    return tuple(v.strip() for v in raw if v.strip())


def _parse_bool(raw: Any, field: str, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise ValueError(f"rules: '{field}' must be a boolean")


def load_rules(
    rules_path: Path | None,
    *,
    repo_root: Path | None = None,
    custom_rules: tuple[CustomPiiRule, ...] | None = None,
) -> ArchiveRules:
    """Load optional local TOML routing and filtering rules."""
    resolved_custom = load_custom_pii_rules(repo_root) if custom_rules is None else custom_rules
    custom_archive_kinds = frozenset(r.kind for r in resolved_custom if r.block_markdown_archive)
    if rules_path is None:
        return ArchiveRules(
            pii_block_kinds=frozenset(DEFAULT_PII_BLOCK_KINDS) | MANDATORY_PII_BLOCK_KINDS | custom_archive_kinds
        )
    path = Path(rules_path)
    if not path.is_file():
        raise ValueError(f"rules file not found: {path}")
    data = load_toml_file(path)
    if not isinstance(data, dict):
        raise ValueError(f"rules file must be a TOML table: {path}")

    opts: dict[str, Any] = {}
    for sub_key in ("defaults", "options"):
        sub = data.get(sub_key)
        if isinstance(sub, dict):
            opts.update(sub)
    for k, v in data.items():
        if k not in ("defaults", "options", "route"):
            opts[k] = v

    source_raw = opts.get("source")
    source: str | None = None
    if source_raw is not None:
        if not isinstance(source_raw, str) or not source_raw.strip():
            raise ValueError("rules: 'source' must be a non-empty string")
        source = sanitize_slug(source_raw, field="source")

    media_mount_raw = opts.get("media_mount")
    media_mount: str | None = None
    if media_mount_raw is not None:
        if not isinstance(media_mount_raw, str) or not media_mount_raw.strip():
            raise ValueError("rules: 'media_mount' must be a non-empty string")
        cleaned_mount = media_mount_raw.strip()
        if not MOUNT_NAME_RE.fullmatch(cleaned_mount):
            raise ValueError(f"rules: invalid media_mount {cleaned_mount!r}")
        media_mount = cleaned_mount

    default_stream_raw = opts.get("default_stream", "writing")
    if not isinstance(default_stream_raw, str) or not default_stream_raw.strip():
        raise ValueError("rules: 'default_stream' must be a non-empty string")
    default_stream = sanitize_slug(default_stream_raw, field="default_stream")

    default_role_raw = opts.get("default_role")
    if default_role_raw is None:
        default_role = "import" if default_stream == "reference" else "note"
    else:
        if not isinstance(default_role_raw, str) or default_role_raw.strip() not in VALID_ROLES:
            raise ValueError(
                f"rules: 'default_role' must be one of {', '.join(sorted(VALID_ROLES))}"
            )
        default_role = default_role_raw.strip()

    prefer_title_date = _parse_bool(opts.get("prefer_title_date"), "prefer_title_date", True)
    skip_undated = _parse_bool(opts.get("skip_undated"), "skip_undated", True)
    dedupe_exact = _parse_bool(opts.get("dedupe_exact"), "dedupe_exact", True)

    known_kinds = KNOWN_PII_KINDS | frozenset(r.kind for r in resolved_custom)
    pii_raw = opts.get("pii_block_kinds")
    if pii_raw is None:
        pii_kinds = frozenset(DEFAULT_PII_BLOCK_KINDS) | MANDATORY_PII_BLOCK_KINDS | custom_archive_kinds
    else:
        parsed_pii = _parse_str_list(pii_raw, "pii_block_kinds")
        unknown = [k for k in parsed_pii if k not in known_kinds]
        if unknown:
            raise ValueError(
                f"rules: unknown pii_block_kinds {unknown!r}; known: {sorted(known_kinds)}"
            )
        pii_kinds = frozenset(parsed_pii) | MANDATORY_PII_BLOCK_KINDS | custom_archive_kinds

    skip_paths = _parse_str_list(opts.get("skip_paths"), "skip_paths")
    skip_prefixes = _parse_str_list(opts.get("skip_prefixes"), "skip_prefixes")
    skip_globs = _parse_str_list(opts.get("skip_globs"), "skip_globs")

    raw_routes = data.get("route", [])
    if isinstance(raw_routes, dict):
        raw_routes = [raw_routes]
    if not isinstance(raw_routes, list):
        raise ValueError("rules: [[route]] must be an array of tables")

    routes: list[RouteRule] = []
    for idx, item in enumerate(raw_routes, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"rules: route[{idx}] must be a TOML table")
        m_exact = _parse_str_list(item.get("match_exact"), f"route[{idx}].match_exact")
        m_prefix = _parse_str_list(item.get("match_prefix"), f"route[{idx}].match_prefix")
        m_glob = _parse_str_list(item.get("match_glob"), f"route[{idx}].match_glob")
        m_cat = tuple(
            c.lower() for c in _parse_str_list(item.get("match_category"), f"route[{idx}].match_category")
        )
        if not (m_exact or m_prefix or m_glob or m_cat):
            raise ValueError(
                f"rules: route[{idx}] requires at least one of "
                "match_exact, match_prefix, match_glob, or match_category"
            )
        action_raw = str(item.get("action") or "ingest").strip().lower()
        if action_raw not in ("ingest", "skip"):
            raise ValueError(f"rules: route[{idx}].action must be 'ingest' or 'skip'")
        r_stream: str | None = None
        r_role: str | None = None
        if action_raw == "ingest":
            stream_raw = item.get("stream")
            if stream_raw is not None:
                if not isinstance(stream_raw, str) or not stream_raw.strip():
                    raise ValueError(f"rules: route[{idx}].stream must be a non-empty string")
                r_stream = sanitize_slug(stream_raw, field="stream")
            else:
                r_stream = default_stream
            role_raw = item.get("role")
            if role_raw is not None:
                if not isinstance(role_raw, str) or role_raw.strip() not in VALID_ROLES:
                    raise ValueError(
                        f"rules: route[{idx}].role must be one of {', '.join(sorted(VALID_ROLES))}"
                    )
                r_role = role_raw.strip()
            else:
                if r_stream == "reference":
                    r_role = "import"
                elif r_stream == default_stream:
                    r_role = default_role
                else:
                    r_role = "note"
        routes.append(
            RouteRule(
                match_exact=m_exact,
                match_prefix=m_prefix,
                match_glob=m_glob,
                match_category=m_cat,
                action=action_raw,
                stream=r_stream,
                role=r_role,
            )
        )

    return ArchiveRules(
        source=source,
        media_mount=media_mount,
        default_stream=default_stream,
        default_role=default_role,
        prefer_title_date=prefer_title_date,
        skip_undated=skip_undated,
        dedupe_exact=dedupe_exact,
        pii_block_kinds=pii_kinds,
        skip_paths=skip_paths,
        skip_prefixes=skip_prefixes,
        skip_globs=skip_globs,
        routes=tuple(routes),
    )


def _strip_yaml_inline_comment(value: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(value):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_single and not in_double and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].rstrip()
    return value.strip()


def _parse_yaml_scalar(raw: str) -> Any:
    val = _strip_yaml_inline_comment(raw.strip())
    if not val:
        return None
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        inner = val[1:-1]
        return (
            inner.replace('\\"', '"')
            .replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace("\\\\", "\\")
        )
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    low = val.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        items: list[Any] = []
        buf: list[str] = []
        in_s = False
        in_d = False
        esc = False
        for ch in inner:
            if esc:
                buf.append(ch)
                esc = False
                continue
            if in_d and ch == "\\":
                buf.append(ch)
                esc = True
                continue
            if ch == '"' and not in_s:
                in_d = not in_d
                buf.append(ch)
            elif ch == "'" and not in_d:
                in_s = not in_s
                buf.append(ch)
            elif ch == "," and not in_s and not in_d:
                items.append(_parse_yaml_scalar("".join(buf)))
                buf = []
            else:
                buf.append(ch)
        if buf:
            items.append(_parse_yaml_scalar("".join(buf)))
        return items
    return val


def parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Parse optional YAML frontmatter and return ``(meta, body)`` without external libs."""
    text = raw_text[1:] if raw_text.startswith("\ufeff") else raw_text
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in ("---", "..."):
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw_line in lines[1:end_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            existing = meta.get(current_list_key)
            if not isinstance(existing, list):
                existing = []
                meta[current_list_key] = existing
            existing.append(_parse_yaml_scalar(stripped[2:]))
            continue
        if ":" in raw_line and not raw_line[0].isspace():
            key_raw, val_raw = raw_line.split(":", 1)
            key = key_raw.strip().strip('"').strip("'")
            if not key:
                current_list_key = None
                continue
            val_clean = _strip_yaml_inline_comment(val_raw.strip())
            if not val_clean:
                meta[key] = None
                current_list_key = key
            else:
                meta[key] = _parse_yaml_scalar(val_clean)
                current_list_key = None
        else:
            current_list_key = None

    body = "".join(lines[end_idx + 1 :])
    if body.startswith("\r\n"):
        body = body[2:]
    elif body.startswith("\n"):
        body = body[1:]
    return meta, body


def _is_truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "on")
    return False


def _valid_date(year: int, month: int, day: int) -> dt.date | None:
    if not (_MIN_VALID_YEAR <= year <= _MAX_VALID_YEAR):
        return None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def extract_title_date(text: str) -> dt.date | None:
    """Extract the first valid calendar date from a note title or filename."""
    if not text:
        return None
    norm = unicodedata.normalize("NFC", text)
    for m in _CJK_DATE_RE.finditer(norm):
        d = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d is not None:
            return d
    for m in _SEP_DATE_RE.finditer(norm):
        d = _valid_date(int(m.group(1)), int(m.group(3)), int(m.group(4)))
        if d is not None:
            return d
    for m in _SHORT_DOT_DATE_RE.finditer(norm):
        yy = int(m.group(1))
        year = 1900 + yy if yy >= 90 else 2000 + yy
        d = _valid_date(year, int(m.group(2)), int(m.group(3)))
        if d is not None:
            return d
    for m in _COMPACT_DATE_RE.finditer(norm):
        d = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d is not None:
            return d
    return None


def _parse_datetime_value(value: Any) -> dt.datetime | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = to_local(value)
        if parsed is not None and _MIN_VALID_YEAR <= parsed.year <= _MAX_VALID_YEAR:
            return parsed
        return None
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", value.strip())
    if not text:
        return None
    # Normalize fractional seconds to 6 digits for Python 3.9 fromisoformat compatibility.
    iso_candidate = _ISO_FRAC_RE.sub(
        lambda m: "." + (m.group(1)[1:7]).ljust(6, "0"),
        text,
    )
    parsed = to_local(iso_candidate)
    if parsed is not None and _MIN_VALID_YEAR <= parsed.year <= _MAX_VALID_YEAR:
        return parsed
    d = extract_title_date(text)
    if d is not None:
        return dt.datetime(d.year, d.month, d.day, 0, 0, 0)
    return None


def resolve_timestamp(
    *,
    clean_title: str,
    file_stem: str,
    meta: dict[str, Any],
    prefer_title_date: bool,
    rel_notes: str,
) -> tuple[dt.datetime | None, dict[str, str] | None, str | None]:
    """Resolve real creation timestamp, optional override record, and original created_at string."""
    title_date = extract_title_date(clean_title) or extract_title_date(file_stem)
    inferred_dt = _parse_datetime_value(meta.get("date_inferred"))
    if inferred_dt is None:
        inferred_dt = _parse_datetime_value(meta.get("date"))
    created_dt = _parse_datetime_value(meta.get("created_at"))
    if created_dt is None:
        created_dt = _parse_datetime_value(meta.get("created"))
    modified_dt = _parse_datetime_value(meta.get("modified_at"))
    if modified_dt is None:
        modified_dt = _parse_datetime_value(meta.get("updated_at"))
    if modified_dt is None:
        modified_dt = _parse_datetime_value(meta.get("modified"))

    hint_date: dt.date | None = None
    hint_reason: str | None = None
    if title_date is not None:
        hint_date = title_date
        hint_reason = "title_date"
    elif inferred_dt is not None:
        hint_date = inferred_dt.date()
        hint_reason = "date_inferred"

    if created_dt is not None:
        if prefer_title_date and hint_date is not None and hint_date < created_dt.date():
            resolved = dt.datetime(hint_date.year, hint_date.month, hint_date.day, 0, 0, 0)
            override = {
                "path": rel_notes,
                "from": created_dt.strftime("%Y-%m-%d"),
                "to": hint_date.isoformat(),
                "reason": hint_reason or "title_date",
            }
            return resolved, override, created_dt.strftime("%Y-%m-%dT%H:%M:%S")
        return created_dt, None, None

    if title_date is not None:
        return dt.datetime(title_date.year, title_date.month, title_date.day, 0, 0, 0), None, None
    if inferred_dt is not None:
        return inferred_dt, None, None
    if modified_dt is not None:
        return modified_dt, None, None
    return None, None, None


def _clean_title(meta: dict[str, Any], file_path: Path) -> str:
    raw = meta.get("title")
    candidate = str(raw).strip() if isinstance(raw, str) and raw.strip() else file_path.name
    candidate = unicodedata.normalize("NFC", candidate).strip()
    cleaned = _TRAILING_NOTE_EXT_RE.sub("", candidate).strip()
    return cleaned or _TRAILING_NOTE_EXT_RE.sub("", unicodedata.normalize("NFC", file_path.name)).strip()


_PII_PRIORITY: dict[str, int] = {
    "secret": 0,
    "id_number": 1,
    "bank_card": 2,
    "phone": 3,
    "email": 4,
}


def _detect_pii_kinds(
    text: str,
    blocked_kinds: frozenset[str],
    *,
    repo_root: Path | None = None,
    custom_rules: tuple[CustomPiiRule, ...] | None = None,
) -> list[str]:
    resolved_custom = load_custom_pii_rules(repo_root) if custom_rules is None else custom_rules
    patterns = list(PII_PATTERNS) + [(r.kind, r.pattern) for r in resolved_custom]
    found: set[str] = set()
    for kind, pat in patterns:
        if kind in blocked_kinds and pat.search(text):
            found.add(kind)
    if not found:
        return []
    return sorted(found, key=lambda k: (_PII_PRIORITY.get(k, 99), k))


def _index_audio_files(archive_root: Path) -> dict[str, Path]:
    audio_dir = archive_root / "audio"
    if not audio_dir.is_dir() or audio_dir.is_symlink():
        return {}
    index: dict[str, Path] = {}
    try:
        entries = sorted(audio_dir.iterdir())
    except OSError:
        return {}
    for item in entries:
        if item.is_symlink() and not _is_within_root(item, audio_dir):
            continue
        if not item.is_file():
            continue
        if item.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        norm_name = unicodedata.normalize("NFC", item.name)
        index[norm_name] = item
    return index


def _find_companion_audio_uri(
    *,
    file_path: Path,
    clean_title: str,
    meta: dict[str, Any],
    archive_root: Path,
    audio_index: dict[str, Path],
    media_mount: str | None,
) -> str | None:
    if not media_mount or not audio_index:
        return None
    audio_dir = archive_root / "audio"
    candidates: list[str] = []

    for key in ("audio_file", "audio_filename", "audio"):
        raw = meta.get(key)
        if isinstance(raw, str) and raw.strip():
            norm = unicodedata.normalize("NFC", raw.strip().replace("\\", "/"))
            if norm.startswith("audio/"):
                norm = norm[len("audio/") :]
            if "/" not in norm and norm not in ("", ".", ".."):
                candidates.append(norm)

    lower_name = file_path.name.lower()
    if lower_name.endswith(".audio.md") or candidates:
        base_stem = _TRAILING_NOTE_EXT_RE.sub("", unicodedata.normalize("NFC", file_path.name))
        stems = list(dict.fromkeys(s for s in (base_stem, clean_title) if s))
        for stem in stems:
            for ext in AUDIO_EXTENSIONS:
                candidates.append(f"{stem}{ext}")

    for cand_name in candidates:
        matched_path = audio_index.get(cand_name)
        if matched_path is None:
            continue
        if not _is_within_root(matched_path, audio_dir):
            continue
        uri = f"media://{media_mount}/{cand_name}"
        try:
            parse_media_uri(uri)
        except ValueError:
            continue
        return uri
    return None


def _compose_content(clean_title: str, body: str, audio_uri: str | None) -> str:
    body_clean = body.strip("\n")
    lines = body_clean.splitlines()
    first_nonempty_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip():
            first_nonempty_idx = idx
            break

    has_title_h1 = False
    if clean_title and first_nonempty_idx is not None:
        first_line = lines[first_nonempty_idx].strip()
        if first_line.startswith("# ") and not first_line.startswith("##"):
            heading_text = _TRAILING_NOTE_EXT_RE.sub(
                "", unicodedata.normalize("NFC", first_line[2:].strip())
            ).strip()
            if heading_text == clean_title:
                has_title_h1 = True

    audio_line = f"> Audio: `{audio_uri}`" if audio_uri else None

    if has_title_h1 and first_nonempty_idx is not None:
        if audio_line:
            before = lines[: first_nonempty_idx + 1]
            after = lines[first_nonempty_idx + 1 :]
            while after and not after[0].strip():
                after.pop(0)
            parts = ["\n".join(before), audio_line]
            if after:
                parts.append("\n".join(after))
            return "\n\n".join(parts)
        return body_clean

    parts_out: list[str] = []
    if clean_title:
        parts_out.append(f"# {clean_title}")
    if audio_line:
        parts_out.append(audio_line)
    parts_out.append(body_clean)
    return "\n\n".join(parts_out)


def _route_entry(
    candidates: tuple[str, ...],
    category: str,
    rules: ArchiveRules,
) -> tuple[str, str | None, str | None]:
    """Return ``(action, stream, role)`` where action is ``'skip'`` or ``'ingest'``."""
    for pat in rules.skip_paths:
        if _match_exact(candidates, pat):
            return "skip", None, None
    for pat in rules.skip_prefixes:
        if _match_prefix(candidates, pat):
            return "skip", None, None
    for pat in rules.skip_globs:
        if any(_match_glob(cand, pat) for cand in candidates):
            return "skip", None, None

    for rule in rules.routes:
        if rule.match_exact and not any(_match_exact(candidates, p) for p in rule.match_exact):
            continue
        if rule.match_prefix and not any(_match_prefix(candidates, p) for p in rule.match_prefix):
            continue
        if rule.match_glob and not any(
            _match_glob(cand, p) for p in rule.match_glob for cand in candidates
        ):
            continue
        if rule.match_category and category not in rule.match_category:
            continue
        if rule.action == "skip":
            return "skip", None, None
        return "ingest", rule.stream or rules.default_stream, rule.role

    if category == "clip_or_ref":
        return "ingest", "reference", "import"
    return "ingest", rules.default_stream, rules.default_role


def _build_entry_id(
    *,
    source_slug: str,
    meta: dict[str, Any],
    rel_notes: str,
    body_sha256: str,
) -> str:
    for key in ("youdao_file_id", "youdao_id", "id"):
        raw = meta.get(key)
        if raw is not None and not isinstance(raw, (bool, list, dict)):
            cleaned = _SAFE_ID_RE.sub("_", str(raw).strip()).strip("_")
            if cleaned:
                return f"{source_slug}-{cleaned}"[:200]
    # Stable fallback hash independent of timestamp overrides or media_mount changes.
    digest = hashlib.sha256(f"{rel_notes}|{body_sha256}".encode("utf-8")).hexdigest()[:16]
    return f"{source_slug}-{digest}"


def _build_origin(
    *,
    rel_notes: str,
    meta: dict[str, Any],
    orig_created_iso: str | None,
) -> str:
    parts = [f"path={rel_notes}"]
    for key in ("raw_source", "source", "source_app", "platform"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(f"raw_source={val.strip()}")
            break
    if orig_created_iso:
        parts.append(f"created_at={orig_created_iso}")
    raw = "; ".join(parts).replace("|", "/").replace("-->", "->")
    return clean_meta_value(raw, "origin")


def _has_archive_markers(directory: Path) -> bool:
    return (
        (directory / ".secondbrainignore").is_file()
        or (directory / "metadata" / "sensitive-skip-manifest.json").is_file()
    )


def _has_bundle_markers(directory: Path) -> bool:
    return _has_archive_markers(directory) or (directory / "audio").is_dir()


def _detect_archive_roots(path: Path) -> tuple[Path, Path, Path, bool]:
    """Return ``(archive_root, notes_root, scan_root, is_single_file)``.

    Walks ancestors for both single-file and subfolder inputs so archive-level
    ``.secondbrainignore`` and ``metadata/sensitive-skip-manifest.json`` are
    always discovered and never bypassed when importing a subdirectory.
    """
    is_single = path.is_file() or (path.is_symlink() and not path.is_dir())
    if is_single:
        lex_file = path.parent.resolve() / path.name
        start_dir = lex_file.parent
    else:
        lex_file = None
        start_dir = path.resolve()

    # Check if caller pointed directly at an archive root containing a `notes/` dir.
    if not is_single:
        notes_sub = start_dir / "notes"
        if notes_sub.is_dir() and not notes_sub.is_symlink():
            return start_dir, notes_sub.resolve(), notes_sub.resolve(), False

    # Walk ancestors to find enclosing archive root (preferring `notes/` bundle or marker dir).
    for anc in (start_dir, *start_dir.parents):
        if anc.name == "notes":
            grand = anc.parent
            if _has_bundle_markers(grand):
                ar = grand.resolve()
                nr = anc.resolve()
                return ar, nr, (lex_file if lex_file is not None else start_dir), is_single
        if _has_archive_markers(anc):
            ar = anc.resolve()
            notes_sub = ar / "notes"
            if notes_sub.is_dir() and not notes_sub.is_symlink() and _is_within_root(start_dir, notes_sub.resolve()):
                nr = notes_sub.resolve()
            else:
                nr = ar
            return ar, nr, (lex_file if lex_file is not None else start_dir), is_single

    return start_dir, start_dir, (lex_file if lex_file is not None else start_dir), is_single


def _discover_markdown_candidates(
    notes_root: Path,
    archive_root: Path,
    single_file: Path | None,
) -> tuple[list[Path], list[Path]]:
    """Return ``(markdown_files, escaped_symlink_dirs)`` without descending outside archive_root."""
    if single_file is not None:
        return [single_file], []

    md_files: list[Path] = []
    escaped_dirs: list[Path] = []

    def walk_dir(cur: Path) -> None:
        try:
            items = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for item in items:
            if item.is_symlink():
                if not _is_within_root(item, archive_root):
                    if item.name.lower().endswith(".md"):
                        md_files.append(item)
                    else:
                        escaped_dirs.append(item)
                    continue
                if item.is_dir():
                    # Do not follow directory symlinks into cycles; check if protected/ignored only.
                    continue
                if item.name.lower().endswith(".md"):
                    md_files.append(item)
                continue
            if item.is_dir():
                walk_dir(item)
            elif item.name.lower().endswith(".md"):
                md_files.append(item)

    walk_dir(notes_root)
    return md_files, escaped_dirs


class MarkdownArchiveAdapter:
    name: str = "markdown_archive"
    description: str = (
        "Historical Markdown archive batch importer "
        "(YAML frontmatter, routing rules, privacy gates, media:// audio pointers)"
    )
    default_source: str = "markdown-archive"
    suffixes: tuple[str, ...] = (".md",)
    source_kind: SourceKind = "batch_import"

    def parse_batch(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
        rules_path: Path | None = None,
        media_mount: str | None = None,
        repo_root: Path | None = None,
    ) -> tuple[ParseResult, dict[str, Any]]:
        result = ParseResult()
        # Capture one immutable custom-rule snapshot for the whole batch so block sets
        # and detection patterns never drift if the local config is replaced mid-run.
        custom_rules = load_custom_pii_rules(repo_root)
        rules = load_rules(rules_path, repo_root=repo_root, custom_rules=custom_rules)
        eff_source = sanitize_slug(source or rules.source or self.default_source, field="source")

        eff_mount: str | None = None
        if media_mount is not None:
            cleaned = str(media_mount).strip()
            if not cleaned or not MOUNT_NAME_RE.fullmatch(cleaned):
                raise ValueError(f"invalid media_mount {media_mount!r}")
            eff_mount = cleaned
        else:
            eff_mount = rules.media_mount

        archive_root, notes_root, scan_root, is_single = _detect_archive_roots(path)

        skipped_by_reason: dict[str, int] = {}
        skipped_files: list[dict[str, Any]] = []
        date_overrides: list[dict[str, str]] = []
        duplicate_details: list[dict[str, str]] = []
        by_stream: dict[str, int] = {}
        by_role: dict[str, int] = {}

        def record_skip(rel_display: str, reason: str, extra: dict[str, Any] | None = None) -> None:
            skipped_by_reason[reason] = skipped_by_reason.get(reason, 0) + 1
            rec: dict[str, Any] = {"path": rel_display, "reason": reason}
            if extra:
                rec.update(extra)
            skipped_files.append(rec)

        def make_summary(total_candidates: int, accepted: int, dup_dropped: int, audio_attached: int) -> dict[str, Any]:
            return {
                "archive_root": str(archive_root),
                "notes_root": str(notes_root),
                "rules_path": str(rules_path) if rules_path is not None else None,
                "media_mount": eff_mount,
                "total_candidates": total_candidates,
                "accepted": accepted,
                "skipped_total": sum(skipped_by_reason.values()),
                "skipped_by_reason": dict(sorted(skipped_by_reason.items())),
                "by_stream": dict(sorted(by_stream.items())),
                "by_role": dict(sorted(by_role.items())),
                "date_overrides_count": len(date_overrides),
                "date_overrides": date_overrides,
                "duplicates_dropped": dup_dropped,
                "duplicate_details": duplicate_details,
                "audio_pointers_attached": audio_attached,
                "skipped_files": skipped_files,
            }

        # Fail-closed loading of archive-level sensitive ignore & manifest files.
        try:
            ignore_patterns = _load_ignore_patterns(archive_root)
        except OSError as exc:
            result.errors.append(f".secondbrainignore: cannot read ({exc})")
            return result, make_summary(0, 0, 0, 0)

        try:
            manifest_paths, manifest_ids = _load_sensitive_manifest(archive_root)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            result.errors.append(f"metadata/sensitive-skip-manifest.json: invalid ({exc})")
            return result, make_summary(0, 0, 0, 0)

        audio_index = _index_audio_files(archive_root) if eff_mount else {}
        single_path = scan_root if is_single else None
        md_files, escaped_dirs = _discover_markdown_candidates(scan_root, archive_root, single_path)

        for esc_dir in escaped_dirs:
            try:
                rel_disp = _norm_rel(esc_dir.relative_to(notes_root).as_posix())
            except ValueError:
                try:
                    rel_disp = _norm_rel(esc_dir.relative_to(archive_root).as_posix())
                except ValueError:
                    rel_disp = unicodedata.normalize("NFC", esc_dir.name)
            record_skip(rel_disp, "symlink_escape")

        prepared: list[_PreparedItem] = []

        for file_path in md_files:
            result.files_scanned += 1
            safe_disp = unicodedata.normalize("NFC", file_path.name)
            try:
                safe_disp = _norm_rel(file_path.relative_to(notes_root).as_posix())
            except ValueError:
                try:
                    safe_disp = _norm_rel(file_path.relative_to(archive_root).as_posix())
                except ValueError:
                    pass

            # Pre-open security gate 1: symlink escape outside archive_root (never open).
            if not _is_within_root(file_path, archive_root):
                record_skip(safe_disp, "symlink_escape")
                result.ignored_files += 1
                continue

            # Fail-closed relative path computation (never fall back to bare basename).
            try:
                rel_archive = _norm_rel(file_path.relative_to(archive_root).as_posix())
            except ValueError:
                try:
                    rel_archive = _norm_rel(file_path.resolve().relative_to(archive_root).as_posix())
                except (OSError, ValueError):
                    record_skip(safe_disp, "symlink_escape")
                    result.ignored_files += 1
                    continue
            try:
                rel_notes = _norm_rel(file_path.relative_to(notes_root).as_posix())
            except ValueError:
                try:
                    rel_notes = _norm_rel(file_path.resolve().relative_to(notes_root).as_posix())
                except (OSError, ValueError):
                    rel_notes = rel_archive
            candidates = tuple(dict.fromkeys((rel_archive, rel_notes)))

            # For in-archive symlinks, also check resolved target paths against protected/ignore/manifest.
            sec_candidates = candidates
            res_target: Path | None = None
            if file_path.is_symlink():
                try:
                    res_target = file_path.resolve()
                    extra_cands: list[str] = list(candidates)
                    try:
                        extra_cands.append(_norm_rel(res_target.relative_to(archive_root).as_posix()))
                    except ValueError:
                        pass
                    try:
                        extra_cands.append(_norm_rel(res_target.relative_to(notes_root).as_posix()))
                    except ValueError:
                        pass
                    sec_candidates = tuple(dict.fromkeys(extra_cands))
                except OSError:
                    record_skip(rel_notes, "symlink_escape")
                    result.ignored_files += 1
                    continue

            # Pre-open security gate 2: protected path (lexical + resolved target, never open).
            if is_protected_path(file_path, base=archive_root) or (
                res_target is not None and is_protected_path(res_target, base=archive_root)
            ):
                record_skip(rel_notes, "protected_path")
                result.ignored_files += 1
                continue

            # Pre-open security gate 3: .secondbrainignore (never open).
            if ignore_patterns and any(_match_ignore_pattern(sec_candidates, pat) for pat in ignore_patterns):
                record_skip(rel_notes, "secondbrainignore")
                result.ignored_files += 1
                continue

            # Pre-open security gate 4: sensitive-skip-manifest.json path match (never open).
            if manifest_paths and any(cand in manifest_paths for cand in sec_candidates):
                record_skip(rel_notes, "sensitive_manifest")
                result.ignored_files += 1
                continue

            # Now safe to read file text.
            try:
                raw_text = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                result.errors.append(f"{rel_notes}: cannot read ({exc})")
                continue

            meta, body = parse_frontmatter(raw_text)

            # Post-open security gate 4b: sensitive-skip-manifest.json ID match.
            if manifest_ids:
                matched_manifest_id = False
                for id_key in _MANIFEST_ID_FIELDS:
                    raw_id = meta.get(id_key)
                    if raw_id is not None and not isinstance(raw_id, (bool, list, dict)):
                        if str(raw_id).strip() in manifest_ids:
                            matched_manifest_id = True
                            break
                if matched_manifest_id:
                    record_skip(rel_notes, "sensitive_manifest")
                    result.ignored_files += 1
                    continue

            # Post-open security gate 5: frontmatter sensitive markers.
            ingest_policy = str(meta.get("ingest_policy") or "").strip().lower()
            if (
                _is_truthy_flag(meta.get("sensitive"))
                or _is_truthy_flag(meta.get("secondbrain_skip"))
                or ingest_policy in _SENSITIVE_INGEST_POLICIES
            ):
                record_skip(rel_notes, "frontmatter_sensitive")
                result.ignored_files += 1
                continue

            # Post-open security gate 6: structural stop markers (ai-stop / 禁止读取).
            if has_stop_marker(raw_text):
                record_skip(rel_notes, "stop_marker")
                result.ignored_files += 1
                continue

            # Empty body gate.
            if _is_truthy_flag(meta.get("is_empty_body")) or not body.strip():
                record_skip(rel_notes, "empty_body")
                result.ignored_files += 1
                continue

            title = _clean_title(meta, file_path)

            # Post-open security gate 7: PII / secret scan (never log matched value or snippet).
            pii_kinds = _detect_pii_kinds(
                f"{title}\n{body}",
                rules.pii_block_kinds,
                custom_rules=custom_rules,
            )
            if pii_kinds:
                record_skip(rel_notes, f"pii:{pii_kinds[0]}", {"pii_kinds": pii_kinds})
                result.ignored_files += 1
                continue

            # Routing rules (including skip_paths / skip_prefixes / skip_globs / skip routes).
            category = str(meta.get("category") or "").strip().lower()
            action, target_stream, target_role = _route_entry(candidates, category, rules)
            if action == "skip":
                record_skip(rel_notes, "rule_skip")
                result.ignored_files += 1
                continue

            # Real creation date resolution & no-fake-date gate.
            ts, override_rec, orig_created_iso = resolve_timestamp(
                clean_title=title,
                file_stem=_TRAILING_NOTE_EXT_RE.sub("", unicodedata.normalize("NFC", file_path.stem)),
                meta=meta,
                prefer_title_date=rules.prefer_title_date,
                rel_notes=rel_notes,
            )
            if ts is None:
                if rules.skip_undated:
                    record_skip(rel_notes, "undated")
                    result.ignored_files += 1
                    continue
                try:
                    ts = dt.datetime.fromtimestamp(file_path.stat().st_mtime).replace(microsecond=0)
                except OSError:
                    record_skip(rel_notes, "undated")
                    result.ignored_files += 1
                    continue

            audio_uri = _find_companion_audio_uri(
                file_path=file_path,
                clean_title=title,
                meta=meta,
                archive_root=archive_root,
                audio_index=audio_index,
                media_mount=eff_mount,
            )

            final_content = _compose_content(title, body, audio_uri)
            norm_body_for_dedupe = " ".join(unicodedata.normalize("NFC", body).split())
            body_sha256 = hashlib.sha256(norm_body_for_dedupe.encode("utf-8")).hexdigest()
            entry_id = _build_entry_id(
                source_slug=eff_source,
                meta=meta,
                rel_notes=rel_notes,
                body_sha256=body_sha256,
            )
            origin = _build_origin(
                rel_notes=rel_notes,
                meta=meta,
                orig_created_iso=orig_created_iso,
            )

            entry = CaptureEntry(
                timestamp=ts,
                source=eff_source,
                role=target_role,  # type: ignore[arg-type]
                content=final_content,
                kind=target_stream or rules.default_stream,
                entry_id=entry_id,
                origin=origin,
                machine_id=machine_id,
            )
            prepared.append(
                _PreparedItem(
                    rel_notes=rel_notes,
                    rel_archive=rel_archive,
                    entry=entry,
                    body_sha256=body_sha256,
                    has_audio=audio_uri is not None,
                    date_override=override_rec,
                )
            )

        # Deterministic exact-content deduplication.
        duplicates_dropped = 0
        kept_items: list[_PreparedItem] = []
        if rules.dedupe_exact and prepared:
            groups: dict[str, list[_PreparedItem]] = {}
            for item in prepared:
                groups.setdefault(item.body_sha256, []).append(item)
            for group in groups.values():
                if len(group) == 1:
                    kept_items.append(group[0])
                    continue
                ordered = sorted(
                    group,
                    key=lambda it: (
                        0 if it.has_audio else 1,
                        it.entry.timestamp,
                        len(it.rel_notes),
                        it.rel_notes,
                    ),
                )
                winner = ordered[0]
                kept_items.append(winner)
                for loser in ordered[1:]:
                    duplicates_dropped += 1
                    duplicate_details.append({"kept": winner.rel_notes, "dropped": loser.rel_notes})
                    record_skip(loser.rel_notes, "duplicate_content")
                    result.ignored_files += 1
        else:
            kept_items = prepared

        kept_items.sort(key=lambda it: (it.entry.timestamp, it.rel_notes, it.entry.entry_id or ""))

        # Deterministically disambiguate any entry_id collisions across distinct kept items
        # so writer.py idempotency never silently drops a distinct note.
        id_counts: dict[str, int] = {}
        for item in kept_items:
            eid = item.entry.entry_id or ""
            id_counts[eid] = id_counts.get(eid, 0) + 1
        colliding_ids = {eid for eid, cnt in id_counts.items() if cnt > 1}
        if colliding_ids:
            used_ids = {it.entry.entry_id or "" for it in kept_items if (it.entry.entry_id or "") not in colliding_ids}
            disambiguated: list[_PreparedItem] = []
            for item in kept_items:
                eid = item.entry.entry_id or ""
                if eid in colliding_ids:
                    path_hash = hashlib.sha256(item.rel_notes.encode("utf-8")).hexdigest()[:8]
                    base_eid = eid[: 200 - len(path_hash) - 1]
                    cand_eid = f"{base_eid}-{path_hash}"
                    suffix = 2
                    while cand_eid in used_ids:
                        tag = f"-{path_hash}-{suffix}"
                        cand_eid = f"{eid[: 200 - len(tag)]}{tag}"
                        suffix += 1
                    used_ids.add(cand_eid)
                    item = dataclasses.replace(
                        item,
                        entry=dataclasses.replace(item.entry, entry_id=cand_eid),
                    )
                disambiguated.append(item)
            kept_items = disambiguated

        audio_pointers_attached = 0
        for item in kept_items:
            result.entries.append(item.entry)
            by_stream[item.entry.kind] = by_stream.get(item.entry.kind, 0) + 1
            role_label = item.entry.role or "default"
            by_role[role_label] = by_role.get(role_label, 0) + 1
            if item.has_audio:
                audio_pointers_attached += 1
            if item.date_override is not None:
                date_overrides.append(item.date_override)

        total_candidates = len(md_files) + len(escaped_dirs)
        summary = make_summary(
            total_candidates=total_candidates,
            accepted=len(kept_items),
            dup_dropped=duplicates_dropped,
            audio_attached=audio_pointers_attached,
        )
        return result, summary

    def parse_path(
        self,
        path: Path,
        *,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> ParseResult:
        parsed, _ = self.parse_batch(path, source=source, machine_id=machine_id)
        return parsed
