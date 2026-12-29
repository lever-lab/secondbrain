#!/usr/bin/env python3
"""Tests for the unified capture CLI and the dialogue platform adapters.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.sync import ingest_incoming
from lever_secondbrain.capture.validator import validate_memory_dir

REPO = Path(__file__).resolve().parents[2]
PLATFORMS = ("agy", "codex", "dsh", "workbuddy", "qwen", "grok", "gemini")


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def fixtures(base: Path) -> dict[str, tuple[Path, str, list[str]]]:
    """Return adapter -> (src dir, session id, expected verbatim contents in order)."""
    out: dict[str, tuple[Path, str, list[str]]] = {}

    sid = "33333333-1111-4222-8333-444455556666"
    d = base / "agy" / sid / ".system_generated" / "logs"
    d.mkdir(parents=True)
    (d / "transcript_full.jsonl").write_text(jsonl([
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
         "created_at": "2026-12-24T15:50:01Z",
         "content": "<USER_REQUEST>\nagy Q1\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-24T23:50:01+08:00.\n</ADDITIONAL_METADATA>"},
        {"step_index": 1, "source": "MODEL", "type": "GENERIC", "status": "DONE",
         "created_at": "2026-12-24T15:50:03Z", "content": "tool noise"},
        {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
         "created_at": "2026-12-24T15:50:05Z", "content": "agy A1"},
        {"step_index": 3, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
         "created_at": "2026-12-25T16:10:01Z",
         "content": "<USER_REQUEST>\nagy Q2 next day\n</USER_REQUEST>"},
    ]), encoding="utf-8")
    out["agy"] = (base / "agy", sid, ["agy Q1", "agy A1", "agy Q2 next day"])

    d = base / "codex" / "sessions" / "2026" / "12"
    d.mkdir(parents=True)
    sid = "0193aaaa-1111-7222-8333-444455556666"
    (d / f"rollout-2026-12-24T23-50-00-{sid}.jsonl").write_text(jsonl([
        {"timestamp": "2026-12-24T15:50:00Z", "type": "session_meta", "payload": {"id": sid}},
        {"timestamp": "2026-12-24T15:50:01Z", "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "codex Q1"}]}},
        {"timestamp": "2026-12-24T15:50:05Z", "type": "response_item",
         "payload": {"type": "reasoning", "summary": []}},
        {"timestamp": "2026-12-24T15:50:09Z", "type": "response_item",
         "payload": {"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": "codex A1\n```py\nprint(1)\n```"}]}},
    ]) + "{broken json\n", encoding="utf-8")
    (d / f"rollout-2026-12-25T16-10-00-{sid}.jsonl").write_text(jsonl([
        {"timestamp": "2026-12-25T16:10:00Z", "type": "session_meta", "payload": {"id": sid}},
        {"timestamp": "2026-12-25T16:10:01Z", "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "codex Q2 next day"}]}},
    ]), encoding="utf-8")
    out["codex"] = (base / "codex", sid, ["codex Q1", "codex A1\n```py\nprint(1)\n```", "codex Q2 next day"])

    d = base / "dsh" / "project" / "sess-dsh-1"
    d.mkdir(parents=True)
    (d / "session.jsonl").write_text(jsonl([
        {"type": "session", "version": 4, "id": "sess-dsh-1", "createdAt": 1798127400000,
         "delegationDepth": 0, "isSeeded": False},
        {"type": "turn/start", "seq": 1, "time": 1798127400000, "data": {"turn": 1}},
        {"type": "user/message", "seq": 2, "time": 1798127401000,
         "data": {"id": "m1", "role": "user", "content": [{"type": "text", "text": "dsh Q1"}], "source": {"kind": "user"}}},
        {"type": "assistant/message", "seq": 3, "time": 1798127405000,
         "data": {"message": {"id": "m2", "role": "assistant", "content": [{"type": "text", "text": "dsh A1"}]}}},
        {"type": "user/message", "seq": 4, "time": 1798213801000,
         "data": {"id": "m3", "role": "user", "content": [{"type": "text", "text": "dsh Q2 next day"}], "source": {"kind": "user"}}},
    ]), encoding="utf-8")
    out["dsh"] = (base / "dsh", "sess-dsh-1", ["dsh Q1", "dsh A1", "dsh Q2 next day"])

    d = base / "workbuddy" / "projects" / "slug"
    d.mkdir(parents=True)
    sid = "11111111-2222-3333-4444-555555555555"
    (d / f"{sid}.jsonl").write_text(jsonl([
        {"type": "message", "id": "a0000000-0000-0000-0000-000000000001", "sessionId": sid,
         "timestamp": 1798127401000, "role": "user", "content": "wb Q1"},
        {"type": "function_call", "id": "fc1"},
        {"type": "message", "id": "a0000000-0000-0000-0000-000000000002", "sessionId": sid,
         "timestamp": 1798127405000, "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": "wb A1"}]},
        {"type": "message", "id": "a0000000-0000-0000-0000-000000000003", "sessionId": sid,
         "timestamp": 1798213801000, "role": "user", "content": [{"type": "input_text", "text": "wb Q2 next day"}]},
    ]), encoding="utf-8")
    out["workbuddy"] = (base / "workbuddy", sid, ["wb Q1", "wb A1", "wb Q2 next day"])

    d = base / "qwen" / "chats"
    d.mkdir(parents=True)
    sid = "qwen-sess-1"
    (d / f"{sid}.jsonl").write_text(jsonl([
        {"sessionId": sid, "uuid": "u0", "parentUuid": None, "timestamp": "2026-12-24T15:50:00.000Z",
         "type": "system", "subtype": "session_source"},
        {"sessionId": sid, "uuid": "u1", "parentUuid": None, "timestamp": "2026-12-24T15:50:01.000Z",
         "type": "user", "message": {"role": "user", "parts": [{"text": "qwen Q1"}]}},
        {"sessionId": sid, "uuid": "u2", "parentUuid": "u1", "timestamp": "2026-12-24T15:50:05.000Z",
         "type": "assistant", "message": {"role": "model", "parts": [{"text": "qwen A1"}]}},
        {"sessionId": sid, "uuid": "u3", "parentUuid": "u2", "timestamp": "2026-12-25T16:10:01.000Z",
         "type": "user", "message": {"role": "user", "parts": [{"text": "qwen Q2 next day"}]}},
    ]), encoding="utf-8")
    out["qwen"] = (base / "qwen", sid, ["qwen Q1", "qwen A1", "qwen Q2 next day"])

    d = base / "grok"
    d.mkdir(parents=True)
    (d / "archive.json").write_text(json.dumps({
        "session_id": "grok-sess-1", "session_title": "synthetic",
        "turns": [
            {"timestamp": "2026-12-24T23:50:01+08:00", "speaker": "本人", "turn_id": "t1", "text": "grok Q1"},
            {"timestamp": "2026-12-24T23:50:05+08:00", "speaker": "Assistant", "turn_id": "t2", "text": "grok A1"},
            {"timestamp": "2026-12-26T00:10:01+08:00", "speaker": "本人", "turn_id": "t3", "text": "grok Q2 next day"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    out["grok"] = (d, "grok-sess-1", ["grok Q1", "grok A1", "grok Q2 next day"])

    d = base / "gemini" / "chats"
    d.mkdir(parents=True)
    (d / "session-2026-12-24T23-50-abcd1234.json").write_text(json.dumps({
        "sessionId": "gemini-sess-1",
        "messages": [
            {"id": "g1", "timestamp": "2026-12-24T15:50:01.000Z", "type": "user", "content": [{"text": "gemini Q1"}]},
            {"id": "g2", "timestamp": "2026-12-24T15:50:05.000Z", "type": "gemini", "content": "gemini A1"},
            {"id": "g3", "timestamp": "2026-12-24T15:50:06.000Z", "type": "info", "content": "ignored"},
            {"id": "g4", "timestamp": "2026-12-25T16:10:01.000Z", "type": "user", "content": "gemini Q2 next day"},
        ],
    }), encoding="utf-8")
    out["gemini"] = (base / "gemini", "gemini-sess-1", ["gemini Q1", "gemini A1", "gemini Q2 next day"])
    return out


def strip_meta(content: str) -> str:
    first, _, rest = content.partition("\n")
    return rest if first.startswith("<!-- ") and first.endswith(" -->") else content


class PlatformAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.fx = fixtures(self.base / "fixtures")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_capture(self, adapter: str, *extra: str) -> dict:
        proc = run_cli(["lever_secondbrain.capture.cli", "--root", str(self.root), "run", adapter,
                        "--src", str(self.fx[adapter][0]), "--json", *extra])
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        return json.loads(proc.stdout)

    def session(self, sid: str) -> list[dict]:
        proc = run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), "session", sid])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_list_shows_all_adapters(self) -> None:
        proc = run_cli(["lever_secondbrain.capture.cli", "list", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        names = [a["name"] for a in json.loads(proc.stdout)]
        for name in PLATFORMS + ("dialogue",):
            self.assertIn(name, names)

    def test_each_platform_local_idempotent_validated_session(self) -> None:
        for adapter in PLATFORMS:
            with self.subTest(adapter=adapter):
                _, sid, expected = self.fx[adapter]
                first = self.run_capture(adapter)
                self.assertEqual(first["parsed"], len(expected), first)
                self.assertEqual(first["written"], len(expected), first)
                if adapter == "codex":
                    self.assertEqual(len(first["errors"]), 1)  # malformed line reported, batch continues
                else:
                    self.assertEqual(first["errors"], [])
                rerun = self.run_capture(adapter, "--no-cursor")
                self.assertEqual(rerun["written"], 0)
                self.assertEqual(rerun["duplicates"], len(expected))
                report = validate_memory_dir(self.root / "vault" / "01-memory")
                self.assertTrue(report.ok, report.errors)
                hits = self.session(sid)
                self.assertEqual([strip_meta(h["content"]) for h in hits], expected)
                self.assertEqual([h["role"] for h in hits], ["user", "assistant", "user"])
                self.assertEqual(len({h["date"] for h in hits}), 2)

    def test_dry_run_writes_nothing(self) -> None:
        report = self.run_capture("qwen", "--dry-run")
        self.assertEqual(report["parsed"], 3)
        self.assertEqual(report["written"], 0)
        self.assertEqual(list((self.root / "vault").rglob("*.md")), [])

    def test_outbox_to_hub_ingest_preserves_session_and_machine(self) -> None:
        outbox = self.base / "outbox"
        report = self.run_capture("codex", "--sink", "outbox", "--machine", "edge-1", "--outbox-dir", str(outbox))
        self.assertEqual(report["queued"], 3, report)
        incoming = self.base / "incoming"
        shutil.copytree(outbox, incoming)
        hub = ingest_incoming(incoming, repo_root=self.root)
        self.assertTrue(hub["ok"], hub["errors"])
        self.assertEqual(hub["written"], 3)
        shutil.copytree(outbox, incoming, dirs_exist_ok=True)
        again = ingest_incoming(incoming, repo_root=self.root)
        self.assertEqual(again["written"], 0)
        self.assertEqual(again["duplicates"], 3)
        _, sid, expected = self.fx["codex"]
        hits = self.session(sid)
        self.assertEqual([strip_meta(h["content"]) for h in hits], expected)
        self.assertTrue(all(h["machine_id"] == "edge-1" for h in hits))

    def test_generic_dialogue_adapter(self) -> None:
        src = self.base / "generic.jsonl"
        src.write_text(jsonl([
            {"id": "d1", "timestamp": "2026-12-24T10:00:00", "role": "user", "content": "generic Q", "session_id": "gen-1"},
            {"id": "d2", "timestamp": "2026-12-24T10:00:05", "role": "assistant", "content": "generic A", "session_id": "gen-1"},
        ]), encoding="utf-8")
        proc = run_cli(["lever_secondbrain.capture.cli", "--root", str(self.root), "run", "dialogue", "--src", str(src), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["written"], 2)
        self.assertEqual(len(self.session("gen-1")), 2)

    def test_unknown_adapter_and_missing_machine(self) -> None:
        proc = run_cli(["lever_secondbrain.capture.cli", "run", "nope", "--src", str(self.base)])
        self.assertEqual(proc.returncode, 2)
        proc = run_cli(["lever_secondbrain.capture.cli", "--root", str(self.root), "run", "codex",
                        "--src", str(self.fx["codex"][0]), "--sink", "outbox"])
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
