---
name: secondbrain
description: Use automatically whenever the user refers to their own past conversations, prior decisions, personal principles, preferences, ongoing projects, or asks to remember/note something — even if they never say 'SecondBrain'. Routes reads and fast-channel captures through the 5 unified semantic primitives (MCP tools first, lever_secondbrain.recall.cli fallback).
---
# SecondBrain Entry Skill

Chinese documentation: see `docs/zh-CN/`.

Folder names below are the English defaults; a private vault may use localized names via `.runtime/paths.local.toml`.

## Core Routing: 5 Unified Semantic Primitives

Prefer the connected **SecondBrain MCP tools** (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) for single-hop access. When running in a host without MCP, run the exact equivalent CLI from the SecondBrain repository root. Only skip SecondBrain for pure general-knowledge questions — never bypass SecondBrain to scrape native client or application directories directly.

1. **Orientation & capability discovery (`sb_brief`)**:
   - MCP: `sb_brief(domain?, topic?, format="text"|"json")`
   - CLI fallback: `python3 -m lever_secondbrain.recall.cli brief [--domain D] [--topic T] [--text|--json]`
   - Use for session startup orientation or domain/topic scoping (returns the dynamic capability manifest, active live preferences, pinned cognition/assets, and optional scoped principles/cognition/safeguards/hot-memory snippets).
2. **Multi-layer recall (`sb_recall`)**:
   - MCP: `sb_recall(query?, queries?, layers?, domain?, role?, source?, date_from?, date_to?, stream?, context?, limit_per_layer?, memory_limit?, mode="auto")`
   - CLI fallback: `python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers L] [--domain D] [--role R] [--source S] [--from-date D] [--to-date D] [--stream S] [--context N] [--mode auto|fts|hindsight|hybrid]`
   - Returns strictly partitioned sections (`principles`, `cognition`, `hypotheses`, `safeguards`, `knowledge_and_assets`, `timeline`, `leverage`, `memory_evidence`) with authority-ranked cognition (`verified > confirmed > pinned > auto > needs_review`, excluding `superseded` pages and retired assets). For paraphrased, conceptual, or cross-time lookups, pass 2-4 synonym/bilingual keyword variants in a single `sb_recall(queries=[...])` call for server-side merge and deduplication. When searching for user verbatim quotes/decisions without AI-reply dilution, pass `role="user"` (and `context=1` for neighboring turns).
3. **Pre-action redline & pitfall check (`sb_preflight`)**:
   - MCP: `sb_preflight(target, limit?)`
   - CLI fallback: `python3 -m lever_secondbrain.recall.cli preflight "<planned action or target>"`
   - Run before risky, recurring, or cross-module actions to surface active safeguards checklist items, review ledger lessons, and relevant principles.
4. **Exact verbatim or chronological traceback (`sb_trace`)**:
   - MCP: `sb_trace(mode="session"|"range"|"date"|"get"|"timeline", ...)`
   - CLI fallback: `python3 -m lever_secondbrain.recall.cli trace --mode session|range|date|get|timeline [...]`
   - Use for known time windows (`range` with `group_by_session=true`), full thread reconstruction (`session` with `role="user,assistant"`), verbatim quote lookup (`get` by `coordinate`, or `date`/`session` with `role="user"`), or multi-scale milestones (`timeline`). See `secondbrain-memory` for low-level CLI flags and `lever_secondbrain.media.cli resolve`.
5. **Controlled fast-channel capture (`sb_capture` — two-way door ONLY)**:
   - **Instant thought ("记一下" / "留个念头" / "jot this down")**:
     - MCP: `sb_capture(kind="thought", text="<thought>", source="<agent>")` (or pass `coordinate` to link an existing `01-memory` entry)
     - CLI fallback: `python3 -m lever_secondbrain.knowledge.cli capture "<thought>" [--coordinate <coord>]`
   - **Explicit live preference (high time sensitivity, two-way door)**:
     - MCP: `sb_capture(kind="pref", key="<key>", value="<value>", source="<agent>", note?, dry_run?)`
     - CLI fallback: `python3 -m lever_secondbrain.state.cli pref set <key> "<value>" --source <agent>`
   - Never store an agent's own inference as a preference. Never mutate `00-principles/` or execute one-way-door governance actions through `sb_capture`.

## Fixed Read Order, Boundaries & Observability

- **Fixed authority read order**: (1) `vault/00-principles/` (`00-personal-principles.md`, `00-agent-rules.md`, `sub-principles/INDEX.md`) as the read-only hard floor; (2) live preferences (`live-brief.md` / `live-preferences.md`) as the latest non-floor override; (3) pinned brief, `hot-memory.md`, daily digests (trust completed past-day digests with `cutoff >= 23:55` directly unless verbatim quotes are requested), and `sb_recall` / `sb_trace`.
- **Hard invariants**: Never walk `vault/` or `vault/01-memory/` blindly; never rewrite historical `vault/01-memory/` files; always cite exact `coordinate` (`<rel_path>#<entry_id>`) for verbatim quotes; never traverse or read protected directories or files marked `ai-stop` / `禁止读取`.
- **Observability**: Rely on native MCP tool-call visibility in the foreground plus privacy-safe metadata audit logs in `.runtime/logs/recall_audit.jsonl` (inspected via `python3 -m lever_secondbrain.runtime.health --recent-reads 10`). Do not append legacy 4-state text badges to replies.
