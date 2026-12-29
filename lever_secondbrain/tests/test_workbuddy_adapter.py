#!/usr/bin/env python3
"""Unit tests for WorkBuddy 5.13.2 real-world protocol & discover_sources().

All fixtures are 100% synthetic and anonymized.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.adapters.platforms.apple_notes import is_apple_notes_local_uri
from lever_secondbrain.capture.adapters.platforms.workbuddy import WorkBuddyAdapter
from lever_secondbrain.capture.discover import discover_sources, render_capture_sources_toml
from lever_secondbrain.capture.migrate_v1 import parse_v1_day
from lever_secondbrain.runtime.toml_compat import load_toml_file

REPO = Path(__file__).resolve().parents[2]


def jsonl(rows: list[dict]) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"


class WorkBuddyProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.adapter = WorkBuddyAdapter()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_mixed_session_unwraps_human_queries_and_filters_summaries_and_schedules(self) -> None:
        proj_dir = self.base / ".workbuddy" / "projects" / "demo-project"
        proj_dir.mkdir(parents=True)
        sid = "aaaa1111-2222-3333-4444-555566667777"
        session_file = proj_dir / f"{sid}.jsonl"
        # Sidecar ledger file must be ignored.
        (proj_dir / f"{sid}.ledger.jsonl").write_text(
            jsonl([
                {"type": "message", "id": "ledger-1", "sessionId": sid, "timestamp": 1798400000000,
                 "role": "user", "content": "should never be read from ledger"},
            ]),
            encoding="utf-8",
        )

        rows = [
            # Non-message metadata rows must be skipped.
            {"type": "ai-title", "sessionId": sid, "title": "Synthetic demo"},
            {"type": "file-history-snapshot", "sessionId": sid, "files": []},
            # 1) Real human turn: 2 leading <system-reminder> parts + 1 <user_query> part.
            {
                "type": "message",
                "id": "u-human-1",
                "sessionId": sid,
                "timestamp": 1798400001000,
                "role": "user",
                "providerData": {
                    "conversationRequestId": "req-human-1",
                    "__codebuddyInitiator": "user",
                    "__codebuddyInteractionType": "chat",
                },
                "content": [
                    {"type": "input_text", "text": "<system-reminder>\nWorkspace context A\n</system-reminder>"},
                    {"type": "input_text", "text": "<system-reminder>\nRuntime rules B\n</system-reminder>"},
                    {"type": "input_text", "text": "<user_query>\nFirst line of question\nSecond line of question\n</user_query>"},
                ],
            },
            # Incomplete assistant row for human req must be skipped.
            {
                "type": "message",
                "id": "a-human-1-partial",
                "sessionId": sid,
                "timestamp": 1798400002000,
                "role": "assistant",
                "status": "in_progress",
                "providerData": {"conversationRequestId": "req-human-1"},
                "content": [{"type": "output_text", "text": "partial draft"}],
            },
            # Completed assistant reply linked to req-human-1 must be kept.
            {
                "type": "message",
                "id": "a-human-1",
                "sessionId": sid,
                "timestamp": 1798400003000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-human-1"},
                "content": [{"type": "output_text", "text": "Answer to first human question."}],
            },
            # 2) Compaction summary flagged via providerData + <cb_summary>.
            {
                "type": "message",
                "id": "u-compact-1",
                "sessionId": sid,
                "timestamp": 1798400010000,
                "role": "user",
                "providerData": {
                    "conversationRequestId": "req-compact-1",
                    "isSummary": True,
                    "isCompacted": True,
                    "isCompactInternal": True,
                },
                "content": [
                    {"type": "input_text", "text": "<cb_summary>\nCompacted conversation state.\n</cb_summary>"},
                ],
            },
            {
                "type": "message",
                "id": "a-compact-1",
                "sessionId": sid,
                "timestamp": 1798400011000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-compact-1"},
                "content": [{"type": "output_text", "text": "Compaction acknowledgement."}],
            },
            # 3) Compaction summary identified strictly by <cb_summary> content (no boolean flags).
            {
                "type": "message",
                "id": "u-compact-2",
                "sessionId": sid,
                "timestamp": 1798400012000,
                "role": "user",
                "providerData": {"conversationRequestId": "req-compact-2"},
                "content": "<cb_summary>Standalone summary without flags</cb_summary>",
            },
            {
                "type": "message",
                "id": "a-compact-2",
                "sessionId": sid,
                "timestamp": 1798400013000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-compact-2"},
                "content": [{"type": "output_text", "text": "Reply to standalone summary."}],
            },
            # 4) Scheduled / automated turn triggered by agent/schedule.
            {
                "type": "message",
                "id": "u-sched-1",
                "sessionId": sid,
                "timestamp": 1798400020000,
                "role": "user",
                "providerData": {
                    "conversationRequestId": "req-sched-1",
                    "__codebuddyInitiator": "agent",
                    "__codebuddyInteractionType": "schedule",
                },
                "content": [
                    {"type": "input_text", "text": "<system-reminder>\nTimer context\n</system-reminder>"},
                    {"type": "input_text", "text": "<user_query>\nRun automated nightly check\n</user_query>"},
                ],
            },
            {
                "type": "message",
                "id": "a-sched-1a",
                "sessionId": sid,
                "timestamp": 1798400021000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-sched-1"},
                "content": [{"type": "output_text", "text": "Scheduled check step 1."}],
            },
            {
                "type": "message",
                "id": "a-sched-1b",
                "sessionId": sid,
                "timestamp": 1798400022000,
                "role": "assistant",
                "status": None,
                "providerData": {"conversationRequestId": "req-sched-1"},
                "content": [{"type": "output_text", "text": "Scheduled check final report."}],
            },
            # 5) Second human turn in the SAME mixed session (must NOT be killed by scheduled reqs).
            {
                "type": "message",
                "id": "u-human-2",
                "sessionId": sid,
                "timestamp": 1798400030000,
                "role": "user",
                "providerData": {"conversationRequestId": "req-human-2"},
                "content": [
                    {"type": "input_text", "text": "<system-reminder>\nContext\n</system-reminder>"},
                    {
                        "type": "input_text",
                        "text": "<user_query>\nWhy do <system-reminder> and </user_query> tags appear?\n</user_query>",
                    },
                ],
            },
            {
                "type": "message",
                "id": "a-human-2",
                "sessionId": sid,
                "timestamp": 1798400031000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-human-2"},
                "content": [{"type": "output_text", "text": "They wrap host runtime context."}],
            },
            # Duplicate native id must be deduplicated.
            {
                "type": "message",
                "id": "a-human-2",
                "sessionId": sid,
                "timestamp": 1798400031000,
                "role": "assistant",
                "status": "completed",
                "providerData": {"conversationRequestId": "req-human-2"},
                "content": [{"type": "output_text", "text": "They wrap host runtime context."}],
            },
        ]
        session_file.write_text(jsonl(rows), encoding="utf-8")

        res = self.adapter.parse_path(proj_dir)
        self.assertEqual(res.errors, [])
        self.assertEqual(res.files_scanned, 1)
        self.assertEqual(
            [(e.role, e.content) for e in res.entries],
            [
                ("user", "First line of question\nSecond line of question"),
                ("assistant", "Answer to first human question."),
                ("user", "Why do <system-reminder> and </user_query> tags appear?"),
                ("assistant", "They wrap host runtime context."),
            ],
        )

    def test_backward_compatibility_with_unwrapped_legacy_messages(self) -> None:
        legacy_file = self.base / "legacy.jsonl"
        legacy_file.write_text(
            jsonl([
                {
                    "type": "message",
                    "id": "l1",
                    "sessionId": "legacy-s1",
                    "timestamp": 1798401001000,
                    "role": "user",
                    "content": "Plain unwrapped string message",
                },
                {
                    "type": "message",
                    "id": "l2",
                    "sessionId": "legacy-s1",
                    "timestamp": 1798401002000,
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "<system-reminder>Host note</system-reminder>"},
                        {"type": "input_text", "text": "Unwrapped list message discussing <cb_summary> tags"},
                    ],
                },
                {
                    "type": "message",
                    "id": "l3",
                    "sessionId": "legacy-s1",
                    "timestamp": 1798401003000,
                    "role": "user",
                    "content": "<user_query>first</user_query> and <user_query>second</user_query>",
                },
                {
                    "type": "message",
                    "id": "l4",
                    "sessionId": "legacy-s1",
                    "timestamp": 1798401004000,
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "Legacy assistant reply"}],
                },
            ]),
            encoding="utf-8",
        )

        res = self.adapter.parse_path(legacy_file)
        self.assertEqual(res.errors, [])
        self.assertEqual(
            [(e.role, e.content) for e in res.entries],
            [
                ("user", "Plain unwrapped string message"),
                ("user", "Unwrapped list message discussing <cb_summary> tags"),
                ("user", "<user_query>first</user_query> and <user_query>second</user_query>"),
                ("assistant", "Legacy assistant reply"),
            ],
        )


class WorkBuddyDiscoverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_discover_prefers_projects_and_ignores_pid_json_sessions_dir(self) -> None:
        fake_home = self.base / "home"
        proj = fake_home / ".workbuddy" / "projects" / "alpha"
        proj.mkdir(parents=True)
        (proj / "11111111-2222-3333-4444-555555555555.jsonl").write_text(
            jsonl([
                {
                    "type": "message",
                    "id": "m1",
                    "sessionId": "11111111-2222-3333-4444-555555555555",
                    "timestamp": 1798402000000,
                    "role": "user",
                    "providerData": {"conversationRequestId": "r1"},
                    "content": [
                        {"type": "input_text", "text": "<system-reminder>Hidden</system-reminder>"},
                        {"type": "input_text", "text": "<user_query>\nClean discovered query\n</user_query>"},
                    ],
                },
            ]),
            encoding="utf-8",
        )
        # Real WorkBuddy ~/.workbuddy/sessions/ only holds process PID JSON files.
        sessions_dir = fake_home / ".workbuddy" / "sessions"
        sessions_dir.mkdir(parents=True)
        (sessions_dir / "12345.json").write_text('{"pid": 12345}\n', encoding="utf-8")

        rep = discover_sources(repo_root=self.root, home=fake_home, write_config=False)
        wb_items = [item for item in rep["discovered"] if item["adapter"] == "workbuddy"]
        self.assertEqual(len(wb_items), 1)
        self.assertEqual(Path(wb_items[0]["src"]), (fake_home / ".workbuddy" / "projects").resolve())
        self.assertEqual(wb_items[0]["sample_entries"], 1)
        self.assertEqual(wb_items[0]["sample_preview"], "Clean discovered query")

    def test_discover_supports_scan_root_projects_and_legacy_sessions_fallback(self) -> None:
        fake_home = self.base / "home_legacy"
        legacy_sessions = fake_home / ".workbuddy" / "sessions"
        legacy_sessions.mkdir(parents=True)
        (legacy_sessions / "old.jsonl").write_text(
            jsonl([
                {
                    "type": "message",
                    "id": "m-old",
                    "sessionId": "old-s1",
                    "timestamp": 1798403000000,
                    "role": "user",
                    "content": "Legacy session fallback message",
                },
            ]),
            encoding="utf-8",
        )

        scan_root = self.base / "scan_root"
        scan_projects = scan_root / "workbuddy" / "projects" / "beta"
        scan_projects.mkdir(parents=True)
        (scan_projects / "s2.jsonl").write_text(
            jsonl([
                {
                    "type": "message",
                    "id": "m-scan",
                    "sessionId": "scan-s2",
                    "timestamp": 1798404000000,
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<user_query>Scan root query</user_query>"}],
                },
            ]),
            encoding="utf-8",
        )

        rep = discover_sources(repo_root=self.root, home=fake_home, scan_root=scan_root, write_config=False)
        wb_items = [item for item in rep["discovered"] if item["adapter"] == "workbuddy"]
        self.assertEqual(
            [Path(item["src"]) for item in wb_items],
            [
                (scan_root / "workbuddy" / "projects").resolve(),
                (fake_home / ".workbuddy" / "sessions").resolve(),
            ],
        )

    def test_windows_toml_escaping_apple_notes_uri_and_crlf_v1_parsing(self) -> None:
        win_src = r"C:\Users\alice\.workbuddy\projects"
        rendered = render_capture_sources_toml(
            [{"adapter": "workbuddy", "src": win_src}],
            machine_id="win-study",
        )
        toml_path = self.base / "win_sources.toml"
        toml_path.write_text(rendered, encoding="utf-8")
        parsed = load_toml_file(toml_path)
        self.assertEqual(parsed["machine_id"], "win-study")
        self.assertEqual(parsed["source"][0]["src"], win_src)

        self.assertTrue(is_apple_notes_local_uri("apple-notes://local"))
        self.assertTrue(is_apple_notes_local_uri("apple-notes:/local"))
        self.assertTrue(is_apple_notes_local_uri(r"apple-notes:\local"))

        import hashlib
        body = "line one\nline two"
        body_bytes = body.encode("utf-8")
        meta = {
            "at": 1798400000000,
            "bytes": len(body_bytes),
            "kind": "user",
            "rev": "abcdef0123456789",
            "sha256": hashlib.sha256(body_bytes).hexdigest(),
            "source": "legacy-src",
        }
        crlf_doc = (
            "# 2026-12-28 · Demo\r\n"
            "<!-- sb-day-1 {} -->\r\n\r\n"
            "### 2026-12-28 10:00:00.000 · person · rev abcdef0123456789\r\n\r\n"
            f"<!-- sb-row {json.dumps(meta, sort_keys=True)} -->\r\n"
            "~~~\r\n"
            "line one\r\nline two\r\n"
            "~~~\r\n"
        )
        v1_file = self.base / "2026-12-28.md"
        v1_file.write_bytes(crlf_doc.encode("utf-8"))
        is_legacy, rows, errors = parse_v1_day(v1_file)
        self.assertTrue(is_legacy)
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], body)


if __name__ == "__main__":
    unittest.main()
