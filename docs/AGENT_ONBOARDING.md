English | [简体中文](zh-CN/AGENT_ONBOARDING.md)

# AI-Assisted Onboarding Guide

Hand this document to any coding agent (**Claude Code, Codex, Antigravity, DSH, WorkBuddy, Qwen Code, or Cursor**) to bootstrap a local personal SecondBrain deterministically without hand-editing host configs or blindly scanning private disks.

- **Public repository URL:** `https://github.com/lever-lab/secondbrain.git`
- **No-`git` zip archive URL (Windows/minimal hosts):** `https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip`
- **Prerequisites:** **Python 3.9+ standard library** (zero third-party `pip` packages; macOS is the primary native development environment with full test & benchmark verification, while automatic push CI verifies Linux Python 3.9 / 3.12, Windows Python 3.12, and offline Docker Cleanroom, plus manual `.github/workflows/ci-macos.yml`) and `git` (or the zip archive above; minimal Linux environments may need `python3` and `git` installed first).
- **Cursor note:** `--install-mcp cursor` configures MCP read/fast-capture seamlessly; automatic chat-log capture currently targets the 6 Tier-1 hosts (`claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`) or DIY integrations.

## Core Interaction Protocol: Two-Way Doors Auto, One Consolidated Confirmation

1. **Run all read-only / two-way-door preparation steps automatically without interrupting the user:**
   - Clone or extract the repository and enter the repository root directory.
   - Environment diagnostics & idempotent vault skeleton initialization (`lever_secondbrain.runtime.init --json`).
   - Read-only discovery of existing local agent logs (`lever_secondbrain.runtime.init --discover-summary --json`).
   - Dry-run preview of lossless MCP host config merge for **the agent's own current host** (`lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run --json` — stdout/JSON previews automatically redact third-party MCP secrets).
   - Dry-run preview of the built-in 2-minute background incremental capture scheduler (`lever_secondbrain.runtime.init --install-scheduler --dry-run --json` — launchd on macOS, marked crontab block on Linux, windowless `pythonw.exe` Scheduled Task on Windows).
2. **Pause ONCE with one compact confirmation checklist before ANY one-way-door or external host write:**
   - Show discovered local log sources, file counts, estimated sizes, and redacted sample previews.
   - If `large_history_hint` is present, offer the optional `--since-days 30` fast first-hydrate option (older history can be backfilled later).
   - If `recommended_mode == "empty_local_history"`, offer the isolated sandbox demo (`--demo`, writes strictly under `.runtime/demo-vault/`, zero impact on `vault/`) or connecting MCP right away to accumulate from the next chat.
   - **Mandatory Two-Plane Routing Reminder:** For any editable note app or folder source (e.g. Apple Notes or local Markdown folders), explicitly ask whether the user wants it permanently locked into immutable `01-memory/` (`sink = "local"`) or kept editable in mutable `02-spaces/` (`sink = "live_notes"` / `asset://`, with optional one-way freeze via `freeze_folders` / `state.cli live-notes freeze`).
   - Show the exact `--install-mcp HOST_NAME --dry-run` target path, preserved existing MCP servers, `.bak` backup plan (first run creates `.bak`; repeated runs write timestamped `.bak.<ts>` and never overwrite the initial `.bak`), and redacted unified diff.
   - **Built-in 2-minute background auto-capture loop (default standard):** show the `--install-scheduler --dry-run` preview (target plist / marked crontab block / Windows Task Scheduler command, 2-minute interval, reversible anytime via `--uninstall-scheduler --apply`).
   - **Include host rule & skills wiring in the same single confirmation:** ask whether to also paste the 1-sentence signpost rule into the host's global rules and install the 4 skills (`secondbrain`, `secondbrain-memory`, `cognition-extract`, `spec-handoff`) via symlink (or directory copy on Windows when symlink privileges are unavailable).
3. **After the user's single confirmation, apply and verify the full loop automatically.**

## Safety Floor for the Onboarding Agent

1. Never commit anything inside `vault/` or `.runtime/` (both are gitignored).
2. Never blindly scan the disk or protected personal folders. Use only `lever_secondbrain.runtime.init --discover-summary` / `lever_secondbrain.capture.cli discover`.
3. Never hand-edit or overwrite a user's existing host MCP config file directly; always use `lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run` followed by `--apply` (which preserves every existing MCP server and real disk secrets untouched, redacts third-party secrets in stdout/JSON previews, creates a `.bak` backup without overwriting the initial `.bak`, and writes atomically).
4. Never write personal credentials into tracked files, logs, or chat output.
5. Never touch real `vault/` when running `--demo` (enforced in code by `lever_secondbrain/runtime/init.py`).

## Deterministic Bootstrap Procedure

> **Shell & placeholder note:** Commands below work in macOS/Linux `bash`/`zsh` and Windows PowerShell. Always replace uppercase placeholder tokens (`HOST_NAME`, `REPO_ROOT`, `MACHINE_ID`) with real values before running — never pass literal `<...>` or `|` in Windows PowerShell/`cmd`, where `<`, `>`, and `|` are shell operators.

### Phase 0: Resolve Python & Repository Source First

- **macOS / Linux:** verify `python3 --version` (>= 3.9) and `git --version`, then clone:
  ```bash
  git clone https://github.com/lever-lab/secondbrain.git
  cd secondbrain
  ```
- **Windows:** **do not blindly run `python3` first** — fresh Windows machines often map both `python` and `python3` to Microsoft Store stubs under `AppData\Local\Microsoft\WindowsApps\` that exit or launch the Store instead of running Python. Resolve a real Python executable `PY` in this order (skipping any `WindowsApps` stub path) and substitute `PY` for `python3` in all commands below:
  1. `python --version` (verify exit code `0`, real executable path outside `WindowsApps`, and Python >= 3.9)
  2. `py -3 --version`
  3. WorkBuddy bundled Python: `%USERPROFILE%\.workbuddy\binaries\python\versions\*\python.exe` or `C:\Program Files\WorkBuddy\versions\*\resources\vendor\python\python.exe`
  - **No `git` on Windows?** Check WorkBuddy's bundled `%USERPROFILE%\.workbuddy\binaries\PortableGit\bin\git.exe`, or download and extract the zip archive directly in PowerShell:
    ```powershell
    Invoke-WebRequest -Uri "https://github.com/lever-lab/secondbrain/archive/refs/heads/main.zip" -OutFile "secondbrain.zip"
    Expand-Archive -Path "secondbrain.zip" -DestinationPath "." -Force
    Set-Location "secondbrain-main"
    ```
  - **Zero Python anywhere on a Windows edge machine?** Either install Python once (`winget install Python.Python.3.12`) for a local hub, or connect to an existing hub with **zero local Python** via stateless Streamable HTTP `POST /mcp` (see [`DEPLOYMENT.md`](DEPLOYMENT.md)).

### Phase 1: Automated Two-Way-Door Preparation (Zero User Interruption)

Choose `HOST_NAME` as **the agent's own current host** (`claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`, or `cursor`):

```bash
# 1. Initialize vault skeleton idempotently (never overwrites existing user files) & inspect environment
python3 -m lever_secondbrain.runtime.init --json
# For Chinese localized vault folders, pass --lang zh-CN (writes .runtime/paths.local.toml only if absent)

# 2. Discover existing local logs across all 6 Tier-1 hosts (claude_code, codex, agy, dsh, workbuddy, qwen)
python3 -m lever_secondbrain.runtime.init --discover-summary --json
# Optional extra root:
python3 -m lever_secondbrain.runtime.init --discover-summary --scan-root /path/to/custom/root --json

# 3. Preview lossless, secret-redacted MCP config merge for your current host (defaults to --dry-run; zero disk writes)
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --dry-run --json
# Fallback snippet printer:
python3 -m lever_secondbrain.runtime.init --print-mcp HOST_NAME

# 4. Preview the built-in 2-minute background incremental capture scheduler (defaults to --dry-run; zero OS writes)
python3 -m lever_secondbrain.runtime.init --install-scheduler --dry-run --json
```

> **Windows & WorkBuddy note:** `lever_secondbrain.runtime.init` automatically detects WorkBuddy's bundled Python (`%USERPROFILE%\.workbuddy\binaries\python\versions\<ver>\python.exe` or `C:\Program Files\WorkBuddy\...\vendor\python\python.exe`) and escapes paths cleanly in JSON/TOML. Core CLIs also auto-configure UTF-8 stdio (`lever_secondbrain/runtime/stdio.py`) to prevent GBK console encoding crashes.

### Phase 2: Single Consolidated User Confirmation

Present a concise half-screen summary covering all 7 items for **one** confirmation:
1. Environment check (`core_mode_ready`, `fts5_available`, `models_env_configured` — remind the user that zero-API-key Core Mode is already green).
2. Discovered local sources & redacted previews (or `empty_local_history` -> offer `--demo` sandbox).
3. If large history was flagged: ask whether to run initial hydration with `--since-days 30` or full history.
4. Any editable note/folder source: confirm immutable `01-memory/` (`sink = "local"`) vs. mutable `02-spaces/` (`sink = "live_notes"` / `asset://`).
5. Target MCP config path for `HOST_NAME`, preserved existing servers, `.bak` backup plan, and redacted `--dry-run` diff.
6. Built-in 2-minute background incremental auto-capture scheduler (`--install-scheduler --dry-run` preview: launchd plist on macOS / marked crontab block on Linux / windowless `pythonw.exe` Scheduled Task on Windows; cleanly removable anytime with `--uninstall-scheduler --apply`).
7. Whether to also install the 1-sentence signpost rule into the host's global rules and wire the 4 bundled skills into the host's skills directory (symlink on macOS/Linux; symlink or directory copy on Windows).

### Phase 3: Apply & End-to-End Verification (After Confirmation)

```bash
# 1. Write capture_sources.toml (never overwrites existing config unless --force; --machine is optional)
python3 -m lever_secondbrain.capture.cli discover --write-config --machine "MACHINE_ID"

# 2. Hydrate real logs + incremental FTS5 index (add --since-days 30 if user chose fast first-hydrate)
python3 -m lever_secondbrain.capture.cli tick --with-index --json

# 3. Build upper-space index & seal 01-memory Genesis integrity chain
python3 -m lever_secondbrain.recall.cli index --json
python3 -m lever_secondbrain.safeguards.cli integrity init --json

# 4. Losslessly apply host MCP config (preserves initial .bak backup + atomic replace; disk secrets untouched)
python3 -m lever_secondbrain.runtime.init --install-mcp HOST_NAME --apply --json

# 5. Enable & verify the 2-minute background auto-capture scheduler (unless user opted out in Phase 2)
python3 -m lever_secondbrain.runtime.init --install-scheduler --apply --json
#    (Uninstall cleanly anytime: python3 -m lever_secondbrain.runtime.init --uninstall-scheduler --apply --json)

# 6. Verify full health (remains green OK even without .runtime/models.env) & SessionStart hook
#    (replace REPO_ROOT with the absolute path to your cloned secondbrain directory)
python3 -m lever_secondbrain.runtime.health --recent-reads 10
python3 scripts/hook_session_start.py --root "REPO_ROOT" --format json
```

If confirmed in Phase 2, wire the remaining auto-read layers as appropriate for the host (see [`USER_MANUAL.md`](USER_MANUAL.md) Part 1):
- **Single-sentence signpost rule:** paste [`../templates/plugins/signpost-rule.md`](../templates/plugins/signpost-rule.md) into the host's global rules.
- **Skills:** symlink `skills/secondbrain/`, `skills/secondbrain-memory/`, `skills/cognition-extract/`, and `skills/spec-handoff/` into the host's skills directory. **Windows note:** if creating symlinks requires Developer Mode or Administrator privileges, copy the 4 skill folders directly instead and re-copy after pulling updates.
- **Plugin hosts:** copy [`../templates/plugins/agy-secondbrain/`](../templates/plugins/agy-secondbrain/README.md) or reference [`../templates/plugins/host-mcp-examples.json`](../templates/plugins/host-mcp-examples.json) (covers `dsh`, `codex`, `claude_code`, `cursor`, `workbuddy`, `qwen`, plus SSH / `--remote` / Streamable HTTP templates).

### Phase 4: Isolated Demo Sandbox (When Local History Is Empty or User Wants a Dry Trial)

```bash
# Runs exclusively in .runtime/demo-vault/ — never writes real vault/
python3 -m lever_secondbrain.runtime.init --demo --json

# Remove the isolated demo sandbox anytime
python3 -m lever_secondbrain.runtime.init --clean-demo --json
```

### Phase 5: Day-2 Optional Add-Ons (Only When User Requests)

- **Nightly / weekly / monthly maintenance loops & encrypted cold backup:** wire `scripts/jobs/{nightly,weekly,monthly}.sh` via `launchd` / `cron` / `systemd` (see [`DEPLOYMENT.md`](DEPLOYMENT.md)), copy `templates/runtime/backup.example.toml` to `.runtime/backup.toml`, follow [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md), and run a sandbox `verify` drill.
- **Optional external models:** follow [`MODEL_CONFIG.md`](MODEL_CONFIG.md) to create `.runtime/models.env` (owner-only permissions: `chmod 600` on macOS/Linux, or restrict NTFS ACL to your user on Windows) with any OpenAI-compatible endpoint or local Ollama, or use agent-hosted `prepare`/`apply`.
- **Custom domain PII redaction rules:** copy `templates/runtime/privacy_patterns.example.toml` to `.runtime/privacy_patterns.local.toml` for industry-specific identifiers (see [`../SECURITY.md`](../SECURITY.md)).
- **Public Internet relay & multi-machine access:** set up `templates/relay/` (TLS 443 Caddy / Nginx / frp) or SSH tunnels for remote `POST /mcp` and work-computer read-only isolation (see [`DEPLOYMENT.md`](DEPLOYMENT.md)).
- **External media (`media://`) & AI asset catalog (`asset://`):** copy `templates/runtime/media_mounts.example.toml` or `templates/runtime/assets_mounts.example.toml` into `.runtime/`.
