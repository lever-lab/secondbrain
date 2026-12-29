English | [简体中文](zh-CN/ADAPTER_AND_DIY_GUIDE.md)

# SecondBrain Format Specification & DIY Adapter Guide

> **Core promise**: Extend SecondBrain to any personal data source without modifying core engine code.
> Every entry entering `01-memory/` — whether captured by a built-in host adapter, appended by a shell script,
> piped from another language, or loaded from a local Python plugin — converges on the same plain-Markdown
> `sb-mem-v2` contract and the single ingestion socket (`lever_secondbrain.capture.writer`).

---

## 1. The `sb-mem-v2` Storage Contract & Forward-Compatibility Promise

All raw daily archives under `vault/01-memory/<stream_folder>/` are **append-only UTF-8 Markdown files**:

- **File naming**:
  - `note` stream (`notes/`): `YYYY-MM-DD.md`
  - All other built-in or DIY streams (`dialogue/`, `writings/`, `references/`, `<custom>/`): `YYYY-MM-DD__<source_slug>.md`
- **YAML frontmatter** (written once when the daily file is created):
  ```markdown
  ---
  schema: sb-mem-v2
  date: 2026-12-28
  source: my-source
  stream: note
  ---
  ```
- **Canonical entry block**:
  ```markdown
  ## [09:30] note · id:20261228-093000-a1b2c3d4
  <!-- source: my-source | session: s1 | origin: file:sample.md | ts: 2026-12-28T09:30:00+08:00 -->
  Verbatim entry body text.
  ```
- **Allowed roles (`VALID_ROLES`)**: `user`, `assistant`, `note`, `import`, `record`.
- **Canonical coordinate**: `<rel_path>#<entry_id>` using POSIX `/` separators relative to `01-memory/` (for example `notes/2026-12-28.md#20261228-093000-a1b2c3d4`).
- **Bijective heading escaping**: If verbatim body text contains a line matching the canonical entry heading, `writer.py` prefixes it with `\` (and `reader.py` restores exact bytes on read), so unclosed code fences never corrupt neighboring entries.
- **Forward-compatibility commitment**:
  - Future revisions of `sb-mem-v2` may only add **optional** single-line `key: value` fields inside the HTML metadata comment `<!-- ... -->`.
  - Existing frontmatter keys, the `## [HH:MM] <role> · id:<entry_id>` heading syntax, and `<rel_path>#<entry_id>` coordinate resolution will **never** be broken.

---

## 2. Declarative Streams (`vault/01-memory/streams.toml`)

Four core streams are built into `lever_secondbrain/paths.toml`:

| Stream Key | Default Folder | Default Role | Intended Contents |
| --- | --- | --- | --- |
| `dialogue` | `dialogue/` | *(explicit per row)* | Multi-turn AI/human conversations (`user`, `assistant`, `record`) |
| `note` | `notes/` | `note` | Fleeting thoughts, quick notes, personal snapshots |
| `writing` | `writings/` | `note` | Original authored essays, journals, long-form drafts |
| `reference` | `references/` | `import` | External clippings, web/book excerpts, summary pointers |

Declare personal DIY streams in local `vault/01-memory/streams.toml` (template: [`../templates/diy/streams.example.toml`](../templates/diy/streams.example.toml)):

```toml
[streams]
bookmarks = "bookmarks"

[streams.health]
dir = "health"
default_role = "record"

[streams.reading]
dir = "reading"
default_role = "import"
```

---

## 3. Immutable `01-memory/` vs. Mutable `02-spaces/` Boundary

Before connecting a new personal data source, decide whether the upstream content is **append-only historical evidence** or **mutable working material**:

- Put immutable historical logs, finalized writings, clippings, and objective summaries in **`01-memory/`** (via one of the 3 DIY tiers below).
- Put continuously edited drafts, active task lists, or external deliverable folders in **`02-spaces/`** (for example `sink = "live_notes"` or `asset://` mounts) and freeze selected items one-way into `01-memory/` only when ready.

---

## 4. Three-Tier Progressive DIY Interfaces

All three tiers converge on `lever_secondbrain.capture.writer` (`append_entry` / `append_entries`) + `validator.validate_file`:

### Tier 1 · Zero-Code CLI & Built-In Generic Adapters
Best for shell hooks, quick manual captures, one-off Markdown archives, or simple JSONL exports:

```bash
# Append one entry directly (text, --file, or stdin)
python3 -m lever_secondbrain.capture.cli append \
  --stream writing \
  --source personal-cli \
  --time 2026-12-28T09:30:00 \
  --id my-essay-001 \
  --origin "draft:essay.md" \
  --file ./essay.md \
  --json

# Preview without writing
echo "Quick note" | python3 -m lever_secondbrain.capture.cli append --stream note --dry-run --json
```

- When `--role` is omitted, `append` resolves `default_role` from `streams.toml` / built-in streams and falls back to `note`.
- Inputs containing structural `ai-stop` / do-not-read markers or protected `--file` paths are rejected before writing.
- Built-in zero-code adapters also include `dialogue` (generic JSONL) and `markdown_archive` (`batch_import` for historical Markdown folders).

### Tier 2 · Cross-Language JSONL Line Protocol (`sb-entry-v1`)
Best for Node.js, Go, Rust, Shell, PowerShell, Apple Shortcuts, or any external automation that emits newline-delimited JSON without writing Python:

Each non-empty line is a JSON object:

```json
{
  "timestamp": "2026-12-28T18:45:00+08:00",
  "content": "Steps: 8420 | Sleep: 7h 35m",
  "source": "wearable-export",
  "role": "record",
  "kind": "health",
  "entry_id": "health-20261228",
  "origin": "export:wearable.csv",
  "session": "daily-summary",
  "machine_id": "desktop-1"
}
```

- **Required fields**: `timestamp` (ISO-8601 string or epoch seconds/ms) and `content` (non-empty string).
- **Optional fields**: `source`, `role`, `kind`, `entry_id` (or `id`), `origin`, `session`, `machine_id`.
- **Ingest via CLI** (sample: [`../templates/diy/jsonl_entry.example.jsonl`](../templates/diy/jsonl_entry.example.jsonl)):
  ```bash
  # From a file
  python3 -m lever_secondbrain.capture.cli ingest-jsonl --file templates/diy/jsonl_entry.example.jsonl --json

  # From stdin with stream / default-role / source fallbacks
  my-exporter | python3 -m lever_secondbrain.capture.cli ingest-jsonl --stream health --default-role record --source wearable --json
  ```
- Rows containing structural `ai-stop` markers are skipped and counted under `skipped_stop_marker` without breaking valid sibling rows.
- For multi-machine setups, remote producers can also push packets to Hub `POST /v1/ingest` (see [`INTERFACES.md`](INTERFACES.md)).

### Tier 3 · Zero-Core-Edit Local Python Plugins (`.runtime/adapters/`)
Best for custom stateful parsers that need to participate in `capture.cli run`, `capture.cli tick`, and `capture.cli check-adapter` while keeping `git pull` upgrades conflict-free:

1. Place your Python module at `.runtime/adapters/<slug>.py` (pure Python 3.9+ stdlib recommended).
   - `<slug>` MUST match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`.
   - The loader validates `resolve().relative_to(adapters_dir.resolve())` so path traversal (`../`) and out-of-tree symlinks are hard-denied.
2. Export one of:
   - `ADAPTER = MyAdapter()` (module-level instance), OR
   - `def create_adapter(): return MyAdapter()`, OR
   - a zero-arg class defining `parse_path()` or `iter_entries()`.
3. Declare `source_kind` (`stream` | `snapshot_diff` | `batch_import` | `summary_pointer`).
   - If your plugin implements only the minimal `CaptureAdapter.iter_entries(path)` protocol (`lever_secondbrain/capture/adapters/base.py`), `lever_secondbrain.capture.registry` automatically wraps it for `run`, `tick`, and `check-adapter`.
4. Reference it anywhere as `local:<slug>`:
   ```bash
   python3 -m lever_secondbrain.capture.cli run local:my_health --src ./exports --json
   ```
   Or register it in `.runtime/capture_sources.toml`:
   ```toml
   [[source]]
   adapter = "local:my_health"
   src = "~/exports/health"
   sink = "local"
   source = "my-health"
   stream = "health"
   default_role = "record"
   ```

---

## 5. Selecting the Right `source_kind`

Runnable scaffolds for all four kinds live in [`../templates/diy/`](../templates/diy/README.md):

| `source_kind` | Upstream Behavior | Cursor & `tick` Behavior | Starter Template |
| --- | --- | --- | --- |
| `stream` | Append-only logs (AI transcripts, chat logs, event journals) | Incremental file/byte-offset cursor; runs in `tick`; automatically passes through `noise.py` | [`adapter_stream.example.py`](../templates/diy/adapter_stream.example.py) |
| `snapshot_diff` | Editable notes/docs that change over time | Per-source content-hash snapshot cursor; runs in `tick` (often with `interval_seconds`); zero diff is healthy steady state | [`adapter_snapshot_diff.example.py`](../templates/diy/adapter_snapshot_diff.example.py) |
| `batch_import` | One-shot historical archive exports | Bypasses `capture_cursor.json`; pure `entry_id` idempotency; **rejected by scheduled `tick`** (run explicitly via `capture.cli run`) | [`adapter_batch_import.example.py`](../templates/diy/adapter_batch_import.example.py) |
| `summary_pointer` | Objective daily metrics or large external media/files | Stores concise text summary + `origin` pointer (`media://` / file URI); runs in `tick` or `run` | [`adapter_summary_pointer.example.py`](../templates/diy/adapter_summary_pointer.example.py) |

---

## 6. Contract Self-Check (`capture.cli check-adapter`)

Before enabling any new built-in or `local:<slug>` adapter on your real vault, run the isolated sandbox contract checker:

```bash
python3 -m lever_secondbrain.capture.cli check-adapter local:my_health --sample ./sample_data --json
```

`check-adapter` copies an empty `templates/vault/` skeleton into a disposable temporary directory (never touching your real `vault/`) and verifies four invariants:

1. **`format_and_validation`**: Sample parses cleanly with zero errors, writes entries, and passes `validator.validate_memory_dir()`.
2. **`idempotency`**: Re-running on the same sample produces `written == 0` and leaves entry counts unchanged.
3. **`privacy_and_stop_marker`**: Adapter outputs contain no structural `ai-stop` leaks, and synthetic `ai-stop` + protected-directory (`受保护资料/`) probes inside the sandbox yield zero leaks in both `lever_secondbrain.query.reader` and FTS5 search.
4. **`metadata_and_timestamps`**: Every produced entry carries a timezone-aware ISO-8601 `ts`, valid `role`, single-line metadata comment, and exact coordinate roundtrip via `reader.get_by_coordinate()`.

Exit code is `0` on `PASS` and `1` on `FAIL`.

---

## 7. Four Non-Negotiable Red Lines

Every DIY integration — whether written by a human or generated by an AI agent — must obey these four invariants:

1. **Never bypass `lever_secondbrain.capture.writer`**: Never write or hand-edit Markdown files under `01-memory/` directly; always flow through `writer.append_entry` / `append_entries` (or CLI `append` / `ingest-jsonl` / `run`).
2. **Always produce deterministic, idempotent `entry_id`s**: Re-running on the same input must never duplicate records.
3. **Always enforce `lever_secondbrain.runtime.privacy` boundaries**: Respect `is_protected_path()` and `has_stop_marker()`; never ingest protected zones or `ai-stop` content, and never log secrets or PII.
4. **`stream` adapters must integrate `lever_secondbrain.capture.noise`**: Filter harness-injected system wrappers via `is_injected_user_noise()` without false-positiving on real human prose.

---

## 8. External Satellite Adapter Convention & `AGPL-3.0` Boundary

- **80/20 Head + Satellite Repo Policy:** Mainstream Tier-1 host adapters live in the core repository, while long-tail adapters for niche apps or custom exporters live in **independent external satellite repositories** (recommended naming: `secondbrain-adapter-<tool>`) verified via `lever_secondbrain.capture.cli check-adapter`.
- **Plain-Language `AGPL-3.0` Boundary for DIY Builders:**
  1. Running or modifying SecondBrain locally for personal use carries **zero copyleft sharing obligation**.
  2. The `sb-mem-v2` Markdown format, CLI (`append` / `ingest-jsonl`), and MCP protocol are open process/protocol boundaries — independent external tools communicating across those boundaries are separate programs.

---

## Related Documents

- [`INTERFACES.md`](INTERFACES.md): Core pipeline, CLI, and MCP contracts.
- [`USER_MANUAL.md`](USER_MANUAL.md): Living user & maintenance manual.
- [`CAPTURE_DESIGN.md`](CAPTURE_DESIGN.md): Detailed capture architecture and built-in platform protocol reference.
- [`../templates/diy/README.md`](../templates/diy/README.md): Runnable DIY scaffolds directory.
