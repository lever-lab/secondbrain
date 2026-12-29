"""Stage 4 safeguards and review layer runtime (04-safeguards-review/).

Implements docs/SAFEGUARDS_DESIGN.md:
  * init: ensure the 2-file layout (review ledger + active checklist) without touching existing content
  * record: append a structured deviation / 2nd-reminder entry to the ledger
  * close: mark an entry verified/closed with evidence; graduate a linked checklist item that is
    now enforced by a verified script or hard check
  * checklist-add / checklist-remove: manage active non-scriptable high-risk items
  * daily-review: quiet check for new unclosed deviations or open user decisions
  * monthly-audit: quiet audit for stale open items, scripted checklist items, archivable entries
  * status: concise counts

Existing free-form ledger content is preserved byte for byte; structured entries live in
comment-delimited blocks appended to the ledger. Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

from lever_secondbrain.capture.writer import load_paths_config
from lever_secondbrain.views.builder import repo_root_of

LEDGER_NAMES = ("review-ledger.md", "\u539f\u5219\u6267\u884c\u590d\u76d8\u53f0\u8d26.md")
CHECKLIST_NAMES = ("safeguard-checklist.md", "\u9632\u5446\u6e05\u5355.md")
ARCHIVE_NAMES = ("review-ledger-archive.md", "\u590d\u76d8\u53f0\u8d26\u5f52\u6863.md")

TARGETS = ("architecture", "script", "skill", "prompt")
HARD_TARGETS = ("architecture", "script")
KINDS = ("deviation", "reminder")
FAILURE_CLASSES = ("contract_drift", "shallow_verification", "boundary_leak",
                   "premature_automation", "missed_sync", "recall_miss")
RISK_LEVELS = ("low", "high", "structural")

ENTRY_START = "<!-- sb-s entry:"
CHECK_START = "<!-- sb-s check:"
BLOCK_END = "<!-- /sb-s -->"
STATE_REL = Path(".runtime") / "safeguards" / "state.json"

LEGACY_OPEN_RE = re.compile(r"^- \[ \] \*\*(.+?)\*\*")
LEGACY_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
LEGACY_DECISION_RE = re.compile(r"\*\*(?:\u9700\u672c\u4eba\u62cd\u677f|Needs user decision)\*\*\s*[:\uff1a]\s*(\S+)")


class SafeguardError(RuntimeError):
    pass


# ---------------------------------------------------------------- paths

def safeguards_dir(repo_root: Path, vault: Path | None = None) -> Path:
    from lever_secondbrain.runtime.paths import safeguards_dir as resolve_safeguards_dir

    return resolve_safeguards_dir(repo_root, vault)


def detect_lang(sdir: Path, requested: str | None = None) -> str:
    if requested in {"zh", "en"}:
        return requested
    if any((sdir / n).exists() for n in LEDGER_NAMES[1:] + CHECKLIST_NAMES[1:]):
        return "zh"
    if any((sdir / n).exists() for n in LEDGER_NAMES[:1] + CHECKLIST_NAMES[:1]):
        return "en"
    return "zh" if not sdir.name.isascii() else "en"


def _pick(sdir: Path, names: tuple, lang: str) -> Path:
    for name in names:
        if (sdir / name).exists():
            return sdir / name
    return sdir / (names[1] if lang == "zh" else names[0])


def ledger_path(sdir: Path, lang: str) -> Path:
    return _pick(sdir, LEDGER_NAMES, lang)


def checklist_path(sdir: Path, lang: str) -> Path:
    return _pick(sdir, CHECKLIST_NAMES, lang)


def archive_path(sdir: Path, lang: str) -> Path:
    return _pick(sdir, ARCHIVE_NAMES, lang)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    os.replace(tmp, path)


def parse_date(value: str | None, default: dt.date | None = None) -> dt.date:
    if not value:
        return default or dt.date.today()
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise SafeguardError("invalid date (expected YYYY-MM-DD): " + repr(value))


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- templates

def ledger_header(lang: str) -> str:
    if lang == "zh":
        return ("# \u539f\u5219\u6267\u884c\u590d\u76d8\u53f0\u8d26\n\n"
                "> \u53ea\u8bb0\u5f55\u6709\u8bc1\u636e\u7684\u504f\u5dee\u548c\u7b2c 2 \u6b21\u91cd\u590d\u63d0\u9192\u3002"
                "\u6bcf\u6761\u5305\u542b\uff1a\u504f\u5dee\u4e8b\u5b9e\u3001\u6839\u56e0\u3001\u4e0b\u538b\u5230\u54ea\u4e00\u5c42\u3001\u662f\u5426\u5df2\u9a8c\u8bc1\u95ed\u73af\u3002\n")
    return ("# Review ledger\n\n"
            "> Records only evidence-based deviations and repeated reminders (2nd time). "
            "Each entry has: deviation fact, root cause, push-down target, closure verified.\n")


def checklist_header(lang: str) -> str:
    if lang == "zh":
        return ("# \u9632\u5446\u6e05\u5355\n\n"
                "> \u6d3b\u6e05\u5355\uff1a\u53ea\u4fdd\u7559\u76ee\u524d\u8fd8\u5199\u4e0d\u6210\u786c\u811a\u672c\u6216\u786c\u6821\u9a8c\u3001"
                "\u4f46\u52a8\u624b\u524d\u5fc5\u987b\u76ef\u4f4f\u7684\u9ad8\u5371\u7ea2\u7ebf\u3002"
                "\u5df2\u7531\u811a\u672c\u9632\u4f4f\u5e76\u9a8c\u8bc1\u901a\u8fc7\u7684\u9879\u4ece\u6b64\u79fb\u51fa\uff0c\u5386\u53f2\u7559\u5728\u590d\u76d8\u53f0\u8d26\u3002\n")
    return ("# Safeguard checklist\n\n"
            "> Active list: only high-risk red lines that cannot yet be enforced by a hard script or check. "
            "Items enforced by a verified script are removed from here; history stays in the review ledger.\n")


def labels(lang: str) -> dict:
    if lang == "zh":
        return {"fact": "\u504f\u5dee\u4e8b\u5b9e", "cause": "\u6839\u56e0",
                "target": "\u4e0b\u538b\u5230\u54ea\u4e00\u5c42",
                "closed": "\u662f\u5426\u5df2\u9a8c\u8bc1\u95ed\u73af", "yes": "\u662f", "no": "\u5426",
                "evidence": "\u9a8c\u8bc1\u8bc1\u636e", "checklist": "\u5173\u8054\u9632\u5446\u9879",
                "decision": "\u9700\u672c\u4eba\u62cd\u677f",
                "kind_reminder": "\u7b2c 2 \u6b21\u91cd\u590d\u63d0\u9192",
                "graduated": "\u5df2\u4ece\u6d3b\u6e05\u5355\u79fb\u51fa",
                "why": "\u4e3a\u4f55\u6682\u4e0d\u80fd\u811a\u672c\u5316",
                "ledger": "\u5173\u8054\u53f0\u8d26",
                "failure_class": "\u6545\u969c\u7c7b\u522b",
                "risk": "\u98ce\u9669\u7b49\u7ea7",
                "occurrence": "\u7b2c\u51e0\u6b21\u51fa\u73b0",
                "class_sweep": "\u9700\u540c\u7c7b\u6a2a\u626b",
                "hard_check": "\u9700\u786c\u6821\u9a8c/\u811a\u672c\u4e0b\u538b",
                "lightweight": "\u5148\u8f7b\u91cf\u4fee\u6b63\u5e76\u6253\u6807\u7b7e",
                "escalated": "\u5df2\u5347\u7ea7",
                "archived": "# \u590d\u76d8\u53f0\u8d26\u5f52\u6863\n\n> \u5df2\u95ed\u73af\u7684\u65e7\u6761\u76ee\uff0c\u4ec5\u4f9b\u5ba1\u8ba1\u67e5\u9605\u3002\n"}
    return {"fact": "Deviation fact", "cause": "Root cause", "target": "Push-down target",
            "closed": "Closure verified", "yes": "yes", "no": "no",
            "evidence": "Verification evidence", "checklist": "Linked checklist item",
            "decision": "Needs user decision", "kind_reminder": "2nd repeated reminder",
            "graduated": "Graduated from live checklist", "why": "Why not yet scriptable",
            "ledger": "Linked ledger entry",
            "failure_class": "Failure class", "risk": "Risk level",
            "occurrence": "Occurrence", "class_sweep": "Class sweep required",
            "hard_check": "Hard check/script required",
            "lightweight": "Lightweight fix with tag",
            "escalated": "Escalated",
            "archived": "# Review ledger archive\n\n> Closed old entries, kept for audit.\n"}


# ---------------------------------------------------------------- block parsing

def _meta_of(line: str, start: str) -> dict | None:
    s = line.strip()
    if not s.startswith(start) or not s.endswith("-->"):
        return None
    raw = s[len(start):-3].strip()
    try:
        meta = json.loads(raw)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


def _blocks(text: str, start: str) -> list[dict]:
    lines = text.splitlines(keepends=True)
    out = []
    i = 0
    while i < len(lines):
        meta = _meta_of(lines[i], start)
        if meta is None:
            i += 1
            continue
        j = i + 1
        while j < len(lines) and lines[j].strip() != BLOCK_END:
            j += 1
        if j >= len(lines):
            break
        out.append({"meta": meta, "start": i, "end": j, "text": "".join(lines[i:j + 1])})
        i = j + 1
    return out


def _meta_line(start: str, meta: dict) -> str:
    return start + " " + json.dumps(meta, ensure_ascii=False, sort_keys=True) + " -->"


def _replace_block(text: str, block: dict, new_block: str | None) -> str:
    lines = text.splitlines(keepends=True)
    repl = [] if new_block is None else [new_block if new_block.endswith("\n") else new_block + "\n"]
    lines[block["start"]:block["end"] + 1] = repl
    return "".join(lines)


def _append_block(text: str, block: str) -> str:
    if text and not text.endswith("\n"):
        text += "\n"
    sep = "" if (not text or text.endswith("\n\n")) else "\n"
    return text + sep + block.rstrip("\n") + "\n"


def _legacy_open(text: str) -> list[dict]:
    """Open checkbox items in pre-existing free-form ledger text (outside structured blocks)."""
    lines = text.splitlines()
    items: list[dict] = []
    in_block = False
    cur = None
    for line in lines:
        s = line.strip()
        if _meta_of(line, ENTRY_START) is not None or _meta_of(line, CHECK_START) is not None:
            in_block = True
            cur = None
            continue
        if in_block:
            if s == BLOCK_END:
                in_block = False
            continue
        m = LEGACY_OPEN_RE.match(s)
        if m:
            cur = {"title": m.group(1).strip(), "date": None, "decision": False, "body": []}
            items.append(cur)
            continue
        if cur is not None:
            if line.startswith((" ", "\t")) and s:
                cur["body"].append(s)
                if cur["date"] is None:
                    d = LEGACY_DATE_RE.search(s)
                    if d:
                        cur["date"] = d.group(1)
                dm = LEGACY_DECISION_RE.search(s)
                if dm:
                    cur["decision"] = dm.group(1).startswith(("\u662f", "yes", "Yes", "YES"))
            elif s == "" and cur["body"]:
                cur = None
            elif not line.startswith((" ", "\t")):
                cur = None
    out = []
    for it in items:
        digest = hashlib.sha1(it["title"].encode("utf-8")).hexdigest()[:8]
        out.append({"id": "legacy-" + digest, "title": it["title"], "date": it["date"],
                    "status": "open", "legacy": True, "decision": it["decision"],
                    "target": None, "checklist": None})
    return out


# ---------------------------------------------------------------- rendering

def render_entry(meta: dict, lang: str) -> str:
    lb = labels(lang)
    title = meta.get("title") or meta["fact"][:40]
    lines = [_meta_line(ENTRY_START, meta), "### " + meta["id"] + " \u00b7 " + title]
    if meta.get("kind") == "reminder":
        lines.append("- " + lb["kind_reminder"])
    lines.append("- " + lb["fact"] + ": " + meta["fact"])
    lines.append("- " + lb["cause"] + ": " + meta["cause"])
    lines.append("- " + lb["target"] + ": " + meta["target"])
    closed = meta.get("status") == "closed"
    cval = lb["yes"] + (" (" + meta["closed_on"] + ")" if closed and meta.get("closed_on") else "") if closed else lb["no"]
    lines.append("- " + lb["closed"] + ": " + cval)
    if closed and meta.get("evidence"):
        lines.append("- " + lb["evidence"] + ": " + meta["evidence"])
    if meta.get("checklist"):
        lines.append("- " + lb["checklist"] + ": " + meta["checklist"])
    if meta.get("decision"):
        lines.append("- " + lb["decision"] + ": " + (lb["no"] if meta.get("decision_resolved") else lb["yes"]))
    if meta.get("graduated"):
        lines.append("- " + lb["graduated"] + ": " + meta["graduated"])
    if meta.get("failure_class"):
        lines.append("- " + lb["failure_class"] + ": " + str(meta["failure_class"]))
    if meta.get("risk"):
        lines.append("- " + lb["risk"] + ": " + str(meta["risk"]))
    if meta.get("occurrence"):
        lines.append("- " + lb["occurrence"] + ": " + str(meta["occurrence"]))
    if meta.get("class_sweep_required"):
        lines.append("- " + lb["class_sweep"] + ": " + lb["yes"])
    if meta.get("hard_check_required"):
        lines.append("- " + lb["hard_check"] + ": " + lb["yes"])
    if meta.get("lightweight_fix"):
        lines.append("- " + lb["lightweight"] + ": " + lb["yes"])
    if meta.get("escalated"):
        lines.append("- " + lb["escalated"] + ": " + lb["yes"])
    lines.append(BLOCK_END)
    return "\n".join(lines) + "\n"


def render_check(meta: dict, lang: str) -> str:
    lb = labels(lang)
    lines = [_meta_line(CHECK_START, meta), "- [ ] **" + meta["id"] + "** " + meta["title"]]
    if meta.get("why"):
        lines.append("  - " + lb["why"] + ": " + meta["why"])
    if meta.get("ledger"):
        lines.append("  - " + lb["ledger"] + ": " + meta["ledger"])
    lines.append(BLOCK_END)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- context

class Ctx:
    def __init__(self, repo_root: Path | None = None, vault: Path | None = None, lang: str | None = None):
        self.root = repo_root_of(repo_root)
        self.dir = safeguards_dir(self.root, vault)
        self.lang = detect_lang(self.dir, lang)
        self.ledger = ledger_path(self.dir, self.lang)
        self.checklist = checklist_path(self.dir, self.lang)
        self.archive = archive_path(self.dir, self.lang)
        self.state = self.root / STATE_REL

    def rel(self, p: Path) -> str:
        try:
            return p.relative_to(self.root).as_posix()
        except ValueError:
            return str(p)


def _entries(ctx: Ctx) -> tuple[list[dict], list[dict]]:
    text = read(ctx.ledger)
    structured = [dict(b["meta"], legacy=False) for b in _blocks(text, ENTRY_START)]
    return structured, _legacy_open(text)


def _checks(ctx: Ctx) -> list[dict]:
    return [b["meta"] for b in _blocks(read(ctx.checklist), CHECK_START)]


def _next_id(prefix: str, existing: list[str]) -> str:
    n = 0
    for e in existing:
        m = re.fullmatch(re.escape(prefix) + r"-(\d+)", str(e))
        if m:
            n = max(n, int(m.group(1)))
    return prefix + "-" + str(n + 1).zfill(3)


def _load_state(ctx: Ctx) -> dict:
    try:
        data = json.loads(ctx.state.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(ctx: Ctx, data: dict) -> None:
    ctx.state.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(ctx.state, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


# ---------------------------------------------------------------- commands

def init(repo_root=None, vault=None, lang=None) -> dict:
    ctx = Ctx(repo_root, vault, lang)
    ctx.dir.mkdir(parents=True, exist_ok=True)
    created, kept = [], []
    for path, header in ((ctx.ledger, ledger_header(ctx.lang)), (ctx.checklist, checklist_header(ctx.lang))):
        if path.exists():
            kept.append(ctx.rel(path))
        else:
            atomic_write(path, header)
            created.append(ctx.rel(path))
    return {"dir": ctx.rel(ctx.dir), "lang": ctx.lang, "created": created, "kept_existing": kept}


def _issue_key(fact: str, failure_class: str | None) -> str:
    return " ".join((fact or "").split()).casefold()


def record(fact: str, cause: str, target: str, *, title: str | None = None, kind: str = "deviation",
           checklist: str | None = None, decision: bool = False, date: str | None = None,
           failure_class: str | None = None, risk: str | None = None,
           repo_root=None, vault=None, lang=None) -> dict:
    fact, cause = (fact or "").strip(), (cause or "").strip()
    if not fact or not cause:
        raise SafeguardError("fact and root cause are required")
    if target not in TARGETS:
        raise SafeguardError("target must be one of: " + ", ".join(TARGETS))
    if kind not in KINDS:
        raise SafeguardError("kind must be one of: " + ", ".join(KINDS))
    if failure_class is not None:
        failure_class = str(failure_class).strip()
        if failure_class not in FAILURE_CLASSES:
            raise SafeguardError("failure_class must be one of: " + ", ".join(FAILURE_CLASSES))
    if risk is not None:
        risk = str(risk).strip().lower()
        if risk not in RISK_LEVELS:
            raise SafeguardError("risk must be one of: " + ", ".join(RISK_LEVELS))
    ctx = Ctx(repo_root, vault, lang)
    if not ctx.ledger.exists():
        init(repo_root, vault, lang)
        ctx = Ctx(repo_root, vault, lang)
    if checklist:
        ids = [c.get("id") for c in _checks(ctx)]
        if checklist not in ids:
            raise SafeguardError("unknown checklist item: " + checklist)
    structured, _ = _entries(ctx)
    archived_blocks = [b["meta"] for b in _blocks(read(ctx.archive), ENTRY_START)]
    archived = [m.get("id") for m in archived_blocks]
    day = parse_date(date)
    eid = _next_id("S-" + day.strftime("%Y%m%d"), [e.get("id") for e in structured] + archived)
    meta = {"id": eid, "date": day.isoformat(), "recorded_at": now_iso(), "kind": kind,
            "fact": fact, "cause": cause, "target": target, "status": "open"}
    if title:
        meta["title"] = title.strip()
    if checklist:
        meta["checklist"] = checklist
    if decision:
        meta["decision"] = True
    if failure_class is not None or risk is not None:
        issue_key = _issue_key(fact, failure_class)
        prior = 0
        for prev in structured + archived_blocks:
            prev_cls = prev.get("failure_class")
            same_class = bool(failure_class and prev_cls == failure_class)
            same_issue = _issue_key(str(prev.get("fact") or ""), None) == issue_key
            if same_class or same_issue:
                prior += 1
        occurrence = prior + 1
        effective_risk = risk or "low"
        high_risk = effective_risk in ("high", "structural")
        meta["occurrence"] = occurrence
        if failure_class is not None:
            meta["failure_class"] = failure_class
        if risk is not None:
            meta["risk"] = effective_risk
        if high_risk:
            meta["class_sweep_required"] = True
            meta["hard_check_required"] = True
            meta["lightweight_fix"] = False
            meta["escalation_action"] = "class_sweep+hard_check+script_or_architecture"
        elif occurrence >= 2:
            meta["lightweight_fix"] = False
            meta["hard_check_required"] = True
            meta["class_sweep_required"] = True
            meta["escalation_action"] = "checklist/script/hard-check/architecture"
        else:
            meta["lightweight_fix"] = True
        if occurrence >= 2:
            meta["escalated"] = True
            meta["hard_check_required"] = True
            if not meta.get("class_sweep_required"):
                meta["class_sweep_required"] = True
            meta.setdefault("escalation_action", "checklist/script/hard-check/architecture")
        else:
            meta["escalated"] = False
    atomic_write(ctx.ledger, _append_block(read(ctx.ledger), render_entry(meta, ctx.lang)))
    return {"recorded": eid, "ledger": ctx.rel(ctx.ledger), "entry": meta}


def _find_entry_block(text: str, eid: str) -> dict | None:
    for b in _blocks(text, ENTRY_START):
        if b["meta"].get("id") == eid:
            return b
    return None


def _remove_check(ctx: Ctx, cid: str) -> dict | None:
    text = read(ctx.checklist)
    for b in _blocks(text, CHECK_START):
        if b["meta"].get("id") == cid:
            atomic_write(ctx.checklist, _replace_block(text, b, None))
            return b["meta"]
    return None


def close(eid: str, evidence: str, *, enforced_by: str | None = None, graduate: bool | None = None,
          resolve_decision: bool = True, date: str | None = None,
          repo_root=None, vault=None, lang=None) -> dict:
    evidence = (evidence or "").strip()
    if not evidence:
        raise SafeguardError("closure requires verification evidence")
    if enforced_by is not None and enforced_by not in TARGETS:
        raise SafeguardError("enforced-by must be one of: " + ", ".join(TARGETS))
    ctx = Ctx(repo_root, vault, lang)
    text = read(ctx.ledger)
    block = _find_entry_block(text, eid)
    if block is None:
        if eid.startswith("legacy-"):
            raise SafeguardError("legacy free-form item " + eid + " is not a structured entry; "
                                 "close it by editing the ledger text directly so its history stays intact")
        raise SafeguardError("unknown ledger entry: " + eid)
    meta = dict(block["meta"])
    if meta.get("status") == "closed":
        raise SafeguardError("ledger entry already closed: " + eid)
    meta["status"] = "closed"
    meta["closed_on"] = parse_date(date).isoformat()
    meta["evidence"] = evidence
    if enforced_by:
        meta["enforced_by"] = enforced_by
    if meta.get("decision") and resolve_decision:
        meta["decision_resolved"] = True
    effective = enforced_by or meta.get("target")
    graduated = None
    cid = meta.get("checklist")
    if cid:
        should = graduate if graduate is not None else effective in HARD_TARGETS
        if should:
            removed = _remove_check(ctx, cid)
            if removed is not None:
                graduated = cid
                meta["graduated"] = cid + " (" + meta["closed_on"] + ")"
    new_text = _replace_block(text, block, render_entry(meta, ctx.lang))
    atomic_write(ctx.ledger, new_text)
    return {"closed": eid, "entry": meta, "graduated_checklist_item": graduated}


def checklist_add(title: str, *, why: str | None = None, ledger: str | None = None,
                  date: str | None = None, repo_root=None, vault=None, lang=None) -> dict:
    title = (title or "").strip()
    if not title:
        raise SafeguardError("checklist title is required")
    ctx = Ctx(repo_root, vault, lang)
    if not ctx.checklist.exists():
        init(repo_root, vault, lang)
        ctx = Ctx(repo_root, vault, lang)
    if ledger:
        structured, _ = _entries(ctx)
        if ledger not in [e.get("id") for e in structured]:
            raise SafeguardError("unknown ledger entry: " + ledger)
    cid = _next_id("C", [c.get("id") for c in _checks(ctx)])
    meta = {"id": cid, "title": title, "date": parse_date(date).isoformat()}
    if why:
        meta["why"] = why.strip()
    if ledger:
        meta["ledger"] = ledger
    atomic_write(ctx.checklist, _append_block(read(ctx.checklist), render_check(meta, ctx.lang)))
    if ledger:
        text = read(ctx.ledger)
        block = _find_entry_block(text, ledger)
        if block is not None and not block["meta"].get("checklist"):
            m = dict(block["meta"], checklist=cid)
            atomic_write(ctx.ledger, _replace_block(text, block, render_entry(m, ctx.lang)))
    return {"added": cid, "checklist": ctx.rel(ctx.checklist), "item": meta}


def checklist_remove(cid: str, reason: str, *, repo_root=None, vault=None, lang=None) -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise SafeguardError("removing a checklist item requires a reason")
    ctx = Ctx(repo_root, vault, lang)
    removed = _remove_check(ctx, cid)
    if removed is None:
        raise SafeguardError("unknown checklist item: " + cid)
    note = None
    linked = removed.get("ledger")
    if linked:
        text = read(ctx.ledger)
        block = _find_entry_block(text, linked)
        if block is not None:
            m = dict(block["meta"])
            m["graduated"] = cid + " (" + dt.date.today().isoformat() + ", " + reason + ")"
            atomic_write(ctx.ledger, _replace_block(text, block, render_entry(m, ctx.lang)))
            note = linked
    return {"removed": cid, "reason": reason, "noted_in_ledger": note, "item": removed}


def _open_items(ctx: Ctx) -> list[dict]:
    structured, legacy = _entries(ctx)
    out = [e for e in structured if e.get("status") != "closed"]
    return out + legacy


def daily_review(*, peek: bool = False, repo_root=None, vault=None, lang=None) -> dict:
    from lever_secondbrain.capture.cli import load_capture_sources_status

    ctx = Ctx(repo_root, vault, lang)
    state = _load_state(ctx)
    seen = set(state.get("daily_seen_open", []))
    open_items = _open_items(ctx)
    new_open = [e for e in open_items if e["id"] not in seen]
    decisions = [e for e in open_items if e.get("decision") and not e.get("decision_resolved")]
    probe = load_capture_sources_status(ctx.root)
    capture_alerts = list(probe.get("alerts") or []) if probe.get("exists") else []
    quiet = not new_open and not decisions and not capture_alerts
    if not peek:
        state["daily_seen_open"] = sorted(e["id"] for e in open_items)
        state["last_daily_review"] = now_iso()
        _save_state(ctx, state)
    brief = lambda e: {k: e.get(k) for k in ("id", "title", "fact", "date", "target", "legacy") if e.get(k) is not None}
    return {
        "status": "quiet" if quiet else "attention",
        "quiet": quiet,
        "new_unclosed": [brief(e) for e in new_open],
        "open_user_decisions": [brief(e) for e in decisions],
        "capture_alerts": capture_alerts,
        "open_total": len(open_items),
        "peek": peek,
        "ledger": ctx.rel(ctx.ledger),
    }


def monthly_audit(*, apply: bool = False, stale_days: int = 30, archive_days: int = 90,
                  today: str | None = None, repo_root=None, vault=None, lang=None) -> dict:
    ctx = Ctx(repo_root, vault, lang)
    day = parse_date(today)
    structured, legacy = _entries(ctx)
    checks = _checks(ctx)
    by_id = {e.get("id"): e for e in structured}

    def age(e: dict) -> int | None:
        d = e.get("date")
        if not d:
            return None
        try:
            return (day - dt.date.fromisoformat(d)).days
        except ValueError:
            return None

    stale = []
    for e in [x for x in structured if x.get("status") != "closed"] + legacy:
        a = age(e)
        if a is not None and a > stale_days:
            stale.append({"id": e["id"], "title": e.get("title") or (e.get("fact") or "")[:40],
                          "date": e.get("date"), "age_days": a, "legacy": bool(e.get("legacy"))})
    scripted = []
    for c in checks:
        linked = c.get("ledger")
        e = by_id.get(linked) if linked else None
        if e is None:
            e = next((x for x in structured if x.get("checklist") == c.get("id")), None)
        if e is not None and e.get("status") == "closed" and (e.get("enforced_by") or e.get("target")) in HARD_TARGETS:
            scripted.append({"checklist": c.get("id"), "title": c.get("title"), "ledger": e.get("id")})
    archivable = []
    for e in structured:
        if e.get("status") == "closed":
            d = e.get("closed_on") or e.get("date")
            try:
                a = (day - dt.date.fromisoformat(d)).days if d else None
            except ValueError:
                a = None
            if a is not None and a > archive_days:
                archivable.append({"id": e["id"], "closed_on": d, "age_days": a})

    applied = {"graduated": [], "archived": []}
    if apply:
        for s in scripted:
            if _remove_check(ctx, s["checklist"]) is not None:
                applied["graduated"].append(s["checklist"])
                text = read(ctx.ledger)
                block = _find_entry_block(text, s["ledger"])
                if block is not None and not block["meta"].get("graduated"):
                    m = dict(block["meta"], graduated=s["checklist"] + " (" + day.isoformat() + ")")
                    atomic_write(ctx.ledger, _replace_block(text, block, render_entry(m, ctx.lang)))
        if archivable:
            text = read(ctx.ledger)
            moved = []
            for a in archivable:
                block = _find_entry_block(text, a["id"])
                if block is not None:
                    moved.append(block["text"].rstrip("\n") + "\n")
                    text = _replace_block(text, block, None)
            if moved:
                arc = read(ctx.archive) or labels(ctx.lang)["archived"]
                for blk in moved:
                    arc = _append_block(arc, blk)
                atomic_write(ctx.archive, arc)
                atomic_write(ctx.ledger, text)
                applied["archived"] = [a["id"] for a in archivable]

    quiet = not stale and not scripted and not archivable
    return {
        "status": "quiet" if quiet else "attention",
        "quiet": quiet,
        "mode": "apply" if apply else "dry-run",
        "today": day.isoformat(),
        "stale_unclosed": stale,
        "scripted_checklist_items": scripted,
        "archivable_closed": archivable,
        "applied": applied,
        "thresholds": {"stale_days": stale_days, "archive_days": archive_days},
    }


def status(repo_root=None, vault=None, lang=None) -> dict:
    ctx = Ctx(repo_root, vault, lang)
    structured, legacy = _entries(ctx)
    checks = _checks(ctx)
    archived = _blocks(read(ctx.archive), ENTRY_START)
    s_open = [e["id"] for e in structured if e.get("status") != "closed"]
    s_closed = [e["id"] for e in structured if e.get("status") == "closed"]
    return {
        "dir": ctx.rel(ctx.dir),
        "lang": ctx.lang,
        "ledger": ctx.rel(ctx.ledger) if ctx.ledger.exists() else None,
        "checklist": ctx.rel(ctx.checklist) if ctx.checklist.exists() else None,
        "ledger_open": len(s_open) + len(legacy),
        "ledger_closed": len(s_closed),
        "structured_open": s_open,
        "structured_closed": s_closed,
        "legacy_open": [{"id": e["id"], "title": e["title"], "date": e["date"], "decision": e["decision"]} for e in legacy],
        "archived": len(archived),
        "active_checklist": len(checks),
        "checklist_items": [{"id": c.get("id"), "title": c.get("title"), "ledger": c.get("ledger")} for c in checks],
    }
