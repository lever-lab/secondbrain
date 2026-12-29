#!/usr/bin/env python3
"""Unit tests for 01-memory plaintext prefix SHA-256 integrity chain (`lever_secondbrain/safeguards/integrity.py`).

All fixtures are synthetic, anonymized, and pure stdlib.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from lever_secondbrain.backup.config import load_backup_config
from lever_secondbrain.backup.core import create_snapshot
from lever_secondbrain.runtime import health as H
from lever_secondbrain.safeguards import cli as SCLI
from lever_secondbrain.safeguards import integrity as IG

REPO = Path(__file__).resolve().parents[2]


def _make_mock_age(path: Path) -> Path:
    script = """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if "--version" in args:
    print("v1.4.0-mock")
    sys.exit(0)
if "-e" in args:
    out_path = args[args.index("-o") + 1]
    data = sys.stdin.buffer.read()
    with open(out_path, "wb") as f:
        f.write(b"MOCKAGE1" + bytes(b ^ 0x5A for b in data))
    sys.exit(0)
sys.exit(2)
"""
    if os.name == "nt":
        py_path = path.with_suffix(".py")
        py_path.write_text(script, encoding="utf-8")
        cmd_path = path.with_suffix(".cmd")
        cmd_path.write_text(f'@"{sys.executable}" "{py_path}" %*\r\n', encoding="utf-8")
        return cmd_path
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = SCLI.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class IntegrityChainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.vault = self.root / "vault"
        self.mdir = self.vault / "01-memory"
        (self.mdir / "dialogue").mkdir(parents=True)
        (self.mdir / "note").mkdir(parents=True)
        (self.vault / "02-spaces" / "state" / "live-notes").mkdir(parents=True)

        self.f1 = self.mdir / "dialogue" / "2026-12-27__agy.md"
        self.f2 = self.mdir / "note" / "2026-12-27__quick.md"
        self.f1.write_text("---\ntype: sb-mem-v2\n---\n\nEntry one.\n", encoding="utf-8")
        self.f2.write_text("---\ntype: sb-mem-v2\n---\n\nQuick note.\n", encoding="utf-8")

    def tearDown(self) -> None:
        # Ensure any read-only permissions set in tests are restored before cleanup.
        for cur, dirs, files in os.walk(self.base):
            try:
                os.chmod(cur, 0o755)
            except OSError:
                pass
            for fn in files:
                try:
                    os.chmod(Path(cur) / fn, 0o644)
                except OSError:
                    pass
        self.tmp.cleanup()

    def test_genesis_init_and_refuse_overwrite_without_force(self) -> None:
        res = IG.init_integrity(self.root)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chain_seq"], 0)
        self.assertEqual(res["files_tracked"], 2)

        spath = IG.state_path(self.root)
        cpath = IG.chain_path(self.root)
        self.assertTrue(spath.is_file())
        self.assertTrue(cpath.is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(spath.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(cpath.stat().st_mode), 0o600)

        with self.assertRaises(IG.IntegrityError):
            IG.init_integrity(self.root)

        rc, _out, err = _run_cli(["--root", str(self.root), "integrity", "init", "--json"])
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)

        res_force = IG.init_integrity(self.root, force=True)
        self.assertTrue(res_force["ok"])
        self.assertEqual(res_force["chain_seq"], 0)

    def test_pure_append_and_historical_backfill_new_file_checkpoint(self) -> None:
        IG.init_integrity(self.root)

        # Pure append to existing tracked file.
        with self.f1.open("a", encoding="utf-8") as fh:
            fh.write("Entry two appended safely.\n")

        # Historical backfill: brand-new .md file with an older date.
        backfill = self.mdir / "dialogue" / "2024-06-01__archive.md"
        backfill.write_text("---\ntype: sb-mem-v2\n---\n\nHistorical backfill entry.\n", encoding="utf-8")

        ver = IG.verify_integrity(self.root, advance=False)
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["chain_ok"])
        self.assertEqual(ver["unchanged_ok"], ["note/2026-12-27__quick.md"])
        self.assertEqual([item["path"] for item in ver["appended_ok"]], ["dialogue/2026-12-27__agy.md"])
        self.assertEqual(ver["new_files"], ["dialogue/2024-06-01__archive.md"])

        rc, out, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])

        # Checkpoint advances seq 0 -> 1 and seals both appended and new backfill files.
        cp = IG.verify_integrity(self.root, advance=True)
        self.assertTrue(cp["ok"])
        self.assertTrue(cp["advanced"])
        self.assertEqual(cp["chain_seq"], 1)
        self.assertEqual(cp["files_tracked"], 3)
        self.assertEqual(cp["sealed_appended"], ["dialogue/2026-12-27__agy.md"])
        self.assertEqual(cp["sealed_new"], ["dialogue/2024-06-01__archive.md"])

        # No-op checkpoint does not append duplicate chain records.
        cp2 = IG.verify_integrity(self.root, advance=True)
        self.assertTrue(cp2["ok"])
        self.assertFalse(cp2["advanced"])
        self.assertEqual(cp2["chain_seq"], 1)
        lines = [ln for ln in IG.chain_path(self.root).read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)

    def test_tampered_prefix_truncated_deleted_and_fail_closed_checkpoint(self) -> None:
        IG.init_integrity(self.root)
        before_state = IG.state_path(self.root).read_text(encoding="utf-8")
        before_chain = IG.chain_path(self.root).read_text(encoding="utf-8")

        # 1. Tamper 1 byte in prefix of f1.
        orig = self.f1.read_text(encoding="utf-8")
        self.f1.write_text(orig.replace("Entry one.", "Entry ONE!"), encoding="utf-8")

        rc, out, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc, 3)
        rep = json.loads(out)
        self.assertFalse(rep["ok"])
        self.assertEqual([x["path"] for x in rep["tampered_prefix"]], ["dialogue/2026-12-27__agy.md"])

        # Checkpoint MUST fail closed (exit 3, writes nothing).
        rc_cp, out_cp, _err = _run_cli(["--root", str(self.root), "integrity", "checkpoint", "--json"])
        self.assertEqual(rc_cp, 3)
        self.assertFalse(json.loads(out_cp)["advanced"])
        self.assertEqual(IG.state_path(self.root).read_text(encoding="utf-8"), before_state)
        self.assertEqual(IG.chain_path(self.root).read_text(encoding="utf-8"), before_chain)

        # 2. Restore f1, truncate f2.
        self.f1.write_text(orig, encoding="utf-8")
        f2_orig = self.f2.read_text(encoding="utf-8")
        self.f2.write_text(f2_orig[:5], encoding="utf-8")
        rc, out, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc, 3)
        rep = json.loads(out)
        self.assertEqual([x["path"] for x in rep["truncated"]], ["note/2026-12-27__quick.md"])

        # 3. Delete f2.
        self.f2.unlink()
        rc, out, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc, 3)
        rep = json.loads(out)
        self.assertEqual(rep["deleted"], ["note/2026-12-27__quick.md"])

        # Fail-closed checkpoint still refuses to touch state/chain.
        rc_cp, _out_cp, _err = _run_cli(["--root", str(self.root), "integrity", "checkpoint", "--json"])
        self.assertEqual(rc_cp, 3)
        self.assertEqual(IG.state_path(self.root).read_text(encoding="utf-8"), before_state)

    def test_chain_jsonl_and_state_tampering_detection(self) -> None:
        IG.init_integrity(self.root)
        with self.f1.open("a", encoding="utf-8") as fh:
            fh.write("Second line.\n")
        IG.verify_integrity(self.root, advance=True)

        # Corrupt chain_hash in line 1 of integrity_chain.jsonl.
        cpath = IG.chain_path(self.root)
        orig_chain = cpath.read_text(encoding="utf-8")
        lines = orig_chain.splitlines()
        rec0 = json.loads(lines[0])
        rec0["ts"] = "2020-01-01T00:00:00+00:00"  # breaks chain_hash for seq 0
        cpath.write_text(json.dumps(rec0) + "\n" + "\n".join(lines[1:]) + "\n", encoding="utf-8")

        rc, out, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc, 3)
        rep = json.loads(out)
        self.assertFalse(rep["ok"])
        self.assertFalse(rep["chain_ok"])
        self.assertTrue(rep["chain_errors"])

        # Restore chain, then tamper snapshot_root / files mismatch in memory_integrity.json.
        cpath.write_text(orig_chain, encoding="utf-8")
        spath = IG.state_path(self.root)
        state = json.loads(spath.read_text(encoding="utf-8"))
        state["files"]["note/2026-12-27__quick.md"]["checked_bytes"] += 1
        spath.write_text(json.dumps(state), encoding="utf-8")

        rc2, out2, _err = _run_cli(["--root", str(self.root), "integrity", "verify", "--json"])
        self.assertEqual(rc2, 3)
        rep2 = json.loads(out2)
        self.assertFalse(rep2["chain_ok"])
        self.assertTrue(any("snapshot_root" in e for e in rep2["chain_errors"]))

    def test_reseal_privacy_surgery_and_fail_closed_on_unnamed_tamper(self) -> None:
        IG.init_integrity(self.root)

        # Modify f1 intentionally (privacy redaction) AND tamper f2 without naming f2.
        f1_orig = self.f1.read_text(encoding="utf-8")
        f2_orig = self.f2.read_text(encoding="utf-8")
        self.f1.write_text(f1_orig.replace("Entry one.", "[redacted]"), encoding="utf-8")
        self.f2.write_text(f2_orig.replace("Quick note.", "Tampered!!"), encoding="utf-8")

        # Reseal naming only f1 MUST fail closed because untouched f2 is tampered!
        with self.assertRaises(IG.IntegrityError) as ctx:
            IG.reseal_paths(self.root, ["dialogue/2026-12-27__agy.md"], "redacted secret line")
        self.assertIn("untouched", str(ctx.exception))

        # Restore f2; reseal f1 via CLI succeeds and records RESEAL audit event.
        self.f2.write_text(f2_orig, encoding="utf-8")
        rc, out, _err = _run_cli([
            "--root", str(self.root),
            "integrity", "reseal",
            "--path", "dialogue/2026-12-27__agy.md",
            "--reason", "redacted sensitive credential",
            "--json",
        ])
        self.assertEqual(rc, 0)
        res = json.loads(out)
        self.assertEqual(res["event"], "RESEAL")
        self.assertEqual(res["chain_seq"], 1)
        self.assertEqual(res["resealed"][0]["action"], "modified")
        self.assertEqual(res["resealed"][0]["path"], "dialogue/2026-12-27__agy.md")

        # Subsequent verify is 100% clean.
        ver = IG.verify_integrity(self.root, advance=False)
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["chain_ok"])

        # Delete f2 intentionally and reseal deletion.
        self.f2.unlink()
        res_del = IG.reseal_paths(self.root, ["note/2026-12-27__quick.md"], "removed duplicate scratch file")
        self.assertEqual(res_del["chain_seq"], 2)
        self.assertEqual(res_del["resealed"][0]["action"], "deleted")
        self.assertEqual(res_del["files_tracked"], 1)
        self.assertTrue(IG.verify_integrity(self.root, advance=False)["ok"])

        # Input validation: reject traversal, absolute path, empty reason, non-.md.
        for bad_path in ("../02-spaces/foo.md", "/etc/passwd", "dialogue/file.txt"):
            with self.assertRaises(IG.IntegrityError):
                IG.reseal_paths(self.root, [bad_path], "test")
        with self.assertRaises(IG.IntegrityError):
            IG.reseal_paths(self.root, ["dialogue/2026-12-27__agy.md"], "   ")

    @unittest.skipIf(os.name == "nt", "POSIX 0555 read-only mount semantics")
    def test_strictly_read_only_verify_and_health_on_0555_mount(self) -> None:
        IG.init_integrity(self.root)
        # Remove lock directory completely to verify read-only calls NEVER recreate it.
        locks_dir = self.root / ".runtime" / "locks"
        if locks_dir.exists():
            shutil.rmtree(locks_dir)

        # Lock down vault and .runtime to 0555 (read + execute only).
        for target in (
            self.mdir / "dialogue",
            self.mdir / "note",
            self.mdir,
            self.vault,
            self.root / ".runtime" / "state",
            self.root / ".runtime",
        ):
            os.chmod(target, 0o555)

        ver = IG.verify_integrity(self.root, advance=False)
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["chain_ok"])
        self.assertFalse(locks_dir.exists())

        rep = H.collect_health(self.root)
        self.assertTrue(rep["integrity"]["initialized"])
        self.assertTrue(rep["integrity"]["ok"])
        self.assertFalse(locks_dir.exists())

    def test_scope_excludes_spaces_live_notes_protected_symlinks_and_media(self) -> None:
        # Mutable spaces & live-notes.
        live_note = self.vault / "02-spaces" / "state" / "live-notes" / "apple-notes__abcd1234.md"
        live_note.write_text("# Mutable checklist\n- [ ] task 1\n", encoding="utf-8")

        # Protected zone inside 01-memory.
        prot_dir = self.mdir / "\u6211\u7684\u8bb0\u5f55"
        prot_dir.mkdir(parents=True)
        (prot_dir / "private.md").write_text("do not track\n", encoding="utf-8")

        # External media binary referenced by a 01-memory file.
        ext_media_dir = self.base / "media_mount"
        ext_media_dir.mkdir()
        ext_bin = ext_media_dir / "clip.mp4"
        ext_bin.write_bytes(b"\x00\x01\x02\x03" * 256)

        # Escaping symlink inside 01-memory.
        outside_md = self.base / "outside.md"
        outside_md.write_text("outside memory\n", encoding="utf-8")
        esc_link = self.mdir / "note" / "escape.md"
        try:
            esc_link.symlink_to(outside_md)
        except OSError:
            pass

        init_res = IG.init_integrity(self.root)
        self.assertEqual(init_res["files_tracked"], 2)

        # Mutate live-notes, external media binary, protected file, and outside file -> verify stays 100% ok!
        live_note.write_text("# Mutable checklist\n- [x] task 1\n- [ ] task 2\n", encoding="utf-8")
        ext_bin.write_bytes(b"\xff\xfe" * 128)
        (prot_dir / "private.md").write_text("edited private\n", encoding="utf-8")
        outside_md.write_text("edited outside\n", encoding="utf-8")

        ver = IG.verify_integrity(self.root, advance=False)
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["new_files"], [])
        self.assertEqual(ver["tampered_prefix"], [])

    def test_backup_manifest_anchors_integrity_root_and_omits_when_uninitialized(self) -> None:
        mock_age = _make_mock_age(self.base / "mock_age")
        recipient = self.base / "recipient.txt"
        recipient.write_text("age1mockpublicrecipient00000000000000000000000000000000000\n", encoding="utf-8")
        backup_dir = self.base / "backups"
        cfg_path = self.root / ".runtime" / "backup.toml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            f"""[backup]
age_bin = {json.dumps(str(mock_age))}
compression = "none"
recipient_file = {json.dumps(str(recipient))}
local_dir = {json.dumps(str(backup_dir))}
snapshot_prefix = "secondbrain-v2"
excludes = [".obsidian", ".DS_Store"]

[retention]
daily = 3
weekly = 2
monthly = 2
""",
            encoding="utf-8",
        )
        cfg = load_backup_config(self.root, cfg_path)

        # Before integrity init -> manifest omits "integrity" key.
        snap0 = create_snapshot(self.root, cfg, date_str="2026-12-27")
        self.assertNotIn("integrity", snap0["manifest"])

        # After integrity init -> manifest anchors chain_seq, chain_hash, snapshot_root, files_tracked.
        init_res = IG.init_integrity(self.root)
        snap1 = create_snapshot(self.root, cfg, date_str="2026-12-28")
        ig_anchor = snap1["manifest"].get("integrity")
        self.assertIsInstance(ig_anchor, dict)
        self.assertEqual(ig_anchor["chain_seq"], init_res["chain_seq"])
        self.assertEqual(ig_anchor["chain_hash"], init_res["chain_hash"])
        self.assertEqual(ig_anchor["snapshot_root"], init_res["snapshot_root"])
        self.assertEqual(ig_anchor["files_tracked"], 2)

        latest_manifest = json.loads((backup_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_manifest["integrity"], ig_anchor)

    def test_health_display_ok_vs_degraded_and_uninitialized_silence(self) -> None:
        # Uninitialized: status is not degraded by integrity, and text omits "integrity :".
        rep0 = H.collect_health(self.root)
        self.assertFalse(rep0["integrity"]["initialized"])
        self.assertNotIn("integrity :", H._format_text(rep0))

        # Initialized & clean: displays integrity line with chain=ok.
        IG.init_integrity(self.root)
        rep1 = H.collect_health(self.root)
        self.assertTrue(rep1["integrity"]["initialized"])
        self.assertTrue(rep1["integrity"]["ok"])
        txt1 = H._format_text(rep1)
        self.assertIn("integrity : seq=0 files=2 appended=0 new=0 tampered=0 deleted=0 chain=ok", txt1)

        # Tampered prefix -> health becomes degraded with warning and tampered=1.
        self.f1.write_text(self.f1.read_text(encoding="utf-8").replace("Entry one.", "Corrupted!"), encoding="utf-8")
        rep2 = H.collect_health(self.root)
        self.assertEqual(rep2["status"], "degraded")
        self.assertFalse(rep2["integrity"]["ok"])
        self.assertEqual(rep2["integrity"]["tampered_count"], 1)
        self.assertTrue(any("tampered prefix" in w for w in rep2["warnings"]))
        self.assertIn("tampered=1", H._format_text(rep2))

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_nightly_script_checkpoints_integrity_before_backup(self) -> None:
        shutil.copytree(REPO / "scripts", self.root / "scripts")
        shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))

        mock_age = _make_mock_age(self.base / "mock_age")
        recipient = self.base / "recipient.txt"
        recipient.write_text("age1mockpublicrecipient00000000000000000000000000000000000\n", encoding="utf-8")
        backup_dir = self.base / "backups"
        cfg_path = self.root / ".runtime" / "backup.toml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            f"""[backup]
age_bin = {json.dumps(str(mock_age))}
compression = "none"
recipient_file = {json.dumps(str(recipient))}
local_dir = {json.dumps(str(backup_dir))}
snapshot_prefix = "secondbrain-v2"

[retention]
daily = 3
weekly = 2
monthly = 2
""",
            encoding="utf-8",
        )

        # Initialize Genesis baseline (seq 0), then append to f1 before nightly runs.
        IG.init_integrity(self.root)
        with self.f1.open("a", encoding="utf-8") as fh:
            fh.write("Appended before nightly.\n")

        env = dict(os.environ)
        env["SB_PYTHON"] = sys.executable
        env["SB_REPO_ROOT"] = str(self.root)
        env["SB_SKIP_VIEWS"] = "1"
        env["SB_DATE"] = "2026-12-28"
        proc = subprocess.run(
            ["/bin/bash", str(self.root / "scripts" / "jobs" / "nightly.sh")],
            cwd=self.root,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

        st = json.loads((self.root / ".runtime" / "state" / "jobs_status.json").read_text(encoding="utf-8"))
        self.assertIn("integrity-check", st["jobs"])
        self.assertEqual(st["jobs"]["integrity-check"]["status"], "ok")
        self.assertEqual(st["jobs"]["backup"]["status"], "ok")

        # Backup manifest must anchor the POST-checkpoint seq=1 root!
        latest_manifest = json.loads((backup_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_manifest["integrity"]["chain_seq"], 1)


if __name__ == "__main__":
    unittest.main()
