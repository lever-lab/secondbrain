#!/usr/bin/env python3
"""Tests for scripts/deploy_pull.sh and scripts/smoke_sandbox.sh.

All fixtures and temporary git repositories are synthetic and isolated.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.runtime.filelock import lock_file, unlock_file

REPO = Path(__file__).resolve().parents[2]
DEPLOY_SCRIPT = REPO / "scripts" / "deploy_pull.sh"
SMOKE_SCRIPT = REPO / "scripts" / "smoke_sandbox.sh"


def run_cmd(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = dict(os.environ)
    if env:
        merged.update(env)
    return subprocess.run(cmd, cwd=cwd or REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, env=merged)


def git(cwd: Path, *args: str) -> str:
    proc = run_cmd(["git", "-C", str(cwd), *args])
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}\n{proc.stdout}")
    return proc.stdout.strip()


def make_mini_repo(path: Path) -> None:
    """Create a lightweight runnable checkout for fast deploy_pull tests."""
    path.mkdir(parents=True, exist_ok=True)
    # Copy minimal engine files needed by deploy_pull verification checks.
    shutil.copytree(REPO / "lever_secondbrain", path / "lever_secondbrain", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "templates", path / "templates")
    shutil.copytree(REPO / "skills", path / "skills")
    shutil.copy2(REPO / "README.md", path / "README.md")
    shutil.copy2(REPO / "README.zh-CN.md", path / "README.zh-CN.md")
    (path / ".gitignore").write_text("/vault/\n/.runtime/\n__pycache__/\n*.pyc\n", encoding="utf-8")
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test Bot")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "add", "-A")
    git(path, "commit", "-m", "Initial synthetic repo")


class ReleaseScriptsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _setup_origin_and_prod(self) -> tuple[Path, Path, Path]:
        origin = self.base / "origin.git"
        origin.mkdir()
        git(origin, "init", "--bare", "-b", "main")

        dev = self.base / "dev"
        make_mini_repo(dev)
        git(dev, "remote", "add", "origin", str(origin))
        git(dev, "push", "-u", "origin", "main")

        prod = self.base / "prod"
        git(self.base, "clone", str(origin), str(prod))
        git(prod, "config", "user.name", "Test Bot")
        git(prod, "config", "user.email", "test@example.invalid")
        # Create ignored runtime/vault files that must never be touched by deploy or rollback.
        (prod / "vault" / "01-memory").mkdir(parents=True)
        (prod / "vault" / "01-memory" / "keep.md").write_text("live vault data\n", encoding="utf-8")
        (prod / ".runtime").mkdir(parents=True)
        return origin, dev, prod

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_deploy_pull_plan_apply_and_clean_guards(self) -> None:
        _, dev, prod = self._setup_origin_and_prod()
        prev_sha = git(prod, "rev-parse", "HEAD")

        # Push one new commit from dev.
        (dev / "README.md").write_text(
            "English | [\u7b80\u4f53\u4e2d\u6587](README.zh-CN.md)\n\n# Synthetic Updated\n",
            encoding="utf-8",
        )
        git(dev, "add", "README.md")
        git(dev, "commit", "-m", "Update README")
        git(dev, "push", "origin", "main")
        target_sha = git(dev, "rev-parse", "HEAD")

        # Default --plan mode is read-only and leaves HEAD unchanged.
        plan = run_cmd([
            "/bin/bash", str(DEPLOY_SCRIPT),
            "--repo", str(prod), "--python", sys.executable, "--plan",
        ])
        self.assertEqual(plan.returncode, 0, plan.stderr + plan.stdout)
        self.assertIn("pending_commits=1", plan.stdout)
        self.assertEqual(git(prod, "rev-parse", "HEAD"), prev_sha)

        # Missing --require-mount aborts cleanly with exit 2.
        missing_mount = run_cmd([
            "/bin/bash", str(DEPLOY_SCRIPT),
            "--repo", str(prod), "--require-mount", str(self.base / "missing-vol"), "--plan",
        ])
        self.assertEqual(missing_mount.returncode, 2)

        # Dirty working tree refuses to pull.
        (prod / "README.md").write_text("dirty local change\n", encoding="utf-8")
        dirty = run_cmd([
            "/bin/bash", str(DEPLOY_SCRIPT),
            "--repo", str(prod), "--python", sys.executable, "--apply", "--skip-tests",
        ])
        self.assertEqual(dirty.returncode, 2)
        self.assertIn("not clean", dirty.stderr)
        git(prod, "checkout", "--", "README.md")

        # Apply succeeds fast-forward and preserves ignored vault files.
        applied = run_cmd([
            "/bin/bash", str(DEPLOY_SCRIPT),
            "--repo", str(prod), "--python", sys.executable, "--apply", "--skip-tests",
        ])
        self.assertEqual(applied.returncode, 0, applied.stderr + applied.stdout)
        self.assertIn("DEPLOY_OK", applied.stdout)
        self.assertEqual(git(prod, "rev-parse", "HEAD"), target_sha)
        self.assertEqual((prod / "vault" / "01-memory" / "keep.md").read_text(encoding="utf-8"), "live vault data\n")

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_deploy_pull_auto_rollback_on_verification_failure_and_lock_timeout(self) -> None:
        _, dev, prod = self._setup_origin_and_prod()
        prev_sha = git(prod, "rev-parse", "HEAD")

        # Push a commit that intentionally breaks check_boundaries (tracked file under vault/).
        (dev / "vault").mkdir(parents=True, exist_ok=True)
        (dev / "vault" / "leak.md").write_text("breaks boundary check\n", encoding="utf-8")
        git(dev, "add", "-f", "vault/leak.md")
        git(dev, "commit", "-m", "Break boundary check")
        git(dev, "push", "origin", "main")

        # Held capture_tick.lock causes clean timeout without pulling.
        lock_path = prod / ".runtime" / "capture_tick.lock"
        with lock_path.open("a+", encoding="utf-8") as fh:
            lock_file(fh, exclusive=True, blocking=False)
            locked = run_cmd([
                "/bin/bash", str(DEPLOY_SCRIPT),
                "--repo", str(prod), "--python", sys.executable,
                "--apply", "--skip-tests", "--lock-timeout", "0.3",
            ])
            unlock_file(fh)
        self.assertEqual(locked.returncode, 3)
        self.assertEqual(git(prod, "rev-parse", "HEAD"), prev_sha)

        # With --auto-rollback, failed verification resets HEAD back to prev_sha and keeps vault intact.
        rolled = run_cmd([
            "/bin/bash", str(DEPLOY_SCRIPT),
            "--repo", str(prod), "--python", sys.executable,
            "--apply", "--skip-tests", "--auto-rollback",
        ])
        self.assertEqual(rolled.returncode, 1)
        self.assertIn("ROLLED_BACK", rolled.stderr)
        self.assertEqual(git(prod, "rev-parse", "HEAD"), prev_sha)
        self.assertEqual((prod / "vault" / "01-memory" / "keep.md").read_text(encoding="utf-8"), "live vault data\n")

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_smoke_sandbox_end_to_end_and_cleanup(self) -> None:
        sid = "44444444-1111-4222-8333-444455556666"
        logs_dir = self.base / "agy_src" / sid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        rows = [
            {
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "status": "DONE", "created_at": "2026-12-26T10:00:00Z",
                "content": "<USER_REQUEST>\nsmoke user question\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "status": "DONE", "created_at": "2026-12-26T10:00:05Z",
                "content": "smoke assistant reply",
            },
        ]
        (logs_dir / "transcript_full.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf-8",
        )
        tmp_parent = self.base / "sandbox_parent"
        tmp_parent.mkdir()

        proc = run_cmd([
            "/bin/bash", str(SMOKE_SCRIPT),
            "--repo", str(REPO),
            "--adapter", "agy",
            "--src", str(self.base / "agy_src"),
            "--tmp-parent", str(tmp_parent),
            "--paths-local", str(REPO / "templates" / "paths.zh-CN.toml"),
            "--python", sys.executable,
        ])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["status"], "SMOKE_OK")
        self.assertEqual(summary["files_scanned"], 1)
        self.assertEqual(summary["written"], 2)
        self.assertEqual(summary["cursor_skipped"], 1)
        self.assertEqual(summary["rescan_duplicates"], 2)
        self.assertEqual(summary["sessions"], 1)
        self.assertEqual(summary["fts_rows"], 2)
        self.assertFalse(Path(summary["sandbox"]).exists())


if __name__ == "__main__":
    unittest.main()
