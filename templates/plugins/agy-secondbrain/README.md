# SecondBrain Zero-Dependency Plugin Bundle Template

This self-contained plugin template packages the three moving parts of SecondBrain agent integration into a single toggleable unit (requiring only Python 3.9+ standard library):

1. **On-Demand Skills** (`<SECONDBRAIN_REPO>/skills/secondbrain` and `secondbrain-memory`): routes agent lookups through the 5 semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) with automatic CLI fallback.
2. **Pure-Stdlib Stdio MCP Server** (`mcp_config.json` -> `python3 -m lever_secondbrain.mcp.server`): exposes the 5 semantic primitives directly over JSON-RPC 2.0 stdio with zero external Python packages.
3. **Strictly Read-Only `SessionStart` Hook** (`hooks.json` -> `scripts/hook_session_start.py`): injects the compact 3-item startup whitelist (dynamic capability one-liner + active live preferences + pinned brief) and exits `0` silently when unmounted or read-only.

## Setup

1. Copy this directory into your host's plugin directory (outside the SecondBrain repository).
2. Replace every `<SECONDBRAIN_REPO>` placeholder in `plugin.json`, `mcp_config.json`, and `hooks.json` with the absolute path to your local live SecondBrain checkout.
   - Optional: add `--require-mount <MOUNT_PATH>` to the `hooks.json` command if your vault lives on an external drive.
3. Add the single-sentence signpost rule from [`../signpost-rule.md`](../signpost-rule.md) (or [`../signpost-rule.zh-CN.md`](../signpost-rule.zh-CN.md)) to your host's always-loaded global rules.
4. Verify end-to-end health and native MCP tool audit logs from `<SECONDBRAIN_REPO>`:
   ```bash
   python3 scripts/hook_session_start.py --root <SECONDBRAIN_REPO> --format json
   python3 -m lever_secondbrain.runtime.health --recent-reads 10
   ```
