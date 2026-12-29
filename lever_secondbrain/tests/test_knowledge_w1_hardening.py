#!/usr/bin/env python3
"""Comprehensive Wave 1 hardening tests for lever_secondbrain/knowledge.

Covers:
  1. Large-vault (>150k context) 60k prompt-budget stress test (MAP compact catalog + REDUCE Top-K recall)
  2. `import` exclusion from cognition extraction while preserving 01-memory untouched
  3. Two-track `assistant` projection (adjacent `assistant_context` bounded to 400 chars, isolated skipped)
  4. Code-layer primary-source attribution gate (`user`/`note` required for formal_add/hypothesis_add/promote/revise)
  5. `prepare` <-> `apply_prepared` fingerprint consistency with late `import`/`record`/`assistant` vs `user`/`note`
  6. Atomic `revise` head+tail sync (ZH/EN, existing/new trail, partial/full field update, topics/related preservation, legacy fallback)
  7. Low-frequency `consolidate` read-only MOC generation and duplicate/conflict candidate detection

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.writer import CaptureEntry, append_entries, append_entry
from lever_secondbrain.knowledge import consolidate as C
from lever_secondbrain.knowledge import extract as K
from lever_secondbrain.knowledge import store as S

REPO = Path(__file__).resolve().parents[2]


def run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )


class Wave1KnowledgeHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.kdir = self.root / "vault" / "02-spaces" / "cognition"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _add(
        self,
        ts: dt.datetime,
        text: str,
        *,
        role: str = "user",
        eid: str,
        session: str | None = None,
        source: str = "agent-x",
        kind: str = "dialogue",
    ) -> str:
        append_entry(
            CaptureEntry(
                timestamp=ts,
                source=source,
                role=role,  # type: ignore[arg-type]
                content=text,
                kind=kind,  # type: ignore[arg-type]
                entry_id=eid,
                session=session,
            ),
            repo_root=self.root,
        )
        for hit in S.all_memory(self.root, None):
            if hit.entry_id == eid:
                return hit.coordinate
        raise KeyError(eid)

    def _snapshot_01_memory(self) -> dict[str, bytes]:
        mdir = self.root / "vault" / "01-memory"
        if not mdir.is_dir():
            return {}
        return {str(p.relative_to(mdir)): p.read_bytes() for p in sorted(mdir.rglob("*.md"))}

    # ------------------------------------------------------------------ 1. 60k stress test
    def test_large_vault_over_150k_context_stays_within_60k_budget_and_recalls_relevant_pages(self) -> None:
        S.init_layout(self.root, lang="en")
        fdir = S.formal_dir(self.kdir, "en")
        coord_seed = self._add(dt.datetime(2026, 12, 10, 9, 0), "baseline seed", eid="seed-0")

        # Seed 65 formal pages (~1,800 chars each => ~117k chars) + 3 target pages with distinctive terms.
        filler_body = ("Detailed operational rationale and empirical notes across many cycles. " * 22).strip()
        for idx in range(65):
            if idx == 10:
                title = "Diagnostic checklist sequencing"
                judgment = "Order triage checklists by fatal risk before convenience."
                premises = "High-acuity incident screening under time pressure with triage checklists."
                boundary = "Routine non-urgent administrative follow-ups where fatal risk is absent."
                topics = ["incident", "triage"]
            elif idx == 25:
                title = "Cache invalidation discipline"
                judgment = "Invalidate derived caches atomically whenever source truth changes."
                premises = "Read-only derived views backed by append-only memory logs."
                boundary = "Ephemeral scratch buffers discarded after one request."
                topics = ["architecture"]
            else:
                title = f"Synthetic principle {idx:03d}"
                judgment = f"Synthetic core judgment number {idx:03d} on general craft."
                premises = f"Premises {idx:03d}: " + filler_body[:700]
                boundary = f"Boundary {idx:03d}: " + filler_body[:700]
                topics = []
            meta: dict = {"sources": [coord_seed], "created": "2026-12-10", "maturity": "formal"}
            if topics:
                meta["topics"] = topics
            page_path = fdir / f"{S.slug(title)}.md"
            S.atomic_write(page_path, S.render_page(meta, S.page_body(title, judgment, premises, boundary, [coord_seed], "en")))

        # Seed 110 hypothesis pool items (~450 chars each => ~50k chars).
        ipath = S.incubator_path(self.kdir, "en")
        header, _ = S.parse_items(S.read(ipath))
        hypos = [
            {
                "id": f"h-20261210-{idx:04d}",
                "captured": "2026-12-10",
                "via": "extraction",
                "sources": [coord_seed],
                "body": f"Hypothesis item {idx:04d}: " + ("tentative observation about workflow ergonomics " * 9),
            }
            for idx in range(110)
        ]
        S.atomic_write(ipath, S.render_items(header, hypos))

        # Seed ~2,500 chars of exclusion feedback.
        fpath = S.feedback_path(self.kdir, "en")
        S.atomic_write(
            fpath,
            "# Extraction Feedback\n\n" + "\n".join(
                f"- 2026-12-10 removed hypothesis `h-old-{i}`\n  - reason: generic tool chatter {i}"
                for i in range(30)
            ) + "\n",
        )

        # Verify raw context truly exceeds 150,000 chars (way over 60k budget).
        raw_formal_chars = sum(len(p["body"]) for p in S.list_pages(self.kdir, "en"))
        raw_hypo_chars = len(S.read(ipath))
        self.assertGreater(raw_formal_chars + raw_hypo_chars, 150000)

        # Seed 15 primary user entries over 5 days mentioning triage checklists and cache invalidation.
        coords = []
        for idx in range(15):
            day = 20 + (idx % 5)
            text = (
                f"USER_NOTE_{idx:02d}: During incident triage checklists we must order by fatal risk first, "
                "and invalidate derived caches atomically whenever append-only logs advance. "
                + ("supporting empirical reflection " * 20)
            )
            coords.append(self._add(dt.datetime(2026, 12, day, 9, idx), text, eid=f"u-{idx:02d}"))

        # 1a. prepare_extraction at default 60000 budget succeeds cleanly.
        out_dir = self.base / "stress_prep"
        manifest = K.prepare_extraction(
            from_date="2026-12-20",
            to_date="2026-12-24",
            out_dir=out_dir,
            max_chunk_chars=60000,
            full_backfill=True,
            repo_root=self.root,
        )
        self.assertEqual(manifest["entries_dropped"], 0)
        self.assertEqual(manifest["entries_used"], 15)
        self.assertTrue(manifest["all_chunks_within_budget"])
        self.assertLessEqual(manifest["max_chunk_prompt_chars"], 60000)
        self.assertGreaterEqual(manifest["chunk_count"], 1)

        # Verify MAP prompts exclude full hypothesis pool and full 4000-char bodies.
        map_sys = (out_dir / manifest["prompts"]["map_system"]).read_text(encoding="utf-8")
        for rel in manifest["prompts"]["map_users"]:
            map_user = (out_dir / rel).read_text(encoding="utf-8")
            self.assertLessEqual(len(map_sys) + len(map_user), 60000)
            self.assertIn("## Exclusion feedback", map_user)
            self.assertIn("compact catalog", map_user)
            self.assertNotIn("h-20261210-0050", map_user)

        # Verify REDUCE template is within budget AND recalls the two relevant formal pages in full text.
        red_sys = (out_dir / manifest["prompts"]["reduce_system"]).read_text(encoding="utf-8")
        red_tpl = (out_dir / manifest["prompts"]["reduce_template"]).read_text(encoding="utf-8")
        self.assertLess(len(red_sys) + len(red_tpl), 60000)
        self.assertIn("## Recalled formal cognition pages (full text by relevance)", red_tpl)
        self.assertIn("Diagnostic-checklist-sequencing.md", red_tpl)
        self.assertIn("Cache-invalidation-discipline.md", red_tpl)
        self.assertIn("High-acuity incident screening under time pressure", red_tpl)
        self.assertIn("formal/Diagnostic-checklist-sequencing.md", manifest["context_stats"]["recalled_paths"])
        self.assertIn("formal/Cache-invalidation-discipline.md", manifest["context_stats"]["recalled_paths"])

        # 1b. extract --dry-run and full mocked extract at 60000 also pass strictly within budget.
        dry = K.extract(
            from_date="2026-12-20",
            to_date="2026-12-24",
            max_chunk_chars=60000,
            full_backfill=True,
            repo_root=self.root,
            dry_run=True,
        )
        self.assertTrue(dry["all_chunks_within_budget"])
        self.assertEqual(dry["entries_dropped"], 0)
        self.assertLessEqual(dry["max_chunk_prompt_chars"], 60000)

        seen_prompts: list[tuple[str, str]] = []

        def llm(system: str, user: str) -> str:
            seen_prompts.append((system, user))
            self.assertLessEqual(len(system) + len(user), 60000)
            if "You are the MAP pass" in system:
                return json.dumps({
                    "candidates": [{
                        "kind": "hypothesis",
                        "text": "Order triage checklists by fatal risk before convenience",
                        "sources": [coords[0]],
                        "existing": "formal/Diagnostic-checklist-sequencing.md",
                    }]
                })
            # In REDUCE pass, explicitly named page must be recalled in full text.
            self.assertIn("High-acuity incident screening under time pressure", user)
            return "{}"

        rep = K.extract(
            from_date="2026-12-20",
            to_date="2026-12-24",
            max_chunk_chars=60000,
            full_backfill=True,
            repo_root=self.root,
            llm=llm,
        )
        self.assertEqual(rep["entries_dropped"], 0)
        self.assertTrue(rep["all_chunks_within_budget"])
        self.assertGreaterEqual(len(seen_prompts), 1)

    # ------------------------------------------------------------------ 2 & 3. import exclusion & assistant split
    def test_import_excluded_and_assistant_projected_as_bounded_adjacent_context_without_mutating_01(self) -> None:
        self.assertEqual(S.SOURCE_ROLES, {"user", "assistant", "note"})
        self.assertEqual(S.PRIMARY_ROLES, {"user", "note"})
        self.assertNotIn("import", S.SOURCE_ROLES)

        long_user = "USER_PRIMARY_LONG " + ("U" * 2300)
        long_asst_mid2 = "ASST_ADJACENT_BEFORE_USER2 " + ("A" * 1000)
        self._add(dt.datetime(2026, 12, 20, 9, 0), long_user, role="user", eid="u-1", session="s-main")
        self._add(dt.datetime(2026, 12, 20, 9, 1), "ASST_NON_ADJ_FIRST", role="assistant", eid="a-mid-1", session="s-main")
        self._add(dt.datetime(2026, 12, 20, 9, 2), long_asst_mid2, role="assistant", eid="a-mid-2", session="s-main")
        self._add(dt.datetime(2026, 12, 20, 9, 3), "USER_REPLY_2 agrees with direction", role="user", eid="u-2", session="s-main")
        self._add(dt.datetime(2026, 12, 20, 9, 4), "ASST_TRAILING_AFTER_LAST_USER", role="assistant", eid="a-tail", session="s-main")
        self._add(dt.datetime(2026, 12, 20, 10, 0), "ASST_ISOLATED_SESSION", role="assistant", eid="a-solo", session="s-solo")
        self._add(dt.datetime(2026, 12, 20, 11, 0), "EXTERNAL_CLIPPED_IMPORT_ARTICLE", role="import", eid="imp-1")
        self._add(dt.datetime(2026, 12, 20, 11, 5), "USER_QUICK_NOTE_THOUGHT", role="note", eid="n-1", kind="note")
        self._add(dt.datetime(2026, 12, 20, 11, 10), "RECORD_STATUS_PING", role="record", eid="rec-1")

        before_01 = self._snapshot_01_memory()
        days, counts, stats = K.collect_period("2026-12-20", "2026-12-20", self.root, None)
        after_01 = self._snapshot_01_memory()
        self.assertEqual(before_01, after_01)

        self.assertEqual(counts, {"user": 2, "assistant": 4, "import": 1, "note": 1, "record": 1})
        self.assertEqual(stats["entries_dropped"], 0)
        self.assertEqual(stats["primary_entries"], 3)
        self.assertEqual(stats["assistant_context_entries"], 1)
        self.assertEqual(stats["assistant_skipped_entries"], 3)
        self.assertEqual(stats["import_skipped_entries"], 1)
        self.assertEqual(stats["entries_used"], 4)

        entries = days[0]["entries"]
        by_eid = {e["entry_id"]: e for e in entries}
        self.assertEqual(set(by_eid.keys()), {"u-1", "a-mid-2", "u-2", "n-1"})
        self.assertEqual(by_eid["u-1"]["role"], "user")
        self.assertEqual(by_eid["n-1"]["role"], "note")
        self.assertEqual(by_eid["a-mid-2"]["role"], "assistant_context")
        self.assertTrue(by_eid["u-1"]["content"].endswith(" [...]"))
        self.assertLessEqual(len(by_eid["u-1"]["content"]), S.MAX_ENTRY_CHARS + 6)
        self.assertTrue(by_eid["a-mid-2"]["content"].endswith(" [...]"))
        self.assertLessEqual(len(by_eid["a-mid-2"]["content"]), S.MAX_ASSISTANT_CONTEXT_CHARS + 6)

        rendered = days[0]["text"]
        self.assertNotIn("EXTERNAL_CLIPPED_IMPORT_ARTICLE", rendered)
        self.assertNotIn("ASST_NON_ADJ_FIRST", rendered)
        self.assertNotIn("ASST_TRAILING_AFTER_LAST_USER", rendered)
        self.assertNotIn("ASST_ISOLATED_SESSION", rendered)
        self.assertNotIn("RECORD_STATUS_PING", rendered)

    # ------------------------------------------------------------------ 4. Code-layer attribution hard gate
    def test_code_layer_attribution_gate_rejects_non_primary_sources_across_all_actions(self) -> None:
        S.init_layout(self.root, lang="en")
        c_user = self._add(dt.datetime(2026, 12, 20, 9, 0), "user judgment", role="user", eid="u-1", session="s1")
        c_note = self._add(dt.datetime(2026, 12, 20, 9, 1), "note judgment", role="note", eid="n-1", kind="note")
        c_asst = self._add(dt.datetime(2026, 12, 20, 9, 2), "assistant reply", role="assistant", eid="a-1", session="s1")
        c_imp = self._add(dt.datetime(2026, 12, 20, 9, 3), "imported essay", role="import", eid="imp-1")
        c_rec = self._add(dt.datetime(2026, 12, 20, 9, 4), "record log", role="record", eid="rec-1")

        # Seed an existing formal page for revise tests.
        fdir = S.formal_dir(self.kdir, "en")
        existing_page = fdir / "Existing-page.md"
        S.atomic_write(
            existing_page,
            S.render_page(
                {"sources": [c_user], "created": "2026-12-20", "maturity": "formal"},
                S.page_body("Existing page", "Initial view.", "Initial premises.", "Initial boundary.", [c_user], "en"),
            ),
        )

        # Seed two hypotheses: one backed ONLY by an assistant coordinate, one backed by user.
        ipath = S.incubator_path(self.kdir, "en")
        header, _ = S.parse_items(S.read(ipath))
        S.atomic_write(
            ipath,
            S.render_items(header, [
                {"id": "h-asst-only", "captured": "2026-12-19", "via": "legacy", "sources": [c_asst], "body": "Model claim"},
                {"id": "h-asst-rescue", "captured": "2026-12-19", "via": "legacy", "sources": [c_asst], "body": "Confirmed by user later"},
            ]),
        )

        known = K._known_sources(self.root, None)
        payload = {
            "formal_add": [
                {"title": "From assistant only", "judgment": "J1", "premises": "P1", "boundary": "B1", "sources": [c_asst]},
                {"title": "From import only", "judgment": "J2", "premises": "P2", "boundary": "B2", "sources": [c_imp]},
                {"title": "From record only", "judgment": "J3", "premises": "P3", "boundary": "B3", "sources": [c_rec]},
                {"title": "From user plus context", "judgment": "J4", "premises": "P4", "boundary": "B4", "sources": [c_user, c_asst]},
                {"title": "From note", "judgment": "J5", "premises": "P5", "boundary": "B5", "sources": [c_note]},
            ],
            "hypothesis_add": [
                {"text": "assistant only hypo", "sources": [c_asst]},
                {"text": "import only hypo", "sources": [c_imp]},
                {"text": "note backed hypo", "sources": [c_note]},
            ],
            "hypothesis_drop": [],
            "promote": [
                {
                    "hypothesis_ids": ["h-asst-only"],
                    "title": "Blocked promote",
                    "judgment": "JP1",
                    "premises": "PP1",
                    "boundary": "BP1",
                    "sources": [c_asst],
                },
                {
                    "hypothesis_ids": ["h-asst-rescue"],
                    "title": "Rescued promote",
                    "judgment": "JP2",
                    "premises": "PP2",
                    "boundary": "BP2",
                    "sources": [c_user],
                },
            ],
            "revise": [
                {"page": "formal/Existing-page.md", "previously": "Initial view.", "reason": "no source", "now": "Bad1", "sources": []},
                {"page": "formal/Existing-page.md", "previously": "Initial view.", "reason": "asst only", "now": "Bad2", "sources": [c_asst]},
                {"page": "formal/Existing-page.md", "previously": "Initial view.", "reason": "imp only", "now": "Bad3", "sources": [c_imp]},
                {"page": "formal/Existing-page.md", "previously": "Initial view.", "reason": "user counterexample", "now": "Refined view.", "sources": [c_note]},
            ],
        }

        applied, skipped = K.apply_extraction(
            kdir=self.kdir,
            use_lang="en",
            root=self.root,
            vault=None,
            data=payload,
            last="2026-12-20",
            known=known,
        )
        self.assertEqual(len(applied["formal_add"]), 2)
        self.assertEqual(len(applied["hypothesis_add"]), 1)
        self.assertEqual(len(applied["promote"]), 1)
        self.assertEqual(len(applied["revise"]), 1)

        gate_skips = [s for s in skipped if s.get("reason") == "missing user/note primary source"]
        # 3 formal_add + 2 hypothesis_add + 1 promote + 3 revise = 9 attribution rejections
        self.assertEqual(len(gate_skips), 9)
        self.assertIn("Refined view.", existing_page.read_text(encoding="utf-8"))
        self.assertNotIn("Bad1", existing_page.read_text(encoding="utf-8"))
        self.assertNotIn("Bad2", existing_page.read_text(encoding="utf-8"))
        self.assertNotIn("Bad3", existing_page.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ 5. prepare -> apply consistency
    def test_prepare_apply_ignores_late_import_record_and_trailing_assistant_but_flags_late_user_note(self) -> None:
        self._add(dt.datetime(2026, 12, 20, 9, 0), "user turn 1", role="user", eid="u-1", session="s1")
        self._add(dt.datetime(2026, 12, 20, 9, 1), "asst context before u2", role="assistant", eid="a-1", session="s1")
        self._add(dt.datetime(2026, 12, 20, 9, 2), "user turn 2", role="user", eid="u-2", session="s1")
        self._add(dt.datetime(2026, 12, 20, 9, 3), "initial import", role="import", eid="imp-1")

        out_dir = self.base / "prep_sync"
        manifest = K.prepare_extraction(
            from_date="2026-12-20",
            to_date="2026-12-20",
            out_dir=out_dir,
            full_backfill=True,
            repo_root=self.root,
        )
        self.assertEqual(manifest["entries_used"], 3)
        self.assertEqual(manifest["primary_entries"], 2)
        self.assertEqual(manifest["assistant_context_entries"], 1)
        self.assertEqual(manifest["import_skipped_entries"], 1)

        # Late non-primary noise arrives after prepare: import, record, trailing assistant, isolated assistant.
        append_entries([
            CaptureEntry(timestamp=dt.datetime(2026, 12, 20, 12, 0), source="clipper", role="import", content="late article", kind="dialogue", entry_id="imp-late"),
            CaptureEntry(timestamp=dt.datetime(2026, 12, 20, 12, 1), source="agent-x", role="record", content="late status", kind="dialogue", entry_id="rec-late"),
            CaptureEntry(timestamp=dt.datetime(2026, 12, 20, 12, 2), source="agent-x", role="assistant", content="trailing reply", kind="dialogue", entry_id="a-late", session="s1"),
            CaptureEntry(timestamp=dt.datetime(2026, 12, 20, 12, 3), source="agent-x", role="assistant", content="isolated reply", kind="dialogue", entry_id="a-solo-late", session="s-other"),
        ], repo_root=self.root)

        res_file = out_dir / "result.json"
        res_file.write_text("{}", encoding="utf-8")
        rep_done = K.apply_prepared(
            from_date="2026-12-20",
            to_date="2026-12-20",
            input_path=res_file,
            repo_root=self.root,
        )
        self.assertEqual(rep_done["cursor_status"], "done")
        self.assertEqual(rep_done["entries_unprocessed"], 0)
        self.assertEqual(rep_done["entries_dropped"], 0)

        # Now a late primary `note` arrives -> MUST mark `partial`.
        self._add(dt.datetime(2026, 12, 20, 15, 0), "late primary note", role="note", eid="n-late", kind="note")
        rep_partial = K.apply_prepared(
            from_date="2026-12-20",
            to_date="2026-12-20",
            input_path=res_file,
            repo_root=self.root,
        )
        self.assertEqual(rep_partial["cursor_status"], "partial")
        self.assertEqual(rep_partial["entries_unprocessed"], 1)

    # ------------------------------------------------------------------ 6. Atomic revise sync + metadata
    def test_revise_atomically_syncs_head_and_tail_in_zh_and_en_preserving_trail_and_metadata(self) -> None:
        # 6a. Chinese page with existing revision trail, topics, and related metadata.
        c1 = self._add(dt.datetime(2026, 12, 18, 9, 0), "zh source 1", role="user", eid="zh-1")
        c2 = self._add(dt.datetime(2026, 12, 19, 9, 0), "zh source 2", role="user", eid="zh-2")
        c3 = self._add(dt.datetime(2026, 12, 20, 9, 0), "zh source 3", role="note", eid="zh-3", kind="note")

        zh_meta = {
            "sources": [c1],
            "created": "2026-12-18",
            "maturity": "formal",
            "topics": ["工程纪律", "质量门禁"],
            "related": ["02-上层空间/防呆与复盘/防呆检查单.md"],
        }
        zh_body = (
            S.page_body("先验收再扩展", "旧核心判断。", "旧前提条件。", "旧边界反例。", [c1], "zh")
            + "\n## 认知演进\n\n- 曾认为 最初版本 → 2026-12-18 因 初次复盘 修正为 旧核心判断。\n"
        )

        # Revise 1: only `now` supplied (no explicit judgment/premises/boundary).
        meta1, body1 = S.apply_page_revision(
            zh_meta,
            zh_body,
            previously="旧核心判断。",
            reason="小样本实测暴露盲区",
            now="新核心判断一。",
            lang="zh",
            date="2026-12-19",
            new_sources=[c2],
        )
        self.assertEqual(meta1["topics"], ["工程纪律", "质量门禁"])
        self.assertEqual(meta1["related"], ["02-上层空间/防呆与复盘/防呆检查单.md"])
        self.assertEqual(meta1["sources"], [c1, c2])
        self.assertIn("**核心判断**: 新核心判断一。", body1)
        self.assertIn("旧前提条件。", body1)
        self.assertIn("旧边界反例。", body1)
        self.assertEqual(body1.count("- 来源:"), 1)
        self.assertIn(f"`{c1}`, `{c2}`", body1)
        self.assertIn("曾认为 最初版本", body1)
        self.assertIn("曾认为 旧核心判断。 → 2026-12-19 因 小样本实测暴露盲区 修正为 新核心判断一。", body1)

        # Revise 2: explicit judgment + premises + boundary supplied.
        meta2, body2 = S.apply_page_revision(
            meta1,
            body1,
            previously="新核心判断一。",
            reason="生产回归验证边界收窄",
            now="小闭环跑通后再放量。",
            lang="zh",
            date="2026-12-20",
            judgment="先在单批次闭环验证保真，再放开并发。",
            premises="存在不可逆外部写入或长链数据清洗时。",
            boundary="纯本地只读查询脚本无需逐批灰度。",
            new_sources=[c3],
        )
        self.assertEqual(meta2["topics"], ["工程纪律", "质量门禁"])
        self.assertEqual(meta2["related"], ["02-上层空间/防呆与复盘/防呆检查单.md"])
        self.assertEqual(meta2["sources"], [c1, c2, c3])
        self.assertIn("**核心判断**: 先在单批次闭环验证保真，再放开并发。", body2)
        self.assertIn("存在不可逆外部写入或长链数据清洗时。", body2)
        self.assertNotIn("旧前提条件。", body2)
        self.assertIn("纯本地只读查询脚本无需逐批灰度。", body2)
        self.assertNotIn("旧边界反例。", body2)
        self.assertEqual(body2.count("- 来源:"), 1)
        self.assertIn(f"`{c1}`, `{c2}`, `{c3}`", body2)
        # All 3 historical revision lines intact!
        self.assertIn("曾认为 最初版本", body2)
        self.assertIn("曾认为 旧核心判断。", body2)
        self.assertIn("曾认为 新核心判断一。 → 2026-12-20 因 生产回归验证边界收窄 修正为 小闭环跑通后再放量。", body2)
        # Revision section stays at the bottom after sources line.
        self.assertLess(body2.index("- 来源:"), body2.index("## 认知演进"))

        # 6b. English page without existing revision trail.
        en_meta = {"sources": [c1], "topics": ["systems"], "related": ["02-spaces/safeguards/checklist.md"]}
        en_body = S.page_body("Small loops", "Old EN judgment.", "Old EN premises.", "Old EN boundary.", [c1], "en")
        en_meta2, en_body2 = S.apply_page_revision(
            en_meta,
            en_body,
            previously="Old EN judgment.",
            reason="empirical counterexample",
            now="New EN judgment.",
            lang="en",
            date="2026-12-20",
            premises="New EN premises.",
            boundary="New EN boundary.",
            new_sources=[c2],
        )
        self.assertEqual(en_meta2["topics"], ["systems"])
        self.assertEqual(en_meta2["related"], ["02-spaces/safeguards/checklist.md"])
        self.assertIn("**Core judgment**: New EN judgment.", en_body2)
        self.assertIn("New EN premises.", en_body2)
        self.assertIn("New EN boundary.", en_body2)
        self.assertEqual(en_body2.count("- Sources:"), 1)
        self.assertIn(f"`{c1}`, `{c2}`", en_body2)
        self.assertIn("## Revision trail", en_body2)
        self.assertLess(en_body2.index("- Sources:"), en_body2.index("## Revision trail"))

        # 6c. Non-standard legacy page falls back conservatively without losing original prose.
        legacy_body = "# Freeform Note\n\nCustom paragraph 1.\n\nCustom paragraph 2.\n"
        leg_meta, leg_body = S.apply_page_revision(
            {"sources": [c1], "topics": ["legacy"]},
            legacy_body,
            previously="Custom paragraph 1.",
            reason="refined",
            now="Updated takeaway.",
            lang="en",
            date="2026-12-20",
            new_sources=[c2],
        )
        self.assertEqual(leg_meta["topics"], ["legacy"])
        self.assertEqual(leg_meta["sources"], [c1, c2])
        self.assertIn("Custom paragraph 1.", leg_body)
        self.assertIn("Custom paragraph 2.", leg_body)
        self.assertIn("## Revision trail", leg_body)

    # ------------------------------------------------------------------ 7. consolidate MOC & candidates
    def test_consolidate_generates_read_only_moc_and_detects_duplicates_and_conflicts(self) -> None:
        S.init_layout(self.root, lang="en")
        fdir = S.formal_dir(self.kdir, "en")
        c1 = self._add(dt.datetime(2026, 12, 18, 9, 0), "src 1", role="user", eid="c-1")
        c2 = self._add(dt.datetime(2026, 12, 19, 9, 0), "src 2", role="user", eid="c-2")
        c3 = self._add(dt.datetime(2026, 12, 20, 9, 0), "src 3", role="user", eid="c-3")

        pages_spec = [
            (
                "Verify-before-scale.md",
                {"sources": [c1], "topics": ["engineering"], "related": ["02-spaces/safeguards/checklist.md"]},
                S.page_body(
                    "Verify before scale",
                    "Always verify a single small pipeline batch before scaling concurrency.",
                    "Data pipelines with external side effects.",
                    "Read-only exploratory queries.",
                    [c1],
                    "en",
                ),
            ),
            (
                "Small-batch-verification.md",
                {"sources": [c1, c2], "topics": ["engineering"]},
                S.page_body(
                    "Small batch verification",
                    "Verify a single small pipeline batch first before scaling concurrency.",
                    "Batch pipelines with external side effects.",
                    "Pure read-only queries.",
                    [c1, c2],
                    "en",
                ),
            ),
            (
                "Avoid-premature-automation.md",
                {"sources": [c2], "related": ["02-spaces/leverage/workflows.md"]},
                S.page_body(
                    "Avoid premature automation",
                    "Do not automate unstable ops workflow scripts before manual steps stabilize.",
                    "Early ops workflow iteration.",
                    "Deterministic stable nightly jobs.",
                    [c2],
                    "en",
                ),
            ),
            (
                "Automate-ops-workflows.md",
                {"sources": [c3]},
                S.page_body(
                    "Automate ops workflows",
                    "Automate ops workflow scripts early to save manual effort.",
                    "Repetitive ops workflow tasks.",
                    "One-off experiments.",
                    [c3],
                    "en",
                ),
            ),
        ]
        for fname, meta, body in pages_spec:
            S.atomic_write(fdir / fname, S.render_page(meta, body))

        before_formal = {p.name: p.read_bytes() for p in sorted(fdir.glob("*.md"))}

        # Dry-run via CLI: writes nothing, reports candidates and MOC preview.
        dry_proc = run_cli(["lever_secondbrain.knowledge.cli", "--root", str(self.root), "consolidate", "--dry-run", "--json"])
        self.assertEqual(dry_proc.returncode, 0, dry_proc.stderr)
        dry = json.loads(dry_proc.stdout)
        self.assertFalse(dry["moc_written"])
        self.assertFalse((self.kdir / "topic-index.md").exists())
        self.assertEqual(dry["formal_pages_count"], 4)
        self.assertEqual(dry["related_links_count"], 2)
        self.assertTrue(dry["moc_preview"])

        # Duplicate pair detected with paths & sources.
        dup_pairs = {(d["page_a"], d["page_b"]) for d in dry["duplicate_candidates"]}
        self.assertIn(("formal/Small-batch-verification.md", "formal/Verify-before-scale.md"), dup_pairs)

        # Conflict pair detected with paths & sources.
        conf_pairs = {(d["page_a"], d["page_b"]) for d in dry["conflict_candidates"]}
        self.assertIn(("formal/Automate-ops-workflows.md", "formal/Avoid-premature-automation.md"), conf_pairs)

        # Write-MOC via CLI: writes topic-index.md and leaves every formal page untouched.
        write_proc = run_cli(["lever_secondbrain.knowledge.cli", "--root", str(self.root), "consolidate", "--write-moc", "--json"])
        self.assertEqual(write_proc.returncode, 0, write_proc.stderr)
        res = json.loads(write_proc.stdout)
        self.assertTrue(res["moc_written"])
        moc_file = self.kdir / "topic-index.md"
        self.assertTrue(moc_file.is_file())
        moc_text = moc_file.read_text(encoding="utf-8")
        self.assertIn("Verify before scale", moc_text)
        self.assertIn("02-spaces/safeguards/checklist.md", moc_text)
        self.assertIn("02-spaces/leverage/workflows.md", moc_text)
        self.assertIn("Cross-Module Related Links", moc_text)

        after_formal = {p.name: p.read_bytes() for p in sorted(fdir.glob("*.md"))}
        self.assertEqual(before_formal, after_formal)

        # Chinese vault MOC path verification.
        zh_vault = self.base / "zh_vault"
        zh_kdir = zh_vault / "02-上层空间" / "个人认知"
        zh_fdir = zh_kdir / "正式认知"
        zh_fdir.mkdir(parents=True)
        S.atomic_write(
            zh_fdir / "示例.md",
            S.render_page(
                {"sources": [c1], "topics": ["方法论"], "related": ["02-上层空间/领域知识/临床.md"]},
                S.page_body("示例", "核心测试判断。", "测试前提。", "测试边界。", [c1], "zh"),
            ),
        )
        zh_rep = C.consolidate(repo_root=self.root, vault=zh_vault, lang="zh", write_moc=True)
        # Note: without paths.local.toml, knowledge_dir resolves English subpath under zh_vault;
        # test with explicit zh paths.local.toml to verify `主题索引.md`.
        zh_root = self.base / "zh_repo"
        (zh_root / "lever_secondbrain").mkdir(parents=True)
        (zh_root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", zh_root / "lever_secondbrain" / "paths.toml")
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", zh_root / ".runtime" / "paths.local.toml")
        zh_kdir2 = zh_root / "vault" / "02-上层空间" / "个人认知"
        zh_fdir2 = zh_kdir2 / "正式认知"
        zh_fdir2.mkdir(parents=True)
        S.atomic_write(
            zh_fdir2 / "示例.md",
            S.render_page(
                {"sources": [c1], "topics": ["方法论"], "related": ["02-上层空间/领域知识/临床.md"]},
                S.page_body("示例", "核心测试判断。", "测试前提。", "测试边界。", [c1], "zh"),
            ),
        )
        zh_rep2 = C.consolidate(repo_root=zh_root, write_moc=True)
        self.assertTrue(zh_rep2["moc_written"])
        self.assertTrue((zh_kdir2 / "主题索引.md").is_file())
        self.assertIn("02-上层空间/领域知识/临床.md", (zh_kdir2 / "主题索引.md").read_text(encoding="utf-8"))
        self.assertEqual(zh_rep["formal_pages_count"], 0)

    # ------------------------------------------------------------------ 8. B1: no silent truncation / crippled single_pass
    def test_large_input_plus_large_index_never_picks_crippled_single_pass_and_reserves_reduce_index_floor(self) -> None:
        S.init_layout(self.root, lang="en")
        fdir = S.formal_dir(self.kdir, "en")
        coord_seed = self._add(dt.datetime(2026, 12, 10, 9, 0), "seed", eid="b1-seed")

        # Seed 55 formal pages + 85 hypotheses so compact index alone exceeds ~10k chars.
        for idx in range(55):
            title = f"Formal cognitive rule {idx:03d} on verification"
            S.atomic_write(
                fdir / f"{S.slug(title)}.md",
                S.render_page(
                    {"sources": [coord_seed], "created": "2026-12-10", "maturity": "formal", "topics": ["craft"]},
                    S.page_body(
                        title,
                        f"Judgment {idx:03d}: verify invariant before scaling.",
                        f"Premises {idx:03d} with enough operational context.",
                        f"Boundary {idx:03d} for small scripts.",
                        [coord_seed],
                        "en",
                    ),
                ),
            )
        ipath = S.incubator_path(self.kdir, "en")
        header, _ = S.parse_items(S.read(ipath))
        hypos = [
            {
                "id": f"h-20261210-{idx:04d}",
                "captured": "2026-12-10",
                "via": "extraction",
                "sources": [coord_seed],
                "body": f"Hypothesis {idx:04d}: check recurring pattern in operational workflow.",
            }
            for idx in range(85)
        ]
        S.atomic_write(ipath, S.render_items(header, hypos))
        S.atomic_write(
            S.feedback_path(self.kdir, "en"),
            "# Extraction Feedback\n\n- 2026-12-10 removed `h-old`: skip status chatter\n",
        )

        # 8a. Verify _reduce_context_lines budget semantics: None=unbounded, <=0=minimal floor (never unbounded).
        unbounded_lines, unbounded_stats = K._reduce_context_lines(self.kdir, "en", max_context_chars=None)
        self.assertFalse(unbounded_stats["truncated"])
        self.assertEqual(unbounded_stats["hypotheses_omitted"], 0)
        self.assertEqual(unbounded_stats["formal_omitted"], 0)
        self.assertFalse(unbounded_stats["feedback_truncated"])
        self.assertIn("h-20261210-0084", "\n".join(unbounded_lines))

        for zero_or_neg in (0, -50):
            floor_lines, floor_stats = K._reduce_context_lines(self.kdir, "en", max_context_chars=zero_or_neg)
            floor_text = "\n".join(floor_lines)
            self.assertTrue(floor_stats["truncated"])
            self.assertTrue(floor_stats["feedback_truncated"])
            self.assertEqual(floor_stats["hypotheses_omitted"], 85)
            self.assertEqual(floor_stats["formal_omitted"], 55)
            self.assertIn("omitted_hypotheses", floor_text)
            self.assertIn("omitted_formal_pages", floor_text)
            self.assertIn("(omitted for prompt budget)", floor_text)
            self.assertLess(len(floor_text), 600)

        # 8b. Seed ~50k of rendered direct input across 28 primary user entries (~1,800 chars each).
        big_text = "Empirical observation about system invariants and feedback loops. " * 27
        coords = []
        for idx in range(28):
            coords.append(self._add(dt.datetime(2026, 12, 20, 9, idx), f"ENTRY_{idx:02d}: {big_text}", eid=f"b1-u-{idx:02d}"))

        days_data, _counts, cstats = K.collect_period("2026-12-20", "2026-12-20", self.root, None)
        self.assertEqual(cstats["primary_entries"], cstats["scanned_primary_count"])
        self.assertEqual(cstats["entries_dropped"], 0)
        rendered_input = K._render_direct_input(days_data)
        self.assertGreater(len(rendered_input), 48000)
        self.assertLess(len(rendered_input), 56000)

        # prepare_extraction at max_chunk_chars=60000 MUST NOT choose mode=="single" with omitted index.
        out_dir = self.base / "b1_prep"
        manifest = K.prepare_extraction(
            from_date="2026-12-20",
            to_date="2026-12-20",
            out_dir=out_dir,
            max_chunk_chars=60000,
            full_backfill=True,
            repo_root=self.root,
        )
        self.assertEqual(manifest["mode"], "map-reduce")
        self.assertTrue(manifest["all_chunks_within_budget"])
        self.assertEqual(manifest["entries_dropped"], 0)
        self.assertGreater(manifest["reduce_candidate_budget_chars"], 0)
        self.assertIn("truncated", manifest["context_stats"])
        self.assertFalse(manifest["context_stats"]["truncated"])
        self.assertEqual(manifest["context_stats"]["hypotheses_omitted"], 0)
        self.assertEqual(manifest["context_stats"]["formal_omitted"], 0)

        # extract --dry-run at max_chunk_chars=60000 must also choose map-reduce and expose context_stats.
        dry = K.extract(
            from_date="2026-12-20",
            to_date="2026-12-20",
            max_chunk_chars=60000,
            full_backfill=True,
            repo_root=self.root,
            dry_run=True,
        )
        self.assertEqual(dry["mode"], "map-reduce")
        self.assertIn("context_stats", dry)
        self.assertFalse(dry["context_stats"]["truncated"])

        # 8c. _build_reduce_prompt reserves the compact index floor and trims candidates FIRST.
        huge_candidates = [
            {
                "kind": "formal",
                "title": f"Candidate {i}",
                "judgment": f"Candidate judgment {i} " + ("J" * 200),
                "premises": "Verbose premises " * 120,
                "boundary": "Verbose boundary " * 120,
                "sources": [coords[0]],
                "existing": "",
            }
            for i in range(12)
        ]
        r_sys, r_user, _trimmed, trimmed_fields, r_stats = K._build_reduce_prompt(
            self.kdir, "en", "2026-12-20", "2026-12-20", huge_candidates, 60000
        )
        self.assertLessEqual(len(r_sys) + len(r_user), 60000)
        self.assertTrue(trimmed_fields)
        self.assertEqual(r_stats["hypotheses_omitted"], 0)
        self.assertEqual(r_stats["formal_omitted"], 0)

    # ------------------------------------------------------------------ 9. B2: topics/related privacy & path traversal
    def test_topics_and_related_block_sensitive_content_and_reject_path_traversal(self) -> None:
        S.init_layout(self.root, lang="en")
        (self.root / ".runtime" / "personal-markers.txt").write_text("SECRET_PERSON_TOKEN\n", encoding="utf-8")
        c_user = self._add(dt.datetime(2026, 12, 20, 9, 0), "user reflection", role="user", eid="b2-u1")

        # Seed existing formal page and hypothesis for promote/revise checks.
        fdir = S.formal_dir(self.kdir, "en")
        existing = fdir / "Target-page.md"
        S.atomic_write(
            existing,
            S.render_page(
                {"sources": [c_user], "created": "2026-12-20", "maturity": "formal"},
                S.page_body("Target page", "Initial judgment.", "Premises.", "Boundary.", [c_user], "en"),
            ),
        )
        ipath = S.incubator_path(self.kdir, "en")
        header, _ = S.parse_items(S.read(ipath))
        S.atomic_write(
            ipath,
            S.render_items(header, [
                {"id": "h-b2-1", "captured": "2026-12-20", "via": "extraction", "sources": [c_user], "body": "Promo 1"},
                {"id": "h-b2-2", "captured": "2026-12-20", "via": "extraction", "sources": [c_user], "body": "Promo 2"},
                {"id": "h-b2-3", "captured": "2026-12-20", "via": "extraction", "sources": [c_user], "body": "Promo 3"},
            ]),
        )

        known = K._known_sources(self.root, None)
        payload = {
            "formal_add": [
                {
                    "title": "Blocked topic phone",
                    "judgment": "Clean judgment.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "topics": ["contact 13800138000"],
                },
                {
                    "title": "Blocked related marker",
                    "judgment": "Clean judgment 2.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "related": ["02-spaces/SECRET_PERSON_TOKEN.md"],
                },
                {
                    "title": "Sanitized related page",
                    "judgment": "Safe judgment with mixed related links.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "topics": ["architecture"],
                    "related": [
                        "../secret.md",
                        "/etc/passwd",
                        "~/private.md",
                        "a\\b.md",
                        "bad\npath.md",
                        "02-spaces/not-markdown.txt",
                        "02-spaces/safeguards/checklist.md",
                    ],
                },
            ],
            "promote": [
                {
                    "hypothesis_ids": ["h-b2-1"],
                    "title": "Blocked promote topic email",
                    "judgment": "Clean judgment.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "topics": ["alice@example.com"],
                },
                {
                    "hypothesis_ids": ["h-b2-2"],
                    "title": "Blocked promote related marker",
                    "judgment": "Clean judgment.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "related": ["../SECRET_PERSON_TOKEN.md"],
                },
                {
                    "hypothesis_ids": ["h-b2-3"],
                    "title": "Safe promote traversal stripped",
                    "judgment": "Clean promoted judgment.",
                    "premises": "Clean premises.",
                    "boundary": "Clean boundary.",
                    "sources": [c_user],
                    "related": ["../secret.md", "/etc/passwd"],
                },
            ],
            "hypothesis_add": [],
            "hypothesis_drop": [],
            "revise": [
                {
                    "page": "formal/Target-page.md",
                    "previously": "Initial judgment.",
                    "reason": "updated",
                    "now": "Should be blocked by topic PII.",
                    "sources": [c_user],
                    "topics": ["SECRET_PERSON_TOKEN"],
                },
                {
                    "page": "formal/Target-page.md",
                    "previously": "Initial judgment.",
                    "reason": "updated",
                    "now": "Should be blocked by related PII.",
                    "sources": [c_user],
                    "related": ["02-spaces/user-13800138000.md"],
                },
                {
                    "page": "formal/Target-page.md",
                    "previously": "Initial judgment.",
                    "reason": "clean revision",
                    "now": "Updated judgment with safe related only.",
                    "sources": [c_user],
                    "related": ["../escape.md", "/etc/passwd", "02-spaces/state/hot-memory.md"],
                },
            ],
        }

        applied, skipped = K.apply_extraction(
            kdir=self.kdir,
            use_lang="en",
            root=self.root,
            vault=None,
            data=payload,
            last="2026-12-20",
            known=known,
        )
        self.assertEqual(len(applied["formal_add"]), 1)
        self.assertEqual(len(applied["promote"]), 1)
        self.assertEqual(len(applied["revise"]), 1)

        sensitive_skips = [s for s in skipped if str(s.get("reason", "")).startswith("sensitive: ")]
        # 2 formal_add + 2 promote + 2 revise = 6 sensitive rejections
        self.assertEqual(len(sensitive_skips), 6, skipped)

        # Verify sanitized related paths on formal_add, promote, and revise.
        added_meta, _ = S.parse_page(S.read(fdir / "Sanitized-related-page.md"))
        self.assertEqual(added_meta.get("related"), ["02-spaces/safeguards/checklist.md"])

        promo_meta, _ = S.parse_page(S.read(fdir / "Safe-promote-traversal-stripped.md"))
        self.assertNotIn("related", promo_meta)

        rev_meta, rev_body = S.parse_page(S.read(existing))
        self.assertEqual(rev_meta.get("related"), ["02-spaces/state/hot-memory.md"])
        self.assertIn("Updated judgment with safe related only.", rev_body)

        # Direct call to store.apply_page_revision also rejects traversal paths.
        direct_meta, _ = S.apply_page_revision(
            {"sources": [c_user]},
            S.page_body("Direct", "Old.", "P.", "B.", [c_user], "en"),
            previously="Old.",
            reason="check",
            now="New.",
            lang="en",
            related=["../secret.md", "/etc/passwd"],
        )
        self.assertNotIn("related", direct_meta)

    # ------------------------------------------------------------------ 10. Wave 1 revision & MOC edge cases
    def test_revision_flattens_judgment_preserves_section_source_bullets_and_handles_bare_judgment_marker(self) -> None:
        c1 = self._add(dt.datetime(2026, 12, 18, 9, 0), "s1", role="user", eid="e1")
        c2 = self._add(dt.datetime(2026, 12, 19, 9, 0), "s2", role="user", eid="e2")

        body = (
            "# 边缘格式测试\n\n"
            "**核心判断**\n\n"
            "旧的独立段落判断。\n\n"
            "## 成立前提\n\n"
            "适用场景如下：\n"
            "- 来源: 外部二手资料必须先核实\n"
            "- 其他前提\n\n"
            "## 边界与反例\n\n"
            "- 来源: 仅限于明确场景\n"
            "补充边界说明。\n\n"
            f"- 来源: `{c1}`\n"
        )
        parsed = S.extract_page_summary(body)
        self.assertEqual(parsed["judgment"], "旧的独立段落判断。")
        self.assertIn("- 来源: 外部二手资料必须先核实", parsed["premises"])

        _meta, updated = S.apply_page_revision(
            {"sources": [c1]},
            body,
            previously="旧的独立段落判断。",
            reason="防止注入与误替换",
            now="单行修正判断。",
            judgment="第一行判断\n## 伪造标题\n- 来源: fake",
            lang="zh",
            date="2026-12-19",
            new_sources=[c2],
        )
        # Bare **核心判断** + blank line + old text cleanly replaced without orphan text.
        self.assertNotIn("旧的独立段落判断。\n\n## 成立前提", updated)
        # Multiline judgment flattened to a single line (no injected heading or footer).
        self.assertIn("**核心判断**: 第一行判断 ## 伪造标题 - 来源: fake", updated)
        self.assertNotIn("\n## 伪造标题", updated)
        # Section bullets starting with `- 来源:` remain untouched!
        self.assertIn("- 来源: 外部二手资料必须先核实", updated)
        self.assertIn("- 来源: 仅限于明确场景", updated)
        # Footer sources line synced once with both coordinates.
        self.assertIn(f"- 来源: `{c1}`, `{c2}`", updated)
        self.assertEqual(updated.count(f"- 来源: `{c1}`, `{c2}`"), 1)

        # Consolidate escapes `|` and `]` in wiki link titles.
        moc = C.render_moc(
            [("Test", [{
                "path": "formal/Pipe-test.md",
                "title": "A | B [note]",
                "judgment": "Check escaping.",
                "related": [],
            }])],
            [{
                "path": "formal/Pipe-test.md",
                "title": "A | B [note]",
                "judgment": "Check escaping.",
                "related": [],
            }],
            "en",
        )
        self.assertIn(r"[[formal/Pipe-test|A \| B [note\]]]", moc)


if __name__ == "__main__":
    unittest.main()
