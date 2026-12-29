[English](../AGENT_ACCESS.md) | 简体中文

# Agent 接入设计

> 本文记录 Agent 何时应当使用第二大脑，以及设计变更如何在各份副本之间保持一致（对外实操手册见 [`USER_MANUAL.md`](USER_MANUAL.md)）。它不改变采集行为。

## 自然语言触发

定于 2026-12-25。

已经接入第二大脑的 Agent，不得等本人说出“第二大脑”才去查。

只要对话依赖本人过往聊天、历史决定、既定原则或习惯、个人偏好，或进行中的项目，而当前上下文里没有这些信息，Agent 就应自己判断并调用第二大脑。

本人随口要求“记一下”或“留个念头”时，也应记录。

不依赖本人历史的通用知识问答，不查第二大脑。

`skills/secondbrain/` 与 `skills/secondbrain-memory/` 的技能说明落实这一触发方式。宿主 Agent 的本地规则文件（例如 DSH 的规则文件）必须写同样的意思。该本地文件在本仓库之外，改它不会形成 Git 提交。决定本身记在本文。

## 隐式外部数据源映射

定于 2026-12-28。

凡已采集进第二大脑的跨客户端历史会话、备忘录（如 Apple Notes）、过往决定、实时偏好、进行中项目线索与个人笔记，一律统一先查第二大脑，禁止跳过第二大脑直接翻原生客户端或应用目录。仅纯通用知识问答跳过第二大脑。

## 1 句稳定路标规则、零依赖插件包与自动发现架构定稿

架构定稿：

1. **常驻全局规则只做 1 句永不改的抽象路标**：各宿主每轮必读的全局规则文件仅保留 [`templates/plugins/signpost-rule.zh-CN.md`](../../templates/plugins/signpost-rule.zh-CN.md) 中的 1 句抽象指针，绝不硬编码具体私人采集流名称。
2. **能力随插件包与动态目录自动发现**：具体流清单、上层空间统计、活跃偏好与置顶简报由零依赖插件包（`templates/plugins/agy-secondbrain/`、`templates/plugins/host-mcp-examples.json`）、纯标准库 stdio MCP Server（`lever_secondbrain.mcp.server`）与严格只读 `SessionStart` 钩子（`scripts/hook_session_start.py`）自动注入和暴露。
3. **取消常驻全局 4 态角标，改用原生 MCP 可见性 + 后台纯元数据审计**：正式停用此前高速联调期在常驻规则/技能中要求输出的文末 4 态文字角标，改由宿主界面的 **原生 MCP 工具调用记录**（零正文噪音）与 **后台无隐私审计日志**（`.runtime/logs/recall_audit.jsonl`，每次 `mcp.*` 或交互式 CLI 仅追加 1 行结构化元数据，绝不记录原始查询词、正文、偏好键值、路径或凭据，经 `python3 -m lever_secondbrain.runtime.health --recent-reads 10` 只读汇总）构成闭环观测。只读沙箱与 `hook_session_start.py` 绝不写盘或因不可写目录报错。

## 普通 Agent 与主机 / 管家 Agent 写权边界

定于 2026-12-28。

- **普通用户 Agent**：仅限只读查询与双向门受控快通道写入（`lever_secondbrain.knowledge.cli capture` 与 `lever_secondbrain.state.cli pref set|unset|rollback --source <agent>`，且仅记用户当场明说，严禁写 Agent 推断）。
- **主机 / 管家 Agent**：额外可执行双向门日常巡检与可重算派生刷新；所有认知权威变更、原则层慢通道晋升、生产拉取发版及定时任务/采集源变更均为单向门，须本人明确确认后执行。
- 可复制的宿主常驻规则模板、完整三档写权矩阵与日常维护节奏见 [`USER_MANUAL.md`](USER_MANUAL.md)。

## 开发纪律

定于 2026-12-25。原因是此前按口头片段逐条改动，容易让各份副本不一致。

1. 设计决定先写入本套文档，再改运行态或宿主 Agent。
2. 实现按已写下的决定一次做完，不按每一句口头补充单独改一处。
3. 受 Git 跟踪的文件只有一个事实来源：远程仓库。改完后提交并推送，其他检出目录快进拉取，并确认提交号相同。
4. `vault/` 是私人个人层，有意不进 Git，只以主库所在机器为准。其他电脑上的 `vault/` 副本不是现行库，不得当作现行库修改。
5. 仓库外的宿主 Agent 文件属于部署状态。应有内容写在本文，再用本文核对现场文件，而不是各自单独改。
