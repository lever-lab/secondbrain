#!/usr/bin/env python3
"""Offline tests for the unified model config loader and Personal Cognition runtime.

All fixtures are synthetic. Model calls are mocked.
"""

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
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge import store as S
from lever_secondbrain.runtime import models as M
from lever_secondbrain.views import builder as V

REPO = Path(__file__).resolve().parents[2]
ZH_POOL = "待验假设池.md"
ZH_FEEDBACK = "提炼排除与偏好.md"
ZH_FORMAL = "正式认知"

CLEAN_ENV = {k: v for k, v in os.environ.items()
             if not (k.startswith("SB_VIEWS_") or k.startswith("SB_MODEL_"))}


def write_models(root: Path, text: str) -> None:
    (root / ".runtime").mkdir(parents=True, exist_ok=True)
    (root / ".runtime" / "models.env").write_text(text, encoding="utf-8")


class ModelLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, CLEAN_ENV, clear=True)
        self.env.start()
        self.home = mock.patch.dict(os.environ, {"HOME": str(self.root / "nohome")})
        self.home.start()

    def tearDown(self) -> None:
        self.home.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_parse_comments_quotes_export(self) -> None:
        vals = M.parse_env_text("# c\nexport A=1\nB=\"x y\"\nC='z'\nD=http://h/v1 # tail\n\nbad line\n")
        self.assertEqual(vals, {"A": "1", "B": "x y", "C": "z", "D": "http://h/v1"})

    def test_file_is_read_without_sourcing(self) -> None:
        write_models(self.root, "SB_MODEL_DEFAULT_BASE=https://example.test/v1\n"
                                "SB_MODEL_DEFAULT_KEY=fake-key\nSB_MODEL_DEFAULT_MODEL=m1\n")
        base, key, model = V._openai_settings(self.root)
        self.assertEqual((base, key, model), ("https://example.test/v1", "fake-key", "m1"))
        self.assertNotIn("SB_MODEL_DEFAULT_KEY", os.environ)

    def test_quality_falls_back_to_default_per_field(self) -> None:
        write_models(self.root, "SB_MODEL_DEFAULT_BASE=https://d.test/v1\nSB_MODEL_DEFAULT_KEY=dk\n"
                                "SB_MODEL_DEFAULT_MODEL=dm\nSB_MODEL_QUALITY_MODEL=qm\n")
        q = M.resolve_tier("quality", self.root)
        self.assertEqual((q.base, q.key, q.model), ("https://d.test/v1", "dk", "qm"))
        d = M.resolve_tier("default", self.root)
        self.assertEqual(d.model, "dm")

    def test_explicit_views_env_wins_for_layer_02(self) -> None:
        write_models(self.root, "SB_MODEL_DEFAULT_BASE=https://file.test/v1\nSB_MODEL_DEFAULT_KEY=fk\n"
                                "SB_MODEL_DEFAULT_MODEL=fm\n")
        with mock.patch.dict(os.environ, {"SB_VIEWS_MODEL": "envmodel"}):
            base, key, model = V._openai_settings(self.root)
        self.assertEqual((base, key, model), ("https://file.test/v1", "fk", "envmodel"))

    def test_legacy_views_lines_in_file(self) -> None:
        write_models(self.root, "SB_VIEWS_API_BASE=https://legacy.test/v1\nSB_VIEWS_API_KEY=lk\nSB_VIEWS_MODEL=lm\n")
        self.assertEqual(V._openai_settings(self.root), ("https://legacy.test/v1", "lk", "lm"))

    def test_alias_api_names(self) -> None:
        write_models(self.root, "SB_MODEL_DEFAULT_API_BASE=https://alias.test/v1\n"
                                "SB_MODEL_DEFAULT_API_KEY=ak\nSB_MODEL_DEFAULT_MODEL=am\n")
        self.assertEqual(V._openai_settings(self.root), ("https://alias.test/v1", "ak", "am"))

    def test_public_summary_has_no_key(self) -> None:
        write_models(self.root, "SB_MODEL_DEFAULT_BASE=https://example.test/v1\n"
                                "SB_MODEL_DEFAULT_KEY=very-secret-value\nSB_MODEL_DEFAULT_MODEL=m1\n")
        pub = json.dumps(M.resolve_tier("default", self.root).public())
        self.assertNotIn("very-secret-value", pub)
        self.assertIn('"key_present": true', pub)

    def test_missing_config_raises(self) -> None:
        with self.assertRaises(V.ViewsError):
            V._openai_settings(self.root)


class KnowledgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        (self.root / ".runtime").mkdir()
        zh = (REPO / "templates" / "paths.zh-CN.toml").read_text(encoding="utf-8")
        (self.root / ".runtime" / "paths.local.toml").write_text(zh, encoding="utf-8")
        self.kdir = self.root / "vault" / "02-上层空间" / "个人认知"
        self.formal = self.kdir / ZH_FORMAL
        rows = [
            (dt.datetime(2026, 12, 14, 9, 0), "user", "idea about spaced review", "u-a"),
            (dt.datetime(2026, 12, 18, 9, 0), "assistant", "reply on spaced review", "a-b"),
            (dt.datetime(2026, 12, 22, 9, 0), "user", "spaced review again, durable", "u-c"),
            (dt.datetime(2026, 12, 23, 9, 0), "record", "RECORD_NOISE", "r-d"),
            (dt.datetime(2026, 12, 24, 9, 0), "user", "call me at 13800138000 about tools", "u-e"),
        ]
        for ts, role, text, eid in rows:
            append_entry(CaptureEntry(timestamp=ts, source="agent-x", role=role, content=text,  # type: ignore[arg-type]
                                      kind="dialogue", entry_id=eid), repo_root=self.root)
        self.coords = {}
        for h in S.all_memory(self.root, None):
            self.coords[h.entry_id] = h.coordinate

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def c(self, eid: str) -> str:
        for k, v in self.coords.items():
            if k == eid or k.startswith(eid):
                return v
        raise KeyError(eid)

    def init(self) -> dict:
        return S.init_layout(self.root)

    def test_init_creates_minimal_localized_layout_idempotently(self) -> None:
        rep = self.init()
        self.assertEqual(rep["lang"], "zh")
        self.assertTrue(self.formal.is_dir())
        self.assertTrue((self.kdir / ZH_POOL).is_file())
        self.assertTrue((self.kdir / ZH_FEEDBACK).is_file())
        self.assertEqual(list(self.formal.iterdir()), [])
        self.assertTrue((self.root / "vault" / "02-上层空间" / "领域知识").is_dir())
        again = self.init()
        self.assertEqual(again["created"], [])

    def test_capture_writes_note_to_01_and_pool(self) -> None:
        rep = S.capture_thought("remember: understanding beats tool tinkering", repo_root=self.root)
        self.assertEqual(rep["status"], "captured")
        notes = list((self.root / "vault" / "01-记忆层" / "随手记").glob("*.md"))
        self.assertTrue(notes)
        self.assertIn("understanding beats tool tinkering", notes[0].read_text(encoding="utf-8"))
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["sources"], [rep["coordinate"]])
        dup = S.capture_thought(coordinate=rep["coordinate"], repo_root=self.root)
        self.assertEqual(dup["status"], "duplicate")

    def test_capture_existing_coordinate_does_not_rewrite_01(self) -> None:
        before = sorted(p.name for p in (self.root / "vault" / "01-记忆层").rglob("*.md"))
        rep = S.capture_thought(coordinate=self.c("u-a"), repo_root=self.root)
        after = sorted(p.name for p in (self.root / "vault" / "01-记忆层").rglob("*.md"))
        self.assertEqual(before, after)
        self.assertEqual(rep["note"], "existing")

    def test_capture_sensitive_thought_rejected(self) -> None:
        with self.assertRaises(S.KnowledgeError):
            S.capture_thought("contact phone 13900139000", repo_root=self.root)

    def test_dry_run_writes_nothing(self) -> None:
        rep = K.extract(end="2026-12-25", repo_root=self.root, dry_run=True)
        self.assertTrue(rep["dry_run"])
        self.assertFalse(self.kdir.exists())
        self.assertEqual(rep["period"], ["2026-12-19", "2026-12-25"])

    def test_zero_items_is_valid(self) -> None:
        self.init()
        rep = K.extract(end="2026-12-25", repo_root=self.root, llm=lambda s, u: "{}")
        self.assertEqual(sum(rep["applied"].values()), 0)
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertEqual(items, [])

    def test_feedback_is_read_first_and_inputs_redacted(self) -> None:
        self.init()
        (self.kdir / ZH_FEEDBACK).write_text("# 反馈\n- reason: tool tinkering is not cognition\n", encoding="utf-8")
        seen = {}

        def llm(system: str, user: str) -> str:
            seen["user"] = user
            seen["system"] = system
            return json.dumps({"hypothesis_add": []})
        K.extract(end="2026-12-25", days=14, repo_root=self.root, llm=llm)
        u = seen["user"]
        self.assertLess(u.index("tool tinkering is not cognition"), u.index("## Period"))
        self.assertNotIn("RECORD_NOISE", u)
        self.assertNotIn("13800138000", u)
        self.assertIn("[redacted]", u)
        self.assertIn("Four hard admission gates", seen["system"])
        self.assertIn("Self-evolution lens", seen["system"])

    def test_formal_add_requires_four_elements_and_one_judgment(self) -> None:
        self.init()

        def llm(s: str, u: str) -> str:
            return json.dumps({"formal_add": [
                {"title": "Review beats rereading", "judgment": "Retrieval practice beats rereading.",
                 "premises": "For durable recall.", "boundary": "Not for immediate skill acquisition.",
                 "sources": [self.c("u-a")]},
                {"title": "Bundled", "judgment": "Two ideas at once.",
                 "premises": "", "boundary": "Only one event.", "sources": [self.c("u-a")]},
                {"title": "No source", "judgment": "J", "premises": "P", "boundary": "B", "sources": ["nope#x"]},
            ]})
        rep = K.extract(end="2026-12-25", days=14, repo_root=self.root, llm=llm)
        self.assertEqual(rep["applied"]["formal_add"], 1)
        self.assertEqual(len(rep["skipped"]), 2)
        pages = S.list_pages(self.kdir, "zh")
        self.assertEqual(len(pages), 1)
        self.assertIn("Retrieval practice beats rereading.", pages[0]["body"])
        self.assertIn("核心判断", pages[0]["body"])
        self.assertEqual(pages[0]["meta"]["sources"], [self.c("u-a")])

    def test_hypothesis_add_drop_promote_and_remove(self) -> None:
        self.init()
        S.capture_thought(coordinate=self.c("u-a"), repo_root=self.root)
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        iid = items[0]["id"]

        def llm1(s: str, u: str) -> str:
            return json.dumps({
                "hypothesis_add": [
                    {"text": "durable insight", "sources": [self.c("u-c")]},
                    {"text": "contact phone 13700137000", "sources": [self.c("u-e")]},
                    {"text": "no source", "sources": ["nope#x"]},
                ],
            })
        rep = K.extract(end="2026-12-25", days=14, repo_root=self.root, llm=llm1)
        self.assertEqual(rep["applied"]["hypothesis_add"], 1)
        self.assertEqual(len(rep["skipped"]), 2)
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertIn("durable insight", [it["body"] for it in items])
        self.assertEqual(len(items), 2)

        S.capture_thought(coordinate=self.c("u-c"), repo_root=self.root)
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        target = [it for it in items if it["sources"] == [self.c("u-c")]][0]["id"]

        def llm2(s: str, u: str) -> str:
            return json.dumps({"promote": [{
                "hypothesis_ids": [target], "title": "Spaced review",
                "judgment": "Review beats rereading.", "premises": "Durable recall in study.",
                "boundary": "Not for last-minute cramming.", "sources": [],
            }]})
        rep2 = K.extract(end="2026-12-25", days=14, repo_root=self.root, llm=llm2)
        self.assertEqual(rep2["applied"]["promote"], 1)
        self.assertIn("正式认知/Spaced-review.md", rep2["details"]["promote"][0]["page"])
        _h, left = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertNotIn(target, [it["id"] for it in left])

        page = self.formal / "Spaced-review.md"
        text = page.read_text(encoding="utf-8")

        def llm3(s: str, u: str) -> str:
            return json.dumps({"revise": [{
                "page": "正式认知/Spaced-review.md", "previously": "review beats rereading",
                "reason": "new evidence", "now": "retrieval practice beats review",
                "sources": [self.c("u-c")],
            }]})
        rep3 = K.extract(end="2026-12-25", days=14, repo_root=self.root, llm=llm3)
        self.assertEqual(rep3["applied"]["revise"], 1)
        text = page.read_text(encoding="utf-8")
        self.assertIn("## 认知演进", text)
        self.assertIn("曾认为 review beats rereading", text)
        self.assertIn("retrieval practice beats review", text)

        fb = self.kdir / ZH_FEEDBACK
        with self.assertRaises(S.KnowledgeError):
            K.remove_item(iid, " ", repo_root=self.root)
        out = K.remove_item(iid, "tool tinkering, not cognition", repo_root=self.root)
        self.assertEqual(out["status"], "removed")
        self.assertIn("tool tinkering, not cognition", fb.read_text(encoding="utf-8"))
        self.assertIn(iid, fb.read_text(encoding="utf-8"))

    def test_drop_records_reason_and_no_age_expiry(self) -> None:
        self.init()
        rep0 = S.capture_thought("half-formed idea", repo_root=self.root)
        iid = rep0["id"]
        # Old hypotheses are never dropped by age alone: an empty model reply keeps them.
        K.extract(full_backfill=True, from_date="2026-12-24", to_date="2026-12-25", repo_root=self.root,
                  llm=lambda s, u: "{}")
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertEqual([it["id"] for it in items], [iid])
        rep = K.extract(full_backfill=True, from_date="2026-12-24", to_date="2026-12-25", repo_root=self.root,
                        llm=lambda s, u: json.dumps({"hypothesis_drop": [
                            {"id": iid, "reason": "falsified by counterexample"}]}))
        self.assertEqual(rep["applied"]["hypothesis_drop"], 1)
        _h, items = S.parse_items((self.kdir / ZH_POOL).read_text(encoding="utf-8"))
        self.assertEqual(items, [])
        self.assertIn("falsified by counterexample", (self.kdir / ZH_FEEDBACK).read_text(encoding="utf-8"))

    def test_bad_model_output_raises(self) -> None:
        self.init()
        with self.assertRaises(S.KnowledgeError):
            K.extract(end="2026-12-25", repo_root=self.root, llm=lambda s, u: "no json")


if __name__ == "__main__":
    unittest.main()
