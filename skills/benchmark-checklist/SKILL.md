---
name: benchmark-checklist
description: Vet any measured performance number (limiter, tuning, limits, errors, repeatability, relevance, work-done) before trusting or reporting it.
disable-model-invocation: true
---

# Benchmark Checklist

Apply whenever producing or trusting a performance number (before/after fix, regression claim, hillclimb harness, or library/config comparison). Answer each question with evidence from a run, never from reading code.

For a quick ballpark, one run is allowed — still verify questions 4 and 7 and label it as one run. Never use a single-run ballpark to pick between competing options.

## Before running

- State the exact claim you plan to make (*"export is 30% faster at p50 on 60k rows"*).
- Read the measurement script: verify what it times, counts, and ignores.
- Check machine load (`uptime`, core count). If busy and unstoppable, interleave A/B runs and note it.

## The 7 questions

1. **Why not double?** Name the limiter from a real profile/counter run (CPU, profiler flamegraph, I/O wait, syscalls) taken in a separate un-reported run. Watch the load generator too.
2. **Was it tuned?** Run every side with production settings (release builds, production flags, batching, realistic cache warmth, matching data/versions). Fix untuned settings before comparing.
3. **Did it break limits?** Sanity-check arithmetic against disk/network bandwidth, core count, and Amdahl's law (removing a 10% phase yields at most ~11% speedup). A number past physical limits measured a cache, no-op, or bug.
4. **Did it error?** Count failures/non-2xx responses and validate output correctness. Errors and timeouts are often misleadingly fast or slow.
5. **Does it reproduce?** Run each side ≥5 times alternating (`A, B, A, B, ...`). Report median and range; a gap smaller than run-to-run spread is no measurable difference.
6. **Does it matter?** Measure the end-to-end user-visible path at realistic data size and concurrency alongside any microbenchmark.
7. **Did it even happen?** Confirm timed work actually executed and was consumed (watch un-iterated generators, un-awaited promises, JIT dead-code elimination, timeouts).

## Report

- Lead with verdict: `faster`, `slower`, `no measurable difference`, or `inconclusive`.
- Include unit, run count, median + range, and measured limiter.
- Mark `inconclusive` whenever the limiter is unknown, a side ran untuned, or questions 4 and 7 were unchecked.
- For `playbooks/perf.md`: vet the baseline before planning, and vet every hillclimb harness before freezing (printing error and work counts so each iteration checks 4 and 7 automatically).
