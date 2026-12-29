"""Stdlib TOML loader with Python 3.9/3.10 fallback.

Uses built-in tomllib on Python 3.11+, tomli if installed, and otherwise
a minimal parser covering the subset used by SecondBrain config files
(section headers, string/int/float/bool values, string arrays, and comments).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

try:  # Python 3.11+
    import tomllib as _toml_mod  # type: ignore[import-not-found]
except ModuleNotFoundError:
    try:  # Optional backport
        import tomli as _toml_mod  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        _toml_mod = None

_SECTION_RE = re.compile(r"^\[([A-Za-z0-9_.-]+)\]$")
_ARRAY_SECTION_RE = re.compile(r"^\[\[([A-Za-z0-9_.-]+)\]\]$")
_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+|\"[^\"]+\"|\'[^\']+\')\s*=\s*(.+)$")


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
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
        elif ch == "#" and not in_single and not in_double:
            return line[:idx].strip()
    return line.strip()


def _parse_value(raw: str) -> Any:
    val = raw.strip()
    if val == "true":
        return True
    if val == "false":
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if val.startswith("'"):
            return val[1:-1]
        return ast.literal_eval(val)
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return ast.literal_eval(val)
    try:
        return int(val.replace("_", ""))
    except ValueError:
        pass
    try:
        return float(val.replace("_", ""))
    except ValueError:
        pass
    return val


def parse_toml_fallback(text: str) -> dict[str, Any]:
    """Parse a minimal TOML subset (tables and scalar/list key-value pairs)."""
    root: dict[str, Any] = {}
    current: dict[str, Any] = root
    for raw_line in text.splitlines():
        line = _strip_comment(raw_line)
        if not line:
            continue
        sec = _SECTION_RE.match(line)
        if sec:
            target = root
            for part in sec.group(1).split("."):
                nxt = target.setdefault(part, {})
                if not isinstance(nxt, dict):
                    nxt = {}
                    target[part] = nxt
                target = nxt
            current = target
            continue
        arr_sec = _ARRAY_SECTION_RE.match(line)
        if arr_sec:
            parts = arr_sec.group(1).split(".")
            target = root
            for part in parts[:-1]:
                nxt = target.setdefault(part, {})
                if not isinstance(nxt, dict):
                    nxt = {}
                    target[part] = nxt
                target = nxt
            key = parts[-1]
            table_list = target.get(key)
            if not isinstance(table_list, list):
                table_list = []
                target[key] = table_list
            new_table: dict[str, Any] = {}
            table_list.append(new_table)
            current = new_table
            continue
        kv = _KEY_RE.match(line)
        if kv:
            key = kv.group(1).strip()
            if (key.startswith('"') and key.endswith('"')) or (key.startswith("'") and key.endswith("'")):
                key = key[1:-1]
            current[key] = _parse_value(kv.group(2))
    return root


def loads(text: str) -> dict[str, Any]:
    """Load TOML from a string using tomllib when available, else fallback."""
    if _toml_mod is not None:
        return _toml_mod.loads(text)
    return parse_toml_fallback(text)


def load_toml_file(path: Path) -> dict[str, Any]:
    """Load a TOML file from disk using tomllib when available, else fallback."""
    if _toml_mod is not None:
        with path.open("rb") as f:
            return _toml_mod.load(f)
    return parse_toml_fallback(path.read_text(encoding="utf-8"))
