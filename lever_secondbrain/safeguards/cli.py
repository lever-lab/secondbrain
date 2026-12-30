#!/usr/bin/env python3
"""Manual CLI for the Stage 4 safeguards and review layer.

  python3 -m lever_secondbrain.safeguards.cli init [--lang zh|en]
  python3 -m lever_secondbrain.safeguards.cli record --fact TEXT --cause TEXT --target architecture|script|skill|prompt
                                         [--title TEXT] [--kind deviation|reminder] [--checklist C-001]
                                         [--failure-class TAG] [--risk low|high|structural]
                                         [--decision] [--date YYYY-MM-DD]
  python3 -m lever_secondbrain.safeguards.cli close ID --evidence TEXT [--enforced-by TARGET] [--graduate|--keep-checklist]
  python3 -m lever_secondbrain.safeguards.cli checklist-add TITLE [--why TEXT] [--ledger S-...]
  python3 -m lever_secondbrain.safeguards.cli checklist-remove ID --reason TEXT
  python3 -m lever_secondbrain.safeguards.cli audit [--date YYYY-MM-DD | --days 7] [--end YYYY-MM-DD]
                                         [--dry-run] [--resume] [--full-backfill] [--workers 1|2]
                                         [--out PATH] [--max-chars N]
  python3 -m lever_secondbrain.safeguards.cli daily-review [--peek]
  python3 -m lever_secondbrain.safeguards.cli monthly-audit [--apply] [--stale-days 30] [--archive-days 90] [--today YYYY-MM-DD]
  python3 -m lever_secondbrain.safeguards.cli integrity init|verify|checkpoint|reseal|status ...
  python3 -m lever_secondbrain.safeguards.cli status

daily-review, monthly-audit, and integrity verify/checkpoint exit 0 when clean and 3 when
something needs attention or tampering/chain corruption is detected.
No scheduler is installed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.views.builder import repo_root_of

from .audit import DEFAULT_BUDGET_CHARS, audit
from .integrity import (
    IntegrityError,
    init_integrity,
    integrity_status,
    reseal_paths,
    verify_integrity,
)
from .promotion import scan_promotions
from .store import (FAILURE_CLASSES, KINDS, RISK_LEVELS, TARGETS, SafeguardError, checklist_add,
                    checklist_remove, close, daily_review, init, monthly_audit, record, status)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Stage 4 safeguards and review layer")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override (mainly for tests)")
    parser.add_argument("--lang", choices=["zh", "en"], default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override (mainly for tests)")
        p.add_argument("--lang", choices=["zh", "en"], default=argparse.SUPPRESS)

    common(sub.add_parser("init", help="Ensure the ledger and live checklist exist; never overwrite"))

    r = sub.add_parser("record", help="Append a deviation or 2nd-reminder entry to the ledger")
    common(r)
    r.add_argument("--fact", required=True)
    r.add_argument("--cause", required=True)
    r.add_argument("--target", required=True, choices=TARGETS)
    r.add_argument("--title", default=None)
    r.add_argument("--kind", default="deviation", choices=KINDS)
    r.add_argument("--checklist", default=None, help="Linked live checklist item id")
    r.add_argument("--decision", action="store_true", help="Entry waits on a user decision (one-way door)")
    r.add_argument("--failure-class", dest="failure_class", default=None, choices=FAILURE_CLASSES,
                   help="Fixed failure_class tag (drives dual-level escalation)")
    r.add_argument("--risk", default=None, choices=RISK_LEVELS,
                   help="Risk level: low (lightweight fix first) or high/structural (class sweep + hard check)")
    r.add_argument("--date", default=None)

    c = sub.add_parser("close", help="Mark a structured ledger entry verified/closed")
    common(c)
    c.add_argument("id")
    c.add_argument("--evidence", required=True, help="Verification evidence, commit, or script reference")
    c.add_argument("--enforced-by", default=None, choices=TARGETS)
    g = c.add_mutually_exclusive_group()
    g.add_argument("--graduate", dest="graduate", action="store_true", default=None,
                   help="Force removing the linked checklist item")
    g.add_argument("--keep-checklist", dest="graduate", action="store_false",
                   help="Keep the linked checklist item even if enforced by a script")
    c.add_argument("--date", default=None)

    a = sub.add_parser("checklist-add", help="Add an active non-scriptable high-risk item")
    common(a)
    a.add_argument("title")
    a.add_argument("--why", default=None)
    a.add_argument("--ledger", default=None)

    d = sub.add_parser("checklist-remove", help="Remove an item from the live checklist")
    common(d)
    d.add_argument("id")
    d.add_argument("--reason", required=True)

    au = sub.add_parser("audit", help="Stage A five-field semantic safeguards audit (quality tier, 0..N)")
    common(au)
    au.add_argument("--date", default=None, help="Single day to audit (YYYY-MM-DD)")
    au.add_argument("--end", default=None, help="Last day of the audit window (default: today)")
    au.add_argument("--days", type=int, default=1, help="Number of days ending at --end")
    au.add_argument("--dry-run", action="store_true", help="Report inputs/model without calling a model or writing")
    au.add_argument("--resume", action="store_true", help="Resume from per-chunk audit checkpoints")
    au.add_argument("--full-backfill", action="store_true",
                    help="Allow explicit windows ending before yesterday or spanning more than 7 days")
    au.add_argument("--workers", type=int, default=1,
                    help="Concurrent model calls (default 1; max 2 because upstream endpoints share limits)")
    au.add_argument("--out", type=Path, default=None, help="Summary JSON output path")
    au.add_argument("--max-chars", type=int, default=DEFAULT_BUDGET_CHARS,
                    help="Maximum entries payload chars per model chunk")

    dr = sub.add_parser("daily-review", help="Quiet daily check for new unclosed deviations or open decisions")
    common(dr)
    dr.add_argument("--peek", action="store_true", help="Do not update the last-review state")

    m = sub.add_parser("monthly-audit", help="Quiet monthly audit (dry-run unless --apply)")
    common(m)
    m.add_argument("--apply", action="store_true", help="Graduate scripted checklist items and archive old closed entries")
    m.add_argument("--stale-days", type=int, default=30)
    m.add_argument("--archive-days", type=int, default=90)
    m.add_argument("--today", default=None)

    pr = sub.add_parser("promote-scan", help="Scan live preferences for deduplicated promotion candidates (append-only)")
    common(pr)
    pr.add_argument("--dry-run", action="store_true", help="Report candidates without appending to queue")

    ig = sub.add_parser("integrity", help="01-memory plaintext prefix SHA-256 tamper-detection chain")
    common(ig)
    ig_sub = ig.add_subparsers(dest="integrity_cmd", required=True)

    ig_init = ig_sub.add_parser("init", help="Create Genesis (seq 0) integrity baseline for 01-memory")
    common(ig_init)
    ig_init.add_argument("--force", action="store_true", help="Overwrite an existing integrity baseline")
    ig_init.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ig_verify = ig_sub.add_parser("verify", help="Strictly read-only verification of 01-memory prefix hashes and chain")
    common(ig_verify)
    ig_verify.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ig_cp = ig_sub.add_parser("checkpoint", help="Verify and advance sealed prefix lengths + new files (fail-closed)")
    common(ig_cp)
    ig_cp.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ig_reseal = ig_sub.add_parser("reseal", help="Explicit one-way-door reseal for named 01-memory path(s)")
    common(ig_reseal)
    ig_reseal.add_argument("--path", dest="paths", action="append", required=True,
                           help="POSIX path relative to 01-memory/ (repeatable)")
    ig_reseal.add_argument("--reason", required=True, help="Audit reason recorded in RESEAL chain event")
    ig_reseal.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ig_status = ig_sub.add_parser("status", help="Lightweight read-only integrity baseline status")
    common(ig_status)
    ig_status.add_argument("--json", action="store_true", help="Print JSON output (default)")

    common(sub.add_parser("status", help="Ledger open/closed counts and active checklist count"))

    args = parser.parse_args(argv)
    root = repo_root_of(args.root)
    kw = {"repo_root": root, "vault": args.vault, "lang": args.lang}
    code = 0
    try:
        if args.cmd == "init":
            out = init(**kw)
        elif args.cmd == "record":
            out = record(args.fact, args.cause, args.target, title=args.title, kind=args.kind,
                         checklist=args.checklist, decision=args.decision,
                         failure_class=args.failure_class, risk=args.risk, date=args.date, **kw)
        elif args.cmd == "close":
            out = close(args.id, args.evidence, enforced_by=args.enforced_by, graduate=args.graduate,
                        date=args.date, **kw)
        elif args.cmd == "checklist-add":
            out = checklist_add(args.title, why=args.why, ledger=args.ledger, **kw)
        elif args.cmd == "checklist-remove":
            out = checklist_remove(args.id, args.reason, **kw)
        elif args.cmd == "audit":
            out = audit(date=args.date, end=args.end, days=args.days, dry_run=args.dry_run,
                        full_backfill=args.full_backfill, resume=args.resume, workers=args.workers,
                        budget_chars=args.max_chars, out=args.out, **kw)
            if isinstance(out, dict) and out.get("errors"):
                print(json.dumps(out, ensure_ascii=False, indent=2))
                print("ERROR: safeguards audit stopped with %d failed chunk(s); cursor is saved at the "
                      "last successful checkpoint" % len(out.get("errors") or []), file=sys.stderr)
                return 1
        elif args.cmd == "daily-review":
            out = daily_review(peek=args.peek, **kw)
            code = 0 if out["quiet"] else 3
        elif args.cmd == "monthly-audit":
            out = monthly_audit(apply=args.apply, stale_days=args.stale_days, archive_days=args.archive_days,
                                today=args.today, **kw)
            code = 0 if out["quiet"] else 3
        elif args.cmd == "promote-scan":
            out = scan_promotions(dry_run=args.dry_run, **kw)
        elif args.cmd == "integrity":
            if args.integrity_cmd == "init":
                out = init_integrity(repo_root=root, vault=args.vault, force=args.force)
            elif args.integrity_cmd == "verify":
                out = verify_integrity(repo_root=root, vault=args.vault, advance=False)
                if not out.get("initialized"):
                    code = 1
                elif not out.get("ok"):
                    code = 3
            elif args.integrity_cmd == "checkpoint":
                out = verify_integrity(repo_root=root, vault=args.vault, advance=True)
                if not out.get("initialized"):
                    code = 1
                elif not out.get("ok"):
                    code = 3
            elif args.integrity_cmd == "reseal":
                out = reseal_paths(root, args.paths, args.reason, vault=args.vault)
            else:
                out = integrity_status(root)
        else:
            out = status(**kw)
    except (SafeguardError, IntegrityError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
