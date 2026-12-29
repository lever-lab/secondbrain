#!/usr/bin/env python3
"""Tests for the sb_day1 adapter (legacy sb-day-1/sb-row daily Markdown -> sb-mem-v2).

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lever_secondbrain.capture.adapters.platforms.sb_day1 import SbDay1Adapter
from lever_secondbrain.capture.migrate_v1 import migrate

REPO = Path(__file__).resolve().parents[2]
V1_TZ = dt.timezone(dt.timedelta(hours=8))


def v1_row(seed: str, body: str, source: str, kind: str, when: dt.datetime, thread: str = "thread-abc") -> str:
    b = body.encode("utf-8")
    rev = hashlib.sha256(seed.encode()).hexdigest()
    import json

    meta = {
        "at": int(when.timestamp() * 1000),
        "bytes": len(b),
        "id": hashlib.sha256(("id" + seed + kind).encode()).hexdigest(),
        "kind": kind,
        "rev": rev,
        "source": source,
        "thread": thread,
    }
    label = "person" if kind == "user" else "bot summary"
    return (
        f"### {when.strftime('%Y-%m-%d %H:%M:%S')}.000 · {label} · rev {rev[:16]}\n\n"
        f"<!-- sb-row {json.dumps(meta, sort_keys=True)} -->\n~~~\n{body}\n~~~\n\n"
    )


def day_file(day: str, rows: list[str]) -> str:
    return f"# {day} · Family\n<!-- sb-day-1 {{}} -->\n\n" + "".join(rows)


class SbDay1AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.legacy = self.tmp / "legacy" / "FamilyA" / "2026" / "12"
        self.legacy.mkdir(parents=True)
        t0 = dt.datetime(2026, 12, 25, 10, 0, tzinfo=V1_TZ)
        self.rows = [
            v1_row("a", "first question", "grok-bot-a", "user", t0),
            v1_row("a", "first summary", "grok-bot-a", "assistant", t0),
            v1_row("b", "second question\nwith ~~~ fence", "grok-bot-a", "user", t0 + dt.timedelta(minutes=5)),
            v1_row("b", "second summary", "grok-bot-a", "assistant", t0 + dt.timedelta(minutes=5)),
            v1_row("c", "other platform", "codex", "user", t0 + dt.timedelta(minutes=6)),
        ]
        (self.legacy / "2026-12-25.md").write_text(day_file("2026-12-25", self.rows), encoding="utf-8")
        (self.legacy / "notes.md").write_text("# not legacy\n", encoding="utf-8")
        self._saved = {k: os.environ.get(k) for k in ("SB_SBDAY1_SOURCE_PREFIX", "SB_SBDAY1_ROLES")}

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_keeps_user_rows_with_migrate_ids(self) -> None:
        os.environ.pop("SB_SBDAY1_SOURCE_PREFIX", None)
        os.environ.pop("SB_SBDAY1_ROLES", None)
        res = SbDay1Adapter().parse_path(self.tmp / "legacy")
        self.assertEqual(res.errors, [])
        self.assertEqual([e.role for e in res.entries], ["user", "user", "user"])
        self.assertEqual(res.entries[1].content, "second question\nwith ~~~ fence")
        expected = "v1-" + hashlib.sha256(b"a").hexdigest()[:16]
        self.assertEqual(res.entries[0].entry_id, expected)
        self.assertEqual(res.entries[0].source, "grok-bot-a")

    def test_single_file_origin_matches_directory_scan(self) -> None:
        os.environ.pop("SB_SBDAY1_SOURCE_PREFIX", None)
        os.environ.pop("SB_SBDAY1_ROLES", None)
        whole = SbDay1Adapter().parse_path(self.tmp / "legacy")
        one = SbDay1Adapter().parse_path(self.legacy / "2026-12-25.md")
        self.assertEqual([e.origin for e in one.entries], [e.origin for e in whole.entries])
        self.assertIn("v1: FamilyA/2026/12/2026-12-25.md", one.entries[0].origin or "")

    def test_prefix_filters_other_sources(self) -> None:
        os.environ["SB_SBDAY1_SOURCE_PREFIX"] = "grok-"
        os.environ.pop("SB_SBDAY1_ROLES", None)
        res = SbDay1Adapter().parse_path(self.tmp / "legacy")
        self.assertEqual({e.source for e in res.entries}, {"grok-bot-a"})
        self.assertEqual(len(res.entries), 2)

    def test_roles_all_keeps_assistant_with_distinct_id(self) -> None:
        os.environ["SB_SBDAY1_ROLES"] = "user,assistant"
        os.environ["SB_SBDAY1_SOURCE_PREFIX"] = "grok-"
        res = SbDay1Adapter().parse_path(self.tmp / "legacy")
        # user and assistant share rev, but the assistant id gets a role suffix.
        self.assertEqual([e.role for e in res.entries], ["user", "assistant", "user", "assistant"])
        ids = [e.entry_id for e in res.entries]
        self.assertEqual(len(set(ids)), 4)
        rev_a = hashlib.sha256(b"a").hexdigest()[:16]
        self.assertEqual(ids[0], "v1-" + rev_a)
        self.assertEqual(ids[1], "v1-" + rev_a + "-assistant")

    def test_backfill_after_migration_adds_assistant_once(self) -> None:
        root = self.tmp / "repo2"
        shutil.copytree(REPO / "lever_secondbrain", root / "lever_secondbrain", ignore=shutil.ignore_patterns("__pycache__"))
        report = migrate(self.legacy / "2026-12-25.md", repo_root=root)
        self.assertTrue(report["ok"], report)
        target = root / "vault" / "01-memory" / "dialogue" / "2026-12-25__grok-bot-a.md"
        before = target.read_text(encoding="utf-8")
        env = dict(os.environ, SB_SBDAY1_SOURCE_PREFIX="grok-", SB_SBDAY1_ROLES="user,assistant")
        outs = []
        for _ in range(2):
            proc = subprocess.run(
                [sys.executable, "-m", "lever_secondbrain.capture.cli", "--root", str(root), "run", "sb_day1",
                 "--src", str(self.tmp / "legacy"), "--no-cursor", "--json"],
                cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            import json

            outs.append(json.loads(proc.stdout))
        self.assertEqual(outs[0]["written"], 2)
        self.assertEqual(outs[1]["written"], 0)
        text = target.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(before))
        self.assertEqual(text.count("first summary"), 1)
        self.assertEqual(text.count("second summary"), 1)
        self.assertEqual(text.count("first question"), 1)
        heads = [line for line in text.splitlines() if line.startswith("## [")]
        self.assertEqual(len(heads), len(set(heads)))
        self.assertEqual(sum(" assistant " in h for h in heads), 2)

    def _cli(self, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, SB_SBDAY1_SOURCE_PREFIX="grok-")
        env.pop("SB_SBDAY1_ROLES", None)
        return subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.capture.cli", "--root", str(root), *args],
            cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )

    def test_cli_after_migration_writes_only_new_rows(self) -> None:
        root = self.tmp / "repo"
        shutil.copytree(REPO / "lever_secondbrain", root / "lever_secondbrain", ignore=shutil.ignore_patterns("__pycache__"))
        # Migrate the legacy file first (as the one-time migration did).
        report = migrate(self.legacy / "2026-12-25.md", repo_root=root)
        self.assertTrue(report["ok"], report)
        target = root / "vault" / "01-memory" / "dialogue" / "2026-12-25__grok-bot-a.md"
        self.assertTrue(target.is_file())
        before = target.read_text(encoding="utf-8")
        proc = self._cli(root, "run", "sb_day1", "--src", str(self.tmp / "legacy"), "--no-cursor", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        import json

        out = json.loads(proc.stdout)
        self.assertEqual(out["written"], 0)
        self.assertEqual(out["duplicates"], 2)
        self.assertEqual(target.read_text(encoding="utf-8"), before)

        # A new turn appended to the legacy day file is captured exactly once.
        t1 = dt.datetime(2026, 12, 25, 21, 0, tzinfo=V1_TZ)
        with (self.legacy / "2026-12-25.md").open("a", encoding="utf-8") as fh:
            fh.write(v1_row("d", "late question", "grok-bot-a", "user", t1))
            fh.write(v1_row("d", "late summary", "grok-bot-a", "assistant", t1))
        for _ in range(2):
            proc = self._cli(root, "run", "sb_day1", "--src", str(self.tmp / "legacy"), "--no-cursor", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
        text = target.read_text(encoding="utf-8")
        self.assertEqual(text.count("late question"), 1)
        self.assertNotIn("late summary", text)
        self.assertTrue(text.startswith(before))


if __name__ == "__main__":
    unittest.main()
