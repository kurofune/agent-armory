# Section Builder Brief

Use one fresh task per section (`parts/<section>.py`) after the blind inspector returns `BUILD`.

## Builder contract
1. **Inputs:** `<asset-dir>/parts.json`, `<asset-dir>/parts/lines.py` (if present), the locked plate, and `scripts/blueprint_kit.py`.
2. **Scope:** Write only `<asset-dir>/parts/<section>.py` exposing `def build(ctx):` (using `ctx.part`, `ctx.kit`, `ctx.P`). Do not read sibling `parts/<other>.py` files during parallel builds.
3. **Shared curves (`parts/lines.py`):** Import shared profiles (`import lines`) rather than re-typing formulas. `build_glb.py` puts `parts/` on `sys.path` automatically.
4. **Seam discipline:** Use continuous slabs (`add_box`, `add_slab_with_circular_hole`, `add_lofted_surface`) for large surfaces carrying patterned textures; reserve discrete joints for real structural transitions.
5. **Custom UVs & painted textures:** For bespoke graphics (emblems, wood planking, signage, decals), generate deterministic 2D maps via `<asset-dir>/textures/make_textures.py` (fixed seed) and pass `preserve_uvs=True, preserve_materials=True` to `kit.finalize_object(...)` when authoring custom UV/material meshes.
6. **Self-check before returning:** Run:
   ```sh
   blender -b --factory-startup --python-exit-code 1 \
     -P .agents/skills/blueprint-3d/scripts/build_glb.py -- <asset-dir> --only <section> --check
   ```
   Confirm `0` envelope, budget, UV, clearance, and socket findings for your section.
