English | [简体中文](zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md)

# Architecture Blueprint: Two Data Layers + Cross-Layer Control Plane

> **Status: Converged, Calibrated & Implemented (updated 2026-12-28). Active Architecture Source of Truth.**
>
> This document defines the calibrated architecture: **two data layers** (`01-memory/` as the single immutable raw base, `02-spaces/` as the recomputable extension layer split into **3 core + governed assets catalog + N extensions**) governed by a **cross-layer control plane** (`00-principles/` meta-constitution) and accessed through a **unified read/MCP plane** (`lever_secondbrain/recall/` + `lever_secondbrain/mcp/`). Historical serial-stage drafts ([`archive/VIEWS_DESIGN.md`](archive/VIEWS_DESIGN.md), [`archive/KNOWLEDGE_DESIGN.md`](archive/KNOWLEDGE_DESIGN.md), [`archive/SAFEGUARDS_DESIGN.md`](archive/SAFEGUARDS_DESIGN.md)) remain read-only mechanism references only; see [`ROADMAP.md`](ROADMAP.md) for active operations and milestone evidence.

## 1. Why Pivot: First-Principles Diagnosis

Earlier serial numbering (`01-memory/` → `02-events-views/` → `03-cognition-knowledge/` → `04-safeguards-review/`) exposed four structural defects:

1. **Waterfall coupling.** Sequential numbering implied serial dependency. Later layers were tempted to read the previous layer's output instead of raw records, propagating upstream errors and obscuring provenance.
2. **Secondary-summary distortion.** Cognition extraction previously read daily digests as a compact stand-in for the day. Distilling personal thinking from someone else's summary drops nuance, premises, and authentic wording.
3. **Brittle full-table rewrites by a model.** Regenerating whole tables in one pass risked silent drops, reordering, or regression of verified rows.
4. **Blurry conceptual boundaries and arbitrary quotas.** Mixing opinions, objective knowledge, live preferences, operational lessons, and personal cognition in the same drawer—or enforcing fixed item counts—confounded both model quality and long-term maintenance.

The converged design removes serial coupling, separates concepts by causal nature, anchors every upper module directly to primary evidence, and enforces deterministic boundaries in code.

## 2. Calibrated Dual-Axis Geometry

Directory prefixes `00 / 01 / 02` remain stable, while their architectural semantics are strictly calibrated along two orthogonal axes:

- **Execution axis (top-down, read-only):** `00-principles/` constrains both `01-memory/` and `02-spaces/` as an immutable runtime guardrail; `02-spaces/` reads directly from `01-memory/`.
- **Evolution axis (bottom-up, slow channel):** lessons from `02-spaces/safeguards/`, falsified assumptions in `02-spaces/cognition/`, and stabilized preferences from `02-spaces/state/` flow upward **only as evidence-backed proposals** for explicit human review.

```mermaid
flowchart TD
    P["00-principles (Cross-layer Control Plane / Meta-Constitution)\nRead-only runtime guardrails; human-only slow-channel revision"]
    S["Data Layer 2 · 02-spaces (Recomputable Extension Layer: 3 Core + N Extensions)\nCore: state | cognition | safeguards\nExtensions: knowledge | leverage | personal DIY"]
    M["Data Layer 1 · 01-memory (Single Immutable Raw Asset Base)\n4 Core Streams: dialogue | notes | writings | references + on-demand DIY streams"]
    EXT["External Physically Isolated Zone (Never Inside SecondBrain)\nCredentials & secrets | sensitive third-party/client records | raw bank/financial originals"]

    P -. "Read-only constraints (red lines / door types / admission)" .-> S
    P -. "Read-only constraints (privacy & storage boundaries)" .-> M
    M -->|"Direct raw reads (zero secondary-summary distortion)"| S
    S -. "Proposals only via safeguards queue; human slow-channel sign-off" .-> P
    EXT x--x|"Permanent physical isolation"| M
```

```text
00-principles/        (00-原则层/)     cross-layer control plane / meta-constitution
01-memory/            (01-记忆层/)     Layer 1: single immutable raw base (4 core + DIY)
02-spaces/            (02-上层空间/)   Layer 2: 3 core + N extension peer modules
├── state/            事实与状态       [Core 1] derived views, multi-scale timeline & live truth
├── cognition/        个人认知         [Core 2] formal cognition pages + hypothesis pool
├── safeguards/       防呆与复盘       [Core 3] ledger, checklist, semantic audit, queue
├── assets/           资产与资料       [Governed Catalog] external asset:// pointers & lifecycle
├── knowledge/        领域知识         [Extension] actively digested objective knowledge
└── leverage/         杠杆与产出       [Extension] opportunity radar, assets, monetization lab
evolution-log.md      (演进日志.md)    append-only structural & retirement log
```

English directory names are the open-source framework default (`lever_secondbrain/paths.toml`); a localized private vault maps localized names through gitignored `.runtime/paths.local.toml` (see `templates/paths.zh-CN.toml`).

## 3. Epistemology & Conceptual Boundaries: The 8-Tier Spectrum

Upper spaces bloat when items with different causal properties share the same drawer. Every artifact belongs to one canonical tier:

| # | Concept | Physical / Causal Nature | Verification Standard (Authority) | Change Dynamics | Single Canonical Home |
| --- | --- | --- | --- | --- | --- |
| **1** | **Raw Input / Expression** | Unverified raw material: verbatim dialogue, fleeting thoughts, clippings, AI replies | Only guarantees "said or seen at time T from source S", not objective truth | Append-only, never rewritten | `01-memory/` (strictly tagged with `role` on write) |
| **2** | **Fact** | Objective event that occurred or state that holds right now, independent of preference | Logs, real command output, physical-world evidence (true/false) | **Historical facts** never change; **current state** updates in place | Historical facts → `01-memory/`; live state → `02-spaces/state/` (or pointer to single external source of truth) |
| **3** | **Opinion** | Subjective intuition, preference, or preliminary claim **lacking explicit premises, boundaries, or empirical checks** | Personal impression or partial reasoning; **not yet reliable for decisions** | Shifts easily with mood, angle, or new information | **Never directly into formal cognition.** Transient remarks stay in `01-memory/`; testable drafts → `02-spaces/cognition/hypothesis-pool.md` |
| **4** | **Knowledge** | Objective laws, guidelines, and verified methods established by a discipline or empirical reality | Authoritative primary texts, reproducible experiments (**still true if you remove the individual**) | Evolves with authoritative guidelines and frontier findings | `02-spaces/knowledge/` (on-demand extension — only actively digested material with explicit citation) |
| **5** | **Cognition** | **Personal falsifiable decision model forged from opinion + knowledge + empirical testing + explicit boundaries** (4 required elements: core judgment, premises, boundary/counterexample, primary coordinates) | Real-world feedback + logical falsifiability (both personal and testable) | **Vertical & horizontal evolution**: `revise` refreshes head fields and appends to the revision trail | `02-spaces/cognition/formal/` (strictly one core judgment per page) |
| **6** | **Preference & Habit** | Stage-specific tool choices, workflow habits, and collaboration styles; **no objective right/wrong, only current fit** | Explicit statement by the user right now (high time sensitivity, two-way door) | Changes frequently as tools and workflows evolve | `02-spaces/state/live-preferences.md` (fast channel via `lever_secondbrain.state.cli pref set`) |
| **7** | **Lesson & Safeguard** | Real execution pitfalls, deviation evidence, and root-cause push-down (solving "how not to repeat this", not worldview) | Real incident evidence + whether it can be pushed down to scripts/architecture | **Gets lighter over time**: graduates off the active checklist once automated and verified | `02-spaces/safeguards/` (ledger + live checklist) |
| **8** | **Principle** | Cross-tool, cross-cycle non-negotiable red lines and highest arbitration order | Repeated long-term games + extreme-risk stress tests + explicit human sign-off | Very low frequency, slow channel, human-approved diffs only | `00-principles/` (cross-layer meta-constitution) |

> **Where do Decisions and Plans live?**
> A decision is a time-stamped commitment synthesized from facts, cognition, and principles: the deliberation and sign-off remain as historical facts in `01-memory/`; active roadmaps and project states live in each repository's `docs/ROADMAP.md` or `02-spaces/state/`, never inside personal cognition or constitutional principles.

### Four Highest-Frequency Mixing Traps

1. **Opinion vs. Cognition:** If it states explicit premises, counterexamples/boundaries, and real-world evidence, it is **cognition**; a gut reaction or untested claim is only an **opinion / hypothesis**.
2. **Knowledge vs. Cognition:** Objective laws, technical mechanisms, or professional guidelines that remain valid regardless of who reads them are **knowledge**; a judgment framework shaped by personal context, trade-offs, and empirical outcomes is **cognition**.
3. **Preference vs. Principle:** Habits likely to change with the next tool or model (primary client, model routing, formatting style) are **preferences** (fast channel); invariants that hold across every tool and cycle (privacy isolation, one-way-door verification, delete redundancy before automating) are **principles** (slow channel).
4. **Historical Fact vs. Current State:** "What happened on date D / why we chose X" is a **historical fact** (append-only in `01-memory/`); "what is the active configuration right now" is **current state** (single source of truth updated in place in `02-spaces/state/` or linked external inventory).

## 4. Layer 1: `01-memory/` (Single Immutable Raw Base)

### 4.1 Single Directory Source of Truth (4 Core Streams + On-Demand DIY)

Former conflicting `[streams]` and `[substores]` tables in `lever_secondbrain/paths.toml` are consolidated into **four built-in core text & index streams** plus **on-demand DIY objective streams** declared in local `vault/01-memory/streams.toml`:

| Tier | Core Stream (EN / ZH) | What It Holds (Tool-Agnostic) | Format & Default `role` | Enters Cognition Extraction? |
| --- | --- | --- | --- | --- |
| **Core 1** | `dialogue/` (`对话/`) | All AI dialogues across clients and CLIs | Per-day per-source with `session` thread (`user` + `assistant`, process logs `record`) | `user` primary; adjacent `assistant` short context only |
| **Core 2** | `notes/` (`随手记/`) | Fleeting thoughts, quick memos, instant ideas | Per-day short entries / note snapshots (`role=note`) | Yes (primary track) |
| **Core 3** | `writings/` (`文章与日记/`) | Authored long-form essays, structured journals, original long notes | Complete original text with true creation date (`role=note`) | Yes (primary track) |
| **Core 4** | `references/` (`资料与索引/`) | Curated third-party clippings, reading excerpts, and `media://` / structured-ledger text anchors | Non-authored (`role=import`) or external resource pointers | **No** (unless you write your own `user`/`note` commentary) |
| **DIY** | Declared in `streams.toml` (e.g., `health/`, `device/`, `schedule/`, `finance/`) | Daily health summaries, major device/network events, schedule skeletons, redacted monthly finance snapshots | **Aggregated in the adapter**, never per-second sensor streams (`default_role="record"`) | **No** (available for search, state calibration, and trend analysis) |

### 4.2 Unified Capture Pipeline & Three-Question Intake Rule

- **1 unified pipeline + 4 source-kind plugins** (`stream`, `snapshot_diff`, `batch_import`, `summary_pointer`): every source normalizes to `CaptureEntry`, writes through the single `writer.py` socket (lock, idempotent dedup, validator, incremental FTS5), and registers in `.runtime/capture_sources.toml` with independent `interval_seconds`, `stream`, and `default_role` controls. See [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md).
- **Three-question intake rule for any new data type:**
  1. **Security red line (one-way door):** Contains secrets, credentials, identifiable sensitive third-party/client records, or raw financial/bank originals? → **Permanently isolated outside SecondBrain.**
  2. **Physical nature:** Immutable past event/expression → `01-memory/`; mutable current state/config → `02-spaces/state/` (or pointer to a single external inventory, never duplicated); high-precision line-item ledgers → stay in structured ledgers/CSV and connect via read-only pointers or redacted `record` summaries.
  3. **Cross-cycle behavioral red line?** → Submit via slow channel into `00-principles/`.

### 4.3 Three-Plane `PlanePolicy` (`immutable` / `curated` / `ephemeral`) & Admission Table (`ADR-13`)

> **Open-Source Microkernel Principle (Mechanism vs. Policy):** Under `ADR-13`, the stable kernel enforces three explicit physical planes dynamically via `lever_secondbrain.runtime.planes` (`PlanePolicy`) — **`immutable`** (`00-principles/`, `01-memory/`, protected zones), **`curated`** (slow-evolving human-curated spaces under `02-spaces/` such as `formal/`, `hypothesis-pool.md`, `live-notes/`, `assets/`, `safeguards/`, `live-preferences.md`), and **`ephemeral`** (recomputable derived views, `fts5.sqlite` / `upper_fts.sqlite`, logs, and temp caches). **Which concrete apps or folders belong to which plane is strictly the user's DIY choice** (customizable via `[planes]` in `.runtime/paths.local.toml` or `.runtime/hardening.toml`), never hardcoded by the kernel. Controlled cross-plane transfers (`views.cli promote`, `planes suppress|unsuppress`, `seal extract-out|redact`), progressive opt-in `soft`/`hard` OS sealing (`lever_secondbrain.runtime.seal`), opt-in 1.5-layer curated Git (`views.cli init-curated-git`), and ephemeral-only lifecycle GC (`lever_secondbrain.runtime.gc`) are specified in [`HARDENING.md`](HARDENING.md).

Route any new artifact by **whether its content will be edited in place later**, not by file format:

| Artifact Class | Edited / Retired In Place? | Plane & Canonical Home | Enforcement & Audit |
| --- | --- | --- | --- |
| **One-shot historical expressions & facts** (AI dialogues, dated journals, finalized essays, historical clippings) | No (frozen once recorded) | **`immutable`** · `01-memory/` (plain Markdown) | `writer.py` append-only, never rewritten, `entry_id` idempotent; `lever_secondbrain/safeguards/integrity.py` prefix SHA-256 chain; optional `lever_secondbrain.runtime.seal` (`soft`/`hard` OS flags); two-way-door withdrawal via `planes suppress`/`unsuppress` |
| **Static historical binary evidence** (voice recordings, frozen scans/images) | No (evidence should stay intact) | **`immutable`** pointer · External media store + `media://` pointer inside `01-memory/` | `lever_secondbrain/media/` read-only resolution; `health` + `monthly.sh` (`media-audit`) detect broken links (excluded from `01-memory/` text hash chain) |
| **Mutable live notes & working checklists** (editable Apple Notes drafts, active checklists, scratchpads) | **Yes** (updated in place or soft-archived; optionally frozen once finished) | **`curated`** · `02-spaces/state/live-notes/` (`活备忘录/`) | `sink="live_notes"` 1-to-1 atomic in-place mirror; upstream deletions soft-archive to `_archived/` (never physically deleted); one-way idempotent freeze into `01-memory/` via `freeze_folders`, `state.cli live-notes freeze`, or `views.cli promote`; active zone indexed as `live_notes` in `upper_fts.sqlite` |
| **Evolving living docs & external inventories** (hardware/finance ledgers, project docs, SOPs, living knowledge repos) | **Yes** (updated, replaced, retired) | **`curated`** · External directory + `asset://` dynamic pointer in `02-spaces/assets/` | `lever_secondbrain/assets/` lifecycle (`working`→`evergreen`→`superseded`/`retired`) + `monthly.sh` (`assets-audit`); optional 1.5-layer curated Git (`views.cli init-curated-git`) |
| **Live personal state & falsifiable cognition** (preferences, formal cognition pages, current event state) | **Yes** (evolves with new evidence) | **`curated`** · `02-spaces/{state,cognition}` | `pref set` fast channel; `cognition revise/supersede` preserves revision trails; `views/builder.py` checks derived-marker headers before overwriting `curated` files |
| **Derived views, FTS5 indexes, logs & caches** (daily digests, timelines, `fts5.sqlite`, `upper_fts.sqlite`, logs) | **Yes** (disposable & rebuildable) | **`ephemeral`** · `02-spaces/state/{daily,timeline}` & `.runtime/` | Recomputable at any time; managed by safe-by-default `lever_secondbrain.runtime.gc` (`status`/`run`/`checklist`/`rotate-logs`), which never touches `immutable` or `curated` planes |

## 5. Layer 2: `02-spaces/` (3 Core + N Extensions & 7 Hard Rules)

### 5.1 Module Classification (Eliminating Empty-Shell Debt)

- **3 Core Engine Modules (open-source defaults, driven natively by `lever_secondbrain/`):**
  1. **`state/` (`事实与状态`)** — explicitly split into two internal tracks: **recomputable derived views** (FTS5 index, daily digest, event index, hot memory card) and **controlled live truth** (`live-preferences.md`, active subscriptions, pointers to external inventories).
  2. **`cognition/` (`个人认知`)** — holds strictly boundary-verified **formal cognition pages** (all 4 elements present), the **hypothesis pool** (testable immature drafts), and **exclusion feedback**, plus a read-only derived topic index (`topic-index.md`).
  3. **`safeguards/` (`防呆与复盘`)** — holds the deviation/closure ledger, live checklist, semantic audit summaries, and the append-only principle promotion queue.
- **N On-Demand Extensions (standard plugin slots under the exact same 7 rules, activated only when needed):**
  - `knowledge/` (`领域知识`): actively digested objective professional knowledge with explicit citations; **never auto-extracted from casual chat**.
  - `leverage/` (`杠杆与产出`): pain-point/opportunity radar, pointers to reusable capability assets (linking to Git/skill repos without duplicating prose), and empirical monetization lab.
  - Future personal spaces added only after passing Rule 7 below.

### 5.2 The 7 Hard Rules of `02-spaces/`

Every core or extension module under `02-spaces/` obeys the same seven non-negotiable rules:

1. **Hard conceptual-boundary isolation:** Strictly route artifacts by the 8-tier spectrum in Section 3. Opinions never jump straight to formal cognition; objective knowledge never mixes into personal cognition; live preferences never enter principles; operational pitfalls never enter cognition. Every module explicitly states what it admits and what it refuses.
2. **Direct evidence to `01` (no summary-of-summary distortion) + cross-module graph linking (prevent silos):**
   - **Anti-distortion floor (write/generation time):** Generating or updating any module reads `01-memory/` (or authoritative primary external sources) directly. **Never treat another peer module's summary as raw input**, and never copy body prose across modules.
   - **Anti-fragmentation linking (three connective layers):**
     - (i) **Lightweight node cross-links:** entries carry `topics` and validated `related` path pointers to peer pages without duplicating body text, enabling one-hop navigation in editors and agents;
     - (ii) **Cross-module review triggers:** a newly digested guideline in `knowledge/` or a repeated pitfall in `safeguards/` may trigger reviewing or revising a `cognition/` page (the revision itself still cites primary `01` or authoritative external coordinates);
     - (iii) **Joint recall & cross-module topic views (MOC):** data stays physically segregated by concept at rest, while agents recall across modules at decision time or read low-frequency topic indexes that assemble current state, knowledge, cognition, and pitfalls on one subject.
3. **Explicit `role` whitelist + code-enforced attribution:** Each module declares which `01-memory/` roles it consumes and enforces primary provenance in code. For example, `cognition/` excludes `import` and `record` by default and verifies deterministically that every written judgment or hypothesis cites at least one `user` or `note` primary coordinate.
4. **Explicit two-track split: recomputable derived views vs. controlled live truth:** Derived views may be deleted and rebuilt from scratch at any time; live truth (live preferences, formal cognition evolution, safeguards ledger, state inventories) uses atomic writes, preserves history, and is covered by encrypted cold backup.
5. **Strict `0..N` quality gate, zero artificial quotas; contemporary LLM adaptations never touch `01`:** Context chunking, compact MAP catalogs, REDUCE index + Top-K full-text recall, and bounded `assistant_context` snippets live strictly inside the `02` read-time projection layer so they can be replaced cleanly as models improve without altering a single byte of `01-memory/`.
6. **One-way read-only floor:** No module or script under `02-spaces/` may edit `01-memory/` history or write directly to `00-principles/`. Constitutional evolution submits evidence only to the `safeguards/` promotion queue for slow-channel human approval.
7. **Three anti-bloat gates for adding a new peer module:** A new top-level space under `02-spaces/` is permitted only when all three hold: (i) **causal orthogonality** (fitting it into existing modules would pollute their admission criteria), (ii) **genuine high-frequency consumption** (not an unused wish-list folder), and (iii) **zero duplication of an external source of truth** (never mirror Git repos, external inventories, or accounting ledgers).

## 6. Module Contracts (Core 3 + On-Demand Extensions)

### 6.1 State and Facts (`state/` · Core 1)

- **Answers:** what happened, what is the verified current state, and what live preferences currently apply.
- **No fixed row quotas and no whole-table LLM rewrites:** output is `0..N`, updates are incremental, and live preferences are keyed upserts (`lever_secondbrain.state.cli pref`) with atomic replace, history log, and `.runtime/state/live-brief.md` projection.
- **Multi-Scale Personal Timeline (`state/timeline/` · `事实与状态/时间轴/`):**
  - Derived chronological event streams written idempotently per Gregorian year (`<YYYY>.md`, grouped by `YYYY-MM` and ISO week `YYYY-Www`) alongside a deterministically folded `milestones.md` (`大事记.md`) containing `[major]` events (refreshed by `lever_secondbrain.views.cli rollup-milestones` in `scripts/jobs/monthly.sh`).
  - **Co-axial `role=record` metrics overlay:** objective daily/periodic records in `01-memory/` are never duplicated into event bullets; instead, `lever_secondbrain/views/timeline.py` reads `01-memory/` directly via `lever_secondbrain.query.reader` to attach deterministic single-line weekly metric summaries (`> Metrics (YYYY-Www): ...`) and on-demand `--with-metrics` query overlays alongside events.
  - Domain tags default to neutral tags (`work`, `engineering`, `health`, `life`, `learning`, `finance`) and can be customized or localized via `.runtime/views.toml` (`domain_tags` / `domain_labels`).
- **In-Place Live Notes Mirror (`state/live-notes/` · `活备忘录/`):** keeps editable notes (such as Apple Notes working lists and drafts) out of append-only `01-memory/` by mirroring each upstream note 1-to-1 as `<source>__<id_hash>.md` (`schema: sb-live-note-v1`) under exclusive locking with zero writes when unchanged. Upstream deletions during clean full syncs soft-archive into `_archived/` (`status: archived`, auto-restored if the note reappears). Finished notes freeze one-way and idempotently into `01-memory/` via `freeze_folders` or `lever_secondbrain.state.cli live-notes freeze`. Active notes are indexed into `upper_fts.sqlite` as the `live_notes` recall layer (strictly excluding `_archived/`, protected paths, and `ai-stop`).
- **Two search tiers:** zero-dependency local SQLite FTS5/BM25 (`lever_secondbrain.state.cli index|query`, default) plus optional unmodified Hindsight as a rebuildable one-way accelerator (never forked, never splitting `01-memory/`).

### 6.1b External AI Production Assets (`assets/` · Governed Pointer Catalog)

- **Answers:** where are reusable AI-produced deliverables (research reports, architecture blueprints, interactive dashboards, guides, SOPs) and which ones are active vs. superseded or retired?
- **Strict `vault/` isolation & dual mount modes (`.runtime/assets_mounts.toml`):** `vault/02-spaces/assets/asset-registry.md` (`资产总清单.md`) stores **only lightweight Markdown pointer rows** (`asset://<mount>/<rel_path>`) and lifecycle metadata; raw deliverables stay strictly outside `vault/` and `.runtime/` (reusing the shared traversal/symlink-guard kernel in `lever_secondbrain/media/mounts.py`):
  - `mode = "managed"`: unified external library where `register --file` copies deliverables into `<root>/<category>/<YYYY-MM-DD>__<safe_name>` (never deleting the source) and `retire` moves retired files to `<root>/_trash/YYYY-MM/<id>__<filename>` (reversible two-way door; physical deletion is never performed by the engine).
  - `mode = "readonly"`: in-place pointers to existing external directories or Git repositories registered via `register --uri` with zero duplication; `retire` updates only the registry and never moves, edits, or deletes the underlying file.
- **Two-stage Entry / Exit lifecycle (zero arbitrary day TTL):**
  - **Entry (`register`):** enforces admission privacy & protected-zone gates across metadata, unexpanded/resolved paths, and file content, rejects `--file` sources inside `vault/` or `.runtime/`, and supports `--replaces <ID>` to mark older versions `superseded`.
  - **Active & Exit (`promote`, `retire`, `check`, `gc-plan`):** active assets transition between `working` and `evergreen`; `check` audits four objective exit signals (`dangling`, `superseded`, `working`, `trashed`) with zero day-count quotas (exit 0 when quiet, exit 3 when attention is needed; logged monthly via `scripts/jobs/monthly.sh`); `gc-plan` is strictly read-only. Active registered assets surface as a companion `assets` block on `lever_secondbrain.state.cli query` without polluting FTS5.

### 6.2 Personal Cognition (`cognition/` · Core 2)

- **Answers:** what falsifiable, cross-context personal decision models has the user formed?
- **Areas:** `formal/` (strictly one core judgment per page with 4 elements: core judgment, premises, boundary/counterexample, primary coordinates), `hypothesis-pool.md` (immature testable drafts, no fixed expiry/TTL), `review-queue.md` (AI revision proposals targeting protected confirmed/verified pages), `extraction-feedback.md` (structured exclusion & anti-false-kill feedback read before every run), and read-only authority-partitioned `topic-index.md` (MOC).
- **Four hard admission gates:** user attribution, event-independence, non-safeguard separation, falsifiability.
- **Hardened runtime & relative authority guarantees:**
  - **Two-track read-time input:** primary `user` and `note` entries kept verbatim inside the per-entry projection window; immediately preceding `assistant` turns attached only as bounded `assistant_context`; `import` and `record` excluded.
  - **Code-enforced attribution gate:** `extract` and `apply` reject any write lacking a verified `user` or `note` coordinate.
  - **Budget-safe MAP/REDUCE scaling:** MAP passes receive only exclusion feedback + a compact formal catalog; REDUCE receives the full compact index plus deterministic budget-bounded Top-K full-text recall of relevant formal pages, keeping every call within the prompt window even on large vaults.
  - **In-place relative authority & code-enforced AI write lock (`lever_secondbrain/knowledge/governance.py`):** formal pages evolve in place across `auto`, `confirmed`, `verified`, `needs_review`, and `superseded` (zero-migration backward compatibility for legacy pages). AI extraction writes are locked to `authority="auto"`; AI `revise` targeting `confirmed`/`verified` pages never mutates the page and instead appends a redacted, deduplicated proposal to `review-queue.md`; negative `reject_noise` exclusions block rehashing old coordinates only while allowing revival when strictly newer-date evidence arrives.
  - **Atomic head + tail `revise` & cross-module pinning:** `revise` updates top-level judgment/premises/boundary and appends the timestamped evolution trail under `cognition.lock` (`mkstemp` + `fsync` + `os.replace`), merging `sources`, `topics`, and validated `related` pointers. Both formal cognition pages and external assets support explicit `pin`/`unpin`, compiled into `.runtime/state/pinned-brief.md`.
  - **Manual horizontal consolidation (`lever_secondbrain.knowledge.cli consolidate`):** refreshes the authority-partitioned read-only MOC (Pinned / Confirmed & Verified / Needs Review / Auto / collapsible Superseded) and reports `duplicate_candidates` and `conflict_candidates` across active pages without ever editing formal pages.

### 6.3 Safeguards and Review (`safeguards/` · Core 3)

- **Stage A (semantic audit, `0..N`):** checks raw `01-memory/` against `00-principles/` across three verifiable classes (`principle_breach`, `repeated_reminder`, `evidence_gap`) with five mandatory fields per finding (specific clause, primary coordinate/quote, objective deviation, root-cause layer, `scriptable` boolean). Missing any field voids the finding.
- **Stage B (deterministic ledger & push-down, zero LLM):** records deviations, tracks dual-level escalation, graduates script-enforced checks off the live checklist, runs nightly `daily-review` and `promote-scan` (append-only queue, strictly read-only on `00-principles/`), and monthly quiet archive.
- **Stage C (deterministic `01-memory/` integrity chain, zero LLM — `lever_secondbrain/safeguards/integrity.py`):** strictly scoped to plain `.md` files under `vault/01-memory/` (never modifying `01-memory/`, never hashing `02-spaces/`, `live-notes/`, or external `media://` binaries). Maintains `0o600` external state (`.runtime/state/memory_integrity.json` + append-only `integrity_chain.jsonl`) verifying prefix immutability while natively allowing pure appends and historical backfills. `verify` and `lever_secondbrain.runtime.health` are strictly read-only (`0555` safe); `checkpoint` fails closed on any tamper, truncation, deletion, or chain break (exit `3`), runs nightly before `backup` so encrypted snapshots anchor the latest `snapshot_root` and `chain_hash`, and `reseal` provides an explicit audited one-way-door surgery path.

### 6.4 Domain Knowledge (`knowledge/` · On-Demand Extension)

- Objective, actively digested professional material with explicit primary/authoritative citations (guidelines, papers, books, topical studies). Never auto-extracted from casual chat; never mixed with personal cognition; reuses existing search and links large external files via `01-memory/references/` or `media://` pointers.

### 6.5 Leverage and Outputs (`leverage/` · On-Demand Extension)

- Outward-facing lab with three pillars: pain-point & opportunity radar (4 required fields: specific pain, willingness to pay, asymmetric advantage, minimal MVP test), reusable AI capability asset pointers (measured by real reuse and hours saved, pointing to external Git/skill repos without duplicating prose), and empirical monetization lab (judged strictly by payments, retention, and measured savings). Driven by deliberate discussion, never auto-generated in background jobs.

## 7. Unified Read/MCP Plane, Ecosystem Adaptation & Open-Core Boundary

- **Unified read/recall plane & pure-stdlib stdio MCP (`lever_secondbrain/recall/`, `lever_secondbrain/mcp/`):**
  - An independent lightweight upper-space FTS5 index (`.runtime/state/upper_fts.sqlite`, refreshed nightly via `upper-index` with read-only `:memory:` fallback) complements the `01-memory/` FTS5 index without altering it.
  - All agent access converges onto **5 semantic primitives** exposed natively over pure-stdlib stdio MCP (`lever_secondbrain.mcp.server`) and CLI fallback (`lever_secondbrain.recall.cli`): `sb_brief` (orientation), `sb_recall` (strictly partitioned multi-layer recall with authority ranking), `sb_preflight` (pre-action safeguards + principles check), `sb_trace` (exact verbatim/timeline traceback including `sb_trace(mode="daily")` digest + delta + `live_fallback`), and `sb_capture` (two-way-door fast-channel thought/preference writes only).
  - Paired with a strictly read-only `SessionStart` hook (`secondbrain hook` / `lever_secondbrain.runtime.hook` with `plain|json|agy` output formats, plus `scripts/hook_session_start.py`), three-plane hardening & lifecycle CLIs (`planes`, `seal`, `gc`, `views.cli init-curated-git`), zero-dependency plugin templates (`templates/plugins/`), and privacy-safe metadata-only audit logging (`.runtime/logs/recall_audit.jsonl`, inspected via `lever_secondbrain.runtime.health --recent-reads 10`).
- **Protocol-first, client-agnostic adaptation:** supports chat apps/web clients, desktop Agent clients, coding CLIs, and Markdown note ecosystems via four universal sockets: (1) single `CaptureEntry` inlet & `writer.py`, (2) pure-stdlib stdio MCP / local CLI / `SKILL.md`, (3) portable context exports, and (4) native plain-Markdown compatibility.
- **Open-core & value neutrality:** `SecondBrain` stays 100% open source with pure-English code, filenames, and blank `templates/vault/` skeletons (zero pre-filled personal values, enforced by `check_boundaries.py`), while personal principles, vaults, and optional external extensions remain physically separated. See [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) and [`ROADMAP.md`](ROADMAP.md).
