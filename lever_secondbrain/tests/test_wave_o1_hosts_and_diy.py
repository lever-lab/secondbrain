#!/usr/bin/env python3
"""Unit and CLI integration tests for Wave O1 (Tier-1 hosts, 3-tier DIY kit & principles slimming).

All fixtures are synthetic, pure ASCII (CJK tested via unicode escapes), and fully anonymized.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import discover as capture_discover
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture.adapters.platforms import dsh as dsh_mod
from lever_secondbrain.capture.adapters.platforms.claude_code import ClaudeCodeAdapter
from lever_secondbrain.capture.adapters.platforms.qwen import QwenAdapter
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import load_stream_configs
from lever_secondbrain.query import reader
from lever_secondbrain.runtime.toml_compat import load_toml_file
from lever_secondbrain.state import fts as fts_mod
from lever_secondbrain.tests import check_boundaries as CB

REPO = Path(__file__).resolve().parents[2]


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _run_cli(args: list[str], *, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        input=stdin_text,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )


def _make_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class ClaudeCodeAndQwenAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_claude_code_parsing_noise_filtering_and_incremental_offset(self) -> None:
        adapter = capture_registry.get_adapter("claude_code")
        self.assertIsInstance(adapter, ClaudeCodeAdapter)
        self.assertEqual(adapter.source_kind, "stream")
        self.assertEqual(adapter.default_source, "claude-code")

        sess_dir = self.base / "claude" / "projects" / "demo-slug"
        sess_dir.mkdir(parents=True)
        sess_file = sess_dir / "cc-sess-1.jsonl"
        initial_rows = [
            {"type": "summary", "summary": "Conversation summary", "sessionId": "cc-sess-1"},
            {
                "type": "user",
                "uuid": "u-side",
                "sessionId": "cc-sess-1",
                "isSidechain": True,
                "timestamp": "2026-12-28T09:00:00Z",
                "message": {"role": "user", "content": "Subagent sidechain prompt"},
            },
            {
                "type": "user",
                "uuid": "u-meta",
                "sessionId": "cc-sess-1",
                "isMeta": True,
                "timestamp": "2026-12-28T09:00:01Z",
                "message": {"role": "user", "content": "Caveat meta message"},
            },
            {
                "type": "user",
                "uuid": "u-cmd",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:00:02Z",
                "message": {
                    "role": "user",
                    "content": "<command-name>/clear</command-name>\n<command-message>clear</command-message>",
                },
            },
            {
                "type": "user",
                "uuid": "u-stdout",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:00:03Z",
                "message": {"role": "user", "content": "<local-command-stdout>Cleared</local-command-stdout>"},
            },
            {
                "type": "user",
                "uuid": "u-tool-only",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:00:04Z",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
                },
            },
            {
                "type": "user",
                "uuid": "u-human-1",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:01:00Z",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "<system-reminder>Today is Monday.</system-reminder>"},
                        {"type": "text", "text": "Why does <command-name> appear in Claude Code logs?"},
                    ],
                },
            },
            {
                "type": "assistant",
                "uuid": "a-1",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:01:05Z",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "Internal chain of thought"},
                        {"type": "tool_use", "id": "tu-1", "name": "Read", "input": {}},
                        {"type": "text", "text": "Slash commands emit XML command envelopes."},
                    ],
                },
            },
        ]
        sess_file.write_text(_jsonl(initial_rows), encoding="utf-8")

        rep1 = capture_cli.run_adapter("claude_code", sess_dir, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep1["ok"], rep1["errors"])
        self.assertEqual(rep1["written"], 2)
        self.assertGreaterEqual(rep1["filtered_noise"], 4)

        # Append one more turn and verify incremental byte-offset parsing
        more_rows = [
            {
                "type": "user",
                "uuid": "u-human-2",
                "sessionId": "cc-sess-1",
                "timestamp": "2026-12-28T09:05:00Z",
                "message": {"role": "user", "content": "Second incremental question"},
            }
        ]
        with sess_file.open("a", encoding="utf-8") as fh:
            fh.write(_jsonl(more_rows))

        rep2 = capture_cli.run_adapter("claude_code", sess_dir, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep2["ok"], rep2["errors"])
        self.assertEqual(rep2["parsed"], 1)
        self.assertEqual(rep2["written"], 1)
        self.assertEqual(rep2["duplicates"], 0)

        hits = reader.get_session("cc-sess-1", repo_root=self.root)
        self.assertEqual(len(hits), 3)
        self.assertEqual(
            [h.content for h in hits],
            [
                "Why does <command-name> appear in Claude Code logs?",
                "Slash commands emit XML command envelopes.",
                "Second incremental question",
            ],
        )

    def test_qwen_noise_filtering_and_incremental_offset(self) -> None:
        adapter = capture_registry.get_adapter("qwen")
        self.assertIsInstance(adapter, QwenAdapter)

        qdir = self.base / "qwen" / "projects" / "demo"
        qdir.mkdir(parents=True)
        (qdir / "ignore.ledger.jsonl").write_text('{"type": "user"}\n', encoding="utf-8")
        qfile = qdir / "qwen-s1.jsonl"
        qfile.write_text(
            _jsonl([
                {
                    "sessionId": "qwen-s1",
                    "uuid": "q-noise-1",
                    "timestamp": "2026-12-28T10:00:00Z",
                    "type": "user",
                    "message": {
                        "role": "user",
                        "parts": [{"text": "<system-reminder>\nAutomated reminder\n</system-reminder>"}],
                    },
                },
                {
                    "sessionId": "qwen-s1",
                    "uuid": "q-noise-2",
                    "timestamp": "2026-12-28T10:00:01Z",
                    "type": "user",
                    "message": {
                        "role": "user",
                        "parts": [{"text": "# AGENTS.md instructions for /workspace\nRule 1"}],
                    },
                },
                {
                    "sessionId": "qwen-s1",
                    "uuid": "q-human-1",
                    "timestamp": "2026-12-28T10:00:10Z",
                    "type": "user",
                    "message": {
                        "role": "user",
                        "parts": [{"text": "Let us check how <system-reminder> is filtered in Qwen."}],
                    },
                },
                {
                    "sessionId": "qwen-s1",
                    "uuid": "q-asst-1",
                    "timestamp": "2026-12-28T10:00:15Z",
                    "type": "assistant",
                    "message": {
                        "role": "model",
                        "parts": [
                            {"thought": True, "text": "Hidden reasoning"},
                            {"text": "Only pure injected envelopes are filtered."},
                        ],
                    },
                },
            ]),
            encoding="utf-8",
        )

        rep1 = capture_cli.run_adapter("qwen", qdir, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep1["ok"], rep1["errors"])
        self.assertEqual(rep1["written"], 2)
        self.assertEqual(rep1["filtered_noise"], 2)

        with qfile.open("a", encoding="utf-8") as fh:
            fh.write(
                _jsonl([
                    {
                        "sessionId": "qwen-s1",
                        "uuid": "q-human-2",
                        "timestamp": "2026-12-28T10:05:00Z",
                        "type": "user",
                        "message": {"role": "user", "parts": [{"text": "Qwen incremental turn 2"}]},
                    }
                ])
            )

        rep2 = capture_cli.run_adapter("qwen", qdir, repo_root=self.root, use_cursor=True)
        self.assertTrue(rep2["ok"], rep2["errors"])
        self.assertEqual(rep2["parsed"], 1)
        self.assertEqual(rep2["written"], 1)

        hits = reader.get_session("qwen-s1", repo_root=self.root)
        self.assertEqual(
            [h.content for h in hits],
            [
                "Let us check how <system-reminder> is filtered in Qwen.",
                "Only pure injected envelopes are filtered.",
                "Qwen incremental turn 2",
            ],
        )


class DshZstdFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.sample_text = _jsonl([
            {"type": "session", "id": "dsh-zstd-1", "createdAt": 1798127400000},
            {
                "type": "user/message",
                "seq": 1,
                "time": 1798127401000,
                "data": {"id": "m1", "role": "user", "content": [{"type": "text", "text": "Hello from zstd"}], "source": {"kind": "user"}},
            },
        ])
        self.zstd_file = self.base / "session.jsonl.zstd"
        self.zstd_file.write_bytes(b"FAKE_ZSTD_PAYLOAD")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tier1_stdlib_compression_zstd_fallback(self) -> None:
        fake_mod = types.SimpleNamespace(decompress=lambda _b: self.sample_text.encode("utf-8"))
        real_import = importlib.import_module

        def fake_import(name: str, *a, **kw):
            if name == "compression.zstd":
                return fake_mod
            return real_import(name, *a, **kw)

        with mock.patch.object(dsh_mod.importlib, "import_module", side_effect=fake_import):
            parsed = dsh_mod.DshAdapter().parse_path(self.zstd_file)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual(parsed.entries[0].content, "Hello from zstd")

    def test_tier2_optional_zstandard_module_with_stream_reader(self) -> None:
        sample_bytes = self.sample_text.encode("utf-8")

        class FakeReader:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return sample_bytes

        class FakeDecompressor:
            def decompress(self, _raw):
                raise RuntimeError("unknown content size")

            def stream_reader(self, _bio):
                return FakeReader()

        fake_zstandard = types.SimpleNamespace(ZstdDecompressor=FakeDecompressor)

        def fake_import(name: str, *a, **kw):
            if name == "compression.zstd":
                raise ModuleNotFoundError("no compression.zstd")
            if name == "zstandard":
                return fake_zstandard
            raise ModuleNotFoundError(name)

        with mock.patch.object(dsh_mod.importlib, "import_module", side_effect=fake_import):
            parsed = dsh_mod.DshAdapter().parse_path(self.zstd_file)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual(parsed.entries[0].content, "Hello from zstd")

    def test_tier3_common_path_binary_fallback(self) -> None:
        payload_file = self.base / "payload.jsonl"
        payload_file.write_text(self.sample_text, encoding="utf-8")
        if os.name == "nt":
            py_helper = self.base / "zstd_fake.py"
            py_helper.write_text(
                f"import sys\nsys.stdout.buffer.write(open({str(payload_file)!r}, 'rb').read())\n",
                encoding="utf-8",
            )
            fake_bin = self.base / "zstd_fake.cmd"
            fake_bin.write_text(f'@"{sys.executable}" "{py_helper}" %*\r\n', encoding="utf-8")
        else:
            fake_bin = self.base / "zstd_fake.sh"
            fake_bin.write_text(f"#!/bin/sh\ncat '{payload_file}'\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)

        def fail_import(name: str, *a, **kw):
            raise ModuleNotFoundError(name)

        with (
            mock.patch.object(dsh_mod.importlib, "import_module", side_effect=fail_import),
            mock.patch.object(dsh_mod.shutil, "which", return_value=None),
            mock.patch.object(dsh_mod, "_common_zstd_candidates", return_value=[fake_bin]),
        ):
            parsed = dsh_mod.DshAdapter().parse_path(self.zstd_file)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual(parsed.entries[0].content, "Hello from zstd")

    def test_tier4_actionable_install_hint_when_all_unavailable(self) -> None:
        def fail_import(name: str, *a, **kw):
            raise ModuleNotFoundError(name)

        with (
            mock.patch.object(dsh_mod.importlib, "import_module", side_effect=fail_import),
            mock.patch.object(dsh_mod.shutil, "which", return_value=None),
            mock.patch.object(dsh_mod, "_common_zstd_candidates", return_value=[]),
            mock.patch.object(dsh_mod.sys, "platform", "win32"),
        ):
            parsed = dsh_mod.DshAdapter().parse_path(self.zstd_file)
        self.assertEqual(len(parsed.entries), 0)
        self.assertEqual(len(parsed.errors), 1)
        self.assertIn("winget", parsed.errors[0])
        self.assertIn("Python 3.14+", parsed.errors[0])


class DiscoverAndTickWithIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_discover_finds_claude_code_and_qwen_and_disambiguates_duplicate_sources(self) -> None:
        fake_home = self.base / "home"
        cc_dir = fake_home / ".claude" / "projects" / "proj-a"
        cc_dir.mkdir(parents=True)
        (cc_dir / "s1.jsonl").write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "u1",
                    "sessionId": "cc-1",
                    "timestamp": "2026-12-28T11:00:00Z",
                    "message": {"role": "user", "content": "Claude Code discovered prompt"},
                }
            ]),
            encoding="utf-8",
        )
        qwen_dir1 = fake_home / ".qwen" / "projects" / "p1"
        qwen_dir1.mkdir(parents=True)
        (qwen_dir1 / "q1.jsonl").write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "qu1",
                    "sessionId": "q-1",
                    "timestamp": "2026-12-28T11:01:00Z",
                    "message": {"role": "user", "parts": [{"text": "Qwen projects prompt"}]},
                }
            ]),
            encoding="utf-8",
        )
        qwen_dir2 = fake_home / ".qwen" / "sessions"
        qwen_dir2.mkdir(parents=True)
        (qwen_dir2 / "q2.jsonl").write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "qu2",
                    "sessionId": "q-2",
                    "timestamp": "2026-12-28T11:02:00Z",
                    "message": {"role": "user", "parts": [{"text": "Qwen sessions prompt"}]},
                }
            ]),
            encoding="utf-8",
        )

        rep = capture_discover.discover_sources(repo_root=self.root, home=fake_home, write_config=True)
        adapters = [d["adapter"] for d in rep["discovered"]]
        self.assertIn("claude_code", adapters)
        self.assertEqual(adapters.count("qwen"), 2)

        cfg_path = Path(rep["config_path"])
        parsed = load_toml_file(cfg_path)
        source_labels = [s["source"] for s in parsed["source"]]
        self.assertEqual(len(source_labels), len(set(source_labels)), source_labels)
        qwen_labels = [s["source"] for s in parsed["source"] if s["adapter"] == "qwen"]
        self.assertEqual(qwen_labels[0], "qwen")
        self.assertNotEqual(qwen_labels[0], qwen_labels[1])

    def test_tick_with_index_runs_fts_on_write_or_missing_db(self) -> None:
        src_dir = self.base / "cc_src"
        src_dir.mkdir(parents=True)
        (src_dir / "s1.jsonl").write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "u-idx-1",
                    "sessionId": "cc-idx",
                    "timestamp": "2026-12-28T12:00:00Z",
                    "message": {"role": "user", "content": "UniqueAlphaToken9876 in tick with index"},
                }
            ]),
            encoding="utf-8",
        )
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "claude_code"\nsrc = {json.dumps(str(src_dir))}\nsink = "local"\nsource = "claude-code"\n',
            encoding="utf-8",
        )

        # 1st tick --with-index: written=1 -> runs FTS5 index
        proc1 = _run_cli(["lever_secondbrain.capture.cli", "tick", "--root", str(self.root), "--with-index", "--json"])
        self.assertEqual(proc1.returncode, 0, proc1.stderr)
        rep1 = json.loads(proc1.stdout)
        self.assertEqual(rep1["written"], 1)
        self.assertTrue(rep1["fts_index"]["ran"])
        self.assertEqual(rep1["fts_index"]["entries_indexed"], 1)
        self.assertTrue(fts_mod.db_path(self.root).is_file())
        hits = fts_mod.search("UniqueAlphaToken9876", repo_root=self.root)["hits"]
        self.assertEqual(len(hits), 1)

        # 2nd tick --with-index: written=0 and DB exists -> skips indexing
        code2, rep2 = capture_cli.run_tick(repo_root=self.root, with_index=True)
        self.assertEqual(code2, 0)
        self.assertEqual(rep2["written"], 0)
        self.assertFalse(rep2["fts_index"]["ran"])
        self.assertEqual(rep2["fts_index"]["reason"], "no_new_writes")

        # Remove DB; 3rd tick --with-index: written=0 but DB absent -> rebuilds DB
        fts_mod.db_path(self.root).unlink()
        code3, rep3 = capture_cli.run_tick(repo_root=self.root, with_index=True)
        self.assertEqual(code3, 0)
        self.assertTrue(rep3["fts_index"]["ran"])
        self.assertTrue(fts_mod.db_path(self.root).is_file())


class ThreeTierDiyAndCheckAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tier1_append_cli_role_inference_idempotency_and_privacy_block(self) -> None:
        shutil.copy2(
            REPO / "templates" / "diy" / "streams.example.toml",
            self.root / "vault" / "01-memory" / "streams.toml",
        )
        # Validate streams.example.toml loads cleanly
        cfgs = load_stream_configs(self.root / "vault" / "01-memory", self.root)
        self.assertEqual(cfgs["health"]["default_role"], "record")

        # Positional text + auto role inference (health -> record)
        p1 = _run_cli([
            "lever_secondbrain.capture.cli", "append", "--root", str(self.root),
            "--stream", "health", "--source", "watch", "--time", "2026-12-28T08:00:00",
            "--id", "h-001", "--origin", "device:watch", "--session", "daily", "--machine", "mac-1",
            "--json", "Steps: 9100",
        ])
        self.assertEqual(p1.returncode, 0, p1.stderr)
        r1 = json.loads(p1.stdout)
        self.assertEqual(r1["status"], "written")
        self.assertEqual(r1["role"], "record")
        self.assertTrue(r1["validated"]["ok"])

        # Rerun same id -> duplicate
        p2 = _run_cli([
            "lever_secondbrain.capture.cli", "append", "--root", str(self.root),
            "--stream", "health", "--source", "watch", "--time", "2026-12-28T08:00:00",
            "--id", "h-001", "--json", "Steps: 9100",
        ])
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(json.loads(p2.stdout)["status"], "duplicate")

        # Dry-run via stdin
        p_dry = _run_cli(
            ["lever_secondbrain.capture.cli", "append", "--root", str(self.root), "--stream", "note", "--dry-run", "--json"],
            stdin_text="Dry run stdin note",
        )
        self.assertEqual(p_dry.returncode, 0, p_dry.stderr)
        self.assertEqual(json.loads(p_dry.stdout)["status"], "dry_run")

        # Reject ai-stop content
        p_stop = _run_cli(
            ["lever_secondbrain.capture.cli", "append", "--root", str(self.root), "--stream", "note", "--json"],
            stdin_text="ai-stop: true\nPrivate diary line",
        )
        self.assertEqual(p_stop.returncode, 2)
        self.assertFalse(json.loads(p_stop.stdout)["ok"])

        # Reject protected --file path
        prot_dir = self.base / "\u53d7\u4fdd\u62a4\u8d44\u6599"
        prot_dir.mkdir(parents=True)
        prot_file = prot_dir / "secret.md"
        prot_file.write_text("Top secret", encoding="utf-8")
        p_prot = _run_cli([
            "lever_secondbrain.capture.cli", "append", "--root", str(self.root),
            "--file", str(prot_file), "--json",
        ])
        self.assertEqual(p_prot.returncode, 2)

        hit = reader.get_by_coordinate(r1["coordinate"], repo_root=self.root)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit.content, "Steps: 9100")
        self.assertEqual(hit.role, "record")

    def test_tier2_ingest_jsonl_file_stdin_stop_skip_and_idempotency(self) -> None:
        sample = REPO / "templates" / "diy" / "jsonl_entry.example.jsonl"
        p1 = _run_cli([
            "lever_secondbrain.capture.cli", "ingest-jsonl", "--root", str(self.root),
            "--file", str(sample), "--json",
        ])
        self.assertEqual(p1.returncode, 0, p1.stderr)
        r1 = json.loads(p1.stdout)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["written"], 3)
        self.assertEqual(r1["skipped_stop_marker"], 0)

        # Rerun -> 100% idempotent
        p2 = _run_cli([
            "lever_secondbrain.capture.cli", "ingest-jsonl", "--root", str(self.root),
            "--file", str(sample), "--json",
        ])
        r2 = json.loads(p2.stdout)
        self.assertEqual(r2["written"], 0)
        self.assertEqual(r2["duplicates"], 3)

        # Stdin with one ai-stop row and one valid row
        stdin_payload = _jsonl([
            {"timestamp": "2026-12-28T13:00:00+08:00", "entry_id": "ing-stop", "content": "#ai-stop\nHidden secret"},
            {"timestamp": "2026-12-28T13:01:00+08:00", "entry_id": "ing-ok", "content": "Visible stdin record"},
        ])
        p3 = _run_cli(
            [
                "lever_secondbrain.capture.cli", "ingest-jsonl", "--root", str(self.root),
                "--stream", "health", "--default-role", "record", "--source", "pipe-tool",
                "--machine", "edge-2", "--json",
            ],
            stdin_text=stdin_payload,
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        r3 = json.loads(p3.stdout)
        self.assertEqual(r3["written"], 1)
        self.assertEqual(r3["skipped_stop_marker"], 1)
        self.assertTrue(validate_memory_dir(self.root / "vault" / "01-memory").ok)

    def test_tier3_local_adapter_hotload_security_and_all_templates_pass_check_adapter(self) -> None:
        adapters_dir = self.root / ".runtime" / "adapters"
        adapters_dir.mkdir(parents=True)

        # Security: reject traversal / invalid slugs
        for bad_name in ("local:../evil", "local:a/b", "local:.hidden", "local:", "local:bad slug", "local:" + "a" * 65):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ValueError):
                    capture_registry.get_adapter(bad_name, repo_root=self.root)

        # Security: reject symlink escaping .runtime/adapters/ (live target AND broken symlink)
        outside = self.base / "outside_evil.py"
        outside.write_text("ADAPTER = None\n", encoding="utf-8")
        sym_live = adapters_dir / "sym_escape.py"
        sym_live.symlink_to(outside)
        with self.assertRaises(ValueError):
            capture_registry.get_adapter("local:sym_escape", repo_root=self.root)

        sym_broken = adapters_dir / "sym_broken.py"
        sym_broken.symlink_to(self.base / "does_not_exist_outside.py")
        with self.assertRaises(ValueError):
            capture_registry.get_adapter("local:sym_broken", repo_root=self.root)

        # Copy all 4 templates/diy/adapter_*.example.py into .runtime/adapters/ and verify with check-adapter
        tpl_dir = REPO / "templates" / "diy"
        samples_dir = self.base / "diy_samples"
        samples_dir.mkdir(parents=True)

        # 1. stream
        shutil.copy2(tpl_dir / "adapter_stream.example.py", adapters_dir / "tpl_stream.py")
        s_stream = samples_dir / "stream.jsonl"
        s_stream.write_text(
            _jsonl([
                {"id": "e1", "timestamp": "2026-12-28T10:00:00+08:00", "role": "user", "session": "s1", "text": "<system-reminder>noise</system-reminder>"},
                {"id": "e2", "timestamp": "2026-12-28T10:01:00+08:00", "role": "user", "session": "s1", "text": "Stream template hello"},
            ]),
            encoding="utf-8",
        )

        # 2. snapshot_diff
        shutil.copy2(tpl_dir / "adapter_snapshot_diff.example.py", adapters_dir / "tpl_snap.py")
        s_snap = samples_dir / "snap.json"
        s_snap.write_text(
            json.dumps([{"id": "doc-1", "updated_at": "2026-12-28T11:00:00+08:00", "title": "Plan", "body": "Snapshot body"}]),
            encoding="utf-8",
        )

        # 3. batch_import
        shutil.copy2(tpl_dir / "adapter_batch_import.example.py", adapters_dir / "tpl_batch.py")
        s_batch = samples_dir / "batch_dir"
        s_batch.mkdir(parents=True)
        (s_batch / "essay.md").write_text("# Essay\n\nBatch imported essay body.\n", encoding="utf-8")

        # 4. summary_pointer (minimal iter_entries protocol)
        shutil.copy2(tpl_dir / "adapter_summary_pointer.example.py", adapters_dir / "tpl_ptr.py")
        s_ptr = samples_dir / "pointers.json"
        s_ptr.write_text(
            json.dumps([{
                "id": "rec-1",
                "timestamp": "2026-12-28T14:20:00+08:00",
                "uri": "media://audio/2026/rec-1.m4a",
                "summary": "Review highlights pointer",
            }]),
            encoding="utf-8",
        )

        for adapter_ref, sample_path, expected_kind in (
            ("local:tpl_stream", s_stream, "stream"),
            ("local:tpl_snap", s_snap, "snapshot_diff"),
            ("local:tpl_batch", s_batch, "batch_import"),
            ("local:tpl_ptr", s_ptr, "summary_pointer"),
        ):
            with self.subTest(adapter=adapter_ref):
                proc = _run_cli([
                    "lever_secondbrain.capture.cli", "check-adapter", adapter_ref,
                    "--sample", str(sample_path), "--root", str(self.root), "--json",
                ])
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["status"], "PASS")
                self.assertEqual(rep["source_kind"], expected_kind)
                for chk in rep["checks"].values():
                    self.assertTrue(chk["ok"], rep)

        # Also verify built-in claude_code and qwen pass check-adapter cleanly
        cc_sample = samples_dir / "cc_check.jsonl"
        cc_sample.write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "cc-chk-1",
                    "sessionId": "cc-chk-sess",
                    "timestamp": "2026-12-28T15:00:00Z",
                    "message": {"role": "user", "content": "Check Claude Code adapter contract"},
                },
                {
                    "type": "assistant",
                    "uuid": "cc-chk-2",
                    "sessionId": "cc-chk-sess",
                    "timestamp": "2026-12-28T15:00:05Z",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "Contract verified."}]},
                },
            ]),
            encoding="utf-8",
        )
        qwen_sample = samples_dir / "qwen_check.jsonl"
        qwen_sample.write_text(
            _jsonl([
                {
                    "sessionId": "qwen-chk-sess",
                    "uuid": "qw-chk-1",
                    "timestamp": "2026-12-28T15:10:00Z",
                    "type": "user",
                    "message": {"role": "user", "parts": [{"text": "Check Qwen adapter contract"}]},
                }
            ]),
            encoding="utf-8",
        )
        for builtin_name, builtin_sample in (("claude_code", cc_sample), ("qwen", qwen_sample)):
            with self.subTest(builtin_adapter=builtin_name):
                code_b, rep_b = capture_cli.check_adapter(builtin_name, builtin_sample, repo_root=self.root)
                self.assertEqual(code_b, 0, rep_b)
                self.assertEqual(rep_b["status"], "PASS")

        # Verify local: plugin works inside list --include-local and tick
        listed = capture_registry.list_adapters(repo_root=self.root, include_local=True)
        self.assertIn("local:tpl_ptr", [item["name"] for item in listed])

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "local:tpl_ptr"\nsrc = {json.dumps(str(s_ptr))}\nsink = "local"\nsource = "my-ptrs"\n',
            encoding="utf-8",
        )
        code, tick_rep = capture_cli.run_tick(repo_root=self.root)
        self.assertEqual(code, 0, tick_rep)
        self.assertEqual(tick_rep["written"], 1)

    def test_check_adapter_factory_export_and_negative_contract_failures(self) -> None:
        adapters_dir = self.root / ".runtime" / "adapters"
        adapters_dir.mkdir(parents=True)
        dummy = self.base / "dummy.txt"
        dummy.write_text("hello\n", encoding="utf-8")

        # 1. Factory create_adapter() with non-idempotent random entry_id -> must FAIL idempotency
        (adapters_dir / "bad_idem.py").write_text(
            "import datetime as dt, uuid\n"
            "from lever_secondbrain.capture.writer import CaptureEntry\n"
            "class BadIdem:\n"
            "    source_kind = 'stream'\n"
            "    def iter_entries(self, path):\n"
            "        yield CaptureEntry(timestamp=dt.datetime(2026,12,28,9,0,0), source='bad', role='note', kind='note', content='hi', entry_id=str(uuid.uuid4()))\n"
            "def create_adapter():\n"
            "    return BadIdem()\n",
            encoding="utf-8",
        )
        code_idem, rep_idem = capture_cli.check_adapter("local:bad_idem", dummy, repo_root=self.root)
        self.assertEqual(code_idem, 1)
        self.assertEqual(rep_idem["status"], "FAIL")
        self.assertFalse(rep_idem["checks"]["idempotency"]["ok"])

        # 2. Adapter leaking ai-stop -> must FAIL privacy_and_stop_marker
        (adapters_dir / "bad_stop.py").write_text(
            "import datetime as dt\n"
            "from lever_secondbrain.capture.writer import CaptureEntry\n"
            "class BadStop:\n"
            "    source_kind = 'stream'\n"
            "    def iter_entries(self, path):\n"
            "        yield CaptureEntry(timestamp=dt.datetime(2026,12,28,9,0,0), source='bad', role='note', kind='note', content='ai-stop: true\\nsecret', entry_id='fixed-stop-1')\n",
            encoding="utf-8",
        )
        code_stop, rep_stop = capture_cli.check_adapter("local:bad_stop", dummy, repo_root=self.root)
        self.assertEqual(code_stop, 1)
        self.assertFalse(rep_stop["checks"]["privacy_and_stop_marker"]["ok"])

        # 3. Traversal ref -> must FAIL cleanly with exit code 1
        code_trav, rep_trav = capture_cli.check_adapter("local:../escape", dummy, repo_root=self.root)
        self.assertEqual(code_trav, 1)
        self.assertEqual(rep_trav["status"], "FAIL")

    def test_all_four_diy_adapter_templates_pass_check_adapter_and_malformed_input(self) -> None:
        adapters_dir = self.root / ".runtime" / "adapters"
        adapters_dir.mkdir(parents=True, exist_ok=True)
        diy_dir = REPO / "templates" / "diy"
        samples_dir = self.root / "diy_samples"
        samples_dir.mkdir(parents=True, exist_ok=True)

        # 1. stream template
        shutil.copy2(diy_dir / "adapter_stream.example.py", adapters_dir / "tpl_stream.py")
        stream_sample = samples_dir / "stream.jsonl"
        stream_sample.write_text(
            json.dumps({
                "id": "evt-1",
                "timestamp": "2026-12-28T10:00:00+08:00",
                "role": "user",
                "session": "s1",
                "text": "Hello from DIY stream",
            }) + "\n",
            encoding="utf-8",
        )
        c1, r1 = capture_cli.check_adapter("local:tpl_stream", stream_sample, repo_root=self.root)
        self.assertEqual(c1, 0, r1)
        self.assertEqual(r1["status"], "PASS")
        run1 = capture_cli.run_adapter("local:tpl_stream", str(stream_sample), repo_root=self.root)
        self.assertTrue(run1["ok"], run1)
        self.assertEqual(run1["written"], 1)

        # 2. snapshot_diff template
        shutil.copy2(diy_dir / "adapter_snapshot_diff.example.py", adapters_dir / "tpl_snapshot.py")
        snap_sample = samples_dir / "snapshot.json"
        snap_sample.write_text(
            json.dumps([
                {
                    "id": "doc-1",
                    "updated_at": "2026-12-28T11:00:00+08:00",
                    "title": "Plan",
                    "body": "Initial text",
                }
            ]),
            encoding="utf-8",
        )
        c2, r2 = capture_cli.check_adapter("local:tpl_snapshot", snap_sample, repo_root=self.root)
        self.assertEqual(c2, 0, r2)
        self.assertEqual(r2["status"], "PASS")
        run2 = capture_cli.run_adapter("local:tpl_snapshot", str(snap_sample), repo_root=self.root)
        self.assertTrue(run2["ok"], run2)
        self.assertEqual(run2["written"], 1)

        # 3. batch_import template (verifies tz-aware timestamp and idempotency)
        shutil.copy2(diy_dir / "adapter_batch_import.example.py", adapters_dir / "tpl_batch.py")
        batch_dir = samples_dir / "batch_md"
        batch_dir.mkdir(parents=True, exist_ok=True)
        (batch_dir / "note1.md").write_text("# Batch Note\nSome curated text.\n", encoding="utf-8")
        c3, r3 = capture_cli.check_adapter("local:tpl_batch", batch_dir, repo_root=self.root)
        self.assertEqual(c3, 0, r3)
        self.assertEqual(r3["status"], "PASS")
        run3 = capture_cli.run_adapter("local:tpl_batch", str(batch_dir), repo_root=self.root)
        self.assertTrue(run3["ok"], run3)
        self.assertEqual(run3["written"], 1)

        # 4. summary_pointer template + malformed sibling JSON resilience
        shutil.copy2(diy_dir / "adapter_summary_pointer.example.py", adapters_dir / "tpl_ptr.py")
        ptr_dir = samples_dir / "pointers"
        ptr_dir.mkdir(parents=True, exist_ok=True)
        (ptr_dir / "bad.json").write_text("{not valid json", encoding="utf-8")
        (ptr_dir / "good.json").write_text(
            json.dumps([
                {
                    "id": "rec-1",
                    "timestamp": "2026-12-28T14:20:00+08:00",
                    "uri": "media://audio/2026/rec-1.m4a",
                    "summary": "Key takeaways from design review",
                }
            ]),
            encoding="utf-8",
        )
        c4, r4 = capture_cli.check_adapter("local:tpl_ptr", ptr_dir, repo_root=self.root)
        self.assertEqual(c4, 0, r4)
        self.assertEqual(r4["status"], "PASS")
        run4 = capture_cli.run_adapter("local:tpl_ptr", str(ptr_dir), repo_root=self.root)
        self.assertTrue(run4["ok"], run4)
        self.assertEqual(run4["written"], 1)


class PrinciplesSlimmingAndDocsAllowlistTests(unittest.TestCase):
    def test_agent_rules_template_slimmed_and_methodology_separated(self) -> None:
        rules_path = REPO / "templates" / "vault" / "00-principles" / "00-agent-rules.md"
        method_path = REPO / "templates" / "examples" / "collaboration-methodology.md"
        self.assertTrue(rules_path.is_file())
        self.assertTrue(method_path.is_file())

        rules_text = rules_path.read_text(encoding="utf-8")
        self.assertIsNone(CB.CJK_RE.search(rules_text))
        self.assertIn("Precedence", rules_text)
        self.assertIn("templates/examples/collaboration-methodology.md", rules_text)
        self.assertNotIn("Door-Type Execution Cadence", rules_text)
        self.assertNotIn("Inverted-Pyramid Verification", rules_text)

        method_text = method_path.read_text(encoding="utf-8")
        self.assertIsNone(CB.CJK_RE.search(method_text))
        self.assertIn("Door-Type Execution Cadence", method_text)
        self.assertIn("Inverted-Pyramid Verification", method_text)

    def test_adapter_and_diy_guide_bilingual_symmetry_passes(self) -> None:
        self.assertEqual(CB.check_bilingual_docs_symmetry(REPO), [])
        self.assertEqual(CB.check_english_docs_allowlist(REPO), [])
        self.assertTrue((REPO / "docs" / "ADAPTER_AND_DIY_GUIDE.md").is_file())
        self.assertTrue((REPO / "docs" / "zh-CN" / "ADAPTER_AND_DIY_GUIDE.md").is_file())


if __name__ == "__main__":
    unittest.main()
