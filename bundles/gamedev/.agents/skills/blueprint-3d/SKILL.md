---
name: blueprint-3d
description: Build structured 3D assets (architecture, multi-zone levels, modular kits, curved vessels, vehicles, hard-surface props, and socketed mounts) from a locked plate as a measured parts.json blueprint, assembled by headless-Blender section builders and gated by BVH checks.
---

# Blueprint 3D

Stage-3 construction route inside `asset-pipeline` for subjects whose forms can be written as dimensions, profiles, or lofted curves — orthogonal or double-curved. Anatomical characters, creatures, statues, reliefs, and body-following drapery stay on `tripo` and mount onto exported `socket_*` nodes in-engine. `asset-pipeline` owns the locked plate, in-engine look convergence, and `art-review`.

## Steps

1. **Blueprint.** From the locked plate set (flat elevations to measure from, the hero for the look: `asset-pipeline` stage 0, Measured plates) and reconciled Build Spec, author `<asset-dir>/parts.json` (metres, Z-up, named `10..79_*` sections, budgets, attachments, clearances, `ground_levels`, and `sockets`). For sheet-built assets with engine-generated surfaces, declare `papers` for named stock and metre-scale fold coordinates. Put shared analytic curves, wall stations, or hull equations in `<asset-dir>/parts/lines.py` as executable Python rather than prose. See [`references/parts-schema.md`](references/parts-schema.md) and run `uv run .agents/skills/blueprint-3d/scripts/check_parts.py --example` for the live minimal fixture.
   - **Measured sheets.** A folded sheet is a `panels` item whose corners are lifted from the plate, never typed from your own arithmetic ([`references/parts-schema.md`](references/parts-schema.md) → Panel geometry, Measured view, Depth rules):
     1. Name the item's corners, face loops and open edges, and mark the pixel of every corner in the elevation that shows it square-on, one view file per elevation (`<asset-dir>/view.json`). Sample openings with `shows`. State a part that repeats once: each further instance is a copy, one item holding `mirror` and `across`, or `turn`, `deg` and `about`, that names the source sheet and a `why` ([`references/parts-schema.md`](references/parts-schema.md) → Copies).
     2. State what fixes each corner's depth as `depth` rules, taking shared numbers from top-level `stations` and `symmetry`: the floor it stands on, the corner it is level with, the face or edge it lies on, the corner it mirrors or repeats, the corner of a neighbouring item it joins. A corner nothing fixes (a hanging tip, how far a fold stands proud) gets a `chosen` rule with the number you picked and why.
     3. Lift and check each measured view:
        ```sh
        uv run .agents/skills/asset-pipeline/scripts/lift_plate_corners.py <asset-dir>/parts.json <asset-dir>/view.json --write
        uv run .agents/skills/asset-pipeline/scripts/check_plate_landmarks.py <asset-dir>/parts.json <asset-dir>/view.json --require-sources
        ```
        Inspect the overlay and resolve each named miss against the plate. Compare the reported fold angles with the picture tones on their two faces. A corner flagged `shallow` or `weak` is poorly fixed by its rule: give it a better one (a join, a mirror, a line, a plane through corners that stand far apart) where the subject offers it. A corner flagged `off face` lies on the extension of the sheet its rule names and touches nothing: name the face it really lands on. Then read `check_parts.py <asset-dir>/parts.json --skip-files --contacts`: it lists the sheets that pass through each other, deepest first. Every listed pair is an insertion you meant or a depth to fix.
     4. Run `uv run .agents/skills/asset-pipeline/scripts/compare_plate_lines.py <asset-dir>/parts.json <asset-dir>/view.json --overlay <asset-dir>/previews/lines.png` and look at the overlay. It is advisory: it names file edges the picture does not draw and picture lines the file lacks. Settle each named one as a fold to fix, or as shade, fibre or shadow to leave.
     5. Copy every `chosen` rule (corner, number, reason) into the asset README under "Chosen depths". The plate cannot confirm them; the owner judges them in the engine from another angle.
   - **Plates that disagree.** When two views put a part's shared dimension in different places, or the only picture of a part is in perspective, return to `asset-pipeline` stage 0 and remake that view before building. A `witness` in `view.json` records a small leftover the owner has accepted in `settled.md`: the landmark check lists its pixel gap on every run.
   - *Done when:* `check_parts.py <asset-dir>/parts.json --skip-files` passes, each measured view passes with `--require-sources`, and the README lists every chosen depth.

2. **Blind inspector.** Dispatch a fresh task from another model family holding only the locked plate, `parts.json`, `parts/lines.py`, and [`references/inspector-prompt.md`](references/inspector-prompt.md) (withhold your rationale and draft notes). Fix every arithmetic, clearance, or socket discrepancy in `parts.json` and re-run preflight.
   - *Done when:* a fresh inspector returns `BUILD` and `check_parts.py --skip-files` exits `0`.

3. **Section builders (parallel) & surfaces.** The driver builds `panels` directly. Assign one section file (`parts/<section>.py`) per section with hand-built items using [`references/builder-brief.md`](references/builder-brief.md). Builders import shared profiles from `lines.py` (`build_glb.py` puts `parts/` on `sys.path`) and use `BlueprintKit` primitives (`blueprint_kit.py`). For bespoke painted graphics (emblems, planks, signage, hull bands), add a deterministic `<asset-dir>/textures/make_textures.py` script; for shared biome moldings and live reskins, bake a trim sheet using the shared Stage-4 tool (`asset-pipeline` → [`references/trim-sheets.md`](../asset-pipeline/references/trim-sheets.md) and `.agents/skills/asset-pipeline/scripts/bake_trim_sheet.py`).
   - *Done when:* every required section file exists and `blender -b --factory-startup --python-exit-code 1 -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> --only <section> --check` exits `0`.

4. **Assemble & gate.** Run the full build, BVH verification, and atomic GLB export (plus optional nav heightfield and modular kit export):
   ```sh
   blender -b --factory-startup --python-exit-code 1 \
     -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> \
     --check --export <asset>.glb [--export-nav <asset>.nav.json] [--export-kit <asset-dir>/kit]
   ```
   `--check` fails closed (exit `1`) before writing the GLB if any section is missing/undeclared, outside its envelope, over budget, has bad UVs, unexpected overlaps, open attachments, blocked clearances, disconnected floating clusters, or unseated sockets. Send findings verbatim to the owning section builder; fix shared numbers in `parts.json` + `lines.py` and re-inspect.
   - For `panels`, run `uv run .agents/skills/blueprint-3d/scripts/check_panel_mesh.py <asset-dir>/parts.json <asset>.glb` after export. Resolve missing corners, face differences, and hem findings in the named object.
   - *Done when:* the full command exits `0` with every counter at `0` and the exported sheets pass the model check.

5. **Clay & visual iteration.** Run `--clay <asset-dir>/previews/clay` (and `--preview` for textured checks) to inspect silhouette, proportions, and clearances from matching plate angles. Refine geometry and textures for 1–2 passes until proportions match the plate cleanly.
   - *Done when:* clay construction views match the plate silhouette with zero visible seams, z-fighting, or blocked mounts.

6. **Hand off to `asset-pipeline`.** Run `asset-pipeline/scripts/bake_vertex_data.py` (Stage 4) if using `_SURFACE_0` AO/curvature/height weathering, import the GLB into the game engine as `study`, mount any `tripo` hero/prop onto its exported `socket_*` nodes, verify cutaway toggles and runtime trim swaps under live game lighting, and continue through `asset-pipeline` stages 4–7 (`art-review`). Clay renders from step 5 serve directly as `art-review`'s neutral construction sheet.

## Scripts

These entry points in `.agents/skills/blueprint-3d/scripts/` provide `--help` and offline `--test` suites:
- `check_parts.py` (`uv run`) — manifest contract, section naming, file presence, socket hosts, `shading`/`nav` schema, and envelope preflight.
- `build_glb.py` (`blender -b ... -P`) — section driver, `--only`, `--clay`, `--preview`, `--export-nav` (glTF Y-up BVH walkable/collider/socket JSON), `--export-kit` (per-section modular GLBs + `kit_manifest.json`), and atomic checked GLB export (`--no-embed-images` optional).
- `check_assembly.py` (Blender module / `--test`) — evaluated-mesh BVH checks, intra/inter-section coplanar z-fighting detection (`[zfight]`), clearances, ground-BFS float check, and socket seating.
- `blueprint_kit.py` (Blender module / `--test`) — boxes, tapered blocks, extrusions (with optional `WeightedNormal` bevel shading), arches, vault ribs, rings with polar trim UVs, parametric lofts, elliptical sweeps, lathes, and non-destructive `finalize_object`.
