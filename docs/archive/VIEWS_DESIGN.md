English | [简体中文](zh-CN/VIEWS_DESIGN.md)

> **[Read-Only Historical Archive]** This document is an early Phase 2 (`02-events-views/`) design draft retained strictly as a historical mechanism reference and is **no longer updated**. For the active architecture, interfaces, and retrieval specifications, see [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md), [`../INTERFACES.md`](../INTERFACES.md), [`../RETRIEVAL_DESIGN.md`](../RETRIEVAL_DESIGN.md), and [`../USER_MANUAL.md`](../USER_MANUAL.md).

# Events & Views Layer Design (`02-events-views/` · Historical Archive)

Status: **Historical stage design reference (directory layout and active scheduling are governed by [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md) and [`../ROADMAP.md`](../ROADMAP.md)).** The active runtime lives under `02-spaces/state/` (`lever_secondbrain.views` + `lever_secondbrain.state`), with FTS5 incrementally refreshed by `scripts/capture_tick.sh` and scheduled via `scripts/jobs/nightly.sh`.

This document defines the full design of SecondBrain v2 Phase 2 (`02-events-views/`). Sitting between the immutable verbatim evidence store (`01-memory/`) and long-term topic distillation (`03-cognition-knowledge/`), it served as the primary entry point for high-frequency daily queries.

## 1. Problems to Solve

Real-world Q&A testing against `01-memory/` exposed two recurring problems:

1. **Slow overview Q&A and heavy context**: When asked "what did I do today?", an agent had to grind through raw daily logs across multiple platforms (hundreds of long dialogue turns) and summarize on the fly, taking nearly three minutes.
2. **Mistaking past intermediate states for current reality**: Chronological logs contain early proposals, old account names, and unfinished steps; without a final-state projection, agents easily misreport intermediate states as current status.

`02-events-views/` specifically solves both problems while keeping `01-memory/` strictly append-only as a verbatim evidence store.

## 2. Three-View Structure (Horizontal, Vertical, and Single-Screen Snapshot)

Every file under `02-events-views/` is a **pure derived view** that can be rebuilt at any time from `01-memory/` and authoritative fact files; it never holds irreplaceable primary data.

### 2.1 Daily Summaries (`daily/YYYY-MM-DD.md`) — Horizontal Day-by-Day View
- One concise Markdown file per day (a few hundred words).
- Consolidates the day's main progress across all dialogue platforms, finalized decisions, and open to-dos, anchored with exact `coordinate` references into `01-memory/`.
- Answers "what did I do today / yesterday?" in seconds instead of multi-minute raw scans.

### 2.2 Master Event Index (`event-index.md`) — Vertical Event-by-Event Thread
- A single vault-wide cross-day event table threading each event's progress across dates into one timeline.
- Standard fields: event, status, first raised, last updated, one-line latest status, blockers / next steps, and verbatim coordinates.
- **Latest state supersedes intermediate history**: Whenever a name changes, a payment completes, a plan pivots, or a milestone finishes, the table updates directly to the verified current state rather than keeping misleading intermediate phrasing.

### 2.3 Hot Memory Card (`hot-memory.md`) — Top-Level Single-Screen Snapshot
- Strictly kept within a single screen.
- Automatically projected from `event-index.md` to surface the most active threads, recent key decisions, and open blockers so a newly opened agent window gets up to speed immediately.

## 3. Final-State Reconciliation Against Authoritative Fact Files

Dialogue logs capture intent, discussion, and sign-off, whereas final engineering outcomes usually live in persisted files on disk.

When generating or updating `02-events-views/`, the distiller takes dual inputs:
1. **Primary input**: Two-sided dialogues from `01-memory/` (`user` + `assistant`, skipping `record` process-log noise), ensuring brief confirmations like "agreed" or "go with option 2" recover their full context.
2. **Final-state reconciliation sources**: Persisted fact files such as `vault/evolution-log.md`, hardware and operations inventories (`ops-inventory`), and repository `CHANGELOG.md`. For final outcomes such as account names, server IPs, payment confirmations, and deployment states, the reconciled fact files take precedence.

## 4. Query Routing & Role Filtering Rules

Agents connected to SecondBrain follow natural-language auto-triggering (see [`../AGENT_ACCESS.md`](../AGENT_ACCESS.md)) and route queries by intent:

| Query Type | Read Path | Role Filtering Strategy |
| --- | --- | --- |
| Today's or recent overview (e.g., "what did I do today?") | Read Layer `02` `daily` summary first; if new dialogue arrived after the day's last view build, read only the incremental `01` entries after the cutoff. For a completed past date (strictly before today) whose daily summary exists with `cutoff` >= 23:55, trust the Layer `02` daily summary directly and skip Layer `01` incremental catch-up; drill into Layer `01` only when the user asks for verbatim quotes, exact details, or full context reconstruction. For today, or past dates with `cutoff` < 23:55, still apply "`02` + post-cutoff `01` delta". | Read both sides (`user` + `assistant`), skipping `record` process noise |
| Status of an event or project (e.g., "where does X stand?") | Read `hot-memory.md` and `event-index.md` first; drill into Layer `01` by `coordinate` only when asked for details | Read both sides when drilling down |
| Verifying the user's own exact words (e.g., "what did I actually say?") | Query Layer `01` directly via CLI | `--role user` |
| Reconstructing a full discussion scene | Query Layer `01` by `session` | Pull paired `user` + `assistant` (plus `record` on demand) |

Synchronized deliverables in this batch:
- `lever_secondbrain.query.cli` subcommands `date`, `search`, `session`, and `sessions` support `--role` filtering (`user`, `assistant`, `record`, `note`, `all`, or comma-separated combinations).
- The routing and role-filtering instructions above are written into `skills/secondbrain/SKILL.md` and `skills/secondbrain-memory/SKILL.md`.

## 5. Update Cadence & Cost Control

- **Scheduled incremental updates**: By default, an external model pool runs an incremental update once per day during off-peak hours (without consuming primary interactive chat quota), processing only dates and events with new `01` entries or changed fact files. The model comes from the `default` tier of the unified model configuration (see [`../MODEL_CONFIG.md`](../MODEL_CONFIG.md)).
- **Manual on-demand triggers**: Deterministic CLI commands remain available to recompute a single day's view or rebuild Layer `02` in full at any time.

## 6. Fact & State Runtime: Retrieval, Unified Query, and Incremental Hindsight

The converged runtime module is `lever_secondbrain.state` under `02-spaces/state/`, which never modifies `01-memory/`.

- **Local FTS5/BM25 retrieval**: `python3 -m lever_secondbrain.state.cli index|search` maintains `.runtime/state/fts5.sqlite`, supporting character-spaced CJK indexing, mtime/size incremental updates, and date/role/source filters.
- **Unified query entry point**: `python3 -m lever_secondbrain.state.cli query QUERY [--mode auto|fts|hindsight|hybrid] [--limit N]` (default `auto`). `auto` mode probes local Hindsight with a 1-second timeout (a physical latency budget for interactive queries), routes verbatim quotes, filenames, IDs, and dates to FTS5, and routes semantic or timeline questions to Hindsight; when Hindsight is unreachable or errors, it falls back seamlessly to FTS5 and sets `fallback_used` and `fallback_reason` in the output. JSON output includes `mode_requested`, `engine_used`, fallback details, and `results`. Hindsight hits map back to the original `source`, `date`, `chunk`, and `coordinate` via `document_id` and chunk metadata; `hybrid` queries both engines and deduplicates/merges by coordinate.
- **Incremental Hindsight sync**: `sync-hindsight` persists per-chunk SHA-256 cursors and top-level `chunk_chars` in `.runtime/state/hindsight_cursor.json`. Appends and localized edits send only added or hash-changed chunks, keeping `document_id` as the chunk index with `update_mode=replace`; when a file shrinks, trailing documents are removed via local Hindsight `DELETE /v1/default/banks/{bank}/documents/{document_id}`, with unsupported or failed deletions recorded in `pending_cleanup` for retry on the next run. Legacy size/mtime cursors migrate conservatively (unchanged fully synced files backfill hashes locally without resending; unchanged partially synced files resume from the synced prefix; changed legacy files resend from chunk 0 under the old prefix logic and then switch to hash cursors). When `--chunk-chars` is omitted, the recorded value is reused; for legacy cursors, inference succeeds only if a single candidate matches `chunks_total` across all unchanged files, otherwise `chunk_chars_mismatch` is reported and live sending is refused (`--dry-run` only reports). An explicit `--chunk-chars` is always respected, reports `chunk_chars_changed` when it differs from the cursor, and writes back the actual value after a successful sync.
- **Skill routing**: Both skills invoke `python3 -m lever_secondbrain.state.cli query` for general retrieval and recall, while retaining `lever_secondbrain.query.cli` for exact date, session, coordinate, and role-filtered lookups.
