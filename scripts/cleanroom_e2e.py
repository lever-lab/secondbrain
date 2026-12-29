#!/usr/bin/env python3
"""Cleanroom end-to-end verification matrix for SecondBrain (stdlib only, Python 3.9+).

Runs inside an isolated temporary HOME and clean tracked-file repo copy with zero
author environment variables, testing:
  1. All 6 Tier-1 hosts (workbuddy, dsh, codex, claude_code, agy, qwen) inside a
     path containing spaces and CJK characters:
       init -> discover-summary -> discover --write-config -> tick --with-index ->
       recall index -> integrity init/verify -> health -> --install-mcp --dry-run
       & --apply (on pre-populated host config with unrelated MCP server + .bak) ->
       real stdio MCP subprocess launched from the merged host config executing
       initialize + tools/list + all 5 semantic tools -> recall_audit verification.
  2. Empty-history graceful degradation:
       empty HOME -> discover-summary (empty_local_history) -> --demo -> --clean-demo
       -> real vault/ remains untouched.
  3. Loopback HTTP + stateless Streamable HTTP POST /mcp + --remote stdio MCP proxy
     (with zero local vault/).

Usage:
  python3 scripts/cleanroom_e2e.py [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lever_secondbrain.query.server import build_server
from lever_secondbrain.runtime.init import default_host_config_path
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.runtime.toml_compat import load_toml_file

TIER1_HOSTS: tuple[str, ...] = (
    "workbuddy",
    "dsh",
    "codex",
    "claude_code",
    "agy",
    "qwen",
)
EXPECTED_MCP_TOOLS = ("sb_brief", "sb_recall", "sb_preflight", "sb_trace", "sb_capture")
CLEAN_REPO_DIRS: tuple[str, ...] = ("lever_secondbrain", "scripts", "templates", "skills", "docs")
CLEAN_REPO_FILES: tuple[str, ...] = (
    "README.md",
    "README.zh-CN.md",
    "AGENTS.md",
    "LICENSE",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "pyproject.toml",
)
_ENV_WHITELIST: tuple[str, ...] = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    # Windows runtime essentials
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "NUMBER_OF_PROCESSORS",
)


def _clean_env(home_dir: Path) -> dict[str, str]:
    """Build a hermetic minimal-whitelist subprocess environment with zero author env vars."""
    env: dict[str, str] = {}
    for key in _ENV_WHITELIST:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    env["PYTHONUTF8"] = "1"
    return env


def _copy_clean_repo(src_repo: Path, dst_repo: Path) -> None:
    dst_repo.mkdir(parents=True, exist_ok=True)
    for rel_dir in CLEAN_REPO_DIRS:
        src = src_repo / rel_dir
        if not src.is_dir():
            raise FileNotFoundError(f"missing required cleanroom directory: {src}")
        shutil.copytree(
            src,
            dst_repo / rel_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
        )
    for rel_file in CLEAN_REPO_FILES:
        src = src_repo / rel_file
        if not src.is_file():
            raise FileNotFoundError(f"missing required cleanroom file: {src}")
        shutil.copy2(src, dst_repo / rel_file)


def _run_py(
    repo_dir: Path,
    args: list[str],
    *,
    env: dict[str, str],
) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, *args],
        cwd=str(repo_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _seed_host_logs(host: str, home_dir: Path) -> str:
    """Create realistic synthetic logs for one Tier-1 host in its real default path; return unique marker."""
    marker = f"cleanroom_canary_{host}_sovereign_memory"
    if host == "workbuddy":
        d = home_dir / ".workbuddy" / "projects" / "demo project \u6d4b\u8bd5"
        d.mkdir(parents=True, exist_ok=True)
        sid = "11111111-2222-3333-4444-555566667777"
        (d / f"{sid}.jsonl").write_text(
            _jsonl([
                {
                    "type": "message",
                    "id": "wb-u1",
                    "sessionId": sid,
                    "timestamp": 1798400001000,
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"<user_query>\n{marker}\n</user_query>"}],
                },
                {
                    "type": "message",
                    "id": "wb-a1",
                    "sessionId": sid,
                    "timestamp": 1798400005000,
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "WorkBuddy captured reply."}],
                },
            ]),
            encoding="utf-8",
        )
    elif host == "dsh":
        d = home_dir / ".dsh" / "sessions" / "proj" / "sess-dsh-clean"
        d.mkdir(parents=True, exist_ok=True)
        (d / "session.jsonl").write_text(
            _jsonl([
                {"type": "session", "version": 4, "id": "sess-dsh-clean", "createdAt": 1798400000000, "delegationDepth": 0},
                {
                    "type": "user/message",
                    "seq": 1,
                    "time": 1798400001000,
                    "data": {"id": "d1", "role": "user", "content": [{"type": "text", "text": marker}], "source": {"kind": "user"}},
                },
                {
                    "type": "assistant/message",
                    "seq": 2,
                    "time": 1798400005000,
                    "data": {"message": {"id": "d2", "role": "assistant", "content": [{"type": "text", "text": "DSH reply."}]}},
                },
            ]),
            encoding="utf-8",
        )
    elif host == "codex":
        d = home_dir / ".codex" / "sessions" / "2026" / "12"
        d.mkdir(parents=True, exist_ok=True)
        sid = "0193aaaa-1111-7222-8333-444455556666"
        (d / f"rollout-2026-12-28T10-00-00-{sid}.jsonl").write_text(
            _jsonl([
                {"timestamp": "2026-12-28T02:00:00Z", "type": "session_meta", "payload": {"id": sid}},
                {
                    "timestamp": "2026-12-28T02:00:01Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": marker}]},
                },
                {
                    "timestamp": "2026-12-28T02:00:05Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Codex reply."}]},
                },
            ]),
            encoding="utf-8",
        )
    elif host == "claude_code":
        d = home_dir / ".claude" / "projects" / "demo-slug"
        d.mkdir(parents=True, exist_ok=True)
        (d / "cc-clean-1.jsonl").write_text(
            _jsonl([
                {
                    "type": "user",
                    "uuid": "cc-u1",
                    "sessionId": "cc-clean-1",
                    "timestamp": "2026-12-28T09:00:00Z",
                    "message": {"role": "user", "content": [{"type": "text", "text": marker}]},
                },
                {
                    "type": "assistant",
                    "uuid": "cc-a1",
                    "sessionId": "cc-clean-1",
                    "timestamp": "2026-12-28T09:00:05Z",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "Claude Code reply."}]},
                },
            ]),
            encoding="utf-8",
        )
    elif host == "agy":
        cid = "44444444-1111-4222-8333-444455556666"
        d = home_dir / ".gemini" / "antigravity" / "brain" / cid / ".system_generated" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        (d / "transcript_full.jsonl").write_text(
            _jsonl([
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-12-28T09:00:00Z",
                    "content": f"<USER_REQUEST>\n{marker}\n</USER_REQUEST>",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-12-28T09:00:05Z",
                    "content": "AGY reply.",
                },
            ]),
            encoding="utf-8",
        )
    elif host == "qwen":
        d = home_dir / ".qwen" / "projects" / "demo-qwen"
        d.mkdir(parents=True, exist_ok=True)
        (d / "qwen-clean-1.jsonl").write_text(
            _jsonl([
                {
                    "sessionId": "qwen-clean-1",
                    "uuid": "qw-u1",
                    "timestamp": "2026-12-28T09:00:00Z",
                    "type": "user",
                    "message": {"role": "user", "parts": [{"text": marker}]},
                },
                {
                    "sessionId": "qwen-clean-1",
                    "uuid": "qw-a1",
                    "timestamp": "2026-12-28T09:00:05Z",
                    "type": "assistant",
                    "message": {"role": "model", "parts": [{"text": "Qwen Code reply."}]},
                },
            ]),
            encoding="utf-8",
        )
    else:
        raise ValueError(f"unsupported host: {host}")
    return marker


def _seed_existing_host_config(host: str, home_dir: Path) -> Path:
    cfg_path = default_host_config_path(host, home=home_dir)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if host == "codex":
        cfg_path.write_text(
            '# Existing Codex user settings\n'
            'model = "o3"\n\n'
            '[mcp_servers.existing_other_mcp]\n'
            'command = "echo"\n'
            'args = ["keep-me"]\n',
            encoding="utf-8",
        )
    else:
        cfg_path.write_text(
            json.dumps(
                {
                    "userSetting": "keep-intact",
                    "mcpServers": {
                        "existing_other_mcp": {
                            "command": "echo",
                            "args": ["keep-me"],
                        }
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return cfg_path


def _extract_mcp_launch_spec(host: str, cfg_path: Path) -> tuple[dict[str, Any], list[str]]:
    if host == "codex":
        parsed = load_toml_file(cfg_path)
        assert parsed.get("model") == "o3", "unrelated top-level key lost in Codex TOML merge"
        servers = parsed.get("mcp_servers") or {}
        assert "existing_other_mcp" in servers, "existing_other_mcp was lost in Codex TOML merge"
        assert "secondbrain" in servers, "secondbrain missing in Codex TOML merge"
        return dict(servers["secondbrain"]), sorted(servers.keys())
    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed.get("userSetting") == "keep-intact", "unrelated top-level key lost in JSON merge"
    servers = parsed.get("mcpServers") or {}
    assert "existing_other_mcp" in servers, "existing_other_mcp was lost in JSON merge"
    assert "secondbrain" in servers, "secondbrain missing in JSON merge"
    return dict(servers["secondbrain"]), sorted(servers.keys())


def _run_stdio_mcp_session(
    launch_spec: dict[str, Any],
    *,
    base_env: dict[str, str],
    recall_query: str,
    default_cwd: Path,
) -> dict[str, Any]:
    cmd = [str(launch_spec["command"]), *[str(a) for a in launch_spec["args"]]]
    cwd = str(launch_spec.get("cwd") or default_cwd)
    env = dict(base_env)
    for k, v in (launch_spec.get("env") or {}).items():
        env[str(k)] = str(v)

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "cleanroom", "version": "1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sb_brief", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "sb_recall", "arguments": {"query": recall_query}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "sb_preflight", "arguments": {"target": "architecture"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "sb_trace", "arguments": {"mode": "date", "date": "2026-12-28"}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "pref", "key": "cleanroom.test", "value": "verified", "source": "cleanroom"}}},
    ]
    stdin_payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests)
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        input=stdin_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"MCP subprocess exited {proc.returncode}: {proc.stderr}")
    frames = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {f.get("id"): f for f in frames if "id" in f}
    for req_id in range(1, 8):
        if req_id not in by_id:
            raise AssertionError(f"missing JSON-RPC response id={req_id}; stderr={proc.stderr}")
        if "error" in by_id[req_id]:
            raise AssertionError(f"JSON-RPC error on id={req_id}: {by_id[req_id]['error']}")

    tools = [t["name"] for t in by_id[2]["result"]["tools"]]
    for expected in EXPECTED_MCP_TOOLS:
        if expected not in tools:
            raise AssertionError(f"missing MCP tool {expected} in {tools}")

    for call_id in (3, 4, 5, 6, 7):
        res = by_id[call_id]["result"]
        if res.get("isError"):
            raise AssertionError(f"MCP tool call id={call_id} returned isError: {res}")

    recall_text = by_id[4]["result"]["content"][0]["text"]
    if recall_query not in recall_text:
        raise AssertionError(f"sb_recall did not return captured host marker {recall_query!r}")
    return {"tools": tools, "recall_matched": True, "calls_ok": 5}


def _test_host_cell(host: str, base_tmp: Path) -> dict[str, Any]:
    cell_dir = base_tmp / f"cell {host} \u6d4b\u8bd5"
    home_dir = cell_dir / "home dir"
    repo_dir = cell_dir / "repo \u4e8c\u8111"
    home_dir.mkdir(parents=True, exist_ok=True)
    _copy_clean_repo(REPO_ROOT, repo_dir)
    env = _clean_env(home_dir)

    marker = _seed_host_logs(host, home_dir)
    cfg_path = _seed_existing_host_config(host, home_dir)
    orig_cfg_bytes = cfg_path.read_bytes()

    def must_json(args: list[str], step: str) -> dict[str, Any]:
        rc, out, err = _run_py(repo_dir, args, env=env)
        if rc != 0:
            raise AssertionError(f"[{host}:{step}] exit={rc} stderr={err!r} stdout={out!r}")
        try:
            return json.loads(out)
        except ValueError as exc:
            raise AssertionError(f"[{host}:{step}] non-JSON output: {exc}; stdout={out!r}") from None

    init_rep = must_json(["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--json"], "init")
    assert init_rep.get("core_mode_ready") is True

    disc_sum = must_json(["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--discover-summary", "--json"], "discover-summary")
    assert disc_sum.get("recommended_mode") == "real_log_first_hydrate", disc_sum
    assert disc_sum.get("discovered_count", 0) >= 1, disc_sum

    must_json(["-m", "lever_secondbrain.capture.cli", "--root", str(repo_dir), "discover", "--json"], "discover")
    disc_w = must_json(["-m", "lever_secondbrain.capture.cli", "--root", str(repo_dir), "discover", "--write-config", "--json"], "discover-write")
    assert disc_w.get("config_written") is True, disc_w

    tick_rep = must_json(["-m", "lever_secondbrain.capture.cli", "--root", str(repo_dir), "tick", "--with-index", "--json"], "tick")
    assert tick_rep.get("written", 0) >= 1, tick_rep
    assert (tick_rep.get("fts_index") or {}).get("ran") is True, tick_rep

    must_json(["-m", "lever_secondbrain.recall.cli", "--root", str(repo_dir), "index", "--json"], "recall-index")
    ig_rep = must_json(["-m", "lever_secondbrain.safeguards.cli", "--root", str(repo_dir), "integrity", "init", "--json"], "integrity-init")
    assert ig_rep.get("ok") is True, ig_rep

    health_rep = must_json(["-m", "lever_secondbrain.runtime.health", "--root", str(repo_dir), "--json"], "health-pre")
    assert health_rep.get("status") == "ok", health_rep

    # Dry-run install-mcp must not modify disk or create .bak
    dry_rep = must_json(
        ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--install-mcp", host, "--dry-run", "--json"],
        "install-mcp-dry",
    )
    assert dry_rep.get("dry_run") is True and dry_rep.get("applied") is False
    assert cfg_path.read_bytes() == orig_cfg_bytes, "dry-run mutated host config!"
    bak_path = cfg_path.with_name(cfg_path.name + ".bak")
    assert not bak_path.exists(), "dry-run created .bak!"

    # Apply install-mcp must create .bak and preserve existing_other_mcp
    app_rep = must_json(
        ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--install-mcp", host, "--apply", "--json"],
        "install-mcp-apply",
    )
    assert app_rep.get("applied") is True and app_rep.get("backup_created") is True
    assert bak_path.is_file() and bak_path.read_bytes() == orig_cfg_bytes
    launch_spec, servers_after = _extract_mcp_launch_spec(host, cfg_path)

    mcp_res = _run_stdio_mcp_session(launch_spec, base_env=env, recall_query=marker, default_cwd=repo_dir)

    audit_path = repo_dir / ".runtime" / "logs" / "recall_audit.jsonl"
    assert audit_path.is_file(), "recall_audit.jsonl not written after MCP calls"
    audit_lines = [json.loads(ln) for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(rec.get("module") == "mcp" for rec in audit_lines), "no module=mcp audit records found"

    health_post = must_json(["-m", "lever_secondbrain.runtime.health", "--root", str(repo_dir), "--recent-reads", "10", "--json"], "health-post")
    assert health_post.get("status") == "ok", health_post

    return {
        "host": host,
        "ok": True,
        "written": tick_rep["written"],
        "servers_after": servers_after,
        "mcp_calls_ok": mcp_res["calls_ok"],
        "audit_entries": len(audit_lines),
    }


def _test_empty_history_demo(base_tmp: Path) -> dict[str, Any]:
    cell_dir = base_tmp / "cell empty demo"
    home_dir = cell_dir / "empty-home"
    repo_dir = cell_dir / "repo"
    home_dir.mkdir(parents=True, exist_ok=True)
    _copy_clean_repo(REPO_ROOT, repo_dir)
    env = _clean_env(home_dir)

    rc0, out0, err0 = _run_py(repo_dir, ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--json"], env=env)
    assert rc0 == 0, err0
    rc1, out1, err1 = _run_py(repo_dir, ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--discover-summary", "--json"], env=env)
    assert rc1 == 0, err1
    disc = json.loads(out1)
    assert disc.get("discovered_count") == 0 and disc.get("recommended_mode") == "empty_local_history", disc

    rc2, out2, err2 = _run_py(repo_dir, ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--demo", "--json"], env=env)
    assert rc2 == 0, err2
    demo_rep = json.loads(out2)
    assert demo_rep.get("ok") is True and demo_rep.get("ai_stop_leaked") is False, demo_rep

    real_mem_files = list((repo_dir / "vault" / "01-memory").rglob("*.md"))
    assert real_mem_files == [], f"real vault polluted by --demo: {real_mem_files}"

    rc3, out3, err3 = _run_py(repo_dir, ["-m", "lever_secondbrain.runtime.init", "--root", str(repo_dir), "--clean-demo", "--json"], env=env)
    assert rc3 == 0, err3
    clean_rep = json.loads(out3)
    assert clean_rep.get("removed") is True
    assert not (repo_dir / ".runtime" / "demo-vault").exists()
    return {"ok": True, "recommended_mode": disc["recommended_mode"], "demo_recall_hits": demo_rep["recall_hits"]}


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, (json.loads(raw) if raw.strip().startswith("{") else {"raw": raw})


def _test_remote_and_streamable_http(base_tmp: Path) -> dict[str, Any]:
    cell_dir = base_tmp / "cell remote http"
    hub_home = cell_dir / "hub-home"
    hub_repo = cell_dir / "hub-repo"
    edge_repo = cell_dir / "edge-repo-no-vault"
    hub_home.mkdir(parents=True, exist_ok=True)
    _copy_clean_repo(REPO_ROOT, hub_repo)
    _copy_clean_repo(REPO_ROOT, edge_repo)
    env = _clean_env(hub_home)

    # Seed hub via codex sample
    marker = _seed_host_logs("codex", hub_home)
    for cmd in (
        ["-m", "lever_secondbrain.runtime.init", "--root", str(hub_repo), "--json"],
        ["-m", "lever_secondbrain.capture.cli", "--root", str(hub_repo), "discover", "--write-config", "--json"],
        ["-m", "lever_secondbrain.capture.cli", "--root", str(hub_repo), "tick", "--with-index", "--json"],
        ["-m", "lever_secondbrain.recall.cli", "--root", str(hub_repo), "index", "--json"],
    ):
        rc, _o, err = _run_py(hub_repo, cmd, env=env)
        assert rc == 0, err

    read_token = "cleanroom-read-tok-001"
    ingest_token = "cleanroom-ingest-tok-002"
    srv = build_server(
        host="127.0.0.1",
        port=0,
        token=read_token,
        repo_root=hub_repo,
        enable_ingest=True,
        ingest_token=ingest_token,
    )
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        mcp_url = f"{base_url}/mcp"

        # 1. Origin DNS-rebinding check -> 403
        st_origin, _ = _http_post_json(
            mcp_url,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"Authorization": f"Bearer {read_token}", "Origin": "https://evil.example.invalid"},
        )
        assert st_origin == 403, f"expected 403 for Origin header, got {st_origin}"

        # 2. Stateless Streamable HTTP POST /mcp read & capture
        st_init, body_init = _http_post_json(
            mcp_url,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"Authorization": f"Bearer {read_token}"},
        )
        assert st_init == 200 and "result" in body_init, body_init

        st_rec, body_rec = _http_post_json(
            mcp_url,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "sb_recall", "arguments": {"query": marker}}},
            {"Authorization": f"Bearer {read_token}"},
        )
        assert st_rec == 200 and marker in body_rec["result"]["content"][0]["text"], body_rec

        st_cap_ro, body_cap_ro = _http_post_json(
            mcp_url,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "blocked without ingest token"}}},
            {"Authorization": f"Bearer {read_token}"},
        )
        assert st_cap_ro == 200 and body_cap_ro["result"].get("isError") is True, body_cap_ro

        st_cap_rw, body_cap_rw = _http_post_json(
            mcp_url,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "sb_capture", "arguments": {"kind": "thought", "text": "cleanroom streamable capture"}}},
            {"Authorization": f"Bearer {read_token}", "X-SecondBrain-Ingest-Token": ingest_token},
        )
        assert st_cap_rw == 200 and not body_cap_rw["result"].get("isError"), body_cap_rw

        # 3. --remote stdio MCP proxy running from edge_repo with ZERO local vault/
        assert not (edge_repo / "vault").exists()
        remote_spec = {
            "command": sys.executable,
            "args": ["-m", "lever_secondbrain.mcp.server", "--remote", "--hub-url", base_url, "--caller", "cleanroom-edge"],
            "cwd": str(edge_repo),
            "env": {
                "SECONDBRAIN_READ_TOKEN": read_token,
                "SECONDBRAIN_INGEST_TOKEN": ingest_token,
            },
        }
        remote_res = _run_stdio_mcp_session(remote_spec, base_env=env, recall_query=marker, default_cwd=edge_repo)
        assert not (edge_repo / "vault").exists(), "--remote mode must not create local vault/"
        return {
            "ok": True,
            "streamable_http_origin_blocked": st_origin == 403,
            "streamable_http_ro_capture_blocked": True,
            "streamable_http_rw_capture_ok": True,
            "remote_stdio_calls_ok": remote_res["calls_ok"],
        }
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def run_cleanroom() -> dict[str, Any]:
    t0 = time.perf_counter()
    results: dict[str, Any] = {
        "ok": True,
        "hosts": {},
        "empty_history_demo": None,
        "remote_and_streamable_http": None,
        "errors": [],
    }
    with tempfile.TemporaryDirectory(prefix="sb-cleanroom-") as tmp_str:
        base_tmp = Path(tmp_str).resolve()
        for host in TIER1_HOSTS:
            try:
                results["hosts"][host] = _test_host_cell(host, base_tmp)
            except Exception as exc:  # noqa: BLE001
                results["ok"] = False
                results["hosts"][host] = {"host": host, "ok": False, "error": str(exc)}
                results["errors"].append(f"host:{host}: {exc}")

        try:
            results["empty_history_demo"] = _test_empty_history_demo(base_tmp)
        except Exception as exc:  # noqa: BLE001
            results["ok"] = False
            results["empty_history_demo"] = {"ok": False, "error": str(exc)}
            results["errors"].append(f"empty_history_demo: {exc}")

        try:
            results["remote_and_streamable_http"] = _test_remote_and_streamable_http(base_tmp)
        except Exception as exc:  # noqa: BLE001
            results["ok"] = False
            results["remote_and_streamable_http"] = {"ok": False, "error": str(exc)}
            results["errors"].append(f"remote_and_streamable_http: {exc}")

    results["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return results


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Cleanroom E2E verification matrix for SecondBrain")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = parser.parse_args(argv)

    rep = run_cleanroom()
    if args.as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if rep["ok"] else "FAIL"
        print(f"[cleanroom_e2e] {status} ({rep['elapsed_ms']} ms)")
        for host, item in rep["hosts"].items():
            print(f"  - host:{host:<12} {'PASS' if item.get('ok') else 'FAIL'}")
        print(f"  - empty_demo      {'PASS' if (rep['empty_history_demo'] or {}).get('ok') else 'FAIL'}")
        print(f"  - remote_http_mcp {'PASS' if (rep['remote_and_streamable_http'] or {}).get('ok') else 'FAIL'}")
        for err in rep["errors"]:
            print(f"ERROR: {err}", file=sys.stderr)
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
