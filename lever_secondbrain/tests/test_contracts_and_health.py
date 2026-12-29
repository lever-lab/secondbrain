#!/usr/bin/env python3
"""Contract drift checks for lever_secondbrain.runtime.contracts and health monitoring tests.

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import ast
import datetime as dt
import importlib
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.runtime import contracts as C
from lever_secondbrain.runtime import health as H

REPO = Path(__file__).resolve().parents[2]


def _declared_subcommands(module_name: str) -> set[str]:
    mod = importlib.import_module(module_name)
    src_path = Path(mod.__file__ or "")
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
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
                self.assertEqual(missing, [], f"{mod_name} missing declared subcommands: {missing}")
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
