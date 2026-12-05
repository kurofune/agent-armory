# Playbook: Investigation

Read-only diagnosis. Produce a cited explanation, forensics finding, or tradeoffs recommendation — no code edits.

1. **Trace the system.** For runtime/architecture questions, read `~/.agents/skills/how/SKILL.md`. For design rationale or regression history, read `~/.agents/skills/why/SKILL.md`.
2. **Forensics (when given a trace, profile, heap dump, or live symptom).** Capture or load the real artifact, parse large artifacts in a subagent (`~/.agents/principles/guard-the-context-window.md`), prove the mechanism (diff paired captures or probe live if needed), and map the hot frame/retainer back to `file:line`. Stop at diagnosis unless asked to fix.
3. **Verify before claiming.** Open every file you cite (`file:line`), mark inferences explicitly, and push back if the user's premise is wrong.
4. **Deliver the answer.** Use a clear structure (Overview / How It Works / Where Things Live / Gotchas) or a tradeoffs table + opinionated recommendation for decisions. Do not run `architect` or edit code; if a code change follows, re-route to `bug-fix.md` or `feature.md`.
