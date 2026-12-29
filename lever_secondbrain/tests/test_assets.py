#!/usr/bin/env python3
"""Unit tests for Wave 7C external asset pool and admission/retirement lifecycle.

Pure Python 3.9+ stdlib, pure ASCII source. All fixtures are synthetic and isolated.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from lever_secondbrain.assets import registry as A  # noqa: E402
from lever_secondbrain.capture.writer import CaptureEntry, append_entry  # noqa: E402
from lever_secondbrain.media import mounts as M  # noqa: E402
from lever_secondbrain.runtime import paths as P  # noqa: E402
from lever_secondbrain.state import fts as F  # noqa: E402


def run_cli(args: list[str], cwd: Path = REPO, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )


def make_repo(base: Path, *, zh: bool = False) -> Path:
    root = (base / "repo").resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    if zh:
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", root / ".runtime" / "paths.local.toml")
        (root / "vault" / "00-\u539f\u5219\u5c42").mkdir(parents=True)
        (root / "vault" / "01-\u8bb0\u5fc6\u5c42").mkdir(parents=True)
        (root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001").mkdir(parents=True)
    else:
        (root / "vault" / "00-principles").mkdir(parents=True)
        (root / "vault" / "01-memory").mkdir(parents=True)
        (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    return root


class SharedMountKernelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_media_backward_compatibility_and_scheme_generalization(self) -> None:
        media_root = self.base / "media_root"
        sample = media_root / "2026" / "12" / "pic.png"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(b"PNG1234")

        outside = self.base / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        (media_root / "escape.txt").symlink_to(outside)

        cfg = self.root / ".runtime" / "media_mounts.toml"
        cfg.write_text(
            f'[mounts.local]\ntype = "local_dir"\nroot = {json.dumps(str(media_root))}\n\n'
            f'[mounts.web]\ntype = "url_template"\ntemplate = "https://files.example.org/{{path}}"\n',
            encoding="utf-8",
        )

        res = M.resolve_uri("media://local/2026/12/pic.png", repo_root=self.root)
        self.assertTrue(res["exists"])
        self.assertEqual(res["size_bytes"], 7)
        self.assertNotIn("mode", res)

        url_res = M.resolve_uri("media://web/dir/a b.png", repo_root=self.root)
        self.assertEqual(url_res["resolved_url"], "https://files.example.org/dir/a%20b.png")

        with self.assertRaises(M.MediaError):
            M.parse_scheme_uri("asset://local/../outside.txt", "asset://")
        with self.assertRaises(M.MediaError):
            M.parse_scheme_uri("asset://local/a\\b.txt", "asset://")
        with self.assertRaises(M.MediaError):
            M.parse_scheme_uri("asset://local//a.txt", "asset://")
        with self.assertRaises(M.MediaError):
            M.resolve_uri("media://local/escape.txt", repo_root=self.root)

    def test_mode_field_validation_and_default_readonly(self) -> None:
        lib = self.base / "lib"
        lib.mkdir()
        cfg = self.root / ".runtime" / "assets_mounts.toml"
        cfg.write_text(
            f'[mounts.lib]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(lib))}\n\n'
            f'[mounts.docs]\ntype = "local_dir"\nroot = {json.dumps(str(lib))}\n',
            encoding="utf-8",
        )
        loaded = M.load_mounts(self.root, cfg, extra_fields=("mode",))
        self.assertEqual(loaded["lib"]["mode"], "managed")
        self.assertEqual(loaded["docs"]["mode"], "readonly")

        bad_cfg = self.root / ".runtime" / "bad_mounts.toml"
        bad_cfg.write_text(
            f'[mounts.bad]\ntype = "local_dir"\nmode = "writable"\nroot = {json.dumps(str(lib))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(M.MediaError):
            M.load_mounts(self.root, bad_cfg, extra_fields=("mode",))

        # Backward compatibility: media_mounts.toml without extra_fields=("mode",) ignores arbitrary mode.
        media_cfg = self.root / ".runtime" / "media_mounts.toml"
        media_cfg.write_text(
            f'[mounts.local]\ntype = "local_dir"\nmode = "custom-legacy"\nroot = {json.dumps(str(lib))}\n',
            encoding="utf-8",
        )
        media_loaded = M.load_mounts(self.root, media_cfg)
        self.assertNotIn("mode", media_loaded["local"])

    def test_unicode_spaces_allowed_while_control_chars_rejected_in_uri(self) -> None:
        media_root = self.base / "media_unicode"
        ideographic_file = media_root / "2026" / "\u6807\u9898\u3000\u7a7a\u683c.png"
        nbsp_file = media_root / "2026" / "note\u00a0copy.png"
        ideographic_file.parent.mkdir(parents=True)
        ideographic_file.write_bytes(b"IMG1")
        nbsp_file.write_bytes(b"IMG2")

        cfg = self.root / ".runtime" / "media_mounts.toml"
        cfg.write_text(
            f'[mounts.local]\ntype = "local_dir"\nroot = {json.dumps(str(media_root))}\n',
            encoding="utf-8",
        )

        r1 = M.resolve_uri("media://local/2026/\u6807\u9898\u3000\u7a7a\u683c.png", repo_root=self.root)
        self.assertTrue(r1["exists"])
        self.assertEqual(r1["rel_path"], "2026/\u6807\u9898\u3000\u7a7a\u683c.png")

        r2 = M.resolve_uri("media://local/2026/note\u00a0copy.png", repo_root=self.root)
        self.assertTrue(r2["exists"])
        self.assertEqual(r2["rel_path"], "2026/note\u00a0copy.png")

        for bad_uri in (
            "media://local/2026/bad\x07bell.png",
            "media://local/2026/bad\x1fctrl.png",
            "media://local/2026/bad\ttab.png",
            "media://local/2026/bad\nline.png",
            "media://local/2026/bad\u2028sep.png",
        ):
            with self.assertRaises(M.MediaError):
                M.parse_media_uri(bad_uri)


class AssetLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = make_repo(self.base)
        self.lib_root = self.base / "asset_library"
        self.repo_docs = self.base / "project_docs"
        self.lib_root.mkdir()
        self.repo_docs.mkdir()

        self.mounts_cfg = self.root / ".runtime" / "assets_mounts.toml"
        self.mounts_cfg.write_text(
            f'[mounts.library]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(self.lib_root))}\n'
            f'description = "Managed external asset library"\n\n'
            f'[mounts.project_docs]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(self.repo_docs))}\n'
            f'description = "Read-only Git docs mount"\n',
            encoding="utf-8",
        )

        self.fixed_now = dt.datetime(2026, 12, 27, 10, 30, 0, tzinfo=dt.timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unconfigured_repo_commands_return_cleanly_exit_0(self) -> None:
        fresh_root = make_repo(self.base / "fresh")
        for args in (
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "mounts", "list", "--json"],
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "mounts", "check", "--json"],
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "list", "--json"],
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "search", "anything", "--json"],
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "check", "--json"],
            ["lever_secondbrain.assets.cli", "--root", str(fresh_root), "gc-plan", "--json"],
        ):
            proc = run_cli(args)
            self.assertEqual(proc.returncode, 0, f"{args} failed: {proc.stderr}")
            data = json.loads(proc.stdout)
            self.assertIn(data["status"], ("ok",))

    def test_managed_copy_in_vs_readonly_pointer_replaces_promote_and_retire(self) -> None:
        # Prepare a standalone report outside library and an in-place repo doc.
        inbox = self.base / "inbox"
        inbox.mkdir()
        report_v1 = inbox / "architecture report v1.md"
        report_v1.write_text("# Report V1\nInitial architecture notes.\n", encoding="utf-8")
        report_v2 = inbox / "architecture report v1.md"  # same basename to verify non-overwrite

        doc_file = self.repo_docs / "design-guide.md"
        doc_bytes = b"# Design Guide\nOwned by Git repository.\n"
        doc_file.write_bytes(doc_bytes)
        doc_stat_before = doc_file.stat()

        # 1. Dry-run register --file causes zero side effects.
        dry_reg = A.register_asset(
            title="Architecture Report V1",
            category="research",
            file_path=report_v1,
            origin="agy",
            topics="architecture, retrieval",
            summary="First version of architecture benchmark.",
            dry_run=True,
            repo_root=self.root,
            now=self.fixed_now,
        )
        self.assertEqual(dry_reg["status"], "dry_run")
        self.assertFalse(dry_reg["copied"])
        self.assertFalse((self.lib_root / "research").exists())
        self.assertFalse(A.registry_path(self.root).exists())

        # 2. Real register --file copies into managed mount without deleting source.
        r1 = A.register_asset(
            title="Architecture Report V1",
            category="research",
            file_path=report_v1,
            origin="agy",
            source_coord="dialogue/2026-12-27__agy.md#e-01",
            topics="architecture, retrieval",
            summary="First version of architecture benchmark.",
            repo_root=self.root,
            now=self.fixed_now,
        )
        a1 = r1["asset"]
        self.assertEqual(a1["id"], "A-20261227-01")
        self.assertEqual(a1["status"], "working")
        self.assertEqual(a1["uri"], "asset://library/research/2026-12-27__architecture-report-v1.md")
        self.assertTrue(report_v1.is_file(), "source file must never be deleted")
        copied_v1 = self.lib_root / "research" / "2026-12-27__architecture-report-v1.md"
        self.assertTrue(copied_v1.is_file())
        self.assertEqual(copied_v1.read_text(encoding="utf-8"), report_v1.read_text(encoding="utf-8"))

        # Registering --file into a readonly mount must fail.
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Should Fail Readonly Copy",
                category="guide",
                file_path=report_v1,
                mount="project_docs",
                repo_root=self.root,
                now=self.fixed_now,
            )

        # 3. Register V2 with same basename replacing V1: no overwrite + V1 marked superseded.
        report_v2.write_text("# Report V2\nUpdated architecture findings.\n", encoding="utf-8")
        r2 = A.register_asset(
            title="Architecture Report V2",
            category="research",
            file_path=report_v2,
            origin="codex@2026-12-27",
            topics=["architecture", "\u68c0\u7d22\u67b6\u6784"],
            summary="Second version replacing V1.",
            replaces=a1["id"],
            repo_root=self.root,
            now=self.fixed_now,
        )
        a2 = r2["asset"]
        self.assertEqual(a2["id"], "A-20261227-02")
        self.assertEqual(a2["uri"], "asset://library/research/2026-12-27__architecture-report-v1-2.md")
        self.assertTrue((self.lib_root / "research" / "2026-12-27__architecture-report-v1-2.md").is_file())
        self.assertEqual(
            copied_v1.read_text(encoding="utf-8"),
            "# Report V1\nInitial architecture notes.\n",
        )

        # Verify V1 is now superseded with replaced_by = A-20261227-02.
        sup_list = A.list_assets(status="superseded", repo_root=self.root)
        self.assertEqual(sup_list["count"], 1)
        self.assertEqual(sup_list["assets"][0]["id"], a1["id"])
        self.assertEqual(sup_list["assets"][0]["replaced_by"], a2["id"])

        # 4. Register in-place readonly pointer (zero duplication).
        r3 = A.register_asset(
            title="Git Repo Design Guide",
            category="guide",
            uri="asset://project_docs/design-guide.md",
            origin="agy",
            topics="design, guide",
            summary="In-place pointer to Git-managed guide.",
            repo_root=self.root,
            now=self.fixed_now,
        )
        a3 = r3["asset"]
        self.assertEqual(a3["id"], "A-20261227-03")
        self.assertFalse(r3["copied"])
        self.assertFalse((self.lib_root / "guide").exists())

        # 5. Promote dry-run vs real promote (working -> evergreen -> working).
        dry_pro = A.promote_asset(a2["id"], to_status="evergreen", dry_run=True, repo_root=self.root)
        self.assertEqual(dry_pro["status"], "dry_run")
        self.assertEqual(A.list_assets(status="evergreen", repo_root=self.root)["count"], 0)

        pro = A.promote_asset(a2["id"], to_status="evergreen", repo_root=self.root)
        self.assertEqual(pro["status"], "updated")
        self.assertEqual(pro["new_status"], "evergreen")
        self.assertEqual(A.list_assets(status="evergreen", repo_root=self.root)["count"], 1)

        # Cannot promote superseded asset.
        with self.assertRaises(A.AssetError):
            A.promote_asset(a1["id"], to_status="evergreen", repo_root=self.root)

        # 6. Search English and Chinese keywords; default excludes superseded & retired.
        s_en = A.search_assets("Architecture", repo_root=self.root)
        self.assertEqual([item["id"] for item in s_en["results"]], [a2["id"]])
        s_zh = A.search_assets("\u68c0\u7d22\u67b6\u6784", repo_root=self.root)
        self.assertEqual([item["id"] for item in s_zh["results"]], [a2["id"]])
        s_all = A.search_assets("Architecture", include_retired=True, repo_root=self.root)
        self.assertEqual({item["id"] for item in s_all["results"]}, {a1["id"], a2["id"]})

        # 7. Retire dry-run on managed asset: zero side effects.
        dry_ret = A.retire_asset(a1["id"], reason="replaced by v2", dry_run=True, repo_root=self.root, now=self.fixed_now)
        self.assertEqual(dry_ret["status"], "dry_run")
        self.assertEqual(dry_ret["file_action"], "would_move_to_trash")
        self.assertTrue(copied_v1.is_file())
        self.assertFalse((self.lib_root / "_trash").exists())

        # 8. Real retire on managed asset moves file to _trash/YYYY-MM/<id>__<filename>.
        ret_m = A.retire_asset(a1["id"], reason="replaced by v2", repo_root=self.root, now=self.fixed_now)
        self.assertEqual(ret_m["status"], "retired")
        self.assertEqual(ret_m["file_action"], "moved_to_trash")
        self.assertFalse(copied_v1.exists())
        expected_rel = "_trash/2026-12/A-20261227-01__2026-12-27__architecture-report-v1.md"
        self.assertEqual(ret_m["trashed_path"], expected_rel)
        trash_file = self.lib_root / expected_rel
        self.assertTrue(trash_file.is_file())
        self.assertEqual(trash_file.read_text(encoding="utf-8"), "# Report V1\nInitial architecture notes.\n")
        # Vault registry must store relative trashed_path, never absolute machine path.
        reg_text = A.registry_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn(str(self.lib_root), reg_text)

        # 9. Real retire on readonly asset MUST NOT touch original file!
        ret_r = A.retire_asset(a3["id"], reason="no longer referenced", repo_root=self.root, now=self.fixed_now)
        self.assertEqual(ret_r["status"], "retired")
        self.assertEqual(ret_r["mode"], "readonly")
        self.assertEqual(ret_r["file_action"], "untouched_readonly")
        self.assertEqual(ret_r["trashed_path"], "")
        self.assertTrue(doc_file.is_file())
        self.assertEqual(doc_file.read_bytes(), doc_bytes)
        self.assertEqual(doc_file.stat().st_ino, doc_stat_before.st_ino)
        self.assertFalse((self.repo_docs / "_trash").exists())

        # Retired assets are excluded from default list and search.
        active_list = A.list_assets(repo_root=self.root)
        self.assertEqual([item["id"] for item in active_list["assets"]], [a2["id"]])
        full_list = A.list_assets(include_retired=True, repo_root=self.root)
        self.assertEqual(full_list["count"], 3)

        # 10. gc-plan is strictly read-only and leaves _trash/ completely intact.
        plan = A.gc_plan(repo_root=self.root)
        self.assertTrue(plan["read_only"])
        self.assertEqual(plan["total_files"], 1)
        self.assertEqual(plan["total_bytes"], trash_file.stat().st_size)
        self.assertEqual(plan["items"][0]["asset_id"], a1["id"])
        self.assertEqual(plan["items"][0]["rel_path"], expected_rel)
        self.assertTrue(trash_file.is_file())

    def test_check_four_signal_categories_and_exit_codes_0_and_3(self) -> None:
        # Evergreen valid asset only -> exit 0.
        valid_doc = self.repo_docs / "evergreen.md"
        valid_doc.write_text("# Evergreen\nStable reference.\n", encoding="utf-8")
        A.register_asset(
            title="Stable Reference",
            category="guide",
            uri="asset://project_docs/evergreen.md",
            status="evergreen",
            repo_root=self.root,
            now=self.fixed_now,
        )
        proc_ok = run_cli(["lever_secondbrain.assets.cli", "--root", str(self.root), "check", "--json"])
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        ok_data = json.loads(proc_ok.stdout)
        self.assertEqual(ok_data["status"], "ok")
        self.assertEqual(ok_data["attention_count"], 0)

        # Add working, superseded, dangling, and trashed signals -> exit 3.
        dangling_src = self.repo_docs / "soon-gone.md"
        dangling_src.write_text("temp", encoding="utf-8")
        r_dang = A.register_asset(
            title="Dangling Guide",
            category="guide",
            uri="asset://project_docs/soon-gone.md",
            status="evergreen",
            repo_root=self.root,
            now=self.fixed_now,
        )
        dangling_src.unlink()  # create real dangling pointer

        inbox_f1 = self.base / "draft1.md"
        inbox_f1.write_text("draft 1", encoding="utf-8")
        r_old = A.register_asset(
            title="Draft V1",
            category="research",
            file_path=inbox_f1,
            status="working",
            repo_root=self.root,
            now=self.fixed_now,
        )
        inbox_f2 = self.base / "draft2.md"
        inbox_f2.write_text("draft 2", encoding="utf-8")
        A.register_asset(
            title="Draft V2",
            category="research",
            file_path=inbox_f2,
            status="working",
            replaces=r_old["asset"]["id"],
            repo_root=self.root,
            now=self.fixed_now,
        )

        inbox_trash = self.base / "obsolete.md"
        inbox_trash.write_text("obsolete", encoding="utf-8")
        r_ret = A.register_asset(
            title="Obsolete Asset",
            category="research",
            file_path=inbox_trash,
            status="working",
            repo_root=self.root,
            now=self.fixed_now,
        )
        A.retire_asset(r_ret["asset"]["id"], reason="done", repo_root=self.root, now=self.fixed_now)

        proc_att = run_cli(["lever_secondbrain.assets.cli", "--root", str(self.root), "check", "--json"])
        self.assertEqual(proc_att.returncode, 3, proc_att.stderr)
        att = json.loads(proc_att.stdout)
        self.assertEqual(att["status"], "attention")
        self.assertEqual(att["counts"]["dangling"], 1)
        self.assertEqual(att["dangling"][0]["id"], r_dang["asset"]["id"])
        self.assertEqual(att["counts"]["superseded"], 1)
        self.assertEqual(att["counts"]["working"], 1)
        self.assertEqual(att["counts"]["trashed"], 1)

    def test_security_traversal_symlink_escape_and_privacy_gates(self) -> None:
        outside = self.base / "outside_secret.txt"
        outside.write_text("outside data", encoding="utf-8")
        (self.repo_docs / "escape.md").symlink_to(outside)

        # Traversal and symlink escape blocked in register --uri and resolve.
        for bad_uri in (
            "asset://project_docs/../outside_secret.txt",
            "asset://project_docs/escape.md",
            "asset://project_docs//design.md",
            "asset://project_docs/a\\b.md",
        ):
            with self.assertRaises(A.AssetError):
                A.register_asset(title="Bad", category="guide", uri=bad_uri, repo_root=self.root)
            with self.assertRaises(A.AssetError):
                A.resolve_asset(bad_uri, repo_root=self.root)

        # Symlinked category directory escaping managed mount blocked on --file.
        outside_dir = self.base / "outside_dir"
        outside_dir.mkdir()
        (self.lib_root / "evilcat").symlink_to(outside_dir)
        normal = self.base / "normal.md"
        normal.write_text("clean content", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(title="Escape Cat", category="evilcat", file_path=normal, repo_root=self.root)

        # Post-registration symlink swap escaping managed mount blocked on retire; outside file untouched.
        r_swap = A.register_asset(
            title="Swap Target",
            category="research",
            file_path=normal,
            repo_root=self.root,
            now=self.fixed_now,
        )
        copied_swap = self.lib_root / "research" / "2026-12-27__normal.md"
        copied_swap.unlink()
        copied_swap.symlink_to(outside)
        with self.assertRaises(A.AssetError):
            A.retire_asset(r_swap["asset"]["id"], reason="swap check", repo_root=self.root, now=self.fixed_now)
        self.assertTrue(outside.is_file())
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside data")

        # Privacy & protected-zone keywords blocked in metadata and file content.
        clean_doc = self.repo_docs / "clean.md"
        clean_doc.write_text("Normal design note.\n", encoding="utf-8")
        for kw in (
            "ai-stop",
            "\u7981\u6b62\u8bfb\u53d6",
            "\u6211\u7684\u8bb0\u5f55",
            "\u53d7\u4fdd\u62a4\u8d44\u6599",
            "\u5bc6\u5c01\u5e95\u7a3f",
            "\u5907\u4efd",
        ):
            with self.assertRaises(A.AssetError):
                A.register_asset(
                    title=f"Doc {kw}",
                    category="guide",
                    uri="asset://project_docs/clean.md",
                    repo_root=self.root,
                )

        # Secret token in summary blocked.
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Normal Title",
                category="guide",
                uri="asset://project_docs/clean.md",
                summary="Uses sk-1234567890abcdefghijklmnop",
                repo_root=self.root,
            )

        # Secret token inside file content blocked.
        secret_file = self.base / "with_secret.md"
        secret_file.write_text("api_key: supersecretvalue12345\n", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Secret File",
                category="guide",
                file_path=secret_file,
                repo_root=self.root,
            )

        # Frontmatter ai-stop marker inside file blocked.
        stop_file = self.base / "marked_stop.md"
        stop_file.write_text("---\ntags: [ai-stop]\n---\nPrivate draft.\n", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Marked Stop",
                category="guide",
                file_path=stop_file,
                repo_root=self.root,
            )

        # Protected directory in source file path blocked.
        protected_dir = self.base / "\u53d7\u4fdd\u62a4\u8d44\u6599"
        protected_dir.mkdir()
        pfile = protected_dir / "note.md"
        pfile.write_text("content", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Safe Title",
                category="guide",
                file_path=pfile,
                repo_root=self.root,
            )

    def test_chinese_layout_path_mapping_and_state_query_integration_no_fts_pollution(self) -> None:
        # Verify zh-CN paths.local.toml maps to Chinese assets directory and filename.
        zh_root = make_repo(self.base / "zh_case", zh=True)
        zh_lib = self.base / "zh_lib"
        zh_lib.mkdir()
        (zh_root / ".runtime" / "assets_mounts.toml").write_text(
            f'[mounts.library]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(zh_lib))}\n',
            encoding="utf-8",
        )
        expected_dir = zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u8d44\u4ea7\u4e0e\u8d44\u6599"
        self.assertEqual(P.assets_dir(zh_root), expected_dir)
        self.assertEqual(A.registry_path(zh_root), expected_dir / "\u8d44\u4ea7\u603b\u6e05\u5355.md")

        # Seed 01-memory and build FTS5 index in English repo.
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 27, 9, 0, 0),
                source="agy",
                role="user",
                content="We discussed blueprint architecture today.",
                entry_id="mem-1",
            ),
            repo_root=self.root,
        )
        F.index_memory(repo_root=self.root)
        conn = sqlite3.connect(str(F.db_path(self.root)))
        try:
            count_before = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count_before, 1)

        # Without asset registry, state.cli query omits 'assets' key.
        proc_no_assets = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root),
            "query", "blueprint", "--mode", "fts",
        ])
        self.assertEqual(proc_no_assets.returncode, 0, proc_no_assets.stderr)
        res_no_assets = json.loads(proc_no_assets.stdout)
        self.assertNotIn("assets", res_no_assets)
        self.assertEqual(res_no_assets["count"], 1)

        # Register one active and one retired matching asset.
        active_doc = self.repo_docs / "blueprint.md"
        active_doc.write_text("# Blueprint\n", encoding="utf-8")
        retired_doc = self.repo_docs / "blueprint-old.md"
        retired_doc.write_text("# Old Blueprint\n", encoding="utf-8")
        r_act = A.register_asset(
            title="System Blueprint",
            category="architecture",
            uri="asset://project_docs/blueprint.md",
            status="evergreen",
            summary="Canonical blueprint document.",
            repo_root=self.root,
            now=self.fixed_now,
        )
        r_old = A.register_asset(
            title="Retired Blueprint",
            category="architecture",
            uri="asset://project_docs/blueprint-old.md",
            status="working",
            summary="Retired blueprint.",
            repo_root=self.root,
            now=self.fixed_now,
        )
        A.retire_asset(r_old["asset"]["id"], reason="old", repo_root=self.root, now=self.fixed_now)

        proc_with_assets = run_cli([
            "lever_secondbrain.state.cli", "--root", str(self.root),
            "query", "blueprint", "--mode", "fts",
        ])
        self.assertEqual(proc_with_assets.returncode, 0, proc_with_assets.stderr)
        res_with_assets = json.loads(proc_with_assets.stdout)
        self.assertIn("assets", res_with_assets)
        self.assertEqual([item["id"] for item in res_with_assets["assets"]], [r_act["asset"]["id"]])

        # FTS5 entries count must remain untouched (still 1).
        F.index_memory(repo_root=self.root)
        conn = sqlite3.connect(str(F.db_path(self.root)))
        try:
            count_after = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count_after, count_before)

    @unittest.skipIf(os.name == "nt", "POSIX shell wrapper test")
    def test_monthly_sh_runs_assets_audit_without_failing_on_exit_3(self) -> None:
        # Copy lever_secondbrain/ (excluding tests and __pycache__) and scripts into isolated root
        # so monthly.sh + run_locked_job.sh stay 100% hermetically inside temp dir.
        iso_root = (self.base / "iso_monthly").resolve()
        shutil.copytree(
            REPO / "lever_secondbrain",
            iso_root / "lever_secondbrain",
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
        )
        (iso_root / "vault" / "00-principles").mkdir(parents=True)
        (iso_root / "vault" / "01-memory").mkdir(parents=True)
        (iso_root / "vault" / "02-spaces" / "state").mkdir(parents=True)
        (iso_root / ".runtime" / "state").mkdir(parents=True)
        (iso_root / ".runtime" / "assets_mounts.toml").write_text(
            f'[mounts.project_docs]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(self.repo_docs))}\n',
            encoding="utf-8",
        )
        doc = self.repo_docs / "draft-guide.md"
        doc.write_text("# Draft\n", encoding="utf-8")
        A.register_asset(
            title="Draft Working Guide",
            category="guide",
            uri="asset://project_docs/draft-guide.md",
            status="working",
            repo_root=iso_root,
            now=self.fixed_now,
        )

        scripts_dir = iso_root / "scripts" / "jobs"
        scripts_dir.mkdir(parents=True)
        shutil.copy2(REPO / "scripts" / "run_locked_job.sh", iso_root / "scripts" / "run_locked_job.sh")
        shutil.copy2(REPO / "scripts" / "jobs" / "monthly.sh", scripts_dir / "monthly.sh")

        env = os.environ.copy()
        env["SB_REPO_ROOT"] = str(iso_root)
        env["SB_PYTHON"] = sys.executable
        env["PYTHONPATH"] = str(iso_root)
        proc = subprocess.run(
            ["/bin/bash", str(scripts_dir / "monthly.sh")],
            cwd=iso_root,
            env=env,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        log_file = iso_root / ".runtime" / "logs" / "scheduled_monthly.log"
        self.assertTrue(log_file.is_file())
        log_text = log_file.read_text(encoding="utf-8")
        self.assertIn("job=assets-audit exit=0", log_text)
        self.assertIn('"status": "attention"', log_text)
        self.assertIn('"working": 1', log_text)

    def test_markdown_escaping_and_canonical_json_round_trip(self) -> None:
        # 7C-B1: titles, summaries, origins, topics, and retired reasons containing |, \|, \\, and trailing \
        doc = self.repo_docs / "pipe-test.md"
        doc.write_text("# Escaping test\n", encoding="utf-8")
        tricky_title = "A | B \\| C \\\\ D trailing\\"
        tricky_summary = "Summary with pipe | escaped \\| double \\\\ and end\\"
        tricky_origin = "agent\\|v1\\2026-12-27"
        tricky_reason = "superseded | old\\path\\"

        reg = A.register_asset(
            title=tricky_title,
            category="research",
            uri="asset://project_docs/pipe-test.md",
            origin=tricky_origin,
            topics=["a|b", r"x\y"],
            summary=tricky_summary,
            repo_root=self.root,
            now=self.fixed_now,
        )
        aid = reg["asset"]["id"]
        A.retire_asset(aid, reason=tricky_reason, repo_root=self.root, now=self.fixed_now)

        # Reload through normal path (canonical JSON metadata).
        reloaded = A.list_assets(include_retired=True, repo_root=self.root)["assets"][0]
        self.assertEqual(reloaded["title"], tricky_title)
        self.assertEqual(reloaded["summary"], tricky_summary)
        self.assertEqual(reloaded["origin"], tricky_origin)
        self.assertEqual(reloaded["topics"], ["a|b", r"x\y"])
        self.assertEqual(reloaded["retired_reason"], tricky_reason)

        # Also verify pure Markdown table fallback (stripping sb-assets-meta comment) round-trips losslessly!
        raw_md = A.registry_path(self.root).read_text(encoding="utf-8")
        no_meta_md = "\n".join(
            ln for ln in raw_md.splitlines() if not ln.strip().startswith("<!-- sb-assets-meta:")
        ) + "\n"
        parsed_no_meta = A.parse_document(no_meta_md, "en")
        self.assertEqual(len(parsed_no_meta.assets), 1)
        rec = parsed_no_meta.assets[0]
        self.assertEqual(rec.title, tricky_title)
        self.assertEqual(rec.summary, tricky_summary)
        self.assertEqual(rec.origin, tricky_origin)
        self.assertEqual(rec.retired_reason, tricky_reason)

    def test_directory_uri_rejected_and_retire_never_moves_directory(self) -> None:
        # 7C-B2: directory URI cannot be registered.
        subdir = self.repo_docs / "folder_target"
        subdir.mkdir()
        (subdir / "inner.md").write_text("inner", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Directory Target",
                category="guide",
                uri="asset://project_docs/folder_target",
                repo_root=self.root,
                now=self.fixed_now,
            )

        # If a managed file is later swapped for a directory on disk, retire MUST NOT move it.
        src_file = self.base / "swap_dir.md"
        src_file.write_text("regular file", encoding="utf-8")
        r = A.register_asset(
            title="Dir Swap Guard",
            category="research",
            file_path=src_file,
            repo_root=self.root,
            now=self.fixed_now,
        )
        aid = r["asset"]["id"]
        managed_path = self.lib_root / "research" / "2026-12-27__swap_dir.md"
        managed_path.unlink()
        managed_path.mkdir()
        inner_marker = managed_path / "keep_me.txt"
        inner_marker.write_text("important", encoding="utf-8")

        ret = A.retire_asset(aid, reason="cleanup", repo_root=self.root, now=self.fixed_now)
        self.assertEqual(ret["status"], "retired")
        self.assertEqual(ret["file_action"], "not_regular_file")
        self.assertEqual(ret["trashed_path"], "")
        self.assertTrue(managed_path.is_dir())
        self.assertTrue(inner_marker.is_file())
        self.assertFalse((self.lib_root / "_trash").exists())

    def test_mount_roots_in_vault_or_protected_zone_and_protected_uri_path_blocked(self) -> None:
        # 7C-B3: mount root inside vault/ is rejected before any read or write.
        vault_sub = self.root / "vault" / "raw_assets"
        vault_sub.mkdir(parents=True)
        (vault_sub / "doc.md").write_text("hello", encoding="utf-8")
        bad_vault_cfg = self.root / ".runtime" / "vault_mount.toml"
        bad_vault_cfg.write_text(
            f'[mounts.inside_vault]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(vault_sub))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.list_asset_mounts(repo_root=self.root, config_path=bad_vault_cfg)
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Inside Vault",
                category="guide",
                uri="asset://inside_vault/doc.md",
                repo_root=self.root,
                config_path=bad_vault_cfg,
            )

        # Mount root inside a protected directory is rejected before any read or write.
        prot_root = self.base / "\u53d7\u4fdd\u62a4\u8d44\u6599" / "x"
        prot_root.mkdir(parents=True)
        (prot_root / "secret.md").write_text("top secret", encoding="utf-8")
        bad_prot_cfg = self.root / ".runtime" / "prot_mount.toml"
        bad_prot_cfg.write_text(
            f'[mounts.prot]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(prot_root))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.check_asset_mounts(repo_root=self.root, config_path=bad_prot_cfg)
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Protected Root",
                category="guide",
                uri="asset://prot/secret.md",
                repo_root=self.root,
                config_path=bad_prot_cfg,
            )

        # Protected path segment under an otherwise clean mount is rejected BEFORE opening the file.
        prot_sub = self.repo_docs / "\u53d7\u4fdd\u62a4\u8d44\u6599"
        prot_sub.mkdir()
        prot_file = prot_sub / "note.md"
        prot_file.write_text("never read this", encoding="utf-8")
        # Make file unreadable; if code attempted to open it, error would mention permission/cannot read
        # rather than protected path segment.
        os.chmod(prot_file, 0o000)
        try:
            with self.assertRaises(A.AssetError) as ctx:
                A.register_asset(
                    title="Clean Title",
                    category="guide",
                    uri="asset://project_docs/\u53d7\u4fdd\u62a4\u8d44\u6599/note.md",
                    repo_root=self.root,
                )
            self.assertIn("protected", str(ctx.exception).lower())
        finally:
            os.chmod(prot_file, 0o644)

    def test_exclusive_copy_retire_reason_privacy_and_malformed_trailer_guard(self) -> None:
        # 1. _exclusive_copy_file never overwrites an existing destination file.
        src = self.base / "src.md"
        dst = self.base / "dst.md"
        src.write_text("new content", encoding="utf-8")
        dst.write_text("existing content", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            A._exclusive_copy_file(src, dst)
        self.assertEqual(dst.read_text(encoding="utf-8"), "existing content")

        # 2. retire --reason is validated against protected keywords and secrets.
        doc = self.repo_docs / "retire-reason.md"
        doc.write_text("# Doc\n", encoding="utf-8")
        reg = A.register_asset(
            title="Reason Guard",
            category="guide",
            uri="asset://project_docs/retire-reason.md",
            repo_root=self.root,
            now=self.fixed_now,
        )
        aid = reg["asset"]["id"]
        with self.assertRaises(A.AssetError):
            A.retire_asset(aid, reason="contains ai-stop marker", repo_root=self.root, now=self.fixed_now)
        with self.assertRaises(A.AssetError):
            A.retire_asset(aid, reason="leaked sk-1234567890abcdefghijklmnop", repo_root=self.root, now=self.fixed_now)
        # Asset must still be active after rejected retire attempts.
        self.assertEqual(A.list_assets(repo_root=self.root)["count"], 1)

        # 3. Malformed hand-edited non-table line swallowing an A-YYYYMMDD-NN row into trailer raises AssetError.
        reg_path = A.registry_path(self.root)
        corrupted = (
            reg_path.read_text(encoding="utf-8").rstrip("\n")
            + "\n\nHand-edited interruption\n"
            + "| `A-20261227-99` | Swallowed | guide | working | `asset://project_docs/x.md` | manual | - | - | - | - |\n"
        )
        reg_path.write_text(corrupted, encoding="utf-8")
        with self.assertRaises(A.AssetError) as ctx:
            A.list_assets(repo_root=self.root)
        self.assertIn("malformed", str(ctx.exception).lower())

    def test_bidirectional_mount_isolation_and_managed_readonly_overlap_rejected(self) -> None:
        # 1. Managed mount root that is an ancestor of vault/ (and .runtime/) is rejected.
        ancestor_cfg = self.root / ".runtime" / "ancestor_mount.toml"
        ancestor_cfg.write_text(
            f'[mounts.anc]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(self.root))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.list_asset_mounts(repo_root=self.root, config_path=ancestor_cfg)
        with self.assertRaises(A.AssetError):
            A.check_asset_mounts(repo_root=self.root, config_path=ancestor_cfg)
        sample_src = self.base / "anc_src.md"
        sample_src.write_text("# Sample\n", encoding="utf-8")
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Ancestor Escape",
                category="guide",
                file_path=sample_src,
                mount="anc",
                repo_root=self.root,
                config_path=ancestor_cfg,
            )

        # 2. Mount root inside .runtime/ is also rejected.
        rt_sub = self.root / ".runtime" / "sub_assets"
        rt_sub.mkdir(parents=True)
        rt_cfg = self.root / ".runtime" / "runtime_mount.toml"
        rt_cfg.write_text(
            f'[mounts.rt]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(rt_sub))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.list_asset_mounts(repo_root=self.root, config_path=rt_cfg)

        # 3a. Overlapping managed parent containing readonly child is rejected; original file untouched.
        parent_a = self.base / "overlap_a"
        child_ro = parent_a / "readonly_child"
        child_ro.mkdir(parents=True)
        ro_file_a = child_ro / "important.md"
        ro_file_a.write_text("KEEP_RO_A", encoding="utf-8")
        cfg_overlap_a = self.root / ".runtime" / "overlap_a.toml"
        cfg_overlap_a.write_text(
            f'[mounts.m_parent]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(parent_a))}\n\n'
            f'[mounts.r_child]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(child_ro))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Overlap A",
                category="guide",
                uri="asset://r_child/important.md",
                repo_root=self.root,
                config_path=cfg_overlap_a,
            )
        self.assertTrue(ro_file_a.is_file())
        self.assertEqual(ro_file_a.read_text(encoding="utf-8"), "KEEP_RO_A")

        # 3b. Overlapping readonly parent containing managed child is rejected; original file untouched.
        parent_ro = self.base / "overlap_b"
        child_m = parent_ro / "managed_child"
        child_m.mkdir(parents=True)
        ro_file_b = parent_ro / "outer.md"
        ro_file_b.write_text("KEEP_RO_B", encoding="utf-8")
        cfg_overlap_b = self.root / ".runtime" / "overlap_b.toml"
        cfg_overlap_b.write_text(
            f'[mounts.r_parent]\ntype = "local_dir"\nmode = "readonly"\nroot = {json.dumps(str(parent_ro))}\n\n'
            f'[mounts.m_child]\ntype = "local_dir"\nmode = "managed"\nroot = {json.dumps(str(child_m))}\n',
            encoding="utf-8",
        )
        with self.assertRaises(A.AssetError):
            A.register_asset(
                title="Overlap B",
                category="guide",
                file_path=sample_src,
                mount="m_child",
                repo_root=self.root,
                config_path=cfg_overlap_b,
            )
        self.assertTrue(ro_file_b.is_file())
        self.assertEqual(ro_file_b.read_text(encoding="utf-8"), "KEEP_RO_B")
        self.assertFalse((child_m / "guide").exists())

        # 4. Defense-in-depth helper refuses mutation targets inside vault/, .runtime/, or readonly mount.
        valid_mounts = A._load_asset_mounts(self.root)
        for forbidden_target in (
            self.root / "vault" / "01-memory" / "x.md",
            self.root / ".runtime" / "x.md",
            self.repo_docs / "design-guide.md",
        ):
            with self.assertRaises(A.AssetError):
                A._assert_safe_mutation_target(
                    forbidden_target,
                    repo_root=self.root,
                    mounts=valid_mounts,
                    action="test write",
                )

    def test_retire_does_not_move_file_shared_by_active_asset(self) -> None:
        src = self.base / "shared_report.md"
        src.write_text("# Shared Report\nCanonical body.\n", encoding="utf-8")

        r1 = A.register_asset(
            title="Shared Report V1",
            category="research",
            file_path=src,
            repo_root=self.root,
            now=self.fixed_now,
        )
        a1 = r1["asset"]
        managed_file = self.lib_root / "research" / "2026-12-27__shared_report.md"
        self.assertTrue(managed_file.is_file())

        # Register A-02 pointing to the exact same managed URI via --replaces A-01.
        r2 = A.register_asset(
            title="Shared Report V2",
            category="research",
            uri=a1["uri"],
            replaces=a1["id"],
            repo_root=self.root,
            now=self.fixed_now,
        )
        a2 = r2["asset"]
        self.assertEqual(a2["uri"], a1["uri"])

        # Dry-run retire reports shared_with_active and moves nothing.
        dry = A.retire_asset(a1["id"], reason="replaced in place", dry_run=True, repo_root=self.root, now=self.fixed_now)
        self.assertEqual(dry["status"], "dry_run")
        self.assertEqual(dry["file_action"], "shared_with_active")
        self.assertEqual(dry["trashed_path"], "")

        # Real retire marks A-01 retired, does NOT move the shared file, and keeps A-02 resolvable.
        ret = A.retire_asset(a1["id"], reason="replaced in place", repo_root=self.root, now=self.fixed_now)
        self.assertEqual(ret["status"], "retired")
        self.assertEqual(ret["file_action"], "shared_with_active")
        self.assertEqual(ret["trashed_path"], "")
        self.assertTrue(managed_file.is_file())
        self.assertEqual(managed_file.read_text(encoding="utf-8"), "# Shared Report\nCanonical body.\n")
        self.assertFalse((self.lib_root / "_trash").exists())

        res_a2 = A.resolve_asset(a2["id"], repo_root=self.root)
        self.assertTrue(res_a2["exists"])
        self.assertEqual(Path(res_a2["resolved_path"]), managed_file)

    def test_unicode_line_separators_rejected_in_uri_escaped_in_meta_and_corrupted_meta_fails_closed(self) -> None:
        # 1. U+2028, U+2029, and U+0085 in URI are rejected by parse_scheme_uri and asset registry.
        for bad_uri in (
            "asset://project_docs/line\u2028sep.md",
            "asset://project_docs/para\u2029sep.md",
            "asset://project_docs/nel\x85sep.md",
            "asset://project_docs/trailing.md\u2028",
        ):
            with self.assertRaises(M.MediaError):
                M.parse_scheme_uri(bad_uri, A.ASSET_SCHEME)
            with self.assertRaises(A.AssetError):
                A.register_asset(title="Bad URI", category="guide", uri=bad_uri, repo_root=self.root)

        # 2a. U+2028 / U+2029 / U+0085 in rendered metadata are explicitly escaped and round-trip losslessly.
        rec_raw = A.AssetRecord(
            id="A-20261227-01",
            title="Line\u2028Title\u2029End\x85X",
            category="guide",
            uri="asset://project_docs/clean.md",
            status="working",
            origin="manual@2026-12-27",
            summary="Sum\u2028Part\u2029More\x85End",
            updated_at="2026-12-27T10:30:00+00:00",
        )
        rendered = A.render_document(
            A.AssetDoc(lang="en", preamble=A._default_preamble("en"), assets=[rec_raw], trailer=""),
            now=self.fixed_now,
        )
        self.assertNotIn("\u2028", rendered)
        self.assertNotIn("\u2029", rendered)
        self.assertNotIn("\x85", rendered)
        self.assertIn("\\u2028", rendered)
        self.assertIn("\\u2029", rendered)
        self.assertIn("\\u0085", rendered)
        reparsed = A.parse_document(rendered, "en")
        self.assertEqual(len(reparsed.assets), 1)
        self.assertEqual(reparsed.assets[0].title, rec_raw.title)
        self.assertEqual(reparsed.assets[0].summary, rec_raw.summary)

        # 2b. register_asset with U+2028 in title/summary sanitizes safely and round-trips cleanly.
        doc = self.repo_docs / "clean-sep.md"
        doc.write_text("# Clean\n", encoding="utf-8")
        reg = A.register_asset(
            title="Title\u2028Line",
            category="guide",
            uri="asset://project_docs/clean-sep.md",
            summary="Summary\u2029Next\x85Line",
            repo_root=self.root,
            now=self.fixed_now,
        )
        self.assertEqual(reg["asset"]["title"], "Title Line")
        self.assertEqual(reg["asset"]["summary"], "Summary Next Line")
        reg_text = A.registry_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn("\u2028", reg_text)
        self.assertNotIn("\u2029", reg_text)
        self.assertNotIn("\x85", reg_text)
        listed = A.list_assets(repo_root=self.root)["assets"]
        self.assertEqual(listed[0]["title"], "Title Line")
        self.assertEqual(listed[0]["summary"], "Summary Next Line")

        # 3. Corrupted <!-- sb-assets-meta: lines fail closed with AssetError instead of falling back to {}.
        for bad_meta_line in (
            '<!-- sb-assets-meta: {"A-20261227-01": ',
            "<!-- sb-assets-meta: {invalid-json} -->",
            "<!-- sb-assets-meta: [1, 2, 3] -->",
        ):
            broken_doc = "\n".join(
                bad_meta_line if ln.strip().startswith("<!-- sb-assets-meta:") else ln
                for ln in reg_text.splitlines()
            ) + "\n"
            with self.assertRaises(A.AssetError):
                A.parse_document(broken_doc, "en")

    def test_file_registration_blocks_unexpanded_protected_symlink_and_vault_or_runtime_sources(self) -> None:
        # 1. Symlinked folder carrying protected keyword pointing to a clean dir is blocked.
        clean_dir = self.base / "clean_external"
        clean_dir.mkdir()
        clean_file = clean_dir / "report.md"
        clean_file.write_text("# Clean report\n", encoding="utf-8")
        protected_link_dir = self.base / "\u53d7\u4fdd\u62a4\u8d44\u6599_link"
        protected_link_dir.symlink_to(clean_dir)
        with self.assertRaises(A.AssetError) as ctx:
            A.register_asset(
                title="Symlinked Protected Dir",
                category="research",
                file_path=protected_link_dir / "report.md",
                repo_root=self.root,
                now=self.fixed_now,
            )
        self.assertIn("protected", str(ctx.exception).lower())

        # 2. Symlink filename carrying a sensitive token pointing to a clean file is blocked.
        secret_link = self.base / "sk-1234567890abcdefghijklmnop.md"
        secret_link.symlink_to(clean_file)
        with self.assertRaises(A.AssetError) as ctx2:
            A.register_asset(
                title="Sensitive Symlink Name",
                category="research",
                file_path=secret_link,
                repo_root=self.root,
                now=self.fixed_now,
            )
        self.assertIn("sensitive", str(ctx2.exception).lower())

        # 3. Source files inside vault/ or .runtime/ (and symlinks into/from them) are rejected.
        vault_src = self.root / "vault" / "01-memory" / "raw.md"
        vault_src.write_text("# Raw memory\n", encoding="utf-8")
        runtime_src = self.root / ".runtime" / "state" / "dump.md"
        runtime_src.write_text("# Runtime dump\n", encoding="utf-8")
        link_into_vault = self.base / "link_to_vault.md"
        link_into_vault.symlink_to(vault_src)
        link_from_vault = self.root / "vault" / "02-spaces" / "link_out.md"
        link_from_vault.symlink_to(clean_file)

        for forbidden_src in (vault_src, runtime_src, link_into_vault, link_from_vault):
            with self.assertRaises(A.AssetError):
                A.register_asset(
                    title="Forbidden Source",
                    category="research",
                    file_path=forbidden_src,
                    repo_root=self.root,
                    now=self.fixed_now,
                )
        self.assertFalse((self.lib_root / "research").exists())
        self.assertFalse(A.registry_path(self.root).exists())


if __name__ == "__main__":
    unittest.main()
