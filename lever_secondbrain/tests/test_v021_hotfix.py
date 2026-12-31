#!/usr/bin/env python3
"""Regression tests for v0.2.1 hardening isolation and contract fixes (H-2, H-3, H-4, C-1, C-2)."""

from __future__ import annotations

import contextlib, datetime as dt, hashlib, io, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain import cli as CLI
from lever_secondbrain.capture import cursor as CUR
from lever_secondbrain.capture.writer import CaptureEntry, append_entry, load_paths, load_paths_config
from lever_secondbrain.recall import service as RS
from lever_secondbrain.runtime import config as CFG, health as H, planes as PL, seal as SL
from lever_secondbrain.state import fts as F

REPO = Path(__file__).resolve().parents[2]
_NON_ROOT_POSIX = lambda: os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0


class V021HotfixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        for rel in ("lever_secondbrain", "vault/00-principles", "vault/01-memory/dialogue", "vault/01-memory/notes", "vault/02-spaces/state", ".runtime/state"):
            (self.root / rel).mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        (self.root / "vault/00-principles/00-personal-principles.md").write_text("# Principles\nKeep immutable.\n", encoding="utf-8")

    def tearDown(self) -> None:
        for p in self.root.rglob("*"):
            try:
                if not p.is_symlink() and (p.stat().st_mode & 0o600) != 0o600:
                    os.chmod(p, (p.stat().st_mode & 0o777) | (0o700 if p.is_dir() else 0o600))
            except OSError:
                pass
        self.tmp.cleanup()

    def _run(self, mod: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", mod, *args], cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)

    def _check_h2_pipeline(self, label: str) -> None:
        src = self.base / f"src_{label}.jsonl"
        src.write_text(json.dumps({"timestamp": "2026-12-31T09:00:00+08:00", "source": "synth", "role": "user", "content": f"Hardening needle {label}", "id": f"h2-{label}"}) + "\n", encoding="utf-8")
        (self.root / ".runtime/capture_sources.toml").write_text(f'[[source]]\nadapter = "dialogue"\npath = "{src.as_posix()}"\n', encoding="utf-8")

        p_tick = self._run("lever_secondbrain.capture.cli", "--root", str(self.root), "tick", "--json")
        self.assertEqual(p_tick.returncode, 0, p_tick.stderr)
        self.assertGreaterEqual(int(json.loads(p_tick.stdout).get("written", 0)), 1)
        self.assertIn("WARNING:", p_tick.stderr)
        self.assertIn("hardening.toml", p_tick.stderr)

        p_app = self._run("lever_secondbrain.capture.cli", "--root", str(self.root), "append", "--stream", "note", "--source", "h2", "--json", f"Append {label}")
        self.assertEqual(p_app.returncode, 0, p_app.stderr)
        self.assertEqual(json.loads(p_app.stdout)["status"], "written")
        self.assertIn("soft-seal after write failed", p_app.stderr)

        # state index & recall are outside hardening.toml read path (audit.py enforces zero-stderr contract); verify zero crash + hits.
        self.assertEqual(self._run("lever_secondbrain.state.cli", "--root", str(self.root), "index").returncode, 0)
        p_rec = self._run("lever_secondbrain.recall.cli", "--root", str(self.root), "recall", f"Hardening needle {label}", "--json")
        self.assertEqual(p_rec.returncode, 0, p_rec.stderr)
        self.assertGreaterEqual(len(json.loads(p_rec.stdout).get("sections", {}).get("memory_evidence", [])), 1)

        p_hlt = self._run("lever_secondbrain.runtime.health", "--root", str(self.root), "--json")
        self.assertEqual(p_hlt.returncode, 0, p_hlt.stderr)
        rep = json.loads(p_hlt.stdout)
        self.assertEqual(rep["status"], "attention")
        for needle in ("planes policy config error", "seal status check error", "gc status check error"):
            self.assertTrue(any(needle in w for w in rep.get("warnings") or []), rep.get("warnings"))

    def test_h2_corrupt_and_unreadable_hardening_toml(self) -> None:
        hpath = CFG.hardening_config_path(self.root)
        hpath.write_text("[seal\nbroken = = =\n", encoding="utf-8")
        self._check_h2_pipeline("corrupt")
        if _NON_ROOT_POSIX():
            hpath.write_text('[seal]\nmode = "hard"\n', encoding="utf-8")
            os.chmod(hpath, 0o000)
            try:
                self._check_h2_pipeline("chmod000")
            finally:
                os.chmod(hpath, 0o600)

        hpath.write_text('[seal]\nmode = "soft"\n', encoding="utf-8")
        err = io.StringIO()
        with mock.patch("lever_secondbrain.runtime.config.load_gc_config", side_effect=PermissionError(13, "Permission denied")):
            with contextlib.redirect_stderr(err):
                self.assertEqual(CUR._resolve_meta_max_bytes(self.root), CUR.DEFAULT_META_MAX_BYTES)
                self.assertEqual(CUR.load_cursor(self.root)["version"], CUR.CURSOR_VERSION)
        self.assertIn("WARNING:", err.getvalue())
        self.assertIn("hardening.toml", err.getvalue())

        with mock.patch("lever_secondbrain.runtime.health.load_cursor", side_effect=ValueError("corrupt cursor")):
            rep = H.collect_health(self.root)
        self.assertEqual(rep["capture"].get("cursor_error"), "corrupt cursor")
        self.assertTrue(any("capture cursor read error" in w for w in rep["warnings"]))

    def test_h3_path_configs_absent_vs_unreadable_corrupt_and_dangling_symlink(self) -> None:
        empty_root = self.base / "empty_vault"
        empty_root.mkdir()
        self.assertEqual(load_paths(empty_root)["memory"], (empty_root / "vault/01-memory").resolve())
        local_cfg = self.root / ".runtime/paths.local.toml"
        self.assertEqual(load_paths(self.root)["memory"], (self.root / "vault/01-memory").resolve())

        try:
            os.symlink(self.base / "missing.toml", local_cfg)
        except OSError:
            pass
        else:
            try:
                with self.assertRaises(OSError) as ctx:
                    load_paths(self.root)
                self.assertIn("paths.local.toml", str(ctx.exception))
            finally:
                local_cfg.unlink()

        local_cfg.write_text("[text\nbad =\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            load_paths(self.root)
        self.assertIn("paths.local.toml", str(ctx.exception))
        local_cfg.unlink()

        paths_toml = self.root / "lever_secondbrain/paths.toml"
        orig_load = load_paths_config.__globals__["load_toml_file"]
        with mock.patch("lever_secondbrain.capture.writer.load_toml_file", side_effect=lambda p: (_ for _ in ()).throw(PermissionError(13, "Permission denied", str(p))) if Path(p) == paths_toml else orig_load(p)):
            with self.assertRaises(PermissionError) as ctx:
                load_paths(self.root)
        self.assertIn("paths.toml", str(ctx.exception))

        paths_toml.write_text("# empty\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing required \\[text\\] or \\[runtime\\]"):
            load_paths(self.root)
        shutil.copy2(REPO / "lever_secondbrain/paths.toml", paths_toml)

        if _NON_ROOT_POSIX():
            for target_p, label in ((paths_toml, "paths.toml"), (local_cfg, "paths.local.toml")):
                if target_p == local_cfg:
                    target_p.write_text('[text]\nmemory = "vault/01-custom"\n', encoding="utf-8")
                os.chmod(target_p, 0o000)
                try:
                    with self.assertRaises(PermissionError) as ctx:
                        load_paths(self.root)
                    self.assertIn(label, str(ctx.exception))
                finally:
                    os.chmod(target_p, 0o644)

    def test_c1_unsuppress_roundtrip_comments_duplicates_and_fail_closed(self) -> None:
        ts = dt.datetime(2026, 12, 31, 10, 15, 0)
        res = append_entry(CaptureEntry(ts, "agy", "user", "Quantum telescope calibration protocol.", "dialogue", entry_id="unsup-e1", session="s1"), repo_root=self.root)
        res2 = append_entry(CaptureEntry(ts + dt.timedelta(minutes=1), "agy", "user", "Keep suppressed.", "dialogue", entry_id="unsup-e2", session="s1"), repo_root=self.root)
        F.index_memory(repo_root=self.root)
        before_sha = hashlib.sha256(res.path.read_bytes()).hexdigest()

        supp = self.root / ".runtime" / PL.SUPPRESSED_IDS_FILENAME
        self.assertEqual(PL.unsuppress_entry(res.coordinate, repo_root=self.root)["status"], "not_found")
        self.assertFalse(supp.exists())

        ts_note = "# 2026-12-31T10:00:00+08:00 | permanent audit note"
        supp.write_text(f"# header\n{ts_note}\n{res.coordinate}  # inline audit note\n{res.coordinate}\n", encoding="utf-8")
        PL.suppress_entry(res2.entry_id, "keep", repo_root=self.root)
        self.assertEqual(RS.recall(self.root, "Quantum telescope calibration", record_audit=False)["sections"].get("memory_evidence", []), [])
        self.assertFalse(RS.trace(self.root, mode="get", coordinate=res.coordinate, record_audit=False)["found"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(CLI.main(["--root", str(self.root), "planes", "unsuppress", res.coordinate, "--dry-run", "--json"]), 0)
        self.assertEqual((json.loads(buf.getvalue())["status"], json.loads(buf.getvalue())["removed_count"]), ("dry_run", 2))

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(CLI.main(["--root", str(self.root), "planes", "unsuppress", res.coordinate, "--json"]), 0)
        self.assertEqual((json.loads(buf.getvalue())["status"], json.loads(buf.getvalue())["removed_count"]), ("unsuppressed", 2))

        txt = supp.read_text(encoding="utf-8")
        for expected in ("# header", ts_note, "# inline audit note", "unsup-e2"):
            self.assertIn(expected, txt)
        self.assertNotIn(res.coordinate, txt)
        self.assertEqual([h["coordinate"] for h in RS.recall(self.root, "Quantum telescope calibration", record_audit=False)["sections"]["memory_evidence"]], [res.coordinate])
        self.assertTrue(RS.trace(self.root, mode="get", coordinate=res.coordinate, record_audit=False)["found"])
        self.assertFalse(RS.trace(self.root, mode="get", coordinate=res2.coordinate, record_audit=False)["found"])
        self.assertEqual(PL.unsuppress_entry(res.coordinate, repo_root=self.root)["status"], "not_found")
        self.assertEqual(hashlib.sha256(res.path.read_bytes()).hexdigest(), before_sha)

        # Fail-closed guards: malformed target, symlink, dir, unreadable regular file
        for bad in ("", "  ", "#c", "id # x", "a\nb", "f.md#"):
            with self.assertRaises(ValueError):
                PL.unsuppress_entry(bad, repo_root=self.root)
        real_f = self.root / ".runtime/real_supp.txt"
        real_f.write_text("id-1\n", encoding="utf-8")
        supp.unlink()
        try:
            os.symlink(real_f, supp)
        except OSError:
            pass
        else:
            for dry in (True, False):
                with self.assertRaises(PL.PlaneViolationError):
                    PL.unsuppress_entry("id-1", repo_root=self.root, dry_run=dry)
            supp.unlink()
        supp.mkdir()
        for dry in (True, False):
            with self.assertRaises(PL.PlaneError):
                PL.unsuppress_entry("id-1", repo_root=self.root, dry_run=dry)
        supp.rmdir()

        orig_bytes = b"id-locked-1\n"
        supp.write_bytes(orig_bytes)
        orig_open = os.open
        with mock.patch("os.open", side_effect=lambda p, fl, *a, **kw: (_ for _ in ()).throw(PermissionError(13, "denied", str(p))) if Path(p) == supp else orig_open(p, fl, *a, **kw)), mock.patch.object(PL, "_atomic_write_text") as m_wr:
            for dry in (True, False):
                with self.assertRaises(PL.PlaneError):
                    PL.unsuppress_entry("id-locked-1", repo_root=self.root, dry_run=dry)
            with self.assertRaises(PL.PlaneError):
                PL.load_suppressed_entries(self.root)
            m_wr.assert_not_called()
        if _NON_ROOT_POSIX():
            os.chmod(supp, 0o000)
            try:
                with mock.patch.object(PL, "_atomic_write_text") as m_wr2:
                    for dry in (True, False):
                        with self.assertRaises(PL.PlaneError):
                            PL.unsuppress_entry("id-locked-1", repo_root=self.root, dry_run=dry)
                    m_wr2.assert_not_called()
            finally:
                os.chmod(supp, 0o600)
        self.assertEqual(supp.read_bytes(), orig_bytes)

    def test_c2_seal_unconfigured_refuses_implicit_soft(self) -> None:
        pfile = self.root / "vault/00-principles/00-personal-principles.md"
        mfile = self.root / "vault/01-memory/dialogue/2020-01-01__agy.md"
        mfile.write_text("---\nschema: sb-mem-v2\ndate: 2020-01-01\nsource: agy\nstream: dialogue\n---\n\n## [09:00] user · id:old-1\nold\n", encoding="utf-8")
        before = [(stat.S_IMODE(f.stat().st_mode), getattr(f.stat(), "st_flags", 0)) for f in (pfile, mfile)]
        with mock.patch.object(SL, "_apply_one_file_seal") as m_apply:
            for dry in (True, False):
                with self.assertRaisesRegex(ValueError, "--mode soft\\|hard\\|off"):
                    SL.apply_seal(self.root, dry_run=dry)
            m_apply.assert_not_called()
        self.assertFalse(CFG.hardening_config_path(self.root).exists())
        self.assertEqual([(stat.S_IMODE(f.stat().st_mode), getattr(f.stat(), "st_flags", 0)) for f in (pfile, mfile)], before)


if __name__ == "__main__":
    unittest.main()
