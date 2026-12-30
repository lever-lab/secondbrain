"""Best-effort, privacy-safe append-only CLI recall audit log (stdlib only).

Log file: ``.runtime/logs/recall_audit.jsonl``

Hard invariants:
  - Never record raw query text, user input, response bodies, private paths,
    tokens, or personal content. Only structured metadata is persisted.
  - Never fail or alter CLI stdout/stderr/exit codes in read-only sandboxes:
    all filesystem writes are wrapped in ``try ... except OSError``.
  - ``summarize_access()`` is strictly read-only and never creates directories
    or files.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

AUDIT_REL = Path(".runtime") / "logs" / "recall_audit.jsonl"
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_.-]+")
# quota-ok: compact identifier length bound for structured audit metadata
_CALLER_MAX_LEN = 32
# quota-ok: compact code length bound for structured audit metadata
_CODE_MAX_LEN = 48
# quota-ok: tail byte budget for fast read-only health check
TAIL_MAX_BYTES = 256 * 1024

_ALLOWED_FIELDS = (
    "ts",
    "caller",
    "module",
    "cmd",
    "mode",
    "fallback",
    "hits",
    "ok",
    "duration_ms",
)
_RECALL_HIT_CMDS = frozenset({"recall", "sb_recall", "query", "search"})
_RECALL_HIT_MODULES = frozenset({"recall", "mcp", "mcp_http", "http_api", "state", "query"})


def audit_log_path(repo_root: Path) -> Path:
    return Path(repo_root) / AUDIT_REL


def _now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_iso(raw: object) -> dt.datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _sanitize_token(value: object, *, max_len: int = _CODE_MAX_LEN) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    cleaned = _SAFE_TOKEN_RE.sub("", text)
    if not cleaned:
        return None
    return cleaned[:max_len]


def sanitize_fallback(value: object) -> str | None:
    """Keep only a short safe reason code (prefix before ':') without URLs or paths."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    head = text.split(":", 1)[0].strip()
    head = re.sub(r"\s+", "_", head)
    return _sanitize_token(head, max_len=_CODE_MAX_LEN)


def detect_caller(
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Identify the calling agent/CLI from explicit override or environment hints."""
    source_env = os.environ if env is None else env

    cand = _sanitize_token(explicit, max_len=_CALLER_MAX_LEN)
    if cand:
        return cand

    env_caller = _sanitize_token(source_env.get("SB_CALLER"), max_len=_CALLER_MAX_LEN)
    if env_caller:
        return env_caller

    def _has(key: str) -> bool:
        val = source_env.get(key)
        return bool(val is not None and str(val).strip())

    if _has("ANTIGRAVITY_CONVERSATION_ID") or _has("ANTIGRAVITY_LS_ADDRESS"):
        return "agy"
    if _has("DEEPSEEK_HARNESS") or any(
        k.startswith("DSH_") and str(v).strip() for k, v in source_env.items()
    ):
        return "dsh"
    if _has("CODEX_THREAD_ID") or _has("CODEX_CI") or _has("CODEX_SANDBOX"):
        return "codex"
    if _has("OPENCODE") or _has("OPENCODE_SESSION_ID"):
        return "opencode"
    return "cli"


def _as_non_neg_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, num)


def record_access(
    repo_root: Path,
    *,
    module: str,
    cmd: str,
    hits: int | None = None,
    mode: str | None = None,
    fallback: str | None = None,
    ok: bool = True,
    duration_ms: int | None = None,
    caller: str | None = None,
) -> bool:
    """Append one privacy-safe metadata record; silently returns False on OSError."""
    entry: dict[str, Any] = {
        "ts": _now_iso(),
        "caller": detect_caller(caller),
        "module": _sanitize_token(module) or "unknown",
        "cmd": _sanitize_token(cmd) or "unknown",
        "mode": _sanitize_token(mode),
        "fallback": sanitize_fallback(fallback),
        "hits": _as_non_neg_int(hits),
        "ok": bool(ok),
        "duration_ms": _as_non_neg_int(duration_ms),
    }
    payload = (json.dumps(entry, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
    path = audit_log_path(repo_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            try:
                from lever_secondbrain.runtime.config import GCConfig, load_gc_config
                from lever_secondbrain.runtime.gc import rotate_log_file

                try:
                    cfg = load_gc_config(Path(repo_root))
                    max_bytes, keep = cfg.log_max_bytes, cfg.log_rotations
                except (OSError, ValueError):
                    defaults = GCConfig()
                    max_bytes, keep = defaults.log_max_bytes, defaults.log_rotations
                rotate_log_file(path, max_bytes=max_bytes, keep=keep)
            except (OSError, ValueError):
                pass
        with path.open("ab") as fh:
            fh.write(payload)
        return True
    except OSError:
        return False


def _clean_record(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "ts": str(raw.get("ts") or ""),
        "caller": _sanitize_token(raw.get("caller"), max_len=_CALLER_MAX_LEN) or "cli",
        "module": _sanitize_token(raw.get("module")) or "unknown",
        "cmd": _sanitize_token(raw.get("cmd")) or "unknown",
        "mode": _sanitize_token(raw.get("mode")),
        "fallback": sanitize_fallback(raw.get("fallback")),
        "hits": _as_non_neg_int(raw.get("hits")),
        "ok": bool(raw.get("ok", True)),
        "duration_ms": _as_non_neg_int(raw.get("duration_ms")),
    }


def summarize_access(
    repo_root: Path,
    *,
    hours: int = 24,
    recent_limit: int = 5,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Read-only tail summary of recent CLI audit entries (newest first in ``recent``)."""
    path = audit_log_path(repo_root)
    window_hours = max(1, int(hours))
    limit = max(0, int(recent_limit))
    base: dict[str, Any] = {
        "exists": False,
        "path": str(path),
        "window_hours": window_hours,
        "total_in_window": 0,
        "total_lines_scanned": 0,
        "zero_hit_recalls": 0,
        "by_caller": {},
        "by_cmd": {},
        "recent_order": "newest_first",
        "recent": [],
    }
    if not path.is_file():
        return base

    base["exists"] = True
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            offset = max(0, size - TAIL_MAX_BYTES)
            fh.seek(offset, os.SEEK_SET)
            raw_bytes = fh.read()
    except OSError as exc:
        base["error"] = str(exc)
        return base

    if offset > 0:
        if b"\n" in raw_bytes:
            raw_bytes = raw_bytes.split(b"\n", 1)[1]
        else:
            raw_bytes = b""

    ref_now = now or dt.datetime.now().astimezone()
    cutoff = ref_now - dt.timedelta(hours=window_hours)

    by_caller: dict[str, int] = {}
    by_cmd: dict[str, int] = {}
    in_window: list[dict[str, Any]] = []
    scanned = 0
    zero_hit_recalls = 0

    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        scanned += 1
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        if not isinstance(parsed, dict):
            continue
        ts = _parse_iso(parsed.get("ts"))
        if ts is None or ts < cutoff:
            continue
        rec = _clean_record(parsed)
        in_window.append(rec)
        caller_key = rec["caller"]
        by_caller[caller_key] = by_caller.get(caller_key, 0) + 1
        cmd_key = f"{rec['module']}.{rec['cmd']}"
        by_cmd[cmd_key] = by_cmd.get(cmd_key, 0) + 1
        if (
            rec["ok"] is True
            and rec["hits"] == 0
            and rec["module"] in _RECALL_HIT_MODULES
            and rec["cmd"] in _RECALL_HIT_CMDS
        ):
            zero_hit_recalls += 1

    base["total_lines_scanned"] = scanned
    base["total_in_window"] = len(in_window)
    base["zero_hit_recalls"] = zero_hit_recalls
    base["by_caller"] = dict(sorted(by_caller.items()))
    base["by_cmd"] = dict(sorted(by_cmd.items()))
    if limit > 0 and in_window:
        base["recent"] = list(reversed(in_window[-limit:]))
    return base
