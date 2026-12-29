#!/usr/bin/env python3
"""Comprehensive tests for Phase 9A unified Read & Recall Plane (`lever_secondbrain/recall/`).

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.assets import registry as AR
from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import governance as KG
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.recall import manifest as RM
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import audit as A
from lever_secondbrain.runtime import health as H
from lever_secondbrain.runtime import paths as P
from lever_secondbrain.safeguards import store as SS
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import prefs as PREFS
from lever_secondbrain.views import timeline as TL

REPO = Path(__file__).resolve().parents[2]


def run_cli(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {
        k: v
        for k, v in os.environ.items()
        if not (
            k.startswith("ANTIGRAVITY_")
            or k.startswith("DSH_")
            or k.startswith("CODEX_")
            or k.startswith("OPENCODE")
            or k in {"SB_CALLER", "DEEPSEEK_HARNESS"}
        )
    }
    merged["SB_HINDSIGHT_ENABLED"] = "0"
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
        env=merged,
    )


def _write_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _restore_perms(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        try:
            os.chmod(dirpath, 0o755)
        except OSError:
            pass
        for name in filenames:
            try:
                os.chmod(Path(dirpath) / name, 0o644)
            except OSError:
                pass


class RecallPlaneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        self.ext_assets = self.base / "ext_assets"
        self.ext_assets.mkdir(parents=True)
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        _restore_perms(self.base)
        self.tmp.cleanup()

    def _configure_assets_mount(self, root: Path) -> None:
        _write_file(
            root / ".runtime" / "assets_mounts.toml",
            f'[mounts.library]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(self.ext_assets))}\n',
        )

    def _populate_english_vault(self, root: Path) -> dict[str, str]:
        # 1. Principles
        _write_file(
            root / "vault" / "00-principles" / "00-personal-principles.md",
            "# Core Personal Principles\n\nAlways verify backups before cutover. Protect data integrity.\n",
        )
        _write_file(
            root / "vault" / "00-principles" / "sub-principles" / "INDEX.md",
            "# Sub-Principles Index\n\n- engineering/deploy-guardrails.md\n",
        )
        _write_file(
            root / "vault" / "00-principles" / "sub-principles" / "engineering" / "deploy-guardrails.md",
            "# Deployment Guardrails\n\nNever deploy production cutover without rollback point and dry-run plan.\n",
        )

        # 2. Cognition pages with distinct authority states (verified, confirmed, pinned auto, auto, needs_review, superseded)
        fdir = root / "vault" / "02-spaces" / "cognition" / "formal"
        fdir.mkdir(parents=True, exist_ok=True)
        for fname, auth, pinned, updated, body_extra in (
            ("c-auto.md", "auto", False, "2026-12-26", "alpha caching discipline automatic note"),
            ("c-needs.md", "needs_review", False, "2026-12-27", "alpha caching discipline needs review"),
            ("c-pinned-auto.md", "auto", True, "2026-12-25", "alpha caching discipline pinned auto"),
            ("c-confirmed.md", "confirmed", False, "2026-12-24", "alpha caching discipline confirmed rule"),
            ("c-verified.md", "verified", False, "2026-12-23", "alpha caching discipline verified insight"),
            ("c-superseded.md", "superseded", False, "2026-12-28", "alpha caching discipline obsolete superseded_secret_marker"),
        ):
            meta = {
                "authority": auth,
                "pinned": pinned,
                "updated_at": updated,
                "topics": ["engineering"],
                "sources": ["dialogue/2026-12-26__cli.md#e1"],
            }
            body = KS.page_body(
                title=f"Title {fname[:-3]}",
                judgment=f"Judgment for {body_extra}.",
                premises="Applies when caching derived indexes.",
                boundary="Does not apply to immutable raw logs.",
                sources=["dialogue/2026-12-26__cli.md#e1"],
                lang="en",
            )
            _write_file(fdir / fname, KS.render_page(meta, body))

        # 3. Hypothesis pool
        _write_file(
            root / "vault" / "02-spaces" / "cognition" / "hypothesis-pool.md",
            KS.render_items(
                "# Hypothesis Pool\n",
                [
                    {
                        "id": "h-20261227-0001",
                        "captured": "2026-12-27",
                        "via": "instant-capture",
                        "sources": ["notes/2026-12-27__note.md#n1"],
                        "body": "Tentative hypothesis about alpha caching latency under load.",
                    }
                ],
            ),
        )

        # 4. Safeguards (checklist + ledger)
        SS.init(repo_root=root, lang="en")
        rec = SS.record(
            fact="Skipped rollback check before production cutover",
            cause="Rushed release checklist",
            target="script",
            title="Cutover rollback omission",
            date="2026-12-26",
            repo_root=root,
            lang="en",
        )
        SS.checklist_add(
            title="Verify rollback point and sandbox dry-run before production cutover",
            why="Prevents irreversible deployment mistakes",
            ledger=rec["recorded"],
            date="2026-12-26",
            repo_root=root,
            lang="en",
        )

        # 5. Domain knowledge
        _write_file(
            root / "vault" / "02-spaces" / "knowledge" / "_categories.md",
            "# Categories\n\n- engineering\n",
        )
        _write_file(
            root / "vault" / "02-spaces" / "knowledge" / "engineering" / "sqlite-fts5.md",
            "# SQLite FTS5 Notes\n\nUse unicode61 and alpha caching for fast local search.\n",
        )

        # 6. Assets (evergreen pinned + working + retired + superseded)
        self._configure_assets_mount(root)
        _write_file(self.ext_assets / "guide.md", "EXTERNAL_BODY_SHOULD_NEVER_BE_INDEXED_ZZZ999\n")
        _write_file(self.ext_assets / "old.md", "old doc\n")
        _write_file(self.ext_assets / "new.md", "new doc\n")
        a1 = AR.register_asset(
            uri="asset://library/guide.md",
            title="Alpha Caching Reference Guide",
            category="engineering",
            status="evergreen",
            topics=["alpha", "caching"],
            summary="Curated reference on alpha caching architecture.",
            repo_root=root,
        )
        AR.pin_asset(a1["asset"]["id"], pinned=True, repo_root=root)
        a_old = AR.register_asset(
            uri="asset://library/old.md",
            title="Retired Alpha Asset RETIRED_ONLY_TOKEN",
            category="engineering",
            status="working",
            summary="Should be excluded once retired.",
            repo_root=root,
        )
        AR.retire_asset(a_old["asset"]["id"], reason="obsolete", repo_root=root)
        a_sup = AR.register_asset(
            uri="asset://library/new.md",
            title="Superseded Alpha Asset SUPERSEDED_ASSET_TOKEN",
            category="engineering",
            status="working",
            summary="Will be superseded.",
            repo_root=root,
        )
        _write_file(self.ext_assets / "v2.md", "v2 doc\n")
        AR.register_asset(
            uri="asset://library/v2.md",
            title="Current Alpha Asset V2",
            category="engineering",
            status="working",
            summary="Replaces old version.",
            replaces=a_sup["asset"]["id"],
            repo_root=root,
        )

        # 7. State / timeline / hot memory / preferences
        PREFS.set_pref("workflow.editor", "Neovim with alpha caching", source="test", repo_root=root)
        _write_file(
            root / "vault" / "02-spaces" / "state" / "hot-memory.md",
            "# Hot Memory\n\n- Engineering focus: alpha caching and deployment guardrails.\n",
        )
        _write_file(
            root / "vault" / "02-spaces" / "state" / "event-index.md",
            "# Event Index\n\n- 2026-12-27: Completed alpha caching prototype.\n",
        )
        TL.upsert_day_events(
            "2026-12-27",
            [
                {
                    "level": "major",
                    "domain": "engineering",
                    "summary": "Shipped alpha caching benchmark",
                    "coordinates": ["dialogue/2026-12-27__agy.md#m1"],
                }
            ],
            repo_root=root,
            lang="en",
            refresh_week_metrics=False,
        )
        TL.rebuild_milestones(repo_root=root, lang="en")

        # 8. Leverage
        _write_file(
            root / "vault" / "02-spaces" / "leverage" / "playbooks" / "alpha-checklist.md",
            "# Alpha Caching Playbook\n\nReusable checklist for alpha caching rollout.\n",
        )

        # 8b. Live notes (active mirror)
        _write_file(
            root / "vault" / "02-spaces" / "state" / "live-notes" / "apple-notes__a1b2c3d4e5f60718.md",
            (
                "---\n"
                "schema: sb-live-note-v1\n"
                "source: apple-notes\n"
                "note_id_hash: a1b2c3d4e5f60718\n"
                'folder: "Engineering"\n'
                'title: "Alpha Caching Live Checklist"\n'
                'created_at: "2026-12-27T09:00:00+08:00"\n'
                'modified_at: "2026-12-27T09:15:00+08:00"\n'
                'content_sha256: "0000000000000000000000000000000000000000000000000000000000000001"\n'
                "status: active\n"
                'frozen_coord: ""\n'
                "---\n\n"
                "Active checklist tracking alpha caching rollout items.\n"
            ),
        )

        # 9. 01-memory entries
        w1 = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 30, 0),
                source="agy",
                role="user",
                content="We decided to keep alpha caching isolated in a separate SQLite file.",
                kind="dialogue",
                entry_id="m1",
                session="sess-alpha-1",
            ),
            repo_root=root,
        )
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 35, 0),
                source="agy",
                role="assistant",
                content="Acknowledged alpha caching isolation plan.",
                kind="dialogue",
                entry_id="m2",
                session="sess-alpha-1",
            ),
            repo_root=root,
        )
        return {"coord1": w1.coordinate}

    def test_english_full_space_index_authority_ranking_and_exclusions(self) -> None:
        self._populate_english_vault(self.root)
        F.index_memory(repo_root=self.root)
        KG.sync_pinned_brief(repo_root=self.root)

        # Dry-run must not create upper_fts.sqlite or lock file.
        dry = UI.index_upper(self.root, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertFalse(UI.db_path(self.root).exists())
        self.assertFalse(UI.lock_path(self.root).exists())
        self.assertGreater(dry["doc_count"], 0)

        idx = UI.index_upper(self.root)
        self.assertTrue(idx["exists"])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(UI.db_path(self.root).stat().st_mode), 0o600)
        counts = idx["layer_counts"]
        for layer in UI.VALID_LAYERS:
            self.assertGreaterEqual(counts[layer], 1, f"expected >= 1 indexed doc in layer {layer}")

        # Full recall across all layers; strict partitioning & authority ranking in cognition.
        rep = RS.recall(self.root, "alpha caching", mode="fts", limit_per_layer=10, memory_limit=5)
        self.assertEqual(rep["upper_index_source"], "disk")
        self.assertEqual(rep["memory_status"], "ok")
        sections = rep["sections"]
        self.assertEqual(
            list(sections.keys()),
            [k for k in RS.SECTION_ORDER if k in sections],
        )
        self.assertIn("cognition", sections)
        self.assertIn("hypotheses", sections)
        self.assertIn("knowledge_and_assets", sections)
        self.assertIn("timeline", sections)
        self.assertIn("leverage", sections)
        self.assertIn("memory_evidence", sections)
        # Empty sections omitted (principles and safeguards do not mention "alpha caching").
        self.assertNotIn("principles", sections)
        self.assertNotIn("safeguards", sections)

        # Authority ranking: verified > confirmed > pinned auto > auto > needs_review; zero superseded.
        cog_hits = sections["cognition"]
        order = [(h["authority"], h["pinned"]) for h in cog_hits]
        self.assertEqual(
            order,
            [
                ("verified", False),
                ("confirmed", False),
                ("auto", True),
                ("auto", False),
                ("needs_review", False),
            ],
        )
        self.assertFalse(any(h["authority"] == "superseded" for h in cog_hits))

        # Superseded cognition, retired/superseded assets, and external file body must never be indexed/recalled.
        for forbidden in (
            "superseded_secret_marker",
            "RETIRED_ONLY_TOKEN",
            "SUPERSEDED_ASSET_TOKEN",
            "EXTERNAL_BODY_SHOULD_NEVER_BE_INDEXED_ZZZ999",
        ):
            r_forb = RS.recall(self.root, forbidden, mode="fts")
            self.assertEqual(r_forb["total_hits"], 0, f"forbidden token leaked into recall: {forbidden}")

        # Layer and domain filtering.
        filtered = RS.recall(self.root, "alpha caching", layers="cognition,knowledge", domain="engineering", mode="fts")
        self.assertEqual(set(filtered["sections"].keys()), {"cognition", "knowledge_and_assets"})
        self.assertEqual(filtered["memory_status"], "skipped")

    def test_chinese_layout_all_spaces_and_principles_resolver(self) -> None:
        zh_root = self.base / "zh_repo"
        (zh_root / "lever_secondbrain").mkdir(parents=True)
        (zh_root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", zh_root / "lever_secondbrain" / "paths.toml")
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", zh_root / ".runtime" / "paths.local.toml")

        self.assertEqual(P.principles_dir(zh_root), (zh_root / "vault" / "00-\u539f\u5219\u5c42").resolve())

        # Populate Chinese layout across all 8 upper layers + 01-memory.
        _write_file(
            zh_root / "vault" / "00-\u539f\u5219\u5c42" / "00-\u4e2a\u4eba\u603b\u539f\u5219.md",
            "# \u4e2a\u4eba\u603b\u539f\u5219\n\n\u5355\u5411\u95e8\u53d1\u5e03\u524d\u5fc5\u987b\u9a8c\u8bc1\u56de\u6eda\u70b9\u3002\n",
        )
        _write_file(
            zh_root / "vault" / "00-\u539f\u5219\u5c42" / "\u7ec6\u5206\u539f\u5219" / "\u5de5\u7a0b" / "\u53d1\u5e03\u7ea2\u7ebf.md",
            "# \u53d1\u5e03\u7ea2\u7ebf\n\n\u6570\u636e\u5e93\u5207\u6d41\u524d\u5fc5\u987b\u6c99\u76d2\u9a8c\u771f\u3002\n",
        )
        fdir = zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e2a\u4eba\u8ba4\u77e5" / "\u6b63\u5f0f\u8ba4\u77e5"
        _write_file(
            fdir / "\u6570\u636e\u5e93\u5207\u6d41.md",
            KS.render_page(
                {"authority": "verified", "pinned": True, "topics": ["\u5de5\u7a0b"]},
                "# \u6570\u636e\u5e93\u5207\u6d41\u89c2\u70b9\n\n**\u6838\u5fc3\u5224\u65ad**: \u6570\u636e\u5e93\u5207\u6d41\u5fc5\u987b\u5148\u505a\u72ec\u7acb\u7d22\u5f15\u9694\u79bb\u3002\n",
            ),
        )
        _write_file(
            zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e2a\u4eba\u8ba4\u77e5" / "\u5f85\u9a8c\u5047\u8bbe\u6c60.md",
            KS.render_items(
                "# \u5f85\u9a8c\u5047\u8bbe\u6c60\n",
                [{"id": "h-20261228-1", "captured": "2026-12-28", "body": "\u6570\u636e\u5e93\u5207\u6d41\u5047\u8bbe\u6d4b\u8bd5"}],
            ),
        )
        SS.init(repo_root=zh_root, lang="zh")
        SS.checklist_add(
            title="\u6570\u636e\u5e93\u5207\u6d41\u524d\u5148\u68c0\u67e5\u56de\u6eda\u70b9",
            why="\u9632\u6b62\u4e0d\u53ef\u9006\u6545\u969c",
            repo_root=zh_root,
            lang="zh",
        )
        _write_file(
            zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u9886\u57df\u77e5\u8bc6" / "\u5de5\u7a0b" / "\u7d22\u5f15\u7b14\u8bb0.md",
            "# \u7d22\u5f15\u7b14\u8bb0\n\n\u6570\u636e\u5e93\u5207\u6d41\u4e0e\u5206\u5c42\u7d22\u5f15\u5b9e\u8df5\u3002\n",
        )
        self._configure_assets_mount(zh_root)
        _write_file(self.ext_assets / "zh-doc.md", "doc\n")
        AR.register_asset(
            uri="asset://library/zh-doc.md",
            title="\u6570\u636e\u5e93\u5207\u6d41\u624b\u518c",
            category="engineering",
            status="evergreen",
            summary="\u6570\u636e\u5e93\u5207\u6d41\u6807\u51c6\u6d41\u7a0b",
            repo_root=zh_root,
        )
        _write_file(
            zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001" / "\u70ed\u8bb0\u5fc6\u5361.md",
            "# \u70ed\u8bb0\u5fc6\u5361\n\n- \u5f53\u524d\u4e3b\u7ebf\uff1a\u6570\u636e\u5e93\u5207\u6d41\u4e0e\u4e0a\u5c42\u7d22\u5f15\u3002\n",
        )
        _write_file(
            zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u6760\u6746\u4e0e\u4ea7\u51fa" / "\u6a21\u677f.md",
            "# \u53d1\u5e03\u6a21\u677f\n\n\u6570\u636e\u5e93\u5207\u6d41\u68c0\u67e5\u6a21\u677f\u3002\n",
        )
        _write_file(
            zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001" / "\u6d3b\u5907\u5fd8\u5f55" / "apple-notes__1122334455667788.md",
            (
                "---\n"
                "schema: sb-live-note-v1\n"
                "source: apple-notes\n"
                "note_id_hash: 1122334455667788\n"
                'folder: "\u5de5\u7a0b"\n'
                'title: "\u6570\u636e\u5e93\u5207\u6d41\u5f85\u529e"\n'
                'created_at: "2026-12-27T09:00:00+08:00"\n'
                'modified_at: "2026-12-27T09:15:00+08:00"\n'
                'content_sha256: "0000000000000000000000000000000000000000000000000000000000000002"\n'
                "status: active\n"
                'frozen_coord: ""\n'
                "---\n\n"
                "\u6570\u636e\u5e93\u5207\u6d41\u6d3b\u52a8\u5f85\u529e\u6e05\u5355\u3002\n"
            ),
        )

        idx = UI.index_upper(zh_root)
        for layer in UI.VALID_LAYERS:
            self.assertGreaterEqual(idx["layer_counts"][layer], 1, f"zh layer {layer} missing")

        # Recall works gracefully even when fts5.sqlite does not exist yet!
        rec = RS.recall(zh_root, "\u6570\u636e\u5e93\u5207\u6d41", mode="fts")
        self.assertEqual(rec["memory_status"], "memory_index_missing")
        self.assertIn("principles", rec["sections"])
        self.assertIn("cognition", rec["sections"])
        self.assertIn("hypotheses", rec["sections"])
        self.assertIn("safeguards", rec["sections"])
        self.assertIn("knowledge_and_assets", rec["sections"])
        self.assertIn("timeline", rec["sections"])
        self.assertIn("leverage", rec["sections"])
        self.assertNotIn("memory_evidence", rec["sections"])

        # Fallback resolution of 00-原则层 even without paths.local.toml.
        unconfigured = self.base / "unconfigured_zh"
        (unconfigured / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", unconfigured / "lever_secondbrain" / "paths.toml")
        (unconfigured / "vault" / "00-\u539f\u5219\u5c42").mkdir(parents=True)
        self.assertEqual(
            P.principles_dir(unconfigured),
            (unconfigured / "vault" / "00-\u539f\u5219\u5c42").resolve(),
        )

    def test_privacy_stop_markers_protected_zones_and_redaction(self) -> None:
        _write_file(self.root / ".runtime" / "personal-markers.txt", "SECRET_PERSON_MARKER\n")
        # 1. File with ai-stop frontmatter must be excluded.
        _write_file(
            self.root / "vault" / "00-principles" / "stopped.md",
            "---\nai-stop: true\n---\n# Stopped\n\nSTOPPED_MARKER_TOKEN_999\n",
        )
        # 2. File inside protected directory must be excluded.
        _write_file(
            self.root / "vault" / "02-spaces" / "knowledge" / "\u6211\u7684\u8bb0\u5f55" / "private.md",
            "# Private\n\nPROTECTED_DIR_TOKEN_888\n",
        )
        # 3. Symlink pointing outside space or to protected dir must be excluded.
        outside = self.base / "outside_secret.md"
        _write_file(outside, "# Outside\n\nSYMLINK_ESCAPE_TOKEN_777\n")
        kdir = self.root / "vault" / "02-spaces" / "knowledge" / "general"
        kdir.mkdir(parents=True, exist_ok=True)
        os.symlink(outside, kdir / "link.md")

        # 4. Normal file with PII must be redacted in both index and recall output.
        synth_key = "sk-" + "1234567890abcdef1234"
        _write_file(
            kdir / "contact-note.md",
            f"# Contact Redaction Check\n\nReach SECRET_PERSON_MARKER at 13812345678 or test@example.com with {synth_key}.\n",
        )

        UI.index_upper(self.root)
        for blocked in ("STOPPED_MARKER_TOKEN_999", "PROTECTED_DIR_TOKEN_888", "SYMLINK_ESCAPE_TOKEN_777"):
            r = RS.recall(self.root, blocked, layers="principles,knowledge", mode="fts")
            self.assertEqual(r["total_hits"], 0)

        r_pii = RS.recall(self.root, "Contact Redaction", layers="knowledge", mode="fts")
        self.assertEqual(r_pii["total_hits"], 1)
        hit = r_pii["sections"]["knowledge_and_assets"][0]
        self.assertIn("[redacted]", hit["snippet"])
        for leaked in ("SECRET_PERSON_MARKER", "13812345678", "test@example.com", synth_key):
            self.assertNotIn(leaked, hit["snippet"])
            # Also ensure raw PII was not indexed into upper_fts.sqlite.
            r_raw = RS.recall(self.root, leaked, layers="knowledge", mode="fts")
            self.assertEqual(r_raw["total_hits"], 0)

    def test_redaction_before_truncation_boundary_and_multiline_pem_key(self) -> None:
        kdir = self.root / "vault" / "02-spaces" / "knowledge" / "security"
        prefix_pad = "BoundaryRedactionMarker " + ("x" * 222)
        boundary_token = "sk-" + "secret1234567890abcdef1234567890"
        pem_begin = "-----BEGIN " + "PRIVATE KEY-----"
        pem_end = "-----END " + "PRIVATE KEY-----"
        _write_file(
            kdir / "boundary-secret.md",
            f"# Boundary Secret Case\n\n{prefix_pad} {boundary_token} trailing note.\n",
        )
        _write_file(
            kdir / "pem-block.md",
            (
                "# PemBlockMarker Note\n\n"
                "Header prose before key.\n"
                f"{pem_begin}\n"
                "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQTestKeyLineOne\n"
                "TestKeyLineTwoSecretPayloadXYZ987654321\n"
                f"{pem_end}\n"
                "Footer prose after key.\n"
            ),
        )

        UI.index_upper(self.root)

        # Inspect persisted upper_entries columns directly so no truncated prefix sits on disk.
        conn = sqlite3.connect(str(UI.db_path(self.root)))
        try:
            rows = conn.execute(
                "SELECT title, snippet, content, search_text FROM upper_entries"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), 2)
        db_dump = "\n".join(" ".join(str(col or "") for col in row) for row in rows)
        for fragment in (
            "sk-secret",
            "secret1234",
            "BEGIN PRIVATE KEY",
            "MIIEvQIB",
            "TestKeyLineTwoSecretPayloadXYZ987654321",
        ):
            self.assertNotIn(fragment, db_dump, f"secret fragment persisted in upper_fts.sqlite: {fragment}")
        # Both persisted snippet columns must carry [redacted] (confirming redaction ran before 260-char slice).
        for row_title, row_snippet, _row_content, _row_search in rows:
            self.assertIn("[redacted]", str(row_snippet), f"missing [redacted] in snippet for {row_title}")

        # Verify recall responses contain [redacted] and zero leaked fragments.
        r_bound = RS.recall(self.root, "BoundaryRedactionMarker", layers="knowledge", mode="fts")
        self.assertEqual(r_bound["total_hits"], 1)
        self.assertNotIn("sk-secret", r_bound["sections"]["knowledge_and_assets"][0]["snippet"])

        r_tail = RS.recall(self.root, "trailing", layers="knowledge", mode="fts")
        self.assertEqual(r_tail["total_hits"], 1)
        snip_tail = r_tail["sections"]["knowledge_and_assets"][0]["snippet"]
        self.assertIn("[redacted]", snip_tail)
        self.assertNotIn("sk-secret", snip_tail)

        r_pem = RS.recall(self.root, "PemBlockMarker", layers="knowledge", mode="fts")
        self.assertEqual(r_pem["total_hits"], 1)
        snip_pem = r_pem["sections"]["knowledge_and_assets"][0]["snippet"]
        self.assertIn("[redacted]", snip_pem)
        for fragment in ("BEGIN PRIVATE KEY", "MIIEvQIB", "TestKeyLineTwoSecretPayloadXYZ987654321"):
            self.assertNotIn(fragment, snip_pem)

    def test_high_volume_cross_layer_no_starvation_authority_and_domain(self) -> None:
        # Construct >130 matching docs across auto cognition + knowledge to prove no global
        # LIMIT 120 starvation can drop a verified cognition page or a rare-domain note.
        fdir = self.root / "vault" / "02-spaces" / "cognition" / "formal"
        for idx in range(130):
            meta = {"authority": "auto", "pinned": False, "updated_at": "2026-12-27", "topics": ["bulk"]}
            body = KS.page_body(
                title=f"Bulk Auto Starvation {idx:03d} starvation_kw",
                judgment="starvation_kw starvation_kw starvation_kw high BM25 noise page.",
                premises="Synthetic bulk auto page.",
                boundary="None.",
                sources=["dialogue/2026-12-27__cli.md#b1"],
                lang="en",
            )
            _write_file(fdir / f"bulk-auto-{idx:03d}.md", KS.render_page(meta, body))

        verified_meta = {"authority": "verified", "pinned": False, "updated_at": "2026-12-20", "topics": ["core"]}
        verified_body = KS.page_body(
            title="Authoritative Rare Mention",
            judgment="Mentions starvation_kw once in an otherwise long careful verified document " + ("context " * 40),
            premises="Verified across multiple dates.",
            boundary="Applies broadly.",
            sources=["dialogue/2026-12-20__cli.md#v1"],
            lang="en",
        )
        _write_file(fdir / "verified-anchor.md", KS.render_page(verified_meta, verified_body))

        kdir = self.root / "vault" / "02-spaces" / "knowledge"
        for idx in range(25):
            _write_file(
                kdir / "general" / f"gen-{idx:02d}.md",
                f"# General {idx:02d} starvation_kw\n\nstarvation_kw starvation_kw starvation_kw\n",
            )
        _write_file(
            kdir / "rare_domain" / "needle.md",
            "# Rare Domain Anchor\n\nThis note mentions starvation_kw exactly once among lengthy prose " + ("detail " * 40) + "\n",
        )

        UI.index_upper(self.root)

        # 1. Verified cognition page must rank #1 in cognition despite 130 higher-BM25 auto pages.
        r_all = RS.recall(self.root, "starvation_kw", mode="fts", limit_per_layer=5)
        cog = r_all["sections"]["cognition"]
        self.assertEqual(len(cog), 5)
        self.assertEqual(cog[0]["authority"], "verified")
        self.assertTrue(cog[0]["path"].endswith("verified-anchor.md"))

        # 2. Domain-filtered recall must still return the rare_domain note without starvation.
        r_dom = RS.recall(self.root, "starvation_kw", domain="rare_domain", mode="fts", limit_per_layer=5)
        ka = r_dom["sections"].get("knowledge_and_assets") or []
        self.assertEqual(len(ka), 1)
        self.assertEqual(ka[0].get("domain"), "rare_domain")
        self.assertTrue(ka[0]["path"].endswith("needle.md"))

    def test_preflight_checklist_ledger_principles_and_empty(self) -> None:
        self._populate_english_vault(self.root)
        UI.index_upper(self.root)

        pf = RS.preflight(self.root, "production cutover rollback")
        self.assertGreaterEqual(len(pf["checklist_hits"]), 1)
        self.assertGreaterEqual(len(pf["ledger_hits"]), 1)
        self.assertGreaterEqual(len(pf["principle_hits"]), 1)
        self.assertEqual(
            pf["total_hits"],
            len(pf["checklist_hits"]) + len(pf["ledger_hits"]) + len(pf["principle_hits"]),
        )

        pf_empty = RS.preflight(self.root, "nonexistent_zebra_token_xyz")
        self.assertEqual(pf_empty["total_hits"], 0)
        self.assertEqual(pf_empty["checklist_hits"], [])
        self.assertEqual(pf_empty["ledger_hits"], [])
        self.assertEqual(pf_empty["principle_hits"], [])

    def test_trace_all_five_modes(self) -> None:
        info = self._populate_english_vault(self.root)
        coord = info["coord1"]

        t_sess = RS.trace(self.root, "session", session_id="sess-alpha-1", role="user")
        self.assertEqual(t_sess["count"], 1)
        self.assertEqual(t_sess["entries"][0]["coordinate"], coord)

        t_range = RS.trace(
            self.root,
            "range",
            date="2026-12-27",
            start="09:00",
            end="10:00",
            group_by_session=True,
        )
        self.assertTrue(t_range["grouped"])
        self.assertEqual(t_range["count"], 2)
        self.assertEqual(t_range["sessions"][0]["session"], "sess-alpha-1")

        t_date = RS.trace(self.root, "date", date="2026-12-27", source="agy")
        self.assertEqual(t_date["count"], 2)

        t_get = RS.trace(self.root, "get", coordinate=coord)
        self.assertTrue(t_get["found"])
        self.assertEqual(t_get["entry"]["coordinate"], coord)
        self.assertIn("alpha caching", t_get["entry"]["content"])

        t_tl = RS.trace(
            self.root,
            "timeline",
            date_from="2026-12-01",
            date_to="2026-12-31",
            domain="engineering",
            level="major",
        )
        self.assertEqual(t_tl["count"], 1)
        self.assertEqual(t_tl["events"][0]["domain"], "engineering")

    def test_manifest_dynamic_diy_streams_knowledge_domains_and_brief(self) -> None:
        self._populate_english_vault(self.root)
        # Add DIY stream in streams.toml + custom directory + extra knowledge domain + capture_sources.toml.
        _write_file(
            self.root / "vault" / "01-memory" / "streams.toml",
            '[streams.workouts]\ndir = "workouts"\ndefault_role = "record"\n',
        )
        (self.root / "vault" / "01-memory" / "workouts").mkdir(parents=True, exist_ok=True)
        _write_file(
            self.root / "vault" / "02-spaces" / "knowledge" / "design" / "layout.md",
            "# Layout Notes\n\nClean hierarchy.\n",
        )
        _write_file(
            self.root / ".runtime" / "capture_sources.toml",
            '[[source]]\nadapter = "apple_notes"\nsrc = "/private/secret/path/never/leak"\n',
        )

        mf = RS.manifest(self.root)
        self.assertIn("workouts", mf["streams"]["diy_streams"])
        self.assertIn("workouts", mf["streams"]["active"])
        self.assertIn("apple_notes", mf["streams"]["capture_adapters"])
        self.assertNotIn("/private/secret/path", json.dumps(mf))
        self.assertEqual(mf["spaces"]["knowledge_domains"], {"design": 1, "engineering": 1})
        self.assertEqual(mf["spaces"]["cognition_formal"], 5)  # superseded excluded
        self.assertEqual(mf["spaces"]["cognition_pinned"], 1)
        self.assertEqual(mf["spaces"]["assets_active"], 2)  # retired & superseded excluded
        self.assertEqual(mf["spaces"]["assets_pinned"], 1)
        self.assertIn("workouts", mf["one_liner"])
        self.assertIn("design:1", mf["one_liner"])
        self.assertIn("engineering:1", mf["one_liner"])

        # Compact brief without domain/topic stays concise.
        KG.sync_pinned_brief(repo_root=self.root)
        b_compact = RS.brief(self.root)
        b_text = RS.format_brief_text(b_compact)
        self.assertIn("[Manifest]", b_text)
        self.assertIn("workflow.editor", b_text)
        self.assertIn("[Pinned]", b_text)
        self.assertLess(len(b_text), 1800)

        # Scoped brief with domain attaches principles, cognition, safeguards/hot_memory.
        b_scoped = RS.brief(self.root, domain="engineering")
        self.assertIn("scoped", b_scoped)
        self.assertIn("principles", b_scoped["scoped"])
        self.assertIn("cognition", b_scoped["scoped"])
        self.assertIn("hot_memory", b_scoped["scoped"])

    def test_readonly_sandbox_memory_fallback_audit_privacy_and_health(self) -> None:
        info = self._populate_english_vault(self.root)
        # Ensure upper_fts.sqlite and fts5.sqlite DO NOT exist, then freeze .runtime/ as 0555.
        self.assertFalse(UI.db_path(self.root).exists())
        rt_dir = self.root / ".runtime"
        os.chmod(rt_dir, 0o555)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                for cmd_args in (
                    ["lever_secondbrain.recall.cli", "--root", str(self.root), "manifest"],
                    ["lever_secondbrain.recall.cli", "--root", str(self.root), "brief", "--text"],
                    ["lever_secondbrain.recall.cli", "--root", str(self.root), "recall", "alpha caching", "--mode", "fts"],
                    ["lever_secondbrain.recall.cli", "--root", str(self.root), "preflight", "production cutover"],
                    ["lever_secondbrain.recall.cli", "--root", str(self.root), "trace", "--mode", "get", "--coordinate", info["coord1"]],
                    ["lever_secondbrain.runtime.health", "--root", str(self.root), "--json"],
                ):
                    proc = run_cli(cmd_args)
                    self.assertEqual(proc.returncode, 0, f"{cmd_args} failed: {proc.stderr}")
                    if "recall" in cmd_args and "alpha caching" in cmd_args:
                        payload = json.loads(proc.stdout)
                        self.assertEqual(payload["upper_index_source"], "memory_fallback")
                        self.assertEqual(payload["memory_status"], "memory_index_missing")
                        self.assertIn("cognition", payload["sections"])
                    if "preflight" in cmd_args:
                        payload = json.loads(proc.stdout)
                        self.assertEqual(payload["upper_index_source"], "memory_fallback")
                        self.assertGreaterEqual(payload["total_hits"], 1)
                self.assertFalse(UI.db_path(self.root).exists())
                self.assertFalse(A.audit_log_path(self.root).exists())
        finally:
            os.chmod(rt_dir, 0o755)

        # Writable .runtime/: build FTS5 only (no upper_fts.sqlite yet) and verify health stays "ok".
        F.index_memory(repo_root=self.root)
        secret_q = "ALPHA_AUDIT_SECRET_QUERY_777"
        secret_t = "CUTOVER_AUDIT_SECRET_TARGET_888"
        p_h0 = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--json"])
        self.assertEqual(p_h0.returncode, 0, p_h0.stderr)
        h0 = json.loads(p_h0.stdout)
        self.assertEqual(h0["status"], "ok")
        self.assertFalse(h0["upper_index"]["exists"])
        self.assertFalse(A.audit_log_path(self.root).exists())

        self.assertEqual(
            run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "index"]).returncode, 0
        )
        p_h1 = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--json"])
        h1 = json.loads(p_h1.stdout)
        self.assertTrue(h1["upper_index"]["exists"])
        self.assertGreater(h1["upper_index"]["doc_count"], 0)

        run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "brief", "--text"], env={"SB_CALLER": "agy"})
        run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "recall", secret_q, "--mode", "fts"], env={"SB_CALLER": "agy"})
        run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "preflight", secret_t], env={"SB_CALLER": "dsh"})
        run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "trace", "--mode", "get", "--coordinate", info["coord1"]], env={"SB_CALLER": "codex"})
        run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "manifest", "--text"], env={"SB_CALLER": "cli"})

        audit_raw = A.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn(secret_q, audit_raw)
        self.assertNotIn(secret_t, audit_raw)
        self.assertNotIn(info["coord1"], audit_raw)
        entries = [json.loads(ln) for ln in audit_raw.splitlines() if ln.strip()]
        cmds = [f"{e['module']}.{e['cmd']}" for e in entries]
        self.assertEqual(
            cmds,
            ["recall.brief", "recall.recall", "recall.preflight", "recall.trace", "recall.manifest"],
        )

    def test_readonly_existing_disk_upper_fts_and_vault_override_and_nightly(self) -> None:
        info = self._populate_english_vault(self.root)
        F.index_memory(repo_root=self.root)
        UI.index_upper(self.root)

        state_dir = self.root / ".runtime" / "state"
        db = UI.db_path(self.root)
        os.chmod(db, 0o444)
        os.chmod(state_dir, 0o555)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                p_rec = run_cli(["lever_secondbrain.recall", "--root", str(self.root), "recall", "alpha caching", "--mode", "fts"])
                self.assertEqual(p_rec.returncode, 0, p_rec.stderr)
                payload = json.loads(p_rec.stdout)
                self.assertEqual(payload["upper_index_source"], "disk")
                self.assertIn("cognition", payload["sections"])

                p_h = run_cli(["lever_secondbrain.runtime.health", "--root", str(self.root), "--json"])
                self.assertEqual(p_h.returncode, 0, p_h.stderr)
                h = json.loads(p_h.stdout)
                self.assertTrue(h["upper_index"]["exists"])
                self.assertGreater(h["upper_index"]["doc_count"], 0)
        finally:
            os.chmod(state_dir, 0o755)
            os.chmod(db, 0o600)

        # --vault override for trace & recall
        alt_vault = self.root / "vault"
        t_alt = RS.trace(self.root, "get", vault=alt_vault, coordinate=info["coord1"])
        self.assertTrue(t_alt["found"])
        t_alt_date = RS.trace(self.root, "date", vault=alt_vault, date="2026-12-27")
        self.assertEqual(t_alt_date["count"], 2)

        # nightly.sh must execute and record upper-index alongside fts-index (POSIX shell wrapper).
        if os.name != "nt":
            shutil.copytree(REPO / "scripts", self.root / "scripts")
            shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
            env = dict(os.environ)
            env["SB_PYTHON"] = sys.executable
            env["SB_REPO_ROOT"] = str(self.root)
            env["SB_SKIP_VIEWS"] = "1"
            env["SB_SKIP_BACKUP"] = "1"
            env["SB_DATE"] = "2026-12-27"
            proc = subprocess.run(
                ["/bin/bash", str(self.root / "scripts" / "jobs" / "nightly.sh")],
                cwd=self.root,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                check=False,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            jobs = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
            self.assertIn("upper-index", jobs["jobs"])
            self.assertEqual(jobs["jobs"]["upper-index"]["status"], "ok")

    def test_fts5_dual_pool_anti_starvation_exact_and_relaxed(self) -> None:
        # Flood 65 keyword-dense assistant entries so a single LIMIT 50 query would starve user hits.
        tz = dt.timezone(dt.timedelta(hours=8))
        base_dt = dt.datetime(2026, 12, 27, 8, 0, 0, tzinfo=tz)
        for idx in range(65):
            append_entry(
                CaptureEntry(
                    timestamp=base_dt + dt.timedelta(minutes=idx),
                    source="agy",
                    role="assistant",
                    content=(
                        f"Assistant verbose explanation #{idx:02d}: "
                        "starvation_token starvation_token starvation_token "
                        "冷备策略 冷备策略 冷备策略 detailed commentary."
                    ),
                    kind="dialogue",
                    entry_id=f"asst-flood-{idx:02d}",
                    session="sess-flood",
                ),
                repo_root=self.root,
            )
        user_exact = append_entry(
            CaptureEntry(
                timestamp=base_dt + dt.timedelta(minutes=70),
                source="agy",
                role="user",
                content="Keep starvation_token simple and verifiable. " + ("background " * 40),
                kind="dialogue",
                entry_id="user-needle-exact",
                session="sess-flood",
            ),
            repo_root=self.root,
        )
        user_relaxed = append_entry(
            CaptureEntry(
                timestamp=base_dt + dt.timedelta(minutes=71),
                source="agy",
                role="user",
                content="我决定把冷备架构落到独立加密盘上，保持策略清晰。" + ("补充背景说明 " * 30),
                kind="dialogue",
                entry_id="user-needle-relaxed",
                session="sess-flood",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)

        # 1. Unfiltered search on exact keyword must NOT starve the short user entry.
        res_exact = F.search("starvation_token", limit=5, repo_root=self.root)
        coords_exact = [h["coordinate"] for h in res_exact["hits"]]
        self.assertIn(user_exact.coordinate, coords_exact)
        self.assertEqual(res_exact["hits"][0]["role"], "user")

        # 2. Unfiltered search triggering relaxed_2gram (long Chinese query with 0 exact hits)
        #    must also protect user entries from assistant flooding.
        res_relaxed = F.search("冷备策略架构", limit=5, repo_root=self.root)
        coords_relaxed = [h["coordinate"] for h in res_relaxed["hits"]]
        self.assertIn(user_relaxed.coordinate, coords_relaxed)

        # 3. Explicit role filter still runs single filtered pool cleanly.
        res_asst = F.search("starvation_token", limit=5, role="assistant", repo_root=self.root)
        self.assertEqual(len(res_asst["hits"]), 5)
        self.assertTrue(all(h["role"] == "assistant" for h in res_asst["hits"]))

    def test_recall_filters_multiquery_merge_authority_readonly_and_validation(self) -> None:
        self._populate_english_vault(self.root)
        tz = dt.timezone(dt.timedelta(hours=8))
        # Add extra dated/sourced/streamed 01-memory entries + PII in neighbor turn for context redaction.
        synth_phone = "139" + "12345678"
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 14, 0, 0, tzinfo=tz),
                source="dsh",
                role="user",
                content="Before turn mentioning phone " + synth_phone,
                kind="dialogue",
                entry_id="dsh-ctx-before",
                session="sess-dsh-1",
            ),
            repo_root=self.root,
        )
        dsh_hit = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 14, 1, 0, tzinfo=tz),
                source="dsh",
                role="user",
                content="Adopted cold_backup_plan for offsite archive.",
                kind="dialogue",
                entry_id="dsh-hit-1",
                session="sess-dsh-1",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 14, 2, 0, tzinfo=tz),
                source="dsh",
                role="assistant",
                content="After turn confirming cold_backup_plan.",
                kind="dialogue",
                entry_id="dsh-ctx-after",
                session="sess-dsh-1",
            ),
            repo_root=self.root,
        )
        note_hit = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 11, 0, 0, tzinfo=tz),
                source="apple-notes",
                role="note",
                content="Quick note about nas_mirror_rule and alpha caching.",
                kind="note",
                entry_id="note-hit-1",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)
        UI.index_upper(self.root)

        # Clear audit before assertions
        audit_path = A.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()

        # 1. Filter passthrough: role, source, date_from, date_to, stream, context=1 (with PII redaction)
        r_filt = RS.recall(
            self.root,
            "cold_backup_plan",
            role="user",
            source="dsh",
            date_from="2026-12-26",
            date_to="2026-12-26",
            stream="dialogue",
            context=1,
            mode="auto",
        )
        self.assertEqual(r_filt["memory_engine"], "fts")
        self.assertEqual(r_filt["filters"]["role"], "user")
        self.assertEqual(r_filt["filters"]["source"], "dsh")
        self.assertEqual(r_filt["filters"]["date_from"], "2026-12-26")
        self.assertEqual(r_filt["filters"]["date_to"], "2026-12-26")
        self.assertEqual(r_filt["filters"]["stream"], "dialogue")
        self.assertEqual(r_filt["filters"]["context"], 1)
        self.assertNotIn("queries_used", r_filt)
        mem = r_filt["sections"]["memory_evidence"]
        self.assertEqual(len(mem), 1)
        self.assertEqual(mem[0]["coordinate"], dsh_hit.coordinate)
        self.assertEqual(mem[0]["role"], "user")
        self.assertIn("context", mem[0])
        self.assertEqual(len(mem[0]["context"]["before"]), 1)
        self.assertEqual(len(mem[0]["context"]["after"]), 1)
        self.assertNotIn(synth_phone, mem[0]["context"]["before"][0]["snippet"])
        self.assertIn("[redacted]", mem[0]["context"]["before"][0]["snippet"])

        # 2. Multi-query merge across upper spaces + memory_evidence:
        #    deduplicated, preserves cognition authority order, excludes superseded, single audit entry.
        r_multi = RS.recall(
            self.root,
            "alpha caching",
            queries=["cold_backup_plan", "nas_mirror_rule", "alpha caching", "superseded_secret_marker"],
            limit_per_layer=10,
            memory_limit=5,
            mode="fts",
        )
        self.assertEqual(
            r_multi["queries_used"],
            ["alpha caching", "cold_backup_plan", "nas_mirror_rule", "superseded_secret_marker"],
        )
        cog = r_multi["sections"]["cognition"]
        self.assertEqual(
            [(h["authority"], h["pinned"]) for h in cog],
            [
                ("verified", False),
                ("confirmed", False),
                ("auto", True),
                ("auto", False),
                ("needs_review", False),
            ],
        )
        # Zero duplicate paths in any upper section
        for sec_name, items in r_multi["sections"].items():
            if sec_name == "memory_evidence":
                coords = [it["coordinate"] for it in items]
                self.assertEqual(len(coords), len(set(coords)))
            else:
                paths = [it["path"] for it in items]
                self.assertEqual(len(paths), len(set(paths)))
        mem_coords = [it["coordinate"] for it in r_multi["sections"]["memory_evidence"]]
        self.assertIn(dsh_hit.coordinate, mem_coords)
        self.assertIn(note_hit.coordinate, mem_coords)

        # Audit log: strictly 2 rows (1 for r_filt, 1 for r_multi) and zero query strings leaked.
        raw_audit = audit_path.read_text(encoding="utf-8")
        for secret in ("cold_backup_plan", "nas_mirror_rule", "superseded_secret_marker"):
            self.assertNotIn(secret, raw_audit)
        self.assertEqual(len([ln for ln in raw_audit.splitlines() if ln.strip()]), 2)

        # 3. CLI multi-query (--alt-query / --queries) without positional query + filters
        p_cli = run_cli([
            "lever_secondbrain.recall.cli", "--root", str(self.root), "recall",
            "--alt-query", "cold_backup_plan",
            "--queries", "nas_mirror_rule",
            "--role", "user,note",
            "--from-date", "2026-12-26",
            "--to-date", "2026-12-28",
            "--context", "1",
            "--mode", "fts",
        ])
        self.assertEqual(p_cli.returncode, 0, p_cli.stderr)
        cli_rep = json.loads(p_cli.stdout)
        self.assertEqual(cli_rep["query"], "cold_backup_plan")
        self.assertEqual(cli_rep["queries_used"], ["cold_backup_plan", "nas_mirror_rule"])
        self.assertTrue(all(h["role"] in ("user", "note") for h in cli_rep["sections"]["memory_evidence"]))

        # 4. Validation errors (service ValueError + CLI exit 1)
        for bad_kwargs in (
            {"query": "", "queries": None},
            {"query": "   ", "queries": ["", "  "]},
            {"query": "q1", "queries": ["q2", "q3", "q4", "q5", "q6", "q7"]},
            {"query": "alpha", "date_from": "2026-02-30"},
            {"query": "alpha", "date_to": "2026/12/28"},
            {"query": "alpha", "date_from": "2026-12-28", "date_to": "2026-12-20"},
            {"query": "alpha", "context": -1},
            {"query": "alpha", "context": 4},
            {"query": "alpha", "context": True},
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad_kwargs!r}"):
                RS.recall(self.root, **bad_kwargs)

        p_bad_cli = run_cli(["lever_secondbrain.recall.cli", "--root", str(self.root), "recall", "alpha", "--context", "4"])
        self.assertEqual(p_bad_cli.returncode, 1)

        # 5. Neighbor context privacy hard gate: ai-stop and injected noise neighbors must NEVER leak,
        #    and multi-query caps (limit_per_layer=1, memory_limit=1) + cross-variant verified dominance hold.
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 0, 0, tzinfo=tz),
                source="dsh",
                role="assistant",
                content="ai-stop: true\nSECRET_NEIGHBOR_STOP_BLOCK_999",
                kind="dialogue",
                entry_id="dsh-stop-before",
                session="sess-priv-ctx",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 1, 0, tzinfo=tz),
                source="dsh",
                role="user",
                content="<system-reminder>INJECTED_NOISE_NEIGHBOR_888</system-reminder>",
                kind="dialogue",
                entry_id="dsh-noise-before",
                session="sess-priv-ctx",
            ),
            repo_root=self.root,
        )
        clean_priv_hit = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 2, 0, tzinfo=tz),
                source="dsh",
                role="user",
                content="Finalized privacy_neighbor_gate_token with clean context.",
                kind="dialogue",
                entry_id="dsh-clean-target",
                session="sess-priv-ctx",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 3, 0, tzinfo=tz),
                source="dsh",
                role="assistant",
                content="Clean follow-up after privacy_neighbor_gate_token.",
                kind="dialogue",
                entry_id="dsh-clean-after",
                session="sess-priv-ctx",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)

        r_priv = RS.recall(
            self.root,
            "privacy_neighbor_gate_token",
            role="user",
            context=2,
            mode="fts",
        )
        priv_mem = r_priv["sections"]["memory_evidence"]
        self.assertEqual(len(priv_mem), 1)
        self.assertEqual(priv_mem[0]["coordinate"], clean_priv_hit.coordinate)
        self.assertEqual(priv_mem[0]["context"]["before"], [])
        self.assertEqual(len(priv_mem[0]["context"]["after"]), 1)
        priv_dump = json.dumps(priv_mem, ensure_ascii=False)
        self.assertNotIn("SECRET_NEIGHBOR_STOP_BLOCK_999", priv_dump)
        self.assertNotIn("INJECTED_NOISE_NEIGHBOR_888", priv_dump)

        # Cross-variant cap & authority dominance: variant 1 matches auto, variant 2 matches verified;
        # with limit_per_layer=1, verified must win; memory_limit=1 must truncate merged hits to 1.
        r_cap = RS.recall(
            self.root,
            "alpha",
            queries=["alpha caching", "cold_backup_plan", "nas_mirror_rule"],
            limit_per_layer=1,
            memory_limit=1,
            mode="fts",
        )
        self.assertEqual(len(r_cap["sections"]["cognition"]), 1)
        self.assertEqual(r_cap["sections"]["cognition"][0]["authority"], "verified")
        self.assertEqual(len(r_cap["sections"]["memory_evidence"]), 1)

        # 6. Read-only :memory: fallback works cleanly with multi-query
        UI.db_path(self.root).unlink()
        rt_dir = self.root / ".runtime"
        os.chmod(rt_dir, 0o555)
        try:
            if os.name != "nt" and os.geteuid() != 0:
                r_ro = RS.recall(
                    self.root,
                    "alpha caching",
                    queries=["production cutover"],
                    layers="principles,cognition,safeguards",
                    mode="fts",
                )
                self.assertEqual(r_ro["upper_index_source"], "memory_fallback")
                self.assertEqual(r_ro["queries_used"], ["alpha caching", "production cutover"])
                self.assertIn("cognition", r_ro["sections"])
                self.assertIn("safeguards", r_ro["sections"])
                self.assertFalse(UI.db_path(self.root).exists())
        finally:
            os.chmod(rt_dir, 0o755)


if __name__ == "__main__":
    unittest.main()
