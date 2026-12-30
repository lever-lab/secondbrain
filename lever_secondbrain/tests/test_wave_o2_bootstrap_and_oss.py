#!/usr/bin/env python3
"""Unit and CLI tests for Wave O2 (bootstrap init, lossless MCP merge, generic headers,
HTTP exposure warnings, UTF-8 stdio safeguard, and dynamic release audit).

All fixtures are synthetic, pure ASCII (non-ASCII tested via escapes), and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain
from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture.writer import CaptureEntry
from lever_secondbrain.query import server as query_server
from lever_secondbrain.runtime import health as health_mod
from lever_secondbrain.runtime import init as init_mod
from lever_secondbrain.runtime import models as models_mod
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file, loads as toml_loads
from lever_secondbrain.views import builder as views_builder
from scripts import cleanroom_e2e as cleanroom_mod
from scripts import release_audit as audit_mod

REPO = Path(__file__).resolve().parents[2]


def _make_sandbox_repo(base: Path) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / ".runtime").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    return root


class InitBootstrapAndDemoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_sandbox_repo(self.base)
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_workspace_idempotent_and_preserves_existing_user_files(self) -> None:
        # Pre-create a user personal principles file that init MUST preserve.
        pp = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        pp.parent.mkdir(parents=True)
        pp.write_text("# My Custom Principles\n- Keep my file intact.\n", encoding="utf-8")

        rep1 = init_mod.init_workspace(repo_root=self.root, lang="en", home=self.home)
        self.assertTrue(rep1["ok"])
        self.assertTrue(rep1["core_mode_ready"])
        self.assertTrue(rep1["fts5_available"])
        self.assertFalse(rep1["models_env_configured"])
        self.assertIn("vault/00-principles/00-personal-principles.md", rep1["existing_files_preserved"])
        self.assertEqual(pp.read_text(encoding="utf-8"), "# My Custom Principles\n- Keep my file intact.\n")
        self.assertTrue(rep1["created_files"])

        # Health check must stay green OK even with zero .runtime/models.env.
        h = health_mod.collect_health(repo_root=self.root)
        self.assertEqual(h["status"], "ok")
        self.assertTrue(h["core_mode_ready"])
        self.assertFalse(h["models_env_configured"])
        self.assertEqual(h["warnings"], [])

        # Second init creates nothing new and preserves everything.
        rep2 = init_mod.init_workspace(repo_root=self.root, lang="en", home=self.home)
        self.assertEqual(rep2["created_files"], [])
        self.assertTrue(rep2["existing_files_preserved"])

    def test_init_workspace_zh_cn_writes_paths_local_without_overwriting(self) -> None:
        rep = init_mod.init_workspace(repo_root=self.root, lang="zh-CN", home=self.home)
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["paths_local_written"])
        paths_local = self.root / ".runtime" / "paths.local.toml"
        self.assertTrue(paths_local.is_file())
        self.assertTrue((self.root / "vault" / "00-\u539f\u5219\u5c42" / "00-\u4e2a\u4eba\u603b\u539f\u5219.md").is_file())

        # Modify paths.local.toml and confirm subsequent --lang zh-CN does not overwrite it.
        paths_local.write_text(paths_local.read_text(encoding="utf-8") + "\n# user custom comment\n", encoding="utf-8")
        rep2 = init_mod.init_workspace(repo_root=self.root, lang="zh-CN", home=self.home)
        self.assertFalse(rep2["paths_local_written"])
        self.assertIn("# user custom comment", paths_local.read_text(encoding="utf-8"))

    def test_discover_summary_empty_and_real_log_with_large_history_hint(self) -> None:
        empty_rep = init_mod.discover_summary(repo_root=self.root, home=self.home)
        self.assertEqual(empty_rep["discovered_count"], 0)
        self.assertEqual(empty_rep["recommended_mode"], "empty_local_history")
        self.assertIsNone(empty_rep["large_history_hint"])

        # Populate codex log under synthetic HOME.
        cdir = self.home / ".codex" / "sessions" / "2026" / "12"
        cdir.mkdir(parents=True)
        (cdir / "rollout-2026-12-28T10-00-00-11111111-1111-4111-8111-111111111111.jsonl").write_text(
            json.dumps({"timestamp": "2026-12-28T02:00:00Z", "type": "session_meta", "payload": {"id": "s1"}}) + "\n"
            + json.dumps({
                "timestamp": "2026-12-28T02:00:01Z",
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "real log hello"}]},
            }) + "\n",
            encoding="utf-8",
        )
        real_rep = init_mod.discover_summary(repo_root=self.root, home=self.home)
        self.assertEqual(real_rep["discovered_count"], 1)
        self.assertEqual(real_rep["recommended_mode"], "real_log_first_hydrate")
        self.assertIsNone(real_rep["large_history_hint"])

        # Lower threshold to verify large_history_hint recommends --since-days 30.
        with mock.patch.object(init_mod, "LARGE_HISTORY_FILES_THRESHOLD", 0):
            large_rep = init_mod.discover_summary(repo_root=self.root, home=self.home)
        self.assertIsNotNone(large_rep["large_history_hint"])
        self.assertIn("--since-days 30", str(large_rep["large_history_hint"]))

    def test_demo_and_clean_demo_strictly_isolated_from_real_vault(self) -> None:
        init_mod.init_workspace(repo_root=self.root, lang="en", home=self.home)

        # Refusing demo_dir inside real vault/, .runtime/, repo internals, or pre-existing user dirs
        with self.assertRaises(init_mod.InitError):
            init_mod.run_demo(repo_root=self.root, demo_dir=self.root / "vault" / "bad-demo")
        with self.assertRaises(init_mod.InitError):
            init_mod.run_demo(repo_root=self.root, demo_dir=self.root / ".runtime")
        with self.assertRaises(init_mod.InitError):
            init_mod.run_demo(repo_root=self.root, demo_dir=self.root / "lever_secondbrain")

        user_dir = self.base / "existing-user-notes"
        user_dir.mkdir()
        keep_file = user_dir / "keep.md"
        keep_file.write_text("important user note\n", encoding="utf-8")
        with self.assertRaises(init_mod.InitError):
            init_mod.run_demo(repo_root=self.root, demo_dir=user_dir)
        self.assertTrue(keep_file.is_file())
        self.assertEqual(keep_file.read_text(encoding="utf-8"), "important user note\n")

        # Custom external demo dir that does not exist yet (or already has marker) succeeds and cleans up safely.
        ext_demo = self.base / "ext-demo-sandbox"
        ext_rep = init_mod.run_demo(repo_root=self.root, demo_dir=ext_demo)
        self.assertTrue(ext_rep["ok"], ext_rep)
        self.assertTrue(ext_rep["real_vault_untouched"])
        # Re-running on marked custom demo dir succeeds.
        ext_rep2 = init_mod.run_demo(repo_root=self.root, demo_dir=ext_demo)
        self.assertTrue(ext_rep2["ok"], ext_rep2)
        ext_clean = init_mod.clean_demo(repo_root=self.root, demo_dir=ext_demo)
        self.assertTrue(ext_clean["removed"])
        self.assertFalse(ext_demo.exists())

        demo_rep = init_mod.run_demo(repo_root=self.root)
        self.assertTrue(demo_rep["ok"], demo_rep)
        self.assertTrue(demo_rep["real_vault_untouched"])
        self.assertFalse(demo_rep["ai_stop_leaked"])
        self.assertGreater(demo_rep["recall_hits"], 0)
        self.assertGreater(demo_rep["preflight_hits"], 0)
        self.assertEqual(demo_rep["health_status"], "ok")
        self.assertTrue((self.root / ".runtime" / "demo-vault").is_dir())

        # Real vault/01-memory must remain completely empty of demo markdown files.
        self.assertEqual(list((self.root / "vault" / "01-memory").rglob("*.md")), [])

        clean_rep = init_mod.clean_demo(repo_root=self.root)
        self.assertTrue(clean_rep["ok"])
        self.assertTrue(clean_rep["removed"])
        self.assertFalse((self.root / ".runtime" / "demo-vault").exists())

        # Markerless non-empty default .runtime/demo-vault must be refused by both run_demo and clean_demo (exit 2).
        rogue_default = self.root / ".runtime" / "demo-vault"
        rogue_default.mkdir(parents=True)
        rogue_file = rogue_default / "precious.txt"
        rogue_file.write_text("do not delete\n", encoding="utf-8")
        with self.assertRaises(init_mod.InitError):
            init_mod.clean_demo(repo_root=self.root)
        err_buf = io.StringIO()
        with mock.patch("sys.stderr", err_buf):
            cli_rc = init_mod.main(["--root", str(self.root), "--clean-demo"])
        self.assertEqual(cli_rc, 2)
        self.assertTrue(rogue_file.is_file())
        self.assertEqual(rogue_file.read_text(encoding="utf-8"), "do not delete\n")

    def test_tick_since_days_filters_old_files_and_entries(self) -> None:
        init_mod.init_workspace(repo_root=self.root, lang="en", home=self.home)
        src_dir = self.base / "codex_logs"
        src_dir.mkdir()
        now_utc = dt.datetime.now(dt.timezone.utc)
        old_dt = now_utc - dt.timedelta(days=60)
        new_dt = now_utc - dt.timedelta(hours=2)

        old_file = src_dir / "rollout-old.jsonl"
        old_file.write_text(
            json.dumps({
                "timestamp": old_dt.isoformat().replace("+00:00", "Z"),
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "very old entry"}]},
            }) + "\n",
            encoding="utf-8",
        )
        old_epoch = old_dt.timestamp()
        os.utime(old_file, (old_epoch, old_epoch))

        new_file = src_dir / "rollout-new.jsonl"
        new_file.write_text(
            json.dumps({
                "timestamp": old_dt.isoformat().replace("+00:00", "Z"),
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "old row in recent file"}]},
            }) + "\n"
            + json.dumps({
                "timestamp": new_dt.isoformat().replace("+00:00", "Z"),
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "recent entry kept"}]},
            }) + "\n",
            encoding="utf-8",
        )

        cfg = self.root / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            f'[[source]]\nadapter = "codex"\nsrc = {json.dumps(str(src_dir))}\nsink = "local"\nsource = "codex"\n',
            encoding="utf-8",
        )

        code, rep = capture_cli.run_tick(repo_root=self.root, with_index=True, since_days=30)
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["written"], 1)
        self.assertEqual(rep["since_days"], 30.0)
        self.assertTrue((rep.get("fts_index") or {}).get("ran"))

        # Sequential unfiltered backfill tick must NOT suffer cursor poisoning:
        # both the 60-day-old file AND the older entry inside rollout-new.jsonl must be ingested now,
        # while the already-written recent entry is deduplicated cleanly.
        code_backfill, rep_backfill = capture_cli.run_tick(repo_root=self.root, with_index=True)
        self.assertEqual(code_backfill, 0, rep_backfill)
        self.assertEqual(rep_backfill["written"], 2, rep_backfill)
        self.assertGreaterEqual(rep_backfill["duplicates"], 1, rep_backfill)

        # CLI --since-days flag end-to-end + global-vs-item precedence
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            cli_rc = capture_cli.main(["--root", str(self.root), "tick", "--since-days", "30", "--json"])
        self.assertEqual(cli_rc, 0)
        cli_rep = json.loads(buf.getvalue())
        self.assertEqual(cli_rep["since_days"], 30.0)

        # Naive datetime timestamp inside _filter_entries_since_days must not raise TypeError
        naive_old = CaptureEntry(
            timestamp=dt.datetime.now() - dt.timedelta(days=45),
            source="codex",
            role="user",
            kind="dialogue",
            entry_id="naive-old",
            content="old naive",
        )
        naive_new = CaptureEntry(
            timestamp=dt.datetime.now() - dt.timedelta(hours=1),
            source="codex",
            role="user",
            kind="dialogue",
            entry_id="naive-new",
            content="new naive",
        )
        kept_naive, dropped_naive = capture_cli._filter_entries_since_days([naive_old, naive_new], 30)
        self.assertEqual([e.entry_id for e in kept_naive], ["naive-new"])
        self.assertEqual(dropped_naive, 1)

        # Invalid --since-days fails with exit code 2 (0, negative, NaN, Inf).
        for bad_val in (0, -5, float("nan"), float("inf")):
            bad_code, _ = capture_cli.run_tick(repo_root=self.root, since_days=bad_val)
            self.assertEqual(bad_code, 2, f"expected exit 2 for since_days={bad_val!r}")


class LosslessMcpInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_sandbox_repo(self.base)
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_workbuddy_windows_python_detection_and_print_mcp(self) -> None:
        wb_py = self.home / ".workbuddy" / "binaries" / "python" / "versions" / "3.13.14" / "python.exe"
        wb_py.parent.mkdir(parents=True)
        wb_py.write_text("", encoding="utf-8")

        detected = init_mod.detect_workbuddy_python(home=self.home)
        self.assertEqual(detected, str(wb_py.resolve()))

        printed_wb = init_mod.print_mcp_config("workbuddy", repo_root=self.root, home=self.home, os_name="Windows")
        self.assertEqual(printed_wb["format"], "json")
        self.assertEqual(printed_wb["entry"]["command"], str(wb_py.resolve()))
        self.assertEqual(printed_wb["entry"]["type"], "stdio")
        self.assertIs(printed_wb["entry"]["disabled"], False)

        printed_codex = init_mod.print_mcp_config("codex", repo_root=self.root, home=self.home)
        self.assertEqual(printed_codex["format"], "toml")
        parsed_codex = toml_loads(printed_codex["rendered"])
        self.assertIn("secondbrain", parsed_codex["mcp_servers"])

    def test_install_mcp_all_hosts_dry_run_apply_backup_and_lossless_merge(self) -> None:
        for host in init_mod.SUPPORTED_HOSTS:
            with self.subTest(host=host):
                cfg_path = init_mod.default_host_config_path(host, home=self.home)
                cfg_path.parent.mkdir(parents=True, exist_ok=True)
                if host == "codex":
                    original = (
                        '# User comment must stay\n'
                        'model = "o3"\n\n'
                        '[mcp_servers.alpha_keep]\n'
                        'command = "node"\n'
                        'args = ["alpha.js"]\n'
                    )
                else:
                    original = json.dumps(
                        {
                            "theme": "dark",
                            "mcpServers": {
                                "alpha_keep": {"command": "node", "args": ["alpha.js"]},
                            },
                        },
                        indent=2,
                    ) + "\n"
                cfg_path.write_text(original, encoding="utf-8")
                bak_path = cfg_path.with_name(cfg_path.name + ".bak")

                # 1. Default dry-run must write nothing and create no .bak
                dry = init_mod.install_mcp_config(host, repo_root=self.root, home=self.home, apply=False)
                self.assertTrue(dry["dry_run"])
                self.assertFalse(dry["applied"])
                self.assertFalse(dry["backup_created"])
                self.assertEqual(dry["preserved_servers"], ["alpha_keep"])
                self.assertIn("secondbrain", dry["diff"])
                self.assertEqual(cfg_path.read_text(encoding="utf-8"), original)
                self.assertFalse(bak_path.exists())

                # 2. Apply must create .bak (0o600 on POSIX), preserve alpha_keep, and add secondbrain
                app = init_mod.install_mcp_config(host, repo_root=self.root, home=self.home, apply=True)
                self.assertTrue(app["applied"])
                self.assertTrue(app["backup_created"])
                self.assertTrue(bak_path.is_file())
                self.assertEqual(bak_path.read_text(encoding="utf-8"), original)
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE(bak_path.stat().st_mode), 0o600)

                if host == "codex":
                    merged_text = cfg_path.read_text(encoding="utf-8")
                    self.assertIn("# User comment must stay", merged_text)
                    parsed = load_toml_file(cfg_path)
                    self.assertEqual(parsed.get("model"), "o3")
                    self.assertIn("alpha_keep", parsed["mcp_servers"])
                    self.assertIn("secondbrain", parsed["mcp_servers"])
                else:
                    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
                    self.assertEqual(parsed.get("theme"), "dark")
                    self.assertIn("alpha_keep", parsed["mcpServers"])
                    self.assertIn("secondbrain", parsed["mcpServers"])

                # 3. Re-apply updates secondbrain idempotently without duplicating sections
                app2 = init_mod.install_mcp_config(host, repo_root=self.root, home=self.home, apply=True)
                self.assertEqual(app2["preserved_servers"], ["alpha_keep"])
                if host == "codex":
                    self.assertEqual(cfg_path.read_text(encoding="utf-8").count("[mcp_servers.secondbrain]"), 1)

    def test_install_mcp_refuses_corrupt_json(self) -> None:
        bad_cfg = self.base / "bad-mcp.json"
        bad_cfg.write_text("{broken json", encoding="utf-8")
        with self.assertRaises(init_mod.InitError):
            init_mod.install_mcp_config("qwen", repo_root=self.root, config_path=bad_cfg, apply=True)
        self.assertEqual(bad_cfg.read_text(encoding="utf-8"), "{broken json")

    def test_install_mcp_codex_crlf_and_windows_backslashes_parse_cleanly(self) -> None:
        cfg_path = self.base / "codex_win_config.toml"
        original_crlf = (
            b'# User comment must stay\r\n'
            b'model = "o3"\r\n\r\n'
            b'[mcp_servers.alpha_keep]\r\n'
            b'command = "C:\\\\Tools\\\\node.exe"\r\n'
            b'args = ["alpha.js"]\r\n'
        )
        cfg_path.write_bytes(original_crlf)

        win_py = r"C:\Users\alice\AppData\Local\Programs\Python\Python312\python.exe"
        app = init_mod.install_mcp_config(
            "codex",
            repo_root=self.root,
            config_path=cfg_path,
            python_executable=win_py,
            apply=True,
        )
        self.assertTrue(app["applied"])
        raw_after = cfg_path.read_bytes()
        self.assertNotIn(b"\r\r\n", raw_after)
        parsed = load_toml_file(cfg_path)
        self.assertEqual(parsed.get("model"), "o3")
        self.assertIn("alpha_keep", parsed["mcp_servers"])
        sb = parsed["mcp_servers"]["secondbrain"]
        self.assertEqual(sb["command"], win_py)
        self.assertEqual(parsed["mcp_servers"]["alpha_keep"]["command"], r"C:\Tools\node.exe")


class StdioHeadersAndServerWarningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_sandbox_repo(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ensure_utf8_stdio_safe_on_all_streams(self) -> None:
        calls: list[tuple[str, str]] = []

        class GoodStream:
            def reconfigure(self, *, encoding: str, errors: str) -> None:
                calls.append((encoding, errors))

        class BrokenStream:
            def reconfigure(self, *, encoding: str, errors: str) -> None:
                raise ValueError("closed")

        class WrongSigStream:
            def reconfigure(self) -> None:
                return None

        ensure_utf8_stdio([GoodStream(), BrokenStream(), WrongSigStream(), io.StringIO(), None])
        self.assertEqual(calls, [("utf-8", "replace")])

    def test_generic_model_headers_uuid_expansion_and_no_vendor_fallback(self) -> None:
        self.assertFalse(hasattr(views_builder, "_opencode_" + "fallback"))

        env_file = self.root / ".runtime" / "models.env"
        env_file.write_text(
            'SB_MODEL_DEFAULT_BASE=https://api.example.invalid/v1\n'
            'SB_MODEL_DEFAULT_KEY=test-key-001\n'
            'SB_MODEL_DEFAULT_MODEL=demo-model\n'
            'SB_MODEL_DEFAULT_HEADERS=\'{"X-Custom-Session":"ses_{uuid}","X-Tenant":"demo"}\'\n',
            encoding="utf-8",
        )
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("SB_MODEL_", "SB_VIEWS_"))}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            d = models_mod.resolve_tier("default", self.root)
            q = models_mod.resolve_tier("quality", self.root)
            self.assertEqual(d.headers, {"X-Custom-Session": "ses_{uuid}", "X-Tenant": "demo"})
            self.assertEqual(q.headers, {"X-Custom-Session": "ses_{uuid}", "X-Tenant": "demo"})
            pub = json.dumps(d.public())
            self.assertIn("X-Custom-Session", pub)
            self.assertNotIn("test-key-001", pub)
            self.assertNotIn("ses_{uuid}", pub)

            rendered1 = models_mod.render_custom_headers(d.headers)
            rendered2 = models_mod.render_custom_headers(d.headers)
            self.assertTrue(rendered1["X-Custom-Session"].startswith("ses_"))
            self.assertNotIn("{uuid}", rendered1["X-Custom-Session"])
            self.assertNotEqual(rendered1["X-Custom-Session"], rendered2["X-Custom-Session"])

            # Verify views_builder.call_openai_compatible sends the generic custom headers.
            captured_headers: dict[str, str] = {}

            class FakeResp:
                def __enter__(self) -> "FakeResp":
                    return self

                def __exit__(self, *a: object) -> None:
                    return None

                def read(self) -> bytes:
                    return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")

            def fake_urlopen(req: object, timeout: int = 600) -> FakeResp:
                for k, v in req.header_items():  # type: ignore[attr-defined]
                    captured_headers[k.lower()] = v
                return FakeResp()

            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                out = views_builder.call_openai_compatible("sys", "usr", self.root)
            self.assertEqual(out, "ok")
            self.assertTrue(captured_headers.get("x-custom-session", "").startswith("ses_"))
            self.assertEqual(captured_headers.get("x-tenant"), "demo")

        # CRLF injection in custom header values must raise ModelConfigError without leaking secret value.
        with self.assertRaises(models_mod.ModelConfigError) as ctx:
            models_mod.parse_headers_json('{"X-Bad": "secret-val\\r\\nInjected: 1"}', label="SB_MODEL_DEFAULT_HEADERS")
        self.assertNotIn("secret-val", str(ctx.exception))

    def test_http_server_emits_explicit_warnings_on_unauth_and_non_loopback(self) -> None:
        class FakeServer:
            server_address = ("0.0.0.0", 8765)

            def serve_forever(self) -> None:
                raise KeyboardInterrupt

            def server_close(self) -> None:
                return None

        err_buf = io.StringIO()
        out_buf = io.StringIO()
        with mock.patch.object(query_server, "build_server", return_value=FakeServer()), \
             mock.patch("sys.stderr", err_buf), \
             mock.patch("sys.stdout", out_buf):
            rc = query_server.main(["--host", "0.0.0.0", "--allow-unauthenticated"])
        self.assertEqual(rc, 0)
        warnings_text = err_buf.getvalue()
        self.assertIn("WARNING:", warnings_text)
        self.assertIn("--allow-unauthenticated", warnings_text)
        self.assertIn("non-loopback", warnings_text)
        self.assertIn("TLS 443", warnings_text)


class ReleaseAuditAndOssArtifactsTests(unittest.TestCase):
    def test_oss_templates_and_packaging_files_exist(self) -> None:
        for rel in (
            "LICENSE",
            "SECURITY.md",
            "CONTRIBUTING.md",
            "pyproject.toml",
            ".github/CODEOWNERS",
            ".github/workflows/ci.yml",
            "templates/windows/README.md",
            "templates/windows/register_capture_task.ps1",
            "templates/windows/unregister_capture_task.ps1",
            "templates/ci/Dockerfile.cleanroom",
            "scripts/bench.py",
            "scripts/cleanroom_e2e.py",
            "scripts/release_audit.py",
        ):
            self.assertTrue((REPO / rel).is_file(), f"missing OSS file: {rel}")

        examples = json.loads((REPO / "templates" / "plugins" / "host-mcp-examples.json").read_text(encoding="utf-8"))
        self.assertIn("qwen", examples)
        self.assertEqual(examples["qwen"]["mcpServers"]["secondbrain"]["env"]["SB_CALLER"], "qwen")

        pyproj = load_toml_file(REPO / "pyproject.toml")
        self.assertEqual(pyproj["project"]["version"], lever_secondbrain.__version__)
        self.assertEqual(pyproj["project"]["dependencies"], [])
        lic_field = pyproj["project"]["license"]
        lic_val = lic_field.get("text", "") if isinstance(lic_field, dict) else str(lic_field)
        self.assertIn("AGPL-3.0-only", lic_val)
        scripts = pyproj["project"]["scripts"]
        for cmd in ("secondbrain", "secondbrain-init", "secondbrain-mcp", "secondbrain-health", "secondbrain-capture", "secondbrain-recall"):
            self.assertIn(cmd, scripts)

        import hashlib

        lic_bytes = (REPO / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(
            hashlib.sha256(lic_bytes).hexdigest(),
            "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0",
            "LICENSE must match verbatim FSF GNU AGPL-3.0 text",
        )
        lic_text = lic_bytes.decode("utf-8")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", lic_text)
        self.assertIn("Version 3, 19 November 2007", lic_text)

        contrib_text = (REPO / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("AGPL-3.0", contrib_text)
        self.assertIn("Contributor License Grant", contrib_text)
        self.assertIn("unsolicited pull requests adding new core features are not merged directly", contrib_text)
        self.assertIn("secondbrain-adapter-", contrib_text)

        for rel_onboard in ("docs/AGENT_ONBOARDING.md", "docs/zh-CN/AGENT_ONBOARDING.md"):
            onboard_text = (REPO / rel_onboard).read_text(encoding="utf-8")
            self.assertIn("py -3", onboard_text)
            self.assertIn("workbuddy", onboard_text.lower())
            self.assertIn("WindowsApps", onboard_text)
            self.assertIn("PortableGit", onboard_text)
            self.assertIn("POST /mcp", onboard_text)
            self.assertIn("https://github.com/lever-lab/secondbrain.git", onboard_text)
            self.assertIn("https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip", onboard_text)

        for rel_readme in ("README.md", "README.zh-CN.md"):
            rd_text = (REPO / rel_readme).read_text(encoding="utf-8")
            self.assertIn("https://github.com/lever-lab/secondbrain.git", rd_text)

        codeowners_text = (REPO / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
        self.assertIn("@lever-lab/maintainers", codeowners_text)
        self.assertNotIn("@secondbrain-author", codeowners_text)

        # Negative regression guard: active open-source entrypoints must not carry stale Apache-2.0 / BDFL claims
        for rel_active in (
            "pyproject.toml",
            "CONTRIBUTING.md",
            ".github/CODEOWNERS",
            "README.md",
            "README.zh-CN.md",
            "docs/README.md",
            "docs/zh-CN/README.md",
            "docs/AGENT_ONBOARDING.md",
            "docs/zh-CN/AGENT_ONBOARDING.md",
            "docs/ADAPTER_AND_DIY_GUIDE.md",
            "docs/zh-CN/ADAPTER_AND_DIY_GUIDE.md",
        ):
            active_text = (REPO / rel_active).read_text(encoding="utf-8")
            for forbidden in ("Apache-2.0", "Apache Software License", "Apache License", "BDFL"):
                self.assertNotIn(forbidden, active_text, f"stale governance/license term {forbidden!r} in {rel_active}")

    def test_release_audit_passes_on_live_repo(self) -> None:
        rep = audit_mod.run_release_audit(repo_root=REPO, with_tests=False)
        self.assertTrue(rep["ok"], json.dumps(rep, ensure_ascii=False, indent=2))
        self.assertEqual(rep["total_errors"], 0)

    def test_cleanroom_hermetic_env_and_dockerfile_manifest_parity(self) -> None:
        fake_home = REPO / ".runtime" / "fake-home-test"
        poisoned = {
            "PATH": "/usr/bin:/bin",
            "CLAUDE_CONFIG_DIR": "/fake/claude",
            "QWEN_HOME": "/fake/qwen",
            "GEMINI_API_KEY": "secret-gemini",
            "ANTHROPIC_API_KEY": "secret-anthropic",
            "WORKBUDDY_HOME": "/fake/wb",
            "DSH_HOME": "/fake/dsh",
            "SB_MODEL_DEFAULT_KEY": "secret-sb",
            "CODEX_HOME": "/fake/codex",
        }
        with mock.patch.dict(os.environ, poisoned, clear=True):
            clean = cleanroom_mod._clean_env(fake_home)
        self.assertEqual(clean["HOME"], str(fake_home))
        self.assertEqual(clean["USERPROFILE"], str(fake_home))
        self.assertEqual(clean["PYTHONUTF8"], "1")
        self.assertEqual(clean["PATH"], "/usr/bin:/bin")
        for forbidden in (
            "CLAUDE_CONFIG_DIR",
            "QWEN_HOME",
            "GEMINI_API_KEY",
            "ANTHROPIC_API_KEY",
            "WORKBUDDY_HOME",
            "DSH_HOME",
            "SB_MODEL_DEFAULT_KEY",
            "CODEX_HOME",
        ):
            self.assertNotIn(forbidden, clean)

        # Verify Dockerfile.cleanroom COPY entries match cleanroom_e2e manifest 1:1 and all exist.
        dockerfile_text = (REPO / "templates" / "ci" / "Dockerfile.cleanroom").read_text(encoding="utf-8")
        copied_dirs: list[str] = []
        copied_files: list[str] = []
        for line in dockerfile_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("COPY "):
                continue
            tokens = stripped.split()[1:-1]  # strip COPY and destination
            for tok in tokens:
                if tok.endswith("/"):
                    copied_dirs.append(tok.rstrip("/"))
                else:
                    copied_files.append(tok)
        self.assertEqual(tuple(copied_dirs), cleanroom_mod.CLEAN_REPO_DIRS)
        self.assertEqual(tuple(copied_files), cleanroom_mod.CLEAN_REPO_FILES)
        for d in cleanroom_mod.CLEAN_REPO_DIRS:
            self.assertTrue((REPO / d).is_dir(), f"missing cleanroom dir: {d}")
        for f in cleanroom_mod.CLEAN_REPO_FILES:
            self.assertTrue((REPO / f).is_file(), f"missing cleanroom file: {f}")

    def test_release_audit_negative_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            fake_root = Path(tmp_str).resolve()
            (fake_root / "lever_secondbrain").mkdir()
            (fake_root / "scripts").mkdir()
            (fake_root / "docs").mkdir()
            (fake_root / "README.md").write_text("# Root\n", encoding="utf-8")

            # 1. Third-party unguarded import, guarded optional whitelist, and non-UTF-8 Python file
            (fake_root / "lever_secondbrain" / "bad_dep.py").write_text("import requests\n", encoding="utf-8")
            (fake_root / "lever_secondbrain" / "ok_opt.py").write_text(
                "try:\n    import zstandard\nexcept ImportError:\n    zstandard = None\n",
                encoding="utf-8",
            )
            (fake_root / "lever_secondbrain" / "bad_utf8.py").write_bytes(b"\xff\xfe\x00invalid-utf8")
            ast_res = audit_mod._gate_stdlib_only_ast(fake_root)
            self.assertFalse(ast_res["ok"])
            self.assertTrue(any("requests" in e for e in ast_res["errors"]))
            self.assertTrue(any("bad_utf8.py" in e for e in ast_res["errors"]))
            self.assertFalse(any("zstandard" in e for e in ast_res["errors"]))

            # 2. Broken inline link, broken image, broken ref-style link, and valid repo-root /README.md
            (fake_root / "docs" / "broken.md").write_text(
                "Root [ok](/README.md), [missing](does-not-exist.md), ![pic](missing.png), "
                "[r][badref], and ignore `code [fake](nope.md)`.\n\n[badref]: missing-ref.md\n",
                encoding="utf-8",
            )
            link_res = audit_mod._gate_markdown_links(fake_root, ["docs/broken.md"])
            self.assertFalse(link_res["ok"])
            link_joined = "\n".join(link_res["errors"])
            self.assertIn("does-not-exist.md", link_joined)
            self.assertIn("missing.png", link_joined)
            self.assertIn("missing-ref.md", link_joined)
            self.assertNotIn("/README.md", link_joined)
            self.assertNotIn("nope.md", link_joined)

            # 3. Privacy & residue scan catches leaked email, local path, RFC1918/CGNAT/link-local IPs,
            # vendor residue, and CJK in .gitignore
            leaked_email = "realperson" + "@privatecorp.org"
            leaked_path = "/Us" + "ers/realperson/secret.txt"
            leaked_ips = (
                "10." + "0.0.8",
                "172." + "16.5.4",
                "192." + "168.1.42",
                "100." + "64.1.2",
                "169." + "254.1.9",
            )
            vendor_tok = "open" + "code.ai"
            ip_lines = "\n".join(f'IP_{i} = "{ip}"' for i, ip in enumerate(leaked_ips))
            (fake_root / "lever_secondbrain" / "leaks.py").write_text(
                f'A = "{leaked_email}"\nB = "{leaked_path}"\n{ip_lines}\nD = "{vendor_tok}"\n',
                encoding="utf-8",
            )
            (fake_root / ".gitignore").write_text("# \u4e2d\u6587\u6ce8\u91ca\n/vault/\n", encoding="utf-8")
            priv_res = audit_mod._gate_privacy_and_boundaries(fake_root, ["lever_secondbrain/leaks.py", ".gitignore"])
            self.assertFalse(priv_res["ok"])
            joined = "\n".join(priv_res["errors"])
            self.assertIn(leaked_email, joined)
            self.assertIn("/Us" + "ers/realperson/", joined)
            for ip in leaked_ips:
                self.assertIn(ip, joined)
            self.assertIn(vendor_tok, joined)
            self.assertIn(".gitignore", joined)

            # 4. Capability sync must fail loudly if MCP TOOL_DEFINITIONS is empty (no silent fallback)
            from lever_secondbrain.mcp import server as mcp_server
            with mock.patch.object(mcp_server, "TOOL_DEFINITIONS", ()):
                cap_res = audit_mod._gate_capability_doc_sync(REPO)
            self.assertFalse(cap_res["ok"])
            self.assertTrue(any("TOOL_DEFINITIONS" in e for e in cap_res["errors"]))

            # 5. External --root distinct from script repo must read the target root's own registries,
            # not silently inherit the script repo's sys.modules registries.
            ext_root = fake_root / "ext-repo"
            (ext_root / "lever_secondbrain" / "capture").mkdir(parents=True)
            (ext_root / "lever_secondbrain" / "mcp").mkdir(parents=True)
            (ext_root / "lever_secondbrain" / "__init__.py").write_text("", encoding="utf-8")
            (ext_root / "lever_secondbrain" / "capture" / "__init__.py").write_text("", encoding="utf-8")
            (ext_root / "lever_secondbrain" / "capture" / "registry.py").write_text("ADAPTERS = {}\n", encoding="utf-8")
            (ext_root / "lever_secondbrain" / "mcp" / "__init__.py").write_text("", encoding="utf-8")
            (ext_root / "lever_secondbrain" / "mcp" / "server.py").write_text("TOOL_DEFINITIONS = []\n", encoding="utf-8")
            ext_cap = audit_mod._gate_capability_doc_sync(ext_root)
            self.assertFalse(ext_cap["ok"])
            self.assertEqual(ext_cap["adapters_checked"], 0)
            self.assertEqual(ext_cap["mcp_tools_checked"], 0)
            ext_joined = "\n".join(ext_cap["errors"])
            self.assertIn("ADAPTERS", ext_joined)
            self.assertIn("TOOL_DEFINITIONS", ext_joined)

    def test_tick_with_index_still_indexes_written_entries_when_another_source_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            base = Path(tmp_str).resolve()
            root = _make_sandbox_repo(base)
            init_mod.init_workspace(repo_root=root, lang="en")
            good_src = base / "good_logs"
            good_src.mkdir()
            (good_src / "session.jsonl").write_text(
                json.dumps({
                    "timestamp": "2026-12-29T05:00:00+08:00",
                    "role": "user",
                    "content": "Real machine partial-error tick indexing regression check.",
                    "session": "sess-partial-idx",
                }) + "\n",
                encoding="utf-8",
            )
            broken_src = base / "broken_logs"
            broken_src.mkdir()
            (broken_src / "corrupt.jsonl").write_text("{not valid json\n", encoding="utf-8")
            cfg_path = root / ".runtime" / "capture_sources.toml"
            cfg_path.write_text(
                f'machine_id = "test-box"\n\n'
                f'[[source]]\nadapter = "dialogue"\nsrc = {json.dumps(str(good_src))}\nsource = "good"\n\n'
                f'[[source]]\nadapter = "unknown_broken_adapter"\nsrc = {json.dumps(str(broken_src))}\nsource = "broken"\n',
                encoding="utf-8",
            )
            code, rep = capture_cli.run_tick(config_path=cfg_path, repo_root=root, with_index=True)
            self.assertEqual(code, 1)
            self.assertEqual(rep["written"], 1)
            self.assertGreaterEqual(rep["errors_count"], 1)
            fts_info = rep.get("fts_index") or {}
            self.assertTrue(fts_info.get("ran"), f"expected FTS5 index to run despite partial error: {rep}")
            self.assertTrue(fts_info.get("ok"), f"expected FTS5 index ok: {fts_info}")
            self.assertGreaterEqual(fts_info.get("total_entries", 0), 1)

    def test_mcp_server_module_launch_has_no_runpy_runtime_warning(self) -> None:
        import subprocess
        import lever_secondbrain.mcp as mcp_pkg

        # Backward compatibility of lazy package exports
        self.assertTrue(hasattr(mcp_pkg, "SecondBrainMCPServer"))
        self.assertTrue(hasattr(mcp_pkg, "TOOL_DEFINITIONS"))
        self.assertTrue(callable(mcp_pkg.main))

        with tempfile.TemporaryDirectory() as tmp_str:
            base = Path(tmp_str).resolve()
            root = _make_sandbox_repo(base)
            init_mod.init_workspace(repo_root=root, lang="en")
            init_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
            }) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(root)],
                cwd=REPO,
                input=init_req,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("RuntimeWarning", proc.stderr)
            self.assertNotIn("found in sys.modules", proc.stderr)

    def test_install_mcp_redacts_third_party_secrets_in_preview_and_preserves_initial_bak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            base = Path(tmp_str).resolve()
            root = _make_sandbox_repo(base)
            init_mod.init_workspace(repo_root=root, lang="en")
            secret_val = "SYNTHETIC_THIRD_PARTY_SECRET_XYZ987"
            cfg_file = base / "cursor_mcp.json"
            original_payload = {
                "mcpServers": {
                    "other_srv": {
                        "command": "node",
                        "args": ["srv.js"],
                        "env": {"API_KEY": secret_val, "CUSTOM_VAR": "NON_SECRET_ENV_VAL"},
                        "headers": {"Authorization": "Bearer SYNTHETIC_HDR_TOK_456"},
                        "credentials": {"value": "SYNTHETIC_NESTED_CRED_111"},
                        "api_key": 987654321,
                    }
                }
            }
            orig_raw = json.dumps(original_payload, indent=2) + "\n"
            cfg_file.write_text(orig_raw, encoding="utf-8")

            # 1. Dry-run preview must redact third-party secrets (including nested & non-string) in diff & merged_content
            dry = init_mod.install_mcp_config("cursor", repo_root=root, config_path=cfg_file, apply=False)
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["preview_redacted"])
            for leaked in (secret_val, "SYNTHETIC_HDR_TOK_456", "SYNTHETIC_NESTED_CRED_111", "987654321"):
                self.assertNotIn(leaked, dry["diff"])
                self.assertNotIn(leaked, dry["merged_content"])
            self.assertIn("<redacted>", dry["merged_content"])

            # 2. First --apply writes exact untouched secrets on disk and creates initial .bak
            app1 = init_mod.install_mcp_config("cursor", repo_root=root, config_path=cfg_file, apply=True)
            self.assertTrue(app1["applied"])
            self.assertTrue(app1["backup_created"])
            first_bak = cfg_file.with_name(cfg_file.name + ".bak")
            self.assertEqual(Path(app1["backup_path"]), first_bak)
            self.assertEqual(first_bak.read_text(encoding="utf-8"), orig_raw)
            disk_after_1 = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(disk_after_1["mcpServers"]["other_srv"]["env"]["API_KEY"], secret_val)
            self.assertIn("secondbrain", disk_after_1["mcpServers"])

            # 3. Second --apply after modification must NEVER overwrite initial .bak
            disk_after_1["mcpServers"]["extra_srv"] = {"command": "echo", "args": ["hi"]}
            cfg_file.write_text(json.dumps(disk_after_1, indent=2) + "\n", encoding="utf-8")
            app2 = init_mod.install_mcp_config("cursor", repo_root=root, config_path=cfg_file, apply=True)
            self.assertTrue(app2["applied"])
            self.assertTrue(app2["backup_created"])
            second_bak = Path(app2["backup_path"])
            self.assertNotEqual(second_bak, first_bak)
            self.assertTrue(second_bak.is_file())
            # Initial .bak still matches pre-SecondBrain original!
            self.assertEqual(first_bak.read_text(encoding="utf-8"), orig_raw)

            # 4. Codex TOML preview redaction (including `#` inside quotes, array values,
            # inline env tables with `#`, and `secondbrain*`-prefixed third-party server names)
            toml_cfg = base / "codex_config.toml"
            toml_secret = "SYNTHETIC_CODEX_TOK_321"
            hash_secret = "SYNTHETIC_HASH#SECRET_654"
            arr_secret = "SYNTHETIC_ARR_TOK_999"
            inline_secret = "SYNTHETIC_INLINE#VAL_888"
            prefix_srv_secret = "SYNTHETIC_SB_REMOTE_CUSTOM_777"
            dotted_env_secret = "SYNTHETIC_DOTTED_ENV_555"
            toml_cfg.write_text(
                '[mcp_servers.other]\ncommand = "node"\n'
                f'TOKEN_LIST = ["{arr_secret}", "second_tok"]\n\n'
                f'[mcp_servers.other.env]\nOPENAI_API_KEY = "{toml_secret}"\n'
                f'HASHED_KEY = "{hash_secret}" # trailing comment\n\n'
                '[mcp_servers.inline_srv]\ncommand = "node"\n'
                f'env = {{ INLINE_K = "{inline_secret}" }}\n\n'
                '[mcp_servers.dotted_srv]\ncommand = "node"\n'
                f'env.DOTTED_CUSTOM = "{dotted_env_secret}"\n\n'
                '[mcp_servers.secondbrain-remote]\ncommand = "node"\n\n'
                f'[mcp_servers.secondbrain-remote.env]\nCUSTOM_HUB_VAL = "{prefix_srv_secret}"\n',
                encoding="utf-8",
            )
            codex_dry = init_mod.install_mcp_config("codex", repo_root=root, config_path=toml_cfg, apply=False)
            for s in (toml_secret, hash_secret, arr_secret, inline_secret, prefix_srv_secret, dotted_env_secret):
                self.assertNotIn(s, codex_dry["diff"], f"secret leaked in diff: {s}")
                self.assertNotIn(s, codex_dry["merged_content"], f"secret leaked in merged_content: {s}")
            self.assertIn("<redacted>", codex_dry["merged_content"])
            init_mod.install_mcp_config("codex", repo_root=root, config_path=toml_cfg, apply=True)
            disk_toml = toml_cfg.read_text(encoding="utf-8")
            for s in (toml_secret, hash_secret, arr_secret, inline_secret, prefix_srv_secret, dotted_env_secret):
                self.assertIn(s, disk_toml, f"disk secret damaged on apply: {s}")

    def test_http_v1_endpoints_reject_origin_and_redact_session_id_in_logs(self) -> None:
        import urllib.error
        import urllib.request
        import threading

        with tempfile.TemporaryDirectory() as tmp_str:
            base = Path(tmp_str).resolve()
            root = _make_sandbox_repo(base)
            init_mod.init_workspace(repo_root=root, lang="en")
            srv = query_server.build_server(
                host="127.0.0.1",
                port=0,
                token="read-tok-o26",
                ingest_token="ingest-tok-o26",
                enable_ingest=True,
                repo_root=root,
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            err_buf = io.StringIO()
            try:
                with mock.patch.object(sys, "stderr", err_buf):
                    # 1. GET /v1/recall with Origin header must return 403 forbidden_origin
                    req_get = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/recall?q=test",
                        headers={"Origin": "http://evil.example", "Authorization": "Bearer read-tok-o26"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_g:
                        urllib.request.urlopen(req_get, timeout=5)
                    self.assertEqual(ctx_g.exception.code, 403)
                    self.assertIn("forbidden_origin", ctx_g.exception.read().decode("utf-8"))

                    # 2. POST /v1/capture with Origin header must return 403 forbidden_origin
                    req_post = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/capture",
                        data=json.dumps({"kind": "thought", "text": "hi"}).encode("utf-8"),
                        headers={
                            "Origin": "http://evil.example",
                            "Authorization": "Bearer ingest-tok-o26",
                            "Content-Type": "application/json",
                        },
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_p:
                        urllib.request.urlopen(req_post, timeout=5)
                    self.assertEqual(ctx_p.exception.code, 403)

                    # 2b. Empty, whitespace-only, and "null" Origin headers must ALL return 403 forbidden_origin
                    import http.client

                    for bad_origin in ("", "   ", "null"):
                        for method, path, hdrs, body in (
                            ("GET", "/v1/sessions", {"Origin": bad_origin, "Authorization": "Bearer read-tok-o26"}, None),
                            ("GET", "/v1/recall?q=test", {"Origin": bad_origin, "Authorization": "Bearer read-tok-o26"}, None),
                            (
                                "POST",
                                "/v1/capture",
                                {
                                    "Origin": bad_origin,
                                    "Authorization": "Bearer ingest-tok-o26",
                                    "Content-Type": "application/json",
                                },
                                json.dumps({"kind": "thought", "text": "hi"}).encode("utf-8"),
                            ),
                            (
                                "POST",
                                "/mcp",
                                {
                                    "Origin": bad_origin,
                                    "Authorization": "Bearer read-tok-o26",
                                    "Content-Type": "application/json",
                                },
                                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
                            ),
                            ("DELETE", "/v1/brief", {"Origin": bad_origin, "Authorization": "Bearer read-tok-o26"}, None),
                        ):
                            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                            try:
                                conn.request(method, path, body=body, headers=hdrs)
                                resp_raw = conn.getresponse()
                                payload_raw = resp_raw.read().decode("utf-8")
                            finally:
                                conn.close()
                            self.assertEqual(
                                resp_raw.status,
                                403,
                                f"expected 403 for {method} {path} with Origin={bad_origin!r}, got {resp_raw.status}",
                            )
                            self.assertEqual(resp_raw.getheader("Cache-Control"), "no-store")
                            self.assertEqual(json.loads(payload_raw), {"error": "forbidden_origin"})

                    # 3. GET /v1/session/<sid> without Origin succeeds and redacts sid in stderr access log
                    req_sess = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/session/UNIQUEPATHSESSION777",
                        headers={"Authorization": "Bearer read-tok-o26"},
                    )
                    with urllib.request.urlopen(req_sess, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                    req_sessions = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/sessions",
                        headers={"Authorization": "Bearer read-tok-o26"},
                    )
                    with urllib.request.urlopen(req_sessions, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=5)
            logs = err_buf.getvalue()
            self.assertNotIn("UNIQUEPATHSESSION777", logs)
            self.assertIn("/v1/session/<id>", logs)
            self.assertIn("/v1/sessions", logs)

    def test_custom_pii_patterns_local_toml_redacts_and_blocks_without_hardcoded_profession_rules(self) -> None:
        from lever_secondbrain.assets import registry as assets_reg
        from lever_secondbrain.capture.adapters.platforms import markdown_archive as ma_mod
        from lever_secondbrain.runtime import privacy as priv_mod

        # Built-in public PII_PATTERNS must stay strictly domain-neutral (generic PII kinds only)
        builtin_kinds = {k for k, _ in priv_mod.PII_PATTERNS}
        self.assertEqual(builtin_kinds, {"phone", "id_number", "email", "bank_card", "secret"})

        with tempfile.TemporaryDirectory() as tmp_str:
            base = Path(tmp_str).resolve()
            root = _make_sandbox_repo(base)
            init_mod.init_workspace(repo_root=root, lang="en")
            sample_text = "Review DOCKET-987654 before Friday."
            self.assertEqual(priv_mod.sensitive_kinds(sample_text, root), [])
            self.assertEqual(priv_mod.redact(sample_text, root), sample_text)

            # Configure local gitignored custom PII rule
            cfg = priv_mod.custom_pii_config_path(root)
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(
                '[[pattern]]\n'
                'kind = "custom_docket_id"\n'
                'regex = "DOCKET-[0-9]{4,}"\n'
                'ignore_case = true\n'
                'block_asset_admission = true\n'
                'block_markdown_archive = true\n',
                encoding="utf-8",
            )
            self.assertEqual(priv_mod.sensitive_kinds(sample_text, root), ["custom_docket_id"])
            self.assertEqual(priv_mod.redact(sample_text, root), "Review [redacted] before Friday.")

            # Asset admission must automatically block custom_docket_id
            ext_mount = base / "ext_assets"
            ext_mount.mkdir()
            secret_doc = ext_mount / "brief.md"
            secret_doc.write_text(sample_text + "\n", encoding="utf-8")
            (root / ".runtime" / "assets_mounts.toml").write_text(
                f'[mounts.work]\nroot = {json.dumps(str(ext_mount))}\nmode = "readonly"\n',
                encoding="utf-8",
            )
            with self.assertRaises(assets_reg.AssetError) as a_ctx:
                assets_reg.register_asset(
                    repo_root=root,
                    title="Docket Brief",
                    category="docs",
                    uri="asset://work/brief.md",
                    status="working",
                )
            self.assertIn("custom_docket_id", str(a_ctx.exception))

            # markdown_archive must automatically block custom_docket_id when repo_root is passed
            arch = base / "arch"
            (arch / "notes").mkdir(parents=True)
            (arch / "notes" / "2026-05-01-case.md").write_text(
                "---\ncreated_at: 2026-05-01\n---\n" + sample_text + "\n",
                encoding="utf-8",
            )
            parsed, summary = ma_mod.MarkdownArchiveAdapter().parse_batch(arch, repo_root=root)
            self.assertEqual(len(parsed.entries), 0)
            self.assertEqual(summary["skipped_by_reason"].get("pii:custom_docket_id"), 1)

            # Atomic same-size A -> B -> A replacement must reflect exact parsed bytes with zero cache skew
            cfg_a = (
                '[[pattern]]\n'
                'kind = "custom_code_a"\n'
                'regex = "ALPHA-[0-9]{4}"\n'
            )
            cfg_b = (
                '[[pattern]]\n'
                'kind = "custom_code_b"\n'
                'regex = "BRAVO-[0-9]{4}"\n'
            )
            self.assertEqual(len(cfg_a), len(cfg_b))
            for text_cfg, expected_hit, expected_miss in (
                (cfg_a, "ALPHA-1234", "BRAVO-1234"),
                (cfg_b, "BRAVO-1234", "ALPHA-1234"),
                (cfg_a, "ALPHA-1234", "BRAVO-1234"),
            ):
                tmp_cfg = cfg.with_name(cfg.name + ".tmp")
                tmp_cfg.write_text(text_cfg, encoding="utf-8")
                os.replace(tmp_cfg, cfg)
                self.assertEqual(priv_mod.redact(f"id {expected_hit}", root), "id [redacted]")
                self.assertEqual(priv_mod.redact(f"id {expected_miss}", root), f"id {expected_miss}")

            # Boundary guard loads domain/personal markers from gitignored .runtime/personal-markers.txt
            # without hardcoding personal profession vocabularies in the public repository.
            from lever_secondbrain.tests import check_boundaries as cb_mod
            self.assertFalse(hasattr(cb_mod, "FORBIDDEN_PROFESSION_TOKENS"))
            self.assertFalse(hasattr(cb_mod, "FORBIDDEN_TEMPLATE_SEGMENTS"))
            marker_file = root / ".runtime" / "personal-markers.txt"
            marker_file.parent.mkdir(parents=True, exist_ok=True)
            marker_file.write_text("# local marker\nSYNTHETIC_DOMAIN_SEG\n", encoding="utf-8")
            self.assertIn("SYNTHETIC_DOMAIN_SEG", cb_mod.load_markers(root))
            tpl_bad = root / "templates" / "vault" / "SYNTHETIC_DOMAIN_SEG"
            tpl_bad.mkdir(parents=True, exist_ok=True)
            (tpl_bad / "note.md").write_text("neutral text\n", encoding="utf-8")
            tpl_errs = cb_mod.check_template_vault(root)
            self.assertTrue(any("SYNTHETIC_DOMAIN_SEG" in e for e in tpl_errs), tpl_errs)

            # Malformed custom regex must fail closed (raise ValueError, never silently skip)
            cfg.write_text(
                '[[pattern]]\nkind = "broken_pat"\nregex = "[unclosed"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                priv_mod.load_custom_pii_rules(root)


class CrossPlatformSchedulerAndHttpHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_sandbox_repo(self.base)
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_macos_scheduler_dry_run_apply_protect_unrelated_and_uninstall(self) -> None:
        import plistlib
        import subprocess

        plist_path = self.home / "Library" / "LaunchAgents" / f"{init_mod.MACOS_LAUNCHD_LABEL}.plist"
        unrelated = self.home / "Library" / "LaunchAgents" / "com.example.other.plist"
        unrelated.parent.mkdir(parents=True, exist_ok=True)
        unrelated.write_text("<plist><dict><key>Label</key><string>com.example.other</string></dict></plist>\n", encoding="utf-8")

        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(init_mod.subprocess, "run", side_effect=fake_run):
            # Dry-run writes nothing and calls no launchctl
            dry = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=False,
                python_executable="/opt/py/bin/python3",
                home=self.home,
                os_name="Darwin",
            )
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["dry_run"])
            self.assertFalse(dry["applied"])
            self.assertEqual(dry["interval_minutes"], 2)
            self.assertFalse(plist_path.exists())
            self.assertEqual(calls, [])

            # Apply writes valid XML plist and loads via launchctl without touching unrelated plist
            app = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=True,
                python_executable="/opt/py/bin/python3",
                home=self.home,
                os_name="Darwin",
            )
            self.assertTrue(app["ok"])
            self.assertTrue(app["applied"])
            self.assertTrue(app["loaded"])
            self.assertTrue(plist_path.is_file())
            parsed = plistlib.loads(plist_path.read_bytes())
            self.assertEqual(parsed["Label"], init_mod.MACOS_LAUNCHD_LABEL)
            self.assertEqual(parsed["StartInterval"], 120)
            self.assertEqual(parsed["WorkingDirectory"], str(self.root))
            self.assertEqual(parsed["ProgramArguments"][0], "/opt/py/bin/python3")
            self.assertIn("lever_secondbrain.capture.cli", parsed["ProgramArguments"])
            self.assertIn("--with-index", parsed["ProgramArguments"])
            self.assertTrue(any("bootstrap" in c for c in calls))
            self.assertTrue(unrelated.is_file())

            # Uninstall dry-run preserves file
            calls.clear()
            u_dry = init_mod.uninstall_scheduler(
                repo_root=self.root,
                apply=False,
                home=self.home,
                os_name="Darwin",
            )
            self.assertTrue(u_dry["ok"])
            self.assertFalse(u_dry["removed"])
            self.assertTrue(plist_path.is_file())
            self.assertEqual(calls, [])

            # Uninstall apply fails closed and retains plist if both bootout and unload return real errors
            calls.clear()

            def failing_unload(cmd, **kwargs):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Operation not permitted")

            with mock.patch.object(init_mod.subprocess, "run", side_effect=failing_unload):
                with self.assertRaises(init_mod.InitError):
                    init_mod.uninstall_scheduler(
                        repo_root=self.root,
                        apply=True,
                        home=self.home,
                        os_name="Darwin",
                    )
            self.assertTrue(plist_path.is_file(), "plist must be retained when unload fails")
            self.assertTrue(any("bootout" in c for c in calls) and any("unload" in c for c in calls))

            # Uninstall apply unloads and removes managed plist, leaving unrelated plist untouched
            calls.clear()
            u_app = init_mod.uninstall_scheduler(
                repo_root=self.root,
                apply=True,
                home=self.home,
                os_name="Darwin",
            )
            self.assertTrue(u_app["ok"])
            self.assertTrue(u_app["removed"])
            self.assertFalse(plist_path.exists())
            self.assertTrue(unrelated.is_file())
            self.assertTrue(any("bootout" in c for c in calls))

            # Refuse to overwrite an unrelated plist occupying the managed path
            plist_path.write_bytes(plistlib.dumps({"Label": "com.other.unrelated", "ProgramArguments": ["/bin/echo"]}))
            with self.assertRaises(init_mod.InitError):
                init_mod.install_scheduler(
                    repo_root=self.root,
                    interval_minutes=2,
                    apply=True,
                    home=self.home,
                    os_name="Darwin",
                )
            with self.assertRaises(init_mod.InitError):
                init_mod.uninstall_scheduler(
                    repo_root=self.root,
                    apply=True,
                    home=self.home,
                    os_name="Darwin",
                )

    def test_linux_crontab_lossless_merge_idempotent_update_and_clean_uninstall(self) -> None:
        import subprocess

        crontab_state = {"text": "MAILTO=admin@example.invalid\n0 3 * * * /usr/local/bin/other-job\n"}

        def fake_run(cmd, **kwargs):
            if cmd == ["crontab", "-l"]:
                if not crontab_state["text"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no crontab for user")
                return subprocess.CompletedProcess(cmd, 0, stdout=crontab_state["text"], stderr="")
            if cmd == ["crontab", "-"]:
                crontab_state["text"] = kwargs.get("input", "")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected cmd: {cmd}")

        with mock.patch.object(init_mod.subprocess, "run", side_effect=fake_run):
            # Dry-run does not mutate crontab
            before = crontab_state["text"]
            dry = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=False,
                python_executable="/usr/bin/python3",
                home=self.home,
                os_name="Linux",
            )
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["dry_run"])
            self.assertEqual(crontab_state["text"], before)
            self.assertIn(init_mod.CRON_BLOCK_BEGIN, dry["rendered"])
            self.assertIn("*/2 * * * *", dry["rendered"])
            self.assertIn(init_mod.CRON_BLOCK_END, dry["rendered"])

            # Apply appends block while preserving existing jobs
            app = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=True,
                python_executable="/usr/bin/python3",
                home=self.home,
                os_name="Linux",
            )
            self.assertTrue(app["applied"])
            self.assertIn("0 3 * * * /usr/local/bin/other-job", crontab_state["text"])
            self.assertIn(init_mod.CRON_BLOCK_BEGIN, crontab_state["text"])
            self.assertIn("*/2 * * * *", crontab_state["text"])

            # Second apply updates in-place with zero duplicate blocks
            app2 = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=5,
                apply=True,
                python_executable="/usr/bin/python3",
                home=self.home,
                os_name="Linux",
            )
            self.assertTrue(app2["replaced_existing_block"])
            self.assertEqual(crontab_state["text"].count(init_mod.CRON_BLOCK_BEGIN), 1)
            self.assertIn("*/5 * * * *", crontab_state["text"])
            self.assertNotIn("*/2 * * * *", crontab_state["text"])

            # Uninstall cleanly removes only the marked block
            u_app = init_mod.uninstall_scheduler(
                repo_root=self.root,
                apply=True,
                home=self.home,
                os_name="Linux",
            )
            self.assertTrue(u_app["removed"])
            self.assertNotIn(init_mod.CRON_BLOCK_BEGIN, crontab_state["text"])
            self.assertIn("0 3 * * * /usr/local/bin/other-job", crontab_state["text"])

            # Concurrent external crontab modification between read and CAS write must be rejected
            read_count = {"n": 0}
            write_attempted = {"called": False}

            def concurrent_run(cmd, **kwargs):
                if cmd == ["crontab", "-l"]:
                    read_count["n"] += 1
                    if read_count["n"] == 1:
                        return subprocess.CompletedProcess(cmd, 0, stdout="0 3 * * * /usr/local/bin/other-job\n", stderr="")
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout="0 3 * * * /usr/local/bin/other-job\n15 4 * * * /usr/local/bin/new-concurrent-job\n",
                        stderr="",
                    )
                if cmd == ["crontab", "-"]:
                    write_attempted["called"] = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            with mock.patch.object(init_mod.subprocess, "run", side_effect=concurrent_run):
                with self.assertRaises(init_mod.InitError):
                    init_mod.install_scheduler(repo_root=self.root, apply=True, os_name="Linux")
            self.assertFalse(write_attempted["called"], "stale crontab snapshot must never be written")

            # Malformed half-marker crontab is refused without corruption
            crontab_state["text"] = f"{init_mod.CRON_BLOCK_BEGIN}\n*/2 * * * * echo broken\n"
            with self.assertRaises(init_mod.InitError):
                init_mod.install_scheduler(repo_root=self.root, apply=True, os_name="Linux")

    def test_windows_scheduler_dry_run_preview_and_apply_powershell_dispatch(self) -> None:
        import subprocess

        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="Registered scheduled task", stderr="")

        with mock.patch.object(init_mod.subprocess, "run", side_effect=fake_run):
            dry = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=False,
                python_executable=r"C:\Python312\python.exe",
                home=self.home,
                os_name="Windows",
            )
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["backend"], "scheduled_task")
            self.assertEqual(calls, [])
            self.assertTrue(dry["script_path"].endswith("register_capture_task.ps1"))
            self.assertIn("-IntervalMinutes", dry["command"])
            self.assertIn("2", dry["command"])

            app = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=True,
                python_executable=r"C:\Python312\python.exe",
                home=self.home,
                os_name="Windows",
            )
            self.assertTrue(app["applied"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(any("register_capture_task.ps1" in part for part in calls[0]))

            calls.clear()
            u_dry = init_mod.uninstall_scheduler(repo_root=self.root, apply=False, home=self.home, os_name="Windows")
            self.assertTrue(u_dry["dry_run"])
            self.assertEqual(calls, [])
            self.assertTrue(u_dry["script_path"].endswith("unregister_capture_task.ps1"))

            u_app = init_mod.uninstall_scheduler(repo_root=self.root, apply=True, home=self.home, os_name="Windows")
            self.assertTrue(u_app["removed"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(any("unregister_capture_task.ps1" in part for part in calls[0]))

        # Invalid interval or conflicting CLI flags must fail cleanly
        with self.assertRaises(init_mod.InitError):
            init_mod.install_scheduler(repo_root=self.root, interval_minutes=0, os_name="Linux")
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            rc = init_mod.main(["--root", str(self.root), "--install-scheduler", "--uninstall-scheduler", "--json"])
        self.assertEqual(rc, 2)

    def test_health_origin_block_and_http_limit_oom_caps(self) -> None:
        import http.client
        import threading
        import urllib.request
        from lever_secondbrain.recall import service as recall_service

        init_mod.init_workspace(repo_root=self.root, lang="en")
        srv = query_server.build_server(
            host="127.0.0.1",
            port=0,
            token="read-tok-cap",
            repo_root=self.root,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. GET /health without Origin succeeds
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read().decode("utf-8")), {"ok": True, "read_only": True})

            # 2. GET /health with ANY Origin (external, empty, whitespace, null) returns 403 forbidden_origin
            for bad_origin in ("https://evil.example", "", "   ", "null"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/health", headers={"Origin": bad_origin})
                    resp_raw = conn.getresponse()
                    body = json.loads(resp_raw.read().decode("utf-8"))
                finally:
                    conn.close()
                self.assertEqual(resp_raw.status, 403, f"/health must reject Origin={bad_origin!r}")
                self.assertEqual(resp_raw.getheader("Cache-Control"), "no-store")
                self.assertEqual(body, {"error": "forbidden_origin"})

            # 3. Oversized limits on /v1/query, /v1/recall, and /v1/preflight are clamped to hard OOM caps
            captured_query_limits: list[int] = []
            orig_query_entries = query_server.query_entries

            def spy_query_entries(*args, **kwargs):
                captured_query_limits.append(int(kwargs["limit"]))
                return orig_query_entries(*args, **kwargs)

            captured_recall_limits: list[tuple[int, int]] = []
            orig_recall = recall_service.recall

            def spy_recall(*args, **kwargs):
                captured_recall_limits.append((int(kwargs["limit_per_layer"]), int(kwargs["memory_limit"])))
                return orig_recall(*args, **kwargs)

            captured_preflight_limits: list[int] = []
            orig_preflight = recall_service.preflight

            def spy_preflight(*args, **kwargs):
                captured_preflight_limits.append(int(kwargs["limit"]))
                return orig_preflight(*args, **kwargs)

            with mock.patch.object(query_server, "query_entries", side_effect=spy_query_entries):
                with mock.patch.object(recall_service, "recall", side_effect=spy_recall):
                    with mock.patch.object(recall_service, "preflight", side_effect=spy_preflight):
                        for path in (
                            "/v1/query?limit=999999",
                            "/v1/recall?q=test&limit_per_layer=999999&memory_limit=999999",
                            "/v1/preflight?target=deploy&limit=999999",
                        ):
                            req = urllib.request.Request(
                                f"http://127.0.0.1:{port}{path}",
                                headers={"Authorization": "Bearer read-tok-cap"},
                            )
                            with urllib.request.urlopen(req, timeout=5) as resp:
                                self.assertEqual(resp.status, 200)

            self.assertEqual(captured_query_limits, [query_server.MAX_QUERY_LIMIT])
            self.assertEqual(
                captured_recall_limits,
                [(query_server.MAX_RECALL_LIMIT_PER_LAYER, query_server.MAX_RECALL_MEMORY_LIMIT)],
            )
            self.assertEqual(captured_preflight_limits, [query_server.MAX_PREFLIGHT_LIMIT])

            # 4. /v1/query?limit=0 and negative limit=-1 return empty results without scanning unboundedly;
            #    /v1/recall and /v1/preflight reject non-positive limits with 400
            for nonpos_path in ("/v1/query?limit=0", "/v1/query?limit=-1"):
                req0 = urllib.request.Request(
                    f"http://127.0.0.1:{port}{nonpos_path}",
                    headers={"Authorization": "Bearer read-tok-cap"},
                )
                with urllib.request.urlopen(req0, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(json.loads(resp.read().decode("utf-8")), {"results": []})
            for bad_path in (
                "/v1/recall?q=test&limit_per_layer=0",
                "/v1/recall?q=test&memory_limit=-1",
                "/v1/preflight?target=deploy&limit=0",
                "/v1/preflight?target=deploy&limit=-1",
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", bad_path, headers={"Authorization": "Bearer read-tok-cap"})
                    resp_bad = conn.getresponse()
                    resp_bad.read()
                finally:
                    conn.close()
                self.assertEqual(resp_bad.status, 400, f"expected 400 for {bad_path}")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=5)

    def test_linux_missing_crontab_dry_run_previews_gracefully_and_apply_fails(self) -> None:
        with mock.patch("lever_secondbrain.runtime.init.subprocess.run", side_effect=FileNotFoundError("crontab")):
            dry = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=False,
                os_name="linux",
            )
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["dry_run"])
            self.assertFalse(dry["applied"])
            self.assertFalse(dry["crontab_available"])
            self.assertIn("crontab binary not found", dry["warning"])
            self.assertIn(init_mod.CRON_BLOCK_BEGIN, dry["rendered"])
            self.assertIn("*/2 * * * *", dry["diff"])

            dry_un = init_mod.uninstall_scheduler(
                repo_root=self.root,
                apply=False,
                os_name="linux",
            )
            self.assertTrue(dry_un["ok"])
            self.assertFalse(dry_un["crontab_available"])
            self.assertFalse(dry_un["found"])
            self.assertIn("crontab binary not found", dry_un["warning"])

            with self.assertRaises(init_mod.InitError):
                init_mod.install_scheduler(
                    repo_root=self.root,
                    interval_minutes=2,
                    apply=True,
                    os_name="linux",
                )

    def test_python_executable_normalizes_dotdot_without_dereferencing_venv_symlink(self) -> None:
        venv_bin = self.base / "fake_venv" / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        venv_py = venv_bin / "python3"
        try:
            venv_py.symlink_to(sys.executable)
        except OSError:
            self.skipTest("symlinks unavailable in this environment")

        dotdot_py = str(self.base / "fake_venv" / "nested" / ".." / "bin" / "python3")
        with mock.patch.object(init_mod.sys, "executable", dotdot_py):
            init_rep = init_mod.init_workspace(repo_root=self.root, home=self.home)
            expected = os.path.abspath(dotdot_py)
            self.assertNotIn("..", init_rep["python_executable"])
            self.assertEqual(init_rep["python_executable"], expected)
            self.assertTrue(init_rep["python_executable"].endswith(os.path.join("fake_venv", "bin", "python3")))

            entry = init_mod.build_mcp_server_entry("codex", repo_root=self.root, home=self.home)
            self.assertEqual(entry["command"], expected)
            self.assertNotIn("..", entry["command"])

        # Cross-platform normalization: preserve POSIX paths on Windows and drive paths on POSIX
        with mock.patch.object(init_mod.os, "name", "nt"):
            self.assertEqual(
                init_mod._normalize_python_executable("/opt/py/sub/../bin/python3"),
                "/opt/py/bin/python3",
            )
        with mock.patch.object(init_mod.os, "name", "posix"):
            self.assertEqual(
                init_mod._normalize_python_executable(r"C:\venv\sub\..\python.exe"),
                r"C:\venv\python.exe",
            )

    def test_tick_config_missing_emits_friendly_hint(self) -> None:
        from lever_secondbrain.capture import cli as cap_cli

        code, rep = cap_cli.run_tick(repo_root=self.root)
        self.assertEqual(code, 2)
        self.assertEqual(rep["status"], "config_missing")
        self.assertIn("discover --write-config", rep.get("hint", ""))
        self.assertIn("--demo", rep.get("hint", ""))


if __name__ == "__main__":
    unittest.main()
