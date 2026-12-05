---
name: blast-radius
description: Look past grep to find what a change could break downstream and prove the single key safety fact live.
disable-model-invocation: true
---

# Blast Radius

Find what a change could break somewhere else before it ships. Listing grep callers is not the job — the job is what grep misses and proving the one safety fact by running real code.

## Confidence ladder (push the key safety fact as far down as is cheap)

1. Claimed in prose — worthless alone.
2. Pointed at a real `file:line` (or pinned dependency source).
3. Traced the failure path step by step to show it cannot reach.
4. Executed a script or test against the real code/library that fails loud if wrong.
5. Reproduced in the running app.

## Steps

1. **Read the change.** Inspect the diff, added/changed/deleted symbols, and implicit behavior changes.
2. **Find the one fact it is safe because of.** Most risky-looking diffs hinge on a single invariant (e.g., *"only drops already-dead cache entries"*). Focus here rather than a speculative laundry list.
3. **Look where grep stops.** Inspect pinned dependency source, teardown/lifecycle timing, wire formats (JSON/RPC/DB schemas), cross-language consumers, env vars, feature flags, and callers three hops downstream.
4. **Prove the safety fact live.** Run a small script or test against the real code/library and paste the output.
5. **Escalate wide diffs.** For large or high-stakes changes, run `~/.agents/skills/arena/SKILL.md` to combine blast-radius analyses across models.

## Reply

- **What it does:** including non-obvious behavior changes.
- **The one safety fact:** stated clearly, ladder level reached (1–5), and proof output (or marked `UNPROVEN`).
- **Confirmed risks:** failure mode, `file:line`, likelihood/impact, and repro proof.
- **Cleared:** what you checked and why it is safe.
- **Before landing:** cheapest check or repro script that guards the real risk.
