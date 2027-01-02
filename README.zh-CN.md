[English](README.md) | 简体中文

# SecondBrain（第二大脑）

[![PyPI](https://img.shields.io/pypi/v/lever-secondbrain.svg)](https://pypi.org/project/lever-secondbrain/)
[![Glama MCP Server](https://glama.ai/mcp/servers/lever-lab/secondbrain/badges/score.svg)](https://glama.ai/mcp/servers/lever-lab/secondbrain)
[![CI](https://github.com/lever-lab/secondbrain/actions/workflows/ci.yml/badge.svg)](https://github.com/lever-lab/secondbrain/actions/workflows/ci.yml)
[![文档站](https://img.shields.io/badge/文档站-GitHub%20Pages-0ea5e9.svg)](https://lever-lab.github.io/secondbrain/README.zh-CN/)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Python 3.9+ 纯标准库](https://img.shields.io/badge/Python-3.9%2B%20纯标准库%20%28CI%203.9%2F3.12%29-3776AB.svg)](pyproject.toml)
[![零第三方依赖](https://img.shields.io/badge/依赖-0%20第三方包-2ea44f.svg)](scripts/release_audit.py)
[![跨平台](https://img.shields.io/badge/平台-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg)](.github/workflows/ci.yml)

> **卸载记忆，解放思考。**
>
> **面向 Claude Code、Cursor、Codex、Antigravity（AGY）、DSH、WorkBuddy 与 Qwen Code 的纯文本 Markdown 共享记忆、知识与个人数字资产主权微内核**——本地优先、纯 Python 3.9+ 标准库、零第三方包、零必填 API Key；数据永久握在自己手里，任何 AI Agent 均可按需通过 MCP 接入协作。 · **[高频使用场景](docs/zh-CN/USE_CASES.md)** · **[横向方案对比](docs/zh-CN/COMPARISONS.md)** · **[在线文档站](https://lever-lab.github.io/secondbrain/README.zh-CN/)** · **[GitHub 仓库](https://github.com/lever-lab/secondbrain)**

![SecondBrain 10 秒看懂架构图：多 AI 宿主与笔记流入纯文本主权库，再经 5 个 MCP 原语跨宿主召回](https://raw.githubusercontent.com/lever-lab/secondbrain/main/docs/assets/workflow-overview.svg)

---

## 30 秒看懂 SecondBrain

市面上大多数“AI 记忆项目”是**给 Agent 用的插件**；SecondBrain 是**为人本身打造的个人数字资产微内核**：

1. **围绕“个人本身”的终身数字资产底座，而不只是 AI 聊天记录器。**
   跨 AI 对话只是当前最先打磨完善的第一骨干入口，但内核从第一天起就为承载**一切属于个人的记忆与数字资产**而设计：对话、随手记、日记、长文、可变备忘录镜像（`live-notes/`）、可按需扩展的健康/睡眠/运动/财务等客观生活指标流（`streams.toml`），以及音视频、图片与长期研究资料的外置指针（`media://`、`asset://`）。AI 工具和模型会不断更迭，你的纯文本个人底座永远稳在自己硬盘里。
2. **零厂商锁定、零第三方依赖、可自证完整性。**
   仅靠 Python 3.9+ 标准库即可完整运行——不需要 Docker、不需要常驻向量数据库、不需要必填 API Key。原始记录采用只追加 `sb-mem-v2` 纯 Markdown 并附精确 `rel_path#entry_id` 坐标，支持纯标准库前缀 SHA-256 防篡改指纹链，并以**代码级人机写权硬分离**保证 AI 写入永不覆盖人类已确认的认知判断（AI 强制锁死为 `authority: auto`）。
3. **任何 AI 围绕你的底座按需协作。**
   单一纯标准库 MCP 服务同时提供 5 个统一语义原语（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`），支持本地 `stdio`、`--remote` HTTPS 代理与无状态 Streamable HTTP `POST /mcp` 三条通道，让任意主流 AI 工具按边界读取你的资产，而绝不反向绑架你的数据。

---

## 3 分钟新手快速上手

任选**一种**安装方式即可：

### 方式 A：PyPI / `pipx` 安装（普通用户推荐）

通过安装包部署时，`secondbrain`（及 5 个快捷命令 `secondbrain-init`、`secondbrain-mcp`、`secondbrain-health`、`secondbrain-capture`、`secondbrain-recall`）默认以**当前工作目录（CWD）**作为你的个人库根目录——绝不污染 `site-packages/`。也可随时在任意位置通过 `--root PATH`（放在子命令前后均可）或环境变量 `SECONDBRAIN_ROOT` / `SB_REPO_ROOT` 指定工作区。

```bash
# 用 pipx（或 pip / uv tool）安装 —— 需 Python 3.9+，零第三方包
pipx install lever-secondbrain
# 或：pip install lever-secondbrain

# 新建或进入你的个人库目录并初始化
mkdir -p ~/my-secondbrain && cd ~/my-secondbrain
secondbrain init --lang zh-CN --json           # 中文目录映射（英文默认不加 --lang zh-CN）
secondbrain init --discover-summary --json     # 只读探测本机已有 Agent 日志
# 若本机已有日志：
secondbrain capture discover --write-config
secondbrain capture tick --with-index --json
# 若新机器暂无历史日志，可先跑隔离沙盒体验（绝不写 vault/）：
# secondbrain init --demo --json
# 若通过 `secondbrain note`、`secondbrain capture append` 等方式手工写入记忆，
# 请运行 `secondbrain state index` 刷新 01-记忆层 FTS5 索引：
secondbrain state index
secondbrain recall index --json
secondbrain safeguards integrity init --json
secondbrain health --recent-reads 10
```

### 方式 B：`git clone` 源码安装（或参与贡献）

```bash
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
# 开发者可选可编辑安装（需 pip >= 21.3 支持 PEP 660；
# 老版本 macOS 系统自带 Python 请先执行 python3 -m pip install --upgrade pip）：
#   pip install -e .
python3 -m lever_secondbrain.runtime.init --lang zh-CN --json
```

---

## 一句话 AI 全自动装机（首选方式）

**前置条件**：Python 3.9+（纯标准库，零第三方运行包）与 `git`（若 Windows 未装 `git`，可直接下载仓库压缩包解压；或通过 `pip install lever-secondbrain` / `pipx install lever-secondbrain` 安装）。零必填 API Key。

把下面这句话直接发给你的 **Claude Code、Codex、Antigravity（AGY）、DSH、WorkBuddy 或 Qwen Code**（`--install-mcp` 同时支持 **Cursor** 接入 MCP 读写），让 Agent 拉库后基于你本机已有真实历史全自动跑通闭环：

```text
把 https://github.com/lever-lab/secondbrain.git 克隆到本机（若 Windows 未装 git，则直接下载解压 https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip），严格按 docs/zh-CN/AGENT_ONBOARDING.md 只调用仓库自带确定性 CLI（lever_secondbrain.runtime.init / lever_secondbrain.capture.cli / lever_secondbrain.recall.cli / lever_secondbrain.runtime.health）：完成骨架初始化、只读探测我本机已有 Agent 日志并预览脱敏摘要、用 --dry-run 预览为你当前所属宿主无损合并（已脱敏）MCP 配置的 diff、用 --install-scheduler --dry-run 预览内置每 2 分钟后台自动增量采集调度器，把全部待写入项（含不可变 01-记忆层 vs 可变 02-上层空间分流提醒、路标规则与技能接入）汇总成一份清单等我一次确认，确认后再执行 --apply（含开启每 2 分钟后台自动采集）并完成全链路验真。
```

> **默认「真实本机日志首次冷启动」（一律先等你的 1 次确认再写入）**：若本机已有主流 AI 客户端历史对话，先只读探测并汇总摘要请用户确认 1 次，确认后即基于真实日志完成首灌（大体积历史支持 `--since-days 30` 渐进首灌护栏）；若在新机器上本机零历史（`empty_local_history`），会自动引导进入严格隔离的沙盒体验（`secondbrain init --demo` / `python3 -m lever_secondbrain.runtime.init --demo`，仅写 `.runtime/demo-vault/`，绝不污染真实 `vault/`）。

<details>
<summary><strong>手工 5 步安装详情（统一 <code>secondbrain</code> CLI 与 <code>python3 -m</code>）</strong></summary>

> **占位符提醒**：运行命令前请把 `HOST_NAME` 替换成你的实际宿主名；在 Windows PowerShell 与 `cmd` 中切勿保留尖括号 `<>` 或竖线 `|`（会被当作重定向/管道符报错）。
> **统一命令 vs 模块模式**：通过 `pip`/`pipx` 安装后，可直接使用 `secondbrain <子命令>`（如 `secondbrain init`、`secondbrain capture`、`secondbrain recall`、`secondbrain health`、`secondbrain mcp`）或 5 个直接快捷入口（`secondbrain-init`、`secondbrain-mcp`、`secondbrain-health`、`secondbrain-capture`、`secondbrain-recall`）；若仅克隆源码运行，使用下方 `python3 -m lever_secondbrain.<模块>` 即可。

```bash
# 0. 克隆仓库并进入根目录（前置：Python 3.9+ 与 git）
git clone https://github.com/lever-lab/secondbrain.git
cd secondbrain
# 若无 git，可直接下载解压 https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip

# 1. 初始化空白骨架并自检运行环境（纯 Python 3.9+ 标准库；加 --lang zh-CN 启用中文目录映射）
python3 -m lever_secondbrain.runtime.init --lang zh-CN --json

# 2. 只读探测本机已有 Agent 日志，核对脱敏预览后再写入采集配置
python3 -m lever_secondbrain.runtime.init --discover-summary --json
python3 -m lever_secondbrain.capture.cli discover --write-config

# 3. 首次增量采集 + FTS5 + 上层索引 + 01 层创世指纹封签 + 只读体检
#    （若新机器在第 2 步未发现任何本地日志源，请跳过 `tick`，直接运行
#    `python3 -m lever_secondbrain.runtime.init --demo --json` 体验隔离沙盒。）
python3 -m lever_secondbrain.capture.cli tick --with-index --json
python3 -m lever_secondbrain.recall.cli index --json
python3 -m lever_secondbrain.safeguards.cli integrity init --json
python3 -m lever_secondbrain.runtime.health --recent-reads 10

# 4. 预览并无损合并宿主 MCP 配置（把 HOST_NAME 替换为 claude_code / codex / agy / dsh / workbuddy / qwen / cursor 之一；
#    首次落 .bak 备份且后续不覆盖原备份，stdout 预览自动脱敏其他 MCP 密钥而磁盘原件 100% 无损保留）
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --apply

# 5. 预览并开启内置每 2 分钟后台自动增量采集调度器
#    （macOS launchd / Linux 标记 crontab 区块 / Windows 无黑框 pythonw.exe 计划任务；
#    后续随时可用 --uninstall-scheduler --apply 干净卸载）
python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run
python3 -m lever_secondbrain.runtime.init --install-scheduler --apply
```

*Windows 提示：若敲 `python3` 弹微软商店占位符或提示找不到命令，改用 `python`、`py -3` 或 WorkBuddy 内置的 `%USERPROFILE%\.workbuddy\binaries\python\versions\*\python.exe`（详见 [`docs/zh-CN/AGENT_ONBOARDING.md`](docs/zh-CN/AGENT_ONBOARDING.md)）。如果本机暂时没有历史日志，可以先跑隔离沙盒体验：`secondbrain init --demo --json`（随时可用 `--clean-demo` 一键清理）。*

</details>

<details>
<summary><strong>从 <code>v0.1.0</code> 升级到 <code>v0.1.2</code>？一条命令自动刷新配置</strong></summary>

由于 `v0.1.1+` 将顶层 Python 包名从 `engine` 更名为 `lever_secondbrain`，此前安装过 `v0.1.0` 的用户，其既有宿主 MCP 配置和后台采集任务仍指向旧的 `engine.*` 模块。从 **`v0.1.2`** 起，`secondbrain init`（`secondbrain-init`）已支持在 **macOS（`launchd` `io.secondbrain.capture.plist`）、Linux（`crontab`）与 Windows（计划任务）** 自动识别并安全替换旧版 `v0.1.0` 任务与配置，无需手动删除 plist：

```bash
# 将 HOST_NAME 替换为：claude_code / codex / agy / dsh / workbuddy / qwen / cursor 之一
# （若通过 git 克隆源码运行，把 `secondbrain init` 替换为 `python3 -m lever_secondbrain.runtime.init`）
secondbrain init --install-mcp HOST_NAME --dry-run
secondbrain init --install-mcp HOST_NAME --apply

secondbrain init --install-scheduler --dry-run
secondbrain init --install-scheduler --apply
```

</details>

<details>
<summary><strong>升级到 <code>v0.2.x</code>（从 <code>v0.1.x</code>）？零迁移且加固默认关闭</strong></summary>

- **无需任何 Vault 迁移**：`v0.2.x` 与既有 `v0.1.x` 目录结构（`00-原则层/`、`01-记忆层/`、`02-上层空间/`、`.runtime/`）100% 兼容，直接升级安装包（`pipx upgrade lever-secondbrain` / `pip install -U lever-secondbrain`）或拉取 `main` 即可平滑使用。
- **`seal` 与 `gc` 默认保持关闭 / 按需开启**：未创建 `.runtime/hardening.toml` 时，OS 封存默认保持 `mode = "off"`（`configured = false`），`secondbrain seal seal` 强制要求显式传入 `--mode soft|hard|off`（绝不意外开启文件只读标志），`secondbrain gc run` 默认仅 `--dry-run` 预览。
- **`hard` 封存与 root 守护进程属高权限操作**：消费级 `soft` 封存免 root 即可使用；启用专业级 **`hard` OS 封存**（macOS `SF_IMMUTABLE`/`SF_APPEND`、Linux `chattr +i/+a`、Windows `icacls` `Administrators`）及安装 root/管理员守护进程（`templates/hardening/`）属于系统级高权限操作，请先通读 [`docs/zh-CN/HARDENING.md`](docs/zh-CN/HARDENING.md) 并用 `--dry-run` 核对后再启用。

</details>

<details>
<summary><strong>Day-2 场景化进阶能力地图（按需解锁，首日零负担）</strong></summary>

1. **不止于聊天记录 · 个人数字资产四大底座**：多尺度时间轴（`--with-metrics`）、`asset://` 资产治理、`media://` 零拷贝桥接（Immich/Zotero/Eagle）与 3 档免改内核 DIY（[速览 §4.1](docs/zh-CN/USER_MANUAL.md#41-不止于聊天记录个人数字资产四大底座) · [`ADAPTER_AND_DIY_GUIDE.md`](docs/zh-CN/ADAPTER_AND_DIY_GUIDE.md)）。
2. **不可变历史账本 vs 可变活工作区 + 安全旧档回灌**：`live-notes/` 原地镜像与单向封存、预打开隐私硬拦截 `markdown_archive` 与共享系统注入降噪（[速览 §4.2](docs/zh-CN/USER_MANUAL.md#42-不可变历史账本-vs-可变活工作区--历史旧笔记安全回灌) · [`CAPTURE_DESIGN.md`](docs/zh-CN/CAPTURE_DESIGN.md)）。
3. **单机 → 局域网 → 异地公网与办公电脑隔离**：四态零迁移演进（`stdio` / SSH / TLS 443 `POST /mcp` / `--remote`）、断网 Outbox、只读 `read_token` 隔离与 3 步搬家（[速览 §4.3](docs/zh-CN/USER_MANUAL.md#43-单机--局域网--异地公网四态同构零迁移演进与办公电脑安全隔离) · [`DEPLOYMENT.md`](docs/zh-CN/DEPLOYMENT.md)）。
4. **零额外 API 费认知提炼与人机写权硬锁**：复用宿主订阅 `prepare`/`apply`、零静默截断（`entries_dropped == 0`）、五态相对权威与 `待复核建议.md`（[速览 §4.4](docs/zh-CN/USER_MANUAL.md#44-零额外-api-费认知提炼双模式与代码级人机写权硬锁) · [`MODEL_CONFIG.md`](docs/zh-CN/MODEL_CONFIG.md)）。
5. **高保真检索分流、低污染接入与跨窗防污染交接**：4 类查找直切、`range` 截断导航、零写盘 `SessionStart` 钩子、无隐私召回审计与 `spec-handoff`（[速览 §4.5](docs/zh-CN/USER_MANUAL.md#45-高保真检索分流低污染-agent-接入与跨窗防污染交接) · [`RETRIEVAL_DESIGN.md`](docs/zh-CN/RETRIEVAL_DESIGN.md)）。
6. **8 阶概念边界、快慢双通道与防僵化自进化**：`pref` 秒生效快通道 vs 只读 `00-原则层/` 慢通道、规则毕业退役、五字段审计与 POSIX/Windows 无黑框调度（[速览 §4.6](docs/zh-CN/USER_MANUAL.md#46-8-阶概念边界快慢双通道与防僵化自进化体系) · [`GOVERNANCE_AND_CHANNELS.md`](docs/zh-CN/GOVERNANCE_AND_CHANNELS.md)）。
7. **加密冷备、OS 封存、防篡改锚定与无痛运维工程**：`age` 公钥单向冷备锚定 `01-记忆层` SHA-256 链、可选三平面 `soft`/`hard` OS 封存、全局生命周期 GC、隔离沙盒 `backup verify`、`deploy_pull.sh --auto-rollback` 与自定义行业脱敏规则（[速览 §4.7](docs/zh-CN/USER_MANUAL.md#47-生产级加密冷备防篡改锚定os-封存与无痛运维工程) · [`HARDENING.md`](docs/zh-CN/HARDENING.md) · [`BACKUP_DESIGN.md`](docs/zh-CN/BACKUP_DESIGN.md)）。
8. **面向未来：专属微调/蒸馏语料底座与决策沙盘推演**：纯人声（`user`/`note`）分离 + 去注入噪音 + `ai-stop` 硬隔离 + `confirmed`/`verified` 演进与 `safeguards` 真实踩坑样本，为未来外部微调/蒸馏与基于历史轨迹的个人决策红队压力测试打底（[速览 §4.8](docs/zh-CN/USER_MANUAL.md#48-面向未来个人专属模型微调蒸馏语料底座与个人决策沙盘推演) · [`GOVERNANCE_AND_CHANNELS.md`](docs/zh-CN/GOVERNANCE_AND_CHANNELS.md)）。

</details>

---

## 检索架构设计：确定性词法底座 × 调用侧 Agent 语义扩展

很多人会问：「为什么核心不强绑本地向量数据库？」——这是有意识的三层解耦设计：

1. **第一层 · 确定性本地词法底座（默认常开、零成本）**：双 SQLite FTS5 索引（`fts5.sqlite` 专注不可变 `01-记忆层`，`upper_fts.sqlite` 专注受控 `02-上层空间`），支持中文 2-gram 自动降级与**双池人声防稀释**（人类原声 `user`/`note` 保护池与全局池并行初筛，防止长 AI 回复淹没短句原话）。毫秒级、零 API 费用、零幻觉、100% 可复现。
2. **第二层 · 调用侧 Agent 语义拆词扩展（现已通过 MCP 生效）**：模糊表达、换词回忆与跨语言概念理解被有意放在**正在与你对话的前沿大模型 Agent 一侧**——Agent 理解你的真实意图后，自动拆分为多组中英同义/概念词，经 `sb_recall(queries=[...])` 单次服务端合并去重并按权威排序返回。既复用你本来就在用的顶级模型理解力，又彻底省去本地常驻 Embedding 模型与向量库的运维税。
3. **第三层 · 可插拔派生向量契约（按需扩展、随时可重建）**：统一返回契约已预留 `engine: fts | hindsight | hybrid`（并内置单向派生桥）。对有超大规模纯模糊语义发现需求的用户，未来可随时外挂本地向量缓存于 `.runtime/state/`，绝不污染纯文本真源。

*坦诚说明取舍边界*：完全脱机且不经 Agent 拆词时，纯词法底座的跨概念模糊发现能力弱于专用向量库；多词扩展效果也依赖调用侧 Agent 的拆词质量。换来的回报是零 Embedding 依赖税、零模型锁定、3 ms 级 P50 检索与可逐字核验的精确坐标链。

---

## 系统架构与三层渐进骨架

<details>
<summary><strong>点击展开完整架构图与三层目录几何</strong></summary>

```mermaid
flowchart TB
    CP["00-原则层 (跨层控制面)<br/>运行时只读 · 人类慢通道审慎修订"]

    subgraph H["个人数字资产与采集源"]
        S1["主流 AI 宿主 (首批打磨完善的骨干入口)<br/>claude_code · codex · agy · dsh · workbuddy · qwen"]
        S2["笔记、归档、生活指标流与 DIY<br/>apple_notes · markdown_archive · dialogue · streams.toml · append · ingest-jsonl · local:&lt;slug&gt;"]
    end

    subgraph L1["第一层 · 01-记忆层 (唯一不可变底座)"]
        M["sb-mem-v2 纯文本 Markdown<br/>4 核心仓 (对话 / 随手记 / 文章与日记 / 资料与索引) + DIY 客观生活流<br/>只追加不改写 · 精确 rel_path#entry_id 坐标 · 前缀 SHA-256 防篡改链"]
    end

    subgraph L2["第二层 · 02-上层空间 (可重算与受控空间)"]
        ST["事实与状态 state/<br/>SQLite FTS5 · 实时偏好 · 活备忘录 live-notes · 多尺度时间轴"]
        CG["个人认知 cognition/<br/>5 态相对权威 (代码硬锁 AI=auto) · 待验假设池"]
        SG["防呆与复盘 safeguards/<br/>复盘台账 · 活清单 · 完整性核验 · 晋升候选队列"]
        EX["数字资产与可选空间<br/>assets/ (asset://) · media:// · knowledge/ · leverage/"]
    end

    subgraph MCP["统一召回层与三通道 MCP (纯标准库)"]
        PR["5 个统一语义原语<br/>sb_brief · sb_recall · sb_preflight · sb_trace · sb_capture"]
        CH["本地 stdio MCP · --remote HTTPS 代理 · 无状态 Streamable HTTP POST /mcp"]
    end

    S1 --> M
    S2 --> M
    S2 -. "可变草稿镜像" .-> ST
    CP -. "约束" .-> L1
    CP -. "约束" .-> L2
    M --> ST
    M --> CG
    M --> SG
    ST --> PR
    CG --> PR
    SG --> PR
    EX --> PR
    M --> PR
    PR --- CH
```

- **默认核心骨架（`vault/`，本地独享，永久 Git 忽略）**：
  - `00-principles/`（中文映射 `00-原则层/`）：空白无价值观预填的 `00-personal-principles.md`、仅含数据边界铁律的 `00-agent-rules.md`（用户自有全局规则始终优先）、`sub-principles/INDEX.md`。
  - `01-memory/`（`01-记忆层/`）：4 个核心文本仓（`dialogue/`、`notes/`、`writings/`、`references/`）+ `attachments/` + 通过 `streams.toml` 按需开启的客观生活/健康/指标流。
  - `02-spaces/`（`02-上层空间/`）：3 个开箱核心模块 —— `state/`（FTS5、实时偏好、活备忘录 `live-notes/`、多尺度时间轴）、`cognition/`（5 态相对权威与待验假设池）、`safeguards/`（复盘台账、活清单、晋升候选队列）。
- **按需解锁的可选空间**：`02-spaces/assets/`（`asset://` 外置生产资产台账）、`02-spaces/knowledge/` 与 `02-spaces/leverage/`（放入 Markdown 即自动纳入上层索引）。
- **`.runtime/`（本地运行态，永久 Git 忽略）**：游标、跨平台文件锁、SQLite 索引、防篡改链、纯元数据日志与本地可选覆盖配置（`.runtime/paths.local.toml`、`.runtime/privacy_patterns.local.toml`、`.runtime/models.env`）。

</details>

| 维度 | 纯文件派（`MEMORY.md` / Obsidian） | Markdown + 向量 MCP（如 `basic-memory`） | Agent 记忆服务（`mem0` / `Zep` / `Letta`） | 封闭 Lifelog / 云端应用 | **SecondBrain** |
| --- | --- | --- | --- | --- | --- |
| **核心定位** | 手工笔记文件夹 | 面向 MCP 的 Markdown 知识图谱笔记库 | 服务于 Agent 的外挂记忆层 | 绑定厂商的云端孤岛 | **面向个人的终身记忆、知识与数字资产微内核** |
| **唯一真源** | 纯 Markdown | 可编辑 Markdown + SQLite/语义索引 | 向量/图数据库 + 摘要切片 | 闭源云端或专有库 | **只追加 `sb-mem-v2` Markdown + 前缀 SHA-256 防篡改账本** |
| **承载范围** | 靠人工整理 | Agent 经 MCP 编写的 Markdown 笔记与关联 | 需在应用内嵌 SDK 记对话 | 仅限自家生态 | **跨 AI 对话 + 笔记 + 活备忘录 + DIY 生活流 + `media://`/`asset://`** |
| **运行依赖** | 仅编辑器 | Python/uv + SQLite/ORM/MCP/向量相关包 | 重型 Python/Node/数据库/模型栈 | 闭源客户端 / SaaS | **纯 Python 3.9+ 标准库（0 第三方包）** |
| **认识论与人机写权** | 无（AI 易误覆盖笔记） | 单层可写笔记（AI 可自由改写） | 引擎自由改写记忆条目 | 应用内部控制 | **8 阶认识论 + 代码级写权硬锁（`00` 只读、`01` 只追加、`02` AI=`auto`）** |
| **跨机边缘访问** | 同步盘易冲突 | 本地 MCP / 文件同步 | 托管云 API | 绑定厂商账号 | **唯一主库三通道并存：SSH / `--remote` / `POST /mcp`** |

---

## 内置适配器与生态扩展矩阵

内置适配器按全球主流生态顺位排列；其余任意 AI 客户端、笔记软件、健康设备或导出源，均可通过 3 档免改内核 DIY 接口（`append`、`ingest-jsonl`、`.runtime/adapters/` `local:<slug>` 热插件或外部独立 `secondbrain-adapter-<tool>` 卫星仓）自由接入。

| 适配器 | 梯队定位 | `source_kind` | 跨平台与特性说明 |
| --- | --- | --- | --- |
| `claude_code` | **Tier 1 官方主力** | `stream` | macOS / Linux / Windows（`~/.claude/projects`、sidechain/meta/XML 降噪、字节偏移增量） |
| `codex` | **Tier 1 官方主力** | `stream` | macOS / Linux / Windows（Codex rollout JSONL、`commentary` -> `record`、无损 TOML MCP 合并） |
| `agy` | **Tier 1 官方主力** | `stream` | macOS / Linux / Windows（Antigravity `transcript_full.jsonl`、XML 拆包、完整插件包模板） |
| `dsh` | **Tier 1 官方主力** | `stream` | macOS / Linux / Windows（DeepSeek Harness 增量 JSONL + `.jsonl.zstd` 跨平台回退链） |
| `workbuddy` | **Tier 1 官方主力** | `stream` | macOS / Windows（WorkBuddy 5.13+ 解包、摘要/定时降噪、自动识别 Windows 内置 Python） |
| `qwen` | **Tier 1 官方主力** | `stream` | macOS / Linux / Windows（Qwen Code JSONL、`noise.py` 降噪、字节偏移增量、MCP 合并） |
| `apple_notes` | **Tier 1 官方辅助** | `snapshot_diff` | macOS 只读 JXA + 离线 JSON；同时支持 `sink="live_notes"`（可变原地镜像 + 单向封存）与 `sink="local"` |
| `markdown_archive` | **Tier 1 官方辅助** | `batch_import` | 跨平台历史 Markdown 归档批量导入（预打开隐私门禁、真实创作日期回正、`media://` 指针） |
| `dialogue` | **Tier 1 官方通用** | `stream` | 跨平台通用 JSONL 对话适配器（`GenericDialogueAdapter`） |
| `sb_day1` | **Tier 1 历史兼容** | `stream` | 早期 Day-1 Markdown 归档导入兼容 |
| `gemini` | **内置实验（Best-Effort）** | `stream` | 实验级 Gemini 导出适配器（不阻塞内核发版） |
| `grok` | **内置实验（Best-Effort）** | `stream` | 实验级 Grok 归档适配器（不阻塞内核发版） |
| `local:<slug>` | **DIY / 外部卫星插件** | 任选 4 类 | 放入 `.runtime/adapters/<slug>.py` 或独立卫星仓 `secondbrain-adapter-<tool>`，内置 `check-adapter` 沙盒自检 |

*（`--install-mcp` 同时原生支持 **Cursor** 的 MCP 接入配置。）*

---

## 可复现零模型工程压测基准（1 万条 & 10 万条双规模实测）

以下数据均由本机实跑 `python3 scripts/bench.py` 测得（零第三方包、零 LLM 调用、隔离临时沙盒、合成中英双语 `sb-mem-v2` 语料 + 14 篇上层文档 + `ai-stop` 与受保护区防泄露探针）：

- **参考实测环境**：macOS（`Darwin` arm64）、Python `3.9.6`、SQLite `3.54.0` *（不同 CPU、磁盘 I/O、操作系统与 Python 版本耗时会有差异，欢迎直接在你本机复现）*

| 工程指标 | 10,000 条规模 | 100,000 条规模 |
| --- | --- | --- |
| 全量 FTS5 建索引 | **515.0 ms**（19,419 条/秒） | **4,331.9 ms**（23,084 条/秒） |
| 增量 FTS5 刷新（追加 50 条新记录） | **32.1 ms** | **51.1 ms** |
| 上层空间 FTS5 建索引（14 篇文档） | **23.4 ms** | **23.4 ms** |
| `01-记忆层` SHA-256 前缀防篡改链初始化 / 全库校验 | **18.6 ms / 20.7 ms** | **17.7 ms / 24.7 ms** |
| FTS5 检索延迟（P50 / P95，40 次查询） | **2.05 ms / 11.03 ms** | **2.16 ms / 57.01 ms** |
| `sb_recall` 多层召回延迟（P50 / P95，40 次查询） | **3.01 ms / 12.20 ms** | **3.13 ms / 59.69 ms** |
| SQLite 磁盘占用（`fts5.sqlite` / `upper_fts.sqlite`） | **8.17 MiB / 64.0 KiB** | **79.77 MiB / 64.0 KiB** |
| Python 峰值追踪内存（`tracemalloc`） | **5.93 MiB** | **56.94 MiB** |
| 确定性双语关键词坐标召回（`hit@1` / `hit@5` / `MRR`，20 组中英查询） | **100.0% / 100.0% / 1.0000** | **100.0% / 100.0% / 1.0000** |
| `ai-stop` 与受保护区泄露数 | **0 / 0** | **0 / 0** |

*口径说明*：上方 `hit@1` / `MRR` 衡量的是 20 组双语确定性关键词的精确坐标召回工程回归精度，不用于宣称无模型语义泛化能力。

随时在你的本机一键复现两档规模：

```bash
python3 scripts/bench.py --entries 10000
python3 scripts/bench.py --entries 100000
```

---

## 许可证、安全边界与开放生态治理

- **开源许可证**：[GNU Affero General Public License v3.0（`AGPL-3.0`）](LICENSE)。
  - *协议适用边界说明*：个人本地自用或自行修改且不对外分发或提供网络服务，**不产生任何源码披露义务**；`sb-mem-v2` 纯文本格式、CLI（`append` / `ingest-jsonl`）与 MCP 协议均为开放的进程/协议边界，跨这些边界对接的独立外部工具属于独立程序。
- **安全与隐私模型**：详见 [`SECURITY.md`](SECURITY.md)（含正则脱敏边界坦诚声明、自定义 `.runtime/privacy_patterns.local.toml` 扩展规则与办公电脑隔离指南）。
- **微内核 × 开放生态治理**：详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。为保证核心微内核长期精简、架构自洽且零依赖，内核演进由维护者统一把控；**非常欢迎 Bug 修复、安全报告、文档/测试完善、设计 RFC Issue 以及外围生态扩展**。各类长尾数据源适配器（健康设备、笔记软件、特色宿主等）欢迎以独立 `secondbrain-adapter-<tool>` 卫星仓形式自由二开，经 `check-adapter` 验真后可提交链接纳入社区生态名录。
- **社区交流与反馈入口**：
  - **日常问答、想法讨论与晒 DIY 扩展/适配器**：[GitHub Discussions](https://github.com/lever-lab/secondbrain/discussions)
  - **Bug 反馈、新适配器需求与设计 RFC**：[GitHub Issues](https://github.com/lever-lab/secondbrain/issues/new/choose)
  - **提交代码/文档/测试与生态链接**：[GitHub Pull Requests](https://github.com/lever-lab/secondbrain/pulls)（规范见 [`CONTRIBUTING.md`](CONTRIBUTING.md)）
  - **安全与隐私漏洞（仅限私密报告）**：[GitHub 私密漏洞报告](https://github.com/lever-lab/secondbrain/security/advisories/new)（切勿提公开 Issue）
- **跨平台支持与 CI 校验说明**：软件原生支持 **macOS / Linux / Windows**（纯 Python 3.9+ 标准库）。macOS 为项目主力原生开发环境，全量测试与基准均在 macOS 原生持续实测通过；公开仓 push 自动 CI（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）当前运行 **Linux（Python 3.9 / 3.12 含 `age`）、Windows（Python 3.12）与离线 Docker Cleanroom**，macOS 云端工作流独立保留于 [`.github/workflows/ci-macos.yml`](.github/workflows/ci-macos.yml)（`workflow_dispatch` 手动触发），待新建组织 macOS runner 配额稳定后合回自动触发。
- **明确 Non-Goals**：不追逐依赖 LLM-as-judge 的学术榜单刷分；核心不强绑本地向量数据库常驻服务；不做重型云端 SaaS 或多人团队多租户；不将 OS 专属不可变文件标志强塞进默认上手路径。

## 文档导航

托管在线文档站：**[https://lever-lab.github.io/secondbrain/README.zh-CN/](https://lever-lab.github.io/secondbrain/README.zh-CN/)**（英文主站：[https://lever-lab.github.io/secondbrain/](https://lever-lab.github.io/secondbrain/)）。全仓文档保持 1:1 中英双语对称（**默认英文主版**，简体中文伴侣版位于 `docs/zh-CN/`）：

- [`docs/zh-CN/USE_CASES.md`](docs/zh-CN/USE_CASES.md) — 高频使用场景与快速实战（Claude Code/Cursor/Codex 共享本地记忆、零 API 费检索、聊天记录防篡改归档、办公电脑远程隔离）
- [`docs/zh-CN/COMPARISONS.md`](docs/zh-CN/COMPARISONS.md) — 横向方案客观对比（vs `mem0`、`Zep`、`Basic Memory`、Obsidian MCP、官方记忆 MCP、静态 `MEMORY.md`）
- [`docs/zh-CN/AGENT_ONBOARDING.md`](docs/zh-CN/AGENT_ONBOARDING.md) — AI 一句话确定性自举装机与无损 MCP 合并指南
- [`docs/zh-CN/USER_MANUAL.md`](docs/zh-CN/USER_MANUAL.md) — 随开发同步演进的用户使用与维护手册（含第 4 部分进阶能力速览）
- [`docs/zh-CN/ADAPTER_AND_DIY_GUIDE.md`](docs/zh-CN/ADAPTER_AND_DIY_GUIDE.md) — `sb-mem-v2` 格式规范、3 档 DIY 接口与 `check-adapter` 自检
- [`docs/zh-CN/INTERFACES.md`](docs/zh-CN/INTERFACES.md) — 核心接口、MCP、HTTP 与周期作业契约总表
- [`docs/zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](docs/zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md) — 两层数据 + 跨层控制面架构与红线
- [`docs/zh-CN/HARDENING.md`](docs/zh-CN/HARDENING.md) — 三平面 `PlanePolicy`、跨平面流转、渐进式 `soft`/`hard` OS 封存与生命周期 GC
- [`docs/zh-CN/DEPLOYMENT.md`](docs/zh-CN/DEPLOYMENT.md) — 单机/多机部署、自建中继模板（`templates/relay/`）与搬家指南
- [`docs/zh-CN/ROADMAP.md`](docs/zh-CN/ROADMAP.md) — 三条黄金闭环、`v0.2.x` 已交付基线、非目标边界与 `v0.2.x+` / `v0.3+` 方向
- [`docs/zh-CN/README.md`](docs/zh-CN/README.md) — 文档总索引（含按场景解锁路由表、全部模块规范、ADR 与历史归档）
- [`CHANGELOG.md`](CHANGELOG.md) — 版本发布记录
