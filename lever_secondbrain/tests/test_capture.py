#!/usr/bin/env python3
"""Unit tests for SecondBrain v2 unified capture core."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture import CaptureEntry, append_entry, validate_file, validate_memory_dir


class CaptureCoreTests(unittest.TestCase):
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

    def test_dialogue_append_and_dedup(self) -> None:
        ts = dt.datetime(2026, 12, 25, 15, 45, 0)
        entry = CaptureEntry(
            timestamp=ts,
            source="demo-agent",
            role="user",
            content="First principles keep the capture core simple.",
            kind="dialogue",
            entry_id="20261225-154500-001",
        )
        r1 = append_entry(entry, repo_root=self.root)
        self.assertEqual(r1.status, "written")
        self.assertEqual(r1.path.name, "2026-12-25__demo-agent.md")

        r2 = append_entry(entry, repo_root=self.root)
        self.assertEqual(r2.status, "duplicate")

        report = validate_memory_dir(self.root / "vault" / "01-memory")
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.files_checked, 1)
        self.assertEqual(report.entries_checked, 1)

    def test_suppressed_ids_skip_previously_captured_entries(self) -> None:
        ts = dt.datetime(2026, 12, 25, 16, 0, 0)
        old = CaptureEntry(
            timestamp=ts, source="codex-mac", role="user", content="already captured",
            kind="dialogue", entry_id="codex-session-old",
        )
        fresh = CaptureEntry(
            timestamp=ts, source="codex-mac", role="assistant", content="new message",
            kind="dialogue", entry_id="codex-session-new",
        )
        (self.root / ".runtime" / "capture_suppressed_ids.txt").write_text(
            "# ids captured under the old label\ncodex-session-old\n\n", encoding="utf-8"
        )
        r1 = append_entry(old, repo_root=self.root)
        self.assertEqual(r1.status, "duplicate")
        self.assertFalse(r1.path.exists())
        r2 = append_entry(fresh, repo_root=self.root)
        self.assertEqual(r2.status, "written")
        self.assertEqual(r2.path.name, "2026-12-25__codex-mac.md")
        text = r2.path.read_text(encoding="utf-8")
        self.assertIn("codex-session-new", text)
        self.assertNotIn("codex-session-old", text)

    def test_note_and_legacy_import_append_only(self) -> None:
        e1 = CaptureEntry(
            timestamp=dt.datetime(2026, 12, 25, 9, 10, 0),
            source="quick-note",
            role="note",
            content="Morning reading thought.",
            kind="note",
        )
        e2 = CaptureEntry(
            timestamp=dt.datetime(2026, 12, 25, 10, 0, 0),
            source="legacy-journal",
            role="import",
            content="Imported historical journal paragraph.",
            kind="note",
            origin="old-notes/2025-05.md",
        )
        r1 = append_entry(e1, repo_root=self.root)
        r2 = append_entry(e2, repo_root=self.root)
        self.assertEqual(r1.status, "written")
        self.assertEqual(r2.status, "written")
        self.assertEqual(r1.path, r2.path)

        text = r1.path.read_text(encoding="utf-8")
        self.assertIn("Morning reading thought.", text)
        self.assertIn("Imported historical journal paragraph.", text)
        self.assertIn("origin: old-notes/2025-05.md", text)

        # Runtime cursor lives only under .runtime/cursors/, never inside vault/
        cursor_file = self.root / ".runtime" / "cursors" / "capture-state.json"
        self.assertTrue(cursor_file.is_file())
        state = json.loads(cursor_file.read_text(encoding="utf-8"))
        self.assertIn("quick-note", state)
        self.assertIn("legacy-journal", state)

        non_md = [p for p in (self.root / "vault").rglob("*") if p.is_file() and p.suffix != ".md"]
        self.assertEqual(non_md, [])

    def test_validator_catches_duplicate_id(self) -> None:
        bad = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-25__bad.md"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text(
            "---\nschema: sb-mem-v2\ndate: 2026-12-25\nsource: bad\n---\n\n"
            "## [10:00] user · id:dup-1\nhello\n\n"
            "## [10:01] user · id:dup-1\nagain\n",
            encoding="utf-8",
        )
        _, errs = validate_file(bad)
        self.assertTrue(any("duplicate entry id" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
