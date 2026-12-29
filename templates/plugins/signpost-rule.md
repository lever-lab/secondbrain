English | [简体中文](signpost-rule.zh-CN.md)

# Host Resident Signpost Rule Template (Single-Sentence, Stable)

Keep your host's always-loaded global rules minimal and timeless: point abstractly to SecondBrain rather than hardcoding specific personal streams or folders, and rely on native MCP tool visibility plus background `.runtime/logs/recall_audit.jsonl` instead of foreground text badges.

## Copy-Pasteable Signpost Rule

```markdown
- **SecondBrain Signpost:** Whenever a task involves the user's own past conversations, captured notes, prior decisions, live preferences, ongoing projects, or personal records, consult the connected SecondBrain MCP tools (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) — or fall back to `python3 -m lever_secondbrain.recall.cli` under `<SECONDBRAIN_REPO>` when MCP is unavailable — before answering or searching raw local folders directly; skip SecondBrain only for pure general-knowledge questions.
```
