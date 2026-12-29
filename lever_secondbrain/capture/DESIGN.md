# Memory Layer Capture Design

The full capture & storage design lives in the documentation hub:

- Core interfaces (English / 简体中文): [`docs/INTERFACES.md`](../../docs/INTERFACES.md) | [`docs/zh-CN/INTERFACES.md`](../../docs/zh-CN/INTERFACES.md)
- Detailed capture specification (简体中文): [`docs/zh-CN/CAPTURE_DESIGN.md`](../../docs/zh-CN/CAPTURE_DESIGN.md)

Summary: one append-only write socket (`writer.py`, `sb-mem-v2`), format validation (`validator.py`), 4 core streams + on-demand `streams.toml`, 4 source-kind plugins (`stream`, `snapshot_diff`, `batch_import`, `summary_pointer`), shared noise hygiene (`noise.py`), read-only queries (`lever_secondbrain/query/`), session continuity, and optional multi-machine sync. Paths come from `lever_secondbrain/paths.toml`, optionally overridden by `.runtime/paths.local.toml`.
