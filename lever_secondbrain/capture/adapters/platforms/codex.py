"""Codex CLI rollout JSONL sessions (sessions/YYYY/MM/DD/rollout-<ts>-<id>.jsonl).

Rows: {timestamp, type, payload}. session_meta.payload.id is the session id.
Messages are response_item rows with payload {type: message, role: user|assistant, content: [{type, text}]}.
Assistant messages with payload.phase == "commentary" are stored as role "record";
final_answer or messages without a phase stay "assistant".
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from lever_secondbrain.capture.noise import is_injected_user_noise

from .common import ParseResult, iter_files, join_text, make_entry, read_jsonl_from_offset, to_local

FILE_ID = re.compile(r"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\.jsonl$")


class CodexAdapter:
    name = "codex"
    description = "Codex CLI rollout JSONL sessions (response_item messages)"
    default_source = "codex"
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
        result.files_scanned += 1
        meta = dict(prev_meta or {})
        start_lineno = int(meta.get("lineno", 1)) if start_offset > 0 else 1
        rows, next_offset, next_lineno = read_jsonl_from_offset(
            file, result.errors, start_offset=start_offset, start_lineno=start_lineno
        )
        m = FILE_ID.search(file.name)
        session = str(meta.get("session")) if (start_offset > 0 and meta.get("session")) else (m.group(1) if m else file.stem)
        for _, row in rows:
            if row.get("type") == "session_meta" and isinstance(row.get("payload"), dict):
                sid = row["payload"].get("id") or row["payload"].get("session_id")
                if sid:
                    session = str(sid)
                break
        seen: set[str] = set()
        filtered_noise = 0
        for lineno, row in rows:
            payload = row.get("payload")
            if row.get("type") != "response_item" or not isinstance(payload, dict):
                continue
            if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
                continue
            role = payload["role"]
            if role == "assistant" and payload.get("phase") == "commentary":
                role = "record"
            content = join_text(payload.get("content"))
            if not content.strip():
                continue
            if role == "user" and is_injected_user_noise(content):
                filtered_noise += 1
                continue
            ts = to_local(row.get("timestamp"))
            if ts is None:
                result.errors.append(f"{file.name}:{lineno}: missing or invalid timestamp")
                continue
            native = payload.get("id")
            entry = make_entry(platform="codex", source=src, session=session, native_id=native, role=role,
                               timestamp=ts, content=content, machine_id=machine_id)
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
