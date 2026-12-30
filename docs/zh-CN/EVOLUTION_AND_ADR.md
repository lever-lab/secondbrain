[English](../EVOLUTION_AND_ADR.md) | 简体中文

# SecondBrain 架构演进脉络与核心架构决策记录（ADR）

> 本文档记录 SecondBrain 从早期探索逐步收敛为「双层主权微内核 + 跨层控制面」的架构演进逻辑与十三项核心架构决策记录（ADR），总导航见 [文档中心](README.md)。所有外部借鉴均严格遵循 [REFERENCES.md](REFERENCES.md)「仅记录真正改变设计的来源」口径。

---

## 一、演进总览

SecondBrain 的演进并非一次性纸面规划，而是在长期真实高频日常使用中，沿「**暴露结构性痛点 → 回到第一性原理拆解 → 删冗余与下压代码硬护栏 → 实盘验真**」的闭环逐步收敛为今日的微内核架构。

### 1.1 四个宏观演进阶段

```mermaid
flowchart LR
    V1["v1 早期探索<br/>多平台原始采集 + 五层目录<br/>暴露强耦合、过度抽象与噪音膨胀"] --> V2["v2 重建与串行试验<br/>vault/ 与 lever_secondbrain/ 物理隔离<br/>sb-mem-v2 单一插座 + 01→02→03→04"]
    V2 --> TP["双层架构重塑与加固<br/>取消串行瀑布 → 00控制面 + 01底座 + 02平行空间<br/>Phase 0–8B 运维闭环、冷备、降噪与人机写权硬锁"]
    TP --> UP["统一读面、多端 MCP 与双轨内核<br/>Phase 8C–9G 5 语义原语、三通道 MCP<br/>防稀释检索、历史回灌、活备忘录与 01 防篡改链"]
```

1. **v1 探索与证伪期**：跑通了多框架原始对话留存与首版提炼试验，但暴露出五层硬切难以归类、说明文档与运行态混放、旧脚本与目录强耦合等问题，促使团队决定不原地缝补，而是保留旧库只读参考、从零搭建极简隔离底座。
2. **v2 极简底座与串行四层试验期**：确立 `vault/`（纯文本个人资产）、`lever_secondbrain/`（纯软件框架）与 `.runtime/`（本地运行态）的物理三分界，交付 `sb-mem-v2` 单一写入插座、只读查询 CLI、多机双向同步、实时增量游标采集，并先后试验了串行 `02-事件与视图层`、`03-认知与知识层` 与 `04-防呆与复盘层`。
3. **双层架构重塑与工程加固期（v3 加固 + Phase 0–8B）**：实测暴露串行瀑布导致的二次摘要失真、模型整表重写脆弱、静默截断与人机写权冲突。架构正式校准为「**跨层控制面（`00`）+ 唯一不可篡改底座（`01`）+ 可重算平行空间（`02`）**」；停用常驻外部记忆后端转向零依赖本地 FTS5，陆续闭环三条黄金调度、加密冷备、存储/检索加固、双模式认知提炼（`prepare/apply`）、4 核心仓与模板净化、苹果备忘录、时间轴、外部资产台账、全框架降噪、统一外发脱敏与认知相对权威硬锁。
4. **统一读面、多端 MCP 与双轨微内核成型期（Phase 8C–9G）**：补齐写强读弱的结构断层，建立独立上层空间索引与 5 个语义原语读面，推出零依赖三通道标准 MCP（本地 stdio / `--remote` HTTPS 代理 / 无状态 Streamable HTTP `POST /mcp`）及跨平台原生文件锁；进一步交付防稀释双池检索与批量同义词扩展、通用历史 Markdown 归档导入器、`media://` 断链审计、活动备忘录原地镜像（`live-notes`）与 `01-memory/` 纯文本前缀 SHA-256 防篡改指纹链，形成面向开源发布的稳定双轨微内核。

### 1.2 关键里程碑演进表

| 阶段 / 里程碑 | 核心目标与关键交付 | 架构转折意义 |
| --- | --- | --- |
| **v1 探索期** | 多平台原始采集、早期分层目录与首版提炼试验 | 验证「原始记录必须长期留底」，同时证伪重耦合脚本与过度抽象分层 |
| **骨架重构与 Stage 1** | `vault/` + `lever_secondbrain/` + `.runtime/` 隔离；`sb-mem-v2` 与 `writer.py` 单一插座；DIY 流框架；一等 `session` 与多机 outbox/HTTP API；统一采集注册表与多平台适配器；英文默认路径 + 本地化路径覆盖 + `check_boundaries.py` | 确立纯 Markdown 本地主权底座、单写主库模型与可开源公私边界 |
| **串行 02/03/04 阶段试验** | 增量游标与周期采集；双边角色隔离（`user`/`assistant`/`record`）；三视图（每日事记、事件表、热记忆卡）；统一 `.runtime/models.env`；周提炼与即时捕捉；防呆双文件闭环与自进化准则 | 跑通「记录 → 视图 → 认知 → 防呆」全链原型，并在实盘中暴露串行瀑布与二次摘要失真问题 |
| **两层架构重构 & v3 加固** | 废除串行 `01→02→03→04`，切为 `00` + `01` + `02` 平行模块直连 `01`；双级防呆触发与 `failure_class`；作业锁/可续跑检查点/退避重试；本地 SQLite FTS5 与统一查询入口；逐字节保真黄金测试与配额静态扫描 | 确立「无串行耦合、无固定配额、可重建派生」的核心几何模型 |
| **Phase 0 & Phase 1（工程收敛与线上切流）** | 三条黄金闭环（实时采集自触发 FTS5 索引、`nightly.sh`、`weekly.sh`/`monthly.sh`）；一键只读 `lever_secondbrain.runtime.health`；快通道 `lever_secondbrain.state.cli pref`；锁定发布与沙盒脚本（`deploy_pull.sh` / `smoke_sandbox.sh`）；停用常驻 Hindsight 守护进程 | 将零散运维脚本收束为受控确定性闭环，彻底摆脱常驻重型外部依赖 |
| **Phase 2（加密冷备底线）** | `lever_secondbrain/backup/`（`tar + zstd/gzip + age` 公钥加密、内外双 SHA-256 清单、GFS 留存、兼容 `rrsync` 同步与隔离沙盒还原验真）并接入 `nightly.sh` 与 `health` | 建立单向门数据不丢底线，且密文脱敏可跨介质冷备 |
| **Phase 3A/3B & 4A/5A（底座与治理加固）** | 无状态双射防撞车转义、秒级时区 `ts`、批量写入与安全 JSONL 字节偏移、分源防静默断流探针；FTS5 v2（2-gram 降级、角色与时间加权、上下文窗、`range` 跨午夜直切）；`media://` 安全挂载与 `capture discover`；夜间 `promote-scan` 与 `live-brief.md` | 补齐「存、增、查、防断流、快慢治理」五大底层支点 |
| **零截断 & `prepare/apply` 双模式契约** | 彻底删除总字数静默截断（强制 `entries_dropped == 0`）；新增 `knowledge.cli prepare/apply` 与宿主订阅提炼协议；新增机读 `lever_secondbrain/runtime/contracts.py` 防漂移注册表与 `spec-handoff` 防污染技能 | 消灭静默丢数据隐患，将认知推理与确定性验真落盘解耦 |
| **Phase 6（顶层校准、认知防爆窗与模板净化）** | MAP 精简目录 + REDUCE Top-K 全文召回防爆窗、`user`/`note` 双轨与代码级归属硬校验、`revise` 头尾原子同步、只读 `consolidate` MOC；`paths.toml` 收敛为 4 核心仓 + 4 类 `source_kind` + `interval_seconds`；纯英文零价值观 `templates/vault/` 与模板守门 | 完成 8 阶概念边界、`02` 空间 7 条硬规则与原则层防僵化退役体系的全面落地 |
| **Phase 7（苹果备忘录、时间轴与外部资产）** | 只读 JXA `apple_notes`（`snapshot_diff`）；多尺度年度时间轴、同轴 `record` 周指标叠加与跨年大事记；抽出 `lever_secondbrain/media/mounts.py` 共享防穿越安全内核并落地 `lever_secondbrain/assets/`（`asset://` 受管与只读双模式、可逆 `_trash/` 退役） | 补齐结构化笔记接入、时间维度总览与外部重型 AI 产物的生命周期治理 |
| **Phase 8A（降噪、隐私统一与并发加固）** | 共享确定性系统注入噪音分类器 `lever_secondbrain/capture/noise.py` 与多框架协议过滤；`lever_secondbrain/runtime/privacy.py` 统一外发脱敏、受保护区与结构化 `ai-stop` 全读链拦截；`fts.py` 写锁、临时库原子重建与 `filter_version` 升级 | 阻断宿主框架注入污染记忆层，消除并发写坏与多处脱敏漂移 |
| **Phase 8B（认知相对权威与 AI 写权硬锁）** | `lever_secondbrain/knowledge/governance.py` 原地五态演进（`auto`/`confirmed`/`verified`/`needs_review`/`superseded`）；AI 写权硬锁与 `review-queue.md` 建议队列；严格 `auto` 删除白名单、无损 `defer` 与旧证排除/新证复活；跨模块 `pin`/`unpin` 与 `pinned-brief.md` | 首次以代码级确定性护栏取代口头提示，锁死人机认知写权边界 |
| **Phase 8C & 9A/9B（统一读面、可观测性与零依赖 MCP）** | 修复 `lock_status` 只读属性、新增无隐私 CLI 审计 `recall_audit.jsonl` 与双语活用户手册；独立上层空间索引 `upper_fts.sqlite`（只读沙箱 `:memory:` 降级）+ `lever_secondbrain/recall/` 5 语义原语；纯标准库 stdio MCP Server（`lever_secondbrain/mcp/`）+ 只读 `SessionStart` 钩子 + 零依赖插件模板；确立三层文档语种策略 | 打通全库统一消费入口，让任意宿主 Agent 无需了解内部目录即可安全读写 |
| **跨平台锁 & Phase 9C/9D（多端直连与无状态远程 MCP）** | 纯标准库跨平台文件锁 `lever_secondbrain/runtime/filelock.py`（POSIX + Windows `LockFileEx`）与 Windows 原生全链路兼容、实盘协议升级 `workbuddy`；HTTP 语义端点 + `--remote` HTTPS 代理 + 无状态 Streamable HTTP `POST /mcp`（读写双 Token、`Origin` 防重绑定、无查询词访问日志、`range` 上限保护）；`templates/relay/` 中继模板与 7 对英文文档白名单门禁 | 实现单机、局域网/隧道、公网零 Python 三形态同构并存与真跨平台运行 |
| **Phase 9E/9F/9F.1/9G（防稀释、历史回灌、活备忘录与防篡改链）** | FTS5 人类原声保护双池初筛 + `sb_recall` 多参数过滤与批量同义词 `queries` + `zero_hit_recalls`/`recall_miss` 观测；`markdown_archive`（`batch_import`，预打开隐私门禁、真实创作日期回正、`media://` 指针）；只读 `media://` 断链巡检；`live-notes` 1 对 1 原地镜像与单向封存 + `lever_secondbrain/safeguards/integrity.py` 纯文本前缀 SHA-256 防篡改指纹链与冷备锚定；确立双轨微内核与用户 DIY 分流原则 | 提前交付开源准备核心高价值特性，形成完整、自证完整性的双轨底座 |

---

## 二、核心架构决策记录（ADR）

### ADR-01：两层数据架构 + 跨层控制面（取消串行四层瀑布）

- **背景与真实痛点**：早期按顺序编号设计了 `01-记忆层/` → `02-事件与视图层/` → `03-认知与知识层/` → `04-防呆与复盘层/`。实盘运行后暴露出四个结构性问题：上游视图误差向下游认知传导且难归因；认知提炼读取每日事记导致二次摘要失真、丢失原话前提与保留语气；模型整表重写脆弱易丢行；事实、观点、知识、偏好、防呆与认知混装在同一抽屉，且人工固定配额导致低信噪比凑数。
- **曾走弯路或否决方案**：曾尝试在 `03` 提炼中优先读 `02` 每日事记、缺失再回退 `01`（历史归档见 `docs/archive/zh-CN/KNOWLEDGE_DESIGN.md`），并在 `02` 视图构建中设置了固定行数限制。实践证明，二次摘要不可逆地抹平了语境细节，固定配额也逼迫模型注水。
- **最终抉择与第一性原理依据**：回到「**一手原始证据不可变、上层加工皆为按因果正交分流的投影**」第一性原理，将几何结构校准为：**跨层控制面**（`00-principles/`，执行时只读、演化走慢通道）+ **第一层唯一原始底座**（`01-memory/`，只追加、永不改写）+ **第二层平行延伸空间**（`02-spaces/`，分为 `state`/`cognition`/`safeguards` 三个开箱核心模块、受控 `assets` 指针台账与按需扩展 `knowledge`/`leverage`）。所有上层模块严格直读 `01-memory/` 或一手权威外部原典，禁止摘要套摘要；通过 `topics`/`related` 轻量指针与联合召回防止孤岛碎片；全系统废除武断内容配额，严守 `0..N` 质量门禁。
- **现行代码与文档落点**：`lever_secondbrain/paths.toml`、`lever_secondbrain/runtime/paths.py`、`templates/vault/`、`docs/zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`（早期串行稿只读归档于 `docs/archive/zh-CN/{VIEWS,KNOWLEDGE,SAFEGUARDS}_DESIGN.md`）。

### ADR-02：纯 Markdown `sb-mem-v2` 单一写入插座与无状态双射防撞车转义

- **背景与真实痛点**：个人跨十年尺度的对话与随手记若锁进专有数据库或复杂二进制格式，长期会面临工具停服、迁移困难与不可审计风险；同时多平台并发写入若各写各的文件，极易出现竞态损坏、重复入库或正文引用了形似条目标题的 Markdown 文本（或未闭合代码围栏）导致下游解析劈裂条目。
- **曾走弯路或否决方案**：v1 时代采用自定义 `sb-day-1` / `sb-row` 字节长度围栏格式，虽然免疫撞车但对人类极不友好且强耦合旧脚本；v2 初版改用纯 Markdown 后，发现正文里出现 `## [HH:MM] <role> · id:...` 或未闭合代码围栏时会破坏后续条目解析；早期还曾评估新旧格式双兼容，但会无限放大解析器复杂度。
- **最终抉择与第一性原理依据**：坚持「**纯文本人类主权优先 + 单一写入插座收口并发与契约**」：
  1. 全库统一采用 `sb-mem-v2` 纯 Markdown 格式（YAML 头 + `## [HH:MM] <role> · id:<entry_id>` + 可选 `<!-- ts: ... | session: ... | machine: ... | origin: ... -->` 元数据注释），向前兼容只增可选注释键，历史数据通过 `migrate_v1.py` 一次性无损转存而不背双格式债；
  2. 所有写入强制汇聚至 `lever_secondbrain/capture/writer.py`（独占文件锁、`entry_id` 幂等去重、批量 `append_entries` 单次加锁刷盘、`validator.py` 校验）；
  3. 写入端对撞车行执行**无状态双射转义**，读取端（`lever_secondbrain/query/reader.py`）无损反转义，彻底免疫标题撞车与未闭合代码围栏，经 `test_fidelity_golden.py` 保证逐字节往返一致。
- **现行代码与文档落点**：`lever_secondbrain/capture/writer.py`、`lever_secondbrain/capture/validator.py`、`lever_secondbrain/capture/migrate_v1.py`、`lever_secondbrain/query/reader.py`、`lever_secondbrain/tests/test_fidelity_golden.py`、`lever_secondbrain/tests/test_phase3_to_5a.py`、`docs/zh-CN/CAPTURE_DESIGN.md`。

### ADR-03：纯 Python 3.9+ 标准库零依赖内核与跨平台原子文件锁

- **背景与真实痛点**：个人数字底座需要稳定运行多年且覆盖 macOS、Linux 与 Windows（包括仅有系统自带或宿主内置 Python、无法随意配置虚拟环境与外部服务的终端）。重型依赖树在跨平台部署、后台非交互调度与长期维护中往往成为最大故障源；此外，最初引擎广泛直接调用 POSIX 专属 `fcntl.flock`，导致 Windows 原生无法运行。
- **曾走弯路或否决方案**：早期曾考虑引入 `pydantic`、`fastapi`、`filelock`、`tomli`、`zstandard` 等第三方包，并曾在后台调度强依赖 POSIX shell 与 `fcntl`。实测中，跨机与 Windows 原生接入立即暴露 `fcntl` 缺失、路径分隔符差异、SQLite URI 盘符兼容与缺少外部命令等问题。
- **最终抉择与第一性原理依据**：贯彻「**微内核零第三方运行依赖 + 成熟重能力外置可插拔**」原则：
  1. 整个 `lever_secondbrain/` 与核心运行脚本坚持 **纯 Python 3.9+ 标准库**（含自研 `toml_compat.py` 兼容 Python 3.9/3.10 与 3.11+ `tomllib`、`http.server`/`urllib`、标准 `sqlite3` FTS5、标准库 `gzip` 流回退），不引入任何第三方运行包；
  2. 新增 `lever_secondbrain/runtime/filelock.py` 统一封装 POSIX `fcntl.flock` 与 Windows 原生 `ctypes` `kernel32.LockFileEx`/`UnlockFileEx`（采用高位哨兵字节锁以兼容强制锁语义下的只读元数据探测），全引擎生产锁统一迁移；同步统一 `.as_posix()` 规范坐标与 `Path.as_uri()` 只读 SQLite URI；
  3. 编辑器、OCR、语音转写、大媒体管理与加密归档一律按 [REFERENCES.md](REFERENCES.md) 外置复用成熟开源软件，核心仓只写最薄契约与胶水插座。
- **现行代码与文档落点**：`lever_secondbrain/runtime/filelock.py`、`lever_secondbrain/runtime/toml_compat.py`、`lever_secondbrain/tests/test_filelock.py`、`docs/zh-CN/REFERENCES.md`、`docs/zh-CN/DEPLOYMENT.md`。

### ADR-04：停用常驻 Hindsight，确立本地 FTS5 v2 双池防稀释、批量同义词扩展与独立上层索引

- **背景与真实痛点**：早期引入过本地常驻记忆服务 Hindsight 作为语义检索层，但常驻外部服务运维税高、同步延迟与资源占用重，且与零依赖轻内核理念冲突；转向纯标准库 FTS5 后，又在实盘中遇到两大核心挑战：① 中文口语表达换词时单次字面检索易漏召回；② 长篇 `assistant` 回复与过程日志在 BM25 初筛阶段把简短的 `user` 原话挤出候选窗口（稀释饿死），同时写侧已覆盖 `02-spaces/` 各模块而读侧只索引了 `01-memory/`。
- **曾走弯路或否决方案**：曾维护常驻 Hindsight 进程与复杂逐块同步重试，并曾评估直接引入本地向量数据库或把 `02-spaces/` 混写进 `fts5.sqlite`。前者破坏了零依赖与低维护税底线，后者会污染 `01` 原始底座索引并导致 `01` 海量对话淹没高信噪比的 `02` 认知与原则。
- **最终抉择与第一性原理依据**：
  1. **停用常驻 Hindsight**：仅保留单向可重建适配桥代码供可选开启，日常默认零常驻进程、零网络探活，由采集心跳增量触发本地 FTS5 实现零滞后毫秒级检索；
  2. **双索引物理隔离**：`.runtime/state/fts5.sqlite`（v2，含 `session`/`ts`、独占写锁、临时库原子重建与 `filter_version`）专注 `01-memory/`；独立轻量 `.runtime/state/upper_fts.sqlite`（只读 `mode=ro` 且在不可写沙箱自动退回零磁盘写入 `:memory:` FTS5）专管原则、正式认知、假设、防呆、知识、活跃资产元数据、时间轴、杠杆与活跃活备忘录；
  3. **零 Schema 变更的防稀释双池与同义扩展**：未指定 `role` 时，在 `exact` 与中文 `relaxed_2gram` 两阶段并行拉取「人类原声保护池（`user`/`note`）+ 全局混合池」按坐标合并去重后再做角色与时间微加权；在 `lever_secondbrain/recall/` 与 MCP `sb_recall` 契约层原生支持批量同义词 `queries` 服务端单连接合并去重与全过滤透传，把语义拆词交给强模型调用方而非重型后端；
  4. **向量延迟启用原则**：依托 `audit.py` 的 `zero_hit_recalls` 计数与 `safeguards` 的 `recall_miss` 故障类采集客观实证信号，未触及真实漏召回门槛前绝不盲目引入向量依赖。
- **现行代码与文档落点**：`lever_secondbrain/state/fts.py`、`lever_secondbrain/state/unified_query.py`、`lever_secondbrain/recall/upper_index.py`、`lever_secondbrain/recall/service.py`、`lever_secondbrain/runtime/audit.py`、`docs/zh-CN/RETRIEVAL_DESIGN.md`。

### ADR-05：认知提炼零静默截断、`prepare/apply` 双模式契约与 Phase 8B 代码级人机写权硬锁

- **背景与真实痛点**：个人认知层在真实历史数据上暴露出三大致命风险：① 早期硬编码了输入总字数截断阈值，曾在无报错情况下静默丢弃大量历史对话；② 当正式认知页增多后，全量上下文塞入单次提示词导致爆窗截断；③ 仅靠提示词叮嘱 AI 不要覆盖人类已确认的认知或误删高价值判断并不可靠，且负面排除若一刀切会误杀未来带新证据的新认知。
- **曾走弯路或否决方案**：曾采用单次直连外部 API 提炼并设置总输入截断上限，且未对认知页区分 AI 自动草稿与人类确认态。结果既遭遇了静默漏提炼与外部 API 额度瓶颈，又缺乏防止 AI 越权覆盖已核定结论的确定性边界。
- **最终抉择与第一性原理依据**：遵循「**信任倒金字塔：凡能下压到代码的硬护栏绝不依赖提示词自律**」：
  1. **零静默截断铁律**：彻底删除总字数静默截断，全链路记录 `entries_available`/`entries_used`/`entries_dropped`，出现任意丢条直接抛出 `TruncationError` 并在 `health` 告警；
  2. **预算受控 MAP/REDUCE 与输入双轨**：MAP 仅喂精简目录与排除反馈，REDUCE 喂全量精简索引与预算受控 Top-K 相关页全文，单轮超预算自动回退 `map-reduce`；输入严格分轨为 `user`/`note` 主通道 + 受限 `assistant_context` 短上下文，移除 `import`/`record`，并在代码层硬校验每条落盘结论必须具备真实 `user`/`note` 坐标；
  3. **`prepare/apply` 双模式解耦**：既保留传统外部 API 模式（`extract`），又提供 `prepare`（导出脱敏分块与带 SHA-256 坐标指纹的 `manifest.json`）与 `apply`（确定性校验坐标、脱敏、去重与原子落盘），允许宿主编码 Agent 用自有订阅完成“轻模型 MAP + 强模型 REDUCE”而将所有写盘权收归确定性代码；
  4. **Phase 8B 原地五态相对权威与 AI 写权硬锁**：正式认知页在原路径内经 `auto`、`confirmed`、`verified`、`needs_review`、`superseded` 演进（历史无头页零迁移兼容）；代码层强制锁定 AI 新增/升格只能写 `auto`，AI `revise` 命中 `confirmed`/`verified` 页时绝不改原页而脱敏幂等入队 `review-queue.md`；删除仅限 `authority == "auto"` 白名单；负面排除 `reject_noise` 仅拦旧证炒冷饭、新日期新证放行复活，假设 `defer` 保留无损快照可随时 `unexclude` 撤回；跨模块 `pin`/`unpin` 编译至 `.runtime/state/pinned-brief.md`。
- **现行代码与文档落点**：`lever_secondbrain/knowledge/{store,extract,governance,consolidate,cli}.py`、`skills/cognition-extract/SKILL.md`、`lever_secondbrain/tests/test_knowledge_prepare_apply.py`、`lever_secondbrain/tests/test_knowledge_w1_hardening.py`、`lever_secondbrain/tests/test_cognition_authority_and_feedback.py`、`docs/zh-CN/GOVERNANCE_AND_CHANNELS.md`。

### ADR-06：快慢双通道治理与原则层防僵化退役机制

- **背景与真实痛点**：早期治理存在两处矛盾：一方面数据边界规定普通 Agent 对 `00-principles/` 只读，另一方面旧规则文字又诱导 Agent 把新习惯直接写进细分原则，导致写权打架；同时，若所有偏好都走人工慢审批会错失当下工具切换时效，而原则层只进不出又会堆积过时版本与已被脚本接管的废话，演变为僵化教条。
- **曾走弯路或否决方案**：曾把阶段性工具选择与模型路由直接混写入长期原则文档，且未设立规则退役流程，造成跨文档重复条款与上下文膨胀。
- **最终抉择与第一性原理依据**：按「**时效性 × 门型（双向门 vs 单向门）**」而非 Agent 等级切分治理通道：
  1. **快通道（高时效、双向门）**：显式实时偏好经受控 CLI `lever_secondbrain.state.cli pref set|unset|rollback`（独占锁、时间戳、只追加历史、自动编译 `.runtime/state/live-brief.md`）落盘 `02-spaces/state/`；即时闪念经 `knowledge.cli capture` 落盘；绝不写入 `00-principles/`；
  2. **慢通道（低时效、单向门）**：`00-principles/` 对所有普通 Agent 与后台作业严格只读；夜间 `lever_secondbrain.safeguards.cli promote-scan` 仅以只读对照方式向 `02-spaces/safeguards/` 候选队列追加带证据提案，任何宪法修改必须经人类审查完整 diff 后由单一治理入口落盘并记入演进日志；
  3. **四条减法与防僵化机制**：新增前查重、规则下压为确定性脚本/测试后即「自动化毕业退役」、被人类连续主动破例即触发重审、退役条款清出正文仅在演进日志留痕，并明确 `00-personal-principles.md` / `00-agent-rules.md` / `sub-principles/` 三文件边界。
- **现行代码与文档落点**：`lever_secondbrain/state/prefs.py`、`lever_secondbrain/safeguards/promotion.py`、`lever_secondbrain/safeguards/store.py`、`docs/zh-CN/GOVERNANCE_AND_CHANNELS.md`。

### ADR-07：5 个统一语义原语读面与三通道标准 MCP 架构

- **背景与真实痛点**：随着引擎成长出六个子系统，直接要求不同宿主 Agent 记住大量底层 CLI 参数与目录路径不仅极易产生漂移和漏查，也无法在局域网或公网边缘机（甚至无 Python 环境）平滑复用；同时，早期依赖前台纯文本角标证明“已读取第二大脑”既浪费提示词注意力又容易被模型遗忘。
- **曾走弯路或否决方案**：早期通过厚重技能指令让 Agent 分别拼接 `query.cli`、`state.cli`、`views`、`knowledge` 文件路径并输出前台文本角标；远程读取最初也仅覆盖 `query.cli --remote` 单一底层查询，未覆盖上层空间与受控快通道写入。
- **最终抉择与第一性原理依据**：采用「**面向真实消费意图的薄语义门面 + 零逻辑复制的协议多路复用**」：
  1. 在 `lever_secondbrain/recall/` 抽象出五个稳定语义原语：`sb_brief`（开场定位）、`sb_recall`（严格分栏与权威排序全层召回，禁止 `01` 与 `02` 混排）、`sb_preflight`（行动前防呆/原则避坑）、`sb_trace`（精确会话/时间段/坐标/时间轴回溯，且对 `range` 加默认上限与截断导航防爆窗）与 `sb_capture`（仅开放双向门快通道 `thought`/`pref`，硬拒绝所有单向门动作）；
  2. 纯标准库 `lever_secondbrain/mcp/server.py` 零重复逻辑包装同一服务层，并衍生出**三条同构通道**：① 本机零网络开销 **stdio MCP**；② 边缘机零本地 `vault/` 的 **`--remote` HTTPS 代理**（默认拒非 loopback 明文 HTTP 与 3xx 重定向）；③ 主库同进程挂载的**无状态 Streamable HTTP `POST /mcp`**（零 Python/零克隆/零 VPN，校验非空 `Origin` 防 DNS Rebinding、默认只读、`sb_capture` 须同时开启 `--enable-ingest` 与独立 `X-SecondBrain-Ingest-Token`）；
  3. 配套严格只读且静默容错的 `scripts/hook_session_start.py`（仅注三项开场白名单）与零敏感值元数据审计 `.runtime/logs/recall_audit.jsonl`，用原生 MCP 调用可见性 + 后台只读审计彻底取代前台角标噪音。
- **现行代码与文档落点**：`lever_secondbrain/recall/{service,manifest,upper_index,cli}.py`、`lever_secondbrain/mcp/server.py`、`lever_secondbrain/query/server.py`、`lever_secondbrain/runtime/audit.py`、`scripts/hook_session_start.py`、`templates/plugins/`、`templates/relay/`、`docs/zh-CN/INTERFACES.md`、`docs/zh-CN/DEPLOYMENT.md`、`docs/zh-CN/USER_MANUAL.md`。

### ADR-08：不可变账本（`01`）vs 活动可变层（`live-notes` / `asset://`）与前缀 SHA-256 防篡改指纹链

- **背景与真实痛点**：真实工作流中同时存在「写完即定格的历史事实（对话、日记、定稿文章）」与「高频原地涂改的活动草稿（待办清单、便签、持续演进的外部项目文档）」。若把活动备忘录以差分快照反复塞进不可变 `01-memory/`，会迅速制造大量半成品噪音；反之若放宽 `01-memory/` 的原地修改限制，就会动摇「历史证据永不被篡改」的根基。此外，单纯靠约定宣称 `01-memory/` 只追加，缺乏可独立自证的密码学完整性校验手段。
- **曾走弯路或否决方案**：Phase 7 初版 `apple_notes` 仅支持 `sink="local"` 差分追加进 `01-memory/`，导致持续修改的待办与草稿不断落入永久记忆层；对于防篡改，曾评估依赖操作系统专属不可变标志（如 `chflags`）或将外部二进制大媒体也纳入哈希链，前者破坏跨平台零门槛体验，后者把外部静态大文件与纯文本账本强耦合。
- **最终抉择与第一性原理依据**：以「**内容写完后是否还会原地修改**」作为唯一物理分界准绳，并确立**开源微内核分权原则（机制归内核，归属由用户 DIY）**：
  1. **双轨物理分界**：一次性定格表达走不可变 `01-memory/`（静态二进制证据通过外置 `media://` 指针挂接并由 `media-audit` 巡检断链）；持续编辑的便签走 `02-spaces/state/live-notes/`（`sink="live_notes"`，排他锁 1 对 1 原子镜像、未变零写盘、上游删除仅软归档 `_archived/` 绝不物理删、定稿后通过 `freeze_folders` 或 `live-notes freeze` 单向幂等封存入 `01-memory/`，活跃区自动纳入 `upper_fts.sqlite`）；持续演进的重型外部产物走 `02-spaces/assets/`（`asset://` 动态指针生命周期，托管模式可逆退役至 `_trash/`，零物理删除）；
  2. **用户 DIY 归属 + Agent 必提醒**：内核只固化双轨边界，具体哪种笔记软件走永久锁定还是活动镜像由用户自行配置，接入新源前 Agent 主动提醒用户确认归属；
  3. **`01-memory/` 纯文本前缀 SHA-256 防篡改指纹链**：`lever_secondbrain/safeguards/integrity.py` 严格限定仅覆盖 `01-memory/` 纯文本 `.md`（绝不改写 `01`、不哈希 `02`/`live-notes`/`media://`），外置 `0o600` 状态快照与只追加哈希链，验证「既有前缀逐字节不变」，原生兼容纯追加与历史回灌新文件；`verify`/`health` 严格只读兼容 `0555`；`checkpoint` 遇任何前段篡改、截断、删除或断链 fail-closed 返回退出码 `3`，并于每晚 `backup` 前运行使加密冷备清单自动锚定最新根哈希；显式单向门 `reseal --reason` 提供受控手术口。
- **现行代码与文档落点**：`lever_secondbrain/state/live_notes.py`、`lever_secondbrain/assets/{registry,cli}.py`、`lever_secondbrain/media/mounts.py`、`lever_secondbrain/safeguards/integrity.py`、`lever_secondbrain/backup/core.py`、`scripts/jobs/{nightly,monthly}.sh`、`docs/zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`、`docs/zh-CN/MEDIA_DESIGN.md`。

### ADR-09：纵深隐私防线——统一外发脱敏、`ai-stop` 结构化硬拦截与 `age + zstd` 加密冷备

- **背景与真实痛点**：随着视图构建、认知提炼、语义审计、历史归档导入与多端 HTTP/MCP 服务并行扩展，早期出现脱敏规则分散在多个模块、部分路径仅靠子串匹配误杀正文讨论 `ai-stop`、HTTP 访问日志可能留存查询参数、以及敏感外部文件缺乏物理隔离与加密冷备验真的风险。
- **曾走弯路或否决方案**：早期 `views/builder.py`、`knowledge/store.py` 与 `safeguards/audit.py` 各自维护脱敏片段，且存在先截断后脱敏风险；`query/server.py` 默认继承标准库 `BaseHTTPRequestHandler.log_request` 会把 URL 查询串打印到 `stderr` 日志。
- **最终抉择与第一性原理依据**：按「**源头物理隔离 > 预打开硬拒绝 > 唯一脱敏真源 > 无敏感日志 > 密文冷备还原验真**」构建五道纵深防线：
  1. `lever_secondbrain/runtime/privacy.py` 成为全仓库唯一 PII/密钥脱敏、`is_protected_path`（含词法与符号链接逃逸拦截）与结构化 `has_stop_marker`（仅认受控 frontmatter/注释/标头标记，不误杀正文普通讨论）真源，全读链与全部外发 LLM 入口强制「先脱敏后截断且保留坐标锚点」；
  2. `lever_secondbrain/media/mounts.py` 抽出共享 `resolve()` 路径包含与符号链接逃逸拦截内核，同时保护 `media://` 与 `asset://`；
  3. 历史批量导入（`markdown_archive`）在打开文件前先校验 `.secondbrainignore` 与敏感跳过清单（清单损坏 fail-closed），密钥扫描不可关闭且报告零敏感原文泄露；
  4. `query/server.py` 重写访问日志仅输出 `METHOD /clean/path STATUS SIZE` 彻底剥离查询串与令牌；`audit.py` 仅落元数据；
  5. `lever_secondbrain/backup/` 采用公钥单向加密（`tar + zstd/gzip + age`），本机常驻任务无需私钥即可加密并同步远端，支持隔离沙盒双 SHA-256 还原验真。
- **现行代码与文档落点**：`lever_secondbrain/runtime/privacy.py`、`lever_secondbrain/media/mounts.py`、`lever_secondbrain/query/server.py`、`lever_secondbrain/backup/{config,core,cli}.py`、`lever_secondbrain/tests/test_security_concurrency_hardening.py`、`lever_secondbrain/tests/test_backup.py`、`docs/zh-CN/BACKUP_DESIGN.md`。

### ADR-10：全仓文档默认英文、1:1 中英双语对称与代码级自动化门禁守门

- **背景与真实痛点**：项目面向全球开源，同时由中文开发者高频演进。如何在保证国际/英语开发者获得完整无残缺的技术文档视图的同时，避免双语文档在迭代中出现孤儿文件、跨语种断链与翻译漂移，并确保公共模板仓库保持纯英文开源中立性，是开源长期可维护性的关键工程问题。
- **曾走弯路或否决方案**：最早尝试纯手工维护全仓中英双副本，缺乏自动化校验，结果高频迭代下译文屡屡滞后漂移；随后阶段（Phase 8C–9D）曾过渡采用「8 对开源核心双语 + 11 篇中文唯一版深度设计稿」的三层白名单策略（通过 `ALLOWED_TOP_LEVEL_EN_DOCS` 限制顶层英文文档数量），虽然短期压缩了手工同步成本，但导致路线图、采集/检索/冷备/治理细则及 ADR 等底层核心文档缺乏英文主版，对国际/英语开发者造成了严重的信息鸿沟。
- **最终抉择与第一性原理依据**：废除过渡期的「8 对白名单 + 11 篇中文唯一版」三层切分，确立「**全仓文档默认英文、1:1 中英双语对称 + 代码级自动化门禁守门**」的终态策略：
  1. **全仓 1:1 中英双语对称（英文主版默认）**：根目录 `README.md` ↔ `README.zh-CN.md`、活跃文档 `docs/<NAME>.md` ↔ `docs/zh-CN/<NAME>.md`，以及只读历史归档 `docs/archive/<NAME>.md` ↔ `docs/archive/zh-CN/<NAME>.md` 严格维持 1:1 文件名对称。英文主版为默认入口，首行强制提供 `English | [简体中文](...)` 切换头；中文配套版首行强制提供 `[English](...) | 简体中文` 切换头。正文链接严格遵循同语种闭环——英文文档正文链接一律停留在英文文档内，中文文档正文链接一律停留在中文文档内。
  2. **标准仓库根元文档维持英文默认**：标准开源仓库根元文档（`CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md`）按开源社区通行惯例维持标准英文默认。
  3. **代码级自动化门禁硬守门**：`lever_secondbrain/tests/check_boundaries.py` 升级为确定性双语与边界守门脚本，强制校验：根目录、`docs/` 与 `docs/archive/` 全域的 **1:1 双语文件名对称**（零孤儿文档）、所有双语文档**强制首行语种切换头**、英文文档正文**零误链 `zh-CN/` 路径**、全仓纯 ASCII 跟踪路径、纯英文零价值观 `templates/vault/`（禁止 CJK 与特定个人职业目录词）、本地个人标记零泄露，以及非阻塞配额扫描。
- **现行代码与文档落点**：`lever_secondbrain/tests/check_boundaries.py`、`AGENTS.md`、`docs/README.md`、`docs/zh-CN/README.md`、`templates/vault/`。

### ADR-11：统一四类 `source_kind` 采集插件、共享系统注入降噪与历史归档导入范式

- **背景与真实痛点**：接入来源逐渐超越纯对话日志，扩展到可编辑本地笔记、历史导出包与客观汇总流；同时各 AI 编码框架广泛向 `user` 通道注入系统指令、技能上下文、压缩摘要或定时调度包装，若不识别会把大量机器噪音写进人类记忆层并撑爆全文索引。
- **曾走弯路或否决方案**：早期 `paths.toml` 同时存在互相重叠的 `[streams]` 与 `[substores]` 两套目录声明，且预设了大量零文件空壳客观流目录；采集降噪最初只在个别适配器里零散处理，导致新框架接入时漏滤机器提示词并引发索引体积暴涨。
- **最终抉择与第一性原理依据**：
  1. **目录收敛与插件分类**：废除重叠声明，`lever_secondbrain/paths.toml` 收敛为 `dialogue`/`notes`/`writings`/`references` 四个核心文字与索引仓，其余客观流交由本地 `streams.toml`（支持 `default_role`）按需 DIY；所有适配器按物理数据形态显式归入四类 `source_kind`（`stream`、`snapshot_diff`、`batch_import`、`summary_pointer`）并共享按源 `interval_seconds` 节流与防静默断流探针；
  2. **共享降噪唯一真源**：抽出 `lever_secondbrain/capture/noise.py`（严格线性解析完整机器注入 XML 外壳与顶格系统注入头，严防误杀人类引用或讨论标签的真实发言），配合各平台协议字段过滤（如 `dsh` `data.source.kind`、`workbuddy` `conversationRequestId` 成对剔除压缩/定时轮次、`agy` 子会话与 `workflow` 隔离、`codex` `commentary` 映射 `record`）及 `cli.py` 统一流管道兜底；
  3. **历史批量回灌范式**：`markdown_archive`（`batch_import`）固化「强制预打开隐私门禁 + 真实创作日期回正（不伪造当天日期）+ 原创与剪藏分流 + 伴随音频 `media://` 指针 + 不碰增量游标、仅靠稳定 `entry_id` 幂等 + `capture tick` 拒绝调度」标准契约。
- **现行代码与文档落点**：`lever_secondbrain/capture/{registry,cli,noise,cursor}.py`、`lever_secondbrain/capture/adapters/base.py`、`lever_secondbrain/capture/adapters/platforms/`、`templates/runtime/markdown_archive_rules.example.toml`、`docs/zh-CN/CAPTURE_DESIGN.md`。

### ADR-12：主权微内核治理（`AGPL-3.0` + 类 SQLite 不收功能 PR）、二八卫星生态与单一干净代码流

- **背景与真实痛点**：个人重度自用的开源项目最容易陷入两难：要么将含历史私人提交记录的私仓直接公开导致隐私泄露，要么同时维护私有开发仓与公开精简仓背上沉重双仓合并维护税；同时外部客户端格式迭代极快，且宽松许可证无法防止商业闭源套壳白嫖、开放核心功能 PR 又会引入漫长扯皮与架构漂移。
- **曾走弯路或否决方案**：已明确否决「直接把含历史邮箱与路径的既有私仓切换 Public」「长期维护私仓/公仓两套分叉代码树」「早期草案中的 `Apache-2.0` + 主仓收纳长尾社区适配器」方案，也明确拒绝为了短期榜单流量塞入高维护税的常驻向量库、Web 重型控制台或学术刷分框架。
- **最终抉择与第一性原理依据**：采用经开源史长期验证的 **「主权微内核（`AGPL-3.0` + 类 SQLite 核心不收外部功能 PR）+ 二八母舰卫星生态 + 单一干净代码流」**：
  1. **法律与核心主权**：采用 **`AGPL-3.0`** 防止闭源套壳与云端 SaaS 白嫖，配合 `CONTRIBUTING.md` 中的贡献者版权授权声明保留未来多许可独立处置权，同时明确个人本地自用与跨 `sb-mem-v2`/CLI/MCP 协议边界对接的独立外部工具不产生源码披露义务；核心架构由维护者把控，主仓欢迎 Bugfix、安全补丁、文档/测试改进、设计 RFC Issue 与社区卫星适配器目录链接；
  2. **微内核 × 卫星适配器生态**：主流参考宿主与通用导入器留在主仓，长尾边缘数据源与行业专用适配器一律走外部独立卫星仓（`secondbrain-adapter-<tool>` + `check-adapter` 契约自检）或本地 `.runtime/adapters/` 热插件，不使主仓代码膨胀；
  3. **单一干净代码流与自动化门禁**：所有公开发布与日常演进共用同一条干净开源代码流（个人 `vault/` 与 `.runtime/` 永久 gitignored），依赖覆盖 Linux（Python 3.9 / 3.12 含 `age`）、Windows（Python 3.12）与离线 Docker 洁净室的自动 CI（macOS 原生主力开发环境持续实测并保留独立手动 `.github/workflows/ci-macos.yml`）、AST 零依赖审计、边界扫描与可复现基准脚本守住长期质量。
- **现行代码与文档落点**：`CONTRIBUTING.md`、`docs/zh-CN/ROADMAP.md`、`lever_secondbrain/tests/check_boundaries.py`、`scripts/release_audit.py`。

### ADR-13：三平面微内核策略、受控跨平面流转、写硬读韧护栏与渐进式个人/专业加固体系

- **背景与真实痛点**：长期实盘运行暴露出四类加固缺口：① 引擎各模块缺少不硬编码中文/业务目录名的统一机读平面边界，无法从代码层区分不可变真源、人类策展区与可重算缓存；② `sb_trace(mode="date")` 缺乏返回上限，当日未跑夜间摘要前查今日概览易失败或诱发扫盘，且 `views/builder` 外部模型请求缺少瞬态重试与写前坐标核验；③ `capture_cursor.json` 因持久化原始 `last_user_content` 长文本而膨胀，且日志缺少多代轮转；④ `01-记忆层/` 缺少系统级只追加/不可变文件标志封存及误录条目的受审计退出通道。
- **曾走弯路或否决方案**：否决了在引擎内硬编码具体业务/本地化目录归属的做法；否决了把仅限 root 的 `chflags`/`chattr` 硬塞进默认新手装机流程（会破坏普通用户开箱与多批历史回灌）；否决了撤回条目时物理删改 `01-记忆层/`（会破坏 SHA-256 指纹链）；也否决了在自动 GC 中无损压缩外直接删除 `curated` 文件。
- **最终抉择与第一性原理依据**：
  1. **三平面策略与安全兜底（`lever_secondbrain/runtime/planes.py`）**：通过 `paths.py` 与用户可选 `[planes]` 覆盖将所有路径动态归入 `immutable`、`curated` 或 `ephemeral`（最长前缀优先、同长按 `immutable > curated > ephemeral` 裁定、拦截符号链接越界、默认禁止核心平面降级，且任何 `vault/` 下未匹配路径一律兜底 `curated`）。
  2. **受控跨平面流转**：提供 `curated.promote_to_immutable`（`views.cli promote`）、双向门逻辑撤回（`planes.suppress_entry` 追加至 `.runtime/capture_suppressed_ids.txt`，零改写 `01-记忆层/` 并在 `writer`/`reader`/`fts`/`recall/service`/`views/builder` 全链过滤），以及硬单向门特权手术 `seal.unseal_and_transform`（`extract-out`/`redact` 动盘前强制校验完整性、改写墓碑、`integrity.reseal_paths`，并在 `finally:` 保证重新上锁）。
  3. **写硬读韧护栏**：落地 `sb_trace(mode="daily")`（摘要 + `cutoff` 后增量 + 缺失自动 `live_fallback`）、有界 `mode="date"`（默认 `50` / 上限 `500`、支持 `group_by_session` 与 `session_summary`）、`views/builder.py` 瞬态 HTTP 重试 + 先脱敏后截断 + 写前坐标验真 + 策展区防覆盖保护，以及可选独立 1.5 层 `init-curated-git`。
  4. **渐进式 `soft`/`hard` OS 封存与全局生命周期 GC**：未配置 `.runtime/hardening.toml` 时保持 `SealConfig(mode="off", configured=False)`；启用消费级 `soft` 后，`00-原则层/` 只读锁定、`01-记忆层/` 按宽限期分级封存（macOS `UF_APPEND`/`UF_IMMUTABLE`、Linux `0o444`、Windows 只读属性）并在不支持文件系统优雅降级；专业级 `hard` 升级为 `SF_APPEND`/`SF_IMMUTABLE`、`chattr +a/+i` 与 `icacls` `Administrators` 锁。全局 `gc.py` 物理免疫 `immutable` 与 `curated`，执行多代日志轮转、过期临时文件与已验证替代临时备份清理，将 `agy.py` + `cursor.py` 游标正文无损替换为 `last_user_sha256`，并将 `planes`/`seal`/`gc` 状态以只读方式接入 `runtime.health`。
- **现行代码与文档落点**：`lever_secondbrain/runtime/{planes,seal,curated,gc,config,health}.py`、`lever_secondbrain/capture/{writer,cursor}.py`、`lever_secondbrain/capture/adapters/platforms/agy.py`、`lever_secondbrain/recall/service.py`、`lever_secondbrain/views/{builder,cli}.py`、`templates/hardening/`、`docs/zh-CN/HARDENING.md`。
