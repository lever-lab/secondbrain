# SecondBrain DIY Capture Templates

> Pure Python 3.9+ standard-library scaffolds for extending SecondBrain `01-memory/` without
> modifying core engine code. Full specification: `docs/ADAPTER_AND_DIY_GUIDE.md`.

## Files in This Directory

| File | DIY Tier / `source_kind` | Purpose |
| --- | --- | --- |
| `streams.example.toml` | Tier 1 (Declarative streams) | Copy to `vault/01-memory/streams.toml` to declare custom DIY streams and `default_role`. |
| `jsonl_entry.example.jsonl` | Tier 2 (`sb-entry-v1` JSONL) | Sample cross-language JSONL input for `python3 -m lever_secondbrain.capture.cli ingest-jsonl`. |
| `adapter_stream.example.py` | Tier 3 (`stream`) | Append-only event/dialogue log adapter with incremental byte-offset parsing and `noise.py` filtering. |
| `adapter_snapshot_diff.example.py` | Tier 3 (`snapshot_diff`) | Editable source adapter that records only newly created or content-changed snapshots. |
| `adapter_batch_import.example.py` | Tier 3 (`batch_import`) | One-shot historical archive importer implementing `parse_batch()` and protected-path guards. |
| `adapter_summary_pointer.example.py` | Tier 3 (`summary_pointer`) | Lightweight pointer/index adapter implementing minimal `CaptureAdapter.iter_entries()`. |

## Quick Start

### Tier 1: Single Entry Append
```bash
python3 -m lever_secondbrain.capture.cli append \
  --stream note \
  --source quick-cli \
  --time 2026-12-28T09:30:00 \
  "Captured a standalone thought through the unified sb-mem-v2 socket."
```

### Tier 2: Cross-Language JSONL Pipe (`sb-entry-v1`)
```bash
python3 -m lever_secondbrain.capture.cli ingest-jsonl \
  --file templates/diy/jsonl_entry.example.jsonl \
  --json
```

### Tier 3: Zero-Core-Edit Local Adapter (`.runtime/adapters/`)
1. Copy one of the `adapter_*.example.py` templates to `.runtime/adapters/<your_slug>.py`.
2. Run the contract self-check in an isolated temporary sandbox (never touches your live vault):
   ```bash
   python3 -m lever_secondbrain.capture.cli check-adapter local:<your_slug> --sample /path/to/sample --json
   ```
3. Once `status` is `PASS`, register it in `.runtime/capture_sources.toml` (for `stream`, `snapshot_diff`, or `summary_pointer`) or run it explicitly via `capture.cli run local:<your_slug> --src <path>`.
