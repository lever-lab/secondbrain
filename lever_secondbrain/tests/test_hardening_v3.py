#!/usr/bin/env python3
"""Tests for the v3 engineering hardening batch (resilience, hash cursor, query, linter)."""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import cli as KC
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge.store import KnowledgeError
from lever_secondbrain.runtime import jobs
from lever_secondbrain.runtime import models as M
from lever_secondbrain.runtime import resilience as R
from lever_secondbrain.runtime import scope as Scope
from lever_secondbrain.safeguards import audit as A
from lever_secondbrain.safeguards import cli as SC
from lever_secondbrain.safeguards import store as S
from lever_secondbrain.state import cli as StateCLI
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import hindsight as H
from lever_secondbrain.state import unified_query as UQ

REPO = Path(__file__).resolve().parents[2]


def make_repo(tmp: str) -> Path:
    root = Path(tmp) / "repo"
    (root / "lever_secondbrain").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / ".runtime").mkdir()
    return root


def add_entry(root: Path, day: str, text: str, *, role: str = "user", eid: str | None = None,
              source: str = "agent-x", hhmm: str = "09:00") -> str:
    ts = dt.datetime.fromisoformat(day + "T" + hhmm + ":00")
    entry_id = eid or (role + "-" + day + "-" + str(abs(hash(text)) % 100000))
    append_entry(CaptureEntry(timestamp=ts, source=source, role=role, content=text,  # type: ignore[arg-type]
                              kind="dialogue", entry_id=entry_id), repo_root=root)
    return entry_id


def memory_files(root: Path) -> list[Path]:
    return sorted((root / "vault" / "01-memory").rglob("*.md"))


def add_principles(root: Path) -> None:
    pdir = root / "vault" / "00-principles"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "00-personal-principles.md").write_text(
        "# Principles\n\n## P1\nDo not claim completion without evidence.\n", encoding="utf-8")
    (pdir / "00-agent-rules.md").write_text(
        "# Rules\n\nRule A: keep one plan source.\n", encoding="utf-8")


class JobAndResilienceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_status_alerts_and_dead_letter(self) -> None:
        with self.assertRaises(jobs.JobError):
            jobs.record_job(self.root, "t", "banana")
        rec = jobs.record_job(self.root, "t", "ok")
        self.assertEqual(rec["status"], "ok")
        self.assertIsNone(rec["alert"])
        jobs.record_job(self.root, "t", "degraded")
        self.assertIsNone(jobs.load_status(self.root, "t")["job"]["alert"])
        rec = jobs.record_job(self.root, "t", "degraded")
        self.assertEqual(rec["alert"]["level"], "degraded")
        rec = jobs.record_job(self.root, "t", "ok")
        self.assertIsNone(rec["alert"])
        self.assertEqual(rec["consecutive_degraded"], 0)
        rec = jobs.record_job(self.root, "t", "failed",
                              failed_items=[{"batch": 1, "error": "boom"}],
                              message="batch failed")
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(rec["alert"]["level"], "failed")
        self.assertEqual(rec["failed_items"][0]["error"], "boom")
        self.assertEqual(rec["consecutive_degraded"], 0)
        self.assertNotIn("message", rec["alert"])
        data = json.loads(jobs.state_path(self.root).read_text(encoding="utf-8"))
        self.assertIn(data["jobs"]["t"]["status"], jobs.STATUSES)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = jobs.main(["--root", str(self.root), "status"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("t", payload["jobs"])
        self.assertEqual(payload["alerts"][0]["task"], "t")

        jobs.record_job(self.root, "u", "degraded")
        jobs.record_job(self.root, "u", "failed")
        rec_u = jobs.record_job(self.root, "u", "degraded")
        self.assertIsNone(rec_u["alert"])
        self.assertEqual(rec_u["consecutive_degraded"], 1)

    def test_locks_stale_detection_and_locked_runner(self) -> None:
        first = jobs.JobLock(self.root, "lock-task")
        self.assertTrue(first.acquire())
        second = jobs.JobLock(self.root, "lock-task")
        self.assertFalse(second.acquire())
        first.release()
        self.assertTrue(second.acquire())
        second.release()

        path = jobs.lock_path(self.root, "stale-task")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"task": "stale-task", "pid": 9999999,
                                    "started_at": "2020-01-01T00:00:00+00:00"}), encoding="utf-8")
        third = jobs.JobLock(self.root, "stale-task")
        self.assertTrue(third.acquire())
        self.assertTrue(third.stale_detected)
        self.assertEqual(third.stale_reason, "dead_pid")
        third.release()

        ok = jobs.run_locked(self.root, "run-task", [sys.executable, "-c", "print('hello')"])
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["exit_code"], 0)
        held = jobs.JobLock(self.root, "run-task")
        self.assertTrue(held.acquire())
        skipped = jobs.run_locked(self.root, "run-task", [sys.executable, "-c", "raise SystemExit(9)"])
        self.assertEqual(skipped["status"], "skipped_locked")
        self.assertEqual(skipped["exit_code"], 0)
        held.release()

        if os.name != "nt":
            script = REPO / "scripts" / "run_locked_job.sh"
            self.assertTrue(os.access(script, os.X_OK))
            subprocess.run(["bash", "-n", str(script)], check=True)
        plist_path = REPO / "templates" / "launchd" / "com.example.secondbrain-job.plist"
        parsed = plistlib.loads(plist_path.read_bytes())
        self.assertIn("run_locked_job.sh", " ".join(parsed["ProgramArguments"]))

    def test_concurrency_ceiling(self) -> None:
        self.assertEqual(R.validate_concurrency(1), 1)
        self.assertEqual(R.validate_concurrency(2), 2)
        with self.assertRaises(ValueError) as ctx:
            R.validate_concurrency(3)
        self.assertIn("upstream", str(ctx.exception).lower())
        add_entry(self.root, "2026-12-25", "concurrency guard text " + "x" * 800, eid="u-c")
        with self.assertRaises(H.HindsightError):
            H.sync(repo_root=self.root, workers=3, dry_run=True)
        with self.assertRaises(KnowledgeError):
            K.extract(repo_root=self.root, workers=3, dry_run=True)
        with self.assertRaises(S.SafeguardError):
            A.audit(repo_root=self.root, workers=3, dry_run=True)

    def test_retry_after_backoff_and_model_retry(self) -> None:
        class Resp(tuple):
            def __new__(cls, status: int, body: str, headers: dict | None = None):
                obj = super().__new__(cls, (status, body))
                obj.headers = headers or {}
                return obj

        seq = [Resp(429, "slow", {"Retry-After": "2.5"}), Resp(500, "err"), Resp(200, "ok")]
        sleeps: list[float] = []
        res = R.retry_http(lambda: seq.pop(0), attempts=3, sleep=sleeps.append)
        self.assertEqual(res[0], 200)
        self.assertEqual(sleeps, [2.5, 2.0])

        exhaust_sleeps: list[float] = []
        seq2 = [Resp(503, "a"), Resp(503, "b")]
        res2 = R.retry_http(lambda: seq2.pop(0), attempts=2, sleep=exhaust_sleeps.append)
        self.assertEqual(res2[0], 503)
        self.assertEqual(exhaust_sleeps, [1.0])

        settings = M.ModelSettings("default", "http://example.invalid/v1", "secret-key", "m", {})

        class OkResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode("utf-8")

        err = urllib.error.HTTPError("http://example.invalid/v1/chat/completions", 429,
                                     "too many", {"Retry-After": "1.5"}, io.BytesIO(b"{}"))
        delays: list[float] = []
        with mock.patch("urllib.request.urlopen", side_effect=[err, OkResponse()]):
            out = M.chat_completion(settings, "s", "u", attempts=3, sleep=delays.append)
        self.assertEqual(out, "hi")
        self.assertEqual(delays, [1.5])

        err2 = urllib.error.HTTPError("http://example.invalid/v1/chat/completions", 500,
                                      "boom", {}, io.BytesIO(b"{}"))
        err3 = urllib.error.HTTPError("http://example.invalid/v1/chat/completions", 500,
                                      "boom", {}, io.BytesIO(b"{}"))
        delays2: list[float] = []
        with mock.patch("urllib.request.urlopen", side_effect=[err2, err3]):
            with self.assertRaises(M.ModelConfigError) as ctx2:
                M.chat_completion(settings, "s", "u", attempts=2, sleep=delays2.append)
        self.assertNotIn("secret-key", str(ctx2.exception))
        self.assertEqual(delays2, [1.0])

    def test_window_gate_and_cli_errors_have_nonzero_exit(self) -> None:
        today = dt.date.today()
        old_start = (today - dt.timedelta(days=10)).isoformat()
        old_end = (today - dt.timedelta(days=9)).isoformat()
        with self.assertRaises(KnowledgeError) as ctx:
            K.extract(from_date=old_start, to_date=old_end, repo_root=self.root, dry_run=True)
        self.assertIn("--full-backfill", str(ctx.exception))
        allowed = K.extract(from_date=old_start, to_date=old_end, repo_root=self.root,
                            dry_run=True, full_backfill=True, llm=lambda s, u: "{}")
        self.assertTrue(allowed["dry_run"])

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            code = KC.main(["--root", str(self.root), "extract", "--from", old_start, "--to", old_end])
        self.assertEqual(code, 1)
        self.assertIn("--full-backfill", err_buf.getvalue())

        add_principles(self.root)
        with self.assertRaises(S.SafeguardError) as sctx:
            A.audit(date=old_start, repo_root=self.root, dry_run=True)
        self.assertIn("--full-backfill", str(sctx.exception))
        with self.assertRaises(S.SafeguardError):
            A.audit(end=today.isoformat(), days=8, repo_root=self.root, dry_run=True)
        with_backfill = A.audit(date=old_start, repo_root=self.root, dry_run=True, full_backfill=True)
        self.assertEqual(with_backfill["status"], "dry-run")

        with mock.patch.object(H, "sync", return_value={"errors": [{"error": "429"}]}):
            out_buf = io.StringIO()
            err_buf2 = io.StringIO()
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf2):
                code2 = __import__("lever_secondbrain.state.cli", fromlist=["main"]).main(
                    ["--root", str(self.root), "sync-hindsight", "--base", "http://127.0.0.1:9"])
        self.assertEqual(code2, 1)
        self.assertIn("failed batch", err_buf2.getvalue())

        with mock.patch.object(SC, "audit", return_value={"errors": [{"chunk": 1}]}):
            out_buf3 = io.StringIO()
            err_buf3 = io.StringIO()
            with contextlib.redirect_stdout(out_buf3), contextlib.redirect_stderr(err_buf3):
                code3 = SC.main(["--root", str(self.root), "audit", "--date", today.isoformat()])
        self.assertEqual(code3, 1)
        self.assertIn("failed chunk", err_buf3.getvalue())


class WindowGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_gate_accepts_rolling_week_ending_yesterday(self) -> None:
        today = dt.date(2026, 12, 26)
        self.assertFalse(Scope.window_outside_recent("2026-12-19", "2026-12-25", today=today))
        self.assertFalse(Scope.window_outside_recent("2026-12-20", "2026-12-25", today=today))
        self.assertFalse(Scope.window_outside_recent("2026-12-20", "2026-12-26", today=today))

        yesterday = dt.date.today() - dt.timedelta(days=1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = KC.main(["--root", str(self.root), "extract", "--end", yesterday.isoformat(),
                            "--days", "7", "--dry-run"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["period"][1], yesterday.isoformat())

        add_principles(self.root)
        rep = A.audit(end=yesterday.isoformat(), days=7, repo_root=self.root, dry_run=True)
        self.assertEqual(rep["status"], "dry-run")
        self.assertEqual(rep["period"][1], yesterday.isoformat())

    def test_gate_rejects_historical_and_overlong_windows(self) -> None:
        today = dt.date(2026, 12, 26)
        # Historical 7-day window ending the day before yesterday.
        self.assertTrue(Scope.window_outside_recent("2026-12-18", "2026-12-24", today=today))
        # Window spanning more than 7 days.
        self.assertTrue(Scope.window_outside_recent("2026-12-19", "2026-12-26", today=today))

        yesterday = dt.date.today() - dt.timedelta(days=1)
        hist_end = dt.date.today() - dt.timedelta(days=2)
        hist_start = hist_end - dt.timedelta(days=6)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = KC.main(["--root", str(self.root), "extract", "--from", hist_start.isoformat(),
                            "--to", hist_end.isoformat(), "--dry-run"])
        self.assertEqual(code, 1)
        self.assertIn("--full-backfill", err.getvalue())

        with self.assertRaises(KnowledgeError):
            K.extract(from_date=hist_start.isoformat(), to_date=hist_end.isoformat(),
                      repo_root=self.root, dry_run=True)
        overlong_start = yesterday - dt.timedelta(days=7)
        with self.assertRaises(KnowledgeError):
            K.extract(from_date=overlong_start.isoformat(), to_date=yesterday.isoformat(),
                      repo_root=self.root, dry_run=True)

        add_principles(self.root)
        with self.assertRaises(S.SafeguardError):
            A.audit(end=hist_end.isoformat(), days=7, repo_root=self.root, dry_run=True)
        with self.assertRaises(S.SafeguardError):
            A.audit(end=yesterday.isoformat(), days=8, repo_root=self.root, dry_run=True)


class HindsightHashCursorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _mock_http(self, calls: list[tuple[str, str, dict | None]], *,
                   delete_status: int = 204, post_status: int = 200):
        def fake(method: str, url: str, payload: dict | None = None, timeout: int = 900):
            calls.append((method, url, payload))
            if method == "PUT":
                return 200, "{}"
            if method == "POST":
                return post_status, '{"success":true}' if post_status < 300 else '{"detail":"bad"}'
            if method == "DELETE":
                return delete_status, ""
            return 200, "{}"
        return fake

    def _seed_two_chunks(self) -> tuple[Path, list[dict]]:
        add_entry(self.root, "2026-12-25", "FIRST_MARKER " + "a" * 800, eid="u-first", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "SECOND_MARKER " + "b" * 800, eid="u-second", hhmm="09:01")
        md = memory_files(self.root)[0]
        return md, []

    def test_append_sends_only_new_chunk(self) -> None:
        add_entry(self.root, "2026-12-25", "alpha " + "a" * 800, eid="u-1", hhmm="09:00")
        calls: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls)):
            first = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=8, retries=1)
            self.assertEqual(first["status"], "done")
            first_posts = [p for m, _u, p in calls if m == "POST"]
            self.assertEqual(len(first_posts), 1)
            self.assertEqual(len(first_posts[0]["items"]), 1)
            self.assertTrue(first_posts[0]["items"][0]["document_id"].endswith("-0000"))
            self.assertEqual(first_posts[0]["items"][0]["update_mode"], "replace")

            add_entry(self.root, "2026-12-25", "beta " + "b" * 800, eid="u-2", hhmm="09:01")
            calls.clear()
            second = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=8, retries=1)
        self.assertEqual(second["status"], "done")
        posts = [p for m, _u, p in calls if m == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0]["items"]), 1)
        self.assertTrue(posts[0]["items"][0]["document_id"].endswith("-0001"))
        self.assertIn("beta", posts[0]["items"][0]["content"])
        cursor = json.loads(H.cursor_path(self.root).read_text(encoding="utf-8"))
        state = next(iter(cursor["files"].values()))
        self.assertEqual(state["chunks_total"], 2)
        self.assertEqual(len(state["chunk_hashes"]), 2)
        self.assertTrue(all(isinstance(h, str) and len(h) == 64 for h in state["chunk_hashes"]))

    def test_partial_modification_sends_only_changed_chunk(self) -> None:
        md, _ = self._seed_two_chunks()
        calls: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls)):
            H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
            text = md.read_text(encoding="utf-8")
            self.assertIn("SECOND_MARKER", text)
            md.write_text(text.replace("SECOND_MARKER", "SECOND_CHANGED", 1), encoding="utf-8")
            calls.clear()
            rep = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        self.assertEqual(rep["status"], "done")
        posts = [p for m, _u, p in calls if m == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0]["items"]), 1)
        self.assertTrue(posts[0]["items"][0]["document_id"].endswith("-0001"))
        self.assertIn("SECOND_CHANGED", posts[0]["items"][0]["content"])

    def test_tail_delete_and_unsupported_pending_cleanup(self) -> None:
        md, _ = self._seed_two_chunks()
        calls: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls, delete_status=405)):
            H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
            text = md.read_text(encoding="utf-8")
            first = text.find("\n## [")
            second = text.find("\n## [", first + 1)
            self.assertGreater(second, first)
            md.write_text(text[:second].rstrip() + "\n", encoding="utf-8")
            calls.clear()
            rep = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        deletes = [(m, u) for m, u, _p in calls if m == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertIn("/documents/", deletes[0][1])
        self.assertTrue(deletes[0][1].endswith("-0001"))
        self.assertFalse(rep["delete_supported"])
        self.assertEqual(rep["deletions_attempted"], 1)
        self.assertEqual(rep["deletions_done"], 0)
        self.assertEqual(len(rep["pending_cleanup"]), 1)
        self.assertEqual(rep["pending_cleanup"][0]["document_id"][-5:], "-0001")
        cursor = json.loads(H.cursor_path(self.root).read_text(encoding="utf-8"))
        state = next(iter(cursor["files"].values()))
        self.assertEqual(state["chunks_total"], 1)
        self.assertEqual(len(state["chunk_hashes"]), 1)
        self.assertEqual(len(state["pending_cleanup"]), 1)

        calls2: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls2, delete_status=204)):
            rep2 = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        self.assertTrue(rep2["delete_supported"])
        self.assertEqual(rep2["deletions_done"], 1)
        self.assertEqual(rep2["pending_cleanup"], [])
        self.assertEqual([m for m, _u, _p in calls2 if m == "DELETE"], ["DELETE"])

    def test_parallel_workers_hash_cursor_consistency(self) -> None:
        add_entry(self.root, "2026-12-25", "parallel alpha " + "a" * 800, eid="u-p1", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "parallel beta " + "b" * 800, eid="u-p2", hhmm="09:01")
        calls: list[tuple[str, str, dict | None]] = []
        lock = __import__("threading").Lock()

        def fake(method: str, url: str, payload: dict | None = None, timeout: int = 900):
            with lock:
                calls.append((method, url, payload))
            if method == "PUT":
                return 200, "{}"
            if method == "POST":
                return 200, '{"success":true}'
            return 200, "{}"

        with mock.patch.object(H, "_http", side_effect=fake):
            first = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=1, workers=2, retries=1)
            self.assertEqual(first["status"], "done")
            add_entry(self.root, "2026-12-25", "parallel gamma " + "c" * 800, eid="u-p3", hhmm="09:02")
            calls.clear()
            second = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=1, workers=2, retries=1)
        self.assertEqual(second["status"], "done")
        posts = [p for m, _u, p in calls if m == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0]["items"]), 1)
        self.assertIn("gamma", posts[0]["items"][0]["content"])
        cursor = json.loads(H.cursor_path(self.root).read_text(encoding="utf-8"))
        state = next(iter(cursor["files"].values()))
        self.assertEqual(len(state["chunk_hashes"]), state["chunks_total"])
        self.assertEqual(state["chunks_done"], state["chunks_total"])
        self.assertTrue(all(isinstance(h, str) and len(h) == 64 for h in state["chunk_hashes"]))

    def test_legacy_cursor_migration_prefix_and_no_resend(self) -> None:
        add_entry(self.root, "2026-12-25", "legacy " + "a" * 800, eid="u-1")
        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        st = md.stat()
        cpath = H.cursor_path(self.root)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps({"files": {rel: {
            "size": st.st_size, "mtime": st.st_mtime,
            "chunks_done": 1, "chunks_total": 1,
        }}}), encoding="utf-8")
        calls: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls)):
            rep = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        self.assertEqual(rep["status"], "up-to-date")
        self.assertEqual([p for m, _u, p in calls if m == "POST"], [])
        self.assertEqual(rep["hash_migrations"][0]["strategy"], "filled_hashes_no_send")
        state = json.loads(cpath.read_text(encoding="utf-8"))["files"][rel]
        self.assertEqual(len(state["chunk_hashes"]), 1)
        self.assertEqual(state["chunks_done"], 1)

        # Legacy partial prefix on an unchanged two-chunk file resumes at chunk 1.
        self.tmp.cleanup()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)
        add_entry(self.root, "2026-12-25", "first " + "a" * 800, eid="u-1", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "second " + "b" * 800, eid="u-2", hhmm="09:01")
        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        st = md.stat()
        cpath = H.cursor_path(self.root)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps({"files": {rel: {
            "size": st.st_size, "mtime": st.st_mtime,
            "chunks_done": 1, "chunks_total": 2,
        }}}), encoding="utf-8")
        calls2: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls2)):
            rep2 = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        self.assertEqual(rep2["status"], "done")
        self.assertEqual(rep2["hash_migrations"][0]["strategy"], "prefix_resume")
        posts = [p for m, _u, p in calls2 if m == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(posts[0]["items"]), 1)
        self.assertTrue(posts[0]["items"][0]["document_id"].endswith("-0001"))

    def test_legacy_cursor_infers_chunk_chars_and_dry_run_is_read_only(self) -> None:
        add_entry(self.root, "2026-12-25", "first " + "a" * 800, eid="u-1", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "second " + "b" * 800, eid="u-2", hhmm="09:01")
        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        st = md.stat()
        cpath = H.cursor_path(self.root)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        legacy = json.dumps({"files": {rel: {
            "size": st.st_size, "mtime": st.st_mtime,
            "chunks_done": 2, "chunks_total": 2,
        }}}).encode("utf-8")
        cpath.write_bytes(legacy)

        rep = H.sync(repo_root=self.root, dry_run=True, retries=1)
        self.assertEqual(cpath.read_bytes(), legacy)
        self.assertEqual(rep["chunk_chars"], 1500)
        self.assertEqual(rep["chunk_chars_source"], "inferred")
        self.assertIsNone(rep["chunk_chars_recorded"])
        self.assertIsNone(rep["chunk_chars_mismatch"])
        self.assertEqual(rep["chunks_pending"], 0)
        self.assertEqual(rep["hash_migrations"][0]["strategy"], "filled_hashes_no_send")

        with mock.patch.object(H, "_http", side_effect=AssertionError("no send expected")):
            rep2 = H.sync(repo_root=self.root, retries=1)
        self.assertEqual(rep2["status"], "up-to-date")
        self.assertEqual(rep2["chunk_chars"], 1500)
        self.assertEqual(rep2["chunk_chars_source"], "inferred")
        cursor = json.loads(cpath.read_text(encoding="utf-8"))
        self.assertEqual(cursor["chunk_chars"], 1500)
        self.assertEqual(len(cursor["files"][rel]["chunk_hashes"]), 2)

    def test_cursor_chunk_chars_reused_and_explicit_change_reported(self) -> None:
        add_entry(self.root, "2026-12-25", "first " + "a" * 800, eid="u-1", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "second " + "b" * 800, eid="u-2", hhmm="09:01")
        calls: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls)):
            first = H.sync(repo_root=self.root, chunk_chars=1500, retries=1)
        self.assertEqual(first["status"], "done")
        self.assertEqual(first["chunk_chars"], 1500)
        self.assertEqual(first["chunk_chars_source"], "explicit")
        self.assertFalse(first["chunk_chars_changed"])
        cpath = H.cursor_path(self.root)
        cursor = json.loads(cpath.read_text(encoding="utf-8"))
        self.assertEqual(cursor["chunk_chars"], 1500)

        with mock.patch.object(H, "_http", side_effect=AssertionError("no send expected")):
            second = H.sync(repo_root=self.root, dry_run=True)
        self.assertEqual(second["chunk_chars"], 1500)
        self.assertEqual(second["chunk_chars_source"], "cursor")
        self.assertEqual(second["chunk_chars_recorded"], 1500)
        self.assertFalse(second["chunk_chars_changed"])
        self.assertEqual(second["chunks_pending"], 0)

        third = H.sync(repo_root=self.root, chunk_chars=2000, dry_run=True)
        self.assertEqual(third["chunk_chars"], 2000)
        self.assertEqual(third["chunk_chars_source"], "explicit")
        self.assertTrue(third["chunk_chars_changed"])
        self.assertEqual(third["chunk_chars_recorded"], 1500)
        fourth = H.sync(repo_root=self.root, chunk_chars=1500, dry_run=True)
        self.assertFalse(fourth["chunk_chars_changed"])

        calls2: list[tuple[str, str, dict | None]] = []
        with mock.patch.object(H, "_http", side_effect=self._mock_http(calls2)):
            fifth = H.sync(repo_root=self.root, chunk_chars=2000, retries=1)
        self.assertTrue(fifth["chunk_chars_changed"])
        cursor = json.loads(cpath.read_text(encoding="utf-8"))
        self.assertEqual(cursor["chunk_chars"], 2000)

    def test_ambiguous_legacy_chunk_chars_marks_mismatch_and_refuses_send(self) -> None:
        add_entry(self.root, "2026-12-25", "first " + "a" * 800, eid="u-1", hhmm="09:00")
        add_entry(self.root, "2026-12-25", "second " + "b" * 800, eid="u-2", hhmm="09:01")
        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        st = md.stat()
        cpath = H.cursor_path(self.root)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        legacy = json.dumps({"files": {rel: {
            "size": st.st_size, "mtime": st.st_mtime,
            "chunks_done": 5, "chunks_total": 5,
        }}}).encode("utf-8")
        cpath.write_bytes(legacy)

        dry = H.sync(repo_root=self.root, dry_run=True)
        self.assertEqual(dry["status"], "chunk_chars_mismatch")
        self.assertTrue(dry["chunk_chars_mismatch"])
        self.assertEqual(dry["batches_sent"], 0)
        self.assertEqual(dry["hash_migrations"], [])
        self.assertEqual(cpath.read_bytes(), legacy)

        with mock.patch.object(H, "_http", side_effect=AssertionError("must refuse before HTTP")):
            refused = H.sync(repo_root=self.root, retries=1)
        self.assertEqual(refused["status"], "chunk_chars_mismatch")
        self.assertTrue(refused["chunk_chars_mismatch"])
        self.assertEqual(cpath.read_bytes(), legacy)

        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = StateCLI.main(["--root", str(self.root), "sync-hindsight"])
        self.assertEqual(code, 1)
        self.assertIn("chunk_chars", err.getvalue())
        self.assertIn("chunk_chars_mismatch", out.getvalue())

        out2 = io.StringIO()
        err2 = io.StringIO()
        with contextlib.redirect_stdout(out2), contextlib.redirect_stderr(err2):
            code2 = StateCLI.main(["--root", str(self.root), "sync-hindsight", "--dry-run"])
        self.assertEqual(code2, 0)
        self.assertEqual(err2.getvalue(), "")
        parsed = json.loads(out2.getvalue())
        self.assertEqual(parsed["status"], "chunk_chars_mismatch")
        self.assertTrue(parsed["chunk_chars_mismatch"])


class UnifiedQueryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)
        add_entry(self.root, "2026-12-25", "semantic target alpha keyword", eid="u-q1")
        add_entry(self.root, "2026-12-25", "exact quote beta path.md#u-q1", eid="u-q2")
        F.index_memory(repo_root=self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_auto_fallback_when_hindsight_unreachable(self) -> None:
        with mock.patch.dict(os.environ, {"SB_HINDSIGHT_ENABLED": "1"}), \
                mock.patch.object(H, "health", return_value={"reachable": False, "error": "refused"}):
            rep = UQ.query("alpha", mode="auto", repo_root=self.root)
        self.assertEqual(rep["mode_requested"], "auto")
        self.assertEqual(rep["engine_used"], "fts")
        self.assertTrue(rep["fallback_used"])
        self.assertIn("hindsight_unreachable", rep["fallback_reason"])
        self.assertEqual(rep["count"], 1)

    def test_auto_routing_and_coordinate_mapping(self) -> None:
        with mock.patch.object(H, "health", return_value={"reachable": True}), \
                mock.patch.object(H, "recall", side_effect=AssertionError("relay not allowed")):
            fts_rep = UQ.query("verbatim \"exact quote\" path.md", mode="auto", repo_root=self.root)
        self.assertEqual(fts_rep["engine_used"], "fts")
        self.assertEqual(fts_rep["routing_reason"], "exact_quote")
        with mock.patch.object(H, "health", return_value={"reachable": True}), \
                mock.patch.object(H, "recall", side_effect=AssertionError("relay not allowed")):
            date_rep = UQ.query("what happened on 2026-12-25", mode="auto", repo_root=self.root)
        self.assertEqual(date_rep["engine_used"], "fts")
        self.assertEqual(date_rep["routing_reason"], "date")

        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        prefix = "sb-" + __import__("hashlib").sha1(rel.encode("utf-8")).hexdigest()[:12]
        payload = {"results": [{
            "text": "### [09:00] user · " + rel + "#u-q1\nsemantic target alpha keyword",
            "document_id": prefix + "-0000",
            "metadata": {"source": rel, "date": "2026-12-25", "chunk": "0"},
            "scores": {"final": 0.8},
        }]}

        def fake_http(method: str, url: str, payload_arg: dict | None = None, timeout: int = 300):
            if url.endswith("/health"):
                return 200, '{"status":"ok"}'
            return 200, json.dumps(payload)

        with mock.patch.dict(os.environ, {"SB_HINDSIGHT_ENABLED": "1"}), \
                mock.patch.object(H, "_http", side_effect=fake_http):
            hs_rep = UQ.query("tell me about the project timeline", mode="auto", repo_root=self.root)
        self.assertEqual(hs_rep["engine_used"], "hindsight")
        self.assertEqual(hs_rep["routing_reason"], "semantic_or_timeline")
        self.assertFalse(hs_rep["fallback_used"])
        hit = hs_rep["results"][0]
        self.assertEqual(hit["source"], rel)
        self.assertEqual(hit["date"], "2026-12-25")
        self.assertEqual(hit["chunk"], "0")
        self.assertTrue(hit["coordinate"].endswith(rel + "#u-q1"))

    def test_hybrid_merges_and_dedupes_by_coordinate(self) -> None:
        md = memory_files(self.root)[0]
        rel = md.relative_to(self.root / "vault" / "01-memory").as_posix()
        hit = next(h for h in F.search("alpha", repo_root=self.root)["hits"])
        payload = {"results": [{
            "text": "alpha keyword duplicate",
            "document_id": "sb-fake-0000",
            "metadata": {"coordinate": hit["coordinate"], "source": rel,
                         "date": "2026-12-25", "chunk": "0"},
            "scores": {"final": 0.5},
        }]}

        def fake_http(method: str, url: str, payload_arg: dict | None = None, timeout: int = 300):
            return 200, json.dumps(payload)

        with mock.patch.object(H, "_http", side_effect=fake_http):
            rep = UQ.query("alpha keyword", mode="hybrid", repo_root=self.root)
        self.assertEqual(rep["engine_used"], "hybrid")
        self.assertEqual(rep["count"], 1)
        self.assertEqual(rep["results"][0]["engines"], ["fts", "hindsight"])
        self.assertEqual(rep["results"][0]["coordinate"], hit["coordinate"])

    def test_cli_query_fts_json_shape(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.state.cli", "--root", str(self.root),
             "query", "alpha", "--mode", "fts"],
            cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        for key in ("mode_requested", "engine_used", "fallback", "results"):
            self.assertIn(key, payload)
        self.assertEqual(payload["mode_requested"], "fts")
        self.assertEqual(payload["engine_used"], "fts")


class SafeguardsDualLevelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_low_risk_first_lightweight_then_second_escalates(self) -> None:
        kw = {"repo_root": self.root, "lang": "en"}
        first = S.record("sync skipped after edit", "no hash cursor", "script", date="2026-12-20",
                         failure_class="missed_sync", risk="low", **kw)
        e1 = first["entry"]
        self.assertEqual(e1["occurrence"], 1)
        self.assertTrue(e1.get("lightweight_fix"))
        self.assertFalse(e1.get("escalated"))
        self.assertFalse(e1.get("class_sweep_required"))
        self.assertFalse(e1.get("hard_check_required"))
        second = S.record("sync skipped after edit", "no hash cursor", "script", date="2026-12-21",
                          failure_class="missed_sync", risk="low", **kw)
        e2 = second["entry"]
        self.assertEqual(e2["occurrence"], 2)
        self.assertTrue(e2["escalated"])
        self.assertTrue(e2["hard_check_required"])
        self.assertTrue(e2["class_sweep_required"])
        self.assertFalse(e2.get("lightweight_fix"))
        ledger = (self.root / "vault" / "02-spaces" / "safeguards" / "review-ledger.md").read_text(encoding="utf-8")
        self.assertIn("Failure class: missed_sync", ledger)
        self.assertIn("Escalated: yes", ledger)

    def test_high_risk_first_requires_sweep_and_hard_check(self) -> None:
        kw = {"repo_root": self.root, "lang": "en"}
        rep = S.record("wrote outside allowed vault", "boundary unchecked", "architecture",
                       date="2026-12-20", failure_class="boundary_leak", risk="high", **kw)
        entry = rep["entry"]
        self.assertEqual(entry["occurrence"], 1)
        self.assertTrue(entry["class_sweep_required"])
        self.assertTrue(entry["hard_check_required"])
        self.assertFalse(entry["lightweight_fix"])
        self.assertFalse(entry["escalated"])
        self.assertEqual(entry["risk"], "high")
        with self.assertRaises(S.SafeguardError):
            S.record("bad", "bad", "script", failure_class="made_up", repo_root=self.root, lang="en")
        with self.assertRaises(S.SafeguardError):
            S.record("bad", "bad", "script", risk="extreme", repo_root=self.root, lang="en")

    def test_old_ledger_still_readable_and_appendable(self) -> None:
        sdir = self.root / "vault" / "02-spaces" / "safeguards"
        sdir.mkdir(parents=True)
        old_ledger = (
            "# Review ledger\n\n"
            "## narrative\n\nOld prose stays here.\n\n"
            "<!-- sb-s entry: {\"id\": \"S-20261220-001\", \"date\": \"2026-12-20\", "
            "\"recorded_at\": \"2026-12-20T09:00:00+00:00\", \"kind\": \"deviation\", "
            "\"fact\": \"old fact\", \"cause\": \"old cause\", \"target\": \"script\", "
            "\"status\": \"open\"} -->\n"
            "### S-20261220-001 · old\n"
            "- Deviation fact: old fact\n"
            "- Root cause: old cause\n"
            "- Push-down target: script\n"
            "- Closure verified: no\n"
            "<!-- /sb-s -->\n"
        )
        (sdir / "review-ledger.md").write_text(old_ledger, encoding="utf-8")
        st = S.status(self.root, lang="en")
        self.assertEqual(st["ledger_open"], 1)
        out = S.record("new fact", "new cause", "skill", failure_class="contract_drift",
                       risk="low", repo_root=self.root, lang="en")
        self.assertEqual(out["entry"]["occurrence"], 1)
        text = (sdir / "review-ledger.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(old_ledger))

    def test_audit_prompt_optional_failure_class_and_validation(self) -> None:
        self.assertIn("failure_class", A._system_prompt())
        self.assertIn("contract_drift", A._system_prompt())
        known = {"dialogue/2026-12-25__a.md#u1"}
        base = {
            "class": "principle_breach",
            "principle_clause": "P1: evidence",
            "coordinate": "dialogue/2026-12-25__a.md#u1",
            "quote": "done",
            "deviation_fact": "claimed done without evidence",
            "root_cause_layer": "script",
            "scriptable": True,
        }
        raw = [dict(base),
               dict(base, deviation_fact="different fact 1", failure_class="shallow_verification"),
               dict(base, deviation_fact="different fact 2", failure_class="not_a_class")]
        valid, skipped = A.validate_findings(
            raw, known_coords=known, period_coords=known, root=self.root,
            start="2026-12-25", end="2026-12-25",
        )
        self.assertEqual(skipped, [])
        self.assertEqual(len(valid), 3)
        self.assertNotIn("failure_class", valid[0])
        self.assertEqual(valid[1]["failure_class"], "shallow_verification")
        self.assertNotIn("failure_class", valid[2])

    def test_audit_chunk_checkpoint_resume(self) -> None:
        add_principles(self.root)
        day = dt.date.today().isoformat()
        add_entry(self.root, day, "MARKER_ONE " + "a" * 900, eid="u-a", hhmm="09:00")
        add_entry(self.root, day, "MARKER_TWO " + "b" * 900, eid="u-b", hhmm="09:01")
        out = self.root / ".runtime" / "logs" / "resume_audit.json"
        fail = {"two": True}
        calls: list[str] = []

        def llm(system: str, user: str) -> str:
            calls.append(user)
            if "MARKER_TWO" in user and fail["two"]:
                fail["two"] = False
                raise RuntimeError("transient model 429")
            return '{"findings": []}'

        first = A.audit(date=day, repo_root=self.root, budget_chars=2000, llm=llm, out=out)
        self.assertEqual(len(first["errors"]), 1)
        self.assertEqual(first["chunks"], 2)
        cursor_path = self.root / A.CURSOR_REL
        self.assertTrue(cursor_path.is_file())
        cursor = json.loads(cursor_path.read_text(encoding="utf-8"))
        period = cursor["periods"][day + ".." + day]["chunks"]
        self.assertEqual(period["0"]["status"], "done")
        self.assertEqual(period["1"]["status"], "failed")

        calls2: list[str] = []

        def llm2(system: str, user: str) -> str:
            calls2.append(user)
            return '{"findings": []}'

        second = A.audit(date=day, repo_root=self.root, budget_chars=2000, llm=llm2,
                         out=out, resume=True)
        self.assertEqual(second["errors"], [])
        self.assertEqual(second["resumed_chunks"], 1)
        self.assertEqual(len(calls2), 1)
        self.assertIn("MARKER_TWO", calls2[0])
        self.assertEqual(second["counts"]["findings"], 0)


class QuotaLinterTests(unittest.TestCase):
    def test_warning_only_and_whitelist(self) -> None:
        spec = importlib.util.spec_from_file_location("sb_check_boundaries",
                                                      REPO / "lever_secondbrain" / "tests" / "check_boundaries.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "docs"
            docs.mkdir()
            (docs / "sample.md").write_text(
                "# Sample\n"
                "最多 " + "3 条" + "结果\n"
                "<!-- quota-ok: physical screen height -->\n"
                "最多 5 条\n"
                "最多 6 条 quota-ok: physical screen height\n"
                "ordinary line\n"
                "expires after " + "30 days\n",
                encoding="utf-8",
            )
            old_root, old_dirs = mod.ROOT, mod.QUOTA_DIRS
            mod.ROOT, mod.QUOTA_DIRS = root, ("docs",)
            try:
                warnings = mod.scan_quotas()
            finally:
                mod.ROOT, mod.QUOTA_DIRS = old_root, old_dirs
        self.assertEqual([w["line"] for w in warnings], [2, 7])
        self.assertTrue(all(w["file"] == "docs/sample.md" and w["module"] == "docs" for w in warnings))
        self.assertIn("3 条", warnings[0]["match"])


if __name__ == "__main__":
    unittest.main()
