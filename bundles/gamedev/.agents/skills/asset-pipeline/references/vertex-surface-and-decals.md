# Vertex Surface Data (`_SURFACE_0`) & Floating Mesh Decals (Stage 4)

Cross-route Stage-4 surface weathering and localized contact detail that work on **any** glTF 2.0 GLB (`blueprint-3d`, `tripo`, or Blender) with zero extra lightmaps or per-asset unique textures.

## 1. `_SURFACE_0` Vertex Data Contract

Baked losslessly into any GLB via `asset-pipeline/scripts/bake_vertex_data.py`:

```sh
blender -b --factory-startup --python-exit-code 1 \
  -P .agents/skills/asset-pipeline/scripts/bake_vertex_data.py -- \
  model.glb [out.glb] --samples 32 --ao-radius 0.85 --height-range 4.0 --wear-width 0.08 --scope scene
```

### Why `_SURFACE_0` instead of `COLOR_0`
- Standard glTF loaders (including Three.js `GLTFLoader`) automatically enable `material.vertexColors = true` whenever `COLOR_0` is present, multiplying raw packed channels straight into `diffuseColor` and tinting meshes magenta/cyan in stock viewers.
- Using the custom glTF attribute **`_SURFACE_0`** (`VEC4`, `componentType = 5123` `UNSIGNED_SHORT`, `normalized = true`) keeps `vertexColors = false`, preserves any artist-authored `COLOR_0`, and arrives in Three.js as `geometry.attributes._surface_0`.

### Channel Packing (Linear `[0, 1]`)

| Channel | Meaning | Decoding & Shader Use |
|---|---|---|
| `R` | Local ambient visibility (`1.0` = open, `0.0` = occluded) | Apply fully to indirect diffuse (`reflectedLight.indirectDiffuse *= mix(1.0, ao, uAoStrength)`) and lightly (`~0.35`) to direct diffuse so unshadowed local lights stay grounded in crevices. |
| `G` | Signed geometric curvature (`0.5` = flat, `> 0.5` = convex chamfer/edge wear, `< 0.5` = concave crease) | Decode `curv = (vSurface.g - 0.5) * 2.0`. Brighten/roughen worn convex edges (`max(curv, 0.0)`) and deepen concave joints (`max(-curv, 0.0)`). |
| `B` | Linear height above nearest downward support surface divided by `height_range_m` | Recover exact metres `heightM = vSurface.b * uHeightRangeM` (reading `height_range_m` from `gltf.parser.json.asset.extras.surface_data`). Compute damp baseboard/dirt mask in the fragment shader (`1.0 - smoothstep(0.0, uDirtHeightM, heightM)`) so tall planar walls never stretch a clamped gradient. |
| `A` | Deterministic per-island variation hash (`[0, 1]`) | Subtle per-block tonal breakup (`1.0 + (vSurface.a - 0.5) * 2.0 * uIslandVar`) invariant across UV seams and material splits. |

### Metadata (`asset.extras.surface_data`)
```json
{
  "version": 1,
  "attribute": "_SURFACE_0",
  "channels": ["ao", "curvature", "ground_height", "island_var"],
  "height_range_m": 4.0,
  "ao_radius_m": 0.85,
  "wear_width_m": 0.08,
  "samples": 32,
  "scope": "scene"
}
```

### Runtime Shader Hook Guardrails (Three.js / WebGL)
- **Dual-compilation safety:** Materials rendered both directly to screen and into offscreen post-processing render targets compile twice with different defines. Share a single uniform object per material group; never cache a single `shader` reference.
- **Explicit `customProgramCacheKey`:** Always override `customProgramCacheKey` to include structural variant flags so closures never collide in the program cache.
- **Idempotent patching:** Track a patched flag on `material.userData` so runtime texture swaps (`material.needsUpdate = true`) never double-inject shader chunks.
- **Missing-attribute guard:** Only bind the `_SURFACE_0` path onto geometries that actually carry `_surface_0` (or guard via `#ifdef`), so unbaked fallback meshes never read `vec4(0.0)` and turn black.

## 2. Floating Mesh Decal Contract

Use floating mesh decals for localized surface storytelling (scorch marks, seepage rings, cracks, weathered markings, grime trails) that break tiling repetition without baking unique world textures:

- **Naming & extras:** Name decal nodes `decal_<id>` with `extras.decal = { "layer": <int>, "host": "<section_id>" }`.
- **Parenting & cutaway:** Parent every decal under the same section node as its host wall or floor so interior/ceiling cutaway hides decals alongside their supporting architecture.
- **Geometry offset:** Conform the decal mesh to its receiver surface and offset `0.002–0.006 m` along the geometric normal so stock viewers show zero z-fighting.
- **Runtime material flags:**
  - `transparent: true` (glTF `alphaMode: "BLEND"`)
  - `depthTest: true`, `depthWrite: false`
  - `polygonOffset: true`, `polygonOffsetFactor: -2`, `polygonOffsetUnits: -2`
  - `castShadow: false`, `receiveShadow: true`
  - `renderOrder = 10 + layer` for deterministic stacking
  - Exclude decals from click-to-walk raycasts, support BVHs, and AO occlusion.
