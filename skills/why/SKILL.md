---
name: why
description: Explain why code or a threshold works a certain way from git history, PRs, and issues.
disable-model-invocation: true
---

# Why

Answer from the historical record, not guesses from current code: inspect the git commits (`git log -S`, `git log -L`, `git blame`), PR discussions (`gh pr list --search`), and bead/issue history that introduced and modified the target.

Cite what the authors actually wrote (commit SHAs, PR numbers, dates), mark your own inferences explicitly as inferences, and state plainly what the record does not answer.
