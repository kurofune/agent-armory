# Low-poly fidelity: making a game mesh read like the sculpt

How to turn a multi-million-triangle sculpt (for example a Tripo generation with albedo, ORM and normal textures) into a
real-time asset that looks the same in the engine, and how to prove it did. Written for the optimisation pass and for
route decisions in stage 3 of `asset-pipeline`; that skill's rule still holds: keep the generator's full mesh and
textures until the asset is approved, and run every reduction through `mesh_prep.py`'s reduction guard.

**Evidence labels.** A linked claim comes from that source. **(tested)** means run on this machine with Blender 5.2.2,
Godot 4.7.2 or FLIP while writing this (2026-12-02). **(derived)** is arithmetic or inference from the cited facts;
treat it as a starting value and calibrate it. **(unverified)** means no source was confirmed; section 13 lists them all.

## 0. Rules to apply first

1. **Split the detail by carrier.** Silhouette comes only from triangles. Interior form comes from the baked normal
   map. Contact darkness comes from baked AO. Ink in creases comes from a baked curvature/cavity map. A reduction
   without the bakes is a different, worse asset.
2. **Budget by pixels at the closest camera, never by a reduction ratio.** Keep silhouette error at or under 1 screen
   pixel, and give the texture at least 1 texel per screen pixel there (section 2).
3. **Aggregate geometry does not decimate.** Hair, fur, fringe and braids collapse into mush under edge-collapse.
   Rebuild them as opaque clumps or alpha-scissor cards (section 7).
4. **Sync the tangent space end to end.** Bake in Blender (MikkTSpace, +Y green), triangulate before the bake, export
   the same triangulated mesh with tangents, import in Godot with no Y flip (sections 4 and 11).
5. **Project with a cage, split UVs at every hard edge, and fix skew with geometry**, never by painting the map.
6. **Bake 16-bit, dither to 8-bit, pad 16 px at 2K and 32 px at 4K**, and keep UV gutters twice the padding.
7. **Combine normal maps with reoriented normal mapping, offline.** Godot's detail-normal slot is a linear mix, which
   flattens both maps (section 6).
8. **Keep everything the screen-ink pass must see in the opaque pass.** Alpha-blended surfaces are absent from Godot's
   depth and normal-roughness textures, so they get no ink (sections 7 and 9).
9. **Judge under the game shader with the light swept across the surface.** A hard shadow cut shows normal errors that
   smooth PBR lighting hides (section 9).
10. **Verify against the source with the same camera and lights**: surface distance, silhouette XOR, FLIP error map,
    then the game-distance and mip check (section 10). A machine pass proves plumbing; the look still goes to
    `art-review`.

## 1. What carries what

A normal map stores direction only: the baker "only sees changes in direction, not depth"
([Marmoset baking tutorial](https://marmoset.co/posts/toolbag-baking-tutorial/)), and "a normal map baker can only see
direction, it doesn't care about depth"
([EarthQuake, skew thread](https://polycount.com/discussion/147227/skew-you-buddy-making-sense-of-skewed-normal-map-details)).
So a baked surface is convincing face-on and flat in profile. "Polygons define the shape of the model, don't waste
polys where they don't add to the silhouette" ([Polycount: Topology](http://wiki.polycount.com/wiki/Topology)).

| Detail in the sculpt | Carrier in the game asset | Fails when |
|---|---|---|
| Outline, anything seen in profile, anything that casts a shaped shadow | Triangles | The form is larger than 1 px in profile and was left to the normal map |
| Muscle striation, folds, weave, hammer marks, stitching | Tangent-space normal map baked from the sculpt | Texel density is under about 2 texels per feature (section 2) |
| Darkness where parts meet or fold | AO baked from the sculpt | Baked from the low mesh, which has no folds |
| Ink in creases, wear on edges | Curvature/cavity baked from the sculpt | Thresholded finer than 2 texels, so it shimmers |
| Hair strands, fur, fringe | Clump geometry or alpha-scissor cards | Edge-collapse decimated |

**Rule.** For each visible feature, ask whether it is ever seen in profile at the closest camera at more than 1 px. If
yes it needs triangles; if no it belongs in a map.

## 2. Budgets

**What shipped games spend on a hero.**

| Title | Figure | Source |
|---|---|---|
| God of War (2018), Kratos | "80,000 polygons in total, with 32,000 for the face" (PS3 model: 64,000) | [PlayStation Blog, quoting art director Rafael Grassetti](https://blog.playstation.com/2019/12/16/the-polygonal-evolution-of-5-iconic-playstation-characters/) |
| Hunt: Showdown, hunters | LOD0 35,000–70,000 tris; LOD3 5,000–8,000. Grunts LOD0 25,000–35,000 | [CRYENGINE character budgets](https://www.cryengine.com/docs/static/engines/cryengine-5/categories/23756816/pages/23307976) |
| Guilty Gear Xrd (cel-shaded, no normal maps) | "around 40000 triangles in average", "Details were directly modeled-in with geometry", about 500 bones | [Motomura, GDC 2015 handout](https://www.ggxrd.com/Motomura_Junya_GuiltyGearXrd.pdf) |

Notice the face share (40% for Kratos) and that the cel-shaded game with no normal maps spends its triangles on
modelled detail. Official totals for newer heroes (Aloy, Ellie, MetaHuman LOD0) were not found **(unverified)**.

**Vertices cost more than triangles.** UV seams, hard edges and material changes each duplicate vertices; "Vertex count
is ultimately more important for performance and memory than the triangle count"
([Polycount: Polygon Count](http://wiki.polycount.com/wiki/Polygon_Count)). A hard edge placed on a UV seam is free.

**Silhouette budget (derived).** Measure screen density at the closest camera the game uses:
`px_per_m = viewport_height_px / (2 · distance_m · tan(fov_y / 2))`, or measure it from a bench capture as the model's
pixel height over its height in metres. Both Godot ("The default mesh LOD threshold of 1 pixel is tuned to look
perceptually lossless", [Mesh LOD](https://docs.godotengine.org/en/stable/tutorials/3d/mesh_lod.html)) and Simplygon
("Any displacement of features (geometric silhouette / texture stretch / normal discrepancies) should be below the
visible threshold, i.e. less than the size of a pixel",
[Deviation and size on screen](https://documentation.simplygon.com/SimplygonSDK_9.1.42900.0/concepts/deviationscreensize.html))
set the bar at 1 pixel. So the allowed geometric error is `1 / px_per_m` metres:

- A fighter 1.9 m tall filling 35% of a 1080-row frame: 200 px/m, so 5 mm of error is invisible.
- A head 0.25 m tall filling 60% of the frame: 2,600 px/m, so the limit is 0.4 mm.

A round cross-section of radius `r` drawn with `n` sides misses the true circle by `r · (1 − cos(π / n))`. Sides needed
for a 1 px miss: `n ≥ π / acos(1 − 1 / r_px)`, with `r_px = r · px_per_m`.

| Radius on screen | Sides needed |
|---|---|
| 4 px (a braid or ring at broadcast distance) | 5 |
| 10 px (a forearm at 200 px/m) | 7 |
| 40 px | 15 |
| 130 px (the same forearm at 2,600 px/m) | 26 |

**Where the triangles go.** Order of spend: outline and large forms; joints that bend (shoulders, elbows, knees, hips,
mouth corners, fingers: "Topology is the most important where the model has to deform the most",
[Polycount: Topology](http://wiki.polycount.com/wiki/Topology)); the face and hands; then nothing, the normal map has
the rest. Flat or gently curved interiors (back, thigh, a mask's cheek plate) take very few.

**Texel density (derived).** `texels_per_m = sqrt(texture_px² · uv_fill / surface_area_m²)`. Hold it at or above
`px_per_m` for the closest camera, and keep it consistent between parts that sit side by side; texel density exists "to
make asset textures cohesive compared to each other"
([Beyond Extent: texel density](https://www.beyondextent.com/deep-dives/deepdive-texeldensity)), with more for whatever
the camera inspects. A feature needs about 2 texels across to survive a bake; Marmoset's tutorial says details under
1 pixel "will not be recorded properly".

| Part (area) | Map | Density at 70% UV fill | Finest feature that survives (2 texels) |
|---|---|---|---|
| Brute body, about 2.4 m² | 1024 | 550 px/m | 3.6 mm |
| | 2048 | 1,100 px/m | 1.8 mm |
| | 4096 | 2,200 px/m | 0.9 mm |
| Mask or bracer, about 0.06 m² | 1024 | 3,500 px/m | 0.6 mm |

Hunt's hunters use a 1024 face, 512 hair and 2048 eyeballs as separate materials
([CRYENGINE budgets](https://www.cryengine.com/docs/static/engines/cryengine-5/categories/23756816/pages/23307976)).
Mipmaps cost "roughly 33%" more memory and VRAM compression cuts it "by a factor between 4 and 6"
([Godot: importing images](https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_images.html)).

**Rules.**
- State the closest camera's `px_per_m` before choosing any count or resolution.
- Hero character, all parts, LOD0: 60,000–100,000 triangles is in line with shipped work; a figure far below that for
  a close-up hero needs a reason **(derived from the table above)**.
- Give the head its own UV share or its own map so its density matches the close-up camera.
- A body at 1024 loses every feature finer than about 4 mm. Use 2048 for broadcast-only assets and 4096 where the
  camera closes in.

## 3. Reduction route: decimate, retopologise, or rebuild

| Part type | Route | Why |
|---|---|---|
| Skinned body, face, hands | Retopology with quad edge loops at joints | "The automatic remesh tools generally don't result in topology that lends itself to deformation" ([Blender manual: Retopology](https://docs.blender.org/manual/en/latest/modeling/meshes/retopology.html)) |
| Rigid or near-rigid parts (mask, belt, bracers, rings, weapon) | Edge-collapse decimation, then bake | Blender's Decimate is meant for meshes that are "the result of complex modeling, sculpting" ([Decimate modifier](https://docs.blender.org/manual/en/latest/modeling/modifiers/generate/decimate.html)); triangles are fine on a game mesh when "every edge [is] there for a reason" ([Polycount: Topology](http://wiki.polycount.com/wiki/Topology)) |
| Hair, fur, fringe, braids, cloth tatters | Rebuild as clumps or cards (section 7) | Collapse merges separate strands into one blob |

**Decimation.** Collapse mode "merges vertices together progressively, taking the shape of the mesh into account"; its
vertex group and Factor steer where triangles are kept, and Symmetry holds one axis
([Decimate modifier](https://docs.blender.org/manual/en/latest/modeling/modifiers/generate/decimate.html)). Paint that
group high on the outline, joints and face. Stop on the error bound, never on a ratio: Simplygon's processors "can be set to run
until the scene is optimized for a certain amount of pixels on the screen"
([Simplygon docs](https://documentation.simplygon.com/SimplygonSDK_9.1.42900.0/concepts/deviationscreensize.html)),
and the same triangle ratio leaves a different error on every asset **(derived)**.

**UVs after reduction.** A baked map is tied to the low mesh's UVs and vertex normals. "You should avoid changing the
UVs after baking the normal map" ([Polycount: Texture Baking](http://wiki.polycount.com/wiki/Texture_Baking)). So fix
the order: reduce, unwrap the low mesh, bake onto it. Carrying the sculpt's UVs through a collapse stretches them and
keeps the generator's fragmented islands, each of which costs padding and duplicated vertices **(derived)**.

**LODs.** Godot generates index-only LODs on import with meshoptimizer, selects by screen-space error (project setting
`Rendering > Mesh LOD > LOD Change > Threshold Pixels`, default 1), and warns that generation "may occasionally
introduce rendering issues (especially in skinned meshes)"; hand-made LODs go through visibility ranges
([Mesh LOD](https://docs.godotengine.org/en/stable/tutorials/3d/mesh_lod.html)). One normal map can serve several LODs
when the hard edges sit on UV seams, since that leaves "less extreme gradients" in the map
([EarthQuake, hard-edges thread](https://polycount.com/discussion/107196/making-sense-of-hard-edges-uvs-normal-maps-and-vertex-counts)).

**Rules.**
- Anything that bends gets retopology; anything rigid may be decimated; anything fibrous is rebuilt.
- Reduce, then unwrap, then bake. Re-bake after any UV, normal or triangulation change.
- Build LOD1 and beyond only after LOD0 is approved; check skinned auto-LODs in motion or switch them off for that mesh.

## 4. Baking the normal map

**Tangent space must match.** Tangent-space normals are "more like an encoding"; a mismatch between baker and shader
"results in shading seams" ([mikktspace.com](http://www.mikktspace.com/)). MikkTSpace is the common standard: Blender
uses it (same page), glTF says clients "SHOULD calculate tangents using default MikkTSpace algorithms" when a mesh has
none and fixes `bitangent = cross(normal.xyz, tangent.xyz) * tangent.w`
([glTF 2.0 spec](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html)), and Godot's importer will "generate vertex
tangents using Mikktspace if the input meshes don't have tangent data" while recommending that the modelling tool
export them ([Godot import configuration](https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/import_configuration.html)).
Godot needs "X+, Y+ and Z+ coordinates, this is known as OpenGL style"
([StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html)), which is
Blender's default ([Normal Map node](https://docs.blender.org/manual/en/latest/render/shader_nodes/displacement/normal_map.html)).
Unreal, 3ds Max and DirectX-style maps are Y−
([Polycount: technical details](http://wiki.polycount.com/wiki/Normal_Map_Technical_Details)). One residual difference:
MikkTSpace's reference shader rebuilds the bitangent per pixel from unnormalised vectors, whereas Godot 4.7 builds it
per vertex (`scene_forward_clustered.glsl`, `normalize(cross(r_normal, r_tangent) * binormal_sign)`) and interpolates
it. On a well-behaved low mesh the gap is small **(derived; watch for it on long thin triangles with strongly bent
normals)**.

**Triangulate first.** The interpolated tangent frame depends on which diagonal splits each quad, so "simply
triangulate the model before baking and export" ([mikktspace.com](http://www.mikktspace.com/)). A mismatch shows as
"x-shaped smoothing errors" ([Marmoset tips](https://docs.marmoset.co/docs/tips-tricks/)).

**Projection.** The baker casts rays from an inflated copy of the low mesh inward to the sculpt. Use the averaged
projection (a cage): with explicit mesh normals, hard edges "cause the bake to miss parts of the high-res mesh, causing
errors and seams" ([Polycount: Texture Baking](http://wiki.polycount.com/wiki/Texture_Baking)). With an averaged cage,
"the use of hard edges is completely irrelevant to the baked end result"
([hard-edges thread](https://polycount.com/discussion/107196/making-sense-of-hard-edges-uvs-normal-maps-and-vertex-counts)).
Set the cage distance to just enclose the sculpt; too large and a ray picks the neighbouring surface (fingers, braid
against shoulder), too small and it misses. Blender's own words: without a cage "the rays will conform to the mesh
normals. This produces glitches on the edges"
([Blender: Render Baking](https://docs.blender.org/manual/en/latest/render/cycles/baking.html)).

**Neighbouring parts.** Bake each part against only its own source so close surfaces do not capture each other:
explode the parts, or match by name (`_low` / `_high` in
[Substance](https://helpx.adobe.com/substance-3d-bake/features/matching-by-name.html), bake groups in
[Toolbag](https://docs.marmoset.co/docs/bake-groups/)). In headless Blender, bake one part per run with only that
part's sculpt selected.

**Skew and waviness.** Rays follow the cage's averaged vertex normals, so where those tilt away from the face normal a
raised detail is recorded sheared, and a shallow round shape comes out wavy. The cure is geometry: "making sure the
vertex normals match up as well as possible to the face normals" by adding supporting edge loops, and matching the low
shape to the sculpt ("The greater the difference in curvature, the more problems you're going to have")
([skew thread](https://polycount.com/discussion/147227/skew-you-buddy-making-sense-of-skewed-normal-map-details),
[waviness thread](https://polycount.com/discussion/81154/understanding-averaged-normals-and-ray-projection-who-put-waviness-in-my-normal-map)).
Tall floating details skew most, so keep studs and rivets shallow and sloped in the sculpt
([Polycount: Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling)). Painting the fault out of the
map is a destructive workflow: it is redone on every re-bake.

**Hard edges and UV splits.** "To avoid artifacts, you must split your uvs where you use hard edges"; the reverse is
optional, and a hard edge on a UV seam adds no vertices
([hard-edges thread](https://polycount.com/discussion/107196/making-sense-of-hard-edges-uvs-normal-maps-and-vertex-counts)).
Mechanical parts usually want a hard edge wherever the surface turns more than about 45°
([Polycount: Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling)). Hard edges on seams also help
the map survive "lower resolutions, mips and LODs" ([Marmoset baking tutorial](https://marmoset.co/posts/toolbag-baking-tutorial/)).

**Padding.** Minimum edge padding is 2 px at 256, 4 at 512, 8 at 1024, 16 at 2048, with gutters twice the padding,
ideally extended to fill all empty space ([Polycount: Edge padding](http://wiki.polycount.com/wiki/Edge_padding)). By
the same doubling, 32 px at 4096 **(derived)**. Blender's margin exists "to avoid discontinuities at UV seams, due to
texture filtering and mip-mapping"; its slider runs 0–64 px.

**Precision and sampling.** "A lack of precision with 8-bit normal maps causes banding"; bake at 16-bit and dither down
([Marmoset baking tutorial](https://marmoset.co/posts/toolbag-baking-tutorial/),
[Polycount: Texture Baking](http://wiki.polycount.com/wiki/Texture_Baking)). Supersample: bake at twice the size and
scale down, then re-normalise. Godot's PNG loader converts 16-bit components to 8-bit (`drivers/png/png_driver_common.cpp`),
so the dithered 8-bit file is what ships and the 16-bit file stays in `art/`.

**Mirroring and overlaps.** Only one copy of each UV shell may sit in the 0–1 square at bake time; move mirrored or
duplicated shells exactly 1 unit away. Bake from the whole mirrored mesh, never a deleted half
([Polycount: Texture Baking](http://wiki.polycount.com/wiki/Texture_Baking),
[Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling)).

**Rules.**
- Blender bake, +Y green, MikkTSpace; triangulate before baking; export that exact mesh with tangents.
- Cage on. Cage distance: start at 1–2% of the part's bounding diagonal and raise it until no texel misses
  **(derived)**. When the sculpt was aligned to the low mesh by a fit, `max(12 mm, 1.6 × the fit's p95 residual)` has
  worked on a full body.
- One part per bake. Hard edges only on UV seams. Fix skew and waviness in the low mesh.
- Margin 16 px at 2K, 32 px at 4K. Bake to a 16-bit float target at twice the final size, downscale, re-normalise,
  dither to 8-bit.

## 5. The other baked maps

| Map | What it holds | Bake it from | Use here |
|---|---|---|---|
| AO | How much ambient light reaches each point. Toolbag's default is 256 rays, "512+ will result in high quality" ([Toolbag baking attributes](https://docs.marmoset.co/docs/baking-attributes/)) | The sculpt, projected to the low mesh. Combining a sculpt AO with a low-mesh AO of the assembled character adds part-to-part contact ([Polycount: AO map](http://wiki.polycount.com/wiki/Ambient_occlusion_map)) | Shadow fill in folds, the dark under a cloak, belt, or armor plates. Godot's AO slot affects ambient light only by default ([StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html)) |
| Curvature / cavity | Convex against concave, mid-grey for flat | The sculpt. A low mesh has only low-mesh creases | Cavity ink, edge wear, grime masks |
| Thickness | How thin the part is; Toolbag: "Thinner areas create bright values" | The sculpt, rays cast inward | Backlight on fur tips and fringe, thin leather |
| Position, height | Rest-space position; signed distance between low and sculpt | The low mesh; both meshes | Gradients (dirt from the feet up), parallax, shell offsets |
| Object-space normal | Direction in rest space | The sculpt | "an excellent source for generating directional masks" (same Toolbag page); also the stable intermediate for re-deriving a tangent map on a changed mesh |

Floating details need care with AO: bake them as a separate object with shadow casting off, or they leave a halo
([Polycount: Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling)).

**Rules.**
- Bake AO and curvature from the sculpt in the same run and at the same size as the normal map, so all three share
  texel-exact edges.
- Store them as linear 8-bit with mipmaps; pack AO, cavity and thickness into one RGB texture when one shader reads
  all three.
- Keep grime out of the albedo: these maps drive runtime layers.

## 6. Combining a baked normal with an existing detail normal

Two cases arise with generated sculpts.

**The sculpt has its own normal texture.** A Blender selected-to-active normal bake records the source's shading
normal, so a Normal Map node on the sculpt's material is carried into the bake along with the geometry
**(tested: high-frequency energy of the baked map rose from 0.0003 to 0.074 when the source gained a normal map)**.
Wire the sculpt's normal texture into its material before baking and no later combine is needed.

**The low mesh already has a detail normal on the same UVs**, for example a tiling skin-pore or leather-grain map, or
the canonical body's own map. Blend with reoriented normal mapping (RNM). Of the common methods, linear blending
"flattens" both inputs, overlay still looks incorrect, UDN "leads to some detail reduction over flatter base normals",
and RNM "can make a difference in terms of retaining more detail, and at a similar instruction cost"
([Barré-Brisebois and Hill, Blending in Detail](https://blog.selfshadow.com/publications/blending-in-detail/)). Their
code, on raw 0–1 samples, with the baked geometry normal as base `t` and the fine map as detail `u`:

```glsl
vec3 t = base.xyz   * vec3( 2.0,  2.0, 2.0) + vec3(-1.0, -1.0,  0.0);
vec3 u = detail.xyz * vec3(-2.0, -2.0, 2.0) + vec3( 1.0,  1.0, -1.0);
vec3 r = normalize(t * dot(t, u) - u * t.z);   // write r * 0.5 + 0.5
```

RNM can return a negative z; before saving to a two-channel format, "clamp z to 0 and renormalise" (same article).
That matters in Godot, which reads only red and green and rebuilds z as a non-negative value (`NORMAL_MAP`: "The blue
channel is ignored", [spatial shader reference](https://docs.godotengine.org/en/stable/tutorials/shaders/shader_reference/spatial_shader.html)).

Godot's built-in detail slot is a linear blend: `detail_norm = mix(NORMAL_MAP, detail_norm_tex.rgb, detail_tex.a)`
(`scene/resources/material.cpp`, 4.7). It suits a masked swap, not layering.

**Rules.**
- Prefer baking the sculpt's normal texture through the bake.
- Otherwise combine offline with RNM, clamp z, renormalise, then dither to 8-bit. Combine at runtime only for a tiling
  micro-detail map, with RNM in the surface shader.
- Renormalise after every edit, resize or blend; unnormalised texels make highlights "speckle like crazy"
  ([Polycount: Normal map](http://wiki.polycount.com/wiki/Normal_map)).

## 7. Hair, fur and fibrous parts

**The three constructions.**

| Construction | How | Good for | Cost |
|---|---|---|---|
| Opaque clump geometry | Model locks as solid tapered volumes; strand detail in the baked normal and cavity maps | Stylised and inked looks; matted hair, dreadlocks, braids, beards | Triangles only. Sorts, shadows and inks like any mesh |
| Alpha-scissor cards | Flat or bent strips with a strand texture, cut by an alpha threshold | Wispy ends, fringe, fur edges, flyaways | Aliased edges, thinning with distance, overdraw |
| Alpha-blended cards | The same strips with soft alpha | Realistic soft hair | Sorting artefacts, no shadows, absent from screen-space buffers |

Shipped evidence for clumps in a toon look: Guilty Gear Xrd models character detail in geometry and uses no normal
maps ([GDC 2015 handout](https://www.ggxrd.com/Motomura_Junya_GuiltyGearXrd.pdf)). Godot's own guidance: alpha hash is
"suited for realistic-looking hair, although stylized hair may work better with alpha scissor"
([StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html)).

**How cards interact with the renderer (Godot 4.7).**
- *Sorting.* Blended materials are "sorted back to front... based on the Node3D's position, not the vertex position",
  and there is no order-independent transparency
  ([3D rendering limitations](https://docs.godotengine.org/en/stable/tutorials/3d/3d_rendering_limitations.html)), so
  overlapping blended cards inside one mesh cannot sort. Alpha scissor "doesn't exhibit transparency sorting issues".
  The classic blended-hair answer is a pass sequence: prime depth with the opaque texels, draw opaque parts, then
  back-facing blended parts, then front-facing ones
  ([Scheuermann, ATI 2004](https://web.archive.org/web/2016/http://developer.amd.com/wordpress/media/2012/10/Scheuermann_HairRendering.pdf));
  Godot's Depth Pre-Pass mode is the same idea and is "mostly correct".
- *Shadows.* Alpha-blended materials "can't cast shadows"; scissor, hash and depth pre-pass can.
- *Screen-space ink.* "Transparent objects are not rendered to the normal-roughness buffer", and transparent materials
  do not appear in the screen or depth textures (same Godot pages). An ink pass that reads depth and normals draws
  nothing for blended hair and draws the body's lines through it.
- *Card edges become ink.* Every scissor-cut edge is a real depth step, so a depth-edge ink pass outlines each card
  **(derived)**. Few broad clumps give deliberate inked locks; many thin cards give a crawling tangle at distance.
- *Aliasing.* MSAA "does not reduce transparency aliasing for materials using the Alpha Scissor transparency mode"
  ([3D antialiasing](https://docs.godotengine.org/en/stable/tutorials/3d/3d_antialiasing.html)). Alpha antialiasing
  (alpha to coverage) fixes that with MSAA at 2× or more, with the edge value strictly below the scissor threshold
  (defaults 0.3 and 0.5). Sharpen the alpha to one pixel first:
  `a = (a - cutoff) / max(fwidth(a), 0.0001) + 0.5`
  ([Ben Golus, Anti-aliased Alpha Test](https://bgolus.medium.com/anti-aliased-alpha-test-the-esoteric-alpha-to-coverage-8b177335ae4f)).
  Whether a scissor material with alpha antialiasing still writes to the normal-roughness buffer is **(unverified)**;
  Godot's `casts_shadows()` treats that combination as alpha, so test it before relying on ink over it.
- *Thinning with distance.* Mipmapped alpha loses coverage: "each mipmap has a different alpha test coverage", so
  foliage and hair fade out. Fix it in the texture by scaling each mip's alpha to "preserve the original alpha test
  coverage" ([Castaño, Computing Alpha Mipmaps](https://the-witness.net/news/2010/09/computing-alpha-mipmaps/)), or in
  the shader with `a *= 1 + mip_level * 0.25` (Golus, same article).

**Layering cards.** Unreal's generator builds "Multiple cards (3) per strand clump to give the appearance of volume",
adds single-strand flyaway cards, and trades count for width ("a higher number of clumps generates more cards that are
less wide"); its LOD chain steps from strands to cards to a solid mesh
([Hair Card Generator](https://dev.epicgames.com/documentation/en-us/unreal-engine/hair-card-generator-for-grooms-in-unreal-engine),
[Groom LODs](https://dev.epicgames.com/documentation/en-us/unreal-engine/setting-up-level-of-detail-for-grooms-in-unreal-engine)).
The portable pattern: an opaque inner shell that hides the scalp, clump cards over it, and a few flyaways at the outline.

**Shading.** Hair highlights run along the strand. The standard model is Kajiya-Kay with the tangent shifted along the
normal to give two offset highlights, multiplied by baked AO (Scheuermann, above). Godot exposes this as Anisotropy
with a flow map; it "is commonly used with hair" ([StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html)).
In a banded ink look with specular off, the read comes from clump silhouette, cavity ink and the shadow cut, so
anisotropy is optional **(derived)**.

**Fur, hide and fringe.** The dense technique is shells and fins: stacked offset layers for the body of the fur plus
alpha "fins" along the outline, as in Shadow of the Colossus
([Polycount: hair technique](http://wiki.polycount.com/wiki/HairTechnique)). For a stylised hide garment, build the
body as opaque geometry with the fur's clumping in the baked normal and cavity maps, then add alpha-scissor fringe
cards only along the hem and wherever the fur crosses the outline **(derived)**.

**Rules.**
- Long matted hair, braids, beards: opaque clumps. Give each lock real thickness and a tapered tip. Twelve to forty
  clumps read better than hundreds of cards at broadcast distance **(derived)**.
- Braids: a tube that keeps the plait's bulge in its outline, sides from the table in section 2, plait detail baked.
- Fringe and fur edges: alpha-scissor cards, threshold near 0.5, coverage-preserving mips, two-sided, one material per
  part. Keep every hair material out of plain alpha blend while a screen-space ink pass is in use.
- Decimating a hair or fur sculpt is a defect class. It may serve as the bake source for a clump mesh, never as the
  clump mesh itself.

## 8. Small hard-surface parts

**Floaters.** In the sculpt, small details can float above the surface without being welded, because the bake records
direction only ([Polycount: Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling)). Keep them
shallow, with sloped sides ("Extrusions on the high-poly model should be sloped", same page), and soften the border if
the baker offers it.

**Geometry or normal map (derived).** Compute the detail's height in pixels at the closest camera
(`height_m · px_per_m`):

| Height in profile | Carrier |
|---|---|
| Under 1 px | Normal map and cavity only |
| 1–3 px | Normal map; add geometry only where it breaks the outline |
| Over 3 px | Geometry, as cheap as the side-count table allows, plus a baked normal for the bevel |

A 6 mm stud is 1.2 px at 200 px/m and 16 px at 2,600 px/m. Forty studs as 5-sided cones cost 200–400 triangles, so a
hero belt gets real studs. Piercing rings are tori of 8 × 5 to 12 × 6 segments; a ring's tube is too thin for a
normal map to change its read.

**Ink.** Inverted-hull outlines draw nothing where meshes intersect ("Mesh Intersections do not produce contour
lines", [ASW toon line deck](https://docswell.com/s/ASW_Academy/5LVY67-GG-Toonline-Eng)); a screen-space pass does ink
every depth and normal step, so geometric studs gain rims up close and may speckle far away. Fade ink weight with
distance or drop the studs to normal-only in a far LOD **(derived)**.

**Trim sheets.** A trim sheet tiles in one direction and is mapped as long straight UV strips "to quickly add detail to
an asset with otherwise simple geometry"; unique marks are added on top with mesh decals
([Beyond Extent: trim sheets](https://www.beyondextent.com/deep-dives/trimsheets)). Insomniac's "Ultimate Trim" fixed
one trim layout and normal-map structure across a whole game for speed, memory and performance
([GDC 2015 abstract](https://www.gdcvault.com/play/1022323/The-Ultimate-Trim-Texturing-Techniques)). On a character
this fits straps: one strip of leather with stitching and a stud row can serve the belt, bracer straps and shin-wrap
bands at a density no unique bake of those thin parts would reach.

**Decals.** A decal is a transparent texture on a floating polygon; "For hard-edged decals use alpha test", and
normal-only decals need a renderer that blends per G-buffer channel
([Polycount: Decal](http://wiki.polycount.com/wiki/Decal)). On a skinned Forward+ character, bake such marks into the
maps or use a runtime layer stack in the surface shader **(derived; Godot's Decal node on skinned meshes is
unverified)**.

**Rules.**
- Decide each small part with the pixel-height table at the closest camera.
- Shallow, sloped floaters in the sculpt; separate object with shadows off for the AO bake.
- Repeating straps and bands share one trim strip; one-off plates get unique bakes.

## 9. Stylised, cel and ink looks

**A hard shadow cut magnifies normal errors.** "The smallest inconsistency in normals result in a super evident
artifact under Cel-shading" and "every little noise on the surface will become extremely distracting"
([Motomura, GDC 2015](https://www.ggxrd.com/Motomura_Junya_GuiltyGearXrd.pdf)). Waviness, tangent seams and 8-bit
banding that vanish under smooth lighting show as a stair-stepped or crawling shadow edge. Arc System Works avoided
normal maps for this reason, since texture data is "very resolution dependent", and put intent into vertex normals and
vertex colours. A look with hatching and painterly breakup hides more than clean cel does **(derived)**, but it still
needs the checks in section 10 run with the terminator on the part.

**Two outline families, different rules for the mesh.**

| | Inverted hull (mesh pass) | Screen-space edges (post pass) |
|---|---|---|
| How | A second, darker copy pushed out along vertex normals with front faces culled | Compare neighbouring depth and normal samples |
| Control | Per-vertex: Guilty Gear scales width with vertex-colour alpha ("0.0" none, "1.0" double; thin for hair and small parts) ([ASW deck](https://docswell.com/s/ASW_Academy/5LVY67-GG-Toonline-Eng)) | Global thresholds; "Inflexible to adjust line thickness and color for each part separately" (same deck) |
| Hard edges | Split normals tear the hull: "Hard Edges... causes broken lines". Store a second, smoothed normal set (ASW uses the tangent slot; Ameye bakes them to vertex colours) ([5 ways to draw an outline](https://ameye.dev/notes/rendering-outlines/)). Godot's Grow "requires shared vertices or smooth shading" | Unaffected |
| What makes a line | Real geometry only. A normal map adds none; intersections add none | Depth steps from real geometry; normal steps from the normal buffer |
| In Godot 4.7 | `next_pass` material with Cull Front and Grow, or the Stencil outline mode added in 4.5 ([StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html)) | `hint_depth_texture` plus `hint_normal_roughness_texture`, Forward+ only ([screen-reading shaders](https://docs.godotengine.org/en/stable/tutorials/shaders/screen-reading_shaders.html)) |

**What a screen-space pass sees after reduction.**
- *Depth edges* come only from triangles. Depth alone misses shallow steps: "many edges... were not detected, as the
  edgeDepth values between steps was too small", which is why normals are added
  ([Roystan, Outline Shader](https://roystan.net/articles/outline-shader/)). A fold that was geometry in the sculpt and
  is now only in the normal map loses its depth line.
- *Normal edges* do see the bake. Godot writes the final, normal-mapped normal to the normal-roughness buffer
  (`normal_roughness_output_buffer = vec4(encode24(normal)...)` after `NORMAL_MAP` is applied in
  `scene_forward_clustered.glsl`). So a baked crease can still be inked, and fine normal noise becomes ink speckle.
- Grazing angles give false depth edges; scale the depth threshold by view angle (Roystan, same article).

**Cavity ink from baked maps.** Ink that should sit in sculpted creases must come from a curvature or cavity map baked
from the sculpt (section 5); a cavity measured on the low mesh only knows the low mesh's creases. A thresholded map is
resolution bound, so keep inked features at least 2 texels wide and sample with mipmaps.

**Inner lines that hold in close-up.** Guilty Gear draws them as axis-aligned bars in the texture with UVs laid along
them, because "As long as the pixels are Aligned to an Axis they don't get any jaggie" (GDC 2015 handout). The same
trick suits straight inked seams on straps and plates.

**Rules.**
- Any form that must carry its own ink contour at game distance stays in geometry.
- Low-pass or lower the strength of baked normal detail finer than the ink pass can resolve at game size.
- For inverted-hull outlines, ship smoothed normals in a spare channel and paint line width per vertex. For
  screen-space ink, keep inked surfaces opaque or scissored.
- Review every baked part under the game shader with the key light swept through at least 8 directions.

## 10. Verification recipe

Run on every reduced part, against its source sculpt, before any look review. Keep the outputs beside the asset.

1. **Counts.** Record triangles, in-engine vertices, UV islands, texture sizes and the closest camera's `px_per_m`.
   *Pass:* inside the budget written for the part.
2. **Surface distance, both directions.** Sample each surface and measure to the other, in millimetres and as a share
   of the bounding diagonal. `mesh_prep.py`'s guard passes at p95 ≤ 0.2% and p99 ≤ 0.4% of the diagonal;
   PyMeshLab's [`get_hausdorff_distance`](https://pymeshlab.readthedocs.io/en/latest/filter_list.html) gives the same
   one-way sampling. Convert with section 2: the p99 distance should be at or under `1 / px_per_m`.
   *Fails as:* thinned limbs, filled gaps between locks, lost stud height.
3. **Silhouette XOR.** Render source and reduced mesh as flat masks from the same cameras (8 yaws × 3 pitches) at the
   closest camera's scale; XOR them. *Pass:* no XOR run thicker than 1 px at broadcast scale or 2 px at close-up scale
   **(derived)**. *Fails as:* faceted curves, shortened tips, a smooth edge where the sculpt was ragged.
4. **Same-light shading diff.** Render both under identical cameras and lights, once in neutral grey and once in the
   game shader, with the key light at 8 azimuths. Compare with
   [FLIP](https://github.com/NVlabs/flip), which "approximates the difference perceived by humans when alternating
   between two images" and writes an error map; use the mean as the single number
   ([FLIP paper page](https://research.nvidia.com/publication/2020-07_FLIP)).
   `uvx --from flip-evaluator flip -r source.png -t reduced.png -d out/` **(tested; default 67 pixels per degree, a 4K
   display 0.7 m wide seen from 0.7 m; set `-ppd` for other viewing conditions)**. Calibrate the pass mark so that
   known-bad builds fail and the source against itself at a one-pixel offset passes; start by flagging any view with
   mean FLIP above 0.05 or a bright connected blob in the error map **(derived, uncalibrated)**. Driving a reduction by
   image difference under varied views and lights, in place of geometric error, is the method of
   [Hasselgren et al. 2021](https://arxiv.org/abs/2104.03989).
5. **Game distance and mips.** Capture at the game's real framings and again at half and quarter resolution.
   *Fails as:* cards thinning or vanishing, colour bleeding in at UV seams, normal detail flattening so the surface
   turns smooth, ink turning to speckle.
6. **Tangent and seam check.** Light from above must brighten the tops of raised details; if they light from below the
   green channel is flipped ("handedness is perhaps the most common issue",
   [Marmoset baking tutorial](https://marmoset.co/posts/toolbag-baking-tutorial/)). Orbit a single light with a plain
   material and look along every UV seam and the mirror line.
7. **Deformation.** Pose skinned parts at the extremes of their clips and repeat steps 3 and 4 on those frames.
8. **Board.** Lay source and reduced crops side by side per view with the FLIP map, and hand the board to review
   (`build_board.py ab`).

**Failure atlas.**

| What you see | Cause | Fix |
|---|---|---|
| Lighting reversed top to bottom on every bump | Y− map in a Y+ engine | Flip green, or `process/normal_map_invert_y` |
| Hard line of mismatched shading along UV seams | Tangent basis differs between baker and engine; UVs or normals changed after the bake | Re-bake on the exported mesh; export tangents |
| Cross- or zig-zag shading inside quads | Triangulation changed after the bake | Triangulate before baking |
| Thin bright or dark line on a hard edge | Hard edge without a UV split, or projection without a cage | Split UVs there; bake with a cage |
| Details sheared sideways | Cage normals far from face normals; floaters too tall | Supporting loops; shallower floaters |
| Wavy bands around tubes and rims | Low shape too far from the sculpt's curvature | More sides or loops on the low mesh |
| Stair-stepped gradients on smooth areas | 8-bit bake | 16-bit bake, dithered down |
| Background colour creeping in at distance | Too little padding or gutter | Section 4 padding; fill empty space |
| Part of a neighbour stamped into the map | Ray distance too large; parts baked together | Smaller cage; one part per bake |
| Black or flat patches | Rays missed the sculpt | Larger cage; close holes in the sculpt |
| Sparkling highlights | Unnormalised map after an edit or resize | Renormalise |
| Smooth outline where the sculpt was lumpy | Outline detail left to the normal map | Add triangles on the outline |
| Hair or fur reads as a melted cap | Fibrous sculpt was decimated | Rebuild as clumps or cards |
| Hair thins out or vanishes far away | Alpha coverage lost in mips | Coverage-preserving mips or mip-scaled alpha |
| Ink missing over hair or showing the body through it | Hair is alpha blended | Opaque or scissor material |

## 11. Blender headless and Godot 4.7

**Blender 5.2 bake settings** (names from the Python API of the installed build; meanings from the
[manual](https://docs.blender.org/manual/en/latest/render/cycles/baking.html)).

| Technique | Setting |
|---|---|
| High to low | `scene.render.bake.use_selected_to_active = True`; sculpt selected, low mesh active. Join the sculpt's objects first: there is "a CPU fixed memory footprint for every object used to bake from" |
| Averaged projection | `use_cage = True` and `cage_extrusion = <metres>`. For hand control, `cage_object` set to a copy with "the same Topology (number of faces and face order)" |
| No-cage ray limit | `max_ray_distance` ("If zero, there is no limit"); the manual says it applies only without a cage |
| Tangent normal, +Y | `bpy.ops.object.bake(type="NORMAL")` with `normal_space="TANGENT"`, `normal_r="POS_X"`, `normal_g="POS_Y"`, `normal_b="POS_Z"` |
| Padding | `margin` in pixels (slider 0–64, default 16), `margin_type="EXTEND"`. The scene default is `ADJACENT_FACES`, which copies texels from across the seam; for tangent-space normals those are encoded in another island's frame **(derived: prefer EXTEND)** |
| 16-bit target | `bpy.data.images.new(name, w, h, alpha=False, float_buffer=True)`, colour space `Non-Color`, saved with `image_settings.color_depth="16"` |
| Target selection | The bake writes to the active, selected Image Texture node of the low mesh's material |
| AO | `type="AO"`; raise `scene.cycles.samples` (64–256). The AO ray distance setting is **(unverified)** in 5.2 |
| Curvature / cavity | Sculpt material: Geometry node `Pointiness` → Map Range (0.45–0.55 → 0–1) → Emission; `type="EMIT"` **(tested)**. Pointiness is per vertex, so it resolves detail only as fine as the sculpt's own vertices |
| Thickness | Sculpt material: Ambient Occlusion node with `inside=True`, `only_local=True` → Emission; `type="EMIT"` **(tested)** |
| Position / rest height | Low mesh alone: Geometry `Position` → Emission, `type="EMIT"`, `margin=0`, float target. The built-in `POSITION` pass returned values outside the mesh bounds in the test; check its range before use |
| Sculpt's own normal map | Wire it through a Normal Map node into the sculpt's material; the `NORMAL` bake includes it **(tested)** |
| Reduction | `DecimateModifier`: `decimate_type="COLLAPSE"`, `ratio`, `vertex_group` + `vertex_group_factor`, `use_symmetry`, `use_collapse_triangulate` |
| Quad remesh for a retopo start | `bpy.ops.object.quadriflow_remesh(mode="FACES", target_faces=…, use_preserve_sharp=True)`; not deformation-ready |
| Triangulate before bake | `TriangulateModifier` with `quad_method="SHORTEST_DIAGONAL"` (the default, and the order-independent split [mikktspace.com](http://www.mikktspace.com/) suggests) and `keep_custom_normals=True`, applied to the low mesh |
| Export | `bpy.ops.export_scene.gltf(export_tangents=True, export_apply=True, export_yup=True, …)`. `export_tangents` defaults to False. glTF expects occlusion in R, roughness in G, metallic in B ([Blender glTF manual](https://docs.blender.org/manual/en/latest/addons/scene_gltf2.html)) |

Minimal bake, as run in the test (81,920-triangle source to a 320-triangle target, 512 px, under 1 s per map on CPU;
the exported GLB carried `NORMAL, POSITION, TANGENT, TEXCOORD_0`):

```python
scene.render.engine = "CYCLES"; scene.cycles.samples = 16
b = scene.render.bake
b.use_selected_to_active = True; b.use_cage = True; b.cage_extrusion = extrusion_m
b.margin = 16; b.margin_type = "EXTEND"
b.normal_space = "TANGENT"; b.normal_r, b.normal_g, b.normal_b = "POS_X", "POS_Y", "POS_Z"
img = bpy.data.images.new("normal", size, size, alpha=False, float_buffer=True)
img.colorspace_settings.name = "Non-Color"
node = low.data.materials[0].node_tree.nodes.new("ShaderNodeTexImage")
node.image = img; low.data.materials[0].node_tree.nodes.active = node
bpy.ops.object.select_all(action="DESELECT")
high.select_set(True); low.select_set(True); bpy.context.view_layer.objects.active = low
bpy.ops.object.bake(type="NORMAL")
```

Run with `Blender --background --factory-startup --python-exit-code 1 --python <script> -- <args>`.

**Godot 4.7 import and material settings** (keys as written in `.import` files).

| Need | Setting |
|---|---|
| Use the baked tangents | Export them; `meshes/ensure_tangents=true` then only fills meshes that lack them, using Mikktspace |
| Y+ normal map as baked | `process/normal_map_invert_y=false` |
| Normal map compression | `compress/mode=2` (VRAM) with `compress/normal_map=1` gives RGTC, red and green only; shaders that read blue must rebuild z. `compress/mode=0` (lossless) for a hero map where RGTC blocks show under a hard shadow cut **(derived)** |
| Mipmaps on every 3D texture | `mipmaps/generate=true`; the importer default is false, so set it |
| Less sparkle from a detailed normal map | On the roughness/ORM texture set `roughness/src_normal` to the normal map's path: it "can help decrease specular aliasing slightly in 3D" ([ResourceImporterTexture](https://docs.godotengine.org/en/stable/classes/class_resourceimportertexture.html)). The screen-space roughness limiter is on by default |
| Colour maps at best quality | `compress/high_quality=true` (BPTC/BC7 on desktop) |
| Masks with alpha | `process/fix_alpha_border=true` for card albedo; off for data textures whose RGB must survive under zero alpha |
| LODs | `meshes/generate_lods=true`; threshold in `Rendering > Mesh LOD > LOD Change > Threshold Pixels`; per-node `lod_bias`; turn generation off for a skinned mesh that pops |
| Shadow cost | `meshes/create_shadow_meshes=true` |
| Hair or fringe material | Transparency Alpha Scissor, threshold 0.5, Cull Disabled; Alpha Antialiasing "Alpha Edge Blend" with edge 0.3 only when MSAA 3D is 2× or more. In a shader: `ALPHA_SCISSOR_THRESHOLD`, `ALPHA_ANTIALIASING_EDGE`, render mode `alpha_to_coverage` |
| Soft hair that must sort | Depth Pre-Pass (`depth_prepass_alpha`); accept that it leaves the screen-space buffers |
| Normal strength | `NORMAL_MAP_DEPTH` / `normal_scale`; keep 1.0 for a synced bake |
| AO map | `AO` reads a baked map and affects ambient light; `AO_LIGHT_AFFECT` extends it to direct light |
| Strand highlights | `ANISOTROPY` and `ANISOTROPY_FLOW` (flow map) |
| Mesh outline | Second material in `next_pass`: Cull Front, unshaded, Grow, on smooth-normal meshes; or the Stencil outline mode |
| Screen ink inputs | `hint_depth_texture` and `hint_normal_roughness_texture`: Forward+ only, opaque geometry only |

## 12. Worked case: a modular hero character

Starting values from the rules above for a stylized modular hero seen at medium-wide gameplay distance and in close-up **(derived; calibrate on the bench and replace with measured numbers)**:

| Part | Construction | LOD0 triangles | Maps | Watch for |
|---|---|---|---|---|
| Base body | Retopologised quads, loops at joints; face and hands dense | 25,000–35,000 | 4096 normal, AO, cavity from the sculpt; clean albedo | Density on the head; skew at fingers; pose check |
| Long hair | 12–40 opaque tapered clumps over a scalp shell; a few scissor cards at the tips | 8,000–15,000 | 2048 normal and cavity baked from the hair sculpt onto the clumps | Never the decimated sculpt; outline weight per lock |
| Hanging cords or braids | Plaited/tapered tube, 5–8 sides | 800–2,000 each | Share the hair/cloth set | Bulge in the silhouette outline |
| Rigid helmet or face guard | Decimated rigid mesh; hard edges on UV seams; real rivets if over 3 px | 3,000–5,000 | 2048 normal, AO, cavity; ORM for metal | Skew on rivets; mip seams at plate edges |
| Cloak or tunic skirt | Opaque body with baked fold clumping; scissor fringe cards along the hem | 6,000–12,000 | 2048 normal, AO, cavity, thickness; fringe alpha | Coverage in mips; shadows from the fringe |
| Buckled belt | Strap on a shared trim strip; fasteners/studs as low-sided geometry | 2,000–4,000 | Trim strip; unique buckle bake | Specular or ink speckle at distance |
| Bracers and greaves | Decimated shells with wrap edges kept in the outline; straps on the trim strip | 1,500–3,000 each | 1024–2048 normal, AO, cavity | Wrap overlaps capturing each other in the bake |
| Small rings or fasteners | Torus, 8 × 5 to 12 × 6 | 80–150 each | Shared metal material, no unique bake | Skin weights to one bone |

Total: about 60,000–90,000 triangles.

## 13. Not verified

- Official triangle totals for recent heroes (Aloy, Ellie) and MetaHuman per-LOD figures: pages gave no numbers.
- The 45° bevel-strip layout of the "Ultimate Trim": only the GDC abstract was readable.
- Substance bake defaults (dilation width, frontal and rear distances): parameter meanings were read, defaults were not.
- Whether Godot keeps an alpha-scissor material with alpha antialiasing in the normal-roughness and depth textures.
- Godot's Decal node behaviour on skinned meshes, and any coverage-preserving mipmap option in its importer.
- That Blender's `use_cage=True` averages across sharp edges exactly as an "averaged projection mesh" does: the manual
  implies it, and a hard-edged cube baked differently with and without the cage, but the seam artefact itself was not
  isolated.
- The FLIP pass mark, the XOR pixel limits, the clump counts and every triangle figure in section 12 are derived
  starting values.
- The Polycount forum threads were read from Internet Archive copies; the live site refuses automated fetches.

## 14. Sources

- Baking: [Polycount: Texture Baking](http://wiki.polycount.com/wiki/Texture_Baking), [Normal Map Modeling](http://wiki.polycount.com/wiki/Normal_Map_Modeling), [Normal Map Technical Details](http://wiki.polycount.com/wiki/Normal_Map_Technical_Details), [Edge padding](http://wiki.polycount.com/wiki/Edge_padding), [AO map](http://wiki.polycount.com/wiki/Ambient_occlusion_map); EarthQuake's threads on [hard edges](https://polycount.com/discussion/107196/making-sense-of-hard-edges-uvs-normal-maps-and-vertex-counts), [skew](https://polycount.com/discussion/147227/skew-you-buddy-making-sense-of-skewed-normal-map-details) and [waviness](https://polycount.com/discussion/81154/understanding-averaged-normals-and-ray-projection-who-put-waviness-in-my-normal-map); [Marmoset baking tutorial](https://marmoset.co/posts/toolbag-baking-tutorial/) and [Toolbag docs](https://docs.marmoset.co/docs/baking-attributes/); [Substance bakers: common parameters](https://helpx.adobe.com/substance-3d-bake/bakers-settings/common-parameters.html); [mikktspace.com](http://www.mikktspace.com/); [glTF 2.0](https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html); [Blending in Detail](https://blog.selfshadow.com/publications/blending-in-detail/).
- Blender: [Render Baking](https://docs.blender.org/manual/en/latest/render/cycles/baking.html), [Decimate](https://docs.blender.org/manual/en/latest/modeling/modifiers/generate/decimate.html), [Retopology](https://docs.blender.org/manual/en/latest/modeling/meshes/retopology.html), [Normal Map node](https://docs.blender.org/manual/en/latest/render/shader_nodes/displacement/normal_map.html), [glTF add-on](https://docs.blender.org/manual/en/latest/addons/scene_gltf2.html); Python API of Blender 5.2.2 read from the installed build.
- Godot 4.7: [StandardMaterial3D](https://docs.godotengine.org/en/stable/tutorials/3d/standard_material_3d.html), [3D rendering limitations](https://docs.godotengine.org/en/stable/tutorials/3d/3d_rendering_limitations.html), [3D antialiasing](https://docs.godotengine.org/en/stable/tutorials/3d/3d_antialiasing.html), [spatial shaders](https://docs.godotengine.org/en/stable/tutorials/shaders/shader_reference/spatial_shader.html), [screen-reading shaders](https://docs.godotengine.org/en/stable/tutorials/shaders/screen-reading_shaders.html), [import configuration](https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/import_configuration.html), [importing images](https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_images.html), [Mesh LOD](https://docs.godotengine.org/en/stable/tutorials/3d/mesh_lod.html); source at tag [`4.7-stable`](https://github.com/godotengine/godot/tree/4.7-stable): `scene/resources/material.cpp`, `servers/rendering/renderer_rd/shaders/forward_clustered/scene_forward_clustered.glsl`, `servers/rendering/renderer_rd/forward_clustered/scene_shader_forward_clustered.cpp`, `drivers/png/png_driver_common.cpp`.
- Budgets: [PlayStation Blog](https://blog.playstation.com/2019/12/16/the-polygonal-evolution-of-5-iconic-playstation-characters/), [CRYENGINE character budgets](https://www.cryengine.com/docs/static/engines/cryengine-5/categories/23756816/pages/23307976), [Polycount: Polygon Count](http://wiki.polycount.com/wiki/Polygon_Count), [Polycount: Topology](http://wiki.polycount.com/wiki/Topology), [Beyond Extent: texel density](https://www.beyondextent.com/deep-dives/deepdive-texeldensity).
- Hair and alpha: [Unreal groom cards](https://dev.epicgames.com/documentation/en-us/unreal-engine/setting-up-cards-and-meshes-for-grooms-in-unreal-engine), [Hair Card Generator](https://dev.epicgames.com/documentation/en-us/unreal-engine/hair-card-generator-for-grooms-in-unreal-engine), [Scheuermann 2004](https://web.archive.org/web/2016/http://developer.amd.com/wordpress/media/2012/10/Scheuermann_HairRendering.pdf), [Computing Alpha Mipmaps](https://the-witness.net/news/2010/09/computing-alpha-mipmaps/), [Anti-aliased Alpha Test](https://bgolus.medium.com/anti-aliased-alpha-test-the-esoteric-alpha-to-coverage-8b177335ae4f), [Polycount: hair technique](http://wiki.polycount.com/wiki/HairTechnique), [Polycount: Transparency map](http://wiki.polycount.com/wiki/Transparency_map).
- Small parts: [Polycount: Decal](http://wiki.polycount.com/wiki/Decal), [Beyond Extent: trim sheets](https://www.beyondextent.com/deep-dives/trimsheets), [The Ultimate Trim (GDC 2015)](https://www.gdcvault.com/play/1022323/The-Ultimate-Trim-Texturing-Techniques).
- Stylised rendering: [Guilty Gear Xrd GDC 2015 handout](https://www.ggxrd.com/Motomura_Junya_GuiltyGearXrd.pdf), [Guilty Gear toon line control](https://docswell.com/s/ASW_Academy/5LVY67-GG-Toonline-Eng), [5 ways to draw an outline](https://ameye.dev/notes/rendering-outlines/), [Roystan: Outline Shader](https://roystan.net/articles/outline-shader/).
- Verification: [FLIP](https://github.com/NVlabs/flip) and its [paper page](https://research.nvidia.com/publication/2020-07_FLIP), [Simplygon: deviation and size on screen](https://documentation.simplygon.com/SimplygonSDK_9.1.42900.0/concepts/deviationscreensize.html), [PyMeshLab filters](https://pymeshlab.readthedocs.io/en/latest/filter_list.html), [Appearance-Driven Automatic 3D Model Simplification](https://arxiv.org/abs/2104.03989).
