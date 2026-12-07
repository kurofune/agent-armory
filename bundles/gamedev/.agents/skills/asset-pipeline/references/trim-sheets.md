# Trim Sheets (`trim.json` + Cycles Baker)

Use a trim sheet when an asset or biome shares repeating structural edges (moldings, beams, metal straps, fluted trim, step edges, plinth blocks) across many meshes — enabling single-material draw calls and 1-file runtime biome reskins with zero geometry changes.

## Design rules
- **Quiet structural motifs only:** Reserve trim strips for repeatable architectural/material workhorses. Keep loud focal art (murals, faces, unique hero emblems) on dedicated planar panels so players never see repetition.
- **Match strip height to geometry:** A 0.35–0.50 m trim band stretches if mapped across a 1.2 m tall wall; split tall entablatures into separate frieze and cornice bands.
- **Curved rings:** Map polar/arc UVs (`U` along circumference, `V` radial/vertical) so trim stones curve naturally around circular curbs and wells (e.g., `kit.add_ring_masonry(..., trim_band=...)` on the `blueprint-3d` route).

## `trim.json` contract
Declare `world_width_m` (metres per `U = 0..1` tile), `resolution` (default `2048`), optional `padding_v` (default `0.008`), `grout_color`, and non-overlapping `bands` covering `[0.0, 1.0]`:

- Supported geometry styles: `stepped_molding`, `framed_panel`, `coursed_blocks`, `planks`, `studded_strap`, `flutes`, `rough_blocks`.
- Optional per-band keys: `base_color`, `accent_color`, `roughness`, `metallic`, `noise_scale`, `panel_image`, `panel_uv_rect`, plus style counts (`dentils`, `notches`, `rows`, `blocks`, `planks`, `rivets`, `flutes`, `rosettes`).

## Bake & runtime swap
```sh
blender -b --factory-startup --python-exit-code 1 \
  -P .agents/skills/asset-pipeline/scripts/bake_trim_sheet.py -- <path/to/trim.json>
```
Writes `trim_albedo.jpg`, `trim_normal.png`, `trim_roughness.png`, `trim_metallic.png`, and `trim_orm.png` (`R=1.0`, `G=Roughness`, `B=Metallic`) beside `trim.json`.

- **glTF UV orientation gotcha:** Exported glTF meshes use `flipY = false`. When swapping trim maps onto the `trim_sheet` material at runtime in WebGL/glTF engines, set `flipY = false` and repeat wrapping (sRGB on `trim_albedo.jpg`; linear/non-color on `trim_normal.png` and `trim_orm.png`).
