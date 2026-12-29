"""Tests for encrypted cold backup (`lever_secondbrain/backup/`) and nightly/health hooks."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.backup.config import find_binary, load_backup_config
from lever_secondbrain.backup.core import BackupError, create_snapshot, run_backup, sync_remote, verify_archive
from lever_secondbrain.runtime import health as H

REPO = Path(__file__).resolve().parents[2]


def _make_mock_age(path: Path) -> Path:
    """Create a deterministic XOR-based mock `age` binary for offline tests."""
    script = """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if "--version" in args:
    print("v1.4.0-mock")
    sys.exit(0)
if "-e" in args:
    out_path = args[args.index("-o") + 1]
    data = sys.stdin.buffer.read()
    enc = bytes(b ^ 0x5A for b in data)
    with open(out_path, "wb") as f:
        f.write(b"MOCKAGE1" + enc)
    sys.exit(0)
if "-d" in args:
    in_path = args[-1]
    raw = open(in_path, "rb").read()
    if not raw.startswith(b"MOCKAGE1"):
        sys.stderr.write("bad mock age header\\n")
        sys.exit(1)
    dec = bytes(b ^ 0x5A for b in raw[8:])
    sys.stdout.buffer.write(dec)
    sys.exit(0)
sys.stderr.write("unsupported args\\n")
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


def _make_mock_rsync(path: Path, log_file: Path) -> Path:
    script = f"""#!/usr/bin/env python3
import json, sys
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
# Emit empty stdout for --itemize-changes verification (0 pending drift).
sys.exit(0)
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


class BackupEngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.vault = self.root / "vault"
        (self.vault / "00-principles").mkdir(parents=True)
        (self.vault / "01-memory" / "dialogue").mkdir(parents=True)
        (self.vault / ".obsidian").mkdir(parents=True)
        (self.vault / "00-principles" / "top.md").write_text("# Principles\nKeep data safe.\n", encoding="utf-8")
        (self.vault / "01-memory" / "dialogue" / "2026-12-26__agy.md").write_text(
            "---\ntype: sb-mem-v2\n---\n\nhello backup world\n",
            encoding="utf-8",
        )
        # Excluded artifacts must not be counted or archived.
        (self.vault / ".obsidian" / "workspace.json").write_text('{"transient": true}\n', encoding="utf-8")
        (self.vault / ".DS_Store").write_bytes(b"\x00\x01")

        self.mock_age = _make_mock_age(self.base / "mock_age")
        self.recipient = self.base / "recipient.txt"
        self.recipient.write_text("age1mockpublicrecipient00000000000000000000000000000000000\n", encoding="utf-8")
        self.identity = self.base / "identity.txt"
        self.identity.write_text("AGE-SECRET-KEY-MOCK\n", encoding="utf-8")
        self.backup_dir = self.base / "backups"
        self.tmp_parent = self.base / "staging"
        self.cfg_path = self.root / ".runtime" / "backup.toml"
        self.cfg_path.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_cfg(self, *, compression: str = "gzip", daily: int = 7, weekly: int = 4, monthly: int = 6, remote_block: str = "") -> None:
        self.cfg_path.write_text(
            f"""[backup]
age_bin = {json.dumps(str(self.mock_age))}
compression = {json.dumps(compression)}
recipient_file = {json.dumps(str(self.recipient))}
local_dir = {json.dumps(str(self.backup_dir))}
snapshot_prefix = "secondbrain-v2"
tmp_parent = {json.dumps(str(self.tmp_parent))}
excludes = [".obsidian", ".DS_Store", "*.tmp"]

[retention]
daily = {daily}
weekly = {weekly}
monthly = {monthly}
{remote_block}
""",
            encoding="utf-8",
        )

    def test_snapshot_verify_roundtrip_and_tamper_detection(self) -> None:
        self._write_cfg(compression="gzip")
        cfg = load_backup_config(self.root, self.cfg_path)
        snap = create_snapshot(self.root, cfg, date_str="2026-12-26")
        self.assertTrue(snap["ok"])
        m = snap["manifest"]
        self.assertEqual(m["source_files"], 2)  # excludes .obsidian & .DS_Store
        self.assertEqual(m["compression"], "gzip")
        self.assertTrue((self.backup_dir / "daily" / "secondbrain-v2-2026-12-26.tar.gz.age").is_file())
        self.assertTrue((self.backup_dir / "weekly" / "secondbrain-v2-2026-W52.tar.gz.age").is_file())
        self.assertTrue((self.backup_dir / "monthly" / "secondbrain-v2-2026-12.tar.gz.age").is_file())
        self.assertTrue((self.backup_dir / "latest.tar.gz.age").is_file())
        self.assertTrue((self.backup_dir / "latest.json").is_file())

        ver = verify_archive(
            self.backup_dir / "latest.tar.gz.age",
            identity_file=self.identity,
            age_bin=str(self.mock_age),
            tmp_parent=self.tmp_parent,
        )
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["manifest_verified"])
        self.assertTrue(ver["sandbox_cleaned"])
        self.assertEqual(ver["extracted_files"], 2)
        self.assertEqual(ver["inner_tar_sha256"], m["inner_tar_sha256"])
        # Sandbox directory must be deleted after verification.
        leftovers = list(self.tmp_parent.glob("sb-restore-verify-*"))
        self.assertEqual(leftovers, [])

        # Tamper 1 byte in archive -> must fail SHA-256 check.
        tampered = self.backup_dir / "daily" / "secondbrain-v2-2026-12-26.tar.gz.age"
        raw = bytearray(tampered.read_bytes())
        raw[-1] ^= 0xFF
        tampered.write_bytes(bytes(raw))
        with self.assertRaises(BackupError):
            verify_archive(tampered, identity_file=self.identity, age_bin=str(self.mock_age), tmp_parent=self.tmp_parent)

    def test_gfs_retention_pruning(self) -> None:
        self._write_cfg(compression="none", daily=2, weekly=1, monthly=1)
        cfg = load_backup_config(self.root, self.cfg_path)
        for d in ("2026-11-28", "2026-12-10", "2026-12-25", "2026-12-26"):
            create_snapshot(self.root, cfg, date_str=d)

        daily_archives = sorted(p.name for p in (self.backup_dir / "daily").glob("*.age"))
        weekly_archives = sorted(p.name for p in (self.backup_dir / "weekly").glob("*.age"))
        monthly_archives = sorted(p.name for p in (self.backup_dir / "monthly").glob("*.age"))
        self.assertEqual(daily_archives, ["secondbrain-v2-2026-12-25.tar.age", "secondbrain-v2-2026-12-26.tar.age"])
        self.assertEqual(weekly_archives, ["secondbrain-v2-2026-W52.tar.age"])
        self.assertEqual(monthly_archives, ["secondbrain-v2-2026-12.tar.age"])

    def test_rrsync_compatible_remote_sync_and_health_reporting(self) -> None:
        log_file = self.base / "rsync_calls.jsonl"
        mock_rsync = _make_mock_rsync(self.base / "mock_rsync", log_file)
        self._write_cfg(
            compression="gzip",
            remote_block=f"""
[remote]
enabled = true
target = "backup-user@192.0.2.10"
remote_dir = "./encrypted-v2"
rsync_bin = {json.dumps(str(mock_rsync))}
ssh_bin = {json.dumps(shutil.which("ssh") or "/usr/bin/ssh")}
ssh_args = ["-o", "BatchMode=yes"]
verify_remote = true
delete_remote = true
""",
        )
        cfg = load_backup_config(self.root, self.cfg_path)
        res = run_backup(self.root, cfg, date_str="2026-12-26")
        self.assertTrue(res["ok"])
        self.assertTrue(res["sync"]["verified"])

        calls = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        # 4 ensure dirs + 3 mirror tiers + 1 upload latest + 4 dry-run verify calls = 12 rsync invocations.
        self.assertEqual(len(calls), 12)
        self.assertTrue(any("--itemize-changes" in c for c in calls))

        # Health check must report configured=true, ok=true, remote_verified=true.
        rep = H.collect_health(self.root)
        self.assertTrue(rep["backup"]["configured"])
        self.assertTrue(rep["backup"]["ok"])
        self.assertTrue(rep["backup"]["remote_verified"])
        self.assertNotIn("backup", " ".join(rep["warnings"]).lower())

        # A failed backup status must degrade health.
        bad_cfg = load_backup_config(self.root, self.cfg_path)
        bad_cfg.require_mount = self.base / "missing-mount-point"
        with self.assertRaises(BackupError):
            run_backup(self.root, bad_cfg, date_str="2026-12-26")
        rep_bad = H.collect_health(self.root)
        self.assertEqual(rep_bad["status"], "degraded")
        self.assertFalse(rep_bad["backup"]["ok"])

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_nightly_script_runs_backup_when_configured(self) -> None:
        shutil.copytree(REPO / "scripts", self.root / "scripts")
        shutil.copytree(REPO / "lever_secondbrain", self.root / "lever_secondbrain", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        self._write_cfg(compression="gzip")

        env = dict(os.environ)
        env["SB_PYTHON"] = sys.executable
        env["SB_REPO_ROOT"] = str(self.root)
        env["SB_SKIP_VIEWS"] = "1"
        env["SB_DATE"] = "2026-12-26"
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
        self.assertIn("backup", st["jobs"])
        self.assertEqual(st["jobs"]["backup"]["status"], "ok")
        self.assertTrue((self.backup_dir / "latest.tar.gz.age").is_file())

    def test_real_age_binary_if_installed(self) -> None:
        age_bin = os.environ.get("SB_TEST_AGE_BIN") or find_binary("age")
        keygen_bin = os.environ.get("SB_TEST_AGE_KEYGEN_BIN") or find_binary("age-keygen")
        if not age_bin or not keygen_bin:
            self.skipTest("age / age-keygen not installed on PATH or standard Homebrew/local dirs")

        real_id = self.base / "real_identity.txt"
        kg = subprocess.run([keygen_bin, "-o", str(real_id)], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        pub_line = [ln.strip() for ln in (kg.stderr + "\n" + kg.stdout).splitlines() if "age1" in ln][0]
        pub_key = pub_line.split()[-1]
        real_rec = self.base / "real_recipient.txt"
        real_rec.write_text(pub_key + "\n", encoding="utf-8")

        zstd_bin = os.environ.get("SB_TEST_ZSTD_BIN") or find_binary("zstd")
        comp = "zstd" if zstd_bin else "gzip"
        zstd_line = f"zstd_bin = {json.dumps(str(zstd_bin))}\n" if zstd_bin else ""
        self.cfg_path.write_text(
            f"""[backup]
age_bin = {json.dumps(str(age_bin))}
{zstd_line}compression = {json.dumps(comp)}
recipient_file = {json.dumps(str(real_rec))}
local_dir = {json.dumps(str(self.backup_dir))}
tmp_parent = {json.dumps(str(self.tmp_parent))}
""",
            encoding="utf-8",
        )
        cfg = load_backup_config(self.root, self.cfg_path)
        snap = create_snapshot(self.root, cfg, date_str="2026-12-26")
        ver = verify_archive(
            Path(snap["latest_path"]),
            identity_file=real_id,
            age_bin=age_bin,
            zstd_bin=zstd_bin,
            tmp_parent=self.tmp_parent,
        )
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["manifest_verified"])
        self.assertEqual(ver["extracted_files"], 2)

    def test_gzip_python_fallback_and_default_binary_resolution(self) -> None:
        from unittest import mock
        from lever_secondbrain.backup import config as BCFG
        from lever_secondbrain.backup import core as BCORE

        # Force pure-stdlib Python gzip stream fallback even on POSIX hosts with /usr/bin/gzip.
        self._write_cfg(compression="gzip")
        cfg = load_backup_config(self.root, self.cfg_path)
        with mock.patch.object(BCORE, "find_binary", side_effect=lambda name: None if name == "gzip" else find_binary(name)):
            cmd_enc = BCORE._gzip_cmd(decompress=False)
            cmd_dec = BCORE._gzip_cmd(decompress=True)
            self.assertEqual(cmd_enc[0], sys.executable)
            self.assertEqual(cmd_dec[0], sys.executable)
            snap = create_snapshot(self.root, cfg, date_str="2026-12-27")
            ver = verify_archive(
                Path(snap["archive_path"]),
                identity_file=self.identity,
                age_bin=str(self.mock_age),
                tar_bin=cfg.tar_bin,
                tmp_parent=self.tmp_parent,
            )
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["manifest_verified"])
        self.assertEqual(ver["extracted_files"], 2)

        # Verify default tar/rsync/ssh resolution falls back to find_binary when /usr/bin/* is absent.
        self.assertEqual(BCFG._resolve_bin(None, "tar", required=True), find_binary("tar"))


if __name__ == "__main__":
    unittest.main()
