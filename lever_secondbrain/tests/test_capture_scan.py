#!/usr/bin/env python3
"""Offline tests for the Layer 03 capture-scan fallback."""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge import store as S

REPO = Path(__file__).resolve().parents[2]


class CaptureScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir()
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.kdir = self.root / "vault" / "02-spaces/cognition"
        self.incubator = self.kdir / "hypothesis-pool.md"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def add_entry(self, date: str, role: str, text: str, eid: str, hour: int = 9) -> str:
        ts = dt.datetime.fromisoformat(date + "T%02d:00:00" % hour)
        append_entry(CaptureEntry(timestamp=ts, source="agent-x", role=role, content=text,
                                  kind="dialogue" if role != "note" else "note",
                                  entry_id=eid), repo_root=self.root)
        for hit in S.all_memory(self.root, None):
            if hit.entry_id == eid:
                return hit.coordinate
        raise KeyError(eid)

    def items(self) -> list[dict]:
        if not self.incubator.is_file():
            return []
        _h, items = S.parse_items(self.incubator.read_text(encoding="utf-8"))
        return items

    def test_triggers_compounds_and_non_user_roles(self) -> None:
        date = "2026-12-25"
        valid = {
            "a": "记一下 durable idea alpha",
            "b": "留个念头 beta",
            "c": "先记下来 gamma",
            "d": "记到孵化池 delta",
            "e": "Please JOT THIS DOWN epsilon",
            "f": "note this down zeta",
            "g": "save this thought eta",
        }
        coords = {}
        for idx, (key, text) in enumerate(valid.items()):
            coords[key] = self.add_entry(date, "user", text, "u-" + key, hour=9 + idx)
        self.add_entry(date, "user", "请登记一下明天的会议", "u-register", hour=17)
        self.add_entry(date, "user", "标记一下这个文件", "u-mark", hour=18)
        self.add_entry(date, "assistant", "记一下 assistant reply", "a-1", hour=19)
        self.add_entry(date, "record", "记一下 record progress", "r-1", hour=20)
        self.add_entry(date, "note", "记一下 a note", "n-1", hour=21)

        rep = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(rep["scanned_dates"], [date])
        self.assertEqual(rep["user_entries_scanned"], 9)
        self.assertEqual(rep["matched"], 7)
        self.assertEqual(len(rep["captured"]), 7)
        self.assertEqual(rep["skipped_existing"], 0)
        self.assertEqual(rep["skipped_meta"], 0)
        self.assertEqual(rep["skipped_sensitive"], 0)
        self.assertFalse(rep["dry_run"])
        items = self.items()
        self.assertEqual(len(items), 7)
        sources = {src for item in items for src in item["sources"]}
        for coord in coords.values():
            self.assertIn(coord, sources)
        self.assertNotIn(self.coord_for("u-register"), sources)
        self.assertNotIn(self.coord_for("u-mark"), sources)

    def coord_for(self, eid: str) -> str:
        for hit in S.all_memory(self.root, None):
            if hit.entry_id == eid:
                return hit.coordinate
        raise KeyError(eid)

    def test_non_user_roles_only(self) -> None:
        date = "2026-12-25"
        self.add_entry(date, "assistant", "记一下 assistant only", "a-only", hour=9)
        self.add_entry(date, "record", "note this down record only", "r-only", hour=10)
        self.add_entry(date, "note", "save this thought note only", "n-only", hour=11)
        rep = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(rep["user_entries_scanned"], 0)
        self.assertEqual(rep["matched"], 0)
        self.assertEqual(rep["captured"], [])
        self.assertEqual(self.items(), [])

    def test_quoted_meta_and_pasted_instructions_skipped(self) -> None:
        date = "2026-12-25"
        self.add_entry(date, "user", "他说「记一下」只是个例子", "q1", hour=9)
        self.add_entry(date, "user", '请把 "note this down" 当作文档示例', "q2", hour=10)
        self.add_entry(date, "user", "`save this thought`", "q3", hour=11)
        pasted = ("AGENTS.md instructions " + ("filler text " * 140) + " 记一下 this is config")
        self.add_entry(date, "user", pasted, "q4", hour=12)
        rep = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(rep["user_entries_scanned"], 4)
        self.assertEqual(rep["skipped_meta"], 4)
        self.assertEqual(rep["captured"], [])
        self.assertEqual(self.items(), [])

    def test_dry_run_writes_nothing_and_idempotent(self) -> None:
        date = "2026-12-25"
        coord = self.add_entry(date, "user", "记一下 idempotent thought", "idem", hour=9)
        dry = K.capture_scan(date=date, repo_root=self.root, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["matched"], 1)
        self.assertEqual(dry["captured"], [])
        self.assertEqual(dry.get("would_capture"), [{"coordinate": coord}])
        self.assertFalse(self.kdir.exists())
        self.assertEqual(self.items(), [])

        first = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(len(first["captured"]), 1)
        self.assertEqual(first["captured"][0]["coordinate"], coord)
        self.assertEqual(len(self.items()), 1)

        second = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(second["captured"], [])
        self.assertEqual(second["skipped_existing"], 1)
        self.assertEqual(len(self.items()), 1)

    def test_removed_item_not_readded_when_coordinate_in_feedback(self) -> None:
        date = "2026-12-25"
        coord = self.add_entry(date, "user", "记一下 removable thought", "rem", hour=9)
        first = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(len(first["captured"]), 1)
        item_id = first["captured"][0]["id"]
        K.remove_item(item_id, "not durable", repo_root=self.root)
        self.assertEqual(self.items(), [])
        feedback = S.read(S.feedback_path(self.kdir, "en"))
        self.assertIn(coord, feedback)

        again = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(again["captured"], [])
        self.assertEqual(again["skipped_existing"], 1)
        self.assertEqual(self.items(), [])

    def test_sensitive_thought_is_skipped(self) -> None:
        date = "2026-12-25"
        self.add_entry(date, "user", "记一下 call me at 13800138000", "sens", hour=9)
        rep = K.capture_scan(date=date, repo_root=self.root)
        self.assertEqual(rep["matched"], 1)
        self.assertEqual(rep["captured"], [])
        self.assertEqual(rep["skipped_sensitive"], 1)
        self.assertEqual(self.items(), [])

    def test_days_window_ending_at_end(self) -> None:
        self.add_entry("2026-12-24", "user", "记一下 day one", "d1", hour=9)
        self.add_entry("2026-12-25", "user", "note this down day two", "d2", hour=9)
        rep = K.capture_scan(days=2, end="2026-12-25", repo_root=self.root)
        self.assertEqual(rep["scanned_dates"], ["2026-12-24", "2026-12-25"])
        self.assertEqual(rep["user_entries_scanned"], 2)
        self.assertEqual(len(rep["captured"]), 2)


if __name__ == "__main__":
    unittest.main()
