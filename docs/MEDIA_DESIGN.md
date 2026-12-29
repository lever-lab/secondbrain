English | [简体中文](zh-CN/MEDIA_DESIGN.md)

# Plaintext External Multimedia Contract (`lever_secondbrain/media/`)

> See the [Documentation Hub](README.md) for full navigation. Locked after design convergence on 2026-12-27. Keeps `vault/01-memory/` purely plaintext, compact, and fast to cold-backup with encryption, while supporting cross-device durable references to images, audio/video, and PDFs and enabling open-source users to attach DIY external toolchains freely.

## 1. Boundary: Three Kernel Responsibilities, Zero Heavy Dependencies

- **Never** mix image, audio, video, or PDF binaries into `vault/01-memory/`, and **never** hardcode machine-specific absolute paths in plaintext notes.
- **The kernel defines only three thin contracts (pure Python standard library)**:
  1. **Logical pointer URI**: Uniformly formatted as `media://<mount>/<rel_path_or_id>` (for example `media://local/2026/12/a1b2c3d4e5f6.png` or `media://immich/asset-123`). Remains unbroken long-term across machine migrations, drive-letter changes, and OS switches.
  2. **Gitignored local mount table**: `.runtime/media_mounts.toml` (template: [`../templates/runtime/media_mounts.example.toml`](../templates/runtime/media_mounts.example.toml)), supporting both `local_dir` (local or mounted NAS directories) and `url_template` (LAN or service URLs with a `{path}` placeholder).
  3. **Text anchor + read-only dereference CLI**: Keep a concise plaintext anchor beneath the pointer (speech transcript, OCR text, PDF summary, or a brief visual description) for millisecond-scale FTS5 retrieval; only when inspecting the original image, audio, or PDF does an agent call `python3 -m lever_secondbrain.media.cli resolve "media://<mount>/<path>" [--json]` to obtain the real local path or URL.

## 2. Security Defenses & Shared Mount Kernel

`lever_secondbrain/media/mounts.py` provides the shared path-safe logical URI parser and traversal-proof mount kernel (`parse_scheme_uri`, `load_mounts`, `resolve_local_root`, `ensure_within_mount`, `resolve_scheme_uri`). It serves both `media://` (`.runtime/media_mounts.toml`) and external AI production assets `asset://` (`lever_secondbrain/assets/`, `.runtime/assets_mounts.toml`, supporting `readonly`/`managed` mount modes), while maintaining 100% backward compatibility across all `media://` entrypoints.

`resolve_uri()` / `resolve_scheme_uri()` unconditionally blocks:
- Invalid URI schemes or undeclared mount names;
- Empty path segments, backslashes, leading slashes, NUL bytes, ASCII control characters, and Unicode line/paragraph separators (`\r`, `\n`, `\x85`, `\u2028`, `\u2029`), while remaining backward-compatible with historical filenames containing CJK full-width spaces (`\u3000`) and NBSP;
- Symlink escapes pointing outside the declared mount root directory.

## 3. Command Reference

```bash
python3 -m lever_secondbrain.media.cli list --json
python3 -m lever_secondbrain.media.cli check --json
python3 -m lever_secondbrain.media.cli check --scan-memory --json
python3 -m lever_secondbrain.media.cli resolve "media://local/2026/12/sample.png" --json
```

> **Static evidence anti-broken-link loop**: `check --scan-memory` performs a read-only scan of all `media://` logical pointers referenced in non-dialogue streams under `01-memory/` (automatically skipping protected directories, `ai-stop` files, and placeholders), exiting with code `3` when missing mounts or broken links are detected. It is wired into `lever_secondbrain.runtime.health` and the monthly job `scripts/jobs/monthly.sh` (`media-audit`).

## 4. Three Open-Source DIY Add-On Modes (Sharing One Kernel Contract)

Large media files stay completely decoupled from the nightly `age`-encrypted `vault/` cold backup so neither drags the other down:

| Add-On Mode | Where Media Binaries Live | How Text Anchors Are Produced | Best Suited For |
| --- | --- | --- | --- |
| **A. Dedicated External Media Store (Recommended Default Template)** | A separate directory outside `vault/` (external drive or NAS), archived as `YYYY/MM/<sha256-prefix>.ext` | External scripts invoke open-source tools by file type (such as `faster-whisper`, OCR, PDF-to-Markdown, or vision models) and write the pointer + text anchor into the memory layer via `writer.append_entry()` | Most local / NAS users; `vault/` keeps blazing-fast encrypted cold backups while large media syncs and backs up independently |
| **B. Zero-Copy Bridge to Existing Apps** | Kept in place inside **Immich** (photos/videos), **Zotero** (PDF literature), or **Eagle** (asset library) with zero duplicate copies | A thin adapter script syncs only metadata, notes, or transcript summaries into the memory layer with `media://immich/...` or `media://zotero/...` pointers | Heavy users who already rely on mature photo or reference management software |
| **C. Drop-Folder Inbox** | A `MediaInbox/` folder on the local disk or synced drive | A watcher script hashes and moves files into the external media store -> invokes a swappable command to extract text -> appends to the memory layer | Everyday users who prefer not to run CLI commands; swapping OCR or transcription engines takes a single config line |
