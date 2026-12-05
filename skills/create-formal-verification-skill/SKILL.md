---
name: create-formal-verification-skill
description: Generate, prove, or maintain a project-local formal verification skill (TLA+, property-based, or code verifier) for high-stakes invariants.
disable-model-invocation: true
---

# Create (or Maintain) a Formal Verification Skill

Formal verification checks every reachable state or input within a stated bound — ideal for concurrency, leases, retries, state machines, parsers, and unsafe code where tests miss rare interleavings. Creates `.agents/skills/verify-<area>/` (or maintains an existing one when invoked with `maintain` / `"is the model still true to the code"`).

## Mode A: Create

1. **Choose the target from code.** Pick the highest-harm invariant that tests rarely reach (or start from the area/bug the user named).
2. **Let the question pick the tool.**
   - Bad event interleavings / protocol races → model checker (TLA+ default across languages).
   - Code-level invariants across all inputs (memory safety, overflow, parser/data invariants) → code verifier or property-based testing against real code.
   - Prefer tools developers can install and run locally; state why you picked it.
3. **Quality bar:**
   - **True to the code:** every model action maps to real `file:line` and matches real atomicity boundaries.
   - **Able to fail:** demonstrate each property failing on a scratch broken mutation (removed check or reordered step).
   - **Findings stay findings:** if current code violates the property, report the counterexample in code terms — never weaken the property to make it pass, and do not edit product code unless asked.
   - **Honest scope:** state exact bounds, assumptions, and what is excluded.
   - **Readable & cheap:** plain-English property + harm sentence, one reproducible command, recorded covered files + sync commit SHA.
4. **Generate `.agents/skills/verify-<area>/SKILL.md`** with YAML frontmatter, covered files + sync commit SHA, exact run command, how to distinguish real bugs from modeling errors, and how to advance the sync commit only after confirming alignment.
5. **Prove before handing off.** Follow the generated skill cold on a scratch mutation that breaks the property, confirm it catches the break, revert the scratch change, and re-confirm the baseline result.

---

## Mode B: Maintain (`maintain` / sync after code changes)

Edit only verification artifacts (models, harnesses, properties, verify skill) — never product code unless asked.

1. **Run as-is** to establish baseline (a pass may describe stale code).
2. **Diff covered code** from the recorded sync commit to `HEAD` (including moved/renamed functions and new writers to guarded state). Classify each change: *no effect*, *model drift*, *intentional promise change* (requires cited evidence), or *possible broken promise*.
3. **Update from code, not from results.** Re-align the model/harness to the real code before rerunning.
4. **Rerun & judge:**
   - **Pass:** inject a scratch break on the new code to confirm the check can still fail, then revert the break.
   - **Fail:** replay the counterexample against real code step by step. If impossible in code, fix the model; if reachable, report the bug with introducing commit, plain-English step sequence, and harm.
5. **Update sync commit & report** each check's outcome (`in sync`, `updated`, `bug`, or `blocked`), mutations tested, and remaining uncovered scope. Keep verification updates in their own commit.
