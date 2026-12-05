---
name: arena
description: Spawn N parallel builds on the same brief in isolated worktrees, cross-judge, pick a base, and graft the best pieces.
disable-model-invocation: true
---

# Arena

Run N independent candidates against the **same** contract when a single first attempt could lock in the wrong shape. Track phases inline (or on the active bead in `.beads/` repos — never `TodoWrite`).

## Phase A: Frame

1. State the exact artifact each candidate must produce.
2. Write a 3–6 criterion rubric for judging in Phases C–D. Hold the rubric back from candidates (candidates only see the organic task prompt).
   - **Blinded comparison mode (optional, when comparing variants/prompts):** omit meta words (`eval`, `judge`, `rubric`, `candidate`, `arena`, `benchmark`) from candidate prompts and paths, never tell candidates other candidates exist, and label outputs neutrally (`A`, `B`, `C`) for the judge.
3. Choose N runners (default 2–3 distinct providers via the dual transport in `../commander/SKILL.md`: `orchestrator_capabilities` + `delegate_task` with `isolation: "worktree"` in T3 Code; headless CLIs `claude -p`, `codex exec`, `gemini -p` in `/tmp/arena-<slug>/candidate-<n>/` worktrees outside T3; or fresh same-family seats if only one provider is reachable).
4. Isolate every candidate in its own worktree or `/tmp/arena-<slug>/candidate-<n>/` directory (`~/.agents/principles/separate-before-serializing-shared-state.md`).

## Phase B: Fan out

Launch all N candidates in parallel. Every kickoff starts with `Read ~/.agents/skills/commander/worker.md before anything else.`, plus the shared task, grounding paths, output location, and a request for a short rationale listing alternatives rejected. If a candidate drops out, proceed with N−1 and note the dropout.

## Phase C: Cross-judge

After candidates finish, spawn one read-only judge from a different provider family than yours (or `same-family fallback` if unavailable). Give the judge the rubric and all candidate artifacts by neutral label (`A`, `B`, `C` — never model names) to score criterion by criterion and recommend a base.

## Phase D: Pick a base

Read every candidate end to end yourself and score against the rubric. Compare with the cross-judge; resolve any disagreement by reading both rationales. Favor the base a future maintainer can extend most cleanly without breaking invariants (ties go to the cleaner boundary / smaller API).

## Phase E: Graft

Inspect each losing candidate once for 1–2 high-value ideas worth porting into the base. Fold grafts in by hand so the result stays coherent under one mental model (never mechanically paste). If candidates converge on one shape, ship the consensus without grafting; if they diverge wildly, Phase A was under-specified — reframe and re-run.

## Phase F: Verify & clean up

Verify the synthesized artifact on the real surface (`~/.agents/principles/prove-it-works.md`) and remove any temporary `/tmp/arena-<slug>/` worktrees.

**Output:** synthesized artifact + concise synthesis note (base chosen and why, cross-judge verdict, grafts taken with source labels, rejected ideas, dropouts/convergence, and verification result).
