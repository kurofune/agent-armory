#!/usr/bin/env -S blender -b --factory-startup --python-exit-code 1 -P
"""Headless Blender Cycles separable light-basis baker (`light-basis/1`, Stage 4 hub tool).

Works on ANY glTF/GLB from any Stage-3 route (`blueprint-3d`, organic sculpts, external kits).
Generates padded non-overlapping `TEXCOORD_1` (UV2) lightmap charts while preserving `_SURFACE_0`,
sockets, cutaways, and walkable flags; bakes multi-bounce diffuse transport per separable emitter
group via Cycles (Metal/GPU when available, OIDN denoised) with physical roofs included; removes
buried overlapping-seam texels via backface BVH invalidation + chart dilation; outputs RGBM
multi-bounce atlases and/or compact gamma-2.0 scalar channel atlases; and optionally bakes
room/zone-tagged L1 RGB spherical harmonic probes for moving actors.

Run self-test:
    blender -b --factory-startup --python-exit-code 1 -P bake_light_basis.py -- --test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np

GLB_MAGIC = b"glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942

COMP_INFO = {
    5120: (np.int8, 1),
    5121: (np.uint8, 1),
    5122: (np.int16, 2),
    5123: (np.uint16, 2),
    5125: (np.uint32, 4),
    5126: (np.float32, 4),
}
TYPE_COUNTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_glb(path: Path) -> tuple[dict[str, Any], bytearray]:
    raw = path.read_bytes()
    if len(raw) < 20 or raw[:4] != GLB_MAGIC:
        raise ValueError(f"Not a valid GLB file: {path}")
    json_len, json_type = struct.unpack_from("<II", raw, 12)
    if json_type != CHUNK_JSON:
        raise ValueError(f"Expected JSON chunk first in {path}")
    doc = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    pos = 20 + json_len
    bin_blob = bytearray()
    if pos + 8 <= len(raw):
        bin_len, bin_type = struct.unpack_from("<II", raw, pos)
        if bin_type == CHUNK_BIN:
            bin_blob = bytearray(raw[pos + 8 : pos + 8 + bin_len])
    return doc, bin_blob


def _write_glb_atomic(path: Path, doc: dict[str, Any], bin_blob: bytearray) -> None:
    while len(bin_blob) % 4:
        bin_blob.append(0)
    if doc.get("buffers"):
        doc["buffers"][0]["byteLength"] = len(bin_blob)
    json_bytes = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    out = bytearray()
    out += struct.pack("<4sII", GLB_MAGIC, 2, total_len)
    out += struct.pack("<II", len(json_bytes), CHUNK_JSON)
    out += json_bytes
    out += struct.pack("<II", len(bin_blob), CHUNK_BIN)
    out += bin_blob
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(bytes(out))
    os.replace(tmp, path)


def _read_accessor(doc: dict[str, Any], bin_blob: bytearray, acc_idx: int) -> np.ndarray:
    acc = doc["accessors"][acc_idx]
    bv = doc["bufferViews"][acc["bufferView"]]
    dtype, bpc = COMP_INFO[acc["componentType"]]
    num_comp = TYPE_COUNTS[acc["type"]]
    count = int(acc["count"])
    offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = int(bv.get("byteStride") or (num_comp * bpc))
    elem_bytes = num_comp * bpc
    if stride == elem_bytes:
        arr = np.frombuffer(bin_blob, dtype=dtype, count=count * num_comp, offset=offset)
        arr = arr.reshape((count, num_comp) if num_comp > 1 else (count,)).copy()
    else:
        arr = np.empty((count, num_comp) if num_comp > 1 else (count,), dtype=dtype)
        for i in range(count):
            row = np.frombuffer(bin_blob, dtype=dtype, count=num_comp, offset=offset + i * stride)
            arr[i] = row if num_comp > 1 else row[0]
    return arr


def _append_accessor(
    doc: dict[str, Any],
    bin_blob: bytearray,
    arr: np.ndarray,
    component_type: int,
    acc_type: str,
    normalized: bool = False,
) -> int:
    while len(bin_blob) % 4:
        bin_blob.append(0)
    offset = len(bin_blob)
    raw = arr.tobytes()
    bin_blob += raw
    bv_idx = len(doc.setdefault("bufferViews", []))
    doc["bufferViews"].append(
        {"buffer": 0, "byteOffset": offset, "byteLength": len(raw), "target": 34962}
    )
    acc_idx = len(doc.setdefault("accessors", []))
    acc: dict[str, Any] = {
        "bufferView": bv_idx,
        "componentType": component_type,
        "count": int(arr.shape[0]),
        "type": acc_type,
    }
    if normalized:
        acc["normalized"] = True
    doc["accessors"].append(acc)
    return acc_idx


def _extract_surface0_records(
    glb_path: Path,
) -> tuple[
    dict[str, tuple[np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray]],
    dict[str, set[str]],
    dict[str, Any] | None,
]:
    """Read per-mesh (POSITION, NORMAL, TEXCOORD_0, _SURFACE_0), original attribute sets, and surface_data meta."""
    doc, blob = _read_glb(glb_path)
    meta = (doc.get("asset") or {}).get("extras", {}).get("surface_data")
    records: dict[str, tuple[np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray]] = {}
    orig_attrs: dict[str, set[str]] = {}
    for m_idx, mesh in enumerate(doc.get("meshes") or []):
        mname = str(mesh.get("name") or f"mesh_{m_idx}")
        for p_idx, prim in enumerate(mesh.get("primitives") or []):
            attrs = prim.get("attributes") or {}
            key = f"{mname}#{p_idx}"
            attr_set = set(attrs.keys())
            orig_attrs[key] = attr_set
            if p_idx == 0 and mname not in orig_attrs:
                orig_attrs[mname] = attr_set
            if "_SURFACE_0" in attrs and "POSITION" in attrs:
                pos = _read_accessor(doc, blob, int(attrs["POSITION"])).astype(np.float32)
                nrm = (
                    _read_accessor(doc, blob, int(attrs["NORMAL"])).astype(np.float32)
                    if "NORMAL" in attrs
                    else None
                )
                uv0 = (
                    _read_accessor(doc, blob, int(attrs["TEXCOORD_0"])).astype(np.float32)
                    if "TEXCOORD_0" in attrs
                    else None
                )
                surf = _read_accessor(doc, blob, int(attrs["_SURFACE_0"])).astype(np.uint16)
                records[key] = (pos, nrm, uv0, surf)
                if p_idx == 0 and mname not in records:
                    records[mname] = (pos, nrm, uv0, surf)
    return records, orig_attrs, meta


def _transfer_surface0_to_glb(
    out_glb: Path,
    records: dict[str, tuple[np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray]],
    orig_attrs: dict[str, set[str]],
    surface_meta: dict[str, Any] | None,
) -> int:
    """Losslessly re-attach `_SURFACE_0` using corner identity (pos + normal + uv0) and strip stray COLOR_* attrs."""
    doc, blob = _read_glb(out_glb)

    def _match_surface(
        dst_pos: np.ndarray,
        dst_nrm: np.ndarray | None,
        dst_uv0: np.ndarray | None,
        src_pos: np.ndarray,
        src_nrm: np.ndarray | None,
        src_uv0: np.ndarray | None,
        src_surf: np.ndarray,
        label: str,
    ) -> np.ndarray:
        p_scale = 2000.0  # 0.5mm position bucket
        n_scale = 200.0   # ~0.005 normal bucket
        u_scale = 2000.0

        sp = np.round(src_pos * p_scale).astype(np.int64)
        dp = np.round(dst_pos * p_scale).astype(np.int64)
        sn = np.round(src_nrm * n_scale).astype(np.int64) if (src_nrm is not None and dst_nrm is not None) else None
        dn = np.round(dst_nrm * n_scale).astype(np.int64) if (src_nrm is not None and dst_nrm is not None) else None
        su = np.round(src_uv0 * u_scale).astype(np.int64) if (src_uv0 is not None and dst_uv0 is not None) else None
        du = np.round(dst_uv0 * u_scale).astype(np.int64) if (src_uv0 is not None and dst_uv0 is not None) else None

        lut_pnu: dict[tuple[int, ...], int] = {}
        lut_pn: dict[tuple[int, ...], int] = {}
        lut_p: dict[tuple[int, int, int], list[int]] = {}
        for i in range(len(sp)):
            pk = (int(sp[i, 0]), int(sp[i, 1]), int(sp[i, 2]))
            lut_p.setdefault(pk, []).append(i)
            if sn is not None:
                pnk = pk + (int(sn[i, 0]), int(sn[i, 1]), int(sn[i, 2]))
                if pnk not in lut_pn:
                    lut_pn[pnk] = i
                if su is not None:
                    pnuk = pnk + (int(su[i, 0]), int(su[i, 1]))
                    if pnuk not in lut_pnu:
                        lut_pnu[pnuk] = i

        out = np.empty((len(dst_pos), 4), dtype=np.uint16)
        misses: list[int] = []
        for i in range(len(dp)):
            pk = (int(dp[i, 0]), int(dp[i, 1]), int(dp[i, 2]))
            idx: int | None = None
            if dn is not None:
                pnk = pk + (int(dn[i, 0]), int(dn[i, 1]), int(dn[i, 2]))
                if du is not None:
                    idx = lut_pnu.get(pnk + (int(du[i, 0]), int(du[i, 1])))
                if idx is None:
                    idx = lut_pn.get(pnk)
            if idx is None:
                cand = lut_p.get(pk)
                if cand:
                    if len(cand) == 1 or src_nrm is None or dst_nrm is None:
                        idx = cand[0]
                    else:
                        # Pick coincident corner with highest normal dot product (and closest UV0 tie-break)
                        dn_v = dst_nrm[i]
                        best_i = cand[0]
                        best_score = -1e9
                        for ci in cand:
                            score = float(np.dot(dn_v, src_nrm[ci])) * 10.0
                            if src_uv0 is not None and dst_uv0 is not None:
                                score -= float(np.linalg.norm(dst_uv0[i] - src_uv0[ci]))
                            if score > best_score:
                                best_score = score
                                best_i = ci
                        idx = best_i
            if idx is not None:
                out[i] = src_surf[idx]
            else:
                misses.append(i)

        if misses:
            # Distance-capped nearest-neighbor fallback within the same primitive (<= 10mm) for tiny float drift
            max_d2 = 0.01 * 0.01
            m_pos = dst_pos[misses]
            for start in range(0, len(misses), 512):
                chunk = m_pos[start : start + 512]
                d2 = np.sum((chunk[:, None, :] - src_pos[None, :, :]) ** 2, axis=2)
                for j, mi in enumerate(misses[start : start + 512]):
                    row_d2 = d2[j]
                    min_d2 = float(np.min(row_d2))
                    if min_d2 > max_d2:
                        raise RuntimeError(
                            f"_SURFACE_0 transfer miss on '{label}' vert {mi}: nearest distance {math.sqrt(min_d2):.4f}m > 0.01m"
                        )
                    # Among vertices within 1mm of minimum distance, prefer matching normal
                    close = np.where(row_d2 <= min_d2 + 1e-6)[0]
                    if len(close) > 1 and src_nrm is not None and dst_nrm is not None:
                        dots = src_nrm[close] @ dst_nrm[mi]
                        best = int(close[int(np.argmax(dots))])
                    else:
                        best = int(close[0])
                    out[mi] = src_surf[best]
        return out

    transferred = 0
    for m_idx, mesh in enumerate(doc.get("meshes") or []):
        mname = str(mesh.get("name") or f"mesh_{m_idx}")
        base_name = mname.split(".")[0]
        for p_idx, prim in enumerate(mesh.get("primitives") or []):
            attrs = prim.get("attributes") or {}
            # Strip stray COLOR_* attributes injected by Blender glTF round-trip when not present in input
            allowed = (
                orig_attrs.get(f"{mname}#{p_idx}")
                or orig_attrs.get(mname)
                or orig_attrs.get(f"{base_name}#{p_idx}")
                or orig_attrs.get(base_name)
            )
            if allowed is not None:
                for stray in [k for k in list(attrs.keys()) if k.startswith("COLOR_") and k not in allowed]:
                    del attrs[stray]

            if not records or "POSITION" not in attrs:
                continue
            rec = (
                records.get(f"{mname}#{p_idx}")
                or records.get(mname)
                or records.get(f"{base_name}#{p_idx}")
                or records.get(base_name)
            )
            if rec is None:
                continue
            dst_pos = _read_accessor(doc, blob, int(attrs["POSITION"])).astype(np.float32)
            dst_nrm = (
                _read_accessor(doc, blob, int(attrs["NORMAL"])).astype(np.float32)
                if "NORMAL" in attrs
                else None
            )
            dst_uv0 = (
                _read_accessor(doc, blob, int(attrs["TEXCOORD_0"])).astype(np.float32)
                if "TEXCOORD_0" in attrs
                else None
            )
            matched = _match_surface(dst_pos, dst_nrm, dst_uv0, rec[0], rec[1], rec[2], rec[3], f"{mname}#{p_idx}")
            acc_idx = _append_accessor(doc, blob, matched, 5123, "VEC4", normalized=True)
            attrs["_SURFACE_0"] = acc_idx
            transferred += 1

    if surface_meta is not None:
        meta_copy = dict(surface_meta)
        meta_copy["preserved_through_uv2"] = True
        doc.setdefault("asset", {}).setdefault("extras", {})["surface_data"] = meta_copy
    _write_glb_atomic(out_glb, doc, blob)
    return transferred


def _gltf_to_blender_vec(v: list[float], space: str) -> tuple[float, float, float]:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    if space == "gltf_yup":
        return (x, -z, y)
    return (x, y, z)


def _blender_to_gltf_vec(v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (float(v[0]), float(v[2]), -float(v[1]))


def _configure_cycles(scene: Any, samples: int, use_denoise: bool) -> str:
    import bpy

    scene.render.engine = "CYCLES"
    scene.cycles.samples = int(samples)
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.max_bounces = 6
    scene.cycles.diffuse_bounces = 6
    scene.cycles.glossy_bounces = 1
    scene.cycles.transmission_bounces = 0
    scene.cycles.volume_bounces = 0
    scene.cycles.transparent_max_bounces = 2
    scene.cycles.sample_clamp_direct = 0.0
    scene.cycles.sample_clamp_indirect = 10.0
    # Never run 2D OIDN across packed UV2 atlases (OIDN's U-Net bleeds bright light across chart gutters
    # and darkens island edges); chart-isolated 3D joint bilateral denoising runs in NumPy instead.
    scene.cycles.use_denoising = False

    device_used = "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev_type in ("METAL", "CUDA", "OPTIX", "HIP", "ONEAPI"):
            try:
                prefs.compute_device_type = dev_type
                prefs.refresh_devices()
                gpu_devs = [d for d in prefs.devices if d.type == dev_type]
                if gpu_devs:
                    for d in prefs.devices:
                        d.use = d.type == dev_type
                    scene.cycles.device = "GPU"
                    device_used = dev_type
                    break
            except Exception:
                continue
    except Exception:
        pass
    if device_used == "CPU":
        scene.cycles.device = "CPU"
    return device_used


def _is_emissive_only_object(ob: Any) -> bool:
    if ob.type != "MESH" or not ob.data.materials:
        return False
    emissive_count = 0
    total = 0
    for mat in ob.data.materials:
        if mat is None:
            continue
        total += 1
        nt = getattr(mat, "node_tree", None)
        if nt:
            bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf and "Emission Strength" in bsdf.inputs:
                if float(bsdf.inputs["Emission Strength"].default_value) > 0.5:
                    emissive_count += 1
    return total > 0 and emissive_count == total


def _joint_bilateral_denoise(
    rgb: np.ndarray,
    pos_xyz: np.ndarray,
    nrm_xyz: np.ndarray,
    valid_mask: np.ndarray,
    passes: int = 2,
    max_world_dist: float = 0.45,
    min_normal_dot: float = 0.80,
) -> np.ndarray:
    """3D-geometry-guided bilateral filter: smooths Monte Carlo noise strictly within same-surface texels."""
    out = rgb.copy()
    h, w, _ = out.shape
    max_d2 = max_world_dist * max_world_dist
    n_len = np.linalg.norm(nrm_xyz, axis=-1, keepdims=True)
    n_unit = nrm_xyz / np.maximum(n_len, 1e-6)
    for _ in range(passes):
        acc = out * valid_mask[..., None].astype(np.float32) * 2.0
        wsum = valid_mask.astype(np.float32) * 2.0
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                y0_s, y1_s = max(0, -dy), h - max(0, dy)
                x0_s, x1_s = max(0, -dx), w - max(0, dx)
                y0_d, y1_d = max(0, dy), h - max(0, -dy)
                x0_d, x1_d = max(0, dx), w - max(0, -dx)
                vm = valid_mask[y0_s:y1_s, x0_s:x1_s] & valid_mask[y0_d:y1_d, x0_d:x1_d]
                dp = pos_xyz[y0_s:y1_s, x0_s:x1_s] - pos_xyz[y0_d:y1_d, x0_d:x1_d]
                d2 = np.sum(dp * dp, axis=-1)
                ndot = np.sum(n_unit[y0_s:y1_s, x0_s:x1_s] * n_unit[y0_d:y1_d, x0_d:x1_d], axis=-1)
                spatial_w = 1.0 if (dx == 0 or dy == 0) else 0.7071
                geom_w = np.where(vm & (d2 <= max_d2) & (ndot >= min_normal_dot), spatial_w * np.exp(-d2 / (0.5 * max_d2)), 0.0).astype(np.float32)
                acc[y0_d:y1_d, x0_d:x1_d] += out[y0_s:y1_s, x0_s:x1_s] * geom_w[..., None]
                wsum[y0_d:y1_d, x0_d:x1_d] += geom_w
        out = np.where(wsum[..., None] > 1e-6, acc / np.maximum(wsum[..., None], 1e-6), out)
    return out


def _closest_point_on_triangle_2d(pts: np.ndarray, tri: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Closest point of a 2D triangle (3, 2) to each point (N, 2): returns its barycentric weights (N, 3) and distance (N,)."""
    a, b, c = tri[0], tri[1], tri[2]
    best_d2 = np.full(len(pts), np.inf, dtype=np.float64)
    best_w = np.zeros((len(pts), 3), dtype=np.float64)
    for i0, i1 in ((0, 1), (1, 2), (2, 0)):
        p0, e = tri[i0], tri[i1] - tri[i0]
        e2 = float(e @ e)
        t = np.clip(((pts - p0) @ e) / e2, 0.0, 1.0) if e2 > 1e-18 else np.zeros(len(pts))
        d = pts - (p0 + t[:, None] * e)
        d2 = np.sum(d * d, axis=-1)
        better = d2 < best_d2
        best_d2 = np.where(better, d2, best_d2)
        w = np.zeros((len(pts), 3), dtype=np.float64)
        w[:, i0] = 1.0 - t
        w[:, i1] = t
        best_w[better] = w[better]
    v0, v1 = b - a, c - a
    den = float(v0[0] * v1[1] - v0[1] * v1[0])
    if abs(den) > 1e-12:
        rel = pts - a
        w1 = (rel[:, 0] * v1[1] - rel[:, 1] * v1[0]) / den
        w2 = (v0[0] * rel[:, 1] - v0[1] * rel[:, 0]) / den
        inside = (w1 >= 0.0) & (w2 >= 0.0) & (w1 + w2 <= 1.0)
        best_w[inside] = np.stack([1.0 - w1 - w2, w1, w2], axis=-1)[inside]
        best_d2 = np.where(inside, 0.0, best_d2)
    return best_w, np.sqrt(best_d2)


def _claim_uncovered_footprints(
    tri_uv_px: np.ndarray,
    tri_pos: np.ndarray,
    tri_nrm: np.ndarray,
    covered: np.ndarray,
    pos_xyz: np.ndarray,
    nrm_xyz: np.ndarray,
    inset_m: float = 0.005,
) -> np.ndarray:
    """Conservative rasterization for texels the centre-sampled bake missed.

    A triangle whose UV footprint is thinner than a texel can cover no texel centre, so Cycles bakes
    nothing for it and the runtime samples empty atlas there. Every uncovered texel whose square touches
    a triangle (`tri_uv_px` in texel units) is claimed for the nearest such triangle. The world position
    of the triangle point nearest the texel centre, pulled `inset_m` toward the centroid so a sample on an
    edge stays clear of the neighbouring face, and the face normal are written into `pos_xyz` / `nrm_xyz`
    for `_build_texel_sample_mesh`. Returns the claimed mask.
    """
    h, w = covered.shape
    claim_d = np.full((h, w), np.inf, dtype=np.float32)
    lo = np.floor(tri_uv_px.min(axis=1)).astype(np.int64)
    hi = np.floor(tri_uv_px.max(axis=1)).astype(np.int64)
    x0 = np.clip(lo[:, 0], 0, w - 1)
    y0 = np.clip(lo[:, 1], 0, h - 1)
    x1 = np.clip(hi[:, 0], 0, w - 1)
    y1 = np.clip(hi[:, 1], 0, h - 1)
    sat = np.zeros((h + 1, w + 1), dtype=np.int64)
    sat[1:, 1:] = np.cumsum(np.cumsum(~covered, axis=0), axis=1)
    open_count = sat[y1 + 1, x1 + 1] - sat[y0, x1 + 1] - sat[y1 + 1, x0] + sat[y0, x0]
    for ti in np.nonzero(open_count > 0)[0].tolist():
        ys, xs = np.nonzero(~covered[y0[ti] : y1[ti] + 1, x0[ti] : x1[ti] + 1])
        ys += y0[ti]
        xs += x0[ti]
        centers = np.stack([xs + 0.5, ys + 0.5], axis=-1)
        bary, dist = _closest_point_on_triangle_2d(centers, tri_uv_px[ti].astype(np.float64))
        take = (dist <= 0.7072) & (dist < claim_d[ys, xs])
        if not np.any(take):
            continue
        ty, tx = ys[take], xs[take]
        claim_d[ty, tx] = dist[take]
        corners = tri_pos[ti].astype(np.float64)
        centroid = corners.mean(axis=0)
        point = bary[take] @ corners
        to_centroid = centroid - point
        reach = np.linalg.norm(to_centroid, axis=-1, keepdims=True)
        point += to_centroid * np.minimum(0.5, inset_m / np.maximum(reach, 1e-9))
        pos_xyz[ty, tx] = point.astype(np.float32)
        nrm_xyz[ty, tx] = tri_nrm[ti]
    return np.isfinite(claim_d)


def _build_texel_sample_mesh(pos: np.ndarray, nrm: np.ndarray) -> tuple[Any, int, int]:
    """One 2 mm quad per row of `pos` / `nrm` (N, 3), lifted 1 mm off its surface and facing its normal, each
    mapped to its own texel of a compact image (row-major), so Cycles evaluates light at points the lightmap
    raster never sampled. Like the SH probe mesh it receives bake rays but is invisible to the scene.
    """
    import bpy

    n = len(pos)
    tex_w = max(8, int(math.ceil(math.sqrt(n))))
    tex_h = max(8, int(math.ceil(n / tex_w)))
    unit = nrm.astype(np.float64)
    unit /= np.maximum(np.linalg.norm(unit, axis=-1, keepdims=True), 1e-9)
    helper = np.where(np.abs(unit[:, 2:3]) < 0.9, np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]))
    tan = np.cross(helper, unit)
    tan /= np.maximum(np.linalg.norm(tan, axis=-1, keepdims=True), 1e-9)
    bit = np.cross(unit, tan)
    centre = pos.astype(np.float64) + unit * 0.001
    half = 0.001
    corners = np.stack(
        [centre - (tan + bit) * half, centre + (tan - bit) * half, centre + (tan + bit) * half, centre - (tan - bit) * half],
        axis=1,
    )
    me = bpy.data.meshes.new("texel_samples")
    me.from_pydata(corners.reshape(-1, 3).tolist(), [], np.arange(n * 4).reshape(n, 4).tolist())
    idx = np.arange(n)
    ix = (idx % tex_w).astype(np.float64)
    iy = (idx // tex_w).astype(np.float64)
    u0, u1 = (ix + 0.1) / tex_w, (ix + 0.9) / tex_w
    v0, v1 = (iy + 0.1) / tex_h, (iy + 0.9) / tex_h
    loop_uv = np.stack([u0, v0, u1, v0, u1, v1, u0, v1], axis=-1).astype(np.float32)
    me.uv_layers.new(name="UVMap_Samples").data.foreach_set("uv", loop_uv.reshape(-1))

    mat = bpy.data.materials.new("texel_sample_mat")
    mat.use_nodes = True
    bsdf = next(nd for nd in mat.node_tree.nodes if nd.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    bsdf.inputs["Roughness"].default_value = 1.0
    me.materials.append(mat)

    ob = bpy.data.objects.new("texel_samples", me)
    ob.visible_camera = True
    ob.visible_diffuse = False
    ob.visible_glossy = False
    ob.visible_transmission = False
    ob.visible_volume_scatter = False
    ob.visible_shadow = False
    bpy.context.scene.collection.objects.link(ob)
    return ob, tex_w, tex_h


def _heal_and_pad_atlas(
    arr: np.ndarray,
    pos_xyz: np.ndarray,
    covered: np.ndarray,
    valid_mask: np.ndarray,
    heal_passes: int = 8,
    gutter_passes: int = 2,
    max_world_dist: float = 0.65,
) -> np.ndarray:
    """Two-stage chart-isolated dilation:
    1) Heal buried/invalid covered texels ONLY from valid neighbors within `max_world_dist` in 3D world space
       (making cross-room / cross-island light bleed mathematically impossible).
    2) Pad ONLY empty uncovered gutter texels (`~covered`) by `gutter_passes` for clean bilinear edge sampling.
    """
    out = arr.copy()
    valid = valid_mask.copy()
    out[~valid] = 0.0
    h, w, _ = out.shape
    max_d2 = max_world_dist * max_world_dist

    # Stage 1: same-surface buried-seam healing strictly gated by 3D world proximity
    for _ in range(heal_passes):
        need_heal = covered & (~valid)
        if not np.any(need_heal):
            break
        acc = np.zeros_like(out)
        cnt = np.zeros((h, w), dtype=np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                y0_s, y1_s = max(0, -dy), h - max(0, dy)
                x0_s, x1_s = max(0, -dx), w - max(0, dx)
                y0_d, y1_d = max(0, dy), h - max(0, -dy)
                x0_d, x1_d = max(0, dx), w - max(0, -dx)
                vm = valid[y0_s:y1_s, x0_s:x1_s] & need_heal[y0_d:y1_d, x0_d:x1_d]
                dp = pos_xyz[y0_s:y1_s, x0_s:x1_s] - pos_xyz[y0_d:y1_d, x0_d:x1_d]
                d2 = np.sum(dp * dp, axis=-1)
                ok = vm & (d2 <= max_d2)
                acc[y0_d:y1_d, x0_d:x1_d] += out[y0_s:y1_s, x0_s:x1_s] * ok[..., None]
                cnt[y0_d:y1_d, x0_d:x1_d] += ok.astype(np.float32)
        fill = need_heal & (cnt > 0.5)
        if not np.any(fill):
            break
        out[fill] = acc[fill] / cnt[fill, None]
        valid[fill] = True

    # Stage 2: gutter-only padding strictly into uncovered pixels (`~covered`), never overwriting any covered island
    pad_valid = valid.copy()
    for _ in range(gutter_passes):
        empty_gutter = (~covered) & (~pad_valid)
        if not np.any(empty_gutter):
            break
        acc = np.zeros_like(out)
        cnt = np.zeros((h, w), dtype=np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                y0_s, y1_s = max(0, -dy), h - max(0, dy)
                x0_s, x1_s = max(0, -dx), w - max(0, dx)
                y0_d, y1_d = max(0, dy), h - max(0, -dy)
                x0_d, x1_d = max(0, dx), w - max(0, -dx)
                vm = pad_valid[y0_s:y1_s, x0_s:x1_s]
                acc[y0_d:y1_d, x0_d:x1_d] += out[y0_s:y1_s, x0_s:x1_s] * vm[..., None]
                cnt[y0_d:y1_d, x0_d:x1_d] += vm.astype(np.float32)
        fill = empty_gutter & (cnt > 0.5)
        if not np.any(fill):
            break
        out[fill] = acc[fill] / cnt[fill, None]
        pad_valid[fill] = True
    return out


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _save_png_rgba(path: Path, rgba_u8: np.ndarray) -> None:
    """Write bit-exact lossless RGBA8 or RGB8 PNG (zero Blender color-management or alpha premultiply).

    Blender bake buffers are bottom-up (row 0 = v_blender 0). Flipping vertically writes row 0 = v_blender 1 =
    glTF v 0 so Three.js `tex.flipY = false` samples exact TEXCOORD_1 coordinates.
    """
    h, w, c = rgba_u8.shape
    if c not in (3, 4):
        raise ValueError(f"Expected 3 or 4 channels, got {c}")
    color_type = 6 if c == 4 else 2
    # Flip vertically for glTF top-down UV convention (flipY=false)
    top_down = np.ascontiguousarray(rgba_u8[::-1], dtype=np.uint8)
    raw = b"".join(b"\x00" + top_down[y].tobytes() for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=6))
        + _png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.png")
    tmp.write_bytes(png)
    os.replace(tmp, path)


def _read_png_u8(path: Path) -> np.ndarray:
    """Minimal raw PNG reader matching _save_png_rgba (8-bit RGB/RGBA, filter type 0)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    w = h = color_type = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            w, h, _bd, color_type = struct.unpack_from(">IIBB", payload, 0)
        elif tag == b"IDAT":
            idat += payload
        elif tag == b"IEND":
            break
    c = 4 if color_type == 6 else 3
    raw = zlib.decompress(bytes(idat))
    arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w * c + 1))[:, 1:].reshape((h, w, c))
    return arr.copy()


def _encode_rgbm(rgb_linear: np.ndarray, valid_mask: np.ndarray) -> tuple[np.ndarray, float]:
    """Encode HDR linear RGB into lossless RGBA8 RGBM (`decode = rgb * (a * max_range)`) with hue-preserving clamp."""
    lit = rgb_linear[valid_mask] if np.any(valid_mask) else rgb_linear.reshape(-1, 3)
    peak = float(np.percentile(lit, 99.85)) * 1.6 if len(lit) else 1.0
    max_val = float(lit.max()) if len(lit) else 1.0
    # Cap extreme near-emitter singularities (e.g. 5cm inside a brazier bowl) so architectural surfaces keep full precision
    if max_val > max(peak * 2.0, 4.0):
        max_range = max(1.0, peak)
    else:
        max_range = max(1.0, max_val * 1.02)

    # Hue-preserving compression for any pixels exceeding max_range
    c_max = np.max(rgb_linear, axis=-1, keepdims=True)
    scale_down = np.where(c_max > max_range, max_range / np.maximum(c_max, 1e-6), 1.0)
    clamped = np.maximum(rgb_linear * scale_down, 0.0)

    norm = np.clip(clamped / max_range, 0.0, 1.0)
    m_raw = np.max(norm, axis=-1)
    m_q = np.ceil(np.clip(m_raw, 0.0, 1.0) * 255.0)
    m_q = np.where(m_raw > 1e-6, np.maximum(m_q, 1.0), 1.0)
    m_f = m_q / 255.0
    rgb_q = np.round(np.clip(norm / m_f[..., None], 0.0, 1.0) * 255.0).astype(np.uint8)
    rgba = np.empty((rgb_linear.shape[0], rgb_linear.shape[1], 4), dtype=np.uint8)
    rgba[..., :3] = rgb_q
    rgba[..., 3] = np.where(m_raw > 1e-6, m_q, 0.0).astype(np.uint8)
    return rgba, round(max_range, 5)


def _decode_rgbm(rgba_u8: np.ndarray, max_range: float) -> np.ndarray:
    f = rgba_u8.astype(np.float32) / 255.0
    return f[..., :3] * (f[..., 3:4] * max_range)


def _fit_scalar_channel(
    rgb_linear: np.ndarray, valid_mask: np.ndarray
) -> tuple[np.ndarray, list[float], float, float]:
    """Project linear RGB onto dominant tint + gamma-2.0 8-bit scalar intensity; return chroma residual."""
    lit = rgb_linear[valid_mask] if np.any(valid_mask) else rgb_linear.reshape(-1, 3)
    weights = np.sum(lit, axis=-1)
    wsum = float(weights.sum())
    if wsum > 1e-6:
        tint = np.sum(lit * weights[:, None], axis=0) / wsum
        tmax = float(np.max(tint))
        tint = tint / tmax if tmax > 1e-6 else np.array([1.0, 1.0, 1.0], dtype=np.float32)
    else:
        tint = np.array([1.0, 1.0, 1.0], dtype=np.float32)

    denom = max(float(np.dot(tint, tint)), 1e-6)
    scalar = np.clip(np.sum(rgb_linear * tint[None, None, :], axis=-1) / denom, 0.0, None)
    s_lit = scalar[valid_mask] if np.any(valid_mask) else scalar.ravel()
    if len(s_lit):
        s_peak = float(np.percentile(s_lit, 99.85)) * 1.6
        s_max = float(s_lit.max())
        scale = max(1e-3, s_peak if s_max > max(s_peak * 2.0, 4.0) else s_max * 1.02)
    else:
        scale = 1.0
    u8 = np.round(np.sqrt(np.clip(scalar / scale, 0.0, 1.0)) * 255.0).astype(np.uint8)

    # Measure normalized linear RMS chroma residual vs hue-preservingly range-capped reference RGB
    recon_s = ((u8.astype(np.float32) / 255.0) ** 2) * scale
    recon_rgb = recon_s[..., None] * tint[None, None, :]
    if np.any(valid_mask):
        ref_v = rgb_linear[valid_mask]
        ref_max = np.max(ref_v, axis=-1, keepdims=True)
        ref_capped = ref_v * np.where(ref_max > scale, scale / np.maximum(ref_max, 1e-6), 1.0)
        diff = recon_rgb[valid_mask] - ref_capped
        mean_ref = max(float(np.mean(ref_capped)), 1e-5)
        chroma_rms = float(np.sqrt(np.mean(diff * diff))) / mean_ref
    else:
        chroma_rms = 0.0
    return u8, [round(float(c), 5) for c in tint], round(scale, 5), round(chroma_rms, 5)


def _setup_group_lights(scene: Any, group_spec: dict[str, Any], space: str) -> list[Any]:
    """Create temporary Blender lights / world background for one emitter group."""
    import bpy
    from mathutils import Vector

    created: list[Any] = []
    if scene.world is None:
        scene.world = bpy.data.worlds.new("BakeWorld")
    nt = scene.world.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputWorld")
    bg_n = nt.nodes.new("ShaderNodeBackground")
    bg_n.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    bg_n.inputs["Strength"].default_value = 0.0
    nt.links.new(bg_n.outputs["Background"], out_n.inputs["Surface"])

    kind = str(group_spec.get("kind", "emitters"))
    if kind == "sky":
        col = group_spec.get("color", [0.6, 0.72, 0.9])
        strength = float(group_spec.get("strength", 1.0))
        bg_n.inputs["Color"].default_value = (float(col[0]), float(col[1]), float(col[2]), 1.0)
        # Mask sky to the upper hemisphere (ray.z > -0.02) so subterranean undersides never receive sky from below earth
        tc_n = nt.nodes.new("ShaderNodeTexCoord")
        sep_n = nt.nodes.new("ShaderNodeSeparateXYZ")
        gt_n = nt.nodes.new("ShaderNodeMath")
        gt_n.operation = "GREATER_THAN"
        gt_n.inputs[1].default_value = -0.02
        mul_n = nt.nodes.new("ShaderNodeMath")
        mul_n.operation = "MULTIPLY"
        mul_n.inputs[1].default_value = strength
        nt.links.new(tc_n.outputs["Generated"], sep_n.inputs["Vector"])
        nt.links.new(sep_n.outputs["Z"], gt_n.inputs[0])
        nt.links.new(gt_n.outputs["Value"], mul_n.inputs[0])
        nt.links.new(mul_n.outputs["Value"], bg_n.inputs["Strength"])
        if "sun_dir" in group_spec:
            sdir = Vector(_gltf_to_blender_vec(group_spec["sun_dir"], space)).normalized()
            ld = bpy.data.lights.new("bake_sun", type="SUN")
            scol = group_spec.get("sun_color", [1.0, 0.92, 0.8])
            ld.color = (float(scol[0]), float(scol[1]), float(scol[2]))
            ld.energy = float(group_spec.get("sun_strength", 3.0))
            ld.angle = math.radians(float(group_spec.get("sun_angle_deg", 2.0)))
            lo = bpy.data.objects.new("bake_sun", ld)
            # Blender sun shines along local -Z; align local +Z with direction toward sun
            lo.rotation_mode = "QUATERNION"
            lo.rotation_quaternion = sdir.to_track_quat("Z", "Y")
            scene.collection.objects.link(lo)
            created.append(lo)
    else:
        for idx, em in enumerate(group_spec.get("emitters") or []):
            ek = str(em.get("kind", "point")).upper()
            pos = _gltf_to_blender_vec(em["position"], space)
            col = em.get("color", [1.0, 0.85, 0.65])
            energy = float(em.get("energy", 50.0))
            if ek == "AREA":
                ld = bpy.data.lights.new(f"bake_area_{idx}", type="AREA")
                ld.shape = "RECTANGLE"
                sz = em.get("size", [2.0, 2.0])
                ld.size = float(sz[0]) if isinstance(sz, list) else float(sz)
                ld.size_y = float(sz[1]) if isinstance(sz, list) else float(sz)
                ld.color = (float(col[0]), float(col[1]), float(col[2]))
                ld.energy = energy
                lo = bpy.data.objects.new(f"bake_area_{idx}", ld)
                lo.location = pos
                if "normal" in em:
                    nrm = Vector(_gltf_to_blender_vec(em["normal"], space)).normalized()
                    # Area light emits along local -Z
                    lo.rotation_mode = "QUATERNION"
                    lo.rotation_quaternion = (-nrm).to_track_quat("Z", "Y")
            elif ek == "SPOT":
                ld = bpy.data.lights.new(f"bake_spot_{idx}", type="SPOT")
                ld.color = (float(col[0]), float(col[1]), float(col[2]))
                ld.energy = energy
                ld.shadow_soft_size = float(em.get("radius", 0.15))
                ld.spot_size = math.radians(float(em.get("spot_deg", 65.0)))
                ld.spot_blend = 0.35
                lo = bpy.data.objects.new(f"bake_spot_{idx}", ld)
                lo.location = pos
                if "normal" in em:
                    nrm = Vector(_gltf_to_blender_vec(em["normal"], space)).normalized()
                    lo.rotation_mode = "QUATERNION"
                    lo.rotation_quaternion = (-nrm).to_track_quat("Z", "Y")
            else:
                ld = bpy.data.lights.new(f"bake_pt_{idx}", type="POINT")
                ld.color = (float(col[0]), float(col[1]), float(col[2]))
                ld.energy = energy
                ld.shadow_soft_size = float(em.get("radius", 0.14))
                lo = bpy.data.objects.new(f"bake_pt_{idx}", ld)
                lo.location = pos
            scene.collection.objects.link(lo)
            created.append(lo)
    return created


def _cleanup_lights(objs: list[Any]) -> None:
    import bpy

    for ob in objs:
        data = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if data is not None and data.users == 0:
            bpy.data.lights.remove(data)


def _extract_probe_points_from_nav(nav_path: Path, spacing: float, height_m: float = 1.15) -> list[dict[str, Any]]:
    """Sample chest-height room/zone-tagged probe coordinates from a `blueprint-nav/1` JSON."""
    nav = json.loads(nav_path.read_text(encoding="utf-8"))
    if nav.get("schema") != "blueprint-nav/1":
        raise ValueError(f"Unsupported nav schema: {nav.get('schema')}")
    probes: list[dict[str, Any]] = []
    for layer in nav.get("layers") or []:
        lid = str(layer["id"])
        zone = str(layer["zone"])
        ox, oz = float(layer["origin_xz"][0]), float(layer["origin_xz"][1])
        cell = float(layer["cell"])
        cols, rows = int(layer["cols"]), int(layer["rows"])
        y_base = float(layer["y_base"])
        y_mm = layer["y_mm"]
        flags = layer["flags"]
        step = max(1, int(round(spacing / max(cell, 1e-4))))
        # Sample on a regular grid with half-step offset so small corridors always get probes
        picked = 0
        for r in range(step // 2, rows, step):
            for c in range(step // 2, cols, step):
                idx = r * cols + c
                if (int(flags[idx]) & 1) == 0:
                    continue
                gx = ox + (c + 0.5) * cell
                gz = oz + (r + 0.5) * cell
                gy = y_base + float(y_mm[idx]) * 0.001 + height_m
                probes.append({"p": [round(gx, 4), round(gy, 4), round(gz, 4)], "layer": lid, "zone": zone})
                picked += 1
        # Guarantee at least 1 probe on narrow layers
        if picked == 0:
            for r in range(rows):
                for c in range(cols):
                    idx = r * cols + c
                    if int(flags[idx]) & 1:
                        gx = ox + (c + 0.5) * cell
                        gz = oz + (r + 0.5) * cell
                        gy = y_base + float(y_mm[idx]) * 0.001 + height_m
                        probes.append({"p": [round(gx, 4), round(gy, 4), round(gz, 4)], "layer": lid, "zone": zone})
                        break
                if probes and probes[-1]["layer"] == lid:
                    break
    return probes


def _build_probe_octahedron_mesh(
    probes: list[dict[str, Any]],
    face_px: int = 4,
) -> tuple[Any, int, int, np.ndarray]:
    """Create one invisible-to-scene white mesh holding 2 cm octahedra (8 faces/probe) packed in a tiny atlas."""
    import bpy
    import bmesh

    n_probes = len(probes)
    # Each probe occupies an 8*face_px x face_px strip (8 faces side by side)
    cols_probes = max(1, int(math.ceil(math.sqrt(n_probes / 4.0))))
    rows_probes = max(1, int(math.ceil(n_probes / cols_probes)))
    tex_w = cols_probes * 8 * face_px
    tex_h = rows_probes * face_px
    # Round up to multiple of 4
    tex_w = max(32, ((tex_w + 3) // 4) * 4)
    tex_h = max(8, ((tex_h + 3) // 4) * 4)

    # Regular octahedron vertices (radius 0.025m) and 8 unit face normals in Blender Z-up
    r = 0.025
    oct_v = [(r, 0, 0), (-r, 0, 0), (0, r, 0), (0, -r, 0), (0, 0, r), (0, 0, -r)]
    oct_f = [
        (0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4),
        (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5),
    ]
    # Precompute unit face normals in glTF Y-up for SH projection
    face_normals_gltf = np.zeros((8, 3), dtype=np.float64)
    for fi, (a, b, c) in enumerate(oct_f):
        va, vb, vc = np.array(oct_v[a]), np.array(oct_v[b]), np.array(oct_v[c])
        fn = np.cross(vb - va, vc - va)
        fn = fn / max(np.linalg.norm(fn), 1e-12)
        face_normals_gltf[fi] = np.array(_blender_to_gltf_vec((fn[0], fn[1], fn[2])), dtype=np.float64)

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap_Probes")

    for pi, pr in enumerate(probes):
        bx, by, bz = _gltf_to_blender_vec(pr["p"], "gltf_yup")
        bverts = [bm.verts.new((bx + vx, by + vy, bz + vz)) for (vx, vy, vz) in oct_v]
        pc = pi % cols_probes
        pr_row = pi // cols_probes
        for fi, (a, b, c) in enumerate(oct_f):
            face = bm.faces.new((bverts[a], bverts[b], bverts[c]))
            px0 = (pc * 8 + fi) * face_px
            py0 = pr_row * face_px
            u0 = (px0 + 0.25) / tex_w
            u1 = (px0 + face_px - 0.25) / tex_w
            v0 = (py0 + 0.25) / tex_h
            v1 = (py0 + face_px - 0.25) / tex_h
            tri_uvs = ((u0, v0), (u1, v0), (0.5 * (u0 + u1), v1))
            for loop, uv in zip(face.loops, tri_uvs):
                loop[uv_layer].uv = uv

    me = bpy.data.meshes.new("probe_octahedra")
    bm.to_mesh(me)
    bm.free()

    mat = bpy.data.materials.new("probe_white_mat")
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    bsdf.inputs["Roughness"].default_value = 1.0
    me.materials.append(mat)

    ob = bpy.data.objects.new("probe_octahedra", me)
    # Bake rays require visible_camera=True; disabling diffuse/glossy/shadow keeps probes invisible to the scene
    ob.visible_camera = True
    ob.visible_diffuse = False
    ob.visible_glossy = False
    ob.visible_transmission = False
    ob.visible_volume_scatter = False
    ob.visible_shadow = False
    bpy.context.scene.collection.objects.link(ob)
    return ob, tex_w, tex_h, face_normals_gltf


def _fit_octahedron_sh_l1(
    probe_img: np.ndarray,
    n_probes: int,
    face_normals_gltf: np.ndarray,
    face_px: int = 4,
) -> list[list[list[float]]]:
    """Fit 4-coefficient L1 RGB spherical harmonics [c0, c1_y, c2_z, c3_x] for each probe in glTF Y-up."""
    tex_h, tex_w, _ = probe_img.shape
    cols_probes = max(1, int(math.ceil(math.sqrt(n_probes / 4.0))))

    # Design matrix matching Three.js `getLightProbeIrradiance` L0+L1 basis:
    # Three.js evaluates: c0 * 0.886227 + c1 * (1.023326 * n.y) + c2 * (1.023326 * n.z) + c3 * (1.023326 * n.x)
    # Wait: Cycles DIFFUSE bake outputs radiosity R = E / PI, and Three.js irradiance = E = R * PI!
    # So we fit directly to E = R * PI using Three.js's exact L1 SH evaluation basis so passing
    # sh[0..3] straight into THREE.SphericalHarmonics3 / LightProbe reproduces E exact!
    A = np.zeros((8, 4), dtype=np.float64)
    for fi in range(8):
        nx, ny, nz = face_normals_gltf[fi]
        A[fi, 0] = 0.886227
        A[fi, 1] = 1.023326 * ny
        A[fi, 2] = 1.023326 * nz
        A[fi, 3] = 1.023326 * nx
    pinv_A = np.linalg.pinv(A)  # (4, 8)

    out_sh: list[list[list[float]]] = []
    for pi in range(n_probes):
        pc = pi % cols_probes
        pr_row = pi // cols_probes
        samples = np.zeros((8, 3), dtype=np.float64)
        for fi in range(8):
            px0 = (pc * 8 + fi) * face_px
            py0 = pr_row * face_px
            patch = probe_img[py0 : py0 + face_px, px0 : px0 + face_px, :3]
            # Average center pixels (avoids triangle edge bleed)
            if face_px >= 4:
                center = patch[1 : face_px - 1, 1 : face_px - 1]
                samples[fi] = np.mean(center, axis=(0, 1)) * math.pi
            else:
                samples[fi] = np.mean(patch, axis=(0, 1)) * math.pi
        coeffs = pinv_A @ samples  # (4, 3)
        out_sh.append([[round(float(v), 5) for v in row] for row in coeffs])
    return out_sh


def bake_light_basis(
    glb_path: Path,
    rig_path: Path,
    out_dir: Path,
    out_glb: Path | None = None,
    size: int = 512,
    samples: int = 48,
    margin_px: int = 4,
    mode: str = "both",
    nav_path: Path | None = None,
    probes_only: bool = False,
    image_format: str = "JPEG",
    use_denoise: bool = True,
) -> dict[str, Any]:
    import bpy
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    rig = json.loads(rig_path.read_text(encoding="utf-8"))
    space = str(rig.get("coordinate_space", "gltf_yup"))
    groups_cfg: dict[str, dict[str, Any]] = rig.get("groups") or {}
    if not groups_cfg:
        raise ValueError(f"No light groups found in rig: {rig_path}")

    # Capture `_SURFACE_0` before Blender re-imports & re-exports the GLB
    surface0_records, orig_attrs, surface0_meta = _extract_surface0_records(glb_path)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    scene = bpy.context.scene
    device = _configure_cycles(scene, samples=samples, use_denoise=use_denoise)

    # Disable any punctual lights imported from the input GLB so only active rig groups contribute
    for ob in list(bpy.data.objects):
        if ob.type == "LIGHT":
            ob.hide_render = True
            ob.hide_viewport = True

    all_meshes = [o for o in bpy.data.objects if o.type == "MESH" and len(o.data.polygons) > 0]
    receivers: list[Any] = []
    emissive_meshes: list[Any] = []
    for o in all_meshes:
        if _is_emissive_only_object(o):
            emissive_meshes.append(o)
        else:
            receivers.append(o)

    if not receivers:
        raise RuntimeError(f"No non-emissive receiver meshes found in {glb_path}")

    # 1. Generate shared non-overlapping UV2 (`TEXCOORD_1`) across all receivers & export UV2 GLB
    final_glb_path = out_glb if out_glb is not None else glb_path
    if not probes_only:
        margin_uv = max(0.001, float(margin_px) / float(size))
        bpy.ops.object.select_all(action="DESELECT")
        for o in receivers:
            # Make instanced receiver meshes single-user so differently positioned copies get independent UV2 charts
            if o.data.users > 1:
                o.data = o.data.copy()
            # Always bind the lightmap chart strictly to UV slot index 1 (`TEXCOORD_1`), even on rebake
            if len(o.data.uv_layers) == 0:
                o.data.uv_layers.new(name="UVMap")
            while len(o.data.uv_layers) > 2:
                o.data.uv_layers.remove(o.data.uv_layers[-1])
            if len(o.data.uv_layers) == 1:
                uv2 = o.data.uv_layers.new(name="UVMap_Lightmap")
            else:
                uv2 = o.data.uv_layers[1]
                uv2.name = "UVMap_Lightmap"
            o.data.uv_layers.active = uv2
            o.select_set(True)
        bpy.context.view_layer.objects.active = receivers[0]
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        # Project without per-object scale_to_bounds so UV scale tracks world surface area,
        # then equalize texel density across all receivers before tight packing.
        bpy.ops.uv.smart_project(
            angle_limit=math.radians(72.0),
            island_margin=0.0,
            area_weight=1.0,
            correct_aspect=True,
            scale_to_bounds=False,
        )
        bpy.ops.uv.select_all(action="SELECT")
        bpy.ops.uv.average_islands_scale()
        bpy.ops.uv.pack_islands(
            margin=margin_uv,
            margin_method="ADD",
            scale=True,
            rotate=True,
        )
        bpy.ops.object.mode_set(mode="OBJECT")

        # Export UV2-bearing GLB cleanly (preserving sections, sockets, cutaways, walkable extras)
        bpy.ops.object.select_all(action="SELECT")
        tmp_glb = final_glb_path.with_suffix(".uv2.tmp.glb")
        bpy.ops.export_scene.gltf(
            filepath=str(tmp_glb),
            export_format="GLB",
            export_yup=True,
            export_apply=False,
            export_texcoords=True,
            export_normals=True,
            export_materials="EXPORT",
            export_image_format=image_format,
            export_extras=True,
            export_attributes=False,
        )
        os.replace(tmp_glb, final_glb_path)
        n_tr = _transfer_surface0_to_glb(final_glb_path, surface0_records, orig_attrs, surface0_meta)
        if surface0_records:
            print(f"[bake_light_basis] preserved _SURFACE_0 on {n_tr} primitive(s) in {final_glb_path.name}")

    # 2. Disable flame/emissive-only shadows & zero material emission so only active rig emitters radiate
    for o in emissive_meshes:
        o.visible_shadow = False
        o.visible_diffuse = False
        o.visible_glossy = False
    for mat in bpy.data.materials:
        nt = getattr(mat, "node_tree", None)
        if nt:
            for node in nt.nodes:
                if node.type == "BSDF_PRINCIPLED" and "Emission Strength" in node.inputs:
                    node.inputs["Emission Strength"].default_value = 0.0

    # 3. Build unified world-space occluder BVH (including physical cutaway roofs!) for buried-texel check
    bm_occ = bmesh.new()
    deps = bpy.context.evaluated_depsgraph_get()
    for o in receivers:
        ev = o.evaluated_get(deps)
        me_tmp = ev.to_mesh()
        me_tmp.transform(o.matrix_world)
        bm_occ.from_mesh(me_tmp)
        ev.to_mesh_clear()
    bmesh.ops.triangulate(bm_occ, faces=list(bm_occ.faces))
    occ_bvh = BVHTree.FromBMesh(bm_occ)
    bm_occ.free()

    # 4. Prepare joined receiver bake target & measure coverage + buried backface texels
    joined_bake = None
    covered = np.ones((size, size), dtype=bool)
    buried_candidate = np.zeros((size, size), dtype=bool)
    valid_mask = np.ones((size, size), dtype=bool)
    pos_xyz = np.zeros((size, size, 3), dtype=np.float32)
    nrm_xyz = np.zeros((size, size, 3), dtype=np.float32)
    fill_ratio = 0.0
    buried_count = 0
    claimed_count = 0
    claimed = np.zeros((size, size), dtype=bool)
    sample_ob = None
    sample_w = sample_h = 0

    if not probes_only:
        bpy.ops.object.select_all(action="DESELECT")
        for o in receivers:
            o.select_set(True)
        bpy.context.view_layer.objects.active = receivers[0]
        bpy.ops.object.duplicate()
        dups = list(bpy.context.selected_objects)
        bpy.ops.object.join()
        joined_bake = bpy.context.active_object
        joined_bake.name = "__lightmap_bake_target__"
        # Hide original receiver meshes from render so the joined bake target does not double-occlude itself
        for o in receivers:
            o.hide_render = True
            o.visible_camera = False
            o.visible_diffuse = False
            o.visible_glossy = False
            o.visible_shadow = False
        joined_bake.visible_diffuse = True
        joined_bake.visible_shadow = True
        joined_bake.data.uv_layers.active = joined_bake.data.uv_layers["UVMap_Lightmap"]

        # Helper to bake a 1-sample Geometry attribute (Position or Normal) into float32 (H, W, 4)
        def _bake_geom_channel(socket_name: str) -> np.ndarray:
            aux_img = bpy.data.images.new(f"aux_{socket_name}", width=size, height=size, alpha=True, float_buffer=True)
            aux_img.colorspace_settings.name = "Non-Color"
            # Zero alpha explicitly so uncovered UV gutter pixels have alpha=0 while rasterized texels get alpha=1
            aux_img.pixels.foreach_set(np.zeros(size * size * 4, dtype=np.float32))
            aux_mat = bpy.data.materials.new(f"aux_mat_{socket_name}")
            aux_mat.use_nodes = True
            nt = aux_mat.node_tree
            nt.nodes.clear()
            g_node = nt.nodes.new("ShaderNodeNewGeometry")
            e_node = nt.nodes.new("ShaderNodeEmission")
            o_node = nt.nodes.new("ShaderNodeOutputMaterial")
            t_node = nt.nodes.new("ShaderNodeTexImage")
            t_node.image = aux_img
            nt.links.new(g_node.outputs[socket_name], e_node.inputs["Color"])
            nt.links.new(e_node.outputs["Emission"], o_node.inputs["Surface"])
            nt.nodes.active = t_node

            orig_mats = list(joined_bake.data.materials)
            n_polys = len(joined_bake.data.polygons)
            saved_mat_indices = np.empty(n_polys, dtype=np.int32)
            joined_bake.data.polygons.foreach_get("material_index", saved_mat_indices)
            joined_bake.data.materials.clear()
            joined_bake.data.materials.append(aux_mat)
            prev_s = scene.cycles.samples
            prev_d = scene.cycles.use_denoising
            prev_c = scene.render.bake.use_clear
            scene.cycles.samples = 1
            scene.cycles.use_denoising = False
            scene.render.bake.margin = 0
            scene.render.bake.use_clear = False
            bpy.ops.object.select_all(action="DESELECT")
            joined_bake.select_set(True)
            bpy.context.view_layer.objects.active = joined_bake
            bpy.ops.object.bake(type="EMIT")
            scene.cycles.samples = prev_s
            scene.cycles.use_denoising = prev_d
            scene.render.bake.use_clear = prev_c

            buf = np.empty(size * size * 4, dtype=np.float32)
            aux_img.pixels.foreach_get(buf)
            arr = buf.reshape((size, size, 4))

            joined_bake.data.materials.clear()
            for m in orig_mats:
                joined_bake.data.materials.append(m)
            joined_bake.data.polygons.foreach_set("material_index", saved_mat_indices)
            bpy.data.materials.remove(aux_mat)
            bpy.data.images.remove(aux_img)
            return arr

        pos_arr = _bake_geom_channel("Position")
        nrm_arr = _bake_geom_channel("Normal")
        pos_xyz = pos_arr[..., :3]
        nrm_xyz = nrm_arr[..., :3]
        baked = pos_arr[..., 3] > 0.5
        fill_ratio = float(np.mean(baked))

        bake_me = joined_bake.data
        bake_me.calc_loop_triangles()
        n_tri = len(bake_me.loop_triangles)
        tri_loops = np.empty(n_tri * 3, dtype=np.int32)
        tri_verts = np.empty(n_tri * 3, dtype=np.int32)
        tri_nrm = np.empty(n_tri * 3, dtype=np.float32)
        bake_me.loop_triangles.foreach_get("loops", tri_loops)
        bake_me.loop_triangles.foreach_get("vertices", tri_verts)
        bake_me.loop_triangles.foreach_get("normal", tri_nrm)
        loop_uv = np.empty(len(bake_me.loops) * 2, dtype=np.float32)
        bake_me.uv_layers["UVMap_Lightmap"].data.foreach_get("uv", loop_uv)
        vert_co = np.empty(len(bake_me.vertices) * 3, dtype=np.float32)
        bake_me.vertices.foreach_get("co", vert_co)
        world = np.array(joined_bake.matrix_world, dtype=np.float64)
        world_co = vert_co.reshape(-1, 3) @ world[:3, :3].T + world[:3, 3]
        world_nrm = tri_nrm.reshape(-1, 3) @ np.linalg.inv(world[:3, :3])
        world_nrm /= np.maximum(np.linalg.norm(world_nrm, axis=-1, keepdims=True), 1e-9)
        claimed = _claim_uncovered_footprints(
            loop_uv.reshape(-1, 2)[tri_loops].reshape(n_tri, 3, 2) * float(size),
            world_co[tri_verts].reshape(n_tri, 3, 3),
            world_nrm.astype(np.float32),
            baked,
            pos_xyz,
            nrm_xyz,
        )
        claimed_count = int(np.sum(claimed))
        covered = baked | claimed
        if claimed_count:
            sample_ob, sample_w, sample_h = _build_texel_sample_mesh(pos_xyz[claimed], nrm_xyz[claimed])

        # Backface invalidation candidate mask: only texels with a short (<= 0.25m) outward backface hit
        # AND near-zero raw Cycles radiance are genuinely buried inside an overlapping solid (prevents false
        # positives on thin hollow props, banners, or curved surfaces hit by real light).
        buried_candidate = np.zeros((size, size), dtype=bool)
        ys, xs = np.where(covered)
        for y_i, x_i in zip(ys.tolist(), xs.tolist()):
            n_vec = Vector((float(nrm_arr[y_i, x_i, 0]), float(nrm_arr[y_i, x_i, 1]), float(nrm_arr[y_i, x_i, 2])))
            if n_vec.length < 0.5:
                buried_candidate[y_i, x_i] = True
                continue
            n_vec.normalize()
            p_vec = Vector((float(pos_arr[y_i, x_i, 0]), float(pos_arr[y_i, x_i, 1]), float(pos_arr[y_i, x_i, 2])))
            loc, hit_n, _fi, _dist = occ_bvh.ray_cast(p_vec + n_vec * 0.004, n_vec, 0.25)
            if loc is not None and hit_n is not None and hit_n.dot(n_vec) > 0.35:
                buried_candidate[y_i, x_i] = True

        valid_mask = covered & (~buried_candidate)
        buried_count = int(np.sum(buried_candidate))
        print(
            f"[bake_light_basis] UV2 {size}x{size} fill={fill_ratio*100:.1f}%, "
            f"buried_seam_candidates={buried_count}, sub_texel_claimed={claimed_count}"
        )

    # 5. Optional room-tagged SH probes mesh (reject probes buried inside solid geometry via BVH)
    probes: list[dict[str, Any]] = []
    probe_ob = None
    probe_w = probe_h = 0
    probe_face_normals = np.zeros((8, 3), dtype=np.float64)
    if nav_path is not None and nav_path.is_file():
        probe_spacing = float(rig.get("probe_spacing", 1.5))
        raw_probes = _extract_probe_points_from_nav(nav_path, spacing=probe_spacing)
        axis_dirs = [
            Vector((1.0, 0.0, 0.0)),
            Vector((-1.0, 0.0, 0.0)),
            Vector((0.0, 1.0, 0.0)),
            Vector((0.0, -1.0, 0.0)),
            Vector((0.0, 0.0, 1.0)),
            Vector((0.0, 0.0, -1.0)),
        ]
        buried_probes = 0
        for pr in raw_probes:
            bpos = Vector(_gltf_to_blender_vec(pr["p"], "gltf_yup"))
            backface_hits = 0
            for ad in axis_dirs:
                h_loc, h_nrm, _h_idx, _h_dist = occ_bvh.ray_cast(bpos, ad, 2.0)
                if h_loc is not None and h_nrm is not None and h_nrm.dot(ad) > 0.25:
                    backface_hits += 1
            if backface_hits >= 4:
                buried_probes += 1
                continue
            probes.append(pr)
        if buried_probes:
            print(f"[bake_light_basis] skipped {buried_probes} probe(s) buried inside solid geometry")
        if probes:
            probe_ob, probe_w, probe_h, probe_face_normals = _build_probe_octahedron_mesh(probes, face_px=4)
            print(f"[bake_light_basis] prepared {len(probes)} room-tagged SH probes ({probe_w}x{probe_h} octahedron atlas)")

    # 6. Bake each separable light group
    group_ids = sorted(groups_cfg.keys())
    raw_rgb_maps: dict[str, np.ndarray] = {}
    probe_sh_by_group: dict[str, list[list[list[float]]]] = {}

    # Prepare active Image Texture bake target nodes on all materials of joined_bake
    bake_img = None
    bake_nodes: list[tuple[Any, Any]] = []
    if joined_bake is not None:
        bake_img = bpy.data.images.new("lb_active_bake", width=size, height=size, alpha=False, float_buffer=True)
        bake_img.colorspace_settings.name = "Non-Color"
        seen_mats: set[Any] = set()
        for slot in joined_bake.material_slots:
            mat = slot.material
            if mat is None or mat in seen_mats or not getattr(mat, "node_tree", None):
                continue
            seen_mats.add(mat)
            nt = mat.node_tree
            node = nt.nodes.new("ShaderNodeTexImage")
            node.image = bake_img
            nt.nodes.active = node
            bake_nodes.append((nt, node))

    probe_img_bpy = None
    if probe_ob is not None:
        probe_img_bpy = bpy.data.images.new("lb_probe_bake", width=probe_w, height=probe_h, alpha=False, float_buffer=True)
        probe_img_bpy.colorspace_settings.name = "Non-Color"
        pnt = probe_ob.data.materials[0].node_tree
        pnode = pnt.nodes.new("ShaderNodeTexImage")
        pnode.image = probe_img_bpy
        pnt.nodes.active = pnode

    sample_img = None
    if sample_ob is not None:
        sample_img = bpy.data.images.new("lb_texel_samples", width=sample_w, height=sample_h, alpha=False, float_buffer=True)
        sample_img.colorspace_settings.name = "Non-Color"
        snt = sample_ob.data.materials[0].node_tree
        snode = snt.nodes.new("ShaderNodeTexImage")
        snode.image = sample_img
        snt.nodes.active = snode

    scene.render.bake.use_pass_direct = True
    scene.render.bake.use_pass_indirect = True
    scene.render.bake.use_pass_color = False
    scene.render.bake.margin = 0

    for gid in group_ids:
        tg = time.time()
        gspec = groups_cfg[gid]
        light_objs = _setup_group_lights(scene, gspec, space)
        try:
            if joined_bake is not None and bake_img is not None:
                bake_img.pixels.foreach_set(np.zeros(size * size * 4, dtype=np.float32))
                bpy.ops.object.select_all(action="DESELECT")
                joined_bake.select_set(True)
                bpy.context.view_layer.objects.active = joined_bake
                bpy.ops.object.bake(type="DIFFUSE")
                buf = np.empty(size * size * 4, dtype=np.float32)
                bake_img.pixels.foreach_get(buf)
                rgb = np.maximum(buf.reshape((size, size, 4))[..., :3], 0.0)
                if sample_ob is not None and sample_img is not None:
                    prev_sample_denoise = scene.cycles.use_denoising
                    scene.cycles.use_denoising = False
                    sample_img.pixels.foreach_set(np.zeros(sample_w * sample_h * 4, dtype=np.float32))
                    bpy.ops.object.select_all(action="DESELECT")
                    sample_ob.select_set(True)
                    bpy.context.view_layer.objects.active = sample_ob
                    bpy.ops.object.bake(type="DIFFUSE")
                    scene.cycles.use_denoising = prev_sample_denoise
                    sbuf = np.empty(sample_w * sample_h * 4, dtype=np.float32)
                    sample_img.pixels.foreach_get(sbuf)
                    rgb[claimed] = np.maximum(sbuf.reshape((-1, 4))[:claimed_count, :3], 0.0)
                # Keep any buried_candidate texel that Cycles actually lit (never discard real lit prop faces!)
                group_valid = covered & (~(buried_candidate & (np.max(rgb, axis=-1) < 1e-3)))
                if use_denoise:
                    rgb = _joint_bilateral_denoise(rgb, pos_xyz, nrm_xyz, group_valid, passes=2)
                rgb = _heal_and_pad_atlas(
                    rgb,
                    pos_xyz,
                    covered,
                    group_valid,
                    heal_passes=8,
                    gutter_passes=max(1, min(2, margin_px // 2)),
                    max_world_dist=0.65,
                )
                raw_rgb_maps[gid] = rgb

            if probe_ob is not None and probe_img_bpy is not None:
                # Disable OIDN on tiny 4px probe faces so adjacent octahedron faces never blur together
                prev_probe_denoise = scene.cycles.use_denoising
                prev_probe_samples = scene.cycles.samples
                scene.cycles.use_denoising = False
                scene.cycles.samples = max(prev_probe_samples, 64)
                probe_img_bpy.pixels.foreach_set(np.zeros(probe_w * probe_h * 4, dtype=np.float32))
                bpy.ops.object.select_all(action="DESELECT")
                probe_ob.select_set(True)
                bpy.context.view_layer.objects.active = probe_ob
                bpy.ops.object.bake(type="DIFFUSE")
                scene.cycles.use_denoising = prev_probe_denoise
                scene.cycles.samples = prev_probe_samples
                pbuf = np.empty(probe_w * probe_h * 4, dtype=np.float32)
                probe_img_bpy.pixels.foreach_get(pbuf)
                parr = np.maximum(pbuf.reshape((probe_h, probe_w, 4)), 0.0)
                probe_sh_by_group[gid] = _fit_octahedron_sh_l1(parr, len(probes), probe_face_normals, face_px=4)
        finally:
            _cleanup_lights(light_objs)
        print(
            f"[bake_light_basis] group '{gid}' baked in {time.time() - tg:.2f}s "
            f"(device={device}, max={float(raw_rgb_maps[gid].max()) if gid in raw_rgb_maps else 0.0:.3f})"
        )

    # 7. Encode RGBM and/or Scalar atlases + write `light-basis/1` manifest
    rgbm_entries: dict[str, Any] = {}
    scalar_atlases: list[dict[str, Any]] = []
    scalar_groups_meta: dict[str, Any] = {}

    if not probes_only:
        if mode in ("rgbm", "both"):
            for gid in group_ids:
                rgba_u8, max_range = _encode_rgbm(raw_rgb_maps[gid], valid_mask)
                fname = f"lm_{gid}_rgbm.png"
                _save_png_rgba(out_dir / fname, rgba_u8)
                rgbm_entries[gid] = {
                    "file": fname,
                    "encoding": "rgbm8",
                    "max_range": max_range,
                }

        if mode in ("scalar", "both"):
            # Pack 3 scalar gamma-2.0 channels per RGB8 PNG
            for batch_idx in range(0, len(group_ids), 3):
                chunk = group_ids[batch_idx : batch_idx + 3]
                packed = np.zeros((size, size, 3), dtype=np.uint8)
                channels_meta: list[dict[str, Any]] = []
                for ch_i, gid in enumerate(chunk):
                    u8, tint, scale, chroma_rms = _fit_scalar_channel(raw_rgb_maps[gid], valid_mask)
                    packed[..., ch_i] = u8
                    c_info = {
                        "group": gid,
                        "channel": ("r", "g", "b")[ch_i],
                        "tint": tint,
                        "scale": scale,
                        "chroma_residual_rms": chroma_rms,
                    }
                    channels_meta.append(c_info)
                    scalar_groups_meta[gid] = {
                        "atlas_index": len(scalar_atlases),
                        **c_info,
                    }
                fname = f"lm_scalar_{len(scalar_atlases)}.png"
                _save_png_rgba(out_dir / fname, packed)
                scalar_atlases.append(
                    {
                        "file": fname,
                        "encoding": "scalar_gamma2_rgb8",
                        "channels": channels_meta,
                    }
                )

    probes_out: list[dict[str, Any]] = []
    for pi, pr in enumerate(probes):
        sh_map = {gid: probe_sh_by_group[gid][pi] for gid in group_ids if gid in probe_sh_by_group}
        probes_out.append({**pr, "sh": sh_map})

    validated_apertures: list[dict[str, Any]] = []
    for idx, ap in enumerate(rig.get("apertures") or []):
        if not isinstance(ap, dict):
            raise ValueError(f"rig.apertures[{idx}] must be an object")
        ap_grp = ap.get("group")
        if not isinstance(ap_grp, str) or ap_grp not in groups_cfg:
            raise ValueError(f"rig.apertures[{idx}].group must name a defined light group, got {ap_grp!r}")
        validated_apertures.append(ap)

    manifest: dict[str, Any] = {
        "schema": "light-basis/1",
        "coordinate_space": "gltf_yup",
        "units": "m",
        "uv_channel": "TEXCOORD_1",
        "color_space": "linear_radiosity_div_pi",
        "source": {
            "glb": final_glb_path.name,
            "glb_sha256": _sha256_file(final_glb_path) if final_glb_path.is_file() else "",
            "rig": rig_path.name,
        },
        "atlas_size": 0 if probes_only else int(size),
        "fill_ratio": round(fill_ratio, 4),
        "buried_seam_texels_invalidated": int(buried_count),
        "sub_texel_texels_claimed": int(claimed_count),
        "groups": group_ids,
        "rgbm_atlases": rgbm_entries,
        "scalar_atlases": scalar_atlases,
        "scalar_groups": scalar_groups_meta,
        "apertures": validated_apertures,
        "probes": probes_out,
        "bake_stats": {
            "device": device,
            "samples": int(samples),
            "denoise": bool(use_denoise),
            "seconds": round(time.time() - t0, 2),
        },
    }

    manifest_path = out_dir / "light-basis.json"
    tmp_m = manifest_path.with_suffix(".tmp.json")
    tmp_m.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_m, manifest_path)
    print(f"[bake_light_basis] wrote {manifest_path} ({len(group_ids)} groups, {len(probes_out)} probes, {time.time() - t0:.2f}s)")
    return manifest


def run_self_test() -> int:
    """Synthetic two-room stacked + overlapping-seam fixture verifying all light-basis invariants."""
    import bmesh
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)

    def add_box(name: str, lo: tuple[float, float, float], hi: tuple[float, float, float], mat: Any):
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts:
            v.co = (
                0.5 * (x0 + x1) + v.co.x * (x1 - x0),
                0.5 * (y0 + y1) + v.co.y * (y1 - y0),
                0.5 * (z0 + z1) + v.co.z * (z1 - z0),
            )
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        me.materials.append(mat)
        ob = bpy.data.objects.new(name, me)
        bpy.context.scene.collection.objects.link(ob)
        return ob

    mat_stone = bpy.data.materials.new("stone")
    mat_stone.use_nodes = True
    bsdf = next(n for n in mat_stone.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (0.72, 0.65, 0.56, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.85

    mat_red = bpy.data.materials.new("red_bounce")
    mat_red.use_nodes = True
    bsdf_r = next(n for n in mat_red.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf_r.inputs["Base Color"].default_value = (0.88, 0.08, 0.04, 1.0)
    bsdf_r.inputs["Roughness"].default_value = 0.85

    # Upper open courtyard at Z = 0..2.5 (lit by exterior sky/sun; red north wall proves per-face material bounce preservation!)
    add_box("upper_floor", (-3.0, -3.0, -0.3), (3.0, 3.0, 0.0), mat_stone)
    add_box("upper_wall_n", (-3.0, 2.7, -0.1), (3.0, 3.0, 2.5), mat_red)  # overlaps floor by 0.1m (seam test!)

    # Instanced pair: two boxes sharing ONE mesh data-block (one sunlit on upper floor, one inside dark lower room)
    inst_base = add_box("inst_cube_sun", (-2.0, -2.0, 0.0), (-1.4, -1.4, 0.6), mat_stone)
    inst_dark = bpy.data.objects.new("inst_cube_dark", inst_base.data)
    inst_dark.location = (0.0, 0.0, -4.5)
    bpy.context.scene.collection.objects.link(inst_dark)

    strip_me = bpy.data.meshes.new("sliver_strip")
    strip_me.from_pydata(
        [(1.0, -1.5, 0.004), (1.006, -1.5, 0.004), (1.006, 0.0, 0.004), (1.0, 0.0, 0.004)], [], [(0, 1, 2, 3)]
    )
    strip_me.materials.append(mat_stone)
    bpy.context.scene.collection.objects.link(bpy.data.objects.new("sliver_strip", strip_me))

    # Completely sealed dark room 4.5m directly below (Z = -4.5 .. -2.0)
    add_box("lower_floor", (-3.0, -3.0, -4.8), (3.0, 3.0, -4.5), mat_stone)
    add_box("lower_ceil", (-3.0, -3.0, -2.0), (3.0, 3.0, -1.5), mat_stone)
    add_box("lower_w", (-3.2, -3.2, -4.8), (-2.8, 3.2, -1.5), mat_stone)
    add_box("lower_e", (2.8, -3.2, -4.8), (3.2, 3.2, -1.5), mat_stone)
    add_box("lower_n", (-3.2, 2.8, -4.8), (3.2, 3.2, -1.5), mat_stone)
    add_box("lower_s", (-3.2, -3.2, -4.8), (3.2, -2.8, -1.5), mat_stone)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        raw_glb = tmp_p / "two_room.glb"
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.export_scene.gltf(filepath=str(raw_glb), export_format="GLB", export_yup=True)

        # Attach normal-dependent `_SURFACE_0` (distinct values on split hard-edge corners!) to prove lossless corner transfer
        doc, blob = _read_glb(raw_glb)
        for mesh in doc["meshes"]:
            for prim in mesh["primitives"]:
                nrm = _read_accessor(doc, blob, int(prim["attributes"]["NORMAL"])).astype(np.float32)
                s0 = np.zeros((len(nrm), 4), dtype=np.uint16)
                s0[:, 0] = np.where(nrm[:, 1] > 0.5, 60000, np.where(nrm[:, 0] > 0.5, 30000, 1000))
                s0[:, 1] = 32768
                s0[:, 2] = 40000
                s0[:, 3] = 20000
                prim["attributes"]["_SURFACE_0"] = _append_accessor(doc, blob, s0, 5123, "VEC4", normalized=True)
        doc.setdefault("asset", {}).setdefault("extras", {})["surface_data"] = {"version": 1, "height_range_m": 4.0}
        _write_glb_atomic(raw_glb, doc, blob)

        rig = {
            "schema": "blueprint-lights-rig/1",
            "coordinate_space": "gltf_yup",
            "probe_spacing": 2.5,
            "groups": {
                "sky": {"kind": "sky", "color": [0.7, 0.8, 1.0], "strength": 1.2, "sun_dir": [-0.3, 0.9, 0.3], "sun_color": [1.0, 0.95, 0.85], "sun_strength": 3.0},
                "lamp_a": {"kind": "emitters", "emitters": [{"kind": "point", "position": [-1.2, -3.2, 0.0], "radius": 0.12, "energy": 80.0, "color": [1.0, 0.6, 0.2]}]},
                "lamp_b": {"kind": "emitters", "emitters": [{"kind": "point", "position": [1.2, -3.2, 0.0], "radius": 0.12, "energy": 80.0, "color": [0.15, 0.8, 0.95]}]},
                "lamp_ab": {
                    "kind": "emitters",
                    "emitters": [
                        {"kind": "point", "position": [-1.2, -3.2, 0.0], "radius": 0.12, "energy": 80.0, "color": [1.0, 0.6, 0.2]},
                        {"kind": "point", "position": [1.2, -3.2, 0.0], "radius": 0.12, "energy": 80.0, "color": [0.15, 0.8, 0.95]},
                    ],
                },
            },
        }
        rig_path = tmp_p / "rig.json"
        rig_path.write_text(json.dumps(rig), encoding="utf-8")

        # Synthetic nav with stacked upper (y=0) and lower (y=-4.5) layers at identical XZ!
        nav = {
            "schema": "blueprint-nav/1",
            "coordinate_space": "gltf_yup",
            "layers": [
                {"id": "upper", "zone": "courtyard", "origin_xz": [-1.0, -1.0], "cell": 1.0, "cols": 2, "rows": 2, "y_base": 0.0, "y_mm": [0, 0, 0, 0], "flags": [1, 1, 1, 1]},
                {"id": "lower", "zone": "crypt", "origin_xz": [-1.0, -1.0], "cell": 1.0, "cols": 2, "rows": 2, "y_base": -4.5, "y_mm": [0, 0, 0, 0], "flags": [1, 1, 1, 1]},
            ],
        }
        nav_path = tmp_p / "nav.json"
        nav_path.write_text(json.dumps(nav), encoding="utf-8")

        out_dir = tmp_p / "out"
        uv2_glb = tmp_p / "two_room_uv2.glb"
        manifest = bake_light_basis(
            raw_glb,
            rig_path,
            out_dir,
            out_glb=uv2_glb,
            size=128,
            samples=48,
            margin_px=4,
            mode="both",
            nav_path=nav_path,
            use_denoise=True,
        )

        # 1. Verify UV2 (`TEXCOORD_1`), exact split-corner `_SURFACE_0`, and zero stray `COLOR_*`
        out_doc, out_blob = _read_glb(uv2_glb)
        for m in out_doc["meshes"]:
            for p in m["primitives"]:
                attrs = p["attributes"]
                assert "TEXCOORD_1" in attrs, "Missing TEXCOORD_1 after bake"
                assert "TEXCOORD_2" not in attrs, "Unexpected TEXCOORD_2!"
                assert "_SURFACE_0" in attrs, "_SURFACE_0 lost during UV2 rewrite!"
                assert not any(k.startswith("COLOR_") for k in attrs), f"Stray COLOR_* leaked: {list(attrs.keys())}"
                nrm = _read_accessor(out_doc, out_blob, int(attrs["NORMAL"])).astype(np.float32)
                s0 = _read_accessor(out_doc, out_blob, int(attrs["_SURFACE_0"])).astype(np.uint16)
                expected_r = np.where(nrm[:, 1] > 0.5, 60000, np.where(nrm[:, 0] > 0.5, 30000, 1000))
                assert np.array_equal(s0[:, 0], expected_r), "_SURFACE_0 split-corner values collapsed!"
        assert manifest["source"]["glb_sha256"] == _sha256_file(uv2_glb)
        assert manifest["buried_seam_texels_invalidated"] > 0, "Expected overlapping wall-floor seam to invalidate buried texels"

        # 1b. Verify instanced mesh copies were split into independent meshes with distinct UV2 charts
        inst_nodes = [n for n in out_doc.get("nodes", []) if str(n.get("name", "")).startswith("inst_cube_")]
        assert len(inst_nodes) == 2 and inst_nodes[0]["mesh"] != inst_nodes[1]["mesh"], "Instanced receivers shared one UV2 mesh!"

        # 1c. Verify idempotent second bake keeps `TEXCOORD_1` (NOT `TEXCOORD_2`) AND exact split-corner `_SURFACE_0`
        out_dir2 = tmp_p / "out2"
        uv2_glb2 = tmp_p / "two_room_uv2_rebake.glb"
        bake_light_basis(
            uv2_glb,
            rig_path,
            out_dir2,
            out_glb=uv2_glb2,
            size=64,
            samples=8,
            margin_px=2,
            mode="rgbm",
            use_denoise=False,
        )
        doc2, blob2 = _read_glb(uv2_glb2)
        for m in doc2["meshes"]:
            for p in m["primitives"]:
                attrs2 = p["attributes"]
                assert "TEXCOORD_1" in attrs2 and "TEXCOORD_2" not in attrs2, "Rebake shifted UV channel!"
                assert "_SURFACE_0" in attrs2, "_SURFACE_0 lost on rebake!"
                nrm2 = _read_accessor(doc2, blob2, int(attrs2["NORMAL"])).astype(np.float32)
                s0_2 = _read_accessor(doc2, blob2, int(attrs2["_SURFACE_0"])).astype(np.uint16)
                exp2 = np.where(nrm2[:, 1] > 0.5, 60000, np.where(nrm2[:, 0] > 0.5, 30000, 1000))
                assert np.array_equal(s0_2[:, 0], exp2), "Rebake collapsed split-corner _SURFACE_0!"

        # 2. Verify stacked-room isolation via probes: lower room MUST receive ~0 sky light!
        upper_probes = [p for p in manifest["probes"] if p["zone"] == "courtyard"]
        lower_probes = [p for p in manifest["probes"] if p["zone"] == "crypt"]
        assert upper_probes and lower_probes
        upper_sky_dc = float(np.mean(upper_probes[0]["sh"]["sky"][0]))
        lower_sky_dc = float(np.mean(lower_probes[0]["sh"]["sky"][0]))
        lower_lamp_dc = float(np.mean(lower_probes[0]["sh"]["lamp_a"][0]))
        assert upper_sky_dc > 0.5, f"Expected lit upper sky probe, got {upper_sky_dc}"
        assert lower_sky_dc < 0.005 * upper_sky_dc, f"Stacked-room light leak! lower={lower_sky_dc} vs upper={upper_sky_dc}"
        assert lower_lamp_dc > 0.1, f"Expected lit lower lamp probe, got {lower_lamp_dc}"

        # 3. Verify linear superposition bake(a) + bake(b) ≈ bake(ab) on bit-exact decoded RGBM atlases
        def load_rgbm(gid: str) -> np.ndarray:
            info = manifest["rgbm_atlases"][gid]
            u8 = _read_png_u8(out_dir / info["file"])
            return _decode_rgbm(u8, float(info["max_range"]))

        la = load_rgbm("lamp_a")
        lb = load_rgbm("lamp_b")
        lab = load_rgbm("lamp_ab")
        rel_err = float(np.sqrt(np.mean((la + lb - lab) ** 2))) / max(float(np.sqrt(np.mean(lab * lab))), 1e-4)
        assert rel_err < 0.04, f"Superposition NRMSE too high: {rel_err:.4f}"

        # 3b. Verify per-face multi-material bounce (red north wall warms upper floor R/B well above cool sky)
        sky_map = load_rgbm("sky")
        lit_sky = sky_map[np.max(sky_map, axis=-1) > 0.1]
        rb_p99 = float(np.percentile(lit_sky[:, 0] / np.maximum(lit_sky[:, 2], 1e-3), 99))
        assert rb_p99 > 1.05, f"Expected red wall bounce to preserve material_index (p99 R/B={rb_p99:.3f})"

        strip_node = next(n for n in out_doc["nodes"] if n.get("name") == "sliver_strip")
        strip_attrs = out_doc["meshes"][strip_node["mesh"]]["primitives"][0]["attributes"]
        strip_uv = _read_accessor(out_doc, out_blob, int(strip_attrs["TEXCOORD_1"])).astype(np.float64).mean(axis=0)
        strip_tx = min(127, int(strip_uv[0] * 128))
        strip_ty = min(127, int(strip_uv[1] * 128))
        strip_sky = float(np.max(sky_map[strip_ty, strip_tx]))
        floor_sky = float(np.median(np.max(lit_sky, axis=-1)))
        assert manifest["sub_texel_texels_claimed"] > 0, "Expected the sub-texel strip to claim texels"
        assert strip_sky > 0.5 * floor_sky, f"Sub-texel chart baked dark: strip={strip_sky:.4f} vs floor={floor_sky:.4f}"

        # 4. Verify scalar pack exists alongside RGBM
        assert len(manifest["scalar_atlases"]) == 2
        assert (out_dir / manifest["scalar_atlases"][0]["file"]).is_file()

    print(
        f"[test] bake_light_basis.py PASS (UV2+_SURFACE_0 preserved, buried_seams={manifest['buried_seam_texels_invalidated']}, "
        f"stacked_room_leak={lower_sky_dc:.6f}, superposition_rms={rel_err:.4f}, "
        f"sub_texel_strip={strip_sky:.3f}/{floor_sky:.3f}, RGBM+Scalar+SH probes OK)"
    )
    return 0


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Bake separable multi-bounce Cycles light-basis atlases and room-tagged SH probes.")
    ap.add_argument("input_glb", nargs="?", help="Input GLB path")
    ap.add_argument("--rig", default="", help="Light rig JSON (`blueprint-lights-rig/1` or standalone recipe)")
    ap.add_argument("--out-dir", default="", help="Output directory for lightmap PNGs and light-basis.json")
    ap.add_argument("--out-glb", default="", help="Output GLB path with TEXCOORD_1 (defaults to overwriting input_glb)")
    ap.add_argument("--nav", default="", help="Optional `blueprint-nav/1` JSON for room-tagged SH probe placement")
    ap.add_argument("--size", type=int, default=512, help="Atlas resolution in pixels (default 512)")
    ap.add_argument("--samples", type=int, default=48, help="Cycles samples per group (default 48)")
    ap.add_argument("--margin-px", type=int, default=4, help="UV2 island margin in texels (default 4)")
    ap.add_argument("--mode", choices=("rgbm", "scalar", "both"), default="both", help="Atlas output format")
    ap.add_argument("--image-format", choices=("AUTO", "JPEG", "NONE"), default="JPEG", help="glTF embedded image format")
    ap.add_argument("--probes-only", action="store_true", help="Skip UV2/lightmap bake and bake only room-tagged SH probes")
    ap.add_argument("--no-denoise", action="store_true", help="Disable OpenImageDenoise")
    ap.add_argument("--test", action="store_true", help="Run synthetic two-room headless Blender self-test")
    args = ap.parse_args(argv)

    if args.test:
        sys.exit(run_self_test())
    if not args.input_glb or not args.rig or not args.out_dir:
        ap.error("provide input_glb, --rig, and --out-dir (or --test)")

    bake_light_basis(
        Path(args.input_glb),
        Path(args.rig),
        Path(args.out_dir),
        out_glb=Path(args.out_glb) if args.out_glb else None,
        size=args.size,
        samples=args.samples,
        margin_px=args.margin_px,
        mode=args.mode,
        nav_path=Path(args.nav) if args.nav else None,
        probes_only=args.probes_only,
        image_format=args.image_format,
        use_denoise=not args.no_denoise,
    )


if __name__ == "__main__":
    main()
