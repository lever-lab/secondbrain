from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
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


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    """Return {rel_posix_path: (size, sha256)} across the full file tree."""
    snap: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        snap[rel] = (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
    return snap


def _write_console_wrapper(bin_dir: Path, name: str, entry_spec: str, site_packages: Path) -> None:
    """Create a cross-platform simulated console-script entrypoint wrapper."""
    mod_name, fn_name = entry_spec.split(":", 1)
    py_script = bin_dir / f"{name}.py"
    py_script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {json.dumps(str(site_packages))})\n"
        f"from {mod_name} import {fn_name} as _entry\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(_entry())\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        cmd_path = bin_dir / f"{name}.cmd"
        cmd_path.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
    else:
        sh_path = bin_dir / name
        sh_path.write_text(
            f"#!/bin/sh\nexec {json.dumps(sys.executable)} {json.dumps(str(py_script))} \"$@\"\n",
            encoding="utf-8",
        )
        sh_path.chmod(sh_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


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

    def test_pyproject_package_data_covers_all_templates_scripts_and_py313(self) -> None:
        pyproj = toml_loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))

        # Verify unified dispatcher + all 5 secondbrain-* shortcuts in [project.scripts]
        scripts = pyproj["project"]["scripts"]
        expected_scripts = {
            "secondbrain": "lever_secondbrain.cli:main",
            "secondbrain-init": "lever_secondbrain.runtime.init:main",
            "secondbrain-mcp": "lever_secondbrain.mcp.server:main",
            "secondbrain-health": "lever_secondbrain.runtime.health:main",
            "secondbrain-capture": "lever_secondbrain.capture.cli:main",
            "secondbrain-recall": "lever_secondbrain.recall.cli:main",
        }
        for name, target in expected_scripts.items():
            self.assertEqual(scripts.get(name), target, f"Missing or mismatched console script {name!r}")

        # Verify Python 3.13 classifier
        classifiers = pyproj["project"]["classifiers"]
        self.assertIn("Programming Language :: Python :: 3.13", classifiers)

        # Verify package-data patterns match 100% of files under templates/ (including 4-level .gitkeep dotfiles)
        pkg_data = pyproj["tool"]["setuptools"]["package-data"]
        self.assertIn("paths.toml", pkg_data.get("lever_secondbrain", []))

        tpl_dir = (REPO / "templates").resolve()
        all_template_files = {p.relative_to(tpl_dir).as_posix() for p in tpl_dir.rglob("*") if p.is_file()}
        self.assertGreaterEqual(len(all_template_files), 50)

        patterns = pkg_data["lever_secondbrain._templates"]
        matched: set[str] = set()
        prev_cwd = os.getcwd()
        try:
            os.chdir(tpl_dir)
            for pat in patterns:
                for hit in glob.glob(pat):
                    cand = tpl_dir / hit
                    if cand.is_file():
                        matched.add(cand.relative_to(tpl_dir).as_posix())
        finally:
            os.chdir(prev_cwd)

        missing = sorted(all_template_files - matched)
        self.assertEqual(missing, [], f"Templates missing from pyproject.toml package-data: {missing}")

        # Spot-check critical 4-level dotfiles & non-vault template subdirs
        for required in (
            "vault/02-spaces/cognition/formal/.gitkeep",
            "vault/01-memory/dialogue/.gitkeep",
            "vault/01-memory/notes/.gitkeep",
            "vault/01-memory/references/.gitkeep",
            "vault/01-memory/writings/.gitkeep",
            "vault/02-spaces/state/.gitkeep",
            "windows/README.md",
            "relay/Caddyfile.example",
            "launchd/com.example.secondbrain-v2-capture.plist",
            "examples/collaboration-methodology.md",
            "ci/Dockerfile.cleanroom",
        ):
            self.assertIn(required, matched)

        # If modern setuptools (>=61) & wheel are installed in this environment, verify real wheel build too
        import importlib.metadata as importlib_metadata
        import importlib.util
        import zipfile
        try:
            major = int(importlib_metadata.version("setuptools").split(".", 1)[0])
        except Exception:
            major = 0
        if major >= 61:  # pragma: no cover - exercised in CI with modern setuptools
            if importlib.util.find_spec("wheel") is not None:
                with tempfile.TemporaryDirectory() as td:
                    tmp_proj = Path(td) / "src"
                    repo_resolved = REPO.resolve()
                    base_ignore = shutil.ignore_patterns(
                        ".git", ".runtime", "__pycache__", "dist", "build", "*.egg-info", "*.pyc"
                    )

                    def _copy_ignore(directory: str, names: list[str]) -> set[str]:
                        ignored = set(base_ignore(directory, names))
                        if Path(directory).resolve() == repo_resolved and "vault" in names:
                            ignored.add("vault")
                        return ignored

                    shutil.copytree(REPO, tmp_proj, ignore=_copy_ignore)
                    self.assertFalse((tmp_proj / "vault").exists())
                    self.assertTrue((tmp_proj / "templates" / "vault" / "02-spaces" / "cognition" / "formal" / ".gitkeep").is_file())
                    out_dist = Path(td) / "dist"
                    out_dist.mkdir()
                    proc = subprocess.run(
                        [sys.executable, "-c", f"from setuptools import build_meta; print(build_meta.build_wheel({json.dumps(str(out_dist))}))"],
                        cwd=str(tmp_proj),
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    wheels = list(out_dist.glob("*.whl"))
                    self.assertEqual(len(wheels), 1)
                    with zipfile.ZipFile(wheels[0]) as zf:
                        whl_tpls = {
                            n[len("lever_secondbrain/_templates/"):]
                            for n in zf.namelist()
                            if n.startswith("lever_secondbrain/_templates/") and not n.endswith("/")
                        }
                        self.assertEqual(sorted(all_template_files - whl_tpls), [])
                        ep_names = [n for n in zf.namelist() if n.endswith("entry_points.txt")]
                        self.assertTrue(ep_names)
                        ep_text = zf.read(ep_names[0]).decode("utf-8")
                        self.assertIn("secondbrain = lever_secondbrain.cli:main", ep_text)

    def test_simulated_wheel_install_zero_site_packages_pollution(self) -> None:
        pyproj = toml_loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
        scripts: dict[str, str] = pyproj["project"]["scripts"]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            site_packages = base / "site-packages"
            pkg_dst = site_packages / "lever_secondbrain"
            shutil.copytree(
                REPO / "lever_secondbrain",
                pkg_dst,
                ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
            )
            shutil.copytree(
                REPO / "templates",
                pkg_dst / "_templates",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            # Confirm no sibling templates/ exists next to site-packages/lever_secondbrain
            self.assertFalse((site_packages / "templates").exists())

            bin_dir = base / "bin"
            bin_dir.mkdir()
            for name, entry_spec in scripts.items():
                _write_console_wrapper(bin_dir, name, entry_spec, site_packages)

            workspace = base / "empty_workspace"
            workspace.mkdir()

            before = _snapshot_tree(site_packages)

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("SECONDBRAIN_ROOT", "SB_REPO_ROOT", "PYTHONPATH")
            }
            clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
            clean_env["PATH"] = str(bin_dir) + os.pathsep + clean_env.get("PATH", "")
            clean_env["HOME"] = str(base / "isolated_home")
            (base / "isolated_home").mkdir()

            def _exe(name: str) -> str:
                return str(bin_dir / (f"{name}.cmd" if os.name == "nt" else name))

            def _run(cmd: list[str], stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    cmd,
                    cwd=str(workspace),
                    env=clean_env,
                    input=stdin_text,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )

            # Exercise all 6 console scripts + all subcommands from an empty CWD without --root
            steps: list[list[str]] = [
                [_exe("secondbrain-init"), "--lang", "en", "--json"],
                [_exe("secondbrain-capture"), "list", "--json"],
                [_exe("secondbrain-capture"), "append", "wheel smoke note", "--json"],
                [_exe("secondbrain"), "note", "--source", "wheel-note", "wheel quick note"],
                [_exe("secondbrain-recall"), "manifest", "--json"],
                [_exe("secondbrain-recall"), "index", "--json"],
                [_exe("secondbrain-recall"), "brief", "--json"],
                [_exe("secondbrain"), "state", "status", "--skip-hindsight"],
                [_exe("secondbrain"), "views", "build", "--date", "2026-12-30", "--dry-run", "--json"],
                [_exe("secondbrain"), "knowledge", "status"],
                [_exe("secondbrain"), "backup", "status", "--json"],
                [_exe("secondbrain"), "assets", "list", "--json"],
                [_exe("secondbrain"), "media", "list", "--json"],
                [_exe("secondbrain"), "query", "sessions", "--local"],
                [_exe("secondbrain"), "query-server", "--help"],
                [_exe("secondbrain"), "sync", "--help"],
                [_exe("secondbrain"), "migrate-v1", "--help"],
                [_exe("secondbrain"), "watch-once", "--help"],
                [_exe("secondbrain"), "models"],
                [_exe("secondbrain"), "jobs", "status"],
            ]
            for cmd in steps:
                proc = _run(cmd)
                self.assertEqual(proc.returncode, 0, f"Command {cmd} failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")

            # Exercise dialogue ingestion via stdin, safeguards integrity, health, and hook
            dlg_payload = json.dumps({
                "timestamp": "2026-12-30T10:00:00",
                "content": "wheel dialogue smoke entry",
                "source": "wheel-dlg",
                "role": "user",
            }) + "\n"
            dlg_proc = _run([_exe("secondbrain"), "dialogue"], stdin_text=dlg_payload)
            self.assertEqual(dlg_proc.returncode, 0, f"dialogue failed:\n{dlg_proc.stdout}\n{dlg_proc.stderr}")
            self.assertIn("written=1", dlg_proc.stdout)

            for cmd in (
                [_exe("secondbrain"), "safeguards", "integrity", "init", "--json"],
                [_exe("secondbrain"), "integrity", "verify", "--json"],
                [_exe("secondbrain-health"), "--json"],
            ):
                proc = _run(cmd)
                self.assertEqual(proc.returncode, 0, f"Command {cmd} failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")

            hook_proc = _run([_exe("secondbrain"), "hook", "--format", "json"])
            self.assertEqual(hook_proc.returncode, 0, hook_proc.stderr)
            hook_ctx = json.loads(hook_proc.stdout)["additionalContext"]
            self.assertIn("[Manifest]", hook_ctx)

            # Exercise secondbrain-mcp over stdio (initialize + sb_capture dry_run=True + sb_brief)
            mcp_reqs = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "wheel-test", "version": "1.0"}}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "wheel dry thought", "dry_run": True}}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {}}}),
            ]) + "\n"
            mcp_proc = _run([_exe("secondbrain-mcp")], stdin_text=mcp_reqs)
            self.assertEqual(mcp_proc.returncode, 0, mcp_proc.stderr)
            mcp_resps = [json.loads(ln) for ln in mcp_proc.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(mcp_resps), 3)
            self.assertFalse(mcp_resps[1]["result"].get("isError", False))

            after = _snapshot_tree(site_packages)
            self.assertEqual(before, after, "Wheel site-packages/ MUST have zero writes or modifications")

            # Verify workspace data actually landed in CWD
            self.assertTrue((workspace / ".runtime" / "state" / "memory_integrity.json").is_file())
            self.assertTrue((workspace / "vault" / "02-spaces" / "cognition" / "formal" / ".gitkeep").is_file())
            self.assertTrue((workspace / "vault" / "01-memory" / "notes").is_dir())
            self.assertTrue(list((workspace / "vault" / "01-memory" / "notes").glob("*.md")))


if __name__ == "__main__":
    unittest.main()
