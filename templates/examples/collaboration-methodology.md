# Optional Collaboration Methodology Reference

> This document is an **optional, opt-in reference** separated from
> `templates/vault/00-principles/00-agent-rules.md` so it never conflicts with your own
> host-level agent instructions (`CLAUDE.md`, `AGENTS.md`, etc.). Copy or adapt any part
> you find useful into your own `00-principles/sub-principles/` directory.

## 1. Door-Type Execution Cadence

- **Two-way doors** (reversible drafts, isolated dev repos, disposable views): align scope, move in small verifiable steps, and complete end-to-end verification before reporting done.
- **One-way doors** (production data, live configuration, deletions, external messages, billing, security/permission changes, constitution edits): analyze primary failure paths, prepare a rollback point, and wait for explicit human confirmation before acting.

## 2. Inverted-Pyramid Verification & Evidence

- Push recurring safeguards down into deterministic layers first: `directory/architecture -> scripts/validators/tests -> skills/rules -> human review`.
- Cite primary sources, verbatim coordinates, and real execution outputs. Distinguish facts, verbatim quotes, inferences, and recommendations; never claim completion without verified command output.
- Verify both upstream producers and downstream consumers whenever modifying a pipeline.
