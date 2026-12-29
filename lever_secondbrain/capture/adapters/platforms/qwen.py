"""Qwen Code local session logs: <sessionId>.jsonl.

Rows: {sessionId, uuid, parentUuid, timestamp, type: system|user|assistant|tool_result,
       message: {role: user|model, parts: [{text}]}}.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lever_secondbrain.capture.noise import is_injected_user_noise

from .common import ParseResult, iter_files, join_text, make_entry, read_jsonl_from_offset, to_local


def _extract_parts_list(msg: dict[str, Any]) -> list[str]:
    raw = msg.get("parts") if "parts" in msg else msg.get("content")
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item)
            elif isinstance(item, dict):
                if item.get("thought") is True:
                    continue
                if item.get("type") in ("text", "input_text", "output_text") or (
                    "type" not in item and "text" in item
                ):
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        parts.append(text)
        return parts
    fallback = join_text(raw)
    return [fallback] if fallback.strip() else []


def _extract_user_content(msg: dict[str, Any]) -> tuple[str, bool]:
    parts = _extract_parts_list(msg)
    if not parts:
        return "", False
    kept: list[str] = []
    dropped_any = False
    for part in parts:
        if is_injected_user_noise(part):
            dropped_any = True
            continue
        kept.append(part)
    if not kept:
        return "", dropped_any
    joined = "\n".join(kept)
    if is_injected_user_noise(joined):
        return "", True
    return joined, False


class QwenAdapter:
    name = "qwen"
    description = "Qwen Code local session logs (<sessionId>.jsonl, message.parts)"
    default_source = "qwen"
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

        for lineno, r in rows:
            if r.get("sessionId"):
                session = str(r["sessionId"])
            row_type = r.get("type")
            if row_type not in ("user", "assistant"):
                continue
            if r.get("isSidechain") is True or r.get("isMeta") is True:
                filtered_noise += 1
                continue
            msg = r.get("message")
            if not isinstance(msg, dict):
                continue  # usage-only assistant record

            if row_type == "user":
                content, was_noise = _extract_user_content(msg)
                if was_noise:
                    filtered_noise += 1
                    continue
            else:
                content = "\n".join(_extract_parts_list(msg))

            if not content.strip():
                continue

            ts = to_local(r.get("timestamp"))
            if ts is None:
                result.errors.append(f"{file.name}:{lineno}: missing or invalid timestamp")
                continue

            row_session = str(r.get("sessionId") or session)
            entry = make_entry(
                platform="qwen",
                source=src,
                session=row_session,
                native_id=r.get("uuid"),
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
