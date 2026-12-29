#!/usr/bin/env python3
"""Wave 2 unit tests: unified 01-memory streams, purified templates, and source_kind/tick protocol.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture.adapters.base import DEFAULT_SOURCE_KIND, SOURCE_KINDS, normalize_source_kind
from lever_secondbrain.capture.validator import validate_memory_dir
from lever_secondbrain.capture.writer import (
    CaptureEntry,
    append_entry,
    load_builtin_streams,
    load_paths_config,
    load_stream_configs,
    load_stream_registry,
    resolve_stream_default_role,
)
from lever_secondbrain.knowledge import store as knowledge_store
from lever_secondbrain.query import reader as query_reader
from lever_secondbrain.runtime import contracts as C
from lever_secondbrain.runtime import health as H
from lever_secondbrain.runtime import paths as P
from lever_secondbrain.tests import check_boundaries as CB

REPO = Path(__file__).resolve().parents[2]


def _make_temp_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class PathsAndStreamsConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_temp_repo(self.base)
        self.memory = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_paths_toml_and_zh_template_consolidate_to_four_core_streams(self) -> None:
        en_cfg = load_paths_config(self.root)
        self.assertNotIn("substores", en_cfg)
        self.assertEqual(en_cfg["streams"], {
            "dialogue": "dialogue",
            "note": "notes",
            "writing": "writings",
            "reference": "references",
        })
        self.assertEqual(tuple(en_cfg["streams"].keys()), C.CORE_MEMORY_STREAMS)

        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", self.root / ".runtime" / "paths.local.toml")
        zh_cfg = load_paths_config(self.root)
        self.assertNotIn("substores", zh_cfg)
        self.assertEqual(zh_cfg["streams"], {
            "dialogue": "对话",
            "note": "随手记",
            "writing": "文章与日记",
            "reference": "资料与索引",
        })
        subs = P.substore_dirs(self.root)
        zh_mem = self.root / "vault" / "01-记忆层"
        self.assertEqual(subs["dialogue"], zh_mem / "对话")
        self.assertEqual(subs["diaries_articles"], zh_mem / "文章与日记")
        self.assertEqual(subs["books_large_files"], zh_mem / "资料与索引")

    def test_streams_toml_supports_shorthand_and_table_with_default_role(self) -> None:
        (self.memory / "streams.toml").write_text(
            '[streams]\n'
            'schedule = "schedule"\n\n'
            '[streams.health]\n'
            'dir = "health-daily"\n'
            'default_role = "record"\n\n'
            '[streams.finance]\n'
            'dir = "finance-snapshots"\n'
            'default_role = "record"\n',
            encoding="utf-8",
        )
        configs = load_stream_configs(self.memory, self.root)
        self.assertEqual(configs["schedule"]["dir"], "schedule")
        self.assertIsNone(configs["schedule"]["default_role"])
        self.assertEqual(configs["health"], {"dir": "health-daily", "default_role": "record"})
        self.assertEqual(configs["finance"], {"dir": "finance-snapshots", "default_role": "record"})

        reg = load_stream_registry(self.memory, self.root)
        self.assertEqual(reg["health"], "health-daily")
        self.assertEqual(reg["schedule"], "schedule")
        self.assertEqual(resolve_stream_default_role("health", self.memory, self.root), "record")
        self.assertEqual(resolve_stream_default_role("health-daily", self.memory, self.root), "record")

        # Entry omitting role inherits default_role from streams.toml
        when = dt.datetime(2026, 12, 26, 8, 0)
        res = append_entry(
            CaptureEntry(
                timestamp=when,
                source="watch-summary",
                role=None,
                kind="health",
                content="Sleep 7.5h resting HR 58",
                entry_id="health-default-role-1",
            ),
            repo_root=self.root,
        )
        self.assertEqual(res.status, "written")
        self.assertEqual(res.path.parent, self.memory / "health-daily")
        self.assertTrue(validate_memory_dir(self.memory).ok)
        hit = query_reader.get_by_coordinate(res.coordinate, repo_root=self.root)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual(hit.role, "record")

        # stream_dirs includes both built-in and DIY streams
        sdirs = P.stream_dirs(self.root)
        self.assertEqual(sdirs["health"], self.memory / "health-daily")
        self.assertEqual(sdirs["writing"], self.memory / "writings")

    def test_streams_toml_ignores_invalid_default_role_without_crashing_dialogue_capture(self) -> None:
        (self.memory / "streams.toml").write_text(
            '[streams.bad]\ndir = "bad"\ndefault_role = "bogus"\n',
            encoding="utf-8",
        )
        configs = load_stream_configs(self.memory, self.root)
        self.assertEqual(configs["bad"], {"dir": "bad", "default_role": None})

        # Core dialogue capture must NOT crash because of an invalid DIY default_role override.
        res = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 26, 9, 0),
                source="agent-x",
                role="user",
                kind="dialogue",
                content="core dialogue still works",
                entry_id="dlg-still-works-1",
            ),
            repo_root=self.root,
        )
        self.assertEqual(res.status, "written")

        # Writing to the bad DIY stream without an explicit role still fails role validation.
        with self.assertRaises(ValueError):
            append_entry(
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 26, 9, 5),
                    source="diy-src",
                    role=None,
                    kind="bad",
                    content="missing role on bad diy stream",
                ),
                repo_root=self.root,
            )

    def test_missing_role_without_stream_default_still_fails(self) -> None:
        with self.assertRaises(ValueError):
            append_entry(
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 26, 9, 0),
                    source="agent-x",
                    role=None,
                    kind="dialogue",
                    content="no role on dialogue",
                ),
                repo_root=self.root,
            )


class TemplatePurificationAndBoundaryTests(unittest.TestCase):
    def test_live_template_vault_structure_and_purity(self) -> None:
        tpl = REPO / "templates" / "vault"
        self.assertEqual(CB.check_template_vault(REPO), [])

        # 00-principles skeleton
        p_dir = tpl / "00-principles"
        self.assertTrue((p_dir / "00-personal-principles.md").is_file())
        self.assertTrue((p_dir / "00-agent-rules.md").is_file())
        self.assertTrue((p_dir / "sub-principles" / "INDEX.md").is_file())

        # 01-memory strictly 4 core folders
        mem_dirs = sorted(p.name for p in (tpl / "01-memory").iterdir() if p.is_dir())
        self.assertEqual(mem_dirs, ["dialogue", "notes", "references", "writings"])

        # 02-spaces strictly 3 core engine folders (no knowledge/ or leverage/)
        space_dirs = sorted(p.name for p in (tpl / "02-spaces").iterdir() if p.is_dir())
        self.assertEqual(space_dirs, ["cognition", "safeguards", "state"])
        self.assertFalse((tpl / "02-spaces" / "knowledge").exists())
        self.assertFalse((tpl / "02-spaces" / "leverage").exists())

    def test_boundary_checker_catches_cjk_and_profession_paths_in_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            tpl = fake_root / "templates" / "vault"
            (tpl / "00-principles").mkdir(parents=True)
            (tpl / "00-principles" / "00-personal-principles.md").write_text(
                "# 个人原则\n", encoding="utf-8"
            )
            (tpl / "00-principles" / "fullwidth.md").write_text(
                "Note\uff1a fullwidth colon\n", encoding="utf-8"
            )
            (tpl / "00-principles" / "cjk-punct.md").write_text(
                "Quote\u3002\n", encoding="utf-8"
            )
            (tpl / "00-principles" / "ext-a.md").write_text(
                "Char \u3400\n", encoding="utf-8"
            )
            (fake_root / ".runtime").mkdir(parents=True, exist_ok=True)
            (fake_root / ".runtime" / "personal-markers.txt").write_text(
                "private-ops-domain\n", encoding="utf-8"
            )
            (tpl / "02-spaces" / "knowledge" / "private-ops-domain").mkdir(parents=True)
            (tpl / "02-spaces" / "knowledge" / "private-ops-domain" / ".gitkeep").write_text(
                "", encoding="utf-8"
            )
            errs = CB.check_template_vault(fake_root)
            self.assertTrue(any("00-personal-principles.md" in e and "CJK" in e for e in errs), errs)
            self.assertTrue(any("fullwidth.md" in e and "CJK" in e for e in errs), errs)
            self.assertTrue(any("cjk-punct.md" in e and "CJK" in e for e in errs), errs)
            self.assertTrue(any("ext-a.md" in e and "CJK" in e for e in errs), errs)
            self.assertTrue(any("private-ops-domain" in e for e in errs), errs)

    def test_knowledge_init_layout_still_works_without_template_knowledge_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_temp_repo(Path(tmp))
            res = knowledge_store.init_layout(root, lang="en", category_names=["systems"])
            self.assertTrue(Path(res["domain_knowledge_dir"]).is_dir())
            self.assertTrue((Path(res["domain_knowledge_dir"]) / "systems").is_dir())


class CaptureSourceKindAndThrottleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = _make_temp_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_generic_src(self, filename: str, rows: list[dict]) -> Path:
        src_dir = self.base / "generic_src"
        src_dir.mkdir(parents=True, exist_ok=True)
        path = src_dir / filename
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf-8",
        )
        return src_dir

    def test_registry_exposes_source_kind_and_matches_contracts(self) -> None:
        self.assertEqual(SOURCE_KINDS, C.CAPTURE_SOURCE_KINDS)
        self.assertEqual(DEFAULT_SOURCE_KIND, "stream")
        for kind in SOURCE_KINDS:
            self.assertEqual(normalize_source_kind(kind), kind)
        self.assertEqual(normalize_source_kind(None), "stream")
        with self.assertRaises(ValueError):
            normalize_source_kind("unknown_kind")

        adapters = capture_registry.list_adapters()
        self.assertTrue(adapters)
        by_name = {item["name"]: item for item in adapters}
        self.assertIn("apple_notes", by_name)
        expected_kinds = {
            "apple_notes": "snapshot_diff",
            "markdown_archive": "batch_import",
        }
        for item in adapters:
            self.assertIn("source_kind", item)
            expected_kind = expected_kinds.get(item["name"], "stream")
            self.assertEqual(item["source_kind"], expected_kind)
            inst = capture_registry.get_adapter(item["name"])
            self.assertEqual(getattr(inst, "source_kind", None), expected_kind)

        # Verify CLI `list --json` also exposes source_kind
        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.capture.cli", "list", "--json"],
            cwd=REPO,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_items = json.loads(proc.stdout)
        self.assertTrue(all(x.get("source_kind") in SOURCE_KINDS for x in cli_items))
        cli_by_name = {x["name"]: x for x in cli_items}
        self.assertEqual(cli_by_name["apple_notes"]["source_kind"], "snapshot_diff")
        self.assertEqual(cli_by_name["codex"]["source_kind"], "stream")

    def test_tick_interval_throttling_and_zero_false_alerts(self) -> None:
        src_dir = self._write_generic_src(
            "notes.jsonl",
            [
                {
                    "id": "n-1",
                    "timestamp": "2026-12-26T10:00:00",
                    "role": "note",
                    "content": "initial note entry",
                    "source": "quick-sync",
                }
            ],
        )
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            'source = "quick-sync"\n'
            'stream = "writing"\n'
            'default_role = "note"\n'
            "interval_seconds = 300\n",
            encoding="utf-8",
        )

        # 1. First run MUST execute even with interval_seconds = 300
        code1, rep1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code1, 0, rep1)
        self.assertEqual(rep1["written"], 1)
        self.assertEqual(rep1["sources"][0]["status"], "ok")
        self.assertEqual(rep1["sources"][0]["source_kind"], "stream")
        self.assertEqual(rep1["sources"][0]["stream"], "writing")
        self.assertEqual(rep1["sources"][0]["default_role"], "note")
        self.assertEqual(rep1["probe_alerts"], [])
        # Verify stream override wrote into writings/
        writings_files = list((self.root / "vault" / "01-memory" / "writings").glob("*.md"))
        self.assertEqual(len(writings_files), 1)

        # Append a new record while within interval_seconds window
        with (src_dir / "notes.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "id": "n-2",
                "timestamp": "2026-12-26T10:01:00",
                "role": "note",
                "content": "second note entry",
                "source": "quick-sync",
            }) + "\n")

        # 2. Immediate second run skips cleanly with zero probe alerts, healthy status, and JSON-safe report
        code2, rep2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code2, 0, rep2)
        serialized = json.dumps((code2, rep2), ensure_ascii=False)
        self.assertIn("skipped_interval", serialized)
        self.assertIsInstance(rep2["sources"][0]["src"], str)
        self.assertEqual(rep2["sources"][0]["status"], "skipped_interval")
        self.assertTrue(rep2["sources"][0]["ok"])
        self.assertEqual(rep2["files_scanned"], 0)
        self.assertEqual(rep2["written"], 0)
        self.assertEqual(rep2["probe_alerts"], [])
        self.assertEqual(rep2["warnings"], [])
        hrep = H.collect_health(repo_root=self.root)
        self.assertEqual(hrep["capture"]["source_alerts"], [])

        # 3. Backdate last_ok_at past interval_seconds -> next tick runs and captures n-2
        status_path = capture_cli.sources_status_path(self.root)
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
        old_ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=600)).isoformat(timespec="seconds")
        for rec in status_data["sources"].values():
            rec["last_ok_at"] = old_ts
        status_path.write_text(json.dumps(status_data, indent=2) + "\n", encoding="utf-8")

        code3, rep3 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code3, 0, rep3)
        self.assertEqual(rep3["sources"][0]["status"], "ok")
        self.assertEqual(rep3["written"], 1)

        # 4. --no-cursor bypasses interval_seconds throttling
        code4, rep4 = capture_cli.run_tick(config_path=cfg, repo_root=self.root, use_cursor=False)
        self.assertEqual(code4, 0, rep4)
        self.assertEqual(rep4["sources"][0]["status"], "ok")
        self.assertEqual(rep4["duplicates"], 2)

    def test_tick_interval_never_skips_after_failed_run(self) -> None:
        # Case A: missing source on first run -> must not be throttled on subsequent runs
        missing_dir = self.base / "not_created_yet"
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(missing_dir))}\n'
            'source = "retry-src"\n'
            "interval_seconds = 3600\n",
            encoding="utf-8",
        )
        code1, rep1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code1, 0)
        self.assertEqual(rep1["sources"][0]["status"], "skipped_missing_source")

        # Now source appears immediately -> must run immediately, not wait 3600s
        missing_dir.mkdir()
        (missing_dir / "items.jsonl").write_text(
            json.dumps({
                "id": "r-1",
                "timestamp": "2026-12-26T11:00:00",
                "role": "user",
                "content": "recovered after missing",
            }) + "\n",
            encoding="utf-8",
        )
        code2, rep2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code2, 0, rep2)
        self.assertEqual(rep2["sources"][0]["status"], "ok")
        self.assertEqual(rep2["written"], 1)

        # Case B: previously healthy source fails with parse error (even if last_ok_at is recent)
        status_path = capture_cli.sources_status_path(self.root)
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
        for rec in status_data["sources"].values():
            rec["status"] = "error"
            rec["parse_errors"] = 1
        status_path.write_text(json.dumps(status_data, indent=2) + "\n", encoding="utf-8")

        with (missing_dir / "items.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "id": "r-2",
                "timestamp": "2026-12-26T11:05:00",
                "role": "user",
                "content": "recovered after parse error",
            }) + "\n")

        code3, rep3 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code3, 0, rep3)
        self.assertEqual(rep3["sources"][0]["status"], "ok")
        self.assertEqual(rep3["written"], 1)

    def test_tick_validates_invalid_optional_source_fields(self) -> None:
        src_dir = self._write_generic_src("valid.jsonl", [])
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            "interval_seconds = -5\n\n"
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            'default_role = "invalid_role"\n\n'
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            'stream = ""\n',
            encoding="utf-8",
        )
        code, rep = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code, 1)
        self.assertEqual([s["status"] for s in rep["sources"]], [
            "invalid_config",
            "invalid_config",
            "invalid_config",
        ])

    def test_apply_source_overrides_preserves_explicit_role_and_fills_missing(self) -> None:
        when = dt.datetime(2026, 12, 26, 12, 0)
        entries = [
            CaptureEntry(timestamp=when, source="s", role="assistant", content="keep assistant", kind="dialogue"),
            CaptureEntry(timestamp=when, source="s", role=None, content="fill missing", kind="dialogue"),
        ]
        out = capture_cli._apply_source_overrides(entries, stream="reference", default_role="import")
        self.assertEqual(out[0].kind, "reference")
        self.assertEqual(out[0].role, "assistant")
        self.assertEqual(out[1].kind, "reference")
        self.assertEqual(out[1].role, "import")

    def test_should_skip_interval_rejects_non_finite_and_handles_naive_and_aware_timestamps(self) -> None:
        now_utc = dt.datetime(2026, 12, 26, 12, 0, 30, tzinfo=dt.timezone.utc)
        now_naive = dt.datetime(2026, 12, 26, 12, 0, 30)
        rec_utc = {"status": "ok", "parse_errors": 0, "last_ok_at": "2026-12-26T12:00:00+00:00"}
        rec_naive = {"status": "ok", "parse_errors": 0, "last_ok_at": "2026-12-26T12:00:00"}

        # Non-finite interval_seconds must never skip.
        for bad_interval in (float("inf"), float("-inf"), float("nan")):
            self.assertFalse(capture_cli._should_skip_interval(rec_utc, now_utc, bad_interval))

        # Naive/aware combinations must compare cleanly in UTC without TypeError.
        self.assertTrue(capture_cli._should_skip_interval(rec_utc, now_utc, 60.0))
        self.assertTrue(capture_cli._should_skip_interval(rec_naive, now_utc, 60.0))
        self.assertTrue(capture_cli._should_skip_interval(rec_utc, now_naive, 60.0))
        self.assertTrue(capture_cli._should_skip_interval(rec_naive, now_naive, 60.0))
        self.assertFalse(capture_cli._should_skip_interval(rec_naive, now_utc, 10.0))

        # TOML non-finite inf/nan interval_seconds is rejected cleanly as invalid_config.
        src_dir = self._write_generic_src("finite.jsonl", [])
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            "interval_seconds = inf\n\n"
            "[[source]]\n"
            'adapter = "dialogue"\n'
            f'src = {json.dumps(str(src_dir))}\n'
            "interval_seconds = nan\n",
            encoding="utf-8",
        )
        code, rep = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(code, 1)
        self.assertEqual([s["status"] for s in rep["sources"]], ["invalid_config", "invalid_config"])


if __name__ == "__main__":
    unittest.main()
