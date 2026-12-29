#!/usr/bin/env python3
"""Tests for --role filtering in the read-only query CLI.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.query.reader import parse_roles

REPO = Path(__file__).resolve().parents[2]


class RoleFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        base = dt.datetime(2026, 12, 25, 9, 0)
        rows = [
            ("user", "shared keyword from person", "u1"),
            ("assistant", "shared keyword reply", "a1"),
            ("record", "shared keyword progress noise", "r1"),
            ("user", "second person line", "u2"),
            ("assistant", "second reply", "a2"),
        ]
        for i, (role, text, eid) in enumerate(rows):
            append_entry(
                CaptureEntry(
                    timestamp=base + dt.timedelta(minutes=i),
                    source="agent-x",
                    role=role,  # type: ignore[arg-type]
                    content=text,
                    kind="dialogue",
                    entry_id=eid,
                    session="sess-1",
                ),
                repo_root=self.root,
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.query.cli", "--root", str(self.root), *args],
            cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )

    def roles(self, *args: str) -> list[str]:
        proc = self.cli(*args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [h["role"] for h in json.loads(proc.stdout)]

    def test_parse_roles(self) -> None:
        self.assertIsNone(parse_roles(None))
        self.assertIsNone(parse_roles("all"))
        self.assertEqual(parse_roles("user"), {"user"})
        self.assertEqual(parse_roles("user, assistant"), {"user", "assistant"})
        with self.assertRaises(ValueError):
            parse_roles("robot")

    def test_date_role_filters(self) -> None:
        self.assertEqual(self.roles("date", "2026-12-25"), ["user", "assistant", "record", "user", "assistant"])
        self.assertEqual(self.roles("date", "2026-12-25", "--role", "all"), ["user", "assistant", "record", "user", "assistant"])
        self.assertEqual(self.roles("date", "2026-12-25", "--role", "user"), ["user", "user"])
        bilateral = self.roles("date", "2026-12-25", "--role", "user,assistant")
        self.assertEqual(bilateral, ["user", "assistant", "user", "assistant"])
        self.assertNotIn("record", bilateral)

    def test_search_role_filter(self) -> None:
        self.assertEqual(sorted(self.roles("search", "shared keyword")), ["assistant", "record", "user"])
        self.assertEqual(self.roles("search", "shared keyword", "--role", "user"), ["user"])
        self.assertEqual(sorted(self.roles("search", "shared keyword", "--role", "user,assistant")), ["assistant", "user"])

    def test_session_role_filter(self) -> None:
        self.assertEqual(self.roles("session", "sess-1", "--role", "user,assistant"), ["user", "assistant", "user", "assistant"])
        proc = self.cli("sessions", "--date", "2026-12-25", "--role", "user")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)[0]["entries"], 2)

    def test_unknown_role_exits_2(self) -> None:
        proc = self.cli("date", "2026-12-25", "--role", "robot")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown role", proc.stderr)


if __name__ == "__main__":
    unittest.main()
