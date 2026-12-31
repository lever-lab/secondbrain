#!/usr/bin/env python3
"""Tests for connection config, optional remote ingest, offline fallback and flush.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lever_secondbrain.query.server import build_server
from lever_secondbrain.runtime.config import load_config

REPO = Path(__file__).resolve().parents[2]
READ = "synthetic-read-token"
INGEST = "synthetic-ingest-token"
SID = "0193bbbb-1111-7222-8333-444455556666"


def run_cli(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    full_env = {k: v for k, v in os.environ.items() if not k.startswith("SECONDBRAIN_")}
    full_env.update(env or {})
    return subprocess.run([sys.executable, "-m", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          check=False, env=full_env)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def post(url: str, body: dict, token: str | None) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


class RemoteCase(unittest.TestCase):
    enable_ingest = True

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.edge = self.base / "edge"
        (self.edge / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.edge / "lever_secondbrain" / "paths.toml")
        self.server = build_server("127.0.0.1", 0, READ, self.root, enable_ingest=self.enable_ingest,
                                   ingest_token=INGEST if self.enable_ingest else None)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        d = self.base / "codex"
        d.mkdir()
        rows = [
            {"timestamp": "2026-12-24T15:50:00Z", "type": "session_meta", "payload": {"id": SID}},
            {"timestamp": "2026-12-24T15:50:01Z", "type": "response_item",
             "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "remote Q1"}]}},
            {"timestamp": "2026-12-24T15:50:05Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "remote A1"}]}},
        ]
        (d / f"rollout-2026-12-24T23-50-00-{SID}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.codex = d

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()


class ReadOnlyDefaultTests(RemoteCase):
    enable_ingest = False

    def test_default_server_rejects_ingest(self) -> None:
        status, body = post(self.url + "/v1/ingest", {"machine_id": "edge-1", "records": []}, INGEST)
        self.assertEqual(status, 405)
        self.assertEqual(body["error"], "read_only")


class IngestServerTests(RemoteCase):
    def test_ingest_auth_write_and_dedup(self) -> None:
        records = [{"id": "r-1", "timestamp": "2026-12-25T09:00:00", "source": "agent-x", "role": "user",
                    "content": "ingest hello", "session": "sess-R"}]
        body = {"machine_id": "edge-1", "records": records}
        self.assertEqual(post(self.url + "/v1/ingest", body, None)[0], 401)
        self.assertEqual(post(self.url + "/v1/ingest", body, "wrong")[0], 401)
        self.assertEqual(post(self.url + "/v1/ingest", body, READ)[0], 401)
        status, res = post(self.url + "/v1/ingest", body, INGEST)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["written"], 1)
        status, res = post(self.url + "/v1/ingest", body, INGEST)
        self.assertEqual(res["written"], 0)
        self.assertEqual(res["duplicates"], 1)
        target = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-25__agent-x.md"
        text = target.read_text(encoding="utf-8")
        self.assertIn("session: sess-R", text)
        self.assertIn("machine: edge-1", text)
        self.assertEqual(post(self.url + "/v1/ingest", {"records": []}, INGEST)[0], 400)

    def test_enable_ingest_requires_distinct_token(self) -> None:
        with self.assertRaises(ValueError):
            build_server("127.0.0.1", 0, READ, self.root, enable_ingest=True, ingest_token=None)
        with self.assertRaises(ValueError):
            build_server("127.0.0.1", 0, READ, self.root, enable_ingest=True, ingest_token=READ)

    def test_remote_sink_end_to_end_and_remote_session_query(self) -> None:
        proc = run_cli(["lever_secondbrain.capture.cli", "--root", str(self.edge), "run", "codex", "--src", str(self.codex),
                        "--sink", "remote", "--remote", self.url, "--ingest-token", INGEST,
                        "--machine", "edge-1", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        report = json.loads(proc.stdout)
        self.assertTrue(report["remote_ok"])
        self.assertFalse(report["fallback_to_outbox"])
        self.assertEqual(report["written"], 2)
        q = run_cli([
            "lever_secondbrain.query.cli",
            "--root",
            str(self.edge),
            "--remote",
            self.url,
            "--token",
            READ,
            "session",
            SID,
        ])
        self.assertEqual(q.returncode, 0, q.stderr)
        edge_audit = self.edge / ".runtime" / "logs" / "recall_audit.jsonl"
        self.assertTrue(edge_audit.is_file())
        self.assertIn('"mode":"remote"', edge_audit.read_text(encoding="utf-8"))
        hits = json.loads(q.stdout)
        self.assertEqual([h["role"] for h in hits], ["user", "assistant"])
        self.assertTrue(all(h["machine_id"] == "edge-1" for h in hits))

    def test_offline_fallback_then_flush(self) -> None:
        dead = f"http://127.0.0.1:{free_port()}"
        proc = run_cli(["lever_secondbrain.capture.cli", "--root", str(self.edge), "run", "codex", "--src", str(self.codex),
                        "--sink", "remote", "--remote", dead, "--ingest-token", INGEST,
                        "--machine", "edge-2", "--json"])
        report = json.loads(proc.stdout)
        self.assertTrue(report["fallback_to_outbox"], report)
        self.assertEqual(report["queued"], 2)
        outbox = self.edge / ".runtime" / "outbox"
        self.assertEqual(len(list((outbox / "edge-2").glob("*.jsonl"))), 1)

        dry = run_cli(["lever_secondbrain.capture.sync", "--root", str(self.edge), "flush", "--remote", self.url,
                       "--ingest-token", INGEST, "--dry-run"])
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(len(list((outbox / "edge-2").glob("*.jsonl"))), 1)

        flush = run_cli(["lever_secondbrain.capture.sync", "--root", str(self.edge), "flush", "--remote", self.url,
                         "--ingest-token", INGEST])
        self.assertEqual(flush.returncode, 0, flush.stderr + flush.stdout)
        self.assertIn("flushed_files=1", flush.stdout)
        self.assertIn("written=2", flush.stdout)
        self.assertEqual(list((outbox / "edge-2").glob("*.jsonl")), [])
        self.assertEqual(len(list((outbox / "_flushed" / "edge-2").glob("*.jsonl"))), 1)
        q = run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "session", SID])
        hits = json.loads(q.stdout)
        self.assertEqual(len(hits), 2)
        self.assertTrue(all(h["machine_id"] == "edge-2" for h in hits))

    def test_flush_failure_keeps_files(self) -> None:
        dead = f"http://127.0.0.1:{free_port()}"
        run_cli(["lever_secondbrain.capture.cli", "--root", str(self.edge), "run", "codex", "--src", str(self.codex),
                 "--sink", "remote", "--remote", dead, "--machine", "edge-3"])
        flush = run_cli(["lever_secondbrain.capture.sync", "--root", str(self.edge), "flush", "--remote", dead])
        self.assertEqual(flush.returncode, 1)
        self.assertEqual(len(list((self.edge / ".runtime" / "outbox" / "edge-3").glob("*.jsonl"))), 1)


class ConfigPriorityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".runtime").mkdir()
        (self.root / ".runtime" / "hub.toml").write_text(
            '[hub]\nhub_url = "http://file"\nread_token = "file-read"\ningest_token = "file-ingest"\n'
            'machine_id = "file-machine"\n', encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_priority_file_env_cli(self) -> None:
        self.assertEqual(load_config(repo_root=self.root, environ={})["hub_url"], "http://file")
        env = {"SECONDBRAIN_HUB_URL": "http://env", "SECONDBRAIN_MACHINE_ID": "env-machine"}
        cfg = load_config(repo_root=self.root, environ=env)
        self.assertEqual(cfg["hub_url"], "http://env")
        self.assertEqual(cfg["machine_id"], "env-machine")
        self.assertEqual(cfg["read_token"], "file-read")
        cfg = load_config({"hub_url": "http://cli"}, repo_root=self.root, environ=env)
        self.assertEqual(cfg["hub_url"], "http://cli")
        self.assertEqual(cfg["ingest_token"], "file-ingest")
        empty = load_config(repo_root=self.root / "none", environ={})
        self.assertIsNone(empty["hub_url"])


if __name__ == "__main__":
    unittest.main()
