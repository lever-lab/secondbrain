[English](../SAFEGUARDS_DESIGN.md) | 简体中文

> **[只读历史归档]** 本文件为早期阶段 4（`04-safeguards-review/`）历史设计稿，仅作机制溯源留档，**不再更新**。现行防呆与复盘架构、语义 `audit` 与夜间 `promote-scan` 规范请查阅：[`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md)、[`../../zh-CN/INTERFACES.md`](../../zh-CN/INTERFACES.md) 与 [`../../zh-CN/GOVERNANCE_AND_CHANNELS.md`](../../zh-CN/GOVERNANCE_AND_CHANNELS.md)。

# 防呆与复盘层设计（`04-safeguards-review/` · 历史归档）

状态：**历史阶段设计参考（目录结构与调度入口以 [`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md) 与 [`../../zh-CN/ROADMAP.md`](../../zh-CN/ROADMAP.md) 为准）。** 现行运行态位于 `02-上层空间/防呆与复盘/`，由 `scripts/jobs/nightly.sh` 与 `scripts/jobs/monthly.sh` 经 `scripts/run_locked_job.sh` 统一调度。

本文规定阶段 4（`04-safeguards-review/`，本地化名称 `04-防呆与复盘层/`）：记录系统踩过什么坑、如何防止再踩、原则有没有真被执行。它与不变的总原则（`00-principles/`）、逐字证据底座（`01-memory/`）、派生的事件与视图（`02-events-views/`，见 [`VIEWS_DESIGN.md`](VIEWS_DESIGN.md)）以及长期认知（`03-cognition-knowledge/`，见 [`KNOWLEDGE_DESIGN.md`](KNOWLEDGE_DESIGN.md)）并列。

## 1. 定位与边界

| 层 | 回答的问题 |
| --- | --- |
| `00-principles/` | 长期原则与红线是什么？ |
| `03-cognition-knowledge/` | 我想明白了哪些长期管用的认识？ |
| `04-safeguards-review/` | 系统踩过什么坑、怎么防止再踩、原则有没有真被执行？ |

`04` 层**不是越堆越厚的检讨书**，而是一个闭环：把反复出现的问题不断沿信任倒金字塔下压（优先架构与脚本或硬校验，其次技能，最后才是提示词），让这一层自己越变越轻。

## 2. 极简双文件布局

通用示例：

```text
04-safeguards-review/
├── review-ledger.md          # 偏差与闭环台账
└── safeguard-checklist.md    # 高危活清单
```

本地化私有 vault 可以为同样两个角色使用自己的文件名，运行态会自动识别已存在的那一对。

### 2.1 `review-ledger.md`：偏差与闭环台账
- **只记录有证据的偏差**和**重复提醒（同一问题第 2 次被提出）**。
- 每条结构化记录包含四个核心字段：
  1. **偏差事实**：发生了什么，附证据。
  2. **根因**：为什么发生。
  3. **下压到哪一层**：`architecture`、`script`、`skill` 或 `prompt`。
  4. **是否已验证闭环**：否，或是并附验证证据。
- 带 `failure_class` 的条目还会记录第 3.1 节的双层触发字段：风险等级、第几次出现、是否先做轻量修正、是否需要同类横扫与硬校验，以及是否已 `escalated`（升级）。
- 台账中已有的自由格式历史原样保留；结构化条目只追加，不改写先前内容。缺少这些新字段的旧条目仍可正常读取和继续追加。

### 2.2 `safeguard-checklist.md`：高危活清单
- **只保留**目前**还写不成硬脚本或硬校验**、但动手前必须盯住的高危红线。
- 它是活清单，保持简短，让 Agent 读取时信噪比更高。

## 3. 闭环

1. 有证据的踩坑，或第 2 次重复提醒，自动记入台账。
2. 修复沿信任倒金字塔下压，优先架构或脚本 / 硬校验。
3. 用真实证据验证闭环（通过的检查、测试或提交）。
4. **毕业移出**：某项防呆一旦写成硬脚本或硬校验，**并且验证通过**，就从活清单移出。历史仍可在台账中审计。

整个闭环默认全自动、零打扰。只有碰到单向门改动才打断用户。

### 3.1 双层触发与故障类别

每次偏差或重复提醒都使用一个固定的 `failure_class` 标签归类：

| 标签 | 记录的问题 |
| --- | --- |
| `contract_drift`（契约漂移） | 文档、协议、路径或接口与实现悄悄分叉。 |
| `shallow_verification`（浅层验证） | 没有核对真实运行证据就声称完成或正确。 |
| `boundary_leak`（边界泄漏） | 数据、写入或注意力越过了规定的层、vault、隐私或权限边界。 |
| `premature_automation`（过早自动化） | 还没理解手动流程和失败模式就自动化或硬性约束。 |
| `missed_sync`（漏同步） | 源内容变化后，派生副本、索引、游标或镜像没有刷新。 |

升级分两层：

- **高危 / 结构性问题**：第一次出现就标记同类横扫（排查同一故障类别的其他实例）并要求硬校验或脚本下压；修复优先落到架构或已验证的检查上。
- **低风险问题**：第一次出现先做轻量修正，并在条目上保留 `failure_class` 标签。若同一问题或同一故障类别第二次出现，条目自动标记 `escalated`（已升级），必须进入防呆清单、脚本、硬校验或架构修复。

第 2 次只是兜底警报，不是允许再犯的额度。只有脚本解决不了的长期规则才提升到细分原则，并且提升后要从活清单中去除重复项。

## 4. 复盘节奏

- **每日安静复盘（本地时间 22:30）**：检查是否有新的未闭环偏差和待本人拍板的事项。没有就完全安静，不发消息。此前每日复盘已报过的未闭环项不会再作为“新”项重复报告；未解决的待拍板事项会持续报告，直到解决。
- **每月安静巡检**：检查长期未闭环的台账项（默认超过 30 天）、关联台账已闭环且已由架构或脚本落实的活清单项，以及可归档的旧闭环条目（默认闭环超过 90 天）。没有需要关注的内容就保持安静。清理默认只做 dry-run，除非显式应用；应用后的清理可回滚：移出的清单项仍记录在台账中，归档条目是移到同目录的归档文件，而不是删除。

本阶段不安装定时任务；在决定调度方式之前，命令均为手动执行。

## 5. 运行态（已实现）

手动 CLI，仅用标准库：`python3 -m lever_secondbrain.safeguards.cli <命令>`。每个命令都接受 `--vault` 与 `--lang zh|en`。

| 命令 | 作用 |
| --- | --- |
| `init` | 确保台账与活清单存在。已有文件（包括自由格式历史）绝不覆盖。 |
| `record --fact 文本 --cause 文本 --target architecture\|script\|skill\|prompt [--title 文本] [--kind deviation\|reminder] [--checklist 编号] [--failure-class 标签] [--risk low\|high\|structural] [--decision] [--date YYYY-MM-DD]` | 向台账追加一条结构化记录。`--failure-class` 取上述五个固定标签之一；`--risk high` 或 `--risk structural` 会在首次出现时标记同类横扫与硬校验要求，`--risk low` 则先做轻量修正并打标签，同一问题或类别第二次出现时自动升级。`--decision` 表示该条等待本人拍板。 |
| `close 编号 --evidence 文本 [--enforced-by 层级] [--graduate \| --keep-checklist]` | 将结构化条目标记为已验证闭环。若它关联活清单项，且修复由架构或脚本落实，则自动将该项从活清单移出。 |
| `checklist-add 标题 [--why 文本] [--ledger 编号]` | 新增一条暂不能脚本化的高危活清单项。 |
| `checklist-remove 编号 --reason 文本` | 从活清单移除一项；有关联台账条目时，把原因记到该条目上。 |
| `daily-review [--peek]` | 每日安静检查。干净时输出 `"status": "quiet"` 并退出 0；否则输出发现并退出 3。`--peek` 不更新上次复盘状态。 |
| `monthly-audit [--apply] [--stale-days 30] [--archive-days 90] [--today YYYY-MM-DD]` | 每月安静巡检，默认 dry-run。安静时退出 0，需要关注时退出 3。 |
| `audit [--date YYYY-MM-DD \| --days N] [--end YYYY-MM-DD] [--dry-run] [--resume] [--full-backfill] [--workers 1\|2]` | 对 `01-memory` 做五字段语义审计。模型可为每条发现可选地输出一个固定 `failure_class` 标签；缺少该标签不会让原本有效的发现作废。按分块保存检查点以支持 `--resume`；跨度 7 天及以下且结束日不早于昨天的窗口视为最近一周，结束日早于昨天或跨度超过 7 天的窗口需要 `--full-backfill`。 |
| `status` | 台账未闭环 / 已闭环计数、自由格式台账文本中已有的未闭环勾选项，以及活清单计数。 |

自由格式台账文本中以 `- [ ] **标题**` 写出的已有未闭环项，会计入未闭环并纳入复盘，但 CLI 不会改写它们；关闭这类条目请直接编辑台账文本，以保持其历史完整。
