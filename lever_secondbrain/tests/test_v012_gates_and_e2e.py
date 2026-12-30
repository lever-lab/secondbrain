#!/usr/bin/env python3
"""Black-box acceptance & regression suite for SecondBrain v0.1.2 (Checklist A1-E4).

Covers:
  - A1-A6: Checkout 5-step install, SECONDBRAIN_ROOT/SB_REPO_ROOT env precedence,
    pipx-style symlinked PATH execution, zero-history discover + --demo / --clean-demo.
  - B3/B4: parse_toml_fallback() edge cases, ensure_utf8_stdio() on cp1252/gbk streams,
    register_capture_task.ps1 wheel-workspace acceptance, upper_index concurrent read lock.
  - C2/C3: v0.1.0 -> v0.1.2 upgrade across all 7 host MCP configs, macOS v0.1.0 plist
    upgrade/uninstall, .runtime/adapters/*.py engine.* hint, v0.1.1 -> v0.1.2 preservation.
  - D1-D13: secondbrain dispatcher, --root before/after subcommand, jobs --,
    local sb_capture(kind="thought", dry_run=True), WorkBuddy filtered_noise & non-flapping alerts.
  - E1/E2: USER_MANUAL.md (EN/ZH) fixed commands execution, DEPLOYMENT.md 8/4 step counts,
    README.md PyPI-safe body links, cross-file 0.1.2 version parity.

All fixtures are synthetic, pure stdlib, cross-platform, and offline-safe.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain
from lever_secondbrain import cli as sb_cli
from lever_secondbrain.backup import cli as backup_cli
from lever_secondbrain.capture import cli as capture_cli
from lever_secondbrain.capture import registry as capture_registry
from lever_secondbrain.capture import sync as capture_sync
from lever_secondbrain.capture import writer as W
from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.capture.adapters.platforms.workbuddy import WorkBuddyAdapter
from lever_secondbrain.mcp import server as mcp_server
from lever_secondbrain.query import cli as query_cli
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import health as HEALTH
from lever_secondbrain.runtime import init as init_mod
from lever_secondbrain.runtime import jobs as JOBS
from lever_secondbrain.runtime.paths import memory_dir
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file, parse_toml_fallback
from lever_secondbrain.safeguards import cli as safeguards_cli
from lever_secondbrain.safeguards import integrity as IG
from lever_secondbrain.state import fts as FTS
from lever_secondbrain.state import prefs as PREFS

REPO = Path(__file__).resolve().parents[2]


def _run_py(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(cwd),
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _seed_workspace(root: Path, *, text: str = "Acceptance seed entry.") -> str:
    init_mod.init_workspace(repo_root=root, lang="en")
    tz = dt.datetime.now().astimezone().tzinfo
    res = W.append_entry(
        CaptureEntry(
            timestamp=dt.datetime(2026, 12, 28, 10, 15, 0, tzinfo=tz),
            source="agy",
            role="user",
            content=text,
            kind="dialogue",
            session="sess-acc-01",
        ),
        repo_root=root,
    )
    PREFS.set_pref("acceptance.mode", "verified", source="acc", repo_root=root)
    FTS.index_memory(repo_root=root)
    UI.index_upper(repo_root=root)
    IG.init_integrity(repo_root=root)
    return res.coordinate


class GroupAInstallAndRootPrecedenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _clean_env(self, *, extra: dict[str, str] | None = None, home: Path | None = None) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("SECONDBRAIN_ROOT", "SB_REPO_ROOT", "PYTHONPATH")
        }
        if home is not None:
            env["HOME"] = str(home)
            env["USERPROFILE"] = str(home)
        if extra:
            env.update(extra)
        return env

    def test_a1_checkout_five_step_install(self) -> None:
        clone_dir = self.base / "cloned_repo"
        shutil.copytree(
            REPO / "lever_secondbrain",
            clone_dir / "lever_secondbrain",
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
        )
        shutil.copytree(
            REPO / "templates",
            clone_dir / "templates",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        # Seed a synthetic Codex session inside isolated HOME so step 2+3 exercise real discovery+tick
        iso_home = self.base / "home_a1"
        codex_dir = iso_home / ".codex" / "sessions" / "2026" / "12" / "28"
        codex_dir.mkdir(parents=True)
        (codex_dir / "rollout-2026-12-28T10-00-00-11111111-2222-3333-4444-555555555555.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "session_meta", "timestamp": "2026-12-28T10:00:00Z", "payload": {"id": "11111111-2222-3333-4444-555555555555", "cwd": str(clone_dir)}}),
                json.dumps({"type": "event_msg", "timestamp": "2026-12-28T10:00:05Z", "payload": {"type": "user_message", "message": "Step-by-step clone install verification"}}),
                json.dumps({"type": "response_item", "timestamp": "2026-12-28T10:00:06Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Verified."}]}}),
            ]) + "\n",
            encoding="utf-8",
        )
        env = self._clean_env(home=iso_home)

        step_cmds = [
            ["-m", "lever_secondbrain.runtime.init", "--json"],
            ["-m", "lever_secondbrain.runtime.init", "--discover-summary", "--json"],
            ["-m", "lever_secondbrain.capture.cli", "discover", "--write-config", "--json"],
            ["-m", "lever_secondbrain.capture.cli", "tick", "--with-index", "--json"],
            ["-m", "lever_secondbrain.recall.cli", "index", "--json"],
            ["-m", "lever_secondbrain.safeguards.cli", "integrity", "init", "--json"],
            ["-m", "lever_secondbrain.runtime.health", "--recent-reads", "10", "--json"],
        ]
        outputs: list[dict] = []
        for cmd in step_cmds:
            proc = _run_py(cmd, cwd=clone_dir, env=env)
            self.assertEqual(proc.returncode, 0, f"Step {cmd} failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            outputs.append(json.loads(proc.stdout))

        self.assertTrue(outputs[0]["ok"])
        self.assertGreaterEqual(outputs[1]["discovered_count"], 1)
        self.assertTrue(outputs[2]["config_written"])
        self.assertGreaterEqual(outputs[3]["written"], 1)
        self.assertTrue(outputs[5]["ok"])
        self.assertIn(outputs[6]["status"], ("ok", "attention"))
        self.assertEqual(outputs[6]["root"], str(clone_dir))

    def test_a2_a4_env_var_precedence_and_checkout_isolation(self) -> None:
        ws_primary = self.base / "ws_primary"
        ws_secondary = self.base / "ws_secondary"
        outside_cwd = self.base / "outside_cwd"
        for d in (ws_primary, ws_secondary, outside_cwd):
            d.mkdir()

        # 1. SECONDBRAIN_ROOT takes precedence over SB_REPO_ROOT and CWD/checkout
        env_both = self._clean_env(
            extra={
                "PYTHONPATH": str(REPO),
                "SECONDBRAIN_ROOT": str(ws_primary),
                "SB_REPO_ROOT": str(ws_secondary),
            },
            home=self.base / "h_env",
        )
        (self.base / "h_env").mkdir(exist_ok=True)
        proc = _run_py(["-m", "lever_secondbrain", "init", "--json"], cwd=outside_cwd, env=env_both)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(Path(json.loads(proc.stdout)["root"]).resolve(), ws_primary.resolve())
        self.assertTrue((ws_primary / ".runtime").is_dir())
        self.assertFalse((ws_secondary / ".runtime").exists())
        self.assertFalse((outside_cwd / ".runtime").exists())

        # 2. SB_REPO_ROOT used when SECONDBRAIN_ROOT is unset
        env_legacy = self._clean_env(
            extra={
                "PYTHONPATH": str(REPO),
                "SB_REPO_ROOT": str(ws_secondary),
            },
            home=self.base / "h_env",
        )
        proc2 = _run_py(["-m", "lever_secondbrain", "init", "--json"], cwd=outside_cwd, env=env_legacy)
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(Path(json.loads(proc2.stdout)["root"]).resolve(), ws_secondary.resolve())
        self.assertTrue((ws_secondary / "vault" / "00-principles").is_dir())
        self.assertFalse((outside_cwd / ".runtime").exists())

    def test_a5_pipx_symlinked_path_execution_and_hook(self) -> None:
        site_packages = self.base / "pipx_site"
        shutil.copytree(
            REPO / "lever_secondbrain",
            site_packages / "lever_secondbrain",
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
        )
        shutil.copytree(
            REPO / "templates",
            site_packages / "lever_secondbrain" / "_templates",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

        venv_bin = self.base / "venv_bin"
        path_bin = self.base / "path_bin"
        venv_bin.mkdir()
        path_bin.mkdir()

        scripts: dict[str, str] = load_toml_file(REPO / "pyproject.toml")["project"]["scripts"]
        expected_names = {
            "secondbrain",
            "secondbrain-init",
            "secondbrain-mcp",
            "secondbrain-health",
            "secondbrain-capture",
            "secondbrain-recall",
        }
        self.assertEqual(set(scripts.keys()), expected_names)

        for name, entry_spec in scripts.items():
            mod_name, fn_name = entry_spec.split(":", 1)
            if os.name == "nt":
                py_target = venv_bin / f"{name}_entry.py"
                py_target.write_text(
                    "import sys\n"
                    f"sys.path.insert(0, {json.dumps(str(site_packages))})\n"
                    f"from {mod_name} import {fn_name} as _entry\n"
                    "if __name__ == '__main__':\n"
                    "    sys.exit(_entry())\n",
                    encoding="utf-8",
                )
                launcher = path_bin / f"{name}.cmd"
                launcher.write_text(f'@echo off\r\n"{sys.executable}" "{py_target}" %*\r\n', encoding="utf-8")
            else:
                target = venv_bin / name
                target.write_text(
                    f"#!{sys.executable}\n"
                    "import sys\n"
                    f"sys.path.insert(0, {json.dumps(str(site_packages))})\n"
                    f"from {mod_name} import {fn_name} as _entry\n"
                    "if __name__ == '__main__':\n"
                    "    sys.exit(_entry())\n",
                    encoding="utf-8",
                )
                target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                os.symlink(target, path_bin / name)

        ws = self.base / "pipx_ws"
        ws.mkdir()
        home_dir = self.base / "pipx_home"
        home_dir.mkdir()
        env = self._clean_env(extra={"PYTHONDONTWRITEBYTECODE": "1"}, home=home_dir)
        env["PATH"] = str(path_bin) + os.pathsep + env.get("PATH", "")

        for name in expected_names:
            resolved = shutil.which(name, path=env["PATH"])
            self.assertIsNotNone(resolved, f"{name} not found on isolated PATH")
            self.assertEqual(Path(resolved).parent.resolve(), path_bin.resolve())

        def _run_path(prog: str, args: list[str], *, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
            exe_cmd = str(path_bin / f"{prog}.cmd") if os.name == "nt" else prog
            return subprocess.run(
                [exe_cmd, *args],
                cwd=str(ws),
                env=env,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

        for prog, args in (
            ("secondbrain-init", ["--json"]),
            ("secondbrain-capture", ["append", "pipx shortcut note", "--json"]),
            ("secondbrain", ["capture", "append", "pipx symlink note", "--json"]),
            ("secondbrain", ["state", "pref", "set", "pipx.test", "ok", "--source", "pipx-e2e"]),
            ("secondbrain", ["note", "--source", "pipx-note", "pipx quick note"]),
            ("secondbrain-recall", ["index", "--json"]),
            ("secondbrain-recall", ["brief", "--json"]),
            ("secondbrain", ["query-server", "--help"]),
            ("secondbrain", ["sync", "--help"]),
            ("secondbrain", ["migrate-v1", "--help"]),
            ("secondbrain", ["watch-once", "--help"]),
        ):
            proc = _run_path(prog, args)
            self.assertEqual(proc.returncode, 0, f"{[prog, *args]} failed:\n{proc.stdout}\n{proc.stderr}")

        dlg_in = json.dumps({
            "timestamp": "2026-12-30T10:00:00",
            "content": "pipx dialogue smoke",
            "source": "pipx-dlg",
            "role": "user",
        }) + "\n"
        dlg_proc = _run_path("secondbrain", ["dialogue"], stdin_text=dlg_in)
        self.assertEqual(dlg_proc.returncode, 0, f"dialogue failed:\n{dlg_proc.stdout}\n{dlg_proc.stderr}")
        self.assertIn("written=1", dlg_proc.stdout)

        for prog, args in (
            ("secondbrain", ["state", "index"]),
            ("secondbrain", ["safeguards", "integrity", "init", "--json"]),
            ("secondbrain-health", ["--json"]),
            ("secondbrain", ["health", "--json"]),
        ):
            proc = _run_path(prog, args)
            self.assertEqual(proc.returncode, 0, f"{[prog, *args]} failed:\n{proc.stdout}\n{proc.stderr}")
            if "health" in prog or (args and args[0] == "health"):
                self.assertEqual(json.loads(proc.stdout)["status"], "ok")

        hook_proc = _run_path("secondbrain", ["hook", "--format", "json"])
        self.assertEqual(hook_proc.returncode, 0, f"hook failed:\n{hook_proc.stdout}\n{hook_proc.stderr}")
        ctx = json.loads(hook_proc.stdout)["additionalContext"]
        self.assertIn("[Manifest]", ctx)
        self.assertIn("pipx.test", ctx)

        mcp_reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "pipx-test", "version": "1.0"}}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "pipx dry thought", "dry_run": True}}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {}}}),
        ]) + "\n"
        mcp_proc = _run_path("secondbrain-mcp", [], stdin_text=mcp_reqs)
        self.assertEqual(mcp_proc.returncode, 0, f"secondbrain-mcp failed:\n{mcp_proc.stdout}\n{mcp_proc.stderr}")
        mcp_resps = [json.loads(ln) for ln in mcp_proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(mcp_resps), 3)
        self.assertFalse(mcp_resps[1]["result"].get("isError", False))
        self.assertIn("[Manifest]", mcp_resps[2]["result"]["content"][0]["text"])

    def test_a6_zero_history_discover_and_demo_lifecycle(self) -> None:
        ws = self.base / "zero_history_ws"
        ws.mkdir()
        empty_home = self.base / "empty_home"
        empty_home.mkdir()
        env = self._clean_env(extra={"PYTHONPATH": str(REPO)}, home=empty_home)

        p_init = _run_py(["-m", "lever_secondbrain", "--root", str(ws), "init", "--json"], cwd=ws, env=env)
        self.assertEqual(p_init.returncode, 0, p_init.stderr)

        # Zero-history discover --write-config must skip cleanly without writing broken config
        p_disc = _run_py(
            ["-m", "lever_secondbrain", "--root", str(ws), "capture", "discover", "--write-config", "--json"],
            cwd=ws,
            env=env,
        )
        self.assertEqual(p_disc.returncode, 0, p_disc.stderr)
        disc_rep = json.loads(p_disc.stdout)
        self.assertFalse(disc_rep["config_written"])
        self.assertEqual(disc_rep["write_skipped_reason"], "no_sources_discovered")

        # --demo populates .runtime/demo-vault/ while leaving vault/01-memory untouched
        p_demo = _run_py(["-m", "lever_secondbrain", "--root", str(ws), "init", "--demo", "--json"], cwd=ws, env=env)
        self.assertEqual(p_demo.returncode, 0, p_demo.stderr)
        demo_rep = json.loads(p_demo.stdout)
        self.assertTrue(demo_rep["ok"])
        demo_dir = Path(demo_rep["demo_dir"])
        self.assertTrue((demo_dir / ".sb-demo-marker").is_file())
        self.assertEqual(list((ws / "vault" / "01-memory").rglob("*.md")), [])

        # --clean-demo removes sandbox cleanly
        p_clean = _run_py(["-m", "lever_secondbrain", "--root", str(ws), "init", "--clean-demo", "--json"], cwd=ws, env=env)
        self.assertEqual(p_clean.returncode, 0, p_clean.stderr)
        clean_rep = json.loads(p_clean.stdout)
        self.assertTrue(clean_rep["removed"])
        self.assertFalse(demo_dir.exists())


class GroupBCrossPlatformTomlUtf8AndLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_b4_toml_fallback_quoted_headers_multiline_booleans_and_inline_tables(self) -> None:
        sample = (
            '[projects."/a[1]"]\n'
            'trust_level = "trusted"\n\n'
            '[plugins."p@x"]\n'
            'enabled = true\n\n'
            '[mcp_servers."secondbrain"]\n'
            'command = "secondbrain-mcp"\n'
            'flags = [true, false]\n'
            'meta = { mode = "stdio", opts = { safe = true, tags = ["a", "b"] } }\n'
            'notes = """\n'
            'line 1 # literal hash\n'
            'line 2\n'
            '"""\n'
        )
        parsed = parse_toml_fallback(sample)
        self.assertEqual(parsed["projects"]["/a[1]"]["trust_level"], "trusted")
        self.assertIs(parsed["plugins"]["p@x"]["enabled"], True)
        self.assertEqual(parsed["mcp_servers"]["secondbrain"]["flags"], [True, False])
        self.assertEqual(parsed["mcp_servers"]["secondbrain"]["meta"]["opts"]["safe"], True)
        self.assertIn("# literal hash", parsed["mcp_servers"]["secondbrain"]["notes"])

        with self.assertRaises(ValueError):
            parse_toml_fallback("dup = 1\ndup = 2\n")

    def test_b3_ensure_utf8_stdio_handles_cp1252_and_gbk_streams(self) -> None:
        bilingual_payload = json.dumps({"zh": "第二大脑验收测试", "emoji": "✓"}, ensure_ascii=False)
        for enc in ("cp1252", "gbk"):
            with self.subTest(encoding=enc):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=enc, errors="strict")
                ensure_utf8_stdio([stream])
                stream.write(bilingual_payload + "\n")
                stream.flush()
                decoded = raw.getvalue().decode("utf-8")
                self.assertIn("第二大脑验收测试", decoded)
                self.assertIn("✓", decoded)

        # Stub stream without reconfigure() must not raise
        ensure_utf8_stdio([object(), io.StringIO()])

    def test_b3_windows_register_capture_task_ps1_accepts_wheel_workspace(self) -> None:
        ps1_path = REPO / "templates" / "windows" / "register_capture_task.ps1"
        ps1_text = ps1_path.read_text(encoding="utf-8")
        # Accepts either source checkout OR wheel workspace (.runtime / vault)
        self.assertIn('lever_secondbrain\\capture\\cli.py', ps1_text)
        self.assertIn('Join-Path $ResolvedRepo ".runtime"', ps1_text)
        self.assertIn('Join-Path $ResolvedRepo "vault"', ps1_text)
        self.assertIn("($IsCheckout -or $IsWorkspace)", ps1_text)

        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh:  # pragma: no cover - verified on Windows CI / machines with PowerShell
            proc = subprocess.run(
                [
                    pwsh,
                    "-NoProfile",
                    "-Command",
                    f"$err=$null; [void][System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$null, [ref]$err); if ($err.Count -gt 0) {{ $err | Out-String; exit 1 }}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_b3_upper_index_shared_read_lock_concurrency(self) -> None:
        ws = self.base / "upper_lock_ws"
        _seed_workspace(ws, text="Concurrent upper index test entry.")

        num_readers = 4
        write_target = 6
        min_reads_per_reader = 3
        start_barrier = threading.Barrier(num_readers + 1, timeout=10.0)
        readers_active = threading.Event()
        stop = threading.Event()
        counter_lock = threading.Lock()
        read_counts = [0] * num_readers
        write_count = 0
        errors: list[BaseException] = []

        def reader(idx: int) -> None:
            try:
                start_barrier.wait()
                while not stop.is_set() or read_counts[idx] < min_reads_per_reader:
                    st = UI.status(repo_root=ws)
                    res = UI.search_upper(repo_root=ws, query="principles")
                    if not st.get("exists") or res.get("source") != "disk":
                        raise AssertionError(f"Unexpected reader result: st={st}, res={res}")
                    with counter_lock:
                        read_counts[idx] += 1
                        if sum(read_counts) >= num_readers:
                            readers_active.set()
                    time.sleep(0.001)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        def writer() -> None:
            nonlocal write_count
            try:
                start_barrier.wait()
                if not readers_active.wait(timeout=5.0):
                    raise AssertionError("Readers did not become active in time for overlap")
                for _ in range(write_target):
                    rep = UI.index_upper(repo_root=ws)
                    if not rep.get("exists") or int(rep.get("doc_count") or 0) < 1:
                        raise AssertionError(f"Unexpected writer result: {rep}")
                    with counter_lock:
                        write_count += 1
                    time.sleep(0.002)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                stop.set()

        readers = [threading.Thread(target=reader, args=(i,)) for i in range(num_readers)]
        w_thread = threading.Thread(target=writer)
        for th in readers:
            th.start()
        w_thread.start()
        w_thread.join(timeout=20)
        stop.set()
        for th in readers:
            th.join(timeout=20)
        self.assertFalse(w_thread.is_alive(), "Writer thread timed out")
        self.assertTrue(all(not th.is_alive() for th in readers), "Reader thread timed out")
        self.assertEqual(errors, [], f"Concurrent upper_index read/write failed: {errors}")
        self.assertTrue(readers_active.is_set(), "Readers and writer did not overlap")
        self.assertEqual(write_count, write_target)
        self.assertGreaterEqual(sum(read_counts), num_readers * min_reads_per_reader)
        for i, cnt in enumerate(read_counts):
            self.assertGreaterEqual(cnt, min_reads_per_reader, f"Reader {i} completed only {cnt} reads")


class GroupCUpgradePreservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.ws = self.base / "ws"
        self.home = self.base / "home"
        self.home.mkdir()
        self.coord = _seed_workspace(self.ws, text="Existing vault entry prior to upgrade.")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_c2_v010_to_v012_all_seven_hosts_mcp_upgrade_preserves_third_party_and_secrets(self) -> None:
        for idx, host in enumerate(init_mod.SUPPORTED_HOSTS):
            with self.subTest(host=host):
                host_home = self.base / f"home_{host}"
                host_home.mkdir(exist_ok=True)
                cfg_path = init_mod.default_host_config_path(host, home=host_home)
                cfg_path.parent.mkdir(parents=True, exist_ok=True)
                secret_val = f"SYNTHETIC_HOST_SECRET_{idx}_XYZ"

                if host == "codex":
                    cfg_path.write_text(
                        '[projects."/tmp/work[1]"]\n'
                        'trust_level = "trusted"\n\n'
                        '[mcp_servers."secondbrain"]\n'
                        'command = "/old/python"\n'
                        'args = ["-m", "engine.mcp.server"]\n\n'
                        '[mcp_servers.third_party_tool]\n'
                        'command = "npx"\n'
                        'args = ["-y", "example-mcp"]\n\n'
                        '[mcp_servers.third_party_tool.env]\n'
                        f'API_KEY = "{secret_val}"\n',
                        encoding="utf-8",
                    )
                else:
                    cfg_path.write_text(
                        json.dumps({
                            "otherTopLevel": {"keep": True},
                            "mcpServers": {
                                "secondbrain": {
                                    "command": "/old/python",
                                    "args": ["-m", "engine.mcp.server"],
                                },
                                "third_party_tool": {
                                    "command": "npx",
                                    "args": ["-y", "example-mcp"],
                                    "env": {"API_KEY": secret_val},
                                },
                            },
                        }, indent=2) + "\n",
                        encoding="utf-8",
                    )

                dry = init_mod.install_mcp_config(host, repo_root=self.ws, config_path=cfg_path, apply=False, home=host_home)
                self.assertTrue(dry["ok"])
                self.assertNotIn(secret_val, dry["diff"])
                self.assertNotIn(secret_val, dry["merged_content"])

                applied = init_mod.install_mcp_config(host, repo_root=self.ws, config_path=cfg_path, apply=True, home=host_home)
                self.assertTrue(applied["applied"])
                self.assertTrue(Path(applied["backup_path"]).is_file())
                self.assertIn("third_party_tool", applied["preserved_servers"])

                if host == "codex":
                    parsed = load_toml_file(cfg_path)
                    self.assertEqual(parsed["projects"]["/tmp/work[1]"]["trust_level"], "trusted")
                    self.assertEqual(parsed["mcp_servers"]["third_party_tool"]["env"]["API_KEY"], secret_val)
                    self.assertIn("lever_secondbrain.mcp.server", parsed["mcp_servers"]["secondbrain"]["args"])
                else:
                    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
                    self.assertEqual(parsed["otherTopLevel"], {"keep": True})
                    self.assertEqual(parsed["mcpServers"]["third_party_tool"]["env"]["API_KEY"], secret_val)
                    self.assertIn("lever_secondbrain.mcp.server", parsed["mcpServers"]["secondbrain"]["args"])

    def test_c2_v010_macos_launchd_plist_upgrade_and_uninstall(self) -> None:
        plist_path = self.home / "Library" / "LaunchAgents" / f"{init_mod.MACOS_LAUNCHD_LABEL}.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_path.write_bytes(
            plistlib.dumps({
                "Label": init_mod.MACOS_LAUNCHD_LABEL,
                "ProgramArguments": ["/usr/bin/python3", "-m", "engine.capture.cli", "tick"],
                "StartInterval": 120,
            })
        )
        with mock.patch.object(
            init_mod.subprocess,
            "run",
            side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
        ):
            up = init_mod.install_scheduler(
                repo_root=self.ws,
                interval_minutes=2,
                apply=True,
                python_executable="/opt/py/bin/python3",
                home=self.home,
                os_name="Darwin",
            )
            self.assertTrue(up["applied"])
            upgraded = plistlib.loads(plist_path.read_bytes())
            self.assertIn("lever_secondbrain.capture.cli", upgraded["ProgramArguments"])
            self.assertNotIn("engine.capture.cli", upgraded["ProgramArguments"])

            un = init_mod.uninstall_scheduler(repo_root=self.ws, apply=True, home=self.home, os_name="Darwin")
            self.assertTrue(un["applied"])
            self.assertFalse(plist_path.exists())

    def test_c2_v010_local_adapter_engine_import_migration_hint(self) -> None:
        adapters_dir = self.ws / ".runtime" / "adapters"
        adapters_dir.mkdir(parents=True, exist_ok=True)
        (adapters_dir / "old_custom.py").write_text("from engine.capture.writer import CaptureEntry\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            capture_registry.load_local_adapter("local:old_custom", repo_root=self.ws)
        self.assertIn("engine.*", str(ctx.exception))
        self.assertIn("lever_secondbrain.*", str(ctx.exception))

    def test_c3_v011_to_v012_existing_vault_and_state_preserved(self) -> None:
        mem_file_rel, _ = self.coord.split("#", 1)
        mem_file = memory_dir(self.ws) / mem_file_rel
        before_mem = mem_file.read_text(encoding="utf-8")
        before_pref = PREFS.get_pref("acceptance.mode", repo_root=self.ws)
        self.assertEqual(before_pref["value"], "verified")

        # Re-run init (simulating upgrade in place)
        rep = init_mod.init_workspace(repo_root=self.ws, lang="en")
        self.assertTrue(rep["ok"])
        self.assertEqual(mem_file.read_text(encoding="utf-8"), before_mem)
        self.assertEqual(PREFS.get_pref("acceptance.mode", repo_root=self.ws)["value"], "verified")
        self.assertTrue(IG.verify_integrity(repo_root=self.ws)["ok"])


class GroupDDispatcherMcpDryRunAndWorkBuddyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = (Path(self.tmp.name) / "ws").resolve()
        self.coord = _seed_workspace(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_d_dispatcher_root_before_after_and_jobs_double_dash(self) -> None:
        for argv in (
            ["--root", str(self.ws), "init", "--json"],
            ["init", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "health", "--json"],
            ["health", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "capture", "list", "--json"],
            ["capture", "list", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "recall", "manifest", "--json"],
            ["recall", "manifest", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "state", "status", "--skip-hindsight"],
            ["state", "status", "--root", str(self.ws), "--skip-hindsight"],
            ["--root", str(self.ws), "views", "build", "--date", "2026-12-28", "--dry-run", "--json"],
            ["views", "build", "--date", "2026-12-28", "--root", str(self.ws), "--dry-run", "--json"],
            ["--root", str(self.ws), "knowledge", "status"],
            ["knowledge", "status", "--root", str(self.ws)],
            ["--root", str(self.ws), "integrity", "status", "--json"],
            ["safeguards", "integrity", "status", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "backup", "status", "--json"],
            ["backup", "status", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "assets", "list", "--json"],
            ["assets", "list", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "media", "list", "--json"],
            ["media", "list", "--root", str(self.ws), "--json"],
            ["--root", str(self.ws), "query", "sessions", "--local"],
            ["query", "sessions", "--root", str(self.ws), "--local"],
            ["--root", str(self.ws), "models"],
            ["models", "--root", str(self.ws)],
            ["--root", str(self.ws), "jobs", "status"],
            ["jobs", "status", "--root", str(self.ws)],
            ["--root", str(self.ws), "hook", "--format", "json"],
        ):
            with self.subTest(argv=argv):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = sb_cli.main(argv)
                self.assertEqual(rc, 0, f"Dispatcher failed for {argv}")

        # Verify jobs run TASK --root DIR -- cmd passes child --flag untouched
        out = io.StringIO()
        child = [sys.executable, "-c", "import sys; print('|'.join(sys.argv[1:]))", "--root", "/ignored"]
        with mock.patch("sys.stdout", out):
            rc_job = sb_cli.main(["jobs", "run", "d13_task", "--root", str(self.ws), "--", *child])
        self.assertEqual(rc_job, 0)
        self.assertEqual(JOBS.load_status(self.ws, "d13_task")["job"]["status"], "ok")

    @staticmethod
    def _snapshot_workspace(root: Path) -> tuple[dict[str, tuple[int, str]], set[str]]:
        files: dict[str, tuple[int, str]] = {}
        dirs: set[str] = set()
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root).as_posix()
            if p.is_dir():
                dirs.add(rel)
            elif p.is_file():
                data = p.read_bytes()
                files[rel] = (len(data), hashlib.sha256(data).hexdigest())
        return files, dirs

    def test_d5_mcp_local_sb_capture_thought_dry_run_writes_zero_files(self) -> None:
        files_before, dirs_before = self._snapshot_workspace(self.ws)

        srv = mcp_server.SecondBrainMCPServer(repo_root=self.ws, caller="acc-dry", err_stream=io.StringIO())
        resp = srv.handle_request({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "sb_capture",
                "arguments": {"kind": "thought", "text": "Should never hit disk", "dry_run": True},
            },
        })
        assert resp is not None
        self.assertFalse(resp["result"].get("isError", False))
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(body["status"], "dry_run")
        self.assertTrue(body["dry_run"])

        files_after, dirs_after = self._snapshot_workspace(self.ws)
        new_dirs = dirs_after - dirs_before
        removed_dirs = dirs_before - dirs_after
        added_files = set(files_after) - set(files_before)
        removed_files = set(files_before) - set(files_after)
        modified_files = {
            rel for rel in (set(files_before) & set(files_after)) if files_before[rel] != files_after[rel]
        }

        # Only MCP's read/call audit trail (.runtime/logs/recall_audit.jsonl) may be appended/created.
        self.assertEqual(removed_dirs, set(), f"Unexpected removed dirs: {sorted(removed_dirs)}")
        self.assertEqual(removed_files, set(), f"Unexpected removed files: {sorted(removed_files)}")
        self.assertTrue(new_dirs <= {".runtime/logs"}, f"Unexpected new dirs during dry_run: {sorted(new_dirs)}")
        self.assertTrue(
            added_files <= {".runtime/logs/recall_audit.jsonl"},
            f"Unexpected new files during dry_run: {sorted(added_files)}",
        )
        self.assertTrue(
            modified_files <= {".runtime/logs/recall_audit.jsonl"},
            f"Unexpected modified files during dry_run: {sorted(modified_files)}",
        )
        touched = new_dirs | added_files | modified_files | removed_files | removed_dirs
        for forbidden_prefix in ("vault", ".runtime/state", ".runtime/locks"):
            bad = [
                rel
                for rel in touched
                if rel == forbidden_prefix or rel.startswith(f"{forbidden_prefix}/")
            ]
            self.assertEqual(bad, [], f"dry_run must not touch {forbidden_prefix}: {bad}")

    def test_d3_workbuddy_filtered_noise_and_non_flapping_alerts(self) -> None:
        wb_dir = self.ws / "wb_src"
        wb_dir.mkdir()
        wb_file = wb_dir / "sched.jsonl"
        wb_file.write_text(
            json.dumps({
                "type": "message",
                "id": "u1",
                "sessionId": "s-wb",
                "timestamp": 1798400001000,
                "role": "user",
                "providerData": {"__codebuddyInitiator": "agent", "__codebuddyInteractionType": "schedule"},
                "content": "<user_query>Automated cron prompt</user_query>",
            }) + "\n",
            encoding="utf-8",
        )
        res = WorkBuddyAdapter().parse_path(wb_dir)
        self.assertEqual(res.entries, [])
        self.assertEqual(res.filtered_noise, 1)

        # Throttled failing source retains alert across skipped_interval ticks
        broken = self.ws / "broken_codex"
        broken.mkdir()
        bf = broken / "rollout-2026-12-28-11111111-2222-3333-4444-555555555555.jsonl"
        bf.write_text(json.dumps({"type": "unknown_x"}) + "\n", encoding="utf-8")
        cfg = self.ws / ".runtime" / "capture_sources.toml"
        cfg.write_text(
            "[[source]]\n"
            'adapter = "codex"\n'
            f'src = {json.dumps(str(broken))}\n'
            'source = "broken-src"\n'
            "interval_seconds = 3600\n",
            encoding="utf-8",
        )
        capture_cli.run_tick(config_path=cfg, repo_root=self.ws)
        st_path = capture_cli.sources_status_path(self.ws)
        st = json.loads(st_path.read_text(encoding="utf-8"))
        old_iso = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=7200)).isoformat(timespec="seconds")
        for rec in st["sources"].values():
            rec["last_ok_at"] = old_iso
        st_path.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
        with bf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "unknown_x", "n": 2}) + "\n")
        _, r2 = capture_cli.run_tick(config_path=cfg, repo_root=self.ws)
        self.assertEqual(len(r2["probe_alerts"]), 1)

        _, r3 = capture_cli.run_tick(config_path=cfg, repo_root=self.ws)
        self.assertEqual(r3["sources"][0]["status"], "skipped_interval")
        self.assertEqual(len(r3["probe_alerts"]), 1)
        self.assertEqual(len(HEALTH.collect_health(self.ws)["capture"]["source_alerts"]), 1)


class GroupEDocsLinksAndVersionParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = (Path(self.tmp.name) / "ws").resolve()
        _seed_workspace(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_e1_user_manual_fixed_commands_and_deployment_step_counts(self) -> None:
        for rel in ("docs/USER_MANUAL.md", "docs/zh-CN/USER_MANUAL.md"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn("safeguards.cli audit --date 2026-12-28 --days 28 --dry-run", text)
            self.assertIn("backup.cli verify --archive /path/to/snapshot.tar.zst.age --identity /path/to/key.txt --json", text)
            self.assertIn("capture.sync flush --remote https://hub.example.invalid", text)
            self.assertIn("query.cli range --from 2026-01-01 --to 2026-12-31 --role user,note", text)
            self.assertIn("safeguards.cli promote-scan", text)
            # Ensure broken flags were removed
            self.assertNotIn("--snapshot", text)
            self.assertNotIn("capture.sync flush --hub-url", text)

        # Execute the 5 fixed commands via live CLIs (argparse/help/dry-run/local)
        with mock.patch("sys.stdout", io.StringIO()):
            today_str = dt.datetime.now().strftime("%Y-%m-%d")
            self.assertEqual(
                safeguards_cli.main(["--root", str(self.ws), "audit", "--date", today_str, "--days", "1", "--dry-run"]),
                0,
            )
            self.assertEqual(
                safeguards_cli.main(["--root", str(self.ws), "audit", "--date", "2026-12-28", "--days", "28", "--dry-run", "--full-backfill"]),
                0,
            )
            self.assertEqual(
                query_cli.main(["--root", str(self.ws), "range", "--from", "2026-01-01 00:00", "--to", "2026-12-31 23:59", "--role", "user,note", "--local"]),
                0,
            )
            self.assertEqual(
                safeguards_cli.main(["--root", str(self.ws), "promote-scan", "--dry-run"]),
                0,
            )
            self.assertEqual(
                capture_sync.main(["--root", str(self.ws), "flush", "--remote", "https://hub.example.invalid", "--dry-run"]),
                0,
            )
        with self.assertRaises(SystemExit) as cm_bkp:
            with mock.patch("sys.stdout", io.StringIO()):
                backup_cli.main(["verify", "--help"])
        self.assertEqual(cm_bkp.exception.code, 0)

        # Verify DEPLOYMENT.md (EN/ZH) mentions 8 nightly / 4 monthly steps
        dep_en = (REPO / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8").lower()
        self.assertIn("eight steps", dep_en)
        self.assertIn("four steps", dep_en)
        self.assertIn("integrity-check", dep_en)
        self.assertIn("media-audit", dep_en)

        dep_zh = (REPO / "docs" / "zh-CN" / "DEPLOYMENT.md").read_text(encoding="utf-8")
        self.assertIn("八步", dep_zh)
        self.assertIn("四步", dep_zh)
        self.assertIn("integrity-check", dep_zh)
        self.assertIn("media-audit", dep_zh)

    def test_e2_readme_body_links_and_cross_file_version_parity(self) -> None:
        readme_lines = (REPO / "README.md").read_text(encoding="utf-8").splitlines()
        self.assertTrue(readme_lines[0].startswith("English | [简体中文](README.zh-CN.md)"))
        body = "\n".join(readme_lines[1:])
        # Strip fenced code blocks before checking Markdown links
        body_no_code = re.sub(r"```.*?```", "", body, flags=re.DOTALL)
        links = re.findall(r"(?<!!)\[[^\]]+\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", body_no_code)
        self.assertGreater(len(links), 5)
        for target in links:
            self.assertTrue(
                target.startswith(("https://", "http://", "#")),
                f"README.md body link must be PyPI-safe absolute/anchor URL, got: {target!r}",
            )

        # Cross-file version parity
        expected_ver = lever_secondbrain.__version__
        self.assertRegex(expected_ver, r"^\d+\.\d+\.\d+$")
        pyproj = load_toml_file(REPO / "pyproject.toml")
        self.assertEqual(pyproj["project"]["version"], expected_ver)
        server_json = json.loads((REPO / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(server_json["version"], expected_ver)
        self.assertEqual(server_json["packages"][0]["version"], expected_ver)
        plugin_json = json.loads((REPO / "templates" / "plugins" / "agy-secondbrain" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin_json["version"], expected_ver)
        self.assertEqual(mcp_server.SERVER_VERSION, expected_ver)


if __name__ == "__main__":
    unittest.main()
