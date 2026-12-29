#!/usr/bin/env python3
"""Offline tests for the multi-scale personal timeline and upgraded views builder.

All fixtures are synthetic and fully anonymized. Pure ASCII source (localized
Chinese strings use \\uXXXX escapes).
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.views import builder as B
from lever_secondbrain.views import cli as VCLI
from lever_secondbrain.views import timeline as T

REPO = Path(__file__).resolve().parents[2]


def _make_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "evolution-log.md").write_text("- baseline initialized\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    return root


def _add_entry(
    root: Path,
    when: dt.datetime,
    role: str,
    content: str,
    entry_id: str,
    *,
    source: str = "agent-x",
    kind: str = "dialogue",
    stream_dir: str | None = None,
) -> str:
    res = append_entry(
        CaptureEntry(
            timestamp=when,
            source=source,
            role=role,  # type: ignore[arg-type]
            content=content,
            kind=kind,
            entry_id=entry_id,
            stream_dir=stream_dir,
        ),
        repo_root=root,
    )
    return res.coordinate


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = VCLI.main(argv)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


class TimelineBuilderIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_view_roles_includes_note_and_skips_record_from_llm_prompt(self) -> None:
        self.assertEqual(B.VIEW_ROLES, {"user", "assistant", "note"})
        c_user = _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "review timeline design", "u1")
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 2), "assistant", "looks solid", "a1")
        c_note = _add_entry(
            self.root,
            dt.datetime(2026, 12, 25, 10, 15),
            "note",
            "quick memo: shipped draft checklist",
            "n1",
            source="apple-notes",
            kind="note",
        )
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 25, 7, 30),
            "record",
            "sleep_hours=7.5 steps=8600",
            "r1",
            source="wearable",
            kind="health",
            stream_dir="health",
        )

        calls: list[tuple[str, str]] = []

        def fake_llm(system: str, user: str) -> str:
            calls.append((system, user))
            return json.dumps({
                "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 10:15",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- timeline shipped",
                "timeline_events": [
                    {
                        "level": "major",
                        "domain": "#Engineering",
                        "summary": "Approved timeline architecture\nwith co-axial metrics",
                        "coordinates": [c_user],
                        "assets": ["asset://2026/12/spec.pdf", "http://bad.example/ignore.pdf"],
                    },
                    {
                        "level": "unknown-level",
                        "domain": "  life!! ",
                        "summary": "Jotted draft checklist in notes",
                        "coordinates": [c_note],
                    },
                    {
                        "level": "normal",
                        "domain": "work",
                        "summary": "   \n  ",
                        "coordinates": [c_user],
                    },
                ],
            })

        report = B.build_views("2026-12-25", repo_root=self.root, llm=fake_llm)
        self.assertTrue(report["ok"])
        self.assertEqual(report["entries_used"], 3)
        self.assertEqual(report["role_counts"]["note"], 1)
        self.assertEqual(report["role_counts"]["record"], 1)
        self.assertEqual(report["timeline_events_written"], 2)
        self.assertIn("timeline", report["outputs"])

        # Prompt contains note entry, excludes raw record entry, and mentions default domain tags.
        prompt = calls[0][1]
        self.assertIn("quick memo: shipped draft checklist", prompt)
        self.assertNotIn("sleep_hours=7.5", prompt)
        self.assertIn("engineering", prompt)
        self.assertIn("timeline_events", calls[0][0])

        ypath = Path(report["outputs"]["timeline"])
        self.assertTrue(ypath.is_file())
        text = ypath.read_text(encoding="utf-8")
        self.assertIn("## 2026-12", text)
        self.assertIn("### 2026-W52", text)
        self.assertIn("> Metrics (2026-W52): health/wearable (1 record: sleep_hours 7.5, steps 8600)", text)
        self.assertIn(
            f"- 2026-12-25 [major] [#engineering] Approved timeline architecture with co-axial metrics "
            f"\u00b7 `{c_user}` \u00b7 `asset://2026/12/spec.pdf`",
            text,
        )
        self.assertNotIn("http://bad.example/ignore.pdf", text)
        self.assertIn(
            f"- 2026-12-25 [normal] [#life] Jotted draft checklist in notes \u00b7 `{c_note}`",
            text,
        )

    def test_backward_compat_three_key_llm_response(self) -> None:
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "hello", "u1")

        def legacy_three_key_llm(system: str, user: str) -> str:
            return json.dumps({
                "daily": "# Daily digest 2026-12-25",
                "event_index": "# Event index",
                "hot_memory": "# Hot memory",
            })

        report = B.build_views("2026-12-25", repo_root=self.root, llm=legacy_three_key_llm)
        self.assertTrue(report["ok"])
        self.assertEqual(report["timeline_events_written"], 0)
        # No empty year file should be created when no events exist and file did not exist.
        self.assertFalse(Path(report["outputs"]["timeline"]).exists())

    def test_custom_domain_tags_mapping_from_views_toml(self) -> None:
        (self.root / ".runtime").mkdir(parents=True, exist_ok=True)
        (self.root / ".runtime" / "views.toml").write_text(
            '[views.domain_tags]\n'
            'engineering = "\u5de5\u7a0b"\n'
            'health = "\u5065\u5eb7"\n'
            'life = "\u751f\u6d3b"\n',
            encoding="utf-8",
        )
        c_u = _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "shipped", "u1")
        calls: list[tuple[str, str]] = []

        def fake_llm(system: str, user: str) -> str:
            calls.append((system, user))
            return json.dumps({
                "daily": "# Daily",
                "event_index": "# Index",
                "hot_memory": "# Hot",
                "timeline_events": [
                    {
                        "level": "major",
                        "domain": "engineering",
                        "summary": "Released v2",
                        "coordinates": [c_u],
                    }
                ],
            })

        report = B.build_views("2026-12-25", repo_root=self.root, lang="zh", llm=fake_llm)
        self.assertIn("\u5de5\u7a0b", calls[0][1])
        text = Path(report["outputs"]["timeline"]).read_text(encoding="utf-8")
        self.assertIn("[\u91cd\u8981] [#\u5de5\u7a0b] Released v2", text)

        # Querying by English alias "engineering" still matches mapped Chinese tag.
        q = T.query_timeline(repo_root=self.root, domains=["engineering"])
        self.assertEqual(q["count"], 1)
        self.assertEqual(q["events"][0]["domain"], "\u5de5\u7a0b")


class TimelineCoreBehaviorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_idempotent_upsert_update_clear_and_cross_month_ordering(self) -> None:
        # Insert out of chronological order across months.
        T.upsert_day_events(
            "2026-03-10",
            [{"level": "normal", "domain": "work", "summary": "March task", "coordinates": ["dialogue/2026-03-10.md#u1"]}],
            repo_root=self.root,
        )
        T.upsert_day_events(
            "2026-01-15",
            [{"level": "major", "domain": "engineering", "summary": "January launch", "coordinates": ["dialogue/2026-01-15.md#u1"]}],
            repo_root=self.root,
        )
        # Repeat identical upsert for 2026-01-15 twice -> zero duplicates.
        for _ in range(2):
            res = T.upsert_day_events(
                "2026-01-15",
                [{"level": "major", "domain": "engineering", "summary": "January launch", "coordinates": ["dialogue/2026-01-15.md#u1"]}],
                repo_root=self.root,
            )
            self.assertEqual(res["written"], 1)

        ypath = self.root / "vault" / "02-spaces" / "state" / "timeline" / "2026.md"
        text = ypath.read_text(encoding="utf-8")
        self.assertEqual(text.count("January launch"), 1)
        self.assertEqual(text.count("March task"), 1)
        self.assertLess(text.index("## 2026-01"), text.index("## 2026-03"))

        # Update 2026-01-15 to a revised summary -> replaces only that date, preserves March.
        T.upsert_day_events(
            "2026-01-15",
            [{"level": "major", "domain": "engineering", "summary": "January launch v2", "coordinates": ["dialogue/2026-01-15.md#u2"]}],
            repo_root=self.root,
        )
        text2 = ypath.read_text(encoding="utf-8")
        self.assertNotIn("January launch \u00b7", text2)
        self.assertIn("January launch v2", text2)
        self.assertIn("March task", text2)

        # Clear 2026-01-15 -> cleanly removes old lines and empty month/week headings while keeping March.
        res_clear = T.upsert_day_events("2026-01-15", [], repo_root=self.root)
        self.assertEqual(res_clear["removed"], 1)
        self.assertEqual(res_clear["written"], 0)
        text3 = ypath.read_text(encoding="utf-8")
        self.assertNotIn("2026-01-15", text3)
        self.assertNotIn("## 2026-01", text3)
        self.assertIn("## 2026-03", text3)
        self.assertIn("March task", text3)

    def test_cross_year_iso_week_routes_strictly_by_gregorian_year(self) -> None:
        # 2025-12-29 is Monday of ISO week 2026-W01 -> MUST live in 2025.md under ## 2025-12 / ### 2026-W01.
        r1 = T.upsert_day_events(
            "2025-12-29",
            [{"level": "major", "domain": "life", "summary": "Year-end milestone", "coordinates": ["dialogue/2025-12-29.md#u1"]}],
            repo_root=self.root,
        )
        # 2026-01-01 is Thursday of ISO week 2026-W01 -> MUST live in 2026.md under ## 2026-01 / ### 2026-W01.
        r2 = T.upsert_day_events(
            "2026-01-01",
            [{"level": "normal", "domain": "life", "summary": "New year plan", "coordinates": ["dialogue/2026-01-01.md#u1"]}],
            repo_root=self.root,
        )
        # 2027-01-01 is Friday of ISO week 2026-W53 -> MUST live in 2027.md under ## 2027-01 / ### 2026-W53.
        r3 = T.upsert_day_events(
            "2027-01-01",
            [{"level": "major", "domain": "work", "summary": "Kickoff 2027", "coordinates": ["dialogue/2027-01-01.md#u1"]}],
            repo_root=self.root,
        )
        # Also add 2027-01-05 (2027-W01) to verify 2026-W53 sorts BEFORE 2027-W01 inside ## 2027-01.
        T.upsert_day_events(
            "2027-01-05",
            [{"level": "normal", "domain": "work", "summary": "First full week", "coordinates": ["dialogue/2027-01-05.md#u1"]}],
            repo_root=self.root,
        )

        self.assertEqual(Path(r1["path"]).name, "2025.md")
        self.assertEqual(Path(r2["path"]).name, "2026.md")
        self.assertEqual(Path(r3["path"]).name, "2027.md")

        t2025 = Path(r1["path"]).read_text(encoding="utf-8")
        self.assertIn("## 2025-12", t2025)
        self.assertIn("### 2026-W01", t2025)
        self.assertIn("2025-12-29", t2025)

        t2027 = Path(r3["path"]).read_text(encoding="utf-8")
        self.assertIn("## 2027-01", t2027)
        self.assertLess(t2027.index("### 2026-W53"), t2027.index("### 2027-W01"))

        q_all = T.query_timeline(repo_root=self.root)
        self.assertEqual([e["date"] for e in q_all["events"]], ["2025-12-29", "2026-01-01", "2027-01-01", "2027-01-05"])

    def test_bilingual_rendering_parsing_and_localized_daily_dir_safety(self) -> None:
        vault = self.base / "zh-vault"
        (vault / "01-\u8bb0\u5fc6\u5c42").mkdir(parents=True)
        vdir = vault / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001"
        vdir.mkdir(parents=True)
        (self.root / ".runtime").mkdir(exist_ok=True)
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "vault"\nmemory = "vault/01-\u8bb0\u5fc6\u5c42"\n'
            'views = "vault/02-\u4e0a\u5c42\u7a7a\u95f4/\u4e8b\u5b9e\u4e0e\u72b6\u6001"\n'
            'changelog = "vault/\u6f14\u8fdb\u65e5\u5fd7.md"\n',
            encoding="utf-8",
        )

        # Write timeline BEFORE daily folder exists -> creates \u65f6\u95f4\u8f74/2026.md.
        res = T.upsert_day_events(
            "2026-12-25",
            [
                {
                    "level": "major",
                    "domain": "\u5de5\u7a0b",
                    "summary": "\u4fee\u590d `foo` \u6a21\u5757\u4e0a\u7ebf",
                    "coordinates": ["\u5bf9\u8bdd/2026-12-25.md#u1"],
                    "assets": ["asset://2026/12/report.pdf"],
                }
            ],
            repo_root=self.root,
            vault=vault,
        )
        ypath = Path(res["path"])
        self.assertEqual(ypath.parent.name, "\u65f6\u95f4\u8f74")
        self.assertEqual(ypath.name, "2026.md")

        # Critical regression guard: daily_dir(vdir) MUST NOT return \u65f6\u95f4\u8f74!
        self.assertEqual(B.daily_dir(vdir).name, "\u6bcf\u65e5\u4e8b\u8bb0")

        # Round-trip parse normalizes inline backticks to single quotes and preserves coordinates and assets.
        parsed, _ = T.parse_timeline_file(ypath)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].level, "major")
        self.assertEqual(parsed[0].domain, "\u5de5\u7a0b")
        self.assertEqual(parsed[0].summary, "\u4fee\u590d 'foo' \u6a21\u5757\u4e0a\u7ebf")
        self.assertEqual(parsed[0].coordinates, ("\u5bf9\u8bdd/2026-12-25.md#u1",))
        self.assertEqual(parsed[0].assets, ("asset://2026/12/report.pdf",))

        # Localized milestones rollup writes \u65f6\u95f4\u8f74/\u5927\u4e8b\u8bb0.md.
        roll = T.rebuild_milestones(repo_root=self.root, vault=vault)
        self.assertTrue(roll["written"])
        self.assertEqual(roll["milestones_count"], 1)
        mpath = Path(roll["output"])
        self.assertEqual(mpath.name, "\u5927\u4e8b\u8bb0.md")
        mtext = mpath.read_text(encoding="utf-8")
        self.assertIn("# \u5927\u4e8b\u8bb0", mtext)
        self.assertIn("[\u91cd\u8981] [#\u5de5\u7a0b]", mtext)

    def test_rebuild_milestones_dry_run_empty_and_filtering(self) -> None:
        # Empty vault -> exits smoothly with 0 milestones and creates no files.
        empty_roll = T.rebuild_milestones(repo_root=self.root)
        self.assertTrue(empty_roll["ok"])
        self.assertEqual(empty_roll["years_scanned"], [])
        self.assertEqual(empty_roll["milestones_count"], 0)
        self.assertFalse(empty_roll["written"])
        self.assertFalse(Path(empty_roll["output"]).exists())

        # Populate 2 years with mixed major + normal events.
        T.upsert_day_events(
            "2025-11-01",
            [
                {"level": "major", "domain": "work", "summary": "Opened studio", "coordinates": ["dialogue/2025-11-01.md#u1"]},
                {"level": "normal", "domain": "life", "summary": "Bought desk", "coordinates": ["notes/2025-11-01.md#n1"]},
            ],
            repo_root=self.root,
        )
        T.upsert_day_events(
            "2026-06-15",
            [
                {"level": "major", "domain": "engineering", "summary": "Shipped v1", "coordinates": ["dialogue/2026-06-15.md#u1"]},
                {"level": "normal", "domain": "health", "summary": "Routine checkup", "coordinates": ["notes/2026-06-15.md#n1"]},
            ],
            repo_root=self.root,
        )

        # Dry run writes nothing.
        dry = T.rebuild_milestones(repo_root=self.root, dry_run=True)
        self.assertEqual(dry["milestones_count"], 2)
        self.assertFalse(dry["written"])
        self.assertFalse(Path(dry["output"]).exists())

        # Real run writes milestones.md with ONLY major events ordered by year/month.
        real = T.rebuild_milestones(repo_root=self.root)
        self.assertTrue(real["written"])
        self.assertEqual(real["years_scanned"], ["2025", "2026"])
        self.assertEqual(real["milestones_count"], 2)
        mtext = Path(real["output"]).read_text(encoding="utf-8")
        self.assertIn("Opened studio", mtext)
        self.assertIn("Shipped v1", mtext)
        self.assertNotIn("Bought desk", mtext)
        self.assertNotIn("Routine checkup", mtext)
        self.assertLess(mtext.index("## 2025"), mtext.index("## 2026"))

    def test_query_timeline_filters_and_with_metrics_overlay(self) -> None:
        # Write 01-memory record entries across two dates in 2026-W52.
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 24, 7, 15),
            "record",
            "sleep_hours: 7.0h, deep_sleep: 1.6h, steps: 8000",
            "r1",
            source="sleep-ring",
            kind="health",
            stream_dir="health",
        )
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 25, 7, 20),
            "record",
            "sleep_hours: 8.0h, deep_sleep: 2.0h, steps: 10000",
            "r2",
            source="sleep-ring",
            kind="health",
            stream_dir="health",
        )
        # Also a user entry to ensure record overlay does NOT pick up user role.
        _add_entry(self.root, dt.datetime(2026, 12, 25, 10, 0), "user", "steps: 999999", "u1")

        T.upsert_day_events(
            "2026-12-24",
            [{"level": "normal", "domain": "health", "summary": "Evening jog 5km", "coordinates": ["notes/2026-12-24.md#n1"]}],
            repo_root=self.root,
        )
        T.upsert_day_events(
            "2026-12-25",
            [
                {"level": "major", "domain": "engineering", "summary": "Completed W7B", "coordinates": ["dialogue/2026-12-25.md#u1"]},
                {"level": "normal", "domain": "finance", "summary": "Reviewed annual budget", "coordinates": ["notes/2026-12-25.md#n2"]},
            ],
            repo_root=self.root,
        )

        # Filter by domain (with and without #) + level + date window.
        q1 = T.query_timeline(
            repo_root=self.root,
            date_from="2026-12-24",
            date_to="2026-12-25",
            domains=["#engineering", "finance"],
        )
        self.assertEqual(q1["count"], 2)
        self.assertIsNone(q1["metrics"])

        q2 = T.query_timeline(repo_root=self.root, year=2026, level="major")
        self.assertEqual(q2["count"], 1)
        self.assertEqual(q2["events"][0]["summary"], "Completed W7B")

        # Overlay co-axial objective metrics without polluting events list.
        q3 = T.query_timeline(
            repo_root=self.root,
            date_from="2026-12-24",
            date_to="2026-12-25",
            domains=["engineering"],
            with_metrics=True,
        )
        self.assertEqual(q3["count"], 1)
        self.assertIsNotNone(q3["metrics"])
        self.assertEqual(q3["metrics"]["total_records"], 2)
        wk = q3["metrics"]["by_week"][0]
        self.assertEqual(wk["iso_week"], "2026-W52")
        self.assertEqual(wk["count"], 2)
        agg = wk["aggregates"]["health/sleep-ring"]
        self.assertEqual(agg["sleep_hours"]["avg"], 7.5)
        self.assertEqual(agg["steps"]["avg"], 9000.0)
        # Ensure user entry "steps: 999999" was NOT included in record metrics.
        self.assertEqual(agg["steps"]["max"], 10000.0)

        md = T.format_timeline_markdown(q3)
        self.assertIn("> Metrics (2026-W52):", md)
        self.assertIn("Completed W7B", md)

    def test_round_trip_backticks_in_summary_and_coords_byte_identical(self) -> None:
        # 7B-B2 regression: summaries ending with ` \u00b7 \`v2.1\` ` or containing inline backticks,
        # plus coordinates/assets containing internal backticks, must survive re-read + unrelated upsert
        # completely byte-identical.
        res1 = T.upsert_day_events(
            "2026-04-10",
            [
                {
                    "level": "major",
                    "domain": "engineering",
                    "summary": "Shipped release \u00b7 `v2.1`",
                    "coordinates": ["dialogue/2026-04-10`weird`.md#u1"],
                    "assets": ["asset://2026/04/re`port`.pdf"],
                },
                {
                    "level": "normal",
                    "domain": "work",
                    "summary": "Updated `config.toml` and `cli.py` \u00b7 `tag`",
                    "coordinates": ["notes/2026-04-10.md#n1"],
                },
            ],
            repo_root=self.root,
        )
        ypath = Path(res1["path"])
        text_before = ypath.read_text(encoding="utf-8")
        # Derived-file header warns that manual edits will be overwritten on rebuild.
        self.assertIn("manual edits will be overwritten on rebuild", text_before.splitlines()[0])

        lines_before = [ln for ln in text_before.splitlines() if ln.startswith("- 2026-04-10 ")]
        self.assertEqual(len(lines_before), 2)

        parsed_before, _ = T.parse_timeline_file(ypath)
        self.assertEqual(parsed_before[0].summary, "Shipped release \u00b7 'v2.1'")
        self.assertEqual(parsed_before[0].coordinates, ("dialogue/2026-04-10weird.md#u1",))
        self.assertEqual(parsed_before[0].assets, ("asset://2026/04/report.pdf",))
        self.assertEqual(parsed_before[1].summary, "Updated 'config.toml' and 'cli.py' \u00b7 'tag'")
        self.assertEqual(parsed_before[1].coordinates, ("notes/2026-04-10.md#n1",))

        # Upsert a DIFFERENT date in the same year -> triggers full parse + re-render of 2026.md.
        T.upsert_day_events(
            "2026-05-01",
            [{"level": "normal", "domain": "life", "summary": "May day hike", "coordinates": ["notes/2026-05-01.md#n1"]}],
            repo_root=self.root,
        )
        text_after = ypath.read_text(encoding="utf-8")
        lines_after = [ln for ln in text_after.splitlines() if ln.startswith("- 2026-04-10 ")]
        self.assertEqual(lines_after, lines_before)

    def test_lang_detection_on_non_ascii_parent_path_and_views_toml(self) -> None:
        # Parent directory is Chinese while leaf `vdir.name` is ASCII ("state").
        zh_parent_vdir = self.root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "state"
        zh_parent_vdir.mkdir(parents=True, exist_ok=True)
        self.assertEqual(T.detect_timeline_lang(zh_parent_vdir, repo_root=self.root), "zh")
        self.assertEqual(B.detect_lang(zh_parent_vdir, None, repo_root=self.root), "zh")
        self.assertEqual(T.timeline_dir(zh_parent_vdir, repo_root=self.root).name, T.TIMELINE_DIR_ZH)

        # Explicit `lang = "zh"` in .runtime/views.toml overrides pure-ASCII path.
        en_vdir = self.root / "vault" / "02-spaces" / "state"
        (self.root / ".runtime").mkdir(parents=True, exist_ok=True)
        (self.root / ".runtime" / "views.toml").write_text('[views]\nlang = "zh"\n', encoding="utf-8")
        self.assertEqual(T.detect_timeline_lang(en_vdir, repo_root=self.root), "zh")
        self.assertEqual(B.detect_lang(en_vdir, None, repo_root=self.root), "zh")
        self.assertEqual(T.timeline_dir(en_vdir, repo_root=self.root).name, T.TIMELINE_DIR_ZH)
        # Explicit request still takes precedence over views.toml.
        self.assertEqual(T.detect_timeline_lang(en_vdir, "en", repo_root=self.root), "en")
        self.assertEqual(B.detect_lang(en_vdir, "en", repo_root=self.root), "en")


class TimelineCLITests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cli_timeline_and_rollup_empty_and_populated(self) -> None:
        # Empty vault: both subcommands exit 0 smoothly.
        code, out, err = _run_cli(["--root", str(self.root), "timeline", "--with-metrics", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["metrics"]["total_records"], 0)

        code_r, out_r, err_r = _run_cli(["--root", str(self.root), "rollup-milestones", "--json"])
        self.assertEqual(code_r, 0, err_r)
        rep = json.loads(out_r)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["milestones_count"], 0)
        self.assertFalse(rep["written"])

        # Add one major event and one record, verify CLI markdown + JSON outputs.
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 26, 7, 0),
            "record",
            "sleep_hours=7.8",
            "r1",
            source="tracker",
            kind="health",
            stream_dir="health",
        )
        T.upsert_day_events(
            "2026-12-26",
            [{"level": "major", "domain": "learning", "summary": "Finished book notes", "coordinates": ["notes/2026-12-26.md#n1"]}],
            repo_root=self.root,
        )

        code_m, out_m, err_m = _run_cli([
            "--root", str(self.root),
            "timeline", "--year", "2026", "--domain", "#learning", "--level", "major", "--with-metrics",
        ])
        self.assertEqual(code_m, 0, err_m)
        self.assertIn("Finished book notes", out_m)
        self.assertIn("sleep_hours 7.8", out_m)

        code_ru, out_ru, err_ru = _run_cli(["--root", str(self.root), "rollup-milestones", "--json"])
        self.assertEqual(code_ru, 0, err_ru)
        rep2 = json.loads(out_ru)
        self.assertEqual(rep2["milestones_count"], 1)
        self.assertTrue(rep2["written"])

        # Invalid date exits 1 with clean error message.
        code_bad, _, err_bad = _run_cli(["--root", str(self.root), "timeline", "--from", "not-a-date"])
        self.assertEqual(code_bad, 1)
        self.assertIn("ERROR:", err_bad)

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_monthly_sh_runs_rollup_milestones_cleanly_without_year_files(self) -> None:
        # Copy minimal scripts + engine into temp repo to execute monthly.sh in isolation.
        shutil.copytree(REPO / "scripts", self.root / "scripts")
        shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "vault" / "02-spaces" / "safeguards").mkdir(parents=True, exist_ok=True)
        (self.root / "vault" / "02-spaces" / "safeguards" / "review-ledger.md").write_text("# Ledger\n", encoding="utf-8")
        (self.root / "vault" / "02-spaces" / "safeguards" / "safeguard-checklist.md").write_text("# Checklist\n", encoding="utf-8")

        env = dict(
            PATH="/usr/bin:/bin:/usr/local/bin",
            SB_REPO_ROOT=str(self.root),
            SB_PYTHON=sys.executable,
            PYTHONPATH=str(self.root),
        )
        proc = subprocess.run(
            ["/bin/bash", str(self.root / "scripts" / "jobs" / "monthly.sh")],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn('"milestones_count": 0', proc.stdout)
        status_file = self.root / ".runtime" / "state" / "jobs_status.json"
        self.assertTrue(status_file.is_file())
        status = json.loads(status_file.read_text(encoding="utf-8"))
        self.assertEqual(status["jobs"]["rollup-milestones"]["status"], "ok")

    def test_dialogue_record_narration_excluded_from_weekly_metrics(self) -> None:
        # Agent tool-call narration logged as role=record under dialogue/ must not pollute weekly metrics.
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 27, 10, 0),
            "record",
            "Checked session: 774, MAX_ENTRY_CHARS=2000, entries_dropped: 0",
            "drec1",
            source="agy",
            kind="dialogue",
        )
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 27, 10, 5),
            "record",
            "localized narration: 42",
            "drec2",
            source="agy",
            kind="dialogue",
            stream_dir="\u5bf9\u8bdd",
        )
        self.assertIsNone(T.build_week_metrics_line("2026-W52", self.root))
        overlay_empty = T.collect_metrics_overlay(self.root, date_from="2026-12-21", date_to="2026-12-27")
        self.assertEqual(overlay_empty["total_records"], 0)

        # Upsert over a pre-existing stale dialogue metrics blockquote should clear it cleanly.
        ypath = self.root / "vault" / "02-spaces" / "state" / "timeline" / "2026.md"
        ypath.parent.mkdir(parents=True, exist_ok=True)
        ypath.write_text(
            "# Timeline 2026\n\n## 2026-12\n\n### 2026-W52\n"
            "> Metrics (2026-W52): dialogue/agy (1 record: MAX_ENTRY_CHARS 2000)\n"
            "- 2026-12-27 [normal] [#engineering] Old event \u00b7 `dialogue/2026-12-27__agy.md#u1`\n",
            encoding="utf-8",
        )
        T.upsert_day_events(
            "2026-12-27",
            [{"level": "normal", "domain": "engineering", "summary": "Clean event", "coordinates": ["dialogue/2026-12-27__agy.md#u1"]}],
            repo_root=self.root,
        )
        cleaned_text = ypath.read_text(encoding="utf-8")
        self.assertNotIn("MAX_ENTRY_CHARS", cleaned_text)
        self.assertNotIn("> Metrics (2026-W52):", cleaned_text)

        # Genuine objective-stream record entries still aggregate normally.
        _add_entry(
            self.root,
            dt.datetime(2026, 12, 27, 7, 30),
            "record",
            "sleep_hours=7.5 steps=9000",
            "hrec1",
            source="wearable",
            kind="health",
            stream_dir="health",
        )
        line = T.build_week_metrics_line("2026-W52", self.root)
        self.assertIsNotNone(line)
        self.assertIn("health/wearable", line or "")
        self.assertIn("sleep_hours 7.5", line or "")
        self.assertNotIn("dialogue/agy", line or "")


if __name__ == "__main__":
    unittest.main()
