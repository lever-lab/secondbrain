"""Deterministic multi-scale personal timeline (yearly logs, milestones, co-axial metrics).

Stores derived chronological event streams under the 02-spaces/state timeline folder:
  * English default: ``timeline/<YYYY>.md`` and ``timeline/milestones.md``
  * Localized vault: ``\u65f6\u95f4\u8f74/<YYYY>.md`` and ``\u65f6\u95f4\u8f74/\u5927\u4e8b\u8bb0.md``

All operations are deterministic, lock-protected (``lever_secondbrain.runtime.filelock``), atomically written,
and purely derived from 01-memory + view extractions. Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

from lever_secondbrain.capture.writer import load_paths_config
from lever_secondbrain.query import reader as Q
from lever_secondbrain.runtime.filelock import file_lock
from lever_secondbrain.runtime.paths import repo_root_of, views_dir as resolve_views_dir
from lever_secondbrain.runtime.toml_compat import load_toml_file

TIMELINE_DIR_EN = "timeline"
TIMELINE_DIR_ZH = "\u65f6\u95f4\u8f74"
TIMELINE_DIR_NAMES = frozenset({TIMELINE_DIR_EN, TIMELINE_DIR_ZH})

MILESTONES_FILE_EN = "milestones.md"
MILESTONES_FILE_ZH = "\u5927\u4e8b\u8bb0.md"

LEVEL_MAJOR_EN = "major"
LEVEL_NORMAL_EN = "normal"
LEVEL_MAJOR_ZH = "\u91cd\u8981"
LEVEL_NORMAL_ZH = "\u5e38\u89c4"

DEFAULT_DOMAIN_TAGS: tuple[str, ...] = (
    "work",
    "engineering",
    "health",
    "life",
    "learning",
    "finance",
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR_RE = re.compile(r"^\d{4}$")
YEAR_FILE_RE = re.compile(r"^(\d{4})\.md$")
ISO_WEEK_HEAD_RE = re.compile(r"^###\s+(\d{4}-W\d{2})\s*$")
METRICS_LINE_RE = re.compile(
    r"^>\s*(?:Metrics\s*\((\d{4}-W\d{2})\)\s*:|\u672c\u5468\u6307\u6807\uff08(\d{4}-W\d{2})\uff09\uff1a)\s*(.+)$"
)
EVENT_LINE_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2})\s+\[([^\]]+)\]\s+\[#([^\]]+)\]\s+(.+)$")
TRAILING_REF_RE = re.compile(r"\s+\u00b7\s+`([^`]+)`$")
DOMAIN_STRIP_RE = re.compile(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+")
ASSET_URI_RE = re.compile(r"^asset://[^\s`]+$")

METRIC_KV_RE = re.compile(
    r"(?<![0-9A-Za-z_\-\u4e00-\u9fff])"
    r"([A-Za-z\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff]{0,23})"
    r"\s*[:=\uff1a]\s*"
    r"(-?\d+(?:\.\d+)?)"
    r"(?:[ \t]*((?:[A-Za-z%]{1,8}|[\u5c0f\u65f6\u5206\u949f\u6b65\u516c\u91cc\u6b21\u5143\u5ea6]{1,2})"
    r"(?![0-9A-Za-z_\-\u4e00-\u9fff]|\s*[:=\uff1a])))?"
)
IGNORED_METRIC_KEYS = frozenset({
    "id", "ts", "date", "time", "year", "month", "day", "version", "v", "schema",
})
DEFAULT_DIALOGUE_STREAMS = frozenset({"dialogue", "\u5bf9\u8bdd"})


class TimelineError(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class TimelineEvent:
    date: str
    level: str
    domain: str
    summary: str
    coordinates: tuple[str, ...] = ()
    assets: tuple[str, ...] = ()

    @property
    def year(self) -> str:
        return self.date[:4]

    @property
    def month(self) -> str:
        return self.date[:7]

    @property
    def iso_week(self) -> str:
        return iso_week_of(self.date)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "iso_week": self.iso_week,
            "level": self.level,
            "domain": self.domain,
            "summary": self.summary,
            "coordinates": list(self.coordinates),
            "assets": list(self.assets),
        }


def parse_iso_date(date_str: str) -> dt.date:
    text = (date_str or "").strip()
    if not DATE_RE.fullmatch(text):
        raise TimelineError(f"date must be YYYY-MM-DD, got {date_str!r}")
    try:
        return dt.date.fromisoformat(text)
    except ValueError as exc:
        raise TimelineError(f"invalid calendar date {date_str!r}: {exc}") from None


def iso_week_of(date_str: str) -> str:
    d = parse_iso_date(date_str)
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year:04d}-W{iso_week:02d}"


def iso_week_sort_key(week_label: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})-W(\d{2})", week_label)
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2)))


def iso_week_bounds(week_label: str) -> tuple[str, str]:
    iso_year, iso_week = iso_week_sort_key(week_label)
    if iso_year <= 0 or iso_week <= 0:
        raise TimelineError(f"invalid ISO week label: {week_label!r}")
    start = dt.date.fromisocalendar(iso_year, iso_week, 1)
    end = dt.date.fromisocalendar(iso_year, iso_week, 7)
    return start.isoformat(), end.isoformat()


def _path_has_non_ascii(path: Path, repo_root: Path | None = None) -> bool:
    check_path = path
    if repo_root is not None:
        try:
            check_path = path.resolve().relative_to(repo_root.resolve())
        except ValueError:
            check_path = path
    return not str(check_path).isascii()


def _configured_views_lang(repo_root: Path | None) -> str | None:
    if repo_root is None:
        return None
    raw = _load_views_toml(repo_root).get("lang")
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"zh", "en"}:
            return val
    return None


def timeline_dir(
    vdir: Path,
    *,
    repo_root: Path | None = None,
    lang: str | None = None,
) -> Path:
    """Resolve the timeline directory under views_dir, reusing an existing folder first."""
    zh = vdir / TIMELINE_DIR_ZH
    en = vdir / TIMELINE_DIR_EN
    if zh.is_dir():
        return zh
    if en.is_dir():
        return en
    eff_lang = lang if lang in {"zh", "en"} else _configured_views_lang(repo_root)
    if eff_lang == "zh":
        return zh
    if eff_lang == "en":
        return en
    localized = _path_has_non_ascii(vdir, repo_root)
    return zh if localized else en


def year_path(
    vdir: Path,
    year: int | str,
    *,
    repo_root: Path | None = None,
    lang: str | None = None,
) -> Path:
    ystr = str(year).strip()
    if not YEAR_RE.fullmatch(ystr):
        raise TimelineError(f"year must be YYYY, got {year!r}")
    return timeline_dir(vdir, repo_root=repo_root, lang=lang) / f"{ystr}.md"


def milestones_path(
    vdir: Path,
    *,
    repo_root: Path | None = None,
    lang: str | None = None,
) -> Path:
    tdir = timeline_dir(vdir, repo_root=repo_root, lang=lang)
    zh = tdir / MILESTONES_FILE_ZH
    en = tdir / MILESTONES_FILE_EN
    if zh.exists():
        return zh
    if en.exists():
        return en
    eff_lang = lang if lang in {"zh", "en"} else _configured_views_lang(repo_root)
    if eff_lang == "zh":
        return zh
    if eff_lang == "en":
        return en
    if _path_has_non_ascii(vdir, repo_root) or _path_has_non_ascii(tdir, repo_root):
        return zh
    return en


def detect_timeline_lang(
    vdir: Path,
    requested: str | None = None,
    *,
    repo_root: Path | None = None,
) -> str:
    if requested in {"zh", "en"}:
        return requested
    cfg_lang = _configured_views_lang(repo_root)
    if cfg_lang is not None:
        return cfg_lang
    tdir = timeline_dir(vdir, repo_root=repo_root)
    if _path_has_non_ascii(vdir, repo_root) or _path_has_non_ascii(tdir, repo_root):
        return "zh"
    return "en"


def _load_views_toml(repo_root: Path) -> dict[str, Any]:
    path = repo_root / ".runtime" / "views.toml"
    if not path.is_file():
        return {}
    data = load_toml_file(path)
    section = data.get("views", data)
    return section if isinstance(section, dict) else {}


def normalize_level(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text in {LEVEL_MAJOR_EN, LEVEL_MAJOR_ZH}:
        return LEVEL_MAJOR_EN
    return LEVEL_NORMAL_EN


def _clean_tag_chars(raw: Any) -> str:
    text = str(raw or "").strip().lstrip("#").strip()
    cleaned = DOMAIN_STRIP_RE.sub("", text)
    if not cleaned:
        return ""
    if cleaned.isascii():
        return cleaned.lower()
    return "".join(ch.lower() if ch.isascii() else ch for ch in cleaned)


def normalize_domain_tag(raw: Any, domain_map: dict[str, str] | None = None) -> str:
    cleaned = _clean_tag_chars(raw)
    if not cleaned:
        return "general"
    if domain_map:
        mapped = domain_map.get(cleaned.lower()) or domain_map.get(cleaned)
        if mapped:
            return mapped
    return cleaned


def load_domain_config(repo_root: Path) -> tuple[list[str], dict[str, str]]:
    """Return ``(preferred_domain_tags, alias_to_canonical_map)`` from ``.runtime/views.toml``.

    Supports either:
      * ``domain_tags = ["work", "engineering", ...]`` (list of strings), or
      * ``[views.domain_tags]`` table mapping canonical keys to custom/localized labels.
    Optional ``[views.domain_labels]`` table is also accepted as a key-to-label map.
    """
    cfg = _load_views_toml(repo_root)
    raw = cfg.get("domain_tags")
    extra_labels = cfg.get("domain_labels")

    tags: list[str] = []
    mapping: dict[str, str] = {}

    if isinstance(raw, dict):
        for k, v in raw.items():
            ck = _clean_tag_chars(k)
            cv = _clean_tag_chars(v) or ck
            if ck and cv:
                mapping[ck.lower()] = cv
                mapping[cv.lower()] = cv
                if cv not in tags:
                    tags.append(cv)
    elif isinstance(raw, list):
        for item in raw:
            ct = _clean_tag_chars(item)
            if ct and ct not in tags:
                tags.append(ct)

    if isinstance(extra_labels, dict):
        for k, v in extra_labels.items():
            ck = _clean_tag_chars(k)
            cv = _clean_tag_chars(v)
            if ck and cv:
                mapping[ck.lower()] = cv
                mapping[cv.lower()] = cv
                if not tags and cv not in tags:
                    tags.append(cv)

    if not tags:
        tags = list(DEFAULT_DOMAIN_TAGS)
    return tags, mapping


def sanitize_summary(raw: Any) -> str:
    text = str(raw or "")
    # Replace backticks so summaries can never mimic trailing middle-dot ref tokens.
    text = text.replace("`", "'")
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _clean_coords(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    items = [raw] if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple)) else [])
    out: list[str] = []
    for item in items:
        s = re.sub(r"[\r\n]+", " ", str(item or "")).replace("`", "").strip()
        if s and s not in out:
            out.append(s)
    return tuple(out)


def _clean_assets(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    items = [raw] if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple)) else [])
    out: list[str] = []
    for item in items:
        s = re.sub(r"[\r\n]+", "", str(item or "")).replace("`", "").strip()
        if ASSET_URI_RE.fullmatch(s) and s not in out:
            out.append(s)
    return tuple(out)


def sanitize_event(
    date: str,
    raw: Any,
    domain_map: dict[str, str] | None = None,
) -> TimelineEvent | None:
    """Validate and normalize a single raw event dict or TimelineEvent for ``date``."""
    parse_iso_date(date)
    if isinstance(raw, TimelineEvent):
        summary = sanitize_summary(raw.summary)
        if not summary:
            return None
        return TimelineEvent(
            date=date,
            level=normalize_level(raw.level),
            domain=normalize_domain_tag(raw.domain, domain_map),
            summary=summary,
            coordinates=_clean_coords(raw.coordinates),
            assets=_clean_assets(raw.assets),
        )
    if not isinstance(raw, dict):
        return None
    summary = sanitize_summary(raw.get("summary"))
    if not summary:
        return None
    return TimelineEvent(
        date=date,
        level=normalize_level(raw.get("level")),
        domain=normalize_domain_tag(raw.get("domain"), domain_map),
        summary=summary,
        coordinates=_clean_coords(raw.get("coordinates")),
        assets=_clean_assets(raw.get("assets")),
    )


def format_event_line(event: TimelineEvent, lang: str = "en") -> str:
    if lang == "zh":
        level_label = LEVEL_MAJOR_ZH if event.level == LEVEL_MAJOR_EN else LEVEL_NORMAL_ZH
    else:
        level_label = LEVEL_MAJOR_EN if event.level == LEVEL_MAJOR_EN else LEVEL_NORMAL_EN
    parts = [f"- {event.date} [{level_label}] [#{event.domain}] {event.summary}"]
    for coord in event.coordinates:
        parts.append(f"`{coord}`")
    for asset in event.assets:
        parts.append(f"`{asset}`")
    return " \u00b7 ".join(parts)


def parse_event_line(line: str) -> TimelineEvent | None:
    m = EVENT_LINE_RE.match(line.strip())
    if not m:
        return None
    date_str, raw_level, raw_domain, rest = m.group(1), m.group(2), m.group(3), m.group(4).strip()
    try:
        parse_iso_date(date_str)
    except TimelineError:
        return None

    peeled: list[str] = []
    body = rest
    while True:
        tm = TRAILING_REF_RE.search(body)
        if not tm:
            break
        peeled.append(tm.group(1).strip())
        body = body[: tm.start()].rstrip()
    peeled.reverse()

    coords: list[str] = []
    assets: list[str] = []
    for ref in peeled:
        if ASSET_URI_RE.fullmatch(ref):
            if ref not in assets:
                assets.append(ref)
        elif ref and ref not in coords:
            coords.append(ref)

    summary = sanitize_summary(body)
    if not summary:
        return None
    return TimelineEvent(
        date=date_str,
        level=normalize_level(raw_level),
        domain=normalize_domain_tag(raw_domain),
        summary=summary,
        coordinates=tuple(coords),
        assets=tuple(assets),
    )


def parse_timeline_text(text: str) -> tuple[list[TimelineEvent], dict[str, str]]:
    """Parse events and preserved weekly metric blockquote lines from a timeline file."""
    events: list[TimelineEvent] = []
    week_metrics: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        mm = METRICS_LINE_RE.match(line)
        if mm:
            wk = mm.group(1) or mm.group(2)
            if wk:
                week_metrics[wk] = line
            continue
        ev = parse_event_line(line)
        if ev is not None:
            events.append(ev)
    return events, week_metrics


def parse_timeline_file(path: Path) -> tuple[list[TimelineEvent], dict[str, str]]:
    if not path.is_file():
        return [], {}
    return parse_timeline_text(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 01-memory record metrics

def _memory_dir_for(repo_root: Path, vault: Path | None) -> Path:
    if vault is None:
        from lever_secondbrain.capture.writer import load_paths
        return load_paths(repo_root)["memory"].resolve()
    cfg = load_paths_config(repo_root).get("text", {})
    name = Path(str(cfg.get("memory", "vault/01-memory"))).name
    direct = vault.resolve() / name
    if direct.is_dir():
        return direct
    for child in sorted(vault.resolve().iterdir()) if vault.resolve().is_dir() else []:
        if child.is_dir() and child.name.startswith("01-"):
            return child
    return direct


def _dialogue_stream_names(repo_root: Path) -> set[str]:
    """Return normalized stream/folder names for dialogue (where role='record' is narration, not metrics)."""
    names = {name.lower() for name in DEFAULT_DIALOGUE_STREAMS}
    streams_cfg = load_paths_config(repo_root).get("streams", {})
    if isinstance(streams_cfg, dict):
        configured = str(streams_cfg.get("dialogue", "") or "").strip()
        if configured:
            names.add(configured.lower())
    return names


def _is_dialogue_record(hit: Q.MemoryHit, dialogue_names: set[str]) -> bool:
    stream = (hit.stream or "").strip().lower()
    if stream in dialogue_names:
        return True
    coord = (hit.coordinate or "").strip()
    if "/" in coord:
        first_dir = coord.split("/", 1)[0].strip().lower()
        if first_dir in dialogue_names:
            return True
    return False


def _read_record_hits(
    repo_root: Path,
    vault: Path | None = None,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[Q.MemoryHit]:
    """Read objective-stream role='record' entries through lever_secondbrain.query.reader.

    Dialogue-stream ``record`` entries store agent tool-call progress narration rather
    than objective metrics and are excluded from co-axial timeline metric summaries.
    """
    if vault is None:
        all_hits = Q.iter_all_entries(repo_root=repo_root, date_from=date_from, date_to=date_to)
    else:
        mem_dir = _memory_dir_for(repo_root, vault)
        files = Q._iter_memory_files(
            mem_dir, repo_root=repo_root, date_from=date_from, date_to=date_to
        )
        raw_hits: list[Q.MemoryHit] = []
        for md in files:
            raw_hits.extend(Q._parse_file(md, mem_dir))
        all_hits = sorted(raw_hits, key=Q._hit_sort_key)

    dialogue_names = _dialogue_stream_names(repo_root)
    records = Q.filter_roles(all_hits, {"record"})
    out: list[Q.MemoryHit] = []
    for hit in records:
        if _is_dialogue_record(hit, dialogue_names):
            continue
        if date_from and hit.date < date_from:
            continue
        if date_to and hit.date > date_to:
            continue
        out.append(hit)
    return out


def _strip_meta_comment(content: str) -> str:
    lines = (content or "").splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _extract_metric_values(content: str) -> list[tuple[str, float, str]]:
    """Deterministically extract numeric (key, value, unit) tuples from a record body."""
    body = _strip_meta_comment(content)
    if not body:
        return []
    pairs: list[tuple[str, float, str]] = []
    if body.startswith("{") and body.endswith("}"):
        try:
            obj = json.loads(body)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            for k, v in obj.items():
                key = str(k).strip()
                if not key or key.lower() in IGNORED_METRIC_KEYS:
                    continue
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    pairs.append((key, float(v), ""))
            if pairs:
                return pairs
    for m in METRIC_KV_RE.finditer(body):
        key = m.group(1).strip()
        if key.lower() in IGNORED_METRIC_KEYS:
            continue
        try:
            val = float(m.group(2))
        except ValueError:
            continue
        unit = (m.group(3) or "").strip()
        pairs.append((key, val, unit))
    return pairs


def _fmt_num(value: float) -> str:
    rounded = round(value, 2)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def _group_label(hit: Q.MemoryHit) -> str:
    stream = (hit.stream or "").strip()
    source = (hit.source or "").strip()
    if stream and source and stream != source:
        return f"{stream}/{source}"
    return source or stream or "record"


def _summarize_week_records(
    iso_week: str,
    hits: list[Q.MemoryHit],
    lang: str = "en",
) -> tuple[str, dict[str, Any]]:
    """Build both a deterministic single-line summary and structured stats for one ISO week."""
    by_group: dict[str, list[Q.MemoryHit]] = {}
    for hit in hits:
        by_group.setdefault(_group_label(hit), []).append(hit)

    parts: list[str] = []
    sources_count: dict[str, int] = {}
    aggregates: dict[str, dict[str, dict[str, Any]]] = {}

    for label in sorted(by_group):
        group_hits = by_group[label]
        sources_count[label] = len(group_hits)
        metric_buckets: dict[str, list[tuple[float, str]]] = {}
        for h in group_hits:
            for k, val, unit in _extract_metric_values(h.content):
                metric_buckets.setdefault(k, []).append((val, unit))

        metric_phrases: list[str] = []
        group_agg: dict[str, dict[str, Any]] = {}
        for k, vals in metric_buckets.items():
            nums = [v for v, _ in vals]
            unit = next((u for _, u in vals if u), "")
            avg_v = sum(nums) / len(nums)
            group_agg[k] = {
                "count": len(nums),
                "min": round(min(nums), 2),
                "max": round(max(nums), 2),
                "avg": round(avg_v, 2),
                "unit": unit,
            }
            if len(nums) == 1:
                metric_phrases.append(f"{k} {_fmt_num(nums[0])}{unit}")
            elif lang == "zh":
                metric_phrases.append(f"{k} \u5747 {_fmt_num(avg_v)}{unit}")
            else:
                metric_phrases.append(f"{k} avg {_fmt_num(avg_v)}{unit}")

        if group_agg:
            aggregates[label] = group_agg

        if lang == "zh":
            base = f"{label}\uff08{len(group_hits)} \u6761"
            if metric_phrases:
                base += "\uff1a" + "\uff0c".join(metric_phrases)
            base += "\uff09"
        else:
            unit_word = "record" if len(group_hits) == 1 else "records"
            base = f"{label} ({len(group_hits)} {unit_word}"
            if metric_phrases:
                base += ": " + ", ".join(metric_phrases)
            base += ")"
        parts.append(base)

    if lang == "zh":
        summary_body = "\uff1b".join(parts)
        blockquote = f"> \u672c\u5468\u6307\u6807\uff08{iso_week}\uff09\uff1a{summary_body}"
    else:
        summary_body = "; ".join(parts)
        blockquote = f"> Metrics ({iso_week}): {summary_body}"

    info = {
        "iso_week": iso_week,
        "count": len(hits),
        "summary": summary_body,
        "line": blockquote,
        "sources": sources_count,
        "aggregates": aggregates,
    }
    return blockquote, info


def build_week_metrics_line(
    iso_week: str,
    repo_root: Path,
    vault: Path | None = None,
    lang: str = "en",
) -> str | None:
    start, end = iso_week_bounds(iso_week)
    hits = _read_record_hits(repo_root, vault, date_from=start, date_to=end)
    if not hits:
        return None
    line, _ = _summarize_week_records(iso_week, hits, lang=lang)
    return line


def collect_metrics_overlay(
    repo_root: Path,
    vault: Path | None = None,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """Collect structured 01-memory role='record' metrics grouped by ISO week and date."""
    hits = _read_record_hits(repo_root, vault, date_from=date_from, date_to=date_to)
    by_week_hits: dict[str, list[Q.MemoryHit]] = {}
    by_date_hits: dict[str, list[Q.MemoryHit]] = {}
    for hit in hits:
        try:
            wk = iso_week_of(hit.date)
        except TimelineError:
            continue
        by_week_hits.setdefault(wk, []).append(hit)
        by_date_hits.setdefault(hit.date, []).append(hit)

    by_week: list[dict[str, Any]] = []
    for wk in sorted(by_week_hits, key=iso_week_sort_key):
        _, info = _summarize_week_records(wk, by_week_hits[wk], lang=lang)
        by_week.append(info)

    by_date: list[dict[str, Any]] = []
    for d in sorted(by_date_hits):
        day_records = []
        for h in by_date_hits[d]:
            vals = {k: v for k, v, _ in _extract_metric_values(h.content)}
            day_records.append({
                "time": h.time,
                "stream": h.stream,
                "source": h.source,
                "coordinate": h.coordinate,
                "content": _strip_meta_comment(h.content),
                "values": vals,
            })
        by_date.append({
            "date": d,
            "iso_week": iso_week_of(d),
            "count": len(day_records),
            "records": day_records,
        })

    return {
        "total_records": len(hits),
        "by_week": by_week,
        "by_date": by_date,
    }


# ------------------------------------------------------------------ locking & rendering

@contextlib.contextmanager
def _timeline_lock(repo_root: Path):
    lock_path = repo_root / ".runtime" / "locks" / "timeline.lock"
    with file_lock(lock_path):
        yield


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if content.endswith("\n") else content + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def render_year_timeline(
    year: str,
    events: Iterable[TimelineEvent],
    *,
    week_metrics: dict[str, str] | None = None,
    lang: str = "en",
) -> str:
    """Render one Gregorian year's timeline grouped by YYYY-MM and ISO YYYY-Www."""
    stamp = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    header = (
        f"<!-- sb-timeline-1 derived: rebuildable from 01-memory; "
        f"manual edits will be overwritten on rebuild | year: {year} | updated: {stamp} -->"
    )
    title = f"# {year} \u5e74\u65f6\u95f4\u8f74" if lang == "zh" else f"# Timeline {year}"
    lines: list[str] = [header, title]

    # Group strictly by Gregorian month, then by ISO week in chronological order.
    by_month: dict[str, dict[str, list[TimelineEvent]]] = {}
    for ev in events:
        if ev.year != year:
            continue
        by_month.setdefault(ev.month, {}).setdefault(ev.iso_week, []).append(ev)

    metrics_map = week_metrics or {}
    for month in sorted(by_month):
        lines.append("")
        lines.append(f"## {month}")
        weeks = by_month[month]
        for wk in sorted(weeks, key=iso_week_sort_key):
            lines.append("")
            lines.append(f"### {wk}")
            if wk in metrics_map and metrics_map[wk].strip():
                lines.append(metrics_map[wk].strip())
            # Sort by date ascending; Python's sort is stable for same-date items.
            for ev in sorted(weeks[wk], key=lambda item: item.date):
                lines.append(format_event_line(ev, lang=lang))

    return "\n".join(lines) + "\n"


def upsert_day_events(
    date: str,
    raw_events: Iterable[Any],
    *,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    domain_map: dict[str, str] | None = None,
    refresh_week_metrics: bool = True,
) -> dict[str, Any]:
    """Idempotently replace all timeline events for ``date`` in ``<YYYY>.md``."""
    parse_iso_date(date)
    root = repo_root_of(repo_root)
    vdir = resolve_views_dir(root, vault)
    language = detect_timeline_lang(vdir, lang, repo_root=root)
    if domain_map is None:
        _, domain_map = load_domain_config(root)

    cleaned: list[TimelineEvent] = []
    seen_keys: set[tuple[Any, ...]] = set()
    for item in raw_events or []:
        ev = sanitize_event(date, item, domain_map=domain_map)
        if ev is None:
            continue
        dedup_key = (ev.level, ev.domain, ev.summary, ev.coordinates, ev.assets)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        cleaned.append(ev)

    year = date[:4]
    target_week = iso_week_of(date)
    ypath = year_path(vdir, year, repo_root=root, lang=language)

    with _timeline_lock(root):
        existed = ypath.is_file()
        existing_events, week_metrics = parse_timeline_file(ypath) if existed else ([], {})
        removed = sum(1 for ev in existing_events if ev.date == date)
        kept = [ev for ev in existing_events if ev.date != date]

        if not cleaned and not existed:
            return {
                "ok": True,
                "date": date,
                "year": year,
                "iso_week": target_week,
                "path": str(ypath),
                "written": 0,
                "removed": 0,
                "file_updated": False,
                "week_metrics": None,
            }

        week_line: str | None = None
        if refresh_week_metrics:
            week_line = build_week_metrics_line(target_week, root, vault=vault, lang=language)
            if week_line:
                week_metrics[target_week] = week_line
            else:
                week_metrics.pop(target_week, None)

        if not cleaned and removed == 0:
            # No events added or removed for this day; only rewrite if target week exists and metrics changed.
            target_week_in_kept = any(ev.iso_week == target_week for ev in kept)
            if not target_week_in_kept:
                return {
                    "ok": True,
                    "date": date,
                    "year": year,
                    "iso_week": target_week,
                    "path": str(ypath),
                    "written": 0,
                    "removed": 0,
                    "file_updated": False,
                    "week_metrics": week_line,
                }

        merged = kept + cleaned
        rendered = render_year_timeline(
            year,
            merged,
            week_metrics=week_metrics,
            lang=language,
        )
        _atomic_write(ypath, rendered)

    return {
        "ok": True,
        "date": date,
        "year": year,
        "iso_week": target_week,
        "path": str(ypath),
        "written": len(cleaned),
        "removed": removed,
        "file_updated": True,
        "week_metrics": week_line,
    }


def _list_year_files(tdir: Path) -> list[tuple[str, Path]]:
    if not tdir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for child in sorted(tdir.iterdir()):
        if not child.is_file():
            continue
        m = YEAR_FILE_RE.fullmatch(child.name)
        if m:
            found.append((m.group(1), child))
    return found


def render_milestones(events: Iterable[TimelineEvent], lang: str = "en") -> str:
    stamp = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    header = (
        f"<!-- sb-milestones-1 derived: deterministic rollup from yearly timelines; "
        f"manual edits will be overwritten on rebuild | updated: {stamp} -->"
    )
    title = "# \u5927\u4e8b\u8bb0" if lang == "zh" else "# Milestones"
    lines: list[str] = [header, title]

    by_year: dict[str, dict[str, list[TimelineEvent]]] = {}
    for ev in events:
        by_year.setdefault(ev.year, {}).setdefault(ev.month, []).append(ev)

    if not by_year:
        empty_note = (
            "\uff08\u6682\u65e0\u91cd\u8981\u5927\u4e8b\u8bb0\uff09"
            if lang == "zh"
            else "(no major milestones recorded)"
        )
        lines.extend(["", empty_note])
        return "\n".join(lines) + "\n"

    for year in sorted(by_year):
        lines.append("")
        lines.append(f"## {year}")
        months = by_year[year]
        for month in sorted(months):
            lines.append("")
            lines.append(f"### {month}")
            for ev in sorted(months[month], key=lambda item: item.date):
                lines.append(format_event_line(ev, lang=lang))

    return "\n".join(lines) + "\n"


def rebuild_milestones(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    lang: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deterministically fold all [major] events across yearly timelines into milestones.md."""
    root = repo_root_of(repo_root)
    vdir = resolve_views_dir(root, vault)
    language = detect_timeline_lang(vdir, lang, repo_root=root)
    tdir = timeline_dir(vdir, repo_root=root, lang=language)
    mpath = milestones_path(vdir, repo_root=root, lang=language)

    with _timeline_lock(root):
        year_files = _list_year_files(tdir)
        years_scanned: list[str] = []
        majors: list[TimelineEvent] = []
        for yr, path in year_files:
            years_scanned.append(yr)
            evs, _ = parse_timeline_file(path)
            for ev in evs:
                if ev.level == LEVEL_MAJOR_EN:
                    majors.append(ev)

        majors.sort(key=lambda item: item.date)
        should_write = (not dry_run) and (bool(majors) or mpath.exists())
        if should_write:
            _atomic_write(mpath, render_milestones(majors, lang=language))

    return {
        "ok": True,
        "lang": language,
        "timeline_dir": str(tdir),
        "output": str(mpath),
        "years_scanned": years_scanned,
        "milestones_count": len(majors),
        "written": should_write,
        "dry_run": dry_run,
    }


def _expand_domain_filter(
    domains: Iterable[str] | None,
    domain_map: dict[str, str],
) -> tuple[list[str], set[str]]:
    requested: list[str] = []
    allowed: set[str] = set()
    if not domains:
        return requested, allowed

    # Build bidirectional alias sets from domain_map.
    reverse: dict[str, set[str]] = {}
    for k, v in domain_map.items():
        reverse.setdefault(v.lower(), set()).add(k.lower())
        reverse.setdefault(v.lower(), set()).add(v.lower())

    for raw in domains:
        for piece in str(raw or "").split(","):
            ct = _clean_tag_chars(piece)
            if not ct:
                continue
            if ct not in requested:
                requested.append(ct)
            allowed.add(ct.lower())
            mapped = domain_map.get(ct.lower())
            if mapped:
                allowed.add(mapped.lower())
                allowed.update(reverse.get(mapped.lower(), set()))
            allowed.update(reverse.get(ct.lower(), set()))
    return requested, allowed


def query_timeline(
    repo_root: Path | None = None,
    *,
    vault: Path | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    year: int | str | None = None,
    domains: Iterable[str] | None = None,
    level: str = "all",
    with_metrics: bool = False,
    lang: str | None = None,
) -> dict[str, Any]:
    """Slice timeline events by date/year/domain/level, with optional co-axial record metrics."""
    root = repo_root_of(repo_root)
    vdir = resolve_views_dir(root, vault)
    language = detect_timeline_lang(vdir, lang, repo_root=root)
    tdir = timeline_dir(vdir, repo_root=root, lang=language)

    if date_from is not None:
        parse_iso_date(date_from)
    if date_to is not None:
        parse_iso_date(date_to)
    if date_from and date_to and date_to < date_from:
        raise TimelineError(f"--to ({date_to}) must not be earlier than --from ({date_from})")

    year_str: str | None = None
    if year is not None:
        year_str = str(year).strip()
        if not YEAR_RE.fullmatch(year_str):
            raise TimelineError(f"--year must be YYYY, got {year!r}")

    eff_from = date_from
    eff_to = date_to
    if year_str is not None:
        y_start = f"{year_str}-01-01"
        y_end = f"{year_str}-12-31"
        eff_from = max(eff_from, y_start) if eff_from else y_start
        eff_to = min(eff_to, y_end) if eff_to else y_end

    raw_level = str(level or "all").strip().lower()
    if raw_level in {"all", ""}:
        norm_level = "all"
    elif raw_level in {LEVEL_MAJOR_EN, LEVEL_MAJOR_ZH}:
        norm_level = LEVEL_MAJOR_EN
    elif raw_level in {LEVEL_NORMAL_EN, LEVEL_NORMAL_ZH}:
        norm_level = LEVEL_NORMAL_EN
    else:
        raise TimelineError(f"--level must be major, normal, or all, got {level!r}")

    _, domain_map = load_domain_config(root)
    requested_domains, allowed_domains = _expand_domain_filter(domains, domain_map)

    empty_window = bool(eff_from and eff_to and eff_from > eff_to)
    years_scanned: list[str] = []
    matched: list[TimelineEvent] = []

    if not empty_window:
        from_year = eff_from[:4] if eff_from else None
        to_year = eff_to[:4] if eff_to else None
        for yr, path in _list_year_files(tdir):
            if from_year and yr < from_year:
                continue
            if to_year and yr > to_year:
                continue
            years_scanned.append(yr)
            evs, _ = parse_timeline_file(path)
            for ev in evs:
                if eff_from and ev.date < eff_from:
                    continue
                if eff_to and ev.date > eff_to:
                    continue
                if norm_level != "all" and ev.level != norm_level:
                    continue
                if allowed_domains and ev.domain.lower() not in allowed_domains:
                    continue
                matched.append(ev)

    matched.sort(key=lambda item: item.date)

    metrics: dict[str, Any] | None = None
    if with_metrics:
        if empty_window:
            metrics = {"total_records": 0, "by_week": [], "by_date": []}
        else:
            metrics = collect_metrics_overlay(
                root,
                vault=vault,
                date_from=eff_from,
                date_to=eff_to,
                lang=language,
            )

    return {
        "ok": True,
        "lang": language,
        "timeline_dir": str(tdir),
        "filters": {
            "date_from": eff_from,
            "date_to": eff_to,
            "year": year_str,
            "domains": requested_domains,
            "level": norm_level,
            "with_metrics": bool(with_metrics),
        },
        "years_scanned": years_scanned,
        "count": len(matched),
        "events": [ev.to_dict() for ev in matched],
        "metrics": metrics,
    }


def format_timeline_markdown(result: dict[str, Any]) -> str:
    """Format a ``query_timeline()`` payload as human-readable Markdown."""
    lang = result.get("lang", "en")
    raw_events = result.get("events") or []
    metrics = result.get("metrics")
    has_metrics = isinstance(metrics, dict) and int(metrics.get("total_records", 0)) > 0

    if not raw_events and not has_metrics:
        return (
            "\uff08\u672a\u5339\u914d\u5230\u65f6\u95f4\u8f74\u4e8b\u4ef6\uff09"
            if lang == "zh"
            else "(no timeline events matched)"
        )

    week_metric_lines: dict[str, str] = {}
    metric_only_weeks: dict[str, str] = {}
    if has_metrics:
        for wk_item in metrics.get("by_week", []):
            wk = str(wk_item.get("iso_week", ""))
            line = str(wk_item.get("line", ""))
            if wk and line:
                week_metric_lines[wk] = line
        for day_item in metrics.get("by_date", []):
            d = str(day_item.get("date", ""))
            wk = str(day_item.get("iso_week", ""))
            if len(d) >= 7 and wk:
                metric_only_weeks.setdefault(wk, d[:7])

    by_month: dict[str, dict[str, list[TimelineEvent]]] = {}
    seen_weeks: set[str] = set()
    for item in raw_events:
        ev = TimelineEvent(
            date=item["date"],
            level=item["level"],
            domain=item["domain"],
            summary=item["summary"],
            coordinates=tuple(item.get("coordinates") or ()),
            assets=tuple(item.get("assets") or ()),
        )
        by_month.setdefault(ev.month, {}).setdefault(ev.iso_week, []).append(ev)
        seen_weeks.add(ev.iso_week)

    # Also surface weeks that have co-axial metrics even if 0 events matched in those weeks.
    if has_metrics:
        for wk, month in metric_only_weeks.items():
            if wk not in seen_weeks:
                by_month.setdefault(month, {}).setdefault(wk, [])

    title = "# \u65f6\u95f4\u8f74\u5207\u7247" if lang == "zh" else "# Timeline slice"
    lines: list[str] = [title]
    for month in sorted(by_month):
        lines.append("")
        lines.append(f"## {month}")
        weeks = by_month[month]
        for wk in sorted(weeks, key=iso_week_sort_key):
            lines.append("")
            lines.append(f"### {wk}")
            if wk in week_metric_lines:
                lines.append(week_metric_lines[wk])
            for ev in weeks[wk]:
                lines.append(format_event_line(ev, lang=lang))

    return "\n".join(lines)
