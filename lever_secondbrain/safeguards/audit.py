"""Stage A safeguards semantic audit: five hard fields, three verifiable classes.

Reads the period's natural-language ``01-memory`` logs and the top-level
principles / Agent rules directly. Strictly 0..N findings; a finding missing
any of the five hard fields is void. Quality model tier falls back to the
default slot through ``lever_secondbrain.runtime.models``. Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from lever_secondbrain.capture.noise import is_injected_user_noise
from lever_secondbrain.capture.writer import load_paths_config
from lever_secondbrain.query import reader
from lever_secondbrain.runtime import jobs
from lever_secondbrain.runtime.models import ModelConfigError, chat_completion, resolve_tier
from lever_secondbrain.runtime.paths import memory_dir, repo_root_of, resolve_text_file
from lever_secondbrain.runtime.privacy import has_stop_marker, redact
from lever_secondbrain.runtime.resilience import validate_concurrency
from lever_secondbrain.runtime.scope import scope_error, window_outside_recent

from .store import FAILURE_CLASSES, TARGETS, SafeguardError, atomic_write, read

CLASSES = ("principle_breach", "repeated_reminder", "evidence_gap")
CURSOR_REL = Path(".runtime") / "state" / "safeguards_audit_cursor.json"
JOB_TASK = "safeguards.audit"
SOURCE_ROLES = {"user", "assistant", "note", "import"}
MAX_ENTRY_CHARS = 4000
DEFAULT_BUDGET_CHARS = 120000
BT = chr(96)

# Shared redaction helper (single source of truth in lever_secondbrain.runtime.privacy).
_redact = redact


def _date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise SafeguardError("invalid date (expected YYYY-MM-DD): " + str(value)) from None


def resolve_period(date: str | None = None, end: str | None = None, days: int = 1) -> tuple[str, str]:
    if date:
        day = _date(date).isoformat()
        return day, day
    last = _date(end) if end else dt.date.today()
    n = max(int(days or 1), 1)
    first = last - dt.timedelta(days=n - 1)
    return first.isoformat(), last.isoformat()


def _date_range(start: str, end: str) -> list[str]:
    first, last = _date(start), _date(end)
    if first > last:
        raise SafeguardError("period start is after end: " + start + " > " + end)
    out: list[str] = []
    cur = first
    while cur <= last:
        out.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return out


def _principles_text(root: Path, vault: Path | None) -> tuple[str, list[str]]:
    parts: list[str] = []
    missing: list[str] = []
    cfg = load_paths_config(root).get("text", {}) or {}
    files = [
        ("principles", cfg.get("principles") or "vault/00-principles/00-personal-principles.md"),
        ("agent_rules", cfg.get("agent_rules") or "vault/00-principles/00-agent-rules.md"),
    ]
    for key, default in files:
        path = resolve_text_file(root, key, str(default), vault)
        text = read(path).strip()
        if text:
            parts.append("### " + path.name + "\n\n" + text)
        else:
            missing.append(str(path))
    if not parts:
        raise SafeguardError("principles and Agent rules not found; supply a vault first")
    return "\n\n".join(parts), missing


def collect_entries(start: str, end: str, root: Path, vault: Path | None) -> tuple[list[dict], dict, set[str]]:
    mdir = memory_dir(root, vault)
    entries: list[dict] = []
    role_counts: dict[str, int] = {}
    all_coords: set[str] = set()
    if not mdir.is_dir():
        return entries, role_counts, all_coords
    for md in reader.iter_memory_files(mdir):
        try:
            hits = reader._parse_file(md, mdir)
        except OSError:
            continue
        for hit in hits:
            raw_body = reader_body(hit.content)
            if has_stop_marker(hit.content) or has_stop_marker(raw_body):
                continue
            if hit.role == "user" and is_injected_user_noise(raw_body):
                continue
            all_coords.add(hit.coordinate)
            if not (start <= hit.date <= end):
                continue
            role_counts[hit.role] = role_counts.get(hit.role, 0) + 1
            if hit.role not in SOURCE_ROLES:
                continue
            body = redact(raw_body, root)
            if not body:
                continue
            if len(body) > MAX_ENTRY_CHARS:
                body = body[:MAX_ENTRY_CHARS] + " [...]"
            entries.append({
                "date": hit.date,
                "time": hit.time,
                "role": hit.role,
                "coordinate": hit.coordinate,
                "content": body,
            })
    entries.sort(key=lambda e: (e["date"], e["time"], e["coordinate"]))
    return entries, role_counts, all_coords


def reader_body(content: str) -> str:
    lines = content.splitlines()
    if lines and lines[0].strip().startswith("<!--") and lines[0].strip().endswith("-->"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _chunk_entries(entries: list[dict], budget: int) -> list[list[dict]]:
    chunks: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for entry in entries:
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        if current and size + len(line) + 1 > budget:
            chunks.append(current)
            current = []
            size = 0
        current.append(entry)
        size += len(line) + 1
    if current:
        chunks.append(current)
    return chunks


def _system_prompt() -> str:
    return (
        "You are the Stage A semantic safeguards auditor of a personal SecondBrain. "
        "Read ONLY the supplied raw 01-memory entries and the provided principles / Agent rules. "
        "Only three verifiable classes may be reported: "
        "(1) principle_breach: a clear breach of a principle or rule that can be named to a specific clause; "
        "(2) repeated_reminder: the user's second repeated reminder or correction on the same issue; "
        "(3) evidence_gap: claiming completion without runtime evidence, unauthorized edits, or drift between copies. "
        "Every finding MUST contain ALL five hard fields, missing any one voids it: "
        "a specific principle clause (principle_clause); a primary quote and exact 01-memory coordinate "
        "(quote, coordinate); an objective deviation fact (deviation_fact); the root-cause layer "
        "(root_cause_layer, one of architecture|script|skill|prompt); and whether it can be pushed down "
        "into a script or hard check (scriptable, boolean) plus optional script_recommendation. "
        "Strictly 0..N findings: when nothing verifiable matches, return an empty findings list; never invent "
        "findings, nitpick style, or fill a quota. Optionally tag each finding with a failure_class from "
        "contract_drift|shallow_verification|boundary_leak|premature_automation|missed_sync; omitting "
        "failure_class does not void an otherwise valid finding. Never include secrets, credentials, "
        "personal markers, phone numbers, ID numbers, third-party client identifiers, or email addresses. "
        "Reply with one JSON object only."
    )


def _user_prompt(principles: str, start: str, end: str, chunk: list[dict], budget: int) -> str:
    schema = {"findings": [{
        "class": "principle_breach|repeated_reminder|evidence_gap",
        "principle_clause": "specific clause or section from the provided principles",
        "coordinate": "exact 01-memory coordinate from the supplied entries",
        "quote": "short primary quote from that entry",
        "deviation_fact": "objective factual deviation",
        "root_cause_layer": "architecture|script|skill|prompt",
        "scriptable": False,
        "script_recommendation": "optional concrete script or hard check",
        "failure_class": "optional: contract_drift|shallow_verification|boundary_leak|premature_automation|missed_sync",
    }]}
    entries_text = "\n".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in chunk)
    return "\n".join([
        "## Principles and Agent rules",
        principles,
        "",
        "## Audit period " + start + " to " + end,
        "",
        "## 01-memory entries (JSON lines; direct raw base)",
        entries_text or "(none)",
        "",
        "## Output JSON schema (findings may be empty; 0..N allowed)",
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
        "",
        "Rules: cite only exact coordinates present in the supplied entries. Every finding must fill all five "
        "hard fields. failure_class is optional and must be one of contract_drift, shallow_verification, "
        "boundary_leak, premature_automation, missed_sync when supplied. If any hard field is unknown or "
        "unverifiable, omit the finding. Output language: match the principles language. "
        "No secrets or personal identifiers.",
    ])


def _parse_findings(raw: str) -> list[dict]:
    text = (raw or "").strip()
    fence = re.match(r"^" + BT * 3 + r"(?:json)?\s*(.*?)\s*" + BT * 3 + r"$", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise SafeguardError("model response does not contain a JSON object")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise SafeguardError("model response is not valid JSON: " + str(exc)) from None
    if not isinstance(data, dict):
        raise SafeguardError("model response JSON is not an object")
    raw_findings = data.get("findings")
    if raw_findings is None:
        return []
    if not isinstance(raw_findings, list):
        raise SafeguardError("model response field findings is not a list")
    return [f for f in raw_findings if isinstance(f, dict)]


def _parse_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "yes", "y", "1", "可", "是", "能"}:
            return True
        if low in {"false", "no", "n", "0", "不可", "否", "不能"}:
            return False
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return None


def _dedupe_key(finding: dict) -> tuple:
    return (finding.get("class"), finding.get("principle_clause"),
            finding.get("coordinate"), finding.get("deviation_fact"))


def validate_findings(
    raw_findings: list[dict],
    *,
    known_coords: set[str],
    period_coords: set[str],
    root: Path,
    start: str,
    end: str,
) -> tuple[list[dict], list[dict]]:
    valid: list[dict] = []
    skipped: list[dict] = []
    seen: set = set()
    for raw in raw_findings:
        cls = str(raw.get("class", "")).strip()
        principle = str(raw.get("principle_clause", "")).strip()
        coord = str(raw.get("coordinate", "")).strip().strip(BT).strip()
        quote = str(raw.get("quote", "")).strip()
        fact = str(raw.get("deviation_fact", "")).strip()
        layer = str(raw.get("root_cause_layer", "")).strip()
        scriptable = _parse_bool(raw.get("scriptable"))
        reason = ""
        if cls not in CLASSES:
            reason = "invalid class"
        elif len(principle) < 2 or len(quote) < 2 or len(fact) < 2:
            reason = "missing one of the five hard fields"
        elif coord not in known_coords:
            reason = "coordinate not found in 01-memory"
        elif coord not in period_coords:
            reason = "coordinate outside audit period"
        elif layer not in TARGETS:
            reason = "root_cause_layer must be one of " + ", ".join(TARGETS)
        elif scriptable is None:
            reason = "scriptable must be boolean"
        if reason:
            skipped.append({"reason": reason, "coordinate": coord, "class": cls})
            continue
        finding = {
            "class": cls,
            "principle_clause": _redact(principle, root),
            "coordinate": coord,
            "quote": _redact(quote, root),
            "deviation_fact": _redact(fact, root),
            "root_cause_layer": layer,
            "scriptable": scriptable,
        }
        rec = str(raw.get("script_recommendation", "") or "").strip()
        if rec:
            finding["script_recommendation"] = _redact(rec, root)
        fc = str(raw.get("failure_class", "") or "").strip()
        if fc and fc in FAILURE_CLASSES:
            finding["failure_class"] = fc
        key = _dedupe_key(finding)
        if key in seen:
            skipped.append({"reason": "duplicate finding", "coordinate": coord, "class": cls})
            continue
        seen.add(key)
        finding["id"] = "SF-" + hashlib.sha1(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]
        valid.append(finding)
    return valid, skipped


def quality_llm(root: Path):
    settings = resolve_tier("quality", root)

    def call(system: str, user: str) -> str:
        try:
            return chat_completion(settings, system, user)
        except ModelConfigError as exc:
            raise SafeguardError(str(exc)) from None
    return call, settings


def _load_cursor(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cursor(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _chunk_digest(system: str, user: str) -> str:
    return hashlib.sha256((system + "\n\0\n" + user).encode("utf-8")).hexdigest()


def audit(
    *,
    date: str | None = None,
    end: str | None = None,
    days: int = 1,
    dry_run: bool = False,
    full_backfill: bool = False,
    resume: bool = False,
    workers: int = 1,
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    out: Path | None = None,
    repo_root: Path | None = None,
    vault: Path | None = None,
    lang: str | None = None,
    llm=None,
) -> dict:
    root = repo_root_of(repo_root)
    if int(budget_chars) < 2000:
        raise SafeguardError("budget_chars must be >= 2000")
    try:
        workers = validate_concurrency(workers)
    except ValueError as exc:
        raise SafeguardError(str(exc)) from None
    start, last = resolve_period(date, end, days)
    if not full_backfill and window_outside_recent(start, last):
        raise SafeguardError(scope_error("safeguards audit", start, last))
    principles, missing_principles = _principles_text(root, vault)
    entries, role_counts, all_coords = collect_entries(start, last, root, vault)
    period_coords = {e["coordinate"] for e in entries}
    chunks = _chunk_entries(entries, int(budget_chars))
    system = _system_prompt()
    prompt_sizes = [len(system) + len(_user_prompt(principles, start, last, c, int(budget_chars))) for c in chunks]
    settings = resolve_tier("quality", root)
    out_path = out or (root / ".runtime" / "logs" /
                       ("safeguards_audit_week.json" if (int(days or 1) >= 7 or date is None) else "safeguards_audit.json"))
    if not out_path.is_absolute():
        out_path = root / out_path
    report: dict = {
        "kind": "safeguards_5field_semantic_audit",
        "period": [start, last],
        "dry_run": dry_run,
        "resume": resume,
        "workers": workers,
        "quality_model": settings.public(),
        "principles_missing": missing_principles,
        "role_counts": role_counts,
        "entries_audited": len(entries),
        "chunks": len(chunks),
        "prompt_chars": prompt_sizes,
        "max_prompt_chars": max(prompt_sizes) if prompt_sizes else 0,
        "budget_chars": int(budget_chars),
        "output_path": str(out_path),
    }
    if dry_run:
        report.update({"status": "dry-run", "findings": [], "counts": {"findings": 0, "by_class": {}, "scriptable": 0}})
        return report

    call = llm or quality_llm(root)[0]
    raw_findings: list[dict] = []
    errors: list[dict] = []
    cursor_path = root / CURSOR_REL
    period_key = start + ".." + last
    cursor = _load_cursor(cursor_path)
    periods = cursor.get("periods") if isinstance(cursor.get("periods"), dict) else {}
    cursor["periods"] = periods
    period_state = periods.get(period_key) if isinstance(periods.get(period_key), dict) else {}
    saved_chunks = period_state.get("chunks") if isinstance(period_state.get("chunks"), dict) else {}
    if not resume:
        saved_chunks = {}
    period_state = {"period": [start, last], "chunks": saved_chunks}
    periods[period_key] = period_state
    resumed_chunks = 0
    succeeded_chunks = 0

    def save_cursor() -> None:
        cursor["version"] = 1
        cursor["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        _save_cursor(cursor_path, cursor)

    jobs.mark_running(root, JOB_TASK)
    try:
        if entries:
            prepared: list[tuple[int, dict, str, str]] = []
            for idx, chunk in enumerate(chunks):
                user = _user_prompt(principles, start, last, chunk, int(budget_chars))
                digest = _chunk_digest(system, user)
                key = str(idx)
                saved = saved_chunks.get(key) if isinstance(saved_chunks.get(key), dict) else None
                if resume and saved and saved.get("hash") == digest and saved.get("status") == "done":
                    raw_findings.extend(f for f in saved.get("findings", []) if isinstance(f, dict))
                    resumed_chunks += 1
                    succeeded_chunks += 1
                    continue
                prepared.append((idx, chunk, user, digest))

            def run_chunk(item: tuple[int, dict, str, str]):
                idx, chunk, user, digest = item
                try:
                    parsed = _parse_findings(call(system, user))
                    return idx, digest, parsed, None
                except Exception as exc:  # isolate one failed chunk as a resumable dead letter
                    return idx, digest, None, str(exc)

            def record_chunk_result(idx: int, digest: str, parsed, err: str | None) -> None:
                nonlocal succeeded_chunks
                key = str(idx)
                if err is not None:
                    errors.append({"chunk": idx, "error": err})
                    saved_chunks[key] = {"hash": digest, "status": "failed", "error": err[:500],
                                         "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
                    save_cursor()
                    return
                raw_findings.extend(parsed or [])
                succeeded_chunks += 1
                saved_chunks[key] = {"hash": digest, "status": "done", "findings": parsed or [],
                                     "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
                save_cursor()

            if workers > 1 and len(prepared) > 1:
                import concurrent.futures
                import threading

                lock = threading.Lock()
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(run_chunk, item) for item in prepared]
                    for fut in concurrent.futures.as_completed(futures):
                        idx, digest, parsed, err = fut.result()
                        with lock:
                            record_chunk_result(idx, digest, parsed, err)
            else:
                for item in prepared:
                    idx, digest, parsed, err = run_chunk(item)
                    record_chunk_result(idx, digest, parsed, err)
    except Exception as exc:
        save_cursor()
        jobs.finish_job(root, JOB_TASK, "failed", message=str(exc)[:300],
                        details={"period": [start, last]})
        raise

    findings, skipped = validate_findings(
        raw_findings, known_coords=all_coords, period_coords=period_coords,
        root=root, start=start, end=last,
    )

    # Idempotent merge with an existing same-period summary; never duplicate findings.
    existing: list[dict] = []
    if out_path.is_file():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and old.get("period") == [start, last] and isinstance(old.get("findings"), list):
                existing = [f for f in old["findings"] if isinstance(f, dict)]
        except (OSError, ValueError):
            existing = []
    merged: list[dict] = []
    seen: set = set()
    for finding in existing + findings:
        key = _dedupe_key(finding)
        if key in seen:
            continue
        seen.add(key)
        if not finding.get("id"):
            finding["id"] = "SF-" + hashlib.sha1(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]
        merged.append(finding)

    by_class: dict[str, int] = {}
    for f in merged:
        by_class[f["class"]] = by_class.get(f["class"], 0) + 1
    report.update({
        "status": "quiet" if not merged else "attention",
        "quiet": not merged,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "findings": merged,
        "counts": {"findings": len(merged), "by_class": by_class,
                   "scriptable": sum(1 for f in merged if f.get("scriptable"))},
        "skipped": skipped,
        "errors": errors,
        "resumed_chunks": resumed_chunks,
        "cursor": str(cursor_path),
    })
    summary = {k: v for k, v in report.items() if k != "skipped"}
    if skipped:
        summary["skipped_count"] = len(skipped)
    atomic_write(out_path, json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    report["written"] = str(out_path)
    if errors:
        done_chunks = sum(1 for key, rec in saved_chunks.items()
                          if isinstance(rec, dict) and rec.get("status") == "done")
        job_status = "degraded" if done_chunks else "failed"
    else:
        job_status = "ok"
    jobs.finish_job(root, JOB_TASK, job_status,
                    failed_items=[dict(e) for e in errors],
                    message="chunks=%d errors=%d" % (len(chunks), len(errors)),
                    details={"period": [start, last], "chunks": len(chunks),
                             "errors": len(errors), "findings": len(merged)})
    return report
