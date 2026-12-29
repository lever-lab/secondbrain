"""Cross-platform UTF-8 console stdio safeguard (stdlib only, Python 3.9+).

Prevents UnicodeEncodeError on non-UTF-8 terminals (such as Chinese Windows GBK
consoles) when printing bilingual JSON or Markdown output. Safe on redirected
streams, StringIO test buffers, and closed handles.
"""

from __future__ import annotations

import sys
from typing import Iterable


def ensure_utf8_stdio(streams: Iterable[object] | None = None, *, include_stdin: bool = False) -> None:
    """Best-effort reconfigure stdout/stderr (and optionally stdin) to UTF-8."""
    targets = list(streams) if streams is not None else [sys.stdout, sys.stderr]
    if streams is None and include_stdin:
        targets.append(sys.stdin)
    for stream in targets:
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - best-effort safeguard for stub/non-standard streams
            continue
