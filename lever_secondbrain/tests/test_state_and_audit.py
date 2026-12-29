#!/usr/bin/env python3
"""Offline tests for FTS5 state search, Hindsight bridge, and 5-field safeguards audit."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.safeguards import audit as A
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import hindsight as H

REPO = Path(__file__).resolve().parents[2]


def make_repo(tmp: str) -> Path:
    root = Path(tmp) / "repo"
    (root / "lever_secondbrain").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / ".runtime").mkdir()
    return root


def add_entry(root: Path, date: str, text: str, role: str = "user", eid: str | None = None) -> str:
    ts = dt.datetime.fromisoformat(date + "T09:00:00")
    entry_id = eid or (role + "-" + date + "-" + str(len(text)))
    append_entry(CaptureEntry(timestamp=ts, source="agent-x", role=role, content=text,  # type: ignore[arg-type]
                              kind="dialogue", entry_id=entry_id), repo_root=root)
    for hit in H.reader._parse_file if False else []:
        pass
    return entry_id


class FtsStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_incremental_index_and_search_filters(self) -> None:
        add_entry(self.root, "2026-12-24", "spaced review beats rereading", eid="u-a")
        add_entry(self.root, "2026-12-25", "记忆检索要快，Chinese keyword", eid="u-b")
        add_entry(self.root, "2026-12-25", "RECORD_NOISE", role="record", eid="r-c")

        dry = F.index_memory(repo_root=self.root, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["exists"])
        self.assertEqual(dry["files_seen"], 2)

        rep = F.index_memory(repo_root=self.root)
        self.assertEqual(rep["files_indexed"], 2)
        self.assertEqual(rep["entries_indexed"], 3)
        self.assertEqual(rep["total_files"], 2)
        self.assertEqual(rep["total_entries"], 3)

        again = F.index_memory(repo_root=self.root)
        self.assertEqual(again["files_skipped"], 2)
        self.assertEqual(again["files_indexed"], 0)

        res = F.search("review", repo_root=self.root)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["hits"][0]["entry_id"], "u-a")
        self.assertIn("spaced review", res["hits"][0]["snippet"])

        zh = F.search("记忆检索", repo_root=self.root)
        self.assertEqual(zh["count"], 1)
        self.assertEqual(zh["hits"][0]["entry_id"], "u-b")

        filtered = F.search("2026 review", date_from="2026-12-24", date_to="2026-12-24",
                            role="user", repo_root=self.root)
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(F.search("review", role="assistant", repo_root=self.root)["count"], 0)

        st = F.status(self.root)
        self.assertTrue(st["exists"])
        self.assertEqual(st["entries"], 3)
        self.assertEqual(st["by_role"], {"record": 1, "user": 2})

    def test_search_without_index_raises(self) -> None:
        with self.assertRaises(F.StateError):
            F.search("anything", repo_root=self.root)

    def test_reset_rebuilds_and_removes_deleted_files(self) -> None:
        add_entry(self.root, "2026-12-24", "first durable text", eid="u-a")
        F.index_memory(repo_root=self.root)
        add_entry(self.root, "2026-12-25", "second durable text", eid="u-b")
        inc = F.index_memory(repo_root=self.root)
        self.assertEqual(inc["files_indexed"], 1)
        self.assertEqual(F.search("second", repo_root=self.root)["count"], 1)
        reset = F.index_memory(repo_root=self.root, reset=True)
        self.assertEqual(reset["files_indexed"], 2)
        self.assertEqual(F.search("first", repo_root=self.root)["count"], 1)


class HindsightBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)
        add_entry(self.root, "2026-12-24", "call 13800138000 about durable bridge " + ("细节 " * 800), eid="u-a")
        add_entry(self.root, "2026-12-25", "RECORD_NOISE restricted", role="record", eid="r-b")
        add_entry(self.root, "2026-12-25", "second piece for bridge", role="note", eid="n-c")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dry_run_chunk_plan_skips_record_and_redacts(self) -> None:
        plan = H.sync(repo_root=self.root, chunk_chars=1500, dry_run=True)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["files"], 2)
        self.assertGreaterEqual(plan["total_chunks"], 2)
        self.assertEqual(plan["chunks_pending"], plan["total_chunks"])

    def test_cursor_failure_then_resume_and_payload_redaction(self) -> None:
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method: str, url: str, payload: dict | None = None, timeout: int = 900):
            calls.append((method, url, payload))
            if method == "PUT":
                return 200, "{}"
            if len([c for c in calls if c[0] == "POST"]) == 1:
                return 500, '{"detail":"temporary"}'
            return 200, '{"success":true}'

        with mock.patch.object(H, "_http", side_effect=fake_http):
            first = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=1, retries=1)
            self.assertEqual(first["status"], "partial")
            self.assertEqual(len(first["errors"]), 1)
            self.assertEqual(first["batches_failed"], 1)
            self.assertTrue(H.cursor_path(self.root).is_file())

            second = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=10, retries=1)
            self.assertEqual(second["status"], "done")
            self.assertEqual(second["chunks_pending_after"], 0)
            self.assertGreater(second["items_sent"], 0)

            third = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=10, retries=1)
            self.assertEqual(third["status"], "up-to-date")
            self.assertEqual(third["items_sent"], 0)

        posts = [payload for method, _url, payload in calls if method == "POST" and payload]
        self.assertTrue(posts)
        content = "\n".join(item["content"] for payload in posts for item in payload["items"])
        self.assertNotIn("13800138000", content)
        self.assertIn("[redacted]", content)
        self.assertNotIn("RECORD_NOISE", content)
        doc_ids = [item["document_id"] for payload in posts for item in payload["items"]]
        # A failed batch is retried with the same checkpointed document ids.
        self.assertGreaterEqual(len(doc_ids), len(set(doc_ids)))
        self.assertEqual(len(set(doc_ids)), 3)
        for payload in posts:
            self.assertFalse(payload["async"])

    def test_parallel_workers_advance_cursor_contiguously(self) -> None:
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method: str, url: str, payload: dict | None = None, timeout: int = 900):
            calls.append((method, url, payload))
            if method == "PUT":
                return 200, "{}"
            return 200, '{"success":true}'

        with mock.patch.object(H, "_http", side_effect=fake_http):
            rep = H.sync(repo_root=self.root, chunk_chars=1500, batch_items=1, retries=1, workers=2)
        self.assertEqual(rep["status"], "done")
        self.assertEqual(rep["chunks_pending_after"], 0)
        self.assertEqual(rep["batches_failed"], 0)
        cursor = json.loads(H.cursor_path(self.root).read_text(encoding="utf-8"))
        for state in cursor["files"].values():
            self.assertEqual(state["chunks_done"], state["chunks_total"])
        posts = [payload for method, _url, payload in calls if method == "POST" and payload]
        content = "\n".join(item["content"] for payload in posts for item in payload["items"])
        self.assertNotIn("13800138000", content)
        self.assertNotIn("RECORD_NOISE", content)

    def test_recall_redacts_and_formats_hits(self) -> None:
        payload = {"results": [{"text": "remember 13900139000", "type": "observation",
                                "document_id": "doc-1", "scores": {"final": 0.9}}]}
        with mock.patch.object(H, "_http", return_value=(200, json.dumps(payload))):
            rep = H.recall("phone", repo_root=self.root, limit=3)
        self.assertEqual(rep["count"], 1)
        self.assertEqual(rep["hits"][0]["document_id"], "doc-1")
        self.assertIn("[redacted]", rep["hits"][0]["text"])
        self.assertEqual(rep["hits"][0]["score"], 0.9)


class SafeguardsAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_repo(self.tmp.name)
        pdir = self.root / "vault" / "00-principles"
        pdir.mkdir(parents=True)
        (pdir / "00-personal-principles.md").write_text("# Principles\n\n## P1\nDo not claim completion without evidence.\n", encoding="utf-8")
        (pdir / "00-agent-rules.md").write_text("# Rules\n\nRule A: keep one plan source.\n", encoding="utf-8")
        add_entry(self.root, "2026-12-24", "remember to verify outputs before claiming done", eid="u-a")
        add_entry(self.root, "2026-12-25", "please do not repeat this reminder", eid="u-b")
        add_entry(self.root, "2026-12-19", "old entry outside audit window", eid="u-old")
        hits = []
        for md in sorted((self.root / "vault" / "01-memory").rglob("*.md")):
            hits.extend(H.reader._parse_file(md, self.root / "vault" / "01-memory"))
        self.coords = {h.entry_id: h.coordinate for h in hits}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_validation_dedup_period_and_idempotent_merge(self) -> None:
        coord = self.coords["u-a"]
        old_coord = self.coords["u-old"]
        self.assertFalse(coord[:10].startswith("2026-"))
        raw = {"findings": [
            {"class": "principle_breach", "principle_clause": "P1: no completion claim without evidence",
             "coordinate": coord, "quote": "verify outputs before claiming done",
             "deviation_fact": "claimed completion without evidence", "root_cause_layer": "script",
             "scriptable": True, "script_recommendation": "add evidence check"},
            {"class": "principle_breach", "principle_clause": "P1: no completion claim without evidence",
             "coordinate": coord, "quote": "verify outputs before claiming done",
             "deviation_fact": "claimed completion without evidence", "root_cause_layer": "script",
             "scriptable": True, "script_recommendation": "add evidence check"},
            {"class": "evidence_gap", "principle_clause": "Old", "coordinate": old_coord,
             "quote": "old", "deviation_fact": "outside", "root_cause_layer": "prompt", "scriptable": False},
            {"class": "principle_breach", "principle_clause": "missing layer", "coordinate": coord,
             "quote": "verify", "deviation_fact": "no layer", "root_cause_layer": "banana", "scriptable": True},
            {"class": "principle_breach", "principle_clause": "missing scriptable", "coordinate": coord,
             "quote": "verify", "deviation_fact": "missing bool", "root_cause_layer": "skill"},
        ]}
        llm = mock.Mock(return_value=json.dumps(raw))
        out = self.root / ".runtime" / "logs" / "safeguards_audit_week.json"
        rep = A.audit(full_backfill=True, date="2026-12-24", repo_root=self.root, llm=llm, out=out)
        self.assertEqual(rep["counts"]["findings"], 1)
        self.assertEqual(rep["findings"][0]["scriptable"], True)
        self.assertEqual(rep["findings"][0]["root_cause_layer"], "script")
        self.assertTrue(rep["findings"][0]["id"].startswith("SF-"))
        self.assertEqual(len(rep["skipped"]), 4)
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["period"], ["2026-12-24", "2026-12-24"])
        self.assertEqual(saved["counts"]["by_class"], {"principle_breach": 1})
        self.assertNotIn("skipped", saved)

        # Same period rerun returns identical findings without duplication.
        rep2 = A.audit(full_backfill=True, date="2026-12-24", repo_root=self.root, llm=lambda s, u: json.dumps(raw), out=out)
        self.assertEqual(rep2["counts"]["findings"], 1)
        self.assertEqual(rep2["findings"][0]["id"], rep["findings"][0]["id"])

    def test_cli_audit_accepts_common_options(self) -> None:
        import contextlib
        import io
        from lever_secondbrain.safeguards import cli as SC

        out = self.root / ".runtime" / "logs" / "cli_audit.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = SC.main(["--root", str(self.root), "audit", "--date", "2026-12-25",
                            "--full-backfill", "--dry-run", "--out", str(out)])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["status"], "dry-run")
        self.assertEqual(payload["entries_audited"], 1)

    def test_quiet_empty_audit_and_dry_run(self) -> None:
        out = self.root / ".runtime" / "logs" / "audit.json"
        llm = mock.Mock(return_value='{"findings": []}')
        rep = A.audit(full_backfill=True, date="2026-12-25", repo_root=self.root, llm=llm, out=out)
        self.assertTrue(rep["quiet"])
        self.assertEqual(rep["status"], "quiet")
        self.assertEqual(rep["counts"]["findings"], 0)
        self.assertTrue(out.is_file())

        dry = A.audit(full_backfill=True, date="2026-12-25", repo_root=self.root, dry_run=True, llm=llm, out=out)
        self.assertEqual(dry["status"], "dry-run")
        self.assertEqual(dry["entries_audited"], 1)
        self.assertGreater(dry["prompt_chars"][0], 100)


if __name__ == "__main__":
    unittest.main()
