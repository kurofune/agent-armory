---
name: blueprint-3d
description: Build structured 3D assets (architecture, multi-zone levels, modular kits, curved vessels, vehicles, hard-surface props, and socketed mounts) from a locked plate as a measured parts.json blueprint, assembled by headless-Blender section builders and gated by BVH checks.
---

# Blueprint 3D

Stage-3 construction route inside `asset-pipeline` for subjects whose forms can be written as dimensions, profiles, or lofted curves — orthogonal or double-curved. Anatomical characters, creatures, statues, reliefs, and body-following drapery stay on `tripo` and mount onto exported `socket_*` nodes in-engine. `asset-pipeline` owns the locked plate, in-engine look convergence, and `art-review`.

## Steps

1. **Blueprint.** From the locked plate and reconciled Build Spec, author `<asset-dir>/parts.json` (metres, Z-up, named `10..79_*` sections, budgets, attachments, clearances, `ground_levels`, and `sockets`). Put shared analytic curves, wall stations, or hull equations in `<asset-dir>/parts/lines.py` as executable Python rather than prose. See [`references/parts-schema.md`](references/parts-schema.md) and run `uv run .agents/skills/blueprint-3d/scripts/check_parts.py --example` for the live minimal fixture.
   - *Done when:* `uv run .agents/skills/blueprint-3d/scripts/check_parts.py <asset-dir>/parts.json --skip-files` exits `0`.

2. **Blind inspector.** Dispatch a fresh task from another model family holding only the locked plate, `parts.json`, `parts/lines.py`, and [`references/inspector-prompt.md`](references/inspector-prompt.md) (withhold your rationale and draft notes). Fix every arithmetic, clearance, or socket discrepancy in `parts.json` and re-run preflight.
   - *Done when:* a fresh inspector returns `BUILD` and `check_parts.py --skip-files` exits `0`.

3. **Section builders (parallel) & surfaces.** Assign one section file (`parts/<section>.py`) per builder using [`references/builder-brief.md`](references/builder-brief.md). Builders import shared profiles from `lines.py` (`build_glb.py` puts `parts/` on `sys.path`) and use `BlueprintKit` primitives (`blueprint_kit.py`). For bespoke painted graphics (emblems, planks, signage, hull bands), add a deterministic `<asset-dir>/textures/make_textures.py` script; for shared biome moldings and live reskins, bake a trim sheet using the shared Stage-4 tool (`asset-pipeline` → [`references/trim-sheets.md`](../asset-pipeline/references/trim-sheets.md) and `.agents/skills/asset-pipeline/scripts/bake_trim_sheet.py`).
   - *Done when:* every declared `parts/<section>.py` exists and `blender -b --factory-startup --python-exit-code 1 -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> --only <section> --check` exits `0`.

4. **Assemble & gate.** Run the full build, BVH verification, and atomic GLB export (plus optional nav heightfield and modular kit export):
   ```sh
   blender -b --factory-startup --python-exit-code 1 \
     -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> \
     --check --export <asset>.glb [--export-nav <asset>.nav.json] [--export-kit <asset-dir>/kit]
   ```
   `--check` fails closed (exit `1`) before writing the GLB if any section is missing/undeclared, outside its envelope, over budget, has bad UVs, unexpected overlaps, open attachments, blocked clearances, disconnected floating clusters, or unseated sockets. Send findings verbatim to the owning section builder; fix shared numbers in `parts.json` + `lines.py` and re-inspect.
   - *Done when:* the full command exits `0` with every counter at `0` and the exported GLB is verified.

5. **Clay & visual iteration.** Run `--clay <asset-dir>/previews/clay` (and `--preview` for textured checks) to inspect silhouette, proportions, and clearances from matching plate angles. Refine geometry and textures for 1–2 passes until proportions match the plate cleanly.
   - *Done when:* clay construction views match the plate silhouette with zero visible seams, z-fighting, or blocked mounts.

6. **Hand off to `asset-pipeline`.** Run `asset-pipeline/scripts/bake_vertex_data.py` (Stage 4) if using `_SURFACE_0` AO/curvature/height weathering, import the GLB into the game engine as `study`, mount any `tripo` hero/prop onto its exported `socket_*` nodes, verify cutaway toggles and runtime trim swaps under live game lighting, and continue through `asset-pipeline` stages 4–7 (`art-review`). Clay renders from step 5 serve directly as `art-review`'s neutral construction sheet.

## Scripts

Every script lives in `.agents/skills/blueprint-3d/scripts/`, carries `--help`, and includes an offline `--test` suite:
- `check_parts.py` (`uv run`) — manifest contract, section naming, file presence, socket hosts, `shading`/`nav` schema, and envelope preflight.
- `build_glb.py` (`blender -b ... -P`) — section driver, `--only`, `--clay`, `--preview`, `--export-nav` (glTF Y-up BVH walkable/collider/socket JSON), `--export-kit` (per-section modular GLBs + `kit_manifest.json`), and atomic checked GLB export (`--no-embed-images` optional).
- `check_assembly.py` (Blender module / `--test`) — evaluated-mesh BVH checks, intra/inter-section coplanar z-fighting detection (`[zfight]`), clearances, ground-BFS float check, and socket seating.
- `blueprint_kit.py` (Blender module / `--test`) — boxes, tapered blocks, extrusions (with optional `WeightedNormal` bevel shading), arches, vault ribs, rings with polar trim UVs, parametric lofts, elliptical sweeps, lathes, and non-destructive `finalize_object`.
