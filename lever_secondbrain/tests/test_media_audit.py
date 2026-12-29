#!/usr/bin/env python3
"""Unit tests for read-only media:// memory pointer audit and health integration."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from lever_secondbrain.capture.writer import CaptureEntry, append_entry  # noqa: E402
from lever_secondbrain.media.mounts import audit_memory_media_refs  # noqa: E402
from lever_secondbrain.runtime import health as H  # noqa: E402
from lever_secondbrain.state import fts as F  # noqa: E402


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )


class MediaAuditAndHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / "vault" / "01-memory").mkdir(parents=True)
        (self.root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

        self.media_dir = self.base / "media-store"
        self.media_dir.mkdir(parents=True)
        (self.media_dir / "voice memo 01.mp3").write_bytes(b"fake-mp3")
        (self.media_dir / "clip.png").write_bytes(b"fake-png")

        (self.root / ".runtime" / "media_mounts.toml").write_text(
            '[mounts.archive]\n'
            'type = "local_dir"\n'
            f'root = "{self.media_dir.as_posix()}"\n'
            'description = "Synthetic static evidence media store"\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        for dirpath, _, filenames in os.walk(self.root):
            try:
                os.chmod(dirpath, 0o755)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(Path(dirpath) / fn, 0o644)
                except OSError:
                    pass
        self.tmp.cleanup()

    def test_valid_refs_and_dialogue_example_exclusion(self) -> None:
        # Real pointers in writing + notes (including backticked filename with spaces).
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 0, 0),
                source="demo",
                role="note",
                kind="writing",
                entry_id="m-1",
                content="# Voice Note\n\n> Audio: `media://archive/voice memo 01.mp3`\n\nBody text.",
            ),
            repo_root=self.root,
        )
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 5, 0),
                source="demo",
                role="note",
                kind="note",
                entry_id="m-2",
                content="Snapshot image: media://archive/clip.png.",
            ),
            repo_root=self.root,
        )
        # Dialogue prose quoting fake doc examples must NOT trigger false alarms by default.
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 10, 0),
                source="agy",
                role="assistant",
                kind="dialogue",
                entry_id="m-3",
                content="Use `media://nonexistent/2026/12/sample.png` or `media://archive/...` in docs.",
            ),
            repo_root=self.root,
        )
        # Placeholder inside writing must also be skipped cleanly.
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 10, 12, 0),
                source="demo",
                role="note",
                kind="writing",
                entry_id="m-4",
                content="Format template: `media://<mount>/<path>` and `media://archive/...`.",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)

        rep = audit_memory_media_refs(repo_root=self.root)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["refs_total"], 2)
        self.assertEqual(rep["refs_ok"], 2)
        self.assertEqual(rep["broken_count"], 0)

        # CLI --scan-memory exits 0 when healthy.
        proc = _run_cli(["lever_secondbrain.media.cli", "--root", str(self.root), "check", "--scan-memory", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_rep = json.loads(proc.stdout)
        self.assertTrue(cli_rep["ok"])
        self.assertEqual(cli_rep["refs_ok"], 2)

        # Explicitly passing --include-dialogue catches the unmounted dialogue example URI.
        rep_with_dlg = audit_memory_media_refs(repo_root=self.root, include_dialogue=True)
        self.assertFalse(rep_with_dlg["ok"])
        self.assertEqual(rep_with_dlg["broken_count"], 1)

        # Health report shows media line and stays ok.
        h = H.collect_health(self.root)
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["media"]["refs_ok"], 2)
        self.assertIn("media   : mounts=1 missing=0 refs=2 ok=2 broken=0", H._format_text(h))

    def test_broken_target_unknown_mount_and_protected_skip(self) -> None:
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 11, 0, 0),
                source="demo",
                role="note",
                kind="writing",
                entry_id="b-1",
                content=(
                    "> Audio: `media://archive/deleted.mp3`\n"
                    "> Ref: `media://ghost/file.png`\n"
                ),
            ),
            repo_root=self.root,
        )
        # Protected directory & ai-stop file must be skipped silently.
        prot = self.root / "vault" / "01-memory" / "\u6211\u7684\u8bb0\u5f55" / "secret.md"
        prot.parent.mkdir(parents=True, exist_ok=True)
        prot.write_text("`media://ghost/protected.mp3`\n", encoding="utf-8")

        stopped = self.root / "vault" / "01-memory" / "notes" / "2026-12-28-stop.md"
        stopped.parent.mkdir(parents=True, exist_ok=True)
        stopped.write_text("---\nai-stop: true\n---\n`media://ghost/stopped.mp3`\n", encoding="utf-8")

        F.index_memory(repo_root=self.root)

        proc = _run_cli(["lever_secondbrain.media.cli", "--root", str(self.root), "check", "--scan-memory", "--json"])
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        out = json.loads(proc.stdout)
        self.assertFalse(out["ok"])
        self.assertEqual(out["refs_total"], 2)
        self.assertEqual(out["broken_count"], 2)
        reasons = {item["uri"]: item["reason"] for item in out["broken_refs"]}
        self.assertEqual(reasons["media://archive/deleted.mp3"], "missing_target")
        self.assertIn("unknown media mount", reasons["media://ghost/file.png"])
        self.assertNotIn("media://ghost/protected.mp3", reasons)
        self.assertNotIn("media://ghost/stopped.mp3", reasons)

        # Health surfaces attention warning without crashing.
        h = H.collect_health(self.root)
        self.assertEqual(h["status"], "attention")
        self.assertEqual(h["media"]["broken_count"], 2)
        self.assertTrue(any("broken media:// pointer" in w for w in h["warnings"]))

    def test_malformed_mounts_config_fails_closed_in_health_and_cli(self) -> None:
        (self.root / ".runtime" / "media_mounts.toml").write_text("[mounts.bad]\ntype = 'ftp'\n", encoding="utf-8")
        proc = _run_cli(["lever_secondbrain.media.cli", "--root", str(self.root), "check", "--scan-memory", "--json"])
        self.assertEqual(proc.returncode, 1)
        out = json.loads(proc.stdout)
        self.assertFalse(out["ok"])
        self.assertTrue(out["config_error"])

        h = H.collect_health(self.root)
        self.assertEqual(h["status"], "attention")
        self.assertTrue(h["media"]["config_error"])
        self.assertTrue(any("media_mounts.toml invalid" in w for w in h["warnings"]))


if __name__ == "__main__":
    unittest.main()
