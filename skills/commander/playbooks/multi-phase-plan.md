# Playbook: Multi-Phase Plan

Route by the requested deliverable: if the user asked for a plan only, deliver the plan and stop (even for a small change); if executing an already-approved plan, proceed without adding new checkpoints.

1. **Settle empirical forks first.** Resolve technical or UX unknowns cheaply via `playbooks/prototype.md` before locking phases. Ask the user only about product or preference calls no run can settle.
2. **Decompose into verifiable units.** Read `~/.agents/principles/sequence-verifiable-units.md`. Order riskiest unknowns and scaffolding first. Each unit names: dependencies, files touched, the one change it makes, and executable verification boxes (unit check + real-surface scenario + perf predicate where relevant).
3. **Write the plan in the repo's native tracker:**
   - **In `.beads/` repos:** create an epic + child beads with explicit `bd dep add` links and put the executable verification boxes in each bead's `--acceptance` field. Never write a separate markdown task checklist file (`bd prime` forbids it).
   - **Outside `.beads/` repos:** write a concise dependency-graphed markdown plan file with unit sections and verification checkboxes.
4. **Stop for go (when plan-only was requested).** Hand back the epic ID (or plan path), landing order, review-gated units, and anything still unproven. Wait for explicit go before implementing.
