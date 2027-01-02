English | [简体中文](zh-CN/INTERFACES.md)

# Core Interface Map

Machine-readable source of truth: [`lever_secondbrain/runtime/contracts.py`](../lever_secondbrain/runtime/contracts.py).
Verified against live CLI modules, subcommands, and skills by the contract drift test in `lever_secondbrain/tests/test_contracts_and_health.py`.
Runtime prerequisite: Python 3.9+ standard library only (`lever_secondbrain/runtime/toml_compat.py` uses `tomllib` on Python 3.11+ with a stdlib fallback on Python 3.9/3.10).

## Six Core Pipelines

| Pipeline | Primary CLI | Subcommands | Extra CLIs | Skills | Execution Modes |
| --- | --- | --- | --- | --- | --- |
| `store` | `lever_secondbrain.state.cli` | `index`, `search`, `query`, `sync-hindsight`, `recall`, `status`, `pref`, `live-notes` | `lever_secondbrain.views.cli` (`build`, `timeline`, `rollup-milestones`, `promote`, `init-curated-git`), `lever_secondbrain.assets.cli` (`mounts`, `register`, `list`, `search`, `resolve`, `promote`, `retire`, `pin`, `unpin`, `check`, `gc-plan`), `lever_secondbrain.media.cli` (`resolve`, `list`, `check`), `lever_secondbrain.runtime.gc` (`run`, `status`, `checklist`, `rotate-logs`) | `skills/secondbrain/SKILL.md` | `deterministic`, `api` |
| `capture` | `lever_secondbrain.capture.cli` | `list`, `run`, `tick`, `discover`, `append`, `ingest-jsonl`, `check-adapter` | `lever_secondbrain.capture.sync` (`emit`, `ingest`, `flush`) | `skills/secondbrain-memory/SKILL.md` | `deterministic` |
| `query` | `lever_secondbrain.query.cli` | `date`, `range`, `search`, `get`, `session`, `sessions` | `lever_secondbrain.recall.cli` (`brief`, `recall`, `preflight`, `trace`, `manifest`, `index`), `lever_secondbrain.mcp.server` (stdio MCP) | `skills/secondbrain-memory/SKILL.md` | `deterministic` |
| `cognition` | `lever_secondbrain.knowledge.cli` | `init`, `capture`, `capture-scan`, `extract`, `prepare`, `apply`, `remove`, `consolidate`, `confirm`, `supersede`, `feedback`, `unexclude`, `pin`, `unpin`, `list`, `brief`, `status` | — | `skills/cognition-extract/SKILL.md` | `deterministic`, `api`, `agent-hosted` |
| `safeguards` | `lever_secondbrain.safeguards.cli` | `init`, `record`, `close`, `checklist-add`, `checklist-remove`, `audit`, `daily-review`, `monthly-audit`, `promote-scan`, `integrity`, `status` | `lever_secondbrain.runtime.planes` (`status`, `classify`, `suppress`, `unsuppress`), `lever_secondbrain.runtime.seal` (`status`, `seal`, `unseal`, `extract-out`, `redact`) | — | `deterministic`, `api` |
| `backup` | `lever_secondbrain.backup.cli` | `run`, `snapshot`, `sync`, `verify`, `status` | — | — | `deterministic` |

## Core Memory Streams & Capture Source-Kind Protocol

Declared in [`lever_secondbrain/runtime/contracts.py`](../lever_secondbrain/runtime/contracts.py) and [`lever_secondbrain/paths.toml`](../lever_secondbrain/paths.toml):

- **4 core built-in streams (`CORE_MEMORY_STREAMS`)**: `dialogue` (`dialogue/`), `note` (`notes/`, default role `note`), `writing` (`writings/`, default role `note`), and `reference` (`references/`, default role `import`). Former `[substores]` are consolidated into `[streams]`. On-demand objective streams (for example health, device, schedule, finance snapshots) are declared in local `vault/01-memory/streams.toml` with optional `default_role`.
- **4 capture source kinds (`CAPTURE_SOURCE_KINDS` in `lever_secondbrain/capture/adapters/base.py`)**:
  - `stream`: append-only log sources using file/byte-offset incremental cursors (default for all dialogue adapters in `lever_secondbrain/capture/registry.py`).
  - `snapshot_diff`: editable note stores that append snapshots only when content hashes change.
  - `batch_import`: historical batch importers preserving original creation timestamps and separating authored notes (`note`) from clippings (`import`).
  - `summary_pointer`: aggregated objective summaries (`record`) and `media://` or structured-ledger text pointers.
- **Registry, `local:<slug>` plugins & `tick` overrides**: `lever_secondbrain.capture.registry` ships 12 built-in adapters (including all 6 Tier-1 hosts: `claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`) plus zero-core-edit local plugin loading via `local:<slug>` from `.runtime/adapters/<slug>.py` (strict slug regex + `resolve().relative_to()` anti-traversal guard; auto-wraps minimal `CaptureAdapter.iter_entries()` plugins). `lever_secondbrain.capture.registry.list_adapters()` reports each adapter's `source_kind` (`--include-local` includes local plugins). Each `[[source]]` block in `.runtime/capture_sources.toml` (and `lever_secondbrain.capture.cli run`) supports optional `stream`, `default_role`, `stale_after_hours`, and `interval_seconds` (healthy sources inside their interval return `status = "skipped_interval"` without resetting error probes; `--no-cursor` bypasses the interval check). `lever_secondbrain.capture.cli tick --with-index [--since-days N]` runs incremental `lever_secondbrain.state.fts.index_memory()` automatically whenever `written > 0` or the FTS5 DB does not yet exist (attaching the summary under `report["fts_index"]`) and supports optional `--since-days N` filtering for gradual initial hydration of large local histories.
- **Three-tier DIY capture CLI & contract verifier** (full spec: [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md), scaffolds: [`../templates/diy/README.md`](../templates/diy/README.md)):
  - Tier 1 (`lever_secondbrain.capture.cli append`): single-entry write via `--stream`, `--source`, `--role`, `--time`, `--id`, `--origin`, `--session`, `--machine`, `--file` / text / `stdin`, `--dry-run`, `--json` (hard-denies `ai-stop` / protected `--file` paths).
  - Tier 2 (`lever_secondbrain.capture.cli ingest-jsonl`): cross-language `sb-entry-v1` JSONL batch ingest via `--file` / `stdin`, `--stream`, `--default-role`, `--source`, `--machine`, `--dry-run`, `--json` (skips and counts `ai-stop` rows under `skipped_stop_marker`).
  - Tier 3 (`local:<slug>` + `lever_secondbrain.capture.cli check-adapter <adapter> --sample <path> [--stream S] [--json]`): isolated disposable-sandbox contract verifier checking format/validation, rerun idempotency, `ai-stop` + protected-path zero leakage in `reader` and FTS5, and timezone-aware `ts` + coordinate roundtrip (exit `0` PASS / `1` FAIL).
- **`apple_notes` (`snapshot_diff` & `sink="live_notes"`) CLI & config flags**: `lever_secondbrain.capture.cli run apple_notes --src apple-notes://local|<fixture>` accepts `--sink local|outbox|remote|live_notes`, `--exclude-folder NAME` (repeatable), `--include-folder NAME` (repeatable), `--since-days N`, and `--osascript-timeout SECONDS` (default `60`). The corresponding `[[source]]` keys in `.runtime/capture_sources.toml` are `sink`, `exclude_folders`, `include_folders`, `since_days`, `osascript_timeout`, `interval_seconds`, plus optional `freeze_folders` and `freeze_stream` (default `"writing"`) when `sink = "live_notes"`. When `sink = "local"`, snapshot state is stored under `.runtime/cursors/apple_notes_snapshots.json` (namespaced per source); when `sink = "live_notes"`, notes mirror 1-to-1 into `vault/02-spaces/state/live-notes/` (localized: `活备忘录/`) without writing `01-memory/` unless a folder matches `freeze_folders`.
- **`markdown_archive` (`batch_import`) CLI & rules contract**: `lever_secondbrain.capture.cli run markdown_archive --src <dir_or_file>` accepts `--rules PATH` (optional local TOML routing/filtering rules; template: [`../templates/runtime/markdown_archive_rules.example.toml`](../templates/runtime/markdown_archive_rules.example.toml)), `--media-mount NAME` (companion audio `media://` pointers), and `--report-json PATH` (atomic `0o600` preview/import JSON report with zero sensitive values). Enforces non-disableable privacy and protected-zone gates (symlink-escape, protected paths, `.secondbrainignore`, `metadata/sensitive-skip-manifest.json` never opened on path hits, frontmatter sensitive flags, `ai-stop`, and `PII_PATTERNS` with mandatory `secret`), real creation-date resolution (preferring an earlier title/filename date over bulk-migration `created_at` and skipping undated files by default), exact-content deduplication, and `entry_id` idempotency without reading or writing `capture_cursor.json`. `lever_secondbrain.capture.cli tick` explicitly rejects `source_kind == "batch_import"` adapters.

## Periodic Job Contracts & Alias Resolution

`lever_secondbrain.runtime.health` checks every periodic job **that has run before** against its staleness window (fresh or empty vaults with no job history keep `status == "ok"`). When a job records split aliases (scheduler wrapper key vs internal engine key), health picks the latest timestamp across all registered keys. Any job reporting `details.entries_dropped > 0` escalates health to `degraded`.

| Job Name | Pipeline | Registered Task Keys | Staleness Window (hours) | Modes |
| --- | --- | --- | --- | --- |
| `capture-scan` | `cognition` | `capture-scan` | `36` | `deterministic` |
| `daily-digest` | `store` | `daily-digest` | `36` | `api` |
| `daily-review` | `safeguards` | `daily-review` | `36` | `deterministic` |
| `promote-scan` | `safeguards` | `promote-scan` | `36` | `deterministic` |
| `fts-index` | `store` | `fts-index` | `36` | `deterministic` |
| `upper-index` | `store` | `upper-index` | `36` | `deterministic` |
| `integrity-check` | `safeguards` | `integrity-check` | `36` | `deterministic` |
| `backup` | `backup` | `backup` | `36` | `deterministic` |
| `cognition-extract` | `cognition` | `knowledge.extract`, `weekly-extract` | `240` | `api`, `agent-hosted` |
| `safeguards-audit` | `safeguards` | `safeguards.audit`, `monthly-audit` | `960` | `api` |
| `rollup-milestones` | `store` | `rollup-milestones` | `960` | `deterministic` |
| `assets-audit` | `store` | `assets-audit` | `960` | `deterministic` |
| `media-audit` | `store` | `media-audit` | `960` | `deterministic` |

`scripts/jobs/monthly.sh` chains `monthly-audit`, `rollup-milestones`, `assets-audit`, and `media-audit` through `scripts/run_locked_job.sh` (logging exit `3` attention reports from `monthly-audit`, `assets-audit`, and `media-audit` cleanly without failing the scheduler). `scripts/jobs/nightly.sh` conditionally runs `integrity-check` (`lever_secondbrain.safeguards.cli integrity checkpoint --json`) right after `upper-index` and before `backup` whenever `.runtime/state/memory_integrity.json` exists.

## Unified Read & Recall Plane (`lever_secondbrain.recall.cli`)

Read-only unified agent retrieval facade over `00-principles/`, `02-spaces/`, and `01-memory/`, backed by `.runtime/state/upper_fts.sqlite` (with automatic zero-write `:memory:` FTS5 fallback in read-only sandboxes):

```bash
python3 -m lever_secondbrain.recall.cli brief [--domain DOMAIN] [--topic TOPIC] [--text|--json] [--vault PATH]
python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers LAYERS] [--domain DOMAIN] \
    [--role ROLES] [--source SRC] [--from-date YYYY-MM-DD] [--to-date YYYY-MM-DD] \
    [--stream S] [--context N] [--limit-per-layer N] [--memory-limit N] \
    [--mode auto|fts|hindsight|hybrid] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli preflight TARGET [--limit N] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli trace --mode session|range|date|daily|get|timeline \
    [--session-id ID] [--from T1] [--to T2] [--date YYYY-MM-DD] [--year YYYY] \
    [--source SRC] [--role ROLES] [--stream S] [--group-by-session] [--no-delta] \
    [--coordinate COORD] [--domain TAG ...] [--level major|normal|all] [--with-metrics] [--limit N] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli manifest [--text|--json] [--vault PATH]
python3 -m lever_secondbrain.recall.cli index [--reset] [--dry-run] [--status] [--vault PATH] [--json]
```

- `brief`: outputs a compact startup orientation (`manifest_one_liner`, active preferences, pinned brief, plus optional `--domain`/`--topic` scoped principles/cognition/safeguards/hot-memory snippets); defaults to compact `--text` unless `--json` is passed.
<!-- quota-ok: physical per-request multi-query fan-out cap and adjacent turn context window bound -->
- `recall`: strictly partitioned `sections` (`principles`, `cognition`, `hypotheses`, `safeguards`, `knowledge_and_assets`, `timeline`, `leverage`, `live_notes`, `memory_evidence`), omitting empty sections, ordering `cognition` by `verified > confirmed > pinned boost > auto > needs_review`, excluding `superseded` pages, retired/superseded assets, and `_archived/` live notes, and returning `memory_status = "memory_index_missing"` gracefully when `fts5.sqlite` is absent. Supports optional `01-memory` filters (`role`, `source`, `date_from`/`--from-date`, `date_to`/`--to-date`, `stream`, `context` in `0..3` returning redacted `{before, after}`) and batch synonym variants (`queries`/`--alt-query`, `MAX_RECALL_QUERIES = 6` unique non-empty variants merged and deduplicated server-side while preserving `_layer_sort_key` authority order and best `(exact_priority, score)` per `coordinate`). When no explicit `role` filter is given, `lever_secondbrain/state/fts.py` performs dual-pool candidate fetches (`role IN ('user', 'note')` protected pool + global mixed pool) in both `exact` and `relaxed_2gram` stages so long AI replies never starve short user quotes before weighting.
- `preflight`: pre-action check returning `checklist_hits`, `ledger_hits`, `principle_hits`, and `total_hits`.
<!-- quota-ok: physical MCP/HTTP tool-response payload safety cap preventing client truncation loops -->
- `trace`: unified exact traceback delegating to `lever_secondbrain.query.reader` and `lever_secondbrain.views.timeline`, preserving verbatim `coordinate` values and filtering suppressed entries (`capture_suppressed_ids.txt`). Supports optional `--limit` / `limit`:
  - `mode="range"` and `mode="date"` default to `50` entries (`DEFAULT_RANGE_TRACE_LIMIT = 50`, `DEFAULT_DATE_TRACE_LIMIT = 50`), capped at `500` (`MAX_RANGE_TRACE_LIMIT = 500`, `MAX_DATE_TRACE_LIMIT = 500`), support `group_by_session` (`grouped: True/False`), and return `total_matched`, `truncated`, compact body-free `session_summary`, and a narrowing `hint` when truncated (`recall_audit.jsonl` marks `fallback="truncated"`).
  - `mode="daily"` resolves the daily digest (honoring localized dirs, `is_protected_path`, and `has_stop_marker`) plus post-cutoff incremental `01-memory` entries (`include_delta=True` / `--no-delta` to omit): returns `status="live_fallback"` (`fallback="daily_digest_missing"`, bounded `entries` + `session_summary`) when absent, `status="partial_with_delta"` when `cutoff < "23:55"` or post-cutoff entries exist, or `status="complete"` when covered through end of day.
- `manifest`: purely read-only capability inventory (`streams`, `spaces`, `indexes`, `one_liner`) without leaking private paths or tokens.
- `index`: atomically builds `.runtime/state/upper_fts.sqlite` (`chmod 0o600`, locked via `.runtime/locks/upper_fts.lock`), scheduled nightly as `upper-index` in `scripts/jobs/nightly.sh` and summarized read-only under `upper_index` in `lever_secondbrain.runtime.health`.

## Pure-Stdlib Stdio MCP Server, Remote Recall HTTP API & Read-Only `SessionStart` Hook

- **Stdio MCP Server (`lever_secondbrain.mcp.server`, local & `--remote` HTTPS/HTTP proxy)**:
  ```bash
  # Local mode
  python3 -m lever_secondbrain.mcp.server [--root PATH] [--vault PATH] [--caller LABEL]

  # Remote proxy mode (pure stdlib urllib; resolves hub_url/tokens via CLI > env > .runtime/hub.toml)
  python3 -m lever_secondbrain.mcp.server --remote [--hub-url URL] [--timeout SECONDS] \
      [--allow-insecure-http] [--root PATH] [--caller LABEL]
  ```
  - Newline-delimited JSON-RPC 2.0 over stdio (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`; standard error codes `-32700`, `-32600`, `-32601`, `-32602`). `stdout` carries exclusively JSON-RPC frames; diagnostics go to `stderr`; tool exceptions return MCP `isError: true` with `privacy.redact()` (and active token) sanitization and never crash the server loop.
  - Exposes 5 semantic tools directly over `lever_secondbrain.recall.service`, `lever_secondbrain.knowledge.store.capture_thought`, and `lever_secondbrain.state.prefs.set_pref`: `sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace` (all read-only), and `sb_capture` (two-way-door fast-channel `kind="thought"|"pref"` only; hard-rejects all other kinds and one-way-door operations).
  - **Remote proxy transport & token guardrails**: passing `--hub-url` implies `--remote`; missing `hub_url` exits with code `2`. Plaintext `http://` to non-loopback hosts is refused by default (requires `--allow-insecure-http` or `SECONDBRAIN_ALLOW_INSECURE_HTTP=1`); HTTP redirects are refused so Bearer tokens never leak across hops. Local parameter validation (`-32602`) runs before any network call; read tools send only `read_token` (`Authorization: Bearer ...` + `X-SecondBrain-Caller`), while `sb_capture` sends only `ingest_token` (a read-only edge without `ingest_token` returns MCP `isError: true` locally without ever sending `read_token` to `/v1/capture`). Remote mode requires no local `vault/` and skips local audit writes when `.runtime/` does not exist.
  - Records one privacy-safe metadata entry per `tools/call` under `module="mcp"` in `.runtime/logs/recall_audit.jsonl` (suppressing duplicate underlying `recall.*` audit rows via `record_audit=False`).
- **Remote Recall, Fast-Channel & Stateless MCP Streamable HTTP API (`lever_secondbrain.query.server`)**:
  - Preserves all legacy endpoints (`/health`, `/v1/query`, `/v1/session/<id>`, `/v1/sessions`, `/v1/entry`, `POST /v1/ingest`) and exposes both the 5 REST semantic endpoints and stateless **MCP Streamable HTTP (`POST /mcp`)** on the same hub server with zero duplicated business logic:
    - Read-only REST (`read_token` Bearer auth required; `401` on missing/wrong/ingest token; every route including `GET /health` blocks any `Origin` header with `403 forbidden_origin` + `Cache-Control: no-store`): `GET /v1/brief?domain=&topic=&format=text|json`, `GET /v1/recall?q=&queries=&layers=&domain=&role=&source=&date_from=&date_to=&stream=&context=&limit_per_layer=&memory_limit=&mode=` (supports repeated `q`/`queries`, returning `400` on invalid dates, out-of-range `context`, or exceeding `MAX_RECALL_QUERIES = 6`; caps `limit_per_layer` at `MAX_RECALL_LIMIT_PER_LAYER = 50` and `memory_limit` at `MAX_RECALL_MEMORY_LIMIT = 100`), `GET /v1/preflight?target=&limit=` (caps `limit` at `MAX_PREFLIGHT_LIMIT = 50`), `GET /v1/trace?mode=&session_id=&start=&end=&date=&coordinate=&level=&limit=&source=&stream=` (also supports `role`, `group_by_session`, `include_delta`, `date_from`, `date_to`, `year`, `domain`, `with_metrics`), and `GET /v1/query` (caps `limit` at `MAX_QUERY_LIMIT = 500`).
    - Controlled fast-channel REST write (`--enable-ingest` required, otherwise `405 read_only`; distinct `ingest_token` required, `read_token` returns `401`; body limit `MAX_CAPTURE_BYTES = 256 * 1024` returning `413`): `POST /v1/capture` accepting strictly `kind="thought"` (`text`/`coordinate`, `tags`, `source`, `dry_run`) or `kind="pref"` (`key`, `value`, `note`, `source`, `dry_run`).
    - **Stateless MCP Streamable HTTP (`POST /mcp`)**: routed ahead of `if not enable_ingest:` so default read-only hubs serve the 4 read-only MCP tools while blocking `sb_capture`. Delegates directly to `SecondBrainMCPServer(..., audit_module="mcp_http", allow_capture=..., relativize_paths=True)`:
      - **Origin & auth guardrails**: any non-empty `Origin` header returns `403 {"error": "forbidden_origin"}` (DNS Rebinding protection); `Authorization: Bearer <read_token>` is required (`401` on missing/wrong/ingest token); `sb_capture` write access (`allow_capture=True`) is granted only when `--enable-ingest` is enabled AND `X-SecondBrain-Ingest-Token` matches `ingest_token` via `hmac.compare_digest` (or loopback `--allow-unauthenticated` with no `ingest_token`), otherwise `sb_capture` returns sanitized MCP `isError: true` after standard `-32602` parameter validation.
      - **HTTP status & payload contract**: `GET` / `DELETE` / `PUT` / `PATCH /mcp` return `405` + `Allow: POST` (after `Origin` and read-auth checks); empty/non-positive `Content-Length` returns `400 {"error": "empty body"}`; body exceeding `MAX_MCP_BYTES = 256 * 1024` returns `413`; malformed UTF-8/JSON returns `400` with JSON-RPC `-32700`; non-object JSON returns `400` with JSON-RPC `-32600`; JSON-RPC notifications (`notifications/initialized`) return `202 Accepted` (`Content-Length: 0`, `Cache-Control: no-store`); JSON-RPC responses return `200 OK` (`Content-Type: application/json; charset=utf-8`, `Cache-Control: no-store`); returned local `sb_capture` paths are relativized to the repo root.
      - **Observability**: each `tools/call` records strictly one privacy-safe metadata entry with `module="mcp_http"` in `.runtime/logs/recall_audit.jsonl`, and `stderr` logs only `POST /mcp <status>` with zero payload/token leakage.
  - Validation errors return redacted `400`; unexpected errors return `500 {"error": "internal_server_error"}` with zero stack/token leakage. HTTP access logs on `stderr` log only the HTTP method, query-free path, and status code (stripping `?query` strings, `#fragments`, secrets, and PII). Each authorized `/v1/*` semantic call appends one metadata-only `module="http_api"` record to `.runtime/logs/recall_audit.jsonl` with `X-SecondBrain-Caller` sanitized against `[A-Za-z0-9._-]{1,32}`.
- **Read-Only `SessionStart` Hook (`lever_secondbrain.runtime.hook` / `secondbrain hook` / `scripts/hook_session_start.py`)**:
  ```bash
  python3 -m lever_secondbrain.runtime.hook [--root PATH] [--vault PATH] [--require-mount PATH] [--format plain|json|agy]
  python3 scripts/hook_session_start.py [--root PATH] [--vault PATH] [--require-mount PATH] [--format plain|json]
  ```
  - Strictly read-only (zero disk writes, `record_audit=False`), emitting only the 3-item startup whitelist (`[Manifest]` one-liner + `[Live Preferences]` + `[Pinned]`, bounded to the prompt-cache budget) in `plain`, generic `json` (`{"additionalContext": "..."}`), or native AGY `agy` (`{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`) format.
  - Exits `0` silently (`""` or `{}`) whenever `--require-mount`, `--root`, or `vault/` is missing, unmounted, or raises any `OSError`/exception, and operates cleanly on `0555` read-only directories.
- **Zero-Dependency Plugin, Relay & Signpost Templates (`templates/plugins/`, `templates/relay/`, `templates/windows/`)**: self-contained `agy-secondbrain/` bundle (`plugin.json`, `mcp_config.json`, `hooks.json`, `README.md`), multi-host `host-mcp-examples.json` (covering `dsh`, `codex`, `claude_code`, `cursor`, `workbuddy`, `qwen`, plus `mcp_over_ssh`, `mcp_remote_https`, `mcp_streamable_http_readonly`, and `mcp_streamable_http_readwrite`), minimal self-hosted relay configs under `templates/relay/` (`frps.example.toml`, `frpc.example.toml`, `Caddyfile.example`, `nginx-secondbrain.example.conf`), windowless Windows Task Scheduler templates under `templates/windows/` (`register_capture_task.ps1`, `unregister_capture_task.ps1`), and single-sentence `signpost-rule.md` / `signpost-rule.zh-CN.md` using `<SECONDBRAIN_REPO>` / `hub.example.invalid` placeholders.

## Multi-Scale Personal Timeline (`lever_secondbrain.views.cli`)

`lever_secondbrain.views.cli build --date YYYY-MM-DD` updates derived daily views and idempotently upserts that day's timeline events into `<state>/timeline/<YYYY>.md` (localized: `时间轴/<YYYY>.md`). Two deterministic subcommands require zero LLM calls:

```bash
python3 -m lever_secondbrain.views.cli timeline [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--year YYYY] \
    [--domain TAG ...] [--level major|normal|all] [--with-metrics] [--lang zh|en] [--vault PATH] [--json]
python3 -m lever_secondbrain.views.cli rollup-milestones [--vault PATH] [--lang zh|en] [--dry-run] [--json]
```

- `timeline`: queries yearly timeline files by date range, year, domain tag(s), and level (`major`/`normal`/`all`), optionally overlaying co-axial `01-memory/` `role=record` objective metrics (`--with-metrics`).
- `rollup-milestones`: deterministically folds all `[major]` (`[重要]`) events across yearly files into `timeline/milestones.md` (`时间轴/大事记.md`).

## External AI Production Assets (`lever_secondbrain.assets.cli`)

Configured per-machine via gitignored `.runtime/assets_mounts.toml` (template: [`../templates/runtime/assets_mounts.example.toml`](../templates/runtime/assets_mounts.example.toml)); pointer registry lives at `vault/02-spaces/assets/asset-registry.md` (localized: `资产与资料/资产总清单.md`).

```bash
python3 -m lever_secondbrain.assets.cli mounts {list,check} [--json]
python3 -m lever_secondbrain.assets.cli register (--file PATH | --uri asset://...) --title T --category C \
    [--mount library] [--status working|evergreen] [--origin O] [--coord C] [--topics TAGS] \
    [--summary S] [--replaces ID] [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli list [--status working|evergreen|superseded|retired] [--category C] [--pinned] [--include-retired] [--json]
python3 -m lever_secondbrain.assets.cli search QUERY [--include-retired] [--limit N] [--json]
python3 -m lever_secondbrain.assets.cli resolve ID_OR_URI [--json]
python3 -m lever_secondbrain.assets.cli promote ID --to evergreen|working [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli retire ID [--reason R] [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli pin ID [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli unpin ID [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli check [--json]      # exit 0 when quiet, exit 3 when attention signals exist
python3 -m lever_secondbrain.assets.cli gc-plan [--json]    # strictly read-only inventory of managed _trash/
```

- Active registered assets are also surfaced automatically under the companion `assets` field of `lever_secondbrain.state.cli query` whenever matches exist, without adding external asset rows to FTS5.
- Pinned assets (`pin`/`unpin`, persisted in `sb-assets-meta` and shown as `pinned=true` in the Governance column) rank first within the same status in `list` and `search`, cannot be pinned while `retired` or `superseded` (automatically cleared on `retire` or `--replaces`), and sync automatically to `.runtime/state/pinned-brief.md`.

## Personal Cognition Extraction & Consolidation Contract

### Read-Time Input Projection & Attribution Gate

All read-time adaptations stay strictly inside `lever_secondbrain/knowledge/` and never mutate `01-memory/`:

<!-- quota-ok: physical per-entry projection window and adjacent context snippet bounds -->
- **Two-track input projection**: `user` and `note` entries form the primary track (`MAX_ENTRY_CHARS = 2000`); an `assistant` turn immediately preceding a primary turn is included only as a short context attachment relabeled `assistant_context` (`MAX_ASSISTANT_CONTEXT_CHARS = 400`). Both `import` (external clippings/references) and `record` (process/objective logs) are excluded by default.
- **Code-enforced attribution gate**: `extract` and `apply` deterministically verify that every `formal_add`, `hypothesis_add`, `promote`, and `revise` payload cites a verified `user` or `note` primary coordinate from `01-memory/`. Citations referencing only `assistant_context` are rejected at write time.
<!-- quota-ok: physical LLM prompt window character budget and compact catalog/recall slices -->
- **Budget-safe MAP / REDUCE scaling (`DEFAULT_MAX_CHUNK_CHARS = 60000`)**:
  - MAP prompts carry only exclusion feedback plus a compact formal catalog (`COMPACT_JUDGMENT_CHARS = 180`), keeping every chunk strictly inside the prompt budget even on large vaults.
  - REDUCE prompts carry the full compact index plus deterministic, budget-bounded Top-K full-text recall of the most relevant formal pages (`RECALLED_PAGE_BODY_CHARS = 4000`).
  - `prepare` automatically falls back from `single` to `map-reduce` whenever single-pass context would truncate, and exposes `context_stats` (`truncated`, `feedback_truncated`, `hypotheses_omitted`, `formal_omitted`) and `reduce_candidate_budget_chars` in `manifest.json`.
- **Atomic head + tail `revise` synchronization**: revising a formal cognition page updates its top-level core judgment (defaulting to `now`) and optional `premises` / `boundary` sections while appending a timestamped entry to the revision trail at the bottom, and merging `sources`, `topics`, and validated `related` cross-module pointers.

### Dual-Mode Execution (`extract` vs `prepare`/`apply`)

Personal Cognition extraction supports two execution modes that share identical zero-drop accounting (`entries_available`, `entries_used`, `entries_dropped == 0`), prompt builders, attribution/coordinate verification, privacy gates, deduplication, cursor keys (`<from>..<to>`), and `jobs_status.json` updates:

1. **Standalone API (`executor = "api"`)**:
   `python3 -m lever_secondbrain.knowledge.cli extract --from <YYYY-MM-DD> --to <YYYY-MM-DD> [--full-backfill]`
   Calls the `quality` tier from `.runtime/models.env` directly.
2. **Agent-Hosted Subscription (`executor = "agent-hosted"`)**:
   - `python3 -m lever_secondbrain.knowledge.cli prepare --from <YYYY-MM-DD> --to <YYYY-MM-DD> --out <external-tmp-dir> [--full-backfill]`
     Exports `manifest.json` (`period: {start, end}`, sorted `entries_coordinates`, SHA-256 `entries_fingerprint`, `entries_available/used/dropped`, `context_stats`, `reduce_candidate_budget_chars`, `max_assistant_context_chars`), `context.md`, sanitized `chunks/chunk-*.txt`, and official `prompts/{map,reduce,single}-*.txt` files (requires a new or empty directory outside tracked repository directories and `vault/`).
   - Host executes light-tier MAP passes over `manifest.prompts.map_users` + one strong-tier REDUCE pass (or single pass when `manifest.mode == "single"`), see [`../skills/cognition-extract/SKILL.md`](../skills/cognition-extract/SKILL.md).
   - `python3 -m lever_secondbrain.knowledge.cli apply --from <YYYY-MM-DD> --to <YYYY-MM-DD> --input <external-tmp-dir>/result.json [--manifest <path>] [--executor agent-hosted]`
     Verifies the snapshot against `manifest.json` (default: sibling of `--input`), enforces primary-source attribution, records `cursor_status = "partial"` when new primary entries arrived after `prepare` (`"done"` only when `entries_unprocessed == 0`), updates `cognition_extract_cursor.json`, and records `details.executor`, `details.entries_unprocessed`, and `details.entries_dropped` in `jobs_status.json`.

### Low-Frequency Horizontal Consolidation (`consolidate`) & Authority Governance (`lever_secondbrain/knowledge/governance.py`)

```bash
python3 -m lever_secondbrain.knowledge.cli consolidate [--write-moc] [--dry-run] [--json]
python3 -m lever_secondbrain.knowledge.cli confirm PAGE [--coord COORD] [--date YYYY-MM-DD] [--note TEXT] [--pin]
python3 -m lever_secondbrain.knowledge.cli supersede PAGE --by TARGET_PAGE --reason TEXT [--date YYYY-MM-DD]
python3 -m lever_secondbrain.knowledge.cli feedback TARGET --kind helpful|reject_noise|defer --reason TEXT [--coord COORD] [--date YYYY-MM-DD] [--pin]
python3 -m lever_secondbrain.knowledge.cli unexclude EXCL_ID [--reason TEXT]
python3 -m lever_secondbrain.knowledge.cli pin PAGE
python3 -m lever_secondbrain.knowledge.cli unpin PAGE
python3 -m lever_secondbrain.knowledge.cli list [--authority auto|confirmed|verified|needs_review|superseded] [--pinned] [--include-superseded]
python3 -m lever_secondbrain.knowledge.cli brief [--out PATH] [--dry-run]
```

- **Read-only authority-partitioned MOC view (`consolidate --write-moc`)**: generates or refreshes `topic-index.md` (`主题索引.md`) with four strict sections (Pinned, Confirmed & Verified, Auto-Extracted, collapsible Superseded) and explicit status badges (`[pin]`, `[verified]`, `[confirmed]`, `[needs_review]`, `[auto]`, `[superseded]`). Formal cognition pages are never edited; `detect_candidates()` skips `superseded` pages.
- **In-place authority states & code-enforced AI write lock**: formal pages evolve in place through `auto`, `confirmed`, `verified`, `needs_review`, and `superseded` (legacy pages normalize to `auto` with zero migration). AI `formal_add`/`promote` always writes `authority="auto"`; AI `revise` targeting `confirmed`/`verified` pages never touches the page and queues a redacted, deduplicated proposal in `review-queue.md` (`待复核建议.md`), returning `deferred_review` and `skipped` (`protected_confirmed_page_queued`); AI `revise` on `superseded` pages is skipped (`superseded_page`).
- **Structured feedback & anti-false-kill exclusions**: `confirm` deduplicates `(date, coord)` and auto-upgrades to `verified` across independent dates/coords; `helpful` never elevates `auto` (`suggest_confirm: true`); `reject_noise` refuses deleting `confirmed`/`verified` pages and writes `<!-- sb-c exclusion: {...} -->` blocks that block rehashing old excluded evidence (`excluded_old_evidence`) while allowing strictly newer-date evidence revival (`revived_from_exclusion`); `defer` marks formal pages `needs_review` in place; `unexclude` reversibly sets `active=False` while keeping audit history.
- **Read-only pinned projection (`brief`)**: compiles `.runtime/state/pinned-brief.md` aggregating pinned cognition pages, pinned external assets, `needs_review` pages, and pending `review-queue` proposals without modifying `vault/`. All governance writes use exclusive cross-platform file locking (`lever_secondbrain/runtime/filelock.py`) and `mkstemp`/`fsync`/`os.replace` atomic replacement.

## Shared Privacy, Protected-Zone & FTS5 Concurrency Contracts

- **Unified PII redaction & structural stop/protected-zone guardrails (`lever_secondbrain/runtime/privacy.py`)**:
  - Single source of truth for regex PII redaction, optional user-defined `.runtime/privacy_patterns.local.toml` custom domain patterns (`load_custom_pii_rules`, `all_pii_patterns`, fail-closed on malformed TOML/regex; template at `templates/runtime/privacy_patterns.example.toml`), and local `.runtime/personal-markers.txt` scrubbing (`redact`, `sensitive_kinds`, `personal_markers`), shared by `lever_secondbrain/views/builder.py`, `lever_secondbrain/knowledge/store.py`, `lever_secondbrain/safeguards/audit.py`, `lever_secondbrain/assets/registry.py`, and `lever_secondbrain/capture/adapters/platforms/markdown_archive.py`. `views/builder.py` redacts before truncation across all outbound prompt fields (entries, fact files, existing views) while preserving exact coordinate anchors.
  - Structural `has_stop_marker()` matches explicit YAML/frontmatter keys (`ai-stop: true`), tag lists, and standalone stop marker lines (`ai-stop` / `禁止读取`) without triggering false positives on normal prose, inline code, or substrings.
  - Symlink- and traversal-safe `is_protected_path(path, base=None)` checks both unexpanded lexical segments and resolved symlink targets (ignoring ancestor segments above `base` and avoiding double-joining relative paths already under a relative `base`). Enforced together with `Path.relative_to()` containment in `lever_secondbrain/query/reader.py` across `iter_memory_files`, `get_by_coordinate`, `fts.py`, `views/builder.py`, `knowledge/extract.py`, and `safeguards/audit.py`.
- **FTS5 concurrency lock, atomic `reset` rebuild & `filter_version` (`lever_secondbrain/state/fts.py`)**:
  - Serializes index writes through an exclusive cross-platform file lock (`lever_secondbrain/runtime/filelock.py`) at `.runtime/state/.fts5.lock` (never created on `--dry-run`).
  - `reset=True` builds into a sibling temporary database and swaps atomically via `os.replace()` (cleaning up temporary files and stale WAL/SHM sidecars), so an interrupted rebuild never corrupts or wipes the existing live index.
  - Tracks `meta.filter_version` alongside `meta.schema_version` and automatically upgrades/rebuilds when privacy or noise filtering rules advance.

## In-Place Live Notes Mirror (`lever_secondbrain.state.cli live-notes`)

Mutable notes mirrored via `sink="live_notes"` live in `vault/02-spaces/state/live-notes/` (localized: `活备忘录/`, configurable via `text.live_notes`) as `<source>__<id_hash>.md` with `schema: sb-live-note-v1` frontmatter under `.runtime/locks/live_notes.lock`:

```bash
python3 -m lever_secondbrain.state.cli live-notes list [--all] [--folder PREFIX] [--source SRC] [--vault PATH] [--json]
python3 -m lever_secondbrain.state.cli live-notes status [--vault PATH] [--json]
python3 -m lever_secondbrain.state.cli live-notes freeze NOTE_REF [--stream writing|note] [--dry-run] [--vault PATH] [--json]
```

- Clean full syncs never physically delete disappeared upstream notes; they atomically move them to `_archived/` (`status: archived`, auto-restored if they reappear).
- One-way freezing (`freeze_folders` during sync or explicit `live-notes freeze`) appends deterministically to `01-memory/` via `writer.append_entry()` + `validator.validate_file()` (`entry_id = frozen-<source>-<id_hash>-<content_sha256[:12]>`) and records `frozen_coord` in frontmatter so re-runs are strictly idempotent. Active live notes are indexed as the `live_notes` layer in `upper_fts.sqlite` and counted in `lever_secondbrain.recall.cli manifest`.

## 01-Memory Plaintext Integrity Chain (`lever_secondbrain.safeguards.cli integrity`)

Pure-stdlib append-only prefix SHA-256 tamper-detection chain (`lever_secondbrain/safeguards/integrity.py`), strictly scoped to plain `.md` files under `vault/01-memory/` (skipping protected paths and symlinks escaping `memory_dir`; never modifying `01-memory/`; never hashing `02-spaces/`, `live-notes/`, or external `media://` binaries):

```bash
python3 -m lever_secondbrain.safeguards.cli integrity init [--force] [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity verify [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity checkpoint [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity reseal --path REL_MD [--path REL_MD ...] --reason TEXT [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity status [--json]
```

- **External `0o600` state files** (locked via `.runtime/locks/integrity.lock` only on mutating commands): `.runtime/state/memory_integrity.json` (`schema_version=1`, `chain_seq`, `chain_hash`, `snapshot_root`, per-file `checked_bytes` / `prefix_sha256` / `full_sha256` / `sealed_at`) and append-only `.runtime/state/integrity_chain.jsonl` (`INIT` / `CHECKPOINT` / `RESEAL` records).
- **Exit codes & invariants**: `0` when clean, `3` on `verify` / `checkpoint` when any `tampered_prefix`, `truncated`, `deleted`, or broken chain is detected, and `1` on errors or uninitialized baseline. `verify` and `lever_secondbrain.runtime.health` are strictly read-only (zero disk writes; safe on `0555` mounts). `checkpoint` fails closed (writes nothing if any anomaly exists) and seals pure appends (`appended_ok`) plus historical backfill additions (`new_files`) only when 100% clean. `reseal` requires non-empty `--reason`, fails closed if any untouched tracked file is tampered, and appends an audited `RESEAL` record.
- **Backup & health integration**: when initialized, `lever_secondbrain.backup.core.create_snapshot()` automatically anchors `integrity` (`chain_seq`, `chain_hash`, `snapshot_root`, `files_tracked`) inside snapshot `manifest.json` / `latest.json`; `scripts/jobs/nightly.sh` runs `integrity-check` immediately before `backup`; and `lever_secondbrain.runtime.health` reports `integrity : ...` and escalates to `degraded` on any tamper, truncation, deletion, or chain break.

## Deterministic Bootstrap, Lossless MCP Installer & Release Verification (`lever_secondbrain.runtime.init`, `scripts/`)

```bash
# Idempotent skeleton init & environment diagnostics (core_mode_ready=true with zero API keys)
python3 -m lever_secondbrain.runtime.init [--lang auto|en|zh-CN] [--json]

# Read-only real-log discovery summary (recommends real_log_first_hydrate + optional --since-days, or empty_local_history)
python3 -m lever_secondbrain.runtime.init --discover-summary [--scan-root PATH] [--json]

# Isolated demo sandbox under .runtime/demo-vault/ (never touches real vault/) & safe cleanup
python3 -m lever_secondbrain.runtime.init --demo [--demo-dir PATH] [--json]
python3 -m lever_secondbrain.runtime.init --clean-demo [--demo-dir PATH] [--json]

# Lossless host MCP config merger (defaults to --dry-run; creates .bak + atomic replace on --apply)
python3 -m lever_secondbrain.runtime.init --install-mcp <claude_code|codex|agy|dsh|workbuddy|qwen|cursor> [--config-path PATH] [--dry-run|--apply] [--json]
python3 -m lever_secondbrain.runtime.init --print-mcp <host> [--python PATH]

# Cross-platform background incremental capture scheduler (launchd / marked crontab block / windowless Windows Scheduled Task; defaults to 2 min & --dry-run)
python3 -m lever_secondbrain.runtime.init --install-scheduler [--interval-minutes 2] [--python PATH] [--dry-run|--apply] [--json]
python3 -m lever_secondbrain.runtime.init --uninstall-scheduler [--dry-run|--apply] [--json]

# Reproducible benchmark, cleanroom E2E matrix & dynamic pre-release audit
python3 scripts/bench.py --entries 10000 [--json|--markdown]
python3 scripts/cleanroom_e2e.py [--json]
python3 scripts/release_audit.py [--with-tests] [--json]
```

- **Cross-platform console safety & generic model headers**: core CLIs call `lever_secondbrain.runtime.stdio.ensure_utf8_stdio()` to prevent GBK console encoding failures on Windows; optional external model headers use generic `SB_MODEL_DEFAULT_HEADERS` / `SB_MODEL_QUALITY_HEADERS` JSON dictionaries (with `{uuid}` placeholder expansion) and zero vendor-specific hardcoding; `lever_secondbrain.query.server` emits explicit `WARNING:` banners on `stderr` when `--allow-unauthenticated` or a non-loopback `--host` is used.
- **MCP protocol negotiation & scheduler ergonomics**: `lever_secondbrain.mcp.server` (`stdio` and Streamable HTTP `POST /mcp`) negotiates `protocolVersion` across `("2025-03-26", "2024-11-05")` (defaulting to `"2025-03-26"`), `--install-scheduler --dry-run` on minimal Linux without `crontab` prints a complete preview plus install hint (`--apply` still fails closed), `init` / `--install-mcp` normalize `sys.executable` via `os.path.abspath()` without dereferencing virtualenv symlinks, and `tick` returns an actionable `hint` on `config_missing`.
- **Distribution, Unified `secondbrain` Dispatcher & Workspace Root Resolution (`pyproject.toml`, `lever_secondbrain/cli.py`, `lever_secondbrain/runtime/paths.py`)**:
  - **Console entrypoints (`dependencies = []`):** unified dispatcher **`secondbrain`** (`lever_secondbrain.cli:main` and `python3 -m lever_secondbrain ...`) dispatching all 26 subcommands (`init`, `health`, `capture`, `recall`, `mcp`, `query`, `query-server` [aliases `server`, `http`], `state`, `views`, `knowledge`, `safeguards`, `integrity`, `backup`, `assets`, `media`, `models`, `jobs`, `sync`, `note`, `dialogue`, `migrate-v1`, `watch-once`, `hook`, `planes`, `seal`, `gc`), plus 5 preserved direct shortcuts: `secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, and `secondbrain-recall`.
  - **Root resolution precedence (`repo_root_of`):** explicit `--root PATH` > `SECONDBRAIN_ROOT` > `SB_REPO_ROOT` > current working directory (`CWD`) in wheel/pipx/uv installs (and empty external CWDs invoked via `secondbrain*` console scripts under editable installs) > checkout root.
  - **`--root` placement parity & UTF-8 stdio:** `--root` (and top-level common flags) are accepted both **before** and **after** subcommands across every CLI (including intermediate subparsers like `state pref`, `state live-notes`, `safeguards integrity`, `assets mounts`, and `jobs run TASK --root ... -- cmd`), and all CLI entrypoints call `ensure_utf8_stdio()`.

## Three-Plane Policy, OS Sealing, Curated Transfers & Lifecycle GC (`HARDENING.md`)

Full specification: [`HARDENING.md`](HARDENING.md).

```bash
# Plane classification & two-way-door logical suppression / restore
python3 -m lever_secondbrain.runtime.planes status|classify|suppress|unsuppress ...

# Progressive OS sealing & audited privileged surgery (default --dry-run; explicit --mode required when unconfigured)
python3 -m lever_secondbrain.runtime.seal status
python3 -m lever_secondbrain.runtime.seal seal --mode off|soft|hard [--grace-days N] [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal unseal --path PATH --reason TEXT [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal extract-out --coordinate COORD [--to-dir DIR] --reason TEXT [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal redact --coordinate COORD --reason TEXT [--dry-run|--apply]

# Curated-to-immutable promotion & opt-in 1.5-layer curated Git tracking
python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep|link|archive] [--reason TEXT] [--dry-run] [--json]
python3 -m lever_secondbrain.views.cli init-curated-git [--dry-run] [--json]

# Safe-by-default lifecycle GC, log rotation & read-only checklist
python3 -m lever_secondbrain.runtime.gc status|run|checklist|rotate-logs [--dry-run|--apply] [--json]
```

- `lever_secondbrain.runtime.health` emits read-only `planes`, `seal`, and `gc` summaries (and surfaces seal warnings only when `.runtime/hardening.toml` configures `mode` != `"off"`, preserving `status == "ok"` on unconfigured vaults). `scripts/capture_tick.sh` supports `SB_CAPTURE_QUIET=1` to suppress stdout echoing in silent scheduler runs while preserving log entries and incremental FTS5 refreshes when `written > 0`.
