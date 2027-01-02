English | [简体中文](README.zh-CN.md)
<!-- mcp-name: io.github.lever-lab/secondbrain -->

# SecondBrain

[![PyPI](https://img.shields.io/pypi/v/lever-secondbrain.svg)](https://pypi.org/project/lever-secondbrain/)
[![Glama MCP Server](https://glama.ai/mcp/servers/lever-lab/secondbrain/badges/score.svg)](https://glama.ai/mcp/servers/lever-lab/secondbrain)
[![CI](https://github.com/lever-lab/secondbrain/actions/workflows/ci.yml/badge.svg)](https://github.com/lever-lab/secondbrain/actions/workflows/ci.yml)
[![Docs Site](https://img.shields.io/badge/Docs-GitHub%20Pages-0ea5e9.svg)](https://lever-lab.github.io/secondbrain/)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](https://github.com/lever-lab/secondbrain/blob/main/LICENSE)
[![Python 3.9+ Stdlib Only](https://img.shields.io/badge/Python-3.9%2B%20stdlib%20%28CI%203.9%2F3.12%29-3776AB.svg)](https://github.com/lever-lab/secondbrain/blob/main/pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-0%20third--party-2ea44f.svg)](https://github.com/lever-lab/secondbrain/blob/main/scripts/release_audit.py)
[![Platforms](https://img.shields.io/badge/Platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg)](https://github.com/lever-lab/secondbrain/blob/main/.github/workflows/ci.yml)

> **Offload memory, free up thinking.**
>
> **Your sovereign, plain-Markdown shared AI memory, knowledge & digital asset kernel** for **Claude Code, Cursor, Codex, Antigravity (AGY), DSH, WorkBuddy & Qwen Code** — local-first, pure Python 3.9+ standard library, zero third-party packages, zero required API keys. Owned by you forever; open to any AI agent via MCP. · **[Use Cases](https://lever-lab.github.io/secondbrain/docs/USE_CASES/)** · **[Comparisons](https://lever-lab.github.io/secondbrain/docs/COMPARISONS/)** · **[Documentation Site](https://lever-lab.github.io/secondbrain/)** · **[GitHub Repository](https://github.com/lever-lab/secondbrain)**

![SecondBrain 10-second architecture: multi-AI hosts and notes to sovereign Markdown vault to 5 MCP primitives](https://raw.githubusercontent.com/lever-lab/secondbrain/main/docs/assets/workflow-overview.svg)

---

## Why SecondBrain? (30-Second Overview)

Most "AI memory" projects are plugins built **for an agent**. SecondBrain is a minimal sovereign kernel built **for a person**:

1. **A lifelong personal digital asset kernel — not just an AI chat logger.**
   Cross-AI conversations happen to be the most mature first backbone stream today, but the kernel is built to hold **everything that belongs to you**: dialogues, notes, journals, mutable memos (`live-notes/`), objective life & health metric streams (`streams.toml`), and read-only/managed pointers to audio, video, images, and long-term research (`media://`, `asset://`). AI tools and models will come and go; your plain-Markdown vault stays yours forever.
2. **Zero lock-in, zero dependencies, verifiable integrity.**
   Runs on Python 3.9+ standard library alone — no Docker required, no external vector DB daemon, no mandatory LLM API key. Primary records live in append-only `sb-mem-v2` Markdown with exact `rel_path#entry_id` coordinates, an optional pure-stdlib SHA-256 prefix tamper-evident chain, and **code-enforced write separation** (AI writes are locked to `authority: auto` and can never overwrite human-confirmed judgments).
3. **Any AI agent plugs in on your terms.**
   One lightweight stdlib MCP server exposes 5 semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) over local `stdio`, `--remote` HTTPS proxy, or stateless Streamable HTTP `POST /mcp` — letting any coding or desktop agent collaborate around your vault without owning it.

---

## 3-Minute Beginner Quickstart

Pick **one** installation path:

### Option A: PyPI / `pipx` Install (Recommended for End Users)

When installed as a package, `secondbrain` (and its 5 shortcuts `secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, `secondbrain-recall`) operate on your **current working directory (CWD)** by default—never writing into `site-packages/`. You can also override the workspace anywhere via `--root PATH` (before or after any subcommand) or `SECONDBRAIN_ROOT` / `SB_REPO_ROOT`.

```bash
# Install with pipx (or pip / uv tool) — Python 3.9+ required, zero third-party deps
pipx install lever-secondbrain
# Or: pip install lever-secondbrain

# Create or enter your personal vault workspace, then initialize
mkdir -p ~/my-secondbrain && cd ~/my-secondbrain
secondbrain init --json                      # add --lang zh-CN for Chinese folder names
secondbrain init --discover-summary --json   # read-only local agent log discovery
# If local logs exist:
secondbrain capture discover --write-config
secondbrain capture tick --with-index --json
# Or on a clean machine with zero logs, try the isolated sandbox (zero writes to vault/):
# secondbrain init --demo --json
# After any manual write (`secondbrain note`, `secondbrain capture append`, or editing `01-memory/`),
# refresh the 01-memory FTS5 index with `secondbrain state index`:
secondbrain state index
secondbrain recall index --json
secondbrain safeguards integrity init --json
secondbrain health --recent-reads 10
```

### Option B: `git clone` Source Checkout (or Contributors)

```bash
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
# Optional editable install for contributors (requires pip >= 21.3 for PEP 660;
# upgrade pip first if on older macOS system Python: python3 -m pip install --upgrade pip):
#   pip install -e .
python3 -m lever_secondbrain.runtime.init --json
```

---

## One-Sentence AI Auto-Install (Recommended)

**Prerequisites:** Python 3.9+ (stdlib only, zero third-party runtime packages) and `git` (or the repository zip archive if `git` is absent; or `pip install lever-secondbrain` / `pipx install lever-secondbrain`). Zero API keys required.

Paste this single instruction into **Claude Code, Codex, Antigravity (AGY), DSH, WorkBuddy, or Qwen Code** (MCP setup also supports **Cursor** via `--install-mcp cursor`) to initialize SecondBrain from your existing local history:

```text
Clone https://github.com/lever-lab/secondbrain.git locally (if git is unavailable on Windows, download and extract https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip), then follow docs/AGENT_ONBOARDING.md using only deterministic repo CLIs (lever_secondbrain.runtime.init / lever_secondbrain.capture.cli / lever_secondbrain.recall.cli / lever_secondbrain.runtime.health) to initialize the skeleton, discover my existing local agent logs, preview lossless redacted MCP config merging for your current host with --dry-run, preview the built-in 2-minute background auto-capture scheduler with --install-scheduler --dry-run, summarize everything (including immutable 01-memory vs mutable 02-spaces routing, signpost rule, and skills wiring) for my single confirmation, and only after I confirm apply (including --install-scheduler --apply) and verify the full loop.
```

> **Real-Log First-Hydrate by default (always after one confirmation):** On machines with existing local AI chat logs, SecondBrain inspects them read-only first, pauses once for your confirmation, and then hydrates (with an optional `--since-days 30` guardrail for large archives). On a clean machine with zero local history (`empty_local_history`), it automatically offers a strictly isolated sandbox (`secondbrain init --demo` / `python3 -m lever_secondbrain.runtime.init --demo`, inside `.runtime/demo-vault/`, zero writes to `vault/`).

<details>
<summary><strong>Manual 5-Step Install Details (Unified <code>secondbrain</code> CLI &amp; <code>python3 -m</code>)</strong></summary>

> **Placeholder note:** Replace `HOST_NAME` with your actual host name before running — in Windows PowerShell and `cmd`, literal `<`, `>`, and `|` are shell operators and will error if left unreplaced.
> **Unified CLI vs. module mode:** When installed via `pip`/`pipx`, use `secondbrain <subcommand>` (e.g. `secondbrain init`, `secondbrain capture`, `secondbrain recall`, `secondbrain health`, `secondbrain mcp`) or the 5 direct shortcuts (`secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, `secondbrain-recall`). From a source checkout without installing, use `python3 -m lever_secondbrain.<module>` as shown below.

```bash
# 0. Clone the repository and enter its root directory (requires Python 3.9+ and git)
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
# Without git: download & extract https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip

# 1. Initialize blank vault skeleton & check environment (pure stdlib, Python 3.9+)
python3 -m lever_secondbrain.runtime.init --json
# (Use --lang zh-CN for localized Chinese folder names via .runtime/paths.local.toml)

# 2. Discover existing local logs read-only & review redacted previews before writing config
python3 -m lever_secondbrain.runtime.init --discover-summary --json
python3 -m lever_secondbrain.capture.cli discover --write-config

# 3. Initial capture + FTS5 + upper-space index + 01-memory genesis seal + health check
#    (If Step 2 discovered 0 local sources on a fresh machine, skip `tick` and run
#    `python3 -m lever_secondbrain.runtime.init --demo --json` to try the isolated sandbox.)
python3 -m lever_secondbrain.capture.cli tick --with-index --json
python3 -m lever_secondbrain.recall.cli index --json
python3 -m lever_secondbrain.safeguards.cli integrity init --json
python3 -m lever_secondbrain.runtime.health --recent-reads 10

# 4. Preview & losslessly merge MCP config into your host (replace HOST_NAME with one of:
#    claude_code, codex, agy, dsh, workbuddy, qwen, cursor; creates .bak backup and redacts
#    third-party secrets in stdout previews while keeping disk secrets intact)
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --apply

# 5. Preview & enable the built-in 2-minute background incremental capture scheduler
#    (launchd on macOS / marked crontab block on Linux / windowless pythonw.exe task on Windows;
#    remove cleanly anytime with --uninstall-scheduler --apply)
python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run
python3 -m lever_secondbrain.runtime.init --install-scheduler --apply
```

*Windows tip:* If `python3` triggers the Microsoft Store stub or is not found on Windows, substitute `python`, `py -3`, or WorkBuddy's bundled `%USERPROFILE%\.workbuddy\binaries\python\versions\*\python.exe` (see [`docs/AGENT_ONBOARDING.md`](https://lever-lab.github.io/secondbrain/docs/AGENT_ONBOARDING/)). *No local logs yet? Try the isolated sandbox first: `secondbrain init --demo --json` (clean up anytime with `--clean-demo`).*

</details>

<details>
<summary><strong>Upgrading from <code>v0.1.0</code> to <code>v0.1.2</code>? One-Command Automatic Refresh</strong></summary>

Because `v0.1.1+` renamed the Python package from `engine` to `lever_secondbrain`, previously installed `v0.1.0` host MCP entries and background capture schedulers still point to `engine.*` until refreshed. Starting in **`v0.1.2`**, `secondbrain init` (`secondbrain-init`) automatically recognizes and replaces legacy `v0.1.0` configurations on **macOS (`launchd` `io.secondbrain.capture.plist`), Linux (`crontab`), and Windows (Scheduled Tasks)** — no manual plist deletion required:

```bash
# Replace HOST_NAME with: claude_code, codex, agy, dsh, workbuddy, qwen, or cursor
# (Or use `python3 -m lever_secondbrain.runtime.init` from a git clone)
secondbrain init --install-mcp HOST_NAME --dry-run
secondbrain init --install-mcp HOST_NAME --apply

secondbrain init --install-scheduler --dry-run
secondbrain init --install-scheduler --apply
```

</details>

<details>
<summary><strong>Upgrading to <code>v0.2.x</code> (from <code>v0.1.x</code>)? Zero Migration &amp; Opt-In Hardening</strong></summary>

- **Zero vault migration required:** `v0.2.x` is 100% backward-compatible with existing `v0.1.x` vaults (`00-principles/`, `01-memory/`, `02-spaces/`, and `.runtime/`). Update your package (`pipx upgrade lever-secondbrain` / `pip install -U lever-secondbrain`) or pull `main` and keep running.
- **`seal` and `gc` remain disabled / opt-in by default:** When `.runtime/hardening.toml` is absent, OS sealing stays `mode = "off"` (`configured = false`), `secondbrain seal seal` requires an explicit `--mode soft|hard|off` (never silently enabling read-only flags), and `secondbrain gc run` defaults to `--dry-run`.
- **Elevated permissions warning for `hard` sealing:** Consumer `soft` sealing runs unprivileged; enabling Pro **`hard` OS sealing** (`SF_IMMUTABLE`/`SF_APPEND`, `chattr +i/+a`, Windows `icacls` `Administrators`) and installing elevated root/Administrator daemons (`templates/hardening/`) are privileged system operations — review [`HARDENING.md`](https://lever-lab.github.io/secondbrain/docs/HARDENING/) and test with `--dry-run` first.

</details>

<details>
<summary><strong>Day-2 Advanced Capabilities Map (Unlock Only When Needed)</strong></summary>

1. **Beyond AI chats — personal digital asset pillars:** Co-axial timeline (`--with-metrics`), `asset://` deliverables lifecycle, `media://` zero-copy mounts (Immich/Zotero/Eagle), and 3-tier DIY adapters ([Playbook §4.1](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#41-beyond-chat-logs-four-pillars-of-personal-digital-assets) · [`ADAPTER_AND_DIY_GUIDE.md`](https://lever-lab.github.io/secondbrain/docs/ADAPTER_AND_DIY_GUIDE/)).
2. **Immutable history vs. live workspace & safe backfill:** `live-notes/` 1-to-1 mirror with one-way freezing, privacy-gated `markdown_archive` backfill, and shared harness denoising ([Playbook §4.2](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#42-immutable-history-ledger-vs-mutable-live-workspace--safe-historical-backfill) · [`CAPTURE_DESIGN.md`](https://lever-lab.github.io/secondbrain/docs/CAPTURE_DESIGN/)).
3. **Single machine -> LAN -> public Internet & work-PC isolation:** Four zero-migration topologies (`stdio` / SSH / TLS 443 `POST /mcp` / `--remote`), offline Outbox, read-only `read_token` isolation, and 3-step migration ([Playbook §4.3](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#43-single-machine-to-lan-to-public-internet-four-topology-zero-migration-evolution--work-computer-isolation) · [`DEPLOYMENT.md`](https://lever-lab.github.io/secondbrain/docs/DEPLOYMENT/)).
4. **Zero-extra-API-fee cognition extraction & AI write lock:** Host-subscription `prepare`/`apply`, zero silent drops (`entries_dropped == 0`), 5-state relative authority, and `review-queue.md` ([Playbook §4.4](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#44-zero-extra-api-fee-dual-mode-cognition-extraction--code-locked-humanai-write-separation) · [`MODEL_CONFIG.md`](https://lever-lab.github.io/secondbrain/docs/MODEL_CONFIG/)).
5. **High-fidelity recall, low-pollution hooks & cross-window handoff:** 4 lookup modes, `range` truncation guard, zero-write `SessionStart` hook, metadata-only recall audit, and `spec-handoff` ([Playbook §4.5](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#45-high-fidelity-recall-routing-low-pollution-agent-access--cross-window-handoff) · [`RETRIEVAL_DESIGN.md`](https://lever-lab.github.io/secondbrain/docs/RETRIEVAL_DESIGN/)).
6. **8-tier boundaries, dual channels & anti-ossification:** Instant `pref` fast channel vs. read-only `00-principles/` slow channel, rule retirement, 5-field audit, and POSIX/Windows scheduling ([Playbook §4.6](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#46-eight-tier-concept-boundaries-fastslow-dual-channels--anti-ossification-self-evolution) · [`GOVERNANCE_AND_CHANNELS.md`](https://lever-lab.github.io/secondbrain/docs/GOVERNANCE_AND_CHANNELS/)).
7. **Encrypted cold backup, OS sealing, tamper anchoring & safe ops:** `age` public-key snapshots anchored to `01-memory/` SHA-256 chain, opt-in three-plane `soft`/`hard` OS sealing, lifecycle GC, sandbox `backup verify`, `deploy_pull.sh --auto-rollback`, and custom `.runtime/privacy_patterns.local.toml` ([Playbook §4.7](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#47-production-grade-encrypted-cold-backup-tamper-evident-anchoring-os-sealing--low-friction-operations) · [`HARDENING.md`](https://lever-lab.github.io/secondbrain/docs/HARDENING/) · [`BACKUP_DESIGN.md`](https://lever-lab.github.io/secondbrain/docs/BACKUP_DESIGN/)).
8. **Future-ready personal corpus & decision sandbox:** Pure human-voice (`user`/`note`), denoised, privacy-isolated corpus + `confirmed`/`verified` evolution & `safeguards` failure trails for future external fine-tuning/distillation and historical decision red-team stress testing ([Playbook §4.8](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/#48-future-ready-personal-corpus-for-local-fine-tuningdistillation--personal-decision-sandbox) · [`GOVERNANCE_AND_CHANNELS.md`](https://lever-lab.github.io/secondbrain/docs/GOVERNANCE_AND_CHANNELS/)).

</details>

---

## Retrieval by Design: Deterministic Core × Agent Semantic Expansion

A common question is: *"Why no mandatory local vector database?"* — SecondBrain intentionally splits retrieval into three decoupled layers:

1. **Deterministic Local Core (Always On, Zero Cost):** Dual SQLite FTS5 indexes (`fts5.sqlite` for immutable `01-memory/`, `upper_fts.sqlite` for governed `02-spaces/`) with two-stage CJK 2-gram fallback and **dual-pool anti-dilution** (a protected human-voice `user`/`note` pool runs alongside the global pool so long AI replies never starve short personal statements). Fast, reproducible, zero hallucination, zero API cost.
2. **Agent-Side Semantic Expansion (Active Today via MCP):** Instead of running a heavy local embedding stack, conceptual, paraphrased, and cross-language understanding is delegated to the **calling AI agent** you already talk to. The agent expands your intent into synonymous/bilingual keyword variants and sends them in one `sb_recall(queries=[...])` call for server-side merge, deduplication, and authority-ranked partitioning.
3. **Pluggable Derived Vector Interface (Optional & Rebuildable):** The recall contract already reserves `engine: fts | hindsight | hybrid` (and ships a one-way optional bridge). Any future local vector index stays strictly a **disposable derived cache** under `.runtime/state/`, never the source of truth.

*Honest trade-off:* Pure offline semantic discovery without an agent or vector cache is weaker than dedicated embedding search, and multi-query expansion quality depends on the calling agent. In exchange, you get zero embedding maintenance debt, zero model lock-in, sub-5ms P50 lookup, and exact verbatim coordinate traceability.

---

## Architecture & Progressive Disclosure

<details>
<summary><strong>Click to expand Architecture Diagram & 3-Plane Vault Geometry</strong></summary>

```mermaid
flowchart TB
    CP["00-principles/ (Cross-Layer Control Plane)<br/>Read-only at runtime · Human slow-channel governance"]

    subgraph H["Personal Data & Capture Sources"]
        S1["Mainstream AI Hosts (First Built-In Backbone)<br/>claude_code · codex · agy · dsh · workbuddy · qwen"]
        S2["Notes, Archives, Life Streams & DIY<br/>apple_notes · markdown_archive · dialogue · streams.toml · append · ingest-jsonl · local:&lt;slug&gt;"]
    end

    subgraph L1["Layer 1 · 01-memory/ (Single Immutable Base)"]
        M["sb-mem-v2 Plaintext Markdown<br/>4 Core Streams (dialogue / notes / writings / references) + DIY Objective Streams<br/>Append-only · Exact rel_path#entry_id Coordinates · Prefix SHA-256 Chain"]
    end

    subgraph L2["Layer 2 · 02-spaces/ (Recomputable & Governed Spaces)"]
        ST["state/<br/>SQLite FTS5 · Live Prefs · Live Notes · Multi-Scale Timeline"]
        CG["cognition/<br/>5-State Authority (Code-Locked AI=auto) · Hypothesis Pool"]
        SG["safeguards/<br/>Review Ledger · Live Checklist · Integrity · Promotion Queue"]
        EX["Digital Assets & Optional Spaces<br/>assets/ (asset://) · media:// · knowledge/ · leverage/"]
    end

    subgraph MCP["Unified Recall Plane & 3-Channel MCP (Pure Stdlib)"]
        PR["5 Semantic Primitives<br/>sb_brief · sb_recall · sb_preflight · sb_trace · sb_capture"]
        CH["Local stdio MCP · --remote HTTPS Proxy · Stateless Streamable HTTP POST /mcp"]
    end

    S1 --> M
    S2 --> M
    S2 -. "mutable drafts" .-> ST
    CP -. "governs" .-> L1
    CP -. "governs" .-> L2
    M --> ST
    M --> CG
    M --> SG
    ST --> PR
    CG --> PR
    SG --> PR
    EX --> PR
    M --> PR
    PR --- CH
```

- **Default Core Skeleton (`vault/`, local only, gitignored):**
  - `00-principles/`: value-neutral `00-personal-principles.md`, strict data-boundary `00-agent-rules.md` (your own global rules always take precedence), `sub-principles/INDEX.md`.
  - `01-memory/`: 4 core text streams (`dialogue/`, `notes/`, `writings/`, `references/`) + `attachments/` + optional DIY objective streams via `streams.toml` (health, sleep, fitness, finance, etc.).
  - `02-spaces/`: 3 core modules — `state/` (FTS5, live preferences, `live-notes/`, chronological timeline), `cognition/` (5-state relative authority & hypothesis pool), and `safeguards/` (review ledger, live checklist, promotion queue).
- **Optional Spaces (Unlock Anytime):** `02-spaces/assets/` (`asset://` production asset catalog), `02-spaces/knowledge/`, and `02-spaces/leverage/` (drop Markdown files in to auto-join upper-space search).
- **`.runtime/` (local only, gitignored):** cursors, cross-platform file locks, SQLite indexes, integrity chain, metadata-only logs, and optional local overrides (`.runtime/paths.local.toml`, `.runtime/privacy_patterns.local.toml`, `.runtime/models.env`).

</details>

| Dimension | Flat Files (`MEMORY.md` / Obsidian) | Markdown + Vector MCP (e.g., `basic-memory`) | Agent Memory Services (`mem0` / `Zep` / `Letta`) | Closed Lifelog / Cloud Apps | **SecondBrain** |
| --- | --- | --- | --- | --- | --- |
| **Core positioning** | Manual notes | Agent-writable Markdown knowledge graph via MCP | Service memory plugin for an agent | Vendor cloud silo | **Lifelong personal memory & digital asset kernel** |
| **Source of truth** | Plain Markdown | Editable Markdown + SQLite/semantic index | Vector/Graph DB + summarized chunks | Proprietary DB | **Append-only `sb-mem-v2` Markdown + prefix SHA-256 tamper-evident chain** |
| **Data scope** | Manual editing | Agent-authored Markdown notes & relations | Agent conversations via SDK | App-specific logs | **AI dialogues + notes + memos + DIY life streams + `media://`/`asset://`** |
| **Runtime dependencies** | Editor only | Python/uv + SQLite/ORM/MCP/embedding packages | Heavy Python/Node/DB/LLM stack | Closed binary/SaaS | **Python 3.9+ stdlib only (0 third-party packages)** |
| **Epistemology & AI write lock** | None (AI can overwrite notes) | Single mutable note layer (AI edits freely) | Engine rewrites memory freely | Controlled by app | **8-tier epistemology + code-enforced write lock (`00` RO, `01` append-only, `02` AI=`auto`)** |
| **Remote edge access** | File sync conflicts | Local MCP / file sync | Hosted API / cloud | Cloud account | **Single hub: SSH MCP / `--remote` / stateless `POST /mcp`** |

---

## Built-In Adapters & Extensibility Matrix

Built-in adapters are ordered by broad ecosystem reach; any additional host, note app, health tracker, or exporter plugs in without editing core code via 3-tier DIY interfaces (`append`, `ingest-jsonl`, `.runtime/adapters/` `local:<slug>` plugins, or external `secondbrain-adapter-<tool>` satellite repos).

| Adapter | Tier | `source_kind` | Platform / Notes |
| --- | --- | --- | --- |
| `claude_code` | **Tier 1 (Official)** | `stream` | macOS / Linux / Windows (`~/.claude/projects`, sidechain/meta/XML denoising, byte-offset incremental) |
| `codex` | **Tier 1 (Official)** | `stream` | macOS / Linux / Windows (Codex rollout JSONL, `commentary` -> `record`, lossless TOML MCP merge) |
| `agy` | **Tier 1 (Official)** | `stream` | macOS / Linux / Windows (Antigravity `transcript_full.jsonl`, XML unwrap, plugin bundle template) |
| `dsh` | **Tier 1 (Official)** | `stream` | macOS / Linux / Windows (DeepSeek Harness incremental JSONL + `.jsonl.zstd` fallback chain) |
| `workbuddy` | **Tier 1 (Official)** | `stream` | macOS / Windows (WorkBuddy 5.13+ JSONL unwrap, summary/schedule denoising, bundled Python detection) |
| `qwen` | **Tier 1 (Official)** | `stream` | macOS / Linux / Windows (Qwen Code JSONL, `noise.py` denoising, byte-offset incremental, MCP merge) |
| `apple_notes` | **Tier 1 (Official)** | `snapshot_diff` | macOS read-only JXA + offline JSON; supports both `sink="live_notes"` (mutable mirror + one-way freeze) and `sink="local"` |
| `markdown_archive` | **Tier 1 (Official)** | `batch_import` | Cross-platform historical Markdown importer (pre-open privacy gate, real date resolution, `media://` pointers) |
| `dialogue` | **Tier 1 (Official)** | `stream` | Cross-platform generic JSONL dialogue adapter (`GenericDialogueAdapter`) |
| `sb_day1` | **Tier 1 (Legacy compat)** | `stream` | Legacy Day-1 markdown archive importer |
| `gemini` | **Built-in (Best-Effort)** | `stream` | Experimental Gemini export adapter (never blocks core releases) |
| `grok` | **Built-in (Best-Effort)** | `stream` | Experimental Grok archive adapter (never blocks core releases) |
| `local:<slug>` | **DIY / Satellite Plugin** | Any of 4 kinds | Drop-in `.runtime/adapters/<slug>.py` or external satellite repo (`secondbrain-adapter-<tool>`), verified via `check-adapter` |

*(MCP configuration via `--install-mcp` also supports **Cursor** out of the box.)*

---

## Reproducible Zero-LLM Engineering Benchmarks (10k & 100k Scale)

Measured locally with `python3 scripts/bench.py` (zero third-party packages, zero LLM calls, isolated temporary vault, synthetic bilingual English + Chinese `sb-mem-v2` corpus + 14 upper-space documents + `ai-stop` & protected-directory leak canaries).

- **Reference environment:** macOS (`Darwin` arm64), Python `3.9.6`, SQLite `3.54.0` *(wall-clock times vary by CPU, disk I/O, OS, and Python version; run `bench.py` below to measure your own machine)*

| Metric | 10,000 Entries | 100,000 Entries |
| --- | --- | --- |
| Full FTS5 Index Build | **515.0 ms** (19,419 entries/s) | **4,331.9 ms** (23,084 entries/s) |
| Incremental FTS5 Update (+50 entries) | **32.1 ms** | **51.1 ms** |
| Upper-Space FTS5 Index Build (14 docs) | **23.4 ms** | **23.4 ms** |
| `01-memory` SHA-256 Prefix Integrity Init / Verify | **18.6 ms / 20.7 ms** | **17.7 ms / 24.7 ms** |
| FTS5 Search Latency (P50 / P95, 40 queries) | **2.05 ms / 11.03 ms** | **2.16 ms / 57.01 ms** |
| `sb_recall` Multi-Layer Latency (P50 / P95, 40 queries) | **3.01 ms / 12.20 ms** | **3.13 ms / 59.69 ms** |
| SQLite Footprint (`fts5.sqlite` / `upper_fts.sqlite`) | **8.17 MiB / 64.0 KiB** | **79.77 MiB / 64.0 KiB** |
| Peak Traced Python Memory (`tracemalloc`) | **5.93 MiB** | **56.94 MiB** |
| Deterministic Keyword Coordinate Accuracy (`hit@1` / `hit@5` / `MRR`, 20 EN+ZH queries) | **100.0% / 100.0% / 1.0000** | **100.0% / 100.0% / 1.0000** |
| `ai-stop` & Protected-Zone Leaks | **0 / 0** | **0 / 0** |

*Note on accuracy metric:* `hit@1` / `MRR` above verifies deterministic exact-coordinate lexical retrieval over 20 synthetic EN+ZH needles — it is an engineering regression check, not a claim of LLM-free semantic paraphrasing.

Reproduce both scales on your own machine anytime:

```bash
python3 scripts/bench.py --entries 10000
python3 scripts/bench.py --entries 100000
```

---

## License, Security & Open Ecosystem Governance

- **License:** [GNU Affero General Public License v3.0 (`AGPL-3.0`)](https://github.com/lever-lab/secondbrain/blob/main/LICENSE).
  - *License scope in practice:* Running or modifying SecondBrain locally for your own personal use (without distributing it or operating it as a network service for others) carries **zero copyleft disclosure obligation**. The `sb-mem-v2` Markdown format, CLI (`append` / `ingest-jsonl`), and MCP protocol are open process/protocol boundaries — independent external tools communicating across those boundaries remain separate programs.
- **Security & Privacy:** Read [`SECURITY.md`](https://lever-lab.github.io/secondbrain/SECURITY/) (including our honest disclosure on regex redaction limits, custom `.runtime/privacy_patterns.local.toml` rules, and work-computer isolation).
- **Microkernel × Open Ecosystem Governance:** Read [`CONTRIBUTING.md`](https://lever-lab.github.io/secondbrain/CONTRIBUTING/). To keep the core microkernel tiny, coherent, and zero-dependency, core architecture stays maintainer-directed — **bug fixes, security patches, documentation/test improvements, design RFC issues, and external ecosystem integrations are warmly welcomed**. Peripheral data-source adapters (health trackers, note apps, specialized AI hosts) live cleanly as external `secondbrain-adapter-<tool>` satellite repositories verified with `check-adapter` and can be listed in the community directory.
- **Community & Feedback Channels:**
  - **Questions, ideas & DIY extensions:** [GitHub Discussions](https://github.com/lever-lab/secondbrain/discussions)
  - **Bug reports, adapter requests & design RFCs:** [GitHub Issues](https://github.com/lever-lab/secondbrain/issues/new/choose)
  - **Pull requests (bug fixes, docs, tests, ecosystem links):** [GitHub Pull Requests](https://github.com/lever-lab/secondbrain/pulls) (see [`CONTRIBUTING.md`](https://lever-lab.github.io/secondbrain/CONTRIBUTING/))
  - **Security & privacy vulnerabilities (private only):** [GitHub Private Vulnerability Reporting](https://github.com/lever-lab/secondbrain/security/advisories/new) (never open a public issue)
- **Platform Support & CI Verification:** Supports **macOS, Linux, and Windows** on pure Python 3.9+ standard library. macOS is the project's primary native development environment, where the full test suite and benchmarks are continuously verified natively. Public push automatic CI ([`.github/workflows/ci.yml`](https://github.com/lever-lab/secondbrain/blob/main/.github/workflows/ci.yml)) runs **Linux (Python 3.9 & 3.12 with `age`), Windows (Python 3.12), and offline Docker Cleanroom**; the cloud macOS workflow is kept independently at [`.github/workflows/ci-macos.yml`](https://github.com/lever-lab/secondbrain/blob/main/.github/workflows/ci-macos.yml) (`workflow_dispatch` manual trigger) and will be merged back into automatic push triggers once new-organization macOS runner quota stabilizes.
- **Explicit Non-Goals:** No chasing LLM-as-judge academic leaderboards; no mandatory vector DB daemon in the core; no heavy cloud SaaS or multi-tenant team mode; no OS-specific immutable file flags forced into default onboarding.

## Documentation

Full hosted documentation: **[https://lever-lab.github.io/secondbrain/](https://lever-lab.github.io/secondbrain/)**. All documentation is maintained 1:1 bilingually (**English primary by default**, Simplified Chinese companion under `docs/zh-CN/`):

- [`docs/USE_CASES.md`](https://lever-lab.github.io/secondbrain/docs/USE_CASES/) — Practical playbooks (shared memory across Claude Code/Cursor/Codex, zero-API-key local memory, verifiable chat archiving, work-PC remote isolation)
- [`docs/COMPARISONS.md`](https://lever-lab.github.io/secondbrain/docs/COMPARISONS/) — Objective comparison vs. `mem0`, `Zep`, `Basic Memory`, Obsidian MCP, official MCP memory server, and flat `MEMORY.md`
- [`docs/AGENT_ONBOARDING.md`](https://lever-lab.github.io/secondbrain/docs/AGENT_ONBOARDING/) — Deterministic AI-assisted onboarding & lossless MCP setup guide
- [`docs/USER_MANUAL.md`](https://lever-lab.github.io/secondbrain/docs/USER_MANUAL/) — Living user manual & Advanced Capabilities Playbook (auto-read layers, 5 MCP primitives, 3-tier write matrix)
- [`docs/ADAPTER_AND_DIY_GUIDE.md`](https://lever-lab.github.io/secondbrain/docs/ADAPTER_AND_DIY_GUIDE/) — `sb-mem-v2` format specification, 3-tier DIY interfaces, and `check-adapter`
- [`docs/INTERFACES.md`](https://lever-lab.github.io/secondbrain/docs/INTERFACES/) — Machine-readable CLI, MCP, HTTP, and periodic job contracts
- [`docs/ARCHITECTURE_REDESIGN_DRAFT.md`](https://lever-lab.github.io/secondbrain/docs/ARCHITECTURE_REDESIGN_DRAFT/) — Two-layer + control-plane architecture & invariants
- [`docs/HARDENING.md`](https://lever-lab.github.io/secondbrain/docs/HARDENING/) — Three-plane `PlanePolicy`, cross-plane transfers, progressive `soft`/`hard` OS sealing & lifecycle GC
- [`docs/DEPLOYMENT.md`](https://lever-lab.github.io/secondbrain/docs/DEPLOYMENT/) — Single-machine, multi-machine, relay ([`templates/relay/`](https://github.com/lever-lab/secondbrain/tree/main/templates/relay)), and migration guide
- [`docs/ROADMAP.md`](https://lever-lab.github.io/secondbrain/docs/ROADMAP/) — Operational loops, `v0.2.x` baseline, explicit non-goals, and `v0.2.x+` / `v0.3+` directions
- [`docs/README.md`](https://lever-lab.github.io/secondbrain/docs/) — Full documentation hub (scenario routing table, all module specs, ADRs, and archives)
- [`CHANGELOG.md`](https://lever-lab.github.io/secondbrain/CHANGELOG/) — Release history
