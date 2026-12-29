# Runtime State (`.runtime/`)

`.runtime/` is managed locally on each machine. It is strictly excluded from `vault/` and ignored by Git. Deleting disposable caches or indexes here must never lose plain-Markdown records in `vault/`.

## Subdirectories

- `cursors/`: incremental per-file and snapshot-diff capture cursors (`capture_cursor.json`, `apple_notes_snapshots.json`)
- `state/`: rebuildable indexes and operational state (`fts5.sqlite`, `upper_fts.sqlite`, `jobs_status.json`, `capture_sources_status.json`, `backup_status.json`, `live-brief.md`, `pinned-brief.md`, extraction/audit/Hindsight checkpoints)
- `locks/`: non-blocking `fcntl.flock` lock files for scheduled jobs, FTS5/upper-index rebuilds, and cognition governance writes
- `logs/`: rotating operational logs (`capture_tick.log`, `scheduled_*.log`) and privacy-safe metadata-only recall/MCP audit log (`recall_audit.jsonl`)
- `cache/`: disposable caches
- `outbox/` & `incoming/`: optional multi-machine edge-to-hub sync packet queues (`lever_secondbrain.capture.sync`)

## Local Ignored Configuration Files

- `paths.local.toml`: optional localized vault directory mapping (template: `templates/paths.zh-CN.toml`)
- `capture_sources.toml`: per-machine capture adapter list & cooldowns (template: `templates/runtime/capture_sources.example.toml`)
- `capture_tick.env`: optional mount check & extra `PATH` for `scripts/capture_tick.sh` (template: `templates/runtime/capture_tick.example.env`)
- `hub.toml`: optional multi-machine hub URL & tokens (template: `templates/runtime/hub.example.toml`)
- `models.env`: optional unified external model slots (`default` / `quality`), `chmod 600` (see `docs/zh-CN/MODEL_CONFIG.md`)
- `backup.toml`: optional encrypted cold backup & NAS mirror config, `chmod 600` (template: `templates/runtime/backup.example.toml`)
- `media_mounts.toml`: optional `media://` mount table (template: `templates/runtime/media_mounts.example.toml`)
- `assets_mounts.toml`: optional `asset://` external production assets mount table (template: `templates/runtime/assets_mounts.example.toml`)
- `personal-markers.txt`: optional machine-local privacy markers for outbound redaction & `check_boundaries.py`
