#!/usr/bin/env python3
"""Tests for session continuity, multi-machine outbox/ingest, and remote read API.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lever_secondbrain.capture.sync import emit_outbox, ingest_incoming, make_packet
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.query.reader import get_session, list_sessions
from lever_secondbrain.query.server import build_server

REPO = Path(__file__).resolve().parents[2]
TOKEN = "synthetic-read-token"


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


class TempRepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def cli_json(self, *args: str):
        proc = run_cli(["lever_secondbrain.query.cli", *args])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)


def write(root: Path, when: dt.datetime, source: str, role: str, content: str, eid: str,
          session: str | None = None, machine: str | None = None) -> None:
    append_entry(CaptureEntry(timestamp=when, source=source, role=role, content=content, kind="dialogue",
                              entry_id=eid, session=session, machine_id=machine), repo_root=root)


class SessionContinuityTests(TempRepoCase):
    def setUp(self) -> None:
        super().setUp()
        d1 = dt.datetime(2026, 12, 24)
        d2 = dt.datetime(2026, 12, 25)
        # Two concurrent windows interleaved on the same day, window A continues next day.
        write(self.root, d1.replace(hour=23, minute=50), "agent-a", "user", "A1 window-a start", "a1", "sess-A", "edge-1")
        write(self.root, d1.replace(hour=23, minute=51), "agent-b", "user", "B1 window-b start", "b1", "sess-B")
        write(self.root, d1.replace(hour=23, minute=55), "agent-a", "assistant", "A2 reply", "a2", "sess-A", "edge-1")
        write(self.root, d1.replace(hour=23, minute=56), "agent-b", "assistant", "B2 reply", "b2", "sess-B")
        write(self.root, d2.replace(hour=0, minute=5), "agent-a", "user", "A3 continues after midnight", "a3", "sess-A", "edge-2")
        write(self.root, d2.replace(hour=0, minute=6), "agent-c", "user", "C1 unrelated no session", "c1")
        write(self.root, d2.replace(hour=0, minute=7), "agent-a", "assistant", "A4 final", "a4", "sess-A", "edge-2")

    def test_session_reconstructs_cross_day_without_bleed(self) -> None:
        hits = self.cli_json("--root", str(self.root), "session", "sess-A")
        self.assertEqual([h["entry_id"] for h in hits], ["a1", "a2", "a3", "a4"])
        self.assertEqual([h["date"] for h in hits], ["2026-12-24", "2026-12-24", "2026-12-25", "2026-12-25"])
        self.assertEqual([h["machine_id"] for h in hits], ["edge-1", "edge-1", "edge-2", "edge-2"])
        other = self.cli_json("--root", str(self.root), "session", "sess-B")
        self.assertEqual([h["entry_id"] for h in other], ["b1", "b2"])
        self.assertEqual([h.entry_id for h in get_session("sess-none", repo_root=self.root)], [])

    def test_list_sessions_by_date_and_source(self) -> None:
        items = self.cli_json("--root", str(self.root), "sessions", "--date", "2026-12-24")
        self.assertEqual([i["session"] for i in items], ["sess-A", "sess-B"])
        self.assertEqual(items[0]["entries"], 2)
        by_source = list_sessions(source="agent-b", repo_root=self.root)
        self.assertEqual([i["session"] for i in by_source], ["sess-B"])
        all_a = list_sessions(source="agent-a", repo_root=self.root)
        self.assertEqual(all_a[0]["first"], "2026-12-24 23:50")
        self.assertEqual(all_a[0]["last"], "2026-12-25 00:07")
        self.assertEqual(all_a[0]["machines"], ["edge-1", "edge-2"])

    def test_entries_without_session_stay_compatible(self) -> None:
        hits = self.cli_json("--root", str(self.root), "date", "2026-12-25")
        c1 = next(h for h in hits if h["entry_id"] == "c1")
        self.assertIsNone(c1["session"])
        self.assertTrue(validate_memory_dir(self.memory).ok)

    def test_dialogue_adapter_passes_session_and_machine(self) -> None:
        src = self.base / "d.jsonl"
        src.write_text(json.dumps({"id": "x1", "timestamp": "2026-12-26T10:00:00", "source": "agent-a",
                                   "role": "user", "content": "adapter session", "session_id": "sess-X",
                                   "machine_id": "edge-9"}) + "\n", encoding="utf-8")
        proc = run_cli(["lever_secondbrain.capture.adapters.dialogue", str(src), "--root", str(self.root)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hits = self.cli_json("--root", str(self.root), "session", "sess-X")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["machine_id"], "edge-9")


class SyncTests(TempRepoCase):
    def test_outbox_to_incoming_to_hub_idempotent(self) -> None:
        outbox = self.base / "outbox"
        packets = [
            make_packet(machine_id="edge-1", content="edge one message", timestamp="2026-12-25T09:00:00",
                        source="agent-a", role="user", session="sess-E", entry_id="e-1"),
            make_packet(machine_id="edge-2", content="edge two message", timestamp="2026-12-25T09:01:00",
                        source="agent-a", role="assistant", session="sess-E", entry_id="e-2"),
        ]
        paths = [emit_outbox(p, outbox) for p in packets]
        self.assertEqual(paths[0], outbox / "edge-1" / "2026-12-25.jsonl")

        incoming = self.base / "incoming"
        for p in paths:
            dest = incoming / p.parent.name
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest / p.name)

        dry = ingest_incoming(incoming, repo_root=self.root, dry_run=True)
        self.assertEqual(dry["would_write"], 2)
        self.assertEqual(list(self.memory.rglob("*.md")), [])
        self.assertEqual(len(list(incoming.glob("*/*.jsonl"))), 2)

        report = ingest_incoming(incoming, repo_root=self.root)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["written"], 2)
        self.assertEqual(report["files_processed"], 2)
        self.assertEqual(report["validation_passed"], 1)
        self.assertEqual(list(incoming.glob("edge-*/*.jsonl")), [])
        self.assertEqual(len(list((incoming / "_processed").glob("*/*.jsonl"))), 2)

        # Re-delivery of the same packets: duplicates only, no second copy.
        for p in paths:
            shutil.copy2(p, incoming / p.parent.name / p.name)
        rerun = ingest_incoming(incoming, repo_root=self.root)
        self.assertEqual(rerun["written"], 0)
        self.assertEqual(rerun["duplicates"], 2)
        text = (self.memory / "dialogue" / "2026-12-25__agent-a.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("id:e-1"), 1)
        self.assertTrue(validate_memory_dir(self.memory).ok)
        session = get_session("sess-E", repo_root=self.root)
        self.assertEqual([h.machine_id for h in session], ["edge-1", "edge-2"])

    def test_failed_packet_is_kept_not_lost(self) -> None:
        incoming = self.base / "incoming" / "edge-3"
        incoming.mkdir(parents=True)
        (incoming / "bad.jsonl").write_text(
            json.dumps({"id": "ok-1", "timestamp": "2026-12-25T10:00:00", "content": "good"}) + "\n"
            + json.dumps({"id": "bad-1", "timestamp": "2026-12-25T10:01:00", "content": ""}) + "\n",
            encoding="utf-8",
        )
        report = ingest_incoming(self.base / "incoming", repo_root=self.root)
        self.assertFalse(report["ok"])
        self.assertEqual(report["written"], 1)
        self.assertEqual(report["files_failed"], 1)
        self.assertTrue((self.base / "incoming" / "_failed" / "edge-3" / "bad.jsonl").is_file())

    def test_emit_cli(self) -> None:
        outbox = self.base / "cli-outbox"
        proc = run_cli(["lever_secondbrain.capture.sync", "--root", str(self.root), "emit", "--machine", "edge-cli",
                        "--session", "sess-C", "--outbox-dir", str(outbox), "cli", "queued", "note"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        files = list((outbox / "edge-cli").glob("*.jsonl"))
        self.assertEqual(len(files), 1)
        rec = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(rec["session"], "sess-C")
        self.assertEqual(rec["content"], "cli queued note")


class RemoteReadTests(SessionContinuityTests.__bases__[0]):
    def setUp(self) -> None:
        super().setUp()
        write(self.root, dt.datetime(2026, 12, 24, 23, 50), "agent-a", "user", "A1 remote", "a1", "sess-A", "edge-1")
        write(self.root, dt.datetime(2026, 12, 25, 0, 5), "agent-a", "assistant", "A2 remote next day", "a2", "sess-A")
        write(self.root, dt.datetime(2026, 12, 25, 0, 6), "agent-b", "user", "B other", "b1", "sess-B")
        self.server = build_server("127.0.0.1", 0, TOKEN, self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _status(self, path: str, token: str | None) -> int:
        from urllib.parse import quote
        req = urllib.request.Request(self.base_url + quote(path, safe="/?=&"))
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_auth_required(self) -> None:
        self.assertEqual(self._status("/health", None), 200)
        self.assertEqual(self._status("/v1/query?date=2026-12-25", None), 401)
        self.assertEqual(self._status("/v1/query?date=2026-12-25", "wrong"), 401)
        self.assertEqual(self._status("/v1/query?date=2026-12-25", TOKEN), 200)
        self.assertEqual(self._status("/v1/session/sess-A", TOKEN), 200)
        self.assertEqual(self._status("/v1/entry?path=dialogue/2026-12-25__agent-a.md&id=a2", TOKEN), 200)
        self.assertEqual(self._status("/v1/entry?path=dialogue/2026-12-25__agent-a.md&id=nope", TOKEN), 404)

    def test_non_loopback_without_token_refused(self) -> None:
        with self.assertRaises(ValueError):
            build_server("0.0.0.0", 0, None, self.root)

    def test_write_methods_rejected(self) -> None:
        req = urllib.request.Request(self.base_url + "/v1/query", data=b"{}", method="POST")
        req.add_header("Authorization", f"Bearer {TOKEN}")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 405)

    def test_remote_cli_matches_local(self) -> None:
        remote = ["--root", str(self.root), "--remote", self.base_url, "--token", TOKEN]
        for cmd in (["session", "sess-A"], ["date", "2026-12-25"], ["search", "remote"],
                    ["sessions"], ["get", "dialogue/2026-12-25__agent-a.md#a2"]):
            local = self.cli_json("--root", str(self.root), *cmd)
            over_net = self.cli_json(*remote, *cmd)
            self.assertEqual(local, over_net, cmd)
        session = self.cli_json(*remote, "session", "sess-A")
        self.assertEqual([h["entry_id"] for h in session], ["a1", "a2"])
        audit_file = self.root / ".runtime" / "logs" / "recall_audit.jsonl"
        self.assertTrue(audit_file.is_file())
        self.assertIn('"mode":"remote"', audit_file.read_text(encoding="utf-8"))

    def test_remote_cli_wrong_token(self) -> None:
        proc = run_cli([
            "lever_secondbrain.query.cli",
            "--root",
            str(self.root),
            "--remote",
            self.base_url,
            "--token",
            "wrong",
            "session",
            "sess-A",
        ])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("REMOTE_ERROR 401", proc.stderr)
        audit_file = self.root / ".runtime" / "logs" / "recall_audit.jsonl"
        self.assertTrue(audit_file.is_file())
        self.assertIn('"fallback":"http_401"', audit_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
