"""Stdlib TOML loader with pure-stdlib Python 3.9/3.10 recursive-descent fallback.

Uses built-in tomllib on Python 3.11+, tomli if installed, and otherwise a
self-contained recursive-descent TOML 1.0 parser supporting quoted/dotted
table headers, array-of-tables, dotted keys, basic/literal/multiline strings,
single/multiline arrays with comments, inline tables, numbers, booleans, and
tomllib-compatible ValueError checks on duplicate keys / invalid redefinitions.
"""

from __future__ import annotations

import datetime as dt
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

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_HEX_INT_RE = re.compile(r"^0x[0-9a-fA-F](?:_?[0-9a-fA-F])*$")
_OCT_INT_RE = re.compile(r"^0o[0-7](?:_?[0-7])*$")
_BIN_INT_RE = re.compile(r"^0b[01](?:_?[01])*$")
_DEC_INT_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:0|[1-9](?:_?[0-9])*)"
    r"(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)$"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}(?:\.\d+)?$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})?$"
)
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class _TomlParser:
    def __init__(self, text: str) -> None:
        self.text = text.replace("\r\n", "\n")
        self.n = len(self.text)
        self.pos = 0
        self.root: dict[str, Any] = {}
        self.current: dict[str, Any] = self.root
        self.explicit_tables: set[int] = {id(self.root)}
        self.dotted_tables: set[int] = set()
        self.frozen_inline_tables: set[int] = set()
        self.aot_lists: set[int] = set()

    def _error(self, msg: str) -> ValueError:
        line = self.text.count("\n", 0, self.pos) + 1
        last_nl = self.text.rfind("\n", 0, self.pos)
        col = self.pos - last_nl
        return ValueError(f"{msg} (at line {line}, column {col})")

    def _skip_ws(self) -> None:
        while self.pos < self.n and self.text[self.pos] in (" ", "\t"):
            self.pos += 1

    def _skip_ws_and_comments(self) -> None:
        self._skip_ws()
        if self.pos < self.n and self.text[self.pos] == "#":
            while self.pos < self.n and self.text[self.pos] != "\n":
                if self.text[self.pos] == "\r":
                    raise self._error("bare CR in comment")
                self.pos += 1

    def _skip_ws_nl_and_comments(self) -> None:
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch in (" ", "\t", "\n"):
                self.pos += 1
            elif ch == "#":
                while self.pos < self.n and self.text[self.pos] != "\n":
                    if self.text[self.pos] == "\r":
                        raise self._error("bare CR in comment")
                    self.pos += 1
            else:
                break

    def _expect_line_end(self) -> None:
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return
        if self.text[self.pos] == "\n":
            self.pos += 1
            return
        raise self._error(f"unexpected trailing character {self.text[self.pos]!r}")

    def _parse_escape(self) -> str:
        if self.pos >= self.n:
            raise self._error("unterminated escape sequence")
        esc = self.text[self.pos]
        self.pos += 1
        simple = {
            "b": "\b",
            "t": "\t",
            "n": "\n",
            "f": "\f",
            "r": "\r",
            '"': '"',
            "\\": "\\",
        }
        if esc in simple:
            return simple[esc]
        if esc in ("u", "U"):
            width = 4 if esc == "u" else 8
            hex_part = self.text[self.pos : self.pos + width]
            if len(hex_part) != width or not all(c in _HEX_DIGITS for c in hex_part):
                raise self._error(f"invalid unicode escape \\{esc}{hex_part}")
            self.pos += width
            cp = int(hex_part, 16)
            if 0xD800 <= cp <= 0xDFFF or cp > 0x10FFFF:
                raise self._error(f"invalid unicode scalar value U+{cp:X}")
            return chr(cp)
        raise self._error(f"invalid escape sequence \\{esc}")

    def _parse_basic_string(self, *, allow_multiline: bool = True) -> str:
        if self.text.startswith('"""', self.pos):
            if not allow_multiline:
                raise self._error("multiline basic string not allowed here")
            self.pos += 3
            if self.pos < self.n and self.text[self.pos] == "\n":
                self.pos += 1
            buf: list[str] = []
            while self.pos < self.n:
                if self.text.startswith('"""', self.pos):
                    qcount = 0
                    while self.pos + qcount < self.n and self.text[self.pos + qcount] == '"':
                        qcount += 1
                    if qcount > 5:
                        raise self._error("too many quotes at end of multiline basic string")
                    self.pos += qcount
                    if qcount > 3:
                        buf.append('"' * (qcount - 3))
                    return "".join(buf)
                ch = self.text[self.pos]
                if ch == "\\":
                    self.pos += 1
                    # Line-ending backslash: \ [ \t]* \n [ \t\n]*
                    scan = self.pos
                    while scan < self.n and self.text[scan] in (" ", "\t"):
                        scan += 1
                    if scan < self.n and self.text[scan] == "\n":
                        self.pos = scan + 1
                        while self.pos < self.n and self.text[self.pos] in (" ", "\t", "\n"):
                            self.pos += 1
                        continue
                    buf.append(self._parse_escape())
                elif ch == "\r":
                    raise self._error("bare CR inside string")
                else:
                    buf.append(ch)
                    self.pos += 1
            raise self._error("unterminated multiline basic string")

        self.pos += 1  # opening '"'
        buf = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(buf)
            if ch in ("\n", "\r"):
                raise self._error("unterminated basic string")
            if ch == "\\":
                self.pos += 1
                buf.append(self._parse_escape())
            else:
                buf.append(ch)
                self.pos += 1
        raise self._error("unterminated basic string")

    def _parse_literal_string(self, *, allow_multiline: bool = True) -> str:
        if self.text.startswith("'''", self.pos):
            if not allow_multiline:
                raise self._error("multiline literal string not allowed here")
            self.pos += 3
            if self.pos < self.n and self.text[self.pos] == "\n":
                self.pos += 1
            buf: list[str] = []
            while self.pos < self.n:
                if self.text.startswith("'''", self.pos):
                    qcount = 0
                    while self.pos + qcount < self.n and self.text[self.pos + qcount] == "'":
                        qcount += 1
                    if qcount > 5:
                        raise self._error("too many quotes at end of multiline literal string")
                    self.pos += qcount
                    if qcount > 3:
                        buf.append("'" * (qcount - 3))
                    return "".join(buf)
                ch = self.text[self.pos]
                if ch == "\r":
                    raise self._error("bare CR inside string")
                buf.append(ch)
                self.pos += 1
            raise self._error("unterminated multiline literal string")

        self.pos += 1  # opening "'"
        buf = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch == "'":
                self.pos += 1
                return "".join(buf)
            if ch in ("\n", "\r"):
                raise self._error("unterminated literal string")
            buf.append(ch)
            self.pos += 1
        raise self._error("unterminated literal string")

    def _parse_key_segment(self) -> str:
        self._skip_ws()
        if self.pos >= self.n:
            raise self._error("expected key")
        ch = self.text[self.pos]
        if ch == '"':
            return self._parse_basic_string(allow_multiline=False)
        if ch == "'":
            return self._parse_literal_string(allow_multiline=False)
        m = _BARE_KEY_RE.match(self.text, self.pos)
        if not m:
            raise self._error(f"invalid key character {ch!r}")
        self.pos = m.end()
        return m.group(0)

    def _parse_key(self) -> list[str]:
        parts = [self._parse_key_segment()]
        while True:
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == ".":
                self.pos += 1
                parts.append(self._parse_key_segment())
            else:
                break
        return parts

    def _parse_scalar_token(self) -> Any:
        start = self.pos
        while self.pos < self.n and self.text[self.pos] not in (" ", "\t", "\n", "\r", ",", "]", "}", "#"):
            self.pos += 1
        tok = self.text[start:self.pos]
        if not tok:
            raise self._error("expected value")
        if tok == "true":
            return True
        if tok == "false":
            return False
        if tok in ("inf", "+inf"):
            return float("inf")
        if tok == "-inf":
            return float("-inf")
        if tok in ("nan", "+nan", "-nan"):
            return float("nan")
        if _HEX_INT_RE.match(tok):
            return int(tok, 16)
        if _OCT_INT_RE.match(tok):
            return int(tok, 8)
        if _BIN_INT_RE.match(tok):
            return int(tok, 2)
        if _DEC_INT_RE.match(tok):
            return int(tok.replace("_", ""))
        if _FLOAT_RE.match(tok):
            return float(tok.replace("_", ""))
        # Support unquoted RFC 3339 date/time/datetime (including space separator)
        if _DATE_RE.match(tok):
            # Check for `YYYY-MM-DD HH:MM:SS`
            save_pos = self.pos
            if self.pos < self.n and self.text[self.pos] == " ":
                p2 = self.pos + 1
                while p2 < self.n and self.text[p2] not in (" ", "\t", "\n", "\r", ",", "]", "}", "#"):
                    p2 += 1
                cand = tok + " " + self.text[self.pos + 1 : p2]
                if _DATETIME_RE.match(cand):
                    self.pos = p2
                    iso = cand[:-1] + "+00:00" if cand.endswith(("Z", "z")) else cand
                    return dt.datetime.fromisoformat(iso)
            self.pos = save_pos
            return dt.date.fromisoformat(tok)
        if _TIME_RE.match(tok):
            return dt.time.fromisoformat(tok)
        if _DATETIME_RE.match(tok):
            iso = tok[:-1] + "+00:00" if tok.endswith(("Z", "z")) else tok
            return dt.datetime.fromisoformat(iso)
        raise self._error(f"invalid TOML value {tok!r}")

    def _parse_array(self) -> list[Any]:
        self.pos += 1  # '['
        items: list[Any] = []
        while True:
            self._skip_ws_nl_and_comments()
            if self.pos >= self.n:
                raise self._error("unterminated array")
            if self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self._parse_value())
            self._skip_ws_nl_and_comments()
            if self.pos >= self.n:
                raise self._error("unterminated array")
            ch = self.text[self.pos]
            if ch == ",":
                self.pos += 1
                continue
            if ch == "]":
                self.pos += 1
                return items
            raise self._error(f"expected ',' or ']' in array, got {ch!r}")

    def _assign_dotted(self, target: dict[str, Any], key_parts: list[str], value: Any) -> None:
        cur = target
        for seg in key_parts[:-1]:
            if seg not in cur:
                sub: dict[str, Any] = {}
                cur[seg] = sub
                self.dotted_tables.add(id(sub))
                cur = sub
            else:
                existing = cur[seg]
                if not isinstance(existing, dict):
                    raise self._error(f"cannot traverse non-table key {seg!r}")
                if id(existing) in self.explicit_tables or id(existing) in self.frozen_inline_tables:
                    raise self._error(f"cannot reopen table {seg!r} via dotted key")
                cur = existing
        leaf = key_parts[-1]
        if leaf in cur:
            raise self._error(f"duplicate key {'.'.join(key_parts)!r}")
        cur[leaf] = value

    def _parse_inline_table(self) -> dict[str, Any]:
        self.pos += 1  # '{'
        tbl: dict[str, Any] = {}
        self.frozen_inline_tables.add(id(tbl))
        self._skip_ws()
        if self.pos < self.n and self.text[self.pos] == "}":
            self.pos += 1
            return tbl
        while True:
            self._skip_ws()
            if self.pos >= self.n or self.text[self.pos] in ("\n", "\r"):
                raise self._error("unterminated inline table")
            key_parts = self._parse_key()
            self._skip_ws()
            if self.pos >= self.n or self.text[self.pos] != "=":
                raise self._error("expected '=' in inline table")
            self.pos += 1
            self._skip_ws()
            val = self._parse_value()
            self._assign_dotted(tbl, key_parts, val)
            self._skip_ws()
            if self.pos >= self.n:
                raise self._error("unterminated inline table")
            ch = self.text[self.pos]
            if ch == ",":
                self.pos += 1
                self._skip_ws()
                if self.pos < self.n and self.text[self.pos] == "}":
                    raise self._error("trailing comma not allowed in inline table")
                continue
            if ch == "}":
                self.pos += 1
                return tbl
            raise self._error(f"expected ',' or '}}' in inline table, got {ch!r}")

    def _parse_value(self) -> Any:
        self._skip_ws()
        if self.pos >= self.n:
            raise self._error("expected value")
        ch = self.text[self.pos]
        if ch == '"':
            return self._parse_basic_string(allow_multiline=True)
        if ch == "'":
            return self._parse_literal_string(allow_multiline=True)
        if ch == "[":
            return self._parse_array()
        if ch == "{":
            return self._parse_inline_table()
        return self._parse_scalar_token()

    def _open_table_path(self, parts: list[str], *, is_array: bool) -> dict[str, Any]:
        cur = self.root
        for seg in parts[:-1]:
            if seg not in cur:
                sub: dict[str, Any] = {}
                cur[seg] = sub
                cur = sub
            else:
                existing = cur[seg]
                if isinstance(existing, list) and id(existing) in self.aot_lists:
                    cur = existing[-1]
                elif isinstance(existing, dict):
                    if id(existing) in self.frozen_inline_tables:
                        raise self._error(f"cannot extend inline table {seg!r}")
                    cur = existing
                else:
                    raise self._error(f"cannot index into non-table key {seg!r}")
        leaf = parts[-1]
        if is_array:
            if leaf in cur:
                arr = cur[leaf]
                if not isinstance(arr, list) or id(arr) not in self.aot_lists:
                    raise self._error(f"cannot redefine {'.'.join(parts)!r} as array of tables")
            else:
                arr = []
                cur[leaf] = arr
                self.aot_lists.add(id(arr))
            elem: dict[str, Any] = {}
            arr.append(elem)
            self.explicit_tables.add(id(elem))
            return elem

        if leaf in cur:
            existing = cur[leaf]
            if not isinstance(existing, dict):
                raise self._error(f"cannot redefine non-table key {'.'.join(parts)!r} as table")
            if (
                id(existing) in self.explicit_tables
                or id(existing) in self.dotted_tables
                or id(existing) in self.frozen_inline_tables
            ):
                raise self._error(f"cannot redefine table {'.'.join(parts)!r}")
            self.explicit_tables.add(id(existing))
            return existing

        tbl: dict[str, Any] = {}
        cur[leaf] = tbl
        self.explicit_tables.add(id(tbl))
        return tbl

    def parse(self) -> dict[str, Any]:
        while self.pos < self.n:
            self._skip_ws_nl_and_comments()
            if self.pos >= self.n:
                break
            ch = self.text[self.pos]
            if ch == "[":
                if self.text.startswith("[[", self.pos):
                    self.pos += 2
                    parts = self._parse_key()
                    self._skip_ws()
                    if not self.text.startswith("]]", self.pos):
                        raise self._error("expected ']]' closing array-of-tables header")
                    self.pos += 2
                    self._expect_line_end()
                    self.current = self._open_table_path(parts, is_array=True)
                else:
                    self.pos += 1
                    parts = self._parse_key()
                    self._skip_ws()
                    if self.pos >= self.n or self.text[self.pos] != "]":
                        raise self._error("expected ']' closing table header")
                    self.pos += 1
                    self._expect_line_end()
                    self.current = self._open_table_path(parts, is_array=False)
                continue

            key_parts = self._parse_key()
            self._skip_ws()
            if self.pos >= self.n or self.text[self.pos] != "=":
                raise self._error("expected '=' after key")
            self.pos += 1
            val = self._parse_value()
            self._expect_line_end()
            self._assign_dotted(self.current, key_parts, val)
        return self.root


def parse_toml_fallback(text: str) -> dict[str, Any]:
    """Parse TOML using pure-stdlib recursive-descent parser (Python 3.9/3.10 fallback)."""
    return _TomlParser(text).parse()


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
