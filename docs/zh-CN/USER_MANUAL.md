[English](../USER_MANUAL.md) | 简体中文

# SecondBrain 用户使用与维护手册

> **活手册定位**：本手册随开发进度实时演进，绝不留到开源前事后补写。凡新增或变更用户可见 CLI、Agent 触发协议、宿主读写边界或日常维护流程，必须在同一提交同步更新本文件与英文版 [`docs/USER_MANUAL.md`](../USER_MANUAL.md)。

本手册聚焦四件事：
1. 如何让各端 AI Agent 自动、稳定、可观测地读取第二大脑。
2. 如何让主机 / 管家 Agent 在安全护栏内执行日常巡检与受控维护写入。
3. 如何按固定维护页节奏保持系统长期健康，并落实随开发同步更新手册的工程纪律。
4. 按实际痛点与场景，逐步解锁内核已落地的 Day-2 进阶能力与实战玩法。

---

## 第 1 部分 · 让各端 Agent 自动、稳定读取第二大脑

### 1.1 四层补偿机制（1 句路标规则 + 完整插件包 + 纯标准库 MCP + SessionStart 钩子）

按需技能（`skills/secondbrain/` 与 `skills/secondbrain-memory/`）只有在 Agent 已经意识到要查第二大脑时才会被加载。为了让各端 Agent 自动、稳定且零臃肿地接入，不再往常驻全局规则塞入硬编码的私人采集流清单或 4 态角标，而是由四层正交机制协同兜底：

1. **第一层 · 1 句永不改的宿主路标规则（常驻必读）**：在各宿主客户端的全局规则文件粘贴 [`templates/plugins/signpost-rule.zh-CN.md`](../../templates/plugins/signpost-rule.zh-CN.md) 中的 1 句抽象指针；绝不硬编码具体私人采集流，也不要求在常驻规则输出前台 4 态角标。
2. **第二层 · 零依赖完整插件包与无损 MCP 安装器（`templates/plugins/`、`lever_secondbrain.runtime.init`）**：将 `skills/` + MCP Server 配置 + `SessionStart` 钩子打包成一个一键开关单元（`templates/plugins/agy-secondbrain/` 供插件宿主使用，`templates/plugins/host-mcp-examples.json` 覆盖 DSH / Codex / Claude Code / Cursor / WorkBuddy / Qwen Code），也可直接运行 `python3 -m lever_secondbrain.runtime.init --install-mcp <host> --dry-run|--apply` 先落 `.bak` 备份再无损合并进任意宿主配置。
3. **第三层 · 纯标准库 stdio MCP Server（`lever_secondbrain.mcp.server`）**：零外部 Python 依赖，支持 `2025-03-26` / `2024-11-05` 双协议版本协商，经 JSON-RPC 2.0 stdio 一跳直出 5 个统一语义原语（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`）；不支持 MCP 的宿主无缝回退 `python3 -m lever_secondbrain.recall.cli`（或 `pip install lever-secondbrain` / `pipx install lever-secondbrain` 后的 `secondbrain recall` / `secondbrain-recall`）与受控快通道 CLI。
4. **第四层 · 极轻只读 `SessionStart` 钩子（`lever_secondbrain.runtime.hook` / `secondbrain hook` / `scripts/hook_session_start.py`）**：新对话启动时仅注入严格 3 项白名单（动态能力一行目录 + `live-brief` + `pinned-brief`，支持 `--format plain|json|agy`），严格零写盘；若 `--require-mount`、仓库根或 `vault/` 缺失/不可读（含 `0555` 只读目录），静默返回空输出与退出码 `0`，绝不阻断任何新对话。

> **统一 `secondbrain` 命令与工作区根目录解析（`CWD` / `--root` / `SECONDBRAIN_ROOT`）**：
> 通过 `pip install lever-secondbrain` 或 `pipx install lever-secondbrain` 安装后，下文所有 `python3 -m lever_secondbrain.<模块>` 均可用简洁的统一总命令 `secondbrain <子命令>` 替代（`secondbrain init`、`secondbrain health`、`secondbrain capture`、`secondbrain recall`、`secondbrain mcp`、`secondbrain state`、`secondbrain views`、`secondbrain knowledge`、`secondbrain safeguards`、`secondbrain backup`、`secondbrain hook` 等），并保留 5 个直接快捷命令（`secondbrain-init`、`secondbrain-mcp`、`secondbrain-health`、`secondbrain-capture`、`secondbrain-recall`）。在 wheel/`pipx` 安装态下，默认操作**当前工作目录（`CWD`）**（绝不写入 `site-packages/`）；也可随时用 `--root PATH`（子命令前后均可）、`SECONDBRAIN_ROOT` 或 `SB_REPO_ROOT` 指定个人库根目录。

#### 可直接复制粘贴的 1 句宿主路标规则模板

真源见 [`templates/plugins/signpost-rule.zh-CN.md`](../../templates/plugins/signpost-rule.zh-CN.md)，将 `<SECONDBRAIN_REPO>` 替换为本机现行生产库路径：

```markdown
- **第二大脑路标**：凡涉及本人过往对话、备忘与笔记、历史决定、实时偏好、进行中项目或已沉淀个人记录的问题，优先调用已接入的 SecondBrain MCP 工具（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`；无 MCP 宿主在 `<SECONDBRAIN_REPO>` 下回退 `python3 -m lever_secondbrain.recall.cli`），不要跳过第二大脑直接翻原生客户端或本地目录；仅纯通用知识问答不查。
```

#### 插件包与多端 MCP 校验命令

```bash
# 1. 预览并无损合并宿主 MCP 配置（100% 保留原有其他 MCP，自动落 .bak 备份）
#    把 codex 替换为实际宿主：claude_code | codex | agy | dsh | workbuddy | qwen | cursor
python3 -m lever_secondbrain.runtime.init --install-mcp codex --dry-run
python3 -m lever_secondbrain.runtime.init --install-mcp codex --apply

# 2. 或查看零依赖插件与多宿主 MCP 模板手动接入
ls templates/plugins/agy-secondbrain/ templates/plugins/host-mcp-examples.json

# 3. 直接验证只读 SessionStart 钩子输出（原生 AGY 插件用 --format agy；Claude Code/通用宿主用 --format json）
python3 -m lever_secondbrain.runtime.hook --root "<SECONDBRAIN_REPO>" --format agy
python3 scripts/hook_session_start.py --root "<SECONDBRAIN_REPO>" --format json

# 4. 核验挂载技能零漂移（推荐软链接，或每次发版用 diff -rq 校验）
diff -rq "<SECONDBRAIN_REPO>/skills/secondbrain" "<HOST_SKILLS_DIR>/secondbrain"
diff -rq "<SECONDBRAIN_REPO>/skills/secondbrain-memory" "<HOST_SKILLS_DIR>/secondbrain-memory"
```

> **跨平台支持说明（macOS / Linux / Windows）**：Python 核心引擎基于纯标准库原生支持 macOS、Linux 与 Windows（Python 3.9+，文件锁由 `lever_secondbrain/runtime/filelock.py` 统一封装 POSIX `fcntl.flock` 与 Windows `LockFileEx`/`UnlockFileEx`，终端由 `lever_secondbrain/runtime/stdio.py` 自动兜底 UTF-8 防止 GBK 报错）。`scripts/` 下的 Shell 定时包装脚本面向 POSIX（`launchd` / `cron` / `systemd`）；Windows 端可直接使用 [`templates/windows/`](../../templates/windows/README.md) 的无黑框 PowerShell 计划任务模板（`pythonw.exe` 调用 `lever_secondbrain.capture.cli tick --with-index`）。Windows 端 WorkBuddy 运行 `lever_secondbrain.runtime.init --install-mcp workbuddy` 时会自动识别内置的带 SQLite FTS5 的 Python（`%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\python.exe`）。

> **跨机连接三档解耦并存（均连同一唯一主库，切换零迁移，详见 [`DEPLOYMENT.md`](DEPLOYMENT.md#模式-b推荐多机多地)）**：
> 1. **局域网 / 私有组网隧道（WireGuard / Headscale / SSH 跳板 —— 模式 B1 / B2a）**：优先使用 **MCP-over-SSH**（模板见 [`templates/plugins/host-mcp-examples.json`](../../templates/plugins/host-mcp-examples.json) 的 `"mcp_over_ssh"`），经 SSH 直接拉起唯一主库上的 `lever_secondbrain.mcp.server`，无需另起 HTTP 服务。
> 2. **原生 Remote MCP（`POST /mcp`，模式 B2b —— 零 Python、零克隆仓库、零 VPN）**：在自有公网服务器按 `templates/relay/` 终结 TLS 443 并反代到主库 `127.0.0.1` 的 `lever_secondbrain.query.server`，边缘宿主直接粘贴 [`templates/plugins/host-mcp-examples.json`](../../templates/plugins/host-mcp-examples.json) 中的 `"mcp_streamable_http_readonly"`（仅配 `read_token`，默认只读；受信任读写边缘机在主库开启 `--enable-ingest` 后改用 `"mcp_streamable_http_readwrite"` 并附 `X-SecondBrain-Ingest-Token`）。
> 3. **stdio HTTPS 代理回退（`lever_secondbrain.mcp.server --remote`，模式 B2b）**：仅支持 stdio MCP 的宿主可运行 **`python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid`**（模板 `"mcp_remote_https"`），共享同一主库服务且边缘机无需本地 `vault/`。

### 1.2 原生 MCP 可见性与后台审计观测（取消前台 4 态角标）

不再在每次回复末尾附加 4 态文字角标，改用零前台噪音的两层观测闭环：

1. **前台 · 原生 MCP 工具调用可见性（零正文噪音）**：
   - 每次调用 `sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace` 或 `sb_capture` 均直接在宿主界面显示原生工具调用轨迹，替代旧版 4 态文字角标。
   - 若涉及历史或个人记录的回合未出现任何 MCP 工具调用，直接排查该宿主的 1 句路标规则或插件/MCP 开关状态。
2. **后台 · 隐私安全 MCP 与 CLI 轻量审计（`.runtime/logs/recall_audit.jsonl`）**：
   - `lever_secondbrain.mcp.server`（`module="mcp"`）、无状态 Streamable HTTP `/mcp`（`module="mcp_http"`）、`/v1/*` HTTP API（`module="http_api"`）与交互式 CLI（`lever_secondbrain.recall.cli`、`lever_secondbrain.query.cli`、`lever_secondbrain.state.cli query|search|recall|pref`、`lever_secondbrain.knowledge.cli capture|list|brief|confirm|supersede|feedback|unexclude|pin|unpin`）每次调用自动追加 1 行纯元数据 JSONL（`ts`、`caller`、`module`、`cmd`、`mode`、`fallback`、`hits`、`ok`、`duration_ms`），绝不重复写底层 `recall.*` 记录。
   - **严格隐私红线**：绝不记录原始查询词、随手记正文、偏好键值、命中内容、私路径或凭据；`fallback` 仅保留简短原因码；同时 `lever_secondbrain.query.server` 的 `stderr` 访问日志自动去除 URL 查询字符串，仅记 HTTP 方法、路径与状态码。
   - **调用方识别**：按环境变量自动识别 `agy`、`dsh`、`codex`、`opencode` 或回退 `cli`，并支持 `--caller` / `SB_CALLER=<名称>` 显式标注。
   - **只读沙箱安全**：`scripts/hook_session_start.py` 严格零写盘；`lever_secondbrain.mcp.server`、`lever_secondbrain.recall.cli` 与 `lever_secondbrain.runtime.health` 在 `.runtime/` 或 `vault/` 为只读挂载（`0555`）时安全退化，不报错、不污染 stdout。
   - **查看方式与漏召回观测**：
     ```bash
     # 一键只读体检 + 最近 MCP / CLI 调用审计摘要（附 zero_hits 零命中计数，不影响健康状态）
     python3 -m lever_secondbrain.runtime.health --recent-reads 10

     # 输出完整 JSON 体检报告（含 recall_audit.zero_hit_recalls / by_caller / by_cmd / recent）
     python3 -m lever_secondbrain.runtime.health --json --recent-reads 10

     # 确认发生真实漏召回时登记至既有复盘台账（作为启用可选本地轻量向量的客观数据依据）
     python3 -m lever_secondbrain.safeguards.cli record --fact "<漏召回事实>" --cause "<根因>" --target architecture --failure-class recall_miss

     # 实时滚动查看后台纯元数据调用审计流
     tail -f .runtime/logs/recall_audit.jsonl
     ```

### 1.3 日常 5 大统一语义原语（MCP 工具首选 + `lever_secondbrain.recall.cli` 回退）

日常查询与双向门快通道写入统一收口为 5 个语义原语：

| 语义原语 | 原生 MCP 工具（1 跳直达首选） | CLI 回退（无 MCP 宿主） | 门型 |
| --- | --- | --- | --- |
| **开场定位** | `sb_brief(domain?, topic?, format?)` | `python3 -m lever_secondbrain.recall.cli brief [--domain D] [--topic T] [--text\|--json]` | 只读 |
| **全层分栏召回** | `sb_recall(query?, queries?, layers?, domain?, role?, source?, date_from?, date_to?, stream?, context?, limit_per_layer?, memory_limit?, mode?)`（换说法可一次传 2–4 组同义变体至 `queries` 服务端合并去重；查用户原话防 AI 稀释用 `role="user"` + `context=1`） | `python3 -m lever_secondbrain.recall.cli recall [主题] [--alt-query 变体 ...] [--layers ...] [--domain D] [--role R] [--source S] [--from-date D] [--to-date D] [--stream S] [--context N]` | 只读 |
| **行动前避坑检查** | `sb_preflight(target, limit?)` | `python3 -m lever_secondbrain.recall.cli preflight "<拟执行动作或目标>"` | 只读 |
| **精确原文/时间轴回溯** | `sb_trace(mode="session"\|"range"\|"date"\|"daily"\|"get"\|"timeline", limit?, include_delta?, ...)`（`daily` 返回每日摘要+增量或自动 `live_fallback`；`range`/`date` 默认截断保护 50 条并在超限时附 `session_summary` 导航） | `python3 -m lever_secondbrain.recall.cli trace --mode session\|range\|date\|daily\|get\|timeline [--limit N] [...]` | 只读 |
| **受控快通道写入** | `sb_capture(kind="thought"\|"pref", ...)` | `python3 -m lever_secondbrain.knowledge.cli capture "<念头>"` / `python3 -m lever_secondbrain.state.cli pref set <key> "<值>" --source <agent>` | 仅双向门 |

```bash
# CLI 直查动态能力目录
python3 -m lever_secondbrain.recall.cli manifest [--text|--json]
```

---

## 第 2 部分 · 让主机 / 管家 Agent 读取与执行受控维护写入

所有写入必须通过带文件锁与防呆校验的确定性 CLI 完成，严禁手工直接改写底层索引、游标或派生台账。按门型与权限分为三档写权矩阵：

| 档位 | 执行角色 | 风险门型 | 允许操作与精确 CLI 命令 | 锁与防呆不变量 |
| --- | --- | --- | --- | --- |
| **第一档 · 普通 Agent 受控快通道与按格式 DIY 写入** | 各端普通用户 Agent / 脚本 | 双向门 | 随手记：`python3 -m lever_secondbrain.knowledge.cli capture "<念头>" [--coordinate COORD]`<br>实时偏好：`python3 -m lever_secondbrain.state.cli pref set\|unset\|rollback ... --source <agent>`<br>单条 DIY 追加：`python3 -m lever_secondbrain.capture.cli append --stream <stream> --source <src> [...]`<br>跨语言 JSONL 批量写入：`python3 -m lever_secondbrain.capture.cli ingest-jsonl [--file PATH] [--stream S] [...]` | 仅记录用户明说的念头、偏好或合规 DIY 内容，严禁写入未确认的 Agent 推断；强制执行 `ai-stop` / 受保护路径拦截与 `sb-mem-v2` 校验；绝不碰 `00-原则层/` 或改写 `01-记忆层/`。 |
| **第二档 · 主机 Agent 日常只读巡检、适配器自检与派生刷新** | 主机 / 管家 Agent | 双向门 | 只读体检与审计巡检：`python3 -m lever_secondbrain.runtime.health --recent-reads 10 [--json]`<br>三平面策略与 OS 封存只读状态：`python3 -m lever_secondbrain.runtime.planes status --json`、`python3 -m lever_secondbrain.runtime.seal status --json`<br>单步跨平台采集+索引：`python3 -m lever_secondbrain.capture.cli tick --with-index --json`<br>适配器隔离沙盒契约自检：`python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample <path> --json`<br>FTS5 增量索引：`python3 -m lever_secondbrain.state.cli index`<br>上层空间独立索引刷新：`python3 -m lever_secondbrain.recall.cli index`<br>活备忘录镜像巡检：`python3 -m lever_secondbrain.state.cli live-notes list\|status`<br>`01-记忆层` 只读防篡改核验：`python3 -m lever_secondbrain.safeguards.cli integrity verify\|status --json`<br>主题索引 MOC 与置顶/偏好简报刷新：`python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc`、`python3 -m lever_secondbrain.knowledge.cli brief`、`python3 -m lever_secondbrain.state.cli pref brief`<br>技能零漂移校验：`diff -rq <SECONDBRAIN_ROOT>/skills/<name> <HOST_SKILLS_DIR>/<name>` | 对 `00-原则层/` 与 `01-记忆层/` 严格只读（`check-adapter` 仅在独立临时沙盒运行）；派生视图、上层索引与简报均可确定性重算；`integrity verify` 与 `seal status` 严格零写盘（安全运行于 `0555` 只读挂载）；`lever_secondbrain.runtime.planes suppress|unsuppress` 支持可逆双向门逻辑撤回与恢复，`lever_secondbrain.runtime.gc [status|run|checklist|rotate-logs]`（详见 [`HARDENING.md`](HARDENING.md)）负责日志轮转、游标压缩与只读瘦身待办单。 |
| **第三档 · 主机 Agent 受控治理与生产维护写** | 主机 / 管家 Agent（**须本人逐项确认**） | **单向门** | **认知权威治理**：`python3 -m lever_secondbrain.knowledge.cli confirm\|feedback\|pin\|unpin\|supersede\|unexclude ...`<br>**策展晋升与活备忘录单向封存**：`python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep\|link\|archive] [--dry-run]`、`python3 -m lever_secondbrain.state.cli live-notes freeze <note_ref> [--stream writing\|note] [--dry-run]`<br>**可选 1.5 层策展 Git 初始化**：`python3 -m lever_secondbrain.views.cli init-curated-git [--dry-run] [--json]`<br>**OS 封存与特权手术**：`python3 -m lever_secondbrain.runtime.seal seal --mode soft\|hard\|off [--dry-run\|--apply]`（未配置 `.runtime/hardening.toml` 时必须显式传 `--mode`）、`python3 -m lever_secondbrain.runtime.seal unseal --path <rel_md> --reason "<审计原因>" [--dry-run\|--apply]`、`python3 -m lever_secondbrain.runtime.seal extract-out\|redact --coordinate <coord> --reason "<审计原因>" [--dry-run\|--apply]`<br>**`01-记忆层` 防篡改创世初始化与隐私手术重封**：首次建基线 `python3 -m lever_secondbrain.safeguards.cli integrity init`；仅在经授权隐私脱敏/清理后执行 `python3 -m lever_secondbrain.safeguards.cli integrity reseal --path <rel_md> --reason "<审计原因>"`<br>**原则层慢通道晋升**：审阅 `promote-scan` 候选队列 → 本人批准 diff → 单一治理入口写入 `细分原则/` 并记入 `演进日志.md`<br>**历史 Markdown 归档批量导入（`markdown_archive`）**：先跑 `python3 -m lever_secondbrain.capture.cli run markdown_archive --src <ARCHIVE_DIR> --rules <RULES_TOML> [--media-mount <MOUNT>] --dry-run --report-json <REPORT_JSON>` 核验预览（模板见 `templates/runtime/markdown_archive_rules.example.toml`）→ 本人确认 → 去掉 `--dry-run` 正式入库（`batch_import` 严禁放入 `capture tick`）<br>**生产拉取发版**：`scripts/deploy_pull.sh --plan` → 确认 → `scripts/deploy_pull.sh --apply --auto-rollback`<br>**定时任务与源配置**：变更 `.runtime/capture_sources.toml` 或 `launchd`/`cron` 任务<br>**加密冷备验真**：`python3 -m lever_secondbrain.backup.cli verify ...` 与异地第三备份点核查 | 严禁 AI 自行升态认知权威（代码层强制锁定 AI 提炼写入为 `authority="auto"`）；`00-个人总原则.md` 只读，除非本人明确修订；`integrity reseal` 与 `seal extract-out`/`redact` 在任何未点名文件受损时 fail-closed 拒绝执行（`hard` 封存下需 root/管理员权限）；凡涉及生产切流、历史批量回灌、OS 封存模式切换、指纹重封、定时任务、源开关或原则修改，必须先对齐 diff 并取得本人确认后执行。 |

---

## 第 3 部分 · 维护页与随开发同步维护纪律

### 3.1 常规维护节奏速查表

| 频率 | 维护动作 | 标准命令 / 核验项 |
| --- | --- | --- |
| **每次发版** | 预览发版 diff → 带自动回滚拉取生产 → 只读体检 → 验活 `SessionStart` 钩子 → 跨宿主插件与技能零漂移校验 | `scripts/deploy_pull.sh --plan` → `scripts/deploy_pull.sh --apply --auto-rollback` → `python3 -m lever_secondbrain.runtime.health --recent-reads 10` → `python3 scripts/hook_session_start.py --format json` → 核对挂载技能 `diff -rq` |
| **每周** | 巡检体检状态（含已初始化时的 `01-记忆层` 防篡改指纹链）、分源采集探针、活备忘录镜像计数、FTS5 与上层索引（`upper_fts.sqlite`）新鲜度、近期多端 MCP/CLI 调用分布（`recall_audit.jsonl`）与待复核认知队列 | `python3 -m lever_secondbrain.runtime.health --recent-reads 10`、`python3 -m lever_secondbrain.state.cli live-notes status`、`python3 -m lever_secondbrain.recall.cli index --status`，审阅 `vault/02-上层空间/个人认知/待复核建议.md` 与 `.runtime/state/pinned-brief.md` |
| **每月** | 核查月度作业台账（`monthly-audit`、`rollup-milestones`、`assets-audit`、`media-audit`）、OS 封存合规度、生命周期 GC 月度瘦身待办单（见 [`HARDENING.md`](HARDENING.md)）及夜间 `integrity-check` + `backup` 根哈希锚定、隔离沙盒加密冷备解密验真、核查异地第三备份点状态 | `python3 -m lever_secondbrain.runtime.jobs status --locks`、`python3 -m lever_secondbrain.runtime.seal status --json`、`python3 -m lever_secondbrain.runtime.gc checklist --json`、`python3 -m lever_secondbrain.safeguards.cli integrity verify --json`、`python3 -m lever_secondbrain.assets.cli check`、`python3 -m lever_secondbrain.media.cli check --scan-memory --json`、`python3 -m lever_secondbrain.backup.cli verify ...` |
| **跨宿主插件与路标巡检** | 核对各端宿主仅保留 1 句稳定路标规则（无旧版 4 态角标），且 `lever_secondbrain.mcp.server` 与钩子运行正常 | 对照 `templates/plugins/` 核查配置，并通过 `lever_secondbrain.runtime.health --recent-reads 10` 检查 `by_caller` 与 `mcp.*` 分布 |

### 3.2 随开发同步维护纪律（Living Manual Rule）

本手册与 [`ROADMAP.md`](ROADMAP.md)、[`CHANGELOG.md`](../../CHANGELOG.md) 处于同等必检地位：

- 凡涉及新增或修改 **用户可见 CLI 命令/参数**、**MCP 工具**、**Agent 触发与读写协议**、**可观测性入口** 或 **运维/发版流程** 的开发改动，必须在**同一提交**同步更新 `docs/USER_MANUAL.md` 与 `docs/zh-CN/USER_MANUAL.md` 对应段落（连同 `docs/ROADMAP.md`、`docs/zh-CN/ROADMAP.md` 与 `CHANGELOG.md`），绝不拖延到开源前补写。
- 所有示例严守公私边界：仅使用 `<SECONDBRAIN_ROOT>`、`<HOST_SKILLS_DIR>` 等通用占位符，严禁写入个人全名、私有绝对路径、内网 IP、凭据或拍脑袋配额数字，提交前必跑 `python3 lever_secondbrain/tests/check_boundaries.py` 确认为 **0 errors, 0 warnings**。

---

## 第 4 部分 · 进阶能力与实战玩法速览（Advanced Capabilities Playbook）

以下 7 类能力均已真实落地在纯标准库内核与模板中，首日上手无需配置，遇到对应真实痛点时按需解锁即可。

### 4.1 不止于聊天记录：个人数字资产四大底座

- **痛点与核心机制**：跨 AI 对话只是个人记忆的其中一个切片。SecondBrain 在同一纯文本底座上同时承载四类可组合的数字资产支柱：
  1. **多尺度个人时间轴与同轴客观指标**：`lever_secondbrain.views.cli timeline` 按年份/领域查询个人时间轴，并用 `--with-metrics` 同轴叠加 `01-记忆层/` 中的 `role=record` 客观指标流（健康/睡眠/运动等）；`rollup-milestones` 零模型确定性汇总全部 `[重要]` 节点至 `时间轴/大事记.md`。
  2. **`asset://` 外部产出全生命周期**：通过 `.runtime/assets_mounts.toml` 纳管 `managed` / `readonly` 外部研究文档与交付物，登记于 `02-上层空间/资产与资料/资产总清单.md`；托管资产退役仅可逆移入 `_trash/` 零物理删除，且活跃资产在常规检索时自动伴随召回。
  3. **`media://` 外置多媒体逻辑指针与三种挂载玩法**：大体积音视频与图片通过防路径穿越的 `.runtime/media_mounts.toml` 留在库外，配合 `media-audit` 定时巡检断链。支持三种实战挂载：（a）独立外置媒体仓；（b）零拷贝只读桥接既有 Immich / Zotero / Eagle 素材库；（c）Drop-folder 投递文件夹自动纳管。
  4. **3 档免改内核 DIY 扩展与沙盒验真**：按难度自由选择 `append`（零代码单条）、`ingest-jsonl`（任意语言 `sb-entry-v1` 批量管道）或 `.runtime/adapters/<slug>.py`（`local:<slug>` 本地热插件），发布或启用前用 `check-adapter` 在隔离临时沙盒验真格式、幂等与 `ai-stop` 零泄露。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.views.cli timeline --year 2026 --with-metrics --json
  python3 -m lever_secondbrain.assets.cli register --file /path/to/report.md --title "架构笔记" --category research --mount library
  python3 -m lever_secondbrain.media.cli check --scan-memory --json
  python3 -m lever_secondbrain.capture.cli check-adapter local:my_stream --sample /path/to/sample.json --json
  ```
- **深入文档**：[`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) · [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) · [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.2 不可变历史账本 vs 可变活工作区 + 历史旧笔记安全回灌

- **痛点与核心机制**：持续涂改的待办便签如果反复做差分塞进只追加的 `01-记忆层/`，很快会制造半成品噪音；而直接批量导入多年积累的旧 Markdown 笔记，又容易夹带隐私原件或因迁移时间被写成假日期。
  1. **活备忘录原地镜像 + 单向封存**：`apple_notes` 配置 `sink = "live_notes"` 后，在 `02-上层空间/事实与状态/活备忘录/`（`live-notes/`）维护 1 对 1 原地镜像（未变零写盘、自动进 `upper_fts.sqlite`）；上游删除仅软归档至 `_archived/` 绝不物理删（复现即自动还原）；定稿后借 `freeze_folders` 或 `live-notes freeze` 单向幂等封存入 `01-记忆层/`。
  2. **历史旧笔记安全回灌（`markdown_archive`）**：采用预打开隐私硬拦截（`.secondbrainignore`、`metadata/sensitive-skip-manifest.json`、符号链接逃逸、不可关闭的密钥扫描）、真实创作日期回正（不伪造当天日期，无日期文件默认跳过）与伴随音频 `media://` 指针；`capture tick` 明确拒绝自动调度 `batch_import`，防止一次性回灌误跑。
  3. **共享系统注入降噪（`lever_secondbrain/capture/noise.py`）**：线性剥离各宿主注入的完整 XML 包裹与顶格系统指令，同时保护正文里正常引用或讨论标签的人类原话不被误杀。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.state.cli live-notes status --json
  python3 -m lever_secondbrain.state.cli live-notes freeze "<note_ref>" --stream writing --dry-run
  python3 -m lever_secondbrain.capture.cli run markdown_archive --src /path/to/archive --rules .runtime/archive_rules.toml --dry-run --report-json /path/to/preview.json
  ```
- **深入文档**：[`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.3 单机 → 局域网 → 异地公网：四态同构、零迁移演进与办公电脑安全隔离

- **痛点与核心机制**：多台个人设备、家里的主节点与受限办公电脑混用时，传统同步盘极易产生冲突，托管云服务又破坏数据主权。SecondBrain 坚持**唯一主库、四态同构零迁移演进**：
  1. **模式 A（单机）**：本地 stdio MCP（`lever_secondbrain.mcp.server`）直连。
  2. **模式 B1（局域网 / WireGuard）**：**MCP-over-SSH** 经加密 SSH 直接拉起主库 MCP，无需另起 HTTP 服务。
  3. **模式 B2a / B2b（跳板机隧道 / 公网 TLS 443 反代）**：经 SSH 跳板或自有公网服务器 `templates/relay/`（Caddy / Nginx / frp）终结 TLS 443 并反代至主库 `127.0.0.1` 的 `lever_secondbrain.query.server`，同时提供**零 Python、零克隆仓库、零 VPN** 的原生无状态 Streamable HTTP **`POST /mcp`**，以及面向上游纯 stdio 宿主的 `lever_secondbrain.mcp.server --remote` HTTPS 代理回退。
  4. **断网兜底、Syncthing 只读镜像、办公电脑隔离与 3 步搬家**：离线边缘机经 `lever_secondbrain.capture.sync emit`/`flush` 走本地 Outbox 兜底，或挂 Syncthing 只读镜像（模式 C）；办公电脑仅配 `read_token`（不配 `X-SecondBrain-Ingest-Token`），实现只读检索隔离；换机搬家只需 3 步（同步 `vault/` + `.runtime/`、跑 `init`/`health`、切宿主 MCP 与定时任务）。
- **最小命令入口**：
  ```bash
  # 主库本地启动只读 HTTP/MCP 服务（由 templates/relay/ 终结 TLS 443）
  SECONDBRAIN_READ_TOKEN=<read-token> python3 -m lever_secondbrain.query.server --host 127.0.0.1 --port 8765
  # 仅支持 stdio MCP 的边缘机 HTTPS 代理回退
  python3 -m lever_secondbrain.mcp.server --remote --hub-url https://hub.example.invalid --caller edge-laptop
  # 离线 Outbox 联网后补发
  python3 -m lever_secondbrain.capture.sync flush --remote https://hub.example.invalid
  ```
- **深入文档**：[`DEPLOYMENT.md`](DEPLOYMENT.md) · [`INTERFACES.md`](INTERFACES.md) · [`../../SECURITY.md`](../../SECURITY.md)

### 4.4 零额外 API 费认知提炼双模式与代码级人机写权硬锁

- **痛点与核心机制**：每周认知提炼既怕另付独立 API 账单，又怕长周期被模型静默截断，更怕 AI 直接覆写人类早已核实过的核心结论。
  1. **复用主力 IDE 订阅零额外 API 费**：除直连外置 API 的 `extract` 模式外，`prepare` 会导出脱敏分块与官方 Prompt，直接交给当前主力宿主订阅按「轻模型 MAP → 强模型 REDUCE」执行，最后由 `apply` 校验并原子落盘；若期间有新原档入库，自动标记 `cursor_status = "partial"` 绝不漏算。
  2. **零静默截断与双轨归属硬校验**：硬保证 `entries_dropped == 0`，超预算自动从 `single` 回退至 `map-reduce` 防爆窗；代码级双轨校验要求所有正式认知/假设/修订必须挂接真实的 `user` 或 `note` 原话坐标，拒绝仅凭 `assistant_context` 落页。
  3. **原地五态相对权威与防误杀复活**：正式页原地演进于 `auto` / `confirmed` / `verified` / `needs_review` / `superseded` 五态；AI 写入被代码硬锁为 `authority="auto"`，触碰已确认页时自动改入 `待复核建议.md`（`review-queue.md`）排队；`reject_noise` 排除旧证防反复翻炒（`excluded_old_evidence`），但遇到严格更新日期的新证据时允许重新复活（`revived_from_exclusion`）；`consolidate --write-moc` 只读刷新权威分栏主题索引。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.knowledge.cli prepare --from 2026-12-01 --to 2026-12-07 --out /path/to/external/tmp
  python3 -m lever_secondbrain.knowledge.cli apply --from 2026-12-01 --to 2026-12-07 --input /path/to/external/tmp/result.json
  python3 -m lever_secondbrain.knowledge.cli confirm <page_slug> --coord "<rel_path>#<entry_id>" --pin
  python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc
  ```
- **深入文档**：[`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`MODEL_CONFIG.md`](MODEL_CONFIG.md) · [`INTERFACES.md`](INTERFACES.md) · [`../../skills/cognition-extract/SKILL.md`](../../skills/cognition-extract/SKILL.md)

### 4.5 高保真检索分流、低污染 Agent 接入与跨窗防污染交接

- **痛点与核心机制**：把冗长对话整段灌给 Agent 既浪费上下文又容易稀释用户原话；在聊杂了的发散讨论窗里直接改代码则极易污染实现质量。
  1. **4 类查找直切与 `range`/`daily` 截断防爆窗**：清晰区分当日总览（统一走 `sb_trace(mode="daily")`，自动合并每日摘要与 `cutoff` 后增量，摘要缺失时自动 `live_fallback`）、主题脉络、本人原话核对（`role="user"` + `context=1`）与完整会话回溯；`sb_trace(mode="range")` 与 `sb_trace(mode="date")` 默认 50 条截断保护，超限时返回不含正文的 `session_summary` 导航与收敛提示，防止一次拉爆上下文。
  2. **1 句永不改路标 + 零写盘静默退化钩子**：宿主全局规则仅贴 1 句抽象路标（`templates/plugins/signpost-rule.zh-CN.md`），搭配 `scripts/hook_session_start.py`——严格零写盘，在缺目录或 `0555` 只读挂载时静默退化退出码 `0`。
  3. **无隐私审计与向量启用实证信号**：`.runtime/logs/recall_audit.jsonl` 只记元数据绝不记原词与正文；结合 `zero_hit_recalls` 与 `safeguards record --failure-class recall_miss` 用真实漏召回数据客观决定是否需要外挂可选本地向量。
  4. **自带跨窗防污染技能（`skills/spec-handoff/SKILL.md`）**：讨论收敛后压缩为标准六段式 Spec，零污染交接给全新空白窗口执行。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.recall.cli recall "架构" --alt-query "两层" --role user --context 1 --json
  python3 -m lever_secondbrain.recall.cli trace --mode daily --date 2026-12-28 --json
  python3 -m lever_secondbrain.recall.cli trace --mode range --from "2026-12-28 00:00" --to "2026-12-28 23:59" --group-by-session --json
  python3 scripts/hook_session_start.py --root "<SECONDBRAIN_REPO>" --format json
  ```
- **深入文档**：[`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) · [`AGENT_ACCESS.md`](AGENT_ACCESS.md) · [`../../skills/spec-handoff/SKILL.md`](../../skills/spec-handoff/SKILL.md)

### 4.6 8 阶概念边界、快慢双通道与防僵化自进化体系

- **痛点与核心机制**：把临时偏好、踩坑复盘与长期原则混写进同一个文件，既改起来笨重，时间一长又会积压成没人看的僵化教条。
  1. **8 阶概念谱系防混装**：严格区分原始记忆、事实视图、实时偏好、个人认知、领域知识、防呆复盘、杠杆产出与顶层原则（`00-原则层/`）。
  2. **快慢双通道治理**：日常偏好经 `lever_secondbrain.state.cli pref set` 秒级生效且支持 `rollback`（投影至 `live-brief.md`）；顶层 `00-原则层/` 运行时只读，仅由夜间只读 `promote-scan` 提出晋升候选，经人类逐行确认 diff 后才修订。
  3. **防僵化退役与双层定时闭环**：已固化进代码/自动化的清单及时毕业退役，连续 2 次破例自动触发规则重审；`lever_secondbrain.safeguards.cli audit` 执行五字段防呆语义审计，配合内置跨平台每 2 分钟自动增量采集调度器（`python3 -m lever_secondbrain.runtime.init --install-scheduler --apply` / `--uninstall-scheduler --apply`，覆盖 macOS `launchd`、Linux 标记 `crontab` 区块与 Windows 无黑框 `pythonw.exe` 计划任务）、POSIX（`scripts/jobs/`）夜间/周度/月度闭环及半月强模型只读自省 Prompt 持续体检。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.state.cli pref set output.style "先给结论再分点" --source cli
  python3 -m lever_secondbrain.state.cli pref rollback output.style --source cli
  python3 -m lever_secondbrain.safeguards.cli promote-scan
  python3 -m lever_secondbrain.safeguards.cli audit --date 2026-12-28 --days 28 --dry-run
  ```
- **深入文档**：[`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md)

### 4.7 生产级加密冷备、防篡改锚定、OS 封存与无痛运维工程

- **痛点与核心机制**：个人终身底座必须扛得住硬盘损坏、静默篡改与误升级，而且十年后不依赖任何专有备份软件也能一条命令救回。
  1. **`age` 公钥单向冷备 + 防篡改根哈希锚定**：`lever_secondbrain.backup.cli` 仅凭公钥即可在主节点无人值守加密打包（无需在运行机留私钥），清单自动锚定 `01-记忆层` 前缀 SHA-256 根哈希（`integrity checkpoint` 先行），原生兼容受限 `rrsync` NAS 镜像；十年后单命令自包含还原（`age -d ... | zstd -d | tar -xf -`），并用 `backup verify` 在隔离沙盒完成解密与双 SHA-256 验真。
  2. **三平面策略、渐进式 OS 封存与全局 GC（`HARDENING.md`）**：`lever_secondbrain.runtime.planes` 守卫 `immutable`/`curated`/`ephemeral` 边界；可选消费级 `soft` 或专业级 `hard` OS 封存（`lever_secondbrain.runtime.seal`，提权模板见 `templates/hardening/`）在保留回灌宽限期的前提下锁定 `00-原则层/` 与 `01-记忆层/`；`planes suppress` / `planes unsuppress` 支持可逆双向门逻辑撤回与恢复；`lever_secondbrain.runtime.gc` 免疫不可变与策展平面，执行多代日志轮转、游标 `last_user_sha256` 无损压缩与只读瘦身待办单。
  3. **沙盒预演与自动回滚发版**：用 `scripts/smoke_sandbox.sh` 在隔离真实样本副本上冒烟验真，用 `scripts/deploy_pull.sh --plan` → `--apply --auto-rollback` 无痛同步生产库。
  4. **稳态运维与四关自证门禁**：内置分源断流探针（`stale_after_hours`）、跨平台原子文件锁（`lever_secondbrain/runtime/filelock.py`）、静默调度模式（`scripts/capture_tick.sh` 支持 `SB_CAPTURE_QUIET=1`）、死信与游标恢复、自定义 `.runtime/privacy_patterns.local.toml` 行业脱敏规则，以及 `release_audit.py` / `cleanroom_e2e.py` / `check_boundaries.py` / 零模型 `bench.py` 四套自证门禁。
- **最小命令入口**：
  ```bash
  python3 -m lever_secondbrain.safeguards.cli integrity checkpoint --json
  python3 -m lever_secondbrain.runtime.seal seal --mode soft --dry-run --json
  python3 -m lever_secondbrain.runtime.gc status --json
  python3 -m lever_secondbrain.runtime.gc run --dry-run --json
  python3 -m lever_secondbrain.runtime.gc checklist --json
  python3 -m lever_secondbrain.runtime.gc rotate-logs --dry-run --json
  python3 -m lever_secondbrain.backup.cli run --json
  python3 -m lever_secondbrain.backup.cli verify --archive /path/to/snapshot.tar.zst.age --identity /path/to/key.txt --json
  scripts/deploy_pull.sh --plan && scripts/deploy_pull.sh --apply --auto-rollback
  ```
- **深入文档**：[`HARDENING.md`](HARDENING.md) · [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md) · [`INTERFACES.md`](INTERFACES.md)

### 4.8 面向未来：个人专属模型微调/蒸馏语料底座与个人决策沙盘推演

- **痛点与核心机制**：普通聊天记录之所以难以直接用作个人专属模型训练语料或决策复盘基线，是因为其中混杂了冗长的 AI 模板回复、系统注入指令与个人敏感凭据。SecondBrain 现有纯确定性微内核无需堆砌重型框架，就已经为这两类长期演进方向沉淀了高纯度底座：
  1. **内核已具备的确定性高质量语料优势**：`01-记忆层/` 严格将纯人声原话（`role=user` 与 `role=note`）与 AI `assistant` 回复、`import` 剪藏及 `record` 日志物理分流；`lever_secondbrain/capture/noise.py` 自动剥离宿主与系统注入噪音；`lever_secondbrain/runtime/privacy.py`、`ai-stop`、受保护区与 `.runtime/privacy_patterns.local.toml` 对私密与凭据内容做硬隔离；同时 `02-上层空间/` 长期沉淀经人类 `confirmed`/`verified` 核验的认知演进轨迹，以及 `safeguards/` 中真实记录的踩坑复盘样本。这些结构化、可溯源的纯文本资产，天然适合在未来按需导出给外部本地微调、蒸馏或个人评测流程使用。
  2. **基于真实历史轨迹的个人决策沙盘红队推演**：在做出重要工程、职业或生活拍板前，可结合 `00-原则层/`、已确认认知页与历史踩坑台账（`sb_preflight` + `sb_recall` + `sb_trace`），以自身真实决策轨迹为基准执行反事实推演与红队压力测试，提前暴露盲区、重复犯错模式与原则冲突。
  3. **坦诚标清能力边界**：SecondBrain 微内核**不内置任何模型训练或微调框架**（LoRA/微调/蒸馏由外部工具消费脱敏导出数据完成），也**绝不宣称预测未来或充当“先知”**——决策沙盘本质上是基于个人一手历史证据的结构化压力测试。
- **最小命令入口**：
  ```bash
  # 按时间窗提取纯人声语料（仅 user/note，自动排除 AI 回复与系统噪音）
  python3 -m lever_secondbrain.query.cli range --from 2026-01-01 --to 2026-12-31 --role user,note
  # 决策前跨原则层、已确认认知与历史防呆台账执行红队压力测试检索
  python3 -m lever_secondbrain.recall.cli preflight "<决策主题>" --json
  python3 -m lever_secondbrain.recall.cli recall "<决策主题>" --layers principles,cognition,safeguards --json
  ```
- **深入文档**：[`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) · [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`../../SECURITY.md`](../../SECURITY.md)

## 关联文档

- [`AGENT_ACCESS.md`](AGENT_ACCESS.md)：自然语言触发、隐式数据源映射与跨副本一致性设计决定。
- [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md)：快慢双通道治理与原则层边界规范。
- [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md)：`sb-mem-v2` 格式规范、3 档按格式 DIY 接口（`append`、`ingest-jsonl`、`.runtime/adapters/` `local:` 热挂载）与 `check-adapter` 自检流程。
- [`DEPLOYMENT.md`](DEPLOYMENT.md)：单机/多机部署、两层定时闭环矩阵与发版脚本说明。
- [`INTERFACES.md`](INTERFACES.md)：完整机器可读管线与 CLI 契约总表。
- [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md)：加密冷备（`age + zstd/gzip`）、`rrsync` 镜像与隔离沙盒还原验真规范。
