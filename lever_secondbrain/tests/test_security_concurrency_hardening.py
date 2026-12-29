#!/usr/bin/env python3
"""Tests for Wave 8A-2 security, privacy, boundary, and FTS5 concurrency hardening."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.backup import config as backup_config
from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import extract as K_extract
from lever_secondbrain.knowledge import store as K_store
from lever_secondbrain.query import reader
from lever_secondbrain.runtime import privacy
from lever_secondbrain.safeguards import audit as S_audit
from lever_secondbrain.state import fts as F
from lever_secondbrain.tests import check_boundaries
from lever_secondbrain.views import builder as V_builder

REPO = Path(__file__).resolve().parents[2]

DIR_MY_RECORDS = "\u6211\u7684\u8bb0\u5f55"
DIR_PROTECTED = "\u53d7\u4fdd\u62a4\u8d44\u6599"
DIR_SEALED = "\u5bc6\u5c01\u5e95\u7a3f"
DIR_LEGACY_READ = "\u65e7\u9605\u8bfb\u526f\u672c"
DIR_EXPORT = "\u5bfc\u51fa"
DIR_BACKUP = "\u5907\u4efd"
STOP_ZH = "\u7981\u6b62\u8bfb\u53d6"


def _make_repo(base: Path, name: str = "repo") -> Path:
    root = base / name
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / "vault" / "00-principles").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "evolution-log.md").write_text("# Evolution\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (root / "vault" / "00-principles" / "00-personal-principles.md").write_text(
        "# Principles\n\n## P1\nVerify outputs before claiming done.\n",
        encoding="utf-8",
    )
    (root / "vault" / "00-principles" / "00-agent-rules.md").write_text(
        "# Rules\n\nKeep secrets isolated.\n",
        encoding="utf-8",
    )
    return root


def _write_raw_mem_file(
    path: Path,
    *,
    date: str = "2026-12-27",
    source: str = "agent-x",
    stream: str = "dialogue",
    extra_frontmatter: str = "",
    entries: list[tuple[str, str, str, str]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fm = [
        "---",
        "type: sb-mem-v2",
        f"date: {date}",
        f"stream: {stream}",
        f"source: {source}",
    ]
    if extra_frontmatter:
        fm.append(extra_frontmatter.strip())
    fm.append("---")
    lines = fm + [""]
    for hhmm, role, eid, body in entries:
        lines.append(f"## [{hhmm}] {role} \u00b7 id:{eid}")
        lines.append(f"<!-- ts: {date}T{hhmm}:00+08:00 | source: {source} | session: sess-1 -->")
        lines.append(body)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


class PrivacyAndViewsRedactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)
        (self.root / ".runtime" / "personal-markers.txt").write_text(
            "# comment\nSECRET_CUSTOM_NAME\nINTERNAL_PROJECT_TAG\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_store_and_audit_match_privacy_single_source_of_truth(self) -> None:
        samples = [
            "Call 13800138000 or 010-12345678 for alice@example.com",
            "ID 11010119900101123X card 6222021234567890123",
            "Key sk-abcdef1234567890xyz and api_key: supersecret999",
            "Password: SecretPass99881 and token=AuthTok99881",
            "Personal marker SECRET_CUSTOM_NAME and INTERNAL_PROJECT_TAG",
            "Completely benign engineering note with no PII.",
        ]
        for text in samples:
            expected_redacted = privacy.redact(text, self.root)
            expected_kinds = privacy.sensitive_kinds(text, self.root)
            self.assertEqual(K_store.redact(text, self.root), expected_redacted)
            self.assertEqual(S_audit._redact(text, self.root), expected_redacted)
            self.assertEqual(K_store.sensitive_kinds(text, self.root), expected_kinds)
        self.assertEqual(K_store.personal_markers(self.root), privacy.personal_markers(self.root))
        self.assertIs(K_store.redact, privacy.redact)
        self.assertIs(S_audit._redact, privacy.redact)

    def test_views_builder_redacts_all_outbound_fields_and_preserves_coordinates(self) -> None:
        numeric_eid = "1234567890123456"  # 16 digits: must NOT be redacted inside coordinate
        ts = dt.datetime(2026, 12, 27, 10, 0)
        append_entry(
            CaptureEntry(
                timestamp=ts,
                source="agent-x",
                role="user",
                content=(
                    "Contact 13912345678 email bob@example.com key sk-1234567890abcdef1234 "
                    "password: SecretPass9988 marker SECRET_CUSTOM_NAME"
                ),
                kind="dialogue",
                entry_id=numeric_eid,
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=ts + dt.timedelta(minutes=1),
                source="agent-x",
                role="user",
                content="<system-reminder>\nINJECTED_NOISE_DO_NOT_SEND\n</system-reminder>",
                kind="dialogue",
                entry_id="noise-1",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=ts + dt.timedelta(minutes=2),
                source="agent-x",
                role="user",
                content="Why did <system-reminder> leak into old logs?",
                kind="dialogue",
                entry_id="human-q1",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=ts + dt.timedelta(minutes=3),
                source="agent-x",
                role="user",
                content="<!-- ai-stop -->\nPrivate entry SECRET_STOP_BODY",
                kind="dialogue",
                entry_id="stop-1",
            ),
            repo_root=self.root,
        )

        # Put PII into fact file and existing views, plus a 16-digit coordinate anchor.
        (self.root / "vault" / "evolution-log.md").write_text(
            "- Fact with phone 13700137000 and SECRET_CUSTOM_NAME\n",
            encoding="utf-8",
        )
        vdir = self.root / "vault" / "02-spaces" / "state"
        (vdir / "event-index.md").write_text(
            f"# Event index\n\n| E | active | 2026-12-27 | 2026-12-27 | mail carol@example.com | next | "
            f"`dialogue/2026-12-27__agent-x.md#{numeric_eid}` |\n",
            encoding="utf-8",
        )
        (vdir / "hot-memory.md").write_text(
            "# Hot memory\n\n- token: topsecretvalue123\n",
            encoding="utf-8",
        )
        (vdir / "daily").mkdir(parents=True, exist_ok=True)
        (vdir / "daily" / "2026-12-27.md").write_text(
            "# Daily digest 2026-12-27\n\nOld draft with 13600136000\n",
            encoding="utf-8",
        )

        captured_prompts: list[tuple[str, str]] = []

        def stub_llm(system: str, user: str) -> str:
            captured_prompts.append((system, user))
            return json.dumps({
                "daily": "# Daily digest 2026-12-27\n\ncutoff: 2026-12-27 10:02",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n\n- clean item",
                "timeline_events": [],
            })

        report = V_builder.build_views("2026-12-27", repo_root=self.root, llm=stub_llm)
        self.assertTrue(report["ok"])
        self.assertEqual(report["entries_used"], 2)  # numeric_eid + human-q1 only
        self.assertEqual(len(captured_prompts), 1)
        prompt = captured_prompts[0][1]

        # Zero plaintext PII or markers in outbound prompt.
        for forbidden in (
            "13912345678",
            "13700137000",
            "13600136000",
            "bob@example.com",
            "carol@example.com",
            "sk-1234567890abcdef1234",
            "topsecretvalue123",
            "SecretPass9988",
            "SECRET_CUSTOM_NAME",
            "INJECTED_NOISE_DO_NOT_SEND",
            "SECRET_STOP_BODY",
        ):
            self.assertNotIn(forbidden, prompt)

        self.assertIn("[redacted]", prompt)
        # Coordinates remain intact even when entry_id is 16 digits.
        expected_coord = f"dialogue/2026-12-27__agent-x.md#{numeric_eid}"
        self.assertIn(f"coord={expected_coord}", prompt)
        self.assertIn(f"`{expected_coord}`", prompt)
        # Human question mentioning <system-reminder> is preserved.
        self.assertIn("Why did <system-reminder> leak into old logs?", prompt)

    def test_build_prompt_direct_call_also_redacts_and_filters(self) -> None:
        _sys, user = V_builder.build_prompt(
            "2026-12-27",
            "en",
            entries=[
                {
                    "time": "09:00",
                    "role": "user",
                    "source": "agy",
                    "coordinate": "dialogue/2026-12-27__agy.md#1234567890123456",
                    "content": "My phone is 13800138000 and marker SECRET_CUSTOM_NAME",
                },
                {
                    "time": "09:01",
                    "role": "user",
                    "source": "agy",
                    "coordinate": "dialogue/2026-12-27__agy.md#u-stop",
                    "content": f"{STOP_ZH}\nPrivate line SECRET_LINE",
                },
                {
                    "time": "09:02",
                    "role": "user",
                    "source": "agy",
                    "coordinate": "dialogue/2026-12-27__agy.md#u-noise",
                    "content": "[SCHEDULE REMINDER BATCH]\nHidden harness prompt",
                },
            ],
            facts=[("ops.md", "api_key=abcdef123456"), ("stop.md", "ai-stop: true\ndo not leak")],
            existing_index="email dave@example.com",
            existing_hot="phone 13500135000",
            existing_daily="marker INTERNAL_PROJECT_TAG",
            cutoff="09:00",
            repo_root=self.root,
        )
        for forbidden in (
            "13800138000",
            "13500135000",
            "SECRET_CUSTOM_NAME",
            "INTERNAL_PROJECT_TAG",
            "dave@example.com",
            "abcdef123456",
            "SECRET_LINE",
            "Hidden harness prompt",
            "do not leak",
        ):
            self.assertNotIn(forbidden, user)
        self.assertIn("coord=dialogue/2026-12-27__agy.md#1234567890123456", user)

    def test_redact_preserving_coords_is_deterministic_with_multiple_numeric_coords(self) -> None:
        c1 = "`dialogue/2026-12-27__a.md#1234567890123456`"
        c2 = "`note/2026-12-27__b.md#6222021234567890123`"
        c3 = "`dialogue/2026-12-27__c.md#13800138000`"
        sample = (
            f"{c1} phone 13800138000 {c2}{c3} "
            "email dave@example.com card 6222021234567890123 SECRET_CUSTOM_NAME"
        )
        out = V_builder._redact_preserving_coords(sample, self.root)
        self.assertIn(c1, out)
        self.assertIn(c2, out)
        self.assertIn(c3, out)
        self.assertNotIn("\x00", out)
        self.assertNotIn("dave@example.com", out)
        self.assertNotIn("SECRET_CUSTOM_NAME", out)
        # Verify the non-coordinate occurrences of the 11-digit phone and 19-digit card were redacted.
        stripped_coords = out.replace(c1, "").replace(c2, "").replace(c3, "")
        self.assertNotIn("13800138000", stripped_coords)
        self.assertNotIn("6222021234567890123", stripped_coords)

        _sys, user = V_builder.build_prompt(
            "2026-12-27",
            "en",
            entries=[],
            facts=[("evolution-log.md", f"Updated {c1} phone 13911112222")],
            existing_index=f"| E | active | {c1} {c2} | alice@example.com |",
            existing_hot=f"- item {c2} token: topsecret9999",
            existing_daily=f"draft {c3} 13700137000",
            cutoff="10:00",
            repo_root=self.root,
        )
        self.assertIn(c1, user)
        self.assertIn(c2, user)
        self.assertIn(c3, user)
        for forbidden in ("13911112222", "alice@example.com", "topsecret9999", "13700137000"):
            self.assertNotIn(forbidden, user)

    def test_coord_backtick_split_blocks_whitespace_pii_bypass_and_keeps_real_coord(self) -> None:
        # Regression for 8A2-R2: whitespace inside backticks must NOT dodge redaction.
        sneaky_pii = "`token: topsecret9988 a.md#x`"
        real_zh_coord = "`\u5bf9\u8bdd/2026-12-27__agy.md#1234567890123456`"
        sample = f"Note {sneaky_pii} and {real_zh_coord}"
        out = V_builder._redact_preserving_coords(sample, self.root)
        self.assertNotIn("topsecret9988", out)
        self.assertIn("[redacted]", out)
        self.assertIn(real_zh_coord, out)

    def test_redact_before_truncate_blocks_boundary_straddling_pii(self) -> None:
        # Place phone, email, and secret token straddling MAX_ENTRY_CHARS (2000).
        ts = dt.datetime(2026, 12, 27, 14, 0)
        entry_cases = [
            ("bound-phone", "13899887766"),
            ("bound-email", "boundary.user@example.com"),
            ("bound-secret", "sk-BoundarySecretToken1234567890"),
        ]
        for idx, (eid, secret) in enumerate(entry_cases):
            prefix_len = V_builder.MAX_ENTRY_CHARS - (len(secret) // 2) - 1
            body = ("A" * prefix_len) + " " + secret + " " + ("Z" * 120)
            self.assertLess(body.index(secret), V_builder.MAX_ENTRY_CHARS)
            self.assertGreater(body.index(secret) + len(secret), V_builder.MAX_ENTRY_CHARS)
            append_entry(
                CaptureEntry(
                    timestamp=ts + dt.timedelta(minutes=idx),
                    source="agent-x",
                    role="user",
                    content=body,
                    kind="dialogue",
                    entry_id=eid,
                ),
                repo_root=self.root,
            )

        # Place phone, email, and secret token each straddling the MAX_FACT_CHARS (30000) tail cut.
        fact_coord = "`dialogue/2026-12-27__agent-x.md#1234567890123456`"
        extra_fact_paths: list[str] = []
        fact_cases = [
            ("fact-phone.md", "13955443322", ""),
            ("fact-email.md", "fact.boundary@example.com", ""),
            ("fact-secret.md", "sk-FactBoundaryToken9876543210", f"\nref {fact_coord}\n"),
        ]
        for fname, secret, suffix in fact_cases:
            tail_len = V_builder.MAX_FACT_CHARS - (len(secret) // 2) - 1 - len(suffix)
            content = ("P" * 500) + " " + secret + " " + ("B" * tail_len) + suffix
            cut = len(content) - V_builder.MAX_FACT_CHARS
            self.assertLess(content.index(secret), cut)
            self.assertGreater(content.index(secret) + len(secret), cut)
            fpath = self.root / "vault" / fname
            fpath.write_text(content, encoding="utf-8")
            extra_fact_paths.append(str(fpath))

        # Long fact file (> MAX_FACT_CHARS) with frontmatter ai-stop at top must still be dropped.
        long_stop = self.root / "vault" / "long-stop-fact.md"
        long_stop.write_text(
            "---\nai-stop: true\n---\n" + ("Q" * (V_builder.MAX_FACT_CHARS + 500)) + "LONG_STOP_TAIL_SECRET\n",
            encoding="utf-8",
        )
        extra_fact_paths.append(str(long_stop))

        captured_prompts: list[str] = []

        def stub_llm(_system: str, user: str) -> str:
            captured_prompts.append(user)
            return json.dumps({
                "daily": "# Daily digest 2026-12-27\n\ncutoff: 2026-12-27 14:02",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n\n- ok",
                "timeline_events": [],
            })

        report = V_builder.build_views(
            "2026-12-27",
            repo_root=self.root,
            fact_files=extra_fact_paths,
            llm=stub_llm,
        )
        self.assertTrue(report["ok"])
        self.assertNotIn("long-stop-fact.md", report["fact_files"])
        prompt = captured_prompts[0]

        for forbidden in (
            "13899887766",
            "138998",
            "87766",
            "boundary.user@example.com",
            "boundary.user",
            "@example.com",
            "sk-BoundarySecretToken1234567890",
            "sk-Boundary",
            "SecretToken1234567890",
            "13955443322",
            "139554",
            "43322",
            "fact.boundary@example.com",
            "fact.boundary",
            "sk-FactBoundaryToken9876543210",
            "FactBoundaryToken",
            "9876543210",
            "LONG_STOP_TAIL_SECRET",
        ):
            self.assertNotIn(forbidden, prompt)
        self.assertIn(fact_coord, prompt)
        self.assertIn("coord=dialogue/2026-12-27__agent-x.md#bound-phone", prompt)


class ReaderAndProtectedZoneHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)
        self.mdir = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_get_by_coordinate_blocks_sibling_prefix_traversal_symlinks_and_protected(self) -> None:
        # Legitimate entry inside 01-memory.
        _write_raw_mem_file(
            self.mdir / "dialogue" / "2026-12-27__ok.md",
            entries=[
                ("09:00", "user", "ok-1", "normal readable line"),
                ("09:01", "user", "stop-1", "#AI-STOP\nblocked line"),
                ("09:02", "user", "stop-2", f"<!-- {STOP_ZH} -->\nblocked line"),
                ("09:03", "user", "noise-1", "<system-reminder>\nexact coord still readable\n</system-reminder>"),
            ],
        )

        # Sibling directory with matching string prefix ("01-memory-evil").
        evil_dir = self.root / "vault" / "01-memory-evil"
        _write_raw_mem_file(
            evil_dir / "2026-12-27__evil.md",
            entries=[("09:00", "user", "evil-1", "SIBLING_PREFIX_ESCAPE_SECRET")],
        )

        # Protected directories inside 01-memory.
        for pdir in (DIR_MY_RECORDS, DIR_PROTECTED, DIR_SEALED, DIR_LEGACY_READ, DIR_EXPORT, DIR_BACKUP):
            _write_raw_mem_file(
                self.mdir / pdir / "2026-12-27__priv.md",
                entries=[("09:00", "user", "priv-1", f"PRIVATE_DATA_{pdir}")],
            )

        # Symlink attacks:
        # 1) Innocuous symlink pointing into protected dir.
        innocuous_link = self.mdir / "dialogue" / "alias-to-protected.md"
        innocuous_link.symlink_to(self.mdir / DIR_MY_RECORDS / "2026-12-27__priv.md")
        # 2) Protected-named symlink pointing to normal file.
        prot_link_dir = self.mdir / DIR_PROTECTED / "link-to-ok.md"
        prot_link_dir.symlink_to(self.mdir / "dialogue" / "2026-12-27__ok.md")
        # 3) Symlink escaping to sibling evil directory.
        escape_link = self.mdir / "dialogue" / "escape.md"
        escape_link.symlink_to(evil_dir / "2026-12-27__evil.md")

        # File with frontmatter ai-stop marker.
        _write_raw_mem_file(
            self.mdir / "dialogue" / "2026-12-27__header_stop.md",
            extra_frontmatter="tags: [ai-stop]",
            entries=[("09:00", "user", "hstop-1", "header blocked content")],
        )

        # Positive checks.
        ok_hit = reader.get_by_coordinate("dialogue/2026-12-27__ok.md#ok-1", repo_root=self.root)
        self.assertIsNotNone(ok_hit)
        self.assertEqual(ok_hit.content, "normal readable line")  # type: ignore[union-attr]
        # Non-protected exact coordinate lookup keeps access to historical noise entry.
        noise_hit = reader.get_by_coordinate("dialogue/2026-12-27__ok.md#noise-1", repo_root=self.root)
        self.assertIsNotNone(noise_hit)

        # Negative security checks (all must return None).
        blocked_coords = [
            "../01-memory-evil/2026-12-27__evil.md#evil-1",
            "../../CHANGELOG.md#x",
            f"{evil_dir}/2026-12-27__evil.md#evil-1",
            f"{DIR_MY_RECORDS}/2026-12-27__priv.md#priv-1",
            f"{DIR_PROTECTED}/2026-12-27__priv.md#priv-1",
            f"{DIR_SEALED}/2026-12-27__priv.md#priv-1",
            f"{DIR_LEGACY_READ}/2026-12-27__priv.md#priv-1",
            f"{DIR_EXPORT}/2026-12-27__priv.md#priv-1",
            f"{DIR_BACKUP}/2026-12-27__priv.md#priv-1",
            "dialogue/alias-to-protected.md#priv-1",
            f"{DIR_PROTECTED}/link-to-ok.md#ok-1",
            "dialogue/escape.md#evil-1",
            "dialogue/2026-12-27__ok.md#stop-1",
            "dialogue/2026-12-27__ok.md#stop-2",
            "dialogue/2026-12-27__header_stop.md#hstop-1",
        ]
        for coord in blocked_coords:
            self.assertIsNone(
                reader.get_by_coordinate(coord, repo_root=self.root),
                f"coordinate must be blocked: {coord}",
            )

    def test_is_protected_path_ignores_ancestor_outside_base(self) -> None:
        nested = self.base / DIR_BACKUP / "workspace" / "01-memory" / "dialogue" / "2026-12-27__ok.md"
        nested.parent.mkdir(parents=True)
        nested.write_text("ok\n", encoding="utf-8")
        mem_base = self.base / DIR_BACKUP / "workspace" / "01-memory"
        self.assertFalse(privacy.is_protected_path(nested, mem_base))
        self.assertTrue(privacy.is_protected_path(mem_base / DIR_BACKUP / "secret.md", mem_base))

    def test_is_protected_path_relative_base_and_relative_symlink_no_double_join(self) -> None:
        secret = self.mdir / DIR_MY_RECORDS / "secret.md"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("PRIVATE\n", encoding="utf-8")

        normal = self.mdir / "dialogue" / "normal.md"
        normal.parent.mkdir(parents=True, exist_ok=True)
        normal.write_text("ok\n", encoding="utf-8")

        rel_link = self.mdir / "dialogue" / "rel-alias.md"
        rel_link.symlink_to(Path("..") / DIR_MY_RECORDS / "secret.md")

        prev_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            rel_base = Path("vault") / "01-memory"
            self.assertTrue(privacy.is_protected_path(rel_base / "dialogue" / "rel-alias.md", rel_base))
            self.assertTrue(privacy.is_protected_path(Path("dialogue") / "rel-alias.md", rel_base))
            self.assertFalse(privacy.is_protected_path(rel_base / "dialogue" / "normal.md", rel_base))
        finally:
            os.chdir(prev_cwd)

    def test_full_chain_skips_protected_stop_and_injected_noise(self) -> None:
        # Protected directory file.
        _write_raw_mem_file(
            self.mdir / DIR_MY_RECORDS / "2026-12-27__priv.md",
            entries=[("09:00", "user", "p1", "FORBIDDEN_PROTECTED_SECRET")],
        )
        # File with frontmatter ai-stop.
        _write_raw_mem_file(
            self.mdir / "dialogue" / "2026-12-27__stop_fm.md",
            extra_frontmatter="tags: [AI-STOP]",
            entries=[("09:05", "user", "s1", "FORBIDDEN_FRONTMATTER_STOP")],
        )
        # File with Chinese stop marker in filename.
        _write_raw_mem_file(
            self.mdir / "dialogue" / f"2026-12-27__{STOP_ZH}.md",
            entries=[("09:06", "user", "s2", "FORBIDDEN_FILENAME_STOP")],
        )
        # Normal file with mixed entries.
        _write_raw_mem_file(
            self.mdir / "dialogue" / "2026-12-27__mix.md",
            entries=[
                ("09:10", "user", "u-ok", "Real architecture decision about deterministic pipelines."),
                ("09:11", "user", "u-noise", "<system-reminder>\nFORBIDDEN_INJECTED_NOISE\n</system-reminder>"),
                ("09:12", "user", "u-stop", f"{STOP_ZH}\nPersonal note FORBIDDEN_ENTRY_STOP"),
                ("09:13", "user", "u-discuss", "How do we prevent <system-reminder> from polluting views?"),
                ("09:14", "assistant", "a-ok", "We filter injected user envelopes at both capture and read time."),
            ],
        )

        # 1. reader public file enumerator & iter_all_entries
        files = reader.iter_memory_files(self.mdir)
        # Protected directory and stop-marked filename are pruned before reading;
        # normal-named frontmatter-stop file is enumerated then dropped by _parse_file().
        self.assertEqual([f.name for f in files], ["2026-12-27__mix.md", "2026-12-27__stop_fm.md"])
        self.assertEqual(reader._parse_file(self.mdir / "dialogue" / "2026-12-27__stop_fm.md", self.mdir), [])
        all_hits = reader.iter_all_entries(repo_root=self.root)
        all_ids = [h.entry_id for h in all_hits]
        self.assertNotIn("p1", all_ids)
        self.assertNotIn("s1", all_ids)
        self.assertNotIn("s2", all_ids)
        self.assertNotIn("u-stop", all_ids)
        self.assertIn("u-ok", all_ids)
        self.assertIn("u-discuss", all_ids)

        # 2. FTS5 index & search
        dry = F.index_memory(repo_root=self.root, dry_run=True)
        self.assertEqual(dry["files_seen"], 2)
        self.assertFalse((F.db_path(self.root).parent / ".fts5.lock").exists())
        self.assertFalse(F.db_path(self.root).exists())

        rep = F.index_memory(repo_root=self.root)
        self.assertEqual(rep["total_files"], 2)
        self.assertEqual(rep["total_entries"], 3)  # u-ok, u-discuss, a-ok
        for forbidden_q in (
            "FORBIDDEN_PROTECTED_SECRET",
            "FORBIDDEN_FRONTMATTER_STOP",
            "FORBIDDEN_FILENAME_STOP",
            "FORBIDDEN_ENTRY_STOP",
            "FORBIDDEN_INJECTED_NOISE",
        ):
            self.assertEqual(F.search(forbidden_q, repo_root=self.root)["count"], 0)
        self.assertEqual(F.search("deterministic", repo_root=self.root)["count"], 1)
        self.assertEqual(F.search("polluting", repo_root=self.root)["count"], 1)

        # 3. views/builder collect_day
        v_entries, v_counts = V_builder.collect_day("2026-12-27", self.root)
        self.assertEqual([e["coordinate"].split("#")[1] for e in v_entries], ["u-ok", "u-discuss", "a-ok"])
        self.assertEqual(v_counts, {"user": 2, "assistant": 1})

        # 4. knowledge/extract collect_period (zero drops, zero leakage)
        days, k_counts, k_stats = K_extract.collect_period("2026-12-27", "2026-12-27", self.root, None)
        K_extract._assert_no_drops(k_stats, "test_full_chain")
        self.assertEqual(k_counts, {"user": 2, "assistant": 1})
        self.assertEqual(k_stats["entries_dropped"], 0)
        day_text = days[0]["text"]
        for forbidden in (
            "FORBIDDEN_PROTECTED_SECRET",
            "FORBIDDEN_FRONTMATTER_STOP",
            "FORBIDDEN_FILENAME_STOP",
            "FORBIDDEN_ENTRY_STOP",
            "FORBIDDEN_INJECTED_NOISE",
        ):
            self.assertNotIn(forbidden, day_text)
        self.assertIn("u-ok", day_text)
        self.assertIn("u-discuss", day_text)

        # 5. safeguards/audit collect_entries
        a_entries, a_counts, a_coords = S_audit.collect_entries("2026-12-27", "2026-12-27", self.root, None)
        self.assertEqual(a_counts, {"user": 2, "assistant": 1})
        self.assertEqual(len(a_entries), 3)
        self.assertEqual(
            sorted(c.split("#")[1] for c in a_coords),
            ["a-ok", "u-discuss", "u-ok"],
        )

    def test_has_stop_marker_structural_only_and_no_prose_false_positives(self) -> None:
        # Positive structural markers must trigger.
        positives = [
            "ai-stop: true",
            "AI-STOP: yes",
            f"{STOP_ZH}: 1",
            "ai-stop: on",
            "---\ntags: [private, ai-stop]\n---",
            f"---\nlabels: [{STOP_ZH}]\n---",
            "---\ntags:\n  - private\n  - ai-stop\n---",
            f"  - {STOP_ZH}",
            "tags: #private #ai-stop",
            "#ai-stop",
            "# ai-stop",
            "<!-- ai-stop -->",
            f"<!-- {STOP_ZH} -->",
            "ai-stop",
            STOP_ZH,
            "intro line\n<!-- AI-STOP -->\nsecret body",
        ]
        for sample in positives:
            with self.subTest(positive=sample):
                self.assertTrue(privacy.has_stop_marker(sample))

        # Normal prose, inline code, substrings, and falsy keys must NEVER trigger.
        negatives = [
            "do not read files marked ai-stop",
            f'Never read files marked `ai-stop` or "{STOP_ZH}" in rules.',
            "My favorite timer app is chai-stopwatch for interval training.",
            "ai-stop: false",
            "ai-stop: no",
            "tags: [chai-stopwatch, rules]",
            "- Discussed ai-stop policy with the team.",
            f"We audited how {STOP_ZH} works in reader.py.",
        ]
        for sample in negatives:
            with self.subTest(negative=sample):
                self.assertFalse(privacy.has_stop_marker(sample))

        # Filename and folder path-segment protection stays active.
        self.assertTrue(privacy.is_protected_path(self.mdir / "dialogue" / "secret-ai-stop.md", self.mdir))
        self.assertTrue(privacy.is_protected_path(self.mdir / STOP_ZH / "note.md", self.mdir))

        # End-to-end check: prose entry + prose fact file remain 100% visible across reader/coord/fts/views.
        prose_entry = (
            f'Discussing rules: do not read files marked `ai-stop` or "{STOP_ZH}". '
            "Also note chai-stopwatch benchmark passed."
        )
        _write_raw_mem_file(
            self.mdir / "dialogue" / "2026-12-27__prose.md",
            entries=[("11:00", "user", "prose-1", prose_entry)],
        )
        prose_fact = self.root / "vault" / "evolution-log.md"
        prose_fact.write_text(
            f'- Hardened `ai-stop` and "{STOP_ZH}" detection; chai-stopwatch stays visible.\n',
            encoding="utf-8",
        )

        # 1. reader & get_by_coordinate
        hits = reader.list_by_date("2026-12-27", repo_root=self.root)
        self.assertEqual([h.entry_id for h in hits], ["prose-1"])
        exact = reader.get_by_coordinate("dialogue/2026-12-27__prose.md#prose-1", repo_root=self.root)
        self.assertIsNotNone(exact)
        self.assertIn("chai-stopwatch", exact.content)  # type: ignore[union-attr]

        # 2. fts
        idx_rep = F.index_memory(repo_root=self.root)
        self.assertEqual(idx_rep["total_entries"], 1)
        fts_res = F.search("chai-stopwatch", repo_root=self.root)
        self.assertEqual(fts_res["count"], 1)
        self.assertEqual(fts_res["hits"][0]["entry_id"], "prose-1")

        # 3. views (both entry and fact file preserved in prompt)
        v_entries, _ = V_builder.collect_day("2026-12-27", self.root)
        self.assertEqual(len(v_entries), 1)
        captured: list[str] = []

        def stub_llm(_sys: str, user: str) -> str:
            captured.append(user)
            return json.dumps({
                "daily": "# Daily digest 2026-12-27\n\ncutoff: 2026-12-27 11:00",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n\n- ok",
                "timeline_events": [],
            })

        v_rep = V_builder.build_views("2026-12-27", repo_root=self.root, llm=stub_llm)
        self.assertTrue(v_rep["ok"])
        self.assertIn("evolution-log.md", v_rep["fact_files"])
        self.assertIn("chai-stopwatch benchmark passed", captured[0])
        self.assertIn("chai-stopwatch stays visible", captured[0])


class FtsLockAndAtomicRebuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_reset_rebuild_failure_preserves_existing_wal_index_and_cleans_temp(self) -> None:
        ts = dt.datetime(2026, 12, 27, 9, 0)
        append_entry(
            CaptureEntry(
                timestamp=ts,
                source="agent-x",
                role="user",
                content="ALPHA_ORIGINAL_INDEXED_PAYLOAD",
                kind="dialogue",
                entry_id="alpha-1",
            ),
            repo_root=self.root,
        )
        first = F.index_memory(repo_root=self.root)
        self.assertEqual(first["total_entries"], 1)
        self.assertEqual(F.search("ALPHA_ORIGINAL_INDEXED_PAYLOAD", repo_root=self.root)["count"], 1)

        # Add a second entry, then force reset=True to fail mid-rebuild.
        append_entry(
            CaptureEntry(
                timestamp=ts + dt.timedelta(minutes=1),
                source="agent-x",
                role="user",
                content="BETA_NEW_PAYLOAD",
                kind="dialogue",
                entry_id="beta-1",
            ),
            repo_root=self.root,
        )
        with mock.patch.object(F, "_populate_index", side_effect=RuntimeError("simulated rebuild crash")):
            with self.assertRaisesRegex(RuntimeError, "simulated rebuild crash"):
                F.index_memory(repo_root=self.root, reset=True)

        # Original index remains 100% readable and intact; temp files cleaned up.
        db = F.db_path(self.root)
        self.assertTrue(db.is_file())
        leftovers = list(db.parent.glob(".fts5.rebuild.*"))
        self.assertEqual(leftovers, [])
        res = F.search("ALPHA_ORIGINAL_INDEXED_PAYLOAD", repo_root=self.root)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["hits"][0]["entry_id"], "alpha-1")

        # Now run a clean atomic reset=True rebuild over the WAL database.
        rebuilt = F.index_memory(repo_root=self.root, reset=True)
        self.assertEqual(rebuilt["total_entries"], 2)
        self.assertEqual(list(db.parent.glob(".fts5.rebuild.*")), [])
        self.assertFalse(Path(str(db) + "-wal").exists())
        self.assertFalse(Path(str(db) + "-shm").exists())

        conn = sqlite3.connect(str(db))
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(integrity, "ok")
        self.assertEqual(F.search("ALPHA_ORIGINAL_INDEXED_PAYLOAD", repo_root=self.root)["count"], 1)
        self.assertEqual(F.search("BETA_NEW_PAYLOAD", repo_root=self.root)["count"], 1)

        # Subsequent incremental run still succeeds cleanly.
        inc = F.index_memory(repo_root=self.root, reset=False)
        self.assertEqual(inc["files_skipped"], 1)
        self.assertEqual(inc["total_entries"], 2)

    def test_concurrent_index_memory_with_flock_no_errors(self) -> None:
        ts = dt.datetime(2026, 12, 27, 11, 0)
        for i in range(6):
            append_entry(
                CaptureEntry(
                    timestamp=ts + dt.timedelta(minutes=i),
                    source="agent-x",
                    role="user",
                    content=f"concurrent entry payload number_{i}",
                    kind="dialogue",
                    entry_id=f"c-{i}",
                ),
                repo_root=self.root,
            )

        # Run mixed incremental and reset builds across worker threads concurrently.
        def worker(i: int) -> dict:
            return F.index_memory(repo_root=self.root, reset=(i % 2 == 0))

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(worker, range(6)))

        for rep in results:
            self.assertEqual(rep["total_entries"], 6)

        # Verify external process flock actually serializes index_memory.
        db = F.db_path(self.root)
        lock_file = db.parent / ".fts5.lock"
        with subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import sys, time; "
                    "from lever_secondbrain.runtime.filelock import lock_file, unlock_file; "
                    "f = open(sys.argv[1], 'a+'); "
                    "lock_file(f, exclusive=True, blocking=True); "
                    "print('LOCKED', flush=True); "
                    "time.sleep(0.35); "
                    "unlock_file(f); "
                    "f.close()"
                ),
                str(lock_file),
            ],
            cwd=str(REPO),
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as holder:
            assert holder.stdout is not None
            ready = holder.stdout.readline().strip()
            self.assertEqual(ready, "LOCKED")
            t0 = time.monotonic()
            rep = F.index_memory(repo_root=self.root, reset=True)
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.2)
            self.assertEqual(rep["total_entries"], 6)
            holder.wait(timeout=5)

    def test_fts_read_lock_shared_and_never_creates_lock_on_missing_db(self) -> None:
        db = F.db_path(self.root)
        lock_file = db.parent / ".fts5.lock"
        self.assertFalse(db.exists())
        self.assertFalse(lock_file.exists())

        # status() and search() on non-existent DB must never create .fts5.lock.
        st = F.status(repo_root=self.root)
        self.assertFalse(st["exists"])
        with self.assertRaises(F.StateError):
            F.search("anything", repo_root=self.root)
        self.assertFalse(lock_file.exists())

        # Index data, then verify LOCK_EX blocks search() and status() until released.
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 12, 0),
                source="agent-x",
                role="user",
                content="SHARED_LOCK_VERIFICATION_PAYLOAD",
                kind="dialogue",
                entry_id="sh-1",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)
        self.assertTrue(lock_file.exists())

        for label, fn in (
            ("search", lambda: F.search("SHARED_LOCK_VERIFICATION_PAYLOAD", repo_root=self.root)),
            ("status", lambda: F.status(repo_root=self.root)),
        ):
            with self.subTest(read_op=label):
                with subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import sys, time; "
                            "from lever_secondbrain.runtime.filelock import lock_file, unlock_file; "
                            "f = open(sys.argv[1], 'a+'); "
                            "lock_file(f, exclusive=True, blocking=True); "
                            "print('LOCKED', flush=True); "
                            "time.sleep(0.3); "
                            "unlock_file(f); "
                            "f.close()"
                        ),
                        str(lock_file),
                    ],
                    cwd=str(REPO),
                    stdout=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                ) as holder:
                    assert holder.stdout is not None
                    self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
                    t0 = time.monotonic()
                    res = fn()
                    elapsed = time.monotonic() - t0
                    self.assertGreaterEqual(elapsed, 0.15)
                    if label == "search":
                        self.assertEqual(res["count"], 1)
                    else:
                        self.assertEqual(res["entries"], 1)
                    holder.wait(timeout=5)

        # Concurrent readers (search/status) and atomic reset writers succeed with zero errors.
        def mixed_op(i: int) -> int:
            if i % 3 == 0:
                return F.index_memory(repo_root=self.root, reset=True)["total_entries"]
            if i % 3 == 1:
                return F.search("SHARED_LOCK_VERIFICATION_PAYLOAD", repo_root=self.root)["count"]
            return F.status(repo_root=self.root)["entries"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            out = list(pool.map(mixed_op, range(12)))
        self.assertEqual(out, [1] * 12)

    def test_pre_upgrade_db_filter_version_rebuild_and_stale_search_frontmatter_guard(self) -> None:
        # Regression for 8A2-R2-B1:
        # 1) Pre-upgrade DB missing meta.filter_version still holds an entry from a file
        #    whose frontmatter carries `ai-stop: true`.
        # 2) Direct search() against that stale DB MUST return zero hits (defense-in-depth).
        # 3) Incremental index_memory(reset=False) MUST detect missing filter_version,
        #    atomically rebuild, sweep stale `.fts5.rebuild.*.sqlite*` crash files,
        #    and drop the ai-stop file even if mtime/size did not change.
        mdir = self.root / "vault" / "01-memory"
        stop_file = mdir / "dialogue" / "2026-12-27__later_stop.md"
        keep_file = mdir / "dialogue" / "2026-12-27__keep.md"
        _write_raw_mem_file(
            stop_file,
            entries=[("09:00", "user", "ls-1", "STALE_FRONTMATTER_SECRET_TOKEN")],
        )
        _write_raw_mem_file(
            keep_file,
            entries=[("09:05", "user", "kp-1", "CLEAN_PERSISTENT_ENTRY_TOKEN")],
        )

        initial = F.index_memory(repo_root=self.root)
        self.assertEqual(initial["total_entries"], 2)
        self.assertEqual(F.search("STALE_FRONTMATTER_SECRET_TOKEN", repo_root=self.root)["count"], 1)

        # Rewrite stop_file with frontmatter `ai-stop: true` and simulate a pre-W8A2 DB:
        # delete `filter_version` from meta AND pin recorded mtime/size to the updated file
        # so an ordinary incremental skip would have missed it without filter_version.
        _write_raw_mem_file(
            stop_file,
            extra_frontmatter="ai-stop: true",
            entries=[("09:00", "user", "ls-1", "STALE_FRONTMATTER_SECRET_TOKEN")],
        )
        st = stop_file.stat()
        db = F.db_path(self.root)
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("DELETE FROM meta WHERE key = 'filter_version'")
            conn.execute(
                "UPDATE files SET mtime = ?, size = ? WHERE path = ?",
                (st.st_mtime, st.st_size, "dialogue/2026-12-27__later_stop.md"),
            )
            conn.commit()
        finally:
            conn.close()

        # Defense-in-depth: search() directly against stale DB BEFORE running index_memory().
        stale_res = F.search("STALE_FRONTMATTER_SECRET_TOKEN", repo_root=self.root)
        self.assertEqual(stale_res["count"], 0)
        self.assertEqual(F.search("CLEAN_PERSISTENT_ENTRY_TOKEN", repo_root=self.root)["count"], 1)

        # Plant stale crash leftovers in db.parent; index_memory() under LOCK_EX must sweep them.
        orphan_main = db.parent / ".fts5.rebuild.crashed123.sqlite"
        orphan_wal = db.parent / ".fts5.rebuild.crashed123.sqlite-wal"
        orphan_main.write_bytes(b"stale")
        orphan_wal.write_bytes(b"stale-wal")

        # Incremental index_memory(reset=False) triggers one-time atomic rebuild via filter_version.
        upgraded = F.index_memory(repo_root=self.root, reset=False)
        self.assertEqual(upgraded["total_entries"], 1)
        self.assertFalse(orphan_main.exists())
        self.assertFalse(orphan_wal.exists())
        self.assertEqual(F.search("STALE_FRONTMATTER_SECRET_TOKEN", repo_root=self.root)["count"], 0)
        self.assertEqual(F.search("CLEAN_PERSISTENT_ENTRY_TOKEN", repo_root=self.root)["count"], 1)

        # Verify meta.filter_version is now persisted and entries table physically purged the stop row.
        conn = sqlite3.connect(str(db))
        try:
            fv = conn.execute("SELECT value FROM meta WHERE key = 'filter_version'").fetchone()
            self.assertIsNotNone(fv)
            self.assertEqual(fv[0], F.FILTER_VERSION)
            raw_count = conn.execute(
                "SELECT COUNT(*) FROM entries WHERE path = ?",
                ("dialogue/2026-12-27__later_stop.md",),
            ).fetchone()[0]
            self.assertEqual(raw_count, 0)
        finally:
            conn.close()

        # Subsequent incremental run skips unchanged files (no redundant rebuild).
        inc = F.index_memory(repo_root=self.root, reset=False)
        self.assertEqual(inc["files_indexed"], 0)
        self.assertEqual(inc["files_skipped"], 2)


class LowCostDebtCleanupTests(unittest.TestCase):
    def test_find_binary_falls_back_to_standard_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_dir = Path(td)
            fake_age = fake_dir / "age"
            fake_age.write_text("#!/bin/sh\necho v1.0\n", encoding="utf-8")
            fake_age.chmod(fake_age.stat().st_mode | stat.S_IXUSR)
            with (
                mock.patch.object(shutil, "which", return_value=None),
                mock.patch.object(backup_config, "FALLBACK_BIN_DIRS", (str(fake_dir),)),
            ):
                self.assertEqual(backup_config.find_binary("age"), str(fake_age))
                self.assertIsNone(backup_config.find_binary("nonexistent-bin-xyz"))

    def test_check_boundaries_ignores_negated_quota_phrases_only(self) -> None:
        negated = "There is NO fixed 30-day expiry or TTL: never drop old items."
        positive = "Hypotheses have a fixed " + "30-day" + " expiry and are dropped."
        mixed = "There is no fixed 30-day expiry, but " + "limit to " + "5 items."

        def match_line(line: str) -> str | None:
            for pat in check_boundaries.QUOTA_PATTERNS:
                for m in pat.finditer(line):
                    if check_boundaries._is_negated_quota_match(line, m):
                        continue
                    return m.group(0)
            return None

        self.assertIsNone(match_line(negated))
        self.assertIsNotNone(match_line(positive))
        self.assertEqual(match_line(mixed), "limit to " + "5 items")


if __name__ == "__main__":
    unittest.main()
