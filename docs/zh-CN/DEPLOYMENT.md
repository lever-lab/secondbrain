[English](../DEPLOYMENT.md) | 简体中文

# SecondBrain 部署与换机迁移指南

三种模式运行**同一套代码、同一套格式与协议**，区别只在于唯一主库放在哪里、是否接入边缘机。默认是模式 A，零网络依赖。

前置：Python 3.9+（Python 3.11+ 使用标准库 `tomllib`，Python 3.9/3.10 自动使用内置标准库回退解析器），无需安装任何第三方包。

## 连接配置（所有模式通用，高解耦）

连接信息只放在一个本地文件或环境变量里，换电脑、换主库都不改代码。优先级：**命令行参数 > 环境变量 > `.runtime/hub.toml` > 默认值**。

```bash
cp templates/runtime/hub.example.toml .runtime/hub.toml   # .runtime/ 已被 Git 忽略
```

```toml
[hub]
hub_url = "https://hub.example.invalid"   # 主库 API 地址（必须走加密通道）
read_token = "<read-token>"              # 只读查询令牌
ingest_token = "<ingest-token>"          # 写入令牌，与只读令牌分开
machine_id = "edge-example"              # 本机标识
```

对应环境变量：`SECONDBRAIN_HUB_URL`、`SECONDBRAIN_READ_TOKEN`、`SECONDBRAIN_INGEST_TOKEN`、`SECONDBRAIN_MACHINE_ID`。

## 中文私有库布局（可选）

开源默认模板 `templates/vault/` 使用英文目录名（`00-principles/`、`01-memory/dialogue/` 等）。如果私有 `vault/` 使用中文目录（`00-原则层/`、`01-记忆层/对话/` 等），复制中文布局配置到本地运行态即可，无需改代码：

```bash
cp templates/paths.zh-CN.toml .runtime/paths.local.toml   # .runtime/ 已被 Git 忽略
```

存在 `.runtime/paths.local.toml` 时，它会覆盖 `lever_secondbrain/paths.toml` 中的对应路径与数据流目录。

## 模式 A（单机默认）

```bash
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
cp -R templates/vault vault
python3 -m lever_secondbrain.capture.cli run codex --src <导出目录> --dry-run   # 预览
python3 -m lever_secondbrain.capture.cli run codex --src <导出目录>            # 本机入库
python3 -m lever_secondbrain.query.cli session <session_id>                  # 本机查询
python3 -m unittest discover -s lever_secondbrain/tests && python3 lever_secondbrain/tests/check_boundaries.py
```

不需要任何网络配置、常驻服务或令牌。

## 后台作业、并发上限与可续跑机制

批量作业（`lever_secondbrain.knowledge.cli extract`、`lever_secondbrain.safeguards.cli audit`、`lever_secondbrain.state.cli sync-hindsight`）遵循同一套容错契约：

- **并发上限**：作业均接受 `--workers N`。默认 `1`，硬上限 `2`；原因是上游模型池与本地 Hindsight 服务是共享吞吐瓶颈，超过 `2` 会直接拒绝并说明原因。
- **检查点与重试**：按批次或分块的检查点保存在 `.runtime/state/`：
  - 提炼批次：`.runtime/state/cognition_extract_cursor.json`；
  - 防呆审计分块：`.runtime/state/safeguards_audit_cursor.json`；
  - Hindsight 分块：`.runtime/state/hindsight_cursor.json`。
  HTTP 429/5xx 与传输错误按指数退避重试并遵守 `Retry-After`；重试耗尽后命令以非零退出，游标停留在最后一次成功的检查点，重跑即可续上。
- **Hindsight 哈希游标**：`hindsight_cursor.json` 保存实际发送内容的逐块 sha256 以及顶层 `chunk_chars`。追加与局部修改只发送新增/哈希变化的块（`document_id` 仍为块序号，`update_mode=replace`）。文件缩短时通过 `DELETE /v1/default/banks/{bank}/documents/{document_id}` 删除尾部文档；端点不可用或请求失败时把文档 ID 记入 `pending_cleanup` 并在后续运行重试。旧 size/mtime 游标保守迁移：未变化且已完整同步的文件只在本地补齐哈希、不重发（`filled_hashes_no_send`）；未变化但只同步了前缀的文件从前缀续跑（`prefix_resume`）；已变化的旧文件按旧逻辑从第 0 块重置并转为哈希游标（`legacy_changed_reset_prefix`）。未传 `--chunk-chars` 时沿用游标记录的分块大小；旧游标无记录时，仅当唯一候选大小能对上全部未变化文件的 `chunks_total` 才推断并沿用，否则报告标记 `chunk_chars_mismatch`，真实同步非零退出且不发送（dry-run 只报告）。显式 `--chunk-chars` 始终被尊重，与游标不同时报告 `chunk_chars_changed`；同步成功后把实际值写回游标。
- **作业台账与告警**：`python3 -m lever_secondbrain.runtime.jobs status` 读取 `.runtime/state/jobs_status.json`。状态只允许 `idle`、`running`、`ok`、`degraded`、`failed`。失败项隔离在 `failed_items`（死信视图）。仅 `failed` 或连续两次 `degraded` 才产生本地告警字段；告警只写字段与日志，不发送任何消息。
- **幂等调度**：`scripts/run_locked_job.sh <task> -- <command...>` 用 `.runtime/locks/<task>.lock` 上的独占非阻塞 `flock` 包装作业，并检测死进程遗留的旧锁元数据。仓库只提供模板 `templates/launchd/com.example.secondbrain-job.plist`，需要定时调度时请替换 `__PLACEHOLDER__` 后在本地安装。
- **近期窗口闸门**：知识提炼与防呆审计把跨度 7 天及以下且结束日不早于昨天的窗口视为最近一周（周一主作业的 `--end <昨天> --days 7` 窗口可直接通过）。结束日早于昨天或跨度超过 7 天的显式窗口一律需要 `--full-backfill`；默认窗口（不传旧显式窗口）保持不变。

## 安全拉取更新与隔离沙盒实测

如果你将独立开发仓与线上运行态仓库物理隔离，建议把代码更新与运行配置启用解耦，并用以下两个通用脚本执行：

- **隔离沙盒实测（`scripts/smoke_sandbox.sh`）**：在一次性临时目录中完整跑通「首次采集 → 二次游标跳过 → `--no-cursor` 幂等重扫 → `validate_memory_dir` 校验 → 坐标逐字抽查 → FTS5 入库计数」，全程零写入线上 `vault/`，结束自动清理临时目录：
  ```bash
  scripts/smoke_sandbox.sh --adapter agy --src <真实或测试源目录> --tmp-parent <临时父目录> [--paths-local .runtime/paths.local.toml]
  ```
- **持锁快进更新（`scripts/deploy_pull.sh`）**：默认只读 `--plan`（检查工作区干净、分支匹配与快进前提，输出待合入提交与变更统计）；确认后加 `--apply` 持有 `.runtime/capture_tick.lock` 执行 `git pull --ff-only`（避免与定时 tick 撞车）并自动跑适配器注册、作业状态、边界检查与全量单测；附带 `--auto-rollback` 可在验收失败时自动把代码回滚到更新前提交（绝不触碰被忽略的 `vault/` 与 `.runtime/`）：
  ```bash
  scripts/deploy_pull.sh --repo <线上仓路径> --plan
  scripts/deploy_pull.sh --repo <线上仓路径> --apply --auto-rollback
  ```
- **三条受控调度闭环与一键体检**：`scripts/capture_tick.sh` 在写入新条目后自动增量刷新 FTS5 并按大小轮转日志；仓库内置的 `scripts/jobs/{nightly,weekly,monthly}.sh` 统一经 `scripts/run_locked_job.sh` 记入 `.runtime/state/jobs_status.json`；随时可用 `python3 -m lever_secondbrain.runtime.health [--json]` 一屏只读查看全局健康状态。

## 两层定时闭环总表

仅部署**第一层（必装确定性底座）**即可获得零框架绑定的实时采集、零滞后 FTS5 检索、夜间摘要/防呆/加密冷备与每周认知提炼；按需叠加**第二层（可选强模型自进化层）**，即可补齐脚本无法替代的半月自我观察与能力画像复盘，且全程对 `vault/` 只读、所有变更经本人确认后再落盘。

### 第一层 · 必装确定性底座层（仓库内置，零框架绑定）

| 闭环 | 建议频次 | 入口脚本 | 实际执行链路与产出 | 锁、台账与体检 |
| --- | --- | --- | --- | --- |
| 准实时采集与 FTS5 刷新 | 每 2 分钟（`StartInterval=120` 或 `*/2 * * * *`） | `python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run/--apply`（内置跨平台一键调度器）或 `scripts/capture_tick.sh` | 执行 `lever_secondbrain.capture.cli tick --with-index` 扫描 `.runtime/capture_sources.toml`（同步更新分源断流探针）；当 `written > 0` 或 `fts5.sqlite` 缺失时自动增量刷新 FTS5；`--install-scheduler` 自动配置 macOS `launchd` / Linux 标记 `crontab` 区块 / Windows 无黑框 `pythonw.exe` 计划任务（随时可 `--uninstall-scheduler --apply` 干净卸载）。 | `.runtime/capture_tick.lock`、`.runtime/state/capture_sources_status.json` |
| 夜间收口闭环 | 每日低峰（如 `23:50`，`50 23 * * *`） | `scripts/jobs/nightly.sh` | 统一经 `scripts/run_locked_job.sh` 串行八步：`lever_secondbrain.knowledge.cli capture-scan` → `lever_secondbrain.views.cli build`（可设 `SB_SKIP_VIEWS=1` 跳过）→ `lever_secondbrain.safeguards.cli daily-review`（退出码 `3` 正常提醒不触发调度失败）→ `lever_secondbrain.safeguards.cli promote-scan` → `lever_secondbrain.state.cli index` → `lever_secondbrain.recall.cli index`（`upper-index`）→ 条件执行 `lever_secondbrain.safeguards.cli integrity checkpoint --json`（`integrity-check`，存在 `.runtime/state/memory_integrity.json` 时运行）→ 条件执行 `lever_secondbrain.backup.cli run --json`（存在 `.runtime/backup.toml` 且未设 `SB_SKIP_BACKUP=1` 时运行）。 | `.runtime/state/jobs_status.json`、`scheduled_nightly.log` |
| 每周个人认知提炼 | 每周一（如 `00:10`，`10 0 * * 1`） | `scripts/jobs/weekly.sh` | 经 `run_locked_job.sh` 直读 `01-memory/` 执行 `lever_secondbrain.knowledge.cli extract --end <昨天> --days 7`（`executor = "api"`），仅处理刚结束的完整自然周；也可改走宿主订阅模式 `prepare` → MAP/REDUCE → `apply`（`executor = "agent-hosted"`，见 [`INTERFACES.md`](INTERFACES.md) 与 [`../../skills/cognition-extract/SKILL.md`](../../skills/cognition-extract/SKILL.md)）。 | `.runtime/state/jobs_status.json`、`scheduled_weekly.log` |
| 每月防呆、大事记与资产巡检 | 每月 1 日（如 `09:00`，`0 9 1 * *`） | `scripts/jobs/monthly.sh` | 统一经 `run_locked_job.sh` 串行四步：默认 dry-run 的 `lever_secondbrain.safeguards.cli monthly-audit`（退出码 `3` 仅记入日志不报错）→ `lever_secondbrain.views.cli rollup-milestones --json` → `lever_secondbrain.assets.cli check --json`（`assets-audit`，退出码 `3` 仅记入日志不报错）→ `lever_secondbrain.media.cli check --scan-memory --json`（`media-audit`，退出码 `3` 仅记入日志不报错）。 | `.runtime/state/jobs_status.json`、`scheduled_monthly.log` |

- macOS 可参考 `templates/launchd/` 模板装配 `launchd`（Linux 可将同一组脚本直接接入 `cron` 或 `systemd` timer）。
- 随时执行 `python3 -m lever_secondbrain.runtime.health [--json]` 一键只读核对仓库状态、采集新鲜度、分源探针、FTS5 滞后、作业台账告警、备份状态与死锁检测。

### 第二层 · 可选强模型自进化层（框架无关）

- **定位**：承接固定脚本看不见的跨周自我观察、能力画像变化与重复摩擦模式提炼，只出建议、不静默改库。
- **建议频次**：按本地时区每月 1 日与 15 日 `20:00` 触发（标准 Cron：`0 20 1,15 * *`）。
- **可挂接载体（任选）**：Antigravity Automations、Claude Code / Codex 定时任务，或任何支持在仓库根目录执行只读命令的强 Agent 调度器。
- **最小只读权限边界**：
  - **允许只读文件**：`vault/00-principles/`（顶层原则与 `sub-principles/INDEX.md`）、`vault/02-spaces/state/`（实时偏好、热记忆卡、事件总检索表）、`vault/02-spaces/cognition/`（正式认知页与待验假设池）、`vault/02-spaces/safeguards/`（防呆台账、活清单与晋升候选队列）。
  - **允许只读命令 / MCP**：`python3 -m lever_secondbrain.runtime.health --json --recent-reads 10`、`python3 -m lever_secondbrain.recall.cli brief|recall|preflight|trace|manifest`（或只读 MCP 工具 `sb_brief`/`sb_recall`/`sb_preflight`/`sb_trace`）、`python3 -m lever_secondbrain.safeguards.cli status`、`python3 -m lever_secondbrain.query.cli sessions --date <YYYY-MM-DD>`、`python3 -m lever_secondbrain.state.cli query "<主题>" --context 1`（核对证据时按坐标精准回查 `01-memory/`）。
  - **硬禁区**：严禁写入或修改 `vault/`、`00-principles/`、`.runtime/` 或任何受控代码；严禁遍历用户排除的受保护目录；严禁读取或输出任何密钥凭据。
- **半月自我观察与能力画像复盘通用 Prompt 模板（脱敏可直接使用）**：

```text
你正在本地 SecondBrain 仓库根目录执行一次严格只读的「半月自我观察与能力画像复盘」。

只读边界：
- 仅可读取 `vault/00-principles/`、`vault/02-spaces/{state,cognition,safeguards}/` 以及确定性只读 CLI（`lever_secondbrain.runtime.health --json`、`lever_secondbrain.safeguards.cli status`、`lever_secondbrain.query.cli sessions`、`lever_secondbrain.state.cli query` / `lever_secondbrain.query.cli get`）。
- 严禁修改任何文件，严禁扫描受保护目录，严禁读取密钥与凭据。

实证与静默规则：
- 严格执行 0..N 实证准则：只输出有本期真实 `01-memory` 坐标或真实命令输出支撑的结论，绝不凑数。
- 若本期有效样本不足，或未出现可核验的变化与重复摩擦，直接输出一行静默跳过说明即可结束。

输出结构（简洁可审阅）：
1. 系统健康与防呆脉搏（引用真实 CLI 输出）。
2. 本期重心变化、能力演进与高频决策模式（附精确 `01-memory` 坐标）。
3. 重复出现的工程/协作摩擦与下压建议（`架构 → 脚本/测试 → 技能`），以及值得人工审阅的晋升候选。
4. 拟议改动清单：仅以可审阅建议形式呈现，未经用户明确确认前绝不落盘任何修改。
```

## 模式 B（推荐：多机多地）

唯一主库放在本地 24 小时常开主机；其他电脑作为边缘机接入。**单写者不变量**：全网只有主库唯一写入 `vault/`（经主库本地 `writer.py`、`validator.py`、`knowledge/store.py` 与 `state/prefs.py`），边缘机严禁双向同步 `vault/`。

**单主库多模式解耦并存**：模式 A（本机）、模式 B1（局域网 / 私有组网直连）、模式 B2a（自建公网隧道 / SSH 跳板）与模式 B2b（自建公网 HTTPS 443 中继）全部指向**同一唯一主库**，不同边缘机可同时混用且互不干扰。同一主库 HTTP 服务（`lever_secondbrain.query.server`）同时承载原生无状态 **MCP Streamable HTTP（`POST /mcp`）** 与既有 `/v1/*`（供 stdio `lever_secondbrain.mcp.server --remote` 与远程 CLI 调用），零重复业务逻辑。**严禁把明文 HTTP 端口直接暴露到公网**，也不依赖第三方内网穿透服务。

### 各模式安全边界与前置依赖对比

| 模式 / 接入形态 | 网络路径 | 边缘机前置依赖 | MCP / 召回通道 | 安全边界与写权限 |
| --- | --- | --- | --- | --- |
| **模式 A · 单机本地** | 纯本机（零网络） | 本地 `vault/` + Python 3.9+ | 本机 stdio `lever_secondbrain.mcp.server` 或 `lever_secondbrain.recall.cli` | 纯本地访问，零网络暴露面 |
| **模式 B1 · 局域网 / 私有组网直连** | 家庭/办公局域网、自建 WireGuard 或 Headscale | SSH 客户端 + 密钥认证（`BatchMode=yes`）；无需本地 `vault/` 或 HTTP 服务 | **MCP-over-SSH**（`"mcp_over_ssh"`）：`ssh <hub-ssh-alias> python3 -m lever_secondbrain.mcp.server --root <HUB_REPO>` | SSH / WireGuard 加密通道；边缘采集走主库 SSH/rsync 拉取或本地 Outbox |
| **模式 B2a · 自建公网隧道 / 跳板机** | 自有公网 VPS 承载 WireGuard 中继或 SSH 跳板（`ProxyJump` / `-L`） | SSH / WireGuard 客户端；无需本地 `vault/` | 经跳板机的 **MCP-over-SSH**，或本地 SSH 端口转发（`http://127.0.0.1:8765`） | 端到端加密隧道；适合允许 SSH / UDP 隧道出网的跨网环境 |
| **模式 B2b · 原生 Remote MCP（`POST /mcp`）** | 自有公网 VPS 终结 TLS 443（`Caddy` / `Nginx`），经 `frp` / WireGuard / SSH 反代至主库 `127.0.0.1:8765` | **零 Python、零克隆仓库、零 VPN**（仅需宿主支持 Streamable HTTP MCP） | **`POST https://hub.example.invalid/mcp`**（`"mcp_streamable_http_readonly"` / `"mcp_streamable_http_readwrite"`） | TLS 443 + 拒跨站 `Origin`（`403`）+ Bearer `read_token`（`401`）；默认只读；写 `sb_capture` 须同时满足 `--enable-ingest` 与 `X-SecondBrain-Ingest-Token` |
| **模式 B2b · stdio HTTPS 代理（`--remote`）** | 同上自建 TLS 443 反代至主库 `127.0.0.1:8765` | 边缘机 Python 3.9+ 与代码仓；无需本地 `vault/` 或 VPN | **`lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid`**（`"mcp_remote_https"`） | 同上 TLS 443 + 双令牌隔离（`/v1/brief|recall|preflight|trace` + 可选 `/v1/capture`）；供仅支持 stdio MCP 的宿主回退 |

### 模式 B 安全红线

- **只绑本机回环 + 强制加密通道**：`lever_secondbrain.query.server` 默认仅监听 `127.0.0.1`，由 TLS 反代 / SSH / WireGuard 提供传输加密。`lever_secondbrain.mcp.server --remote` 默认拒绝访问任何非 loopback 主机的明文 `http://`（仅在受控私有 WireGuard 内网下可显式传 `--allow-insecure-http` 或设 `SECONDBRAIN_ALLOW_INSECURE_HTTP=1`）。
- **默认只读 + 双令牌硬隔离**：`--enable-ingest` 默认关闭 —— `POST /v1/ingest` 与 `POST /v1/capture` 一律返回 `405 read_only`，而 `POST /mcp` 仍可正常以**只读模式**服务 4 个只读工具（调用 `sb_capture` 时统一返回脱敏 MCP `isError: true`）。开启 `--enable-ingest` 后 `ingest_token` 必须与 `read_token` 不同：`/v1/capture` 要求 `Authorization: Bearer <ingest_token>`，`/mcp` 必须**同时**携带 `Authorization: Bearer <read_token>` 与 `X-SecondBrain-Ingest-Token: <ingest_token>` 才放行 `sb_capture`。只读边缘机不配置 `ingest_token`。
- **`/mcp` DNS Rebinding 与方法护栏**：凡带非空 `Origin` 头的 `/mcp` 请求一律直接返回 `403 forbidden_origin`；`GET` / `DELETE` / `PUT` / `PATCH` 访问 `/mcp` 返回 `405` + `Allow: POST`；响应头强制 `Cache-Control: no-store`，且 `sb_capture` 返回路径自动相对化，不暴露主库绝对路径。
- **仅限双向门快通道**：远端 `/v1/capture` 与 `/mcp` `sb_capture` 仅开放 `kind="thought"` 与 `kind="pref"`，绝不经 HTTP 暴露 `00-原则层/` 或任何单向门治理写操作。

### B1. 模式 B1 —— 局域网 / 私有组网直连（MCP-over-SSH）

只要边缘机能经 SSH（仅密钥免密 + `BatchMode=yes`）连上主库，MCP 召回无需额外常驻 HTTP 服务：

1. 将 [`../../templates/plugins/host-mcp-examples.json`](../../templates/plugins/host-mcp-examples.json) 中的 `"mcp_over_ssh"` 块复制到边缘宿主配置（Windows WorkBuddy 将 `command` 设为 `C:\Windows\System32\OpenSSH\ssh.exe` 或 `ssh`，保留 `"type": "stdio"`）。
2. 在 `~/.ssh/config` 中把 `<hub-ssh-alias>` 指向主库的局域网、WireGuard 地址，或配 `ProxyJump` 走自建公网跳板机（模式 B2a）。
3. 边缘机日志采集既可由主库定时经 SSH/rsync 拉取到 `.runtime/incoming/<machine_id>/` 后执行 `python3 -m lever_secondbrain.capture.sync ingest`，也可开启下方主库 HTTP API 走 `--sink remote`。

### B2. 模式 B2 —— 主库 HTTP API + 自建 HTTPS 443 中继（`POST /mcp` 与 `MCP --remote` 共存）

唯一主库服务只监听 `127.0.0.1`，同一进程同时提供 `/v1/*` 与无状态 `POST /mcp`：

```bash
# 只读（默认）：POST /mcp 正常提供 4 个只读工具并硬拦截 sb_capture；
# POST /v1/ingest 与 POST /v1/capture 一律返回 405 read_only
SECONDBRAIN_READ_TOKEN=<read-token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765

# 只读 + 可选远程采集与快通道写入：写入令牌必须与只读令牌不同
SECONDBRAIN_READ_TOKEN=<read-token> SECONDBRAIN_INGEST_TOKEN=<ingest-token> \
  python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765 --enable-ingest
```

也可用 `--token-file` / `--ingest-token-file` 从文件读取令牌。

开源最小化中继配置模板位于 `templates/relay/`（反代仅放行 `/mcp`、`/v1/*` 与 `/health`，其余路径一律返回 `404`）：

- 公网中继机 `frps`（仅绑回环 `127.0.0.1:18765`，不裸露代理端口）：[`../../templates/relay/frps.example.toml`](../../templates/relay/frps.example.toml)
- 唯一主库 `frpc`（将主库 `127.0.0.1:8765` 隧道映射至中继回环 `127.0.0.1:18765`）：[`../../templates/relay/frpc.example.toml`](../../templates/relay/frpc.example.toml)
- Caddy v2 TLS 443 反代样例：[`../../templates/relay/Caddyfile.example`](../../templates/relay/Caddyfile.example)
- Nginx TLS 443 反代样例（含基础限速与请求体上限）：[`../../templates/relay/nginx-secondbrain.example.conf`](../../templates/relay/nginx-secondbrain.example.conf)

```bash
# 模式 B2a · SSH 隧道示例（边缘机将本地 8765 转到主库 127.0.0.1:8765）
ssh -N -L 8765:127.0.0.1:8765 <user>@<relay-host>
# 边缘机 hub_url = "http://127.0.0.1:8765"（流量在 SSH 内加密，loopback 无需 --allow-insecure-http）

# 模式 B2b · 方式 1（首选）：原生 Remote MCP（零 Python、零克隆仓库、零 VPN）
# 直接把 templates/plugins/host-mcp-examples.json 中的 "mcp_streamable_http_readonly"
# （或受信任边缘机用的 "mcp_streamable_http_readwrite"）粘贴到宿主配置，指向 https://hub.example.invalid/mcp

# 模式 B2b · 方式 2（仅支持 stdio MCP 宿主回退）：纯标准库 stdio MCP 代理（"mcp_remote_https"）
python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller workbuddy
```

### B3. 边缘机配置

- **原生 `POST /mcp` 边缘机**：直接把 [`../../templates/plugins/host-mcp-examples.json`](../../templates/plugins/host-mcp-examples.json) 中的 `"mcp_streamable_http_readonly"` 复制到宿主 MCP 配置即可（无需安装 Python、无需克隆仓库、无需 `.runtime/`）。仅在允许快通道 `sb_capture` 的受信任边缘机上改用 `"mcp_streamable_http_readwrite"` 并填写独立 `X-SecondBrain-Ingest-Token`。
- **CLI / `--remote` stdio 边缘机**：按上文复制并填写 `.runtime/hub.toml`（或在宿主 MCP `env` 中注入 `SECONDBRAIN_HUB_URL` / `SECONDBRAIN_READ_TOKEN`）。只读查询的边缘机不要配置 `ingest_token`。运行 `lever_secondbrain.mcp.server --remote` 的边缘机无需本地 `vault/` 或 `.runtime/` 目录。

### B4. 边缘机采集

```bash
# 直接投递到主库；主库不可达时自动落入本地 outbox，零丢失
python3 -m lever_secondbrain.capture.cli run codex --src <导出目录> --sink remote

# 网络恢复后，把 outbox 中积压的包推送到主库；成功的文件移到 outbox/_flushed/
python3 -m lever_secondbrain.capture.sync flush --dry-run
python3 -m lever_secondbrain.capture.sync flush

# 也可以始终先落 outbox，再由文件同步工具送到主库 incoming/<machine_id>/，主库执行：
python3 -m lever_secondbrain.capture.cli run codex --src <导出目录> --sink outbox
python3 -m lever_secondbrain.capture.sync ingest
```

远程写入只把批次落到主库 `.runtime/incoming/<machine_id>/`，随后仍由主库唯一的 `writer.py` 幂等写入并经 `validator.py` 校验。

### B5. 边缘机查询与远端 MCP 召回（任选其一）

```bash
# 方式 1（支持 Streamable HTTP 宿主首选）：零 Python 原生 Remote MCP（https://hub.example.invalid/mcp）
# 配置见 templates/plugins/host-mcp-examples.json 中的 "mcp_streamable_http_readonly" / "mcp_streamable_http_readwrite"

# 方式 2（局域网/私有组网或仅支持 stdio 宿主）：经 MCP-over-SSH（B1/B2a）或 --remote HTTPS 代理（B2b）
python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller edge

# 方式 3：远程只读查询 CLI（使用 hub_url 与 read_token）
python3 -m lever_secondbrain.query.cli --remote https://hub.example.invalid session <session_id>
python3 -m lever_secondbrain.query.cli search "<关键词>"      # 配置了 hub_url 时自动走远程；--local 强制本地

# 方式 4：Syncthing 只读镜像：主库 vault/ 设为 Send Only，边缘机设为 Receive Only，然后本地查询
python3 -m lever_secondbrain.query.cli --local session <session_id>
```

### B6. 零迁移模式切换指南

所有模式共享同一份 `vault/`、`lever_secondbrain.recall.service` 与 5 个语义原语（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`），跨模式切换**零数据迁移、零改代码**：

- **模式 A → 模式 B1（局域网 / WireGuard）**：主库不动；在边缘机配置 `"mcp_over_ssh"` 指向 `<hub-ssh-alias>` 即可。
- **模式 B1 → 模式 B2b（公网 HTTPS 443 中继）**：在主库本机回环启动 `lever_secondbrain.query.server`，按 `templates/relay/` 装配 `frp` / WireGuard + `Caddy` / `Nginx`，边缘机切换为 `"mcp_streamable_http_readonly"`（仅支持 stdio 的宿主切换为 `"mcp_remote_https"`）；既有 B1 SSH 边缘机同时继续工作、互不冲突。
- **模式 B2b → 模式 B1 / 模式 A（撤回中继）**：停用 `frpc` / 公网反代并把边缘机配置切回 `"mcp_over_ssh"` 或本机 stdio MCP，主库 `vault/` 与索引文件零改动。

## 模式 C（兜底次选，不推荐）

仅当没有 24 小时常开的本地电脑、又必须多端访问时，才把主库部署到自租私有云主机。部署步骤与模式 B 的主库完全相同（同构）。注意：记忆数据会存放在云盘上，需自行评估隐私边界；并考虑长期续租成本。优先推荐模式 A 或 B。

## 换电脑 / 主库搬家（3 步）

### 更换采集机（边缘机）

1. 在新电脑 clone 仓库。
2. 复制 `templates/runtime/hub.example.toml` 为 `.runtime/hub.toml`，填入同一个 `hub_url`、令牌和新的 `machine_id`。
3. 运行 `python3 -m lever_secondbrain.query.cli sessions` 确认能读到主库；之后照常 `--sink remote` 采集。旧边缘机如有未 flush 的 outbox，先在旧机执行 `sync flush`。

### 把唯一主库从旧机迁到新机

1. 旧主库停止写入与 API 服务，完整复制旧主库的 `vault/` 到新主库同一位置（建议同时复制 `.runtime/` 中尚未处理的 `incoming/`、`outbox/`）。
2. 在新主库按 B1 启动 API（只读或 `--enable-ingest`），并接好加密转发。
3. 各边缘机只改 `.runtime/hub.toml` 里的 `hub_url`（以及转发地址），无需改代码。然后用 `python3 -m lever_secondbrain.query.cli sessions` 抽查数据一致。
