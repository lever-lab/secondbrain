[English](../KNOWLEDGE_DESIGN.md) | 简体中文

> **[只读历史归档]** 本文件为早期阶段 3（`03-认知与知识层/`）历史设计稿，仅作机制溯源留档，**不再更新**。现行个人认知架构、双模式提炼（`prepare`/`apply`）与 Phase 8B 相对权威治理规范请查阅：[`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md)、[`../../zh-CN/INTERFACES.md`](../../zh-CN/INTERFACES.md) 与 [`../../zh-CN/GOVERNANCE_AND_CHANNELS.md`](../../zh-CN/GOVERNANCE_AND_CHANNELS.md)。

# 认知与知识层设计（`03-认知与知识层/` · 历史归档）

状态：**历史阶段设计参考（目录结构与输入口径已被 [`../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md`](../../zh-CN/ARCHITECTURE_REDESIGN_DRAFT.md) 与 [`../../zh-CN/ROADMAP.md`](../../zh-CN/ROADMAP.md) 替代）。** 现行运行态拆分为 `02-上层空间/个人认知/`（直读 `01-记忆层/` 原始记录，不再用每日事记作二次摘要输入，缓冲池名为 `待验假设池.md`）与 `02-上层空间/领域知识/`；每周调度入口为 `scripts/jobs/weekly.sh`。

本文定义第二大脑 v2 阶段 3（`03-认知与知识层/`）的完整设计。它位于派生的事件与视图层（`02-事件与视图层/`，见 [`VIEWS_DESIGN.md`](VIEWS_DESIGN.md)）和只增不改的原话证据底库（`01-记忆层/`）之上，负责长期沉淀。

## 1. 与阶段 2（事件与视图层）的边界

| | `02-事件与视图层/` | `03-认知与知识层/` |
| --- | --- | --- |
| 回答的问题 | 做了什么事、做到哪一步？ | 跨过具体事件之后，留下了哪些长期管用的认识？ |
| 内容单元 | 跟时间和进度走的事件、进展与当前状态 | 与时间脱钩的认识、框架、判断，以及还在琢磨的念头 |
| 时间 | 跟随日期与进度，事完即归档 | 按专题组织，不跟日期走 |
| 可重建性 | 纯派生视图，可从 `01-记忆层/` 与事实文件重建 | 来源于 `01-记忆层/`，但会随时间被整理（升格、归并、修正轨迹、移除），因此变更靠 Git 历史保留，不做盲目重生成 |

`03` 层不替代 `02` 层：问现状仍路由到 `02`；问“我怎么看、我学到了什么、我在琢磨什么”才路由到 `03`。

本设计要避开两个坑：

1. **把每天的聊天碎片塞进知识层**，变成 AI 批产的噪音。
2. **做成重度手工卡片盒**，要求用户手动分类、挪文件，最后没人维护。

## 2. 零摩擦自动化（双向门）

写入 `03` 层（含念头孵化池）完全可回滚，且绝不改动 `00` 原则层与 `01` 记忆层，因此属于双向门：

- **不设人工事前确认门槛。** 条目自动进入，不逐条请用户点头，避免为可回滚的动作消耗注意力。
- **纠错放在事后**，通过“移除 + 说明原因”完成（见第 4 节）。
- 每次自动写入都是普通文件变更，可用 Git 回退。

## 3. 准入：质量门槛，0～N 条，不设固定配额

### 3.1 每周后台提炼
- **每周**在后台自动运行一次，跨几天观察，让反复琢磨的想法浮出来，减少把某一天的情绪或半截讨论误当成长期认知的情况。
- 使用通过外置模型池配置的**质量优先推理模型**。质量优先于成本和速度；模型按提炼质量选择，可通过配置更换。它使用统一模型配置中的 `quality` 档；该档省略时自动回退到 `default` 档（见 [`../../zh-CN/MODEL_CONFIG.md`](../../zh-CN/MODEL_CONFIG.md)）。
- **不设固定配额。** 没有达到门槛的内容就写 **0** 条；有多条真正的洞察就写 **N** 条。绝不为凑数塞入水货。
- **分层输入：** 对周期内每一天，如果存在该日的 Layer 02 每日事记（`<daily_dir>/<日期>.md`，每日目录由配置的 views 目录解析），就用脱敏后的日记正文作为当天的紧凑表示，并明确标为当日 Layer 02 日记；否则按原提炼逻辑回退到该日的 `01-memory/` 条目（角色 `user`、`assistant`、`note`、`import`，同样逐条截断并脱敏）。两者都没有的日期会报告为无输入。提炼反馈、孵化池、现有大类、大类变更日志与现有专题页始终作为固定上下文附带。时间窗口继续支持 `--end`/`--days`，也可用 `--from`/`--to` 显式指定。
- **预算感知的分块 map-reduce：** `--max-chunk-chars`（默认 60000）限制任意一次模型调用的完整 prompt 大小（system + user）。如果整个分层输入能放进一次 prompt，就保持今天的行为，单次调用并使用现有输出 schema。否则按日期边界切块；单日文本过大时再按行/条边界拆分，确保每块连同固定上下文的完整 prompt 不超过预算。每个分块运行一次 map 提炼，只返回候选长期条目（`{"candidates": [...]}`，允许 0 条）；最后对所有候选运行一次 reduce/合并调用，输出与今天相同的 schema（`incubator_add`、`incubator_drop`、`promote`、`merge`、`revise`、`new_categories`），并复用原有的来源校验、敏感检查、防膨胀阈值与应用逻辑。prompt 会要求模型引用 Layer 02 日记反引号里的 `01-memory/` 精确坐标，不能只引用日记路径；来源校验仍只接受已知的 `01-memory/` 坐标，并稳健去除坐标两侧的反引号和空白。若 reduce prompt 超预算，可以裁剪候选的 detail 文本，但不得静默丢弃候选。map 返回非法 JSON 时直接抛错，不写入任何部分结果。
- 每条长期内容仍然必须引用 `01-memory/` 来源；Layer 02 日记只承担紧凑脉络输入的角色。

### 3.2 即时捕捉
- 用户随口让记一下（“记一下”“留个念头”“先记下来”，或英文 “jot this down”“save this thought”“note this down”）时，Agent 技能立即从仓库根目录运行 `python3 -m lever_secondbrain.knowledge.cli capture "<想法>"`。念头照常写入 `01-memory/` 随手记，同时立即放入念头孵化池；`--coordinate <坐标>` 可改为关联已有的 `01-memory/` 条目，不重写 Layer 01。
- 确定性兜底命令 `capture-scan [--date YYYY-MM-DD | --days N] [--end YYYY-MM-DD] [--dry-run]` 只扫描 `user` 条目中的上述触发词（英文不区分大小写，并拒绝“登记一下”这类中文复合词），跳过引号内的元讨论与粘贴的说明/配置文本，跳过敏感念头，并把匹配条目以原坐标关联进孵化池。它是幂等的：已出现在孵化池条目或专题页来源中、或已写入提炼反馈文件（被移除或已升格）的坐标都会被跳过。
- 之后的每周提炼按同一质量门槛对孵化池条目做归并、升格或清理。

## 4. 事后移除与原因反馈闭环

- 用户发现不合适的 `03` 层条目时，可以**一句话**移除，并顺口说明原因（例如“这是工具折腾细节，不算认知”）。
- 移除动作与原因写入提炼反馈文件（`提炼排除与偏好.md`，英文 `extraction-feedback.md`），记录日期和被移除条目的引用。
- **每周提炼运行前都会先读这份反馈文件**，从而在后续运行中避开已被否定的噪音类型。闭环让提炼越跑越准，而不需要用户维护额外的常驻规则。
- 被移除的条目仍可从 Git 历史找回。

## 5. Agent 优先的干净 Markdown

- **第一优先级是 Agent 好检索、好推演。** 每条判断结论前置，写成简洁的结构化判断块，并引用 `01-记忆层/` 中的来源 `entry_id`（必要时附 `coordinate` 坐标），任何说法都能追溯到原话。
- **同时保持干净、人可读的 Markdown**，偶尔用 Obsidian 或任意编辑器打开也能顺畅阅读。
- 目录保持扁平、极简。本设计**不要求**手工维护双链图谱、标签体系或目录导航页（MOC）。

## 6. 目录结构、升格与动态分类

### 6.1 极简起始布局
每个库从一个小而核心的领域目录集合起步，**可按库配置**，另加两个文件。通用示例：

```text
03-cognition-knowledge/
├── thinking-and-reading/      # 思维框架、读书拆解、跨领域洞察
├── professional-practice/     # 专业与经营认知（严格脱敏）
├── topic-research/            # 长期专题研究
├── thought-incubator.md       # 尚在发酵的半成品念头
└── extraction-feedback.md     # 每次每周提炼前读取的移除记录与原因
```

本地化的私有库可以为同样的角色使用自己的目录名和文件名。

### 6.2 自动升格与归并
- 孵化池中的念头何时成熟为独立专题页、归入哪个领域目录、哪些重叠页面应当合并，都由后台自动决定。
- 用户不需要手动建文件或挪目录。
- **成熟条目升格：** 每次提炼都会逐条审视当前孵化池中的全部条目，包括此前运行留下的条目。孵化池中已经是清晰、可复用、且有所引证据支撑的原则或判断，并且明确适合某个现有大类时，升格为该大类下的专题页，不再长期停在孵化池里。半成品片段、开放问题和未经实证的假设继续留在孵化池。升格同样遵守 0～N 条规则：没有合格条目时升格 0 条。
- **自进化视角（怀疑 · 批判 · 分析 · 实证）：** 已有知识条目被视为带有自身前提、可被证伪的当前最优解。单次提炼和 reduce 归并的 prompt 要求模型把新证据和孵化池条目与现有专题页对照，主动寻找矛盾、被削弱之处和前提变化。新证据与某页矛盾、削弱该页或改变其前提时，使用 `revise` 保留修正轨迹，而不是另加一条互相冲突的笔记。map 分块阶段会标出复述、扩展、矛盾或削弱已有孵化池条目或专题页的候选，便于 reduce 阶段升格、修订或避免重复。未经实证的假设留在孵化池，直到有证据支撑。来源坐标校验、脱敏、排除反馈闭环和防膨胀阈值保持不变。

### 6.3 认知修正轨迹
新认识推翻旧看法时，**不抹掉旧想法**，在页内保留一行轨迹：

`曾认为 X → 某日（YYYY-MM-DD）因 Y 修正为 Z`

让认知升级的脉络始终可见。

### 6.4 动态新增大类
- 领域目录不是固定不变的。长期运行中，如果发现某些洞察**反复成簇**，且确实装不进任何现有领域目录，系统可以新建一个顶层领域大类。
- 只有达到**防膨胀阈值**时才新增，例如同一簇内容跨多次会话或连续数周反复出现，且无法合理归入现有目录。这遵循“如无必要，勿增实体”。
- 每次新增大类都记录新增原因，并且可以回退。

## 7. 隐私与脱敏底线

- `03` 层**绝不包含任何可识别个人身份的信息**。
- 敏感专业领域（例如受监管或面向客户的执业场景）**严格脱敏**：只保留通用知识、规律与判断，不保留任何可识别细节。
- 这是单向门底线，优先于某条洞察的完整度。

## 8. 运行态（已实现）

手动命令，仅用标准库：`python3 -m lever_secondbrain.knowledge.cli <命令>`。

| 命令 | 作用 |
| --- | --- |
| `init [--lang zh\|en] [--category 名称 ...]` | 缺少时创建知识层目录、默认或指定的领域目录、念头孵化池和反馈文件；已有文件不会被覆盖。本地化 vault 使用本地化名称。 |
| `capture [文字 ...] [--coordinate 坐标]` | 即时捕捉。给文字时，先通过现有随手记适配器写入 `01-记忆层` 随手记，再把念头连同该条坐标放入孵化池；给 `--coordinate` 时，改为关联已有的 `01` 层条目。不要求用户使用新的关键词；用户随口让记一下时由 Agent 技能调用。 |
| `capture-scan [--date YYYY-MM-DD \| --days N] [--end YYYY-MM-DD] [--dry-run]` | 兜底扫描器：只扫描 `user` 条目的随口记触发词。支持中文与英文触发短语，跳过引号内元讨论、粘贴的说明/配置文本、敏感念头，以及已关联到孵化池/专题页或已出现在提炼反馈文件中的坐标。报告扫描日期、计数、已捕捉坐标/id 与跳过计数；`--dry-run` 不写入。 |
| `extract [--end YYYY-MM-DD] [--days 7] [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--max-chunk-chars 60000] [--dry-run]` | 用 `quality` 档对时间窗口做每周提炼。先读反馈文件，再读孵化池、专题页、大类、大类变更日志和分层周期输入：某日有 Layer 02 每日事记时优先用该日日记，否则回退到该日的 `01-记忆层` 条目（`user`、`assistant`、`note`、`import`；输入在发送前先脱敏）。在 `--max-chunk-chars` 预算内时单次调用沿用现有 schema；超出时按日期/行切块，先运行 map 候选提炼，再运行一次 reduce/合并，然后复用原有应用逻辑。0～N 条，不设配额，不做事前确认。执行新增、清理、升格、归并、带修正轨迹的修订，以及新增大类。`--dry-run` 报告周期、使用日记/回退/无输入的日期、分块数、各块 prompt 字符数、预算合规情况、计划模型调用次数和解析出的模型档位，不调用模型、不写入。 |
| `remove ID --reason 原因` | 移除假设池条目 id 或未核定正式页（`正式认知/页面.md`），并在反馈文件写入结构化 `reject_noise` 排除块（`<!-- sb-c exclusion: {...} -->`）；拒绝直接删除 `confirmed` / `verified` 页。 |
| `consolidate [--write-moc] [--dry-run] [--json]` | 生成或预览只读权威分栏主题索引（`主题索引.md` / `topic-index.md`，含置顶常用、已确认与复验、自动沉淀及底部折叠退役区），并仅在活跃页间检测重复/冲突候选。 |
| `confirm PAGE [--coord COORD] [--date YYYY-MM-DD] [--note TEXT] [--pin]` | 原地人工确认正式认知页（`auto` / `needs_review` → `confirmed`；当合并确认记录与正向 `helpful` 反馈后的独立日期数或非空坐标数达到 2 及以上时自动升为 `verified`）。同 `(date, coord)` 幂等去重；拒绝 `superseded` 页；`--pin` 同步刷新 `.runtime/state/pinned-brief.md`。 |
| `supersede PAGE --by TARGET_PAGE --reason TEXT [--date YYYY-MM-DD]` | 原地将正式页标记为 `superseded`（绝不删文件），写入 `superseded_by` / `superseded_reason` / `superseded_at`，自动清 `pinned=False` 并刷新 `.runtime/state/pinned-brief.md`。 |
| `feedback TARGET --kind helpful\|reject_noise\|defer --reason TEXT [--coord COORD] [--date YYYY-MM-DD] [--pin]` | 结构化人工反馈：`helpful` 记录正向实战回执（`confirmed` 页跨日/跨坐标独立证据达标时自动升为 `verified`；`auto` 页绝不越级，仅返回 `suggest_confirm: true`）；`reject_noise` 移除未核定页/假设并写结构化 `reject_noise` 排除块（硬拒删 `confirmed`/`verified` 页）；`defer` 将正式页原地转为 `needs_review`（绝不删文件），或将假设移出活池并写可逆 `defer` 排除块。 |
| `unexclude EXCL_ID [--reason TEXT]` | 可逆撤回排除文件内指定 `EXCL_ID`（置 `active=False` 并保留审计历史），立即解除对 `extract`/`apply` 与 `capture-scan` 的拦截。 |
| `pin PAGE` / `unpin PAGE` | 切换非退役正式页的 `pinned` 置顶状态，并同步刷新 `.runtime/state/pinned-brief.md`。 |
| `list [--authority S] [--pinned] [--include-superseded]` | 只读按权威分栏输出 JSON（`confirmed_and_verified`、`needs_review`、`auto` 与可选 `superseded`）及统计计数。 |
| `brief [--out PATH] [--dry-run]` | 编译极简只读投影 `.runtime/state/pinned-brief.md`（聚合置顶认知页、置顶外部资产、`needs_review` 与 `review-queue` 待复核计数），零改写 `vault/`。 |
| `status` | 列出大类、孵化池条目和专题页。 |

### 8.1 Phase 8B 相对权威治理、代码写权硬锁与防误杀排除（现行运行态）

- **原地动态相对态（`lever_secondbrain/knowledge/governance.py`）**：正式认知页保留在 `正式认知/`（`formal/`）原路径不断链，通过 `VALID_AUTHORITIES = ("auto", "confirmed", "verified", "needs_review", "superseded")` 演进；历史无字段页读取时自动归一化为 `authority="auto"`、`pinned=False`、`confirmations=[]`、`feedback=[]`，实现零迁移向后兼容。
- **代码层 AI 写权硬锁**：`apply_extraction()` 对 `formal_add` 与 `promote` 强制写入 `authority="auto"`（忽略任何伪造的 `authority`/`pinned` 字段）；AI `revise` 命中 `confirmed` / `verified` 页时硬拦截、绝不改动原页，脱敏并幂等去重追加至 `待复核建议.md`（`review-queue.md`），返回 `deferred_review` 与 `skipped`（`protected_confirmed_page_queued`）；命中 `superseded` 页直接跳过（`superseded_page`）。
- **负面排除「仅拦旧证、新证可复活」**：`extraction-feedback.md` 中活跃 `reject_noise` 排除块仅拦截全部来源均落入旧排除坐标的候选（`excluded_old_evidence`），若候选带有来源日期严格晚于 `excluded_at` 的新证据则放行复活（部分重叠时在报告记录 `revived_from_exclusion`）；`unexclude` 一键可逆撤回并保留历史。
- **读侧权威硬分栏与跨模块 `pin`**：`consolidate` 输出四分区主题索引（置顶常用 / 已确认与复验 / 自动沉淀 / 底部折叠退役区）并在重复/冲突检测中跳过 `superseded` 页；认知页与外部资产（`lever_secondbrain.assets.cli pin|unpin`）共享显式置顶，统一投影至 `.runtime/state/pinned-brief.md`。

实现细节：

- 孵化池条目和专题页带有 HTML 注释，记录 id 和来源坐标，便于溯源和按 id 移除。
- 脱敏：手机号、身份证号、邮箱、银行卡号、疑似密钥字符串、就医个人标识和本地个人标记，会在模型输入中被替换；生成结果中仍含这些内容的条目会被跳过；含这些内容的即时捕捉只保留在 `01` 层。
<!-- quota-ok: anti-bloat stability threshold backed by multi-day evidence -->
- 新增大类的防膨胀阈值：至少 3 个有效条目，其来源覆盖至少 3 个不同日期且跨度至少 7 天，并记录原因。创建记录及原因写入知识层内的 `_categories.md`，删除该目录即可回退。
- 分层提炼从 `<views>/<daily_dir>/<日期>.md` 读取 Layer 02 每日事记；日记可用反引号引用 `01-memory/` 坐标，提炼 prompt 要求模型把这些精确坐标带入候选条目。预算按每次调用的完整 system + user prompt 计算；超长单日按行/条边界继续拆分；reduce prompt 超预算时只缩短候选 detail 文本，绝不静默丢弃候选。
- 本批未安装定时任务；每周提炼目前为手动命令。

## 9. 设计批次不包含的内容

- 本设计批次不包含 `lever_secondbrain/` 运行时代码、定时任务或模板变更。
- 不向 [`../../zh-CN/REFERENCES.md`](../../zh-CN/REFERENCES.md) 新增条目：本设计来自项目自身的讨论定稿，没有实际采用某个外部做法。
