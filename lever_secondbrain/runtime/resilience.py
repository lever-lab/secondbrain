"""Shared retry, backoff, and concurrency guards for external calls (stdlib only).

Physical basis for the concurrency ceiling: the local Hindsight server and the
configured model endpoints are shared upstream services with their own request
concurrency limits. Batch jobs default to serial dispatch (1) and may opt into
2; anything above 2 is rejected rather than silently multiplying load.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import time
from typing import Callable, Iterable, Optional

DEFAULT_EXTERNAL_CONCURRENCY = 1
MAX_EXTERNAL_CONCURRENCY = 2
DEFAULT_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 1.0
DEFAULT_MAX_DELAY = 30.0
RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def validate_concurrency(value: object, *, maximum: int = MAX_EXTERNAL_CONCURRENCY) -> int:
    """Return a safe concurrency value; reject > maximum and explain the upstream limit."""
    try:
        n = int(value if value is not None else DEFAULT_EXTERNAL_CONCURRENCY)
    except (TypeError, ValueError):
        raise ValueError("concurrency must be an integer (1 or 2)") from None
    if n < 1:
        raise ValueError("concurrency must be >= 1")
    if n > maximum:
        raise ValueError(
            "concurrency=%d exceeds the upstream concurrency limit (max %d); "
            "use 1 (default) or 2 to avoid saturating the external service" % (n, maximum)
        )
    return n


def is_retryable_status(status: int) -> bool:
    return int(status) in RETRYABLE_STATUSES or int(status) >= 500


def parse_retry_after(value: object) -> Optional[float]:
    """Parse a Retry-After header (delta seconds or HTTP date) into seconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    now = dt.datetime.now(dt.timezone.utc)
    return max(0.0, (when - now).total_seconds())


def header_value(headers: object, name: str) -> Optional[str]:
    if headers is None:
        return None
    try:
        value = headers.get(name)  # type: ignore[union-attr]
        if value is not None:
            return str(value)
    except AttributeError:
        pass
    try:
        lname = name.lower()
        for key, value in dict(headers).items():  # type: ignore[arg-type]
            if str(key).lower() == lname:
                return str(value)
    except (TypeError, ValueError):
        pass
    return None


def backoff_delay(attempt: int, *, base: float = DEFAULT_BASE_DELAY, maximum: float = DEFAULT_MAX_DELAY) -> float:
    """Exponential backoff for zero-based attempt index: base * 2**attempt, capped."""
    return min(max(0.0, base) * (2 ** max(0, int(attempt))), maximum)


def retry_http(
    call: Callable[[], object],
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    sleep: Optional[Callable[[float], None]] = None,
    retry_exceptions: Iterable[type] = (OSError, TimeoutError),
):
    """Call an HTTP-like callable; retry 429/5xx and transient exceptions.

    ``call`` returns an object supporting ``result[0]`` for the status code and
    optionally ``result.headers`` (mapping) for ``Retry-After``. After retries are
    exhausted the last response is returned (or the last exception re-raised), so
    callers can stop cleanly at the last successful checkpoint.
    """
    total = max(1, int(attempts))
    exc_types = tuple(retry_exceptions) if retry_exceptions else ()
    waiter = sleep or time.sleep
    last_exc: Optional[BaseException] = None
    last_result = None
    for attempt in range(total):
        try:
            result = call()
        except exc_types as exc:  # type: ignore[misc]
            last_exc = exc
            if attempt >= total - 1:
                raise
            waiter(backoff_delay(attempt, base=base_delay, maximum=max_delay))
            continue
        last_result = result
        status = int(result[0])  # type: ignore[index]
        if is_retryable_status(status) and attempt < total - 1:
            headers = getattr(result, "headers", None)
            retry_after = parse_retry_after(header_value(headers, "Retry-After"))
            delay = retry_after if retry_after is not None else backoff_delay(
                attempt, base=base_delay, maximum=max_delay
            )
            waiter(delay)
            continue
        return result
    if last_exc is not None:
        raise last_exc
    return last_result
