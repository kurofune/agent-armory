# Blueprint `parts.json` Schema Notes

Run `uv run .agents/skills/blueprint-3d/scripts/check_parts.py --example` for the executable minimal fixture. This note covers only the non-obvious contract rules.

## Naming & coordinates
- **Root space:** Blender Z-up metres (`export_yup=True` maps Blender `(X, Y, Z)` to glTF Y-up `(X, Z, -Y)`).
- **Section IDs:** Must match `^[1-7][0-9]_[a-z0-9_]+$` (sorted execution order). Mark roof/ceiling/rigging shells `"cutaway": true` to export a glTF `extras.cutaway = true` flag on that section parent node.
- **No order backchannels:** Builders communicate only through `parts.json` and shared read-only helper modules in `parts/` (e.g. `parts/lines.py`). Never pass mutable runtime state between sections.

## Support & clearances
- **`ground_levels`:** Array of Z elevations counted as grounded support (e.g. `[0.0]` for single-level props/vehicles, or `[-4.2, 0.0, 0.35]` for multi-elevation levels). `check_assembly.py` traces an object-contact BFS graph from `ground_levels`; airborne clusters touching only each other fail `[float]`.
- **Box clearances:** `{"min": [x0, y0, z0], "max": [x1, y1, z1]}`.
- **Sloped clearances (stairs/ramps):** `{"x": [x0, x1], "slope_y": [y0, y1], "z_at_y0": [z0_lo, z0_hi], "z_at_y1": [z1_lo, z1_hi]}`.

## Sockets
- Declare mount points under `"sockets"` with `"position": [x, y, z]`, optional `"rotation_deg": [rx, ry, rz]`, `"host_section"` (must match a declared section ID), `"accepts"`, and `"tolerance"` (metres, default `max(tol * 6, 0.05)`).
- Exported as glTF Empty nodes named `socket_<name>` under the root with `extras` (`socket_name`, `host_section`, `accepts`).
- Keep baked geometry clear of sockets reserved for runtime-mounted assets; use flat anchor rings or clear pads instead.

## Shading (`weighted_normals`)
- Optional `"shading": { "weighted_normals": true }` enables face-area `WeightedNormal` (`keep_sharp=True`, `use_face_influence=True`, bevel `face_strength_mode="AFFECTED"`) across beveled kit boxes, tapered blocks, and extrusions — keeping flat faces planar while curving speculars smoothly across chamfers. Override per call via `weighted_normals=True|False` (or opt in on `finalize_object(..., weighted_normals=True)`).

## Navigation & Kit Export (`nav`, `--export-nav`, `--export-kit`)
- Optional `"nav"` block authors walkable footprints, hazards, and obstacles in Blender Z-up metres without hand-typing elevations; `build_glb.py --export-nav <out.nav.json>` measures exact elevations via BVH raycast, tags hit floor meshes with `extras.walkable = true`, and writes a glTF Y-up (`coordinate_space: "gltf_yup"`) `blueprint-nav/1` heightfield JSON (layers, hazards, obstacles, colliders, sockets, sections).
  - `"agent"`: `{"radius": 0.30, "height": 1.75, "max_step": 0.35}`
  - `"cell"`: sample spacing in metres (default `0.25`)
  - `"layers"`: `{ "<id>": { "zone": "<zone_id>", "rect": [x0, y0, x1, y1], "z_band": [z_min, z_max] } }`
  - `"hazards"`: `{ "<id>": { "kind": "pit", "layer": "<layer_id>", "circle": [cx, cy, r], "blocks_walk": true } }` (or `"rect"`)
  - `"obstacles"`: `{ "<id>": { "kind": "prop", "layer": "<layer_id>", "circle": [cx, cy, r] } }` (or `"rect"`)
- `build_glb.py --export-kit <dir>` exports each selected section as an independently loadable `<section>.glb` (pivoted to its envelope bottom-center, with hosted sockets) plus an atomic `kit_manifest.json` (`schema: "blueprint-kit/1"`) recording `assembly_translation`, `bounds_local`, `bounds_world`, `sha256`, `triangles`, and `cutaway`.

## Lighting Rig Export (`lights`, `--export-lights`)
- Optional `"lights"` block declares separable static emitter groups (`"groups": { "<id>": { "kind": "sky" | "emitters", ... } }`), `"probe_spacing"` (metres, default `1.5`), and optional `"apertures"` for bounded volumetric shafts — all in Blender Z-up metres.
- `build_glb.py --export-lights <out.lights.json>` converts the rig into glTF Y-up (`schema: "blueprint-lights-rig/1"`) with zero Cycles coupling; Stage 4 `asset-pipeline/scripts/bake_light_basis.py` consumes it (alongside any route's GLB) to bake separable multi-bounce lightmaps and room-tagged SH probes.
