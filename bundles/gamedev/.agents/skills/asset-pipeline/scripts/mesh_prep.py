#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Shared Blender 5.x headless 3D mesh prep, Mixamo retargeting, and Cycles high-to-low baking.

Centralizes the proven Tripo -> game-ready GLB mechanisms from two game repos while keeping
all game-specific data (paths, heights, budgets, clip lists, manifests) inside each game repo.

Pure-Python self-tests (no Blender required):
  uv run mesh_prep.py --test

Blender headless subcommands:
  Blender --background --python mesh_prep.py -- prep-character \\
      --src raw.glb --out char.glb --height 1.8 [--tris N: reduce only after review] \\
      [--facing +x] [--tex-dir out_tex --tex-prefix hero --cavity-map] \\
      [--clip idle=Idle.fbx --clip slash=Slash.fbx] [--no-clearance-push]

  Blender --background --python mesh_prep.py -- prep-prop \\
      --src raw.glb --out prop.glb --max-dim 1.0 [--tris N: reduce only after review] \\
      [--pivot-z-frac 0.5] [--tex-dir out_tex --tex-prefix prop --cavity-map]

  Blender --background --python mesh_prep.py -- decimate-bake \\
      --src highpoly.glb --out lowpoly.glb --tris 20000 \\
      [--tex-size 2048] [--region-page 1024:0.60,0.78,0.11,1:+x]

  Blender --background --python mesh_prep.py -- bake-reduce --src raw.glb --out part.glb \\
      [--tex-dir out_tex --tex-prefix part] [--report-dir boards/]

  Blender --background --python mesh_prep.py -- anim-library --src rig.glb --out clips.glb \\
      --clip idle=Idle.fbx [--clip ...] [--no-clearance-push]

  Blender --background --python mesh_prep.py -- batch manifest.json [target ...]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_limb_clearance  # noqa: E402

WELD_DIST = 1e-5
# Reduction guard: a decimated mesh may sit at most this far from its source surface, as a share of the
# source bounding-box diagonal (both directions: source->reduced catches cut-off strands/spikes/straps,
# reduced->source catches inflated or melted shapes). Calibrated on one game's fighters (2026-12-02):
#   1.6M->36k H3.5 brute body   p95 0.0012  p99 0.0018  (looks right)      -> pass
#   1.82M->150k H3.5 matted hair p95 0.0010  p99 0.0016  (strands intact)  -> pass
#   1.82M->9.5k H3.5 matted hair p95 0.0032  p99 0.0048  (shipped as shards) -> fail
REDUCTION_P95_MAX = 0.002
REDUCTION_P99_MAX = 0.004
# Bake-reduction acceptance: the low mesh + baked normal map must render like the source under the same lights.
RENDER_IOU_MIN = 0.985
RENDER_LUM_P95_MAX = 0.10
RENDER_LUM_MEAN_MAX = 0.025
CLEARANCE_TARGET = 0.004
PUSH_STEP_DEG = 2.0
PUSH_MAX_DEG = 50.0
FOREARM_PUSH_MAX_DEG = 45.0
# Neck, head and collarbones straighten toward their rest relation until the head clears the body.
NECK_STRAIGHTEN_BONES = ("LeftShoulder", "RightShoulder", "Neck", "Head")
NECK_STRAIGHTEN_STEP = 1.0 / 32.0
NECK_ARM_ROUNDS = 2
BAKE_CAGE = 0.006
BAKE_REACH = 0.012
BAKE_MARGIN = 4

# Degrees around Blender +Z to turn a glTF facing axis onto Blender -Y (glTF +Z).
FACING_TURN_Z = {"+x": -90.0, "+z": 0.0, "-x": 90.0, "-z": 180.0}
# Each glTF facing axis expressed in Blender Z-up coordinates.
BLENDER_FORWARD = {"+x": (1.0, 0.0, 0.0), "-x": (-1.0, 0.0, 0.0), "+z": (0.0, -1.0, 0.0), "-z": (0.0, 1.0, 0.0)}


def box_blur_2d(a: np.ndarray, radius: int) -> np.ndarray:
    """Separable O(HW) box blur in pure NumPy."""
    if radius <= 0:
        return a
    k = 2 * radius + 1
    p = np.pad(a, ((0, 0), (radius, radius)), mode="edge")
    cs = np.cumsum(p, axis=1, dtype=np.float64)
    cs = np.pad(cs, ((0, 0), (1, 0)), mode="constant", constant_values=0.0)
    horiz = (cs[:, k:] - cs[:, :-k]) / float(k)

    p2 = np.pad(horiz, ((radius, radius), (0, 0)), mode="edge")
    cs2 = np.cumsum(p2, axis=0, dtype=np.float64)
    cs2 = np.pad(cs2, ((1, 0), (0, 0)), mode="constant", constant_values=0.0)
    out = (cs2[k:, :] - cs2[:-k, :]) / float(k)
    return out.astype(np.float32)


def compute_cavity_array(normal_arr: np.ndarray, orm_arr: np.ndarray | None = None) -> np.ndarray:
    """Derive a multi-scale [0..1] cavity mask from a float32 HxWx4 OpenGL tangent-space normal map.

    In Blender bottom-up pixel arrays of NormalGL maps, concave valleys have negative divergence
    (dnx/dx + dny/dy < 0). Returns float32 HxW (0 = deep ink crevice, 1 = convex/flat).
    """
    nx = normal_arr[:, :, 0] * 2.0 - 1.0
    ny = normal_arr[:, :, 1] * 2.0 - 1.0
    div_fine = np.gradient(nx, axis=1) + np.gradient(ny, axis=0)

    c_fine = np.clip(-div_fine * 2.4, 0.0, 1.0)
    nx_m, ny_m = box_blur_2d(nx, 3), box_blur_2d(ny, 3)
    c_med = np.clip(-(np.gradient(nx_m, axis=1) + np.gradient(ny_m, axis=0)) * 5.2, 0.0, 1.0)
    nx_b, ny_b = box_blur_2d(nx, 8), box_blur_2d(ny, 8)
    c_broad = np.clip(-(np.gradient(nx_b, axis=1) + np.gradient(ny_b, axis=0)) * 9.0, 0.0, 1.0)

    crevice = np.clip(c_fine * 0.45 + c_med * 0.55 + c_broad * 0.45, 0.0, 1.0)
    cavity = 1.0 - crevice * 0.88
    if orm_arr is not None and orm_arr.shape[:2] == normal_arr.shape[:2]:
        ao = np.clip((orm_arr[:, :, 0] - 0.55) / 0.45, 0.0, 1.0)
        cavity = np.clip(cavity * (0.45 + 0.55 * ao), 0.0, 1.0)
    return cavity.astype(np.float32)


def smooth_peaks(values: list[float], hold: int, blur: int) -> list[float]:
    """Hold each peak for `hold` frames either side, then box-average; never dips below peak hold."""
    n = len(values)
    held = [max(values[max(0, i - hold) : i + hold + 1]) for i in range(n)]
    return [
        sum(held[max(0, i - blur) : i + blur + 1]) / len(held[max(0, i - blur) : i + blur + 1])
        for i in range(n)
    ]


def quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Hamilton product of (w, x, y, z) quaternions."""
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return np.array([
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    ])


def quat_inv(q: np.ndarray) -> np.ndarray:
    return np.array([q[0], -q[1], -q[2], -q[3]]) / float(q @ q)


def quat_slerp_identity(q: np.ndarray, s: float) -> np.ndarray:
    """Rotation `s` of the way from `q` back to no rotation, along the shorter arc."""
    q = q / np.linalg.norm(q)
    if q[0] < 0.0:
        q = -q
    angle = 2.0 * math.acos(min(1.0, float(q[0])))
    n = np.linalg.norm(q[1:])
    if n < 1e-12 or angle < 1e-9:
        return np.array([1.0, 0.0, 0.0, 0.0])
    half = 0.5 * angle * (1.0 - s)
    return np.concatenate([[math.cos(half)], q[1:] / n * math.sin(half)])


def straightened(
    world: dict[str, np.ndarray],
    rest_world: dict[str, np.ndarray],
    parents: dict[str, str],
    bones: list[str],
    s: float,
) -> dict[str, np.ndarray]:
    """World rotations of `bones` with each one's turn away from its rest relation to its parent cut by `s`.

    `bones` run parents first; a bone whose parent is also straightened follows its parent's new
    rotation. s=0 returns the pose as given; s=1 returns every bone to its rest relation.
    """
    out = dict(world)
    for bn in bones:
        parent = parents[bn]
        rest_rel = quat_mul(quat_inv(rest_world[parent]), rest_world[bn])
        cur_rel = quat_mul(quat_inv(world[parent]), world[bn])
        dev = quat_mul(quat_inv(rest_rel), cur_rel)
        out[bn] = quat_mul(quat_mul(out[parent], rest_rel), quat_slerp_identity(dev, s))
    return {bn: out[bn] for bn in bones}


def parse_region_page(spec: str) -> tuple[int, list[float], str]:
    """Parse `PX:zlo,zhi,half,front:facing` into `(px, [zlo, zhi, half, front], facing)`."""
    parts = spec.split(":")
    if len(parts) != 3:
        raise ValueError(f"region-page must be PX:zlo,zhi,half,front:facing, got {spec!r}")
    px = int(parts[0])
    region = [float(x) for x in parts[1].split(",")]
    if len(region) != 4:
        raise ValueError(f"region must have 4 floats (zlo,zhi,half,front), got {parts[1]!r}")
    facing = parts[2]
    if facing not in BLENDER_FORWARD:
        raise ValueError(f"unknown facing {facing!r}; expected one of {sorted(BLENDER_FORWARD)}")
    return px, region, facing


def parse_clip_arg(spec: str) -> tuple[str, Path]:
    """Parse `name=path.fbx` clip argument."""
    name, sep, path = spec.partition("=")
    if not sep or not name or not path:
        raise ValueError(f"--clip must be NAME=PATH, got {spec!r}")
    return name, Path(path)


def _clear_scene() -> None:
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)


def _save_image_resized(img, out_path: Path, max_dim: int = 0) -> np.ndarray:
    """Save `img` as PNG. `max_dim` 0 keeps the source resolution; a reduction is logged loudly."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = img.size[0], img.size[1]
    if max_dim and (w > max_dim or h > max_dim):
        print(f"TEXTURE REDUCED {out_path.name}: {w}x{h} -> max {max_dim} (explicit tex_max_dim)")
        scale = max_dim / float(max(w, h))
        img.scale(int(round(w * scale)), int(round(h * scale)))
    img.filepath_raw = str(out_path)
    img.file_format = "PNG"
    img.save()
    w, h = img.size[0], img.size[1]
    return np.array(img.pixels[:], dtype=np.float32).reshape(h, w, 4)


def _import_model(src: Path) -> None:
    import bpy

    ext = src.suffix.lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(src))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(src))
    else:
        raise ValueError(f"Unsupported model format: {src}")


def extract_textures(out_dir: Path, prefix: str, max_dim: int = 0, cavity_map: bool = False) -> None:
    """Save packed glTF/FBX albedo, ORM, and normal maps as resized PNGs and optional cavity map."""
    import bpy

    color_img = normal_img = orm_img = None
    for mat in list(bpy.data.materials):
        if not mat or not mat.node_tree:
            continue
        for node in mat.node_tree.nodes:
            if node.type != "TEX_IMAGE" or not node.image or node.image.size[0] == 0:
                continue
            img = node.image
            targets = " ".join(
                f"{link.to_node.name}.{link.to_socket.name}".lower()
                for out in node.outputs
                for link in out.links
            )
            hint = f"{img.name} {img.filepath} {targets}".lower()
            if "normal" in targets or any(k in hint for k in ("normal", "_nrm")):
                normal_img = img
            elif "base color" in targets:
                color_img = img
            elif any(k in targets for k in ("roughness", "metallic")) or any(k in hint for k in ("orm", "occlusion")):
                if orm_img is None or "orm" in hint:
                    orm_img = img
            elif color_img is None and any(k in hint for k in ("color", "albedo", "base", "diffuse")):
                color_img = img

    for img in list(bpy.data.images):
        if img.size[0] == 0:
            continue
        hint = f"{img.name} {img.filepath}".lower()
        if color_img is None and any(k in hint for k in ("color", "albedo", "base", "diffuse")):
            color_img = img
        elif normal_img is None and "normal" in hint:
            normal_img = img
        elif orm_img is None and any(k in hint for k in ("orm", "rough", "metal")):
            orm_img = img

    normal_arr = None
    orm_arr = None
    if color_img:
        _save_image_resized(color_img, out_dir / f"{prefix}_albedo.png", max_dim=max_dim)
    if orm_img:
        orm_arr = _save_image_resized(orm_img, out_dir / f"{prefix}_orm.png", max_dim=max_dim)
    if normal_img:
        normal_arr = _save_image_resized(normal_img, out_dir / f"{prefix}_normal.png", max_dim=max_dim)
    if cavity_map and normal_arr is not None:
        has_ao = orm_img is not None and any(
            k in f"{orm_img.name} {orm_img.filepath}".lower() for k in ("orm", "ao", "occlusion")
        )
        cavity = compute_cavity_array(normal_arr, orm_arr if has_ao else None)
        h, w = cavity.shape
        rgba = np.ones((h, w, 4), dtype=np.float32)
        rgba[:, :, 0] = cavity
        rgba[:, :, 1] = cavity
        rgba[:, :, 2] = cavity
        out_path = out_dir / f"{prefix}_cavity.png"
        img = bpy.data.images.new(name=out_path.stem, width=w, height=h, alpha=False)
        img.pixels.foreach_set(rgba.ravel())
        img.filepath_raw = str(out_path)
        img.file_format = "PNG"
        img.save()
        bpy.data.images.remove(img)
        print(f"Saved cavity map {out_path} ({w}x{h}, min={cavity.min():.3f}, med={np.median(cavity):.3f})")


def weld_uv_seams_and_smooth(obj, dist: float = WELD_DIST) -> set[int]:
    """Weld coincident vertices split along glTF UV seams while keeping loop UVs and smooth normals.

    Tight 0.01 mm (`1e-5`) tolerance prevents collapsing real neighbours across thin blade edges.
    Returns vertex indices on UV island boundaries so Collapse Decimate can protect them.
    """
    import bmesh
    import bpy

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    before = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=dist)
    after = len(bm.verts)
    bm.verts.index_update()
    uv_lay = bm.loops.layers.uv.active
    seam_vidx: set[int] = set()
    if uv_lay is not None:
        for e in bm.edges:
            if len(e.link_faces) == 2:
                l0, l1 = e.link_loops[0], e.link_loops[1]
                if (
                    (l0[uv_lay].uv - l1.link_loop_next[uv_lay].uv).length > 1e-4
                    or (l0.link_loop_next[uv_lay].uv - l1[uv_lay].uv).length > 1e-4
                ):
                    e.seam = True
                    seam_vidx.add(e.verts[0].index)
                    seam_vidx.add(e.verts[1].index)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    if obj.data.has_custom_normals:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
    obj.data.update()
    print(f"Welded UV seams on {obj.name}: {before} -> {after} verts (dist={dist * 1000:.3f}mm, seam_verts={len(seam_vidx)})")
    return seam_vidx


def reduction_stats(src_to_dst: np.ndarray, dst_to_src: np.ndarray, diag: float) -> dict[str, float]:
    """Surface-distance statistics of a reduction, as shares of the source bbox diagonal."""
    d = np.concatenate([np.asarray(src_to_dst, float), np.asarray(dst_to_src, float)]) / max(diag, 1e-9)
    return {
        "p95": float(np.percentile(d, 95)),
        "p99": float(np.percentile(d, 99)),
        "max": float(d.max()) if len(d) else 0.0,
        "src_p99": float(np.percentile(np.asarray(src_to_dst, float) / max(diag, 1e-9), 99)),
    }


def reduction_passes(stats: dict[str, float]) -> bool:
    return stats["p95"] <= REDUCTION_P95_MAX and stats["p99"] <= REDUCTION_P99_MAX


def _sample_surface(obj, n: int, seed: int = 0) -> np.ndarray:
    """Area-weighted random points on an object's evaluated triangles, in world space."""
    import bpy

    deps = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(deps)
    me = ev.to_mesh()
    me.calc_loop_triangles()
    tri = np.empty(len(me.loop_triangles) * 3, np.int64)
    me.loop_triangles.foreach_get("vertices", tri)
    co = np.empty(len(me.vertices) * 3, np.float64)
    me.vertices.foreach_get("co", co)
    ev.to_mesh_clear()
    m = np.array(obj.matrix_world)
    co = co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
    t = co[tri.reshape(-1, 3)]
    area = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(t), size=n, p=area / area.sum())
    u, v = rng.random(n), rng.random(n)
    flip = u + v > 1.0
    u[flip], v[flip] = 1.0 - u[flip], 1.0 - v[flip]
    a, b, c = t[pick, 0], t[pick, 1], t[pick, 2]
    return a + (b - a) * u[:, None] + (c - a) * v[:, None]


def _surface_distances(points: np.ndarray, obj) -> np.ndarray:
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    deps = bpy.context.evaluated_depsgraph_get()
    bvh = BVHTree.FromObject(obj, deps)
    inv = obj.matrix_world.inverted()
    scale = obj.matrix_world.to_scale()[0]
    out = np.empty(len(points))
    for i, p in enumerate(points):
        hit = bvh.find_nearest(inv @ Vector(p))
        out[i] = hit[3] * scale if hit[0] is not None else np.inf
    return out


def render_reduction_board(src_obj, dst_obj, out_png: Path, size: int = 640) -> None:
    """Workbench renders of source vs reduced from front/side/back/3-4, source on top, reduced below."""
    import bpy
    from mathutils import Vector

    scene = bpy.context.scene
    prev = (scene.render.engine, scene.render.resolution_x, scene.render.resolution_y, scene.camera, scene.render.filepath)
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "SINGLE"
    scene.render.resolution_x = scene.render.resolution_y = size
    cam_data = bpy.data.cameras.new("_redcam")
    cam_data.type = "ORTHO"
    cam = bpy.data.objects.new("_redcam", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    corners = [src_obj.matrix_world @ Vector(c) for c in src_obj.bound_box]
    lo = Vector((min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners)))
    hi = Vector((max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners)))
    centre, span = (lo + hi) / 2, max((hi - lo).length, 1e-4)
    cam_data.ortho_scale = span * 0.75
    hidden = {o: o.hide_render for o in scene.objects}
    tiles: list[list[np.ndarray]] = []
    tmp = out_png.with_suffix(".tile.png")
    for obj in (src_obj, dst_obj):
        row = []
        for o in scene.objects:
            if o.type == "MESH":
                o.hide_render = o is not obj
        for yaw in (0.0, 90.0, 180.0, 35.0):
            r = np.radians(yaw)
            cam.location = centre + Vector((np.sin(r), -np.cos(r), 0.15)) * span * 2.0
            cam.rotation_euler = (centre - cam.location).to_track_quat("-Z", "Y").to_euler()
            scene.render.filepath = str(tmp)
            bpy.ops.render.render(write_still=True)
            img = bpy.data.images.load(str(tmp))
            px = np.array(img.pixels[:], np.float32).reshape(size, size, 4)[::-1, :, :3]
            bpy.data.images.remove(img)
            row.append(px)
        tiles.append(row)
    board = np.concatenate([np.concatenate(r, axis=1) for r in tiles], axis=0)
    h, w = board.shape[:2]
    img = bpy.data.images.new(out_png.stem, w, h)
    rgba = np.ones((h, w, 4), np.float32)
    rgba[:, :, :3] = board[::-1]
    img.pixels.foreach_set(rgba.ravel())
    img.filepath_raw = str(out_png)
    img.file_format = "PNG"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save()
    bpy.data.images.remove(img)
    tmp.unlink(missing_ok=True)
    for o, h_ in hidden.items():
        o.hide_render = h_
    bpy.data.objects.remove(cam, do_unlink=True)
    scene.render.engine, scene.render.resolution_x, scene.render.resolution_y, scene.camera, scene.render.filepath = prev
    print(f"REDUCTION BOARD {out_png} (top: source, bottom: reduced)")


def decimate_preserve_uv_and_normals(
    obj,
    target_tris: int,
    weld_dist: float = WELD_DIST,
    board: Path | None = None,
    allow_detail_loss: bool = False,
) -> dict[str, float] | None:
    """Weld glTF UV seams, then (only when `target_tris` > 0) decimate with UV-seam protection and transfer
    high-poly smooth normals. Every reduction is measured against its source surface and writes a
    before/after board; it raises when detail is lost beyond REDUCTION_P95_MAX / REDUCTION_P99_MAX unless
    `allow_detail_loss` (which only a reviewed board justifies)."""
    import bpy

    seam_vidx = weld_uv_seams_and_smooth(obj, dist=weld_dist)
    cur_polys = len(obj.data.polygons)
    if target_tris <= 0:
        print(f"Mesh {obj.name}: kept at full detail ({cur_polys} polys, no reduction requested)")
        return None
    if cur_polys <= target_tris:
        print(f"Mesh {obj.name} already {cur_polys} polys <= {target_tris}")
        return

    high_mesh = obj.data.copy()
    high_obj = bpy.data.objects.new(f"{obj.name}_highref", high_mesh)
    bpy.context.collection.objects.link(high_obj)
    high_obj.matrix_world = obj.matrix_world.copy()

    vg = None
    if seam_vidx:
        vg = obj.vertex_groups.new(name="_uv_interior")
        all_ids = set(range(len(obj.data.vertices)))
        vg.add(list(all_ids - seam_vidx), 1.0, "REPLACE")
        vg.add(list(seam_vidx), 0.02, "REPLACE")

    ratio = max(0.002, min(0.95, float(target_tris) / float(cur_polys)))
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new(name="GameDecimate", type="DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    if vg is not None:
        mod.vertex_group = vg.name
        mod.vertex_group_factor = 10.0
    if len(obj.modifiers) > 1:
        bpy.ops.object.modifier_move_to_index(modifier=mod.name, index=0)
    bpy.ops.object.modifier_apply(modifier=mod.name)
    if vg is not None:
        vg_live = obj.vertex_groups.get("_uv_interior")
        if vg_live is not None:
            obj.vertex_groups.remove(vg_live)
    obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
    obj.data.update()

    dt = obj.modifiers.new(name="HighPolyNormals", type="DATA_TRANSFER")
    dt.object = high_obj
    dt.use_loop_data = True
    dt.data_types_loops = {"CUSTOM_NORMAL"}
    dt.loop_mapping = "POLYINTERP_NEAREST"
    if len(obj.modifiers) > 1:
        bpy.ops.object.modifier_move_to_index(modifier=dt.name, index=0)
    bpy.ops.object.modifier_apply(modifier=dt.name)

    corners = [high_obj.matrix_world @ v.co for v in high_obj.data.vertices]
    cs = np.array([tuple(c) for c in corners])
    diag = float(np.linalg.norm(cs.max(0) - cs.min(0)))
    src_pts = _sample_surface(high_obj, 20000, seed=1)
    dst_pts = _sample_surface(obj, 20000, seed=2)
    stats = reduction_stats(_surface_distances(src_pts, obj), _surface_distances(dst_pts, high_obj), diag)
    ok = reduction_passes(stats)
    if board is None:
        board = Path(tempfile.gettempdir()) / f"reduction_{obj.name}.png"
    render_reduction_board(high_obj, obj, Path(board))
    bpy.data.objects.remove(high_obj, do_unlink=True)
    bpy.data.meshes.remove(high_mesh, do_unlink=True)
    print(
        f"Decimated {obj.name}: {cur_polys} -> {len(obj.data.polygons)} tris (ratio={ratio:.4f}); "
        f"REDUCTION {'PASS' if ok else 'FAIL'} p95={stats['p95']:.4f} p99={stats['p99']:.4f} of diag "
        f"(limits {REDUCTION_P95_MAX}/{REDUCTION_P99_MAX}); board {board}"
    )
    if not ok and not allow_detail_loss:
        raise RuntimeError(
            f"Reduction of {obj.name} to {target_tris} tris loses detail (p95={stats['p95']:.4f}, p99={stats['p99']:.4f}). "
            f"Ship the full mesh, raise the budget, or have the board {board} reviewed before passing allow_detail_loss."
        )
    return stats


def rnm_blend(base_rgb: np.ndarray, detail_rgb: np.ndarray) -> np.ndarray:
    """Reoriented normal mapping: put a detail tangent normal map on top of a baked base normal map.
    Inputs/outputs are [0,1] RGB tangent-space maps of the same size."""
    t = base_rgb * np.array([2.0, 2.0, 2.0]) + np.array([-1.0, -1.0, 0.0])
    u = detail_rgb * np.array([-2.0, -2.0, 2.0]) + np.array([1.0, 1.0, -1.0])
    r = t * np.sum(t * u, axis=-1, keepdims=True) - u * t[..., 2:3]
    r /= np.maximum(np.linalg.norm(r, axis=-1, keepdims=True), 1e-8)
    return r * 0.5 + 0.5


def _blur1(img: np.ndarray) -> np.ndarray:
    k = np.array([1.0, 4.0, 6.0, 4.0, 1.0]) / 16.0
    pad = np.pad(img, 2, mode="edge")
    tmp = sum(k[i] * pad[:, i : i + img.shape[1]] for i in range(5))
    return sum(k[i] * tmp[i : i + img.shape[0], :] for i in range(5))


def render_match(a: np.ndarray, b: np.ndarray) -> dict[str, float]:
    """Compare two renders (H,W,4 float, alpha = coverage): silhouette IoU and p95 luminance error inside."""
    ma, mb = a[..., 3] > 0.5, b[..., 3] > 0.5
    union = ma | mb
    iou = float((ma & mb).sum() / max(union.sum(), 1))
    # Compare at viewing scale, not texel scale: a 1-px blur removes sub-pixel edge shifts and
    # aliasing that no viewer sees (as perceptual metrics like FLIP do), while lost relief survives it.
    la = _blur1(a[..., :3] @ np.array([0.299, 0.587, 0.114]))
    lb = _blur1(b[..., :3] @ np.array([0.299, 0.587, 0.114]))
    both = ma & mb
    err = np.abs(la - lb)[both]
    return {"iou": iou, "lum_p95": float(np.percentile(err, 95)) if err.size else 1.0,
            "lum_mean": float(err.mean()) if err.size else 1.0}


def render_match_passes(m: dict[str, float]) -> bool:
    return m["iou"] >= RENDER_IOU_MIN and m["lum_p95"] <= RENDER_LUM_P95_MAX and m["lum_mean"] <= RENDER_LUM_MEAN_MAX


def _image_from_array(name: str, rgb: np.ndarray, non_color: bool = True):
    import bpy

    h, w = rgb.shape[:2]
    img = bpy.data.images.new(name, w, h, alpha=False, float_buffer=False)
    if non_color:
        img.colorspace_settings.name = "Non-Color"
    rgba = np.ones((h, w, 4), np.float32)
    rgba[..., :3] = rgb[::-1]
    img.pixels.foreach_set(rgba.ravel())
    img.pack()
    return img


def _image_to_array(img) -> np.ndarray:
    w, h = img.size
    px = np.array(img.pixels[:], np.float32).reshape(h, w, 4)
    return px[::-1, :, :3].copy()


def _find_normal_image(obj):
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None or not mat.use_nodes:
            continue
        for node in mat.node_tree.nodes:
            if node.type == "NORMAL_MAP":
                link = node.inputs["Color"].links
                if link and link[0].from_node.type == "TEX_IMAGE":
                    return link[0].from_node.image
    return None


def bake_normal_down(high_obj, low_obj, size: int = 2048, detail_image=None, ray_share: float | None = None):
    """Cycles selected-to-active tangent-normal bake of `high_obj`'s geometry onto `low_obj`'s UVs,
    then RNM-blend an existing detail normal map (e.g. the generator's) on top. Returns a packed image."""
    import bpy

    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 1
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        for d in prefs.devices:
            d.use = True
        sc.cycles.device = "GPU"
    except Exception:  # noqa: BLE001
        pass
    from mathutils import Vector

    corners = np.array([tuple(high_obj.matrix_world @ Vector(c)) for c in high_obj.bound_box])
    diag = float(np.linalg.norm(corners.max(0) - corners.min(0)))
    bk = sc.render.bake
    bk.use_selected_to_active = True
    bk.use_cage = False
    # Rays must reach across the reduction error but not across the part's own thickness (thin straps,
    # belts and cuffs otherwise pick up the opposite face): size them from the measured surface error.
    share = ray_share if ray_share is not None else 0.01
    bk.cage_extrusion = share * diag
    bk.max_ray_distance = 2.0 * share * diag
    bk.normal_space = "TANGENT"
    bk.margin = 16
    img = bpy.data.images.new(f"{low_obj.name}_bakeN", size, size, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    if not low_obj.data.materials:
        low_obj.data.materials.append(bpy.data.materials.new(f"{low_obj.name}_mat"))
    for slot in low_obj.material_slots:
        mat = slot.material
        mat.use_nodes = True
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.name = "_bake_target"
        node.image = img
        mat.node_tree.nodes.active = node
    bpy.ops.object.select_all(action="DESELECT")
    high_obj.select_set(True)
    low_obj.select_set(True)
    bpy.context.view_layer.objects.active = low_obj
    bpy.ops.object.bake(type="NORMAL")
    for slot in low_obj.material_slots:
        n = slot.material.node_tree.nodes.get("_bake_target")
        if n is not None:
            slot.material.node_tree.nodes.remove(n)
    base = _image_to_array(img)
    if detail_image is not None:
        if tuple(detail_image.size) != (size, size):
            detail_image = detail_image.copy()
            detail_image.scale(size, size)
        base = rnm_blend(base, _image_to_array(detail_image))
    bpy.data.images.remove(img)
    return _image_from_array(f"{low_obj.name}_normal", base)


def _lit_material(name: str, normal_image):
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (0.55, 0.55, 0.55, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.55
    if normal_image is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = normal_image
        # Re-setting the colour space of an unsaved generated image regenerates (blanks) its pixels.
        if tex.image.colorspace_settings.name != "Non-Color":
            tex.image.colorspace_settings.name = "Non-Color"
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(tex.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def render_lit_views(obj, normal_image, size: int = 512, yaws=(0.0, 90.0, 180.0, 35.0), material=None,
                     frame: float = 0.8) -> list[np.ndarray]:
    """Ortho renders of `obj` alone under a fixed key + rim light with only its normal map (grey material),
    or with `material` when given (e.g. a textured look)."""
    import bpy
    from mathutils import Vector

    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 16
    sc.render.film_transparent = True
    sc.render.resolution_x = sc.render.resolution_y = size
    sc.view_settings.view_transform = "Standard"
    saved = [(s, s.material) for s in obj.material_slots]
    mat = material if material is not None else _lit_material(f"{obj.name}_lit", normal_image)
    if not obj.material_slots:
        obj.data.materials.append(mat)
    for s in obj.material_slots:
        s.material = mat
    hidden = {o: o.hide_render for o in sc.objects}
    for o in sc.objects:
        if o.type == "MESH":
            o.hide_render = o is not obj
    cam_d = bpy.data.cameras.new("_lit_cam")
    cam_d.type = "ORTHO"
    cam = bpy.data.objects.new("_lit_cam", cam_d)
    sc.collection.objects.link(cam)
    sc.camera = cam
    key_d = bpy.data.lights.new("_key", "SUN")
    key_d.energy = 4.0
    key = bpy.data.objects.new("_key", key_d)
    sc.collection.objects.link(key)
    rim_d = bpy.data.lights.new("_rim", "SUN")
    rim_d.energy = 2.0
    rim = bpy.data.objects.new("_rim", rim_d)
    sc.collection.objects.link(rim)
    cs = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = Vector((min(c.x for c in cs), min(c.y for c in cs), min(c.z for c in cs)))
    hi = Vector((max(c.x for c in cs), max(c.y for c in cs), max(c.z for c in cs)))
    centre, span = (lo + hi) / 2, max((hi - lo).length, 1e-4)
    cam_d.ortho_scale = span * frame
    out = []
    tmp = Path(tempfile.gettempdir()) / f"_lit_{obj.name}.png"
    for yaw in yaws:
        r = np.radians(yaw)
        cam.location = centre + Vector((np.sin(r), -np.cos(r), 0.12)) * span * 2.0
        cam.rotation_euler = (centre - cam.location).to_track_quat("-Z", "Y").to_euler()
        key.rotation_euler = (np.radians(50), 0.0, r + np.radians(35))
        rim.rotation_euler = (np.radians(70), 0.0, r + np.radians(200))
        sc.render.filepath = str(tmp)
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(str(tmp))
        out.append(np.array(img.pixels[:], np.float32).reshape(size, size, 4)[::-1].copy())
        bpy.data.images.remove(img)
    for o, h in hidden.items():
        o.hide_render = h
    for s, m in saved:
        s.material = m
    for ob in (cam, key, rim):
        bpy.data.objects.remove(ob, do_unlink=True)
    tmp.unlink(missing_ok=True)
    return out


def reduce_with_bake(
    obj,
    budgets: tuple[int, ...] = (20_000, 50_000, 100_000, 200_000, 400_000, 800_000),
    size: int = 2048,
    board_dir: Path | None = None,
) -> dict[str, object]:
    """Pro reduction: for each budget (smallest first) decimate a copy, bake the full sculpt's normals onto it
    (RNM-blended with the generator's own normal map), render source vs low+map under the same lights, and
    ship the first budget whose renders match (silhouette IoU, luminance error). Keeps the full mesh when
    none matches. Writes the chosen side-by-side board (top: source, bottom: low + baked normal)."""
    import bpy

    detail = _find_normal_image(obj)
    src_renders = render_lit_views(obj, detail)
    cur = len(obj.data.polygons)
    for budget in sorted(budgets):
        if budget >= cur:
            break
        trial_mesh = obj.data.copy()
        trial = bpy.data.objects.new(f"{obj.name}_low{budget}", trial_mesh)
        bpy.context.collection.objects.link(trial)
        trial.matrix_world = obj.matrix_world.copy()
        dstats = decimate_preserve_uv_and_normals(trial, budget, allow_detail_loss=True)

        def judge(normal_image):
            rs = render_lit_views(trial, normal_image)
            sc = [render_match(a, b) for a, b in zip(src_renders, rs)]
            return rs, {k: (min if k == "iou" else max)(x[k] for x in sc) for k in sc[0]}

        # Two candidates per budget: the generator's own detail map on the reduced mesh (enough when the
        # carried-over sculpt normals hold the form), and a fresh high->low bake RNM-blended with it (needed
        # when the reduction flattens relief). Keep whichever renders closer to the source.
        plain_renders, plain = judge(detail)
        ray_share = min(0.01, max(0.0005, 3.0 * dstats["p99"])) if dstats else 0.002
        baked = bake_normal_down(obj, trial, size=size, detail_image=detail, ray_share=ray_share)
        baked_renders, with_bake = judge(baked)
        use_bake = with_bake["lum_mean"] < plain["lum_mean"]
        low_renders, worst = (baked_renders, with_bake) if use_bake else (plain_renders, plain)
        if not use_bake:
            bpy.data.images.remove(baked)
            baked = None
        ok = render_match_passes(worst)
        print(f"  bake-reduce budget {budget}: plain p95={plain['lum_p95']:.3f} baked p95={with_bake['lum_p95']:.3f} "
              f"-> {'baked' if use_bake else 'plain'} iou={worst['iou']:.4f} lum_p95={worst['lum_p95']:.3f} "
              f"lum_mean={worst['lum_mean']:.4f} -> {'keep' if ok else 'reject'}")
        if board_dir is not None:
            board_dir.mkdir(parents=True, exist_ok=True)
            top = np.concatenate([r[..., :3] for r in src_renders], axis=1)
            bot = np.concatenate([r[..., :3] for r in low_renders], axis=1)
            diff = np.concatenate([np.abs(a[..., :3] - b[..., :3]) * 4.0 for a, b in zip(src_renders, low_renders)], axis=1)
            arr = np.concatenate([top, bot, np.clip(diff, 0, 1)], axis=0)
            bimg = _image_from_array(f"{obj.name}_bake_board", np.clip(arr, 0, 1), non_color=False)
            bimg.filepath_raw = str(board_dir / f"{obj.name}_bake_{budget}{'' if ok else '_rejected'}.png")
            bimg.file_format = "PNG"
            bimg.save()
            bpy.data.images.remove(bimg)
        if ok:
            old = obj.data
            obj.data = trial_mesh
            bpy.data.objects.remove(trial, do_unlink=True)
            bpy.data.meshes.remove(old, do_unlink=True)
            return {"from": cur, "to": len(obj.data.polygons), "budget": budget, "normal_image": baked,
                    "normal": "baked+detail" if baked is not None else "generator detail", **worst}
        if baked is not None:
            bpy.data.images.remove(baked)
        bpy.data.objects.remove(trial, do_unlink=True)
        bpy.data.meshes.remove(trial_mesh, do_unlink=True)
    print(f"  bake-reduce {obj.name}: kept the full {cur}-triangle mesh (no budget matched)")
    return {"from": cur, "to": cur, "budget": None, "normal_image": None}


def write_part_textures(obj, tex_dir: Path, prefix: str, baked_normal=None) -> None:
    """Write albedo/ORM at source resolution; the baked normal (if any) replaces the generator's normal on
    disk and in the object's material, and a cavity map is derived from whichever normal ships."""
    import bpy

    extract_textures(tex_dir, prefix, max_dim=0, cavity_map=baked_normal is None)
    if baked_normal is None:
        return
    baked_normal.filepath_raw = str(tex_dir / f"{prefix}_normal.png")
    baked_normal.file_format = "PNG"
    baked_normal.save()
    w, h = baked_normal.size
    cav = compute_cavity_array(np.array(baked_normal.pixels[:], np.float32).reshape(h, w, 4))
    rgba = np.ones((h, w, 4), np.float32)
    rgba[..., :3] = cav[..., None]
    cimg = bpy.data.images.new(f"{prefix}_cavity", w, h, alpha=False)
    cimg.pixels.foreach_set(rgba.ravel())
    cimg.filepath_raw = str(tex_dir / f"{prefix}_cavity.png")
    cimg.file_format = "PNG"
    cimg.save()
    bpy.data.images.remove(cimg)
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None or not mat.use_nodes:
            continue
        for node in mat.node_tree.nodes:
            if node.type == "NORMAL_MAP" and node.inputs["Color"].links:
                src = node.inputs["Color"].links[0].from_node
                if src.type == "TEX_IMAGE":
                    src.image = baked_normal


def bake_reduce_file(src: Path, out_glb: Path, tex_dir: Path | None, report_dir: Path | None, prefix: str | None) -> dict:
    """CLI body: import a generated part, weld, bake-reduce (or keep full), write textures, export GLB."""
    import bpy

    _clear_scene()
    _import_model(src)
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and "icosphere" not in o.name.lower()]
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.parent = None
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    weld_uv_seams_and_smooth(obj)
    res = reduce_with_bake(obj, board_dir=report_dir)
    baked = res.pop("normal_image", None)
    if tex_dir is not None:
        write_part_textures(obj, tex_dir, prefix or out_glb.stem, baked)
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.ops.export_scene.gltf(filepath=str(out_glb), export_format="GLB", use_selection=True, export_yup=True,
                              export_tangents=True, export_image_format="AUTO")
    res["out"] = str(out_glb)
    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / f"{out_glb.stem}_reduce.json").write_text(json.dumps(res, indent=1))
    print("BAKE_REDUCE " + json.dumps(res))
    return res


def rigid_fit(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Least-squares rigid transform (Kabsch) taking src points onto dst points; 4x4."""
    cs, cd = src.mean(0), dst.mean(0)
    h = (src - cs).T @ (dst - cd)
    u, _, vt = np.linalg.svd(h)
    d = np.sign(np.linalg.det(vt.T @ u.T))
    r = vt.T @ np.diag([1.0, 1.0, d]) @ u.T
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = cd - r @ cs
    return m


def rasterize_uv_mask(uv_tris: np.ndarray, size: int) -> np.ndarray:
    """Boolean (size,size) mask, row 0 = top (v=1), covering the given UV triangles (N,3,2)."""
    mask = np.zeros((size, size), bool)
    for tri in uv_tris:
        px = np.c_[tri[:, 0] * size, (1.0 - tri[:, 1]) * size]
        x0, y0 = np.floor(px.min(0)).astype(int)
        x1, y1 = np.ceil(px.max(0)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, size - 1), min(y1, size - 1)
        if x1 < x0 or y1 < y0:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        a, b, c = px
        den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(den) < 1e-12:
            continue
        w0 = ((b[1] - c[1]) * (gx - c[0]) + (c[0] - b[0]) * (gy - c[1])) / den
        w1 = ((c[1] - a[1]) * (gx - c[0]) + (a[0] - c[0]) * (gy - c[1])) / den
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (1 - w0 - w1 >= -1e-6)
        mask[y0 : y1 + 1, x0 : x1 + 1] |= inside
    return mask


def _shift(a: np.ndarray, dy: int, dx: int, fill=0) -> np.ndarray:
    """Shift without wrap-around (texture edges are not neighbours of the opposite edge)."""
    out = np.full_like(a, fill)
    h, w = a.shape[:2]
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    out[yd, xd] = a[ys, xs]
    return out


def heal_island_borders(img: np.ndarray, cover: np.ndarray, band: int = 4) -> np.ndarray:
    """Replace the outer `band` texels of each UV island (and the gutter) by pushing interior values outward."""
    inner = cover.copy()
    for _ in range(band):
        inner = inner & _shift(inner, 1, 0) & _shift(inner, -1, 0) & _shift(inner, 0, 1) & _shift(inner, 0, -1)
    out = img.copy()
    known = inner.copy()
    for _ in range(band + 16):
        acc = np.zeros_like(out)
        cnt = np.zeros(known.shape, np.float32)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            k = _shift(known, dy, dx)
            acc += _shift(out, dy, dx) * k[..., None]
            cnt += k
        grow = (~known) & (cnt > 0)
        out[grow] = acc[grow] / cnt[grow][:, None]
        known = known | grow
    return out


def bake_detail_file(low_glb: Path, high_src: Path, out_prefix: Path, size: int = 4096,
                     exclude_bones: tuple[str, ...] = ()) -> dict:
    """Bake a high-detail sculpt's surface onto a rigged low body's UVs (normal + cavity), aligning the two
    first (bbox, quarter turns about vertical, rigid ICP). Faces dominated by `exclude_bones` (e.g. hands a
    sculpt got wrong) keep a flat normal. Writes <prefix>_normal.png and <prefix>_cavity.png."""
    import bpy
    from mathutils import Matrix, Vector
    from mathutils.kdtree import KDTree

    _clear_scene()
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(low_glb.resolve()))
    added = [o for o in bpy.data.objects if o not in before]
    arm = next((o for o in added if o.type == "ARMATURE"), None)
    if arm is not None:
        arm.data.pose_position = "REST"
    low_src = max((o for o in added if o.type == "MESH"), key=lambda o: len(o.data.vertices))
    bpy.context.view_layer.update()
    low = bpy.data.objects.new("low_rest", bpy.data.meshes.new_from_object(low_src.evaluated_get(bpy.context.evaluated_depsgraph_get())))
    low.matrix_world = low_src.matrix_world.copy()
    bpy.context.scene.collection.objects.link(low)
    groups = {g.index: g.name for g in low_src.vertex_groups}
    dominant = [groups.get(max(v.groups, key=lambda g: g.weight).group, "") if v.groups else "" for v in low_src.data.vertices]
    for o in added:
        o.hide_render = True
        o.hide_set(True)

    before = set(bpy.data.objects)
    _import_model(high_src)
    highs = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for o in highs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = highs[0]
    if len(highs) > 1:
        bpy.ops.object.join()
    high = bpy.context.view_layer.objects.active
    high.parent = None
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    def world(o) -> np.ndarray:
        co = np.empty(len(o.data.vertices) * 3)
        o.data.vertices.foreach_get("co", co)
        m = np.array(o.matrix_world)
        return co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]

    def apply(o, m: np.ndarray) -> None:
        o.matrix_world = Matrix(m.tolist()) @ o.matrix_world
        bpy.ops.object.select_all(action="DESELECT")
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    lv, hv = world(low), world(high)
    lmin, lmax, hmin, hmax = lv.min(0), lv.max(0), hv.min(0), hv.max(0)
    sc = (lmax[2] - lmin[2]) / (hmax[2] - hmin[2])
    m = np.eye(4)
    m[:3, :3] *= sc
    m[:3, 3] = (lmin + lmax) / 2 - sc * (hmin + hmax) / 2
    apply(high, m)
    rng = np.random.default_rng(7)
    probe = lv[rng.choice(len(lv), size=min(len(lv), 3000), replace=False)]
    centre = (lmin + lmax) / 2

    def kd(points: np.ndarray) -> KDTree:
        t = KDTree(len(points))
        for i, q in enumerate(points):
            t.insert(Vector(q), i)
        t.balance()
        return t

    def nearest(t: KDTree, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        out, dist = np.empty_like(pts), np.empty(len(pts))
        for i, q in enumerate(pts):
            co, _, d = t.find(Vector(q))
            out[i], dist[i] = co, d
        return out, dist

    best = None
    hv = world(high)
    for k in range(4):
        c, s_ = np.cos(k * np.pi / 2), np.sin(k * np.pi / 2)
        r = np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1.0]])
        sub = ((hv - centre) @ r.T + centre)[rng.choice(len(hv), size=min(len(hv), 60000), replace=False)]
        d = nearest(kd(sub), probe[::3])[1].mean()
        if best is None or d < best[0]:
            best = (d, r)
    m = np.eye(4)
    m[:3, :3] = best[1]
    m[:3, 3] = centre - best[1] @ centre
    apply(high, m)
    for _ in range(10):
        hv = world(high)
        tree = kd(hv[rng.choice(len(hv), size=min(len(hv), 200000), replace=False)])
        near, dist = nearest(tree, probe)
        keep = dist < np.percentile(dist, 90)
        apply(high, rigid_fit(near[keep], probe[keep]))
    _, dist = nearest(tree, lv)
    fit = {"scale": float(sc), "p50_m": float(np.percentile(dist, 50)), "p95_m": float(np.percentile(dist, 95))}
    print("BAKE_DETAIL fit " + json.dumps(fit))

    diag = float(np.linalg.norm(lmax - lmin))
    baked = bake_normal_down(high, low, size=size, ray_share=min(0.02, max(0.002, 1.6 * fit["p95_m"] / diag)))
    w, h = baked.size
    arr = np.array(baked.pixels[:], np.float32).reshape(h, w, 4)[::-1, :, :3].copy()
    if exclude_bones:
        me = low.data
        uv = me.uv_layers.active.data
        me.calc_loop_triangles()
        tris = []
        for lt in me.loop_triangles:
            names = [dominant[v] for v in lt.vertices]
            if any(any(n.endswith(b) or b in n for b in exclude_bones) for n in names):
                tris.append([tuple(uv[li].uv) for li in lt.loops])
        if tris:
            mk = rasterize_uv_mask(np.array(tris), w)
            from_mask = np.array(mk, float)
            for _ in range(3):
                from_mask = np.maximum(from_mask, np.roll(from_mask, 1, 0))
                from_mask = np.maximum(from_mask, np.roll(from_mask, 1, 1))
                from_mask = np.maximum(from_mask, np.roll(from_mask, -1, 0))
                from_mask = np.maximum(from_mask, np.roll(from_mask, -1, 1))
            arr = arr * (1 - from_mask[..., None]) + np.array([0.5, 0.5, 1.0]) * from_mask[..., None]
            print(f"BAKE_DETAIL masked {len(tris)} triangles of {exclude_bones}")
    # Island borders: bake rays at UV seams graze the neighbouring surface and leave coloured fringes, which
    # the cavity pass would turn into ink lines along every seam. Rebuild a border band from interior texels.
    me = low.data
    uvl = me.uv_layers.active.data
    me.calc_loop_triangles()
    all_tris = np.array([[tuple(uvl[li].uv) for li in lt.loops] for lt in me.loop_triangles])
    cover = rasterize_uv_mask(all_tris, w)
    arr = heal_island_borders(arr, cover, band=max(4, w // 340))
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    nimg = _image_from_array(out_prefix.name + "_normal", arr)
    nimg.filepath_raw = str(out_prefix.with_name(out_prefix.name + "_normal.png"))
    nimg.file_format = "PNG"
    nimg.save()
    rgba = np.ones((h, w, 4), np.float32)
    rgba[..., :3] = arr[::-1]
    cav = compute_cavity_array(rgba)
    cimg = bpy.data.images.new(out_prefix.name + "_cavity", w, h, alpha=False)
    crgba = np.ones((h, w, 4), np.float32)
    crgba[..., :3] = cav[..., None]
    cimg.pixels.foreach_set(crgba.ravel())
    cimg.filepath_raw = str(out_prefix.with_name(out_prefix.name + "_cavity.png"))
    cimg.file_format = "PNG"
    cimg.save()
    print("BAKE_DETAIL wrote " + str(out_prefix) + "_{normal,cavity}.png")
    return fit


def _world_mesh_bounds(obj):
    import bpy
    from mathutils import Vector

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    mesh = eo.to_mesh()
    mat = obj.matrix_world
    pts = [mat @ v.co for v in mesh.vertices]
    eo.to_mesh_clear()
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    zs = [p.z for p in pts]
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def _apply_armature_and_mesh_transform(arm, mesh_obj, rot_z_deg: float, target_height: float) -> None:
    import bpy

    if abs(rot_z_deg) > 1e-3:
        arm.rotation_mode = "XYZ"
        arm.rotation_euler.z += math.radians(rot_z_deg)
        bpy.context.view_layer.update()

    bmin, bmax = _world_mesh_bounds(mesh_obj)
    cur_h = bmax.z - bmin.z
    scale = target_height / max(cur_h, 1e-4)
    arm.scale = (arm.scale.x * scale, arm.scale.y * scale, arm.scale.z * scale)
    bpy.context.view_layer.update()

    bmin2, bmax2 = _world_mesh_bounds(mesh_obj)
    arm.location.x -= 0.5 * (bmin2.x + bmax2.x)
    arm.location.y -= 0.5 * (bmin2.y + bmax2.y)
    arm.location.z -= bmin2.z
    bpy.context.view_layer.update()

    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    bmin3, bmax3 = _world_mesh_bounds(mesh_obj)
    print(f"Normalized {arm.name}: min={tuple(round(v, 3) for v in bmin3)} max={tuple(round(v, 3) for v in bmax3)} height={bmax3.z - bmin3.z:.3f}m")


def _topo_bone_order(arm) -> list[str]:
    ordered: list[str] = []
    visited: set[str] = set()

    def visit(b) -> None:
        if b.name in visited:
            return
        if b.parent:
            visit(b.parent)
        visited.add(b.name)
        ordered.append(b.name)

    for b in arm.data.bones:
        visit(b)
    return ordered


def _bone_prefix(arm) -> str:
    hips = next((b.name for b in arm.data.bones if b.name.endswith("Hips")), None)
    if hips is None:
        raise RuntimeError(f"Armature {arm.name!r} has no *Hips bone")
    return hips[: -len("Hips")]


def _pushed_arm(world_rot: dict, prefix: str, side: str, angle_deg: float, way_out, bone: str = "Arm"):
    from mathutils import Quaternion, Vector

    arm_q = world_rot[f"{prefix}{side}{bone}"]
    axis = (arm_q @ Vector((0.0, 1.0, 0.0))).cross(way_out)
    if axis.length < 1e-6:
        return arm_q
    return (Quaternion(axis.normalized(), math.radians(angle_deg)) @ arm_q).normalized()


def _smooth_ways(ways: list, angles: list[float], hold: int) -> list:
    from mathutils import Vector

    out = []
    for i in range(len(ways)):
        acc = Vector((0.0, 0.0, 0.0))
        for j in range(max(0, i - hold), min(len(ways), i + hold + 1)):
            acc += ways[j] * angles[j]
        out.append(acc.normalized() if acc.length > 1e-9 else ways[i])
    return out


def frame_from_axes(primary, secondary) -> np.ndarray:
    """Orthonormal 3x3 frame (columns x, y, z) with y along `primary` and z along `secondary` made orthogonal."""
    y = np.asarray(primary, dtype=np.float64)
    y = y / np.linalg.norm(y)
    z = np.asarray(secondary, dtype=np.float64)
    z = z - y * float(z @ y)
    n = np.linalg.norm(z)
    if n < 1e-8:
        return np.eye(3)
    z = z / n
    x = np.cross(y, z)
    return np.stack([x, y, z], axis=1)


def rest_alignment(src_dir, src_secondary, dst_dir, dst_secondary) -> np.ndarray:
    """World rotation taking the destination rest frame onto the source rest frame (direction AND twist)."""
    fs = frame_from_axes(src_dir, src_secondary)
    fd = frame_from_axes(dst_dir, dst_secondary)
    return fs @ fd.T


def _palm_normal(arm, prefix: str, side: str):
    """Palm-plane normal from the hand, index and pinky joints; None when the rig has no fingers."""
    bones = arm.data.bones
    names = [f"{prefix}{side}Hand", f"{prefix}{side}HandIndex1", f"{prefix}{side}HandPinky1"]
    if any(n not in bones for n in names):
        return None
    h, i, p = (arm.matrix_world @ bones[n].head_local for n in names)
    n = (i - h).cross(p - h)
    return None if n.length < 1e-9 else n.normalized()


def _arm_chain_bones(arm, prefix: str) -> list[str]:
    out: list[str] = []
    for side in ("Left", "Right"):
        root = arm.data.bones.get(f"{prefix}{side}Arm")
        if root is not None:
            out.append(root.name)
            out.extend(b.name for b in root.children_recursive)
    return out


def retarget_mixamo_clip(
    dst_arm,
    fbx_path: Path,
    clip_name: str,
    lock_xy_root: bool = True,
    probe: measure_limb_clearance.LimbProbe | None = None,
):
    """Retarget a Mixamo FBX animation onto a Mixamo-named armature with A-pose->T-pose swing and clearance push."""
    import bpy
    from mathutils import Quaternion, Vector

    before = set(bpy.data.objects)
    before_actions = set(bpy.data.actions)
    bpy.ops.import_scene.fbx(filepath=str(fbx_path), automatic_bone_orientation=False)
    new_objs = [o for o in bpy.data.objects if o not in before]
    src_arms = [o for o in new_objs if o.type == "ARMATURE"]
    if not src_arms:
        raise RuntimeError(f"No armature in {fbx_path}")
    src_arm = src_arms[0]

    src_action = src_arm.animation_data.action if src_arm.animation_data else None
    if src_action is None:
        new_actions = [a for a in bpy.data.actions if a not in before_actions]
        if not new_actions:
            raise RuntimeError(f"No action in {fbx_path}")
        src_action = new_actions[0]
        src_arm.animation_data_create()
        src_arm.animation_data.action = src_action

    f_start = int(round(src_action.frame_range[0]))
    f_end = int(round(src_action.frame_range[1]))
    scene = bpy.context.scene

    dst_prefix = _bone_prefix(dst_arm)
    src_prefix = _bone_prefix(src_arm)

    def src_name_for(dst_bn: str) -> str:
        return src_prefix + dst_bn[len(dst_prefix) :]

    src_world_q = src_arm.matrix_world.to_quaternion()
    dst_world_q = dst_arm.matrix_world.to_quaternion()

    src_rest_world = {b.name: (src_world_q @ b.matrix_local.to_quaternion()).normalized() for b in src_arm.data.bones}
    dst_rest_world = {b.name: (dst_world_q @ b.matrix_local.to_quaternion()).normalized() for b in dst_arm.data.bones}
    dst_rest_local = {b.name: b.matrix_local.to_quaternion().normalized() for b in dst_arm.data.bones}

    # Mixamo FBX clips rest in T-pose while Tripo rigs rest in A-pose with the palms turned differently.
    # Each arm-chain bone's rest is aligned onto the source rest by direction AND twist (palm normal as the
    # second axis); a direction-only swing leaves the palm roll behind (~75 deg on Tripo rigs) and every
    # clip then lands with flipped palms and clawed fingers.
    from mathutils import Matrix

    rest_swing = {}
    palms = {
        side: (_palm_normal(src_arm, src_prefix, side), _palm_normal(dst_arm, dst_prefix, side))
        for side in ("Left", "Right")
    }
    for bn in _arm_chain_bones(dst_arm, dst_prefix):
        sbn = src_name_for(bn)
        if sbn not in src_arm.data.bones:
            continue
        sb = src_arm.data.bones[sbn]
        db = dst_arm.data.bones[bn]
        src_dir = src_arm.matrix_world.to_3x3() @ (sb.tail_local - sb.head_local)
        dst_dir = dst_arm.matrix_world.to_3x3() @ (db.tail_local - db.head_local)
        side = "Left" if bn[len(dst_prefix) :].startswith("Left") else "Right"
        ps, pd = palms[side]
        # Pronation lives in the forearm: the upper arm keeps a direction-only swing (shoulder roll
        # unchanged), the forearm, hand and fingers also take the palm twist.
        if ps is None or pd is None or bn == f"{dst_prefix}{side}Arm":
            rest_swing[bn] = dst_dir.normalized().rotation_difference(src_dir.normalized())
            continue
        r = rest_alignment(np.array(src_dir), np.array(ps), np.array(dst_dir), np.array(pd))
        rest_swing[bn] = Matrix(r.tolist()).to_quaternion().normalized()

    dst_hips = f"{dst_prefix}Hips"
    src_hips = f"{src_prefix}Hips"
    src_hips_rest_pos = src_arm.matrix_world @ src_arm.data.bones[src_hips].head_local
    dst_hips_rest_pos = dst_arm.matrix_world @ dst_arm.data.bones[dst_hips].head_local
    hip_scale = dst_hips_rest_pos.z / max(src_hips_rest_pos.z, 1e-4)

    if dst_arm.animation_data is None:
        dst_arm.animation_data_create()
    dst_action = bpy.data.actions.new(name=clip_name)
    dst_arm.animation_data.action = dst_action

    bones_ordered = _topo_bone_order(dst_arm)
    matched_bones = [bn for bn in bones_ordered if src_name_for(bn) in src_arm.pose.bones]
    for bn in matched_bones:
        dst_arm.pose.bones[bn].rotation_mode = "QUATERNION"

    scene.frame_set(f_start)
    bpy.context.view_layer.update()
    src_hips_f0 = src_arm.matrix_world @ src_arm.pose.bones[src_hips].matrix.translation

    frames: list[tuple[dict, Vector]] = []
    for f in range(f_start, f_end + 1):
        scene.frame_set(f)
        bpy.context.view_layer.update()

        dst_pose_world_rot = {}
        for bn in matched_bones:
            sbn = src_name_for(bn)
            src_cur_w = (src_world_q @ src_arm.pose.bones[sbn].matrix.to_quaternion()).normalized()
            delta_w = src_cur_w @ src_rest_world[sbn].inverted()
            swing = rest_swing.get(bn, Quaternion())
            dst_pose_world_rot[bn] = (delta_w @ swing @ dst_rest_world[bn]).normalized()

        src_hip_pos = src_arm.matrix_world @ src_arm.pose.bones[src_hips].matrix.translation
        world_disp = (src_hip_pos - src_hips_rest_pos) * hip_scale
        if lock_xy_root:
            f0_disp = (src_hips_f0 - src_hips_rest_pos) * hip_scale
            world_disp.x = (world_disp.x - f0_disp.x) * 0.35
            world_disp.y = (world_disp.y - f0_disp.y) * 0.35
        frames.append((dst_pose_world_rot, world_disp))

    neck_bones = [
        bn
        for bn in bones_ordered
        if bn[len(dst_prefix) :] in NECK_STRAIGHTEN_BONES
        and bn in matched_bones
        and dst_arm.data.bones[bn].parent is not None
        and dst_arm.data.bones[bn].parent.name in matched_bones
    ]
    neck_parents = {bn: dst_arm.data.bones[bn].parent.name for bn in neck_bones}

    def as_np(q) -> np.ndarray:
        return np.array([q.w, q.x, q.y, q.z])

    def pose_frame(world_rot: dict, world_disp, push: dict[str, tuple], neck: float = 0.0) -> None:
        world_rot = dict(world_rot)
        if neck > 0.0 and neck_bones:
            names = neck_bones + [p for p in neck_parents.values() if p not in neck_bones]
            moved = straightened(
                {bn: as_np(world_rot[bn]) for bn in names},
                {bn: as_np(dst_rest_world[bn]) for bn in names},
                neck_parents,
                neck_bones,
                neck,
            )
            world_rot.update({bn: Quaternion(tuple(q)).normalized() for bn, q in moved.items()})
        for side, spec in push.items():
            angle, way_out = spec[0], spec[1]
            fore = spec[2] if len(spec) > 2 else 0.0
            if angle > 0.0:
                world_rot[f"{dst_prefix}{side}Arm"] = _pushed_arm(world_rot, dst_prefix, side, angle, way_out)
            if fore > 0.0 and f"{dst_prefix}{side}ForeArm" in world_rot:
                world_rot[f"{dst_prefix}{side}ForeArm"] = _pushed_arm(
                    world_rot, dst_prefix, side, fore, way_out, bone="ForeArm"
                )
        dst_arm_inv_q = dst_world_q.inverted()
        for bn in matched_bones:
            pb = dst_arm.pose.bones[bn]
            target_arm_q = (dst_arm_inv_q @ world_rot[bn]).normalized()
            b_data = dst_arm.data.bones[bn]
            if b_data.parent and b_data.parent.name in world_rot:
                parent_arm_q = (dst_arm_inv_q @ world_rot[b_data.parent.name]).normalized()
                parent_rest_arm_q = b_data.parent.matrix_local.to_quaternion().normalized()
                rest_rel_q = parent_rest_arm_q.inverted() @ dst_rest_local[bn]
                cur_rel_q = parent_arm_q.inverted() @ target_arm_q
                local_pose_q = (rest_rel_q.inverted() @ cur_rel_q).normalized()
            else:
                local_pose_q = (dst_rest_local[bn].inverted() @ target_arm_q).normalized()
            if pb.rotation_quaternion.dot(local_pose_q) < 0.0:
                local_pose_q = -local_pose_q
            pb.rotation_quaternion = local_pose_q
            if bn == dst_hips:
                hip_local_mat_inv = (dst_arm.matrix_world.to_3x3() @ b_data.matrix_local.to_3x3()).inverted()
                pb.location = hip_local_mat_inv @ world_disp
        bpy.context.view_layer.update()

    sides = ("Left", "Right")
    still = {side: (0.0, Vector((0.0, 0.0, 1.0))) for side in sides}
    angles = {side: [0.0] * len(frames) for side in sides}
    fores = {side: [0.0] * len(frames) for side in sides}
    ways = {side: [Vector((0.0, 0.0, 1.0))] * len(frames) for side in sides}
    necks = [0.0] * len(frames)
    dst_arm.animation_data.use_nla = False
    head_probe = probe is not None and len(probe.keep.get("Head", ())) > 0 and bool(neck_bones)
    def arm_spec(i: int) -> dict[str, tuple]:
        return {side: (angles[side][i], ways[side][i], fores[side][i]) for side in sides}

    def neck_pass() -> int:
        """Raise each frame's neck straightening until the head clears with the arms as pushed so far."""
        stuck = 0
        raw = list(necks)
        for i, (world_rot, world_disp) in enumerate(frames):
            pose_frame(world_rot, world_disp, arm_spec(i), necks[i])
            if probe.read()[0]["Head"] <= CLEARANCE_TARGET:
                continue
            nlo, nhi = necks[i], 1.0
            while nhi - nlo > NECK_STRAIGHTEN_STEP:
                nmid = 0.5 * (nlo + nhi)
                pose_frame(world_rot, world_disp, arm_spec(i), nmid)
                if probe.read()[0]["Head"] > CLEARANCE_TARGET:
                    nlo = nmid
                else:
                    nhi = nmid
            raw[i] = nhi
            if nhi >= 1.0:
                pose_frame(world_rot, world_disp, arm_spec(i), 1.0)
                stuck += probe.read()[0]["Head"] > CLEARANCE_TARGET
        necks[:] = smooth_peaks(raw, 4, 2)
        return stuck

    def arm_pass() -> None:
        """Open each upper arm (then elbow) until it clears the torso, with the neck as straightened."""
        for i, (world_rot, world_disp) in enumerate(frames):
            pose_frame(world_rot, world_disp, still, necks[i])
            shares, outs = probe.read()
            lo = {side: 0.0 for side in sides}
            hi = {
                side: PUSH_MAX_DEG if shares[side] > CLEARANCE_TARGET and outs[side] is not None else 0.0
                for side in sides
            }
            way = {side: Vector(outs[side]) if outs[side] is not None else still[side][1] for side in sides}
            while any(hi[side] - lo[side] > PUSH_STEP_DEG for side in sides):
                mid = {side: 0.5 * (lo[side] + hi[side]) for side in sides}
                pose_frame(world_rot, world_disp, {side: (mid[side], way[side]) for side in sides}, necks[i])
                shares = probe.read()[0]
                for side in sides:
                    if hi[side] - lo[side] > PUSH_STEP_DEG:
                        if shares[side] > CLEARANCE_TARGET:
                            lo[side] = mid[side]
                        else:
                            hi[side] = mid[side]
            # A broad torso can still swallow the forearm with the upper arm at its limit; open the elbow too.
            pose_frame(world_rot, world_disp, {side: (hi[side], way[side]) for side in sides}, necks[i])
            shares = probe.read()[0]
            flo = {side: 0.0 for side in sides}
            fhi = {
                side: FOREARM_PUSH_MAX_DEG if hi[side] >= PUSH_MAX_DEG - PUSH_STEP_DEG and shares[side] > CLEARANCE_TARGET else 0.0
                for side in sides
            }
            while any(fhi[side] - flo[side] > PUSH_STEP_DEG for side in sides):
                fmid = {side: 0.5 * (flo[side] + fhi[side]) for side in sides}
                pose_frame(world_rot, world_disp, {side: (hi[side], way[side], fmid[side]) for side in sides}, necks[i])
                shares = probe.read()[0]
                for side in sides:
                    if fhi[side] - flo[side] > PUSH_STEP_DEG:
                        if shares[side] > CLEARANCE_TARGET:
                            flo[side] = fmid[side]
                        else:
                            fhi[side] = fmid[side]
            for side in sides:
                angles[side][i] = hi[side]
                fores[side][i] = fhi[side]
                ways[side][i] = way[side]
        for side in sides:
            ways[side] = _smooth_ways(ways[side], angles[side], 4)
            angles[side] = smooth_peaks(angles[side], 4, 2)
            fores[side] = smooth_peaks(fores[side], 4, 2)

    if probe is not None:
        stuck = 0
        # Arm flesh carries some of the neck and trap skin, so an opened arm can lift it back around the head:
        # straighten the neck and open the arms in turn, ending on the neck (the arms have room to spare).
        for _ in range(NECK_ARM_ROUNDS if head_probe else 1):
            if head_probe:
                stuck = neck_pass()
            arm_pass()
        if head_probe:
            stuck = neck_pass()
        print(
            f"Clearance '{clip_name}': max arm push L={max(angles['Left']):.0f} R={max(angles['Right']):.0f} deg, "
            f"elbow L={max(fores['Left']):.0f} R={max(fores['Right']):.0f} deg, "
            f"neck straightened {max(necks):.2f} of the way to rest"
            + (f", head still in at rest relation on {stuck} frames" if stuck else "")
        )

    keyed_worst = {"all": (0.0, 0), "Head": (0.0, 0)}
    for i, (world_rot, world_disp) in enumerate(frames):
        out_f = i + 1
        pose_frame(world_rot, world_disp, arm_spec(i), necks[i])
        if probe is not None:
            shares = probe.read()[0]
            for group in keyed_worst:
                if shares.get(group, 0.0) > keyed_worst[group][0]:
                    keyed_worst[group] = (shares[group], out_f)
        for bn in matched_bones:
            pb = dst_arm.pose.bones[bn]
            pb.keyframe_insert(data_path="rotation_quaternion", frame=out_f)
            if bn == dst_hips:
                pb.keyframe_insert(data_path="location", frame=out_f)

    dst_arm.animation_data.use_nla = True
    track = dst_arm.animation_data.nla_tracks.new()
    track.name = clip_name
    track.strips.new(clip_name, 1, dst_action)
    dst_arm.animation_data.action = None

    for o in new_objs:
        bpy.data.objects.remove(o, do_unlink=True)
    for a in list(bpy.data.actions):
        if a not in before_actions and a != dst_action:
            bpy.data.actions.remove(a, do_unlink=True)

    print(f"Retargeted clip '{clip_name}' from {fbx_path.name}: frames {f_start}..{f_end} ({len(matched_bones)} bones)")
    if probe is not None:
        print(
            f"Keyed '{clip_name}': worst arms inside {keyed_worst['all'][0]:.4f} at frame {keyed_worst['all'][1]}, "
            f"head {keyed_worst['Head'][0]:.4f} at frame {keyed_worst['Head'][1]}"
        )
    return dst_action


def prep_character(
    name: str,
    src_glb: Path,
    out_glb: Path,
    target_height: float,
    target_tris: int,
    clips: list[tuple[str, Path]] | None = None,
    facing: str = "+x",
    tex_dir: Path | None = None,
    tex_prefix: str | None = None,
    tex_max_dim: int = 0,
    cavity_map: bool = False,
    lock_xy_root: bool = True,
    clearance_push: bool = True,
    verify_clearance: bool = True,
    max_limb_share: float = measure_limb_clearance.MAX_SHARE,
    jpeg_quality: int = 88,
) -> None:
    """Prepare a rigged humanoid GLB: clean helpers, weld+decimate+normal transfer, normalize, retarget, verify."""
    import bpy

    print(f"\n=== PREP CHARACTER: {name} ===")
    _clear_scene()
    _import_model(src_glb)

    # Strip stray Icosphere helper objects Tripo adds for bone visualization; keep real small gear meshes.
    for o in list(bpy.data.objects):
        if o.type == "MESH" and "icosphere" in o.name.lower():
            bpy.data.objects.remove(o, do_unlink=True)

    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not arms or not meshes:
        raise RuntimeError(f"Expected armature + mesh in {src_glb}")
    arm = arms[0]
    skinned = [o for o in meshes if any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)]
    mesh_obj = max(skinned or meshes, key=lambda o: len(o.data.polygons))
    arm.name = f"{name}_rig"
    mesh_obj.name = f"{name}_mesh"

    if tex_dir is not None:
        extract_textures(tex_dir, tex_prefix or name, max_dim=tex_max_dim, cavity_map=cavity_map)

    decimate_preserve_uv_and_normals(mesh_obj, target_tris)
    _apply_armature_and_mesh_transform(arm, mesh_obj, rot_z_deg=FACING_TURN_Z[facing], target_height=target_height)

    clip_list = clips or []
    if clip_list:
        bpy.context.scene.render.fps = 30
        probe = measure_limb_clearance.LimbProbe(mesh_obj, arm) if clearance_push else None
        for clip_name, fbx_path in clip_list:
            retarget_mixamo_clip(arm, fbx_path, clip_name, lock_xy_root=lock_xy_root, probe=probe)

    for pb in arm.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    bpy.context.view_layer.update()

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(out_glb),
        export_format="GLB",
        export_tangents=True,
        export_yup=True,
        export_animations=bool(clip_list),
        export_nla_strips=bool(clip_list),
        export_nla_strips_merged_animation_name="",
        export_image_format="JPEG",
        export_image_quality=jpeg_quality,
        export_texcoords=True,
        export_normals=True,
        export_skins=True,
    )
    size_mb = out_glb.stat().st_size / (1024 * 1024)
    print(f"Exported {out_glb} ({size_mb:.2f} MB)")
    if clip_list and verify_clearance:
        if measure_limb_clearance.measure_glb(str(out_glb), max_limb_share) != 0:
            raise RuntimeError(f"{out_glb}: arms sink into the torso, see LIMB lines above")


def prep_prop(
    name: str,
    src_glb: Path,
    out_glb: Path,
    target_max_dim: float,
    target_tris: int,
    pivot_z_frac: float = 0.5,
    tex_dir: Path | None = None,
    tex_prefix: str | None = None,
    tex_max_dim: int = 0,
    cavity_map: bool = False,
    jpeg_quality: int = 88,
) -> None:
    """Prepare a static prop GLB: extract textures, weld+decimate+normal transfer, scale, pivot, export."""
    import bpy

    print(f"\n=== PREP PROP: {name} ===")
    _clear_scene()
    _import_model(src_glb)
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"Expected mesh in {src_glb}")
    mesh_obj = max(meshes, key=lambda o: len(o.data.polygons))
    mesh_obj.name = f"{name}_mesh"

    if tex_dir is not None:
        extract_textures(tex_dir, tex_prefix or name, max_dim=tex_max_dim, cavity_map=cavity_map)
    decimate_preserve_uv_and_normals(mesh_obj, target_tris)

    bmin, bmax = _world_mesh_bounds(mesh_obj)
    dims = bmax - bmin
    max_d = max(dims.x, dims.y, dims.z)
    scale = target_max_dim / max(max_d, 1e-4)
    mesh_obj.scale = (mesh_obj.scale.x * scale, mesh_obj.scale.y * scale, mesh_obj.scale.z * scale)
    bpy.context.view_layer.update()

    bmin2, bmax2 = _world_mesh_bounds(mesh_obj)
    mesh_obj.location.x -= 0.5 * (bmin2.x + bmax2.x)
    mesh_obj.location.y -= 0.5 * (bmin2.y + bmax2.y)
    mesh_obj.location.z -= bmin2.z + (bmax2.z - bmin2.z) * pivot_z_frac
    bpy.context.view_layer.update()

    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    bmin3, bmax3 = _world_mesh_bounds(mesh_obj)
    print(f"Normalized prop {name}: min={tuple(round(v, 3) for v in bmin3)} max={tuple(round(v, 3) for v in bmax3)}")

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(out_glb),
        export_format="GLB",
        export_tangents=True,
        export_yup=True,
        export_animations=False,
        export_image_format="JPEG",
        export_image_quality=jpeg_quality,
        export_texcoords=True,
        export_normals=True,
    )
    size_mb = out_glb.stat().st_size / (1024 * 1024)
    print(f"Exported {out_glb} ({size_mb:.2f} MB)")


def decimate_bake(
    src_glb: Path,
    out_glb: Path,
    target_tris: int,
    tex_size: int = 2048,
    region_page: tuple[int, list[float], str] | None = None,
    jpeg_quality: int = 90,
) -> None:
    """Weld seams, Collapse Decimate, Smart UV Project (optional 2nd high-res region page), Cycles bake."""
    import bpy

    _clear_scene()
    bpy.ops.import_scene.gltf(filepath=str(src_glb))
    sc = bpy.context.scene
    objs = [o for o in sc.objects if o.type == "MESH"]
    if not objs:
        raise RuntimeError(f"Expected mesh in {src_glb}")
    high = max(objs, key=lambda o: len(o.data.polygons))
    bpy.context.view_layer.objects.active = high
    high.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    height = max(high.dimensions)

    low = high.copy()
    low.data = high.data.copy()
    low.name = "decimated"
    sc.collection.objects.link(low)
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = low
    low.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=WELD_DIST)
    bpy.ops.object.mode_set(mode="OBJECT")

    if len(low.data.polygons) > target_tris:
        mod = low.modifiers.new("decimate", "DECIMATE")
        mod.ratio = max(0.002, min(1.0, float(target_tris) / float(len(low.data.polygons))))
        mod.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=mod.name)
    if low.data.has_custom_normals:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    bpy.ops.object.shade_smooth()

    while low.data.uv_layers:
        low.data.uv_layers.remove(low.data.uv_layers[0])
    low.data.uv_layers.new(name="page")
    me = low.data
    tris = len(me.polygons)
    sizes = [tex_size] + ([region_page[0]] if region_page else [])
    page_of = np.zeros(tris, np.int32)
    if region_page:
        zlo, zhi, half, front = region_page[1]
        fwd = np.array(BLENDER_FORWARD[region_page[2]], float)
        side = np.cross(fwd, (0.0, 0.0, 1.0))
        mid = np.empty(tris * 3, np.float32)
        me.polygons.foreach_get("center", mid)
        mid = mid.reshape(-1, 3).astype(float)
        nrm = np.empty(tris * 3, np.float32)
        me.polygons.foreach_get("normal", nrm)
        nrm = nrm.reshape(-1, 3).astype(float)
        lo, hi = np.array(low.bound_box).min(0), np.array(low.bound_box).max(0)
        rel = (mid - (lo + hi) / 2.0) / max(height, 1e-6)
        inside = (rel[:, 2] + 0.5 >= zlo) & (rel[:, 2] + 0.5 <= zhi) & (np.abs(rel @ side) <= half)
        if front:
            inside &= (rel @ fwd > 0.0) & (nrm @ fwd > 0.3)
        page_of[inside] = 1

    for k in range(len(sizes)):
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.ops.object.mode_set(mode="OBJECT")
        me.polygons.foreach_set("select", page_of == k)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=BAKE_MARGIN / sizes[k], margin_method="ADD")
        bpy.ops.object.mode_set(mode="OBJECT")

    me.materials.clear()
    pages = []
    for k, size in enumerate(sizes):
        mat = bpy.data.materials.new(f"baked-{k}")
        if mat.node_tree is None:
            mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes["Principled BSDF"].inputs["Roughness"].default_value = 0.85
        made = {}
        for name, colour in (("colour", True), ("normal", False)):
            img = bpy.data.images.new(f"{name}-{k}", size, size, alpha=True)
            img.generated_color = (0, 0, 0, 0)
            if not colour:
                img.colorspace_settings.name = "Non-Color"
            node = nt.nodes.new("ShaderNodeTexImage")
            node.image = img
            made[name] = (img, node)
        me.materials.append(mat)
        pages.append((nt, made))
    me.polygons.foreach_set("material_index", page_of)

    sc.render.engine = "CYCLES"
    sc.cycles.samples = 4
    sc.render.bake.use_selected_to_active = True
    sc.render.bake.cage_extrusion = BAKE_CAGE * height
    sc.render.bake.max_ray_distance = BAKE_REACH * height
    sc.render.bake.margin = BAKE_MARGIN
    bpy.ops.object.select_all(action="DESELECT")
    high.select_set(True)
    low.select_set(True)
    bpy.context.view_layer.objects.active = low

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for name, kind in (("colour", "DIFFUSE"), ("normal", "NORMAL")):
            for nt, made in pages:
                nt.nodes.active = made[name][1]
            if kind == "DIFFUSE":
                sc.render.bake.use_pass_direct = False
                sc.render.bake.use_pass_indirect = False
                sc.render.bake.use_pass_color = True
            bpy.ops.object.bake(type=kind)
            for k, (nt, made) in enumerate(pages):
                img = made[name][0]
                img.file_format = "JPEG"
                img.filepath_raw = str(tmp_dir / f"{out_glb.stem}-{name}-{k}.jpg")
                img.save(quality=jpeg_quality)
                img.source = "FILE"
                img.reload()
        for nt, made in pages:
            bsdf = nt.nodes["Principled BSDF"]
            nt.links.new(made["colour"][1].outputs["Color"], bsdf.inputs["Base Color"])
            bump = nt.nodes.new("ShaderNodeNormalMap")
            nt.links.new(made["normal"][1].outputs["Color"], bump.inputs["Color"])
            nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

        bpy.ops.object.select_all(action="DESELECT")
        low.select_set(True)
        out_glb.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.export_scene.gltf(
            filepath=str(out_glb),
            export_format="GLB",
            use_selection=True,
            export_image_format="JPEG",
            export_image_quality=jpeg_quality,
            export_tangents=True,
        )
    print(f"DECIMATED {out_glb} triangles={tris} pages={sizes}")


def glb_json(path: Path) -> dict:
    """Read the JSON chunk of a binary glTF."""
    import struct

    data = Path(path).read_bytes()
    if data[:4] != b"glTF":
        raise ValueError(f"{path} is not a binary glTF")
    length = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + length])


def joint_rests(gltf: dict) -> dict[str, tuple[list[float], list[float]]]:
    """Local rest (translation, rotation xyzw) of every skin joint, by node name."""
    nodes = gltf.get("nodes", [])
    out: dict[str, tuple[list[float], list[float]]] = {}
    for skin in gltf.get("skins", []):
        for j in skin["joints"]:
            n = nodes[j]
            out[n.get("name", str(j))] = (list(n.get("translation", [0.0, 0.0, 0.0])), list(n.get("rotation", [0.0, 0.0, 0.0, 1.0])))
    return out


def rest_mismatches(src: dict, lib: dict, pos_tol: float = 1e-4, rot_tol_deg: float = 0.05) -> list[str]:
    """Joints whose local rest differs between a shipped rig and a clip library built for it.

    Engines store clip keys as local bone poses, so a library only plays true on a skeleton
    whose every joint has the same local rest; any drift here shows up as a bent pose in game.
    """
    bad: list[str] = []
    a, b = joint_rests(src), joint_rests(lib)
    for name, (t, r) in a.items():
        if name not in b:
            bad.append(f"{name}: missing from library")
            continue
        t2, r2 = b[name]
        dpos = max(abs(x - y) for x, y in zip(t, t2))
        dot = min(1.0, abs(sum(x * y for x, y in zip(r, r2))))
        drot = math.degrees(2.0 * math.acos(dot))
        if dpos > pos_tol or drot > rot_tol_deg:
            bad.append(f"{name}: pos {dpos:.5f} m, rot {drot:.3f} deg")
    return bad


def prep_anim_library(
    name: str,
    src_glb: Path,
    out_glb: Path,
    clips: list[tuple[str, Path]],
    lock_xy_root: bool = True,
    clearance_push: bool = True,
    verify_clearance: bool = True,
    max_limb_share: float = measure_limb_clearance.MAX_SHARE,
    stub_ratio: float = 0.02,
) -> None:
    """Retarget Mixamo clips onto an already-shipped rigged GLB and export them as a clip library.

    The rig is imported as shipped (no scaling, turning or decimation before retargeting), so every
    clip is keyed against the game's own rest pose and plays on its skeleton unchanged. The body
    is cut to a textureless stub that keeps its skin, so engines still import a skeleton; the
    clearance check runs on a full-body copy first. Fails when any joint's rest drifted.
    """
    import bpy

    print(f"\n=== PREP ANIM LIBRARY: {name} ({len(clips)} clips) ===")
    _clear_scene()
    _import_model(src_glb)
    for o in list(bpy.data.objects):
        if o.type == "MESH" and "icosphere" in o.name.lower():
            bpy.data.objects.remove(o, do_unlink=True)
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    if not arms:
        raise RuntimeError(f"Expected an armature in {src_glb}")
    arm = arms[0]
    skinned = [
        o for o in bpy.data.objects
        if o.type == "MESH" and any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)
    ]
    if not skinned:
        raise RuntimeError(f"Expected a skinned mesh in {src_glb}")
    mesh_obj = max(skinned, key=lambda o: len(o.data.polygons))
    for o in list(bpy.data.objects):
        if o.type == "MESH" and o is not mesh_obj:
            bpy.data.objects.remove(o, do_unlink=True)
    if arm.animation_data is not None:
        arm.animation_data.action = None
        for track in list(arm.animation_data.nla_tracks):
            arm.animation_data.nla_tracks.remove(track)
    for action in list(bpy.data.actions):
        bpy.data.actions.remove(action, do_unlink=True)
    for slot in mesh_obj.material_slots:
        slot.material = None
    mesh_obj.data.materials.clear()

    bpy.context.scene.render.fps = 30
    probe = measure_limb_clearance.LimbProbe(mesh_obj, arm) if clearance_push else None
    for clip_name, fbx_path in clips:
        retarget_mixamo_clip(arm, fbx_path, clip_name, lock_xy_root=lock_xy_root, probe=probe)
    for pb in arm.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    bpy.context.view_layer.update()

    def export(path: Path) -> None:
        bpy.ops.export_scene.gltf(
            filepath=str(path),
            export_format="GLB",
            export_yup=True,
            export_animations=True,
            export_nla_strips=True,
            export_nla_strips_merged_animation_name="",
            export_materials="NONE",
            export_texcoords=False,
            export_normals=True,
            export_skins=True,
        )

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    dec = mesh_obj.modifiers.new("stub", "DECIMATE")
    dec.ratio = stub_ratio
    bpy.context.view_layer.objects.active = mesh_obj
    while mesh_obj.modifiers[0].name != "stub":
        bpy.ops.object.modifier_move_up(modifier="stub")
    bpy.ops.object.modifier_apply(modifier="stub")
    export(out_glb)
    print(f"Exported {out_glb} ({out_glb.stat().st_size / 1024:.0f} KB, stub {len(mesh_obj.data.polygons)} faces)")
    fps = int(round(bpy.context.scene.render.fps / bpy.context.scene.render.fps_base))
    if verify_clearance and measure_limb_clearance.measure_glb(str(out_glb), max_limb_share, fps=fps, body=str(src_glb)) != 0:
        raise RuntimeError(f"{out_glb}: arms or head sink into the body, see LIMB lines above")

    drift = rest_mismatches(glb_json(src_glb), glb_json(out_glb))
    if drift:
        raise RuntimeError(f"{out_glb}: rest pose differs from {src_glb.name}: " + "; ".join(drift[:8]))
    print(f"REST MATCH {out_glb.name}: {len(joint_rests(glb_json(out_glb)))} joints equal {src_glb.name}")


def run_batch(manifest_path: Path, only: set[str] | None = None) -> None:
    """Execute a per-repo JSON manifest describing characters, props, and/or bake targets."""
    manifest = json.loads(manifest_path.read_text())
    base = (manifest_path.parent / manifest.get("root", ".")).resolve()
    anim_dir = Path(manifest["anim_dir"]).expanduser() if "anim_dir" in manifest else base
    default_tex_dir = (base / manifest["tex_dir"]) if "tex_dir" in manifest else None

    def resolve_path(raw: str, parent: Path) -> Path:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else parent / p

    for entry in manifest.get("characters", []):
        key = entry.get("id", entry["name"])
        if only and key not in only and entry["name"] not in only:
            continue
        clips = [(c["name"], resolve_path(c["fbx"], anim_dir)) for c in entry.get("clips", [])]
        tex_dir = resolve_path(entry["tex_dir"], base) if "tex_dir" in entry else default_tex_dir
        prep_character(
            name=entry["name"],
            src_glb=resolve_path(entry["src"], base),
            out_glb=resolve_path(entry["out"], base),
            target_height=float(entry["height"]),
            target_tris=int(entry.get("tris", 0)),
            clips=clips,
            facing=entry.get("facing", "+x"),
            tex_dir=tex_dir,
            tex_prefix=entry.get("tex_prefix", entry["name"]),
            tex_max_dim=int(entry.get("tex_max_dim", 0)),
            cavity_map=bool(entry.get("cavity_map", False)),
            lock_xy_root=bool(entry.get("lock_xy_root", True)),
            clearance_push=bool(entry.get("clearance_push", True)),
            verify_clearance=bool(entry.get("verify_clearance", True)),
            max_limb_share=float(entry.get("max_limb_share", measure_limb_clearance.MAX_SHARE)),
        )

    for entry in manifest.get("props", []):
        key = entry.get("id", entry["name"])
        if only and key not in only and entry["name"] not in only:
            continue
        tex_dir = resolve_path(entry["tex_dir"], base) if "tex_dir" in entry else default_tex_dir
        prep_prop(
            name=entry["name"],
            src_glb=resolve_path(entry["src"], base),
            out_glb=resolve_path(entry["out"], base),
            target_max_dim=float(entry["max_dim"]),
            target_tris=int(entry.get("tris", 0)),
            pivot_z_frac=float(entry.get("pivot_z_frac", 0.5)),
            tex_dir=tex_dir,
            tex_prefix=entry.get("tex_prefix", entry["name"]),
            tex_max_dim=int(entry.get("tex_max_dim", 0)),
            cavity_map=bool(entry.get("cavity_map", False)),
        )

    for entry in manifest.get("anim_libraries", []):
        key = entry.get("id", entry["name"])
        if only and key not in only and entry["name"] not in only:
            continue
        prep_anim_library(
            name=entry["name"],
            src_glb=resolve_path(entry["src"], base),
            out_glb=resolve_path(entry["out"], base),
            clips=[(c["name"], resolve_path(c["fbx"], anim_dir)) for c in entry["clips"]],
            lock_xy_root=bool(entry.get("lock_xy_root", True)),
            clearance_push=bool(entry.get("clearance_push", True)),
            verify_clearance=bool(entry.get("verify_clearance", True)),
            max_limb_share=float(entry.get("max_limb_share", measure_limb_clearance.MAX_SHARE)),
        )

    for entry in manifest.get("bakes", []):
        key = entry.get("id", entry["name"])
        if only and key not in only and entry["name"] not in only:
            continue
        rp = parse_region_page(entry["region_page"]) if entry.get("region_page") else None
        decimate_bake(
            src_glb=resolve_path(entry["src"], base),
            out_glb=resolve_path(entry["out"], base),
            target_tris=int(entry.get("tris", 0)),
            tex_size=int(entry.get("tex_size", 2048)),
            region_page=rp,
        )


def run_self_tests() -> None:
    flat = np.full((32, 32), 0.5, dtype=np.float32)
    assert np.allclose(box_blur_2d(flat, 3), 0.5)

    nrm = np.full((32, 32, 4), 0.5, dtype=np.float32)
    nrm[:, :, 2] = 1.0
    nrm[:, :, 3] = 1.0
    flat_cav = compute_cavity_array(nrm)
    assert np.allclose(flat_cav, 1.0, atol=1e-4)

    nrm_valley = nrm.copy()
    nrm_valley[:, :16, 0] = 0.9
    nrm_valley[:, 16:, 0] = 0.1
    valley_cav = compute_cavity_array(nrm_valley)
    assert valley_cav[:, 15:17].min() < 0.5, valley_cav[:, 15:17].min()

    sp = smooth_peaks([0.0, 0.0, 10.0, 0.0, 0.0], hold=1, blur=1)
    assert sp[2] == 10.0 and sp[1] > 5.0 and sp[3] > 5.0, sp

    def axis_q(axis, deg):
        a = np.asarray(axis, dtype=np.float64) / np.linalg.norm(axis)
        h = math.radians(deg) * 0.5
        return np.concatenate([[math.cos(h)], a * math.sin(h)])

    rest = {"chest": axis_q([0, 0, 1], 10.0), "neck": axis_q([1, 0, 0], 20.0), "head": axis_q([0, 1, 0], 5.0)}
    rest["neck"] = quat_mul(rest["chest"], rest["neck"])
    rest["head"] = quat_mul(rest["neck"], rest["head"])
    parents = {"neck": "chest", "head": "neck"}
    bent = {"chest": axis_q([0, 1, 0], 30.0)}
    bent["neck"] = quat_mul(quat_mul(bent["chest"], quat_mul(quat_inv(rest["chest"]), rest["neck"])), axis_q([1, 0, 0], 40.0))
    bent["head"] = quat_mul(quat_mul(bent["neck"], quat_mul(quat_inv(rest["neck"]), rest["head"])), axis_q([0, 0, 1], -25.0))

    def same(a, b):
        return abs(abs(float(a @ b)) - 1.0) < 1e-9

    kept = straightened(bent, rest, parents, ["neck", "head"], 0.0)
    assert same(kept["neck"], bent["neck"]) and same(kept["head"], bent["head"]), "s=0 must keep the pose"
    full = straightened(bent, rest, parents, ["neck", "head"], 1.0)
    for bn in ("neck", "head"):
        rel = quat_mul(quat_inv(full[parents[bn]] if parents[bn] in full else bent[parents[bn]]), full[bn])
        assert same(rel, quat_mul(quat_inv(rest[parents[bn]]), rest[bn])), f"s=1 must restore {bn}'s rest relation"
    half = straightened(bent, rest, parents, ["neck"], 0.5)
    dev = quat_mul(quat_inv(quat_mul(quat_inv(rest["chest"]), rest["neck"])), quat_mul(quat_inv(bent["chest"]), half["neck"]))
    assert abs(2.0 * math.degrees(math.acos(min(1.0, abs(float(dev[0]))))) - 20.0) < 1e-6, "s=0.5 must halve the bend"

    rng = np.random.default_rng(3)
    for _ in range(20):
        a, b = rng.normal(size=3), rng.normal(size=3)
        q, _r = np.linalg.qr(rng.normal(size=(3, 3)))
        rot = q * np.sign(np.linalg.det(q))
        aligned = rest_alignment(rot @ a, rot @ b, a, b)
        assert np.allclose(aligned, rot, atol=1e-6), "rest_alignment must recover the full rotation incl. twist"
        f = frame_from_axes(a, b)
        assert np.allclose(f.T @ f, np.eye(3), atol=1e-9) and np.isclose(np.linalg.det(f), 1.0)

    import ast

    tree = ast.parse(Path(__file__).read_text())
    defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    missing = sorted(c for c in called if c.startswith("_") and c not in defined)
    assert not missing, f"calls to undefined helpers: {missing}"
    rot = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    pts = np.random.default_rng(5).normal(size=(50, 3))
    m = rigid_fit(pts, pts @ rot.T + np.array([1.0, 2.0, 3.0]))
    assert np.allclose(m[:3, :3], rot, atol=1e-6) and np.allclose(m[:3, 3], [1.0, 2.0, 3.0], atol=1e-6)
    um = rasterize_uv_mask(np.array([[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]]), 10)
    assert um[9, 0] and not um[0, 9] and 40 <= um.sum() <= 60
    img = np.zeros((12, 12, 3))
    img[2:10, 2:10] = 0.5
    img[2, 2:10] = 1.0
    cov = np.zeros((12, 12), bool)
    cov[2:10, 2:10] = True
    healed = heal_island_borders(img, cov, band=1)
    assert np.allclose(healed[2, 4:8], 0.5), "border fringe replaced by interior value"
    edge = np.zeros((6, 6, 3))
    edge[:, 0] = 1.0
    edge[:, 1:] = 0.5
    ecov = np.ones((6, 6), bool)
    assert np.allclose(heal_island_borders(edge, ecov, band=1)[2:4, 0], 0.5), "texture edge is an island border"
    flat = np.full((4, 4, 3), 0.5)
    flat[..., 2] = 1.0
    bump = np.random.default_rng(1).uniform(0.3, 0.7, (4, 4, 3))
    bump[..., 2] = 0.9
    unit = bump * 2 - 1
    unit /= np.linalg.norm(unit, axis=-1, keepdims=True)
    assert np.allclose(rnm_blend(bump, flat), unit * 0.5 + 0.5, atol=1e-6), "flat detail keeps the base"
    assert np.allclose(rnm_blend(flat, bump), unit * 0.5 + 0.5, atol=1e-6), "flat base passes the detail through"
    assert np.allclose(rnm_blend(flat, flat), flat, atol=1e-6), "flat over flat stays flat"
    img = np.zeros((8, 8, 4))
    img[2:6, 2:6] = [0.5, 0.5, 0.5, 1.0]
    assert render_match_passes(render_match(img, img.copy()))
    off = img.copy()
    off[2:6, 2:6, :3] = 0.9
    assert not render_match_passes(render_match(img, off))
    tight = reduction_stats(np.full(1000, 0.001), np.full(1000, 0.001), 1.0)
    assert reduction_passes(tight)
    cut = reduction_stats(np.r_[np.full(950, 0.001), np.full(50, 0.05)], np.full(1000, 0.001), 1.0)
    assert not reduction_passes(cut), "cut-off strands (5% of source far from the reduced surface) must fail"

    px, reg, facing = parse_region_page("1024:0.60,0.78,0.11,1:+x")
    assert px == 1024 and reg == [0.60, 0.78, 0.11, 1.0] and facing == "+x"
    assert parse_clip_arg("idle=foo/Idle.fbx") == ("idle", Path("foo/Idle.fbx"))
    rig = {"nodes": [{"name": "Hips", "translation": [0.0, 1.0, 0.0]}, {"name": "Spine", "rotation": [0.0, 0.0, 0.0, 1.0]}],
           "skins": [{"joints": [0, 1]}]}
    assert rest_mismatches(rig, json.loads(json.dumps(rig))) == []
    bent = json.loads(json.dumps(rig))
    bent["nodes"][1]["rotation"] = [0.0, 0.0, math.sin(math.radians(1.0)), math.cos(math.radians(1.0))]
    assert rest_mismatches(rig, bent) == ["Spine: pos 0.00000 m, rot 2.000 deg"], rest_mismatches(rig, bent)
    bent["skins"][0]["joints"] = [0]
    assert rest_mismatches(rig, bent) == ["Spine: missing from library"]

    print("mesh_prep.py self-tests PASS")


def main(argv: list[str] | None = None) -> int:
    raw = argv if argv is not None else (sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run pure-NumPy unit tests (no Blender required)")
    sub = parser.add_subparsers(dest="cmd")

    p_char = sub.add_parser("prep-character", help="Prep a rigged character GLB with optional Mixamo clips")
    p_char.add_argument("--name", default="character")
    p_char.add_argument("--src", type=Path, required=True)
    p_char.add_argument("--out", type=Path, required=True)
    p_char.add_argument("--height", type=float, required=True)
    p_char.add_argument("--tris", type=int, default=0, help="0 keeps full detail (default)")
    p_char.add_argument("--facing", choices=tuple(FACING_TURN_Z), default="+x")
    p_char.add_argument("--tex-dir", type=Path)
    p_char.add_argument("--tex-prefix")
    p_char.add_argument("--tex-max-dim", type=int, default=0, help="0 keeps source resolution (default)")
    p_char.add_argument("--cavity-map", action="store_true")
    p_char.add_argument("--clip", action="append", default=[], help="Mixamo clip as NAME=PATH.fbx (repeatable)")
    p_char.add_argument("--free-xy-root", action="store_true", help="Keep full XY root translation instead of dampening")
    p_char.add_argument("--no-clearance-push", action="store_true")
    p_char.add_argument("--no-verify-clearance", action="store_true")
    p_char.add_argument("--max-limb-share", type=float, default=measure_limb_clearance.MAX_SHARE)

    p_prop = sub.add_parser("prep-prop", help="Prep a static prop GLB")
    p_prop.add_argument("--name", default="prop")
    p_prop.add_argument("--src", type=Path, required=True)
    p_prop.add_argument("--out", type=Path, required=True)
    p_prop.add_argument("--max-dim", type=float, required=True)
    p_prop.add_argument("--tris", type=int, default=0, help="0 keeps full detail (default)")
    p_prop.add_argument("--pivot-z-frac", type=float, default=0.5)
    p_prop.add_argument("--tex-dir", type=Path)
    p_prop.add_argument("--tex-prefix")
    p_prop.add_argument("--tex-max-dim", type=int, default=0, help="0 keeps source resolution (default)")
    p_prop.add_argument("--cavity-map", action="store_true")

    p_bake = sub.add_parser("decimate-bake", help="Weld, decimate, Smart-UV, and Cycles-bake colour+normal from high-poly")
    p_bake.add_argument("--src", type=Path, required=True)
    p_bake.add_argument("--out", type=Path, required=True)
    p_bake.add_argument("--tris", type=int, required=True)
    p_bake.add_argument("--tex-size", type=int, default=2048)
    p_bake.add_argument("--region-page", help="Optional 2nd UV page as PX:zlo,zhi,half,front:facing")

    p_br = sub.add_parser("bake-reduce", help="Smallest budget whose low mesh + baked normal renders like the sculpt")
    p_br.add_argument("--src", type=Path, required=True)
    p_br.add_argument("--out", type=Path, required=True)
    p_br.add_argument("--tex-dir", type=Path)
    p_br.add_argument("--tex-prefix")
    p_br.add_argument("--report-dir", type=Path)

    p_bd = sub.add_parser("bake-detail", help="Bake a high-detail sculpt's normal+cavity onto a rigged low body")
    p_bd.add_argument("--low", type=Path, required=True)
    p_bd.add_argument("--high", type=Path, required=True)
    p_bd.add_argument("--out-prefix", type=Path, required=True)
    p_bd.add_argument("--size", type=int, default=4096)
    p_bd.add_argument("--exclude-bones", default="", help="Comma list of bone name fragments to keep flat (e.g. Hand)")

    p_lib = sub.add_parser("anim-library", help="Retarget Mixamo clips onto a shipped rig and export a clip-library GLB")
    p_lib.add_argument("--name", default="clips")
    p_lib.add_argument("--src", type=Path, required=True)
    p_lib.add_argument("--out", type=Path, required=True)
    p_lib.add_argument("--clip", action="append", default=[], help="Mixamo clip as NAME=PATH.fbx (repeatable)")
    p_lib.add_argument("--free-xy-root", action="store_true", help="Keep full XY root translation instead of dampening")
    p_lib.add_argument("--no-clearance-push", action="store_true")
    p_lib.add_argument("--no-verify-clearance", action="store_true")

    p_batch = sub.add_parser("batch", help="Run a per-repo JSON prep manifest")
    p_batch.add_argument("manifest", type=Path)
    p_batch.add_argument("targets", nargs="*", help="Optional asset ids/names to run (default: all)")

    args = parser.parse_args(raw)
    if args.test:
        run_self_tests()
        return 0
    if args.cmd == "prep-character":
        prep_character(
            name=args.name,
            src_glb=args.src,
            out_glb=args.out,
            target_height=args.height,
            target_tris=args.tris,
            clips=[parse_clip_arg(c) for c in args.clip],
            facing=args.facing,
            tex_dir=args.tex_dir,
            tex_prefix=args.tex_prefix,
            tex_max_dim=args.tex_max_dim,
            cavity_map=args.cavity_map,
            lock_xy_root=not args.free_xy_root,
            clearance_push=not args.no_clearance_push,
            verify_clearance=not args.no_verify_clearance,
            max_limb_share=args.max_limb_share,
        )
        return 0
    if args.cmd == "prep-prop":
        prep_prop(
            name=args.name,
            src_glb=args.src,
            out_glb=args.out,
            target_max_dim=args.max_dim,
            target_tris=args.tris,
            pivot_z_frac=args.pivot_z_frac,
            tex_dir=args.tex_dir,
            tex_prefix=args.tex_prefix,
            tex_max_dim=args.tex_max_dim,
            cavity_map=args.cavity_map,
        )
        return 0
    if args.cmd == "decimate-bake":
        decimate_bake(
            src_glb=args.src,
            out_glb=args.out,
            target_tris=args.tris,
            tex_size=args.tex_size,
            region_page=parse_region_page(args.region_page) if args.region_page else None,
        )
        return 0
    if args.cmd == "bake-reduce":
        bake_reduce_file(args.src, args.out, args.tex_dir, args.report_dir, args.tex_prefix)
        return 0
    if args.cmd == "bake-detail":
        bake_detail_file(args.low, args.high, args.out_prefix, args.size,
                         tuple(b for b in args.exclude_bones.split(",") if b))
        return 0
    if args.cmd == "anim-library":
        prep_anim_library(
            name=args.name,
            src_glb=args.src,
            out_glb=args.out,
            clips=[parse_clip_arg(c) for c in args.clip],
            lock_xy_root=not args.free_xy_root,
            clearance_push=not args.no_clearance_push,
            verify_clearance=not args.no_verify_clearance,
        )
        return 0
    if args.cmd == "batch":
        run_batch(args.manifest, only=set(args.targets) if args.targets else None)
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
