---
name: interrogate
description: Run executable adversarial QA where only findings proven by running real code survive.
disable-model-invocation: true
---

# Interrogate

Adversaries try to break a change or design. A finding survives **only** when a run against real code proves it. Report verified findings; do not apply fixes.

## 1. Frame

Scope is what the user names, or the branch diff from its merge base through the working tree. Restate the intent in 1–2 concrete sentences from the user's request, commits, and PR/bead description. Ask only if the intent is genuinely ambiguous.

## 2. Fan out (dual transport)

Spawn 2–3 adversaries from distinct providers (via `orchestrator_capabilities` + `delegate_task` with `isolation: "worktree"` in T3 Code; or headless CLIs `claude -p`, `codex exec`, `gemini -p` on isolated `/tmp/interrogate-<slug>/adv-<n>/` worktrees outside T3; falling back to fresh same-family seats if only one provider is available). Copy uncommitted changes in scope into each worktree.

Every kickoff starts with `Read ~/.agents/skills/commander/worker.md before anything else.`, plus the scope, intent, and this brief:

> Break this change. Prove every finding with a real run against the actual code — a failing test, repro script, or command output showing the wrong behavior (for a design/plan, run a prototype or probe the live tree). Keep repros in your own worktree. Report each finding with: title, exact command, observed output, and expected output per intent. Omit anything you did not run (style, naming, speculative future risks). No findings is a valid result.

## 3. Verify & clean up

Re-run each reported command yourself. Keep a finding only when the output reproduces the failure and violates the stated intent. Drop the rest and merge duplicates sharing one root cause. Remove temporary `/tmp/interrogate-<slug>/` worktrees.

## Output

- **Intent:** restated intent.
- **Verified findings:** each with command, observed output, intent violation, and which adversary found it (or `"no verified findings"`).
- **Dropped:** count per adversary and why each was dropped.
