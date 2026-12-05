---
name: handoff
description: >
  Capture the current session's context so a future Claude Code conversation can pick up where this
  one left off. By default this produces a copy-pasteable kickoff prompt (no file written); pass the
  argument "file" to write a full handoff document to disk instead. Use this skill whenever the user
  says things like "prepare a handoff", "give me a prompt for the next session", "save context for
  next session", "write a handoff", "I'm wrapping up", "create a session summary", or anything
  suggesting they want to preserve conversation state for a future session. Also use it if the user
  says "hand off", "handoff", or "pass the baton".
---

# Handoff

Capture everything a future Claude Code session needs to continue the current work without losing
context. This skill has two modes.

## Modes

Parse the argument string into two parts: the **mode keyword** (only if the first word is `file`)
and the **focus text** (everything else). Then:

- **First word is `file` → File mode.** Write a full handoff document to disk (`HANDOFF.md`) and run
  the session feedback integration steps. This is the heavier, persistent artifact. Any words after
  `file` are focus text (see below) — e.g. `file focus on the timeline bug` means File mode focused
  on the timeline bug.
- **Anything else (including no argument) → Prompt mode (default).** Output a concise,
  copy-pasteable kickoff prompt directly in the chat. **Do not write any file.** This is for the
  common case: "give me a prompt I can hand to a new session to work on the next step." The whole
  argument is treated as focus text.

**Focus text**, when present, narrows what the handoff emphasizes — bias the content toward that
area, but still include anything else the next session genuinely needs to continue. Only the leading
`file` keyword switches modes; focus text never does.

## Safe pause (when stopping mid-task)

Before writing a handoff for in-progress work, leave the workspace quiet and durable:
- Finish or back out the current atomic step, and cancel any owned subagents or delegated runs.
- Never put a WIP commit on `main` (a later session's routine push would ship it). If dirty work must be preserved in git, commit it to an unpushed `wip/<bead-id>` (or `wip/<slug>`) branch; otherwise leave dirty paths listed explicitly.
- In `.beads/` repos, record current state in the active bead's notes.
- Include branch, `HEAD` SHA, dirty paths, active bead ID, last verified result, and the concrete first resume action in the handoff.

---

## Prompt mode (default)

Review the conversation and produce a single self-contained prompt that a fresh Claude Code session
can be started with. It should be focused on **what to do next**, with just enough context to act
immediately — not an exhaustive session log.

Output the prompt inside a fenced code block so it's easy to copy. Keep it tight. Use this shape:

```
We're continuing work on [project / area]. Here's where things stand.

Context: [2-3 sentences — what was being worked on and why, current state]

Already done: [the few things that matter for what's next, with file paths]

Your task: [the concrete next step(s), specific and actionable]

Watch out for: [any gotchas, decisions already settled, or constraints — only if relevant]

Relevant files:
- `path/to/file` — [what it is / its state]
```

Drop any section that has nothing meaningful to say. Be concrete — real file paths, function names,
and decisions, not vague summaries. The test: someone could paste this into a new session and start
working without asking follow-up questions.

After the code block, don't write a file and don't run the feedback-integration steps below.

---

## File mode (argument: `file`)

Create a markdown handoff document that gives a future Claude Code session everything it needs to
continue the current work.

### What to capture

Review the full conversation and distill it into these sections:

#### 1. Session overview
A 1-2 sentence summary of what this session was about.

#### 2. What was accomplished
Bullet list of concrete things that got done — files created, bugs fixed, features implemented,
decisions made. Be specific (include file paths, function names, etc.).

#### 3. What's still pending
Bullet list of tasks that were discussed or planned but not completed. Include enough context
that the next session can pick these up without re-deriving the plan.

#### 4. Key decisions and rationale
Any non-obvious choices that were made during the session and why. This prevents the next session
from relitigating settled questions or accidentally undoing intentional decisions.

#### 5. Relevant files
List the files that were created or modified, and any other files that are important context for
the pending work. Brief annotation of each — what it does, what state it's in.

#### 6. Gotchas and context
Anything the next session should know that isn't obvious from the code — quirks, workarounds,
things that were tried and didn't work, external dependencies, environment considerations.

### Output format

Use this template:

```markdown
# Handoff — [DATE]

## Session Overview
[1-2 sentence summary]

## Accomplished
- [item]

## Pending
- [item]

## Key Decisions
- **[Decision]**: [Rationale]

## Relevant Files
- `path/to/file` — [annotation]

## Gotchas & Context
- [item]
```

Replace `[DATE]` with the current date and time.

### Where to save

- Default location: `HANDOFF.md` in the project root.
- If the user specifies a directory, save it there instead.
- If a `HANDOFF.md` already exists, create a new file with an incrementing suffix:
  `HANDOFF-2.md`, `HANDOFF-3.md`, etc. Check which files already exist and use the next
  available number. Each session gets its own standalone file.

### Session feedback integration

After writing the handoff document, check if the project uses a session feedback workflow.
Look for a feedback file at `docs/current_session_feedback.md` (or a path specified in
the project's CLAUDE.md). If one exists and has content beyond a header template:

#### 1. Integrate feedback into design docs
- Read the feedback file
- For each item, identify which project design/architecture document it belongs to
  (check CLAUDE.md for the project's reference documents)
- **Actually update those design docs now** — add, modify, or replace the relevant
  sections so the docs reflect what was built or decided. Don't just create a mapping
  table for the next session. The design docs must be accurate when the handoff is done.
- If a feedback item describes something that was built, update the doc to reflect
  the current implementation (not the old design).
- If a feedback item is a future idea that hasn't been built, add it to the
  appropriate doc's "Open Questions" or future work section.
- After updating, add a brief **"Docs Updated"** note to the handoff listing which
  files were changed and what was updated.

#### 2. Archive the feedback file
Move the feedback file to `docs/archive/session-feedback-{DATE}.md` where `{DATE}`
matches the handoff date. Create the `docs/archive/` directory if it doesn't exist.

#### 3. Create fresh feedback file
Write a new feedback file at the same path with an empty template:
```markdown
# Session Feedback — [DATE]

Ideas, design insights, playtest observations, and future work items captured during
this session. At handoff, these get integrated into the project's design docs and
archived to `docs/archive/`.

## Design Decisions Made

## Immediate Next Steps

## Playtest Observations

## Future Feature Ideas
```

#### 4. Update project memory
If the project uses Claude Code's memory system, ensure the project state memory
reflects what was accomplished this session and what's next.

If no feedback file exists, skip these steps — they're opt-in per project.

---

## Writing style

Write for a future Claude session that has zero context about what happened. Be concrete and
specific — file paths, function names, error messages — not vague summaries. Keep it concise
but don't sacrifice clarity. The goal is that someone (human or AI) reading this can get up to
speed in under a minute and start working immediately.
