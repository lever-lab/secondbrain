#!/usr/bin/env python3
"""Unit tests for cross-platform OS sealing, writer soft-seal hook, and audited surgery."""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import CaptureEntry, append_entry, validate_file
from lever_secondbrain.capture.writer import append_entries, load_paths, load_suppressed_ids
from lever_secondbrain.query import reader as QR
from lever_secondbrain.runtime import config as CFG
from lever_secondbrain.runtime import planes as P
from lever_secondbrain.runtime import seal as S
from lever_secondbrain.safeguards import integrity as IG

REPO = Path(__file__).resolve().parents[2]


def _make_stat_with_flags(base_stat: os.stat_result, st_flags: int) -> object:
    class _StatProxy:
        def __init__(self, orig: os.stat_result, flags: int) -> None:
            self.st_mode = orig.st_mode
            self.st_mtime = orig.st_mtime
            self.st_size = orig.st_size
            self.st_flags = flags

    return _StatProxy(base_stat, st_flags)


class SealCrossPlatformTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime" / "state").mkdir(parents=True)
        (self.root / ".runtime" / "logs").mkdir(parents=True)
        (self.root / ".runtime" / "cache").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

        (self.root / "vault" / "00-principles").mkdir(parents=True)
        (self.root / "vault" / "01-memory" / "dialogue").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "knowledge").mkdir(parents=True)

        self.principle = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        self.principle.write_text("# Principles\nKeep it minimal.\n", encoding="utf-8")

        self.recent_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-25__agy.md"
        self.recent_mem.write_text(
            "---\nschema: sb-mem-v2\ndate: 2026-12-25\nsource: agy\nstream: dialogue\n---\n\n"
            "## [10:00] user · id:20261225-100000-aaaa1111\n"
            "<!-- session: s1 | ts: 2026-12-25T10:00:00+08:00 -->\n"
            "Recent sensitive entry.\n\n"
            "## [10:05] assistant · id:20261225-100500-bbbb2222\n"
            "<!-- session: s1 | ts: 2026-12-25T10:05:00+08:00 -->\n"
            "Recent normal entry.\n",
            encoding="utf-8",
        )

        self.boundary_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-23__agy.md"
        self.boundary_mem.write_text(
            "---\nschema: sb-mem-v2\ndate: 2026-12-23\nsource: agy\nstream: dialogue\n---\n\n"
            "## [09:00] user · id:20261223-090000-cccc3333\n"
            "Exact day-7 grace boundary entry.\n",
            encoding="utf-8",
        )

        self.old_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-22__agy.md"
        self.old_mem.write_text(
            "---\nschema: sb-mem-v2\ndate: 2026-12-22\nsource: agy\nstream: dialogue\n---\n\n"
            "## [09:00] user · id:20261222-090000-dddd4444\n"
            "Day-8 beyond grace entry.\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        chflags_fn = getattr(os, "chflags", None)
        for cur, dirs, files in os.walk(self.base):
            for name in list(dirs) + list(files):
                p = Path(cur) / name
                if p.is_symlink():
                    continue
                if callable(chflags_fn):
                    try:
                        st = os.stat(p)
                        flags = getattr(st, "st_flags", 0)
                        if flags & S.USER_SEAL_FLAGS:
                            chflags_fn(p, flags & ~S.USER_SEAL_FLAGS)
                    except OSError:
                        pass
                try:
                    os.chmod(p, 0o755 if p.is_dir() else 0o644)
                except OSError:
                    pass
        self.tmp.cleanup()

    def test_darwin_flags_grace_boundary_and_hard_privilege_gate(self) -> None:
        flags_map: dict[Path, int] = {}
        today = dt.date(2026, 12, 30)

        def fake_stat(p: Path) -> object:
            return _make_stat_with_flags(os.stat(p), flags_map.get(p.resolve(), 0))

        def fake_chflags(p: Path, fl: int) -> None:
            flags_map[p.resolve()] = fl

        rep = S.apply_seal(
            self.root,
            mode="soft",
            grace_days=7,
            dry_run=False,
            platform_name="darwin",
            today=today,
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chflags_fn=fake_chflags,
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["targets"], 4)
        self.assertEqual(rep["sealed_readonly"], 2)  # principle (0 grace) + day-8 old_mem
        self.assertEqual(rep["sealed_append"], 2)    # day-5 recent_mem + day-7 boundary_mem

        self.assertEqual(flags_map[self.principle.resolve()], S.UF_IMMUTABLE)
        self.assertEqual(flags_map[self.old_mem.resolve()], S.UF_IMMUTABLE)
        self.assertEqual(flags_map[self.boundary_mem.resolve()], S.UF_APPEND)
        self.assertEqual(flags_map[self.recent_mem.resolve()], S.UF_APPEND)

        st_rep = S.seal_status(
            self.root,
            platform_name="darwin",
            today=today,
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chflags_fn=fake_chflags,
        )
        self.assertEqual(st_rep["effective_level"], "soft")
        self.assertEqual(st_rep["unsealed"], 0)
        self.assertEqual(st_rep["sealed_readonly"], 2)
        self.assertEqual(st_rep["sealed_append"], 2)

        # Hard mode fails closed when unprivileged
        with self.assertRaises(S.SealPrivilegeError):
            S.apply_seal(
                self.root,
                mode="hard",
                grace_days=7,
                dry_run=False,
                platform_name="darwin",
                today=today,
                stat_fn=fake_stat,  # type: ignore[arg-type]
                chflags_fn=fake_chflags,
                privileged_fn=lambda: False,
            )

        # Hard mode succeeds when privileged -> SF_APPEND / SF_IMMUTABLE
        hard_rep = S.apply_seal(
            self.root,
            mode="hard",
            grace_days=7,
            dry_run=False,
            platform_name="darwin",
            today=today,
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chflags_fn=fake_chflags,
            privileged_fn=lambda: True,
        )
        self.assertEqual(hard_rep["mode"], "hard")
        self.assertTrue(flags_map[self.principle.resolve()] & S.SF_IMMUTABLE)
        self.assertTrue(flags_map[self.old_mem.resolve()] & S.SF_IMMUTABLE)
        self.assertTrue(flags_map[self.recent_mem.resolve()] & S.SF_APPEND)

        # Unsealing hard flags requires privilege
        with self.assertRaises(S.SealPrivilegeError):
            S.unseal_paths(
                self.root,
                ["01-memory/dialogue/2026-12-25__agy.md"],
                reason="audit",
                platform_name="darwin",
                stat_fn=fake_stat,  # type: ignore[arg-type]
                chflags_fn=fake_chflags,
                privileged_fn=lambda: False,
            )

        S.unseal_paths(
            self.root,
            ["01-memory/dialogue/2026-12-25__agy.md"],
            reason="audit",
            platform_name="darwin",
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chflags_fn=fake_chflags,
            privileged_fn=lambda: True,
        )
        self.assertEqual(flags_map[self.recent_mem.resolve()] & S.ALL_SEAL_FLAGS, 0)

    def test_linux_soft_and_hard_chattr_mappings(self) -> None:
        today = dt.date(2026, 12, 30)
        chmod_calls: list[tuple[Path, int]] = []
        mode_map: dict[Path, int] = {}

        def fake_stat(p: Path) -> object:
            orig = os.stat(p)
            ov = mode_map.get(p.resolve())
            if ov is None:
                return orig
            class _ModeStat:
                st_mode = ov
                st_mtime = orig.st_mtime
                st_size = orig.st_size
                st_flags = 0
            return _ModeStat()

        def fake_chmod(p: Path, m: int) -> None:
            chmod_calls.append((p.resolve(), m))
            mode_map[p.resolve()] = stat.S_IFREG | m

        rep = S.apply_seal(
            self.root,
            mode="soft",
            grace_days=7,
            dry_run=False,
            platform_name="linux",
            today=today,
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chmod_fn=fake_chmod,
        )
        self.assertEqual(rep["sealed_readonly"], 2)
        self.assertEqual(rep["within_grace"], 2)
        self.assertIn((self.principle.resolve(), 0o444), chmod_calls)
        self.assertIn((self.old_mem.resolve(), 0o444), chmod_calls)
        self.assertNotIn((self.recent_mem.resolve(), 0o444), chmod_calls)

        st_soft = S.seal_status(
            self.root,
            platform_name="linux",
            today=today,
            stat_fn=fake_stat,  # type: ignore[arg-type]
        )
        self.assertEqual(st_soft["unsealed"], 0)
        self.assertEqual(st_soft["within_grace"], 2)
        self.assertEqual(st_soft["effective_level"], "soft")

        # Hard mode -> chattr +a / +i and lsattr inspection
        cmds: list[list[str]] = []
        attr_state: dict[str, str] = {}

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            cmds.append(list(cmd))
            if cmd[0] == "chattr":
                flag, target = cmd[1], str(Path(cmd[2]).resolve())
                if flag == "+i":
                    attr_state[target] = "----i---------e-------"
                elif flag == "+a":
                    attr_state[target] = "-----a--------e-------"
                elif flag in ("-i", "-a"):
                    attr_state.setdefault(target, "--------------e-------")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[0] == "lsattr":
                target = str(Path(cmd[2]).resolve())
                attrs = attr_state.get(target, "--------------e-------")
                return subprocess.CompletedProcess(cmd, 0, f"{attrs} {target}\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        hard_rep = S.apply_seal(
            self.root,
            mode="hard",
            grace_days=7,
            dry_run=False,
            platform_name="linux",
            today=today,
            runner=fake_runner,  # type: ignore[arg-type]
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chmod_fn=fake_chmod,
            privileged_fn=lambda: True,
        )
        self.assertEqual(hard_rep["sealed_readonly"], 2)
        self.assertEqual(hard_rep["sealed_append"], 2)
        self.assertIn(["chattr", "+i", str(self.principle.resolve())], cmds)
        self.assertIn(["chattr", "+a", str(self.recent_mem.resolve())], cmds)

        st_hard = S.seal_status(
            self.root,
            platform_name="linux",
            today=today,
            runner=fake_runner,  # type: ignore[arg-type]
            stat_fn=fake_stat,  # type: ignore[arg-type]
        )
        self.assertEqual(st_hard["effective_level"], "hard")
        self.assertEqual(st_hard["sealed_readonly"], 2)
        self.assertEqual(st_hard["sealed_append"], 2)
        self.assertEqual(st_hard["unsealed"], 0)

        cmds.clear()
        S.unseal_paths(
            self.root,
            ["01-memory/dialogue/2026-12-22__agy.md"],
            reason="fix",
            platform_name="linux",
            runner=fake_runner,  # type: ignore[arg-type]
            stat_fn=fake_stat,  # type: ignore[arg-type]
            chmod_fn=fake_chmod,
            privileged_fn=lambda: True,
        )
        self.assertIn(["chattr", "-i", "-a", str(self.old_mem.resolve())], cmds)

    def test_windows_soft_readonly_and_hard_icacls_mappings(self) -> None:
        today = dt.date(2026, 12, 30)
        ro_map: dict[Path, bool] = {}

        def fake_win_attrs(p: Path, set_ro: bool | None) -> bool:
            key = p.resolve()
            if set_ro is None:
                return ro_map.get(key, False)
            ro_map[key] = set_ro
            return set_ro

        soft_rep = S.apply_seal(
            self.root,
            mode="soft",
            grace_days=7,
            dry_run=False,
            platform_name="nt",
            today=today,
            win_attrs_fn=fake_win_attrs,
        )
        self.assertEqual(soft_rep["sealed_readonly"], 2)
        self.assertEqual(soft_rep["within_grace"], 2)
        self.assertTrue(ro_map[self.principle.resolve()])
        self.assertTrue(ro_map[self.old_mem.resolve()])
        self.assertFalse(ro_map[self.recent_mem.resolve()])

        st_soft = S.seal_status(
            self.root,
            platform_name="nt",
            today=today,
            win_attrs_fn=fake_win_attrs,
        )
        self.assertEqual(st_soft["effective_level"], "soft")
        self.assertEqual(st_soft["unsealed"], 0)

        icacls_cmds: list[list[str]] = []
        acl_map: dict[str, str] = {}

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            icacls_cmds.append(list(cmd))
            target = str(Path(cmd[1]).resolve())
            if "/grant:r" in cmd:
                grant = cmd[cmd.index("/grant:r") + 1]
                acl_map[target] = f"{target} BUILTIN\\{grant}\n"
            elif "/reset" in cmd:
                acl_map.pop(target, None)
            elif len(cmd) == 2:
                return subprocess.CompletedProcess(cmd, 0, acl_map.get(target, f"{target} Users:(F)\n"), "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        hard_rep = S.apply_seal(
            self.root,
            mode="hard",
            grace_days=7,
            dry_run=False,
            platform_name="nt",
            today=today,
            runner=fake_runner,  # type: ignore[arg-type]
            win_attrs_fn=fake_win_attrs,
            privileged_fn=lambda: True,
        )
        self.assertEqual(hard_rep["sealed_readonly"], 2)
        self.assertEqual(hard_rep["sealed_append"], 2)
        self.assertIn(["icacls", str(self.principle.resolve()), "/setowner", "Administrators"], icacls_cmds)
        self.assertIn(
            ["icacls", str(self.principle.resolve()), "/inheritance:r", "/grant:r", "Administrators:(R)"],
            icacls_cmds,
        )
        self.assertIn(
            ["icacls", str(self.recent_mem.resolve()), "/inheritance:r", "/grant:r", "Administrators:(RX,AD)"],
            icacls_cmds,
        )

        st_hard = S.seal_status(
            self.root,
            platform_name="nt",
            today=today,
            runner=fake_runner,  # type: ignore[arg-type]
            win_attrs_fn=fake_win_attrs,
        )
        self.assertEqual(st_hard["effective_level"], "hard")
        self.assertEqual(st_hard["sealed_readonly"], 2)
        self.assertEqual(st_hard["sealed_append"], 2)

        S.unseal_paths(
            self.root,
            ["01-memory/dialogue/2026-12-25__agy.md"],
            reason="admin edit",
            platform_name="nt",
            runner=fake_runner,  # type: ignore[arg-type]
            win_attrs_fn=fake_win_attrs,
            privileged_fn=lambda: True,
        )
        self.assertIn(["icacls", str(self.recent_mem.resolve()), "/reset"], icacls_cmds)

    def test_date_resolution_priority_and_symlink_protection(self) -> None:
        # 1. Frontmatter date fallback when filename has no YYYY-MM-DD prefix
        fm_file = self.root / "vault" / "01-memory" / "dialogue" / "legacy-notes.md"
        fm_file.write_text("---\nschema: sb-mem-v2\ndate: 2026-12-10\nsource: legacy\n---\n\nbody\n", encoding="utf-8")
        self.assertEqual(S._resolve_entry_date(fm_file), dt.date(2026, 12, 10))

        # 2. st_mtime fallback when neither filename nor frontmatter has a date
        plain_file = self.root / "vault" / "01-memory" / "dialogue" / "undated.md"
        plain_file.write_text("just plain text\n", encoding="utf-8")
        fixed_ts = dt.datetime(2025, 1, 15, 12, 0, 0).timestamp()
        os.utime(plain_file, (fixed_ts, fixed_ts))
        self.assertEqual(S._resolve_entry_date(plain_file), dt.date(2025, 1, 15))

        # 3. Symlinks and protected directories are never targeted
        outside = self.base / "outside.md"
        outside.write_text("outside\n", encoding="utf-8")
        link_path = self.root / "vault" / "01-memory" / "dialogue" / "escape.md"
        try:
            os.symlink(outside, link_path)
        except OSError:
            pass

        prot_dir = self.root / "vault" / "01-memory" / "ai-stop"
        prot_dir.mkdir(parents=True)
        (prot_dir / "secret.md").write_text("stop\n", encoding="utf-8")

        targets = S._collect_immutable_targets(self.root, None)
        rel_set = {t.rel_vault_posix for t in targets}
        self.assertNotIn("01-memory/dialogue/escape.md", rel_set)
        self.assertNotIn("01-memory/ai-stop/secret.md", rel_set)
        self.assertIn("01-memory/dialogue/legacy-notes.md", rel_set)

    def test_unsupported_fs_graceful_fallback(self) -> None:
        def enotsup_chflags(p: Path, fl: int) -> None:
            raise OSError(errno.ENOTSUP, "Operation not supported on filesystem")

        rep = S.apply_seal(
            self.root,
            mode="soft",
            dry_run=False,
            platform_name="darwin",
            chflags_fn=enotsup_chflags,
        )
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["unsupported_fs"])
        self.assertIn("not supported", rep["unsupported_reason"].lower())

        # apply_soft_after_write degrades without raising
        after = S.apply_soft_after_write(
            self.recent_mem,
            repo_root=self.root,
            platform_name="darwin",
            chflags_fn=enotsup_chflags,
        )
        self.assertFalse(after["ok"])
        self.assertTrue(after["unsupported_fs"])

        # Linux hard chattr ENOTSUP fallback
        def enotsup_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            return subprocess.CompletedProcess(cmd, 1, "", "chattr: Operation not supported while reading flags")

        lin_rep = S.apply_seal(
            self.root,
            mode="hard",
            dry_run=False,
            platform_name="linux",
            runner=enotsup_runner,  # type: ignore[arg-type]
            privileged_fn=lambda: True,
        )
        self.assertTrue(lin_rep["ok"])
        self.assertTrue(lin_rep["unsupported_fs"])

    def test_cli_seal_apply_defaults_to_soft_and_persists_hardening_toml(self) -> None:
        # Before applying, hardening.toml does not exist -> configured=False, mode="off"
        before_cfg = CFG.load_seal_config(self.root)
        self.assertFalse(before_cfg.configured)
        self.assertEqual(before_cfg.mode, "off")

        # Pre-populate [gc] to confirm atomic update preserves existing sections
        hpath = CFG.hardening_config_path(self.root)
        hpath.write_text("[gc]\nlog_rotations = 5\n", encoding="utf-8")
        # Remove [seal] scenario via clean file, test dry-run first
        hpath.unlink()

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_dry = S.main(["--root", str(self.root), "seal", "--json"])
        self.assertEqual(rc_dry, 0)
        dry_rep = json.loads(buf.getvalue())
        self.assertTrue(dry_rep["dry_run"])
        self.assertEqual(dry_rep["mode"], "soft")
        self.assertFalse(hpath.exists())

        # Create [gc] + [planes] and apply without --mode -> defaults to soft & preserves sections
        (self.root / "vault" / "02-spaces" / "knowledge" / "scratch").mkdir(parents=True, exist_ok=True)
        hpath.write_text('[gc]\nlog_rotations = 5\n\n[planes]\nephemeral = ["vault/02-spaces/knowledge/scratch"]\n', encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_apply = S.main(["--root", str(self.root), "seal", "--apply", "--json"])
        self.assertEqual(rc_apply, 0)
        apply_rep = json.loads(buf.getvalue())
        self.assertFalse(apply_rep["dry_run"])
        self.assertEqual(apply_rep["mode"], "soft")
        self.assertTrue(hpath.is_file())

        cfg_after = CFG.load_seal_config(self.root)
        self.assertTrue(cfg_after.configured)
        self.assertEqual(cfg_after.mode, "soft")
        self.assertEqual(cfg_after.grace_days, 7)
        gc_after = CFG.load_gc_config(self.root)
        self.assertEqual(gc_after.log_rotations, 5)
        self.assertEqual(P.classify_path("vault/02-spaces/knowledge/scratch/note.md", repo_root=self.root), "ephemeral")

    def test_writer_multi_batch_historical_backfill_and_suppressed_coordinates(self) -> None:
        # Configure soft seal
        CFG.hardening_config_path(self.root).write_text("[seal]\nmode = \"soft\"\ngrace_days = 7\n", encoding="utf-8")

        # Suppressed coordinates vs entry_ids
        (self.root / ".runtime" / "capture_suppressed_ids.txt").write_text(
            "# comment\n"
            "dialogue/2025-05-01__backfill.md#eid-coord-only  # inline note\n"
            "eid-global-suppress\n",
            encoding="utf-8",
        )
        supp_set = load_suppressed_ids(load_paths(self.root))
        self.assertIn("dialogue/2025-05-01__backfill.md#eid-coord-only", supp_set)
        self.assertIn("eid-global-suppress", supp_set)

        old_ts1 = dt.datetime(2025, 5, 1, 10, 0, 0)
        old_ts2 = dt.datetime(2025, 5, 1, 11, 0, 0)

        # Batch 1 to old date 2025-05-01 + suppressed coordinate + different file with same id
        res1 = append_entries(
            [
                CaptureEntry(old_ts1, "backfill", "user", "First backfill batch", entry_id="eid-b1"),
                CaptureEntry(old_ts1, "backfill", "user", "Suppressed by coord", entry_id="eid-coord-only"),
                CaptureEntry(old_ts1, "other-agent", "user", "Same id different file NOT suppressed", entry_id="eid-coord-only"),
                CaptureEntry(old_ts1, "other-agent", "user", "Suppressed globally", entry_id="eid-global-suppress"),
            ],
            repo_root=self.root,
        )
        self.assertEqual([r.status for r in res1], ["written", "duplicate", "written", "duplicate"])

        # Batch 2 to the SAME historical date file (must succeed even under UF_APPEND on macOS!)
        res2 = append_entry(
            CaptureEntry(old_ts2, "backfill", "assistant", "Second backfill batch to same date", entry_id="eid-b2"),
            repo_root=self.root,
        )
        self.assertEqual(res2.status, "written")
        text = res2.path.read_text(encoding="utf-8")
        self.assertIn("First backfill batch", text)
        self.assertIn("Second backfill batch to same date", text)
        self.assertNotIn("Suppressed by coord", text)

        if sys.platform == "darwin":
            flags = getattr(os.stat(res2.path), "st_flags", 0)
            self.assertTrue(flags & S.UF_APPEND)
            self.assertFalse(flags & S.UF_IMMUTABLE)

        # Non-darwin apply_soft_after_write is a safe no-op
        self.assertEqual(
            S.apply_soft_after_write(res2.path, platform_name="linux")["action"],
            "noop_append_only_unavailable",
        )
        self.assertEqual(
            S.apply_soft_after_write(res2.path, platform_name="nt")["action"],
            "noop_append_only_unavailable",
        )

        # Soft-seal failure in writer logs warning without aborting capture
        with mock.patch.object(S, "apply_soft_after_write", side_effect=OSError("mock seal failure")):
            res3 = append_entry(
                CaptureEntry(dt.datetime(2025, 5, 2, 9, 0, 0), "backfill", "user", "Third batch", entry_id="eid-b3"),
                repo_root=self.root,
            )
            self.assertEqual(res3.status, "written")

    @unittest.skipUnless(sys.platform == "darwin", "Native APFS chflags test runs on macOS")
    def test_native_apfs_soft_seal_and_surgical_extract_redact_closure(self) -> None:
        # Initialize integrity and apply native soft seal
        ig_init = IG.init_integrity(self.root)
        self.assertTrue(ig_init["ok"])

        with contextlib.redirect_stdout(io.StringIO()):
            S.main(["--root", str(self.root), "seal", "--mode", "soft", "--apply", "--json"])
        self.assertTrue(getattr(os.stat(self.principle), "st_flags", 0) & S.UF_IMMUTABLE)
        self.assertTrue(getattr(os.stat(self.recent_mem), "st_flags", 0) & S.UF_APPEND)

        # Confirm UF_IMMUTABLE blocks direct overwrite
        with self.assertRaises(PermissionError):
            self.principle.write_text("tampered\n", encoding="utf-8")

        coord1 = "dialogue/2026-12-25__agy.md#20261225-100000-aaaa1111"
        coord2 = "dialogue/2026-12-25__agy.md#20261225-100500-bbbb2222"

        # Dry-run extract touches nothing
        dry = S.unseal_and_transform(
            self.root,
            coordinate=coord1,
            action="extract",
            reason="dry check",
            dry_run=True,
        )
        self.assertEqual(dry["status"], "dry_run")
        self.assertFalse(Path(dry["export_path"]).exists())

        # Extract-out refuses immutable target_dir
        with self.assertRaises(P.PlaneViolationError):
            S.unseal_and_transform(
                self.root,
                coordinate=coord1,
                action="extract",
                reason="bad dest",
                target_dir=self.root / "vault" / "00-principles",
                dry_run=False,
            )

        # Real extract-out: unseal -> export -> tombstone -> integrity reseal -> OS reseal
        ext = S.unseal_and_transform(
            self.root,
            coordinate=coord1,
            action="extract",
            reason="promote sensitive snippet",
            dry_run=False,
        )
        self.assertEqual(ext["status"], "extracted")
        self.assertTrue(ext["integrity_resealed"])
        self.assertEqual(ext["integrity_chain_seq"], 1)

        export_file = Path(ext["export_path"])
        self.assertTrue(export_file.is_file())
        export_txt = export_file.read_text(encoding="utf-8")
        self.assertIn("Recent sensitive entry.", export_txt)
        self.assertIn(coord1, export_txt)

        mem_txt = self.recent_mem.read_text(encoding="utf-8")
        self.assertNotIn("Recent sensitive entry.", mem_txt)
        self.assertIn("[extracted to", mem_txt)
        self.assertIn("Recent normal entry.", mem_txt)

        # File is re-sealed after transform, integrity chain is green, and validator passes
        self.assertTrue(getattr(os.stat(self.recent_mem), "st_flags", 0) & S.UF_APPEND)
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])
        count, errs = validate_file(self.recent_mem)
        self.assertEqual(errs, [])
        self.assertEqual(count, 2)

        # Redact second entry
        red = S.unseal_and_transform(
            self.root,
            coordinate=coord2,
            action="redact",
            reason="PII cleanup",
            dry_run=False,
        )
        self.assertEqual(red["status"], "redacted")
        self.assertEqual(red["integrity_chain_seq"], 2)
        hit2 = QR.get_by_coordinate(coord2, repo_root=self.root)
        self.assertIsNotNone(hit2)
        assert hit2 is not None
        self.assertIn("[redacted |", hit2.content)
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])

        # Fail-closed when integrity reseal errors mid-transform -> finally STILL re-seals OS lock
        with mock.patch.object(IG, "reseal_paths", side_effect=IG.IntegrityError("forced reseal error")):
            with self.assertRaises(IG.IntegrityError):
                S.unseal_and_transform(
                    self.root,
                    coordinate="dialogue/2026-12-23__agy.md#20261223-090000-cccc3333",
                    action="redact",
                    reason="should still reseal os",
                    dry_run=False,
                )
        self.assertTrue(getattr(os.stat(self.boundary_mem), "st_flags", 0) & S.UF_APPEND)

        # Fail-closed on prior integrity corruption BEFORE touching disk
        S.unseal_paths(self.root, ["01-memory/dialogue/2026-12-22__agy.md"], reason="tamper sim")
        self.old_mem.write_text("tampered behind integrity\n", encoding="utf-8")
        with self.assertRaises(S.SealIntegrityError):
            S.unseal_and_transform(
                self.root,
                coordinate="dialogue/2026-12-23__agy.md#20261223-090000-cccc3333",
                action="redact",
                reason="must refuse",
                dry_run=False,
            )

    def test_no_circular_imports_with_seal_and_writer(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO)
        orders = (
            "import lever_secondbrain.runtime.seal, lever_secondbrain.capture.writer, lever_secondbrain.runtime.paths, lever_secondbrain.runtime.planes; print('ok')",
            "import lever_secondbrain.capture.writer, lever_secondbrain.runtime.seal, lever_secondbrain.runtime.config; print('ok')",
            "import lever_secondbrain.runtime.paths, lever_secondbrain.runtime.seal, lever_secondbrain.safeguards.integrity; print('ok')",
        )
        for code in orders:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
