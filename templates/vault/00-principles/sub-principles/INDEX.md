# Domain Sub-Principles Index

> Load domain-specific rules on demand from this index instead of copying rule text across tools.
> Every rule lives in one canonical file; other documents link here rather than duplicating prose.

## Boundary: What Belongs vs. What Does Not

- **Belongs here**: durable, cross-project boundaries and decision guardrails for a specific domain (for example, repository hygiene, data pipeline validation, or collaboration protocols).
- **Does not belong here**: transient tool preferences, model version numbers, machine/host inventories, or project task lists (put preferences in `02-spaces/state/`, inventories in their single external source of truth, and project plans in each repository).

## Retirement Mechanism

Rules should shrink over time as engineering catches up:

1. **Deduplicate before adding**: merge into or replace an existing clause instead of stacking parallel rules.
2. **Automate and retire**: once a prose rule is enforced deterministically by a script, validator, or test suite, remove the verbose prose steps and leave at most a one-line pointer or retire the clause.
3. **Review repeated overrides**: if you intentionally override a rule in practice, either narrow its scope, demote it to a fast-channel preference, or retire it.
4. **Log retirement cleanly**: delete retired text from active rule files and append a one-line entry with the reason to `evolution-log.md`.

## Domain Files

<!-- Add links to your own domain rule files below as needed. -->
<!-- - [engineering/repo-conventions.md](engineering/repo-conventions.md) - Public/private boundary and release standards. -->
