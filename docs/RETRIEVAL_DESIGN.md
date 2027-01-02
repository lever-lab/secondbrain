English | [简体中文](zh-CN/RETRIEVAL_DESIGN.md)

# Retrieval Layer and Unified Read Plane Design (`lever_secondbrain/query/` + `lever_secondbrain/state/` + `lever_secondbrain/recall/`)

> Defines the zero-dependency retrieval architecture over append-only `01-memory/`, rebuildable `.runtime/state/fts5.sqlite`, and the dedicated upper-space index `.runtime/state/upper_fts.sqlite`, along with the unified result contract and activation criteria for an optional derived vector layer (see [`INTERFACES.md`](INTERFACES.md) for the core interface overview).

## 1. Core Principle: Routing by Four Human Lookup Patterns

1. **Deterministic direct slice (zero search overhead)**: When platform, time window, `session`, or exact coordinate is known, call `lever_secondbrain.query.cli` directly:
   - `range --from "<YYYY-MM-DD HH:MM>" --to "<YYYY-MM-DD HH:MM>" [--source <platform>] [--role user,assistant] [--group-by-session]` (natively supports cross-midnight ranges; same-day shorthand `--date YYYY-MM-DD --from HH:MM --to HH:MM`; `--group-by-session` prevents concurrent windows from interleaving).
   - `session <session_id> --role user,assistant` (reconstructs a complete session across multiple days).
   - `sessions [--date YYYY-MM-DD] [--source <platform>]` (includes short `first_preview` and `last_preview` snippets to identify the target window at a glance).
   - `get "<rel_path>#<entry_id>"` (lossless verbatim retrieval by coordinate).
   - All date- and range-based reads prune by filename prefix `YYYY-MM-DD` first, avoiding full-disk scans of unrelated months.
2. **Local indexed full-text search (default)**: Query `.runtime/state/fts5.sqlite` via `python3 -m lever_secondbrain.state.cli query "<question>"` (or `search`) — pure Python standard-library SQLite FTS5, zero daemon services, millisecond latency.
3. **Paraphrased / fuzzy semantic lookup**: Handled by default through two-stage relaxed FTS5 combined with server-side batch synonym expansion, merge, and deduplication (`sb_recall(queries=[...])` / `lever_secondbrain.recall.cli recall --alt-query`), spanning both upper spaces and `01-memory/` in a single call. Hindsight and any future optional lightweight local vector index act strictly as rebuildable derived caches under `.runtime/state/`.
4. **Progress and cross-day continuity**: Route daily overviews directly through `sb_trace(mode="daily")` (never scan `02-spaces/state/daily/` on disk manually); it returns the daily digest plus post-cutoff incremental `01-memory/` entries when `cutoff < 23:55`, and automatically falls back to `live_fallback` (`day_hits` + `session_summary`) when today's digest is absent. Drill down into `01-memory/` by coordinate only when verbatim detail is needed.

## 2. FTS5 Schema v2 and Ranking Pipeline

- **Automatic Schema v2 upgrade**: `.runtime/state/fts5.sqlite` adds filterable `session` and second-precision `ts` columns; when an older v1 index is detected, `lever_secondbrain.state.cli index` rebuilds seamlessly.
- **Two-stage CJK/Chinese recall**:
  - **Stage 1 (`exact`)**: Exact contiguous CJK phrase matching plus all-term `AND` for highest precision.
  - **Stage 2 (`relaxed_2gram`)**: Triggered automatically when exact matches are insufficient; splits longer contiguous CJK terms into overlapping 2-grams for `OR` recall, filters low-relevance noise by term coverage, and ranks results below exact hits.
- **Dual-pool anti-starvation candidate selection and SNR-weighted ranking**: When no explicit `role` filter is provided, `lever_secondbrain/state/fts.py` fetches two candidate pools in parallel during both `exact` and `relaxed_2gram` stages — a **human-voice protected pool** (`role IN ('user', 'note')`) and a **global mixed pool** (all roles) — merges and deduplicates by `coordinate`, and then applies `ROLE_WEIGHTS` (`user` > `note` > `assistant` > `import` > `record`) plus gentle recency weighting. This prevents dozens of long AI responses from crowding short `user` quotes out of the candidate pool before weighting (zero schema change; explicit `role` filters continue using single-pool queries).
- **Adjacent context window**: Passing `--context N` attaches redacted short previews of neighboring turns from the same file (preferring the same `session`) in `context.before` / `context.after`, resolving cross-turn references in one step.
- **Concurrent write lock, atomic rebuild, filter versioning, and full-read-chain privacy guardrails**:
  - All writes in `lever_secondbrain/state/fts.py` are serialized via an exclusive cross-platform file lock (`lever_secondbrain/runtime/filelock.py`: POSIX `fcntl.flock` / Windows `LockFileEx`) on `.runtime/state/.fts5.lock`; `reset=True` builds into a sibling temporary database before atomically swapping via `os.replace()` and removing stale WAL/SHM sidecars; the `meta` table tracks both `schema_version` and `filter_version`, triggering an automatic rebuild whenever filtering rules upgrade.
  - `reader.py` (`Path.relative_to()`), `privacy.py` (`is_protected_path` + structured `has_stop_marker`), and `planes.load_suppressed_entries()` cover the entire read chain (`reader`, `fts`, `recall/service`, `views/builder`), enforcing code-level hard denials on protected directories, `ai-stop` / `禁止读取` files, and logically withdrawn `capture_suppressed_ids.txt` coordinates without breaking the `01-memory/` SHA-256 chain.
  - When `lever_secondbrain.state.cli query` matches active external assets, it attaches them in a companion `assets` field without ever polluting `fts5.sqlite`.

## 3. Unified Result Contract and Optional Vector Activation Signals

Regardless of whether the backend is `fts`, `hindsight`, `hybrid`, or a future pluggable local lightweight vector engine, callers receive the exact same result schema:

```json
{
  "coordinate": "dialogue/2026-12-27__agy.md#agy-...",
  "session": "774ee3ce-...",
  "date": "2026-12-27",
  "time": "01:16",
  "ts": "2026-12-27T01:16:04+08:00",
  "role": "user",
  "source": "agy",
  "stream": "dialogue",
  "entry_id": "agy-...",
  "score": 1.2345,
  "match_stage": "exact",
  "snippet": "...",
  "context": {"before": [], "after": []},
  "engine": "fts"
}
```

- **Zero wasted probes and end-to-end filter passthrough**: `lever_secondbrain.state.cli query`, `lever_secondbrain.recall.service.recall()`, `lever_secondbrain.recall.cli recall`, MCP `sb_recall` (stdio / `--remote` / Streamable HTTP `POST /mcp`), and HTTP `GET /v1/recall` uniformly pass through `role`, `source`, `date_from`, `date_to`, `stream`, and `context` (`0..3`, returning redacted `{before, after}`). Hindsight is strictly opt-in via `SB_HINDSIGHT_ENABLED=1` (disabled by default); filtered queries, exact/date/coordinate/ID lookups, and default environments without `SB_HINDSIGHT_ENABLED=1` route directly to local FTS5 without unnecessary network health probes.
- **Activation criteria and zero-redundancy observability for optional local vectors**: Do not force vector indexing at an arbitrary entry-count threshold; instead, reuse existing audit and review ledgers to gather objective evidence:
  - Passive signal: `lever_secondbrain.runtime.audit.summarize_access()` tracks `zero_hit_recalls` (covering `ok=True`, `hits == 0` invocations of `recall`/`sb_recall`/`query`/`search` across all modules) and surfaces it in `lever_secondbrain.runtime.health --recent-reads` (zero query-term persistence; does not affect health status).
  - Active signal: `lever_secondbrain/safeguards/store.py` includes `"recall_miss"` in `FAILURE_CLASSES`; when a genuine recall miss is confirmed (even multi-variant `queries` synonym expansion fails to retrieve a known historical quote), record it directly into the existing review ledger via `lever_secondbrain.safeguards.cli record --failure-class recall_miss`.
  - Enable a rebuildable local lightweight derived vector index under `.runtime/state/` only when at least one real-world signal materializes:
    1. Genuine recall misses occur frequently in daily use (evidenced by `zero_hit_recalls` trends and `recall_miss` entries in the review ledger);
    2. A direct human-facing natural-language search UI ships (without a strong agent assisting with query decomposition);
    3. Cross-domain, zero-lexical-overlap association between new thoughts and older cognition becomes a high-frequency core need.

## 4. Unified Read/Recall Plane (`lever_secondbrain/recall/`) and Dedicated Upper-Space Index

To close the structural gap where the write side covered all upper spaces while reads remained biased toward `01-memory/` — without touching or migrating `.runtime/state/fts5.sqlite` — `lever_secondbrain/recall/` provides the read-only unified agent facade backed by a dedicated lightweight upper-space index:

- **Dedicated lightweight upper-space index (`.runtime/state/upper_fts.sqlite`)**:
  - Pure Python standard-library SQLite FTS5 (`unicode61 remove_diacritics 0`), indexing 9 upper-space sources: `principles` (`00-principles/` and `sub-principles/`), `cognition` (formal cognition pages), `hypothesis` (hypothesis pool), `safeguards` (safeguard checklist + review ledger), `knowledge` (domain knowledge notes, skipping `_categories.md` / `INDEX.md`), `assets` (active `working`/`evergreen` registry metadata only — never reading external asset bodies out of bounds), `timeline` (event index, hot memory card, milestones, and yearly timelines), `leverage` (leverage and outputs), and `live_notes` (active `02-spaces/state/live-notes/` mirror, strictly excluding `_archived/`, protected paths, and `ai-stop`).
  - Serialized under `.runtime/locks/upper_fts.lock`, built in a sibling temporary database (`journal_mode=DELETE`, `chmod 0o600`), atomically swapped via `os.replace()`, and wired into `scripts/jobs/nightly.sh` as the `upper-index` step.
  - **Privacy and authority hard red lines**: Every file passes `privacy.is_protected_path`, directory containment checks, and structured `has_stop_marker` hard denial first; titles, summaries, bodies, and CJK-tokenized `search_text` are fully passed through `privacy.redact`; `cognition` pages with `authority == "superseded"` and retired/superseded assets are strictly excluded and never indexed or recalled.
  - **Zero-failure read-only sandbox fallback**: Queries open `upper_fts.sqlite` via read-only URI (`mode=ro`) first; when the index has not been built yet or is unreadable inside a `0555`/`0444` read-only sandbox, it transparently builds and queries an in-memory SQLite `:memory:` FTS5 index with zero disk writes.
- **Strictly partitioned, authority-ranked unified read primitives (`lever_secondbrain.recall.cli`)**:
  - `brief`: Returns a compact capability one-liner (`one_liner`), active preferences (preferring `.runtime/state/live-brief.md`, falling back to live reads), and pinned brief (preferring `.runtime/state/pinned-brief.md`, falling back to live aggregation), with optional `--domain` / `--topic` snippets across principles, cognition, safeguards, and hot memory.
  <!-- quota-ok: physical per-request multi-query fan-out cap and adjacent turn context window bound -->
  - `recall`: Returns strictly partitioned `sections` in fixed order (`principles`, `cognition`, `hypotheses`, `safeguards`, `knowledge_and_assets`, `timeline`, `leverage`, `live_notes`, `memory_evidence`), omitting empty sections and never blending `01-memory/` and `02-spaces/` into a single flat Top-K. Within `cognition`, results are strictly ordered by authority (`verified > confirmed > pinned boost > auto > needs_review`, with BM25 and update time as tie-breakers). If `fts5.sqlite` is not built yet, it gracefully marks `memory_status = "memory_index_missing"` without blocking upper-space recall. Phase 9E adds batch synonym expansion `queries` (order-preserving deduplicated merge with `query`, hard cap `MAX_RECALL_QUERIES = 6`) and full optional `01-memory/` filters (`role`/`source`/`date_from`/`date_to`/`stream`/`context` `0..3`): upper spaces deduplicate by `(layer, path)` over a single read-only connection (including `:memory:` fallback) while strictly preserving `_layer_sort_key` ordering, lower memory retains the best `(exact_priority, score)` per `coordinate`, the entire invocation writes a single privacy-safe metadata audit record, and synonym-expansion plus `role="user"` anti-dilution guidance is embedded directly in the MCP `sb_recall` tool description.
  - `preflight`: Pre-action pitfall check focused on `safeguards` (`checklist_hits`, `ledger_hits`) and `principles` (`principle_hits`), explicitly returning `total_hits = 0` when nothing matches.
  - `trace`: Unified exact traceback router supporting `session`, `range`, `date`, `daily`, `get` (preserving verbatim `coordinate`), and `timeline`. `mode="daily"` combines the daily digest with post-cutoff `01-memory` deltas (`include_delta=True`) and falls back cleanly to `live_fallback` when today's digest does not exist yet; `mode="date"` and `mode="range"` enforce bounded response limits (`50` default / `500` max, <!-- quota-ok: physical MCP/HTTP tool-response payload safety cap preventing context overflow --> `group_by_session`, and compact `session_summary` on truncation).
  - **Write-hard / read-resilient `views/builder.py`:** Outbound digest generation retries transient `429`/`5xx`/network errors, redacts secrets before slicing HTTP error snippets, validates every backticked coordinate against `memory_dir` before writing (stripping hallucinated placeholders), and enforces `PlanePolicy` (`immutable` write refusal + derived-marker verification before overwriting `curated` files).
  - `manifest`: Millisecond, purely read-only dynamic capability catalog (`streams`, `spaces`, `indexes`, and compact `one_liner`) that dynamically reflects newly added DIY `streams.toml` streams and non-empty domain knowledge categories without leaking absolute paths or credentials.
  - Every read primitive records privacy-safe metadata via `lever_secondbrain.runtime.audit.record_access(root, module="recall", ...)` and never persists raw query strings, target strings, or coordinates.
