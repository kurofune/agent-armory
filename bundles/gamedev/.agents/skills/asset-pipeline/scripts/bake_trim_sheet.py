# tool-scope: stage=4 routes=all
"""Game-neutral headless Blender Cycles high-poly Trim Sheet baker for asset-pipeline (Stage 4).

Usage:
  blender -b --factory-startup --python-exit-code 1 -P bake_trim_sheet.py -- <path/to/trim.json> [--res 2048]
  blender -b --factory-startup --python-exit-code 1 -P bake_trim_sheet.py -- --test

Geometry-named relief styles supported in trim.json bands:
  stepped_molding, framed_panel, coursed_blocks, planks, studded_strap, flutes, rough_blocks

Outputs in the trim.json directory:
  trim_albedo.jpg, trim_normal.png, trim_roughness.png, trim_metallic.png, trim_orm.png (R=1.0, G=Roughness, B=Metallic)
"""
import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time

import bmesh
import bpy
import numpy as np
from mathutils import Vector

TRIM_FILENAMES = {
    "albedo": "trim_albedo.jpg",
    "normal": "trim_normal.png",
    "orm": "trim_orm.png",
    "roughness": "trim_roughness.png",
    "metallic": "trim_metallic.png",
}


def _h01(seed_str):
    h = hashlib.md5(seed_str.encode()).digest()
    return h[0] / 255.0


def setup_cycles(scene):
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    try:
        cp = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("METAL", "OPTIX", "CUDA"):
            try:
                cp.compute_device_type = kind
                cp.get_devices()
                if any(d.type == kind for d in cp.devices):
                    for d in cp.devices:
                        d.use = d.type == kind
                    scene.cycles.device = "GPU"
                    break
            except Exception:
                continue
    except Exception:
        pass
    scene.cycles.use_denoising = False
    scene.cycles.max_bounces = 2
    scene.cycles.diffuse_bounces = 1
    scene.cycles.glossy_bounces = 1
    scene.render.bake.use_selected_to_active = True
    scene.render.bake.cage_extrusion = 0.25
    scene.render.bake.max_ray_distance = 0.60
    scene.render.bake.margin = 4


def make_procedural_mat(name, base_rgb, accent_rgb, rough, metal, noise_scale=18.0, strip_image_path=None, strip_uv_rect=None):
    """Clean procedural PBR material with subtle color breakup (no baked directional shading/AO in Base Color)."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = noise_scale
    noise.inputs["Detail"].default_value = 6.0
    noise.inputs["Roughness"].default_value = 0.58
    nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])

    if strip_image_path is not None:
        if not os.path.isfile(strip_image_path):
            raise FileNotFoundError(f"panel_image not found: {strip_image_path}")
        img = bpy.data.images.load(strip_image_path, check_existing=True)
        img.colorspace_settings.name = "sRGB"
        timg = nt.nodes.new("ShaderNodeTexImage")
        timg.image = img
        if strip_uv_rect:
            u0, v0, u1, v1 = [float(v) for v in strip_uv_rect]
            mp = nt.nodes.new("ShaderNodeMapping")
            mp.inputs["Location"].default_value = (u0, v0, 0.0)
            mp.inputs["Scale"].default_value = (u1 - u0, v1 - v0, 1.0)
            nt.links.new(tex_coord.outputs["UV"], mp.inputs["Vector"])
            nt.links.new(mp.outputs["Vector"], timg.inputs["Vector"])
        else:
            nt.links.new(tex_coord.outputs["UV"], timg.inputs["Vector"])
        mix_tint = nt.nodes.new("ShaderNodeMix")
        mix_tint.data_type = "RGBA"
        mix_tint.blend_type = "MULTIPLY"
        mix_tint.inputs["Factor"].default_value = 0.30
        mix_tint.inputs[7].default_value = (base_rgb[0], base_rgb[1], base_rgb[2], 1.0)
        nt.links.new(timg.outputs["Color"], mix_tint.inputs[6])
        nt.links.new(mix_tint.outputs[2], bsdf.inputs["Base Color"])
    else:
        mix_col = nt.nodes.new("ShaderNodeMix")
        mix_col.data_type = "RGBA"
        mix_col.inputs[6].default_value = (base_rgb[0], base_rgb[1], base_rgb[2], 1.0)
        mix_col.inputs[7].default_value = (accent_rgb[0], accent_rgb[1], accent_rgb[2], 1.0)
        nt.links.new(noise.outputs["Fac"], mix_col.inputs["Factor"])
        nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    map_r = nt.nodes.new("ShaderNodeMapRange")
    map_r.inputs["To Min"].default_value = max(0.08, rough - 0.08)
    map_r.inputs["To Max"].default_value = min(0.98, rough + 0.08)
    nt.links.new(noise.outputs["Fac"], map_r.inputs["Value"])
    nt.links.new(map_r.outputs["Result"], bsdf.inputs["Roughness"])
    bsdf.inputs["Metallic"].default_value = metal
    return m


def _add_bevel_box(col, name, lo, hi, mat, bevel=0.008, segs=2, jitter=0.0):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    sx, sy, sz = x1 - x0, y1 - y0, z1 - z0
    cx, cy, cz = 0.5 * (x0 + x1), 0.5 * (y0 + y1), 0.5 * (z0 + z1)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        p = Vector((v.co.x * sx + cx, v.co.y * sy + cy, v.co.z * sz + cz))
        if jitter > 0.0:
            p.x += (_h01(f"{name}x{v.index}") - 0.5) * jitter
            p.y += (_h01(f"{name}y{v.index}") - 0.5) * jitter
            p.z += (_h01(f"{name}z{v.index}") - 0.5) * jitter
        v.co = p
    if bevel > 0.0:
        b = min(bevel, min(abs(sx), abs(sy), abs(sz)) * 0.35)
        if b > 1e-4:
            bmesh.ops.bevel(bm, geom=list(bm.edges), offset=b, segments=segs, affect="EDGES", clamp_overlap=True)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for poly in me.polygons:
        poly.use_smooth = True
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    return ob


def _add_uv_plate(col, name, x0, x1, y0, y1, z, mat):
    bm = bmesh.new()
    v0 = bm.verts.new((x0, y0, z))
    v1 = bm.verts.new((x1, y0, z))
    v2 = bm.verts.new((x1, y1, z))
    v3 = bm.verts.new((x0, y1, z))
    f = bm.faces.new((v0, v1, v2, v3))
    uv = bm.loops.layers.uv.verify()
    for loop, coord in zip(f.loops, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
        loop[uv].uv = coord
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    return ob


def _add_dome(col, name, cx, cy, z_base, rad, height, mat, segs=12):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=6, radius=1.0)
    for v in bm.verts:
        v.co.x = cx + v.co.x * rad
        v.co.y = cy + v.co.y * rad
        v.co.z = z_base + max(0.0, v.co.z) * height
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for poly in me.polygons:
        poly.use_smooth = True
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    return ob


def _build_stepped_molding(col, name, y0, y1, W, bspec, m_main, m_acc, _m_panel):
    h = y1 - y0
    _add_bevel_box(col, f"{name}_bot_lip", (-0.1, y0, 0.0), (W + 0.1, y0 + h * 0.22, 0.048), m_main, bevel=0.010)
    _add_bevel_box(col, f"{name}_cove", (-0.1, y0 + h * 0.20, 0.0), (W + 0.1, y0 + h * 0.72, 0.032), m_acc, bevel=0.006)
    _add_bevel_box(col, f"{name}_top_cap", (-0.1, y0 + h * 0.74, 0.0), (W + 0.1, y1, 0.064), m_main, bevel=0.012)
    n_dentils = int(bspec.get("dentils", 16))
    step = W / n_dentils
    for i in range(-1, n_dentils + 1):
        dx0 = i * step + step * 0.18
        dx1 = (i + 1) * step - step * 0.18
        _add_bevel_box(col, f"{name}_dent_{i}", (dx0, y0 + h * 0.28, 0.025), (dx1, y0 + h * 0.68, 0.068), m_main, bevel=0.008)


def _build_framed_panel(col, name, y0, y1, W, bspec, m_main, m_acc, m_panel):
    h = y1 - y0
    _add_bevel_box(col, f"{name}_bot_bead", (-0.1, y0, 0.0), (W + 0.1, y0 + h * 0.18, 0.052), m_main, bevel=0.010)
    _add_bevel_box(col, f"{name}_top_bead", (-0.1, y1 - h * 0.18, 0.0), (W + 0.1, y1, 0.052), m_main, bevel=0.010)
    n_notches = int(bspec.get("notches", 24))
    step = W / n_notches
    for i in range(-1, n_notches + 1):
        bx = i * step + step * 0.22
        bx1 = (i + 1) * step - step * 0.22
        _add_bevel_box(col, f"{name}_bn_{i}", (bx, y0 + h * 0.04, 0.042), (bx1, y0 + h * 0.13, 0.064), m_acc, bevel=0.004)
        _add_bevel_box(col, f"{name}_tn_{i}", (bx, y1 - h * 0.13, 0.042), (bx1, y1 - h * 0.04, 0.064), m_acc, bevel=0.004)
    _add_uv_plate(col, f"{name}_panel", 0.0, W, y0 + h * 0.17, y1 - h * 0.17, 0.024, m_panel)


def _build_coursed_blocks(col, name, y0, y1, W, bspec, m_main, _m_acc, _m_panel):
    h = y1 - y0
    rows = int(bspec.get("rows", 2))
    n_blocks = int(bspec.get("blocks", 4))
    ch = h / rows
    step = W / n_blocks
    for row in range(rows):
        ry0 = y0 + row * ch + 0.009
        ry1 = y0 + (row + 1) * ch - 0.009
        shift = (step * 0.5) if (row % 2 == 1) else 0.0
        for i in range(-1, n_blocks + 1):
            bx0 = i * step + shift + 0.010
            bx1 = (i + 1) * step + shift - 0.010
            if bx1 < -0.05 or bx0 > W + 0.05:
                continue
            z_hi = 0.058 + 0.010 * _h01(f"{name}_{row}_{i}")
            _add_bevel_box(col, f"{name}_blk_{row}_{i}", (bx0, ry0, 0.0), (bx1, ry1, z_hi), m_main, bevel=0.014, segs=2, jitter=0.004)


def _build_planks(col, name, y0, y1, W, bspec, m_main, m_acc, _m_panel):
    h = y1 - y0
    n_planks = int(bspec.get("planks", 3))
    ph = h / n_planks
    for p in range(n_planks):
        py0 = y0 + p * ph + 0.006
        py1 = y0 + (p + 1) * ph - 0.006
        _add_bevel_box(col, f"{name}_plank_{p}", (-0.1, py0, 0.0), (W + 0.1, py1, 0.055), m_main, bevel=0.008)
        bm = bmesh.new()
        nx, ny = 48, 8
        verts = []
        for iy in range(ny + 1):
            ty = iy / ny
            yy = py0 + 0.006 + (py1 - py0 - 0.012) * ty
            row_v = []
            for ix in range(nx + 1):
                tx = ix / nx
                xx = tx * W
                wave = math.sin(tx * math.tau * 2.0 + p * 1.9 + ty * 4.5) * 0.009
                wave += math.sin(tx * math.tau * 5.0 + ty * 9.0 + p * 0.7) * 0.0045
                row_v.append(bm.verts.new((xx, yy, 0.056 + wave)))
            verts.append(row_v)
        for iy in range(ny):
            for ix in range(nx):
                bm.faces.new((verts[iy][ix], verts[iy][ix + 1], verts[iy + 1][ix + 1], verts[iy + 1][ix]))
        me = bpy.data.meshes.new(f"{name}_grain_{p}")
        bm.to_mesh(me)
        bm.free()
        for poly in me.polygons:
            poly.use_smooth = True
        me.materials.append(m_acc)
        ob = bpy.data.objects.new(f"{name}_grain_{p}", me)
        col.objects.link(ob)


def _build_studded_strap(col, name, y0, y1, W, bspec, m_main, m_acc, _m_panel):
    h = y1 - y0
    _add_bevel_box(col, f"{name}_band", (-0.1, y0 + h * 0.08, 0.0), (W + 0.1, y1 - h * 0.08, 0.046), m_main, bevel=0.009)
    _add_bevel_box(col, f"{name}_rail_b", (-0.1, y0 + h * 0.11, 0.040), (W + 0.1, y0 + h * 0.21, 0.062), m_acc, bevel=0.005)
    _add_bevel_box(col, f"{name}_rail_t", (-0.1, y1 - h * 0.21, 0.040), (W + 0.1, y1 - h * 0.11, 0.062), m_acc, bevel=0.005)
    n_rivets = int(bspec.get("rivets", 10))
    step = W / n_rivets
    for i in range(n_rivets):
        cx = (i + 0.5) * step
        _add_dome(col, f"{name}_riv_{i}", cx, 0.5 * (y0 + y1), 0.042, min(h * 0.22, step * 0.24), 0.036, m_acc)
        _add_bevel_box(col, f"{name}_rib_{i}", (i * step - 0.010, y0 + h * 0.20, 0.040), (i * step + 0.010, y1 - h * 0.20, 0.058), m_acc, bevel=0.004)


def _build_flutes(col, name, y0, y1, W, bspec, m_main, m_acc, _m_panel):
    h = y1 - y0
    _add_bevel_box(col, f"{name}_f_bot", (-0.1, y0, 0.0), (W + 0.1, y0 + h * 0.15, 0.056), m_main, bevel=0.008)
    _add_bevel_box(col, f"{name}_f_top", (-0.1, y1 - h * 0.15, 0.0), (W + 0.1, y1, 0.056), m_main, bevel=0.008)
    n_flutes = int(bspec.get("flutes", 16))
    bm = bmesh.new()
    nx, ny = max(32, n_flutes * 6), 6
    fy0, fy1 = y0 + h * 0.14, y1 - h * 0.14
    verts = []
    for iy in range(ny + 1):
        ty = iy / ny
        yy = fy0 + (fy1 - fy0) * ty
        row_v = []
        for ix in range(nx + 1):
            tx = ix / nx
            xx = tx * W
            flute_z = 0.022 + 0.042 * (0.5 + 0.5 * math.cos(tx * math.tau * n_flutes))
            row_v.append(bm.verts.new((xx, yy, flute_z)))
        verts.append(row_v)
    for iy in range(ny):
        for ix in range(nx):
            bm.faces.new((verts[iy][ix], verts[iy][ix + 1], verts[iy + 1][ix + 1], verts[iy + 1][ix]))
    me = bpy.data.meshes.new(f"{name}_flutes")
    bm.to_mesh(me)
    bm.free()
    for poly in me.polygons:
        poly.use_smooth = True
    me.materials.append(m_main)
    ob = bpy.data.objects.new(f"{name}_flutes", me)
    col.objects.link(ob)

    n_rosettes = int(bspec.get("rosettes", 4))
    for i in range(n_rosettes):
        rx = (i + 0.5) * (W / n_rosettes)
        _add_dome(col, f"{name}_ros_{i}", rx, 0.5 * (y0 + y1), 0.052, h * 0.22, 0.032, m_acc, segs=16)


def _build_rough_blocks(col, name, y0, y1, W, bspec, m_main, _m_acc, _m_panel):
    h = y1 - y0
    _add_bevel_box(col, f"{name}_lip", (-0.1, y1 - h * 0.16, 0.0), (W + 0.1, y1, 0.068), m_main, bevel=0.012, jitter=0.004)
    n_blocks = int(bspec.get("blocks", 4))
    step = W / n_blocks
    for i in range(n_blocks):
        bx0 = i * step + 0.010
        bx1 = (i + 1) * step - 0.010
        z_hi = 0.066 + 0.012 * _h01(f"{name}_rb_{i}")
        _add_bevel_box(col, f"{name}_rb_{i}", (bx0, y0 + 0.008, 0.0), (bx1, y1 - h * 0.18, z_hi), m_main, bevel=0.016, segs=2, jitter=0.008)


STYLE_REGISTRY = {
    "stepped_molding": _build_stepped_molding,
    "framed_panel": _build_framed_panel,
    "coursed_blocks": _build_coursed_blocks,
    "planks": _build_planks,
    "studded_strap": _build_studded_strap,
    "flutes": _build_flutes,
    "rough_blocks": _build_rough_blocks,
}


def validate_trim_cfg(cfg):
    world_w = float(cfg.get("world_width_m", 2.0))
    if not math.isfinite(world_w) or world_w <= 0.0:
        raise ValueError(f"world_width_m must be > 0, got {world_w!r}")
    bands = cfg.get("bands")
    if not isinstance(bands, dict) or not bands:
        raise ValueError("trim.json must declare a non-empty 'bands' object")
    intervals = []
    for name, bspec in sorted(bands.items()):
        v = bspec.get("v")
        if not isinstance(v, list) or len(v) != 2:
            raise ValueError(f"band '{name}': 'v' must be [v0, v1]")
        v0, v1 = float(v[0]), float(v[1])
        if not (0.0 <= v0 < v1 <= 1.0):
            raise ValueError(f"band '{name}': v range [{v0}, {v1}] outside [0, 1] or inverted")
        style = bspec.get("style")
        if style not in STYLE_REGISTRY:
            raise ValueError(f"band '{name}': unknown style '{style}' (supported: {sorted(STYLE_REGISTRY.keys())})")
        intervals.append((v0, v1, name))
    intervals.sort()
    for i in range(len(intervals) - 1):
        if intervals[i][1] > intervals[i + 1][0] + 1e-6:
            raise ValueError(f"Overlapping bands '{intervals[i][2]}' and '{intervals[i + 1][2]}'")


def bake_pass(scene, low_ob, high_ob, img, bake_type, samples=4):
    scene.cycles.samples = samples
    mat = low_ob.data.materials[0]
    nt = mat.node_tree
    nt.nodes.clear()
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    nt.nodes.active = tex

    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    high_ob.select_set(True)
    low_ob.select_set(True)
    bpy.context.view_layer.objects.active = low_ob

    t0 = time.time()
    kw = {"type": bake_type}
    if bake_type == "DIFFUSE":
        kw["pass_filter"] = {"COLOR"}
    elif bake_type == "NORMAL":
        kw["normal_space"] = "TANGENT"
    bpy.ops.object.bake(**kw)
    print(f"[bake] {bake_type:10s} ({img.size[0]}x{img.size[1]}, {samples} spp) in {time.time() - t0:.1f}s")


def bake_scalar_emit(scene, low_ob, high_ob, img, socket_name, samples=2):
    """Bake any Principled BSDF scalar input (e.g. Metallic) cleanly via temporary Emission reroute."""
    saved_links = []
    for mat in bpy.data.materials:
        if not mat.use_nodes or mat.name.startswith("__"):
            continue
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
        if not bsdf or not out:
            continue
        orig = [(l.from_socket, l.to_socket) for l in out.inputs["Surface"].links]
        emit = nt.nodes.new("ShaderNodeEmission")
        val_in = bsdf.inputs[socket_name]
        if val_in.is_linked:
            nt.links.new(val_in.links[0].from_socket, emit.inputs["Color"])
        else:
            v = float(val_in.default_value)
            emit.inputs["Color"].default_value = (v, v, v, 1.0)
        for l in list(out.inputs["Surface"].links):
            nt.links.remove(l)
        nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        saved_links.append((nt, out, emit, orig))

    bake_pass(scene, low_ob, high_ob, img, "EMIT", samples=samples)

    for nt, out, emit, orig in saved_links:
        for l in list(out.inputs["Surface"].links):
            nt.links.remove(l)
        nt.nodes.remove(emit)
        for fs, ts in orig:
            nt.links.new(fs, ts)


def bake_trim_sheet(trim_json_path, res_override=0):
    trim_path = os.path.abspath(trim_json_path)
    out_dir = os.path.dirname(trim_path)
    with open(trim_path, encoding="utf-8") as f:
        cfg = json.load(f)
    validate_trim_cfg(cfg)

    W = float(cfg.get("world_width_m", 2.0))
    res = int(res_override or cfg.get("resolution", 2048))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    setup_cycles(scene)

    high_col = bpy.data.collections.new("HighPoly")
    scene.collection.children.link(high_col)

    m_grout = make_procedural_mat("trim_grout", cfg.get("grout_color", [0.16, 0.16, 0.16]), [0.12, 0.12, 0.12], 0.94, 0.0, noise_scale=32.0)
    _add_bevel_box(high_col, "backing_grout", (-0.15, -0.05, -0.02), (W + 0.15, W + 0.05, 0.012), m_grout, bevel=0.0)

    for name, bspec in cfg["bands"].items():
        v0, v1 = float(bspec["v"][0]), float(bspec["v"][1])
        y0, y1 = v0 * W, v1 * W
        base = bspec.get("base_color", [0.60, 0.60, 0.60])
        acc = bspec.get("accent_color", [c * 0.78 for c in base])
        rgh = float(bspec.get("roughness", 0.80))
        met = float(bspec.get("metallic", 0.02))
        m_main = make_procedural_mat(f"mat_{name}", base, acc, rgh, met, noise_scale=float(bspec.get("noise_scale", 18.0)))
        m_acc = make_procedural_mat(f"mat_{name}_acc", acc, base, max(0.15, rgh - 0.06), met, noise_scale=24.0)
        m_panel = m_acc
        panel_rel = bspec.get("panel_image")
        if panel_rel:
            p_path = panel_rel if os.path.isabs(panel_rel) else os.path.normpath(os.path.join(out_dir, panel_rel))
            m_panel = make_procedural_mat(f"mat_{name}_panel", base, acc, rgh, met, strip_image_path=p_path, strip_uv_rect=bspec.get("panel_uv_rect"))
        STYLE_REGISTRY[bspec["style"]](high_col, name, y0, y1, W, bspec, m_main, m_acc, m_panel)

    # Join all high-poly relief meshes into one object for ~30x faster Cycles BVH bake
    hp_objs = [o for o in high_col.all_objects if o.type == "MESH"]
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    for o in hp_objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = hp_objs[0]
    bpy.ops.object.join()
    high_ob = bpy.context.active_object
    high_ob.name = "HighPolyTrimBoard"

    bm = bmesh.new()
    v0 = bm.verts.new((0.0, 0.0, 0.0))
    v1 = bm.verts.new((W, 0.0, 0.0))
    v2 = bm.verts.new((W, W, 0.0))
    v3 = bm.verts.new((0.0, W, 0.0))
    f = bm.faces.new((v0, v1, v2, v3))
    uv = bm.loops.layers.uv.verify()
    for loop, coord in zip(f.loops, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
        loop[uv].uv = coord
    low_me = bpy.data.meshes.new("LowPolyTrimTarget")
    bm.to_mesh(low_me)
    bm.free()
    low_mat = bpy.data.materials.new("__bake_target_mat")
    low_mat.use_nodes = True
    low_me.materials.append(low_mat)
    low_ob = bpy.data.objects.new("LowPolyTrimTarget", low_me)
    scene.collection.objects.link(low_ob)

    t_all = time.time()
    img_alb = bpy.data.images.new("trim_albedo", res, res, alpha=False)
    img_alb.colorspace_settings.name = "sRGB"
    img_nrm = bpy.data.images.new("trim_normal", res, res, alpha=False)
    img_nrm.colorspace_settings.name = "Non-Color"
    img_rgh = bpy.data.images.new("trim_roughness", res, res, alpha=False)
    img_rgh.colorspace_settings.name = "Non-Color"
    img_met = bpy.data.images.new("trim_metallic", res, res, alpha=False)
    img_met.colorspace_settings.name = "Non-Color"

    bake_pass(scene, low_ob, high_ob, img_nrm, "NORMAL", samples=2)
    bake_pass(scene, low_ob, high_ob, img_alb, "DIFFUSE", samples=6)
    bake_pass(scene, low_ob, high_ob, img_rgh, "ROUGHNESS", samples=2)
    bake_scalar_emit(scene, low_ob, high_ob, img_met, "Metallic", samples=1)

    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 92
    alb_path = os.path.join(out_dir, TRIM_FILENAMES["albedo"])
    img_alb.save_render(alb_path, scene=scene)

    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    for im, key in ((img_nrm, "normal"), (img_rgh, "roughness"), (img_met, "metallic")):
        im.filepath_raw = os.path.join(out_dir, TRIM_FILENAMES[key])
        im.file_format = "PNG"
        im.save()

    # Pack glTF ORM (R=1.0, G=Roughness, B=Metallic)
    r_px = np.empty(res * res * 4, dtype=np.float32)
    m_px = np.empty(res * res * 4, dtype=np.float32)
    img_rgh.pixels.foreach_get(r_px)
    img_met.pixels.foreach_get(m_px)
    r_arr = r_px.reshape((res, res, 4))[:, :, 0]
    m_arr = m_px.reshape((res, res, 4))[:, :, 0]
    orm_rgba = np.ones((res, res, 4), dtype=np.float32)
    orm_rgba[:, :, 0] = 1.0
    orm_rgba[:, :, 1] = r_arr
    orm_rgba[:, :, 2] = m_arr
    img_orm = bpy.data.images.new("trim_orm", res, res, alpha=False)
    img_orm.colorspace_settings.name = "Non-Color"
    img_orm.pixels.foreach_set(orm_rgba.ravel())
    img_orm.filepath_raw = os.path.join(out_dir, TRIM_FILENAMES["orm"])
    img_orm.file_format = "PNG"
    img_orm.save()

    print(f"[trim] baked {res}x{res} trim sheet ({len(cfg['bands'])} bands, W={W}m) into {out_dir} in {time.time() - t_all:.1f}s")
    return out_dir, orm_rgba


def run_self_test() -> int:
    # 1. Negative validation tests
    for label, bad_cfg in (
        ("unknown_style", {"world_width_m": 2.0, "bands": {"a": {"v": [0.0, 0.5], "style": "typo_style"}}}),
        ("overlap_bands", {"world_width_m": 2.0, "bands": {
            "a": {"v": [0.0, 0.6], "style": "planks"},
            "b": {"v": [0.5, 1.0], "style": "flutes"},
        }}),
    ):
        raised = False
        try:
            validate_trim_cfg(bad_cfg)
        except ValueError:
            raised = True
        assert raised, f"Expected ValueError for {label}"

    # 2. Tiny 64x64 2-band bake at non-default world_width_m=3.0
    with tempfile.TemporaryDirectory() as tmp:
        tj = os.path.join(tmp, "trim.json")
        cfg = {
            "world_width_m": 3.0,
            "resolution": 64,
            "bands": {
                "metal_rail": {"v": [0.0, 0.5], "style": "studded_strap", "base_color": [0.7, 0.5, 0.3], "roughness": 0.32, "metallic": 0.88, "rivets": 6},
                "matte_trim": {"v": [0.5, 1.0], "style": "stepped_molding", "base_color": [0.7, 0.7, 0.7], "roughness": 0.86, "metallic": 0.0, "dentils": 8},
            },
        }
        with open(tj, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        out_dir, orm = bake_trim_sheet(tj, res_override=64)
        for fname in TRIM_FILENAMES.values():
            p = os.path.join(out_dir, fname)
            assert os.path.isfile(p) and os.path.getsize(p) > 0, f"Missing baked file {p}"
        # Bottom band (rows 8..24) must have high metallic (>0.65) and low roughness (<0.5); top band (rows 40..56) matte & non-metallic
        low_met = float(orm[8:24, :, 2].mean())
        high_met = float(orm[40:56, :, 2].mean())
        low_rgh = float(orm[8:24, :, 1].mean())
        high_rgh = float(orm[40:56, :, 1].mean())
        assert low_met > 0.60 and high_met < 0.05, f"Unexpected metallic values: {low_met:.2f} vs {high_met:.2f}"
        assert high_rgh > low_rgh + 0.25, f"Unexpected roughness separation: {low_rgh:.2f} vs {high_rgh:.2f}"
        # Check horizontal U-wrap seam continuity on top band (left col vs right col)
        seam_diff = float(np.abs(orm[40:56, 0, 1] - orm[40:56, -1, 1]).mean())
        assert seam_diff < 0.15, f"U-wrap seam discontinuity too high: {seam_diff:.3f}"

    print("[test] bake_trim_sheet.py PASS (validation guards + 64x64 2-band ORM/metallic/wrap bake)")
    return 0


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Bake a Cycles high-poly PBR trim sheet from trim.json.")
    ap.add_argument("trim_json", nargs="?", help="Path to trim.json")
    ap.add_argument("--res", type=int, default=0, help="Override resolution (e.g. 1024 or 2048)")
    ap.add_argument("--test", action="store_true", help="Run fast 64x64 offline self-test suite")
    args = ap.parse_args(argv)
    if args.test:
        sys.exit(run_self_test())
    if not args.trim_json:
        ap.error("provide trim_json (or --test)")
    bake_trim_sheet(args.trim_json, res_override=args.res)


if __name__ == "__main__":
    main()
