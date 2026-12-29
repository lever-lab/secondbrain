#!/usr/bin/env python3
"""Comprehensive tests for Wave 1: live-notes in-place mirror space & one-way freeze.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture.adapters.platforms import apple_notes as AN
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.mcp.server import SecondBrainMCPServer
from lever_secondbrain.query import reader as query_reader
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import paths as RP
from lever_secondbrain.state import live_notes as LN

REPO = Path(__file__).resolve().parents[2]


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["SB_HINDSIGHT_ENABLED"] = "0"
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
        env=env,
    )


def _make_temp_repo(base: Path, name: str = "repo", *, zh_layout: bool = False) -> Path:
    root = (base / name).resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    if zh_layout:
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", root / ".runtime" / "paths.local.toml")
        (root / "vault" / "01-\u8bb0\u5fc6\u5c42").mkdir(parents=True)
        (root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001").mkdir(parents=True)
    else:
        (root / "vault" / "01-memory").mkdir(parents=True)
        (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    return root


class LiveNotesWave1Tests(unittest.TestCase):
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

    def test_live_notes_dir_resolution_en_zh_and_override(self) -> None:
        self.assertEqual(
            RP.live_notes_dir(self.root),
            (self.root / "vault" / "02-spaces" / "state" / "live-notes").resolve(),
        )

        zh_root = _make_temp_repo(self.base, "zh_repo", zh_layout=True)
        self.assertEqual(
            RP.live_notes_dir(zh_root),
            (zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001" / "\u6d3b\u5907\u5fd8\u5f55").resolve(),
        )

        ov_root = _make_temp_repo(self.base, "ov_repo")
        (ov_root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nlive_notes = "vault/02-spaces/state/custom-live"\n',
            encoding="utf-8",
        )
        self.assertEqual(
            RP.live_notes_dir(ov_root),
            (ov_root / "vault" / "02-spaces" / "state" / "custom-live").resolve(),
        )

    def test_in_place_update_zero_churn_and_dry_run(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "todo-001",
                "title": "Weekly Checklist",
                "folder": "Tasks",
                "plaintext": "Weekly Checklist\n- Item A\n- Item B",
                "created_at": "2026-12-26T08:00:00+08:00",
                "modified_at": "2026-12-27T09:00:00+08:00",
            },
        ])

        # 1. dry-run creates nothing on disk (no dir, no lock, no files).
        dry_rep = capture_cli.run_adapter(
            "apple_notes", fixture, sink="live_notes", dry_run=True, repo_root=self.root
        )
        self.assertTrue(dry_rep["ok"], dry_rep)
        self.assertEqual(dry_rep["live_notes"]["created"], 1)
        self.assertEqual(dry_rep["written"], 0)
        self.assertFalse(RP.live_notes_dir(self.root).exists())
        self.assertFalse(LN.lock_path(self.root).exists())

        # 2. First real sync creates 1 file in live-notes/ and leaves 01-memory empty.
        rep1 = capture_cli.run_adapter(
            "apple_notes", fixture, sink="live_notes", repo_root=self.root
        )
        self.assertTrue(rep1["ok"], rep1)
        self.assertEqual(rep1["written"], 0)
        self.assertEqual(rep1["live_notes"]["created"], 1)
        self.assertEqual(rep1["live_notes"]["updated"], 0)
        self.assertEqual(rep1["live_notes"]["unchanged"], 0)
        self.assertEqual(list(self.memory.rglob("*.md")), [])

        lndir = RP.live_notes_dir(self.root)
        md_files = sorted(lndir.glob("*.md"))
        self.assertEqual(len(md_files), 1)
        note_file = md_files[0]
        raw1 = note_file.read_text(encoding="utf-8")
        meta1, body1 = LN.parse_live_note_text(raw1)
        self.assertEqual(meta1["schema"], LN.SCHEMA_NAME)
        self.assertEqual(meta1["source"], "apple-notes")
        self.assertEqual(meta1["folder"], "Tasks")
        self.assertEqual(meta1["title"], "Weekly Checklist")
        expected_created = dt.datetime.fromisoformat("2026-12-26T08:00:00+08:00").astimezone().isoformat(timespec="seconds")
        expected_modified = dt.datetime.fromisoformat("2026-12-27T09:00:00+08:00").astimezone().isoformat(timespec="seconds")
        self.assertEqual(meta1["created_at"], expected_created)
        self.assertEqual(meta1["modified_at"], expected_modified)
        self.assertEqual(meta1["status"], "active")
        self.assertEqual(meta1["frozen_coord"], "")
        self.assertIn("- Item A", body1)

        # 3. Second identical sync produces zero disk writes (exact same mtime_ns).
        mtime_before = note_file.stat().st_mtime_ns
        time.sleep(0.02)
        rep2 = capture_cli.run_adapter(
            "apple_notes", fixture, sink="live_notes", repo_root=self.root
        )
        self.assertTrue(rep2["ok"], rep2)
        self.assertEqual(rep2["live_notes"]["created"], 0)
        self.assertEqual(rep2["live_notes"]["updated"], 0)
        self.assertEqual(rep2["live_notes"]["unchanged"], 1)
        self.assertEqual(note_file.stat().st_mtime_ns, mtime_before)

        # 4. In-place edit overwrites the same single file with zero duplicates.
        self._write_fixture([
            {
                "id": "todo-001",
                "title": "Weekly Checklist v2",
                "folder": "Tasks/Active",
                "plaintext": "Weekly Checklist v2\n- Item A (done)\n- Item C",
                "created_at": "2026-12-26T08:00:00+08:00",
                "modified_at": "2026-12-27T11:30:00+08:00",
            },
        ])
        rep3 = capture_cli.run_adapter(
            "apple_notes", fixture, sink="live_notes", repo_root=self.root
        )
        self.assertTrue(rep3["ok"], rep3)
        self.assertEqual(rep3["live_notes"]["updated"], 1)
        self.assertEqual(rep3["live_notes"]["created"], 0)
        self.assertEqual(sorted(lndir.glob("*.md")), [note_file])
        meta3, body3 = LN.parse_live_note_text(note_file.read_text(encoding="utf-8"))
        self.assertEqual(meta3["title"], "Weekly Checklist v2")
        self.assertEqual(meta3["folder"], "Tasks/Active")
        self.assertNotEqual(meta3["content_sha256"], meta1["content_sha256"])
        self.assertIn("- Item C", body3)
        self.assertEqual(list(self.memory.rglob("*.md")), [])

    def test_soft_archive_restore_and_partial_sync_preservation(self) -> None:
        now_dt = dt.datetime.now(dt.timezone.utc)
        recent_iso = (now_dt - dt.timedelta(hours=2)).isoformat(timespec="seconds")
        old_iso = (now_dt - dt.timedelta(days=20)).isoformat(timespec="seconds")

        fixture = self._write_fixture([
            {
                "id": "keep-recent",
                "title": "Recent Note",
                "folder": "Active",
                "plaintext": "Recent active content",
                "modified_at": recent_iso,
            },
            {
                "id": "vanish-old",
                "title": "Older Note",
                "folder": "Active",
                "plaintext": "Older active content",
                "modified_at": old_iso,
            },
        ])

        # Also seed a note from another source to ensure source isolation on archive.
        LN.sync_live_notes(
            self.root,
            [
                {
                    "id": "other-1",
                    "source": "other-app",
                    "title": "Other Source Note",
                    "folder": "Scratch",
                    "content": "Must never be archived by apple-notes sync.",
                    "modified_at": recent_iso,
                }
            ],
            source="other-app",
            is_full_sync=True,
        )

        # Initial full sync creates both apple-notes files.
        r1 = capture_cli.run_adapter("apple_notes", fixture, sink="live_notes", repo_root=self.root)
        self.assertEqual(r1["live_notes"]["created"], 2)

        # Partial sync (since_days=3) sees only keep-recent -> MUST NOT archive vanish-old!
        r_part = capture_cli.run_adapter(
            "apple_notes", fixture, sink="live_notes", since_days=3, repo_root=self.root
        )
        self.assertTrue(r_part["ok"], r_part)
        self.assertFalse(r_part["live_notes"]["is_full_sync"])
        self.assertEqual(r_part["live_notes"]["archived"], 0)
        self.assertEqual(LN.live_notes_status(self.root)["active"], 3)
        self.assertEqual(LN.live_notes_status(self.root)["archived"], 0)

        # Error during fetch (mocked osascript error) -> MUST NOT archive existing notes!
        with mock.patch.object(
            AN,
            "_fetch_live_notes_via_osascript",
            return_value=([], ["apple_notes: macOS Automation permission denied (-1743)"]),
        ):
            r_err = capture_cli.run_adapter(
                "apple_notes", "apple-notes://local", sink="live_notes", repo_root=self.root
            )
        self.assertFalse(r_err["ok"])
        self.assertFalse(r_err["live_notes"]["is_full_sync"])
        self.assertEqual(r_err["live_notes"]["archived"], 0)
        self.assertEqual(LN.live_notes_status(self.root)["active"], 3)

        # Full sync with vanish-old removed -> soft-archived to _archived/, never deleted!
        self._write_fixture([
            {
                "id": "keep-recent",
                "title": "Recent Note",
                "folder": "Active",
                "plaintext": "Recent active content",
                "modified_at": recent_iso,
            },
        ])
        r_arch = capture_cli.run_adapter("apple_notes", fixture, sink="live_notes", repo_root=self.root)
        self.assertTrue(r_arch["ok"], r_arch)
        self.assertEqual(r_arch["live_notes"]["archived"], 1)
        self.assertEqual(r_arch["live_notes"]["unchanged"], 1)

        lndir = RP.live_notes_dir(self.root)
        archived_files = sorted((lndir / "_archived").glob("*.md"))
        self.assertEqual(len(archived_files), 1)
        arch_meta, arch_body = LN.parse_live_note_text(archived_files[0].read_text(encoding="utf-8"))
        self.assertEqual(arch_meta["status"], "archived")
        self.assertTrue(bool(arch_meta.get("archived_at")))
        self.assertIn("Older active content", arch_body)
        # other-app note stays active!
        st = LN.live_notes_status(self.root)
        self.assertEqual(st["active"], 2)
        self.assertEqual(st["archived"], 1)
        self.assertEqual(st["sources"], {"apple-notes": 1, "other-app": 1})

        # Reappearance in upstream restores from _archived/ back to active dir cleanly.
        self._write_fixture([
            {
                "id": "keep-recent",
                "title": "Recent Note",
                "folder": "Active",
                "plaintext": "Recent active content",
                "modified_at": recent_iso,
            },
            {
                "id": "vanish-old",
                "title": "Older Note Restored",
                "folder": "Active",
                "plaintext": "Older active content restored",
                "modified_at": recent_iso,
            },
        ])
        r_rest = capture_cli.run_adapter("apple_notes", fixture, sink="live_notes", repo_root=self.root)
        self.assertTrue(r_rest["ok"], r_rest)
        self.assertEqual(r_rest["live_notes"]["restored"], 1)
        self.assertEqual(r_rest["live_notes"]["unchanged"], 1)
        self.assertEqual(list((lndir / "_archived").glob("*.md")), [])
        st2 = LN.live_notes_status(self.root)
        self.assertEqual(st2["active"], 3)
        self.assertEqual(st2["archived"], 0)

    def test_freeze_folders_and_cli_freeze_idempotency(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "essay-1",
                "title": "Published Essay",
                "folder": "Published/2026",
                "plaintext": "Published Essay\nFinal essay paragraph one.",
                "created_at": "2026-12-27T08:00:00+08:00",
                "modified_at": "2026-12-27T10:00:00+08:00",
            },
            {
                "id": "draft-1",
                "title": "Working Draft",
                "folder": "Drafts",
                "plaintext": "Working Draft\nMutable draft text.",
                "created_at": "2026-12-27T08:10:00+08:00",
                "modified_at": "2026-12-27T10:05:00+08:00",
            },
        ])

        # 1. Sync with freeze_folders=["published"] (case-insensitive prefix match) freezes ONLY essay-1.
        r1 = capture_cli.run_adapter(
            "apple_notes",
            fixture,
            sink="live_notes",
            freeze_folders=["  PUBLISHED "],
            freeze_stream="writing",
            repo_root=self.root,
        )
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["live_notes"]["created"], 2)
        self.assertEqual(r1["live_notes"]["frozen"], 1)
        self.assertEqual(r1["written"], 1)
        self.assertEqual(r1["validated"]["passed"], 1)
        self.assertEqual(len(r1["live_notes"]["frozen_coords"]), 1)
        coord1 = r1["live_notes"]["frozen_coords"][0]
        self.assertTrue(coord1.startswith("writings/2026-12-27__apple-notes.md#frozen-apple-notes-"))
        self.assertTrue(validate_memory_dir(self.memory).ok)

        # Verify 01-memory entry content and idempotency on repeat sync.
        hit1 = query_reader.get_by_coordinate(coord1, repo_root=self.root)
        self.assertIsNotNone(hit1)
        assert hit1 is not None
        self.assertEqual(hit1.role, "note")
        self.assertIn("Final essay paragraph one.", hit1.content)

        r2 = capture_cli.run_adapter(
            "apple_notes",
            fixture,
            sink="live_notes",
            freeze_folders=["published"],
            freeze_stream="writing",
            repo_root=self.root,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["live_notes"]["frozen"], 0)
        self.assertEqual(r2["live_notes"]["unchanged"], 2)
        self.assertEqual(r2["written"], 0)

        # 2. Editing essay-1 in freeze_folders freezes the new revision cleanly.
        self._write_fixture([
            {
                "id": "essay-1",
                "title": "Published Essay",
                "folder": "Published/2026",
                "plaintext": "Published Essay\nFinal essay paragraph one.\nAdded epilogue.",
                "created_at": "2026-12-27T08:00:00+08:00",
                "modified_at": "2026-12-27T12:00:00+08:00",
            },
            {
                "id": "draft-1",
                "title": "Working Draft",
                "folder": "Drafts",
                "plaintext": "Working Draft\nMutable draft text.",
                "created_at": "2026-12-27T08:10:00+08:00",
                "modified_at": "2026-12-27T10:05:00+08:00",
            },
        ])
        r3 = capture_cli.run_adapter(
            "apple_notes",
            fixture,
            sink="live_notes",
            freeze_folders=["published"],
            repo_root=self.root,
        )
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(r3["live_notes"]["frozen"], 1)
        self.assertEqual(r3["live_notes"]["updated"], 1)
        coord2 = r3["live_notes"]["frozen_coords"][0]
        self.assertNotEqual(coord2, coord1)
        self.assertTrue(validate_memory_dir(self.memory).ok)

        # 3. CLI state.cli live-notes list / status / freeze (dry-run, freeze, repeat idempotent).
        p_list = _run_cli(["lever_secondbrain.state.cli", "--root", str(self.root), "live-notes", "list", "--folder", "Drafts"])
        self.assertEqual(p_list.returncode, 0, p_list.stderr)
        listed = json.loads(p_list.stdout)
        self.assertEqual(listed["count"], 1)
        draft_hash = listed["notes"][0]["note_id_hash"]
        self.assertEqual(listed["notes"][0]["frozen_coord"], "")

        p_dry = _run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "live-notes", "freeze",
            draft_hash[:8], "--stream", "note", "--dry-run", "--json",
        ])
        self.assertEqual(p_dry.returncode, 0, p_dry.stderr)
        self.assertEqual(json.loads(p_dry.stdout)["status"], "dry_run")

        p_frz1 = _run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "live-notes", "freeze",
            draft_hash[:8], "--stream", "note", "--json",
        ])
        self.assertEqual(p_frz1.returncode, 0, p_frz1.stderr)
        frz1 = json.loads(p_frz1.stdout)
        self.assertEqual(frz1["status"], "frozen")
        self.assertTrue(frz1["validated"])
        self.assertTrue(frz1["coordinate"].startswith("notes/2026-12-27.md#frozen-apple-notes-"))

        p_frz2 = _run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "live-notes", "freeze",
            draft_hash, "--stream", "note", "--json",
        ])
        self.assertEqual(p_frz2.returncode, 0, p_frz2.stderr)
        frz2 = json.loads(p_frz2.stdout)
        self.assertEqual(frz2["status"], "already_frozen")
        self.assertEqual(frz2["coordinate"], frz1["coordinate"])

        p_st = _run_cli(["lever_secondbrain.state.cli", "--root", str(self.root), "live-notes", "status", "--json"])
        self.assertEqual(p_st.returncode, 0, p_st.stderr)
        st = json.loads(p_st.stdout)
        self.assertEqual(st["active"], 2)
        self.assertEqual(st["archived"], 0)
        self.assertEqual(st["frozen"], 2)
        self.assertTrue(validate_memory_dir(self.memory).ok)

    def test_privacy_hard_blocks_on_sync_freeze_and_recall(self) -> None:
        synth_key = "sk-" + "live1234567890abcdef1234"
        fixture = self._write_fixture([
            {
                "id": "p-locked",
                "title": "Locked",
                "folder": "Work",
                "plaintext": "SECRET_LOCKED_LIVE",
                "modified_at": "2026-12-27T09:00:00+08:00",
                "password_protected": True,
            },
            {
                "id": "p-trash",
                "title": "Deleted",
                "folder": "\u6700\u8fd1\u5220\u9664",
                "plaintext": "SECRET_TRASH_LIVE",
                "modified_at": "2026-12-27T09:01:00+08:00",
            },
            {
                "id": "p-prot",
                "title": "Personal",
                "folder": "Sub/\u6211\u7684\u8bb0\u5f55",
                "plaintext": "SECRET_PROTECTED_LIVE",
                "modified_at": "2026-12-27T09:02:00+08:00",
            },
            {
                "id": "p-stop",
                "title": "Stopped",
                "folder": "Work",
                "plaintext": "Contains \u7981\u6b62\u8bfb\u53d6 inside",
                "modified_at": "2026-12-27T09:03:00+08:00",
            },
            {
                "id": "p-safe-pii",
                "title": "Safe With Redactable Token",
                "folder": "Work",
                "plaintext": f"Safe With Redactable Token\nLiveNoteRecallMarker token={synth_key} phone=13812345678",
                "modified_at": "2026-12-27T09:04:00+08:00",
            },
        ])
        rep = capture_cli.run_adapter("apple_notes", fixture, sink="live_notes", repo_root=self.root)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["live_notes"]["created"], 1)

        # Direct sync_live_notes defense-in-depth blocks protected folder & ai-stop markers too.
        direct = LN.sync_live_notes(
            self.root,
            [
                {
                    "id": "dir-prot",
                    "folder": "\u53d7\u4fdd\u62a4\u8d44\u6599/sub",
                    "title": "Hidden",
                    "content": "DIRECT_PROT_SECRET",
                    "modified_at": "2026-12-27T09:05:00+08:00",
                },
                {
                    "id": "dir-stop",
                    "folder": "Work",
                    "title": "Normal",
                    "content": "ai-stop: true\nDIRECT_STOP_SECRET",
                    "modified_at": "2026-12-27T09:06:00+08:00",
                },
            ],
            source="direct",
            is_full_sync=False,
        )
        self.assertEqual(direct["created"], 0)
        self.assertEqual(direct["skipped_privacy"], 2)

        # Manually place an ai-stop file and an _archived file in live-notes/, verify freeze refuses & index skips!
        lndir = RP.live_notes_dir(self.root)
        stop_file = lndir / "manual__deadbeef12345678.md"
        stop_file.write_text(
            "---\nschema: sb-live-note-v1\nsource: manual\nnote_id_hash: deadbeef12345678\n"
            'folder: "Work"\ntitle: "Stopped Manual"\nstatus: active\n---\n\nai-stop: true\nMANUAL_STOP_SECRET_999\n',
            encoding="utf-8",
        )
        arch_dir = lndir / "_archived"
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / "apple-notes__9999888877776666.md").write_text(
            "---\nschema: sb-live-note-v1\nsource: apple-notes\nnote_id_hash: 9999888877776666\n"
            'folder: "Work"\ntitle: "Archived Note"\nstatus: archived\n---\n\nARCHIVED_ONLY_TOKEN_777\n',
            encoding="utf-8",
        )

        # Freeze must refuse ai-stop note!
        with self.assertRaises(LN.LiveNoteError):
            LN.freeze_live_note(self.root, "deadbeef12345678")

        # upper_index + recall + manifest + MCP sb_recall
        idx = UI.index_upper(self.root)
        self.assertEqual(idx["layer_counts"]["live_notes"], 1)

        for blocked in (
            "SECRET_LOCKED_LIVE",
            "SECRET_TRASH_LIVE",
            "SECRET_PROTECTED_LIVE",
            "DIRECT_PROT_SECRET",
            "DIRECT_STOP_SECRET",
            "MANUAL_STOP_SECRET_999",
            "ARCHIVED_ONLY_TOKEN_777",
            synth_key,
            "13812345678",
        ):
            r_blk = RS.recall(self.root, blocked, layers="live_notes", mode="fts")
            self.assertEqual(r_blk["total_hits"], 0, f"blocked token leaked: {blocked}")

        r_ok = RS.recall(self.root, "LiveNoteRecallMarker", layers="live_notes", mode="fts")
        self.assertEqual(r_ok["total_hits"], 1)
        self.assertEqual(list(r_ok["sections"].keys()), ["live_notes"])
        hit = r_ok["sections"]["live_notes"][0]
        self.assertEqual(hit["layer"], "live_notes")
        self.assertEqual(hit["domain"], "Work")
        self.assertIn("[redacted]", hit["snippet"])
        self.assertNotIn(synth_key, hit["snippet"])
        self.assertNotIn("13812345678", hit["snippet"])

        # Manifest surfaces active live_notes count (1, excluding _archived and ai-stop).
        mf = RS.manifest(self.root)
        self.assertEqual(mf["spaces"]["live_notes_active"], 1)
        self.assertIn("live_notes=1", mf["one_liner"])

        # MCP sb_recall hits live_notes seamlessly.
        mcp = SecondBrainMCPServer(self.root)
        resp = mcp.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "sb_recall",
                "arguments": {"query": "LiveNoteRecallMarker", "layers": ["live_notes"], "mode": "fts"},
            },
        })
        assert resp is not None
        self.assertFalse(resp["result"].get("isError"))
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertIn("live_notes", payload["sections"])
        self.assertEqual(len(payload["sections"]["live_notes"]), 1)

    def test_capture_cli_run_tick_and_local_backward_compatibility(self) -> None:
        fixture = self._write_fixture([
            {
                "id": "tick-1",
                "title": "Tick Note",
                "folder": "Inbox",
                "plaintext": "Tick Note\nActive scratchpad.",
                "modified_at": "2026-12-27T14:00:00+08:00",
            },
            {
                "id": "tick-2",
                "title": "Evergreen Note",
                "folder": "Archive/Final",
                "plaintext": "Evergreen Note\nReady for immutable archive.",
                "modified_at": "2026-12-27T14:05:00+08:00",
            },
        ])

        # 1. capture.cli run --sink live_notes via subprocess
        p_run = _run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root),
            "run", "apple_notes", "--src", str(fixture),
            "--sink", "live_notes",
            "--freeze-folder", "Archive/Final",
            "--freeze-stream", "writing",
            "--json",
        ])
        self.assertEqual(p_run.returncode, 0, p_run.stderr)
        run_rep = json.loads(p_run.stdout)
        self.assertTrue(run_rep["ok"])
        self.assertEqual(run_rep["live_notes"]["created"], 2)
        self.assertEqual(run_rep["live_notes"]["frozen"], 1)
        self.assertEqual(run_rep["written"], 1)

        # 2. capture.cli tick with sink="live_notes" + freeze_folders in capture_sources.toml
        cfg_path = self.root / ".runtime" / "capture_sources.toml"
        cfg_path.write_text(
            (
                'machine_id = "test-mac"\n\n'
                "[[source]]\n"
                'adapter = "apple_notes"\n'
                f'src = {json.dumps(str(fixture))}\n'
                'sink = "live_notes"\n'
                'freeze_folders = ["Archive/Final"]\n'
                'freeze_stream = "writing"\n'
            ),
            encoding="utf-8",
        )
        code, tick_rep = capture_cli.run_tick(config_path=cfg_path, repo_root=self.root)
        self.assertEqual(code, 0, tick_rep)
        self.assertTrue(tick_rep["ok"])
        self.assertEqual(len(tick_rep["sources"]), 1)
        src_rep = tick_rep["sources"][0]
        self.assertEqual(src_rep["sink"], "live_notes")
        self.assertEqual(src_rep["live_notes"]["unchanged"], 2)
        self.assertEqual(src_rep["live_notes"]["frozen"], 0)

        # 3. Unsupported adapter with sink="live_notes" cleanly fails with exit 2.
        dummy_jsonl = self.base / "dummy.jsonl"
        dummy_jsonl.write_text("{}\n", encoding="utf-8")
        p_bad = _run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root),
            "run", "codex", "--src", str(dummy_jsonl), "--sink", "live_notes",
        ])
        self.assertEqual(p_bad.returncode, 2)

        # 4. Backward compatibility: apple_notes with sink="local" still writes snapshot_diff to 01-memory/notes/.
        local_root = _make_temp_repo(self.base, "local_compat_repo")
        local_rep = capture_cli.run_adapter(
            "apple_notes", fixture, sink="local", repo_root=local_root
        )
        self.assertTrue(local_rep["ok"], local_rep)
        self.assertEqual(local_rep["written"], 2)
        self.assertNotIn("live_notes", local_rep)
        self.assertTrue((local_root / "vault" / "01-memory" / "notes" / "2026-12-27.md").is_file())
        self.assertTrue(validate_memory_dir(local_root / "vault" / "01-memory").ok)


if __name__ == "__main__":
    unittest.main()
