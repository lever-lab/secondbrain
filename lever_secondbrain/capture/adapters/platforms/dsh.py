"""DSH native session logs: session[.vN].jsonl (optionally .zstd).

First row is the header {type: session, id, createdAt, ...}. Message events:
  {type: user/message, time, data: {id, role: user, content: [{type: text, text}], source}}
  {type: assistant/message, time, data: {message: {id, role: assistant, content: [...]}}}
"""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.noise import is_injected_user_noise

from .common import (
    ParseResult,
    iter_files,
    join_text,
    make_entry,
    read_jsonl_from_offset,
    read_jsonl_text,
    split_jsonl_lines,
    to_local,
)


def _common_zstd_candidates() -> list[Path]:
    """Return common cross-platform installation paths for the optional ``zstd`` CLI."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        userprofile = os.environ.get("USERPROFILE")
        programdata = os.environ.get("ProgramData")
        programfiles = os.environ.get("ProgramFiles")
        localappdata = os.environ.get("LOCALAPPDATA")
        if userprofile:
            candidates.append(Path(userprofile) / "scoop" / "shims" / "zstd.exe")
        if programdata:
            candidates.append(Path(programdata) / "chocolatey" / "bin" / "zstd.exe")
        if programfiles:
            candidates.append(Path(programfiles) / "zstd" / "zstd.exe")
            candidates.append(Path(programfiles) / "Zstandard" / "zstd.exe")
        if localappdata:
            candidates.append(Path(localappdata) / "Microsoft" / "WinGet" / "Links" / "zstd.exe")
    else:
        candidates.extend([
            Path("/opt/homebrew/bin/zstd"),
            Path("/usr/local/bin/zstd"),
            Path("/usr/bin/zstd"),
        ])
    return candidates


def _find_zstd_binary() -> str | None:
    exe = shutil.which("zstd")
    if exe:
        return exe
    for cand in _common_zstd_candidates():
        if cand.is_file():
            return str(cand)
    return None


def _zstd_install_hint() -> str:
    if sys.platform == "win32":
        return (
            "install zstd via `winget install Facebook.Zstandard` or `scoop install zstd` "
            "(or `choco install zstandard`), or upgrade to Python 3.14+ / `pip install zstandard`"
        )
    if sys.platform == "darwin":
        return "install zstd via `brew install zstd`, or upgrade to Python 3.14+ / `pip install zstandard`"
    return (
        "install zstd via your package manager (e.g. `apt install zstd`), "
        "or upgrade to Python 3.14+ / `pip install zstandard`"
    )


def _decompress_zstd_file(file: Path) -> tuple[str | None, str | None]:
    """Decompress a ``.zstd`` file using a zero-hard-dependency fallback chain.

    Priority:
      1. Python 3.14+ stdlib ``compression.zstd``
      2. Optional installed ``zstandard`` package
      3. ``zstd`` CLI via PATH or common OS installation locations
    """
    try:
        raw = file.read_bytes()
    except OSError as exc:
        return None, f"{file.name}: cannot read ({exc})"

    # 1. Python 3.14+ standard library compression.zstd
    try:
        stdlib_zstd = importlib.import_module("compression.zstd")
    except ModuleNotFoundError:
        stdlib_zstd = None
    if stdlib_zstd is not None and hasattr(stdlib_zstd, "decompress"):
        try:
            data = stdlib_zstd.decompress(raw)
            return data.decode("utf-8", errors="replace"), None
        except Exception as exc:  # noqa: BLE001
            return None, f"{file.name}: zstd decompression failed via compression.zstd ({exc})"

    # 2. Optional installed zstandard module
    try:
        zstd_mod = importlib.import_module("zstandard")
    except ModuleNotFoundError:
        zstd_mod = None
    if zstd_mod is not None and hasattr(zstd_mod, "ZstdDecompressor"):
        try:
            dctx = zstd_mod.ZstdDecompressor()
            try:
                data = dctx.decompress(raw)
            except Exception:  # noqa: BLE001
                with dctx.stream_reader(io.BytesIO(raw)) as reader:
                    data = reader.read()
            return data.decode("utf-8", errors="replace"), None
        except Exception as exc:  # noqa: BLE001
            return None, f"{file.name}: zstd decompression failed via zstandard ({exc})"

    # 3. System zstd binary (PATH or common install directories)
    exe = _find_zstd_binary()
    if exe:
        proc = subprocess.run([exe, "-dc", str(file)], capture_output=True, check=False)
        if proc.returncode != 0:
            stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            suffix = f" ({stderr_msg})" if stderr_msg else ""
            return None, f"{file.name}: zstd decompression failed{suffix}"
        return proc.stdout.decode("utf-8", errors="replace"), None

    return None, f"{file.name}: zstd-compressed DSH log skipped ({_zstd_install_hint()})"


def _read_rows(file: Path, errors: list[str]) -> list[tuple[int, dict[str, Any]]]:
    if file.name.endswith(".zstd"):
        text, err = _decompress_zstd_file(file)
        if err is not None or text is None:
            errors.append(err or f"{file.name}: zstd decompression failed")
            return []
    else:
        try:
            text = read_jsonl_text(file)
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{file.name}: cannot read ({exc})")
            return []
    rows = []
    for lineno, line in enumerate(split_jsonl_lines(text), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"{file.name}:{lineno}: invalid JSON ({exc.msg})")
            continue
        if isinstance(obj, dict):
            rows.append((lineno, obj))
    return rows


class DshAdapter:
    name = "dsh"
    description = "DSH native session logs (session*.jsonl, optional .zstd)"
    default_source = "dsh"
    suffixes = (".jsonl", ".jsonl.zstd")

    def parse_file_incremental(
        self,
        file: Path,
        *,
        start_offset: int = 0,
        prev_meta: dict[str, Any] | None = None,
        source: str | None = None,
        machine_id: str | None = None,
    ) -> tuple[ParseResult, int, dict[str, Any]]:
        result = ParseResult()
        src = source or self.default_source
        result.files_scanned += 1
        meta = dict(prev_meta or {})
        if file.name.endswith(".zstd"):
            rows = _read_rows(file, result.errors)
            next_offset = 0
            next_lineno = len(rows) + 1
            start_offset = 0
        else:
            start_lineno = int(meta.get("lineno", 1)) if start_offset > 0 else 1
            rows, next_offset, next_lineno = read_jsonl_from_offset(
                file, result.errors, start_offset=start_offset, start_lineno=start_lineno
            )
        if not rows:
            return result, next_offset, {"session": meta.get("session") or file.parent.name, "lineno": next_lineno}

        if start_offset == 0:
            head = rows[0][1]
            session = str(head.get("id")) if head.get("type") == "session" and head.get("id") else file.parent.name
            events = rows[1:] if head.get("type") == "session" else rows
        else:
            session = str(meta.get("session") or file.parent.name)
            events = rows

        seen: set[str] = set()
        filtered_noise = 0
        for lineno, ev in events:
            typ = ev.get("type")
            if typ not in ("user/message", "assistant/message"):
                continue
            data = ev.get("data")
            if not isinstance(data, dict):
                result.errors.append(f"{file.name}:{lineno}: message event without data")
                continue
            user = typ == "user/message"
            if user:
                src_meta = data.get("source")
                if isinstance(src_meta, dict):
                    raw_kind = src_meta.get("kind")
                    if isinstance(raw_kind, str) and raw_kind.strip():
                        if raw_kind.strip().lower() != "user":
                            filtered_noise += 1
                            continue
            msg = data if user else data.get("message")
            if not isinstance(msg, dict):
                result.errors.append(f"{file.name}:{lineno}: assistant event without message")
                continue
            content = join_text(msg.get("content"))
            if not content.strip():
                continue
            if user and is_injected_user_noise(content):
                filtered_noise += 1
                continue
            ts = to_local(ev.get("time"))
            if ts is None:
                result.errors.append(f"{file.name}:{lineno}: missing or invalid time")
                continue
            native = msg.get("id") or (f"seq-{ev['seq']}" if "seq" in ev else None)
            entry = make_entry(platform="dsh", source=src, session=session, native_id=native,
                               role="user" if user else "assistant", timestamp=ts, content=content,
                               machine_id=machine_id)
            if entry.entry_id in seen:
                continue
            seen.add(entry.entry_id or "")
            result.entries.append(entry)
        setattr(result, "filtered_noise", filtered_noise)
        return result, next_offset, {"session": session, "lineno": next_lineno}

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        total_filtered = 0
        for file in iter_files(path, self.suffixes):
            sub, _, _ = self.parse_file_incremental(file, start_offset=0, source=source, machine_id=machine_id)
            result.files_scanned += sub.files_scanned
            result.ignored_files += sub.ignored_files
            total_filtered += int(getattr(sub, "filtered_noise", 0) or 0)
            result.entries.extend(sub.entries)
            result.errors.extend(sub.errors)
        setattr(result, "filtered_noise", total_filtered)
        return result
