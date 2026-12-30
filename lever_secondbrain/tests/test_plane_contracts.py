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
from pathlib import Path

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

        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[planes]\nephemeral = ["vault/02-spaces/knowledge/scratch"]\n',
            encoding="utf-8",
        )
        (self.root / ".runtime" / "hardening.toml").write_text(
            """[seal]
mode = "soft"
immutable_extra = ["vault/custom-imm"]

[planes]
immutable = ["vault/tie-imm"]
curated = ["vault/tie-curated", "vault/tie-imm"]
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

        # Core downgrade refusal (00-principles & 01-memory)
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

        # Explicit allow_core_downgrade = true unlocks override
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nallow_core_downgrade = true\nephemeral = ["vault/01-memory/dialogue"]\n',
            encoding="utf-8",
        )
        downgraded_policy = P.resolve_planes(self.root)
        self.assertEqual(P.classify_path("vault/01-memory/dialogue/2026-12-30__agy.md", policy=downgraded_policy), "ephemeral")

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

    def test_seal_and_gc_config_loaders_and_hub_preserved(self) -> None:
        # Absent hardening.toml -> SealConfig(mode="off", configured=False)
        absent_seal = CFG.load_seal_config(self.root)
        self.assertEqual(absent_seal.mode, "off")
        self.assertFalse(absent_seal.configured)
        self.assertEqual(absent_seal.grace_days, 7)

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
