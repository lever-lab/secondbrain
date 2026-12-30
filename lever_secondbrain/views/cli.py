#!/usr/bin/env python3
"""CLI for the derived 02-spaces/state views and personal timeline engine.

  python3 -m lever_secondbrain.views.cli build --date YYYY-MM-DD [--fact-file PATH ...] [--dry-run] [--lang zh|en]
  python3 -m lever_secondbrain.views.cli timeline [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--year YYYY]
      [--domain TAG ...] [--level major|normal|all] [--with-metrics] [--vault PATH] [--json]
  python3 -m lever_secondbrain.views.cli rollup-milestones [--vault PATH] [--lang zh|en] [--dry-run] [--json]

``build`` uses an external OpenAI-compatible model (configured in `.runtime/models.env` or
`SB_VIEWS_API_BASE` / `SB_VIEWS_API_KEY` / `SB_VIEWS_MODEL`). ``timeline`` and ``rollup-milestones``
are purely deterministic and require no model calls. Secrets are never printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lever_secondbrain.runtime.curated import CuratedError, init_curated_git, promote_to_immutable
from lever_secondbrain.runtime.planes import PlaneViolationError
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.state.live_notes import LiveNoteError

from .builder import ViewsError, build_views, model_label, repo_root_of
from .timeline import (
    TimelineError,
    format_timeline_markdown,
    query_timeline,
    rebuild_milestones,
)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Build and query derived SecondBrain 02-spaces/state views")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="Build or update views and timeline for one date")
    b.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    b.add_argument("--date", required=True, help="Date in YYYY-MM-DD format")
    b.add_argument("--fact-file", action="append", default=[], help="Extra fact file for state calibration (repeatable)")
    b.add_argument("--dry-run", action="store_true", help="Collect inputs and print the plan without calling a model or writing")
    b.add_argument("--lang", choices=["zh", "en"], default=None, help="Output language (default: zh for a localized views folder, else en)")
    b.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override (mainly for tests)")
    b.add_argument("--json", action="store_true", help="Print the report as JSON")

    t = sub.add_parser("timeline", help="Query timeline slices with optional co-axial objective metrics")
    t.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    t.add_argument("--from", dest="date_from", default=None, help="Start date YYYY-MM-DD (inclusive)")
    t.add_argument("--to", dest="date_to", default=None, help="End date YYYY-MM-DD (inclusive)")
    t.add_argument("--year", default=None, help="Filter to a single Gregorian year YYYY")
    t.add_argument("--domain", action="append", default=[], help="Domain tag filter (repeatable; with or without #)")
    t.add_argument("--level", choices=["major", "normal", "all"], default="all", help="Event importance filter")
    t.add_argument("--with-metrics", action="store_true", help="Overlay 01-memory role=record metrics for the window")
    t.add_argument("--lang", choices=["zh", "en"], default=None, help="Output language")
    t.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
    t.add_argument("--json", action="store_true", help="Print structured JSON output")

    r = sub.add_parser("rollup-milestones", help="Deterministically fold [major] events into milestones.md")
    r.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    r.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
    r.add_argument("--lang", choices=["zh", "en"], default=None, help="Output language")
    r.add_argument("--dry-run", action="store_true", help="Scan yearly timelines without writing milestones")
    r.add_argument("--json", action="store_true", help="Print the report as JSON")

    p = sub.add_parser("promote", help="Promote a curated or ephemeral file into append-only 01-memory")
    p.add_argument("path", help="Source file path to promote")
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
    p.add_argument("--stream", default="writing", help="Target 01-memory stream (default: writing)")
    p.add_argument(
        "--post-action",
        choices=["keep", "link", "archive"],
        default="keep",
        help="Post-promotion action on source file (keep, link, or archive)",
    )
    p.add_argument("--reason", default="", help="Optional promotion reason")
    p.add_argument("--dry-run", action="store_true", help="Preview promotion without writing")
    p.add_argument("--json", action="store_true", help="Print the report as JSON")

    g = sub.add_parser("init-curated-git", help="Initialize opt-in standalone Git tracking inside 02-spaces/")
    g.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    g.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
    g.add_argument("--dry-run", action="store_true", help="Preview .gitignore and paths without writing")
    g.add_argument("--json", action="store_true", help="Print the report as JSON")

    args = parser.parse_args(argv)
    root = repo_root_of(args.root)

    if args.cmd == "build":
        try:
            report = build_views(
                args.date,
                repo_root=root,
                vault=args.vault,
                fact_files=args.fact_file,
                lang=args.lang,
                dry_run=args.dry_run,
            )
        except (ViewsError, TimelineError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if not args.dry_run:
            report["model"] = model_label(root)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            mode = "dry-run" if args.dry_run else "build"
            print(
                f"[{mode}] date={report['date']} lang={report['lang']} entries_used={report['entries_used']} "
                f"roles={json.dumps(report['role_counts'], ensure_ascii=False)} cutoff={report['cutoff']}"
            )
            print("fact_files: " + ", ".join(report["fact_files"]))
            for m in report["missing_fact_files"]:
                print(f"warning: fact file not found: {m}", file=sys.stderr)
            for k, v in report["outputs"].items():
                print(f"{k}: {v}")
            if "timeline_events_written" in report:
                print(f"timeline_events_written: {report['timeline_events_written']}")
            if "model" in report:
                print("model: " + report["model"])
            if "hot_memory_lines" in report:
                print(f"hot_memory_lines: {report['hot_memory_lines']}")
        return 0

    if args.cmd == "timeline":
        try:
            result = query_timeline(
                repo_root=root,
                vault=args.vault,
                date_from=args.date_from,
                date_to=args.date_to,
                year=args.year,
                domains=args.domain,
                level=args.level,
                with_metrics=args.with_metrics,
                lang=args.lang,
            )
        except (TimelineError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(format_timeline_markdown(result))
        return 0

    if args.cmd == "rollup-milestones":
        try:
            report = rebuild_milestones(
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
                dry_run=args.dry_run,
            )
        except (TimelineError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            mode = "dry-run" if report["dry_run"] else "rollup"
            print(
                f"[{mode}] lang={report['lang']} years={','.join(report['years_scanned']) or 'none'} "
                f"milestones={report['milestones_count']} written={report['written']} output={report['output']}"
            )
        return 0

    if args.cmd == "promote":
        try:
            report = promote_to_immutable(
                root,
                args.path,
                stream=args.stream,
                post_action=args.post_action,
                reason=args.reason,
                dry_run=args.dry_run,
                vault=args.vault,
            )
        except (CuratedError, LiveNoteError, PlaneViolationError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(
                f"[{report['status']}] stream={report['stream']} post_action={report['post_action']} "
                f"coord={report.get('coordinate') or 'none'} source={report['rel_path']}"
            )
        return 0 if report.get("ok") else 1

    if args.cmd == "init-curated-git":
        try:
            report = init_curated_git(
                root,
                vault=args.vault,
                dry_run=args.dry_run,
            )
        except (CuratedError, PlaneViolationError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(
                f"[{report['status']}] spaces_dir={report['spaces_dir']} gitignore={report['gitignore_path']}"
            )
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
