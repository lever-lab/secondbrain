#!/usr/bin/env python3
"""Unified Read & Recall Plane CLI for SecondBrain (stdlib only, Python 3.9+).

  python3 -m lever_secondbrain.recall.cli brief [--domain D] [--topic T] [--text|--json]
  python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers L] [--domain D]
                                            [--role R] [--source S] [--from-date D] [--to-date D]
                                            [--stream S] [--context N] [--limit-per-layer N]
                                            [--memory-limit N] [--mode auto|fts|hindsight|hybrid] [--json]
  python3 -m lever_secondbrain.recall.cli preflight TARGET [--limit N] [--json]
  python3 -m lever_secondbrain.recall.cli trace --mode session|range|date|daily|get|timeline [...] [--json]
  python3 -m lever_secondbrain.recall.cli manifest [--text|--json]
  python3 -m lever_secondbrain.recall.cli index [--reset] [--dry-run] [--status] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

from . import service as S
from . import upper_index as UI


def _add_common_flags(p: argparse.ArgumentParser, *, is_sub: bool) -> None:
    default_none = argparse.SUPPRESS if is_sub else None
    default_false = argparse.SUPPRESS if is_sub else False
    p.add_argument("--root", type=Path, default=default_none, help="Repository root override")
    p.add_argument("--vault", type=Path, default=default_none, help="Vault directory override")
    p.add_argument("--json", action="store_true", dest="as_json", default=default_false, help="Print JSON output")


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        prog="python3 -m lever_secondbrain.recall.cli",
        description="SecondBrain unified read & recall plane CLI",
    )
    _add_common_flags(parser, is_sub=False)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_brief = sub.add_parser("brief", help="Compact session-start or domain/topic orientation brief")
    _add_common_flags(p_brief, is_sub=True)
    p_brief.add_argument("--domain", default=None, help="Optional domain scope")
    p_brief.add_argument("--topic", default=None, help="Optional topic scope")
    p_brief.add_argument("--text", action="store_true", help="Compact text output (default unless --json)")

    p_recall = sub.add_parser("recall", help="Strictly partitioned multi-layer recall across L2 + 01-memory")
    _add_common_flags(p_recall, is_sub=True)
    p_recall.add_argument(
        "query",
        nargs="?",
        default="",
        help="Primary search query (optional when --alt-query/--queries is provided)",
    )
    p_recall.add_argument(
        "--alt-query",
        "--queries",
        dest="alt_queries",
        action="append",
        default=[],
        help="Additional synonym/bilingual query variant (repeatable; combined unique cap: 6)",
    )
    p_recall.add_argument(
        "--layers",
        default=None,
        help="Comma-separated layer filter (e.g. principles,cognition,safeguards,memory_evidence)",
    )
    p_recall.add_argument("--domain", default=None, help="Optional domain filter (upper spaces)")
    p_recall.add_argument("--role", default=None, help="Optional 01-memory role filter (e.g. user, user,note)")
    p_recall.add_argument("--source", default=None, help="Optional 01-memory source filter (e.g. agy, dsh)")
    p_recall.add_argument(
        "--from-date",
        "--date-from",
        dest="date_from",
        default=None,
        help="Optional 01-memory start date inclusive (YYYY-MM-DD)",
    )
    p_recall.add_argument(
        "--to-date",
        "--date-to",
        dest="date_to",
        default=None,
        help="Optional 01-memory end date inclusive (YYYY-MM-DD)",
    )
    p_recall.add_argument("--stream", default=None, help="Optional 01-memory stream filter (e.g. dialogue, note)")
    p_recall.add_argument(
        "--context",
        type=int,
        default=0,
        help="Optional 01-memory adjacent turn context window (0..3, default 0)",
    )
    p_recall.add_argument("--limit-per-layer", type=int, default=5, help="Results per upper layer (default 5)")
    p_recall.add_argument("--memory-limit", type=int, default=5, help="Results for memory_evidence (default 5)")
    p_recall.add_argument(
        "--mode",
        choices=("auto", "fts", "hindsight", "hybrid"),
        default="auto",
        help="01-memory query engine mode (default auto)",
    )

    p_pre = sub.add_parser("preflight", help="Pre-action pitfall & redline check (safeguards + principles)")
    _add_common_flags(p_pre, is_sub=True)
    p_pre.add_argument("target", help="Action, domain, or target topic to check before acting")
    p_pre.add_argument("--limit", type=int, default=8, help="Hits per preflight bucket (default 8)")

    p_trace = sub.add_parser("trace", help="Exact verbatim or chronological traceback")
    _add_common_flags(p_trace, is_sub=True)
    p_trace.add_argument("--mode", required=True, choices=S.TRACE_MODES, help="Traceback mode")
    p_trace.add_argument("--session-id", "--session", dest="session_id", default=None, help="Session ID")
    p_trace.add_argument("--from", dest="start", default=None, help="Start date/time (range or timeline)")
    p_trace.add_argument("--to", dest="end", default=None, help="End date/time (range or timeline)")
    p_trace.add_argument("--date", default=None, help="Date YYYY-MM-DD (date or range default)")
    p_trace.add_argument("--year", default=None, help="Year YYYY (timeline)")
    p_trace.add_argument("--source", default=None, help="Source filter (date/range)")
    p_trace.add_argument("--role", default=None, help="Role filter (session/date/range)")
    p_trace.add_argument("--stream", default=None, help="Stream filter (session/date/range)")
    p_trace.add_argument("--group-by-session", action="store_true", help="Group range or date hits by session")
    p_trace.add_argument(
        "--no-delta",
        dest="include_delta",
        action="store_false",
        default=True,
        help="For mode='daily', omit post-cutoff delta entries",
    )
    p_trace.add_argument("--coordinate", default=None, help="Exact coordinate '<rel_path>#<entry_id>' (get)")
    p_trace.add_argument("--domain", action="append", default=[], help="Domain tag filter (timeline)")
    p_trace.add_argument("--level", choices=("major", "normal", "all"), default="all", help="Timeline level")
    p_trace.add_argument("--with-metrics", action="store_true", help="Overlay record metrics (timeline)")
    p_trace.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional result cap (range/date/daily default to 50, max 500)",
    )

    p_mf = sub.add_parser("manifest", help="Dynamic read-only capability manifest")
    _add_common_flags(p_mf, is_sub=True)
    p_mf.add_argument("--text", action="store_true", help="Print compact one-liner summary")

    p_idx = sub.add_parser("index", help="Build or inspect the lightweight upper-space FTS5 index")
    _add_common_flags(p_idx, is_sub=True)
    p_idx.add_argument("--reset", action="store_true", help="Force full atomic rebuild")
    p_idx.add_argument("--dry-run", action="store_true", help="Scan upper spaces without writing disk")
    p_idx.add_argument("--status", action="store_true", help="Print read-only upper index status")

    args = parser.parse_args(argv)
    root = repo_root_of(getattr(args, "root", None))
    vault = getattr(args, "vault", None)
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.cmd == "brief":
            rep = S.brief(root, vault=vault, domain=args.domain, topic=args.topic)
            if as_json and not args.text:
                _print_json(rep)
            else:
                print(S.format_brief_text(rep))
            return 0

        if args.cmd == "recall":
            rep = S.recall(
                root,
                args.query or "",
                queries=args.alt_queries or None,
                vault=vault,
                layers=args.layers,
                domain=args.domain,
                role=args.role,
                source=args.source,
                date_from=args.date_from,
                date_to=args.date_to,
                stream=args.stream,
                context=args.context,
                limit_per_layer=args.limit_per_layer,
                memory_limit=args.memory_limit,
                mode=args.mode,
            )
            _print_json(rep)
            return 0

        if args.cmd == "preflight":
            rep = S.preflight(root, args.target, vault=vault, limit=args.limit)
            _print_json(rep)
            return 0

        if args.cmd == "trace":
            rep = S.trace(
                root,
                args.mode,
                vault=vault,
                session_id=args.session_id,
                start=args.start,
                end=args.end,
                date=args.date,
                date_from=args.start,
                date_to=args.end,
                year=args.year,
                source=args.source,
                role=args.role,
                stream=args.stream,
                group_by_session=args.group_by_session,
                include_delta=args.include_delta,
                coordinate=args.coordinate,
                domain=args.domain or None,
                level=args.level,
                with_metrics=args.with_metrics,
                limit=args.limit,
            )
            _print_json(rep)
            if args.mode == "get" and not rep.get("found"):
                return 1
            return 0

        if args.cmd == "manifest":
            rep = S.manifest(root, vault=vault)
            if args.text and not as_json:
                print(rep["one_liner"])
            else:
                _print_json(rep)
            return 0

        if args.cmd == "index":
            if args.status:
                rep = UI.status(root, vault=vault)
            else:
                rep = S.index(root, vault=vault, reset=args.reset, dry_run=args.dry_run)
            _print_json(rep)
            return 0
    except (UI.UpperIndexError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
