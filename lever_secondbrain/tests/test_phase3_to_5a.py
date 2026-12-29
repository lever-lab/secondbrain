"""Regression tests for Phase 3A, 3B, 4A, and 5A capabilities (stdlib only)."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from lever_secondbrain.capture import cli as capture_cli  # noqa: E402
from lever_secondbrain.capture.discover import discover_sources  # noqa: E402
from lever_secondbrain.capture.validator import validate_memory_dir  # noqa: E402
from lever_secondbrain.capture.writer import CaptureEntry, append_entries, append_entry  # noqa: E402
from lever_secondbrain.media.mounts import MediaError, check_mounts, resolve_uri  # noqa: E402
from lever_secondbrain.query import reader  # noqa: E402
from lever_secondbrain.runtime import health as HLT  # noqa: E402
from lever_secondbrain.safeguards import promotion as PROMO  # noqa: E402
from lever_secondbrain.safeguards import store as SG  # noqa: E402
from lever_secondbrain.state import fts as F  # noqa: E402
from lever_secondbrain.state import prefs as P  # noqa: E402
from lever_secondbrain.state import unified_query as UQ  # noqa: E402


def run_cli(args: list[str], cwd: Path = REPO) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def make_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "00-principles" / "sub-principles").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "safeguards").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class Phase3AStorageAndProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_heading_injection_and_fenced_code_roundtrip_losslessly(self) -> None:
        tricky_body = (
            "Here is a bare injected heading line:\n"
            "## [09:00] user · id:fake-collision-1\n"
            "A pre-escaped heading line:\n"
            "\\## [09:00] user · id:fake-collision-2\n"
            "And an unclosed fenced block:\n"
            "```markdown\n"
            "## [09:00] assistant · id:fake-collision-1\n"
            "Tail text preserved."
        )
        res = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 0, 15),
                source="agy",
                role="user",
                content=tricky_body,
                entry_id="real-entry-1",
                session="sess-escape",
            ),
            repo_root=self.root,
        )
        res2 = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 1, 0),
                source="agy",
                role="assistant",
                content="Next entry after unclosed fence is still parsed cleanly.",
                entry_id="real-entry-2",
                session="sess-escape",
            ),
            repo_root=self.root,
        )
        self.assertEqual(res.status, "written")
        self.assertEqual(res2.status, "written")
        vrep = validate_memory_dir(self.root / "vault" / "01-memory")
        self.assertTrue(vrep.ok, vrep.errors)
        self.assertEqual(vrep.entries_checked, 2)

        fetched = reader.get_by_coordinate(res.coordinate, repo_root=self.root)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.content, tricky_body)
        self.assertEqual(fetched.session, "sess-escape")
        self.assertIn("2026-12-27T09:00:15", fetched.ts or "")
        fetched2 = reader.get_by_coordinate(res2.coordinate, repo_root=self.root)
        self.assertIsNotNone(fetched2)
        self.assertEqual(fetched2.content, "Next entry after unclosed fence is still parsed cleanly.")

    def test_second_precision_ts_orders_within_same_minute_and_batch_dedups(self) -> None:
        entries = [
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 5, 30),
                source="codex",
                role="assistant",
                content="second message at :30",
                entry_id="e-30",
                session="s1",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 5, 5),
                source="agy",
                role="user",
                content="first message at :05",
                entry_id="e-05",
                session="s1",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 10, 5, 5),
                source="agy",
                role="user",
                content="first message at :05",
                entry_id="e-05",
                session="s1",
            ),
        ]
        results = append_entries(entries, repo_root=self.root)
        self.assertEqual([r.status for r in results], ["written", "written", "duplicate"])
        ordered = reader.list_by_date("2026-12-27", repo_root=self.root)
        self.assertEqual([h.entry_id for h in ordered], ["e-05", "e-30"])

    def test_byte_offset_cursor_handles_partial_line_and_truncation_fallback(self) -> None:
        src_dir = self.base / "codex_src"
        src_dir.mkdir()
        rollout = src_dir / "rollout-2026-12-27-11111111-2222-3333-4444-555555555555.jsonl"
        line1 = json.dumps({"timestamp": "2026-12-27T08:00:00Z", "type": "session_meta",
                            "payload": {"id": "sess-offset"}}) + "\n"
        line2 = json.dumps({"timestamp": "2026-12-27T08:00:10Z", "type": "response_item",
                            "payload": {"type": "message", "id": "m1", "role": "user",
                                        "content": [{"type": "text", "text": "hello one"}]}}) + "\n"
        rollout.write_text(line1 + line2, encoding="utf-8")

        rep1 = capture_cli.run_adapter("codex", src_dir, repo_root=self.root, use_cursor=True)
        self.assertEqual(rep1["written"], 1)

        # Append a half-written line (no newline, incomplete JSON): must hold offset, zero errors.
        line3_full = json.dumps({"timestamp": "2026-12-27T08:01:00Z", "type": "response_item",
                                 "payload": {"type": "message", "id": "m2", "role": "assistant",
                                             "content": [{"type": "text", "text": "hello two"}]}}) + "\n"
        with rollout.open("ab") as fh:
            fh.write(line3_full[:25].encode("utf-8"))
        rep2 = capture_cli.run_adapter("codex", src_dir, repo_root=self.root, use_cursor=True)
        self.assertEqual(rep2["errors"], [])
        self.assertEqual(rep2["written"], 0)

        # Finish writing the trailing line: next tick picks it up cleanly.
        with rollout.open("ab") as fh:
            fh.write(line3_full[25:].encode("utf-8"))
        rep3 = capture_cli.run_adapter("codex", src_dir, repo_root=self.root, use_cursor=True)
        self.assertEqual(rep3["errors"], [])
        self.assertEqual(rep3["written"], 1)
        self.assertEqual(rep3["parsed"], 1)

        # Rewrite/truncate the file completely: head hash/size mismatch falls back to offset 0.
        line_new = json.dumps({"timestamp": "2026-12-27T08:05:00Z", "type": "response_item",
                               "payload": {"type": "message", "id": "m3", "role": "user",
                                           "content": [{"type": "text", "text": "after rotation"}]}}) + "\n"
        rollout.write_text(
            json.dumps({"timestamp": "2026-12-27T08:04:00Z", "type": "session_meta",
                        "payload": {"id": "sess-rotated"}}) + "\n" + line_new,
            encoding="utf-8",
        )
        rep4 = capture_cli.run_adapter("codex", src_dir, repo_root=self.root, use_cursor=True)
        self.assertEqual(rep4["errors"], [])
        self.assertEqual(rep4["written"], 1)

    def test_per_source_silent_drop_probe_in_health_and_daily_review(self) -> None:
        src_dir = self.base / "codex_moving"
        src_dir.mkdir()
        f1 = src_dir / "rollout-2026-12-27-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
        f1.write_text(json.dumps({"type": "unknown_v99", "foo": "bar"}) + "\n", encoding="utf-8")

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(src_dir))}\nsource = "codex"\n\n'
            f'[[source]]\nadapter = "agy"\nsrc = {json.dumps(str(self.base / "missing_agy"))}\nsource = "agy"\n',
            encoding="utf-8",
        )

        # Tick 1: missing_agy alerts immediately; codex has 1 consecutive zero-parse tick.
        code1, rep1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code1, 0)
        codes1 = {a["code"] for a in rep1["probe_alerts"]}
        self.assertIn("missing_source", codes1)
        self.assertNotIn("files_moving_zero_parsed", codes1)

        # Modify f1 again with unrecognized v99 format -> tick 2 triggers files_moving_zero_parsed.
        with f1.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "unknown_v99", "foo": "baz"}) + "\n")
        code2, rep2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code2, 0)
        codes2 = {a["code"] for a in rep2["probe_alerts"]}
        self.assertIn("files_moving_zero_parsed", codes2)

        # Both health.py and safeguards.daily_review surface the capture alerts.
        hrep = HLT.collect_health(repo_root=self.root)
        self.assertEqual(hrep["status"], "degraded")
        self.assertGreaterEqual(len(hrep["capture"]["source_alerts"]), 2)

        SG.init(repo_root=self.root, lang="en")
        drev = SG.daily_review(peek=True, repo_root=self.root, lang="en")
        self.assertFalse(drev["quiet"])
        self.assertGreaterEqual(len(drev["capture_alerts"]), 2)


class Phase3BRetrievalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)
        entries = [
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 23, 50, 0),
                source="agy",
                role="user",
                content="我们先定一下加密的冷备份方案和 NAS 还原演练。",
                entry_id="u-backup",
                session="sess-night",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 23, 52, 0),
                source="agy",
                role="assistant",
                content="好的，已经记录加密的冷备份方案。" + (" 这是较长的辅助说明文本。" * 25),
                entry_id="a-backup",
                session="sess-night",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 0, 10, 0),
                source="agy",
                role="user",
                content="就按这个办，另外明天检查团队的值班排表。",
                entry_id="u-schedule",
                session="sess-night",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 0, 12, 0),
                source="agy",
                role="user",
                content="另一个并发窗口在聊咖啡豆烘焙。",
                entry_id="u-coffee",
                session="sess-other",
            ),
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 0, 15, 0),
                source="codex",
                role="record",
                content="record log about 加密的冷备份方案",
                entry_id="r-backup",
                session="sess-codex",
            ),
        ]
        append_entries(entries, repo_root=self.root)
        F.index_memory(repo_root=self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fts5_two_stage_2gram_role_weighting_and_context(self) -> None:
        # "加密冷备" does not appear verbatim, but "加密的冷备份" matches via 2-gram fallback.
        res = F.search("加密冷备", limit=5, context=1, repo_root=self.root)
        self.assertGreaterEqual(res["count"], 1)
        self.assertEqual(res["match_stage"], "relaxed_2gram")
        top = res["hits"][0]
        self.assertEqual(top["entry_id"], "u-backup")
        self.assertEqual(top["session"], "sess-night")
        self.assertIn("context", top)
        self.assertEqual(len(top["context"]["after"]), 1)
        self.assertEqual(top["context"]["after"][0]["role"], "assistant")

        # Verify 3+ char phrase matching via overlapping 2-grams ("冷备方案" -> "冷备份方案").
        res2 = F.search("冷备方案", limit=5, repo_root=self.root)
        self.assertGreaterEqual(res2["count"], 1)
        self.assertEqual(res2["hits"][0]["role"], "user")

    def test_unified_query_filter_passthrough_skips_hindsight_and_returns_session(self) -> None:
        rep = UQ.query(
            "加密冷备",
            mode="auto",
            source="agy",
            role="user",
            session="sess-night",
            context=1,
            repo_root=self.root,
        )
        self.assertEqual(rep["engine_used"], "fts")
        self.assertEqual(rep["routing_reason"], "filtered_query")
        self.assertFalse(rep["fallback_used"])
        self.assertEqual(rep["count"], 1)
        hit = rep["results"][0]
        self.assertEqual(hit["session"], "sess-night")
        self.assertEqual(hit["role"], "user")
        self.assertIsNotNone(hit["context"])

    def test_range_cross_midnight_group_by_session_and_sessions_preview(self) -> None:
        proc = run_cli([
            "lever_secondbrain.query.cli", "--root", str(self.root), "range",
            "--from", "2026-12-26 23:45", "--to", "2026-12-27 00:13",
            "--source", "agy", "--role", "user,assistant", "--group-by-session",
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        groups = json.loads(proc.stdout)
        self.assertEqual([g["session"] for g in groups], ["sess-night", "sess-other"])
        self.assertEqual(groups[0]["count"], 3)
        self.assertEqual(groups[1]["count"], 1)

        proc_s = run_cli([
            "lever_secondbrain.query.cli", "--root", str(self.root), "sessions",
            "--date", "2026-12-27", "--source", "agy",
        ])
        self.assertEqual(proc_s.returncode, 0, proc_s.stderr)
        sessions = json.loads(proc_s.stdout)
        by_sid = {s["session"]: s for s in sessions}
        self.assertIn("值班排表", by_sid["sess-night"]["first_preview"])
        self.assertIn("咖啡豆", by_sid["sess-other"]["first_preview"])

    def test_fts5_auto_upgrades_legacy_v1_schema(self) -> None:
        db = F.db_path(self.root)
        db.unlink()
        conn = sqlite3.connect(str(db))
        conn.executescript("""
            CREATE VIRTUAL TABLE entries USING fts5(
                coordinate UNINDEXED, path, date, time, role, source, stream, entry_id, content, search_text
            );
            CREATE TABLE files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, entries INTEGER, indexed_at TEXT);
        """)
        conn.commit()
        conn.close()
        rep = F.index_memory(repo_root=self.root)
        self.assertGreaterEqual(rep["entries_indexed"], 5)
        st = F.status(repo_root=self.root)
        self.assertEqual(st["schema_version"], "2")


class Phase4AMediaAndDiscoverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_media_resolve_and_traversal_block(self) -> None:
        media_root = self.base / "media_vault"
        sample = media_root / "2026" / "12" / "note.png"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(b"PNGDATA")

        outside = self.base / "secret.txt"
        outside.write_text("top secret", encoding="utf-8")
        escape_link = media_root / "escape.txt"
        escape_link.symlink_to(outside)

        cfg = self.root / ".runtime" / "media_mounts.toml"
        cfg.write_text(
            f'[mounts.local]\ntype = "local_dir"\nroot = {json.dumps(str(media_root))}\n\n'
            f'[mounts.immich]\ntype = "url_template"\ntemplate = "http://nas.local:2283/photos/{{path}}"\n',
            encoding="utf-8",
        )

        ok = resolve_uri("media://local/2026/12/note.png", repo_root=self.root)
        self.assertTrue(ok["exists"])
        self.assertEqual(ok["size_bytes"], 7)

        url_res = resolve_uri("media://immich/album/img 1.jpg", repo_root=self.root)
        self.assertEqual(url_res["resolved_url"], "http://nas.local:2283/photos/album/img%201.jpg")

        with self.assertRaises(MediaError):
            resolve_uri("media://local/../secret.txt", repo_root=self.root)
        with self.assertRaises(MediaError):
            resolve_uri("media://local/escape.txt", repo_root=self.root)

        chk = check_mounts(repo_root=self.root)
        self.assertTrue(chk["ok"])

    def test_capture_discover_and_no_overwrite_without_force(self) -> None:
        scan = self.base / "external_scan"
        codex_dir = scan / "codex" / "sessions"
        codex_dir.mkdir(parents=True)
        (codex_dir / "rollout-2026-12-27-11111111-1111-1111-1111-111111111111.jsonl").write_text(
            json.dumps({"timestamp": "2026-12-27T08:00:00Z", "type": "session_meta",
                        "payload": {"id": "disc-1"}}) + "\n"
            + json.dumps({"timestamp": "2026-12-27T08:00:05Z", "type": "response_item",
                          "payload": {"type": "message", "id": "m1", "role": "user",
                                      "content": [{"type": "text", "text": "hello discover"}]}}) + "\n",
            encoding="utf-8",
        )
        fake_home = self.base / "empty_home"
        fake_home.mkdir()

        rep = discover_sources(
            repo_root=self.root, home=fake_home, scan_root=scan, write_config=True
        )
        self.assertEqual(rep["discovered_count"], 1)
        self.assertTrue(rep["config_written"])
        self.assertEqual(rep["discovered"][0]["adapter"], "codex")

        # Second call without --force must NOT overwrite existing config.
        rep2 = discover_sources(
            repo_root=self.root, home=fake_home, scan_root=scan, write_config=True, force=False
        )
        self.assertFalse(rep2["config_written"])
        self.assertEqual(rep2["write_skipped_reason"], "config_exists_use_force")


class Phase5APrefsBriefAndPromotionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = make_repo(self.base)
        self.principles_file = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        self.principles_file.write_text(
            "# Principles\nAlways keep encryption keys isolated from plain cloud sync.\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pref_updates_live_brief_and_promotion_scanner_is_idempotent_and_readonly_on_principles(self) -> None:
        before_principles = self.principles_file.read_bytes()

        P.set_pref(
            "collaboration.closing_summary",
            "Output a closing summary at the end of deep discussions",
            source="agy",
            repo_root=self.root,
        )
        P.set_pref(
            "security.already_covered",
            "Always keep encryption keys isolated from plain cloud sync",
            source="agy",
            repo_root=self.root,
        )

        brief = P.brief_path(self.root)
        self.assertTrue(brief.is_file())
        brief_text = brief.read_text(encoding="utf-8")
        self.assertIn("collaboration.closing_summary", brief_text)
        self.assertNotIn("Change Log", brief_text)

        # Dry run reports 1 new candidate and skips the one already covered in 00-principles/.
        dry = PROMO.scan_promotions(dry_run=True, repo_root=self.root, lang="en")
        self.assertEqual(dry["candidates_found"], 1)
        self.assertEqual(dry["appended"], 0)
        self.assertEqual(dry["candidates"][0]["key"], "collaboration.closing_summary")
        self.assertEqual(len(dry["skipped_duplicates"]), 1)
        self.assertEqual(dry["skipped_duplicates"][0]["reason"], "covered_in_principles")

        # Real run appends once; second run is idempotent.
        run1 = PROMO.scan_promotions(dry_run=False, repo_root=self.root, lang="en")
        self.assertEqual(run1["appended"], 1)
        run2 = PROMO.scan_promotions(dry_run=False, repo_root=self.root, lang="en")
        self.assertEqual(run2["candidates_found"], 0)
        self.assertEqual(run2["appended"], 0)

        # Hard floor: 00-principles/ was never touched.
        self.assertEqual(self.principles_file.read_bytes(), before_principles)


if __name__ == "__main__":
    unittest.main()
