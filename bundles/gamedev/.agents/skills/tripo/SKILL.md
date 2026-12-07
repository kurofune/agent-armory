---
name: tripo
description: Generate or process 3D models with Tripo (text/image/multiview to 3D, P2 native quads, texture, rig, retarget, convert) via the tripo CLI or the Tripo v3 API. Use when the user asks for a Tripo model, a 3D asset from an image or concept, or Tripo rigging/conversion.
---

# Tripo

Before the first `tripo` command, run `tripo docs --llm` and follow it. It is the
guide for the installed CLI version. Deeper pages: `tripo docs --topic commands/<cmd>`,
`tripo docs --topic examples/<scenario>`, `tripo docs --topic common-errors`.

## Local setup

- The key is `TRIPO3D_API_KEY` in `~/.config/agents/secrets.env`. Run the CLI as
  `TRIPO_API_KEY="$TRIPO3D_API_KEY" tripo ...`. Never print the key.
- The account is on the international region (`ov`). API base:
  `https://openapi.tripo3d.ai/v3`. The docs' `.com` host rejects the key.
- **3D only — never burn Tripo credits on 2D concept art:** Never use `tripo generate image-to-image` (`banana_pro`) or `image-to-multiview` to author concept art (it costs Tripo credits and sanitizes style). Generate 2D concept/reference art first via Codex (`gpt-6.2-astra` or `gpt-6.2-sol`, using its built-in subscription `image_gen` tool — zero extra API cost) and get the user's approval on the 2D art before sending anything to Tripo.
- **Model choice (explicit model required — 1 credit = $0.01 USD):**
  - **Tripo P2 (`--model tripo-p2 -p quad=true -p face_limit=<48..25000>`, wire `P2-20260801`, ~100–130 cr = $1.00–$1.30; `tripo-cli` default when `--model` is omitted):** Best for **animatable hero characters, base bodies, faces, and hands**. Natively concentrates clean concentric quad edge loops around eyes, brow, nose, mouth, ears, and finger joints (beating `H3.5 + v3.0 quad` on face/finger detail at ~10k quads). Pair with `-p texture_version=v3.5 -p texture_quality=detailed -p delight=true -p pbr=true`. `quad=true` forces FBX output; strips `geometry_quality`, `smart_low_poly`, `generate_parts`.
    - *P2 gotchas:* (1) P2's FBX names Blender images `tripo_image_<id>_0..3` instead of `_BaseColor`/`_Normal` — read shader node links (`Principled BSDF.Base Color`, `Normal Map.Color`, `Roughness`, `Metallic`) or `img.filepath` (`Color.jpg`, `Normal.png`, etc.); do not pass standalone `Roughness.jpg` as an AO/ORM map. (2) Raw P2 can emit >1,000 UV islands; if you need a clean low-island UV atlas (e.g., for decal/overlay painting), run `tripo mesh uv` (**20 cr**, input ≤ 80k equivalent tris, remaps existing textures).
  - **Tripo H3.5 (`v3.5-20261108`, ~50 cr standard / 65 cr detailed, ~2M–4.9M tris):** Best for **maximum concept-art fidelity, sharp sculptural relief, structural gaps** (fine armor cutouts, straps, intricate props), and high-poly cutscene/normal-bake masters. Strictly supersedes `H3.1` at the same ~50 cr price. `tripo-cli`'s client-side whitelist rejects `v3.5-20261108` — use the shared raw client `.agents/skills/tripo/scripts/tripo_h35.py` (`multiview --front f --left l --back b --right r -o out [--dry-run]`, `image --input p -o out`; `--test` offline), which calls `POST https://openapi.tripo3d.ai/v3/generation/{multiview-to-model,image-to-model}` with `model: "v3.5-20261108"`, `texture_version: "v3.5-20260815"`, `texture_quality: "detailed"`, `delight: true`, `pbr: true`. Ship its full mesh until the asset is approved; reduce later only through `mesh_prep.py`'s reduction guard or `tripo mesh decimate --model v3.0 --quad --smart-uv` (**40 cr**), with a before/after board reviewed.
  - **Tripo H3.1 (`--model tripo-v3.1`, wire `v3.1-20260211`, ~20–50 cr):** Legacy H-series; use only when H3.1-only CLI flags (`smart_low_poly`, `generate_parts`) are specifically required.
  - **When unsure for a new hero/asset family:** Run a ~$2 side-by-side bake-off (`P2` vs `H3.5 + v3.0 quad`) on the same flat-lit approved 2D views and judge wireframes + close-ups in-engine before committing a whole roster.
- **Flat-lit 2D inputs for clean albedo:** `delight=true` on Texture `v3.5` cannot erase heavy directional shadows or drawn comic cross-hatching baked into the input concept sheet. Feed flat diffuse unlit views (and keep reusable base bodies free of character-specific scars/decals so they don't bake into the shared normal map).
- **Full-resolution inputs:** send dedicated views of one subject (2048+ px, plain background, neutral or T pose, no lettering), with separate front, side and back views of the same design for multiview. A small figure cropped out of a board and upscaled returns a soft model.
- **Check every Tripo rig:** read the bone tree and count the bones each clip drives before using a rig or its skin weights. A quadruped auto-rig (v2.5) once parented the spine, tail and a hind leg under one hip and drove 12 of 22 bones, which played as a broken hip.
- **Concurrency:** Tripo shares a tight generation concurrency pool — run generation commands sequentially (or at most 2 in parallel) to avoid concurrency rejections.
- Update the CLI with `npm update -g tripo-cli`. This skill needs no edit when it changes.

## Decimation & mesh prep

Never decimate a raw glTF/GLB without welding coincident UV-seam vertices first — glTF splits vertices along UV island seams, so naive decimation tears every island into open cracks and sharp shading steps. Pick the proven path for the asset:

- **Tripo server-side quad retopo (`<= 10,000` quads / `20,000` tris):** `tripo mesh decimate --model v3.0 --quad --face-limit <500..10000> --smart-uv` (clean quad flow + fresh UVs; `--smart-uv` requires `--model v3.0`; capped at 10k quads).
- **Blender seam-protected decimate + high-poly normal transfer (rigged characters, `> 20k` tris, or keeping existing UVs/skin weights):** `Blender --background --python .agents/skills/asset-pipeline/scripts/mesh_prep.py -- prep-character|prep-prop|batch ...` — welds UV seams at `0.01 mm` (`1e-5`), protects UV seam vertices during Collapse Decimate, transfers high-poly smooth normals (`DATA_TRANSFER` `CUSTOM_NORMAL`), normalizes facing/height/ground, and for Mixamo clips swings the Tripo A-pose arm chain onto the Mixamo T-pose rest before retargeting + head and arm clearance push.
- **Blender Smart-UV + Cycles high-to-low bake (unrigged static masters needing a dedicated high-res face/head UV page):** `Blender --background --python .agents/skills/asset-pipeline/scripts/mesh_prep.py -- decimate-bake --src high.glb --out low.glb --tris <N> [--region-page PX:zlo,zhi,half,front:facing]`.
- **Gate every exported GLB:** `uv run .agents/skills/asset-pipeline/scripts/measure_mesh_seams.py --check <glbs...>` (`open_edges <= 1%`), and for Mixamo-rigged characters run `measure_limb_clearance.py` in Blender (`worst_inside_share` and `head` each `<= 0.01`).
