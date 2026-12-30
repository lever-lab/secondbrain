English | [简体中文](zh-CN/DEPLOYMENT.md)

# SecondBrain Deployment and Migration Guide

All three modes run the **same code, formats, and protocols**. They differ only in where the single primary vault lives and whether edge machines are attached. Mode A is the default and needs no network.

Prerequisite: Python 3.9+ (standard-library `tomllib` on 3.11+ with built-in stdlib fallback on 3.9/3.10). No third-party packages.

## Connection config (all modes, highly decoupled)

Connection settings live in one local file or in environment variables, so changing computers or hubs never requires code changes. Priority: **CLI flags > environment variables > `.runtime/hub.toml` > defaults**.

```bash
cp templates/runtime/hub.example.toml .runtime/hub.toml   # .runtime/ is gitignored
```

```toml
[hub]
hub_url = "https://hub.example.invalid"   # hub API URL (encrypted channel only)
read_token = "<read-token>"              # read-only query token
ingest_token = "<ingest-token>"          # write token, separate from the read token
machine_id = "edge-example"              # identifier of this machine
```

Environment variables: `SECONDBRAIN_HUB_URL`, `SECONDBRAIN_READ_TOKEN`, `SECONDBRAIN_INGEST_TOKEN`, `SECONDBRAIN_MACHINE_ID`.

## Localized private vault layout (optional)

The open-source template `templates/vault/` uses English folder names (`00-principles/`, `01-memory/dialogue/`, and so on). If a private `vault/` uses localized folder names (for example a Chinese layout with `01-memory` named differently), copy the matching layout file into the local runtime; no code changes are needed:

```bash
cp templates/paths.zh-CN.toml .runtime/paths.local.toml   # .runtime/ is gitignored
```

When `.runtime/paths.local.toml` exists, it overrides the matching paths and stream folders from `lever_secondbrain/paths.toml`.

## Mode A (single machine, default)

```bash
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
cp -R templates/vault vault
python3 -m lever_secondbrain.capture.cli run codex --src <export_dir> --dry-run   # preview
python3 -m lever_secondbrain.capture.cli run codex --src <export_dir>            # store locally
python3 -m lever_secondbrain.query.cli session <session_id>                     # query locally
python3 -m unittest discover -s lever_secondbrain/tests && python3 lever_secondbrain/tests/check_boundaries.py
```

No network config, background service, or token is required.

## Background jobs, concurrency, and resumable operations

The batch jobs (`lever_secondbrain.knowledge.cli extract`, `lever_secondbrain.safeguards.cli audit`, `lever_secondbrain.state.cli sync-hindsight`) share the same resilience contract:

- **Concurrency**: every job takes `--workers N`. The default is `1`; `2` is the hard ceiling, chosen because upstream model pools and the local Hindsight server are shared throughput bottlenecks. Values above `2` are rejected with an explanation.
- **Checkpoints and retries**: per-batch or per-chunk checkpoints live under `.runtime/state/`:
  - `.runtime/state/cognition_extract_cursor.json` for extraction batches,
  - `.runtime/state/safeguards_audit_cursor.json` for audit chunks,
  - `.runtime/state/hindsight_cursor.json` for Hindsight chunks.
  HTTP 429/5xx and transport failures retry with exponential backoff and honor `Retry-After`; when retries are exhausted the command exits non-zero and the cursor remains at the last successful checkpoint so a re-run resumes from there.
- **Hindsight hash cursor**: `hindsight_cursor.json` stores a per-chunk sha256 of the exact sent content and the top-level `chunk_chars` used. Appends and partial edits send only new/changed-hash chunks (`document_id` stays the chunk index, `update_mode=replace`). When a file shrinks, tail documents are deleted via `DELETE /v1/default/banks/{bank}/documents/{document_id}`; if the endpoint is unavailable or the request fails, the IDs are stored in `pending_cleanup` and retried on later runs. Legacy size/mtime cursors migrate conservatively: an unchanged fully synced file fills hashes locally without resending (`filled_hashes_no_send`), an unchanged partial file resumes from the synced prefix (`prefix_resume`), and a changed legacy file resets to chunk 0 under the old prefix logic before continuing hash-aware (`legacy_changed_reset_prefix`). Omitting `--chunk-chars` reuses the cursor's recorded size; for a legacy cursor without it, the old size is inferred only when a unique candidate matches all unchanged files' `chunks_total`, otherwise the report marks `chunk_chars_mismatch` and a real sync exits non-zero without sending (dry-run only reports). An explicit `--chunk-chars` is respected and sets `chunk_chars_changed` when different from the cursor; successful syncs write the actual value back to the cursor.
- **Job ledger and alerts**: `python3 -m lever_secondbrain.runtime.jobs status` reads `.runtime/state/jobs_status.json`. Allowed states are exactly `idle`, `running`, `ok`, `degraded`, and `failed`. Failed items stay isolated in `failed_items` (dead-letter view). A local alert field appears only on `failed` or on the second consecutive `degraded` run; alerts are fields/log lines only and never send messages.
- **Idempotent scheduling**: `scripts/run_locked_job.sh <task> -- <command...>` wraps a job with an exclusive non-blocking `flock` on `.runtime/locks/<task>.lock` and detects stale lock metadata from dead pids before re-acquiring. The repository ships only the template `templates/launchd/com.example.secondbrain-job.plist`; replace its `__PLACEHOLDER__` values and install it locally if you want launchd scheduling.
- **Recent-window gate**: knowledge extraction and safeguards audit treat a window as recent when it spans 7 days or fewer and ends on or after yesterday (the Monday weekly job's `--end <yesterday> --days 7` window passes). Explicit windows ending before yesterday or spanning more than 7 days require `--full-backfill`; default windows (no explicit old window) are unchanged.

## Safe release updates and isolated sandbox smoke tests

When you maintain a separate development checkout and a live production checkout, keep code upgrades decoupled from runtime configuration changes:

- **Isolated sandbox smoke test (`scripts/smoke_sandbox.sh`)**: runs a full `capture -> incremental cursor skip -> full rescan idempotency -> validate_memory_dir -> coordinate read -> FTS5 index` pass inside a disposable temporary vault without touching any live `vault/`:
  ```bash
  scripts/smoke_sandbox.sh --adapter agy --src <source_dir> --tmp-parent <tmp_dir> [--paths-local .runtime/paths.local.toml]
  ```
- **Lock-aware fast-forward pull (`scripts/deploy_pull.sh`)**: defaults to read-only `--plan` (verifies clean working tree, branch, and fast-forward ancestry, then prints pending commits and diff stat). Pass `--apply` to pull fast-forward commits while holding `.runtime/capture_tick.lock` so scheduled ticks skip cleanly, followed by adapter/jobs/boundary/unit-test verification (add `--auto-rollback` to reset `HEAD` to the previous commit if verification fails; gitignored `vault/` and `.runtime/` are never touched):
  ```bash
  scripts/deploy_pull.sh --repo <prod_repo> --plan
  scripts/deploy_pull.sh --repo <prod_repo> --apply --auto-rollback
  ```
- **Three tracked operational loops & health check**: `scripts/capture_tick.sh` now automatically runs incremental `lever_secondbrain.state.cli index` whenever new entries are written and rotates its log; tracked wrappers `scripts/jobs/{nightly,weekly,monthly}.sh` run through `scripts/run_locked_job.sh` into `.runtime/state/jobs_status.json`; inspect everything in one read-only call via `python3 -m lever_secondbrain.runtime.health [--json]`.

## Two-layer scheduled loop matrix

Running **Layer 1** alone gives deterministic capture, zero-lag FTS5 search, nightly digests/safeguards/backups, and weekly cognition extraction with zero vendor lock-in. Adding optional **Layer 2** closes the periodic strong-model self-observation loop while keeping the vault strictly read-only until you approve proposed edits.

### Layer 1: Required deterministic core (built-in, framework-agnostic)

| Loop | Suggested schedule | Entry script | Exact pipeline & outputs | Lock, ledger & health |
| --- | --- | --- | --- | --- |
| Near-real-time capture & FTS5 refresh | Every 2 minutes (`StartInterval=120` or `*/2 * * * *`) | `python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run/--apply` (built-in cross-platform installer) or `scripts/capture_tick.sh` | Runs `lever_secondbrain.capture.cli tick --with-index` across `.runtime/capture_sources.toml` (updating per-source silent-drop probes); whenever `written > 0` or `fts5.sqlite` is missing, refreshes incremental FTS5 index; `--install-scheduler` configures macOS `launchd`, Linux marked `crontab` blocks, or Windows windowless `pythonw.exe` Scheduled Tasks cleanly (reversible via `--uninstall-scheduler --apply`). | `.runtime/capture_tick.lock`, `.runtime/state/capture_sources_status.json` |
| Nightly closeout | Daily off-peak (e.g. `50 23 * * *`) | `scripts/jobs/nightly.sh` | Chains eight steps via `scripts/run_locked_job.sh`: `lever_secondbrain.knowledge.cli capture-scan` -> `lever_secondbrain.views.cli build` (skip with `SB_SKIP_VIEWS=1`) -> `lever_secondbrain.safeguards.cli daily-review` (exit `3` attention preserved without failing the scheduler) -> `lever_secondbrain.safeguards.cli promote-scan` -> `lever_secondbrain.state.cli index` -> `lever_secondbrain.recall.cli index` (`upper-index`) -> conditional `lever_secondbrain.safeguards.cli integrity checkpoint --json` (`integrity-check`, when `.runtime/state/memory_integrity.json` exists) -> conditional `lever_secondbrain.backup.cli run --json` (when `.runtime/backup.toml` exists and `SB_SKIP_BACKUP!=1`). | `.runtime/state/jobs_status.json`, `scheduled_nightly.log` |
| Weekly cognition extraction | Weekly (e.g. Monday `10 0 * * 1`) | `scripts/jobs/weekly.sh` | Runs `lever_secondbrain.knowledge.cli extract --end <yesterday> --days 7` (`executor = "api"`) directly from `01-memory/` over the completed rolling week. Alternatively, run in subscription mode via `prepare` -> MAP/REDUCE -> `apply` (`executor = "agent-hosted"`, see [`INTERFACES.md`](INTERFACES.md) and [`../skills/cognition-extract/SKILL.md`](../skills/cognition-extract/SKILL.md)). | `.runtime/state/jobs_status.json`, `scheduled_weekly.log` |
| Monthly safeguards, timeline & assets closeout | Monthly (e.g. day 1 `0 9 1 * *`) | `scripts/jobs/monthly.sh` | Chains four steps via `scripts/run_locked_job.sh`: dry-run `lever_secondbrain.safeguards.cli monthly-audit` (exit `3` logged cleanly) -> `lever_secondbrain.views.cli rollup-milestones --json` -> `lever_secondbrain.assets.cli check --json` (`assets-audit`, exit `3` logged cleanly) -> `lever_secondbrain.media.cli check --scan-memory --json` (`media-audit`, exit `3` logged cleanly). | `.runtime/state/jobs_status.json`, `scheduled_monthly.log` |

- Install templates from `templates/launchd/` on macOS (or wire the same scripts into `cron` / `systemd` timers on Linux).
- Run `python3 -m lever_secondbrain.runtime.health [--json]` at any time for a single read-only check of Git state, capture freshness, per-source probes, FTS5 lag, job ledger alerts, backup status, and stale locks.

### Layer 2: Optional strong-model self-evolution loop (framework-agnostic)

- **Purpose**: Synthesize cross-week behavioral patterns, capability profile shifts, and recurring workflow friction that rigid scripts cannot see, without auto-mutating your vault.
- **Suggested schedule**: Twice monthly in your local timezone, e.g. `0 20 1,15 * *` (20:00 on the 1st and 15th of each month).
- **Compatible runtimes**: Any scheduled strong-agent runner that can invoke read-only shell commands in the repository root (for example Antigravity Automations, Claude Code / Codex scheduled tasks, or a custom local agent runner).
- **Minimal read-only permission boundary**:
  - **Allowed files (read-only)**: `vault/00-principles/` (principles and `sub-principles/INDEX.md`), `vault/02-spaces/state/` (`live-preferences.md`, `hot-memory.md`, `event-index.md`), `vault/02-spaces/cognition/` (formal cognition pages and hypothesis incubator), and `vault/02-spaces/safeguards/` (ledger, checklist, and promotion candidate queue).
  - **Allowed CLIs / MCP (read-only)**: `python3 -m lever_secondbrain.runtime.health --json --recent-reads 10`, `python3 -m lever_secondbrain.recall.cli brief|recall|preflight|trace|manifest` (or read-only MCP tools `sb_brief`/`sb_recall`/`sb_preflight`/`sb_trace`), `python3 -m lever_secondbrain.safeguards.cli status`, `python3 -m lever_secondbrain.query.cli sessions --date <YYYY-MM-DD>`, and `python3 -m lever_secondbrain.state.cli query "<topic>" --context 1` (drill into `01-memory/` strictly by coordinate when verifying evidence).
  - **Hard prohibitions**: Never modify `vault/`, `00-principles/`, `.runtime/`, or tracked code; never traverse user-excluded protected folders; never read or print secrets/credentials.
- **Portable semimonthly self-review prompt template**:

```text
You are running a strictly READ-ONLY semimonthly SecondBrain self-observation and capability review inside the local repository root.

Boundaries:
- Read only `vault/00-principles/`, `vault/02-spaces/{state,cognition,safeguards}/`, and deterministic read-only CLIs (`lever_secondbrain.runtime.health --json`, `lever_secondbrain.safeguards.cli status`, `lever_secondbrain.query.cli sessions`, `lever_secondbrain.state.cli query` / `lever_secondbrain.query.cli get`).
- Never edit any file, never traverse protected/excluded folders, and never read credentials or secrets.

Evidence & quiet-skip rules:
- Follow a strict 0..N empirical rule: report only observations backed by verifiable in-window `01-memory` coordinates or actual command outputs; zero filler.
- If the period has too few meaningful samples or no verifiable shifts/friction patterns, output a one-line quiet skip note and stop.

Deliverable (concise, reviewable):
1. System health & safeguards pulse (from real CLI output).
2. Observed focus shifts, capability growth, or recurring decision patterns (with exact `01-memory` coordinates).
3. Recurring workflow friction and concrete push-down candidates (`architecture -> script/test -> skill`), plus any promotion candidates ready for human review.
4. Proposed next edits strictly as a reviewable suggestion list — do not write anything until the user explicitly confirms.
```

## Mode B (recommended: multiple machines and locations)

The single primary vault stays on one local 24/7 hub machine; other computers attach as edge machines. **Single-writer invariant**: only the hub writes `vault/` (through its local `writer.py`, `validator.py`, `knowledge/store.py`, and `state/prefs.py`); edge machines never sync `vault/` bidirectionally.

**Multi-mode decoupled coexistence on one primary hub**: Mode A (local), Mode B1 (LAN / private mesh direct), Mode B2a (self-hosted relay tunnel / SSH bastion), and Mode B2b (self-hosted public HTTPS 443 reverse proxy) all talk to the **same single primary hub** and can run simultaneously for different edge devices. On the same hub HTTP server (`lever_secondbrain.query.server`), native stateless **MCP Streamable HTTP (`POST /mcp`)** and stdio **`lever_secondbrain.mcp.server --remote`** coexist cleanly without duplicating business logic or migrating data. **Never expose a plain HTTP port to the public internet**, and do not depend on third-party NAT traversal services.

### Mode comparison: security boundary & prerequisites

| Mode / Transport | Network path | Edge prerequisites | MCP / recall transport | Security boundary & write scope |
| --- | --- | --- | --- | --- |
| **Mode A · Local Single Machine** | Localhost only (no network) | Local `vault/` + Python 3.9+ | Local stdio `lever_secondbrain.mcp.server` or `lever_secondbrain.recall.cli` | Full local access; zero network exposure |
| **Mode B1 · LAN / Private Mesh Direct** | Home/office LAN, self-hosted WireGuard, or Headscale | SSH client + key auth (`BatchMode=yes`); zero local `vault/` or HTTP daemon | **MCP-over-SSH** (`"mcp_over_ssh"`): `ssh <hub-ssh-alias> python3 -m lever_secondbrain.mcp.server --root <HUB_REPO>` | Encrypted by SSH/WireGuard; hub pull over SSH/rsync or edge outbox |
| **Mode B2a · Self-Hosted Relay Tunnel / Bastion** | Self-rented VPS acting as WireGuard relay or SSH jump host (`ProxyJump` / `-L`) | SSH / WireGuard client; zero local `vault/` | **MCP-over-SSH** via bastion, or local SSH port-forward (`http://127.0.0.1:8765`) | Encrypted tunnel end-to-end; works when SSH/UDP outbound is allowed |
| **Mode B2b · Native Remote MCP (`POST /mcp`)** | Self-rented VPS terminating TLS 443 (`Caddy` / `Nginx`) over `frp` / WireGuard / SSH to hub `127.0.0.1:8765` | **Zero Python, zero repo clone, zero VPN** on edge (native Streamable HTTP MCP client only) | **`POST https://hub.example.invalid/mcp`** (`"mcp_streamable_http_readonly"` / `"mcp_streamable_http_readwrite"`) | TLS 443 + `Origin` reject (`403`) + Bearer `read_token` (`401`); read-only by default; `sb_capture` requires BOTH `--enable-ingest` and `X-SecondBrain-Ingest-Token` |
| **Mode B2b · Stdio HTTPS Proxy (`--remote`)** | Same self-hosted TLS 443 reverse proxy to hub `127.0.0.1:8765` | Python 3.9+ + repo code on edge; zero local `vault/` or VPN | **`lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid`** (`"mcp_remote_https"`) | Same TLS 443 + dual-token boundary (`/v1/brief|recall|preflight|trace` + optional `/v1/capture`); fallback for stdio-only hosts |

### Security redlines for Mode B

- **Loopback bind + encrypted transport only**: keep `lever_secondbrain.query.server` bound to `127.0.0.1` behind TLS/SSH/WireGuard. `lever_secondbrain.mcp.server --remote` refuses plaintext `http://` to any non-loopback host by default (use `--allow-insecure-http` or `SECONDBRAIN_ALLOW_INSECURE_HTTP=1` only on a private encrypted WireGuard interface).
- **Default read-only + strict dual-token separation**: `--enable-ingest` is off by default — `POST /v1/ingest` and `POST /v1/capture` return `405 read_only`, while `POST /mcp` remains available in **read-only mode** (rejecting `sb_capture` cleanly with MCP `isError: true`). When `--enable-ingest` is enabled, `ingest_token` must differ from `read_token`: `/v1/capture` requires `Authorization: Bearer <ingest_token>`, and `/mcp` requires **both** `Authorization: Bearer <read_token>` and `X-SecondBrain-Ingest-Token: <ingest_token>` before allowing `sb_capture`. Read-only edge machines omit `ingest_token` completely.
- **DNS Rebinding & method guardrails on `/mcp`**: any request to `/mcp` carrying a non-empty `Origin` header is rejected immediately with `403 forbidden_origin`; non-`POST` methods (`GET`, `DELETE`, `PUT`, `PATCH`) return `405` with `Allow: POST`; response headers include `Cache-Control: no-store`, and `sb_capture` relativizes returned vault paths.
- **Two-way-door fast channel only**: remote `/v1/capture` and `/mcp` `sb_capture` accept only `kind="thought"` and `kind="pref"`; `00-principles/` and one-way-door governance operations are never exposed over HTTP.

### B1. Mode B1 — Direct MCP-over-SSH (LAN / WireGuard / Headscale)

When the edge machine can reach the hub over SSH (key-only auth, `BatchMode=yes`), you do not even need to run an HTTP server for MCP recall:

1. Copy the `"mcp_over_ssh"` block from [`../templates/plugins/host-mcp-examples.json`](../templates/plugins/host-mcp-examples.json) into the edge host's MCP config (on Windows WorkBuddy, set `command` to `C:\Windows\System32\OpenSSH\ssh.exe` or `ssh` with `"type": "stdio"`).
2. Point `<hub-ssh-alias>` in `~/.ssh/config` to the hub's LAN, WireGuard, or bastion address (`ProxyJump` for Mode B2a).
3. For edge log capture, either let the hub pull edge outbox files over SSH/rsync into `.runtime/incoming/<machine_id>/` and run `python3 -m lever_secondbrain.capture.sync ingest`, or enable the hub HTTP API below for `--sink remote`.

### B2. Mode B2 — Hub HTTP API + Self-Hosted HTTPS 443 Relay (`POST /mcp` & `MCP --remote`)

Start the single hub API bound to `127.0.0.1` (serving both `/v1/*` and stateless `POST /mcp`):

```bash
# Read-only (default): POST /mcp serves the 4 read tools and blocks sb_capture;
# POST /v1/ingest and POST /v1/capture return 405 read_only
SECONDBRAIN_READ_TOKEN=<read-token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765

# Read-only plus optional remote ingest & fast-channel capture: tokens must differ
SECONDBRAIN_READ_TOKEN=<read-token> SECONDBRAIN_INGEST_TOKEN=<ingest-token> \
  python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765 --enable-ingest
```

`--token-file` / `--ingest-token-file` can load tokens from files instead of environment variables.

Minimal self-hosted relay templates live under `templates/relay/` (only `/mcp`, `/v1/*`, and `/health` are proxied; all other paths return `404`):

- Tunnel server on VPS (`127.0.0.1:18765` loopback-only proxy bind): [`../templates/relay/frps.example.toml`](../templates/relay/frps.example.toml)
- Tunnel client on the single primary hub (`127.0.0.1:8765` -> VPS `127.0.0.1:18765`): [`../templates/relay/frpc.example.toml`](../templates/relay/frpc.example.toml)
- Caddy v2 TLS 443 reverse proxy: [`../templates/relay/Caddyfile.example`](../templates/relay/Caddyfile.example)
- Nginx TLS 443 reverse proxy (with rate limiting and body caps): [`../templates/relay/nginx-secondbrain.example.conf`](../templates/relay/nginx-secondbrain.example.conf)

```bash
# Mode B2a SSH tunnel example (edge forwards local 8765 to hub 127.0.0.1:8765)
ssh -N -L 8765:127.0.0.1:8765 <user>@<relay-host>
# Edge hub_url = "http://127.0.0.1:8765" (encrypted inside SSH; loopback allowed without --allow-insecure-http)

# Mode B2b option 1 (recommended): Native Remote MCP over Streamable HTTP (zero Python, zero clone, zero VPN)
# Paste "mcp_streamable_http_readonly" (or "mcp_streamable_http_readwrite") from
# templates/plugins/host-mcp-examples.json pointing at https://hub.example.invalid/mcp

# Mode B2b option 2 (stdio-only host fallback): Pure-stdlib stdio MCP proxy ("mcp_remote_https")
python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller workbuddy
```

### B3. Configure edge machines

- **Native `POST /mcp` edge**: paste `"mcp_streamable_http_readonly"` from [`../templates/plugins/host-mcp-examples.json`](../templates/plugins/host-mcp-examples.json) directly into the host's MCP config (no Python, no repo checkout, no `.runtime/` required). Add `"X-SecondBrain-Ingest-Token"` (`"mcp_streamable_http_readwrite"`) only on trusted edge machines that should allow fast-channel `sb_capture`.
- **CLI / `--remote` stdio edge**: copy and fill in `.runtime/hub.toml` as above (or pass `SECONDBRAIN_HUB_URL` / `SECONDBRAIN_READ_TOKEN` via host MCP `env`). Query-only machines must omit `ingest_token`. Edge machines running `lever_secondbrain.mcp.server --remote` do not require a local `vault/` or `.runtime/` directory.

### B4. Capture on edge machines

```bash
# Send straight to the hub; if the hub is unreachable the batch falls back to the local outbox (zero loss)
python3 -m lever_secondbrain.capture.cli run codex --src <export_dir> --sink remote

# When the network is back, push queued outbox packets; flushed files move to outbox/_flushed/
python3 -m lever_secondbrain.capture.sync flush --dry-run
python3 -m lever_secondbrain.capture.sync flush

# Or always queue to the outbox and let a file sync tool deliver to the hub's incoming/<machine_id>/; on the hub:
python3 -m lever_secondbrain.capture.cli run codex --src <export_dir> --sink outbox
python3 -m lever_secondbrain.capture.sync ingest
```

Remote ingest only drops the batch into the hub's `.runtime/incoming/<machine_id>/`; the hub's single `writer.py` then writes it idempotently and `validator.py` checks it.

### B5. Query & MCP recall from edge machines (pick one)

```bash
# Option 1 (recommended for Streamable HTTP hosts): zero-Python native Remote MCP at https://hub.example.invalid/mcp
# See "mcp_streamable_http_readonly" / "mcp_streamable_http_readwrite" in templates/plugins/host-mcp-examples.json

# Option 2 (LAN / private mesh or stdio-only hosts): MCP-over-SSH (B1/B2a) or --remote HTTPS proxy (B2b)
python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller edge

# Option 3: remote read-only query CLI (uses hub_url and read_token)
python3 -m lever_secondbrain.query.cli --remote https://hub.example.invalid session <session_id>
python3 -m lever_secondbrain.query.cli search "<keyword>"      # uses the hub automatically when hub_url is configured; --local forces local

# Option 4: Syncthing read-only mirror: hub vault/ is Send Only, edge is Receive Only, then query locally
python3 -m lever_secondbrain.query.cli --local session <session_id>
```

### B6. Zero-migration mode switching guide

Because every mode shares the exact same `vault/`, `lever_secondbrain.recall.service`, and 5 semantic tools (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`), switching transport modes requires **zero vault migration and zero code changes**:

- **Mode A -> Mode B1 (LAN / WireGuard)**: keep the hub untouched; add `"mcp_over_ssh"` on the edge machine pointing at `<hub-ssh-alias>`.
- **Mode B1 -> Mode B2b (Public HTTPS 443 Relay)**: start `lever_secondbrain.query.server` on hub `127.0.0.1:8765`, wire `templates/relay/` (`frp` / WireGuard + `Caddy` / `Nginx`), and switch the edge MCP entry to `"mcp_streamable_http_readonly"` (or `"mcp_remote_https"` for stdio-only hosts). Existing B1 SSH edges keep working unchanged at the same time.
- **Mode B2b -> Mode B1 / Mode A (retire relay)**: stop `frpc` / reverse proxy and point the edge host back to `"mcp_over_ssh"` or local stdio MCP; zero vault files or indexes change.

## Mode C (fallback, not recommended)

Only if you have no local machine running 24/7 and still need multi-device access, host the primary vault on a self-rented private cloud server. Setup is identical to the Mode B hub. Note that memory data then lives on cloud disks, so assess the privacy boundary yourself, and consider ongoing rental cost. Prefer Mode A or B.

## Moving to a new computer or moving the hub (3 steps)

### Replace a capture machine (edge)

1. Clone the repository on the new computer.
2. Copy `templates/runtime/hub.example.toml` to `.runtime/hub.toml` and fill in the same `hub_url`, tokens, and a new `machine_id`.
3. Run `python3 -m lever_secondbrain.query.cli sessions` to confirm the hub is reachable, then keep capturing with `--sink remote`. If the old edge still has an unflushed outbox, run `sync flush` there first.

### Move the single primary vault to a new machine

1. Stop writes and the API on the old hub, then copy its `vault/` completely to the same location on the new hub (also copy unprocessed `.runtime/incoming/` and `.runtime/outbox/` if any). If the vault uses a localized layout, copy `.runtime/paths.local.toml` too.
2. Start the API on the new hub as in B1 (read-only or `--enable-ingest`) and set up the encrypted relay.
3. On each edge machine, only change `hub_url` (and the relay address) in `.runtime/hub.toml`; no code changes. Spot-check consistency with `python3 -m lever_secondbrain.query.cli sessions`.
