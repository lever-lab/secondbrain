"""Shared privacy redaction and protected-zone helpers (stdlib only, Python 3.9+)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import unicodedata
from pathlib import Path

from lever_secondbrain.runtime.toml_compat import loads as load_toml_str

PII_PATTERNS = [
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)\d{3,4}-\d{7,8}(?!\d)")),
    ("id_number", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("secret", re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_\-]{16,}\b")),
    ("secret", re.compile(r"\b(?:api[_-]?key|password|passwd|token|secret)\b\s*[:=\uff1a]\s*\S{6,}", re.I)),
]

CUSTOM_PII_FILENAME = "privacy_patterns.local.toml"
_CUSTOM_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


@dataclass(frozen=True)
class CustomPiiRule:
    kind: str
    pattern: re.Pattern[str]
    block_asset_admission: bool = True
    block_markdown_archive: bool = True


_CUSTOM_PII_CACHE: dict[Path, tuple[tuple[bytes, int], tuple[CustomPiiRule, ...]]] = {}

# Hard-deny protected directory names (NFC-normalized).
PROTECTED_DIR_NAMES: frozenset[str] = frozenset({
    "\u6211\u7684\u8bb0\u5f55",
    "\u53d7\u4fdd\u62a4\u8d44\u6599",
    "\u5bc6\u5c01\u5e95\u7a3f",
    "\u65e7\u9605\u8bfb\u526f\u672c",
    "\u5bfc\u51fa",
    "\u5907\u4efd",
})

STOP_MARKERS: tuple[str, ...] = ("ai-stop", "\u7981\u6b62\u8bfb\u53d6")
_STOP_MARKER_SET: frozenset[str] = frozenset(STOP_MARKERS)
_PATH_STOP_MARKER_RE = re.compile(r"(?:ai-stop|\u7981\u6b62\u8bfb\u53d6)", re.I)

# Structural stop markers (never match normal prose, inline code, or substrings):
# 1. YAML/frontmatter boolean key, e.g. `ai-stop: true` or `\u7981\u6b62\u8bfb\u53d6: yes`.
_STOP_KV_RE = re.compile(
    r"^\s*(?:ai-stop|\u7981\u6b62\u8bfb\u53d6)\s*:\s*[\"']?(?:true|yes|1|on)[\"']?\s*(?:#.*)?$",
    re.M | re.I,
)
# 2. YAML list item holding a standalone stop tag, e.g. `  - ai-stop` or `- #ai-stop`.
_STOP_LIST_ITEM_RE = re.compile(
    r"^\s*-\s*[\"']?#?(?:ai-stop|\u7981\u6b62\u8bfb\u53d6)[\"']?\s*(?:#.*)?$",
    re.M | re.I,
)
# 3. `tags:` / `labels:` line (parsed for standalone tag tokens).
_STOP_TAGS_LINE_RE = re.compile(r"^\s*(?:tags|labels)\s*:\s*(.+?)\s*$", re.M | re.I)
# 4. Standalone marker line anywhere in the file or entry.
_STOP_STANDALONE_LINE_RE = re.compile(
    r"^\s*(?:<!--\s*)?(?:#\s*|#)?(?:ai-stop|\u7981\u6b62\u8bfb\u53d6)(?:\s*-->)?\s*$",
    re.M | re.I,
)


def _clean_tag_token(raw: str) -> str:
    token = raw.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        token = token[1:-1].strip()
    if token.startswith("#"):
        token = token[1:].strip()
    return token.lower()


def _tags_line_has_stop_marker(value: str) -> bool:
    raw = value.strip()
    if not raw:
        return False
    if raw.startswith("["):
        close_idx = raw.find("]")
        if close_idx != -1:
            inner = raw[1:close_idx]
            return any(_clean_tag_token(part) in _STOP_MARKER_SET for part in inner.split(","))
        return False
    if _clean_tag_token(raw) in _STOP_MARKER_SET:
        return True
    if "," in raw:
        return any(_clean_tag_token(part) in _STOP_MARKER_SET for part in raw.split(","))
    parts = raw.split()
    if len(parts) > 1 and all(p.startswith("#") for p in parts):
        return any(_clean_tag_token(p) in _STOP_MARKER_SET for p in parts)
    return False


def has_stop_marker(text: str | None) -> bool:
    """Return True only when text contains an explicit structural ai-stop or do-not-read marker."""
    if not isinstance(text, str) or not text:
        return False
    norm = unicodedata.normalize("NFC", text)
    if _STOP_KV_RE.search(norm) is not None:
        return True
    if _STOP_LIST_ITEM_RE.search(norm) is not None:
        return True
    if _STOP_STANDALONE_LINE_RE.search(norm) is not None:
        return True
    for match in _STOP_TAGS_LINE_RE.finditer(norm):
        if _tags_line_has_stop_marker(match.group(1)):
            return True
    return False


def _segment_is_protected(segment: str) -> bool:
    norm = unicodedata.normalize("NFC", segment)
    return norm in PROTECTED_DIR_NAMES or (_PATH_STOP_MARKER_RE.search(norm) is not None)


def _parts_under(path: Path, base: Path | None) -> tuple[str, ...]:
    if base is not None:
        try:
            return path.relative_to(base).parts
        except ValueError:
            return path.parts
    return path.parts


def is_protected_path(path: Path | str, base: Path | None = None) -> bool:
    """Return True if path (lexically or after resolving symlinks) hits a protected zone.

    Checks both the unexpanded path segments (blocking protected-named symlinks
    pointing to unprotected targets) and the resolved target segments (blocking
    innocuous symlinks pointing into protected zones). When ``base`` is given,
    ancestor directories above ``base`` are excluded unless the path escapes ``base``.
    """
    raw = Path(path)
    raw_base = Path(base) if base is not None else None

    raw_under_base = False
    if raw_base is not None:
        try:
            raw_parts = raw.relative_to(raw_base).parts
            raw_under_base = True
        except ValueError:
            raw_parts = raw.parts
    else:
        raw_parts = raw.parts
    if any(_segment_is_protected(part) for part in raw_parts):
        return True

    target = raw if (raw.is_absolute() or raw_base is None or raw_under_base) else (raw_base / raw)
    try:
        resolved = target.resolve()
    except OSError:
        return True

    resolved_base: Path | None = None
    if raw_base is not None:
        try:
            resolved_base = raw_base.resolve()
        except OSError:
            resolved_base = raw_base

    return any(_segment_is_protected(part) for part in _parts_under(resolved, resolved_base))


def custom_pii_config_path(repo_root: Path) -> Path:
    return Path(repo_root) / ".runtime" / CUSTOM_PII_FILENAME


def _parse_rule_bool(value: object, field: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"privacy_patterns.local.toml: '{field}' must be a boolean")


def load_custom_pii_rules(repo_root: Path | None) -> tuple[CustomPiiRule, ...]:
    """Load optional user-defined PII rules from `.runtime/privacy_patterns.local.toml`.

    Returns an empty tuple when the file is absent. Fails closed with `ValueError`
    when the file exists but is malformed TOML or contains an invalid regex.
    """
    if repo_root is None:
        return ()
    cfg_path = custom_pii_config_path(repo_root)
    try:
        raw_bytes = cfg_path.read_bytes()
    except FileNotFoundError:
        _CUSTOM_PII_CACHE.pop(cfg_path, None)
        return ()
    except OSError as exc:
        raise ValueError(f"cannot read {cfg_path}: {exc}") from exc

    sig = (hashlib.sha256(raw_bytes).digest(), len(raw_bytes))
    cached = _CUSTOM_PII_CACHE.get(cfg_path)
    if cached is not None and cached[0] == sig:
        return cached[1]

    try:
        data = load_toml_str(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"invalid {CUSTOM_PII_FILENAME}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid {CUSTOM_PII_FILENAME}: top-level table expected")

    raw_items = data.get("pattern", [])
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        raise ValueError(f"invalid {CUSTOM_PII_FILENAME}: [[pattern]] must be an array of tables")

    rules: list[CustomPiiRule] = []
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"invalid {CUSTOM_PII_FILENAME}: [[pattern]] #{idx} must be a table")
        kind = str(item.get("kind") or "").strip()
        if not _CUSTOM_KIND_RE.fullmatch(kind):
            raise ValueError(
                f"invalid {CUSTOM_PII_FILENAME}: [[pattern]] #{idx} has invalid kind {kind!r} "
                "(expected lowercase slug matching ^[a-z][a-z0-9_]{0,47}$)"
            )
        regex_raw = item.get("regex")
        if not isinstance(regex_raw, str) or not regex_raw.strip():
            raise ValueError(f"invalid {CUSTOM_PII_FILENAME}: [[pattern]] #{idx} requires non-empty 'regex'")
        ignore_case = _parse_rule_bool(item.get("ignore_case"), "ignore_case", True)
        block_asset = _parse_rule_bool(item.get("block_asset_admission"), "block_asset_admission", True)
        block_archive = _parse_rule_bool(item.get("block_markdown_archive"), "block_markdown_archive", True)
        flags = re.I if ignore_case else 0
        try:
            compiled = re.compile(regex_raw, flags)
        except re.error as exc:
            raise ValueError(
                f"invalid {CUSTOM_PII_FILENAME}: [[pattern]] #{idx} ({kind}) bad regex: {exc}"
            ) from exc
        rules.append(
            CustomPiiRule(
                kind=kind,
                pattern=compiled,
                block_asset_admission=block_asset,
                block_markdown_archive=block_archive,
            )
        )

    frozen = tuple(rules)
    _CUSTOM_PII_CACHE[cfg_path] = (sig, frozen)
    return frozen


def all_pii_patterns(repo_root: Path | None = None) -> list[tuple[str, re.Pattern[str]]]:
    patterns = list(PII_PATTERNS)
    for rule in load_custom_pii_rules(repo_root):
        patterns.append((rule.kind, rule.pattern))
    return patterns


def custom_asset_block_kinds(repo_root: Path | None = None) -> frozenset[str]:
    return frozenset(rule.kind for rule in load_custom_pii_rules(repo_root) if rule.block_asset_admission)


def custom_archive_block_kinds(repo_root: Path | None = None) -> frozenset[str]:
    return frozenset(rule.kind for rule in load_custom_pii_rules(repo_root) if rule.block_markdown_archive)


def personal_markers(repo_root: Path) -> list[str]:
    path = repo_root / ".runtime" / "personal-markers.txt"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def is_luhn_valid(digits: str) -> bool:
    """Return True when an all-ASCII-digit string passes the Luhn checksum."""
    if not digits or not digits.isascii() or not digits.isdigit():
        return False
    if set(digits) == {"0"}:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        digit = ord(ch) - 48
        if idx % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return (total % 10) == 0


def _bank_card_match_valid(match: re.Match[str]) -> bool:
    token = match.group(0)
    if token.isascii() and token.isdigit():
        return is_luhn_valid(token)
    return True


def sensitive_kinds(text: str, repo_root: Path) -> list[str]:
    value = text or ""
    kinds: list[str] = []
    for kind, pat in all_pii_patterns(repo_root):
        if kind == "bank_card":
            if any(_bank_card_match_valid(m) for m in pat.finditer(value)):
                kinds.append(kind)
        elif pat.search(value):
            kinds.append(kind)
    if any(marker in value for marker in personal_markers(repo_root)):
        kinds.append("personal_marker")
    return sorted(set(kinds))


def redact(text: str, repo_root: Path) -> str:
    out = text or ""
    for kind, pat in all_pii_patterns(repo_root):
        if kind == "bank_card":
            out = pat.sub(
                lambda m: "[redacted]" if _bank_card_match_valid(m) else m.group(0),
                out,
            )
        else:
            out = pat.sub("[redacted]", out)
    for marker in personal_markers(repo_root):
        out = out.replace(marker, "[redacted]")
    return out
