English | [简体中文](zh-CN/KNOWLEDGE_DESIGN.md)

> **[Read-Only Historical Archive]** This document is an early Phase 3 (`03-cognition-knowledge/`) design draft retained strictly as a historical mechanism reference and is **no longer updated**. For the active personal cognition architecture, dual-mode extraction (`prepare`/`apply`), and Phase 8B relative-authority governance specification, see [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md), [`../INTERFACES.md`](../INTERFACES.md), and [`../GOVERNANCE_AND_CHANNELS.md`](../GOVERNANCE_AND_CHANNELS.md).

# Cognition & Knowledge Layer Design (`03-cognition-knowledge/` · Historical Archive)

Status: **Historical stage design reference (directory structure and input semantics have been superseded by [`../ARCHITECTURE_REDESIGN_DRAFT.md`](../ARCHITECTURE_REDESIGN_DRAFT.md) and [`../ROADMAP.md`](../ROADMAP.md)).** The active runtime is split into `02-spaces/cognition/` (which reads raw `01-memory/` records directly rather than secondary daily summaries, with its staging buffer renamed to `hypothesis-pool.md`) and `02-spaces/knowledge/`; the weekly scheduler entry point is `scripts/jobs/weekly.sh`.

This document defines the full design of SecondBrain v2 Phase 3 (`03-cognition-knowledge/`). Sitting above the derived events and views layer (`02-events-views/`, see [`VIEWS_DESIGN.md`](VIEWS_DESIGN.md)) and the append-only verbatim evidence store (`01-memory/`), it handles long-term crystallization.

## 1. Boundary with Phase 2 (Events & Views Layer)

| | `02-events-views/` | `03-cognition-knowledge/` |
| --- | --- | --- |
| Question answered | What happened and where does it stand? | Looking past individual events, what durable insights remain? |
| Content unit | Time- and progress-bound events, milestones, and current status | Time-independent insights, frameworks, judgments, and incubating thoughts |
| Time dimension | Follows dates and progress; archived once complete | Organized by topic rather than date |
| Rebuildability | Pure derived views, rebuildable from `01-memory/` and fact files | Derived from `01-memory/`, but curated over time (promoted, merged, revised with traces, removed), so history is preserved via Git rather than blind regeneration |

Layer `03` does not replace Layer `02`: current-status questions still route to `02`; questions like "how do I view X, what have I learned, what am I mulling over?" route to `03`.

This design avoids two traps:

1. **Dumping daily chat fragments into the knowledge layer**, turning it into AI-manufactured noise.
2. **Building a heavy manual Zettelkasten** that requires manual filing and folder curation until nobody maintains it.

## 2. Zero-Friction Automation (Two-Way Door)

Writing to Layer `03` (including the thought incubator) is completely reversible and never touches Layer `00` principles or Layer `01` memory, making it a two-way door:

- **No manual pre-approval gate.** Entries flow in automatically without asking the user to approve item by item, conserving attention on reversible actions.
- **Correction happens post-hoc**, via "remove + state reason" (see Section 4).
- Every automated write is a plain file change that can be reverted with Git.

## 3. Admission: Quality Bar, 0 to N Entries, No Fixed Quota

### 3.1 Weekly Background Extraction
- Runs automatically in the background **once per week**, observing across multiple days so recurring thoughts surface and one-off moods or half-baked discussions are not mistaken for durable cognition.
- Uses a **quality-first reasoning model** configured via the external model pool. Quality takes priority over cost and speed; models are chosen by extraction quality and remain configurable. It uses the `quality` tier in the unified model configuration, falling back to `default` when omitted (see [`../MODEL_CONFIG.md`](../MODEL_CONFIG.md)).
- **No fixed quota.** When nothing meets the bar, write **0** entries; when multiple genuine insights emerge, write **N** entries. Never pad with filler to hit a count.
- **Layered input:** For each day in the window, if a Layer 02 daily summary (`<daily_dir>/<date>.md`, resolved from the configured views directory) exists, use the redacted daily summary body as a compact representation explicitly labeled as that day's Layer 02 daily summary; otherwise fall back to that day's `01-memory/` entries (roles `user`, `assistant`, `note`, `import`, truncated and redacted per entry). Days with neither are reported as no-input. Extraction feedback, the incubator, existing categories, the category changelog, and existing topic pages are always attached as fixed context. Time windows continue supporting `--end`/`--days`, or explicit `--from`/`--to`.
- **Budget-aware chunked map-reduce:** `--max-chunk-chars` (default: 60000) caps the full prompt size (system + user) of any single model call. If the entire layered input fits in one prompt, keep single-call behavior with the existing output schema. Otherwise split on date boundaries, and further split oversized single days on line/entry boundaries so every chunk plus fixed context stays within budget. Each chunk runs a map extraction returning only candidate durable items (`{"candidates": [...]}`; 0 allowed); a final reduce/merge call consolidates all candidates into the same schema (`incubator_add`, `incubator_drop`, `promote`, `merge`, `revise`, `new_categories`) and reuses source verification, sensitivity checks, anti-bloat thresholds, and apply logic. Prompts instruct the model to cite exact `01-memory/` coordinates found in backticks within Layer 02 daily summaries rather than the daily summary path itself; source verification accepts only known `01-memory/` coordinates and robustly strips surrounding backticks and whitespace. If the reduce prompt exceeds budget, candidate `detail` text may be trimmed, but candidates are never silently dropped. Invalid JSON from any map call raises an error immediately without writing partial results.
- Every durable entry must still cite `01-memory/` sources; Layer 02 daily summaries act strictly as compact context input.

### 3.2 Instant Capture
- When the user casually asks to save a thought (e.g., "jot this down", "save this thought", "note this down", or equivalent Chinese phrasing), the agent skill immediately runs `python3 -m lever_secondbrain.knowledge.cli capture "<thought>"` from the repository root. The thought is written to `01-memory/` quick notes as usual and immediately added to the thought incubator; `--coordinate <coord>` instead links an existing `01-memory/` entry without rewriting Layer 01.
- The deterministic safety-net command `capture-scan [--date YYYY-MM-DD | --days N] [--end YYYY-MM-DD] [--dry-run]` scans only `user` entries for those trigger phrases (case-insensitive in English, and rejecting unrelated compound words in Chinese), skips quoted meta-discussion, pasted instructions/config text, and sensitive thoughts, and links matching entries into the incubator with their original coordinates. It is idempotent: coordinates already present in incubator entries, topic-page sources, or the extraction feedback file (removed or promoted) are skipped.
- Subsequent weekly extractions apply the same quality bar to merge, promote, or prune incubator entries.

## 4. Post-Hoc Removal & Reason Feedback Loop

- When the user spots an unsuitable Layer `03` entry, they can remove it with **one sentence** and briefly give a reason (e.g., "this is tool-tinkering detail, not durable cognition").
- Both the removal and reason are recorded in the extraction feedback file (`extraction-feedback.md`), along with the date and reference to the removed entry.
- **Every weekly extraction reads this feedback file first**, avoiding previously rejected noise classes on future runs. This feedback loop sharpens extraction over time without forcing the user to maintain extra standing rules.
- Removed entries remain recoverable from Git history.

## 5. Agent-First Clean Markdown

- **First priority is fast retrieval and reasoning for agents.** Every judgment leads with its conclusion in a concise structured block citing its source `entry_id` in `01-memory/` (with `coordinate` as needed), keeping every claim traceable to verbatim origins.
- **Clean, human-readable Markdown at the same time**, so opening the vault occasionally in Obsidian or any text editor stays pleasant.
- Directories stay flat and minimal. This design **does not require** manually maintaining wikilink graphs, tag taxonomies, or Map of Content (MOC) pages.

## 6. Directory Structure, Promotion & Dynamic Categories

### 6.1 Minimal Starting Layout
Every vault starts with a small core set of domain directories, **configurable per vault**, plus two files. Generic example:

```text
03-cognition-knowledge/
├── thinking-and-reading/      # Mental models, book breakdowns, cross-domain insights
├── professional-practice/     # Domain & operational cognition (strictly redacted)
├── topic-research/            # Long-term thematic research
├── thought-incubator.md       # Half-formed thoughts still fermenting
└── extraction-feedback.md     # Removal log & reasons read before every weekly run
```

Localized private vaults may use their own directory and file names for the same roles.

### 6.2 Automatic Promotion & Merging
- Background extraction decides when an incubating thought matures into a standalone topic page, which domain directory it belongs to, and which overlapping pages should be merged.
- The user never has to create files or move folders manually.
- **Promoting mature entries:** Every extraction reviews all current incubator entries, including ones left over from earlier runs. An incubator entry that is already a clear, reusable, evidence-backed principle or judgment fitting an existing category is promoted to a topic page under that category instead of lingering indefinitely in the incubator. Half-formed fragments, open questions, and untested hypotheses stay in the incubator. Promotion follows the same 0 to N rule: promote 0 entries if none qualify.
- **Self-evolving stance (skepticism · critique · analysis · empirical testing):** Existing knowledge entries are treated as falsifiable current best understandings with explicit premises. Both single-call extraction and reduce/merge prompts instruct the model to test new evidence and incubator items against existing topic pages, actively hunting for contradictions, weakening evidence, and shifted premises. When new evidence contradicts, weakens, or changes a page's premises, use `revise` to preserve a revision trace instead of adding a conflicting duplicate note. The map stage tags candidates that restate, extend, contradict, or weaken existing incubator entries or topic pages so the reduce stage can promote, revise, or deduplicate cleanly. Untested hypotheses remain in the incubator until supported by evidence. Coordinate verification, redaction, the exclusion feedback loop, and anti-bloat thresholds remain unchanged.

### 6.3 Cognition Revision Trace
When a newer understanding overturns an older view, **do not erase the old view**; preserve a single trace line inside the page:

`Previously believed X -> Revised on YYYY-MM-DD to Z because of Y`

This keeps the trajectory of cognitive upgrades visible.

### 6.4 Dynamic Category Creation
- Domain directories are not fixed forever. Over long-term operation, if insights **repeatedly cluster** and genuinely do not fit any existing domain directory, the system may create a new top-level domain category.
- A new category is created only when it clears the **anti-bloat threshold**—for example, a cluster recurring across multiple sessions or weeks that cannot reasonably fit existing directories—following Occam's razor ("do not multiply entities beyond necessity").
- Every new category records its rationale and remains reversible.

## 7. Privacy & Redaction Floor

- Layer `03` **must never contain personally identifiable information**.
- Sensitive professional domains (such as regulated or client-facing practice) are **strictly redacted**: keep only generalizable knowledge, patterns, and judgments, never identifying details.
- This is a one-way-door floor that overrides completeness of any individual insight.

## 8. Runtime (Implemented)

Manual CLI using only the Python standard library: `python3 -m lever_secondbrain.knowledge.cli <command>`.

| Command | Purpose |
| --- | --- |
| `init [--lang zh\|en] [--category NAME ...]` | Creates the knowledge layer directory, default or specified domain directories, thought incubator, and feedback file when missing; existing files are never overwritten. Localized vaults use localized names. |
| `capture [TEXT ...] [--coordinate COORD]` | Instant capture. Given text, writes to `01-memory/` quick notes via the existing note adapter and adds the thought plus coordinate to the incubator; given `--coordinate`, links an existing Layer `01` entry instead. Requires no special user keyword; invoked by agent skills when the user casually asks to save a thought. |
| `capture-scan [--date YYYY-MM-DD \| --days N] [--end YYYY-MM-DD] [--dry-run]` | Safety-net scanner scanning only `user` entries for casual capture triggers. Supports Chinese and English trigger phrases, skips quoted meta-discussion, pasted instructions/config text, sensitive thoughts, and coordinates already linked in the incubator/topic pages or present in the extraction feedback file. Reports scanned dates, counts, captured coordinates/IDs, and skip counts; `--dry-run` performs no writes. |
| `extract [--end YYYY-MM-DD] [--days 7] [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--max-chunk-chars 60000] [--dry-run]` | Runs weekly extraction over the window using the `quality` tier. Reads the feedback file first, then the incubator, topic pages, categories, category changelog, and layered window input: prefers Layer 02 daily summaries where available, falling back to that day's `01-memory` entries (`user`, `assistant`, `note`, `import`; inputs are redacted before sending). Uses single-call mode with the existing schema when within `--max-chunk-chars`; otherwise chunks by date/line, runs map candidate extraction followed by one reduce/merge call, and reuses the standard apply pipeline. 0 to N entries, no fixed quota, no pre-approval. Applies additions, drops, promotions, merges, trace-preserving revisions, and new categories. `--dry-run` reports the window, dates using daily summaries/fallback/no-input, chunk count, per-chunk prompt character counts, budget compliance, planned model calls, and resolved model tier without calling a model or writing files. |
| `remove ID --reason REASON` | Removes a hypothesis-pool entry ID or an unconfirmed formal page (`formal/page.md`) and writes a structured `reject_noise` exclusion block (`<!-- sb-c exclusion: {...} -->`) to the feedback file; refuses direct deletion of `confirmed` / `verified` pages. |
| `consolidate [--write-moc] [--dry-run] [--json]` | Generates or previews a read-only authority-partitioned topic index (`topic-index.md`, covering pinned essentials, confirmed & verified, auto-extracted, and a collapsed retired section at the bottom), and detects duplicate/conflict candidates only among active pages. |
| `confirm PAGE [--coord COORD] [--date YYYY-MM-DD] [--note TEXT] [--pin]` | Confirms a formal cognition page in place (`auto` / `needs_review` -> `confirmed`; automatically promotes to `verified` once combined confirmation records and positive `helpful` feedback reach 2 or more distinct dates or non-empty coordinates). Idempotently deduplicates identical `(date, coord)` pairs; rejects `superseded` pages; `--pin` refreshes `.runtime/state/pinned-brief.md`. |
| `supersede PAGE --by TARGET_PAGE --reason TEXT [--date YYYY-MM-DD]` | Marks a formal page `superseded` in place (never deletes the file), records `superseded_by` / `superseded_reason` / `superseded_at`, clears `pinned=False`, and refreshes `.runtime/state/pinned-brief.md`. |
| `feedback TARGET --kind helpful\|reject_noise\|defer --reason TEXT [--coord COORD] [--date YYYY-MM-DD] [--pin]` | Structured human feedback: `helpful` records a positive real-world receipt (`confirmed` pages auto-promote to `verified` once cross-date/cross-coordinate independent evidence qualifies; `auto` pages never skip tiers and return `suggest_confirm: true` instead); `reject_noise` removes an unconfirmed page/hypothesis and writes a structured `reject_noise` exclusion block (hard-rejecting deletion of `confirmed`/`verified` pages); `defer` transitions a formal page to `needs_review` in place (never deletes the file), or moves a hypothesis out of the active pool with a reversible `defer` exclusion block. |
| `unexclude EXCL_ID [--reason TEXT]` | Reversibly withdraws the specified `EXCL_ID` in the exclusion file (sets `active=False` while keeping audit history), immediately lifting interception in `extract`/`apply` and `capture-scan`. |
| `pin PAGE` / `unpin PAGE` | Toggles `pinned` status on a non-retired formal page and refreshes `.runtime/state/pinned-brief.md`. |
| `list [--authority S] [--pinned] [--include-superseded]` | Read-only authority-partitioned JSON listing (`confirmed_and_verified`, `needs_review`, `auto`, and optional `superseded`) with summary counts. |
| `brief [--out PATH] [--dry-run]` | Compiles the compact read-only projection `.runtime/state/pinned-brief.md` (aggregating pinned cognition pages, pinned external assets, and pending `needs_review` / `review-queue` counts) with zero writes to `vault/`. |
| `status` | Lists categories, incubator entries, and topic pages. |

### 8.1 Phase 8B Relative-Authority Governance, Code-Locked AI Write Boundary & Anti-False-Positive Exclusions (Active Runtime)

- **In-place dynamic relative state (`lever_secondbrain/knowledge/governance.py`)**: Formal cognition pages stay at their original `formal/` paths without breaking links, evolving across `VALID_AUTHORITIES = ("auto", "confirmed", "verified", "needs_review", "superseded")`. Legacy pages without metadata fields normalize on read to `authority="auto"`, `pinned=False`, `confirmations=[]`, `feedback=[]`, providing zero-migration backward compatibility.
- **Code-enforced AI write lock**: `apply_extraction()` forces `authority="auto"` on `formal_add` and `promote` (ignoring any forged `authority`/`pinned` fields); an AI `revise` targeting a `confirmed` / `verified` page is hard-blocked without touching the page, redacted and idempotently appended to `review-queue.md`, returning `deferred_review` and `skipped` (`protected_confirmed_page_queued`); revisions targeting `superseded` pages are skipped directly (`superseded_page`).
- **Negative exclusions ("block old evidence only, revive on new evidence")**: Active `reject_noise` blocks in `extraction-feedback.md` intercept only candidates whose entire source set falls within excluded coordinates (`excluded_old_evidence`); if a candidate carries new evidence with a source date strictly later than `excluded_at`, it is allowed to revive (recording `revived_from_exclusion` on partial overlap). `unexclude` reversibly withdraws an exclusion in one command while preserving history.
- **Authority-partitioned reads & cross-module `pin`**: `consolidate` outputs a four-section topic index (Pinned Essentials / Confirmed & Verified / Auto-Extracted / Collapsed Retired Section) and skips `superseded` pages during duplicate/conflict detection; cognition pages and external assets (`lever_secondbrain.assets.cli pin|unpin`) share explicit pinning projected into `.runtime/state/pinned-brief.md`.

Implementation details:

- Incubator entries and topic pages carry HTML comments recording their IDs and source coordinates for traceability and ID-based removal.
- Redaction: phone numbers, national ID numbers, email addresses, bank card numbers, suspected secret strings, medical-visit personal identifiers, and local personal markers are masked before model input; generated entries still containing them are skipped; instant captures containing them stay in Layer `01` only.
<!-- quota-ok: anti-bloat stability threshold backed by multi-day evidence -->
- Anti-bloat threshold for creating a new category: at least 3 valid entries whose sources cover at least 3 distinct dates spanning at least 7 days, with the creation rationale recorded. Creation records and rationales are written to `_categories.md` inside the knowledge layer; deleting the directory rolls it back.
- Layered extraction reads Layer 02 daily summaries from `<views>/<daily_dir>/<date>.md`; daily summaries may cite `01-memory/` coordinates in backticks, and the extraction prompt instructs the model to carry those exact coordinates into candidate entries. Budget is counted across the full system + user prompt per call; oversized single days split further on line/entry boundaries; when the reduce prompt exceeds budget, only candidate `detail` text is shortened and candidates are never silently dropped.
- No scheduled jobs were installed in this batch; weekly extraction was a manual command at this stage.

## 9. Out of Scope for This Design Batch

- No `lever_secondbrain/` runtime code, scheduled jobs, or template changes were included in this design batch.
- No entries were added to [`../REFERENCES.md`](../REFERENCES.md): this design originated from internal project discussions rather than adopting a specific external practice.
