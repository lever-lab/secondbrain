[English](../README.md) | 简体中文

# SecondBrain 文档中心

> **在线托管文档站**：[https://lever-lab.github.io/secondbrain/docs/zh-CN/](https://lever-lab.github.io/secondbrain/docs/zh-CN/)（英文主站：[https://lever-lab.github.io/secondbrain/](https://lever-lab.github.io/secondbrain/)）
>
> **全仓 1:1 中英双语对称策略**：仓库内全部文档保持**默认英文主版**（根目录、`docs/` 与 `docs/archive/`）与**1:1 简体中文伴侣版**（`README.zh-CN.md`、`docs/zh-CN/` 与 `docs/archive/zh-CN/`），由 `lever_secondbrain/tests/check_boundaries.py` 自动化守门校验；根目录常规开源元文档（`CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md`）保持标准英文默认。

## 按场景解锁进阶能力

| 你想解决的真实场景 | 速览入口（Playbook） | 深入参考文档 |
| --- | --- | --- |
| 接入健康/生活指标流、`asset://` 外部产出、`media://` 零拷贝挂载（Immich/Zotero/Eagle）或 DIY 适配器 | [速览 §4.1 · 个人数字资产四大底座](USER_MANUAL.md#41-不止于聊天记录个人数字资产四大底座) | [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) · [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) |
| 把高频涂改的备忘录与不可变记忆层分离，或安全回灌历史旧 Markdown 笔记 | [速览 §4.2 · 活工作区与旧档回灌](USER_MANUAL.md#42-不可变历史账本-vs-可变活工作区--历史旧笔记安全回灌) | [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) · [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) |
| 从单机零迁移演进到局域网/公网 HTTPS 443 Remote MCP、办公电脑只读隔离或换机搬家 | [速览 §4.3 · 四态远程与隔离](USER_MANUAL.md#43-单机--局域网--异地公网四态同构零迁移演进与办公电脑安全隔离) | [`DEPLOYMENT.md`](DEPLOYMENT.md) · [`../../SECURITY.md`](../../SECURITY.md) |
| 零额外 API 费复用主力 IDE 订阅做每周认知提炼，并靠代码级写权锁防 AI 覆盖人类判断 | [速览 §4.4 · 双模式提炼与写权硬锁](USER_MANUAL.md#44-零额外-api-费认知提炼双模式与代码级人机写权硬锁) | [`MODEL_CONFIG.md`](MODEL_CONFIG.md) · [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) |
| 高保真检索分流、挂载零写盘 `SessionStart` 钩子、审计漏召回信号与跨窗防污染交接 | [速览 §4.5 · 检索分流与跨窗交接](USER_MANUAL.md#45-高保真检索分流低污染-agent-接入与跨窗防污染交接) | [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) · [`AGENT_ACCESS.md`](AGENT_ACCESS.md) |
| 划清 8 阶概念边界、快慢双通道治理、防止规则僵化并部署 POSIX/Windows 定时闭环 | [速览 §4.6 · 双通道与防僵化](USER_MANUAL.md#46-8-阶概念边界快慢双通道与防僵化自进化体系) | [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`DEPLOYMENT.md`](DEPLOYMENT.md) |
| 配置锚定 `01-记忆层` SHA-256 链的 `age` 加密冷备、沙盒还原验真与带回滚安全发版 | [速览 §4.7 · 加密冷备与运维工程](USER_MANUAL.md#47-生产级加密冷备防篡改锚定os-封存与无痛运维工程) | [`HARDENING.md`](HARDENING.md) · [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) · [`INTERFACES.md`](INTERFACES.md) |
| 为未来本地专属模型微调/蒸馏沉淀纯人声脱敏语料底座，或基于真实历史轨迹执行决策沙盘红队推演 | [速览 §4.8 · 专属语料与决策沙盘](USER_MANUAL.md#48-面向未来个人专属模型微调蒸馏语料底座与个人决策沙盘推演) | [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) · [`../../SECURITY.md`](../../SECURITY.md) |

---

## 核心入口

| 简体中文 | 英文主版 | 内容 |
| --- | --- | --- |
| [`../../README.zh-CN.md`](../../README.zh-CN.md) | [English](../../README.md) | 项目主旨、设计哲学、检索架构、压测基准与目录边界 |
| [`README.md`](README.md) | [English](../README.md) | 文档总中心、按场景解锁路由表与现行引擎模块总览 |
| [`USE_CASES.md`](USE_CASES.md) | [English](../USE_CASES.md) | **高频使用场景与实战手册。** Claude Code/Cursor/Codex 共享本地记忆、零 API 费无向量库检索、聊天记录防篡改归档与办公电脑远程隔离 |
| [`COMPARISONS.md`](COMPARISONS.md) | [English](../COMPARISONS.md) | **横向方案客观对比。** 与 `mem0`、`Zep`、`Basic Memory`、Obsidian MCP、官方记忆 MCP 与静态 `MEMORY.md` 的选型边界 |
| [`USER_MANUAL.md`](USER_MANUAL.md) | [English](../USER_MANUAL.md) | **随开发同步维护的用户使用与维护手册。** 四层自动读取、5 大原语、三档写权矩阵、维护节奏与**第 4 部分进阶能力速览** |
| [`AGENT_ONBOARDING.md`](AGENT_ONBOARDING.md) | [English](../AGENT_ONBOARDING.md) | **AI 一键引导搭建指南。** 安全完成 `capture discover`、目录初始化、FTS5 + 上层索引体检、无损 MCP 合并与 Day-2 扩展 |
| [`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md) | [English](../ARCHITECTURE_REDESIGN_DRAFT.md) | **现行架构真源。** 两层数据架构 + 跨层控制面（`00-原则层/`、`01-记忆层/`、`02-上层空间/`）、8 阶概念边界、7 条硬规则与统一读/MCP 层 |
| [`INTERFACES.md`](INTERFACES.md) | [English](../INTERFACES.md) | **核心接口总表。** 六大管线（`store`、`capture`、`query`、`cognition`、`safeguards`、`backup`）、`lever_secondbrain.recall.cli`、stdio/HTTP MCP、`SessionStart` 钩子与周期作业契约 |
| [`ADAPTER_AND_DIY_GUIDE.md`](ADAPTER_AND_DIY_GUIDE.md) | [English](../ADAPTER_AND_DIY_GUIDE.md) | **格式规范与按格式 DIY 指南。** `sb-mem-v2` 契约、`streams.toml`、3 档 DIY 接口（`append`、`ingest-jsonl`、`.runtime/adapters/` `local:` 热挂载）、4 类 `source_kind` 与 `check-adapter` |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | [English](../DEPLOYMENT.md) | 单机/多机部署（模式 A / B1 / B2a / B2b / C）、两层定时闭环总表、安全拉取（`deploy_pull.sh`）与沙盒脚本（`smoke_sandbox.sh`）、换机搬家指南 |

## 深度模块与路线图

| 简体中文 | 英文主版 | 内容 |
| --- | --- | --- |
| [`ROADMAP.md`](ROADMAP.md) | [English](../ROADMAP.md) | **公开工程路线图。** 三条黄金运行闭环、`v0.2.x` 加固基线、明确边界与 `v0.2.x+` / `v0.3+` 开放演进方向 |
| [`EVOLUTION_AND_ADR.md`](EVOLUTION_AND_ADR.md) | [English](../EVOLUTION_AND_ADR.md) | **演进脉络与 13 项核心架构决策记录（ADR）。** 完整记录两层微内核、零依赖、双层检索、三平面加固与人机写权分离背后的第一性原理取舍 |
| [`HARDENING.md`](HARDENING.md) | [English](../HARDENING.md) | **系统封存、三平面策略与生命周期 GC。** `PlanePolicy`（`immutable`/`curated`/`ephemeral`）、跨平面 `promote`/`suppress`/`extract-out`/`redact`、消费级 `soft` vs 专业级 `hard` OS 封存、可选 1.5 层策展 Git、NAS WORM 契约与全局清理治理 |
| [`GOVERNANCE_AND_CHANNELS.md`](GOVERNANCE_AND_CHANNELS.md) | [English](../GOVERNANCE_AND_CHANNELS.md) | 快慢双通道治理、`00-原则层/` 三文件边界、防僵化体检与规则退役机制、认知相对权威态与 AI 写权硬锁 |
| [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md) | [English](../CAPTURE_DESIGN.md) | 记忆层存储规范（`sb-mem-v2`）、4 核心仓 + DIY `streams.toml`、4 类源形态插件、12 个内置适配器（含 `claude_code`、`apple_notes`、`markdown_archive`）+ `local:` 本地热挂载、共享噪音过滤与多机同步 |
| [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) | [English](../RETRIEVAL_DESIGN.md) | 四类查找动作、FTS5 v2（写锁/原子重建/`filter_version`）、伴随外部资产召回、统一读/调用层（`lever_secondbrain/recall/`）与独立上层空间索引 `upper_fts.sqlite` |
| [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) | [English](../BACKUP_DESIGN.md) | 加密冷备与还原验真（`lever_secondbrain/backup/`）：`tar + zstd/gzip + age` 公钥快照、GFS 留存、`rrsync` NAS 同步与隔离沙盒解密校验 |
| [`MEDIA_DESIGN.md`](MEDIA_DESIGN.md) | [English](../MEDIA_DESIGN.md) | 纯文本外挂多媒体契约（`media://`）与被 `asset://` 复用的共享防穿越挂载内核（`lever_secondbrain/media/mounts.py`） |
| [`MODEL_CONFIG.md`](MODEL_CONFIG.md) | [English](../MODEL_CONFIG.md) | 统一外置模型配置（`.runtime/models.env`，权限 600）、`default`/`quality` 两档及 API vs 宿主订阅双执行模式 |
| [`AGENT_ACCESS.md`](AGENT_ACCESS.md) | [English](../AGENT_ACCESS.md) | Agent 自然语言触发、隐式外部数据源映射、1 句稳定路标规则与跨副本一致性纪律 |
| [`REFERENCES.md`](REFERENCES.md) | [English](../REFERENCES.md) | 参考借鉴与架构溯源（LLM Wiki、Zep/Graphiti、Letta、PARA 与开源生态复用边界） |
| [`CONTROL_PLANE_DESIGN.md`](CONTROL_PLANE_DESIGN.md) | [English](../CONTROL_PLANE_DESIGN.md) | 后续需求（暂未排期）：统一控制面 API 与自带控制台，及必须遵守的安全底线 |

## 历史只读归档

仅作早期串行阶段机制溯源留档，不再追加新契约；现行结构与运行态一律以[`ARCHITECTURE_REDESIGN_DRAFT.md`](ARCHITECTURE_REDESIGN_DRAFT.md)、[`INTERFACES.md`](INTERFACES.md)、[`USER_MANUAL.md`](USER_MANUAL.md) 与 [`RETRIEVAL_DESIGN.md`](RETRIEVAL_DESIGN.md) 为准：

| 简体中文 | 英文主版 | 历史阶段范围 |
| --- | --- | --- |
| [`../archive/zh-CN/VIEWS_DESIGN.md`](../archive/zh-CN/VIEWS_DESIGN.md) | [English](../archive/VIEWS_DESIGN.md) | 早期阶段 2 事件与视图层设计稿 |
| [`../archive/zh-CN/KNOWLEDGE_DESIGN.md`](../archive/zh-CN/KNOWLEDGE_DESIGN.md) | [English](../archive/KNOWLEDGE_DESIGN.md) | 早期阶段 3 认知与知识层设计稿 |
| [`../archive/zh-CN/SAFEGUARDS_DESIGN.md`](../archive/zh-CN/SAFEGUARDS_DESIGN.md) | [English](../archive/SAFEGUARDS_DESIGN.md) | 早期阶段 4 防呆与复盘层设计稿 |

## 工程、技能与模板入口

- [`../../CHANGELOG.md`](../../CHANGELOG.md)：版本变更记录
- [`../../AGENTS.md`](../../AGENTS.md)：仓库协作规范与公私/语种边界
- [`../../CONTRIBUTING.md`](../../CONTRIBUTING.md)：微内核治理与外部卫星适配器规范
- [`../../SECURITY.md`](../../SECURITY.md)：安全威胁模型、脱敏边界与办公电脑隔离说明
- [`../../skills/secondbrain/SKILL.md`](../../skills/secondbrain/SKILL.md)：第二大脑总技能（5 大统一语义原语）
- [`../../skills/secondbrain-memory/SKILL.md`](../../skills/secondbrain-memory/SKILL.md)：记忆层精确回溯、检索与多机读取技能
- [`../../skills/cognition-extract/SKILL.md`](../../skills/cognition-extract/SKILL.md)：双模式个人认知提炼技能（`prepare` → 轻模型 MAP / 强模型 REDUCE → `apply`）
- [`../../skills/spec-handoff/SKILL.md`](../../skills/spec-handoff/SKILL.md)：讨论转执行的防污染交接技能
- [`../../templates/diy/README.md`](../../templates/diy/README.md)：可运行 DIY 脚手架包（`streams.toml`、`sb-entry-v1` JSONL 及 4 类 `source_kind` 本地外挂模板）
- [`../../templates/examples/collaboration-methodology.md`](../../templates/examples/collaboration-methodology.md)：从 `00-agent-rules.md` 剥离的可选协作方法论参考模板
- [`../../templates/plugins/agy-secondbrain/README.md`](../../templates/plugins/agy-secondbrain/README.md)：零依赖插件包、stdio MCP Server 与 `SessionStart` 钩子模板
- [`../../templates/runtime/privacy_patterns.example.toml`](../../templates/runtime/privacy_patterns.example.toml)：可选本地自定义行业脱敏与准入正则模板（复制到 `.runtime/privacy_patterns.local.toml`）
- [`../../templates/paths.zh-CN.toml`](../../templates/paths.zh-CN.toml)：中文私有库路径覆盖模板（复制到 `.runtime/paths.local.toml`）
- [`../../lever_secondbrain/runtime/README.md`](../../lever_secondbrain/runtime/README.md)：本地 `.runtime/` 运行态目录与配置说明

## 现行引擎模块总览

- `lever_secondbrain.recall` 与 `lever_secondbrain.mcp`：统一读/调用层（`brief`/`recall`/`preflight`/`trace`/`manifest`/`index`，独立上层空间索引 `.runtime/state/upper_fts.sqlite` + 只读沙箱 `:memory:` 降级）与纯标准库 stdio MCP Server（暴露 `sb_brief`、`sb_recall`、`sb_preflight`、`sb_trace` 与仅双向门 `sb_capture`）。
- `lever_secondbrain.state` 与 `lever_secondbrain.views`：`02-上层空间/事实与状态/`——FTS5 v2 本地全文检索（写锁 + 原子重建 + `filter_version` + 人类原声防稀释双池）、活动备忘录原地镜像 `live-notes/`、快通道实时偏好 CLI（`live-brief.md`）、可选 Hindsight 单向加速桥、每日事记、事件总检索表、热记忆卡及多尺度个人时间轴/大事记。
- `lever_secondbrain.knowledge`：`02-上层空间/个人认知/` 与 `领域知识/`——零静默截断直读 `01-记忆层/`、双模式提炼（`extract` / `prepare`+`apply`）、原地相对权威态与 AI 写权硬锁（`待复核建议.md`）、防误杀复活、`consolidate` 权威分栏 MOC 与 `pinned-brief.md`。
- `lever_secondbrain.safeguards`：`02-上层空间/防呆与复盘/`——偏差台账、活清单、五字段语义 `audit`、安静 `daily-review` / `monthly-audit`、确定性 `promote-scan` 与 `01-记忆层/` 纯文本前缀 SHA-256 防篡改指纹链（`integrity.py`）。
- `lever_secondbrain.media` 与 `lever_secondbrain.assets`：共享防穿越/防符号链接安全挂载内核，承载只读 `media://` 指针与外部 `asset://` 生产资产全生命周期治理（`managed` + `readonly`、零物理删除、伴随活跃资产召回）。
- `lever_secondbrain.runtime`：路径解析（`paths.toml`）、三平面策略（`planes.py`）、跨平台 OS 封存（`seal.py`）、策展晋升与可选 Git（`curated.py`）、生命周期清理（`gc.py`）、机器可读契约注册表（`contracts.py`）、统一外发脱敏与受保护区/停读硬拦截（`privacy.py`）、无隐私调用审计（`audit.py`）、一键只读体检（`health.py`）、作业锁与台账（`jobs.py`）与统一模型配置加载器（`models.py`）。
