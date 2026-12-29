#!/usr/bin/env python3
"""Tests for zero-truncation collection and dual-mode prepare/apply extraction.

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
from unittest import mock

from lever_secondbrain.capture.writer import CaptureEntry, append_entries
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge import store as S

REPO = Path(__file__).resolve().parents[2]


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )


class TruncationAndPrepareApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "docs").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.kdir = self.root / "vault" / "02-spaces" / "cognition"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_entries(self, count: int, body_len: int, date: str = "2026-12-20") -> list[str]:
        base_dt = dt.datetime.fromisoformat(date + "T08:00:00")
        batch = []
        for idx in range(count):
            ts = base_dt + dt.timedelta(seconds=idx)
            text = f"ENTRY_{idx:04d} " + ("x" * body_len)
            batch.append(
                CaptureEntry(
                    timestamp=ts,
                    source="agent-x",
                    role="user",
                    content=text,
                    kind="dialogue",
                    entry_id=f"bulk-{idx:04d}",
                )
            )
        append_entries(batch, repo_root=self.root)
        return [h.coordinate for h in S.all_memory(self.root, None)]

    def test_max_total_input_chars_removed_and_over_400k_window_zero_drops(self) -> None:
        self.assertFalse(hasattr(S, "MAX_TOTAL_INPUT_CHARS"))
        self.assertEqual(S.MAX_ENTRY_CHARS, 2000)

        # 260 entries * ~1900 chars ≈ 494,000 chars (> legacy 400,000 cap).
        coords = self._seed_entries(260, 1900, date="2026-12-20")
        self.assertEqual(len(coords), 260)

        days, counts, stats = K.collect_period("2026-12-20", "2026-12-20", self.root, None)
        self.assertEqual(counts, {"user": 260})
        self.assertEqual(stats["entries_available"], 260)
        self.assertEqual(stats["entries_used"], 260)
        self.assertEqual(stats["entries_dropped"], 0)
        total_chars = sum(len(e["content"]) for d in days for e in d.get("entries", []))
        self.assertGreater(total_chars, 400000)

    def test_unexpected_entries_dropped_fails_loudly_in_extract_and_prepare(self) -> None:
        fake_stats = {
            "days_with_input": ["2026-12-20"],
            "days_without_input": [],
            "entries_available": 10,
            "entries_used": 6,
            "entries_dropped": 4,
        }
        out_dir = self.base / "prep_fail"
        with mock.patch.object(K, "collect_period", return_value=([], {"user": 10}, fake_stats)):
            with self.assertRaises(K.TruncationError):
                K.prepare_extraction(
                    from_date="2026-12-20", to_date="2026-12-20", out_dir=out_dir,
                    full_backfill=True, repo_root=self.root,
                )
            self.assertFalse(out_dir.exists())

            with self.assertRaises(K.TruncationError):
                K.extract(
                    from_date="2026-12-20", to_date="2026-12-20",
                    full_backfill=True, repo_root=self.root, llm=lambda s, u: "{}",
                )
            st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
            self.assertEqual(st["jobs"]["knowledge.extract"]["status"], "failed")
            self.assertEqual(st["jobs"]["knowledge.extract"]["details"]["entries_dropped"], 4)

            batched = K.extract(
                from_date="2026-12-20", to_date="2026-12-20", batch_days=1,
                full_backfill=True, repo_root=self.root, llm=lambda s, u: "{}",
            )
            self.assertEqual(len(batched["errors"]), 1)
            self.assertEqual(batched["entries_dropped"], 4)
            cursor = json.loads((self.root / K.CURSOR_REL).read_text(encoding="utf-8"))
            self.assertEqual(cursor["windows"]["2026-12-20..2026-12-20"]["status"], "failed")
            self.assertEqual(cursor["windows"]["2026-12-20..2026-12-20"]["entries_dropped"], 4)

    def test_prepare_refuses_repo_and_vault_outputs_and_enforces_recent_gate(self) -> None:
        self._seed_entries(1, 30, date="2026-12-20")
        for bad_out in (self.root, self.root / "docs" / "prep", self.root / "vault" / "prep"):
            with self.assertRaises(S.KnowledgeError):
                K.prepare_extraction(
                    from_date="2026-12-20", to_date="2026-12-20", out_dir=bad_out,
                    full_backfill=True, repo_root=self.root,
                )
        # Old explicit window without --full-backfill must be rejected.
        with self.assertRaises(S.KnowledgeError):
            K.prepare_extraction(
                from_date="2026-01-01", to_date="2026-01-03", out_dir=self.base / "ok_out",
                full_backfill=False, repo_root=self.root,
            )

    def test_prepare_and_apply_cli_roundtrip_privacy_coordinates_and_executor(self) -> None:
        coords = self._seed_entries(2, 40, date="2026-12-20")
        out_dir = self.base / "prepared"

        prep_proc = run_cli([
            "lever_secondbrain.knowledge.cli", "--root", str(self.root), "prepare",
            "--from", "2026-12-20", "--to", "2026-12-20",
            "--full-backfill", "--out", str(out_dir),
        ])
        self.assertEqual(prep_proc.returncode, 0, prep_proc.stderr)
        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["entries_available"], 2)
        self.assertEqual(manifest["entries_used"], 2)
        self.assertEqual(manifest["entries_dropped"], 0)
        self.assertTrue((out_dir / manifest["context_file"]).is_file())
        self.assertEqual(len(manifest["chunks"]), manifest["chunk_count"])
        for rel in [
            *manifest["chunks"],
            manifest["prompts"]["map_system"],
            *manifest["prompts"]["map_users"],
            manifest["prompts"]["reduce_system"],
            manifest["prompts"]["reduce_template"],
        ]:
            self.assertTrue((out_dir / rel).is_file(), f"missing exported file: {rel}")

        result_file = out_dir / "result.json"
        result_file.write_text(json.dumps({
            "formal_add": [{
                "title": "Zero drop contract",
                "judgment": "Batch pipelines must fail loudly when entries drop.",
                "premises": "Offline extraction over append-only logs.",
                "boundary": "Streaming systems with explicit sampling.",
                "sources": [coords[0]],
            }],
            "hypothesis_add": [
                {"text": "phone leak 13800138000", "sources": [coords[0]]},
                {"text": "fabricated coordinate", "sources": ["dialogue/2026/12/20.md#nope"]},
            ],
        }), encoding="utf-8")

        apply_proc = run_cli([
            "lever_secondbrain.knowledge.cli", "--root", str(self.root), "apply",
            "--from", "2026-12-20", "--to", "2026-12-20",
            "--input", str(result_file), "--executor", "agent-hosted",
        ])
        self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)
        rep = json.loads(apply_proc.stdout)
        self.assertEqual(rep["executor"], "agent-hosted")
        self.assertEqual(rep["entries_dropped"], 0)
        self.assertEqual(rep["entries_unprocessed"], 0)
        self.assertEqual(rep["cursor_status"], "done")
        self.assertEqual(rep["applied"]["formal_add"], 1)
        self.assertEqual(rep["applied"]["hypothesis_add"], 0)
        self.assertEqual(len(rep["skipped"]), 2)
        self.assertEqual(manifest["period"], {"start": "2026-12-20", "end": "2026-12-20"})
        self.assertEqual(manifest["entries_coordinates"], sorted(coords))
        self.assertEqual(len(manifest["entries_fingerprint"]), 64)

        cursor = json.loads((self.root / K.CURSOR_REL).read_text(encoding="utf-8"))
        win = cursor["windows"]["2026-12-20..2026-12-20"]
        self.assertEqual(win["status"], "done")
        self.assertEqual(win["entries_available"], 2)
        self.assertEqual(win["entries_used"], 2)
        self.assertEqual(win["entries_unprocessed"], 0)
        self.assertEqual(win["entries_dropped"], 0)
        self.assertEqual(win["entries_fingerprint"], manifest["entries_fingerprint"])
        self.assertEqual(win["executor"], "agent-hosted")

        jobs_st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
        details = jobs_st["jobs"]["knowledge.extract"]["details"]
        self.assertEqual(details["executor"], "agent-hosted")
        self.assertEqual(details["entries_dropped"], 0)
        self.assertEqual(details["entries_unprocessed"], 0)
        self.assertEqual(details["entries_used"], 2)

    def test_apply_marks_partial_when_new_entry_arrives_and_resume_does_not_skip(self) -> None:
        self._seed_entries(2, 30, date="2026-12-20")
        out_dir = self.base / "prep_partial"
        manifest = K.prepare_extraction(
            from_date="2026-12-20", to_date="2026-12-20", out_dir=out_dir,
            full_backfill=True, repo_root=self.root,
        )
        self.assertEqual(manifest["entries_used"], 2)

        # Append 1 unseen entry into the same date after prepare.
        append_entries([
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 20, 23, 55),
                source="agent-x",
                role="user",
                content="Late arrival entry after prepare snapshot.",
                kind="dialogue",
                entry_id="late-0001",
            )
        ], repo_root=self.root)

        res_file = out_dir / "result.json"
        res_file.write_text("{}", encoding="utf-8")
        rep = K.apply_prepared(
            from_date="2026-12-20", to_date="2026-12-20",
            input_path=res_file, repo_root=self.root,
        )
        self.assertEqual(rep["cursor_status"], "partial")
        self.assertEqual(rep["entries_used"], 2)
        self.assertEqual(rep["entries_unprocessed"], 1)
        self.assertEqual(rep["entries_available"], 3)

        cursor = json.loads((self.root / K.CURSOR_REL).read_text(encoding="utf-8"))
        win = cursor["windows"]["2026-12-20..2026-12-20"]
        self.assertEqual(win["status"], "partial")
        self.assertEqual(win["entries_used"], 2)
        self.assertEqual(win["entries_unprocessed"], 1)

        jobs_st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
        self.assertEqual(jobs_st["jobs"]["knowledge.extract"]["details"]["entries_unprocessed"], 1)

        # Resuming extract MUST NOT skip the partial window.
        seen_calls: list[int] = []
        resumed = K.extract(
            from_date="2026-12-20", to_date="2026-12-20", batch_days=1, resume=True,
            full_backfill=True, repo_root=self.root,
            llm=lambda s, u: (seen_calls.append(1) or "{}"),
        )
        self.assertEqual(len(seen_calls), 1)
        self.assertEqual(resumed["batches"][0]["status"], "done")

    def test_apply_rejects_period_mismatch_and_tampered_manifest(self) -> None:
        self._seed_entries(1, 30, date="2026-12-20")
        out_dir = self.base / "prep_mismatch"
        K.prepare_extraction(
            from_date="2026-12-20", to_date="2026-12-20", out_dir=out_dir,
            full_backfill=True, repo_root=self.root,
        )
        res_file = out_dir / "result.json"
        res_file.write_text("{}", encoding="utf-8")

        with self.assertRaises(ValueError):
            K.apply_prepared(
                from_date="2026-12-20", to_date="2026-12-21",
                input_path=res_file, repo_root=self.root,
            )
        proc = run_cli([
            "lever_secondbrain.knowledge.cli", "--root", str(self.root), "apply",
            "--from", "2026-12-20", "--to", "2026-12-21",
            "--input", str(res_file),
        ])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("does not match apply window", proc.stderr)

        m_path = out_dir / "manifest.json"
        m_data = json.loads(m_path.read_text(encoding="utf-8"))
        m_data["entries_fingerprint"] = "0" * 64
        m_path.write_text(json.dumps(m_data), encoding="utf-8")
        with self.assertRaises(ValueError):
            K.apply_prepared(
                from_date="2026-12-20", to_date="2026-12-20",
                input_path=res_file, repo_root=self.root,
            )

    def test_apply_rejects_missing_manifest_and_dry_run_empty_json_ok(self) -> None:
        self._seed_entries(1, 30, date="2026-12-20")
        lonely = self.base / "lonely_result.json"
        lonely.write_text("{}", encoding="utf-8")
        with self.assertRaises(S.KnowledgeError):
            K.apply_prepared(
                from_date="2026-12-20", to_date="2026-12-20",
                input_path=lonely, repo_root=self.root,
            )

        out_dir = self.base / "prep_dry"
        K.prepare_extraction(
            from_date="2026-12-20", to_date="2026-12-20", out_dir=out_dir,
            full_backfill=True, repo_root=self.root,
        )
        res_file = out_dir / "result.json"
        res_file.write_text("{}", encoding="utf-8")
        rep = K.apply_prepared(
            from_date="2026-12-20", to_date="2026-12-20",
            input_path=res_file, dry_run=True, repo_root=self.root,
        )
        self.assertTrue(rep["dry_run"])
        self.assertEqual(rep["cursor_status"], "done")
        self.assertEqual(rep["parsed_counts"], {k: 0 for k in K.LIST_KEYS})
        self.assertFalse((self.root / K.CURSOR_REL).exists())
        self.assertFalse((self.root / ".runtime" / "state" / "jobs_status.json").exists())

    def test_prepare_rejects_non_empty_out_dir(self) -> None:
        self._seed_entries(1, 30, date="2026-12-20")
        dirty_out = self.base / "dirty_prep"
        dirty_out.mkdir(parents=True)
        (dirty_out / "stale-map-chunk-999.txt").write_text("stale", encoding="utf-8")
        with self.assertRaises(S.KnowledgeError):
            K.prepare_extraction(
                from_date="2026-12-20", to_date="2026-12-20", out_dir=dirty_out,
                full_backfill=True, repo_root=self.root,
            )

    def test_extract_records_api_executor_and_drop_counts(self) -> None:
        self._seed_entries(1, 20, date="2026-12-20")
        rep = K.extract(
            from_date="2026-12-20", to_date="2026-12-20",
            full_backfill=True, repo_root=self.root, llm=lambda s, u: "{}",
        )
        self.assertEqual(rep["entries_available"], 1)
        self.assertEqual(rep["entries_used"], 1)
        self.assertEqual(rep["entries_dropped"], 0)
        jobs_st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
        details = jobs_st["jobs"]["knowledge.extract"]["details"]
        self.assertEqual(details["executor"], "api")
        self.assertEqual(details["entries_dropped"], 0)


if __name__ == "__main__":
    unittest.main()
