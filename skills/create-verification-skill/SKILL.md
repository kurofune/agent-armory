---
name: create-verification-skill
description: Generate, prove, or maintain a project-local verification skill and feature map that drives the app like a user.
disable-model-invocation: true
---

# Create (or Maintain) a Verification Skill

Every serious project needs a scripted way to drive the real app and prove behavior. This skill creates a project-local verification skill under `.agents/skills/verify-<app>/` (or maintains an existing one when invoked with `maintain` / `"audit the verify skill"`). Write for a cold-start agent reading mid-task.

## Mode A: Create

### 1. Interview the repo, not the user
Answer from the codebase; ask the user only what cannot be observed:
- **Surface:** web UI, CLI/TUI, desktop, API, mobile, or library.
- **Run:** repo's documented dev/build command, ports, env vars, migrations, seed data, auth.
- **Drive:** existing harnesses first (Playwright, PTY/expect, curl/HTTP), then generic browser/CDP or PTY recipes.
- **Observe:** screenshots, terminal transcripts, response bodies, exit codes, DB/file side effects.
- **Isolate:** whether two instances can run side by side (if not, state explicitly to refuse double-driving a shared instance).

Fix or report a broken base build before generating.

### 2. Generate `.agents/skills/verify-<app>/SKILL.md`
Include valid YAML frontmatter (`name: verify-<app>`, concrete `description`) and grounded sections with zero placeholders:
- **Launch:** exact command reaching a *usable* state from an empty data dir (not just port-open) + readiness check + teardown.
- **Doctor:** one read-only health check ("is this instance worth driving?").
- **Drive:** real selectors/commands/routes from this repo (prefer ARIA/data attributes/commands over coordinates).
- **Evidence:** real user path, action + resulting state + side effects, named proof output path that survives cleanup.
- **Cleanup:** tear down only what you started (never `pkill` by broad name); keep evidence intact.
- **Helpers:** every helper script is executable and its exact invocation is documented in the body.

### 3. Seed the feature map
Create `.agents/skills/verify-<app>/features/README.md` (index) plus 3–5 user-facing feature files (`features/<feature>.md`), each with four H2s:
- `## Sub-features`
- `## How to get to it (user POV)`
- `## Driving it with <harness>`
- `## Gotchas` (if seed data lacks a precondition, fail and record it here — never weaken the journey).

### 4. Prove before handing off
Run the generated skill end to end once: launch → doctor → drive one mapped feature → capture evidence → cleanup → verify evidence still exists on disk. Fix any failure and clean up failed attempts too. An unexecuted skill is a draft.

---

## Mode B: Maintain (`maintain` / audit existing verify skill)

Edit **only** the verification skill's own directory (never edit product code during maintenance; report product regressions separately).

1. **Locate & index check:** find `.agents/skills/verify-*/` (or legacy `.cursor/skills/verify-*/`), verify `features/README.md` matches sibling files.
2. **Parallel source wave:** spawn read-only subagents per feature file to check source entry points, flag doc drift with `file:line`, and return one concise live recipe.
3. **Live pass (required even if source looks clean):** coordinator drives every mapped feature following the skill's Launch model, holding three invariants: (a) run Doctor before first drive and after any failure; (b) evidence survives cleanup; (c) clean up residue from every drive, including failed ones.
4. **Triage & report:** fix doc drift and harness gaps directly (re-proving harness fixes live); log product bugs separately without papering over them. Conclude with outcome: `clean`, `changed`, or `blocked`.
