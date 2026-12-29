---
name: cognition-extract
description: Run Personal Cognition extraction via a host coding agent subscription using the prepare/apply CLI contract (light MAP, strong REDUCE), keeping vault writes under deterministic verification.
---

# Cognition Extract (Dual-Mode Skill)

Use this skill only when explicitly running Personal Cognition extraction for a date window (do not trigger during normal memory lookups).

## Mode A — Standalone API (default scheduled runner)

```bash
python3 -m lever_secondbrain.knowledge.cli extract --from <YYYY-MM-DD> --to <YYYY-MM-DD>
```

Add `--full-backfill` for explicit windows ending before yesterday or spanning longer than a rolling week.

## Mode B — Agent-Hosted Subscription (`prepare` -> MAP/REDUCE -> `apply`)

Compatible hosts include Antigravity, Claude Code, Codex, or any agent environment that can run parallel light-model MAP calls and one strong-model REDUCE call.

1. **Prepare sanitized inputs** into a new or empty directory outside the repository and `vault/`:
   ```bash
   python3 -m lever_secondbrain.knowledge.cli prepare --from <YYYY-MM-DD> --to <YYYY-MM-DD> --out <tmp_dir> [--full-backfill]
   ```
   - `prepare` uses two-track read-time projection: primary `user`/`note` entries stay full-length, adjacent preceding `assistant` turns are relabeled `assistant_context` (short snippet), and `import`/`record` are excluded.
   - MAP prompts carry only exclusion feedback + a compact formal catalog; `context.md` and `prompts/reduce-template.txt` carry the full compact index plus budget-bounded deterministic full-text recall of the most relevant formal pages.
2. **Verify zero drops & budget**: read `<tmp_dir>/manifest.json` and confirm `entries_dropped == 0` and `all_chunks_within_budget == true`. Inspect `context_stats` (`truncated`, `feedback_truncated`, `hypotheses_omitted`, `formal_omitted`) and `reduce_candidate_budget_chars`. If `entries_used == 0`, skip model calls and write `{}` to `<tmp_dir>/result.json`.
3. **Run model passes**:
   - When `manifest.mode == "single"`, send `prompts/single-system.txt` and `prompts/single-user.txt` to a strong model (`prepare` automatically falls back to `map-reduce` whenever single-pass context would be truncated).
   - Otherwise, run light-tier parallel MAP passes using `prompts/map-system.txt` with each path listed in `manifest.prompts.map_users` (never glob `map-chunk-*.txt`), merge their `candidates` arrays into one JSON array, then run one strong-tier REDUCE pass using `prompts/reduce-system.txt` and `prompts/reduce-template.txt` (replacing `<INSERT_CANDIDATES_JSON_ARRAY>`).
   - If the merged `candidates` JSON exceeds `manifest.reduce_candidate_budget_chars`, deduplicate or trim verbose candidate `premises`/`boundary`/`text` fields first—or split the window into smaller date batches—before invoking REDUCE so the compact index stays intact within the prompt window.
   - Respect 0..N quality bar, exact `01-memory` source coordinates, one core judgment per formal page, and no fixed expiry.
   - Every `formal_add`, `hypothesis_add`, `promote`, and `revise` entry must cite at least one `user` or `note` coordinate (`assistant_context` alone is rejected by `apply`). For `revise`, supply updated `judgment` (defaults to `now`) and optional `premises`/`boundary` so head fields and revision trail stay synchronized.
4. **Write & apply atomically**: save the final JSON object to `<tmp_dir>/result.json` (beside `manifest.json`, or pass `--manifest <tmp_dir>/manifest.json`), then run:
   ```bash
   python3 -m lever_secondbrain.knowledge.cli apply --from <YYYY-MM-DD> --to <YYYY-MM-DD> --input <tmp_dir>/result.json [--manifest <tmp_dir>/manifest.json] --executor agent-hosted
   ```
5. **Check receipt & clean up**: verify `entries_dropped == 0`, check `cursor_status` (`partial` means new primary entries arrived after `prepare` and need a follow-up run), inspect `applied`/`skipped`, and delete `<tmp_dir>`.

Do not edit `vault/` files directly; `apply` enforces snapshot binding, primary-source attribution, coordinate verification, privacy gates, deduplication, cursor updates, and `jobs_status.json` recording.

## Low-Frequency Horizontal Consolidation (Manual Only)

```bash
python3 -m lever_secondbrain.knowledge.cli consolidate --dry-run --json
python3 -m lever_secondbrain.knowledge.cli consolidate --write-moc --json
```

Generates or refreshes the read-only topic index (`topic-index.md` / localized equivalent) and reports duplicate/conflict candidates for manual review without ever modifying formal cognition pages.
