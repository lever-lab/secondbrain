[English](../BACKUP_DESIGN.md) | 简体中文

# 加密冷备与还原验真设计（`lever_secondbrain/backup/`）

> 总导航见 [文档中心](README.md)。目标：用极简、可验证、零凭据泄露的加密冷备方案保护纯 Markdown `vault/` 真源底座，并提供一键隔离沙盒还原验真。

## 1. 核心设计原则

1. **日常自动备份只用公钥（`age`）**：每日无人值守备份只读取非敏感的公钥文件 `recipient_file`，完全不触碰私钥；私钥仅保存在本机受保护路径与离线恢复介质中，只在显式执行还原演练时传入路径。
2. **单文件自包含密文（`tar + zstd/gzip + age`）**：不依赖复杂备份仓库索引，杜绝索引损坏风险；任何一份快照多年后都能用一条标准命令直接还原（`age -d -i identity.txt <archive> | zstd -d | tar -xf -`）。
3. **严格隔离凭据与缓存**：只打包 `vault/`（排除 `.obsidian`、`.DS_Store`、`*.tmp`、`*.swp`），绝不打包 `.runtime/models.env` 等凭据、私钥或可重建的 `fts5.sqlite`。
4. **流式双哈希校验 + `01-记忆层` 指纹链根锚定（不向日志输出正文）**：打包管道在流式传输中同步计算内层 tar 流哈希（`inner_tar_sha256`）与外层密文哈希（`archive_sha256`），伴随 `.json` 清单仅记录字节数、文件数与 SHA-256 摘要，不泄露任何文件名或正文；当 `.runtime/state/memory_integrity.json` 已初始化且健康时，快照清单（`daily`/`weekly`/`monthly`/`latest.json`）自动附带 `integrity` 字段（`chain_seq`、`chain_hash`、`snapshot_root`、`files_tracked`），将纯文本底座防篡改根哈希随加密冷备锚定至 NAS / 远端（未初始化时省略该字段，旧备份 100% 向后兼容）。
5. **兼容最小权限 `rrsync` 远端通道**：通过空目录 `rsync` 建远端目录（不执行远端 shell `mkdir`），天然适配受 `rrsync` 限制的 NAS 专用备份账号；同步后自动运行 `rsync --dry-run --itemize-changes` 确认远端零漂移。

## 2. 本地配置

将 `templates/runtime/backup.example.toml` 复制为本地忽略文件 `.runtime/backup.toml`（`chmod 600`），按需填写：

- `[backup]`：`age_bin`、可选 `zstd_bin`（未显式配置且不在默认 `PATH` 时自动回退探测 `/opt/homebrew/bin` 与 `/usr/local/bin`）、`compression`（`auto|zstd|gzip|none`）、`recipient_file`、`local_dir`、可选 `require_mount`、可选 `tmp_parent`、`excludes`
- `[retention]`：可配置的 GFS 留存份数（`daily`、`weekly`、`monthly`）
- `[remote]`：`enabled`、`target`、`remote_dir`、`ssh_args`、`verify_remote`、`delete_remote`

## 3. 命令入口与闭环接入

```bash
# 生成加密快照并同步远端，同时写入 .runtime/state/backup_status.json
python3 -m lever_secondbrain.backup.cli run --json

# 仅本地快照 / 仅同步远端 / 查看最近备份状态
python3 -m lever_secondbrain.backup.cli snapshot --json
python3 -m lever_secondbrain.backup.cli sync --json
python3 -m lever_secondbrain.backup.cli status --json

# 隔离沙盒还原验真（解密并核对双 SHA-256 与文件数，验完自动销毁沙盒）
python3 -m lever_secondbrain.backup.cli verify \
  --archive /path/to/latest.tar.zst.age \
  --identity /path/to/identity.txt \
  --tmp-parent /path/to/Temp \
  --json
```

当 `.runtime/state/memory_integrity.json` 存在时，`scripts/jobs/nightly.sh` 会在 `upper-index` 之后、`backup` 之前自动执行带锁的 `integrity-check`（`python3 -m lever_secondbrain.safeguards.cli integrity checkpoint --json`），确保当晚加密冷备锚定最新根哈希；随后当 `.runtime/backup.toml` 存在时，自动在末尾追加带锁的 `backup` 步骤（经 `scripts/run_locked_job.sh` 记入 `jobs_status.json`），无需新增 `launchd` 任务；`python3 -m lever_secondbrain.runtime.health` 会自动汇报防篡改指纹链状态、备份状态与远端校验结果。
