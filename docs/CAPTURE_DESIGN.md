English | [简体中文](zh-CN/CAPTURE_DESIGN.md)

# Memory Layer (01-memory) Capture and Storage Design

> This document belongs to the open-source framework core and contains no personal data. Future input sources, import workflows, or format extensions should be appended chronologically under "Evolution and Extension Log" at the end of this document.

## 1. Design Goals and First Principles

The Memory Layer answers one question only: **"When, from what source, did what raw record occur?"**

Every design decision must satisfy three engineering goals simultaneously:
- **Stability**: Append-only, never overwrite; idempotent deduplication; file locking for concurrent writes; a single failure never corrupts existing memory archive files.
- **Maintainability**: Plain-text Markdown (readable by both humans and machines); zero third-party dependencies (Python standard library only); all paths loaded from `lever_secondbrain/paths.toml`; runtime cursors strictly isolated under `.runtime/`.
- **Extensibility**: One unified write entrypoint across the entire system (`append_entry()`); any new source (chat tools, personal journals, legacy notes, reading excerpts) only needs a thin adapter that normalizes records into `CaptureEntry` and feeds them into the same interface.

## 2. Directory Layout and Format Specification (`sb-mem-v2`)

`lever_secondbrain/paths.toml` declares **4 built-in core text and index streams** under a single `[streams]` table (consolidating and retiring the overlapping legacy `[substores]`) plus `attachments/` (localized Chinese vault: `附件/`):

```text
vault/01-memory/          # Localized Chinese vault: vault/01-记忆层/
├── dialogue/             # Auto-captured AI dialogues across platforms: YYYY-MM-DD__<source>.md (user / assistant / record) [zh-CN: 对话/]
├── notes/                # Fleeting thoughts, lightweight memos, and instant ideas: YYYY-MM-DD.md (default_role=note)       [zh-CN: 随手记/]
├── writings/             # Structured original long-form writings and journals (default_role=note)                          [zh-CN: 文章与日记/]
├── references/           # Curated third-party clippings, book excerpts, media:// & ledger text anchors (default_role=import) [zh-CN: 资料与索引/]
├── attachments/          # YYYY/MM/YYYYMMDD-HHMMSS_<short_hash>.<ext>                                                       [zh-CN: 附件/]
└── streams.toml          # Optional local file declaring on-demand DIY objective streams (health, device, schedule, finance snapshots, etc.)
```

Every archive file is plain Markdown:

```markdown
---
schema: sb-mem-v2
date: 2026-12-25
source: example-agent
---

## [15:45] user · id:20261225-154500-001
<!-- ts: 2026-12-25T15:45:12+08:00 | session: s-01 -->
Original verbatim content, unchanged...
```

- `id` has two exact responsibilities: (1) idempotent deduplication (reruns never duplicate entries); (2) exact primary-source backtrace coordinates for modules in `02-spaces/` (localized: `02-上层空间/`).
- `role` conventions: `user` (the user's own utterance), `assistant` (assistant reply), `note` (the user's original quick notes / writings / journals), `import` (third-party clippings or external excerpts), `record` (process logs or daily-aggregated DIY objective records).

## 3. Pros, Cons, and Trade-offs (Transparent Record)

### Pros
1. **Zero-friction capture**: The bottom layer splits by write mode (dialogue vs. quick note) and never forces topic categorization at capture time.
2. **Human- and machine-readable, zero lock-in**: No proprietary database; any text editor can open and read files directly, ensuring long-term portability.
3. **Single write socket, cleanly decoupled**: Concurrency locking, deduplication, path resolution, and cursor updates are all centralized in `writer.py`; onboarding new platforms does not affect core stability.
4. **Open-source ready**: Bound to no specific platform or personal directory names; anyone can clone and initialize their own vault.

### Cons and Known Limitations
1. **Continuous dialogues crossing midnight are split by calendar day**: For example, a discussion from 23:55 to 00:15 lands across two adjacent daily files.
   - *Mitigation*: The bottom layer records faithfully by physical timestamp; cross-day continuity is handled by the first-class `session` field (`lever_secondbrain.query.cli session` / `range`) and the upper-layer `02-spaces/state/event-index.md` (localized: `02-上层空间/事实与状态/事件总检索表.md`), avoiding high-coupling session-stitching logic in the bottom layer.
2. **Append-only means old and revised views on the same topic coexist**: Changing one's mind never erases historical records.
   - *Mitigation*: Preserving evidence of how thinking evolved is core value of the Memory Layer; the "current latest conclusion" is presented by upper-layer views.
3. **Not suited for millisecond-scale high-frequency streaming logs or large binary blobs**: Markdown append is aimed at human-readable text.
   - *Mitigation*: Images, PDFs, sensor streams, and other binary artifacts are integrated via "externalized binaries + text-layer summaries and pointers" or the sibling `attachments/` (`附件/`) directory.

## 4. Extension Guide: Connecting Personal Journals, Legacy Notes, and New Platforms

When adding any new input source, **never write files directly into `vault/01-memory/` (`vault/01-记忆层/`) by string concatenation**. Always follow this two-step contract:

1. **Write a thin Adapter / Importer**: Place it under `lever_secondbrain/capture/adapters/` (or create as needed) to parse external data into standard `CaptureEntry` records:
   - `timestamp`: The true time the record occurred (when importing legacy journals/notes, preserve original creation dates rather than the import date);
   - `source`: Source identifier (such as `journal`, `legacy-notes`, `web-clip`, or a specific chat tool name);
   - `kind`: `dialogue` for conversations; `note` for journals, fleeting thoughts, or legacy note imports;
   - `role`: `note` for journals; `import` for historical external imports;
   - `entry_id`: A stable, reproducible ID (for example `origin_file + content_hash`) so re-running the importer is strictly idempotent;
   - `content`: Keep the original text intact without silent rewriting or truncation.
2. **Call `append_entry()` and run validation**: After writing, run `lever_secondbrain/capture/validator.py` to verify format and deduplication integrity.

## 5. Evolution and Extension Log (Append-Only)

- **2026-12-25 · v2.0 Initial Release**: Established the `dialogue/` (`对话/`) + `notes/` (`随手记/`) dual layout, minimal `sb-mem-v2` format, single write entrypoint `writer.py` (file lock + idempotent deduplication + `.runtime/cursors/` cursors), and the `validator.py` format validator.
- **2026-12-25 · v2.0.1 Locked Core Memory Layer Conventions**:
  - Standardized directory naming to `01-memory/` (`01-记忆层/`, parallel in authority to `00-principles/` / `00-原则层/` with opposite mutation mechanics).
  - Followed minimalism and maximum fidelity: no complex content filtering or interception in the write layer; everything entering a dialogue is preserved faithfully, while secrets and highly sensitive data are physically isolated at the source.
  - Legacy vault cutover uses a one-time lossless conversion to `sb-mem-v2` without maintaining dual-format compatibility.
  - Memory Layer read paths and agent access mechanisms (direct file read vs. dedicated MCP protocol layer) were scoped for the next design iteration.
- **2026-12-25 · v2.1 Added Personal DIY Data Stream Extension Framework + Read-Only Query Core and Skills**:
  - `writer.py` supports onboarding personal DIY data streams (health metrics, device daily logs, reading excerpts, etc.) with zero core code changes via local `vault/01-memory/streams.toml` or custom `kind`/`stream_dir`, adding the `record` role.
  - Added `lever_secondbrain/capture/adapters/` (`base.py` adapter protocol + generic `example_diy.py` example); all DIY sources flow through the single `append_entry()` socket.
  - Added the `lever_secondbrain/query/` read-only query core and CLI (automatically scanning built-in streams and all DIY streams), plus open-source skill packs `skills/secondbrain/` and `skills/secondbrain-memory/`.
- **2026-12-26 · Added AGY Capture Adapter**: Added the `agy` dialogue adapter (`lever_secondbrain/capture/adapters/platforms/agy.py`); directory scans read only untruncated `transcript_full.jsonl`, unwrap `<USER_REQUEST>` envelopes, record `PLANNER_RESPONSE` turns with `tool_calls` as `record`, deduplicate consecutive repeated `USER_INPUT` retries within the same turn, and skip subagent sessions lacking `USER_INPUT` (while advancing cursors).
- **2026-12-26 · Engineering Hardening Batch**: Added byte-for-byte fidelity golden tests, unified query entrypoint `lever_secondbrain.state.cli query`, resumable downstream job checkpoints, rolling 7-day explicit window gate with `--full-backfill` (windows ending yesterday pass directly), and Hindsight per-chunk sha256 cursors, tail deletion, and persisted `chunk_chars`; capture remains strictly append-only and never rewrites stored entries.
- **Single Directory Source of Truth and Unified Four Source-Kind Plugins**: Consolidated `lever_secondbrain/paths.toml` into 4 built-in core streams (`dialogue`, `note`→`notes/`, `writing`→`writings/`, `reference`→`references/`), retiring redundant `[substores]`; extended local `streams.toml` to support `[streams.<name>]` table syntax and `default_role`; formally declared the 4 source-kind plugin classes (`stream`, `snapshot_diff`, `batch_import`, `summary_pointer`) in `lever_secondbrain/capture/adapters/base.py` and `registry.py`; added per-source `interval_seconds`, `stream`, and `default_role` controls in `.runtime/capture_sources.toml` and `lever_secondbrain.capture.cli tick|run`.
- **Apple Notes Read-Only `snapshot_diff` Adapter**: Added `apple_notes` (`lever_secondbrain/capture/adapters/platforms/apple_notes.py`), supporting live macOS read-only `apple-notes://local` (via read-only JXA `osascript -l JavaScript`, never modifying Notes and never reading `NoteStore.sqlite` directly) and deterministic offline JSON fixtures; defaults to full capture + `exclude_folders` denylist + optional `include_folders` allowlist, non-disableable hard blocks for password-locked notes, protected directories, Recently Deleted, and `ai-stop`, JXA `since_days` pushdown and `osascript_timeout` control, and per-source namespaced snapshot-diff cursors.
- **Multi-Framework Capture Noise Filtering and Duplicate Probe-Key Disambiguation**: Added the shared deterministic system-injection noise classifier (`lever_secondbrain/capture/noise.py`), DSH protocol-level `data.source.kind` filtering, Codex/AGY/unified stream-pipeline filtering (recording `filtered_noise` so noise-only polls do not trigger false silent-stall alerts), and duplicate `(adapter, source)` probe-key disambiguation in `lever_secondbrain/capture/cli.py`.
- **Cross-Platform Stdlib File Locking and WorkBuddy Live-Log Upgrade**: Added `lever_secondbrain/runtime/filelock.py` (POSIX `fcntl.flock` + Windows `ctypes` `LockFileEx`/`UnlockFileEx`), unified cross-platform file locking across the entire engine and fixed the `writer.py` lockfile open mode to `"a+"`; upgraded the `workbuddy` adapter and `discover.py` based on live Windows 11 WorkBuddy 5.13.2 logs (prioritizing `~/.workbuddy/projects/` by default, stripping `<system-reminder>` and unwrapping `<user_query>`, and paired-filtering `<cb_summary>` context compactions and `schedule`/`agent` automated turns by `providerData.conversationRequestId`).
- **Generic Historical Markdown Archive Batch Importer (`markdown_archive`, `batch_import`)**: Added `lever_secondbrain/capture/adapters/platforms/markdown_archive.py` (pure Python 3.9+ stdlib); supports plain Markdown directories or export bundles with `notes/` + `.secondbrainignore` + `metadata/sensitive-skip-manifest.json` + `audio/`, enforcing non-disableable multi-layer sensitivity, protected-zone, symlink-escape, and PII hard gates (files matched by `.secondbrainignore` or the sensitive manifest are never opened; reports leak zero sensitive values), true creation-date correction (automatically overriding bulk-migration `created_at` when a title/filename date is earlier, and skipping undated files by default without fabricating dates), local TOML routing rules (`templates/runtime/markdown_archive_rules.example.toml`), deterministic body deduplication, and companion audio `media://` logical pointers; added `--rules`, `--media-mount`, and `--report-json` (atomic `0o600` write) to `capture run`; `batch_import` relies solely on `entry_id` idempotency without writing `capture_cursor.json`, and `capture tick` explicitly rejects scheduling `batch_import`.
- **Live Notes In-Place Mirror (`sink="live_notes"`) and `01-memory/` Tamper-Evident Integrity Chain**: Added `lever_secondbrain/state/live_notes.py` and `apple_notes.fetch_live_notes()`, supporting `sink="live_notes"` (plus optional `freeze_folders` / `freeze_stream`) in `capture.cli` to mirror editable notes 1-to-1 in place under `02-spaces/state/live-notes/` (localized: `02-上层空间/事实与状态/活备忘录/`), soft-archiving upstream deletions to `_archived/` without physical deletion, one-way idempotently freezing finalized notes into `01-memory/` via `freeze_folders` or `state.cli live-notes freeze`, and automatically indexing active live notes in `upper_fts.sqlite` (the `live_notes` layer); simultaneously landed `lever_secondbrain/safeguards/integrity.py`, a plain-text prefix SHA-256 tamper-evident fingerprint chain strictly covering plain-text `.md` files in `01-memory/` (never touching `02-spaces/`, `live-notes/`, or external `media://`).

## 6. Four Core Memory Streams, On-Demand DIY Streams, and Unified Four Source-Kind Plugins

### 6.1 Four Built-in Core Streams + On-Demand DIY (`streams.toml`)

| Category | Stream Key | Default Directory (EN / zh-CN) | Typical Sources | Default `role` |
| --- | --- | --- | --- | --- |
| **Core 1** | `dialogue` | `dialogue/` (`对话/`) | AI dialogues and CLI sessions across platforms | `user` / `assistant` (`record` for process logs) |
| **Core 2** | `note` | `notes/` (`随手记/`) | Fleeting thoughts, lightweight memos, editable-note change snapshots | `note` |
| **Core 3** | `writing` | `writings/` (`文章与日记/`) | Structured original long-form writings and journals | `note` |
| **Core 4** | `reference` | `references/` (`资料与索引/`) | Curated third-party clippings, book excerpts, `media://` and structured-ledger text anchors | `import` |
| **On-Demand DIY** | Declared in `streams.toml` | e.g., `health/`, `device/`, `schedule/`, `finance/` (`健康/`, `设备/`, `日程/`, `财务快照/`) | Daily sleep/vitals summaries, major device events, schedule skeletons, redacted finance snapshots | `record` (specified via `default_role`) |

On-demand objective streams are no longer hardcoded in `lever_secondbrain/paths.toml`; instead, declare them in local `vault/01-memory/streams.toml` (localized: `vault/01-记忆层/streams.toml`), supporting both shorthand (`health = "health"`) and table syntax with `default_role`:

```toml
[streams.health]
dir = "health"
default_role = "record"

[streams.device]
dir = "device"
default_role = "record"
```

**Three-step standard path to add a DIY raw asset with zero core code changes**: (1) declare the stream name, directory, and optional `default_role` in `streams.toml`; (2) reuse the generic CLI or write a thin `CaptureAdapter` producing `CaptureEntry` records; (3) if automatic capture is desired, register it in `.runtime/capture_sources.toml` with its own `interval_seconds`.

### 6.2 One Core Pipeline + Four Source-Kind Plugins

The entire system shares one foundational pipeline (`CaptureEntry` → `writer.py` locking/idempotent deduplication/validation → incremental FTS5 → `.runtime/capture_sources.toml` scheduling and health probes → optional `outbox`/HTTPS `ingest`). Adapters declare one of four `source_kind` classes (defined in `lever_secondbrain/capture/adapters/base.py` and exposed uniformly via `lever_secondbrain.capture.registry.list_adapters()`):

| `source_kind` | Applicable Shape | Incremental & Write Semantics |
| --- | --- | --- |
| `stream` | Append-only log sources (AI dialogues across platforms; default for all dialogue adapters) | Incremental tailing via file signature + safe JSONL byte-offset cursors |
| `snapshot_diff` | Editable document snapshot sources (e.g., local note apps) | Strictly one-way read-only against the source store; appends snapshots only when normalized body content substantively changes (`doc_id + mtime + content_hash`) |
| `batch_import` | Historical bulk backfill sources | Enforces `--dry-run` preview workflow, preserves true creation `timestamp`, and separates original writings (`note`) from third-party clippings (`import`) |
| `summary_pointer` | Aggregated / pointer sources | Aggregates at capture time into daily/periodic objective summaries (`record`), or emits `media://` / structured-ledger text anchors |

### 6.3 Media and Attachment Specification ("Externalized Attachments, Path Pointers, Text Anchors")

- **Physical bucketing**: Images, PDFs, audio, and short video clips are stored under `vault/01-memory/attachments/YYYY/MM/` (localized: `vault/01-记忆层/附件/YYYY/MM/`), named `YYYYMMDD-HHMMSS_<short_hash>.<ext>` (collision-free and content-deduplicated).
- **No duplicate storage for oversized media**: Long videos and large photo libraries stay in dedicated external media libraries; the Memory Layer stores only external pointers or keyframe thumbnails (for the logical pointer contract, see [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md)).
- **Text anchors**: Memory archive files reference attachments via standard relative Markdown links accompanied by a short `[text index]` block (manual caption, OCR output, or speech transcript) directly below, ensuring plain-text search hits multimedia content directly.

### 6.4 Open-Source-First Principle (Do Not Reinvent the Wheel)

The core repository maintains only the thinnest **format contracts and glue sockets**; heavy capabilities call or interoperate with mature open-source projects (pluggable, no hard lock-in):
- **Reading, editing, and backlinks**: Directly compatible with Obsidian, Logseq, Foam, and other standard Markdown tools—no custom editor.
- **Document and media-to-text**: Prefer `MarkItDown` / `Docling` for PDF/Office/web parsing; `Whisper` / `faster-whisper` for speech transcription; `PaddleOCR` / `Tesseract` for image OCR.
- **Screen and device activity metrics**: Prefer open-source collectors such as `ActivityWatch`, using only a thin adapter to summarize into `device/` (`设备/`).
- **Full-text search and sync/backup**: Prefer `ripgrep` / `sqlite-fts5` for search; `Immich` / `Jellyfin` for large media management; `rsync` + `age` / `Restic` / `Syncthing` for sync and encrypted backup.

## 7. General Capture Entrypoints, Legacy Vault Migration, and Built-in Core Streams (v2.3)

All entrypoints write exclusively through `writer.append_entry()`, never by composing `01-memory/` files directly.

### 7.1 Quick Note Entrypoint `lever_secondbrain/capture/adapters/note.py`

```bash
python3 -m lever_secondbrain.capture.adapters.note "A fleeting thought" --tags idea,reading --source journal
echo "Multi-line note from stdin" | python3 -m lever_secondbrain.capture.adapters.note --time 2026-12-25T08:30:00
```

- Writes to `01-memory/notes/YYYY-MM-DD.md` (localized: `01-记忆层/随手记/YYYY-MM-DD.md`) with `role=note`.
- Reads body from positional arguments, or from `stdin` when omitted; `--time` accepts `HH:MM`, `YYYY-MM-DD`, or ISO datetime (defaults to current time).
- `--tags` writes `tags: ...` into the entry's `origin` metadata comment; `--id` accepts a stable ID for idempotency.

### 7.2 General Dialogue Archiver `lever_secondbrain/capture/adapters/dialogue.py`

```bash
python3 -m lever_secondbrain.capture.adapters.dialogue export.jsonl
cat export.json | python3 -m lever_secondbrain.capture.adapters.dialogue --source my-agent
```

- Accepts JSONL or a JSON array. Fields: `timestamp` (required, ISO or epoch seconds/milliseconds), `content` (required), `source`, `role`, `id`, `session_id`, `metadata`; `time`/`at` and `text`/`message` are accepted as aliases.
- Writes to `01-memory/dialogue/YYYY-MM-DD__<source>.md` (following the writer's per-source file split). Records with `id` deduplicate automatically on rerun; `session_id`/`metadata` are recorded in the `origin` comment.
- Common role aliases (`human`, `ai`, `bot`, etc.) map to `user`/`assistant`; unrecognized roles are reported per record while valid records still write, exiting with status code 1.

### 7.3 One-Time Legacy Vault Converter `lever_secondbrain/capture/migrate_v1.py`

```bash
python3 -m lever_secondbrain.capture.migrate_v1 --src <legacy_dir_or_file> --dry-run --report-json /tmp/migrate-report.json
python3 -m lever_secondbrain.capture.migrate_v1 --src <legacy_dir_or_file>
```

- Scans legacy memory archive files containing `<!-- sb-day-1 ... -->` headers in read-only mode, slicing fenced body content strictly by each `sb-row`'s `bytes` byte length so embedded code fences, `##` headings, and literal `sb-row` strings stay untouched, and verifies body integrity with `sha256`.
- Preserves timestamps (`at` milliseconds restored in UTC+8, falling back to heading time or archive date when absent), source, role (`user`/`assistant`; `confirmation`/`progress` mapped to `record`), original `kind`, and session `thread` prefix; entry IDs are `v1-` + first 16 characters of `rev`, guaranteeing idempotent reruns.
- `same_body_as` alias rows resolve their body from the referenced entry within the same file.
- Runs `validator.py` on every generated v2 archive file after writing and reports files scanned, rows parsed, entries written, duplicates skipped, validation passes/failures, and error details; `--dry-run` reports without writing. Legacy source files are never modified.
- Known boundary: the writer trims leading and trailing blank lines from bodies; body lines colliding with `## [HH:MM] <role> · id:<id>` are completely immunized by Phase 3A's stateless bijective escaping in `writer.py`/`reader.py`, guaranteeing byte-for-byte roundtrip fidelity.

### 7.4 Validator Adjustments

`validator.py` treats only lines matching `## [HH:MM] <role> · id:<id>` as entry headings; ordinary `## ` Markdown headings inside entry bodies are no longer flagged as format errors, while duplicate-ID checks remain enforced.

### 7.5 Four Built-in Core Streams Ready Out of the Box

- The 4 core text and index streams are declared once under `[streams]` in `lever_secondbrain/paths.toml` (English defaults: `dialogue`, `note`→`notes`, `writing`→`writings`, `reference`→`references`; Chinese localized overrides in `templates/paths.zh-CN.toml`: `dialogue=对话`, `note=随手记`, `writing=文章与日记`, `reference=资料与索引`); attachments live under `[attachments]`.
- `writer.py` loads built-in streams and their default roles from this declaration (`note`/`writing` default to `note`, `reference` defaults to `import`); `query/reader.py`'s `--stream` accepts both stream keys and localized directory names.
- `templates/vault/01-memory/` pre-creates only those 4 core directories plus `attachments/`, eliminating empty-shell directory debt.
- `vault/01-memory/streams.toml` declares additional on-demand DIY objective streams (with optional `default_role`).

## 8. Session Continuity and Unified Multi-Machine Two-Way Architecture (v2.4)

### 8.1 First-Class Field `session` (No Fragmentation Across Windows or Midnight)

- Write side: `CaptureEntry` adds `session` and `machine_id`. The writer stores them in the metadata comment directly beneath the entry heading: `<!-- session: <id> | machine: <machine_id> | origin: ... -->`. Legacy entries without these fields remain completely unchanged and backward-compatible.
- Producers: `dialogue.py` populates first-class `session` / `session_id` and `machine_id`; multi-machine sync packages carry them as well; `migrate_v1.py` maps legacy `thread` to `session` so historical cross-day conversations reconstruct cleanly.
- Read side: `reader.py` parses `session` and `machine_id` on every entry.
  - `python3 -m lever_secondbrain.query.cli session <session_id>`: reconstructs the complete conversation across days and sources ordered by date → time → file → in-file order, without mixing in concurrent windows.
  - `python3 -m lever_secondbrain.query.cli sessions [--date YYYY-MM-DD] [--source S]`: lists entry counts, start/end timestamps, sources, and machines for each session so you can jump directly into any full session.
  - `date` / `search` also support `--session` and `--source` filters.
- Known boundary: entry headings carry minute precision; entries within the same minute preserve write order.

### 8.2 Unified Multi-Machine Flow: Single-Writer Hub + Multi-Edge Capture + Unified Reads

```text
[Edge A/B/C] --emit outbox JSONL--> (Transport: Syncthing/rsync) --> [Hub incoming/] --ingest via writer.py--> vault/01-memory
[Hub vault/] --Mode A: Syncthing Read-Only Mirror--> [Edge Local query CLI]
[Hub vault/] --Mode B: Read-Only HTTP API----------> [Edge query CLI --remote]
```

**Write path (Edge → Hub; the Hub is the sole writer)**
- Edge machines never write directly to `vault/01-memory/`; they append standard packages (`machine_id`, `stream`, `source`, `session`, `role`, `timestamp`, `id`, `content`, `origin`) to a local outbox:
  `python3 -m lever_secondbrain.capture.sync emit --machine <machine_id> --session <sid> "<text>"` → `.runtime/outbox/<machine_id>/<YYYY-MM-DD>.jsonl` (customizable via `--outbox-dir`; queues safely while offline).
- A transport tool delivers edge outboxes to the Hub's `incoming/<machine_id>/` (default `.runtime/incoming/`, overridable via `--incoming-dir`).
- Hub ingestion: `python3 -m lever_secondbrain.capture.sync ingest [--dry-run]`. Every record writes through `writer.py` with `id`-based idempotent deduplication and is verified by `validator.py`; successful files move to `incoming/_processed/<machine_id>/`, while files with errors move to `incoming/_failed/<machine_id>/` for inspection and are never discarded.

**Read path Mode A: Offline-capable local read-only mirror**
- The Hub shares `vault/` via Syncthing as **Send Only**; edge machines configure the same folder as **Receive Only** to obtain a read-only mirror.
- Edge machines run `python3 -m lever_secondbrain.query.cli ...` directly against the local mirror: zero latency, offline-capable, and conflict-free because edge machines never mutate the mirror.
- If an edge machine accidentally modifies its Receive Only copy, Syncthing's "Revert Local Changes" restores it to the Hub's canonical state.

**Read path Mode B: Read-only HTTP API + CLI `--remote`**
- Start on the Hub: `SECONDBRAIN_READ_TOKEN=<token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765` (or `--token-file <path>`).
- Endpoints (all `GET`, read-only): `/health`, `/v1/query?date=&start=&end=&stream=&source=&session=&q=&limit=`, `/v1/session/<session_id>`, `/v1/sessions?date=&source=&stream=`, `/v1/entry?path=<rel_path>&id=<entry_id>`. `POST`/`PUT`/`PATCH`/`DELETE` always return `405`.
- Authentication: `Authorization: Bearer <token>`; missing or invalid tokens return `401`. Binds to `127.0.0.1` by default; refuses to bind non-loopback addresses without a token unless `--allow-unauthenticated` is explicitly passed. Cross-machine access should always travel over an encrypted tunnel or reverse proxy rather than plain public HTTP.
- Edge CLI: `python3 -m lever_secondbrain.query.cli --remote http://<hub>:8765 session <sid>`, supplying the token via `--token` or `SECONDBRAIN_READ_TOKEN`; subcommands and output match local mode identically.

### 8.3 Three-Tier Deployment Modes (Progressive Scaling, Zero Network Dependencies by Default)

All multi-machine and remote sync capabilities are **optional extensions**. Single-machine users can clone and run out of the box with zero networking or background services required:

1. **Mode A (Default & Recommended): Single-Machine Local Mode**
   - Single computer: clone the repository and read/write `vault/` and `lever_secondbrain/query/cli.py` locally.
   - Zero network setup, zero resident server daemons, zero external dependencies.
2. **Mode B (Recommended for Multi-Machine / Multi-Site): Always-On Local Hub + Self-Hosted Public Relay with Encrypted Forwarding**
   - **The sole authoritative Hub always stays on an always-on local host**; memory data never rests on public cloud disks.
   - **Avoids third-party NAT-traversal services** (which suffer from instability, throttling, and disconnects), instead using a self-owned static public server purely for encrypted forwarding (**must be wrapped in TLS/HTTPS or a WireGuard encrypted tunnel**; never expose plaintext HTTP directly to the public internet).
   - Remote/edge machines can use the read-only query API (`cli.py --remote`) and/or a local read-only mirror; on the write path, alongside Syncthing/rsync, the Hub can optionally enable a Bearer-Token-authenticated ingest endpoint (`POST /v1/ingest`) that still writes strictly into `incoming/<machine_id>/` before deduplicated ingestion through the Hub's sole `writer.py`, allowing reads and writes to share one encrypted tunnel.
3. **Mode C (Fallback Only, Not Recommended): Self-Rented Private Cloud VPS Hosting the Hub**
   - Fallback solely for users who have no always-on local computer yet require multi-device access, deploying the Hub on a privately rented cloud VM.
   - Because of cloud-disk privacy boundaries and ongoing rental costs, this document explicitly marks it as **not preferred**; Mode A or Mode B remains recommended.

**Isomorphic and Hybrid Coexistence**: All three modes run the **exact same codebase, formats, and protocols**, differing only in where the sole Hub lives and whether external edge nodes attach to it. Agents on the Hub machine read/write locally (zero network overhead) while other machines attach as edge nodes—naturally hybrid. Moving the Hub later requires only updating the target address on edge nodes.

### 8.4 Connection Configuration and Optional Remote Ingest (v2.0.2)

- Connection settings are resolved uniformly by `lever_secondbrain/runtime/config.py` with precedence: CLI flags > environment variables > gitignored local `.runtime/hub.toml` > defaults; template in `templates/runtime/hub.example.toml`.
- `lever_secondbrain/query/server.py` remains strictly read-only by default. Passing `--enable-ingest` opens `POST /v1/ingest` protected by an independent ingest token (the read-only token cannot write); batches land in `.runtime/incoming/<machine_id>/` and then flow through `sync.ingest_incoming()` → `writer.py` + `validator.py`.
- When an edge machine's `--sink remote` delivery fails (connection error or rejection), records automatically spill to the local outbox and can be replayed later via `python3 -m lever_secondbrain.capture.sync flush`.
- For full deployment, encrypted forwarding, and host migration procedures, see [`DEPLOYMENT.md`](DEPLOYMENT.md).

## 9. Unified Capture Entrypoint and Sinks + 12 Built-in Adapters and 3-Tier DIY

### 9.1 Unified Entrypoint: `lever_secondbrain/capture/registry.py` + `lever_secondbrain/capture/cli.py`

- Every platform adapter implements the same interface: `name`, `description`, `default_source`, `source_kind`, and `parse_path(path, *, source=None, machine_id=None) -> ParseResult` (`entries` + `errors` + `files_scanned`). Both files and directories are accepted, with recursive directory scanning; malformed lines are recorded in `errors` without aborting the batch.
- The registry ships **12 built-in adapters**: 8 dialogue platforms (6 Tier-1 primary hosts `agy`, `codex`, `claude_code`, `dsh`, `workbuddy`, `qwen`, plus community experimental `grok`, `gemini`), `apple_notes` (`snapshot_diff`), `markdown_archive` (`batch_import`), `sb_day1` (legacy migration stream), and generic `dialogue` JSONL; it also supports hot-loading zero-core-edit local plugins from `.runtime/adapters/<slug>.py` via `local:<slug>` (for the full DIY protocol and scaffolds, see [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md)).

```bash
python3 -m lever_secondbrain.capture.cli list [--include-local] [--json]
python3 -m lever_secondbrain.capture.cli run <adapter> --src <file_or_dir> [--sink local|outbox|remote|live_notes] [--source S] [--rules PATH] [--media-mount NAME] [--report-json PATH] [--machine ID] [--outbox-dir D] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli append --stream <stream> --source <src> [--role ROLE] [--time T] [--id ID] [--file PATH | TEXT] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream S] [--default-role ROLE] [--source SRC] [--machine ID] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample <file_or_dir> [--stream S] [--json]
```

### 9.2 Unified Sinks

- `--sink local` (default): writes each entry via `writer.append_entry()` with idempotent deduplication, then runs `validator.py` on every written file.
- `--sink outbox`: writes each entry via `sync.emit_outbox()` into `.runtime/outbox/<machine_id>/` (requires `--machine`), delivered to the Hub and ingested via `sync.py ingest`.
- `--sink remote`: posts to the Hub's `POST /v1/ingest`, falling back automatically to the local outbox on connection failure.
- `--sink live_notes`: for editable-note adapters (such as `apple_notes`), mirrors upstream notes 1-to-1 in place into `02-spaces/state/live-notes/` (localized: `02-上层空间/事实与状态/活备忘录/`), soft-archiving upstream deletions to `_archived/`, freezing one-way idempotently into `01-memory/` only when matching configured `freeze_folders` or invoked via `state.cli live-notes freeze`, and reporting counts under `live_notes`.
- `--dry-run`: parses and reports only, writing no files.
- Summary fields: `adapter`, `sink`, `files_scanned`, `parsed`, `written`, `duplicates`, `queued`, `errors`, `validated`, `sessions`.

### 9.3 Session, ID, and Source Conventions

- `session`: uses the platform's native session ID (Codex `session_meta.payload.id`, DSH header `id`, WorkBuddy/Qwen `sessionId`, Grok `session_id`/`thread`, Gemini `sessionId`), falling back to filename when absent, ensuring complete session reconstruction across files and calendar days.
- `id`: `<platform>-<session>-<native_message_id>`; when no native ID exists, hashes session + role + timestamp + content so re-running the same file never creates duplicates.
- `source` defaults to the platform name and can be overridden via `--source` (e.g., to distinguish different bots).

### 9.4 Platform Formats

| Adapter | `source_kind` | Verification Level | Input Format | Extracted Messages |
| --- | --- | --- | --- | --- |
| `agy` | `stream` | **Live-verified** | `<uuid>/.system_generated/logs/transcript_full.jsonl` (directory scans skip truncated `transcript.jsonl` and `chunks/`) | Unwraps `<USER_REQUEST>` from `USER_INPUT` as `user` (deduplicating consecutive retries within the same turn, keeping the first); `PLANNER_RESPONSE` with text becomes `assistant` without `tool_calls` or `record` with `tool_calls`; skips tool/system/error rows, non-`DONE` rows, and internal subagent/workflow files |
| `codex` | `stream` | **Live-verified** | Rollout JSONL, rows `{timestamp, type, payload}` | Text blocks from `response_item` where `payload.type=message` and `role` is `user`/`assistant`; byte-offset incremental parsing; strips host-injected envelopes; assistant messages with `phase == "commentary"` map to `record`, while `final_answer` or missing phase stay `assistant` |
| `claude_code` | `stream` | **Tier-1 unit & sandbox verified** | `~/.claude/projects/<slug>/*.jsonl` | Text blocks where `type` is `user`/`assistant` and `message` is a dict (ignoring `tool_use`/`tool_result`/`thinking`); skips `isSidechain`/`isMeta`/summary rows and pure machine-injected blocks like `<system-reminder>`/`<command-name>`/`<local-command-stdout>`; wired to `noise.py` and byte-offset incremental parsing |
| `dsh` | `stream` | **Live-verified** | `session[.vN].jsonl` (optionally `.zstd`), first line is session header | Text blocks from `user/message` (protocol-first filter dropping `data.source.kind != "user"`, then `noise.py`) and `assistant/message` (`data.message`); `.zstd` decompression falls back cleanly across `compression.zstd` (Python 3.14+) → optional `zstandard` → `zstd` binary on `PATH` and common cross-platform install locations |
| `apple_notes` | `snapshot_diff` | **Live-verified** | `apple-notes://local` (macOS Notes read-only JXA) or offline JSON fixture file/directory | Unlocked, non-blocked notes → written to `note` stream (`role=note`); HTML automatically sanitized to plain text; appends a snapshot only when normalized body SHA-256 substantively changes |
| `markdown_archive` | `batch_import` | **Unit & sandbox verified** | Plain Markdown directory or export bundle with `notes/`, `.secondbrainignore`, `metadata/sensitive-skip-manifest.json`, `audio/` | Filtered by multi-layer sensitivity/privacy/empty-body/undated gates, routed via local TOML rules and `category` to `writing` (`note`), `note` (`note`), or `reference` (`import`), preserving true creation date and optionally attaching companion audio `media://` logical pointers |
| `sb_day1` | `stream` | **Live-verified** | Legacy `sb-day-1` / `sb-row` memory archive Markdown | Entry ID matches `migrate_v1` (`v1-<rev[:16]>`); keeps `user` rows by default (`SB_SBDAY1_ROLES`); supports `SB_SBDAY1_SOURCE_PREFIX` source filtering (e.g., `grok-`) |
| `dialogue` | `stream` | **Generic unit verified** | Generic JSONL / JSON array | Standard `timestamp`/`content`/`role`/`session`/`id` rows |
| `workbuddy` | `stream` | **Live-verified (Windows 11 / WorkBuddy 5.13.2)** | `~/.workbuddy/projects/<slug>/<uuid>.jsonl` (skips `*.ledger.jsonl`; `~/.workbuddy/sessions/` holds only process PID JSON) | `type=message` with `role` in `user`/`assistant`; human `user` turns strip leading `<system-reminder>` sections and unwrap `<user_query>` envelopes (backward-compatible with unwrapped plain text); skips `isSummary`/`isCompacted`/`isCompactInternal`, `<cb_summary>` compactions, and `__codebuddyInitiator`/`__codebuddyInteractionType` scheduled/automated triggers, paired-filtering corresponding `assistant` outputs by `providerData.conversationRequestId` while keeping completed (`status` empty or `completed`) human replies (with unified stream-pipeline `noise.py` fallback) |
| `qwen` | `stream` | **Tier-1 unit & sandbox verified** | `~/.qwen/{projects,sessions,tmp}/.../<sessionId>.jsonl` (skips `*.ledger.jsonl`) | `message.parts[].text` where `type` is `user`/`assistant` (skipping `thought: true` / `isMeta` / `isSidechain`); natively wired to `noise.py` filtering and byte-offset incremental parsing |
| `grok` | `stream` | **Experimental / community sample** | Archive JSON `{session_id, turns:[{timestamp, speaker, turn_id, text}]}`, turn list, or JSONL | Every turn; `speaker=本人` maps to `user`, others map to `assistant` |
| `gemini` | `stream` | **Experimental / community sample** | Gemini CLI `chats/session-*.json` `{sessionId, messages:[{id, timestamp, type, content}]}`, or generic JSON/JSONL | `type`/`role` == `user` maps to `user`; `gemini`/`model`/`assistant` map to `assistant` |

### 9.5 Apple Notes `snapshot_diff` Adapter (`apple_notes`)

`lever_secondbrain/capture/adapters/platforms/apple_notes.py` implements the standard `snapshot_diff` source-kind plugin for editable notes:

- **Strictly read-only dual input modes**: Live macOS mode (`--src apple-notes://local`) queries `Notes.app` exclusively via read-only JXA (`osascript -l JavaScript`), never modifying notes and never touching `NoteStore.sqlite`; also accepts `.json` fixture files or directories for deterministic offline testing.
- **Folder filtering**: Captures all non-restricted folders by default, layered with an `exclude_folders` denylist (supporting multi-level nested paths and subfolder prefix matching) and an optional `include_folders` allowlist.
- **Non-disableable privacy and protected-zone hard guardrails** (enforced in both JXA and Python): always skips password-locked notes (double-checking `passwordProtected` before and after read), system trash (`Recently Deleted` / `最近删除`), protected folders (`我的记录`, `受保护资料`, `密封底稿`, `旧阅读副本`, `导出`, `备份`), and any note whose path, title, body, or attachment name contains `ai-stop` (case-insensitive) or `禁止读取`.
- **JXA filter pushdown and timeout control**: `since_days` pushes the modification cutoff directly into the JXA batch metadata phase (skipping body reads on older notes); `osascript_timeout` bounds subprocess runtime (default `60` seconds; on macOS Automation permission denial `-1743`, emits clear remediation guidance without crashing the entire `tick`).
- **Per-source namespaced snapshot-diff cursor**: `.runtime/cursors/apple_notes_snapshots.json` (schema v2, atomically merged under the cross-platform exclusive file lock, bucketed by `<source>::<canonical_src>`) tracks note content hashes and filter signatures; deterministic entry IDs (`apple-notes-<note_id_hash[:12]>-<content_hash[:12]>`) ensure idempotent reruns, and steady-state polls with zero changes never trigger false silent-stall alerts.
- **Optional in-place mirror mode (`sink = "live_notes"`)**: While keeping `parse_snapshot_diff()` (`sink="local"`) 100% backward-compatible, `AppleNotesAdapter.fetch_live_notes()` reuses the exact same non-disableable privacy guardrails and works with `sink = "live_notes"` (plus optional `freeze_folders` and `freeze_stream = "writing"`) in `.runtime/capture_sources.toml` to mirror directly into `02-spaces/state/live-notes/` (`02-上层空间/事实与状态/活备忘录/`), preventing living checklists and drafts from polluting immutable `01-memory/`.

### 9.6 Shared System-Injection Noise Filtering and Duplicate Probe-Key Disambiguation (v2.9)

- **Shared deterministic noise classifier (`lever_secondbrain/capture/noise.py`)**: Exposes `is_injected_user_noise(text)` and `noise_reason(text)` as the single source of truth, reused by capture adapters, the unified stream pipeline (`lever_secondbrain/capture/cli.py`), and downstream read chains (`fts.py`, `views/builder.py`, `knowledge/extract.py`, `safeguards/audit.py`).
- **Protocol-level and pipeline-level filtering**:
  - `dsh`: filters `user/message` events whose `data.source.kind` is not `"user"` first at the protocol level (system/scheduled/subagent/tool injections), then runs `is_injected_user_noise()` on remaining `user` text.
  - `codex` and `agy`: filter host-framework-injected `user` envelopes before emitting `CaptureEntry`; `lever_secondbrain/capture/cli.py` also runs a unified pipeline fallback filter on all `user` entries from `source_kind == "stream"` dialogue adapters so every other dialogue adapter benefits automatically.
  - Filtered counts are recorded under `filtered_noise` in run reports and `.runtime/state/capture_sources_status.json`, resetting consecutive zero-parse streaks so noise-only polls do not trigger false silent-stall alerts.
- **Zero false-positive guarantee**: `lever_secondbrain/capture/noise.py` classifies a message as noise only when the entire message consists strictly of known machine-injected XML envelopes (such as `<system-reminder>`, `<skill_content>`, `<environment_context>`, `<INSTRUCTIONS>`, `<permissions instructions>`, `<turn_aborted>`, `<SYSTEM_MESSAGE>`, `<user_instructions>`) or starts flush at line 0 with known host/scheduler/subagent injection headers (such as `The following is a <SYSTEM_MESSAGE>`, `[SCHEDULE REMINDER BATCH]`, `# AGENTS.md instructions`, bare `Comments on artifact URI:` envelopes with no human commentary, etc.). Genuine human utterances that merely mention or discuss `<system-reminder>` or `AGENTS.md` are never suppressed.
- **Duplicate probe-key disambiguation**: When `.runtime/capture_sources.toml` defines multiple `[[source]]` blocks sharing the same `(adapter, source)` pair (for example, one adapter pointing at two separate directories), `lever_secondbrain/capture/cli.py` preserves the backward-compatible probe key (`<adapter>:<source>`) for the first/unique block and deterministically disambiguates subsequent blocks as `<base>:<src_dirname>` (or `<base>#2`, `<base>#3`, etc.), preventing health probes and `interval_seconds` cooldown state from clobbering each other.

### 9.7 Historical Markdown Archive Batch Importer (`markdown_archive`, `batch_import`)

`lever_secondbrain/capture/adapters/platforms/markdown_archive.py` implements the standard `batch_import` source-kind plugin for historical Markdown archives exported from external note apps:

- **Archive root and scan-directory detection**: Automatically recognizes both plain Markdown directories and export bundles containing a `notes/` subdirectory (loading archive-root `.secondbrainignore`, `metadata/sensitive-skip-manifest.json`, and `audio/`), and performs `resolve()` containment checks on every scanned path to block symlink escapes (`symlink_escape`).
- **Non-disableable multi-layer privacy and security hard gates**:
  1. Symlink escapes (`symlink_escape`) and protected paths (`is_protected_path` → `protected_path`);
  2. Archive-root `.secondbrainignore` (exact paths, directory prefixes, globs) and `metadata/sensitive-skip-manifest.json` (supporting `entries`/`sensitive_notes`/`files`/`derivative_copies` paths and `youdao_file_id`; normalized to NFC and POSIX relative paths, matching both relative to archive root and relative to `notes/`): any path hit skips immediately **without ever opening the file**; a corrupted manifest fails closed and aborts the import;
  3. Frontmatter sensitivity flags (`sensitive: true`, `secondbrain_skip: true`, `ingest_policy: skip_never_send_to_llm`), structured stop markers (`has_stop_marker()`), and body PII/credential scanning powered by shared `lever_secondbrain.runtime.privacy.PII_PATTERNS` (`secret` is non-disableable; skip reports record only category labels such as `pii:phone`, never leaking sensitive values or text excerpts).
- **True creation-date correction and no-fake-date gate**: Parses `YYYY年M月D日`, `YYYY-MM-DD`, `YYYY.MM.DD`, `YYYY/MM/DD`, `YY.MM.DD`, and `YYYYMMDD` in titles/filenames plus frontmatter `date_inferred` / `created_at` / `modified_at`. By default (`prefer_title_date=true`), when `title_date` (or `date_inferred`) is strictly earlier than `created_at`, it restores the true creation date while preserving the original `created_at` in `origin`; future-planning notes (`title_date > created_at`) keep `created_at`; files with no reliable date are skipped by default (`undated`) rather than fabricating today's date.
- **TOML routing rules, deduplication, audio pointers, and idempotency**: Uses `--rules PATH` (template: `templates/runtime/markdown_archive_rules.example.toml`) to split original works (`writing`/`note`, `role="note"`) from clippings (`reference`, `role="import"`); performs deterministic whitespace-normalized SHA-256 body deduplication by default (preferring entries with companion audio, earlier dates, or shorter paths); when `--media-mount NAME` is passed, injects a `parse_media_uri()`-validated `> Audio: \`media://<mount>/<filename>\`` logical pointer at the top of the body; stable `entry_id` values guarantee strictly idempotent reruns without reading or writing `capture_cursor.json`; `--report-json PATH` atomically writes the full preview/import report with `0o600` permissions; `capture tick` explicitly rejects scheduling `batch_import` adapters.

Format boundaries:
- `gemini` and `grok` are community/experimental adapters implemented against public or historical archive formats.
- DSH `.zstd` logs fall back in order across Python 3.14+ stdlib `compression.zstd` → optional `zstandard` module → system `zstd` binary (including common macOS Homebrew, Linux `/usr/local/bin`, and Windows Scoop / Chocolatey / Program Files / WinGet paths); when none are available, it emits clear per-OS install instructions and skips the file cleanly without crashing or requiring third-party dependencies.
- Adapters faithfully preserve genuine human verbatim text, filtering only host-framework-injected system envelopes via `lever_secondbrain/capture/noise.py` rather than replicating v1's heuristic content filtering.
- Timezones: timezone-aware timestamps convert to local machine time; millisecond epoch timestamps are interpreted in local time.

## 10. Incremental Cursors and Near-Real-Time 2-Minute launchd Capture (v2.5)

### 10.1 Per-File Incremental Cursors and Advancement Semantics

- `lever_secondbrain/capture/cursor.py` stores lightweight cursors in `.runtime/capture_cursor.json` (gitignored):
  `{"version": 1, "files": {"<adapter>|<resolved_abs_path>": {"mtime_ns": int, "size": int, "last_run_at": ISO_timestamp}}}`.
- `run` and `tick` enumerate candidate files with `iter_files(src, adapter.suffixes)`; for each file, the signature `(mtime_ns, size)` is read **before** parsing. If it matches the stored cursor, the file is skipped and counted under `files_skipped`. Otherwise `adapter.parse_path` runs on that single file, preserving existing `local` / `outbox` / `remote` and `dry_run` write semantics. `files_scanned` reports the number of files actually parsed.
- **Advance cursors on success only**: A file's cursor is updated (using the pre-parse signature) only when both parsing and writing succeed with zero errors (and not in `--dry-run`). Files with bad JSON lines or write failures never advance their cursor and are retried on the next run; entry IDs are idempotent so previously written entries simply count as `duplicates`. `--dry-run` never persists cursors; `--no-cursor` / `--full` runs a full-path parse with `files_skipped=0` and `cursor=false` without modifying cursors.
- Cursor persistence is atomic: sibling temp file + `os.replace`. A missing cursor file starts empty; malformed JSON or invalid structure prints a warning to `stderr` and recovers cleanly with an empty cursor, never crashing, and the next successful run rewrites a valid file.
- **Lossless `last_user_sha256` cursor compaction, logical suppression & macOS `UF_APPEND`**: Cursor metadata stores compact `last_user_sha256` digests instead of raw prompt text (legacy `last_user_content` blobs are losslessly compacted by `lever_secondbrain.runtime.gc run`), preventing `.runtime/capture_cursor.json` bloat without losing deduplication accuracy. Entries withdrawn via two-way-door logical suppression live in `.runtime/capture_suppressed_ids.txt` (`lever_secondbrain.runtime.planes suppress|unsuppress`) and are filtered across all readers/indexes without mutating `01-memory/`. On macOS, `writer.py`'s append-only writes are compatible with optional OS-level `UF_APPEND` sealing (`lever_secondbrain.runtime.seal`, see [`HARDENING.md`](HARDENING.md)) while grace-window files remain appendable.
- Reports retain all legacy fields and add `files_skipped` and `cursor`; text output prints `files_skipped` as well.

### 10.2 `tick` Subcommand and `capture_sources.toml`

`python3 -m lever_secondbrain.capture.cli tick [--config PATH] [--with-index] [--json] [--no-cursor]` captures all configured local sources in a single invocation (default config: `.runtime/capture_sources.toml`). When `--with-index` is passed, any successful tick where `written > 0` or the FTS5 index does not yet exist automatically calls `lever_secondbrain.state.fts.index_memory()` for single-step cross-platform incremental indexing and attaches the summary under `report["fts_index"]`. `python3 -m lever_secondbrain.capture.watch_once` is a thin alias for `tick`. `lever_secondbrain.capture.cli discover` covers `agy`/`codex`/`claude_code`/`dsh`/`workbuddy`/`qwen`/`gemini` and automatically disambiguates generated `source` keys when one adapter matches multiple directories so probes never overwrite each other.

```toml
machine_id = "home-hub"          # Optional

[[source]]
adapter = "codex"
src = "~/.codex/sessions"        # Supports ~ expansion; relative paths resolve from repo root
sink = "local"                   # Optional: local (default) / outbox / remote
source = "codex"                 # Optional source label
# stream = "dialogue"            # Optional: override target stream (built-in core stream or streams.toml DIY stream)
# default_role = "record"        # Optional: default role when adapter emits no explicit role
# interval_seconds = 3600        # Optional: per-source cooldown interval (0 runs on every tick)
# stale_after_hours = 72         # Optional: per-source silent-stall alert threshold
```

- Repeat `[[source]]` blocks for multiple sources; template in `templates/runtime/capture_sources.example.toml`. A missing config file prints a clear error and exits with status 2; a missing source directory logs a warning and continues processing remaining sources without crashing.
- Per-source `interval_seconds` lets lower-frequency sources (such as snapshot or summary adapters) share the same 2-minute `tick` daemon without scanning on every cycle: healthy sources still within `interval_seconds` of their last success return `status = "skipped_interval"` while preserving probe continuity; errored or missing sources are never skipped, and `--no-cursor` bypasses the interval check.
- Each per-source report and `.runtime/state/capture_sources_status.json` records `source_kind`, `interval_seconds`, and configured `stream` / `default_role`.
- Concurrency control uses an exclusive non-blocking cross-platform file lock on `.runtime/capture_tick.lock` (`lever_secondbrain/runtime/filelock.py`: POSIX `fcntl.flock` / Windows `LockFileEx`). If another tick already holds the lock, the current invocation performs no work, reports `"locked": true` / `"status": "skipped_locked"`, and exits 0.
- The aggregate report includes per-source `sources`, rollup counts (`files_scanned`, `files_skipped`, `written`, `duplicates`, `errors_count`, also nested under `totals`), `elapsed_ms`, `started_at`, `warnings`, `errors`, and `ok`; any error results in exit code 1.

### 10.3 Near-Real-Time Scheduling (2 Minutes)

- **Recommended one-command installer (`lever_secondbrain.runtime.init`)**: `python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run` -> `--apply` configures the 2-minute `capture tick --with-index` background scheduler across macOS (`launchd`), Linux (lossless `# BEGIN/END secondbrain-capture` crontab block), and Windows (windowless `pythonw.exe` Scheduled Task), removable anytime via `--uninstall-scheduler --apply`.
- `scripts/capture_tick.sh`: switches to the repository root; sources the optional gitignored `.runtime/capture_tick.env` (template: `templates/runtime/capture_tick.example.env`); aborts if `SB_REQUIRE_MOUNT` is set and that directory does not exist; prepends `SB_EXTRA_PATH` (if set) and `/opt/homebrew/bin` to `PATH` (for optional `zstd`); rotates `$SB_LOG_DIR/capture_tick.log` via `lever_secondbrain.runtime.gc rotate-logs` (`SB_LOG_MAX_BYTES` / `SB_LOG_ROTATIONS`); runs `lever_secondbrain.capture.cli tick --json`; refreshes the FTS5 index incrementally whenever `written > 0` (including on partial-error ticks where another source failed, unless `SB_SKIP_FTS_INDEX=1`) or `.runtime/state/fts5.sqlite` is absent; appends one timestamped line to `$SB_LOG_DIR/capture_tick.log` (default `.runtime/logs/`); and suppresses stdout echoing when `SB_CAPTURE_QUIET=1` is set (useful for silent scheduler runs). Machine-specific paths therefore never appear in version-controlled files.
- Example launchd jobs under `templates/launchd/`: `StartInterval` set to `120` (2 minutes) and `RunAtLoad` set to `true`. Copy and customize into `~/Library/LaunchAgents/`, then load with `launchctl`; because cursors advance only on success, repeated or overlapping invocations are safe and idempotent.

## 11. Bilateral Capture, Hard Role Isolation, and Noise Trimming

Finalized core design:

- **Default bilateral retention across all platforms**: `01-memory/` retains both `user` and `assistant` turns for all dialogue platforms so short replies like "agreed" or "go with option 2" never lose context. Native DSH and Codex adapters already retain both sides; `sb_day1` (legacy Grok memory archives) opens up `assistant` reply summaries in the implementation batch with distinct entry IDs, eliminating same-`rev` collision skips.
- **Keep time-first fixed heading format**: Continues using `## [HH:MM] <role> · id:<entry_id>` (timestamp first, role immediately following), maintaining zero-breakage compatibility with all historical memory archives and enabling low-cost positional regex role filtering.
- **Distinguish AI replies from process logs**: Normal conversational replies carry `assistant`, while tool/progress/confirmation process records uniformly carry `record`, letting upper-layer views and queries skip process noise directly. In Codex rollouts, assistant messages with `payload.phase == "commentary"` map to `record` in subsequent captures, while `phase == "final_answer"` or missing phase stay `assistant`. Already-persisted history is never rewritten (entry IDs include the role, so only newly captured commentary entries receive the new ID).
- **Trim noise, not roles**: Capture trims oversized tool outputs, terminal floods, and massive code pastes rather than wholesale dropping the `assistant` role.
- **Query role filtering and skill routing**: `lever_secondbrain.query.cli` and `lever_secondbrain.recall.cli trace` fully support `--role` filtering (`user`, `assistant`, `record`, `note`, `import`, `all`, or comma-separated combinations), guided by `skills/secondbrain/` and `skills/secondbrain-memory/` for primitive routing (see [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md)).

## 12. Skill-Based Instant Capture and `capture-scan` Fallback

- **Agent skills and MCP**: When the user casually asks to note something ("记一下", "留个念头", "先记下来", or in English "jot this down", "save this thought", "note this down"), the agent calls `sb_capture(kind="thought", ...)` or runs `python3 -m lever_secondbrain.knowledge.cli capture "<thought>"` from the repository root. This writes the thought into `02-spaces/cognition/hypothesis-pool.md` (localized: `02-上层空间/个人认知/待验假设池.md`) while simultaneously writing a quick note into `01-memory/notes/` (`01-记忆层/随手记/`) via the unified write socket; passing `--coordinate <coord>` instead links an existing Layer 01 entry without rewriting `01-memory/`.
- **Deterministic fallback**: `python3 -m lever_secondbrain.knowledge.cli capture-scan [--date YYYY-MM-DD | --days N] [--end YYYY-MM-DD] [--dry-run]` scans only `user` entries (skipping `assistant`, `record`, and `note`) for those same trigger phrases. English phrases are case-insensitive; Chinese "记一下" is excluded inside compound words such as "登记一下", "标记一下", "惦记一下", "忘记一下", "牢记一下", and "铭记一下". Trigger words appearing inside quotes (Chinese/English quotes or backticks), or inside overly long entries (exceeding 1500 characters) containing pasted docs/config markers like `AGENTS.md`, `SKILL`, or `lever_secondbrain.`, are skipped as meta-discussion.
- **Capture semantics**: Each matched entry is linked into the hypothesis pool via `store.capture_thought(coordinate=...)` using its original coordinate without rewriting Layer 01. Scanning is idempotent: coordinates already present in any hypothesis-pool entry, topic-page source, or extraction feedback file (e.g., removed or promoted) are skipped, so reruns never duplicate entries; sensitive thoughts are skipped and counted. `--dry-run` reports matches without writing. Reports include `scanned_dates`, `user_entries_scanned`, `matched`, `captured` (coordinate/id), `skipped_existing`, `skipped_meta`, `skipped_sensitive`, and `dry_run`.

## 13. Fidelity Verification and Engineering Hardening Guarantees (2026-12-26)

- **Byte-for-byte fidelity golden test**: `lever_secondbrain/tests/test_fidelity_golden.py` writes multi-role `user` + `assistant` Chinese Markdown dialogues (containing backticks, lists, headings, and paragraphs) into `01-memory` inside a temporary vault via the dialogue adapter and capture writer, reads them back through the query/state chain, and verifies exact byte-for-byte equality of the full verbatim text (including complete `assistant` bodies) without ever touching a real vault.
- **Unified agent query entrypoint**: Primary agent lookup routes through `sb_recall` / `python3 -m lever_secondbrain.recall.cli recall` (spanning `00-principles/`, `02-spaces/`, and `01-memory/` in one partitioned call), with `lever_secondbrain.state.cli query` and `lever_secondbrain.query.cli` retained for low-level `01-memory/` FTS5 search and exact date, session, role, and coordinate traceback.
- **Resumable downstream jobs**: Extraction batches, safeguard-audit chunks, and Hindsight sync checkpoints are stored uniformly under `.runtime/state/`. Default concurrency is `1` with a hard cap of `2` (values above `2` are rejected outright because upstream model pools and local Hindsight are shared bottlenecks); `429`/`5xx` retries honor `Retry-After`; when retries are exhausted, jobs exit non-zero and leave the cursor at the last succeeded position. Explicit extraction/audit windows spanning 7 days or fewer and ending no earlier than yesterday are treated as the recent week, allowing Monday main jobs (`--end <yesterday> --days 7`) to pass directly; windows ending before yesterday or spanning longer than 7 days require `--full-backfill`. Default windows are unchanged. The Hindsight cursor persists `chunk_chars`: when omitted it reuses or reliably infers the prior value, otherwise rejecting real sends with `chunk_chars_mismatch` (`dry-run` only reports), and marking explicit changes as `chunk_chars_changed`.
- **Operations tooling**: For job states (`idle|running|ok|degraded|failed`), dead-letter `failed_items`, local alert fields triggered only on `failed` or two consecutive `degraded` runs, and cross-platform `filelock.py`-based idempotent scheduling, see [`DEPLOYMENT.md`](DEPLOYMENT.md).
