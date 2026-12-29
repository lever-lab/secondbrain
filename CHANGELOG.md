# Changelog

All notable public releases of **SecondBrain** (`lever-lab/secondbrain`) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.1] - 2026-12-29

### Added

- **Self-Contained PyPI Wheel Packaging (`pyproject.toml`, `engine/runtime/paths.py`, `engine/capture/writer.py`, `engine/runtime/init.py`, `engine/capture/cli.py`)**:
  - Bundled `templates/` cleanly inside the wheel as `engine._templates` (zero duplicated files in Git, zero top-level `site-packages/templates` collision) with unified `resolve_template_path()` fallback and wheel-safe `repo_root_of()` (defaults to `SECONDBRAIN_ROOT` or current working directory when installed as a wheel, never writing `vault/` into `site-packages/`).
  - Added `load_paths_config()` fallback to package-bundled `engine/paths.toml` so `secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, and `secondbrain-recall` work out of the box in any empty directory after `pip install secondbrain-core`.
- **Official MCP Registry & OIDC Release Pipeline (`server.json`, `.github/workflows/publish-pypi.yml`, `README.md`)**:
  - Added Official MCP Registry manifest `server.json` (`io.github.lever-lab/secondbrain`) and invisible PyPI ownership verification marker (`mcp-name`) in `README.md`.
  - Added `.github/workflows/publish-pypi.yml` with isolated cleanroom wheel installation verification, zero-secret PyPI OIDC Trusted Publishing, and Official MCP Registry `github-oidc` publishing.
- **Bilingual GitHub Pages Documentation Site (`scripts/build_docs_site.py`, `.github/workflows/pages.yml`, `docs/assets/social-preview.jpg`)**:
  - Added pure-stdlib bilingual MkDocs Material staging builder with automated link rewriting, `sitemap.xml`, `robots.txt`, `llms.txt`, Open Graph / Twitter Card metadata, and `SoftwareApplication` JSON-LD structured data.

### Changed

- Aligned `pyproject.toml`, `engine/mcp/server.py` (`SERVER_VERSION`), `server.json`, and `templates/plugins/agy-secondbrain/plugin.json` to `0.1.1`.

## [0.1.0] - 2026-12-29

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
