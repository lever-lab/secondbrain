#!/usr/bin/env python3
"""Tests for the incremental capture cursor and the tick subcommand.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.cursor import (
    cursor_key,
    file_signature,
    is_unchanged,
    load_cursor,
    mark_done,
    save_cursor,
)
from lever_secondbrain.runtime.filelock import lock_file, unlock_file

REPO = Path(__file__).resolve().parents[2]
SID_A = "0193cccc-1111-7222-8333-444455556666"
SID_B = "0193dddd-1111-7222-8333-444455556666"


def run_cli(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
        env=full_env,
    )


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def codex_rows(sid: str, messages: list[tuple[str, str]], start_minute: int = 0) -> list[dict]:
    rows: list[dict] = [
        {"timestamp": "2026-12-24T15:50:00Z", "type": "session_meta", "payload": {"id": sid}},
    ]
    for offset, (role, text) in enumerate(messages):
        minute = start_minute + offset
        rows.append({
            "timestamp": f"2026-12-24T15:{50 + minute:02d}:01Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
            },
        })
    return rows


def write_codex_file(path: Path, sid: str, messages: list[tuple[str, str]], extra_lines: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(jsonl(codex_rows(sid, messages)) + extra_lines, encoding="utf-8")


class CursorAndTickTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = (self.base / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.codex_dir = self.base / "fixtures" / "codex" / "sessions"
        self.codex_dir.mkdir(parents=True)
        self.cursor_file = self.root / ".runtime" / "capture_cursor.json"
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_capture(self, *extra: str, src: Path | None = None, adapter: str = "codex") -> tuple[int, dict]:
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "run", adapter,
            "--src", str(src or self.codex_dir), "--json", *extra,
        ])
        self.assertIn(proc.returncode, (0, 1, 2), proc.stderr)
        report = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return proc.returncode, report

    def test_cursor_module_roundtrip_and_unchanged(self) -> None:
        source = self.base / "module-source.jsonl"
        source.write_text("{}\n", encoding="utf-8")
        state = load_cursor(self.root)
        self.assertEqual(state, {"version": 1, "files": {}})
        self.assertFalse(is_unchanged(state, "codex", source))
        sig = file_signature(source)
        mark_done(state, "codex", source, sig)
        save_cursor(state, self.root)
        loaded = load_cursor(self.root)
        self.assertIn(cursor_key("codex", source), loaded["files"])
        self.assertTrue(is_unchanged(loaded, "codex", source, sig))
        self.assertFalse(is_unchanged(loaded, "codex", source, (sig[0], sig[1] + 1)))

    def test_unchanged_file_skipped_on_second_run(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "cursor Q1"), ("assistant", "cursor A1")])

        code, first = self.run_capture()
        self.assertEqual(code, 0)
        self.assertTrue(first["cursor"])
        self.assertEqual(first["files_scanned"], 1)
        self.assertEqual(first["files_skipped"], 0)
        self.assertEqual(first["written"], 2)
        self.assertTrue(self.cursor_file.is_file())
        state = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(state["version"], 1)
        self.assertIn(cursor_key("codex", target), state["files"])
        self.assertIsInstance(state["files"][cursor_key("codex", target)]["mtime_ns"], int)

        code, second = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(second["files_scanned"], 0)
        self.assertGreater(second["files_skipped"], 0)
        self.assertEqual(second["files_skipped"], 1)
        self.assertEqual(second["written"], 0)
        self.assertEqual(second["duplicates"], 0)
        self.assertEqual(second["parsed"], 0)

    def test_modified_or_appended_file_reparsed_and_new_entries_appended(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "first Q"), ("assistant", "first A")])
        code, first = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(first["written"], 2)

        with target.open("a", encoding="utf-8") as handle:
            rows = codex_rows(SID_A, [("user", "appended Q")], start_minute=5)[1:]
            handle.write(jsonl(rows))

        code, second = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(second["files_scanned"], 1)
        self.assertEqual(second["files_skipped"], 0)
        self.assertEqual(second["parsed"], 1)
        self.assertEqual(second["written"], 1)
        self.assertEqual(second["duplicates"], 0)
        text = "".join(p.read_text(encoding="utf-8") for p in self.memory.rglob("*.md"))
        self.assertEqual(text.count("first Q"), 1)
        self.assertEqual(text.count("appended Q"), 1)

    def test_new_file_added_later_is_picked_up(self) -> None:
        first_file = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(first_file, SID_A, [("user", "existing Q")])
        code, first = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(first["written"], 1)

        new_file = self.codex_dir / f"rollout-2026-12-25T00-10-00-{SID_B}.jsonl"
        write_codex_file(new_file, SID_B, [("user", "new file Q")], )

        code, second = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(second["files_scanned"], 1)
        self.assertEqual(second["files_skipped"], 1)
        self.assertEqual(second["written"], 1)
        self.assertEqual(second["parsed"], 1)
        text = "".join(p.read_text(encoding="utf-8") for p in self.memory.rglob("*.md"))
        self.assertIn("new file Q", text)

    def test_no_cursor_forces_full_rescan(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "rescan Q"), ("assistant", "rescan A")])
        code, first = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(first["written"], 2)
        before = self.cursor_file.read_bytes()

        code, second = self.run_capture("--no-cursor")
        self.assertEqual(code, 0)
        self.assertFalse(second["cursor"])
        self.assertEqual(second["files_scanned"], 1)
        self.assertEqual(second["files_skipped"], 0)
        self.assertEqual(second["written"], 0)
        self.assertEqual(second["duplicates"], 2)
        self.assertEqual(self.cursor_file.read_bytes(), before)

        code, third = self.run_capture("--full")
        self.assertEqual(code, 0)
        self.assertFalse(third["cursor"])
        self.assertEqual(third["files_skipped"], 0)
        self.assertEqual(third["duplicates"], 2)

    def test_corrupted_cursor_recovers_cleanly(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "recover Q"), ("assistant", "recover A")])
        self.cursor_file.write_text("{not valid json", encoding="utf-8")

        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "run", "codex",
            "--src", str(self.codex_dir), "--json",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("warning", proc.stderr.lower())
        report = json.loads(proc.stdout)
        self.assertEqual(report["written"], 2)
        self.assertTrue(report["ok"])
        state = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(state["version"], 1)
        self.assertIn(cursor_key("codex", target), state["files"])

        # Wrong-shape cursor also recovers with a warning and is rewritten validly.
        self.cursor_file.write_text(json.dumps({"version": 1, "files": []}), encoding="utf-8")
        proc2 = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "run", "codex",
            "--src", str(self.codex_dir), "--json",
        ])
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertIn("warning", proc2.stderr.lower())
        report2 = json.loads(proc2.stdout)
        self.assertEqual(report2["written"], 0)
        self.assertEqual(report2["duplicates"], 2)
        repaired = json.loads(self.cursor_file.read_text(encoding="utf-8"))
        self.assertEqual(repaired["version"], 1)
        self.assertIn(cursor_key("codex", target), repaired["files"])

    def test_error_file_does_not_advance_cursor(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "good line")], extra_lines="{broken json\n")

        code, first = self.run_capture()
        self.assertEqual(code, 1)
        self.assertEqual(first["files_scanned"], 1)
        self.assertEqual(first["files_skipped"], 0)
        self.assertEqual(first["written"], 1)
        self.assertTrue(first["errors"])
        if self.cursor_file.is_file():
            state = json.loads(self.cursor_file.read_text(encoding="utf-8"))
            self.assertNotIn(cursor_key("codex", target), state["files"])

        code, second = self.run_capture()
        self.assertEqual(code, 1)
        self.assertEqual(second["files_scanned"], 1)
        self.assertEqual(second["files_skipped"], 0)
        self.assertEqual(second["written"], 0)
        self.assertEqual(second["duplicates"], 1)
        self.assertTrue(second["errors"])

    def test_dry_run_does_not_advance_cursor(self) -> None:
        target = self.codex_dir / f"rollout-2026-12-24T15-50-00-{SID_A}.jsonl"
        write_codex_file(target, SID_A, [("user", "dry Q"), ("assistant", "dry A")])

        code, dry = self.run_capture("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(dry["parsed"], 2)
        self.assertEqual(dry["written"], 0)
        self.assertFalse(self.cursor_file.exists())

        code, first = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(first["written"], 2)
        before = self.cursor_file.read_bytes()

        with target.open("a", encoding="utf-8") as handle:
            handle.write(jsonl(codex_rows(SID_A, [("user", "dry appended")], start_minute=4)[1:]))

        code, dry2 = self.run_capture("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(dry2["files_scanned"], 1)
        self.assertEqual(dry2["parsed"], 1)
        self.assertEqual(self.cursor_file.read_bytes(), before)

        code, second = self.run_capture()
        self.assertEqual(code, 0)
        self.assertEqual(second["files_scanned"], 1)
        self.assertEqual(second["written"], 1)
        self.assertEqual(second["duplicates"], 0)

    def _write_config(self, body: str) -> Path:
        config = self.root / ".runtime" / "capture_sources.toml"
        config.write_text(body, encoding="utf-8")
        return config

    def _write_default_codex_source(
        self,
        relative: bool = False,
        sid: str = SID_A,
        messages: list[tuple[str, str]] | None = None,
    ) -> Path:
        if relative:
            source_dir = self.root / "imports" / "codex"
        else:
            source_dir = self.base / "tick" / "codex"
        source_dir.mkdir(parents=True, exist_ok=True)
        write_codex_file(
            source_dir / f"rollout-2026-12-24T15-50-00-{sid}.jsonl",
            sid,
            messages or [("user", "tick Q"), ("assistant", "tick A")],
        )
        return source_dir

    def test_tick_runs_configured_sources_and_second_tick_skips(self) -> None:
        abs_source = self._write_default_codex_source(relative=False)
        self._write_default_codex_source(
            relative=True, sid=SID_B, messages=[("user", "tick rel Q")],
        )
        config = self._write_config(
            'machine_id = "test-machine"\n\n'
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(abs_source))}\n'
            'sink = "local"\n'
            'source = "codex-label"\n\n'
            "[[source]]\n"
            'adapter = "codex"\n'
            'src = "imports/codex"\n'
        )
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(config), "--json",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        report = json.loads(proc.stdout)
        self.assertFalse(report["locked"])
        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(report["sources"]), 2)
        self.assertEqual(report["files_scanned"], 2)
        self.assertEqual(report["written"], 3)
        self.assertEqual(report["errors_count"], 0)
        self.assertIn("started_at", report)
        self.assertIsInstance(report["elapsed_ms"], int)
        self.assertEqual(report["totals"]["written"], 3)
        self.assertEqual(report["totals"]["files_skipped"], 0)

        proc2 = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick", "--json",
        ])
        self.assertEqual(proc2.returncode, 0, proc2.stderr + proc2.stdout)
        report2 = json.loads(proc2.stdout)
        self.assertEqual(report2["files_scanned"], 0)
        self.assertEqual(report2["files_skipped"], 2)
        self.assertEqual(report2["written"], 0)
        self.assertEqual(report2["duplicates"], 0)
        self.assertEqual(report2["totals"]["files_skipped"], 2)

        # Thin alias module invokes the same tick command.
        proc3 = run_cli([
            "lever_secondbrain.capture.watch_once", "--root", str(self.root), "--json",
        ])
        self.assertEqual(proc3.returncode, 0, proc3.stderr + proc3.stdout)
        report3 = json.loads(proc3.stdout)
        self.assertEqual(report3["files_skipped"], 2)
        self.assertEqual(report3["written"], 0)

    def test_tick_no_cursor_forces_rescan(self) -> None:
        source_dir = self._write_default_codex_source()
        config = self._write_config(
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(source_dir))}\n'
        )
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(config), "--json",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc2 = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(config), "--no-cursor", "--json",
        ])
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        report = json.loads(proc2.stdout)
        self.assertFalse(report["use_cursor"])
        self.assertEqual(report["files_scanned"], 1)
        self.assertEqual(report["files_skipped"], 0)
        self.assertEqual(report["duplicates"], 2)

    def test_tick_lock_held_returns_skipped_locked(self) -> None:
        source_dir = self._write_default_codex_source()
        config = self._write_config(
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(source_dir))}\n'
        )
        lock_path = self.root / ".runtime" / "capture_tick.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as handle:
            lock_file(handle, exclusive=True, blocking=False)
            proc = run_cli([
                "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
                "--config", str(config), "--json",
            ])
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            report = json.loads(proc.stdout)
            self.assertTrue(report["locked"])
            self.assertEqual(report["status"], "skipped_locked")
            self.assertEqual(report["written"], 0)
            self.assertEqual(report["files_scanned"], 0)
            unlock_file(handle)

        # Once the lock is released, the same tick proceeds.
        proc2 = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(config), "--json",
        ])
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        report2 = json.loads(proc2.stdout)
        self.assertFalse(report2["locked"])
        self.assertEqual(report2["written"], 2)

    def test_tick_missing_source_warns_and_continues(self) -> None:
        source_dir = self._write_default_codex_source()
        missing = self.base / "does-not-exist"
        config = self._write_config(
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(missing))}\n\n'
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(source_dir))}\n'
        )
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(config), "--json",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        report = json.loads(proc.stdout)
        self.assertTrue(report["warnings"])
        self.assertTrue(any("not found" in w for w in report["warnings"]))
        statuses = [item["status"] for item in report["sources"]]
        self.assertIn("skipped_missing_source", statuses)
        self.assertIn("ok", statuses)
        self.assertEqual(report["written"], 2)

    def test_tick_missing_config_exits_2(self) -> None:
        missing = self.root / ".runtime" / "no-such-config.toml"
        proc = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(missing),
        ])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not found", proc.stderr.lower())

        proc_json = run_cli([
            "lever_secondbrain.capture.cli", "--root", str(self.root), "tick",
            "--config", str(missing), "--json",
        ])
        self.assertEqual(proc_json.returncode, 2)
        report = json.loads(proc_json.stdout)
        self.assertEqual(report["status"], "config_missing")


if __name__ == "__main__":
    unittest.main()
