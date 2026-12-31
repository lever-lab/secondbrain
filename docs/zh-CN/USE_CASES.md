[English](../USE_CASES.md) | 简体中文

# 高频使用场景与快速实战手册

大多数用户找到 **SecondBrain（`lever-secondbrain`）**，并不是为了再装一款笔记软件，而是因为在使用多个 AI 编程/对话工具和沉淀个人记录时，撞上了下面四个最具体的痛点。本文把每类痛点直接映射到最小可执行方案与 MCP 工作流。

---

## 1. 在 Claude Code、Cursor、Codex 等多 AI 工具间共享本地记忆

**痛点**：你在 Claude Code 里讲过一遍开发偏好、项目约束和踩坑教训，切到 Cursor、Codex、Antigravity（AGY）或 Qwen Code 又得重新交代；哪怕在同一个工具里，新开窗口后上周定过的方案也找不到原话。

**SecondBrain 的解法**：一套本地纯文本 Markdown 知识库，通过纯标准库 MCP 服务（`secondbrain mcp`）同时接入你所有的 AI 宿主。

```bash
# 1. 一次安装（Python 3.9+，零第三方依赖，零必填 API Key）
pipx install lever-secondbrain
mkdir -p ~/my-secondbrain && cd ~/my-secondbrain
secondbrain init --lang zh-CN --json

# 2. 按需接入你常用的宿主（带 .bak 备份与脱敏预览的无损合并）
secondbrain init --install-mcp claude_code --dry-run && secondbrain init --install-mcp claude_code --apply
secondbrain init --install-mcp cursor      --dry-run && secondbrain init --install-mcp cursor      --apply
secondbrain init --install-mcp codex       --dry-run && secondbrain init --install-mcp codex       --apply
```

**立刻生效的变化**：
- 在 Claude Code 里说一句“记住我的偏好：前端一律用 `pnpm`，任何线上变更前必须先 `--dry-run`” → Agent 调用 `sb_capture(kind="pref")` 落盘。
- 切到 Cursor 或 Codex 开工 → Agent 调用 `sb_brief` / `sb_recall`，立刻拿到你的实时偏好、历史决定以及可回溯的 `rel_path#entry_id` 原话坐标。

---

## 2. 不要向量库、不要 Docker、不交 API 费的纯本地 AI 记忆

**痛点**：云端记忆服务（`mem0`、`Zep` 等）往往要求把私人对话上传第三方服务器、持续消耗 Embedding/LLM API 费用，或者要在本地维护一套笨重的 Docker + 向量数据库，动辄和原始笔记脱节。

**SecondBrain 的解法**：
- **零第三方依赖**：100% 纯 Python 3.9+ 标准库运行（内置 `sqlite3` FTS5）。
- **零必填 API Key**：双本地 FTS5 索引（`fts5.sqlite` 管不可变 `01-记忆层`，`upper_fts.sqlite` 管治理后的 `02-上层空间`），本地毫秒级检索。
- **把语义扩展交给正在对话的 Agent**：遇到概念性或跨语种查询时，调用方 Agent 直接把意图扩展为同义/中英变体词，通过一次 `sb_recall(queries=[...])` 完成服务端合并去重——无需常驻本地向量模型，也能拿到高质量跨语种召回。
- **人声防稀释双池**：单独保护 `user`/`note` 人类原声检索池，防止超长 AI 回复把你自己的简短结论挤出结果页。

基准测试与架构取舍详见 [检索层设计](RETRIEVAL_DESIGN.md) 与 [横向方案对比](COMPARISONS.md)。

---

## 3. 自动归档本机 AI 聊天记录与笔记，且代码级防止 AI 乱改

**痛点**：你最有价值的架构推理、排障复盘和个人思考散落在不同客户端的私有 JSONL 日志里；而给 Obsidian 接上普通可写 MCP 后，AI 一旦误判就可能悄无声息改坏你亲自确认过的笔记。

**SecondBrain 的解法**：
- **先只读探测，再一次确认入库**：
  ```bash
  secondbrain init --discover-summary --json
  secondbrain capture discover --write-config
  secondbrain capture tick --with-index --json
  ```
- **开启后台静默增量采集**（原生支持 macOS `launchd` / Linux `crontab` / Windows 无黑框计划任务）：
  ```bash
  secondbrain init --install-scheduler --dry-run
  secondbrain init --install-scheduler --apply
  ```
- **代码级三平面写权硬隔离**：
  - `00-原则层/` 运行期**绝对只读**，普通 Agent 无法篡改你的底层原则。
  - `01-记忆层/` 是**只追加** `sb-mem-v2` 纯 Markdown，支持纯标准库 SHA-256 前缀防篡改指纹链（`secondbrain safeguards integrity init --json`）。
  - `02-上层空间/个人认知/` 强制**相对权威态与写权锁**——AI 写入锁死为 `authority: auto`，永远无法覆盖人类标记为 `confirmed` / `verified` 的判断。
  - 标有 `ai-stop` 或位于受保护目录的文件，在进入索引与读取前直接硬拦截。

---

## 4. 单中心远程 MCP 与办公电脑只读隔离

**痛点**：用 iCloud、Dropbox 或 Syncthing 在家用机和公司电脑之间同步个人知识库，既容易冲突，又不敢把全量私人记录直接同步到办公设备硬盘上。

**SecondBrain 的解法**：只在主力机（例如家用桌面主机或 Linux 服务器）保留**唯一真源库**，办公电脑通过 SSH MCP、TLS 443 无状态 `POST /mcp` 或 `--remote` HTTPS 代理按需远程检索，并可配置只读 `read_token` 实现物理隔离。

详细拓扑与部署步骤见 [部署与多机中继指南](DEPLOYMENT.md) 及 [安全与隐私模型](../../SECURITY.md)。

---

## 下一步阅读

- 客观对比其他主流记忆方案：[横向方案对比（`docs/zh-CN/COMPARISONS.md`）](COMPARISONS.md)
- 让你的编程 Agent 一次确认全自动装机：[AI 一句话装机指南（`docs/zh-CN/AGENT_ONBOARDING.md`）](AGENT_ONBOARDING.md)
- 解锁进阶能力（Apple Notes 镜像、旧 Markdown 笔记回灌、DIY `streams.toml`、`age` 加密冷备）：[用户手册（`docs/zh-CN/USER_MANUAL.md`）](USER_MANUAL.md)
