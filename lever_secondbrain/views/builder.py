"""Build the derived 02-spaces/state views layer (daily digest, event index, hot memory card, timeline).

Inputs:
  * 01-memory entries of one day (roles ``user``, ``assistant``, and ``note``; ``record`` skipped
    from LLM dialogue and summarized deterministically on the timeline)
  * fact files used to calibrate the current state (evolution log, CHANGELOG.md, ops inventory)
  * the existing event index and hot memory card, so rows are updated instead of rebuilt blindly

All outputs are purely derived and can be rebuilt at any time. Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import datetime as dt
import errno
import json
import os
import re
import socket
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.capture.writer import load_paths, load_paths_config
from lever_secondbrain.query.reader import list_by_date
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import (
    EN_LIVE_NOTES_DIR_NAME,
    ZH_LIVE_NOTES_DIR_NAME,
    live_notes_dir as runtime_live_notes_dir,
    memory_dir as runtime_memory_dir,
    repo_root_of,
)
from lever_secondbrain.runtime.planes import (
    PlanePolicy,
    classify_path,
    is_entry_suppressed,
    load_suppressed_entries,
    resolve_planes,
    suppressed_state_hash as _planes_suppressed_state_hash,
)
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path, redact
from lever_secondbrain.runtime.toml_compat import load_toml_file
from lever_secondbrain.views import timeline as _timeline_mod
from lever_secondbrain.views.timeline import (
    DEFAULT_DOMAIN_TAGS,
    TIMELINE_DIR_NAMES,
    load_domain_config,
    upsert_day_events,
    year_path,
)

LLM = Callable[[str, str], str]

VIEW_ROLES = {"user", "assistant", "note"}
MAX_ENTRY_CHARS = 2000
MAX_FACT_CHARS = 30000
HOT_MAX_LINES = 35
DAILY_DIR_CANDIDATES = ("\u6bcf\u65e5\u4e8b\u8bb0", "daily", "daily-events")


class ViewsError(RuntimeError):
    pass


def views_dir(repo_root: Path, vault: Path | None = None) -> Path:
    from lever_secondbrain.runtime.paths import views_dir as resolve_views_dir

    return resolve_views_dir(repo_root, vault)


def vault_dir(repo_root: Path, vault: Path | None = None) -> Path:
    if vault is not None:
        return vault.resolve()
    return load_paths(repo_root)["vault"].resolve()


def evolution_log(repo_root: Path, vault: Path | None = None) -> Path:
    from lever_secondbrain.runtime.paths import resolve_text_file

    return resolve_text_file(repo_root, "changelog", "vault/evolution-log.md", vault)


def _path_has_non_ascii(path: Path, repo_root: Path | None = None) -> bool:
    check_path = path
    if repo_root is not None:
        try:
            check_path = path.resolve().relative_to(repo_root.resolve())
        except ValueError:
            check_path = path
    return not str(check_path).isascii()


def _configured_lang(repo_root: Path | None) -> str | None:
    if repo_root is None:
        return None
    raw = load_views_config(repo_root).get("lang")
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"zh", "en"}:
            return val
    return None


def daily_dir(vdir: Path, *, repo_root: Path | None = None, lang: str | None = None) -> Path:
    """Use an existing daily folder; otherwise pick a localized or English default."""
    if vdir.is_dir():
        for name in DAILY_DIR_CANDIDATES:
            candidate = vdir / name
            if candidate.is_dir():
                return candidate
        excluded_names = set(TIMELINE_DIR_NAMES) | {ZH_LIVE_NOTES_DIR_NAME, EN_LIVE_NOTES_DIR_NAME}
        if repo_root is not None:
            try:
                excluded_names.add(runtime_live_notes_dir(repo_root).name)
            except Exception:
                pass
        for child in sorted(vdir.iterdir()):
            if child.is_dir() and child.name not in excluded_names and not child.name.isascii():
                return child
    eff_lang = lang if lang in {"zh", "en"} else _configured_lang(repo_root)
    if eff_lang == "zh":
        return vdir / "\u6bcf\u65e5\u4e8b\u8bb0"
    if eff_lang == "en":
        return vdir / "daily"
    localized = _path_has_non_ascii(vdir, repo_root)
    return vdir / ("\u6bcf\u65e5\u4e8b\u8bb0" if localized else "daily")


def index_path(vdir: Path, *, repo_root: Path | None = None, lang: str | None = None) -> Path:
    localized = vdir / "\u4e8b\u4ef6\u603b\u68c0\u7d22\u8868.md"
    english = vdir / "event-index.md"
    if localized.exists():
        return localized
    if english.exists():
        return english
    eff_lang = lang if lang in {"zh", "en"} else _configured_lang(repo_root)
    if eff_lang == "zh":
        return localized
    if eff_lang == "en":
        return english
    if _path_has_non_ascii(vdir, repo_root):
        return localized
    return english


def hot_path(vdir: Path, *, repo_root: Path | None = None, lang: str | None = None) -> Path:
    localized = vdir / "\u70ed\u8bb0\u5fc6\u5361.md"
    english = vdir / "hot-memory.md"
    if localized.exists():
        return localized
    if english.exists():
        return english
    eff_lang = lang if lang in {"zh", "en"} else _configured_lang(repo_root)
    if eff_lang == "zh":
        return localized
    if eff_lang == "en":
        return english
    if _path_has_non_ascii(vdir, repo_root):
        return localized
    return english


def detect_lang(vdir: Path, requested: str | None, *, repo_root: Path | None = None) -> str:
    if requested in {"zh", "en"}:
        return requested
    cfg_lang = _configured_lang(repo_root)
    if cfg_lang is not None:
        return cfg_lang
    return "zh" if _path_has_non_ascii(vdir, repo_root) else "en"


def _tail_slice(text: str, limit: int | None) -> str:
    if limit is not None and len(text) > limit:
        # Keep the tail: fact logs append newest entries at the end.
        return "[... earlier content omitted ...]\n" + text[-limit:]
    return text


def _read(path: Path, limit: int | None = None) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return _tail_slice(text, limit)


def load_views_config(repo_root: Path) -> dict:
    path = repo_root / ".runtime" / "views.toml"
    if not path.is_file():
        return {}
    data = load_toml_file(path)
    section = data.get("views", data)
    return section if isinstance(section, dict) else {}


def collect_fact_files(repo_root: Path, vault: Path | None, extra: list[str] | None) -> list[Path]:
    files: list[Path] = [evolution_log(repo_root, vault), repo_root / "CHANGELOG.md"]
    cfg = load_views_config(repo_root)
    configured = cfg.get("fact_files", [])
    if isinstance(configured, list):
        files.extend(Path(os.path.expanduser(str(p))) for p in configured)
    env_files = os.environ.get("SB_VIEWS_FACT_FILES", "")
    files.extend(Path(os.path.expanduser(p.strip())) for p in env_files.split(os.pathsep) if p.strip())
    files.extend(Path(os.path.expanduser(p)) for p in (extra or []))
    out: list[Path] = []
    for f in files:
        f = f if f.is_absolute() else (repo_root / f)
        if f not in out:
            out.append(f)
    return out


def trim(text: str, limit: int = MAX_ENTRY_CHARS) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n[... trimmed {len(text) - limit} chars ...]"


def memory_dir_for(repo_root: Path, vault: Path) -> Path:
    cfg = load_paths_config(repo_root).get("text", {})
    name = Path(str(cfg.get("memory", "vault/01-memory"))).name
    direct = vault.resolve() / name
    if direct.is_dir():
        return direct
    # Fall back to whichever child looks like the memory layer.
    for child in sorted(vault.resolve().iterdir()) if vault.resolve().is_dir() else []:
        if child.is_dir() and child.name.startswith("01-"):
            return child
    return direct


def _entries_under(memory_dir: Path, date: str) -> list:
    from lever_secondbrain.query import reader

    hits = []
    if not memory_dir.is_dir():
        return hits
    for md in reader.iter_memory_files(memory_dir, date_from=date, date_to=date):
        hits.extend(reader._parse_file(md, memory_dir))
    hits = [h for h in hits if h.date == date]
    return sorted(hits, key=lambda h: (h.date, h.time))


def collect_day(
    date: str,
    repo_root: Path,
    vault: Path | None = None,
    *,
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Return compact bilateral entries for one day and role counts of all entries."""
    root = repo_root_of(repo_root)
    if vault is None:
        hits = list_by_date(date, repo_root=root)
    else:
        hits = _entries_under(memory_dir_for(root, vault), date)
    active_suppressed = suppressed if suppressed is not None else load_suppressed_entries(root)
    counts: dict[str, int] = {}
    entries = []
    for h in hits:
        if is_entry_suppressed(h.entry_id, h.coordinate, active_suppressed):
            continue
        body = _strip_meta(h.content)
        if has_stop_marker(h.content) or has_stop_marker(body):
            continue
        if h.role == "user" and is_injected_user_noise(body):
            continue
        counts[h.role] = counts.get(h.role, 0) + 1
        if h.role not in VIEW_ROLES:
            continue
        entries.append({
            "time": h.time,
            "role": h.role,
            "source": h.source,
            "coordinate": h.coordinate,
            "content": trim(redact(body, root)),
        })
    return entries, counts


def _strip_meta(content: str) -> str:
    lines = content.splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def cutoff_of(entries: list[dict]) -> str:
    return max((e["time"] for e in entries), default="")


_COORD_BACKTICK_SPLIT_RE = re.compile(r"(`[^\s`]+\.md#[A-Za-z0-9._:-]+`)")


def _redact_preserving_coords(text: str, root: Path) -> str:
    if not text:
        return ""
    parts = _COORD_BACKTICK_SPLIT_RE.split(text)
    return "".join(
        seg if idx % 2 == 1 else redact(seg, root)
        for idx, seg in enumerate(parts)
    )


def _is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (OSError, ValueError):
        return False


def build_prompt(
    date: str,
    lang: str,
    entries: list[dict],
    facts: list[tuple[str, str]],
    existing_index: str,
    existing_hot: str,
    existing_daily: str,
    cutoff: str,
    domain_tags: list[str] | None = None,
    repo_root: Path | None = None,
) -> tuple[str, str]:
    root = repo_root_of(repo_root)
    language = "Simplified Chinese" if lang == "zh" else "English"
    tags = list(domain_tags) if domain_tags else list(DEFAULT_DOMAIN_TAGS)
    tags_hint = ", ".join(tags)
    if lang == "zh":
        cols = "\u4e8b\u4ef6 | \u72b6\u6001 | \u9996\u6b21\u63d0\u51fa | \u6700\u8fd1\u66f4\u65b0 | \u4e00\u53e5\u8bdd\u73b0\u72b6 | \u5361\u70b9 / \u4e0b\u4e00\u6b65 | \u539f\u8bdd\u5750\u6807"
        daily_title = f"# \u6bcf\u65e5\u4e8b\u8bb0 {date}"
        index_title = "# \u4e8b\u4ef6\u603b\u68c0\u7d22\u8868"
        hot_title = "# \u70ed\u8bb0\u5fc6\u5361"
    else:
        cols = "Event | Status | First raised | Last updated | One-line current state | Blocker / next step | Source coordinates"
        daily_title = f"# Daily digest {date}"
        index_title = "# Event index"
        hot_title = "# Hot memory"
    system = (
        "You maintain a personal knowledge base's derived views layer. "
        "Return ONLY one JSON object with keys \"daily\" (string), \"event_index\" (string), "
        "\"hot_memory\" (string), and \"timeline_events\" (array of event objects). "
        "No code fences around the JSON. Write all Markdown content and event summaries in " + language + ". "
        "Be concise and factual. Never invent facts. Dialogue and notes are chronological process; "
        "fact files record finalized outcomes and WIN over dialogue for current state "
        "(renames, purchases, payments, deployments, version switches). "
        "A user message like 'agreed' refers to the assistant proposal right before it. "
        "Cite 01-memory coordinates exactly as given, in backticks."
    )
    lines = []
    for e in entries:
        raw_content = str(e.get("content", ""))
        if has_stop_marker(raw_content):
            continue
        if e.get("role") == "user" and is_injected_user_noise(raw_content):
            continue
        # Redact entry content only; keep coordinate untouched so anchors never break.
        safe_content = redact(raw_content, root)
        lines.append(f"[{e['time']}] {e['role']} ({e['source']}) coord={e['coordinate']}\n{safe_content}")
    dialogue = "\n\n".join(lines) if lines else "(no dialogue or note entries for this date)"
    safe_facts = [
        (name, _redact_preserving_coords(text, root))
        for name, text in facts
        if not has_stop_marker(text)
    ]
    fact_text = "\n\n".join(f"### FACT FILE: {name}\n{text}" for name, text in safe_facts) or "(none)"
    safe_index = _redact_preserving_coords(existing_index, root) if existing_index else ""
    safe_hot = _redact_preserving_coords(existing_hot, root) if existing_hot else ""
    safe_daily = _redact_preserving_coords(existing_daily, root) if existing_daily else ""
    user = f"""DATE: {date}
DIALOGUE CUTOFF (latest entry time of this date): {cutoff}

Produce three Markdown documents plus the structured timeline_events array.

1. "daily": the daily digest for {date}. Start with "{daily_title}". Right under the title add a line
   with the cutoff, e.g. "cutoff: {date} {cutoff}", and the generation is derived data. Then concise sections:
   main workstreams of the day across platforms, decisions the user made, open items / follow-ups.
   A few hundred words at most. Each item cites coordinates.

2. "event_index": the master cross-day event table. Start with "{index_title}" and use exactly these columns:
   | {cols} |
   Keep existing rows that are still relevant, update rows to the latest verified state (latest state overwrites
   prior process), and add new events from this date. Status is short (e.g. active, done, paused, planned).
   Merge duplicates. Keep it readable (prefer under ~30 rows).

3. "hot_memory": the one-screen hot memory card projected from the event index. Start with "{hot_title}".
   Keep it concise so it fits cleanly on one screen (no fixed item quota; include 0..N active workstreams, key recent decisions, and open blockers).

4. "timeline_events": JSON array of 0..N discrete factual events that happened on {date} (may be [] if nothing
   noteworthy happened; do not pad or invent events; omit high-frequency metric logs). Each object has:
   - "level": "major" (milestone, turning point, major decision or life event) or "normal" (regular concrete event)
   - "domain": one concise domain tag (prefer one of: {tags_hint})
   - "summary": concise single-line factual summary in {language}
   - "coordinates": array of exact 01-memory coordinate strings supporting this event
   - "assets": optional array of "asset://..." pointers ONLY if explicitly present in source entries (else omit or [])

=== DIALOGUE & NOTES OF {date} (roles user + assistant + note) ===
{dialogue}

=== FACT FILES (authoritative for current state) ===
{fact_text}

=== EXISTING EVENT INDEX ===
{safe_index or "(empty)"}

=== EXISTING HOT MEMORY ===
{safe_hot or "(empty)"}

=== EXISTING DAILY DIGEST FOR THIS DATE ===
{safe_daily or "(none)"}
"""
    return system, user


def _extract_json(text: str) -> dict:
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ViewsError("model response does not contain a JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise ViewsError(f"model response is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ViewsError("model response JSON is not an object")
    for key in ("daily", "event_index", "hot_memory"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ViewsError(f"model response missing non-empty '{key}'")
    raw_tl = data.get("timeline_events")
    if isinstance(raw_tl, list):
        data["timeline_events"] = raw_tl
    else:
        data["timeline_events"] = []
    return data


def _openai_settings(repo_root: Path) -> tuple[str, str, str]:
    """Resolve the Layer 02 model without requiring the caller to source any file.

    Per field, precedence is:
      1. explicit process environment SB_VIEWS_API_BASE / SB_VIEWS_API_KEY / SB_VIEWS_MODEL
      2. the unified default slot (process environment, then .runtime/models.env)
      3. legacy SB_VIEWS_* lines stored inside .runtime/models.env
      4. .runtime/views.toml (api_base, model)
    """
    from lever_secondbrain.runtime.models import file_legacy_views, load_models_file, resolve_tier

    cfg = load_views_config(repo_root)
    file_values = load_models_file(repo_root)
    unified = resolve_tier("default", repo_root, file_values=file_values)
    legacy = file_legacy_views(repo_root, file_values=file_values)
    base = os.environ.get("SB_VIEWS_API_BASE") or unified.base or legacy["base"] or str(cfg.get("api_base", "") or "")
    key = os.environ.get("SB_VIEWS_API_KEY") or unified.key or legacy["key"] or ""
    model = os.environ.get("SB_VIEWS_MODEL") or unified.model or legacy["model"] or str(cfg.get("model", "") or "")
    if not base or not key or not model:
        raise ViewsError(
            "no external model configured: fill .runtime/models.env (SB_MODEL_DEFAULT_BASE, "
            "SB_MODEL_DEFAULT_KEY, SB_MODEL_DEFAULT_MODEL) or set SB_VIEWS_API_BASE, "
            "SB_VIEWS_API_KEY and SB_VIEWS_MODEL"
        )
    return base.rstrip("/"), key, model


def _openai_custom_headers(repo_root: Path) -> dict[str, str]:
    """Resolve optional custom HTTP headers for Layer 02 model calls."""
    from lever_secondbrain.runtime.models import ModelConfigError, parse_headers_json, render_custom_headers, resolve_tier

    try:
        raw_env = (os.environ.get("SB_VIEWS_HEADERS") or "").strip()
        if raw_env:
            return render_custom_headers(parse_headers_json(raw_env, label="SB_VIEWS_HEADERS"))
        unified = resolve_tier("default", repo_root)
        return render_custom_headers(unified.headers)
    except ModelConfigError as exc:
        raise ViewsError(str(exc)) from None


_DROP_COORD_SENTINEL = "\x00SB_DROP_COORD\x00"
_BACKTICK_COORD_RE = re.compile(r"`([^`\r\n]+?\.md#[^`\s\r\n]+)`")
_PLACEHOLDER_COORD_ID_RE = re.compile(
    r"(?:^|[-_])(?:none|null|x{2,}|[0-9a-f]*xx+)$|^(?:\.\.\.|unknown|tbd|placeholder)$",
    re.I,
)
_HTTP_ERR_BODY_MAX_BYTES = 4096
# quota-ok: bounded sanitized HTTP error diagnostic snippet
_HTTP_ERR_SNIPPET_MAX_CHARS = 300
# quota-ok: bounded transient HTTP retry count for upstream OpenAI-compatible endpoints
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0)


def _is_placeholder_coordinate(coord: str) -> bool:
    if "#" not in coord:
        return True
    rel, eid = coord.split("#", 1)
    rel = rel.strip()
    eid = eid.strip()
    if not rel or not eid:
        return True
    if "..." in coord:
        return True
    return _PLACEHOLDER_COORD_ID_RE.search(eid) is not None


def _target_memory_dir(root: Path, vault: Path | None) -> Path:
    mdir = runtime_memory_dir(root, vault)
    if mdir.is_dir() or vault is None:
        return mdir
    return memory_dir_for(root, vault)


def _collect_valid_coordinates(
    root: Path,
    vault: Path | None = None,
    *,
    suppressed: tuple[frozenset[str], frozenset[str]] | None = None,
) -> set[str]:
    from lever_secondbrain.query import reader

    mdir = _target_memory_dir(root, vault)
    if not mdir.is_dir():
        return set()
    active_suppressed = suppressed if suppressed is not None else load_suppressed_entries(root)
    valid: set[str] = set()
    for md in reader.iter_memory_files(mdir, repo_root=root):
        for hit in reader._parse_file(md, mdir):
            if is_entry_suppressed(hit.entry_id, hit.coordinate, active_suppressed):
                continue
            valid.add(hit.coordinate)
    return valid


def _is_valid_coordinate(coord: str, valid_coords: set[str]) -> bool:
    cleaned = str(coord or "").strip()
    if not cleaned or _is_placeholder_coordinate(cleaned):
        return False
    return cleaned in valid_coords


_BACKTICK_SPAN_SPLIT_RE = re.compile(r"(`[^`\r\n]+`)")


def _cleanup_dropped_coord_line(line: str) -> str:
    if _DROP_COORD_SENTINEL not in line:
        return line
    indent_len = len(line) - len(line.lstrip(" \t"))
    indent = line[:indent_len]
    body = line[indent_len:]
    tok = re.escape(_DROP_COORD_SENTINEL)
    # Remove separators or empty parentheses wrapping dropped coordinates.
    for _ in range(4):
        prev = body
        body = re.sub(r"\(\s*(?:coords?:\s*)?" + tok + r"\s*\)", "", body, flags=re.I)
        body = re.sub(r"\[\s*" + tok + r"\s*\]", "", body)
        body = re.sub(r"\s*\u00b7\s*" + tok, "", body)
        body = re.sub(tok + r"\s*\u00b7\s*", "", body)
        body = re.sub(r"\s*[,;/\u3001]\s*" + tok, "", body)
        body = re.sub(tok + r"\s*[,;/\u3001]\s*", "", body)
        if body == prev:
            break
    body = body.replace(_DROP_COORD_SENTINEL, "")
    parts = _BACKTICK_SPAN_SPLIT_RE.split(body)
    body = "".join(
        seg if idx % 2 == 1 else re.sub(r"[ \t]{2,}", " ", seg)
        for idx, seg in enumerate(parts)
    ).rstrip()
    return (indent + body) if body else indent.rstrip()


def _sanitize_markdown_coordinates(
    text: str,
    valid_coords: set[str],
    dropped_occurrences: list[str],
) -> str:
    if not text:
        return text
    out_lines: list[str] = []
    for line in text.splitlines():
        def _repl(match: re.Match[str]) -> str:
            coord = match.group(1).strip()
            if _is_valid_coordinate(coord, valid_coords):
                return match.group(0)
            dropped_occurrences.append(coord)
            return _DROP_COORD_SENTINEL

        replaced = _BACKTICK_COORD_RE.sub(_repl, line)
        out_lines.append(_cleanup_dropped_coord_line(replaced))
    return "\n".join(out_lines)


def _sanitize_views_payload(
    data: dict,
    valid_coords: set[str],
) -> tuple[dict, int, list[str]]:
    dropped_occurrences: list[str] = []
    sanitized = dict(data)
    for key in ("daily", "event_index", "hot_memory"):
        sanitized[key] = _sanitize_markdown_coordinates(
            str(sanitized.get(key) or ""),
            valid_coords,
            dropped_occurrences,
        )

    cleaned_events: list = []
    for ev in sanitized.get("timeline_events") or []:
        if not isinstance(ev, dict):
            cleaned_events.append(ev)
            continue
        ev_copy = dict(ev)
        if "coordinates" in ev_copy:
            raw_coords = ev_copy.get("coordinates")
            if isinstance(raw_coords, str):
                items = [raw_coords]
            elif isinstance(raw_coords, (list, tuple)):
                items = list(raw_coords)
            else:
                items = []
            kept_coords: list[str] = []
            for item in items:
                c = re.sub(r"[\r\n]+", " ", str(item or "")).replace("`", "").strip()
                if not c:
                    continue
                if _is_valid_coordinate(c, valid_coords):
                    if c not in kept_coords:
                        kept_coords.append(c)
                else:
                    dropped_occurrences.append(c)
            ev_copy["coordinates"] = kept_coords
        cleaned_events.append(ev_copy)
    sanitized["timeline_events"] = cleaned_events

    unique_dropped: list[str] = []
    for item in dropped_occurrences:
        if item not in unique_dropped:
            unique_dropped.append(item)
    return sanitized, len(dropped_occurrences), unique_dropped


def _sanitize_http_error_body(exc: urllib.error.HTTPError, api_key: str, repo_root: Path) -> str:
    raw = b""
    try:
        raw = exc.read(_HTTP_ERR_BODY_MAX_BYTES) or b""
    except Exception:
        raw = b""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace")
    if api_key:
        text = text.replace(api_key, "[redacted]")
    text = redact(text, repo_root)
    collapsed = " ".join(text.split())
    if len(collapsed) > _HTTP_ERR_SNIPPET_MAX_CHARS:
        return collapsed[: _HTTP_ERR_SNIPPET_MAX_CHARS - 3].rstrip() + "..."
    return collapsed


def call_openai_compatible(
    system: str,
    user: str,
    repo_root: Path,
    timeout: int = 600,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
) -> str:
    base, key, model = _openai_settings(repo_root)
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + key,
        "User-Agent": "secondbrain-views/1.0 (OpenAI-compatible)",
    }
    headers.update(_openai_custom_headers(repo_root))
    body_bytes = json.dumps(payload).encode("utf-8")
    total_attempts = max(0, int(max_retries)) + 1
    body: dict | None = None

    for attempt in range(total_attempts):
        req = urllib.request.Request(
            base + "/chat/completions",
            data=body_bytes,
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            is_transient = status == 429 or (500 <= status < 600)
            if is_transient and attempt + 1 < total_attempts:
                if retry_delays:
                    delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                    if delay > 0:
                        time.sleep(delay)
                continue
            detail = _sanitize_http_error_body(exc, key, repo_root)
            msg = f"model endpoint returned HTTP {status}"
            if status == 400:
                msg += f" (prompt_chars={len(system) + len(user)})"
            if detail:
                msg += f": {detail}"
            raise ViewsError(msg) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            if attempt + 1 < total_attempts:
                if retry_delays:
                    delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                    if delay > 0:
                        time.sleep(delay)
                continue
            raise ViewsError(f"model endpoint request failed: {type(exc).__name__}") from None
        except ValueError as exc:
            raise ViewsError(f"model endpoint request failed: {type(exc).__name__}") from None

    if body is None:
        raise ViewsError("model endpoint request failed: no response body")
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ViewsError("model response has no message content") from None
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def model_label(repo_root: Path) -> str:
    try:
        base, _key, model = _openai_settings(repo_root)
    except ViewsError:
        return "unconfigured"
    host = re.sub(r"^https?://", "", base).split("/", 1)[0]
    return f"{model} @ {host}"


def views_lock_path(repo_root: Path) -> Path:
    return repo_root / ".runtime" / "locks" / "views.lock"


def suppressed_state_hash(repo_root: Path | None = None) -> str | None:
    return _planes_suppressed_state_hash(repo_root)


def _inspect_view_target(
    path: Path,
    *,
    policy: PlanePolicy,
) -> dict | None:
    if path.is_symlink():
        raise ViewsError(f"refusing to write view to symlink: {path}")
    plane = classify_path(path, policy=policy)
    if plane == "immutable":
        raise ViewsError(f"refusing to write view to immutable or protected path: {path}")
    if not path.exists():
        return None
    try:
        st = path.lstat()
    except OSError as exc:
        raise ViewsError(f"cannot stat existing view target {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise ViewsError(f"refusing to write view to symlink: {path}")
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise ViewsError(f"cannot inspect existing view target {path}: {exc}") from exc
    if plane == "curated":
        try:
            existing = raw_bytes.decode("utf-8").lstrip("\ufeff")
        except UnicodeDecodeError as exc:
            raise ViewsError(f"refusing to overwrite non-UTF-8 curated file: {path} ({exc})") from exc
        if not (
            existing.startswith("<!-- sb-views-1 derived")
            or existing.startswith("<!-- sb-timeline-1")
        ):
            raise ViewsError(f"refusing to overwrite non-derived curated file: {path}")
    return {
        "stat": (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size),
        "bytes": raw_bytes,
        "plane": plane,
    }


_STAT_UNKNOWN = object()
_TIMELINE_HOOK_LOCK = threading.Lock()


def _stat_tuple(path: Path) -> tuple[int, int, int, int] | None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise ViewsError(f"target path is a symlink: {path}")
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _create_new_exclusive(path: Path, payload: bytes) -> tuple[int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
            st = os.fstat(fh.fileno())
            staged_id = (st.st_dev, st.st_ino)
        try:
            os.link(tmp_path, path)
            return staged_id
        except FileExistsError:
            raise ViewsError(f"conflict: target file was created concurrently: {path}") from None
        except OSError as exc:
            if exc.errno not in {
                errno.EPERM,
                errno.ENOTSUP,
                getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                errno.EACCES,
                errno.EXDEV,
            }:
                raise
            open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                ex_fd = os.open(str(path), open_flags, 0o644)
            except FileExistsError:
                raise ViewsError(f"conflict: target file was created concurrently: {path}") from None
            fd_owned = True
            try:
                efh = os.fdopen(ex_fd, "wb")
                fd_owned = False
                with efh:
                    efh.write(payload)
                    efh.flush()
                    os.fsync(efh.fileno())
                    st_ex = os.fstat(efh.fileno())
                    return (st_ex.st_dev, st_ex.st_ino)
            except BaseException:
                if fd_owned:
                    try:
                        os.close(ex_fd)
                    except OSError:
                        pass
                try:
                    path.unlink()
                except OSError:
                    pass
                raise
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


def _replace_existing_atomic(path: Path, payload: bytes) -> tuple[int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
            st = os.fstat(fh.fileno())
            staged_id = (st.st_dev, st.st_ino)
        os.replace(tmp_path, path)
        return staged_id
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _commit_view_target(
    path: Path,
    text: str,
    expected_snap: dict | None,
    *,
    policy: PlanePolicy,
    committed: list[tuple[Path, dict | None, object, tuple[int, int] | None]] | None = None,
) -> tuple[int, int, int, int]:
    if path.is_symlink():
        raise ViewsError(f"refusing to write view to symlink: {path}")
    plane = classify_path(path, policy=policy)
    if plane == "immutable":
        raise ViewsError(f"refusing to write view to immutable or protected path: {path}")
    payload = (text if text.endswith("\n") else text + "\n").encode("utf-8")

    if expected_snap is None:
        if path.exists() or path.is_symlink():
            raise ViewsError(f"conflict: target file was created concurrently: {path}")
        staged_id = _create_new_exclusive(path, payload)
        commit_idx: int | None = None
        if committed is not None:
            commit_idx = len(committed)
            committed.append((path, expected_snap, _STAT_UNKNOWN, staged_id))
        post_stat = _stat_tuple(path)
        if post_stat is None:
            raise ViewsError(f"conflict: target file disappeared immediately after commit: {path}")
        if committed is not None and commit_idx is not None:
            committed[commit_idx] = (path, expected_snap, post_stat, staged_id)
        return post_stat

    try:
        st = path.lstat()
    except FileNotFoundError:
        raise ViewsError(f"conflict: target file disappeared before commit: {path}") from None
    except OSError as exc:
        raise ViewsError(f"cannot stat target file {path} before commit: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise ViewsError(f"conflict: target path became a symlink before commit: {path}")
    cur_stat = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    if cur_stat != expected_snap["stat"]:
        raise ViewsError(f"conflict: target file was modified or replaced concurrently: {path}")
    if plane == "curated":
        try:
            existing = path.read_bytes().decode("utf-8").lstrip("\ufeff")
        except (OSError, UnicodeDecodeError) as exc:
            raise ViewsError(f"conflict: cannot verify curated derived marker before commit: {path} ({exc})") from exc
        if not (
            existing.startswith("<!-- sb-views-1 derived")
            or existing.startswith("<!-- sb-timeline-1")
        ):
            raise ViewsError(f"conflict: curated target lost derived marker before commit: {path}")
    staged_id = _replace_existing_atomic(path, payload)
    commit_idx = None
    if committed is not None:
        commit_idx = len(committed)
        committed.append((path, expected_snap, _STAT_UNKNOWN, staged_id))
    post_stat = _stat_tuple(path)
    if post_stat is None:
        raise ViewsError(f"conflict: target file disappeared immediately after commit: {path}")
    if committed is not None and commit_idx is not None:
        committed[commit_idx] = (path, expected_snap, post_stat, staged_id)
    return post_stat


def _rollback_view_targets(
    committed: list[tuple[Path, dict | None, object] | tuple[Path, dict | None, object, tuple[int, int] | None]]
) -> None:
    errors: list[str] = []
    for entry in reversed(committed):
        if len(entry) == 4:
            path, pre_snap, post_stat, staged_id = entry
        else:
            path, pre_snap, post_stat = entry
            staged_id = None
        try:
            cur_stat = _stat_tuple(path)
        except (OSError, ViewsError) as exc:
            errors.append(f"rollback unverifiable (stat failed) for {path}: {exc}")
            continue
        if post_stat is _STAT_UNKNOWN:
            if cur_stat is None:
                if pre_snap is not None:
                    errors.append(f"rollback conflict: {path} disappeared concurrently")
                continue
            if staged_id is None:
                errors.append(f"rollback conflict: {path} post-write stat indeterminate and staged identity missing")
                continue
            if (cur_stat[0], cur_stat[1]) != staged_id:
                errors.append(
                    f"rollback conflict: {path} ownership mismatch ({(cur_stat[0], cur_stat[1])} != {staged_id})"
                )
                continue
        elif cur_stat is None:
            if post_stat is not None:
                errors.append(f"rollback conflict: {path} disappeared concurrently")
                continue
        elif cur_stat != post_stat:
            errors.append(f"rollback conflict: {path} was modified concurrently")
            continue

        try:
            if pre_snap is None:
                if cur_stat is not None:
                    path.unlink()
            else:
                _replace_existing_atomic(path, pre_snap["bytes"])
        except OSError as exc:
            errors.append(f"rollback failed for {path}: {exc}")
    if errors:
        raise ViewsError("rollback failed: " + "; ".join(errors))


def _atomic_write(
    path: Path,
    text: str,
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
) -> None:
    root = repo_root_of(repo_root)
    policy = resolve_planes(root, vault)
    with file_lock(views_lock_path(root)):
        snap = _inspect_view_target(path, policy=policy)
        _commit_view_target(path, text, snap, policy=policy)


def _header(lang: str, date: str, cutoff: str, *, suppressed_hash: str | None = None) -> str:
    stamp = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    supp_part = f" | suppressed_hash: {suppressed_hash}" if suppressed_hash else ""
    if lang == "zh":
        return (
            f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {date} "
            f"| cutoff: {date} {cutoff}{supp_part} | generated: {stamp} -->\n"
        )
    return (
        f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {date} "
        f"| cutoff: {date} {cutoff}{supp_part} | generated: {stamp} -->\n"
    )


def build_views(
    date: str,
    repo_root: Path | None = None,
    vault: Path | None = None,
    fact_files: list[str] | None = None,
    lang: str | None = None,
    dry_run: bool = False,
    llm: LLM | None = None,
) -> dict:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ViewsError("--date must be YYYY-MM-DD")
    root = repo_root_of(repo_root)
    vdir = views_dir(root, vault)
    language = detect_lang(vdir, lang, repo_root=root)
    initial_suppressed = load_suppressed_entries(root)
    initial_supp_hash = _planes_suppressed_state_hash(suppressed=initial_suppressed)
    entries, counts = collect_day(date, root, vault, suppressed=initial_suppressed)
    cutoff = cutoff_of(entries)
    facts: list[tuple[str, str]] = []
    missing: list[str] = []
    resolved_vault = vault.resolve() if vault is not None else None
    for f in collect_fact_files(root, vault, fact_files):
        check_base = resolved_vault if (resolved_vault is not None and _is_relative_to(f, resolved_vault)) else root
        if is_protected_path(f, check_base):
            continue
        if f.is_file():
            full_text = _read(f)
            if has_stop_marker(full_text):
                continue
            redacted_fact = _redact_preserving_coords(full_text, root)
            facts.append((f.name, _tail_slice(redacted_fact, MAX_FACT_CHARS)))
        else:
            missing.append(str(f))
    ddir = daily_dir(vdir, repo_root=root, lang=language)
    ipath = index_path(vdir, repo_root=root, lang=language)
    hpath = hot_path(vdir, repo_root=root, lang=language)
    dpath = ddir / f"{date}.md"
    tpath = year_path(vdir, date[:4], repo_root=root, lang=language)
    domain_tags, domain_map = load_domain_config(root)
    report: dict = {
        "date": date,
        "lang": language,
        "entries_used": len(entries),
        "role_counts": counts,
        "cutoff": f"{date} {cutoff}" if cutoff else None,
        "suppressed_hash": initial_supp_hash,
        "fact_files": [name for name, _ in facts],
        "missing_fact_files": missing,
        "outputs": {
            "daily": str(dpath),
            "event_index": str(ipath),
            "hot_memory": str(hpath),
            "timeline": str(tpath),
        },
        "timeline_events_written": 0,
        "sanitized_coords": 0,
        "dropped_invalid_coords": [],
        "dry_run": dry_run,
    }
    if dry_run:
        report["ok"] = True
        return report

    policy = resolve_planes(root, vault)
    for target_p in (dpath, ipath, hpath, tpath):
        _inspect_view_target(target_p, policy=policy)

    system, user = build_prompt(
        date,
        language,
        entries,
        facts,
        _read(ipath),
        _read(hpath),
        _read(dpath),
        cutoff,
        domain_tags=domain_tags,
        repo_root=root,
    )
    call = llm or (lambda s, u: call_openai_compatible(s, u, root))
    data = _extract_json(call(system, user))
    hot = data["hot_memory"].strip()
    if len(hot.splitlines()) > HOT_MAX_LINES:
        # One stricter retry; the card must fit on one screen.
        retry_user = user + (
            f"\n\nThe previous hot_memory had {len(hot.splitlines())} lines and overflowed one screen. "
            f"Regenerate all three documents and tighten hot_memory so it fits cleanly on one screen."
        )
        data = _extract_json(call(system, retry_user))
    valid_coords = _collect_valid_coordinates(root, vault, suppressed=initial_suppressed)
    data, sanitized_count, dropped_coords = _sanitize_views_payload(data, valid_coords)
    hot = data["hot_memory"].strip()

    with file_lock(views_lock_path(root)):
        current_supp_hash = _planes_suppressed_state_hash(repo_root=root)
        if current_supp_hash != initial_supp_hash:
            raise ViewsError(
                "conflict: logical suppression registry changed mid-generation; aborting view publish"
            )
        header = _header(language, date, cutoff, suppressed_hash=initial_supp_hash)
        daily_text = header + data["daily"].strip()
        index_text = header + data["event_index"].strip()
        hot_text = header + hot
        pre_snaps = [
            (dpath, _inspect_view_target(dpath, policy=policy), daily_text),
            (ipath, _inspect_view_target(ipath, policy=policy), index_text),
            (hpath, _inspect_view_target(hpath, policy=policy), hot_text),
        ]
        t_snap = _inspect_view_target(tpath, policy=policy)
        committed: list[tuple[Path, dict | None, object, tuple[int, int] | None]] = []
        timeline_written = False
        tl_write_attempted = False
        tl_staged_id: tuple[int, int] | None = None
        try:
            for target_p, snap, content_str in pre_snaps:
                _commit_view_target(target_p, content_str, snap, policy=policy, committed=committed)
            # Re-verify timeline target right before upsert_day_events in case another writer touched it.
            t_cur = _inspect_view_target(tpath, policy=policy)
            if (t_snap is None and t_cur is not None) or (
                t_snap is not None and (t_cur is None or t_cur["stat"] != t_snap["stat"])
            ):
                raise ViewsError(f"conflict: timeline target changed concurrently before commit: {tpath}")

            with _TIMELINE_HOOK_LOCK:
                orig_tl_write = _timeline_mod._atomic_write

                def _observed_tl_write(
                    target_p: Path,
                    content_str: str,
                    *args: object,
                    **kwargs: object,
                ) -> None:
                    nonlocal timeline_written, tl_write_attempted, tl_staged_id
                    is_target = target_p.resolve(strict=False) == tpath.resolve(strict=False)
                    if is_target:
                        tl_write_attempted = True
                    try:
                        orig_tl_write(target_p, content_str, *args, **kwargs)
                    finally:
                        if is_target:
                            try:
                                st_tl = target_p.lstat()
                                if not stat.S_ISLNK(st_tl.st_mode):
                                    tl_staged_id = (st_tl.st_dev, st_tl.st_ino)
                            except OSError:
                                tl_staged_id = None
                    if is_target:
                        timeline_written = True

                _timeline_mod._atomic_write = _observed_tl_write  # type: ignore[assignment]
                try:
                    tl_result = upsert_day_events(
                        date,
                        data.get("timeline_events", []),
                        repo_root=root,
                        vault=vault,
                        lang=language,
                        domain_map=domain_map,
                        refresh_week_metrics=True,
                    )
                finally:
                    _timeline_mod._atomic_write = orig_tl_write  # type: ignore[assignment]

            if timeline_written:
                tl_idx = len(committed)
                committed.append((tpath, t_snap, _STAT_UNKNOWN, tl_staged_id))
                t_post = _stat_tuple(tpath)
                if t_post is None:
                    raise ViewsError(f"conflict: timeline target disappeared immediately after commit: {tpath}")
                committed[tl_idx] = (tpath, t_snap, t_post, tl_staged_id)

            if not isinstance(tl_result, dict):
                raise ViewsError("timeline upsert returned non-dict result")
            if "path" not in tl_result or "written" not in tl_result:
                raise ViewsError("timeline upsert result missing required keys ('path', 'written')")
            raw_tl_path = tl_result["path"]
            raw_tl_written = tl_result["written"]
            if not isinstance(raw_tl_path, (str, Path)) or not str(raw_tl_path).strip():
                raise ViewsError(f"timeline upsert returned invalid path: {raw_tl_path!r}")
            if isinstance(raw_tl_written, bool) or not isinstance(raw_tl_written, int) or raw_tl_written < 0:
                raise ViewsError(f"timeline upsert returned invalid written count: {raw_tl_written!r}")
            if Path(raw_tl_path).resolve(strict=False) != tpath.resolve(strict=False):
                raise ViewsError(
                    f"timeline upsert path mismatch: expected {tpath}, got {raw_tl_path}"
                )
            tl_out_path = str(raw_tl_path)
            tl_written_count = raw_tl_written
        except BaseException as exc:
            if (tl_write_attempted or timeline_written) and not any(p == tpath for p, _, _, _ in committed):
                t_pre_stat = t_snap["stat"] if t_snap is not None else None
                try:
                    t_err_stat = _stat_tuple(tpath)
                except (OSError, ViewsError):
                    t_err_stat = _STAT_UNKNOWN
                if t_err_stat is _STAT_UNKNOWN or t_err_stat != t_pre_stat:
                    committed.append((tpath, t_snap, t_err_stat, tl_staged_id))
            try:
                _rollback_view_targets(committed)
            except ViewsError as rb_exc:
                raise ViewsError(f"{exc}; {rb_exc}") from exc
            raise

    report["suppressed_hash"] = initial_supp_hash
    report["outputs"]["timeline"] = tl_out_path
    report["timeline_events_written"] = tl_written_count
    report["sanitized_coords"] = sanitized_count
    report["dropped_invalid_coords"] = dropped_coords
    report["hot_memory_lines"] = len((header + hot).splitlines())
    report["ok"] = True
    return report
