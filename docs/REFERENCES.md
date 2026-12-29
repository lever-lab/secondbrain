English | [简体中文](zh-CN/REFERENCES.md)

# Architectural References and Provenance

> Records the external architectures, methodologies, and open-source tools that `secondbrain-core` explicitly drew from — specifying for each **what was adopted**, **what was deliberately left out**, and **which layer it maps to** (see the [Documentation Hub](README.md) for top-level navigation). Update this document whenever a new architectural reference is adopted.

## Recording Criteria

Only external sources that genuinely inspired and shaped a design decision belong in this document.

Post-hoc similarity is not prior borrowing. If a design was derived independently and only later noticed to resemble another project, it must not be retroactively written as a borrowed design.

Add a new source only when we deliberately adopt a new practice from it, explicitly stating what was adopted, what was deliberately omitted, and which layer it lands in.

---

## 1. Core Architectural Inspirations

### 1.1 Andrej Karpathy — LLM Wiki Pattern
- **What we adopted**:
  - **Immutable raw source layer (`raw/`)**: Preserve all original dialogues and records verbatim as the single source of truth.
  - **Index-first navigation with coordinate drill-down (`index.md` + `log.md`)**: Both humans and AI read ultra-light plain-text indexes to locate relevant threads before drilling straight into originals by coordinate, replacing black-box RAG vector-chunk retrieval on every turn.
  - **Query-to-Wiki writeback**: Distill high-value judgments, frameworks, and insights emerging from deep conversations back into the knowledge layer for compounding returns.
  - **Periodic linting (`Lint`)**: Low-frequency audits for contradictory conclusions, stalled items, and orphaned entries instead of high-frequency flashcard approval fatigue.
- **What we deliberately left out**:
  - Overwriting older pages in place in ways that erase historical decision lineage (addressed by the bi-temporal mechanism below).
- **Where it lands in this project**:
  - `01-memory/` (raw foundation), `02-spaces/state/` (daily digests + event index), `02-spaces/cognition/` (discussion writeback distillation), and `02-spaces/safeguards/` (periodic audits and safeguard checklist).

### 1.2 Zep / Graphiti — Bi-Temporal Memory
- **What we adopted**:
  - **Bi-temporal tracking**: Every fact records both its real-world validity window (effective/superseded time) and system ingestion time; when a decision changes, the old record is never silently deleted or rewritten — instead, it is marked as superseded by the new decision as of a specific date.
  - This guarantees zero stale-conclusion pollution when asking "what do we do now?", while preserving exact historical traceability for any past date.
- **What we deliberately left out**:
  - Heavy graph-database dependencies such as Neo4j, avoiding locking personal intellectual assets inside opaque, operationally heavy databases.
- **Where it lands in this project**:
  - `02-spaces/state/event-index.md` (clearly expressing state transitions and supersession dates in plain Markdown).

### 1.3 Letta (formerly MemGPT) — Hot/Cold Tiering and Sleep-Time Consolidation
- **What we adopted**:
  - **Hot/cold memory tiering**: Maintain a razor-thin, single-screen hot memory card at the top so any agent aligns globally in one second; keep massive raw archives as cold memory fetched on demand by coordinate.
  - **Sleep-time consolidation (Sleep-time / Dreaming)**: Completely decouple zero-friction daytime capture from asynchronous background compression, cross-day linking, and view refreshes so thinking is never interrupted.
- **What we deliberately left out**:
  - Mandatory always-on heavyweight memory backend database services.
- **Where it lands in this project**:
  - `02-spaces/state/hot-memory.md` (hot tier), `01-memory/` (cold archive), and `engine/views/` (rebuildable background view generation modules).

### 1.4 PARA and Zettelkasten (Classic PKM Foundations)
- **What we adopted**:
  - PARA's stable long-term Areas for fixed top-level classification, plus explicit project lifecycle states (active / paused / completed / dropped) supporting folding and filtering.
- **What we deliberately left out**:
  - High-friction manual folder shuffling and heavy manual atomic-note curation, preventing maintenance overhead from outweighing thinking gains.
- **Where it lands in this project**:
  - The stable two-data-layer + cross-layer control-plane text skeleton (`templates/vault/`) and domain grouping inside `02-spaces/state/`.

---

## 2. Pluggable Open-Source Ecosystem Boundaries (Never Reinvent the Wheel)

`secondbrain-core` maintains only the thinnest "format contract + glue sockets" and delegates heavy capabilities directly to mature open-source tools:

| Capability Area | Recommended Open-Source Tools | Integration Boundary |
| --- | --- | --- |
| Reading, editing, and bidirectional links | Obsidian, Logseq, Foam | Open `vault/` directly; never build a custom editor |
| PDF / Office / Web to Markdown | MarkItDown (Microsoft), Docling (IBM) | Convert into text summary anchors stored in `01-memory/` |
| Offline speech transcription & image OCR | faster-whisper, PaddleOCR, Tesseract | Generate searchable text anchors linked to external attachments |
| Device screen-time capture | ActivityWatch | Thin adapter aggregating daily summaries into the `device` memory stream |
| Large photo libraries & long videos | Immich, Jellyfin | Keep large media on NAS/media services; store only external links and text summaries in the vault |
| High-speed full-text search | ripgrep, SQLite FTS5 | Plain-text high-speed search acceleration layer as corpus grows |
| Multi-machine sync & encrypted backup | Syncthing, rsync + age, Restic | One-way read-only mirrors, edge delivery, and three-point encrypted backups |
