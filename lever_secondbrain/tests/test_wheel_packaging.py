from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain
from lever_secondbrain.capture.writer import load_paths_config
from lever_secondbrain.mcp import server as MCP_SERVER
from lever_secondbrain.runtime import paths as PATHS
from lever_secondbrain.runtime.toml_compat import loads as toml_loads

REPO = Path(__file__).resolve().parents[2]


class WheelPackagingAndRegistryTests(unittest.TestCase):
    def test_version_and_mcp_registry_metadata_parity(self) -> None:
        pyproj = toml_loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
        pkg_ver = pyproj["project"]["version"]
        self.assertEqual(lever_secondbrain.__version__, pkg_ver)
        self.assertEqual(pkg_ver, MCP_SERVER.SERVER_VERSION)

        plugin_meta = json.loads((REPO / "templates" / "plugins" / "agy-secondbrain" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin_meta["version"], pkg_ver)

        server_meta = json.loads((REPO / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(server_meta["version"], pkg_ver)
        self.assertEqual(server_meta["name"], "io.github.lever-lab/secondbrain")
        self.assertLessEqual(len(server_meta["description"]), 100)
        self.assertEqual(server_meta["packages"][0]["registryType"], "pypi")
        self.assertEqual(server_meta["packages"][0]["identifier"], pyproj["project"]["name"])
        self.assertEqual(server_meta["packages"][0]["version"], pkg_ver)

        readme = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"<!-- mcp-name: {server_meta['name']} -->", readme)
        self.assertTrue(readme.startswith("English | [简体中文](README.zh-CN.md)\n"))

    def test_pyproject_lists_every_engine_subpackage_and_templates_bundle(self) -> None:
        pyproj = toml_loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
        listed = set(pyproj["tool"]["setuptools"]["packages"])
        self.assertIn("lever_secondbrain", listed)
        self.assertIn("lever_secondbrain._templates", listed)
        self.assertEqual(pyproj["tool"]["setuptools"]["package-dir"]["lever_secondbrain._templates"], "templates")

        # Every non-test directory under lever_secondbrain/ containing Python modules must be packaged.
        engine_dir = REPO / "lever_secondbrain"
        for py_file in engine_dir.rglob("*.py"):
            rel_parts = py_file.relative_to(REPO).parts[:-1]
            if "tests" in rel_parts or "__pycache__" in rel_parts:
                continue
            pkg_name = ".".join(rel_parts)
            self.assertIn(pkg_name, listed, f"lever_secondbrain package missing from pyproject.toml: {pkg_name}")

    def test_load_paths_config_falls_back_to_bundled_paths_toml(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty_root = Path(td)
            cfg = load_paths_config(empty_root)
            self.assertIn("streams", cfg)
            self.assertEqual(cfg["streams"]["dialogue"], "dialogue")
            self.assertEqual(cfg["text"]["principles_layer"], "vault/00-principles")

    def test_resolve_template_path_falls_back_to_wheel_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_bundle = tmp / "site-packages" / "lever_secondbrain" / "_templates"
            (fake_bundle / "vault" / "00-principles").mkdir(parents=True, exist_ok=True)
            (fake_bundle / "paths.zh-CN.toml").write_text('vault = "vault"\n', encoding="utf-8")
            empty_workspace = tmp / "workspace"
            empty_workspace.mkdir()

            with mock.patch.object(PATHS, "bundled_templates_dir", return_value=fake_bundle):
                # Force checkout fallback miss by patching __file__ location to site-packages.
                fake_paths_py = tmp / "site-packages" / "lever_secondbrain" / "runtime" / "paths.py"
                fake_paths_py.parent.mkdir(parents=True, exist_ok=True)
                with mock.patch.object(PATHS, "__file__", str(fake_paths_py)):
                    resolved_vault = PATHS.resolve_template_path(empty_workspace, "vault")
                    self.assertEqual(resolved_vault, fake_bundle / "vault")
                    resolved_zh = PATHS.resolve_template_path(empty_workspace, "paths.zh-CN.toml")
                    self.assertEqual(resolved_zh, fake_bundle / "paths.zh-CN.toml")
                    self.assertTrue(PATHS._is_installed_wheel())

                    with mock.patch.dict(os.environ, {"SECONDBRAIN_ROOT": str(empty_workspace)}, clear=False):
                        self.assertEqual(PATHS.repo_root_of(None), empty_workspace.resolve())


if __name__ == "__main__":
    unittest.main()
