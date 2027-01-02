English | [简体中文](zh-CN/ROADMAP.md)

# SecondBrain Public Engineering Roadmap

> This document describes SecondBrain's core operational loops, the shipped `v0.2.x` (`v0.2.1` hardening & lifecycle GC) baseline, explicit non-goals, and open evolution directions for `v0.2.x+` / `v0.3+` (see the [Documentation Hub](README.md) for the full index).

---

## 1. Core Engineering Architecture: Three Golden Loops + One Read-Only Health Entrypoint

SecondBrain follows **"minimal, coherent microkernel x open external ecosystem"**, converging all routine operations onto three deterministic, zero-dependency loops:

1. **Loop 1 · Incremental Capture & Local Instant Search (Zero LLM):** `scripts/capture_tick.sh` / `lever_secondbrain.capture.cli tick --with-index` incrementally ingests cross-host dialogues, notes, and DIY streams, automatically refreshing the FTS5 index whenever new entries are written (zero lag).
2. **Loop 2 · Nightly Wrap-Up & Data Integrity Floor (Unified Lock Ledger):** `scripts/jobs/nightly.sh` chains `capture-scan` -> `views build` -> `safeguards daily-review` -> `safeguards promote-scan` -> `fts-index` -> `upper-index` -> `integrity-check` (`01-memory/` prefix SHA-256 tamper checkpoint, failing closed with exit code `3` on tamper or chain break) -> conditional `backup` (`tar + zstd/gzip + age` public-key encrypted cold backup) through `scripts/run_locked_job.sh`, recording unified status in `.runtime/state/jobs_status.json`.
3. **Loop 3 · Low-Frequency Cognition Distillation & Asset Patrol:** `scripts/jobs/weekly.sh` (optional Personal Cognition extraction supporting both direct API and host-subscription `prepare`/`apply` dual modes) and `scripts/jobs/monthly.sh` (`safeguards monthly-audit` -> `views rollup-milestones` -> `assets-audit` -> `media-audit`).
4. **Single Read-Only Observability Entrypoint:** `python3 -m lever_secondbrain.runtime.health --recent-reads 10` (strictly read-only, zero disk writes, safe on `0555` mounts).

---

## 2. Shipped `v0.2.x` Baseline (Through `v0.2.1` Hardening & Lifecycle GC)

| Capability Area | Delivered Core Capabilities |
| --- | --- |
| **Two-Layer Sovereign Base & Control Plane** | `00-principles/` (read-only at runtime) + `01-memory/` (`sb-mem-v2` append-only plaintext, 4 core streams + `streams.toml` DIY objective streams, stateless bijective delimiter escaping, exact `rel_path#entry_id` coordinates) + `02-spaces/` (`state`, `cognition`, `safeguards`, plus optional `assets`/`knowledge`/`leverage`) |
| **Pure-Stdlib Cross-Platform Kernel** | Python 3.9+ standard library only (0 third-party runtime packages), unified `secondbrain` dispatcher + 5 `secondbrain-*` shortcuts, unified `repo_root_of()` (`--root` / `SECONDBRAIN_ROOT` / `SB_REPO_ROOT` / CWD in wheels), native cross-platform file locking across macOS / Linux / Windows (`lever_secondbrain/runtime/filelock.py`), full recursive-descent Python 3.9/3.10 TOML fallback, AST zero-dependency gate, built-in cross-platform background capture scheduler (`--install-scheduler` / `--uninstall-scheduler`, with automatic `v0.1.0` `engine.*` plist/crontab/task replacement in `v0.1.2`), and automated CI (Linux Python 3.9 & 3.12, Windows Python 3.12, offline Docker Cleanroom) alongside native macOS development verification & manual `.github/workflows/ci-macos.yml` |
| **Two-Tier Retrieval & Unified Read Plane** | Dual SQLite FTS5 (`fts5.sqlite` + `upper_fts.sqlite`), automatic CJK 2-gram fallback, human-voice anti-dilution dual pool, server-side batch synonym merge (`queries=[...]`), 5 semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`), and metadata-only recall auditing |
| **Three-Channel MCP & Multi-Host Access** | Local `stdio` MCP, `--remote` HTTPS proxy, stateless Streamable HTTP `POST /mcp` + `/v1/*` (dual read/ingest token isolation, strict `Origin` 403 DNS-rebinding protection, query-string-stripped & token-redacted access logs, `templates/relay/` configs) |
| **Code-Enforced Write Separation & Governance** | 5-state relative cognition authority (code-locked `AI = auto`, `review-queue.md` proposal queue), fast/slow dual-channel governance (`pref` live preferences + `live-brief.md`, nightly read-only `promote-scan`), and mutable `live-notes/` mirror with one-way freezing |
| **Integrity, Hardening & Defense-in-Depth Privacy** | `01-memory/` prefix SHA-256 tamper-evident chain (anchored inside encrypted backup manifests), three-plane `PlanePolicy` (`immutable`/`curated`/`ephemeral`) with cross-plane `promote`/`suppress`/`unsuppress`/`extract-out`/`redact` transfers, progressive opt-in `soft`/`hard` OS sealing (`lever_secondbrain.runtime.seal`, including macOS `UF_APPEND` / `uchg`), opt-in 1.5-layer curated Git (`init-curated-git`), single `privacy.py` outbound redaction source + extensible `.runtime/privacy_patterns.local.toml` custom domain regexes, structural `ai-stop` & protected-zone hard deny across all readers, `age + zstd` encrypted cold backup with sandbox restore verification |
| **Lifecycle GC & Retrieval Resilience (`v0.2.1` Hardening)** | `sb_trace(mode="daily")` (digest + post-cutoff delta + automatic `live_fallback`), bounded `mode="date"` (`50`/`500` + `group_by_session` + `session_summary`), `views/builder.py` HTTP retry + redact-before-slice + pre-write coordinate verification + curated overwrite protection, safe-by-default global lifecycle GC (`lever_secondbrain.runtime.gc`), lossless `last_user_sha256` cursor compaction, multi-generation log rotation, and read-only `planes`/`seal`/`gc` observability in `health` |
| **Multi-Source Capture, DIY & One-Shot Bootstrap** | 6 Tier-1 built-in host adapters (`claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`) + `apple_notes` + `markdown_archive` + 3-tier zero-core-edit DIY interfaces (`append` / `ingest-jsonl` / `local:` hot plugins) + `check-adapter` sandbox verifier + `lever_secondbrain.runtime.init` bootstrap kit (redacted previews & `.bak` preservation) |

---

## 3. Open Evolution Directions for `v0.2.x+` / `v0.3+` (Driven by Real Bottlenecks)

*(Completed in `v0.1.2`: automatic `v0.1.0` `engine.*` macOS `launchd` plist replacement in `_is_managed_launchd_plist()`, legacy `engine.*` migration hints in `load_local_adapter()` and `deploy_pull.sh`, and unified `secondbrain` wheel packaging.)*

1. **Personal Digital Asset Stream Templates (Built for a Whole Person, Not Just AI Chats):**
   - Provide ready-to-use `streams.toml` + `ingest-jsonl` templates for objective health, exercise, sleep, and finance streams alongside co-axial timeline visualization best practices.
   - Polish lightweight indexing workflows for audio, video, images, and long-term research under `02-spaces/assets/` (`asset://`) and `media://`.
2. **Mainstream Autonomous Personal AI Assistants & General Agent Harnesses (Including OpenClaw):**
   - Beyond existing coding IDE/CLI hosts, expand official native capture adapters and `--install-mcp` support to mainstream autonomous personal AI assistants and general Agent Harness ecosystems — including **OpenClaw** — so personal workflows outside coding terminals flow seamlessly into the same sovereign vault.
3. **External Satellite Adapter Ecosystem & Community Directory:**
   - Maintain a community directory of `check-adapter`-verified satellite adapters (`secondbrain-adapter-<tool>`), encouraging zero-intrusion community extensions for note apps, readers, web clippers, and emerging AI hosts.
4. **Optional Derived Local Vector Cache Plugin (Strictly Disposable & Rebuildable):**
   - Explore a lightweight, opt-in local semantic vector cache behind the already-reserved `engine: fts | hindsight | hybrid` contract (never entering the zero-dependency microkernel, never replacing `01-memory/` plaintext Markdown as source of truth).
5. **Cross-Machine Sync & Edge Experience Polish:**
   - Further streamline read-only edge onboarding, offline fallback, and machine migration scripts across mixed Windows / macOS / Linux setups (building on `pip install lever-secondbrain` and `pipx install lever-secondbrain`).
6. **Project / Workspace Allowlist & Denylist Filtering for Dialogue Sources:**
   - Add per-project and per-workspace path allowlist/denylist filters to mainstream AI coding host adapters, improving work-computer isolation and excluding pure maintenance windows.

---

## 4. Explicit Non-Goals (Long-Term Subtraction Boundaries)

- **No mandatory external database or resident vector daemon** as a prerequisite to run the core;
- **No heavy web admin console, cloud SaaS, or multi-tenant team mode** diluting the single-user sovereign architecture;
- **No core bloat from cramming niche long-tail adapters into the kernel** (handled cleanly via 3-tier DIY interfaces and external satellite repositories);
- **No chasing LLM-as-judge academic memory leaderboards** — rely strictly on reproducible zero-LLM engineering benchmarks (`scripts/bench.py`) and durable real-world usage.
