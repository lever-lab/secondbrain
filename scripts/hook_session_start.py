#!/usr/bin/env python3
"""Thin wrapper for the read-only SessionStart hook (delegates to lever_secondbrain.runtime.hook).

Hard guarantees:
  - Strictly read-only (zero disk writes, even when ``.runtime/`` is writable).
  - Non-blocking fault tolerance: if ``--require-mount``, ``--root``, or vault is
    missing, unreadable, or raises any error, emits empty output and exits ``0``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_SCRIPT_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_REPO_ROOT))

try:
    from lever_secondbrain.runtime.hook import (
        SESSION_START_MAX_CHARS,
        build_session_start_text,
        main as _runtime_main,
    )
except Exception:  # noqa: BLE001 - fail-open SessionStart hook must never crash host startup
    # quota-ok: fallback SessionStart prompt-cache token budget (~400 tokens)
    SESSION_START_MAX_CHARS = 2000

    def build_session_start_text(
        *,
        root: Path,
        vault: Path | None = None,
        require_mount: Path | None = None,
        max_chars: int = SESSION_START_MAX_CHARS,
    ) -> str:
        return ""

    def _runtime_main(argv: list[str] | None = None) -> int:
        args = sys.argv[1:] if argv is None else argv
        fmt_json = any(
            tok == "--format=json"
            or (tok == "--format" and idx + 1 < len(args) and args[idx + 1] == "json")
            for idx, tok in enumerate(args)
        )
        if fmt_json:
            sys.stdout.write("{}\n")
            sys.stdout.flush()
        return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _runtime_main(argv)
    except SystemExit:
        return 0
    except Exception:  # noqa: BLE001 - fail-open SessionStart hook
        return 0


if __name__ == "__main__":
    sys.exit(main())
