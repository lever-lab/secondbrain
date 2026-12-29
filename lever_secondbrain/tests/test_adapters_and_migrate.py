#!/usr/bin/env python3
"""Tests for note/dialogue adapters, v1 -> v2 migration, and built-in universal streams.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.migrate_v1 import migrate
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import CaptureEntry, load_builtin_streams, append_entry

REPO = Path(__file__).resolve().parents[2]
V1_TZ = dt.timezone(dt.timedelta(hours=8))


def run_cli(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=REPO, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    )


def v1_row(seed: str, body: str, source: str, kind: str, when: dt.datetime) -> tuple[str, str]:
    b = body.encode("utf-8")
    rev = hashlib.sha256(seed.encode()).hexdigest()
    meta = {
        "at": int(when.timestamp() * 1000),
        "bytes": len(b),
        "id": hashlib.sha256(("id" + seed).encode()).hexdigest(),
        "kind": kind,
        "pack": 0,
        "pos": 0,
        "rev": rev,
        "sha256": hashlib.sha256(b).hexdigest(),
        "source": source,
        "thread": "a" * 64,
    }
    label = {"user": "本人", "assistant": "Agent 答复", "progress": "Agent 进度"}[kind]
    fence = "~" * max(3, 1 + max((len(x) for x in re.findall(r"~{3,}", body)), default=0))
    stamp = when.strftime("%Y-%m-%d %H:%M:%S") + ".000"
    text = (
        f"### {stamp} · {label} · {rev[:16]}\n\n"
        f"<!-- sb-row {json.dumps(meta, sort_keys=True, ensure_ascii=False)} -->\n"
        f"{fence}\n{body}\n{fence}\n\n"
    )
    return rev, text


def strip_origin(content: str) -> str:
    """Drop the leading sb-mem-v2 metadata comment line (origin/source), keep verbatim body."""
    first, _, rest = content.partition("\n")
    return rest if first.startswith("<!-- ") and first.endswith(" -->") else content


class TempRepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def query(self, *args: str):
        proc = run_cli(["lever_secondbrain.query.cli", "--root", str(self.root), *args])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def assert_valid(self) -> None:
        report = validate_memory_dir(self.memory)
        self.assertTrue(report.ok, report.errors)


class NoteAdapterTests(TempRepoCase):
    def test_note_cli_stdin_tags_then_query(self) -> None:
        proc = run_cli(
            ["lever_secondbrain.capture.adapters.note", "--root", str(self.root), "--source", "journal",
             "--tags", "idea,reading", "--time", "2026-12-20T08:15:00"],
            stdin="Fleeting thought about synthetic-note-keyword\nsecond line\n",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.startswith("written\tnotes/2026-12-20.md#"), proc.stdout)
        target = self.memory / "notes" / "2026-12-20.md"
        self.assertIn("tags: idea, reading", target.read_text(encoding="utf-8"))
        self.assert_valid()
        by_date = self.query("date", "2026-12-20")
        self.assertEqual(len(by_date), 1)
        self.assertEqual(by_date[0]["role"], "note")
        hits = self.query("search", "synthetic-note-keyword")
        self.assertEqual(len(hits), 1)
        self.assertIn("second line", hits[0]["content"])

    def test_note_positional_text_and_date_only(self) -> None:
        proc = run_cli(["lever_secondbrain.capture.adapters.note", "--root", str(self.root), "--time", "2026-12-21",
                        "positional", "note"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hits = self.query("search", "positional note")
        self.assertEqual(hits[0]["time"], "00:00")

    def test_note_rejects_empty(self) -> None:
        proc = run_cli(["lever_secondbrain.capture.adapters.note", "--root", str(self.root)], stdin="   \n")
        self.assertEqual(proc.returncode, 2)


class DialogueAdapterTests(TempRepoCase):
    def _records(self) -> str:
        rows = [
            {"id": "d-1", "timestamp": "2026-12-22T09:00:00", "source": "agent-a", "role": "user",
             "content": "Question about synthetic-dialogue-keyword", "session_id": "s-1"},
            {"id": "d-2", "timestamp": "2026-12-22T09:01:00", "source": "agent-a", "role": "assistant",
             "content": "Answer line 1\n\n```python\nprint('x')\n```\n## heading inside reply",
             "metadata": {"topic": "demo"}},
            {"id": "d-3", "timestamp": "2026-12-22T10:00:00", "source": "agent-b", "role": "human",
             "content": "Other source message"},
        ]
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"

    def test_dialogue_jsonl_idempotent_and_query(self) -> None:
        src = Path(self.tmp.name) / "dialogue.jsonl"
        src.write_text(self._records(), encoding="utf-8")
        first = run_cli(["lever_secondbrain.capture.adapters.dialogue", str(src), "--root", str(self.root)])
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("records=3 written=3 duplicates=0 errors=0", first.stdout)
        second = run_cli(["lever_secondbrain.capture.adapters.dialogue", str(src), "--root", str(self.root)])
        self.assertIn("written=0 duplicates=3", second.stdout)

        self.assertTrue((self.memory / "dialogue" / "2026-12-22__agent-a.md").is_file())
        self.assertTrue((self.memory / "dialogue" / "2026-12-22__agent-b.md").is_file())
        text = (self.memory / "dialogue" / "2026-12-22__agent-a.md").read_text(encoding="utf-8")
        self.assertIn("session: s-1", text)
        self.assertIn('meta: {"topic": "demo"}', text)

        hits = self.query("search", "synthetic-dialogue-keyword")
        self.assertEqual(len(hits), 1)
        got = self.query("get", "dialogue/2026-12-22__agent-a.md#d-2")
        self.assertIn("## heading inside reply", got["content"])
        self.assertIn("```python", got["content"])
        self.assert_valid()

    def test_dialogue_json_array_stdin_and_bad_record(self) -> None:
        arr = json.dumps([
            {"timestamp": "2026-12-23T11:00:00", "role": "user", "content": "array synthetic-array-keyword"},
            {"timestamp": "2026-12-23T11:01:00", "role": "system", "content": "unsupported role"},
        ])
        proc = run_cli(["lever_secondbrain.capture.adapters.dialogue", "--root", str(self.root)], stdin=arr)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("written=1", proc.stdout)
        self.assertIn("unsupported role", proc.stderr)
        self.assertEqual(len(self.query("search", "synthetic-array-keyword")), 1)


class MigrateV1Tests(TempRepoCase):
    def setUp(self) -> None:
        super().setUp()
        self.legacy = Path(self.tmp.name) / "legacy" / "AI对话"
        day_dir = self.legacy / "FamilyA" / "2026" / "12"
        day_dir.mkdir(parents=True)
        self.code_body = (
            "Here is code:\n\n```sh\necho ~~~\n## not a heading\n<!-- sb-row {} -->\n```\n\n"
            "~~~\nliteral tilde fence\n~~~\n\nlast line synthetic-migrate-keyword"
        )
        parts = ["# 2026-12-18 · FamilyA\n<!-- sb-day-1 {} -->\n\n"]
        self.revs = []
        for seed, body, source, kind, hm in [
            ("r1", "multi-line user text\n\nparagraph two", "src-one", "user", (9, 5)),
            ("r2", self.code_body, "src-one", "assistant", (9, 6)),
            ("r3", "progress update from another source", "src-two", "progress", (9, 7)),
        ]:
            rev, text = v1_row(seed, body, source, kind, dt.datetime(2026, 12, 18, *hm, 30, tzinfo=V1_TZ))
            self.revs.append(rev)
            parts.append(text)
        self.day_file = day_dir / "2026-12-18.md"
        self.day_file.write_text("".join(parts), encoding="utf-8")
        (self.legacy / "README.md").write_text("# not a legacy day file\n", encoding="utf-8")

    def test_dry_run_writes_nothing(self) -> None:
        report_path = Path(self.tmp.name) / "dry.json"
        proc = run_cli(["lever_secondbrain.capture.migrate_v1", "--src", str(self.legacy), "--dry-run",
                        "--root", str(self.root), "--report-json", str(report_path)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["files_scanned"], 2)
        self.assertEqual(report["files_legacy"], 1)
        self.assertEqual(report["rows_parsed"], 3)
        self.assertEqual(report["rows_would_write"], 3)
        self.assertEqual(report["rows_written"], 0)
        self.assertEqual(list(self.memory.rglob("*.md")), [])

    def test_convert_lossless_idempotent_validate_query(self) -> None:
        before = self.day_file.read_bytes()
        report = migrate(self.legacy, repo_root=self.root)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["rows_written"], 3)
        self.assertEqual(report["validation_passed"], 2)
        self.assertEqual(self.day_file.read_bytes(), before, "legacy source must stay read-only")

        rerun = migrate(self.legacy, repo_root=self.root)
        self.assertEqual(rerun["rows_written"], 0)
        self.assertEqual(rerun["duplicates_skipped"], 3)
        self.assert_valid()

        one = self.memory / "dialogue" / "2026-12-18__src-one.md"
        two = self.memory / "dialogue" / "2026-12-18__src-two.md"
        self.assertTrue(one.is_file() and two.is_file())
        text = one.read_text(encoding="utf-8")
        self.assertIn("## [09:05] user · id:v1-" + self.revs[0][:16], text)
        self.assertIn("## [09:06] assistant · id:v1-" + self.revs[1][:16], text)
        self.assertIn("at: 2026-12-18T09:05:30.000+08:00", text)
        self.assertIn("kind: progress", two.read_text(encoding="utf-8"))

        got = self.query("get", "dialogue/2026-12-18__src-one.md#v1-" + self.revs[1][:16])
        self.assertEqual(strip_origin(got["content"]), self.code_body)
        self.assertEqual(len(self.query("search", "synthetic-migrate-keyword")), 1)
        self.assertEqual(len(self.query("date", "2026-12-18", "--stream", "dialogue")), 3)
        user_hit = self.query("get", "dialogue/2026-12-18__src-one.md#v1-" + self.revs[0][:16])
        self.assertEqual(strip_origin(user_hit["content"]), "multi-line user text\n\nparagraph two")

    def test_corrupt_row_reported(self) -> None:
        bad = self.legacy / "FamilyA" / "2026" / "12" / "2026-12-19.md"
        _, text = v1_row("bad", "original body", "src-one", "user", dt.datetime(2026, 12, 19, 8, 0, tzinfo=V1_TZ))
        bad.write_text(
            "# 2026-12-19 · FamilyA\n<!-- sb-day-1 {} -->\n\n" + text.replace("original body", "tampered body"),
            encoding="utf-8",
        )
        report = migrate(bad, repo_root=self.root, dry_run=True)
        self.assertFalse(report["ok"])
        self.assertTrue(any("sha256 mismatch" in e for e in report["errors"]), report["errors"])
        self.assertEqual(report["rows_parsed"], 0)


class BuiltinStreamsTests(TempRepoCase):
    def test_four_core_streams_work_without_streams_toml(self) -> None:
        self.assertFalse((self.memory / "streams.toml").exists())
        expected = {
            "dialogue": "dialogue",
            "note": "notes",
            "writing": "writings",
            "reference": "references",
        }
        self.assertEqual(load_builtin_streams(self.root), expected)
        tpl_mem = REPO / "templates" / "vault" / "01-memory"
        actual_tpl_dirs = sorted(p.name for p in tpl_mem.iterdir() if p.is_dir())
        self.assertEqual(actual_tpl_dirs, sorted(expected.values()))
        for kind, folder in expected.items():
            self.assertTrue((tpl_mem / folder / ".gitkeep").is_file())
            role = "import" if kind == "reference" else ("note" if kind in ("note", "writing") else "user")
            result = append_entry(
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 24, 7, 30),
                    source="synthetic",
                    role=role,
                    kind=kind,
                    content=f"builtin stream {kind} synthetic-stream-keyword",
                ),
                repo_root=self.root,
            )
            self.assertEqual(result.status, "written")
            self.assertEqual(result.path.parent.name, folder)
            by_key = self.query("date", "2026-12-24", "--stream", kind)
            by_folder = self.query("date", "2026-12-24", "--stream", folder)
            self.assertEqual(len(by_key), 1, kind)
            self.assertEqual(by_key, by_folder)
        self.assertFalse((self.memory / "streams.toml").exists())
        self.assert_valid()
        self.assertEqual(len(self.query("search", "synthetic-stream-keyword", "--limit", "10")), 4)


if __name__ == "__main__":
    unittest.main()
