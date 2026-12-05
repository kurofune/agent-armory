---
name: no-comments
description: Run a fresh-eyes Comment Reaper pass on the diff to remove redundant comments and reshape workaround code.
disable-model-invocation: true
---

# No Comments

Run a fresh-eyes pass using `comment-reaper.md` against the scoped files or diff (default: current diff against base branch / `HEAD`, including working tree).

## Fast exit gate

Check whether the scoped diff adds any comment lines or lint/type suppressions. If it adds **zero** comments or suppressions, skip spawning the reaper and report `no-comments: n/a (0 added comments)`.

## Steps

1. **Spawn Comment Reaper.** Launch one fresh-context subagent (native subagent or `delegate_task`) whose kickoff is:
   - Line 1: `Read ~/.agents/skills/commander/worker.md before anything else.`
   - Line 2: `Read ~/.agents/skills/no-comments/comment-reaper.md and apply it to: <scope>.`
   Do not restate its rules.
2. **Audit its report and diff.** Reject any application-code edits, scope escapes, or deletions of valid 5-case keep-list comments. Keep reshape (`MUST KILL`) flags on our-code surprises and correctness/safety suppressions actionable — do not restore those comments. For ambiguous `IMPORTANT` / `do not remove` claims, trace the symbol or check `~/.agents/skills/why/SKILL.md`. If the reaper violated its contract, revert and rerun once with the violation named; reject a second violation and report `no-comments` failed.
3. **Fix accepted `MUST KILL` flags.** Fix trivial issues directly (delete dead path, rename, drop unused param, fix underlying lint/type error). If fixing a flag crosses boundaries, read `~/.agents/skills/architect/SKILL.md` once for the accepted set before editing. Never widen scope or bolt on symptom guards.
4. **Handle constraint comments (`do not remove`, `must stay in sync`).**
   - Keep only proven external constraints we cannot reshape.
   - For internal constraints: if a cheap in-scope type, runtime assertion, or unit test enforces it cleanly, encode it and delete the comment.
   - If enforcing it is out of scope or non-trivial: in interactive mode, offer the encoding option; in unattended runs (`full-send` / `full-stop`), never block waiting for approval — delete the prose alibi (or keep only if genuinely unsafe to remove) and report the unenforced constraint explicitly in your final report.
5. **Report:** comments deleted, any restored keeps with proof, `MUST KILL` fixes applied, constraints encoded, and any open unenforced constraints.
