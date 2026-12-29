#!/usr/bin/env python3
"""Unit tests for Wave 7A: Apple Notes snapshot-diff adapter and Phase 6 polish items.

All fixtures are synthetic, pure ASCII where applicable, and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture import writer as capture_writer
from lever_secondbrain.capture.adapters.platforms import apple_notes as AN
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import CaptureEntry, append_entries
from lever_secondbrain.knowledge import consolidate as C
from lever_secondbrain.knowledge import store as S
from lever_secondbrain.query import reader as query_reader
from lever_secondbrain.runtime import health as H

REPO = Path(__file__).resolve().parents[2]


def _make_temp_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class AppleNotesAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_temp_repo(self.base)
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_fixture(self, notes: list[dict], name: str = "notes.json") -> Path:
        path = self.base / name
        path.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_registry_and_virtual_uri_handling(self) -> None:
        adapter = capture_registry.get_adapter("apple_notes")
        self.assertEqual(adapter.name, "apple_notes")
        self.assertEqual(adapter.default_source, "apple-notes")
        self.assertEqual(capture_registry.adapter_source_kind(adapter), "snapshot_diff")

        listed = {item["name"]: item for item in capture_registry.list_adapters()}
        self.assertEqual(listed["apple_notes"]["source_kind"], "snapshot_diff")
        self.assertEqual(listed["apple_notes"]["default_source"], "apple-notes")

        self.assertTrue(AN.is_apple_notes_local_uri("apple-notes://local"))
        self.assertTrue(AN.is_apple_notes_local_uri(Path("apple-notes://local")))
        self.assertEqual(AN.canonical_apple_notes_uri(Path("apple-notes://local")), "apple-notes://local")
        self.assertFalse(AN.is_apple_notes_local_uri(self.base / "notes.json"))

    def test_privacy_hard_deny_guardrails_cannot_be_overridden(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "n-locked",
                "title": "Secret Locked",
                "folder": "Ideas",
                "plaintext": "TOP_SECRET_LOCKED_CONTENT",
                "modified_at": "2026-12-27T09:00:00+08:00",
                "password_protected": True,
            },
            {
                "id": "n-locked-str",
                "title": "Secret Locked String",
                "folder": "Ideas",
                "plaintext": "TOP_SECRET_LOCKED_STR",
                "modified_at": "2026-12-27T09:01:00+08:00",
                "password_protected": "true",
            },
            {
                "id": "n-trash-en",
                "title": "Deleted EN",
                "folder": "Recently Deleted",
                "plaintext": "DELETED_EN_BODY",
                "modified_at": "2026-12-27T09:02:00+08:00",
            },
            {
                "id": "n-trash-zh",
                "title": "Deleted ZH",
                "folder": "\u6700\u8fd1\u5220\u9664",
                "plaintext": "DELETED_ZH_BODY",
                "modified_at": "2026-12-27T09:03:00+08:00",
            },
            {
                "id": "n-prot-1",
                "title": "Personal Record",
                "folder": "\u6211\u7684\u8bb0\u5f55",
                "plaintext": "PROTECTED_BODY_1",
                "modified_at": "2026-12-27T09:04:00+08:00",
            },
            {
                "id": "n-prot-2",
                "title": "Nested Backup",
                "folder": "Archive/\u5907\u4efd",
                "plaintext": "PROTECTED_BODY_2",
                "modified_at": "2026-12-27T09:05:00+08:00",
            },
            {
                "id": "n-stop-title",
                "title": "Draft AI-STOP note",
                "folder": "Ideas",
                "plaintext": "STOP_TITLE_BODY",
                "modified_at": "2026-12-27T09:06:00+08:00",
            },
            {
                "id": "n-stop-html-comment",
                "title": "Hidden Stop Comment",
                "folder": "Ideas",
                "plaintext": "",
                "body": "<!-- ai-stop --><p>STOP_HTML_BODY</p>",
                "modified_at": "2026-12-27T09:07:00+08:00",
            },
            {
                "id": "n-stop-zh",
                "title": "Normal Title",
                "folder": "Ideas",
                "plaintext": "Contains \u7981\u6b62\u8bfb\u53d6 marker inside body",
                "modified_at": "2026-12-27T09:08:00+08:00",
            },
            {
                "id": "n-stop-folder",
                "title": "In Stop Folder",
                "folder": "Private ai-stop",
                "plaintext": "STOP_FOLDER_BODY",
                "modified_at": "2026-12-27T09:09:00+08:00",
            },
            {
                "id": "n-safe",
                "title": "Allowed Note",
                "folder": "Ideas",
                "plaintext": "Allowed Note\nThis safe note should be captured.",
                "modified_at": "2026-12-27T09:10:00+08:00",
                "password_protected": False,
            },
        ])

        # Even if protected folders are explicitly listed in include_folders, they MUST stay blocked.
        rep = capture_cli.run_adapter(
            "apple_notes",
            fixture,
            repo_root=self.root,
            include_folders=[
                "Ideas",
                "Recently Deleted",
                "\u6700\u8fd1\u5220\u9664",
                "\u6211\u7684\u8bb0\u5f55",
                "Archive/\u5907\u4efd",
                "Private ai-stop",
            ],
        )
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["parsed"], 1)
        self.assertEqual(rep["written"], 1)

        note_file = self.memory / "notes" / "2026-12-27.md"
        text = note_file.read_text(encoding="utf-8")
        self.assertIn("This safe note should be captured.", text)
        for leaked in (
            "TOP_SECRET_LOCKED_CONTENT",
            "TOP_SECRET_LOCKED_STR",
            "DELETED_EN_BODY",
            "DELETED_ZH_BODY",
            "PROTECTED_BODY_1",
            "PROTECTED_BODY_2",
            "STOP_TITLE_BODY",
            "STOP_HTML_BODY",
            "STOP_FOLDER_BODY",
            "\u7981\u6b62\u8bfb\u53d6",
            "Secret Locked",
        ):
            self.assertNotIn(leaked, text)
            snap_text = AN.snapshot_cursor_path(self.root).read_text(encoding="utf-8")
            self.assertNotIn(leaked, snap_text)
        self.assertTrue(validate_memory_dir(self.memory).ok)

    def test_blacklist_and_whitelist_folder_filtering(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "f1",
                "title": "Idea One",
                "folder": "Ideas",
                "plaintext": "Idea body",
                "modified_at": "2026-12-27T10:00:00+08:00",
            },
            {
                "id": "f2",
                "title": "Work Item",
                "folder": "Work Archive",
                "plaintext": "Work body",
                "modified_at": "2026-12-27T10:01:00+08:00",
            },
            {
                "id": "f3",
                "title": "Reading Note",
                "folder": "Reading",
                "plaintext": "Reading body",
                "modified_at": "2026-12-27T10:02:00+08:00",
            },
        ])
        adapter = AN.AppleNotesAdapter()

        # Default (no include/exclude) -> all 3 notes captured.
        all_res = adapter.parse_path(fixture)
        self.assertEqual(len(all_res.entries), 3)

        # Blacklist (case-insensitive & whitespace-trimmed) -> excludes Work Archive.
        bl_res = adapter.parse_path(fixture, exclude_folders=["  work archive  "])
        self.assertEqual([e.session for e in bl_res.entries], ["Ideas", "Reading"])

        # Whitelist + Blacklist -> whitelist applied first, then blacklist subtracted.
        both_res = adapter.parse_path(
            fixture,
            include_folders=["ideas", "work archive"],
            exclude_folders=["Work Archive"],
        )
        self.assertEqual([e.session for e in both_res.entries], ["Ideas"])

    def test_html_cleaning_and_attachment_placeholders(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "html-1",
                "title": "Architecture Sketch",
                "folder": "Design",
                "plaintext": "",
                "body": (
                    "<div><h1>Architecture Sketch</h1></div>"
                    "<div><br></div>"
                    "<p>Keep&nbsp;storage &amp; <b>sync</b> simple.</p>"
                    "<ul><li>Read only</li><li>Snapshot diff</li></ul>"
                    "<style>body { color: red; }</style>"
                    "<script>alert('x')</script>"
                ),
                "modified_at": "2026-12-27T11:30:00+08:00",
                "attachments": [{"name": "diagram.png"}, "notes.pdf"],
            },
            {
                "id": "html-2",
                "title": "Standalone Heading",
                "folder": "Design",
                "plaintext": "",
                "body": "<p>Body without repeating heading.</p>",
                "modified_at": "2026-12-27T11:35:00+08:00",
            },
        ])

        rep = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["written"], 2)
        self.assertTrue(validate_memory_dir(self.memory).ok)

        hits = query_reader.list_by_date("2026-12-27", repo_root=self.root)
        self.assertEqual(len(hits), 2)
        first = hits[0].content
        self.assertIn("Architecture Sketch", first)
        self.assertEqual(first.count("Architecture Sketch"), 1)
        self.assertIn("Keep storage & sync simple.", first)
        self.assertIn("- Read only", first)
        self.assertIn("- Snapshot diff", first)
        self.assertIn("[attachments: diagram.png, notes.pdf]", first)
        for bad in ("<div>", "<p>", "<b>", "<script>", "alert(", "color: red", "&amp;"):
            self.assertNotIn(bad, first)

        second = hits[1].content
        self.assertIn("Standalone Heading", second)
        self.assertIn("Body without repeating heading.", second)

    def test_snapshot_diff_dedup_no_cursor_idempotency_and_dry_run(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "note-alpha",
                "title": "Alpha",
                "folder": "Journal",
                "plaintext": "Alpha\nInitial thought one.",
                "modified_at": "2026-12-27T08:00:00+08:00",
            },
            {
                "id": "note-beta",
                "title": "Beta",
                "folder": "Journal",
                "plaintext": "Beta\nStable reference note.",
                "modified_at": "2026-12-27T08:05:00+08:00",
            },
        ])

        expected_ts_alpha = dt.datetime.fromisoformat("2026-12-27T08:00:00+08:00").astimezone()
        expected_date = expected_ts_alpha.strftime("%Y-%m-%d")

        # 0. dry_run MUST NOT write vault files or create snapshot cursor.
        dry = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, dry_run=True)
        self.assertTrue(dry["ok"], dry)
        self.assertEqual(dry["parsed"], 2)
        self.assertEqual(dry["written"], 0)
        self.assertFalse(AN.snapshot_cursor_path(self.root).exists())
        self.assertFalse((self.memory / "notes" / f"{expected_date}.md").exists())

        # 1. Round 1 writes both notes and commits snapshot cursor atomically.
        r1 = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, use_cursor=True)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["written"], 2)
        self.assertTrue(AN.snapshot_cursor_path(self.root).is_file())

        note_text_r1 = (self.memory / "notes" / f"{expected_date}.md").read_text(encoding="utf-8")
        expected_id_alpha = AN.deterministic_entry_id(
            "note-alpha", AN._content_sha256("Alpha\nInitial thought one.")
        )
        self.assertIn(f"id:{expected_id_alpha}", note_text_r1)
        self.assertIn("source: apple-notes", note_text_r1)
        self.assertIn("session: Journal", note_text_r1)
        self.assertIn(f"ts: {expected_ts_alpha.isoformat(timespec='seconds')}", note_text_r1)

        # 2. Unchanged fixture is skipped immediately.
        r_unchanged = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, use_cursor=True)
        self.assertTrue(r_unchanged["ok"], r_unchanged)
        self.assertEqual(r_unchanged["files_scanned"], 0)
        self.assertEqual(r_unchanged["files_skipped"], 1)
        self.assertEqual(r_unchanged["written"], 0)

        # 3. Round 2: note-alpha content changes; note-beta modified_at bumps with identical content.
        self._write_fixture([
            {
                "id": "note-alpha",
                "title": "Alpha",
                "folder": "Journal",
                "plaintext": "Alpha\nRevised thought two.",
                "modified_at": "2026-12-27T12:00:00+08:00",
            },
            {
                "id": "note-beta",
                "title": "Beta",
                "folder": "Journal",
                "plaintext": "Beta\nStable reference note.",
                "modified_at": "2026-12-27T12:10:00+08:00",
            },
        ])
        r2 = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, use_cursor=True)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["files_scanned"], 1)
        self.assertEqual(r2["parsed"], 1)
        self.assertEqual(r2["written"], 1)

        # 4. --no-cursor rerun is 100% idempotent (0 new writes, all duplicates).
        r3 = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, use_cursor=False)
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(r3["parsed"], 2)
        self.assertEqual(r3["written"], 0)
        self.assertEqual(r3["duplicates"], 2)

        # Total entries on disk: alpha v1, beta v1, alpha v2 -> exactly 3 valid entries.
        val = validate_memory_dir(self.memory)
        self.assertTrue(val.ok, val.errors)
        self.assertEqual(val.entries_checked, 3)

    def test_since_days_filter(self) -> None:
        now = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)
        fixture = self._write_fixture([
            {
                "id": "recent",
                "title": "Recent",
                "folder": "Notes",
                "plaintext": "Recent body",
                "modified_at": "2026-12-25T12:00:00+00:00",
            },
            {
                "id": "old",
                "title": "Old",
                "folder": "Notes",
                "plaintext": "Old body",
                "modified_at": "2026-11-01T12:00:00+00:00",
            },
        ])
        adapter = AN.AppleNotesAdapter()
        res = adapter.parse_path(fixture, since_days=7, now=now)
        self.assertEqual(len(res.entries), 1)
        self.assertIn("Recent body", res.entries[0].content)

        with self.assertRaises(ValueError):
            capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, since_days=0)
        with self.assertRaises(ValueError):
            capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root, since_days=-3)

    def test_osascript_virtual_mode_and_error_guards(self) -> None:
        sample_notes = [
            {
                "id": "x-coredata://abc/ICNote/p1",
                "title": "Live Note",
                "folder": "Inbox",
                "plaintext": "Live Note\nCaptured from virtual URI.",
                "body": "",
                "created_at": "2026-12-27T09:00:00Z",
                "modified_at": "2026-12-27T09:15:00Z",
                "password_protected": False,
                "attachments": [],
            }
        ]

        # 1. Timeout returns clear error and leaves snapshot cursor untouched.
        with mock.patch.object(
            AN.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd=["osascript"], timeout=60)
        ):
            rep_to = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertFalse(rep_to["ok"])
        self.assertTrue(any("timed out" in e for e in rep_to["errors"]), rep_to["errors"])
        self.assertFalse(AN.snapshot_cursor_path(self.root).exists())

        # 2. Automation permission denied (-1743) returns clear error and leaves cursor untouched.
        denied_proc = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=1,
            stdout="",
            stderr="execution error: Not authorized to send Apple events to Notes. (-1743)",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=denied_proc):
            rep_perm = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertFalse(rep_perm["ok"])
        self.assertTrue(any("-1743" in e for e in rep_perm["errors"]), rep_perm["errors"])
        self.assertFalse(AN.snapshot_cursor_path(self.root).exists())

        # 3. Successful virtual osascript sync writes note and commits snapshot.
        ok_proc = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout=json.dumps(sample_notes),
            stderr="",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=ok_proc):
            rep_ok = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertTrue(rep_ok["ok"], rep_ok)
        self.assertEqual(rep_ok["written"], 1)
        self.assertEqual(rep_ok["source_kind"], "snapshot_diff")
        self.assertTrue(AN.snapshot_cursor_path(self.root).is_file())
        self.assertTrue(validate_memory_dir(self.memory).ok)

    def test_run_tick_virtual_source_zero_change_triggers_no_probe_alerts(self) -> None:
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "apple_notes"\n'
            'path = "apple-notes://local"\n'
            'source = "apple-notes"\n'
            'exclude_folders = ["Scratch"]\n'
            "stale_after_hours = 0.0001\n",
            encoding="utf-8",
        )
        live_payload = json.dumps([
            {
                "id": "x-coredata://tick/p1",
                "title": "Steady Note",
                "folder": "Notes",
                "plaintext": "Steady Note\nNo changes after first tick.",
                "modified_at": "2026-12-27T10:00:00+08:00",
                "password_protected": False,
                "attachments": [],
            },
            {
                "id": "x-coredata://tick/p2",
                "title": "Ignored Scratch",
                "folder": "Scratch",
                "plaintext": "Should be excluded by blacklist.",
                "modified_at": "2026-12-27T10:01:00+08:00",
                "password_protected": False,
                "attachments": [],
            },
        ])
        ok_proc = subprocess.CompletedProcess(args=["osascript"], returncode=0, stdout=live_payload, stderr="")

        with mock.patch.object(AN.subprocess, "run", return_value=ok_proc):
            code1, rep1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
            self.assertEqual(code1, 0, rep1)
            self.assertEqual(rep1["written"], 1)
            self.assertEqual(rep1["probe_alerts"], [])
            self.assertEqual(rep1["sources"][0]["src"], "apple-notes://local")

            # Run 3 consecutive zero-change ticks: MUST stay ok with 0 probe alerts / 0 warnings.
            for _ in range(3):
                code_n, rep_n = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
                self.assertEqual(code_n, 0, rep_n)
                self.assertEqual(rep_n["parsed"], 0)
                self.assertEqual(rep_n["written"], 0)
                self.assertEqual(rep_n["probe_alerts"], [])
                self.assertEqual(rep_n["warnings"], [])
                self.assertEqual(rep_n["sources"][0]["status"], "ok")

        status = capture_cli.load_capture_sources_status(self.root)
        rec = next(iter(status["sources"].values()))
        self.assertEqual(rec["source_kind"], "snapshot_diff")
        self.assertEqual(rec["consecutive_zero_parse"], 0)
        self.assertEqual(rec["alerts"], [])
        self.assertEqual(H.collect_health(self.root)["capture"]["source_alerts"], [])

        # Real error on a subsequent tick MUST still surface parse_errors alert.
        err_proc = subprocess.CompletedProcess(
            args=["osascript"], returncode=1, stdout="", stderr="Not authorized (-1743)"
        )
        with mock.patch.object(AN.subprocess, "run", return_value=err_proc):
            code_err, rep_err = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code_err, 1)
        self.assertTrue(any(a["code"] == "parse_errors" for a in rep_err["probe_alerts"]))

    def test_nested_folders_privacy_prefix_matching_and_jxa_structure(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "nest-prot-1",
                "title": "Diary Inside Protected",
                "folder": "\u6211\u7684\u8bb0\u5f55/\u65e5\u8bb0",
                "plaintext": "LEAK_DIARY",
                "modified_at": "2026-12-27T09:00:00+08:00",
            },
            {
                "id": "nest-prot-2",
                "title": "Yearly Backup",
                "folder": "\u5907\u4efd/2025",
                "plaintext": "LEAK_BACKUP_2025",
                "modified_at": "2026-12-27T09:01:00+08:00",
            },
            {
                "id": "nest-excl-1",
                "title": "Nested Excluded",
                "folder": "Private/Sub",
                "plaintext": "EXCLUDED_PRIVATE_SUB",
                "modified_at": "2026-12-27T09:02:00+08:00",
            },
            {
                "id": "nest-excl-2",
                "title": "Deep Excluded",
                "folder": "Private/Sub/Deep",
                "plaintext": "EXCLUDED_PRIVATE_DEEP",
                "modified_at": "2026-12-27T09:03:00+08:00",
            },
            {
                "id": "nest-sibling",
                "title": "Sibling Prefix Not Excluded",
                "folder": "PrivateNotes/Public",
                "plaintext": "ALLOWED_SIBLING",
                "modified_at": "2026-12-27T09:04:00+08:00",
            },
            {
                "id": "nest-inc-ok",
                "title": "Nested Work Child",
                "folder": "Work/Projects/Alpha",
                "plaintext": "ALLOWED_WORK_ALPHA",
                "modified_at": "2026-12-27T09:05:00+08:00",
            },
            {
                "id": "nest-inc-excl",
                "title": "Excluded Child Under Included Parent",
                "folder": "Work/Secret/Sub",
                "plaintext": "EXCLUDED_WORK_SECRET",
                "modified_at": "2026-12-27T09:06:00+08:00",
            },
        ])
        adapter = AN.AppleNotesAdapter()

        # Protected nested folders stay blocked even if explicitly listed in include_folders.
        res_all = adapter.parse_path(
            fixture,
            exclude_folders=["Private", "Work/Secret"],
        )
        contents = [e.content for e in res_all.entries]
        self.assertEqual(len(contents), 2)
        self.assertTrue(any("ALLOWED_SIBLING" in c for c in contents))
        self.assertTrue(any("ALLOWED_WORK_ALPHA" in c for c in contents))
        for blocked in (
            "LEAK_DIARY",
            "LEAK_BACKUP_2025",
            "EXCLUDED_PRIVATE_SUB",
            "EXCLUDED_PRIVATE_DEEP",
            "EXCLUDED_WORK_SECRET",
        ):
            self.assertFalse(any(blocked in c for c in contents), blocked)

        # Parent in include_folders includes nested children unless excluded or hard-denied.
        res_inc = adapter.parse_path(
            fixture,
            include_folders=["Work", "\u6211\u7684\u8bb0\u5f55", "\u5907\u4efd"],
            exclude_folders=["Work/Secret"],
        )
        self.assertEqual(len(res_inc.entries), 1)
        self.assertIn("ALLOWED_WORK_ALPHA", res_inc.entries[0].content)

        # JXA script structural assertions: container() walk, note.container() check,
        # bulk Apple Events before note body reads, and filter pushdown via argv JSON.
        script = AN._JXA_READ_NOTES_SCRIPT
        self.assertIn("function run(argv)", script)
        self.assertIn("JSON.parse", script)
        self.assertIn("since_cutoff_iso", script)
        self.assertIn("exclude_folders", script)
        self.assertIn("include_folders", script)
        self.assertIn("notesApp.accounts()", script)
        self.assertIn("cur.container()", script)
        self.assertIn("note.container()", script)
        self.assertIn("folder.notes.id()", script)
        self.assertIn("folder.notes.modificationDate()", script)
        self.assertIn("folder.notes.passwordProtected()", script)
        self.assertLess(script.index("folder.notes.passwordProtected()"), script.index("note.plaintext()"))
        self.assertLess(script.index("folder.notes.modificationDate()"), script.index("note.body()"))

    def test_live_jxa_filter_pushdown_and_configurable_osascript_timeout(self) -> None:
        now = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)
        ok_proc = subprocess.CompletedProcess(args=["osascript"], returncode=0, stdout="[]", stderr="")

        with mock.patch.object(AN.subprocess, "run", return_value=ok_proc) as mocked_run:
            adapter = AN.AppleNotesAdapter()
            adapter.parse_snapshot_diff(
                "apple-notes://local",
                exclude_folders=["Private", "Scratch"],
                include_folders=["Work"],
                since_days=7,
                now=now,
                osascript_timeout=22.5,
                use_cursor=False,
            )
        self.assertEqual(mocked_run.call_count, 1)
        cmd = mocked_run.call_args.args[0]
        self.assertEqual(mocked_run.call_args.kwargs["timeout"], 22.5)
        jxa_arg = json.loads(cmd[-1])
        self.assertEqual(jxa_arg["since_cutoff_iso"], "2026-12-20T12:00:00Z")
        self.assertEqual(jxa_arg["exclude_folders"], ["private", "scratch"])
        self.assertEqual(jxa_arg["include_folders"], ["work"])

        # Configurable osascript_timeout via capture_sources.toml and validation of bad values.
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "apple_notes"\n'
            'src = "apple-notes://local"\n'
            "since_days = 14\n"
            "osascript_timeout = 18.5\n",
            encoding="utf-8",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=ok_proc) as mocked_tick_run:
            code, rep = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code, 0, rep)
        self.assertEqual(mocked_tick_run.call_args.kwargs["timeout"], 18.5)
        tick_arg = json.loads(mocked_tick_run.call_args.args[0][-1])
        self.assertIsNotNone(tick_arg["since_cutoff_iso"])

        with self.assertRaises(ValueError):
            capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root, osascript_timeout=0)
        with self.assertRaises(ValueError):
            capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root, osascript_timeout=-5)

        bad_cfg = self.root / ".runtime" / "bad_timeout.toml"
        bad_cfg.write_text(
            "[[source]]\n"
            'adapter = "apple_notes"\n'
            'src = "apple-notes://local"\n'
            "osascript_timeout = -1\n",
            encoding="utf-8",
        )
        bad_code, bad_rep = capture_cli.run_tick(config_path=bad_cfg, repo_root=self.root)
        self.assertEqual(bad_code, 1)
        self.assertTrue(any("osascript_timeout" in e for e in bad_rep["errors"]))

    def test_ufffc_stripping_lone_surrogates_and_namespaced_snapshots(self) -> None:
        # 1. U+FFFC stripped and lone surrogates handled safely without crashing.
        self.assertEqual(AN.normalize_note_text("hello\ufffc world"), "hello world")
        self.assertEqual(AN.html_to_clean_text("<p>img\ufffc text</p>"), "img text")
        surrogate_str = "before \ud800 after"
        cleaned = AN.normalize_note_text(surrogate_str)
        self.assertIn("before", cleaned)
        self.assertIn("after", cleaned)
        self.assertEqual(len(AN._content_sha256(surrogate_str)), 64)

        adapter = AN.AppleNotesAdapter()
        surr_proc = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout=json.dumps([
                {
                    "id": "surr-1",
                    "title": "Inline \ufffc Title",
                    "folder": "Notes",
                    "plaintext": "Line one \ufffc and text",
                    "modified_at": "2026-12-27T10:00:00+08:00",
                    "password_protected": False,
                }
            ]),
            stderr="",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=surr_proc):
            rep_clean = capture_cli.run_adapter(
                "apple_notes", "apple-notes://local", source="clean-src", repo_root=self.root
            )
        self.assertTrue(rep_clean["ok"], rep_clean)
        note_text = (self.memory / "notes" / "2026-12-27.md").read_text(encoding="utf-8")
        self.assertNotIn("\ufffc", note_text)
        self.assertIn("Line one  and text", note_text)

        # 2. Namespaced snapshot state: two distinct apple_notes sources with identical note IDs
        #    do not clobber each other's snapshot cursor.
        fix_a = self._write_fixture(
            [
                {
                    "id": "shared-id-1",
                    "title": "Source A",
                    "folder": "Work",
                    "plaintext": "Version A1",
                    "modified_at": "2026-12-27T11:00:00+08:00",
                }
            ],
            name="notes_a.json",
        )
        fix_b = self._write_fixture(
            [
                {
                    "id": "shared-id-1",
                    "title": "Source B",
                    "folder": "Ideas",
                    "plaintext": "Version B1",
                    "modified_at": "2026-12-27T11:05:00+08:00",
                }
            ],
            name="notes_b.json",
        )
        ra1 = capture_cli.run_adapter("apple_notes", fix_a, source="notes-a", repo_root=self.root)
        rb1 = capture_cli.run_adapter("apple_notes", fix_b, source="notes-b", repo_root=self.root)
        self.assertEqual(ra1["written"], 1)
        self.assertEqual(rb1["written"], 1)

        # Re-running source A with same content must NOT re-emit just because source B wrote shared-id-1.
        fix_a.write_text(
            json.dumps([
                {
                    "id": "shared-id-1",
                    "title": "Source A",
                    "folder": "Work",
                    "plaintext": "Version A1",
                    "modified_at": "2026-12-27T12:00:00+08:00",
                }
            ]),
            encoding="utf-8",
        )
        ra2 = capture_cli.run_adapter("apple_notes", fix_a, source="notes-a", repo_root=self.root)
        self.assertEqual(ra2["parsed"], 0)
        self.assertEqual(ra2["written"], 0)

        # 3. Backward compatibility: reading a legacy v1 flat snapshot cursor still deduplicates.
        legacy_path = AN.snapshot_cursor_path(self.root)
        legacy_note_id = "legacy-note-1"
        legacy_content = "Legacy\nAlready synced in v1."
        legacy_path.write_text(
            json.dumps({
                "version": 1,
                "notes": {
                    AN._note_id_hash(legacy_note_id): {
                        "content_hash": AN._content_sha256(legacy_content),
                        "modified_at": "2026-12-27T08:00:00+08:00",
                    }
                },
                "files": {},
            }),
            encoding="utf-8",
        )
        fix_legacy = self._write_fixture(
            [
                {
                    "id": legacy_note_id,
                    "title": "Legacy",
                    "folder": "Notes",
                    "plaintext": legacy_content,
                    "modified_at": "2026-12-27T08:00:00+08:00",
                }
            ],
            name="notes_legacy.json",
        )
        res_leg, _, _ = adapter.parse_snapshot_diff(
            fix_legacy,
            source="legacy-src",
            prev_state=AN.load_snapshot_state(self.root),
            use_cursor=True,
        )
        self.assertEqual(len(res_leg.entries), 0)

    def test_live_jxa_password_protected_toctou_and_python_second_defense(self) -> None:
        # 1. Structural assertions on JXA script: passwordProtected() checked directly on note
        #    before reading body/plaintext AND again after reading, and emitted dynamically.
        script = AN._JXA_READ_NOTES_SCRIPT
        first_check = script.index("note.passwordProtected()")
        second_check = script.index("note.passwordProtected()", first_check + 1)
        self.assertLess(first_check, script.index("note.name()"))
        self.assertLess(first_check, script.index("note.plaintext()"))
        self.assertGreater(second_check, script.index("note.attachments()"))
        self.assertIn('"password_protected": Boolean(lockedAfter)', script)
        self.assertNotIn('"password_protected": false', script)

        # 2. Mocking _fetch_live_notes_via_osascript returning a locked note -> dropped without writing.
        locked_payload = [
            {
                "id": "x-coredata://toctou/p1",
                "title": "Locked After Read",
                "folder": "Notes",
                "plaintext": "TOP_SECRET_TOCTOU_PAYLOAD",
                "body": "<p>TOP_SECRET_TOCTOU_PAYLOAD</p>",
                "created_at": "2026-12-27T09:00:00Z",
                "modified_at": "2026-12-27T09:10:00Z",
                "password_protected": True,
                "attachments": [],
            }
        ]
        with mock.patch.object(AN, "_fetch_live_notes_via_osascript", return_value=(locked_payload, [])):
            rep = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["parsed"], 0)
        self.assertEqual(rep["written"], 0)
        self.assertFalse((self.memory / "notes").exists())
        self.assertFalse(AN.snapshot_cursor_path(self.root).exists())

        # 3. Also verify subprocess JXA payload with password_protected=True is dropped by Python layer.
        mixed_proc = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout=json.dumps([
                locked_payload[0],
                {
                    "id": "x-coredata://toctou/p2",
                    "title": "Safe Note",
                    "folder": "Notes",
                    "plaintext": "Safe Note\nAllowed unlocked content.",
                    "modified_at": "2026-12-27T09:15:00Z",
                    "password_protected": False,
                    "attachments": [],
                },
            ]),
            stderr="",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=mixed_proc):
            rep2 = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertTrue(rep2["ok"], rep2)
        self.assertEqual(rep2["parsed"], 1)
        self.assertEqual(rep2["written"], 1)
        all_written = "".join(p.read_text(encoding="utf-8") for p in self.memory.rglob("*.md"))
        self.assertIn("Allowed unlocked content.", all_written)
        self.assertNotIn("TOP_SECRET_TOCTOU_PAYLOAD", all_written)
        self.assertNotIn("TOP_SECRET_TOCTOU_PAYLOAD", AN.snapshot_cursor_path(self.root).read_text(encoding="utf-8"))

    def test_utc_z_timestamp_converts_to_local_day(self) -> None:
        # 1. Host-local timezone conversion matches datetime.astimezone().
        utc_iso = "2026-12-26T17:30:00Z"
        expected_local = dt.datetime(2026, 12, 26, 17, 30, tzinfo=dt.timezone.utc).astimezone()
        parsed = AN._parse_aware_timestamp(utc_iso)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed, expected_local)
        self.assertEqual(parsed.tzinfo, expected_local.tzinfo)
        self.assertEqual(parsed.strftime("%Y-%m-%d"), expected_local.strftime("%Y-%m-%d"))

        # 2. Deterministic UTC+8 check: 2026-12-26T17:30:00Z -> 2026-12-27 01:30:00+08:00 -> 2026-12-27.md.
        has_tzset = hasattr(time, "tzset")
        old_tz = os.environ.get("TZ")
        try:
            if has_tzset:
                os.environ["TZ"] = "Asia/Shanghai"
                time.tzset()
            expected_day = dt.datetime(2026, 12, 26, 17, 30, tzinfo=dt.timezone.utc).astimezone().strftime("%Y-%m-%d")
            fixture = self._write_fixture([
                {
                    "id": "utc-day-boundary-1",
                    "title": "Late Night Note",
                    "folder": "Journal",
                    "plaintext": "Late Night Note\nWritten after midnight local time.",
                    "modified_at": utc_iso,
                }
            ], name="utc_boundary.json")
            rep = capture_cli.run_adapter("apple_notes", fixture, repo_root=self.root)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["written"], 1)
            self.assertTrue((self.memory / "notes" / f"{expected_day}.md").is_file())
            if has_tzset:
                self.assertEqual(expected_day, "2026-12-27")
                self.assertFalse((self.memory / "notes" / "2026-12-26.md").exists())
        finally:
            if has_tzset:
                if old_tz is None:
                    os.environ.pop("TZ", None)
                else:
                    os.environ["TZ"] = old_tz
                time.tzset()

    def test_osascript_empty_stdout_treated_as_error(self) -> None:
        empty_proc = subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout="   \n",
            stderr="",
        )
        with mock.patch.object(AN.subprocess, "run", return_value=empty_proc):
            rep = capture_cli.run_adapter("apple_notes", "apple-notes://local", repo_root=self.root)
        self.assertFalse(rep["ok"])
        self.assertTrue(any("empty output" in e for e in rep["errors"]), rep["errors"])
        self.assertFalse(AN.snapshot_cursor_path(self.root).exists())


class Phase6PolishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_temp_repo(self.base)
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extract_page_summary_skips_html_comments_and_normalize_str_list_sanitizes(self) -> None:
        legacy_body = (
            '<!-- sb-k page: {"id": "old-1", "sources": ["notes/2026-12-01.md#1"]} -->\n'
            "# \u9057\u7559\u8ba4\u77e5\u9875\n\n"
            "<!--\nmulti-line hidden comment\nshould not appear in MOC\n-->\n"
            "\u8fd9\u662f\u771f\u6b63\u7684\u6b63\u6587\u515c\u5e95\u6458\u8981\u3002\n"
        )
        summary = S.extract_page_summary(legacy_body)
        self.assertEqual(summary["title"], "\u9057\u7559\u8ba4\u77e5\u9875")
        self.assertEqual(summary["judgment"], "\u8fd9\u662f\u771f\u6b63\u7684\u6b63\u6587\u515c\u5e95\u6458\u8981\u3002")
        self.assertNotIn("sb-k page", summary["judgment"])
        self.assertNotIn("<!--", summary["judgment"])

        cleaned = S.normalize_str_list([
            "system\ndesign",
            "bad --> injection",
            "nested ---->> break",
            "   -->   ",
            "valid-topic",
            "system\r\ndesign",
        ])
        self.assertEqual(cleaned, ["system design", "bad injection", "nested break", "valid-topic"])
        for item in cleaned:
            self.assertNotIn("\n", item)
            self.assertNotIn("\r", item)
            self.assertNotIn("-->", item)

        # Verify rendered header comment remains single-line and parseable.
        rendered_meta = S.meta_line(S.PAGE_START, {"topics": cleaned})
        self.assertEqual(len(rendered_meta.splitlines()), 1)
        self.assertEqual(S.parse_meta(rendered_meta, S.PAGE_START), {"topics": cleaned})

    def test_cluster_untagged_filters_cjk_function_word_fragments_and_internal_placeholders(self) -> None:
        # Two CJK untagged pages sharing noisy function-word 2-grams and internal
        # placeholder tokens, plus one genuine domain term.
        rec1 = {
            "path": "formal/p1.md",
            "title": "p1",
            "judgment": "j1",
            "premises": "",
            "boundary": "",
            "topics": [],
            "related": [],
            "sources": [],
            "core_terms": {"\u4e2d\u7684", "\u7684\u662f", "\u5728\u91cc", "from_incubator", "ab", "\u4e34\u5e8a"},
            "judgment_terms": set(),
            "boundary_terms": set(),
            "full_terms": set(),
        }
        rec2 = {
            "path": "formal/p2.md",
            "title": "p2",
            "judgment": "j2",
            "premises": "",
            "boundary": "",
            "topics": [],
            "related": [],
            "sources": [],
            "core_terms": {"\u4e2d\u7684", "\u7684\u662f", "\u5728\u91cc", "from_incubator", "ab", "\u4e34\u5e8a"},
            "judgment_terms": set(),
            "boundary_terms": set(),
            "full_terms": set(),
        }
        grouped = C._cluster_untagged([rec1, rec2], "zh")
        self.assertEqual(list(grouped.keys()), ["\u81ea\u52a8\u805a\u7c7b\uff1a\u4e34\u5e8a"])
        self.assertEqual(len(grouped["\u81ea\u52a8\u805a\u7c7b\uff1a\u4e34\u5e8a"]), 2)

        # If ONLY noisy fragments and internal tokens overlap, pages fall back cleanly to Uncategorized.
        noisy1 = dict(rec1, core_terms={"\u4e2d\u7684", "\u628a\u88ab", "\u4e0a\u4e0b", "from_incubator", "sb-k", "ok"})
        noisy2 = dict(rec2, core_terms={"\u4e2d\u7684", "\u628a\u88ab", "\u4e0a\u4e0b", "from_incubator", "sb-k", "ok"})
        grouped_noisy = C._cluster_untagged([noisy1, noisy2], "en")
        self.assertEqual(list(grouped_noisy.keys()), ["Uncategorized"])

        # Meaningful 2-char ASCII tech acronyms (e.g. "ai", "db") are allowed while noise like "ab" stays filtered.
        for allowed in ("ai", "AI", "ml", "ui", "ux", "os", "db", "io", "go", "ci", "cd"):
            self.assertTrue(C._is_usable_cluster_anchor(allowed), allowed)
        for rejected in ("ab", "ok", "to", "in"):
            self.assertFalse(C._is_usable_cluster_anchor(rejected), rejected)
        ai1 = dict(rec1, core_terms={"ai", "ab"})
        ai2 = dict(rec2, core_terms={"ai", "ab"})
        grouped_ai = C._cluster_untagged([ai1, ai2], "en")
        self.assertEqual(list(grouped_ai.keys()), ["Auto-cluster: ai"])

    def test_append_entries_loads_streams_toml_once_per_batch(self) -> None:
        (self.memory / "streams.toml").write_text(
            '[streams.health]\ndir = "health-log"\ndefault_role = "record"\n',
            encoding="utf-8",
        )
        base_ts = dt.datetime(2026, 12, 27, 9, 0, tzinfo=dt.timezone.utc)
        entries = [
            CaptureEntry(
                timestamp=base_ts + dt.timedelta(minutes=i),
                source="sensor",
                role=None if i % 2 == 0 else "note",
                kind="health" if i % 2 == 0 else "note",
                content=f"batch item {i}",
                entry_id=f"batch-once-{i}",
            )
            for i in range(6)
        ]

        orig = capture_writer.load_stream_configs
        with mock.patch.object(capture_writer, "load_stream_configs", wraps=orig) as spy:
            results = append_entries(entries, repo_root=self.root)

        self.assertEqual(len(results), 6)
        self.assertTrue(all(r.status == "written" for r in results))
        self.assertEqual(spy.call_count, 1)
        self.assertTrue((self.memory / "health-log" / "2026-12-27__sensor.md").is_file())
        self.assertTrue((self.memory / "notes" / "2026-12-27.md").is_file())
        self.assertTrue(validate_memory_dir(self.memory).ok)


if __name__ == "__main__":
    unittest.main()
