#!/usr/bin/env python3
"""Unit tests for DIY stream adapters and read-only lever_secondbrain/query core + CLI."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture import CaptureEntry, append_entry, validate_memory_dir
from lever_secondbrain.capture.adapters import ingest_from_adapter
from lever_secondbrain.capture.adapters.example_diy import DailyMetricAdapter
from lever_secondbrain.query import get_by_coordinate, list_by_date, search_memory


class DiyAndQueryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        repo_paths = Path(__file__).resolve().parents[1] / "paths.toml"
        shutil.copy2(repo_paths, self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_diy_stream_via_local_streams_toml_and_query(self) -> None:
        # User defines custom DIY streams locally without touching engine code
        (self.root / "vault" / "01-memory" / "streams.toml").write_text(
            '[streams]\nwellness = "health记录"\ndevice = "device日志"\n',
            encoding="utf-8",
        )

        adapter = DailyMetricAdapter(
            name="watch-sync",
            stream_kind="wellness",
            rows=[
                {
                    "timestamp": "2026-12-25T08:00:00",
                    "id": "wellness-20261225-01",
                    "summary": "Sleep 7.5h, resting HR 58 bpm.",
                    "origin": "export/2026-12-25.json",
                }
            ],
        )
        results = ingest_from_adapter(adapter, repo_root=self.root)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, "written")
        self.assertEqual(results[0].path.parent.name, "health记录")

        # Also write a dialogue entry on the same day
        r_chat = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 25, 16, 20, 0),
                source="demo-agent",
                role="user",
                content="Keep the query layer simple and read-only.",
                kind="dialogue",
                entry_id="chat-20261225-01",
            ),
            repo_root=self.root,
        )

        # Validator passes across both built-in and DIY streams
        report = validate_memory_dir(self.root / "vault" / "01-memory")
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.files_checked, 2)
        self.assertEqual(report.entries_checked, 2)

        # Query by date finds both streams automatically
        day_hits = list_by_date("2026-12-25", repo_root=self.root)
        self.assertEqual(len(day_hits), 2)

        # Keyword search finds DIY entry
        kw_hits = search_memory("resting HR", repo_root=self.root)
        self.assertEqual(len(kw_hits), 1)
        self.assertEqual(kw_hits[0].entry_id, "wellness-20261225-01")

        # Exact coordinate lookup works for both
        exact = get_by_coordinate(r_chat.coordinate, repo_root=self.root)
        self.assertIsNotNone(exact)
        assert exact is not None
        self.assertIn("read-only", exact.content)

        # CLI works end-to-end
        repo_cwd = Path(__file__).resolve().parents[2]
        out = subprocess.check_output(
            [
                sys.executable,
                "-m",
                "lever_secondbrain.query.cli",
                "--root",
                str(self.root),
                "get",
                results[0].coordinate,
            ],
            cwd=repo_cwd,
            text=True, encoding="utf-8", errors="replace",
        )
        parsed = json.loads(out)
        self.assertEqual(parsed["entry_id"], "wellness-20261225-01")
        self.assertEqual(parsed["role"], "record")


if __name__ == "__main__":
    unittest.main()
