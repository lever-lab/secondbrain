---
name: spec-handoff
description: >-
  Use when closing a pure architecture/design discussion window (to emit a
  structured closing summary without touching repo files) or when an execution
  window takes over a prior discussion from SecondBrain (to isolate raw chat
  noise via a disposable read-only subagent, compile a clean 6-part spec with
  Non-Goals, and pass a pre-flight alignment gate before coding).
---

# Discussion-to-Execution Pollution-Free Handoff

Chinese documentation: see `docs/zh-CN/`.

Applies to any software, AI, or operations project where design discussions happen in a separate window from engineering execution. Complements (never duplicates) `secondbrain` / `secondbrain-memory` for retrieval and your repository's Git/testing conventions.

## Mode A: Discussion Window Closeout (Exit Gate)

Use when wrapping up a read-only design session so a future execution window can resume accurately without re-reading noisy detours:

1. **Stay strictly read-only on project repos**: do not edit code or tracked docs inside a pure discussion window unless the user explicitly switches to execution mode.
2. **Emit one canonical closing summary block at the end of the chat**, with four sections:
   - **Session Coordinates**: date, current session ID, and topic keywords.
   - **Locked Decisions (What + Rationale)**: chosen design paired with its one-line "why" so execution agents do not silently redesign it.
   - **Rejected / Vetoed Paths (Non-Goals)**: rejected approaches and why they were rejected, blocking future agents from re-introducing them.
   - **Deferred / Open Candidates**: discussed options not yet scheduled or confirmed.

## Mode B: Execution Window Intake (Entry Firewall)

Use when starting implementation from an earlier discussion archived in SecondBrain:

1. **Context Firewall (do not pollute the main execution window)**:
   - Never dump a long raw multi-turn transcript into the main coding window.
   - Dispatch one disposable read-only subagent (e.g. a research subagent) preferring `secondbrain` (`sb_trace(mode="range")` / `sb_trace(mode="session")` when platform, session, or time window are known, or `sb_recall` -> `sb_trace(mode="get")` for verbatim verification), with `secondbrain-memory` CLI fallback (`query.cli range` / `state.cli query` -> `query.cli session`) when MCP is unavailable, to read the closing summary and verify only essential verbatim turns.
   - Return **only** a distilled **6-Part Execution Spec** and discard the raw transcript:
     1. **Goal & Background (Why)**: concrete problem being solved.
     2. **Locked Decisions (What + Rationale)**: final chosen design and reasoning.
     3. **Explicit Non-Goals & Rejected Paths**: forbidden approaches from the discussion.
     4. **Write Scope & Compatibility Floor**: target modules/files, forbidden paths, and compatibility constraints.
     5. **Automated Acceptance Criteria**: deterministic tests, boundary checks, and real-run verification commands.
     6. **Exact Provenance**: `01-memory` coordinates for complex clauses — drill into a single turn by coordinate only when genuinely blocked.
2. **Pre-Flight Alignment Gate (half-screen check before line 1 of code)**:
   - Before editing any file, present a concise check covering: (a) files/modules to change, (b) top Non-Goals red lines, (c) edge-case assumptions, and (d) exact verification commands.
   - Once confirmed, freeze scope for this milestone and execute end-to-end without mixing new divergent brainstorming into the active coding window.
3. **Clean Milestone Reset**:
   - After a milestone passes verification and lands, start a fresh window or compact context before the next unrelated batch so debugging logs do not leak forward.
