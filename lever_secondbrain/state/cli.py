#!/usr/bin/env python3
"""CLI for the state and facts space (FTS5 + optional Hindsight accelerator).

  python3 -m lever_secondbrain.state.cli index [--reset] [--dry-run]
  python3 -m lever_secondbrain.state.cli search QUERY [--limit 10] [--from-date D] [--to-date D]
                                    [--role R] [--source S]
  python3 -m lever_secondbrain.state.cli query QUERY [--mode auto|fts|hindsight|hybrid] [--limit N]
                                   [--base URL] [--bank NAME]
  python3 -m lever_secondbrain.state.cli sync-hindsight [--dry-run] [--max-batches N]
                                    [--chunk-chars N] [--batch-items 8]
                                    [--batch-chars 70000] [--base URL] [--bank NAME]
  python3 -m lever_secondbrain.state.cli recall QUERY [--limit 5] [--budget mid] [--max-tokens 4096]
                                    [--base URL] [--bank NAME]
  python3 -m lever_secondbrain.state.cli status
  python3 -m lever_secondbrain.state.cli pref set|get|list|unset|rollback ...
  python3 -m lever_secondbrain.state.cli live-notes list|status|freeze ...

All commands print JSON. Existing live vault content is never modified except
controlled fast-channel preference updates via `pref` and explicit live-notes
freezes via `live-notes freeze`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.views.builder import repo_root_of

from . import fts as F
from . import hindsight as H
from . import live_notes as LN
from . import prefs as P
from . import unified_query as UQ


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="SecondBrain state and facts CLI")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")

    idx = sub.add_parser("index", help="Incrementally index 01-memory into SQLite FTS5")
    common(idx)
    idx.add_argument("--reset", action="store_true", help="Rebuild the FTS5 database from scratch")
    idx.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("search", help="BM25 full-text search over the local FTS5 index")
    common(s)
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--from-date", default=None)
    s.add_argument("--to-date", default=None)
    s.add_argument("--role", default=None)
    s.add_argument("--source", default=None)
    s.add_argument("--stream", default=None)
    s.add_argument("--session", default=None)
    s.add_argument("--context", type=int, default=0, help="Include N neighboring entries before/after each hit")

    q = sub.add_parser("query", help="Unified query across FTS5 and optional Hindsight (auto by default)")
    common(q)
    q.add_argument("query")
    q.add_argument("--mode", choices=UQ.MODES, default="auto")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--from-date", default=None)
    q.add_argument("--to-date", default=None)
    q.add_argument("--role", default=None)
    q.add_argument("--source", default=None)
    q.add_argument("--stream", default=None)
    q.add_argument("--session", default=None)
    q.add_argument("--context", type=int, default=0, help="Include N neighboring entries before/after each hit")
    q.add_argument("--base", default=os.environ.get("SB_HINDSIGHT_BASE", H.DEFAULT_BASE))
    q.add_argument("--bank", default=os.environ.get("SB_HINDSIGHT_BANK", H.DEFAULT_BANK))
    q.add_argument("--health-timeout", type=float, default=UQ.DEFAULT_HEALTH_TIMEOUT,
                   help="Seconds to wait for the local Hindsight health probe (default 1.0)")
    q.add_argument("--timeout", type=int, default=UQ.DEFAULT_QUERY_TIMEOUT)

    sy = sub.add_parser("sync-hindsight", help="Incrementally feed 01-memory chunks to Hindsight")
    common(sy)
    sy.add_argument("--base", default=os.environ.get("SB_HINDSIGHT_BASE", H.DEFAULT_BASE))
    sy.add_argument("--bank", default=os.environ.get("SB_HINDSIGHT_BANK", H.DEFAULT_BANK))
    sy.add_argument("--chunk-chars", type=int, default=None,
                    help="Characters per Hindsight chunk (default: cursor value, inferred legacy size, or 10000)")
    sy.add_argument("--batch-items", type=int, default=H.DEFAULT_BATCH_ITEMS)
    sy.add_argument("--batch-chars", type=int, default=H.DEFAULT_BATCH_CHARS)
    sy.add_argument("--timeout", type=int, default=H.DEFAULT_TIMEOUT)
    sy.add_argument("--retries", type=int, default=3)
    sy.add_argument("--dry-run", action="store_true")
    sy.add_argument("--max-batches", type=int, default=None)
    sy.add_argument("--workers", type=int, default=1, help="Parallel retain requests (default 1)")

    r = sub.add_parser("recall", help="Recall via the local Hindsight server")
    common(r)
    r.add_argument("query")
    r.add_argument("--base", default=os.environ.get("SB_HINDSIGHT_BASE", H.DEFAULT_BASE))
    r.add_argument("--bank", default=os.environ.get("SB_HINDSIGHT_BANK", H.DEFAULT_BANK))
    r.add_argument("--limit", type=int, default=5)
    r.add_argument("--budget", default="mid", choices=["low", "mid", "high"])
    r.add_argument("--max-tokens", type=int, default=4096)
    r.add_argument("--timeout", type=int, default=300)

    st = sub.add_parser("status", help="FTS5 index status plus Hindsight health/cursor summary")
    common(st)
    st.add_argument("--base", default=os.environ.get("SB_HINDSIGHT_BASE", H.DEFAULT_BASE))
    st.add_argument("--bank", default=os.environ.get("SB_HINDSIGHT_BANK", H.DEFAULT_BANK))
    st.add_argument("--skip-hindsight", action="store_true")

    pf = sub.add_parser("pref", help="Fast-channel live preferences (set, get, list, unset, rollback)")
    common(pf)
    pf_sub = pf.add_subparsers(dest="pref_cmd", required=True)

    pf_set = pf_sub.add_parser("set", help="Set or update a live preference key")
    common(pf_set)
    pf_set.add_argument("key")
    pf_set.add_argument("value")
    pf_set.add_argument("--source", required=True, help="Source agent or user label")
    pf_set.add_argument("--note", default="")
    pf_set.add_argument("--dry-run", action="store_true")

    pf_get = pf_sub.add_parser("get", help="Get an active preference by key")
    common(pf_get)
    pf_get.add_argument("key")

    pf_list = pf_sub.add_parser("list", help="List active (or all) live preferences")
    common(pf_list)
    pf_list.add_argument("--all", dest="include_all", action="store_true")

    pf_unset = pf_sub.add_parser("unset", help="Archive an active preference without deleting history")
    common(pf_unset)
    pf_unset.add_argument("key")
    pf_unset.add_argument("--source", required=True, help="Source agent or user label")
    pf_unset.add_argument("--note", default="")
    pf_unset.add_argument("--dry-run", action="store_true")

    pf_rb = pf_sub.add_parser("rollback", help="Restore a previous preference value from change history")
    common(pf_rb)
    pf_rb.add_argument("key")
    pf_rb.add_argument("--source", required=True, help="Source agent or user label")
    pf_rb.add_argument("--to", dest="to_history_id", default=None, help="Target history id (e.g. h2)")
    pf_rb.add_argument("--note", default="")
    pf_rb.add_argument("--dry-run", action="store_true")

    pf_br = pf_sub.add_parser("brief", help="Compile active preferences into minimal .runtime/state/live-brief.md")
    common(pf_br)
    pf_br.add_argument("--out", type=Path, default=None, help="Optional output file override")
    pf_br.add_argument("--dry-run", action="store_true")

    ln = sub.add_parser("live-notes", help="Inspect or freeze in-place mirrored live notes")
    common(ln)
    ln_sub = ln.add_subparsers(dest="live_notes_cmd", required=True)

    ln_list = ln_sub.add_parser("list", help="List active (or all) live notes")
    common(ln_list)
    ln_list.add_argument("--all", dest="include_all", action="store_true", help="Include soft-archived notes")
    ln_list.add_argument("--folder", default=None, help="Filter by folder prefix")
    ln_list.add_argument("--source", default=None, help="Filter by source label")
    ln_list.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ln_status = ln_sub.add_parser("status", help="Summarize live-notes mirror counts")
    common(ln_status)
    ln_status.add_argument("--json", action="store_true", help="Print JSON output (default)")

    ln_freeze = ln_sub.add_parser("freeze", help="One-way freeze a live note into append-only 01-memory")
    common(ln_freeze)
    ln_freeze.add_argument("note_ref", help="Live note filename, stem, or note_id_hash")
    ln_freeze.add_argument("--stream", default=LN.DEFAULT_FREEZE_STREAM, help="Target 01-memory stream (default writing)")
    ln_freeze.add_argument("--dry-run", action="store_true")
    ln_freeze.add_argument("--json", action="store_true", help="Print JSON output (default)")

    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    root = repo_root_of(args.root)
    if args.cmd == "pref":
        audit_cmd = f"pref.{args.pref_cmd}"
    elif args.cmd == "live-notes":
        audit_cmd = f"live-notes.{args.live_notes_cmd}"
    else:
        audit_cmd = args.cmd
    should_audit = args.cmd in {"search", "query", "recall", "pref", "live-notes"}
    try:
        if args.cmd == "index":
            out = F.index_memory(repo_root=root, vault=args.vault, reset=args.reset, dry_run=args.dry_run)
        elif args.cmd == "search":
            out = F.search(
                args.query,
                limit=args.limit,
                date_from=args.from_date,
                date_to=args.to_date,
                role=args.role,
                source=args.source,
                stream=args.stream,
                session=args.session,
                context=args.context,
                repo_root=root,
                vault=args.vault,
            )
        elif args.cmd == "query":
            out = UQ.query(
                args.query,
                mode=args.mode,
                limit=args.limit,
                date_from=args.from_date,
                date_to=args.to_date,
                role=args.role,
                source=args.source,
                stream=args.stream,
                session=args.session,
                context=args.context,
                repo_root=root,
                vault=args.vault,
                base=args.base,
                bank=args.bank,
                health_timeout=args.health_timeout,
                timeout=args.timeout,
            )
            try:
                from lever_secondbrain.assets import registry as A

                if A.registry_path(root, args.vault).is_file():
                    asset_rep = A.search_assets(
                        args.query,
                        include_retired=False,
                        limit=args.limit,
                        repo_root=root,
                        vault=args.vault,
                    )
                    if asset_rep.get("results"):
                        out["assets"] = asset_rep["results"]
            except (OSError, ValueError):
                pass
        elif args.cmd == "sync-hindsight":
            out = H.sync(base=args.base, bank=args.bank, repo_root=root, vault=args.vault,
                         chunk_chars=args.chunk_chars, batch_items=args.batch_items,
                         batch_chars=args.batch_chars, timeout=args.timeout, dry_run=args.dry_run,
                         max_batches=args.max_batches, retries=args.retries,
                         workers=args.workers)
            mismatch_refusal = bool(out.get("chunk_chars_mismatch")) and not args.dry_run
            if out.get("errors") or mismatch_refusal:
                print(json.dumps(out, ensure_ascii=False, indent=2))
                if out.get("errors"):
                    print("ERROR: Hindsight sync stopped with %d failed batch(es); cursor is saved at the "
                          "last successful checkpoint" % len(out.get("errors") or []), file=sys.stderr)
                if mismatch_refusal:
                    print("ERROR: " + str((out.get("chunk_chars_mismatch") or {}).get("message")
                                          or "Hindsight cursor chunk_chars mismatch"), file=sys.stderr)
                return 1
        elif args.cmd == "recall":
            out = H.recall(args.query, base=args.base, bank=args.bank, limit=args.limit,
                           budget=args.budget, max_tokens=args.max_tokens, repo_root=root,
                           timeout=args.timeout)
        elif args.cmd == "pref":
            if args.pref_cmd == "set":
                out = P.set_pref(
                    args.key, args.value, source=args.source, note=args.note,
                    dry_run=args.dry_run, repo_root=root, vault=args.vault,
                )
            elif args.pref_cmd == "get":
                out = P.get_pref(args.key, repo_root=root, vault=args.vault)
            elif args.pref_cmd == "list":
                out = P.list_prefs(include_all=args.include_all, repo_root=root, vault=args.vault)
            elif args.pref_cmd == "unset":
                out = P.unset_pref(
                    args.key, source=args.source, note=args.note,
                    dry_run=args.dry_run, repo_root=root, vault=args.vault,
                )
            elif args.pref_cmd == "rollback":
                out = P.rollback_pref(
                    args.key, source=args.source, to_history_id=args.to_history_id,
                    note=args.note, dry_run=args.dry_run, repo_root=root, vault=args.vault,
                )
            else:
                out = P.sync_brief(
                    repo_root=root, vault=args.vault, out_path=args.out, dry_run=args.dry_run,
                )
        elif args.cmd == "live-notes":
            if args.live_notes_cmd == "list":
                out = LN.list_live_notes(
                    repo_root=root,
                    include_archived=args.include_all,
                    folder=args.folder,
                    source=args.source,
                    vault=args.vault,
                )
            elif args.live_notes_cmd == "status":
                out = LN.live_notes_status(repo_root=root, vault=args.vault)
            else:
                out = LN.freeze_live_note(
                    repo_root=root,
                    note_ref=args.note_ref,
                    stream=args.stream,
                    dry_run=args.dry_run,
                    vault=args.vault,
                )
        else:
            out = {"state": F.status(root, args.vault), "cursor": str(H.cursor_path(root))}
            if not args.skip_hindsight:
                out["hindsight"] = H.stats(args.base, args.bank)
    except (F.StateError, H.HindsightError, P.PrefError, LN.LiveNoteError, ValueError) as exc:
        if should_audit:
            AUDIT.record_access(
                root,
                module="state",
                cmd=audit_cmd,
                fallback=type(exc).__name__,
                ok=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1
    if should_audit:
        audit_mode: str | None = None
        audit_hits: int | None = None
        audit_fallback: str | None = None
        if args.cmd == "search" and isinstance(out, dict):
            audit_mode = "fts"
            hits_val = out.get("count")
            if hits_val is None and isinstance(out.get("hits"), list):
                hits_val = len(out["hits"])
            audit_hits = hits_val
        elif args.cmd == "query" and isinstance(out, dict):
            audit_mode = out.get("engine_used")
            audit_hits = out.get("count")
            audit_fallback = out.get("fallback_reason")
        elif args.cmd == "recall" and isinstance(out, dict):
            audit_mode = "hindsight"
            audit_hits = len(out.get("hits") or []) if isinstance(out.get("hits"), list) else out.get("count")
        elif args.cmd == "pref" and isinstance(out, dict):
            audit_mode = "dry_run" if getattr(args, "dry_run", False) else "local"
            if args.pref_cmd == "list":
                audit_hits = out.get("count")
            elif args.pref_cmd == "get":
                audit_hits = 1
        elif args.cmd == "live-notes" and isinstance(out, dict):
            audit_mode = "dry_run" if getattr(args, "dry_run", False) else "local"
            if args.live_notes_cmd == "list":
                audit_hits = out.get("count")
            elif args.live_notes_cmd == "status":
                audit_hits = out.get("active")
            elif args.live_notes_cmd == "freeze":
                audit_hits = 1
        AUDIT.record_access(
            root,
            module="state",
            cmd=audit_cmd,
            hits=audit_hits,
            mode=audit_mode,
            fallback=audit_fallback,
            ok=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
