"""Grok Bot dialogue archive JSON / JSONL.

Archive input (dialogue-sync format): {session_id, session_title, turns: [{timestamp, speaker, turn_id, text, ...}]}
or a bare list of turns. Also accepts JSONL rows {timestamp, role, content, session_id|thread, id, bot|source}.
speaker "本人"/user -> user; any other speaker label -> assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import ParseResult, iter_files, join_text, make_entry, read_jsonl, to_local

USER_SPEAKERS = {"本人", "user", "human", "me"}


def _role(turn: dict[str, Any]) -> str | None:
    raw = turn.get("role") or turn.get("speaker")
    if raw is None:
        return "user"
    label = str(raw).strip()
    if label.lower() in USER_SPEAKERS or label in USER_SPEAKERS:
        return "user"
    if label.lower() in ("system", "tool"):
        return None
    return "assistant"


class GrokAdapter:
    name = "grok"
    description = "Grok Bot dialogue archive JSON/JSONL (session_id + turns, or role/content rows)"
    default_source = "grok"
    suffixes = (".json", ".jsonl")

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        for file in iter_files(path, self.suffixes):
            result.files_scanned += 1
            if file.suffix == ".jsonl":
                docs: list[tuple[str, Any]] = [(f"{file.name}:{n}", o) for n, o in read_jsonl(file, result.errors)]
                # JSONL rows may each be a turn, or a session object with turns.
                expanded: list[tuple[str, Any, str | None, str | None]] = []
                for where, obj in docs:
                    if isinstance(obj.get("turns"), list):
                        expanded.extend(self._turns_of(obj, where))
                    else:
                        expanded.append((where, obj, obj.get("session_id") or obj.get("thread"), obj.get("bot") or obj.get("source")))
            else:
                try:
                    data = json.loads(file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    result.errors.append(f"{file.name}: invalid JSON ({exc})")
                    continue
                if isinstance(data, dict):
                    expanded = self._turns_of(data, file.name)
                elif isinstance(data, list):
                    expanded = [(f"{file.name}[{i}]", t, None, None) for i, t in enumerate(data)]
                else:
                    result.errors.append(f"{file.name}: top level must be an object or list")
                    continue
            fallback_session = file.stem
            seen: set[str] = set()
            for where, turn, sid, bot in expanded:
                if not isinstance(turn, dict):
                    result.errors.append(f"{where}: turn is not an object")
                    continue
                content = turn.get("text") if isinstance(turn.get("text"), str) else join_text(
                    turn.get("content", turn.get("message")))
                if not content or not content.strip():
                    continue
                role = _role(turn)
                if role is None:
                    continue
                ts = to_local(turn.get("timestamp", turn.get("time")))
                if ts is None:
                    result.errors.append(f"{where}: missing or invalid timestamp")
                    continue
                session = str(sid or turn.get("session_id") or turn.get("thread") or fallback_session)
                src = source or str(bot or turn.get("bot") or turn.get("source") or self.default_source)
                native = turn.get("turn_id") or turn.get("id")
                entry = make_entry(platform="grok", source=src, session=session, native_id=native, role=role,
                                   timestamp=ts, content=content, machine_id=machine_id)
                if entry.entry_id in seen:
                    continue
                seen.add(entry.entry_id or "")
                result.entries.append(entry)
        return result

    @staticmethod
    def _turns_of(obj: dict[str, Any], where: str) -> list[tuple[str, Any, str | None, str | None]]:
        turns = obj.get("turns", obj.get("messages"))
        if not isinstance(turns, list):
            return []
        sid = obj.get("session_id") or obj.get("thread")
        bot = obj.get("bot") or obj.get("source")
        return [(f"{where}.turns[{i}]", t, sid, bot) for i, t in enumerate(turns)]
