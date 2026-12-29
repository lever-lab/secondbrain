"""Claude Code local session logs: ~/.claude/projects/<slug>/<session>.jsonl.

Rows are JSON objects such as:
  {type: "user"|"assistant"|"summary"|"system"|"file-history-snapshot",
   sessionId, uuid, parentUuid, timestamp, isSidechain?, isMeta?,
   message: {role: "user"|"assistant", content: str | [{type: "text"|"tool_use"|"tool_result"|"thinking", ...}]}}
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.noise import is_injected_user_noise

from .common import ParseResult, iter_files, make_entry, read_jsonl_from_offset, to_local

_CLAUDE_MACHINE_TAG_RE = re.compile(
    r"<(?P<tag>"
    r"system-reminder|"
    r"command-name|"
    r"command-message|"
    r"command-args|"
    r"local-command-stdout|"
    r"local-command-stderr|"
    r"local-command-caveat"
    r")(?:\s[^>]*)?>.*?</(?P=tag)>",
    re.DOTALL | re.IGNORECASE,
)


def _is_claude_machine_envelope(text: str) -> bool:
    """Return True only when ``text`` consists solely of Claude Code machine XML blocks."""
    stripped = text.lstrip("\ufeff").strip()
    if not stripped or not stripped.startswith("<"):
        return False
    if not _CLAUDE_MACHINE_TAG_RE.search(stripped):
        return False
    return _CLAUDE_MACHINE_TAG_RE.sub("", stripped).strip() == ""


def _extract_text_parts(content: Any) -> list[str]:
    """Extract only plain text parts, ignoring tool_use / tool_result / thinking blocks."""
    if isinstance(content, str):
        return [content] if content.strip() else []
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block.strip():
                parts.append(block)
        elif isinstance(block, dict):
            btype = block.get("type")
            if btype == "text" or ("type" not in block and "text" in block):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
    return parts


def _extract_user_content(content: Any) -> tuple[str, bool]:
    """Return ``(cleaned_text, was_filtered_as_noise)`` for a user row."""
    parts = _extract_text_parts(content)
    if not parts:
        return "", False
    kept: list[str] = []
    dropped_any = False
    for part in parts:
        if _is_claude_machine_envelope(part) or is_injected_user_noise(part):
            dropped_any = True
            continue
        kept.append(part)
    if not kept:
        return "", dropped_any
    joined = "\n".join(kept)
    if _is_claude_machine_envelope(joined) or is_injected_user_noise(joined):
        return "", True
    return joined, False


def _extract_assistant_content(content: Any) -> str:
    parts = _extract_text_parts(content)
    return "\n".join(parts)


class ClaudeCodeAdapter:
    name = "claude_code"
    description = "Claude Code local session logs (~/.claude/projects/<slug>/*.jsonl)"
    default_source = "claude-code"
    source_kind = "stream"
    suffixes = (".jsonl",)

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
        meta = dict(prev_meta or {})
        if file.name.endswith(".ledger.jsonl"):
            result.ignored_files += 1
            return result, start_offset, meta

        result.files_scanned += 1
        start_lineno = int(meta.get("lineno", 1)) if start_offset > 0 else 1
        rows, next_offset, next_lineno = read_jsonl_from_offset(
            file, result.errors, start_offset=start_offset, start_lineno=start_lineno
        )
        session = str(meta.get("session") or file.stem)
        seen: set[str] = set()
        filtered_noise = 0

        for lineno, row in rows:
            if row.get("sessionId"):
                session = str(row["sessionId"])
            row_type = row.get("type")
            if row_type not in ("user", "assistant"):
                continue
            if (
                row.get("isSidechain") is True
                or row.get("isMeta") is True
                or row.get("isCompactSummary") is True
                or row.get("isSummary") is True
            ):
                filtered_noise += 1
                continue
            msg = row.get("message")
            if not isinstance(msg, dict):
                continue

            if row_type == "user":
                content, was_noise = _extract_user_content(msg.get("content"))
                if was_noise:
                    filtered_noise += 1
                    continue
            else:
                content = _extract_assistant_content(msg.get("content"))

            if not content.strip():
                continue

            ts = to_local(row.get("timestamp"))
            if ts is None:
                result.errors.append(f"{file.name}:{lineno}: missing or invalid timestamp")
                continue

            row_session = str(row.get("sessionId") or session)
            native_id = row.get("uuid") or msg.get("id")
            entry = make_entry(
                platform="claude_code",
                source=src,
                session=row_session,
                native_id=str(native_id) if native_id else None,
                role=row_type,
                timestamp=ts,
                content=content,
                machine_id=machine_id,
            )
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
            if file.name.endswith(".ledger.jsonl"):
                result.ignored_files += 1
                continue
            sub, _, _ = self.parse_file_incremental(file, start_offset=0, source=source, machine_id=machine_id)
            result.files_scanned += sub.files_scanned
            result.ignored_files += sub.ignored_files
            total_filtered += int(getattr(sub, "filtered_noise", 0) or 0)
            result.entries.extend(sub.entries)
            result.errors.extend(sub.errors)
        setattr(result, "filtered_noise", total_filtered)
        return result
