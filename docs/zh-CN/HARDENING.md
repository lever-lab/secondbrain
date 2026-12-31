[English](../HARDENING.md) | 简体中文

# 系统封存、三平面策略与全生命周期清理治理

> 本文档定义 SecondBrain 的三平面微内核策略（`lever_secondbrain/runtime/planes.py`）、受控跨平面流转（`curated.py`、`planes.py`、`seal.py`）、渐进式个人版（`soft`）与专业版（`hard`）操作系统级封存、可选 1.5 层策展 Git 追踪、NAS WORM 冷备契约，以及全局生命周期 GC（`gc.py`）。完整命令清单见 [`INTERFACES.md`](INTERFACES.md)，提权调度模板见 [`../../templates/hardening/README.md`](../../templates/hardening/README.md)。

---

## 1. 三平面微内核策略（`PlanePolicy`）

引擎代码绝不硬编码具体业务或中文目录名作为归属规则；所有路径均通过 `lever_secondbrain.runtime.planes.resolve_planes()` 经 `paths.py` 动态解析为三类正交物理平面：

| 平面 | 默认 Vault / 运行态范围 | 可变性与封存 | GC 保护 |
| --- | --- | --- | --- |
| **`immutable`**（不可变真源面） | `00-原则层/`（`readonly`）、`01-记忆层/`（`append_grace`），以及所有命中 `privacy.is_protected_path(...)` 的受保护目录（`none`，硬拒绝读取/遍历） | 只追加 / 只读；当 `.runtime/hardening.toml` 启用 `soft` 或 `hard` 时受操作系统不可变标志保护 | `protected_from_gc = True`（物理阻断任何自动清理） |
| **`curated`**（人类策展面） | `02-上层空间/个人认知/formal`（`正式认知`）、待验假设池、提炼反馈、`knowledge/`、`assets/`、`leverage/`、`live-notes/`、`safeguards/`、实时偏好文件、演进日志，以及 `vault/` 下一切未匹配路径的**安全兜底默认平面** | 人类策展、慢速演进；覆盖写盘必须校验派生标记，绝不静默覆盖 | `protected_from_gc = True`（仅入人工复核清单，永不自动删除） |
| **`ephemeral`**（可重算派生面） | 派生视图（`daily/`、`event-index.md`、`hot-memory.md`、`timeline/`）、`topic-index.md`、`.runtime/state/{live-brief,pinned-brief}.md`、SQLite 索引（`fts5.sqlite`、`upper_fts.sqlite`）、`.runtime/{logs,cache,tmp}/` 及 `.runtime/` 下未匹配路径 | 可随时删掉重算的派生视图与运行态缓存 | `protected_from_gc = False`（允许安全执行生命周期清理与轮转） |

### 用户自定义绑定（`[planes]`）与 Fail-Closed 优先级

用户可在 `.runtime/paths.local.toml` 或 `.runtime/hardening.toml` 的 `[planes]`（`immutable = [...]`、`curated = [...]`、`ephemeral = [...]`）或 `[seal].immutable_extra = [...]` 中扩展自定义目录（模板见 [`../../templates/hardening/hardening.example.toml`](../../templates/hardening/hardening.example.toml)）：

- **最长前缀匹配优先**；前缀等长时严格按 **`immutable > curated > ephemeral`** 裁定；
- **核心降级硬锁**：默认禁止将 `00-原则层/` 或 `01-记忆层/` 降级出 `immutable`（除非显式配置 `[planes].allow_core_downgrade = true`）；
- **符号链接与越界拦截**：任何解析后逃逸出 `repo_root` / `vault_dir` 的覆盖路径均直接抛出 `ValueError` 拒绝加载。

```bash
python3 -m lever_secondbrain.runtime.planes status --json
python3 -m lever_secondbrain.runtime.planes classify vault/02-spaces/cognition/formal/note.md --json
```

---

## 2. 受控跨平面流转契约

所有跨越平面边界的数据移动必须经过确定性、带审计的显式接口：

| 操作 | 方向 | 门型 | 标准接口与 CLI | 硬不变量 |
| --- | --- | --- | --- | --- |
| **晋升 / 封存（`promote`）** | `curated` 或 `ephemeral` → `immutable` | 受控单向追加 | `curated.promote_to_immutable(...)` · `python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep\|link\|archive] [--dry-run]` | `sb-live-note-v1` 自动委托 `live_notes.freeze_live_note`；其余 Markdown 经 `writer.append_entry(..., origin=<rel_path>)` + `validator.validate_file()` 追加进 `01-记忆层`，绝不覆盖历史。 |
| **逻辑撤回 / 恢复（`suppress` / `unsuppress`）** | `immutable` ↔ 从检索与视图隐身/恢复 | **双向门（默认推荐）** | `planes.suppress_entry(target, reason)` / `planes.unsuppress_entry(target)` · `python3 -m lever_secondbrain.runtime.planes suppress "<rel_path>#<entry_id>" --reason "..." [--dry-run]` · `python3 -m lever_secondbrain.runtime.planes unsuppress "<rel_path>#<entry_id>" [--dry-run] [--json]` | 原子追加或移除 `.runtime/capture_suppressed_ids.txt` 中的 `entry_id` 或 `<rel_path>#<entry_id>`；零改动 `01-记忆层/`、不断裂 SHA-256 指纹链；在 `writer`、`reader`、`fts`、`recall/service` 与 `views/builder` 全链动态过滤，`unsuppress` 后立即恢复检索与回溯命中。 |
| **特权迁出 / 脱敏墓碑（`extract-out` / `redact`）** | `immutable` → `curated` 或原地墓碑 | **硬单向门（提权手术）** | `seal.unseal_and_transform(...)` · `python3 -m lever_secondbrain.runtime.seal extract-out\|redact --coordinate <coord> --reason "..." [--dry-run\|--apply]` | 强制 `--reason`；动盘前先运行 `integrity.verify_integrity(advance=False)`（已有篡改即 fail-closed 拒绝）；`hard` 模式下强制校验 root/Admin；原地改写为带时间戳墓碑（`extract-out` 先导出至 `curated-exports`）；调用 `integrity.reseal_paths(...)`；`finally:` 保证重新上锁。 |

---

## 3. 渐进式 OS 封存：消费级 `soft` vs 专业级 `hard`

OS 封存（`lever_secondbrain.runtime.seal`）为 `immutable` 平面提供系统文件标志级的防误删、防 LLM 误覆写与防勒索保护，同时保持开箱零阻塞：

- **未配置默认态（`off`，首次启用须显式指定 `--mode`）**：当 `.runtime/hardening.toml` 不存在时，`load_seal_config()` 返回 `SealConfig(mode="off", configured=False)`，且 `seal seal` 强制要求显式传入 `--mode soft|hard|off`，绝不隐式开启 `soft` 只读标志。空白新库、临时测试沙盒与首次安装保持未上锁状态，体检 `health` 零封存告警。
- **消费级 `soft` 模式（免 root 默认推荐）**：
  - 将 `templates/hardening/hardening.example.toml` 复制为 `.runtime/hardening.toml`，或执行 `python3 -m lever_secondbrain.runtime.seal seal --mode soft --apply`。
  <!-- quota-ok: offline multi-device backfill grace window (days) -->
  - `00-原则层/` 立即只读锁定；`01-记忆层/` 按 `grace_days`（默认 `7` 天，按文件名 `YYYY-MM-DD` → frontmatter `date:` → `st_mtime` 解析）分级保护：
    - **macOS（`darwin`）**：宽限期内设 `UF_APPEND`（`chflags uappnd`，仅允许尾部追加），超期或 `readonly` 绑定设 `UF_IMMUTABLE`（`chflags uchg`）。`writer.append_entries()` 在 `os.fsync()` 后自动调用 `seal.apply_soft_after_write()` 补齐 `UF_APPEND`，保证当天采集与多批历史回灌可继续追加。
    - **Linux（`linux`）**：宽限期内保持可写以兼容多批回灌；超期或 `readonly` 绑定设为 `0o444`。
    - **Windows（`nt`）**：宽限期内保持可写；超期或 `readonly` 绑定设为 `FILE_ATTRIBUTE_READONLY`。
- **专业级 `hard` 模式（需 root / Administrator 权限）**：
  - **macOS**：`SF_APPEND` / `SF_IMMUTABLE`（仅 root 可解系统标志）。
  - **Linux**：`chattr +a` / `chattr +i`（`ext4`/`xfs`/`btrfs`）。
  - **Windows**：`icacls` 将所有者设为 `Administrators` 并配置 `(RX,AD)` / `(R)` ACL 锁。
  - 使用 [`../../templates/hardening/README.md`](../../templates/hardening/README.md) 中的模板部署夜间提权定时器（`launchd` LaunchDaemon、`systemd` service/timer 或 Windows 管理员计划任务）。
- **不支持文件系统优雅降级**：遇 `ENOTSUP`、`EOPNOTSUPP` 或权限受限挂载时记录 `unsupported_fs = true` 与明确原因，绝不阻断采集或体检。

---

## 4. 可选 1.5 层策展 Git 追踪与 NAS WORM 契约

### 4.1 可选独立策展 Git（`init-curated-git`）

`01-记忆层/` 依赖只追加 `sb-mem-v2`、前缀 SHA-256 链与 OS 封存，绝不进 Git。若希望为人工精修的 `02-上层空间/`（如 `个人认知/`、`领域知识/`、`防呆与复盘/`）保留本地版本差异历史，可按需在 `vault/02-spaces/` 内初始化独立 Git 仓库：

```bash
python3 -m lever_secondbrain.views.cli init-curated-git --dry-run --json
python3 -m lever_secondbrain.views.cli init-curated-git --json
```

生成的 `.gitignore` 严格排除 `01-记忆层/`、`00-原则层/`、`.runtime/`、全部 `PROTECTED_DIR_NAMES`、`*ai-stop*`/`*禁止读取*` 停读标记、派生视图（`daily/`、`timeline/`、`event-index.md`、`hot-memory.md`、`topic-index.md`）及大体积二进制扩展名；绝不自动开启。

### 4.2 NAS WORM 与异地冷备契约

本机文件标志无法防御 root 沦陷或物理硬盘损毁，需配合 [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md) 构成异地纵深：
- 宿主机仅持公钥执行 `age` 非对称加密打包（`tar + zstd/gzip + age`），清单自动锚定 `01-记忆层/` 完整性根哈希；
- 通过受限 `rrsync` 只写凭证同步至开启 WORM / 不可变快照的 NAS 或对象锁存储，确保即便主节点被控也无法抹除历史加密快照。

---

## 5. 全局生命周期 GC、游标压缩与多代日志轮转（`gc.py`）

`lever_secondbrain.runtime.gc` 默认以 `--dry-run` 安全预览运行，并严格遵守三平面不可侵犯边界：

- **硬平面免疫**：
  - `immutable`（`00-原则层/`、`01-记忆层/`、受保护区）**物理阻断**一切删除操作（`assert_not_immutable`）；
  - 正式 `backup.local_dir`（直接读取 `.runtime/backup.toml`，即使未安装 `age` 也有效且畸形配置 fail-closed）永不清理；
  - `curated` 平面即使传入 `--apply` 也**绝不自动删除**，仅入月度只读待办单。
- **仅自动清理 `ephemeral` 目标（`gc run --apply`）**：
  <!-- quota-ok: physical byte/generation/TTL thresholds configured in GCConfig -->
  - **多代日志轮转**：对超过 `GCConfig.log_max_bytes`（`5 MiB`）的运行日志（`recall_audit.jsonl`、`scheduled_nightly.log`、`scheduled_weekly.log`、`scheduled_monthly.log`、`jobs.log`、`capture_tick.log`）保留 `GCConfig.log_rotations`（`3` 代：`.1`..`.3`）自动滚动，统一覆盖 `jobs.py`、`audit.py` 与 Shell 调度脚本；
  <!-- quota-ok: disposable temp artifact and verified backup TTL bounds in GCConfig -->
  - **过期临时残留清理**：清理超过 `GCConfig.temp_ttl_days`（`7` 天）的 `.runtime/tmp/` 与中断遗留 `*.tmp` / `.fts5.rebuild.*` / `.upper_fts.rebuild.*`；
  <!-- quota-ok: verified formal backup prerequisite and temporary archive TTL in GCConfig -->
  - **条件式临时备份清理**：仅当 `backup_status.json` 确认存在更新的 `ok: true` 正式加密快照时，才清理超过 `GCConfig.temp_backup_ttl_days`（`14` 天）的 `.runtime/backups/` / `.runtime/tmp*` 临时备份；
  <!-- quota-ok: per-cursor meta field byte ceiling preventing JSON bloat -->
  - **无损压缩 `capture_cursor.json`**：`agy.py` 改存 64 位 `last_user_sha256` 替代原始 `last_user_content` 长文本（同时兼容旧版文本游标无缝哈希续传去重），`cursor.compact_cursor()` 无损迁移旧字段并将过大字段约束在 `GCConfig.cursor_meta_max_bytes`（`4096` 字节）以内。
- **月度只读《瘦身待办单》（`gc checklist`）**：
  <!-- quota-ok: .runtime directory bloat alert and archive review thresholds in GCConfig -->
  - 仅作只读扫描汇总：超过 `GCConfig.idle_dir_warn_mb`（`100` MiB）的 `.runtime/` 闲置目录、`superseded`/`retired` 认知与资产条目、以及归档超过 `GCConfig.archive_review_days`（`90` 天）的 `_archived/` 活备忘录，交由人工决定是否清理。

```bash
python3 -m lever_secondbrain.runtime.gc status --json
python3 -m lever_secondbrain.runtime.gc run --dry-run --json
python3 -m lever_secondbrain.runtime.gc checklist --json
python3 -m lever_secondbrain.runtime.gc rotate-logs --dry-run --json
```

上述 `planes`、`seal`、`gc` 状态全部以严格只读方式汇聚进 `lever_secondbrain.runtime.health --json`（零磁盘写入、兼容 `0555` 挂载）。
