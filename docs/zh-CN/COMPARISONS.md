[English](../COMPARISONS.md) | 简体中文

# SecondBrain 与主流 AI 记忆及知识库方案横向对比

没有任何一款记忆工具适合所有人——不同架构面向的核心用户与信任模型完全不同。本页把 **SecondBrain（`lever-secondbrain`）** 与社区最常见的几类方案做客观对比，方便你直接判断是否匹配，或决定如何搭配使用。

---

## 快速选型指南：什么时候该选哪一个？

- **选 `mem0`、`Zep` 或 `Letta`**：如果你在做面向多用户的 SaaS 产品，或希望直接用托管云端 API 完成服务端向量/图谱抽取，且不介意云端托管、SDK 重依赖与持续的 LLM/Embedding API 账单。
- **选 `Basic Memory` 或 `obsidian-mcp-server`**：如果你希望 AI Agent 直接在你的 Obsidian 活笔记库里自由创建、改写、互链，把笔记库当成一个人机共同编辑的 Wiki。
- **选 `@modelcontextprotocol/server-memory`**：如果你只需要一个极简、零仪式感的本地实体-关系 JSONL 便签，给单个项目或原型跑通记忆。
- **选纯文件 `CLAUDE.md` / `AGENTS.md` / `MEMORY.md`**：如果你只需要放进 Git 仓库的静态项目规范（实际上静态仓库规则本就该继续放 `AGENTS.md`，SecondBrain 与它互补，负责跨仓库的个人历史、偏好与决策溯源）。
- **选 `SecondBrain（lever-secondbrain）`**：如果你想要一套**永久握在自己硬盘里的纯文本个人记忆与数字资产底座**，同时支持 Claude Code、Cursor、Codex 等多宿主共享，且要求**零第三方依赖、零必填 API Key、自动增量采集本机历史对话、每条召回自带 `rel_path#entry_id` 原话坐标、以及代码级写权隔离防止 AI 篡改你已确认的判断**。

---

## 核心架构维度逐项对比

| 对比维度 | 静态文件（`CLAUDE.md` / `MEMORY.md`） | 官方记忆 MCP（`server-memory`） | Markdown Wiki MCP（`Basic Memory` / `Obsidian MCP`） | Agent 记忆服务（`mem0` / `Zep` / `Letta`） | **SecondBrain（`lever-secondbrain`）** |
| --- | --- | --- | --- | --- | --- |
| **核心定位** | 仓库级静态指令 | 轻量实体关系草稿本 | AI 可直接编撰的 Markdown 知识图谱 | 服务于应用/Agent 后端的记忆插件 | **围绕“个人本身”、跨任意 Agent 的终身记忆与数字资产底座** |
| **底层真源** | 手工维护 Markdown | 本地 JSONL 实体图 | 可直接涂改的 Markdown + SQLite/索引 | 向量/图数据库 + LLM 摘要块 | **只追加 `sb-mem-v2` 纯 Markdown + 可选 SHA-256 防篡改链** |
| **运行依赖** | 无（文本编辑器） | Node.js / npm 包 | Python / Node + ORM / MCP / 向量依赖 | 重型 Python/Node + 数据库 + LLM API | **纯 Python 3.9+ 标准库（0 第三方运行包）** |
| **必填 API Key** | 无 | 无 | 可选 / 视向量后端而定 | 通常必填（LLM + Embedding） | **无（0 必填 API Key）** |
| **自动采集本机 AI 聊天日志** | 手动复制粘贴 | 仅靠工具调用写入 | 手动或由 Agent 现写笔记 | 依赖应用层 SDK 埋点 | **内置只读探测 + 增量适配器（Claude Code、Codex、AGY、DSH、WorkBuddy、Qwen、Apple Notes、旧 Markdown 归档）** |
| **人机写权防误改保护** | 无（AI 自由修改） | 无 | 单层可变笔记（AI 可直接覆盖） | 引擎后台自由合并/改写记忆 | **代码级三平面硬锁（`00` 只读、`01` 只追加、`02` AI 锁死 `authority: auto`）** |
| **原话坐标与可审计性** | 手动贴链接 | 实体观察短句 | 笔记级链接 | 向量分块与二次摘要 | **精确 `rel_path#entry_id` 坐标 + 相邻上下文回溯（`sb_trace`）** |
| **检索机制** | 整文件载入 / grep | 图遍历 / 字符串匹配 | SQLite / 可选向量检索 | 稠密向量 + 图谱混合 | **双 SQLite FTS5 + 中日韩 2-gram + 人声防稀释双池 + 调用方 Agent 多词语义扩展（`queries=[...]`）** |
| **多机访问与办公电脑隔离** | Git / 网盘同步 | 本机文件路径 | 本机 MCP / 文件同步 | 云端托管 API | **单中心四态演进：`stdio` / SSH / TLS `POST /mcp` / `--remote` + 只读 `read_token`** |

---

## 对 SecondBrain 取舍的坦诚说明

我们同样明确写出 SecondBrain **刻意不做** 的边界：

1. **核心不内置强制本地向量库**：在完全脱离调用方 Agent 的纯离线环境下，无向量索引的同义改写召回弱于专用 Embedding 检索。我们用这一取舍换来零依赖债务、毫秒级确定性检索、零 API 成本与精确原话坐标溯源（同时底层预留可选 `engine: fts | hindsight | hybrid` 外挂派生索引桥，不影响主真源）。
2. **个人主权优先，不做多租户团队 SaaS**：它服务于个人的长期私有底座与跨设备访问，而不是带复杂权限和计费后台的企业协同知识库。
3. **重治理胜于“放任 AI 随便改”**：由于代码禁止 AI 覆盖 `00-原则层/`、`01-记忆层/` 与人类已确认的 `02-上层空间/` 页面，AI 只能向待复核队列提议，不会替你悄悄改写核心认知。

---

## 与现有工具自然配合（无需推倒重来）

SecondBrain 的定位是**叠加在你现有工具之上的个人记忆微内核**，而不是要求你放弃原有工作流：

- **搭配 Obsidian**：`vault/` 全部是标准纯 Markdown，随时直接用 Obsidian 打开浏览；已有历史笔记库也可通过 `markdown_archive` 安全回灌。
- **搭配 `CLAUDE.md` / `AGENTS.md`**：单个代码仓的构建、测试和代码风格继续放 `AGENTS.md`；跨项目个人偏好、过往决策原话与防踩坑记录交给 SecondBrain MCP（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`）。
- **搭配 Apple Notes**：把高频涂改的备忘录映射到可变的 `live-notes/` 镜像区，不污染只追加的 `01-记忆层/`，定稿后再一键单向冻结归档。

下一步可阅读 [高频使用场景（`docs/zh-CN/USE_CASES.md`）](USE_CASES.md) 或直接按 [AI 一句话装机指南（`docs/zh-CN/AGENT_ONBOARDING.md`）](AGENT_ONBOARDING.md) 在隔离沙盒或真实本机历史中体验。
