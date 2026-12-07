# Secondary motion on characters

Hair, braids, headwraps, skirt and kilt panels, sashes, tails, and the cords and tassels on a weapon move on top of the
animation. Players notice them in two ways: they look stiff, or they pass through the body. A production character
stacks four layers. Each layer catches what the one before it misses, and the cheap layers carry most of the work.

## The four layers

1. **Lying on the body, the part takes the body's skin weights.** The part of a wearable that sits on the skin (a
   waistband, a scalp cap, a lock's root, a strap) is weighted from the nearest body vertices, not to one rigid bone.
   A waistband bound rigidly to the hips is cut by the thighs at every stride; one that takes the hips' and thighs'
   weights bends with them. Free spans start a short blend above the skin: the root's share of the skin weights fades
   into the chain's own bones (`wearable_fit.py` skin binds, `hair_locks.py` `anchor: "skin"`).
2. **Rig-driven helpers carry the motion the body causes.** A skirt panel in front of a thigh has to move when the
   thigh swings, whatever the springs do. A helper (a post-spring modifier) gives each panel joint a rest anchor in
   the thigh's frame. When the swinging thigh carries that anchor further out along the panel's outward direction
   than the simulated joint, the joint is pushed out to it and the bones are re-aimed from root to tip. Drive gains
   are per-chain data in the kit, not code. The helper runs **after** the spring solver: VRM-style springs pull each
   joint back toward its parent's rest rotation, so a swing applied before them is undone.

   On a cloth solver that takes the animated pose as each chain's styled shape, the helper is a **pose table**
   instead, and runs **before** the solver. The garment is cut into separate panels, each on its own columns of
   bones (`wearable_fit.py` chain kind `panels`), so panels part where a single sheet would stretch. Offline,
   `panel_pose.py` solves how each panel must swing and lift to stay on its own side of the limb next to it, for
   every way that limb can point, against the skinned body. At run time the panel's top bones are posed from the
   table by the limb's swing, and the solver hangs the rest from them with the table's pose as its shape. The
   driver bone, the bone its pose is read against and the bones it poses are the table's data: a leg against the
   pelvis for a skirt, an arm against the chest for a cape. A slot on a pose table takes no per-vertex limb push
   (layer 4): the push on top of it tears the mesh.
3. **Springs on top, colliding with the body as measured.** Every chain gets spring bones, and the colliders are
   measured from the body's own rest skin, never hand-placed. The trunk is a skin of spheres sunk just under the
   surface. Each limb is a few capsules, each centred on its stretch's flesh centroid rather than the bone (a bone
   runs off-centre, near the top of the shoulder for example). Use more and shorter chains: one chain per hair lock,
   not one per seven, because collisions only act at the joints and a long span between joints cuts straight
   through a shoulder. Each chain's radius matches how far its strip sits off its bones.
4. **A per-vertex limb push catches what sparse joints miss.** The surface shader keeps cloth vertices out of
   tapered capsules on the legs (measured from rest skin, posed every frame into instance uniforms). Each vertex
   carries, per limb, its rest distance from the capsule's axis, signed by which side of the limb it hung on at rest:
   - **Outer-side cloth** is moved across the limb toward that side until it clears, even after the limb has swung
     clean past it. Otherwise the cloth would tunnel and end up behind the thigh. "Toward that side" blends the
     radial outward direction with the hub's up axis, so cloth drapes over a raised thigh rather than being shoved
     along it.
   - **Inner-side cloth** is pushed straight out from the axis.

   The radius is capped at the rest distance, so the rest pose is untouched. The same rule runs on the CPU in the
   clearance probe. It costs only a few capsule tests per vertex, and the displacement stays under the limb's
   diameter.

**Real cloth simulation** is used only where it earns its place: a cape or cloak that flows free of the body over a
large area, where layers 2–4 cannot fake the folds. A soft body made of the render mesh is not a skinned character
cloth solver; budget a proxy mesh driven by the skeleton instead.

**Under-cloth hide masks** (`hide_mask_tex`) discard body skin that a wearable always covers. They hide a rest-pose
seam, never motion clipping. Motion clipping is fixed by layers 1–4.

## Guards

- **Rest:** no spring joint may start inside a collider. A chain that starts inside one pops on its first frame.
- **Motion:** a probe builds each fighter as the game builds it and plays the widest combat clips at the game's step
  rate with springs, helpers and the limb push running. It also plays reels: clips chained with the game's blends, a
  hit-stop and a slow-motion stretch, because transitions and time changes are where spring chains misbehave. Every
  frame, it skins the whole body (hands and head included) and each moving wearable on the CPU (headless renderers
  cannot bake skinned meshes) and measures them in compiled code:
  - **Depth** is exact: the distance to the nearest point of the posed skin, signed by the skin's generalised winding
    number. Never cap the search radius or filter the body by bone: a capped search reads a lock buried in the back
    as 6 cm when it is 20. Ray parity and closest-feature normals misread where a posed skin passes through itself
    (crotch, armpit, back of the knee); the winding number does not.
  - A vertex **clips** when it sits more than 10 mm deeper than at rest. A slot's share is its worst-frame share of
    vertices that clip.
  - **Through** counts edges whose two ends are clear of the skin but which pass through it: cloth or hair stretched
    across a limb, which no vertex depth can see.

  The bar is a share of 0.5%, a depth of 30 mm and no edge through. Gate **approved (`ready`)** assets on this bar (or
  a lowered regression ceiling); run the probe on unapproved `study` assets on demand as a diagnostic so look iteration
  is never blocked by millimeter debt.
- **By eye:** capture the probe's worst frames as close strips, in the game's own surface shader, with the body flat
  grey and each moving wearable a flat colour, from front, back and side, before anyone calls a slot fixed.

## Engine notes (Godot 4)

- A vertex where skin anchors meet two spring chains can carry nine bones. Cut to the usual four, two joined
  vertices keep different fours, and the edge between them tears when those bones part (measured on a sculpted mane:
  1.2% of edges stretched at four bones, 0.16% at eight). Export eight for such a part (`wearable_fit.py` mane bind,
  `influences: 8`); Godot imports the second joint set.

- `SkeletonModifier3D` children run in child order: keep a helper after the spring simulator.
- Modifier output exists only during the skeleton update. Read poses in `Skeleton3D.skeleton_updated` and leave the
  callback before advancing again; re-advancing inside it hangs.
- `VERTEX` in a spatial shader's `vertex()` is already skinned and in model space. Instance uniforms carry per-fighter
  capsules on a shared material, and `CUSTOM0` (RGBA float) carries per-vertex rest data.
