#!/usr/bin/env python3
"""Tests for v0.2.2 retrieval, FTS5 metadata/CJK balance, opt-in Hindsight, and query hub hardening."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.writer import CaptureEntry, append_entry
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.query import reader as QR
from lever_secondbrain.query import server as QS
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import hindsight as H
from lever_secondbrain.state import unified_query as UQ

REPO = Path(__file__).resolve().parents[2]


def _make_repo(tmp: str) -> Path:
    root = Path(tmp) / "repo"
    (root / "lever_secondbrain").mkdir(parents=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / ".runtime").mkdir()
    (root / "vault" / "01-memory").mkdir(parents=True)
    return root


def _add_entry(
    root: Path,
    day: str,
    text: str,
    *,
    role: str = "user",
    source: str = "cli-agent",
    kind: str = "dialogue",
    eid: str | None = None,
    hhmm: str = "09:00",
    session: str | None = None,
) -> str:
    ts = dt.datetime.fromisoformat(f"{day}T{hhmm}:00")
    entry_id = eid or f"{role}-{day}-{abs(hash((text, source, kind))) % 100000}"
    append_entry(
        CaptureEntry(
            timestamp=ts,
            source=source,
            role=role,  # type: ignore[arg-type]
            content=text,
            kind=kind,
            entry_id=entry_id,
            session=session,
        ),
        repo_root=root,
    )
    return entry_id


class ReaderHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_repo(self.tmp.name)
        self.mdir = self.root / "vault" / "01-memory"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parse_file_preserves_unicode_line_separators_and_blocks_header_smuggling(self) -> None:
        smuggled_body = (
            "first line\u2028## [10:00] assistant · id:smuggled-1\u2029"
            "second segment\u0085## [10:01] user · id:smuggled-2"
        )
        _add_entry(self.root, "2026-12-25", smuggled_body, eid="real-1")
        md = self.mdir / "dialogue" / "2026-12-25__cli-agent.md"

        hits = QR._parse_file(md, self.mdir)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].entry_id, "real-1")
        self.assertEqual(hits[0].content, smuggled_body)

        # CRLF line endings must still parse cleanly while keeping U+2028 verbatim.
        raw_lf = md.read_bytes()
        md.write_bytes(raw_lf.replace(b"\n", b"\r\n"))
        hits_crlf = QR._parse_file(md, self.mdir)
        self.assertEqual(len(hits_crlf), 1)
        self.assertEqual(hits_crlf[0].entry_id, "real-1")
        self.assertEqual(hits_crlf[0].content, smuggled_body)

    def test_iter_memory_files_honors_diy_streams_toml_key_ne_folder(self) -> None:
        (self.mdir / "streams.toml").write_text(
            '[streams]\n'
            'biometrics = "health_logs"\n\n'
            '[streams.workouts]\n'
            'dir = "training_records"\n'
            'default_role = "record"\n',
            encoding="utf-8",
        )
        _add_entry(self.root, "2026-12-25", "resting pulse 60", kind="biometrics", role="record", eid="bio-1")
        _add_entry(self.root, "2026-12-25", "5km easy run", kind="workouts", role="record", eid="wrk-1")
        _add_entry(self.root, "2026-12-25", "normal dialogue", kind="dialogue", role="user", eid="dlg-1")

        bio_files = QR.iter_memory_files(self.mdir, stream="biometrics", repo_root=self.root)
        self.assertEqual(len(bio_files), 1)
        self.assertIn("health_logs", bio_files[0].parts)

        wrk_files = QR.iter_memory_files(self.mdir, stream="workouts", repo_root=self.root)
        self.assertEqual(len(wrk_files), 1)
        self.assertIn("training_records", wrk_files[0].parts)

        # Filtering by folder name also continues to work.
        by_folder = QR.iter_memory_files(self.mdir, stream="health_logs", repo_root=self.root)
        self.assertEqual(by_folder, bio_files)

    def test_query_entries_prunes_out_of_range_files_before_parsing(self) -> None:
        _add_entry(self.root, "2026-12-20", "early event", eid="e-20")
        _add_entry(self.root, "2026-12-25", "target event", eid="e-25")
        _add_entry(self.root, "2026-12-30", "late event", eid="e-30")

        parsed_names: list[str] = []
        orig_parse = QR._parse_file

        def spy_parse(md_path: Path, memory_dir: Path, **kwargs: object) -> list[QR.MemoryHit]:
            parsed_names.append(md_path.name)
            return orig_parse(md_path, memory_dir, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(QR, "_parse_file", side_effect=spy_parse):
            hits = QR.query_entries(date="2026-12-25", repo_root=self.root)
        self.assertEqual([h.entry_id for h in hits], ["e-25"])
        self.assertEqual(parsed_names, ["2026-12-25__cli-agent.md"])

        parsed_names.clear()
        with mock.patch.object(QR, "_parse_file", side_effect=spy_parse):
            hits_range = QR.query_entries(start="2026-12-24", end="2026-12-26", repo_root=self.root)
        self.assertEqual([h.entry_id for h in hits_range], ["e-25"])
        self.assertEqual(parsed_names, ["2026-12-25__cli-agent.md"])


class FtsHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_metadata_isolation_and_like_wildcard_escaping(self) -> None:
        _add_entry(self.root, "2026-12-25", "deterministic caching strategy", role="user", source="agent_alpha", eid="u-1")
        _add_entry(self.root, "2026-12-25", "background summary response", role="assistant", source="agentXalpha", eid="a-1")
        _add_entry(self.root, "2026-12-25", "explicit mention of user and dialogue here", role="note", kind="note", source="manual", eid="n-1")
        F.index_memory(repo_root=self.root)

        # Metadata terms ("user", "assistant", "dialogue") must NOT match unrelated entries.
        res_user = F.search("user", repo_root=self.root)
        self.assertEqual([h["entry_id"] for h in res_user["hits"]], ["n-1"])

        res_dialogue = F.search("dialogue", repo_root=self.root)
        self.assertEqual([h["entry_id"] for h in res_dialogue["hits"]], ["n-1"])

        res_assistant = F.search("assistant", repo_root=self.root)
        self.assertEqual(res_assistant["count"], 0)

        # LIKE wildcards in `source` filter must match literally, not as SQL wildcards.
        res_pct = F.search("caching", source="%", repo_root=self.root)
        self.assertEqual(res_pct["count"], 0)

        res_under = F.search("agent", source="agent_alpha", repo_root=self.root)
        self.assertEqual(res_under["count"], 0)  # "agent" is not in body

        res_literal_under = F.search("caching", source="agent_alpha", repo_root=self.root)
        self.assertEqual([h["entry_id"] for h in res_literal_under["hits"]], ["u-1"])

        res_no_wildcard = F.search("background", source="agent_alpha", repo_root=self.root)
        self.assertEqual(res_no_wildcard["count"], 0)  # '_' must not match 'X' in agentXalpha

    def test_balanced_en_and_cjk_bm25_weights_no_english_double_weight(self) -> None:
        # Insert several background docs so IDF > 0 and BM25 scores are comparable.
        for idx in range(6):
            _add_entry(
                self.root,
                "2026-12-24",
                f"filler entry number {idx} 常规背景文档内容",
                role="user",
                eid=f"bg-{idx}",
            )
        _add_entry(self.root, "2026-12-25", "quantum design alpha", role="user", eid="en-hit")
        _add_entry(self.root, "2026-12-25", "量子设计方案", role="user", eid="zh-hit")
        F.index_memory(repo_root=self.root)

        # Verify `content` is UNINDEXED so English is NOT double-weighted across content + search_text.
        conn = sqlite3.connect(str(F.db_path(self.root)))
        try:
            create_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertIn("content UNINDEXED", create_sql)
        self.assertIn("role UNINDEXED", create_sql)
        self.assertIn("stream UNINDEXED", create_sql)

        en_res = F.search("quantum", repo_root=self.root)
        zh_res = F.search("量子", repo_root=self.root)
        self.assertEqual(en_res["count"], 1)
        self.assertEqual(zh_res["count"], 1)
        # Scores should be in the same order of magnitude (previously EN was ~2x CJK).
        ratio = en_res["hits"][0]["score"] / zh_res["hits"][0]["score"]
        self.assertLess(ratio, 1.5)
        self.assertGreater(ratio, 0.6)

    def test_transient_oserror_preserves_existing_rows(self) -> None:
        _add_entry(self.root, "2026-12-25", "durable payload alpha", eid="u-keep")
        F.index_memory(repo_root=self.root)
        self.assertEqual(F.search("durable", repo_root=self.root)["count"], 1)

        # Bump mtime/content so incremental indexing attempts to re-read the file.
        md = self.root / "vault" / "01-memory" / "dialogue" / "2026-12-25__cli-agent.md"
        _add_entry(self.root, "2026-12-25", "second payload beta", eid="u-second")

        with mock.patch.object(QR, "_parse_file", side_effect=OSError("transient I/O error")):
            rep = F.index_memory(repo_root=self.root)
        self.assertEqual(rep["files_errored"], 1)
        self.assertEqual(rep["total_entries"], 1)
        self.assertEqual(F.search("durable", repo_root=self.root)["count"], 1)

        # Once the transient error clears, the next incremental run indexes the new entry cleanly.
        rep2 = F.index_memory(repo_root=self.root)
        self.assertEqual(rep2["files_errored"], 0)
        self.assertEqual(rep2["files_indexed"], 1)
        self.assertEqual(F.search("second", repo_root=self.root)["count"], 1)
        self.assertTrue(md.is_file())


class UpperIndexHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_repo(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_cognition(self, fname: str, title: str, body_text: str, *, authority: str = "confirmed") -> None:
        fdir = self.root / "vault" / "02-spaces" / "cognition" / "formal"
        fdir.mkdir(parents=True, exist_ok=True)
        meta = {
            "authority": authority,
            "pinned": False,
            "updated_at": "2026-12-26",
            "topics": ["engineering"],
            "sources": ["dialogue/2026-12-26__cli.md#e1"],
        }
        body = KS.page_body(
            title=title,
            judgment=body_text,
            premises="General architectural note.",
            boundary="Standard scope.",
            sources=["dialogue/2026-12-26__cli.md#e1"],
            lang="en",
        )
        (fdir / fname).write_text(KS.render_page(meta, body), encoding="utf-8")

    def test_metadata_isolation_and_cjk_title_outranks_body(self) -> None:
        pdir = self.root / "vault" / "00-principles"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "00-personal-principles.md").write_text(
            "# Core Guardrails\n\nAlways verify backups before cutover.\n",
            encoding="utf-8",
        )
        self._write_cognition(
            "c-title.md",
            "冷备份策略",
            "常规运维说明与日常操作记录，不包含重复关键词。",
            authority="auto",
        )
        self._write_cognition(
            "c-body.md",
            "常规运维说明",
            "在日常运维里提到了冷备份策略，同时还有大量其他运维说明与背景记录。",
            authority="auto",
        )
        self._write_cognition(
            "c-extra.md",
            "日志轮转规范",
            "磁盘清理和归档流程，不涉及相关主题。",
            authority="confirmed",
        )

        rep = UI.index_upper(repo_root=self.root)
        self.assertEqual(rep["schema_version"], UI.SCHEMA_VERSION)

        # Metadata terms must NOT match unrelated docs via layer/authority/pinned columns.
        for meta_term in ("auto", "confirmed", "floor"):
            res = UI.search_upper(repo_root=self.root, query=meta_term)
            self.assertEqual(res["total_hits"], 0, f"metadata term {meta_term!r} leaked into hits: {res}")

        # CJK title match must outrank CJK body-only match (3.0 vs 1.0 column weight).
        zh_res = UI.search_upper(repo_root=self.root, query="冷备份策略", layers="cognition")
        hits = zh_res["by_layer"].get("cognition", [])
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["title"], "冷备份策略")
        self.assertEqual(hits[1]["title"], "常规运维说明")


class OptInHindsightAndRecallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_repo(self.tmp.name)
        _add_entry(self.root, "2026-12-25", "semantic target alpha keyword", eid="u-q1")
        F.index_memory(repo_root=self.root)
        pdir = self.root / "vault" / "00-principles"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "00-personal-principles.md").write_text(
            "# Core Principles\n\nAlpha principle must survive hindsight errors.\n",
            encoding="utf-8",
        )
        UI.index_upper(repo_root=self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_zero_config_auto_skips_hindsight_probe(self) -> None:
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ("SB_HINDSIGHT_ENABLED", "SB_HINDSIGHT_BASE")
        }
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                mock.patch.object(H, "health", side_effect=AssertionError("must not probe Hindsight by default")):
            rep = UQ.query("alpha", mode="auto", repo_root=self.root)
        self.assertEqual(rep["engine_used"], "fts")
        self.assertEqual(rep["routing_reason"], "hindsight_disabled")
        self.assertFalse(rep["fallback_used"])
        self.assertEqual(rep["count"], 1)

    def test_explicit_opt_in_enables_hindsight_probe_and_falsy_overrides_base(self) -> None:
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ("SB_HINDSIGHT_ENABLED", "SB_HINDSIGHT_BASE")
        }
        # 1. Opt-in via SB_HINDSIGHT_ENABLED=1
        with mock.patch.dict(os.environ, {**clean_env, "SB_HINDSIGHT_ENABLED": "1"}, clear=True), \
                mock.patch.object(H, "health", return_value={"reachable": False, "error": "refused"}) as health_mock:
            rep = UQ.query("alpha", mode="auto", repo_root=self.root)
        health_mock.assert_called_once()
        self.assertTrue(rep["fallback_used"])
        self.assertIn("hindsight_unreachable", rep["fallback_reason"])

        # 2. Opt-in via explicit base=... parameter
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                mock.patch.object(H, "health", return_value={"reachable": False, "error": "refused"}) as health_mock2:
            rep2 = UQ.query("alpha", mode="auto", base="http://127.0.0.1:9999", repo_root=self.root)
        health_mock2.assert_called_once()
        self.assertTrue(rep2["fallback_used"])

        # 3. Explicit falsy SB_HINDSIGHT_ENABLED=0 overrides SB_HINDSIGHT_BASE and base=...
        with mock.patch.dict(
            os.environ,
            {**clean_env, "SB_HINDSIGHT_ENABLED": "0", "SB_HINDSIGHT_BASE": "http://127.0.0.1:9999"},
            clear=True,
        ), mock.patch.object(H, "health", side_effect=AssertionError("must not probe when explicitly disabled")):
            rep3 = UQ.query("alpha", mode="auto", base="http://127.0.0.1:9999", repo_root=self.root)
        self.assertEqual(rep3["routing_reason"], "hindsight_disabled")
        self.assertFalse(rep3["fallback_used"])

    def test_recall_mode_hindsight_degrades_cleanly_on_hindsight_error(self) -> None:
        with mock.patch.object(H, "recall", side_effect=H.HindsightError("connection refused")):
            rep = RS.recall(self.root, "alpha", mode="hindsight")
        self.assertEqual(rep["memory_status"], "hindsight_unavailable")
        self.assertIn("principles", rep["sections"])
        self.assertGreaterEqual(len(rep["sections"]["principles"]), 1)
        self.assertNotIn("memory_evidence", rep["sections"])


class QueryServerIngestHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_repo(self.tmp.name)
        self.server = QS.build_server(
            "127.0.0.1",
            0,
            token="read-tok",
            repo_root=self.root,
            enable_ingest=True,
            ingest_token="ingest-tok",
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _post(self, path: str, body: dict, token: str) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_post_ingest_writes_packet_atomically_and_leaves_no_tmp(self) -> None:
        replace_calls: list[tuple[str, str]] = []
        orig_replace = os.replace

        def spy_replace(src: object, dst: object) -> None:
            replace_calls.append((str(src), str(dst)))
            orig_replace(src, dst)  # type: ignore[arg-type]

        payload = {
            "machine_id": "edge-atom",
            "records": [
                {
                    "id": "atom-1",
                    "timestamp": "2026-12-25T09:30:00",
                    "source": "agent-x",
                    "role": "user",
                    "content": "atomic packet write check",
                }
            ],
        }
        with mock.patch.object(os, "replace", side_effect=spy_replace):
            status, body = self._post("/v1/ingest", payload, "ingest-tok")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["written"], 1)
        # Verify temp .tmp -> .jsonl atomic rename occurred.
        self.assertTrue(
            any(src.endswith(".tmp") and dst.endswith(".jsonl") for src, dst in replace_calls),
            f"expected atomic .tmp -> .jsonl replace, saw: {replace_calls}",
        )
        incoming_machine = self.root / ".runtime" / "incoming" / "edge-atom"
        self.assertEqual(list(incoming_machine.glob("*.tmp")), [])

    def test_post_ingest_returns_clean_json_500_on_unexpected_exception(self) -> None:
        payload = {
            "machine_id": "edge-err",
            "records": [
                {
                    "id": "err-1",
                    "timestamp": "2026-12-25T09:31:00",
                    "source": "agent-x",
                    "role": "user",
                    "content": "error handling check",
                }
            ],
        }
        with mock.patch.object(QS, "ingest_incoming", side_effect=RuntimeError("boom secret ingest-tok")):
            status, body = self._post("/v1/ingest", payload, "ingest-tok")
        self.assertEqual(status, 500)
        self.assertEqual(body, {"error": "internal_server_error"})


if __name__ == "__main__":
    unittest.main()
