#!/usr/bin/env python3
"""Unit & subprocess integration tests for Phase 9B:
  - lever_secondbrain.mcp.server (pure-stdlib JSON-RPC 2.0 stdio MCP server)
  - scripts/hook_session_start.py (strictly read-only SessionStart hook)
  - templates/plugins/ (zero-dependency plugin & signpost rule templates)

All fixtures are synthetic and fully anonymized.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lever_secondbrain
from lever_secondbrain.capture import writer as W
from lever_secondbrain.capture.adapters.base import CaptureEntry
from lever_secondbrain.knowledge import governance as KG
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.mcp import server as MCP
from lever_secondbrain.recall import service as RS
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.safeguards import store as SS
from lever_secondbrain.state import fts as F
from lever_secondbrain.state import prefs as PREFS

REPO = Path(__file__).resolve().parents[2]
HOOK_SCRIPT = REPO / "scripts" / "hook_session_start.py"
PLUGINS_DIR = REPO / "templates" / "plugins"


def _build_synthetic_repo(root: Path, *, chinese: bool = False) -> str:
    """Create a minimal synthetic SecondBrain checkout and return one memory coordinate."""
    (root / "lever_secondbrain").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "lever_secondbrain" / "paths.toml", root / "lever_secondbrain" / "paths.toml")
    (root / ".runtime" / "state").mkdir(parents=True, exist_ok=True)
    if chinese:
        shutil.copy2(REPO / "templates" / "paths.zh-CN.toml", root / ".runtime" / "paths.local.toml")

    p_dir = root / "vault" / ("00-原则层" if chinese else "00-principles")
    sub_dir = p_dir / ("细分原则" if chinese else "sub-principles")
    sub_dir.mkdir(parents=True, exist_ok=True)
    (p_dir / ("00-个人总原则.md" if chinese else "00-personal-principles.md")).write_text(
        "# Principles\n\n- Verify backup checksums before production cutover.\n",
        encoding="utf-8",
    )
    (sub_dir / "deploy.md").write_text(
        "# Deployment Sub-Principle\n\nAlways run preflight redline checks before production release.\n",
        encoding="utf-8",
    )

    # 01-memory entries (use runner's local timezone so naive local range queries match on any host TZ)
    tz = dt.datetime.now().astimezone().tzinfo
    res = W.append_entry(
        CaptureEntry(
            timestamp=dt.datetime(2026, 12, 28, 10, 15, 30, tzinfo=tz),
            source="agy",
            role="user",
            content="We decided to adopt stdio MCP for one-hop SecondBrain recall.",
            kind="dialogue",
            session="sess-phase9b-01",
        ),
        repo_root=root,
    )
    coord = res.coordinate
    W.append_entry(
        CaptureEntry(
            timestamp=dt.datetime(2026, 12, 28, 10, 16, 5, tzinfo=tz),
            source="agy",
            role="assistant",
            content="Confirmed: stdio MCP maps directly to the 5 semantic primitives.",
            kind="dialogue",
            session="sess-phase9b-01",
        ),
        repo_root=root,
    )

    # Cognition formal page (pinned & confirmed)
    KS.init_layout(repo_root=root)
    kdir = KS.knowledge_dir(root)
    lang = KS.detect_lang(kdir)
    fdir = KS.formal_dir(kdir, lang)
    page = fdir / "stdio-mcp-design.md"
    page_meta = {
        "authority": "confirmed",
        "pinned": True,
        "sources": [coord],
        "topics": ["architecture", "mcp"],
    }
    page_body = (
        "# Stdio MCP Design\n\n"
        "**Core judgment**: Keep MCP thin and pure-stdlib over the recall facade.\n\n"
        "## Premises\n\nZero external dependencies simplify cross-host plugin deployment.\n\n"
        "## Boundary\n\nNever expose one-way-door mutations via MCP.\n"
    )
    page.write_text(KS.render_page(page_meta, page_body), encoding="utf-8")
    KG.sync_pinned_brief(repo_root=root)

    # Safeguards checklist & ledger
    SS.init(repo_root=root)
    SS.checklist_add(
        "Check backup manifest before production cutover",
        why="Prevent unverified release cutover",
        date="2026-12-28",
        repo_root=root,
    )
    SS.record(
        fact="Forgot to verify stdout JSON purity during MCP test",
        cause="Stray debug print went to stdout",
        target="script",
        title="Production cutover stdout purity check",
        date="2026-12-28",
        repo_root=root,
    )

    # Live preference
    PREFS.set_pref(
        "workflow.reply_style",
        "concise direct answers",
        source="test-setup",
        repo_root=root,
    )

    # Timeline file
    sdir = root / "vault" / ("02-上层空间/事实与状态" if chinese else "02-spaces/state")
    tdir = sdir / ("时间轴" if chinese else "timeline")
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "2026.md").write_text(
        "# 2026 Timeline\n\n## 2026-12\n\n### 2026-W53\n\n"
        f"- 2026-12-28 [major] [#architecture] Shipped Phase 9B stdio MCP server · `{coord}`\n",
        encoding="utf-8",
    )

    # Build FTS5 + upper FTS indexes
    F.index_memory(repo_root=root)
    RS.index(repo_root=root)
    return coord


class MCPServerUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "sb-repo").resolve()
        self.coord = _build_synthetic_repo(self.root)
        # Clear any audit records written during fixture setup
        audit_path = AUDIT.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()
        self.server = MCP.SecondBrainMCPServer(
            repo_root=self.root,
            caller="unit-mcp",
            err_stream=io.StringIO(),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_handshake_ping_tools_list_and_notification(self) -> None:
        init = self.server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init is not None
        self.assertEqual(init["id"], 1)
        self.assertEqual(init["result"]["protocolVersion"], MCP.PROTOCOL_VERSION)
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init["result"]["capabilities"], {"tools": {}})
        self.assertEqual(
            init["result"]["serverInfo"],
            {"name": "secondbrain", "version": lever_secondbrain.__version__},
        )

        # Dual protocol version negotiation: explicit 2025-03-26, 2024-11-05, and fallback for unknown versions
        init_2025 = self.server.handle_request(
            {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        )
        assert init_2025 is not None
        self.assertEqual(init_2025["result"]["protocolVersion"], "2025-03-26")

        init_2024 = self.server.handle_request(
            {"jsonrpc": "2.0", "id": 11, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        )
        assert init_2024 is not None
        self.assertEqual(init_2024["result"]["protocolVersion"], "2024-11-05")

        init_unknown = self.server.handle_request(
            {"jsonrpc": "2.0", "id": 12, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}}
        )
        assert init_unknown is not None
        self.assertEqual(init_unknown["result"]["protocolVersion"], MCP.PROTOCOL_VERSION)

        # Notification must return None (no frame written)
        notif = self.server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(notif)

        pong = self.server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert pong is not None
        self.assertEqual(pong["result"], {})

        listed = self.server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert listed is not None
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(
            tool_names,
            ["sb_brief", "sb_recall", "sb_preflight", "sb_trace", "sb_capture"],
        )
        for tool in listed["result"]["tools"]:
            self.assertIn("inputSchema", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_jsonrpc_standard_error_codes(self) -> None:
        # -32700 Parse error
        parse_err = self.server.handle_line("{bad json")
        assert parse_err is not None
        self.assertEqual(parse_err["error"]["code"], -32700)
        self.assertIsNone(parse_err["id"])

        # -32600 Invalid Request
        for bad_req in (
            [1, 2, 3],
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
        ):
            resp = self.server.handle_request(bad_req)
            assert resp is not None
            self.assertEqual(resp["error"]["code"], -32600)

        # -32601 Method not found
        nf = self.server.handle_request({"jsonrpc": "2.0", "id": 10, "method": "resources/list"})
        assert nf is not None
        self.assertEqual(nf["error"]["code"], -32601)

        # -32602 Unknown tool & invalid params
        for bad_params in (
            "not-a-dict",
            {"name": "sb_delete_everything", "arguments": {}},
            {"name": "sb_recall", "arguments": "not-a-dict"},
            {"name": "sb_recall", "arguments": {}},
            {"name": "sb_recall", "arguments": {"query": "mcp", "mode": "bogus"}},
            {"name": "sb_brief", "arguments": {"format": "xml"}},
            {"name": "sb_preflight", "arguments": {}},
            {"name": "sb_trace", "arguments": {"mode": "unknown"}},
            {"name": "sb_trace", "arguments": {"mode": "get"}},
            {"name": "sb_trace", "arguments": {"mode": "session"}},
            {"name": "sb_trace", "arguments": {"mode": "range", "start": "2026-12-28 00:00"}},
            {"name": "sb_trace", "arguments": {"mode": "date"}},
            {"name": "sb_capture", "arguments": {"kind": "principle", "text": "overwrite"}},
            {"name": "sb_capture", "arguments": {"kind": "confirm", "text": "promote"}},
            {"name": "sb_capture", "arguments": {"kind": "thought"}},
            {"name": "sb_capture", "arguments": {"kind": "pref", "key": "a.b", "value": "x"}},
        ):
            resp = self.server.handle_request(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": bad_params}
            )
            assert resp is not None
            self.assertEqual(resp["error"]["code"], -32602, f"expected -32602 for {bad_params!r}")

    def test_five_tools_happy_paths_and_capture_write_guard(self) -> None:
        # 1. sb_brief (text + json)
        r_brief = self.server.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {}}}
        )
        assert r_brief is not None
        text_brief = r_brief["result"]["content"][0]["text"]
        self.assertIn("[Manifest]", text_brief)
        self.assertIn("workflow.reply_style", text_brief)
        self.assertIn("stdio-mcp-design", text_brief)

        r_brief_json = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "sb_brief", "arguments": {"format": "json", "topic": "mcp"}},
            }
        )
        assert r_brief_json is not None
        parsed_brief = json.loads(r_brief_json["result"]["content"][0]["text"])
        self.assertIn("manifest_one_liner", parsed_brief)
        self.assertIn("scoped", parsed_brief)

        # 2. sb_recall
        r_recall = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "sb_recall", "arguments": {"query": "stdio MCP"}},
            }
        )
        assert r_recall is not None
        parsed_recall = json.loads(r_recall["result"]["content"][0]["text"])
        self.assertGreater(parsed_recall["total_hits"], 0)
        self.assertIn("cognition", parsed_recall["sections"])
        self.assertIn("memory_evidence", parsed_recall["sections"])

        # 3. sb_preflight
        r_pre = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "sb_preflight", "arguments": {"target": "production cutover"}},
            }
        )
        assert r_pre is not None
        parsed_pre = json.loads(r_pre["result"]["content"][0]["text"])
        self.assertGreater(parsed_pre["total_hits"], 0)
        self.assertTrue(parsed_pre["checklist_hits"] or parsed_pre["principle_hits"])

        # 4. sb_trace (get, session, range, date, timeline)
        r_get = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "sb_trace", "arguments": {"mode": "get", "coordinate": self.coord}},
            }
        )
        assert r_get is not None
        parsed_get = json.loads(r_get["result"]["content"][0]["text"])
        self.assertTrue(parsed_get["found"])
        self.assertEqual(parsed_get["entry"]["coordinate"], self.coord)

        r_sess = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "sb_trace",
                    "arguments": {"mode": "session", "session_id": "sess-phase9b-01", "role": "user,assistant"},
                },
            }
        )
        assert r_sess is not None
        self.assertEqual(json.loads(r_sess["result"]["content"][0]["text"])["count"], 2)

        r_range = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 60,
                "method": "tools/call",
                "params": {
                    "name": "sb_trace",
                    "arguments": {
                        "mode": "range",
                        "date": "2026-12-28",
                        "start": "10:00",
                        "end": "10:30",
                        "group_by_session": True,
                    },
                },
            }
        )
        assert r_range is not None
        parsed_range = json.loads(r_range["result"]["content"][0]["text"])
        self.assertTrue(parsed_range["grouped"])
        self.assertEqual(parsed_range["count"], 2)

        r_date = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 61,
                "method": "tools/call",
                "params": {
                    "name": "sb_trace",
                    "arguments": {"mode": "date", "date": "2026-12-28", "role": "user"},
                },
            }
        )
        assert r_date is not None
        self.assertEqual(json.loads(r_date["result"]["content"][0]["text"])["count"], 1)

        r_tl = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "sb_trace",
                    "arguments": {"mode": "timeline", "date_from": "2026-12-01", "date_to": "2026-12-31"},
                },
            }
        )
        assert r_tl is not None
        self.assertEqual(json.loads(r_tl["result"]["content"][0]["text"])["count"], 1)

        # 5. sb_capture (thought by text + thought by coordinate + pref dry_run + pref write + bad key)
        r_thought = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "thought",
                        "text": "Keep session hooks strictly read-only so they never block startup.",
                        "source": "unit-mcp",
                    },
                },
            }
        )
        assert r_thought is not None
        parsed_thought = json.loads(r_thought["result"]["content"][0]["text"])
        self.assertEqual(parsed_thought["status"], "captured")

        r_thought_coord = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 80,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {"kind": "thought", "coordinate": self.coord},
                },
            }
        )
        assert r_thought_coord is not None
        self.assertEqual(json.loads(r_thought_coord["result"]["content"][0]["text"])["status"], "captured")

        r_pref_bad = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 81,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "pref",
                        "key": "INVALID KEY!",
                        "value": "bad",
                        "source": "unit-mcp",
                    },
                },
            }
        )
        assert r_pref_bad is not None
        self.assertTrue(r_pref_bad["result"]["isError"])

        r_pref_dry = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "pref",
                        "key": "editor.default_theme",
                        "value": "high-contrast-dark",
                        "source": "unit-mcp",
                        "dry_run": True,
                    },
                },
            }
        )
        assert r_pref_dry is not None
        self.assertEqual(json.loads(r_pref_dry["result"]["content"][0]["text"])["status"], "dry_run")

        r_pref = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "pref",
                        "key": "editor.default_theme",
                        "value": "high-contrast-dark",
                        "source": "unit-mcp",
                        "note": "explicit user choice",
                    },
                },
            }
        )
        assert r_pref is not None
        self.assertEqual(json.loads(r_pref["result"]["content"][0]["text"])["status"], "updated")

    def test_tool_error_is_redacted_and_does_not_crash_server(self) -> None:
        # Construct synthetic secrets dynamically to avoid static secret scanner false positives.
        fake_secret = "sk-" + "UnitTestSyntheticToken9876543210"
        fake_phone = "138" + "12345678"
        (self.root / ".runtime" / "personal-markers.txt").write_text("SECRET_MARKER_TOKEN\n", encoding="utf-8")

        def boom(*_args, **_kwargs):
            raise RuntimeError(
                f"boom at {self.root} with {fake_secret} phone={fake_phone} marker=SECRET_MARKER_TOKEN"
            )

        with mock.patch.object(RS, "preflight", side_effect=boom):
            resp = self.server.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 21,
                    "method": "tools/call",
                    "params": {"name": "sb_preflight", "arguments": {"target": "deploy"}},
                }
            )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        msg = resp["result"]["content"][0]["text"]
        self.assertNotIn(fake_secret, msg)
        self.assertNotIn(fake_phone, msg)
        self.assertNotIn("SECRET_MARKER_TOKEN", msg)
        self.assertNotIn(str(self.root), msg)
        self.assertIn("[redacted]", msg)

        # Sensitive thought capture also returns isError cleanly
        resp2 = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {"kind": "thought", "text": f"my secret is {fake_secret}"},
                },
            }
        )
        assert resp2 is not None
        self.assertTrue(resp2["result"]["isError"])
        self.assertNotIn(fake_secret, resp2["result"]["content"][0]["text"])

        # Server still responds to ping
        pong = self.server.handle_request({"jsonrpc": "2.0", "id": 23, "method": "ping"})
        assert pong is not None
        self.assertEqual(pong["result"], {})

    def test_real_subprocess_stdio_pipe_purity_and_single_audit_no_text_leak(self) -> None:
        secret_query = "UNIQUE_QUERY_DO_NOT_LOG_9911"
        secret_thought = "UNIQUE_THOUGHT_DO_NOT_LOG_8822"
        secret_pref_val = "UNIQUE_PREF_VALUE_DO_NOT_LOG_7733"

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
                "params": {"name": "sb_recall", "arguments": {"query": secret_query}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "sb_preflight", "arguments": {"target": "production cutover"}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {"name": "sb_trace", "arguments": {"mode": "get", "coordinate": self.coord}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": secret_thought}},
            }),
            json.dumps({
                "jsonrpc": "2.0", "id": 8, "method": "tools/call",
                "params": {
                    "name": "sb_capture",
                    "arguments": {
                        "kind": "pref",
                        "key": "mcp.smoke_pref",
                        "value": secret_pref_val,
                        "source": "pipe-test",
                    },
                },
            }),
            "{broken-json-frame",
            json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}),
        ]

        proc = subprocess.run(
            [sys.executable, "-m", "lever_secondbrain.mcp.server", "--root", str(self.root), "--caller", "pipe-test"],
            cwd=str(REPO),
            input="\n".join(requests) + "\n",
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")

        # Every stdout line MUST be valid JSON-RPC 2.0 (10 responses; notification yields none)
        out_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(out_lines), 10)
        parsed = [json.loads(ln) for ln in out_lines]
        self.assertEqual(parsed[0]["id"], 1)
        self.assertEqual(parsed[0]["result"]["serverInfo"]["name"], "secondbrain")
        self.assertEqual(parsed[8]["error"]["code"], -32700)
        self.assertEqual(parsed[9]["id"], 9)
        self.assertEqual(parsed[9]["result"], {})

        # Audit log: strictly 6 records for the 6 tools/call invocations (zero duplicate recall.* rows)
        audit_path = AUDIT.audit_log_path(self.root)
        self.assertTrue(audit_path.is_file())
        raw_audit = audit_path.read_text(encoding="utf-8")
        audit_rows = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
        self.assertEqual(len(audit_rows), 6, f"unexpected duplicate/missing audit rows: {audit_rows}")
        self.assertEqual([r["module"] for r in audit_rows], ["mcp"] * 6)
        self.assertEqual(
            [r["cmd"] for r in audit_rows],
            ["sb_brief", "sb_recall", "sb_preflight", "sb_trace", "sb_capture", "sb_capture"],
        )
        self.assertTrue(all(r["caller"] == "pipe-test" and r["ok"] for r in audit_rows))

        # Zero raw query / thought / pref value leakage in audit log
        for forbidden in (secret_query, secret_thought, secret_pref_val, "mcp.smoke_pref"):
            self.assertNotIn(forbidden, raw_audit)

    def test_sb_recall_phase9e_schema_filters_multiquery_and_validation(self) -> None:
        listed = self.server.handle_request({"jsonrpc": "2.0", "id": 100, "method": "tools/list"})
        assert listed is not None
        recall_def = next(t for t in listed["result"]["tools"] if t["name"] == "sb_recall")
        self.assertIn("queries", recall_def["description"])
        self.assertIn("role='user'", recall_def["description"])
        props = recall_def["inputSchema"]["properties"]
        for key in ("query", "queries", "role", "source", "date_from", "date_to", "stream", "context"):
            self.assertIn(key, props)
        self.assertNotIn("required", recall_def["inputSchema"])

        # Queries-only call (no `query`) + role="user" + context=1
        resp = self.server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "sb_recall",
                    "arguments": {
                        "queries": ["stdio MCP", "production cutover"],
                        "role": "user",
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
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["queries_used"], ["stdio MCP", "production cutover"])
        self.assertIn("cognition", payload["sections"])
        self.assertIn("safeguards", payload["sections"])
        mem = payload["sections"]["memory_evidence"]
        self.assertEqual(len(mem), 1)
        self.assertEqual(mem[0]["role"], "user")
        self.assertEqual(len(mem[0]["context"]["after"]), 1)

        # Invalid params -> JSON-RPC -32602
        for bad_args in (
            {"queries": []},
            {"queries": ["   "]},
            {"queries": "not-a-list"},
            {"queries": ["q1", "q2", "q3", "q4", "q5", "q6", "q7"]},
            {"query": "q1", "queries": ["q2", "q3", "q4", "q5", "q6", "q7"]},
            {"query": "mcp", "date_from": "2026-02-30"},
            {"query": "mcp", "date_from": "2026-12-29", "date_to": "2026-12-28"},
            {"query": "mcp", "context": -1},
            {"query": "mcp", "context": 4},
            {"query": "mcp", "context": True},
        ):
            err = self.server.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 102,
                    "method": "tools/call",
                    "params": {"name": "sb_recall", "arguments": bad_args},
                }
            )
            assert err is not None
            self.assertEqual(err["error"]["code"], -32602, f"expected -32602 for {bad_args!r}")

        # Single metadata-only audit entry for the valid multi-query call, zero query leak
        raw_audit = AUDIT.audit_log_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn("stdio MCP", raw_audit)
        self.assertNotIn("production cutover", raw_audit)
        rows = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
        self.assertEqual(rows[0]["module"], "mcp")
        self.assertEqual(rows[0]["cmd"], "sb_recall")
        self.assertTrue(rows[0]["ok"])


class SessionStartHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = (Path(self.tmp.name) / "hook-repo").resolve()
        _build_synthetic_repo(self.root, chinese=True)
        audit_path = AUDIT.audit_log_path(self.root)
        if audit_path.exists():
            audit_path.unlink()

    def tearDown(self) -> None:
        # Ensure permissions are restored before cleanup
        for p in [self.root / ".runtime" / "state", self.root / ".runtime", self.root / "vault", self.root]:
            if p.exists():
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass
        self.tmp.cleanup()

    def test_hook_plain_json_budget_and_strictly_readonly(self) -> None:
        self.assertTrue(os.access(HOOK_SCRIPT, os.X_OK), "hook_session_start.py must be executable")

        # plain mode
        res_plain = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT), "--root", str(self.root), "--format", "plain"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_plain.returncode, 0, res_plain.stderr)
        self.assertIn("[Manifest]", res_plain.stdout)
        self.assertIn("[Live Preferences]", res_plain.stdout)
        self.assertIn("[Pinned]", res_plain.stdout)
        self.assertLessEqual(len(res_plain.stdout.strip()), 2000)
        # Strictly read-only: must NOT create recall_audit.jsonl
        self.assertFalse(AUDIT.audit_log_path(self.root).exists())

        # json mode
        res_json = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT), "--root", str(self.root), "--format", "json"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        payload = json.loads(res_json.stdout)
        self.assertIn("additionalContext", payload)
        self.assertIn("[Manifest]", payload["additionalContext"])
        self.assertLessEqual(len(payload["additionalContext"]), 2000)

        # Budget truncation test (>2000 chars of preferences)
        for i in range(40):
            PREFS.set_pref(
                f"budget.item_{i:02d}",
                f"preference value payload number {i:02d} " + ("x" * 60),
                source="budget-test",
                repo_root=self.root,
            )
        res_cap = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT), "--root", str(self.root), "--format", "plain"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_cap.returncode, 0)
        out_text = res_cap.stdout.strip()
        self.assertLessEqual(len(out_text), 2000)
        self.assertTrue(out_text.endswith("..."))

    def test_hook_unmounted_missing_root_and_readonly_0555_exit_zero(self) -> None:
        missing_mount = Path(self.tmp.name) / "unmounted-drive"

        # Unmounted path (plain + json)
        res_plain = subprocess.run(
            [
                sys.executable,
                str(HOOK_SCRIPT),
                "--root",
                str(self.root),
                "--require-mount",
                str(missing_mount),
                "--format",
                "plain",
            ],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_plain.returncode, 0)
        self.assertEqual(res_plain.stdout, "")

        res_json = subprocess.run(
            [
                sys.executable,
                str(HOOK_SCRIPT),
                "--root",
                str(self.root),
                "--require-mount",
                str(missing_mount),
                "--format",
                "json",
            ],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_json.returncode, 0)
        self.assertEqual(json.loads(res_json.stdout), {})

        # Missing root
        res_missing = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT), "--root", str(missing_mount), "--format", "json"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(res_missing.returncode, 0)
        self.assertEqual(json.loads(res_missing.stdout), {})

        # Strictly read-only 0555 directory
        targets = [self.root / ".runtime" / "state", self.root / ".runtime", self.root / "vault", self.root]
        try:
            for p in targets:
                os.chmod(p, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
            res_ro = subprocess.run(
                [sys.executable, str(HOOK_SCRIPT), "--root", str(self.root), "--format", "json"],
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=10,
                check=False,
            )
            self.assertEqual(res_ro.returncode, 0, res_ro.stderr)
            payload = json.loads(res_ro.stdout)
            self.assertIn("additionalContext", payload)
            self.assertIn("[Manifest]", payload["additionalContext"])
        finally:
            for p in reversed(targets):
                os.chmod(p, 0o755)


class PluginTemplatesTests(unittest.TestCase):
    def test_all_plugin_template_json_and_signpost_files_valid(self) -> None:
        json_files = [
            PLUGINS_DIR / "agy-secondbrain" / "plugin.json",
            PLUGINS_DIR / "agy-secondbrain" / "mcp_config.json",
            PLUGINS_DIR / "agy-secondbrain" / "hooks.json",
            PLUGINS_DIR / "host-mcp-examples.json",
        ]
        for jf in json_files:
            self.assertTrue(jf.is_file(), f"missing template: {jf}")
            data = json.loads(jf.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)

        mcp_cfg = json.loads((PLUGINS_DIR / "agy-secondbrain" / "mcp_config.json").read_text(encoding="utf-8"))
        sb = mcp_cfg["mcpServers"]["secondbrain"]
        self.assertEqual(sb["command"], "python3")
        self.assertIn("lever_secondbrain.mcp.server", sb["args"])
        self.assertIn("<SECONDBRAIN_REPO>", sb["args"])

        plugin_cfg = json.loads((PLUGINS_DIR / "agy-secondbrain" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin_cfg["name"], "secondbrain")
        self.assertIn("displayName", plugin_cfg)
        self.assertIsInstance(plugin_cfg.get("keywords"), list)

        hooks_cfg = json.loads((PLUGINS_DIR / "agy-secondbrain" / "hooks.json").read_text(encoding="utf-8"))
        cmd = hooks_cfg["secondbrain-session-brief"]["SessionStart"][0]["command"]
        self.assertIn("lever_secondbrain.runtime.hook", cmd)
        self.assertIn("--format agy", cmd)
        self.assertIn("<SECONDBRAIN_REPO>", cmd)

        examples = json.loads((PLUGINS_DIR / "host-mcp-examples.json").read_text(encoding="utf-8"))
        for host in (
            "dsh",
            "codex",
            "claude_code",
            "cursor",
            "workbuddy",
            "mcp_over_ssh",
            "mcp_remote_https",
            "mcp_streamable_http_readonly",
            "mcp_streamable_http_readwrite",
        ):
            self.assertIn(host, examples)
        wb_sb = examples["workbuddy"]["mcpServers"]["secondbrain"]
        self.assertEqual(wb_sb["type"], "stdio")
        self.assertIs(wb_sb["disabled"], False)
        self.assertIn("lever_secondbrain.mcp.server", wb_sb["args"])
        self.assertEqual(wb_sb["env"]["SB_CALLER"], "workbuddy")

        ssh_sb = examples["mcp_over_ssh"]["mcpServers"]["secondbrain"]
        self.assertEqual(ssh_sb["command"], "ssh")
        self.assertIn("<hub-ssh-alias>", ssh_sb["args"])
        self.assertTrue(any("lever_secondbrain.mcp.server" in str(a) for a in ssh_sb["args"]))

        https_sb = examples["mcp_remote_https"]["mcpServers"]["secondbrain"]
        self.assertEqual(https_sb["command"], "python3")
        self.assertIn("--remote", https_sb["args"])
        self.assertIn("--hub-url", https_sb["args"])
        self.assertIn("https://hub.example.invalid", https_sb["args"])
        self.assertIn("SECONDBRAIN_READ_TOKEN", https_sb["env"])

        http_ro = examples["mcp_streamable_http_readonly"]["mcpServers"]["secondbrain"]
        self.assertEqual(http_ro["type"], "streamable-http")
        self.assertEqual(http_ro["url"], "https://hub.example.invalid/mcp")
        self.assertIn("Authorization", http_ro["headers"])
        self.assertNotIn("X-SecondBrain-Ingest-Token", http_ro["headers"])

        http_rw = examples["mcp_streamable_http_readwrite"]["mcpServers"]["secondbrain"]
        self.assertEqual(http_rw["type"], "streamable-http")
        self.assertEqual(http_rw["url"], "https://hub.example.invalid/mcp")
        self.assertIn("Authorization", http_rw["headers"])
        self.assertIn("X-SecondBrain-Ingest-Token", http_rw["headers"])

        relay_dir = REPO / "templates" / "relay"
        for relay_file in (
            "frps.example.toml",
            "frpc.example.toml",
            "Caddyfile.example",
            "nginx-secondbrain.example.conf",
        ):
            rf = relay_dir / relay_file
            self.assertTrue(rf.is_file(), f"missing relay template: {rf}")
            self.assertTrue(rf.read_text(encoding="utf-8").isascii())

        for rel in ("signpost-rule.md", "signpost-rule.zh-CN.md", "agy-secondbrain/README.md"):
            fp = PLUGINS_DIR / rel
            self.assertTrue(fp.is_file(), f"missing doc template: {fp}")

        for sign_name in ("signpost-rule.md", "signpost-rule.zh-CN.md"):
            txt = (PLUGINS_DIR / sign_name).read_text(encoding="utf-8")
            for tool in ("sb_brief", "sb_recall", "sb_preflight", "sb_trace", "sb_capture"):
                self.assertIn(tool, txt)
            self.assertNotIn("Apple Notes", txt)
            self.assertNotIn("\u82f9\u679c\u5907\u5fd8\u5f55", txt)
            self.assertNotIn("[SB: hit", txt)


if __name__ == "__main__":
    unittest.main()
