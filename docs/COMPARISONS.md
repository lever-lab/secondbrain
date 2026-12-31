English | [简体中文](zh-CN/COMPARISONS.md)

# How SecondBrain Compares to Other AI Memory & PKM Tools

There is no single "best" memory tool — each architecture optimizes for a different primary user and trust model. This page compares **SecondBrain** (`lever-secondbrain`) honestly against the most common alternatives so you can pick the right tool (or combine them cleanly).

---

## Quick Decision Guide: Which One Should You Pick?

- **Choose `mem0`, `Zep`, or `Letta`** if you are building a multi-user SaaS product or want a managed cloud API with built-in server-side vector/graph extraction and do not mind third-party hosting, SDK dependencies, or ongoing LLM API fees.
- **Choose `Basic Memory` or `obsidian-mcp-server`** if you want an AI agent to freely author, refactor, and interlink notes directly inside your live Obsidian workspace as a shared editable wiki.
- **Choose `@modelcontextprotocol/server-memory`** if you only need a tiny, zero-ceremony entity-relation JSONL scratchpad for a single project or quick prototype.
- **Choose flat `CLAUDE.md` / `AGENTS.md` / `MEMORY.md`** if you only care about static repository instructions checked into Git (in fact, keep using `AGENTS.md` for static repo rules — SecondBrain complements it for cross-repo personal history and evolving decisions).
- **Choose `SecondBrain` (`lever-secondbrain`)** if you want a **lifelong, local-first plain-Markdown vault owned by you** that works across Claude Code, Cursor, Codex, and other hosts with **zero third-party dependencies, zero required API keys, automatic local log capture, verbatim `rel_path#entry_id` provenance, and code-enforced protection so AI can never overwrite human-confirmed judgments**.

---

## Side-by-Side Architecture Comparison

| Dimension | Flat Files (`CLAUDE.md` / `MEMORY.md`) | Official MCP Memory (`server-memory`) | Markdown Wiki MCP (`Basic Memory` / `Obsidian MCP`) | Agent Memory Services (`mem0` / `Zep` / `Letta`) | **SecondBrain (`lever-secondbrain`)** |
| --- | --- | --- | --- | --- | --- |
| **Designed for** | Static repo instructions | Lightweight entity graph scratchpad | Agent-editable Markdown knowledge graph | Application / agent backend memory | **A person's lifelong memory & digital assets across any agent** |
| **Source of truth** | Manual Markdown files | Local JSONL entity graph | Editable Markdown + SQLite/index | Vector / graph DB + LLM summaries | **Append-only `sb-mem-v2` Markdown + optional SHA-256 chain** |
| **Runtime stack** | None (text editor) | Node.js / npm package | Python / Node + ORM / MCP / embedding packages | Heavy Python/Node + DB + LLM APIs | **Pure Python 3.9+ standard library (0 third-party packages)** |
| **Required API keys** | None | None | Optional / depends on embedding backend | Usually required (LLM + embeddings) | **None (0 required API keys)** |
| **Auto-capture local AI chat logs** | Manual copy-paste | Manual / agent tool calls only | Manual / agent-authored notes | Via SDK integration | **Built-in read-only discover + incremental adapters (Claude Code, Codex, AGY, DSH, WorkBuddy, Qwen, Apple Notes, Markdown archives)** |
| **Human vs. AI write protection** | None (agent edits freely) | None | Single mutable note layer (agent can edit notes) | Engine rewrites/merges memories freely | **Code-enforced 3-plane lock (`00` read-only, `01` append-only, `02` AI locked to `authority: auto`)** |
| **Verbatim citation & auditability** | Manual links | Entity observation strings | Note-level links | Summarized / chunked vectors | **Exact `rel_path#entry_id` coordinates + adjacent turn context (`sb_trace`)** |
| **Retrieval engine** | Full file load / grep | Graph / string lookup | SQLite / optional vector search | Dense vector + graph hybrid | **Dual SQLite FTS5 + CJK 2-gram + human-voice anti-dilution + agent multi-query expansion (`queries=[...]`)** |
| **Multi-machine & work-PC isolation** | Git / cloud file sync | Local file path | Local MCP / file sync | Hosted cloud API | **Single hub: `stdio` / SSH / TLS `POST /mcp` / `--remote` + read-only `read_token`** |

---

## Honest Trade-Offs of SecondBrain

Being explicit about what SecondBrain intentionally does **not** optimize for:

1. **No mandatory local vector DB in the core:** Pure offline, LLM-free semantic paraphrasing without a calling agent is weaker than a dedicated embedding database. SecondBrain trades that off for zero dependency debt, sub-5ms P50 deterministic lookup, zero API cost, and exact coordinate provenance (while keeping an optional pluggable `engine: fts | hindsight | hybrid` bridge for users who want derived semantic indexes).
2. **Personal sovereignty first, not multi-tenant team SaaS:** SecondBrain is built for one individual's sovereign vault and cross-device access, not shared company knowledge bases with RBAC and billing dashboards.
3. **Structured governance over free-form overwrite:** Because AI writes are restricted from overwriting `00-principles/`, `01-memory/`, and human-confirmed `02-spaces/` pages, agents propose upgrades to a review queue rather than silently rewriting your confirmed views.

---

## Combining SecondBrain With Existing Tools

SecondBrain is intentionally designed to work **alongside** tools you already love rather than forcing an all-or-nothing migration:

- **With Obsidian:** Your `vault/` is standard plain Markdown — open it directly in Obsidian anytime, or import legacy Obsidian/Markdown folders via `markdown_archive`.
- **With `CLAUDE.md` / `AGENTS.md`:** Keep repository-specific build/test rules in `AGENTS.md`; use SecondBrain MCP (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) for cross-project personal preferences, historical decisions, and pitfalls.
- **With Apple Notes:** Mirror active Apple Notes into mutable `live-notes/` without polluting append-only `01-memory/`, then freeze finalized notes one-way when ready.

See [Use Cases & Playbooks](USE_CASES.md) and [AI-Assisted Onboarding](AGENT_ONBOARDING.md) to try it in an isolated sandbox or hydrate from your real local history.
