# SecondBrain OS Hardening & Protected-Zone Isolation Templates

These templates configure progressive OS-level immutability on SecondBrain's `immutable` plane (`00-principles/` and `01-memory/`) and provide host-level isolation guidance for protected directories.

> **Important:** Do NOT install or run root/Administrator schedulers directly from this repository checkout. Copy the template files, replace every `__PLACEHOLDER__` with your local path, verify with `--dry-run`, and install only after inspecting the exact target paths.

## 1. Consumer (`soft`) vs. Pro (`hard`) Sealing

1. **Enable Consumer `soft` sealing (unprivileged default):**
   - Copy `templates/hardening/hardening.example.toml` to `.runtime/hardening.toml`, OR run:
     ```bash
     python3 -m lever_secondbrain.runtime.seal seal --mode soft --apply
     ```
   - `soft` mode seals `00-principles/` read-only/immutable immediately and protects `01-memory/` using a `grace_days = 7` window (`# quota-ok: offline multi-device backfill grace window (days)`):
     - **macOS:** `UF_APPEND` within grace (append-only, allows same-day capture & multi-batch backfill), `UF_IMMUTABLE` beyond grace.
     - **Linux:** writable within grace, `0o444` beyond grace.
     - **Windows:** writable within grace, `FILE_ATTRIBUTE_READONLY` beyond grace.

2. **Enable Pro `hard` sealing (root / Administrator):**
   - Update `.runtime/hardening.toml` (`mode = "hard"`) and install the platform template below so nightly elevated runs apply kernel/ACL locks (`SF_APPEND`/`SF_IMMUTABLE`, `chattr +a`/`+i`, or `icacls` owner `Administrators`).
   - Emergency unseal or audited surgery (`seal unseal`, `seal extract-out`, `seal redact`) under `hard` mode requires root/Administrator elevation and verifies the `integrity` chain before touching disk.

## 2. Platform Scheduler Templates

### macOS (`launchd` LaunchDaemon, root)
- Files: `macos/com.example.secondbrain-seal.plist`, `macos/seal_nightly.sh`
- Copy `seal_nightly.sh` outside the writable workspace (or lock `root:wheel 0755`), replace `__REPO_ROOT__`, `__PYTHON_BIN__`, and `__LOG_DIR__`, install the `.plist` to `/Library/LaunchDaemons/`, and load with `sudo launchctl bootstrap system /Library/LaunchDaemons/<label>.plist`.

### Linux (`systemd` service & timer, root)
- Files: `linux/secondbrain-seal.service`, `linux/secondbrain-seal.timer`
- Replace `__REPO_ROOT__` and `__PYTHON_BIN__`, copy both units to `/etc/systemd/system/`, then run:
  ```bash
  sudo systemctl daemon-reload
  sudo systemctl enable --now secondbrain-seal.timer
  ```

### Windows (Task Scheduler & `icacls`, Administrator)
- Files: `windows/register_seal_task.ps1`, `windows/seal_hard.ps1`
- Run from an elevated PowerShell prompt:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\templates\hardening\windows\register_seal_task.ps1 `
    -RepoRoot "D:\path\to\secondbrain"
  ```

## 3. Protected-Zone Host Isolation Guidance

SecondBrain's `privacy.py` blocks agent traversal of protected directories (such as `ai-stop` and localized protected folders) inside the vault. However, any local AI coding tool or arbitrary shell command running under your normal OS user can still read files that your user account can open.

For strong physical isolation on the host:
1. **Separate protected raw files from the agent workspace:** Keep sensitive personal/medical/financial originals outside the vault directory (or inside an encrypted disk image / separate OS account directory) and store only non-sensitive metadata or keep them unmounted during routine AI sessions.
2. **Enforce host OS permissions:**
   - **macOS / Linux:** Store protected archives under a dedicated folder owned by a separate user or restricted with `chmod 0700` (and encrypted APFS volume / LUKS container mounted only when needed).
   - **Windows:** Restrict NTFS ACLs on protected folders (`icacls <dir> /inheritance:r /grant:r <AdminOrVaultOwner>:(OI)(CI)F`) or place them on a separate BitLocker-locked volume.
3. **Verify agent exclusion:** Confirm `python3 -m lever_secondbrain.runtime.planes status` and `python3 -m lever_secondbrain.runtime.health --json` never expose protected-zone contents.
