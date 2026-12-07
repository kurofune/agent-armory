# tool-scope: stage=4 routes=all
"""Headless Blender Stage-4 high-to-low normal/AO baker and plate albedo projector.

Converts a high-poly sculpted master (any Stage-3 route) plus a locked 2D front
reference plate into a lightweight, game-ready GLB with:
  1. Optional exact clearance carving via sibling `carve_clearance.py`.
  2. High-poly -> low-poly Cycles 2K tangent normal, AO, and fallback diffuse baking.
  3. Automatic orthographic camera registration against the locked plate (silhouette IoU).
  4. Cycles-depth-tested front plate albedo projection blended smoothly into sides/back.
  5. Host-color-matched, triplanar-bumped, real-Cycles-AO cutout interior reveals.
  6. Optional data-driven alpha-cutout foliage card replacement (`--foliage spec.json`).
  7. Packed glTF ORM (`R=AO, G=Roughness, B=Metallic`) + `occlusionTexture` wiring.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P bake_plate_projection.py -- \\
    --src high_poly.glb --plate plate.png --out game_ready.glb \\
    [--parts parts.json] [--tris 30000] [--bake-size 2048] [--samples 12] \\
    [--height 4.05] [--auto-orient] [--foliage foliage.json] [--out-maps-dir maps/]
  blender -b --factory-startup --python-exit-code 1 -P bake_plate_projection.py -- --test
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import struct
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib.image_pixels import foreground_mask, normalize_normal_rgb
from carve_clearance import carve_object_clearances, check_mesh_clearances


@dataclass(frozen=True)
class BakeConfig:
    src: Path
    plate: Path
    out: Path
    albedo_plate: Path | None = None
    parts: Path | None = None
    foliage: Path | None = None
    out_maps_dir: Path | None = None
    tris: int = 30000
    bake_size: int = 2048
    aux_size: int = 0
    jpeg_quality: int = 88
    samples: int = 12
    height: float | None = None
    auto_orient: bool = False
    front_yaw_deg: float | None = None
    clearance_margin: float = 0.06
    normal_strength: float = 0.78
    ao_strength: float = 0.72
    proj_dot_min: float = 0.30
    proj_dot_full: float = 0.62
    depth_tol: float = 0.06
    edge_erode: int = 6
    match_fallback_palette: bool = False
    reveal_style: str = "stone"
    reveal_texture: Path | None = None
    reveal_bump_strength: float = 0.55
    reveal_grain_scale: float = 11.0


@dataclass(frozen=True)
class OrthoCamera:
    yaw_deg: float
    pitch_deg: float
    scale: float
    cx: float
    cy: float
    width: int
    height: int

    def basis(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        yaw = math.radians(self.yaw_deg)
        pitch = math.radians(self.pitch_deg)
        right = np.array([math.cos(yaw), math.sin(yaw), 0.0], dtype=np.float64)
        forward = np.array(
            [-math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), -math.sin(pitch)],
            dtype=np.float64,
        )
        up = np.cross(right, forward)
        return right, up, forward

    def project(self, xyz: np.ndarray, ratio: float = 1.0) -> np.ndarray:
        right, up, forward = self.basis()
        mat = np.column_stack([right, up, forward])
        q = xyz @ mat
        out = np.empty_like(q, dtype=np.float32)
        out[..., 0] = (self.cx + q[..., 0] * self.scale) * ratio - 0.5
        out[..., 1] = (self.cy - q[..., 1] * self.scale) * ratio - 0.5
        out[..., 2] = q[..., 2]
        return out


def _activate(obj: bpy.types.Object) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _mesh_coords(mesh: bpy.types.Mesh) -> np.ndarray:
    buf = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", buf)
    return buf.reshape(-1, 3)


def _image_to_rgba_u8(img: bpy.types.Image) -> np.ndarray:
    w, h = img.size[0], img.size[1]
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    arr = buf.reshape(h, w, 4)[::-1]
    return np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)


def _image_to_float_rgba(img: bpy.types.Image) -> np.ndarray:
    w, h = img.size[0], img.size[1]
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    return buf.reshape(h, w, 4)[::-1].copy()


def _save_array_image(arr: np.ndarray, path: Path, *, srgb: bool = True, jpeg_quality: int = 91) -> bpy.types.Image:
    h, w = arr.shape[:2]
    if arr.ndim == 2:
        rgba = np.ones((h, w, 4), dtype=np.float32)
        val = arr.astype(np.float32) / 255.0 if arr.dtype == np.uint8 else arr.astype(np.float32)
        rgba[..., 0] = val
        rgba[..., 1] = val
        rgba[..., 2] = val
    elif arr.shape[2] == 3:
        rgba = np.ones((h, w, 4), dtype=np.float32)
        rgba[..., :3] = arr.astype(np.float32) / 255.0 if arr.dtype == np.uint8 else arr.astype(np.float32)
    else:
        rgba = arr.astype(np.float32) / 255.0 if arr.dtype == np.uint8 else arr.astype(np.float32)
    img = bpy.data.images.new(path.stem, width=w, height=h, alpha=(arr.ndim == 3 and arr.shape[2] == 4))
    img.colorspace_settings.name = "sRGB" if srgb else "Non-Color"
    img.pixels.foreach_set(np.ascontiguousarray(rgba[::-1]).ravel())
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        img.file_format = "JPEG"
        bpy.context.scene.render.image_settings.quality = jpeg_quality
    else:
        img.file_format = "PNG"
    img.filepath_raw = str(path)
    img.save()
    return img


def _load_plate_rgba(plate_path: Path) -> np.ndarray:
    img = bpy.data.images.load(str(plate_path), check_existing=False)
    arr = _image_to_rgba_u8(img)
    bpy.data.images.remove(img)
    return arr


def _distance_to_false(mask: np.ndarray, max_dist: int = 8) -> np.ndarray:
    dist = np.where(mask, max_dist, 0).astype(np.int16)
    cur = mask.copy()
    for step in range(1, max_dist + 1):
        padded = np.pad(cur, 1, mode="constant", constant_values=False)
        eroded = (
            padded[1:-1, 1:-1]
            & padded[:-2, 1:-1]
            & padded[2:, 1:-1]
            & padded[1:-1, :-2]
            & padded[1:-1, 2:]
        )
        border = cur & ~eroded
        dist[border] = step
        cur = eroded
        if not cur.any():
            break
    return dist.astype(np.float32)


def _dilate_rgba(arr: np.ndarray, valid: np.ndarray, iters: int = 12) -> np.ndarray:
    out = arr.copy()
    filled = valid.copy()
    for _ in range(iters):
        if filled.all():
            break
        missing = ~filled
        acc = np.zeros_like(out, dtype=np.float32)
        cnt = np.zeros(filled.shape, dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            src_y0 = max(0, -dy)
            src_y1 = out.shape[0] - max(0, dy)
            src_x0 = max(0, -dx)
            src_x1 = out.shape[1] - max(0, dx)
            dst_y0 = max(0, dy)
            dst_y1 = out.shape[0] - max(0, -dy)
            dst_x0 = max(0, dx)
            dst_x1 = out.shape[1] - max(0, -dx)
            m = filled[src_y0:src_y1, src_x0:src_x1]
            acc[dst_y0:dst_y1, dst_x0:dst_x1] += out[src_y0:src_y1, src_x0:src_x1] * m[..., None]
            cnt[dst_y0:dst_y1, dst_x0:dst_x1] += m
        upd = missing & (cnt > 0)
        if not upd.any():
            break
        out[upd] = (acc[upd] / cnt[upd, None]).astype(out.dtype)
        filled[upd] = True
    return out


def _downsample_mask(mask: np.ndarray, out_h: int, out_w: int) -> np.ndarray:
    h, w = mask.shape
    ys = np.clip((np.arange(out_h) * (h / out_h)).astype(np.int32), 0, h - 1)
    xs = np.clip((np.arange(out_w) * (w / out_w)).astype(np.int32), 0, w - 1)
    return mask[ys[:, None], xs[None, :]]


_BARY_SAMPLES = np.array(
    [
        (a / 4.0, b / 4.0, 1.0 - (a + b) / 4.0)
        for a in range(5)
        for b in range(5 - a)
    ],
    dtype=np.float32,
)


def _rasterize_silhouette(xyz: np.ndarray, faces: np.ndarray, cam: OrthoCamera, ratio: float) -> np.ndarray:
    rh = max(8, round(cam.height * ratio))
    rw = max(8, round(cam.width * ratio))
    q = cam.project(xyz, ratio=ratio)
    tris = q[faces]
    pts = np.einsum("sb,tbc->tsc", _BARY_SAMPLES, tris[..., :2]).reshape(-1, 2)
    xs = np.rint(pts[:, 0]).astype(np.int32)
    ys = np.rint(pts[:, 1]).astype(np.int32)
    valid = (xs >= 0) & (xs < rw) & (ys >= 0) & (ys < rh)
    mask = np.zeros((rh, rw), dtype=bool)
    mask[ys[valid], xs[valid]] = True

    span_x = tris[..., 0].max(axis=1) - tris[..., 0].min(axis=1)
    span_y = tris[..., 1].max(axis=1) - tris[..., 1].min(axis=1)
    big = np.flatnonzero((span_x > 3.5) | (span_y > 3.5))
    for i in big:
        t = tris[i]
        x0 = max(0, int(math.floor(float(t[:, 0].min()))))
        x1 = min(rw - 1, int(math.ceil(float(t[:, 0].max()))))
        y0 = max(0, int(math.floor(float(t[:, 1].min()))))
        y1 = min(rh - 1, int(math.ceil(float(t[:, 1].max()))))
        if x1 < x0 or y1 < y0:
            continue
        ax, ay = float(t[0, 0]), float(t[0, 1])
        abx, aby = float(t[1, 0]) - ax, float(t[1, 1]) - ay
        acx, acy = float(t[2, 0]) - ax, float(t[2, 1]) - ay
        det = abx * acy - acx * aby
        if abs(det) < 1e-8:
            continue
        gx = np.arange(x0, x1 + 1, dtype=np.float32)[None, :]
        gy = np.arange(y0, y1 + 1, dtype=np.float32)[:, None]
        wb = ((gx - ax) * acy - (gy - ay) * acx) / det
        wc = (abx * (gy - ay) - aby * (gx - ax)) / det
        mask[y0 : y1 + 1, x0 : x1 + 1] |= (wb >= -1e-4) & (wc >= -1e-4) & (wb + wc <= 1.0001)
    return mask


def _register_camera(lp: bpy.types.Object, plate_mask: np.ndarray) -> tuple[OrthoCamera, float]:
    h, w = plate_mask.shape
    ys, xs = np.nonzero(plate_mask)
    if len(xs) == 0:
        raise ValueError("Plate foreground mask is empty; cannot register orthographic camera.")
    px0, px1 = float(xs.min()), float(xs.max())
    py0, py1 = float(ys.min()), float(ys.max())
    pw, ph = max(1.0, px1 - px0), max(1.0, py1 - py0)

    proxy = lp.copy()
    proxy.data = lp.data.copy()
    bpy.context.collection.objects.link(proxy)
    _activate(proxy)
    if len(proxy.data.polygons) > 3500:
        dec = proxy.modifiers.new("RegProxy", "DECIMATE")
        dec.ratio = 3500.0 / len(proxy.data.polygons)
        bpy.ops.object.modifier_apply(modifier=dec.name)
    tri = proxy.modifiers.new("RegTri", "TRIANGULATE")
    bpy.ops.object.modifier_apply(modifier=tri.name)
    xyz = _mesh_coords(proxy.data)
    faces = np.array([p.vertices[:] for p in proxy.data.polygons], dtype=np.int32)
    bpy.data.objects.remove(proxy, do_unlink=True)

    mx0, mx1 = float(xyz[:, 0].min()), float(xyz[:, 0].max())
    mz0, mz1 = float(xyz[:, 2].min()), float(xyz[:, 2].max())
    mw, mh = max(1e-4, mx1 - mx0), max(1e-4, mz1 - mz0)
    init_scale = min(pw / mw, ph / mh)
    init_cx = 0.5 * (px0 + px1) - 0.5 * (mx0 + mx1) * init_scale
    init_cy = 0.5 * (py0 + py1) + 0.5 * (mz0 + mz1) * init_scale

    ratio = min(1.0, 160.0 / max(w, h))
    rh, rw = max(8, round(h * ratio)), max(8, round(w * ratio))
    ref_small = _downsample_mask(plate_mask, rh, rw)

    def iou_for(yaw: float, pitch: float, scale: float, cx: float, cy: float) -> float:
        cam = OrthoCamera(yaw, pitch, scale, cx, cy, w, h)
        m = _rasterize_silhouette(xyz, faces, cam, ratio)
        union = int(np.count_nonzero(m | ref_small))
        return float(np.count_nonzero(m & ref_small)) / max(1, union)

    best = [0.0, 0.0, init_scale, init_cx, init_cy]
    best_iou = iou_for(*best)
    for yaw in (-3.0, -1.5, 0.0, 1.5, 3.0):
        for pitch in (-1.5, 0.0, 1.5, 3.0):
            s = iou_for(yaw, pitch, best[2], best[3], best[4])
            if s > best_iou:
                best_iou = s
                best[0], best[1] = yaw, pitch

    bounds = [(-3.5, 3.5), (-2.0, 4.5), (init_scale * 0.72, init_scale * 1.35), (0.0, float(w)), (0.0, float(h))]
    steps = [1.2, 1.2, init_scale * 0.04, w * 0.018, h * 0.018]
    for _ in range(5):
        improved = False
        for dim in range(5):
            for sign in (-1.0, 1.0):
                cand = list(best)
                cand[dim] = max(bounds[dim][0], min(bounds[dim][1], cand[dim] + sign * steps[dim]))
                s = iou_for(*cand)
                if s > best_iou + 1e-5:
                    best_iou = s
                    best = cand
                    improved = True
        if not improved:
            steps = [st * 0.5 for st in steps]

    cam = OrthoCamera(best[0], best[1], best[2], best[3], best[4], w, h)
    return cam, best_iou


def _bilinear_sample(arr: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
    h, w = arr.shape[:2]
    x = np.clip(px, 0.0, w - 1.001)
    y = np.clip(py, 0.0, h - 1.001)
    ix = np.floor(x).astype(np.int32)
    iy = np.floor(y).astype(np.int32)
    fx = (x - ix)[..., None]
    fy = (y - iy)[..., None]
    c00 = arr[iy, ix].astype(np.float32)
    c10 = arr[iy, ix + 1].astype(np.float32)
    c01 = arr[iy + 1, ix].astype(np.float32)
    c11 = arr[iy + 1, ix + 1].astype(np.float32)
    return (1.0 - fy) * ((1.0 - fx) * c00 + fx * c10) + fy * ((1.0 - fx) * c01 + fx * c11)


def _setup_cycles(samples: int) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.render.bake.margin = 10
    scene.render.bake.margin_type = "EXTEND"


def _bake_emit_pass(obj: bpy.types.Object, size: int, node_builder, *, float_buffer: bool = True) -> np.ndarray:
    orig_mats = list(obj.data.materials)
    mat = bpy.data.materials.new("__emit_bake")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    node_builder(nt, emit)
    img = bpy.data.images.new("__emit_target", width=size, height=size, alpha=False, float_buffer=float_buffer)
    img.colorspace_settings.name = "Non-Color"
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    nt.nodes.active = tex

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    scene = bpy.context.scene
    old_s2a = scene.render.bake.use_selected_to_active
    old_samples = scene.cycles.samples
    old_margin = scene.render.bake.margin
    scene.render.bake.use_selected_to_active = False
    scene.cycles.samples = 1
    scene.render.bake.margin = 0
    _activate(obj)
    bpy.ops.object.bake(type="EMIT")
    scene.render.bake.use_selected_to_active = old_s2a
    scene.cycles.samples = old_samples
    scene.render.bake.margin = old_margin

    arr = _image_to_float_rgba(img)
    bpy.data.images.remove(img)
    obj.data.materials.clear()
    for m in orig_mats:
        obj.data.materials.append(m)
    bpy.data.materials.remove(mat)
    return arr


def _render_ortho_depth(obj: bpy.types.Object, cam: OrthoCamera, tmp_dir: Path) -> np.ndarray:
    scene = bpy.context.scene
    right, up, forward = cam.basis()
    center = right * ((cam.width * 0.5 - cam.cx) / cam.scale) + up * ((cam.cy - cam.height * 0.5) / cam.scale)
    cam_dist = 25.0
    cam_pos = center - forward * cam_dist

    cam_data = bpy.data.cameras.new("__proj_cam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(cam.width, cam.height) / cam.scale
    cam_data.clip_start = 0.05
    cam_data.clip_end = 100.0
    cam_obj = bpy.data.objects.new("__proj_cam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = Vector(cam_pos.tolist())
    # Align local +X=right, +Y=up, -Z=forward so Blender camera axes match OrthoCamera exactly.
    rot = Matrix(
        (
            (right[0], up[0], -forward[0], 0.0),
            (right[1], up[1], -forward[1], 0.0),
            (right[2], up[2], -forward[2], 0.0),
            (0.0, 0.0, 0.0, 1.0),
        )
    )
    cam_obj.matrix_world = Matrix.Translation(cam_obj.location) @ rot
    old_cam = scene.camera
    scene.camera = cam_obj

    orig_mats = list(obj.data.materials)
    depth_mat = bpy.data.materials.new("__depth_mat")
    depth_mat.use_nodes = True
    nt = depth_mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    cdata = nt.nodes.new("ShaderNodeCameraData")
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    nt.links.new(cdata.outputs["View Z Depth"], comb.inputs["X"])
    nt.links.new(cdata.outputs["View Z Depth"], comb.inputs["Y"])
    nt.links.new(cdata.outputs["View Z Depth"], comb.inputs["Z"])
    nt.links.new(comb.outputs["Vector"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    obj.data.materials.clear()
    obj.data.materials.append(depth_mat)

    old_world = scene.world
    w_bg = bpy.data.worlds.new("__depth_world")
    w_bg.use_nodes = True
    bg = w_bg.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (1e5, 1e5, 1e5, 1.0)
        bg.inputs["Strength"].default_value = 1.0
    scene.world = w_bg

    old_res = (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage)
    old_fmt = scene.render.image_settings.file_format
    old_depth = scene.render.image_settings.color_depth
    old_samples = scene.cycles.samples
    old_filter = scene.cycles.pixel_filter_type
    scene.render.resolution_x = cam.width
    scene.render.resolution_y = cam.height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    scene.cycles.samples = 1
    scene.cycles.pixel_filter_type = "BOX"
    exr_path = tmp_dir / "ortho_depth.exr"
    scene.render.filepath = str(exr_path)
    bpy.ops.render.render(write_still=True)

    img = bpy.data.images.load(str(exr_path), check_existing=False)
    depth_view = _image_to_float_rgba(img)[..., 0]
    bpy.data.images.remove(img)

    scene.camera = old_cam
    scene.world = old_world
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = old_res
    scene.render.image_settings.file_format = old_fmt
    scene.render.image_settings.color_depth = old_depth
    scene.cycles.samples = old_samples
    scene.cycles.pixel_filter_type = old_filter
    obj.data.materials.clear()
    for m in orig_mats:
        obj.data.materials.append(m)
    bpy.data.materials.remove(depth_mat)
    bpy.data.objects.remove(cam_obj, do_unlink=True)
    bpy.data.worlds.remove(w_bg)

    # Convert camera view-Z depth back to world projection depth along `forward`.
    cam_origin_depth = float(cam_pos @ forward)
    return depth_view + cam_origin_depth


def _srgb_f32_to_lab(rgb_f32: np.ndarray) -> np.ndarray:
    """Convert float32 sRGB [0..255] (..., 3) to CIE L*a*b* (D65)."""
    srgb = np.clip(rgb_f32 / 255.0, 0.0, 1.0)
    lin = np.where(srgb <= 0.04045, srgb / 12.92, np.power((srgb + 0.055) / 1.055, 2.4))
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def _f(t: np.ndarray) -> np.ndarray:
        return np.where(t > eps, np.cbrt(np.maximum(t, 0.0)), (kappa * t + 16.0) / 116.0)

    fx, fy, fz = _f(x), _f(y), _f(z)
    return np.stack((116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)), axis=-1).astype(np.float32)


def _lab_to_srgb_f32(lab: np.ndarray) -> np.ndarray:
    """Convert CIE L*a*b* (..., 3) to float32 sRGB [0..255] (D65)."""
    L, a, b_ch = lab[..., 0], lab[..., 1], lab[..., 2]
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b_ch / 200.0
    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def _finv(t: np.ndarray) -> np.ndarray:
        t3 = t * t * t
        return np.where(t3 > eps, t3, (116.0 * t - 16.0) / kappa)

    x = _finv(fx) * 0.95047
    y = _finv(fy)
    z = _finv(fz) * 1.08883
    r = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    g = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    b = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z
    lin = np.clip(np.stack((r, g, b), axis=-1), 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)
    return np.clip(srgb * 255.0, 0.0, 255.0).astype(np.float32)


def _transfer_fallback_lab_palette(
    src_rgb: np.ndarray,
    plate_rgb: np.ndarray,
    proj_w: np.ndarray,
    valid_mask: np.ndarray,
) -> tuple[np.ndarray, dict]:
    """Match unprojected source diffuse LAB distribution to the locked plate using 2 luminance bands.

    Eliminates generator tint drift on unseen tops/sides/backs (e.g., tinted snow or shifted wood/stone)
    while keeping light and dark material zones calibrated independently.
    """
    ov = valid_mask & (proj_w > 0.65)
    if int(np.count_nonzero(ov)) < 128:
        return src_rgb, {"applied": False, "overlap_texels": int(np.count_nonzero(ov))}

    src_lab = _srgb_f32_to_lab(src_rgb)
    plt_lab = _srgb_f32_to_lab(plate_rgb)
    src_ov = src_lab[ov]
    plt_ov = plt_lab[ov]
    l_med = float(np.median(src_ov[:, 0]))
    l_std = max(4.0, float(src_ov[:, 0].std()))

    def _fit_band(sel: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if int(np.count_nonzero(sel)) < 64:
            s_sub, p_sub = src_ov, plt_ov
        else:
            s_sub, p_sub = src_ov[sel], plt_ov[sel]
        s_mu = s_sub.mean(axis=0)
        p_mu = p_sub.mean(axis=0)
        s_sd = np.maximum(1.5, s_sub.std(axis=0))
        p_sd = np.maximum(1.5, p_sub.std(axis=0))
        gain = np.clip(p_sd / s_sd, 0.45, 1.85)
        return s_mu, p_mu, gain

    lo_sel = src_ov[:, 0] <= l_med
    hi_sel = src_ov[:, 0] > l_med
    lo_sm, lo_pm, lo_g = _fit_band(lo_sel)
    hi_sm, hi_pm, hi_g = _fit_band(hi_sel)

    lab_lo = (src_lab - lo_sm) * lo_g + lo_pm
    lab_hi = (src_lab - hi_sm) * hi_g + hi_pm
    w_hi = 1.0 / (1.0 + np.exp(-np.clip((src_lab[..., 0] - l_med) / (0.28 * l_std), -12.0, 12.0)))
    matched_lab = lab_lo + w_hi[..., None] * (lab_hi - lab_lo)
    matched_lab[..., 0] = np.clip(matched_lab[..., 0], 0.0, 100.0)
    matched_rgb = _lab_to_srgb_f32(matched_lab)
    out = np.where(valid_mask[..., None], matched_rgb, src_rgb)
    return out, {
        "applied": True,
        "overlap_texels": int(np.count_nonzero(ov)),
        "l_split": round(l_med, 2),
        "lo_shift_lab": [round(float(v), 2) for v in (lo_pm - lo_sm)],
        "hi_shift_lab": [round(float(v), 2) for v in (hi_pm - hi_sm)],
    }


def _score_cardinal_yaw_workbench(
    hp: bpy.types.Object,
    plate_rgba: np.ndarray,
    plate_mask: np.ndarray,
) -> tuple[float, dict]:
    """Choose best cardinal Z yaw (0/90/180/270) using silhouette IoU + flat-texture LAB correlation."""
    ph, pw = plate_mask.shape
    ys_m, xs_m = np.nonzero(plate_mask)
    px0, px1 = float(xs_m.min()), float(xs_m.max())
    py0, py1 = float(ys_m.min()), float(ys_m.max())
    ratio = min(1.0, 144.0 / max(pw, ph))
    rw, rh = max(16, round(pw * ratio)), max(16, round(ph * ratio))

    ref_small_mask = _downsample_mask(plate_mask, rh, rw)
    yi = np.clip(np.rint(np.linspace(0, ph - 1, rh)).astype(np.int32), 0, ph - 1)
    xi = np.clip(np.rint(np.linspace(0, pw - 1, rw)).astype(np.int32), 0, pw - 1)
    ref_small_lab = _srgb_f32_to_lab(plate_rgba[np.ix_(yi, xi, np.arange(3))].astype(np.float32))

    scene = bpy.context.scene
    old_engine = scene.render.engine
    old_res = (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage)
    old_trans = scene.render.film_transparent
    old_cam = scene.camera
    old_fmt = scene.render.image_settings.file_format
    old_mode = scene.render.image_settings.color_mode
    old_light = scene.display.shading.light
    old_ctype = scene.display.shading.color_type

    probe = hp.copy()
    probe.data = hp.data.copy()
    bpy.context.collection.objects.link(probe)
    probe.rotation_mode = "XYZ"
    hp.hide_render = True

    cam_d = bpy.data.cameras.new("__yaw_probe_cam")
    cam_d.type = "ORTHO"
    cam_o = bpy.data.objects.new("__yaw_probe_cam", cam_d)
    bpy.context.collection.objects.link(cam_o)
    scene.camera = cam_o
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "FLAT"
    scene.display.shading.color_type = "TEXTURE" if len(probe.data.materials) > 0 else "SINGLE"
    scene.render.film_transparent = True
    scene.render.resolution_x = rw
    scene.render.resolution_y = rh
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"

    xyz_base = _mesh_coords(probe.data)
    scores: dict[str, dict] = {}
    best_deg = 0.0
    best_score = -1.0

    with tempfile.TemporaryDirectory() as tmp_s:
        tmp_png = Path(tmp_s) / "probe.png"
        for deg in (0.0, 90.0, 180.0, 270.0):
            c_a, s_a = math.cos(math.radians(deg)), math.sin(math.radians(deg))
            rx = xyz_base[:, 0] * c_a - xyz_base[:, 1] * s_a
            ry = xyz_base[:, 0] * s_a + xyz_base[:, 1] * c_a
            rz = xyz_base[:, 2]
            mx0, mx1 = float(rx.min()), float(rx.max())
            my0, my1 = float(ry.min()), float(ry.max())
            mz0, mz1 = float(rz.min()), float(rz.max())
            sc = min((px1 - px0) / max(1e-4, mx1 - mx0), (py1 - py0) / max(1e-4, mz1 - mz0))
            cx = 0.5 * (px0 + px1) - 0.5 * (mx0 + mx1) * sc
            cy = 0.5 * (py0 + py1) + 0.5 * (mz0 + mz1) * sc

            # Position orthographic camera so projected mesh matches the fitted plate box
            cam_d.ortho_scale = max(pw, ph) / max(1e-4, sc)
            cam_x = (pw * 0.5 - cx) / max(1e-4, sc)
            cam_z = (cy - ph * 0.5) / max(1e-4, sc)
            cam_o.location = (cam_x, my0 - max(2.0, (my1 - my0) * 3.0), cam_z)
            cam_o.rotation_euler = (math.radians(90.0), 0.0, 0.0)
            probe.rotation_euler = (0.0, 0.0, math.radians(deg))

            scene.render.filepath = str(tmp_png)
            bpy.ops.render.render(write_still=True)
            img = bpy.data.images.load(str(tmp_png), check_existing=False)
            rgba = _image_to_rgba_u8(img)
            bpy.data.images.remove(img)

            m = rgba[..., 3] > 64
            inter = m & ref_small_mask
            uni = m | ref_small_mask
            sil_iou = float(np.count_nonzero(inter)) / max(1, int(np.count_nonzero(uni)))
            color_sim = 0.0
            if int(np.count_nonzero(inter)) >= 16:
                ren_lab = _srgb_f32_to_lab(rgba[..., :3].astype(np.float32))
                # Normalize luminance per image before LAB delta so lighting level does not dominate spatial layout
                r_l = ren_lab[inter, 0]
                p_l = ref_small_lab[inter, 0]
                r_l_norm = (r_l - r_l.mean()) / max(2.0, r_l.std())
                p_l_norm = (p_l - p_l.mean()) / max(2.0, p_l.std())
                l_corr = float(np.clip(np.mean(r_l_norm * p_l_norm), -1.0, 1.0))
                ab_de = float(np.linalg.norm(ren_lab[inter, 1:] - ref_small_lab[inter, 1:], axis=1).mean())
                ab_sim = max(0.0, 1.0 - ab_de / 55.0)
                color_sim = 0.65 * (0.5 * (l_corr + 1.0)) + 0.35 * ab_sim

            total = 0.55 * sil_iou + 0.45 * color_sim
            scores[str(int(deg))] = {
                "sil_iou": round(sil_iou, 4),
                "color_sim": round(color_sim, 4),
                "score": round(total, 4),
            }
            if total > best_score:
                best_score = total
                best_deg = deg

    bpy.data.objects.remove(probe, do_unlink=True)
    bpy.data.objects.remove(cam_o, do_unlink=True)
    bpy.data.cameras.remove(cam_d)
    hp.hide_render = False
    scene.render.engine = old_engine
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = old_res
    scene.render.film_transparent = old_trans
    scene.camera = old_cam
    scene.render.image_settings.file_format = old_fmt
    scene.render.image_settings.color_mode = old_mode
    scene.display.shading.light = old_light
    scene.display.shading.color_type = old_ctype
    return best_deg, scores


def _resize_u8_image(arr: np.ndarray, out_size: int, *, normal_map: bool = False) -> np.ndarray:
    """Bilinearly resize a square HxWxC (or HxW) uint8 array with pure NumPy."""
    h, w = arr.shape[:2]
    if h == out_size and w == out_size:
        return arr
    ys = np.linspace(0.0, h - 1.0, out_size, dtype=np.float32)
    xs = np.linspace(0.0, w - 1.0, out_size, dtype=np.float32)
    gy, gx = np.meshgrid(ys, xs, indexing="ij")
    if arr.ndim == 2:
        sampled = _bilinear_sample(arr[..., None], gx, gy)[..., 0]
    else:
        sampled = _bilinear_sample(arr, gx, gy)
    if normal_map:
        sampled = normalize_normal_rgb(sampled / 255.0) * 255.0
    return np.clip(np.rint(sampled), 0, 255).astype(np.uint8)


def _bake_reveal_surface(
    lp: bpy.types.Object,
    size: int,
    host_rgb_srgb: np.ndarray,
    grain_scale: float,
    bump_strength: float,
    reveal_style: str = "stone",
    reveal_texture: Path | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Bake host-matched procedural (stone/paper/wood/smooth) or tiled-texture reveal diffuse, bump normal, and real tunnel AO."""
    host_lin = np.power(np.clip(host_rgb_srgb / 255.0, 0.0, 1.0), 2.2)
    style = (reveal_style or "stone").lower()
    if style == "paper":
        dark = np.clip(host_lin * 0.84, 0.0, 1.0)
        mid = np.clip(host_lin * 0.98, 0.0, 1.0)
        light = np.clip(host_lin * 1.12, 0.0, 1.0)
    elif style == "smooth":
        dark = np.clip(host_lin * 0.92, 0.0, 1.0)
        mid = np.clip(host_lin * 1.00, 0.0, 1.0)
        light = np.clip(host_lin * 1.06, 0.0, 1.0)
    else:
        dark = np.clip(host_lin * 0.56, 0.0, 1.0)
        mid = np.clip(host_lin * 0.94, 0.0, 1.0)
        light = np.clip(host_lin * 1.26, 0.0, 1.0)

    orig_mats = list(lp.data.materials)
    mat = bpy.data.materials.new("__reveal_synth")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.92 if style == "paper" else 0.86
    bsdf.inputs["Metallic"].default_value = 0.0

    tc = nt.nodes.new("ShaderNodeTexCoord")
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = bump_strength * (0.45 if style == "paper" else 0.22 if style == "smooth" else 1.0)
    bump.inputs["Distance"].default_value = 0.008 if style in ("paper", "smooth") else 0.018

    if reveal_texture is not None and reveal_texture.is_file():
        t_ext = nt.nodes.new("ShaderNodeTexImage")
        t_ext.image = bpy.data.images.load(str(reveal_texture), check_existing=False)
        t_ext.image.colorspace_settings.name = "sRGB"
        t_ext.projection = "BOX"
        t_ext.projection_blend = 0.25
        mp_t = nt.nodes.new("ShaderNodeMapping")
        mp_t.inputs["Scale"].default_value = (1.6, 1.6, 1.6)
        nt.links.new(tc.outputs["Object"], mp_t.inputs["Vector"])
        nt.links.new(mp_t.outputs["Vector"], t_ext.inputs["Vector"])
        nt.links.new(t_ext.outputs["Color"], bsdf.inputs["Base Color"])
        bw = nt.nodes.new("ShaderNodeRGBToBW")
        nt.links.new(t_ext.outputs["Color"], bw.inputs["Color"])
        nt.links.new(bw.outputs["Val"], bump.inputs["Height"])
    elif style == "paper":
        # Fine isotropic cold-press paper tooth + elongated fibrous strands (zero Voronoi cobble cracks)
        mp_fib = nt.nodes.new("ShaderNodeMapping")
        mp_fib.inputs["Scale"].default_value = (grain_scale * 0.8, grain_scale * 4.5, grain_scale * 1.4)
        nt.links.new(tc.outputs["Object"], mp_fib.inputs["Vector"])
        n_tooth = nt.nodes.new("ShaderNodeTexNoise")
        n_tooth.inputs["Scale"].default_value = grain_scale * 5.2
        n_tooth.inputs["Detail"].default_value = 6.0
        n_tooth.inputs["Roughness"].default_value = 0.68
        nt.links.new(tc.outputs["Object"], n_tooth.inputs["Vector"])
        n_fib = nt.nodes.new("ShaderNodeTexNoise")
        n_fib.inputs["Scale"].default_value = grain_scale * 1.4
        n_fib.inputs["Detail"].default_value = 5.0
        n_fib.inputs["Roughness"].default_value = 0.55
        nt.links.new(mp_fib.outputs["Vector"], n_fib.inputs["Vector"])
        mix_h = nt.nodes.new("ShaderNodeMath")
        mix_h.operation = "MULTIPLY_ADD"
        mix_h.inputs[1].default_value = 0.72
        nt.links.new(n_tooth.outputs["Fac"], mix_h.inputs[0])
        nt.links.new(n_fib.outputs["Fac"], mix_h.inputs[2])
        ramp_col = nt.nodes.new("ShaderNodeValToRGB")
        ramp_col.color_ramp.elements[0].position = 0.25
        ramp_col.color_ramp.elements[0].color = (float(dark[0]), float(dark[1]), float(dark[2]), 1.0)
        el_mid = ramp_col.color_ramp.elements.new(0.65)
        el_mid.color = (float(mid[0]), float(mid[1]), float(mid[2]), 1.0)
        ramp_col.color_ramp.elements[2].position = 0.92
        ramp_col.color_ramp.elements[2].color = (float(light[0]), float(light[1]), float(light[2]), 1.0)
        nt.links.new(mix_h.outputs["Value"], ramp_col.inputs["Fac"])
        nt.links.new(ramp_col.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(mix_h.outputs["Value"], bump.inputs["Height"])
    elif style == "wood":
        mp_w = nt.nodes.new("ShaderNodeMapping")
        mp_w.inputs["Scale"].default_value = (grain_scale * 0.6, grain_scale * 0.6, grain_scale * 3.8)
        nt.links.new(tc.outputs["Object"], mp_w.inputs["Vector"])
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.wave_type = "BANDS"
        wave.inputs["Scale"].default_value = grain_scale * 0.45
        wave.inputs["Distortion"].default_value = 5.5
        wave.inputs["Detail"].default_value = 4.0
        nt.links.new(mp_w.outputs["Vector"], wave.inputs["Vector"])
        ramp_col = nt.nodes.new("ShaderNodeValToRGB")
        ramp_col.color_ramp.elements[0].position = 0.20
        ramp_col.color_ramp.elements[0].color = (float(dark[0]), float(dark[1]), float(dark[2]), 1.0)
        el_mid = ramp_col.color_ramp.elements.new(0.55)
        el_mid.color = (float(mid[0]), float(mid[1]), float(mid[2]), 1.0)
        ramp_col.color_ramp.elements[2].position = 0.88
        ramp_col.color_ramp.elements[2].color = (float(light[0]), float(light[1]), float(light[2]), 1.0)
        nt.links.new(wave.outputs["Fac"], ramp_col.inputs["Fac"])
        nt.links.new(ramp_col.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(wave.outputs["Fac"], bump.inputs["Height"])
    elif style == "smooth":
        n_soft = nt.nodes.new("ShaderNodeTexNoise")
        n_soft.inputs["Scale"].default_value = grain_scale * 3.0
        n_soft.inputs["Detail"].default_value = 3.0
        nt.links.new(tc.outputs["Object"], n_soft.inputs["Vector"])
        ramp_col = nt.nodes.new("ShaderNodeValToRGB")
        ramp_col.color_ramp.elements[0].position = 0.25
        ramp_col.color_ramp.elements[0].color = (float(dark[0]), float(dark[1]), float(dark[2]), 1.0)
        ramp_col.color_ramp.elements[1].position = 0.80
        ramp_col.color_ramp.elements[1].color = (float(light[0]), float(light[1]), float(light[2]), 1.0)
        nt.links.new(n_soft.outputs["Fac"], ramp_col.inputs["Fac"])
        nt.links.new(ramp_col.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(n_soft.outputs["Fac"], bump.inputs["Height"])
    else:
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Scale"].default_value = (1.0, 1.0, 2.2)
        nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])

        n_coarse = nt.nodes.new("ShaderNodeTexNoise")
        n_coarse.inputs["Scale"].default_value = grain_scale * 0.55
        n_coarse.inputs["Detail"].default_value = 7.0
        n_coarse.inputs["Roughness"].default_value = 0.65
        nt.links.new(mp.outputs["Vector"], n_coarse.inputs["Vector"])

        n_fine = nt.nodes.new("ShaderNodeTexNoise")
        n_fine.inputs["Scale"].default_value = grain_scale * 2.4
        n_fine.inputs["Detail"].default_value = 6.0
        n_fine.inputs["Roughness"].default_value = 0.72
        nt.links.new(tc.outputs["Object"], n_fine.inputs["Vector"])

        vor = nt.nodes.new("ShaderNodeTexVoronoi")
        vor.feature = "DISTANCE_TO_EDGE"
        vor.inputs["Scale"].default_value = grain_scale * 0.45
        nt.links.new(mp.outputs["Vector"], vor.inputs["Vector"])

        mix_h = nt.nodes.new("ShaderNodeMath")
        mix_h.operation = "MULTIPLY_ADD"
        mix_h.inputs[1].default_value = 0.65
        nt.links.new(n_coarse.outputs["Fac"], mix_h.inputs[0])
        nt.links.new(n_fine.outputs["Fac"], mix_h.inputs[2])

        mix_v = nt.nodes.new("ShaderNodeMath")
        mix_v.operation = "MULTIPLY"
        nt.links.new(mix_h.outputs["Value"], mix_v.inputs[0])
        ramp_edge = nt.nodes.new("ShaderNodeValToRGB")
        ramp_edge.color_ramp.elements[0].position = 0.0
        ramp_edge.color_ramp.elements[0].color = (0.58, 0.58, 0.58, 1.0)
        ramp_edge.color_ramp.elements[1].position = 0.14
        ramp_edge.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
        nt.links.new(vor.outputs["Distance"], ramp_edge.inputs["Fac"])
        nt.links.new(ramp_edge.outputs["Color"], mix_v.inputs[1])

        ramp_col = nt.nodes.new("ShaderNodeValToRGB")
        ramp_col.color_ramp.elements[0].position = 0.20
        ramp_col.color_ramp.elements[0].color = (float(dark[0]), float(dark[1]), float(dark[2]), 1.0)
        el_mid = ramp_col.color_ramp.elements.new(0.55)
        el_mid.color = (float(mid[0]), float(mid[1]), float(mid[2]), 1.0)
        ramp_col.color_ramp.elements[2].position = 0.88
        ramp_col.color_ramp.elements[2].color = (float(light[0]), float(light[1]), float(light[2]), 1.0)
        nt.links.new(mix_v.outputs["Value"], ramp_col.inputs["Fac"])
        nt.links.new(ramp_col.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(mix_v.outputs["Value"], bump.inputs["Height"])

    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    lp.data.materials.clear()
    lp.data.materials.append(mat)
    scene = bpy.context.scene
    old_s2a = scene.render.bake.use_selected_to_active
    scene.render.bake.use_selected_to_active = False
    _activate(lp)

    tex = nt.nodes.new("ShaderNodeTexImage")
    nt.nodes.active = tex
    results: dict[str, np.ndarray] = {}
    for key, kind, is_srgb in (("albedo", "DIFFUSE", True), ("normal", "NORMAL", False), ("ao", "AO", False)):
        img = bpy.data.images.new(f"__rev_{key}", width=size, height=size, alpha=False)
        img.colorspace_settings.name = "sRGB" if is_srgb else "Non-Color"
        tex.image = img
        scene.render.bake.use_pass_direct = False
        scene.render.bake.use_pass_indirect = False
        scene.render.bake.use_pass_color = True
        bpy.ops.object.bake(type=kind)
        results[key] = _image_to_rgba_u8(img)[..., :3]
        bpy.data.images.remove(img)

    scene.render.bake.use_selected_to_active = old_s2a
    lp.data.materials.clear()
    for m in orig_mats:
        lp.data.materials.append(m)
    bpy.data.materials.remove(mat)
    return results["albedo"], results["normal"], results["ao"][..., 0]


def _bake_reveal_mask(lp: bpy.types.Object, reveal_poly_mask: np.ndarray, size: int) -> np.ndarray:
    orig_mats = list(lp.data.materials)
    mat_off = bpy.data.materials.new("__rev_mask_0")
    mat_off.use_nodes = True
    nt0 = mat_off.node_tree
    nt0.nodes.clear()
    o0 = nt0.nodes.new("ShaderNodeOutputMaterial")
    e0 = nt0.nodes.new("ShaderNodeEmission")
    e0.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    nt0.links.new(e0.outputs["Emission"], o0.inputs["Surface"])

    mat_on = bpy.data.materials.new("__rev_mask_1")
    mat_on.use_nodes = True
    nt1 = mat_on.node_tree
    nt1.nodes.clear()
    o1 = nt1.nodes.new("ShaderNodeOutputMaterial")
    e1 = nt1.nodes.new("ShaderNodeEmission")
    e1.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    nt1.links.new(e1.outputs["Emission"], o1.inputs["Surface"])

    img = bpy.data.images.new("__rev_mask_img", width=size, height=size, alpha=False, float_buffer=False)
    img.colorspace_settings.name = "Non-Color"
    for nt in (nt0, nt1):
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = img
        nt.nodes.active = t

    lp.data.materials.clear()
    lp.data.materials.append(mat_off)
    lp.data.materials.append(mat_on)
    lp.data.polygons.foreach_set("material_index", reveal_poly_mask.astype(np.int32))

    scene = bpy.context.scene
    old_s2a = scene.render.bake.use_selected_to_active
    old_samples = scene.cycles.samples
    old_margin = scene.render.bake.margin
    scene.render.bake.use_selected_to_active = False
    scene.cycles.samples = 1
    scene.render.bake.margin = 0
    _activate(lp)
    bpy.ops.object.bake(type="EMIT")
    scene.render.bake.use_selected_to_active = old_s2a
    scene.cycles.samples = old_samples
    scene.render.bake.margin = old_margin

    mask = _image_to_rgba_u8(img)[..., 0] > 127
    bpy.data.images.remove(img)
    lp.data.materials.clear()
    for m in orig_mats:
        lp.data.materials.append(m)
    bpy.data.materials.remove(mat_off)
    bpy.data.materials.remove(mat_on)
    return mask


def _add_foliage_cards(
    lp: bpy.types.Object,
    plate_rgba: np.ndarray,
    plate_mask: np.ndarray,
    cam: OrthoCamera,
    spec: dict,
    out_atlas: Path,
) -> dict:
    """Replace opaque foliage faces in a plate region with double-sided alpha-cutout cards."""
    x0, y0, x1, y1 = [int(v) for v in spec["region_px"]]
    crops = spec["sprig_crops"]
    card_count = int(spec.get("card_count", 320))
    seed = int(spec.get("seed", 101))
    rng = np.random.default_rng(seed)

    max_cw = max(int(c["box"][2]) for c in crops)
    max_ch = max(int(c["box"][3]) for c in crops)
    cell_w = max_cw + 8
    atlas_h = max(64, max_ch + 8)
    atlas_w = cell_w * len(crops)
    atlas = np.zeros((atlas_h, atlas_w, 4), dtype=np.uint8)
    crop_rects: list[tuple[int, int, int, int]] = []
    for idx, crop in enumerate(crops):
        cx, cy, cw, ch = [int(v) for v in crop["box"]]
        patch = plate_rgba[cy : cy + ch, cx : cx + cw]
        valid = plate_mask[cy : cy + ch, cx : cx + cw]
        dilated = _dilate_rgba(patch[..., :3], valid, iters=6)
        ax, ay = idx * cell_w + 4, 4
        atlas[ay : ay + ch, ax : ax + cw, :3] = dilated
        atlas[ay : ay + ch, ax : ax + cw, 3] = np.where(valid, 255, 0).astype(np.uint8)
        crop_rects.append((ax, ay, cw, ch))
    _save_array_image(atlas, out_atlas, srgb=True)

    xyz = _mesh_coords(lp.data)
    face_centers = np.array([xyz[list(p.vertices)].mean(axis=0) for p in lp.data.polygons], dtype=np.float32)
    q = cam.project(face_centers, ratio=1.0)
    in_region = (q[:, 0] >= x0) & (q[:, 0] <= x1) & (q[:, 1] >= y0) & (q[:, 1] <= y1)
    anchor_q = q[in_region]
    if len(anchor_q) == 0:
        return {"dropped_faces": 0, "card_tris": 0}

    drop_faces = np.flatnonzero(in_region) if spec.get("drop_region_faces", False) else np.array([], dtype=np.int32)
    if len(drop_faces) > 0:
        bm = bmesh.new()
        bm.from_mesh(lp.data)
        bm.faces.ensure_lookup_table()
        bmesh.ops.delete(bm, geom=[bm.faces[int(i)] for i in drop_faces], context="FACES")
        bm.to_mesh(lp.data)
        bm.free()

    sub_mask = plate_mask[y0:y1, x0:x1]
    yy, xx = np.nonzero(sub_mask)
    if len(xx) == 0:
        return {"dropped_faces": int(len(drop_faces)), "card_tris": 0}

    right, up, forward = cam.basis()
    basis_t = np.column_stack([right, up, forward]).T
    corners = np.array([[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5]], dtype=np.float32)
    uv_corners = np.array([[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]], dtype=np.float32)
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    uvs: list[tuple[float, float]] = []

    for _ in range(card_count):
        pick = int(rng.integers(len(xx)))
        px = float(xx[pick] + x0)
        py = float(yy[pick] + y0)
        ci = int(rng.integers(len(crop_rects)))
        ax, ay, cw, ch = crop_rects[ci]
        dists = (anchor_q[:, 0] - px) ** 2 + (anchor_q[:, 1] - py) ** 2
        near_idx = np.argpartition(dists, min(12, len(dists) - 1))[: min(12, len(dists))]
        depth = float(np.quantile(anchor_q[near_idx, 2], rng.uniform(0.15, 0.85)))
        ang = math.radians(float(rng.uniform(-65.0, 65.0)))
        sc = float(rng.uniform(0.75, 1.18))
        c, s = math.cos(ang), math.sin(ang)
        rot2 = np.array([[c, -s], [s, c]], dtype=np.float32)
        offsets = (corners * np.array([cw * sc, ch * sc], dtype=np.float32)) @ rot2.T
        slant = rng.uniform(-0.08, 0.08, size=2).astype(np.float32)
        ds = depth + corners @ slant
        p_x = px + offsets[:, 0]
        p_y = py + offsets[:, 1]
        local = np.column_stack(
            [
                (p_x + 0.5 - cam.cx) / cam.scale,
                (cam.cy - p_y - 0.5) / cam.scale,
                ds,
            ]
        )
        world_pts = local @ basis_t
        base = len(verts)
        verts.extend(world_pts.tolist())
        faces.append([base, base + 1, base + 2, base + 3])
        for u0, v0 in uv_corners:
            u = (ax + u0 * cw) / atlas_w
            v = 1.0 - (ay + (1.0 - v0) * ch) / atlas_h
            uvs.append((float(u), float(v)))

    me = bpy.data.meshes.new("FoliageCards")
    me.from_pydata(verts, [], faces)
    me.update()
    uv_layer = me.uv_layers.new(name="UVMap")
    uv_layer.data.foreach_set("uv", np.array(uvs, dtype=np.float32).ravel())
    mat = bpy.data.materials.new("FoliageCards")
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(str(out_atlas), check_existing=False)
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
    bsdf.inputs["Roughness"].default_value = 0.82
    me.materials.append(mat)
    ob = bpy.data.objects.new("FoliageCards", me)
    bpy.context.scene.collection.objects.link(ob)
    return {"dropped_faces": int(len(drop_faces)), "card_tris": len(faces) * 2}


def _wire_gltf_occlusion_and_alpha(glb_path: Path, ao_strength: float, has_foliage: bool) -> None:
    """Wire `occlusionTexture` to the packed ORM image and MASK/doubleSided for foliage cards."""
    raw = glb_path.read_bytes()
    json_len = struct.unpack_from("<I", raw, 12)[0]
    doc = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    bin_chunk = raw[20 + json_len :]
    for mat in doc.get("materials", []):
        pbr = mat.get("pbrMetallicRoughness", {})
        if "metallicRoughnessTexture" in pbr and "normalTexture" in mat:
            mat["occlusionTexture"] = {
                "index": pbr["metallicRoughnessTexture"]["index"],
                "strength": float(ao_strength),
            }
        if has_foliage and mat.get("name") == "FoliageCards":
            mat["alphaMode"] = "MASK"
            mat["alphaCutoff"] = 0.45
            mat["doubleSided"] = True
    new_json = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    new_json += b" " * (-len(new_json) % 4)
    total = 12 + 8 + len(new_json) + len(bin_chunk)
    header = struct.pack("<4sIIII", b"glTF", 2, total, len(new_json), 0x4E4F534A)
    glb_path.write_bytes(header + new_json + bin_chunk)


def _build_three_region_uv_atlas(
    lp: bpy.types.Object,
    cam: OrthoCamera,
    ortho_depth: np.ndarray,
    reveal: np.ndarray,
    depth_tol: float,
) -> dict[str, int]:
    """Pack front-visible faces (top 61%), side/back faces (bottom-left), and cutout reveals (bottom-right)."""
    mesh = lp.data
    for e in mesh.edges:
        e.use_seam = False
        e.use_edge_sharp = False
    for uv in list(mesh.uv_layers):
        mesh.uv_layers.remove(uv)

    _activate(lp)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.0008, margin_method="SCALED")
    bpy.ops.object.mode_set(mode="OBJECT")

    xyz = _mesh_coords(mesh)
    n_polys = len(mesh.polygons)
    faces = np.array([p.vertices[:] for p in mesh.polygons], dtype=np.int32)
    tri_xyz = xyz[faces]
    v0, v1, v2 = tri_xyz[:, 0], tri_xyz[:, 1], tri_xyz[:, 2]
    fn = np.cross(v1 - v0, v2 - v0)
    fn_norm = np.linalg.norm(fn, axis=1, keepdims=True)
    fn_unit = fn / np.maximum(1e-10, fn_norm)
    _, _, forward = cam.basis()
    front_dot = -(fn_unit @ forward)

    q_tri = cam.project(tri_xyz, ratio=1.0)
    q_ctr = q_tri.mean(axis=1)
    ix = np.clip(np.rint(q_ctr[:, 0]).astype(np.int32), 0, cam.width - 1)
    iy = np.clip(np.rint(q_ctr[:, 1]).astype(np.int32), 0, cam.height - 1)
    in_cam = (
        (q_tri[..., 0].min(axis=1) >= 0.0)
        & (q_tri[..., 0].max(axis=1) < cam.width - 1.0)
        & (q_tri[..., 1].min(axis=1) >= 0.0)
        & (q_tri[..., 1].max(axis=1) < cam.height - 1.0)
    )
    e1 = q_tri[:, 1, :2] - q_tri[:, 0, :2]
    e2 = q_tri[:, 2, :2] - q_tri[:, 0, :2]
    area2 = np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    vis_ctr = q_ctr[:, 2] <= ortho_depth[iy, ix] + depth_tol
    cand = np.flatnonzero(~reveal & in_cam & vis_ctr & (front_dot > 0.22) & (area2 > 0.25))

    grid_w, grid_h = 1024, max(128, round(1024 * cam.height / max(1, cam.width)))
    sx, sy = grid_w / cam.width, grid_h / cam.height
    occ = np.zeros((grid_h, grid_w), dtype=bool)
    front_chosen = np.zeros(n_polys, dtype=bool)
    for fi in cand[np.argsort(q_ctr[cand, 2])]:
        cx0 = int(np.clip(round(q_ctr[fi, 0] * sx), 0, grid_w - 1))
        cy0 = int(np.clip(round(q_ctr[fi, 1] * sy), 0, grid_h - 1))
        if occ[cy0, cx0]:
            continue
        front_chosen[fi] = True
        occ[cy0, cx0] = True
        insets = 0.5 * q_ctr[fi, :2] + 0.5 * q_tri[fi, :, :2]
        ixs = np.clip(np.rint(insets[:, 0] * sx).astype(np.int32), 0, grid_w - 1)
        iys = np.clip(np.rint(insets[:, 1] * sy).astype(np.int32), 0, grid_h - 1)
        occ[iys, ixs] = True

    uv_layer = mesh.uv_layers.active.data
    raw_uv = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    uv_layer.foreach_get("uv", raw_uv)
    uv = raw_uv.reshape(n_polys, 3, 2)

    reveal_islands = uv[reveal]
    uv[:, :, 0] = 0.01 + uv[:, :, 0] * 0.66
    uv[:, :, 1] = 0.01 + uv[:, :, 1] * 0.35

    if front_chosen.any():
        fx = q_tri[front_chosen, :, 0]
        fy = q_tri[front_chosen, :, 1]
        fx0, fx1 = float(fx.min()), float(fx.max())
        fy0, fy1 = float(fy.min()), float(fy.max())
        f_span_x = max(1.0, fx1 - fx0)
        f_span_y = max(1.0, fy1 - fy0)
        fit = min(0.96 / f_span_x, 0.59 / f_span_y)
        u_pad = 0.5 - 0.5 * f_span_x * fit
        v_top = 0.985
        uv[front_chosen, :, 0] = u_pad + (fx - fx0) * fit
        uv[front_chosen, :, 1] = v_top - (fy - fy0) * fit

    if reveal.any():
        lo = reveal_islands.min(axis=(0, 1))
        span = np.maximum(reveal_islands.max(axis=(0, 1)) - lo, 1e-8)
        uv[reveal] = (0.705, 0.015) + (reveal_islands - lo) * ((0.28, 0.34) / span)

    uv = np.clip(uv, 0.001, 0.999)
    uv_layer.foreach_set("uv", uv.ravel())
    mesh.update()
    return {
        "front_atlas_faces": int(front_chosen.sum()),
        "side_back_faces": int((~front_chosen & ~reveal).sum()),
        "reveal_faces": int(reveal.sum()),
    }


def run_pipeline(cfg: BakeConfig) -> dict:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(cfg.src))
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise ValueError(f"No mesh found in {cfg.src}")
    for o in meshes:
        mw = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = Matrix.Identity(4)
        o.data.transform(mw)
    if len(meshes) > 1:
        _activate(meshes[0])
        for o in meshes[1:]:
            o.select_set(True)
        bpy.ops.object.join()
    hp = meshes[0]
    hp.name = "HP_MASTER"

    auto_orient_info: dict = {}
    if cfg.auto_orient or cfg.front_yaw_deg is not None:
        if cfg.front_yaw_deg is not None:
            hp.data.transform(Matrix.Rotation(math.radians(cfg.front_yaw_deg), 4, "Z"))
            hp.data.update()
            auto_orient_info = {"mode": "explicit", "yaw_deg": float(cfg.front_yaw_deg)}
        else:
            plate_probe_rgba = _load_plate_rgba(cfg.plate)
            plate_probe_mask = foreground_mask(plate_probe_rgba)
            best_rot, yaw_scores = _score_cardinal_yaw_workbench(hp, plate_probe_rgba, plate_probe_mask)
            auto_orient_info = {"mode": "workbench_sil_lab", "yaw_deg": float(best_rot), "scores": yaw_scores}
            if best_rot != 0.0:
                hp.data.transform(Matrix.Rotation(math.radians(best_rot), 4, "Z"))
                hp.data.update()
    if cfg.height is not None:
        xyz = _mesh_coords(hp.data)
        span_z = max(1e-4, float(np.ptp(xyz[:, 2])))
        center = 0.5 * (xyz.min(axis=0) + xyz.max(axis=0))
        center[2] = xyz[:, 2].min()
        hp.data.transform(Matrix.Scale(cfg.height / span_z, 4) @ Matrix.Translation(Vector(-center)))
        hp.data.update()

    hp_tris = sum(max(1, len(p.vertices) - 2) for p in hp.data.polygons)
    lp = hp.copy()
    lp.data = hp.data.copy()
    lp.name = "LP_GAME"
    bpy.context.collection.objects.link(lp)
    _activate(lp)

    if len(lp.data.polygons) > cfg.tris:
        dec = lp.modifiers.new("Budget", "DECIMATE")
        dec.ratio = max(0.005, float(cfg.tris) / max(1, len(lp.data.polygons)))
        bpy.ops.object.modifier_apply(modifier=dec.name)

    clearances: dict = {}
    reveal_slot = -1
    if cfg.parts is not None:
        parts_doc = json.loads(cfg.parts.read_text(encoding="utf-8"))
        clearances = parts_doc.get("clearances", {})
        if clearances:
            pre_carve_polys = len(lp.data.polygons)
            carve_res = carve_object_clearances(lp, clearances, margin=cfg.clearance_margin)
            blocked = {k: v for k, v in carve_res.items() if v["blocked"]}
            if blocked:
                raise RuntimeError(f"Clearances remained blocked after carving: {blocked}")
            if len(lp.data.polygons) < max(64, int(pre_carve_polys * 0.25)):
                raise RuntimeError(
                    f"Clearance carve removed too much geometry ({pre_carve_polys} -> {len(lp.data.polygons)} polys); "
                    "check --front-yaw / --auto-orient and clearance bounds."
                )
            for idx, m in enumerate(lp.data.materials):
                if m and m.name == "carved_reveal_stone":
                    reveal_slot = idx
                    break

    tri = lp.modifiers.new("Tri", "TRIANGULATE")
    bpy.ops.object.modifier_apply(modifier=tri.name)
    reveal_poly_mask = (
        np.array([p.material_index == reveal_slot for p in lp.data.polygons], dtype=bool)
        if reveal_slot >= 0
        else np.zeros(len(lp.data.polygons), dtype=bool)
    )
    for p in lp.data.polygons:
        p.use_smooth = not bool(reveal_poly_mask[p.index])
    if lp.data.has_custom_normals:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()

    plate_rgba = _load_plate_rgba(cfg.plate)
    plate_mask = foreground_mask(plate_rgba)
    if cfg.albedo_plate is None:
        print(f"Projecting the lit plate {cfg.plate} into albedo because --albedo-plate was omitted.", file=sys.stderr)
    albedo_plate_rgba = _load_plate_rgba(cfg.albedo_plate) if cfg.albedo_plate is not None else plate_rgba
    if albedo_plate_rgba.shape[:2] != plate_rgba.shape[:2]:
        raise ValueError(
            f"--albedo-plate dimensions {albedo_plate_rgba.shape[:2]} must match --plate {plate_rgba.shape[:2]}"
        )
    cam, reg_iou = _register_camera(lp, plate_mask)

    _setup_cycles(cfg.samples)
    size = cfg.bake_size

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        maps_dir = cfg.out_maps_dir if cfg.out_maps_dir is not None else tmp
        maps_dir.mkdir(parents=True, exist_ok=True)

        hp.hide_render = True
        ortho_depth = _render_ortho_depth(lp, cam, tmp)
        hp.hide_render = False

        atlas_stats = _build_three_region_uv_atlas(lp, cam, ortho_depth, reveal_poly_mask, cfg.depth_tol)

        reveal_mask = _bake_reveal_mask(lp, reveal_poly_mask, size) if reveal_poly_mask.any() else np.zeros((size, size), bool)

        lp_xyz = _mesh_coords(lp.data)
        pos_lo = lp_xyz.min(axis=0).astype(np.float32) - 0.1
        pos_span = np.maximum(1e-3, (lp_xyz.max(axis=0).astype(np.float32) + 0.1) - pos_lo)

        # Cycles EMIT bake clamps negative RGB to 0; encode signed world vectors into [0, 1].
        def _pos_nodes(nt, emit):
            geom = nt.nodes.new("ShaderNodeNewGeometry")
            sub = nt.nodes.new("ShaderNodeVectorMath")
            sub.operation = "SUBTRACT"
            sub.inputs[1].default_value = tuple(float(v) for v in pos_lo)
            div = nt.nodes.new("ShaderNodeVectorMath")
            div.operation = "DIVIDE"
            div.inputs[1].default_value = tuple(float(v) for v in pos_span)
            nt.links.new(geom.outputs["Position"], sub.inputs[0])
            nt.links.new(sub.outputs["Vector"], div.inputs[0])
            nt.links.new(div.outputs["Vector"], emit.inputs["Color"])

        def _nrm_nodes(nt, emit):
            geom = nt.nodes.new("ShaderNodeNewGeometry")
            mul = nt.nodes.new("ShaderNodeVectorMath")
            mul.operation = "MULTIPLY_ADD"
            mul.inputs[1].default_value = (0.5, 0.5, 0.5)
            mul.inputs[2].default_value = (0.5, 0.5, 0.5)
            nt.links.new(geom.outputs["True Normal"], mul.inputs[0])
            nt.links.new(mul.outputs["Vector"], emit.inputs["Color"])

        def _cov_nodes(nt, emit):
            emit.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)

        uv_cov = _bake_emit_pass(lp, size, _cov_nodes, float_buffer=False)[..., 0] > 0.5
        uv_pos = _bake_emit_pass(lp, size, _pos_nodes, float_buffer=True)[..., :3] * pos_span + pos_lo
        uv_nrm = _bake_emit_pass(lp, size, _nrm_nodes, float_buffer=True)[..., :3] * 2.0 - 1.0
        nrm_len = np.linalg.norm(uv_nrm, axis=2, keepdims=True)
        uv_nrm = uv_nrm / np.maximum(1e-6, nrm_len)
        uv_valid = uv_cov & (nrm_len[..., 0] > 0.1)

        bake_mat = bpy.data.materials.new("__s2a_target")
        bake_mat.use_nodes = True
        nt = bake_mat.node_tree
        target_tex = nt.nodes.new("ShaderNodeTexImage")
        nt.nodes.active = target_tex
        lp.data.materials.clear()
        lp.data.materials.append(bake_mat)

        scene = bpy.context.scene
        scene.render.bake.use_selected_to_active = True
        scene.render.bake.cage_extrusion = 0.04
        scene.render.bake.max_ray_distance = 0.12
        _activate(lp)
        hp.select_set(True)

        baked_hp: dict[str, np.ndarray] = {}
        for key, kind, is_srgb in (("albedo", "DIFFUSE", True), ("normal", "NORMAL", False), ("ao", "AO", False)):
            img = bpy.data.images.new(f"__hp_{key}", width=size, height=size, alpha=False)
            img.colorspace_settings.name = "sRGB" if is_srgb else "Non-Color"
            target_tex.image = img
            scene.render.bake.use_pass_direct = False
            scene.render.bake.use_pass_indirect = False
            scene.render.bake.use_pass_color = True
            bpy.ops.object.bake(type=kind)
            baked_hp[key] = _image_to_rgba_u8(img)[..., :3]
            bpy.data.images.remove(img)

        bpy.data.objects.remove(hp, do_unlink=True)

        albedo = baked_hp["albedo"].astype(np.float32)
        normal = baked_hp["normal"].copy()
        ao = baked_hp["ao"][..., 0].copy()

        right, up, forward = cam.basis()
        front_dot = -(uv_nrm @ forward)
        q_uv = cam.project(uv_pos, ratio=1.0)
        px = q_uv[..., 0]
        py = q_uv[..., 1]
        pz = q_uv[..., 2]
        in_bounds = (px >= 0.0) & (px < cam.width - 1.0) & (py >= 0.0) & (py < cam.height - 1.0)
        ix = np.clip(np.rint(px).astype(np.int32), 0, cam.width - 1)
        iy = np.clip(np.rint(py).astype(np.int32), 0, cam.height - 1)
        visible = in_bounds & (pz <= ortho_depth[iy, ix] + cfg.depth_tol)

        erode_px = max(1, int(cfg.edge_erode))
        # Extra 2px trim along the bottom silhouette border suppresses flat studio floor color bleed
        ys_pm = np.nonzero(plate_mask)[0]
        bottom_trim_mask = plate_mask.copy()
        if ys_pm.size > 0:
            y_bot = int(ys_pm.max())
            bottom_trim_mask[max(0, y_bot - 2) : y_bot + 1, :] = False
        edge_feather = np.clip(_distance_to_false(bottom_trim_mask, max_dist=erode_px) / float(erode_px), 0.0, 1.0)
        dot_t = np.clip((front_dot - cfg.proj_dot_min) / max(1e-4, cfg.proj_dot_full - cfg.proj_dot_min), 0.0, 1.0)
        dot_w = dot_t * dot_t * (3.0 - 2.0 * dot_t)
        proj_w = np.where(uv_valid & ~reveal_mask & visible, dot_w * edge_feather[iy, ix], 0.0).astype(np.float32)

        plate_rgb = _bilinear_sample(albedo_plate_rgba[..., :3], px, py)
        palette_transfer_info: dict = {"applied": False}
        if cfg.match_fallback_palette:
            albedo, palette_transfer_info = _transfer_fallback_lab_palette(
                albedo, plate_rgb, proj_w, uv_valid & ~reveal_mask
            )
        albedo = albedo + proj_w[..., None] * (plate_rgb - albedo)

        reveal_pixels = int(np.count_nonzero(reveal_mask))
        host_rgb = np.array([150.0, 130.0, 108.0], dtype=np.float32)
        if reveal_pixels > 0:
            non_reveal = uv_valid & ~reveal_mask
            if np.any(non_reveal):
                cand = albedo[non_reveal]
                sat = cand.max(axis=1) - cand.min(axis=1)
                low_sat = cand[sat <= np.percentile(sat, 60)]
                host_rgb = np.median(low_sat if len(low_sat) > 32 else cand, axis=0).astype(np.float32)
            rev_albedo, rev_normal, rev_ao = _bake_reveal_surface(
                lp,
                size,
                host_rgb,
                grain_scale=cfg.reveal_grain_scale,
                bump_strength=cfg.reveal_bump_strength,
                reveal_style=cfg.reveal_style,
                reveal_texture=cfg.reveal_texture,
            )
            albedo[reveal_mask] = rev_albedo[reveal_mask].astype(np.float32)
            normal[reveal_mask] = rev_normal[reveal_mask]
            ao[reveal_mask] = rev_ao[reveal_mask]

        albedo_u8 = _dilate_rgba(np.clip(np.rint(albedo), 0, 255).astype(np.uint8), uv_valid, iters=12)
        normal_u8 = _dilate_rgba(normal, uv_valid, iters=12)
        ao_u8 = _dilate_rgba(ao[..., None], uv_valid, iters=12)[..., 0]

        ao_f = ao_u8.astype(np.float32) / 255.0
        orm_u8 = np.zeros((size, size, 3), dtype=np.uint8)
        orm_u8[..., 0] = np.clip(np.rint((0.40 + 0.60 * ao_f) * 255.0), 0, 255).astype(np.uint8)
        orm_u8[..., 1] = np.clip(np.rint((0.86 - 0.22 * ao_f) * 255.0), 0, 255).astype(np.uint8)
        orm_u8[..., 2] = 0

        aux_sz = int(cfg.aux_size) if cfg.aux_size and cfg.aux_size > 0 else size
        normal_out = _resize_u8_image(normal_u8, aux_sz, normal_map=True) if aux_sz != size else normal_u8
        orm_out = _resize_u8_image(orm_u8, aux_sz) if aux_sz != size else orm_u8

        albedo_path = maps_dir / "albedo.jpg"
        normal_path = maps_dir / "normal.png"
        ao_path = maps_dir / "ao.png"
        orm_path = maps_dir / "orm.png"
        _save_array_image(albedo_u8, albedo_path, srgb=True, jpeg_quality=cfg.jpeg_quality)
        _save_array_image(normal_out, normal_path, srgb=False)
        _save_array_image(ao_u8, ao_path, srgb=False)
        _save_array_image(orm_out, orm_path, srgb=False)

        final_mat = bpy.data.materials.new("PlateBakedSurface")
        final_mat.use_nodes = True
        fnt = final_mat.node_tree
        fnt.nodes.clear()
        f_out = fnt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = fnt.nodes.new("ShaderNodeBsdfPrincipled")

        t_col = fnt.nodes.new("ShaderNodeTexImage")
        t_col.image = bpy.data.images.load(str(albedo_path), check_existing=False)
        t_nrm = fnt.nodes.new("ShaderNodeTexImage")
        t_nrm.image = bpy.data.images.load(str(normal_path), check_existing=False)
        t_nrm.image.colorspace_settings.name = "Non-Color"
        t_orm = fnt.nodes.new("ShaderNodeTexImage")
        t_orm.image = bpy.data.images.load(str(orm_path), check_existing=False)
        t_orm.image.colorspace_settings.name = "Non-Color"

        nrm_node = fnt.nodes.new("ShaderNodeNormalMap")
        nrm_node.inputs["Strength"].default_value = cfg.normal_strength
        sep = fnt.nodes.new("ShaderNodeSeparateColor")

        fnt.links.new(t_col.outputs["Color"], bsdf.inputs["Base Color"])
        fnt.links.new(t_nrm.outputs["Color"], nrm_node.inputs["Color"])
        fnt.links.new(nrm_node.outputs["Normal"], bsdf.inputs["Normal"])
        fnt.links.new(t_orm.outputs["Color"], sep.inputs["Color"])
        fnt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
        fnt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
        fnt.links.new(bsdf.outputs["BSDF"], f_out.inputs["Surface"])

        lp.data.materials.clear()
        lp.data.materials.append(final_mat)

        foliage_stats: dict = {"dropped_faces": 0, "card_tris": 0}
        if cfg.foliage is not None:
            f_spec = json.loads(cfg.foliage.read_text(encoding="utf-8"))
            foliage_stats = _add_foliage_cards(lp, plate_rgba, plate_mask, cam, f_spec, maps_dir / "foliage_atlas.png")

        cfg.out.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        for o in bpy.context.scene.objects:
            if o.type == "MESH":
                o.select_set(True)
        bpy.ops.export_scene.gltf(
            filepath=str(cfg.out),
            export_format="GLB",
            use_selection=True,
            export_yup=True,
            export_tangents=True,
        )
        _wire_gltf_occlusion_and_alpha(cfg.out, cfg.ao_strength, has_foliage=(foliage_stats["card_tris"] > 0))

        final_clearances = check_mesh_clearances(lp, clearances, tol=0.0) if clearances else {}
        lp_tris = sum(max(1, len(p.vertices) - 2) for p in lp.data.polygons)
        metrics = {
            "hp_triangles": hp_tris,
            "lp_triangles": lp_tris,
            "foliage": foliage_stats,
            "glb_bytes": cfg.out.stat().st_size,
            "registration_iou": round(reg_iou, 5),
            "camera": {
                "yaw_deg": round(cam.yaw_deg, 3),
                "pitch_deg": round(cam.pitch_deg, 3),
                "scale": round(cam.scale, 3),
                "cx": round(cam.cx, 2),
                "cy": round(cam.cy, 2),
            },
            "projected_texels": int(np.count_nonzero(proj_w > 0.5)),
            "auto_orient": auto_orient_info,
            "projected_colour": {
                "file": str(cfg.albedo_plate or cfg.plate),
                "kind": "albedo" if cfg.albedo_plate is not None else "lit",
            },
            "palette_transfer": {"requested": cfg.match_fallback_palette, **palette_transfer_info},
            "atlas": atlas_stats,
            "reveal_texels": reveal_pixels,
            "host_rgb_median": [round(float(v), 1) for v in host_rgb],
            "reveal_normal_std": round(float(normal_u8[reveal_mask].std()), 3) if reveal_pixels > 0 else 0.0,
            "reveal_ao_range": (
                [int(ao_u8[reveal_mask].min()), int(ao_u8[reveal_mask].max())] if reveal_pixels > 0 else [0, 0]
            ),
            "clearances": final_clearances,
        }
        metrics_dir = cfg.out_maps_dir or cfg.out.with_suffix(".maps")
        metrics_dir.mkdir(parents=True, exist_ok=True)
        (metrics_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        return metrics


def _test_depth_and_reveal_uvs(tmp: Path) -> None:
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    cube = bpy.context.object
    _setup_cycles(1)
    for w, h in ((400, 200), (200, 400)):
        cam = OrthoCamera(0, 0, 100, w / 2, h / 2, w, h)
        depth = _render_ortho_depth(cube, cam, tmp)
        width_px = int(np.count_nonzero(depth[h // 2] < 1.0))
        assert width_px == 100, (w, h, width_px)

    mesh = bpy.data.meshes.new("cutout")
    vertices = [(0, 0, 0), (0, 1, 0), (1, 0, 0), (0, 0, 1)]
    mesh.from_pydata(vertices, [], [(0, 1, 2), (0, 2, 3), (1, 3, 2)])
    ob = bpy.data.objects.new("cutout", mesh)
    bpy.context.scene.collection.objects.link(ob)
    _build_three_region_uv_atlas(ob, cam, depth, np.array([True, True, False]), 0.06)
    axis = (np.arange(256) + 0.5) / 256
    x, y = np.meshgrid(axis, axis)
    occupied = np.zeros(x.shape, bool)
    for face in mesh.polygons:
        tri = [tuple(mesh.uv_layers.active.data[i].uv) for i in face.loop_indices]
        sides = [(bx - ax) * (y - ay) - (by - ay) * (x - ax)
                 for (ax, ay), (bx, by) in zip(tri, tri[1:] + tri[:1])]
        covered = np.all(np.array(sides) > 0, axis=0) | np.all(np.array(sides) < 0, axis=0)
        assert covered.any() and not (covered & occupied).any(), face.index
        occupied |= covered


def run_self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp_str:
        tmp = Path(tmp_str)
        bpy.ops.wm.read_factory_settings(use_empty=True)

        _test_depth_and_reveal_uvs(tmp)
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=14, use_grid_fill=True)
        for v in bm.verts:
            x, y, z = v.co.x * 3.0, v.co.y * 0.9, (v.co.z + 0.5) * 2.6
            if y < -0.35:
                ridge = 0.045 * math.sin(x * 10.0) * math.cos(z * 8.0)
                y -= max(0.0, ridge)
            v.co = Vector((x, y, z))
        me = bpy.data.meshes.new("synth_hp")
        bm.to_mesh(me)
        bm.free()
        ob = bpy.data.objects.new("synth_hp", me)
        bpy.context.scene.collection.objects.link(ob)
        mat = bpy.data.materials.new("synth_stone")
        mat.use_nodes = True
        mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.36, 0.27, 0.18, 1.0)
        me.materials.append(mat)
        src_glb = tmp / "hp.glb"
        _activate(ob)
        bpy.ops.export_scene.gltf(filepath=str(src_glb), export_format="GLB", use_selection=True, export_yup=True)

        w, h = 320, 280
        plate = np.full((h, w, 4), [24, 30, 38, 255], dtype=np.uint8)
        plate[36:244, 48:272, :3] = [178, 148, 112]
        plate[52:92, 68:252, :3] = [44, 66, 112]
        plate[110:244, 128:192, :3] = [24, 30, 38]
        plate_png = tmp / "plate.png"
        _save_array_image(plate, plate_png, srgb=True)

        parts_json = tmp / "parts.json"
        parts_json.write_text(
            json.dumps({"clearances": {"passage": {"min": [-0.55, -0.6, 0.04], "max": [0.55, 0.6, 1.65]}}}),
            encoding="utf-8",
        )

        out_glb = tmp / "out.glb"
        maps_dir = tmp / "maps"
        cfg = BakeConfig(
            src=src_glb,
            plate=plate_png,
            out=out_glb,
            parts=parts_json,
            out_maps_dir=maps_dir,
            tris=900,
            bake_size=256,
            aux_size=128,
            samples=4,
            clearance_margin=0.06,
            reveal_style="paper",
            auto_orient=True,
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            metrics = run_pipeline(cfg)
        assert "Projecting the lit plate" in stderr.getvalue()
        assert json.loads((maps_dir / "metrics.json").read_text()) == metrics
        assert metrics["projected_colour"] == {"file": str(plate_png), "kind": "lit"}
        assert metrics["palette_transfer"] == {"requested": False, "applied": False}
        normal_image = bpy.data.images.load(str(maps_dir / "normal.png"), check_existing=False)
        normal_image.colorspace_settings.name = "Non-Color"
        normal_rgb = _image_to_float_rgba(normal_image)[..., :3]
        assert normal_rgb.shape == (128, 128, 3)
        np.testing.assert_allclose(np.linalg.norm(normal_rgb * 2 - 1, axis=-1), 1, atol=0.007)
        assert out_glb.is_file() and metrics["glb_bytes"] > 1000
        assert metrics["registration_iou"] >= 0.85, f"Low registration IoU: {metrics}"
        assert metrics["projected_texels"] > 1000, f"Too few projected texels: {metrics}"
        assert metrics["reveal_texels"] > 100, f"Expected reveal texels: {metrics}"
        assert metrics["reveal_normal_std"] > 0.8, f"Reveal normal map was flat: {metrics}"
        ao_lo, ao_hi = metrics["reveal_ao_range"]
        assert ao_hi - ao_lo >= 15, f"Reveal AO lacked real recess variation: {metrics}"
        assert not metrics["clearances"]["passage"]["blocked"], f"Clearance blocked: {metrics}"

        # Verify LAB fallback transfer neutralizes a pink/tinted unseen back toward a neutral plate
        src_pink = np.full((64, 64, 3), [225.0, 150.0, 185.0], dtype=np.float32)
        src_pink[32:, :, :] = [110.0, 82.0, 72.0]
        plt_clean = np.full((64, 64, 3), [235.0, 232.0, 240.0], dtype=np.float32)
        plt_clean[32:, :, :] = [122.0, 120.0, 128.0]
        pw_mask = np.zeros((64, 64), dtype=np.float32)
        pw_mask[:, :32] = 0.9
        matched, pt_info = _transfer_fallback_lab_palette(src_pink, plt_clean, pw_mask, np.ones((64, 64), bool))
        assert pt_info["applied"] is True
        back_top = matched[:32, 32:].mean(axis=(0, 1))
        assert abs(float(back_top[0]) - float(back_top[1])) < 12.0, f"Pink cast not neutralized: {back_top}"

        delit_png = tmp / "delit.png"
        plate[52:92, 68:252, :3] = [172, 164, 155]
        _save_array_image(plate, delit_png, srgb=True)
        matched_cfg = replace(cfg, albedo_plate=delit_png, match_fallback_palette=True,
                              parts=None, auto_orient=False, out=tmp / "matched.glb", out_maps_dir=None)
        run_pipeline(matched_cfg)
        recorded = json.loads((tmp / "matched.maps" / "metrics.json").read_text())
        assert recorded["projected_colour"] == {"file": str(delit_png), "kind": "albedo"}
        assert recorded["palette_transfer"]["applied"] is True
        assert parse_args([]).match_fallback_palette is False
        assert parse_args(["--match-fallback-palette"]).match_fallback_palette is True

        raw = out_glb.read_bytes()
        jlen = struct.unpack_from("<I", raw, 12)[0]
        doc = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
        mat0 = doc["materials"][0]
        assert "occlusionTexture" in mat0 and "normalTexture" in mat0, f"Missing PBR textures: {mat0}"
        print(
            "PASS bake_plate_projection.py self-test "
            f"(iou={metrics['registration_iou']}, proj={metrics['projected_texels']}, "
            f"rev_nrm_std={metrics['reveal_normal_std']}, rev_ao={metrics['reveal_ao_range']})"
        )
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    p = argparse.ArgumentParser(description="Stage-4 high-to-low normal/AO baker and plate albedo projector.")
    p.add_argument("--test", action="store_true", help="Run deterministic headless self-test.")
    p.add_argument("--src", type=Path, help="High-poly master GLB.")
    p.add_argument("--plate", type=Path, help="Locked 2D front reference plate PNG.")
    p.add_argument("--albedo-plate", type=Path, default=None, help="Optional registered delit/albedo plate PNG for color projection (defaults to --plate).")
    p.add_argument("--out", type=Path, help="Output game-ready GLB.")
    p.add_argument("--parts", type=Path, default=None, help="Optional parts.json containing clearances to carve.")
    p.add_argument("--foliage", type=Path, default=None, help="Optional foliage-card replacement JSON spec.")
    p.add_argument("--out-maps-dir", type=Path, default=None, help="Optional directory to save unpacked maps & metrics.")
    p.add_argument("--tris", type=int, default=30000, help="Target low-poly triangle count.")
    p.add_argument("--bake-size", type=int, default=2048, help="Bake map resolution (square).")
    p.add_argument("--aux-size", type=int, default=0, help="Optional downscaled size for normal/ORM maps (0 = same as --bake-size).")
    p.add_argument("--jpeg-quality", type=int, default=88, help="JPEG quality (1-100) for baked albedo map.")
    p.add_argument("--samples", type=int, default=12, help="Cycles bake samples.")
    p.add_argument("--height", type=float, default=None, help="Optional normalized target height in meters.")
    p.add_argument("--auto-orient", action="store_true", help="Auto-pick best cardinal Z yaw (0/90/180/270) vs plate using silhouette + color.")
    p.add_argument("--front-yaw", type=float, default=None, help="Explicit Z rotation (deg) to align front to -Y.")
    p.add_argument("--clearance-margin", type=float, default=0.06, help="Clearance cutter margin in meters.")
    p.add_argument("--normal-strength", type=float, default=0.78, help="glTF normalTexture scale.")
    p.add_argument("--ao-strength", type=float, default=0.72, help="glTF occlusionTexture strength.")
    p.add_argument("--edge-erode", type=int, default=6, help="Silhouette edge feather/erosion width in plate pixels.")
    p.add_argument("--match-fallback-palette", action=argparse.BooleanOptionalAction, default=False,
                   help="Match the unseen sides/back to the projected plate's LAB palette (default off).")
    p.add_argument("--reveal-style", choices=("stone", "paper", "wood", "smooth"), default="stone", help="Procedural cutout interior reveal style.")
    p.add_argument("--reveal-texture", type=Path, default=None, help="Optional tileable sRGB texture for cutout interior reveals.")
    return p.parse_args(argv)


def main() -> int:
    args = parse_args(sys.argv)
    if args.test:
        return run_self_test()
    if not (args.src and args.plate and args.out):
        raise SystemExit("Pass --src, --plate, and --out (or --test).")
    metrics = run_pipeline(
        BakeConfig(
            src=args.src.resolve(),
            plate=args.plate.resolve(),
            albedo_plate=args.albedo_plate.resolve() if args.albedo_plate else None,
            out=args.out.resolve(),
            parts=args.parts.resolve() if args.parts else None,
            foliage=args.foliage.resolve() if args.foliage else None,
            out_maps_dir=args.out_maps_dir.resolve() if args.out_maps_dir else None,
            tris=args.tris,
            bake_size=args.bake_size,
            aux_size=args.aux_size,
            jpeg_quality=args.jpeg_quality,
            samples=args.samples,
            height=args.height,
            auto_orient=args.auto_orient,
            front_yaw_deg=args.front_yaw,
            clearance_margin=args.clearance_margin,
            normal_strength=args.normal_strength,
            ao_strength=args.ao_strength,
            edge_erode=args.edge_erode,
            match_fallback_palette=args.match_fallback_palette,
            reveal_style=args.reveal_style,
            reveal_texture=args.reveal_texture.resolve() if args.reveal_texture else None,
        )
    )
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
