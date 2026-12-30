"""WorkBuddy local session logs: ~/.workbuddy/projects/<slug>/<session-uuid>.jsonl.

Real-world WorkBuddy 5.13.2 protocol:
  * Message rows: ``{type: "message", id, sessionId, timestamp(ms), role: "user"|"assistant",
    content: str | [parts], status?, providerData?: {...}}``.
  * Other row types (ai-title, function_call, reasoning, file-history-snapshot) and
    ``*.ledger.jsonl`` files are ignored.
  * Context-compaction summaries (``providerData.isSummary`` / ``isCompacted`` /
    ``isCompactInternal`` or ``<cb_summary>...</cb_summary>``-only content) and
    automated/scheduled triggers (``providerData.__codebuddyInitiator`` in automated
    actors or ``providerData.__codebuddyInteractionType`` in scheduled/background
    types) are skipped together with every ``assistant`` row sharing the same
    ``providerData.conversationRequestId``.
  * Real human ``user`` turns strip pure ``<system-reminder>...</system-reminder>``
    and ``<cb_summary>...</cb_summary>`` content parts and unwrap outer
    ``<user_query>...</user_query>`` envelopes while remaining backward-compatible
    with plain unwrapped strings or ``input_text`` arrays.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import ParseResult, iter_files, join_text, make_entry, read_jsonl, to_local

_AUTOMATED_INITIATORS = frozenset({
    "agent",
    "system",
    "scheduler",
    "cron",
    "automation",
    "subagent",
    "background",
})

_AUTOMATED_INTERACTION_TYPES = frozenset({
    "schedule",
    "cron",
    "heartbeat",
    "subagent",
    "automation",
    "background",
})

_SYSTEM_REMINDER_BLOCK_RE = re.compile(
    r"<system-reminder\b[^>]*>(?:(?!</system-reminder>).)*</system-reminder>",
    re.DOTALL | re.IGNORECASE,
)
_CB_SUMMARY_BLOCK_RE = re.compile(
    r"<cb_summary\b[^>]*>(?:(?!</cb_summary>).)*</cb_summary>",
    re.DOTALL | re.IGNORECASE,
)
_USER_QUERY_OPEN_RE = re.compile(r"^\s*<user_query(?:\s[^>]*)?>", re.IGNORECASE)
_USER_QUERY_CLOSE_RE = re.compile(r"</user_query>\s*$", re.IGNORECASE)
_USER_QUERY_MULTI_RE = re.compile(r"</user_query>.*?<user_query(?:\s[^>]*)?>", re.DOTALL | re.IGNORECASE)


def _provider_data(obj: dict[str, Any]) -> dict[str, Any]:
    raw = obj.get("providerData")
    return raw if isinstance(raw, dict) else {}


def _request_id(obj: dict[str, Any]) -> str | None:
    raw = _provider_data(obj).get("conversationRequestId")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _is_only_tag_blocks(text: str, block_re: re.Pattern[str]) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if not block_re.search(stripped):
        return False
    return block_re.sub("", stripped).strip() == ""


def _unwrap_user_query(text: str) -> str:
    open_m = _USER_QUERY_OPEN_RE.match(text)
    if not open_m:
        return text
    close_m = _USER_QUERY_CLOSE_RE.search(text)
    if not close_m or close_m.start() < open_m.end():
        return text
    inner = text[open_m.end() : close_m.start()]
    if _USER_QUERY_MULTI_RE.search(inner):
        return text
    if inner.startswith("\r\n"):
        inner = inner[2:]
    elif inner.startswith("\n"):
        inner = inner[1:]
    if inner.endswith("\r\n"):
        inner = inner[:-2]
    elif inner.endswith("\n"):
        inner = inner[:-1]
    return inner


def _iter_user_text_parts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, dict):
        inner = content.get("parts", content.get("text", ""))
        if isinstance(inner, str):
            return [inner]
        content = inner
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict):
            ptype = part.get("type")
            if ptype in ("text", "input_text") or ("type" not in part and "text" in part):
                value = part.get("text")
                if isinstance(value, str):
                    parts.append(value)
    return parts


def _is_cb_summary_only_content(content: Any) -> bool:
    parts = [p for p in _iter_user_text_parts(content) if p.strip()]
    if not parts:
        return False
    has_summary = False
    for part in parts:
        if _is_only_tag_blocks(part, _CB_SUMMARY_BLOCK_RE):
            has_summary = True
        elif _is_only_tag_blocks(part, _SYSTEM_REMINDER_BLOCK_RE):
            continue
        else:
            return False
    return has_summary


def _is_ignored_user_row(obj: dict[str, Any]) -> bool:
    pdata = _provider_data(obj)
    if (
        bool(pdata.get("isSummary"))
        or bool(pdata.get("isCompacted"))
        or bool(pdata.get("isCompactInternal"))
    ):
        return True
    initiator = str(pdata.get("__codebuddyInitiator") or "").strip().lower()
    if initiator in _AUTOMATED_INITIATORS:
        return True
    interaction = str(pdata.get("__codebuddyInteractionType") or "").strip().lower()
    if interaction in _AUTOMATED_INTERACTION_TYPES:
        return True
    if _is_cb_summary_only_content(obj.get("content")):
        return True
    return False


def _extract_user_content(content: Any) -> str:
    parts = _iter_user_text_parts(content)
    kept: list[str] = []
    for part in parts:
        if _is_only_tag_blocks(part, _SYSTEM_REMINDER_BLOCK_RE):
            continue
        if _is_only_tag_blocks(part, _CB_SUMMARY_BLOCK_RE):
            continue
        unwrapped = _unwrap_user_query(part)
        if unwrapped.strip():
            kept.append(unwrapped)
    return "\n".join(kept)


class WorkBuddyAdapter:
    name = "workbuddy"
    description = "WorkBuddy local session logs (~/.workbuddy/projects/<slug>/<uuid>.jsonl)"
    default_source = "workbuddy"
    suffixes = (".jsonl",)

    def parse_path(self, path: Path, *, source: str | None = None, machine_id: str | None = None) -> ParseResult:
        result = ParseResult()
        src = source or self.default_source
        for file in iter_files(path, self.suffixes):
            if file.name.endswith(".ledger.jsonl"):
                continue
            result.files_scanned += 1
            rows = read_jsonl(file, result.errors)

            ignored_request_ids: set[str] = set()
            for _, obj in rows:
                if obj.get("type") != "message" or obj.get("role") != "user":
                    continue
                if _is_ignored_user_row(obj):
                    req_id = _request_id(obj)
                    if req_id:
                        ignored_request_ids.add(req_id)

            seen: set[str] = set()
            for lineno, obj in rows:
                if obj.get("type") != "message" or obj.get("role") not in ("user", "assistant"):
                    continue
                role = obj["role"]
                if role == "user":
                    if _is_ignored_user_row(obj):
                        result.filtered_noise += 1
                        continue
                    raw_content = obj.get("content")
                    raw_parts = list(_iter_user_text_parts(raw_content))
                    content = _extract_user_content(raw_content)
                    if not content.strip():
                        if any(part.strip() for part in raw_parts):
                            result.filtered_noise += 1
                        continue
                else:
                    if obj.get("status") not in (None, "completed"):
                        continue
                    req_id = _request_id(obj)
                    if req_id and req_id in ignored_request_ids:
                        result.filtered_noise += 1
                        continue
                    content = join_text(obj.get("content"), ("text", "output_text"))
                    if not content.strip():
                        continue
                ts = to_local(obj.get("timestamp"))
                if ts is None:
                    result.errors.append(f"{file.name}:{lineno}: missing or invalid timestamp")
                    continue
                session = str(obj.get("sessionId") or file.stem)
                entry = make_entry(
                    platform="workbuddy",
                    source=src,
                    session=session,
                    native_id=obj.get("id"),
                    role=role,
                    timestamp=ts,
                    content=content,
                    machine_id=machine_id,
                )
                if entry.entry_id in seen:
                    continue
                seen.add(entry.entry_id or "")
                result.entries.append(entry)
        return result
