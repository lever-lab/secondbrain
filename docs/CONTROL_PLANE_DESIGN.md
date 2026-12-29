English | [简体中文](zh-CN/CONTROL_PLANE_DESIGN.md)

# Control Plane & Bundled Console

> See the [Documentation Hub](README.md) for full navigation. Status: **Requirement recorded (2026-12-26); explicitly frozen and not scheduled for implementation.**

This document only records a future requirement and does not authorize implementing an API, Web console, or any frontend right now. Implementation starts only after the SecondBrain core has run stably and the vault owner explicitly confirms entering that phase.

## 1. Intent

Provide a thin, unified control-plane API on top of the existing engine, along with an out-of-the-box bundled console shipped with the open-source project.

The same API also serves as the integration point for external workbenches. Personal workspaces—including an operator's own custom workbench—can call this API to embed SecondBrain status and controls without building a second data path.

One kernel, two consumers:

- The engine remains the sole source of business logic. The API only invokes existing commands and storage without duplicating layer logic.
- The bundled console is an optional shell built on top of this API.
- Other workbenches can skip the bundled console, call the API directly, and customize presentation however they choose.

## 2. Sequencing

1. Stabilize the core first: capture, `02-spaces/state/` daily views and dual indexes, `cognition/` extraction and relative authority governance, `safeguards/` closed loops, and scheduled jobs.
2. Once stability is verified, implement the control-plane API.
3. Once the API is ready, implement the project's bundled, modern console.
4. Do not design a frontend from imagination. Based on real usage during stable operation, select the metrics checked most often and the toggles adjusted most frequently. Do not build flashy buttons nobody uses.

Until Step 1 is complete, this remains solely a documented requirement.

## 3. Expected API Shape

Exact endpoints are not locked yet. The recorded direction consists of four groups, separating reads from writes:

- **Health & Architecture (read-only):** Per-module health across `00-principles`, `01-memory`, and `02-spaces`, latest write timestamps, entry and dual-index statistics, scheduled job health, recent invocation audit summaries, and metadata required to render module data-flow graphs.
- **Model Configuration (controlled write):** Displays the current provider along with `default` and `quality` tiers. Never returns plaintext API keys; status responses may indicate only whether a key is configured. Writes modify only the gitignored local model config while preserving owner-only read/write permissions. May offer a connectivity test.
- **Daily Operational Data:** Recent daily views and timeline status; Personal Cognition authority-bucket counts, hypothesis pool, pending review suggestions, and exclusion feedback; open safeguards ledger items and the live checklist. Any exposed capture or governance actions must go strictly through existing engine CLIs.
- **Controlled Manual Jobs:** Trigger an existing job, return a job ID, and allow polling a concise status summary. Long-running model calls must never block the UI.

## 4. Bundled Console

The bundled console provides an out-of-the-box experience for open-source releases, served by the same local process that hosts the API.

Candidate views to be trimmed after real-world usage:

- Global architecture and scheduled-job overview (backed by `lever_secondbrain.runtime.health --json`).
- First-time model setup: pick a preset, paste a key, and test connectivity.
- Personal Cognition authority governance, hypothesis pool, and pending review suggestions.
- Open safeguards items, live checklist, and principle promotion candidates queue.

Every view must connect to real data. No demo, mock, or placeholder data.

One proposed—but not yet locked—implementation constraint: keep the server on the Python standard library and avoid requiring a Node.js build step for bundled pages, so users can launch it right after cloning without installing extra toolchains.

## 5. Security Baseline (Mandatory)

As soon as work begins on either the API or the console, these rules are mandatory—never optional polish:

- Bind exclusively to `127.0.0.1` by default. Never expose the control plane to the public internet.
- Remote access from other machines must traverse an encrypted private network only; write endpoints and sensitive read endpoints must validate a local bearer token stored in an owner-only read/write file.
- Never return, log, or display plaintext API keys, tokens, or other secrets.
- Configuration writes must land exclusively in the gitignored local runtime directory.
- The console must never become a second writer to the private vault. Every write goes through existing engine commands.

## 6. Explicitly Out of Scope Now

- Do not add API services, web assets, or listening ports in this phase.
- Do not produce frontend mockups.
- Do not alter how existing engine modules run via CLI or MCP.
