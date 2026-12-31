#!/usr/bin/env python3
"""Unit tests for cross-platform OS sealing, writer soft-seal hook, and audited surgery."""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import hashlib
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
from typing import Sequence
from unittest import mock

from lever_secondbrain.capture import CaptureEntry, append_entry, validate_file
from lever_secondbrain.capture import writer as W
from lever_secondbrain.capture.writer import append_entries, load_paths, load_suppressed_ids
from lever_secondbrain.query import reader as QR
from lever_secondbrain.runtime import config as CFG
from lever_secondbrain.runtime import planes as P
from lever_secondbrain.runtime import seal as S
from lever_secondbrain.runtime.filelock import LockBusyError, file_lock
from lever_secondbrain.runtime.toml_compat import loads as load_toml_str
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


def _linux_clean_lsattr_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    if cmd and cmd[0] == "lsattr":
        target = str(cmd[-1])
        return subprocess.CompletedProcess(list(cmd), 0, f"--------------e------- {target}\n", "")
    raise AssertionError(f"unexpected command in simulated Linux runner: {cmd!r}")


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
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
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
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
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
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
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

    def test_cli_seal_requires_explicit_mode_when_unconfigured_and_preserves_sections(self) -> None:
        # Before applying, hardening.toml does not exist -> configured=False, mode="off"
        before_cfg = CFG.load_seal_config(self.root)
        self.assertFalse(before_cfg.configured)
        self.assertEqual(before_cfg.mode, "off")

        hpath = CFG.hardening_config_path(self.root)
        if hpath.exists():
            hpath.unlink()

        # Unconfigured seal without --mode refuses on both --dry-run and --apply (never silently defaults to soft)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_dry = S.main(["--root", str(self.root), "seal", "--json"])
        self.assertEqual(rc_dry, 2)
        dry_rep = json.loads(buf.getvalue())
        self.assertFalse(dry_rep["ok"])
        self.assertIn("--mode soft|hard|off", dry_rep["error"])
        self.assertFalse(hpath.exists())

        before_mode = stat.S_IMODE(self.principle.stat().st_mode)
        before_flags = getattr(self.principle.stat(), "st_flags", 0)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_apply_unconf = S.main(["--root", str(self.root), "seal", "--apply", "--json"])
        self.assertEqual(rc_apply_unconf, 2)
        apply_unconf = json.loads(buf.getvalue())
        self.assertFalse(apply_unconf["ok"])
        self.assertIn("--mode soft|hard|off", apply_unconf["error"])
        self.assertFalse(hpath.exists())
        # Target immutable file must keep exact permissions and OS flags unchanged
        self.assertEqual(stat.S_IMODE(self.principle.stat().st_mode), before_mode)
        self.assertEqual(getattr(self.principle.stat(), "st_flags", 0), before_flags)
        self.assertTrue(os.access(self.principle, os.W_OK))

        # Explicit --mode soft --dry-run previews without creating hardening.toml
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_explicit_dry = S.main(["--root", str(self.root), "seal", "--mode", "soft", "--json"])
        self.assertEqual(rc_explicit_dry, 0)
        explicit_dry_rep = json.loads(buf.getvalue())
        self.assertTrue(explicit_dry_rep["dry_run"])
        self.assertEqual(explicit_dry_rep["mode"], "soft")
        self.assertFalse(hpath.exists())

        # Create [gc] + [planes] and apply with explicit --mode soft -> persists [seal] & preserves sections
        (self.root / "vault" / "02-spaces" / "knowledge" / "scratch").mkdir(parents=True, exist_ok=True)
        hpath.write_text('[gc]\nlog_rotations = 5\n\n[planes]\nephemeral = ["vault/02-spaces/knowledge/scratch"]\n', encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_apply = S.main(["--root", str(self.root), "seal", "--mode", "soft", "--apply", "--json"])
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

        # Once configured in hardening.toml, omitting --mode uses the configured mode
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_configured_dry = S.main(["--root", str(self.root), "seal", "--json"])
        self.assertEqual(rc_configured_dry, 0)
        self.assertEqual(json.loads(buf.getvalue())["mode"], "soft")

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
        # Use today-relative dates so native CLI seal checks stay valid on any calendar date
        today_d = dt.date.today()
        recent_day = (today_d - dt.timedelta(days=2)).isoformat()
        boundary_day = (today_d - dt.timedelta(days=7)).isoformat()
        apfs_recent = self.root / "vault" / "01-memory" / "dialogue" / f"{recent_day}__apfs.md"
        apfs_recent.write_text(
            f"---\nschema: sb-mem-v2\ndate: {recent_day}\nsource: apfs\nstream: dialogue\n---\n\n"
            "## [10:00] user · id:apfs-100000-aaaa1111\n"
            f"<!-- session: s1 | ts: {recent_day}T10:00:00+08:00 -->\n"
            "Recent sensitive entry.\n\n"
            "## [10:05] assistant · id:apfs-100500-bbbb2222\n"
            f"<!-- session: s1 | ts: {recent_day}T10:05:00+08:00 -->\n"
            "Recent normal entry.\n",
            encoding="utf-8",
        )
        apfs_boundary = self.root / "vault" / "01-memory" / "dialogue" / f"{boundary_day}__apfs.md"
        apfs_boundary.write_text(
            f"---\nschema: sb-mem-v2\ndate: {boundary_day}\nsource: apfs\nstream: dialogue\n---\n\n"
            "## [09:00] user · id:apfs-090000-cccc3333\n"
            "Exact day-7 grace boundary entry.\n",
            encoding="utf-8",
        )

        # Initialize integrity and apply native soft seal
        ig_init = IG.init_integrity(self.root)
        self.assertTrue(ig_init["ok"])

        with contextlib.redirect_stdout(io.StringIO()):
            S.main(["--root", str(self.root), "seal", "--mode", "soft", "--apply", "--json"])
        self.assertTrue(getattr(os.stat(self.principle), "st_flags", 0) & S.UF_IMMUTABLE)
        self.assertTrue(getattr(os.stat(apfs_recent), "st_flags", 0) & S.UF_APPEND)

        # Confirm UF_IMMUTABLE blocks direct overwrite
        with self.assertRaises(PermissionError):
            self.principle.write_text("tampered\n", encoding="utf-8")

        coord1 = f"dialogue/{recent_day}__apfs.md#apfs-100000-aaaa1111"
        coord2 = f"dialogue/{recent_day}__apfs.md#apfs-100500-bbbb2222"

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

        mem_txt = apfs_recent.read_text(encoding="utf-8")
        self.assertNotIn("Recent sensitive entry.", mem_txt)
        self.assertIn("[extracted to", mem_txt)
        self.assertIn("Recent normal entry.", mem_txt)

        # File is re-sealed after transform, integrity chain is green, and validator passes
        self.assertTrue(getattr(os.stat(apfs_recent), "st_flags", 0) & S.UF_APPEND)
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])
        count, errs = validate_file(apfs_recent)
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
                    coordinate=f"dialogue/{boundary_day}__apfs.md#apfs-090000-cccc3333",
                    action="redact",
                    reason="should still reseal os",
                    dry_run=False,
                )
        self.assertTrue(getattr(os.stat(apfs_boundary), "st_flags", 0) & S.UF_APPEND)

        # Fail-closed on prior integrity corruption BEFORE touching disk
        S.unseal_paths(self.root, ["01-memory/dialogue/2026-12-22__agy.md"], reason="tamper sim")
        self.old_mem.write_text("tampered behind integrity\n", encoding="utf-8")
        with self.assertRaises(S.SealIntegrityError):
            S.unseal_and_transform(
                self.root,
                coordinate=f"dialogue/{boundary_day}__apfs.md#apfs-090000-cccc3333",
                action="redact",
                reason="must refuse",
                dry_run=False,
            )

    def test_collect_targets_reclassifies_subdirs_and_includes_hidden_immutable(self) -> None:
        custom_imm = self.root / "vault" / "custom-imm"
        (custom_imm / "curated-sub").mkdir(parents=True)
        (custom_imm / "ephemeral-sub").mkdir(parents=True)
        (custom_imm / ".hidden-dir").mkdir(parents=True)
        (custom_imm / ".hidden-imm.md").write_text("# hidden immutable\n", encoding="utf-8")
        (custom_imm / ".hidden-dir" / "inside.md").write_text("# hidden dir immutable\n", encoding="utf-8")
        (custom_imm / ".DS_Store").write_text("ds\n", encoding="utf-8")
        (custom_imm / "curated-sub" / "editable.md").write_text("# curated\n", encoding="utf-8")
        (custom_imm / "ephemeral-sub" / "cache.md").write_text("# ephemeral\n", encoding="utf-8")

        CFG.hardening_config_path(self.root).write_text(
            '[planes]\n'
            'immutable = ["vault/custom-imm"]\n'
            'curated = ["vault/custom-imm/curated-sub"]\n'
            'ephemeral = ["vault/custom-imm/ephemeral-sub"]\n',
            encoding="utf-8",
        )
        targets = {t.rel_vault_posix: t for t in S._collect_immutable_targets(self.root, None)}
        self.assertIn("custom-imm/.hidden-imm.md", targets)
        self.assertIn("custom-imm/.hidden-dir/inside.md", targets)
        self.assertNotIn("custom-imm/.DS_Store", targets)
        self.assertNotIn("custom-imm/curated-sub/editable.md", targets)
        self.assertNotIn("custom-imm/ephemeral-sub/cache.md", targets)
        self.assertEqual(targets["custom-imm/.hidden-imm.md"].seal_mode, "readonly")

    def test_linux_chattr_switch_rollback_and_hard_to_off_verification(self) -> None:
        today = dt.date(2026, 12, 30)
        attr_state: dict[str, str] = {
            str(self.principle.resolve()): "--------------e-------",
            str(self.recent_mem.resolve()): "-----a--------e-------",
            str(self.boundary_mem.resolve()): "-----a--------e-------",
            str(self.old_mem.resolve()): "-----a--------e-------",
        }
        fail_add_i = {"armed": True}

        def rollback_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            if cmd[0] == "lsattr":
                target = str(Path(cmd[2]).resolve())
                return subprocess.CompletedProcess(cmd, 0, f"{attr_state[target]} {target}\n", "")
            if cmd[0] == "chattr":
                flags = [arg for arg in cmd[1:-1] if arg.startswith(("+", "-"))]
                target = str(Path(cmd[-1]).resolve())
                for flag in flags:
                    if flag == "+i" and fail_add_i["armed"] and target == str(self.old_mem.resolve()):
                        return subprocess.CompletedProcess(cmd, 1, "", "chattr: simulated +i failure")
                    if flag == "+i":
                        attr_state[target] = "----i---------e-------"
                    elif flag == "+a":
                        attr_state[target] = "-----a--------e-------"
                    elif flag in ("-i", "-a"):
                        cur = attr_state[target]
                        ch = flag[1]
                        attr_state[target] = cur.replace(ch, "-")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected cmd: {cmd}")

        # Switching old_mem +a -> +i fails on +i and MUST roll back +a & raise SealError without persisting hardening.toml
        hpath = CFG.hardening_config_path(self.root)
        with self.assertRaises(S.SealError) as ctx:
            S.apply_seal(
                self.root,
                mode="hard",
                grace_days=7,
                dry_run=False,
                platform_name="linux",
                today=today,
                runner=rollback_runner,  # type: ignore[arg-type]
                privileged_fn=lambda: True,
            )
        self.assertIn("restored and verified", str(ctx.exception))
        self.assertIn("a", attr_state[str(self.old_mem.resolve())])
        self.assertFalse(hpath.exists())

        # Now allow +i to succeed, persist hard config, then verify hard -> off clears +i/+a
        fail_add_i["armed"] = False
        S.apply_seal(
            self.root,
            mode="hard",
            grace_days=7,
            dry_run=False,
            platform_name="linux",
            today=today,
            runner=rollback_runner,  # type: ignore[arg-type]
            privileged_fn=lambda: True,
        )
        self.assertTrue(hpath.is_file())

        # Unprivileged hard -> off is refused without persisting config
        with self.assertRaises(S.SealPrivilegeError):
            S.apply_seal(
                self.root,
                mode="off",
                dry_run=False,
                platform_name="linux",
                runner=rollback_runner,  # type: ignore[arg-type]
                privileged_fn=lambda: False,
            )
        self.assertEqual(CFG.load_seal_config(self.root).mode, "hard")

        # Privileged hard -> off runs chattr -i -a and verifies via lsattr
        off_rep = S.apply_seal(
            self.root,
            mode="off",
            dry_run=False,
            platform_name="linux",
            runner=rollback_runner,  # type: ignore[arg-type]
            privileged_fn=lambda: True,
        )
        self.assertEqual(off_rep["unsealed"], 4)
        for p in (self.principle, self.recent_mem, self.boundary_mem, self.old_mem):
            self.assertNotIn("i", attr_state[str(p.resolve())])
            self.assertNotIn("a", attr_state[str(p.resolve())])
        self.assertEqual(CFG.load_seal_config(self.root).mode, "off")

    def test_windows_acl_owner_verification_and_hard_to_off_restoration(self) -> None:
        today = dt.date(2026, 12, 30)
        # Path containing "(R)" + Users:(R) must NOT pass as hard Administrators:(R)
        weird_dir = self.root / "vault" / "01-memory" / "dir(R)"
        weird_dir.mkdir(parents=True)
        weird_file = weird_dir / "2026-12-20__win.md"
        weird_file.write_text("---\ndate: 2026-12-20\n---\n\nwin\n", encoding="utf-8")

        def spoofed_icacls(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Users:(R)\n", "")

        st_spoof, lvl_spoof, _u, _r = S._inspect_file_seal(
            weird_file,
            "nt",
            "hard",
            runner=spoofed_icacls,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "Administrators",
        )
        self.assertNotEqual(lvl_spoof, "hard")
        self.assertEqual(st_spoof, "unsealed")

        # Wrong owner must return unverified even if Administrators:(R) ACE exists
        def admin_acl_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Administrators:(R)\n", "")

        st_bad_owner, lvl_bad_owner, _u2, reason_bad_owner = S._inspect_file_seal(
            weird_file,
            "nt",
            "hard",
            runner=admin_acl_runner,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "DESKTOP\\NormalUser",
        )
        self.assertEqual(st_bad_owner, "unverified")
        self.assertEqual(lvl_bad_owner, "none")
        self.assertIn("owner", reason_bad_owner or "")

        # Full hard -> off transition via icacls /reset; fails without persisting if /reset fails
        acl_state: dict[str, str] = {}
        reset_fail = {"armed": False}

        def win_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            if "/grant:r" in cmd:
                grant = cmd[cmd.index("/grant:r") + 1]
                acl_state[target] = f"{target} BUILTIN\\{grant}\n"
            elif "/reset" in cmd:
                if reset_fail["armed"]:
                    return subprocess.CompletedProcess(cmd, 5, "", "Access is denied")
                acl_state[target] = f"{target} BUILTIN\\Administrators:(F)\n"
            elif len(cmd) == 2:
                return subprocess.CompletedProcess(cmd, 0, acl_state.get(target, f"{target} BUILTIN\\Users:(F)\n"), "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        S.apply_seal(
            self.root,
            mode="hard",
            grace_days=7,
            dry_run=False,
            platform_name="nt",
            today=today,
            runner=win_runner,  # type: ignore[arg-type]
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
            privileged_fn=lambda: True,
        )
        self.assertEqual(CFG.load_seal_config(self.root).mode, "hard")

        # Failed /reset must NOT persist mode="off"
        reset_fail["armed"] = True
        with self.assertRaises(S.SealError):
            S.apply_seal(
                self.root,
                mode="off",
                dry_run=False,
                platform_name="nt",
                runner=win_runner,  # type: ignore[arg-type]
                win_attrs_fn=lambda _p, _v: False,
                win_owner_fn=lambda _p: "BUILTIN\\Administrators",
                privileged_fn=lambda: True,
            )
        self.assertEqual(CFG.load_seal_config(self.root).mode, "hard")

        # Successful /reset restores ACL and persists mode="off"
        reset_fail["armed"] = False
        rep_off = S.apply_seal(
            self.root,
            mode="off",
            dry_run=False,
            platform_name="nt",
            runner=win_runner,  # type: ignore[arg-type]
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
            privileged_fn=lambda: True,
        )
        self.assertEqual(rep_off["unsealed"], 5)
        self.assertEqual(CFG.load_seal_config(self.root).mode, "off")

    def test_seal_status_handles_per_file_permission_error_and_persists_quoted_toml(self) -> None:
        # Per-file PermissionError on stat_fn must record error without aborting scan
        CFG.hardening_config_path(self.root).write_text(
            '"quoted.top" = 42\n\n'
            '[seal]\nmode = "soft"\ngrace_days = 7\n\n'
            '[custom."a.b"]\nflag = true\n"k.with.dot" = "ok"\n',
            encoding="utf-8",
        )
        orig_stat = os.stat
        bad_target = self.old_mem.resolve()

        def partial_perm_stat(p: Path) -> os.stat_result:
            if p.resolve() == bad_target:
                raise PermissionError(errno.EACCES, "mock per-file permission denied")
            return orig_stat(p)

        st = S.seal_status(
            self.root,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            stat_fn=partial_perm_stat,
        )
        self.assertEqual(st["immutable_files"], 4)
        self.assertGreaterEqual(st["unverified"], 1)
        self.assertTrue(any("permission denied" in item["error"].lower() for item in st["errors"]))

        # Persist [seal] via seal --apply and confirm quoted keys and non-[seal] sections are preserved identically
        with contextlib.redirect_stdout(io.StringIO()):
            rc = S.main(["--root", str(self.root), "seal", "--mode", "soft", "--grace-days", "10", "--apply", "--json"])
        self.assertEqual(rc, 0)
        parsed = load_toml_str(CFG.hardening_config_path(self.root).read_text(encoding="utf-8"))
        self.assertEqual(parsed["quoted.top"], 42)
        self.assertEqual(parsed["custom"]["a.b"], {"flag": True, "k.with.dot": "ok"})
        self.assertEqual(parsed["seal"]["grace_days"], 10)

    def test_writer_soft_seal_before_cursor_failure_and_fail_closed_suppressed(self) -> None:
        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")

        events: list[str] = []

        def tracked_soft_seal(path: Path, **kw: object) -> dict[str, object]:
            events.append(f"seal:{path.name}")
            return {"ok": True, "applied": True}

        def failing_cursor(*_a: object, **_kw: object) -> None:
            events.append("cursor_fail")
            raise OSError("simulated cursor disk failure")

        with mock.patch.object(S, "apply_soft_after_write", side_effect=tracked_soft_seal), \
             mock.patch.object(W, "_update_cursors_batch", side_effect=failing_cursor):
            with self.assertRaises(OSError):
                append_entry(
                    CaptureEntry(dt.datetime(2026, 12, 30, 12, 0, 0), "agy", "user", "Body", entry_id="eid-cur-fail"),
                    repo_root=self.root,
                )
        self.assertEqual(events, ["seal:2026-12-30__agy.md", "cursor_fail"])

        # Existing corrupt/unreadable capture_suppressed_ids.txt must fail closed
        supp_path = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_path.write_bytes(b"\xff\xfe\xfa")
        with self.assertRaises(UnicodeDecodeError):
            load_suppressed_ids(load_paths(self.root))

    def test_unseal_and_transform_hardening_guards_and_rollback(self) -> None:
        # Use a CRLF + U+2028 + whitespace-sensitive file in 01-memory
        special_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-24__crlf.md"
        raw_content = (
            b"---\r\nschema: sb-mem-v2\r\ndate: 2026-12-24\r\nsource: crlf\r\nstream: dialogue\r\n---\r\n\r\n"
            b"## [08:00] user \xc2\xb7 id:eid-keep-1\r\n"
            b"Untouched line\xe2\x80\xa8with unicode sep.\r\n\r\n"
            b"## [08:05] user \xc2\xb7 id:eid-target-2\r\n"
            b"<!-- session: s-crlf | ts: 2026-12-24T08:05:00+08:00 -->\r\n"
            b"    indented body  \r\n"
            b"second line\r\n\r\n"
            b"## [08:10] assistant \xc2\xb7 id:eid-keep-3\r\n"
            b"Trailing untouched.\r\n"
        )
        special_mem.write_bytes(raw_content)

        IG.init_integrity(self.root)
        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")

        coord = "dialogue/2026-12-24__crlf.md#eid-target-2"

        # 1. Reject ephemeral destination (.runtime/tmp)
        with self.assertRaises(P.PlaneViolationError):
            S.unseal_and_transform(
                self.root,
                coordinate=coord,
                action="extract",
                reason="ephemeral forbidden",
                target_dir=self.root / ".runtime" / "tmp" / "exports",
                dry_run=False,
            )

        # 2. Acquire the exact capture lock during mutation
        paths = load_paths(self.root)
        lock_key = hashlib.sha256(str(special_mem).encode("utf-8")).hexdigest()[:16]
        expected_lock = paths["cache"] / "locks" / f"capture-{lock_key}.lock"
        with file_lock(expected_lock):
            # Verify another non-blocking acquire on expected_lock contends
            with self.assertRaises(LockBusyError):
                with file_lock(expected_lock, blocking=False):
                    pass

        # 3. Partial unseal failure inside try/finally restores original Linux hard protection
        linux_attrs = {str(special_mem.resolve()): "-----a--------e-------"}

        def partial_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[-1]).resolve())
            if cmd[0] == "lsattr":
                return subprocess.CompletedProcess(cmd, 0, f"{linux_attrs[target]} {target}\n", "")
            if cmd[0] == "chattr":
                flag = cmd[1]
                if flag == "-i":
                    linux_attrs[target] = linux_attrs[target].replace("i", "-")
                elif flag == "+a":
                    linux_attrs[target] = "-----a--------e-------"
                elif flag == "+i":
                    linux_attrs[target] = "----i---------e-------"
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(cmd)

        def fail_chmod(_p: Path, _m: int) -> None:
            raise OSError(errno.EIO, "simulated chmod failure mid-unseal")

        def ro_stat(p: Path) -> object:
            orig = os.stat(p)
            class _ROStat:
                st_mode = stat.S_IFREG | 0o444
                st_mtime = orig.st_mtime
                st_size = orig.st_size
                st_flags = 0
            return _ROStat()

        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "hard"\ngrace_days = 7\n', encoding="utf-8")
        with self.assertRaises(OSError):
            S.unseal_and_transform(
                self.root,
                coordinate=coord,
                action="redact",
                reason="partial unseal test",
                dry_run=False,
                platform_name="linux",
                today=dt.date(2026, 12, 30),
                runner=partial_runner,  # type: ignore[arg-type]
                stat_fn=ro_stat,  # type: ignore[arg-type]
                chmod_fn=fail_chmod,
                privileged_fn=lambda: True,
            )
        # Restore mode to soft for subsequent tests and verify linux_attrs stayed +a
        self.assertIn("a", linux_attrs[str(special_mem.resolve())])
        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")

        # 4. Failed integrity reseal rolls back source bytes AND unlinks created export file
        export_dir = self.root / "vault" / "02-spaces" / "curated-exports"
        with mock.patch.object(IG, "reseal_paths", side_effect=IG.IntegrityError("reseal boom")):
            with self.assertRaises(IG.IntegrityError):
                S.unseal_and_transform(
                    self.root,
                    coordinate=coord,
                    action="extract",
                    reason="rollback check",
                    target_dir=export_dir,
                    dry_run=False,
                    platform_name="linux",
                    runner=_linux_clean_lsattr_runner,
                )
        self.assertEqual(special_mem.read_bytes(), raw_content)
        self.assertEqual(list(export_dir.glob("*.md")), [])
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])

        # 5. Failed OS re-seal verification raises explicit SealError and rolls back source & integrity
        with mock.patch.object(S, "_verify_effective_seal", return_value="mock OS re-seal missing"):
            with self.assertRaises(S.SealError) as re_ctx:
                S.unseal_and_transform(
                    self.root,
                    coordinate=coord,
                    action="redact",
                    reason="reseal check",
                    dry_run=False,
                    platform_name="linux",
                    runner=_linux_clean_lsattr_runner,
                )
        self.assertIn("mock OS re-seal missing", str(re_ctx.exception))
        self.assertIn("rolled back", str(re_ctx.exception))
        self.assertEqual(special_mem.read_bytes(), raw_content)
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])

        # Re-initialize fresh file for clean extract + CRLF preservation + collision + repeat-guard test
        special_mem.chmod(0o644)
        special_mem.write_bytes(raw_content)
        IG.init_integrity(self.root, force=True)

        # Pre-create collision file to test O_CREAT|O_EXCL unique naming
        export_dir.mkdir(parents=True, exist_ok=True)
        existing_collision = export_dir / "2026-12-24__crlf__eid-target-2.md"
        existing_collision.write_text("existing export\n", encoding="utf-8")

        ext = S.unseal_and_transform(
            self.root,
            coordinate=coord,
            action="extract",
            reason="preserve bytes",
            target_dir=export_dir,
            dry_run=False,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            runner=_linux_clean_lsattr_runner,
        )
        self.assertTrue(ext["ok"])
        self.assertEqual(existing_collision.read_text(encoding="utf-8"), "existing export\n")
        actual_export = Path(ext["export_path"])
        self.assertEqual(actual_export.name, "2026-12-24__crlf__eid-target-2__2.md")
        exp_text = actual_export.read_text(encoding="utf-8")
        self.assertIn("    indented body  \nsecond line", exp_text)

        # Untouched CRLF entries and U+2028 stay byte-for-byte identical
        after_bytes = special_mem.read_bytes()
        self.assertIn(b"Untouched line\xe2\x80\xa8with unicode sep.\r\n\r\n", after_bytes)
        self.assertIn(b"## [08:10] assistant \xc2\xb7 id:eid-keep-3\r\nTrailing untouched.\r\n", after_bytes)
        self.assertIn(b"<!-- sb-extracted | ts:", after_bytes)
        self.assertIn(b"[extracted to 02-spaces/curated-exports/2026-12-24__crlf__eid-target-2__2.md |", after_bytes)
        self.assertIn("2026-12-24__crlf__eid-target-2__2.md", ext["tombstone"])

        # Repeated extraction / redaction on tombstoned entry MUST fail
        with self.assertRaises(S.SealError) as rep_ctx:
            S.unseal_and_transform(
                self.root,
                coordinate=coord,
                action="extract",
                reason="second attempt",
                target_dir=export_dir,
                dry_run=False,
                platform_name="linux",
                today=dt.date(2026, 12, 30),
                runner=_linux_clean_lsattr_runner,
            )
        self.assertIn("already transformed", str(rep_ctx.exception))

    def test_windows_unverified_owner_none_and_ambiguous_acl(self) -> None:
        def admin_acl(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Administrators:(R)\n", "")

        st, lvl, _u, reason = S._inspect_file_seal(
            self.old_mem,
            "nt",
            "hard",
            runner=admin_acl,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: None,
        )
        self.assertEqual(st, "unverified")
        self.assertEqual(lvl, "none")
        self.assertIn("owner", (reason or "").lower())

        # Ambiguous/inherited ACL flags like (I) or unknown line must return unverified
        def inherited_acl(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Administrators:(I)(R)\n", "")

        st2, lvl2, _u2, reason2 = S._inspect_file_seal(
            self.old_mem,
            "nt",
            "hard",
            runner=inherited_acl,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
        )
        self.assertEqual(st2, "unverified")
        self.assertEqual(lvl2, "none")
        self.assertIn("inherited", (reason2 or "").lower())

    def test_discovery_errors_nondict_seal_and_read_oserror_propagation(self) -> None:
        # 1. os.walk onerror records discovery_errors / unverified in seal_status
        locked_sub = self.root / "vault" / "01-memory" / "locked-subtree"
        locked_sub.mkdir(parents=True)
        (locked_sub / "2026-12-30__x.md").write_text("hidden\n", encoding="utf-8")

        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")
        orig_walk = os.walk

        def walk_with_err(top: object, **kw: object):  # type: ignore[no-untyped-def]
            if Path(str(top)).resolve() == (self.root / "vault" / "01-memory").resolve():
                onerror = kw.get("onerror")
                if callable(onerror):
                    onerror(PermissionError(errno.EACCES, "cannot scandir", str(locked_sub)))
            yield from orig_walk(top, **kw)

        with mock.patch.object(os, "walk", side_effect=walk_with_err):
            st = S.seal_status(self.root, platform_name="linux", today=dt.date(2026, 12, 30))
        self.assertGreaterEqual(len(st["discovery_errors"]), 1)
        self.assertGreaterEqual(st["unverified"], 1)
        self.assertTrue(any("locked-subtree" in e["path"] for e in st["discovery_errors"]))

        # Explicit paths= failure raises SealError visibly
        with self.assertRaises(S.SealError):
            S._collect_immutable_targets(self.root, None, explicit_paths=[self.root / "vault" / "01-memory" / ".DS_Store"])

        # 2. Non-dict [seal] in hardening.toml refuses overwrite with SealError
        CFG.hardening_config_path(self.root).write_text('seal = "soft"\n', encoding="utf-8")
        with self.assertRaises(S.SealError) as sd_ctx:
            S._persist_seal_config(self.root, mode="soft", grace_days=7)
        self.assertIn("[seal] must be a table", str(sd_ctx.exception))

        # 3. Non-permission OSError during _resolve_entry_date propagates as unverified error
        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")
        undated = self.root / "vault" / "01-memory" / "dialogue" / "undated-eio.md"
        undated.write_text("---\ndate: 2026-12-20\n---\n\nx\n", encoding="utf-8")
        orig_open = Path.open

        def eio_open(self_p: Path, *a: object, **kw: object):  # type: ignore[no-untyped-def]
            if self_p.resolve() == undated.resolve():
                raise OSError(errno.EIO, "simulated disk I/O error")
            return orig_open(self_p, *a, **kw)

        with mock.patch.object(Path, "open", eio_open):
            st_eio = S.seal_status(self.root, platform_name="linux", today=dt.date(2026, 12, 30))
        self.assertGreaterEqual(st_eio["unverified"], 1)
        self.assertTrue(any("simulated disk I/O error" in e["error"] for e in st_eio["errors"]))

    def test_concurrent_integrity_init_preserved_rollback_mixed_eol_and_no_eol(self) -> None:
        # 1. Mixed EOL (\r\n and \n inside same entry body) + escaped heading + unterminated final entry without EOL
        mixed_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-24__mixed.md"
        mixed_bytes = (
            b"---\r\nschema: sb-mem-v2\r\ndate: 2026-12-24\r\nsource: mixed\r\nstream: dialogue\r\n---\r\n\r\n"
            b"## [09:00] user \xc2\xb7 id:eid-mix-1\r\n"
            b"line one crlf\r\n"
            b"line two lf\n"
            b"\\## [09:00] user \xc2\xb7 id:fake-inner\r\n\r\n"
            b"## [09:05] assistant \xc2\xb7 id:eid-no-eol"
        )
        mixed_mem.write_bytes(mixed_bytes)

        export_dir = self.root / "vault" / "02-spaces" / "curated-exports"
        # Concurrent integrity init right when file_lock is entered
        orig_file_lock = S.file_lock
        init_done = {"ran": False}

        @contextlib.contextmanager
        def lock_then_init(p: Path, **kw: object):  # type: ignore[no-untyped-def]
            with orig_file_lock(p, **kw):
                if not init_done["ran"] and p.name.startswith("capture-"):
                    init_done["ran"] = True
                    IG.init_integrity(self.root)
                yield

        with mock.patch.object(S, "file_lock", side_effect=lock_then_init):
            res_mix = S.unseal_and_transform(
                self.root,
                coordinate="dialogue/2026-12-24__mixed.md#eid-mix-1",
                action="extract",
                reason="mixed eol check",
                target_dir=export_dir,
                dry_run=False,
                platform_name="linux",
                today=dt.date(2026, 12, 30),
                runner=_linux_clean_lsattr_runner,
            )
        self.assertTrue(res_mix["integrity_resealed"])
        self.assertEqual(res_mix["integrity_chain_seq"], 1)
        exp_bytes = Path(res_mix["export_path"]).read_bytes()
        self.assertIn(b"line one crlf\r\nline two lf\n## [09:00] user \xc2\xb7 id:fake-inner\r\n", exp_bytes)

        # 2. Unterminated final entry without trailing EOL inserts EOL before marker comment
        res_no_eol = S.unseal_and_transform(
            self.root,
            coordinate="dialogue/2026-12-24__mixed.md#eid-no-eol",
            action="redact",
            reason="no eol check",
            dry_run=False,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            runner=_linux_clean_lsattr_runner,
        )
        self.assertTrue(res_no_eol["ok"])
        after_no_eol = mixed_mem.read_bytes()
        self.assertIn(b"## [09:05] assistant \xc2\xb7 id:eid-no-eol\n<!-- sb-redacted | ts:", after_no_eol)

        # 3. Failed source rollback MUST preserve created_export_path and report recovery path
        mixed_mem.write_bytes(mixed_bytes)
        IG.init_integrity(self.root, force=True)
        orig_atomic = S._atomic_write_bytes
        write_calls = {"n": 0}

        def fail_on_rollback(p: Path, data: bytes) -> None:
            if p.resolve() == mixed_mem.resolve():
                write_calls["n"] += 1
                if write_calls["n"] == 2:
                    raise OSError(errno.EIO, "rollback disk failure")
            orig_atomic(p, data)

        with mock.patch.object(IG, "reseal_paths", side_effect=IG.IntegrityError("reseal failed")), \
             mock.patch.object(S, "_atomic_write_bytes", side_effect=fail_on_rollback):
            with self.assertRaises(S.SealError) as rb_ctx:
                S.unseal_and_transform(
                    self.root,
                    coordinate="dialogue/2026-12-24__mixed.md#eid-mix-1",
                    action="extract",
                    reason="preserve export on rollback failure",
                    target_dir=export_dir,
                    dry_run=False,
                    platform_name="linux",
                    today=dt.date(2026, 12, 30),
                    runner=_linux_clean_lsattr_runner,
                )
        msg = str(rb_ctx.exception)
        self.assertIn("reseal failed", msg)
        self.assertIn("rollback disk failure", msg)
        self.assertIn("preserved export copy for recovery", msg)
        # Export file is still on disk for recovery
        recovered_exports = list(export_dir.glob("2026-12-24__mixed__eid-mix-1*.md"))
        self.assertGreaterEqual(len(recovered_exports), 2)

        # 4. Symlinked capture_suppressed_ids.txt fails closed via os.lstat
        supp_path = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_path.unlink(missing_ok=True)
        try:
            os.symlink(self.root / "nonexistent-target.txt", supp_path)
        except OSError:
            pass
        else:
            with self.assertRaises(OSError):
                load_suppressed_ids(load_paths(self.root))

    def test_polish_edge_cases_lsattr_toml_lstat_mixed_batch_and_eof_eol(self) -> None:
        # 1. Empty / malformed lsattr stdout returns None and marks seal_status unverified (no chmod fallback)
        CFG.hardening_config_path(self.root).write_text('[seal]\nmode = "hard"\ngrace_days = 7\n', encoding="utf-8")
        self.principle.chmod(0o444)

        def empty_lsattr(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            return subprocess.CompletedProcess(cmd, 0, "", "")

        st_empty = S.seal_status(
            self.root,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            runner=empty_lsattr,  # type: ignore[arg-type]
        )
        self.assertGreaterEqual(st_empty["unverified"], 1)
        self.assertTrue(all(item["state"] == "unverified" for item in st_empty["files"]))

        # 2. [[array]] TOML scalar-after-table ordering & nested [[array.nested]] preservation
        hpath = CFG.hardening_config_path(self.root)
        hpath.write_text(
            '[seal]\nmode = "soft"\ngrace_days = 7\n\n'
            '[[rules]]\n[rules.meta]\nowner = "sec"\n[[rules]]\nname = "r2"\n[rules.sub]\nk = 1\n'
            '[[rules.nested]]\nid = 9\n',
            encoding="utf-8",
        )
        # Re-serialize via _persist_seal_config and ensure scalar fields remain on [[rules]] (not [rules.meta])
        S._persist_seal_config(self.root, mode="soft", grace_days=5)
        reparsed = load_toml_str(hpath.read_text(encoding="utf-8"))
        self.assertEqual(reparsed["seal"]["grace_days"], 5)
        self.assertEqual(reparsed["rules"][1]["name"], "r2")
        self.assertEqual(reparsed["rules"][1]["sub"], {"k": 1})
        self.assertEqual(reparsed["rules"][1]["nested"], [{"id": 9}])

        # 3. os.lstat config error (symlink or directory hardening.toml) raises SealError
        hpath.unlink()
        hpath.mkdir()
        with self.assertRaises(S.SealError):
            S._persist_seal_config(self.root, mode="soft", grace_days=7)
        hpath.rmdir()
        try:
            os.symlink(self.root / "missing.toml", hpath)
        except OSError:
            pass
        else:
            with self.assertRaises(S.SealError):
                S._persist_seal_config(self.root, mode="soft", grace_days=7)
            hpath.unlink()

        # 4. Inconclusive off probes & incomplete hard -> off returning ok=False without persisting
        hpath.write_text('[seal]\nmode = "hard"\ngrace_days = 7\n', encoding="utf-8")
        with self.assertRaises(S.SealError):
            S.apply_seal(
                self.root,
                mode="off",
                dry_run=False,
                platform_name="linux",
                runner=empty_lsattr,  # type: ignore[arg-type]
                privileged_fn=lambda: True,
            )
        self.assertEqual(CFG.load_seal_config(self.root).mode, "hard")

        def fail_icacls(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            return subprocess.CompletedProcess(cmd, 1, "", "icacls error")

        with self.assertRaises(S.SealError):
            S.apply_seal(
                self.root,
                mode="off",
                dry_run=False,
                platform_name="nt",
                runner=fail_icacls,  # type: ignore[arg-type]
                privileged_fn=lambda: True,
            )

        # Incomplete hard -> off returning ok=False when discovery_errors/skipped occurs (e.g. macOS ENOTSUP on chflags)
        def enotsup_chflags(_p: Path, _f: int) -> None:
            raise OSError(errno.ENOTSUP, "not supported")

        inc_rep = S.apply_seal(
            self.root,
            mode="off",
            dry_run=False,
            platform_name="darwin",
            stat_fn=lambda p: _make_stat_with_flags(os.stat(p), S.SF_IMMUTABLE),  # type: ignore[arg-type]
            chflags_fn=enotsup_chflags,
            privileged_fn=lambda: True,
        )
        self.assertFalse(inc_rep["ok"])
        self.assertEqual(CFG.load_seal_config(self.root).mode, "hard")

        # 5. macOS off re-stat verification catches flags not cleared
        with self.assertRaises(S.SealError) as mac_ctx:
            S.apply_seal(
                self.root,
                mode="off",
                dry_run=False,
                platform_name="darwin",
                stat_fn=lambda p: _make_stat_with_flags(os.stat(p), S.UF_IMMUTABLE),  # type: ignore[arg-type]
                chflags_fn=lambda _p, _f: None,  # no-op so re-stat still shows UF_IMMUTABLE
                privileged_fn=lambda: True,
            )
        self.assertIn("did not clear seal flags", str(mac_ctx.exception))

        # 6. Mixed soft + hard batch unseal_paths only runs hard reset/chattr on the hard file
        hpath.write_text('[seal]\nmode = "soft"\ngrace_days = 7\n', encoding="utf-8")
        batch_cmds: list[list[str]] = []

        def mixed_win_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            batch_cmds.append(list(cmd))
            target = str(Path(cmd[1]).resolve())
            if len(cmd) == 2:
                if target == str(self.principle.resolve()):
                    return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Administrators:(R)\n", "")
                return subprocess.CompletedProcess(cmd, 0, f"{target} BUILTIN\\Users:(F)\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        unseal_rep = S.unseal_paths(
            self.root,
            [self.principle, self.recent_mem],
            reason="mixed batch",
            platform_name="nt",
            runner=mixed_win_runner,  # type: ignore[arg-type]
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
            privileged_fn=lambda: True,
        )
        self.assertTrue(unseal_rep["hard_detected"])
        self.assertIn(["icacls", str(self.principle.resolve()), "/reset"], batch_cmds)
        self.assertNotIn(["icacls", str(self.recent_mem.resolve()), "/reset"], batch_cmds)

        # 7. Non-write permission bits preserved on Linux soft readonly (0o750 -> 0o550)
        chmod_seen: list[tuple[Path, int]] = []

        def exec_stat(p: Path) -> object:
            orig = os.stat(p)
            class _ExecStat:
                st_mode = stat.S_IFREG | 0o750
                st_mtime = orig.st_mtime
                st_size = orig.st_size
                st_flags = 0
            return _ExecStat()

        S.apply_seal(
            self.root,
            mode="soft",
            dry_run=False,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            paths=[self.principle],
            stat_fn=exec_stat,  # type: ignore[arg-type]
            chmod_fn=lambda p, m: chmod_seen.append((p.resolve(), m)),
        )
        self.assertEqual(chmod_seen, [(self.principle.resolve(), 0o550)])

        # 8. EOF body without trailing newline preserves exact terminal state + temp unlink error cleans up published export
        no_nl_mem = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-26__nonl.md"
        no_nl_mem.write_bytes(
            b"---\nschema: sb-mem-v2\ndate: 2026-12-26\nsource: nonl\nstream: dialogue\n---\n\n"
            b"## [11:00] user \xc2\xb7 id:eid-nonl\n"
            b"body without trailing newline"
        )
        export_dir = self.root / "vault" / "02-spaces" / "curated-exports"
        IG.init_integrity(self.root, force=True)
        ext_nonl = S.unseal_and_transform(
            self.root,
            coordinate="dialogue/2026-12-26__nonl.md#eid-nonl",
            action="extract",
            reason="eof no newline",
            target_dir=export_dir,
            dry_run=False,
            platform_name="linux",
            today=dt.date(2026, 12, 30),
            runner=_linux_clean_lsattr_runner,
        )
        exp_nonl_bytes = Path(ext_nonl["export_path"]).read_bytes()
        self.assertTrue(exp_nonl_bytes.endswith(b"body without trailing newline"))

        # _create_unique_export_file cleans up published_path if temp unlink fails
        orig_unlink = Path.unlink

        def fail_tmp_unlink(self_p: Path, *a: object, **kw: object) -> None:
            if self_p.name.endswith(".tmp"):
                raise OSError(errno.EPERM, "simulated tmp unlink failure")
            orig_unlink(self_p, *a, **kw)

        with mock.patch.object(Path, "unlink", fail_tmp_unlink):
            with self.assertRaises(S.SealError):
                S._create_unique_export_file(
                    export_dir, "clean-test", "id1", b"hello", root=self.root, vault=None
                )
        self.assertFalse((export_dir / "clean-test__id1.md").exists())
        for leftover in export_dir.glob(".clean-test.*.tmp"):
            orig_unlink(leftover)

        # 9. Canonical resolved lock key + OS restore failure rolling back source & integrity (or preserving export on double failure)
        lock_paths_seen: list[Path] = []
        orig_fl = S.file_lock

        @contextlib.contextmanager
        def spy_lock(p: Path, **kw: object):  # type: ignore[no-untyped-def]
            lock_paths_seen.append(p)
            with orig_fl(p, **kw):
                yield

        no_nl_mem.chmod(0o644)
        no_nl_mem.write_bytes(
            b"---\nschema: sb-mem-v2\ndate: 2026-12-26\nsource: nonl\nstream: dialogue\n---\n\n"
            b"## [11:00] user \xc2\xb7 id:eid-nonl-2\nbody\n"
        )
        IG.init_integrity(self.root, force=True)
        with mock.patch.object(S, "file_lock", side_effect=spy_lock):
            S.unseal_and_transform(
                self.root,
                coordinate="dialogue/2026-12-26__nonl.md#eid-nonl-2",
                action="extract",
                reason="lock key check",
                target_dir=export_dir,
                dry_run=False,
                platform_name="linux",
                today=dt.date(2026, 12, 30),
                runner=_linux_clean_lsattr_runner,
            )
        expected_key = hashlib.sha256(str(no_nl_mem.resolve()).encode("utf-8")).hexdigest()[:16]
        self.assertTrue(any(lp.name == f"capture-{expected_key}.lock" for lp in lock_paths_seen))

    def test_win_spaced_principals_linux_attrs_perm_vs_unsup_and_dir_symlink_oserror(self) -> None:
        # 1. Windows icacls with spaced read-only principals (NT AUTHORITY\SYSTEM:(R), BUILTIN\Backup Operators:(RX))
        def spaced_icacls(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            stdout = (
                f"{target} BUILTIN\\Administrators:(R)\n"
                "                  NT AUTHORITY\\SYSTEM:(R)\n"
                "                  BUILTIN\\Backup Operators:(RX)\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        st, lvl, unsup, reason = S._inspect_file_seal(
            self.principle,
            "nt",
            "hard",
            runner=spaced_icacls,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
        )
        self.assertEqual(st, "readonly")
        self.assertEqual(lvl, "hard")
        self.assertFalse(unsup)
        self.assertIsNone(reason)

        # Spaced principal with write right (M) must still fail verification
        def spaced_write_icacls(cmd: list[str]) -> subprocess.CompletedProcess[str]:  # type: ignore[override]
            target = str(Path(cmd[1]).resolve())
            stdout = (
                f"{target} BUILTIN\\Administrators:(R)\n"
                "                  BUILTIN\\Backup Operators:(M)\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        st_w, lvl_w, _uw, reason_w = S._inspect_file_seal(
            self.principle,
            "nt",
            "hard",
            runner=spaced_write_icacls,  # type: ignore[arg-type]
            stat_fn=os.stat,
            chflags_fn=None,
            win_attrs_fn=lambda _p, _v: False,
            win_owner_fn=lambda _p: "BUILTIN\\Administrators",
        )
        self.assertEqual(st_w, "unverified")
        self.assertEqual(lvl_w, "none")
        self.assertIn("Backup Operators", reason_w or "")

        # 2. _linux_read_attrs distinguishes permission-denied (unsupported_fs=False) from unsupported FS (unsupported_fs=True)
        attrs_p, unsup_p, reason_p = S._linux_read_attrs(
            self.principle,
            lambda _cmd: subprocess.CompletedProcess(_cmd, 1, "", "lsattr: Permission denied while trying to open file"),
        )
        self.assertIsNone(attrs_p)
        self.assertFalse(unsup_p)
        self.assertIn("Permission denied", reason_p or "")

        def raise_perm(_cmd: object) -> subprocess.CompletedProcess[str]:
            raise PermissionError(errno.EACCES, "denied")

        attrs_pe, unsup_pe, _rp = S._linux_read_attrs(self.principle, raise_perm)  # type: ignore[arg-type]
        self.assertIsNone(attrs_pe)
        self.assertFalse(unsup_pe)

        attrs_u, unsup_u, reason_u = S._linux_read_attrs(
            self.principle,
            lambda _cmd: subprocess.CompletedProcess(_cmd, 1, "", "lsattr: Operation not supported While reading flags"),
        )
        self.assertIsNone(attrs_u)
        self.assertTrue(unsup_u)
        self.assertIn("Operation not supported", reason_u or "")

        def raise_enotty(_cmd: object) -> subprocess.CompletedProcess[str]:
            raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")

        attrs_tty, unsup_tty, _rtty = S._linux_read_attrs(self.principle, raise_enotty)  # type: ignore[arg-type]
        self.assertIsNone(attrs_tty)
        self.assertTrue(unsup_tty)

        # 3. cand_d.is_symlink() OSError recorded into discovery_errors and surfaced by _collect_immutable_targets
        bad_sub = self.root / "vault" / "01-memory" / "bad-sub"
        bad_sub.mkdir(parents=True)
        orig_is_symlink = Path.is_symlink

        def bad_dir_is_symlink(self_p: Path) -> bool:
            if self_p.resolve(strict=False) == bad_sub.resolve():
                raise PermissionError(errno.EACCES, "lstat failed on subdir")
            return orig_is_symlink(self_p)

        with mock.patch.object(Path, "is_symlink", bad_dir_is_symlink):
            targets, d_errs = S._discover_immutable_targets(self.root, None)
            self.assertTrue(any("bad-sub" in e["path"] for e in d_errs))
            self.assertTrue(targets)
            with self.assertRaises(S.SealError) as col_ctx:
                S._collect_immutable_targets(self.root, None)
            self.assertIn("bad-sub", str(col_ctx.exception))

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

    @unittest.skipIf(os.name != "posix", "POSIX uid/mode preservation test")
    def test_persist_seal_config_skips_noop_and_preserves_owner_and_readability(self) -> None:
        hpath = self.root / ".runtime" / "hardening.toml"
        hpath.parent.mkdir(parents=True, exist_ok=True)
        commented = '# keep this user comment\n[seal]\nmode = "hard"\ngrace_days = 7\n'
        hpath.write_text(commented, encoding="utf-8")
        os.chmod(hpath, 0o600)

        # 1. No-op update must skip rewriting and preserve comments verbatim
        with mock.patch.object(S, "_atomic_write_text", side_effect=AssertionError("should not rewrite")):
            out = S._persist_seal_config(self.root, mode="hard", grace_days=7)
        self.assertEqual(out, hpath)
        self.assertEqual(hpath.read_text(encoding="utf-8"), commented)

        # 2. Root writing an updated config owned by non-root user preserves (uid, gid) and mode
        real_st = os.lstat(hpath)
        fake_user_st = os.stat_result(
            (stat.S_IFREG | 0o600, real_st.st_ino, real_st.st_dev, real_st.st_nlink, 501, 20, real_st.st_size, real_st.st_atime, real_st.st_mtime, real_st.st_ctime)
        )
        fchown_calls: list[tuple[int, int]] = []
        fchmod_calls: list[int] = []
        with (
            mock.patch.object(os, "geteuid", return_value=0),
            mock.patch.object(os, "lstat", return_value=fake_user_st),
            mock.patch.object(os, "fchown", side_effect=lambda _fd, u, g: fchown_calls.append((u, g))),
            mock.patch.object(os, "fchmod", side_effect=lambda _fd, m: fchmod_calls.append(m)),
        ):
            S._persist_seal_config(self.root, mode="soft", grace_days=5)
        self.assertEqual(fchown_calls, [(501, 20)])
        self.assertEqual(fchmod_calls, [0o600])

        # 3. Root repairing an existing unreadable root:0600 file upgrades mode to 0644 on no-op or rewrite
        fake_root_0600 = os.stat_result(
            (stat.S_IFREG | 0o600, real_st.st_ino, real_st.st_dev, real_st.st_nlink, 0, 0, real_st.st_size, real_st.st_atime, real_st.st_mtime, real_st.st_ctime)
        )
        chmod_calls: list[int] = []
        with (
            mock.patch.object(os, "geteuid", return_value=0),
            mock.patch.object(os, "lstat", return_value=fake_root_0600),
            mock.patch.object(os, "chmod", side_effect=lambda _p, m: chmod_calls.append(m)),
        ):
            S._persist_seal_config(self.root, mode="soft", grace_days=5)
        self.assertEqual(chmod_calls, [0o644])

        # 4. Root creating hardening.toml from scratch inherits .runtime/ parent (uid, gid)
        hpath.unlink()
        parent_st = os.stat(hpath.parent)
        fake_parent_st = os.stat_result(
            (parent_st.st_mode, parent_st.st_ino, parent_st.st_dev, parent_st.st_nlink, 501, 20, parent_st.st_size, parent_st.st_atime, parent_st.st_mtime, parent_st.st_ctime)
        )
        fchown_new: list[tuple[int, int]] = []
        fchmod_new: list[int] = []
        orig_stat = os.stat

        def _fake_stat(p: object, *args: object, **kwargs: object) -> os.stat_result:
            if Path(str(p)) == hpath.parent:
                return fake_parent_st
            return orig_stat(p, *args, **kwargs)  # type: ignore[arg-type]

        with (
            mock.patch.object(os, "geteuid", return_value=0),
            mock.patch.object(os, "stat", side_effect=_fake_stat),
            mock.patch.object(os, "fchown", side_effect=lambda _fd, u, g: fchown_new.append((u, g))),
            mock.patch.object(os, "fchmod", side_effect=lambda _fd, m: fchmod_new.append(m)),
        ):
            S._persist_seal_config(self.root, mode="hard", grace_days=7)
        self.assertEqual(fchown_new, [(501, 20)])
        self.assertEqual(fchmod_new, [0o600])


if __name__ == "__main__":
    unittest.main()
