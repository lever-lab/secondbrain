---
name: secondbrain-memory
description: Low-level 01-memory CLI traceback, DIY/batch capture, multi-machine sync, media:// resolution, live-notes mirroring, and OS sealing/plane utilities (`query.cli`, `capture.cli`, `capture.sync`, `media.cli`, `seal`, `live-notes`). Defers high-level semantic MCP routing (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace` including `mode="daily"`, `sb_capture`) to the `secondbrain` skill.
---
# SecondBrain Low-Level Memory & Ops Skill

Chinese documentation: see `docs/zh-CN/`.

> **Scope & Delegation:** High-level read/write routing through the **5 unified semantic MCP primitives** (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace` including `mode="daily"`, `sb_capture`) is owned by the **`secondbrain`** skill. Use this skill when operating low-level `01-memory` CLIs, direct capture/DIY pipelines, remote sync, `media://` resolution, `live-notes` mirroring, or `planes`/`seal` maintenance.

Always inspect `01-memory/` through deterministic CLIs; never scan `vault/` or `01-memory/` directories blindly and never bypass SecondBrain to scrape native client folders directly.

## 1. Low-Level `01-memory` Query & Traceback CLIs (`query.cli`, `state.cli`, `media.cli`)

- **Time window (supports cross-midnight)**:
  `python3 -m lever_secondbrain.query.cli range --from "2026-12-26 23:40" --to "2026-12-27 01:25" [--source S] [--role user,assistant] [--group-by-session]`
- **Full session reconstruction & listing**:
  `python3 -m lever_secondbrain.query.cli sessions --date YYYY-MM-DD [--source S]`
  `python3 -m lever_secondbrain.query.cli session <session_id> [--role user,assistant]`
- **Single-day raw entries**:
  `python3 -m lever_secondbrain.query.cli date YYYY-MM-DD [--stream S] [--role user,assistant]`
- **Exact coordinate verbatim fetch**:
  `python3 -m lever_secondbrain.query.cli get "<rel_path>#<entry_id>"`
- **Direct `01-memory` FTS5 query with neighbor context**:
  `python3 -m lever_secondbrain.state.cli query "<question>" [--source S] [--role R] [--from-date D] [--to-date D] [--stream S] [--session ID] [--context N] [--limit N]`
- **Raw keyword scan across all streams (including DIY streams)**:
  `python3 -m lever_secondbrain.query.cli search "<keyword>" --limit 10`
- **External media pointer resolution**:
  `python3 -m lever_secondbrain.media.cli resolve "media://<mount>/<rel_path>" [--json]`

> **Daily Overview Route:** Never scan `02-spaces/state/daily/` on disk manually. Route daily overviews to `sb_trace(mode="daily", date?)` (or `python3 -m lever_secondbrain.recall.cli trace --mode daily [--date YYYY-MM-DD]`), which automatically reads the daily digest when present, attaches post-cutoff delta entries, and switches to `live_fallback` when today's digest does not exist yet.

## 2. Capture, DIY Streams & Multi-Machine Sync (`capture.cli`, `capture.sync`)

- **Single-socket capture & incremental tick**:
  - Quick note: `python3 -m lever_secondbrain.capture.adapters.note "<text>"`
  - Dialogue archive: `python3 -m lever_secondbrain.capture.adapters.dialogue <file>`
  - Unified capture: `python3 -m lever_secondbrain.capture.cli list|run|tick` (`tick --with-index` refreshes FTS5 automatically)
- **3-tier zero-core-edit DIY capture & verifier**:
  - `python3 -m lever_secondbrain.capture.cli append --stream <stream> --source <src> [...]`
  - `python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream S] [...]`
  - `python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample <path> [--json]`
- **Multi-machine edge-to-hub sync & remote reads**:
  - Outbox sync: `python3 -m lever_secondbrain.capture.sync emit|ingest|flush`
  - Remote read-only query: pass `--remote <base_url>` (with `SECONDBRAIN_READ_TOKEN` or `.runtime/hub.toml`) to `query.cli`. See `docs/DEPLOYMENT.md`.

## 3. Live-Notes Mirror, Three-Plane Policy, OS Sealing & Lifecycle GC (`live-notes`, `planes`, `seal`, `gc`)

- **Mutable live-notes mirror (`02-spaces/state/live-notes/`) & curated Git**:
  - `python3 -m lever_secondbrain.state.cli live-notes list|status`
  - One-way freeze to `01-memory/`: `python3 -m lever_secondbrain.state.cli live-notes freeze <note_ref> [--stream writing|note] [--dry-run]`
  - General curated promotion: `python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep|link|archive] [--dry-run]`
  - Opt-in 1.5-layer curated Git tracking: `python3 -m lever_secondbrain.views.cli init-curated-git [--dry-run] [--json]`
- **Three-plane inspection & two-way-door logical withdrawal / restore**:
  - `python3 -m lever_secondbrain.runtime.planes status|classify`
  - `python3 -m lever_secondbrain.runtime.planes suppress "<rel_path>#<entry_id>" --reason "<reason>" [--dry-run]` (hides entry from recall/views/FTS without modifying `01-memory/` or breaking the SHA-256 chain)
  - `python3 -m lever_secondbrain.runtime.planes unsuppress "<rel_path>#<entry_id>" [--dry-run]` (reversibly restores a logically withdrawn entry)
- **Progressive OS sealing & audited surgery (`seal`)**:
  - `python3 -m lever_secondbrain.runtime.seal status`
  - `python3 -m lever_secondbrain.runtime.seal seal --mode soft|hard|off [--dry-run|--apply]`
  - Hard one-way-door audited surgery (requires `--reason`, integrity pre-check, and root/Admin under `hard` seal): `unseal`, `extract-out`, `redact`
- **Safe-by-default ephemeral lifecycle GC (`gc`)**:
  - `python3 -m lever_secondbrain.runtime.gc status|run|checklist|rotate-logs [--dry-run|--apply] [--json]` (rotates oversized logs, compacts `capture_cursor.json` with lossless `last_user_sha256`, and generates read-only slimming checklists without ever touching `immutable` or `curated` planes)

## 4. Boundaries & New-Source Intake Reminder

- **Cite coordinates:** Always cite the exact `coordinate` (`<rel_path>#<entry_id>`) with verbatim quotes; never present a secondary summary as verbatim text.
- **Plane safety:** Never rewrite historical `vault/01-memory/` files; never traverse protected zones or files marked `ai-stop` / `禁止读取`.
- **New-source intake reminder (Kernel `PlanePolicy` vs. User-DIY Placement):** The kernel enforces three physical planes — **`immutable`** (`00-principles/`, `01-memory/`), **`curated`** (`02-spaces/` formal cognition, `live-notes/`, `asset://`), and **`ephemeral`** (rebuildable views, indexes, logs) — while the user decides which sources belong to which plane. Whenever the user asks to connect a new note app, folder, or archive, confirm whether it should be permanently locked (`sink="local"` -> `01-memory/`) or editable in place (`sink="live_notes"` / `asset://` -> `02-spaces/`, with optional one-way freeze via `live-notes freeze` or `views.cli promote`) so mutable drafts never accidentally pollute `01-memory/`.
- **Observability:** Rely on native MCP tool-call visibility plus `.runtime/logs/recall_audit.jsonl` (`python3 -m lever_secondbrain.runtime.health --recent-reads 10`); do not emit legacy 4-state text badges.
