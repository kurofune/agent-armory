# tool-scope: stage=4 routes=all
"""Game-neutral headless Blender 2.5D Plate-Derived Heightfield Relief Generator (asset-pipeline Stage 4).

Converts a flat/planar architectural relief crop (lintel, frieze, jamb panel, inscribed tablet,
bas-relief wall plaque) from a locked 2D plate into a real 3D displaced stone/metal relief mesh
with feathered flush borders, smooth sculptural curvature, game-budget decimation, and plate-projected albedo.

Scope guardrail: strictly for planar 2.5D architectural reliefs, friezes, and inscriptions —
NOT for full-3D organic silhouettes, cliffs with overhangs, or trees.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P displace_relief.py -- \\
    --plate plate.png --crop 0.2,0.25,0.8,0.45 --size 2.8,0.68 --depth 0.08 --out relief.glb
  blender -b --factory-startup --python-exit-code 1 -P displace_relief.py -- --test
"""
import argparse
import os
import sys
import tempfile

import bmesh
import bpy
import numpy as np


def _box_blur(arr: np.ndarray, radius: int) -> np.ndarray:
    """Fast separable 2D box blur using pure NumPy (no Pillow required inside Blender Python)."""
    if radius <= 0:
        return arr.copy()
    k = 2 * radius + 1
    p = np.pad(arr, ((0, 0), (radius, radius)), mode="edge")
    cs = np.cumsum(np.pad(p, ((0, 0), (1, 0)), mode="constant"), axis=1)
    tmp = (cs[:, k:] - cs[:, :-k]) / float(k)
    p2 = np.pad(tmp, ((radius, radius), (0, 0)), mode="edge")
    cs2 = np.cumsum(np.pad(p2, ((1, 0), (0, 0)), mode="constant"), axis=0)
    return (cs2[k:, :] - cs2[:-k, :]) / float(k)


def derive_relief_heightmap(rgb_float: np.ndarray, *, feather_frac: float = 0.035) -> np.ndarray:
    """Derive a clean normalized [0, 1] sculptural bas-relief heightfield from an RGB [0..1] image array."""
    luma = 0.299 * rgb_float[:, :, 0] + 0.587 * rgb_float[:, :, 1] + 0.114 * rgb_float[:, :, 2]
    warmth = np.clip((rgb_float[:, :, 0] + 0.5 * rgb_float[:, :, 1]) - 1.35 * rgb_float[:, :, 2], -0.4, 0.8)
    warmth_n = np.clip((warmth + 0.15) / 0.75, 0.0, 1.0)
    base = 0.65 * luma + 0.35 * warmth_n

    fine = _box_blur(base, 1)
    med = _box_blur(base, 5)
    broad = _box_blur(base, 15)
    height = 0.58 * fine + 0.28 * np.clip(0.5 + (fine - med) * 2.2, 0.0, 1.0) + 0.14 * broad

    p5, p95 = float(np.percentile(height, 5)), float(np.percentile(height, 95))
    height = np.clip((height - p5) / max(1e-4, p95 - p5), 0.0, 1.0)

    hh, hw = height.shape
    ys = np.linspace(0.0, 1.0, hh, dtype=np.float32)[:, None]
    xs = np.linspace(0.0, 1.0, hw, dtype=np.float32)[None, :]
    edge_dist = np.minimum(np.minimum(xs, 1.0 - xs), np.minimum(ys, 1.0 - ys))
    feather = np.clip(edge_dist / max(1e-4, feather_frac), 0.0, 1.0)
    return (height * feather).astype(np.float32)


def _load_crop_rgba(plate_path: str, crop_frac: tuple[float, float, float, float]) -> np.ndarray:
    img = bpy.data.images.load(os.path.abspath(plate_path), check_existing=False)
    w, h = img.size[0], img.size[1]
    pix = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(pix)
    bpy.data.images.remove(img)
    # Blender stores pixels bottom-to-top; flip to top-to-bottom for standard top-down crop fractions
    arr = pix.reshape((h, w, 4))[::-1, :, :]
    x0 = max(0, min(w - 1, int(round(crop_frac[0] * w))))
    y0 = max(0, min(h - 1, int(round(crop_frac[1] * h))))
    x1 = max(x0 + 1, min(w, int(round(crop_frac[2] * w))))
    y1 = max(y0 + 1, min(h, int(round(crop_frac[3] * h))))
    return arr[y0:y1, x0:x1, :3].copy()


def _save_np_image(name: str, rgb_or_gray: np.ndarray, out_path: str, *, is_color: bool = True) -> str:
    h, w = rgb_or_gray.shape[:2]
    im = bpy.data.images.new(name, width=w, height=h, alpha=False)
    # Convert top-down array to Blender bottom-up RGBA flat float buffer
    flip = rgb_or_gray[::-1]
    rgba = np.ones((h, w, 4), dtype=np.float32)
    if flip.ndim == 2:
        rgba[:, :, 0] = flip
        rgba[:, :, 1] = flip
        rgba[:, :, 2] = flip
    else:
        rgba[:, :, :3] = flip
    im.pixels.foreach_set(rgba.ravel())
    im.filepath_raw = os.path.abspath(out_path)
    im.file_format = "PNG"
    im.save()
    bpy.data.images.remove(im)
    return out_path


def build_displaced_relief_object(
    name: str,
    width_m: float,
    height_m: float,
    albedo_path: str,
    height_path: str,
    *,
    grid_x: int = 160,
    grid_z: int = 56,
    relief_depth: float = 0.08,
    decimate_ratio: float = 0.35,
):
    bm = bmesh.new()
    verts = []
    for iz in range(grid_z + 1):
        z = (iz / float(grid_z)) * height_m
        row = []
        for ix in range(grid_x + 1):
            x = (ix / float(grid_x) - 0.5) * width_m
            row.append(bm.verts.new((x, 0.0, z)))
        verts.append(row)

    uv_layer = bm.loops.layers.uv.verify()
    for iz in range(grid_z):
        for ix in range(grid_x):
            f = bm.faces.new((verts[iz][ix], verts[iz][ix + 1], verts[iz + 1][ix + 1], verts[iz + 1][ix]))
            for loop, (uu, vv) in zip(
                f.loops,
                [
                    (ix / float(grid_x), iz / float(grid_z)),
                    ((ix + 1) / float(grid_x), iz / float(grid_z)),
                    ((ix + 1) / float(grid_x), (iz + 1) / float(grid_z)),
                    (ix / float(grid_x), (iz + 1) / float(grid_z)),
                ],
            ):
                loop[uv_layer].uv = (uu, vv)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)

    h_img = bpy.data.images.load(os.path.abspath(height_path), check_existing=True)
    h_img.colorspace_settings.name = "Non-Color"
    tex = bpy.data.textures.new(name + "_htex", type="IMAGE")
    tex.image = h_img
    tex.extension = "EXTEND"

    disp = ob.modifiers.new("HeightRelief", "DISPLACE")
    disp.texture = tex
    disp.texture_coords = "UV"
    disp.direction = "Y"
    disp.mid_level = 0.0
    disp.strength = -relief_depth

    sm = ob.modifiers.new("ReliefSmooth", "SMOOTH")
    sm.factor = 0.35
    sm.iterations = 2

    if 0.0 < decimate_ratio < 0.99:
        dec = ob.modifiers.new("ReliefBudget", "DECIMATE")
        dec.ratio = decimate_ratio

    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    baked = bpy.data.meshes.new_from_object(ob.evaluated_get(dg))
    baked.polygons.foreach_set("use_smooth", [True] * len(baked.polygons))
    ob.modifiers.clear()
    old = ob.data
    ob.data = baked
    bpy.data.meshes.remove(old)

    mat = bpy.data.materials.new(name + "_mat")
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex_node = nt.nodes.new("ShaderNodeTexImage")
    tex_node.image = bpy.data.images.load(os.path.abspath(albedo_path), check_existing=True)
    nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.85
    bsdf.inputs["Metallic"].default_value = 0.0
    ob.data.materials.append(mat)
    return ob


def run_self_test() -> int:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with tempfile.TemporaryDirectory() as tmp:
        # Synthetic carved plaque: dark slate ground with bright ochre geometric medallion
        h, w = 96, 192
        arr = np.full((h, w, 3), (0.15, 0.20, 0.32), dtype=np.float32)
        yy, xx = np.mgrid[:h, :w]
        medallion = ((xx - w * 0.5) / 36.0) ** 2 + ((yy - h * 0.5) / 26.0) ** 2 < 1.0
        arr[medallion] = (0.85, 0.72, 0.45)

        plate_p = _save_np_image("synth_plate", arr, os.path.join(tmp, "plate.png"))
        crop_rgb = _load_crop_rgba(plate_p, (0.0, 0.0, 1.0, 1.0))
        hmap = derive_relief_heightmap(crop_rgb)
        assert float(hmap[h // 2, w // 2]) > 0.75, "Expected proud medallion center"
        assert float(hmap[2, 2]) < 0.15, "Expected feathered flush border"

        alb_p = _save_np_image("alb", crop_rgb, os.path.join(tmp, "albedo.png"))
        hgt_p = _save_np_image("hgt", hmap, os.path.join(tmp, "height.png"), is_color=False)
        ob = build_displaced_relief_object("relief_plaque", 2.0, 1.0, alb_p, hgt_p, grid_x=64, grid_z=32, relief_depth=0.08, decimate_ratio=0.5)

        ys = [v.co.y for v in ob.data.vertices]
        span_y = max(ys) - min(ys)
        assert span_y > 0.04, f"Expected real 3D relief displacement (>4cm), got {span_y:.4f}m"
        assert len(ob.data.uv_layers) >= 1

        out_glb = os.path.join(tmp, "relief.glb")
        bpy.ops.object.select_all(action="DESELECT")
        ob.select_set(True)
        bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", use_selection=True, export_yup=True)
        assert os.path.isfile(out_glb) and os.path.getsize(out_glb) > 1024

    print("[test] displace_relief.py PASS (plate crop -> heightfield -> 3D relief displacement + flush borders + GLB export)")
    return 0


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Build a 3D bas-relief panel GLB from a 2D plate crop.")
    ap.add_argument("--plate", help="Locked 2D plate PNG/JPG path")
    ap.add_argument("--crop", default="0,0,1,1", help="Fractional crop x0,y0,x1,y1 (top-down)")
    ap.add_argument("--size", default="2.0,0.68", help="Panel width_m,height_m")
    ap.add_argument("--depth", type=float, default=0.08, help="Max 3D sculptural relief depth in metres")
    ap.add_argument("--grid", default="160,56", help="Subdivision grid_x,grid_z before decimation")
    ap.add_argument("--decimate", type=float, default=0.35, help="Decimation ratio (0.1..1.0)")
    ap.add_argument("--out", help="Output GLB path")
    ap.add_argument("--test", action="store_true", help="Run Blender headless self-test")
    args = ap.parse_args(argv)
    if args.test:
        return run_self_test()
    if not (args.plate and args.out):
        ap.error("provide --plate and --out (or --test)")

    crop = tuple(float(v) for v in args.crop.split(","))
    width_m, height_m = (float(v) for v in args.size.split(","))
    gx, gz = (int(v) for v in args.grid.split(","))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(args.out))[0]

    crop_rgb = _load_crop_rgba(args.plate, crop)
    hmap = derive_relief_heightmap(crop_rgb)
    alb_p = _save_np_image(stem + "_alb", crop_rgb, os.path.join(out_dir, stem + "_albedo.png"))
    hgt_p = _save_np_image(stem + "_hgt", hmap, os.path.join(out_dir, stem + "_height.png"), is_color=False)
    ob = build_displaced_relief_object(stem, width_m, height_m, alb_p, hgt_p, grid_x=gx, grid_z=gz, relief_depth=args.depth, decimate_ratio=args.decimate)

    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.ops.export_scene.gltf(filepath=os.path.abspath(args.out), export_format="GLB", use_selection=True, export_yup=True, export_apply=True)
    tris = sum(len(p.vertices) - 2 for p in ob.data.polygons)
    print(f"[relief] wrote {args.out} ({tris} tris, depth={args.depth:.3f}m)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
