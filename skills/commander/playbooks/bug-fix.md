# Playbook: Bug Fix

Scientific discipline: every shipped line traces to runtime evidence. Revert refuted hypotheses; never ship speculative "might help" guards.

1. **Pick landing policy first.** Check repo landing mode (see `ship.md`) before the first edit so branch/trunk placement is right from the start.
2. **Reproduce on the real surface.** Drive the actual app/CLI/test surface until the bug fires. If it does not reproduce directly, tighten conditions or add temporary instrumentation until it does. Ask the user only if a stated technical boundary prevents reaching the surface.
3. **Binary-search the root cause.** Read `~/.agents/principles/fix-root-causes.md`. Check recent regressions with `~/.agents/skills/why/SKILL.md` if relevant. Form candidate hypotheses and run the split that cuts the most search space using runtime evidence until one mechanism survives.
4. **Apply the smallest root-cause fix.** If the fix crosses a module/function boundary, read `~/.agents/skills/architect/SKILL.md` first. Otherwise implement directly. Add a focused regression test that fails without the fix when the repo has a cheap local test path.
5. **Prove on the same surface.** Re-run the exact reproduction and confirm it passes. Wrong-surface or inconclusive output is not a pass.
6. **Land via `playbooks/ship.md`.**

**Reply:** broken behavior, root cause (`file:line`), fix, and failing→passing reproduction output verbatim.
