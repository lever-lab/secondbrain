#!/usr/bin/env python3
"""Tests for views LLM resilience, vault-aware coordinate validation, curated plane protection, and CLI."""

from __future__ import annotations

import datetime as dt
import errno
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import writer as CW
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
        self.assertEqual(moc.read_text(encoding="utf-8").splitlines()[0], KC.MOC_HEADER_LINE)
        crep2 = KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
        self.assertTrue(crep2["moc_written"])

        # Exact header equality: trailing space or altered prefix on MOC header or legacy header must be refused
        for bad_hdr in (
            KC.MOC_HEADER_LINE + " ",
            "<!-- sb-cognition-moc-1 custom -->\n# Custom\n",
            " # Personal Cognition Topic Index (MOC)\n\n> Read-only derived view generated by `lever_secondbrain.knowledge.cli consolidate --write-moc`. Formal cognition pages are never modified.\n",
        ):
            moc.write_text(bad_hdr, encoding="utf-8")
            with self.assertRaises(KS.KnowledgeError):
                KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
            self.assertEqual(moc.read_text(encoding="utf-8"), bad_hdr)

        # Ordinary hand-written file mentioning `consolidate --write-moc` in lines 1-6 must be refused
        prose_doc = (
            "# Personal MOC Guide\n\n"
            "Run `python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc` weekly.\n"
            "Keep my manual notes intact.\n"
        )
        moc.write_text(prose_doc, encoding="utf-8")
        with self.assertRaises(KS.KnowledgeError):
            KC.consolidate(repo_root=self.root, lang="en", write_moc=True)
        self.assertEqual(moc.read_text(encoding="utf-8"), prose_doc)

    def test_spaced_coordinates_and_suppressed_hash_header(self) -> None:
        spaced_dir = self.root / "vault" / "01-memory" / "my notes"
        spaced_dir.mkdir(parents=True)
        res_valid = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 25, 11, 0),
                source="note-app",
                role="note",
                content="spaced valid note",
                kind="dialogue",
                stream_dir="my notes",
                entry_id="sp-valid",
            ),
            repo_root=self.root,
        )
        res_supp = append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 25, 11, 5),
                source="note-app",
                role="note",
                content="spaced suppressed note",
                kind="dialogue",
                stream_dir="my notes",
                entry_id="sp-supp",
            ),
            repo_root=self.root,
        )
        RP.suppress_entry(res_supp.coordinate, "withdrawn", repo_root=self.root)
        bad_spaced = "my notes/2026-12-25__note-app.md#missing-id"

        # Valid coordinate containing consecutive spaces on the same line as a dropped placeholder
        dbl_space_dir = self.root / "vault" / "01-memory" / "team  notes"
        dbl_space_dir.mkdir(parents=True)
        (dbl_space_dir / "day.md").write_text(
            "---\n"
            "schema: sb-mem-v2\n"
            "date: 2026-12-25\n"
            "source: notes\n"
            "stream: note\n"
            "---\n\n"
            "## [11:10] note \u00b7 id:id1\n"
            "<!-- ts: 2026-12-25T11:10:00+08:00 -->\n"
            "double space note\n",
            encoding="utf-8",
        )
        dbl_coord = "team  notes/day.md#id1"
        bad_placeholder = "team  notes/day.md#20261225-none"

        def fake_llm(system: str, user: str) -> str:
            return json.dumps({
                "daily": (
                    "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 11:00\n\n"
                    f"- Kept (`{res_valid.coordinate}`)\n"
                    f"- Kept double space (`{dbl_coord}`, `{bad_placeholder}`)\n"
                    f"- Dropped invalid (`{bad_spaced}`)\n"
                    f"- Dropped suppressed (`{res_supp.coordinate}`)\n"
                ),
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- item",
            })

        rep = VB.build_views("2026-12-25", repo_root=self.root, llm=fake_llm)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["sanitized_coords"], 3)
        self.assertEqual(rep["dropped_invalid_coords"], [bad_placeholder, bad_spaced, res_supp.coordinate])
        daily_txt = Path(rep["outputs"]["daily"]).read_text(encoding="utf-8")
        self.assertIn(res_valid.coordinate, daily_txt)
        self.assertIn(f"`{dbl_coord}`", daily_txt)
        self.assertNotIn(bad_placeholder, daily_txt)
        self.assertNotIn(bad_spaced, daily_txt)
        self.assertNotIn(res_supp.coordinate, daily_txt)
        first_line = daily_txt.splitlines()[0]
        self.assertEqual(rep["suppressed_hash"], RP.suppressed_state_hash(self.root))
        self.assertIn(f"suppressed_hash: {rep['suppressed_hash']}", first_line)

        # Suppressing another entry changes suppressed_hash in subsequent digest header
        RP.suppress_entry(res_valid.coordinate, "withdrawn later", repo_root=self.root)
        rep2 = VB.build_views("2026-12-25", repo_root=self.root, llm=fake_llm)
        self.assertNotEqual(rep2["suppressed_hash"], rep["suppressed_hash"])

    def test_build_views_atomic_precheck_rollback_and_concurrent_conflicts(self) -> None:
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "worklog", "u-atom")
        vdir = self.root / "vault" / "02-spaces" / "state"
        dpath = vdir / "daily" / "2026-12-25.md"
        ipath = vdir / "event-index.md"
        hpath = vdir / "hot-memory.md"
        tpath = vdir / "timeline" / "2026.md"

        # Seed existing files to verify last-target refusal leaves first 3 untouched
        dpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.parent.mkdir(parents=True, exist_ok=True)
        dpath.write_text("<!-- sb-views-1 derived: old -->\n# Old Daily\n", encoding="utf-8")
        ipath.write_text("<!-- sb-views-1 derived: old -->\n# Old Index\n", encoding="utf-8")
        hpath.write_text("<!-- sb-views-1 derived: old -->\n# Old Hot\n", encoding="utf-8")
        tpath.write_text("# Hand-written timeline\n", encoding="utf-8")
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\ncurated = ["vault/02-spaces/state/timeline/2026.md"]\n',
            encoding="utf-8",
        )

        llm_calls = 0

        def counting_llm(system: str, user: str) -> str:
            nonlocal llm_calls
            llm_calls += 1
            return json.dumps({
                "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 09:00",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- new item",
            })

        with self.assertRaises(VB.ViewsError):
            VB.build_views("2026-12-25", repo_root=self.root, llm=counting_llm)
        self.assertEqual(llm_calls, 0)
        self.assertIn("# Old Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Old Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Old Hot", hpath.read_text(encoding="utf-8"))

        # Mid-commit failure on timeline rolls back daily, event_index, and hot_memory
        (self.root / ".runtime" / "hardening.toml").unlink()
        tpath.unlink()
        with mock.patch.object(VB, "upsert_day_events", side_effect=VB.ViewsError("simulated timeline crash")):
            with self.assertRaises(VB.ViewsError):
                VB.build_views("2026-12-25", repo_root=self.root, llm=counting_llm)
        self.assertIn("# Old Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Old Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Old Hot", hpath.read_text(encoding="utf-8"))

        # Concurrent create conflict on new target via _atomic_write
        new_target = vdir / "daily" / "2026-12-26.md"
        orig_create = VB._create_new_exclusive

        def racing_create(path: Path, payload: bytes) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Concurrent writer arrived first\n", encoding="utf-8")
            orig_create(path, payload)

        with mock.patch.object(VB, "_create_new_exclusive", side_effect=racing_create):
            with self.assertRaises(VB.ViewsError) as ctx_new:
                VB._atomic_write(new_target, "<!-- sb-views-1 derived -->\n# Mine\n", repo_root=self.root)
        self.assertIn("conflict", str(ctx_new.exception))
        self.assertEqual(new_target.read_text(encoding="utf-8"), "# Concurrent writer arrived first\n")

        # Concurrent replace conflict on existing curated target
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\ncurated = ["vault/02-spaces/state/hot-memory.md"]\n',
            encoding="utf-8",
        )
        orig_replace = VB._replace_existing_atomic

        def racing_replace(path: Path, payload: bytes) -> None:
            # Simulate concurrent modification before commit check runs
            raise AssertionError("should have aborted before _replace_existing_atomic")

        orig_inspect = VB._inspect_view_target

        def race_after_inspect(path: Path, *, policy: RP.PlanePolicy):
            snap = orig_inspect(path, policy=policy)
            if path == hpath and snap is not None:
                path.write_text("# Concurrent manual replacement\n", encoding="utf-8")
            return snap

        with mock.patch.object(VB, "_inspect_view_target", side_effect=race_after_inspect), mock.patch.object(
            VB, "_replace_existing_atomic", side_effect=racing_replace
        ):
            with self.assertRaises(VB.ViewsError) as ctx_rep:
                VB._atomic_write(hpath, "<!-- sb-views-1 derived -->\n# New Hot\n", repo_root=self.root)
        self.assertIn("conflict", str(ctx_rep.exception))
        self.assertEqual(hpath.read_text(encoding="utf-8"), "# Concurrent manual replacement\n")

    def test_build_views_suppression_drift_and_post_timeline_rollback(self) -> None:
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 0), "user", "worklog", "u-drift")
        vdir = self.root / "vault" / "02-spaces" / "state"
        dpath = vdir / "daily" / "2026-12-25.md"
        ipath = vdir / "event-index.md"
        hpath = vdir / "hot-memory.md"
        tpath = vdir / "timeline" / "2026.md"
        dpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.parent.mkdir(parents=True, exist_ok=True)
        dpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Daily\n", encoding="utf-8")
        ipath.write_text("<!-- sb-views-1 derived: base -->\n# Base Index\n", encoding="utf-8")
        hpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Hot\n", encoding="utf-8")
        tpath.write_text("<!-- sb-timeline-1 derived -->\n# Timeline 2026\n", encoding="utf-8")

        # 1. Mid-generation suppression drift aborts publish before modifying any file
        def drifting_llm(system: str, user: str) -> str:
            RP.suppress_entry("u-drift", "withdrawn during llm", repo_root=self.root)
            return json.dumps({
                "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 09:00",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- new item",
            })

        with self.assertRaises(VB.ViewsError) as ctx_drift:
            VB.build_views("2026-12-25", repo_root=self.root, llm=drifting_llm)
        self.assertIn("suppression", str(ctx_drift.exception))
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))

        # 2. Post-timeline write failure rolls back timeline AND daily/index/hot
        _add_entry(self.root, dt.datetime(2026, 12, 25, 9, 5), "user", "keep entry", "u-keep-tl")

        def ok_llm(system: str, user: str) -> str:
            return json.dumps({
                "daily": "# Daily digest 2026-12-25\n\ncutoff: 2026-12-25 09:05",
                "event_index": "# Event index\n\n| Event | Status |",
                "hot_memory": "# Hot memory\n- new item",
                "timeline_events": [{"level": "normal", "domain": "work", "summary": "Test", "coordinates": []}],
            })

        orig_upsert = VB.upsert_day_events

        def failing_after_timeline_write(*args, **kwargs):
            orig_upsert(*args, **kwargs)
            raise VB.ViewsError("post-timeline failure")

        with mock.patch.object(VB, "upsert_day_events", side_effect=failing_after_timeline_write):
            with self.assertRaises(VB.ViewsError):
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))
        self.assertEqual(tpath.read_text(encoding="utf-8"), "<!-- sb-timeline-1 derived -->\n# Timeline 2026\n")

        # 3. Rollback conflict & OSError raise explicit ViewsError without clobbering concurrent write
        def corrupt_hot_on_timeline(*args, **kwargs):
            hpath.write_text("# Concurrent hot edit during rollback\n", encoding="utf-8")
            raise VB.ViewsError("trigger rollback")

        with mock.patch.object(VB, "upsert_day_events", side_effect=corrupt_hot_on_timeline):
            with self.assertRaises(VB.ViewsError) as ctx_rb_conflict:
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("rollback conflict", str(ctx_rb_conflict.exception))
        self.assertEqual(hpath.read_text(encoding="utf-8"), "# Concurrent hot edit during rollback\n")

        # Restore valid derived hot-memory and verify OSError during rollback raises ViewsError
        hpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Hot\n", encoding="utf-8")
        orig_replace_atomic = VB._replace_existing_atomic
        in_rollback = {"flag": False}

        def trigger_io_rollback(*args, **kwargs):
            in_rollback["flag"] = True
            raise VB.ViewsError("trigger io rollback")

        def fail_replace_on_rollback(path: Path, payload: bytes) -> None:
            if in_rollback["flag"]:
                raise OSError("disk read-only")
            return orig_replace_atomic(path, payload)

        with mock.patch.object(VB, "upsert_day_events", side_effect=trigger_io_rollback), mock.patch.object(
            VB, "_replace_existing_atomic", side_effect=fail_replace_on_rollback
        ):
            with self.assertRaises(VB.ViewsError) as ctx_rb_io:
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("rollback failed", str(ctx_rb_io.exception))
        self.assertIn("disk read-only", str(ctx_rb_io.exception))

        # Restore baseline derived files after intentional rollback-failure test
        dpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Daily\n", encoding="utf-8")
        ipath.write_text("<!-- sb-views-1 derived: base -->\n# Base Index\n", encoding="utf-8")
        hpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Hot\n", encoding="utf-8")

        # 4. Pre-upsert timeline conflict rolls back daily/index/hot WITHOUT touching concurrent timeline
        orig_inspect_tl = VB._inspect_view_target
        tl_inspect_calls = {"count": 0}

        def race_timeline_before_upsert(path: Path, *, policy: RP.PlanePolicy):
            snap = orig_inspect_tl(path, policy=policy)
            if path == tpath:
                tl_inspect_calls["count"] += 1
                if tl_inspect_calls["count"] == 3:
                    tpath.write_text("<!-- sb-timeline-1 derived -->\n# Concurrent timeline write\n", encoding="utf-8")
                    return orig_inspect_tl(path, policy=policy)
            return snap

        with mock.patch.object(VB, "_inspect_view_target", side_effect=race_timeline_before_upsert):
            with self.assertRaises(VB.ViewsError) as ctx_pre_tl:
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("timeline target changed concurrently", str(ctx_pre_tl.exception))
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))
        self.assertEqual(tpath.read_text(encoding="utf-8"), "<!-- sb-timeline-1 derived -->\n# Concurrent timeline write\n")

        # 5. Post-write _stat_tuple failure inside _commit_view_target still rolls back the written file
        orig_stat_tuple = VB._stat_tuple
        stat_calls = {"count": 0}

        def fail_first_post_write_stat(path: Path):
            if path == dpath:
                stat_calls["count"] += 1
                if stat_calls["count"] == 1:
                    raise OSError("transient lstat failure after commit")
            return orig_stat_tuple(path)

        with mock.patch.object(VB, "_stat_tuple", side_effect=fail_first_post_write_stat):
            with self.assertRaises(OSError):
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))

        # 6. Unverifiable rollback refusal when _stat_tuple fails during rollback (does not overwrite)
        committed_snap = VB._inspect_view_target(hpath, policy=RP.resolve_planes(self.root))
        hpath.write_text("# Indeterminate external state\n", encoding="utf-8")
        post_stat_h = orig_stat_tuple(hpath)
        with mock.patch.object(VB, "_stat_tuple", side_effect=PermissionError("unreadable stat")):
            with self.assertRaises(VB.ViewsError) as ctx_unverifiable:
                VB._rollback_view_targets([(hpath, committed_snap, post_stat_h)])
        self.assertIn("unverifiable", str(ctx_unverifiable.exception))
        self.assertEqual(hpath.read_text(encoding="utf-8"), "# Indeterminate external state\n")
        hpath.write_text("<!-- sb-views-1 derived: base -->\n# Base Hot\n", encoding="utf-8")

        # 7. _create_new_exclusive hardlink fallback (EXDEV) unlinks partial file on fsync error
        exdev_target = vdir / "daily" / "2026-12-27.md"
        orig_fsync = os.fsync
        fsync_calls = {"count": 0}

        def fail_fallback_fsync(fd: int) -> None:
            fsync_calls["count"] += 1
            if fsync_calls["count"] == 2:
                raise OSError(errno.EIO, "fsync boom")
            return orig_fsync(fd)

        with mock.patch("os.link", side_effect=OSError(errno.EXDEV, "cross-device")), mock.patch(
            "os.fsync", side_effect=fail_fallback_fsync
        ):
            with self.assertRaises(OSError):
                VB._create_new_exclusive(exdev_target, b"partial-content")
        self.assertFalse(exdev_target.exists())

        # 8. Malformed/mismatched tl_result triggers full rollback (including written timeline)
        tpath.write_text("<!-- sb-timeline-1 derived -->\n# Timeline 2026\n", encoding="utf-8")
        for bad_tl_result in (
            {"path": str(tpath), "file_updated": True},  # missing 'written'
            {"path": str(tpath), "written": True, "file_updated": True},  # bool 'written'
            {"path": str(vdir / "timeline" / "2099.md"), "written": 1, "file_updated": True},  # mismatched path
            "not-a-dict",
        ):
            def bad_tl_upsert(*args, _ret=bad_tl_result, **kwargs):
                orig_upsert(*args, **kwargs)
                return _ret

            with mock.patch.object(VB, "upsert_day_events", side_effect=bad_tl_upsert):
                with self.assertRaises(VB.ViewsError):
                    VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
            self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
            self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
            self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))
            self.assertEqual(tpath.read_text(encoding="utf-8"), "<!-- sb-timeline-1 derived -->\n# Timeline 2026\n")

        # 9. Concurrent timeline edit when upsert fails BEFORE writing must NOT be overwritten
        def fail_before_tl_write(*args, **kwargs):
            tpath.write_text("<!-- sb-timeline-1 derived -->\n# Unrelated concurrent TL\n", encoding="utf-8")
            raise VB.ViewsError("pre-write metric error")

        with mock.patch.object(VB, "upsert_day_events", side_effect=fail_before_tl_write):
            with self.assertRaises(VB.ViewsError):
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))
        self.assertEqual(tpath.read_text(encoding="utf-8"), "<!-- sb-timeline-1 derived -->\n# Unrelated concurrent TL\n")
        tpath.write_text("<!-- sb-timeline-1 derived -->\n# Timeline 2026\n", encoding="utf-8")

        # 10. Missing post-write target (_stat_tuple returns None on ipath) triggers rollback
        ipath_stat_calls = {"count": 0}

        def vanish_once_after_ipath_commit(path: Path):
            if path == ipath:
                ipath_stat_calls["count"] += 1
                if ipath_stat_calls["count"] == 1:
                    return None
            return orig_stat_tuple(path)

        with mock.patch.object(VB, "_stat_tuple", side_effect=vanish_once_after_ipath_commit):
            with self.assertRaises(VB.ViewsError) as ctx_post_none:
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("disappeared immediately after commit", str(ctx_post_none.exception))
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))

        # Persistent missing post-write target rolls back dpath and reports ipath disappearance conflict
        with mock.patch.object(
            VB,
            "_stat_tuple",
            side_effect=lambda p: None if p == ipath else orig_stat_tuple(p),
        ):
            with self.assertRaises(VB.ViewsError) as ctx_post_perm_none:
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("disappeared immediately after commit", str(ctx_post_perm_none.exception))
        self.assertIn("disappeared concurrently", str(ctx_post_perm_none.exception))
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        ipath.write_text("<!-- sb-views-1 derived: base -->\n# Base Index\n", encoding="utf-8")

        # 11. Indeterminate _STAT_UNKNOWN ownership conflict refuses blind deletion/overwrite
        unverified_new = vdir / "daily" / "2026-12-28.md"
        unverified_new.write_text("# Concurrent file\n", encoding="utf-8")
        with self.assertRaises(VB.ViewsError) as ctx_no_id:
            VB._rollback_view_targets([(unverified_new, None, VB._STAT_UNKNOWN, None)])
        self.assertIn("staged identity missing", str(ctx_no_id.exception))
        self.assertTrue(unverified_new.is_file())

        with self.assertRaises(VB.ViewsError) as ctx_bad_id:
            VB._rollback_view_targets([(unverified_new, None, VB._STAT_UNKNOWN, (0, -1))])
        self.assertIn("ownership mismatch", str(ctx_bad_id.exception))
        self.assertTrue(unverified_new.is_file())
        self.assertEqual(unverified_new.read_text(encoding="utf-8"), "# Concurrent file\n")

        # 12. Fault during timeline._atomic_write after replacing tpath still rolls back tpath + 3 views
        from lever_secondbrain.views import timeline as VT

        orig_vt_atomic_write = VT._atomic_write

        def replace_then_raise(target_p: Path, content_str: str) -> None:
            orig_vt_atomic_write(target_p, content_str)
            raise RuntimeError("interrupted inside timeline _atomic_write after replace")

        with mock.patch.object(VT, "_atomic_write", side_effect=replace_then_raise):
            with self.assertRaises(RuntimeError):
                VB.build_views("2026-12-25", repo_root=self.root, llm=ok_llm)
        self.assertIn("# Base Daily", dpath.read_text(encoding="utf-8"))
        self.assertIn("# Base Index", ipath.read_text(encoding="utf-8"))
        self.assertIn("# Base Hot", hpath.read_text(encoding="utf-8"))
        self.assertEqual(tpath.read_text(encoding="utf-8"), "<!-- sb-timeline-1 derived -->\n# Timeline 2026\n")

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

        # Suppressed CLI promote must exit 1 (never 0 on ok=False)
        supp_cli_note = self.root / "vault" / "02-spaces" / "knowledge" / "cli-supp.md"
        supp_cli_note.write_text("# CLI Suppressed\n\nDo not return 0.\n", encoding="utf-8")
        dry_cli = RC.promote_to_immutable(self.root, supp_cli_note, dry_run=True)
        RP.suppress_entry(dry_cli["entry_id"], "cli suppress test", repo_root=self.root)
        rc_fail, out_fail, _ = _run_views_cli([
            "promote",
            str(supp_cli_note),
            "--root",
            str(self.root),
            "--post-action",
            "archive",
            "--json",
        ])
        self.assertEqual(rc_fail, 1)
        self.assertFalse(json.loads(out_fail)["ok"])
        self.assertTrue(supp_cli_note.is_file())

    def test_promote_utf8_no_clobber_double_link_suppressed_and_concurrency(self) -> None:
        kdir = self.root / "vault" / "02-spaces" / "knowledge"

        # 1. Invalid UTF-8 rejected strictly without alteration
        bad_utf8 = kdir / "bad-utf8.md"
        bad_bytes = b"\xff\xfe# broken\n"
        bad_utf8.write_bytes(bad_bytes)
        with self.assertRaises(RC.CuratedError):
            RC.promote_to_immutable(self.root, bad_utf8)
        self.assertEqual(bad_utf8.read_bytes(), bad_bytes)

        # 2. Byte-identical double-link idempotency (plain + YAML frontmatter) + fenced literal preservation
        f_plain = kdir / "double-link-plain.md"
        f_plain.write_text(
            "# Plain Note\n\n"
            "```markdown\n"
            "<!-- sb-promoted: literal/example.md#keep-me -->\n"
            "```\n\n"
            "Stable body.\n",
            encoding="utf-8",
        )
        r1 = RC.promote_to_immutable(self.root, f_plain, post_action="link")
        bytes_after_1 = f_plain.read_bytes()
        r2 = RC.promote_to_immutable(self.root, f_plain, post_action="link")
        bytes_after_2 = f_plain.read_bytes()
        self.assertEqual(r1["status"], "promoted")
        self.assertEqual(r2["status"], "already_promoted")
        self.assertEqual(r1["entry_id"], r2["entry_id"])
        self.assertEqual(r1["coordinate"], r2["coordinate"])
        self.assertEqual(bytes_after_1, bytes_after_2)
        self.assertIn("<!-- sb-promoted: literal/example.md#keep-me -->", bytes_after_2.decode("utf-8"))
        self.assertEqual(bytes_after_2.decode("utf-8").count("<!-- sb-promoted:"), 2)

        f_fm = kdir / "double-link-fm.md"
        f_fm.write_text(
            "---\ntitle: FM\n---\n\n"
            "```markdown\n"
            "<!-- sb-promoted: literal/fm.md#keep-me -->\n"
            "```\n\n"
            "Body with frontmatter.\n",
            encoding="utf-8",
        )
        rf1 = RC.promote_to_immutable(self.root, f_fm, post_action="link")
        fm_bytes_1 = f_fm.read_bytes()
        rf2 = RC.promote_to_immutable(self.root, f_fm, post_action="link")
        fm_bytes_2 = f_fm.read_bytes()
        self.assertEqual(rf1["status"], "promoted")
        self.assertEqual(rf2["status"], "already_promoted")
        self.assertEqual(rf1["entry_id"], rf2["entry_id"])
        self.assertEqual(fm_bytes_1, fm_bytes_2)
        self.assertIn("<!-- sb-promoted: literal/fm.md#keep-me -->", fm_bytes_2.decode("utf-8"))
        self.assertEqual(fm_bytes_2.decode("utf-8").count("<!-- sb-promoted:"), 2)

        # Trailing double-newline (A\n\n) and CRLF endings remain 100% byte-identical across double link
        f_dbl_nl = kdir / "double-nl.md"
        f_dbl_nl.write_bytes(b"Alpha line\n\n")
        rd1 = RC.promote_to_immutable(self.root, f_dbl_nl, post_action="link")
        dbl_nl_bytes_1 = f_dbl_nl.read_bytes()
        rd2 = RC.promote_to_immutable(self.root, f_dbl_nl, post_action="link")
        dbl_nl_bytes_2 = f_dbl_nl.read_bytes()
        self.assertEqual(rd1["status"], "promoted")
        self.assertEqual(rd2["status"], "already_promoted")
        self.assertEqual(dbl_nl_bytes_1, dbl_nl_bytes_2)
        self.assertTrue(dbl_nl_bytes_2.endswith(b"Alpha line\n\n"))

        f_crlf = kdir / "crlf-note.md"
        f_crlf.write_bytes(b"---\r\ntitle: CRLF\r\n---\r\n\r\nCRLF body line\r\n\r\n")
        rc1 = RC.promote_to_immutable(self.root, f_crlf, post_action="link")
        crlf_bytes_1 = f_crlf.read_bytes()
        rc2 = RC.promote_to_immutable(self.root, f_crlf, post_action="link")
        crlf_bytes_2 = f_crlf.read_bytes()
        self.assertEqual(rc1["status"], "promoted")
        self.assertEqual(rc2["status"], "already_promoted")
        self.assertEqual(crlf_bytes_1, crlf_bytes_2)
        self.assertNotIn(b"\n\n", crlf_bytes_2.replace(b"\r\n", b""))
        self.assertTrue(crlf_bytes_2.endswith(b"CRLF body line\r\n\r\n"))

        # 3. Archive preserves exact bytes (no trailing newline added) & never clobbers existing archive
        arch_dir = kdir / "_archived"
        arch_dir.mkdir(parents=True, exist_ok=True)
        existing_arch = arch_dir / "no-clobber.md"
        existing_arch.write_bytes(b"ORIGINAL_ARCHIVED_BYTES_DO_NOT_OVERWRITE")

        f_nocl = kdir / "no-clobber.md"
        raw_no_nl = b"# No Clobber\nExact raw bytes without trailing newline"
        f_nocl.write_bytes(raw_no_nl)
        ra = RC.promote_to_immutable(self.root, f_nocl, post_action="archive")
        self.assertEqual(ra["status"], "promoted")
        self.assertFalse(f_nocl.exists())
        self.assertEqual(existing_arch.read_bytes(), b"ORIGINAL_ARCHIVED_BYTES_DO_NOT_OVERWRITE")
        self.assertNotEqual(Path(ra["archived_path"]), existing_arch)
        self.assertEqual(Path(ra["archived_path"]).read_bytes(), raw_no_nl)

        # Live-note archive also never clobbers existing _archived/<filename>
        LN.sync_live_notes(
            self.root,
            [{"id": "ln-nocl-1", "title": "Live NoClobber", "folder": "Inbox", "content": "First version"}],
        )
        ln_dir = self.root / "vault" / "02-spaces" / "state" / "live-notes"
        ln_file = next(ln_dir.glob("*.md"))
        ln_arch_dir = ln_dir / "_archived"
        ln_arch_dir.mkdir(parents=True, exist_ok=True)
        existing_ln_arch = ln_arch_dir / ln_file.name
        existing_ln_arch.write_bytes(b"PRIOR_LIVE_ARCHIVE")
        r_ln_arch = RC.promote_to_immutable(self.root, ln_file, post_action="archive")
        self.assertEqual(r_ln_arch["status"], "frozen")
        self.assertEqual(existing_ln_arch.read_bytes(), b"PRIOR_LIVE_ARCHIVE")
        self.assertNotEqual(Path(r_ln_arch["archived_path"]), existing_ln_arch)
        self.assertTrue(Path(r_ln_arch["archived_path"]).is_file())

        # Disappearing live-note before archive lock returns ok=False conflict (not ok=True)
        LN.sync_live_notes(
            self.root,
            [{"id": "ln-vanish-1", "title": "Vanish", "folder": "Inbox", "content": "Vanishing draft"}],
        )
        ln_vanish = next(ln_dir.glob("*.md"))
        orig_freeze = LN.freeze_live_note

        def vanish_after_freeze(*args, **kwargs):
            res = orig_freeze(*args, **kwargs)
            ln_vanish.unlink()
            return res

        with mock.patch.object(LN, "freeze_live_note", side_effect=vanish_after_freeze):
            r_vanish = RC.promote_to_immutable(self.root, ln_vanish, post_action="archive")
        self.assertFalse(r_vanish["ok"])
        self.assertEqual(r_vanish["status"], "conflict")
        self.assertIsNone(r_vanish["archived_path"])

        # 4. Suppressed deterministic entry_id does NOT archive/link and reports suppressed
        f_supp = kdir / "suppressed-promote.md"
        f_supp.write_text("# Suppressed Promote\n\nShould not archive when suppressed.\n", encoding="utf-8")
        dry_supp = RC.promote_to_immutable(self.root, f_supp, dry_run=True)
        RP.suppress_entry(dry_supp["entry_id"], "blocked by user", repo_root=self.root)
        r_supp = RC.promote_to_immutable(self.root, f_supp, post_action="archive")
        self.assertFalse(r_supp["ok"])
        self.assertEqual(r_supp["status"], "suppressed")
        self.assertIsNone(r_supp["archived_path"])
        self.assertTrue(f_supp.is_file())

        # 5. Concurrent modifications during archive & link abort and preserve source
        f_conc = kdir / "concurrent-edit.md"
        f_conc.write_text("# Concurrent\n\nOriginal content.\n", encoding="utf-8")
        orig_append = CW.append_entry

        def mutating_append(entry: CaptureEntry, repo_root: Path | None = None):
            res = orig_append(entry, repo_root=repo_root)
            f_conc.write_text("# Concurrent\n\nUser saved newer content mid-flight!\n", encoding="utf-8")
            return res

        with mock.patch.object(CW, "append_entry", side_effect=mutating_append):
            with self.assertRaises(RC.CuratedError) as ctx_conc:
                RC.promote_to_immutable(self.root, f_conc, post_action="archive")
        self.assertIn("conflict", str(ctx_conc.exception))
        self.assertTrue(f_conc.is_file())
        self.assertIn("User saved newer content mid-flight!", f_conc.read_text(encoding="utf-8"))

        # Concurrent edit right after archive fsync / before unlink aborts and cleans up archive copy
        f_conc_arch = kdir / "concurrent-before-unlink.md"
        f_conc_arch.write_text("# Concurrent Before Unlink\n\nInitial.\n", encoding="utf-8")
        orig_excl = RC._write_exclusive_no_clobber

        def race_after_archive_write(*args, **kwargs):
            target = orig_excl(*args, **kwargs)
            f_conc_arch.write_text("# Concurrent Before Unlink\n\nEdited before unlink!\n", encoding="utf-8")
            return target

        with mock.patch.object(RC, "_write_exclusive_no_clobber", side_effect=race_after_archive_write):
            with self.assertRaises(RC.CuratedError) as ctx_arch_race:
                RC.promote_to_immutable(self.root, f_conc_arch, post_action="archive")
        self.assertIn("conflict", str(ctx_arch_race.exception))
        self.assertIn("Edited before unlink!", f_conc_arch.read_text(encoding="utf-8"))
        self.assertFalse(list((kdir / "_archived").glob("concurrent-before-unlink*")))

        # Concurrent edit right before os.replace in _annotate_promoted_link aborts without clobbering
        f_conc_link = kdir / "concurrent-link.md"
        f_conc_link.write_text("# Concurrent Link\n\nInitial.\n", encoding="utf-8")
        orig_awrite = RC._atomic_write_text

        def race_before_link_replace(path: Path, text: str, **kwargs):
            if path == f_conc_link:
                f_conc_link.write_text("# Concurrent Link\n\nEdited before link replace!\n", encoding="utf-8")
            return orig_awrite(path, text, **kwargs)

        with mock.patch.object(RC, "_atomic_write_text", side_effect=race_before_link_replace):
            with self.assertRaises(RC.CuratedError) as ctx_link_race:
                RC.promote_to_immutable(self.root, f_conc_link, post_action="link")
        self.assertIn("conflict", str(ctx_link_race.exception))
        self.assertIn("Edited before link replace!", f_conc_link.read_text(encoding="utf-8"))
        self.assertNotIn("<!-- sb-promoted:", f_conc_link.read_text(encoding="utf-8"))

        # 6. Per-target plane check blocks .gitignore if specifically bound as immutable
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\nimmutable = ["vault/02-spaces/.gitignore"]\n',
            encoding="utf-8",
        )
        with self.assertRaises(RP.PlaneViolationError):
            RC.init_curated_git(self.root)

    def test_init_curated_git_dynamic_custom_plane_exclusions(self) -> None:
        sdir = self.root / "vault" / "02-spaces"
        custom_imm = sdir / "sealed-records"
        custom_eph = sdir / "derived-scratch"
        custom_imm.mkdir(parents=True)
        custom_eph.mkdir(parents=True)
        (self.root / ".runtime" / "hardening.toml").write_text(
            '[planes]\n'
            'immutable = ["vault/02-spaces/sealed-records"]\n'
            'ephemeral = ["vault/02-spaces/derived-scratch"]\n',
            encoding="utf-8",
        )
        rep = RC.init_curated_git(self.root)
        self.assertTrue(rep["ok"])
        gi_text = (sdir / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("sealed-records/", gi_text)
        self.assertIn("derived-scratch/", gi_text)

        for ignored_rel in (
            "sealed-records/frozen.md",
            "derived-scratch/cache.md",
        ):
            proc = subprocess.run(
                ["git", "-C", str(sdir), "check-ignore", "-q", ignored_rel],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"expected git to ignore custom plane path {ignored_rel}")

        # Earlier user negation (!keep.pdf) must NOT override managed exclusions at the end of .gitignore
        gi_path = sdir / ".gitignore"
        existing_gi = gi_path.read_text(encoding="utf-8")
        gi_path.write_text("!keep.pdf\n\n" + existing_gi, encoding="utf-8")
        RC.init_curated_git(self.root)
        updated_gi = gi_path.read_text(encoding="utf-8")
        self.assertEqual(updated_gi.count(RC._GITIGNORE_BEGIN), 1)
        self.assertEqual(updated_gi.count(RC._GITIGNORE_END), 1)
        self.assertLess(updated_gi.index("!keep.pdf"), updated_gi.index(RC._GITIGNORE_BEGIN))
        proc_pdf = subprocess.run(
            ["git", "-C", str(sdir), "check-ignore", "-q", "assets/keep.pdf"],
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc_pdf.returncode, 0, "managed block at end must override earlier !keep.pdf negation")

    def test_promote_crlf_note_double_link_and_content_verification(self) -> None:
        kdir = self.root / "vault" / "02-spaces" / "knowledge"
        crlf_note = kdir / "win-crlf.md"
        crlf_note.write_bytes(b"# CRLF Title\r\n\r\nLine one\r\nLine two\r\n")

        captured_contents: list[str] = []
        orig_append = CW.append_entry

        def spy_append(entry: CaptureEntry, repo_root: Path | None = None):
            captured_contents.append(entry.content)
            return orig_append(entry, repo_root=repo_root)

        with mock.patch.object(CW, "append_entry", side_effect=spy_append):
            rep1 = RC.promote_to_immutable(self.root, crlf_note, post_action="link")
            bytes_after_1 = crlf_note.read_bytes()
            rep2 = RC.promote_to_immutable(self.root, crlf_note, post_action="link")
            bytes_after_2 = crlf_note.read_bytes()

        self.assertTrue(rep1["ok"])
        self.assertEqual(rep1["status"], "promoted")
        self.assertTrue(rep1["validated"])
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["status"], "already_promoted")
        self.assertEqual(rep1["entry_id"], rep2["entry_id"])
        self.assertEqual(rep1["coordinate"], rep2["coordinate"])
        self.assertEqual(len(captured_contents), 2)
        self.assertNotIn("\r", captured_contents[0])
        self.assertEqual(captured_contents[0], captured_contents[1])
        self.assertEqual(bytes_after_1, bytes_after_2)
        self.assertIn(b"<!-- sb-promoted:", bytes_after_2)
        self.assertNotIn(b"\n", bytes_after_2.replace(b"\r\n", b""))
        self.assertTrue(bytes_after_2.endswith(b"Line one\r\nLine two\r\n"))


if __name__ == "__main__":
    unittest.main()
