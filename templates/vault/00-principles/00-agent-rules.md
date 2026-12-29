# Agent Rules

> SecondBrain vault data-boundary rules for every AI agent operating on this vault.
> **Precedence**: Your own personal principles (`00-personal-principles.md`) and host-level
> agent rules (such as `CLAUDE.md`, `AGENTS.md`, or workspace instructions) always take
> precedence over any framework template or optional example. This file intentionally defines
> only SecondBrain storage, privacy, and write-authority boundaries so it never conflicts with
> your existing collaboration style.

## 1. Read / Write Permission Matrix

| Layer | Path | Agent Permission | Rule |
| --- | --- | --- | --- |
| Constitution | `00-principles/` | Read-only | Never edit, overwrite, or append directly; submit evidence-backed candidates through `02-spaces/safeguards/` for human review. |
| Raw Memory | `01-memory/` | Append-only via CLI | Never rewrite, edit, or delete historical entries; write only through the single capture socket (`lever_secondbrain.capture.writer`). |
| Derived & Live Spaces | `02-spaces/` | Controlled write | Keep recomputable views distinct from live state; never overwrite human `confirmed` / `verified` cognition; preserve provenance coordinates. |
| External Private Zones | Outside the vault | Hard deny | Never traverse, index, summarize, or copy credentials, secrets, or sensitive third-party/client/financial originals. |

## 2. Privacy, Protected Zones & `ai-stop` Hard Deny

- Never print, log, commit, or transmit API keys, tokens, passwords, or private credentials.
- Keep sensitive third-party records, personal identifiers, and raw financial originals physically outside the vault and outside automated extraction.
- Never bypass protected-directory rules or structural hard-deny markers (`ai-stop`).

## 3. Fast / Slow Dual-Channel Write Boundaries

- **Fast channel** (high time sensitivity, reversible): explicit user preferences, tool choices, and temporary workflow habits go to `02-spaces/state/` via the controlled preference CLI (`lever_secondbrain.state.cli pref set`). Never record an agent's unconfirmed inference as a user preference.
- **Slow channel** (low time sensitivity, durable): cross-tool rules and constitutional principles change only when the user explicitly approves a diff, with structural changes recorded in `evolution-log.md`.

<!-- Optional collaboration methodology reference (opt-in, never required): templates/examples/collaboration-methodology.md -->
