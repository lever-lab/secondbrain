#!/usr/bin/env python3
"""Offline tests for the derived 02-spaces/state builder (mocked model).

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.views.builder import ViewsError, build_views, daily_dir, hot_path, index_path, views_dir

REPO = Path(__file__).resolve().parents[2]


def fake_llm_factory(calls: list, hot_lines: int = 5):
    def fake(system: str, user: str) -> str:
        calls.append((system, user))
        hot = "# Hot\n" + "\n".join(f"- line {i}" for i in range(hot_lines - 1))
        return "```json\n" + json.dumps({
            "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 09:03",
            "event_index": "# Event index\n\n| Event | Status |",
            "hot_memory": hot,
        }) + "\n```"
    return fake


class ViewsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces/state").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        (self.root / "vault" / "evolution-log.md").write_text("- account renamed to new-name\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
        base = dt.datetime(2026, 12, 25, 9, 0)
        rows = [
            ("user", "please do the thing", "u1"),
            ("assistant", "proposal: do it this way", "a1"),
            ("record", "RECORD_NOISE_PROGRESS", "r1"),
            ("user", "agreed " + "x" * 3000, "u2"),
        ]
        for i, (role, text, eid) in enumerate(rows):
            append_entry(
                CaptureEntry(timestamp=base + dt.timedelta(minutes=i), source="agent-x", role=role,  # type: ignore[arg-type]
                             content=text, kind="dialogue", entry_id=eid),
                repo_root=self.root,
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_english_layout_with_mock(self) -> None:
        calls: list = []
        report = build_views("2026-12-25", repo_root=self.root, llm=fake_llm_factory(calls))
        self.assertTrue(report["ok"])
        self.assertEqual(report["lang"], "en")
        self.assertEqual(report["entries_used"], 3)
        self.assertEqual(report["cutoff"], "2026-12-25 09:03")
        prompt = calls[0][1]
        self.assertNotIn("RECORD_NOISE_PROGRESS", prompt)
        self.assertIn("proposal: do it this way", prompt)
        self.assertIn("account renamed to new-name", prompt)
        self.assertIn("trimmed", prompt)
        self.assertIn("u2", prompt)
        vdir = self.root / "vault" / "02-spaces/state"
        daily = vdir / "daily" / "2026-12-25.md"
        self.assertTrue(daily.is_file())
        self.assertIn("cutoff: 2026-12-25 09:03", daily.read_text(encoding="utf-8"))
        self.assertTrue((vdir / "event-index.md").is_file())
        self.assertTrue((vdir / "hot-memory.md").is_file())
        self.assertIn("evolution-log.md", report["fact_files"])

    def test_dry_run_writes_nothing(self) -> None:
        def boom(system: str, user: str) -> str:
            raise AssertionError("model must not be called in dry run")

        report = build_views("2026-12-25", repo_root=self.root, dry_run=True, llm=boom)
        self.assertTrue(report["dry_run"])
        self.assertFalse((self.root / "vault" / "02-spaces/state" / "event-index.md").exists())

    def test_localized_layout_and_vault_override(self) -> None:
        vault = Path(self.tmp.name) / "private-vault"
        shutil.copytree(self.root / "vault", vault)
        (self.root / ".runtime").mkdir(exist_ok=True)
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "vault"\nmemory = "vault/01-\u8bb0\u5fc6\u5c42"\n'
            'views = "vault/02-上层空间/事实与状态"\nchangelog = "vault/\u6f14\u8fdb\u65e5\u5fd7.md"\n',
            encoding="utf-8",
        )
        (vault / "01-\u8bb0\u5fc6\u5c42").mkdir()
        shutil.move(str(vault / "01-memory" / "dialogue"), str(vault / "01-\u8bb0\u5fc6\u5c42" / "dialogue")) \
            if (vault / "01-memory" / "dialogue").is_dir() else None
        (vault / "02-上层空间/事实与状态" / "\u6bcf\u65e5\u4e8b\u8bb0").mkdir(parents=True)
        (vault / "\u6f14\u8fdb\u65e5\u5fd7.md").write_text("- localized fact\n", encoding="utf-8")
        calls: list = []
        report = build_views("2026-12-25", repo_root=self.root, vault=vault, llm=fake_llm_factory(calls))
        self.assertEqual(report["lang"], "zh")
        self.assertEqual(report["entries_used"], 3)
        self.assertIn("localized fact", calls[0][1])
        vdir = vault / "02-上层空间/事实与状态"
        self.assertTrue((vdir / "\u6bcf\u65e5\u4e8b\u8bb0" / "2026-12-25.md").is_file())
        self.assertTrue((vdir / "\u4e8b\u4ef6\u603b\u68c0\u7d22\u8868.md").is_file())
        self.assertTrue((vdir / "\u70ed\u8bb0\u5fc6\u5361.md").is_file())

    def test_extra_fact_file_and_long_hot_card_retry(self) -> None:
        extra = Path(self.tmp.name) / "inventory.md"
        extra.write_text("server provisioned\n", encoding="utf-8")
        calls: list = []
        report = build_views("2026-12-25", repo_root=self.root, fact_files=[str(extra)], llm=fake_llm_factory(calls, hot_lines=50))
        self.assertEqual(len(calls), 2)
        self.assertIn("server provisioned", calls[0][1])
        self.assertIn("hot_memory_lines", report)

    def test_bad_model_output_raises(self) -> None:
        with self.assertRaises(ViewsError):
            build_views("2026-12-25", repo_root=self.root, llm=lambda s, u: "not json")
        with self.assertRaises(ViewsError):
            build_views("25-12-2026", repo_root=self.root, dry_run=True)

    def test_existing_template_daily_folder_is_reused(self) -> None:
        vdir = self.root / "vault" / "02-spaces/state"
        (vdir / "daily-events").mkdir()
        self.assertEqual(daily_dir(vdir).name, "daily-events")
        self.assertEqual(index_path(views_dir(self.root)).name, "event-index.md")
        self.assertEqual(hot_path(views_dir(self.root)).name, "hot-memory.md")


if __name__ == "__main__":
    unittest.main()
