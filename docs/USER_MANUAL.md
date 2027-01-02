English | [简体中文](zh-CN/USER_MANUAL.md)

# SecondBrain User & Maintenance Manual

> **Living Manual:** Maintained continuously alongside code changes. Whenever a user-visible CLI, agent trigger rule, read/write boundary, or maintenance workflow changes, this manual and its Chinese twin (`docs/zh-CN/USER_MANUAL.md`) are updated in the same commit.

This manual covers four practical areas:
1. Making every connected AI agent read SecondBrain automatically, reliably, and transparently.
2. Letting a host/steward agent perform routine health checks and controlled maintenance writes without risking the immutable base or principles layer.
3. Keeping the system healthy through a lightweight maintenance checklist and living-doc gate.
4. Unlocking implemented Day-2 advanced capabilities on demand through concrete playbooks.

---

## Part 1 · Stable Auto-Read Across All User Agents

### 1.1 Four-Layer Compensation Mechanism (Why On-Demand Skills Alone Are Not Enough)

On-demand skills (`skills/secondbrain/` and `skills/secondbrain-memory/`) only activate **after** an agent decides it needs SecondBrain. Instead of bloating host global rules with hardcoded private stream names or foreground text badges, combine four lean, orthogonal layers:

1. **Layer 1 — Single-Sentence Stable Host Signpost Rule (always loaded):** paste the one-sentence abstract pointer from [`templates/plugins/signpost-rule.md`](../templates/plugins/signpost-rule.md) into each host's global instruction file. Never hardcode private streams (such as specific note apps) and never add legacy 4-state text badge instructions here.
2. **Layer 2 — Self-Contained Zero-Dependency Plugin Bundle & Lossless MCP Installer (`templates/plugins/`, `lever_secondbrain.runtime.init`):** package `skills/` + MCP server config + `SessionStart` hook into one toggleable unit (`templates/plugins/agy-secondbrain/` for plugin-capable hosts, and `templates/plugins/host-mcp-examples.json` for DSH / Codex / Claude Code / Cursor / WorkBuddy / Qwen Code), or run `python3 -m lever_secondbrain.runtime.init --install-mcp <host> --dry-run|--apply` to losslessly merge `secondbrain` into any existing host config with automatic `.bak` backup.
3. **Layer 3 — Pure-Stdlib Stdio MCP Server (`lever_secondbrain.mcp.server`):** exposes the 5 unified semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) in a single native tool hop over JSON-RPC 2.0 stdio with zero external Python dependencies and dual MCP protocol version negotiation (`2025-03-26` / `2024-11-05`). Hosts without MCP fall back seamlessly to `python3 -m lever_secondbrain.recall.cli` (or `secondbrain recall` / `secondbrain-recall` after `pip install lever-secondbrain` / `pipx install lever-secondbrain`) and the controlled fast-channel CLIs.
4. **Layer 4 — Lightweight Strictly Read-Only `SessionStart` Hook (`lever_secondbrain.runtime.hook` / `secondbrain hook` / `scripts/hook_session_start.py`):** injects only the compact 3-item startup whitelist (dynamic capability one-liner + `live-brief` + `pinned-brief`) into new conversations (`--format plain|json|agy`) with zero disk writes and non-blocking fault tolerance (exits `0` silently if `--require-mount`, `--root`, or `vault/` is absent or read-only `0555`).

> **Unified `secondbrain` CLI & Workspace Resolution (`CWD` / `--root` / `SECONDBRAIN_ROOT`):**
> After `pip install lever-secondbrain` or `pipx install lever-secondbrain`, every `python3 -m lever_secondbrain.<mod>` command below has a concise unified form `secondbrain <subcommand>` (`secondbrain init`, `secondbrain health`, `secondbrain capture`, `secondbrain recall`, `secondbrain mcp`, `secondbrain state`, `secondbrain views`, `secondbrain knowledge`, `secondbrain safeguards`, `secondbrain backup`, `secondbrain hook`, etc.), alongside the 5 direct shortcuts (`secondbrain-init`, `secondbrain-mcp`, `secondbrain-health`, `secondbrain-capture`, `secondbrain-recall`). In wheel/`pipx` installs, commands operate on your **current working directory (`CWD`)** by default (never writing into `site-packages/`); override the workspace anywhere with `--root PATH` (accepted both before and after subcommands), `SECONDBRAIN_ROOT`, or `SB_REPO_ROOT`.

#### Single-Sentence Host Signpost Rule Template

Source: [`templates/plugins/signpost-rule.md`](../templates/plugins/signpost-rule.md). Replace `<SECONDBRAIN_REPO>` with your local live checkout path:

```markdown
- **SecondBrain Signpost:** Whenever a task involves the user's own past conversations, captured notes, prior decisions, live preferences, ongoing projects, or personal records, consult the connected SecondBrain MCP tools (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) — or fall back to `python3 -m lever_secondbrain.recall.cli` under `<SECONDBRAIN_REPO>` when MCP is unavailable — before answering or searching raw local folders directly; skip SecondBrain only for pure general-knowledge questions.
```

#### Zero-Dependency Plugin & Multi-Host MCP Setup

```bash
# 1. Preview & losslessly merge MCP config into your host (preserves all other MCPs, creates .bak)
#    Replace `codex` with your host: claude_code | codex | agy | dsh | workbuddy | qwen | cursor
python3 -m lever_secondbrain.runtime.init --install-mcp codex --dry-run
python3 -m lever_secondbrain.runtime.init --install-mcp codex --apply

# 2. Or inspect self-contained plugin & multi-host MCP templates manually
ls templates/plugins/agy-secondbrain/ templates/plugins/host-mcp-examples.json

# 3. Verify the strictly read-only SessionStart hook directly (use --format agy for native AGY plugins, --format json for Claude Code/generic hosts)
python3 -m lever_secondbrain.runtime.hook --root "<SECONDBRAIN_REPO>" --format agy
python3 scripts/hook_session_start.py --root "<SECONDBRAIN_REPO>" --format json

# 4. Verify skills zero-drift (symlink preferred, or diff after every release)
diff -rq "<SECONDBRAIN_REPO>/skills/secondbrain" "<HOST_SKILLS_DIR>/secondbrain"
diff -rq "<SECONDBRAIN_REPO>/skills/secondbrain-memory" "<HOST_SKILLS_DIR>/secondbrain-memory"
```

> **Cross-platform support (macOS / Linux / Windows):** The Python engine runs natively on Python 3.9+ across macOS, Linux, and Windows with pure-stdlib cross-platform file locking (`lever_secondbrain/runtime/filelock.py`: POSIX `fcntl.flock` and Windows `LockFileEx`/`UnlockFileEx`) and UTF-8 console safeguards (`lever_secondbrain/runtime/stdio.py`). Shell scheduling wrappers under `scripts/` target POSIX (`launchd` / `cron` / `systemd`); on Windows, use the windowless PowerShell templates under [`templates/windows/`](../templates/windows/README.md) (`pythonw.exe` + `lever_secondbrain.capture.cli tick --with-index`). For WorkBuddy on Windows, `lever_secondbrain.runtime.init --install-mcp workbuddy` automatically detects WorkBuddy's bundled Python (`%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\python.exe`) with SQLite FTS5.

> **Cross-machine connection (multi-mode decoupled coexistence — see [`DEPLOYMENT.md`](DEPLOYMENT.md#mode-b-recommended-multiple-machines-and-locations)):**
> 1. **LAN / private encrypted mesh (WireGuard / Headscale / SSH bastion — Mode B1 / B2a):** use **MCP-over-SSH** (`"mcp_over_ssh"` in [`templates/plugins/host-mcp-examples.json`](../templates/plugins/host-mcp-examples.json)), which runs `lever_secondbrain.mcp.server` directly on the single hub over SSH with zero HTTP daemon required.
> 2. **Native Remote MCP over HTTPS 443 (`POST /mcp`, Mode B2b — zero Python, zero repo clone, zero VPN):** place a self-hosted TLS reverse proxy (`templates/relay/`) in front of the hub's `127.0.0.1` `lever_secondbrain.query.server` and paste `"mcp_streamable_http_readonly"` from [`templates/plugins/host-mcp-examples.json`](../templates/plugins/host-mcp-examples.json) directly into any Streamable HTTP MCP host. Omit `X-SecondBrain-Ingest-Token` on read-only edge machines (`"mcp_streamable_http_readwrite"` adds it only when `--enable-ingest` is turned on).
> 3. **Stdio HTTPS proxy fallback (`lever_secondbrain.mcp.server --remote`, Mode B2b):** for hosts that only support stdio MCP, run **`python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid`** (`"mcp_remote_https"` in `host-mcp-examples.json`) on the same hub API with zero local `vault/` required. All modes coexist on the same single primary hub with zero vault migration when switching.

### 1.2 Native MCP Visibility & Background Audit Observability

To observe cross-agent recall cleanly without adding text noise to replies:

1. **Foreground — Native MCP Tool-Call Visibility (Zero Prose Noise):**
   - Every call to `sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, or `sb_capture` appears natively in the host client's tool-call trace, replacing the retired 4-state foreground text badge cleanly.
   - If a turn about past history or notes shows zero MCP tool calls, tighten the host's single-sentence signpost rule or verify that the plugin/MCP server is enabled in that host.
2. **Background — Privacy-Safe Recall & MCP Audit (`.runtime/logs/recall_audit.jsonl`):**
   - Both the stdio MCP server (`module="mcp"`), the stateless Streamable HTTP `/mcp` endpoint (`module="mcp_http"`), `/v1/*` HTTP API (`module="http_api"`), and interactive CLIs (`lever_secondbrain.recall.cli`, `lever_secondbrain.query.cli`, `lever_secondbrain.state.cli query|search|recall|pref`, `lever_secondbrain.knowledge.cli capture|list|brief|confirm|supersede|feedback|unexclude|pin|unpin`) append one structured metadata line per invocation (`ts`, `caller`, `module`, `cmd`, `mode`, `fallback`, `hits`, `ok`, `duration_ms`) without duplicating underlying `recall.*` rows.
   - **Strict privacy invariant:** Raw query strings, capture texts, preference keys/values, matched contents, private paths, and secrets are **never** written to `recall_audit.jsonl`, and `lever_secondbrain.query.server` strips URL query strings from `stderr` access logs (logging only method, path, and status code).
   - **Caller identification:** Auto-detects `agy`, `dsh`, `codex`, `opencode`, or falls back to `cli`; override explicitly via `--caller` / `SB_CALLER=<name>`.
   - **Read-only sandbox safety:** `scripts/hook_session_start.py` performs zero disk writes, and `lever_secondbrain.mcp.server` / `lever_secondbrain.recall.cli` / `lever_secondbrain.runtime.health` degrade gracefully when `.runtime/` or `vault/` is read-only (`0555`) without failing or corrupting stdout.
   - **Inspect recent calls & recall-miss signals:**
     ```bash
     # Compact health check + recent MCP/CLI recall summary (includes zero_hits counter without affecting health status)
     python3 -m lever_secondbrain.runtime.health --recent-reads 10

     # Full structured JSON report (includes recall_audit.zero_hit_recalls / by_caller / by_cmd / recent)
     python3 -m lever_secondbrain.runtime.health --json --recent-reads 10

     # Log a verified real recall miss to the review ledger (objective signal for optional local vector indexing)
     python3 -m lever_secondbrain.safeguards.cli record --fact "<what known memory was missed>" --cause "<why>" --target architecture --failure-class recall_miss

     # Live stream of metadata-only recall audit records
     tail -f .runtime/logs/recall_audit.jsonl
     ```

### 1.3 Daily Unified Primitives (MCP Tools & `lever_secondbrain.recall.cli` Fallback)

Every read and controlled fast-channel write maps to the same 5 semantic primitives:

| Primitive | Native MCP Tool (1-Hop Preferred) | CLI Fallback (Hosts Without MCP) | Door Type |
| --- | --- | --- | --- |
| **Orientation** | `sb_brief(domain?, topic?, format?)` | `python3 -m lever_secondbrain.recall.cli brief [--domain D] [--topic T] [--text\|--json]` | Read-only |
| **Multi-layer recall** | `sb_recall(query?, queries?, layers?, domain?, role?, source?, date_from?, date_to?, stream?, context?, limit_per_layer?, memory_limit?, mode?)` (pass 2-4 synonym variants in `queries`; pass `role="user"` + `context=1` for user quotes without AI dilution) | `python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers ...] [--domain D] [--role R] [--source S] [--from-date D] [--to-date D] [--stream S] [--context N]` | Read-only |
| **Pre-action check** | `sb_preflight(target, limit?)` | `python3 -m lever_secondbrain.recall.cli preflight "<planned action or target>"` | Read-only |
| **Exact traceback** | `sb_trace(mode="session"\|"range"\|"date"\|"daily"\|"get"\|"timeline", limit?, include_delta?, ...)` (`daily` returns digest + delta or `live_fallback`; `range`/`date` default to 50 with `session_summary` on truncation) | `python3 -m lever_secondbrain.recall.cli trace --mode session\|range\|date\|daily\|get\|timeline [--limit N] [...]` | Read-only |
| **Fast-channel capture** | `sb_capture(kind="thought"\|"pref", ...)` | `python3 -m lever_secondbrain.knowledge.cli capture "<thought>"` / `python3 -m lever_secondbrain.state.cli pref set <key> "<val>" --source <agent>` | Two-way door only |

```bash
# Inspect dynamic capability manifest directly via CLI
python3 -m lever_secondbrain.recall.cli manifest [--text|--json]
```

---

## Part 2 · Host / Steward Agent: Read & Controlled Maintenance Writes

All mutations must go through deterministic CLIs under file locks — never hand-edit underlying generated tables, cursors, or indexes. Separate permissions into three explicit tiers:

| Tier | Actor | Door Type | Allowed Operations & Exact Commands | Guardrails & Invariants |
| --- | --- | --- | --- | --- |
| **Tier 1 · Controlled Fast-Channel & DIY Writes** | Ordinary User Agents / Scripts | Two-way door | `python3 -m lever_secondbrain.knowledge.cli capture "<thought>" [--coordinate COORD]`<br>`python3 -m lever_secondbrain.state.cli pref set\|unset\|rollback ... --source <agent>`<br>`python3 -m lever_secondbrain.capture.cli append --stream <stream> --source <src> [...]`<br>`python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream S] [...]` | Only record thoughts, preferences, or explicit user-authored/DIY entries; never store unconfirmed agent inferences. Enforces `ai-stop` / protected-path guards and `sb-mem-v2` validation; never touches `00-principles/` or rewrites `01-memory/`. |
| **Tier 2 · Routine Inspection, Adapter Verification & Derived Refresh** | Host / Steward Agent | Two-way door | `python3 -m lever_secondbrain.runtime.health --recent-reads 10 [--json]`<br>`python3 -m lever_secondbrain.runtime.planes status --json`<br>`python3 -m lever_secondbrain.runtime.seal status --json`<br>`python3 -m lever_secondbrain.capture.cli tick --with-index --json`<br>`python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample <path> --json`<br>`python3 -m lever_secondbrain.state.cli index`<br>`python3 -m lever_secondbrain.recall.cli index`<br>`python3 -m lever_secondbrain.state.cli live-notes list\|status`<br>`python3 -m lever_secondbrain.safeguards.cli integrity verify\|status --json`<br>`python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc`<br>`python3 -m lever_secondbrain.knowledge.cli brief`<br>`python3 -m lever_secondbrain.state.cli pref brief`<br>`diff -rq <SECONDBRAIN_ROOT>/skills/<name> <HOST_SKILLS_DIR>/<name>` | Strictly read-only on `00-principles/` and `01-memory/` (`check-adapter` runs solely inside a disposable temporary sandbox). Derived views/MOCs/briefs/upper index are deterministically recomputable; `integrity verify` and `seal status` are strictly read-only (`0555` safe). Use `lever_secondbrain.runtime.planes suppress|unsuppress` for reversible two-way-door withdrawal/restore and `lever_secondbrain.runtime.gc [status|run|checklist|rotate-logs]` (see [`HARDENING.md`](HARDENING.md)) for log rotation, cursor compaction, and slimming checklists. |
| **Tier 3 · Controlled Governance & Production Maintenance** | Host / Steward Agent (**Explicit Human Approval Required**) | **One-way door** | **Cognition authority:** `python3 -m lever_secondbrain.knowledge.cli confirm\|feedback\|pin\|unpin\|supersede\|unexclude ...`<br>**Curated promotion & live-note freeze:** `python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep\|link\|archive] [--dry-run]`, `python3 -m lever_secondbrain.state.cli live-notes freeze <note_ref> [--stream writing\|note] [--dry-run]`<br>**Opt-in 1.5-layer curated Git:** `python3 -m lever_secondbrain.views.cli init-curated-git [--dry-run] [--json]`<br>**OS sealing & audited surgery:** `python3 -m lever_secondbrain.runtime.seal seal --mode soft\|hard\|off [--dry-run\|--apply]` (explicit `--mode` required when `.runtime/hardening.toml` is unconfigured); `python3 -m lever_secondbrain.runtime.seal unseal --path <rel_md> --reason "<audit reason>" [--dry-run\|--apply]`; `python3 -m lever_secondbrain.runtime.seal extract-out\|redact --coordinate <coord> --reason "<audit reason>" [--dry-run\|--apply]`<br>**01-memory integrity baseline & surgery reseal:** `python3 -m lever_secondbrain.safeguards.cli integrity init` (first-time Genesis baseline); `python3 -m lever_secondbrain.safeguards.cli integrity reseal --path <rel_md> --reason "<audit reason>"` (only after authorized privacy redaction or cleanup)<br>**Slow-channel principles:** review `promote-scan` candidates -> human approves exact diff -> update `sub-principles/` + log in `evolution-log.md`<br>**Historical batch import (`markdown_archive`):** preview first with `python3 -m lever_secondbrain.capture.cli run markdown_archive --src <ARCHIVE_DIR> --rules <RULES_TOML> [--media-mount <MOUNT>] --dry-run --report-json <REPORT_JSON>` (template: `templates/runtime/markdown_archive_rules.example.toml`) -> human approves -> run without `--dry-run` (never scheduled in `capture tick`)<br>**Production release:** `scripts/deploy_pull.sh --plan` -> approve -> `scripts/deploy_pull.sh --apply --auto-rollback`<br>**Scheduling & sources:** edit `.runtime/capture_sources.toml` or `launchd`/`cron` jobs<br>**Cold backup verification:** `python3 -m lever_secondbrain.backup.cli verify ...` and offsite third-copy check | AI must never self-promote cognition authority (code locks AI writes to `authority="auto"`). `00-personal-principles.md` is read-only unless explicitly amended by the human. `integrity reseal` and `seal extract-out`/`redact` fail closed if any unnamed tracked file was tampered (and require root/Admin under `hard` seal). Every production cutover, historical backfill, OS seal mode switch, integrity reseal, scheduler edit, or source toggle requires explicit confirmation before execution. |

---

## Part 3 · Maintenance Page & Living-Doc Gate

### 3.1 Routine Maintenance Cadence

| Cadence | Action | Command / Verification |
| --- | --- | --- |
| **Every Release** | Preview release diff, pull safely with auto-rollback, verify health, verify `SessionStart` hook, and check zero skill/plugin drift across hosts | `scripts/deploy_pull.sh --plan` -> `scripts/deploy_pull.sh --apply --auto-rollback` -> `python3 -m lever_secondbrain.runtime.health --recent-reads 10` -> `python3 scripts/hook_session_start.py --format json` -> `diff -rq` on mounted skills |
| **Weekly** | Check health status (including `01-memory/` integrity chain when initialized), capture source probes, live-notes mirror counts, FTS5 & upper-index freshness (`upper_fts.sqlite`), recent multi-agent MCP/CLI recall balance (`recall_audit.jsonl`), and pending cognition review queue | `python3 -m lever_secondbrain.runtime.health --recent-reads 10`, `python3 -m lever_secondbrain.state.cli live-notes status`, `python3 -m lever_secondbrain.recall.cli index --status`, inspect `vault/02-spaces/cognition/review-queue.md` and `.runtime/state/pinned-brief.md` |
| **Monthly** | Review monthly job status (`monthly-audit`, `rollup-milestones`, `assets-audit`, `media-audit`), OS seal compliance, lifecycle GC slimming checklist (see [`HARDENING.md`](HARDENING.md)), and nightly `integrity-check` + `backup` root anchoring, verify encrypted cold backup in an isolated sandbox, and audit offsite backup availability | `python3 -m lever_secondbrain.runtime.jobs status --locks`, `python3 -m lever_secondbrain.runtime.seal status --json`, `python3 -m lever_secondbrain.runtime.gc checklist --json`, `python3 -m lever_secondbrain.safeguards.cli integrity verify --json`, `python3 -m lever_secondbrain.assets.cli check`, `python3 -m lever_secondbrain.media.cli check --scan-memory --json`, `python3 -m lever_secondbrain.backup.cli verify ...` |
| **Cross-Host Plugin & Signpost Check** | Verify each host still carries the single-sentence signpost rule (`templates/plugins/signpost-rule.md`), zero legacy 4-state badge lines, and a working `lever_secondbrain.mcp.server` entry | Compare host configs against `templates/plugins/` and check `by_caller` / `mcp.*` entries in `lever_secondbrain.runtime.health --recent-reads 10` |

### 3.2 Living Manual Discipline (Mandatory Engineering Gate)

This manual is a **living operational contract**, not an afterthought written before open-source publication:

- Any change that adds, renames, or alters a **user-visible CLI command or flag**, **MCP tool**, **agent trigger or read/write protocol**, **observability surface**, or **maintenance workflow** MUST update both `docs/USER_MANUAL.md` and `docs/zh-CN/USER_MANUAL.md` in the **same commit** (alongside `docs/ROADMAP.md`, `docs/zh-CN/ROADMAP.md`, and `CHANGELOG.md`).
- Keep all examples strictly public-safe: use placeholders such as `<SECONDBRAIN_ROOT>` and `<HOST_SKILLS_DIR>`, zero personal names, zero private paths or IPs, and zero arbitrary numeric quotas (verify with `python3 lever_secondbrain/tests/check_boundaries.py`).

---

## Part 4 · Advanced Capabilities Playbook

Everything below is already shipped in the pure-stdlib kernel and templates. Unlock each capability only when you hit the corresponding real-world bottleneck.

### 4.1 Beyond Chat Logs: Four Pillars of Personal Digital Assets

- **Pain point & mechanism:** AI chat logs are only one slice of personal memory. SecondBrain supports four composable personal-asset pillars on the same plaintext kernel:
  1. **Multi-scale timeline & co-axial objective metrics:** `lever_secondbrain.views.cli timeline` queries yearly timelines and overlays objective `01-memory/` `role=record` life/health streams (`--with-metrics`), while `rollup-milestones` folds `[major]` events into `timeline/milestones.md` with zero LLM calls.
  2. **`asset://` external production deliverables:** register external research docs, designs, or decks in `02-spaces/assets/asset-registry.md` across `managed` and `readonly` mounts (`.runtime/assets_mounts.toml`); retiring a managed asset moves it reversibly to `_trash/` with zero physical deletion, and active matches automatically surface alongside search results.
  3. **`media://` external multimedia pointers:** keep heavy audio/video/image binaries outside the Markdown vault behind traversal-safe logical pointers (`.runtime/media_mounts.toml`) with automated broken-link patrol (`media-audit`). Three proven mount patterns: (a) a standalone external media warehouse, (b) zero-copy read-only bridges to existing Immich / Zotero / Eagle libraries, and (c) a Drop-folder mount for quick intake.
  4. **3-tier zero-core-edit DIY extensibility:** ingest any custom stream via `append` (zero code), `ingest-jsonl` (any language), or `.runtime/adapters/<slug>.py` (`local:<slug>` hot plugins), and verify format, idempotency, and `ai-stop` zero-leakage in an isolated sandbox with `check-adapter`.
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.views.cli timeline --year 2026 --with-metrics --json
  python3 -m lever_secondbrain.assets.cli register --file /path/to/report.md --title "Architecture Note" --category research --mount library
  python3 -m lever_secondbrain.media.cli check --scan-memory --json
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_stream --sample /path/to/sample.json --json
  ```
- **Deep reference:** [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) · [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) · [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.2 Immutable History Ledger vs. Mutable Live Workspace & Safe Historical Backfill

- **Pain point & mechanism:** Continuously edited scratchpads and checklists pollute an append-only history log if dumped as repeated diff snapshots, while legacy Markdown archives often hide sensitive files or migrated timestamps that fabricate fake dates.
  1. **Mutable `live-notes/` mirror + one-way freeze:** `apple_notes` with `sink = "live_notes"` mirrors active notes 1-to-1 into `02-spaces/state/live-notes/` (zero disk writes when unchanged, automatic `upper_fts.sqlite` indexing). Upstream deletions move softly to `_archived/` (never physically deleted, auto-restored if they reappear). Finished notes freeze once and idempotently into `01-memory/` via `freeze_folders` or `live-notes freeze`.
  2. **Privacy-gated historical backfill (`markdown_archive`):** enforces pre-open hard rejection (`.secondbrainignore`, `metadata/sensitive-skip-manifest.json`, symlink escape, mandatory secret scan), recovers authentic creation dates from title/filename/frontmatter (never inventing today's date; undated files skipped by default), and attaches companion audio as `media://` pointers. Explicitly refused by `capture tick` so one-shot imports never run unattended.
  3. **Shared harness denoising (`lever_secondbrain/capture/noise.py`):** linearly strips complete injected XML envelopes and system-prompt headers across stream adapters without false-killing human prose that quotes or discusses XML tags.
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.state.cli live-notes status --json
  python3 -m lever_secondbrain.state.cli live-notes freeze "<note_ref>" --stream writing --dry-run
  python3 -m lever_secondbrain.capture.cli run markdown_archive --src /path/to/archive --rules .runtime/archive_rules.toml --dry-run --report-json /path/to/preview.json
  ```
- **Deep reference:** [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.3 Single Machine to LAN to Public Internet: Four-Topology Zero-Migration Evolution & Work-Computer Isolation

- **Pain point & mechanism:** Moving across personal laptops, home servers, and restricted office machines usually forces brittle file-sync conflicts or risky cloud migrations. SecondBrain keeps **one primary hub** and evolves cleanly across four isomorphic topologies with zero vault migration:
  1. **Mode A (Single machine):** local stdio MCP (`lever_secondbrain.mcp.server`).
  2. **Mode B1 (LAN / WireGuard):** **MCP-over-SSH** directly invoking the hub over encrypted SSH with no HTTP daemon.
  3. **Mode B2a / B2b (Public Internet / Bastion or TLS 443 relay):** SSH bastion tunnel or self-hosted TLS 443 reverse proxy (`templates/relay/` Caddy / Nginx / frp) fronting `127.0.0.1` `lever_secondbrain.query.server`, serving native stateless Streamable HTTP **`POST /mcp`** (zero Python, zero repo clone, zero VPN on edge machines) plus `lever_secondbrain.mcp.server --remote` stdio HTTPS proxy fallback.
  4. **Offline Outbox, Syncthing RO mirror, work-PC isolation & 3-step migration:** offline edge machines queue entries via `lever_secondbrain.capture.sync emit` / `flush` or read a Syncthing read-only mirror (Mode C). On work computers, issue only `read_token` (omit `X-SecondBrain-Ingest-Token`) for strictly read-only recall. Migrating to a new hub takes three steps: copy vault + runtime, run `init` / `health`, and rewire host MCP/schedulers.
- **Minimal entry commands:**
  ```bash
  # Hub server (loopback behind TLS 443 relay templates/relay/, read-only by default)
  SECONDBRAIN_READ_TOKEN=<read-token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765
  # Stdio proxy fallback on hosts without native Streamable HTTP MCP
  python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller edge-laptop
  # Offline outbox emit & flush
  python3 -m lever_secondbrain.capture.sync flush --remote https://hub.example.invalid
  ```
- **Deep reference:** [`DEPLOYMENT.md`](DEPLOYMENT.md) · [`INTERFACES.md`](INTERFACES.md) · [`../SECURITY.md`](../SECURITY.md)

### 4.4 Zero-Extra-API-Fee Dual-Mode Cognition Extraction & Code-Locked Human/AI Write Separation

- **Pain point & mechanism:** Paying separate LLM API bills for periodic cognition distillation adds friction, while letting models freely rewrite personal knowledge pages silently overwrites human conclusions or truncates long periods.
  1. **Zero-extra-API-fee host subscription mode:** alongside direct API `extract`, `prepare` exports sanitized chunks and official prompts so your existing IDE / coding-agent subscription runs light-model MAP + strong-model REDUCE, then `apply` validates and commits atomically—automatically marking `cursor_status = "partial"` if new entries arrived after `prepare`.
  2. **Zero silent drops & strict attribution:** enforces `entries_dropped == 0` with budget-bounded scaling (automatic `single` -> `map-reduce` fallback) and a code-enforced two-track attribution gate verifying every citation points to a real `user` or `note` entry (never `assistant_context` alone).
  3. **5-state relative authority & AI write lock:** pages evolve in place (`auto`, `confirmed`, `verified`, `needs_review`, `superseded`). AI writes are hard-locked to `authority="auto"`; AI revisions to `confirmed`/`verified` pages never touch the page and queue redacted proposals in `review-queue.md`. Structured `reject_noise` exclusions suppress stale rehashes (`excluded_old_evidence`) while allowing strictly newer-date evidence to revive a topic (`revived_from_exclusion`); `consolidate --write-moc` refreshes a read-only authority-partitioned topic index.
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.knowledge.cli prepare --from 2026-12-01 --to 2026-12-07 --out /path/to/external/tmp
  python3 -m lever_secondbrain.knowledge.cli apply --from 2026-12-01 --to 2026-12-07 --input /path/to/external/tmp/result.json
  python3 -m lever_secondbrain.knowledge.cli confirm <page_slug> --coord "<rel_path>#<entry_id>" --pin
  python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc
  ```
- **Deep reference:** [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`MODEL_CONFIG.md`](MODEL_CONFIG.md) · [`INTERFACES.md`](INTERFACES.md) · [`../skills/cognition-extract/SKILL.md`](../skills/cognition-extract/SKILL.md)

### 4.5 High-Fidelity Recall Routing, Low-Pollution Agent Access & Cross-Window Handoff

- **Pain point & mechanism:** Dumping broad transcripts into an agent wastes context and dilutes human statements, while long meandering discussion windows contaminate implementation sessions.
  1. **Four direct lookup routes & range/daily truncation guard:** separate daily overview (`sb_trace(mode="daily")`, automatically combining daily digest + post-cutoff delta or falling back to `live_fallback` when today's digest is absent), topic evolution, verbatim quote (`role="user"` + `context=1`), and full session traceback. `sb_trace(mode="range")` and `sb_trace(mode="date")` default to 50 entries and attach a body-free `session_summary` plus narrowing hint whenever truncated so large ranges never blow up agent context.
  2. **Zero-drift signpost & silent-degrade `SessionStart` hook:** one never-changing signpost sentence (`templates/plugins/signpost-rule.md`) pairs with `scripts/hook_session_start.py`, which performs zero disk writes and exits `0` silently on missing or `0555` read-only mounts.
  3. **Privacy-safe recall audit & empirical vector trigger:** `.runtime/logs/recall_audit.jsonl` logs metadata only (never queries or text). Track `zero_hit_recalls` and `safeguards record --failure-class recall_miss` to decide with hard evidence whether an optional local vector cache is warranted.
  4. **Built-in cross-window handoff (`skills/spec-handoff/SKILL.md`):** compress settled discussions into a structured 6-section spec and hand off cleanly to zero-history execution windows.
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.recall.cli recall "architecture" --alt-query "two-layer" --role user --context 1 --json
  python3 -m lever_secondbrain.recall.cli trace --mode daily --date 2026-12-28 --json
  python3 -m lever_secondbrain.recall.cli trace --mode range --from "2026-12-28 00:00" --to "2026-12-28 23:59" --group-by-session --json
  python3 scripts/hook_session_start.py --root "<SECONDBRAIN_REPO>" --format json
  ```
- **Deep reference:** [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) · [`AGENT_ACCESS.md`](AGENT_ACCESS.md) · [`../skills/spec-handoff/SKILL.md`](../skills/spec-handoff/SKILL.md)

### 4.6 Eight-Tier Concept Boundaries, Fast/Slow Dual Channels & Anti-Ossification Self-Evolution

- **Pain point & mechanism:** Mixing ephemeral preferences, operational lessons, and core principles into one flat file makes rules both slow to adapt and rigid over time.
  1. **8-tier concept boundaries:** strictly separate raw memory, derived state/views, live preferences, personal cognition, domain knowledge, safeguards, leverage/output, and timeless principles (`00-principles/`).
  2. **Fast/slow dual channels:** explicit day-to-day preferences update instantaneously with audit history and one-command rollback (`lever_secondbrain.state.cli pref set` / `rollback`, projected to `live-brief.md`), whereas `00-principles/` stays read-only at runtime and evolves solely via slow-channel `promote-scan` candidates approved by human diff review.
  3. **Anti-ossification & scheduled loops:** checklists retire once graduated into code/automation; repeated consecutive overrides flag stale rules for review. `lever_secondbrain.safeguards.cli audit` runs 5-field semantic audits, paired with the built-in 2-minute incremental capture scheduler (`python3 -m lever_secondbrain.runtime.init --install-scheduler --apply` / `--uninstall-scheduler --apply`, supporting macOS `launchd`, Linux marked `crontab` blocks, and Windows windowless `pythonw.exe` Scheduled Tasks), POSIX (`scripts/jobs/`) nightly/weekly/monthly loops, and a biweekly read-only strong-model self-review prompt.
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.state.cli pref set output.style "concise bullets" --source cli
  python3 -m lever_secondbrain.state.cli pref rollback output.style --source cli
  python3 -m lever_secondbrain.safeguards.cli promote-scan
  python3 -m lever_secondbrain.safeguards.cli audit --date 2026-12-28 --days 28 --dry-run
  ```
- **Deep reference:** [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md)

### 4.7 Production-Grade Encrypted Cold Backup, Tamper-Evident Anchoring, OS Sealing & Low-Friction Operations

- **Pain point & mechanism:** Personal vaults must survive hardware loss, silent tampering, and broken upgrades over decades without depending on proprietary backup apps.
  1. **One-way `age` encrypted cold backup anchored to `01-memory/` SHA-256 chain:** `lever_secondbrain.backup.cli` encrypts snapshots with an `age` public key (the live host never needs the private key), embeds the latest `01-memory/` prefix SHA-256 `integrity` root hash inside `manifest.json`, supports restricted `rrsync` NAS mirrors, restores a decade later in one standard Unix pipeline (`age -d ... | zstd -d | tar -xf -`), and verifies decryption + dual SHA-256 integrity inside an isolated sandbox (`backup verify`).
  2. **Three-plane policy, progressive OS sealing & lifecycle GC (`HARDENING.md`):** `lever_secondbrain.runtime.planes` enforces `immutable`/`curated`/`ephemeral` boundaries; opt-in Consumer `soft` or Pro `hard` sealing (`lever_secondbrain.runtime.seal`, templates in `templates/hardening/`) locks `00-principles/` and `01-memory/` while preserving backfill grace windows; `planes suppress` / `planes unsuppress` support reversible two-way-door withdrawal and restore; and `lever_secondbrain.runtime.gc` handles log rotation, cursor `last_user_sha256` compaction, and read-only slimming checklists without touching `immutable` or `curated` files.
  3. **Safe sandbox & rollback release scripts:** test changes against an isolated copy of real data with `scripts/smoke_sandbox.sh` and upgrade live deployments via `scripts/deploy_pull.sh --plan` -> `--apply --auto-rollback`.
  4. **Resilient runtime & self-verifying gates:** per-source stale-stream probes (`stale_after_hours`), cross-platform atomic file locking (`lever_secondbrain/runtime/filelock.py`), silent scheduler mode (`SB_CAPTURE_QUIET=1` in `scripts/capture_tick.sh`), dead-letter/cursor recovery, custom `.runtime/privacy_patterns.local.toml` PII rules, and four built-in verification gates (`release_audit.py`, `cleanroom_e2e.py`, `check_boundaries.py`, and zero-LLM `bench.py`).
- **Minimal entry commands:**
  ```bash
  python3 -m lever_secondbrain.safeguards.cli integrity checkpoint --json
  python3 -m lever_secondbrain.runtime.seal seal --mode soft --dry-run --json
  python3 -m lever_secondbrain.runtime.gc status --json
  python3 -m lever_secondbrain.runtime.gc run --dry-run --json
  python3 -m lever_secondbrain.runtime.gc checklist --json
  python3 -m lever_secondbrain.runtime.gc rotate-logs --dry-run --json
  python3 -m lever_secondbrain.backup.cli run --json
  python3 -m lever_secondbrain.backup.cli verify --archive /path/to/snapshot.tar.zst.age --identity /path/to/key.txt --json
  scripts/deploy_pull.sh --plan && scripts/deploy_pull.sh --apply --auto-rollback
  ```
- **Deep reference:** [`HARDENING.md`](HARDENING.md) · [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.8 Future-Ready Personal Corpus for Local Fine-Tuning/Distillation & Personal Decision Sandbox

- **Pain point & mechanism:** Most chat histories are unusable as long-term personal training corpora or decision-review baselines because they tangle human voice with verbose AI boilerplate, system-prompt injections, and private credentials. SecondBrain's existing deterministic kernel already builds a clean foundation for both downstream uses without adding bloat:
  1. **Clean, deterministic personal corpus foundation (built in today):** `01-memory/` strictly separates authentic human entries (`role=user` and `role=note`) from `assistant` replies, `import` clippings, and `record` logs; `lever_secondbrain/capture/noise.py` strips harness/system-prompt envelopes; `lever_secondbrain/runtime/privacy.py`, `ai-stop`, protected zones, and `.runtime/privacy_patterns.local.toml` hard-isolate secrets and private material; and `02-spaces/` accumulates high-signal human-`confirmed`/`verified` cognition evolution trails alongside real-world failure/postmortem samples in `safeguards/` (review ledger and checklist). Together, these form a high-purity, verifiable dataset ready for future local personal-model fine-tuning, LoRA/distillation experiments, or personalized evaluation suites.
  2. **Personal decision red-team sandbox:** Before major engineering, career, or life choices, you can combine `00-principles/`, confirmed cognition pages, and past failure trajectories (`sb_preflight` + `sb_recall` + `sb_trace`) to run structured counterfactual and red-team stress tests grounded in your own verifiable history — surfacing blind spots, repeated failure patterns, and principle conflicts before committing.
  3. **Honest scope boundaries:** SecondBrain's microkernel **does not bundle any model-training or fine-tuning framework** (training/distillation pipelines remain external tools consuming sanitized exports), and it **makes zero claims of predicting the future or acting as an oracle** — decision sandboxing is strictly a structured historical stress test anchored in your own recorded evidence.
- **Minimal entry commands:**
  ```bash
  # Export pure human-voice entries in a time window (user/note only, excluding AI replies and noise)
  python3 -m lever_secondbrain.query.cli range --from 2026-01-01 --to 2026-12-31 --role user,note
  # Run a pre-decision historical stress-test query across principles, confirmed cognition, and safeguards
  python3 -m lever_secondbrain.recall.cli preflight "<decision-topic>" --json
  python3 -m lever_secondbrain.recall.cli recall "<decision-topic>" --layers principles,cognition,safeguards --json
  ```
- **Deep reference:** [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`../SECURITY.md`](../SECURITY.md)

## Related Documents

- [`AGENT_ACCESS.md`](AGENT_ACCESS.md): Natural-language trigger, implicit data-source mapping, and cross-copy consistency design decisions.
- [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md): Fast/slow dual-channel governance, relative cognition authority, and principle-layer rules.
- [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md): `sb-mem-v2` format specification, 3-tier DIY interfaces (`append`, `ingest-jsonl`, `.runtime/adapters/` `local:` plugins), and `check-adapter` verification.
- [`DEPLOYMENT.md`](DEPLOYMENT.md): Single/multi-machine deployment, scheduled loop matrix, and release scripts.
- [`INTERFACES.md`](INTERFACES.md): Complete machine-readable pipeline, unified recall, MCP, and CLI contract map.
- [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md): Encrypted cold backup (`age + zstd/gzip`), `rrsync` mirroring, and sandbox restore verification.
