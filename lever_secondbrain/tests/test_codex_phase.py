#!/usr/bin/env python3
"""Codex rollout phase mapping tests (commentary -> record)."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.adapters.platforms.codex import CodexAdapter
from lever_secondbrain.capture.writer import append_entry

REPO = Path(__file__).resolve().parents[2]


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


class CodexPhaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.session = "0193aaaa-1111-7222-8333-444455556666"
        self.src = self.base / ("rollout-2026-12-25T10-00-00-" + self.session + ".jsonl")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_rollout(self) -> None:
        rows = [
            {"timestamp": "2026-12-25T02:00:00Z", "type": "session_meta",
             "payload": {"id": self.session}},
            {"timestamp": "2026-12-25T02:00:01Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "user question"}]}},
            {"timestamp": "2026-12-25T02:00:02Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant", "phase": "commentary",
                         "content": [{"type": "output_text", "text": "intermediate progress"}]}},
            {"timestamp": "2026-12-25T02:00:03Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                         "content": [{"type": "output_text", "text": "final reply"}]}},
            {"timestamp": "2026-12-25T02:00:04Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": "plain assistant reply"}]}},
        ]
        self.src.write_text(jsonl(rows), encoding="utf-8")

    def test_commentary_maps_to_record_other_roles_unchanged(self) -> None:
        self.write_rollout()
        result = CodexAdapter().parse_path(self.src)
        self.assertEqual(result.errors, [])
        self.assertEqual([e.role for e in result.entries],
                         ["user", "record", "assistant", "assistant"])
        self.assertEqual([e.content for e in result.entries], [
            "user question",
            "intermediate progress",
            "final reply",
            "plain assistant reply",
        ])
        self.assertEqual(len({e.entry_id for e in result.entries}), 4)

    def test_commentary_writes_as_record_idempotently(self) -> None:
        self.write_rollout()
        first = CodexAdapter().parse_path(self.src)
        for entry in first.entries:
            self.assertEqual(append_entry(entry, repo_root=self.root).status, "written")
        second = CodexAdapter().parse_path(self.src)
        for entry in second.entries:
            self.assertEqual(append_entry(entry, repo_root=self.root).status, "duplicate")
        memory = self.root / "vault" / "01-memory"
        text = (memory / "dialogue" / "2026-12-25__codex.md").read_text(encoding="utf-8")
        self.assertIn("] record \u00b7 id:", text)
        self.assertIn("intermediate progress", text)


if __name__ == "__main__":
    unittest.main()
