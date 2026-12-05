---
name: how
description: Trace and explain how a subsystem works, runtime flow, or layer ownership from source.
disable-model-invocation: true
---

# How

Explore the codebase to answer "how does X work?" or "where should this live?" questions without editing code.

If the scope is ambiguous, state your interpretation and explore; the user can redirect.

1. **Explore in a read-only pass.** For broad subsystems, spawn one read-only subagent with `Read ~/.agents/skills/commander/worker.md before anything else.` and this brief (for small localized lookups, trace directly):
   > Write an architectural explanation for a senior engineer unfamiliar with this area: mental model, key entry points, runtime flow, ownership boundaries, and gotchas. Cite exact `file:line` for every claim; mark inferences. Read-only — edit nothing.
2. **Present.** Verify key citations against the tree if needed and deliver a concise, scannable explanation with clickable `file:line` references.
