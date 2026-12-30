#!/usr/bin/env python3
"""Thin alias for ``lever_secondbrain.capture.cli tick``.

  python3 -m lever_secondbrain.capture.watch_once [--config PATH] [--json] [--no-cursor]
"""

from __future__ import annotations

import sys

from lever_secondbrain.capture.cli import main as cli_main
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    root_args: list[str] = []
    rest: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--root" and index + 1 < len(args):
            root_args.extend([arg, args[index + 1]])
            index += 2
        elif arg.startswith("--root="):
            root_args.append(arg)
            index += 1
        else:
            rest.append(arg)
            index += 1
    return cli_main(root_args + ["tick"] + rest)


if __name__ == "__main__":
    sys.exit(main())
