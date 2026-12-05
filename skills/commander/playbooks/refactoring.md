# Playbook: Refactoring

Structure changes; behavior does not. If cleanup reveals a bug or missing feature, split it out (`bd create` in `.beads/` repos) and ship the structural change first against a pinned contract.

1. **Pick landing policy first.** Check repo landing mode (see `ship.md`) before the first edit.
2. **Pin the behavior contract.** Write a characterization test, snapshot, or equivalence script capturing current behavior before moving structure (typecheck and lint are not a pin). For UI refactors, capture baseline screenshots across component states and verify via image diff afterward — never edit the baseline to make a diff pass.
3. **Name the target shape.** If the reshape crosses module boundaries, read `~/.agents/skills/architect/SKILL.md`. Keep boring local code as-is unless reshaping eliminates branches or invalid states.
4. **Subtract before adding.** Read `~/.agents/principles/subtract-before-you-add.md`. Delete dead code, collapse one-caller wrappers, and drop redundant layers before introducing the new shape.
5. **Move in small green steps.** Keep the pin green at every step. For internal API reshapes, migrate every caller and delete the old API in one wave (no compatibility shims). Spot-check renames against strings, configs, and docs.
6. **Prove equivalence and reader-load drop.** Run the pin/equivalence check on the real artifact, then judge against `~/.agents/principles/minimize-reader-load.md`. If the diff did not lower reader load, revert it.
7. **Land via `playbooks/ship.md`.**

**Reply:** structure changed, behavior pin + equivalence result, reader-load delta, and any split-out follow-ups.
