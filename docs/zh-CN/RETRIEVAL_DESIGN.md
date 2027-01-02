[English](../RETRIEVAL_DESIGN.md) | 简体中文

# 检索层与统一读面设计规范（`lever_secondbrain/query/` + `lever_secondbrain/state/` + `lever_secondbrain/recall/`）

> 定义基于只追加 `01-记忆层/`、可重建 `.runtime/state/fts5.sqlite` 与独立上层空间索引 `.runtime/state/upper_fts.sqlite` 的零依赖检索架构，以及可选派生向量层的统一返回契约与启用门槛（核心接口总览见 [`INTERFACES.md`](INTERFACES.md)）。

## 1. 核心原则：按人的四类查找动作分流

1. **确定性直切（零搜索开销）**：已知平台、时间段、`session` 或精确坐标时，直接调用 `lever_secondbrain.query.cli`：
   - `range --from "<YYYY-MM-DD HH:MM>" --to "<YYYY-MM-DD HH:MM>" [--source <平台>] [--role user,assistant] [--group-by-session]`（原生支持跨午夜，同日可简写 `--date YYYY-MM-DD --from HH:MM --to HH:MM`；按 `session` 分组防止并发多窗口串台）。
   - `session <session_id> --role user,assistant`（跨天还原完整会话）。
   - `sessions [--date YYYY-MM-DD] [--source <平台>]`（附带 `first_preview` 与 `last_preview` 短预览，一眼识别目标窗口）。
   - `get "<rel_path>#<entry_id>"`（按坐标逐字无损取回原文）。
   - 所有按日期或时间段读取的操作均先按文件名前缀 `YYYY-MM-DD` 剪枝，避免全盘读无关月份的记忆原档。
2. **本地索引全文检索（默认）**：通过 `python3 -m lever_secondbrain.state.cli query "<问题>"`（或 `search`）检索 `.runtime/state/fts5.sqlite`（纯 Python 标准库 SQLite FTS5，零常驻服务、毫秒级响应）。
3. **换说法 / 模糊语义查找**：默认由「两阶段宽松 FTS5 + 服务端批量同义词扩展合并去重（`sb_recall(queries=[...])` / `lever_secondbrain.recall.cli recall --alt-query`）」承接，单次调用即可同时跨上层空间与 `01-记忆层` 完成同义合并去重；Hindsight 与未来可选本地轻量向量均作为 `.runtime/state/` 下的可重建派生缓存。
4. **进展与跨天脉络**：每日概览统一路由至 `sb_trace(mode="daily")`（不要手工扫 `02-spaces/state/daily/` 目录）；当摘要存在且 `cutoff < 23:55` 时自动附带 `cutoff` 之后的 `01-记忆层` 增量，若当日摘要尚未生成则自动切换为 `live_fallback`（当日命中 + `session_summary`）。仅在需要原文细节时再按坐标下钻 `01-记忆层/`。

## 2. FTS5 Schema v2 与排序链路

- **Schema v2 自动升级**：`.runtime/state/fts5.sqlite` 新增可过滤的 `session` 列与秒级 `ts` 列；检测到旧版 v1 索引时，`lever_secondbrain.state.cli index` 自动平滑重建。
- **两阶段中文召回**：
  - **第一阶段（`exact`）**：精确中文连续短语 + 全词 `AND`，保障最高精准度。
  - **第二阶段（`relaxed_2gram`）**：当精确命中不足时自动触发，将较长中文连续词切分为重叠 2-gram 做 `OR` 召回并按词项覆盖率过滤低相关噪音，排在精确命中之后返回。
- **双池防饿死候选初筛与信噪比加权排序**：当未显式指定 `role` 过滤时，`lever_secondbrain/state/fts.py` 在 `exact` 与 `relaxed_2gram` 两阶段各并行拉取两路索引候选池——**人类原声保护池**（`role IN ('user', 'note')`）与**全局混合池**（全角色）——按 `coordinate` 合并去重后再统一走 `ROLE_WEIGHTS`（`user` > `note` > `assistant` > `import` > `record`）与温和时间新鲜度微加权，彻底杜绝几十条 AI 长回复在加权前把短 `user` 原话挤出候选池（零 Schema 变更，显式传 `role` 时仍走单路查询）。
- **相邻上下文窗**：传入 `--context N` 时，为每条命中附带同文件（优先同 `session`）前后相邻的脱敏短预览（`context.before` / `context.after`），一步看懂上下文指代。
- **并发写锁、原子重建、过滤版本与全读链隐私护栏**：
  - `lever_secondbrain/state/fts.py` 所有写操作经 `.runtime/state/.fts5.lock` 跨平台独占文件锁（`lever_secondbrain/runtime/filelock.py`：POSIX `fcntl.flock` / Windows `LockFileEx`）串行化；`reset=True` 先在同目录临时库建完再经 `os.replace()` 原子替换并清理旧 WAL/SHM 旁文件；`meta` 表同步维护 `schema_version` 与 `filter_version`，过滤规则升级时自动触发重建。
  - `reader.py`（`Path.relative_to()`）、`privacy.py`（`is_protected_path` + 结构化 `has_stop_marker`）与 `planes.load_suppressed_entries()` 覆盖全读链（`reader`、`fts`、`recall/service`、`views/builder`），在不破坏 `01-记忆层/` SHA-256 指纹链的前提下对受保护目录、显式 `ai-stop`/`禁止读取` 文件及 `capture_suppressed_ids.txt` 逻辑撤回条目执行代码层硬拦截。
  - `lever_secondbrain.state.cli query` 命中活跃外部资产时自动附带伴随 `assets` 字段返回，绝不污染 `fts5.sqlite` 索引。

## 3. 统一返回契约与可选向量启用信号

无论底层使用 `fts`、`hindsight`、`hybrid` 或未来插上的本地轻量向量，对外统一吐出同一套结果字段：

```json
{
  "coordinate": "dialogue/2026-12-27__agy.md#agy-...",
  "session": "774ee3ce-...",
  "date": "2026-12-27",
  "time": "01:16",
  "ts": "2026-12-27T01:16:04+08:00",
  "role": "user",
  "source": "agy",
  "stream": "dialogue",
  "entry_id": "agy-...",
  "score": 1.2345,
  "match_stage": "exact",
  "snippet": "...",
  "context": {"before": [], "after": []},
  "engine": "fts"
}
```

- **零废探与全链路过滤透传**：`lever_secondbrain.state.cli query`、`lever_secondbrain.recall.service.recall()`、`lever_secondbrain.recall.cli recall`、MCP `sb_recall`（stdio / `--remote` / Streamable HTTP `POST /mcp`）与 HTTP `GET /v1/recall` 统一透传 `role`、`source`、`date_from`、`date_to`、`stream` 与 `context`（`0..3`，返回脱敏 `{before, after}`）。Hindsight 默认关闭，仅在显式配置 `SB_HINDSIGHT_ENABLED=1` 时启用；带过滤条件的查询、精确/日期/坐标/ID 查询，以及默认未开启 `SB_HINDSIGHT_ENABLED=1` 的环境均直走本地 FTS5，不触发多余网络探活。
- **本地轻量向量启用门槛与零冗余观测信号**：不按固定条数门槛强行上向量；复用既有审计与复盘台账采集客观信号：
  - 被动信号：`lever_secondbrain.runtime.audit.summarize_access()` 统计 `zero_hit_recalls`（覆盖全部模块中 `ok=True`、`hits == 0` 的 `recall`/`sb_recall`/`query`/`search` 调用）并在 `lever_secondbrain.runtime.health --recent-reads` 展示（零查询词持久化、不影响健康状态）；
  - 主动信号：`lever_secondbrain/safeguards/store.py` 在 `FAILURE_CLASSES` 中纳入 `"recall_miss"`，确认为真实漏召回（连多组 `queries` 同义扩展也捞不到已知历史原话）时直接经 `lever_secondbrain.safeguards.cli record --failure-class recall_miss` 记入既有复盘台账。
  - 仅当出现以下真实信号之一时，在 `.runtime/state/` 启用可重建的本地轻量向量派生索引：
    1. 日常使用中频繁出现真实漏召回（由 `zero_hit_recalls` 趋势与复盘台账 `recall_miss` 实证）；
    2. 上线了面向人类直接输入大白话搜索的界面（无强 Agent 辅助拆词）；
    3. 「拿一段新思考跨领域零同词联想历史旧认知」成为高频刚需。

## 4. 统一读/调用层（`lever_secondbrain/recall/`）与独立上层空间索引

为在不触碰、不迁移 `.runtime/state/fts5.sqlite` 的前提下补齐「写侧已覆盖全上层空间、读侧仍偏重 `01-记忆层`」的结构断层，`lever_secondbrain/recall/` 提供面向 Agent 真实场景的只读统一门面与独立轻量上层空间索引：

- **独立轻量上层空间索引（`.runtime/state/upper_fts.sqlite`）**：
  - 纯 Python 标准库 SQLite FTS5（`unicode61 remove_diacritics 0`），覆盖 9 类上层来源：`principles`（原则层与细分原则）、`cognition`（正式认知页）、`hypothesis`（待验假设池）、`safeguards`（防呆清单 + 复盘台账）、`knowledge`（领域知识笔记，跳过 `_categories.md` / `INDEX.md`）、`assets`（仅索引 `working`/`evergreen` 活跃登记元数据，绝不越界读取外部资产正文）、`timeline`（事件总检索表、热记忆卡、大事记与年度时间轴）、`leverage`（杠杆与产出）与 `live_notes`（`02-上层空间/事实与状态/活备忘录/` 活跃镜像区，严格排除 `_archived/`、受保护路径与 `ai-stop`）。
  - 在 `.runtime/locks/upper_fts.lock` 互斥保护下通过同目录临时库（`journal_mode=DELETE`、`chmod 0o600`）经 `os.replace()` 原子替换，并接入 `scripts/jobs/nightly.sh` 的 `upper-index` 步骤。
  - **隐私与权威硬红线**：所有文件先过 `privacy.is_protected_path`、目录 containment 与结构化 `has_stop_marker` 硬拦截；标题、摘要、正文与中文分词 `search_text` 全量过 `privacy.redact`；`cognition` 中 `authority == "superseded"` 页以及已退役/已替代资产严格排除，永不入库或召回。
  - **只读沙箱零失败兜底**：查询时优先以 `mode=ro` 只读 URI 连接 `upper_fts.sqlite`；当索引尚未建立或在 `0555`/`0444` 只读沙箱中不可读时，自动退回内存 SQLite `:memory:` FTS5 实时构建并检索，实现零磁盘写入。
- **严格分栏与权威加权的统一读原语（`lever_secondbrain.recall.cli`）**：
  - `brief`：返回紧凑能力一行目录（`one_liner`）、活跃偏好（优先 `.runtime/state/live-brief.md`，否则实时读取）与置顶简报（优先 `.runtime/state/pinned-brief.md`，否则实时汇总），支持 `--domain` / `--topic` 附加相关原则、认知、防呆与热记忆卡摘要。
  <!-- quota-ok: physical per-request multi-query fan-out cap and adjacent turn context window bound -->
  - `recall`：按固定顺序严格分栏返回 `sections`（`principles`、`cognition`、`hypotheses`、`safeguards`、`knowledge_and_assets`、`timeline`、`leverage`、`live_notes`、`memory_evidence`），空栏直接省略，严禁将 `01-记忆层` 与 `02-上层空间` 混排成单一 Top-K。`cognition` 栏内强制按权威排序（`verified > confirmed > pinned 加权 > auto > needs_review`，同级按 BM25 与更新时间排）；若 `fts5.sqlite` 尚未建库，优雅标注 `memory_status = "memory_index_missing"` 而不阻断上层召回。Phase 9E 新增批量同义词扩展 `queries`（与 `query` 保序去重合并，硬上限 `MAX_RECALL_QUERIES = 6`）与 `01-记忆层` 全可选过滤参数（`role`/`source`/`date_from`/`date_to`/`stream`/`context` `0..3`）：上层空间在单次只读连接（含 `:memory:` 回退）上按 `(layer, path)` 去重并按 `_layer_sort_key` 严格保序，底层按 `coordinate` 保留最优 `(exact_priority, score)`，整次调用仅记 1 条无隐私元数据审计，并将同义词拆词与 `role="user"` 防稀释指引直接写入 MCP `sb_recall` 工具描述。
  - `preflight`：行动前避坑检查，聚焦 `safeguards`（`checklist_hits`、`ledger_hits`）与 `principles`（`principle_hits`），无命中显式返回 `total_hits = 0`。
  - `trace`：统一精确回溯路由，支持 `session`、`range`、`date`、`daily`、`get`（完整保留原文 `coordinate`）与 `timeline`。`mode="daily"` 自动拼接每日事记与 `cutoff` 后增量（`include_delta=True`），并在摘要缺失时无报错切回 `live_fallback`；`mode="date"` 与 `mode="range"` 统一执行有界返回限制（默认 `50` / 上限 `500` 条，<!-- quota-ok: physical MCP/HTTP tool-response payload safety cap preventing context overflow -->支持 `group_by_session` 与超限 `session_summary` 导航）。
  - **写硬读韧 `views/builder.py`**：外发视图构建支持 `429`/`5xx`/网络瞬态重试、报错信息先脱敏后截断、写前按 `memory_dir` 逐条核验坐标并剥离幻觉占位符，同时受 `PlanePolicy` 守卫（拒绝写入 `immutable`、覆盖 `curated` 前强制校验派生标记头）。
  - `manifest`：毫秒级纯只读动态能力目录（`streams`、`spaces`、`indexes` 与紧凑 `one_liner`），动态感知新增 DIY `streams.toml` 与非空领域知识分类，绝不泄露绝对路径或凭据。
  - 全部读原语统一经 `lever_secondbrain.runtime.audit.record_access(root, module="recall", ...)` 记录脱敏元数据审计，绝不持久化原始查询词、目标词或坐标。
