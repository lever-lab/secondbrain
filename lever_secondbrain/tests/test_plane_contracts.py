#!/usr/bin/env python3
"""Unit tests for three-plane policy, hardening config loaders, and logical suppression."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from lever_secondbrain.runtime import config as CFG
from lever_secondbrain.runtime import contracts as C
from lever_secondbrain.runtime import planes as P

REPO = Path(__file__).resolve().parents[2]

ZH_PRINCIPLES = "00-\u539f\u5219\u5c42"
ZH_MEMORY = "01-\u8bb0\u5fc6\u5c42"
ZH_SPACES = "02-\u4e0a\u5c42\u7a7a\u95f4"
ZH_STATE = "\u4e8b\u5b9e\u4e0e\u72b6\u6001"
ZH_COGNITION = "\u4e2a\u4eba\u8ba4\u77e5"
ZH_KNOWLEDGE = "\u9886\u57df\u77e5\u8bc6"
ZH_SAFEGUARDS = "\u9632\u5446\u4e0e\u590d\u76d8"
ZH_LEVERAGE = "\u6760\u6746\u4e0e\u4ea7\u51fa"
ZH_ASSETS = "\u8d44\u4ea7\u4e0e\u8d44\u6599"
ZH_LIVE_NOTES = "\u6d3b\u5907\u5fd8\u5f55"
ZH_FORMAL = "\u6b63\u5f0f\u8ba4\u77e5"
ZH_POOL = "\u5f85\u9a8c\u5047\u8bbe\u6c60.md"
ZH_FEEDBACK = "\u63d0\u70bc\u6392\u9664\u4e0e\u504f\u597d.md"
ZH_MOC = "\u4e3b\u9898\u7d22\u5f15.md"
ZH_PREFS = "\u5b9e\u65f6\u504f\u597d\u4e0e\u5f53\u524d\u914d\u7f6e.md"
ZH_EVLOG = "\u6f14\u8fdb\u65e5\u5fd7.md"
ZH_DAILY = "\u6bcf\u65e5\u4e8b\u8bb0"
ZH_EVENT_INDEX = "\u4e8b\u4ef6\u603b\u68c0\u7d22\u8868.md"
ZH_HOT = "\u70ed\u8bb0\u5fc6\u5361.md"
ZH_TIMELINE = "\u65f6\u95f4\u8f74"
ZH_PROTECTED_DIR = "\u6211\u7684\u8bb0\u5f55"


class PlaneAndHardeningConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime" / "state").mkdir(parents=True)
        (self.root / ".runtime" / "logs").mkdir(parents=True)
        (self.root / ".runtime" / "cache").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _init_en_vault(self) -> None:
        for rel in (
            "vault/00-principles/sub-principles",
            "vault/01-memory/dialogue",
            "vault/02-spaces/cognition/formal",
            "vault/02-spaces/knowledge",
            "vault/02-spaces/assets",
            "vault/02-spaces/leverage",
            "vault/02-spaces/safeguards",
            "vault/02-spaces/state/live-notes",
            "vault/02-spaces/state/daily",
            "vault/02-spaces/state/timeline",
        ):
            (self.root / rel).mkdir(parents=True, exist_ok=True)
        for rel in (
            "vault/00-principles/00-personal-principles.md",
            "vault/01-memory/dialogue/2026-12-30__agy.md",
            "vault/02-spaces/cognition/hypothesis-pool.md",
            "vault/02-spaces/cognition/extraction-feedback.md",
            "vault/02-spaces/cognition/topic-index.md",
            "vault/02-spaces/state/live-preferences.md",
            "vault/02-spaces/state/event-index.md",
            "vault/02-spaces/state/hot-memory.md",
            "vault/evolution-log.md",
        ):
            (self.root / rel).write_text("# stub\n", encoding="utf-8")

    def test_default_en_plane_bindings_and_fallbacks(self) -> None:
        self._init_en_vault()
        policy = P.resolve_planes(self.root)
        self.assertFalse(policy.overrides_configured)

        # Immutable
        self.assertEqual(P.classify_path("vault/00-principles/00-personal-principles.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/2026-12-30__agy.md", policy=policy), "immutable")
        self.assertTrue(P.is_immutable("vault/01-memory/dialogue/2026-12-30__agy.md", policy=policy))
        self.assertEqual(P.classify_path(f"vault/{ZH_PROTECTED_DIR}/secret.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path("vault/02-spaces/ai-stop/note.md", policy=policy), "immutable")

        imm_bindings = {b.rel_path: b for b in P.plane_paths("immutable", policy=policy)}
        self.assertEqual(imm_bindings["00-principles"].seal_mode, "readonly")
        self.assertEqual(imm_bindings["01-memory"].seal_mode, "append_grace")
        self.assertTrue(all(b.protected_from_gc for b in imm_bindings.values()))

        # Curated
        for rel in (
            "vault/02-spaces/cognition/formal/item.md",
            "vault/02-spaces/cognition/hypothesis-pool.md",
            "vault/02-spaces/cognition/extraction-feedback.md",
            "vault/02-spaces/knowledge/guide.md",
            "vault/02-spaces/assets/index.md",
            "vault/02-spaces/leverage/draft.md",
            "vault/02-spaces/state/live-notes/note.md",
            "vault/02-spaces/safeguards/review-ledger.md",
            "vault/02-spaces/state/live-preferences.md",
            "vault/evolution-log.md",
        ):
            self.assertEqual(P.classify_path(rel, policy=policy), "curated", rel)
            self.assertTrue(P.is_curated(rel, policy=policy), rel)

        # Ephemeral
        for rel in (
            "vault/02-spaces/state/daily/2026-12-30.md",
            "vault/02-spaces/state/event-index.md",
            "vault/02-spaces/state/hot-memory.md",
            "vault/02-spaces/state/timeline/2026.md",
            "vault/02-spaces/cognition/topic-index.md",
            ".runtime/state/live-brief.md",
            ".runtime/state/pinned-brief.md",
            ".runtime/state/fts5.sqlite",
            ".runtime/state/upper_fts.sqlite",
            ".runtime/logs/jobs.log",
            ".runtime/cache/tmp.json",
            ".runtime/tmp/scratch.txt",
        ):
            self.assertEqual(P.classify_path(rel, policy=policy), "ephemeral", rel)
            self.assertTrue(P.is_ephemeral(rel, policy=policy), rel)

        # Fail-safe fallbacks
        self.assertEqual(P.classify_path("vault/02-spaces/custom-area/user-note.md", policy=policy), "curated")
        self.assertEqual(P.classify_path("vault/unmapped.md", policy=policy), "curated")
        self.assertEqual(P.classify_path(".runtime/unmapped-dir/state.json", policy=policy), "ephemeral")
        external = Path(self.tmp.name) / "outside_export" / "out.md"
        self.assertEqual(P.classify_path(external, policy=policy), "curated")

    def test_localized_zh_paths_local_toml_bindings(self) -> None:
        (self.root / ".runtime" / "paths.local.toml").write_text(
            f"""[text]
vault = "vault"
principles_layer = "vault/{ZH_PRINCIPLES}"
principles = "vault/{ZH_PRINCIPLES}/00-personal.md"
memory = "vault/{ZH_MEMORY}"
spaces = "vault/{ZH_SPACES}"
state = "vault/{ZH_SPACES}/{ZH_STATE}"
cognition = "vault/{ZH_SPACES}/{ZH_COGNITION}"
knowledge = "vault/{ZH_SPACES}/{ZH_KNOWLEDGE}"
safeguards = "vault/{ZH_SPACES}/{ZH_SAFEGUARDS}"
leverage = "vault/{ZH_SPACES}/{ZH_LEVERAGE}"
assets = "vault/{ZH_SPACES}/{ZH_ASSETS}"
views = "vault/{ZH_SPACES}/{ZH_STATE}"
changelog = "vault/{ZH_EVLOG}"
""",
            encoding="utf-8",
        )
        for rel in (
            f"vault/{ZH_PRINCIPLES}",
            f"vault/{ZH_MEMORY}/dialogue",
            f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_FORMAL}",
            f"vault/{ZH_SPACES}/{ZH_KNOWLEDGE}",
            f"vault/{ZH_SPACES}/{ZH_ASSETS}",
            f"vault/{ZH_SPACES}/{ZH_LEVERAGE}",
            f"vault/{ZH_SPACES}/{ZH_SAFEGUARDS}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_LIVE_NOTES}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_DAILY}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_TIMELINE}",
        ):
            (self.root / rel).mkdir(parents=True, exist_ok=True)
        for rel in (
            f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_POOL}",
            f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_FEEDBACK}",
            f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_MOC}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_PREFS}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_EVENT_INDEX}",
            f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_HOT}",
            f"vault/{ZH_EVLOG}",
        ):
            (self.root / rel).write_text("# stub\n", encoding="utf-8")

        policy = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path(f"vault/{ZH_PRINCIPLES}/00-personal.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path(f"vault/{ZH_MEMORY}/dialogue/2026-12-30.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_POOL}", policy=policy), "curated")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_FEEDBACK}", policy=policy), "curated")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_LIVE_NOTES}/x.md", policy=policy), "curated")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_PREFS}", policy=policy), "curated")
        self.assertEqual(P.classify_path(f"vault/{ZH_EVLOG}", policy=policy), "curated")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_DAILY}/2026-12-30.md", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_EVENT_INDEX}", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_HOT}", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_STATE}/{ZH_TIMELINE}/2026.md", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path(f"vault/{ZH_SPACES}/{ZH_COGNITION}/{ZH_MOC}", policy=policy), "ephemeral")

    def test_custom_overrides_tie_breaking_and_core_downgrade_refusal(self) -> None:
        self._init_en_vault()
        (self.root / "vault" / "02-spaces" / "knowledge" / "scratch").mkdir(parents=True)
        (self.root / "vault" / "custom-imm").mkdir(parents=True)
        (self.root / "vault" / "tie-curated").mkdir(parents=True)
        (self.root / "vault" / "tie-imm").mkdir(parents=True)

        (self.root / ".runtime" / "hardening.toml").write_text(
            """[seal]
mode = "soft"
immutable_extra = ["vault/custom-imm"]

[planes]
immutable = ["vault/tie-imm", "vault/conflict-from-hardening"]
curated = ["vault/tie-curated", "vault/tie-imm"]
ephemeral = ["vault/02-spaces/knowledge/scratch", "vault/tie-curated", "vault/tie-imm"]
""",
            encoding="utf-8",
        )
        (self.root / ".runtime" / "paths.local.toml").write_text(
            """[planes]
immutable = ["vault/tie-imm", "vault/conflict-from-local"]
ephemeral = ["vault/02-spaces/knowledge/scratch", "vault/tie-curated", "vault/tie-imm"]
""",
            encoding="utf-8",
        )
        policy = P.resolve_planes(self.root)
        self.assertTrue(policy.overrides_configured)
        # Longest-prefix override inside curated
        self.assertEqual(P.classify_path("vault/02-spaces/knowledge/guide.md", policy=policy), "curated")
        self.assertEqual(P.classify_path("vault/02-spaces/knowledge/scratch/tmp.md", policy=policy), "ephemeral")
        # [seal].immutable_extra integrated
        self.assertEqual(P.classify_path("vault/custom-imm/locked.md", policy=policy), "immutable")
        # Tie-breaking: immutable > curated > ephemeral
        self.assertEqual(P.classify_path("vault/tie-curated/a.md", policy=policy), "curated")
        self.assertEqual(P.classify_path("vault/tie-imm/a.md", policy=policy), "immutable")
        # Conflicting [planes].immutable across hardening.toml and paths.local.toml:
        # paths.local.toml (loaded second) overrides hardening.toml
        self.assertEqual(P.classify_path("vault/conflict-from-local/x.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path("vault/conflict-from-hardening/x.md", policy=policy), "curated")

        # Core downgrade refusal (00-principles & 01-memory)
        (self.root / ".runtime" / "paths.local.toml").unlink()
        for bad_target in (
            "vault/00-principles",
            "vault/00-principles/sub-principles",
            "vault/01-memory",
            "vault/01-memory/dialogue",
        ):
            (self.root / ".runtime" / "hardening.toml").write_text(
                f'[planes]\nephemeral = ["{bad_target}"]\n',
                encoding="utf-8",
            )
            with self.assertRaises(P.PlaneViolationError):
                P.resolve_planes(self.root)

        # Explicit allow_core_downgrade = true unlocks core downgrade ONLY for core defaults,
        # while preserving explicitly configured non-core immutable and seal.immutable_extra bindings.
        (self.root / "vault" / "noncore-imm").mkdir(parents=True, exist_ok=True)
        (self.root / "vault" / "seal-imm").mkdir(parents=True, exist_ok=True)
        (self.root / ".runtime" / "hardening.toml").write_text(
            """[seal]
mode = "soft"
immutable_extra = ["vault/seal-imm"]

[planes]
allow_core_downgrade = true
immutable = ["vault/noncore-imm"]
curated = ["vault/noncore-imm", "vault/seal-imm"]
ephemeral = ["vault/01-memory", "vault/01-memory/dialogue"]
""",
            encoding="utf-8",
        )
        downgraded_policy = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/2026-12-30__agy.md", policy=downgraded_policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/noncore-imm/a.md", policy=downgraded_policy), "immutable")
        self.assertEqual(P.classify_path("vault/seal-imm/b.md", policy=downgraded_policy), "immutable")

        # Explicit [planes].immutable on core 01-memory is also preserved over curated/ephemeral
        # when allow_core_downgrade=true.
        (self.root / ".runtime" / "hardening.toml").write_text(
            """[planes]
allow_core_downgrade = true
immutable = ["vault/01-memory"]
curated = ["vault/01-memory"]
ephemeral = ["vault/01-memory"]
""",
            encoding="utf-8",
        )
        explicit_core_imm = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/2026-12-30__agy.md", policy=explicit_core_imm), "immutable")

    def test_resolve_planes_single_snapshot_on_atomic_config_replacement(self) -> None:
        self._init_en_vault()
        hpath = CFG.hardening_config_path(self.root)
        lpath = self.root / ".runtime" / "paths.local.toml"
        hpath.write_text(
            '[seal]\nmode = "soft"\nimmutable_extra = ["vault/rev1-imm"]\n'
            '[planes]\nephemeral = ["vault/rev1-eph"]\n',
            encoding="utf-8",
        )
        lpath.write_text(
            '[runtime]\nroot = ".rt_snap"\n'
            '[planes]\ncurated = ["vault/rev1-curated"]\n',
            encoding="utf-8",
        )

        orig_loader = CFG._load_toml_dict
        read_counts: dict[str, int] = {}

        def atomic_swap_loader(path: Path):
            key = path.name
            read_counts[key] = read_counts.get(key, 0) + 1
            res = orig_loader(path)
            if path == hpath and read_counts[key] == 1:
                tmp = hpath.with_suffix(".toml.tmp")
                tmp.write_text(
                    '[seal]\nmode = "soft"\nimmutable_extra = ["vault/rev2-imm"]\n'
                    '[planes]\nallow_core_downgrade = true\nephemeral = ["vault/01-memory"]\n',
                    encoding="utf-8",
                )
                os.replace(tmp, hpath)
            return res

        with mock.patch.object(CFG, "_load_toml_dict", side_effect=atomic_swap_loader):
            policy = P.resolve_planes(self.root)

        self.assertEqual(read_counts.get("hardening.toml"), 1)
        self.assertEqual(read_counts.get("paths.local.toml"), 1)
        self.assertEqual(policy.runtime_dir, (self.root / ".rt_snap").resolve())
        # Mutate paths.local.toml after resolve_planes(); classify_path(policy=policy) must still use snapshot
        lpath.write_text('[runtime]\nroot = ".rt_other"\n', encoding="utf-8")
        # Policy reflects rev1 consistently, never rev2
        self.assertEqual(P.classify_path("vault/rev1-imm/a.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path("vault/rev1-eph/a.md", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/rev2-imm/a.md", policy=policy), "curated")
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/2026-12-30__agy.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path(".rt_snap/unmapped/state.json", policy=policy), "ephemeral")

    def test_rel_path_round_trip_and_deterministic_relative_classification(self) -> None:
        self._init_en_vault()
        # Even if a stray repo-level 01-memory or 02-spaces/scratch exists, vault-relative paths
        # must resolve deterministically against vault_dir.
        (self.root / "01-memory" / "dialogue").mkdir(parents=True)
        (self.root / "02-spaces" / "scratch").mkdir(parents=True)
        (self.root / "vault" / "vault" / "archive").mkdir(parents=True)
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nephemeral = ["02-spaces/scratch", "vault/vault/archive"]\n',
            encoding="utf-8",
        )
        policy = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path("01-memory/dialogue/file.md", policy=policy), "immutable")
        self.assertEqual(P.classify_path("02-spaces/scratch/item.md", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/vault/archive/old.md", policy=policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/archive/keep.md", policy=policy), "curated")
        nested_vault_binding = next(b for b in policy.bindings if b.path == (self.root / "vault" / "vault" / "archive").resolve())
        self.assertEqual(nested_vault_binding.rel_path, "vault/vault/archive")
        for b in policy.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, policy).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=policy), b.plane, b.rel_path)

        # Custom --vault directory round-trip
        custom_vault = (Path(self.tmp.name) / "external_vault").resolve()
        for rel in (
            "00-principles",
            "01-memory/dialogue",
            "02-spaces/cognition/formal",
            "02-spaces/knowledge",
            "02-spaces/assets",
            "02-spaces/leverage",
            "02-spaces/safeguards",
            "02-spaces/state/live-notes",
            "02-spaces/state/daily",
            "02-spaces/state/timeline",
            "vault/archive",
        ):
            (custom_vault / rel).mkdir(parents=True, exist_ok=True)
        custom_policy = P.resolve_planes(self.root, vault=custom_vault)
        self.assertEqual(P.classify_path("01-memory/dialogue/file.md", policy=custom_policy), "immutable")
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/file.md", policy=custom_policy), "immutable")
        self.assertEqual(P.classify_path("02-spaces/scratch/item.md", policy=custom_policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/vault/archive/old.md", policy=custom_policy), "ephemeral")
        self.assertEqual(P.classify_path("vault/archive/keep.md", policy=custom_policy), "curated")
        for b in custom_policy.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, custom_policy).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=custom_policy), b.plane, b.rel_path)

    def test_multi_component_vault_prefix_and_reserved_vault_repo_collision(self) -> None:
        # 1. Multi-component vault_prefix="data/books" with <vault>/data/books/archive
        (self.root / "data" / "books" / "00-principles").mkdir(parents=True)
        (self.root / "data" / "books" / "01-memory" / "dialogue").mkdir(parents=True)
        (self.root / "data" / "books" / "data" / "books" / "archive").mkdir(parents=True)
        (self.root / "data" / "books" / "data" / "bookshelf").mkdir(parents=True)
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "data/books"\n'
            'principles_layer = "data/books/00-principles"\n'
            'memory = "data/books/01-memory"\n'
            'spaces = "data/books/02-spaces"\n'
            'state = "data/books/02-spaces/state"\n'
            'cognition = "data/books/02-spaces/cognition"\n'
            'knowledge = "data/books/02-spaces/knowledge"\n'
            'safeguards = "data/books/02-spaces/safeguards"\n'
            'leverage = "data/books/02-spaces/leverage"\n'
            'assets = "data/books/02-spaces/assets"\n'
            'views = "data/books/02-spaces/state"\n'
            'changelog = "data/books/evolution-log.md"\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nephemeral = ["data/books/data/books/archive", "data/books/data/bookshelf"]\n',
            encoding="utf-8",
        )
        pol_books = P.resolve_planes(self.root)
        self.assertEqual(pol_books.vault_prefix, "data/books")
        nested_books = next(
            b for b in pol_books.bindings
            if b.path == (self.root / "data" / "books" / "data" / "books" / "archive").resolve()
        )
        self.assertEqual(nested_books.rel_path, "data/books/data/books/archive")
        shelf_binding = next(
            b for b in pol_books.bindings
            if b.path == (self.root / "data" / "books" / "data" / "bookshelf").resolve()
        )
        # Complete component match does NOT trigger on partial name "data/bookshelf"
        self.assertEqual(shelf_binding.rel_path, "data/bookshelf")
        self.assertEqual(P.classify_path("data/books/archive/keep.md", policy=pol_books), "curated")
        for b in pol_books.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, pol_books).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=pol_books), b.plane, b.rel_path)

        # 2. Custom vault_prefix="notes" with repo-level <repo>/vault/archive colliding with reserved "vault"
        (self.root / "notes" / "00-principles").mkdir(parents=True)
        (self.root / "notes" / "01-memory" / "dialogue").mkdir(parents=True)
        (self.root / "vault" / "archive").mkdir(parents=True)
        repo_vault_archive = (self.root / "vault" / "archive").resolve()
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "notes"\n'
            'principles_layer = "notes/00-principles"\n'
            'memory = "notes/01-memory"\n'
            'spaces = "notes/02-spaces"\n'
            'state = "notes/02-spaces/state"\n'
            'cognition = "notes/02-spaces/cognition"\n'
            'knowledge = "notes/02-spaces/knowledge"\n'
            'safeguards = "notes/02-spaces/safeguards"\n'
            'leverage = "notes/02-spaces/leverage"\n'
            'assets = "notes/02-spaces/assets"\n'
            'views = "notes/02-spaces/state"\n'
            'changelog = "notes/evolution-log.md"\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "hardening.toml").write_text(
            f'[planes]\nimmutable = ["{repo_vault_archive.as_posix()}"]\n',
            encoding="utf-8",
        )
        pol_notes = P.resolve_planes(self.root)
        repo_binding = next(b for b in pol_notes.bindings if b.path == repo_vault_archive)
        # Unambiguous path emitted (does not emit ambiguous "vault/archive")
        self.assertNotEqual(repo_binding.rel_path, "vault/archive")
        self.assertEqual(P._target_candidate(repo_binding.rel_path, pol_notes).resolve(), repo_vault_archive)
        self.assertEqual(P.classify_path(repo_binding.rel_path, policy=pol_notes), "immutable")
        self.assertEqual(P.classify_path("vault/archive/inside_notes.md", policy=pol_notes), "curated")
        for b in pol_notes.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, pol_notes).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=pol_notes), b.plane, b.rel_path)

    def test_default_non_immutable_paths_under_core_blocked_unless_allow_core_downgrade(self) -> None:
        self._init_en_vault()
        # [runtime].cache pointing under vault/01-memory must fail closed unless allow_core_downgrade=true
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[runtime]\ncache = "vault/01-memory/cache"\n',
            encoding="utf-8",
        )
        with self.assertRaises(P.PlaneViolationError):
            P.resolve_planes(self.root)

        # [text].knowledge pointing under vault/00-principles must also fail closed
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nknowledge = "vault/00-principles/sub-principles"\n',
            encoding="utf-8",
        )
        with self.assertRaises(P.PlaneViolationError):
            P.resolve_planes(self.root)

        # With allow_core_downgrade=true, explicit override succeeds
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[runtime]\ncache = "vault/01-memory/cache"\n'
            '[planes]\nallow_core_downgrade = true\n',
            encoding="utf-8",
        )
        pol = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path("vault/01-memory/cache/item.bin", policy=pol), "ephemeral")

    def test_symlink_escape_rejection(self) -> None:
        self._init_en_vault()
        outside_dir = (Path(self.tmp.name) / "outside").resolve()
        outside_dir.mkdir(parents=True)
        (outside_dir / "secret.txt").write_text("secret\n", encoding="utf-8")

        escape_link = self.root / "vault" / "escape_link"
        try:
            os.symlink(outside_dir, escape_link)
        except OSError:
            self.skipTest("symlinks unavailable in this environment")

        # Direct classify_path on escaping symlink inside vault raises ValueError
        pol = P.resolve_planes(self.root)
        with self.assertRaises(ValueError):
            P.classify_path("vault/escape_link/secret.txt", policy=pol)

        # Override pointing to escaping symlink or ../outside raises ValueError
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nephemeral = ["vault/escape_link"]\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            P.resolve_planes(self.root)

        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\ncurated = ["../outside"]\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            P.resolve_planes(self.root)

    def test_assert_not_immutable_raises_plane_violation(self) -> None:
        self._init_en_vault()
        pol = P.resolve_planes(self.root)
        with self.assertRaises(P.PlaneViolationError):
            P.assert_not_immutable("vault/01-memory/dialogue/2026-12-30__agy.md", action="overwrite", policy=pol)
        with self.assertRaises(P.PlaneViolationError):
            P.assert_not_immutable("vault/00-principles/00-personal-principles.md", action="delete", policy=pol)
        with self.assertRaises(P.PlaneViolationError):
            P.assert_not_immutable(f"vault/{ZH_PROTECTED_DIR}/note.md", action="read", policy=pol)
        # Safe for curated & ephemeral
        P.assert_not_immutable("vault/02-spaces/knowledge/guide.md", action="write", policy=pol)
        P.assert_not_immutable("vault/02-spaces/state/daily/2026-12-30.md", action="rebuild", policy=pol)

    def test_suppressed_entries_space_safe_parsing_and_suppress_entry(self) -> None:
        supp_file = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_file.write_text(
            "# leading comment\n"
            "  # indented comment\n"
            "20261230-100000-deadbeef\n"
            "dialogue/2026-12-30__agy.md#20261230-110000-cafebabe  # inline note\n"
            "my folder/2026-12-30__note.md#20261230-120000-12345678 # space in rel_path\n"
            "20261230-130000-abcdef01\t# tab inline comment\n",
            encoding="utf-8",
        )
        ids, coords = P.load_suppressed_entries(self.root)
        self.assertEqual(ids, frozenset({"20261230-100000-deadbeef", "20261230-130000-abcdef01"}))
        self.assertEqual(
            coords,
            frozenset({
                "dialogue/2026-12-30__agy.md#20261230-110000-cafebabe",
                "my folder/2026-12-30__note.md#20261230-120000-12345678",
            }),
        )
        self.assertTrue(P.is_entry_suppressed("20261230-100000-deadbeef", None, (ids, coords)))
        self.assertTrue(
            P.is_entry_suppressed(None, "my folder/2026-12-30__note.md#20261230-120000-12345678", (ids, coords))
        )
        self.assertTrue(
            P.is_entry_suppressed(None, "other/file.md#20261230-100000-deadbeef", (ids, coords))
        )
        self.assertFalse(P.is_entry_suppressed("20261230-999999-00000000", "dialogue/a.md#20261230-999999-00000000", (ids, coords)))

        # dry_run does not mutate
        dry = P.suppress_entry("dialogue/2026-12-30__agy.md#id-new", "mistaken | duplicate", repo_root=self.root, dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        _, coords_after_dry = P.load_suppressed_entries(self.root)
        self.assertNotIn("dialogue/2026-12-30__agy.md#id-new", coords_after_dry)

        # apply appends atomically and is idempotent
        res = P.suppress_entry("dialogue/2026-12-30__agy.md#id-new", "mistaken | duplicate", repo_root=self.root)
        self.assertEqual(res["status"], "suppressed")
        self.assertIn("mistaken / duplicate", supp_file.read_text(encoding="utf-8"))
        _, coords_after = P.load_suppressed_entries(self.root)
        self.assertIn("dialogue/2026-12-30__agy.md#id-new", coords_after)

        again = P.suppress_entry("dialogue/2026-12-30__agy.md#id-new", "second call", repo_root=self.root)
        self.assertEqual(again["status"], "already_suppressed")

    def test_load_suppressed_entries_fails_closed_on_read_or_decode_error(self) -> None:
        # Absent file returns empty sets
        self.assertEqual(P.load_suppressed_entries(self.root), (frozenset(), frozenset()))

        supp_file = self.root / ".runtime" / "capture_suppressed_ids.txt"
        # Invalid UTF-8 raises PlaneError (RuntimeError)
        supp_file.write_bytes(b"\xff\xfe\xfd")
        with self.assertRaises(P.PlaneError):
            P.load_suppressed_entries(self.root)
        supp_file.unlink()

        # Directory instead of file (OSError / IsADirectoryError) raises PlaneError
        supp_file.mkdir()
        with self.assertRaises(P.PlaneError):
            P.load_suppressed_entries(self.root)
        supp_file.rmdir()

        # Simulated PermissionError raises PlaneError
        supp_file.write_text("id-1\n", encoding="utf-8")
        orig_open = os.open

        def fail_on_supp(path_arg, *args, **kwargs):
            if Path(path_arg) == supp_file:
                raise PermissionError("denied")
            return orig_open(path_arg, *args, **kwargs)

        with mock.patch("os.open", side_effect=fail_on_supp):
            with self.assertRaises(P.PlaneError):
                P.load_suppressed_entries(self.root)
        supp_file.unlink()

        # Broken/dangling symlink raises PlaneError (caught via os.lstat before open)
        try:
            os.symlink(self.root / ".runtime" / "missing_target.txt", supp_file)
        except OSError:
            pass
        else:
            with self.assertRaises(P.PlaneError):
                P.load_suppressed_entries(self.root)
            supp_file.unlink()

        # Valid symlink also raises PlaneError (symlinks disallowed)
        real_supp = self.root / ".runtime" / "real_supp.txt"
        real_supp.write_text("id-real\n", encoding="utf-8")
        try:
            os.symlink(real_supp, supp_file)
        except OSError:
            pass
        else:
            with self.assertRaises(P.PlaneError):
                P.load_suppressed_entries(self.root)

    def test_suppress_entry_rejects_malformed_targets_and_concurrent_writes(self) -> None:
        for bad_target in (
            "",
            "   ",
            "#entry",
            "  #entry",
            "a #b",
            "a\t#b",
            "line1\nline2",
            "line1\u2028line2",
            "line1\u2029line2",
            "trailing\u2028",
            "dialogue/2026-12-30.md#",
            "#id-only",
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad_target!r}"):
                P.suppress_entry(bad_target, "bad target test", repo_root=self.root)

        self.assertFalse((self.root / ".runtime" / "capture_suppressed_ids.txt").exists())

        supp_path = self.root / ".runtime" / "capture_suppressed_ids.txt"
        with mock.patch.object(P, "load_suppressed_entries", side_effect=AssertionError("should reuse supp_path")):
            dry_res = P.suppress_entry("dialogue/2026-12-30__agy.md#dry-only", "dry check", repo_root=self.root, dry_run=True)
        self.assertEqual(dry_res["status"], "dry_run")
        self.assertFalse(supp_path.exists())

        targets = [f"dialogue/2026-12-30__agy.md#concurrent-{i:02d}" for i in range(12)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(
                    lambda t: P.suppress_entry(t, "concurrent test", repo_root=self.root),
                    targets,
                )
            )
        self.assertTrue(all(r["status"] == "suppressed" for r in results))
        self.assertTrue(supp_path.with_name(f".{supp_path.name}.lock").exists())
        _, coords = P.load_suppressed_entries(self.root)
        self.assertEqual(coords, frozenset(targets))

    def test_suppress_entry_refuses_symlink_registry(self) -> None:
        real_target = (Path(self.tmp.name) / "outside_target.txt").resolve()
        real_target.write_text("# external\n", encoding="utf-8")
        supp_file = self.root / ".runtime" / "capture_suppressed_ids.txt"
        try:
            os.symlink(real_target, supp_file)
        except OSError:
            self.skipTest("symlinks unavailable in this environment")

        for dry in (True, False):
            with self.assertRaises(P.PlaneViolationError):
                P.suppress_entry("id-sym-1", "symlink check", repo_root=self.root, dry_run=dry)
        self.assertEqual(real_target.read_text(encoding="utf-8"), "# external\n")

    def test_suppress_entry_refuses_non_regular_registry_dir_and_fifo(self) -> None:
        supp_file = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_file.mkdir()
        for dry in (True, False):
            with self.assertRaises(P.PlaneError):
                P.suppress_entry("id-dir-1", "dir check", repo_root=self.root, dry_run=dry)
        supp_file.rmdir()

        if hasattr(os, "mkfifo"):
            try:
                os.mkfifo(supp_file)
            except OSError:
                pass
            else:
                try:
                    for dry in (True, False):
                        with self.assertRaises(P.PlaneError):
                            P.suppress_entry("id-fifo-1", "fifo check", repo_root=self.root, dry_run=dry)
                    with self.assertRaises(P.PlaneError):
                        P.load_suppressed_entries(self.root)
                finally:
                    supp_file.unlink()

    def test_runtime_root_logs_dot_and_overlapping_data_vault_prefix_round_trip(self) -> None:
        # (a) runtime.logs = "." when repo_root != vault_dir must not emit "."
        self._init_en_vault()
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[runtime]\nlogs = "."\n',
            encoding="utf-8",
        )
        pol_logs_dot = P.resolve_planes(self.root)
        logs_binding = next(b for b in pol_logs_dot.bindings if b.path == self.root.resolve())
        self.assertNotEqual(logs_binding.rel_path, ".")
        self.assertEqual(logs_binding.rel_path, self.root.resolve().as_posix())
        for b in pol_logs_dot.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, pol_logs_dot).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=pol_logs_dot), b.plane, b.rel_path)

        # (b) Overlapping text.vault = "data/vault" & runtime.root = "data" with explicit external vault
        ext_vault = (Path(self.tmp.name) / "ext_overlap_vault").resolve()
        for rel in (
            "00-principles",
            "01-memory/dialogue",
            "02-spaces/cognition/formal",
            "02-spaces/knowledge",
            "02-spaces/assets",
            "02-spaces/leverage",
            "02-spaces/safeguards",
            "02-spaces/state/live-notes",
            "02-spaces/state/daily",
            "02-spaces/state/timeline",
            "vault/archive",
        ):
            (ext_vault / rel).mkdir(parents=True, exist_ok=True)
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "data/vault"\n'
            'principles_layer = "data/vault/00-principles"\n'
            'memory = "data/vault/01-memory"\n'
            'spaces = "data/vault/02-spaces"\n'
            'state = "data/vault/02-spaces/state"\n'
            'cognition = "data/vault/02-spaces/cognition"\n'
            'knowledge = "data/vault/02-spaces/knowledge"\n'
            'safeguards = "data/vault/02-spaces/safeguards"\n'
            'leverage = "data/vault/02-spaces/leverage"\n'
            'assets = "data/vault/02-spaces/assets"\n'
            'views = "data/vault/02-spaces/state"\n'
            'changelog = "data/vault/evolution-log.md"\n'
            '[runtime]\nroot = "data"\nlogs = "data/logs"\ncache = "data/cache"\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nephemeral = ["data/vault/vault/archive"]\n',
            encoding="utf-8",
        )
        pol_overlap = P.resolve_planes(self.root, vault=ext_vault)
        ext_arch_path = (ext_vault / "vault" / "archive").resolve()
        ext_arch_binding = next(b for b in pol_overlap.bindings if b.path == ext_arch_path)
        self.assertEqual(P._target_candidate(ext_arch_binding.rel_path, pol_overlap).resolve(), ext_arch_path)
        self.assertEqual(P.classify_path(ext_arch_binding.rel_path, policy=pol_overlap), "ephemeral")
        for b in pol_overlap.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, pol_overlap).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=pol_overlap), b.plane, b.rel_path)

        # (c) When runtime_prefix equals vault_prefix ("data"), ambiguous relative paths fall back
        # to binding.path.as_posix() via the round-trip guard.
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\nvault = "data"\n'
            'principles_layer = "data/00-principles"\n'
            'memory = "data/01-memory"\n'
            'spaces = "data/02-spaces"\n'
            'state = "data/02-spaces/state"\n'
            'cognition = "data/02-spaces/cognition"\n'
            'knowledge = "data/02-spaces/knowledge"\n'
            'safeguards = "data/02-spaces/safeguards"\n'
            'leverage = "data/02-spaces/leverage"\n'
            'assets = "data/02-spaces/assets"\n'
            'views = "data/02-spaces/state"\n'
            'changelog = "data/evolution-log.md"\n'
            '[runtime]\nroot = "data"\nlogs = "data/logs"\ncache = "data/cache"\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "hardening.toml").write_text(
            f'[planes]\nephemeral = ["{ext_arch_path.as_posix()}"]\n',
            encoding="utf-8",
        )
        pol_same = P.resolve_planes(self.root, vault=ext_vault)
        same_arch_binding = next(b for b in pol_same.bindings if b.path == ext_arch_path)
        self.assertEqual(same_arch_binding.rel_path, ext_arch_path.as_posix())
        for b in pol_same.bindings:
            self.assertEqual(P._target_candidate(b.rel_path, pol_same).resolve(), b.path, b.rel_path)
            self.assertEqual(P.classify_path(b.rel_path, policy=pol_same), b.plane, b.rel_path)

    def test_suppressed_state_hash(self) -> None:
        # Empty on disk and empty explicit tuple -> None
        self.assertIsNone(P.suppressed_state_hash(self.root))
        self.assertIsNone(P.suppressed_state_hash(suppressed=(frozenset(), frozenset())))

        # Deterministic 12-char lowercase hex hash regardless of insertion order
        h1 = P.suppressed_state_hash(suppressed=(frozenset({"b", "a"}), frozenset({"f.md#2", "f.md#1"})))
        h2 = P.suppressed_state_hash(suppressed=(frozenset({"a", "b"}), frozenset({"f.md#1", "f.md#2"})))
        self.assertIsNotNone(h1)
        assert h1 is not None
        self.assertEqual(len(h1), 12)
        self.assertRegex(h1, r"^[0-9a-f]{12}$")
        self.assertEqual(h1, h2)

        # Distinguishes same token in ids vs coords
        h_id = P.suppressed_state_hash(suppressed=(frozenset({"tok"}), frozenset()))
        h_coord = P.suppressed_state_hash(suppressed=(frozenset(), frozenset({"tok"})))
        self.assertNotEqual(h_id, h_coord)

        # Reads from repo_root when suppressed is omitted
        P.suppress_entry("dialogue/2026-12-30__agy.md#hash-1", "hash check", repo_root=self.root)
        h_disk = P.suppressed_state_hash(self.root)
        h_expected = P.suppressed_state_hash(
            suppressed=(frozenset(), frozenset({"dialogue/2026-12-30__agy.md#hash-1"}))
        )
        self.assertEqual(h_disk, h_expected)

    def test_seal_and_gc_config_loaders_and_hub_preserved(self) -> None:
        # Direct SealConfig() constructor matches unconfigured invariant
        direct_default = CFG.SealConfig()
        self.assertEqual(direct_default.mode, "off")
        self.assertFalse(direct_default.configured)
        self.assertEqual(direct_default.grace_days, 7)

        # Absent hardening.toml -> SealConfig(mode="off", configured=False)
        absent_seal = CFG.load_seal_config(self.root)
        self.assertEqual(absent_seal, direct_default)

        absent_gc = CFG.load_gc_config(self.root)
        self.assertEqual(absent_gc.log_max_bytes, 5 * 1024 * 1024)
        self.assertEqual(absent_gc.log_rotations, 3)
        self.assertEqual(absent_gc.cursor_meta_max_bytes, 4096)

        # Present hardening.toml without [seal] -> mode="soft", configured=True
        hpath = CFG.hardening_config_path(self.root)
        hpath.write_text("[gc]\nlog_rotations = 5\n", encoding="utf-8")
        present_default = CFG.load_seal_config(self.root)
        self.assertEqual(present_default.mode, "soft")
        self.assertTrue(present_default.configured)
        gc_cfg = CFG.load_gc_config(self.root)
        self.assertEqual(gc_cfg.log_rotations, 5)

        # "none" alias -> "off", "hard" mode
        hpath.write_text('[seal]\nmode = "none"\ngrace_days = 0\n', encoding="utf-8")
        none_seal = CFG.load_seal_config(self.root)
        self.assertEqual(none_seal.mode, "off")
        self.assertEqual(none_seal.grace_days, 0)

        hpath.write_text('[seal]\nmode = "hard"\ngrace_days = 14\n', encoding="utf-8")
        hard_seal = CFG.load_seal_config(self.root)
        self.assertEqual(hard_seal.mode, "hard")
        self.assertEqual(hard_seal.grace_days, 14)

        # Invalid configs fail closed
        for bad_toml in (
            '[seal]\nmode = "ultra"\n',
            '[seal]\ngrace_days = -1\n',
            '[seal]\ngrace_days = true\n',
            '[gc]\nlog_max_bytes = 0\n',
            '[gc]\ntemp_ttl_days = false\n',
        ):
            hpath.write_text(bad_toml, encoding="utf-8")
            with self.assertRaises(ValueError):
                CFG.load_seal_config(self.root) if "[seal]" in bad_toml else CFG.load_gc_config(self.root)

        # Directory, symlink, or FIFO hardening.toml must fail closed rather than looking absent
        hpath.unlink()
        hpath.mkdir()
        with self.assertRaises(ValueError):
            CFG._load_toml_dict(hpath)
        with self.assertRaises(ValueError):
            CFG.load_seal_config(self.root)
        with self.assertRaises(ValueError):
            CFG.load_gc_config(self.root)
        hpath.rmdir()

        real_cfg = self.root / ".runtime" / "real_hardening.toml"
        real_cfg.write_text('[seal]\nmode = "soft"\n', encoding="utf-8")
        try:
            os.symlink(real_cfg, hpath)
        except OSError:
            pass
        else:
            with self.assertRaises(ValueError):
                CFG._load_toml_dict(hpath)
            with self.assertRaises(ValueError):
                CFG.load_seal_config(self.root)
            hpath.unlink()

        if hasattr(os, "mkfifo"):
            try:
                os.mkfifo(hpath)
            except OSError:
                pass
            else:
                try:
                    with self.assertRaises(ValueError):
                        CFG._load_toml_dict(hpath)
                    with self.assertRaises(ValueError):
                        CFG.load_seal_config(self.root)
                finally:
                    hpath.unlink()

        # No-O_NOFOLLOW fallback (e.g. Windows): symlink/inode swap between lstat and open raises ValueError
        hpath.write_text('[seal]\nmode = "soft"\n', encoding="utf-8")
        orig_lstat = os.lstat

        def swap_after_lstat(path_arg, *args, **kwargs):
            res = orig_lstat(path_arg, *args, **kwargs)
            if Path(path_arg) == hpath:
                hpath.unlink()
                try:
                    os.symlink(real_cfg, hpath)
                except OSError:
                    # Fallback if symlink creation is unsupported: swap to a new inode
                    hpath.write_text('[seal]\nmode = "hard"\n', encoding="utf-8")
            return res

        with mock.patch.object(os, "O_NOFOLLOW", 0, create=True):
            with mock.patch("os.lstat", side_effect=swap_after_lstat):
                with self.assertRaisesRegex(ValueError, "changed concurrently"):
                    CFG._load_toml_dict(hpath)
        if hpath.is_symlink() or hpath.exists():
            hpath.unlink()

        # _rel_posix with vault_prefix="." never emits "./..."
        rel_dot = P._rel_posix(
            (self.root / "vault" / "archive").resolve(),
            self.root.resolve(),
            self.root.resolve(),
            vault_prefix=".",
        )
        self.assertEqual(rel_dot, "repo/vault/archive")

        # Existing hub.toml loader preserved
        (self.root / ".runtime" / "hub.toml").write_text('[hub]\nhub_url = "https://hub.example.invalid"\n', encoding="utf-8")
        hub_cfg = CFG.load_config(repo_root=self.root, environ={})
        self.assertEqual(hub_cfg["hub_url"], "https://hub.example.invalid")

    def test_planes_cli_subcommands_and_contracts(self) -> None:
        self._init_en_vault()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = P.main(["--root", str(self.root), "--json", "status"])
        self.assertEqual(rc, 0)
        status_rep = json.loads(buf.getvalue())
        self.assertIn("planes", status_rep)
        self.assertIn("immutable", status_rep["planes"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = P.main(["--root", str(self.root), "--json", "classify", "vault/01-memory/dialogue/2026-12-30__agy.md"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["plane"], "immutable")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = P.main(["--root", str(self.root), "--json", "suppress", "id-cli-1", "--reason", "cli test", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["status"], "dry_run")

        # Contracts registry constants
        self.assertEqual(C.PLANE_NAMES, ("immutable", "curated", "ephemeral"))
        self.assertEqual(C.SEAL_MODES, ("off", "soft", "hard"))
        self.assertIn("daily", C.TRACE_MODES)
        self.assertEqual(C.SB_TRACE_DATE_DEFAULT_LIMIT, 50)

    def test_no_circular_imports_in_fresh_subprocesses(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO)
        snippets = (
            "import lever_secondbrain.runtime.paths; import lever_secondbrain.capture.writer; import lever_secondbrain.runtime.planes; import lever_secondbrain.runtime.config; print('ok')",
            "import lever_secondbrain.capture.writer; import lever_secondbrain.runtime.paths; import lever_secondbrain.runtime.planes; print('ok')",
            "import lever_secondbrain.runtime.planes; import lever_secondbrain.runtime.config; import lever_secondbrain.runtime.paths; import lever_secondbrain.capture.writer; print('ok')",
        )
        for code in snippets:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"failed for {code!r}: {proc.stderr}")
            self.assertEqual(proc.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
