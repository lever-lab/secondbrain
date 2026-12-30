#!/usr/bin/env python3
"""Thin pure-stdlib stdio MCP Server for SecondBrain (Python 3.9+, zero external deps).

Protocol: JSON-RPC 2.0 over newline-delimited stdio (`\\n`).
Supported methods:
  - ``initialize``
  - ``notifications/initialized`` (notification; no response)
  - ``ping``
  - ``tools/list``
  - ``tools/call``

Exposes 5 semantic primitives mapped directly to the core engine with zero
duplicated business logic:
  1. ``sb_brief``     (read-only) -> ``lever_secondbrain.recall.service.brief``
  2. ``sb_recall``    (read-only) -> ``lever_secondbrain.recall.service.recall``
  3. ``sb_preflight`` (read-only) -> ``lever_secondbrain.recall.service.preflight``
  4. ``sb_trace``     (read-only) -> ``lever_secondbrain.recall.service.trace``
  5. ``sb_capture``   (controlled fast-channel two-way-door write only: ``thought`` | ``pref``)

Hard invariants:
  - ``stdout`` carries strictly valid single-line JSON-RPC 2.0 frames.
  - Diagnostics and unexpected errors go exclusively to ``stderr``.
  - Tool errors return MCP ``isError: true`` with ``privacy.redact()`` sanitization.
  - ``recall_audit.jsonl`` records strictly metadata (never raw query/text/value).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, TextIO

from lever_secondbrain import __version__ as SERVER_VERSION
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.recall import service as RS
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.config import load_config
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.privacy import redact
from lever_secondbrain.state import prefs as PREFS

SERVER_NAME = "secondbrain"
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-03-26", "2024-11-05")
PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602

_RECALL_MODES = frozenset({"auto", "fts", "hindsight", "hybrid"})
_BRIEF_FORMATS = frozenset({"text", "json"})
_TIMELINE_LEVELS = frozenset({"major", "normal", "all"})
_CAPTURE_KINDS = frozenset({"thought", "pref"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_REMOTE_TIMEOUT = 30.0


class _InvalidParamsError(ValueError):
    """Raised when MCP tools/call parameters are missing, unknown, or malformed."""


class _RemoteToolError(RuntimeError):
    """Raised when a remote Hub HTTP call fails or is disallowed on a read-only edge."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Bearer tokens are never forwarded across hosts or downgraded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _env_truthy(val: str | None) -> bool:
    return bool(val and val.strip().lower() in {"1", "true", "yes", "on"})


def _validate_hub_url(raw_url: str | None, *, allow_insecure_http: bool = False) -> str:
    text = (raw_url or "").strip()
    if not text:
        raise ValueError(
            "remote mode requires hub_url (pass --hub-url, set SECONDBRAIN_HUB_URL, "
            "or configure .runtime/hub.toml)"
        )
    parsed = urllib.parse.urlparse(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(
            f"unsupported hub_url scheme {parsed.scheme!r}; only https:// (or loopback http://) is allowed"
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("hub_url must include a valid host")
    if parsed.username or parsed.password:
        raise ValueError("hub_url must not contain embedded credentials")
    if scheme == "http" and host not in _LOOPBACK_HOSTS and not allow_insecure_http:
        raise ValueError(
            f"refusing plaintext http:// to non-loopback host {host!r}; "
            "use https:// or pass --allow-insecure-http for a private encrypted tunnel"
        )
    return text.rstrip("/")


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "sb_brief",
        "description": (
            "Read-only compact orientation brief: dynamic capability manifest, active live "
            "preferences, pinned cognition/assets, and optional domain/topic scoped snippets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "description": "Optional domain scope (e.g. engineering, learning, personal).",
                },
                "topic": {
                    "type": "string",
                    "description": "Optional topic keyword scope.",
                },
                "format": {
                    "type": "string",
                    "enum": ["text", "json"],
                    "default": "text",
                    "description": "Output format: compact 'text' (default) or structured 'json'.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "sb_recall",
        "description": (
            "Read-only strictly partitioned, authority-ranked recall across 00-principles, "
            "02-spaces (cognition, hypotheses, safeguards, knowledge/assets, timeline, leverage, live_notes), "
            "and 01-memory evidence. For paraphrased, conceptual, or cross-time lookups, pass "
            "2-4 synonym or bilingual keyword variants in 'queries' for single-call server-side "
            "merge and deduplication. When searching for the user's own verbatim quotes or "
            "decisions without AI-reply dilution, pass role='user' (and context=1 for neighboring turns)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Primary search query string (required unless 'queries' is provided; "
                        "combined and deduplicated with 'queries' when both are given)."
                    ),
                },
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": RS.MAX_RECALL_QUERIES,
                    "description": (
                        "Optional batch of synonym/bilingual keyword variants (1..6 unique non-empty "
                        "variants total with 'query') merged and deduplicated server-side across "
                        "upper spaces and 01-memory. Pass 2-4 variants for paraphrased/conceptual lookups."
                    ),
                },
                "layers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional subset of layers (e.g. principles, cognition, hypotheses, "
                        "safeguards, knowledge, assets, timeline, leverage, live_notes, memory_evidence)."
                    ),
                },
                "domain": {
                    "type": "string",
                    "description": "Optional domain filter for upper-space layers.",
                },
                "role": {
                    "type": "string",
                    "description": (
                        "Optional 01-memory role filter (e.g. 'user', 'user,note', 'user,assistant'). "
                        "Pass role='user' for user verbatim quotes/decisions without AI-reply dilution."
                    ),
                },
                "source": {
                    "type": "string",
                    "description": "Optional 01-memory source platform filter (e.g. 'agy', 'dsh', 'apple-notes').",
                },
                "date_from": {
                    "type": "string",
                    "description": "Optional 01-memory inclusive start date (YYYY-MM-DD).",
                },
                "date_to": {
                    "type": "string",
                    "description": "Optional 01-memory inclusive end date (YYYY-MM-DD).",
                },
                "stream": {
                    "type": "string",
                    "description": "Optional 01-memory stream filter (e.g. 'dialogue', 'note').",
                },
                "context": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": RS.MAX_RECALL_CONTEXT,
                    "default": 0,
                    "description": (
                        "Optional 01-memory adjacent turn context window (0..3, default 0). "
                        "Pass context=1 with role='user' to include neighboring turns for reference."
                    ),
                },
                "limit_per_layer": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 5,
                    "description": "Result cap per upper-space layer.",
                },
                "memory_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 5,
                    "description": "Result cap for 01-memory evidence.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["auto", "fts", "hindsight", "hybrid"],
                    "default": "auto",
                    "description": "01-memory search mode (default 'auto').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "sb_preflight",
        "description": (
            "Read-only pre-action pitfall and redline check across safeguards checklist, "
            "review ledger, and principles before risky or consequential work."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Planned action, domain, or target topic to check (required).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 8,
                    "description": "Hit cap per preflight bucket.",
                },
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sb_trace",
        "description": (
            "Read-only exact verbatim or chronological traceback over 01-memory, daily digests, "
            "and personal timeline (modes: session, range, date, daily, get, timeline). "
            "Always preserves coordinates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["session", "range", "date", "daily", "get", "timeline"],
                    "description": (
                        "Exact traceback mode (required; 'daily' returns daily digest + post-cutoff "
                        "delta or live fallback when today's digest is absent)."
                    ),
                },
                "session_id": {"type": "string", "description": "Session ID (session/range/date/daily)."},
                "start": {"type": "string", "description": "Start time/date (range/timeline)."},
                "end": {"type": "string", "description": "End time/date (range/timeline)."},
                "date": {
                    "type": "string",
                    "description": (
                        "Date YYYY-MM-DD (required for date; optional for daily defaulting to "
                        "local today; range default date)."
                    ),
                },
                "include_delta": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "For mode='daily' (default true): include post-cutoff 01-memory entries "
                        "recorded after the digest cutoff."
                    ),
                },
                "coordinate": {
                    "type": "string",
                    "description": "Exact coordinate '<rel_path>#<entry_id>' (get).",
                },
                "source": {"type": "string", "description": "Source platform filter (range/date/daily)."},
                "stream": {"type": "string", "description": "Memory stream filter (session/range/date/daily)."},
                "role": {
                    "type": "string",
                    "description": "Role filter, e.g. 'user' or 'user,assistant'.",
                },
                "group_by_session": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Boolean input parameter to group mode='range' or mode='date' hits by session. "
                        "Note: 'session_summary' is a read-only output field in truncated/daily "
                        "responses, NOT an input parameter."
                    ),
                },
                "date_from": {"type": "string", "description": "Timeline start date YYYY-MM-DD."},
                "date_to": {"type": "string", "description": "Timeline end date YYYY-MM-DD."},
                "year": {"type": "string", "description": "Optional timeline year YYYY."},
                "domain": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional timeline domain tag filter(s).",
                },
                "level": {
                    "type": "string",
                    "enum": ["major", "normal", "all"],
                    "default": "all",
                    "description": "Timeline event level filter.",
                },
                "with_metrics": {
                    "type": "boolean",
                    "default": False,
                    "description": "Overlay co-axial record metrics on timeline.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Optional result cap. For mode='range', mode='date', and mode='daily' "
                        "(fallback/delta), defaults to 50 and is capped at 500 to keep responses "
                        "bounded; when truncated, use session_summary or narrow date/start/end/filters "
                        "instead of retrying the same wide query."
                    ),
                },
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sb_capture",
        "description": (
            "Controlled two-way-door fast-channel write ONLY: capture an explicit user thought "
            "(kind='thought') or record an explicit live preference (kind='pref'). Rejects all "
            "one-way-door operations and never touches 00-principles."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["thought", "pref"],
                    "description": "Fast-channel write kind: 'thought' or 'pref' (required).",
                },
                "text": {"type": "string", "description": "Thought text (for kind='thought')."},
                "coordinate": {
                    "type": "string",
                    "description": "Existing 01-memory coordinate to link (for kind='thought').",
                },
                "key": {
                    "type": "string",
                    "description": "Dot-separated preference key (required for kind='pref').",
                },
                "value": {
                    "type": "string",
                    "description": "Preference value (required for kind='pref').",
                },
                "source": {
                    "type": "string",
                    "description": "Source label (optional default 'mcp' for thought; required for pref).",
                },
                "note": {
                    "type": "string",
                    "description": "Optional audit note (for kind='pref').",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "Preview without writing disk (for kind='thought' or kind='pref').",
                },
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
    },
]

_KNOWN_TOOLS = frozenset(t["name"] for t in TOOL_DEFINITIONS)
_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    t["name"]: t["inputSchema"] for t in TOOL_DEFINITIONS if isinstance(t.get("inputSchema"), dict)
}


def _duration_ms(t0: float) -> int:
    return max(0, int((time.perf_counter() - t0) * 1000))


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise _InvalidParamsError(f"parameter '{key}' must be a string")
    cleaned = val.strip()
    return cleaned or None


def _req_str(args: dict[str, Any], key: str) -> str:
    val = _opt_str(args, key)
    if not val:
        raise _InvalidParamsError(f"parameter '{key}' is required and must be a non-empty string")
    return val


def _opt_pos_int(args: dict[str, Any], key: str, default: int) -> int:
    val = args.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise _InvalidParamsError(f"parameter '{key}' must be a positive integer")
    return val


def _opt_pos_int_or_none(args: dict[str, Any], key: str) -> int | None:
    val = args.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise _InvalidParamsError(f"parameter '{key}' must be a positive integer")
    return val


def _opt_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    val = args.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise _InvalidParamsError(f"parameter '{key}' must be a boolean")
    return val


def _opt_str_or_list(args: dict[str, Any], key: str) -> list[str] | str | None:
    val = args.get(key)
    if val is None:
        return None
    if isinstance(val, str):
        return val.strip() or None
    if isinstance(val, list):
        out: list[str] = []
        for item in val:
            if not isinstance(item, str):
                raise _InvalidParamsError(f"parameter '{key}' list items must be strings")
            s = item.strip()
            if s:
                out.append(s)
        return out or None
    raise _InvalidParamsError(f"parameter '{key}' must be a string or list of strings")


def _json_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _sanitize_error_message(
    exc: Exception,
    root: Path,
    vault: Path | None,
    secrets: tuple[str | None, ...] = (),
) -> str:
    msg = str(exc) or exc.__class__.__name__
    for secret in secrets:
        if secret and secret in msg:
            msg = msg.replace(secret, "[redacted]")
    for base in (vault, root):
        if base is not None:
            base_s = str(base)
            if base_s and base_s in msg:
                msg = msg.replace(base_s, "<repo>")
    return redact(msg, root)


def _relativize_path(raw_path: object, root: Path) -> object:
    if not isinstance(raw_path, str) or not raw_path:
        return raw_path
    p = Path(raw_path)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.name


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class SecondBrainMCPServer:
    """Stateless JSON-RPC 2.0 MCP server delegating to local core modules or a remote Hub HTTP API."""

    def __init__(
        self,
        repo_root: Path | None = None,
        *,
        vault: Path | None = None,
        caller: str | None = None,
        err_stream: TextIO | None = None,
        remote: bool = False,
        hub_url: str | None = None,
        read_token: str | None = None,
        ingest_token: str | None = None,
        timeout: float = _DEFAULT_REMOTE_TIMEOUT,
        allow_insecure_http: bool = False,
        audit_module: str = "mcp",
        allow_capture: bool = True,
        relativize_paths: bool = False,
        redirect_stdout: bool = True,
    ) -> None:
        self.repo_root = repo_root_of(repo_root)
        self.vault = vault.resolve() if vault is not None else None
        self.caller = caller
        self.err_stream = err_stream if err_stream is not None else sys.stderr
        self.audit_module = (audit_module or "mcp").strip() or "mcp"
        self.allow_capture = bool(allow_capture)
        self.relativize_paths = bool(relativize_paths)
        self.redirect_stdout = bool(redirect_stdout)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self.timeout = float(timeout)
        self.allow_insecure_http = bool(allow_insecure_http)
        self.remote = bool(remote or (hub_url is not None and str(hub_url).strip()))
        self.hub_url: str | None = None
        self.read_token: str | None = None
        self.ingest_token: str | None = None
        if self.remote:
            cfg = load_config(
                cli={
                    "hub_url": hub_url,
                    "read_token": read_token,
                    "ingest_token": ingest_token,
                },
                repo_root=self.repo_root,
            )
            self.hub_url = _validate_hub_url(cfg["hub_url"], allow_insecure_http=self.allow_insecure_http)
            self.read_token = cfg["read_token"]
            self.ingest_token = cfg["ingest_token"]

    def _secrets(self) -> tuple[str | None, ...]:
        return (self.read_token, self.ingest_token)

    def _remote_request(
        self,
        method: str,
        path: str,
        *,
        token: str | None,
        params: dict[str, str | list[str]] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        assert self.hub_url is not None
        url = self.hub_url + path
        if params:
            clean: dict[str, str | list[str]] = {}
            for k, v in params.items():
                if v is None or v == "":
                    continue
                if isinstance(v, list):
                    non_empty = [item for item in v if item is not None and item != ""]
                    if non_empty:
                        clean[k] = non_empty
                else:
                    clean[k] = v
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean, doseq=True)}"
        data: bytes | None = None
        headers = {
            "Accept": "application/json",
            "User-Agent": f"SecondBrain-MCP/{SERVER_VERSION}",
            "X-SecondBrain-Caller": AUDIT.detect_caller(self.caller),
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                err_raw = exc.read(4096).decode("utf-8", errors="replace")
                parsed = json.loads(err_raw) if err_raw.strip() else {}
                if isinstance(parsed, dict) and parsed.get("error"):
                    detail = str(parsed["error"])
            except Exception:
                detail = ""
            suffix = f": {detail}" if detail else ""
            raise _RemoteToolError(f"remote hub returned HTTP {exc.code}{suffix}") from None
        except urllib.error.URLError as exc:
            raise _RemoteToolError(f"remote hub unreachable: {exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise _RemoteToolError(f"remote hub request failed: {exc}") from None

        try:
            decoded = json.loads(raw)
        except ValueError as exc:
            raise _RemoteToolError("remote hub returned invalid JSON") from exc
        if not isinstance(decoded, dict):
            raise _RemoteToolError("remote hub returned unexpected JSON payload")
        return decoded

    def _audit(
        self,
        *,
        cmd: str,
        mode: str | None = None,
        fallback: str | None = None,
        hits: int | None = None,
        ok: bool = True,
        duration_ms: int | None = None,
    ) -> None:
        if self.remote and not (self.repo_root / ".runtime").is_dir():
            return
        AUDIT.record_access(
            self.repo_root,
            module=self.audit_module,
            cmd=cmd,
            mode=mode,
            fallback=fallback,
            hits=hits,
            ok=ok,
            duration_ms=duration_ms,
            caller=self.caller,
        )

    def _call_sb_brief(self, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        domain = _opt_str(args, "domain")
        topic = _opt_str(args, "topic")
        fmt = (_opt_str(args, "format") or "text").lower()
        if fmt not in _BRIEF_FORMATS:
            raise _InvalidParamsError("parameter 'format' must be 'text' or 'json'")
        if self.remote:
            qparams: dict[str, str] = {"format": fmt}
            if domain:
                qparams["domain"] = domain
            if topic:
                qparams["topic"] = topic
            resp = self._remote_request("GET", "/v1/brief", token=self.read_token, params=qparams)
            data = resp.get("result") if isinstance(resp.get("result"), dict) else resp
            scoped_hits = sum(len(v) for v in (data.get("scoped") or {}).values())
            hits = len(data.get("live_preferences") or []) + len(data.get("pinned_brief") or []) + scoped_hits
            mode = "scoped" if (domain or topic) else "compact"
            if fmt == "json":
                text = _json_text(data)
            else:
                text = resp.get("text") if isinstance(resp.get("text"), str) else RS.format_brief_text(data)
            return text, {"mode": mode, "hits": hits, "fallback": None}

        data = RS.brief(
            self.repo_root,
            vault=self.vault,
            domain=domain,
            topic=topic,
            record_audit=False,
        )
        scoped_hits = sum(len(v) for v in (data.get("scoped") or {}).values())
        hits = len(data.get("live_preferences") or []) + len(data.get("pinned_brief") or []) + scoped_hits
        mode = "scoped" if (domain or topic) else "compact"
        text = _json_text(data) if fmt == "json" else RS.format_brief_text(data)
        return text, {"mode": mode, "hits": hits, "fallback": None}

    def _call_sb_recall(self, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        query = _opt_str(args, "query")
        raw_queries = args.get("queries")
        if raw_queries is not None and not isinstance(raw_queries, list):
            raise _InvalidParamsError("parameter 'queries' must be an array of strings")
        layers = _opt_str_or_list(args, "layers")
        domain = _opt_str(args, "domain")
        role = _opt_str(args, "role")
        source = _opt_str(args, "source")
        raw_date_from = _opt_str(args, "date_from")
        raw_date_to = _opt_str(args, "date_to")
        stream = _opt_str(args, "stream")
        limit_per_layer = _opt_pos_int(args, "limit_per_layer", 5)
        memory_limit = _opt_pos_int(args, "memory_limit", 5)
        mode = (_opt_str(args, "mode") or "auto").lower()
        if mode not in _RECALL_MODES:
            raise _InvalidParamsError("parameter 'mode' must be one of: auto, fts, hindsight, hybrid")
        try:
            queries_list = RS.normalize_recall_queries(query, raw_queries)
            date_from = RS.validate_iso_date(raw_date_from, "date_from")
            date_to = RS.validate_iso_date(raw_date_to, "date_to")
            if date_from and date_to and date_from > date_to:
                raise ValueError("parameter 'date_from' must not be later than 'date_to'")
            context = RS.validate_recall_context(args.get("context"))
        except ValueError as exc:
            raise _InvalidParamsError(str(exc)) from None

        if self.remote:
            qparams: dict[str, str | list[str]] = {
                "q": queries_list[0],
                "limit_per_layer": str(limit_per_layer),
                "memory_limit": str(memory_limit),
                "mode": mode,
            }
            if len(queries_list) > 1:
                qparams["queries"] = queries_list[1:]
            if layers is not None:
                qparams["layers"] = ",".join(layers) if isinstance(layers, list) else layers
            if domain:
                qparams["domain"] = domain
            if role:
                qparams["role"] = role
            if source:
                qparams["source"] = source
            if date_from:
                qparams["date_from"] = date_from
            if date_to:
                qparams["date_to"] = date_to
            if stream:
                qparams["stream"] = stream
            if context > 0:
                qparams["context"] = str(context)
            data = self._remote_request("GET", "/v1/recall", token=self.read_token, params=qparams)
        else:
            data = RS.recall(
                self.repo_root,
                queries_list[0],
                queries=queries_list[1:] or None,
                vault=self.vault,
                layers=layers,
                domain=domain,
                role=role,
                source=source,
                date_from=date_from,
                date_to=date_to,
                stream=stream,
                context=context,
                limit_per_layer=limit_per_layer,
                memory_limit=memory_limit,
                mode=mode,
                record_audit=False,
            )
        fallback: str | None = None
        if data.get("upper_index_source") == "memory_fallback":
            fallback = "upper_memory_fallback"
        elif data.get("memory_status") == "memory_index_missing":
            fallback = "memory_index_missing"
        return _json_text(data), {
            "mode": mode,
            "hits": int(data.get("total_hits") or 0),
            "fallback": fallback,
        }

    def _call_sb_preflight(self, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        target = _req_str(args, "target")
        limit = _opt_pos_int(args, "limit", 8)
        if self.remote:
            data = self._remote_request(
                "GET",
                "/v1/preflight",
                token=self.read_token,
                params={"target": target, "limit": str(limit)},
            )
        else:
            data = RS.preflight(
                self.repo_root,
                target,
                vault=self.vault,
                limit=limit,
                record_audit=False,
            )
        fallback = "upper_memory_fallback" if data.get("upper_index_source") == "memory_fallback" else None
        return _json_text(data), {
            "mode": "safeguards+principles",
            "hits": int(data.get("total_hits") or 0),
            "fallback": fallback,
        }

    def _call_sb_trace(self, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        mode = _req_str(args, "mode").lower()
        if mode not in RS.TRACE_MODES:
            raise _InvalidParamsError("parameter 'mode' must be one of: " + ", ".join(RS.TRACE_MODES))
        session_id = _opt_str(args, "session_id")
        start = _opt_str(args, "start")
        end = _opt_str(args, "end")
        date = _opt_str(args, "date")
        coordinate = _opt_str(args, "coordinate")
        source = _opt_str(args, "source")
        stream = _opt_str(args, "stream")
        role = _opt_str(args, "role")
        group_by_session = _opt_bool(args, "group_by_session", False)
        include_delta = _opt_bool(args, "include_delta", True)
        date_from = _opt_str(args, "date_from")
        date_to = _opt_str(args, "date_to")
        raw_year = args.get("year")
        if raw_year is not None and (isinstance(raw_year, bool) or not isinstance(raw_year, (str, int))):
            raise _InvalidParamsError("parameter 'year' must be a string or integer")
        domain = _opt_str_or_list(args, "domain")
        level = (_opt_str(args, "level") or "all").lower()
        if level not in _TIMELINE_LEVELS:
            raise _InvalidParamsError("parameter 'level' must be one of: major, normal, all")
        with_metrics = _opt_bool(args, "with_metrics", False)
        limit = _opt_pos_int_or_none(args, "limit")

        if date is not None:
            try:
                date = RS.validate_iso_date(date, "date")
            except ValueError as exc:
                raise _InvalidParamsError(str(exc)) from None

        if mode == "session" and not session_id:
            raise _InvalidParamsError("parameter 'session_id' is required for mode='session'")
        if mode == "range" and (not start or not end):
            raise _InvalidParamsError("parameters 'start' and 'end' are required for mode='range'")
        if mode == "date" and not date:
            raise _InvalidParamsError("parameter 'date' is required for mode='date'")
        if mode == "get" and not coordinate:
            raise _InvalidParamsError("parameter 'coordinate' is required for mode='get'")

        if self.remote:
            qparams: dict[str, str] = {"mode": mode, "level": level}
            for k, v in (
                ("session_id", session_id),
                ("start", start),
                ("end", end),
                ("date", date),
                ("date_from", date_from),
                ("date_to", date_to),
                ("coordinate", coordinate),
                ("source", source),
                ("stream", stream),
                ("role", role),
            ):
                if v:
                    qparams[k] = v
            if raw_year is not None and str(raw_year).strip():
                qparams["year"] = str(raw_year).strip()
            if domain is not None:
                qparams["domain"] = ",".join(domain) if isinstance(domain, list) else domain
            if group_by_session:
                qparams["group_by_session"] = "1"
            if mode == "daily":
                qparams["include_delta"] = "1" if include_delta else "0"
            if with_metrics:
                qparams["with_metrics"] = "1"
            if limit is not None:
                qparams["limit"] = str(limit)
            data = self._remote_request("GET", "/v1/trace", token=self.read_token, params=qparams)
        else:
            data = RS.trace(
                self.repo_root,
                mode,
                vault=self.vault,
                session_id=session_id,
                start=start,
                end=end,
                date=date,
                date_from=date_from,
                date_to=date_to,
                year=raw_year,
                source=source,
                role=role,
                stream=stream,
                group_by_session=group_by_session,
                include_delta=include_delta,
                coordinate=coordinate,
                domain=domain,
                level=level,
                with_metrics=with_metrics,
                limit=limit,
                record_audit=False,
            )
        return _json_text(data), {
            "mode": mode,
            "hits": int(data.get("count") or 0),
            "fallback": "truncated" if data.get("truncated") else data.get("fallback"),
        }

    def _call_sb_capture(self, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        kind = _req_str(args, "kind").lower()
        if kind not in _CAPTURE_KINDS:
            raise _InvalidParamsError(
                "parameter 'kind' must be 'thought' or 'pref'; one-way-door writes are forbidden"
            )
        if kind == "thought":
            text = _opt_str(args, "text")
            coordinate = _opt_str(args, "coordinate")
            source = _opt_str(args, "source") or "mcp"
            dry_run = _opt_bool(args, "dry_run", False)
            if not text and not coordinate:
                raise _InvalidParamsError("kind='thought' requires 'text' or 'coordinate'")
            if not self.allow_capture:
                raise PermissionError(
                    "sb_capture is disabled on this read-only endpoint; "
                    "start the hub with --enable-ingest and send X-SecondBrain-Ingest-Token"
                )
            if self.remote:
                if not self.ingest_token:
                    raise _RemoteToolError(
                        "remote sb_capture requires ingest_token; this edge machine is read-only"
                    )
                body: dict[str, Any] = {"kind": "thought", "source": source, "dry_run": dry_run}
                if text is not None:
                    body["text"] = text
                if coordinate is not None:
                    body["coordinate"] = coordinate
                out = self._remote_request("POST", "/v1/capture", token=self.ingest_token, json_body=body)
                return _json_text(out), {
                    "mode": "thought_dry_run" if dry_run else "thought",
                    "hits": 1,
                    "fallback": None,
                }
            out = dict(
                KS.capture_thought(
                    text=text,
                    coordinate=coordinate,
                    repo_root=self.repo_root,
                    vault=self.vault,
                    source=source,
                    dry_run=dry_run,
                )
            )
            if self.relativize_paths and "incubator" in out:
                out["incubator"] = _relativize_path(out["incubator"], self.repo_root)
            return _json_text(out), {
                "mode": "thought_dry_run" if dry_run else "thought",
                "hits": 1,
                "fallback": None,
            }

        # kind == "pref"
        key = _req_str(args, "key")
        value = _req_str(args, "value")
        source = _req_str(args, "source")
        note = _opt_str(args, "note") or ""
        dry_run = _opt_bool(args, "dry_run", False)
        if not self.allow_capture:
            raise PermissionError(
                "sb_capture is disabled on this read-only endpoint; "
                "start the hub with --enable-ingest and send X-SecondBrain-Ingest-Token"
            )
        if self.remote:
            if not self.ingest_token:
                raise _RemoteToolError(
                    "remote sb_capture requires ingest_token; this edge machine is read-only"
                )
            body = {
                "kind": "pref",
                "key": key,
                "value": value,
                "source": source,
                "note": note,
                "dry_run": dry_run,
            }
            out = self._remote_request("POST", "/v1/capture", token=self.ingest_token, json_body=body)
            return _json_text(out), {
                "mode": "pref_dry_run" if dry_run else "pref",
                "hits": 1,
                "fallback": None,
            }
        out = dict(
            PREFS.set_pref(
                key,
                value,
                source=source,
                note=note,
                dry_run=dry_run,
                repo_root=self.repo_root,
                vault=self.vault,
            )
        )
        if self.relativize_paths and "path" in out:
            out["path"] = _relativize_path(out["path"], self.repo_root)
        return _json_text(out), {
            "mode": "pref_dry_run" if dry_run else "pref",
            "hits": 1,
            "fallback": None,
        }

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        schema = _TOOL_SCHEMAS.get(name)
        if schema is not None and schema.get("additionalProperties") is False:
            allowed_props = schema.get("properties") or {}
            unknown = sorted(set(args) - set(allowed_props))
            if unknown:
                raise _InvalidParamsError(f"Unknown parameter(s) for {name}: {', '.join(unknown)}")
        # Avoid mutating process-global sys.stdout when redirect_stdout=False (e.g. concurrent HTTP threads).
        cm: contextlib.AbstractContextManager[Any] = (
            contextlib.redirect_stdout(self.err_stream)
            if self.redirect_stdout
            else contextlib.nullcontext()
        )
        with cm:
            if name == "sb_brief":
                return self._call_sb_brief(args)
            if name == "sb_recall":
                return self._call_sb_recall(args)
            if name == "sb_preflight":
                return self._call_sb_preflight(args)
            if name == "sb_trace":
                return self._call_sb_trace(args)
            if name == "sb_capture":
                return self._call_sb_capture(args)
        raise _InvalidParamsError(f"unknown tool: {name}")

    def handle_request(self, req: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 object; return None for notifications."""
        if not isinstance(req, dict):
            return _rpc_error(None, ERR_INVALID_REQUEST, "Invalid Request: expected JSON object")

        is_notification = "id" not in req
        req_id = req.get("id")
        if not is_notification and (isinstance(req_id, bool) or not isinstance(req_id, (str, int, type(None)))):
            return _rpc_error(None, ERR_INVALID_REQUEST, "Invalid Request: invalid 'id' type")

        if req.get("jsonrpc") != "2.0":
            return _rpc_error(req_id, ERR_INVALID_REQUEST, "Invalid Request: 'jsonrpc' must be '2.0'")

        method = req.get("method")
        if not isinstance(method, str) or not method.strip():
            return _rpc_error(req_id, ERR_INVALID_REQUEST, "Invalid Request: 'method' must be a non-empty string")

        if method == "notifications/initialized" or (is_notification and method.startswith("notifications/")):
            return None

        if method == "initialize":
            params = req.get("params")
            requested_ver = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated_ver = (
                requested_ver
                if isinstance(requested_ver, str) and requested_ver in SUPPORTED_PROTOCOL_VERSIONS
                else PROTOCOL_VERSION
            )
            result = {
                "protocolVersion": negotiated_ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
            return None if is_notification else _rpc_result(req_id, result)

        if method == "ping":
            return None if is_notification else _rpc_result(req_id, {})

        if method == "tools/list":
            return None if is_notification else _rpc_result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            params = req.get("params")
            if not isinstance(params, dict):
                return None if is_notification else _rpc_error(
                    req_id, ERR_INVALID_PARAMS, "Invalid params: 'params' must be an object"
                )
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or tool_name not in _KNOWN_TOOLS:
                return None if is_notification else _rpc_error(
                    req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}"
                )
            raw_args = params.get("arguments")
            if raw_args is None:
                tool_args: dict[str, Any] = {}
            elif isinstance(raw_args, dict):
                tool_args = raw_args
            else:
                return None if is_notification else _rpc_error(
                    req_id, ERR_INVALID_PARAMS, "Invalid params: 'arguments' must be an object"
                )

            t0 = time.perf_counter()
            try:
                text, meta = self._dispatch_tool(tool_name, tool_args)
            except _InvalidParamsError as exc:
                self._audit(
                    cmd=tool_name,
                    mode="invalid_params",
                    fallback="invalid_params",
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                safe_msg = _sanitize_error_message(exc, self.repo_root, self.vault, self._secrets())
                return None if is_notification else _rpc_error(req_id, ERR_INVALID_PARAMS, safe_msg)
            except Exception as exc:
                safe_msg = _sanitize_error_message(exc, self.repo_root, self.vault, self._secrets())
                self._audit(
                    cmd=tool_name,
                    mode=None,
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                print(
                    f"[secondbrain-mcp] tool '{tool_name}' error ({exc.__class__.__name__}): {safe_msg}",
                    file=self.err_stream,
                    flush=True,
                )
                err_result = {
                    "content": [{"type": "text", "text": f"Error: {safe_msg}"}],
                    "isError": True,
                }
                return None if is_notification else _rpc_result(req_id, err_result)

            self._audit(
                cmd=tool_name,
                mode=meta.get("mode"),
                fallback=meta.get("fallback"),
                hits=meta.get("hits"),
                ok=True,
                duration_ms=_duration_ms(t0),
            )
            ok_result = {"content": [{"type": "text", "text": text}]}
            return None if is_notification else _rpc_result(req_id, ok_result)

        if is_notification:
            return None
        return _rpc_error(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def handle_line(self, raw_line: str) -> dict[str, Any] | None:
        text = raw_line.strip()
        if not text:
            return None
        try:
            payload = json.loads(text)
        except ValueError:
            return _rpc_error(None, ERR_PARSE, "Parse error: invalid JSON")
        return self.handle_request(payload)

    def serve(self, in_stream: TextIO | None = None, out_stream: TextIO | None = None) -> int:
        reader = in_stream if in_stream is not None else sys.stdin
        writer = out_stream if out_stream is not None else sys.stdout
        try:
            for raw_line in reader:
                if not raw_line.strip():
                    continue
                response = self.handle_line(raw_line)
                if response is None:
                    continue
                writer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                writer.flush()
        except (BrokenPipeError, KeyboardInterrupt):
            return 0
        return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m lever_secondbrain.mcp.server",
        description="SecondBrain pure-stdlib stdio MCP Server (local or remote HTTPS/HTTP proxy)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository root override (default: $SECONDBRAIN_ROOT, $SB_REPO_ROOT, or CWD/checkout)",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault directory override (default: $SB_VAULT or paths.toml)",
    )
    parser.add_argument(
        "--caller",
        default=None,
        help="Explicit audit caller label (default: $SB_CALLER or auto-detected)",
    )
    parser.add_argument(
        "--remote",
        action="store_true",
        help="Proxy MCP tools to a remote Hub HTTP(S) API using CLI/env/.runtime/hub.toml",
    )
    parser.add_argument(
        "--hub-url",
        default=None,
        help="Explicit remote Hub base URL (implies --remote)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=_DEFAULT_REMOTE_TIMEOUT,
        help="Remote HTTP request timeout in seconds (default: 30.0)",
    )
    parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow plaintext http:// to non-loopback hosts (also SECONDBRAIN_ALLOW_INSECURE_HTTP=1)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from lever_secondbrain.runtime.stdio import ensure_utf8_stdio

    ensure_utf8_stdio(include_stdin=True)
    args = _build_parser().parse_args(argv)
    env_root = (
        os.environ.get("SECONDBRAIN_ROOT", "").strip()
        or os.environ.get("SB_REPO_ROOT", "").strip()
    )
    env_vault = os.environ.get("SB_VAULT", "").strip()
    root = args.root if args.root is not None else (Path(env_root) if env_root else None)
    vault = args.vault if args.vault is not None else (Path(env_vault) if env_vault else None)
    caller = args.caller if args.caller is not None else os.environ.get("SB_CALLER")
    allow_insecure = bool(
        args.allow_insecure_http or _env_truthy(os.environ.get("SECONDBRAIN_ALLOW_INSECURE_HTTP"))
    )

    try:
        server = SecondBrainMCPServer(
            repo_root=root,
            vault=vault,
            caller=caller,
            remote=bool(args.remote),
            hub_url=args.hub_url,
            timeout=args.timeout,
            allow_insecure_http=allow_insecure,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return server.serve()


if __name__ == "__main__":
    sys.exit(main())
