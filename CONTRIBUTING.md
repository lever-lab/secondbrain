# Contributing to SecondBrain

Thank you for your interest in SecondBrain. This project pairs a **small, coherent sovereign microkernel** (inspired by SQLite's architectural discipline) with an **open external ecosystem** of adapters, data streams, and integrations — so the core stays tiny, zero-dependency, auditable, and free of bloat while peripheral extensibility remains wide open.

## 1. Microkernel × Open Ecosystem Model

- **Microkernel Scope (maintainer-directed):**
  - Core architectural invariants (`00-principles/`, `01-memory/` `sb-mem-v2` + prefix SHA-256 integrity chain, `02-spaces/` recomputable views + `live-notes/` + code-locked AI authority, FTS5 + upper-space indexing, the 5 semantic MCP primitives across stdio / `--remote` / Streamable HTTP, privacy guards, and `lever_secondbrain.runtime.init`) are designed and evolved directly by the project maintainer to prevent architectural drift.
  - Because core design stays tightly scoped, **unsolicited pull requests adding new core features are not merged directly**. Instead, please open a **GitHub Issue / Design RFC** describing your real-world workflow, bottleneck, or proposed interface — strong real-world use cases directly inform official roadmap releases.
- **Contributions Warmly Welcomed in the Main Repository:**
  - Confirmed **bug fixes** with reproducible unit tests;
  - **Security & privacy patches** (see [`SECURITY.md`](SECURITY.md));
  - **Documentation, onboarding, and test improvements** keeping bilingual entrypoints aligned;
  - **Community ecosystem directory links** for verified external adapters (`secondbrain-adapter-<tool>`), life-stream exporters, or companion tools.
- **Head Adapters vs. External Satellite Ecosystem:**
  - **Core built-in reference adapters (in main repo):** Six mainstream agent hosts ordered by ecosystem reach (`claude_code`, `codex`, `agy`, `dsh`, `workbuddy`, `qwen`) plus general adapters (`apple_notes`, `markdown_archive`, `dialogue`, legacy `sb_day1`), and best-effort legacy adapters (`gemini`, `grok`) that never block core releases.
  - **Open satellite ecosystem (external repos & local plugins):** New adapters for health trackers, note apps, bookmark managers, financial exports, or niche AI hosts belong in independent repositories (recommended naming: `secondbrain-adapter-<tool>`) or drop-in `.runtime/adapters/<slug>.py` plugins — you keep full ownership and release cadence, verify contract compliance with `check-adapter`, and can submit a 1-line link to the community directory.

## 2. License & Contributor License Grant (`AGPL-3.0`)

- SecondBrain is licensed under the **[GNU Affero General Public License v3.0 (`AGPL-3.0`)](LICENSE)**.
- **License scope in practice:**
  - Running or modifying SecondBrain locally for your own personal use (without distributing it or offering it as a network service) carries **zero copyleft disclosure obligation**.
  - The `sb-mem-v2` Markdown format, CLI (`append` / `ingest-jsonl`), and MCP protocol are open process/protocol boundaries — independent external tools communicating across those boundaries remain separate programs.
- **Contributor License Grant (for patches submitted to this repository):**
  - By submitting a pull request or patch to this repository, you confirm that you have the right to contribute it and grant the project maintainer a **perpetual, worldwide, non-exclusive, royalty-free, irrevocable, transferable, and sublicensable license** to use, reproduce, modify, distribute, and relicense your contribution under `AGPL-3.0` or alternative/commercial licenses.

## 3. Hard Engineering Red Lines

1. **Zero third-party runtime dependencies:** Core code under `lever_secondbrain/` and `scripts/` must run on **Python 3.9+ standard library only** (macOS is the primary native development environment where the full test suite and benchmarks run natively; automatic push CI verifies Linux Python 3.9 & 3.12, Windows Python 3.12, and offline cleanroom Docker, with an independent manual macOS workflow at `.github/workflows/ci-macos.yml` to be merged back into automatic push triggers once new-organization macOS runner quota stabilizes). Only explicitly guarded optional imports (`try: ... except ImportError:`) in the approved whitelist (`tomli`, `zstandard`, `compression`) are allowed; `scripts/release_audit.py` enforces this via AST analysis.
2. **Pure ASCII filenames & public/private boundary:** All tracked paths must be pure ASCII and completely free of personal names, emails, private IPs, local paths, domain-specific profession leaks, or secrets.
3. **Plaintext Markdown source of truth:** Never require an external database daemon, cloud SaaS, or mandatory LLM API key for core capture, search, recall, backup, or MCP flows.
4. **Documentation language policy (English default, 1:1 EN/ZH bilingual symmetry):**
   - All repository documentation stays 1:1 bilingual with **English primary by default** (`README.md`, `docs/<NAME>.md`, `docs/archive/<NAME>.md`) and a matching **Simplified Chinese companion** (`README.zh-CN.md`, `docs/zh-CN/<NAME>.md`, `docs/archive/zh-CN/<NAME>.md`), each with a top-line language toggle and same-language body links.
   - Standard root meta-docs (`CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`) remain English-default. Symmetry, toggle headers, and zero stray `zh-CN/` body links in English docs are enforced automatically by `lever_secondbrain/tests/check_boundaries.py`.

## 4. Building an External Adapter or Local DIY Integration

Extend SecondBrain to any personal data source (notes, health metrics, media logs, or new AI hosts) via the 3-tier format-driven DIY interfaces (see [`docs/ADAPTER_AND_DIY_GUIDE.md`](docs/ADAPTER_AND_DIY_GUIDE.md) and [`templates/diy/`](templates/diy/README.md)):

1. **Tier 1 (zero code):** `python3 -m lever_secondbrain.capture.cli append ...`
2. **Tier 2 (any language):** pipe `sb-entry-v1` JSONL into `python3 -m lever_secondbrain.capture.cli ingest-jsonl`
3. **Tier 3 (local Python plugin / satellite repo `secondbrain-adapter-<tool>`):** drop a module in `.runtime/adapters/<slug>.py` and reference `adapter = "local:<slug>"` without touching `lever_secondbrain/capture/registry.py`.

Every built-in or external satellite adapter MUST satisfy the 4 contract invariants:
- Write exclusively through `lever_secondbrain.capture.writer` (`sb-mem-v2`), never by hand-formatting memory files.
- Produce stable, idempotent `entry_id` values (re-running writes 0 duplicates).
- Respect `privacy.py` protected paths, custom `.runtime/privacy_patterns.local.toml` rules, and `ai-stop` markers (0 leakage in `reader` and FTS5).
- Filter injected harness noise via `lever_secondbrain/capture/noise.py` if `source_kind == "stream"`.

Validate your adapter in an isolated sandbox before publishing:

```bash
python3 -m lever_secondbrain.capture.cli check-adapter <adapter> --sample /path/to/synthetic/sample --json
```

## 5. Pull Request Acceptance Checklist (Bugfix / Security / Docs / Directory)

Run all local gates before opening a PR:

```bash
python3 -m unittest discover -s lever_secondbrain/tests
python3 lever_secondbrain/tests/check_boundaries.py
python3 scripts/release_audit.py --json
python3 scripts/cleanroom_e2e.py --json
```

- [ ] Scope is a confirmed bug fix, security patch, documentation/test improvement, or verified community directory link.
- [ ] Pure Python 3.9+ stdlib only (`scripts/release_audit.py` AST check passes).
- [ ] Zero personal paths, emails, private IPs, or secrets (`check_boundaries.py` 0 errors, 0 quota warnings).
- [ ] Unit tests use 100% synthetic, anonymized fixtures and pass across platforms (GitHub Actions CI 100% green).
- [ ] Living docs (`docs/USER_MANUAL.md`, `docs/zh-CN/USER_MANUAL.md`, `docs/INTERFACES.md`, `docs/zh-CN/INTERFACES.md`, `CHANGELOG.md`) updated in the same PR when user-visible behavior changes.
- [ ] All relative Markdown links resolve cleanly (`release_audit.py` link check passes).
