[English](../AGENT_ONBOARDING.md) | 简体中文

# AI 一句话引导装机指南

将本指南交给任意编码 Agent（**Claude Code、Codex、Antigravity、DSH、WorkBuddy、Qwen Code 或 Cursor**），即可在守住隐私与确定性红线的前提下，通过确定性自举 CLI 一站式完成个人 SecondBrain 本地冷启动。

- **在线文档站**：[https://lever-lab.github.io/secondbrain/docs/zh-CN/AGENT_ONBOARDING/](https://lever-lab.github.io/secondbrain/docs/zh-CN/AGENT_ONBOARDING/)
- **公开仓库地址**：`https://github.com/lever-lab/secondbrain.git`
- **PyPI / `pipx` 安装**：`pip install lever-secondbrain` / `pipx install lever-secondbrain`（提供统一 `secondbrain` 总命令与 5 个快捷命令 `secondbrain-init`、`secondbrain-mcp`、`secondbrain-health`、`secondbrain-capture`、`secondbrain-recall`；默认使用当前工作目录 CWD，或通过 `--root PATH` / `SECONDBRAIN_ROOT` / `SB_REPO_ROOT` 指定）
- **无 `git` 压缩包下载地址（Windows / 精简环境）**：`https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip`
- **前置条件**：**Python 3.9+ 标准库**（零第三方 `pip` 包；macOS 为主力原生开发环境并持续运行全量测试与基准，公开 push 自动 CI 覆盖 Linux Python 3.9 / 3.12、Windows Python 3.12 与离线 Docker Cleanroom，另提供独立手动 `.github/workflows/ci-macos.yml`）以及 `git`（或上方压缩包；Linux 极简环境请先确保已安装 `python3` 与 `git`）。若需可编辑安装（`pip install -e .`），需 `pip >= 21.3`（PEP 660；老版本 macOS `/usr/bin/python3` 请先运行 `python3 -m pip install --upgrade pip`）。
- **Cursor 说明**：`--install-mcp cursor` 可直接接入 MCP 读写与闪念捕获；自动对话日志采集目前面向六大主力宿主（`claude_code`、`codex`、`agy`、`dsh`、`workbuddy`、`qwen`）或按格式 DIY 接入。

## 核心交互协议：「双向门全自动跑到头，单向门只确认 1 次」

1. **所有只读与双向门准备工作静默全自动跑完（不反复打断用户）**：
   - 克隆或解压仓库并进入仓库根目录。
   - 环境自检与幂等骨架建库（`lever_secondbrain.runtime.init --json`）。
   - 只读探测本机六大主力宿主已有真实历史日志（`lever_secondbrain.runtime.init --discover-summary --json`）。
   - 为 **Agent 当前自身所属宿主** 预览无损合并 MCP 配置（`lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run --json` —— stdout/JSON 预览自动脱敏第三方 MCP 密钥）。
   - 预览内置每 2 分钟后台自动增量采集调度器（`lever_secondbrain.runtime.init --install-scheduler --dry-run --json` —— macOS launchd plist / Linux 带标记 crontab 区块 / Windows 无黑框 `pythonw.exe` 计划任务）。
2. **在执行写外部宿主配置、写采集源或开启定时任务前，汇总半屏清单请用户集中确认 1 次**：
   - 展示探测到的本机日志源、文件数、估算体积与脱敏样例预览。
   - 若返回 `large_history_hint`，主动提供可选 `--since-days 30` 渐进首灌护栏（更早历史后续按需补灌）。
   - 若返回 `recommended_mode == "empty_local_history"`（全新机器无本地历史），主动引导选择隔离沙盒 `--demo`（仅写 `.runtime/demo-vault/`，绝不污染真实 `vault/`）或直接接通 MCP 从下一条对话起积累。
   - **必提醒：内核固定双轨机制、分流由用户 DIY**：接入任何可编辑笔记应用或本地文档目录（如苹果备忘录、本地 Markdown 文件夹）前，必须主动提醒并请用户选择永久锁定进不可变 `01-记忆层/`（`sink = "local"`）还是归入可变活动层 `02-上层空间/`（`sink = "live_notes"` / `asset://`，按需经 `freeze_folders` 或 `state.cli live-notes freeze` 单向封存）。
   - 展示 `--install-mcp HOST_NAME --dry-run` 的目标配置文件路径、完整保留的原其他 MCP 列表、备份计划（首次落 `.bak`，后续重复 `--apply` 写带时间戳 `.bak.<时间戳>` 绝不覆盖首次原备份）与已脱敏 diff。
   - **内置每 2 分钟后台自动增量采集闭环（默认标配）**：展示 `--install-scheduler --dry-run` 预览结果（目标 plist / crontab 区块 / Windows 计划任务命令，每 2 分钟执行 `capture tick --with-index`，随时可通过 `--uninstall-scheduler --apply` 干净卸载）。
   - **一并确认宿主规则与技能接入**：在同一份确认清单中询问是否顺手将 1 句路标规则贴入宿主全局规则、并将 4 个技能目录（`secondbrain`、`secondbrain-memory`、`cognition-extract`、`spec-handoff`）接入宿主技能目录（macOS/Linux 用软链，Windows 无软链权限时直接复制目录）。
3. **获得用户一次拍板后，全自动执行 `--apply` 并完成验真闭环。**

## 引导 Agent 必守安全红线

1. `vault/` 与 `.runtime/` 为本地忽略目录，绝不提交进 Git 仓库。
2. 绝不全盘盲扫磁盘或隐私目录；仅调用 `lever_secondbrain.runtime.init --discover-summary` 与 `lever_secondbrain.capture.cli discover`。
3. 严禁手工直接改写或覆盖用户的宿主 MCP 配置文件；必须通过 `lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run` → `--apply`（磁盘原件 100% 保留原有其他 MCP 与密钥，stdout/JSON 预览自动脱敏其他 MCP 密钥，写前保留首次 `.bak` 不覆盖并原子替换）。
4. 密钥、令牌与密码绝不打印在终端、日志或聊天中。
5. `--demo` 仅写入 `.runtime/demo-vault/`，绝不写入真实 `vault/`（代码层强校验拦截）。

## 确定性自举安装流程

> **Shell 与占位符提醒**：以下命令兼容 macOS/Linux `bash`/`zsh` 与 Windows PowerShell。执行前务必将全大写占位符（`HOST_NAME`、`REPO_ROOT`、`MACHINE_ID`）替换为实际值——**Windows PowerShell 与 `cmd` 中切勿保留尖括号 `<>` 或竖线 `|`**（会被当作重定向/管道符直接报错）。

### 阶段 0：解析 Python 与获取仓库源码

- **安装包模式（`pip` / `pipx`，无需克隆源码）**：
  - 执行 `pipx install lever-secondbrain`（或 `pip install lever-secondbrain`），进入你的目标个人库目录（或设置 `SECONDBRAIN_ROOT` / `SB_REPO_ROOT` / 传递 `--root PATH`），下文阶段 1–4 的 `python3 -m lever_secondbrain.<模块>` 均可直接替换为 `secondbrain <子命令>`（`secondbrain init`、`secondbrain capture`、`secondbrain recall`、`secondbrain safeguards`、`secondbrain health`、`secondbrain hook`）。
  - 注意：在 wheel/`pipx` 安装态下，`secondbrain` 默认操作**当前工作目录（CWD）**，绝不写入 `site-packages/`；若使用 `pip install -e .` 可编辑安装，需先保证 `pip >= 21.3`。
- **macOS / Linux（`git clone`）**：确认 `python3 --version`（>= 3.9）与 `git --version` 后直接克隆：
  ```bash
  git clone https://github.com/lever-lab/secondbrain.git
  cd secondbrain
  ```
- **Windows**：**不要盲目一上来就敲 `python3`**——许多 Windows 机器的 `python` 与 `python3` 都指向 `AppData\Local\Microsoft\WindowsApps\` 下的微软商店假占位符，直接执行会报错或弹商店窗口。请按以下顺序探测真实解释器 `PY`（跳过任何 `WindowsApps` 占位路径），并将下文命令中的 `python3` 替换为 `PY`：
  1. `python --version`（确认退出码为 `0`、真实路径不在 `WindowsApps` 下且版本 >= 3.9）
  2. `py -3 --version`
  3. WorkBuddy 内置 Python：`%USERPROFILE%\.workbuddy\binaries\python\versions\*\python.exe` 或 `C:\Program Files\WorkBuddy\versions\*\resources\vendor\python\python.exe`
  - **Windows 未装系统 `git`？** 可直接使用 WorkBuddy 内置的 `%USERPROFILE%\.workbuddy\binaries\PortableGit\bin\git.exe`，或用 PowerShell 直接下载并解压仓库压缩包：
    ```powershell
    Invoke-WebRequest -Uri "https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip" -OutFile "secondbrain.zip"
    Expand-Archive -Path "secondbrain.zip" -DestinationPath "." -Force
    Set-Location "secondbrain-main"
    ```
  - **边缘机全盘无 Python？** 本地建主库时可执行一次 `winget install Python.Python.3.12`；若仅作为边缘客户端连已有主库，可直接走**零 Python 远程无状态 Streamable HTTP `POST /mcp`**（见 [`DEPLOYMENT.md`](DEPLOYMENT.md)）。

### 阶段 1：双向门自动准备（静默执行）

将 `HOST_NAME` 设为 **Agent 当前自身所属宿主**（`claude_code`、`codex`、`agy`、`dsh`、`workbuddy`、`qwen` 或 `cursor`）：

```bash
# 1. 环境自检与幂等骨架建库（绝不覆盖已有用户文件；中文目录加 --lang zh-CN）
python3 -m lever_secondbrain.runtime.init --lang zh-CN --json

# 2. 只读探测本机六大主力宿主（claude_code / codex / agy / dsh / workbuddy / qwen）真实日志
python3 -m lever_secondbrain.runtime.init --discover-summary --json
# 如日志位于自定义目录或外接盘，可显式指定 --scan-root：
python3 -m lever_secondbrain.runtime.init --discover-summary --scan-root /path/to/custom/root --json

# 3. 为当前宿主预览无损且已脱敏的 MCP 配置合并（默认 --dry-run，零写盘）
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run --json
# 如需纯手工片段兜底：
python3 -m lever_secondbrain.runtime.init --print-mcp HOST_NAME

# 4. 预览默认内置每 2 分钟后台自动增量采集调度器（默认 --dry-run，不修改系统定时任务）
python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run --json
```

> **Windows 与 WorkBuddy 提示**：`lever_secondbrain.runtime.init` 在 Windows 上会自动探测 WorkBuddy 内置 Python（`%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\python.exe` 或 `C:\Program Files\WorkBuddy\...\vendor\python\python.exe`）并安全转义 JSON/TOML 路径；所有核心 CLI 均已内置 UTF-8 控制台兜底（`lever_secondbrain/runtime/stdio.py`），避免中文 Windows GBK 终端编码崩溃。

### 阶段 2：1 次集中确认清单

向用户展示简洁半屏汇总，一次确认全部 7 项：
1. 环境诊断（`core_mode_ready`、`fts5_available`、`models_env_configured` —— 明确说明未配外置模型也可直接绿色运行核心闭环）。
2. 发现的本机日志源与脱敏预览（或 `empty_local_history` 时是否先体验 `--demo` 隔离沙盒）。
3. 若触发大体积历史提示：确认首次是否加 `--since-days 30` 快速首灌。
4. 涉及可编辑笔记/文件夹源时：确认走不可变 `01-记忆层/`（`sink = "local"`）还是活动可变 `02-上层空间/`（`sink = "live_notes"` / `asset://`）。
5. 当前宿主 `HOST_NAME` 的目标 MCP 配置路径、保留的原有 MCP 名称、备份路径与已脱敏 `--dry-run` diff。
6. 默认标配的每 2 分钟后台自动增量采集调度器（`--install-scheduler --dry-run` 预览：macOS launchd plist / Linux 带标记 crontab 区块 / Windows 无黑框 `pythonw.exe` 计划任务；随时可 `--uninstall-scheduler --apply` 安全卸载）。
7. 是否一并将 1 句路标规则贴入宿主全局规则，并将 4 个技能接入宿主技能目录（macOS/Linux 用软链；Windows 支持软链或直接复制目录）。

### 阶段 3：确认后执行落地与全链路验真

> **零历史守卫（`discovered_count == 0`）**：先检查阶段 1 `--discover-summary --json` 返回的 `discovered_count`。**仅当 `discovered_count > 0` 或 `.runtime/capture_sources.toml` 已存在时**才执行 `capture tick --with-index` 与 `--install-scheduler --apply`（`discovered_count == 0` 时 `discover --write-config` 会安全跳过写盘）；若新机器 `discovered_count == 0` 且尚无配置文件，跳过 `tick` 与 `--install-scheduler`（否则 `tick` 会因缺少配置返回退出码 `2` `config_missing`），仅执行 `recall index`、`safeguards integrity init`、`--install-mcp` 与 `health`，并引导用户运行 `--demo` 或从下一条 MCP 对话开始积累。

```bash
# 1. 探测并在发现日志源时写入 capture_sources.toml（已有配置默认绝不覆盖，除非加 --force）；
#    当 discovered_count > 0 或解析出的 config_path 已存在时执行首次增量采集 + FTS5 索引
#    （大体积渐进首灌可给 tick 加 --since-days 30）
DISCOVER_JSON="$(
  python3 -m lever_secondbrain.capture.cli discover --write-config --machine "MACHINE_ID" --json
)"
DISCOVERED_COUNT="$(
  printf '%s' "$DISCOVER_JSON" \
    | python3 -c 'import json, sys; print(int(json.load(sys.stdin).get("discovered_count", 0)))'
)"
CONFIG_PATH="$(
  printf '%s' "$DISCOVER_JSON" \
    | python3 -c 'import json, sys; d = json.load(sys.stdin); print(d.get("config_path") or "")'
)"
if [ "$DISCOVERED_COUNT" -gt 0 ] || { [ -n "$CONFIG_PATH" ] && [ -f "$CONFIG_PATH" ]; }; then
  python3 -m lever_secondbrain.capture.cli tick --with-index --json
fi

# 2. 建立上层空间独立索引 & 01-记忆层创世防篡改指纹基线
python3 -m lever_secondbrain.recall.cli index --json
python3 -m lever_secondbrain.safeguards.cli integrity init --json

# 3. 正式无损写入宿主 MCP 配置（保留首次 .bak 备份不覆盖 + 原子替换；磁盘其他 MCP 密钥原样无损）
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --apply --json

# 4. 若 discovered_count > 0（或解析出的 config_path 已存在）且用户阶段 2 未跳过：
#    开启并验活每 2 分钟后台自动增量采集闭环
#    （后续随时可干净卸载：python3 -m lever_secondbrain.runtime.init --uninstall-scheduler --apply --json）
if [ "$DISCOVERED_COUNT" -gt 0 ] || { [ -n "$CONFIG_PATH" ] && [ -f "$CONFIG_PATH" ]; }; then
  python3 -m lever_secondbrain.runtime.init --install-scheduler --apply --json
fi

# 5. 全绿只读体检（无 .runtime/models.env 同样呈绿色 OK）与 SessionStart 钩子验证
#    （将 REPO_ROOT 替换为工作区/仓库绝对路径；pip/pipx 安装态可直接运行 `secondbrain hook --format json`）
python3 -m lever_secondbrain.runtime.health --recent-reads 10
python3 scripts/hook_session_start.py --root "REPO_ROOT" --format json
```

如用户在阶段 2 已确认，同步补齐其余自动读取层（详见 [`USER_MANUAL.md`](USER_MANUAL.md) 第 1 部分）：
- **1 句路标规则**：将 [`../../templates/plugins/signpost-rule.zh-CN.md`](../../templates/plugins/signpost-rule.zh-CN.md) 贴入宿主常驻全局规则。
- **按需技能包**：将 `skills/secondbrain/`、`skills/secondbrain-memory/`、`skills/cognition-extract/` 与 `skills/spec-handoff/` 软链接到宿主技能目录。**Windows 提示**：若未开启开发者模式或无管理员权限导致创建软链失败，直接复制这 4 个目录到宿主技能目录即可（后续拉取更新后再覆盖同步）。
- **插件包与多宿主样例**：参考 [`../../templates/plugins/agy-secondbrain/README.md`](../../templates/plugins/agy-secondbrain/README.md) 或 [`../../templates/plugins/host-mcp-examples.json`](../../templates/plugins/host-mcp-examples.json)（覆盖 `dsh`、`codex`、`claude_code`、`cursor`、`workbuddy`、`qwen` 及 SSH / `--remote` / Streamable HTTP 模板）。

### 阶段 4：零历史隔离沙盒体验（`--demo` / `--clean-demo`）

```bash
# 仅在 .runtime/demo-vault/ 运行，绝不写入真实 vault/
python3 -m lever_secondbrain.runtime.init --demo --json

# 随时一键安全清理隔离沙盒
python3 -m lever_secondbrain.runtime.init --clean-demo --json
```

### 阶段 5：Day-2 按需扩展（仅在用户需要时开启）

- **夜间/周度/月度维护闭环与加密冷备**：按 [`DEPLOYMENT.md`](DEPLOYMENT.md) 接入 `scripts/jobs/{nightly,weekly,monthly}.sh`，并复制 `templates/runtime/backup.example.toml` 至 `.runtime/backup.toml`，按 [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) 完成加密冷备与隔离沙盒还原演练。
- **可选外置模型**：按 [`MODEL_CONFIG.md`](MODEL_CONFIG.md) 创建仅当前用户可读的 `.runtime/models.env`（macOS/Linux 执行 `chmod 600`；Windows 通过文件属性/NTFS ACL 仅保留当前用户读写权限，支持任意 OpenAI 兼容接口与本地 Ollama，支持通用 `SB_MODEL_*_HEADERS`），或走宿主订阅模式 `prepare`/`apply`。
- **自定义行业脱敏规则**：复制 `templates/runtime/privacy_patterns.example.toml` 至 `.runtime/privacy_patterns.local.toml`（详见 [`../../SECURITY.md`](../../SECURITY.md)）。
- **公网中继与跨机远程访问**：按 [`DEPLOYMENT.md`](DEPLOYMENT.md) 部署 `templates/relay/`（TLS 443 Caddy / Nginx / frp）或 SSH 隧道，实现零 Python 边缘机 `POST /mcp` 与办公电脑只读隔离。
- **外挂多媒体（`media://`）与外部资产台账（`asset://`）**：复制 `templates/runtime/media_mounts.example.toml` 或 `templates/runtime/assets_mounts.example.toml` 至 `.runtime/`。
