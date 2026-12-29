## Summary

<!-- Describe what this PR fixes or improves and why. -->

## Scope & Microkernel Checklist

- [ ] Pure **Python 3.9+ standard library only** (zero third-party runtime dependencies).
- [ ] Does not add personal data, secrets, private paths, or `vault/` / `.runtime/` files.
- [ ] If user-visible CLIs, MCP tools, or protocols changed, updated **both English and Simplified Chinese** docs (`README.md`/`README.zh-CN.md`, `docs/*.md`/`docs/zh-CN/*.md`) and `CHANGELOG.md`.
- [ ] Follows the author-owned sovereign microkernel scope in `CONTRIBUTING.md` (long-tail peripheral adapters belong in external `secondbrain-adapter-*` repos).

## Local Verification Gates

- [ ] `python3 -m unittest discover -s lever_secondbrain/tests`
- [ ] `python3 lever_secondbrain/tests/check_boundaries.py` (0 errors, 0 quota warnings)
- [ ] `python3 scripts/release_audit.py --json`
- [ ] `python3 scripts/cleanroom_e2e.py --json`
