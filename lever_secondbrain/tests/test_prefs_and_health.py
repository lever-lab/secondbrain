#!/usr/bin/env python3
"""Tests for fast-channel `pref` CLI, read-only `health` CLI, and unified job scripts.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.runtime import health as H
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import prefs as P

REPO = Path(__file__).resolve().parents[2]


def run_cli(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = dict(os.environ)
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
        env=merged,
    )


class LivePreferencesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "00-principles").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.principle = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        self.principle.write_text("# Master Principles\nImmutable.\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_set_get_list_unset_rollback_and_history_preserved(self) -> None:
        # Initial set creates file cleanly and returns h1.
        r1 = P.set_pref("engineering.primary_engine", "Antigravity | primary", source="agy", note="initial", repo_root=self.root)
        self.assertEqual(r1["status"], "updated")
        self.assertIsNone(r1["old"])
        self.assertEqual(r1["new"], "Antigravity | primary")
        self.assertEqual(r1["history_id"], "h1")

        # Duplicate identical set is a no-op.
        before = Path(r1["path"]).read_bytes()
        r_same = P.set_pref("engineering.primary_engine", "Antigravity | primary", source="agy", repo_root=self.root)
        self.assertEqual(r_same["status"], "unchanged")
        self.assertIsNone(r_same["history_id"])
        self.assertEqual(Path(r1["path"]).read_bytes(), before)

        # Dry-run shows diff and does not touch disk.
        r_dry = P.set_pref("engineering.primary_engine", "Codex", source="codex", dry_run=True, repo_root=self.root)
        self.assertEqual(r_dry["status"], "dry_run")
        self.assertIn("diff", r_dry)
        self.assertEqual(Path(r1["path"]).read_bytes(), before)

        # Overwrite keeps previous value in change log (h2).
        r2 = P.set_pref("engineering.primary_engine", "Codex", source="codex", repo_root=self.root)
        self.assertEqual(r2["status"], "updated")
        self.assertEqual(r2["old"], "Antigravity | primary")
        self.assertEqual(r2["history_id"], "h2")
        got = P.get_pref("engineering.primary_engine", repo_root=self.root)
        self.assertEqual(got["value"], "Codex")

        # Unset archives key without deleting history (h3); get fails; list --all includes it.
        r3 = P.unset_pref("engineering.primary_engine", source="agy", repo_root=self.root)
        self.assertEqual(r3["status"], "archived")
        self.assertEqual(r3["history_id"], "h3")
        with self.assertRaises(P.PrefError):
            P.get_pref("engineering.primary_engine", repo_root=self.root)
        self.assertEqual(P.list_prefs(repo_root=self.root)["count"], 0)
        all_prefs = P.list_prefs(include_all=True, repo_root=self.root)
        self.assertEqual(all_prefs["count"], 1)
        self.assertEqual(all_prefs["preferences"][0]["status"], "archived")

        # Rollback without --to restores previous value before unset (h4).
        r4 = P.rollback_pref("engineering.primary_engine", source="agy", repo_root=self.root)
        self.assertEqual(r4["status"], "rolled_back")
        self.assertEqual(r4["new"], "Codex")
        self.assertEqual(r4["history_id"], "h4")

        # Rollback --to h1 restores original value (h5) and keeps full history.
        r5 = P.rollback_pref("engineering.primary_engine", source="agy", to_history_id="h1", repo_root=self.root)
        self.assertEqual(r5["status"], "rolled_back")
        self.assertEqual(r5["new"], "Antigravity | primary")
        self.assertEqual(r5["history_id"], "h5")
        self.assertEqual(P.get_pref("engineering.primary_engine", repo_root=self.root)["value"], "Antigravity | primary")

        # 00-principles/ must remain completely untouched.
        self.assertEqual(self.principle.read_text(encoding="utf-8"), "# Master Principles\nImmutable.\n")

    def test_localized_chinese_layout_preserves_unrelated_prose_and_cli_roundtrip(self) -> None:
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "vault"\nstate = "vault/02-上层空间/事实与状态"\n',
            encoding="utf-8",
        )
        zh_path = self.root / "vault" / "02-上层空间" / "事实与状态" / "实时偏好与当前配置.md"
        zh_path.parent.mkdir(parents=True, exist_ok=True)
        zh_path.write_text(
            "# 实时偏好与当前配置\n\n> 保留这段自定义说明。\n\n"
            "## 当前偏好\n\n| key | 内容 | 生效日期 | 来源 |\n| --- | --- | --- | --- |\n"
            "| `engineering.mode` | local | 2026-12-26 | manual |\n\n"
            "## 变更记录（只追加）\n\n| 编号 | 时间 | key | 动作 | 旧值 | 新值 | 来源 | 备注 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| h1 | 2026-12-26 | `engineering.mode` | migrate | （无） | local | manual | init |\n\n"
            "<!-- custom footer note -->\n",
            encoding="utf-8",
        )
        proc = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "pref", "set",
            "engineering.mode", "hybrid", "--source", "agy",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["history_id"], "h2")
        self.assertEqual(payload["old"], "local")
        text = zh_path.read_text(encoding="utf-8")
        self.assertIn("保留这段自定义说明。", text)
        self.assertIn("<!-- custom footer note -->", text)
        self.assertIn("| h1 |", text)
        self.assertIn("| h2 |", text)

        # CLI rejects invalid key / empty value cleanly with exit 1.
        bad = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "pref", "set",
            "Bad.Key!", "val", "--source", "agy",
        ])
        self.assertEqual(bad.returncode, 1)

    def test_concurrent_sets_serialize_under_lock(self) -> None:
        def worker(idx: int) -> dict:
            return P.set_pref("workflow.speed", f"mode-{idx}", source=f"agent-{idx}", repo_root=self.root)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(worker, range(6)))
        self.assertEqual(len(results), 6)
        path = P.prefs_path(self.root)
        _, doc = P._load_doc(path)
        self.assertEqual(len(doc.active), 1)
        self.assertEqual(len(doc.history), 6)
        self.assertEqual([h.history_id for h in doc.history], [f"h{i}" for i in range(1, 7)])


class HealthAndScheduledJobsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "safeguards").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "cognition").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_health_detects_fts_lag_then_turns_ok_after_index(self) -> None:
        import datetime as dt

        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 12, 0),
                source="agy",
                role="user",
                content="health check sample entry",
                kind="dialogue",
                entry_id="hc-1",
            ),
            repo_root=self.root,
        )
        rep1 = H.collect_health(self.root)
        self.assertEqual(rep1["status"], "attention")
        self.assertEqual(rep1["fts"]["lag_files"], 1)
        self.assertTrue(any("FTS5" in w for w in rep1["warnings"]))

        F.index_memory(repo_root=self.root)
        rep2 = H.collect_health(self.root)
        self.assertEqual(rep2["status"], "ok")
        self.assertEqual(rep2["fts"]["lag_files"], 0)
        self.assertEqual(rep2["fts"]["entries"], 1)

        proc = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "ok")

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_capture_tick_auto_indexes_fts_and_rotates_log(self) -> None:
        # Copy scripts + engine into an isolated temp repo to test scripts/capture_tick.sh end-to-end.
        shutil.copytree(REPO / "scripts", self.root / "scripts")
        shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))

        sid = "55555555-1111-4222-8333-444455556666"
        agy_dir = self.base / "agy_src" / sid / ".system_generated" / "logs"
        agy_dir.mkdir(parents=True)
        (agy_dir / "transcript_full.jsonl").write_text(
            json.dumps({
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                "content": "<USER_REQUEST>\ntick auto fts test\n</USER_REQUEST>",
            }) + "\n",
            encoding="utf-8",
        )
        (self.root / ".runtime" / "capture_sources.toml").write_text(
            f'[[source]]\nadapter = "agy"\nsrc = {json.dumps(str(self.base / "agy_src"))}\n',
            encoding="utf-8",
        )
        log_dir = self.root / ".runtime" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "capture_tick.log").write_text("x" * 200, encoding="utf-8")

        env = dict(os.environ)
        env["SB_PYTHON"] = sys.executable
        env["SB_LOG_MAX_BYTES"] = "100"
        proc = subprocess.run(
            ["/bin/bash", str(self.root / "scripts" / "capture_tick.sh")],
            cwd=self.root,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue((log_dir / "capture_tick.log.1").is_file())
        self.assertTrue((self.root / ".runtime" / "state" / "fts5.sqlite").is_file())
        self.assertEqual(F.status(self.root)["entries"], 1)

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_nightly_job_records_jobs_status_and_handles_daily_review_attention(self) -> None:
        shutil.copytree(REPO / "scripts", self.root / "scripts")
        shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))

        # Record an open safeguard deviation so daily-review exits 3 ("attention").
        rec = run_cli([
            "lever_secondbrain.safeguards.cli", "--root", str(self.root), "record",
            "--fact", "synthetic test deviation", "--cause", "test",
            "--target", "script", "--decision",
        ])
        self.assertEqual(rec.returncode, 0, rec.stderr)

        env = dict(os.environ)
        env["SB_PYTHON"] = sys.executable
        env["SB_REPO_ROOT"] = str(self.root)
        env["SB_SKIP_VIEWS"] = "1"
        env["SB_DATE"] = "2026-12-26"
        proc = subprocess.run(
            ["/bin/bash", str(self.root / "scripts" / "jobs" / "nightly.sh")],
            cwd=self.root,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
        for task in ("capture-scan", "daily-review", "fts-index"):
            self.assertIn(task, st["jobs"])
            self.assertEqual(st["jobs"][task]["status"], "ok")

        # Clean job exits must clear lock metadata so health check does not false-flag stale locks.
        rep = H.collect_health(self.root)
        self.assertEqual(rep["jobs"]["stale_locks"], [])
        self.assertEqual(rep["status"], "ok")

        # A simulated crash (dead PID left behind without release) must still be flagged as stale.
        crashed_lock = self.root / ".runtime" / "locks" / "crashed-job.lock"
        crashed_lock.write_text(json.dumps({"task": "crashed-job", "pid": 9999999}), encoding="utf-8")
        rep_crashed = H.collect_health(self.root)
        self.assertIn("crashed-job", rep_crashed["jobs"]["stale_locks"])
        self.assertEqual(rep_crashed["status"], "degraded")


if __name__ == "__main__":
    unittest.main()
