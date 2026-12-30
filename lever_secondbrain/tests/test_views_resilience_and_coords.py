#!/usr/bin/env python3
"""Tests for views LLM resilience, vault-aware coordinate validation, curated plane protection, and CLI."""

from __future__ import annotations

import datetime as dt
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.validator import validate_file
from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import consolidate as KC
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.query import reader as QR
from lever_secondbrain.runtime import curated as RC
from lever_secondbrain.runtime import planes as RP
from lever_secondbrain.state import live_notes as LN
from lever_secondbrain.views import builder as VB
from lever_secondbrain.views import cli as VCLI

REPO = Path(__file__).resolve().parents[2]


def _make_repo(base: Path, name: str = "repo") -> Path:
    root = (base / name).resolve()
    (root / "lever_secondbrain").mkdir(parents=True)
    (root / "vault" / "00-principles").mkdir(parents=True)
    (root / "vault" / "01-memory").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "state").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "cognition" / "formal").mkdir(parents=True)
    (root / "vault" / "02-spaces" / "knowledge").mkdir(parents=True)
    (root / ".runtime" / "state").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / "vault" / "evolution-log.md").write_text("- baseline initialized\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    return root


def _add_entry(
    root: Path,
    when: dt.datetime,
    role: str,
    content: str,
    eid: str,
    *,
    source: str = "agent-x",
    kind: str = "dialogue",
) -> str:
    res = append_entry(
        CaptureEntry(
            timestamp=when,
            source=source,
            role=role,  # type: ignore[arg-type]
            content=content,
            kind=kind,
            entry_id=eid,
        ),
        repo_root=root,
    )
    return res.coordinate


def _run_views_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = VCLI.main(argv)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _make_http_error(code: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://api.example.invalid/v1/chat/completions",
        code=code,
        msg=f"HTTP {code}",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")),
    )


class ViewsResilienceAndCoordsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = _make_repo(self.base)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _configure_models(self, key: str = "secret-token-value-123456") -> None:
        (self.root / ".runtime" / "models.env").write_text(
            "SB_MODEL_DEFAULT_BASE=https://api.example.invalid/v1\n"
            f"SB_MODEL_DEFAULT_KEY={key}\n"
            "SB_MODEL_DEFAULT_MODEL=test-model\n",
            encoding="utf-8",
        )

    def test_http_400_sanitized_snippet_no_key_leak_and_no_retry(self) -> None:
        api_key = "custom_raw_bearer_99887766"
        self._configure_models(key=api_key)
        (self.root / ".runtime" / "personal-markers.txt").write_text("PrivateMarkerToken\n", encoding="utf-8")

        long_detail = (
            f"bad request using {api_key} and PrivateMarkerToken "
            "contact alice@example.com or 13812345678\n\t" + ("z" * 400)
        )
        attempts = 0

        def fake_urlopen(req: urllib.request.Request, timeout: int = 600):
            nonlocal attempts
            attempts += 1
            raise _make_http_error(400, long_detail)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep") as sleep_mock:
            with self.assertRaises(VB.ViewsError) as ctx:
                VB.call_openai_compatible("sys-prompt", "user-prompt-text", self.root)

        msg = str(ctx.exception)
        self.assertEqual(attempts, 1)
        sleep_mock.assert_not_called()
        self.assertIn("HTTP 400", msg)
        self.assertIn("prompt_chars=26", msg)
        self.assertNotIn(api_key, msg)
        self.assertNotIn("PrivateMarkerToken", msg)
        self.assertNotIn("alice@example.com", msg)
        self.assertNotIn("13812345678", msg)
        self.assertIn("[redacted]", msg)
        detail_part = msg.split(": ", 1)[1]
        self.assertLessEqual(len(detail_part), 300)

    def test_transient_retries_recover_on_429_500_urlerror_and_timeout(self) -> None:
        self._configure_models()

        # 429 -> 500 -> 200 recovery
        side_effects: list[object] = [
            _make_http_error(429, "rate limited"),
            _make_http_error(503, "upstream busy"),
            _FakeHTTPResponse({"choices": [{"message": {"content": "ok-after-http-retries"}}]}),
        ]
        sleeps: list[float] = []

        def fake_urlopen_http(req: urllib.request.Request, timeout: int = 600):
            item = side_effects.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_http), mock.patch(
            "time.sleep", side_effect=lambda s: sleeps.append(s)
        ):
            out = VB.call_openai_compatible("sys", "usr", self.root)
        self.assertEqual(out, "ok-after-http-retries")
        self.assertEqual(sleeps, [2.0, 5.0])

        # URLError -> TimeoutError -> 200 recovery
        side_effects_net: list[object] = [
            urllib.error.URLError("dns glitch"),
            TimeoutError("read timed out"),
            _FakeHTTPResponse({"choices": [{"message": {"content": "ok-after-net-retries"}}]}),
        ]
        sleeps_net: list[float] = []

        def fake_urlopen_net(req: urllib.request.Request, timeout: int = 600):
            item = side_effects_net.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_net), mock.patch(
            "time.sleep", side_effect=lambda s: sleeps_net.append(s)
        ):
            out2 = VB.call_openai_compatible("sys", "usr", self.root)
        self.assertEqual(out2, "ok-after-net-retries")
        self.assertEqual(sleeps_net, [2.0, 5.0])

        # Exhausted 500 raises sanitized ViewsError
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=lambda req, timeout=600: (_ for _ in ()).throw(_make_http_error(500, "internal crash")),
        ), mock.patch("time.sleep"):
            with self.assertRaises(VB.ViewsError) as ctx:
                VB.call_openai_compatible("sys", "usr", self.root)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertIn("internal crash", str(ctx.exception))

    def test_collect_day_skips_suppressed_entries(self) -> None:
        c_keep = _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "keep this entry", "u-keep")
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 5), "user", "withdraw by id", "u-drop-id")
        c_drop_coord = _add_entry(
            self.root, dt.datetime(2026, 12, 25, 9, 10), "assistant", "withdraw by coord", "a-drop-coord"
        )
        RP.suppress_entry("u-drop-id", "mistake", repo_root=self.root)
        RP.suppress_entry(c_drop_coord, "noisy coord", repo_root=self.root)

        entries, counts = VB.collect_day("2026-12-25", self.root)
        self.assertEqual([e["coordinate"] for e in entries], [c_keep])
        self.assertEqual(counts, {"user": 1})

        # Also check explicit vault override path
        vault_entries, vault_counts = VB.collect_day("2026-12-25", self.root, vault=self.root / "vault")
        self.assertEqual([e["coordinate"] for e in vault_entries], [c_keep])
        self.assertEqual(vault_counts, {"user": 1})

    def test_prewrite_coord_validation_with_vault_override(self) -> None:
        ext_vault = self.base / "ext_vault"
        (ext_vault / "01-memory" / "dialogue").mkdir(parents=True)
        (ext_vault / "02-spaces" / "state").mkdir(parents=True)
        (ext_vault / "evolution-log.md").write_text("- vault fact\n", encoding="utf-8")

        # Write entry directly into external vault 01-memory (NOT in self.root/vault)
        ext_root = _make_repo(self.base, "ext_writer")
        c_prev = _add_entry(ext_root, dt.datetime(2026, 12, 24, 14, 0), "user", "prior day work", "prev-1")
        c_today = _add_entry(ext_root, dt.datetime(2026, 12, 25, 10, 0), "user", "today milestone", "today-1")
        shutil.copytree(ext_root / "vault" / "01-memory", ext_vault / "01-memory", dirs_exist_ok=True)

        bad_none = "dialogue/2026-12-25__agent-x.md#20261225-none"
        bad_null = "dialogue/2026-12-25__agent-x.md#20261225-null"
        bad_xxxx = "dialogue/2026-12-25__agent-x.md#20261225-xxxx"
        bad_87xx = "dialogue/2026-12-25__agent-x.md#20261225-87xx"
        bad_missing = "dialogue/2026-12-25__agent-x.md#does-not-exist"

        def fake_llm(system: str, user: str) -> str:
            return json.dumps({
                "daily": (
                    "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 10:00\n\n"
                    f"- Real item (`{c_today}`, `{bad_none}`)\n"
                    f"- Pure hallucination (`{bad_87xx}`)\n"
                ),
                "event_index": (
                    "# Event index\n\n"
                    "| Event | Status | First raised | Last updated | One-line current state | Blocker / next step | Source coordinates |\n"
                    "| --- | --- | --- | --- | --- | --- | --- |\n"
                    f"| Prior | active | 2026-12-24 | 2026-12-25 | ok | none | `{c_prev}`, `{bad_null}` |\n"
                    f"| Phantom | active | 2026-12-25 | 2026-12-25 | ok | none | `{bad_xxxx}` |\n"
                ),
                "hot_memory": (
                    "# Hot memory\n"
                    f"- Active (`{c_today}`) · `{bad_missing}`\n"
                ),
                "timeline_events": [
                    {
                        "level": "major",
                        "domain": "engineering",
                        "summary": "Shipped coordinate guard",
                        "coordinates": [c_today, bad_none, bad_87xx, bad_missing],
                    }
                ],
            })

        # Ensure reader.get_by_coordinate is NOT used (vault-unaware)
        with mock.patch.object(QR, "get_by_coordinate", side_effect=AssertionError("must not call get_by_coordinate")):
            report = VB.build_views("2026-12-25", repo_root=self.root, vault=ext_vault, llm=fake_llm)

        self.assertTrue(report["ok"])
        self.assertGreaterEqual(report["sanitized_coords"], 7)
        for bad in (bad_none, bad_null, bad_xxxx, bad_87xx, bad_missing):
            self.assertIn(bad, report["dropped_invalid_coords"])

        daily_txt = Path(report["outputs"]["daily"]).read_text(encoding="utf-8")
        index_txt = Path(report["outputs"]["event_index"]).read_text(encoding="utf-8")
        hot_txt = Path(report["outputs"]["hot_memory"]).read_text(encoding="utf-8")
        tl_txt = Path(report["outputs"]["timeline"]).read_text(encoding="utf-8")

        self.assertIn(c_today, daily_txt)
        self.assertIn(c_prev, index_txt)
        self.assertIn(c_today, hot_txt)
        self.assertIn(c_today, tl_txt)
        for bad in (bad_none, bad_null, bad_xxxx, bad_87xx, bad_missing):
            self.assertNotIn(bad, daily_txt)
            self.assertNotIn(bad, index_txt)
            self.assertNotIn(bad, hot_txt)
            self.assertNotIn(bad, tl_txt)
        self.assertNotIn("()", daily_txt)

    def test_views_and_consolidate_curated_and_immutable_write_guards(self) -> None:
        # 1. views/builder.py refuses immutable target unconditionally
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nimmutable = ["vault/02-spaces/state/hot-memory.md"]\n',
            encoding="utf-8",
        )
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "hello", "u1")

        def ok_llm(system: str, user: str) -> str:
            return json.dumps({
                "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 09:00",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- item",
            })

        with self.assertRaises(VB.ViewsError):
            VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)

        # 2. views/builder.py refuses non-derived curated file, allows derived curated file
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\ncurated = ["vault/02-spaces/state/hot-memory.md"]\n',
            encoding="utf-8",
        )
        hpath = self.root / "vault" / "02-spaces" / "state" / "hot-memory.md"
        hpath.write_text("# Hand-written personal curated card\nDo not overwrite.\n", encoding="utf-8")
        with self.assertRaises(VB.ViewsError):
            VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("Hand-written personal curated card", hpath.read_text(encoding="utf-8"))

        # Replacing with derived header allows subsequent rebuild
        hpath.write_text("<!-- sb-views-1 derived: stub -->\n# Hot memory\n", encoding="utf-8")
        rep = VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertTrue(rep["ok"])

        # 3. knowledge/consolidate.py refuses immutable MOC & non-MOC curated file
        KS.init_layout(self.root, lang="en")
        moc = self.root / "vault" / "02-spaces" / "cognition" / "topic-index.md"
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nimmutable = ["vault/02-spaces/cognition/topic-index.md"]\n',
            encoding="utf-8",
        )
        with self.assertRaises(KS.KnowledgeError):
            KC.consolidate(repo_root=self.root, lang="en", write_moc=True)

        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\ncurated = ["vault/02-spaces/cognition/topic-index.md"]\n',
            encoding="utf-8",
        )
        moc.write_text("# Hand-authored curated topic index\n", encoding="utf-8")
        with self.assertRaises(KS.KnowledgeError):
            KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
        self.assertIn("Hand-authored curated topic index", moc.read_text(encoding="utf-8"))

        # Removing file (creating new) works, and refreshing the generated MOC also works
        moc.unlink()
        crep1 = KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
        self.assertTrue(crep1["moc_written"])
        crep2 = KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
        self.assertTrue(crep2["moc_written"])

    def test_promote_to_immutable_keep_link_archive_and_guards(self) -> None:
        kdir = self.root / "vault" / "02-spaces" / "knowledge"

        # 1. keep (idempotent + validated + origin preserved)
        f_keep = kdir / "keep-note.md"
        f_keep.write_text("# Keep Note\n\nDurable insight body.\n", encoding="utf-8")
        dry = RC.promote_to_immutable(self.root, f_keep, dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        self.assertIsNone(dry["coordinate"])

        rep_keep = RC.promote_to_immutable(self.root, f_keep, post_action="keep", reason="archive insight")
        self.assertEqual(rep_keep["status"], "promoted")
        self.assertTrue(rep_keep["validated"])
        self.assertTrue(f_keep.is_file())
        mem_file = Path(rep_keep["memory_path"])
        _, errs = validate_file(mem_file)
        self.assertEqual(errs, [])
        self.assertIn("origin: 02-spaces/knowledge/keep-note.md", mem_file.read_text(encoding="utf-8"))
        # Second promote is idempotent
        rep_dup = RC.promote_to_immutable(self.root, f_keep, post_action="keep")
        self.assertEqual(rep_dup["status"], "already_promoted")

        # 2. link annotates source with sb-promoted marker
        f_link = kdir / "link-note.md"
        f_link.write_text("# Linked Note\n\nLinkable knowledge.\n", encoding="utf-8")
        rep_link = RC.promote_to_immutable(self.root, f_link, post_action="link")
        self.assertEqual(rep_link["status"], "promoted")
        linked_text = f_link.read_text(encoding="utf-8")
        self.assertIn(f"<!-- sb-promoted: {rep_link['coordinate']} -->", linked_text)
        self.assertIn("Linkable knowledge.", linked_text)

        # 3. archive moves source into _archived/
        f_arch = kdir / "arch-note.md"
        f_arch.write_text("# Archive Note\n\nFreeze and archive.\n", encoding="utf-8")
        rep_arch = RC.promote_to_immutable(self.root, f_arch, post_action="archive")
        self.assertEqual(rep_arch["status"], "promoted")
        self.assertFalse(f_arch.exists())
        self.assertTrue(Path(rep_arch["archived_path"]).is_file())
        self.assertEqual(Path(rep_arch["archived_path"]).parent.name, "_archived")

        # 4. delegates sb-live-note-v1 inside live-notes to live_notes.freeze_live_note
        LN.sync_live_notes(
            self.root,
            [{
                "id": "ln-promote-1",
                "title": "Live Draft",
                "folder": "Inbox",
                "content": "Live draft to freeze via promote.",
            }],
        )
        ln_file = next((self.root / "vault" / "02-spaces" / "state" / "live-notes").glob("*.md"))
        rep_ln = RC.promote_to_immutable(self.root, ln_file, post_action="archive")
        self.assertEqual(rep_ln["delegated_to"], "live_notes.freeze_live_note")
        self.assertEqual(rep_ln["status"], "frozen")
        self.assertFalse(ln_file.exists())
        self.assertTrue(Path(rep_ln["archived_path"]).is_file())

        # 5. refuses immutable, protected, and ai-stop files
        imm_file = self.root / "vault" / "00-principles" / "00-personal-principles.md"
        imm_file.write_text("# Principle\n", encoding="utf-8")
        with self.assertRaises(RC.CuratedError):
            RC.promote_to_immutable(self.root, imm_file)

        prot_file = self.root / "vault" / "\u6211\u7684\u8bb0\u5f55" / "private.md"
        prot_file.parent.mkdir(parents=True)
        prot_file.write_text("private\n", encoding="utf-8")
        with self.assertRaises(RC.CuratedError):
            RC.promote_to_immutable(self.root, prot_file)

        stop_file = kdir / "stopped.md"
        stop_file.write_text("---\nai-stop: true\n---\nsecret\n", encoding="utf-8")
        with self.assertRaises(RC.CuratedError):
            RC.promote_to_immutable(self.root, stop_file)

    def test_init_curated_git_opt_in_and_gitignore_exclusions(self) -> None:
        sdir = self.root / "vault" / "02-spaces"
        dry = RC.init_curated_git(self.root, dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        self.assertFalse((sdir / ".git").exists())
        self.assertFalse((sdir / ".gitignore").exists())

        rep = RC.init_curated_git(self.root)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["status"], "initialized")
        self.assertTrue((sdir / ".git").is_dir())
        self.assertTrue((sdir / ".gitignore").is_file())

        gi_text = (sdir / ".gitignore").read_text(encoding="utf-8")
        for required in (
            "01-memory/",
            "00-principles/",
            ".runtime/",
            "\u6211\u7684\u8bb0\u5f55/",
            "state/daily/",
            "state/timeline/",
            "state/event-index.md",
            "state/hot-memory.md",
            "cognition/topic-index.md",
            "*.pdf",
            "*.mp4",
            "*.sqlite",
        ):
            self.assertIn(required, gi_text)

        # Verify git check-ignore actually excludes forbidden paths inside spaces_dir
        for ignored_rel in (
            "01-memory/dialogue/2026-12-25.md",
            "00-principles/00-personal-principles.md",
            ".runtime/state/jobs.json",
            "\u6211\u7684\u8bb0\u5f55/secret.md",
            "state/daily/2026-12-25.md",
            "state/timeline/2026.md",
            "state/event-index.md",
            "state/hot-memory.md",
            "cognition/topic-index.md",
            "assets/scan.pdf",
            "assets/clip.mp4",
        ):
            proc = subprocess.run(
                ["git", "-C", str(sdir), "check-ignore", "-q", ignored_rel],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"expected git to ignore {ignored_rel}")

        # Verify curated knowledge page is NOT ignored
        proc_cur = subprocess.run(
            ["git", "-C", str(sdir), "check-ignore", "-q", "knowledge/architecture.md"],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(proc_cur.returncode, 0)

        # Idempotent second call
        rep2 = RC.init_curated_git(self.root)
        self.assertEqual(rep2["status"], "already_initialized")

    def test_views_cli_promote_and_init_curated_git(self) -> None:
        note = self.root / "vault" / "02-spaces" / "knowledge" / "cli-note.md"
        note.write_text("# CLI Note\n\nPromoted via CLI.\n", encoding="utf-8")

        rc, out, err = _run_views_cli([
            "promote",
            str(note),
            "--root",
            str(self.root),
            "--stream",
            "writing",
            "--post-action",
            "link",
            "--reason",
            "cli test",
            "--json",
        ])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "promoted")
        self.assertEqual(payload["post_action"], "link")
        self.assertIn("<!-- sb-promoted:", note.read_text(encoding="utf-8"))

        rc2, out2, err2 = _run_views_cli([
            "init-curated-git",
            "--root",
            str(self.root),
            "--dry-run",
            "--json",
        ])
        self.assertEqual(rc2, 0, err2)
        payload2 = json.loads(out2)
        self.assertEqual(payload2["status"], "dry_run")
        self.assertFalse((self.root / "vault" / "02-spaces" / ".git").exists())


if __name__ == "__main__":
    unittest.main()
