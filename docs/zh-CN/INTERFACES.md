[English](../INTERFACES.md) | 简体中文

# 核心接口总表

机器可读真源：[`lever_secondbrain/runtime/contracts.py`](../../lever_secondbrain/runtime/contracts.py)。
所有 CLI 模块、子命令与技能路径均由 `lever_secondbrain/tests/test_contracts_and_health.py` 自动做漂移校验。
运行环境前置：仅需 Python 3.9+ 标准库（`lever_secondbrain/runtime/toml_compat.py` 在 Python 3.11+ 上使用 `tomllib`，在 Python 3.9/3.10 上自动回退内置标准库解析器）。

## 六大核心管线

| 管线 | 主 CLI | 子命令 | 补充 CLI | 技能 | 执行模式 |
| --- | --- | --- | --- | --- | --- |
| `store` | `lever_secondbrain.state.cli` | `index`、`search`、`query`、`sync-hindsight`、`recall`、`status`、`pref`、`live-notes` | `lever_secondbrain.views.cli`（`build`、`timeline`、`rollup-milestones`、`promote`、`init-curated-git`）、`lever_secondbrain.assets.cli`（`mounts`、`register`、`list`、`search`、`resolve`、`promote`、`retire`、`pin`、`unpin`、`check`、`gc-plan`）、`lever_secondbrain.media.cli`（`resolve`、`list`、`check`）、`lever_secondbrain.runtime.gc`（`run`、`status`、`checklist`、`rotate-logs`） | `skills/secondbrain/SKILL.md` | `deterministic`、`api` |
| `capture` | `lever_secondbrain.capture.cli` | `list`、`run`、`tick`、`discover`、`append`、`ingest-jsonl`、`check-adapter` | `lever_secondbrain.capture.sync`（`emit`、`ingest`、`flush`） | `skills/secondbrain-memory/SKILL.md` | `deterministic` |
| `query` | `lever_secondbrain.query.cli` | `date`、`range`、`search`、`get`、`session`、`sessions` | `lever_secondbrain.recall.cli`（`brief`、`recall`、`preflight`、`trace`、`manifest`、`index`）、`lever_secondbrain.mcp.server`（stdio MCP） | `skills/secondbrain-memory/SKILL.md` | `deterministic` |
| `cognition` | `lever_secondbrain.knowledge.cli` | `init`、`capture`、`capture-scan`、`extract`、`prepare`、`apply`、`remove`、`consolidate`、`confirm`、`supersede`、`feedback`、`unexclude`、`pin`、`unpin`、`list`、`brief`、`status` | — | `skills/cognition-extract/SKILL.md` | `deterministic`、`api`、`agent-hosted` |
| `safeguards` | `lever_secondbrain.safeguards.cli` | `init`、`record`、`close`、`checklist-add`、`checklist-remove`、`audit`、`daily-review`、`monthly-audit`、`promote-scan`、`integrity`、`status` | `lever_secondbrain.runtime.planes`（`status`、`classify`、`suppress`、`unsuppress`）、`lever_secondbrain.runtime.seal`（`status`、`seal`、`unseal`、`extract-out`、`redact`） | — | `deterministic`、`api` |
| `backup` | `lever_secondbrain.backup.cli` | `run`、`snapshot`、`sync`、`verify`、`status` | — | — | `deterministic` |

## 核心记忆流与源驱动协议

由 [`lever_secondbrain/runtime/contracts.py`](../../lever_secondbrain/runtime/contracts.py) 与 [`lever_secondbrain/paths.toml`](../../lever_secondbrain/paths.toml) 统一声明：

- **4 个内置核心记忆流（`CORE_MEMORY_STREAMS`）**：`dialogue`（`dialogue/`，中文库 `对话/`）、`note`（`notes/`，中文库 `随手记/`，默认角色 `note`）、`writing`（`writings/`，中文库 `文章与日记/`，默认角色 `note`）、`reference`（`references/`，中文库 `资料与索引/`，默认角色 `import`）。原 `[substores]` 已合并收口进 `[streams]`；按需客观流（健康、设备、日程、脱敏财务快照等）在本地 `vault/01-memory/streams.toml` 声明，并支持 `default_role`。
- **4 类采集源形态插件（`CAPTURE_SOURCE_KINDS`，定义于 `lever_secondbrain/capture/adapters/base.py`）**：
  - `stream`：追加日志型（文件/字节偏移游标增量追尾，所有已注册对话适配器默认归属此类）；
  - `snapshot_diff`：可编辑文档快照型（正文内容哈希实质变化时单向追加快照）；
  - `batch_import`：历史批量回灌型（保留真实创作时间，强制拆分原创 `note` 与剪藏 `import`）；
  - `summary_pointer`：聚合 / 指针型（客观日汇总 `record` 与 `media://` 或结构化账本文字锚点）。
- **注册表、`local:<slug>` 热挂载与 `tick` 调度字段**：`lever_secondbrain.capture.registry` 内置 12 个适配器（完整覆盖六大 Tier 1 主力宿主 `claude_code`、`codex`、`agy`、`dsh`、`workbuddy`、`qwen`）并支持从 `.runtime/adapters/<slug>.py` 免改内核热挂载 `local:<slug>` 本地外挂（严格 slug 正则 + `resolve().relative_to()` 防穿越/符号链接逃逸，自动包装极简 `CaptureAdapter.iter_entries()` 协议）。`lever_secondbrain.capture.registry.list_adapters()` 显式返回每个适配器的 `source_kind`（`--include-local` 可列出本地外挂）。`.runtime/capture_sources.toml` 的每个 `[[source]]`（及 `lever_secondbrain.capture.cli run`）支持可选 `stream`、`default_role`、`stale_after_hours` 与 `interval_seconds`（健康来源在冷却间隔内返回 `status = "skipped_interval"` 且不重置异常探针；`--no-cursor` 可跳过间隔限制）。`lever_secondbrain.capture.cli tick --with-index [--since-days N]` 在本轮成功且 `written > 0` 或 FTS5 索引尚不存在时自动执行增量 `lever_secondbrain.state.fts.index_memory()` 并将结果写入 `report["fts_index"]`，同时支持可选 `--since-days N` 渐进首灌护栏过滤老历史。
- **3 档按格式 DIY 采集 CLI 与契约自检器**（完整规范见 [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md)，脚手架见 [`../../templates/diy/README.md`](../../templates/diy/README.md)）：
  - 第 1 档（`lever_secondbrain.capture.cli append`）：单条主动写入，支持 `--stream`、`--source`、`--role`、`--time`、`--id`、`--origin`、`--session`、`--machine`、`--file`/位置文本/`stdin`、`--dry-run`、`--json`（硬拦截 `ai-stop` 与受保护 `--file` 路径）；
  - 第 2 档（`lever_secondbrain.capture.cli ingest-jsonl`）：跨语言 `sb-entry-v1` JSONL 批量幂等导入，支持 `--file`/`stdin`、`--stream`、`--default-role`、`--source`、`--machine`、`--dry-run`、`--json`（跳过含 `ai-stop` 行并计入 `skipped_stop_marker`）；
  - 第 3 档（`local:<slug>` + `lever_secondbrain.capture.cli check-adapter <adapter> --sample <path> [--stream S] [--json]`）：隔离临时沙盒契约自检，自动校验格式与 `validator`、二次复跑幂等、`ai-stop` 与受保护目录在 `reader`/FTS5 零泄露，以及带时区 `ts` 与坐标回读保真（退出码 `0` PASS / `1` FAIL）。
- **`apple_notes`（`snapshot_diff` 与 `sink="live_notes"`）CLI 与配置参数**：`lever_secondbrain.capture.cli run apple_notes --src apple-notes://local|<样例路径>` 支持 `--sink local|outbox|remote|live_notes`、`--exclude-folder NAME`（可重复）、`--include-folder NAME`（可重复）、`--since-days N` 与 `--osascript-timeout SECONDS`（默认 `60`）。`.runtime/capture_sources.toml` 中对应 `[[source]]` 字段为 `sink`、`exclude_folders`、`include_folders`、`since_days`、`osascript_timeout`、`interval_seconds`，以及 `sink = "live_notes"` 时可选的 `freeze_folders` 与 `freeze_stream`（默认 `"writing"`）。`sink = "local"` 时快照游标保存在 `.runtime/cursors/apple_notes_snapshots.json`；`sink = "live_notes"` 时按 1 对 1 原地镜像至 `vault/02-上层空间/事实与状态/活备忘录/`（英文库 `live-notes/`），除命中 `freeze_folders` 外绝不写 `01-记忆层/`。
- **`markdown_archive`（`batch_import`）CLI 与规则契约**：`lever_secondbrain.capture.cli run markdown_archive --src <归档目录或文件>` 支持 `--rules PATH`（可选本地 TOML 路由与过滤规则，模板见 [`../../templates/runtime/markdown_archive_rules.example.toml`](../../templates/runtime/markdown_archive_rules.example.toml)）、`--media-mount NAME`（伴随音频 `media://` 逻辑指针）与 `--report-json PATH`（原子写入 `0o600` 预览/导入 JSON 报告，零敏感值泄露）。内置不可关闭的多层隐私与受保护区硬拦截（符号链接逃逸、受保护路径、`.secondbrainignore` 与 `metadata/sensitive-skip-manifest.json` 路径命中绝不打开、frontmatter 敏感标记、`ai-stop`、`PII_PATTERNS` 且 `secret` 不可关闭）、真实创作日期解析（标题/文件名早于迁移 `created_at` 时自动回正、无日期默认跳过绝不造假日期）、确定性正文去重，以及纯 `entry_id` 幂等（不读写 `capture_cursor.json`）。`lever_secondbrain.capture.cli tick` 明确拒绝调度 `source_kind == "batch_import"` 适配器。

## 周期作业契约与别名合并

`lever_secondbrain.runtime.health` 仅对**历史曾运行过**的周期作业检查是否超期（空白新库无运行记录时保持 `status == "ok"`）。当调度脚本与引擎内部使用不同任务键时，体检会合并别名键并取最新时间戳；任何作业的 `details.entries_dropped > 0` 都会直接将健康状态升为 `degraded`。

| 作业名 | 所属管线 | 注册任务键 | 超期窗口（小时） | 执行模式 |
| --- | --- | --- | --- | --- |
| `capture-scan` | `cognition` | `capture-scan` | `36` | `deterministic` |
| `daily-digest` | `store` | `daily-digest` | `36` | `api` |
| `daily-review` | `safeguards` | `daily-review` | `36` | `deterministic` |
| `promote-scan` | `safeguards` | `promote-scan` | `36` | `deterministic` |
| `fts-index` | `store` | `fts-index` | `36` | `deterministic` |
| `upper-index` | `store` | `upper-index` | `36` | `deterministic` |
| `integrity-check` | `safeguards` | `integrity-check` | `36` | `deterministic` |
| `backup` | `backup` | `backup` | `36` | `deterministic` |
| `cognition-extract` | `cognition` | `knowledge.extract`、`weekly-extract` | `240` | `api`、`agent-hosted` |
| `safeguards-audit` | `safeguards` | `safeguards.audit`、`monthly-audit` | `960` | `api` |
| `rollup-milestones` | `store` | `rollup-milestones` | `960` | `deterministic` |
| `assets-audit` | `store` | `assets-audit` | `960` | `deterministic` |
| `media-audit` | `store` | `media-audit` | `960` | `deterministic` |

`scripts/jobs/monthly.sh` 通过 `scripts/run_locked_job.sh` 依次执行 `monthly-audit`、`rollup-milestones`、`assets-audit` 与 `media-audit`（正常发现待关注项的退出码 `3` 会记录进日志而不导致调度器报错）。`scripts/jobs/nightly.sh` 在 `.runtime/state/memory_integrity.json` 存在时于 `upper-index` 之后、`backup` 之前自动执行 `integrity-check`（`lever_secondbrain.safeguards.cli integrity checkpoint --json`）。

## 统一读/调用层（`lever_secondbrain.recall.cli`）

面向 Agent 真实场景的只读统一检索门面，横跨 `00-原则层/`、`02-上层空间/` 与 `01-记忆层/`，由独立轻量索引 `.runtime/state/upper_fts.sqlite` 驱动（只读沙箱无库时自动退回零磁盘写入的 `:memory:` FTS5）：

```bash
python3 -m lever_secondbrain.recall.cli brief [--domain DOMAIN] [--topic TOPIC] [--text|--json] [--vault PATH]
python3 -m lever_secondbrain.recall.cli recall [QUERY] [--alt-query Q ...] [--layers LAYERS] [--domain DOMAIN] \
    [--role ROLES] [--source SRC] [--from-date YYYY-MM-DD] [--to-date YYYY-MM-DD] \
    [--stream S] [--context N] [--limit-per-layer N] [--memory-limit N] \
    [--mode auto|fts|hindsight|hybrid] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli preflight TARGET [--limit N] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli trace --mode session|range|date|daily|get|timeline \
    [--session-id ID] [--from T1] [--to T2] [--date YYYY-MM-DD] [--year YYYY] \
    [--source SRC] [--role ROLES] [--stream S] [--group-by-session] [--no-delta] \
    [--coordinate COORD] [--domain TAG ...] [--level major|normal|all] [--with-metrics] [--limit N] [--vault PATH] [--json]
python3 -m lever_secondbrain.recall.cli manifest [--text|--json] [--vault PATH]
python3 -m lever_secondbrain.recall.cli index [--reset] [--dry-run] [--status] [--vault PATH] [--json]
```

- `brief`：返回紧凑开场简报（`manifest_one_liner`、活跃偏好、置顶简报及可选 `--domain`/`--topic` 命中的原则/认知/防呆/热记忆卡摘要）；默认输出紧凑 `--text`，传入 `--json` 输出结构化 JSON。
<!-- quota-ok: physical per-request multi-query fan-out cap and adjacent turn context window bound -->
- `recall`：严格分栏返回 `sections`（`principles`、`cognition`、`hypotheses`、`safeguards`、`knowledge_and_assets`、`timeline`、`leverage`、`live_notes`、`memory_evidence`），空栏自动省略；`cognition` 内按 `verified > confirmed > pinned 加权 > auto > needs_review` 排序并硬排除 `superseded` 页、已退役/已替代资产及 `_archived/` 归档备忘录；`fts5.sqlite` 缺失时优雅返回 `memory_status = "memory_index_missing"` 而不阻断上层召回。支持全可选 `01-记忆层` 过滤参数（`role`、`source`、`date_from`/`--from-date`、`date_to`/`--to-date`、`stream`、`context` 范围 `0..3` 附脱敏 `{before, after}`）与批量同义关键词变体（`queries`/`--alt-query`，上限 `MAX_RECALL_QUERIES = 6` 组唯一非空变体，服务端本地合并去重，严格维持 `_layer_sort_key` 权威序与底层 `coordinate` 最优 `(exact_priority, score)`）。未指定 `role` 时，`lever_secondbrain/state/fts.py` 在 `exact` 与 `relaxed_2gram` 两阶段均执行「人类原声保护池（`user`/`note`）+ 全局混合池」双池初筛，防止 AI 长回复在加权前饿死短 `user` 原话。
- `preflight`：行动前避坑检查，返回 `checklist_hits`、`ledger_hits`、`principle_hits` 与 `total_hits`。
<!-- quota-ok: physical MCP/HTTP tool-response payload safety cap preventing client truncation loops -->
- `trace`：统一精确回溯路由，转发至 `lever_secondbrain.query.reader` 与 `lever_secondbrain.views.timeline`，完整保留原文 `coordinate` 并全链过滤已逻辑撤回条目（`capture_suppressed_ids.txt`）。支持可选 `--limit` / `limit`：
  - `mode="range"` 与 `mode="date"` 默认上限 `50` 条（`DEFAULT_RANGE_TRACE_LIMIT = 50`、`DEFAULT_DATE_TRACE_LIMIT = 50`）、硬顶 `500` 条（`MAX_RANGE_TRACE_LIMIT = 500`、`MAX_DATE_TRACE_LIMIT = 500`），支持 `group_by_session`（`grouped: True/False`），超限时返回 `total_matched`、`truncated: true`、不含正文体的紧凑 `session_summary` 与缩小范围提示 `hint`（`recall_audit.jsonl` 标注 `fallback="truncated"`）。
  - `mode="daily"` 自动解析每日事记（兼容本地化目录、`is_protected_path` 与 `has_stop_marker`）并附带 `cutoff` 之后的新增 `01-记忆层` 增量（`include_delta=True` / `--no-delta` 可关闭）：摘要缺失时自动返回 `status="live_fallback"`（`fallback="daily_digest_missing"`、有界 `entries` + `session_summary`）；`cutoff < "23:55"` 或存在增量时返回 `status="partial_with_delta"`；覆盖全天时返回 `status="complete"`。
- `manifest`：纯只读动态能力目录（`streams`、`spaces`、`indexes`、`one_liner`），绝不泄露私有路径或凭据。
- `index`：在 `.runtime/locks/upper_fts.lock` 下原子重建 `.runtime/state/upper_fts.sqlite`（`chmod 0o600`），已接入 `scripts/jobs/nightly.sh`（`upper-index`）并在 `lever_secondbrain.runtime.health` 中提供纯只读 `upper_index` 摘要。

## 纯标准库 stdio MCP Server、远端语义 HTTP API 与只读 `SessionStart` 钩子

- **Stdio MCP Server（`lever_secondbrain.mcp.server`，支持本地直连与 `--remote` HTTPS/HTTP 代理）**：
  ```bash
  # 本地直连模式
  python3 -m lever_secondbrain.mcp.server [--root PATH] [--vault PATH] [--caller LABEL]

  # 远端代理模式（纯标准库 urllib；按 CLI > 环境变量 > .runtime/hub.toml 解析 hub_url 与令牌）
  python3 -m lever_secondbrain.mcp.server --remote [--hub-url URL] [--timeout SECONDS] \
      [--allow-insecure-http] [--root PATH] [--caller LABEL]
  ```
  - 按行 `\n` 分隔的 JSON-RPC 2.0 stdio 协议（支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`；标准错误码 `-32700`/`-32600`/`-32601`/`-32602`）。`stdout` 保持绝对纯净仅输出 JSON-RPC 帧，诊断与异常只写 `stderr`，工具内部错误经 `privacy.redact()` 与令牌擦除脱敏后以 `isError: true` 返回且不导致主循环退出。
  - 直连 `lever_secondbrain.recall.service`、`lever_secondbrain.knowledge.store.capture_thought` 与 `lever_secondbrain.state.prefs.set_pref` 暴露 5 个语义工具：`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`（全只读）与 `sb_capture`（仅限双向门快通道 `kind="thought"|"pref"`，硬拒绝其余种类与一切单向门操作）。
  - **远端代理传输与双令牌守卫**：传入 `--hub-url` 即自动启用 `--remote`，缺少 `hub_url` 启动即返回退出码 `2`；默认拒绝访问非 loopback 主机的明文 `http://`（仅允许 `https://`、loopback `http://` 或显式 `--allow-insecure-http` / `SECONDBRAIN_ALLOW_INSECURE_HTTP=1`），并禁用 HTTP 重定向防止 Bearer Token 泄漏；本地先完成完整参数校验（`-32602`）；4 个只读工具仅带 `read_token`（附 `X-SecondBrain-Caller`），`sb_capture` 仅带 `ingest_token`（未配 `ingest_token` 的只读边缘机在本地直接返回脱敏 `isError: true`，绝不向 `/v1/capture` 发送 `read_token`）；不要求边缘机存在本地 `vault/`，本地无 `.runtime/` 时审计静默跳过。
  - 每次 `tools/call` 仅向 `.runtime/logs/recall_audit.jsonl` 追加 1 条无隐私 `module="mcp"` 元数据记录（底层 `service.py` 传入 `record_audit=False` 避免重复记账）。
- **远端语义召回、快通道与无状态 MCP Streamable HTTP API（`lever_secondbrain.query.server`）**：
  - 100% 向后兼容既有端点（`/health`、`/v1/query`、`/v1/session/<id>`、`/v1/sessions`、`/v1/entry`、`POST /v1/ingest`），并在同一主库进程中零重复业务逻辑同时提供 5 个 REST 语义端点与原生无状态 **MCP Streamable HTTP（`POST /mcp`）**：
    - 只读 REST 端点（强制 `read_token` Bearer 鉴权，未鉴权或误用 `ingest_token` 返回 `401`；包括 `GET /health` 在内的全部路由均以 `403 forbidden_origin` + `Cache-Control: no-store` 拦截任意 `Origin` 头）：`GET /v1/brief?domain=&topic=&format=text|json`、`GET /v1/recall?q=&queries=&layers=&domain=&role=&source=&date_from=&date_to=&stream=&context=&limit_per_layer=&memory_limit=&mode=`（支持重复 `q`/`queries`，非法日期、越界 `context` 或超过 `MAX_RECALL_QUERIES = 6` 返回 `400`；服务端硬顶 `limit_per_layer <= MAX_RECALL_LIMIT_PER_LAYER = 50`、`memory_limit <= MAX_RECALL_MEMORY_LIMIT = 100`）、`GET /v1/preflight?target=&limit=`（硬顶 `limit <= MAX_PREFLIGHT_LIMIT = 50`）、`GET /v1/trace?mode=&session_id=&start=&end=&date=&coordinate=&level=&limit=&source=&stream=`（同时透传 `role`、`group_by_session`、`include_delta`、`date_from`、`date_to`、`year`、`domain`、`with_metrics`）及 `GET /v1/query`（硬顶 `limit <= MAX_QUERY_LIMIT = 500`）。
    - 受控快通道 REST 写端点（`--enable-ingest` 未开启一律返回 `405 read_only`；强制独立 `ingest_token`，用 `read_token` 返回 `401`；请求体上限 `MAX_CAPTURE_BYTES = 256 * 1024`，超限返回 `413`）：`POST /v1/capture` 严格只允许 `kind="thought"`（`text`/`coordinate`、`tags`、`source`、`dry_run`）或 `kind="pref"`（`key`、`value`、`note`、`source`、`dry_run`）。
    - **无状态 MCP Streamable HTTP（`POST /mcp`）**：路由位于 `if not enable_ingest:` 之前，默认只读主库即可提供 4 个只读 MCP 工具并拦截 `sb_capture`。直接委托 `SecondBrainMCPServer(..., audit_module="mcp_http", allow_capture=..., relativize_paths=True)`：
      - **Origin 与双令牌守卫**：带非空 `Origin` 头一律返回 `403 {"error": "forbidden_origin"}`（防 DNS Rebinding）；强校验 `Authorization: Bearer <read_token>`（缺/错/误用 `ingest_token` 返回 `401`）；仅当主库开启 `--enable-ingest` 且请求头 `X-SecondBrain-Ingest-Token` 经 `hmac.compare_digest` 匹配 `ingest_token`（或 loopback `--allow-unauthenticated` 无令牌）时才置 `allow_capture=True`，否则 `sb_capture` 在完成标准 `-32602` 参数校验后返回脱敏 MCP `isError: true`。
      - **HTTP 状态与请求体契约**：`GET` / `DELETE` / `PUT` / `PATCH /mcp`（经 `Origin` 与读鉴权后）返回 `405` + `Allow: POST`；空体/非正 `Content-Length` 返回 `400 {"error": "empty body"}`；超过 `MAX_MCP_BYTES = 256 * 1024` 返回 `413`；UTF-8/JSON 损坏返回 `400` 且响应体为 JSON-RPC `-32700`；非 JSON 对象返回 `400` 且响应体为 JSON-RPC `-32600`；JSON-RPC 通知（如 `notifications/initialized`）返回 `202 Accepted`（`Content-Length: 0`、`Cache-Control: no-store`）；其余请求返回 `200 OK`（`Content-Type: application/json; charset=utf-8`、`Cache-Control: no-store`）；本地 `sb_capture` 返回路径相对化，不泄露主库绝对路径。
      - **可观测性**：每次 `tools/call` 在 `.runtime/logs/recall_audit.jsonl` 仅记 1 条无隐私 `module="mcp_http"` 元数据记录，`stderr` 仅记 `POST /mcp <状态码>` 零正文与零令牌泄露。
  - 参数/校验错误返回脱敏 `400`，未预期异常返回 `500 {"error": "internal_server_error"}`（零堆栈与零凭据泄露）；服务端 `stderr` 访问日志仅记录 HTTP 方法、去参路径与状态码（自动剔除 `?query` 查询字符串、`#fragment`、令牌与 PII，不在本机日志留存检索词）；每次鉴权后的 `/v1/*` 语义调用记录 1 条无隐私 `module="http_api"` 审计记录（`X-SecondBrain-Caller` 经 `[A-Za-z0-9._-]{1,32}` 白名单净化）。
- **只读 `SessionStart` 钩子（`lever_secondbrain.runtime.hook` / `secondbrain hook` / `scripts/hook_session_start.py`）**：
  ```bash
  python3 -m lever_secondbrain.runtime.hook [--root PATH] [--vault PATH] [--require-mount PATH] [--format plain|json|agy]
  python3 scripts/hook_session_start.py [--root PATH] [--vault PATH] [--require-mount PATH] [--format plain|json]
  ```
  - 严格只读（零磁盘写入，`record_audit=False`），仅输出严格 3 项开场白名单（动态能力一行目录 + 活跃偏好 + 置顶简报，受控于开场缓存预算），支持 `plain` 文本、通用 `json`（`{"additionalContext": "..."}`）与原生 AGY `agy`（`{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`）三种格式。
  - 当 `--require-mount`、`--root` 或 `vault/` 缺失、未挂载或发生任何 `OSError`/异常时静默输出空值（`""` 或 `{}`）并返回退出码 `0`，在 `0555` 只读目录下正常通过。
- **零依赖插件、中继与路标规则模板（`templates/plugins/`、`templates/relay/`、`templates/windows/`）**：包含自包含插件包模板 `agy-secondbrain/`（`plugin.json`、`mcp_config.json`、`hooks.json`、`README.md`）、多宿主配置样例 `host-mcp-examples.json`（含 `dsh`、`codex`、`claude_code`、`cursor`、`workbuddy`、`qwen` 及跨机 `mcp_over_ssh` / `mcp_remote_https` / `mcp_streamable_http_readonly` / `mcp_streamable_http_readwrite`）、最小化自建中继模板 `templates/relay/`（`frps.example.toml`、`frpc.example.toml`、`Caddyfile.example`、`nginx-secondbrain.example.conf`）、Windows 无黑框计划任务模板 `templates/windows/`（`register_capture_task.ps1`、`unregister_capture_task.ps1`）与 1 句路标规则模板 `signpost-rule.md` / `signpost-rule.zh-CN.md`（统一使用 `<SECONDBRAIN_REPO>` / `hub.example.invalid` 占位符）。

## 多尺度个人时间轴（`lever_secondbrain.views.cli`）

`lever_secondbrain.views.cli build --date YYYY-MM-DD` 在更新派生视图的同时幂等更新当日事件到 `<state>/时间轴/<YYYY>.md`（英文库 `timeline/<YYYY>.md`）。以下两个子命令纯确定性、零模型调用：

```bash
python3 -m lever_secondbrain.views.cli timeline [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--year YYYY] \
    [--domain TAG ...] [--level major|normal|all] [--with-metrics] [--lang zh|en] [--vault PATH] [--json]
python3 -m lever_secondbrain.views.cli rollup-milestones [--vault PATH] [--lang zh|en] [--dry-run] [--json]
```

- `timeline`：按起止日期、年份、领域标签与重要级别（`major`/`normal`/`all`）切片查询年度时间轴，支持 `--with-metrics` 同轴叠加 `01-记忆层/` `role=record` 客观指标。
- `rollup-milestones`：将全部年度时间轴中的 `[重要]`（`[major]`）事件确定性折叠为 `时间轴/大事记.md`（`timeline/milestones.md`）。

## 外部 AI 生产资产（`lever_secondbrain.assets.cli`）

按机器在 Git 忽略的 `.runtime/assets_mounts.toml` 中配置挂载表（模板见 [`../../templates/runtime/assets_mounts.example.toml`](../../templates/runtime/assets_mounts.example.toml)）；轻量指针台账位于 `vault/02-上层空间/资产与资料/资产总清单.md`（英文库 `assets/asset-registry.md`）。

```bash
python3 -m lever_secondbrain.assets.cli mounts {list,check} [--json]
python3 -m lever_secondbrain.assets.cli register (--file PATH | --uri asset://...) --title T --category C \
    [--mount library] [--status working|evergreen] [--origin O] [--coord C] [--topics TAGS] \
    [--summary S] [--replaces ID] [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli list [--status working|evergreen|superseded|retired] [--category C] [--pinned] [--include-retired] [--json]
python3 -m lever_secondbrain.assets.cli search QUERY [--include-retired] [--limit N] [--json]
python3 -m lever_secondbrain.assets.cli resolve ID_OR_URI [--json]
python3 -m lever_secondbrain.assets.cli promote ID --to evergreen|working [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli retire ID [--reason R] [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli pin ID [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli unpin ID [--dry-run] [--json]
python3 -m lever_secondbrain.assets.cli check [--json]      # 无待处理项返回 0，存在待关注信号返回 3
python3 -m lever_secondbrain.assets.cli gc-plan [--json]    # 严格只读汇总受管挂载 _trash/ 清单
```

- 命中活跃资产时，`lever_secondbrain.state.cli query` 会自动附带伴随 `assets` 字段返回，同时绝不向 FTS5 索引写入外部资产条目。
- 外部资产置顶（`pin`/`unpin`，持久化在 `sb-assets-meta` 并在治理列显示 `pinned=true`）：在 `list` 与 `search` 中同状态内优先排前，禁止对 `retired`/`superseded` 置顶（`retire` 或 `--replaces` 替代时自动清 `pinned=False`），写完自动刷新 `.runtime/state/pinned-brief.md`。

## 个人认知提炼与横向整合契约

### 读时输入投影与代码层归属硬校验

所有面向当代模型窗口的投影适配严格限制在 `lever_secondbrain/knowledge/` 读时层完成，绝不改动 `01-记忆层/` 原文：

<!-- quota-ok: physical per-entry projection window and adjacent context snippet bounds -->
- **双轨输入投影**：`user` 与 `note` 作为主通道完整保留（单条投影窗 `MAX_ENTRY_CHARS = 2000`）；紧邻主通道之前的 `assistant` 回复仅以短上下文挂件形式重标为 `assistant_context`（`MAX_ASSISTANT_CONTEXT_CHARS = 400`）；`import`（外部剪藏/资料）与 `record`（过程/客观日志）默认移出认知提炼。
- **代码层归属硬校验**：`extract` 与 `apply` 在落盘前确定性校验每一条 `formal_add`、`hypothesis_add`、`promote` 与 `revise`，必须附带已验证的 `user` 或 `note` 一手坐标；仅引用 `assistant_context` 的条目会被代码直接拒绝。
<!-- quota-ok: physical LLM prompt window character budget and compact catalog/recall slices -->
- **预算受控的 MAP / REDUCE 扩展（`DEFAULT_MAX_CHUNK_CHARS = 60000`）**：
  - MAP 阶段仅携带排除反馈与精简正式认知目录（`COMPACT_JUDGMENT_CHARS = 180`），确保大库场景下每一块均严守 Prompt 预算；
  - REDUCE 阶段携带全量精简索引 + 预算受控的确定性 Top-K 相关正式页全文召回（单页截片 `RECALLED_PAGE_BODY_CHARS = 4000`）；
  - 当单次模式上下文将被截断时，`prepare` 自动回退到 `map-reduce` 模式，并在 `manifest.json` 暴露 `context_stats`（`truncated`、`feedback_truncated`、`hypotheses_omitted`、`formal_omitted`）与 `reduce_candidate_budget_chars`。
- **`revise` 头尾原子同步**：修订正式认知页时，同步刷新页首核心判断（默认取 `now`）及可选 `premises` / `boundary` 正文，同时在页尾追加带时间戳的演进轨迹，并合并 `sources`、`topics` 与经路径安全校验的跨模块 `related` 指针。

### 双模式提炼（`extract` 与 `prepare`/`apply`）

个人认知提炼支持两种执行模式，共用同一套零丢弃统计（`entries_available`、`entries_used`、`entries_dropped == 0`）、Prompt 构造、归属与坐标核验、隐私脱敏、去重、游标键格式（`<from>..<to>`）与 `jobs_status.json` 记账：

1. **独立 API 模式（`executor = "api"`）**：
   `python3 -m lever_secondbrain.knowledge.cli extract --from <YYYY-MM-DD> --to <YYYY-MM-DD> [--full-backfill]`
   直接调用 `.runtime/models.env` 中的 `quality` 档模型。
2. **宿主订阅模式（`executor = "agent-hosted"`）**：
   - `python3 -m lever_secondbrain.knowledge.cli prepare --from <YYYY-MM-DD> --to <YYYY-MM-DD> --out <external-tmp-dir> [--full-backfill]`
     导出 `manifest.json`（含 `period: {start, end}`、排序后的 `entries_coordinates`、SHA-256 `entries_fingerprint`、`entries_available/used/dropped`、`context_stats`、`reduce_candidate_budget_chars`、`max_assistant_context_chars`）、`context.md`、脱敏分块 `chunks/chunk-*.txt` 与官方 `prompts/{map,reduce,single}-*.txt`（要求目标为空目录或尚未创建，且禁止写入仓库受控目录与 `vault/`）。
   - 由宿主环境按 `manifest.prompts.map_users` 执行轻模型并行 MAP + 强模型单次 REDUCE（`manifest.mode == "single"` 时可单次直跑），流程见 [`../../skills/cognition-extract/SKILL.md`](../../skills/cognition-extract/SKILL.md)。
   - `python3 -m lever_secondbrain.knowledge.cli apply --from <YYYY-MM-DD> --to <YYYY-MM-DD> --input <external-tmp-dir>/result.json [--manifest <path>] [--executor agent-hosted]`
     强校验 `manifest.json` 快照（默认取 `--input` 同目录）及主来源归属，若 `prepare` 后有新增主通道条目则记为 `partial`（仅 `entries_unprocessed == 0` 记为 `done`），更新 `cognition_extract_cursor.json`，并在 `jobs_status.json` 写入 `details.executor`、`details.entries_unprocessed` 与 `details.entries_dropped`。

### 低频横向整合（`consolidate`）与相对权威治理（`lever_secondbrain/knowledge/governance.py`）

```bash
python3 -m lever_secondbrain.knowledge.cli consolidate [--write-moc] [--dry-run] [--json]
python3 -m lever_secondbrain.knowledge.cli confirm PAGE [--coord COORD] [--date YYYY-MM-DD] [--note TEXT] [--pin]
python3 -m lever_secondbrain.knowledge.cli supersede PAGE --by TARGET_PAGE --reason TEXT [--date YYYY-MM-DD]
python3 -m lever_secondbrain.knowledge.cli feedback TARGET --kind helpful|reject_noise|defer --reason TEXT [--coord COORD] [--date YYYY-MM-DD] [--pin]
python3 -m lever_secondbrain.knowledge.cli unexclude EXCL_ID [--reason TEXT]
python3 -m lever_secondbrain.knowledge.cli pin PAGE
python3 -m lever_secondbrain.knowledge.cli unpin PAGE
python3 -m lever_secondbrain.knowledge.cli list [--authority auto|confirmed|verified|needs_review|superseded] [--pinned] [--include-superseded]
python3 -m lever_secondbrain.knowledge.cli brief [--out PATH] [--dry-run]
```

- **只读权威分栏主题索引（`consolidate --write-moc`）**：生成或刷新 `主题索引.md`（英文库 `topic-index.md`），严格分为四区（置顶常用、已确认与复验、自动沉淀、底部折叠退役区）并附显式状态标牌（`[pin]`/`[verified]`/`[confirmed]`/`[needs_review]`/`[auto]`/`[superseded]`）；绝不修改任何正式认知页正文，`detect_candidates()` 默认跳过 `superseded` 页。
- **原地相对态与代码层 AI 写权硬锁**：正式页在原路径内经 `auto`/`confirmed`/`verified`/`needs_review`/`superseded` 演进（历史无字段页零迁移归一化为 `auto`）。AI 的 `formal_add`/`promote` 强制写入 `authority="auto"`；AI `revise` 命中 `confirmed`/`verified` 页时硬拦截不改原页，脱敏并幂等去重追加至 `待复核建议.md`（`review-queue.md`），返回 `deferred_review` 与 `skipped`（`protected_confirmed_page_queued`）；命中 `superseded` 页跳过（`superseded_page`）。
- **结构化反馈与防误杀排除**：`confirm` 对 `(date, coord)` 幂等去重并在跨日/跨坐标独立证据达标后自动升 `verified`；`helpful` 对 `auto` 页绝不越级（仅标记 `suggest_confirm: true`）；`reject_noise` 拒绝删 `confirmed`/`verified` 页，写入结构化 `<!-- sb-c exclusion: {...} -->` 块，仅拦旧证炒冷饭（`excluded_old_evidence`），新日期新证放行复活（`revived_from_exclusion`）；`defer` 将正式页原地标为 `needs_review` 而不删文件；`unexclude` 可逆撤回并保留审计历史。
- **置顶只读投影（`brief`）**：编译 `.runtime/state/pinned-brief.md` 聚合置顶认知页、置顶外部资产、`needs_review` 与 `review-queue` 待审计数，零改写 `vault/`；所有治理写操作统一经跨平台文件锁（`lever_secondbrain/runtime/filelock.py`）与 `mkstemp`/`fsync`/`os.replace` 原子落盘。

## 共享隐私脱敏、受保护区与 FTS5 并发契约

- **统一 PII 脱敏与结构化停读/受保护区护栏（`lever_secondbrain/runtime/privacy.py`）**：
  - 统一承载通用正则 PII 脱敏、可选用户自定义 `.runtime/privacy_patterns.local.toml` 行业脱敏规则（`load_custom_pii_rules`、`all_pii_patterns`，畸形 TOML/正则 fail-closed 报错；模板见 `templates/runtime/privacy_patterns.example.toml`）与本地 `.runtime/personal-markers.txt` 清洗（`redact`、`sensitive_kinds`、`personal_markers`），由 `lever_secondbrain/views/builder.py`、`lever_secondbrain/knowledge/store.py`、`lever_secondbrain/safeguards/audit.py`、`lever_secondbrain/assets/registry.py` 与 `lever_secondbrain/capture/adapters/platforms/markdown_archive.py` 共享唯一真源。`views/builder.py` 对全部外发字段（当日条目、事实文件、既有视图）先脱敏后截断，同时完整保留精确坐标锚点。
  - 结构化 `has_stop_marker()` 仅匹配显式 YAML/frontmatter 布尔键（如 `ai-stop: true`）、标签列表项与独立停读标记行（`ai-stop` / `禁止读取`），绝不对普通讨论正文、行内代码或子串误报。
  - 防符号链接与防穿越 `is_protected_path(path, base=None)` 同时校验未展开词法段与符号链接解析后的目标路径（排除 `base` 之上的祖先目录，且避免对已以相对 `base` 开头的相对路径二次拼接），与 `lever_secondbrain/query/reader.py` 的 `Path.relative_to()` 边界检查共同覆盖 `iter_memory_files`、`get_by_coordinate`、`fts.py`、`views/builder.py`、`knowledge/extract.py` 与 `safeguards/audit.py` 全读链。
- **FTS5 写互斥锁、原子 `reset` 重建与 `filter_version`（`lever_secondbrain/state/fts.py`）**：
  - 所有写索引操作通过 `.runtime/state/.fts5.lock` 上的跨平台独占文件锁（`lever_secondbrain/runtime/filelock.py`）互斥串行化（`--dry-run` 不创建锁文件）。
  - `reset=True` 先在同目录临时库完成重建，再经 `os.replace()` 原子替换并清理临时文件及旧 WAL/SHM 旁文件；中途异常绝不破坏或清空现有线上索引。
  - 在 `meta` 表同步维护 `filter_version` 与 `schema_version`，当隐私或噪音过滤规则升级时自动触发重建。

## 活动备忘录原地镜像区（`lever_secondbrain.state.cli live-notes`）

经 `sink="live_notes"` 镜像的可编辑备忘录落盘于 `vault/02-上层空间/事实与状态/活备忘录/`（英文库 `live-notes/`，支持 `text.live_notes` 覆盖），在 `.runtime/locks/live_notes.lock` 下按 `<source>__<id_hash>.md`（`schema: sb-live-note-v1`）原子维护：

```bash
python3 -m lever_secondbrain.state.cli live-notes list [--all] [--folder PREFIX] [--source SRC] [--vault PATH] [--json]
python3 -m lever_secondbrain.state.cli live-notes status [--vault PATH] [--json]
python3 -m lever_secondbrain.state.cli live-notes freeze NOTE_REF [--stream writing|note] [--dry-run] [--vault PATH] [--json]
```

- 干净全量同步中上游消失的备忘录绝不物理删除，而是原子软归档至 `_archived/`（标 `status: archived`，上游重现时自动恢复）。
- 单向封存（同步命中 `freeze_folders` 或显式 `live-notes freeze`）经 `writer.append_entry()` + `validator.validate_file()` 确定性写入 `01-记忆层/`（`entry_id = frozen-<source>-<id_hash>-<content_sha256[:12]>`）并在 frontmatter 记下 `frozen_coord`，重跑绝对幂等。活跃区自动纳入 `upper_fts.sqlite` 的 `live_notes` 层并在 `lever_secondbrain.recall.cli manifest` 中统计展示。

## 01-记忆层纯文本防篡改指纹链（`lever_secondbrain.safeguards.cli integrity`）

纯标准库只追加前缀 SHA-256 防篡改校验链（`lever_secondbrain/safeguards/integrity.py`），严格仅覆盖 `vault/01-记忆层/` 纯文本 `.md`（跳过受保护路径与逃逸 `memory_dir` 的符号链接；绝不改写 `01-记忆层/`；绝不对 `02-上层空间/`、`活备忘录/` 或外置 `media://` 二进制算指纹）：

```bash
python3 -m lever_secondbrain.safeguards.cli integrity init [--force] [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity verify [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity checkpoint [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity reseal --path REL_MD [--path REL_MD ...] --reason TEXT [--vault PATH] [--json]
python3 -m lever_secondbrain.safeguards.cli integrity status [--json]
```

- **外置 `0o600` 双态文件**（仅写命令持有 `.runtime/locks/integrity.lock`）：`.runtime/state/memory_integrity.json`（`schema_version=1`、`chain_seq`、`chain_hash`、`snapshot_root` 及每文件 `checked_bytes` / `prefix_sha256` / `full_sha256` / `sealed_at`）与只追加 `.runtime/state/integrity_chain.jsonl`（`INIT` / `CHECKPOINT` / `RESEAL` 事件）。
- **退出码与不变量**：干净返回 `0`；`verify` / `checkpoint` 检出任意 `tampered_prefix`、`truncated`、`deleted` 或断链返回 `3`；错误或未初始化返回 `1`。`verify` 与 `lever_secondbrain.runtime.health` 严格只读（零写盘、安全运行于 `0555` 挂载）。`checkpoint` 严格 fail-closed（存在异常绝不推进），仅在 100% 干净时封存合法纯追加（`appended_ok`）与历史回灌新文件（`new_files`）。`reseal` 强制要求非空 `--reason`，校验所有未点名文件完整后才更新目标并追加 `RESEAL` 审计记录。
- **备份与体检集成**：基线已初始化时，`lever_secondbrain.backup.core.create_snapshot()` 自动在快照 `manifest.json` / `latest.json` 中锚定 `integrity`（`chain_seq`、`chain_hash`、`snapshot_root`、`files_tracked`）；`scripts/jobs/nightly.sh` 在 `backup` 之前执行 `integrity-check`；`lever_secondbrain.runtime.health` 展示 `integrity : ...` 并在出现篡改、截断、删除或断链时升格为 `degraded`。

## 确定性自举安装、无损 MCP 合并与发版校验（`lever_secondbrain.runtime.init`、`scripts/`）

```bash
# 幂等骨架建库与环境诊断（零 API Key 即可 core_mode_ready=true）
python3 -m lever_secondbrain.runtime.init [--lang auto|en|zh-CN] [--json]

# 只读真实日志探测汇总（返回 real_log_first_hydrate + 可选 --since-days 建议，或 empty_local_history）
python3 -m lever_secondbrain.runtime.init --discover-summary [--scan-root PATH] [--json]

# 严格隔离沙盒体验（仅写 .runtime/demo-vault/，绝不碰真实 vault/）与一键清理
python3 -m lever_secondbrain.runtime.init --demo [--demo-dir PATH] [--json]
python3 -m lever_secondbrain.runtime.init --clean-demo [--demo-dir PATH] [--json]

# 无损合并宿主 MCP 配置（默认 --dry-run；--apply 先落 .bak 备份再原子替换）
python3 -m lever_secondbrain.runtime.init --install-mcp <claude_code|codex|agy|dsh|workbuddy|qwen|cursor> [--config-path PATH] [--dry-run|--apply] [--json]
python3 -m lever_secondbrain.runtime.init --print-mcp <host> [--python PATH]

# 跨平台后台自动增量采集调度器管理（macOS launchd / Linux 标记 crontab 区块 / Windows 无黑框计划任务；默认 2 分钟且 --dry-run）
python3 -m lever_secondbrain.runtime.init --install-scheduler [--interval-minutes 2] [--python PATH] [--dry-run|--apply] [--json]
python3 -m lever_secondbrain.runtime.init --uninstall-scheduler [--dry-run|--apply] [--json]

# 零模型工程压测、洁净室 E2E 矩阵与动态发版前审计门禁
python3 scripts/bench.py --entries 10000 [--json|--markdown]
python3 scripts/cleanroom_e2e.py [--json]
python3 scripts/release_audit.py [--with-tests] [--json]
```

- **跨平台终端安全与通用模型头**：核心 CLI 统一调用 `lever_secondbrain.runtime.stdio.ensure_utf8_stdio()` 防止 Windows GBK 控制台编码异常；外置模型自定义请求头统一收口为 `SB_MODEL_DEFAULT_HEADERS` / `SB_MODEL_QUALITY_HEADERS` JSON 字典（支持 `{uuid}` 占位替换），彻底清除个人服务商特判；`lever_secondbrain.query.server` 在启用 `--allow-unauthenticated` 或非 loopback `--host` 时向 `stderr` 打印显式 `WARNING:` 安全告警。
- **MCP 协议双版本协商与 CLI 体验护栏**：`lever_secondbrain.mcp.server`（含 `stdio` 与 Streamable HTTP `POST /mcp`）在 `initialize` 握手阶段支持 `("2025-03-26", "2024-11-05")` 双版本协商（默认 `"2025-03-26"`）；无 `crontab` 的最小化 Linux 下 `--install-scheduler --dry-run` 正常输出完整预览与安装提示（仅 `--apply` 阻断报错）；`init` / `--install-mcp` 通过 `os.path.abspath()` 规范化 `sys.executable` 去除 `..` 而不解引用虚拟环境软链接；`tick` 在 `config_missing` 时输出友好引导 `hint`。
- **PyPI 分发、统一 `secondbrain` 总控入口与工作区根路径解析（`pyproject.toml`、`lever_secondbrain/cli.py`、`lever_secondbrain/runtime/paths.py`）**：
  - **控制台入口（`dependencies = []`）**：统一总控 **`secondbrain`**（`lever_secondbrain.cli:main` 及 `python3 -m lever_secondbrain ...`），支持全部 26 个子命令（`init`、`health`、`capture`、`recall`、`mcp`、`query`、`query-server` [别名 `server`、`http`]、`state`、`views`、`knowledge`、`safeguards`、`integrity`、`backup`、`assets`、`media`、`models`、`jobs`、`sync`、`note`、`dialogue`、`migrate-v1`、`watch-once`、`hook`、`planes`、`seal`、`gc`），并保留 5 个直接快捷命令：`secondbrain-init`、`secondbrain-mcp`、`secondbrain-health`、`secondbrain-capture`、`secondbrain-recall`。
  - **根目录解析优先级（`repo_root_of`）**：显式 `--root PATH` > `SECONDBRAIN_ROOT` > `SB_REPO_ROOT` > wheel/pipx/uv 安装态下的当前工作目录（`CWD`；含可编辑安装下经 `secondbrain*` 控制台入口在空外部 CWD 调用）> 源码检出根目录。
  - **`--root` 前后置一致与 UTF-8 控制台**：全部 CLI 均支持在子命令**前或后**传 `--root`（及顶层通用参数，含 `state pref`、`state live-notes`、`safeguards integrity`、`assets mounts` 等中间子解析器，以及 `jobs run TASK --root ... -- cmd`），且所有 CLI 入口统一调用 `ensure_utf8_stdio()`。

## 三平面策略、OS 封存、跨平面流转与生命周期 GC（`HARDENING.md`）

完整规范见 [`HARDENING.md`](HARDENING.md)。

```bash
# 三平面归属检查与双向门逻辑撤回 / 恢复
python3 -m lever_secondbrain.runtime.planes status|classify|suppress|unsuppress ...

# 渐进式 OS 封存与特权手术（默认 --dry-run；未配置 hardening.toml 时必须显式指定 --mode）
python3 -m lever_secondbrain.runtime.seal status
python3 -m lever_secondbrain.runtime.seal seal --mode off|soft|hard [--grace-days N] [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal unseal --path PATH --reason TEXT [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal extract-out --coordinate COORD [--to-dir DIR] --reason TEXT [--dry-run|--apply]
python3 -m lever_secondbrain.runtime.seal redact --coordinate COORD --reason TEXT [--dry-run|--apply]

# 策展面晋升至不可变记忆层 & 可选 1.5 层策展 Git 初始化
python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep|link|archive] [--reason TEXT] [--dry-run] [--json]
python3 -m lever_secondbrain.views.cli init-curated-git [--dry-run] [--json]

# 安全默认全局生命周期 GC、日志轮转与只读瘦身待办单
python3 -m lever_secondbrain.runtime.gc status|run|checklist|rotate-logs [--dry-run|--apply] [--json]
```

- `lever_secondbrain.runtime.health` 以严格只读方式输出 `planes`、`seal` 与 `gc` 摘要（仅当 `.runtime/hardening.toml` 启用 `mode != "off"` 时才发封存告警，保持空白未配置新库 `status == "ok"`）。`scripts/capture_tick.sh` 支持设置 `SB_CAPTURE_QUIET=1` 在静默调度时省略标准输出回显，同时完整保留日志与 `written > 0` 时的增量 FTS5 刷新。
