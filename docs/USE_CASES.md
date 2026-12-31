English | [简体中文](zh-CN/USE_CASES.md)

# Practical Use Cases & Quick Playbooks

Most users discover **SecondBrain** (`lever-secondbrain`) not because they want a new note-taking app, but because they hit one of four concrete friction points while working with AI coding agents and personal notes. This guide maps each problem directly to the minimal commands and MCP workflow that solve it.

---

## 1. Shared Local Memory Across Claude Code, Cursor, Codex & Other Agents

**The pain:** You establish coding conventions, architecture decisions, or personal preferences in Claude Code — then open Cursor, Codex, Antigravity (AGY), or Qwen Code and have to explain everything again. Even inside the same tool, starting a fresh session wipes out what you decided last week.

**How SecondBrain solves it:** One local plain-Markdown vault serves every agent simultaneously through a pure-stdlib MCP server (`secondbrain mcp`).

```bash
# 1. Install once (Python 3.9+, zero third-party packages, zero API keys)
pipx install lever-secondbrain
mkdir -p ~/my-secondbrain && cd ~/my-secondbrain
secondbrain init --json

# 2. Wire every host you use (lossless merge with .bak backup & redacted previews)
secondbrain init --install-mcp claude_code --dry-run && secondbrain init --install-mcp claude_code --apply
secondbrain init --install-mcp cursor      --dry-run && secondbrain init --install-mcp cursor      --apply
secondbrain init --install-mcp codex       --dry-run && secondbrain init --install-mcp codex       --apply
```

**What changes immediately:**
- Tell Claude Code: *"Remember my preference: always use `pnpm` and never touch production configs without a dry-run."* → It calls `sb_capture(kind="pref")`.
- Switch to Cursor or Codex and start a task → It calls `sb_brief` / `sb_recall` and immediately sees your live preferences, past decisions, and verbatim `rel_path#entry_id` evidence.

---

## 2. Local-First AI Memory Without Vector Databases, Docker, or API Keys

**The pain:** Hosted memory services (`mem0`, `Zep`, cloud plugins) require uploading private conversations to third-party servers, paying ongoing embedding/LLM API costs, or maintaining heavy Docker + vector database stacks that drift out of sync with your actual files.

**How SecondBrain solves it:**
- **Zero third-party dependencies:** Runs strictly on Python 3.9+ standard library (`sqlite3` FTS5 included).
- **Zero mandatory API keys:** Dual local FTS5 indexes (`fts5.sqlite` for `01-memory/`, `upper_fts.sqlite` for `02-spaces/`) handle sub-5ms P50 lookup offline.
- **Agent-side semantic expansion:** When a query is conceptual or paraphrased, the calling agent you already pay for expands it into synonym or bilingual variants in a single `sb_recall(queries=[...])` call — giving you semantic recall without running a local embedding server.
- **Human-voice anti-dilution:** A protected `user`/`note` pool runs alongside the global search pool so verbose AI replies never bury your own short decisions.

See [Retrieval Design](RETRIEVAL_DESIGN.md) and [Comparisons](COMPARISONS.md) for benchmarks and trade-offs.

---

## 3. Auto-Archive All Local AI Chat Logs & Notes Into Verifiable Markdown (With Write Protection)

**The pain:** Your best architectural reasoning, debugging postmortems, and personal ideas are trapped inside proprietary JSONL logs across different IDE folders — and when you connect generic Markdown MCP tools to Obsidian, an over-eager agent can silently overwrite or corrupt notes you carefully confirmed.

**How SecondBrain solves it:**
- **Read-only discovery first:** Preview what local history exists before touching anything:
  ```bash
  secondbrain init --discover-summary --json
  secondbrain capture discover --write-config
  secondbrain capture tick --with-index --json
  ```
- **Background incremental capture:** Enable the built-in background scheduler (launchd / crontab / Windows Task Scheduler) so new conversations continuously append to plain Markdown:
  ```bash
  secondbrain init --install-scheduler --dry-run
  secondbrain init --install-scheduler --apply
  ```
- **Code-enforced three-plane write protection:**
  - `00-principles/` is **read-only** at runtime (agents cannot mutate your personal principles).
  - `01-memory/` is **append-only** `sb-mem-v2` Markdown with an optional SHA-256 prefix tamper-evident chain (`secondbrain safeguards integrity init --json`).
  - `02-spaces/cognition/` enforces **relative human/AI authority** — AI writes are code-locked to `authority: auto` and can never overwrite `confirmed` or `verified` human judgments.
  - Sensitive files marked `ai-stop` or inside protected directories are hard-blocked before indexing or reading.

---

## 4. Single-Hub Remote MCP & Work-PC Read-Only Isolation

**The pain:** Keeping a personal knowledge vault synced across home and office machines via iCloud, Dropbox, or Syncthing leads to sync conflicts — and you may not want your entire private archive copied onto a company laptop.

**How SecondBrain solves it:** Keep **one** canonical vault on your primary machine (e.g., a home desktop or Linux server) and connect remote laptops over SSH MCP, TLS 443 stateless `POST /mcp`, or `--remote` HTTPS proxy with a scoped `read_token` that restricts a work machine to read-only recall.

See [Deployment & Relay Guide](DEPLOYMENT.md) and [Security & Privacy Model](../SECURITY.md) for the step-by-step setup.

---

## Next Steps

- Compare trade-offs with other tools: [Comparisons (`docs/COMPARISONS.md`)](COMPARISONS.md)
- Let your coding agent install and wire everything safely after one confirmation: [AI-Assisted Onboarding (`docs/AGENT_ONBOARDING.md`)](AGENT_ONBOARDING.md)
- Explore Day-2 capabilities (Apple Notes mirror, Obsidian/Markdown backfill, DIY `streams.toml`, `age` encrypted cold backup): [User Manual (`docs/USER_MANUAL.md`)](USER_MANUAL.md)
