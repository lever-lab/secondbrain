#!/usr/bin/env python3
"""Controlled CLI for external AI asset mounts and lifecycle management.

  python3 -m lever_secondbrain.assets.cli mounts {list,check} [--json]
  python3 -m lever_secondbrain.assets.cli register (--file PATH | --uri asset://...) --title T --category C ...
  python3 -m lever_secondbrain.assets.cli list [--status S] [--category C] [--pinned] [--include-retired] [--json]
  python3 -m lever_secondbrain.assets.cli search QUERY [--include-retired] [--limit N] [--json]
  python3 -m lever_secondbrain.assets.cli resolve ID_OR_URI [--json]
  python3 -m lever_secondbrain.assets.cli promote ID --to evergreen|working [--dry-run] [--json]
  python3 -m lever_secondbrain.assets.cli retire ID [--reason R] [--dry-run] [--json]
  python3 -m lever_secondbrain.assets.cli pin ID [--dry-run] [--json]
  python3 -m lever_secondbrain.assets.cli unpin ID [--dry-run] [--json]
  python3 -m lever_secondbrain.assets.cli check [--json]
  python3 -m lever_secondbrain.assets.cli gc-plan [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

from . import registry as R


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
    p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
    p.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="Path to assets_mounts.toml override")


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="SecondBrain external asset pool CLI")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--config", type=Path, default=None, help="Path to assets_mounts.toml override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_mounts = sub.add_parser("mounts", help="Inspect or verify configured asset mounts")
    _add_common(p_mounts)
    m_sub = p_mounts.add_subparsers(dest="mounts_cmd", required=True)
    pm_list = m_sub.add_parser("list", help="List configured asset mounts")
    _add_common(pm_list)
    pm_list.add_argument("--json", action="store_true")
    pm_chk = m_sub.add_parser("check", help="Check whether local asset mount roots exist")
    _add_common(pm_chk)
    pm_chk.add_argument("--json", action="store_true")

    p_reg = sub.add_parser("register", help="Register a managed file copy-in or readonly in-place asset URI")
    _add_common(p_reg)
    p_reg.add_argument("--file", dest="file_path", type=Path, default=None, help="Local file to copy into a managed mount")
    p_reg.add_argument("--uri", default=None, help="Existing asset://<mount>/<rel_path> pointer")
    p_reg.add_argument("--mount", default="library", help="Target managed mount for --file (default: library)")
    p_reg.add_argument("--title", required=True, help="Human-readable asset title")
    p_reg.add_argument("--category", required=True, help="Category slug (e.g. research, architecture, dashboard, guide, sop)")
    p_reg.add_argument("--status", choices=R.ADMISSION_STATUSES, default="working")
    p_reg.add_argument("--origin", default="manual", help="Origin harness/source (e.g. agy@2026-12-27)")
    p_reg.add_argument("--coord", default="", help="Optional source coordinate in 01-memory")
    p_reg.add_argument("--topics", default="", help="Comma-separated topic tags")
    p_reg.add_argument("--summary", default="", help="One-line positioning summary")
    p_reg.add_argument("--replaces", default=None, help="Existing asset ID superseded by this asset")
    p_reg.add_argument("--dry-run", action="store_true")
    p_reg.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List registered assets")
    _add_common(p_list)
    p_list.add_argument("--status", choices=R.VALID_STATUSES, default=None)
    p_list.add_argument("--category", default=None)
    p_list.add_argument("--pinned", action="store_true", help="Only list pinned assets")
    p_list.add_argument("--include-retired", action="store_true")
    p_list.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="Search registered assets by English or Chinese keywords")
    _add_common(p_search)
    p_search.add_argument("query")
    p_search.add_argument("--include-retired", action="store_true")
    p_search.add_argument("--limit", type=int, default=None)
    p_search.add_argument("--json", action="store_true")

    p_res = sub.add_parser("resolve", help="Resolve an asset ID or asset:// URI to its local path")
    _add_common(p_res)
    p_res.add_argument("id_or_uri")
    p_res.add_argument("--json", action="store_true")

    p_pro = sub.add_parser("promote", help="Change an active asset between working and evergreen")
    _add_common(p_pro)
    p_pro.add_argument("asset_id")
    p_pro.add_argument("--to", dest="to_status", choices=R.PROMOTE_TARGETS, required=True)
    p_pro.add_argument("--dry-run", action="store_true")
    p_pro.add_argument("--json", action="store_true")

    p_ret = sub.add_parser("retire", help="Soft-retire an asset (moves managed file to _trash; never touches readonly)")
    _add_common(p_ret)
    p_ret.add_argument("asset_id")
    p_ret.add_argument("--reason", default="")
    p_ret.add_argument("--dry-run", action="store_true")
    p_ret.add_argument("--json", action="store_true")

    p_pin = sub.add_parser("pin", help="Pin an active external asset and refresh pinned-brief.md")
    _add_common(p_pin)
    p_pin.add_argument("asset_id")
    p_pin.add_argument("--dry-run", action="store_true")
    p_pin.add_argument("--json", action="store_true")

    p_unpin = sub.add_parser("unpin", help="Unpin an external asset and refresh pinned-brief.md")
    _add_common(p_unpin)
    p_unpin.add_argument("asset_id")
    p_unpin.add_argument("--dry-run", action="store_true")
    p_unpin.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Read-only audit of dangling, superseded, working, and trashed assets")
    _add_common(p_chk)
    p_chk.add_argument("--json", action="store_true")

    p_gc = sub.add_parser("gc-plan", help="Read-only inventory of managed _trash/ files (never deletes)")
    _add_common(p_gc)
    p_gc.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "mounts":
            if args.mounts_cmd == "list":
                out = R.list_asset_mounts(repo_root=args.root, vault=args.vault, config_path=args.config)
            else:
                out = R.check_asset_mounts(repo_root=args.root, vault=args.vault, config_path=args.config)
            _print_json(out)
            if args.mounts_cmd == "check" and not out.get("ok"):
                return 1
            return 0

        if args.cmd == "register":
            out = R.register_asset(
                title=args.title,
                category=args.category,
                file_path=args.file_path,
                uri=args.uri,
                mount=args.mount,
                status=args.status,
                origin=args.origin,
                source_coord=args.coord,
                topics=args.topics,
                summary=args.summary,
                replaces=args.replaces,
                dry_run=args.dry_run,
                repo_root=args.root,
                vault=args.vault,
                config_path=args.config,
            )
            if out.get("brief_error"):
                print(f"WARNING: failed to refresh pinned-brief.md: {out['brief_error']}", file=sys.stderr)
            if args.json:
                _print_json(out)
            else:
                rec = out["asset"]
                print(f"{out['status']}: {rec['id']} [{rec['status']}] {rec['uri']} ({rec['title']})")
            return 0

        if args.cmd == "list":
            out = R.list_assets(
                status=args.status,
                category=args.category,
                include_retired=args.include_retired,
                pinned_only=args.pinned,
                repo_root=args.root,
                vault=args.vault,
            )
            if args.json:
                _print_json(out)
            else:
                for rec in out["assets"]:
                    pin_tag = "[pin] " if rec.get("pinned") else ""
                    print(f"{pin_tag}{rec['id']}  [{rec['status']}]  {rec['category']}  {rec['title']}  ->  {rec['uri']}")
            return 0

        if args.cmd == "search":
            out = R.search_assets(
                args.query,
                include_retired=args.include_retired,
                limit=args.limit,
                repo_root=args.root,
                vault=args.vault,
            )
            if args.json:
                _print_json(out)
            else:
                for rec in out["results"]:
                    print(f"{rec['id']}  [{rec['status']}]  {rec['category']}  {rec['title']}  ->  {rec['uri']}")
            return 0

        if args.cmd == "resolve":
            out = R.resolve_asset(
                args.id_or_uri,
                repo_root=args.root,
                vault=args.vault,
                config_path=args.config,
            )
            if args.json:
                _print_json(out)
            else:
                print(out.get("resolved_path") or out.get("resolved_url") or "")
            return 0

        if args.cmd == "promote":
            out = R.promote_asset(
                args.asset_id,
                to_status=args.to_status,
                dry_run=args.dry_run,
                repo_root=args.root,
                vault=args.vault,
            )
            if args.json:
                _print_json(out)
            else:
                print(f"{out['status']}: {out['id']} {out['previous_status']} -> {out['new_status']}")
            return 0

        if args.cmd == "retire":
            out = R.retire_asset(
                args.asset_id,
                reason=args.reason,
                dry_run=args.dry_run,
                repo_root=args.root,
                vault=args.vault,
                config_path=args.config,
            )
            if out.get("brief_error"):
                print(f"WARNING: failed to refresh pinned-brief.md: {out['brief_error']}", file=sys.stderr)
            if args.json:
                _print_json(out)
            else:
                print(f"{out['status']}: {out['id']} ({out['file_action']})")
            return 0

        if args.cmd in ("pin", "unpin"):
            out = R.pin_asset(
                args.asset_id,
                pinned=(args.cmd == "pin"),
                dry_run=args.dry_run,
                repo_root=args.root,
                vault=args.vault,
            )
            if out.get("brief_error"):
                print(f"WARNING: failed to refresh pinned-brief.md: {out['brief_error']}", file=sys.stderr)
            if args.json:
                _print_json(out)
            else:
                print(f"{out['status']}: {out['id']} (pinned={out['pinned']})")
            return 0

        if args.cmd == "check":
            out = R.check_assets(
                repo_root=args.root,
                vault=args.vault,
                config_path=args.config,
            )
            if args.json:
                _print_json(out)
            else:
                c = out["counts"]
                print(
                    f"status={out['status']} total={out['total_assets']} "
                    f"dangling={c['dangling']} superseded={c['superseded']} "
                    f"working={c['working']} trashed={c['trashed']}"
                )
            return int(out["exit_code"])

        # gc-plan
        out = R.gc_plan(
            repo_root=args.root,
            vault=args.vault,
            config_path=args.config,
        )
        if args.json:
            _print_json(out)
        else:
            print(f"read_only=true total_files={out['total_files']} total_bytes={out['total_bytes']}")
            for item in out["items"]:
                print(f"  {item.get('asset_id') or '-'}  {item['size_bytes']}B  {item['resolved_path']}")
        return 0
    except R.AssetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
