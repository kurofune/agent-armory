# Separable Light-Basis Baking & Scene Lighting Selection (`light-basis/1`)

`scripts/bake_light_basis.py` bakes exact offline multi-bounce diffuse light transport per separable emitter group (e.g. `sky`, `fire`, `pit`) into compact glTF `TEXCOORD_1` atlases and room-tagged L1 RGB spherical harmonic probes. At runtime, light transport is linear in the emitters:

```glsl
vec3 lbRadiosity = w_sky * sampleGroup(sky) + w_fire * sampleGroup(fire) + w_pit * sampleGroup(pit);
irradiance = lbRadiosity * PI; // exact 1:1 parity with Three.js BRDF_Lambert (RECIPROCAL_PI)
```

## 3-Tier Scope Rules (Bundle vs Scene vs Game)

1. **Bundle invariants (never build, any game):**
   - No TAA-dependent stochastic runtime GI/SSR (smears stylized/painterly passes and requires motion vectors across every material).
   - No unoccluded 3D irradiance grids across multi-story floor slabs (use room/zone-tagged SH probes instead).
   - No forked bundle scripts inside a game repo.
2. **Scene-type selector (pick only what the scene physics earn):**

| Scene type | Light-basis atlas | Real-time sun / shadows | Probes (`--nav`) | Capsule / shaft |
|---|---|---|---|---|
| **Fixed multi-room diorama / interior** | All static groups (`8–16+` texels/m, RGBM or scalar) | Baked `sky` group (or discrete time-of-day groups) | Room-tagged L1 SH from nav zones | Both |
| **Wide outdoor vista / harbor (`>100 m`)** | `sky` bounce only (`4–8` texels/m) | Live directional key + fitted / 2-cascade shadow map | Sparse district probes | Neither (planar water if flat sea) |
| **Dense character / prop bench** | None (use `bake_vertex_data.py` `_SURFACE_0`) | Plate rig | Receiving scene probe + PMREM | Neither |
| **Modular / procedural runtime kit** | None per-module (`_SURFACE_0` per piece) | Live key | `--probes-only` after layout assembly | Capsule only |

3. **Per-game taste (lives in each repo's `docs/asset-pipeline.md`, never in this bundle):** tone mapper choice, painterly/stylized post filters, time-of-day/mood curves, exposure targets.

## Data Contract (`light-basis/1`)

- **UV channel:** `TEXCOORD_1` (`flipY = false` in Three.js). `_SURFACE_0`, sockets, cutaways, and `walkable` extras are preserved across UV2 chart splits.
- **Fail-closed integrity:** `source.glb_sha256` must match the shipped GLB; runtime should fall back cleanly and log a warning on hash mismatch. Bake order is build → `bake_vertex_data.py` → `bake_light_basis.py`; a later `bake_vertex_data.py` run is a lossless patch (geometry and `TEXCOORD_1` untouched), so it re-pins a manifest beside the GLB (`light-basis.json` or `*/light-basis.json`) that pinned the old bytes. Any other rewrite of the GLB needs a rebake.
- **Physical roofs included:** Cutaway roofs and vaults remain enabled as Cycles occluders/bouncers during baking so hiding a roof for camera sightlines never admits daylight into sealed rooms.
- **Buried-seam invalidation:** Texels whose short outward BVH probe hits a backface inside an overlapping solid are marked invalid and healed via 8-neighbor dilation (`>= 8 px`) before encoding.
- **Sub-texel charts:** A chart thinner than one texel (a 2 cm bevel at 6 cm per texel) covers no texel centre, so the lightmap raster bakes nothing for it and the runtime would sample empty atlas. The baker claims every uncovered texel a triangle footprint touches and has Cycles evaluate each one on its own 2 mm sample quad at that surface point, so a V-groove between two blocks is lit as a groove, not copied from a neighbour; the manifest counts them in `sub_texel_texels_claimed`.
- **Formats (`--mode rgbm|scalar|both`):**
  - `rgbm8` (RGBA8 PNG per group): `decode = tex.rgb * (tex.a * max_range)` — full HDR colored multi-bounce with `LinearFilter` and `generateMipmaps = false` (mip-averaging RGB and M separately corrupts RGBM).
  - `scalar_gamma2_rgb8` (RGB8 PNG, 3 groups per atlas): `decode = (tex.c^2 * scale) * tint` — ultra-compact single-fetch transport (manifest records `chroma_residual_rms` vs RGB).
- **Room-tagged SH probes:** `probes[]` carries `{ p: [x,y,z], layer, zone, sh: { <group>: [[r,g,b] x 4] } }` in glTF Y-up, fitted directly to Three.js's `L0 + L1` irradiance basis (`0.886227, 1.023326 * n.y, 1.023326 * n.z, 1.023326 * n.x`). Runtime blends only same-zone/same-layer probes so stacked rooms never leak light.

## Runtime Shader Guardrails

- **Never double-count light:** When `light-basis/1` drives static receivers, disable global ambient/hemisphere and unshadowed static point lights on those receivers (keep only dynamic moving lights such as a player lamp).
- **Bypass redundant AO:** Lower or bypass `_SURFACE_0` indirect AO attenuation on baked static receivers—Cycles already solved exact multi-bounce occlusion.
- **Room reflection probes carry room-wide light only:** An environment map is sampled by direction, not position, so a local emitter painted into it (a glowing pit below, a single window) reflects off every metal surface in the room, including faces turned away from it. Put only light that surrounds the whole room in the probe; a local emitter reaches surfaces through its light-basis group.
- **Shared uniforms + explicit `customProgramCacheKey`:** Keep light-basis uniforms on one shared object across multi-target shader compilations.
