#!/usr/bin/env python3
"""Tests for W1-T1: Daily Digest MCP (mode='daily'), bounded sb_trace(mode='date'),
schema updates, /v1/trace parity, and read-side logical suppression (#12).

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.capture.writer import append_entries, append_entry
from lever_secondbrain.mcp import server as MCP
from lever_secondbrain.query import reader as QR
from lever_secondbrain.query.server import build_server
from lever_secondbrain.recall import service as RS
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime import planes as PL
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import unified_query as UQ
from lever_secondbrain.views import builder as VB

REPO = Path(__file__).resolve().parents[2]
READ_TOKEN = "synthetic-w1t1-read-token"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _http_get_json(url: str, token: str | None = READ_TOKEN) -> tuple[int, dict]:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class RecallDailyAndGuardrailsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "repo").resolve()
        (self.root / "lever_secondbrain").mkdir(parents=True)
        (self.root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", self.root / "lever_secondbrain" / "paths.toml")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_entries(
        self,
        day: str,
        times: list[tuple[int, int, int, str, str, str]],
        *,
        root: Path | None = None,
    ) -> list[str]:
        target_root = root or self.root
        tz = dt.timezone(dt.timedelta(hours=8))
        y, m, d = (int(x) for x in day.split("-"))
        entries = [
            CaptureEntry(
                timestamp=dt.datetime(y, m, d, hh, mm, ss, tzinfo=tz),
                source="agy",
                role=role,  # type: ignore[arg-type]
                content=body,
                kind="dialogue",
                entry_id=eid,
                session=sess,
            )
            for hh, mm, ss, role, eid, body, sess in [
                (hh, mm, ss, role, eid, body, sess) for hh, mm, ss, role, eid, body, sess in (
                    (*t[:5], t[5], "sess-daily-1") if len(t) == 6 else t for t in times
                )
            ]
        ]
        res = append_entries(entries, repo_root=target_root)
        return [r.coordinate for r in res]

    def test_daily_missing_digest_live_fallback_and_today_default(self) -> None:
        today = dt.date.today().isoformat()
        tz = dt.datetime.now().astimezone().tzinfo
        now_base = dt.datetime.now().replace(hour=9, minute=0, second=0, microsecond=0, tzinfo=tz)
        entries = [
            CaptureEntry(
                timestamp=now_base + dt.timedelta(minutes=idx),
                source="agy",
                role="user" if idx % 2 == 0 else "assistant",
                content=f"Live fallback entry #{idx:02d}",
                kind="dialogue",
                entry_id=f"live-{idx:02d}",
                session=f"sess-live-{idx // 30}",
            )
            for idx in range(60)
        ]
        append_entries(entries, repo_root=self.root)

        # Default date = local today; digest missing -> live_fallback bounded to 50
        rep = RS.trace(self.root, "daily")
        self.assertEqual(rep["mode"], "daily")
        self.assertEqual(rep["date"], today)
        self.assertEqual(rep["status"], "live_fallback")
        self.assertEqual(rep["fallback"], "daily_digest_missing")
        self.assertIsNone(rep["digest"])
        self.assertIsNone(rep["cutoff"])
        self.assertEqual(rep["count"], RS.DEFAULT_DATE_TRACE_LIMIT)
        self.assertEqual(len(rep["entries"]), RS.DEFAULT_DATE_TRACE_LIMIT)
        self.assertEqual(rep["total_matched"], 60)
        self.assertEqual(rep["limit"], RS.DEFAULT_DATE_TRACE_LIMIT)
        self.assertTrue(rep["truncated"])
        self.assertEqual(rep["total_sessions"], 2)
        self.assertEqual(len(rep["session_summary"]), 2)
        self.assertIn("hint", rep)

        # Audit log records fallback='daily_digest_missing' or 'truncated'
        audit_rows = [
            json.loads(ln)
            for ln in AUDIT.audit_log_path(self.root).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        self.assertEqual(audit_rows[-1]["cmd"], "trace")
        self.assertEqual(audit_rows[-1]["mode"], "daily")

        # Un-truncated fallback when under limit
        rep_all = RS.trace(self.root, "daily", date=today, limit=100)
        self.assertFalse(rep_all["truncated"])
        self.assertEqual(rep_all["count"], 60)
        self.assertEqual(rep_all["fallback"], "daily_digest_missing")

        audit_rows2 = [
            json.loads(ln)
            for ln in AUDIT.audit_log_path(self.root).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        self.assertEqual(audit_rows2[-1]["fallback"], "daily_digest_missing")

    def test_daily_partial_with_delta_complete_and_empty_cutoff_en_and_zh(self) -> None:
        day = "2026-12-28"
        tz = dt.timezone(dt.timedelta(hours=8))
        append_entries(
            [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 10, 0, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Morning work before cutoff.",
                    kind="dialogue",
                    entry_id="d-pre-1",
                    session="sess-morn",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 18, 30, 45, tzinfo=tz),
                    source="agy",
                    role="assistant",
                    content="Same-minute entry at cutoff 18:30:45 should already be covered.",
                    kind="dialogue",
                    entry_id="d-at-cutoff",
                    session="sess-morn",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 18, 31, 5, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Post-cutoff turn 1 after 18:30.",
                    kind="dialogue",
                    entry_id="d-post-1",
                    session="sess-eve",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 21, 15, 0, tzinfo=tz),
                    source="agy",
                    role="assistant",
                    content="Post-cutoff turn 2.",
                    kind="dialogue",
                    entry_id="d-post-2",
                    session="sess-eve",
                ),
            ],
            repo_root=self.root,
        )

        # 1. EN daily/ digest with cutoff 18:30 + PII redaction
        synth_phone = "138" + "12345678"
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            (
                f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {day} "
                f"| cutoff: {day} 18:30 | generated: 2026-12-28T18:35+08:00 -->\n"
                f"# Daily digest {day}\n\nSummary phone {synth_phone}.\n"
            ),
        )
        rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rep["status"], "partial_with_delta")
        self.assertEqual(rep["cutoff"], f"{day} 18:30")
        self.assertEqual(rep["digest_path"], f"02-spaces/state/daily/{day}.md")
        self.assertNotIn(synth_phone, rep["digest"])
        self.assertIn("[redacted]", rep["digest"])
        self.assertEqual(rep["delta_count"], 2)
        self.assertEqual([e["entry_id"] for e in rep["delta_entries"]], ["d-post-1", "d-post-2"])
        self.assertEqual(len(rep["delta_session_summary"]), 1)
        self.assertEqual(rep["delta_session_summary"][0]["session"], "sess-eve")
        self.assertFalse(rep["truncated"])

        # include_delta=False omits delta_entries while keeping delta_count & delta_session_summary
        rep_no_delta = RS.trace(self.root, "daily", date=day, include_delta=False)
        self.assertEqual(rep_no_delta["status"], "partial_with_delta")
        self.assertEqual(rep_no_delta["delta_entries"], [])
        self.assertEqual(rep_no_delta["delta_count"], 2)
        self.assertEqual(len(rep_no_delta["delta_session_summary"]), 1)
        self.assertFalse(rep_no_delta["truncated"])

        # 2. Missing/empty cutoff in header -> delta_from_start_of_day
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            (
                f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {day} "
                f"| cutoff: {day}  | generated: 2026-12-28T18:35+08:00 -->\n"
                f"# Daily digest {day}\n\nEmpty cutoff test.\n"
            ),
        )
        rep_empty_cut = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rep_empty_cut["status"], "partial_with_delta")
        self.assertIsNone(rep_empty_cut["cutoff"])
        self.assertEqual(rep_empty_cut["delta_scope"], "delta_from_start_of_day")
        self.assertEqual(rep_empty_cut["delta_count"], 4)

        # 3. Complete digest (cutoff >= 23:55 and no post-cutoff entries)
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            (
                f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {day} "
                f"| cutoff: {day} 23:55 | generated: 2026-12-28T23:56+08:00 -->\n"
                f"# Daily digest {day}\n\nComplete day.\n"
            ),
        )
        rep_done = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rep_done["status"], "complete")
        self.assertEqual(rep_done["cutoff"], f"{day} 23:55")
        self.assertEqual(rep_done["delta_count"], 0)
        self.assertEqual(rep_done["delta_entries"], [])
        self.assertEqual(rep_done["delta_session_summary"], [])
        self.assertFalse(rep_done["truncated"])

        # Even if cutoff >= 23:55, a later entry at 23:57 switches back to partial_with_delta
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 23, 57, 0, tzinfo=tz),
                source="agy",
                role="user",
                content="Late night post-23:55 entry.",
                kind="dialogue",
                entry_id="d-late-1",
                session="sess-late",
            ),
            repo_root=self.root,
        )
        rep_late = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rep_late["status"], "partial_with_delta")
        self.assertEqual(rep_late["delta_count"], 1)
        self.assertEqual(rep_late["delta_entries"][0]["entry_id"], "d-late-1")

        # 4. Digest with ai-stop marker is treated as absent (live_fallback)
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            "---\nai-stop: true\n---\n# Secret Digest\n",
        )
        rep_stop = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rep_stop["status"], "live_fallback")
        self.assertEqual(rep_stop["fallback"], "daily_digest_missing")
        self.assertIsNone(rep_stop["digest"])

        # 5. Chinese layout (每日事记/)
        zh_root = (Path(self.tmp.name) / "zh_repo").resolve()
        (zh_root / "lever_secondbrain").mkdir(parents=True)
        (zh_root / ".runtime").mkdir(parents=True)
        shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", zh_root / "lever_secondbrain" / "paths.toml")
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", zh_root / ".runtime" / "paths.local.toml")
        append_entry(
            CaptureEntry(
                timestamp=dt.datetime(2026, 12, 28, 20, 0, 0, tzinfo=tz),
                source="agy",
                role="user",
                content="Chinese layout delta entry.",
                kind="dialogue",
                entry_id="zh-post-1",
                session="sess-zh",
            ),
            repo_root=zh_root,
        )
        zh_daily_dir = zh_root / "vault" / "02-\u4e0a\u5c42\u7a7a\u95f4" / "\u4e8b\u5b9e\u4e0e\u72b6\u6001" / "\u6bcf\u65e5\u4e8b\u8bb0"
        _write(
            zh_daily_dir / f"{day}.md",
            (
                f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {day} "
                f"| cutoff: {day} 19:00 | generated: 2026-12-28T19:05+08:00 -->\n"
                f"# \u6bcf\u65e5\u4e8b\u8bb0 {day}\n\n\u4e2d\u6587\u6bcf\u65e5\u6458\u8981\u3002\n"
            ),
        )
        rep_zh = RS.trace(zh_root, "daily", date=day)
        self.assertEqual(rep_zh["status"], "partial_with_delta")
        self.assertIn("\u6bcf\u65e5\u4e8b\u8bb0", rep_zh["digest_path"])
        self.assertEqual(rep_zh["delta_count"], 1)
        self.assertEqual(rep_zh["delta_entries"][0]["entry_id"], "zh-post-1")

    def test_date_mode_bounded_grouping_summary_and_validation(self) -> None:
        day = "2026-12-27"
        tz = dt.timezone(dt.timedelta(hours=8))
        base_dt = dt.datetime(2026, 12, 27, 8, 0, 0, tzinfo=tz)
        append_entries(
            [
                CaptureEntry(
                    timestamp=base_dt + dt.timedelta(minutes=idx),
                    source="agy",
                    role="user" if idx % 2 == 0 else "assistant",
                    content=f"Date bounded entry #{idx:03d}",
                    kind="dialogue",
                    entry_id=f"dt-{idx:03d}",
                    session=f"sess-date-{idx // 100}",
                )
                for idx in range(505)
            ],
            repo_root=self.root,
        )

        # Invalid ISO dates rejected
        for bad_date in ("2026-02-30", "2026/12/27", "not-a-date"):
            with self.assertRaises(Exception):
                RS.trace(self.root, "date", date=bad_date)

        # Default limit=50, truncated=True, session_summary + hint present
        rep = RS.trace(self.root, "date", date=day)
        self.assertEqual(rep["mode"], "date")
        self.assertFalse(rep["grouped"])
        self.assertEqual(rep["count"], 50)
        self.assertEqual(len(rep["entries"]), 50)
        self.assertEqual(rep["total_matched"], 505)
        self.assertEqual(rep["limit"], RS.DEFAULT_DATE_TRACE_LIMIT)
        self.assertTrue(rep["truncated"])
        self.assertEqual(rep["total_sessions"], 6)
        self.assertEqual(len(rep["session_summary"]), 6)
        self.assertIn("hint", rep)

        # group_by_session=True matches mode='range' shape
        rep_grp = RS.trace(self.root, "date", date=day, group_by_session=True, limit=20)
        self.assertTrue(rep_grp["grouped"])
        self.assertEqual(rep_grp["count"], 20)
        self.assertEqual(rep_grp["limit"], 20)
        self.assertTrue(rep_grp["truncated"])
        self.assertEqual(sum(len(s["entries"]) for s in rep_grp["sessions"]), 20)
        self.assertEqual(rep_grp["total_sessions"], 6)
        self.assertEqual(len(rep_grp["session_summary"]), 6)

        # Limit clamped to MAX_DATE_TRACE_LIMIT (500)
        rep_max = RS.trace(self.root, "date", date=day, limit=9999)
        self.assertEqual(rep_max["limit"], 500)
        self.assertEqual(rep_max["count"], 500)
        self.assertEqual(len(rep_max["entries"]), 500)
        self.assertEqual(rep_max["total_matched"], 505)
        self.assertTrue(rep_max["truncated"])
        self.assertIn("session_summary", rep_max)
        self.assertIn("hint", rep_max)

    def test_mcp_schema_http_trace_and_cli_parity(self) -> None:
        day = "2026-12-28"
        tz = dt.timezone(dt.timedelta(hours=8))
        append_entries(
            [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 12, 0, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Before cutoff entry.",
                    kind="dialogue",
                    entry_id="p-1",
                    session="sess-p",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 28, 15, 0, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="After cutoff delta entry.",
                    kind="dialogue",
                    entry_id="p-2",
                    session="sess-p",
                ),
            ],
            repo_root=self.root,
        )
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            (
                f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {day} "
                f"| cutoff: {day} 13:00 | generated: 2026-12-28T13:05+08:00 -->\n"
                f"# Daily digest {day}\n\nMid-day digest.\n"
            ),
        )

        # 1. MCP TOOL_DEFINITIONS['sb_trace'] schema checks
        srv_local = MCP.SecondBrainMCPServer(repo_root=self.root, caller="unit", err_stream=io.StringIO())
        listed = srv_local.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert listed is not None
        sb_trace = next(t for t in listed["result"]["tools"] if t["name"] == "sb_trace")
        props = sb_trace["inputSchema"]["properties"]
        self.assertIn("daily", props["mode"]["enum"])
        self.assertIn("include_delta", props)
        self.assertEqual(props["include_delta"]["type"], "boolean")
        self.assertEqual(props["include_delta"]["default"], True)
        self.assertIn("session_summary", props["group_by_session"]["description"])
        self.assertIn("mode='date'", props["limit"]["description"])
        self.assertIn("mode='daily'", props["limit"]["description"])

        # Invalid date returns JSON-RPC -32602
        bad_date_mcp = srv_local.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "sb_trace", "arguments": {"mode": "daily", "date": "2026-02-30"}},
            }
        )
        assert bad_date_mcp is not None
        self.assertEqual(bad_date_mcp["error"]["code"], -32602)

        # 2. HTTP /v1/trace + Remote MCP proxy parity
        http_srv = build_server("127.0.0.1", 0, READ_TOKEN, self.root, enable_ingest=False)
        threading.Thread(target=http_srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{http_srv.server_address[1]}"
        try:
            code, http_daily = _http_get_json(url + f"/v1/trace?mode=daily&date={day}")
            self.assertEqual(code, 200)
            self.assertEqual(http_daily["status"], "partial_with_delta")
            self.assertEqual(http_daily["delta_count"], 1)
            self.assertEqual(http_daily["delta_entries"][0]["entry_id"], "p-2")

            code, http_no_delta = _http_get_json(url + f"/v1/trace?mode=daily&date={day}&include_delta=0")
            self.assertEqual(code, 200)
            self.assertEqual(http_no_delta["delta_entries"], [])
            self.assertEqual(http_no_delta["delta_count"], 1)

            code_bad, _ = _http_get_json(url + "/v1/trace?mode=daily&date=2026-02-30")
            self.assertEqual(code_bad, 400)

            srv_remote = MCP.SecondBrainMCPServer(
                repo_root=self.root,
                remote=True,
                hub_url=url,
                read_token=READ_TOKEN,
                caller="remote-unit",
                err_stream=io.StringIO(),
            )
            r_mcp = srv_remote.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_trace",
                        "arguments": {"mode": "daily", "date": day, "include_delta": False},
                    },
                }
            )
            assert r_mcp is not None
            remote_payload = json.loads(r_mcp["result"]["content"][0]["text"])
            self.assertEqual(remote_payload["status"], "partial_with_delta")
            self.assertEqual(remote_payload["delta_entries"], [])
            self.assertEqual(remote_payload["delta_count"], 1)
        finally:
            http_srv.shutdown()
            http_srv.server_close()

        # 3. recall/cli.py --mode daily --no-delta parity
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "lever_secondbrain.recall.cli",
                "--root",
                str(self.root),
                "trace",
                "--mode",
                "daily",
                "--date",
                day,
                "--no-delta",
            ],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_payload = json.loads(proc.stdout)
        self.assertEqual(cli_payload["status"], "partial_with_delta")
        self.assertEqual(cli_payload["delta_entries"], [])
        self.assertEqual(cli_payload["delta_count"], 1)

    def test_logical_suppression_across_reader_fts_and_recall(self) -> None:
        day = "2026-12-27"
        tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
        res = append_entries(
            [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 27, 10, 0, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Keep_token visible before turn.",
                    kind="dialogue",
                    entry_id="vis-1",
                    session="sess-sup",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 27, 10, 1, 0, tzinfo=tz),
                    source="agy",
                    role="assistant",
                    content="Suppressed_by_id secret_needle_alpha should never surface.",
                    kind="dialogue",
                    entry_id="sup-by-id",
                    session="sess-sup",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 27, 10, 2, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Keep_token visible middle anchor turn.",
                    kind="dialogue",
                    entry_id="vis-anchor",
                    session="sess-sup",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 27, 10, 3, 0, tzinfo=tz),
                    source="agy",
                    role="assistant",
                    content="Suppressed_by_coord secret_needle_beta should never surface.",
                    kind="dialogue",
                    entry_id="sup-by-coord",
                    session="sess-sup",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 27, 10, 4, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Keep_token visible after turn.",
                    kind="dialogue",
                    entry_id="vis-2",
                    session="sess-sup",
                ),
            ],
            repo_root=self.root,
        )
        coord_sup_by_coord = res[3].coordinate
        coord_vis_anchor = res[2].coordinate

        # Build FTS index BEFORE suppressing sup-by-coord to verify read-time filtering in FTS search + context!
        F.index_memory(repo_root=self.root)

        # Suppress one by entry_id and one by full coordinate
        PL.suppress_entry("sup-by-id", "withdrawn by id", repo_root=self.root)
        PL.suppress_entry(coord_sup_by_coord, "withdrawn by coordinate", repo_root=self.root)

        # 1. query/reader.py direct _parse_file (without suppressed=) stays unchanged for internal validators/callers
        mdir = self.root / "vault" / "01-memory"
        raw_parsed = QR._parse_file(mdir / "dialogue" / f"{day}__agy.md", mdir)
        self.assertEqual(len(raw_parsed), 5)

        # 2. All query/reader.py public read paths filter suppressed entries
        self.assertEqual(
            [h.entry_id for h in QR.iter_all_entries(repo_root=self.root)],
            ["vis-1", "vis-anchor", "vis-2"],
        )
        self.assertEqual(
            [h.entry_id for h in QR.list_by_date(day, repo_root=self.root)],
            ["vis-1", "vis-anchor", "vis-2"],
        )
        self.assertEqual(
            [h.entry_id for h in QR.list_by_range("2026-12-27 09:00", "2026-12-27 11:00", repo_root=self.root)],
            ["vis-1", "vis-anchor", "vis-2"],
        )
        self.assertEqual(QR.search_memory("secret_needle", repo_root=self.root), [])
        self.assertEqual(QR.query_entries(date=day, q="secret_needle", repo_root=self.root), [])
        self.assertEqual(
            [h.entry_id for h in QR.get_session("sess-sup", repo_root=self.root)],
            ["vis-1", "vis-anchor", "vis-2"],
        )
        sess_meta = QR.list_sessions(date=day, repo_root=self.root)
        self.assertEqual(len(sess_meta), 1)
        self.assertEqual(sess_meta[0]["entries"], 3)
        self.assertIsNone(QR.get_by_coordinate(res[1].coordinate, repo_root=self.root))
        self.assertIsNone(QR.get_by_coordinate(coord_sup_by_coord, repo_root=self.root))
        self.assertIsNotNone(QR.get_by_coordinate(coord_vis_anchor, repo_root=self.root))

        # 3. state/fts.py read-time search & _adjacent_context filter even on pre-existing index
        fts_sup = F.search("secret_needle_beta", repo_root=self.root)
        self.assertEqual(fts_sup["count"], 0)
        fts_anchor = F.search("middle anchor", context=2, repo_root=self.root)
        self.assertEqual(fts_anchor["count"], 1)
        ctx = fts_anchor["hits"][0]["context"]
        self.assertEqual([c["coordinate"] for c in ctx["before"]], [res[0].coordinate])
        self.assertEqual([c["coordinate"] for c in ctx["after"]], [res[4].coordinate])

        # Rebuilding FTS index keeps suppressed entries indexed and enforces suppression at query time
        idx_stats = F.index_memory(repo_root=self.root, reset=True)
        self.assertEqual(idx_stats["total_entries"], 5)
        db_file = F.db_path(self.root)
        self.assertFalse((db_file.parent / f"{db_file.name}-wal").exists())
        self.assertFalse((db_file.parent / f"{db_file.name}-shm").exists())
        self.assertEqual(F.status(repo_root=self.root)["entries"], 5)
        self.assertEqual(F.search("secret_needle_alpha", repo_root=self.root)["count"], 0)
        self.assertEqual(F.search("secret_needle_beta", repo_root=self.root)["count"], 0)
        self.assertFalse((db_file.parent / f"{db_file.name}-wal").exists())
        self.assertFalse((db_file.parent / f"{db_file.name}-shm").exists())

        # Suppress -> rebuild -> unsuppress -> incremental index -> search restores entry without mtime change
        supp_path = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_path.write_text(f"# keep only coord_sup_by_coord\n{coord_sup_by_coord}\n", encoding="utf-8")
        inc_stats = F.index_memory(repo_root=self.root, reset=False)
        self.assertEqual(inc_stats["files_skipped"], 1)
        restored_hit = F.search("secret_needle_alpha", repo_root=self.root)
        self.assertEqual(restored_hit["count"], 1)
        self.assertEqual(restored_hit["hits"][0]["entry_id"], "sup-by-id")
        restored_ctx = F.search("middle anchor", context=2, repo_root=self.root)["hits"][0]["context"]
        self.assertEqual([c["coordinate"] for c in restored_ctx["before"]], [res[0].coordinate, res[1].coordinate])
        # Restore sup-by-id suppression for downstream assertions
        PL.suppress_entry("sup-by-id", "re-suppressed", repo_root=self.root)

        # 4. recall/service.py trace(vault=...), trace(mode="daily"), and recall(memory_evidence) incl. Hindsight
        alt_vault = self.root / "vault"
        self.assertIsNone(RS.trace(self.root, "get", vault=alt_vault, coordinate=coord_sup_by_coord)["entry"])
        self.assertEqual(
            [e["entry_id"] for e in RS.trace(self.root, "date", vault=alt_vault, date=day)["entries"]],
            ["vis-1", "vis-anchor", "vis-2"],
        )
        self.assertEqual(
            [e["entry_id"] for e in RS.trace(self.root, "daily", date=day)["entries"]],
            ["vis-1", "vis-anchor", "vis-2"],
        )

        # Mocked Hindsight hit with suppressed coordinate / coordinates list must be filtered by RS.recall
        mocked_hs = {
            "query": "secret_needle",
            "mode_requested": "hindsight",
            "engine_used": "hindsight",
            "fallback": {"used": False, "reason": None, "from": None},
            "fallback_used": False,
            "fallback_reason": None,
            "routing_reason": None,
            "count": 3,
            "results": [
                {
                    "engine": "hindsight",
                    "coordinate": res[1].coordinate,
                    "entry_id": "sup-by-id",
                    "snippet": "Should be suppressed by id",
                    "score": 0.99,
                },
                {
                    "engine": "hindsight",
                    "coordinate": None,
                    "coordinates": [coord_sup_by_coord],
                    "snippet": "Should be suppressed by coordinates list",
                    "score": 0.95,
                },
                {
                    "engine": "hindsight",
                    "coordinate": coord_vis_anchor,
                    "entry_id": "vis-anchor",
                    "snippet": "Visible hindsight hit",
                    "score": 0.80,
                },
            ],
        }
        with mock.patch.object(UQ, "query", return_value=mocked_hs):
            rec_hs = RS.recall(
                self.root,
                "secret_needle",
                layers="memory_evidence",
                mode="hindsight",
                record_audit=False,
            )
        mem_hits = rec_hs["sections"].get("memory_evidence") or []
        self.assertEqual(len(mem_hits), 1)
        self.assertEqual(mem_hits[0]["coordinate"], coord_vis_anchor)

    def test_mcp_rejects_unknown_additional_properties_and_parse_daily_cutoff_comment(self) -> None:
        # 1. _parse_daily_cutoff handles cutoff as the final field before `-->` without trailing `|`
        self.assertEqual(
            RS._parse_daily_cutoff("<!-- sb-views-1 derived | cutoff: 2026-12-30 14:00 -->\n", "2026-12-30"),
            ("2026-12-30 14:00", "2026-12-30", "14:00"),
        )
        self.assertEqual(
            RS._parse_daily_cutoff("<!-- sb-views-1 derived | cutoff: 2026-12-30  -->\n", "2026-12-30"),
            (None, None, None),
        )
        day = "2026-12-30"
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            f"<!-- sb-views-1 derived | cutoff: {day} 14:00 -->\n# Daily digest {day}\n\nSummary.\n",
        )
        daily_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(daily_rep["cutoff"], f"{day} 14:00")
        self.assertEqual(daily_rep["status"], "partial_with_delta")

        # 2. All MCP tools enforce additionalProperties=False -> JSON-RPC -32602
        srv = MCP.SecondBrainMCPServer(repo_root=self.root, caller="unit-schema", err_stream=io.StringIO())
        unknown_cases = (
            ("sb_trace", {"mode": "date", "date": "2026-12-30", "session_summary": True}),
            ("sb_brief", {"unknown_flag": True}),
            ("sb_recall", {"query": "test", "extra_param": "nope"}),
            ("sb_preflight", {"target": "deploy", "unexpected": 1}),
            ("sb_capture", {"kind": "thought", "text": "hello", "bogus": "val"}),
        )
        for idx, (tool_name, args) in enumerate(unknown_cases, start=1):
            resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                }
            )
            assert resp is not None
            self.assertEqual(resp["error"]["code"], MCP.ERR_INVALID_PARAMS, f"expected -32602 for {tool_name}")
            self.assertIn("Unknown parameter(s)", resp["error"]["message"])

        # Verify over real stdio MCP subprocess pipe as well
        stdio_reqs = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "sb_trace",
                            "arguments": {"mode": "date", "date": "2026-12-30", "session_summary": True},
                        },
                    }
                ),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(self.root), "--caller", "pipe-guard"],
            cwd=str(REPO),
            input=stdio_reqs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        frames = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[1]["id"], 2)
        self.assertEqual(frames[1]["error"]["code"], -32602)
        self.assertIn("session_summary", frames[1]["error"]["message"])

    def test_daily_cutoff_date_mismatch_and_suppression_invalidates_stale_digest(self) -> None:
        # 1. Cross-day mismatched cutoff date, document order, and malformed trailing components -> delta_from_start_of_day
        self.assertEqual(
            RS._parse_daily_cutoff("<!-- sb-views-1 derived | cutoff: 2026-12-30 23:55 -->\n", "2026-12-29"),
            (None, None, None),
        )
        self.assertEqual(
            RS._parse_daily_cutoff(
                "# Daily digest 2026-12-29\ncutoff: 2026-12-30 14:00\ncutoff: 2026-12-29 23:59\n",
                "2026-12-29",
            ),
            (None, None, None),
        )
        # First invalid body cutoff followed by valid comment cutoff must still reject in document order
        self.assertEqual(
            RS._parse_daily_cutoff(
                "# Daily digest 2026-12-29\ncutoff: 2026-12-30 14:00\n<!-- sb-views-1 derived | cutoff: 2026-12-29 23:55 -->\n",
                "2026-12-29",
            ),
            (None, None, None),
        )
        # Malformed trailing seconds/text and Unicode fullwidth digits rejected via fullmatch + isascii
        self.assertEqual(
            RS._parse_daily_cutoff("# Daily digest 2026-12-29\ncutoff: 23:59:99\n", "2026-12-29"),
            (None, None, None),
        )
        self.assertEqual(
            RS._parse_daily_cutoff("<!-- sb-views-1 derived | cutoff: 2026-12-29 23:59:99 -->\n", "2026-12-29"),
            (None, None, None),
        )
        self.assertEqual(
            RS._parse_daily_cutoff("# Daily digest 2026-12-29\ncutoff: \uff10\uff11:\uff10\uff10\n", "2026-12-29"),
            (None, None, None),
        )
        self.assertEqual(
            RS._parse_daily_cutoff("<!-- sb-views-1 derived | cutoff: 2026-12-29 \uff10\uff11:\uff10\uff10 -->\n", "2026-12-29"),
            (None, None, None),
        )
        # HTML comment without whitespace after <!-- fails closed on first invalid cutoff
        self.assertEqual(
            RS._parse_daily_cutoff("<!--cutoff: 25:00-->\ncutoff: 23:59\n", "2026-12-29"),
            (None, None, None),
        )
        self.assertEqual(
            RS._parse_daily_cutoff("<!--cutoff: 2026-12-29 14:00-->\n", "2026-12-29"),
            ("2026-12-29 14:00", "2026-12-29", "14:00"),
        )
        # Exact structural key + 12-hex validation + conflict rejection for _parse_digest_suppressed_hash
        self.assertEqual(
            RS._parse_digest_suppressed_hash("<!-- sb-views-1 derived | suppressed_hash: AbCdEf123456 -->\n"),
            "abcdef123456",
        )
        self.assertEqual(
            RS._parse_digest_suppressed_hash("<!--suppressed_hash:abcdef123456-->\n"),
            "abcdef123456",
        )
        for bad_hash_header in (
            "<!-- sb-views-1 derived | previous_suppressed_hash: abcdef123456 -->\n",
            "<!-- sb-views-1 derived | suppressed_hash: abcdef123456extra -->\n",
            "<!-- sb-views-1 derived | suppressed_hash: short123 -->\n",
            "<!-- sb-views-1 derived | suppressed_hash: zzzzzzzzzzzz -->\n",
            "<!-- sb-views-1 derived | suppressed_hash: | generated: 2026-12-29T10:00 -->\n",
            "<!-- sb-views-1 derived | suppressed_hash: aabbccddeeff -->\n<!-- suppressed_hash: 112233445566 -->\n",
        ):
            self.assertIsNone(RS._parse_digest_suppressed_hash(bad_hash_header), bad_hash_header)
        day = "2026-12-29"
        tz = dt.timezone(dt.timedelta(hours=8))
        res = append_entries(
            [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 29, 10, 0, 0, tzinfo=tz),
                    source="agy",
                    role="user",
                    content="Normal entry on 2026-12-29.",
                    kind="dialogue",
                    entry_id="d29-keep",
                    session="sess-29",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 29, 10, 5, 0, tzinfo=tz),
                    source="agy",
                    role="assistant",
                    content="Assistant reply on 2026-12-29.",
                    kind="dialogue",
                    entry_id="d29-asst",
                    session="sess-29",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 29, 11, 0, 0, tzinfo=tz),
                    source="dsh",
                    role="user",
                    content="WITHDRAWN_DIGEST_SECRET_999 entry on 2026-12-29.",
                    kind="dialogue",
                    entry_id="d29-withdraw",
                    session="sess-29-b",
                ),
            ],
            repo_root=self.root,
        )
        # Invalid UTF-8 bytes in daily digest -> live_fallback(corrupt_daily_digest)
        digest_path = self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md"
        digest_path.parent.mkdir(parents=True, exist_ok=True)
        digest_path.write_bytes(b"\xff\xfe\x80\x81invalid utf8 digest")
        corrupt_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(corrupt_rep["status"], "live_fallback")
        self.assertEqual(corrupt_rep["fallback"], "corrupt_daily_digest")
        self.assertIsNone(corrupt_rep["digest"])
        self.assertEqual([e["entry_id"] for e in corrupt_rep["entries"]], ["d29-keep", "d29-asst", "d29-withdraw"])

        _write(
            digest_path,
            f"<!-- sb-views-1 derived | date: {day} | cutoff: 2026-12-30 23:55 -->\n# Daily digest {day}\n",
        )
        mismatch_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(mismatch_rep["status"], "partial_with_delta")
        self.assertIsNone(mismatch_rep["cutoff"])
        self.assertEqual(mismatch_rep["delta_scope"], "delta_from_start_of_day")
        self.assertEqual(mismatch_rep["delta_count"], 3)

        # Filtered mode='daily' (session_id / source / stream / role) bypasses whole-day digest -> live_fallback
        _write(
            digest_path,
            (
                f"<!-- sb-views-1 derived | date: {day} | cutoff: {day} 23:55 -->\n"
                f"# Daily digest {day}\n\nWhole day digest.\n"
            ),
        )
        for filter_kw, expected_eids in (
            ({"session_id": "sess-29"}, ["d29-keep", "d29-asst"]),
            ({"source": "dsh"}, ["d29-withdraw"]),
            ({"stream": "dialogue"}, ["d29-keep", "d29-asst", "d29-withdraw"]),
            ({"role": "user"}, ["d29-keep", "d29-withdraw"]),
        ):
            f_rep = RS.trace(self.root, "daily", date=day, **filter_kw)
            self.assertEqual(f_rep["status"], "live_fallback")
            self.assertEqual(f_rep["fallback"], "filtered_daily_query")
            self.assertIsNone(f_rep["digest"])
            self.assertEqual([e["entry_id"] for e in f_rep["entries"]], expected_eids)

        # 2. Build valid complete daily digest -> suppress entry -> trace(mode='daily') invalidates stale digest
        _write(
            digest_path,
            (
                f"<!-- sb-views-1 derived | date: {day} | cutoff: {day} 23:55 -->\n"
                f"# Daily digest {day}\n\nIncludes WITHDRAWN_DIGEST_SECRET_999.\n"
            ),
        )
        pre_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(pre_rep["status"], "complete")
        self.assertIn("WITHDRAWN_DIGEST_SECRET_999", pre_rep["digest"])

        PL.suppress_entry(res[2].coordinate, "withdraw after digest built", repo_root=self.root)
        stale_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(stale_rep["status"], "live_fallback")
        self.assertEqual(stale_rep["fallback"], "suppressed_entries_active")
        self.assertIsNone(stale_rep["digest"])
        self.assertIsNone(stale_rep["cutoff"])
        self.assertEqual([e["entry_id"] for e in stale_rep["entries"]], ["d29-keep", "d29-asst"])
        self.assertNotIn("WITHDRAWN_DIGEST_SECRET_999", json.dumps(stale_rep))

        # 3. End-to-end: suppress A -> build_views (assert prompt excludes A & includes B) -> trace succeeds
        digest_path.unlink()
        captured_prompts: list[tuple[str, str]] = []

        def _fake_llm(sys_p: str, usr_p: str) -> str:
            captured_prompts.append((sys_p, usr_p))
            return json.dumps(
                {
                    "daily": f"# Daily digest {day}\n\nRebuilt clean digest referencing `{res[0].coordinate}`.\n",
                    "event_index": "# Event index\n\n| Event | Status | First raised | Last updated | One-line current state | Blocker / next step | Source coordinates |\n| --- | --- | --- | --- | --- | --- | --- |\n",
                    "hot_memory": "# Hot memory\n\n- Clean state.\n",
                    "timeline_events": [],
                }
            )

        build_rep = VB.build_views(day, repo_root=self.root, lang="en", llm=_fake_llm)
        self.assertTrue(build_rep["ok"])
        self.assertEqual(build_rep["suppressed_hash"], PL.suppressed_state_hash(self.root))
        self.assertTrue(captured_prompts)
        self.assertNotIn("WITHDRAWN_DIGEST_SECRET_999", captured_prompts[-1][1])
        self.assertIn("Normal entry on 2026-12-29.", captured_prompts[-1][1])

        rebuilt_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rebuilt_rep["status"], "partial_with_delta")
        self.assertEqual(rebuilt_rep["cutoff"], f"{day} 10:05")
        self.assertEqual(rebuilt_rep["delta_count"], 0)
        self.assertIn("Rebuilt clean digest", rebuilt_rep["digest"])

        # Swapping suppression from entry-B (d29-withdraw) to entry-A (d29-keep) invalidates digest and excludes A
        supp_file = self.root / ".runtime" / "capture_suppressed_ids.txt"
        supp_file.write_text("", encoding="utf-8")
        PL.suppress_entry(res[0].coordinate, "swap suppression to d29-keep", repo_root=self.root)
        swap_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(swap_rep["status"], "live_fallback")
        self.assertEqual(swap_rep["fallback"], "suppressed_entries_active")
        self.assertIsNone(swap_rep["digest"])
        self.assertEqual([e["entry_id"] for e in swap_rep["entries"]], ["d29-asst", "d29-withdraw"])

        # Unsuppressing all invalidates previously built suppressed_hash digest until rebuilt
        supp_file.write_text("", encoding="utf-8")
        unsup_rep = RS.trace(self.root, "daily", date=day)
        self.assertEqual(unsup_rep["status"], "live_fallback")
        self.assertEqual(unsup_rep["fallback"], "suppressed_entries_active")
        self.assertIsNone(unsup_rep["digest"])
        self.assertEqual([e["entry_id"] for e in unsup_rep["entries"]], ["d29-keep", "d29-asst", "d29-withdraw"])

        # Rebuilding with 0 suppressions restores normal digest serving
        build_rep2 = VB.build_views(day, repo_root=self.root, lang="en", llm=_fake_llm)
        self.assertIsNone(build_rep2["suppressed_hash"])
        rebuilt_rep2 = RS.trace(self.root, "daily", date=day)
        self.assertEqual(rebuilt_rep2["status"], "partial_with_delta")
        self.assertEqual(rebuilt_rep2["cutoff"], f"{day} 11:00")
        self.assertIn("Rebuilt clean digest", rebuilt_rep2["digest"])

    def test_is_after_cutoff_timezone_invariant(self) -> None:
        day = "2026-12-30"
        tz_utc = dt.timezone.utc
        tz_sh = dt.timezone(dt.timedelta(hours=8))
        # Entry recorded at local 23:58 (+08:00) and an entry written with UTC 'Z' ts at 15:58Z for local 23:58
        hit_utc_z_after = QR.MemoryHit(
            coordinate=f"dialogue/{day}__agy.md#tz-after",
            date=day,
            stream="dialogue",
            source="agy",
            time="23:58",
            role="user",
            entry_id="tz-after",
            content="Post-cutoff at local 23:58 (15:58Z)",
            session="sess-tz",
            ts=f"{day}T15:58:10Z",
        )
        hit_utc_z_covered = QR.MemoryHit(
            coordinate=f"dialogue/{day}__agy.md#tz-covered",
            date=day,
            stream="dialogue",
            source="agy",
            time="23:55",
            role="user",
            entry_id="tz-covered",
            content="Covered minute at local 23:55 (15:55Z)",
            session="sess-tz",
            ts=f"{day}T15:55:45Z",
        )
        hit_offset_after = QR.MemoryHit(
            coordinate=f"dialogue/{day}__agy.md#tz-off",
            date=day,
            stream="dialogue",
            source="agy",
            time="23:58",
            role="user",
            entry_id="tz-off",
            content="Post-cutoff +08:00",
            session="sess-tz",
            ts=f"{day}T23:58:10+08:00",
        )

        # Also test end-to-end daily digest delta with TZ switched between UTC and Asia/Shanghai
        append_entries(
            [
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 30, 23, 55, 10, tzinfo=tz_sh),
                    source="agy",
                    role="user",
                    content="Covered at 23:55+08:00.",
                    kind="dialogue",
                    entry_id="e-cov",
                    session="sess-tz-e2e",
                ),
                CaptureEntry(
                    timestamp=dt.datetime(2026, 12, 30, 23, 58, 10, tzinfo=tz_sh),
                    source="agy",
                    role="user",
                    content="Post-cutoff at 23:58+08:00.",
                    kind="dialogue",
                    entry_id="e-post",
                    session="sess-tz-e2e",
                ),
            ],
            repo_root=self.root,
        )
        # Inject an entry whose header HH:MM is 23:58 while ts is 15:58Z
        mem_file = self.root / "vault" / "01-memory" / "dialogue" / f"{day}__agy.md"
        with mem_file.open("a", encoding="utf-8") as fh:
            fh.write(
                f"\n## [23:58] user · id:e-z-post\n"
                f"<!-- session: sess-tz-e2e | ts: {day}T15:58:20Z -->\n"
                f"Post-cutoff with UTC Z ts.\n"
            )
        _write(
            self.root / "vault" / "02-spaces" / "state" / "daily" / f"{day}.md",
            f"<!-- sb-views-1 derived | date: {day} | cutoff: {day} 23:55 -->\n# Daily digest {day}\n",
        )

        old_tz = os.environ.get("TZ")
        try:
            for tz_name in ("UTC", "Asia/Shanghai"):
                if hasattr(time, "tzset"):
                    os.environ["TZ"] = tz_name
                    time.tzset()
                self.assertTrue(RS._is_after_cutoff(hit_utc_z_after, day, "23:55"), tz_name)
                self.assertFalse(RS._is_after_cutoff(hit_utc_z_covered, day, "23:55"), tz_name)
                self.assertTrue(RS._is_after_cutoff(hit_offset_after, day, "23:55"), tz_name)
                rep = RS.trace(self.root, "daily", date=day)
                self.assertEqual(rep["status"], "partial_with_delta", tz_name)
                self.assertEqual([e["entry_id"] for e in rep["delta_entries"]], ["e-post", "e-z-post"], tz_name)
        finally:
            if hasattr(time, "tzset"):
                if old_tz is None:
                    os.environ.pop("TZ", None)
                else:
                    os.environ["TZ"] = old_tz
                time.tzset()
        _ = tz_utc


if __name__ == "__main__":
    unittest.main()
