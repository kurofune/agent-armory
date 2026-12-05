---
name: review-loop
description: Trigger when the user asks for a "review loop" or "sol loop" to run a bounded cross-family static code review loop with anti-scope-creep discipline.
---

# Review Loop

Bounded cross-family static review loop before landing. Fix real bugs with the smallest change; push back hard against scope creep.

## Budget & ledger

- **Default:** 3 rounds max. Round 1 reviews the full scoped diff; later rounds check only changed code and open findings.
- **Extend to 5** only for security, auth, permissions, data loss, or state/concurrency while a `blocker` or `should` remains open with evidence, or when the user asks.
- **Stop early** if a round returns only `nit`s. Comment/doc/format-only edits need no follow-up round.
- Keep one ledger across rounds: stable ID (`S1`, `S2`, ...), severity (`blocker | should | nit`), status (`fixed | disagree | declined | resolved | still open`), and evidence.

## 1. Scope

Run `git status --short`. Do not stash or include unrelated edits. Compute one base SHA (`git merge-base HEAD origin/<default>` or `HEAD` for local-only uncommitted diffs) and reuse that exact diff scope every round. State intent and out-of-scope in 1–2 sentences and run covering checks before sending.

## 2. Dispatch a cross-family reviewer (dual transport)

Pick a strong model from a **different provider family** than your own:

- **In T3 Code (`delegate_task` available):** call `orchestrator_capabilities` once per thread, choose an available cross-family model (e.g., Codex `gpt-6.2-sol` / `gpt-6.2-astra` when running on Claude/Gemini, or Claude Opus/Fable when running on Codex), and start a fresh `delegate_task` (`role: "review"`, `mode: "async"`, new `clientRequestId` per round). Never reuse `t3_thread_send` for review rounds.
- **Outside T3 Code (Ghostty / Herdr / CLI):** run an installed cross-family headless CLI on `PATH` (`codex exec`, `claude -p`, or `gemini -p`) in a subprocess (never split Herdr panes unasked).
- **Single-provider fallback:** if no second provider is available or authenticated, do not dead-end — spawn a fresh-context same-family reviewer (native subagent or headless CLI) and label the report `same-family fallback`.

Do not edit scoped files while the reviewer runs. Pass this Round 1 brief (no parent history is inherited):

```text
Read ~/.agents/skills/commander/worker.md before anything else.
Review only. Do not edit, commit, push, comment on PRs, or spawn subagents.
Repo: <abs path> | Base: <sha> | Intent: <1-2 sentences> | Out of scope: <scope> | Checks: <results>
Inspect: git diff <base> [-- <paths>] and git status --short (read untracked files and surrounding context).
Find bugs, broken callers, and mismatches with intent. Skip style unless it hides a bug.
Hold to the smallest change; flag unneeded guards, helpers, or tests.
Severities: blocker = intended case wrong; should = real bug callers will hit within intent; nit = rare paths, small perf, extra compat, style.
Reply strictly with:
VERDICT: APPROVE or CHANGES
S1 [blocker|should|nit] <file>:<line> <claim>. Fix: <suggestion>
```

## 3. Triage findings

Verify every finding against the real source yourself. Downgrade out-of-intent edge cases to `nit`.
- **Agree:** apply the smallest fix (prefer deleting/narrowing over adding locks, caches, or options) and re-run checks.
- **Disagree:** record concrete evidence (`file:line`, test output).
- **Nit / out of scope:** decline in one line and list as a follow-up.

Check `git diff --shortstat <base>`. If review fixes bloated the diff, trim before the next round.

## 4. Next round or stop

Start another round only if budget remains and a `blocker`/`should` is open or behavior code changed. Send the original brief + ledger (`fixed:`/`disagree:`/`declined:` + evidence) + diff since the last round, asking the reviewer to mark each prior ID `resolved` or `still open: <reason>` and inspect only open IDs + changed code.

- **Approved:** `VERDICT: APPROVE` covering the current behavior diff with no open `blocker`/`should`.
- **Stuck / budget exhausted:** present both sides in 2–3 lines each and let the user decide (budget end is not approval).

Report: rounds run, reviewer model (noting `same-family fallback` if used), diff size before/after, fixed vs. declined findings, and final verdict.
