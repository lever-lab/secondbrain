English | [简体中文](zh-CN/AGENT_ACCESS.md)

# Agent Access Design

> Records when agents should consult SecondBrain and how design changes stay consistent across copies (see [`USER_MANUAL.md`](USER_MANUAL.md) for the hands-on operational guide). This document does not alter capture behavior.

## Natural-Language Triggering

Decided on 2026-12-25.

An agent connected to SecondBrain must not wait for the user to explicitly say "SecondBrain" before querying it.

Whenever a conversation depends on the user's past chats, prior decisions, established principles or habits, personal preferences, or ongoing projects — and that context is not already present in the current window — the agent should autonomously recognize the need and invoke SecondBrain.

When the user casually asks to "note this down" or "keep a thought", the agent should also capture it.

Purely general-knowledge questions that do not depend on the user's personal history do not trigger SecondBrain lookups.

The skill instructions in `skills/secondbrain/` and `skills/secondbrain-memory/` implement this trigger contract. Local rule files for host agents (such as the DSH rule file) must express the same rule. Because those local files live outside this repository, editing them does not create Git commits; the decision itself is recorded here.

## Implicit External Data-Source Mapping

Decided on 2026-12-28.

For cross-client chat histories, memos (such as Apple Notes), prior decisions, live preferences, ongoing project threads, and personal notes that have already been captured into SecondBrain, agents must always query SecondBrain first and never bypass it to scrape native client apps or application directories directly. Only purely general-knowledge queries skip SecondBrain.

## Single-Sentence Stable Signpost Rule, Zero-Dependency Plugin Bundle, and Auto-Discovery Architecture

Architecture design:

1. **Global always-loaded rules keep only a single immutable abstract signpost**: Each host's per-turn global rules file retains only the single abstract pointer sentence from [`templates/plugins/signpost-rule.md`](../templates/plugins/signpost-rule.md), never hardcoding private capture stream names.
2. **Capabilities are auto-discovered via plugin bundles and dynamic catalogs**: Concrete stream inventories, upper-space counts, active preferences, and pinned briefs are injected and exposed automatically by the zero-dependency plugin bundle (`templates/plugins/agy-secondbrain/`, `templates/plugins/host-mcp-examples.json`), the pure-stdlib stdio MCP server (`lever_secondbrain.mcp.server`), and the strictly read-only `SessionStart` hook (`scripts/hook_session_start.py`).
3. **Retire always-on 4-state text badges in favor of native MCP visibility + background metadata-only audit**: Formally retire the end-of-message 4-state text badge previously required during rapid integration testing. Observability is now closed-loop via the host UI's **native MCP tool-call trace** (zero body noise) paired with a **background privacy-safe audit log** (`.runtime/logs/recall_audit.jsonl`, appending a single line of structured metadata per `mcp.*` or interactive CLI invocation — never logging raw query terms, text bodies, preference keys/values, paths, or credentials — and summarized read-only via `python3 -m lever_secondbrain.runtime.health --recent-reads 10`). Read-only sandboxes and `hook_session_start.py` never write to disk or error out on non-writable directories.

## Write Boundaries Between Ordinary Agents and Host / Steward Agents

Decided on 2026-12-28.

- **Ordinary User Agents**: Restricted to read-only queries and controlled two-way-door fast-channel writes (`lever_secondbrain.knowledge.cli capture` and `lever_secondbrain.state.cli pref set|unset|rollback --source <agent>`, strictly recording only what the user explicitly states in the moment and never agent inferences).
- **Host / Steward Agents**: May additionally run two-way-door routine inspections and rebuildable derived refreshes. All cognition authority changes, slow-channel principle promotions, production pull releases, and scheduler/capture-source changes are one-way doors requiring explicit human confirmation beforehand.
- See [`USER_MANUAL.md`](USER_MANUAL.md) for copy-pasteable host global rule templates, the full three-tier write matrix, and the routine maintenance cadence.

## Development Discipline

Decided on 2026-12-25, because earlier ad-hoc edits driven by verbal fragments caused copies to drift out of sync.

1. Write design decisions into this documentation set first, then update runtime code or host agents.
2. Implement written decisions end-to-end in one coherent pass rather than patching one spot per verbal remark.
3. Git-tracked files have a single source of truth: the remote repository. Commit and push after changes, fast-forward pull in all other checkouts, and verify matching commit hashes.
4. `vault/` is the private personal layer and is intentionally gitignored; only the machine hosting the primary vault is authoritative. Copies of `vault/` on other machines are not active vaults and must not be edited as if they were.
5. Host agent files outside this repository represent deployed state. Specify their intended content here and reconcile live files against this document rather than editing each deployment ad hoc.
