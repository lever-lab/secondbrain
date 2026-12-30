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

        # Apply compaction drops raw last_user_content -> last_user_sha256 and bounds extra_bloat.
        applied_cmp = C.compact_cursor(self.root, dry_run=False)
        self.assertTrue(applied_cmp["changed"])
        self.assertLess(cpath.stat().st_size, 8192)
        compacted_raw = json.loads(cpath.read_text(encoding="utf-8"))
        entry_meta = next(iter(compacted_raw["files"].values()))["meta"]
        self.assertNotIn("last_user_content", entry_meta)
        self.assertEqual(entry_meta["last_user_sha256"], huge_sha)
        self.assertLessEqual(len(entry_meta["extra_bloat"].encode("utf-8")), 4096)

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


if __name__ == "__main__":
    unittest.main()
