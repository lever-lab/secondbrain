#!/usr/bin/env python3
"""Unit & integration tests for Milestone M2:
  - Unified `secondbrain` dispatcher (`lever_secondbrain.cli` + `__main__`)
  - Packaged read-only `lever_secondbrain.runtime.hook` (`secondbrain hook`)
  - `--root` (and common flags) accepted both before and after subcommands (including intermediate subparsers)
  - `jobs.py` `--` pre-split & `repo_root_of`
  - `ensure_utf8_stdio()` coverage across all CLIs
  - Wheel-aware hints in `health.py` and `capture/cli.py`, plus `check_adapter` without checkout `paths.toml`
  - `query/server.py` passing `resolved_root` across `/v1/*` endpoints
  - `mcp/server.py` `SERVER_VERSION == __version__`, `SECONDBRAIN_ROOT` precedence, and `sb_capture(kind="thought", dry_run=True)`
  - WorkBuddy `filtered_noise` + non-flapping `skipped_interval` alerts in `capture/cli.py`
  - Legacy `engine.*` migration hint in `capture/registry.py`

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain
from lever_secondbrain import cli as sb_cli
from lever_secondbrain.assets import cli as assets_cli
from lever_secondbrain.backup import cli as backup_cli
from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import migrate_v1
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture import sync as capture_sync
from lever_secondbrain.capture import watch_once
from lever_secondbrain.capture import writer as W
from lever_secondbrain.capture.adapters import dialogue as dialogue_adapter
from lever_secondbrain.capture.adapters import note as note_adapter
from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.capture.adapters.platforms.workbuddy import WorkBuddyAdapter
from lever_secondbrain.knowledge import cli as knowledge_cli
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.mcp import server as mcp_server
from lever_secondbrain.media import cli as media_cli
from lever_secondbrain.query import cli as query_cli
from lever_secondbrain.query import server as query_server
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime import contracts as CONTRACTS
from lever_secondbrain.runtime import health as HEALTH
from lever_secondbrain.runtime import hook as runtime_hook
from lever_secondbrain.runtime import jobs as JOBS
from lever_secondbrain.safeguards import cli as safeguards_cli
from lever_secondbrain.safeguards import integrity as IG
from lever_secondbrain.safeguards import store as SS
from lever_secondbrain.state import cli as state_cli
from lever_secondbrain.state import fts as FTS
from lever_secondbrain.state import prefs as PREFS
from lever_secondbrain.views import cli as views_cli

REPO = Path(__file__).resolve().parents[2]


def _make_workspace(root: Path) -> str:
    (root / "lever_secondbrain").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "00-principles").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "00-principles" / "00-personal-principles.md").write_text(
        "# Principles\n\n- Verify backups.\n",
        encoding="utf-8",
    )
    (root / ".runtime" / "state").mkdir(parents=True, exist_ok=True)
    tz = dt.datetime.now().astimezone().tzinfo
    res = W.append_entry(
        CaptureEntry(
            timestamp=dt.datetime(2026, 12, 28, 9, 30, 0, tzinfo=tz),
            source="agy",
            role="user",
            content="Workspace smoke entry for CLI dispatcher tests.",
            kind="dialogue",
            session="sess-m2-01",
        ),
        repo_root=root,
    )
    PREFS.set_pref("test.pref", "enabled", source="m2-test", repo_root=root)
    SS.init(repo_root=root)
    IG.init_integrity(repo_root=root)
    FTS.index_memory(repo_root=root)
    return res.coordinate


class DispatcherAndHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "ws").resolve()
        self.coord = _make_workspace(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dispatcher_version_help_and_errors(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = sb_cli.main(["--version"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), f"secondbrain {lever_secondbrain.__version__}")

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = sb_cli.main(["--help"])
        self.assertEqual(rc, 0)
        self.assertIn("secondbrain [--root PATH] <subcommand>", buf.getvalue())
        self.assertIn("integrity", buf.getvalue())
        self.assertIn("hook", buf.getvalue())

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = sb_cli.main([])
        self.assertEqual(rc, 0)
        self.assertIn("Usage:", buf.getvalue())

        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            rc_bad = sb_cli.main(["unknown-cmd"])
        self.assertEqual(rc_bad, 2)
        self.assertIn("unknown subcommand", err.getvalue())

        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            rc_missing_root = sb_cli.main(["--root"])
        self.assertEqual(rc_missing_root, 2)

        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            rc_no_sub = sb_cli.main(["--root", str(self.root)])
        self.assertEqual(rc_no_sub, 2)

    def test_dispatcher_forwards_root_before_subcommand_and_integrity_alias(self) -> None:
        # 1. state status
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = sb_cli.main(["--root", str(self.root), "state", "status", "--skip-hindsight"])
        self.assertEqual(rc, 0)
        state_payload = json.loads(out.getvalue())
        self.assertTrue(state_payload["state"]["exists"])

        # 2. integrity alias with --root=... BEFORE "integrity"
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = sb_cli.main([f"--root={self.root}", "integrity", "verify", "--json"])
        self.assertEqual(rc, 0)
        ig_payload = json.loads(out.getvalue())
        self.assertTrue(ig_payload["ok"])

        # 3. health --json
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = sb_cli.main(["--root", str(self.root), "health", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["root"], str(self.root))

        # 4. models
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = sb_cli.main(["--root", str(self.root), "models"])
        self.assertEqual(rc, 0)
        self.assertIn(str(self.root), json.loads(out.getvalue())["models_env"])

        # 5. python3 -m lever_secondbrain entrypoint
        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain", "--root", str(self.root), "recall", "manifest", "--json"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("streams", json.loads(proc.stdout))

    def test_packaged_hook_readonly_and_env_precedence(self) -> None:
        audit_file = AUDIT.audit_log_path(self.root)
        if audit_file.exists():
            audit_file.unlink()

        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = sb_cli.main(["--root", str(self.root), "hook", "--format", "json"])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertIn("[Manifest]", payload["additionalContext"])
        self.assertIn("test.pref", payload["additionalContext"])
        self.assertFalse(audit_file.exists(), "secondbrain hook must remain strictly read-only")

        # SECONDBRAIN_ROOT overrides SB_REPO_ROOT when --root omitted
        missing_dir = Path(self.tmp.name) / "nonexistent"
        out2 = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"SECONDBRAIN_ROOT": str(self.root), "SB_REPO_ROOT": str(missing_dir)},
            clear=False,
        ):
            with mock.patch("sys.stdout", out2):
                rc2 = runtime_hook.main(["--format", "plain"])
        self.assertEqual(rc2, 0)
        self.assertIn("[Manifest]", out2.getvalue())

        # Missing --require-mount emits {} and exits 0
        out3 = io.StringIO()
        with mock.patch("sys.stdout", out3):
            rc3 = runtime_hook.main(["--root", str(self.root), "--require-mount", str(missing_dir), "--format", "json"])
        self.assertEqual(rc3, 0)
        self.assertEqual(json.loads(out3.getvalue()), {})


class RootFlagConsistencyAndStdioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "ws").resolve()
        self.coord = _make_workspace(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_root_before_and_after_subcommands_across_all_clis(self) -> None:
        cases = [
            (capture_cli.main, ["list", "--json"]),
            (capture_cli.main, ["discover", "--scan-root", str(self.root), "--json"]),
            (capture_cli.main, ["append", "test note", "--dry-run", "--json"]),
            (state_cli.main, ["status", "--skip-hindsight"]),
            (state_cli.main, ["pref", "list"]),
            (state_cli.main, ["live-notes", "status"]),
            (views_cli.main, ["rollup-milestones", "--dry-run", "--json"]),
            (knowledge_cli.main, ["status"]),
            (knowledge_cli.main, ["list"]),
            (safeguards_cli.main, ["status"]),
            (safeguards_cli.main, ["integrity", "status", "--json"]),
            (backup_cli.main, ["status", "--json"]),
            (media_cli.main, ["list", "--json"]),
            (assets_cli.main, ["mounts", "list", "--json"]),
            (assets_cli.main, ["list", "--json"]),
            (query_cli.main, ["sessions", "--local"]),
            (capture_sync.main, ["ingest", "--dry-run"]),
            (JOBS.main, ["status"]),
        ]
        for fn, args in cases:
            with self.subTest(fn=fn.__module__, args=args, pos="before"):
                out = io.StringIO()
                with mock.patch("sys.stdout", out):
                    rc = fn(["--root", str(self.root), *args])
                self.assertEqual(rc, 0, f"{fn.__module__} before failed: {args}")

            with self.subTest(fn=fn.__module__, args=args, pos="after"):
                out = io.StringIO()
                with mock.patch("sys.stdout", out):
                    rc = fn([*args, "--root", str(self.root)])
                self.assertEqual(rc, 0, f"{fn.__module__} after failed: {args}")

        # Intermediate subparser --root placement
        for mid_args in (
            (state_cli.main, ["pref", "--root", str(self.root), "list"]),
            (state_cli.main, ["live-notes", "--root", str(self.root), "status"]),
            (safeguards_cli.main, ["integrity", "--root", str(self.root), "verify", "--json"]),
            (assets_cli.main, ["mounts", "--root", str(self.root), "list", "--json"]),
        ):
            fn, argv = mid_args
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = fn(argv)
            self.assertEqual(rc, 0, f"intermediate failed: {argv}")

        # backup.cli --config after subcommand
        out = io.StringIO()
        custom_cfg = self.root / ".runtime" / "custom-backup.toml"
        with mock.patch("sys.stdout", out):
            rc = backup_cli.main(["status", "--root", str(self.root), "--config", str(custom_cfg), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["config_path"], str(custom_cfg.resolve()))

        # query.cli --local after subcommand
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = query_cli.main(["date", "2026-12-28", "--root", str(self.root), "--local"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(out.getvalue())), 1)

    def test_jobs_run_preserves_root_before_double_dash_and_child_flags_after(self) -> None:
        out = io.StringIO()
        child_cmd = [
            sys.executable,
            "-c",
            "import os, pathlib, sys; print(pathlib.Path.cwd().resolve()); print('|'.join(sys.argv[1:]))",
            "--root",
            "/child/ignored",
        ]
        with mock.patch("sys.stdout", out):
            rc = JOBS.main(["run", "m2_job", "--root", str(self.root), "--", *child_cmd])
        self.assertEqual(rc, 0)
        status = JOBS.load_status(self.root, "m2_job")
        self.assertTrue(status["exists"])
        self.assertEqual(status["job"]["status"], "ok")
        self.assertEqual(status["job"]["details"]["exit_code"], 0)

    def test_ensure_utf8_stdio_called_in_all_target_clis(self) -> None:
        with mock.patch.object(assets_cli, "ensure_utf8_stdio") as m_assets, mock.patch("sys.stdout", io.StringIO()):
            assets_cli.main(["--root", str(self.root), "list", "--json"])
            m_assets.assert_called_once()

        with mock.patch.object(media_cli, "ensure_utf8_stdio") as m_media, mock.patch("sys.stdout", io.StringIO()):
            media_cli.main(["--root", str(self.root), "list", "--json"])
            m_media.assert_called_once()

        with mock.patch.object(JOBS, "ensure_utf8_stdio") as m_jobs, mock.patch("sys.stdout", io.StringIO()):
            JOBS.main(["--root", str(self.root), "status"])
            m_jobs.assert_called_once()

        with mock.patch.object(capture_sync, "ensure_utf8_stdio") as m_sync, mock.patch("sys.stdout", io.StringIO()):
            capture_sync.main(["--root", str(self.root), "ingest", "--dry-run"])
            m_sync.assert_called_once_with(include_stdin=True)

        with mock.patch.object(migrate_v1, "ensure_utf8_stdio") as m_mig, mock.patch("sys.stdout", io.StringIO()):
            migrate_v1.main(["--src", str(self.root / "vault"), "--root", str(self.root), "--dry-run"])
            m_mig.assert_called_once()

        with mock.patch.object(note_adapter, "ensure_utf8_stdio") as m_note, mock.patch("sys.stdout", io.StringIO()):
            note_adapter.main(["--root", str(self.root), "hello note"])
            m_note.assert_called_once_with(include_stdin=True)

        with mock.patch.object(dialogue_adapter, "ensure_utf8_stdio") as m_dlg, mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", io.StringIO()):
            dialogue_adapter.main(["--root", str(self.root)])
            m_dlg.assert_called_once_with(include_stdin=True)

        with mock.patch.object(watch_once, "ensure_utf8_stdio") as m_wo, mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            watch_once.main(["--root", str(self.root), "--json"])
            m_wo.assert_called_once()

        with mock.patch.object(sb_cli, "ensure_utf8_stdio") as m_cli, mock.patch("sys.stdout", io.StringIO()):
            sb_cli.main(["--version"])
            m_cli.assert_called_once()


class FixesAndRegressionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "ws").resolve()
        self.coord = _make_workspace(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_contracts_capture_subcommands_complete(self) -> None:
        cap = next(p for p in CONTRACTS.PIPELINES if p.name == "capture")
        for cmd in ("list", "run", "tick", "discover", "append", "ingest-jsonl", "check-adapter"):
            self.assertIn(cmd, cap.cli_subcommands)

    def test_wheel_hints_and_check_adapter_without_workspace_paths_toml(self) -> None:
        # Remove workspace lever_secondbrain/paths.toml to simulate pip wheel workspace
        shutil.rmtree(self.root / "lever_secondbrain")
        sample = self.root / "sample.jsonl"
        sample.write_text(
            json.dumps({"id": "s1", "timestamp": "2026-12-28T10:00:00", "role": "user", "content": "hello"}) + "\n",
            encoding="utf-8",
        )
        code, rep = capture_cli.check_adapter("dialogue", sample, repo_root=self.root)
        self.assertEqual(code, 0, rep)
        self.assertTrue(rep["ok"])

        with mock.patch.object(capture_cli, "_is_installed_wheel", return_value=True):
            code_t, rep_t = capture_cli.run_tick(repo_root=self.root)
            self.assertEqual(code_t, 2)
            self.assertIn("secondbrain capture discover --write-config", rep_t["hint"])
            self.assertIn("secondbrain init --demo", rep_t["hint"])

        with mock.patch.object(HEALTH, "_is_installed_wheel", return_value=True):
            fts_db = FTS.db_path(self.root)
            if fts_db.exists():
                fts_db.unlink()
            hrep = HEALTH.collect_health(self.root)
            self.assertTrue(any("secondbrain state index" in w for w in hrep["warnings"]))

    def test_query_server_passes_resolved_root_when_repo_root_is_none(self) -> None:
        srv = query_server.build_server(host="127.0.0.1", port=0, repo_root=None)
        port = srv.server_address[1]
        import threading
        import urllib.request

        # Rebuild handler with mocked repo_root_of returning self.root when repo_root is None
        srv.server_close()
        with mock.patch.object(query_server, "repo_root_of", return_value=self.root):
            srv = query_server.build_server(
                host="127.0.0.1",
                port=0,
                repo_root=None,
                enable_ingest=True,
                allow_unauthenticated=True,
            )
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            rel_path, eid = self.coord.split("#", 1)
            for path in (
                "/v1/query?date=2026-12-28",
                "/v1/session/sess-m2-01",
                "/v1/sessions?date=2026-12-28",
                f"/v1/entry?path={rel_path}&id={eid}",
            ):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    if path.startswith("/v1/entry"):
                        self.assertEqual(body["coordinate"], self.coord)
                    else:
                        self.assertGreaterEqual(len(body["results"]), 1)

            # /v1/ingest also writes into self.root, not None
            ingest_body = json.dumps({
                "machine_id": "edge-m2",
                "records": [{
                    "machine_id": "edge-m2",
                    "stream": "note",
                    "source": "http-ingest",
                    "role": "note",
                    "timestamp": "2026-12-28T11:00:00",
                    "id": "m2-ing-1",
                    "content": "ingested via resolved_root",
                }],
            }).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/ingest",
                data=ingest_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                ing_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(ing_res["written"], 1)
            self.assertTrue((self.root / "vault" / "01-memory" / "notes" / "2026-12-28.md").is_file())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_mcp_server_version_env_precedence_and_thought_dry_run(self) -> None:
        self.assertEqual(mcp_server.SERVER_VERSION, lever_secondbrain.__version__)

        # Check SECONDBRAIN_ROOT > SB_REPO_ROOT precedence in mcp.server.main()
        captured_roots: list[Path | None] = []

        class StubServer:
            def __init__(self, repo_root=None, **_kwargs):
                captured_roots.append(repo_root)

            def serve(self):
                return 0

        missing_dir = Path(self.tmp.name) / "wrong-root"
        with mock.patch.object(mcp_server, "SecondBrainMCPServer", StubServer):
            with mock.patch.dict(
                os.environ,
                {"SECONDBRAIN_ROOT": str(self.root), "SB_REPO_ROOT": str(missing_dir)},
                clear=False,
            ):
                rc = mcp_server.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(captured_roots[-1], self.root)

        # Direct KS.capture_thought(dry_run=True) writes zero files
        notes_dir = self.root / "vault" / "01-memory" / "notes"
        cog_dir = self.root / "vault" / "02-spaces" / "cognition"
        self.assertFalse(notes_dir.exists() and list(notes_dir.glob("*.md")))
        self.assertFalse(cog_dir.exists())

        dry_text = KS.capture_thought("Preview thought only", repo_root=self.root, source="unit", dry_run=True)
        self.assertEqual(dry_text, {
            "status": "dry_run",
            "kind": "thought",
            "coordinate": None,
            "source": "unit",
            "dry_run": True,
        })
        self.assertFalse(notes_dir.exists() and list(notes_dir.glob("*.md")))
        self.assertFalse(cog_dir.exists())

        dry_coord = KS.capture_thought(coordinate=self.coord, repo_root=self.root, source="unit", dry_run=True)
        self.assertEqual(dry_coord["status"], "dry_run")
        self.assertEqual(dry_coord["coordinate"], self.coord)
        self.assertFalse(cog_dir.exists())

        with self.assertRaises(KS.KnowledgeError):
            KS.capture_thought("sk-" + "UnitTestSyntheticSecret1234567890", repo_root=self.root, dry_run=True)

        # Via MCP server tool call
        audit_file = AUDIT.audit_log_path(self.root)
        if audit_file.exists():
            audit_file.unlink()
        srv = mcp_server.SecondBrainMCPServer(repo_root=self.root, caller="m2-dry", err_stream=io.StringIO())
        resp = srv.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "sb_capture",
                "arguments": {"kind": "thought", "text": "MCP dry run thought", "dry_run": True},
            },
        })
        assert resp is not None
        self.assertFalse(resp["result"].get("isError", False))
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["status"], "dry_run")
        self.assertFalse(notes_dir.exists() and list(notes_dir.glob("*.md")))
        self.assertFalse(cog_dir.exists())
        audit_rows = [json.loads(ln) for ln in audit_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(audit_rows[0]["mode"], "thought_dry_run")

    def test_workbuddy_filtered_noise_and_non_flapping_skipped_interval_alerts(self) -> None:
        wb_dir = self.root / "wb_noise"
        wb_dir.mkdir()
        wb_file = wb_dir / "sess-wb.jsonl"
        wb_file.write_text(
            "\n".join(json.dumps(r) for r in [
                {
                    "type": "message",
                    "id": "u-sum",
                    "sessionId": "sess-wb",
                    "timestamp": 1798400001000,
                    "role": "user",
                    "providerData": {"conversationRequestId": "req-sum", "isSummary": True},
                    "content": "<cb_summary>Compacted</cb_summary>",
                },
                {
                    "type": "message",
                    "id": "a-sum",
                    "sessionId": "sess-wb",
                    "timestamp": 1798400002000,
                    "role": "assistant",
                    "status": "completed",
                    "providerData": {"conversationRequestId": "req-sum"},
                    "content": [{"type": "output_text", "text": "Ack"}],
                },
                {
                    "type": "message",
                    "id": "u-rem-only",
                    "sessionId": "sess-wb",
                    "timestamp": 1798400003000,
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<system-reminder>Context only</system-reminder>"}],
                },
            ]) + "\n",
            encoding="utf-8",
        )
        parsed = WorkBuddyAdapter().parse_path(wb_dir)
        self.assertEqual(parsed.entries, [])
        self.assertEqual(parsed.filtered_noise, 3)

        # Two consecutive ticks with WorkBuddy filtered-noise-only files do not alert
        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "workbuddy"\n'
            f'src = {json.dumps(str(wb_dir))}\n'
            'source = "wb-noise"\n',
            encoding="utf-8",
        )
        c1, r1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c1, 0)
        self.assertEqual(r1["filtered_noise"], 3)
        self.assertEqual(r1["probe_alerts"], [])
        with wb_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "message",
                "id": "u-sched",
                "sessionId": "sess-wb",
                "timestamp": 1798400004000,
                "role": "user",
                "providerData": {"__codebuddyInitiator": "agent", "__codebuddyInteractionType": "schedule"},
                "content": "<user_query>Automated check</user_query>",
            }) + "\n")
        c2, r2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c2, 0)
        self.assertEqual(r2["filtered_noise"], 4)
        self.assertEqual(r2["probe_alerts"], [])

        # Non-flapping alerts across skipped_interval ticks:
        # Use a generic unknown-format file so zero_parse triggers an alert, then throttle via interval_seconds.
        broken_dir = self.root / "broken_codex"
        broken_dir.mkdir()
        broken_file = broken_dir / "rollout-2026-12-28-11111111-2222-3333-4444-555555555555.jsonl"
        broken_file.write_text(json.dumps({"type": "unknown_v99"}) + "\n", encoding="utf-8")
        cfg.write_text(
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(broken_dir))}\n'
            'source = "codex-broken"\n'
            "interval_seconds = 3600\n",
            encoding="utf-8",
        )
        # Tick 1 (with no-cursor off -> status ok, consec_zero=1)
        capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        # Force last_ok_at old enough so Tick 2 runs, with file modified -> consec_zero=2 -> alert!
        st_path = capture_cli.sources_status_path(self.root)
        st_data = json.loads(st_path.read_text(encoding="utf-8"))
        old_iso = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=7200)).isoformat(timespec="seconds")
        for rec in st_data["sources"].values():
            rec["last_ok_at"] = old_iso
        st_path.write_text(json.dumps(st_data, indent=2) + "\n", encoding="utf-8")
        with broken_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "unknown_v99", "seq": 2}) + "\n")

        c3, r3 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c3, 0)
        self.assertEqual(len(r3["probe_alerts"]), 1)
        self.assertEqual(r3["probe_alerts"][0]["code"], "files_moving_zero_parsed")

        # Tick 4 hits skipped_interval -> alert MUST NOT flap away
        c4, r4 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c4, 0)
        self.assertEqual(r4["sources"][0]["status"], "skipped_interval")
        self.assertEqual(len(r4["probe_alerts"]), 1)
        hrep = HEALTH.collect_health(self.root)
        self.assertEqual(len(hrep["capture"]["source_alerts"]), 1)

    def test_workbuddy_unrecognized_content_triggers_zero_parse_alert(self) -> None:
        # 1) Unrecognized content schema (e.g. markdown part) must NOT increment filtered_noise,
        #    so consecutive moving ticks raise `files_moving_zero_parsed`.
        unknown_dir = self.root / "wb_unknown_schema"
        unknown_dir.mkdir()
        unknown_file = unknown_dir / "sess-unknown.jsonl"
        unknown_file.write_text(
            json.dumps({
                "type": "message",
                "id": "u-md-1",
                "sessionId": "sess-unknown",
                "timestamp": 1798400101000,
                "role": "user",
                "content": [{"type": "markdown", "markdown": "real prompt"}],
            }) + "\n",
            encoding="utf-8",
        )
        parsed_unknown = WorkBuddyAdapter().parse_path(unknown_dir)
        self.assertEqual(parsed_unknown.entries, [])
        self.assertEqual(parsed_unknown.filtered_noise, 0)

        # 2) Known noise (scheduled initiator="agent" + <system-reminder>-only) MUST still
        #    increment filtered_noise and MUST NOT trigger false zero-parse alerts.
        noise_dir = self.root / "wb_known_noise"
        noise_dir.mkdir()
        noise_file = noise_dir / "sess-noise.jsonl"
        noise_file.write_text(
            "\n".join(json.dumps(r) for r in [
                {
                    "type": "message",
                    "id": "u-rem-1",
                    "sessionId": "sess-noise",
                    "timestamp": 1798400102000,
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<system-reminder>Context only</system-reminder>"}],
                },
                {
                    "type": "message",
                    "id": "u-agent-1",
                    "sessionId": "sess-noise",
                    "timestamp": 1798400103000,
                    "role": "user",
                    "providerData": {"__codebuddyInitiator": "agent"},
                    "content": "<user_query>Automated heartbeat</user_query>",
                },
            ]) + "\n",
            encoding="utf-8",
        )
        parsed_noise = WorkBuddyAdapter().parse_path(noise_dir)
        self.assertEqual(parsed_noise.entries, [])
        self.assertEqual(parsed_noise.filtered_noise, 2)

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "workbuddy"\n'
            f'src = {json.dumps(str(unknown_dir))}\n'
            'source = "wb-unknown"\n\n'
            "[[source]]\n"
            'adapter = "workbuddy"\n'
            f'src = {json.dumps(str(noise_dir))}\n'
            'source = "wb-noise-only"\n',
            encoding="utf-8",
        )

        c1, r1 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c1, 0)
        self.assertEqual(r1["probe_alerts"], [])
        src_by_label = {s["source_key"]: s for s in r1["sources"]}
        self.assertEqual(src_by_label["workbuddy:wb-unknown"]["filtered_noise"], 0)
        self.assertEqual(src_by_label["workbuddy:wb-noise-only"]["filtered_noise"], 2)

        # Modify both files so cursor re-parses them on Tick 2
        with unknown_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "message",
                "id": "u-md-2",
                "sessionId": "sess-unknown",
                "timestamp": 1798400104000,
                "role": "user",
                "content": [{"type": "markdown", "markdown": "second real prompt"}],
            }) + "\n")
        with noise_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "message",
                "id": "u-agent-2",
                "sessionId": "sess-noise",
                "timestamp": 1798400105000,
                "role": "user",
                "providerData": {"__codebuddyInitiator": "agent"},
                "content": "<user_query>Second automated heartbeat</user_query>",
            }) + "\n")

        c2, r2 = capture_cli.run_tick(config_path=cfg, repo_root=self.root)
        self.assertEqual(c2, 0)
        self.assertEqual(len(r2["probe_alerts"]), 1)
        self.assertEqual(r2["probe_alerts"][0]["code"], "files_moving_zero_parsed")
        self.assertEqual(r2["probe_alerts"][0]["source_key"], "workbuddy:wb-unknown")

    def test_legacy_engine_local_adapter_emits_migration_hint(self) -> None:
        adapters_dir = self.root / ".runtime" / "adapters"
        adapters_dir.mkdir(parents=True, exist_ok=True)
        (adapters_dir / "old_v010.py").write_text(
            "from engine.capture.writer import CaptureEntry\n",
            encoding="utf-8",
        )
        with self.assertRaises(ValueError) as ctx:
            capture_registry.load_local_adapter("local:old_v010", repo_root=self.root)
        msg = str(ctx.exception)
        self.assertIn("legacy 'engine.*' import detected", msg)
        self.assertIn("lever_secondbrain.*", msg)


if __name__ == "__main__":
    unittest.main()
