English | [简体中文](zh-CN/HARDENING.md)

# OS Hardening, Three-Plane Policy & Lifecycle GC

> Defines SecondBrain's three-plane microkernel policy (`lever_secondbrain/runtime/planes.py`), controlled cross-plane transfers (`curated.py`, `planes.py`, `seal.py`), progressive Consumer (`soft`) vs. Pro (`hard`) OS sealing, opt-in 1.5-layer curated Git tracking, NAS WORM archival contract, and global lifecycle garbage collection (`gc.py`). See [`INTERFACES.md`](INTERFACES.md) for the complete CLI surface and [`../templates/hardening/README.md`](../templates/hardening/README.md) for scheduler templates.

---

## 1. Three-Plane Microkernel Policy (`PlanePolicy`)

Engine modules never hardcode business or localized directory names as ownership rules. Instead, `lever_secondbrain.runtime.planes.resolve_planes()` resolves every path dynamically through `paths.py` into three disjoint physical planes:

| Plane | Default Vault / Runtime Scope | Mutability & Sealing | GC Protection |
| --- | --- | --- | --- |
| **`immutable`** | `00-principles/` (`readonly`), `01-memory/` (`append_grace`), and any `privacy.is_protected_path(...)` zone (`none`, hard-denied) | Append-only / read-only; OS-sealed when `.runtime/hardening.toml` enables `soft` or `hard` mode | `protected_from_gc = True` (physically blocked from GC deletion) |
| **`curated`** | `02-spaces/cognition/formal`, `hypothesis-pool.md`, `extraction-feedback.md`, `knowledge/`, `assets/`, `leverage/`, `live-notes/`, `safeguards/`, active `live-preferences.md`, `evolution-log.md`, plus **fail-safe fallback** for any unmatched path under `vault/` | Human-curated & slow-evolving; derived overwrites blocked unless carrying explicit derived headers | `protected_from_gc = True` (checklist-only review; never auto-deleted) |
| **`ephemeral`** | Derived views (`daily/`, `event-index.md`, `hot-memory.md`, `timeline/`), `topic-index.md`, `.runtime/state/{live-brief,pinned-brief}.md`, SQLite indexes (`fts5.sqlite`, `upper_fts.sqlite`), `.runtime/{logs,cache,tmp}/`, and unmatched `.runtime/` paths | Fully rebuildable derived views and operational state | `protected_from_gc = False` (eligible for automated lifecycle GC) |

### Custom Plane Bindings (`[planes]`) & Fail-Closed Precedence

Users may bind additional vault or runtime directories into any plane in `.runtime/paths.local.toml` or `.runtime/hardening.toml` under `[planes]` (`immutable = [...]`, `curated = [...]`, `ephemeral = [...]`) or `[seal].immutable_extra = [...]` (template: [`../templates/hardening/hardening.example.toml`](../templates/hardening/hardening.example.toml)):

- **Longest-prefix match wins**; on equal prefix length, precedence is strictly **`immutable > curated > ephemeral`**.
- **Core downgrade guard:** `00-principles/` and `01-memory/` cannot be downgraded out of `immutable` unless `[planes].allow_core_downgrade = true` is explicitly set.
- **Symlink & root containment:** Any override path resolving outside `repo_root` / `vault_dir` raises `ValueError` and is rejected.

```bash
python3 -m lever_secondbrain.runtime.planes status --json
python3 -m lever_secondbrain.runtime.planes classify vault/02-spaces/cognition/formal/note.md --json
```

---

## 2. Controlled Cross-Plane Transfers

All movement across plane boundaries flows through explicit, audited interfaces:

| Transfer | Direction | Door Type | Canonical Interface & CLI | Guarantees |
| --- | --- | --- | --- | --- |
| **Promote / Freeze** | `curated` or `ephemeral` -> `immutable` | Controlled one-way append | `curated.promote_to_immutable(...)` · `python3 -m lever_secondbrain.views.cli promote <path> [--stream writing] [--post-action keep\|link\|archive] [--dry-run]` | Delegates `sb-live-note-v1` files to `live_notes.freeze_live_note`; otherwise appends via `writer.append_entry(..., origin=<rel_path>)` + `validator.validate_file()`. Never overwrites `01-memory/`. |
| **Logical Withdraw / Restore (`suppress` / `unsuppress`)** | `immutable` <-> hidden from recall & views | **Two-way door** (default) | `planes.suppress_entry(target, reason)` / `planes.unsuppress_entry(target)` · `python3 -m lever_secondbrain.runtime.planes suppress "<rel_path>#<entry_id>" --reason "..." [--dry-run]` · `python3 -m lever_secondbrain.runtime.planes unsuppress "<rel_path>#<entry_id>" [--dry-run] [--json]` | Atomically appends or removes entry IDs / `<rel_path>#<entry_id>` coordinates in `.runtime/capture_suppressed_ids.txt`. Zero edits to `01-memory/`, zero SHA-256 chain breaks; filtered dynamically across `writer`, `reader`, `fts`, `recall/service`, and `views/builder` so `unsuppress` restores recall/trace immediately. |
| **Privileged Extract / Redact** | `immutable` -> `curated` or tombstone | **Hard One-Way Door** (privileged) | `seal.unseal_and_transform(...)` · `python3 -m lever_secondbrain.runtime.seal extract-out\|redact --coordinate <coord> --reason "..." [--dry-run\|--apply]` | Requires `--reason`; verifies `integrity.verify_integrity(advance=False)` **before** touching disk (fail-closed on prior tampering); requires root/Admin under `hard` seal; tombstones source in place (`extract-out` exports to `curated-exports` first); calls `integrity.reseal_paths(...)`; always re-seals OS flags in `finally:`. |

---

## 3. Progressive OS Sealing: Consumer (`soft`) vs. Pro (`hard`)

OS sealing (`lever_secondbrain.runtime.seal`) protects `immutable` files against accidental deletion, LLM overwrite, or ransomware-adjacent tampering without forcing root setup on day one.

- **Unconfigured default (`off`, explicit `--mode` required):** When `.runtime/hardening.toml` does not exist, `load_seal_config()` returns `SealConfig(mode="off", configured=False)`, and `seal seal` requires an explicit `--mode soft|hard|off` instead of silently activating `soft`. Fresh vaults, `TemporaryDirectory()` test fixtures, and onboarding workflows remain unsealed until opted in, and `health` emits zero seal warnings.
- **Consumer `soft` mode (unprivileged default when opted in):**
  - Copy `templates/hardening/hardening.example.toml` to `.runtime/hardening.toml`, or run `python3 -m lever_secondbrain.runtime.seal seal --mode soft --apply`.
  <!-- quota-ok: offline multi-device backfill grace window (days) -->
  - `00-principles/` is sealed read-only immediately; `01-memory/` honors `grace_days` (default `7` days, resolved by filename `YYYY-MM-DD` -> frontmatter `date:` -> `st_mtime`):
    - **macOS (`darwin`):** `UF_APPEND` (`chflags uappnd`) within grace, `UF_IMMUTABLE` (`chflags uchg`) beyond grace or on `readonly` bindings. `writer.append_entries()` calls `seal.apply_soft_after_write()` automatically after `os.fsync()` to apply `UF_APPEND`, keeping same-day capture and multi-batch historical backfills appendable.
    - **Linux (`linux`):** Writable within grace so multi-batch backfills never fail; `0o444` beyond grace or on `readonly` bindings.
    - **Windows (`nt`):** Writable within grace; `FILE_ATTRIBUTE_READONLY` beyond grace or on `readonly` bindings.
- **Pro `hard` mode (elevated root / Administrator):**
  - **macOS:** `SF_APPEND` / `SF_IMMUTABLE` (only root can clear system flags).
  - **Linux:** `chattr +a` / `chattr +i` (`ext4`/`xfs`/`btrfs`).
  - **Windows:** `icacls` owner `Administrators` + `(RX,AD)` / `(R)` ACL locks.
  - Deploy elevated nightly sealing with the platform templates in [`../templates/hardening/README.md`](../templates/hardening/README.md) (`launchd` LaunchDaemon, `systemd` service/timer, or Windows Administrator Task Scheduler).
- **Graceful filesystem degradation:** Unsupported filesystems (`ENOTSUP`, `EOPNOTSUPP`, `PermissionError`) set `unsupported_fs = true` with an explicit diagnostic reason instead of crashing capture or health checks.

---

## 4. Opt-In 1.5-Layer Curated Git & NAS WORM Archival

### 4.1 Opt-In Standalone Curated Git (`init-curated-git`)

`01-memory/` relies on append-only `sb-mem-v2`, SHA-256 prefix chaining, and OS sealing — never Git. For users who want version diffs over human-edited `02-spaces/` notes (such as `cognition/`, `knowledge/`, `safeguards/`), an opt-in helper initializes an isolated Git repository inside `vault/02-spaces/`:

```bash
python3 -m lever_secondbrain.views.cli init-curated-git --dry-run --json
python3 -m lever_secondbrain.views.cli init-curated-git --json
```

The generated `.gitignore` strictly excludes `01-memory/`, `00-principles/`, `.runtime/`, all `PROTECTED_DIR_NAMES`, `*ai-stop*`/`*禁止读取*` markers, derived ephemeral views (`daily/`, `timeline/`, `event-index.md`, `hot-memory.md`, `topic-index.md`), and large binary extensions. Never auto-enabled.

### 4.2 NAS WORM & Off-Host Cold Storage Contract

Local OS flags cannot protect against root compromise or physical drive failure. Pair local sealing with [`BACKUP_DESIGN.md`](BACKUP_DESIGN.md):
- Encrypt snapshots asymmetrically with `age` (`tar + zstd/gzip + age`), anchored to the `01-memory/` integrity root hash.
- Sync ciphertext archives to an off-host NAS WORM / immutable snapshot share (or Object-Lock bucket) using `rrsync` restricted write-only keys so even a compromised primary host cannot delete historical encrypted snapshots.

---

## 5. Global Lifecycle GC, Cursor Compaction & Log Rotation (`gc.py`)

`lever_secondbrain.runtime.gc` provides safe-by-default (`--dry-run`) operational hygiene with strict plane immunity:

- **Hard plane immunity:**
  - `immutable` (`00-principles/`, `01-memory/`, protected zones) is **physically blocked** from deletion (`assert_not_immutable`).
  - Formal `backup.local_dir` (read directly from `.runtime/backup.toml` even when `age` is absent on `PATH`, failing closed on malformed TOML) is never pruned.
  - `curated` items are **never auto-deleted** even with `--apply` — they appear strictly in the read-only review checklist.
- **Auto-cleanable `ephemeral` targets (`gc run --apply`):**
  <!-- quota-ok: physical byte/generation/TTL thresholds configured in GCConfig -->
  - **Multi-generation log rotation:** Rotates operational logs (`recall_audit.jsonl`, `scheduled_nightly.log`, `scheduled_weekly.log`, `scheduled_monthly.log`, `jobs.log`, `capture_tick.log`) exceeding `GCConfig.log_max_bytes` (`5 MiB`), keeping `GCConfig.log_rotations` (`3` generations: `.1`..`.3`), shared across `jobs.py`, `audit.py`, and POSIX job wrappers.
  <!-- quota-ok: disposable temp artifact and verified backup TTL bounds in GCConfig -->
  - **Stale temp cleanup:** Removes disposable `.runtime/tmp/` files and interrupted `*.tmp` / `.fts5.rebuild.*` / `.upper_fts.rebuild.*` leftovers older than `GCConfig.temp_ttl_days` (`7` days).
  <!-- quota-ok: verified formal backup prerequisite and temporary archive TTL in GCConfig -->
  - **Conditional temp-backup cleanup:** Prunes temporary `.runtime/backups/` / `.runtime/tmp*` archives older than `GCConfig.temp_backup_ttl_days` (`14` days) **only when** `backup_status.json` confirms a newer `ok: true` formal encrypted snapshot exists.
  <!-- quota-ok: per-cursor meta field byte ceiling preventing JSON bloat -->
  - **Lossless `capture_cursor.json` compaction:** `agy.py` now records `last_user_sha256` instead of raw `last_user_content` text (while retaining full backward-compatible resume deduplication for legacy cursors), and `cursor.compact_cursor()` hashes legacy strings losslessly and bounds oversized meta fields at `GCConfig.cursor_meta_max_bytes` (`4096` bytes).
- **Read-only slimming checklist (`gc checklist`):**
  <!-- quota-ok: .runtime directory bloat alert and archive review thresholds in GCConfig -->
  - Reports `.runtime/` subdirectories exceeding `GCConfig.idle_dir_warn_mb` (`100` MiB), `superseded`/`retired` cognition/assets, and `_archived/` live-notes older than `GCConfig.archive_review_days` (`90` days) for manual human review — zero automatic deletion.

```bash
python3 -m lever_secondbrain.runtime.gc status --json
python3 -m lever_secondbrain.runtime.gc run --dry-run --json
python3 -m lever_secondbrain.runtime.gc checklist --json
python3 -m lever_secondbrain.runtime.gc rotate-logs --dry-run --json
```

All three surfaces (`planes`, `seal`, `gc`) are summarized read-only in `lever_secondbrain.runtime.health --json` (compatible with `0555` mounts, zero disk writes).
