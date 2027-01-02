[English](../CAPTURE_DESIGN.md) | 简体中文

# 记忆层（01-记忆层）采集与存储设计说明

> 本文档属于可开源框架核心，不包含任何个人数据。后续新增输入来源、导入方案或格式扩展，直接在文末「演进与扩展记录」按时间追加即可。

## 1. 设计目标与第一性原理

记忆层只回答一个问题：**“什么时候、在什么来源下、发生了什么原始记录？”**

所有设计必须同时满足三个工程目标：
- **稳定性（Stability）**：只追加、不覆盖；幂等去重；并发写入加文件锁；单次失败不破坏已有记忆原档。
- **可维护性（Maintainability）**：纯文本 Markdown（人机双可读）；零第三方依赖（仅用 Python 标准库）；路径全部从 `lever_secondbrain/paths.toml` 读取；运行态游标严格隔离在 `.runtime/`。
- **扩展性（Extensibility）**：全系统只有一个统一写入入口 `append_entry()`；任何新来源（聊天工具、个人日志、历史旧笔记、读书摘录）只需写极薄的适配器，将数据标准化为 `CaptureEntry` 后灌入同一接口。

## 2. 目录与格式规范（`sb-mem-v2`）

`lever_secondbrain/paths.toml` 通过单一 `[streams]` 声明 **4 个内置核心文字与索引仓**（合并废除旧版重叠的 `[substores]`）以及 `attachments/`（中文库 `附件/`）：

```text
vault/01-记忆层/
├── 对话/          # 自动采集的各平台 AI 对话：YYYY-MM-DD__<source>.md（user / assistant / record）
├── 随手记/        # 闪念、轻量备忘与即时想法：YYYY-MM-DD.md（default_role=note）
├── 文章与日记/    # 带结构的原创长文与长日记（default_role=note）
├── 资料与索引/    # 主动精选的他人剪藏、书摘、media:// 与账本文字锚点（default_role=import）
├── 附件/          # YYYY/MM/YYYYMMDD-HHMMSS_<短哈希>.<扩展名>
└── streams.toml   # 可选本地文件，按需声明健康/设备/日程/财务快照等 DIY 客观流
```

每份文件均为纯 Markdown：

```markdown
---
schema: sb-mem-v2
date: 2026-12-25
source: example-agent
---

## [15:45] user · id:20261225-154500-001
<!-- ts: 2026-12-25T15:45:12+08:00 | session: s-01 -->
原话内容，一字不改……
```

- `id` 的唯一职责：① 幂等去重（重跑不重复写入）；② 为上层 `02-上层空间/` 各模块提供精确一手回溯坐标。
- `role` 约定：`user`（本人发言）、`assistant`（助手回复）、`note`（本人原创随手记/文章与日记）、`import`（他人剪藏或外部摘录）、`record`（过程日志或按天聚合的 DIY 客观记录）。

## 3. 方案优缺点与取舍（透明记录）

### 优点
1. **记录零摩擦**：底层按“写入方式（对话 vs 随手记）”分流，不要求录入当下做主题分类。
2. **人机双可读、永不锁死**：无专有数据库，任何编辑器都能直接打开阅读，长期可迁移。
3. **单一写入插座，高度解耦**：并发锁、去重、路径解析、游标更新全部收口在 `writer.py` 一处；接入新平台不影响核心稳定性。
4. **开源即用**：不绑定任何特定平台或个人目录名，他人克隆即可初始化自己的库。

### 缺点与已知局限
1. **跨午夜连续对话会被按天切分**：例如 23:55～00:15 的讨论会落在相邻两天的文件里。
   - *应对*：底层忠实按物理时间落盘，跨天串联由一等字段 `session`（`lever_secondbrain.query.cli session` / `range`）与上层 `02-上层空间/事实与状态/事件总检索表.md` 承接，避免底层为了拼会话引入高耦合复杂逻辑。
2. **只追加不覆盖，同一话题的新旧观点并存**：改口或修正不会抹掉旧记录。
   - *应对*：保留思维演变证据本身是记忆层的价值；“当前最新结论”由上层视图呈现。
3. **不适合毫秒级高频流式日志或大体积二进制文件**：Markdown 追加面向人类可读文本。
   - *应对*：图片、PDF、传感流等未来如需纳入，采用“二进制外置 + 文本层只记摘要与链接”或新增平级 `附件/` 目录。

## 4. 扩展指南：如何接入个人日志、旧笔记与新平台

新增任何输入源时，**禁止直接往 `vault/01-记忆层/` 拼字符串写文件**，必须遵守以下两步契约：

1. **编写薄适配器（Adapter / Importer）**：放在 `lever_secondbrain/capture/adapters/`（按需创建），把外部数据解析成标准 `CaptureEntry`：
   - `timestamp`：记录发生的真实时间（导入旧日志/旧笔记时，保留原创作日期，而不是导入当天时间）；
   - `source`：来源标识（如 `journal`、`legacy-notes`、`web-clip` 或具体对话工具名）；
   - `kind`：对话填 `dialogue`，日志/闪念/旧笔记导入填 `note`；
   - `role`：日志填 `note`，历史导入填 `import`；
   - `entry_id`：使用稳定可复现的 ID（例如 `origin_file + content_hash`），确保重复运行导入脚本绝对幂等；
   - `content`：保持原文完整，不静默改写或截断。
2. **调用 `append_entry()` 并运行校验**：写入完成后运行 `lever_secondbrain/capture/validator.py` 校验格式与去重完整性。

## 5. 演进与扩展记录（追加区）

- **2026-12-25 · v2.0 初版**：确立 `对话/` + `随手记/` 双目录、`sb-mem-v2` 极简格式、单一写入入口 `writer.py`（文件锁 + 幂等去重 + `.runtime/cursors/` 游标）与 `validator.py` 格式校验器。
- **2026-12-25 · v2.0.1 锁定记忆层核心口径**：
  - 统一目录命名为 `01-记忆层/`（与 `00-原则层/` 权责平行、机制相反）。
  - 遵循极简与最大保真原则：写入层不加复杂内容过滤或拦截，凡进入对话的均忠实留存；密钥与高度敏感数据在源头物理隔离。
  - 老库切流采用一次性无损转存为 `sb-mem-v2`，不做新旧格式双兼容。
  - 记忆层读取与 Agent 调用方式（直接文件读取 vs 独立 MCP 协议层）留待下一轮专门设计。
- **2026-12-25 · v2.1 补齐个人 DIY 数据流扩展框架 + 只读查询核心与技能包**：
  - `writer.py` 支持通过本地 `vault/01-记忆层/streams.toml` 或自定义 `kind`/`stream_dir` 零改核心代码接入个人 DIY 数据流（如健康指标、设备日报、读书摘录等），角色新增 `record`。
  - 新增 `lever_secondbrain/capture/adapters/`（`base.py` 适配器协议 + `example_diy.py` 通用示例），所有 DIY 来源统一走 `append_entry()` 插座。
  - 新增 `lever_secondbrain/query/` 只读查询核心与 CLI（自动通查内置目录与全部 DIY 目录），以及可开源技能包 `skills/secondbrain/` 与 `skills/secondbrain-memory/`。
- **2026-12-26 · 新增 AGY 采集适配器**：新增 `agy` 对话适配器（`lever_secondbrain/capture/adapters/platforms/agy.py`），目录扫描仅读取未截断的 `transcript_full.jsonl`，解包 `<USER_REQUEST>` 外壳，将带 `tool_calls` 的过程播报记为 `record`，折重同轮连续重复 `USER_INPUT`，并跳过无 `USER_INPUT` 的子代理会话（同时推进游标）。
- **2026-12-26 · 工程加固批次**：新增逐字节保真黄金测试、统一查询入口 `lever_secondbrain.state.cli query`、下游作业可续跑检查点、滚动 7 天显式窗口闸门与 `--full-backfill`（结束于昨天的窗口放行），以及 Hindsight 逐块 sha256 游标、尾部删除与持久化 `chunk_chars`；采集仍只追加，不改写任何已存条目。
- **单一目录真源与统一 4 类源形态插件**：将 `lever_secondbrain/paths.toml` 收口为 4 个内置核心仓（`dialogue`、`note`→`notes/`、`writing`→`writings/`、`reference`→`references/`），废除冗余 `[substores]`；扩展本地 `streams.toml` 支持 `[streams.<name>]` 表格式及 `default_role`；在 `lever_secondbrain/capture/adapters/base.py` 与 `registry.py` 正式声明 4 类源形态插件（`stream`、`snapshot_diff`、`batch_import`、`summary_pointer`）；在 `.runtime/capture_sources.toml` 与 `lever_secondbrain.capture.cli tick|run` 新增按源 `interval_seconds`、`stream` 与 `default_role` 控制。
- **苹果备忘录只读 `snapshot_diff` 适配器**：新增 `apple_notes`（`lever_secondbrain/capture/adapters/platforms/apple_notes.py`），支持 macOS 实时只读 `apple-notes://local`（通过只读 JXA `osascript -l JavaScript`，绝不改写备忘录且不直读 `NoteStore.sqlite`）与确定性离线 JSON 样例；默认全量采集 + `exclude_folders` 黑名单 + 可选 `include_folders` 白名单，不可关闭的加锁/受保护目录/最近删除/`ai-stop` 硬拦截，JXA `since_days` 下推与 `osascript_timeout` 控制，以及按源命名空间隔离的快照差分游标。
- **多框架采集降噪与重复源探针键消歧**：新增共享确定性系统注入噪音分类器（`lever_secondbrain/capture/noise.py`）、DSH 协议级 `data.source.kind` 过滤、Codex/AGY/统一流管道过滤（记录 `filtered_noise` 避免纯噪音轮询触发静默断流误报），以及 `lever_secondbrain/capture/cli.py` 重复 `(adapter, source)` 探针键消歧。
- **跨平台纯标准库文件锁与 WorkBuddy 实盘适配升级**：新增 `lever_secondbrain/runtime/filelock.py`（POSIX `fcntl.flock` + Windows `ctypes` `LockFileEx`/`UnlockFileEx`），全引擎统一跨平台文件锁并修复 `writer.py` 锁文件打开模式为 `"a+"`；基于 Windows 11 WorkBuddy 5.13.2 实盘日志升级 `workbuddy` 适配器与 `discover.py`（默认优先扫描 `~/.workbuddy/projects/`，剥离 `<system-reminder>` 并解包 `<user_query>`，按 `providerData.conversationRequestId` 成对剔除 `<cb_summary>` 上下文压缩与 `schedule`/`agent` 定时触发轮次）。
- **通用历史 Markdown 归档批量导入适配器（`markdown_archive`，`batch_import`）**：新增 `lever_secondbrain/capture/adapters/platforms/markdown_archive.py`（纯 Python 3.9+ 标准库）；支持普通 Markdown 目录或含 `notes/` + `.secondbrainignore` + `metadata/sensitive-skip-manifest.json` + `audio/` 的导出包，提供不可关闭的多层敏感/受保护区/符号链接逃逸/PII 硬拦截（`.secondbrainignore` 与敏感清单路径命中绝不打开、报告零敏感值泄露）、真实创作日期回正（标题/文件名早于迁移 `created_at` 时自动覆盖，无日期默认跳过绝不造假日期）、本地 TOML 路由规则（`templates/runtime/markdown_archive_rules.example.toml`）、确定性正文去重与伴随音频 `media://` 逻辑指针；`capture run` 新增 `--rules`、`--media-mount`、`--report-json`（`0o600` 原子写入），`batch_import` 仅靠 `entry_id` 幂等且绝不写 `capture_cursor.json`，`capture tick` 明确拒绝调度 `batch_import`。
- **活动备忘录原地镜像（`sink="live_notes"`）与 `01-记忆层/` 防篡改指纹链**：新增 `lever_secondbrain/state/live_notes.py` 与 `apple_notes.fetch_live_notes()`，在 `capture.cli` 中支持 `sink="live_notes"`（及可选 `freeze_folders` / `freeze_stream`），将可编辑备忘录 1 对 1 原地镜像至 `02-上层空间/事实与状态/活备忘录/`（英文库 `live-notes/`），上游删除仅软归档至 `_archived/` 绝不物理删，定稿经 `freeze_folders` 或 `state.cli live-notes freeze` 单向幂等封存入 `01-记忆层/`，活跃区自动纳入 `upper_fts.sqlite`（`live_notes` 层）；同步落地 `lever_secondbrain/safeguards/integrity.py` 纯文本前缀 SHA-256 防篡改指纹链，严格仅覆盖 `01-记忆层/` 纯文本 `.md`（不碰 `02-上层空间/`、`活备忘录/` 与外置 `media://`）。

## 6. 4 核心记忆仓、按需 DIY 流与统一 4 类采集插件

### 6.1 4 个内置核心仓 + 按需 DIY（`streams.toml`）

| 分类 | 流键 | 默认目录（中 / 英） | 典型来源 | 默认 `role` |
| --- | --- | --- | --- | --- |
| **核心 1** | `dialogue` | `对话/`（`dialogue/`） | 各平台 AI 对话与命令行会话 | `user` / `assistant`（过程日志 `record`） |
| **核心 2** | `note` | `随手记/`（`notes/`） | 闪念、轻量备忘、可编辑笔记变更快照 | `note` |
| **核心 3** | `writing` | `文章与日记/`（`writings/`） | 带完整结构的原创长文、长日记 | `note` |
| **核心 4** | `reference` | `资料与索引/`（`references/`） | 主动精选的他人剪藏、书摘、`media://` 与结构化账本文字锚点 | `import` |
| **按需 DIY** | `streams.toml` 声明 | 如 `健康/`、`设备/`、`日程/`、`财务快照/` | 睡眠/体征日汇总、设备重大事件、日程骨架、脱敏财务快照 | `record`（通过 `default_role` 指定） |

按需客观流不再硬编码在 `lever_secondbrain/paths.toml`，而是在本地 `vault/01-记忆层/streams.toml` 声明，同时支持简写（`health = "健康"`）与带 `default_role` 的表写法：

```toml
[streams.health]
dir = "健康"
default_role = "record"

[streams.device]
dir = "设备"
default_role = "record"
```

**零改核心代码新增 DIY 原始资产 3 步标准路**：① 在 `streams.toml` 声明流名、目录与可选 `default_role`；② 复用通用 CLI 或编写极薄 `CaptureAdapter` 产出 `CaptureEntry`；③ 如需自动采集，则登记到 `.runtime/capture_sources.toml` 并设置独立的 `interval_seconds`。

### 6.2 1 套底座管道 + 4 类源形态插件

全系统共用唯一底座管道（`CaptureEntry` → `writer.py` 锁/幂等去重/校验 → 增量 FTS5 → `.runtime/capture_sources.toml` 调度与健康探针 → 可选 `outbox`/HTTPS `ingest`），适配器按采集形态声明 4 类 `source_kind`（定义于 `lever_secondbrain/capture/adapters/base.py`，由 `lever_secondbrain.capture.registry.list_adapters()` 统一暴露）：

| `source_kind` | 适用形态 | 增量与写入语义 |
| --- | --- | --- |
| `stream` | 追加日志型（各平台 AI 对话，所有对话适配器默认归属此类） | 文件签名 + 安全 JSONL 字节偏移游标增量追尾 |
| `snapshot_diff` | 可编辑文档快照型（如本地笔记软件） | 对源库严格单向只读，仅在 `doc_id + mtime + content_hash` 正文实质变化时追加快照 |
| `batch_import` | 历史批量回灌型 | 强制 `--dry-run`、保留真实创作时间 `timestamp`、强制拆分原创（`note`）与他人剪藏（`import`） |
| `summary_pointer` | 聚合 / 指针型 | 采集端聚合为按天/按周期客观摘要（`record`），或生成 `media://` / 结构化账本文字锚点 |

### 6.3 多媒体与附件规范（「附件外置、路径指针、文字锚点」）

- **物理分桶**：图片、PDF、音频、短视频统一存放在 `vault/01-记忆层/附件/YYYY/MM/`，文件命名采用 `YYYYMMDD-HHMMSS_<短哈希>.<扩展名>`（防重名、内容去重）。
- **超大媒体不重复存储**：长视频与海量相册原片留在独立媒体库，记忆层仅保存外部链接或关键帧缩略图（逻辑指针契约见 [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md)）。
- **文本锚点**：记忆原档内用标准 Markdown 相对链接引用附件，并在下方附带简短 `[文字索引]`（人工备注、OCR 或语音转写），确保纯文本检索能直接命中多媒体内容。

### 6.4 开源优先原则（不重复造轮子）

核心仓库只维护最薄的**格式契约与胶水插座**，所有重型能力优先直接调用或兼容成熟开源项目（可插拔，不强绑定）：
- **阅读、编辑与双链**：直接兼容 Obsidian、Logseq、Foam 等标准 Markdown 工具，不自造编辑器。
- **文档与多媒体转文字**：PDF/Office/网页解析优先调用 `MarkItDown` / `Docling`；语音转写优先调用 `Whisper` / `faster-whisper`；图片 OCR 优先调用 `PaddleOCR` / `Tesseract`。
- **屏幕与设备活动统计**：优先复用开源 `ActivityWatch` 等采集器，只写薄适配器汇总进 `设备/`。
- **全文检索与同步备份**：检索优先复用 `ripgrep` / `sqlite-fts5`；大媒体管理复用 `Immich` / `Jellyfin`；同步与加密备份复用 `rsync` + `age` / `Restic` / `Syncthing`。

## 7. 通用采集入口、旧库转换与内置通用流（v2.3）

所有入口都只通过 `writer.append_entry()` 写入，不直接拼写 `01-记忆层/` 文件。

### 7.1 随手记入口 `lever_secondbrain/capture/adapters/note.py`

```bash
python3 -m lever_secondbrain.capture.adapters.note "一条闪念" --tags idea,reading --source journal
echo "来自标准输入的多行笔记" | python3 -m lever_secondbrain.capture.adapters.note --time 2026-12-25T08:30:00
```

- 写入 `01-记忆层/随手记/YYYY-MM-DD.md`，`role=note`。
- 正文取位置参数，未给参数时读 stdin；`--time` 支持 `HH:MM`、`YYYY-MM-DD`、ISO 日期时间（默认当前时间）。
- `--tags` 以 `tags: ...` 写入条目的 `origin` 注释；`--id` 可给稳定 ID 以便幂等。

### 7.2 通用对话归档 `lever_secondbrain/capture/adapters/dialogue.py`

```bash
python3 -m lever_secondbrain.capture.adapters.dialogue export.jsonl
cat export.json | python3 -m lever_secondbrain.capture.adapters.dialogue --source my-agent
```

- 输入为 JSONL 或 JSON 数组。字段：`timestamp`（必填，ISO 或 epoch 秒/毫秒）、`content`（必填）、`source`、`role`、`id`、`session_id`、`metadata`；`time`/`at`、`text`/`message` 为别名。
- 写入 `01-记忆层/对话/YYYY-MM-DD__<source>.md`（沿用 writer 既有的按来源分文件规则）。带 `id` 的记录重跑自动去重；`session_id`/`metadata` 写入 `origin` 注释。
- 常见角色别名（`human`、`ai`、`bot` 等）映射到 `user`/`assistant`；无法识别的角色逐条报错，其余记录照常写入，退出码 1。

### 7.3 旧库一次性转换 `lever_secondbrain/capture/migrate_v1.py`

```bash
python3 -m lever_secondbrain.capture.migrate_v1 --src <legacy_dir_or_file> --dry-run --report-json /tmp/migrate-report.json
python3 -m lever_secondbrain.capture.migrate_v1 --src <legacy_dir_or_file>
```

- 只读扫描含 `<!-- sb-day-1 ... -->` 头的旧版记忆原档，按 `sb-row` 的 `bytes` 字节数截取围栏内正文，因此正文里的代码围栏、`##` 标题或 `sb-row` 字样都原样保留；并用 `sha256` 核对正文未被改动。
- 保留时间（`at` 毫秒按 UTC+8 还原，缺失时退回标题时间或归档日）、来源、角色（`user`/`assistant`；`confirmation`/`progress` 记为 `record`）、原始 `kind`、会话 `thread` 前缀；条目 ID 为 `v1-` + `rev` 前 16 位，重跑幂等。
- `same_body_as` 别名行引用同文件原文还原正文。
- 写入后对每个生成的 v2 记忆原档运行 `validator.py`，输出扫描文件数、解析行数、写入数、重复跳过数、校验通过/失败数与错误清单；`--dry-run` 只报告不写入。旧库文件永不修改。
- 已知边界：writer 会去掉正文首尾空行；正文内撞车 `## [HH:MM] <role> · id:<id>` 的行已由 `writer.py`/`reader.py` 的无状态双射转义彻底免疫，往返逐字节保真。

### 7.4 校验器调整

`validator.py` 只把符合 `## [HH:MM] <role> · id:<id>` 的行当作条目标题；正文中的普通 `## ` Markdown 标题不再误报为格式错误，重复 ID 检查保持不变。

### 7.5 4 个内置核心流开箱即用

- 4 个核心文字与索引仓在 `lever_secondbrain/paths.toml` 的 `[streams]` 统一声明一次（英文默认：`dialogue`、`note`→`notes`、`writing`→`writings`、`reference`→`references`；中文私有覆盖见 `templates/paths.zh-CN.toml`：`dialogue=对话`、`note=随手记`、`writing=文章与日记`、`reference=资料与索引`）；附件目录见 `[attachments]`。
- `writer.py` 从该声明加载内置流及其默认角色（`note`/`writing` 默认 `note`，`reference` 默认 `import`）；`query/reader.py` 的 `--stream` 同时接受流键与目录名。
- `templates/vault/01-memory/` 仅预置上述 4 个核心目录与 `attachments/`，彻底消除空壳目录债。
- `vault/01-记忆层/streams.toml` 用于按需声明额外的 DIY 客观流（支持 `default_role`）。

## 8. 会话连续性与多机双向一体（v2.4）

### 8.1 一等字段 `session`（跨窗口、跨天不碎片化）

- 写入：`CaptureEntry` 新增 `session` 与 `machine_id`。writer 把它们写进条目标题正下方的元数据注释：`<!-- session: <id> | machine: <machine_id> | origin: ... -->`。没有这两个字段的旧条目格式完全不变，向后兼容。
- 来源：`dialogue.py` 把 `session` / `session_id` 与 `machine_id` 写入一等字段；多机同步包同样携带；旧库转换 `migrate_v1.py` 用旧档的 `thread` 作为 `session`，让旧的跨天会话也能整体还原。
- 读取：`reader.py` 解析每条的 `session` 与 `machine_id`。
  - `python3 -m lever_secondbrain.query.cli session <session_id>`：按 日期 → 时间 → 文件 → 文件内顺序 还原该会话跨天、跨来源的完整对话，不混入其他并发窗口。
  - `python3 -m lever_secondbrain.query.cli sessions [--date YYYY-MM-DD] [--source S]`：列出各会话的条数、起止时间、来源与机器，便于跳入任一完整会话。
  - `date` / `search` 也支持 `--session` 与 `--source` 过滤。
- 已知边界：条目标题只精确到分钟，同一分钟内的先后按写入顺序排列。

### 8.2 多机双向一体：单写主库 + 多机边缘采集 + 统一读取

```text
[边缘机 A/B/C] --emit outbox JSONL--> (传输: Syncthing/rsync) --> [主库 incoming/] --ingest via writer.py--> vault/01-记忆层
[主库 vault/] --Mode A: Syncthing 只读镜像--> [边缘机本地 query CLI]
[主库 vault/] --Mode B: 只读 HTTP API------> [边缘机 query CLI --remote]
```

**写入路径（边缘 → 主库，唯一写入者是主库）**
- 边缘机不直接写 `vault/01-记忆层/`，只把标准包（`machine_id`、`stream`、`source`、`session`、`role`、`timestamp`、`id`、`content`、`origin`）追加到本地 outbox：
  `python3 -m lever_secondbrain.capture.sync emit --machine <machine_id> --session <sid> "<text>"` → `.runtime/outbox/<machine_id>/<YYYY-MM-DD>.jsonl`（可用 `--outbox-dir` 改位置，离线可累积）。
- 传输工具把各边缘 outbox 送到主库 `incoming/<machine_id>/`（默认 `.runtime/incoming/`，可用 `--incoming-dir` 改）。
- 主库入库：`python3 -m lever_secondbrain.capture.sync ingest [--dry-run]`。每条都经 `writer.py` 写入，按 `id` 幂等去重；写入后用 `validator.py` 校验；成功的包移到 `incoming/_processed/<machine_id>/`，含错误的包移到 `incoming/_failed/<machine_id>/` 保留待查，绝不丢弃。

**读取路径模式 A：离线可用的本地只读镜像**
- 主库用 Syncthing 把 `vault/` 设为 **Send Only**；各边缘机把同一文件夹设为 **Receive Only**，得到只读镜像。
- 边缘机直接运行 `python3 -m lever_secondbrain.query.cli ...` 读本地镜像：零延迟、离线可用；边缘机不改镜像，因此不会产生写冲突。
- 边缘机若误改了 Receive Only 副本，用 Syncthing 的 Revert Local Changes 恢复为主库版本。

**读取路径模式 B：只读 HTTP API + CLI `--remote`**
- 主库启动：`SECONDBRAIN_READ_TOKEN=<token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765`（或 `--token-file <path>`）。
- 端点（全部 GET，只读）：`/health`、`/v1/query?date=&start=&end=&stream=&source=&session=&q=&limit=`、`/v1/session/<session_id>`、`/v1/sessions?date=&source=&stream=`、`/v1/entry?path=<rel_path>&id=<entry_id>`。POST/PUT/PATCH/DELETE 一律返回 405。
- 鉴权：`Authorization: Bearer <token>`，错误或缺失返回 401。默认只绑定 `127.0.0.1`；没有 token 时拒绝绑定非本机地址，除非显式 `--allow-unauthenticated`。跨机器访问建议经加密隧道或反向代理暴露，不直接裸露公网。
- 边缘机：`python3 -m lever_secondbrain.query.cli --remote http://<hub>:8765 session <sid>`，token 用 `--token` 或环境变量 `SECONDBRAIN_READ_TOKEN`；命令与本地模式完全一致，输出相同。

### 8.3 三层部署模式（渐进扩展，默认零网络依赖）

多机与异地同步全部是**可选扩展**，单机用户拉下仓库即可开箱使用，不强制配置任何网络或后台服务：

1. **模式 A（默认首选）：单机本地模式**
   - 仅一台电脑使用：拉取仓库后直接在本地读写 `vault/` 与 `lever_secondbrain/query/cli.py`。
   - 零网络配置、零常驻服务端进程、零外部依赖。
2. **模式 B（多机多地推荐）：本地 24 小时主库 + 自有固定公网机加密转发**
   - **唯一主库始终留在本地 24 小时常开主机**，记忆数据不落公有云硬盘。
   - **不依赖第三方内网穿透工具**（避免不稳定、限速与断连），而是复用自有固定公网服务器做纯加密转发（**必须套 TLS/HTTPS 或 WireGuard 加密隧道**，严禁把明文 HTTP 端口直接裸露到公网）。
   - 外地/分机既可走只读查询 API（`cli.py --remote`），也可搭配本地只读镜像；写路径除 Syncthing/rsync 外，后续按需可在主库补一个受 Bearer Token 鉴权的可选投递口（`POST /v1/ingest`），同样仅写入 `incoming/<machine_id>/` 再经主库唯一 `writer.py` 去重入库，实现读写走同一条加密转发通道。
3. **模式 C（兜底次选，不推荐）：自租私有云服务器托管主库**
   - 仅当用户完全没有 24 小时常开的本地电脑、又强需求多端访问时作为兜底方案，将主库部署在个人自租私有云主机上。
   - 因涉及云盘隐私边界与长期续租成本，文档明确标注**不作为首选**，优先仍推荐模式 A 或模式 B。

**同构与混合并存**：三种模式运行的是**完全同一套代码、同一套格式与协议**，区别仅在于“唯一主库放在本地还是云端”以及“是否挂载外部边缘机”。主库本机上的 Agent 直接本地读写（零网络开销），其他机器作为边缘节点接入同一主库，天然混合并存；后续若迁移主库位置，边缘端仅需更新地址即可无缝切换。

### 8.4 连接配置与可选远程写入（v2.0.2）

- 连接配置统一由 `lever_secondbrain/runtime/config.py` 解析，优先级：命令行参数 > 环境变量 > 本地 gitignored `.runtime/hub.toml` > 默认值；模板见 `templates/runtime/hub.example.toml`。
- `lever_secondbrain/query/server.py` 默认仍严格只读。加 `--enable-ingest` 后开放 `POST /v1/ingest`，使用独立的 ingest token（只读 token 不能写入）；批次先落到 `.runtime/incoming/<machine_id>/`，再经 `sync.ingest_incoming()` → `writer.py` + `validator.py` 入库。
- 边缘机 `--sink remote` 投递失败（连接失败或被拒绝）时自动落入本地 outbox，之后用 `python3 -m lever_secondbrain.capture.sync flush` 补投。
- 部署、加密转发与换机迁移步骤统一见 [`DEPLOYMENT.md`](DEPLOYMENT.md)。

## 9. 统一采集入口与统一出口 + 12 个内置适配器与 3 档 DIY

### 9.1 统一入口：`lever_secondbrain/capture/registry.py` + `lever_secondbrain/capture/cli.py`

- 所有平台适配器实现同一接口：`name`、`description`、`default_source`、`source_kind`、`parse_path(path, *, source=None, machine_id=None) -> ParseResult`（`entries` + `errors` + `files_scanned`）。文件或目录都可传入，目录递归扫描；坏行只记入 `errors`，不中断整批。
- 注册表内置 **12 个适配器**：8 个对话平台（六大 Tier 1 主力 `agy`、`codex`、`claude_code`、`dsh`、`workbuddy`、`qwen` 及社区实验性 `grok`、`gemini`）、`apple_notes`（`snapshot_diff`）、`markdown_archive`（`batch_import`）、`sb_day1`（旧版迁移流）与通用 `dialogue` JSONL 适配器；同时支持通过 `local:<slug>` 免改内核热挂载 `.runtime/adapters/<slug>.py` 本地外挂（详尽 DIY 协议与脚手架见 [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md)）。

```bash
python3 -m lever_secondbrain.capture.cli list [--include-local] [--json]
python3 -m lever_secondbrain.capture.cli run <adapter> --src <file_or_dir> [--sink local|outbox|remote|live_notes] [--source S] [--rules PATH] [--media-mount NAME] [--report-json PATH] [--machine ID] [--outbox-dir D] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli append --stream <stream> --source <src> [--role ROLE] [--time T] [--id ID] [--file PATH | TEXT] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream S] [--default-role ROLE] [--source SRC] [--machine ID] [--dry-run] [--json]
python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample <file_or_dir> [--stream S] [--json]
```

### 9.2 统一出口

- `--sink local`（默认）：逐条经 `writer.append_entry()` 写入并幂等去重，然后对每个写入的文件运行 `validator.py`。
- `--sink outbox`：逐条经 `sync.emit_outbox()` 写入 `.runtime/outbox/<machine_id>/`（必须给 `--machine`），由传输工具送到主库后用 `sync.py ingest` 入库。
- `--sink remote`：向主库 `POST /v1/ingest` 投递，连接失败时自动回落至本地 outbox。
- `--sink live_notes`：面向可编辑笔记适配器（如 `apple_notes`）将上游笔记 1 对 1 原地镜像至 `02-上层空间/事实与状态/活备忘录/`（英文库 `live-notes/`），上游删除仅软归档至 `_archived/`，仅在命中配置的 `freeze_folders` 或显式调用 `state.cli live-notes freeze` 时单向幂等封存入 `01-记忆层/`，并在报告中输出 `live_notes` 计数。
- `--dry-run`：只解析并报告，不写任何文件。
- 汇总字段：`adapter`、`sink`、`files_scanned`、`parsed`、`written`、`duplicates`、`queued`、`errors`、`validated`、`sessions`。

### 9.3 会话、ID 与来源约定

- `session`：取平台原生会话 ID（Codex `session_meta.payload.id`、DSH 头部 `id`、WorkBuddy/Qwen `sessionId`、Grok `session_id`/`thread`、Gemini `sessionId`），缺失时退回文件名，保证同一会话跨文件、跨天可还原。
- `id`：`<platform>-<session>-<原生消息 ID>`；没有原生 ID 时用 会话+角色+时间+正文 的哈希，重跑同一文件不产生重复。
- `source` 默认为平台名，可用 `--source` 覆盖（例如区分不同 Bot）。

### 9.4 各平台格式

| 适配器 | `source_kind` | 验真等级 | 输入格式 | 取用的消息 |
| --- | --- | --- | --- | --- |
| `agy` | `stream` | **实盘验真** | `<uuid>/.system_generated/logs/transcript_full.jsonl`（目录扫描跳过截断版 `transcript.jsonl` 与 `chunks/`） | `USER_INPUT` 解包 `<USER_REQUEST>` 记为 `user`（同轮连续重试折重保留首条）；有正文的 `PLANNER_RESPONSE` 无 `tool_calls` 记 `assistant`、带 `tool_calls` 记 `record`；跳过工具/系统/错误行、非 `DONE` 行与内部子代理/workflow 文件 |
| `codex` | `stream` | **实盘验真** | rollout JSONL，行 `{timestamp, type, payload}` | `response_item` 且 `payload.type=message`、`role` 为 user/assistant 的文本块；字节偏移增量解析；过滤宿主注入外壳；assistant 消息 `phase == "commentary"` 记为 `record`，`final_answer` 或无 phase 保持 `assistant` |
| `claude_code` | `stream` | **Tier 1 单测与沙盒验真** | `~/.claude/projects/<slug>/*.jsonl` | `type` 为 `user`/`assistant` 且 `message` 为 dict 的文本块（忽略 `tool_use`/`tool_result`/`thinking`）；跳过 `isSidechain`/`isMeta`/摘要行与纯 `<system-reminder>`/`<command-name>`/`<local-command-stdout>` 等机器注入块；接入 `noise.py` 与字节偏移增量解析 |
| `dsh` | `stream` | **实盘验真** | `session[.vN].jsonl`（可 `.zstd`），首行会话头 | `user/message`（按协议优先过滤 `data.source.kind != "user"`，再经 `noise.py`）与 `assistant/message`（`data.message`）的 text 块；`.zstd` 解压按 `compression.zstd`（Python 3.14+）→ 可选 `zstandard` → `PATH` 与跨平台常见安装目录 `zstd` 依次回退 |
| `apple_notes` | `snapshot_diff` | **实盘验真** | `apple-notes://local`（macOS 备忘录只读 JXA）或离线 JSON 样例文件/目录 | 未加锁且未被拦截的笔记 → 写入 `note` 流（`role=note`）；HTML 自动清洗为纯文本；仅在标准化正文 SHA-256 实质变化时追加快照 |
| `markdown_archive` | `batch_import` | **单测与沙盒验真** | 普通 Markdown 目录或含 `notes/`、`.secondbrainignore`、`metadata/sensitive-skip-manifest.json`、`audio/` 的导出包 | 经多层敏感/隐私/空正文/无日期门禁过滤，按本地 TOML 规则与 `category` 分流至 `writing`（`note`）、`note`（`note`）或 `reference`（`import`），保留真实创作日并可选附带伴随音频 `media://` 逻辑指针 |
| `sb_day1` | `stream` | **实盘验真** | 旧版 `sb-day-1` / `sb-row` 记忆原档 Markdown | 条目 id 与 `migrate_v1` 相同（`v1-<rev[:16]>`）；默认只保留 `user` 行（`SB_SBDAY1_ROLES`），可用 `SB_SBDAY1_SOURCE_PREFIX` 过滤来源（例如 `grok-`） |
| `dialogue` | `stream` | **通用单测验真** | 通用 JSONL / JSON 数组 | 标准 `timestamp`/`content`/`role`/`session`/`id` 行 |
| `workbuddy` | `stream` | **实盘验真（Windows 11 / WorkBuddy 5.13.2）** | `~/.workbuddy/projects/<slug>/<uuid>.jsonl`（跳过 `*.ledger.jsonl`；`~/.workbuddy/sessions/` 仅放进程 PID JSON） | `type=message` 且 `role` 为 `user`/`assistant`；人类 `user` 轮次剥离前置 `<system-reminder>` 段并解包 `<user_query>` 外壳（向后兼容未包裹纯文本）；跳过 `isSummary`/`isCompacted`/`isCompactInternal`、`<cb_summary>` 压缩摘要及 `__codebuddyInitiator`/`__codebuddyInteractionType` 定时/自动化触发，并按 `providerData.conversationRequestId` 成对过滤对应 `assistant` 输出，保留已完成（`status` 为空或 `completed`）的人类回复（再受统一流管道 `noise.py` 兜底） |
| `qwen` | `stream` | **Tier 1 单测与沙盒验真** | `~/.qwen/{projects,sessions,tmp}/.../<sessionId>.jsonl`（跳过 `*.ledger.jsonl`） | `type` 为 `user`/`assistant` 的 `message.parts[].text`（跳过 `thought: true` / `isMeta` / `isSidechain`）；原生接入 `noise.py` 降噪与字节偏移增量解析 |
| `grok` | `stream` | **Experimental / 社区样例** | 归档 JSON `{session_id, turns:[{timestamp, speaker, turn_id, text}]}`、turn 列表或 JSONL | 每个 turn；`speaker=本人` 记为 user，其余记为 assistant |
| `gemini` | `stream` | **Experimental / 社区样例** | Gemini CLI `chats/session-*.json` `{sessionId, messages:[{id, timestamp, type, content}]}`，或通用 JSON/JSONL | `type`/`role` 为 user 记 user，gemini/model/assistant 记 assistant |

### 9.5 苹果备忘录 `snapshot_diff` 适配器（`apple_notes`）

`lever_secondbrain/capture/adapters/platforms/apple_notes.py` 面向可编辑笔记实现标准 `snapshot_diff` 源形态插件：

- **严格只读双输入模式**：macOS 实时模式（`--src apple-notes://local`）仅通过只读 JXA（`osascript -l JavaScript`）查询 `Notes.app`，绝不修改备忘录，也不触碰 `NoteStore.sqlite`；同时支持 `.json` 文件或目录样例用于确定性离线测试。
- **文件夹过滤策略**：默认采集全部非禁区文件夹，叠加 `exclude_folders` 黑名单（支持多级嵌套路径及子文件夹前缀匹配）与可选 `include_folders` 白名单。
- **不可关闭的隐私与受保护区硬护栏**（JXA 与 Python 双端强制执行）：始终跳过密码加锁笔记（读取前后双重核验 `passwordProtected`）、系统回收站（`Recently Deleted` / `最近删除`）、受保护目录（`我的记录`、`受保护资料`、`密封底稿`、`旧阅读副本`、`导出`、`备份`），以及路径、标题、正文或附件名含 `ai-stop`（不区分大小写）或 `禁止读取` 的任意笔记。
- **JXA 过滤下推与超时控制**：`since_days` 将修改时间截止线直接下推至 JXA 批量元数据阶段（跳过旧笔记正文读取），`osascript_timeout` 限制子进程超时（默认 `60` 秒；遇到 macOS 自动化权限拒绝 `-1743` 时输出清晰引导错误而不拖垮整个 `tick`）。
- **按源命名空间隔离的快照差分游标**：`.runtime/cursors/apple_notes_snapshots.json`（schema v2，经跨平台排他文件锁原子合并，按 `<source>::<canonical_src>` 分桶）记录笔记内容哈希与过滤签名；确定性条目 ID（`apple-notes-<note_id_hash[:12]>-<content_hash[:12]>`）保证重跑幂等，且无变化的稳态轮询不会触发静默断流误报。
- **可选原地镜像模式（`sink = "live_notes"`）**：除保持 `parse_snapshot_diff()`（`sink="local"`）100% 向后兼容外，`AppleNotesAdapter.fetch_live_notes()` 复用同一套不可关闭隐私护栏，配合 `.runtime/capture_sources.toml` 的 `sink = "live_notes"`（及可选 `freeze_folders`、`freeze_stream = "writing"`）直接同步至 `02-上层空间/事实与状态/活备忘录/`，彻底避免待办清单和草稿污染不可变 `01-记忆层/`。

### 9.6 共享系统注入降噪与重复源探针键消歧（v2.9）

- **共享确定性噪音分类器（`lever_secondbrain/capture/noise.py`）**：提供 `is_injected_user_noise(text)` 与 `noise_reason(text)` 作为唯一真源，同时供采集适配器、统一流管道（`lever_secondbrain/capture/cli.py`）及下游读取链（`fts.py`、`views/builder.py`、`knowledge/extract.py`、`safeguards/audit.py`）复用。
- **协议级与管道级过滤**：
  - `dsh`：优先按协议字段过滤 `data.source.kind` 非 `"user"` 的 `user/message` 事件（如系统/定时/子代理/工具注入），再对剩余 `user` 文本执行 `is_injected_user_noise()`。
  - `codex` 与 `agy`：在产出 `CaptureEntry` 前直接过滤宿主框架注入的 `user` 角色外壳；`lever_secondbrain/capture/cli.py` 同时对所有 `source_kind == "stream"` 的对话 `user` 条目执行统一管道兜底过滤，让其余对话适配器同样受益。
  - 过滤条数计入运行报告与 `.runtime/state/capture_sources_status.json` 的 `filtered_noise` 字段，并重置连续零解析计数，避免“本轮只含注入噪音”触发静默断流误报。
- **防误杀保证**：`lever_secondbrain/capture/noise.py` 仅当整条消息完全由已知机器注入 XML 外壳组成（如 `<system-reminder>`、`<skill_content>`、`<environment_context>`、`<INSTRUCTIONS>`、`<permissions instructions>`、`<turn_aborted>`、`<SYSTEM_MESSAGE>`、`<user_instructions>`）或以已知宿主/调度/子代理注入头顶格开头（如 `The following is a <SYSTEM_MESSAGE>`、`[SCHEDULE REMINDER BATCH]`、`# AGENTS.md instructions`、无正文评论的裸 `Comments on artifact URI:` 外壳等）时才判为噪音；人类真实发言中提及或讨论 `<system-reminder>`、`AGENTS.md` 绝不会被误杀。
- **重复源探针键消歧**：当 `.runtime/capture_sources.toml` 中存在多个共享相同 `(adapter, source)` 的 `[[source]]` 配置（例如同一适配器指向两个不同目录）时，`lever_secondbrain/capture/cli.py` 保持首个/唯一探针键向后兼容（`<adapter>:<source>`），后续重复项确定性消歧为 `<base>:<src_dirname>`（或 `<base>#2`、`<base>#3` 等），避免健康探针与 `interval_seconds` 冷却状态互相覆盖。

### 9.7 历史 Markdown 归档批量导入适配器（`markdown_archive`，`batch_import`）

`lever_secondbrain/capture/adapters/platforms/markdown_archive.py` 面向外部笔记软件导出的历史 Markdown 归档实现标准 `batch_import` 源形态插件：

- **归档根与扫描目录识别**：自动识别纯 Markdown 目录与含 `notes/` 子目录的导出包（同时加载归档根 `.secondbrainignore`、`metadata/sensitive-skip-manifest.json` 与 `audio/`），并对全部扫描路径做 `resolve()` 包含校验，拦截符号链接逃逸（`symlink_escape`）。
- **不可关闭的多层隐私与安全硬门禁**：
  1. 符号链接逃逸（`symlink_escape`）与受保护路径（`is_protected_path` → `protected_path`）；
  2. 归档根 `.secondbrainignore`（精确路径、目录前缀、glob）与 `metadata/sensitive-skip-manifest.json`（兼容 `entries`/`sensitive_notes`/`files`/`derivative_copies` 路径与 `youdao_file_id`；统一 NFC 与 POSIX 相对路径，同时匹配相对归档根与相对 `notes/`）：路径命中即跳过，**绝不打开文件**；清单损坏时 fail-closed 中止导入；
  3. Frontmatter 敏感标记（`sensitive: true`、`secondbrain_skip: true`、`ingest_policy: skip_never_send_to_llm`）、结构化停读标记 `has_stop_marker()`，以及基于共享 `lever_secondbrain.runtime.privacy.PII_PATTERNS` 的正文 PII/凭据扫描（`secret` 不可关闭；跳过报告仅记类型名如 `pii:phone`，绝不输出敏感值或正文片段）。
- **真实创作日期回正与无假日期门禁**：解析标题/文件名中的 `YYYY年M月D日`、`YYYY-MM-DD`、`YYYY.MM.DD`、`YYYY/MM/DD`、`YY.MM.DD`、`YYYYMMDD` 及 frontmatter 的 `date_inferred` / `created_at` / `modified_at`。默认 `prefer_title_date=true` 且 `title_date`（或 `date_inferred`）严格早于 `created_at` 时回正为真实创作日并在 `origin` 保留原 `created_at`；未来计划类（`title_date > created_at`）保留 `created_at`；无任何可靠日期默认跳过（`undated`），绝不伪造当天日期。
- **TOML 路由规则、去重、音频指针与幂等**：通过 `--rules PATH`（模板见 `templates/runtime/markdown_archive_rules.example.toml`）拆分原创（`writing`/`note`，`role="note"`）与剪藏（`reference`，`role="import"`）；默认规范化空白正文 SHA-256 确定性去重（优先保留含伴随音频或更早日期/更短路径的条目）；传入 `--media-mount NAME` 时在正文顶部注入经 `parse_media_uri()` 校验的 `> Audio: \`media://<mount>/<filename>\`` 逻辑指针；稳定 `entry_id` 保障重跑绝对幂等且不读写 `capture_cursor.json`；`--report-json PATH` 以 `0o600` 原子写入完整预览/导入报告；`capture tick` 明确拒绝调度 `batch_import` 适配器。

格式边界：
- `gemini` 与 `grok` 归属社区/实验性适配器，按公开或历史归档格式实现。
- DSH 的 `.zstd` 日志按 Python 3.14+ 标准库 `compression.zstd` → 可选 `zstandard` 模块 → 系统 `zstd` 命令（含 macOS Homebrew、Linux `/usr/local/bin`、Windows Scoop / Chocolatey / Program Files / WinGet 常见路径）依次回退；全部不可用时给出清晰分平台安装指引并跳过该文件，不崩溃、不引入第三方强依赖。
- 适配器忠实保留人类真实原文，仅通过 `lever_secondbrain/capture/noise.py` 过滤宿主框架注入的系统外壳，不复制 v1 的启发式内容筛选逻辑。
- 时间：带时区的时间戳转换为本机本地时间；毫秒时间戳按本地时间解释。

## 10. 增量游标与近实时 2 分钟 launchd 采集（v2.5）

### 10.1 按文件增量游标与推进语义

- `lever_secondbrain/capture/cursor.py` 把轻量游标保存在 `.runtime/capture_cursor.json`（已在 `.gitignore` 中）：
  `{"version": 1, "files": {"<adapter>|<解析后的绝对路径>": {"mtime_ns": int, "size": int, "last_run_at": ISO 时间}}}`。
- `run` 与 `tick` 用 `iter_files(src, adapter.suffixes)` 枚举候选文件；对每个文件在解析**之前**读取签名 `(mtime_ns, size)`，若与游标记录一致则跳过该文件并计入 `files_skipped`。否则只对该单文件调用 `adapter.parse_path`，写入仍沿用原有的 `local` / `outbox` / `remote` 与 `dry_run` 语义。`files_scanned` 表示实际解析的文件数。
- **只有成功才推进游标**：某文件必须解析与写入均无错误（且非 dry-run），才用解析前取得的签名更新其游标记录。含坏 JSON 行或写入失败的文件不会推进游标，下次会重新解析；条目 ID 幂等，旧条目只会计为 `duplicates`。`--dry-run` 从不保存游标；`--no-cursor` / `--full` 保持整路径全量解析行为，`files_skipped=0`、`cursor=false`，且不改动游标。
- 游标写入采用原子方式：同目录临时文件 + `os.replace`。游标文件不存在视为空状态；JSON 损坏或结构不正确时向 stderr 打印警告并以空游标恢复，绝不崩溃，后续成功运行会重写有效文件。
- **无损 `last_user_sha256` 游标压缩、逻辑撤回与 macOS `UF_APPEND`**：游标元数据以紧凑 `last_user_sha256` 摘要替代原始提问正文（历史遗留的 `last_user_content` 字段可由 `lever_secondbrain.runtime.gc run` 无损压缩），避免 `.runtime/capture_cursor.json` 膨胀且保持去重精度不变；双向门逻辑撤回条目登记于 `.runtime/capture_suppressed_ids.txt`（`lever_secondbrain.runtime.planes suppress|unsuppress`），全读链与索引自动过滤且不改写 `01-记忆层/`；在 macOS 上，`writer.py` 的只追加写入与可选系统级 `UF_APPEND` 封存（`lever_secondbrain.runtime.seal`，详见 [`HARDENING.md`](HARDENING.md)）原生兼容，宽限期内文件仍可安全追加。
- 报告保留全部旧字段并新增 `files_skipped` 与 `cursor`；文本输出同样打印 `files_skipped`。

### 10.2 `tick` 子命令与 `capture_sources.toml`

`python3 -m lever_secondbrain.capture.cli tick [--config PATH] [--with-index] [--json] [--no-cursor]` 一次调用采集全部已配置的本地来源（默认配置 `.runtime/capture_sources.toml`）。传入 `--with-index` 时，凡本轮成功且 `written > 0` 或 FTS5 索引尚不存在，自动调用 `lever_secondbrain.state.fts.index_memory()` 完成跨平台单步增量索引并将摘要写入 `report["fts_index"]`。`python3 -m lever_secondbrain.capture.watch_once` 是它的薄别名。`lever_secondbrain.capture.cli discover` 已覆盖 `agy`/`codex`/`claude_code`/`dsh`/`workbuddy`/`qwen`/`gemini`，并在同一适配器命中多个目录时自动消歧生成的 `source` 键避免探针覆盖。

```toml
machine_id = "home-hub"          # 可选

[[source]]
adapter = "codex"
src = "~/.codex/sessions"        # 支持 ~ 展开；相对路径相对仓库根目录解析
sink = "local"                   # 可选：local（默认）/ outbox / remote
source = "codex"                 # 可选来源标签
# stream = "dialogue"            # 可选：覆写写入目标流（内置核心仓或 streams.toml DIY 流）
# default_role = "record"        # 可选：当适配器未显式产出 role 时的默认角色
# interval_seconds = 3600        # 可选：按源独立冷却间隔（0 表示每次 tick 都跑）
# stale_after_hours = 72         # 可选：按源静默断流告警阈值
```

- 多个来源重复写 `[[source]]` 即可；模板见 `templates/runtime/capture_sources.example.toml`。配置文件缺失时输出清晰错误并退出码 2；来源目录缺失只记录警告并继续处理其他来源，不崩溃。
- 按源 `interval_seconds` 允许低频来源（如快照型或聚合型适配器）复用同一个 2 分钟 `tick` 守护进程而不必每次扫描：当健康来源距上次成功未满 `interval_seconds` 时返回 `status = "skipped_interval"`，同时保持探针连续性；异常或缺失源永不跳过，`--no-cursor` 可强制跳过间隔限制。
- 每个来源报告及 `.runtime/state/capture_sources_status.json` 均记录 `source_kind`、`interval_seconds` 及配置的 `stream` / `default_role`。
- 并发控制使用 `.runtime/capture_tick.lock` 上的独占非阻塞跨平台文件锁（`lever_secondbrain/runtime/filelock.py`：POSIX `fcntl.flock` / Windows `LockFileEx`）。若已有另一个 tick 持有锁，则本次什么都不做，报告 `"locked": true` / `"status": "skipped_locked"`，退出码 0。
- 聚合报告包含逐来源报告 `sources`、汇总（`files_scanned`、`files_skipped`、`written`、`duplicates`、`errors_count`，同时放在 `totals` 中）、`elapsed_ms`、`started_at`、`warnings`、`errors` 与 `ok`；只要出现错误即退出码 1。

### 10.3 近实时调度（2 分钟）

- **推荐一键调度器（`lever_secondbrain.runtime.init`）**：`python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run` → `--apply` 可跨平台自动配置每 2 分钟执行 `capture tick --with-index`（macOS `launchd` / Linux `# BEGIN/END secondbrain-capture` 标记 crontab / Windows 无黑框 `pythonw.exe` 计划任务），随时可用 `--uninstall-scheduler --apply` 干净卸载。
- `scripts/capture_tick.sh`：切换到仓库根目录；读取可选且不进 Git 的 `.runtime/capture_tick.env`（模板 `templates/runtime/capture_tick.example.env`）；若设置了 `SB_REQUIRE_MOUNT` 且该目录不存在则中止；把 `SB_EXTRA_PATH`（如设置）与 `/opt/homebrew/bin` 前置进 `PATH`（供可选 `zstd` 使用）；先经 `lever_secondbrain.runtime.gc rotate-logs` 按 `SB_LOG_MAX_BYTES` / `SB_LOG_ROTATIONS` 轮转 `SB_LOG_DIR`/capture_tick.log；运行 `lever_secondbrain.capture.cli tick --json`；只要 `written > 0`（即便其他采集源存在局部报错，除非设置了 `SB_SKIP_FTS_INDEX=1`）或 `.runtime/state/fts5.sqlite` 尚未建立即自动触发增量 FTS5 索引刷新；把带时间戳的一行追加到 `SB_LOG_DIR`/capture_tick.log（默认 `.runtime/logs/`）；设置 `SB_CAPTURE_QUIET=1` 时静默省略标准输出回显（适配无噪音定时调度）。机器相关路径因此不会出现在受版本管理的文件里。
- `templates/launchd/` 下的示例 launchd 任务：`StartInterval` 为 120（2 分钟），`RunAtLoad` 为 true。复制并按需修改到 `~/Library/LaunchAgents/` 后用 `launchctl` 加载；由于游标仅在成功时推进，重复或重叠执行也是安全幂等的。

## 11. 双边采集、角色硬隔离与噪音裁剪

核心设计约定：

- **全平台默认双边留存**：`01-记忆层/` 对所有对话平台同时保留 `user` 与 `assistant`，避免“同意”“按第 2 条办”这类短句丢失上下文。DSH 与 Codex 原生适配器已双边留存；`sb_day1`（旧版 Grok 记忆原档）将在实现批次放开 `assistant` 回复摘要并区分条目 id，消除同 `rev` 撞车跳过问题。
- **保留时间在前的固定标题格式**：继续沿用 `## [HH:MM] <role> · id:<entry_id>`（时间在最前、角色紧跟其后），全部历史记忆原档零破坏兼容，脚本与正则仍可按固定位置低成本筛选角色。
- **区分 AI 回复与过程日志**：正常对话回复标 `assistant`，工具/进度/确认类过程记录统一标 `record`，方便上层视图与查询直接跳过过程噪音。Codex rollout 中 assistant 消息 `payload.phase == "commentary"` 在后续采集中映射为 `record`；`phase == "final_answer"` 或无 phase 仍为 `assistant`。已落盘历史不重写（条目 id 含角色，只有新的 commentary 条目使用新 id）。
- **只裁噪音、不裁角色**：采集阶段裁剪超长工具输出、终端刷屏与大段代码粘贴，而不是整段丢弃 `assistant` 角色。
- **查询角色过滤与技能引导**：`lever_secondbrain.query.cli` 与 `lever_secondbrain.recall.cli trace` 已完整支持 `--role` 过滤参数（`user`、`assistant`、`record`、`note`、`import`、`all` 或逗号组合），并由 `skills/secondbrain/` 与 `skills/secondbrain-memory/` 引导按原语路由（详见 [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md)）。

## 12. 技能即时捕捉与 `capture-scan` 兜底

- **Agent 技能与 MCP**：用户随口让记一下（“记一下”“留个念头”“先记下来”，或英文 “jot this down”“save this thought”“note this down”）时，Agent 通过 `sb_capture(kind="thought", ...)` 或从仓库根目录运行 `python3 -m lever_secondbrain.knowledge.cli capture "<想法>"`。该命令把念头写入 `02-上层空间/个人认知/待验假设池.md`，同时通过统一写入插座把随手记写入 `01-记忆层/随手记/`；`--coordinate <坐标>` 改为关联已有的 `01` 层条目，不重写 `01-记忆层/`。
- **确定性兜底**：`python3 -m lever_secondbrain.knowledge.cli capture-scan [--date YYYY-MM-DD | --days N] [--end YYYY-MM-DD] [--dry-run]` 只扫描 `user` 条目（跳过 `assistant`、`record`、`note`）中的相同触发短语。英文短语不区分大小写；中文“记一下”在“登记一下”“标记一下”“惦记一下”“忘记一下”“牢记一下”“铭记一下”等复合词中不会被匹配。触发词出现在引号（中英文引号或反引号）内，或条目是超长（超过 1500 字）且包含 `AGENTS.md`、`SKILL`、`lever_secondbrain.` 等标记的粘贴说明/配置文本时，会作为元讨论跳过。
- **捕捉语义**：每个匹配条目都通过 `store.capture_thought(coordinate=...)` 以原坐标关联进孵化池，不重写 Layer 01。扫描是幂等的：坐标已出现在任一孵化池条目或专题页来源中，或已出现在提炼反馈文件中（例如被移除或已升格），都会跳过，因此重复运行不会新增内容；敏感念头会被跳过并计数。`--dry-run` 只报告匹配不写入。报告包含 `scanned_dates`、`user_entries_scanned`、`matched`、`captured`（坐标/id）、`skipped_existing`、`skipped_meta`、`skipped_sensitive` 与 `dry_run`。


## 13. 保真校验与工程加固保证（2026-12-26）

- **逐字节保真黄金测试**：`lever_secondbrain/tests/test_fidelity_golden.py` 在临时 vault 中通过对话适配器与采集写入器写入多角色 user + assistant 中文 Markdown 对话（含反引号、列表、标题、段落）到 `01-memory`，再经查询/状态链路读回，把完整原文（包括完整的 assistant 正文）逐字节比对一致；全程不触碰真实 vault。
- **Agent 统一查询入口**：日常检索优先路由至 `sb_recall` / `python3 -m lever_secondbrain.recall.cli recall`（单次调用跨 `00-原则层/`、`02-上层空间/` 与 `01-记忆层/` 分栏召回），同时保留 `lever_secondbrain.state.cli query` 与 `lever_secondbrain.query.cli` 作为底层 `01-记忆层/` 全文检索及精确日期、会话、角色与坐标回溯入口。
- **下游作业可续跑**：提炼批次、防呆审计分块与 Hindsight 同步检查点统一保存在 `.runtime/state/`。默认并发 `1`，硬上限 `2`（超过 `2` 直接拒绝，原因在于上游模型池与本地 Hindsight 是共享瓶颈）；429/5xx 重试遵守 `Retry-After`；重试耗尽后非零退出且游标停留在最后一次成功处。提炼/审计显式窗口跨度 7 天及以下且结束日不早于昨天时视为最近一周，周一主作业的 `--end <昨天> --days 7` 窗口可直接通过；结束日早于昨天或跨度超过 7 天时需传 `--full-backfill`。默认窗口不变。Hindsight 游标持久化 `chunk_chars`：未传时沿用或可靠推断，否则以 `chunk_chars_mismatch` 拒绝真实发送（dry-run 只报告），显式改变时标记 `chunk_chars_changed`。
- **运维工具**：作业状态（`idle|running|ok|degraded|failed`）、死信 `failed_items`、仅 `failed` 或连续两次 `degraded` 才触发的本地告警字段，以及基于跨平台 `filelock.py` 的幂等调度详见 [`DEPLOYMENT.md`](DEPLOYMENT.md)。
