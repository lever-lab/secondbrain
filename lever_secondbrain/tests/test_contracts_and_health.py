#!/usr/bin/env python3
"""Contract drift checks for lever_secondbrain.runtime.contracts and health monitoring tests.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import ast
import builtins
import datetime as dt
import importlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lever_secondbrain import cli as CLI
from lever_secondbrain.runtime import contracts as C
from lever_secondbrain.runtime import health as H

REPO = Path(__file__).resolve().parents[2]


def _declared_subcommands(module_name: str) -> set[str]:
    mod = importlib.import_module(module_name)
    src_path = Path(mod.__file__ or "")
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))

    def _assigned_names(node: ast.AST) -> list[str]:
        if isinstance(node, ast.Assign):
            return [t.id for t in node.targets if isinstance(t, ast.Name)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            return [node.target.id]
        return []

    root_parsers: set[str] = set()
    for node in ast.walk(tree):
        val = getattr(node, "value", None)
        if isinstance(val, ast.Call):
            fn = val.func
            if (
                (isinstance(fn, ast.Attribute) and fn.attr == "ArgumentParser")
                or (isinstance(fn, ast.Name) and fn.id == "ArgumentParser")
            ):
                root_parsers.update(_assigned_names(node))

    top_subparser_vars: set[str] = set()
    for node in ast.walk(tree):
        val = getattr(node, "value", None)
        if isinstance(val, ast.Call):
            fn = val.func
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr == "add_subparsers"
                and isinstance(fn.value, ast.Name)
                and fn.value.id in root_parsers
            ):
                top_subparser_vars.update(_assigned_names(node))

    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in top_subparser_vars
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.add(node.args[0].value)
    return found


class ContractRegistryDriftTests(unittest.TestCase):
    def test_all_registered_pipelines_clis_subcommands_and_skills_exist(self) -> None:
        names = [p.name for p in C.PIPELINES]
        self.assertEqual(names, ["store", "capture", "query", "cognition", "safeguards", "backup"])
        pipeline_set = set(names)

        for pipe in C.PIPELINES:
            all_clis = ((pipe.cli_module, pipe.cli_subcommands),) + pipe.extra_clis
            for mod_name, expected_cmds in all_clis:
                mod = importlib.import_module(mod_name)
                self.assertTrue(callable(getattr(mod, "main", None)), f"{mod_name}.main missing")
                actual_cmds = _declared_subcommands(mod_name)
                missing = sorted(set(expected_cmds) - actual_cmds)
                extra = sorted(actual_cmds - set(expected_cmds))
                self.assertEqual(missing, [], f"{mod_name} missing declared subcommands: {missing}")
                self.assertEqual(extra, [], f"{mod_name} has unregistered top-level subcommands: {extra}")
            for skill_rel in pipe.skills:
                self.assertTrue((REPO / skill_rel).is_file(), f"missing skill: {skill_rel}")
            self.assertTrue(pipe.modes, f"{pipe.name} has empty modes")

        for job in C.PERIODIC_JOBS:
            self.assertIn(job.pipeline, pipeline_set)
            self.assertTrue(job.task_keys, f"{job.name} has no task_keys")
            if job.max_age_hours is not None:
                self.assertGreater(job.max_age_hours, 0)
            self.assertTrue(job.modes)

    def test_all_emitted_periodic_task_keys_are_registered_in_contracts(self) -> None:
        registered = {key for job in C.PERIODIC_JOBS for key in job.task_keys}
        optional_non_periodic = {"state.sync-hindsight"}

        emitted_shell: set[str] = set()
        run_locked_re = re.compile(r'run_locked_job\.sh"?\s+"?([A-Za-z0-9][A-Za-z0-9._-]*)')
        run_step_re = re.compile(r'^\s*run_step\s+"?([A-Za-z0-9][A-Za-z0-9._-]*)', re.M)
        for sh in sorted((REPO / "scripts" / "jobs").glob("*.sh")):
            text = sh.read_text(encoding="utf-8")
            emitted_shell.update(run_locked_re.findall(text))
            emitted_shell.update(run_step_re.findall(text))
        missing_shell = sorted(emitted_shell - registered)
        self.assertEqual(missing_shell, [], f"unregistered shell job keys: {missing_shell}")
        self.assertTrue(emitted_shell)

        emitted_py: set[str] = set()
        for py in sorted((REPO / "lever_secondbrain").rglob("*.py")):
            if "tests" in py.parts:
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in tree.body:
                if (
                    isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "JOB_TASK" for t in node.targets)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    emitted_py.add(node.value.value)
        missing_py = sorted(emitted_py - registered - optional_non_periodic)
        self.assertEqual(missing_py, [], f"unregistered Python JOB_TASK keys: {missing_py}")
        self.assertTrue(emitted_py)

    def test_capture_source_kinds_contract_matches_adapter_base(self) -> None:
        from lever_secondbrain.capture.adapters import base as adapter_base

        self.assertEqual(C.CAPTURE_SOURCE_KINDS, adapter_base.SOURCE_KINDS)

    def test_cli_dispatcher_registers_planes_seal_and_gc(self) -> None:
        for cmd in ("planes", "seal", "gc"):
            self.assertIn(cmd, CLI._DISPATCH_MAP)
        help_text = CLI._format_help()
        for cmd in ("planes", "seal", "gc"):
            self.assertIn(cmd, help_text)

    def test_hook_format_agy_emits_inject_steps_and_empty_dict_on_missing_root(self) -> None:
        import contextlib
        import io
        from lever_secondbrain.runtime import hook as runtime_hook

        with tempfile.TemporaryDirectory() as td:
            root = (Path(td) / "repo").resolve()
            (root / "lever_secondbrain").mkdir(parents=True)
            (root / "vault" / "01-memory").mkdir(parents=True)
            (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
            (root / ".runtime" / "state").mkdir(parents=True)
            shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = runtime_hook.main(["--root", str(root), "--format", "agy"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertIn("injectSteps", payload)
            self.assertEqual(len(payload["injectSteps"]), 1)
            msg = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[Manifest]", msg)

            missing = Path(td) / "does-not-exist"
            buf_empty = io.StringIO()
            with contextlib.redirect_stdout(buf_empty):
                rc_empty = runtime_hook.main(["--root", str(root), "--require-mount", str(missing), "--format", "agy"])
            self.assertEqual(rc_empty, 0)
            self.assertEqual(json.loads(buf_empty.getvalue()), {})

            buf_missing_root = io.StringIO()
            with contextlib.redirect_stdout(buf_missing_root):
                rc_missing = runtime_hook.main(["--root", str(missing), "--format", "agy"])
            self.assertEqual(rc_missing, 0)
            self.assertEqual(json.loads(buf_missing_root.getvalue()), {})


class HealthContractMonitoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / ".runtime" / "state").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_jobs(self, jobs: dict) -> None:
        path = self.root / ".runtime" / "state" / "jobs_status.json"
        path.write_text(json.dumps({"version": 1, "jobs": jobs}, indent=2) + "\n", encoding="utf-8")

    def _iso_hours_ago(self, hours: float) -> str:
        ts = dt.datetime.now().astimezone() - dt.timedelta(hours=hours)
        return ts.isoformat(timespec="seconds")

    def test_empty_fresh_vault_stays_ok(self) -> None:
        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "ok")
        self.assertEqual(rep["jobs"]["stale_jobs"], [])
        self.assertEqual(rep["jobs"]["dropped_entry_jobs"], [])
        self.assertEqual(rep["contracts"]["pipelines"], 6)
        self.assertIn("planes", rep)
        self.assertIn("seal", rep)
        self.assertIn("gc", rep)
        self.assertFalse(rep["planes"]["overrides_configured"])
        self.assertIn("vault/00-principles", rep["planes"]["immutable"])
        self.assertIn("vault/01-memory", rep["planes"]["immutable"])
        self.assertFalse(rep["seal"]["configured"])
        self.assertEqual(rep["seal"]["configured_mode"], "off")
        self.assertEqual(rep["gc"]["oversized_logs"], [])
        rendered = H._format_text(rep)
        self.assertIn("planes  :", rendered)
        self.assertIn("seal    :", rendered)
        self.assertIn("gc      :", rendered)

    def test_seal_configured_false_invariant_even_with_unsealed_files(self) -> None:
        from lever_secondbrain.state import fts as F

        mem_file = self.root / "vault" / "01-memory" / "dialogue" / "2020-01-01__agy.md"
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        mem_file.write_text(
            "---\nkind: dialogue\n---\n\n## [10:00] user · id:seal-inv-1\nhello\n",
            encoding="utf-8",
        )
        F.index_memory(repo_root=self.root)
        rep = H.collect_health(self.root)
        self.assertFalse(rep["seal"]["configured"])
        self.assertGreaterEqual(rep["seal"]["immutable_files"], 1)
        self.assertGreaterEqual(rep["seal"]["unsealed"], 1)
        self.assertEqual(rep["status"], "ok")
        self.assertFalse(any("seal" in w.lower() for w in rep["warnings"]))

    def test_seal_configured_soft_emits_warning_when_unsealed_outside_grace(self) -> None:
        from lever_secondbrain.state import fts as F

        mem_file = self.root / "vault" / "01-memory" / "dialogue" / "2020-01-01__agy.md"
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        mem_file.write_text(
            "---\nkind: dialogue\n---\n\n## [10:00] user · id:seal-warn-1\nhello\n",
            encoding="utf-8",
        )
        F.index_memory(repo_root=self.root)
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[seal]\nmode = \"soft\"\ngrace_days = 7\n",
            encoding="utf-8",
        )
        rep = H.collect_health(self.root)
        self.assertTrue(rep["seal"]["configured"])
        self.assertEqual(rep["seal"]["configured_mode"], "soft")
        self.assertGreaterEqual(rep["seal"]["unsealed_outside_grace"], 1)
        self.assertEqual(rep["status"], "attention")
        self.assertTrue(any("OS seal" in w and "outside grace" in w for w in rep["warnings"]))

    def test_gc_health_warnings_when_threshold_exceeded(self) -> None:
        def fake_collect_gc_status(root: Path, vault: Path | None = None) -> dict:
            return {
                "runtime_bytes": 12_000_000,
                "cursor_bytes": 6 * 1024 * 1024,
                "oversized_logs": [{"path": ".runtime/logs/jobs.log", "bytes": 6_000_000}],
                "idle_dirs_over_threshold": [{"name": "hindsight-data", "bytes": 200_000_000}],
                "temp_items_reclaimable": 2,
                "checklist_count": 3,
                "cursor_compactable_entries": 4,
            }

        with mock.patch("lever_secondbrain.runtime.gc.collect_gc_status", side_effect=fake_collect_gc_status):
            rep = H.collect_health(self.root)

        self.assertEqual(rep["status"], "attention")
        self.assertEqual(rep["gc"]["cursor_bytes"], 6 * 1024 * 1024)
        self.assertEqual(len(rep["gc"]["oversized_logs"]), 1)
        self.assertEqual(len(rep["gc"]["idle_dirs_over_threshold"]), 1)
        self.assertEqual(rep["gc"]["temp_items_reclaimable"], 2)
        self.assertEqual(rep["gc"]["checklist_count"], 3)
        self.assertTrue(any("oversized log" in w for w in rep["warnings"]))
        self.assertTrue(any("capture_cursor.json" in w for w in rep["warnings"]))
        self.assertTrue(any("idle .runtime" in w for w in rep["warnings"]))

    def test_gc_real_module_health_integration(self) -> None:
        logs_dir = self.root / ".runtime" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "jobs.log").write_text("x" * 128, encoding="utf-8")
        (self.root / ".runtime" / "hardening.toml").write_text(
            "[seal]\nmode = \"off\"\n\n[gc]\nlog_max_bytes = 64\n",
            encoding="utf-8",
        )
        (self.root / ".runtime" / "capture_cursor.json").write_text(
            json.dumps({
                "version": 1,
                "files": {
                    "agy|/tmp/sample.jsonl": {
                        "mtime_ns": 1000,
                        "size": 10,
                        "last_run_at": "2026-12-30T10:00:00+08:00",
                        "byte_offset": 10,
                        "meta": {"last_user_content": "legacy raw text"},
                    }
                },
            }),
            encoding="utf-8",
        )

        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "attention")
        self.assertTrue(rep["gc"]["available"])
        self.assertGreater(rep["gc"]["runtime_bytes"], 0)
        self.assertEqual(len(rep["gc"]["oversized_logs"]), 1)
        self.assertEqual(rep["gc"]["oversized_logs"][0]["name"], "jobs.log")
        self.assertEqual(rep["gc"]["cursor_compactable_entries"], 1)
        self.assertTrue(any("oversized log" in w for w in rep["warnings"]))

    def test_gc_import_error_reports_unavailable_and_attention(self) -> None:
        import lever_secondbrain.runtime as runtime_pkg

        had_attr = hasattr(runtime_pkg, "gc")
        orig_attr = getattr(runtime_pkg, "gc", None)
        if had_attr:
            delattr(runtime_pkg, "gc")
        try:
            with mock.patch.dict(sys.modules, {"lever_secondbrain.runtime.gc": None}):
                rep = H.collect_health(self.root)
        finally:
            if had_attr:
                setattr(runtime_pkg, "gc", orig_attr)

        self.assertEqual(rep["status"], "attention")
        self.assertIs(rep["gc"]["available"], False)
        self.assertIn("error", rep["gc"])
        self.assertTrue(rep["gc"]["error"])
        self.assertTrue(any("gc health unavailable" in w for w in rep["warnings"]))
        self.assertIn("available=false", H._format_text(rep))

    def test_gc_runtime_error_reports_unavailable_and_attention(self) -> None:
        with mock.patch(
            "lever_secondbrain.runtime.gc.collect_gc_status",
            side_effect=OSError("mock gc io failure"),
        ):
            rep = H.collect_health(self.root)

        self.assertEqual(rep["status"], "attention")
        self.assertIs(rep["gc"]["available"], False)
        self.assertIn("mock gc io failure", rep["gc"]["error"])
        self.assertTrue(any("gc status check error: mock gc io failure" in w for w in rep["warnings"]))

    def test_gc_oserror_on_import_reports_unavailable_and_attention(self) -> None:
        import lever_secondbrain.runtime as runtime_pkg

        had_attr = hasattr(runtime_pkg, "gc")
        orig_attr = getattr(runtime_pkg, "gc", None)
        orig_import = builtins.__import__
        if had_attr:
            delattr(runtime_pkg, "gc")

        def failing_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "lever_secondbrain.runtime" and fromlist and "gc" in fromlist:
                raise OSError("permission denied reading gc.py")
            if name == "lever_secondbrain.runtime.gc":
                raise OSError("permission denied reading gc.py")
            return orig_import(name, globals, locals, fromlist, level)

        try:
            with mock.patch.dict(sys.modules), mock.patch("builtins.__import__", side_effect=failing_import):
                sys.modules.pop("lever_secondbrain.runtime.gc", None)
                rep = H.collect_health(self.root)
        finally:
            if had_attr:
                setattr(runtime_pkg, "gc", orig_attr)

        self.assertEqual(rep["status"], "attention")
        self.assertIs(rep["gc"]["available"], False)
        self.assertIn("permission denied reading gc.py", rep["gc"]["error"])
        self.assertTrue(any("gc status check error: permission denied reading gc.py" in w for w in rep["warnings"]))

    def test_gc_import_error_inside_collect_gc_status_reports_unavailable(self) -> None:
        with mock.patch(
            "lever_secondbrain.runtime.gc.collect_gc_status",
            side_effect=ImportError("missing transitive dep"),
        ):
            rep = H.collect_health(self.root)

        self.assertEqual(rep["status"], "attention")
        self.assertIs(rep["gc"]["available"], False)
        self.assertIn("missing transitive dep", rep["gc"]["error"])
        self.assertTrue(any("gc health unavailable: missing transitive dep" in w for w in rep["warnings"]))

    def test_unconfigured_seal_exception_preserves_error_without_warning(self) -> None:
        with mock.patch(
            "lever_secondbrain.runtime.seal.seal_status",
            side_effect=OSError("mock seal io error"),
        ):
            rep_unconfigured = H.collect_health(self.root)

        self.assertEqual(rep_unconfigured["status"], "ok")
        self.assertIs(rep_unconfigured["seal"]["configured"], False)
        self.assertEqual(rep_unconfigured["seal"]["configured_mode"], "off")
        self.assertEqual(rep_unconfigured["seal"]["error"], "mock seal io error")
        self.assertFalse(any("seal" in w.lower() for w in rep_unconfigured["warnings"]))

        (self.root / ".runtime" / "hardening.toml").write_text(
            "[seal]\nmode = \"soft\"\ngrace_days = 7\n",
            encoding="utf-8",
        )
        with mock.patch(
            "lever_secondbrain.runtime.seal.seal_status",
            side_effect=OSError("mock seal io error"),
        ):
            rep_configured = H.collect_health(self.root)

        self.assertEqual(rep_configured["status"], "attention")
        self.assertIs(rep_configured["seal"]["configured"], True)
        self.assertEqual(rep_configured["seal"]["configured_mode"], "soft")
        self.assertEqual(rep_configured["seal"]["error"], "mock seal io error")
        self.assertTrue(any("seal status check error: mock seal io error" in w for w in rep_configured["warnings"]))

    def test_readonly_0555_repo_and_vault_collect_health_all_new_sections(self) -> None:
        from lever_secondbrain.runtime import audit as A
        from lever_secondbrain.state import fts as F

        pfile = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        pfile.parent.mkdir(parents=True, exist_ok=True)
        pfile.write_text("# Principles\n", encoding="utf-8")

        mfile = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-30__agy.md"
        mfile.parent.mkdir(parents=True, exist_ok=True)
        mfile.write_text(
            "---\nkind: dialogue\n---\n\n## [10:00] user · id:ro-1\nreadonly check\n",
            encoding="utf-8",
        )
        F.index_memory(repo_root=self.root)
        logs_dir = self.root / ".runtime" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "jobs.log").write_text("ok\n", encoding="utf-8")

        before_paths = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        all_dirs: list[Path] = []
        all_files: list[Path] = []
        for dirpath, _, filenames in os.walk(self.root):
            all_dirs.append(Path(dirpath))
            for fn in filenames:
                all_files.append(Path(dirpath) / fn)

        for fp in all_files:
            os.chmod(fp, 0o444)
        for dp in sorted(all_dirs, key=lambda p: len(p.parts), reverse=True):
            os.chmod(dp, 0o555)
        try:
            rep = H.collect_health(self.root)
        finally:
            for dp in sorted(all_dirs, key=lambda p: len(p.parts)):
                try:
                    os.chmod(dp, 0o755)
                except OSError:
                    pass
            for fp in all_files:
                try:
                    os.chmod(fp, 0o644)
                except OSError:
                    pass

        after_paths = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        self.assertEqual(after_paths, before_paths)
        self.assertFalse(A.audit_log_path(self.root).exists())
        self.assertEqual(rep["status"], "ok")
        self.assertIn("vault/00-principles", rep["planes"]["immutable"])
        self.assertIn("vault/01-memory", rep["planes"]["immutable"])
        self.assertFalse(rep["seal"]["configured"])
        self.assertGreaterEqual(rep["seal"]["immutable_files"], 2)
        self.assertTrue(rep["gc"]["available"])
        self.assertGreater(rep["gc"]["runtime_bytes"], 0)

    def test_stale_primary_alias_triggers_degraded(self) -> None:
        self._write_jobs({
            "knowledge.extract": {
                "task": "knowledge.extract",
                "status": "ok",
                "finished_at": self._iso_hours_ago(300),
                "details": {"entries_dropped": 0, "executor": "api"},
            }
        })
        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "degraded")
        stale = rep["jobs"]["stale_jobs"]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["name"], "cognition-extract")
        self.assertEqual(stale[0]["last_task"], "knowledge.extract")
        self.assertTrue(any("cognition-extract" in w and "stale" in w for w in rep["warnings"]))

    def test_fresh_secondary_alias_prevents_false_staleness(self) -> None:
        self._write_jobs({
            "knowledge.extract": {
                "task": "knowledge.extract",
                "status": "ok",
                "finished_at": self._iso_hours_ago(300),
                "details": {"entries_dropped": 0},
            },
            "weekly-extract": {
                "task": "weekly-extract",
                "status": "ok",
                "finished_at": self._iso_hours_ago(2),
                "details": {"exit_code": 0},
            },
        })
        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "ok")
        self.assertEqual(rep["jobs"]["stale_jobs"], [])

    def test_stale_monthly_audit_alias_triggers_degraded(self) -> None:
        self._write_jobs({
            "monthly-audit": {
                "task": "monthly-audit",
                "status": "ok",
                "finished_at": self._iso_hours_ago(1100),
                "details": {"exit_code": 0},
            }
        })
        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "degraded")
        self.assertEqual(rep["jobs"]["stale_jobs"][0]["name"], "safeguards-audit")
        self.assertEqual(rep["jobs"]["stale_jobs"][0]["last_task"], "monthly-audit")

    def test_entries_dropped_positive_triggers_degraded(self) -> None:
        self._write_jobs({
            "knowledge.extract": {
                "task": "knowledge.extract",
                "status": "ok",
                "finished_at": self._iso_hours_ago(1),
                "details": {"entries_available": 100, "entries_used": 60, "entries_dropped": 40},
            }
        })
        rep = H.collect_health(self.root)
        self.assertEqual(rep["status"], "degraded")
        self.assertEqual(rep["jobs"]["dropped_entry_jobs"], [
            {"task": "knowledge.extract", "entries_dropped": 40}
        ])
        self.assertTrue(any("entries_dropped=40" in w for w in rep["warnings"]))


if __name__ == "__main__":
    unittest.main()
