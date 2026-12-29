#!/usr/bin/env python3
"""Tests for read-only lock_status/health and privacy-safe CLI recall audit.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.runtime import audit as A
from lever_secondbrain.runtime import health as H
from lever_secondbrain.runtime import jobs as J
from lever_secondbrain.state import fts as F

REPO = Path(__file__).resolve().parents[2]


def run_cli(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {
        k: v
        for k, v in os.environ.items()
        if not (
            k.startswith("ANTIGRAVITY_")
            or k.startswith("DSH_")
            or k.startswith("CODEX_")
            or k.startswith("OPENCODE")
            or k in {"SB_CALLER", "DEEPSEEK_HARNESS"}
        )
    }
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


class ReadOnlyLockAndHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / ".runtime" / "locks").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        # Restore write permissions before cleanup so TemporaryDirectory can remove everything.
        for dirpath, dirnames, filenames in os.walk(self.root):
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

    def test_lock_status_and_health_succeed_on_readonly_lock_file_and_dir(self) -> None:
        locks_dir = self.root / ".runtime" / "locks"
        lock_file = locks_dir / "capture.lock"
        lock_file.write_text("", encoding="utf-8")
        os.chmod(lock_file, 0o444)
        os.chmod(locks_dir, 0o555)
        try:
            st = J.lock_status(self.root, "capture")
            self.assertTrue(st["exists"])
            self.assertIs(st["locked"], False)
            self.assertIs(st["stale"], False)
            self.assertNotIn("error", st)

            rep = H.collect_health(self.root)
            self.assertEqual(rep["status"], "ok")
            self.assertEqual(rep["jobs"]["stale_locks"], [])
            # Health check must remain strictly read-only and never create audit log.
            self.assertFalse(A.audit_log_path(self.root).exists())
        finally:
            os.chmod(locks_dir, 0o755)
            os.chmod(lock_file, 0o644)

    def test_lock_status_detects_active_job_lock_and_clean_release(self) -> None:
        lock = J.JobLock(self.root, "nightly")
        self.assertTrue(lock.acquire())
        try:
            # Same-process second open fd must detect active exclusive flock.
            st_active = J.lock_status(self.root, "nightly")
            self.assertTrue(st_active["exists"])
            self.assertIs(st_active["locked"], True)
            self.assertEqual(st_active["holder"].get("task"), "nightly")
            self.assertEqual(st_active["holder"].get("pid"), os.getpid())
        finally:
            lock.release()

        st_after = J.lock_status(self.root, "nightly")
        self.assertTrue(st_after["exists"])
        self.assertIs(st_after["locked"], False)
        self.assertIs(st_after["stale"], False)

    def test_lock_status_handles_unreadable_file_and_toctou_race(self) -> None:
        lock_file = self.root / ".runtime" / "locks" / "unreadable.lock"
        lock_file.write_text("{}", encoding="utf-8")
        os.chmod(lock_file, 0o000)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                st = J.lock_status(self.root, "unreadable")
                self.assertTrue(st["exists"])
                self.assertIsNone(st["locked"])
                self.assertIn("error", st)
                rep = H.collect_health(self.root)
                self.assertEqual(rep["status"], "ok")
        finally:
            os.chmod(lock_file, 0o644)

        # Simulate TOCTOU race where file disappears after exists() returns True.
        vanishing = self.root / ".runtime" / "locks" / "vanish.lock"
        vanishing.write_text("{}", encoding="utf-8")
        real_open = Path.open

        def fake_open(self_path: Path, *args, **kwargs):
            if self_path == vanishing:
                raise FileNotFoundError("removed concurrently")
            return real_open(self_path, *args, **kwargs)

        with mock.patch.object(Path, "open", fake_open):
            st_race = J.lock_status(self.root, "vanish")
        self.assertIs(st_race["exists"], False)
        self.assertIs(st_race["locked"], False)


class AuditModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "cognition").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        for dirpath, dirnames, filenames in os.walk(self.root):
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

    def test_detect_caller_env_branches_and_sanitization(self) -> None:
        self.assertEqual(A.detect_caller(env={}), "cli")
        self.assertEqual(A.detect_caller(env={"ANTIGRAVITY_CONVERSATION_ID": "abc"}), "agy")
        self.assertEqual(A.detect_caller(env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999"}), "agy")
        self.assertEqual(A.detect_caller(env={"DSH_SESSION": "s1"}), "dsh")
        self.assertEqual(A.detect_caller(env={"DEEPSEEK_HARNESS": "1"}), "dsh")
        self.assertEqual(A.detect_caller(env={"CODEX_THREAD_ID": "t1"}), "codex")
        self.assertEqual(A.detect_caller(env={"CODEX_CI": "1"}), "codex")
        self.assertEqual(A.detect_caller(env={"CODEX_SANDBOX": "seatbelt"}), "codex")
        self.assertEqual(A.detect_caller(env={"OPENCODE": "1"}), "opencode")
        self.assertEqual(A.detect_caller(env={"OPENCODE_SESSION_ID": "oc-1"}), "opencode")
        self.assertEqual(
            A.detect_caller(env={"SB_CALLER": "my_agent-1.2!@#", "ANTIGRAVITY_CONVERSATION_ID": "x"}),
            "my_agent-1.2",
        )
        long_caller = A.detect_caller(explicit="a" * 50, env={"SB_CALLER": "ignored"})
        self.assertEqual(len(long_caller), 32)
        self.assertEqual(long_caller, "a" * 32)

    def test_record_access_privacy_sanitization_and_readonly_degradation(self) -> None:
        ok = A.record_access(
            self.root,
            module="state",
            cmd="query",
            hits=3,
            mode="fts",
            fallback="hindsight_unreachable: <urlopen error http://127.0.0.1:8888/secret>",
            ok=True,
            duration_ms=12,
            caller="agy",
        )
        self.assertTrue(ok)
        raw = A.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn("127.0.0.1", raw)
        self.assertNotIn("secret", raw)
        entry = json.loads(raw.strip())
        self.assertEqual(entry["fallback"], "hindsight_unreachable")
        self.assertEqual(entry["caller"], "agy")
        self.assertEqual(entry["hits"], 3)

        # Read-only log directory must silently return False and never raise.
        logs_dir = self.root / ".runtime" / "logs"
        os.chmod(A.audit_log_path(self.root), 0o444)
        os.chmod(logs_dir, 0o555)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                res = A.record_access(self.root, module="query", cmd="sessions", hits=0)
                self.assertIs(res, False)
        finally:
            os.chmod(logs_dir, 0o755)
            os.chmod(A.audit_log_path(self.root), 0o644)

    def test_summarize_access_tolerates_corrupt_lines_and_large_tail_offset(self) -> None:
        log_path = A.audit_log_path(self.root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        now = dt.datetime(2026, 12, 28, 12, 0, 0, tzinfo=dt.timezone.utc)
        old_ts = (now - dt.timedelta(hours=30)).isoformat(timespec="seconds")
        t1 = (now - dt.timedelta(minutes=10)).isoformat(timespec="seconds")
        t2 = (now - dt.timedelta(minutes=2)).isoformat(timespec="seconds")

        # Prepend > TAIL_MAX_BYTES of old filler to exercise tail seek + partial first line skipping.
        filler_line = json.dumps({
            "ts": old_ts, "caller": "cli", "module": "query", "cmd": "date",
            "mode": "local", "fallback": None, "hits": 0, "ok": True, "duration_ms": 1,
        }) + "\n"
        filler_count = (A.TAIL_MAX_BYTES // len(filler_line)) + 20
        lines = [filler_line] * filler_count
        lines.append("{corrupt json line without closing brace\n")
        lines.append("[\"not\", \"a\", \"dict\"]\n")
        lines.append(json.dumps({
            "ts": t1, "caller": "agy", "module": "state", "cmd": "query",
            "mode": "fts", "fallback": None, "hits": 2, "ok": True, "duration_ms": 5,
            "extra_unexpected": "must_be_dropped",
        }) + "\n")
        lines.append(json.dumps({
            "ts": t2, "caller": "dsh", "module": "query", "cmd": "sessions",
            "mode": "local", "fallback": None, "hits": 4, "ok": True, "duration_ms": 7,
        }) + "\n")
        log_path.write_text("".join(lines), encoding="utf-8")

        summary = A.summarize_access(self.root, hours=24, recent_limit=5, now=now)
        self.assertTrue(summary["exists"])
        self.assertEqual(summary["total_in_window"], 2)
        self.assertEqual(summary["by_caller"], {"agy": 1, "dsh": 1})
        self.assertEqual(summary["by_cmd"], {"query.sessions": 1, "state.query": 1})
        self.assertEqual(summary["recent_order"], "newest_first")
        self.assertEqual(len(summary["recent"]), 2)
        self.assertEqual(summary["recent"][0]["caller"], "dsh")
        self.assertEqual(summary["recent"][1]["caller"], "agy")
        self.assertNotIn("extra_unexpected", summary["recent"][1])

    def test_end_to_end_cli_auditing_privacy_and_health_output(self) -> None:
        secret_query_token = "UNIQUE_SENSITIVE_PHRASE_XYZ987"
        secret_capture_text = "PRIVATE_THOUGHT_TOKEN_ABC654"

        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 0, 0),
                source="agy",
                role="user",
                content=f"Discussing {secret_query_token} in synthetic session",
                kind="dialogue",
                entry_id="obs-1",
                session="sess-obs-1",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)

        # Fresh health before any audited CLI calls must show no audit entries and not create file.
        h_empty = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--recent-reads", "5"])
        self.assertEqual(h_empty.returncode, 0, h_empty.stderr)
        self.assertIn("no recall audit entries yet", h_empty.stdout)
        self.assertFalse(A.audit_log_path(self.root).exists())

        # 1) state.cli query (audited) and status/index (skipped noise)
        p_q = run_cli(
            ["lever_secondbrain.state.cli", "--root", str(self.root), "query", secret_query_token, "--mode", "fts"],
            env={"ANTIGRAVITY_CONVERSATION_ID": "conv-123"},
        )
        self.assertEqual(p_q.returncode, 0, p_q.stderr)
        q_json = json.loads(p_q.stdout)
        self.assertEqual(q_json["count"], 1)
        self.assertEqual(q_json["engine_used"], "fts")

        p_st = run_cli(["lever_secondbrain.state.cli", "--root", str(self.root), "status", "--skip-hindsight"])
        self.assertEqual(p_st.returncode, 0, p_st.stderr)

        # 2) query.cli sessions + search + get (audited, stdout JSON unchanged)
        p_sess = run_cli(
            ["lever_secondbrain.query.cli", "--root", str(self.root), "sessions", "--date", "2026-12-28"],
            env={"DSH_SESSION_ID": "dsh-1"},
        )
        self.assertEqual(p_sess.returncode, 0, p_sess.stderr)
        sess_json = json.loads(p_sess.stdout)
        self.assertIsInstance(sess_json, list)
        self.assertEqual(len(sess_json), 1)

        p_srch = run_cli(
            ["lever_secondbrain.query.cli", "--root", str(self.root), "search", secret_query_token],
            env={"CODEX_THREAD_ID": "cx-1"},
        )
        self.assertEqual(p_srch.returncode, 0, p_srch.stderr)
        srch_json = json.loads(p_srch.stdout)
        self.assertIsInstance(srch_json, list)
        self.assertEqual(len(srch_json), 1)
        coord = srch_json[0]["coordinate"]

        p_get = run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "get", coord])
        self.assertEqual(p_get.returncode, 0, p_get.stderr)
        get_json = json.loads(p_get.stdout)
        self.assertIsInstance(get_json, dict)
        self.assertEqual(get_json["entry_id"], "obs-1")

        # 3) knowledge.cli capture (audited) and status (skipped)
        p_cap = run_cli(
            ["lever_secondbrain.knowledge.cli", "--root", str(self.root), "capture", secret_capture_text],
            env={"SB_CALLER": "agy"},
        )
        self.assertEqual(p_cap.returncode, 0, p_cap.stderr)
        p_kst = run_cli(["lever_secondbrain.knowledge.cli", "--root", str(self.root), "status"])
        self.assertEqual(p_kst.returncode, 0, p_kst.stderr)

        # Verify audit log contents & strict privacy redline.
        audit_text = A.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn(secret_query_token, audit_text)
        self.assertNotIn(secret_capture_text, audit_text)
        self.assertNotIn(coord, audit_text)
        entries = [json.loads(line) for line in audit_text.splitlines() if line.strip()]
        cmds = [f"{e['module']}.{e['cmd']}" for e in entries]
        self.assertEqual(
            cmds,
            ["state.query", "query.sessions", "query.search", "query.get", "knowledge.capture"],
        )

        # 4) health --recent-reads text and --json output
        h_txt = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--recent-reads", "3"])
        self.assertEqual(h_txt.returncode, 0, h_txt.stderr)
        self.assertIn("calls_24h=5", h_txt.stdout)
        self.assertIn("agy:2", h_txt.stdout)
        self.assertIn("dsh:1", h_txt.stdout)
        self.assertIn("codex:1", h_txt.stdout)
        self.assertIn("recent  :", h_txt.stdout)

        h_json_proc = run_cli(
            ["lever_secondbrain.runtime.health", "--root", str(self.root), "--json", "--recent-reads", "3"]
        )
        self.assertEqual(h_json_proc.returncode, 0, h_json_proc.stderr)
        h_rep = json.loads(h_json_proc.stdout)
        self.assertEqual(h_rep["recall_audit"]["total_in_window"], 5)
        self.assertEqual(len(h_rep["recall_audit"]["recent"]), 3)
        self.assertEqual(h_rep["recall_audit"]["recent"][0]["cmd"], "capture")

        # 5) Read-only logs dir must NOT break query/state CLIs.
        logs_dir = self.root / ".runtime" / "logs"
        os.chmod(A.audit_log_path(self.root), 0o444)
        os.chmod(logs_dir, 0o555)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                p_ro_q = run_cli(
                    ["lever_secondbrain.state.cli", "--root", str(self.root), "query", secret_query_token, "--mode", "fts"]
                )
                self.assertEqual(p_ro_q.returncode, 0, p_ro_q.stderr)
                self.assertEqual(json.loads(p_ro_q.stdout)["count"], 1)

                p_ro_s = run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "sessions", "--date", "2026-12-28"])
                self.assertEqual(p_ro_s.returncode, 0, p_ro_s.stderr)
                self.assertEqual(len(json.loads(p_ro_s.stdout)), 1)
        finally:
            os.chmod(logs_dir, 0o755)
            os.chmod(A.audit_log_path(self.root), 0o644)

    def test_pref_knowledge_and_error_paths_audit_without_leaking_inputs(self) -> None:
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 15, 0),
                source="agy",
                role="user",
                content="range and session audit check",
                kind="dialogue",
                entry_id="obs-2",
                session="sess-obs-2",
            ),
            repo_root=self.root,
        )

        # query.cli date / range (--group-by-session) / session
        self.assertEqual(
            run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "date", "2026-12-28"]).returncode, 0
        )
        p_rng = run_cli([
            "lever_secondbrain.query.cli", "--root", str(self.root), "range",
            "--date", "2026-12-28", "--from", "10:00", "--to", "10:30", "--group-by-session",
        ])
        self.assertEqual(p_rng.returncode, 0, p_rng.stderr)
        rng_payload = json.loads(p_rng.stdout)
        self.assertIsInstance(rng_payload, list)
        self.assertEqual(rng_payload[0]["session"], "sess-obs-2")
        self.assertEqual(
            run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "session", "sess-obs-2"]).returncode, 0
        )

        # state.cli pref set/get/list + error path must not leak invalid input
        p_set = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "pref", "set",
            "workflow.editor", "SECRET_PREF_VALUE_999", "--source", "agy",
        ])
        self.assertEqual(p_set.returncode, 0, p_set.stderr)
        p_bad = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root), "pref", "set",
            "BAD_KEY_LEAK_777!", "val", "--source", "agy",
        ])
        self.assertEqual(p_bad.returncode, 1)

        # knowledge.cli list & brief
        self.assertEqual(
            run_cli(["lever_secondbrain.knowledge.cli", "--root", str(self.root), "list"]).returncode, 0
        )
        self.assertEqual(
            run_cli(["lever_secondbrain.knowledge.cli", "--root", str(self.root), "brief", "--dry-run"]).returncode, 0
        )

        raw = A.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn("SECRET_PREF_VALUE_999", raw)
        self.assertNotIn("BAD_KEY_LEAK_777", raw)
        entries = [json.loads(line) for line in raw.splitlines() if line.strip()]
        cmds = [f"{e['module']}.{e['cmd']}" for e in entries]
        self.assertEqual(
            cmds,
            [
                "query.date",
                "query.range",
                "query.session",
                "state.pref.set",
                "state.pref.set",
                "knowledge.list",
                "knowledge.brief",
            ],
        )
        self.assertIs(entries[4]["ok"], False)
        self.assertEqual(entries[4]["fallback"], "PrefError")

    def test_zero_hit_recalls_summary_and_health_display_without_degrading_status(self) -> None:
        now = dt.datetime.now().astimezone()
        ts = now.isoformat(timespec="seconds")
        log_path = A.audit_log_path(self.root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            # Counted: ok=True, hits=0, cmd in {recall, sb_recall, query, search}
            {"ts": ts, "caller": "agy", "module": "mcp", "cmd": "sb_recall", "mode": "auto", "fallback": None, "hits": 0, "ok": True, "duration_ms": 5},
            {"ts": ts, "caller": "edge", "module": "mcp_http", "cmd": "sb_recall", "mode": "fts", "fallback": None, "hits": 0, "ok": True, "duration_ms": 6},
            {"ts": ts, "caller": "edge", "module": "http_api", "cmd": "recall", "mode": "auto", "fallback": None, "hits": 0, "ok": True, "duration_ms": 7},
            {"ts": ts, "caller": "cli", "module": "recall", "cmd": "recall", "mode": "fts", "fallback": None, "hits": 0, "ok": True, "duration_ms": 4},
            {"ts": ts, "caller": "dsh", "module": "state", "cmd": "query", "mode": "fts", "fallback": None, "hits": 0, "ok": True, "duration_ms": 3},
            {"ts": ts, "caller": "codex", "module": "query", "cmd": "search", "mode": "local", "fallback": None, "hits": 0, "ok": True, "duration_ms": 2},
            # Not counted: hits > 0, ok=False, non-search commands, or non-recall modules
            {"ts": ts, "caller": "agy", "module": "mcp", "cmd": "sb_recall", "mode": "auto", "fallback": None, "hits": 3, "ok": True, "duration_ms": 5},
            {"ts": ts, "caller": "agy", "module": "mcp_http", "cmd": "sb_recall", "mode": "invalid_params", "fallback": "invalid_params", "hits": 0, "ok": False, "duration_ms": 1},
            {"ts": ts, "caller": "agy", "module": "mcp", "cmd": "sb_brief", "mode": "compact", "fallback": None, "hits": 0, "ok": True, "duration_ms": 2},
            {"ts": ts, "caller": "agy", "module": "query", "cmd": "sessions", "mode": "local", "fallback": None, "hits": 0, "ok": True, "duration_ms": 2},
            {"ts": ts, "caller": "cli", "module": "other", "cmd": "search", "mode": "local", "fallback": None, "hits": 0, "ok": True, "duration_ms": 2},
        ]
        log_path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

        summary = A.summarize_access(self.root, hours=24, recent_limit=5, now=now)
        self.assertEqual(summary["total_in_window"], len(rows))
        self.assertEqual(summary["zero_hit_recalls"], 6)

        rep = H.collect_health(self.root, recent_reads=5)
        self.assertEqual(rep["status"], "ok")
        self.assertEqual(rep["recall_audit"]["zero_hit_recalls"], 6)
        rendered = H._format_text(rep)
        self.assertIn("zero_hits=6", rendered)


if __name__ == "__main__":
    unittest.main()
