#!/usr/bin/env python3
"""End-to-end fidelity golden test: Chinese Markdown dialogue survives ingestion and retrieval."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.adapters import dialogue
from lever_secondbrain.query import reader
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import unified_query as UQ

REPO = Path(__file__).resolve().parents[2]


class FidelityGoldenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir()
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_chinese_markdown_dialogue_roundtrips_byte_for_byte(self) -> None:
        user_body = (
            "请原样保存下面这段话：\n"
            "- 第一点：保留反引号 `inline code` 与中文标点。\n"
            "- 第二点：列表、标题、段落都不能丢。\n"
            "\n"
            "### 用户小标题\n"
            "最后一行也必须逐字保留。"
        )
        assistant_body = (
            "## 助手完整正文\n"
            "\n"
            "第一段：这里有中文、English、数字 2026-12-25，以及 `python3 -m lever_secondbrain.state.cli query`。\n"
            "\n"
            "- 列表项一：保留 **加粗** 与 *斜体*。\n"
            "- 列表项二：保留换行与空行。\n"
            "\n"
            "### 小节：代码围栏\n"
            "```python\n"
            "def keep(text):\n"
            "    return text  # 不截断、不改写\n"
            "```\n"
            "\n"
            "最后一段：结束标记 GOLDEN_ASSISTANT_END。"
        )
        records = [
            {"timestamp": "2026-12-25T09:00:00", "role": "user", "id": "golden-u1",
             "source": "golden-chat", "content": user_body},
            {"timestamp": "2026-12-25T09:01:00", "role": "assistant", "id": "golden-a1",
             "source": "golden-chat", "content": assistant_body},
            {"timestamp": "2026-12-25T09:02:00", "role": "user", "id": "golden-u2",
             "source": "golden-chat", "content": "第二轮追问：请确认 `lever_secondbrain.query.cli get` 能取回原文。"},
            {"timestamp": "2026-12-25T09:03:00", "role": "assistant", "id": "golden-a2",
             "source": "golden-chat", "content": "确认：完整保留，不省略结尾。"},
        ]
        originals = {"golden-u1": user_body, "golden-a1": assistant_body,
                     "golden-u2": records[2]["content"], "golden-a2": records[3]["content"]}
        results, errors = dialogue.ingest_records(records, default_source="golden-chat", repo_root=self.root)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.status == "written" for r in results))

        mdir = self.root / "vault" / "01-memory"
        hits = {}
        for md in sorted(mdir.rglob("*.md")):
            for hit in reader._parse_file(md, mdir):
                hits[hit.entry_id] = hit

        # Query layer: exact coordinate retrieval matches the original bytes.
        for eid, original in originals.items():
            self.assertIn(eid, hits)
            coord = hits[eid].coordinate
            fetched = reader.get_by_coordinate(coord, repo_root=self.root)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.content.encode("utf-8"), original.encode("utf-8"))
            proc = subprocess.run(
                [sys.executable, "-m", "lever_secondbrain.query.cli", "--root", str(self.root), "get", coord],
                cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["content"].encode("utf-8"), original.encode("utf-8"))

        # State layer: FTS5 ingest stores the full assistant Markdown body unchanged.
        indexed = F.index_memory(repo_root=self.root)
        self.assertEqual(indexed["entries_indexed"], 4)
        found = F.search("GOLDEN_ASSISTANT_END", repo_root=self.root)
        self.assertEqual(found["count"], 1)
        coord = found["hits"][0]["coordinate"]
        self.assertEqual(coord, hits["golden-a1"].coordinate)
        conn = sqlite3.connect(str(F.db_path(self.root)))
        try:
            row = conn.execute("SELECT content FROM entries WHERE coordinate = ?", (coord,)).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0].encode("utf-8"), assistant_body.encode("utf-8"))

        # Unified query facade in forced FTS mode also finds the exact entry.
        unified = UQ.query("GOLDEN_ASSISTANT_END", mode="fts", repo_root=self.root)
        self.assertEqual(unified["engine_used"], "fts")
        self.assertEqual(unified["results"][0]["coordinate"], coord)
        self.assertEqual(unified["results"][0]["path"], hits["golden-a1"].coordinate.split("#", 1)[0])


if __name__ == "__main__":
    unittest.main()
