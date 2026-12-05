---
name: council
description: Trigger when the user says "council" to run a parallel multi-provider review or design feedback pass scored out of 10.
---

# Council

Run up to three strong models from distinct providers in parallel for independent code review or design critique.

## Before starting

Fix known issues and run relevant checks first so the council reviews current work (skip only if exploring replacements for code being discarded). Keep all council reviewers strictly read-only, and do not edit scoped files while any delegate is reading them.

## Dispatch (dual transport)

Pick one strong model from each distinct provider (e.g. Claude Opus/Fable, GPT Sol/Astra, Gemini Neon/Pro) at high effort — honoring any specific models the user named:

- **In T3 Code:** call `orchestrator_capabilities` once per thread, then launch one parallel `delegate_task` per model (`role: "review"`, `mode: "async"`).
- **Outside T3 Code (Ghostty / Herdr / CLI):** run available headless CLIs on `PATH` (`claude -p`, `codex exec`, `gemini -p`) in parallel subprocesses (never split Herdr panes unasked).
- **Missing-provider fallback:** if fewer than three distinct providers are available/authenticated, run all reachable distinct providers (adding a fresh-context same-family seat if only one provider exists) and explicitly report the missing seat(s) rather than silently substituting.

Include `Read ~/.agents/skills/commander/worker.md before anything else.` as line 1 of each brief, along with the full scope, intent, check results, and instructions to return concrete findings and (for code reviews) a score out of 10.

## Synthesize & iterate

- Verify each finding against the real code as results arrive; do not accept suggestions blindly or let reviews drive scope creep.
- If you fix agreed findings and want a follow-up check, start a fresh round (new `delegate_task`s in T3 Code).
- Summarize consensus findings, genuine disagreements, scores per round (`no score` if a delegate gave none — never invent one), and your recommended next step. On an open PR, add the compact score table to the PR description (never as a noisy comment).
