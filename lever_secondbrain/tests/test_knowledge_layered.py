#!/usr/bin/env python3
"""Offline tests for Personal Cognition extraction (direct 01-memory input, map-reduce)."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge import store as S

REPO = Path(__file__).resolve().parents[2]


class LayeredExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir()
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.kdir = self.root / "vault" / "02-spaces" / "cognition"
        self.state = self.root / "vault" / "02-spaces" / "state"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def add_entry(self, date: str, text: str, role: str = "user", eid: str | None = None) -> str:
        ts = dt.datetime.fromisoformat(date + "T09:00:00")
        entry_id = eid or (role + "-" + date + "-" + str(len(text)))
        append_entry(CaptureEntry(timestamp=ts, source="agent-x", role=role, content=text,  # type: ignore[arg-type]
                                  kind="dialogue", entry_id=entry_id), repo_root=self.root)
        for hit in S.all_memory(self.root, None):
            if hit.entry_id == entry_id:
                return hit.coordinate
        raise KeyError(entry_id)

    def write_view_digest(self, date: str, text: str) -> None:
        d = self.state / "daily"
        d.mkdir(parents=True, exist_ok=True)
        (d / (date + ".md")).write_text(text, encoding="utf-8")

    def test_reads_raw_01_directly_and_ignores_derived_views(self) -> None:
        coord = self.add_entry("2026-12-25", "RAW_LAYER01_MARKER durable thought")
        self.write_view_digest("2026-12-25", "# Daily digest\n\nDIGEST_MARKER cites `" + coord + "`.\n")
        prompts: list[tuple[str, str]] = []

        def llm(system: str, user: str) -> str:
            prompts.append((system, user))
            return "{}"

        rep = K.extract(full_backfill=True, from_date="2026-12-25", to_date="2026-12-25",
                        repo_root=self.root, llm=llm)
        self.assertEqual(len(prompts), 1)
        system, user = prompts[0]
        self.assertIn("RAW_LAYER01_MARKER", user)
        self.assertNotIn("DIGEST_MARKER", user)
        self.assertIn("Layer 02 daily digest", system)
        self.assertIn("01-memory direct", user)
        self.assertEqual(rep["entries_used"], 1)
        self.assertEqual(rep["chunk_count"], 1)
        self.assertEqual(rep["planned_model_calls"], 1)
        self.assertEqual(rep["role_counts"], {"user": 1})

    def test_record_role_is_skipped_and_kept_out_of_counts(self) -> None:
        self.add_entry("2026-12-24", "RECORD_NOISE_PROGRESS", role="record", eid="r-1")
        self.add_entry("2026-12-24", "note thought", role="note", eid="n-1")
        seen = {}

        def llm(system: str, user: str) -> str:
            seen["user"] = user
            return "{}"

        rep = K.extract(full_backfill=True, from_date="2026-12-24", to_date="2026-12-24", repo_root=self.root, llm=llm)
        self.assertNotIn("RECORD_NOISE_PROGRESS", seen["user"])
        self.assertIn("note thought", seen["user"])
        self.assertEqual(rep["entries_used"], 1)
        self.assertEqual(rep["role_counts"], {"record": 1, "note": 1})

    def test_backticked_source_coordinates_are_accepted(self) -> None:
        coord = self.add_entry("2026-12-23", "source coordinate validation thought")

        def llm(system: str, user: str) -> str:
            return json.dumps({"hypothesis_add": [
                {"text": "backtick source works", "sources": [" `" + coord + "` "]},
            ]})

        rep = K.extract(full_backfill=True, from_date="2026-12-23", to_date="2026-12-23",
                        repo_root=self.root, llm=llm)
        self.assertEqual(rep["applied"]["hypothesis_add"], 1)
        self.assertEqual(rep["skipped"], [])

    def test_map_reduce_chunks_and_budget(self) -> None:
        coords = []
        for offset, date in enumerate(["2026-12-20", "2026-12-21", "2026-12-22",
                                       "2026-12-23", "2026-12-24"]):
            marker = "DAY_" + str(offset) + "_"
            text = marker + ("durable detail " * 60)
            coords.append(self.add_entry(date, text, eid="u-" + str(offset)))
        budget = 6000
        calls: list[tuple[str, str]] = []

        def llm(system: str, user: str) -> str:
            calls.append((system, user))
            if "You are the MAP pass" in system:
                if len([c for c in calls if "You are the MAP pass" in c[0]]) == 1:
                    return json.dumps({"candidates": [{
                        "kind": "hypothesis", "title": "", "judgment": "",
                        "premises": "", "boundary": "", "text": "CANDIDATE_FROM_MAP",
                        "sources": [coords[0]], "existing": "",
                    }]})
                return json.dumps({"candidates": []})
            self.assertIn("CANDIDATE_FROM_MAP", user)
            return json.dumps({"hypothesis_add": [{
                "text": "Durable item from map candidate", "sources": [coords[0]],
            }]})

        rep = K.extract(full_backfill=True, from_date="2026-12-20", to_date="2026-12-24",
                        max_chunk_chars=budget, repo_root=self.root, llm=llm)
        map_calls = [c for c in calls if "You are the MAP pass" in c[0]]
        reduce_calls = [c for c in calls if "You are the MAP pass" not in c[0]]
        self.assertEqual(rep["mode"], "map-reduce")
        self.assertGreaterEqual(rep["chunk_count"], 2)
        self.assertEqual(len(map_calls), rep["chunk_count"])
        self.assertEqual(len(reduce_calls), 1)
        self.assertEqual(rep["planned_model_calls"], rep["chunk_count"] + 1)
        self.assertEqual(len(calls), rep["chunk_count"] + 1)
        for system, user in calls:
            self.assertLessEqual(len(system) + len(user), budget)
        self.assertTrue(rep["all_chunks_within_budget"])
        self.assertLessEqual(rep["reduce_prompt_chars"], budget)
        self.assertEqual(rep["applied"]["hypothesis_add"], 1)
        _h, items = S.parse_items(S.read(S.incubator_path(self.kdir, "en")))
        self.assertEqual([it["body"] for it in items], ["Durable item from map candidate"])

    def test_invalid_map_json_raises_before_applying(self) -> None:
        for offset, date in enumerate(["2026-12-20", "2026-12-21", "2026-12-22"]):
            self.add_entry(date, "long text " * 150, eid="bad-" + str(offset))
        S.init_layout(self.root)
        before = S.read(S.incubator_path(self.kdir, "en"))

        def llm(system: str, user: str) -> str:
            return "not json"

        with self.assertRaises(S.KnowledgeError):
            K.extract(full_backfill=True, from_date="2026-12-20", to_date="2026-12-22",
                      max_chunk_chars=3200, repo_root=self.root, llm=llm)
        self.assertEqual(S.read(S.incubator_path(self.kdir, "en")), before)

    def test_dry_run_reports_stats_and_writes_nothing(self) -> None:
        self.add_entry("2026-12-22", "fallback day")
        rep = K.extract(full_backfill=True, from_date="2026-12-22", to_date="2026-12-24",
                        repo_root=self.root, dry_run=True)
        self.assertTrue(rep["dry_run"])
        self.assertFalse(self.kdir.exists())
        self.assertEqual(rep["period"], ["2026-12-22", "2026-12-24"])
        self.assertEqual(rep["entries_used"], 1)
        self.assertGreaterEqual(rep["chunk_count"], 1)
        self.assertIsInstance(rep["chunk_prompt_chars"], list)
        self.assertEqual(len(rep["chunk_prompt_chars"]), rep["chunk_count"])
        self.assertEqual(rep["max_chunk_prompt_chars"], max(rep["chunk_prompt_chars"]))
        self.assertEqual(rep["max_chunk_chars"], K.DEFAULT_MAX_CHUNK_CHARS)
        self.assertTrue(rep["all_chunks_within_budget"])
        self.assertEqual(rep["planned_model_calls"], 1)
        self.assertIn("quality_model", rep)
        self.assertFalse(self.kdir.exists())

    def test_prompts_carry_hard_gates_no_ttl_one_judgment(self) -> None:
        S.init_layout(self.root)
        coord = self.add_entry("2026-12-22", "a durable judgment")
        seen: list[tuple[str, str]] = []

        def llm(system: str, user: str) -> str:
            seen.append((system, user))
            return json.dumps({})

        K.extract(full_backfill=True, from_date="2026-12-22", to_date="2026-12-22", repo_root=self.root, llm=llm)
        self.assertEqual(len(seen), 1)
        system, user = seen[0]
        for needle in ("Four hard admission gates", "User attribution:", "Event-independence:",
                       "Non-safeguard separation:", "Falsifiability:",
                       "STRICTLY one core judgment per formal page",
                       "Quality bar, 0..N items, no quota",
                       "There is NO fixed 30-day expiry or TTL",
                       "Self-evolution lens (doubt, critique, analysis, empirical check)"):
            self.assertIn(needle, system)
        self.assertIn("## Exclusion feedback", user)
        self.assertIn("## Current hypothesis pool", user)
        self.assertIn("## Current formal cognition pages (one core judgment per page)", user)
        self.assertIn("Never list the same item in both promote and hypothesis_add", user)
        self.assertIn(coord, user)
        for needle in ("Four hard admission gates", "0..N", "NO fixed 30-day expiry"):
            self.assertIn(needle, K._map_system())

    def test_matured_hypothesis_promoted_and_immature_stays(self) -> None:
        S.init_layout(self.root)
        mature = self.add_entry("2026-12-21", "mature judgment source")
        hypo = self.add_entry("2026-12-22", "hypothesis source")
        ipath = S.incubator_path(self.kdir, "en")
        header, items = S.parse_items(S.read(ipath))
        items += [
            {"id": "k-mature", "captured": "2026-12-21", "via": "weekly-extraction",
             "sources": [mature], "body": "Acceptance must be checked per stage."},
            {"id": "k-hypo", "captured": "2026-12-22", "via": "weekly-extraction",
             "sources": [hypo], "body": "Maybe spacing helps? Not yet tested."},
        ]
        S.atomic_write(ipath, S.render_items(header, items))

        def llm(system: str, user: str) -> str:
            self.assertIn("k-mature", user)
            self.assertIn("k-hypo", user)
            return json.dumps({"promote": [{
                "hypothesis_ids": ["k-mature"], "title": "Stage acceptance",
                "judgment": "Acceptance must be checked per stage.",
                "premises": "Any multi-stage delivery pipeline.",
                "boundary": "Single-step trivial changes.", "sources": [],
            }]})

        rep = K.extract(full_backfill=True, from_date="2026-12-21", to_date="2026-12-22", repo_root=self.root, llm=llm)
        self.assertEqual(rep["applied"]["promote"], 1)
        self.assertEqual(rep["skipped"], [])
        pages = S.list_pages(self.kdir, "en")
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0]["path"], "formal/Stage-acceptance.md")
        self.assertIn(mature, pages[0]["meta"].get("sources", []))
        _h, left = S.parse_items(S.read(ipath))
        self.assertEqual([it["id"] for it in left], ["k-hypo"])

    def test_batched_extraction_cursor_and_resume(self) -> None:
        coord = self.add_entry("2026-12-21", "batched judgment source")
        calls: list[str] = []

        def llm(system: str, user: str) -> str:
            calls.append(user)
            return json.dumps({"hypothesis_add": [{
                "text": "Batched extraction persists progress.", "sources": [coord],
            }]})

        rep = K.extract(full_backfill=True, from_date="2026-12-20", to_date="2026-12-25", batch_days=3,
                        repo_root=self.root, llm=llm)
        self.assertEqual(rep["mode"], "batched")
        self.assertEqual([b["status"] for b in rep["batches"]], ["done", "empty"])
        self.assertEqual(rep["applied_total"]["hypothesis_add"], 1)
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.root / K.CURSOR_REL).is_file())

        def should_not_run(system: str, user: str) -> str:
            raise AssertionError("resume re-ran a completed window")

        again = K.extract(full_backfill=True, from_date="2026-12-20", to_date="2026-12-25", batch_days=3,
                          resume=True, repo_root=self.root, llm=should_not_run)
        self.assertEqual([b["status"] for b in again["batches"]],
                         ["skipped_done", "skipped_done"])
        self.assertEqual(again["applied_total"]["hypothesis_add"], 0)

    def test_conflicting_evidence_revises_existing_page_with_trail(self) -> None:
        S.init_layout(self.root)
        old = self.add_entry("2026-12-21", "old view source")
        new = self.add_entry("2026-12-22", "counterexample source")
        page = self.kdir / "formal" / "Old-view.md"
        S.atomic_write(page, S.render_page({"sources": [old]}, "# Old view\n\nOld conclusion.\n"))

        def llm(system: str, user: str) -> str:
            self.assertIn("formal/Old-view.md", user)
            return json.dumps({"revise": [{
                "page": "formal/Old-view.md", "previously": "Old conclusion.",
                "reason": "counterexample in the period", "now": "Revised conclusion.",
                "sources": [new],
            }]})

        rep = K.extract(full_backfill=True, from_date="2026-12-21", to_date="2026-12-22", repo_root=self.root, llm=llm)
        self.assertEqual(rep["applied"]["revise"], 1)
        text = page.read_text(encoding="utf-8")
        self.assertIn("## Revision trail", text)
        self.assertIn("Previously held Old conclusion.", text)
        self.assertIn("Revised conclusion.", text)
        self.assertEqual(len(S.list_pages(self.kdir, "en")), 1)
        meta, _body = S.parse_page(text)
        self.assertIn(new, meta["sources"])


if __name__ == "__main__":
    unittest.main()
