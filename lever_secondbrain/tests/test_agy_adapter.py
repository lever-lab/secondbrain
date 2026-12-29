#!/usr/bin/env python3
"""Tests for the Google Antigravity (AGY) capture adapter.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.adapters.platforms.agy import AgyAdapter, unwrap_user_request
from lever_secondbrain.capture.cursor import cursor_key
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.query import reader
from lever_secondbrain.state import fts as F

REPO = Path(__file__).resolve().parents[2]
MAIN_CID = "11111111-aaaa-4bbb-8ccc-000000000001"
SUB_CID = "22222222-aaaa-4bbb-8ccc-000000000002"


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def wrap_user(body: str, *, local_time: str = "2026-12-26T19:42:49+08:00", settings: bool = False) -> str:
    text = (
        f"<USER_REQUEST>\n{body}\n</USER_REQUEST>\n"
        f"<ADDITIONAL_METADATA>\nThe current local time is: {local_time}.\n</ADDITIONAL_METADATA>"
    )
    if settings:
        text += "\n<USER_SETTINGS_CHANGE>\nThe user changed model setting.\n</USER_SETTINGS_CHANGE>"
    return text


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )


class AgyAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = (self.base / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.brain = self.base / "brain"
        self.brain.mkdir()
        self.cursor_file = self.root / ".runtime" / "capture_cursor.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_logs(
        self,
        cid: str,
        rows: list[dict],
        *,
        filename: str = "transcript_full.jsonl",
        extra: str = "",
    ) -> Path:
        logs_dir = self.brain / cid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        target = logs_dir / filename
        target.write_text(jsonl(rows) + extra, encoding="utf-8")
        return target

    def run_capture(self, *extra: str, src: Path | None = None) -> tuple[int, dict]:
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "run", "agy",
            "--src", str(src or self.brain), "--json", *extra,
        ])
        self.assertIn(proc.returncode, (0, 1, 2), proc.stderr)
        return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else {}

    def test_unwrap_user_request_preserves_inner_bytes_and_edge_cases(self) -> None:
        inner = (
            "保留中文标点、`inline code`、以及正文中的字面标签：\n"
            "- Literal </USER_REQUEST> inside user text\n"
            "- Literal <ADDITIONAL_METADATA> inside user text\n"
            "\n"
            "### 小标题\n"
            "```python\n"
            "print('ok')\n"
            "```"
        )
        wrapped = wrap_user(inner, settings=True)
        self.assertEqual(unwrap_user_request(wrapped).encode("utf-8"), inner.encode("utf-8"))

        plain = "Plain message without XML wrapper."
        self.assertEqual(unwrap_user_request(plain), plain)

        non_envelope = "<USER_REQUEST>\nhello\n</USER_REQUEST>\nextra user text outside tags"
        self.assertEqual(unwrap_user_request(non_envelope), non_envelope)

    def test_role_mapping_and_noise_filtering(self) -> None:
        self.write_logs(MAIN_CID, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                "content": wrap_user("user prompt with image"),
                "media": [{"mime_type": "image/png", "uri": "file:///tmp/synthetic.png"}],
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:02Z",
                "thinking": "PRIVATE_THINKING_SHOULD_NOT_APPEAR",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "GENERIC",
                "status": "DONE", "created_at": "2026-12-26T10:00:03Z",
                "exit_code": 0, "content": "GENERIC_TOOL_OUTPUT_NOISE",
            },
            {
                "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:04Z",
                "thinking": "MORE_THINKING_NOISE",
                "content": "Finished step check, proceeding to tests.",
                "tool_calls": [{"name": "update_steps", "args": {}}],
            },
            {
                "step_index": 4, "source": "SYSTEM", "type": "SYSTEM_MESSAGE",
                "status": "DONE", "created_at": "2026-12-26T10:00:05Z",
                "content": "SYSTEM_MESSAGE_NOISE",
            },
            {
                "step_index": 5, "source": "SYSTEM", "type": "ERROR_MESSAGE",
                "status": "DONE", "created_at": "2026-12-26T10:00:06Z",
                "error": "boom", "content": "ERROR_MESSAGE_NOISE",
            },
            {
                "step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "RUNNING", "created_at": "2026-12-26T10:00:07Z",
                "content": "IN_FLIGHT_STREAM_SHOULD_SKIP",
            },
            {
                "step_index": 7, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:08Z",
                "thinking": "FINAL_THINKING_NOISE",
                "content": "Final assistant reply.",
            },
        ])
        parsed = AgyAdapter().parse_path(self.brain)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(parsed.files_scanned, 1)
        self.assertEqual([e.role for e in parsed.entries], ["user", "record", "assistant"])
        self.assertEqual([e.content for e in parsed.entries], [
            "user prompt with image",
            "Finished step check, proceeding to tests.",
            "Final assistant reply.",
        ])
        self.assertEqual([e.entry_id for e in parsed.entries], [
            f"agy-{MAIN_CID}-step-0",
            f"agy-{MAIN_CID}-step-3",
            f"agy-{MAIN_CID}-step-7",
        ])
        joined = "\n".join(e.content for e in parsed.entries)
        for noise in (
            "PRIVATE_THINKING_SHOULD_NOT_APPEAR",
            "GENERIC_TOOL_OUTPUT_NOISE",
            "SYSTEM_MESSAGE_NOISE",
            "ERROR_MESSAGE_NOISE",
            "IN_FLIGHT_STREAM_SHOULD_SKIP",
            "ADDITIONAL_METADATA",
        ):
            self.assertNotIn(noise, joined)

    def test_consecutive_duplicate_user_input_deduped_and_later_repeat_kept(self) -> None:
        self.write_logs(MAIN_CID, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T11:42:43Z",
                "content": wrap_user("same prompt", local_time="2026-12-26T19:42:43+08:00", settings=True),
            },
            {
                "step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T11:42:49Z",
                "content": wrap_user("same prompt", local_time="2026-12-26T19:42:49+08:00"),
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T11:43:00Z",
                "content": "first reply",
            },
            {
                "step_index": 3, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T11:44:00Z",
                "content": wrap_user("same prompt", local_time="2026-12-26T19:44:00+08:00"),
            },
        ])
        parsed = AgyAdapter().parse_path(self.brain)
        self.assertEqual(parsed.errors, [])
        self.assertEqual([e.entry_id for e in parsed.entries], [
            f"agy-{MAIN_CID}-step-0",
            f"agy-{MAIN_CID}-step-2",
            f"agy-{MAIN_CID}-step-3",
        ])
        self.assertEqual([e.role for e in parsed.entries], ["user", "assistant", "user"])

    def test_directory_scan_uses_only_transcript_full_and_compact_truncation_errors(self) -> None:
        full_reply = "Long assistant body\n" + ("paragraph line\n" * 20) + "TAIL_VERBATIM_MARKER"
        rows_full = [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                "content": wrap_user("ask for long answer"),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:05Z",
                "content": full_reply,
            },
        ]
        rows_compact = [
            rows_full[0],
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:05Z",
                "content": "Long assistant body\n...(truncated)",
                "truncated_fields": ["content"],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "GENERIC",
                "status": "DONE", "created_at": "2026-12-26T10:00:06Z",
                "content": "generic truncated",
                "truncated_fields": ["content"],
            },
        ]
        self.write_logs(MAIN_CID, rows_full, filename="transcript_full.jsonl")
        compact_path = self.write_logs(MAIN_CID, rows_compact, filename="transcript.jsonl")
        chunk_dir = self.brain / MAIN_CID / ".system_generated" / "logs" / "chunks" / "transcript_full"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        (chunk_dir / "00000000.jsonl").write_text(jsonl(rows_full), encoding="utf-8")
        scratch = self.brain / MAIN_CID / "scratch"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "temp.jsonl").write_text(jsonl(rows_full), encoding="utf-8")

        parsed_dir = AgyAdapter().parse_path(self.brain)
        self.assertEqual(parsed_dir.errors, [])
        self.assertEqual(parsed_dir.files_scanned, 1)
        self.assertEqual(len(parsed_dir.entries), 2)
        self.assertEqual(parsed_dir.entries[1].content, full_reply)

        # Direct single-file scan on compact transcript.jsonl reports truncated content explicitly.
        parsed_compact = AgyAdapter().parse_path(compact_path)
        self.assertEqual(len(parsed_compact.entries), 1)
        self.assertEqual(len(parsed_compact.errors), 1)
        self.assertIn("truncated PLANNER_RESPONSE content", parsed_compact.errors[0])

    def test_subagent_skipped_and_cursor_incremental_behavior(self) -> None:
        main_file = self.write_logs(MAIN_CID, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                "content": wrap_user("turn 1 user"),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:05Z",
                "content": "turn 1 assistant",
            },
        ])
        sub_file = self.write_logs(SUB_CID, [
            {
                "step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE",
                "status": "DONE", "created_at": "2026-12-26T10:01:00Z",
                "content": "Subagent task prompt",
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:01:02Z",
                "tool_calls": [{"name": "send_message", "args": {"Message": "done"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:01:03Z",
                "content": "Subagent internal finish",
            },
        ])

        code1, rep1 = self.run_capture()
        self.assertEqual(code1, 0, rep1)
        self.assertEqual(rep1["files_scanned"], 2)
        self.assertEqual(rep1["files_skipped"], 0)
        self.assertEqual(rep1["written"], 2)
        self.assertEqual(rep1["sessions"], [MAIN_CID])
        cursor_state = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertIn(cursor_key("agy", main_file), cursor_state["files"])
        self.assertIn(cursor_key("agy", sub_file), cursor_state["files"])

        # Second run skips both main and subagent files via cursor.
        code2, rep2 = self.run_capture()
        self.assertEqual(code2, 0, rep2)
        self.assertEqual(rep2["files_scanned"], 0)
        self.assertEqual(rep2["files_skipped"], 2)
        self.assertEqual(rep2["written"], 0)

        # Appending a new turn re-scans only main_file and writes only the new entries.
        with main_file.open("a", encoding="utf-8") as handle:
            handle.write(jsonl([
                {
                    "step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                    "status": "DONE", "created_at": "2026-12-26T10:05:00Z",
                    "content": wrap_user("turn 2 user"),
                },
                {
                    "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "status": "DONE", "created_at": "2026-12-26T10:05:05Z",
                    "content": "turn 2 assistant",
                },
            ]))
        code3, rep3 = self.run_capture()
        self.assertEqual(code3, 0, rep3)
        self.assertEqual(rep3["files_scanned"], 1)
        self.assertEqual(rep3["files_skipped"], 1)
        self.assertEqual(rep3["written"], 2)
        self.assertEqual(rep3["duplicates"], 0)

        # Full rescan with --no-cursor is strictly idempotent.
        code4, rep4 = self.run_capture("--no-cursor")
        self.assertEqual(code4, 0, rep4)
        self.assertEqual(rep4["written"], 0)
        self.assertEqual(rep4["duplicates"], 4)

    def test_malformed_line_does_not_advance_cursor(self) -> None:
        bad_file = self.write_logs(
            MAIN_CID,
            [
                {
                    "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                    "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                    "content": wrap_user("valid before bad line"),
                },
            ],
            extra="{not valid json\n",
        )
        code, rep = self.run_capture()
        self.assertEqual(code, 1)
        self.assertEqual(rep["written"], 1)
        self.assertTrue(rep["errors"])
        if self.cursor_file.is_file():
            state = json.loads(self.cursor_file.read_text(encoding="utf-8"))
            self.assertNotIn(cursor_key("agy", bad_file), state["files"])

    def test_end_to_end_byte_for_byte_fidelity_and_role_filter(self) -> None:
        user_body = (
            "请核对以下 Markdown 原文：\n"
            "- 保留反引号 `python3 -m lever_secondbrain.capture.cli run agy`\n"
            "- 保留正文里的 </USER_REQUEST> 与 <ADDITIONAL_METADATA>\n"
            "\n"
            "### 用户分节\n"
            "结尾标记 AGY_USER_END。"
        )
        record_body = "已完成检查，下一步开始验证写入链路。"
        assistant_body = (
            "## 助手回复标题\n"
            "\n"
            "第一段：**加粗**、*斜体*、中英文混排 2026-12-26。\n"
            "\n"
            "```python\n"
            "def verify(s: str) -> str:\n"
            "    return s  # 逐字保真\n"
            "```\n"
            "\n"
            "最终标记 AGY_ASSISTANT_END。"
        )
        self.write_logs(MAIN_CID, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T11:00:00Z",
                "content": wrap_user(user_body, settings=True),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T11:00:05Z",
                "content": record_body,
                "tool_calls": [{"name": "update_steps", "args": {}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T11:00:10Z",
                "content": assistant_body,
            },
        ])

        code, rep = self.run_capture()
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["written"], 3)

        mdir = self.root / "vault" / "01-memory"
        vrep = validate_memory_dir(mdir)
        self.assertTrue(vrep.ok, vrep.errors)

        hits = {
            hit.entry_id: hit
            for md in sorted(mdir.rglob("*.md"))
            for hit in reader._parse_file(md, mdir)
        }
        expected = {
            f"agy-{MAIN_CID}-step-0": user_body,
            f"agy-{MAIN_CID}-step-1": record_body,
            f"agy-{MAIN_CID}-step-2": assistant_body,
        }
        for eid, original in expected.items():
            self.assertIn(eid, hits)
            fetched = reader.get_by_coordinate(hits[eid].coordinate, repo_root=self.root)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.session, MAIN_CID)
            self.assertTrue(fetched.ts)
            self.assertEqual(
                fetched.content.encode("utf-8"),
                original.encode("utf-8"),
            )

        # Query CLI --role user,assistant excludes record progress narration.
        proc = run_cli([
            "lever_secondbrain.query.cli", "--root", str(self.root), "session", MAIN_CID, "--role", "user,assistant",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        bilateral = json.loads(proc.stdout)
        self.assertEqual([h["role"] for h in bilateral], ["user", "assistant"])

        # FTS5 indexes and stores the full verbatim assistant body.
        indexed = F.index_memory(repo_root=self.root)
        self.assertEqual(indexed["entries_indexed"], 3)
        found = F.search("AGY_ASSISTANT_END", repo_root=self.root)
        self.assertEqual(found["count"], 1)
        coord = found["hits"][0]["coordinate"]
        conn = sqlite3.connect(str(F.db_path(self.root)))
        try:
            row = conn.execute("SELECT content FROM entries WHERE coordinate = ?", (coord,)).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0].encode("utf-8"), assistant_body.encode("utf-8"))

    def test_internal_workflow_child_skipped_and_human_sessions_preserved(self) -> None:
        wf_meta_cid = "33333333-aaaa-4bbb-8ccc-000000000003"
        wf_trunc_cid = "44444444-aaaa-4bbb-8ccc-000000000004"
        prog_cid = "55555555-aaaa-4bbb-8ccc-000000000005"
        short_cid = "66666666-aaaa-4bbb-8ccc-000000000006"

        # (a1) Internal workflow child WITH <ADDITIONAL_METADATA> calling `finish`.
        wf_meta_file = self.write_logs(wf_meta_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:00:00Z",
                "content": wrap_user("Analyze chunk 1/4 and call finish."),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:00:01Z",
                "tool_calls": [{"name": "finish", "args": {"result": "{}"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "GENERIC",
                "status": "DONE", "created_at": "2026-12-27T02:00:02Z",
                "content": "Task is complete.",
            },
        ])
        res_a1, off_a1, meta_a1 = AgyAdapter().parse_file_incremental(wf_meta_file)
        self.assertEqual(res_a1.errors, [])
        self.assertEqual(res_a1.files_scanned, 1)
        self.assertEqual(res_a1.ignored_files, 1)
        self.assertEqual(res_a1.entries, [])
        self.assertTrue(meta_a1["is_internal_workflow"])

        # (a2) Internal workflow child WITHOUT <ADDITIONAL_METADATA> (truncated content) calling `finish`.
        wf_trunc_file = self.write_logs(wf_trunc_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:01:00Z",
                "content": "<USER_REQUEST>\nAnalyze chunk 2/4...\n<truncated 1024 bytes>",
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:01:01Z",
                "tool_calls": [{"name": "finish", "args": {"result": "{}"}}],
            },
        ])
        res_a2, _, _ = AgyAdapter().parse_file_incremental(wf_trunc_file)
        self.assertEqual(res_a2.ignored_files, 1)
        self.assertEqual(res_a2.entries, [])

        # (b) Normal interactive chat mentioning the word "finish" in prose is preserved.
        normal_file = self.write_logs(MAIN_CID, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:02:00Z",
                "content": wrap_user("Explain what the finish tool does.", settings=True),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:02:02Z",
                "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:02:05Z",
                "content": "The finish tool returns structured output for internal children.",
            },
        ])
        res_b, _, meta_b = AgyAdapter().parse_file_incremental(normal_file)
        self.assertEqual(res_b.ignored_files, 0)
        self.assertEqual(len(res_b.entries), 2)
        self.assertFalse(meta_b["is_internal_workflow"])

        # (c) Short/minimal real user prompt (1 row, no metadata envelope) is preserved.
        short_file = self.write_logs(short_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:03:00Z",
                "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>",
            },
        ])
        res_c, _, _ = AgyAdapter().parse_file_incremental(short_file)
        self.assertEqual(res_c.ignored_files, 0)
        self.assertEqual([e.content for e in res_c.entries], ["hi"])

        # (d) Programmatic conversation (with metadata, no USER_SETTINGS_CHANGE, normal tools).
        prog_file = self.write_logs(prog_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:04:00Z",
                "content": wrap_user("Compile the execution spec.", settings=False),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:04:05Z",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:04:08Z",
                "content": "Spec compiled.",
            },
        ])
        res_d, _, _ = AgyAdapter().parse_file_incremental(prog_file)
        self.assertEqual(res_d.ignored_files, 0)
        self.assertEqual(len(res_d.entries), 2)

        # (e) Incremental parse offset safety: appending after `finish` stays ignored.
        with wf_meta_file.open("a", encoding="utf-8") as handle:
            handle.write(jsonl([
                {
                    "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "status": "DONE", "created_at": "2026-12-27T02:00:09Z",
                    "content": "Post-finish stray message.",
                },
            ]))
        res_e, off_e, meta_e = AgyAdapter().parse_file_incremental(
            wf_meta_file, start_offset=off_a1, prev_meta=meta_a1
        )
        self.assertEqual(res_e.ignored_files, 1)
        self.assertEqual(res_e.entries, [])
        # Already-flagged workflow children short-circuit and advance offset to EOF.
        self.assertEqual(off_e, wf_meta_file.stat().st_size)
        self.assertTrue(meta_e["is_internal_workflow"])

        # Empty tail read on ignored workflow file also keeps ignored_files=1.
        res_e2, off_e2, meta_e2 = AgyAdapter().parse_file_incremental(
            wf_meta_file, start_offset=off_e, prev_meta=meta_e
        )
        self.assertEqual(res_e2.ignored_files, 1)
        self.assertEqual(res_e2.entries, [])
        self.assertEqual(off_e2, off_e)
        self.assertTrue(meta_e2["is_internal_workflow"])

    def test_arbitrary_mcp_finish_tool_without_result_key_preserved(self) -> None:
        mcp_cid = "77777777-aaaa-4bbb-8ccc-000000000007"
        f = self.write_logs(mcp_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:10:00Z",
                "content": wrap_user("Close the remote checkout flow."),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:10:02Z",
                "tool_calls": [{"name": "finish", "args": {"stage": "checkout"}}],
            },
            {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:10:05Z",
                "content": "Checkout flow closed.",
            },
        ])
        res, _, meta = AgyAdapter().parse_file_incremental(f)
        self.assertEqual(res.ignored_files, 0)
        self.assertEqual([e.role for e in res.entries], ["user", "assistant"])
        self.assertFalse(meta["is_internal_workflow"])

        # Also accept JSON-encoded string args carrying "result".
        str_cid = "77777777-aaaa-4bbb-8ccc-000000000008"
        f_str = self.write_logs(str_cid, [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-27T02:11:00Z",
                "content": wrap_user("Analyze chunk string args."),
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-27T02:11:02Z",
                "tool_calls": [{"name": "finish", "args": '{"result": "{}"}'}],
            },
        ])
        res_str, _, meta_str = AgyAdapter().parse_file_incremental(f_str)
        self.assertEqual(res_str.ignored_files, 1)
        self.assertEqual(res_str.entries, [])
        self.assertTrue(meta_str["is_internal_workflow"])

    def test_prefix_by_prefix_workflow_child_never_leaks_with_db_and_wal_hold(self) -> None:
        import sqlite3

        def enc_varint(n: int) -> bytes:
            out = bytearray()
            while True:
                b = n & 0x7F
                n >>= 7
                out.append(b | (0x80 if n else 0))
                if not n:
                    return bytes(out)

        def field_bytes(num: int, data: bytes) -> bytes:
            return enc_varint((num << 3) | 2) + enc_varint(len(data)) + data

        agy_root = self.base / "agy_home"
        brain_dir = agy_root / "brain"
        presence_dir = agy_root / "presence"
        brain_dir.mkdir(parents=True)
        presence_dir.mkdir(parents=True)
        db_path = agy_root / "conversation_summaries.db"
        parent_uuid = "99999999-aaaa-4bbb-8ccc-000000000099"
        db_wf_cid = "88888888-aaaa-4bbb-8ccc-000000000001"
        sub_proto_cid = "88888888-aaaa-4bbb-8ccc-000000000002"
        wal_wf_cid = "88888888-aaaa-4bbb-8ccc-000000000003"
        human_cid = "88888888-aaaa-4bbb-8ccc-000000000004"

        wf_blob = field_bytes(17, field_bytes(12, field_bytes(1, field_bytes(1, parent_uuid.encode("utf-8")))))
        sub_blob = field_bytes(17, field_bytes(5, parent_uuid.encode("utf-8")))

        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id text PRIMARY KEY, parent_conversation_id text, "
            "nesting_depth integer, raw_summary blob)"
        )
        conn.execute("INSERT INTO conversation_summaries VALUES (?, '', 0, ?)", (db_wf_cid, wf_blob))
        conn.execute("INSERT INTO conversation_summaries VALUES (?, '', 0, ?)", (sub_proto_cid, sub_blob))
        conn.execute("INSERT INTO conversation_summaries VALUES (?, '', 0, ?)", (human_cid, b""))
        conn.commit()
        conn.close()

        def write_at(cid: str, rows: list[dict]) -> Path:
            p = brain_dir / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(jsonl(rows), encoding="utf-8")
            return p

        adapter = AgyAdapter(settle_seconds=180.0)
        step0 = {
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "status": "DONE", "created_at": "2026-12-27T02:20:00Z",
            "content": wrap_user("Analyze chunk 1/9."),
        }
        step1 = {
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "status": "DONE", "created_at": "2026-12-27T02:20:10Z",
            "content": "Working on chunk...",
            "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/x"}}],
        }
        step2 = {
            "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "status": "DONE", "created_at": "2026-12-27T02:22:30Z",
            "tool_calls": [{"name": "finish", "args": {"result": "{}"}}],
        }

        # Multi-turn DB-indexed workflow child (protobuf 17.12.1.1): 0 entries at EVERY tick.
        for prefix in ([step0], [step0, step1], [step0, step1, step2]):
            p = write_at(db_wf_cid, prefix)
            res, off, meta = adapter.parse_file_incremental(p)
            self.assertEqual(res.files_scanned, 1)
            self.assertEqual(res.ignored_files, 1)
            self.assertEqual(res.entries, [])
            self.assertEqual(off, p.stat().st_size)
            self.assertTrue(meta["is_internal_workflow"])

        # Protobuf 17.5 child skipped cleanly at Step 0 too.
        p_sub = write_at(sub_proto_cid, [step0])
        res_s, _, meta_s = adapter.parse_file_incremental(p_sub)
        self.assertEqual(res_s.ignored_files, 1)
        self.assertEqual(res_s.entries, [])
        self.assertTrue(meta_s["is_internal_workflow"])

        # Unindexed fresh transcript (WAL race, no presence lock): held back without advancing offset.
        p_wal = write_at(wal_wf_cid, [step0])
        res_w1, off_w1, meta_w1 = adapter.parse_file_incremental(p_wal)
        self.assertEqual(res_w1.files_scanned, 0)
        self.assertEqual(res_w1.ignored_files, 0)
        self.assertEqual(res_w1.entries, [])
        self.assertEqual(off_w1, 0)

        p_wal = write_at(wal_wf_cid, [step0, step1])
        res_w2, off_w2, _ = adapter.parse_file_incremental(p_wal, start_offset=off_w1, prev_meta=meta_w1)
        self.assertEqual(res_w2.files_scanned, 0)
        self.assertEqual(res_w2.entries, [])
        self.assertEqual(off_w2, 0)

        # Once DB indexes wal_wf_cid as child (WAL flushed), next tick ignores it immediately.
        conn = sqlite3.connect(str(db_path))
        conn.execute("INSERT INTO conversation_summaries VALUES (?, '', 0, ?)", (wal_wf_cid, wf_blob))
        conn.commit()
        conn.close()
        res_w3, _, meta_w3 = adapter.parse_file_incremental(p_wal, start_offset=off_w2, prev_meta=meta_w1)
        self.assertEqual(res_w3.files_scanned, 1)
        self.assertEqual(res_w3.ignored_files, 1)
        self.assertEqual(res_w3.entries, [])
        self.assertTrue(meta_w3["is_internal_workflow"])

        # Real human session in DB with presence lock is preserved immediately at Step 0.
        (presence_dir / f"{human_cid}.lock").write_text("", encoding="utf-8")
        p_h = write_at(human_cid, [step0])
        res_h, _, meta_h = adapter.parse_file_incremental(p_h)
        self.assertEqual(res_h.files_scanned, 1)
        self.assertEqual(res_h.ignored_files, 0)
        self.assertEqual(len(res_h.entries), 1)
        self.assertFalse(meta_h["is_internal_workflow"])

        # Unindexed human session WITH presence lock is NOT held back.
        fresh_human = "88888888-aaaa-4bbb-8ccc-000000000005"
        (presence_dir / f"{fresh_human}.lock").write_text("", encoding="utf-8")
        p_fh = write_at(fresh_human, [step0])
        res_fh, _, _ = adapter.parse_file_incremental(p_fh)
        self.assertEqual(res_fh.files_scanned, 1)
        self.assertEqual(len(res_fh.entries), 1)

    def test_sticky_workflow_flag_survives_corrupt_or_deleted_db_and_surfaces_error(self) -> None:
        import sqlite3

        agy_root = self.base / "agy_sticky"
        brain_dir = agy_root / "brain"
        brain_dir.mkdir(parents=True)
        db_path = agy_root / "conversation_summaries.db"
        child_cid = "aaaaaaaa-1111-4222-8333-000000000001"
        other_cid = "aaaaaaaa-1111-4222-8333-000000000002"

        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id text PRIMARY KEY, parent_conversation_id text, "
            "nesting_depth integer, raw_summary blob)"
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, 1, ?)",
            (child_cid, "bbbbbbbb-1111-4222-8333-000000000099", b""),
        )
        conn.commit()
        conn.close()

        def write_at(cid: str, rows: list[dict]) -> Path:
            p = brain_dir / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(jsonl(rows), encoding="utf-8")
            return p

        row0 = {
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "status": "DONE", "created_at": "2026-12-27T02:30:00Z",
            "content": wrap_user("Child without finish tool."),
        }
        row1 = {
            "step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "status": "DONE", "created_at": "2026-12-27T02:31:00Z",
            "content": wrap_user("Follow-up turn still in child."),
        }
        p_child = write_at(child_cid, [row0])
        adapter = AgyAdapter()
        res1, off1, meta1 = adapter.parse_file_incremental(p_child)
        self.assertEqual(res1.errors, [])
        self.assertEqual(res1.ignored_files, 1)
        self.assertEqual(res1.entries, [])
        self.assertEqual(off1, p_child.stat().st_size)
        self.assertTrue(meta1["is_internal_workflow"])

        # Append a new turn AND delete the DB: sticky meta must still ignore with saved offset AND start_offset=0.
        with p_child.open("a", encoding="utf-8") as fh:
            fh.write(jsonl([row1]))
        db_path.unlink()
        res2, off2, meta2 = adapter.parse_file_incremental(p_child, start_offset=off1, prev_meta=meta1)
        self.assertEqual(res2.errors, [])
        self.assertEqual(res2.ignored_files, 1)
        self.assertEqual(res2.entries, [])
        self.assertEqual(off2, p_child.stat().st_size)
        self.assertTrue(meta2["is_internal_workflow"])

        res3, off3, meta3 = adapter.parse_file_incremental(p_child, start_offset=0, prev_meta=meta1)
        self.assertEqual(res3.errors, [])
        self.assertEqual(res3.ignored_files, 1)
        self.assertEqual(res3.entries, [])
        self.assertEqual(off3, p_child.stat().st_size)
        self.assertTrue(meta3["is_internal_workflow"])

        # Corrupt DB: sticky child still ignored silently, while unclassified file surfaces error.
        db_path.write_text("not a sqlite database", encoding="utf-8")
        res4, _, meta4 = adapter.parse_file_incremental(p_child, start_offset=0, prev_meta=meta1)
        self.assertEqual(res4.errors, [])
        self.assertEqual(res4.ignored_files, 1)
        self.assertTrue(meta4["is_internal_workflow"])

        p_other = write_at(other_cid, [row0])
        res_bad, _, _ = adapter.parse_file_incremental(p_other)
        self.assertTrue(any("summary DB unreadable" in e for e in res_bad.errors), res_bad.errors)


if __name__ == "__main__":
    unittest.main()
