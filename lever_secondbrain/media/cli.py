#!/usr/bin/env python3
"""Read-only CLI for resolving external logical media pointers (`media://<mount>/...`).

  python3 -m lever_secondbrain.media.cli resolve "media://local/2026/12/sample.png" [--json]
  python3 -m lever_secondbrain.media.cli list [--json]
  python3 -m lever_secondbrain.media.cli check [--scan-memory] [--include-dialogue] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

from .mounts import MediaError, audit_memory_media_refs, check_mounts, list_mounts, resolve_uri


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Read-only external media pointer resolver")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument("--vault", type=Path, default=None, help="Vault directory override")
    parser.add_argument("--config", type=Path, default=None, help="Path to media_mounts.toml override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="Repository root override")
        p.add_argument("--vault", type=Path, default=argparse.SUPPRESS, help="Vault directory override")
        p.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="Path to media_mounts.toml override")

    p_res = sub.add_parser("resolve", help="Resolve a media://<mount>/<path> logical URI")
    common(p_res)
    p_res.add_argument("uri", help="Logical media URI, e.g. media://local/2026/12/a1b2c3.png")
    p_res.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List configured local media mounts")
    common(p_list)
    p_list.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Check media mounts and optionally audit 01-memory media:// pointers")
    common(p_chk)
    p_chk.add_argument(
        "--scan-memory",
        action="store_true",
        help="Also scan 01-memory non-dialogue streams for broken media:// pointers (exit 3 on broken refs)",
    )
    p_chk.add_argument(
        "--include-dialogue",
        action="store_true",
        help="When --scan-memory is set, also scan dialogue streams",
    )
    p_chk.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "resolve":
            out = resolve_uri(args.uri, repo_root=args.root, config_path=args.config)
        elif args.cmd == "list":
            out = list_mounts(repo_root=args.root, config_path=args.config)
        elif args.scan_memory:
            out = audit_memory_media_refs(
                repo_root=args.root,
                vault=args.vault,
                config_path=args.config,
                include_dialogue=args.include_dialogue,
            )
        else:
            out = check_mounts(repo_root=args.root, config_path=args.config)
    except MediaError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json or args.cmd in ("list", "check"):
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(out.get("resolved_path") or out.get("resolved_url") or "")
    if args.cmd == "check" and not out.get("ok"):
        if args.scan_memory:
            return 1 if out.get("config_error") else 3
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
