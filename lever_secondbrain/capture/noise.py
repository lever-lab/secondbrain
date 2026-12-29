"""Deterministic classifier for agent-harness injected user-role noise (stdlib only).

Single source of truth shared by capture adapters, the unified capture pipeline,
and downstream readers.

Anti-false-positive rule:
  Never classify a message as injected noise merely because its body mentions
  tags like ``<system-reminder>`` or ``AGENTS.md``. Only messages wrapped
  entirely in known machine-injected XML envelopes or anchored at the start by
  a known system/schedule/subagent injection header are classified as noise.
"""

from __future__ import annotations

import re

_XML_ENVELOPE_SPECS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("xml:system-reminder", re.compile(r"<system-reminder(?:\s[^>]*)?>"), "</system-reminder>"),
    ("xml:skill_content", re.compile(r"<skill_content(?:\s[^>]*)?>"), "</skill_content>"),
    ("xml:environment_context", re.compile(r"<environment_context(?:\s[^>]*)?>"), "</environment_context>"),
    ("xml:INSTRUCTIONS", re.compile(r"<INSTRUCTIONS(?:\s[^>]*)?>"), "</INSTRUCTIONS>"),
    (
        "xml:permissions-instructions",
        re.compile(r"<permissions instructions(?:\s[^>]*)?>"),
        "</permissions instructions>",
    ),
    ("xml:turn_aborted", re.compile(r"<turn_aborted(?:\s[^>]*)?>"), "</turn_aborted>"),
    ("xml:SYSTEM_MESSAGE", re.compile(r"<SYSTEM_MESSAGE(?:\s[^>]*)?>"), "</SYSTEM_MESSAGE>"),
    ("xml:user_instructions", re.compile(r"<user_instructions(?:\s[^>]*)?>"), "</user_instructions>"),
)

_ANCHORED_PREFIX_SPECS: tuple[tuple[str, str], ...] = (
    ("prefix:system-message-wrapper", "The following is a <SYSTEM_MESSAGE>"),
    ("prefix:schedule-reminder-batch", "[SCHEDULE REMINDER BATCH]"),
    ("prefix:subagent-no-tools", "IMPORTANT: Do NOT call any read/search/shell"),
    ("prefix:subagent-isolated", "You are an isolated zero-history"),
    ("prefix:subagent-redteam", "You are an adversarial red-team code reviewer"),
)

_AGENTS_MD_HEADER_RE = re.compile(r"^# AGENTS\.md instructions(?:\s|$)")
_ARTIFACT_COMMENTS_PREFIX = "comments on artifact uri:"
_BARE_URI_RE = re.compile(r"^(?:file|https?)://\S+$", re.IGNORECASE)


def _is_bare_artifact_comments_shell(text: str) -> bool:
    """Return True only when an AGY artifact-comments header has no remaining human comment text."""
    stripped = text.lstrip("\ufeff").strip()
    if not stripped.lower().startswith(_ARTIFACT_COMMENTS_PREFIX):
        return False
    lines = stripped.splitlines()
    first_rest = lines[0][len(_ARTIFACT_COMMENTS_PREFIX) :].strip()
    if first_rest and not _BARE_URI_RE.fullmatch(first_rest):
        return False
    for line in lines[1:]:
        item = line.strip()
        if not item or _BARE_URI_RE.fullmatch(item):
            continue
        return False
    return True


def _starts_with_known_xml_open(text: str, pos: int) -> bool:
    return any(open_re.match(text, pos) is not None for _, open_re, _ in _XML_ENVELOPE_SPECS)


def _match_xml_envelopes(stripped: str) -> str | None:
    """Return the first envelope reason if ``stripped`` consists solely of known XML envelopes."""
    if not stripped.startswith("<"):
        return None
    pos = 0
    n = len(stripped)
    first_reason: str | None = None
    while pos < n:
        while pos < n and stripped[pos].isspace():
            pos += 1
        if pos >= n:
            break
        matched = False
        for reason, open_re, close_tag in _XML_ENVELOPE_SPECS:
            m = open_re.match(stripped, pos)
            if not m:
                continue
            end = stripped.find(close_tag, m.end())
            if end == -1:
                return None
            next_pos = end + len(close_tag)
            scan = next_pos
            while scan < n and stripped[scan].isspace():
                scan += 1
            if scan < n and not _starts_with_known_xml_open(stripped, scan):
                # Support a single outer envelope whose body references its own closing tag
                # while refusing to swallow human prose between two separate envelopes.
                if stripped.endswith(close_tag) and open_re.search(stripped, next_pos) is None:
                    next_pos = n
                else:
                    return None
            if first_reason is None:
                first_reason = reason
            pos = next_pos
            matched = True
            break
        if not matched:
            return None
    return first_reason


def noise_reason(text: str) -> str | None:
    """Return a deterministic reason string if ``text`` is injected system noise, else ``None``."""
    if not isinstance(text, str):
        return None
    stripped = text.lstrip("\ufeff").strip()
    if not stripped:
        return None

    for reason, prefix in _ANCHORED_PREFIX_SPECS:
        if stripped.startswith(prefix):
            return reason

    if _is_bare_artifact_comments_shell(stripped):
        return "prefix:agy-artifact-comments"

    if _AGENTS_MD_HEADER_RE.match(stripped):
        return "prefix:agents-md-instructions"

    return _match_xml_envelopes(stripped)


def is_injected_user_noise(text: str) -> bool:
    """Return True when a user-role message is harness-injected system noise."""
    return noise_reason(text) is not None


__all__ = ["is_injected_user_noise", "noise_reason"]
