#!/usr/bin/env python3
"""Unit tests for M1: TOML fallback parser, quote-aware Codex merger, unified root resolution,
launchd v0.1.0 upgrade, upper_index read locks, Windows PS1 check, and shell scripts.

All fixtures are synthetic, pure ASCII (or escaped), and fully anonymized.
"""

from __future__ import annotations

import json
import math
import os
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import discover as discover_mod
from lever_secondbrain.capture import writer as writer_mod
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import config as config_mod
from lever_secondbrain.runtime import init as init_mod
from lever_secondbrain.runtime import models as models_mod
from lever_secondbrain.runtime import paths as paths_mod
from lever_secondbrain.runtime import toml_compat
from lever_secondbrain.runtime.filelock import lock_file, try_lock_exclusive, unlock_file
from lever_secondbrain.views import builder as views_builder

REPO = Path(__file__).resolve().parents[2]


def _restore_perms(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        try:
            os.chmod(dirpath, 0o755)
        except OSError:
            pass
        for name in filenames:
            try:
                os.chmod(Path(dirpath) / name, 0o644)
            except OSError:
                pass


class TomlFallbackParserTests(unittest.TestCase):
    def test_quoted_headers_dotted_keys_multiline_arrays_inline_tables_and_booleans(self) -> None:
        sample = (
            '# Top-level comment\n'
            'title = "SecondBrain"\n'
            'flags = [true, false, true] # inline array comment\n'
            'a.b."c.d" = 42\n'
            'hex_num = 0xdead_beef\n'
            'oct_num = 0o755\n'
            'bin_num = 0b1010_0101\n'
            'neg_int = -1_000\n'
            'sci_float = -1.25e+2\n'
            'inf_val = inf\n'
            'neg_inf = -inf\n'
            'nan_val = nan\n'
            'escaped = "line1\\nline2\\t\\u0041\\U0001F600\\"\\\\"\n'
            "literal = 'C:\\Users\\demo\\file.txt'\n"
            'multi_basic = """\r\n'
            'hello # not a comment\r\n'
            'line \\\r\n'
            '   joined\r\n'
            '"""\n'
            "multi_lit = '''\r\n"
            "raw # also not a comment\r\n"
            "\\n stays literal\r\n"
            "'''\n"
            'multi_arr = [\n'
            '  "one", # first item\n'
            '  true,\n'
            '  false,\n'
            '  [1, 2,],\n'
            '  { k = "v", nested = { x = [10, 20] } },\n'
            ']\n\n'
            '[projects."/tmp/a[1]"]\n'
            'trust_level = "trusted"\n\n'
            '[plugins."name@registry"]\n'
            'enabled = true\n\n'
            "['a.b'.c]\n"
            'ok = true\n\n'
            '[mcp_servers."secondbrain"]\n'
            'command = "/usr/bin/python3"\n'
            'args = ["-m", "lever_secondbrain.mcp.server"]\n'
            'env = { SB_REPO_ROOT = "/tmp/ws", nested = { flag = false } }\n\n'
            '[[items]]\n'
            'name = "first"\n\n'
            '[items.meta]\n'
            'count = 1\n\n'
            '[[items]]\n'
            'name = "second"\n\n'
            '[items.meta]\n'
            'count = 2\n'
        )
        parsed = toml_compat.parse_toml_fallback(sample)
        self.assertEqual(parsed["title"], "SecondBrain")
        self.assertEqual(parsed["flags"], [True, False, True])
        self.assertEqual(parsed["a"]["b"]["c.d"], 42)
        self.assertEqual(parsed["hex_num"], 0xDEADBEEF)
        self.assertEqual(parsed["oct_num"], 0o755)
        self.assertEqual(parsed["bin_num"], 0b10100101)
        self.assertEqual(parsed["neg_int"], -1000)
        self.assertAlmostEqual(parsed["sci_float"], -125.0)
        self.assertTrue(math.isinf(parsed["inf_val"]) and parsed["inf_val"] > 0)
        self.assertTrue(math.isinf(parsed["neg_inf"]) and parsed["neg_inf"] < 0)
        self.assertTrue(math.isnan(parsed["nan_val"]))
        self.assertEqual(parsed["escaped"], 'line1\nline2\tA\U0001F600"\\')
        self.assertEqual(parsed["literal"], r"C:\Users\demo\file.txt")
        self.assertEqual(parsed["multi_basic"], "hello # not a comment\nline joined\n")
        self.assertEqual(parsed["multi_lit"], "raw # also not a comment\n\\n stays literal\n")
        self.assertEqual(parsed["multi_arr"], ["one", True, False, [1, 2], {"k": "v", "nested": {"x": [10, 20]}}])
        self.assertEqual(parsed["projects"]["/tmp/a[1]"]["trust_level"], "trusted")
        self.assertIs(parsed["plugins"]["name@registry"]["enabled"], True)
        self.assertIs(parsed["a.b"]["c"]["ok"], True)
        self.assertEqual(parsed["mcp_servers"]["secondbrain"]["env"]["SB_REPO_ROOT"], "/tmp/ws")
        self.assertIs(parsed["mcp_servers"]["secondbrain"]["env"]["nested"]["flag"], False)
        self.assertEqual(parsed["items"], [{"name": "first", "meta": {"count": 1}}, {"name": "second", "meta": {"count": 2}}])

        # Parity invariant on Python 3.11+ with stdlib tomllib
        if toml_compat._toml_mod is not None:  # pragma: no cover - verified on Python 3.11+ CI
            ref = toml_compat._toml_mod.loads(sample)
            # Compare nan by representation
            self.assertTrue(math.isnan(ref.pop("nan_val")))
            parsed_no_nan = dict(parsed)
            parsed_no_nan.pop("nan_val")
            self.assertEqual(parsed_no_nan, ref)

    def test_duplicate_keys_and_invalid_table_redefinitions_raise_value_error(self) -> None:
        bad_samples = (
            'k = 1\nk = 2\n',
            '[a]\nb = 1\n[a.b]\nc = 2\n',
            'a.b = 1\n[a]\nc = 2\n',
            '[a]\nx = 1\n[a]\ny = 2\n',
            '[a.b]\nx = 1\n[a]\nb.y = 2\n',
            'a = { x = 1 }\na.y = 2\n',
            '[a]\nb = [1]\n[[a.b]]\nx = 1\n',
            '[[items]]\nx = 1\n[items]\ny = 2\n',
            'unclosed = "abc\n',
            'bad_inline = { a = 1, }\n',
        )
        for sample in bad_samples:
            with self.subTest(sample=sample):
                with self.assertRaises(ValueError):
                    toml_compat.parse_toml_fallback(sample)


class CodexHeaderMergerAndLaunchdUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_merge_codex_toml_handles_quoted_headers_brackets_and_redacts_secrets(self) -> None:
        cfg_path = self.base / "codex.toml"
        secret_tok = "SYNTHETIC_CODEX_QUOTED_SECRET_123"
        original = (
            'model = "o5"\n\n'
            '[projects."/tmp/a[1]"]\n'
            'trust_level = "trusted"\n\n'
            '[plugins."p@x"]\n'
            'enabled = true\n\n'
            '[mcp_servers."secondbrain"]\n'
            'command = "/old/python"\n'
            'args = ["-m", "engine.mcp.server"]\n\n'
            '[mcp_servers."secondbrain".env]\n'
            'SB_REPO_ROOT = "/old/root"\n\n'
            '[mcp_servers.secondbrain-remote]\n'
            'command = "node"\n\n'
            '[mcp_servers."other[1]".env]\n'
            f'API_KEY = "{secret_tok}"\n'
        )
        cfg_path.write_text(original, encoding="utf-8")

        dry = init_mod.install_mcp_config("codex", repo_root=self.root, config_path=cfg_path, apply=False)
        self.assertTrue(dry["ok"])
        self.assertNotIn(secret_tok, dry["diff"])
        self.assertNotIn(secret_tok, dry["merged_content"])
        self.assertIn("<redacted>", dry["merged_content"])

        app = init_mod.install_mcp_config("codex", repo_root=self.root, config_path=cfg_path, apply=True)
        self.assertTrue(app["applied"])
        parsed = toml_compat.load_toml_file(cfg_path)
        self.assertEqual(parsed["projects"]["/tmp/a[1]"]["trust_level"], "trusted")
        self.assertIs(parsed["plugins"]["p@x"]["enabled"], True)
        self.assertIn("secondbrain-remote", parsed["mcp_servers"])
        self.assertEqual(parsed["mcp_servers"]["other[1]"]["env"]["API_KEY"], secret_tok)
        self.assertEqual(
            parsed["mcp_servers"]["secondbrain"]["args"],
            ["-m", "lever_secondbrain.mcp.server", "--root", str(self.root), "--caller", "codex"],
        )
        disk_text = cfg_path.read_text(encoding="utf-8")
        self.assertNotIn("engine.mcp.server", disk_text)

    def test_merge_codex_toml_preserves_empty_quoted_keys_and_rejects_malformed_headers(self) -> None:
        self.assertEqual(
            init_mod._parse_toml_header_parts('[mcp_servers."".secondbrain]'),
            ["mcp_servers", "", "secondbrain"],
        )
        self.assertEqual(
            init_mod._parse_toml_header_parts("[mcp_servers.''.secondbrain]"),
            ["mcp_servers", "", "secondbrain"],
        )
        self.assertEqual(init_mod._parse_toml_header_parts('[""]'), [""])
        for bad_header in ("[mcp_servers..foo]", "[]", "[.foo]", "[foo.]"):
            with self.subTest(bad_header=bad_header):
                self.assertIsNone(init_mod._parse_toml_header_parts(bad_header))
                self.assertEqual(init_mod._toml_section_parts(bad_header.strip("[]")), [])

        cfg_path = self.base / "codex_empty_key.toml"
        secret_tok = "SYNTHETIC_EMPTY_KEY_SECRET_456"
        original = (
            '[mcp_servers."".secondbrain]\n'
            'command = "/custom/empty-key-bin"\n'
            'args = ["--keep"]\n\n'
            '[mcp_servers."".env]\n'
            f'API_KEY = "{secret_tok}"\n\n'
            '[mcp_servers."secondbrain"]\n'
            'command = "/old/python"\n'
            'args = ["-m", "engine.mcp.server"]\n'
        )
        cfg_path.write_text(original, encoding="utf-8")

        dry = init_mod.install_mcp_config("codex", repo_root=self.root, config_path=cfg_path, apply=False)
        self.assertTrue(dry["ok"])
        self.assertNotIn(secret_tok, dry["diff"])
        self.assertNotIn(secret_tok, dry["merged_content"])

        app = init_mod.install_mcp_config("codex", repo_root=self.root, config_path=cfg_path, apply=True)
        self.assertTrue(app["applied"])
        parsed = toml_compat.load_toml_file(cfg_path)
        self.assertEqual(parsed["mcp_servers"][""]["secondbrain"]["command"], "/custom/empty-key-bin")
        self.assertEqual(parsed["mcp_servers"][""]["secondbrain"]["args"], ["--keep"])
        self.assertEqual(parsed["mcp_servers"][""]["env"]["API_KEY"], secret_tok)
        self.assertEqual(
            parsed["mcp_servers"]["secondbrain"]["args"],
            ["-m", "lever_secondbrain.mcp.server", "--root", str(self.root), "--caller", "codex"],
        )

    def test_is_managed_launchd_plist_accepts_v010_and_v012_and_rejects_unrelated(self) -> None:
        p_v010 = self.base / "v010.plist"
        p_v010.write_bytes(
            plistlib.dumps({
                "Label": init_mod.MACOS_LAUNCHD_LABEL,
                "ProgramArguments": ["/usr/bin/python3", "-m", "engine.capture.cli", "tick"],
            })
        )
        self.assertTrue(init_mod._is_managed_launchd_plist(p_v010))

        p_v012 = self.base / "v012.plist"
        p_v012.write_bytes(
            plistlib.dumps({
                "Label": init_mod.MACOS_LAUNCHD_LABEL,
                "ProgramArguments": ["/usr/bin/python3", "-m", "lever_secondbrain.capture.cli", "tick"],
            })
        )
        self.assertTrue(init_mod._is_managed_launchd_plist(p_v012))

        p_bad_label = self.base / "bad_label.plist"
        p_bad_label.write_bytes(
            plistlib.dumps({
                "Label": "com.other.job",
                "ProgramArguments": ["/usr/bin/python3", "-m", "engine.capture.cli", "tick"],
            })
        )
        self.assertFalse(init_mod._is_managed_launchd_plist(p_bad_label))

        p_bad_prog = self.base / "bad_prog.plist"
        p_bad_prog.write_bytes(
            plistlib.dumps({
                "Label": init_mod.MACOS_LAUNCHD_LABEL,
                "ProgramArguments": ["/bin/echo", "hi"],
            })
        )
        self.assertFalse(init_mod._is_managed_launchd_plist(p_bad_prog))

        # Verify install_scheduler(os_name="Darwin", apply=True) cleanly upgrades a v0.1.0 plist
        la_plist = self.home / "Library" / "LaunchAgents" / f"{init_mod.MACOS_LAUNCHD_LABEL}.plist"
        la_plist.parent.mkdir(parents=True)
        la_plist.write_bytes(p_v010.read_bytes())
        with mock.patch.object(
            init_mod.subprocess,
            "run",
            side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
        ):
            res = init_mod.install_scheduler(
                repo_root=self.root,
                interval_minutes=2,
                apply=True,
                python_executable="/opt/py/bin/python3",
                home=self.home,
                os_name="Darwin",
            )
        self.assertTrue(res["applied"])
        upgraded = plistlib.loads(la_plist.read_bytes())
        self.assertIn("lever_secondbrain.capture.cli", upgraded["ProgramArguments"])
        self.assertNotIn("engine.capture.cli", upgraded["ProgramArguments"])


class UnifiedRootResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_repo_root_of_precedence_and_editable_wheel_matrix(self) -> None:
        explicit = self.base / "explicit"
        sb_env = self.base / "sb_env"
        sb_legacy_env = self.base / "sb_legacy_env"
        empty_cwd = self.base / "empty_cwd"
        init_cwd = self.base / "init_cwd"
        for d in (explicit, sb_env, sb_legacy_env, empty_cwd, init_cwd):
            d.mkdir(parents=True)
        (init_cwd / ".runtime").mkdir()

        clean_env = {k: v for k, v in os.environ.items() if k not in ("SECONDBRAIN_ROOT", "SB_REPO_ROOT")}

        # 1. Explicit root wins over env vars & wheel & cwd
        with mock.patch.dict(os.environ, {**clean_env, "SECONDBRAIN_ROOT": str(sb_env), "SB_REPO_ROOT": str(sb_legacy_env)}, clear=True):
            self.assertEqual(paths_mod.repo_root_of(explicit), explicit.resolve())

        # 2. SECONDBRAIN_ROOT wins over SB_REPO_ROOT
        with mock.patch.dict(os.environ, {**clean_env, "SECONDBRAIN_ROOT": str(sb_env), "SB_REPO_ROOT": str(sb_legacy_env)}, clear=True):
            self.assertEqual(paths_mod.repo_root_of(None), sb_env.resolve())

        # 3. SB_REPO_ROOT wins when SECONDBRAIN_ROOT is blank/unset
        with mock.patch.dict(os.environ, {**clean_env, "SECONDBRAIN_ROOT": "   ", "SB_REPO_ROOT": str(sb_legacy_env)}, clear=True):
            self.assertEqual(paths_mod.repo_root_of(None), sb_legacy_env.resolve())

        # 4. Wheel mode uses CWD when env vars are unset
        with mock.patch.dict(os.environ, clean_env, clear=True), \
             mock.patch.object(paths_mod, "_is_installed_wheel", return_value=True), \
             mock.patch.object(Path, "cwd", return_value=empty_cwd):
            self.assertEqual(paths_mod.repo_root_of(None), empty_cwd.resolve())

        # 5. Checkout/editable mode outside checkout:
        with mock.patch.dict(os.environ, clean_env, clear=True), \
             mock.patch.object(paths_mod, "_is_installed_wheel", return_value=False):
            # 5a. Initialized external workspace -> CWD
            with mock.patch.object(Path, "cwd", return_value=init_cwd):
                self.assertEqual(paths_mod.repo_root_of(None), init_cwd.resolve())

            # 5b. Empty external CWD + editable install + secondbrain console script -> CWD
            with mock.patch.object(Path, "cwd", return_value=empty_cwd), \
                 mock.patch.object(paths_mod, "_is_editable_install", return_value=True), \
                 mock.patch.object(sys, "argv", ["/tmp/venv/bin/secondbrain", "init"]):
                self.assertEqual(paths_mod.repo_root_of(None), empty_cwd.resolve())

            # 5c. Empty external CWD + editable install + unittest -> checkout_root
            with mock.patch.object(Path, "cwd", return_value=empty_cwd), \
                 mock.patch.object(paths_mod, "_is_editable_install", return_value=True), \
                 mock.patch.object(sys, "argv", ["-m", "discover"]):
                self.assertEqual(paths_mod.repo_root_of(None), REPO.resolve())

            # 5d. Non-initialized subdirectory of checkout -> checkout_root
            with mock.patch.object(Path, "cwd", return_value=REPO / "docs"):
                self.assertEqual(paths_mod.repo_root_of(None), REPO.resolve())

            # 5e. Initialized subdirectory of checkout -> that subdir
            sub_ws = REPO / "docs"
            with mock.patch.object(Path, "cwd", return_value=sub_ws), \
                 mock.patch.object(paths_mod, "_is_initialized_workspace", side_effect=lambda p: p == sub_ws.resolve()):
                self.assertEqual(paths_mod.repo_root_of(None), sub_ws.resolve())

    def test_non_editable_dist_outside_checkout_does_not_trigger_editable_install(self) -> None:
        import importlib.metadata as importlib_metadata

        empty_cwd = self.base / "empty_external_cwd"
        site_packages = self.base / "external_site_packages"
        dist_info = site_packages / "lever_secondbrain-0.1.2.dist-info"
        empty_cwd.mkdir(parents=True)
        dist_info.mkdir(parents=True)

        class _FakeDist:
            def __init__(self, direct_url_text: str | None) -> None:
                self.metadata = {"Name": "lever-secondbrain"}
                self._path = dist_info
                self._direct_url_text = direct_url_text

            def read_text(self, filename: str) -> str | None:
                if filename == "direct_url.json":
                    return self._direct_url_text
                return None

        clean_env = {k: v for k, v in os.environ.items() if k not in ("SECONDBRAIN_ROOT", "SB_REPO_ROOT")}
        cases = [
            ("missing_direct_url", None),
            ("wheel_archive_info", json.dumps({"url": "https://example.invalid/lever_secondbrain-0.1.2-py3-none-any.whl", "archive_info": {}})),
            ("dir_info_editable_false", json.dumps({"url": "file:///tmp/src", "dir_info": {"editable": False}})),
        ]
        for label, direct_url_text in cases:
            with self.subTest(case=label):
                fake_dist = _FakeDist(direct_url_text)
                with mock.patch.dict(os.environ, clean_env, clear=True), \
                     mock.patch.object(paths_mod, "_is_installed_wheel", return_value=False), \
                     mock.patch.object(importlib_metadata, "distributions", return_value=[fake_dist]), \
                     mock.patch.object(sys, "path", [str(site_packages)]), \
                     mock.patch.object(Path, "cwd", return_value=empty_cwd), \
                     mock.patch.object(sys, "argv", ["/tmp/venv/bin/secondbrain", "init"]):
                    self.assertFalse(paths_mod._is_editable_install())
                    self.assertEqual(paths_mod.repo_root_of(None), REPO.resolve())

    def test_adopted_modules_delegate_to_repo_root_of(self) -> None:
        ws = self.base / "ws"
        (ws / ".runtime").mkdir(parents=True)
        (ws / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", ws / "lever_secondbrain" / "paths.toml")

        with mock.patch.dict(os.environ, {"SECONDBRAIN_ROOT": str(ws)}, clear=False):
            self.assertEqual(writer_mod.default_repo_root(), ws.resolve())
            self.assertEqual(config_mod.config_path(None), ws.resolve() / ".runtime" / "hub.toml")
            self.assertEqual(models_mod.models_env_path(None), ws.resolve() / ".runtime" / "models.env")
            self.assertEqual(views_builder.repo_root_of(None), ws.resolve())
            disc = discover_mod.discover_sources(repo_root=None, home=self.base / "empty_home")
            self.assertEqual(Path(disc["config_path"]).resolve(), (ws / ".runtime" / "capture_sources.toml").resolve())

        # Verify wheel CLI hint inside discover.py
        with mock.patch.object(discover_mod, "_is_installed_wheel", return_value=True):
            txt = discover_mod.render_capture_sources_toml([])
            self.assertIn("secondbrain capture discover", txt)


class UpperIndexLockAndScriptsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        init_mod.init_workspace(repo_root=self.root, lang="en")

    def tearDown(self) -> None:
        _restore_perms(self.base)
        self.tmp.cleanup()

    def test_upper_read_lock_coordinates_with_write_lock_and_survives_readonly_mount(self) -> None:
        # 1. No-op when neither lock nor DB exists
        self.assertFalse(UI.lock_path(self.root).exists())
        self.assertFalse(UI.db_path(self.root).exists())
        with UI._upper_read_lock(self.root):
            pass
        self.assertFalse(UI.lock_path(self.root).exists())

        # 2. Index creates DB and lock; while _upper_read_lock is held, exclusive lock contends
        res = UI.index_upper(repo_root=self.root)
        self.assertTrue(res["exists"])
        self.assertTrue(UI.lock_path(self.root).is_file())
        with UI._upper_read_lock(self.root):
            fd = os.open(str(UI.lock_path(self.root)), os.O_RDWR)
            try:
                self.assertFalse(try_lock_exclusive(fd))
            finally:
                os.close(fd)

        # Exclusive lock succeeds once read lock exits
        fd2 = os.open(str(UI.lock_path(self.root)), os.O_RDWR)
        try:
            self.assertTrue(try_lock_exclusive(fd2))
            unlock_file(fd2)
        finally:
            os.close(fd2)

        # 3. Search & status succeed even on 0555 read-only directories when lock file is removed
        if os.name != "nt" and getattr(os, "geteuid", lambda: 1)() != 0:
            UI.lock_path(self.root).unlink()
            locks_dir = UI.lock_path(self.root).parent
            locks_dir.chmod(0o555)
            st = UI.status(repo_root=self.root)
            self.assertTrue(st["exists"])
            srch = UI.search_upper(repo_root=self.root, query="principles")
            self.assertEqual(srch["source"], "disk")

    def test_register_capture_task_ps1_accepts_checkout_or_wheel_workspace(self) -> None:
        ps1 = (REPO / "templates" / "windows" / "register_capture_task.ps1").read_text(encoding="utf-8")
        self.assertIn("lever_secondbrain\\capture\\cli.py", ps1)
        self.assertIn(".runtime", ps1)
        self.assertIn("vault", ps1)
        self.assertIn("checkout or workspace", ps1)

    @unittest.skipIf(os.name == "nt", "POSIX shell script test")
    def test_shell_scripts_forward_root_and_deploy_pull_checks_health_and_legacy_refs(self) -> None:
        for rel in ("scripts/jobs/nightly.sh", "scripts/jobs/monthly.sh", "scripts/jobs/weekly.sh"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn('SECONDBRAIN_ROOT', text)
            self.assertIn('--root', text)

        tick_text = (REPO / "scripts" / "capture_tick.sh").read_text(encoding="utf-8")
        self.assertIn("SECONDBRAIN_ROOT", tick_text)
        self.assertIn('--root "${REPO_ROOT}" tick --json', tick_text)
        self.assertIn('--root "${REPO_ROOT}" index', tick_text)

        deploy_text = (REPO / "scripts" / "deploy_pull.sh").read_text(encoding="utf-8")
        self.assertIn("lever_secondbrain.runtime.health", deploy_text)
        self.assertIn("warn_legacy_engine_refs", deploy_text)

    @unittest.skipIf(os.name == "nt", "POSIX shell script test")
    def test_shell_scripts_execute_and_forward_sb_repo_root_at_runtime(self) -> None:
        caller_cwd = self.base / "caller_cwd"
        caller_cwd.mkdir()
        sb_root = self.base / "separate_sb_root"
        (sb_root / ".runtime" / "logs").mkdir(parents=True)
        (sb_root / ".runtime" / "state").mkdir(parents=True)
        (sb_root / ".runtime" / "state" / "memory_integrity.json").write_text("{}\n", encoding="utf-8")
        (sb_root / ".runtime" / "backup.toml").write_text("# test backup config\n", encoding="utf-8")

        stub_dir = self.base / "stub_bin"
        stub_dir.mkdir()
        stub_driver = stub_dir / "stub_python_driver.py"
        stub_driver.write_text(
            "import json, os, subprocess, sys\n"
            "log_path = os.environ['SB_STUB_LOG']\n"
            "with open(log_path, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps({'cwd': os.getcwd(), 'argv': sys.argv[1:]}) + '\\n')\n"
            "args = sys.argv[1:]\n"
            "if len(args) >= 4 and args[:3] == ['-m', 'lever_secondbrain.runtime.jobs', 'run'] and '--' in args:\n"
            "    sep = args.index('--')\n"
            "    proc = subprocess.run(args[sep + 1:])\n"
            "    raise SystemExit(proc.returncode)\n"
            "if args and args[0] == '-c':\n"
            "    code = args[1]\n"
            "    sys.executable = os.environ['SB_STUB_PY']\n"
            "    sys.argv = ['-c', *args[2:]]\n"
            "    ns = {'__name__': '__main__'}\n"
            "    exec(compile(code, '<stub-inline>', 'exec'), ns, ns)\n"
            "    raise SystemExit(0)\n"
            "if args[:2] == ['-m', 'lever_secondbrain.capture.cli'] and 'tick' in args and '--json' in args:\n"
            "    print(json.dumps({'status': 'ok', 'written': 1}))\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        stub_py = stub_dir / "python3"
        stub_py.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(stub_driver))} \"$@\"\n",
            encoding="utf-8",
        )
        stub_py.chmod(0o755)

        log_file = self.base / "stub_invocations.jsonl"
        env = {k: v for k, v in os.environ.items() if k != "SECONDBRAIN_ROOT"}
        env["SB_REPO_ROOT"] = str(sb_root)
        env["SB_PYTHON"] = str(stub_py)
        env["SB_STUB_PY"] = str(stub_py)
        env["SB_STUB_LOG"] = str(log_file)
        env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"

        expectations = [
            (
                "scripts/capture_tick.sh",
                {"lever_secondbrain.capture.cli", "lever_secondbrain.state.cli"},
            ),
            (
                "scripts/jobs/nightly.sh",
                {
                    "lever_secondbrain.knowledge.cli",
                    "lever_secondbrain.views.cli",
                    "lever_secondbrain.safeguards.cli",
                    "lever_secondbrain.state.cli",
                    "lever_secondbrain.recall.cli",
                    "lever_secondbrain.backup.cli",
                },
            ),
            (
                "scripts/jobs/monthly.sh",
                {
                    "lever_secondbrain.safeguards.cli",
                    "lever_secondbrain.views.cli",
                    "lever_secondbrain.assets.cli",
                    "lever_secondbrain.media.cli",
                },
            ),
        ]

        for rel, expected_modules in expectations:
            if log_file.exists():
                log_file.unlink()
            proc = subprocess.run(
                ["/bin/bash", str(REPO / rel)],
                cwd=str(caller_cwd),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"{rel} failed: stdout={proc.stdout}\nstderr={proc.stderr}")
            records = [
                json.loads(line)
                for line in log_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            seen_modules: set[str] = set()
            for rec in records:
                self.assertEqual(Path(rec["cwd"]).resolve(), sb_root.resolve())
                argv = rec["argv"]
                if len(argv) >= 2 and argv[0] == "-m":
                    mod = argv[1]
                    if mod == "lever_secondbrain.runtime.jobs":
                        continue
                    seen_modules.add(mod)
                    self.assertIn("--root", argv, f"{rel} omitted --root for {mod}: {argv}")
                    root_idx = argv.index("--root")
                    self.assertEqual(
                        Path(argv[root_idx + 1]).resolve(),
                        sb_root.resolve(),
                        f"{rel} forwarded wrong --root for {mod}: {argv}",
                    )
            self.assertEqual(seen_modules, expected_modules, f"{rel} modules mismatch: {seen_modules}")


if __name__ == "__main__":
    unittest.main()
