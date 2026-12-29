---
name: secondbrain-memory
description: Use automatically when you lack personal context and need to check what the user previously said, decided, or worked on across past chats, dates, sessions, or notes — or when the user asks to jot down a quick note — without waiting for them to mention 'SecondBrain'.
---
# SecondBrain Memory Lookup Skill

Chinese documentation: see `docs/zh-CN/`.

Always query the memory layer (`vault/01-memory/` by default) through the connected SecondBrain MCP tools or deterministic CLIs; never scan directories blindly and never bypass SecondBrain to scrape native client folders directly.

## Primary Route: 5 Semantic Primitives (MCP First, CLI Fallback)

1. **Multi-layer search & recall (`sb_recall` / `lever_secondbrain.recall.cli recall`)**:
   - MCP: `sb_recall(query?, queries?, layers?, domain?, role?, source?, date_from?, date_to?, stream?, context?, mode="auto")`
   - CLI: `python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers memory_evidence] [--role R] [--source S] [--from-date D] [--to-date D] [--stream S] [--context N] [--mode auto|fts|hindsight|hybrid]`
   - Direct `01-memory` FTS5 query with neighbor context: `python3 -m lever_secondbrain.state.cli query "<question>" [--source S] [--role R] [--from-date D] [--to-date D] [--stream S] [--session ID] [--context N] [--limit N]`
   - For paraphrased, conceptual, or cross-time lookups, pass 2-4 synonym/bilingual keyword variants in a single `sb_recall(queries=[...])` call so the server merges and deduplicates both upper-space and `01-memory` hits in one hop. To retrieve user verbatim quotes/decisions without AI-reply dilution, pass `role="user"` (and `context=1` for neighboring turns).
2. **Exact verbatim or chronological traceback (`sb_trace` / `lever_secondbrain.recall.cli trace`)**:
   - **Time window (supports cross-midnight)**: `sb_trace(mode="range", start="2026-12-26 23:40", end="2026-12-27 01:25", source="agy", role="user,assistant", group_by_session=true)`
     (CLI: `python3 -m lever_secondbrain.query.cli range --from "..." --to "..." [--source S] [--role user,assistant] [--group-by-session]`)
   - **Full session reconstruction**: `sb_trace(mode="session", session_id="<id>", role="user,assistant")`
     (CLI: `python3 -m lever_secondbrain.query.cli session <session_id> --role user,assistant`, or list sessions via `python3 -m lever_secondbrain.query.cli sessions --date YYYY-MM-DD`)
   - **Single-day records**: `sb_trace(mode="date", date="2026-12-25", stream?, role?)`
     (CLI: `python3 -m lever_secondbrain.query.cli date 2026-12-25 [--stream S] [--role user,assistant]`)
   - **Exact coordinate verbatim fetch**: `sb_trace(mode="get", coordinate="<rel_path>#<entry_id>")`
     (CLI: `python3 -m lever_secondbrain.query.cli get "<rel_path>#<entry_id>"`)
   - **Personal timeline & milestones**: `sb_trace(mode="timeline", date_from?, date_to?, domain?, level="major"|"normal"|"all", with_metrics?)`
     (CLI: `python3 -m lever_secondbrain.recall.cli trace --mode timeline ...`)
3. **Orientation & pre-action checks (`sb_brief` / `sb_preflight`)**:
   - MCP: `sb_brief(domain?, topic?)` and `sb_preflight(target)`
   - CLI: `python3 -m lever_secondbrain.recall.cli brief` and `python3 -m lever_secondbrain.recall.cli preflight "<target>"`
4. **Controlled fast-channel capture (`sb_capture` — two-way door ONLY)**:
   - **Instant thought ("记一下" / "留个念头" / "jot this down")**:
     - MCP: `sb_capture(kind="thought", text="<thought>", source="<agent>")` (or pass `coordinate` to link an existing entry without rewriting `01-memory`)
     - CLI: `python3 -m lever_secondbrain.knowledge.cli capture "<thought>" [--coordinate <coord>]`
     - Fallback scan for missed triggers: `python3 -m lever_secondbrain.knowledge.cli capture-scan [--date YYYY-MM-DD | --days N] [--dry-run]`
   - **Explicit live preference**:
     - MCP: `sb_capture(kind="pref", key="<key>", value="<value>", source="<agent>")`
     - CLI: `python3 -m lever_secondbrain.state.cli pref set <key> "<value>" --source <agent>`
5. **External media & raw search utilities (CLI)**:
   - Keyword scan across all streams (including DIY streams): `python3 -m lever_secondbrain.query.cli search "<keyword>" --limit 10`
   - Resolve logical external media pointers: `python3 -m lever_secondbrain.media.cli resolve "media://<mount>/<rel_path>" [--json]`

## Question-Type Shortcuts

- **Known platform + time window**: call `sb_trace(mode="range", ...)` directly (zero search overhead).
- **Discussion handoff / verbatim design lookup**: locate the session with `sb_recall` or `lever_secondbrain.query.cli sessions --date YYYY-MM-DD`, then pull the full bilateral thread with `sb_trace(mode="session", role="user,assistant")`.
- **Daily or recent overview**: read the `02-spaces/state` daily digest first (`daily/YYYY-MM-DD.md` or localized `每日事记/YYYY-MM-DD.md`). For completed past dates with `cutoff >= 23:55`, trust the digest directly unless verbatim quotes are requested; for today after `cutoff`, query only the post-cutoff delta via `sb_trace(mode="date", role="user,assistant")`.
- **Verbatim user quote**: filter with `role="user"` and always cite the returned `coordinate`.

## Rules & Multi-Machine Operations

- Always cite the exact `coordinate` (`<rel_path>#<entry_id>`) with verbatim quotes; never present a secondary summary as verbatim text.
- Never rewrite historical Markdown files in `vault/01-memory/`; never traverse protected zones or files marked `ai-stop` / `禁止读取`.
- **New-source intake reminder (Stable Kernel vs. User-DIY Policy):** The kernel fixes two physical planes — **Immutable Memory (`01-memory/`, append-only + fingerprinted)** and **Mutable Active Layer (`02-spaces/`, `live-notes/` in-place mirror & `asset://` pointers)** — while the user decides which sources belong to which plane. Whenever the user asks to connect a new note app, folder, or archive, proactively remind and confirm with them whether it should be permanently locked (`sink="local"` -> `01-memory/`) or editable in place (`sink="live_notes"` / `asset://` -> `02-spaces/`, with optional one-way freeze via `state.cli live-notes freeze` or `freeze_folders`) so mutable drafts never accidentally pollute `01-memory/`.
- Observability comes from native MCP tool-call visibility plus background `.runtime/logs/recall_audit.jsonl` (`python3 -m lever_secondbrain.runtime.health --recent-reads 10`); do not emit legacy 4-state text badges.
- **Write entries (single socket `writer.py`)**: quick note `python3 -m lever_secondbrain.capture.adapters.note "<text>"`, dialogue archive `python3 -m lever_secondbrain.capture.adapters.dialogue <file>`, unified capture `python3 -m lever_secondbrain.capture.cli list|run|tick`.
- **Multi-machine sync & remote reads**: add `--remote <base_url>` (with `SECONDBRAIN_READ_TOKEN` or `.runtime/hub.toml`) for remote read-only queries; use `python3 -m lever_secondbrain.capture.sync emit|ingest|flush` for edge-to-hub delivery. See `docs/DEPLOYMENT.md`.
