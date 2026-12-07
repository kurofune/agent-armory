## Known limits

These limits remain open. The orthographic camera fit matches only the outline. Interior edges on a perspective plate can land in the wrong place. Only the front plate is projected. Faces it cannot see keep the source model's colours by default.

Visibility is tested at each face's centre with an absolute depth tolerance of 6 cm. Hidden faces under an overhang can share texels with the faces above them. One review measured overlaps on 803 of 3,672 front-atlas triangles. The bake uses a fixed ray distance of 0.12 m at every subject size.

Use this colour route for near-flat, front-facing relief with an orthographic albedo plate. For an asset seen from all sides, use another colour route until these limits are fixed.

# Stage-4 High-to-Low Bake & Plate Projection (`bake_plate_projection.py`)

When an organic or sculpted hero asset starts from a high-poly master (1M–2M tris from a 3D generator or sculpting pass), shrinking it blindly destroys carved micro-relief and drifts off the locked 2D concept plate. `bake_plate_projection.py` turns that high-poly master plus its locked front reference plate into a single, real-time game GLB (~25k–35k tris) inside stock headless Blender with zero external Python dependencies.

## When to use this vs. `blueprint-3d`

| Asset category | Default route | Why |
|---|---|---|
| Organic & sculpted hero art (cliffs, weathered ruins, gnarled trees, statues, hero carved portals, boulders, organic props) | **High-poly sculpt (`tripo`) + Stage-4 `bake_plate_projection.py`** | Preserves 2M-tri chisel/bark/stone micro-relief via baked 2K tangent normals + real AO at ~30k tris, and locks front surfaces to the approved 2D plate while keeping genuine 3D sides/back. Lock final gameplay opening proportions in the 2D plate before sculpting so clearances carve cleanly without slicing reliefs. |
| Modular architecture, ships/vehicles, multi-zone levels, stairs, piers, furniture, parametric kits | **`blueprint-3d`** (`parts.json` + `parts/lines.py`) | Exact dimensions, snapping sockets, clean walkable geometry, and lossless parametric edits (e.g. widening an opening without resculpting). Stamp planar bas-reliefs onto flat architectural panels via Stage-4 `displace_relief.py`. |

## What `bake_plate_projection.py` does

1. **Optional orientation & height normalization (`--auto-orient`, `--height`):** Tests cardinal Z yaws (`0°/90°/180°/270°`) against the plate using flat-texture Workbench renders scored by silhouette IoU + LAB spatial color correlation (preventing 90°/180° flips on symmetric silhouettes), and normalizes world height with ground at `Z = 0`.
2. **Budget decimation + optional exact clearance carving (`--parts parts.json`):** Collapses to `--tris` (default `30000`) and invokes sibling `carve_clearance.py` (`carve_object_clearances` + `check_mesh_clearances`), tagging newly created cut-interior faces as reveal surfaces and failing if any clearance remains blocked.
3. **High-poly → low-poly Cycles bakes (`--bake-size`, `--aux-size`, `--samples`):** Unwraps clean non-overlapping Smart UVs and runs Cycles Selected-to-Active bakes for tangent `NORMAL`, `AO`, and fallback `DIFFUSE` from the untouched high-poly master (`--aux-size` optionally downscales normal/ORM maps independently of albedo to hit tight GLB budgets).
4. **Registered orthographic front projection.** The baker fits the camera to the outline of `--plate`. It samples colour from `--albedo-plate` when supplied. Otherwise it reports on stderr that it is projecting the lit plate, including its lighting and colour cast. It tests visibility against Cycles view depth and feathers the silhouette with `--edge-erode`. Use `--match-fallback-palette` to apply a two-band LAB palette transfer to the fallback diffuse. The bake records the colour source, plate kind and transfer status in `metrics.json` under `--out-maps-dir`, or under `<output-stem>.maps/` beside the GLB when that option is omitted.
5. **Host-color-matched cutout interior reveals (`--reveal-style`, `--reveal-texture`):** For faces exposed by clearance carving, samples the host asset's dominant neutral RGB (suppressing high-saturation accents), synthesizes triplanar bump normals (`stone`, `paper`, `wood`, `smooth`, or a tiled `--reveal-texture` image), and keeps real self-baked Cycles tunnel AO so carved doorways/passages match the host material instead of showing flat or mismatched walls.
6. **Optional alpha-cutout foliage cards (`--foliage spec.json`):** Replaces lumpy sculpted canopy regions with double-sided `MASK` alpha cards sampled straight from the locked plate and anchored to the original canopy depths.
7. **glTF ORM packing:** Packs `R = AO`, `G = Roughness` (derived from AO), `B = Metallic = 0`, wires `occlusionTexture` + `normalTexture` + `baseColorTexture` (`--jpeg-quality`) + tangents into one self-contained `.glb`.

## Command

```sh
blender -b --factory-startup --python-exit-code 1 \
  -P .agents/skills/asset-pipeline/scripts/bake_plate_projection.py -- \
  --src path/to/high_poly_master.glb \
  --plate path/to/locked_plate.png \
  --out path/to/game_ready.glb \
  [--albedo-plate path/to/delit_plate.png] [--match-fallback-palette] \
  [--parts path/to/parts.json] \
  [--foliage path/to/foliage.json] \
  [--out-maps-dir path/to/maps] \
  [--reveal-style stone|paper|wood|smooth] [--reveal-texture path/to/tile.png] \
  [--height 4.0] [--auto-orient] [--tris 30000] [--bake-size 2048] [--aux-size 1024] [--jpeg-quality 88] [--samples 12]
```

## Optional `--foliage` spec format

```json
{
  "region_px": [540, 0, 1380, 270],
  "drop_region_faces": true,
  "card_count": 400,
  "seed": 101,
  "sprig_crops": [
    { "box": [610, 150, 48, 36] },
    { "box": [742, 38, 40, 48] }
  ]
}
```
