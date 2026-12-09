# Section Builder Brief

Start after the measured views pass `asset-pipeline/scripts/check_plate_landmarks.py` and the blind inspector returns `BUILD`. Assign one task per section that needs hand-built geometry. A section containing only `panels` needs no Python file.

## Builder contract
1. **Inputs:** `<asset-dir>/parts.json`, `<asset-dir>/parts/lines.py` (if present), the locked plate, and `scripts/blueprint_kit.py`.
2. **Scope:** Write only `<asset-dir>/parts/<section>.py` exposing `def build(ctx):` (using `ctx.part`, `ctx.kit`, `ctx.P`). In a mixed section, build only the hand-authored items. The driver triangulates each declared sheet into `<section>__<item id>`. Do not read sibling `parts/<other>.py` files during parallel builds.
3. **Shared curves (`parts/lines.py`):** Import shared profiles (`import lines`) rather than re-typing formulas. `build_glb.py` puts `parts/` on `sys.path` automatically.
4. **Seam discipline:** Use continuous slabs (`add_box`, `add_slab_with_circular_hole`, `add_lofted_surface`) for large surfaces carrying patterned textures; reserve discrete joints for real structural transitions.
5. **Sheet-built parts:** Use one mesh object per stock assignment. Match the mesh names in `paper_overrides` and keep vertices shared across continuous folds. The exporter supplies metre-scale sheet UVs.
6. **Custom UVs & painted textures:** For bespoke graphics (emblems, wood planking, signage, decals), generate deterministic 2D maps via `<asset-dir>/textures/make_textures.py` (fixed seed) and pass `preserve_uvs=True, preserve_materials=True` to `kit.finalize_object(...)` when authoring custom UV/material meshes.
7. **Self-check before returning:** Run:
   ```sh
   blender -b --factory-startup --python-exit-code 1 \
     -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> --only <section> --check
   ```
   Confirm `0` envelope, budget, UV, clearance, and socket findings for your section.

For a full export containing panels, run `uv run .agents/skills/blueprint-3d/scripts/check_panel_mesh.py <asset-dir>/parts.json <asset>.glb`. Each named sheet must match its corners, folded faces, and declared hem.
