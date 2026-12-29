English | [简体中文](zh-CN/MODEL_CONFIG.md)

# External Model Configuration

> See the [Documentation Hub](README.md) for full navigation. Status: **Finalized and generalized (supports any OpenAI-compatible endpoint and generic custom request headers).**

> **Core loop works with zero models**: Capture, FTS5 search, upper-layer indexing, all 5 MCP primitives, the tamper-evident integrity chain, and encrypted cold backups **do not depend on any external model**. When `.runtime/models.env` is absent, `lever_secondbrain.runtime.health` remains green `OK`.

You only need to configure this file if you want to run `02-spaces/state/` (daily digests and event views), `02-spaces/cognition/` (standalone API-mode weekly cognition extraction), or `02-spaces/safeguards/` (semantic `audit`) automatically.

## 1. Unified Local Configuration File

- Path: `.runtime/models.env` (inside the gitignored `.runtime/` directory).
- Format: one `KEY=value` per line; lines starting with `#` are comments. Switching providers or models requires zero code changes.
- Permissions: `chmod 600` (owner-readable/writable only).

## 2. Two Tiers & Generic Custom Request Headers

| Tier | Purpose | Required |
| --- | --- | --- |
| `default` | Routine tasks, such as daily `02-spaces/state/` view generation | Required when external models are enabled |
| `quality` | Quality-critical tasks, such as weekly `02-spaces/cognition/` extraction and 5-field semantic `audit` in `safeguards/` | Optional. Missing fields **fall back per-field to `default`** |

Each tier has three base settings plus an optional custom headers setting:

```bash
SB_MODEL_DEFAULT_BASE=     # OpenAI-compatible API base URL (without /chat/completions)
SB_MODEL_DEFAULT_KEY=      # API key for the provider
SB_MODEL_DEFAULT_MODEL=    # Model name
# Optional: JSON key-value dict; supports {uuid} placeholder (replaced with a fresh UUID hex per request)
# SB_MODEL_DEFAULT_HEADERS='{"X-Request-Session":"ses_{uuid}"}'

SB_MODEL_QUALITY_BASE=     # Optional
SB_MODEL_QUALITY_KEY=      # Optional
SB_MODEL_QUALITY_MODEL=    # Optional
# SB_MODEL_QUALITY_HEADERS='{"X-Request-Session":"ses_{uuid}"}'
```

- The engine never hardcodes domains or proprietary settings for any specific commercial vendor. Any aggregating gateway or proxy requiring custom routing or session headers is declared generically via `SB_MODEL_DEFAULT_HEADERS` / `SB_MODEL_QUALITY_HEADERS` (and optional `SB_VIEWS_HEADERS` for the `views` layer).
- When `python3 -m lever_secondbrain.runtime.models` prints a non-sensitive summary, it displays only `custom_header_keys` (the list of header names) and never prints API keys or header values.

## 3. Generic Provider Presets

Copy one of the blocks below into `.runtime/models.env` and replace the key placeholder. The `quality` tier uses the exact same block with `DEFAULT` replaced by `QUALITY`.

### Any OpenAI-Compatible Endpoint / Self-Hosted Aggregating Gateway
```bash
SB_MODEL_DEFAULT_BASE=https://api.example.invalid/v1
SB_MODEL_DEFAULT_KEY=<your-api-key>
SB_MODEL_DEFAULT_MODEL=<model-name>
# Uncomment below if the upstream gateway requires per-request session or routing headers:
# SB_MODEL_DEFAULT_HEADERS='{"X-Session-Id":"ses_{uuid}"}'
```

### Google Gemini (OpenAI-Compatible Endpoint)
```bash
SB_MODEL_DEFAULT_BASE=https://generativelanguage.googleapis.com/v1beta/openai
SB_MODEL_DEFAULT_KEY=<your-gemini-api-key>
SB_MODEL_DEFAULT_MODEL=gemini-pro-latest
```

### Local Ollama (Fully Offline)
```bash
SB_MODEL_DEFAULT_BASE=http://127.0.0.1:11434/v1
SB_MODEL_DEFAULT_KEY=ollama
SB_MODEL_DEFAULT_MODEL=<local-model-name>
```

Ollama does not validate the API key, but the field must be non-empty—any placeholder value works.

## 4. Quick Setup (3 Steps)

1. Create the file:
   ```bash
   touch .runtime/models.env
   ```
2. Open the file and paste one preset block from Section 3; add a `quality` block as well if desired.
3. Paste your API key into the placeholder, then tighten file permissions:
   ```bash
   chmod 600 .runtime/models.env
   ```

## 5. Security Rules

- `.runtime/` is gitignored. Never commit `.runtime/models.env`, and never copy it into `vault/`, docs, or logs.
- Keep permissions at `chmod 600`.
- Never print, echo, or paste API keys or sensitive custom headers in chat, issues, or command output. Always use placeholders in docs and examples.
- Keys stay only on the machine that executes model calls and are never synced through Git.

## 6. Compatibility with Legacy `SB_VIEWS_*` Variables

The `lever_secondbrain.views` generator remains compatible with legacy `SB_VIEWS_API_BASE`, `SB_VIEWS_API_KEY`, `SB_VIEWS_MODEL`, and optional `SB_VIEWS_HEADERS`, falling back to the unified `default` tier and `.runtime/views.toml` (`api_base`, `model`) when unset.

Mapping used by the loader:

| Legacy Variable | Unified Setting |
| --- | --- |
| `SB_VIEWS_API_BASE` | `SB_MODEL_DEFAULT_BASE` |
| `SB_VIEWS_API_KEY` | `SB_MODEL_DEFAULT_KEY` |
| `SB_VIEWS_MODEL` | `SB_MODEL_DEFAULT_MODEL` |
| `SB_VIEWS_HEADERS` | `SB_MODEL_DEFAULT_HEADERS` |

- The loader (`lever_secondbrain/runtime/models.py`) automatically reads `.runtime/models.env`; no command needs to `source` the file beforehand. Process environment variables take precedence over file values within the same tier.
- Resolution order for each Layer `02` (`02-spaces/`) field: explicit `SB_VIEWS_*` in process environment -> `default` tier (process environment, then `.runtime/models.env`) -> legacy `SB_VIEWS_*` lines retained in `.runtime/models.env` -> `.runtime/views.toml`.
- Cognition extraction (`lever_secondbrain.knowledge`) and safeguards semantic audit (`lever_secondbrain.safeguards.audit`) use the `quality` tier; any field missing from `quality` (including `headers`) falls back per-field to the `default` tier.
- `SB_MODEL_DEFAULT_API_BASE` / `SB_MODEL_DEFAULT_API_KEY` (and the corresponding `QUALITY` names) are also supported as aliases.
- Inspect the resolved configuration without printing keys via `python3 -m lever_secondbrain.runtime.models`, which outputs the endpoint URL, model name, whether a key is present, custom header key names, and the source of each value.

## 7. Dual Execution Modes (Standalone API vs. Host Coding Agent Subscription)

If you prefer to run Personal Cognition extraction through your primary coding agent subscription (Antigravity, Claude Code, Codex, or another agent host), you do not need a separate API key for extraction:

- **Standalone API mode (`executor = "api"`)**: Configure `.runtime/models.env` as shown above and run `python3 -m lever_secondbrain.knowledge.cli extract ...` directly (`scripts/jobs/weekly.sh` uses this mode by default).
- **Host coding agent subscription mode (`executor = "agent-hosted"`)**: Requires no extraction API key; executes via the deterministic `prepare` -> light-model MAP / strong-model REDUCE -> `apply` contract. See [`INTERFACES.md`](INTERFACES.md) and [`../skills/cognition-extract/SKILL.md`](../skills/cognition-extract/SKILL.md) for details. Both modes share the same `entries_dropped == 0` hard validation, coordinate verification, privacy redaction, and cursor / `jobs_status.json` accounting.
