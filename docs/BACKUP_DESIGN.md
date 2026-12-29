English | [简体中文](zh-CN/BACKUP_DESIGN.md)

# Encrypted Cold Backup & Restore Verification Design (`lever_secondbrain/backup/`)

> See the [Documentation Hub](README.md) for full navigation. Goal: protect the plain-Markdown `vault/` source-of-truth base with a minimal, verifiable, zero-credential-leakage encrypted cold backup pipeline and one-command isolated sandbox restore verification.

## 1. Core Design Principles

1. **Public-key-only routine backups (`age`)**: Daily unattended backups only read the non-sensitive public key file `recipient_file` and never touch the private key. The private key stays solely in a protected local path and offline recovery media, and is passed explicitly only during restore drills.
2. **Self-contained single-file ciphertext (`tar + zstd/gzip + age`)**: Avoids complex backup repository indexes and eliminates index-corruption risk. Any snapshot can be restored years later with a single standard command (`age -d -i identity.txt <archive> | zstd -d | tar -xf -`).
3. **Strict isolation of credentials and caches**: Only packages `vault/` (excluding `.obsidian`, `.DS_Store`, `*.tmp`, and `*.swp`); never packages credentials such as `.runtime/models.env`, private keys, or rebuildable caches such as `fts5.sqlite`.
4. **Streaming dual-hash verification + `01-memory` integrity-chain root anchoring (zero plaintext in logs)**: The packaging pipeline computes both the inner tar stream digest (`inner_tar_sha256`) and outer ciphertext digest (`archive_sha256`) in flight. The companion `.json` manifest records only byte counts, file counts, and SHA-256 digests without leaking any filenames or body content. When `.runtime/state/memory_integrity.json` is initialized and healthy, snapshot manifests (`daily`/`weekly`/`monthly`/`latest.json`) automatically attach an `integrity` block (`chain_seq`, `chain_hash`, `snapshot_root`, `files_tracked`), anchoring the plaintext base's tamper-evident root hash onto the NAS / remote mirror alongside the encrypted cold backup (omitted when uninitialized, keeping legacy backups 100% backward-compatible).
5. **Compatible with least-privilege `rrsync` remote channels**: Creates remote directories by syncing an empty directory via `rsync` (without executing remote shell `mkdir`), working natively with NAS backup accounts restricted by `rrsync`. Automatically runs `rsync --dry-run --itemize-changes` after syncing to confirm zero remote drift.

## 2. Local Configuration

Copy `templates/runtime/backup.example.toml` to the gitignored local file `.runtime/backup.toml` (`chmod 600`) and fill in as needed:

- `[backup]`: `age_bin`, optional `zstd_bin` (auto-probes `/opt/homebrew/bin` and `/usr/local/bin` if not explicitly configured and absent from default `PATH`), `compression` (`auto|zstd|gzip|none`), `recipient_file`, `local_dir`, optional `require_mount`, optional `tmp_parent`, `excludes`
- `[retention]`: configurable GFS retention counts (`daily`, `weekly`, `monthly`)
- `[remote]`: `enabled`, `target`, `remote_dir`, `ssh_args`, `verify_remote`, `delete_remote`

## 3. Command Entrypoints & Automated Loop Integration

```bash
# Create an encrypted snapshot, sync to remote, and update .runtime/state/backup_status.json
python3 -m lever_secondbrain.backup.cli run --json

# Local snapshot only / remote sync only / inspect latest backup status
python3 -m lever_secondbrain.backup.cli snapshot --json
python3 -m lever_secondbrain.backup.cli sync --json
python3 -m lever_secondbrain.backup.cli status --json

# Isolated sandbox restore verification (decrypts and verifies both SHA-256 hashes and file count, then deletes the sandbox)
python3 -m lever_secondbrain.backup.cli verify \
  --archive /path/to/latest.tar.zst.age \
  --identity /path/to/identity.txt \
  --tmp-parent /path/to/Temp \
  --json
```

When `.runtime/state/memory_integrity.json` exists, `scripts/jobs/nightly.sh` automatically runs a locked `integrity-check` (`python3 -m lever_secondbrain.safeguards.cli integrity checkpoint --json`) after `upper-index` and before `backup`, ensuring the nightly encrypted cold backup anchors the latest root hash. When `.runtime/backup.toml` exists, it then automatically appends a locked `backup` step at the end (recorded in `jobs_status.json` via `scripts/run_locked_job.sh`), requiring no extra `launchd` job. `python3 -m lever_secondbrain.runtime.health` automatically reports integrity-chain status, backup status, and remote verification results.
