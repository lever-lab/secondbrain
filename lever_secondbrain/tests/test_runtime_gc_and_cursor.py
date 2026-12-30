#!/usr/bin/env python3
"""Tests for global lifecycle GC, multi-gen log rotation, and cursor meta compaction."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import cursor as C
from lever_secondbrain.capture.adapters.platforms.agy import AgyAdapter
from lever_secondbrain.runtime import audit as A
from lever_secondbrain.runtime import gc as GC
from lever_secondbrain.runtime import jobs as J
from lever_secondbrain.runtime import planes as P

REPO = Path(__file__).resolve().parents[2]


def _make_repo(tmp_root: Path) -> Path:
    root = (tmp_root / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / ".runtime" / "logs").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    (root / ".runtime" / "cache").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    for rel in (
        "vault/00-principles/sub-principles",
        "vault/01-memory/dialogue",
        "vault/02-spaces/cognition/formal",
        "vault/02-spaces/assets",
        "vault/02-spaces/state/live-notes/_archived",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "vault" / "00-principles" / "00-personal-principles.md").write_text("# Principles\n", encoding="utf-8")
    return root


def _set_age_days(path: Path, days: float, now_ts: float) -> None:
    ts = now_ts - days * 86400.0
    os.utime(path, (ts, ts))


class RuntimeGCAndCursorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        for dirpath, _, filenames in os.walk(self.root):
            try:
                os.chmod(dirpath, 0o755)
            except OSError:
                pass
            for name in filenames:
                try:
                    os.chmod(Path(dirpath) / name, 0o644)
                except OSError:
                    pass
        self.tmp.cleanup()

    def test_hard_plane_immunity_and_malformed_backup_toml_fail_closed(self) -> None:
        now_ts = time.time()
        # Plant *.tmp files in immutable, protected, custom-immutable, and formal backup dirs.
        mem_file = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-01.tmp"
        prin_file = self.root / "vault" / "00-principles" / "keep.tmp"
        prot_file = self.root / "vault" / "\u6211\u7684\u8bb0\u5f55" / "secret.tmp"
        custom_imm = self.root / "vault" / "custom-imm" / "locked.tmp"
        prot_file.parent.mkdir(parents=True, exist_ok=True)
        custom_imm.parent.mkdir(parents=True, exist_ok=True)
        for fp in (mem_file, prin_file, prot_file, custom_imm):
            fp.write_text("do not delete\n", encoding="utf-8")
            _set_age_days(fp, 30, now_ts)

        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nimmutable = ["vault/custom-imm"]\n',
            encoding="utf-8",
        )

        # Formal backup.local_dir placed inside .runtime/backups; age binary is NOT on PATH.
        formal_dir = self.root / ".runtime" / "backups"
        formal_dir.mkdir(parents=True, exist_ok=True)
        formal_snap = formal_dir / "secondbrain-v2-2026-12-01.tar.zst.age"
        formal_snap.write_text("encrypted snapshot\n", encoding="utf-8")
        _set_age_days(formal_snap, 60, now_ts)
        (self.root / ".runtime" / "backup.toml").write_text(
            '[backup]\nrecipient_file = "/nonexistent/age.pub"\nlocal_dir = ".runtime/backups"\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "state" / "backup_status.json").write_text(
            json.dumps({"ok": True, "last_run": dt.datetime.now().astimezone().isoformat(timespec="seconds")}),
            encoding="utf-8",
        )

        with mock.patch("shutil.which", return_value=None):
            rep = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertTrue(rep["ok"])
        for fp in (mem_file, prin_file, prot_file, custom_imm, formal_snap):
            self.assertTrue(fp.is_file(), f"protected file was deleted: {fp}")

        # Direct deletion guard raises PlaneViolationError on immutable targets.
        policy = P.resolve_planes(self.root)
        with self.assertRaises(P.PlaneViolationError):
            GC._safe_remove_ephemeral_target(mem_file, policy=policy, formal_backup_dir=formal_dir)

        # Malformed backup.toml fails closed even if stale .runtime/tmp/ exists.
        stale_tmp = self.root / ".runtime" / "tmp" / "stale.txt"
        stale_tmp.parent.mkdir(parents=True, exist_ok=True)
        stale_tmp.write_text("stale\n", encoding="utf-8")
        _set_age_days(stale_tmp, 30, now_ts)
        (self.root / ".runtime" / "backup.toml").write_text("= invalid toml [\n", encoding="utf-8")

        with self.assertRaises(GC.GCError):
            GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertTrue(stale_tmp.is_file())

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            code = GC.main(["--root", str(self.root), "run", "--apply"])
        self.assertEqual(code, 2)
        self.assertIn("malformed backup.toml", err_buf.getvalue())

    def test_dry_run_default_temp_pruning_and_backup_status_gating(self) -> None:
        now_ts = time.time()
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\ntemp_ttl_days = 7\ntemp_backup_ttl_days = 14\n",
            encoding="utf-8",
        )
        old_tmp = self.root / ".runtime" / "tmp" / "sub" / "old.txt"
        fresh_tmp = self.root / ".runtime" / "tmp" / "fresh.txt"
        old_rebuild = self.root / ".runtime" / "state" / ".fts5.rebuild.1234"
        old_upper = self.root / ".runtime" / "state" / ".upper_fts.rebuild.5678"
        old_dot_tmp = self.root / ".runtime" / "cache" / "artifact.tmp"
        old_tmp.parent.mkdir(parents=True, exist_ok=True)
        for fp in (old_tmp, fresh_tmp, old_rebuild, old_upper, old_dot_tmp):
            fp.write_text("temp\n", encoding="utf-8")
        for fp in (old_tmp, old_tmp.parent, old_rebuild, old_upper, old_dot_tmp):
            _set_age_days(fp, 10, now_ts)
        _set_age_days(fresh_tmp, 1, now_ts)

        manual_backup = self.root / ".runtime" / "backups" / "manual-2026.tar.gz"
        tmp_backup_dir = self.root / ".runtime" / "tmp-backup-old"
        tmp_backup_file = tmp_backup_dir / "dump.tar"
        manual_backup.parent.mkdir(parents=True, exist_ok=True)
        tmp_backup_dir.mkdir(parents=True, exist_ok=True)
        manual_backup.write_text("manual\n", encoding="utf-8")
        tmp_backup_file.write_text("dump\n", encoding="utf-8")
        _set_age_days(manual_backup, 20, now_ts)
        _set_age_days(tmp_backup_file, 20, now_ts)
        _set_age_days(tmp_backup_dir, 20, now_ts)

        # CLI `gc run` defaults to --dry-run and deletes nothing.
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc = GC.main(["--root", str(self.root), "run", "--json"])
        self.assertEqual(rc, 0)
        dry_rep = json.loads(out_buf.getvalue())
        self.assertTrue(dry_rep["dry_run"])
        self.assertFalse(dry_rep["applied"])
        self.assertEqual(len(dry_rep["temp_items"]), 4)
        self.assertEqual(len(dry_rep["skipped_temp_backups"]), 2)
        self.assertEqual(len(dry_rep["temp_backups"]), 0)
        self.assertTrue(old_tmp.is_file())
        self.assertTrue(manual_backup.is_file())

        # Failed backup_status.json still blocks temp backup pruning.
        (self.root / ".runtime" / "state" / "backup_status.json").write_text(
            json.dumps({"ok": False, "last_run": dt.datetime.fromtimestamp(now_ts).astimezone().isoformat()}),
            encoding="utf-8",
        )
        apply_no_ok = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertEqual(len(apply_no_ok["pruned_temp_items"]), 4)
        self.assertFalse(old_tmp.exists())
        self.assertFalse(old_tmp.parent.exists())
        self.assertFalse(old_rebuild.exists())
        self.assertFalse(old_upper.exists())
        self.assertFalse(old_dot_tmp.exists())
        self.assertTrue(fresh_tmp.is_file())
        self.assertTrue(manual_backup.is_file())
        self.assertTrue(tmp_backup_dir.is_dir())

        # Older ok=true snapshot (older than manual_backup) still blocks pruning.
        older_ok = dt.datetime.fromtimestamp(now_ts - 25 * 86400.0).astimezone().isoformat(timespec="seconds")
        (self.root / ".runtime" / "state" / "backup_status.json").write_text(
            json.dumps({"ok": True, "last_run": older_ok}),
            encoding="utf-8",
        )
        rep_older_ok = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertEqual(len(rep_older_ok["pruned_temp_backups"]), 0)
        self.assertTrue(manual_backup.is_file())

        # Newer ok=true snapshot unlocks temp backup pruning under --apply.
        newer_ok = dt.datetime.fromtimestamp(now_ts - 1 * 86400.0).astimezone().isoformat(timespec="seconds")
        (self.root / ".runtime" / "state" / "backup_status.json").write_text(
            json.dumps({"ok": True, "last_run": newer_ok}),
            encoding="utf-8",
        )
        rep_applied = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertEqual(len(rep_applied["pruned_temp_backups"]), 2)
        self.assertFalse(manual_backup.exists())
        self.assertFalse(tmp_backup_dir.exists())

    def test_multi_gen_log_rotation_and_non_blocking_jobs_audit(self) -> None:
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 128\nlog_rotations = 3\n",
            encoding="utf-8",
        )

        # Direct rotate_log_file shifts .1 -> .2 -> .3 and drops .4+.
        nightly = logs_dir / "scheduled_nightly.log"
        nightly.write_text("gen0-" + ("x" * 200), encoding="utf-8")
        (logs_dir / "scheduled_nightly.log.1").write_text("gen1", encoding="utf-8")
        (logs_dir / "scheduled_nightly.log.2").write_text("gen2", encoding="utf-8")
        (logs_dir / "scheduled_nightly.log.3").write_text("gen3", encoding="utf-8")
        (logs_dir / "scheduled_nightly.log.4").write_text("gen4", encoding="utf-8")
        self.assertTrue(GC.rotate_log_file(nightly, max_bytes=128, keep=3))
        self.assertFalse(nightly.exists())
        self.assertTrue((logs_dir / "scheduled_nightly.log.1").read_text(encoding="utf-8").startswith("gen0-"))
        self.assertEqual((logs_dir / "scheduled_nightly.log.2").read_text(encoding="utf-8"), "gen1")
        self.assertEqual((logs_dir / "scheduled_nightly.log.3").read_text(encoding="utf-8"), "gen2")
        self.assertFalse((logs_dir / "scheduled_nightly.log.4").exists())

        # CLI rotate-logs rotates remaining oversized target logs.
        cap_log = logs_dir / "capture_tick.log"
        cap_log.write_text("z" * 256, encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = GC.main(["--root", str(self.root), "rotate-logs", "--apply", "--json"])
        self.assertEqual(rc, 0)
        rot_rep = json.loads(buf.getvalue())
        self.assertEqual(len(rot_rep["rotated_logs"]), 1)
        self.assertTrue((logs_dir / "capture_tick.log.1").is_file())

        # jobs._append_log and audit.record_access auto-rotate on write.
        jobs_log = logs_dir / "jobs.log"
        jobs_log.write_text("j" * 200 + "\n", encoding="utf-8")
        J._append_log(self.root, {"event": "after_rotate"})
        self.assertTrue((logs_dir / "jobs.log.1").is_file())
        self.assertIn("after_rotate", jobs_log.read_text(encoding="utf-8"))

        audit_log = logs_dir / "recall_audit.jsonl"
        audit_log.write_text("a" * 200 + "\n", encoding="utf-8")
        self.assertTrue(A.record_access(self.root, module="recall", cmd="sb_recall", hits=1))
        self.assertTrue((logs_dir / "recall_audit.jsonl.1").is_file())
        self.assertIn("sb_recall", audit_log.read_text(encoding="utf-8"))

        # Corrupt hardening.toml falls back to defaults without breaking append.
        (self.root / ".runtime" / "hardening.toml").write_text("[gc\nbad =", encoding="utf-8")
        self.assertTrue(A.record_access(self.root, module="recall", cmd="fallback_ok", hits=0))
        self.assertIn("fallback_ok", audit_log.read_text(encoding="utf-8"))

        # os.replace PermissionError under concurrency never breaks log appending.
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 64\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        with mock.patch("os.replace", side_effect=PermissionError("WinError 32 simulated lock")):
            J._append_log(self.root, {"event": "concurrent_job_append"})
            ok_audit = A.record_access(self.root, module="query", cmd="concurrent_audit", hits=2)
        self.assertTrue(ok_audit)
        self.assertIn("concurrent_job_append", jobs_log.read_text(encoding="utf-8"))
        self.assertIn("concurrent_audit", audit_log.read_text(encoding="utf-8"))

    def test_monthly_checklist_curated_protection_and_0555_readonly_status(self) -> None:
        now_ts = time.time()
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nidle_dir_warn_mb = 1\narchive_review_days = 90\nlog_max_bytes = 100\n",
            encoding="utf-8",
        )

        # Idle .runtime subdir > 1 MiB
        idle_dir = self.root / ".runtime" / "hindsight-data"
        idle_dir.mkdir(parents=True, exist_ok=True)
        (idle_dir / "blob.bin").write_bytes(b"x" * (1200 * 1024))

        # Superseded cognition page (curated)
        sup_page = self.root / "vault" / "02-spaces" / "cognition" / "formal" / "old-idea.md"
        sup_page.write_text(
            '<!-- sb-c page: {"authority": "superseded", "superseded_by": "formal/new-idea.md", "superseded_at": "2026-01-01"} -->\n# Old\n',
            encoding="utf-8",
        )

        # Retired & superseded assets (curated)
        reg_file = self.root / "vault" / "02-spaces" / "assets" / "asset-registry.md"
        reg_file.write_text(
            "# Asset Registry\n\n## Assets\n"
            "| ID | Title | Category | Status | URI | Origin | Topics | Summary | Governance | Updated |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| `A-20260101-001` | Old Draft | report | retired | `asset://m/old.md` | manual | - | old | - | 2026-01-01 |\n"
            "| `A-20260102-001` | V1 Spec | spec | superseded | `asset://m/v1.md` | manual | - | v1 | - | 2026-01-02 |\n",
            encoding="utf-8",
        )

        # Archived live-notes (>90d vs <90d)
        old_arch = self.root / "vault" / "02-spaces" / "state" / "live-notes" / "_archived" / "old-note.md"
        new_arch = self.root / "vault" / "02-spaces" / "state" / "live-notes" / "_archived" / "recent-note.md"
        old_ts_iso = dt.datetime.fromtimestamp(now_ts - 120 * 86400.0).astimezone().isoformat(timespec="seconds")
        new_ts_iso = dt.datetime.fromtimestamp(now_ts - 10 * 86400.0).astimezone().isoformat(timespec="seconds")
        old_arch.write_text(f"---\nstatus: archived\narchived_at: {old_ts_iso}\n---\nold body\n", encoding="utf-8")
        new_arch.write_text(f"---\nstatus: archived\narchived_at: {new_ts_iso}\n---\nnew body\n", encoding="utf-8")

        # Oversized log + legacy bloat cursor
        (self.root / ".runtime" / "logs" / "jobs.log").write_text("log" * 100, encoding="utf-8")
        C.default_cursor_path(self.root).write_text(
            json.dumps({
                "version": 1,
                "files": {
                    "agy|/tmp/a.jsonl": {
                        "mtime_ns": 1,
                        "size": 100,
                        "last_run_at": "2026-12-30T00:00:00+00:00",
                        "meta": {"last_user_content": "hello"},
                    }
                },
            }),
            encoding="utf-8",
        )

        checklist = GC.generate_checklist(self.root, now=now_ts)
        self.assertTrue(checklist["read_only"])
        self.assertEqual(len(checklist["idle_dirs"]), 1)
        self.assertEqual(checklist["idle_dirs"][0]["name"], "hindsight-data")
        self.assertEqual(len(checklist["superseded_cognition"]), 1)
        self.assertEqual(len(checklist["retired_or_superseded_assets"]), 2)
        self.assertEqual(len(checklist["archived_live_notes"]), 1)
        self.assertEqual(checklist["count"], 5)
        self.assertTrue(all(not item["auto_deletable"] for item in checklist["items"]))

        # Even gc run --apply NEVER deletes curated checklist items or idle dirs.
        applied = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertTrue(sup_page.is_file())
        self.assertTrue(reg_file.is_file())
        self.assertTrue(old_arch.is_file())
        self.assertTrue(idle_dir.is_dir())
        self.assertTrue(applied["cursor_compaction"]["changed"])

        # 0555-safe read-only collect_gc_status
        logs_dir = self.root / ".runtime" / "logs"
        rt_dir = self.root / ".runtime"
        os.chmod(logs_dir, 0o555)
        os.chmod(rt_dir, 0o555)
        try:
            st = GC.collect_gc_status(self.root)
            self.assertEqual(
                set(st.keys()),
                {
                    "runtime_bytes",
                    "cursor_bytes",
                    "oversized_logs",
                    "idle_dirs_over_threshold",
                    "temp_items_reclaimable",
                    "checklist_count",
                    "cursor_compactable_entries",
                },
            )
            self.assertGreater(st["runtime_bytes"], 1024 * 1024)
            self.assertEqual(st["cursor_compactable_entries"], 0)
            self.assertEqual(len(st["idle_dirs_over_threshold"]), 1)
        finally:
            os.chmod(rt_dir, 0o755)
            os.chmod(logs_dir, 0o755)

    def test_lossless_337kb_cursor_meta_migration_and_agy_dedup_continuity(self) -> None:
        huge_prompt = "Z" * (337 * 1024)
        huge_sha = hashlib.sha256(huge_prompt.encode("utf-8")).hexdigest()
        transcript = self.base / "agy_brain" / "sess-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        row1 = {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-30T10:00:00Z",
            "content": f"<USER_REQUEST>\n{huge_prompt}\n</USER_REQUEST>",
        }
        transcript.write_text(json.dumps(row1) + "\n", encoding="utf-8")

        # Write a legacy 337KB cursor with raw last_user_content and an oversized auxiliary field.
        ident = C.file_identity(transcript)
        legacy_cursor = {
            "version": 1,
            "files": {
                C.cursor_key("agy", transcript): {
                    "mtime_ns": ident["mtime_ns"],
                    "size": ident["size"],
                    "last_run_at": "2026-12-30T10:00:01+00:00",
                    "inode": ident["inode"],
                    "head_sha256": ident["head_sha256"],
                    "byte_offset": ident["size"],
                    "meta": {
                        "lineno": 2,
                        "has_user_input": True,
                        "is_internal_workflow": False,
                        "last_user_content": huge_prompt,
                        "extra_bloat": "B" * 20000,
                    },
                }
            },
        }
        cpath = C.default_cursor_path(self.root)
        cpath.write_text(json.dumps(legacy_cursor, indent=2), encoding="utf-8")
        before_size = cpath.stat().st_size
        self.assertGreater(before_size, 330 * 1024)

        status_before = GC.collect_gc_status(self.root)
        self.assertEqual(status_before["cursor_compactable_entries"], 1)

        # Dry-run compaction reports savings without modifying disk.
        dry_cmp = C.compact_cursor(self.root, dry_run=True)
        self.assertTrue(dry_cmp["changed"])
        self.assertEqual(dry_cmp["compacted_entries"], 1)
        self.assertEqual(cpath.stat().st_size, before_size)

        # Apply compaction drops raw last_user_content -> last_user_sha256 and wraps extra_bloat losslessly.
        applied_cmp = C.compact_cursor(self.root, dry_run=False)
        self.assertTrue(applied_cmp["changed"])
        self.assertLess(cpath.stat().st_size, 8192)
        compacted_raw = json.loads(cpath.read_text(encoding="utf-8"))
        entry_meta = next(iter(compacted_raw["files"].values()))["meta"]
        self.assertNotIn("last_user_content", entry_meta)
        self.assertEqual(entry_meta["last_user_sha256"], huge_sha)
        self.assertIn(C.ZLIB_ENVELOPE_KEY, entry_meta["extra_bloat"])
        self.assertLessEqual(len(json.dumps(entry_meta["extra_bloat"]).encode("utf-8")), 4096)

        # Resume AGY adapter after compaction with repeated identical prompt -> 0 duplicate entries!
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "step_index": 1,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-30T10:01:00Z",
                "content": f"<USER_REQUEST>\n{huge_prompt}\n</USER_REQUEST>",
            }) + "\n")
            fh.write(json.dumps({
                "step_index": 2,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-30T10:02:00Z",
                "content": "<USER_REQUEST>\nfollow-up prompt\n</USER_REQUEST>",
            }) + "\n")

        loaded = C.load_cursor(self.root)
        off, prev_meta = C.safe_incremental_state(loaded, "agy", transcript)
        self.assertGreater(off, 0)
        self.assertEqual(prev_meta["extra_bloat"], "B" * 20000)
        res, _, new_meta = AgyAdapter().parse_file_incremental(
            transcript, start_offset=off, prev_meta=prev_meta
        )
        self.assertEqual([e.content for e in res.entries], ["follow-up prompt"])
        self.assertNotIn("last_user_content", new_meta)
        self.assertEqual(
            new_meta["last_user_sha256"],
            hashlib.sha256(b"follow-up prompt").hexdigest(),
        )

        # Direct resume with uncompacted legacy prev_meta also deduplicates via on-the-fly hashing.
        res_legacy, _, new_meta_legacy = AgyAdapter().parse_file_incremental(
            transcript,
            start_offset=off,
            prev_meta={"lineno": 2, "has_user_input": True, "last_user_content": huge_prompt},
        )
        self.assertEqual([e.content for e in res_legacy.entries], ["follow-up prompt"])
        self.assertNotIn("last_user_content", new_meta_legacy)

        # When ending on PLANNER_RESPONSE, last_user_sha256 is omitted (never stored as None).
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-30T10:03:00Z",
                "content": "assistant reply",
            }) + "\n")
        res2, _, new_meta2 = AgyAdapter().parse_file_incremental(transcript, start_offset=0)
        self.assertEqual(len(res2.entries), 3)
        self.assertNotIn("last_user_sha256", new_meta2)
        self.assertNotIn("last_user_content", new_meta2)

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_shell_scripts_syntax_and_multi_gen_rotation(self) -> None:
        scripts = (
            REPO / "scripts" / "capture_tick.sh",
            REPO / "scripts" / "run_locked_job.sh",
            REPO / "scripts" / "jobs" / "nightly.sh",
            REPO / "scripts" / "jobs" / "weekly.sh",
            REPO / "scripts" / "jobs" / "monthly.sh",
        )
        for sc in scripts:
            self.assertTrue(sc.is_file(), f"missing script: {sc}")
            subprocess.run(["bash", "-n", str(sc)], check=True)

        # Run capture_tick.sh with stubbed capture_sources.toml and small SB_LOG_MAX_BYTES to test .1/.2/.3
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "capture_sources.toml").write_text("", encoding="utf-8")
        log_file = logs_dir / "capture_tick.log"
        (logs_dir / "capture_tick.log.1").write_text("prev1\n", encoding="utf-8")
        (logs_dir / "capture_tick.log.2").write_text("prev2\n", encoding="utf-8")
        log_file.write_text("cur-" + ("x" * 100) + "\n", encoding="utf-8")

        env = dict(os.environ)
        env.update({
            "SB_REPO_ROOT": str(self.root),
            "SB_PYTHON": sys.executable,
            "PYTHONPATH": str(REPO),
            "SB_LOG_MAX_BYTES": "64",
            "SB_LOG_ROTATIONS": "3",
            "SB_SKIP_FTS_INDEX": "1",
        })
        proc = subprocess.run(
            ["/bin/bash", str(REPO / "scripts" / "capture_tick.sh")],
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue((logs_dir / "capture_tick.log.1").read_text(encoding="utf-8").startswith("cur-"))
        self.assertEqual((logs_dir / "capture_tick.log.2").read_text(encoding="utf-8"), "prev1\n")
        self.assertEqual((logs_dir / "capture_tick.log.3").read_text(encoding="utf-8"), "prev2\n")
        self.assertTrue(log_file.is_file())

    def test_cursor_concurrent_update_and_compaction_serialized(self) -> None:
        src_a = self.base / "src_a.jsonl"
        src_b = self.base / "src_b.jsonl"
        src_a.write_text('{"a": 1}\n', encoding="utf-8")
        src_b.write_text('{"b": 2}\n', encoding="utf-8")
        key_a = C.cursor_key("agy", src_a)
        key_b = C.cursor_key("agy", src_b)

        state = C.empty_cursor()
        C.mark_done(state, "agy", src_a, (100, 10), byte_offset=10, repo_root=self.root)
        # Seed raw legacy last_user_content directly on disk so compact_cursor has work to do.
        raw_disk = {
            "version": 1,
            "files": {
                key_a: {
                    "mtime_ns": 100,
                    "size": 10,
                    "last_run_at": "2026-12-30T10:00:00+00:00",
                    "byte_offset": 10,
                    "meta": {"last_user_content": "legacy prompt " * 200},
                }
            },
        }
        C.default_cursor_path(self.root).write_text(json.dumps(raw_disk, indent=2), encoding="utf-8")

        entered_mutator = threading.Event()
        release_mutator = threading.Event()
        compact_res: dict[str, object] = {}

        def _capture_update() -> None:
            def _mutate(st: dict) -> dict:
                entered_mutator.set()
                self.assertTrue(release_mutator.wait(timeout=5.0))
                C.mark_done(st, "agy", src_a, (200, 50), byte_offset=50, repo_root=self.root)
                C.mark_done(st, "agy", src_b, (300, 75), byte_offset=75, repo_root=self.root)
                return st

            C.update_cursor(self.root, _mutate)

        def _gc_compact() -> None:
            compact_res["out"] = C.compact_cursor(self.root, dry_run=False)

        t_cap = threading.Thread(target=_capture_update)
        t_cap.start()
        self.assertTrue(entered_mutator.wait(timeout=5.0))

        t_gc = threading.Thread(target=_gc_compact)
        t_gc.start()
        time.sleep(0.05)
        release_mutator.set()

        t_cap.join(timeout=5.0)
        t_gc.join(timeout=5.0)

        final_loaded = C.load_cursor(self.root)
        self.assertEqual(final_loaded["files"][key_a]["byte_offset"], 50)
        self.assertIn(key_b, final_loaded["files"])
        self.assertEqual(final_loaded["files"][key_b]["byte_offset"], 75)
        self.assertNotIn("last_user_content", final_loaded["files"][key_a].get("meta", {}))

    def test_cursor_reversible_zlib_roundtrip_and_limit_propagation(self) -> None:
        src = self.base / "roundtrip.jsonl"
        src.write_text('{"x": 1}\n', encoding="utf-8")
        ident = C.file_identity(src)
        big_str = "hello-resume-" * 1000
        big_list = [f"tok-{i}-" + ("x" * 20) for i in range(400)]
        big_dict = {"items": ["val-" * 80 for _ in range(40)], "nested": {"ok": True}}
        mid_str = "M" * 6000

        # Configure >4096 ceiling (8192) and verify mark_done/save_cursor/load_cursor honor it.
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\ncursor_meta_max_bytes = 8192\n",
            encoding="utf-8",
        )
        st = C.empty_cursor()
        C.mark_done(
            st,
            "agy",
            src,
            (ident["mtime_ns"], ident["size"]),
            inode=ident["inode"],
            head_sha256=ident["head_sha256"],
            byte_offset=ident["size"],
            meta={"mid": mid_str, "big_str": big_str, "big_list": big_list, "big_dict": big_dict},
            repo_root=self.root,
        )
        C.save_cursor(st, self.root)

        on_disk = json.loads(C.default_cursor_path(self.root).read_text(encoding="utf-8"))
        disk_meta = next(iter(on_disk["files"].values()))["meta"]
        self.assertEqual(disk_meta["mid"], mid_str)
        self.assertIn(C.ZLIB_ENVELOPE_KEY, disk_meta["big_str"])
        self.assertIn(C.ZLIB_ENVELOPE_KEY, disk_meta["big_list"])
        self.assertIn(C.ZLIB_ENVELOPE_KEY, disk_meta["big_dict"])
        self.assertEqual(C.compact_cursor(self.root, dry_run=True)["compacted_entries"], 0)

        loaded = C.load_cursor(self.root)
        off, prev_meta = C.safe_incremental_state(loaded, "agy", src)
        self.assertGreater(off, 0)
        self.assertEqual(prev_meta["mid"], mid_str)
        self.assertEqual(prev_meta["big_str"], big_str)
        self.assertEqual(prev_meta["big_list"], big_list)
        self.assertEqual(prev_meta["big_dict"], big_dict)

        # Configure <128 ceiling (80) -> no silent clamping to 128; incompressible/too-small preserved losslessly.
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\ncursor_meta_max_bytes = 80\n",
            encoding="utf-8",
        )
        st2 = C.empty_cursor()
        small_comp = "A" * 100
        C.mark_done(st2, "agy", src, (1, 1), meta={"s": small_comp}, repo_root=self.root)
        C.save_cursor(st2, self.root)
        on_disk2 = json.loads(C.default_cursor_path(self.root).read_text(encoding="utf-8"))
        disk_meta2 = next(iter(on_disk2["files"].values()))["meta"]
        self.assertIn(C.ZLIB_ENVELOPE_KEY, disk_meta2["s"])
        self.assertLessEqual(len(json.dumps(disk_meta2["s"]).encode("utf-8")), 80)
        self.assertEqual(C.load_cursor(self.root)["files"][C.cursor_key("agy", src)]["meta"]["s"], small_comp)

        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, max_field_bytes=0)
        with self.assertRaises(ValueError):
            C.mark_done(C.empty_cursor(), "agy", src, (1, 1), meta={"a": "b"}, max_field_bytes=-5)

    def test_malformed_sha256_rejected_and_recomputed_from_legacy(self) -> None:
        prompt = "exact repeated prompt"
        expected_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        transcript = self.base / "agy_brain" / "sess-badsha" / ".system_generated" / "logs" / "transcript_full.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(
            json.dumps({
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-30T10:00:00Z",
                "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>",
            }) + "\n",
            encoding="utf-8",
        )
        off = transcript.stat().st_size
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "step_index": 1,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-30T10:01:00Z",
                "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>",
            }) + "\n")

        # Malformed last_user_sha256 + valid legacy last_user_content -> AGY recomputes & deduplicates.
        res, _, new_meta = AgyAdapter().parse_file_incremental(
            transcript,
            start_offset=off,
            prev_meta={
                "lineno": 2,
                "has_user_input": True,
                "last_user_sha256": "NOT-A-VALID-SHA256",
                "last_user_content": prompt,
            },
        )
        self.assertEqual(res.entries, [])
        self.assertEqual(new_meta["last_user_sha256"], expected_sha)

        # cursor.py also rejects malformed last_user_sha256 and recomputes from legacy last_user_content.
        ident = C.file_identity(transcript)
        bad_cursor = {
            "version": 1,
            "files": {
                C.cursor_key("agy", transcript): {
                    "mtime_ns": ident["mtime_ns"],
                    "size": ident["size"],
                    "last_run_at": "2026-12-30T10:00:00+00:00",
                    "meta": {
                        "last_user_sha256": "ZZZZ" * 16,  # non-hex invalid
                        "last_user_content": prompt,
                    },
                }
            },
        }
        C.default_cursor_path(self.root).write_text(json.dumps(bad_cursor), encoding="utf-8")
        cmp_rep = C.compact_cursor(self.root, dry_run=False)
        self.assertTrue(cmp_rep["changed"])
        self.assertEqual(C.load_cursor(self.root)["files"][C.cursor_key("agy", transcript)]["meta"]["last_user_sha256"], expected_sha)

    def test_gc_preflight_symlink_tmp_and_temp_backup_classification(self) -> None:
        now_ts = time.time()
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\ntemp_ttl_days = 7\ntemp_backup_ttl_days = 14\n[planes]\ncurated = [\".runtime/tmp-nested/keep_curated\"]\nimmutable = [\".runtime/capture_cursor.json\"]\n",
            encoding="utf-8",
        )

        # 1. Nested non-ephemeral curated dir inside temp backup -> entire candidate rejected without partial unlink.
        nested_dir = self.root / ".runtime" / "tmp-nested"
        ephemeral_sibling = nested_dir / "ephemeral.txt"
        curated_child = nested_dir / "keep_curated"
        ephemeral_sibling.parent.mkdir(parents=True, exist_ok=True)
        curated_child.mkdir(parents=True, exist_ok=True)
        ephemeral_sibling.write_text("must survive because sibling is curated\n", encoding="utf-8")
        _set_age_days(ephemeral_sibling, 30, now_ts)
        _set_age_days(curated_child, 30, now_ts)
        _set_age_days(nested_dir, 30, now_ts)
        (self.root / ".runtime" / "state" / "backup_status.json").write_text(
            json.dumps({"ok": True, "last_run": dt.datetime.fromtimestamp(now_ts - 86400).astimezone().isoformat()}),
            encoding="utf-8",
        )

        # 2. .runtime/tmp/pre-backup.tar must obey temp_backup_ttl_days + backup_status.json gating.
        tmp_dir = self.root / ".runtime" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        pre_backup = tmp_dir / "pre-backup.tar"
        pre_backup.write_text("archive\n", encoding="utf-8")
        _set_age_days(pre_backup, 10, now_ts)  # >7d general temp TTL, <14d backup TTL -> MUST NOT prune!

        # 3. Protected immutable capture_cursor.json -> GC refuses/skips compaction with zero mutation.
        cpath = C.default_cursor_path(self.root)
        cpath.write_text(
            json.dumps({
                "version": 1,
                "files": {
                    "agy|/tmp/x.jsonl": {
                        "mtime_ns": 1,
                        "size": 1,
                        "last_run_at": "2026-12-30T00:00:00+00:00",
                        "meta": {"last_user_content": "protected raw"},
                    }
                },
            }),
            encoding="utf-8",
        )
        raw_cursor_before = cpath.read_text(encoding="utf-8")

        rep = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertFalse(rep["ok"])
        self.assertTrue(ephemeral_sibling.is_file())
        self.assertTrue(curated_child.is_dir())
        self.assertTrue(pre_backup.is_file())
        self.assertEqual(cpath.read_text(encoding="utf-8"), raw_cursor_before)
        self.assertTrue(rep["cursor_compaction"].get("skipped"))

        # 4. Symlinked .runtime/tmp -> .runtime/logs must NEVER delete logs!
        shutil.rmtree(tmp_dir)
        log_target = self.root / ".runtime" / "logs" / "precious.log"
        log_target.write_text("keep log\n", encoding="utf-8")
        _set_age_days(log_target, 30, now_ts)
        if os.name != "nt":
            os.symlink(self.root / ".runtime" / "logs", tmp_dir)
            GC.run_gc(self.root, apply=True, now=now_ts)
            self.assertTrue(log_target.is_file())

    def test_log_rotation_plane_refusal_permission_recovery_and_concurrency(self) -> None:
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[gc]\nlog_max_bytes = 64\nlog_rotations = 3\n[planes]\nimmutable = [".runtime/logs/jobs.log.1"]\n',
            encoding="utf-8",
        )
        jobs_log = logs_dir / "jobs.log"
        jobs_gen1 = logs_dir / "jobs.log.1"
        jobs_log.write_text("active-" + ("x" * 100) + "\n", encoding="utf-8")
        jobs_gen1.write_text("protected-gen1\n", encoding="utf-8")

        with self.assertRaises(P.PlaneViolationError):
            GC.rotate_log_file(jobs_log, max_bytes=64, keep=3, repo_root=self.root)
        self.assertEqual(jobs_gen1.read_text(encoding="utf-8"), "protected-gen1\n")
        self.assertTrue(jobs_log.is_file())

        # jobs._append_log stops rotation without touching jobs.log.1 and still appends.
        J._append_log(self.root, {"event": "still_appended"})
        self.assertEqual(jobs_gen1.read_text(encoding="utf-8"), "protected-gen1\n")
        self.assertIn("still_appended", jobs_log.read_text(encoding="utf-8"))

        # Recoverable rotation under consecutive PermissionErrors (and mid-shift error).
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 32\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        rec_log = logs_dir / "audit_test.log"
        rec_log.write_text("active-" + ("y" * 64), encoding="utf-8")
        (logs_dir / "audit_test.log.1").write_text("hist1", encoding="utf-8")
        (logs_dir / "audit_test.log.2").write_text("hist2", encoding="utf-8")
        (logs_dir / "audit_test.log.3").write_text("hist3", encoding="utf-8")

        with mock.patch("os.replace", side_effect=PermissionError("WinError 32 locked")):
            for _ in range(3):
                with self.assertRaises(PermissionError):
                    GC.rotate_log_file(rec_log, max_bytes=32, keep=3, repo_root=self.root)
        self.assertEqual((logs_dir / "audit_test.log.1").read_text(encoding="utf-8"), "hist1")
        self.assertEqual((logs_dir / "audit_test.log.2").read_text(encoding="utf-8"), "hist2")
        self.assertEqual((logs_dir / "audit_test.log.3").read_text(encoding="utf-8"), "hist3")

        # Mid-shift failure (fail on 3rd os.replace) rolls back cleanly to pre-rotation state.
        real_replace = os.replace
        calls = {"n": 0}

        def _fail_third(src, dst):
            calls["n"] += 1
            if calls["n"] == 3:
                raise PermissionError("mid-shift simulated failure")
            return real_replace(src, dst)

        with mock.patch("os.replace", side_effect=_fail_third):
            with self.assertRaises(PermissionError):
                GC.rotate_log_file(rec_log, max_bytes=32, keep=3, repo_root=self.root)
        self.assertEqual((logs_dir / "audit_test.log.1").read_text(encoding="utf-8"), "hist1")
        self.assertEqual((logs_dir / "audit_test.log.2").read_text(encoding="utf-8"), "hist2")
        self.assertEqual((logs_dir / "audit_test.log.3").read_text(encoding="utf-8"), "hist3")
        self.assertTrue(rec_log.read_text(encoding="utf-8").startswith("active-"))

        # Concurrent append + rotation loses zero records.
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 256\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        audit_path = A.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()
        append_errors: list[Exception] = []

        def _writer() -> None:
            try:
                for idx in range(40):
                    A.record_access(self.root, module="query", cmd=f"c{idx}", hits=idx)
            except Exception as exc:  # pragma: no cover
                append_errors.append(exc)

        def _rotator() -> None:
            try:
                for _ in range(10):
                    GC.rotate_log_file(audit_path, max_bytes=256, keep=3, repo_root=self.root, blocking=True)
                    time.sleep(0.002)
            except Exception as exc:  # pragma: no cover
                append_errors.append(exc)

        tw = threading.Thread(target=_writer)
        tr = threading.Thread(target=_rotator)
        tw.start()
        tr.start()
        tw.join(timeout=10.0)
        tr.join(timeout=10.0)
        self.assertEqual(append_errors, [])
        self.assertTrue(audit_path.is_file() or (logs_dir / "recall_audit.jsonl.1").is_file())

    def test_append_log_with_rotation_no_lockfile_below_threshold(self) -> None:
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 200\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        audit_path = A.audit_log_path(self.root)
        lock_path = GC.log_lock_path(audit_path)
        if audit_path.exists():
            audit_path.unlink()
        if lock_path.exists():
            lock_path.unlink()

        self.assertTrue(GC.append_log_with_rotation(audit_path, b'{"event":"small1"}\n', repo_root=self.root))
        self.assertFalse(lock_path.exists())
        self.assertTrue(audit_path.is_file())

        # Cross >= max_bytes so the next append rotates under the shared lock.
        self.assertTrue(
            GC.append_log_with_rotation(audit_path, b'{"pad":"' + (b"x" * 200) + b'"}\n', repo_root=self.root)
        )
        self.assertFalse(lock_path.exists())
        self.assertTrue(GC.append_log_with_rotation(audit_path, b'{"event":"after"}\n', repo_root=self.root))
        self.assertTrue(lock_path.exists())
        self.assertTrue((logs_dir / "recall_audit.jsonl.1").is_file())
        self.assertIn("after", audit_path.read_text(encoding="utf-8"))

    def test_literal_envelope_key_roundtrip_and_deferred_mark_done_limit(self) -> None:
        import base64
        import zlib

        src = self.base / "literal_roundtrip.jsonl"
        src.write_text('{"k": 1}\n', encoding="utf-8")
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\ncursor_meta_max_bytes = 8192\n",
            encoding="utf-8",
        )
        fake_b64 = base64.b64encode(zlib.compress(b'{"hijacked": true}')).decode("ascii")
        literal_small = {C.ZLIB_ENVELOPE_KEY: fake_b64}
        literal_escaped = {C.LITERAL_ESCAPE_KEY: "nested-literal"}
        literal_oversized = {C.ZLIB_ENVELOPE_KEY: "L" * 10000}
        mid_5000 = "M" * 5000

        # mark_done without repo_root defers limit compression to save_cursor(..., repo_root=...).
        st = C.empty_cursor()
        C.mark_done(
            st,
            "agy",
            src,
            (10, 10),
            meta={
                "mid": mid_5000,
                "lit_small": literal_small,
                "lit_esc": literal_escaped,
                "lit_big": literal_oversized,
            },
        )
        self.assertEqual(st["files"][C.cursor_key("agy", src)]["meta"]["mid"], mid_5000)
        C.save_cursor(st, self.root)

        on_disk = json.loads(C.default_cursor_path(self.root).read_text(encoding="utf-8"))
        disk_meta = on_disk["files"][C.cursor_key("agy", src)]["meta"]
        self.assertEqual(disk_meta["mid"], mid_5000)
        self.assertEqual(disk_meta["lit_small"], {C.LITERAL_ESCAPE_KEY: literal_small})
        self.assertEqual(disk_meta["lit_esc"], {C.LITERAL_ESCAPE_KEY: literal_escaped})
        self.assertIn(C.ZLIB_ENVELOPE_KEY, disk_meta["lit_big"])
        self.assertEqual(C.compact_cursor(self.root, dry_run=True)["compacted_entries"], 0)

        loaded = C.load_cursor(self.root)
        loaded_meta = loaded["files"][C.cursor_key("agy", src)]["meta"]
        self.assertEqual(loaded_meta["mid"], mid_5000)
        self.assertEqual(loaded_meta["lit_small"], literal_small)
        self.assertEqual(loaded_meta["lit_esc"], literal_escaped)
        self.assertEqual(loaded_meta["lit_big"], literal_oversized)

    def test_append_log_plane_refusal_non_regular_and_rotating_recovery(self) -> None:
        from lever_secondbrain.runtime.filelock import lock_file, unlock_file

        # 1. append_log_with_rotation refuses immutable/curated targets on fast, locked, and contended paths
        #    with ZERO files, directories, or lockfiles created.
        imm_new = self.root / "vault" / "00-principles" / "forbidden_dir" / "bad.log"
        with self.assertRaises(P.PlaneViolationError):
            GC.append_log_with_rotation(imm_new, b"nope\n", repo_root=self.root)
        self.assertFalse(imm_new.parent.exists())
        self.assertFalse(GC.log_lock_path(imm_new).exists())

        curated_log = self.root / "vault" / "02-spaces" / "assets" / "curated.log"
        curated_log.write_text("keep\n", encoding="utf-8")
        with self.assertRaises(P.PlaneViolationError):
            GC.append_log_with_rotation(curated_log, b"nope\n", repo_root=self.root)
        self.assertEqual(curated_log.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse(GC.log_lock_path(curated_log).exists())

        # Contended lock fallback also refuses non-ephemeral targets before writing.
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[gc]\nlog_max_bytes = 64\n[planes]\nimmutable = [".runtime/logs/locked_imm.log"]\n',
            encoding="utf-8",
        )
        locked_imm = self.root / ".runtime" / "logs" / "locked_imm.log"
        locked_imm.write_text("imm\n", encoding="utf-8")
        lpath = GC.log_lock_path(locked_imm)
        with lpath.open("a+", encoding="utf-8") as fh:
            lock_file(fh, exclusive=True, blocking=False)
            try:
                with self.assertRaises(P.PlaneViolationError):
                    GC.append_log_with_rotation(locked_imm, b"nope\n", repo_root=self.root)
            finally:
                unlock_file(fh)
        self.assertEqual(locked_imm.read_text(encoding="utf-8"), "imm\n")

        # Missing repo policy outside any repo fails closed.
        outside_log = self.base / "no_repo" / "plain.log"
        with self.assertRaises(P.PlaneViolationError):
            GC.append_log_with_rotation(outside_log, b"nope\n")
        self.assertFalse(outside_log.exists())

        # 2. Non-regular .1 directory participant is rejected before any rename.
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 32\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        dir_test = self.root / ".runtime" / "logs" / "dir_guard.log"
        dir_test.write_text("A" * 64, encoding="utf-8")
        bad_gen1 = self.root / ".runtime" / "logs" / "dir_guard.log.1"
        bad_gen1.mkdir()
        with self.assertRaises(GC.GCError):
            GC.rotate_log_file(dir_test, max_bytes=32, keep=3, repo_root=self.root)
        self.assertTrue(bad_gen1.is_dir())
        self.assertTrue(dir_test.is_file())

        # 3. Pre-existing .rotating recovery artifact is reconciled without clobbering.
        rec = self.root / ".runtime" / "logs" / "recover.log"
        stage = self.root / ".runtime" / "logs" / ".recover.log.rotating"
        stage.write_text("interrupted-gen1\n", encoding="utf-8")
        rec.write_text("new-active-" + ("z" * 40), encoding="utf-8")
        # When .1 is missing, stage is reconciled to .1 and active log rotates to .1 after shifting .1 -> .2.
        self.assertTrue(GC.rotate_log_file(rec, max_bytes=32, keep=3, repo_root=self.root))
        self.assertFalse(stage.exists())
        self.assertEqual((self.root / ".runtime" / "logs" / "recover.log.2").read_text(encoding="utf-8"), "interrupted-gen1\n")
        self.assertTrue((self.root / ".runtime" / "logs" / "recover.log.1").read_text(encoding="utf-8").startswith("new-active-"))

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_shell_rotation_failure_emits_stderr_warning(self) -> None:
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "capture_sources.toml").write_text("", encoding="utf-8")
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nimmutable = [".runtime/logs/capture_tick.log"]\n',
            encoding="utf-8",
        )
        log_file = logs_dir / "capture_tick.log"
        log_file.write_text("imm-" + ("x" * 100) + "\n", encoding="utf-8")

        env = dict(os.environ)
        env.update({
            "SB_REPO_ROOT": str(self.root),
            "SB_PYTHON": sys.executable,
            "PYTHONPATH": str(REPO),
            "SB_LOG_MAX_BYTES": "64",
            "SB_LOG_ROTATIONS": "3",
            "SB_SKIP_FTS_INDEX": "1",
        })
        proc = subprocess.run(
            ["/bin/bash", str(REPO / "scripts" / "capture_tick.sh")],
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("WARNING: log rotation failed for", proc.stderr)

    @unittest.skipIf(os.name == "nt", "POSIX symlink ancestor test")
    def test_log_rotation_allows_symlinked_parent_repo_root_and_rejects_internal_symlinks(self) -> None:
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 64\nlog_rotations = 3\n",
            encoding="utf-8",
        )
        parent_link = self.base / "parent_symlink"
        parent_link.symlink_to(self.root, target_is_directory=True)

        # Unresolved symlinked parent repo root works for both append_log_with_rotation and rotate_log_file.
        link_log = parent_link / ".runtime" / "logs" / "jobs.log"
        self.assertTrue(GC.append_log_with_rotation(link_log, b"first-" + (b"x" * 70) + b"\n", repo_root=parent_link))
        self.assertTrue(GC.append_log_with_rotation(link_log, b"second\n", repo_root=parent_link))
        self.assertTrue((parent_link / ".runtime" / "logs" / "jobs.log.1").is_file())

        (parent_link / ".runtime" / "logs" / "manual.log").write_text("M" * 100, encoding="utf-8")
        self.assertTrue(
            GC.rotate_log_file(parent_link / ".runtime" / "logs" / "manual.log", max_bytes=64, keep=3, repo_root=parent_link)
        )

        # Symlink inside .runtime/logs/ is still strictly rejected!
        target_real = self.root / ".runtime" / "logs" / "real_target.log"
        target_real.write_text("T" * 100, encoding="utf-8")
        sym_inside = parent_link / ".runtime" / "logs" / "sym_inside.log"
        sym_inside.symlink_to(target_real)
        with self.assertRaises(GC.GCError):
            GC.append_log_with_rotation(sym_inside, b"nope\n", repo_root=parent_link)
        with self.assertRaises(GC.GCError):
            GC.rotate_log_file(sym_inside, max_bytes=64, keep=3, repo_root=parent_link)

        # Internal symlink loop pointing back to repo_root must also be rejected with GCError.
        loop_dir = self.root / ".runtime" / "logs" / "loop"
        loop_dir.symlink_to(self.root, target_is_directory=True)
        loop_log = loop_dir / ".runtime" / "logs" / "jobs.log"
        with self.assertRaises(GC.GCError):
            GC.append_log_with_rotation(loop_log, b"nope\n", repo_root=self.root)
        with self.assertRaises(GC.GCError):
            GC.rotate_log_file(loop_log, max_bytes=64, keep=3, repo_root=self.root)

    def test_v1_literal_migration_uppercase_sha_and_incompressible_limit(self) -> None:
        import base64
        import zlib

        src = self.base / "v1_mig.jsonl"
        src.write_text('{"k": 1}\n', encoding="utf-8")
        ident = C.file_identity(src)
        fake_b64 = base64.b64encode(zlib.compress(b'{"hijacked": 1}')).decode("ascii")
        v1_lit_a = {C.LITERAL_ESCAPE_KEY: "v1-literal"}
        v1_lit_b = {C.ZLIB_ENVELOPE_KEY: fake_b64}
        prompt = "uppercase sha prompt"
        upper_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest().upper()

        # Legacy v1 cursor (no encoding_version) containing literal reserved keys and uppercase SHA-256.
        v1_cursor = {
            "version": 1,
            "files": {
                C.cursor_key("agy", src): {
                    "mtime_ns": ident["mtime_ns"],
                    "size": ident["size"],
                    "last_run_at": "2026-12-30T10:00:00+00:00",
                    "inode": ident["inode"],
                    "head_sha256": ident["head_sha256"],
                    "byte_offset": ident["size"],
                    "meta": {
                        "last_user_sha256": upper_sha,
                        "lit_a": v1_lit_a,
                        "lit_b": v1_lit_b,
                    },
                }
            },
        }
        cpath = C.default_cursor_path(self.root)
        cpath.write_text(json.dumps(v1_cursor, indent=2), encoding="utf-8")

        # load_cursor on v1 must NOT unwrap/decode reserved keys and must normalize uppercase sha to lower.
        loaded_v1 = C.load_cursor(self.root)
        m_v1 = loaded_v1["files"][C.cursor_key("agy", src)]["meta"]
        self.assertEqual(m_v1["last_user_sha256"], upper_sha.lower())
        self.assertEqual(m_v1["lit_a"], v1_lit_a)
        self.assertEqual(m_v1["lit_b"], v1_lit_b)

        # compact_cursor upgrades v1 -> encoding_version=2 losslessly.
        cmp_rep = C.compact_cursor(self.root, dry_run=False)
        self.assertTrue(cmp_rep["changed"])
        on_disk_v2 = json.loads(cpath.read_text(encoding="utf-8"))
        self.assertEqual(on_disk_v2["encoding_version"], 2)
        loaded_v2 = C.load_cursor(self.root)
        m_v2 = loaded_v2["files"][C.cursor_key("agy", src)]["meta"]
        self.assertEqual(m_v2["lit_a"], v1_lit_a)
        self.assertEqual(m_v2["lit_b"], v1_lit_b)
        self.assertEqual(C.compact_cursor(self.root, dry_run=True)["compacted_entries"], 0)

        # AGY adapter accepts uppercase 64-hex last_user_sha256 and normalizes to lowercase.
        transcript = self.base / "agy_brain" / "sess-upper" / ".system_generated" / "logs" / "transcript_full.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(
            json.dumps({
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-30T10:00:00Z",
                "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>",
            }) + "\n",
            encoding="utf-8",
        )
        off = transcript.stat().st_size
        with transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-30T10:01:00Z",
                "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>",
            }) + "\n")
        res_u, _, meta_u = AgyAdapter().parse_file_incremental(
            transcript,
            start_offset=off,
            prev_meta={"lineno": 2, "has_user_input": True, "last_user_sha256": upper_sha},
        )
        self.assertEqual(res_u.entries, [])
        self.assertEqual(meta_u["last_user_sha256"], upper_sha.lower())

        # Incompressible undersized limit raises explicit ValueError (no silent changed=False).
        high_entropy = "".join(chr(65 + (i * 7 + (i // 3)) % 26) for i in range(180))
        with self.assertRaises(ValueError):
            C.mark_done(C.empty_cursor(), "agy", src, (1, 1), meta={"he": high_entropy}, max_field_bytes=32)
        st_bad = C.empty_cursor()
        C.mark_done(st_bad, "agy", src, (1, 1), meta={"he": high_entropy})
        with self.assertRaises(ValueError):
            C.save_cursor(st_bad, self.root, max_field_bytes=32)
        C.save_cursor(st_bad, self.root)
        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, dry_run=True, max_field_bytes=32)

    def test_gc_backup_toml_dir_corrupt_append_recovery_and_empty_subdir_parity(self) -> None:
        now_ts = time.time()
        # 1. Directory backup.toml fails closed in _resolve_formal_backup_dir and append_log_with_rotation.
        backup_toml = self.root / ".runtime" / "backup.toml"
        backup_toml.mkdir()
        with self.assertRaises(GC.GCError):
            GC.run_gc(self.root, apply=False, now=now_ts)
        with self.assertRaises(GC.GCError):
            GC.append_log_with_rotation(self.root / ".runtime" / "logs" / "jobs.log", b"x\n", repo_root=self.root)
        backup_toml.rmdir()

        # Malformed backup.toml also fails closed in append_log_with_rotation.
        backup_toml.write_text("= invalid [\n", encoding="utf-8")
        with self.assertRaises(GC.GCError):
            GC.append_log_with_rotation(self.root / ".runtime" / "logs" / "jobs.log", b"x\n", repo_root=self.root)
        backup_toml.unlink()

        # 2. Interrupted shifted generation sequence (.bak + .3 + missing .2 + .rotating) recovers cleanly.
        logs_dir = self.root / ".runtime" / "logs"
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[gc]\nlog_max_bytes = 500\nlog_rotations = 3\ntemp_ttl_days = 7\n",
            encoding="utf-8",
        )
        rlog = logs_dir / "shift_rec.log"
        rstage = logs_dir / ".shift_rec.log.rotating"
        rbak = logs_dir / ".shift_rec.log.3.bak"
        rgen1 = logs_dir / "shift_rec.log.1"
        rgen3 = logs_dir / "shift_rec.log.3"
        rstage.write_text("active-was-rotating\n", encoding="utf-8")
        rgen1.write_text("old-gen1\n", encoding="utf-8")
        rgen3.write_text("old-gen2-shifted-to-3\n", encoding="utf-8")
        rbak.write_text("old-gen3-in-bak\n", encoding="utf-8")

        # Active log is absent, yet run_rotate_logs --file --apply reconciles .bak/.3/.rotating!
        rot_rep = GC.run_rotate_logs(self.root, file=rlog, max_bytes=500, keep=3, apply=True)
        self.assertTrue(rot_rep["ok"], rot_rep)
        self.assertFalse(rstage.exists())
        self.assertFalse(rbak.exists())
        self.assertEqual(rlog.read_text(encoding="utf-8"), "active-was-rotating\n")
        self.assertEqual(rgen1.read_text(encoding="utf-8"), "old-gen1\n")
        self.assertEqual((logs_dir / "shift_rec.log.2").read_text(encoding="utf-8"), "old-gen2-shifted-to-3\n")
        self.assertEqual(rgen3.read_text(encoding="utf-8"), "old-gen3-in-bak\n")

        # 3. Nested FIFO in _inspect_ephemeral_tree is rejected on POSIX.
        if os.name != "nt" and hasattr(os, "mkfifo"):
            fifo_dir = self.root / ".runtime" / "tmp-fifo-test"
            fifo_dir.mkdir(parents=True, exist_ok=True)
            fifo_path = fifo_dir / "pipe"
            os.mkfifo(fifo_path)
            ok, reason, _ = GC._inspect_ephemeral_tree(
                fifo_dir, policy=P.resolve_planes(self.root), formal_backup_dir=None
            )
            self.assertFalse(ok)
            self.assertIn("non_regular_file", reason or "")

        # 4. Dry-run and apply parity on stale empty tmp subdirs.
        sub_will_empty = self.root / ".runtime" / "tmp" / "sub_empty_after"
        sub_kept = self.root / ".runtime" / "tmp" / "sub_kept"
        sub_will_empty.mkdir(parents=True, exist_ok=True)
        sub_kept.mkdir(parents=True, exist_ok=True)
        old_f = sub_will_empty / "old.txt"
        fresh_f = sub_kept / "fresh.txt"
        old_f.write_text("old\n", encoding="utf-8")
        fresh_f.write_text("fresh\n", encoding="utf-8")
        _set_age_days(old_f, 10, now_ts)
        _set_age_days(sub_will_empty, 10, now_ts)
        _set_age_days(sub_kept, 10, now_ts)
        _set_age_days(fresh_f, 1, now_ts)

        dry_gc = GC.run_gc(self.root, apply=False, now=now_ts)
        apply_gc = GC.run_gc(self.root, apply=True, now=now_ts)
        self.assertEqual(dry_gc["stale_tmp_subdirs"], [".runtime/tmp/sub_empty_after"])
        self.assertEqual(apply_gc["pruned_tmp_subdirs"], dry_gc["stale_tmp_subdirs"])
        self.assertFalse(sub_will_empty.exists())
        self.assertTrue(sub_kept.is_dir())

    def test_transactional_cursor_preserves_corrupt_files_and_v2_rejects_corrupt_envelope(self) -> None:
        cpath = C.default_cursor_path(self.root)
        corrupt_json = "{corrupt json"
        cpath.write_text(corrupt_json, encoding="utf-8")

        # Transactional update_cursor & compact_cursor fail closed and preserve disk bytes.
        with self.assertRaises(ValueError):
            C.update_cursor(self.root, lambda st: st)
        self.assertEqual(cpath.read_text(encoding="utf-8"), corrupt_json)
        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, dry_run=False)
        self.assertEqual(cpath.read_text(encoding="utf-8"), corrupt_json)

        # Plain load_cursor keeps warning + empty fallback for resilience.
        self.assertEqual(C.load_cursor(self.root), C.empty_cursor())

        # Invalid shape also preserved by update_cursor / compact_cursor.
        bad_shape = json.dumps({"version": 1, "files": []})
        cpath.write_text(bad_shape, encoding="utf-8")
        with self.assertRaises(ValueError):
            C.update_cursor(self.root, lambda st: st)
        self.assertEqual(cpath.read_text(encoding="utf-8"), bad_shape)
        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, dry_run=True)

        # v2 cursor with undecodable/corrupt reserved ZLIB_ENVELOPE_KEY raises ValueError.
        v2_corrupt_env = {
            "version": 1,
            "encoding_version": 2,
            "files": {
                "agy|/tmp/corrupt.jsonl": {
                    "mtime_ns": 1,
                    "size": 10,
                    "last_run_at": "2026-12-30T10:00:00+00:00",
                    "meta": {"bad_env": {C.ZLIB_ENVELOPE_KEY: "not-valid-b64!"}},
                }
            },
        }
        cpath.write_text(json.dumps(v2_corrupt_env), encoding="utf-8")
        with self.assertRaises(ValueError):
            C.load_cursor(self.root)
        with self.assertRaises(ValueError):
            C.update_cursor(self.root, lambda st: st)
        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, dry_run=True)

    def test_cursor_sha256_limit_63_vs_64_unsupported_version_and_zlib_trailing_garbage(self) -> None:
        import base64
        import zlib

        src = self.base / "sha_limit.jsonl"
        src.write_text('{"k": 1}\n', encoding="utf-8")
        cpath = C.default_cursor_path(self.root)
        sha = hashlib.sha256(b"hello").hexdigest()

        # 1. max_field_bytes=63 rejects 64-byte last_user_sha256; max_field_bytes=64 accepts it.
        with self.assertRaises(ValueError):
            C.mark_done(C.empty_cursor(), "agy", src, (1, 1), meta={"last_user_sha256": sha}, max_field_bytes=63)
        st_64 = C.empty_cursor()
        C.mark_done(st_64, "agy", src, (1, 1), meta={"last_user_sha256": sha}, max_field_bytes=64)
        with self.assertRaises(ValueError):
            C.save_cursor(st_64, self.root, max_field_bytes=63)
        C.save_cursor(st_64, self.root, max_field_bytes=64)
        with self.assertRaises(ValueError):
            C.compact_cursor(self.root, dry_run=True, max_field_bytes=63)
        self.assertEqual(C.compact_cursor(self.root, dry_run=True, max_field_bytes=64)["compacted_entries"], 0)

        # 2. Unsupported or malformed encoding_version (e.g. 3, "2", True) fails without mutating file.
        for bad_ver in (3, "2", True, 0):
            future_cursor = {
                "version": 1,
                "encoding_version": bad_ver,
                "files": {
                    C.cursor_key("agy", src): {
                        "mtime_ns": 1,
                        "size": 1,
                        "last_run_at": "2026-12-30T10:00:00+00:00",
                    }
                },
            }
            raw_future = json.dumps(future_cursor)
            cpath.write_text(raw_future, encoding="utf-8")
            with self.assertRaises(ValueError):
                C.load_cursor(self.root)
            with self.assertRaises(ValueError):
                C.update_cursor(self.root, lambda st: st)
            with self.assertRaises(ValueError):
                C.compact_cursor(self.root, dry_run=False)
            self.assertEqual(cpath.read_text(encoding="utf-8"), raw_future)

        # 3. Zlib envelope with trailing garbage bytes (or concatenated stream) is rejected.
        valid_zlib = zlib.compress(json.dumps("ok").encode("utf-8"))
        for extra in (b"TRAILING_GARBAGE", valid_zlib):
            b64_dirty = base64.b64encode(valid_zlib + extra).decode("ascii")
            dirty_cursor = {
                "version": 1,
                "encoding_version": 2,
                "files": {
                    C.cursor_key("agy", src): {
                        "mtime_ns": 1,
                        "size": 1,
                        "last_run_at": "2026-12-30T10:00:00+00:00",
                        "meta": {"x": {C.ZLIB_ENVELOPE_KEY: b64_dirty}},
                    }
                },
            }
            cpath.write_text(json.dumps(dirty_cursor), encoding="utf-8")
            with self.assertRaises(ValueError):
                C.load_cursor(self.root)
            with self.assertRaises(ValueError):
                C.compact_cursor(self.root, dry_run=True)


if __name__ == "__main__":
    unittest.main()
