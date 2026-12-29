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
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.capture.writer import load_paths, load_paths_config
from lever_secondbrain.query.reader import list_by_date
from lever_secondbrain.runtime.privacy import has_stop_marker, is_protected_path, redact
from lever_secondbrain.runtime.toml_compat import load_toml_file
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


def repo_root_of(root: Path | None) -> Path:
    return (root or Path(__file__).resolve().parents[2]).resolve()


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
        for child in sorted(vdir.iterdir()):
            if child.is_dir() and child.name not in TIMELINE_DIR_NAMES and not child.name.isascii():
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


def collect_day(date: str, repo_root: Path, vault: Path | None = None) -> tuple[list[dict], dict[str, int]]:
    """Return compact bilateral entries for one day and role counts of all entries."""
    root = repo_root_of(repo_root)
    if vault is None:
        hits = list_by_date(date, repo_root=root)
    else:
        hits = _entries_under(memory_dir_for(root, vault), date)
    counts: dict[str, int] = {}
    entries = []
    for h in hits:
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


_COORD_BACKTICK_SPLIT_RE = re.compile(r"(`[^`\s]+\.md#[A-Za-z0-9._:-]+`)")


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


def call_openai_compatible(system: str, user: str, repo_root: Path, timeout: int = 600) -> str:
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
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ViewsError(f"model endpoint returned HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ViewsError(f"model endpoint request failed: {type(exc).__name__}") from None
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


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _header(lang: str, date: str, cutoff: str) -> str:
    stamp = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    if lang == "zh":
        return (
            f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {date} "
            f"| cutoff: {date} {cutoff} | generated: {stamp} -->\n"
        )
    return (
        f"<!-- sb-views-1 derived: rebuildable from 01-memory + fact files | date: {date} "
        f"| cutoff: {date} {cutoff} | generated: {stamp} -->\n"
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
    entries, counts = collect_day(date, root, vault)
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
        "fact_files": [name for name, _ in facts],
        "missing_fact_files": missing,
        "outputs": {
            "daily": str(dpath),
            "event_index": str(ipath),
            "hot_memory": str(hpath),
            "timeline": str(tpath),
        },
        "timeline_events_written": 0,
        "dry_run": dry_run,
    }
    if dry_run:
        report["ok"] = True
        return report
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
        hot = data["hot_memory"].strip()
    header = _header(language, date, cutoff)
    _atomic_write(dpath, header + data["daily"].strip())
    _atomic_write(ipath, header + data["event_index"].strip())
    _atomic_write(hpath, header + hot)
    tl_result = upsert_day_events(
        date,
        data.get("timeline_events", []),
        repo_root=root,
        vault=vault,
        lang=language,
        domain_map=domain_map,
        refresh_week_metrics=True,
    )
    report["outputs"]["timeline"] = tl_result["path"]
    report["timeline_events_written"] = tl_result["written"]
    report["hot_memory_lines"] = len((header + hot).splitlines())
    report["ok"] = True
    return report
