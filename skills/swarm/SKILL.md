---
name: swarm
description: Fan out N parallel workers across disjoint slices or a race and aggregate into one table.
disable-model-invocation: true
---

# Swarm

Fan out N parallel workers on **different** slices (audits, feature-map checks, parallel file sweeps) or a declared race, then drain and aggregate into one report. Never use `TodoWrite` in `.beads/` repos.

## Phase A: Frame

1. State the done predicate and the consolidated report shape.
2. Pick topology: **disjoint slices** (partition inputs cleanly), **race** (declare `first pass`, `rank all`, or `best-of` up front), or mixed.
3. Isolate writable workers: give each writing worker its own worktree or output path (`~/.agents/principles/separate-before-serializing-shared-state.md`). Workers commit to their own branches only; the parent integrates and lands.
4. For verification or measurement sweeps, pin the exact commit SHA and measurement method in every brief and require workers to echo both in their result.

## Phase B: Fan out (dual transport)

- **In T3 Code:** use native subagents for same-provider workers without custom settings/worktrees, or `delegate_task` (`mode: "async"`, `isolation: "worktree"` for writers) for cross-provider or isolated worktrees.
- **Outside T3 Code (Ghostty / Herdr / CLI):** use the harness's native subagent tool (or parallel headless CLIs on `PATH` for cross-family races; never split Herdr panes unasked).

Launch all N workers in one parallel turn. Line 1 of every brief is `Read ~/.agents/skills/commander/worker.md before anything else.`, followed by the standalone goal, exact slice, verification command, and required verdict (`PASS`, `ISSUES`, or `BLOCKED` with concrete evidence; workers reporting `ISSUES` list every defect they can prove). Proceed with N−1 if a worker drops out and record the gap.

## Phase C: Aggregate

Read terminal results. Reject any result missing its required SHA or method and respawn once; after a second miss, record a gap (a gap is never a pass). Never paste raw worker dumps.

## Phase D: Report

Return one consolidated table (`slice | verdict | evidence/one-liner`), issue list, gaps/dropouts, and race winner if applicable.
