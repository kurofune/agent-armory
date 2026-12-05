---
name: architect
description: Sketch two competing types/boundary shapes before writing boundary-crossing code.
disable-model-invocation: true
---

# Architect

Before writing code that crosses a module, package, or API boundary:

1. Trace every caller and subsystem the change touches.
2. Sketch **two distinct shapes** (core types, signatures, state ownership, module boundaries).
3. Pick the shape where each piece of state has one owner, each task has one supported path, and callers need to know least. Prefer redesigning from first principles (`~/.agents/principles/redesign-from-first-principles.md`) over stacking workarounds.

For a large, high-leverage, or contested design where two shapes genuinely compete, read `~/.agents/skills/arena/SKILL.md` instead of sketching alone.
