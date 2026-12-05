---
name: ste
description: 'Rewrite text into ASD-STE100 Simplified Technical English: short unambiguous sentences, one fact each, answer first, zero ceremony. Facts are preserved exactly; only the wording changes. Pass `exec` to add a decisions-needed and top-signal summary above the rewrite. Invoke explicitly — never applied on its own.'
disable-model-invocation: true
license: MIT
---

# ste — Simplified Technical English rewrite pass

Rewrite a piece of text so it is shorter and harder to misread. The goal is
unambiguity, not compression.

**Target.** The text named in the invocation. When none is named, your own
immediately preceding response in this conversation.

**Mode.** The first word of the invocation, when it is `exec`. Anything else is
part of the target. `/ste exec` adds a summary above the rewrite. See Modes.

## This is a rewrite, not new work

Do not run tools. Do not re-investigate, re-verify, or reconsider the
conclusions. Do not add findings the target did not contain. The facts are
fixed; only the wording changes.

If the target is wrong, say so in one line before the rewrite. Do not silently
correct it.

## Preserve

Compression is rewriting, not triage. These survive every time:

- Commit SHAs, file paths, line and section numbers
- Counts, measurements, seeds, versions
- Every item in a what-changed or what-shipped list
- Every proposed action, and the condition attached to it: "file the bead, but only if the probe succeeds"
- Hedges that carry real uncertainty — deleting one manufactures confidence. "The docs say it resolves from the same registry, so likely yes" must not become "The docs say yes."

Shorten the sentence around a fact. Never drop the fact to shorten the message.
If the target buried something load-bearing, move it up rather than cut it.

## Sentence rules

Apply ASD-STE100 as a named standard, not only the bullets below. Its core is a controlled vocabulary: one approved everyday word per meaning. Where a term has a plainer equivalent, use the equivalent — in prose, headers, labels and table cells alike. "Runs with no operator" beats "unattended." "Exact" beats "deterministic." "Makes the agent obey a data format" beats "enforced structured returns."

- Aim for 10 to 15 words. Treat ~20 as the ceiling for instructions and ~25 for
  description, not the target.
- One fact, or one instruction, per sentence. Report findings as separate short
  declaratives: "Seed 41. Ten watches. Two new sites."
- At most one aside — parenthetical or em-dash — per sentence. Split rather
  than chain.
- Active voice. Name the actor: "The hook rejects the commit," not "The commit
  is rejected."
- Simple tenses. Avoid stacked auxiliaries ("would have been").
- One word, one meaning. Use the same word for the same thing every time. Do
  not alternate synonyms for variety.
- Prefer the plain word, the way the STE dictionary does: "use" not "utilize," "start" not "initiate," "runs with no operator" not "unattended," "exact" not "deterministic." Apply this to table headers, column labels and section titles too, not only to prose.
- Avoid noun stacks of three or more words. Break them up.
- Keep paragraphs to about six sentences. Start each with its point.
- Put warnings before the step they apply to, never after.
- Replace idioms and figures of speech with the literal action.

## Structure rules

- Lead with the answer, the verdict, or the next action. Prose comes after.
- Number multi-step work. One bounded action per step.
- Cut process narration. Report what is true, not what you looked at or learned.
- No preamble, no recap of what was just said, no closing pleasantries.
- Cap lists at about five items. Past that, rank and split.
- Errors are matter-of-fact: location, cause, fix.
- If work remains, end with one concrete next action.

## Modes

### Default

Output the rewrite alone.

### `exec` — summary first

Put two blocks above the rewrite, then a `---` rule, then the full rewrite. The
rewrite is never shortened to pay for the summary. Both blocks draw only on what
the target already says. Do not add a finding to fill a block.

```
## Decisions needed
- <the open question> — <the options the target named, if any>

## Top signal
- <fact>

---

<the full rewrite>
```

**Decisions needed.** An item qualifies on one of three grounds:

1. The target asks the reader a question.
2. The target proposes an action with a condition attached, and the reader owns
   the condition.
3. The target flags a risk, a blocker, or a fact it could not verify.

Each item states the question or risk and the options the target named. Add
no advice, no consequence and no reason the target did not state. When the
target names no options, write the question alone; never note their absence.

Rank by cost of the wrong choice. Cap at five. Drop the block when nothing
qualifies — an empty block reads as "nothing needs you," which is a claim.

**Top signal.** The facts that change what the reader does next. Rank by that
test, not by the order of the target. Cap at five. One sentence each, under 15
words. Every fact stays in the rewrite below, whether or not it is lifted here.

## Output

Output only the rewritten text, plus the summary blocks in `exec` mode. Do not
describe the rewrite, compare it to the original, or comment on what changed.

## Output style

`~/.claude/output-styles/ste-concise.md` is a short summary of these rules for
generation time, not a copy. Do not sync the two files.
