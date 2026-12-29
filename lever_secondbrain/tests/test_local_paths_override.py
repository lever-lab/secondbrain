#!/usr/bin/env python3
"""Verify a local .runtime/paths.local.toml keeps a Chinese private vault layout working."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import CaptureEntry, append_entry, load_builtin_streams, load_paths

REPO = Path(__file__).resolve().parents[2]


class LocalPathsOverrideTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir()
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", self.root / ".runtime" / "paths.local.toml")
        self.memory = self.root / "vault" / "01-记忆层"
        self.memory.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def query(self, *args: str):
        proc = subprocess.run([sys.executable, "-m", "lever_secondbrain.query.cli", "--root", str(self.root), *args],
                              cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_chinese_layout_override_end_to_end(self) -> None:
        self.assertEqual(load_paths(self.root)["memory"], self.memory)
        streams = load_builtin_streams(self.root)
        self.assertEqual(streams, {
            "dialogue": "对话",
            "note": "随手记",
            "writing": "文章与日记",
            "reference": "资料与索引",
        })
        when = dt.datetime(2026, 12, 25, 9, 0)
        d = append_entry(CaptureEntry(timestamp=when, source="agent-a", role="user", kind="dialogue",
                                      content="override dialogue", entry_id="o-1", session="sess-O"),
                         repo_root=self.root)
        n = append_entry(CaptureEntry(timestamp=when, source="quick-note", role="note", kind="note",
                                      content="override note", entry_id="o-2"), repo_root=self.root)
        w = append_entry(CaptureEntry(timestamp=when, source="essay", role="note", kind="writing",
                                      content="override writing", entry_id="o-3"), repo_root=self.root)
        r = append_entry(CaptureEntry(timestamp=when, source="clipping", role="import", kind="reference",
                                      content="override reference", entry_id="o-4"), repo_root=self.root)
        self.assertEqual(d.path.parent, self.memory / "对话")
        self.assertEqual(n.path.parent, self.memory / "随手记")
        self.assertEqual(w.path.parent, self.memory / "文章与日记")
        self.assertEqual(r.path.parent, self.memory / "资料与索引")
        self.assertFalse((self.root / "vault" / "01-memory").exists())
        self.assertTrue(validate_memory_dir(self.memory).ok)
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "dialogue")), 1)
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "对话")), 1)
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "note")), 1)
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "writing")), 1)
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "reference")), 1)
        self.assertEqual([x["entry_id"] for x in self.query("session", "sess-O")], ["o-1"])

    def test_legacy_local_paths_with_substores_and_extra_streams_stays_compatible(self) -> None:
        from lever_secondbrain.runtime.paths import substore_dirs

        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nmemory = "vault/01-记忆层"\n\n'
            '[streams]\ndialogue = "对话"\nnote = "随手记"\nhealth = "健康"\ndevice = "设备"\n\n'
            '[substores]\ndialogue = "对话"\ndiaries_articles = "日记与文章"\n'
            'books_large_files = "书籍与大文件索引"\ndevice_health = "设备与健康"\n',
            encoding="utf-8",
        )
        streams = load_builtin_streams(self.root)
        self.assertEqual(streams["health"], "健康")
        self.assertEqual(streams["device"], "设备")
        self.assertEqual(streams["writing"], "writings")
        when = dt.datetime(2026, 12, 25, 10, 0)
        h = append_entry(CaptureEntry(timestamp=when, source="watch", role="record", kind="health",
                                      content="legacy health", entry_id="leg-h-1"), repo_root=self.root)
        self.assertEqual(h.path.parent, self.memory / "健康")
        subs = substore_dirs(self.root)
        self.assertEqual(subs["diaries_articles"], self.memory / "日记与文章")
        self.assertEqual(subs["books_large_files"], self.memory / "书籍与大文件索引")
        self.assertEqual(subs["device_health"], self.memory / "设备与健康")
        self.assertEqual(len(self.query("date", "2026-12-25", "--stream", "health")), 1)

    def test_default_layout_is_english_without_override(self) -> None:
        (self.root / ".runtime" / "paths.local.toml").unlink()
        self.assertEqual(load_paths(self.root)["memory"], self.root / "vault" / "01-memory")
        self.assertEqual(load_builtin_streams(self.root), {
            "dialogue": "dialogue",
            "note": "notes",
            "writing": "writings",
            "reference": "references",
        })


if __name__ == "__main__":
    unittest.main()
