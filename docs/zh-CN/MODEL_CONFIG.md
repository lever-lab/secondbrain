[English](../MODEL_CONFIG.md) | 简体中文

# 外置模型配置

> 总导航见 [文档中心](README.md)。状态：**已定稿并泛化收口（支持任意 OpenAI 兼容接口与通用自定义请求头）。**

> **核心闭环零模型可用**：采集、FTS5 检索、上层索引、5 个 MCP 原语、防篡改指纹链与加密冷备**均不依赖任何外置模型**；未配置 `.runtime/models.env` 时 `lever_secondbrain.runtime.health` 保持绿色 `OK`。

仅当你希望自动运行 `02-上层空间/事实与状态/`（每日事记与事件视图）、`02-上层空间/个人认知/`（独立 API 模式每周认知提炼）或 `02-上层空间/防呆与复盘/`（语义 `audit`）时，才需要配置本文件。

## 1. 统一的本地配置文件

- 路径：`.runtime/models.env`（位于已被 Git 忽略的 `.runtime/` 目录内）。
- 格式：每行一个 `KEY=value`，`#` 开头为注释。更换服务商或模型不需要改代码。
- 权限：`chmod 600`，仅文件所有者可读。

## 2. 两个档位与通用自定义请求头

| 档位 | 用途 | 是否必填 |
| --- | --- | --- |
| `default`（默认档） | 日常任务，例如 `02-上层空间/事实与状态/` 每日视图生成 | 启用外置模型时必填 |
| `quality`（质量档） | 质量优先的任务，例如 `02-上层空间/个人认知/` 每周提炼与 `防呆与复盘/` 五字段语义 `audit` | 可选。缺失字段逐项**自动回退到 `default`** |

每个档位包含三项基础设置与一项可选自定义请求头：

```bash
SB_MODEL_DEFAULT_BASE=     # OpenAI 兼容接口的基础地址（不含 /chat/completions）
SB_MODEL_DEFAULT_KEY=      # 该服务商的 API Key
SB_MODEL_DEFAULT_MODEL=    # 模型名称
# 可选：JSON 键值字典，支持 {uuid} 占位符（每次请求自动替换为新 UUID hex）
# SB_MODEL_DEFAULT_HEADERS='{"X-Request-Session":"ses_{uuid}"}'

SB_MODEL_QUALITY_BASE=     # 可选
SB_MODEL_QUALITY_KEY=      # 可选
SB_MODEL_QUALITY_MODEL=    # 可选
# SB_MODEL_QUALITY_HEADERS='{"X-Request-Session":"ses_{uuid}"}'
```

- 引擎不再对任何特定商业服务商做域名或私密配置硬编码；凡需要附加自定义路由/会话请求头的聚合网关或代理，统一通过 `SB_MODEL_DEFAULT_HEADERS` / `SB_MODEL_QUALITY_HEADERS`（及 `views` 层可选 `SB_VIEWS_HEADERS`）声明即可。
- `python3 -m lever_secondbrain.runtime.models` 输出非敏感摘要时，仅展示 `custom_header_keys`（请求头名列表），绝不打印 API Key 或请求头取值。

## 3. 通用服务商预设

把其中一个配置块复制到 `.runtime/models.env`，替换 Key 占位符即可。`quality` 档使用同样的配置块，只需把 `DEFAULT` 改为 `QUALITY`。

### 任意 OpenAI 兼容接口 / 自建聚合网关
```bash
SB_MODEL_DEFAULT_BASE=https://api.example.invalid/v1
SB_MODEL_DEFAULT_KEY=<your-api-key>
SB_MODEL_DEFAULT_MODEL=<model-name>
# 若上游网关要求按请求附带会话或路由头，可取消下方注释：
# SB_MODEL_DEFAULT_HEADERS='{"X-Session-Id":"ses_{uuid}"}'
```

### Google Gemini（OpenAI 兼容接口）
```bash
SB_MODEL_DEFAULT_BASE=https://generativelanguage.googleapis.com/v1beta/openai
SB_MODEL_DEFAULT_KEY=<your-gemini-api-key>
SB_MODEL_DEFAULT_MODEL=gemini-pro-latest
```

### 本地 Ollama（纯离线）
```bash
SB_MODEL_DEFAULT_BASE=http://127.0.0.1:11434/v1
SB_MODEL_DEFAULT_KEY=ollama
SB_MODEL_DEFAULT_MODEL=<local-model-name>
```

Ollama 不校验 Key，但该项不能为空，填任意占位值即可。

## 4. 快速配置（3 步）

1. 创建文件：
   ```bash
   touch .runtime/models.env
   ```
2. 打开文件，粘贴第 3 节中的一个预设配置块；如有需要，再加一个 `quality` 配置块。
3. 把 API Key 粘贴到占位符处，然后收紧文件权限：
   ```bash
   chmod 600 .runtime/models.env
   ```

## 5. 安全规则

- `.runtime/` 已被 Git 忽略。绝不提交 `.runtime/models.env`，也不要把它复制进 `vault/`、文档或日志。
- 保持 `chmod 600`。
- 绝不在聊天、Issue 或命令输出中打印、回显或粘贴 API Key 或敏感自定义请求头。文档和示例一律使用占位符。
- Key 只保存在执行模型调用的机器上，不通过 Git 同步。

## 6. 与既有 `SB_VIEWS_*` 变量的兼容

`lever_secondbrain.views` 视图生成器兼容既有 `SB_VIEWS_API_BASE`、`SB_VIEWS_API_KEY`、`SB_VIEWS_MODEL` 与可选 `SB_VIEWS_HEADERS`，未设置时回退到统一 `default` 档与 `.runtime/views.toml`（`api_base`、`model`）。

读取逻辑使用的映射：

| 兼容变量 | 统一设置 |
| --- | --- |
| `SB_VIEWS_API_BASE` | `SB_MODEL_DEFAULT_BASE` |
| `SB_VIEWS_API_KEY` | `SB_MODEL_DEFAULT_KEY` |
| `SB_VIEWS_MODEL` | `SB_MODEL_DEFAULT_MODEL` |
| `SB_VIEWS_HEADERS` | `SB_MODEL_DEFAULT_HEADERS` |

- 读取逻辑（`lever_secondbrain/runtime/models.py`）会自动读取 `.runtime/models.env`，任何命令都不需要先 source 该文件。同一档位在进程环境变量中设置的值优先于文件。
- `02` 层每个字段的解析顺序：进程环境中显式设置的 `SB_VIEWS_*` → `default` 档（进程环境，其次 `.runtime/models.env`）→ `.runtime/models.env` 中保留的旧 `SB_VIEWS_*` 行 → `.runtime/views.toml`。
- 认知提炼（`lever_secondbrain.knowledge`）与防呆语义审计（`lever_secondbrain.safeguards.audit`）使用 `quality` 档；该档缺失的字段（含 `headers`）逐项回退到 `default` 档。
- `SB_MODEL_DEFAULT_API_BASE` / `SB_MODEL_DEFAULT_API_KEY`（以及对应的 `QUALITY` 名称）作为别名同样可用。
- 查看解析结果且不打印 Key：`python3 -m lever_secondbrain.runtime.models`，输出接口地址、模型、Key 是否存在、自定义头键名以及每项取值的来源。

## 7. 双执行模式（独立 API vs 主力工作台订阅）

如果希望用主力工作台订阅（Antigravity、Claude Code、Codex 或其他 Agent 宿主）执行个人认知提炼，无需为提炼单独配置 API Key：

- **独立 API 模式（`executor = "api"`）**：按上文配置 `.runtime/models.env`，直接运行 `python3 -m lever_secondbrain.knowledge.cli extract ...`（`scripts/jobs/weekly.sh` 默认使用此模式）。
- **主力工作台订阅模式（`executor = "agent-hosted"`）**：无需提炼 API Key，通过确定性的 `prepare` → 轻模型 MAP / 强模型 REDUCE → `apply` 契约完成，详见 [`INTERFACES.md`](INTERFACES.md) 与 [`../../skills/cognition-extract/SKILL.md`](../../skills/cognition-extract/SKILL.md)。两种模式共享相同的 `entries_dropped == 0` 强校验、坐标核验、隐私脱敏以及游标/`jobs_status.json` 记账。
