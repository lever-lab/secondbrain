[English](signpost-rule.md) | 简体中文

# 宿主常驻全局路标规则模板（1 句永不改）

宿主常驻全局规则只保留一句稳定的抽象指针：绝不硬编码具体私人采集流名称，也不在常驻规则里要求输出前台 4 态角标；具体能力清单由 `SessionStart` 钩子与动态目录自动注入，命中可观测性由原生 MCP 工具调用记录 + 后台 `.runtime/logs/recall_audit.jsonl` 闭环承载。

## 可直接复制粘贴的 1 句路标规则

```markdown
- **第二大脑路标**：凡涉及本人过往对话、备忘与笔记、历史决定、实时偏好、进行中项目或已沉淀个人记录的问题，优先调用已接入的 SecondBrain MCP 工具（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`；无 MCP 宿主在 `<SECONDBRAIN_REPO>` 下回退 `python3 -m lever_secondbrain.recall.cli`），不要跳过第二大脑直接翻原生客户端或本地目录；仅纯通用知识问答不查。
```
