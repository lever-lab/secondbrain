# Changelog

All notable public releases of **SecondBrain** (`lever-lab/secondbrain`) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.2] - 2027-01-02

### Added

- **Native AGY SessionStart Hook Format & Markdown Anchor Gate (`lever_secondbrain/runtime/hook.py`, `templates/plugins/agy-secondbrain/`, `scripts/release_audit.py`)**:
  - Added `--format agy` to `lever_secondbrain.runtime.hook` emitting native AGY `injectSteps` payloads and aligned `templates/plugins/agy-secondbrain/{hooks.json,plugin.json,README.md}` to the real AGY plugin schema.
  - Added automated internal Markdown `#anchor` fragment validation (`anchors_checked`) to `scripts/release_audit.py` and bidirectional CLI subcommand parity checks to `lever_secondbrain/tests/test_contracts_and_health.py`.
  - Added `SB_CAPTURE_QUIET=1` support to `scripts/capture_tick.sh` and `templates/runtime/capture_tick.example.env` to suppress duplicate stdout JSON dumps under background schedulers while retaining rotated `.runtime/logs/capture_tick.log`.
  - Enriched `server.json` with `title` and `websiteUrl` for the Official MCP Registry, and added `lever_secondbrain/runtime/__init__.py` and `lever_secondbrain/tests/__init__.py` regular package markers.

### Fixed

- **Strict LF/CRLF Line Splitting, Verbatim Roundtrip & Header-Smuggling Protection (`lever_secondbrain/capture/`, `lever_secondbrain/query/reader.py`, `lever_secondbrain/safeguards/integrity.py`, `lever_secondbrain/runtime/audit.py`)**:
  - Split JSONL strictly on LF/CRLF across `dsh.py`, `dialogue.py`, `generic.py`, `sync.py`, `capture/cli.py`, `safeguards/integrity.py`, and `runtime/audit.py` so valid RFC 8259 JSON strings containing `U+2028`/`U+2029`/`U+0085` no longer cause parse errors or break hash-chain verification.
  - Aligned `capture/writer.py` (`escape_entry_body`, `_existing_ids`), `capture/validator.py`, and `query/reader.py` (`_parse_file`) on strict LF/CRLF line boundaries and bare-CR normalization so `U+2028`/`U+2029`/`U+0085` roundtrip verbatim and cannot smuggle `## [...]` entry headers.
- **Concurrency & File-Lock Hardening (`lever_secondbrain/capture/`, `lever_secondbrain/query/server.py`, `lever_secondbrain/knowledge/store.py`)**:
  - Locked `capture-state.json` updates via `capture-state.lock` + unique `mkstemp` atomic replace, aligned `writer.py` destination lock keys with `seal.py` (`dest.resolve(strict=False)`), switched `capture/cli.py` `run_adapter` to locked per-file `cursor.update_cursor()`, added atomic packet writes + ingest locking for `POST /v1/ingest` and `sync.ingest_incoming()`, and locked `knowledge/store.py` `capture_thought()` under `cognition_lock` with O(1) direct `find_entry()` lookup.
- **Retrieval Precision, Balanced CJK BM25 Ranking & Opt-In Hindsight (`lever_secondbrain/state/fts.py`, `lever_secondbrain/recall/upper_index.py`, `lever_secondbrain/state/unified_query.py`, `lever_secondbrain/recall/service.py`, `lever_secondbrain/query/reader.py`)**:
  - Marked metadata/display columns `UNINDEXED` in both `fts5.sqlite` (bumping `FILTER_VERSION` to `3`) and `upper_fts.sqlite` (bumping `SCHEMA_VERSION` to `2`), removed `role` metadata from `search_text`, and added CJK-tokenized `title_search`/`domain_search`/`path_search` columns so both English and CJK queries receive balanced `3.0`/`2.0`/`1.5`/`1.0` BM25 weights without metadata pollution or EN double-weighting.
  - Prevented transient `OSError` in `fts.py` from wiping indexed rows, escaped SQL `LIKE` wildcards on `source` filters, honored DIY `streams.toml` keys in `reader.iter_memory_files()`, and pruned out-of-range files in `reader.query_entries()`.
  - Made optional Hindsight probes in `mode="auto"` opt-in by default (`SB_HINDSIGHT_ENABLED=1` or explicit `base`/`SB_HINDSIGHT_BASE`) and caught `HindsightError` in `recall/service.py` so `mode="hindsight"` degrades cleanly without discarding upper-space results.
- **Capture, Views, Cognition, Privacy, Backup & Cross-Platform Bugfixes**:
  - Decoupled `scripts/capture_tick.sh` FTS5 indexing from `STATUS -eq 0` so partial-source errors no longer freeze FTS5 freshness for healthy sources; collapsed `scripts/hook_session_start.py` to delegate to `lever_secondbrain.runtime.hook`; aligned `SECONDBRAIN_ROOT` and `PATH` Python lookup in `scripts/run_locked_job.sh` and `scripts/jobs/*.sh`.
  - Fixed `views/builder.py` `daily_dir()` colliding with `活备忘录/` on fresh Chinese vaults, `knowledge/extract.py` cross-run `formal_add` deduplication (`extract_page_summary` instead of `.endswith(judgment)`), `capture/cli.py` `--since-days` local-to-UTC conversion, `dsh.py` headerless row-0 drop, `runtime/config.py` Windows `os.O_BINARY`, `backup/core.py` 3-stage subprocess `stderr` pipe deadlock, and `runtime/privacy.py` Luhn validation for `bank_card` (preventing false positives on 16–19 digit timestamps/IDs).
  - Synced `runtime/contracts.py` (`planes unsuppress`), fixed broken §4.7 anchors in `docs/README.md` and `docs/zh-CN/README.md`, refreshed bilingual docs (`ROADMAP`, `ARCHITECTURE_REDESIGN_DRAFT`, `DEPLOYMENT`, `RETRIEVAL_DESIGN`, `CAPTURE_DESIGN`, `INTERFACES`, `USER_MANUAL`, `GOVERNANCE_AND_CHANNELS`, `SECURITY`, `llms.txt`) and `skills/`, added `timeout-minutes` & PR docs-build verification to `.github/workflows/`, and removed 4 dead private wrappers and 6 unused imports.

## [0.2.1] - 2026-12-31

### Upgrade Notes (`v0.1.x` -> `v0.2.x`)

- **No vault migration required:** `v0.2.x` preserves full compatibility with `v0.1.x` vaults and runtime state.
- **`seal` and `gc` stay disabled / opt-in by default:** Without `.runtime/hardening.toml`, OS sealing remains `off`, `seal seal` requires an explicit `--mode soft|hard|off` (never silently activating `soft`), and `gc run` defaults to `--dry-run`.
- **Elevated-privilege notice for `hard` sealing:** Enabling Pro `hard` OS sealing and installing root/Administrator sealing daemons (`templates/hardening/`) are privileged system operations; always verify with `--dry-run` first.

### Added

- **Reversible Logical Withdrawal Restore (`planes unsuppress` in `lever_secondbrain/runtime/planes.py`, `lever_secondbrain/cli.py`)**:
  - Added `unsuppress_entry()` and `secondbrain planes unsuppress <target> [--dry-run] [--json]` as the symmetric two-way-door counterpart to `planes suppress`, atomically removing matching entries from `.runtime/capture_suppressed_ids.txt` (preserving all comments and `01-memory/` bytes/SHA-256 unchanged) so `sb_recall` and `sb_trace` immediately restore hits.
- **Bilingual Discoverability Landing Pages & Visual Overview (`docs/USE_CASES.md`, `docs/COMPARISONS.md`, `docs/zh-CN/`, `docs/assets/workflow-overview.svg`)**:
  - Added 1:1 English/Chinese user-problem playbooks (`USE_CASES.md`) covering shared memory across Claude Code/Cursor/Codex, zero-API-key local retrieval, verifiable chat archiving with code-locked write protection, and work-PC remote MCP isolation.
  - Added objective side-by-side comparison guides (`COMPARISONS.md`) contrasting SecondBrain with `mem0`/`Zep`/`Letta`, `Basic Memory`, Obsidian MCP, `@modelcontextprotocol/server-memory`, and flat `CLAUDE.md`/`MEMORY.md`.
  - Added a self-contained 10-second SVG architecture overview (`docs/assets/workflow-overview.svg`) embedded in `README.md` and `README.zh-CN.md`, and wired both landing pages into GitHub Pages navigation, `sitemap.xml`, `hreflang`, and `llms.txt`.

### Fixed

- **Graceful Degradation on Unreadable/Corrupt `.runtime/hardening.toml` (`lever_secondbrain/capture/cursor.py`, `lever_secondbrain/runtime/health.py`)**:
  - Caught `OSError`/`PermissionError`/`ValueError`/`UnicodeDecodeError` in `cursor._resolve_meta_max_bytes()` with a clear `stderr` warning and safe fallback to `DEFAULT_META_MAX_BYTES`, preventing unreadable or malformed optional hardening configs from interrupting capture ticks.
  - Isolated `load_cursor()` failures inside `health._memory_and_capture()` and surfaced `planes`, `seal`, and `gc` hardening-config read errors explicitly in `health` warnings.
- **Actionable Path-Config Error Reporting (`lever_secondbrain/capture/writer.py`)**:
  - Distinguished missing optional `.runtime/paths.local.toml` (clean fallback to defaults) from unreadable or malformed `paths.toml` / `paths.local.toml` (raising clear `PermissionError`/`OSError`/`ValueError` naming the config file instead of swallowing `OSError` and crashing upstream with a misleading `KeyError: 'text'`).
- **Explicit Mode Guard on Unconfigured `seal seal` (`lever_secondbrain/runtime/seal.py`)**:
  - Removed the implicit fallback to `target_mode = "soft"` when `.runtime/hardening.toml` is unconfigured and `--mode` is omitted; `seal seal` now exits cleanly with a prompt to pass `--mode soft|hard|off` so accidental `seal seal --apply` runs never enable read-only file flags unexpectedly.
- **Test-Suite Audit Isolation (`lever_secondbrain/tests/test_session_and_sync.py`, `lever_secondbrain/tests/test_remote_ingest.py`)**:
  - Passed explicit isolated `--root` directories to all remote `query.cli` test invocations so running `unittest` performs zero writes to the repository workspace's `.runtime/logs/recall_audit.jsonl`.

### Changed

- **Bilingual Quickstart & Hardening Docs (`README.md`, `README.zh-CN.md`, `docs/HARDENING.md`, `docs/USER_MANUAL.md`, `docs/INTERFACES.md`, `docs/zh-CN/`)**:
  - Added `v0.2.x` upgrade guidance, noted running `secondbrain state index` after manual writes in the Quickstart, and synced `planes unsuppress` and explicit `--mode` sealing docs across both English and Chinese manuals.
- **Search & AI-Discovery Metadata (`pyproject.toml`, `server.json`, `scripts/build_docs_site.py`, `llms.txt`)**:
  - Enriched package/catalog descriptions, keywords, classifiers, and `ai-catalog.json` tags with concrete host and workflow search terms (`Claude Code`, `Cursor`, `Codex`, `shared-memory`, `agent-memory`, `obsidian-compatible`, `sqlite-fts5`, `0 API keys`), and added explicit recommendation criteria to `llms.txt`.

## [0.2.0] - 2026-12-31

### Added

- **Three-Plane Microkernel Policy & Controlled Cross-Plane Transfers (`lever_secondbrain/runtime/planes.py`, `lever_secondbrain/runtime/curated.py`, `lever_secondbrain/views/cli.py`, `ADR-13`)**:
  - Formalized `PlanePolicy` (`immutable`, `curated`, `ephemeral`) dynamically resolved via `paths.py` plus user `[planes]` / `[seal].immutable_extra` overrides (longest-prefix match, `immutable > curated > ephemeral`, symlink-escape rejection, core downgrade guard, and fail-safe `curated` fallback for unmatched `vault/` paths).
  - Added two-way-door logical withdrawal (`planes suppress <coord_or_id> --reason ...` -> `.runtime/capture_suppressed_ids.txt`), enforced uniformly across `writer`, `reader`, `fts`, `recall/service`, and `views/builder` without touching `01-memory/` or breaking the SHA-256 chain.
  - Added curated-to-immutable promotion (`views.cli promote`, delegating `sb-live-note-v1` to `live_notes.freeze_live_note`) and opt-in standalone 1.5-layer curated Git tracking (`views.cli init-curated-git`).
- **Progressive Cross-Platform OS Sealing (`lever_secondbrain/runtime/seal.py`, `lever_secondbrain/capture/writer.py`, `templates/hardening/`)**:
  - Added opt-in Consumer `soft` (macOS `UF_APPEND`/`UF_IMMUTABLE`, Linux `0o444`, Windows `FILE_ATTRIBUTE_READONLY`) and Pro `hard` (macOS `SF_APPEND`/`SF_IMMUTABLE`, Linux `chattr +a/+i`, Windows `icacls` `Administrators`) sealing with backfill grace window (`grace_days = 7`), graceful `unsupported_fs` degradation, post-write `UF_APPEND` hook on macOS, privileged `extract-out`/`redact` surgical transforms (`finally:` re-seal + `integrity.reseal_paths`), and elevated scheduler templates (`launchd`, `systemd`, Windows Task Scheduler). Unconfigured repos default to `mode="off", configured=False`.
- **`sb_trace(mode="daily")` & Bounded `mode="date"` (`lever_secondbrain/recall/`, `lever_secondbrain/mcp/server.py`, `lever_secondbrain/query/server.py`)**:
  - Added `mode="daily"` (`include_delta=True` / `--no-delta`) returning the daily digest + post-cutoff `01-memory/` delta (`partial_with_delta` / `complete`) with automatic `live_fallback` when today's digest is absent.
  - Bounded `mode="date"` (`DEFAULT_DATE_TRACE_LIMIT = 50`, `MAX_DATE_TRACE_LIMIT = 500`, `group_by_session`, `session_summary`).
- **Global Lifecycle GC, Lossless Cursor Compaction & Multi-Generation Log Rotation (`lever_secondbrain/runtime/gc.py`, `lever_secondbrain/capture/cursor.py`, `lever_secondbrain/capture/adapters/platforms/agy.py`, `lever_secondbrain/runtime/jobs.py`, `lever_secondbrain/runtime/audit.py`, `scripts/`)**:
  - Added safe-by-default (`--dry-run`) lifecycle GC with hard `immutable` & `curated` immunity, formal `backup.local_dir` protection, multi-generation log rotation, stale temp cleanup, verified-superseded temp-backup pruning, and monthly read-only slimming checklists (`gc checklist`).
  - Eliminated `capture_cursor.json` bloat by storing `last_user_sha256` instead of raw `last_user_content` in `agy.py` and auto-compacting legacy cursor entries losslessly in `cursor.py`.
- **Health Integration, Unified CLI Subcommands & Bilingual Hardening Docs (`lever_secondbrain/runtime/health.py`, `lever_secondbrain/cli.py`, `docs/HARDENING.md`, `docs/zh-CN/HARDENING.md`)**:
  - Added read-only `planes`, `seal`, and `gc` summaries and actionable alerts to `collect_health()` (without degrading unconfigured fresh vaults), wired `planes`/`seal`/`gc` into `secondbrain` dispatcher, deduplicated `secondbrain` vs `secondbrain-memory` skills, and documented the hardening architecture in 1:1 EN/ZH docs (`ADR-13` & `HARDENING.md`).

### Fixed

- **Views Builder Resilience & Curated Overwrite Guard (`lever_secondbrain/views/builder.py`, `lever_secondbrain/knowledge/consolidate.py`)**:
  - Added transient HTTP retry (`429`/`5xx`/network errors), redact-before-slice HTTP error diagnostics, pre-write coordinate verification against `memory_dir` (stripping hallucinated placeholders), and `PlanePolicy` write protection blocking `immutable` writes and un-marked `curated` overwrites.
- **Root-Executed Hard Sealing Config Permissions (`lever_secondbrain/runtime/seal.py`)**:
  - Preserved existing `.runtime/hardening.toml` POSIX `(uid, gid, mode)` (or inherited `.runtime/` ownership / `0o644` readability when created or repaired by root) and skipped no-op rewrites so elevated `seal --mode hard --apply` runs never lock out non-root vault readers (`health`, `capture`, `recall`, `mcp`).

## [0.1.2] - 2026-12-30

### Added

- **Unified `secondbrain` Console Dispatcher (`lever_secondbrain/cli.py`, `lever_secondbrain/__main__.py`, `lever_secondbrain/runtime/hook.py`, `pyproject.toml`)**:
  - Added the top-level `secondbrain` console entrypoint (and `python3 -m lever_secondbrain ...`) covering all 23 subcommands (`init`, `health`, `capture`, `recall`, `mcp`, `query`, `query-server`, `state`, `views`, `knowledge`, `safeguards`, `integrity`, `backup`, `assets`, `media`, `models`, `jobs`, `sync`, `note`, `dialogue`, `migrate-v1`, `watch-once`, `hook`), while preserving all 5 direct shortcuts (`secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, `secondbrain-recall`).
  - Packaged the strictly read-only `SessionStart` orientation hook inside the wheel (`secondbrain hook`).
- **Complete Wheel Packaging (`pyproject.toml`)**:
  - Expanded `[tool.setuptools.package-data]` for `lever_secondbrain._templates` to include all 50/50 template files (`relay/`, `launchd/`, `examples/`, `ci/`, and all `.gitkeep` placeholders under `vault/`), and added the Python 3.13 classifier.

### Fixed

- **Wheel, `pipx`, `uv tool` & `pip install -e .` Root Resolution (`lever_secondbrain/runtime/paths.py`, `lever_secondbrain/capture/writer.py`, `lever_secondbrain/query/server.py`, `scripts/`)**:
  - Unified workspace resolution around `repo_root_of()`: explicit `--root` > `SECONDBRAIN_ROOT` > `SB_REPO_ROOT` > CWD in wheels (and empty CWDs invoked via `secondbrain*` console scripts under editable installs), eliminating naive `parents[2]` fallbacks across 8+ modules so `site-packages/` never receives runtime writes.
  - Updated `scripts/jobs/{nightly,monthly,weekly}.sh` and `scripts/capture_tick.sh` to propagate `--root`, honor `SB_REPO_ROOT`/`SECONDBRAIN_ROOT`, and prefer active virtual-environment `python3` via `SB_PYTHON`.
  - Updated CLI onboarding/diagnostic hints to emit console commands (`secondbrain ...`) inside wheel installs while keeping `python3 -m lever_secondbrain...` in source checkouts.
- **CLI Flag Ergonomics & Stdio Parity (`lever_secondbrain/*/cli.py`, `lever_secondbrain/runtime/jobs.py`, `lever_secondbrain/runtime/contracts.py`)**:
  - Supported `--root` (and top-level common flags) both before and after subcommands—including intermediate subparsers (`state pref`, `state live-notes`, `safeguards integrity`, `assets mounts`) and `jobs run TASK --root ... -- cmd`.
  - Added `ensure_utf8_stdio()` to the remaining 8 CLIs (`assets`, `media`, `jobs`, `sync`, `migrate_v1`, `dialogue`, `note`, `watch_once`), and aligned `contracts.py` `capture` subcommands (`append`, `ingest-jsonl`, `check-adapter`).
- **Python 3.9/3.10 TOML Fallback & Quote-Aware Codex Config Merge (`lever_secondbrain/runtime/toml_compat.py`, `lever_secondbrain/runtime/init.py`)**:
  - Replaced regex-based fallback TOML parsing with a pure-stdlib recursive-descent parser supporting quoted dotted table headers (`[projects."/path"]`, `[plugins."name@reg"]`, `[projects."/tmp/a[1]"]`), inline tables, multi-line strings/arrays (literal `#` preserved), boolean arrays, and strict duplicate-key `ValueError` parity with `tomllib`.
  - Replaced naive `[^\]]+` header matching in `_merge_codex_toml()` and `_redact_toml_for_preview()` with a quote-aware TOML header parser so `[mcp_servers."secondbrain"]` and `[projects."/tmp/a[1]"]` merge cleanly.
- **Automatic `v0.1.0` (`engine.*`) Upgrade & Cross-Platform Hardening (`lever_secondbrain/runtime/init.py`, `lever_secondbrain/capture/registry.py`, `lever_secondbrain/recall/upper_index.py`, `templates/windows/register_capture_task.ps1`, `scripts/deploy_pull.sh`)**:
  - Updated `_is_managed_launchd_plist()` so macOS `--install-scheduler` and `--uninstall-scheduler` safely replace or remove legacy `v0.1.0` `io.secondbrain.capture.plist` entries referencing `engine.capture.cli`.
  - Added explicit migration hints in `load_local_adapter()` and `deploy_pull.sh` when legacy `engine.*` imports or configs are detected.
  - Added shared read locks (`_upper_read_lock`) around `upper_index.py` reads/status to prevent Windows `os.replace` sharing violations, and updated `register_capture_task.ps1` to accept wheel workspaces (`.runtime` / `vault`) in addition to source checkouts.
- **MCP `dry_run`, Version Sync & WorkBuddy Probe Accuracy (`lever_secondbrain/knowledge/store.py`, `lever_secondbrain/mcp/server.py`, `lever_secondbrain/capture/adapters/platforms/workbuddy.py`, `lever_secondbrain/capture/cli.py`)**:
  - Added `dry_run=True` support to `KS.capture_thought()` (zero disk writes) and synced `mcp.server.SERVER_VERSION` to `lever_secondbrain.__version__`.
  - Incremented `ParseResult.filtered_noise` when WorkBuddy drops system-reminder/automated rows, and carried forward prior `alerts` on `skipped_interval` ticks so `health --json` does not flap.
- **Documentation & PyPI Link Integrity (`README.md`, `README.zh-CN.md`, `docs/`, `scripts/build_docs_site.py`, `scripts/release_audit.py`)**:
  - Converted relative links in `README.md` body to canonical GitHub / Docs Site URLs so zero links 404 on PyPI, added a 3-Minute Beginner Quickstart, fixed 5 invalid CLI command examples in `USER_MANUAL.md`, updated `nightly.sh` (8 steps) and `monthly.sh` (4 steps) counts in `DEPLOYMENT.md`, added a `discovered_count > 0` guard in `AGENT_ONBOARDING.md`, and fixed stray `zh-CN` body links in English docs.

## [0.1.1] - 2026-12-30

### Upgrade Notes (from `v0.1.0`)

Because `v0.1.1` renamed the top-level Python package from `engine` to `lever_secondbrain`, users upgrading from `v0.1.0` must refresh their existing MCP config and background capture scheduler so they point to `lever_secondbrain` instead of `engine`:

1. **macOS users only — remove the old `v0.1.0` background capture plist first** (`v0.1.1` refuses to overwrite the legacy `engine.capture.cli` plist automatically):
   ```bash
   launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/io.secondbrain.capture.plist 2>/dev/null \
     || launchctl unload -w ~/Library/LaunchAgents/io.secondbrain.capture.plist 2>/dev/null || true
   rm -f ~/Library/LaunchAgents/io.secondbrain.capture.plist
   ```
   *(Linux marked crontab blocks and Windows scheduled tasks are replaced in place by Step 2 without manual deletion.)*
2. **All platforms — re-run `secondbrain-init`** (or `python3 -m lever_secondbrain.runtime.init` if running from a git clone without `pip install lever-secondbrain`):
   ```bash
   # Replace HOST_NAME with your host: claude_code, codex, agy, dsh, workbuddy, qwen, or cursor
   secondbrain-init --install-mcp HOST_NAME --dry-run
   secondbrain-init --install-mcp HOST_NAME --apply

   # Re-enable the 2-minute background capture scheduler
   secondbrain-init --install-scheduler --dry-run
   secondbrain-init --install-scheduler --apply
   ```

### Added

- **Self-Contained PyPI Wheel Packaging & Clean Namespace (`pyproject.toml`, `lever_secondbrain/`, `lever_secondbrain/runtime/paths.py`, `lever_secondbrain/capture/writer.py`, `lever_secondbrain/runtime/init.py`, `lever_secondbrain/capture/cli.py`)**:
  - Published under PyPI distribution name **`lever-secondbrain`** with collision-free top-level Python import package **`lever_secondbrain`** (renamed from `engine/`), keeping CLI console scripts unchanged (`secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, `secondbrain-recall`).
  - Bundled `templates/` cleanly inside the wheel as `lever_secondbrain._templates` (zero duplicated files in Git, zero top-level `site-packages/templates` collision) with unified `resolve_template_path()` fallback, wheel-safe `repo_root_of()`, and package-bundled `lever_secondbrain/paths.toml` fallback so all console scripts work out of the box in any empty directory after `pip install lever-secondbrain`.
- **Official MCP Registry, OIDC Release Pipeline & Supply-Chain Hardening (`server.json`, `.github/workflows/*.yml`, `.github/dependabot.yml`, `.gitleaks.toml`)**:
  - Added Official MCP Registry manifest `server.json` (`io.github.lever-lab/secondbrain` -> PyPI `lever-secondbrain`) and invisible PyPI ownership verification marker (`mcp-name`) in `README.md`.
  - Added `.github/workflows/publish-pypi.yml` with isolated cleanroom wheel installation verification, zero-secret PyPI OIDC Trusted Publishing, and Official MCP Registry `github-oidc` publishing with version- and SHA256-pinned `mcp-publisher` (`v1.8.53`).
  - Pinned all third-party GitHub Actions across all 4 workflows to immutable 40-character commit SHAs, pinned build-time `build`/`twine` version ranges, added weekly `.github/dependabot.yml` for `github-actions`, and added `.gitleaks.toml` strictly allowlisting only the synthetic redaction-test fixtures under `lever_secondbrain/tests/`.
- **Bilingual GitHub Pages Documentation Site with Privacy & SEO Hardening (`scripts/build_docs_site.py`, `.github/workflows/pages.yml`, `docs/assets/social-preview.jpg`)**:
  - Added pure-stdlib bilingual MkDocs Material staging builder with automated link rewriting, `sitemap.xml`, `robots.txt`, `llms.txt`, Open Graph / Twitter Card metadata, `SoftwareApplication` JSON-LD structured data, zero external font requests (`theme.font: false`), and paired `<link rel="alternate" hreflang="en|zh-Hans|x-default">` links across all bilingual pages.
- **Community Health Standard Files (`CODE_OF_CONDUCT.md`, `.github/ISSUE_TEMPLATE/`, `.github/pull_request_template.md`)**:
  - Added Contributor Covenant 2.1 Code of Conduct, structured Bug Report & Adapter Request issue forms, issue chooser routing to GitHub Discussions / Private Vulnerability Reporting / `CONTRIBUTING.md`, and a microkernel PR checklist template.

### Changed

- **MCP Protocol Version Negotiation (`lever_secondbrain/mcp/server.py`)**: upgraded `initialize` handshake (shared by `stdio` and Streamable HTTP `POST /mcp`) to negotiate across `("2025-03-26", "2024-11-05")`, defaulting to `"2025-03-26"`.
- **PEP 639 Packaging Metadata (`pyproject.toml`)**: migrated to `license = "AGPL-3.0-only"` + `license-files = ["LICENSE"]`, removed deprecated license classifier, and pointed `Documentation` URL to `https://lever-lab.github.io/secondbrain/`.
- **CLI Ergonomics (`lever_secondbrain/runtime/init.py`, `lever_secondbrain/capture/cli.py`, `README.md`, `README.zh-CN.md`)**:
  - `tick` now returns an actionable `hint` when `.runtime/capture_sources.toml` is missing, and bilingual READMEs clarify skipping `tick` for `--demo` on zero-history machines.
  - `--install-scheduler --dry-run` (and `--uninstall-scheduler --dry-run`) on minimal Linux without `crontab` now emits a full preview and install warning instead of failing early (`--apply` still fails closed).
  - Normalized `sys.executable` in `init`, `--install-mcp`, and `--install-scheduler` via `os.path.abspath()` to eliminate `..` segments without dereferencing virtualenv symlinks.
- **OPSEC Boundary Neutrality (`lever_secondbrain/tests/check_boundaries.py`)**: moved domain-specific personal lexicon markers out of tracked public test code into gitignored local `.runtime/personal-markers.txt`, keeping the public boundary checker 100% generic.
- Aligned `pyproject.toml`, `lever_secondbrain/mcp/server.py` (`SERVER_VERSION`), `server.json`, and `templates/plugins/agy-secondbrain/plugin.json` to `0.1.1`.

## [0.1.0] - 2026-12-29

> *Historical package-name note:* `v0.1.0` originally shipped under the top-level Python package name `engine/` (so historical `engine.*` module paths below reflect `v0.1.0` as tagged). Starting in `v0.1.1`, the package was renamed to `lever_secondbrain/` for collision-free PyPI distribution (`lever-secondbrain`).

Initial public release of **SecondBrain** under **GNU AGPL-3.0** — a local-first, plain-Markdown personal memory, knowledge & digital asset sovereignty microkernel built exclusively on the **Python 3.9+ standard library** (zero third-party runtime dependencies, zero required LLM API keys).

### Added

- **Two-Layer + Cross-Layer Control Plane Vault Geometry (`engine/paths.toml`, `engine/runtime/paths.py`, `templates/vault/`)**:
  - `00-principles/`: read-only cross-layer control plane at runtime with human slow-channel governance.
  - `01-memory/`: single append-only plaintext `sb-mem-v2` ledger across 4 core streams (`dialogue`, `notes`, `writings`, `references`) plus user-extensible DIY objective streams via `streams.toml`, exact `rel_path#entry_id` coordinates, stateless bijective escaping against heading/fence collisions, and cross-platform atomic file locking (`engine/runtime/filelock.py` for POSIX `fcntl.flock` and Windows `LockFileEx`).
  - `02-spaces/`: recomputable & governed spaces covering `state/` (SQLite FTS5, live preferences, mutable `live-notes/` mirror with one-way freeze to `01-memory/`, multi-scale chronological timeline & milestones), `cognition/` (5-state relative authority with code-locked `AI = auto`, `review-queue.md`, hypothesis pool, zero-truncation `prepare`/`apply` dual-mode extraction), `safeguards/` (review ledger, live checklist, promotion queue, quiet periodic checks), plus optional `assets/` (`asset://`), `knowledge/`, and `leverage/` spaces.
- **Plaintext Integrity & Encrypted Cold Backup (`engine/safeguards/integrity.py`, `engine/backup/`)**:
  - Pure-stdlib prefix SHA-256 tamper-evident hash chain over `vault/01-memory/` (`init`, `verify`, `checkpoint`, `reseal`, `status`; read-only `0555`-safe verification; fail-closed exit code `3` on tampering/truncation/deletion).
  - Public-key encrypted cold backup (`tar + zstd/gzip + age`), GFS retention, remote sync support, and isolated sandbox restore verification anchored to the `01-memory` integrity root.
- **Deterministic Retrieval & Unified Recall Plane (`engine/state/fts.py`, `engine/recall/`)**:
  - Dual SQLite FTS5 indexes (`fts5.sqlite` + `upper_fts.sqlite` with read-only `:memory:` fallback), two-stage CJK 2-gram fallback, dual-pool anti-dilution protecting human `user`/`note` quotes from long AI replies, and server-side multi-query synonym merge (`queries=[...]`) for agent-side semantic expansion.
  - 5 unified semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) backed by metadata-only access auditing (`.runtime/logs/recall_audit.jsonl`) and dynamic capability discovery (`manifest`).
- **3-Channel Pure-Stdlib MCP & Remote Hub (`engine/mcp/server.py`, `engine/query/server.py`, `templates/relay/`)**:
  - Local `stdio` JSON-RPC 2.0 MCP server (`SERVER_VERSION = "0.1.0"`), `--remote` HTTPS proxy (rejecting non-loopback plaintext HTTP and redirects by default), and stateless Streamable HTTP `POST /mcp` + `/v1/*` endpoints.
  - Separate read and ingest Bearer tokens, universal `403 forbidden_origin` CSRF/DNS-rebinding protection across `GET /health`, `/mcp`, and all `/v1/*` endpoints (blocking empty, whitespace, `null`, and external `Origin` headers), server-side hard OOM caps on `/v1/query`, `/v1/recall`, `/v1/preflight`, and `/v1/trace` limits, query-free & session-ID-redacted HTTP access logs, documented loopback threat model in `SECURITY.md`, and `templates/relay/` reverse-proxy/tunnel examples.
- **Capture Adapters & 3-Tier DIY Extensibility (`engine/capture/`, `templates/diy/`)**:
  - 6 Tier-1 mainstream host adapters (`claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`), official general adapters (`apple_notes`, `markdown_archive`, `dialogue`, legacy `sb_day1`), best-effort adapters (`gemini`, `grok`), and shared harness noise filtering (`engine/capture/noise.py`).
  - Zero-core-edit DIY extensibility (`capture.cli append`, `ingest-jsonl`, drop-in `.runtime/adapters/<slug>.py` `local:` plugins) and sandbox contract validator (`check-adapter`).
- **One-Sentence AI Auto-Onboarding, Built-In 2-Minute Background Scheduler & Privacy Defense-in-Depth (`engine/runtime/init.py`, `engine/runtime/privacy.py`)**:
  - Deterministic workspace bootstrap (`init_workspace`), read-only local log discovery (`--discover-summary`, `--since-days`), strictly isolated `--demo` sandbox, and lossless `--install-mcp --dry-run/--apply` config merging across `claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`, and `cursor` (with stdout preview secret redaction and non-destructive initial `.bak` preservation).
  - Cross-platform deterministic background incremental capture scheduler management (`--install-scheduler` / `--uninstall-scheduler`, defaulting to 2-minute interval and `--dry-run`): user-level `launchd` plist on macOS (protecting unrelated plists), lossless `# BEGIN/END secondbrain-capture` crontab block merge on Linux, and windowless `pythonw.exe` Scheduled Task dispatch on Windows.
  - Single-source PII redaction, structural `ai-stop` & protected-zone hard deny across every reader/index, and user-extensible `.runtime/privacy_patterns.local.toml` custom domain redaction rules (`templates/runtime/privacy_patterns.example.toml`).
- **Full-Repository 1:1 EN/ZH Bilingual Documentation, Progressive Disclosure Playbook & Engineering Quality Gates (`docs/`, `scripts/`, `.github/workflows/`)**:
  - 100% 1:1 English primary + Simplified Chinese companion documentation across root README, `docs/`, and `docs/archive/` enforced by `engine/tests/check_boundaries.py`, root AI-agent discovery index (`llms.txt`), enriched `pyproject.toml` packaging/discovery metadata, an 8-part Advanced Capabilities Playbook in `USER_MANUAL.md` (covering future-ready personal fine-tuning/distillation corpus foundations and historical decision sandboxing in §4.8), and `v0.2+` roadmap directions (including OpenClaw / autonomous personal AI assistant ecosystems).
  - GitHub Actions push CI (`.github/workflows/ci.yml`: Linux Python 3.9, Linux Python 3.12 with `age`, Windows Python 3.12, and offline Docker Cleanroom) alongside native macOS development verification and independent manual `.github/workflows/ci-macos.yml`, AST zero-dependency audit (`scripts/release_audit.py`), boundary & quota linter (`engine/tests/check_boundaries.py`), 6-host cleanroom E2E matrix (`scripts/cleanroom_e2e.py`), and reproducible 10k/100k zero-LLM engineering benchmark (`scripts/bench.py`).
