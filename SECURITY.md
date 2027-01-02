# Security & Privacy Model

SecondBrain is a single-user, local-first personal memory engine. Security and data sovereignty are architectural invariants, not optional add-ons.

## 1. Local Sovereignty & Boundary Model

- **Code vs. personal data separation:** `vault/` and `.runtime/` are permanently gitignored. Personal memories, credentials, cursors, SQLite indexes, and logs never belong in tracked files.
- **Immutable base vs. mutable spaces:** `vault/01-memory/` is strictly append-only (verified by an optional pure-stdlib prefix SHA-256 chain via `lever_secondbrain.safeguards.cli integrity`). `vault/00-principles/` is read-only at runtime. AI writes in `02-spaces/cognition/` are code-locked to `authority: auto` and can never overwrite human `confirmed` or `verified` judgments.
- **Zero telemetry:** SecondBrain makes zero outbound network calls in core mode. External model APIs (`.runtime/models.env`) and remote HTTP hubs (`lever_secondbrain.query.server`) are strictly opt-in.

## 2. Protected Zones & `ai-stop` Hard Deny

- Directories matching protected zone names (configurable and built-in guards in `lever_secondbrain/runtime/privacy.py`) and any entry or file containing `ai-stop` markers are hard-blocked across `query.reader`, `state.fts`, `recall.upper_index`, `capture` adapters, `views`, `knowledge`, and `safeguards`.
- Symlink escapes outside the vault, mount roots, or `.runtime/adapters/` are rejected via `Path.resolve().relative_to()`.

## 3. Honest Limitation of Regex Redaction

- **Regex redaction (`lever_secondbrain/runtime/privacy.py`) is a defense-in-depth safety net, NOT cryptographic isolation.**
- Pattern matching catches common tokens, API keys, phone numbers, email addresses, bank card numbers, and ID patterns before outbound model prompts or logs, but no regex can guarantee 100% recall against arbitrary phrasing, novel credential formats, or domain-specific secrets.
- **Extensible local domain rules:** Users with industry-specific sensitive identifiers (legal docket numbers, HR/client codes, healthcare record IDs, etc.) can copy [`templates/runtime/privacy_patterns.example.toml`](templates/runtime/privacy_patterns.example.toml) to gitignored `.runtime/privacy_patterns.local.toml`. Custom rules apply automatically to outbound redaction, asset admission checks, and `markdown_archive` imports (failing closed if the local TOML or regex is malformed).
- **Operational rule:** Never rely on regex redaction alone to protect medical records, financial originals, private keys, or regulated work secrets. Keep high-sensitivity material permanently inside protected zones, marked with `ai-stop`, or in a strictly local offline vault with no external model API configured.

## 4. Remote Access & Transport Requirements

- `lever_secondbrain.query.server` binds `127.0.0.1` by default and refuses non-loopback binds without a read Bearer token unless `--allow-unauthenticated` is explicitly passed (which emits a loud `WARNING:` on `stderr`).
- **Cross-network or public exposure MUST sit behind a TLS 443 reverse proxy (Caddy / Nginx) or a private encrypted tunnel (WireGuard / Tailscale / SSH).** Never expose plaintext HTTP directly to untrusted networks.
- Read-only and write capabilities use **distinct Bearer tokens** (`SECONDBRAIN_READ_TOKEN` vs. `SECONDBRAIN_INGEST_TOKEN` / `X-SecondBrain-Ingest-Token`). Every HTTP endpoint — including `GET /health`, stateless `POST /mcp`, and all `/v1/*` routes — rejects any `Origin` header (including empty, whitespace-only, `null`, or external origins) with `403 forbidden_origin` (`Cache-Control: no-store`) to defend against DNS rebinding and cross-origin browser probes.
- Per-request pagination and result limits on `/v1/query` (`MAX_QUERY_LIMIT`), `/v1/recall` (`MAX_RECALL_LIMIT_PER_LAYER`, `MAX_RECALL_MEMORY_LIMIT`), `/v1/preflight` (`MAX_PREFLIGHT_LIMIT`), and `/v1/trace` (`MAX_RANGE_TRACE_LIMIT`) are hard-capped server-side to bound response memory and prevent accidental or malicious OOM.
- HTTP server logs strip URL query strings, `/v1/session/<id>` identifiers, tokens, repo paths, and PII; `recall_audit.jsonl` stores metadata only (never query text, note text, or preference values).
- `lever_secondbrain.runtime.init --install-mcp` redacts third-party MCP `env`, `headers`, and credential fields in stdout/JSON dry-run diffs and previews while preserving the exact untouched secrets on disk, and never overwrites an existing initial `.bak` backup on repeated `--apply` runs.

## 5. Work Computer Isolation Guidance

When using SecondBrain on an employer-managed workstation:
1. Keep the primary hub and personal `vault/` on your own personal machine; connect from the work machine in **read-only remote mode** (`POST /mcp` or `lever_secondbrain.mcp.server --remote` with `read_token` only and no `ingest_token`).
2. If you run local capture on a work machine, configure `include_folders` / `exclude_folders` for `apple_notes` and `.secondbrainignore` (plus `metadata/sensitive-skip-manifest.json`) for `markdown_archive` so employer records and secrets never enter your personal vault; per-project workspace allowlist/denylist filtering for coding-host dialogue adapters is tracked on [`docs/ROADMAP.md`](docs/ROADMAP.md).
3. Never store `.runtime/models.env`, backup `age` private keys, or Bearer tokens in cloud-synced folders or shared repositories.

## 6. Local Loopback Threat Model & Vulnerability Response

- **Single-user loopback trade-off (`127.0.0.1`):** By default, `lever_secondbrain.query.server` binds strictly to `127.0.0.1` and allows read-only loopback access without a Bearer token when `SECONDBRAIN_READ_TOKEN` / `--token-file` is omitted. This is an intentional usability trade-off for a single-user personal workstation; any untrusted local process running under your OS account could query the loopback port while the server is running. If you prefer defense-in-depth even on loopback, always set `SECONDBRAIN_READ_TOKEN` (or use local `stdio` MCP instead of an HTTP listener).
- **Strict warning on `--allow-unauthenticated --enable-ingest`:** Never combine `--allow-unauthenticated` with `--enable-ingest` on shared machines or behind reverse proxies. Doing so disables write authentication on loopback and lets any local process append to `/v1/ingest`, `/v1/capture`, or `POST /mcp` (`sb_capture`). Always supply distinct `SECONDBRAIN_READ_TOKEN` and `SECONDBRAIN_INGEST_TOKEN` values whenever `--enable-ingest` is enabled.
- **Reporting a vulnerability:** Please **do not** open a public GitHub issue for security or privacy vulnerabilities (such as path traversal, `ai-stop` bypass, token leakage, or MCP auth flaws). Instead:
  1. Use **GitHub Private Vulnerability Reporting** (Security tab -> "Report a vulnerability") on the repository.
  2. Include the affected module, reproduction steps, and expected vs. actual behavior (using synthetic data only — never real secrets or personal data).
  3. **Response cadence:** SecondBrain is maintained as a focused independent microkernel. Maintainers aim to acknowledge valid private security reports on a best-effort basis (typically within a few days), prioritize fixes for confirmed boundary/privacy bypasses, and coordinate disclosure after a verified patch is ready.
