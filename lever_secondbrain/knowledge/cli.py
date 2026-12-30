
#!/usr/bin/env python3
"""Manual CLI for the Stage 3 cognition and knowledge layer.

  python3 -m lever_secondbrain.knowledge.cli init [--lang zh|en] [--category NAME ...]
  python3 -m lever_secondbrain.knowledge.cli capture [TEXT ...] [--coordinate COORD] [--source LABEL]
  python3 -m lever_secondbrain.knowledge.cli capture-scan [--date YYYY-MM-DD | --days N] [--end YYYY-MM-DD] [--dry-run]
  python3 -m lever_secondbrain.knowledge.cli extract [--end YYYY-MM-DD] [--days 7] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
      [--max-chunk-chars 60000] [--batch-days N] [--resume] [--full-backfill]
      [--workers 1|2] [--dry-run]
  python3 -m lever_secondbrain.knowledge.cli prepare [--end YYYY-MM-DD] [--days 7] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
      --out DIR [--max-chunk-chars 60000] [--full-backfill]
  python3 -m lever_secondbrain.knowledge.cli apply [--end YYYY-MM-DD] [--days 7] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
      --input RESULT.json [--manifest MANIFEST.json] [--executor agent-hosted] [--dry-run]
  python3 -m lever_secondbrain.knowledge.cli remove ID --reason TEXT
  python3 -m lever_secondbrain.knowledge.cli consolidate [--write-moc] [--dry-run] [--json]
  python3 -m lever_secondbrain.knowledge.cli confirm PAGE [--coord COORD] [--date YYYY-MM-DD] [--note TEXT] [--pin]
  python3 -m lever_secondbrain.knowledge.cli supersede PAGE --by TARGET_PAGE --reason TEXT [--date YYYY-MM-DD]
  python3 -m lever_secondbrain.knowledge.cli feedback TARGET --kind helpful|reject_noise|defer --reason TEXT [--coord COORD] [--date YYYY-MM-DD] [--pin]
  python3 -m lever_secondbrain.knowledge.cli unexclude EXCL_ID [--reason TEXT]
  python3 -m lever_secondbrain.knowledge.cli pin PAGE
  python3 -m lever_secondbrain.knowledge.cli unpin PAGE
  python3 -m lever_secondbrain.knowledge.cli list [--authority auto|confirmed|verified|needs_review|superseded] [--pinned] [--include-superseded]
  python3 -m lever_secondbrain.knowledge.cli brief [--out PATH] [--dry-run]
  python3 -m lever_secondbrain.knowledge.cli status

No scheduler is installed; extraction is run manually (weekly by design).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.views.builder import repo_root_of

from lever_secondbrain.runtime.scope import scope_error, window_outside_recent

from .consolidate import consolidate
from .extract import (
    DEFAULT_MAX_CHUNK_CHARS,
    apply_prepared,
    capture_scan,
    extract,
    prepare_extraction,
    remove_item,
    resolve_window,
    status,
)
from .governance import (
    VALID_AUTHORITIES,
    VALID_FEEDBACK_KINDS,
    confirm_page,
    list_cognition,
    record_feedback,
    set_pin,
    supersede_page,
    sync_pinned_brief,
    unexclude_item,
)
from .store import KnowledgeError, capture_thought, init_layout


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio(include_stdin=True)
    parser = argparse.ArgumentParser(description="Stage 3 cognition and knowledge layer")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override (mainly for tests)")
    parser.add_argument("--lang", choices=["zh", "en"], default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override (mainly for tests)")
        p.add_argument("--lang", choices=["zh", "en"], default=argparse.SUPPRESS)

    i = sub.add_parser("init", help="Create the minimal starting layout if missing")
    common(i)
    i.add_argument("--category", action="append", default=[], help="Domain folder to create (repeatable)")

    c = sub.add_parser("capture", help="Place a casually noted thought in the incubator now")
    common(c)
    c.add_argument("text", nargs="*", help="Thought text (omit when using --coordinate, or pass '-' for stdin)")
    c.add_argument("--coordinate", default=None, help="Existing 01-memory coordinate to link instead of writing a note")
    c.add_argument("--source", default="quick-note")

    cs = sub.add_parser("capture-scan", help="Fallback scan of user entries for casual note triggers")
    common(cs)
    cs_group = cs.add_mutually_exclusive_group()
    cs_group.add_argument("--date", default=None, help="Scan one date (YYYY-MM-DD)")
    cs_group.add_argument("--days", type=int, default=None, help="Scan N days ending at --end")
    cs.add_argument("--end", default=None, help="End date for --days (default: today)")
    cs.add_argument("--dry-run", action="store_true", help="Report matches without writing")

    e = sub.add_parser("extract", help="Run the weekly extraction with the quality model tier")
    common(e)
    e.add_argument("--end", default=None, help="Last day of the window (default: today)")
    e.add_argument("--days", type=int, default=7)
    e.add_argument("--from", dest="from_date", default=None, help="First day of the window (YYYY-MM-DD)")
    e.add_argument("--to", dest="to_date", default=None, help="Last day when --from is given (YYYY-MM-DD)")
    e.add_argument("--max-chunk-chars", type=int, default=DEFAULT_MAX_CHUNK_CHARS,
                   help="Maximum total prompt size (system + user) for any single model call")
    e.add_argument("--batch-days", type=int, default=0, help="Process in resumable N-day batches (0 = one window)")
    e.add_argument("--resume", action="store_true", help="Skip already completed/empty batches in the cursor")
    e.add_argument("--full-backfill", action="store_true",
                   help="Allow explicit windows ending before yesterday or spanning more than 7 days")
    e.add_argument("--workers", type=int, default=1,
                   help="Concurrent model calls (default 1; max 2 because upstream endpoints share limits)")
    e.add_argument("--dry-run", action="store_true", help="Report inputs and model tier without calling a model or writing")

    pr = sub.add_parser("prepare", help="Export sanitized chunks, context, and MAP/REDUCE prompts for agent-hosted extraction")
    common(pr)
    pr.add_argument("--end", default=None, help="Last day of the window (default: today)")
    pr.add_argument("--days", type=int, default=7)
    pr.add_argument("--from", dest="from_date", default=None, help="First day of the window (YYYY-MM-DD)")
    pr.add_argument("--to", dest="to_date", default=None, help="Last day when --from is given (YYYY-MM-DD)")
    pr.add_argument("--out", required=True, type=Path, help="Output directory outside tracked repo dirs and vault/")
    pr.add_argument("--max-chunk-chars", type=int, default=DEFAULT_MAX_CHUNK_CHARS,
                    help="Maximum total prompt size (system + user) for any single MAP chunk")
    pr.add_argument("--full-backfill", action="store_true",
                    help="Allow explicit windows ending before yesterday or spanning more than 7 days")

    ap = sub.add_parser("apply", help="Validate and apply an externally produced extraction JSON result")
    common(ap)
    ap.add_argument("--end", default=None, help="Last day of the window (default: today)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--from", dest="from_date", default=None, help="First day of the window (YYYY-MM-DD)")
    ap.add_argument("--to", dest="to_date", default=None, help="Last day when --from is given (YYYY-MM-DD)")
    ap.add_argument("--input", dest="input_path", required=True, type=Path, help="Extraction result JSON file")
    ap.add_argument("--manifest", dest="manifest_path", default=None, type=Path,
                    help="manifest.json produced by prepare (default: sibling of --input)")
    ap.add_argument("--executor", default="agent-hosted", help="Executor label written to jobs_status and cursor")
    ap.add_argument("--dry-run", action="store_true", help="Validate input and report stats without writing")

    r = sub.add_parser("remove", help="Remove an incubator item id or topic page path, recording the reason")
    common(r)
    r.add_argument("id")
    r.add_argument("--reason", required=True)

    co = sub.add_parser(
        "consolidate",
        help="Generate read-only topic index (MOC) and list duplicate/conflict review candidates",
    )
    common(co)
    co.add_argument("--write-moc", action="store_true", help="Write or refresh the read-only topic-index MOC view")
    co.add_argument("--dry-run", action="store_true", help="Preview MOC and candidates without writing any files")
    co.add_argument("--json", action="store_true", help="Output structured JSON report")

    cf = sub.add_parser("confirm", help="Confirm a formal cognition page (auto/needs_review -> confirmed -> verified)")
    common(cf)
    cf.add_argument("page", help="Formal page path ('formal/<name>.md' or '<name>.md')")
    cf.add_argument("--coord", default="", help="Optional 01-memory coordinate supporting this confirmation")
    cf.add_argument("--date", default=None, help="Confirmation date (YYYY-MM-DD, default: today)")
    cf.add_argument("--note", default="", help="Optional confirmation note")
    cf.add_argument("--pin", action="store_true", help="Also pin this page and refresh pinned-brief.md")

    sp = sub.add_parser("supersede", help="Mark a formal cognition page superseded in place (clears pin)")
    common(sp)
    sp.add_argument("page", help="Formal page to supersede")
    sp.add_argument("--by", dest="target_page", required=True, help="Replacement formal page path")
    sp.add_argument("--reason", required=True, help="Reason for superseding")
    sp.add_argument("--date", default=None, help="Supersede date (YYYY-MM-DD, default: today)")

    fb = sub.add_parser("feedback", help="Record structured human feedback (helpful|reject_noise|defer)")
    common(fb)
    fb.add_argument("target", help="Formal page path or hypothesis id")
    fb.add_argument("--kind", choices=list(VALID_FEEDBACK_KINDS), required=True)
    fb.add_argument("--reason", required=True, help="Feedback reason")
    fb.add_argument("--coord", default="", help="Optional 01-memory coordinate")
    fb.add_argument("--date", default=None, help="Feedback date (YYYY-MM-DD, default: today)")
    fb.add_argument("--pin", action="store_true", help="Pin formal page (only valid for helpful on non-superseded)")

    ux = sub.add_parser("unexclude", help="Reversibly deactivate an exclusion id in extraction-feedback.md")
    common(ux)
    ux.add_argument("excl_id", help="Exclusion ID (e.g. ex-20261227-12345678)")
    ux.add_argument("--reason", default="", help="Optional restore reason")

    pn = sub.add_parser("pin", help="Pin a formal cognition page and refresh pinned-brief.md")
    common(pn)
    pn.add_argument("page", help="Formal page path")

    upn = sub.add_parser("unpin", help="Unpin a formal cognition page and refresh pinned-brief.md")
    common(upn)
    upn.add_argument("page", help="Formal page path")

    ls = sub.add_parser("list", help="List formal cognition pages partitioned by authority")
    common(ls)
    ls.add_argument("--authority", choices=list(VALID_AUTHORITIES), default=None)
    ls.add_argument("--pinned", action="store_true", help="Only show pinned pages")
    ls.add_argument("--include-superseded", action="store_true", help="Include superseded pages")

    br = sub.add_parser("brief", help="Compile read-only projection .runtime/state/pinned-brief.md")
    common(br)
    br.add_argument("--out", dest="out_path", type=Path, default=None, help="Output file path override")
    br.add_argument("--dry-run", action="store_true", help="Render brief without writing")

    s = sub.add_parser("status", help="List categories, incubator items, and topic pages")
    common(s)

    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    root = repo_root_of(args.root)
    should_audit = args.cmd in {
        "capture", "list", "brief", "confirm", "supersede", "feedback", "unexclude", "pin", "unpin",
    }
    try:
        if args.cmd == "init":
            out = init_layout(root, args.vault, args.lang, args.category or None)
        elif args.cmd == "capture":
            text = " ".join(args.text)
            if text.strip() == "-":
                text = sys.stdin.read()
            out = capture_thought(text or None, args.coordinate, repo_root=root, vault=args.vault,
                                  lang=args.lang, source=args.source)
        elif args.cmd == "capture-scan":
            out = capture_scan(date=args.date, days=args.days, end=args.end, repo_root=root,
                               vault=args.vault, lang=args.lang, dry_run=args.dry_run)
        elif args.cmd == "extract":
            if not args.full_backfill:
                w_start, w_end = resolve_window(args.end, args.days, args.from_date, args.to_date)
                if window_outside_recent(w_start, w_end):
                    raise KnowledgeError(scope_error("knowledge extract", w_start, w_end))
            out = extract(end=args.end, days=args.days, from_date=args.from_date, to_date=args.to_date,
                          max_chunk_chars=args.max_chunk_chars, batch_days=args.batch_days,
                          resume=args.resume, full_backfill=args.full_backfill, workers=args.workers,
                          repo_root=root, vault=args.vault,
                          lang=args.lang, dry_run=args.dry_run)
            if isinstance(out, dict) and out.get("errors"):
                print(json.dumps(out, ensure_ascii=False, indent=2))
                print("ERROR: knowledge extract stopped with %d failed batch(es); cursor is saved at the "
                      "last successful checkpoint" % len(out.get("errors") or []), file=sys.stderr)
                return 1
        elif args.cmd == "prepare":
            if not args.full_backfill:
                w_start, w_end = resolve_window(args.end, args.days, args.from_date, args.to_date)
                if window_outside_recent(w_start, w_end):
                    raise KnowledgeError(scope_error("knowledge prepare", w_start, w_end))
            out = prepare_extraction(
                end=args.end, days=args.days, from_date=args.from_date, to_date=args.to_date,
                out_dir=args.out, max_chunk_chars=args.max_chunk_chars,
                full_backfill=args.full_backfill, repo_root=root, vault=args.vault, lang=args.lang,
            )
        elif args.cmd == "apply":
            out = apply_prepared(
                end=args.end, days=args.days, from_date=args.from_date, to_date=args.to_date,
                input_path=args.input_path, manifest_path=args.manifest_path, executor=args.executor,
                repo_root=root, vault=args.vault, lang=args.lang, dry_run=args.dry_run,
            )
        elif args.cmd == "remove":
            out = remove_item(args.id, args.reason, repo_root=root, vault=args.vault, lang=args.lang)
        elif args.cmd == "consolidate":
            out = consolidate(
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
                write_moc=args.write_moc,
                dry_run=args.dry_run,
            )
        elif args.cmd == "confirm":
            out = confirm_page(
                args.page,
                coord=args.coord,
                date=args.date,
                note=args.note,
                pin=args.pin,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "supersede":
            out = supersede_page(
                args.page,
                by=args.target_page,
                reason=args.reason,
                date=args.date,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "feedback":
            out = record_feedback(
                args.target,
                kind=args.kind,
                reason=args.reason,
                coord=args.coord,
                date=args.date,
                pin=args.pin,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "unexclude":
            out = unexclude_item(
                args.excl_id,
                reason=args.reason,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "pin":
            out = set_pin(
                args.page,
                pinned=True,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "unpin":
            out = set_pin(
                args.page,
                pinned=False,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "list":
            out = list_cognition(
                authority=args.authority,
                pinned_only=args.pinned,
                include_superseded=args.include_superseded,
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
            )
        elif args.cmd == "brief":
            out = sync_pinned_brief(
                repo_root=root,
                vault=args.vault,
                lang=args.lang,
                out_path=args.out_path,
                dry_run=args.dry_run,
            )
        else:
            out = status(root, args.vault, args.lang)
    except (KnowledgeError, ValueError) as exc:
        if should_audit:
            AUDIT.record_access(
                root,
                module="knowledge",
                cmd=args.cmd,
                fallback=type(exc).__name__,
                ok=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1
    if should_audit:
        audit_mode: str | None = "dry_run" if getattr(args, "dry_run", False) else "local"
        if args.cmd == "capture" and getattr(args, "coordinate", None):
            audit_mode = "coordinate"
        audit_hits: int | None = None
        if isinstance(out, dict):
            if args.cmd == "list":
                counts = out.get("counts")
                if isinstance(counts, dict) and isinstance(counts.get("total"), int):
                    audit_hits = counts["total"]
                elif isinstance(out.get("count"), int):
                    audit_hits = out["count"]
            elif args.cmd == "brief":
                if isinstance(out.get("pinned_total"), int):
                    audit_hits = out["pinned_total"]
                elif isinstance(out.get("pinned_cognition_count"), int):
                    audit_hits = out["pinned_cognition_count"] + int(out.get("pinned_assets_count") or 0)
            else:
                audit_hits = 1
        AUDIT.record_access(
            root,
            module="knowledge",
            cmd=args.cmd,
            hits=audit_hits,
            mode=audit_mode,
            ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
