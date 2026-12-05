---
name: show-me-your-work
description: Keep an append-only TSV decision trail for long or multi-phase runs, plus an end-of-run cross-model audit.
disable-model-invocation: true
---

# Show Me Your Work

Keep one append-only TSV decision log for ambitious, iterative, or unattended runs so a reviewer can audit every fork, revert, and proof pointer in seconds.

## Where it lives

Keep the log **outside the git tree** by default (`/tmp/<repo>-<slug>-decisions.tsv`) so routine staging never accidentally commits scratch logs. Commit it into the repo only when the user asks or a PR reviewer genuinely needs the trail attached.

## Format & helper

Use `~/.agents/skills/show-me-your-work/scripts/log.sh <logfile> <phase> <decision> <why> <evidence> <result>` (header template in `references/decision-log-template.tsv`). The helper timestamps UTC ISO-8601, initializes the header on first write, strips stray tabs/newlines, and escapes spreadsheet formula prefixes (`=`, `+`, `-`, `@`).

Columns:
- **ts** — UTC ISO-8601 timestamp.
- **phase** — phase or workstream (use `start` only for the first row written by a new/resumed session appending to an existing log).
- **decision** — concrete action or fork chosen (one plain sentence).
- **why** — plain-English rationale.
- **evidence** — resolving pointer (`commit SHA`, `file:line`, trace/screenshot path, command) — never a paragraph.
- **result** — outcome or predicate state (`tests green`, `reverted`, `INCONCLUSIVE`, `open`).

**Rules:**
- Append-only: never edit or delete past rows; supersede a wrong call with a new row.
- Log meaningful checkpoints only: framing, baseline, unit landed/reverted, blocker surfaced, gate fixed.

## End-of-run audit (harness-agnostic)

Before handing back:
1. **Self-check against ground truth:** inspect the log alongside `git log`, `git status`, and every referenced artifact path (plus the session transcript if the host harness exposes one). Verify each row maps to a real action and every evidence pointer resolves. Append superseding rows for any inaccurate entry or unlogged pivot.
2. **Cross-model audit (dual transport):** spawn one read-only reviewer from another provider family (`orchestrator_capabilities` + `delegate_task` in T3 Code; headless CLI `codex exec` / `claude -p` / `gemini -p` outside T3; or `same-family fallback` if only one provider exists). Pass the log path, `git log` / diff summary, and artifact paths. Ask it to flag:
   - Decisions with weak or missing evidence.
   - Claims of verification lacking real output.
   - Risky or scope-creeping shortcuts.
   - Blind spots a human skim would miss.

End your final reply with an **Attention** section:
```text
Attention
reviewed by <model> (or <model> — same-family fallback)
- <row/moment>: <flag> (or "No flags")
```
