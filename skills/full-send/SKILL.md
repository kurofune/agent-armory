---
name: full-send
description: Trigger when the user says "full send" to run autonomously end-to-end through proof, cross-model review, and landing.
---

# Full Send

The user is stepping away and wants this task finished end-to-end autonomously: implement, prove, review, and land. Never assume this grant unless the user explicitly requested "full send".

## Autonomy grant

- **Landing permission:** push to `main` (+ `bd sync` / `bd dolt push` when `.beads/` uses a Dolt remote) on solo trunk repos, or merge the PR once the gate passes on PR repos (including `--force-with-lease` on the task's own branch after rebasing).
- **Testing permission:** run whatever direct proof method the task needs (dev server, browser, simulator, CLI drive, screenshots) without stopping for ask-first rules. Still follow repo test commands and fixtures. Never bypass system/harness approval prompts or touch production/delete data.

## Steps

1. **Follow `../commander/playbooks/ship.md` §1** before the first edit to pick trunk vs. PR landing mode.
2. **Finish the smallest change** that meets the goal (following the matched Commander playbook if non-trivial).
3. **Prove every change** on the real surface (repro fail → pass, repo CI checks, visual check for UI). If you cannot prove it, stop and ask.
4. **Run cross-model review** via `../review-loop/SKILL.md` on non-trivial behavior changes (skip only for tiny mechanical edits where review adds no value, and note why).
5. **Land via `../commander/playbooks/ship.md`** (§2–§3): comment-diff-gated `no-comments`, explicit path staging, Conventional Commit, push trunk (or open PR, stay active with `watch_pull_request` in T3 Code / `gh pr checks --watch` in terminal, fix real CI/review findings with fresh proof, rebase if `BEHIND`/`DIRTY`, and merge when green).
6. **Report:** commit SHA or PR link, proof command + result, review outcome, and every judgment call made while the user was away.

## Asking the user

Ask only when genuinely blocked (cannot prove the change, merge gate cannot pass, irreversible action outside the grant, or materially ambiguous goal). Use the harness's question tool when available (`ask_question` / `AskUserQuestion`); in T3 Code, call `unwatch_pull_request` first. If no question tool exists, stop safely without pushing/merging and lead your final message with the question.
