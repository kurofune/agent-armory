# Playbook: Feature

Own the shape, verification, and landing. Keep small/medium work in one owner; parallelize only across clean seams.

1. **Pick landing policy first.** Check repo landing mode (see `ship.md`) before the first edit.
2. **Trace and model the domain.** Trace the affected subsystem, then read `~/.agents/principles/model-the-domain.md`. Name the core data shape and organizing structure (state machine, typed model, registry/table) before writing logic.
3. **Shape boundary-crossing changes.** If the feature crosses module/API boundaries, read `~/.agents/skills/architect/SKILL.md`. If multiple valid shapes compete on a high-leverage boundary, escalate to `~/.agents/skills/arena/SKILL.md`.
4. **Choose execution topology.** Default to a single owner for coupled code. Fan out to parallel worktrees only when workstreams touch disjoint files/layers; workers commit to their branches only and the parent integrates, verifies the merged tree, and lands once.
5. **Build in verifiable units.** Implement cleanly, honoring the 5-case comment allowlist. Verify each unit as you go (`~/.agents/principles/prove-it-works.md`).
6. **Verify on the real surface.** Exercise the feature the way a user does (and inspect screenshots for visual changes).
7. **Risk-gated review.** Skip heavy review on small, low-risk diffs. For non-trivial, risky, or cross-cutting changes, run `review-loop` (or `council` for architectural decisions; `~/.agents/skills/interrogate/SKILL.md` for contested behavior).
8. **Land via `playbooks/ship.md`.**

**Reply:** what changed, key design choices (and tradeoffs if any), verification command + result, and landing state.
