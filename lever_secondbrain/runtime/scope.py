"""Window-scope guard for model-backed batch jobs (stdlib only).

Physical basis: model extraction and semantic audits are intended to process the
recent rolling week by default. A completed weekly window ends yesterday, so a
window is "recent" when it ends on/after yesterday and spans 7 days or fewer.
Explicit historical windows (ending earlier than yesterday) or windows spanning
more than 7 days are rejected unless the caller opts in with ``--full-backfill``
so a typo or stale script cannot silently trigger a large paid backfill or
re-audit old data.
"""

from __future__ import annotations

import datetime as dt

RECENT_DAYS = 7


def recent_end(today: dt.date | None = None) -> dt.date:
    """Earliest allowed end date: yesterday (a completed rolling week ends there)."""
    base = today or dt.date.today()
    return base - dt.timedelta(days=1)


def span_days(start: str, last: str) -> int:
    first = dt.date.fromisoformat(start)
    end = dt.date.fromisoformat(last)
    return (end - first).days + 1


def window_outside_recent(start: str, last: str, today: dt.date | None = None) -> bool:
    """True when the window ends before yesterday or spans more than 7 days."""
    first = dt.date.fromisoformat(start)
    end = dt.date.fromisoformat(last)
    if end < recent_end(today):
        return True
    return (end - first).days + 1 > RECENT_DAYS


def scope_error(what: str, start: str, last: str, today: dt.date | None = None) -> str:
    earliest_end = recent_end(today).isoformat()
    return (
        f"{what} explicit window {start}..{last} ends before yesterday ({earliest_end}) or spans more "
        f"than {RECENT_DAYS} days; pass --full-backfill to run it intentionally"
    )
