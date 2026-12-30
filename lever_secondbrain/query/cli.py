#!/usr/bin/env python3
"""Read-only CLI over 01-memory (for local Agents, skills, and thin MCP adapters).

Local mode reads vault/01-memory directly. With --remote <base_url> the same commands
are forwarded to the primary hub's read-only HTTP API (lever_secondbrain/query/server.py).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.config import load_config
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

from .reader import (
    get_by_coordinate,
    get_session,
    group_hits_by_session,
    list_by_date,
    list_by_range,
    list_sessions,
    parse_roles,
    search_memory,
)

ROLE_HELP = (
    "Role filter: 'all' (default), one role (user, assistant, record, note, import), "
    "or a comma-separated list such as user,assistant"
)


def _roles_of(items: object, roles: set[str] | None) -> object:
    """Filter remote JSON results by role when the server does not support --role."""
    if roles is None or not isinstance(items, list):
        return items
    return [item for item in items if isinstance(item, dict) and item.get("role") in roles]


def _remote_get(base_url: str, path: str, params: dict[str, object], token: str | None) -> tuple[int, object]:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = base_url.rstrip("/") + path + (f"?{query}" if query else "")
    req = urllib.request.Request(url, method="GET")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except ValueError:
            body = {"error": exc.reason}
        return exc.code, body


def _remote(args: argparse.Namespace) -> tuple[int, int | None, str | None]:
    token = args.token
    if args.cmd == "date":
        status, body = _remote_get(args.remote, "/v1/query", {
            "date": args.date, "stream": args.stream, "source": args.source, "session": args.session,
        }, token)
    elif args.cmd == "search":
        status, body = _remote_get(args.remote, "/v1/query", {
            "q": args.keyword, "stream": args.stream, "start": args.date_from, "end": args.date_to,
            "limit": args.limit, "source": args.source, "session": args.session,
        }, token)
    elif args.cmd == "get":
        if "#" not in args.coordinate:
            print("coordinate must be '<rel_path>#<entry_id>'", file=sys.stderr)
            return 2, None, "invalid_coordinate"
        rel, eid = args.coordinate.split("#", 1)
        status, body = _remote_get(args.remote, "/v1/entry", {"path": rel, "id": eid}, token)
    elif args.cmd == "session":
        status, body = _remote_get(
            args.remote, "/v1/session/" + urllib.parse.quote(args.session_id, safe=""), {"stream": args.stream}, token
        )
    elif args.cmd == "sessions":
        status, body = _remote_get(args.remote, "/v1/sessions", {
            "date": args.date, "source": args.source, "stream": args.stream,
        }, token)
    else:
        return 2, None, "unsupported_remote_cmd"
    if status == 404:
        print("NOT_FOUND", file=sys.stderr)
        return 1, 0, "not_found"
    if status != 200:
        print(f"REMOTE_ERROR {status}: {json.dumps(body, ensure_ascii=False)}", file=sys.stderr)
        return 1, None, f"http_{status}"
    if isinstance(body, dict) and "results" in body:
        body = body["results"]
    if args.cmd in {"date", "search", "session"}:
        body = _roles_of(body, args.roles_set)
    elif args.cmd == "sessions" and args.roles_set is not None:
        print("warning: --role is applied only to local session listings", file=sys.stderr)
    print(json.dumps(body, ensure_ascii=False, indent=2))
    hits_count: int | None
    if isinstance(body, list):
        hits_count = len(body)
    elif args.cmd == "get" and isinstance(body, dict):
        hits_count = 1
    else:
        hits_count = None
    return 0, hits_count, None


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Read-only query CLI for SecondBrain 01-memory")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--remote", default=None, help="Primary hub read API base URL, e.g. http://127.0.0.1:8765")
    parser.add_argument("--token", default=None, help="Bearer token for --remote (default: config read_token)")
    parser.add_argument("--local", action="store_true", help="Force local read even if a hub_url is configured")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--remote", default=argparse.SUPPRESS, help="Primary hub read API base URL, e.g. http://127.0.0.1:8765")
        p.add_argument("--token", default=argparse.SUPPRESS, help="Bearer token for --remote (default: config read_token)")
        p.add_argument("--local", action="store_true", default=argparse.SUPPRESS, help="Force local read even if a hub_url is configured")

    p_date = sub.add_parser("date", help="List entries on YYYY-MM-DD")
    common(p_date)
    p_date.add_argument("date", help="Date in YYYY-MM-DD format")
    p_date.add_argument("--stream", default=None, help="Optional stream folder filter")
    p_date.add_argument("--source", default=None, help="Optional source filter")
    p_date.add_argument("--session", default=None, help="Optional session filter")
    p_date.add_argument("--role", default=None, help=ROLE_HELP)

    p_range = sub.add_parser("range", help="Slice entries deterministically across a time range (supports cross-midnight)")
    common(p_range)
    p_range.add_argument("--date", default=None, help="Default YYYY-MM-DD when --from/--to use HH:MM")
    p_range.add_argument("--from", dest="start", required=True, help="Start time ('YYYY-MM-DD HH:MM' or 'HH:MM' with --date)")
    p_range.add_argument("--to", dest="end", required=True, help="End time ('YYYY-MM-DD HH:MM' or 'HH:MM' with --date)")
    p_range.add_argument("--stream", default=None, help="Optional stream folder filter")
    p_range.add_argument("--source", default=None, help="Optional source filter")
    p_range.add_argument("--session", default=None, help="Optional session filter")
    p_range.add_argument("--role", default=None, help=ROLE_HELP)
    p_range.add_argument("--group-by-session", action="store_true", help="Group output by session id to separate concurrent windows")

    p_search = sub.add_parser("search", help="Keyword search across all streams")
    common(p_search)
    p_search.add_argument("keyword", help="Search keyword")
    p_search.add_argument("--stream", default=None, help="Optional stream folder filter")
    p_search.add_argument("--from", dest="date_from", default=None, help="Start date YYYY-MM-DD")
    p_search.add_argument("--to", dest="date_to", default=None, help="End date YYYY-MM-DD")
    p_search.add_argument("--limit", type=int, default=20, help="Max hits")
    p_search.add_argument("--source", default=None, help="Optional source filter")
    p_search.add_argument("--session", default=None, help="Optional session filter")
    p_search.add_argument("--role", default=None, help=ROLE_HELP)

    p_get = sub.add_parser("get", help="Fetch exact verbatim entry by coordinate")
    common(p_get)
    p_get.add_argument("coordinate", help="Coordinate '<rel_path>#<entry_id>'")

    p_session = sub.add_parser("session", help="Reconstruct one full session across days, in chronological order")
    common(p_session)
    p_session.add_argument("session_id", help="Session id")
    p_session.add_argument("--stream", default=None, help="Optional stream folder filter")
    p_session.add_argument("--role", default=None, help=ROLE_HELP)

    p_sessions = sub.add_parser("sessions", help="List sessions (optionally for one date and/or source)")
    common(p_sessions)
    p_sessions.add_argument("--date", default=None, help="Date YYYY-MM-DD")
    p_sessions.add_argument("--source", default=None, help="Source filter")
    p_sessions.add_argument("--stream", default=None, help="Optional stream folder filter")
    p_sessions.add_argument("--list-sessions", action="store_true", help="Accepted for readability; listing is the default")
    p_sessions.add_argument("--role", default=None, help=ROLE_HELP)

    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    root = repo_root_of(args.root)
    args.roles_set = None
    if getattr(args, "role", None) is not None:
        try:
            args.roles_set = parse_roles(args.role)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            AUDIT.record_access(
                root,
                module="query",
                cmd=args.cmd,
                mode="local",
                fallback="invalid_role",
                ok=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
            return 2
    cfg = load_config({"hub_url": args.remote, "read_token": args.token}, repo_root=args.root)
    if not args.local and cfg["hub_url"]:
        args.remote = cfg["hub_url"]
        args.token = cfg["read_token"]
        rc, hits_count, fb = _remote(args)
        AUDIT.record_access(
            root,
            module="query",
            cmd=args.cmd,
            hits=hits_count,
            mode="remote",
            fallback=fb,
            ok=(rc == 0),
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return rc

    if args.cmd == "date":
        hits = list_by_date(args.date, stream=args.stream, repo_root=args.root, source=args.source, session=args.session, roles=args.roles_set)
        print(json.dumps([dataclasses.asdict(h) for h in hits], ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="date", hits=len(hits), mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    if args.cmd == "range":
        try:
            hits = list_by_range(
                args.start,
                args.end,
                date=args.date,
                stream=args.stream,
                repo_root=args.root,
                source=args.source,
                session=args.session,
                roles=args.roles_set,
            )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            AUDIT.record_access(
                root, module="query", cmd="range", mode="local", fallback="invalid_range", ok=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
            return 2
        payload = group_hits_by_session(hits) if args.group_by_session else [dataclasses.asdict(h) for h in hits]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="range", hits=len(hits), mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    if args.cmd == "search":
        hits = search_memory(
            args.keyword,
            stream=args.stream,
            date_from=args.date_from,
            date_to=args.date_to,
            limit=args.limit,
            repo_root=args.root,
            source=args.source,
            session=args.session,
            roles=args.roles_set,
        )
        print(json.dumps([dataclasses.asdict(h) for h in hits], ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="search", hits=len(hits), mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    if args.cmd == "get":
        hit = get_by_coordinate(args.coordinate, repo_root=args.root)
        if hit is None:
            print("NOT_FOUND", file=sys.stderr)
            AUDIT.record_access(
                root, module="query", cmd="get", hits=0, mode="local", fallback="not_found", ok=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
            return 1
        print(json.dumps(dataclasses.asdict(hit), ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="get", hits=1, mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    if args.cmd == "session":
        hits = get_session(args.session_id, stream=args.stream, repo_root=args.root, roles=args.roles_set)
        print(json.dumps([dataclasses.asdict(h) for h in hits], ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="session", hits=len(hits), mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    if args.cmd == "sessions":
        items = list_sessions(date=args.date, source=args.source, stream=args.stream, repo_root=args.root, roles=args.roles_set)
        print(json.dumps(items, ensure_ascii=False, indent=2))
        AUDIT.record_access(
            root, module="query", cmd="sessions", hits=len(items), mode="local", ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
