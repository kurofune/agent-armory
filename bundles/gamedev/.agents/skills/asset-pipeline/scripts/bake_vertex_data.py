# tool-scope: stage=4 routes=all
"""Game-neutral headless Blender vertex-data baker for asset-pipeline (Stage 4).

Patches any glTF 2.0 GLB (blueprint-3d, tripo, or Blender) in place or to a new
file, appending a lossless normalized 16-bit VEC4 `_SURFACE_0` attribute per
primitive without re-encoding textures, normals, UVs, or existing `COLOR_0`:

  R = local ambient visibility (1.0 open, 0.0 occluded; world-space BVH raycast)
  G = signed geometric curvature (0.5 flat, >0.5 convex edge wear, <0.5 concave)
  B = linear ground height / height_range_m (0.0 at support floor, 1.0 at top)
  A = deterministic per-island tonal variation hash (invariant to UV seams)

Metadata is written to `asset.extras.surface_data` (`version`, `attribute`,
`channels`, `height_range_m`, `ao_radius_m`, `wear_width_m`, `samples`, `scope`).

Order: build -> bake_vertex_data -> bake_light_basis. Run after a light-basis bake, the patch
changes the GLB bytes that `light-basis.json` pins; because geometry and `TEXCOORD_1` are
untouched, a manifest beside the GLB that pinned the old bytes is re-pinned to the new ones.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P bake_vertex_data.py -- \\
    input.glb [output.glb] [--samples 32] [--ao-radius 0.85] [--height-range 4.0] \\
    [--wear-width 0.08] [--scope scene|self] [--ground-levels 0.0,0.35,-4.2]
  blender -b --factory-startup --python-exit-code 1 -P bake_vertex_data.py -- --test
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import struct
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

GLB_MAGIC = b"glTF"
GLB_VERSION = 2
CHUNK_JSON = b"JSON"
CHUNK_BIN = b"BIN\x00"

COMPONENT_DTYPES = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
TYPE_COUNTS = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def read_glb(path: Path) -> tuple[dict, bytearray]:
    raw = path.read_bytes()
    if len(raw) < 20:
        raise ValueError(f"File too small to be a valid GLB: {path}")
    magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
    if magic != GLB_MAGIC or version != GLB_VERSION:
        raise ValueError(f"Unsupported GLB header in {path}: magic={magic!r}, version={version}")
    offset = 12
    json_doc = None
    bin_blob = bytearray()
    while offset < min(total_len, len(raw)):
        chunk_len, chunk_type = struct.unpack_from("<I4s", raw, offset)
        offset += 8
        chunk_data = raw[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == CHUNK_JSON:
            json_doc = json.loads(chunk_data.decode("utf-8"))
        elif chunk_type == CHUNK_BIN:
            bin_blob = bytearray(chunk_data)
    if json_doc is None:
        raise ValueError(f"Missing JSON chunk in {path}")
    return json_doc, bin_blob


def write_glb_atomic(path: Path, doc: dict, bin_blob: bytes | bytearray) -> None:
    json_bytes = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    json_pad = (4 - (len(json_bytes) % 4)) % 4
    json_chunk = json_bytes + (b" " * json_pad)

    bin_pad = (4 - (len(bin_blob) % 4)) % 4
    bin_chunk = bytes(bin_blob) + (b"\x00" * bin_pad)

    total_len = 12 + 8 + len(json_chunk) + (8 + len(bin_chunk) if bin_chunk else 0)
    header = struct.pack("<4sII", GLB_MAGIC, GLB_VERSION, total_len)
    parts = [header, struct.pack("<I4s", len(json_chunk), CHUNK_JSON), json_chunk]
    if bin_chunk:
        parts.extend([struct.pack("<I4s", len(bin_chunk), CHUNK_BIN), bin_chunk])

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_bytes(b"".join(parts))
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def read_accessor(doc: dict, bin_blob: bytes | bytearray, accessor_idx: int) -> np.ndarray:
    acc = doc["accessors"][accessor_idx]
    if "sparse" in acc:
        raise ValueError(f"Sparse accessor {accessor_idx} is not supported")
    bv = doc["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(COMPONENT_DTYPES[acc["componentType"]]).newbyteorder("<")
    ncomp = TYPE_COUNTS[acc["type"]]
    count = int(acc["count"])
    byte_offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    elem_bytes = dtype.itemsize * ncomp
    stride = int(bv.get("byteStride") or elem_bytes)

    if stride == elem_bytes:
        arr = np.frombuffer(bin_blob, dtype=dtype, count=count * ncomp, offset=byte_offset)
        arr = arr.reshape((count, ncomp)) if ncomp > 1 else arr.reshape((count,))
    else:
        raw = np.frombuffer(bin_blob, dtype=np.uint8, count=stride * (count - 1) + elem_bytes, offset=byte_offset)
        strided = np.lib.stride_tricks.as_strided(raw, shape=(count, elem_bytes), strides=(stride, 1))
        arr = np.ascontiguousarray(strided).view(dtype)
        arr = arr.reshape((count, ncomp)) if ncomp > 1 else arr.reshape((count,))

    out = arr.copy()
    if acc.get("normalized"):
        info = np.iinfo(dtype)
        if dtype.kind == "u":
            out = out.astype(np.float32) / float(info.max)
        else:
            out = np.maximum(out.astype(np.float32) / float(info.max), -1.0)
    return out


def _quat_to_mat4(q: list[float]) -> np.ndarray:
    x, y, z, w = (float(v) for v in q)
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return np.array(
        [
            [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy), 0.0],
            [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx), 0.0],
            [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def _node_local_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape((4, 4), order="F")
    t = np.eye(4, dtype=np.float64)
    if "translation" in node:
        t[:3, 3] = [float(v) for v in node["translation"]]
    r = _quat_to_mat4(node["rotation"]) if "rotation" in node else np.eye(4, dtype=np.float64)
    s = np.eye(4, dtype=np.float64)
    if "scale" in node:
        sx, sy, sz = (float(v) for v in node["scale"])
        s[0, 0], s[1, 1], s[2, 2] = sx, sy, sz
    return t @ r @ s


def _collect_mesh_instances(doc: dict) -> list[dict]:
    nodes = doc.get("nodes") or []
    scenes = doc.get("scenes") or []
    if scenes:
        scene_idx = int(doc.get("scene", 0))
        roots = list(scenes[scene_idx].get("nodes") or [])
    else:
        referenced = {c for n in nodes for c in (n.get("children") or [])}
        roots = [i for i in range(len(nodes)) if i not in referenced]

    instances: list[dict] = []

    def walk(node_idx: int, parent_mat: np.ndarray, cutaway: bool, decal: bool, walkable: bool) -> None:
        node = nodes[node_idx]
        world_mat = parent_mat @ _node_local_matrix(node)
        extras = node.get("extras") or {}
        name = str(node.get("name") or "")
        is_cutaway = cutaway or bool(extras.get("cutaway"))
        is_decal = decal or bool(extras.get("decal")) or name.startswith("decal_")
        is_walkable = walkable or bool(extras.get("walkable"))
        if "mesh" in node:
            instances.append(
                {
                    "node_idx": node_idx,
                    "mesh_idx": int(node["mesh"]),
                    "name": name,
                    "world_mat": world_mat,
                    "cutaway": is_cutaway,
                    "decal": is_decal,
                    "walkable": is_walkable,
                }
            )
        for child_idx in node.get("children") or []:
            walk(int(child_idx), world_mat, is_cutaway, is_decal, is_walkable)

    ident = np.eye(4, dtype=np.float64)
    for root_idx in roots:
        walk(int(root_idx), ident, False, False, False)
    return instances


def _normalize_rows(v: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(v, axis=-1, keepdims=True)
    return np.where(norms > 1e-12, v / np.maximum(norms, 1e-12), np.array([0.0, 1.0, 0.0], dtype=v.dtype))


def _ensure_triangles(prim: dict, doc: dict, bin_blob: bytes | bytearray, n_verts: int) -> np.ndarray:
    mode = int(prim.get("mode", 4))
    if mode != 4:
        raise ValueError(f"Only TRIANGLES primitives (mode=4) are supported, got mode={mode}")
    if "indices" in prim:
        idx = read_accessor(doc, bin_blob, int(prim["indices"])).astype(np.int64).ravel()
    else:
        idx = np.arange(n_verts, dtype=np.int64)
    n_tris = len(idx) // 3
    return idx[: n_tris * 3].reshape((n_tris, 3))


def _weld_positions(positions: np.ndarray, scale: float = 1e4) -> tuple[np.ndarray, np.ndarray]:
    quant = np.rint(positions * scale).astype(np.int64)
    _, unique_idx, inverse = np.unique(quant, axis=0, return_index=True, return_inverse=True)
    return positions[unique_idx], inverse


def _compute_signed_curvature(
    positions: np.ndarray,
    triangles: np.ndarray,
    wear_width_m: float,
) -> np.ndarray:
    """Compute signed per-vertex curvature centered at 0.5 (>0.5 convex edge wear, <0.5 concave).

    Uses welded topology for manifold edge dihedrals, attenuated per incident
    triangle altitude against `wear_width_m` so narrow bevel chamfers carry
    strong edge wear while large flat wall faces remain near 0.5.
    """
    n_verts = len(positions)
    if len(triangles) == 0 or n_verts == 0:
        return np.full(n_verts, 0.5, dtype=np.float32)

    welded_pos, lookup = _weld_positions(positions, scale=1e4)
    w_tris = lookup[triangles]

    p0 = positions[triangles[:, 0]]
    p1 = positions[triangles[:, 1]]
    p2 = positions[triangles[:, 2]]
    e01 = p1 - p0
    e12 = p2 - p1
    e20 = p0 - p2
    cross = np.cross(e01, p2 - p0)
    double_area = np.linalg.norm(cross, axis=1)
    face_normals = _normalize_rows(cross)

    max_edge = np.maximum.reduce(
        [np.linalg.norm(e01, axis=1), np.linalg.norm(e12, axis=1), np.linalg.norm(e20, axis=1)]
    )
    tri_altitude = double_area / np.maximum(max_edge, 1e-8)
    tri_weight = np.clip(wear_width_m / np.maximum(tri_altitude, 1e-5), 0.0, 1.0)

    # Accumulate oriented dihedral angles onto welded vertices
    w_edges = np.stack(
        [
            w_tris[:, [0, 1]],
            w_tris[:, [1, 2]],
            w_tris[:, [2, 0]],
        ],
        axis=1,
    ).reshape(-1, 2)
    sorted_edges = np.sort(w_edges, axis=1)
    order = np.lexsort((sorted_edges[:, 1], sorted_edges[:, 0]))
    se_ord = sorted_edges[order]
    _, starts, counts = np.unique(se_ord, axis=0, return_index=True, return_counts=True)
    manifold = starts[counts == 2]

    welded_curv = np.zeros(len(welded_pos), dtype=np.float64)
    welded_len = np.zeros(len(welded_pos), dtype=np.float64)
    if len(manifold) > 0:
        e_a = order[manifold]
        e_b = order[manifold + 1]
        t_a = e_a // 3
        t_b = e_b // 3
        opp_b = w_tris[t_b, (e_b % 3 + 2) % 3]
        endpoints = sorted_edges[e_a]

        n_a = face_normals[t_a]
        n_b = face_normals[t_b]
        dots = np.clip(np.einsum("ij,ij->i", n_a, n_b), -1.0, 1.0)
        angles = np.arccos(dots)
        vec_to_opp = welded_pos[opp_b] - welded_pos[endpoints[:, 0]]
        proj = np.einsum("ij,ij->i", n_a, vec_to_opp)
        # Positive = convex (other face bends away from n_a), negative = concave
        signs = np.where(proj < -1e-6, 1.0, np.where(proj > 1e-6, -1.0, 0.0))
        edge_len = np.linalg.norm(welded_pos[endpoints[:, 1]] - welded_pos[endpoints[:, 0]], axis=1)

        signed_val = angles * signs * edge_len
        np.add.at(welded_curv, endpoints[:, 0], signed_val)
        np.add.at(welded_curv, endpoints[:, 1], signed_val)
        np.add.at(welded_len, endpoints[:, 0], edge_len)
        np.add.at(welded_len, endpoints[:, 1], edge_len)

    raw_curv = np.where(welded_len > 1e-8, welded_curv / np.maximum(welded_len, 1e-8), 0.0)
    # Normalize: a 45 deg (0.785 rad) bevel dihedral maps near 1.0 on narrow chamfers
    normalized_curv = np.clip(raw_curv / 0.7853981633974483, -1.0, 1.0)

    # Attenuate per original glTF vertex by the max local triangle wear weight
    vert_weight = np.zeros(n_verts, dtype=np.float64)
    for c in range(3):
        np.maximum.at(vert_weight, triangles[:, c], tri_weight)
    per_vert_curv = normalized_curv[lookup]
    # Retain a mild baseline on large concave/convex corners so broad crevices still read subtly
    effective_weight = np.where(per_vert_curv < 0.0, np.maximum(vert_weight, 0.45), np.maximum(vert_weight, 0.15))
    encoded = 0.5 + 0.5 * np.clip(per_vert_curv * effective_weight, -1.0, 1.0)
    return encoded.astype(np.float32)


def _compute_island_variation(positions: np.ndarray, triangles: np.ndarray, seed: int = 1337) -> tuple[np.ndarray, np.ndarray]:
    """Return `(island_hash_per_vertex, component_id_per_vertex)` invariant to UV seams and node order."""
    n_verts = len(positions)
    if n_verts == 0:
        return np.zeros(0, dtype=np.float32), np.zeros(0, dtype=np.int64)
    welded_pos, lookup = _weld_positions(positions, scale=1e4)
    n_w = len(welded_pos)
    parent = np.arange(n_w, dtype=np.int64)

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = int(parent[a])
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    if len(triangles) > 0:
        w_tris = lookup[triangles]
        for a, b, c in w_tris:
            ia, ib, ic = int(a), int(b), int(c)
            union(ia, ib)
            union(ib, ic)

    roots = np.array([find(i) for i in range(n_w)], dtype=np.int64)
    uniq_roots, comp_ids = np.unique(roots, return_inverse=True)

    comp_hash = np.zeros(len(uniq_roots), dtype=np.float32)
    for cid in range(len(uniq_roots)):
        pts = welded_pos[comp_ids == cid]
        centroid = pts.mean(axis=0)
        extent = pts.max(axis=0) - pts.min(axis=0)
        key = (
            f"{seed}:{centroid[0]:.2f},{centroid[1]:.2f},{centroid[2]:.2f}:"
            f"{extent[0]:.2f},{extent[1]:.2f},{extent[2]:.2f}"
        )
        digest = hashlib.blake2b(key.encode("ascii"), digest_size=4).digest()
        comp_hash[cid] = struct.unpack("<I", digest)[0] / 4294967295.0

    vert_comp = comp_ids[lookup]
    return comp_hash[vert_comp], vert_comp


def _hemisphere_samples(samples: int) -> np.ndarray:
    idx = np.arange(samples, dtype=np.float64)
    r = np.sqrt((idx + 0.5) / float(samples))
    theta = idx * math.pi * (3.0 - math.sqrt(5.0))
    return np.column_stack((r * np.cos(theta), r * np.sin(theta), np.sqrt(np.maximum(0.0, 1.0 - r * r))))


def _build_bvh(positions_list: list[np.ndarray], tris_list: list[np.ndarray]):
    from mathutils.bvhtree import BVHTree

    if not positions_list:
        return None
    all_verts: list[tuple[float, float, float]] = []
    all_polys: list[tuple[int, int, int]] = []
    offset = 0
    for pos, tris in zip(positions_list, tris_list):
        if len(pos) == 0 or len(tris) == 0:
            continue
        all_verts.extend(map(tuple, pos.tolist()))
        shifted = tris + offset
        all_polys.extend(map(tuple, shifted.tolist()))
        offset += len(pos)
    if not all_polys:
        return None
    return BVHTree.FromPolygons(all_verts, all_polys, all_triangles=True)


def _compute_ao(
    positions: np.ndarray,
    normals: np.ndarray,
    triangles: np.ndarray,
    bvh,
    radius_m: float,
    samples: int,
) -> np.ndarray:
    n_verts = len(positions)
    if bvh is None or n_verts == 0 or samples <= 0:
        return np.ones(n_verts, dtype=np.float32)

    # Inset each vertex slightly toward its adjacent triangle centroids so buried kitbash corners do not self-occlude
    centroid_sum = np.zeros_like(positions, dtype=np.float64)
    centroid_cnt = np.zeros(n_verts, dtype=np.float64)
    if len(triangles) > 0:
        tri_centroids = positions[triangles].mean(axis=1)
        for c in range(3):
            np.add.at(centroid_sum, triangles[:, c], tri_centroids)
            np.add.at(centroid_cnt, triangles[:, c], 1.0)
    valid_c = centroid_cnt > 0
    insets = np.zeros_like(positions, dtype=np.float64)
    if np.any(valid_c):
        delta = (centroid_sum[valid_c] / centroid_cnt[valid_c, None]) - positions[valid_c]
        dlen = np.linalg.norm(delta, axis=1, keepdims=True)
        step = np.minimum(0.015, 0.06 * dlen)
        insets[valid_c] = np.where(dlen > 1e-7, delta * (step / np.maximum(dlen, 1e-7)), 0.0)

    origins = positions + insets + normals * 0.008

    # Weld identical (origin_mm, normal_q) sample rays for speed while keeping face-side normals separate
    key_pos = np.rint(origins * 500.0).astype(np.int64)
    key_nrm = np.rint(normals * 64.0).astype(np.int64)
    keys = np.hstack((key_pos, key_nrm))
    _, uniq_idx, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)

    u_origins = origins[uniq_idx]
    u_normals = normals[uniq_idx]
    hemi = _hemisphere_samples(samples)

    # Orthonormal frames per unique sample
    ref = np.eye(3, dtype=np.float64)[np.argmin(np.abs(u_normals), axis=1)]
    tangent = _normalize_rows(np.cross(u_normals, ref))
    bitangent = np.cross(u_normals, tangent)

    inv_samples = 1.0 / float(samples)
    inv_radius = 1.0 / max(radius_m, 1e-4)
    ray_cast = bvh.ray_cast
    vis = np.ones(len(uniq_idx), dtype=np.float32)

    for i in range(len(uniq_idx)):
        ox, oy, oz = float(u_origins[i, 0]), float(u_origins[i, 1]), float(u_origins[i, 2])
        origin = (ox, oy, oz)
        tx, ty, tz = float(tangent[i, 0]), float(tangent[i, 1]), float(tangent[i, 2])
        bx, by, bz = float(bitangent[i, 0]), float(bitangent[i, 1]), float(bitangent[i, 2])
        nx, ny, nz = float(u_normals[i, 0]), float(u_normals[i, 1]), float(u_normals[i, 2])
        occ = 0.0
        for s in range(samples):
            hx, hy, hz = float(hemi[s, 0]), float(hemi[s, 1]), float(hemi[s, 2])
            dx = hx * tx + hy * bx + hz * nx
            dy = hx * ty + hy * by + hz * ny
            dz = hx * tz + hy * bz + hz * nz
            _loc, hit_n, _idx, dist = ray_cast(origin, (dx, dy, dz), radius_m)
            if dist is not None and hit_n is not None:
                # Ignore back-face hits (exiting an overlapping solid)
                if (hit_n[0] * dx + hit_n[1] * dy + hit_n[2] * dz) <= 0.05:
                    occ += 1.0 - dist * inv_radius
        vis[i] = max(0.0, min(1.0, 1.0 - occ * inv_samples))

    return vis[inverse]


def _compute_ground_height(
    positions: np.ndarray,
    normals: np.ndarray,
    vert_comp: np.ndarray,
    ground_bvh,
    height_range_m: float,
    ground_levels: list[float] | None,
) -> np.ndarray:
    """Compute unclamped linear ground height in [0, 1] (`height_m / height_range_m`)."""
    n_verts = len(positions)
    if n_verts == 0:
        return np.ones(0, dtype=np.float32)

    heights = np.full(n_verts, np.nan, dtype=np.float64)
    max_probe = max(height_range_m, 1.0)
    down = (0.0, -1.0, 0.0)
    up = (0.0, 1.0, 0.0)

    if ground_bvh is not None:
        ray_cast = ground_bvh.ray_cast
        for i in range(n_verts):
            px, py, pz = float(positions[i, 0]), float(positions[i, 1]), float(positions[i, 2])
            nx, nz = float(normals[i, 0]), float(normals[i, 2])
            hlen = math.hypot(nx, nz)
            ox = px + (0.03 * nx / hlen if hlen > 1e-4 else 0.0)
            oz = pz + (0.03 * nz / hlen if hlen > 1e-4 else 0.0)

            hit_loc, hit_n, _idx, dist = ray_cast((ox, py + 0.03, oz), down, max_probe + 0.03)
            if dist is not None and hit_loc is not None and hit_n is not None and hit_n[1] > 0.45:
                heights[i] = max(0.0, py - float(hit_loc[1]))
                continue

            # Check if buried just below a floor slab (back-face upward hit within 0.5m)
            _uloc, uhit_n, _uidx, udist = ray_cast((ox, py + 0.005, oz), up, 0.5)
            if udist is not None and uhit_n is not None and uhit_n[1] > 0.45:
                heights[i] = 0.0

    # Fallback 1: explicit --ground-levels if provided
    unresolved = np.isnan(heights)
    if np.any(unresolved) and ground_levels:
        levels = sorted(float(g) for g in ground_levels)
        for i in np.nonzero(unresolved)[0]:
            py = float(positions[i, 1])
            below = [g for g in levels if g <= py + 0.05]
            if below:
                heights[i] = max(0.0, py - below[-1])

    # Fallback 2: inherit nearest resolved ground Y from same connected island
    unresolved = np.isnan(heights)
    if np.any(unresolved):
        resolved_mask = ~unresolved
        for cid in np.unique(vert_comp[unresolved]):
            c_unres = np.nonzero(unresolved & (vert_comp == cid))[0]
            c_res = np.nonzero(resolved_mask & (vert_comp == cid))[0]
            if len(c_res) > 0:
                ground_y_res = positions[c_res, 1] - heights[c_res]
                for i in c_unres:
                    d2 = np.sum((positions[c_res] - positions[i]) ** 2, axis=1)
                    nearest_gy = ground_y_res[int(np.argmin(d2))]
                    heights[i] = max(0.0, float(positions[i, 1]) - float(nearest_gy))
            else:
                heights[c_unres] = height_range_m

    return np.clip(heights / max(height_range_m, 1e-4), 0.0, 1.0).astype(np.float32)


def _append_surface_accessor(doc: dict, bin_blob: bytearray, rgba: np.ndarray) -> int:
    """Append a normalized UNSIGNED_SHORT VEC4 accessor to the GLB BIN buffer."""
    pad = (4 - (len(bin_blob) % 4)) % 4
    if pad:
        bin_blob.extend(b"\x00" * pad)

    q = np.rint(np.clip(rgba, 0.0, 1.0) * 65535.0).astype("<u2")
    raw_bytes = q.tobytes()
    byte_offset = len(bin_blob)
    bin_blob.extend(raw_bytes)

    buffer_views = doc.setdefault("bufferViews", [])
    bv_idx = len(buffer_views)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": byte_offset,
            "byteLength": len(raw_bytes),
            "target": 34962,
        }
    )

    accessors = doc.setdefault("accessors", [])
    acc_idx = len(accessors)
    accessors.append(
        {
            "bufferView": bv_idx,
            "componentType": 5123,
            "count": int(len(rgba)),
            "type": "VEC4",
            "normalized": True,
            "min": [int(v) for v in q.min(axis=0)],
            "max": [int(v) for v in q.max(axis=0)],
        }
    )
    return acc_idx


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _light_basis_manifests_pinning(glb_path: Path, glb_sha256: str) -> list[Path]:
    """`light-basis/1` manifests beside `glb_path` whose `source` pins exactly these GLB bytes."""
    pinned: list[Path] = []
    for cand in sorted({*glb_path.parent.glob("light-basis.json"), *glb_path.parent.glob("*/light-basis.json")}):
        try:
            source = json.loads(cand.read_text(encoding="utf-8")).get("source") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if source.get("glb") == glb_path.name and source.get("glb_sha256") == glb_sha256:
            pinned.append(cand)
    return pinned


def _repin_light_basis(manifests: list[Path], glb_path: Path) -> None:
    """Carry a light-basis pin across this lossless patch: geometry and `TEXCOORD_1` are untouched, so the atlases still fit."""
    new_sha = _sha256_file(glb_path)
    for manifest_path in manifests:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["source"]["glb_sha256"] = new_sha
        tmp_path = manifest_path.with_suffix(".tmp.json")
        tmp_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, manifest_path)
        print(f"[bake_vertex_data] re-pinned {manifest_path} to the patched GLB ({new_sha[:12]})")


def bake_glb(
    in_path: Path,
    out_path: Path,
    *,
    samples: int = 32,
    ao_radius_m: float = 0.85,
    height_range_m: float = 4.0,
    wear_width_m: float = 0.08,
    scope: str = "scene",
    ground_levels: list[float] | None = None,
    seed: int = 1337,
) -> dict:
    """Bake `_SURFACE_0` onto every mesh primitive of `in_path` and write `out_path` atomically."""
    t0 = time.time()
    doc, bin_blob = read_glb(in_path)
    instances = _collect_mesh_instances(doc)
    if not instances:
        raise ValueError(f"No mesh instances found in {in_path}")

    # Clone shared glTF meshes when instanced at distinct world transforms in scene scope
    if scope == "scene":
        seen_meshes: dict[int, int] = {}
        for inst in instances:
            mid = inst["mesh_idx"]
            if mid in seen_meshes:
                cloned = copy.deepcopy(doc["meshes"][mid])
                new_idx = len(doc["meshes"])
                doc["meshes"].append(cloned)
                doc["nodes"][inst["node_idx"]]["mesh"] = new_idx
                inst["mesh_idx"] = new_idx
            else:
                seen_meshes[mid] = inst["node_idx"]

    # Decode every primitive in world space (glTF Y-up)
    decoded: list[dict] = []
    occluder_pos: list[np.ndarray] = []
    occluder_tris: list[np.ndarray] = []
    walkable_ground_pos: list[np.ndarray] = []
    walkable_ground_tris: list[np.ndarray] = []
    fallback_ground_pos: list[np.ndarray] = []
    fallback_ground_tris: list[np.ndarray] = []

    for inst in instances:
        mesh = doc["meshes"][inst["mesh_idx"]]
        world_mat = inst["world_mat"]
        lin = world_mat[:3, :3]
        det = float(np.linalg.det(lin))
        normal_mat = np.linalg.inv(lin).T if abs(det) > 1e-10 else np.eye(3, dtype=np.float64)

        inst_up_area = 0.0
        inst_up_prims: list[tuple[np.ndarray, np.ndarray]] = []

        for prim_idx, prim in enumerate(mesh.get("primitives") or []):
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            local_pos = read_accessor(doc, bin_blob, int(attrs["POSITION"])).astype(np.float64)
            n_verts = len(local_pos)
            tris = _ensure_triangles(prim, doc, bin_blob, n_verts)
            if det < 0.0 and len(tris) > 0:
                tris = tris[:, [0, 2, 1]]

            world_pos = (local_pos @ lin.T) + world_mat[:3, 3]
            if "NORMAL" in attrs:
                local_nrm = read_accessor(doc, bin_blob, int(attrs["NORMAL"])).astype(np.float64)
                world_nrm = _normalize_rows(local_nrm @ normal_mat.T)
            else:
                world_nrm = np.zeros_like(world_pos)
                if len(tris) > 0:
                    fc = np.cross(
                        world_pos[tris[:, 1]] - world_pos[tris[:, 0]],
                        world_pos[tris[:, 2]] - world_pos[tris[:, 0]],
                    )
                    for c in range(3):
                        np.add.at(world_nrm, tris[:, c], fc)
                world_nrm = _normalize_rows(world_nrm)

            decoded.append(
                {
                    "inst": inst,
                    "prim": prim,
                    "prim_idx": prim_idx,
                    "world_pos": world_pos,
                    "world_nrm": world_nrm,
                    "tris": tris,
                }
            )

            if not inst["cutaway"] and not inst["decal"] and len(tris) > 0:
                occluder_pos.append(world_pos)
                occluder_tris.append(tris)

                p0, p1, p2 = world_pos[tris[:, 0]], world_pos[tris[:, 1]], world_pos[tris[:, 2]]
                fc = np.cross(p1 - p0, p2 - p0)
                areas = 0.5 * np.linalg.norm(fc, axis=1)
                fn = _normalize_rows(fc)
                up_mask = fn[:, 1] > 0.65
                if np.any(up_mask):
                    up_tris = tris[up_mask]
                    inst_up_area += float(areas[up_mask].sum())
                    inst_up_prims.append((world_pos, up_tris))

        if inst_up_prims:
            if inst["walkable"]:
                for p, t in inst_up_prims:
                    walkable_ground_pos.append(p)
                    walkable_ground_tris.append(t)
            elif inst_up_area >= 1.0:
                for p, t in inst_up_prims:
                    fallback_ground_pos.append(p)
                    fallback_ground_tris.append(t)

    scene_bvh = _build_bvh(occluder_pos, occluder_tris) if scope == "scene" else None
    if walkable_ground_pos:
        ground_bvh = _build_bvh(walkable_ground_pos, walkable_ground_tris)
    elif fallback_ground_pos:
        ground_bvh = _build_bvh(fallback_ground_pos, fallback_ground_tris)
    else:
        ground_bvh = None

    total_verts = 0
    total_prims = 0
    ao_means: list[float] = []

    for entry in decoded:
        pos = entry["world_pos"]
        nrm = entry["world_nrm"]
        tris = entry["tris"]
        prim = entry["prim"]
        if len(pos) == 0:
            continue

        bvh = scene_bvh if scope == "scene" else _build_bvh([pos], [tris])
        ao = _compute_ao(pos, nrm, tris, bvh, ao_radius_m, samples)
        curv = _compute_signed_curvature(pos, tris, wear_width_m)
        island_var, vert_comp = _compute_island_variation(pos, tris, seed=seed)
        g_height = _compute_ground_height(pos, nrm, vert_comp, ground_bvh, height_range_m, ground_levels)

        rgba = np.column_stack((ao, curv, g_height, island_var))
        acc_idx = _append_surface_accessor(doc, bin_blob, rgba)
        prim["attributes"]["_SURFACE_0"] = acc_idx

        total_verts += len(pos)
        total_prims += 1
        ao_means.append(float(ao.mean()))

    if "buffers" in doc and doc["buffers"]:
        doc["buffers"][0]["byteLength"] = len(bin_blob)
    else:
        doc["buffers"] = [{"byteLength": len(bin_blob)}]

    meta = {
        "version": 1,
        "attribute": "_SURFACE_0",
        "channels": ["ao", "curvature", "ground_height", "island_var"],
        "height_range_m": float(height_range_m),
        "ao_radius_m": float(ao_radius_m),
        "wear_width_m": float(wear_width_m),
        "samples": int(samples),
        "scope": scope,
        "primitives": total_prims,
        "vertices": total_verts,
    }
    doc.setdefault("asset", {}).setdefault("extras", {})["surface_data"] = meta

    pinned_manifests = _light_basis_manifests_pinning(out_path, _sha256_file(in_path))
    write_glb_atomic(out_path, doc, bin_blob)
    _repin_light_basis(pinned_manifests, out_path)
    dt = time.time() - t0
    mean_ao = float(np.mean(ao_means)) if ao_means else 1.0

    # Diagnose sparse architectural meshes where per-vertex AO cannot resolve sub-edge contacts
    edge_lens: list[np.ndarray] = []
    edge_weights: list[np.ndarray] = []
    for entry in decoded:
        tris = entry["tris"]
        if len(tris) == 0:
            continue
        wp = entry["world_pos"]
        p0, p1, p2 = wp[tris[:, 0]], wp[tris[:, 1]], wp[tris[:, 2]]
        e0 = np.linalg.norm(p1 - p0, axis=1)
        e1 = np.linalg.norm(p2 - p1, axis=1)
        e2 = np.linalg.norm(p0 - p2, axis=1)
        max_e = np.maximum(e0, np.maximum(e1, e2))
        area = 0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1)
        edge_lens.append(max_e)
        edge_weights.append(area)
    if edge_lens:
        all_e = np.concatenate(edge_lens)
        all_w = np.concatenate(edge_weights)
        total_area = float(all_w.sum())
        if total_area > 1e-8:
            oversized_pct = float(all_w[all_e > ao_radius_m].sum()) / total_area * 100.0
            order = np.argsort(all_e)
            cdf = np.cumsum(all_w[order]) / total_area
            med_e = float(all_e[order[min(len(order) - 1, int(np.searchsorted(cdf, 0.5)))]])
            if med_e > ao_radius_m:
                print(
                    f"[bake_vertex_data] WARNING: area-weighted median longest edge ({med_e:.2f}m) exceeds "
                    f"ao_radius ({ao_radius_m:.2f}m); {oversized_pct:.0f}% of surface area is too sparse for fine "
                    f"per-vertex AO — use bake_light_basis.py for architectural contact shadows and multi-bounce GI"
                )

    print(
        f"[bake_vertex_data] wrote {out_path} ({total_prims} prims, {total_verts} verts, "
        f"mean_ao={mean_ao:.3f}, height_range={height_range_m}m, {dt:.2f}s)"
    )
    return meta


def run_self_test() -> int:
    import bmesh
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)

    def add_mesh(name: str, lo: tuple[float, float, float], hi: tuple[float, float, float], bevel: float = 0.0, walkable: bool = False):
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
        if bevel > 0.0:
            bmesh.ops.bevel(bm, geom=list(bm.edges), offset=bevel, segments=1, affect="EDGES", clamp_overlap=True)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        ob = bpy.data.objects.new(name, me)
        if walkable:
            ob["walkable"] = True
        bpy.context.scene.collection.objects.link(ob)
        return ob

    # Two elevations: lower floor at Z=0m + beveled wall, upper terrace at Z=3m + beveled wall, plus separate block
    add_mesh("lower_floor", (-4.0, -4.0, -0.3), (4.0, 4.0, 0.0), walkable=True)
    add_mesh("lower_wall", (-2.0, 1.0, 0.0), (2.0, 1.5, 2.5), bevel=0.04)
    add_mesh("upper_floor", (6.0, -4.0, 2.7), (14.0, 4.0, 3.0), walkable=True)
    add_mesh("upper_wall", (8.0, 1.0, 3.0), (12.0, 1.5, 5.5), bevel=0.04)
    # Recessed box sitting right against lower_wall to create strong AO corner
    add_mesh("corner_block", (-0.5, 0.4, 0.0), (0.5, 1.0, 1.2), bevel=0.02)

    with tempfile.TemporaryDirectory() as tmp:
        raw_glb = Path(tmp) / "raw.glb"
        baked_glb = Path(tmp) / "baked.glb"
        bpy.ops.export_scene.gltf(
            filepath=str(raw_glb),
            export_format="GLB",
            export_yup=True,
            export_extras=True,
            export_normals=True,
        )
        meta = bake_glb(raw_glb, baked_glb, samples=24, ao_radius_m=1.2, height_range_m=4.0, wear_width_m=0.08)

        pinned_glb = Path(tmp) / "pinned.glb"
        pinned_glb.write_bytes(raw_glb.read_bytes())
        live_manifest = Path(tmp) / "light-basis" / "light-basis.json"
        stale_manifest = Path(tmp) / "stale" / "light-basis.json"
        for manifest_path, sha in ((live_manifest, _sha256_file(pinned_glb)), (stale_manifest, "0" * 64)):
            manifest_path.parent.mkdir()
            manifest_path.write_text(
                json.dumps({"schema": "light-basis/1", "source": {"glb": "pinned.glb", "glb_sha256": sha}}),
                encoding="utf-8",
            )
        bake_glb(pinned_glb, pinned_glb, samples=4, ao_radius_m=1.2)
        assert _sha256_file(pinned_glb) != _sha256_file(raw_glb), "In-place bake should change the GLB bytes"
        assert json.loads(live_manifest.read_text())["source"]["glb_sha256"] == _sha256_file(pinned_glb), "Live light-basis pin was not carried forward"
        assert json.loads(stale_manifest.read_text())["source"]["glb_sha256"] == "0" * 64, "Stale light-basis pin must stay stale"
        assert meta["attribute"] == "_SURFACE_0"
        assert meta["primitives"] == 5

        doc, bin_blob = read_glb(baked_glb)
        assert doc["asset"]["extras"]["surface_data"]["version"] == 1

        by_name: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for inst in _collect_mesh_instances(doc):
            prim = doc["meshes"][inst["mesh_idx"]]["primitives"][0]
            assert "_SURFACE_0" in prim["attributes"], f"Missing _SURFACE_0 on {inst['name']}"
            assert "COLOR_0" not in prim["attributes"], "Must not clobber or fabricate COLOR_0"
            pos = read_accessor(doc, bin_blob, prim["attributes"]["POSITION"]).astype(np.float64)
            world_pos = (pos @ inst["world_mat"][:3, :3].T) + inst["world_mat"][:3, 3]
            surf = read_accessor(doc, bin_blob, prim["attributes"]["_SURFACE_0"])
            by_name[inst["name"]] = (world_pos, surf)

        # 1. AO: corner_block base next to wall must be darker than lower_wall top
        lw_pos, lw_surf = by_name["lower_wall"]
        cb_pos, cb_surf = by_name["corner_block"]
        lw_top_ao = float(lw_surf[lw_pos[:, 1] > 2.3, 0].mean())
        cb_base_ao = float(cb_surf[(cb_pos[:, 1] < 0.2) & (cb_pos[:, 2] < -0.9), 0].mean())
        assert cb_base_ao < lw_top_ao - 0.12, f"Expected corner AO ({cb_base_ao:.3f}) < open top ({lw_top_ao:.3f})"

        # 2. Curvature: beveled lower_wall has convex chamfer verts (>0.65)
        assert float(lw_surf[:, 1].max()) > 0.65, f"Expected convex bevel curvature > 0.65, got {lw_surf[:, 1].max():.3f}"

        # 3. Multi-elevation ground height: BOTH lower_wall (Y=0..2.5) and upper_wall (Y=3.0..5.5) start near 0!
        uw_pos, uw_surf = by_name["upper_wall"]
        assert float(lw_surf[lw_pos[:, 1] < 0.1, 2].mean()) < 0.05
        assert float(lw_surf[lw_pos[:, 1] > 2.3, 2].mean()) > 0.55
        assert float(uw_surf[uw_pos[:, 1] < 3.1, 2].mean()) < 0.05, f"Upper wall base B too high: {uw_surf[uw_pos[:, 1] < 3.1, 2].mean():.3f}"
        assert float(uw_surf[uw_pos[:, 1] > 5.3, 2].mean()) > 0.55

        # 4. Island variation: constant within each single block, distinct between lower_wall and upper_wall
        assert float(np.ptp(lw_surf[:, 3])) < 1e-4
        assert abs(float(lw_surf[0, 3]) - float(uw_surf[0, 3])) > 1e-3

    print("[test] bake_vertex_data.py PASS (_SURFACE_0 lossless GLB patch, AO, curvature, multi-elevation height, island hash, light-basis re-pin)")
    return 0


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    ap = argparse.ArgumentParser(description="Bake lossless `_SURFACE_0` vertex data into any glTF 2.0 GLB.")
    ap.add_argument("input_glb", nargs="?", type=Path, help="Input GLB file")
    ap.add_argument("output_glb", nargs="?", type=Path, help="Output GLB file (defaults to in-place atomic replace)")
    ap.add_argument("--samples", type=int, default=32, help="Cosine-weighted hemisphere AO rays per unique vertex (default 32)")
    ap.add_argument("--ao-radius", type=float, default=0.85, help="AO ray radius in metres (default 0.85)")
    ap.add_argument("--height-range", type=float, default=4.0, help="Ground-height normalization range in metres (default 4.0)")
    ap.add_argument("--wear-width", type=float, default=0.08, help="Convex edge-wear band width in metres (default 0.08)")
    ap.add_argument("--scope", choices=("scene", "self"), default="scene", help="AO occlusion scope (default scene)")
    ap.add_argument("--ground-levels", default="", help="Optional comma-separated fallback Y-up ground levels in metres")
    ap.add_argument("--seed", type=int, default=1337, help="Deterministic seed for per-island variation")
    ap.add_argument("--test", action="store_true", help="Run headless Blender self-test suite")
    args = ap.parse_args(argv)

    if args.test:
        return run_self_test()
    if args.input_glb is None:
        ap.error("provide input_glb (or --test)")

    levels = [float(v) for v in args.ground_levels.split(",") if v.strip()] if args.ground_levels else None
    out_glb = args.output_glb if args.output_glb is not None else args.input_glb
    bake_glb(
        args.input_glb.resolve(),
        out_glb.resolve(),
        samples=args.samples,
        ao_radius_m=args.ao_radius,
        height_range_m=args.height_range,
        wear_width_m=args.wear_width,
        scope=args.scope,
        ground_levels=levels,
        seed=args.seed,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
