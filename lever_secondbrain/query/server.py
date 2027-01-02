#!/usr/bin/env python3
"""Thin HTTP API over SecondBrain read/recall and optional controlled ingest/capture (Mode B).

GET  /health
GET  /v1/query?date=&start=&end=&stream=&source=&session=&q=&limit=
GET  /v1/session/<session_id>
GET  /v1/sessions?date=&source=&stream=
GET  /v1/entry?path=<rel_path>&id=<entry_id>
GET  /v1/brief?domain=&topic=&format=text|json
GET  /v1/recall?q=&queries=&layers=&domain=&role=&source=&date_from=&date_to=&stream=&context=&limit_per_layer=&memory_limit=&mode=auto|fts|hindsight|hybrid
GET  /v1/preflight?target=&limit=
GET  /v1/trace?mode=&session_id=&start=&end=&date=&include_delta=&coordinate=&level=&limit=&source=&stream=
POST /v1/ingest   (requires --enable-ingest + distinct ingest token)
POST /v1/capture  (requires --enable-ingest + distinct ingest token; fast-channel thought|pref only)
POST /mcp         (stateless MCP Streamable HTTP; read_token for reads, --enable-ingest + X-SecondBrain-Ingest-Token for sb_capture)

Bearer token auth via SECONDBRAIN_READ_TOKEN or --token-file. Binds 127.0.0.1 by default;
refuses a non-loopback bind without a token unless --allow-unauthenticated is given.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hmac
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from lever_secondbrain.capture.sync import default_incoming_dir, ingest_incoming
from lever_secondbrain.capture.writer import sanitize_slug
from lever_secondbrain.knowledge import store as KS
from lever_secondbrain.mcp.server import ERR_INVALID_REQUEST, ERR_PARSE, SecondBrainMCPServer
from lever_secondbrain.query.reader import get_by_coordinate, get_session, list_sessions, query_entries
from lever_secondbrain.recall import service as RS
from lever_secondbrain.recall import upper_index as UI
from lever_secondbrain.runtime import audit as AUDIT
from lever_secondbrain.runtime.paths import repo_root_of
from lever_secondbrain.runtime.privacy import redact, sensitive_kinds
from lever_secondbrain.runtime.stdio import ensure_utf8_stdio
from lever_secondbrain.state import prefs as PREFS

LOOPBACK = {"127.0.0.1", "::1", "localhost"}
MAX_INGEST_BYTES = 5 * 1024 * 1024
MAX_CAPTURE_BYTES = 256 * 1024
MAX_MCP_BYTES = 256 * 1024
# quota-ok: physical per-request HTTP response memory caps preventing OOM
MAX_QUERY_LIMIT = 500
MAX_RECALL_LIMIT_PER_LAYER = 50
MAX_RECALL_MEMORY_LIMIT = 100
MAX_PREFLIGHT_LIMIT = 50

_BRIEF_FORMATS = frozenset({"text", "json"})
_RECALL_MODES = frozenset({"auto", "fts", "hindsight", "hybrid"})
_TIMELINE_LEVELS = frozenset({"major", "normal", "all"})
_CAPTURE_KINDS = frozenset({"thought", "pref"})
_CALLER_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_LOG_QUERY_RE = re.compile(r"(/[^\s\"'\)?#;]*)[?#;][^\s\"'\)]*")


def _int(params: dict[str, str], key: str, default: int) -> int:
    try:
        return max(0, int(params.get(key, default)))
    except ValueError:
        return default


def _pos_int(params: dict[str, str], key: str, default: int) -> int:
    raw = params.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"parameter '{key}' must be a positive integer") from exc
    if val < 1:
        raise ValueError(f"parameter '{key}' must be >= 1")
    return val


def _opt_pos_int(params: dict[str, str], key: str) -> int | None:
    raw = params.get(key)
    if raw is None or not raw.strip():
        return None
    return _pos_int(params, key, 1)


def _bool_param(params: dict[str, str], key: str, default: bool = False) -> bool:
    raw = params.get(key)
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes"):
        return True
    if low in ("0", "false", "no"):
        return False
    raise ValueError(f"parameter '{key}' must be a boolean")


def _csv_param(qs: dict[str, list[str]], key: str) -> list[str] | None:
    raw_vals = qs.get(key)
    if not raw_vals:
        return None
    out: list[str] = []
    for item in raw_vals:
        for part in item.split(","):
            s = part.strip()
            if s:
                out.append(s)
    return out or None


def _duration_ms(t0: float) -> int:
    return max(0, int((time.perf_counter() - t0) * 1000))


def _safe_error(exc: Exception, root: Path, secrets: tuple[str | None, ...] = ()) -> str:
    msg = str(exc) or exc.__class__.__name__
    for secret in secrets:
        if secret and secret in msg:
            msg = msg.replace(secret, "[redacted]")
    root_s = str(root)
    if root_s and root_s in msg:
        msg = msg.replace(root_s, "<repo>")
    return redact(msg, root)


def _relativize_path(raw_path: object, root: Path) -> object:
    if not isinstance(raw_path, str) or not raw_path:
        return raw_path
    try:
        return Path(raw_path).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return raw_path


def _strip_query_from_path(raw_path: str) -> str:
    """Return only the path component without query string, path params, fragment, or raw session IDs."""
    parsed = urlparse(raw_path)
    path = parsed.path or "/"
    for sep in ("?", "#", ";"):
        if sep in path:
            path = path.split(sep, 1)[0]
    if path.startswith("/v1/session/") and len(path) > len("/v1/session/"):
        return "/v1/session/<id>"
    return path or "/"


def _sanitize_log_text(text: str, root: Path, secrets: tuple[str | None, ...] = ()) -> str:
    """Strip URL query strings, secrets, local repo paths, PII, and control newlines from stderr logs."""
    cleaned = _LOG_QUERY_RE.sub(r"\1", text)
    for secret in secrets:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "[redacted]")
    root_s = str(root)
    if root_s and root_s in cleaned:
        cleaned = cleaned.replace(root_s, "<repo>")
    cleaned = redact(cleaned, root)
    return cleaned.replace("\r", " ").replace("\n", " ")


def _scrub_mcp_response_secrets(response: dict[str, Any], secrets: tuple[str | None, ...]) -> None:
    """Defense-in-depth scrubbing of active HTTP auth tokens from MCP error text."""
    active = [s for s in secrets if s]
    if not active:
        return
    err = response.get("error")
    if isinstance(err, dict) and isinstance(err.get("message"), str):
        msg = err["message"]
        for secret in active:
            if secret in msg:
                msg = msg.replace(secret, "[redacted]")
        err["message"] = msg
    res = response.get("result")
    if isinstance(res, dict) and res.get("isError"):
        content = res.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    txt = item["text"]
                    for secret in active:
                        if secret in txt:
                            txt = txt.replace(secret, "[redacted]")
                    item["text"] = txt


def _token_matches(provided: str, expected: str) -> bool:
    """Constant-time token comparison safe against non-ASCII header values."""
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def make_handler(
    token: str | None,
    repo_root: Path | None,
    enable_ingest: bool = False,
    ingest_token: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    resolved_root = repo_root_of(repo_root)
    secret_tokens = (token, ingest_token)
    ingest_thread_lock = threading.Lock()

    class ReadOnlyHandler(BaseHTTPRequestHandler):
        server_version = "SecondBrainRead/1"

        def _send(
            self,
            status: int,
            payload: object,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(body)

        def _drain_oversized_body(self, length: int, max_bytes: int) -> None:
            """Discard up to a bounded cap of an oversized request body to avoid TCP RST on macOS."""
            to_drain = min(max(length, 0), max_bytes + 131072)
            remaining = to_drain
            while remaining > 0:
                try:
                    chunk = self.rfile.read(min(remaining, 65536))
                except OSError:
                    break
                if not chunk:
                    break
                remaining -= len(chunk)

        def _send_payload_too_large(
            self,
            length: int,
            max_bytes: int,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self._drain_oversized_body(length, max_bytes)
            self.close_connection = True
            headers = dict(extra_headers or {})
            headers["Connection"] = "close"
            self._send(
                413,
                {"error": "payload too large", "max_bytes": max_bytes},
                extra_headers=headers,
            )

        def _send_empty(
            self,
            status: int,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.end_headers()

        def _has_origin(self) -> bool:
            return bool(self.headers.get_all("Origin", []))

        def _authorized(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            return header.startswith("Bearer ") and _token_matches(header[7:].strip(), token)

        def _mcp_capture_authorized(self) -> bool:
            if not enable_ingest:
                return False
            if not ingest_token:
                return True  # only possible on loopback with --allow-unauthenticated
            raw = (self.headers.get("X-SecondBrain-Ingest-Token") or "").strip()
            return bool(raw) and _token_matches(raw, ingest_token)

        def _reject_mcp_method(self) -> None:
            if self._has_origin():
                self._send(403, {"error": "forbidden_origin"}, extra_headers={"Cache-Control": "no-store"})
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"}, extra_headers={"Cache-Control": "no-store"})
                return
            self._send(
                405,
                {"error": "method_not_allowed", "detail": "stateless MCP endpoint supports POST only"},
                extra_headers={"Allow": "POST", "Cache-Control": "no-store"},
            )

        def _handle_mcp(self) -> None:
            if self._has_origin():
                self._send(403, {"error": "forbidden_origin"}, extra_headers={"Cache-Control": "no-store"})
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"}, extra_headers={"Cache-Control": "no-store"})
                return
            can_capture = self._mcp_capture_authorized()
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0:
                self._send(400, {"error": "empty body"}, extra_headers={"Cache-Control": "no-store"})
                return
            if length > MAX_MCP_BYTES:
                self._send_payload_too_large(
                    length,
                    MAX_MCP_BYTES,
                    extra_headers={"Cache-Control": "no-store"},
                )
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": ERR_PARSE, "message": "Parse error: invalid JSON"}},
                    extra_headers={"Cache-Control": "no-store"},
                )
                return
            if not isinstance(payload, dict):
                self._send(
                    400,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": ERR_INVALID_REQUEST, "message": "Invalid Request: expected JSON object"},
                    },
                    extra_headers={"Cache-Control": "no-store"},
                )
                return

            err_buf = io.StringIO()
            try:
                mcp_srv = SecondBrainMCPServer(
                    repo_root=resolved_root,
                    caller=self._caller(),
                    err_stream=err_buf,
                    audit_module="mcp_http",
                    allow_capture=can_capture,
                    relativize_paths=True,
                    redirect_stdout=False,
                )
                response = mcp_srv.handle_request(payload)
            except Exception as exc:
                diag = err_buf.getvalue().strip()
                if diag:
                    for line in diag.splitlines():
                        if line.strip():
                            self.log_message("%s", line)
                self.log_message("internal error on /mcp: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"}, extra_headers={"Cache-Control": "no-store"})
                return

            diag = err_buf.getvalue().strip()
            if diag:
                for line in diag.splitlines():
                    if line.strip():
                        self.log_message("%s", line)

            if response is None:
                self._send_empty(202, extra_headers={"Cache-Control": "no-store"})
                return
            _scrub_mcp_response_secrets(response, secret_tokens)
            self._send(200, response, extra_headers={"Cache-Control": "no-store"})

        def _caller(self) -> str:
            raw = (self.headers.get("X-SecondBrain-Caller") or "").strip()
            return raw if _CALLER_RE.fullmatch(raw) else "http"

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
            AUDIT.record_access(
                resolved_root,
                module="http_api",
                cmd=cmd,
                mode=mode,
                fallback=fallback,
                hits=hits,
                ok=ok,
                duration_ms=duration_ms,
                caller=self._caller(),
            )

        def _handle_brief(self, params: dict[str, str]) -> None:
            t0 = time.perf_counter()
            try:
                domain = (params.get("domain") or "").strip() or None
                topic = (params.get("topic") or "").strip() or None
                fmt = (params.get("format") or "text").strip().lower()
                if fmt not in _BRIEF_FORMATS:
                    raise ValueError("parameter 'format' must be 'text' or 'json'")
                data = RS.brief(
                    repo_root=resolved_root,
                    domain=domain,
                    topic=topic,
                    record_audit=False,
                )
                scoped_hits = sum(len(v) for v in (data.get("scoped") or {}).values())
                hits = (
                    len(data.get("live_preferences") or [])
                    + len(data.get("pinned_brief") or [])
                    + scoped_hits
                )
                mode = "scoped" if (domain or topic) else "compact"
                payload = {
                    "format": fmt,
                    "text": RS.format_brief_text(data) if fmt == "text" else None,
                    "result": data,
                }
            except (ValueError, UI.UpperIndexError) as exc:
                self._audit(cmd="brief", fallback="bad_request", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                return
            except Exception as exc:
                self._audit(
                    cmd="brief",
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self.log_message("internal error on /v1/brief: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._audit(cmd="brief", mode=mode, hits=hits, ok=True, duration_ms=_duration_ms(t0))
            self._send(200, payload)

        def _handle_recall(self, params: dict[str, str], qs: dict[str, list[str]]) -> None:
            t0 = time.perf_counter()
            mode: str | None = None
            try:
                raw_queries = [*(qs.get("q") or []), *(qs.get("queries") or [])]
                queries_list = RS.normalize_recall_queries(None, raw_queries)
                layers = _csv_param(qs, "layers")
                domain = (params.get("domain") or "").strip() or None
                role = (params.get("role") or "").strip() or None
                source = (params.get("source") or "").strip() or None
                date_from = RS.validate_iso_date((params.get("date_from") or "").strip() or None, "date_from")
                date_to = RS.validate_iso_date((params.get("date_to") or "").strip() or None, "date_to")
                if date_from and date_to and date_from > date_to:
                    raise ValueError("parameter 'date_from' must not be later than 'date_to'")
                stream = (params.get("stream") or "").strip() or None
                raw_ctx = params.get("context")
                if raw_ctx is None or not raw_ctx.strip():
                    context = 0
                else:
                    try:
                        ctx_int = int(raw_ctx.strip())
                    except ValueError as exc:
                        raise ValueError(
                            f"parameter 'context' must be an integer between 0 and {RS.MAX_RECALL_CONTEXT}"
                        ) from exc
                    context = RS.validate_recall_context(ctx_int)
                limit_per_layer = min(_pos_int(params, "limit_per_layer", 5), MAX_RECALL_LIMIT_PER_LAYER)
                memory_limit = min(_pos_int(params, "memory_limit", 5), MAX_RECALL_MEMORY_LIMIT)
                mode = (params.get("mode") or "auto").strip().lower()
                if mode not in _RECALL_MODES:
                    raise ValueError("parameter 'mode' must be one of: auto, fts, hindsight, hybrid")
                data = RS.recall(
                    repo_root=resolved_root,
                    query=queries_list[0],
                    queries=queries_list[1:] or None,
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
                elif data.get("memory_status") in ("memory_index_missing", "hindsight_unavailable"):
                    fallback = str(data.get("memory_status"))
            except (ValueError, UI.UpperIndexError) as exc:
                self._audit(
                    cmd="recall",
                    mode=mode,
                    fallback="bad_request",
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                return
            except Exception as exc:
                self._audit(
                    cmd="recall",
                    mode=mode,
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self.log_message("internal error on /v1/recall: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._audit(
                cmd="recall",
                mode=mode,
                fallback=fallback,
                hits=int(data.get("total_hits") or 0),
                ok=True,
                duration_ms=_duration_ms(t0),
            )
            self._send(200, data)

        def _handle_preflight(self, params: dict[str, str]) -> None:
            t0 = time.perf_counter()
            try:
                target = (params.get("target") or "").strip()
                if not target:
                    raise ValueError("parameter 'target' is required and must be non-empty")
                limit = min(_pos_int(params, "limit", 8), MAX_PREFLIGHT_LIMIT)
                data = RS.preflight(
                    repo_root=resolved_root,
                    target=target,
                    limit=limit,
                    record_audit=False,
                )
                fallback = (
                    "upper_memory_fallback"
                    if data.get("upper_index_source") == "memory_fallback"
                    else None
                )
            except (ValueError, UI.UpperIndexError) as exc:
                self._audit(cmd="preflight", fallback="bad_request", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                return
            except Exception as exc:
                self._audit(
                    cmd="preflight",
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self.log_message("internal error on /v1/preflight: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._audit(
                cmd="preflight",
                mode="safeguards+principles",
                fallback=fallback,
                hits=int(data.get("total_hits") or 0),
                ok=True,
                duration_ms=_duration_ms(t0),
            )
            self._send(200, data)

        def _handle_trace(self, params: dict[str, str], qs: dict[str, list[str]]) -> None:
            t0 = time.perf_counter()
            mode: str | None = None
            try:
                mode = (params.get("mode") or "").strip().lower()
                if mode not in RS.TRACE_MODES:
                    raise ValueError("parameter 'mode' must be one of: " + ", ".join(RS.TRACE_MODES))
                session_id = (params.get("session_id") or "").strip() or None
                start = (params.get("start") or "").strip() or None
                end = (params.get("end") or "").strip() or None
                date = (params.get("date") or "").strip() or None
                date_from = (params.get("date_from") or "").strip() or None
                date_to = (params.get("date_to") or "").strip() or None
                year = (params.get("year") or "").strip() or None
                coordinate = (params.get("coordinate") or "").strip() or None
                source = (params.get("source") or "").strip() or None
                stream = (params.get("stream") or "").strip() or None
                role = (params.get("role") or "").strip() or None
                group_by_session = _bool_param(params, "group_by_session", False)
                include_delta = _bool_param(params, "include_delta", True)
                domain = _csv_param(qs, "domain")
                level = (params.get("level") or "all").strip().lower()
                if level not in _TIMELINE_LEVELS:
                    raise ValueError("parameter 'level' must be one of: major, normal, all")
                with_metrics = _bool_param(params, "with_metrics", False)
                limit = _opt_pos_int(params, "limit")

                if mode == "session" and not session_id:
                    raise ValueError("parameter 'session_id' is required for mode='session'")
                if mode == "range" and (not start or not end):
                    raise ValueError("parameters 'start' and 'end' are required for mode='range'")
                if mode == "date" and not date:
                    raise ValueError("parameter 'date' is required for mode='date'")
                if mode == "get" and not coordinate:
                    raise ValueError("parameter 'coordinate' is required for mode='get'")

                data = RS.trace(
                    repo_root=resolved_root,
                    mode=mode,
                    session_id=session_id,
                    start=start,
                    end=end,
                    date=date,
                    date_from=date_from,
                    date_to=date_to,
                    year=year,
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
            except (ValueError, UI.UpperIndexError) as exc:
                self._audit(
                    cmd="trace",
                    mode=mode or None,
                    fallback="bad_request",
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                return
            except Exception as exc:
                self._audit(
                    cmd="trace",
                    mode=mode or None,
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self.log_message("internal error on /v1/trace: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._audit(
                cmd="trace",
                mode=mode,
                fallback="truncated" if data.get("truncated") else data.get("fallback"),
                hits=int(data.get("count") or 0),
                ok=True,
                duration_ms=_duration_ms(t0),
            )
            self._send(200, data)

        def _handle_capture(self) -> None:
            if not self._ingest_authorized():
                self._send(401, {"error": "unauthorized"})
                return
            t0 = time.perf_counter()
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0:
                self._audit(cmd="capture", fallback="bad_request", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send(400, {"error": "empty body"})
                return
            if length > MAX_CAPTURE_BYTES:
                self._audit(cmd="capture", fallback="payload_too_large", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send_payload_too_large(length, MAX_CAPTURE_BYTES)
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._audit(cmd="capture", fallback="bad_request", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send(400, {"error": "invalid JSON"})
                return
            if not isinstance(payload, dict):
                self._audit(cmd="capture", fallback="bad_request", hits=0, ok=False, duration_ms=_duration_ms(t0))
                self._send(400, {"error": "body must be a JSON object"})
                return

            mode: str | None = None
            try:
                raw_kind = payload.get("kind")
                if not isinstance(raw_kind, str) or not raw_kind.strip():
                    raise ValueError("field 'kind' is required and must be 'thought' or 'pref'")
                kind = raw_kind.strip().lower()
                if kind not in _CAPTURE_KINDS:
                    raise ValueError("field 'kind' must be 'thought' or 'pref'; one-way-door writes are forbidden")

                raw_dry = payload.get("dry_run", False)
                if not isinstance(raw_dry, bool):
                    raise ValueError("field 'dry_run' must be a boolean")
                dry_run = raw_dry

                if kind == "thought":
                    mode = "thought_dry_run" if dry_run else "thought"
                    raw_text = payload.get("text")
                    if raw_text is not None and not isinstance(raw_text, str):
                        raise ValueError("field 'text' must be a string")
                    text = raw_text.strip() if isinstance(raw_text, str) and raw_text.strip() else None

                    raw_coord = payload.get("coordinate")
                    if raw_coord is not None and not isinstance(raw_coord, str):
                        raise ValueError("field 'coordinate' must be a string")
                    coordinate = raw_coord.strip() if isinstance(raw_coord, str) and raw_coord.strip() else None

                    raw_source = payload.get("source")
                    if raw_source is not None and not isinstance(raw_source, str):
                        raise ValueError("field 'source' must be a string")
                    source = (raw_source.strip() if isinstance(raw_source, str) and raw_source.strip() else "http-api")

                    raw_tags = payload.get("tags")
                    tags: list[str] = []
                    if raw_tags is not None:
                        if isinstance(raw_tags, str):
                            tags = [t.strip().lstrip("#") for t in raw_tags.split(",") if t.strip().lstrip("#")]
                        elif isinstance(raw_tags, list):
                            for item in raw_tags:
                                if not isinstance(item, str):
                                    raise ValueError("field 'tags' items must be strings")
                                cleaned = item.strip().lstrip("#")
                                if cleaned:
                                    tags.append(cleaned)
                        else:
                            raise ValueError("field 'tags' must be a string or list of strings")

                    if not text and not coordinate:
                        raise ValueError("kind='thought' requires 'text' or 'coordinate'")

                    if text and tags:
                        suffix = " ".join(f"#{t}" for t in tags if f"#{t}" not in text)
                        if suffix:
                            text = f"{text} {suffix}"

                    if dry_run:
                        body_preview = text or ""
                        if coordinate:
                            hit = KS.find_entry(coordinate, resolved_root, None)
                            if hit is None:
                                raise KS.KnowledgeError("coordinate not found in 01-memory: " + coordinate)
                            if not body_preview:
                                body_preview = KS.strip_meta(hit.content)
                        kinds = sensitive_kinds(body_preview, resolved_root)
                        if kinds:
                            raise KS.KnowledgeError(
                                "thought looks sensitive (" + ", ".join(kinds) + "); not placed in cognition"
                            )
                        out: dict[str, Any] = {
                            "status": "dry_run",
                            "kind": "thought",
                            "coordinate": coordinate,
                            "source": source,
                            "dry_run": True,
                        }
                    else:
                        out = KS.capture_thought(
                            text=text,
                            coordinate=coordinate,
                            repo_root=resolved_root,
                            source=source,
                        )
                        if "incubator" in out:
                            out["incubator"] = _relativize_path(out["incubator"], resolved_root)
                else:
                    mode = "pref_dry_run" if dry_run else "pref"
                    raw_key = payload.get("key")
                    raw_val = payload.get("value")
                    raw_src = payload.get("source")
                    raw_note = payload.get("note", "")
                    if not isinstance(raw_key, str) or not raw_key.strip():
                        raise ValueError("field 'key' is required and must be a non-empty string")
                    if not isinstance(raw_val, str) or not raw_val.strip():
                        raise ValueError("field 'value' is required and must be a non-empty string")
                    if not isinstance(raw_src, str) or not raw_src.strip():
                        raise ValueError("field 'source' is required and must be a non-empty string")
                    if raw_note is not None and not isinstance(raw_note, str):
                        raise ValueError("field 'note' must be a string")
                    out = PREFS.set_pref(
                        raw_key.strip(),
                        raw_val.strip(),
                        source=raw_src.strip(),
                        note=(raw_note or "").strip(),
                        dry_run=dry_run,
                        repo_root=resolved_root,
                    )
                    if "path" in out:
                        out["path"] = _relativize_path(out["path"], resolved_root)
            except (ValueError, UI.UpperIndexError, KS.KnowledgeError) as exc:
                self._audit(
                    cmd="capture",
                    mode=mode,
                    fallback="bad_request",
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                return
            except Exception as exc:
                self._audit(
                    cmd="capture",
                    mode=mode,
                    fallback=exc.__class__.__name__,
                    hits=0,
                    ok=False,
                    duration_ms=_duration_ms(t0),
                )
                self.log_message("internal error on /v1/capture: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._audit(cmd="capture", mode=mode, hits=1, ok=True, duration_ms=_duration_ms(t0))
            self._send(200, out)

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            params = {k: v[-1] for k, v in qs.items()}
            if self._has_origin():
                self._send(403, {"error": "forbidden_origin"}, extra_headers={"Cache-Control": "no-store"})
                return
            if url.path == "/health":
                self._send(200, {"ok": True, "read_only": not enable_ingest})
                return
            if url.path == "/mcp":
                self._reject_mcp_method()
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            if url.path == "/v1/brief":
                self._handle_brief(params)
                return
            if url.path == "/v1/recall":
                self._handle_recall(params, qs)
                return
            if url.path == "/v1/preflight":
                self._handle_preflight(params)
                return
            if url.path == "/v1/trace":
                self._handle_trace(params, qs)
                return
            if url.path == "/v1/query":
                try:
                    q_limit = max(0, min(_int(params, "limit", 100), MAX_QUERY_LIMIT))
                    if q_limit <= 0:
                        self._send(200, {"results": []})
                        return
                    hits = query_entries(
                        date=params.get("date"), start=params.get("start"), end=params.get("end"),
                        stream=params.get("stream"), source=params.get("source"), session=params.get("session"),
                        q=params.get("q"), limit=q_limit, repo_root=resolved_root,
                    )
                except ValueError as exc:
                    self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                    return
                except Exception as exc:
                    self.log_message("internal error on /v1/query: %s", _safe_error(exc, resolved_root, secret_tokens))
                    self._send(500, {"error": "internal_server_error"})
                    return
                self._send(200, {"results": [dataclasses.asdict(h) for h in hits]})
                return
            if url.path.startswith("/v1/session/"):
                try:
                    sid = unquote(url.path[len("/v1/session/"):])
                    hits = get_session(sid, stream=params.get("stream"), repo_root=resolved_root)
                except ValueError as exc:
                    self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                    return
                except Exception as exc:
                    self.log_message("internal error on /v1/session: %s", _safe_error(exc, resolved_root, secret_tokens))
                    self._send(500, {"error": "internal_server_error"})
                    return
                self._send(200, {"results": [dataclasses.asdict(h) for h in hits]})
                return
            if url.path == "/v1/sessions":
                try:
                    items = list_sessions(params.get("date"), params.get("source"), params.get("stream"), resolved_root)
                except ValueError as exc:
                    self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                    return
                except Exception as exc:
                    self.log_message("internal error on /v1/sessions: %s", _safe_error(exc, resolved_root, secret_tokens))
                    self._send(500, {"error": "internal_server_error"})
                    return
                self._send(200, {"results": items})
                return
            if url.path == "/v1/entry":
                if not params.get("path") or not params.get("id"):
                    self._send(400, {"error": "path and id are required"})
                    return
                try:
                    hit = get_by_coordinate(f"{params['path']}#{params['id']}", repo_root=resolved_root)
                except ValueError as exc:
                    self._send(400, {"error": _safe_error(exc, resolved_root, secret_tokens)})
                    return
                except Exception as exc:
                    self.log_message("internal error on /v1/entry: %s", _safe_error(exc, resolved_root, secret_tokens))
                    self._send(500, {"error": "internal_server_error"})
                    return
                if hit is None:
                    self._send(404, {"error": "not_found"})
                    return
                self._send(200, dataclasses.asdict(hit))
                return
            self._send(404, {"error": "not_found"})

        def _reject_write(self) -> None:
            if urlparse(self.path).path == "/mcp":
                self._reject_mcp_method()
                return
            if self._has_origin():
                self._send(403, {"error": "forbidden_origin"}, extra_headers={"Cache-Control": "no-store"})
                return
            self._send(405, {"error": "read_only"})

        def _ingest_authorized(self) -> bool:
            if not ingest_token:
                return True  # only possible on loopback with --allow-unauthenticated
            header = self.headers.get("Authorization", "")
            return header.startswith("Bearer ") and _token_matches(header[7:].strip(), ingest_token)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/mcp":
                self._handle_mcp()
                return
            if self._has_origin():
                self._send(403, {"error": "forbidden_origin"}, extra_headers={"Cache-Control": "no-store"})
                return
            if not enable_ingest:
                self._reject_write()
                return
            if path == "/v1/capture":
                self._handle_capture()
                return
            if path != "/v1/ingest":
                self._reject_write()
                return
            if not self._ingest_authorized():
                self._send(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0:
                self._send(400, {"error": "empty body"})
                return
            if length > MAX_INGEST_BYTES:
                self._send_payload_too_large(length, MAX_INGEST_BYTES)
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send(400, {"error": "invalid JSON"})
                return
            if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
                self._send(400, {"error": "body must be {machine_id, records: [...]}"})
                return
            try:
                machine = sanitize_slug(str(payload.get("machine_id") or ""), field="machine_id")
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
            records = payload["records"]
            try:
                serialized = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
                incoming = default_incoming_dir(resolved_root)
                folder = incoming / machine
                folder.mkdir(parents=True, exist_ok=True)
                stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                packet = folder / f"remote-{stamp}-{uuid.uuid4().hex[:8]}.jsonl"
                tmp_fd, tmp_name = tempfile.mkstemp(dir=str(folder), prefix=".remote-", suffix=".tmp")
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(tmp_fd, "wb") as fh:
                        fh.write(serialized)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_path, packet)
                except BaseException:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                    raise
                with ingest_thread_lock:
                    report = ingest_incoming(incoming, repo_root=resolved_root)
            except Exception as exc:
                self.log_message("internal error on /v1/ingest: %s", _safe_error(exc, resolved_root, secret_tokens))
                self._send(500, {"error": "internal_server_error"})
                return
            self._send(200 if report["ok"] else 422, {
                "ok": report["ok"],
                "received": len(records),
                "written": report["written"],
                "duplicates": report["duplicates"],
                "errors": report["errors"],
            })

        do_PUT = do_DELETE = do_PATCH = _reject_write  # noqa: N815

        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            if hasattr(code, "value"):
                code = code.value
            method = getattr(self, "command", None) or "-"
            raw_path = getattr(self, "path", None) or "-"
            clean_path = _strip_query_from_path(raw_path) if raw_path != "-" else "-"
            self.log_message("%s %s %s %s", method, clean_path, str(code), str(size))

        def log_message(self, fmt: str, *args: object) -> None:
            raw = fmt % args if args else fmt
            safe = _sanitize_log_text(raw, resolved_root, secret_tokens)
            sys.stderr.write("%s - %s\n" % (self.address_string(), safe))

    return ReadOnlyHandler


def build_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
    repo_root: Path | None = None,
    allow_unauthenticated: bool = False,
    enable_ingest: bool = False,
    ingest_token: str | None = None,
) -> ThreadingHTTPServer:
    if host not in LOOPBACK and not token and not allow_unauthenticated:
        raise ValueError("refusing non-loopback bind without a read token (set SECONDBRAIN_READ_TOKEN or --token-file)")
    if enable_ingest and not ingest_token and not (allow_unauthenticated and host in LOOPBACK):
        raise ValueError("refusing to enable ingest without an ingest token (SECONDBRAIN_INGEST_TOKEN or --ingest-token-file)")
    if enable_ingest and ingest_token and token and hmac.compare_digest(ingest_token, token):
        raise ValueError("ingest token must differ from the read-only token")
    return ThreadingHTTPServer((host, port), make_handler(token, repo_root, enable_ingest, ingest_token))


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="HTTP API for SecondBrain read/recall and optional ingest/capture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--token-file", type=Path, default=None, help="File containing the bearer token")
    parser.add_argument("--allow-unauthenticated", action="store_true")
    parser.add_argument("--root", type=Path, default=None, help="Repository root override")
    parser.add_argument(
        "--enable-ingest",
        action="store_true",
        help="Enable POST /v1/ingest and POST /v1/capture (off by default)",
    )
    parser.add_argument("--ingest-token-file", type=Path, default=None, help="File containing the ingest token")
    args = parser.parse_args(argv)
    token = None
    if args.token_file:
        token = args.token_file.read_text(encoding="utf-8").strip() or None
    token = token or os.environ.get("SECONDBRAIN_READ_TOKEN") or None
    ingest_token = None
    if args.ingest_token_file:
        ingest_token = args.ingest_token_file.read_text(encoding="utf-8").strip() or None
    ingest_token = ingest_token or os.environ.get("SECONDBRAIN_INGEST_TOKEN") or None
    try:
        server = build_server(
            args.host, args.port, token, args.root, args.allow_unauthenticated,
            enable_ingest=args.enable_ingest, ingest_token=ingest_token,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.allow_unauthenticated:
        print(
            "WARNING: --allow-unauthenticated is enabled; HTTP API authentication is disabled "
            "and personal SecondBrain data may be exposed to any reachable caller.",
            file=sys.stderr,
            flush=True,
        )
    if args.host not in LOOPBACK:
        print(
            f"WARNING: binding plaintext HTTP on non-loopback address {args.host!r}; "
            "for cross-network or public access you MUST place a TLS 443 reverse proxy or "
            "private encrypted tunnel (WireGuard / SSH / Tailscale) in front of a 127.0.0.1 bind.",
            file=sys.stderr,
            flush=True,
        )
    mode = "ingest enabled" if args.enable_ingest else "read-only"
    print(f"{mode} API on http://{args.host}:{server.server_address[1]} auth={'on' if token else 'off'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
