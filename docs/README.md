English | [简体中文](zh-CN/README.md)

# SecondBrain Documentation Hub

> **Hosted Documentation Site:** [https://lever-lab.github.io/secondbrain/](https://lever-lab.github.io/secondbrain/)
>
> **Full-repository 1:1 bilingual documentation policy:** Every document across the repository is maintained in **English by default** (at root, `docs/`, and `docs/archive/`) with a 1:1 **Simplified Chinese companion** (`README.zh-CN.md`, `docs/zh-CN/`, and `docs/archive/zh-CN/`), enforced automatically by `lever_secondbrain/tests/check_boundaries.py`. Standard repository meta-docs (`CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`) remain English-default.

## Unlock Advanced Capabilities by Scenario

| What You Want to Do | Start Here (Playbook) | Deep Reference |
| --- | --- | --- |
| Track health/life streams, `asset://` deliverables, `media://` mounts (Immich/Zotero/Eagle), or build DIY adapters | [Playbook §4.1 · Four Asset Pillars](USER_MANUAL.md#41-beyond-chat-logs-four-pillars-of-personal-digital-assets) | [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) · [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) |
| Mirror editable notes without polluting `01-memory/`, or safely backfill legacy Markdown archives | [Playbook §4.2 · Live Workspace & Backfill](USER_MANUAL.md#42-immutable-history-ledger-vs-mutable-live-workspace--safe-historical-backfill) | [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) |
| Evolve from one machine to LAN/VPN/HTTPS 443 Remote MCP, isolate a work PC, or migrate hosts | [Playbook §4.3 · Four-Topology Remote & Isolation](USER_MANUAL.md#43-single-machine-to-lan-to-public-internet-four-topology-zero-migration-evolution--work-computer-isolation) | [`DEPLOYMENT.md`](DEPLOYMENT.md) · [`../SECURITY.md`](../SECURITY.md) |
| Run weekly Personal Cognition extraction with zero extra API keys and code-locked AI authority | [Playbook §4.4 · Dual-Mode Cognition & Write Lock](USER_MANUAL.md#44-zero-extra-api-fee-dual-mode-cognition-extraction--code-locked-humanai-write-separation) | [`MODEL_CONFIG.md`](MODEL_CONFIG.md) · [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) |
| Route high-fidelity lookups, wire zero-write `SessionStart` hooks, audit recall misses, and hand off windows cleanly | [Playbook §4.5 · Recall, Hooks & Handoff](USER_MANUAL.md#45-high-fidelity-recall-routing-low-pollution-agent-access--cross-window-handoff) | [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) · [`AGENT_ACCESS.md`](AGENT_ACCESS.md) |
| Govern fast preferences vs. slow principles, prevent rule ossification, and run cross-platform schedules | [Playbook §4.6 · Dual Channels & Anti-Ossification](USER_MANUAL.md#46-eight-tier-concept-boundaries-fastslow-dual-channels--anti-ossification-self-evolution) | [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md) |
| Automate `age` encrypted cold backups anchored to `01-memory/` SHA-256 chain & verify releases safely | [Playbook §4.7 · Encrypted Backup & Safe Ops](USER_MANUAL.md#47-production-grade-encrypted-cold-backup-tamper-evident-anchoring-os-sealing--low-friction-operations) | [`HARDENING.md`](HARDENING.md) · [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) · [`INTERFACES.md`](INTERFACES.md) |
| Prepare a pure human-voice personal corpus for future local fine-tuning/distillation or run a historical decision red-team sandbox | [Playbook §4.8 · Personal Corpus & Decision Sandbox](USER_MANUAL.md#48-future-ready-personal-corpus-for-local-fine-tuningdistillation--personal-decision-sandbox) | [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`../SECURITY.md`](../SECURITY.md) |

---

## Core Entrypoints

| Document (English Primary) | Chinese Companion | Contents |
| --- | --- | --- |
| [`../README.md`](../README.md) | [简体中文](../README.zh-CN.md) | Project purpose, design philosophy, retrieval architecture, benchmark table, and repository boundary |
| [`README.md`](README.md) | [简体中文](zh-CN/README.md) | Full documentation hub, scenario unlock table, and engine module summary |
| [`USE_CASES.md`](USE_CASES.md) | [简体中文](zh-CN/USE_CASES.md) | **Practical use cases & playbooks.** Shared memory across Claude Code/Cursor/Codex, zero-API-key local memory, verifiable chat archiving, and work-PC remote MCP isolation |
| [`COMPARISONS.md`](COMPARISONS.md) | [简体中文](zh-CN/COMPARISONS.md) | **Objective architecture comparisons.** Side-by-side decision guide vs. `mem0`, `Zep`, `Basic Memory`, Obsidian MCP, official MCP memory server, and flat `MEMORY.md` |
| [`USER_MANUAL.md`](USER_MANUAL.md) | [简体中文](zh-CN/USER_MANUAL.md) | **Living user & maintenance manual.** Four-layer agent auto-read, 5 MCP primitives, 3-tier write matrix, maintenance cadence, and **Part 4 Advanced Capabilities Playbook** |
| [`AGENT_ONBOARDING.md`](AGENT_ONBOARDING.md) | [简体中文](zh-CN/AGENT_ONBOARDING.md) | **AI-assisted one-click onboarding guide.** Safe `capture discover`, vault init, FTS5 + upper-index verification, lossless MCP merge, and Day-2 add-ons |
| [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) | [简体中文](zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md) | **Active architecture source of truth.** Two data layers + cross-layer control plane (`00-principles` / `01-memory` / `02-spaces`), 8-tier concept boundaries, 7 hard rules, and unified read/MCP plane |
| [`INTERFACES.md`](INTERFACES.md) | [简体中文](zh-CN/INTERFACES.md) | **Core interface map.** Machine-readable contracts for all 6 pipelines (`store`, `capture`, `query`, `cognition`, `safeguards`, `backup`), `lever_secondbrain.recall.cli`, stdio/HTTP MCP, `SessionStart` hook, and periodic jobs |
| [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) | [简体中文](zh-CN/ADAPTER_AND_DIY_GUIDE.md) | **Format specification & DIY adapter guide.** `sb-mem-v2` contract, `streams.toml`, 3-tier DIY interfaces (`append`, `ingest-jsonl`, `.runtime/adapters/` `local:` hot-loading), 4 `source_kind` matrix, and `check-adapter` |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | [简体中文](zh-CN/DEPLOYMENT.md) | Single/multi-machine deployment (Modes A / B1 / B2a / B2b / C), two-layer scheduled loop matrix, safe release (`deploy_pull.sh`) & sandbox (`smoke_sandbox.sh`), and host migration |

## Deep Module Specs & Roadmap

| Document (English Primary) | Chinese Companion | Contents |
| --- | --- | --- |
| [`ROADMAP.md`](ROADMAP.md) | [简体中文](zh-CN/ROADMAP.md) | **Public engineering roadmap.** Three golden operational loops, `v0.2.x` hardening baseline, explicit non-goals, and `v0.2.x+` / `v0.3+` open evolution directions |
| [`EVOLUTION_AND_ADR.md`](EVOLUTION_AND_ADR.md) | [简体中文](zh-CN/EVOLUTION_AND_ADR.md) | **Architecture Decision Records (ADR) & evolution chronicle.** 13 core ADRs explaining why SecondBrain is built as a zero-dependency two-layer + control-plane microkernel |
| [`HARDENING.md`](HARDENING.md) | [简体中文](zh-CN/HARDENING.md) | **OS hardening, three-plane policy & lifecycle GC.** `PlanePolicy` (`immutable`/`curated`/`ephemeral`), cross-plane `promote`/`suppress`/`extract-out`/`redact`, progressive `soft`/`hard` OS sealing, opt-in 1.5-layer curated Git, NAS WORM contract, and global GC |
| [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) | [简体中文](zh-CN/GOVERNANCE_AND_CHANNELS.md) | Fast/slow dual-channel governance, `00-principles/` boundaries, anti-ossification & rule retirement, in-place relative cognition authority & AI write lock |
| [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) | [简体中文](zh-CN/CAPTURE_DESIGN.md) | `01-memory/` storage (`sb-mem-v2`), 4 core streams + DIY `streams.toml`, 4 source-kind plugins, 12 built-in adapters (`claude_code`, `apple_notes`, `markdown_archive`, etc.) + `local:` plugins, shared denoising, and multi-machine sync |
| [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) | [简体中文](zh-CN/RETRIEVAL_DESIGN.md) | Four lookup patterns, FTS5 v2 (`flock`/atomic rebuild/`filter_version`), companion `assets` recall, unified read/recall plane (`lever_secondbrain/recall/`) & `upper_fts.sqlite` |
| [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) | [简体中文](zh-CN/BACKUP_DESIGN.md) | Encrypted cold backup (`lever_secondbrain/backup/`): `tar + zstd/gzip + age`, GFS retention, `rrsync` NAS mirror, and sandbox restore verification |
| [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) | [简体中文](zh-CN/MEDIA_DESIGN.md) | External multimedia (`media://`) and shared path-safe mount kernel (`lever_secondbrain/media/mounts.py`) reused by `asset://` |
| [`MODEL_CONFIG.md`](MODEL_CONFIG.md) | [简体中文](zh-CN/MODEL_CONFIG.md) | Unified external model config (`.runtime/models.env`, mode 600), `default`/`quality` tiers, and API vs. agent-hosted dual execution |
| [`AGENT_ACCESS.md`](AGENT_ACCESS.md) | [简体中文](zh-CN/AGENT_ACCESS.md) | Natural-language triggering, implicit data-source mapping, single-sentence signpost rule, and cross-copy consistency |
| [`REFERENCES.md`](REFERENCES.md) | [简体中文](zh-CN/REFERENCES.md) | Architectural inspirations (LLM Wiki, Zep/Graphiti, Letta, PARA) and open-source ecosystem reuse boundaries |
| [`CONTROL_PLANE_DESIGN.md`](CONTROL_PLANE_DESIGN.md) | [简体中文](zh-CN/CONTROL_PLANE_DESIGN.md) | Deferred requirement (not scheduled): thin control-plane API & bundled console with mandatory security baseline |

## Read-Only Historical Archive

Retained solely as historical mechanism references from early serial stages; superseded by [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md), [`INTERFACES.md`](INTERFACES.md), [`USER_MANUAL.md`](USER_MANUAL.md), and [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md):

| Document (English Primary) | Chinese Companion | Historical Scope |
| --- | --- | --- |
| [`archive/VIEWS_DESIGN.md`](archive/VIEWS_DESIGN.md) | [简体中文](archive/zh-CN/VIEWS_DESIGN.md) | Historical Stage 2 events & views draft |
| [`archive/KNOWLEDGE_DESIGN.md`](archive/KNOWLEDGE_DESIGN.md) | [简体中文](archive/zh-CN/KNOWLEDGE_DESIGN.md) | Historical Stage 3 cognition & knowledge draft |
| [`archive/SAFEGUARDS_DESIGN.md`](archive/SAFEGUARDS_DESIGN.md) | [简体中文](archive/zh-CN/SAFEGUARDS_DESIGN.md) | Historical Stage 4 safeguards & review draft |

## Engineering, Skills & Template Entrypoints

- [`../CHANGELOG.md`](../CHANGELOG.md): Version history
- [`../AGENTS.md`](../AGENTS.md): Repository rules & public/private boundary
- [`../CONTRIBUTING.md`](../CONTRIBUTING.md): Microkernel governance & external satellite adapter policy
- [`../SECURITY.md`](../SECURITY.md): Threat model, redaction limits & work-computer isolation
- [`../skills/secondbrain/SKILL.md`](../skills/secondbrain/SKILL.md): SecondBrain entry skill (5 semantic primitives)
- [`../skills/secondbrain-memory/SKILL.md`](../skills/secondbrain-memory/SKILL.md): Memory-layer traceback, search, and multi-machine skill
- [`../skills/cognition-extract/SKILL.md`](../skills/cognition-extract/SKILL.md): Dual-mode Personal Cognition extraction skill (`prepare` -> MAP/REDUCE -> `apply`)
- [`../skills/spec-handoff/SKILL.md`](../skills/spec-handoff/SKILL.md): Pollution-free discussion-to-execution handoff skill
- [`../templates/diy/README.md`](../templates/diy/README.md): Runnable DIY scaffolds (`streams.toml`, `sb-entry-v1` JSONL, and all 4 `source_kind` local adapter examples)
- [`../templates/examples/collaboration-methodology.md`](../templates/examples/collaboration-methodology.md): Optional opt-in collaboration methodology reference separated from `00-agent-rules.md`
- [`../templates/plugins/agy-secondbrain/README.md`](../templates/plugins/agy-secondbrain/README.md): Zero-dependency plugin bundle, stdio MCP server & `SessionStart` hook template
- [`../templates/runtime/privacy_patterns.example.toml`](../templates/runtime/privacy_patterns.example.toml): Optional user-defined local PII redaction & admission rules template (copy to `.runtime/privacy_patterns.local.toml`)
- [`../templates/paths.zh-CN.toml`](../templates/paths.zh-CN.toml): Localized Chinese private vault path override (copy to `.runtime/paths.local.toml`)
- [`../lever_secondbrain/runtime/README.md`](../lever_secondbrain/runtime/README.md): Local `.runtime/` directory & config inventory

## Active Engine Modules Summary

- `lever_secondbrain.recall` & `lever_secondbrain.mcp`: unified read/recall plane (`brief`, `recall`, `preflight`, `trace`, `manifest`, `index` over `.runtime/state/upper_fts.sqlite` with read-only `:memory:` fallback) + pure-stdlib stdio MCP server exposing `sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, and two-way-door-only `sb_capture`.
- `lever_secondbrain.state` & `lever_secondbrain.views`: `02-spaces/state/` — FTS5 v2 local search (`flock` + atomic rebuild + `filter_version` + anti-starvation dual pool), mutable `live-notes/` mirror, fast-channel `pref` CLI (`live-brief.md`), optional Hindsight bridge, daily digests, event index, hot memory card, and multi-scale chronological timeline + milestones rollup.
- `lever_secondbrain.knowledge`: `02-spaces/cognition/` & `02-spaces/knowledge/` — zero-truncation direct `01-memory/` reads, dual-mode extraction (`extract` / `prepare`+`apply`), in-place relative authority & AI write lock (`review-queue.md`), anti-false-kill revival, `consolidate` MOC, and `pinned-brief.md`.
- `lever_secondbrain.safeguards`: `02-spaces/safeguards/` — ledger, live checklist, 5-field semantic `audit`, quiet `daily-review` / `monthly-audit`, deterministic `promote-scan`, and `01-memory/` plaintext prefix SHA-256 integrity chain (`integrity.py`).
- `lever_secondbrain.media` & `lever_secondbrain.assets`: shared traversal/symlink-safe mount kernel serving read-only `media://` pointers and external `asset://` deliverables lifecycle (`managed` + `readonly`, zero physical deletion, companion active-asset recall).
- `lever_secondbrain.runtime`: path resolver (`paths.toml`), three-plane policy (`planes.py`), cross-platform OS sealing (`seal.py`), curated promotion & opt-in Git (`curated.py`), lifecycle GC (`gc.py`), machine-readable contracts (`contracts.py`), unified PII redaction & protected-zone/stop-marker hard deny (`privacy.py`), privacy-safe audit (`audit.py`), read-only health check (`health.py`), job locks & ledger (`jobs.py`), and external model loader (`models.py`).
