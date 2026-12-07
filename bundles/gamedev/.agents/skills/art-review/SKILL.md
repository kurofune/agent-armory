---
name: art-review
description: Run blind cross-model art review (stage 7 of asset-pipeline) on a study asset, scene feature, or look before the user approves it, or calibrate reviewers against known-bad canaries.
---

# Art review

Stage 7 of `asset-pipeline`, run on the build the user picked before final approval. Enter after stages 0–6 are complete
(locked plate, targets, green machine gate, and a written gap with no blocker). Final approval (`ready`) requires both
the machine gate and this review to pass; WIP previews during the inner loop do not. Only the user approves an asset; never
write an approval record yourself.

**The plate is the bar.** Judge every build against its locked plate, never against a previous round or score. Where a
plate shows a subject, the plate outranks general style words.

Read the repo's art profile (`docs/asset-pipeline.md`) for commands, paths, deciding/advisory seats, and the exact bar.

## Steps

1. **Machine gate.** Confirm the repo's full automated gate and stage-1 targets pass with the asset registered as
   `study`.
2. **Packet.** Assemble one blind folder holding, for each candidate under an untraceable code:
   - plate crops beside engine crops at the same angle and pixel scale for each defining feature;
   - the game-size view (and motion frames at target frame rate for animated subjects);
   - every side a player can see, including from above and from below;
   - construction alone in plain neutral material (no colours/textures, lit to reveal planes and creases);
   - engine views under the fitted plate rig and under the game's own light when the profile's bench supports both, with
     any lighting delta noted;
   - `prompt.md` built from `review-prompt.template.md` (beside this file) filled from the profile, carrying the full
     bar **and the subject's `settled.md` decisions verbatim**. Only the user waives a blocking line, in words.
   Use the profile's review tool when present; otherwise assemble the packet by hand with the same sheets and template.
   Put multiple builds of the same subject side by side in one packet (a bake-off), recording each as its own round.
   - **Canaries:** freeze every build the user rejects as a known-bad canary of its subject. Hide one canary in one round in
     three alongside builds of its own subject only; calibration hides all of them.
3. **Blind reviewers in parallel.** Dispatch fresh, read-only tasks from different model families that never saw the
   build, using the deciding seats named in the profile (default: `claudeAgent` `claude-fable-5-2` effort `high`, and
   `codex` `gpt-6.2-astra` reasoningEffort `high`; a fresh task of the builder's own model may sit in its family's seat,
   or a substitute of the seat's own family may take it, e.g. `claude-opus-5-5` for Fable, `gpt-6.2-sol` for Astra).
   The repo's `art/reviews/rubric.json` holds the seat names. Advisory seats (e.g. `gemini-4-neon`,
   `claude-sonnet-5-5`) sit during calibration, splits, or blind rankings: recorded and voided by canaries, never
   deciding.
   - Prompt each reviewer with only:
     `"Read <packet folder>/prompt.md and follow it. Read only files in <packet folder>. Answer with only the JSON it asks for."`
   - Never disclose asset IDs, build routes, prior verdicts, or which code is a canary.
4. **Record.** Save each JSON response. Reject malformed or off-rubric answers and re-run that seat with a fresh task.
   Void any reviewer that passes a canary. A round passes only on a valid vote from every deciding seat: with a seat
   void or empty the tool records `invalid`, so replace that seat and run a fresh packet. Write and commit one round
   file per asset where the profile stores reviews.
5. **Loop or hand off.**
   - **Blocked:** follow `asset-pipeline` ("Briefing a builder"): a settled decision or stage-1 target outranks a
     finding, the verdicts go word for word to the subject's builder (a fresh one only under its handoff conditions),
     and a fault shared across builds is fixed once. Drop routes that fall clearly behind, then run a fresh packet and
     fresh reviewers. Stop after five blocked rounds and report to the user why the asset cannot reach the bar.
   - **Passed:** present the asset to the user in the engine where the profile specifies approval.

## The bar

Defined in `docs/asset-pipeline.md` in three parts:

- **First question (game-size view alone, before any reference):** what the render reads as, chosen from a short list of
  named answers. Only the game's target answer passes.
- **Scored lines (0–3 each):** with per-line pass thresholds (the lines carrying the game's core look require 3).
- **Findings (`blocking` or `polish`):** any `blocking` finding blocks regardless of numeric scores.

## Calibration

Before trusting a reviewer—and after changing a model seat or the rubric—run a packet with every frozen canary of the
subject beside the candidate. Every reviewer must block every canary; replace any seat that passes one and calibrate
again.

## Shared review tool

Hooked game repos symlink `.agents/skills/art-review/scripts/review.py` (pure Python stdlib, `uv run`-ready). Keep the
game's rubric, seats, and paths in a per-repo `art/reviews/rubric.json` (`game`, `style`, `sheets_description`, `first`,
`lines`, `reviewers`, `substitutes` (each mapped to the seat of its own model family), `advisors`, optional
`prompt_template`), then run:

- **Assemble blind packet (directory captures):** `uv run .agents/skills/art-review/scripts/review.py packet --rubric art/reviews/rubric.json --candidate <id>=<sheets-dir> [--subject <ref-dir>] [--settled <settled.md>] [--canary]`
- **Assemble blind packet (engine sheets hook):** pass `--sheets-cmd "<cmd with {asset} {out} {title} {ref_from}>" --asset <id>` (or import `create_packet` / `record_round` directly from a thin repo wrapper).
- **Record verdicts:** `uv run .agents/skills/art-review/scripts/review.py record --rubric art/reviews/rubric.json <packet> <reviewer>.json...`
- **Freeze a rejected canary:** `uv run .agents/skills/art-review/scripts/review.py freeze-canary --rubric art/reviews/rubric.json <id> --sheets-dir <dir> --subject <ref-dir> --why "<reason>"`
- **Check status:** `uv run .agents/skills/art-review/scripts/review.py status --rubric art/reviews/rubric.json <id>`
