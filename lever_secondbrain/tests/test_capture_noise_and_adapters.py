#!/usr/bin/env python3
"""Tests for harness-injected user noise filtering and duplicate tick probe key disambiguation.

All fixtures are synthetic, pure ASCII, and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture.adapters.platforms.agy import AgyAdapter
from lever_secondbrain.capture.adapters.platforms.codex import CodexAdapter
from lever_secondbrain.capture.adapters.platforms.dsh import DshAdapter
from lever_secondbrain.capture.noise import is_injected_user_noise, noise_reason
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import CaptureEntry
from lever_secondbrain.query import reader

REPO = Path(__file__).resolve().parents[2]


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def wrap_agy_user(body: str) -> str:
    return (
        f"<USER_REQUEST>\n{body}\n</USER_REQUEST>\n"
        "<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-27T10:00:00+08:00.\n</ADDITIONAL_METADATA>"
    )


def strip_meta(content: str) -> str:
    first, _, rest = content.partition("\n")
    return rest if first.startswith("<!-- ") and first.endswith(" -->") else content


def make_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class NoiseClassifierTests(unittest.TestCase):
    def test_detects_all_known_injected_noise_shapes(self) -> None:
        positives = [
            ("<system-reminder>\nToday is Sunday.\n</system-reminder>", "xml:system-reminder"),
            ('<skill_content name="secondbrain" path="/skills/sb">\n# Skill\n</skill_content>', "xml:skill_content"),
            ("<environment_context>\n  <cwd>/workspace</cwd>\n</environment_context>", "xml:environment_context"),
            ("<INSTRUCTIONS>\nFollow project rules.\n</INSTRUCTIONS>", "xml:INSTRUCTIONS"),
            ("<permissions instructions>\nFilesystem sandbox is read-only.\n</permissions instructions>", "xml:permissions-instructions"),
            ("<turn_aborted>\nThe user interrupted the previous turn.\n</turn_aborted>", "xml:turn_aborted"),
            ("<SYSTEM_MESSAGE>\n[Message] subagent wakeup\n</SYSTEM_MESSAGE>", "xml:SYSTEM_MESSAGE"),
            ("<user_instructions>\nLegacy Codex user rules.\n</user_instructions>", "xml:user_instructions"),
            (
                "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\nhello\n</SYSTEM_MESSAGE>",
                "prefix:system-message-wrapper",
            ),
            ("# AGENTS.md instructions for /tmp/project\n\n<INSTRUCTIONS>\nRule 1\n</INSTRUCTIONS>", "prefix:agents-md-instructions"),
            ("# AGENTS.md instructions\nRule 1", "prefix:agents-md-instructions"),
            ("[SCHEDULE REMINDER BATCH]\n- 09:00 check status", "prefix:schedule-reminder-batch"),
            ("IMPORTANT: Do NOT call any read/search/shell tools in this turn.", "prefix:subagent-no-tools"),
            ("You are an isolated zero-history engineering subagent working inside /repo.", "prefix:subagent-isolated"),
            ("You are an adversarial red-team code reviewer auditing this diff.", "prefix:subagent-redteam"),
            ("Comments on artifact URI: file:///x.md", "prefix:agy-artifact-comments"),
            ("comments on artifact uri: file:///x.md\n\nhttps://example.com/plan\nhttp://localhost/doc", "prefix:agy-artifact-comments"),
            ("Comments on artifact URI:\nfile:///tmp/plan.md\n", "prefix:agy-artifact-comments"),
            (
                "\ufeff  <system-reminder>\nA\n</system-reminder>\n\n<environment_context>\nB\n</environment_context>  ",
                "xml:system-reminder",
            ),
            (
                '<skill_content name="noise-guide">\nDo not emit </skill_content> early.\n</skill_content>',
                "xml:skill_content",
            ),
        ]
        for text, expected_reason in positives:
            with self.subTest(expected=expected_reason):
                self.assertEqual(noise_reason(text), expected_reason)
                self.assertTrue(is_injected_user_noise(text))

    def test_never_false_positives_on_human_discussions(self) -> None:
        # Includes English and CJK (via unicode escapes) human messages discussing tags/headers.
        negatives = [
            "",
            "   \n\t  ",
            "How does <system-reminder> get injected into agent transcripts?",
            "\u8bf7\u5e2e\u6211\u67e5\u4e00\u4e0b <system-reminder> \u548c AGENTS.md \u4e3a\u4ec0\u4e48\u4f1a\u6c61\u67d3\u8bb0\u5fc6\u5c42\uff1f",
            "Can we review AGENTS.md and make sure # AGENTS.md instructions is filtered?",
            "`# AGENTS.md instructions` is the prefix emitted by Codex.",
            "<system-reminder> why is this tag showing up in my logs?",
            "<system-reminder>demo</system-reminder> This is an example of the tag format.",
            "<system-reminder>a</system-reminder> vs <system-reminder>b</system-reminder>",
            "<system-reminder>\nToday is Sunday.\n</system-reminder>\n\nPlease help me refactor the login flow.",
            "Where does <environment_context> come from in Codex rollout files?",
            "Check how <INSTRUCTIONS> and <skill_content> are handled in noise.py.",
            "Why did [SCHEDULE REMINDER BATCH] appear as a user message in DSH?",
            "In AGY logs, what triggers Comments on artifact URI: messages?",
            "Comments on artifact URI: file:///x.md\n\nLooks good, approve Phase 7A.",
            "Comments on artifact URI: file:///x.md\nUser inline review comment.",
            "Comments on artifact URI: why does this header show up?",
            "How does <user_instructions> differ from <INSTRUCTIONS> in Codex?",
            "<user_instructions>demo</user_instructions> Please explain this legacy tag.",
            "Later we can draft a prompt starting with 'You are an isolated zero-history' for workers.",
            "<instructions>summarize this paragraph</instructions>",
        ]
        for text in negatives:
            with self.subTest(text=text[:60]):
                self.assertIsNone(noise_reason(text))
                self.assertFalse(is_injected_user_noise(text))


class AdapterAndPipelineNoiseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dsh_filters_source_kind_and_schedule_while_keeping_legacy_and_human(self) -> None:
        dsh_dir = self.base / "dsh" / "sess-dsh-noise"
        dsh_dir.mkdir(parents=True)
        src_file = dsh_dir / "session.jsonl"
        human_discussing_tags = "Please explain why <system-reminder> and AGENTS.md leaked into DSH logs."
        legacy_human = "Legacy DSH user message without source metadata."
        assistant_quoting = "# AGENTS.md instructions\nHere is how Codex formats that header."
        src_file.write_text(jsonl([
            {"type": "session", "version": 4, "id": "sess-dsh-noise", "createdAt": 1798300000000},
            {"type": "user/message", "seq": 1, "time": 1798300001000,
             "data": {"id": "u-inst", "role": "user", "content": [{"type": "text", "text": "Agent rules"}],
                      "source": {"kind": "agent-instructions"}}},
            {"type": "user/message", "seq": 2, "time": 1798300002000,
             "data": {"id": "u-rt", "role": "user", "content": [{"type": "text", "text": "cwd=/tmp"}],
                      "source": {"kind": "runtime-context"}}},
            {"type": "user/message", "seq": 3, "time": 1798300003000,
             "data": {"id": "u-skill", "role": "user", "content": [{"type": "text", "text": "Available skills"}],
                      "source": {"kind": "skill-catalog"}}},
            {"type": "user/message", "seq": 4, "time": 1798300004000,
             "data": {"id": "u-sys", "role": "user", "content": [{"type": "text", "text": "System notice"}],
                      "source": {"kind": "system"}}},
            {"type": "user/message", "seq": 5, "time": 1798300005000,
             "data": {"id": "u-sched", "role": "user",
                      "content": [{"type": "text", "text": "[SCHEDULE REMINDER BATCH]\n- Drink water"}],
                      "source": {"kind": "user"}}},
            {"type": "user/message", "seq": 6, "time": 1798300006000,
             "data": {"id": "u-rem", "role": "user",
                      "content": [{"type": "text", "text": "<system-reminder>\nInternal reminder\n</system-reminder>"}]}},
            {"type": "user/message", "seq": 7, "time": 1798300007000,
             "data": {"id": "u-human", "role": "user",
                      "content": [{"type": "text", "text": human_discussing_tags}],
                      "source": {"kind": "USER"}}},
            {"type": "user/message", "seq": 8, "time": 1798300008000,
             "data": {"id": "u-legacy", "role": "user",
                      "content": [{"type": "text", "text": legacy_human}]}},
            {"type": "assistant/message", "seq": 9, "time": 1798300009000,
             "data": {"message": {"id": "a1", "role": "assistant",
                                  "content": [{"type": "text", "text": assistant_quoting}]}}},
        ]), encoding="utf-8")

        parsed = DshAdapter().parse_path(dsh_dir)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(getattr(parsed, "filtered_noise", 0), 6)
        self.assertEqual([e.content for e in parsed.entries], [human_discussing_tags, legacy_human, assistant_quoting])

        rep = capture_cli.run_adapter("dsh", dsh_dir, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["filtered_noise"], 6)
        self.assertEqual(rep["parsed"], 3)
        self.assertEqual(rep["written"], 3)
        vrep = validate_memory_dir(self.root / "vault" / "01-memory")
        self.assertTrue(vrep.ok, vrep.errors)

    def test_codex_filters_injected_blocks_and_preserves_human_and_assistant(self) -> None:
        codex_dir = self.base / "codex"
        codex_dir.mkdir(parents=True)
        sid = "0193aaaa-2222-7333-8444-555566667777"
        real_q = "Can we check why AGENTS.md and <environment_context> appeared in memory?"
        commentary = "<environment_context>\nquoted inside commentary\n</environment_context>"
        assistant_a = "<system-reminder>\nquoted in assistant explanation\n</system-reminder>"
        (codex_dir / f"rollout-2026-12-27T10-00-00-{sid}.jsonl").write_text(jsonl([
            {"timestamp": "2026-12-27T02:00:00Z", "type": "session_meta", "payload": {"id": sid}},
            {"timestamp": "2026-12-27T02:00:01Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "<environment_context>\n  <cwd>/repo</cwd>\n</environment_context>"}]}},
            {"timestamp": "2026-12-27T02:00:02Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "# AGENTS.md instructions for /repo\n\n<INSTRUCTIONS>\nRules\n</INSTRUCTIONS>"}]}},
            {"timestamp": "2026-12-27T02:00:03Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "<permissions instructions>\nRead only\n</permissions instructions>"}]}},
            {"timestamp": "2026-12-27T02:00:04Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "<turn_aborted>\nInterrupted\n</turn_aborted>"}]}},
            {"timestamp": "2026-12-27T02:00:04Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "<user_instructions>\nLegacy Codex rules\n</user_instructions>"}]}},
            {"timestamp": "2026-12-27T02:00:05Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": real_q}]}},
            {"timestamp": "2026-12-27T02:00:06Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant", "phase": "commentary",
                         "content": [{"type": "output_text", "text": commentary}]}},
            {"timestamp": "2026-12-27T02:00:07Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": assistant_a}]}},
        ]), encoding="utf-8")

        parsed = CodexAdapter().parse_path(codex_dir)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(getattr(parsed, "filtered_noise", 0), 5)
        self.assertEqual([(e.role, e.content) for e in parsed.entries], [
            ("user", real_q),
            ("record", commentary),
            ("assistant", assistant_a),
        ])

    def test_agy_filters_artifact_comments_and_subagent_headers(self) -> None:
        cid = "44444444-aaaa-4bbb-8ccc-000000000001"
        logs_dir = self.base / "agy" / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        real_q = "Please filter Comments on artifact URI: and <system-reminder> wrappers."
        human_artifact_review = "Comments on artifact URI: file:///x.md\n\nLooks good, approve Phase 7A."
        (logs_dir / "transcript_full.jsonl").write_text(jsonl([
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:00Z",
             "content": wrap_agy_user("Comments on artifact URI: file:///x.md")},
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:01Z",
             "content": wrap_agy_user("You are an adversarial red-team code reviewer. Audit everything.")},
            {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:02Z",
             "content": wrap_agy_user(real_q)},
            # Noise between two identical retries must not break retry deduplication.
            {"step_index": 3, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:03Z",
             "content": "Comments on artifact URI: file:///tmp/other.md"},
            {"step_index": 4, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:04Z",
             "content": wrap_agy_user(real_q)},
            # Artifact comments with real human feedback MUST be preserved verbatim.
            {"step_index": 5, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-12-27T02:00:05Z",
             "content": wrap_agy_user(human_artifact_review)},
            {"step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": "2026-12-27T02:00:06Z",
             "content": "Done filtering AGY noise."},
        ]), encoding="utf-8")

        parsed = AgyAdapter().parse_path(self.base / "agy")
        self.assertEqual(parsed.errors, [])
        self.assertEqual(getattr(parsed, "filtered_noise", 0), 3)
        self.assertEqual(
            [e.content for e in parsed.entries],
            [real_q, human_artifact_review, "Done filtering AGY noise."],
        )

    def test_common_pipeline_filters_qwen_workbuddy_gemini_and_protects_non_user_roles(self) -> None:
        # 1. Qwen
        qwen_dir = self.base / "qwen"
        qwen_dir.mkdir()
        (qwen_dir / "qwen-s1.jsonl").write_text(jsonl([
            {"sessionId": "qwen-s1", "uuid": "q1", "timestamp": "2026-12-27T02:00:00Z",
             "type": "user", "message": {"role": "user", "parts": [{"text": "<system-reminder>\nQwen injected\n</system-reminder>"}]}},
            {"sessionId": "qwen-s1", "uuid": "q2", "timestamp": "2026-12-27T02:00:01Z",
             "type": "user", "message": {"role": "user", "parts": [{"text": "Discuss <system-reminder> in Qwen."}]}},
            {"sessionId": "qwen-s1", "uuid": "q3", "timestamp": "2026-12-27T02:00:02Z",
             "type": "assistant", "message": {"role": "model", "parts": [{"text": "Qwen assistant reply."}]}},
        ]), encoding="utf-8")

        # 2. WorkBuddy
        wb_dir = self.base / "workbuddy"
        wb_dir.mkdir()
        (wb_dir / "wb-s1.jsonl").write_text(jsonl([
            {"type": "message", "id": "w1", "sessionId": "wb-s1", "timestamp": 1798300001000,
             "role": "user", "content": '<skill_content name="demo">\nSkill body\n</skill_content>'},
            {"type": "message", "id": "w2", "sessionId": "wb-s1", "timestamp": 1798300002000,
             "role": "user", "content": "Human question about AGENTS.md in WorkBuddy."},
        ]), encoding="utf-8")

        # 3. Gemini
        gem_dir = self.base / "gemini"
        gem_dir.mkdir()
        (gem_dir / "session-1.json").write_text(json.dumps({
            "sessionId": "gem-s1",
            "messages": [
                {"id": "g1", "timestamp": "2026-12-27T02:00:00Z", "type": "user",
                 "content": "The following is a <SYSTEM_MESSAGE> not actually sent by the user."},
                {"id": "g2", "timestamp": "2026-12-27T02:00:01Z", "type": "user",
                 "content": "Human question mentioning <system-reminder> in Gemini."},
                {"id": "g3", "timestamp": "2026-12-27T02:00:02Z", "type": "gemini",
                 "content": "Gemini answer."},
            ],
        }), encoding="utf-8")

        # 4. Generic dialogue with non-user roles (note/record/assistant) must NOT be dropped.
        gen_file = self.base / "generic.jsonl"
        gen_file.write_text(jsonl([
            {"id": "n1", "timestamp": "2026-12-27T10:00:00", "role": "note",
             "content": "# AGENTS.md instructions\nMy personal note about this header.", "session_id": "gen-s1"},
            {"id": "a1", "timestamp": "2026-12-27T10:00:01", "role": "assistant",
             "content": "<system-reminder>\nAssistant quoting tag\n</system-reminder>", "session_id": "gen-s1"},
            {"id": "r1", "timestamp": "2026-12-27T10:00:02", "role": "record",
             "content": "<environment_context>\nRecorded metadata\n</environment_context>", "session_id": "gen-s1"},
            {"id": "u-noise", "timestamp": "2026-12-27T10:00:03", "role": "user",
             "content": "IMPORTANT: Do NOT call any read/search/shell tools.", "session_id": "gen-s1"},
            {"id": "u-real", "timestamp": "2026-12-27T10:00:04", "role": "user",
             "content": "Real generic user turn.", "session_id": "gen-s1"},
        ]), encoding="utf-8")

        cases = [
            ("qwen", qwen_dir, 1, 2),
            ("workbuddy", wb_dir, 1, 1),
            ("gemini", gem_dir, 1, 2),
            ("dialogue", gen_file, 1, 4),
        ]
        for adapter, src, expected_noise, expected_written in cases:
            with self.subTest(adapter=adapter):
                rep = capture_cli.run_adapter(adapter, src, repo_root=self.root, use_cursor=True)
                self.assertTrue(rep["ok"], rep)
                self.assertEqual(rep["filtered_noise"], expected_noise)
                self.assertEqual(rep["parsed"], expected_written)
                self.assertEqual(rep["written"], expected_written)

                # Full rescan (--no-cursor) must apply the same filter and stay idempotent.
                rescan = capture_cli.run_adapter(adapter, src, repo_root=self.root, use_cursor=False)
                self.assertTrue(rescan["ok"], rescan)
                self.assertEqual(rescan["filtered_noise"], expected_noise)
                self.assertEqual(rescan["parsed"], expected_written)
                self.assertEqual(rescan["written"], 0)
                self.assertEqual(rescan["duplicates"], expected_written)

        gen_hits = reader.get_session("gen-s1", repo_root=self.root)
        self.assertEqual([h.role for h in gen_hits], ["note", "assistant", "record", "user"])
        self.assertEqual(strip_meta(gen_hits[-1].content), "Real generic user turn.")

        # Direct guardrail check: only dialogue stream is filtered; note/writing/record/DIY and snapshot_diff are kept.
        protected_entries = [
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 0, 0),
                source="writing-test",
                role="user",
                content="<system-reminder>\nDraft essay quoting tag\n</system-reminder>",
                kind="writing",
                entry_id="w-1",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 0, 1),
                source="note-test",
                role="user",
                content="# AGENTS.md instructions\nNote body",
                kind="note",
                entry_id="n-2",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 0, 2),
                source="record-test",
                role="user",
                content="<INSTRUCTIONS>\nRecord body\n</INSTRUCTIONS>",
                kind="record",
                entry_id="r-2",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 0, 3),
                source="diy-test",
                role="user",
                content="Comments on artifact URI: file:///tmp/diy.md",
                kind="custom-journal",
                entry_id="diy-1",
            ),
        ]
        kept_stream, dropped_stream = capture_cli._filter_stream_noise(
            protected_entries, source_kind="stream"
        )
        self.assertEqual(dropped_stream, 0)
        self.assertEqual(len(kept_stream), 4)

        snap_entry = CaptureEntry(
            timestamp=dt.datetime(2026, 12, 27, 10, 0, 4),
            source="apple-notes",
            role="user",
            content="<system-reminder>\nApple note quoting tag\n</system-reminder>",
            kind="dialogue",
            entry_id="s-1",
        )
        kept_snap, dropped_snap = capture_cli._filter_stream_noise(
            [snap_entry], source_kind="snapshot_diff"
        )
        self.assertEqual(dropped_snap, 0)
        self.assertEqual(len(kept_snap), 1)

    def test_cursor_path_preserves_note_and_diy_streams_with_default_role_user(self) -> None:
        # Regression for 8A1-B1: cursor branch must pass stream=stream and only filter dialogue stream.
        cases = [
            (
                "note-artifact",
                "note",
                "Comments on artifact URI: file:///tmp/plan.md",
            ),
            (
                "note-instructions",
                "note",
                "<INSTRUCTIONS>\nFollow note-taking template.\n</INSTRUCTIONS>",
            ),
            (
                "diy-stream",
                "custom-journal",
                "<system-reminder>\nSaved inside DIY stream.\n</system-reminder>",
            ),
        ]
        for label, stream_name, body in cases:
            with self.subTest(case=label):
                src_file = self.base / f"{label}.jsonl"
                src_file.write_text(jsonl([
                    {
                        "id": f"{label}-1",
                        "timestamp": "2026-12-27T10:15:00",
                        "role": "user",
                        "content": body,
                        "session_id": f"sess-{label}",
                    },
                ]), encoding="utf-8")
                rep = capture_cli.run_adapter(
                    "dialogue",
                    src_file,
                    repo_root=self.root,
                    use_cursor=True,
                    stream=stream_name,
                    default_role="user",
                )
                self.assertTrue(rep["ok"], rep)
                self.assertEqual(rep["filtered_noise"], 0)
                self.assertEqual(rep["parsed"], 1)
                self.assertEqual(rep["written"], 1)
                hits = reader.get_session(f"sess-{label}", repo_root=self.root)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0].stream, stream_name)
                self.assertEqual(strip_meta(hits[0].content), body)

    def test_filtered_noise_only_files_do_not_trigger_zero_parse_probe_alert(self) -> None:
        codex_dir = self.base / "noise_codex"
        codex_dir.mkdir()
        codex_file = codex_dir / "rollout-2026-12-27-11111111-2222-3333-4444-555555555555.jsonl"
        codex_file.write_text(jsonl([
            {"timestamp": "2026-12-27T02:00:00Z", "type": "session_meta",
             "payload": {"id": "11111111-2222-3333-4444-555555555555"}},
            {"timestamp": "2026-12-27T02:00:01Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "<environment_context>\n<cwd>/a</cwd>\n</environment_context>"}]}},
        ]), encoding="utf-8")

        qwen_dir = self.base / "noise_qwen"
        qwen_dir.mkdir()
        qwen_file = qwen_dir / "qwen-noise.jsonl"
        qwen_file.write_text(jsonl([
            {"sessionId": "qwen-noise", "uuid": "n1", "timestamp": "2026-12-27T02:00:01Z",
             "type": "user", "message": {"role": "user", "parts": [{"text": "<system-reminder>\nR1\n</system-reminder>"}]}},
        ]), encoding="utf-8")

        broken_dir = self.base / "unknown_codex"
        broken_dir.mkdir()
        broken_file = broken_dir / "rollout-2026-12-27-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
        broken_file.write_text(jsonl([{"type": "unknown_v99", "foo": 1}]), encoding="utf-8")

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(codex_dir))}\nsource = "codex-noise"\n\n'
            f'[[source]]\nadapter = "qwen"\nsrc = {json.dumps(str(qwen_dir))}\nsource = "qwen-noise"\n\n'
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(broken_dir))}\nsource = "codex-broken"\n',
            encoding="utf-8",
        )

        # Tick 1
        code1, rep1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code1, 0, rep1)
        self.assertEqual(rep1["filtered_noise"], 2)
        self.assertEqual(rep1["probe_alerts"], [])

        # Append more noise to codex_file and qwen_file, plus another unknown row to broken_file -> Tick 2
        with codex_file.open("a", encoding="utf-8") as fh:
            fh.write(jsonl([
                {"timestamp": "2026-12-27T02:01:00Z", "type": "response_item",
                 "payload": {"type": "message", "role": "user",
                             "content": [{"type": "input_text", "text": "# AGENTS.md instructions for /a\n\n<INSTRUCTIONS>\nR\n</INSTRUCTIONS>"}]}},
            ]))
        with qwen_file.open("a", encoding="utf-8") as fh:
            fh.write(jsonl([
                {"sessionId": "qwen-noise", "uuid": "n2", "timestamp": "2026-12-27T02:01:00Z",
                 "type": "user", "message": {"role": "user", "parts": [{"text": "<system-reminder>\nR2\n</system-reminder>"}]}},
            ]))
        with broken_file.open("a", encoding="utf-8") as fh:
            fh.write(jsonl([{"type": "unknown_v99", "foo": 2}]))

        code2, rep2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code2, 0, rep2)
        status = capture_cli.load_capture_sources_status(self.root)["sources"]
        self.assertEqual(status["codex:codex-noise"]["consecutive_zero_parse"], 0)
        self.assertEqual(status["codex:codex-noise"]["alerts"], [])
        self.assertEqual(status["qwen:qwen-noise"]["consecutive_zero_parse"], 0)
        self.assertEqual(status["qwen:qwen-noise"]["alerts"], [])
        # Genuine unrecognized format still fires files_moving_zero_parsed.
        broken_codes = {a["code"] for a in status["codex:codex-broken"]["alerts"]}
        self.assertIn("files_moving_zero_parsed", broken_codes)

    def test_tick_disambiguates_duplicate_source_labels_in_probe_status(self) -> None:
        sessions_dir = self.base / "codex_root" / "sessions"
        archived_dir = self.base / "codex_root" / "archived_sessions"
        archived_extra = self.base / "codex_extra" / "archived_sessions"
        unlabeled_a = self.base / "unlabeled_a" / "sessions"
        unlabeled_b = self.base / "unlabeled_b" / "sessions"
        for d, sid, msg in (
            (sessions_dir, "01930001-1111-7222-8333-444455556666", "from active sessions"),
            (archived_dir, "01930002-1111-7222-8333-444455556666", "from archived sessions"),
            (archived_extra, "01930003-1111-7222-8333-444455556666", "from extra archived"),
            (unlabeled_a, "01930004-1111-7222-8333-444455556666", "from unlabeled a"),
            (unlabeled_b, "01930005-1111-7222-8333-444455556666", "from unlabeled b"),
        ):
            d.mkdir(parents=True)
            (d / f"rollout-2026-12-27-{sid}.jsonl").write_text(jsonl([
                {"timestamp": "2026-12-27T02:00:00Z", "type": "session_meta", "payload": {"id": sid}},
                {"timestamp": "2026-12-27T02:00:01Z", "type": "response_item",
                 "payload": {"type": "message", "role": "user",
                             "content": [{"type": "input_text", "text": msg}]}},
            ]), encoding="utf-8")

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(sessions_dir))}\nsource = "codex-mac"\n\n'
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(archived_dir))}\nsource = "codex-mac"\n\n'
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(archived_extra))}\nsource = "codex-mac"\n\n'
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(unlabeled_a))}\n\n'
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(unlabeled_b))}\n',
            encoding="utf-8",
        )

        code, rep = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["written"], 5)

        probe = capture_cli.load_capture_sources_status(self.root)
        sources = probe["sources"]
        expected_keys = {
            "codex:codex-mac": str(sessions_dir.resolve()),
            "codex:codex-mac:archived_sessions": str(archived_dir.resolve()),
            "codex:codex-mac#2": str(archived_extra.resolve()),
            "codex:sessions": str(unlabeled_a.resolve()),
            "codex:sessions#2": str(unlabeled_b.resolve()),
        }
        self.assertEqual(set(sources.keys()), set(expected_keys.keys()))
        for key, expected_src in expected_keys.items():
            self.assertEqual(sources[key]["source_key"], key)
            self.assertEqual(sources[key]["src"], expected_src)
            self.assertEqual(sources[key]["written"], 1)
            self.assertEqual(sources[key]["status"], "ok")

    def test_jsonl_parsers_preserve_unicode_line_separators_without_splitting(self) -> None:
        import contextlib
        import io
        from unittest import mock

        from lever_secondbrain.capture.adapters import dialogue as dialogue_adapter
        from lever_secondbrain.capture.adapters.platforms import dsh as dsh_mod
        from lever_secondbrain.capture.adapters.platforms.common import split_jsonl_lines

        ls = "\u2028"
        ps = "\u2029"
        nel = "\u0085"
        vt = "\x0b"
        ff = "\x0c"

        # 1. Helper unit edge cases: strict LF/CRLF only; never split on LS/PS/NEL/VT/FF/bare CR.
        self.assertEqual(split_jsonl_lines(""), [])
        self.assertEqual(split_jsonl_lines("\n"), [""])
        self.assertEqual(split_jsonl_lines("\r\n"), [""])
        self.assertEqual(
            split_jsonl_lines(f'{{"a":"x{ls}y{ps}z{nel}"}}\r\n{{"b":"ok"}}\r\n'),
            [f'{{"a":"x{ls}y{ps}z{nel}"}}', '{"b":"ok"}'],
        )
        self.assertEqual(split_jsonl_lines('{"a":1}\r{"b":2}'), ['{"a":1}\r{"b":2}'])
        self.assertEqual(split_jsonl_lines("abc\r"), ["abc\r"])
        self.assertEqual(split_jsonl_lines("\r"), ["\r"])
        self.assertEqual(split_jsonl_lines("abc\r\r\n"), ["abc\r"])
        self.assertEqual(split_jsonl_lines("a\r\nb\r"), ["a", "b\r"])
        self.assertEqual(split_jsonl_lines(f'{{"a":1}}{vt}{{"b":2}}'), [f'{{"a":1}}{vt}{{"b":2}}'])
        self.assertEqual(split_jsonl_lines(f'{{"a":1}}{ff}{{"b":2}}'), [f'{{"a":1}}{ff}{{"b":2}}'])

        # 2. DSH .jsonl.zstd containing raw U+2028/U+2029/U+0085 and CRLF across tool/result and messages
        dsh_dir = self.base / "dsh_u2028" / "sess-u2028"
        dsh_dir.mkdir(parents=True)
        zstd_file = dsh_dir / "session.v4.jsonl.zstd"
        zstd_file.write_bytes(b"mock-zstd-payload")
        dsh_rows = [
            {"type": "session", "version": 4, "id": "sess-u2028", "createdAt": 1798807800000},
            {"type": "tool/result", "seq": 1, "time": 1798807801000,
             "data": {"output": f"part1{ls}part2{ps}part3{nel}part4"}},
            {"type": "user/message", "seq": 2, "time": 1798807802000,
             "data": {"id": "u-ls", "role": "user",
                      "content": [{"type": "text", "text": f"lineA{ls}lineB{nel}lineC"}],
                      "source": {"kind": "user"}}},
            {"type": "assistant/message", "seq": 3, "time": 1798807803000,
             "data": {"message": {"id": "a-ps", "role": "assistant",
                                  "content": [{"type": "text", "text": f"replyA{ps}replyB{nel}replyC"}]}}},
        ]
        zstd_payload = "".join(json.dumps(r, ensure_ascii=False) + "\r\n" for r in dsh_rows)
        self.assertIn(ls, zstd_payload)
        self.assertIn(ps, zstd_payload)
        self.assertIn(nel, zstd_payload)

        with mock.patch.object(dsh_mod, "_decompress_zstd_file", return_value=(zstd_payload, None)):
            rep1 = capture_cli.run_adapter("dsh", dsh_dir, repo_root=self.root, use_cursor=True)
            self.assertTrue(rep1["ok"], rep1)
            self.assertEqual(rep1["errors"], [])
            self.assertEqual(rep1["parsed"], 2)
            self.assertEqual(rep1["written"], 2)

            # Because parse_errors == 0, cursor must advance and skip the file on second run.
            rep2 = capture_cli.run_adapter("dsh", dsh_dir, repo_root=self.root, use_cursor=True)
            self.assertTrue(rep2["ok"], rep2)
            self.assertEqual(rep2["files_scanned"], 0)
            self.assertEqual(rep2["files_skipped"], 1)

        # DSH bare-CR-separated objects must NOT be treated as two separate records.
        dsh_cr_payload = (
            json.dumps(dsh_rows[0], ensure_ascii=False)
            + "\n"
            + json.dumps(dsh_rows[2], ensure_ascii=False)
            + "\r"
            + json.dumps(dsh_rows[3], ensure_ascii=False)
            + "\n"
        )
        with mock.patch.object(dsh_mod, "_decompress_zstd_file", return_value=(dsh_cr_payload, None)):
            cr_parsed = DshAdapter().parse_path(dsh_dir)
            self.assertEqual(len(cr_parsed.entries), 0)
            self.assertEqual(len(cr_parsed.errors), 1)
            self.assertIn("invalid JSON", cr_parsed.errors[0])

        # 3. Generic dialogue JSONL loader with CRLF and raw U+2028/U+2029/U+0085 (direct + CLI file/stdin)
        dialogue_text = (
            json.dumps({"timestamp": "2026-12-27T10:00:00", "role": "user", "content": f"hello{ls}world{nel}1"}, ensure_ascii=False)
            + "\r\n"
            + json.dumps({"timestamp": "2026-12-27T10:00:01", "role": "assistant", "content": f"ok{ps}done{nel}2"}, ensure_ascii=False)
            + "\r\n"
        )
        self.assertIn(ls, dialogue_text)
        self.assertIn(ps, dialogue_text)
        self.assertIn(nel, dialogue_text)
        loaded = dialogue_adapter.load_records(dialogue_text)
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["content"], f"hello{ls}world{nel}1")
        self.assertEqual(loaded[1]["content"], f"ok{ps}done{nel}2")

        # Bare-CR-separated objects must fail JSONL parsing instead of splitting into 2 records.
        bare_cr_text = (
            json.dumps({"timestamp": "2026-12-27T10:00:05", "role": "user", "content": "cr-one"}, ensure_ascii=False)
            + "\r"
            + json.dumps({"timestamp": "2026-12-27T10:00:06", "role": "user", "content": "cr-two"}, ensure_ascii=False)
            + "\n"
        )
        with self.assertRaises(ValueError):
            dialogue_adapter.load_records(bare_cr_text)

        bare_cr_file = self.base / "bare_cr.jsonl"
        bare_cr_file.write_bytes(bare_cr_text.encode("utf-8"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dialogue_adapter.main([str(bare_cr_file), "--source", "dlg-file-cr", "--root", str(self.root)]), 2)
        self.assertEqual(list((self.root / "vault" / "01-memory").rglob("*dlg-file-cr*")), [])

        # dialogue.main stdin with default universal newlines: accept CRLF+Unicode, reject bare CR with zero writes.
        dlg_stdin_ok = io.TextIOWrapper(io.BytesIO(dialogue_text.encode("utf-8")), encoding="utf-8")
        dlg_out = io.StringIO()
        with mock.patch("sys.stdin", dlg_stdin_ok), contextlib.redirect_stdout(dlg_out):
            rc_dlg_ok = dialogue_adapter.main(["-", "--source", "dlg-stdin-u2028", "--root", str(self.root)])
        self.assertEqual(rc_dlg_ok, 0)
        self.assertIn("records=2 written=2", dlg_out.getvalue())
        self.assertEqual(len(list((self.root / "vault" / "01-memory").rglob("*dlg-stdin-u2028*"))), 1)

        dlg_stdin_cr = io.TextIOWrapper(io.BytesIO(bare_cr_text.encode("utf-8")), encoding="utf-8")
        with mock.patch("sys.stdin", dlg_stdin_cr), contextlib.redirect_stderr(io.StringIO()):
            rc_dlg_cr = dialogue_adapter.main(["-", "--source", "dlg-stdin-cr", "--root", str(self.root)])
        self.assertEqual(rc_dlg_cr, 2)
        self.assertEqual(list((self.root / "vault" / "01-memory").rglob("*dlg-stdin-cr*")), [])

        # 4. capture.cli ingest-jsonl file path and stdin path (CRLF + raw U+2028/U+2029/U+0085 + bare CR rejection)
        ingest_file = self.base / "ingest_u2028.jsonl"
        ingest_file.write_bytes(dialogue_text.encode("utf-8"))
        ing_rep = capture_cli.ingest_jsonl(
            file_path=ingest_file,
            stream="dialogue",
            source="test-u2028",
            repo_root=self.root,
        )
        self.assertTrue(ing_rep["ok"], ing_rep)
        self.assertEqual(ing_rep["errors"], [])
        self.assertEqual(ing_rep["written"], 2)

        bare_cr_rep = capture_cli.ingest_jsonl(
            file_path=bare_cr_file,
            stream="dialogue",
            source="test-bare-cr",
            repo_root=self.root,
        )
        self.assertFalse(bare_cr_rep["ok"])
        self.assertEqual(bare_cr_rep["written"], 0)
        self.assertEqual(len(bare_cr_rep["errors"]), 1)

        stdin_payload = (
            json.dumps(
                {"timestamp": "2026-12-27T10:00:02", "role": "user", "content": f"stdin{ls}row{ps}ok{nel}end"},
                ensure_ascii=False,
            )
            + "\r\n"
            + json.dumps(
                {"timestamp": "2026-12-27T10:00:03", "role": "assistant", "content": f"reply{ls}{ps}{nel}"},
                ensure_ascii=False,
            )
            + "\r\n"
        )
        self.assertIn(ls, stdin_payload)
        self.assertIn(ps, stdin_payload)
        self.assertIn(nel, stdin_payload)
        fake_stdin = io.TextIOWrapper(io.BytesIO(stdin_payload.encode("utf-8")), encoding="utf-8")
        out_buf = io.StringIO()
        with mock.patch("sys.stdin", fake_stdin), contextlib.redirect_stdout(out_buf):
            rc = capture_cli.main([
                "--root", str(self.root),
                "ingest-jsonl",
                "--stream", "dialogue",
                "--source", "test-u2028-stdin",
                "--json",
            ])
        self.assertEqual(rc, 0)
        stdin_rep = json.loads(out_buf.getvalue())
        self.assertTrue(stdin_rep["ok"], stdin_rep)
        self.assertEqual(stdin_rep["written"], 2)

        # Real TextIOWrapper stdin with universal newlines enabled by default must still reject bare CR.
        fake_cr_stdin = io.TextIOWrapper(io.BytesIO(bare_cr_text.encode("utf-8")), encoding="utf-8")
        cr_out = io.StringIO()
        with mock.patch("sys.stdin", fake_cr_stdin), contextlib.redirect_stdout(cr_out):
            rc_cr = capture_cli.main([
                "--root", str(self.root),
                "ingest-jsonl",
                "--stream", "dialogue",
                "--source", "test-bare-cr-stdin",
                "--json",
            ])
        self.assertEqual(rc_cr, 1)
        cr_stdin_rep = json.loads(cr_out.getvalue())
        self.assertFalse(cr_stdin_rep["ok"])
        self.assertEqual(cr_stdin_rep["written"], 0)
        self.assertEqual(len(cr_stdin_rep["errors"]), 1)


class CaptureScriptsAndIntegrityHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_writer_validator_and_existing_ids_line_separator_and_bare_cr_safety(self) -> None:
        from lever_secondbrain.capture import validator as V
        from lever_secondbrain.capture import writer as W

        ls = "\u2028"
        ps = "\u2029"
        nel = "\u0085"
        smuggled_header = "## [10:00] user · id:smuggled-001"

        # 1. Bare CR before a colliding header is normalized to LF and escaped; U+2028/U+2029/U+0085 preserved.
        raw_body = f"alpha\r{smuggled_header}\r\nbeta{ls}{smuggled_header}{ps}gamma{nel}delta"
        escaped = W.escape_entry_body(raw_body)
        self.assertNotIn("\r", escaped)
        self.assertIn(f"\n\\{smuggled_header}\n", escaped)
        self.assertIn(f"beta{ls}{smuggled_header}{ps}gamma{nel}delta", escaped)
        # Roundtrip via unescape_entry_body preserves the normalized content losslessly.
        restored = W.unescape_entry_body(escaped)
        self.assertEqual(
            restored,
            f"alpha\n{smuggled_header}\nbeta{ls}{smuggled_header}{ps}gamma{nel}delta",
        )

        # 2. End-to-end append_entry -> _existing_ids -> validate_file sees ONLY the real entry id.
        res = W.append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 0, 0),
                source="hardening",
                role="user",
                content=raw_body,
                kind="dialogue",
                entry_id="real-001",
            ),
            repo_root=self.root,
        )
        self.assertEqual(res.status, "written")
        self.assertEqual(W._existing_ids(res.path), {"real-001"})
        count, errs = V.validate_file(res.path)
        self.assertEqual(count, 1)
        self.assertEqual(errs, [])

        # 3. Raw pre-existing file containing bare CR + smuggled header (without LF) must NOT
        #    be misparsed as an entry heading by _existing_ids or validate_file.
        raw_md = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-28__rawcr.md"
        raw_md.parent.mkdir(parents=True, exist_ok=True)
        raw_md.write_bytes(
            (
                "---\nschema: sb-mem-v2\ndate: 2026-12-28\nsource: rawcr\nstream: dialogue\n---\n\n"
                "## [10:00] user · id:real-raw-1\n"
                f"prefix\r{smuggled_header}\n"
                f"u2028prefix{ls}{smuggled_header}\n"
            ).encode("utf-8")
        )
        self.assertEqual(W._existing_ids(raw_md), {"real-raw-1"})
        raw_count, raw_errs = V.validate_file(raw_md)
        self.assertEqual(raw_count, 1)
        self.assertEqual(raw_errs, [])

        # 4. _update_cursors_batch creates capture-state.lock and preserves sibling keys.
        cursors_dir = self.root / ".runtime" / "cursors"
        W._update_cursors_batch(
            cursors_dir,
            {"src-a": ("e1", "dialogue/a.md", dt.datetime(2026, 12, 28, 10, 0, 0))},
        )
        W._update_cursors_batch(
            cursors_dir,
            {"src-b": ("e2", "dialogue/b.md", dt.datetime(2026, 12, 28, 10, 5, 0))},
        )
        self.assertTrue((cursors_dir / "capture-state.lock").exists())
        state = json.loads((cursors_dir / "capture-state.json").read_text(encoding="utf-8"))
        self.assertEqual(set(state.keys()), {"hardening", "src-a", "src-b"})

    def test_dsh_headerless_row0_preserved_and_generic_rejects_bare_cr(self) -> None:
        from lever_secondbrain.capture.adapters.platforms.generic import GenericDialogueAdapter

        dsh_dir = self.base / "dsh_headerless" / "sess-no-header"
        dsh_dir.mkdir(parents=True)
        (dsh_dir / "session.jsonl").write_text(
            jsonl([
                {
                    "type": "user/message",
                    "seq": 1,
                    "time": 1798300001000,
                    "data": {
                        "id": "u0",
                        "role": "user",
                        "content": [{"type": "text", "text": "first row without session header"}],
                        "source": {"kind": "user"},
                    },
                },
                {
                    "type": "assistant/message",
                    "seq": 2,
                    "time": 1798300002000,
                    "data": {
                        "message": {
                            "id": "a0",
                            "role": "assistant",
                            "content": [{"type": "text", "text": "reply to headerless row 0"}],
                        }
                    },
                },
            ]),
            encoding="utf-8",
        )
        parsed = DshAdapter().parse_path(dsh_dir)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(
            [(e.role, e.session, e.content) for e in parsed.entries],
            [
                ("user", "sess-no-header", "first row without session header"),
                ("assistant", "sess-no-header", "reply to headerless row 0"),
            ],
        )

        # GenericDialogueAdapter must read with read_jsonl_text so bare CR is never split into 2 records.
        gen_cr = self.base / "generic_bare_cr.jsonl"
        gen_cr.write_bytes(
            (
                json.dumps({"timestamp": "2026-12-28T10:00:00", "role": "user", "content": "one"})
                + "\r"
                + json.dumps({"timestamp": "2026-12-28T10:00:01", "role": "user", "content": "two"})
                + "\n"
            ).encode("utf-8")
        )
        gen_res = GenericDialogueAdapter().parse_path(gen_cr)
        self.assertEqual(gen_res.entries, [])
        self.assertEqual(len(gen_res.errors), 1)

    def test_cli_to_utc_datetime_naive_local_and_concurrent_cursor_preservation(self) -> None:
        from unittest import mock
        from lever_secondbrain.capture import cursor as C

        naive = dt.datetime(2026, 12, 28, 12, 0, 0)
        expected_utc = naive.astimezone().astimezone(dt.timezone.utc)
        self.assertEqual(capture_cli._to_utc_datetime(naive), expected_utc)

        aware_plus8 = dt.datetime(2026, 12, 28, 12, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.assertEqual(
            capture_cli._to_utc_datetime(aware_plus8),
            dt.datetime(2026, 12, 28, 4, 0, 0, tzinfo=dt.timezone.utc),
        )

        # Simulate another adapter updating capture_cursor.json while run_adapter is mid-flight.
        src_a = self.base / "src_a.jsonl"
        src_b = self.base / "src_b.jsonl"
        src_a.write_text(
            jsonl([{"id": "ca-1", "timestamp": "2026-12-28T10:00:00", "role": "user", "content": "alpha"}]),
            encoding="utf-8",
        )
        src_b.write_text(
            jsonl([{"id": "cb-1", "timestamp": "2026-12-28T10:01:00", "role": "user", "content": "beta"}]),
            encoding="utf-8",
        )
        orig_append_entries = capture_cli.append_entries
        injected = {"done": False}

        def concurrent_writer_side_effect(*args, **kwargs):
            res = orig_append_entries(*args, **kwargs)
            if not injected["done"]:
                injected["done"] = True
                sig_b = C.file_signature(src_b)
                C.update_cursor(
                    self.root,
                    lambda st: C.mark_done(st, "codex", src_b, sig_b),
                    fail_on_corrupt=False,
                )
            return res

        with mock.patch.object(capture_cli, "append_entries", side_effect=concurrent_writer_side_effect):
            rep = capture_cli.run_adapter("dialogue", src_a, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["written"], 1)

        final_cursor = C.load_cursor(self.root)
        self.assertIn(C.cursor_key("dialogue", src_a), final_cursor["files"])
        self.assertIn(C.cursor_key("codex", src_b), final_cursor["files"])

    def test_sync_bare_cr_handling_write_packet_atomic_and_locked_ingest(self) -> None:
        from unittest import mock
        from lever_secondbrain.capture import sync as S

        incoming = self.root / ".runtime" / "incoming"
        edge_dir = incoming / "edge-1"

        # 1. write_packet_atomic writes cleanly without leaving temp files.
        ok_pkt = S.make_packet(
            machine_id="edge-1",
            content="lineA\u2028lineB",
            timestamp="2026-12-28T10:10:00",
            entry_id="sync-u2028-1",
        )
        ok_path = S.write_packet_atomic(
            edge_dir, "ok.jsonl", json.dumps(ok_pkt, ensure_ascii=False) + "\r\n"
        )
        self.assertTrue(ok_path.is_file())
        self.assertEqual([p.name for p in edge_dir.iterdir()], ["ok.jsonl"])

        # 2. Bare-CR packet must fail parsing and move to _failed/ rather than splitting into 2 records.
        cr_pkt_1 = S.make_packet(
            machine_id="edge-1", content="cr-one", timestamp="2026-12-28T10:11:00", entry_id="sync-cr-1"
        )
        cr_pkt_2 = S.make_packet(
            machine_id="edge-1", content="cr-two", timestamp="2026-12-28T10:12:00", entry_id="sync-cr-2"
        )
        cr_path = edge_dir / "bare_cr.jsonl"
        cr_path.write_bytes(
            (
                json.dumps(cr_pkt_1, ensure_ascii=False)
                + "\r"
                + json.dumps(cr_pkt_2, ensure_ascii=False)
                + "\n"
            ).encode("utf-8")
        )

        # 3. Vanished file before read must be skipped gracefully without aborting ingest.
        vanished_path = edge_dir / "vanished.jsonl"
        vanished_path.write_text("{}\n", encoding="utf-8")
        real_read_jsonl = S.read_jsonl_text

        def vanishing_read(path: Path) -> str:
            if path == vanished_path:
                vanished_path.unlink(missing_ok=True)
                raise FileNotFoundError(str(path))
            return real_read_jsonl(path)

        with mock.patch.object(S, "read_jsonl_text", side_effect=vanishing_read):
            rep = S.ingest_incoming(incoming, repo_root=self.root)

        self.assertTrue((self.root / ".runtime" / "locks" / "ingest.lock").exists())
        self.assertEqual(rep["written"], 1)
        self.assertEqual(rep["files_processed"], 1)
        self.assertEqual(rep["files_failed"], 1)
        self.assertTrue((incoming / "_processed" / "edge-1" / "ok.jsonl").is_file())
        self.assertTrue((incoming / "_failed" / "edge-1" / "bare_cr.jsonl").is_file())

        # 4. flush_outbox must also reject bare-CR packets instead of splitting them.
        outbox = self.root / ".runtime" / "outbox"
        out_edge = outbox / "edge-1"
        out_edge.mkdir(parents=True, exist_ok=True)
        (out_edge / "bad_cr.jsonl").write_bytes(
            (
                json.dumps(cr_pkt_1, ensure_ascii=False)
                + "\r"
                + json.dumps(cr_pkt_2, ensure_ascii=False)
                + "\n"
            ).encode("utf-8")
        )
        flush_rep = S.flush_outbox("http://127.0.0.1:9", None, outbox_dir=outbox, repo_root=self.root)
        self.assertFalse(flush_rep["ok"])
        self.assertEqual(flush_rep["failed_files"], 1)
        self.assertEqual(flush_rep["flushed_files"], 0)

    def test_integrity_reseal_reason_with_u2028_survives_verify_chain(self) -> None:
        from lever_secondbrain.capture import writer as W
        from lever_secondbrain.safeguards import integrity as IG

        res = W.append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 11, 0, 0),
                source="int-test",
                role="user",
                content="initial content",
                kind="dialogue",
                entry_id="int-1",
            ),
            repo_root=self.root,
        )
        init_rep = IG.init_integrity(self.root)
        self.assertTrue(init_rep["ok"])

        # Legitimate surgery edit followed by explicit RESEAL whose reason includes U+2028/U+2029.
        res.path.write_text(res.path.read_text(encoding="utf-8") + "\nsurgery note\n", encoding="utf-8")
        rel = res.path.relative_to(self.root / "vault" / "01-memory").as_posix()
        reason = "redaction line1\u2028line2\u2029done"
        reseal_rep = IG.reseal_paths(self.root, [rel], reason=reason)
        self.assertTrue(reseal_rep["ok"], reseal_rep)

        verify_rep = IG.verify_integrity(self.root)
        self.assertTrue(verify_rep["ok"], verify_rep)
        self.assertTrue(verify_rep["chain_ok"])
        self.assertEqual(verify_rep["chain_records"], 2)

    def test_capture_tick_sh_partial_error_fts_refresh_and_quiet_mode(self) -> None:
        import os
        import subprocess
        import sys

        if sys.platform == "win32":
            self.skipTest("capture_tick.sh is a POSIX bash script")

        good_file = self.base / "good_tick.jsonl"
        good_file.write_text(
            jsonl([{"id": "tick-1", "timestamp": "2026-12-28T10:00:00", "role": "user", "content": "tick partial fts"}]),
            encoding="utf-8",
        )
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "dialogue"\nsrc = {json.dumps(str(good_file))}\nsource = "good-src"\n\n'
            f'[[source]]\nadapter = "unknown_adapter_xyz"\nsrc = {json.dumps(str(good_file))}\n',
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["SB_REPO_ROOT"] = str(self.root)
        env["SB_PYTHON"] = sys.executable
        env["PYTHONPATH"] = str(REPO)
        env["SB_CAPTURE_QUIET"] = "1"
        env.pop("SB_SKIP_FTS_INDEX", None)

        proc = subprocess.run(
            ["/bin/bash", str(REPO / "scripts" / "capture_tick.sh")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        # Capture partial error exit code must be preserved, FTS5 index must still be created,
        # and SB_CAPTURE_QUIET=1 must suppress stdout while logging to capture_tick.log.
        self.assertNotEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertTrue((self.root / ".runtime" / "state" / "fts5.sqlite").is_file())
        log_text = (self.root / ".runtime" / "logs" / "capture_tick.log").read_text(encoding="utf-8")
        self.assertIn("fts_exit=0", log_text)

        # Default mode (SB_CAPTURE_QUIET unset / 0) prints JSON output to stdout.
        env_noisy = dict(env)
        env_noisy["SB_CAPTURE_QUIET"] = "0"
        cfg.write_text(
            f'[[source]]\nadapter = "dialogue"\nsrc = {json.dumps(str(good_file))}\nsource = "good-src"\n',
            encoding="utf-8",
        )
        proc2 = subprocess.run(
            ["/bin/bash", str(REPO / "scripts" / "capture_tick.sh")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_noisy,
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        parsed_out = json.loads(proc2.stdout)
        self.assertTrue(parsed_out["ok"])


if __name__ == "__main__":
    unittest.main()
