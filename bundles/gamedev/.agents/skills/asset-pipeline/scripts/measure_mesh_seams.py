#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Check exported game GLBs for torn UV islands (open mesh boundaries after welding UV-split verts)
and for collapsed UVs (triangles with real surface area but no UV area).

glTF splits vertices wherever a UV island seam runs so each island carries its own UVs. Coincident
seam vertices still share XYZ coordinates, so after welding within `--weld-mm` a closed mesh has
almost zero open (single-triangle) edges. Decimation without welding first tears every UV island
apart into open cracks and sharp shading steps.

A triangle whose UVs are collinear (a hole cap given its edge's UVs and their midpoint) samples one
texel row along an island border and renders as a flat shard of whatever colour lies there.
`collapsed_uv_share` is the share of surface area on such triangles (UV density under 0.1% of the
mesh median). `--repair` moves each collapsed triangle's free corners (vertices no healthy triangle
uses) to their mirror image across the shared edge inside the neighbouring triangle's UVs, so the
cap samples the texels right beside the crack, and rewrites TEXCOORD_0 in place.

  uv run measure_mesh_seams.py --test
  uv run measure_mesh_seams.py --check path/to/*.glb [--max-open-share 0.01] [--max-collapsed-uv-share 0.001] [--weld-mm 0.05] [--json]
  uv run measure_mesh_seams.py --repair path/to/*.glb
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True

WELD_MM = 0.05
MAX_OPEN_SHARE = 0.01

COMPONENT_DTYPE = {
    5121: "<u1",
    5123: "<u2",
    5125: "<u4",
    5126: "<f4",
}

TYPE_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_accessor(doc: dict, binary: bytes, acc_index: int) -> np.ndarray:
    """Decode one glTF buffer accessor into a NumPy array."""
    acc = doc["accessors"][acc_index]
    view = doc["bufferViews"][acc["bufferView"]]
    comp_dtype = np.dtype(COMPONENT_DTYPE[acc["componentType"]])
    num_comp = TYPE_COMPONENTS[acc["type"]]
    count = acc["count"]
    offset = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = view.get("byteStride")
    item_bytes = comp_dtype.itemsize * num_comp
    if stride and stride != item_bytes:
        raw = np.frombuffer(binary, dtype=np.uint8, count=count * stride, offset=offset)
        raw = raw.reshape(count, stride)[:, :item_bytes]
        arr = np.frombuffer(raw.tobytes(), dtype=comp_dtype).reshape(count, num_comp)
    else:
        arr = np.frombuffer(binary, dtype=comp_dtype, count=count * num_comp, offset=offset)
        if num_comp > 1:
            arr = arr.reshape(count, num_comp)
    return arr


def _split_glb(data: bytes) -> tuple[dict, int, bytes]:
    json_len = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20 : 20 + json_len])
    bin_off = 20 + json_len
    bin_len = struct.unpack_from("<I", data, bin_off)[0]
    return doc, bin_off + 8, data[bin_off + 8 : bin_off + 8 + bin_len]


def _uv_primitives(doc: dict, binary: bytes):
    """Yield (prim, positions, uvs, triangles) for every textured triangle primitive."""
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if prim.get("mode", 4) != 4 or "TEXCOORD_0" not in prim["attributes"]:
                continue
            pos = read_accessor(doc, binary, prim["attributes"]["POSITION"]).astype(np.float64)
            uvs = read_accessor(doc, binary, prim["attributes"]["TEXCOORD_0"]).astype(np.float64)
            if "indices" in prim:
                tris = read_accessor(doc, binary, prim["indices"]).astype(np.int64).reshape(-1, 3)
            else:
                tris = np.arange(len(pos), dtype=np.int64).reshape(-1, 3)
            yield prim, pos, uvs, tris


def _tri_areas(positions: np.ndarray, uvs: np.ndarray, triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    p0, p1, p2 = (positions[triangles[:, i]] for i in range(3))
    area3 = 0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1)
    d1 = uvs[triangles[:, 1]] - uvs[triangles[:, 0]]
    d2 = uvs[triangles[:, 2]] - uvs[triangles[:, 0]]
    area_uv = 0.5 * np.abs(d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
    return area3, area_uv


def collapsed_uv_mask(
    positions: np.ndarray, uvs: np.ndarray, triangles: np.ndarray, min_area_m2: float = 1e-8, rel_density: float = 1e-3
) -> np.ndarray:
    """Triangles with real surface area whose UV density is under `rel_density` of the mesh median.

    A hidden interior cap mapped onto a small patch beside its rim is stretched (around 1% of the
    median) but not collapsed; a cap on one texel row sits under 0.1%.
    """
    area3, area_uv = _tri_areas(positions, uvs, triangles)
    real = area3 > min_area_m2
    if not real.any():
        return np.zeros(len(triangles), dtype=bool)
    median = float(np.median(area_uv[real] / area3[real]))
    return real & (area_uv < rel_density * median * area3)


def mirror_apex_uv(a, b, o, p, ua, ub, uo) -> np.ndarray | None:
    """UV for point `p` beside edge a-b, mirrored into triangle (a, b, o) whose UVs are (ua, ub, uo).

    The result sits at p's position along the edge and at p's distance from it (scaled by the
    neighbour's UV density across the edge, capped at o's), on o's side, so a triangle (a, b, p)
    samples the texels just inside the neighbouring island. None when either triangle is degenerate.
    """
    a, b, o, p = (np.asarray(v, dtype=np.float64) for v in (a, b, o, p))
    ua, ub, uo = (np.asarray(v, dtype=np.float64) for v in (ua, ub, uo))
    e = b - a
    l2 = float(e @ e)
    d = ub - ua
    d2 = float(d @ d)
    if l2 < 1e-16 or d2 < 1e-18:
        return None
    t = float((p - a) @ e) / l2
    h = float(np.linalg.norm(p - a - t * e))
    ho = float(np.linalg.norm(o - a - (float((o - a) @ e) / l2) * e))
    w = uo - ua
    w_perp = w - (float(w @ d) / d2) * d
    hu = float(np.linalg.norm(w_perp))
    if ho < 1e-12 or hu < 1e-12:
        return None
    return ua + min(max(t, 0.0), 1.0) * d + (w_perp / hu) * min(h * hu / ho, hu)


def repair_collapsed_uvs(
    positions: np.ndarray, uvs: np.ndarray, triangles: np.ndarray, passes: int = 8, weld_m: float = WELD_MM * 1e-3
) -> tuple[np.ndarray, int, int]:
    """Return (new_uvs, repaired_tris, still_collapsed_tris); only free vertices are moved.

    Edges are matched by welded position, since glTF splits a vertex wherever its normal differs
    between faces; a neighbour only counts when its UVs at the shared corners equal the cap's.
    """
    uvs = uvs.copy()
    bad = collapsed_uv_mask(positions, uvs, triangles)
    uses = np.bincount(triangles.ravel(), minlength=len(positions))
    bad_uses = np.bincount(triangles[bad].ravel(), minlength=len(positions))
    anchored = ~((uses == bad_uses) & (uses > 0))
    quant = np.ascontiguousarray(np.rint(positions / weld_m).astype(np.int64))
    _, wid = np.unique(quant.view([("x", np.int64), ("y", np.int64), ("z", np.int64)]).ravel(), return_inverse=True)
    owner: dict[tuple[int, int], list[int]] = {}

    def claim(t: int) -> None:
        tri = triangles[t]
        for i in range(3):
            a, b = int(wid[tri[i]]), int(wid[tri[(i + 1) % 3]])
            owner.setdefault((min(a, b), max(a, b)), []).append(t)

    def neighbour(t: int, a: int, b: int) -> int | None:
        wa, wb = int(wid[a]), int(wid[b])
        for ot in owner.get((min(wa, wb), max(wa, wb)), []):
            if ot == t:
                continue
            corner = {int(wid[v]): int(v) for v in triangles[ot]}
            if np.allclose(uvs[corner[wa]], uvs[a], atol=1e-6) and np.allclose(uvs[corner[wb]], uvs[b], atol=1e-6):
                return next(int(v) for v in triangles[ot] if int(wid[v]) not in (wa, wb))
        return None

    for t in np.flatnonzero(~bad):
        claim(int(t))
    pending = [int(t) for t in np.flatnonzero(bad)]
    repaired = 0
    for _ in range(passes):
        waiting: list[int] = []
        for t in pending:
            tri = [int(v) for v in triangles[t]]
            frees = [v for v in tri if not anchored[v]]
            fixed = False
            if frees:
                fixed_pts = [v for v in tri if anchored[v]]
                for i in range(len(fixed_pts)):
                    for j in range(i + 1, len(fixed_pts)):
                        a, b = fixed_pts[i], fixed_pts[j]
                        o = neighbour(t, a, b)
                        if o is None:
                            continue
                        new = [mirror_apex_uv(positions[a], positions[b], positions[o], positions[f], uvs[a], uvs[b], uvs[o]) for f in frees]
                        if any(n is None for n in new):
                            continue
                        for f, n in zip(frees, new):
                            uvs[f] = n
                            anchored[f] = True
                        fixed = True
                        break
                    if fixed:
                        break
            if fixed:
                repaired += 1
                claim(t)
            else:
                waiting.append(t)
        if len(waiting) == len(pending):
            break
        pending = waiting
    left = int(collapsed_uv_mask(positions, uvs, triangles).sum())
    return uvs, repaired, left


def collapsed_uv_share(path: Path) -> tuple[float, int]:
    """(share of textured surface area on collapsed-UV triangles, collapsed triangle count)."""
    doc, _, binary = _split_glb(path.read_bytes())
    total = bad_area = 0.0
    count = 0
    for _, pos, uvs, tris in _uv_primitives(doc, binary):
        area3, _ = _tri_areas(pos, uvs, tris)
        mask = collapsed_uv_mask(pos, uvs, tris)
        total += float(area3.sum())
        bad_area += float(area3[mask].sum())
        count += int(mask.sum())
    return (bad_area / total if total > 0 else 0.0), count


def repair_glb(path: Path) -> tuple[int, int]:
    """Rewrite TEXCOORD_0 of every textured primitive in place; return (repaired, still_collapsed)."""
    data = bytearray(path.read_bytes())
    doc, bin_start, binary = _split_glb(bytes(data))
    repaired = left = 0
    for prim, pos, uvs, tris in _uv_primitives(doc, binary):
        new_uvs, fixed, remaining = repair_collapsed_uvs(pos, uvs, tris)
        repaired += fixed
        left += remaining
        if not fixed:
            continue
        acc = doc["accessors"][prim["attributes"]["TEXCOORD_0"]]
        if acc["componentType"] != 5126 or acc.get("normalized"):
            raise ValueError(f"{path}: TEXCOORD_0 is not plain float, cannot rewrite in place")
        view = doc["bufferViews"][acc["bufferView"]]
        offset = bin_start + view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        stride = view.get("byteStride") or 8
        packed = new_uvs.astype("<f4")
        for i in range(acc["count"]):
            data[offset + i * stride : offset + i * stride + 8] = packed[i].tobytes()
    path.write_bytes(bytes(data))
    return repaired, left


def load_glb_triangles(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Return concatenated (positions[V,3], triangles[T,3], normals[V,3] or None) from a GLB."""
    data = path.read_bytes()
    json_len = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20 : 20 + json_len])
    bin_off = 20 + json_len
    bin_len = struct.unpack_from("<I", data, bin_off)[0]
    binary = data[bin_off + 8 : bin_off + 8 + bin_len]

    pos_parts: list[np.ndarray] = []
    nrm_parts: list[np.ndarray] = []
    tri_parts: list[np.ndarray] = []
    has_normals = True
    vert_offset = 0

    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if prim.get("mode", 4) != 4:
                continue
            pos = read_accessor(doc, binary, prim["attributes"]["POSITION"]).astype(np.float64)
            n = len(pos)
            pos_parts.append(pos)
            if "NORMAL" in prim["attributes"]:
                nrm_parts.append(read_accessor(doc, binary, prim["attributes"]["NORMAL"]).astype(np.float64))
            else:
                has_normals = False
            if "indices" in prim:
                idx = read_accessor(doc, binary, prim["indices"]).astype(np.int64).reshape(-1, 3)
            else:
                idx = np.arange(n, dtype=np.int64).reshape(-1, 3)
            tri_parts.append(idx + vert_offset)
            vert_offset += n

    if not pos_parts:
        raise ValueError(f"{path}: no triangle primitives found")
    positions = np.vstack(pos_parts)
    triangles = np.vstack(tri_parts)
    normals = np.vstack(nrm_parts) if has_normals and len(nrm_parts) == len(pos_parts) else None
    return positions, triangles, normals


def measure_mesh(
    positions: np.ndarray,
    triangles: np.ndarray,
    normals: np.ndarray | None = None,
    weld_m: float = WELD_MM * 1e-3,
) -> dict[str, float | int]:
    """Count open and non-manifold edges and UV-seam normal jumps after welding within `weld_m`."""
    quant = np.rint(positions / weld_m).astype(np.int64)
    q_view = np.ascontiguousarray(quant).view([("x", np.int64), ("y", np.int64), ("z", np.int64)]).ravel()
    _, inverse = np.unique(q_view, return_inverse=True)

    w_tris = inverse[triangles]
    non_deg = (w_tris[:, 0] != w_tris[:, 1]) & (w_tris[:, 1] != w_tris[:, 2]) & (w_tris[:, 2] != w_tris[:, 0])
    w_tris = w_tris[non_deg]

    e0 = np.sort(w_tris[:, [0, 1]], axis=1)
    e1 = np.sort(w_tris[:, [1, 2]], axis=1)
    e2 = np.sort(w_tris[:, [2, 0]], axis=1)
    edges = np.vstack([e0, e1, e2])
    e_view = np.ascontiguousarray(edges).view([("a", np.int64), ("b", np.int64)]).ravel()
    _, counts = np.unique(e_view, return_counts=True)

    total_edges = int(len(counts))
    open_edges = int(np.sum(counts == 1))
    nonmanifold_edges = int(np.sum(counts > 2))
    open_share = float(open_edges) / float(max(total_edges, 1))

    seam_normal_p90_deg = 0.0
    if normals is not None and len(normals) == len(positions):
        order = np.argsort(inverse)
        inv_s = inverse[order]
        nrm_s = normals[order]
        split_idx = np.flatnonzero(np.diff(inv_s)) + 1
        starts = np.concatenate(([0], split_idx))
        ends = np.concatenate((split_idx, [len(inv_s)]))
        multi = np.flatnonzero((ends - starts) > 1)
        if len(multi) > 0:
            diffs: list[float] = []
            for m in multi:
                s, e = starts[m], ends[m]
                ref = nrm_s[s]
                dots = np.clip(nrm_s[s + 1 : e] @ ref, -1.0, 1.0)
                diffs.extend(np.degrees(np.arccos(dots)).tolist())
            if diffs:
                seam_normal_p90_deg = float(np.percentile(diffs, 90))

    return {
        "verts_raw": int(len(positions)),
        "verts_welded": int(inverse.max() + 1) if len(inverse) else 0,
        "tris": int(len(w_tris)),
        "edges": total_edges,
        "open_edges": open_edges,
        "nonmanifold_edges": nonmanifold_edges,
        "open_share": open_share,
        "seam_normal_p90_deg": seam_normal_p90_deg,
    }


def check_glbs(
    paths: list[Path],
    max_open_share: float = MAX_OPEN_SHARE,
    weld_mm: float = WELD_MM,
    as_json: bool = False,
    max_collapsed_uv_share: float | None = None,
) -> int:
    """Measure each GLB; 0 iff every file stays within `max_open_share` (and `max_collapsed_uv_share` when set)."""
    fail = 0
    results: dict[str, dict[str, object]] = {}
    for path in paths:
        positions, triangles, normals = load_glb_triangles(path)
        stats = measure_mesh(positions, triangles, normals, weld_m=weld_mm * 1e-3)
        stats["collapsed_uv_share"], stats["collapsed_uv_tris"] = collapsed_uv_share(path)
        ok = stats["open_share"] <= max_open_share
        if max_collapsed_uv_share is not None:
            ok = ok and stats["collapsed_uv_share"] <= max_collapsed_uv_share
        status = "PASS" if ok else "FAIL"
        if status == "FAIL":
            fail += 1
        results[str(path)] = {"status": status, **stats}
        if not as_json:
            print(
                f"SEAMS {status} {path.name}: open_edges={stats['open_edges']}/{stats['edges']} "
                f"({stats['open_share'] * 100:.2f}%, limit {max_open_share * 100:.1f}%), "
                f"verts={stats['verts_raw']}->{stats['verts_welded']} welded, "
                f"seam_nrm_p90={stats['seam_normal_p90_deg']:.1f}deg, "
                f"collapsed_uv={stats['collapsed_uv_tris']} tris ({stats['collapsed_uv_share'] * 100:.3f}% area"
                + (f", limit {max_collapsed_uv_share * 100:.3f}%)" if max_collapsed_uv_share is not None else ")")
            )
    if as_json:
        print(json.dumps(results, indent=2))
    return 1 if fail else 0


def _make_closed_box() -> tuple[np.ndarray, np.ndarray]:
    verts = np.array(
        [
            [0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
            [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
        ],
        dtype=np.float64,
    )
    tris = np.array(
        [
            [0, 2, 1], [0, 3, 2],
            [4, 5, 6], [4, 6, 7],
            [0, 1, 5], [0, 5, 4],
            [2, 3, 7], [2, 7, 6],
            [1, 2, 6], [1, 6, 5],
            [3, 0, 4], [3, 4, 7],
        ],
        dtype=np.int64,
    )
    return verts, tris


def run_self_tests() -> None:
    v, t = _make_closed_box()
    split_v = v[t.ravel()]
    split_t = np.arange(len(split_v), dtype=np.int64).reshape(-1, 3)
    s_ok = measure_mesh(split_v, split_t)
    assert s_ok["open_edges"] == 0, s_ok

    torn_v = split_v.copy()
    torn_v[0:6, 2] -= 0.002
    s_torn = measure_mesh(torn_v, split_t)
    assert s_torn["open_edges"] >= 4 and s_torn["open_share"] > MAX_OPEN_SHARE, s_torn

    s_hole = measure_mesh(v, t[2:])
    assert s_hole["open_edges"] == 4, s_hole

    normals = np.tile(np.array([[0.0, 0.0, 1.0]]), (len(split_v), 1))
    normals[0] = np.array([1.0, 0.0, 0.0])
    s_nrm = measure_mesh(split_v, split_t, normals)
    assert s_nrm["seam_normal_p90_deg"] > 0.0 or s_nrm["verts_welded"] == 8, s_nrm

    # A unit quad (two healthy triangles) with a hole-cap sliver below its bottom edge whose UVs
    # are the edge's UVs and their midpoint: collinear, so it is collapsed until repaired.
    qp = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0.5, -0.1, 0]], dtype=np.float64)
    qu = np.array([[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.4], [0.3, 0.2]], dtype=np.float64)
    qt = np.array([[0, 1, 2], [0, 2, 3], [1, 0, 4]], dtype=np.int64)
    assert collapsed_uv_mask(qp, qu, qt).tolist() == [False, False, True]
    fixed_uv, repaired, left = repair_collapsed_uvs(qp, qu, qt)
    assert (repaired, left) == (1, 0), (repaired, left)
    assert np.allclose(fixed_uv[:4], qu[:4]), "anchored vertices never move"
    assert np.allclose(fixed_uv[4], [0.3, 0.22]), fixed_uv[4]
    assert mirror_apex_uv(qp[0], qp[0], qp[2], qp[4], qu[0], qu[1], qu[2]) is None
    assert np.allclose(mirror_apex_uv(qp[0], qp[1], qp[2], [0.5, -5.0, 0.0], qu[0], qu[1], qu[2]), [0.3, 0.4])

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        glb = Path(tmp) / "cap.glb"
        _write_test_glb(glb, qp, qu, qt)
        assert collapsed_uv_share(glb)[1] == 1
        assert check_glbs([glb], max_open_share=1.0, max_collapsed_uv_share=0.001) == 1
        assert repair_glb(glb) == (1, 0)
        assert collapsed_uv_share(glb) == (0.0, 0)
        assert check_glbs([glb], max_open_share=1.0, max_collapsed_uv_share=0.001) == 0

    print("measure_mesh_seams.py self-tests PASS")


def _write_test_glb(path: Path, positions: np.ndarray, uvs: np.ndarray, triangles: np.ndarray) -> None:
    pos = positions.astype("<f4").tobytes()
    uv = uvs.astype("<f4").tobytes()
    idx = triangles.astype("<u4").tobytes()
    binary = pos + uv + idx
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos)},
            {"buffer": 0, "byteOffset": len(pos), "byteLength": len(uv)},
            {"buffer": 0, "byteOffset": len(pos) + len(uv), "byteLength": len(idx)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": len(uvs), "type": "VEC2"},
            {"bufferView": 2, "componentType": 5125, "count": triangles.size, "type": "SCALAR"},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2}]}],
    }
    body = json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    binary += b"\0" * (-len(binary) % 4)
    total = 12 + 8 + len(body) + 8 + len(binary)
    path.write_bytes(
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(body), 0x4E4F534A) + body
        + struct.pack("<II", len(binary), 0x004E4942) + binary
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic unit tests")
    parser.add_argument("--check", nargs="+", metavar="GLB", help="Check one or more GLB files")
    parser.add_argument("--weld-mm", type=float, default=WELD_MM, help=f"Weld tolerance in mm (default {WELD_MM})")
    parser.add_argument(
        "--max-open-share",
        type=float,
        default=MAX_OPEN_SHARE,
        help=f"Max allowed open edge ratio (default {MAX_OPEN_SHARE})",
    )
    parser.add_argument(
        "--max-collapsed-uv-share",
        type=float,
        default=None,
        help="Max allowed share of surface area on collapsed-UV triangles (default: report only)",
    )
    parser.add_argument("--repair", nargs="+", metavar="GLB", help="Rewrite collapsed UVs in place")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)

    if args.test:
        run_self_tests()
        return 0
    if args.repair:
        worst = 0
        for p in args.repair:
            repaired, left = repair_glb(Path(p))
            worst = max(worst, left)
            print(f"UV_REPAIR {Path(p).name}: repaired={repaired} still_collapsed={left}")
        return 1 if worst else 0
    if args.check:
        return check_glbs(
            [Path(p) for p in args.check],
            max_open_share=args.max_open_share,
            weld_mm=args.weld_mm,
            as_json=args.json,
            max_collapsed_uv_share=args.max_collapsed_uv_share,
        )
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
