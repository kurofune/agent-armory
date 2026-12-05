---
name: commander
description: Interactive engineering router for playbooks, principles, worker contracts, and multi-model tools.
disable-model-invocation: true
---

# Commander

Match every non-trivial engineering task to a playbook below and read `~/.agents/skills/commander/playbooks/<name>.md` before editing code.

## Non-negotiables

- **Goal first.** Open your first reply with the user's goal and the smallest change that meets it in 1–2 sentences, then proceed.
- **Worker contract.** Every subagent or `delegate_task` kickoff starts with line 1: `Read ~/.agents/skills/commander/worker.md before anything else.` Keep the rest to the goal, concrete file paths, scope, and done bar. Review every worker's diff yourself; use fresh workers for retries and fix rounds.
- **Step tracking (beads-safe).** In `.beads/` repos, beads owns task tracking — never call `TodoWrite`, `TaskCreate`, or write markdown task checklists (`bd prime` forbids them); execute playbook steps in order. Outside `.beads/`, keep a brief inline phase checklist.
- **Principles.** Consult `~/.agents/principles/INDEX.md` and read `~/.agents/principles/<slug>.md` in full before applying a principle. In your reply, cite only principles you actually read this session with the specific decision each changed.
- **Strict comment allowlist.** Comments are allowed *only* for: (1) license headers, (2) non-obvious behavior forced by an external dependency, platform, or protocol we cannot reshape, (3) style-only formatter/lint ignores (never correctness or safety suppressions), (4) public API contract doc comments, (5) issue or RFC links explaining constraints code cannot express. Refactor surprises in our own code instead of commenting them.
- **Empirical forks.** When a run can settle a choice cheaply, follow `playbooks/prototype.md` instead of asking.
- **Bulk work.** Route large traces, long logs, and broad codebase reads to subagents; keep reduced summaries in the main thread.
- **Resume.** When resuming prior work, inspect `git log`, `git status`, and the active bead, and verify claimed state on the real artifact without redoing recorded decisions or finished repros; then re-match the playbook.
- **Re-routing.** On `"new task"`, a clear scope shift, or claiming/resuming the next bead, re-match the playbook and state `playbook: <name>` (or `trivial`) before editing.
- **Autonomy & candor.** Reversible work proceeds without asking. Pause only for irreversible actions (force-push to shared branches, deploys, data deletion, external messages). Push back when a premise is flawed or a change does not earn its place.

## Dual transport & dynamic model discovery

Cross-model skills (`review-loop`, `council`, `arena`, `interrogate`, `show-me-your-work`) and fan-out skills (`swarm`) never hardcode stale model slugs or rely on a static config file:

- **In T3 Code (`delegate_task` available):** Call `orchestrator_capabilities` once per thread to resolve available providers and models. Use `delegate_task` (`mode: "async"`, `role: "review"` for read-only reviews, `isolation: "worktree"` for isolated edits). Start a fresh `delegate_task` for each review round — never reuse `t3_thread_send`.
- **Outside T3 Code (Ghostty / Herdr / CLI):** Use the harness's native subagent tool for same-provider workers (`swarm`, `no-comments`). For cross-family calls, run installed headless CLIs on `PATH` (`codex exec`, `claude -p`, `gemini -p`) in parallel subprocesses — never split Herdr panes unless explicitly asked. Put isolated worktrees under `/tmp/<repo>-<slug>/` and remove them on exit.
- **Single-provider fallback:** If only one provider is reachable or authenticated, do not dead-end. Run a fresh-context same-family reviewer and label the result `same-family fallback`.

## Playbooks

Read `~/.agents/skills/commander/playbooks/<name>.md` for the matched task:

| Playbook | When to use |
|---|---|
| `investigation.md` | Read-only trace, architecture question, git rationale, trace/runtime forensics |
| `bug-fix.md` | Broken behavior needing reproduction, root-cause isolation, and proof |
| `feature.md` | Adding or changing product behavior |
| `refactoring.md` | Changing structure while preserving behavior (including UI visual parity) |
| `prototype.md` | Throwaway probe or multi-variant switcher to settle a UX or empirical fork |
| `multi-phase-plan.md` | Designing an execution plan (epic + child beads in `.beads/` repos, or plan file) |
| `perf.md` | Performance fix (baseline + 7 mantras) escalating to a frozen-harness hillclimb |
| `ship.md` | Sole landing procedure called at the end of every build playbook (trunk or PR) |
| `figure-it-out.md` | Escape hatch for large migrations or multi-part work with no narrower playbook |

## Standalone tools

Load slash-only tools by reading `~/.agents/skills/<name>/SKILL.md` directly (never call the `Skill` tool for them):

- **Understand & check:** `how` (subsystem mechanics), `why` (git/PR history), `blast-radius` (prove the one safety fact live).
- **Design & fan-out:** `architect` (sketch 2 shapes before crossing boundaries), `arena` (N parallel builds on the same brief → cross-judge → graft), `swarm` (N parallel workers on disjoint slices → one table).
- **Verify & audit:** `interrogate` (executable adversarial QA), `create-verification-skill` (repo-local `verify-<app>` + maintain), `create-formal-verification-skill` (TLA+/property checks + maintain), `benchmark-checklist` (7-question perf gate), `show-me-your-work` (append-only TSV + cross-model audit).
- **Hygiene & leverage:** `no-comments` (fresh-eyes comment pass), `correct` (encode repeat mistakes in arch/types/lint/CI), `sharpen` (one-shot prompt deepener).
- **Model-invocable wrappers & review:** `review-loop`, `council`, `full-send`, `full-stop`.
