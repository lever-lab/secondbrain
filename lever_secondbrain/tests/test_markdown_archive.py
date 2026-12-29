"""Comprehensive unit & CLI tests for the markdown_archive batch_import adapter."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture.adapters.platforms import markdown_archive as MA
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.media.mounts import resolve_uri
from lever_secondbrain.query.reader import iter_all_entries

REPO = Path(__file__).resolve().parents[2]


def _setup_sandbox_repo(tmp_dir: Path) -> Path:
    root = tmp_dir / "repo"
    (root / "lever_secondbrain").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    return root


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class MarkdownArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = _setup_sandbox_repo(self.tmp)
        self.archive = self.tmp / "archive_export"
        (self.archive / "notes").mkdir(parents=True)
        (self.archive / "metadata").mkdir(parents=True)
        (self.archive / "audio").mkdir(parents=True)

    def tearDown(self) -> None:
        # Restore permissions on any chmod-000 test files before cleanup.
        for p in self.tmp.rglob("*"):
            try:
                if not p.is_symlink():
                    os.chmod(p, 0o700 if p.is_dir() else 0o600)
            except OSError:
                pass
        self._tmp.cleanup()

    def test_registry_and_example_rules_template(self) -> None:
        adapter = capture_registry.get_adapter("markdown_archive")
        self.assertEqual(adapter.name, "markdown_archive")
        self.assertEqual(adapter.default_source, "markdown-archive")
        self.assertEqual(adapter.suffixes, (".md",))
        self.assertEqual(capture_registry.adapter_source_kind(adapter), "batch_import")

        listed = {item["name"]: item for item in capture_registry.list_adapters()}
        self.assertIn("markdown_archive", listed)
        self.assertEqual(listed["markdown_archive"]["source_kind"], "batch_import")

        # Verify tracked example rules template parses cleanly on Python 3.9+ stdlib.
        example_toml = REPO / "templates" / "runtime" / "markdown_archive_rules.example.toml"
        rules = MA.load_rules(example_toml)
        self.assertEqual(rules.default_stream, "writing")
        self.assertEqual(rules.default_role, "note")
        self.assertTrue(rules.prefer_title_date)
        self.assertTrue(rules.skip_undated)
        self.assertTrue(rules.dedupe_exact)
        self.assertIn("secret", rules.pii_block_kinds)
        self.assertGreaterEqual(len(rules.routes), 4)

    def test_preopen_sensitive_gates_never_open_blocked_files(self) -> None:
        # 1. .secondbrainignore with leading slash, directory prefix, and glob.
        _write_text(
            self.archive / ".secondbrainignore",
            "# comments allowed\n"
            "/notes/ignored-exact.md\n"
            "/notes/private_dir/\n"
            "*.secret.md\n",
        )
        # 2. sensitive-skip-manifest.json with multiple schema shapes + derivative_copies + id.
        manifest_data = {
            "entries": [{"path": "notes/manifest-entry.md"}],
            "sensitive_notes": [{"rel_path": "manifest-rel.md", "derivative_copies": ["notes/deriv-copy.md"]}],
            "files": ["notes/manifest-file.md"],
            "youdao_file_ids": ["YID-BLOCKED-999"],
        }
        _write_text(
            self.archive / "metadata" / "sensitive-skip-manifest.json",
            json.dumps(manifest_data, ensure_ascii=False, indent=2),
        )

        # Write corrupt non-UTF8 bytes AND chmod 000 on every path-blocked file:
        # if the adapter ever tried to open() any of them, read_text() would fail!
        unreadable_targets = [
            self.archive / "notes" / "ignored-exact.md",
            self.archive / "notes" / "private_dir" / "inside.md",
            self.archive / "notes" / "sub" / "token.secret.md",
            self.archive / "notes" / "manifest-entry.md",
            self.archive / "notes" / "manifest-rel.md",
            self.archive / "notes" / "deriv-copy.md",
            self.archive / "notes" / "manifest-file.md",
            self.archive / "notes" / "\u6211\u7684\u8bb0\u5f55" / "personal.md",
            self.archive / "notes" / "ai-stop" / "blocked.md",
        ]
        for target in unreadable_targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\xff\xfe\x00invalid-utf8")
            os.chmod(target, 0o000)

        # Symlink inside archive pointing to an ignored file must also be blocked before open.
        alias_link = self.archive / "notes" / "innocent-alias.md"
        alias_link.symlink_to(self.archive / "notes" / "ignored-exact.md")

        # Symlink escaping archive root (file and directory).
        outside_dir = self.tmp / "outside_secret"
        outside_file = _write_text(outside_dir / "leak.md", "---\ncreated_at: 2020-01-01\n---\noutside")
        (self.archive / "notes" / "escape.md").symlink_to(outside_file)
        (self.archive / "notes" / "escape_dir").symlink_to(outside_dir)

        # Manifest ID match (path not in manifest, ID matches).
        _write_text(
            self.archive / "notes" / "by-id.md",
            "---\ncreated_at: 2021-02-03\nyoudao_file_id: YID-BLOCKED-999\n---\nShould be skipped by ID.\n",
        )

        # Frontmatter sensitive flags.
        _write_text(
            self.archive / "notes" / "fm-sens.md",
            "---\ncreated_at: 2021-02-03\nsensitive: true\n---\nHidden body.\n",
        )
        _write_text(
            self.archive / "notes" / "fm-skip.md",
            "---\ncreated_at: 2021-02-03\nsecondbrain_skip: true\n---\nHidden body.\n",
        )
        _write_text(
            self.archive / "notes" / "fm-policy.md",
            "---\ncreated_at: 2021-02-03\ningest_policy: skip_never_send_to_llm\n---\nHidden body.\n",
        )

        # Structural stop marker.
        _write_text(
            self.archive / "notes" / "stop-note.md",
            "---\ncreated_at: 2021-02-03\ntags: [journal, ai-stop]\n---\nStop reading this.\n",
        )

        # One clean valid note.
        _write_text(
            self.archive / "notes" / "clean-note.md",
            "---\ntitle: Clean Reflection\ncreated_at: 2021-05-06T09:15:00\n---\nA completely safe reflection.\n",
        )

        adapter = MA.MarkdownArchiveAdapter()
        parsed, summary = adapter.parse_batch(self.archive)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual(summary["accepted"], 1)
        by_reason = summary["skipped_by_reason"]
        self.assertEqual(by_reason["secondbrainignore"], 4)  # 3 direct + 1 in-archive symlink alias
        self.assertEqual(by_reason["sensitive_manifest"], 5)  # 4 path matches + 1 ID match
        self.assertEqual(by_reason["protected_path"], 2)
        self.assertEqual(by_reason["symlink_escape"], 2)  # 1 file symlink + 1 dir symlink
        self.assertEqual(by_reason["frontmatter_sensitive"], 3)
        self.assertEqual(by_reason["stop_marker"], 1)

    def test_malformed_sensitive_manifest_fails_closed(self) -> None:
        _write_text(self.archive / "metadata" / "sensitive-skip-manifest.json", "{broken json")
        _write_text(
            self.archive / "notes" / "good.md",
            "---\ncreated_at: 2021-01-01\n---\nBody text.\n",
        )
        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive)
        self.assertEqual(len(parsed.entries), 0)
        self.assertTrue(parsed.errors)
        self.assertIn("sensitive-skip-manifest.json", parsed.errors[0])
        self.assertEqual(summary["accepted"], 0)

    def test_pii_secret_gate_zero_leak_and_non_disableable_secret(self) -> None:
        fake_phone = "13812345678"
        fake_id = "110101199001011234"
        fake_card = "6222021234567890123"
        fake_token = "sk-" + "testTokenValue" + "1234567890abcd"

        _write_text(
            self.archive / "notes" / "has-phone.md",
            f"---\ncreated_at: 2021-03-01\n---\nCall me at {fake_phone} later.\n",
        )
        _write_text(
            self.archive / "notes" / "has-id.md",
            f"---\ncreated_at: 2021-03-02\n---\nIdentity number {fake_id} saved here.\n",
        )
        _write_text(
            self.archive / "notes" / "has-card.md",
            f"---\ncreated_at: 2021-03-03\n---\nCard {fake_card} reference.\n",
        )
        _write_text(
            self.archive / "notes" / "has-secret.md",
            f"---\ncreated_at: 2021-03-04\n---\nKey is {fake_token}.\n",
        )
        # 18-digit numeric youdao_file_id in frontmatter must NOT trigger bank_card on clean body.
        _write_text(
            self.archive / "notes" / "numeric-id-ok.md",
            "---\ncreated_at: 2021-03-05\nyoudao_file_id: 123456789012345678\n---\nClean body text.\n",
        )

        report_file = self.tmp / "preview-report.json"
        proc = subprocess.run(
            [
                sys.executable, "-m", "lever_secondbrain.capture.cli",
                "--root", str(self.repo),
                "run", "markdown_archive",
                "--src", str(self.archive),
                "--dry-run", "--json",
                "--report-json", str(report_file),
            ],
            cwd=REPO,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        combined = proc.stdout + proc.stderr + report_file.read_text(encoding="utf-8")
        for sensitive_val in (fake_phone, fake_id, fake_card, fake_token):
            self.assertNotIn(sensitive_val, combined)

        # Verify 0o600 permissions on --report-json (POSIX only).
        if os.name != "nt":
            mode = stat.S_IMODE(report_file.stat().st_mode)
            self.assertEqual(mode, 0o600)

        rep = json.loads(proc.stdout)
        self.assertEqual(rep["parsed"], 1)
        self.assertEqual(rep["written"], 0)
        reasons = rep["batch_summary"]["skipped_by_reason"]
        self.assertEqual(reasons["pii:phone"], 1)
        self.assertEqual(reasons["pii:id_number"], 1)
        self.assertEqual(reasons["pii:bank_card"], 1)
        self.assertEqual(reasons["pii:secret"], 1)

        # Attempt to disable all PII checks via rules: `secret` MUST remain enforced!
        rules_file = _write_text(self.tmp / "weak_rules.toml", "pii_block_kinds = []\n")
        parsed2, summary2 = MA.MarkdownArchiveAdapter().parse_batch(
            self.archive, rules_path=rules_file
        )
        self.assertEqual(summary2["skipped_by_reason"].get("pii:secret"), 1)
        self.assertEqual(len(parsed2.entries), 4)

    def test_empty_body_and_date_resolution_rules(self) -> None:
        # Empty bodies.
        _write_text(self.archive / "notes" / "empty1.md", "---\ncreated_at: 2020-01-01\n---\n   \n\t\n")
        _write_text(
            self.archive / "notes" / "empty2.md",
            "---\ncreated_at: 2020-01-01\nis_empty_body: true\n---\nplaceholder\n",
        )
        # Undated note -> skipped by default, never fabricated as today.
        _write_text(self.archive / "notes" / "no-date.md", "---\ntitle: Timeless Thought\n---\nNo date anywhere.\n")

        # Title date earlier than bulk-migration created_at -> overridden to title date!
        _write_text(
            self.archive / "notes" / "2018\u5e743\u67085\u65e5 \u65e5\u8bb0.md",
            "---\ncreated_at: 2022-09-01T14:20:00\n---\nEarly diary migrated later.\n",
        )
        # date_inferred earlier than created_at -> overridden to date_inferred!
        _write_text(
            self.archive / "notes" / "inferred.md",
            "---\ntitle: Old Essay\ndate_inferred: 2019-07-04\ncreated_at: 2022-09-01T10:00:00\n---\nEssay text.\n",
        )
        # Future plan note: title_date > created_at -> MUST keep created_at!
        _write_text(
            self.archive / "notes" / "2026-12-31 Plan.md",
            "---\ncreated_at: 2022-01-15T08:00:00\n---\nFuture year plan written in 2022.\n",
        )
        # Various title date formats without created_at.
        _write_text(self.archive / "notes" / "2019.04.09 dot.md", "Dot date body.\n")
        _write_text(self.archive / "notes" / "19.05.02 short.md", "Short dot date body.\n")
        _write_text(self.archive / "notes" / "20200607 compact.md", "Compact date body.\n")
        _write_text(
            self.archive / "notes" / "slash-title.md",
            "---\ntitle: 2020/8/9 Slash Title\n---\nSlash date body.\n",
        )
        # Fallback to modified_at when no created_at/title_date.
        _write_text(
            self.archive / "notes" / "mod-only.md",
            "---\nmodified_at: 2021-11-12T16:30:00\n---\nModified fallback body.\n",
        )

        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(summary["skipped_by_reason"]["empty_body"], 2)
        self.assertEqual(summary["skipped_by_reason"]["undated"], 1)
        self.assertEqual(summary["date_overrides_count"], 2)
        self.assertEqual(len(parsed.entries), 8)

        by_origin = {e.origin.split(";")[0]: e for e in parsed.entries if e.origin}
        e_cjk = by_origin["path=2018\u5e743\u67085\u65e5 \u65e5\u8bb0.md"]
        self.assertEqual(e_cjk.timestamp.strftime("%Y-%m-%d"), "2018-03-05")
        self.assertIn("created_at=2022-09-01T14:20:00", e_cjk.origin or "")

        e_inf = by_origin["path=inferred.md"]
        self.assertEqual(e_inf.timestamp.strftime("%Y-%m-%d"), "2019-07-04")
        self.assertIn("created_at=2022-09-01T10:00:00", e_inf.origin or "")

        e_plan = by_origin["path=2026-12-31 Plan.md"]
        self.assertEqual(e_plan.timestamp.strftime("%Y-%m-%d"), "2022-01-15")
        self.assertNotIn("created_at=", e_plan.origin or "")

        self.assertEqual(by_origin["path=2019.04.09 dot.md"].timestamp.strftime("%Y-%m-%d"), "2019-04-09")
        self.assertEqual(by_origin["path=19.05.02 short.md"].timestamp.strftime("%Y-%m-%d"), "2019-05-02")
        self.assertEqual(by_origin["path=20200607 compact.md"].timestamp.strftime("%Y-%m-%d"), "2020-06-07")
        self.assertEqual(by_origin["path=slash-title.md"].timestamp.strftime("%Y-%m-%d"), "2020-08-09")
        self.assertEqual(by_origin["path=mod-only.md"].timestamp.strftime("%Y-%m-%d"), "2021-11-12")

    def test_routing_rules_default_clip_separation_and_nfd_paths(self) -> None:
        # Use NFD-decomposed filename on disk while rules use NFC.
        nfd_folder = unicodedata.normalize("NFD", "\u65e5\u8bb0")
        _write_text(
            self.archive / "notes" / nfd_folder / "2020-01-02 entry.md",
            "---\ncreated_at: 2020-01-02\n---\nPersonal journal entry.\n",
        )
        _write_text(
            self.archive / "notes" / "Quick" / "2020-01-03 flash.md",
            "---\ncreated_at: 2020-01-03\n---\nShort quick note.\n",
        )
        _write_text(
            self.archive / "notes" / "Clips" / "2020-01-04 article.md",
            "---\ncreated_at: 2020-01-04\n---\nSaved external article.\n",
        )
        _write_text(
            self.archive / "notes" / "Misc" / "2020-01-05 auto-clip.md",
            "---\ncreated_at: 2020-01-05\ncategory: clip_or_ref\n---\nClipped by category.\n",
        )
        _write_text(
            self.archive / "notes" / "Scratch" / "2020-01-06 drop.md",
            "---\ncreated_at: 2020-01-06\n---\nScratch note to drop.\n",
        )
        _write_text(
            self.archive / "notes" / "Misc" / "2020-01-07 route-skip.md",
            "---\ncreated_at: 2020-01-07\n---\nSkipped by route.\n",
        )

        # First verify default behavior without rules (clip_or_ref -> reference/import).
        parsed_def, _ = MA.MarkdownArchiveAdapter().parse_batch(self.archive)
        by_path_def = {e.origin.split(";")[0]: e for e in parsed_def.entries if e.origin}
        self.assertEqual(by_path_def["path=Misc/2020-01-05 auto-clip.md"].kind, "reference")
        self.assertEqual(by_path_def["path=Misc/2020-01-05 auto-clip.md"].role, "import")
        self.assertEqual(by_path_def["path=Quick/2020-01-03 flash.md"].kind, "writing")
        self.assertEqual(by_path_def["path=Quick/2020-01-03 flash.md"].role, "note")

        # Now apply TOML routing rules.
        nfc_folder = unicodedata.normalize("NFC", "\u65e5\u8bb0")
        rules_file = _write_text(
            self.tmp / "rules.toml",
            'source = "legacy-notes"\n'
            'skip_prefixes = ["Scratch"]\n'
            "\n"
            "[[route]]\n"
            f'match_prefix = ["{nfc_folder}"]\n'
            'stream = "writing"\n'
            'role = "note"\n'
            "\n"
            "[[route]]\n"
            'match_prefix = ["Quick"]\n'
            'stream = "note"\n'
            "\n"
            "[[route]]\n"
            'match_prefix = ["Clips"]\n'
            'stream = "reference"\n'
            "\n"
            "[[route]]\n"
            'match_glob = ["**/2020-01-07 route-skip.md"]\n'
            'action = "skip"\n',
        )

        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive, rules_path=rules_file)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(summary["skipped_by_reason"]["rule_skip"], 2)
        self.assertEqual(summary["by_stream"], {"note": 1, "reference": 2, "writing": 1})
        self.assertEqual(summary["by_role"], {"import": 2, "note": 2})

        by_path = {e.origin.split(";")[0]: e for e in parsed.entries if e.origin}
        self.assertEqual(by_path[f"path={nfc_folder}/2020-01-02 entry.md"].kind, "writing")
        self.assertEqual(by_path[f"path={nfc_folder}/2020-01-02 entry.md"].source, "legacy-notes")
        self.assertEqual(by_path["path=Quick/2020-01-03 flash.md"].kind, "note")
        self.assertEqual(by_path["path=Quick/2020-01-03 flash.md"].role, "note")
        # stream="reference" without explicit role defaults to "import".
        self.assertEqual(by_path["path=Clips/2020-01-04 article.md"].kind, "reference")
        self.assertEqual(by_path["path=Clips/2020-01-04 article.md"].role, "import")
        self.assertEqual(by_path["path=Misc/2020-01-05 auto-clip.md"].kind, "reference")
        self.assertEqual(by_path["path=Misc/2020-01-05 auto-clip.md"].role, "import")

    def test_dedupe_audio_pointer_title_and_end_to_end_idempotency(self) -> None:
        # Companion audio file.
        audio_file = self.archive / "audio" / "2020-06-01 voice-memo.mp3"
        audio_file.write_bytes(b"ID3-fake-audio")

        # Duplicate pair 1: same body, one has companion audio (later date) -> audio wins!
        _write_text(
            self.archive / "notes" / "2020-05-01 plain-copy.note.md",
            "---\ncreated_at: 2020-05-01\nyoudao_file_id: ID-DUP-1\n---\nSame exact thought   here.\n",
        )
        _write_text(
            self.archive / "notes" / "2020-06-01 voice-memo.audio.md",
            "---\ncreated_at: 2020-06-01\nyoudao_file_id: ID-AUDIO-1\n---\nSame exact thought here.\n",
        )

        # Duplicate pair 2: same body, neither has audio -> earlier date wins!
        _write_text(
            self.archive / "notes" / "2020-07-02 later-copy.md",
            "---\ncreated_at: 2020-07-02\n---\nAnother shared paragraph.\n",
        )
        _write_text(
            self.archive / "notes" / "2020-07-01 earlier-copy.md",
            "---\ncreated_at: 2020-07-01\n---\nAnother   shared   paragraph.\n",
        )

        # Note that already starts with `# <title>` and has colliding entry heading line.
        _write_text(
            self.archive / "notes" / "heading-already.note.md",
            "---\ntitle: Already Headed.note\ncreated_at: 2020-08-01\nyoudao_file_id: ID-HEAD-1\n---\n"
            "# Already Headed\n\n"
            "## [10:00] note \u00b7 id:colliding-heading\n"
            "Preserved verbatim.\n",
        )

        # Configure local media mount to verify resolve_uri() works with generated pointer.
        _write_text(
            self.repo / ".runtime" / "media_mounts.toml",
            "[mounts.legacy_audio]\n"
            'type = "local_dir"\n'
            f'root = {json.dumps(str(self.archive / "audio"))}\n',
        )

        # Run 1: actual write.
        r1 = capture_cli.run_adapter(
            "markdown_archive",
            self.archive,
            source="legacy-export",
            media_mount="legacy_audio",
            repo_root=self.repo,
        )
        self.assertTrue(r1["ok"], r1["errors"])
        self.assertFalse(r1["cursor"])
        self.assertEqual(r1["parsed"], 3)
        self.assertEqual(r1["written"], 3)
        self.assertEqual(r1["duplicates"], 0)
        self.assertEqual(r1["validated"]["failed"], 0)
        self.assertEqual(r1["validated"]["passed"], 3)
        self.assertEqual(r1["batch_summary"]["duplicates_dropped"], 2)
        self.assertEqual(r1["batch_summary"]["audio_pointers_attached"], 1)
        # batch_import must NEVER touch capture_cursor.json.
        self.assertFalse((self.repo / ".runtime" / "capture_cursor.json").exists())

        # Validate entire 01-memory directory.
        val = validate_memory_dir(self.repo / "vault" / "01-memory")
        self.assertTrue(val.ok, val.errors)
        self.assertEqual(val.entries_checked, 3)

        # Verify queried contents: audio pointer resolves, title H1 not duplicated, colliding line intact.
        entries = iter_all_entries(repo_root=self.repo)
        self.assertEqual(len(entries), 3)
        by_id = {e.entry_id: e for e in entries}

        audio_entry = by_id["legacy-export-ID-AUDIO-1"]
        self.assertIn("# 2020-06-01 voice-memo", audio_entry.content)
        self.assertIn("> Audio: `media://legacy_audio/2020-06-01 voice-memo.mp3`", audio_entry.content)
        resolved = resolve_uri("media://legacy_audio/2020-06-01 voice-memo.mp3", repo_root=self.repo)
        self.assertTrue(resolved["exists"])
        self.assertEqual(Path(resolved["resolved_path"]).resolve(), audio_file.resolve())

        head_entry = by_id["legacy-export-ID-HEAD-1"]
        self.assertEqual(head_entry.content.count("# Already Headed"), 1)
        self.assertIn("## [10:00] note \u00b7 id:colliding-heading", head_entry.content)

        # Run 2: idempotent re-run -> written=0, duplicates=3.
        r2 = capture_cli.run_adapter(
            "markdown_archive",
            self.archive,
            source="legacy-export",
            media_mount="legacy_audio",
            repo_root=self.repo,
        )
        self.assertTrue(r2["ok"], r2["errors"])
        self.assertEqual(r2["parsed"], 3)
        self.assertEqual(r2["written"], 0)
        self.assertEqual(r2["duplicates"], 3)

    def test_tick_rejects_batch_import_adapter(self) -> None:
        cfg = _write_text(
            self.repo / ".runtime" / "capture_sources.toml",
            "[[source]]\n"
            'adapter = "markdown_archive"\n'
            f'src = {json.dumps(str(self.archive))}\n'
            'sink = "local"\n',
        )
        code, rep = capture_cli.run_tick(config_path=cfg, repo_root=self.repo)
        self.assertEqual(code, 1)
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["sources"][0]["status"], "invalid_config")
        self.assertEqual(rep["sources"][0]["source_kind"], "batch_import")
        self.assertTrue(any("batch_import" in err for err in rep["errors"]))

    def test_plain_dir_dry_run_origin_sanitization_and_audio_traversal_guard(self) -> None:
        plain_dir = self.tmp / "plain_markdown"
        (plain_dir / "audio").mkdir(parents=True)
        (plain_dir / "audio" / "explicit.m4a").write_bytes(b"fake-m4a")
        (self.tmp / "outside.mp3").write_bytes(b"outside-audio")

        _write_text(plain_dir / ".secondbrainignore", "ignored.md\n")
        ignored = plain_dir / "ignored.md"
        ignored.write_bytes(b"\xff\xfe")
        os.chmod(ignored, 0o000)

        _write_text(
            plain_dir / "note-ok.md",
            "---\n"
            'title: "Plain Note"\n'
            'created_at: "2020-04-05T11:22:33+08:00"\n'
            'raw_source: "legacy | app --> v1"\n'
            'audio_file: "explicit.m4a"\n'
            "---\n"
            "Plain directory body.\n",
        )
        _write_text(
            plain_dir / "audio-traversal.md",
            "---\n"
            'title: "Traversal Attempt"\n'
            'created_at: "2020-04-06"\n'
            'audio_file: "../../outside.mp3"\n'
            "---\n"
            "Traversal audio must not attach.\n",
        )

        # Dry run must leave vault/01-memory untouched.
        dry = capture_cli.run_adapter(
            "markdown_archive",
            plain_dir,
            media_mount="plain_audio",
            dry_run=True,
            repo_root=self.repo,
        )
        self.assertTrue(dry["ok"], dry["errors"])
        self.assertEqual(dry["parsed"], 2)
        self.assertEqual(dry["written"], 0)
        self.assertEqual(dry["batch_summary"]["audio_pointers_attached"], 1)
        self.assertEqual(list((self.repo / "vault" / "01-memory").rglob("*.md")), [])

        # Real run writes valid entries with sanitized origin.
        live = capture_cli.run_adapter(
            "markdown_archive",
            plain_dir,
            media_mount="plain_audio",
            repo_root=self.repo,
        )
        self.assertTrue(live["ok"], live["errors"])
        self.assertEqual(live["written"], 2)
        self.assertEqual(live["validated"]["failed"], 0)
        entries = iter_all_entries(repo_root=self.repo)
        self.assertEqual(len(entries), 2)
        self.assertTrue(any("media://plain_audio/explicit.m4a" in e.content for e in entries))
        self.assertFalse(any("outside.mp3" in e.content for e in entries))

    def test_subfolder_import_enforces_parent_ignore_and_manifest(self) -> None:
        _write_text(self.archive / ".secondbrainignore", "/notes/Journal/secret-sub.md\n")
        _write_text(
            self.archive / "metadata" / "sensitive-skip-manifest.json",
            json.dumps({"entries": [{"relative_path": "notes/Journal/manifest-sub.md"}]}),
        )
        sec_ign = self.archive / "notes" / "Journal" / "secret-sub.md"
        sec_ign.parent.mkdir(parents=True, exist_ok=True)
        sec_ign.write_bytes(b"\xff\xfe\x00")
        os.chmod(sec_ign, 0o000)

        sec_man = self.archive / "notes" / "Journal" / "manifest-sub.md"
        sec_man.write_bytes(b"\xff\xfe\x00")
        os.chmod(sec_man, 0o000)

        _write_text(
            self.archive / "notes" / "Journal" / "ok-sub.md",
            "---\ntitle: Subfolder Safe Note\ncreated_at: 2023-05-01\n---\nSubfolder prose.\n",
        )
        # Pass the subfolder directly (NOT archive root).
        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive / "notes" / "Journal")
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        self.assertEqual(summary["skipped_by_reason"].get("secondbrainignore"), 1)
        self.assertEqual(summary["skipped_by_reason"].get("sensitive_manifest"), 1)
        self.assertEqual(summary["archive_root"], str(self.archive.resolve()))

    def test_relative_single_file_enforces_preopen_gates_and_symlink_escape(self) -> None:
        _write_text(self.archive / ".secondbrainignore", "/notes/rel-secret.md\n")
        rel_sec = self.archive / "notes" / "rel-secret.md"
        rel_sec.parent.mkdir(parents=True, exist_ok=True)
        rel_sec.write_bytes(b"\xff\xfe\x00")
        os.chmod(rel_sec, 0o000)

        outside = _write_text(self.tmp / "outside-single.md", "---\ncreated_at: 2024-01-01\n---\nOutside.\n")
        esc_link = self.archive / "notes" / "escape-single.md"
        os.symlink(outside, esc_link)

        old_cwd = os.getcwd()
        try:
            os.chdir(self.archive)
            parsed1, sum1 = MA.MarkdownArchiveAdapter().parse_batch(Path("notes/rel-secret.md"))
            self.assertEqual(len(parsed1.entries), 0)
            self.assertEqual(sum1["skipped_by_reason"].get("secondbrainignore"), 1)

            parsed2, sum2 = MA.MarkdownArchiveAdapter().parse_batch(Path("notes/escape-single.md"))
            self.assertEqual(len(parsed2.entries), 0)
            self.assertEqual(sum2["skipped_by_reason"].get("symlink_escape"), 1)
        finally:
            os.chdir(old_cwd)

    def test_version_number_title_and_route_default_role_inheritance(self) -> None:
        _write_text(
            self.archive / "notes" / "release-note.md",
            "---\ntitle: Release 10.11.12 Notes\ncreated_at: 2024-08-15\n---\nVersion notes.\n",
        )
        rules_file = _write_text(
            self.tmp / "inherit_role.toml",
            'default_stream = "writing"\n'
            'default_role = "record"\n'
            "[[route]]\n"
            'match_prefix = ["release"]\n'
            'stream = "writing"\n',
        )
        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive, rules_path=rules_file)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 1)
        # Version number 10.11.12 in mid-title must NOT override created_at 2024-08-15!
        self.assertEqual(parsed.entries[0].timestamp.date(), dt.date(2024, 8, 15))
        self.assertEqual(summary["date_overrides_count"], 0)
        # Route omitting `role` on `default_stream` inherits `default_role`.
        self.assertEqual(parsed.entries[0].role, "record")

    def test_example_rules_template_preserves_default_pii_gate(self) -> None:
        tpl_path = REPO / "templates" / "runtime" / "markdown_archive_rules.example.toml"
        rules = MA.load_rules(tpl_path)
        self.assertEqual(rules.pii_block_kinds, frozenset(MA.DEFAULT_PII_BLOCK_KINDS))

    def test_in_archive_symlink_to_protected_dir_blocked_before_open(self) -> None:
        prot_target = self.archive / "notes" / "\u6211\u7684\u8bb0\u5f55" / "private-entry.md"
        prot_target.parent.mkdir(parents=True, exist_ok=True)
        prot_target.write_bytes(b"\xff\xfe\x00")
        os.chmod(prot_target, 0o000)

        alias = self.archive / "notes" / "innocent-link.md"
        os.symlink(prot_target, alias)

        parsed, summary = MA.MarkdownArchiveAdapter().parse_batch(self.archive)
        self.assertEqual(parsed.errors, [])
        self.assertEqual(len(parsed.entries), 0)
        # Both the protected file itself and the in-archive symlink pointing to it are blocked pre-open.
        self.assertEqual(summary["skipped_by_reason"].get("protected_path"), 2)

    def test_entry_id_collision_disambiguated_and_fallback_id_stable_across_mount_changes(self) -> None:
        # Two distinct notes sharing the same frontmatter `id: 1` must NOT silently drop one.
        _write_text(
            self.archive / "notes" / "FolderA" / "note-one.md",
            "---\nid: 1\ntitle: First Distinct Note\ncreated_at: 2024-03-01\n---\nUnique body A.\n",
        )
        _write_text(
            self.archive / "notes" / "FolderB" / "note-two.md",
            "---\nid: 1\ntitle: Second Distinct Note\ncreated_at: 2024-03-01\n---\nUnique body B.\n",
        )
        # A note with no frontmatter ID and a companion audio file must keep the same entry_id
        # even if re-run with a different --media-mount or --prefer-title-date setting.
        (self.archive / "audio").mkdir(parents=True, exist_ok=True)
        (self.archive / "audio" / "voice-memo.mp3").write_bytes(b"fake-mp3")
        _write_text(
            self.archive / "notes" / "voice-memo.audio.md",
            "---\ntitle: 2022.05.01 Voice Memo\ncreated_at: 2024-03-02\n---\nSpoken reflection.\n",
        )

        p1, _ = MA.MarkdownArchiveAdapter().parse_batch(self.archive, media_mount="mount_a")
        self.assertEqual(len(p1.entries), 3)
        ids_1 = [e.entry_id for e in p1.entries]
        self.assertEqual(len(set(ids_1)), 3)

        # Writing to vault must persist all 3 entries (zero silent drop on colliding id: 1).
        rep1 = capture_cli.run_adapter("markdown_archive", self.archive, media_mount="mount_a", repo_root=self.repo)
        self.assertTrue(rep1["ok"], rep1["errors"])
        self.assertEqual(rep1["written"], 3)

        # Re-parsing with a different media_mount yields identical fallback entry_id for voice-memo.
        p2, _ = MA.MarkdownArchiveAdapter().parse_batch(self.archive, media_mount="mount_b")
        memo_id_1 = next(e.entry_id for e in p1.entries if "Spoken reflection." in e.content)
        memo_id_2 = next(e.entry_id for e in p2.entries if "Spoken reflection." in e.content)
        self.assertEqual(memo_id_1, memo_id_2)


if __name__ == "__main__":
    unittest.main()
