# SecondBrain Core — Project & Agent Rules

> **AI Auto-Install Route:** If the user asked you to install or set up SecondBrain, follow [`docs/AGENT_ONBOARDING.md`](docs/AGENT_ONBOARDING.md) (or Chinese [`docs/zh-CN/AGENT_ONBOARDING.md`](docs/zh-CN/AGENT_ONBOARDING.md)) strictly using deterministic CLIs (`python3 -m lever_secondbrain.runtime.init`, `lever_secondbrain.capture.cli`, `lever_secondbrain.recall.cli`, `lever_secondbrain.runtime.health`). Public repository: `https://github.com/lever-lab/secondbrain.git`.
> **Hard Safety Guard:** Never hand-edit existing host MCP configs or blindly scan user disks; always preview changes with `--dry-run` and obtain one consolidated user confirmation before `--apply` or enabling schedulers.

## 1. Public vs. Private Boundary

- Tracked directories (`lever_secondbrain/`, `scripts/`, `skills/`, `templates/`, `docs/`) are public-ready engineering code and docs: pure ASCII filenames, pure Python 3.9+ standard library (zero third-party runtime dependencies; macOS is the primary native development environment with continuous local verification, while automatic push CI covers Linux Python 3.9 & 3.12, Windows Python 3.12, and offline Docker Cleanroom, plus manual `.github/workflows/ci-macos.yml`), concise English code/comments/skills/templates, and zero personal names, private paths, private IPs, emails, or secrets.
- **Full-repository English-default, 1:1 EN/ZH bilingual documentation policy (enforced by code gate):**
  1. **English primary + 1:1 Chinese companion across all repository docs:**
     - Root overview: `README.md` (primary, line 1: `English | [简体中文](README.zh-CN.md)`) <-> `README.zh-CN.md` (companion, line 1: `[English](README.md) | 简体中文`).
     - Active docs (`docs/`): every `docs/<NAME>.md` (line 1: `English | [简体中文](zh-CN/<NAME>.md)`) has a 1:1 twin at `docs/zh-CN/<NAME>.md` (line 1: `[English](../<NAME>.md) | 简体中文`).
     - Read-only historical archive (`docs/archive/`): every `docs/archive/<NAME>.md` (line 1: `English | [简体中文](zh-CN/<NAME>.md)`) has a 1:1 twin at `docs/archive/zh-CN/<NAME>.md` (line 1: `[English](../<NAME>.md) | 简体中文`). Retained strictly as historical mechanism references; never append active contracts there.
  2. **Strict language routing & standard root meta-docs:** All body links inside English docs MUST point to English primary docs (never route English readers into `docs/zh-CN/`; only the top-line language toggle and explicit Chinese-toggle column in `docs/README.md` are exempt); all body links inside Chinese docs point to Chinese editions. Standard repository meta-docs (`CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`) remain English-default.
  3. **Automated gate:** `lever_secondbrain/tests/check_boundaries.py` enforces 1:1 filename symmetry (0 orphans across root, `docs/`, and `docs/archive/`), mandatory language-toggle headers, and zero stray `zh-CN/` body links in English docs. Keep both editions in sync whenever a milestone ships.
- `vault/` and `.runtime/` are local-only and gitignored. Never commit them or copy private data into tracked paths.
- **Microkernel `PlanePolicy` & Zero Hardcoding (`ADR-13`):** Engine modules MUST resolve storage membership dynamically via `lever_secondbrain.runtime.planes.PlanePolicy` (`immutable`, `curated`, `ephemeral`) and `paths.py`; never hardcode concrete business or localized directory ownership.
- **Single Clean Code Stream (`ADR-12`):** Maintain one unified open-source code stream with zero private forks; personal overrides (`.runtime/*.toml`), `vault/`, and host schedulers stay strictly local and gitignored.

## 2. Memory Layer & High-Fidelity Retrieval

- `vault/01-memory/` (localized layouts configured via gitignored `.runtime/paths.local.toml`) is **append-only**: never rewrite or edit historical entries. Upper-layer views in `vault/02-spaces/` may be rebuilt to new standards.
- Do not blindly scan `vault/` or `vault/01-memory/`. Use deterministic recall/query CLIs or the 5 MCP semantic primitives (`sb_brief`, `sb_recall`, `sb_preflight`, `sb_trace`, `sb_capture`); consult summary views first and follow `rel_path#entry_id` coordinates back to primary originals when verbatim evidence is needed.
- Always cite exact source coordinates for verbatim quotes. Never present a secondary summary as a verbatim quote.
- Keep authentic personal views intact (do not shred quotes) and strictly isolate operational commands, casual remarks, and unendorsed external/AI summaries. Never batch-rewrite personal notes.

## 3. Protected Zones (Hard Deny)

- Never traverse, read, index, summarize, or modify protected directories (enforced in `lever_secondbrain/runtime/privacy.py`) or any file/entry marked `ai-stop`. Do not bypass this via copies, indexes, or summaries.

## 4. Principle Layer & Dual-Channel Governance

- `vault/00-principles/` (including `00-personal-principles.md` and `sub-principles/`) is read-only for ordinary agents at runtime. Never write new domain rules there directly.
- Fast/slow dual-channel governance (see `docs/GOVERNANCE_AND_CHANNELS.md`): split by time sensitivity and door type.
  - **Fast channel (two-way door):** explicit user preferences go through `python3 -m lever_secondbrain.state.cli pref set <key> "<value>" --source <agent>` (or `sb_capture(kind="pref")`); instant thoughts go through `python3 -m lever_secondbrain.knowledge.cli capture "<thought>"` (or `sb_capture(kind="thought")`). Never record an agent's own inference as a user preference.
  - **Slow channel (one-way door):** durable principles change only after explicit human approval of the exact diff. The engine may only append promotion candidates.
- AI writes to formal cognition pages are code-locked to `authority: auto` and never overwrite human `confirmed` / `verified` judgments.
- Read order for personal context: `00-principles/` (hard floor) -> live preferences & pinned brief (`sb_brief`) -> partitioned multi-layer recall (`sb_recall` / `sb_preflight` / `sb_trace`).

## 5. Living Documentation & Release Gates

- Any change touching user-visible CLIs, MCP tools, agent read/write protocols, trigger rules, observability surfaces, or operational workflows MUST update `docs/USER_MANUAL.md`, `docs/zh-CN/USER_MANUAL.md`, `docs/INTERFACES.md`, `docs/zh-CN/INTERFACES.md`, and `CHANGELOG.md` in the same change.
- Before merging or cutting a release, run the full local verification suite:
  - `python3 -m unittest discover -s lever_secondbrain/tests`
  - `python3 lever_secondbrain/tests/check_boundaries.py` (0 errors, 0 quota warnings)
  - `python3 scripts/release_audit.py --json`
  - `python3 scripts/cleanroom_e2e.py --json`
- **Remote CI & Cold-Review Hard Gate:** Never declare a pushed milestone complete until GitHub Actions push CI (Linux Python 3.9 / 3.12 + Windows Python 3.12 + offline cleanroom Docker; plus native macOS local verification and manual `.github/workflows/ci-macos.yml` when runner quota is ready) finishes **100% green** on the pushed commit. For core engine, security, or onboarding changes, obtain a real zero-history heterogeneous cold-review `PASS` receipt before merging or releasing.
- **Production Sync Discipline:** Local production deployments must only pull commits or release tags that have already passed full cross-platform CI and release gates via `scripts/deploy_pull.sh --plan` -> `--apply --auto-rollback`.
