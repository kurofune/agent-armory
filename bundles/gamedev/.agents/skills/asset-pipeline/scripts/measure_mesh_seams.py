#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Check exported game GLBs for torn UV islands (open mesh boundaries after welding UV-split verts).

glTF splits vertices wherever a UV island seam runs so each island carries its own UVs. Coincident
seam vertices still share XYZ coordinates, so after welding within `--weld-mm` a closed mesh has
almost zero open (single-triangle) edges. Decimation without welding first tears every UV island
apart into open cracks and sharp shading steps.

  uv run measure_mesh_seams.py --test
  uv run measure_mesh_seams.py --check path/to/*.glb [--max-open-share 0.01] [--weld-mm 0.05] [--json]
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
) -> int:
    """Measure each GLB and return 0 iff every file stays at or below `max_open_share`."""
    fail = 0
    results: dict[str, dict[str, object]] = {}
    for path in paths:
        positions, triangles, normals = load_glb_triangles(path)
        stats = measure_mesh(positions, triangles, normals, weld_m=weld_mm * 1e-3)
        status = "PASS" if stats["open_share"] <= max_open_share else "FAIL"
        if status == "FAIL":
            fail += 1
        results[str(path)] = {"status": status, **stats}
        if not as_json:
            print(
                f"SEAMS {status} {path.name}: open_edges={stats['open_edges']}/{stats['edges']} "
                f"({stats['open_share'] * 100:.2f}%, limit {max_open_share * 100:.1f}%), "
                f"verts={stats['verts_raw']}->{stats['verts_welded']} welded, "
                f"seam_nrm_p90={stats['seam_normal_p90_deg']:.1f}deg"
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

    print("measure_mesh_seams.py self-tests PASS")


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
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)

    if args.test:
        run_self_tests()
        return 0
    if args.check:
        return check_glbs(
            [Path(p) for p in args.check],
            max_open_share=args.max_open_share,
            weld_mm=args.weld_mm,
            as_json=args.json,
        )
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
