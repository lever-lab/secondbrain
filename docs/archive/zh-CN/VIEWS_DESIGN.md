[English](../VIEWS_DESIGN.md) | 简体中文

> **[只读历史归档]** 本文件为早期阶段 2（`02-事件与视图层/`）历史设计稿，仅作机制溯源留档，**不再更新**。现行架构、接口与检索规范请查阅：[`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md)、[`../../zh-CN/INTERFACES.md`](../../zh-CN/INTERFACES.md)、[`../../zh-CN/RETRIEVAL_DESIGN.md`](../../zh-CN/RETRIEVAL_DESIGN.md) 与 [`../../zh-CN/USER_MANUAL.md`](../../zh-CN/USER_MANUAL.md)。

# 事件与视图层设计（`02-事件与视图层/` · 历史归档）

状态：**历史阶段设计参考（目录结构与现行调度以 [`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md) 与 [`../../zh-CN/ROADMAP.md`](../../zh-CN/ROADMAP.md) 为准）。** 现行运行态位于 `02-上层空间/事实与状态/`（`lever_secondbrain.views` + `lever_secondbrain.state`，由 `scripts/capture_tick.sh` 自动增量刷新 FTS5，由 `scripts/jobs/nightly.sh` 统一调度）。

本文定义第二大脑 v2 阶段 2（`02-事件与视图层/`）的完整设计。它位于原始证据底库（`01-记忆层/`）与长期专题沉淀（`03-认知与知识层/`）之间，是日常高频查询的主入口。

## 1. 要解决的问题

基于 `01-记忆层/` 的真实问答测试暴露出两个典型问题：

1. **总览问答慢、上下文重**：问“我今天做了什么”时，Agent 只能硬啃多个平台的原始日档（上百条长对话）现读现总结，耗时接近三分钟。
2. **容易把旧过程当成当前现状**：按时间堆叠的流水记录里包含早期提议、旧账号名和未完成步骤；缺少终态投影时，Agent 容易把中间过程误报成现状。

`02-事件与视图层/` 专门解决这两个问题，同时保持 `01-记忆层/` 只增不改、纯作原话证据底库。

## 2. 三视图结构（横向、纵向与一屏快照）

`02-事件与视图层/` 下所有文件均为**纯派生视图**，随时可从 `01-记忆层/` 与事实文件重建，不承载不可逆孤本数据。

### 2.1 每日事记（`每日事记/YYYY-MM-DD.md`）—— 横向按天看
- 每天一份极简 Markdown（几百字）。
- 汇总当天跨全部对话平台的主线进展、已拍板决定与未完待办，并挂上 `01-记忆层/` 的精确 `coordinate` 坐标。
- 用于秒答“今天 / 昨天做了什么”，把多分钟原始扫描压到几秒内。

### 2.2 事件总检索表（`事件总检索表.md`）—— 纵向按事件串
- 全库唯一一张跨天事件总表，将同一事件在不同日期的进展串成一条线。
- 标准字段：事件、状态、首次提出、最近更新、一句话最新现状、卡点 / 下一步、原话坐标。
- **最新现状覆盖旧过程**：改名、付款、换方案或阶段完成时，总表直接更新为核实后的当前状态，不保留误导性的旧过程表述。

### 2.3 热记忆卡（`热记忆卡.md`）—— 顶部一屏快照
- 硬性控制在 1 屏以内。
- 从 `事件总检索表.md` 自动投影出当前最活跃的主线、近期关键决定与未闭环卡点，让新开窗口的 Agent 一秒进入状态。

## 3. 权威事实文件终态校对

对话流水记录的是意图、讨论和拍板，而最终落地的工程事实通常记录在已落盘文件中。

生成或更新 `02-事件与视图层/` 时，提炼器采用双源输入：
1. **主输入**：`01-记忆层/` 的双边对话（`user` + `assistant`，跳过 `record` 过程日志噪音），保证“同意”“按第 2 条办”这类短句能还原完整上下文。
2. **终态校对源**：`vault/演进日志.md`、硬件与运维台账（`ops-inventory`）、仓库 `CHANGELOG.md` 等已落盘事实文件。涉及账号名、服务器 IP、付款确认、部署状态等最终结果时，以校对后的事实文件为准。

## 4. 查询路由与角色过滤规则

已接入第二大脑的 Agent 遵循自然语言自动触发（见 [`../../zh-CN/AGENT_ACCESS.md`](../../zh-CN/AGENT_ACCESS.md)），并按问题类型路由：

| 问题类型 | 读取路径 | 角色过滤策略 |
| --- | --- | --- |
| 当天或近期总览（如“我今天做了什么”） | 优先读 `02` 层的 `每日事记`；若当日最后一次视图生成后仍有新增对话，只补查截点之后的 `01` 层增量。若所问日期是已结束的过去日期（严格早于今天），且该日每日事记已存在且 `cutoff` >= 23:55，则直接信任 `02` 层每日事记，跳过 `01` 层增量补查；仅当用户要求原话、精确细节或还原现场时才下钻 `01` 层。今天，以及 `cutoff` < 23:55 的过去日期，仍按“`02` + 截点后 `01` 增量”处理。 双边全查（`user` + `assistant`），跳过 `record` 过程噪音 |
| 某事件/项目现状（如“某事进展到哪了”） | 先读 `热记忆卡.md` 与 `事件总检索表.md`；仅在追问细节时按 `coordinate` 下钻 `01` 层 | 下钻时双边查看 |
| 核对本人原话（如“我当时怎么说的”） | 直接通过 CLI 查 `01` 层 | `--role user` |
| 完整复现某段讨论现场 | 按 `session` 查 `01` 层 | 成对拉取 `user` + `assistant`（按需含 `record`） |

本批已同步补齐：
- `lever_secondbrain.query.cli` 的 `date`、`search`、`session`、`sessions` 已支持 `--role` 过滤参数（支持 `user`、`assistant`、`record`、`note`、`all` 或逗号组合）。
- 上述路由与角色过滤引导已写入 `skills/secondbrain/SKILL.md` 与 `skills/secondbrain-memory/SKILL.md`。

## 5. 更新节奏与成本控制

- **定时增量更新**：默认每天低峰期由外置模型池自动增量更新一次（不消耗 Grok 主额度），只处理有新增 `01` 记录或事实文件变动的日期与事件。所用模型来自统一模型配置中的 `default` 档（见 [`../../zh-CN/MODEL_CONFIG.md`](../../zh-CN/MODEL_CONFIG.md)）。
- **手动按需触发**：保留确定性 CLI 命令，随时可重算单日视图或全量重建 `02` 层。


## 6. 事实与状态运行态：检索、统一查询与增量 Hindsight

收敛后的运行模块为 `02-spaces/state/`（`事实与状态/`）下的 `lever_secondbrain.state`，绝不修改 `01-memory/`。

- **本地 FTS5/BM25 检索**：`python3 -m lever_secondbrain.state.cli index|search` 维护 `.runtime/state/fts5.sqlite`，支持中文按字间距建索引、mtime/size 增量更新，以及日期/角色/来源过滤。
- **统一查询入口**：`python3 -m lever_secondbrain.state.cli query QUERY [--mode auto|fts|hindsight|hybrid] [--limit N]`（默认 `auto`）。`auto` 模式以 1 秒超时探测本地 Hindsight（交互查询的物理时延预算），将原文引述、文件名、ID 与日期路由到 FTS5，将语义或时间线问题路由到 Hindsight；Hindsight 不可达或报错时无缝回退到 FTS5，并在结果中标记 `fallback_used` 与 `fallback_reason`。JSON 输出包含 `mode_requested`、`engine_used`、回退信息与 `results`。Hindsight 命中通过 `document_id` 与分块元数据映射回原始的 `source`、`date`、`chunk` 与 `coordinate`；`hybrid` 同时查询两个引擎并按坐标去重合并。
- **Hindsight 增量同步**：`sync-hindsight` 在 `.runtime/state/hindsight_cursor.json` 中保存逐块 sha256 游标以及顶层 `chunk_chars`。追加与局部修改只发送新增/哈希变化的块，`document_id` 仍是块序号、`update_mode=replace`；文件缩短时通过本地 Hindsight 的 `DELETE /v1/default/banks/{bank}/documents/{document_id}` 删除尾部文档，服务不支持或删除失败时记入 `pending_cleanup` 下次重试。旧的 size/mtime 游标保守迁移（未变化且已同步完成的文件仅在本地补齐哈希不重发；未变化的部分同步文件从已同步前缀续跑；已变化的旧文件按旧前缀逻辑从第 0 块重发，之后转为哈希游标）。未传 `--chunk-chars` 时沿用记录值；旧游标则仅在唯一候选能对上全部未变化文件的 `chunks_total` 时推断沿用，否则报告 `chunk_chars_mismatch` 并拒绝真实发送（dry-run 只报告）。显式 `--chunk-chars` 始终被尊重，与游标不同时报告 `chunk_chars_changed`，同步成功后写回实际值。
- **技能路由**：两个技能在通用检索/回忆时调用 `python3 -m lever_secondbrain.state.cli query`，同时保留 `lever_secondbrain.query.cli` 用于精确日期、会话、坐标与角色过滤查询。
