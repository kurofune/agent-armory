---
name: asset-pipeline
description: Build, rework, plan, brief, or judge any game art asset (characters, creatures, plants, props, set pieces, environments, materials, or whole-screen looks) from a locked reference plate through look-dev and review.
---

# Asset pipeline

Every subject follows the same stages, run as the inner loop then the outer loop; only the construction **route** in
stage 3 differs. The **plate** (the locked reference image) is the bar: every look word, colour, mark and target comes
from it, and every build is judged against it rather than a previous round or a score.

## The inner loop (fast look convergence)

Stages 2 to 4 converge the look in tight 2–5 minute turns on the subject's branch before running outer-loop weight:

- **Build in the right home with live dials.** Work on the subject's branch (bench for discrete assets; live sandbox for
  world systems). Start with shape and motion; expose sliders/toggles for open parameters so tuning happens live.
- **Tight self-verifying loop.** After every edit, run only a fast check and automated capture of side-by-side reference
  vs. engine stills, zoomed close-ups, and (for moving subjects) `.mp4` / 6-frame motion strips. Inspect every capture
  yourself against the plate and fix obvious defects before showing anyone.
- **Blind critics on demand.** When a build reads close to the plate — or hits a visual wall — send live engine captures
  to two fresh reviewer families (`art-review` deciding seats) **blind** with only the images and rubric bar (up to 3
  internal rounds). Never hide WIP from the user behind blind reviews or machine gates; show WIP captures whenever a visual
  call or direction check helps.
- **Defer outer-loop weight.** Hold full test suites, target harnesses, formal landing, and multi-body refactors until
  the user picks a build. Log picked builds, dial values, and the user's feedback in `loop.md` beside the plate; after any
  rejection (target itself wrong, not a parameter nudge), write the corrected target back in 3–5 plain sentences and
  record his confirmation in `settled.md`.

## The outer loop (once, on the picked build)

Stages 1 and 5 to 7 run once, on the build the user picked: targets or behavioral invariant tests, inner-loop shortcuts
hardened into shared code, one full machine gate, final `art-review` record where required, and landing. Outer-loop work
preserves the picked look verbatim: compare a post-hardening frame against the picked clip, and return to the inner loop
if they diverge.

## The art profile

Read `docs/asset-pipeline.md` in the repo before stage 0. It holds everything specific to this game and points at its
style guide and construction docs. A repo without one writes it while locking its first plate, naming:

- the look: the style guide or art direction the plates come from;
- reference plate rules (stage 0): the multi-image anchor set (live engine screenshot + global style anchor(s) + biome/subject anchors), default framing (in-engine at gameplay scale vs. isolated flat views), and explicit target-vs-banned look guardrails;
- where plates, motion clips, settled decisions (`settled.md`), targets, match files and review rounds live;
- the plate's on-demand companions (stage 0) and construction routes (stage 3);
- the discrete-asset bench (`studio`/match bench) and the live sandbox used for world systems;
- the shared parts and material system, and how a new material is added;
- the commands: machine gate, look sheets, bench, and review tool;
- how an asset is marked `study` or final, and where the user approves;
- who works, the review seats, and the review bar (see `art-review`).

## Two tracks: discrete assets vs. world systems

Choose the track from what the subject is so every build converges in its true visual home:

- **Discrete asset track** (characters, creatures, props, foliage, wearables): build and converge solo on the
  look-dev bench under a fitted plate rig (Solo-Before-Assembly ladder, 360° turnaround, poly budget, stage-1 measured
  targets across seeds when generated).
- **World-system track** (water, wind, weather, sky, lighting, terrain, level-wide shaders/VFX): build and converge
  directly in a live sandbox scene beside real neighbors (terrain, props, shadows, game camera) with interactive tuning
  dials from round 1. Validate with behavioral invariants (synthetic-data unit tests, relative-velocity/lifecycle
  checks, resource-leak checks) and motion frame-strip comparisons instead of static pixel-coordinate rulers.

## Convergence order

Converge every build in strict order: **shape & motion → light & colour → surface**.

1. **Shape and motion first.** Silhouette, proportions and primary planes dominate how an asset reads at game size
   (measured at roughly 2× the pixel impact of lighting). Motion is silhouette over time: for animated subjects, check
   action silhouettes early at game size and target frame rate (e.g. 60 fps for action games).
2. **Light and colour second.** Converge material colours and contrast in the engine's live look-dev bench under a
   lighting rig fitted to the plate (holding lit-to-shade contrast across key facets, censoring clipped highlights, and
   sampling only patches on the subject). Solve base colours with the fitted rig rather than trusting a delit/albedo
   copy, which leaks shaded or lit hues; use a delit copy only for flat drawn marks (faces, decals, patterns), never
   for baked shading.
3. **Surface last.** Park micro-texture and grain until shape, motion and lighting match. At game size micro-grain
   vanishes unless it carries baked-in shading, which is a surface fault.

**Crushed-black references.** When most of a concept plate is dark shadow and the outer contour is lost in black, hold
what the plate defines: the lit-side silhouette, rim/catchlight edges, value-mass boundary, and motion silhouettes at
game size. Record interior shadow construction as an explicit settled decision (`settled.md`, decided by the user) rather
than inventing detail from dark noise.

## Who works

Judging a look goes to the review seats named in the profile (`art-review`).
Building a look, and its look-dev, goes to the building seat: the one the profile names, or by default `codex` `gpt-6.2-astra` at reasoningEffort `high`.
A lead on any other model hands the build to the building seat and does not build the look itself.
A second builder (a bake-off) joins only when the user brings one in.
Engine and tool code may go to any coding model, with one cross-model code review per route that survives its slice.

The user talks only to the lead (the orchestrator), who relays the user's words to the builder verbatim beside the lead's own plain reading (marked as the lead's). The lead's briefs, titles
and options name the subject, plate, track, route and constraints and quote the reconciled specialist brief, settled decisions and
reviewers' verdicts verbatim; look words come only from those and from a write-back the user has confirmed (inner loop).

**Reference media generation (agent-owned):** Unless the user supplies their own references, the agent owns creating them:
1. Before generating any concept or reference image, read the repo's `docs/asset-pipeline.md` → **Reference plate rules** (if that section is missing, add it with the user's confirmation before generating).
2. Generate 2D concept art, exploration sheets, reference plates, and 3D-generation input sheets with Codex (`gpt-6.2-astra` or `gpt-6.2-sol` via its built-in subscription `image_gen` tool — zero extra API cost; never paid third-party 2D wrappers like Tripo's `banana_pro`), passing a **multi-image anchor set** from `docs/asset-pipeline.md`: a fresh UI-free screenshot of the live 3D engine plus the repo's global style anchor(s) and relevant biome/character anchors (2–4 images together, never a single isolated image when multiple anchors define the look).
3. Render exploration sheets **in-engine** at real gameplay scale, lighting, and camera context — **one subject per 4–6-idea sheet** so every variation is large enough to judge in the actual game world. Reserve isolated studio/flat views strictly for turnarounds, albedo twins, and flat material samples. Copy the profile's positive target look and hard-ban guardrails verbatim into the image brief.
4. Inspect every generated sheet yourself before showing the user; if any panel drifts off the engine's style or trips a profile ban, regenerate before presenting it. Show approved-quality sheets to the user for selection before spending 3D or video credits.
5. For any moving subject or world system, once the user approves the reference plate, generate 1–2 short motion reference clips (3–5 s) from that plate via **fal.ai** and show them to the user to lock the motion target before starting the build loop. fal is opt-in: when motion-ref work starts, run `armory bundle fal` in the repo to wire the `fal-ai` MCP server (a new session loads it), or call the fal API directly with `FAL_KEY`.

## Stages

0. **Plate and specialist brief.** Generate the beauty shot(s) via Astra/Sol `image_gen` (or use plates the user supplies),
   get the user's approval on the plate, and—for any moving subject—generate 1–2 short motion reference clips (3–5 s) from
   the approved plate via fal.ai (opt-in, see above) and get the user's approval on the motion. The user only approves the look and gives optional
   high-level intent, without needing to author prompts or translate visuals into technical jargon.
   - **Craft-specialist brief:** two fresh tasks from different model families receive only the plate under a neutral
     filename (plus sliced frame strips of any motion clip) and write a technical breakdown in the **professional craft
     vocabulary of the task's discipline**:
     - *3D modeling / characters / props / foliage:* primary/secondary volumes, plane breaks, edge/crease sharpness,
       layer stacking, seam lines, pivot/hinge points, silhouette landmarks, and material zones.
     - *Animation / VFX / water / wind / weather:* continuous base vs. instanced elements, birth/life/death transitions,
       velocities relative to neighboring surfaces, deformation or hinge axes, and shadow casters/receivers.
     - *Lighting / atmosphere / color:* key/fill/bounce color temperatures, warm-vs-cool value hierarchy, light falloff
       radii, shadow edge softness, and emissive vs. bounced spill.
     Reconcile both breakdowns into the plate's README (never the generation prompt) as the single Build Spec. Only
     escalate genuine creative ambiguities the reference leaves open to the user, recorded verbatim in `settled.md`.
   - **On-demand companions:** generate delit/albedo twins and flat material samples only when authoring a new measured
     material stock or flat drawn marks (faces, decals, patterns); skip them when reusing existing materials or building
     dynamic VFX/lighting systems.
   - **Generator rule (provisional):** a plate for anything a generator builds (a family, terrain, water, foliage) must
     show a construction rule the specialist briefs can name and that holds across the whole subject. If they cannot name
     one, regenerate the plate before anyone builds.
   - **Measured plates:** a plate that a build reads positions from (a `blueprint-3d` blueprint, a plate projection,
     stage-1 ratios) shows one subject, drawn with no perspective, filling the frame: choose the canvas shape that fits
     the subject and ask for its longer side to span at least 90% of the canvas, on one flat backdrop colour that
     contrasts with every surface of the subject. Write all three into the image brief. A corner is read to about one
     pixel, so the subject's size in pixels sets the accuracy of everything measured from it. A build that needs depth
     reads it from a second flat view square to the first: the plate set is the hero plus an elevation for each side
     the build measures (`references/construction.md`). The hero sets the look; positions come from the elevations.
     Views that put a shared dimension in different places are remade here, before anyone builds.
   - *Done when:* the plate, any motion clip + frame strip, both reconciled specialist briefs in its README, any
     on-demand companions, and any settled creative forks in `settled.md` are committed.

1. **Targets (outer loop).** On the discrete-asset track, write four to six measured ratios from the plate as data with
   a defined unit and an automated test (never qualitative words like "broad") that passes on the plate, fails on every
   rejected build, and holds across seeds. On the world-system track, write synthetic-data unit tests covering geometry
   integrity, per-instance data isolation, lifecycle/velocity invariants, and clean disposal. Write targets in the outer
   loop after the user picks a build so they lock regressions without slowing exploration.
   - *Done when:* the targets/invariant tests are committed and pass.

2. **First build / slice.** Build the smallest working version that proves the subject's riskiest shape or motion
   mechanism in its track's home (bench for discrete assets; live sandbox with tuning dials for world systems) at game
   scale. Capture side-by-side plate vs. engine stills, zoomed close-ups, and motion strips. Decide the stage-3 route
   here.
   - *Done when:* the core silhouette and motion mechanism hold in-engine (escalate to the user early only if the target
     direction itself is unproven or multiple distinct routes need a creative pick).

3. **Construct.** Build from the game's shared parts using one of the profile's routes. Read `references/construction.md`
   for route selection (`blueprint-3d` vs. `tripo`), shader kill-tests, Solo-Before-Assembly, high-to-low baking,
   non-destructive fitting, and one-concept-per-part rules, and `references/secondary-motion.md` for hair/cloth motion.
   - *Done when:* each layer passes its solo in-engine check and the assembled subject matches the plate on the look-dev
     bench (full seam/clearance gates wait for stage 5).

4. **Surface.** Read everything visible on the surface from the plate rather than a tool's default paint. Materials are
   shared data any asset names. Extend what exists first: a new kind of surface is a new engine ability any asset or
   level switches on by data, never a one-off shader tied to a single asset or level.
   - *Done when:* base colours converge under the fitted plate rig and surface treatment matches the plate without baked
     shading.

5. **Gates.** Register the asset as a `study` and pass the repo's full automated gate, including its stage-1 targets
   across seeds. Keep every asset and level feature as a `study`, out of shipped scenes, until stage 7 passes and the user
   approves.
   - *Done when:* the repo gate and stage-1 targets pass with the asset registered as `study`.

6. **Look.** Judge in the engine (never an offline renderer):
   - Converge under the lighting rig fitted to the plate, then confirm under the game's own light and write down what
     changes. If the two lights disagree on an asset that matches the plate under the fitted rig, escalate it to the user as
     a level-light question rather than distorting the asset.
   - Capture every sheet `art-review` step 2 lists for its packet, then write down the remaining gap against the plate.
   - *Done when:* the comparison boards are inspected and the written gap has no blocker (a build with a known blocker
     never enters review).

7. **Review.** Run the `art-review` skill.
   - Machine gates (seams, binds, clearance, swaps) prove plumbing, never look: until a blind round passes, label every
     board, video and message to the user **WIP / study** and say what is not done. Repos gate this with `review.py gate`
     (a catalog entry marked `ready` needs a passing round stamped with its current source-file hash).

## Briefing a builder

One builder keeps a subject from its specialist brief through review (on the `blueprint-3d` route, that lead builder owns `parts.json`, `parts/lines.py`, verdicts, and look-dev while parallel section builders act as its scoped subagents). Start it once as a fresh task holding the plate,
any motion clip + frame strip, the reconciled specialist briefs, and `settled.md`; send targets, critique verdicts
verbatim, and shared faults as they arrive. Hand off to a fresh builder only when the route changes, its context was
compacted, or two rejections follow a confirmed write-back.

- The builder's first step is to inspect the plate (and motion frames) itself and cross-check the specialist brief; if
  they disagree, stop and reconcile before writing code.
- A settled decision (`settled.md`) or a measured stage-1 target outranks a reviewer's finding: answer the finding with
  it and note the conflict in the gap instead of building against it.
- Fix a fault shared across builds once, in the shared place (part, material, rig or plate), before the next build.
- Land every new generator, engine system, or measurement tool with a unit test on made-up data.

## Shared tools

**Shared first.** These scripts are upstream for every game: fix, extend and test them here
(`~/.agents/bundles/gamedev`), never in a copy forked into a game repo. Hooked game repos symlink
`.agents/skills/asset-pipeline/scripts/` via `armory bundle gamedev`, keep only their own data (prep manifests, clip
lists, heights, palettes, budgets, plates, catalogs, rubric, `targets.json`, `patches.json`, `studio_assets.json`,
grips, shaders) and code that truly belongs to that one game, and invoke the shared tools with repo-relative paths.
Rebase onto the repo's main before touching its art scripts, so you are not editing copies that main already removed.

**Layer placement rule (enforced by `armory test`).** Every gamedev art script belongs in one of three layers:
- **Hub (`asset-pipeline/`)** — cross-route stages: Stage 0/1 (plates, targets), Stage 4 (surfaces, materials, trim sheets, AO/cavity/dirt bakers, decals, albedo projection), and Stage 5/6 (mesh/seam gates, comparison boards, patch sampling). Every script here is registered in `references/tools.md`.
- **Stage-3 routes (`blueprint-3d/`, `tripo/`, future construction routes)** — ONLY geometry/asset construction tied strictly to that route's input format. Every script inside a route skill must declare `# tool-scope: stage=3 route=<skill>` in its top 10 lines.
- **Judge (`art-review/`)** — blind visual review tooling.

*Placement litmus test:* could an asset built by a different Stage-3 route consume this script or its output? If yes, it belongs in `asset-pipeline/`, never inside a Stage-3 route skill. Whenever promoting a new tool or skill into `~/.agents/bundles/gamedev`, include a Placement Table (`file | stage | reusable across routes? | target skill`) in the review before landing.

The scripts, by stage, are in `references/tools.md`; each has `--help` and a `--test` self-test.
