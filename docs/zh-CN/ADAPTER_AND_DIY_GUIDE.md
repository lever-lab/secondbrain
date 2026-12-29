[English](../ADAPTER_AND_DIY_GUIDE.md) | 简体中文

# SecondBrain 格式规范与按格式 DIY 适配器指南

> **核心承诺**：无需修改核心引擎代码，即可把任意个人数据源安全接入 SecondBrain。
> 无论数据来自内置宿主适配器、命令行单条追加、跨语言 JSONL 管道还是本地 Python 外挂插件，进入 `01-memory/` 时**一律收敛到同一份 `sb-mem-v2` 纯 Markdown 契约与唯一写入插座（`lever_secondbrain.capture.writer`）**。

---

## 1. `sb-mem-v2` 存储契约与向前兼容承诺

`vault/01-memory/<流目录>/` 下所有记忆原档均为**只追加的 UTF-8 纯 Markdown 文件**：

- **文件命名**：
  - `note` 流（`notes/`，中文库 `随手记/`）：`YYYY-MM-DD.md`
  - 其余内置或 DIY 流（`dialogue/`、`writings/`、`references/`、`<自定义流>/`）：`YYYY-MM-DD__<source_slug>.md`
- **YAML Frontmatter**（仅在新建当天原档时写入一次）：
  ```markdown
  ---
  schema: sb-mem-v2
  date: 2026-12-28
  source: my-source
  stream: note
  ---
  ```
- **标准条目块**：
  ```markdown
  ## [09:30] note · id:20261228-093000-a1b2c3d4
  <!-- source: my-source | session: s1 | origin: file:sample.md | ts: 2026-12-28T09:30:00+08:00 -->
  保留原貌的正文内容。
  ```
- **合法角色（`VALID_ROLES`）**：`user`、`assistant`、`note`、`import`、`record`。
- **标准坐标**：相对 `01-memory/` 的 POSIX 路径 + `#<entry_id>`（例如 `notes/2026-12-28.md#20261228-093000-a1b2c3d4`）。
- **无状态双射防撞车转义**：若正文内某行与标准条目标题撞车，`writer.py` 会自动行首加 `\`，`reader.py` 读取时无损还原，确保未闭合的代码块围栏绝不会吞掉后续条目。
- **向前兼容承诺**：
  - `sb-mem-v2` 未来演进仅在单行注释元数据 `<!-- ... -->` 中**只增可选键值**；
  - 永不破坏既有 frontmatter 字段、`## [HH:MM] <role> · id:<entry_id>` 标题结构与 `<rel_path>#<entry_id>` 坐标解析。

---

## 2. 声明式自定义流（`vault/01-memory/streams.toml`）

`lever_secondbrain/paths.toml` 内置 4 个核心流：

| 流键名 | 默认目录（中文库） | 默认角色 | 适用内容 |
| --- | --- | --- | --- |
| `dialogue` | `dialogue/`（`对话/`） | *（按消息显式指定）* | 多轮 AI / 人类对话（`user`、`assistant`、`record`） |
| `note` | `notes/`（`随手记/`） | `note` | 随手记、闪念、个人笔记快照 |
| `writing` | `writings/`（`文章与日记/`） | `note` | 原创文章、日记、长篇定稿 |
| `reference` | `references/`（`资料与索引/`） | `import` | 外部剪藏、摘录、摘要与指针索引 |

个人自定义 DIY 流无需改核心代码，只需在本地 `vault/01-memory/streams.toml` 声明（模板见 [`../../templates/diy/streams.example.toml`](../../templates/diy/streams.example.toml)）：

```toml
[streams]
bookmarks = "bookmarks"

[streams.health]
dir = "health"
default_role = "record"

[streams.reading]
dir = "reading"
default_role = "import"
```

---

## 3. 不可变 `01-memory/` 与可变 `02-spaces/` 准入边界

接入任何新数据源前，先明确该来源是**只追加的历史证据**还是**持续编辑的活动材料**：

- 历史对话、定稿作品、外部剪藏、每日客观汇总等不可变记录 → 进入 **`01-memory/`**（通过下文 3 档 DIY 接口）。
- 持续改动的待办/草稿或外部产出文件夹 → 进入 **`02-spaces/`**（例如 `sink = "live_notes"` 或 `asset://` 挂载），定稿后再按需单向封存入 `01-memory/`。

---

## 4. 三档渐进式按格式 DIY 接口

三档接口全部统一收敛到 `lever_secondbrain.capture.writer`（`append_entry` / `append_entries`）+ `validator.validate_file`：

### 第 1 档 · 零代码 CLI 与内置通用适配器
适合 Shell 脚本、手工单条落盘、一次性 Markdown 归档或简单 JSONL 导入：

```bash
# 单条主动写入（支持位置文本、--file 或 stdin）
python3 -m lever_secondbrain.capture.cli append \
  --stream writing \
  --source personal-cli \
  --time 2026-12-28T09:30:00 \
  --id my-essay-001 \
  --origin "draft:essay.md" \
  --file ./essay.md \
  --json

# 仅校验预览，不写盘
echo "随手记录一条想法" | python3 -m lever_secondbrain.capture.cli append --stream note --dry-run --json
```

- 省略 `--role` 时自动按 `streams.toml` / 内置流的 `default_role` 推断，仍为空则回落为 `note`。
- 含结构化 `ai-stop` / `禁止读取` 标记的输入或受保护 `--file` 路径会被写入前直接拒绝。
- 同档还包括内置通用 `dialogue`（JSONL）与 `markdown_archive`（历史 Markdown 目录 `batch_import`）。

### 第 2 档 · 跨语言标准 JSONL 行协议（`sb-entry-v1`）
适合 Node.js、Go、Rust、Shell、PowerShell、快捷指令等外部程序——无需懂 Python，只需按行输出标准 JSON：

```json
{
  "timestamp": "2026-12-28T18:45:00+08:00",
  "content": "步数：8420 | 睡眠：7h 35m",
  "source": "wearable-export",
  "role": "record",
  "kind": "health",
  "entry_id": "health-20261228",
  "origin": "export:wearable.csv",
  "session": "daily-summary",
  "machine_id": "desktop-1"
}
```

- **必填字段**：`timestamp`（ISO-8601 字符串或秒/毫秒时间戳）与 `content`（非空字符串）。
- **可选字段**：`source`、`role`、`kind`、`entry_id`（兼容 `id`）、`origin`、`session`、`machine_id`。
- **CLI 批量幂等导入**（样例见 [`../../templates/diy/jsonl_entry.example.jsonl`](../../templates/diy/jsonl_entry.example.jsonl)）：
  ```bash
  # 从文件导入
  python3 -m lever_secondbrain.capture.cli ingest-jsonl --file templates/diy/jsonl_entry.example.jsonl --json

  # 从 stdin 管道导入，并指定默认流/角色/来源
  my-exporter | python3 -m lever_secondbrain.capture.cli ingest-jsonl --stream health --default-role record --source wearable --json
  ```
- 含 `ai-stop` / `禁止读取` 标记的行会被跳过并计入 `skipped_stop_marker` 与警告，不阻塞同批其余合法条目。
- 多机边缘端也可复用主库 `POST /v1/ingest` 远端投递（详见 [`INTERFACES.md`](INTERFACES.md)）。

### 第 3 档 · `.runtime/adapters/` 免改内核本地外挂热挂载（`local:<slug>`）
适合需要复用 `capture.cli run`、`capture.cli tick` 与 `capture.cli check-adapter` 的自定义解析器，同时确保核心仓库 `git pull` 升级零冲突：

1. 将适配器脚本放入 `.runtime/adapters/<slug>.py`（推荐纯 Python 3.9+ 标准库）。
   - `<slug>` 必须严格匹配 `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`；
   - 加载器通过 `resolve().relative_to(adapters_dir.resolve())` 硬拦截目录穿越（`../`）与指向目录外的符号链接。
2. 模块导出以下任一形态即可：
   - 模块级实例 `ADAPTER = MyAdapter()`；或
   - 工厂函数 `def create_adapter(): return MyAdapter()`；或
   - 定义了 `parse_path()` 或 `iter_entries()` 的零参类。
3. 声明合法 `source_kind`（`stream` | `snapshot_diff` | `batch_import` | `summary_pointer`）。
   - 若仅实现极简 `CaptureAdapter.iter_entries(path)` 协议（`lever_secondbrain/capture/adapters/base.py`），`lever_secondbrain.capture.registry` 会自动用轻量适配器包装器对接 `run` / `tick` / `check-adapter` 全链路。
4. 在 CLI 或配置中使用 `local:<slug>` 调用：
   ```bash
   python3 -m lever_secondbrain.capture.cli run local:my_health --src ./exports --json
   ```
   或在 `.runtime/capture_sources.toml` 中登记：
   ```toml
   [[source]]
   adapter = "local:my_health"
   src = "~/exports/health"
   sink = "local"
   source = "my-health"
   stream = "health"
   default_role = "record"
   ```

---

## 5. 四类 `source_kind` 选型矩阵

四类脚手架均已提供纯英文可运行示例（见 [`../../templates/diy/README.md`](../../templates/diy/README.md)）：

| `source_kind` | 上游数据形态 | 游标与 `tick` 行为 | 起步脚手架 |
| --- | --- | --- | --- |
| `stream` | 追加写日志（AI 对话、聊天记录、事件流） | 文件/字节偏移增量游标；支持 `tick`；自动经过 `noise.py` 降噪 | [`adapter_stream.example.py`](../../templates/diy/adapter_stream.example.py) |
| `snapshot_diff` | 会被原地反复编辑的笔记或文档 | 按源内容哈希快照游标；支持 `tick`（常配合 `interval_seconds`）；无变化视为健康稳态 | [`adapter_snapshot_diff.example.py`](../../templates/diy/adapter_snapshot_diff.example.py) |
| `batch_import` | 历史一次性导出包 | 不读写 `capture_cursor.json`，纯靠 `entry_id` 幂等；**`tick` 显式拒绝调度**（仅由 `capture.cli run` 手动运行） | [`adapter_batch_import.example.py`](../../templates/diy/adapter_batch_import.example.py) |
| `summary_pointer` | 客观指标日汇总或外部大文件/音视频指针 | 仅存精炼文字摘要 + `origin` 指针（`media://` 或文件 URI）；支持 `tick` 与 `run` | [`adapter_summary_pointer.example.py`](../../templates/diy/adapter_summary_pointer.example.py) |

---

## 6. 契约自检流程（`capture.cli check-adapter`）

任何新写的适配器或 `local:<slug>` 外挂接入真实主库前，务必先跑隔离沙盒自检：

```bash
python3 -m lever_secondbrain.capture.cli check-adapter local:my_health --sample ./sample_data --json
```

`check-adapter` 会在独立临时目录拷贝空 `templates/vault/` 骨架（绝不触碰真实 `vault/`），自动完成 4 项契约验证：

1. **`format_and_validation`**：样例零错误解析并写入，产出文件 100% 通过 `validator.validate_memory_dir()`。
2. **`idempotency`**：对同一份样例二次复跑严格幂等（`written == 0` 且条目总数不变）。
3. **`privacy_and_stop_marker`**：确认适配器输出不含结构化 `ai-stop` 泄露，且在沙盒内构造 `ai-stop` 与受保护目录（`受保护资料/`）探针验证 `lever_secondbrain.query.reader` 与 FTS5 均 0 泄露。
4. **`metadata_and_timestamps`**：逐条校验产出均含带时区 ISO-8601 `ts`、合法 `role`、单行干净元数据注释，并经 `reader.get_by_coordinate()` 精确回读一致。

退出码：`0` 表示 `PASS`，`1` 表示 `FAIL`。

---

## 7. 四条不可突破的红线

无论人类手写还是让外部 AI Agent 代写适配器，以下 4 条底线不可妥协：

1. **严禁绕过 `lever_secondbrain.capture.writer` 单一写入插座**：绝不手工或直接写/改 `01-memory/` 下的 Markdown 文件；一律经 `writer.append_entry` / `append_entries`（或 CLI `append` / `ingest-jsonl` / `run`）落盘。
2. **必须产出稳定幂等的 `entry_id`**：重复运行同一输入绝不能制造重复条目。
3. **必须接入 `lever_secondbrain.runtime.privacy` 隐私护栏**：严格遵守 `is_protected_path()` 与 `has_stop_marker()`，绝不吞入受保护目录或 `ai-stop` 内容，绝不打印或落盘密钥/PII。
4. **`stream` 类适配器必须接入 `lever_secondbrain.capture.noise`**：使用 `is_injected_user_noise()` 过滤宿主注入噪音外壳，同时严防误杀人类正常讨论。

---

## 8. 外部卫星仓命名规范与 `AGPL-3.0` 协议边界

- **二八分层 + 母舰卫星制**：头部主力宿主适配器保留在官方主仓；长尾外围或冷门工具适配器不收进主仓代码，推荐发布在独立外部卫星仓（统一命名 `secondbrain-adapter-<tool>`），通过 `lever_secondbrain.capture.cli check-adapter` 契约自检后可提交目录链接。
- **给 DIY 开发者的 `AGPL-3.0` 边界大白话说明**：
  1. 个人本地自用、魔改且不对外分发或提供网络服务，**零任何开源义务**。
  2. `sb-mem-v2` 纯文本格式、CLI（`append` / `ingest-jsonl`）与 MCP 协议本身完全开放，通过这些独立进程与协议边界对接的外部工具属于独立程序，不受源码传染限制。

---

## 关联文档

- [`INTERFACES.md`](INTERFACES.md)：核心管线、CLI 与 MCP 契约总表。
- [`USER_MANUAL.md`](USER_MANUAL.md)：随开发同步维护的用户使用与维护手册。
- [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md)：采集层详细设计与全部内置平台协议说明。
- [`../../templates/diy/README.md`](../../templates/diy/README.md)：可运行 DIY 脚手架目录。
