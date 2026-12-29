"""Gemini CLI / local session JSON & JSONL.

v1 has no Gemini parser, so this follows the public Gemini CLI chat recording shape:
  chats/session-<ts>-<id>.json = {sessionId, messages: [{id, timestamp, type: user|gemini, content}]}
plus generic Gemini JSONL rows and {role: user|model, parts: [{text}]} exports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import ParseResult, iter_files, join_text, make_entry, read_jsonl, to_local

ROLE_MAP = {"user": "user", "gemini": "assistant", "model": "assistant", "assistant": "assistant"}


def _messages(doc: Any) -> tuple[list[Any], str | None] | None:
    if isinstance(doc, dict):
        for key in ("messages", "history", "turns"):
            if isinstance(doc.get(key), list):
                return doc[key], doc.get("sessionId") or doc.get("session_id")
        return None
    if isinstance(doc, list):
        return doc, None
    return None


class GeminiAdapter:
    name = "gemini"
    description = "Gemini CLI chat sessions (session-*.json) and generic Gemini JSON/JSONL exports"
    default_source = "gemini"
    suffixes = (".json", ".jsonl")

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        src = source or self.default_source
        for file in iter_files(path, self.suffixes):
            result.files_scanned += 1
            groups: list[tuple[str, list[Any], str]] = []
            if file.suffix == ".jsonl":
                rows = read_jsonl(file, result.errors)
                loose: list[Any] = []
                for lineno, obj in rows:
                    found = _messages(obj)
                    if found and ("messages" in obj or "history" in obj or "turns" in obj):
                        groups.append((f"{file.name}:{lineno}", found[0], str(found[1] or file.stem)))
                    else:
                        loose.append(obj)
                if loose:
                    groups.append((file.name, loose, str(loose[0].get("sessionId") or loose[0].get("session_id") or file.stem)))
            else:
                try:
                    doc = json.loads(file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    result.errors.append(f"{file.name}: invalid JSON ({exc})")
                    continue
                found = _messages(doc)
                if found is None:
                    result.errors.append(f"{file.name}: no messages/history list found")
                    continue
                groups.append((file.name, found[0], str(found[1] or file.stem)))
            seen: set[str] = set()
            for where, messages, session in groups:
                for i, msg in enumerate(messages):
                    if not isinstance(msg, dict):
                        result.errors.append(f"{where}[{i}]: message is not an object")
                        continue
                    role = ROLE_MAP.get(str(msg.get("type") or msg.get("role") or "").lower())
                    if role is None:
                        continue  # info/error/tool records
                    content = join_text(msg.get("content", msg.get("parts", msg.get("text"))))
                    if not content.strip():
                        continue
                    ts = to_local(msg.get("timestamp", msg.get("time")))
                    if ts is None:
                        result.errors.append(f"{where}[{i}]: missing or invalid timestamp")
                        continue
                    sid = str(msg.get("sessionId") or msg.get("session_id") or session)
                    entry = make_entry(platform="gemini", source=src, session=sid, native_id=msg.get("id"),
                                       role=role, timestamp=ts, content=content, machine_id=machine_id)
                    if entry.entry_id in seen:
                        continue
                    seen.add(entry.entry_id or "")
                    result.entries.append(entry)
        return result
