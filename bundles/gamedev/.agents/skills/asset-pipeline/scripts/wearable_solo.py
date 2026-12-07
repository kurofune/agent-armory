#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Solo game-ready wearable from a high-poly generator master: reduce to a budget, bake high, ship at budget.

Ladder rung 3 of the Solo-Before-Assembly gate. For each part:
  1. import the master (all meshes joined), optionally turn its long axis onto +Z (sleeves, cuffs, bands),
     centre it horizontally with its bottom at z = 0;
  2. weld (0.01 mm) and collapse-decimate a copy to the triangle budget, transfer the master's smooth
     normals, and lay fresh Smart-UV islands on it (the master's fragmented UVs do not survive a 1000x cut);
  3. Cycles-bake from the master: albedo and ORM (emission of the master's own textures, no lighting),
     tangent normal (geometry + the master's normal map); with `ao`, ambient occlusion of the master's
     own geometry into the ORM's red channel (generators ship that channel blank, and a fibrous part
     without occlusion between its strands reads flat); derive cavity from the baked normal (+ AO);
  4. ship normal + cavity at `max_map` and albedo + ORM one power of two below (`lowpoly-fidelity.md`);
  5. measure the reduction guard (two-way surface distance p95/p99 as shares of the bbox diagonal) and the
     render match (silhouette IoU, luminance error) of master vs low + baked maps under the same lights,
     and write a before/after board (rows: master relief, low relief, relief diff x4, master textured,
     low textured) plus a JSON report.

The GLB carries no materials or images (engines bind shared materials by data).

Budgets come from a repo budget table (`--budgets budgets.json --class wearable.limb`; schema
{"classes": {name: {"tris", "max_map"}}}) or explicit `--tris/--max-map`.

Pure numpy self-tests:  uv run wearable_solo.py --test
One part (Blender 5.x): Blender --background --python-exit-code 1 --python wearable_solo.py -- solo \\
                          --src master.glb --out part.glb --tex-dir tex/ --prefix part \\
                          (--budgets budgets.json --class wearable.limb | --tris 800 --max-map 2048) \\
                          [--orient long-z] [--report-dir boards/]
A recipe:               Blender ... --python wearable_solo.py -- batch recipe.json [--only name ...]
                          recipe: {"budgets": path, "out_dir": dir, "tex_dir": dir, "report_dir": dir,
                                   "parts": [{"name", "src", "class", "tris"?, "orient"?,
                                              "ao"?: {"distance_share": 0.03, "samples": 32}}]}
                          (`ao.distance_share`: how far an occluder counts, as a share of the bbox diagonal)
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


# --- Pure numpy core ---------------------------------------------------------------------------------

def map_sizes(max_map: int) -> dict[str, int]:
    """Normal + cavity at the class ceiling, albedo + ORM one power of two below (never under 64)."""
    if max_map < 64 or max_map & (max_map - 1):
        raise ValueError(f"max_map must be a power of two >= 64, got {max_map}")
    low = max(max_map // 2, 64)
    return {"normal": max_map, "cavity": max_map, "albedo": low, "orm": low}


def class_budget(budgets: dict, cls: str, tris: int | None = None) -> dict:
    """Triangle and map budget of a class; an explicit `tris` (a justified per-asset override) wins."""
    c = budgets["classes"][cls]
    return {"class": cls, "tris": int(tris if tris else c["tris"]), "max_map": int(c["max_map"]),
            "override": bool(tris and tris != c["tris"])}


def long_axis_to_z(pts: np.ndarray) -> np.ndarray:
    """Rotation (3x3) turning the point cloud's principal axis onto +Z (sign kept toward +Z)."""
    c = pts - pts.mean(0)
    _, _, vt = np.linalg.svd(c[:: max(1, len(c) // 20000)], full_matrices=False)
    a = vt[0] / np.linalg.norm(vt[0])
    if a[2] < 0:
        a = -a
    z = np.array([0.0, 0.0, 1.0])
    v = np.cross(a, z)
    s, cth = float(np.linalg.norm(v)), float(a @ z)
    if s < 1e-9:
        return np.eye(3)
    k = v / s
    kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + s * kx + (1 - cth) * (kx @ kx)


def seat_bottom(pts: np.ndarray) -> np.ndarray:
    """Translation that centres x/y on the bbox and puts the lowest point at z = 0."""
    return -np.array([0.5 * (pts[:, 0].min() + pts[:, 0].max()), 0.5 * (pts[:, 1].min() + pts[:, 1].max()), pts[:, 2].min()])


def ao_settings(ao, diag: float) -> dict | None:
    """A part's AO bake settings: None when off, else the occluder distance in metres and the sample count."""
    if not ao:
        return None
    cfg = ao if isinstance(ao, dict) else {}
    return {"distance": float(cfg.get("distance_share", 0.03)) * diag, "samples": int(cfg.get("samples", 32))}


def occlusion_into_orm(orm: np.ndarray, ao: np.ndarray) -> np.ndarray:
    """ORM with the baked occlusion as its red channel (glTF order: occlusion, roughness, metallic)."""
    out = orm.copy()
    out[..., 0] = np.clip(ao if ao.ndim == 2 else ao[..., 0], 0.0, 1.0)
    return out


def verdict(stats: dict, match: dict, p95_max: float, p99_max: float, iou_min: float, lum_p95_max: float) -> dict:
    guard = stats["p95"] <= p95_max and stats["p99"] <= p99_max
    look = match["iou"] >= iou_min and match["lum_p95"] <= lum_p95_max
    return {"guard": "PASS" if guard else "FAIL", "render": "PASS" if look else "FAIL"}


def _self_test() -> int:
    assert map_sizes(2048) == {"normal": 2048, "cavity": 2048, "albedo": 1024, "orm": 1024}
    assert map_sizes(64)["albedo"] == 64
    try:
        map_sizes(1000)
        raise AssertionError("non power of two accepted")
    except ValueError:
        pass
    b = {"classes": {"wearable.limb": {"tris": 800, "max_map": 2048}}}
    assert class_budget(b, "wearable.limb") == {"class": "wearable.limb", "tris": 800, "max_map": 2048, "override": False}
    assert class_budget(b, "wearable.limb", 1200)["override"] is True
    rng = np.random.default_rng(1)
    rod = np.c_[rng.normal(0, 0.02, 3000), rng.normal(0, 0.02, 3000), rng.uniform(-0.5, 0.5, 3000)]
    tilt = np.array([[1, 0, 0], [0, math.cos(0.7), -math.sin(0.7)], [0, math.sin(0.7), math.cos(0.7)]])
    r = long_axis_to_z(rod @ tilt.T)
    turned = (rod @ tilt.T) @ r.T
    assert np.std(turned[:, 2]) > 5 * np.std(turned[:, 0]), np.std(turned, 0)
    assert np.allclose(r @ r.T, np.eye(3), atol=1e-9)
    t = seat_bottom(np.array([[1.0, 2.0, 3.0], [3.0, 4.0, 5.0]]))
    assert np.allclose(t, [-2.0, -3.0, -3.0])
    v = verdict({"p95": 0.001, "p99": 0.003}, {"iou": 0.99, "lum_p95": 0.05}, 0.002, 0.004, 0.985, 0.1)
    assert v == {"guard": "PASS", "render": "PASS"}
    assert verdict({"p95": 0.01, "p99": 0.003}, {"iou": 0.9, "lum_p95": 0.05}, 0.002, 0.004, 0.985, 0.1)["render"] == "FAIL"
    assert ao_settings(None, 2.0) is None and ao_settings(False, 2.0) is None
    assert ao_settings(True, 2.0) == {"distance": 0.06, "samples": 32}
    assert ao_settings({"distance_share": 0.1, "samples": 8}, 2.0) == {"distance": 0.2, "samples": 8}
    orm = np.ones((2, 2, 4), np.float32)
    mixed = occlusion_into_orm(orm, np.array([[0.25, 0.5], [0.75, 1.5]], np.float32))
    assert np.allclose(mixed[..., 0], [[0.25, 0.5], [0.75, 1.0]]) and np.allclose(mixed[..., 1:], 1.0)
    assert np.allclose(orm, 1.0)
    print("WEARABLE_SOLO TEST PASS")
    return 0


# --- Blender side ------------------------------------------------------------------------------------

def _tex_nodes(mat) -> dict:
    """The master material's Color / ORM / Normal image nodes, found by what they feed."""
    found = {}
    if mat is None or mat.node_tree is None:
        return found
    for node in mat.node_tree.nodes:
        if node.type != "TEX_IMAGE" or node.image is None:
            continue
        targets = " ".join(f"{l.to_node.type}.{l.to_socket.name}".lower() for o in node.outputs for l in o.links)
        name = node.image.name.lower()
        if "normal_map" in targets or "normal" in name:
            found["normal"] = node
        elif "base color" in targets or "color" in name.split("_")[0]:
            found["albedo"] = node
        elif "metallic" in targets or "roughness" in targets or "orm" in name or "separate" in targets:
            found["orm"] = node
    return found


def _bake_emit(high, low, src_key: str, size: int, colour: bool, ray: tuple[float, float]):
    """Bake the master's own `src_key` texture (albedo or orm) onto the low mesh via emission, unlit."""
    import bpy

    sc = bpy.context.scene
    saved = []
    for slot in high.material_slots:
        mat = slot.material
        nodes = _tex_nodes(mat)
        nt = mat.node_tree
        out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
        prev = [(l.from_socket) for l in out.inputs["Surface"].links]
        em = nt.nodes.new("ShaderNodeEmission")
        if src_key in nodes:
            nt.links.new(nodes[src_key].outputs["Color"], em.inputs["Color"])
        else:
            em.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0) if src_key == "orm" else (0.5, 0.5, 0.5, 1.0)
        nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
        saved.append((nt, out, prev, em))
    img = bpy.data.images.new(f"{low.name}_{src_key}", size, size, alpha=False)
    if not colour:
        img.colorspace_settings.name = "Non-Color"
    _target(low, img)
    bk = sc.render.bake
    bk.use_selected_to_active, bk.use_cage = True, False
    bk.cage_extrusion, bk.max_ray_distance = ray
    bk.margin = 16
    bpy.ops.object.select_all(action="DESELECT")
    high.select_set(True)
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    bpy.ops.object.bake(type="EMIT")
    _untarget(low)
    for nt, out, prev, em in saved:
        nt.nodes.remove(em)
        for s in prev:
            nt.links.new(s, out.inputs["Surface"])
    return img


def _target(low, img) -> None:
    for slot in low.material_slots:
        nt = slot.material.node_tree
        node = nt.nodes.new("ShaderNodeTexImage")
        node.name = "_bake_target"
        node.image = img
        nt.nodes.active = node


def _untarget(low) -> None:
    for slot in low.material_slots:
        n = slot.material.node_tree.nodes.get("_bake_target")
        if n is not None:
            slot.material.node_tree.nodes.remove(n)


def _bake_normal(high, low, size: int, ray: tuple[float, float]):
    import bpy

    sc = bpy.context.scene
    img = bpy.data.images.new(f"{low.name}_normal", size, size, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    _target(low, img)
    bk = sc.render.bake
    bk.use_selected_to_active, bk.use_cage = True, False
    bk.cage_extrusion, bk.max_ray_distance = ray
    bk.normal_space = "TANGENT"
    bk.margin = 16
    bpy.ops.object.select_all(action="DESELECT")
    high.select_set(True)
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    bpy.ops.object.bake(type="NORMAL")
    _untarget(low)
    return img


def _bake_ao(high, low, size: int, ray: tuple[float, float], distance: float, samples: int):
    """Ambient occlusion of the master's geometry (occluders within `distance`), projected onto the low mesh."""
    import bpy

    sc = bpy.context.scene
    img = bpy.data.images.new(f"{low.name}_ao", size, size, alpha=False)
    img.colorspace_settings.name = "Non-Color"
    _target(low, img)
    if sc.world is None:
        sc.world = bpy.data.worlds.new("_ao_world")
    saved = (sc.cycles.samples, sc.world.light_settings.distance)
    sc.cycles.samples, sc.world.light_settings.distance = samples, distance
    bk = sc.render.bake
    bk.use_selected_to_active, bk.use_cage = True, False
    bk.cage_extrusion, bk.max_ray_distance = ray
    bk.margin = 16
    bpy.ops.object.select_all(action="DESELECT")
    high.select_set(True)
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    bpy.ops.object.bake(type="AO")
    sc.cycles.samples, sc.world.light_settings.distance = saved
    _untarget(low)
    return img


def _save(img, path: Path, size: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if size and img.size[0] != size:
        img.scale(size, size)
    img.filepath_raw = str(path)
    img.file_format = "PNG"
    img.save()


def _textured_material(name: str, albedo, normal, orm=None):
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.inputs["Roughness"].default_value = 0.7
    if albedo is not None:
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = albedo
        nt.links.new(t.outputs["Color"], bsdf.inputs["Base Color"])
    if normal is not None:
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = normal
        if t.image.colorspace_settings.name != "Non-Color":
            t.image.colorspace_settings.name = "Non-Color"
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(t.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def _cuda_metal() -> None:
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


def solo(src: Path, out_glb: Path, tex_dir: Path, prefix: str, tris: int, max_map: int, orient: str = "none",
         report_dir: Path | None = None, meta: dict | None = None, transfer_normals: bool = False,
         ao=None) -> dict:
    import bmesh
    import bpy
    from mathutils import Matrix

    import mesh_prep as mp

    mp._clear_scene()
    mp._import_model(src)
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and "icosphere" not in o.name.lower()]
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    high = bpy.context.view_layer.objects.active
    high.parent = None
    for o in [o for o in bpy.data.objects if o is not high]:
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    co = np.empty(len(high.data.vertices) * 3)
    high.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    m = np.eye(4)
    if orient == "long-z":
        m[:3, :3] = long_axis_to_z(co)
    co2 = co @ m[:3, :3].T
    m[:3, 3] = seat_bottom(co2)
    high.matrix_world = Matrix(m.tolist()) @ high.matrix_world
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    src_tris = sum(max(len(p.vertices) - 2, 1) for p in high.data.polygons)

    low = high.copy()
    low.data = high.data.copy()
    low.name = prefix
    bpy.context.collection.objects.link(low)
    bm = bmesh.new()
    bm.from_mesh(low.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=mp.WELD_DIST)
    bm.to_mesh(low.data)
    bm.free()
    bpy.ops.object.select_all(action="DESELECT")
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    cur = len(low.data.polygons)
    if cur > tris:
        dec = low.modifiers.new("decimate", "DECIMATE")
        dec.decimate_type = "COLLAPSE"
        dec.ratio = max(1e-4, min(1.0, float(tris) / float(cur)))
        dec.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=dec.name)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.quads_convert_to_tris()
    bpy.ops.object.mode_set(mode="OBJECT")
    if low.data.has_custom_normals:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    low.data.polygons.foreach_set("use_smooth", [True] * len(low.data.polygons))
    if transfer_normals:
        dt = low.modifiers.new("HighNormals", "DATA_TRANSFER")
        dt.object = high
        dt.use_loop_data = True
        dt.data_types_loops = {"CUSTOM_NORMAL"}
        dt.loop_mapping = "POLYINTERP_NEAREST"
        bpy.ops.object.modifier_apply(modifier=dt.name)
    while low.data.uv_layers:
        low.data.uv_layers.remove(low.data.uv_layers[0])
    low.data.uv_layers.new(name="UVMap")
    sizes = map_sizes(max_map)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=6.0 / max_map, margin_method="ADD")
    bpy.ops.object.mode_set(mode="OBJECT")
    low.data.materials.clear()
    low.data.materials.append(bpy.data.materials.new(f"{prefix}_bake"))
    low.data.materials[0].use_nodes = True
    low_tris = len(low.data.polygons)

    hco = np.empty(len(high.data.vertices) * 3)
    high.data.vertices.foreach_get("co", hco)
    hco = hco.reshape(-1, 3)
    diag = float(np.linalg.norm(hco.max(0) - hco.min(0)))
    stats = mp.reduction_stats(mp._surface_distances(mp._sample_surface(high, 20000, seed=1), low),
                               mp._surface_distances(mp._sample_surface(low, 20000, seed=2), high), diag)
    share = min(0.02, max(0.002, 3.0 * stats["p99"]))
    ray = (share * diag, 2.0 * share * diag)
    _cuda_metal()
    master_nodes = _tex_nodes(high.material_slots[0].material) if high.material_slots else {}
    albedo = _bake_emit(high, low, "albedo", sizes["normal"], True, ray)
    orm = _bake_emit(high, low, "orm", sizes["normal"], False, ray)
    normal = _bake_normal(high, low, sizes["normal"], ray)
    w = h = sizes["normal"]
    nrm_arr = np.array(normal.pixels[:], np.float32).reshape(h, w, 4)
    orm_arr = np.array(orm.pixels[:], np.float32).reshape(h, w, 4)
    occ = ao_settings(ao, diag)
    if occ is not None:
        ao_img = _bake_ao(high, low, w, ray, occ["distance"], occ["samples"])
        orm_arr = occlusion_into_orm(orm_arr, np.array(ao_img.pixels[:], np.float32).reshape(h, w, 4))
        orm.pixels.foreach_set(orm_arr.ravel())
        bpy.data.images.remove(ao_img)
    cav = mp.compute_cavity_array(nrm_arr, orm_arr)
    cav_img = bpy.data.images.new(f"{prefix}_cavity", w, h, alpha=False)
    rgba = np.ones((h, w, 4), np.float32)
    rgba[..., :3] = cav[..., None]
    cav_img.pixels.foreach_set(rgba.ravel())

    _save(normal, tex_dir / f"{prefix}_normal.png")
    _save(cav_img, tex_dir / f"{prefix}_cavity.png")
    report: dict = {"src": str(src), "src_tris": src_tris, "tris": low_tris, "budget_tris": tris, "max_map": max_map,
                    "maps": sizes, "reduction": stats, "ao": occ, **(meta or {})}
    if report_dir is not None:
        gen_normal = master_nodes["normal"].image if "normal" in master_nodes else None
        gen_albedo = master_nodes["albedo"].image if "albedo" in master_nodes else None
        hi_relief = mp.render_lit_views(high, gen_normal, frame=1.05)
        lo_relief = mp.render_lit_views(low, normal, frame=1.05)
        hi_tex = mp.render_lit_views(high, None, material=_textured_material("_hi_tex", gen_albedo, gen_normal), frame=1.05)
        lo_tex = mp.render_lit_views(low, None, material=_textured_material("_lo_tex", albedo, normal), frame=1.05)
        per_view = [mp.render_match(a, b) for a, b in zip(hi_relief, lo_relief)]
        match = {"iou": min(x["iou"] for x in per_view), "lum_p95": max(x["lum_p95"] for x in per_view),
                 "lum_mean": max(x["lum_mean"] for x in per_view)}
        report["render_match"] = match
        report.update(verdict(stats, match, mp.REDUCTION_P95_MAX, mp.REDUCTION_P99_MAX, mp.RENDER_IOU_MIN,
                              mp.RENDER_LUM_P95_MAX))

        def row(rs):
            return np.concatenate([np.where(r[..., 3:4] > 0.5, r[..., :3], 0.18) for r in rs], axis=1)

        diff = np.concatenate([np.clip(np.abs(a[..., :3] - b[..., :3]) * 4.0, 0, 1) for a, b in zip(hi_relief, lo_relief)], axis=1)
        board = np.clip(np.concatenate([row(hi_relief), row(lo_relief), diff, row(hi_tex), row(lo_tex)], axis=0), 0, 1)
        bimg = mp._image_from_array(f"{prefix}_solo_board", board, non_color=False)
        report_dir.mkdir(parents=True, exist_ok=True)
        _save(bimg, report_dir / f"{prefix}_solo_board.png")
        (report_dir / f"{prefix}_solo.json").write_text(json.dumps(report, indent=1))

    _save(albedo, tex_dir / f"{prefix}_albedo.png", sizes["albedo"])
    _save(orm, tex_dir / f"{prefix}_orm.png", sizes["orm"])

    low.data.materials.clear()
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    bpy.ops.export_scene.gltf(filepath=str(out_glb), export_format="GLB", use_selection=True, export_yup=True,
                              export_texcoords=True, export_normals=True, export_tangents=True,
                              export_materials="NONE", export_animations=False)
    print(f"SOLO {prefix:16s}: {src_tris:8d} -> {low_tris:6d} tris (budget {tris}), maps n/c {sizes['normal']} "
          f"a/orm {sizes['albedo']}, guard p95={stats['p95']:.4f} p99={stats['p99']:.4f} "
          f"{report.get('guard', '')} render {report.get('render', '')} iou={report.get('render_match', {}).get('iou', 0):.4f} "
          f"lum_p95={report.get('render_match', {}).get('lum_p95', 0):.3f} -> {out_glb}")
    return report


def _blender_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="wearable_solo.py --")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("solo", help="One master -> one solo GLB + baked maps")
    s.add_argument("--src", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--tex-dir", type=Path, required=True)
    s.add_argument("--prefix")
    s.add_argument("--budgets", type=Path)
    s.add_argument("--class", dest="cls")
    s.add_argument("--tris", type=int)
    s.add_argument("--max-map", type=int)
    s.add_argument("--orient", choices=("none", "long-z"), default="none")
    s.add_argument("--report-dir", type=Path)
    b = sub.add_parser("batch", help="Every part of a recipe")
    b.add_argument("recipe", type=Path)
    b.add_argument("--only", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "solo":
        if a.budgets and a.cls:
            bud = class_budget(json.loads(a.budgets.read_text()), a.cls, a.tris)
        else:
            bud = {"tris": a.tris, "max_map": a.max_map}
        solo(a.src, a.out, a.tex_dir, a.prefix or a.out.stem, bud["tris"], bud["max_map"], a.orient, a.report_dir, bud)
        return 0
    r = json.loads(a.recipe.read_text())
    budgets = json.loads(Path(r["budgets"]).read_text())
    reports = []
    for p in r["parts"]:
        if a.only and p["name"] not in a.only:
            continue
        bud = class_budget(budgets, p["class"], p.get("tris"))
        reports.append(solo(Path(p["src"]), Path(r["out_dir"]) / f"{p['name']}.glb", Path(r["tex_dir"]),
                            p.get("prefix", p["name"]), bud["tris"], bud["max_map"], p.get("orient", "none"),
                            Path(r["report_dir"]) if r.get("report_dir") else None, bud,
                            bool(p.get("transfer_normals", False)), p.get("ao")))
    print("WEARABLE_SOLO DONE " + json.dumps([{k: x.get(k) for k in ("class", "tris", "guard", "render")} for x in reports]))
    return 0


if __name__ == "__main__":
    if "--" in sys.argv:
        raise SystemExit(_blender_main(sys.argv[sys.argv.index("--") + 1 :]))
    if "--test" in sys.argv:
        raise SystemExit(_self_test())
    print(__doc__)
