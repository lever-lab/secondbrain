English | [简体中文](zh-CN/SAFEGUARDS_DESIGN.md)

> **[Read-Only Historical Archive]** This document is an early Phase 4 (`04-safeguards-review/`) design draft retained strictly as a historical mechanism reference and is **no longer updated**. For the active safeguards and review architecture, semantic `audit`, and nightly `promote-scan` specifications, see [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md), [`../INTERFACES.md`](../INTERFACES.md), and [`../GOVERNANCE_AND_CHANNELS.md`](../GOVERNANCE_AND_CHANNELS.md).

# Safeguards & Review Layer Design (`04-safeguards-review/` · Historical Archive)

Status: **Historical stage design reference (directory structure and scheduling entry points are governed by [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md) and [`../ROADMAP.md`](../ROADMAP.md)).** The active runtime lives under `02-spaces/safeguards/`, scheduled via `scripts/jobs/nightly.sh` and `scripts/jobs/monthly.sh` through `scripts/run_locked_job.sh`.

This document specifies Phase 4 (`04-safeguards-review/`): recording what pitfalls the system hit, how to prevent recurrence, and whether principles are actually enforced. It sits alongside immutable top-level principles (`00-principles/`), the verbatim evidence store (`01-memory/`), derived events and views (`02-events-views/`, see [`VIEWS_DESIGN.md`](VIEWS_DESIGN.md)), and long-term cognition (`03-cognition-knowledge/`, see [`KNOWLEDGE_DESIGN.md`](KNOWLEDGE_DESIGN.md)).

## 1. Positioning & Boundaries

| Layer | Question Answered |
| --- | --- |
| `00-principles/` | What are the durable principles and red lines? |
| `03-cognition-knowledge/` | What durable understandings have I worked out? |
| `04-safeguards-review/` | What pitfalls did the system hit, how do we prevent recurrence, and are principles genuinely enforced? |

Layer `04` is **not an ever-growing postmortem binder**, but a closed loop: recurring issues are continuously pushed down the inverted trust pyramid (architecture and scripts or hard checks first, skills second, prompts last), making this layer lighter over time.

## 2. Minimal Two-File Layout

Generic example:

```text
04-safeguards-review/
├── review-ledger.md          # Deviation & closure ledger
└── safeguard-checklist.md    # High-risk live checklist
```

Localized private vaults may use their own filenames for these two roles; the runtime automatically detects whichever pair already exists.

### 2.1 `review-ledger.md`: Deviation & Closure Ledger
- **Records only evidenced deviations** and **repeated reminders (the 2nd time the same issue is raised)**.
- Every structured entry carries four core fields:
  1. **Deviation fact**: what happened, with evidence.
  2. **Root cause**: why it happened.
  3. **Target enforcement layer**: `architecture`, `script`, `skill`, or `prompt`.
  4. **Verified closed**: no, or yes with verification evidence.
- Entries carrying a `failure_class` also record the two-tier trigger fields from Section 3.1: risk level, occurrence count, whether a lightweight fix was applied first, whether a same-class sweep and hard check are required, and whether the entry has been `escalated`.
- Existing freeform history in the ledger is preserved verbatim; structured entries are append-only and never rewrite prior content. Older entries lacking the new fields remain readable and append-compatible.

### 2.2 `safeguard-checklist.md`: High-Risk Live Checklist
- **Retains only** high-risk guardrails that **cannot yet be encoded as a hard script or automated check**, yet must be watched before acting.
- It is a live checklist kept short so agents get high signal-to-noise when reading it.

## 3. Closed Loop

1. An evidenced pitfall, or a 2nd repeated reminder, is automatically recorded in the ledger.
2. Fixes are pushed down the inverted trust pyramid, prioritizing architecture or scripts / hard checks.
3. Closure is verified with real evidence (passing checks, tests, or commits).
4. **Graduation out of the checklist**: Once a safeguard is encoded as a hard script or automated check **and verified passing**, it is removed from the live checklist. History remains auditable in the ledger.

The entire loop is automated and silent by default, interrupting the user only when a one-way-door change is involved.

### 3.1 Two-Tier Triggers & Failure Classes

Every deviation or repeated reminder is tagged with one fixed `failure_class` label:

| Label | Issue Captured |
| --- | --- |
| `contract_drift` | Docs, protocols, paths, or interfaces silently diverge from the implementation. |
| `shallow_verification` | Claiming completion or correctness without checking real runtime evidence. |
| `boundary_leak` | Data, writes, or attention crossing prescribed layer, vault, privacy, or permission boundaries. |
| `premature_automation` | Automating or hard-constraining a workflow before its manual steps and failure modes are understood. |
| `missed_sync` | Derived copies, indexes, cursors, or mirrors failing to refresh after source content changes. |

Escalation operates in two tiers:

- **High-risk / structural issues**: On the very first occurrence, flag a same-class sweep (auditing other instances of the same failure class) and require hard-check or script enforcement; fixes prioritize architecture or verified checks.
- **Low-risk issues**: On the first occurrence, apply a lightweight fix and retain the `failure_class` tag on the entry. If the same issue or failure class recurs a second time, the entry is automatically marked `escalated` and must enter the safeguard checklist, a script, a hard check, or an architectural fix.

The 2nd occurrence is a fallback alarm, not a budget for repeating mistakes. Only durable rules that scripts cannot solve are promoted to sub-principles, and any duplicate item is removed from the live checklist after promotion.

## 4. Review Cadence

- **Daily quiet review (22:30 local time)**: Checks for newly opened deviations and items awaiting human decision. If clean, stays completely silent and sends no message. Open items already reported in an earlier daily review are not re-reported as "new"; unresolved decision items continue to be reported until resolved.
- **Monthly quiet audit**: Checks stale open ledger entries (open for more than 30 days by default), live checklist items whose linked ledger entry is already closed and enforced by architecture or scripts, and old closed entries eligible for archiving (closed for more than 90 days by default). Stays silent when nothing needs attention. Cleanup defaults to dry-run unless explicitly applied; applied cleanups are reversible: removed checklist items remain recorded in the ledger, and archived entries are moved to an archive file in the same directory rather than deleted.

No scheduled jobs were installed in this phase; commands were executed manually until the scheduling mechanism was finalized.

## 5. Runtime (Implemented)

Manual CLI using only the Python standard library: `python3 -m lever_secondbrain.safeguards.cli <command>`. Every command accepts `--vault` and `--lang zh|en`.

| Command | Purpose |
| --- | --- |
| `init` | Ensures the ledger and live checklist exist. Existing files (including freeform history) are never overwritten. |
| `record --fact TEXT --cause TEXT --target architecture\|script\|skill\|prompt [--title TEXT] [--kind deviation\|reminder] [--checklist ID] [--failure-class LABEL] [--risk low\|high\|structural] [--decision] [--date YYYY-MM-DD]` | Appends a structured record to the ledger. `--failure-class` takes one of the five fixed labels above; `--risk high` or `--risk structural` flags a same-class sweep and hard-check requirement on first occurrence, while `--risk low` applies a lightweight fix with tagging and auto-escalates on the second occurrence of the same issue or class. `--decision` marks the entry as awaiting human decision. |
| `close ID --evidence TEXT [--enforced-by LAYER] [--graduate \| --keep-checklist]` | Marks a structured entry as verified closed. If it links to a live checklist item and the fix is enforced by architecture or script, automatically graduates that item off the live checklist. |
| `checklist-add TITLE [--why TEXT] [--ledger ID]` | Adds a high-risk live checklist item that cannot yet be scripted. |
| `checklist-remove ID --reason TEXT` | Removes an item from the live checklist; when linked to a ledger entry, records the reason on that entry. |
| `daily-review [--peek]` | Daily quiet check. Outputs `"status": "quiet"` and exits 0 when clean; otherwise outputs findings and exits 3. `--peek` does not advance the last-review state. |
| `monthly-audit [--apply] [--stale-days 30] [--archive-days 90] [--today YYYY-MM-DD]` | Monthly quiet audit, defaulting to dry-run. Exits 0 when quiet and 3 when attention is needed. |
| `audit [--date YYYY-MM-DD \| --days N] [--end YYYY-MM-DD] [--dry-run] [--resume] [--full-backfill] [--workers 1\|2]` | Runs a five-field semantic audit over `01-memory`. The model may optionally emit a fixed `failure_class` label per finding; omitting it does not invalidate an otherwise valid finding. Saves per-chunk checkpoints for `--resume`; windows spanning 7 days or fewer ending no earlier than yesterday count as the recent week, whereas windows ending before yesterday or spanning more than 7 days require `--full-backfill`. |
| `status` | Reports open / closed ledger counts, existing open checkboxes in freeform ledger text, and live checklist counts. |

Existing open items written as `- [ ] **Title**` in freeform ledger text are counted as open and surfaced in reviews, but the CLI never rewrites them; close such items by editing the ledger text directly to keep their history intact.
