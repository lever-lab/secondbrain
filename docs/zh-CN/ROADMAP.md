[English](../ROADMAP.md) | 简体中文

# SecondBrain 公开工程路线图

> 本文档说明 SecondBrain 微内核的运行闭环、`v0.2.x`（含 `v0.2.1` 系统加固与全生命周期 GC）已交付基线、明确的非目标边界，以及面向 `v0.2.x+` / `v0.3+` 的开放演进方向（总导航见 [文档中心](README.md)）。

---

## 一、核心工程架构：三条黄金闭环 + 一个只读体检入口

SecondBrain 坚持「**微内核极简稳定 × 外围生态自由扩展**」，将所有日常运行收敛为三条清晰、零第三方依赖的确定性闭环：

1. **闭环 1 · 增量采集与本地秒搜（零模型）**：`scripts/capture_tick.sh` / `lever_secondbrain.capture.cli tick --with-index` 完成跨宿主对话、笔记与自定义流的增量采集，凡有新条目写入即触发增量 FTS5 索引（零滞后）。
2. **闭环 2 · 夜间收尾与数据底线（统一锁台账）**：`scripts/jobs/nightly.sh` 通过 `scripts/run_locked_job.sh` 顺序执行 `capture-scan` → `views build` → `safeguards daily-review` → `safeguards promote-scan` → `fts-index` → `upper-index` → `integrity-check`（`01-memory` 前缀 SHA-256 防篡改检查点，遇篡改/断链 fail-closed 返回退出码 `3`）→ 条件 `backup`（`tar + zstd/gzip + age` 公钥加密冷备），状态统一落盘 `.runtime/state/jobs_status.json`。
3. **闭环 3 · 低频认知沉淀与资产巡检**：`scripts/jobs/weekly.sh`（可选个人认知提炼，支持 API 或宿主订阅 `prepare`/`apply` 双模式）与 `scripts/jobs/monthly.sh`（`safeguards monthly-audit` → `views rollup-milestones` → `assets-audit` → `media-audit`）。
4. **唯一只读观测入口**：`python3 -m lever_secondbrain.runtime.health --recent-reads 10`（严格只读、不改盘、兼容 `0555` 沙盒）。

---

## 二、`v0.2.x` 已交付基线（至 `v0.2.1` 加固与全生命周期 GC）

| 能力域 | 已交付核心能力 |
| --- | --- |
| **双层主权底座与控制面** | `00-principles/`（运行时只读）+ `01-memory/`（`sb-mem-v2` 只追加纯文本、4 核心仓 + `streams.toml` DIY 客观流、无状态双射防撞车转义、精确 `rel_path#entry_id` 坐标）+ `02-spaces/`（`state`、`cognition`、`safeguards` 及可选 `assets`/`knowledge`/`leverage`） |
| **纯标准库跨平台内核** | Python 3.9+ 纯标准库（0 第三方运行包），统一 `secondbrain` 调度总入口 + 5 个 `secondbrain-*` 快捷命令、统一 `repo_root_of()`（`--root` / `SECONDBRAIN_ROOT` / `SB_REPO_ROOT` / wheel 下默认 CWD）、跨 macOS / Linux / Windows 原生文件锁（`lever_secondbrain/runtime/filelock.py`）、Python 3.9/3.10 全功能递归下降 TOML 回退解析器、AST 零依赖门禁、跨平台内置后台定时采集管理（`--install-scheduler` / `--uninstall-scheduler`，`v0.1.2` 起支持自动替换旧 `v0.1.0` `engine.*` plist/crontab/任务），以及覆盖 Linux（3.9 & 3.12）、Windows（3.12）与离线 Docker 洁净室的自动 CI（macOS 原生主力开发环境持续实测，并保留独立手动工作流 `.github/workflows/ci-macos.yml`） |
| **两层检索与统一读面** | 双 SQLite FTS5（`fts5.sqlite` + `upper_fts.sqlite`）、中文 2-gram 自动降级、人类原声防稀释双池、调用侧 Agent 批量同义词服务端合并（`queries=[...]`）、5 语义原语（`sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace`、`sb_capture`）与纯元数据调用审计 |
| **三通道 MCP 与多端接入** | 本地 `stdio` MCP、`--remote` HTTPS 代理、无状态 Streamable HTTP `POST /mcp` + `/v1/*`（读写双 Token 分离、全 `Origin` 403 防重绑定、无查询词与 session ID 脱敏访问日志、`templates/relay/` 模板） |
| **人机写权硬分离与治理** | 认知五态相对权威（代码硬锁 `AI = auto`、`review-queue.md` 建议队列）、快慢双通道治理（`pref` 实时偏好 + `live-brief.md`、夜间只读 `promote-scan`）、`live-notes/` 活动备忘录镜像与单向封存 |
| **完整性、系统封存与纵深隐私防线** | `01-memory/` 前缀 SHA-256 防篡改指纹链（锚定加密冷备清单）、三平面 `PlanePolicy`（`immutable`/`curated`/`ephemeral`）与受控跨平面流转（`promote`/`suppress`/`unsuppress`/`extract-out`/`redact`）、渐进式可选 `soft`/`hard` OS 封存（`lever_secondbrain.runtime.seal`，含 macOS `UF_APPEND` / `uchg`）、可选 1.5 层策展 Git（`init-curated-git`）、统一 `privacy.py` 外发脱敏真源 + 可扩展 `.runtime/privacy_patterns.local.toml` 自定义行业正则、结构化 `ai-stop` / 受保护区全读链硬拦截、`age + zstd` 加密冷备与沙盒还原验真 |
| **全生命周期 GC 与检索韧性（`v0.2.1` 加固）** | `sb_trace(mode="daily")`（摘要 + `cutoff` 后增量 + 缺失自动 `live_fallback`）、有界 `mode="date"`（`50`/`500` + `group_by_session` + `session_summary`）、`views/builder.py` HTTP 重试 + 先脱敏后截断 + 写前坐标核验 + 策展区防覆盖保护、安全默认全局清理 GC（`lever_secondbrain.runtime.gc`）、无损 `last_user_sha256` 游标压缩、多代日志轮转，以及 `health` 只读 `planes`/`seal`/`gc` 可观测面板 |
| **多源采集、DIY 与一句装机** | 6 大主流宿主内置适配器（`claude_code`、`codex`、`agy`、`dsh`、`workbuddy`、`qwen`）+ `apple_notes` + `markdown_archive` + 3 档零改内核 DIY 扩展（`append` / `ingest-jsonl` / `local:` 热插件）+ `check-adapter` 沙盒校验 + `lever_secondbrain.runtime.init` 自举套件（含脱敏预览与首次 `.bak` 防覆盖） |

---

## 三、`v0.2.x+` / `v0.3+` 开放演进方向（按真实使用瓶颈驱动）

*（`v0.1.2` 已完成：`_is_managed_launchd_plist()` 自动兼容替换 `v0.1.0` `engine.*` plist、`load_local_adapter()` 与 `deploy_pull.sh` 旧版 `engine.*` 迁移提示，以及完整 `secondbrain` wheel 打包。）*

1. **个人数字资产流模板扩展（面向“完整个人”而非单一 AI 对话）**：
   - 提供健康/运动/睡眠/财务等客观 `streams.toml` + `ingest-jsonl` 标准接入样例与时间轴共轴可视化最佳实践；
   - 完善 `02-spaces/assets/`（`asset://`）与 `media://` 对音视频、图片及长期研究资料的轻量索引体验。
2. **主流自主个人 AI 助手与通用 Agent Harness 生态（含 OpenClaw）**：
   - 除既有编码型 IDE/CLI 宿主外，将 **OpenClaw** 等主流自主个人 AI 助手与通用 Agent Harness 生态纳入下一阶段官方原生采集适配器与 `--install-mcp` 支持路线，让非编码终端场景下的个人日常协作同样无缝沉淀到同一主权底座。
3. **外围卫星适配器生态与社区名录**：
   - 建立经过 `check-adapter` 验真的社区卫星适配器名录（`secondbrain-adapter-<tool>`），鼓励外部开发者零侵入扩展笔记软件、阅读器、浏览器剪藏与新兴 AI 宿主。
4. **可选派生本地向量缓存插件（严格可销毁重建）**：
   - 沿已预留的 `engine: fts | hindsight | hybrid` 契约，以纯可选插件形态探索轻量化本地语义向量缓存（绝不进入零依赖微内核、绝不改变 `01-memory/` 纯文本唯一真源）。
5. **跨机同步与边缘体验打磨**：
   - 进一步简化 Windows / macOS / Linux 多机混合环境下的边缘只读接入、断网兜底与迁移脚本（在已发布的 `pip install lever-secondbrain` / `pipx install lever-secondbrain` 之上继续优化）。
6. **对话采集源的项目/工作区白名单与黑名单过滤**：
   - 为主流 AI 编码宿主采集源增加按项目/工作区路径的白名单与黑名单过滤能力，更好适配办公电脑安全隔离与排除纯维护类低价值窗口。

---

## 四、明确的非目标（长期坚持的减法边界）

- **不引入强制外部数据库或常驻向量服务**作为核心运行前置条件；
- **不以重型 Web 后台、云端 SaaS 或多租户团队模式**稀释个人单人主权架构；
- **不靠修改底层核心堆砌长尾小众适配器**（统一通过 3 档 DIY 与外部卫星仓承接）；
- **不刷依赖 LLM-as-judge 摆动的学术记忆榜单**，只认零模型可复现工程基准（`scripts/bench.py`）与真实长期使用留存。
