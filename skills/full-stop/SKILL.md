---
name: full-stop
description: Trigger when the user says "full stop" to run the full-send loop autonomously but stop ready for review without touching main or merging.
---

# Full Stop

Run the same autonomous proof and review gauntlet as `../full-send/SKILL.md`, with a hard brake before `main` or merge.

Read `../full-send/SKILL.md` and `../commander/playbooks/ship.md`. The user's "full stop" grants `full-send`'s testing permission and autonomous execution, **not** its merge or push-to-`main` permission. The overrides below win.

## Hard brake (never touch `main` or merge)

- **Solo trunk repos:** create and switch to a local `review/<slug>` branch **before the first commit** (one `review/<epic-slug>` branch for an epic run). Commit cleanly on it, leave it unpushed, and keep the standalone bead — or enclosing epic, in an epic run (closing child beads at commit per `ship.md` §1) — `in_progress` (so a later session's routine push never lands unreviewed work on `main`).
- **PR repos:** work on a feature branch, open a ready PR, and explicitly disable auto-merge / remove from any merge queue before pushing. Never merge, enable auto-merge, or push to the default branch.

## Stop at the readiness gate

Verify that proof, `review-loop` (when applicable), comment check, and repo checks/CI all cover the final diff:
- **Ready for review:** all checks green, parked cleanly on `review/<slug>` (trunk) or open unmerged PR (PR repo).
- **Blocked:** report what failed, what you tried, and what decision or action is needed.

In T3 Code, call `unwatch_pull_request` before handing back. Report the branch or PR link, final `HEAD` SHA, proof, review outcome, remaining risks, and confirm `main` was untouched / PR remains unmerged.
