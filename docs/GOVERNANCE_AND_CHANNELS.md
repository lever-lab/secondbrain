English | [简体中文](zh-CN/GOVERNANCE_AND_CHANNELS.md)

# Governance, Fast/Slow Dual Channels, and Principle Hygiene

> **Status: Active specification (including in-place relative cognition authority and MCP fast-channel boundaries; see the [Documentation Hub](README.md) for top-level navigation).**
> `lever_secondbrain.state.cli pref` (`set|get|list|unset|rollback|brief`), the §9.2 deterministic nightly promotion-candidate scanner (`lever_secondbrain.safeguards.cli promote-scan`), §9.3 in-place relative cognition authority and code-level AI write-lock enforcement (`lever_secondbrain/knowledge/governance.py`), the pure-English blank principle skeleton (`templates/vault/00-principles/`), and `check_boundaries.py` template guards are all implemented and verified.

Directory names below follow the default English contract in `lever_secondbrain/paths.toml`. Private vaults can map any path to localized names via the gitignored `.runtime/paths.local.toml` override (for example, mapping `02-spaces/state/live-preferences.md` or `02-spaces/safeguards/principle-promotion-queue.md` to localized filenames via `templates/paths.zh-CN.toml`).

## 1. Problem and Solution

Earlier rules suffered from two structural gaps:

1. **Conflicting write permissions.** The data architecture required ordinary agents to treat `00-principles/` as strictly read-only, while older prose rules instructed agents to write new habits directly into `00-principles/sub-principles/`.
2. **A single slow gate froze time-sensitive preferences, while the lack of a subtraction mechanism caused the principle layer to bloat and ossify.** Waiting for human approval on every tool preference misses immediate operational relevance; conversely, if `00-principles/` only accepts additions and accumulates outdated hardware/model versions or prose checklists already enforced by scripts, the control plane ossifies into stale dogma.

The solution splits governance by **time sensitivity and door type** (fast/slow dual channels), and layers **strict three-file boundaries, low-frequency anti-ossification checkups, and four rule-retirement rules** onto the slow channel.

## 2. Fast/Slow Dual Channels: Time Sensitivity × Door Type

| Dimension | Fast Channel | Slow Channel |
| --- | --- | --- |
| Nature | High time sensitivity, two-way door, immediate effect | Low time sensitivity, one-way door or durable baseline, asynchronous distillation |
| Scope | (1) Live preferences and active runtime configuration; (2) instant thoughts and untested hypotheses | (1) `00-personal-principles.md`; (2) `00-agent-rules.md`; (3) `00-principles/sub-principles/`; (4) formal cognition and domain knowledge |
| Who can write | Any ordinary agent, **strictly via controlled CLIs or skills** — never by hand-editing the full file | Read-only for ordinary agents; the engine produces candidates only; final writes go through a single governance entrypoint |
| Effective latency | Seconds; the very next agent querying SecondBrain reads it right after the principle layer | Daily or slower; prioritize cleanliness over speed |
| Safety guardrails | Exclusive cross-platform file lock (`filelock.py`), timezone-aware timestamps, source agent attribution, append-only change log, rollback at any time | Display full diff -> explicit human sign-off -> write to disk -> append entry to `vault/evolution-log.md` |

### 2.1 Fast Channel: Live Preferences and Active Runtime Configuration

- **Location**: `02-spaces/state/live-preferences.md` (automatically compiled into a compact read-only projection at `.runtime/state/live-brief.md`).
- **Model**: Keyed by stable keys; new values overwrite the active table, while previous values are appended to the bottom append-only change log (`h1`, `h2`, ...).
- **Controlled command**: `python3 -m lever_secondbrain.state.cli pref set <key> "<value>" --source <agent>` (alongside `get`, `list`, `unset`, `rollback`, and `brief`).
- **Admission rule**: Write only when the user **explicitly states** a preference or configuration change in the moment; agents must never write their own inferences into the preference table.

### 2.2 Fast Channel: Instant Thoughts and Untested Hypotheses

- **Command**: `python3 -m lever_secondbrain.knowledge.cli capture "<thought>"` (or `--coordinate <coord>`).
- Writes simultaneously to `01-memory/notes/` and links into `02-spaces/cognition/hypothesis-pool.md`, making it immediately searchable via `lever_secondbrain.state.cli query`; sensitive content stays in `01-memory/` and never enters Personal Cognition.

### 2.3 Slow Channel

- `00-principles/` (cross-layer control plane / meta-constitution): strictly read-only for all ordinary agents and background jobs; revised only after the user approves the exact diff.
- `02-spaces/cognition/formal/` and `02-spaces/knowledge/`: mature, evidence-backed personal decision models and objective knowledge actively digested by the user.

## 3. Strict Three-File Boundaries in `00-principles/` (Zero Bleed, Zero Dual-Write)

| Layer File | Role and Lifespan | Strictly Belongs Here | Strictly Excluded |
| --- | --- | --- | --- |
| **`00-personal-principles.md`** | Top-level personal constitution (decade-scale, ultra-lean) | Cognitive, engineering, and thinking meta-principles that remain valid **independently of specific AI systems, machines, or tools**, plus the **master conflict-arbitration order** | Specific machine names, specific view filenames, specific software or model version numbers |
| **`00-agent-rules.md`** | Universal AI execution constitution (cross-framework) | Read/write permission matrix, privacy isolation baselines, one-way vs. two-way door cadence, inverted-pyramid evidence verification, and fast/slow channel boundaries applicable to **all AI agents** | Single-client-specific instructions (belong in client adapter layers), temporary bot nicknames, obsolete transition phrasing, lengthy duplicated operational procedures |
| **`sub-principles/`** | Domain-specific durable hard rules (loaded on demand via `INDEX.md`) | Cross-project, cross-cycle domain red lines (repository engineering, pipeline validation, infrastructure ops, rule governance, domain boundaries). **Each rule keeps a single canonical prose source across the entire directory**; other locations link to it | Specific model version numbers, live server/IP inventories, transient primary tools (all belong in `02-spaces/state/` live preferences or an external single-source ledger) |

## 4. Slow-Channel Evolution and Anti-Ossification Loop

This loop prevents both unauthorized AI edits (loss of control) and stale, ossified rules (dogma):

1. **Three legitimate evolution entrypoints (proposal-only; never auto-written to disk)**:
   - **Bottom-up (fast -> slow)**: Preferences in `02-spaces/state/` that prove durable over time and across tools -> `lever_secondbrain.safeguards.cli promote-scan` appends candidates to `principle-promotion-queue.md`.
   - **Negative lessons (safeguards -> principles)**: Recurring general rules in `02-spaces/safeguards/` that **cannot be deterministically enforced by scripts or unit tests** -> proposed for addition to the matching file under `sub-principles/`.
   - **Cognitive falsification / major architectural shift (cognition or facts -> constitutional review)**: When empirical evidence overturns a prior premise or the underlying architecture changes fundamentally -> submit an evidence-backed revision or retirement proposal.
2. **Low-frequency read-only "Principle Checkup" (anti-ossification timer)**:
   - Run a strictly read-only inspection quarterly or semiannually (**silent with zero noise when no issues are found**), checking exactly four concrete conditions:
     1. Whether outdated machine names, tool names, or model version numbers have crept in;
     2. Whether duplicated clauses have been copy-pasted across files;
     3. Whether prose rules are now 100% enforced by deterministic scripts, validators, or unit tests and can be retired;
     4. Whether overly rigid or outdated clauses have been intentionally overridden by the user consecutively in recent collaboration.
3. **Single sign-off loop**: Every modification to `00-principles/` follows `display full diff -> explicit human approval -> write via single governance entrypoint -> append a single trace entry to vault/evolution-log.md`.

## 5. Four Rule Hygiene and Retirement Mechanisms (The Subtraction Engine)

Without a retirement mechanism, a principle layer inevitably bloats and rots. Four hard subtraction rules apply:

1. **Check for duplicates before adding; forbid synonymous stacking**: Merge into or replace an existing clause rather than adding a new one; route transient tool or model preferences straight back to the fast channel (`02-spaces/state/live-preferences.md`).
2. **"Retire upon automation graduation" (primary subtraction rule)**: Whenever a constraint previously enforced by prose reminders is **pushed down into architectural constraints, deterministic scripts, validators, or mandatory unit tests** (for example, `check_boundaries.py` blocking non-ASCII tracked paths, code-level `user`/`note` ownership checks in `extract`/`apply`, or cross-platform `filelock.py` concurrency locks in `pref`), **immediately retire** the verbose prose steps in the principle layer or compress them into a one-line principle statement to free context budget.
3. **"Two consecutive intentional exceptions trigger mandatory review"**: When a rule is intentionally overridden by the user on 2 consecutive occasions during real collaboration, its boundary is misaligned or its premise has shifted; automatically flag it for review with a mandatory three-way choice: **(1) narrow its scope, (2) demote it back to a fast-channel live preference, or (3) formally retire and delete it**.
4. **"Clear retired prose; record history in the evolution log"**: Delete retired clauses directly from active prose in `00-principles/` (keeping the control plane ultra-lean with high signal-to-noise), and append only a single log entry to `vault/evolution-log.md`: `YYYY-MM-DD Retired clause X (reason: automated via script / premise changed)`.

## 6. Decoupling the Open-Source Blank Skeleton from Private Principles

The repository strictly enforces **"open-source mechanisms and skeleton; 100% private values and personal boundaries"**:

| Dimension | Open-Source Tracked Repo (`secondbrain`) | Private Personal Zone (`vault/00-principles/`, permanently `.gitignore`d) | Host Client Adapter Layer |
| --- | --- | --- | --- |
| **Language & Role** | **Pure English code, filenames, and default framework templates**; **1:1 bilingual English/Chinese documentation** (`docs/` + `docs/zh-CN/`) | User's private principles and optional localized `sub-principles/` (**single cross-tool source of truth**) | Thin client-specific routing and platform-native interaction glue |
| **Contents** | (1) Bilingual governance specs (8-tier concept boundaries, fast/slow channels, retirement mechanisms);<br>(2) pure-English `templates/vault/00-principles/00-personal-principles.md` structured guided skeleton (**zero pre-filled personal values**);<br>(3) pure-English `00-agent-rules.md` out-of-the-box universal safety and read/write guardrails;<br>(4) pure-English `sub-principles/INDEX.md` boundary and retirement template | User's own personal principles, extended agent rules, and private domain rulebooks | Platform-specific triggers and tool routing pointing by path to `vault/00-principles/`, **never duplicating principle prose** |
| **Automated Guards** | `lever_secondbrain/tests/check_boundaries.py` automatically rejects non-ASCII tracked paths, any CJK characters inside `templates/vault/`, personal markers, and private domain paths | Signed off only via the user's slow channel and included in encrypted cold backups | Upgraded or swapped independently per client without ever losing personal principles |

## 7. Role Permission Matrix and Four-Way Content Boundaries

| Role | `00-principles/` | `01-memory/` | `02-spaces/` | When Encountering a New Rule or Habit |
| --- | --- | --- | --- | --- |
| Ordinary Agent (IDE agents, domain assistants, external CLIs) | Read-only (on demand) | Read-only + append-only capture | Read-only; fast channel writable strictly via controlled CLIs or skills | Never write directly to `00-principles/`. Explicit live preference -> fast channel; durable principle -> propose only |
| SecondBrain Engine (scheduled jobs, CLIs) | Read-only reference | Read-only | Incremental writes to its own modules; append-only writes to `02-spaces/safeguards/principle-promotion-queue.md` | Produce and deduplicate candidates; never modify `00-principles/` |
| Single Governance Entrypoint (the user, or an authorized steward after explicit diff approval) | Exclusive writer | Never rewrites history | Review, merge, consolidate, and clean up | Display full diff -> human confirmation -> write to disk -> record in `vault/evolution-log.md` |

Ordinary agents query SecondBrain only when a request involves the user's past conversations, prior decisions, personal principles, preferences, ongoing projects, or capture requests; purely general knowledge queries do not trigger SecondBrain lookups.

| Destination | What Belongs Here | What Does Not Belong Here |
| --- | --- | --- |
| `00-principles/` | Cross-tool, cross-cycle durable hard rules and master conflict-arbitration order | Transient tool choices, model version numbers, server inventories, temporary task routing |
| `02-spaces/state/live-preferences.md` | Active runtime preferences, tool/routing policies, collaboration habits (with effective dates, source, and change history) | Long-term constitutional baselines |
| `02-spaces/cognition/` | Falsifiable personal decision models (`formal/`) and unverified work-in-progress ideas (`hypothesis-pool.md`) | AI collaboration operational habits or safeguard checklists |
| `02-spaces/safeguards/` | Real deviations, repeated reminders, deterministic check tracking, and the promotion-candidate queue | Positive normative rules (unless unenforceable by script and explicitly approved by the user) |

## 8. Conflict Resolution and Fixed Read Order

- **Same-key conflict**: The latest timestamp wins; prior values, sources, and timestamps remain preserved in the change log for instant rollback.
- **Preferences vs. principles**: `00-principles/` is the hard floor and can never be overridden by live preferences; on non-baseline matters, the latest live preference supersedes older habits.
- **Fixed read order** (codified in `skills/secondbrain/SKILL.md` and `docs/USER_MANUAL.md`):
  1. `00-principles/` (`00-personal-principles.md`, `00-agent-rules.md`, `sub-principles/INDEX.md`) as the hard floor;
  2. `.runtime/state/live-brief.md` (or `live-preferences.md`) as the latest non-baseline overlay, combined with `.runtime/state/pinned-brief.md` (pinned cognition/assets and pending-review counts);
  3. The unified read plane (MCP `sb_brief`/`sb_recall`/`sb_preflight`/`sb_trace` or `lever_secondbrain.recall.cli`), hot memory card, daily digests, and `lever_secondbrain.state.cli query`, drilling down into `01-memory/` by coordinate whenever verbatim evidence is needed.

## 9. Shipped CLI and Scanner Contracts

### 9.1 `lever_secondbrain.state.cli pref`

| Command | Behavior |
| --- | --- |
| `pref set <key> "<value>" --source <agent> [--note <text>] [--dry-run] [--vault PATH]` | Writes or overwrites a key under an exclusive cross-platform file lock (`filelock.py`), appends timezone-aware timestamp, source, and previous value to the append-only history, and refreshes `.runtime/state/live-brief.md`; returns `unchanged` if the value is identical. |
| `pref get <key>` | Outputs the active value, timestamp, and source; exits non-zero if the key does not exist or is archived. |
| `pref list [--all]` | Outputs active preferences (`--all` includes archived keys). |
| `pref unset <key> --source <agent> [--dry-run]` | Marks the key archived and appends a history row; never deletes history. |
| `pref rollback <key> --source <agent> [--to <history-id>] [--dry-run]` | Restores the previous value or the value at a specific `history-id` and records it as a new history row. |
| `pref brief [--vault PATH]` | Compiles active preferences into the compact read-only single file `.runtime/state/live-brief.md`. |

### 9.2 Deterministic Nightly Promotion-Candidate Scanner (`lever_secondbrain.safeguards.cli promote-scan`)

- Incrementally scans recent `01-memory/` entries and live-preference change history by cursor; deduplicates against `00-principles/` (read-only) and the existing queue; appends `0..N` evidence-backed candidates (`pending|approved|rejected|archived`) to `02-spaces/safeguards/principle-promotion-queue.md`.
- Wired into `scripts/jobs/nightly.sh`, supports `--dry-run`, and never modifies `00-principles/`.

### 9.3 In-Place Relative Cognition Authority and Code-Level Write Lock

- **Five-state in-place lifecycle (`lever_secondbrain/knowledge/governance.py`)**: Formal cognition pages evolve in place under `02-spaces/cognition/formal/` across `auto`, `confirmed`, `verified`, `needs_review`, and `superseded` (legacy pages without the field are normalized to `auto`).
- **Code-level AI write lock**: AI extraction (`formal_add`/`promote`) is hardcoded to write `authority="auto"`; when AI `revise` targets a `confirmed`/`verified` page, it never edits the page in place, instead redacting and idempotently enqueueing the suggestion into `review-queue.md`; deletion is restricted strictly to the `authority == "auto"` allowlist.
- **Anti-false-kill exclusion ("block old evidence only; revive on new evidence")**: `feedback --kind reject_noise` blocks re-extraction only for previously seen evidence and allows revival when new evidence arrives on a newer date; `unexclude` provides one-command reversible undo; cross-module `pin`/`unpin` refreshes `.runtime/state/pinned-brief.md`.
- **MCP write boundary (`lever_secondbrain.mcp.server`)**: The `sb_capture` tool enforces at the code level that only two-way-door fast-channel writes (`kind="thought"|"pref"`) are permitted, hard-rejecting all one-way-door cognition authority changes and principle-layer writes.
