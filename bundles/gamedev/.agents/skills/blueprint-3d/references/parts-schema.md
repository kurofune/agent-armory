# Blueprint `parts.json` Schema Notes

Run `uv run .agents/skills/blueprint-3d/scripts/check_parts.py --example` for the executable minimal fixture. This note covers only the non-obvious contract rules.

## Previews
- Optional top-level `preview_key` is an `[x, y, z]` direction in root space toward the preview's key light. Set it to the reference picture's light so folds can be compared by eye; without it the key comes from −X −Y above.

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

## Panel geometry

Declare a folded sheet as one item. Use unique item IDs within its section. Each face loop names shared vertices in root-space metres, counter-clockwise from outside. Use one loop per planar region between folds. A single view gives no depth, so state a rule for every corner’s depth (see Depth rules below) and fold every crease the picture shows. The model check merges adjacent coplanar triangles, including invisible diagonals. State a part that repeats once and declare each further instance as a copy (see Copies below).

```json
{
  "id": "cover", "kind": "panels",
  "vertices": {"a": [0, 0, 0], "b": [1, 0, 0], "ridge": [0, 1, 1], "back": [0, 2, 0]},
  "faces": [["a", "b", "ridge"], ["ridge", "b", "back"]],
  "free_edges": [["a", "b"], ["b", "back"], ["back", "ridge"], ["ridge", "a"]],
  "inferred": ["back"],
  "thickness": 0.002
}
```

Every vertex belongs to a face and lies inside the section envelope within `tolerance`. Each loop has area, is simple, and is planar within `tolerance`; the triangles it is built from lie within 0.1° of each other, the angle at which the model check tells a flat face from a fold. Each edge has one or two incident faces. A shared edge is a crease. Its faces traverse the edge in opposite directions. `check_parts.py --folds` lists its angle (0° is flat) and sense from outside (mountain or valley). The minimum fold is 10°. Set `min_fold_deg` on the blueprint or override it on the item with a finite number in [0, 180). List every one-face edge in `free_edges`, in either direction. Optional `thickness` records stock thickness in metres. The export represents the sheet's surface and preserves its open edges. Items without a `kind` use their section builder. Any other `kind` fails.

The exported object name is `<section>__<item id>`. Its section's optional `material` names an entry in `materials`. Sections with `papers` use the usual `paper` and `paper_overrides` assignments.

### Measured view

Keep a view file beside the blueprint. The image path is relative to the view file. Pixel coordinates start at the image's top left. The camera is rigid: a rotation, one scale and an offset, with no skew and no perspective, so a landmark whose position is wrong misses instead of bending the view. Use at least three `fit` landmarks that are not in one line, and four landmarks in all: three alone fit exactly and test nothing. When the `fit` landmarks lie in one plane, add a `hold` landmark off that plane; it chooses between the two mirrored cameras that fit a plane equally. Give each landmark a position known from the subject's own regular geometry (a square rim, a vertical edge), never one chosen to make the fit pass. Both groups must meet `tolerance_px`.

```json
{
  "image": "plate.png", "tolerance_px": 6, "uncertain_tolerance_px": 18,
  "landmarks": {
    "origin": {"point": [0,0,0], "pixel": [100,100], "use": "fit"},
    "width": {"point": [1,0,0], "pixel": [140,100], "use": "fit"},
    "depth": {"point": [0,1,0], "pixel": [110,110], "use": "fit"},
    "height": {"point": [0,0,1], "pixel": [100,60], "use": "fit"},
    "far": {"point": [1,1,1], "pixel": [150,70], "use": "hold"}
  },
  "observed": {
    "10_shell.cover.a": {"pixel": [100,100]},
    "10_shell.cover.b": {"pixel": [140,100]},
    "10_shell.cover.ridge": {"pixel": [110,70], "uncertain": true}
  },
  "shows": {
    "through_notch": {"pixel": [105,93], "item": "20_base.block"},
    "sky_gap": {"pixel": [60,50], "item": null}
  },
  "witness": {
    "10_shell.cover.back": {"pixel": [131,84], "why": "the back corner is painted from a lower eye line"}
  }
}
```

One observation selects the whole item for checking in that view. Measure every visible vertex. List unseen vertices in the item's optional `inferred` array. An observation for an inferred vertex is still checked. Only measurements marked `uncertain` get the wider limit. Optional `shows` samples name the nearest `section.item` visible at a pixel, or `null` for empty picture. Add `"face": [corner names]` when the picture shows one particular face of that item there (its side, not its top), since the item alone passes for either. The ray checks both sides of every panels item, including unobserved sheets. The overlay marks projected edges in cyan, landmarks in yellow, observed corners in green, visibility samples in magenta, witness marks in blue, and misses in red.

A `witness` mark records where the picture paints a corner that the file, on purpose, puts elsewhere: a picture that is not one consistent view, where the construction is kept (see `blueprint-3d` → A plate that disagrees with itself). It holds the painted `pixel` and an optional one-line `why`. The check lists every witness after the depth table with its painted pixel, the pixel the file gives that corner, and the gap, and draws each on the overlay joined to its projected corner. No gap fails the check, and the lift never reads a witness, so it moves no corner. A corner the picture should place belongs in `observed`. A witness that names no corner fails, as an observation does.

The crease table pairs the file’s angle and fold sense with each face’s mean picture luma (0–255) and their absolute difference. It samples visible interiors clear of edges. A side with too few pixels reads `hidden`. Use tone as evidence when judging depth. Only geometry and measured view mismatches fail the checks. `--no-tones` omits the table.

### Fold lines against the picture

`check_plate_landmarks.py` tests only the corners you marked. Run `compare_plate_lines.py` with the same two files after the corners pass and before the build, and again after each change to the folds:

```sh
uv run .agents/skills/asset-pipeline/scripts/compare_plate_lines.py parts.json view.json --overlay lines.png
```

It is advisory. It exits 0 whenever it runs, and its percentages are not a pass mark: in one test a true shape scored 83% against a painting of itself, and moving one fold 30 px took that to 80%. Read the two named lists and the overlay.

- **File edges with little picture line under them** (`E` numbers, red on the overlay). The file has a fold, free edge or outline there and the picture shows no line within 12 px. Either the edge is in the wrong place, or the picture draws that fold fainter than its paper grain, as it often does for a fold between two faces in shade. Look at the picture there before you move anything.
- **Picture lines with no file edge** (`L` numbers, black on the overlay). The picture shows a straight line of 40 px or more and the file has no edge within 5 px and 15°. Inside the file's outline it is a fold the file lacks, a fold the file has elsewhere (look for an `E` edge beside it), a cast shadow, or paper fibre. Outside the outline it is a part the file leaves out, or a shadow on the backdrop.

A picture line is a tone step, or a narrow ridge lighter or darker than both its sides (a glint along a crease). Both must stand above the picture's own grain; the second output line states the limits.

The subject is everything that is not the flat backdrop reaching the picture's border, so a part missing from the file still shows. A picture with no flat backdrop (a crop of a scene) is searched only within 4 px of the file's outline, and the output says so.

Set `preview_key` to the picture's light. A picture line is then labelled `likely shadow` (grey on the overlay) when the file's own shape, lit from that direction, shades one side of the line on one face and the picture is darker on that side. Without `preview_key` nothing is labelled, because a picture alone does not tell a shadow's edge from a fold. A shadow cast by a part the file lacks is not labelled either.

### Depth rules (`depth`, `stations`, `symmetry`)

A pixel mark places a corner across the picture. It says nothing about how far away the corner is. A panels item's optional `depth` list states what does. Write the rules and the pixel marks; `lift_plate_corners.py` meets each marked corner's line of sight with its rules and writes the `vertices`. Do not work the coordinates out by hand.

```json
{
  "stations": {
    "floor": {"z": 0, "why": "the stall stands on the ground"}
  },
  "symmetry": {
    "middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": "the awning repeats left to right"},
    "post": {"axis": [0, 0], "why": "the awning hangs from one centre post"}
  },
  "parts": {"10_stall": {"items": [{
    "id": "awning", "kind": "panels",
    "depth": [
      {"z": "floor", "corners": ["foot_l", "foot_r"], "why": "both legs stand on the ground"},
      {"x": -0.6, "corners": ["eave_l"], "why": "told: the awning is 1.2 m wide"},
      {"mirror": {"eave_r": "eave_l"}, "across": "middle", "why": "the right eave repeats the left"},
      {"same_z": "eave_l", "corners": ["valance"], "why": "the valance hangs from the level front edge"},
      {"on_plane": "middle", "corners": ["peak"], "why": "the ridge sits over the centre line"},
      {"on_line": ["eave_l", "peak"], "corners": ["rib"], "why": "the rib lies along the straight rafter"},
      {"on_plane": ["eave_l", "eave_r", "peak"], "offset": 0.03, "corners": ["patch"],
       "chosen": "the patch stands proud of the cloth; 30 mm is a guess"},
      {"turn": {"back_l": "eave_r"}, "deg": 180, "about": "post", "why": "the hidden back corner repeats the front"},
      {"joins": {"foot_l": "20_frame.legs.top_l"}, "why": "the awning leg lands on the frame"}
    ]
  }]}}
}
```

Each rule holds exactly one of these keys.

| Key | Value | The corners it fixes |
|---|---|---|
| `x`, `y`, `z` | a number, or a station's name | The corners in `corners` have that coordinate. |
| `same_x`, `same_y`, `same_z` | another corner | The corners in `corners` share that coordinate with it. `same_z` means level with. |
| `on_plane` | three corners, or a symmetry plane's name | The corners in `corners` lie on that plane. Optional `offset` moves to the parallel plane that many metres along the normal. For three corners a, b, c the normal is the right-hand turn from a to b to c. |
| `on_line` | two corners | The corners in `corners` lie on the line through them. |
| `mirror` | `{corner: source}`, with `across` naming a symmetry plane | Each corner is its source reflected in the plane. |
| `turn` | `{corner: source}`, with `deg` and `about` (a symmetry axis's name or `[x, y]`) | Each corner is its source turned about that vertical axis, counter-clockwise seen from above. |
| `joins` | `{corner: source}` | Each corner is the same point as its source. Use it where two items or sections meet. |

- A corner is named as the item names it. A corner of another panels item is `section.item.corner`. `on_plane` and `on_line` also accept a literal `[x, y, z]` point in place of a corner.
- Every rule carries `why`: one line, with no line break, saying what in the picture or the subject fixes it. Write `chosen` in its place when the number is your own choice and nothing fixes it. A corner that hangs free gets a `chosen` rule, never a silent depth.
- `stations` are named coordinates. Each holds one of `x`, `y` or `z` and a `why`. Rules use them by name, and hand-built sections read the same numbers. `symmetry` entries are a mirror plane (`normal`, `through`) or a vertical axis (`axis: [x, y]`), each with a `why`. Both keys are read only in a blueprint where some panels item has a `depth` list or is a copy; in any other blueprint they are not read.
- Corners tied by `mirror`, `turn` or `joins` are one point seen several times. Every mark on any of them counts, so a hidden corner needs no mark, and a corner marked together with its mirror image gets its depth from the pair with no other rule. The pair gives no depth when both lines of sight run the same way (a mirror plane seen edge-on, a turn about the line of sight); that fails, and the pair needs a rule.
- These ties are not reads, so they may form a loop (each of two corners the mirror of the other). The loop then holds as a rule of its own: two quarter-turns, each corner from the other, put both corners on the axis, and a loop that no point satisfies is a clash.
- Plane and line rules hold exactly. Marks are then met as closely as the rules allow. Three rules that fix a corner outright need no mark; its mark then only checks it.
- A rule reads single coordinates of other corners: `same_z` reads one corner's z, and a plane or line through corners reads all three coordinates of each. A coordinate it reads must be settled without it, either by that corner's own rules alone or by placing that corner first. Two corners may each read a different coordinate of the other (one takes its z from the second, which takes its x from the first, whose x a rule states). Rules that wait on each other's coordinates form a cycle and fail.
- No depth is worked out where no rule or mark fixes it. A marked corner with no rule keeps the coordinates in the file, and hidden corners tied to it follow it. A hidden corner that its rules fix only in part moves the shortest distance onto them. Corners that are one point but differ in the file meet at their mean. The order of keys in either file never changes a result.
- Every observation names a corner of the blueprint and gives a pixel of two finite numbers. One that does not fails the run before any corner is placed.

Write the corners, then check each view:

```sh
uv run .agents/skills/asset-pipeline/scripts/lift_plate_corners.py parts.json view.json --write
uv run .agents/skills/asset-pipeline/scripts/check_plate_landmarks.py parts.json view.json --require-sources
```

`--write` reformats the file with two-space indents and changes only `vertices`. It writes only when the whole run passes, which under `--require-sources` includes every source, and it replaces the file in one step. A failed run ends with `Nothing written.` and leaves the file as it was. Update `bounds` and the section envelopes afterwards if corners moved outside them. The check prints one count line, then one row for every corner that has a mark or a rule.

| Column | Meaning |
|---|---|
| `corner` | `section.item.corner`. |
| `mark` | `yes` when the view file holds a pixel for it. |
| `source` | `fixed`: the corner's rules, and the rules behind every coordinate they read, state a `why`. `chosen`: one of them is a `chosen` rule. `unstated`: nothing fixes the corner's depth, or one of its rules reads a coordinate that nothing fixes. A rule that reads the one fixed coordinate of a corner whose other coordinates are free is `fixed`. `copy`: a corner of a copy (see Copies below); the count line counts these apart, so `fixed` and `chosen` count each real rule and choice once. |
| `± mm` | One standard error along the line of sight. It carries each mark's reading error (1.5 px, or 4 px when the mark is `uncertain`) and the error of the fitted camera through the rules. Each is applied both ways and the larger move counts, so two large moves the same way never cancel. The line above the table says when the camera's error is left out. `—` when the depth is unstated, whether the corner itself is free or a rule of it reads a free coordinate. |
| `moved mm` | Distance from the corner in the file to the corner the rules and marks give. |
| `flag` | `shallow N°`: the line of sight meets the corner's rules at N°, under 30°, so a small reading error moves the corner far along it. The rule holds but fixes the corner poorly. `weak N°`: a plane or line the corner's rule is drawn through swings N°, over 5°, under the marks' reading errors (see below). `off rule N`: the corner in the file sits N mm from a rule stated on it. `off face N mm`, `off edge N mm`: a plane or line rule on the corner is drawn through another item's corners, and the corner lies N mm from that item (see Contacts below). A row shows every flag that applies. |
| `rule` | The rules stated on the corner. `tied to …` lists the marked or ruled corners it is tied to when it has no rule of its own. |

A plane through three corners, or a line through two, is only as steady as those corners are far apart. The check moves every mark by its reading error and sees how far each corner the rule is drawn through moves. The rule swings by that move over the corner's arm: for a plane, the corner's distance from the line through the other two; for a line, the distance between its two corners. A corner fixed by typed coordinates does not move and never weakens a rule. Past 5° the rule is `weak`. At 5° the corners stand within about 11 of those moves of lying in one line (17 px for a mark read to 1.5 px), every corner the rule fixes moves 9% of its distance from them for one reading error, and three reading errors swing the rule 15°. Closer than that, a misread can put the corners in one line, where the rule fixes nothing, and the `±` beside the flag is then too small. Spread the rule's corners apart, or state the plane another way.

The check fails when a corner in the file sits farther than the blueprint's `tolerance` from one of its rules, when the rules on one point clash, when rules form a cycle, when the marks, rules and ties on marked corners leave their depth free (a rule that runs along the line of sight, a mirror pair seen edge-on), when an observation names no corner or gives a bad pixel, or when a rule names an unknown corner, station or symmetry entry. `--require-sources` also fails every marked corner whose source is `unstated`, every `weak` rule and every `off face` or `off edge` rule. A blueprint with no `depth` list prints only the count line. `check_parts.py` reports the same faults that need no view: malformed rules, unknown names, cycles, and corners off their rules. `check_files` in `check_plate_landmarks.py` runs the depth check on every call, whether or not the caller collects the printed lines.

#### Contacts

A plane or line drawn through another item's corners says the corner touches that item: a tent pole whose foot "stands on the table" is put on the plane of three of the table top's corners. A plane runs on past the sheet it is drawn from, so the rule holds anywhere on it, on the table or in the air beside it. The check measures the lifted corner to the named item's triangles, or for a line to the edge between its two corners. A plane with an `offset` is measured from the corner less that offset. Farther than `tolerance` is `off face N mm` or `off edge N mm`, and the count line then ends its flags with `, N off face` or `, N off edge`. Name the face or edge the corner really lands on, or state its depth another way.

A rule makes this claim only when every point it is drawn through is a corner of one other item. A symmetry plane, a typed `[x, y, z]` point, corners of the rule's own item and corners of two items claim no contact.

`check_parts.py parts.json --contacts` lists the same misses from the file's own coordinates (`[off-face]`), then every pair of panels items where an edge of one passes through a face of the other (`[crossing]`), deepest first:

```
[crossing] 20_poles.pole x 10_cover.tent: 2 crossings, deepest 70.0 mm on edge foot–tip
```

The first item owns the named edge. The depth is how far that edge runs on past the face it crosses, measured square to the face, before it ends or passes through the other sheet again. A sheet has no inside, so the shorter of the two ways counts. An edge that runs on `tolerance` or less touches the face and is not listed, so a shared corner and an edge lying in a face are contacts. Pairs whose bounding boxes do not meet are skipped.

The list is advisory and never fails. Sheets are often meant to pass through one another (a pole through a cover, a tab in a slot) and nothing in the file says which, so read it for depths nobody intended.

### Copies (`mirror` and `turn` on an item)

State a part that repeats once. Each further instance is a panels item that names the sheet it repeats and the symmetry that carries that sheet onto it, in the words of the `mirror` and `turn` depth rules:

```json
{"id": "leg_right", "kind": "panels", "mirror": "10_frame.leg", "across": "middle", "why": "the two near legs face each other"},
{"id": "leg_right_far", "kind": "panels", "mirror": "10_frame.leg_right", "across": "midspan", "why": "the far end repeats the near end"},
{"id": "strap_up", "kind": "panels", "turn": "20_ties.strap_down", "deg": 180, "about": "lap", "why": "the two straps cross at the lap"}
```

- `mirror` or `turn` names the source as `section.item`. `across` names a `symmetry` plane. `deg` and `about` are those of the `turn` rule: degrees counter-clockwise seen from above, about a `symmetry` axis's name or `[x, y]`. The source may itself be a copy and may sit in another section. `why` is one line.
- A copy holds `id`, `kind`, those keys and `why`, and nothing else. The rest is the source's: its corner names, its face loops (each reversed by a mirror, so it still winds counter-clockwise from outside), its free edges, and `thickness`, `min_fold_deg` and any other field of the source item. A copy that states `vertices`, `faces`, `free_edges`, `inferred`, `depth` or any other key fails. A part that differs from its source is not a copy: state it in full.
- Every tool reads a copy as that full sheet: the preflight, the lift, the landmark and line checks, the build and the model check. Its object is `<section>__<id>`. Its corners must lie in its own section's envelope, and it takes its own section's paper (`paper_overrides` names one instance by its object name).
- A copy's corners are tied to the source's as a `mirror` or `turn` rule ties them, so each pair is one point seen again. A mark on a copy's corner is evidence about the source corner too, and no corner of a copy owes a mark: all of them count as `inferred`. `lift_plate_corners.py --write` writes the sheets that hold `vertices` and leaves each copy as stated.
- The depth table shows `copy` as the source of a copy's corner, and the count line ends each group with `N copies`. `--require-sources` still fails a marked corner of a copy when nothing fixes that point's depth.
- `check_parts.py` says what to change for a source that is no panels item, copies that form a loop, a symmetry name that does not exist, and a copy that states corners or rules of its own. The other tools stop on the same messages.

## Sheet-built parts (`papers`)

Declare `papers` when the engine generates the paper surface. Each entry names a matte glTF material and its linear RGB base colour (three numbers in [0, 1]). Give each section a default `paper`. Optional `paper_overrides` keys are exact Blender mesh object names within that section. The build checks them against the visible meshes.

```json
{
  "papers": {
    "kraft": {"base_color": [0.58, 0.32, 0.12]},
    "linen": {"base_color": [0.88, 0.86, 0.79]}
  },
  "parts": {
    "10_shell": {
      "paper": "kraft",
      "paper_overrides": {"lining": "linen"}
    }
  }
}
```

This fragment supplements the usual section fields. Each exported mesh carries its assigned paper. `TEXCOORD_2` stores flat sheet coordinates in metres, including object scale. Coplanar triangles stay together. Folds unfold along shared edges, with cuts at open, non-manifold or incompatible joins. Charts may overlap. UV0 stays available for authored UVs and UV1 for lightmaps. Send the direct export to the engine. The separate light-basis baker currently removes UV layers above UV1. `--check` verifies the GLB, including a temporary export when run alone. Every position needs a finite sheet UV and every triangle must match its 3D area within 1%.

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
