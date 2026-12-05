# Playbook: Perf

Tie every performance claim and fix to a measurement on a representative workload. One spine that escalates cleanly from a single fix to a sustained hillclimb.

1. **Pick landing policy first** (see `ship.md`), then reproduce the complaint on a realistic workload. If no case reproduces it, fix the repro before optimizing.
2. **Establish a vetted baseline.** Read `~/.agents/principles/explain-the-number.md` and `~/.agents/skills/benchmark-checklist/SKILL.md`. Record the baseline number, spread, sample count, limiter (from a real profile/counter, not code inspection), and a green regression gate.
3. **Try the 7 performance mantras in cheapest-first order:**
   1. Don't do it (stop unused work).
   2. Do it, but don't do it again (cache/reuse).
   3. Do it less (batch, narrow scope).
   4. Do it later (defer off critical path).
   5. Do it when they're not looking (precompute/background).
   6. Do it concurrently (parallelize safe work).
   7. Do it cheaper (tighten algorithm/representation).
4. **Fast path vs. hillclimb escalation:**
   - **Target met in one fix:** re-measure with `benchmark-checklist`, confirm regression gate green, and land via `playbooks/ship.md`.
   - **Needs sustained improvement:** prove harness sensitivity on contrasting workloads, freeze the harness (median-of-N, printing error + work counts), open an out-of-tree log via `~/.agents/skills/show-me-your-work/SKILL.md`, and run the one-change keep/revert loop from `playbooks/figure-it-out.md` (commit kept wins by path; revert anything within noise or breaking correctness; push past the first plateau; stop at the agreed target or budget — report unmet targets explicitly).
5. **Land via `playbooks/ship.md`.**

**Reply:** metric + target, baseline → final (with run count, spread, limiter), kept vs. reverted attempts, and log/artifact path.
