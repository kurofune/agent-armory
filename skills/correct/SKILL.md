---
name: correct
description: Mine repeat mistakes from git history, reverts, and reviews and make each class impossible via architecture, types, lint, or tests.
disable-model-invocation: true
---

# Correct

When agents keep repeating the same mistake in a repo, change the repo so the next agent cannot make it. Assume every contributor sees only the files it opened, copies nearby examples, and takes the shortest path that compiles.

## 1. Find mistake classes

Read recent commits, reverts, review comments, agent instruction files, and workaround comments. Group recurring issues into classes (a class counts once it has happened twice).

## 2. Fix at the highest level that holds

1. **Architecture:** give each piece of state one owner and each task one supported path; hide internals so wrong imports fail; delete dead patterns agents would copy.
2. **Types, lint, or CI:** make the bad state unrepresentable in types, or add a lint/CI check whose error names the right API/file (for legacy-heavy repos, fail only when a diff introduces new occurrences).
3. **Behavior tests:** add or fix tests that fail when the real behavior breaks and survive internal refactors (`~/.agents/principles/test-behavior-not-implementation.md`).
4. **Docs / agent rules (last resort):** only for judgment calls no check can enforce.

## 3. Prove and maintain

Fix the highest-frequency classes now (one commit per class). Prove every new check fails against a real past mistake (reproduce or test on the bad pattern), and run the same command locally and in CI. If the repo tracks a rule-to-enforcement table in its `AGENTS.md`, update it and drop rules once the mistake can no longer happen.

**Reply:** each mistake class with evidence, enforcement level chosen, proof it catches the bad pattern, and why any higher level was not viable.
