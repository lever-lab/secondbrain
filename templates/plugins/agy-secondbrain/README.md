# SecondBrain Zero-Dependency AGY Plugin Bundle Template

This self-contained plugin template matches Antigravity's (AGY) native plugin layout and packages SecondBrain integration into a single toggleable unit (requiring only Python 3.9+ standard library):

1. **Plugin Manifest (`plugin.json`)**: native AGY plugin metadata (`name`, `displayName`, `version`, `description`, `keywords`).
2. **Pure-Stdlib Stdio MCP Server (`mcp_config.json`)**: runs `python3 -m lever_secondbrain.mcp.server --root <SECONDBRAIN_REPO> --caller agy`, exposing the 5 semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`) directly over JSON-RPC 2.0 stdio with zero external Python packages.
3. **Strictly Read-Only `SessionStart` Hook (`hooks.json`)**: uses AGY's native hook schema (`{"secondbrain-session-brief": {"SessionStart": [...]}}`) to invoke `python3 -m lever_secondbrain.runtime.hook --root <SECONDBRAIN_REPO> --format agy`, emitting `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` with only the compact 3-item startup whitelist (dynamic capability one-liner + active live preferences + pinned brief) and exiting `0` silently (`{}`) when unmounted or read-only.
   - For hosts expecting Claude Code / generic JSON hook output (`{"additionalContext": "..."}`), use `--format json` instead of `--format agy`.
4. **On-Demand Skills (`<SECONDBRAIN_REPO>/skills/secondbrain` and `secondbrain-memory`)**: symlink or install into your host's skills directory so agents route lookups through the 5 semantic primitives with automatic CLI fallback.

## Setup

1. Copy this directory into your host's plugin directory (outside the SecondBrain repository).
2. Replace every `<SECONDBRAIN_REPO>` placeholder in `mcp_config.json` and `hooks.json` with the absolute path to your local live SecondBrain checkout (or set `PYTHONPATH` / install `lever-secondbrain` via `pip`/`pipx` so `python3 -m lever_secondbrain.runtime.hook` is importable from any working directory).
   - Optional: add `--require-mount <MOUNT_PATH>` to the `hooks.json` command if your vault lives on an external drive.
3. Symlink `<SECONDBRAIN_REPO>/skills/secondbrain` and `<SECONDBRAIN_REPO>/skills/secondbrain-memory` into your host's skills directory.
4. Add the single-sentence signpost rule from [`../signpost-rule.md`](../signpost-rule.md) (or [`../signpost-rule.zh-CN.md`](../signpost-rule.zh-CN.md)) to your host's always-loaded global rules.
5. Verify end-to-end health and native MCP tool audit logs from `<SECONDBRAIN_REPO>`:
   ```bash
   python3 -m lever_secondbrain.runtime.hook --root <SECONDBRAIN_REPO> --format agy
   python3 -m lever_secondbrain.runtime.health --recent-reads 10
   ```
