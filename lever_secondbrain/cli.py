#!/usr/bin/env python3
"""Unified `secondbrain` CLI dispatcher (pure stdlib, Python 3.9+).

Routes `secondbrain <subcommand> [args...]` to the corresponding module `main()`
while preserving `--root PATH` placed before or after `<subcommand>`.
"""

from __future__ import annotations

import importlib
import sys

from lever_secondbrain import __version__
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

# (subcommand, module_path, summary)
_PRIMARY_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("init", "lever_secondbrain.runtime.init", "Initialize vault skeleton, discover sources, MCP & schedulers"),
    ("health", "lever_secondbrain.runtime.health", "Read-only health check across capture, FTS, jobs, backup & integrity"),
    ("capture", "lever_secondbrain.capture.cli", "Run adapters, incremental tick, discover, append, ingest-jsonl, check-adapter"),
    ("recall", "lever_secondbrain.recall.cli", "Unified read & recall plane (brief, recall, preflight, trace, manifest, index)"),
    ("mcp", "lever_secondbrain.mcp.server", "Pure-stdlib JSON-RPC 2.0 stdio MCP server (local or remote Hub proxy)"),
    ("query", "lever_secondbrain.query.cli", "Read-only 01-memory query CLI (date, range, search, get, session, sessions)"),
    ("query-server", "lever_secondbrain.query.server", "HTTP API + stateless /mcp Streamable HTTP server"),
    ("state", "lever_secondbrain.state.cli", "State plane CLI (FTS5 index/search/query, Hindsight, pref, live-notes)"),
    ("views", "lever_secondbrain.views.cli", "Derived 02-spaces/state views, timeline query & milestone rollup"),
    ("knowledge", "lever_secondbrain.knowledge.cli", "Cognition & knowledge layer (capture, extract, prepare, apply, confirm, list, brief)"),
    ("safeguards", "lever_secondbrain.safeguards.cli", "Safeguards ledger, checklist, audits, promote-scan & integrity"),
    ("integrity", "lever_secondbrain.safeguards.cli", "Convenience alias for `secondbrain safeguards integrity ...`"),
    ("backup", "lever_secondbrain.backup.cli", "Encrypted vault backup, remote mirror sync & isolated restore verification"),
    ("assets", "lever_secondbrain.assets.cli", "External AI asset pool mounts and lifecycle CLI"),
    ("media", "lever_secondbrain.media.cli", "Read-only external media:// pointer resolver and audit CLI"),
    ("models", "lever_secondbrain.runtime.models", "Inspect resolved external model configuration (never prints keys)"),
    ("jobs", "lever_secondbrain.runtime.jobs", "Unified job status ledger and non-blocking locked task runner"),
    ("sync", "lever_secondbrain.capture.sync", "Multi-machine edge outbox emit/flush and hub incoming ingest"),
    ("note", "lever_secondbrain.capture.adapters.note", "Quick note / fleeting thought capture into 01-memory/notes/"),
    ("dialogue", "lever_secondbrain.capture.adapters.dialogue", "Ingest JSONL/JSON dialogue records into 01-memory/dialogue/"),
    ("migrate-v1", "lever_secondbrain.capture.migrate_v1", "Convert legacy v1 sb-day-1 daily files into sb-mem-v2"),
    ("watch-once", "lever_secondbrain.capture.watch_once", "Thin alias for `secondbrain capture tick`"),
    ("hook", "lever_secondbrain.runtime.hook", "Strictly read-only SessionStart orientation hook"),
    ("planes", "lever_secondbrain.runtime.planes", "Inspect three-plane policy and suppress/unsuppress 01-memory entries"),
    ("seal", "lever_secondbrain.runtime.seal", "Manage cross-platform OS sealing and audited extract/redact surgery"),
    ("gc", "lever_secondbrain.runtime.gc", "Lifecycle garbage collection, log rotation, cursor compaction & slim checklist"),
)

_ALIASES: dict[str, str] = {
    "server": "lever_secondbrain.query.server",
    "http": "lever_secondbrain.query.server",
}

_DISPATCH_MAP: dict[str, str] = {name: mod for name, mod, _ in _PRIMARY_COMMANDS}
_DISPATCH_MAP.update(_ALIASES)


def _format_help() -> str:
    lines = [
        f"secondbrain {__version__} - Local-first plain-Markdown personal memory & asset kernel",
        "",
        "Usage:",
        "  secondbrain [--root PATH] <subcommand> [args...]",
        "  secondbrain --version | --help",
        "",
        "Core Workflow Commands:",
    ]
    core_names = {"init", "health", "capture", "recall", "mcp", "query", "query-server"}
    for name, _, desc in _PRIMARY_COMMANDS:
        if name in core_names:
            alias_note = " (aliases: server, http)" if name == "query-server" else ""
            lines.append(f"  {name:<14} {desc}{alias_note}")
    lines.extend(["", "Space, Storage & Ops Commands:"])
    for name, _, desc in _PRIMARY_COMMANDS:
        if name not in core_names:
            lines.append(f"  {name:<14} {desc}")
    lines.extend([
        "",
        "Direct Console Shortcuts:",
        "  secondbrain-init     -> secondbrain init",
        "  secondbrain-health   -> secondbrain health",
        "  secondbrain-capture  -> secondbrain capture",
        "  secondbrain-recall   -> secondbrain recall",
        "  secondbrain-mcp      -> secondbrain mcp",
        "",
        "Run `secondbrain <subcommand> --help` for subcommand options.",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = list(sys.argv[1:] if argv is None else argv)

    root_override: str | None = None
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("-h", "--help"):
            print(_format_help())
            return 0
        if tok in ("-V", "--version"):
            print(f"secondbrain {__version__}")
            return 0
        if tok == "--root":
            if idx + 1 >= len(args):
                print("ERROR: --root requires a path argument", file=sys.stderr)
                return 2
            root_override = args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--root="):
            root_override = tok.split("=", 1)[1]
            if not root_override:
                print("ERROR: --root requires a non-empty path argument", file=sys.stderr)
                return 2
            idx += 1
            continue
        if tok == "--":
            idx += 1
            break
        if tok.startswith("-"):
            print(
                f"ERROR: unknown option {tok!r}; run 'secondbrain --help'",
                file=sys.stderr,
            )
            return 2
        break

    if idx >= len(args):
        if root_override is not None:
            print("ERROR: missing subcommand; run 'secondbrain --help'", file=sys.stderr)
            return 2
        print(_format_help())
        return 0

    subcmd = args[idx]
    rest = args[idx + 1 :]
    mod_path = _DISPATCH_MAP.get(subcmd)
    if mod_path is None:
        print(
            f"ERROR: unknown subcommand {subcmd!r}; run 'secondbrain --help'",
            file=sys.stderr,
        )
        return 2

    forward_argv: list[str] = []
    if root_override is not None:
        forward_argv.extend(["--root", root_override])
    if subcmd == "integrity":
        forward_argv.append("integrity")
    forward_argv.extend(rest)

    mod = importlib.import_module(mod_path)
    return int(mod.main(forward_argv))


if __name__ == "__main__":
    sys.exit(main())
