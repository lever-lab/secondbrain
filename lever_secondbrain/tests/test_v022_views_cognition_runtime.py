"""Regression tests for v0.2.2 hardening across views, cognition, runtime, and backup."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain.runtime as runtime_pkg
import lever_secondbrain.tests as tests_pkg
from lever_secondbrain.backup.config import load_backup_config
from lever_secondbrain.backup.core import BackupError, create_snapshot, verify_archive
from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.capture.writer import append_entry
from lever_secondbrain.knowledge import extract as K_extract
from lever_secondbrain.knowledge import governance as K_gov
from lever_secondbrain.knowledge import store as K_store
from lever_secondbrain.runtime import audit as R_audit
from lever_secondbrain.runtime import config as R_config
from lever_secondbrain.runtime import privacy as R_privacy
from lever_secondbrain.views import builder as V_builder

REPO = Path(__file__).resolve().parents[2]


def _make_repo(base: Path) -> Path:
    root = base / "repo"
    (root / "lever_secondbrain").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "00-principles").mkdir(parents=True)
    (root / "vault" / "01-memory" / "dialogue").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "cognition").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    return root


def _make_noisy_mock_age(path: Path, *, stderr_bytes: int = 200 * 1024, fail_encrypt: bool = False) -> Path:
    """Mock `age` binary that emits a large stderr burst (>128KB) before/during streaming."""
    script = f"""#!/usr/bin/env python3
import sys
args = sys.argv[1:]
burst = (b"mock-age-stderr-noise-" * (({stderr_bytes} // 22) + 2))[:{stderr_bytes}]
if "--version" in args:
    print("v1.4.0-mock-noisy")
    sys.exit(0)
if "-e" in args:
    sys.stderr.buffer.write(burst)
    sys.stderr.buffer.flush()
    if {fail_encrypt!r}:
        sys.stderr.buffer.write(b"\\nNOISY_ENCRYPT_FAIL\\n")
        sys.stderr.buffer.flush()
        sys.exit(1)
    out_path = args[args.index("-o") + 1]
    data = sys.stdin.buffer.read()
    enc = bytes(b ^ 0x5A for b in data)
    with open(out_path, "wb") as f:
        f.write(b"MOCKAGE1" + enc)
    sys.exit(0)
if "-d" in args:
    sys.stderr.buffer.write(burst)
    sys.stderr.buffer.flush()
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


class ViewsDailyDirHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_daily_dir_excludes_live_notes_on_fresh_zh_and_en_vaults(self) -> None:
        zh_state = self.root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001"
        (zh_state / "\u6d3b\u5907\u5fd8\u5f55").mkdir(parents=True)
        resolved_zh = V_builder.daily_dir(zh_state, repo_root=self.root)
        self.assertEqual(resolved_zh, zh_state / "\u6bcf\u65e5\u4e8b\u8bb0")
        self.assertNotEqual(resolved_zh.name, "\u6d3b\u5907\u5fd8\u5f55")

        en_state = self.root / "vault" / "02-spaces" / "state"
        (en_state / "live-notes").mkdir(parents=True, exist_ok=True)
        resolved_en = V_builder.daily_dir(en_state, repo_root=self.root)
        self.assertEqual(resolved_en, en_state / "daily")
        self.assertNotEqual(resolved_en.name, "live-notes")

    def test_daily_dir_excludes_custom_configured_live_notes_dir(self) -> None:
        custom_live_name = "\u968f\u624b\u5907\u5fd8"
        (self.root / ".runtime" / "paths.local.toml").write_text(
            '[text]\n'
            'state = "vault/02-\u4e0a\u5c42\u7a7a\u95f4/\u4e8b\u5b9e\u4e0e\u72b6\u6001"\n'
            f'live_notes = "vault/02-\u4e0a\u5c42\u7a7a\u95f4/\u4e8b\u5b9e\u4e0e\u72b6\u6001/{custom_live_name}"\n',
            encoding="utf-8",
        )
        zh_state = self.root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001"
        (zh_state / custom_live_name).mkdir(parents=True)
        resolved = V_builder.daily_dir(zh_state, repo_root=self.root)
        self.assertEqual(resolved, zh_state / "\u6bcf\u65e5\u4e8b\u8bb0")

    def test_dead_private_wrappers_removed(self) -> None:
        self.assertFalse(hasattr(V_builder, "_assert_writable_view_path"))
        self.assertFalse(hasattr(K_extract, "_context_lines"))
        self.assertFalse(hasattr(K_store, "_PII_PATTERNS"))
        self.assertTrue(hasattr(K_store, "personal_markers"))
        self.assertFalse(hasattr(K_gov, "PROTECTED_AUTHORITIES"))


class CognitionHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)
        self.ts = dt.datetime(2026, 12, 27, 10, 0)
        r1 = append_entry(
            CaptureEntry(
                timestamp=self.ts,
                source="agy",
                role="user",
                content="Small reversible tests beat big speculative rewrites when requirements still move.",
                kind="dialogue",
                entry_id="u-1",
            ),
            repo_root=self.root,
        )
        r2 = append_entry(
            CaptureEntry(
                timestamp=self.ts + dt.timedelta(minutes=5),
                source="agy",
                role="user",
                content="Second independent observation confirming small reversible tests.",
                kind="dialogue",
                entry_id="u-2",
            ),
            repo_root=self.root,
        )
        self.c1 = r1.coordinate
        self.c2 = r2.coordinate

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_formal_add_cross_run_and_in_batch_dedup(self) -> None:
        kdir = K_store.knowledge_dir(self.root)
        K_store.init_layout(self.root, None, "en")
        known = {
            self.c1: {"date": "2026-12-27", "role": "user"},
            self.c2: {"date": "2026-12-27", "role": "user"},
        }

        def _payload(formal_adds: list[dict]) -> dict:
            data = {k: [] for k in K_extract.LIST_KEYS}
            data["formal_add"] = formal_adds
            return data

        payload_item = {
            "title": "Reversible tests beat speculative rewrites",
            "judgment": "Small reversible tests beat big speculative rewrites.",
            "premises": "Requirements are still moving and feedback loops are fast.",
            "boundary": "Does not apply when a protocol breaking change is already locked.",
            "sources": [self.c1],
        }
        # In-batch duplicate: two identical items in run 1 -> only one page written.
        applied1, skipped1 = K_extract.apply_extraction(
            kdir=kdir,
            use_lang="en",
            root=self.root,
            vault=None,
            data=_payload([payload_item, dict(payload_item)]),
            last="2026-12-27",
            known=known,
        )
        self.assertEqual(len(applied1["formal_add"]), 1)
        self.assertEqual(
            [s["reason"] for s in skipped1 if s.get("action") == "formal_add"],
            ["duplicate"],
        )

        # Persisted page on disk ends with `- Sources: ...`, not raw judgment text.
        pages = K_store.list_pages(kdir, "en")
        self.assertEqual(len(pages), 1)
        self.assertIn("- Sources:", pages[0]["body"].strip().splitlines()[-1])

        # Cross-run duplicate with extra whitespace -> must still deduplicate.
        variant = dict(payload_item)
        variant["judgment"] = "  Small   reversible tests beat big speculative rewrites.  "
        applied2, skipped2 = K_extract.apply_extraction(
            kdir=kdir,
            use_lang="en",
            root=self.root,
            vault=None,
            data=_payload([variant]),
            last="2026-12-27",
            known=known,
        )
        self.assertEqual(len(applied2["formal_add"]), 0)
        self.assertEqual(
            [s["reason"] for s in skipped2 if s.get("action") == "formal_add"],
            ["duplicate"],
        )
        self.assertEqual(len(K_store.list_pages(kdir, "en")), 1)

        # New distinct source coordinate -> not a subset, so allowed.
        new_src_item = dict(payload_item)
        new_src_item["title"] = "Reversible tests confirmed again"
        new_src_item["sources"] = [self.c2]
        applied3, _skipped3 = K_extract.apply_extraction(
            kdir=kdir,
            use_lang="en",
            root=self.root,
            vault=None,
            data=_payload([new_src_item]),
            last="2026-12-27",
            known=known,
        )
        self.assertEqual(len(applied3["formal_add"]), 1)
        self.assertEqual(len(K_store.list_pages(kdir, "en")), 2)

    def test_find_entry_direct_lookup_without_scanning_all_memory(self) -> None:
        # Place an unrelated memory file that must never be touched during direct lookup.
        unrelated = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-20__other.md"
        unrelated.write_text("---\ntype: sb-mem-v2\ndate: 2026-12-20\n---\n\n### 09:00 [user] · x1\nnoise\n", encoding="utf-8")

        with mock.patch.object(K_store, "all_memory", side_effect=AssertionError("must not scan all_memory")):
            hit = K_store.find_entry(self.c1, self.root, None)
            self.assertIsNotNone(hit)
            self.assertEqual(hit.coordinate, self.c1)
            self.assertEqual(hit.entry_id, "u-1")

            # Explicit vault parameter also uses direct single-file lookup.
            hit_v = K_store.find_entry(self.c2, self.root, self.root / "vault")
            self.assertIsNotNone(hit_v)
            self.assertEqual(hit_v.coordinate, self.c2)

            # Invalid, missing, or traversal coordinates return None cleanly.
            self.assertIsNone(K_store.find_entry("no-hash-here", self.root, None))
            self.assertIsNone(K_store.find_entry("dialogue/missing.md#u-1", self.root, None))
            self.assertIsNone(K_store.find_entry("../00-principles/top.md#u-1", self.root, self.root / "vault"))

    def test_capture_thought_acquires_cognition_lock_and_skips_on_dry_run(self) -> None:
        entered: list[Path] = []
        orig_lock = K_gov.cognition_lock

        @contextlib.contextmanager
        def spy_lock(repo_root: Path):
            entered.append(repo_root)
            with orig_lock(repo_root):
                yield

        with mock.patch.object(K_gov, "cognition_lock", side_effect=spy_lock):
            dry = K_store.capture_thought("Preview thought", repo_root=self.root, dry_run=True)
            self.assertEqual(dry["status"], "dry_run")
            self.assertEqual(entered, [])
            self.assertFalse((self.root / ".runtime" / "locks" / "cognition.lock").exists())

            real = K_store.capture_thought(coordinate=self.c1, repo_root=self.root)
            self.assertEqual(real["status"], "captured")
            self.assertEqual(len(entered), 1)

        # Verify real mutual exclusion: holding cognition_lock blocks capture_thought until released.
        done = threading.Event()
        err: list[BaseException] = []

        def worker() -> None:
            try:
                K_store.capture_thought(coordinate=self.c2, repo_root=self.root)
            except BaseException as exc:  # pragma: no cover
                err.append(exc)
            finally:
                done.set()

        with K_gov.cognition_lock(self.root):
            t = threading.Thread(target=worker)
            t.start()
            time.sleep(0.15)
            self.assertFalse(done.is_set(), "capture_thought bypassed cognition_lock")
        t.join(timeout=5.0)
        self.assertTrue(done.is_set())
        self.assertEqual(err, [])


class RuntimeHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_privacy_luhn_bank_card_validation(self) -> None:
        valid_visa = "4111111111111111"
        valid_unionpay = "6222021234567890128"
        nano_ts = "1735689600123456789"
        snowflake = "1234567890123456789"
        trace_16 = "1234567890123456"
        zeros_16 = "0000000000000000"

        self.assertTrue(R_privacy.is_luhn_valid(valid_visa))
        self.assertTrue(R_privacy.is_luhn_valid(valid_unionpay))
        self.assertFalse(R_privacy.is_luhn_valid(nano_ts))
        self.assertFalse(R_privacy.is_luhn_valid(snowflake))
        self.assertFalse(R_privacy.is_luhn_valid(trace_16))
        self.assertFalse(R_privacy.is_luhn_valid(zeros_16))

        # Real Luhn-valid cards are detected and redacted.
        for card in (valid_visa, valid_unionpay):
            self.assertIn("bank_card", R_privacy.sensitive_kinds(f"card {card}", self.root))
            out = R_privacy.redact(f"card {card}", self.root)
            self.assertNotIn(card, out)
            self.assertIn("[redacted]", out)

        # Non-Luhn 16-19 digit IDs/timestamps are NOT false-positived as bank cards.
        for benign in (nano_ts, snowflake, trace_16, zeros_16):
            self.assertNotIn("bank_card", R_privacy.sensitive_kinds(f"id={benign}", self.root))
            self.assertEqual(R_privacy.redact(f"id={benign}", self.root), f"id={benign}")

        # Mixed text redacts only the Luhn-valid card and keeps the nanosecond timestamp intact.
        mixed = f"ts={nano_ts} card={valid_unionpay}"
        self.assertEqual(R_privacy.redact(mixed, self.root), f"ts={nano_ts} card=[redacted]")

        # Protected directory names remain untouched.
        self.assertEqual(len(R_privacy.PROTECTED_DIR_NAMES), 6)

    def test_audit_summarize_preserves_lines_with_unicode_line_separators(self) -> None:
        log_path = R_audit.audit_log_path(self.root)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        now = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)
        rec1 = {
            "ts": "2026-12-27T11:30:00+00:00",
            "caller": "agy",
            "module": "recall",
            "cmd": "recall",
            "mode": "hybrid",
            "fallback": "err\u2028detail",
            "hits": 3,
            "ok": True,
            "duration_ms": 12,
        }
        rec2 = {
            "ts": "2026-12-27T11:45:00+00:00",
            "caller": "codex",
            "module": "recall",
            "cmd": "sb_recall",
            "mode": "fts",
            "fallback": "line\u2029sep",
            "hits": 0,
            "ok": True,
            "duration_ms": 8,
        }
        # Deliberately embed raw U+2028 / U+2029 inside JSON lines and mix LF + CRLF.
        raw_content = (
            json.dumps(rec1, ensure_ascii=False)
            + "\n"
            + json.dumps(rec2, ensure_ascii=False)
            + "\r\n"
        )
        log_path.write_bytes(raw_content.encode("utf-8"))

        summary = R_audit.summarize_access(self.root, hours=24, recent_limit=5, now=now)
        self.assertEqual(summary["total_lines_scanned"], 2)
        self.assertEqual(summary["total_in_window"], 2)
        self.assertEqual(summary["zero_hit_recalls"], 1)
        self.assertEqual(summary["by_caller"], {"agy": 1, "codex": 1})

    def test_config_load_toml_uses_o_binary_when_available(self) -> None:
        cfg_file = self.root / ".runtime" / "hardening.toml"
        cfg_file.write_text('[seal]\nmode = "soft"\n', encoding="utf-8")

        seen_flags: list[int] = []
        real_open = os.open
        sentinel_binary = 0x8000

        def spy_open(path, flags, *args, **kwargs):
            seen_flags.append(flags)
            # Mask off synthetic sentinel on POSIX before calling real os.open.
            real_flags = flags & ~sentinel_binary if not hasattr(os, "O_BINARY") else flags
            return real_open(path, real_flags, *args, **kwargs)

        with mock.patch.object(os, "O_BINARY", sentinel_binary, create=True):
            with mock.patch.object(os, "open", side_effect=spy_open):
                parsed = R_config._load_toml_dict(cfg_file)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed["seal"]["mode"], "soft")
        self.assertTrue(seen_flags)
        self.assertTrue(seen_flags[0] & sentinel_binary)

    def test_runtime_and_tests_are_regular_packages(self) -> None:
        self.assertIsNotNone(getattr(runtime_pkg, "__file__", None))
        self.assertTrue(Path(runtime_pkg.__file__).name == "__init__.py")
        self.assertIsNotNone(getattr(tests_pkg, "__file__", None))
        self.assertTrue(Path(tests_pkg.__file__).name == "__init__.py")


class BackupStderrDeadlockHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)
        (self.root / "vault" / "00-principles" / "top.md").write_text("# Principles\n", encoding="utf-8")
        (self.root / "vault" / "01-memory" / "dialogue" / "2026-12-27__agy.md").write_text(
            "---\ntype: sb-mem-v2\n---\n\nbackup payload\n",
            encoding="utf-8",
        )
        self.recipient = self.base / "recipient.txt"
        self.recipient.write_text("age1mockpublicrecipient00000000000000000000000000000000000\n", encoding="utf-8")
        self.identity = self.base / "identity.txt"
        self.identity.write_text("AGE-SECRET-KEY-MOCK\n", encoding="utf-8")
        self.backup_dir = self.base / "backups"
        self.tmp_parent = self.base / "staging"
        self.cfg_path = self.root / ".runtime" / "backup.toml"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_cfg(self, mock_age: Path) -> None:
        self.cfg_path.write_text(
            f"""[backup]
age_bin = {json.dumps(str(mock_age))}
compression = "gzip"
recipient_file = {json.dumps(str(self.recipient))}
local_dir = {json.dumps(str(self.backup_dir))}
snapshot_prefix = "secondbrain-v2"
tmp_parent = {json.dumps(str(self.tmp_parent))}
excludes = [".obsidian", ".DS_Store"]

[retention]
daily = 7
weekly = 4
monthly = 6
""",
            encoding="utf-8",
        )

    def test_large_child_stderr_does_not_deadlock_snapshot_or_verify(self) -> None:
        noisy_age = _make_noisy_mock_age(self.base / "mock_noisy_age", stderr_bytes=200 * 1024)
        self._write_cfg(noisy_age)
        cfg = load_backup_config(self.root, self.cfg_path)

        t0 = time.monotonic()
        snap = create_snapshot(self.root, cfg, date_str="2026-12-27")
        self.assertTrue(snap["ok"])
        self.assertLess(time.monotonic() - t0, 15.0)

        t1 = time.monotonic()
        ver = verify_archive(
            self.backup_dir / "latest.tar.gz.age",
            identity_file=self.identity,
            age_bin=str(noisy_age),
            tmp_parent=self.tmp_parent,
        )
        self.assertTrue(ver["ok"])
        self.assertLess(time.monotonic() - t1, 15.0)

    def test_large_child_stderr_on_failure_raises_backup_error_without_deadlock(self) -> None:
        failing_age = _make_noisy_mock_age(
            self.base / "mock_fail_age",
            stderr_bytes=200 * 1024,
            fail_encrypt=True,
        )
        self._write_cfg(failing_age)
        cfg = load_backup_config(self.root, self.cfg_path)

        t0 = time.monotonic()
        with self.assertRaises(BackupError) as ctx:
            create_snapshot(self.root, cfg, date_str="2026-12-27")
        self.assertLess(time.monotonic() - t0, 15.0)
        self.assertIn("mock-age-stderr-noise", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
