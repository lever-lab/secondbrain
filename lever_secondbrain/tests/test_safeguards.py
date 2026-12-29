"""Tests for the Stage 4 safeguards and review layer."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from lever_secondbrain.safeguards import store as S  # noqa: E402

LEGACY = """# \u539f\u5219\u6267\u884c\u590d\u76d8\u53f0\u8d26

## \u672a\u95ed\u73af\u9879

- [ ] **legacy open item**
  - **\u53d1\u73b0\u65e5\u671f**\uff1a2026-12-25
  - **\u4e8b\u5b9e**\uff1asomething slipped.
  - **\u9700\u672c\u4eba\u62cd\u677f**\uff1a\u5426\uff08later\uff09\u3002

## \u5386\u53f2\u590d\u76d8\u8bb0\u5f55

### 2026-12-25
- closed narrative stays here.
"""


class Base(unittest.TestCase):
    zh = True

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "lever_secondbrain").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")
        (self.root / ".runtime").mkdir()
        if self.zh:
            zh = (REPO / "templates" / "paths.zh-CN.toml").read_text(encoding="utf-8")
            (self.root / ".runtime" / "paths.local.toml").write_text(zh, encoding="utf-8")
            self.sdir = self.root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u9632\u5446\u4e0e\u590d\u76d8"
            self.ledger = self.sdir / "\u539f\u5219\u6267\u884c\u590d\u76d8\u53f0\u8d26.md"
            self.check = self.sdir / "\u9632\u5446\u6e05\u5355.md"
        else:
            self.sdir = self.root / "vault" / "02-spaces" / "safeguards"
            self.ledger = self.sdir / "review-ledger.md"
            self.check = self.sdir / "safeguard-checklist.md"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "lever_secondbrain.safeguards.cli", "--root", str(self.root), *args],
                              cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")


class ChineseVaultTests(Base):
    def test_init_creates_chinese_files_and_is_idempotent(self) -> None:
        out = S.init(self.root)
        self.assertEqual(out["lang"], "zh")
        self.assertTrue(self.ledger.exists() and self.check.exists())
        before = self.ledger.read_text(encoding="utf-8")
        out2 = S.init(self.root)
        self.assertEqual(out2["created"], [])
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), before)

    def test_init_preserves_existing_legacy_ledger(self) -> None:
        self.sdir.mkdir(parents=True)
        self.ledger.write_text(LEGACY, encoding="utf-8")
        S.init(self.root)
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), LEGACY)
        self.assertTrue(self.check.exists())
        st = S.status(self.root)
        self.assertEqual(st["ledger_open"], 1)
        self.assertEqual(st["legacy_open"][0]["date"], "2026-12-25")
        self.assertFalse(st["legacy_open"][0]["decision"])

    def test_record_appends_without_rewriting_history(self) -> None:
        self.sdir.mkdir(parents=True)
        self.ledger.write_text(LEGACY, encoding="utf-8")
        out = S.record("path hardcoded", "no config lookup", "script", title="hardcoded path",
                       kind="reminder", date="2026-12-26", repo_root=self.root)
        text = self.ledger.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(LEGACY))
        self.assertEqual(out["recorded"], "S-20261226-001")
        for label in ("\u504f\u5dee\u4e8b\u5b9e", "\u6839\u56e0", "\u4e0b\u538b\u5230\u54ea\u4e00\u5c42", "\u662f\u5426\u5df2\u9a8c\u8bc1\u95ed\u73af"):
            self.assertIn(label, text)
        st = S.status(self.root)
        self.assertEqual((st["ledger_open"], st["ledger_closed"]), (2, 0))

    def test_record_rejects_bad_target(self) -> None:
        with self.assertRaises(S.SafeguardError):
            S.record("f", "c", "magic", repo_root=self.root)

    def test_close_graduates_linked_checklist_item(self) -> None:
        S.init(self.root)
        c = S.checklist_add("verify backup before delete", why="manual step", repo_root=self.root)
        cid = c["added"]
        e = S.record("deleted without backup check", "check not automated", "script", checklist=cid,
                     date="2026-12-26", repo_root=self.root)
        res = S.close(e["recorded"], "scripts/guard.py added, test passes", date="2026-12-27", repo_root=self.root)
        self.assertEqual(res["graduated_checklist_item"], cid)
        self.assertNotIn(cid, self.check.read_text(encoding="utf-8"))
        ledger = self.ledger.read_text(encoding="utf-8")
        self.assertIn("scripts/guard.py", ledger)
        self.assertIn("\u5df2\u4ece\u6d3b\u6e05\u5355\u79fb\u51fa", ledger)
        st = S.status(self.root)
        self.assertEqual((st["ledger_open"], st["ledger_closed"], st["active_checklist"]), (0, 1, 0))

    def test_close_keeps_checklist_when_only_prompt_level(self) -> None:
        S.init(self.root)
        cid = S.checklist_add("remind about tone", repo_root=self.root)["added"]
        eid = S.record("tone slipped", "prompt unclear", "prompt", checklist=cid, repo_root=self.root)["recorded"]
        res = S.close(eid, "prompt updated", repo_root=self.root)
        self.assertIsNone(res["graduated_checklist_item"])
        self.assertIn(cid, self.check.read_text(encoding="utf-8"))
        with self.assertRaises(S.SafeguardError):
            S.close(eid, "again", repo_root=self.root)

    def test_close_requires_evidence_and_legacy_is_protected(self) -> None:
        self.sdir.mkdir(parents=True)
        self.ledger.write_text(LEGACY, encoding="utf-8")
        eid = S.record("f", "c", "skill", repo_root=self.root)["recorded"]
        with self.assertRaises(S.SafeguardError):
            S.close(eid, "  ", repo_root=self.root)
        legacy_id = S.status(self.root)["legacy_open"][0]["id"]
        with self.assertRaises(S.SafeguardError):
            S.close(legacy_id, "done", repo_root=self.root)
        self.assertTrue(self.ledger.read_text(encoding="utf-8").startswith(LEGACY))

    def test_checklist_add_remove(self) -> None:
        S.init(self.root)
        eid = S.record("f", "c", "script", repo_root=self.root)["recorded"]
        cid = S.checklist_add("cross-machine path boundary", why="paths differ", ledger=eid, repo_root=self.root)["added"]
        self.assertEqual(S.status(self.root)["active_checklist"], 1)
        self.assertIn(cid, self.ledger.read_text(encoding="utf-8"))
        with self.assertRaises(S.SafeguardError):
            S.checklist_remove(cid, "", repo_root=self.root)
        out = S.checklist_remove(cid, "obsolete", repo_root=self.root)
        self.assertEqual(out["noted_in_ledger"], eid)
        self.assertEqual(S.status(self.root)["active_checklist"], 0)

    def test_daily_review_quiet_then_findings(self) -> None:
        self.sdir.mkdir(parents=True)
        self.ledger.write_text(LEGACY, encoding="utf-8")
        S.init(self.root)
        first = S.daily_review(repo_root=self.root)
        self.assertFalse(first["quiet"])
        self.assertEqual(len(first["new_unclosed"]), 1)
        second = S.daily_review(repo_root=self.root)
        self.assertTrue(second["quiet"])
        self.assertEqual(second["status"], "quiet")
        S.record("new slip", "cause", "skill", decision=True, repo_root=self.root)
        third = S.daily_review(peek=True, repo_root=self.root)
        self.assertFalse(third["quiet"])
        self.assertEqual(len(third["new_unclosed"]), 1)
        self.assertEqual(len(third["open_user_decisions"]), 1)
        p = self.cli("daily-review", "--peek")
        self.assertEqual(p.returncode, 3, p.stderr)
        S.daily_review(repo_root=self.root)
        p2 = self.cli("daily-review")
        self.assertEqual(p2.returncode, 3)  # open user decision keeps it non-quiet
        self.assertEqual(json.loads(p2.stdout)["new_unclosed"], [])

    def test_monthly_audit_dry_run_and_apply(self) -> None:
        self.sdir.mkdir(parents=True)
        self.ledger.write_text(LEGACY, encoding="utf-8")
        S.init(self.root)
        cid = S.checklist_add("manual red line", repo_root=self.root)["added"]
        old = S.record("old closed", "cause", "script", checklist=cid, date="2026-08-01", repo_root=self.root)["recorded"]
        S.close(old, "script verified", graduate=False, date="2026-08-02", repo_root=self.root)
        dry = S.monthly_audit(today="2026-12-26", repo_root=self.root)
        self.assertEqual(dry["mode"], "dry-run")
        self.assertFalse(dry["quiet"])
        self.assertEqual(dry["stale_unclosed"], [])  # legacy item is only 1 day old
        later = S.monthly_audit(today="2027-02-01", repo_root=self.root)
        self.assertEqual([s["id"] for s in later["stale_unclosed"]], [S.status(self.root)["legacy_open"][0]["id"]])
        self.assertEqual([s["checklist"] for s in dry["scripted_checklist_items"]], [cid])
        self.assertEqual([s["id"] for s in dry["archivable_closed"]], [old])
        self.assertIn(cid, self.check.read_text(encoding="utf-8"))
        self.assertIn(old, self.ledger.read_text(encoding="utf-8"))
        applied = S.monthly_audit(apply=True, today="2026-12-26", repo_root=self.root)
        self.assertEqual(applied["applied"]["graduated"], [cid])
        self.assertEqual(applied["applied"]["archived"], [old])
        self.assertNotIn(cid, self.check.read_text(encoding="utf-8"))
        ledger = self.ledger.read_text(encoding="utf-8")
        self.assertTrue(ledger.startswith(LEGACY))
        self.assertNotIn(old + " \u00b7", ledger)
        archive = self.sdir / "\u590d\u76d8\u53f0\u8d26\u5f52\u6863.md"
        self.assertIn(old, archive.read_text(encoding="utf-8"))
        self.assertEqual(S.status(self.root)["archived"], 1)

    def test_monthly_audit_quiet_when_clean(self) -> None:
        S.init(self.root)
        out = S.monthly_audit(today="2026-12-26", repo_root=self.root)
        self.assertTrue(out["quiet"])
        p = self.cli("monthly-audit")
        self.assertEqual(p.returncode, 0, p.stderr)


class EnglishVaultTests(Base):
    zh = False

    def test_english_defaults(self) -> None:
        out = S.init(self.root)
        self.assertEqual(out["lang"], "en")
        self.assertTrue(self.ledger.exists() and self.check.exists())
        S.record("fact", "cause", "architecture", repo_root=self.root)
        self.assertIn("Deviation fact", self.ledger.read_text(encoding="utf-8"))
        p = self.cli("status")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["ledger_open"], 1)

    def test_record_accepts_recall_miss_failure_class(self) -> None:
        self.assertIn("recall_miss", S.FAILURE_CLASSES)
        out = S.record(
            "Known decision about encryption scheme not returned even with synonym queries",
            "User paraphrased concept with zero overlapping lexical stems",
            "architecture",
            title="Recall miss sample",
            failure_class="recall_miss",
            risk="low",
            date="2026-12-28",
            repo_root=self.root,
        )
        self.assertEqual(out["entry"]["failure_class"], "recall_miss")
        self.assertEqual(out["entry"]["occurrence"], 1)
        self.assertIn("recall_miss", self.ledger.read_text(encoding="utf-8"))

        p = self.cli(
            "record",
            "--fact",
            "Second verified recall miss for cross-domain query",
            "--cause",
            "Zero shared keywords across phrasing",
            "--target",
            "architecture",
            "--failure-class",
            "recall_miss",
            "--risk",
            "low",
            "--date",
            "2026-12-28",
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        cli_out = json.loads(p.stdout)
        self.assertEqual(cli_out["entry"]["failure_class"], "recall_miss")
        self.assertEqual(cli_out["entry"]["occurrence"], 2)
        self.assertTrue(cli_out["entry"]["escalated"])


if __name__ == "__main__":
    unittest.main()
