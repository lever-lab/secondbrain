[English](../MEDIA_DESIGN.md) | 简体中文

# 纯文本外挂多媒体契约（`lever_secondbrain/media/`）

> 总导航见 [文档中心](README.md)。2026-12-27 讨论收敛后锁定。让 `vault/01-记忆层/` 始终保持纯文本、小体积、秒级加密冷备，同时支持跨设备不失效地引用图片、音视频与 PDF，并方便开源用户自由 DIY 外挂。

## 1. 边界：内核只管三件事，零重依赖

- **严禁**把图片/音视频/PDF 二进制混进 `vault/01-记忆层/`，**严禁**在纯文本笔记里写死本机绝对路径。
- **内核仅定义三项极薄契约（纯 Python 标准库）**：
  1. **逻辑指针 URI**：统一写作 `media://<mount>/<rel_path_or_id>`（如 `media://local/2026/12/a1b2c3d4e5f6.png` 或 `media://immich/asset-123`）。换电脑、换盘符、跨系统十年不坏链。
  2. **本机忽略挂载表**：`.runtime/media_mounts.toml`（模板见 [`../../templates/runtime/media_mounts.example.toml`](../../templates/runtime/media_mounts.example.toml)），支持 `local_dir`（本机或挂载的 NAS 目录）与 `url_template`（含 `{path}` 占位符的局域网/服务 URL）。
  3. **文字锚点 + 只读解引用 CLI**：平时在指针下方保留简洁纯文本锚点（语音转写、OCR、PDF 摘要或一句视觉描述）供 FTS5 毫秒级检索；仅在需要看原图/听原音/读原 PDF 时，由 Agent 调用 `python3 -m lever_secondbrain.media.cli resolve "media://<mount>/<path>" [--json]` 拿到本机真实路径或 URL。

## 2. 安全防线与共享挂载内核

`lever_secondbrain/media/mounts.py` 提供共享的安全逻辑 URI 解析与挂载防穿越内核（`parse_scheme_uri`、`load_mounts`、`resolve_local_root`、`ensure_within_mount`、`resolve_scheme_uri`），同时服务于 `media://`（`.runtime/media_mounts.toml`）与外部 AI 生产资产 `asset://`（`lever_secondbrain/assets/`，`.runtime/assets_mounts.toml`，支持 `readonly`/`managed` 挂载模式），并保持全部 `media://` 入口 100% 向后兼容。

`resolve_uri()` / `resolve_scheme_uri()` 强制拦截：
- 非法协议头或未声明挂载名；
- 空路径段、反斜杠、前导斜杠、空字节、ASCII 控制字符及 Unicode 换行分隔符（`\r`、`\n`、`\x85`、`\u2028`、`\u2029`），同时向后兼容历史文件名中的中文全角空格 `\u3000` 与 NBSP；
- 指向挂载根目录之外的符号链接逃逸。

## 3. 命令参考

```bash
python3 -m lever_secondbrain.media.cli list --json
python3 -m lever_secondbrain.media.cli check --json
python3 -m lever_secondbrain.media.cli check --scan-memory --json
python3 -m lever_secondbrain.media.cli resolve "media://local/2026/12/sample.png" --json
```

> **静态证据防坏链闭环**：`check --scan-memory` 只读扫描 `01-记忆层/` 非对话流中引用的全部 `media://` 逻辑指针（自动跳过受保护目录、`ai-stop` 文件与占位符），存在缺失挂载或坏链时返回退出码 `3`；已接入 `lever_secondbrain.runtime.health` 与月度作业 `scripts/jobs/monthly.sh`（`media-audit`）。

## 4. 三种开源 DIY 外挂模式（共用同一套内核契约）

大体积媒体与 `vault/` 每晚 `age` 加密冷备彻底解耦，互不拖垮：

| 外挂模式 | 媒体本体存放位置 | 文字锚点如何产生 | 最适合人群 |
| --- | --- | --- | --- |
| **A. 独立外置媒体仓（推荐默认模板）** | `vault/` 之外的独立目录（外接盘或 NAS），按 `YYYY/MM/<sha256前缀>.ext` 归档 | 外挂脚本按文件类型调用开源工具（如 `faster-whisper`、OCR、PDF 转 Markdown、视觉模型），将「指针 + 文字锚点」经 `writer.append_entry()` 写入记忆层 | 大多数本机 / NAS 用户；`vault/` 保持极速加密冷备，大媒体独立同步备份 |
| **B. 零拷贝桥接现有软件** | 原样留在 **Immich**（相册视频）、**Zotero**（文献 PDF）、**Eagle**（素材库），不重复拷贝大文件 | 极薄适配脚本仅同步元数据、笔记或转写摘要进记忆层，附 `media://immich/...` 或 `media://zotero/...` 指针 | 已有成熟相册/文献管理软件的重度用户 |
| **C. 傻瓜投递箱（Drop-folder）** | 本机或同步盘建一个 `MediaInbox/` 目录 | 监听脚本自动按哈希挪入外置媒体仓 → 调可替换命令抽取文字 → 写入记忆层 | 不想敲命令的日常用户，更换 OCR/转写工具只需改一行配置 |
