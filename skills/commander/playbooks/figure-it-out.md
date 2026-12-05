# Playbook: Figure It Out

Escape hatch when no narrower playbook fits (large migrations, multi-part unknown shape, ambitious exploratory builds). Design an auditable workflow first, then drive it scientifically.

1. **Phase A — Frame.** State: (a) a falsifiable exit predicate (`~/.agents/principles/prove-it-works.md`), (b) quantified scope and known blockers, and (c) rigor level (gates and artifacts proportional to blast radius). For a multi-hour run with no approved plan yet, pause once to confirm framing.
2. **Phase B — Design the workflow.** Use `playbooks/multi-phase-plan.md`'s format (epic + child beads with `--acceptance` in `.beads/` repos; plan file elsewhere) — an approved plan serves as the checkpoint.
   - Build the verification harness and capture the pre-change baseline before touching code.
   - Run `~/.agents/skills/architect/SKILL.md` (or `arena`) only for one-way-door decisions.
   - Parallelize across worktrees only on clean seams; parent integrates.
3. **Phase C — Run the hypothesis loop.** Execute one verifiable unit at a time: state hypothesis → smallest change → verify against the real artifact → keep if it advances, revert in full if not. Verdicts are `VERIFIED`, `NOT VERIFIED`, or `INCONCLUSIVE` (never treat inconclusive as pass). If a gate is wrong, fix the gate in its own commit rather than routing around it.
4. **Phase D — Keep the audit trail.** Log every phase decision, kept/reverted attempt, and blocker via `~/.agents/skills/show-me-your-work/SKILL.md` in an out-of-tree TSV (`/tmp/<repo>-<slug>-decisions.tsv`) unless the user asks to commit the trail.
5. **Phase E — Verify whole, encode lessons, and land.** Check the full system against the Phase A predicate, encode any repeat failure structurally (`~/.agents/principles/encode-lessons-in-structure.md`), run the end-of-run audit in `show-me-your-work`, and land via `playbooks/ship.md`.

**Unattended runs:** In T3 Code, use `watch_pull_request` / `schedule_task` (or Claude `/loop` when available) for event/heartbeat wakes. Plain single-turn CLIs stop when a turn ends — do not promise autonomous overnight wakes where the host cannot wake you.

**Reply:** workflow designed, rigor level, exit predicate status, audit trail path (`Attention` section), and anything still open.
