#!/usr/bin/env python3
"""Unit & real-HTTP/subprocess integration tests for Phase 9C:
  - lever_secondbrain.query.server semantic endpoints (/v1/brief, /v1/recall, /v1/preflight, /v1/trace, POST /v1/capture)
  - lever_secondbrain.mcp.server --remote HTTPS/HTTP proxy mode, transport guardrails, and dual-token isolation

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from lever_secondbrain.capture import writer as W
from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.mcp import server as MCP
from lever_secondbrain.query.server import MAX_CAPTURE_BYTES, MAX_MCP_BYTES, build_server
from lever_secondbrain.recall import service as RS
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.tests import check_boundaries as CB
from lever_secondbrain.tests.test_mcp_and_hook import _build_synthetic_repo

REPO = Path(__file__).resolve().parents[2]
READ_TOKEN = "synthetic-phase9c-read-token"
INGEST_TOKEN = "synthetic-phase9c-ingest-token"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("SECONDBRAIN_") and not k.startswith("SB_")
    }
    if extra:
        env.update(extra)
    return env


def _http_raw(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers: dict[str, str] = {}
    if headers:
        req_headers.update(headers)
    if token:
        req_headers["Authorization"] = f"Bearer {token}"
    data: bytes | None = raw_body
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, hdrs, exc.read()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    status, _hdrs, raw = _http_raw(
        url,
        method=method,
        token=token,
        body=body,
        raw_body=raw_body,
        headers=headers,
    )
    text = raw.decode("utf-8", errors="replace")
    return status, json.loads(text) if text.strip() else {}


class RemoteHubAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "hub-repo").resolve()
        self.coord = _build_synthetic_repo(self.root)
        audit_path = AUDIT.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()

        self.ro_server = build_server("127.0.0.1", 0, READ_TOKEN, self.root, enable_ingest=False)
        self.ro_thread = threading.Thread(target=self.ro_server.serve_forever, daemon=True)
        self.ro_thread.start()
        self.ro_url = f"http://127.0.0.1:{self.ro_server.server_address[1]}"

        self.rw_server = build_server(
            "127.0.0.1",
            0,
            READ_TOKEN,
            self.root,
            enable_ingest=True,
            ingest_token=INGEST_TOKEN,
        )
        self.rw_thread = threading.Thread(target=self.rw_server.serve_forever, daemon=True)
        self.rw_thread.start()
        self.rw_url = f"http://127.0.0.1:{self.rw_server.server_address[1]}"

    def tearDown(self) -> None:
        self.ro_server.shutdown()
        self.ro_server.server_close()
        self.rw_server.shutdown()
        self.rw_server.server_close()
        self.tmp.cleanup()

    def test_health_and_read_endpoints_auth_and_validation(self) -> None:
        status, health_ro = _http_json(self.ro_url + "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health_ro, {"ok": True, "read_only": True})

        status, health_rw = _http_json(self.rw_url + "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health_rw, {"ok": True, "read_only": False})

        # Unauthenticated, wrong token, and ingest_token must all be rejected with 401 on read endpoints
        for endpoint in (
            "/v1/brief",
            "/v1/recall?q=mcp",
            "/v1/preflight?target=cutover",
            "/v1/trace?mode=date&date=2026-12-28",
        ):
            for bad_tok in (None, "wrong-token", INGEST_TOKEN):
                code, _ = _http_json(self.rw_url + endpoint, token=bad_tok)
                self.assertEqual(code, 401, f"expected 401 for {endpoint} with token={bad_tok!r}")

        # /v1/brief text & json + invalid format
        code, brief_txt = _http_json(self.ro_url + "/v1/brief", token=READ_TOKEN)
        self.assertEqual(code, 200)
        self.assertEqual(brief_txt["format"], "text")
        self.assertIn("[Manifest]", brief_txt["text"])
        self.assertIn("manifest_one_liner", brief_txt["result"])

        code, brief_json = _http_json(self.ro_url + "/v1/brief?format=json&topic=mcp", token=READ_TOKEN)
        self.assertEqual(code, 200)
        self.assertEqual(brief_json["format"], "json")
        self.assertIsNone(brief_json["text"])
        self.assertIn("scoped", brief_json["result"])

        code, _ = _http_json(self.ro_url + "/v1/brief?format=xml", token=READ_TOKEN)
        self.assertEqual(code, 400)

        # /v1/recall validation & happy path
        for bad_q in (
            "/v1/recall",
            "/v1/recall?q=",
            "/v1/recall?q=mcp&mode=bogus",
            "/v1/recall?q=mcp&limit_per_layer=0",
            "/v1/recall?q=mcp&memory_limit=-2",
            "/v1/recall?q=mcp&limit_per_layer=abc",
        ):
            code, _ = _http_json(self.ro_url + bad_q, token=READ_TOKEN)
            self.assertEqual(code, 400, f"expected 400 for {bad_q}")

        code, rec = _http_json(
            self.ro_url + "/v1/recall?q=stdio+MCP&layers=cognition,memory_evidence&limit_per_layer=3&memory_limit=3",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertGreater(rec["total_hits"], 0)
        self.assertIn("cognition", rec["sections"])
        self.assertIn("memory_evidence", rec["sections"])

        # Phase 9E: /v1/recall repeated queries + filters + context + validation + stderr hygiene
        for bad_9e in (
            "/v1/recall?queries=q1&queries=q2&queries=q3&queries=q4&queries=q5&queries=q6&queries=q7",
            "/v1/recall?q=mcp&date_from=2026-02-30",
            "/v1/recall?q=mcp&date_from=2026-12-29&date_to=2026-12-28",
            "/v1/recall?q=mcp&context=-1",
            "/v1/recall?q=mcp&context=4",
            "/v1/recall?q=mcp&context=abc",
        ):
            code, _ = _http_json(self.ro_url + bad_9e, token=READ_TOKEN)
            self.assertEqual(code, 400, f"expected 400 for {bad_9e}")

        secret_v1 = "PRIVATE_MULTI_V1_9988"
        captured_9e_err = io.StringIO()
        with mock.patch.object(sys, "stderr", captured_9e_err):
            code, rec_multi = _http_json(
                self.ro_url
                + f"/v1/recall?queries=stdio+MCP&queries=production+cutover&queries={secret_v1}"
                + "&role=user&source=agy&date_from=2026-12-28&date_to=2026-12-28&stream=dialogue&context=1&mode=fts",
                token=READ_TOKEN,
            )
        self.assertEqual(code, 200)
        self.assertEqual(rec_multi["queries_used"], ["stdio MCP", "production cutover", secret_v1])
        self.assertEqual(rec_multi["filters"]["role"], "user")
        self.assertEqual(rec_multi["filters"]["context"], 1)
        mem_hits = rec_multi["sections"]["memory_evidence"]
        self.assertEqual(len(mem_hits), 1)
        self.assertEqual(mem_hits[0]["role"], "user")
        self.assertEqual(len(mem_hits[0]["context"]["after"]), 1)
        self.assertNotIn(secret_v1, captured_9e_err.getvalue())
        self.assertNotIn("queries=", captured_9e_err.getvalue())

        # /v1/preflight validation & happy path
        self.assertEqual(_http_json(self.ro_url + "/v1/preflight", token=READ_TOKEN)[0], 400)
        self.assertEqual(_http_json(self.ro_url + "/v1/preflight?target=cutover&limit=0", token=READ_TOKEN)[0], 400)
        code, pre = _http_json(self.ro_url + "/v1/preflight?target=production+cutover", token=READ_TOKEN)
        self.assertEqual(code, 200)
        self.assertGreater(pre["total_hits"], 0)

        # /v1/trace all 5 modes + limit + validation
        for bad_t in (
            "/v1/trace",
            "/v1/trace?mode=invalid",
            "/v1/trace?mode=session",
            "/v1/trace?mode=range&start=10:00",
            "/v1/trace?mode=date",
            "/v1/trace?mode=get",
            "/v1/trace?mode=timeline&level=bogus",
            "/v1/trace?mode=date&date=2026-12-28&limit=0",
        ):
            code, _ = _http_json(self.ro_url + bad_t, token=READ_TOKEN)
            self.assertEqual(code, 400, f"expected 400 for {bad_t}")

        code, t_sess = _http_json(
            self.ro_url + "/v1/trace?mode=session&session_id=sess-phase9b-01&limit=1",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertEqual(t_sess["count"], 1)

        qcoord = urllib.parse.quote(self.coord, safe="")
        code, t_get = _http_json(self.ro_url + f"/v1/trace?mode=get&coordinate={qcoord}", token=READ_TOKEN)
        self.assertEqual(code, 200)
        self.assertTrue(t_get["found"])
        self.assertEqual(t_get["entry"]["coordinate"], self.coord)

        code, t_tl = _http_json(
            self.ro_url + "/v1/trace?mode=timeline&start=2026-12-01&end=2026-12-31&level=major",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertEqual(t_tl["count"], 1)

    def test_capture_readonly_default_dual_token_and_payload_limits(self) -> None:
        thought_body = {"kind": "thought", "text": "Remote fast-channel thought", "tags": ["arch"], "source": "edge"}

        # Default read-only server rejects POST /v1/capture with 405 read_only
        code, resp = _http_json(self.ro_url + "/v1/capture", method="POST", token=INGEST_TOKEN, body=thought_body)
        self.assertEqual(code, 405)
        self.assertEqual(resp["error"], "read_only")

        # Enabled server enforces ingest_token (rejecting missing, wrong, and read_token with 401)
        for bad_tok in (None, "wrong", READ_TOKEN):
            code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=bad_tok, body=thought_body)
            self.assertEqual(code, 401, f"expected 401 for token={bad_tok!r}")

        # Empty body, invalid JSON, non-object JSON -> 400; oversized body -> 413
        code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, raw_body=b"")
        self.assertEqual(code, 400)
        code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, raw_body=b"{bad")
        self.assertEqual(code, 400)
        code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, raw_body=b"[1,2]")
        self.assertEqual(code, 400)
        huge = ("x" * (MAX_CAPTURE_BYTES + 100)).encode("utf-8")
        code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, raw_body=huge)
        self.assertEqual(code, 413)

        # Forbidden one-way-door kinds and missing required fields -> 400
        for bad_body in (
            {"kind": "principle", "text": "mutate principles"},
            {"kind": "confirm", "page": "x.md"},
            {"kind": "thought"},
            {"kind": "pref", "key": "a.b", "value": "v"},
            {"kind": "pref", "key": "BAD KEY!", "value": "v", "source": "edge"},
        ):
            code, _ = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, body=bad_body)
            self.assertEqual(code, 400, f"expected 400 for {bad_body!r}")

        # Thought dry_run + real write + sensitive rejection
        code, dry = _http_json(
            self.rw_url + "/v1/capture",
            method="POST",
            token=INGEST_TOKEN,
            body={**thought_body, "dry_run": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(dry["status"], "dry_run")

        code, saved = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, body=thought_body)
        self.assertEqual(code, 200)
        self.assertEqual(saved["status"], "captured")
        self.assertNotIn(str(self.root), str(saved.get("incubator", "")))

        fake_secret = "sk-" + "RemoteCaptureSecretToken12345678"
        code, sens = _http_json(
            self.rw_url + "/v1/capture",
            method="POST",
            token=INGEST_TOKEN,
            body={"kind": "thought", "text": f"do not store {fake_secret}"},
        )
        self.assertEqual(code, 400)
        self.assertNotIn(fake_secret, sens["error"])

        # Pref dry_run + real write
        pref_body = {
            "kind": "pref",
            "key": "remote.proxy_mode",
            "value": "https-only",
            "source": "edge-test",
            "note": "verified",
        }
        code, pref_dry = _http_json(
            self.rw_url + "/v1/capture",
            method="POST",
            token=INGEST_TOKEN,
            body={**pref_body, "dry_run": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(pref_dry["status"], "dry_run")

        code, pref_ok = _http_json(self.rw_url + "/v1/capture", method="POST", token=INGEST_TOKEN, body=pref_body)
        self.assertEqual(code, 200)
        self.assertEqual(pref_ok["status"], "updated")
        self.assertNotIn(str(self.root), str(pref_ok.get("path", "")))

    def test_unexpected_500_is_sanitized_and_audit_sanitizes_caller_without_query_leak(self) -> None:
        fake_secret = "sk-" + "ServerInternalBoomSecret12345678"
        fake_phone = "139" + "87654321"
        secret_query = "UNIQUE_HTTP_QUERY_994411"

        def boom(*_args, **_kwargs):
            raise RuntimeError(
                f"boom at {self.root} token={READ_TOKEN} secret={fake_secret} phone={fake_phone}"
            )

        with mock.patch.object(RS, "preflight", side_effect=boom):
            code, err = _http_json(
                self.ro_url + "/v1/preflight?target=deploy",
                token=READ_TOKEN,
                headers={"X-SecondBrain-Caller": "bad/caller;drop table"},
            )
        self.assertEqual(code, 500)
        self.assertEqual(err, {"error": "internal_server_error"})
        err_blob = json.dumps(err)
        for forbidden in (fake_secret, fake_phone, READ_TOKEN, str(self.root)):
            self.assertNotIn(forbidden, err_blob)

        code, _ = _http_json(
            self.ro_url + f"/v1/recall?q={secret_query}",
            token=READ_TOKEN,
            headers={"X-SecondBrain-Caller": "workbuddy-win11"},
        )
        self.assertEqual(code, 200)

        audit_path = AUDIT.audit_log_path(self.root)
        raw_audit = audit_path.read_text(encoding="utf-8")
        self.assertNotIn(secret_query, raw_audit)
        rows = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
        self.assertEqual(rows[-2]["module"], "http_api")
        self.assertEqual(rows[-2]["caller"], "http")
        self.assertFalse(rows[-2]["ok"])
        self.assertEqual(rows[-1]["module"], "http_api")
        self.assertEqual(rows[-1]["cmd"], "recall")
        self.assertEqual(rows[-1]["caller"], "workbuddy-win11")
        self.assertTrue(rows[-1]["ok"])

    def test_http_stderr_logs_strip_query_strings_and_secrets(self) -> None:
        secret_q = "PRIVATE_QUERY_STR_881122"
        secret_topic = "PRIVATE_TOPIC_STR_334455"
        secret_target = "PRIVATE_TARGET_STR_667788"
        secret_coord = "PRIVATE_COORD_STR_990011"
        secret_bad_400 = "PRIVATE_BAD_400_778899"
        secret_legacy = "PRIVATE_LEGACY_STR_223344"

        captured_err = io.StringIO()
        with mock.patch.object(sys, "stderr", captured_err):
            for path, expected_code in (
                (f"/v1/recall?q={secret_q}&mode=auto", 200),
                (f"/v1/brief?topic={secret_topic}&format=json", 200),
                (f"/v1/preflight?target={secret_target}", 200),
                (f"/v1/trace?mode=get&coordinate={urllib.parse.quote(f'dialogue/2026-12-28__agy.md#{secret_coord}', safe='')}", 200),
                (f"/v1/trace?mode=get&coordinate={secret_bad_400}", 400),
                (f"/v1/query?q={secret_legacy}&limit=5", 200),
            ):
                code, _ = _http_json(self.ro_url + path, token=READ_TOKEN)
                self.assertEqual(code, expected_code, f"unexpected status for {path}")

        err_log = captured_err.getvalue()
        for expected_line in (
            "GET /v1/recall 200",
            "GET /v1/brief 200",
            "GET /v1/preflight 200",
            "GET /v1/trace 200",
            "GET /v1/trace 400",
            "GET /v1/query 200",
        ):
            self.assertIn(expected_line, err_log)
        for forbidden in (
            secret_q,
            secret_topic,
            secret_target,
            secret_coord,
            secret_bad_400,
            secret_legacy,
            READ_TOKEN,
            "?",
            "q=",
            "topic=",
            "target=",
            "coordinate=",
        ):
            self.assertNotIn(forbidden, err_log, f"stderr leaked forbidden fragment: {forbidden!r}\n{err_log}")

    def test_trace_range_default_cap_grouped_summary_explicit_limit_and_audit_fallback(self) -> None:
        tz = dt.timezone(dt.timedelta(hours=8))
        entries = []
        base_dt = dt.datetime(2026, 12, 27, 8, 0, 0, tzinfo=tz)
        for idx in range(65):
            sess = f"sess-bulk-{idx // 25}"
            entries.append(
                CaptureEntry(
                    timestamp=base_dt + dt.timedelta(minutes=idx),
                    source="agy",
                    role="user" if idx % 2 == 0 else "assistant",
                    content=f"Synthetic bulk range entry #{idx:02d}",
                    kind="dialogue",
                    session=sess,
                )
            )
        W.append_entries(entries, repo_root=self.root)

        # 1. Default range trace caps at DEFAULT_RANGE_TRACE_LIMIT (50) with session_summary & hint
        code, ungrouped = _http_json(
            self.ro_url + "/v1/trace?mode=range&start=2026-12-27+00:00&end=2026-12-27+23:59",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertEqual(ungrouped["count"], RS.DEFAULT_RANGE_TRACE_LIMIT)
        self.assertEqual(len(ungrouped["entries"]), RS.DEFAULT_RANGE_TRACE_LIMIT)
        self.assertEqual(ungrouped["total_matched"], 65)
        self.assertEqual(ungrouped["limit"], RS.DEFAULT_RANGE_TRACE_LIMIT)
        self.assertTrue(ungrouped["truncated"])
        self.assertEqual(ungrouped["total_sessions"], 3)
        self.assertEqual(len(ungrouped["session_summary"]), 3)
        for s_item in ungrouped["session_summary"]:
            self.assertNotIn("entries", s_item)
        self.assertIn("session_summary", ungrouped["hint"])

        # 2. group_by_session=1 also caps total returned entries to 50 while summarizing all 3 sessions
        code, grouped = _http_json(
            self.ro_url + "/v1/trace?mode=range&start=2026-12-27+00:00&end=2026-12-27+23:59&group_by_session=1",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertTrue(grouped["grouped"])
        self.assertTrue(grouped["truncated"])
        self.assertEqual(grouped["count"], RS.DEFAULT_RANGE_TRACE_LIMIT)
        self.assertEqual(
            sum(len(s["entries"]) for s in grouped["sessions"]),
            RS.DEFAULT_RANGE_TRACE_LIMIT,
        )
        self.assertEqual(grouped["total_sessions"], 3)
        self.assertEqual(len(grouped["session_summary"]), 3)

        # 3. Explicit limit smaller and larger (clamped at MAX_RANGE_TRACE_LIMIT)
        code, small = _http_json(
            self.ro_url + "/v1/trace?mode=range&start=2026-12-27+00:00&end=2026-12-27+23:59&limit=10",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertEqual(small["count"], 10)
        self.assertEqual(small["limit"], 10)
        self.assertTrue(small["truncated"])

        code, full_clamped = _http_json(
            self.ro_url + "/v1/trace?mode=range&start=2026-12-27+00:00&end=2026-12-27+23:59&limit=9999",
            token=READ_TOKEN,
        )
        self.assertEqual(code, 200)
        self.assertEqual(full_clamped["count"], 65)
        self.assertEqual(full_clamped["limit"], RS.MAX_RANGE_TRACE_LIMIT)
        self.assertFalse(full_clamped["truncated"])
        self.assertNotIn("session_summary", full_clamped)
        self.assertNotIn("hint", full_clamped)

        # 4. Audit log records fallback="truncated" on truncated calls and None on non-truncated calls
        rows = [
            json.loads(ln)
            for ln in AUDIT.audit_log_path(self.root).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        self.assertEqual(rows[-2]["cmd"], "trace")
        self.assertEqual(rows[-2]["fallback"], "truncated")
        self.assertEqual(rows[-1]["cmd"], "trace")
        self.assertIsNone(rows[-1]["fallback"])

        # 5. Local & remote MCP sb_trace accept limit and reject non-positive limit with -32602
        for srv in (
            MCP.SecondBrainMCPServer(repo_root=self.root, caller="local-mcp", err_stream=io.StringIO()),
            MCP.SecondBrainMCPServer(
                repo_root=self.root,
                remote=True,
                hub_url=self.ro_url,
                read_token=READ_TOKEN,
                caller="remote-mcp",
                err_stream=io.StringIO(),
            ),
        ):
            bad_lim = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_trace",
                        "arguments": {
                            "mode": "range",
                            "start": "2026-12-27 00:00",
                            "end": "2026-12-27 23:59",
                            "limit": 0,
                        },
                    },
                }
            )
            assert bad_lim is not None
            self.assertEqual(bad_lim["error"]["code"], -32602)

            ok_lim = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_trace",
                        "arguments": {
                            "mode": "range",
                            "start": "2026-12-27 00:00",
                            "end": "2026-12-27 23:59",
                            "limit": 7,
                        },
                    },
                }
            )
            assert ok_lim is not None
            parsed_lim = json.loads(ok_lim["result"]["content"][0]["text"])
            self.assertEqual(parsed_lim["count"], 7)
            self.assertEqual(parsed_lim["total_matched"], 65)
            self.assertTrue(parsed_lim["truncated"])
            self.assertEqual(len(parsed_lim["session_summary"]), 3)


class RemoteMCPProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.hub_root = self.base / "hub-repo"
        self.coord = _build_synthetic_repo(self.hub_root)
        audit_path = AUDIT.audit_log_path(self.hub_root)
        if audit_path.exists():
            audit_path.unlink()

        # Edge directory deliberately has NO vault/ and NO .runtime/
        self.edge_root = self.base / "edge-clean"
        self.edge_root.mkdir(parents=True)

        self.ro_server = build_server("127.0.0.1", 0, READ_TOKEN, self.hub_root, enable_ingest=False)
        threading.Thread(target=self.ro_server.serve_forever, daemon=True).start()
        self.ro_url = f"http://127.0.0.1:{self.ro_server.server_address[1]}"

        self.rw_server = build_server(
            "127.0.0.1",
            0,
            READ_TOKEN,
            self.hub_root,
            enable_ingest=True,
            ingest_token=INGEST_TOKEN,
        )
        threading.Thread(target=self.rw_server.serve_forever, daemon=True).start()
        self.rw_url = f"http://127.0.0.1:{self.rw_server.server_address[1]}"

    def tearDown(self) -> None:
        self.ro_server.shutdown()
        self.ro_server.server_close()
        self.rw_server.shutdown()
        self.rw_server.server_close()
        self.tmp.cleanup()

    def test_transport_security_guardrails_and_cli_exit_codes(self) -> None:
        # Missing hub_url in --remote mode -> exit 2
        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(self.edge_root), "--remote"],
            cwd=str(REPO),
            env=_clean_env(),
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertIn("hub_url", proc.stderr)

        # Plaintext non-loopback HTTP refused by default (both constructor & CLI)
        with self.assertRaises(ValueError):
            MCP.SecondBrainMCPServer(
                repo_root=self.edge_root,
                remote=True,
                hub_url="http://example.com:8765",
                read_token=READ_TOKEN,
            )

        proc_http = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(self.edge_root), "--hub-url", "http://example.com:8765"],
            cwd=str(REPO),
            env=_clean_env(),
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(proc_http.returncode, 2)
        self.assertEqual(proc_http.stdout, "")
        self.assertIn("plaintext http://", proc_http.stderr)

        # Bad schemes and embedded credentials refused
        for bad_url in ("ftp://hub.example.invalid", "file:///etc/passwd", "https://user:pass@hub.example.invalid"):
            with self.assertRaises(ValueError):
                MCP.SecondBrainMCPServer(repo_root=self.edge_root, remote=True, hub_url=bad_url)

        # Allowed URLs: https://, loopback http:// (127.0.0.1, localhost, ::1), and explicit --allow-insecure-http
        for ok_url in (
            "https://hub.example.invalid",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://[::1]:8765",
        ):
            srv = MCP.SecondBrainMCPServer(repo_root=self.edge_root, hub_url=ok_url, read_token=READ_TOKEN)
            self.assertTrue(srv.remote)

        srv_wg = MCP.SecondBrainMCPServer(
            repo_root=self.edge_root,
            hub_url="http://10.8.0.1:8765",
            read_token=READ_TOKEN,
            allow_insecure_http=True,
        )
        self.assertEqual(srv_wg.hub_url, "http://10.8.0.1:8765")

        # SECONDBRAIN_ALLOW_INSECURE_HTTP=1 allows non-loopback http via CLI
        proc_env_ok = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(self.edge_root), "--hub-url", "http://10.8.0.1:8765"],
            cwd=str(REPO),
            env=_clean_env({"SECONDBRAIN_ALLOW_INSECURE_HTTP": "1"}),
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n",
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(proc_env_ok.returncode, 0, proc_env_ok.stderr)
        self.assertEqual(json.loads(proc_env_ok.stdout.strip())["result"], {})

    def test_readonly_edge_never_sends_read_token_to_capture_and_keeps_local_param_validation(self) -> None:
        capture_hits: list[tuple[str, str | None]] = []

        class SpyHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                capture_hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(500)
                self.end_headers()

            def log_message(self, fmt: str, *args: object) -> None:
                return

        spy_server = ThreadingHTTPServer(("127.0.0.1", 0), SpyHandler)
        threading.Thread(target=spy_server.serve_forever, daemon=True).start()
        spy_url = f"http://127.0.0.1:{spy_server.server_address[1]}"
        try:
            srv = MCP.SecondBrainMCPServer(
                repo_root=self.edge_root,
                remote=True,
                hub_url=spy_url,
                read_token=READ_TOKEN,
                ingest_token=None,
                caller="edge-ro",
                err_stream=io.StringIO(),
            )
            # Invalid params still return JSON-RPC -32602 before any network call
            bad = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "sb_capture", "arguments": {"kind": "principle", "text": "nope"}},
                }
            )
            assert bad is not None
            self.assertEqual(bad["error"]["code"], -32602)

            # Valid sb_capture on read-only edge must NOT hit /v1/capture and must return isError mentioning ingest_token
            for req_id, args in (
                (2, {"kind": "thought", "text": "should stay blocked"}),
                (3, {"kind": "pref", "key": "a.b", "value": "c", "source": "edge-ro"}),
            ):
                resp = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": "sb_capture", "arguments": args},
                    }
                )
                assert resp is not None
                self.assertTrue(resp["result"]["isError"])
                msg = resp["result"]["content"][0]["text"]
                self.assertIn("ingest_token", msg)
                self.assertNotIn(READ_TOKEN, msg)

            self.assertEqual(capture_hits, [], "read-only edge must never contact /v1/capture")
        finally:
            spy_server.shutdown()
            spy_server.server_close()

    def test_remote_capture_against_readonly_hub_returns_is_error_and_redirect_is_refused(self) -> None:
        # 1. Edge with ingest_token talking to read-only hub (405 read_only)
        srv = MCP.SecondBrainMCPServer(
            repo_root=self.edge_root,
            remote=True,
            hub_url=self.ro_url,
            read_token=READ_TOKEN,
            ingest_token=INGEST_TOKEN,
            caller="edge-rw",
            err_stream=io.StringIO(),
        )
        resp = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "blocked by hub"}},
            }
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        msg = resp["result"]["content"][0]["text"]
        self.assertIn("405", msg)
        self.assertIn("read_only", msg)
        self.assertNotIn(INGEST_TOKEN, msg)

        # 2. Unreachable hub returns redacted isError without crashing
        dead_srv = MCP.SecondBrainMCPServer(
            repo_root=self.edge_root,
            remote=True,
            hub_url=f"http://127.0.0.1:{_free_port()}",
            read_token=READ_TOKEN,
            timeout=2.0,
            err_stream=io.StringIO(),
        )
        err_resp = dead_srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "sb_brief", "arguments": {}},
            }
        )
        assert err_resp is not None
        self.assertTrue(err_resp["result"]["isError"])
        self.assertNotIn(READ_TOKEN, err_resp["result"]["content"][0]["text"])
        pong = dead_srv.handle_request({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert pong is not None
        self.assertEqual(pong["result"], {})

        # 3. Redirect refusal so Bearer tokens are never forwarded across redirects
        redirect_targets_hit: list[str] = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/leaked"):
                    redirect_targets_hit.append(self.headers.get("Authorization") or "")
                    self.send_response(200)
                    self.end_headers()
                    return
                self.send_response(302)
                self.send_header("Location", "/leaked")
                self.end_headers()

            def log_message(self, fmt: str, *args: object) -> None:
                return

        r_srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        threading.Thread(target=r_srv.serve_forever, daemon=True).start()
        try:
            r_mcp = MCP.SecondBrainMCPServer(
                repo_root=self.edge_root,
                remote=True,
                hub_url=f"http://127.0.0.1:{r_srv.server_address[1]}",
                read_token=READ_TOKEN,
                err_stream=io.StringIO(),
            )
            r_resp = r_mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "sb_brief", "arguments": {}},
                }
            )
            assert r_resp is not None
            self.assertTrue(r_resp["result"]["isError"])
            self.assertEqual(redirect_targets_hit, [], "MCP proxy must refuse HTTP redirects")
        finally:
            r_srv.shutdown()
            r_srv.server_close()

    def test_real_subprocess_remote_mcp_all_five_tools_and_hub_toml(self) -> None:
        secret_query = "REMOTE_MCP_QUERY_DO_NOT_LOG_4411"
        secret_thought = "REMOTE_MCP_THOUGHT_DO_NOT_LOG_5522"
        secret_pref = "REMOTE_MCP_PREF_DO_NOT_LOG_6633"

        requests = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "sb_brief", "arguments": {}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "sb_recall", "arguments": {"query": "stdio MCP", "layers": ["cognition", "memory_evidence"]}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "sb_recall", "arguments": {"query": secret_query}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {"name": "sb_preflight", "arguments": {"target": "production cutover"}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "sb_trace", "arguments": {"mode": "get", "coordinate": self.coord}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 8, "method": "tools/call",
                "params": {"name": "sb_trace", "arguments": {"mode": "range", "date": "2026-12-28", "start": "10:00", "end": "10:30", "group_by_session": True}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 9, "method": "tools/call",
                "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": secret_thought, "source": "edge-win"}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "pref",
                        "key": "edge.sync_pref",
                        "value": secret_pref,
                        "source": "edge-win",
                    },
                },
            }),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}),
        ]

        # Run from edge_root which has NO vault/ and NO .runtime/
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "lever_secondbrain.mcp.server",
                "--root",
                str(self.edge_root),
                "--remote",
                "--hub-url",
                self.rw_url,
                "--caller",
                "edge-win",
            ],
            cwd=str(REPO),
            env=_clean_env(
                {
                    "SECONDBRAIN_READ_TOKEN": READ_TOKEN,
                    "SECONDBRAIN_INGEST_TOKEN": INGEST_TOKEN,
                }
            ),
            input="\n".join(requests) + "\n",
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")

        out_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(out_lines), 11)
        parsed = [json.loads(ln) for ln in out_lines]
        self.assertEqual(parsed[0]["result"]["serverInfo"]["name"], "secondbrain")
        self.assertIn("[Manifest]", parsed[2]["result"]["content"][0]["text"])
        rec_data = json.loads(parsed[3]["result"]["content"][0]["text"])
        self.assertGreater(rec_data["total_hits"], 0)
        pre_data = json.loads(parsed[5]["result"]["content"][0]["text"])
        self.assertGreater(pre_data["total_hits"], 0)
        get_data = json.loads(parsed[6]["result"]["content"][0]["text"])
        self.assertTrue(get_data["found"])
        range_data = json.loads(parsed[7]["result"]["content"][0]["text"])
        self.assertTrue(range_data["grouped"])
        self.assertEqual(range_data["count"], 2)
        thought_data = json.loads(parsed[8]["result"]["content"][0]["text"])
        self.assertEqual(thought_data["status"], "captured")
        pref_data = json.loads(parsed[9]["result"]["content"][0]["text"])
        self.assertEqual(pref_data["status"], "updated")
        self.assertEqual(parsed[10]["result"], {})

        # Clean edge machine without .runtime/ must NOT have created .runtime/ or vault/
        self.assertFalse((self.edge_root / ".runtime").exists())
        self.assertFalse((self.edge_root / "vault").exists())

        # Hub audit log recorded http_api calls with caller="edge-win" and ZERO text leakage
        hub_audit = AUDIT.audit_log_path(self.hub_root).read_text(encoding="utf-8")
        for forbidden in (secret_query, secret_thought, secret_pref, READ_TOKEN, INGEST_TOKEN):
            self.assertNotIn(forbidden, hub_audit)
        rows = [json.loads(ln) for ln in hub_audit.splitlines() if ln.strip()]
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(r["module"] == "http_api" and r["caller"] == "edge-win" and r["ok"] for r in rows))

        # Also verify .runtime/hub.toml auto-loading via --remote (without --hub-url or env vars)
        edge_toml = self.base / "edge-toml"
        (edge_toml / ".runtime").mkdir(parents=True)
        (edge_toml / ".runtime" / "hub.toml").write_text(
            f'[hub]\nhub_url = "{self.ro_url}"\nread_token = "{READ_TOKEN}"\n',
            encoding="utf-8",
        )
        toml_reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {"format": "json"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "blocked"}}}),
        ]) + "\n"
        proc_toml = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(edge_toml), "--remote", "--caller", "edge-toml"],
            cwd=str(REPO),
            env=_clean_env(),
            input=toml_reqs,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_toml.returncode, 0, proc_toml.stderr)
        toml_out = [json.loads(ln) for ln in proc_toml.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(toml_out), 2)
        self.assertIn("manifest_one_liner", json.loads(toml_out[0]["result"]["content"][0]["text"]))
        self.assertTrue(toml_out[1]["result"]["isError"])
        self.assertIn("ingest_token", toml_out[1]["result"]["content"][0]["text"])

    def test_remote_mcp_forwards_queries_and_filters_and_validates_locally(self) -> None:
        srv = MCP.SecondBrainMCPServer(
            repo_root=self.edge_root,
            remote=True,
            hub_url=self.ro_url,
            read_token=READ_TOKEN,
            caller="edge-9e",
            err_stream=io.StringIO(),
        )
        # Invalid params rejected locally with -32602
        for bad_args in (
            {"queries": ["a", "b", "c", "d", "e", "f", "g"]},
            {"query": "mcp", "context": 4},
            {"query": "mcp", "date_from": "2026-12-30", "date_to": "2026-12-28"},
        ):
            err = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "sb_recall", "arguments": bad_args},
                }
            )
            assert err is not None
            self.assertEqual(err["error"]["code"], -32602)

        secret_variant = "REMOTE_SYNONYM_SECRET_7766"
        resp = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "sb_recall",
                    "arguments": {
                        "queries": ["stdio MCP", "production cutover", secret_variant],
                        "role": "user",
                        "source": "agy",
                        "date_from": "2026-12-28",
                        "date_to": "2026-12-28",
                        "stream": "dialogue",
                        "context": 1,
                        "mode": "fts",
                    },
                },
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"].get("isError", False))
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["queries_used"], ["stdio MCP", "production cutover", secret_variant])
        self.assertIn("cognition", data["sections"])
        self.assertIn("safeguards", data["sections"])
        mem = data["sections"]["memory_evidence"]
        self.assertEqual(len(mem), 1)
        self.assertEqual(mem[0]["role"], "user")
        self.assertEqual(len(mem[0]["context"]["after"]), 1)

        hub_audit = AUDIT.audit_log_path(self.hub_root).read_text(encoding="utf-8")
        self.assertNotIn(secret_variant, hub_audit)
        rows = [json.loads(ln) for ln in hub_audit.splitlines() if ln.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["module"], "http_api")
        self.assertEqual(rows[0]["cmd"], "recall")
        self.assertEqual(rows[0]["caller"], "edge-9e")


class StreamableHTTPMCPTests(unittest.TestCase):
    """Real ThreadingHTTPServer + urllib integration tests for Phase 9D stateless POST /mcp."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "hub-mcp-http").resolve()
        self.coord = _build_synthetic_repo(self.root)
        audit_path = AUDIT.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()

        self.ro_server = build_server("127.0.0.1", 0, READ_TOKEN, self.root, enable_ingest=False)
        threading.Thread(target=self.ro_server.serve_forever, daemon=True).start()
        self.ro_url = f"http://127.0.0.1:{self.ro_server.server_address[1]}"

        self.rw_server = build_server(
            "127.0.0.1",
            0,
            READ_TOKEN,
            self.root,
            enable_ingest=True,
            ingest_token=INGEST_TOKEN,
        )
        threading.Thread(target=self.rw_server.serve_forever, daemon=True).start()
        self.rw_url = f"http://127.0.0.1:{self.rw_server.server_address[1]}"

    def tearDown(self) -> None:
        self.ro_server.shutdown()
        self.ro_server.server_close()
        self.rw_server.shutdown()
        self.rw_server.server_close()
        self.tmp.cleanup()

    def test_mcp_http_auth_origin_methods_body_limits_and_jsonrpc_errors(self) -> None:
        ping_req = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

        # 1. Origin header blocked with 403 forbidden_origin (DNS Rebinding guard)
        for method in ("POST", "GET", "DELETE"):
            status, hdrs, raw = _http_raw(
                self.ro_url + "/mcp",
                method=method,
                token=READ_TOKEN,
                body=ping_req if method == "POST" else None,
                headers={"Origin": "https://evil.example.invalid"},
            )
            self.assertEqual(status, 403, f"expected 403 for {method} /mcp with Origin")
            self.assertEqual(json.loads(raw.decode("utf-8")), {"error": "forbidden_origin"})
            self.assertEqual(hdrs.get("cache-control"), "no-store")

        # 2. Missing, wrong, or ingest_token used as Bearer -> 401 unauthorized
        for method in ("POST", "GET", "DELETE"):
            for bad_tok in (None, "wrong-token", INGEST_TOKEN):
                status, _hdrs, raw = _http_raw(
                    self.rw_url + "/mcp",
                    method=method,
                    token=bad_tok,
                    body=ping_req if method == "POST" else None,
                )
                self.assertEqual(status, 401, f"expected 401 for {method} /mcp token={bad_tok!r}")
                self.assertEqual(json.loads(raw.decode("utf-8")), {"error": "unauthorized"})

        # 3. GET / DELETE / PUT / PATCH /mcp -> 405 + Allow: POST (while other paths stay 405 read_only)
        for method in ("GET", "DELETE", "PUT", "PATCH"):
            status, hdrs, raw = _http_raw(self.ro_url + "/mcp", method=method, token=READ_TOKEN)
            self.assertEqual(status, 405, f"expected 405 for {method} /mcp")
            self.assertEqual(hdrs.get("allow"), "POST")
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            parsed = json.loads(raw.decode("utf-8"))
            self.assertEqual(parsed["error"], "method_not_allowed")
            self.assertIn("POST", parsed["detail"])

        code_other, other_body = _http_json(self.ro_url + "/v1/brief", method="DELETE", token=READ_TOKEN)
        self.assertEqual(code_other, 405)
        self.assertEqual(other_body, {"error": "read_only"})

        # 4. Empty body -> 400; oversized body -> 413; malformed JSON -> 400 -32700; non-dict -> 400 -32600
        code, body = _http_json(self.ro_url + "/mcp", method="POST", token=READ_TOKEN, raw_body=b"")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "empty body")

        huge = ("x" * (MAX_MCP_BYTES + 64)).encode("utf-8")
        code, body = _http_json(self.ro_url + "/mcp", method="POST", token=READ_TOKEN, raw_body=huge)
        self.assertEqual(code, 413)
        self.assertEqual(body["max_bytes"], MAX_MCP_BYTES)

        code, body = _http_json(self.ro_url + "/mcp", method="POST", token=READ_TOKEN, raw_body=b"{not-json")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"]["code"], -32700)

        code, body = _http_json(self.ro_url + "/mcp", method="POST", token=READ_TOKEN, raw_body=b"\xff\xfe")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"]["code"], -32700)

        for non_obj in (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', b'"hello"', b"123"):
            code, body = _http_json(self.ro_url + "/mcp", method="POST", token=READ_TOKEN, raw_body=non_obj)
            self.assertEqual(code, 400, f"expected 400 for {non_obj!r}")
            self.assertEqual(body["error"]["code"], -32600)

        # 5. POST /v1/capture remains 405 read_only on read-only hub even though POST /mcp works
        code_cap, cap_body = _http_json(
            self.ro_url + "/v1/capture",
            method="POST",
            token=INGEST_TOKEN,
            body={"kind": "thought", "text": "blocked"},
        )
        self.assertEqual(code_cap, 405)
        self.assertEqual(cap_body["error"], "read_only")

    def test_mcp_http_full_lifecycle_readonly_and_dual_header_capture(self) -> None:
        secret_query = "MCP_HTTP_QUERY_PRIVATE_112233"
        secret_thought = "MCP_HTTP_THOUGHT_PRIVATE_445566"
        secret_pref = "MCP_HTTP_PREF_PRIVATE_778899"

        captured_err = io.StringIO()
        with mock.patch.object(sys, "stderr", captured_err):
            # --- Read-only hub (enable_ingest=False): full handshake + 4 read tools + capture hard-denied ---
            status, hdrs, raw = _http_raw(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertIn("application/json", hdrs.get("content-type", ""))
            init_resp = json.loads(raw.decode("utf-8"))
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "secondbrain")

            # Notification -> 202 Accepted, empty body, Content-Length: 0, Cache-Control: no-store
            status, hdrs, raw = _http_raw(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            self.assertEqual(status, 202)
            self.assertEqual(raw, b"")
            self.assertEqual(hdrs.get("content-length"), "0")
            self.assertEqual(hdrs.get("cache-control"), "no-store")

            # ping & tools/list
            code, pong = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={"jsonrpc": "2.0", "id": 2, "method": "ping"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(pong["result"], {})

            code, listed = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(
                [t["name"] for t in listed["result"]["tools"]],
                ["sb_brief", "sb_recall", "sb_preflight", "sb_trace", "sb_capture"],
            )

            # 4 read-only tools over real HTTP /mcp
            code, brief_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {}}},
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(code, 200)
            self.assertIn("[Manifest]", brief_resp["result"]["content"][0]["text"])

            code, recall_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "sb_recall", "arguments": {"query": "stdio MCP"}},
                },
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(code, 200)
            self.assertGreater(json.loads(recall_resp["result"]["content"][0]["text"])["total_hits"], 0)

            code, recall_priv = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 51,
                    "method": "tools/call",
                    "params": {"name": "sb_recall", "arguments": {"query": secret_query}},
                },
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(code, 200)
            self.assertFalse(recall_priv["result"].get("isError", False))

            code, pre_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "sb_preflight", "arguments": {"target": "production cutover"}},
                },
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(code, 200)
            self.assertGreater(json.loads(pre_resp["result"]["content"][0]["text"])["total_hits"], 0)

            code, trace_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_trace",
                        "arguments": {
                            "mode": "range",
                            "date": "2026-12-28",
                            "start": "10:00",
                            "end": "10:30",
                            "limit": 1,
                        },
                    },
                },
                headers={"X-SecondBrain-Caller": "edge-ro-http"},
            )
            self.assertEqual(code, 200)
            traced = json.loads(trace_resp["result"]["content"][0]["text"])
            self.assertEqual(traced["count"], 1)
            self.assertTrue(traced["truncated"])

            # Invalid sb_capture params still return JSON-RPC -32602 even on read-only hub
            code, bad_cap = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "sb_capture", "arguments": {"kind": "principle", "text": "forbidden"}},
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(bad_cap["error"]["code"], -32602)

            # Valid sb_capture on read-only hub is denied even if X-SecondBrain-Ingest-Token is sent
            code, denied_ro = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "must not write"}},
                },
                headers={"X-SecondBrain-Ingest-Token": INGEST_TOKEN},
            )
            self.assertEqual(code, 200)
            self.assertTrue(denied_ro["result"]["isError"])
            denied_msg = denied_ro["result"]["content"][0]["text"]
            self.assertIn("--enable-ingest", denied_msg)
            self.assertIn("X-SecondBrain-Ingest-Token", denied_msg)

            # --- Read-write hub (enable_ingest=True): missing/wrong X-SecondBrain-Ingest-Token still denied ---
            for req_id, extra_hdrs in (
                (10, {}),
                (11, {"X-SecondBrain-Ingest-Token": "wrong-ingest-token"}),
                (12, {"X-SecondBrain-Ingest-Token": READ_TOKEN}),
            ):
                code, denied_rw = _http_json(
                    self.rw_url + "/mcp",
                    method="POST",
                    token=READ_TOKEN,
                    body={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {
                            "name": "sb_capture",
                            "arguments": {"kind": "pref", "key": "edge.blocked", "value": "no", "source": "edge"},
                        },
                    },
                    headers=extra_hdrs,
                )
                self.assertEqual(code, 200)
                self.assertTrue(denied_rw["result"]["isError"], f"expected isError for headers={extra_hdrs!r}")

            # --- Valid dual headers allow sb_capture(thought & pref) and relativize returned paths ---
            rw_headers = {
                "X-SecondBrain-Ingest-Token": INGEST_TOKEN,
                "X-SecondBrain-Caller": "edge-rw-http",
            }
            code, cap_thought = _http_json(
                self.rw_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_capture",
                        "arguments": {"kind": "thought", "text": secret_thought, "source": "edge-rw-http"},
                    },
                },
                headers=rw_headers,
            )
            self.assertEqual(code, 200)
            self.assertFalse(cap_thought["result"].get("isError", False))
            thought_payload = json.loads(cap_thought["result"]["content"][0]["text"])
            self.assertEqual(thought_payload["status"], "captured")
            self.assertNotIn(str(self.root), str(thought_payload.get("incubator", "")))
            self.assertTrue(str(thought_payload.get("incubator", "")).startswith("vault/"))

            code, cap_pref = _http_json(
                self.rw_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 14,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_capture",
                        "arguments": {
                            "kind": "pref",
                            "key": "edge.streamable_mode",
                            "value": secret_pref,
                            "source": "edge-rw-http",
                        },
                    },
                },
                headers=rw_headers,
            )
            self.assertEqual(code, 200)
            self.assertFalse(cap_pref["result"].get("isError", False))
            pref_payload = json.loads(cap_pref["result"]["content"][0]["text"])
            self.assertEqual(pref_payload["status"], "updated")
            self.assertNotIn(str(self.root), str(pref_payload.get("path", "")))
            self.assertTrue(str(pref_payload.get("path", "")).startswith("vault/"))

        # Verify stderr access logs: only clean POST /mcp <code> lines, zero tokens or private content
        err_log = captured_err.getvalue()
        self.assertIn("POST /mcp 200", err_log)
        self.assertIn("POST /mcp 202", err_log)
        for forbidden in (READ_TOKEN, INGEST_TOKEN, secret_query, secret_thought, secret_pref):
            self.assertNotIn(forbidden, err_log)

        # Verify recall_audit.jsonl: strictly module="mcp_http", 1 row per tools/call, zero privacy leaks
        raw_audit = AUDIT.audit_log_path(self.root).read_text(encoding="utf-8")
        for forbidden in (READ_TOKEN, INGEST_TOKEN, secret_query, secret_thought, secret_pref, "edge.streamable_mode"):
            self.assertNotIn(forbidden, raw_audit)
        rows = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
        # 5 read calls + 1 invalid_params + 1 ro denied + 3 rw denied + 2 rw ok = 12 tools/call rows
        self.assertEqual(len(rows), 12)
        self.assertTrue(all(r["module"] == "mcp_http" for r in rows))
        self.assertEqual(rows[-2]["cmd"], "sb_capture")
        self.assertEqual(rows[-2]["caller"], "edge-rw-http")
        self.assertTrue(rows[-2]["ok"])
        self.assertEqual(rows[-1]["cmd"], "sb_capture")
        self.assertTrue(rows[-1]["ok"])

    def test_mcp_http_error_sanitization_and_unexpected_500(self) -> None:
        fake_secret = "sk-" + "McpHttpBoomSecretToken99887766"
        fake_phone = "139" + "11223344"

        def tool_boom(*_args, **_kwargs):
            raise RuntimeError(
                f"boom at {self.root} read={READ_TOKEN} ingest={INGEST_TOKEN} sec={fake_secret} tel={fake_phone}"
            )

        captured_err = io.StringIO()
        with mock.patch.object(sys, "stderr", captured_err):
            with mock.patch.object(RS, "preflight", side_effect=tool_boom):
                code, resp = _http_json(
                    self.rw_url + "/mcp",
                    method="POST",
                    token=READ_TOKEN,
                    body={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "sb_preflight", "arguments": {"target": "cutover"}},
                    },
                )
            self.assertEqual(code, 200)
            self.assertTrue(resp["result"]["isError"])
            msg = resp["result"]["content"][0]["text"]
            for forbidden in (str(self.root), READ_TOKEN, INGEST_TOKEN, fake_secret, fake_phone):
                self.assertNotIn(forbidden, msg)
                self.assertNotIn(forbidden, captured_err.getvalue())

            # Unexpected crash outside handle_request returns sanitized 500 internal_server_error
            with mock.patch.object(MCP.SecondBrainMCPServer, "handle_request", side_effect=tool_boom):
                code500, err500 = _http_json(
                    self.rw_url + "/mcp",
                    method="POST",
                    token=READ_TOKEN,
                    body={"jsonrpc": "2.0", "id": 2, "method": "ping"},
                )
            self.assertEqual(code500, 500)
            self.assertEqual(err500, {"error": "internal_server_error"})
            for forbidden in (str(self.root), READ_TOKEN, INGEST_TOKEN, fake_secret, fake_phone):
                self.assertNotIn(forbidden, captured_err.getvalue())

    def test_mcp_http_phase9e_multiquery_filters_validation_and_zero_leak(self) -> None:
        secret_variant = "MCP_HTTP_SYNONYM_SECRET_5544"
        captured_err = io.StringIO()
        with mock.patch.object(sys, "stderr", captured_err):
            code, ok_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 91,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_recall",
                        "arguments": {
                            "queries": ["stdio MCP", "production cutover", secret_variant],
                            "role": "user",
                            "date_from": "2026-12-28",
                            "date_to": "2026-12-28",
                            "context": 1,
                            "mode": "fts",
                        },
                    },
                },
                headers={"X-SecondBrain-Caller": "edge-http-9e"},
            )
            self.assertEqual(code, 200)
            self.assertFalse(ok_resp["result"].get("isError", False))
            parsed = json.loads(ok_resp["result"]["content"][0]["text"])
            self.assertEqual(parsed["queries_used"], ["stdio MCP", "production cutover", secret_variant])
            self.assertIn("cognition", parsed["sections"])
            self.assertIn("safeguards", parsed["sections"])
            mem = parsed["sections"]["memory_evidence"]
            self.assertEqual(len(mem), 1)
            self.assertEqual(mem[0]["role"], "user")
            self.assertEqual(len(mem[0]["context"]["after"]), 1)

            # Invalid params over POST /mcp return JSON-RPC -32602
            code_bad, bad_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 92,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_recall",
                        "arguments": {
                            "queries": ["q1", "q2", "q3", "q4", "q5", "q6", "q7"],
                        },
                    },
                },
                headers={"X-SecondBrain-Caller": "edge-http-9e"},
            )
            self.assertEqual(code_bad, 200)
            self.assertEqual(bad_resp["error"]["code"], -32602)

            # Zero-hit recall over POST /mcp is counted in zero_hit_recalls
            code_zero, zero_resp = _http_json(
                self.ro_url + "/mcp",
                method="POST",
                token=READ_TOKEN,
                body={
                    "jsonrpc": "2.0",
                    "id": 93,
                    "method": "tools/call",
                    "params": {
                        "name": "sb_recall",
                        "arguments": {"query": "NONEXISTENT_ZEBRA_TOKEN_99999", "mode": "fts"},
                    },
                },
                headers={"X-SecondBrain-Caller": "edge-http-9e"},
            )
            self.assertEqual(code_zero, 200)
            self.assertEqual(json.loads(zero_resp["result"]["content"][0]["text"])["total_hits"], 0)

        err_log = captured_err.getvalue()
        self.assertIn("POST /mcp 200", err_log)
        for forbidden in (secret_variant, "NONEXISTENT_ZEBRA_TOKEN_99999", READ_TOKEN):
            self.assertNotIn(forbidden, err_log)

        raw_audit = AUDIT.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn(secret_variant, raw_audit)
        self.assertNotIn("NONEXISTENT_ZEBRA_TOKEN_99999", raw_audit)
        rows = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["module"] == "mcp_http" for r in rows))
        summary = AUDIT.summarize_access(self.root, hours=24, recent_limit=5)
        self.assertEqual(summary["zero_hit_recalls"], 1)


class BilingualDocsSymmetryTests(unittest.TestCase):
    def test_check_bilingual_docs_symmetry_passes_live_repo_and_catches_violations(self) -> None:
        self.assertEqual(CB.check_bilingual_docs_symmetry(REPO), [])
        self.assertEqual(CB.check_english_docs_allowlist(REPO), [])

        zh = "\u7b80\u4f53\u4e2d\u6587"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "zh-CN").mkdir(parents=True)
            (root / "docs" / "archive" / "zh-CN").mkdir(parents=True)

            # Minimal valid symmetric repo
            (root / "README.md").write_text(
                f"English | [{zh}](README.zh-CN.md)\n\n# Home\n\nSee [Guide](docs/GUIDE.md).\n",
                encoding="utf-8",
            )
            (root / "README.zh-CN.md").write_text(
                f"[English](README.md) | {zh}\n\n# \u9996\u9875\n",
                encoding="utf-8",
            )
            (root / "docs" / "README.md").write_text(
                f"English | [{zh}](zh-CN/README.md)\n\n| Doc | ZH |\n| --- | --- |\n"
                f"| [GUIDE.md](GUIDE.md) | [{zh}](zh-CN/GUIDE.md) |\n",
                encoding="utf-8",
            )
            (root / "docs" / "zh-CN" / "README.md").write_text(
                f"[English](../README.md) | {zh}\n\n# \u7d22\u5f15\n",
                encoding="utf-8",
            )
            (root / "docs" / "GUIDE.md").write_text(
                f"English | [{zh}](zh-CN/GUIDE.md)\n\n# Guide\n",
                encoding="utf-8",
            )
            (root / "docs" / "zh-CN" / "GUIDE.md").write_text(
                f"[English](../GUIDE.md) | {zh}\n\n# \u6307\u5357\n",
                encoding="utf-8",
            )
            (root / "docs" / "archive" / "OLD.md").write_text(
                f"English | [{zh}](zh-CN/OLD.md)\n\n# Old\n",
                encoding="utf-8",
            )
            (root / "docs" / "archive" / "zh-CN" / "OLD.md").write_text(
                f"[English](../OLD.md) | {zh}\n\n# \u5f52\u6863\n",
                encoding="utf-8",
            )
            self.assertEqual(CB.check_bilingual_docs_symmetry(root), [])

            # 1. Orphan Chinese doc under docs/zh-CN/ must fail
            orphan_zh = root / "docs" / "zh-CN" / "ORPHAN.md"
            orphan_zh.write_text(f"[English](../ORPHAN.md) | {zh}\n\n# \u5b64\u513f\n", encoding="utf-8")
            errs = CB.check_bilingual_docs_symmetry(root)
            self.assertTrue(any("docs/zh-CN/ORPHAN.md" in e for e in errs), errs)
            orphan_zh.unlink()

            # 2. Orphan English archive doc must fail
            orphan_arch = root / "docs" / "archive" / "ORPHAN_ARCH.md"
            orphan_arch.write_text(f"English | [{zh}](zh-CN/ORPHAN_ARCH.md)\n\n# Arch\n", encoding="utf-8")
            errs = CB.check_bilingual_docs_symmetry(root)
            self.assertTrue(any("docs/archive/ORPHAN_ARCH.md" in e for e in errs), errs)
            orphan_arch.unlink()

            # 3. Missing language toggle header on line 1 must fail
            (root / "docs" / "GUIDE.md").write_text("# Guide without header\n", encoding="utf-8")
            errs = CB.check_bilingual_docs_symmetry(root)
            self.assertTrue(any("bilingual header" in e and "docs/GUIDE.md" in e for e in errs), errs)

            # 4. Stray zh-CN/ body link in an English doc must fail
            (root / "docs" / "GUIDE.md").write_text(
                f"English | [{zh}](zh-CN/GUIDE.md)\n\nSee [Old](zh-CN/GUIDE.md).\n",
                encoding="utf-8",
            )
            errs = CB.check_bilingual_docs_symmetry(root)
            self.assertTrue(any("must not route readers to Chinese doc" in e for e in errs), errs)

            # 5. Non-toggle zh-CN/ link in docs/README.md must also fail
            (root / "docs" / "GUIDE.md").write_text(
                f"English | [{zh}](zh-CN/GUIDE.md)\n\n# Guide\n",
                encoding="utf-8",
            )
            (root / "docs" / "README.md").write_text(
                f"English | [{zh}](zh-CN/README.md)\n\nSee [GUIDE.md](zh-CN/GUIDE.md).\n",
                encoding="utf-8",
            )
            errs = CB.check_bilingual_docs_symmetry(root)
            self.assertTrue(any("docs/README.md" in e and "zh-CN/GUIDE.md" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
