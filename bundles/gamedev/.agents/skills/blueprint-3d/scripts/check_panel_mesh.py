#!/usr/bin/env python3
# tool-scope: stage=3 route=blueprint-3d
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy"]
# ///
"""Compare the corners, folded faces and open edges of each declared sheet with its GLB object."""
import argparse
from collections import Counter, defaultdict
import copy
from itertools import product
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "asset-pipeline" / "scripts"))
from bake_vertex_data import _collect_mesh_instances, read_accessor, read_glb
from check_parts import is_panels, loop_edges
from lib.panel_copies import expanded
from lib.panel_geometry import FLAT_DEG


def root_instances(doc, root):
    roots = [i for i, node in enumerate(doc["nodes"]) if node.get("name") == root]
    if not roots:
        return _collect_mesh_instances(doc)
    if len(roots) != 1:
        raise ValueError(f"ambiguous blueprint root {root!r}")
    index, = roots
    nodes = list(doc["nodes"])
    nodes[index] = {k: v for k, v in nodes[index].items() if k not in ("matrix", "translation", "rotation", "scale")}
    return _collect_mesh_instances(dict(doc, nodes=nodes, scenes=[{"nodes": roots}], scene=0))


def triangle_soup(doc, blob, instance):
    triangles = []
    transform = instance["world_mat"]
    for prim in doc["meshes"][instance["mesh_idx"]]["primitives"]:
        if prim.get("mode", 4) != 4:
            raise ValueError("expected triangle primitives")
        pos = read_accessor(doc, blob, prim["attributes"]["POSITION"])
        indices = read_accessor(doc, blob, prim["indices"]) if "indices" in prim else np.arange(len(pos))
        world = pos @ transform[:3, :3].T + transform[:3, 3]
        blender = world[:, [0, 2, 1]] * [1, -1, 1]
        triangles.append(blender[indices.reshape(-1, 3)])
    return np.concatenate(triangles)


def weld(soup, tolerance):
    corners, inverse = np.unique(soup.reshape(-1, 3), axis=0, return_inverse=True)
    if not np.isfinite(corners).all():
        raise ValueError("nonfinite corner position")
    cells = defaultdict(list)
    points, welded = [], []
    neighbors = list(product((-1, 0, 1), repeat=3))
    for point in corners:
        cell = tuple(math.floor(x / tolerance) for x in point)
        nearby = (i for offset in neighbors
                  for i in cells.get(tuple(a + b for a, b in zip(cell, offset)), ()))
        match = next((i for i in nearby if math.dist(point, points[i]) <= tolerance), None)
        if match is None:
            match = len(points)
            cells[cell].append(match)
            points.append(point)
        welded.append(match)
    return np.array(points), np.array(welded)[inverse].reshape(-1, 3)


def merged_faces(triangles, normals, uses, angle):
    adjacent = defaultdict(list)
    threshold = math.cos(math.radians(angle))
    for owners in uses.values():
        if len(owners) == 2:
            a, b = owners
            if normals[a] @ normals[b] >= threshold - 1e-14:
                adjacent[a].append(b)
                adjacent[b].append(a)
    remaining = set(range(len(triangles)))
    while remaining:
        queue = [remaining.pop()]
        corners = set()
        while queue:
            face = queue.pop()
            corners.update(triangles[face])
            for neighbor in adjacent[face]:
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    queue.append(neighbor)
        yield corners


def compare_sheet(item, soup, tolerance, angle):
    points, triangles = weld(soup, tolerance)
    names = list(item["vertices"])
    declared = np.array([item["vertices"][n] for n in names])
    labels = []
    problems = []
    for corner, point in enumerate(points):
        distances = np.linalg.norm(declared - point, axis=1)
        nearest = int(np.argmin(distances))
        if distances[nearest] <= tolerance:
            labels.append(names[nearest])
        else:
            labels.append(f"<corner {corner}>")
            problems.append(f"unexplained corner {point.tolist()}: nearest {names[nearest]} "
                            f"is {distances[nearest]:.6g} m away")
    for name in sorted(set(names) - set(labels)):
        problems.append(f"{name}: no matching mesh corner within {tolerance:g} m")
    for name, count in Counter(labels).items():
        if count > 1:
            problems.append(f"{name}: {count} separate mesh corners match this vertex")

    tri_points = points[triangles]
    normals = np.cross(tri_points[:, 1] - tri_points[:, 0], tri_points[:, 2] - tri_points[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    for i in np.flatnonzero(lengths == 0):
        problems.append(f"collapsed triangle at {[labels[v] for v in triangles[i]]}")
    normals /= np.where(lengths == 0, 1, lengths)[:, None]
    uses = defaultdict(list)
    for i, tri in enumerate(triangles):
        for edge in loop_edges(tri.tolist()):
            uses[edge].append(i)
    actual_free = set()
    for (a, b), owners in uses.items():
        edge = tuple(sorted((labels[a], labels[b])))
        if len(owners) == 1:
            actual_free.add(edge)
        elif len(owners) > 2:
            problems.append(f"{edge}: {len(owners)} triangles meet at this edge")

    declared_free = {tuple(sorted(pair)) for pair in item.get("free_edges", [])}
    for edge in sorted(actual_free - declared_free):
        problems.append(f"{edge}: unexpected open edge")
    for edge in sorted(declared_free - actual_free):
        problems.append(f"{edge}: declared hem edge is not open")
    actual_faces = {tuple(sorted(labels[v] for v in face)) for face in merged_faces(triangles, normals, uses, angle)}
    expected_faces = {tuple(sorted(face)) for face in item["faces"]}
    for face in sorted(expected_faces - actual_faces):
        problems.append(f"missing declared face {face}")
    for face in sorted(actual_faces - expected_faces):
        problems.append(f"unexpected merged face {face}")
    return problems


def check_model(blueprint, glb, angle=FLAT_DEG):
    """Return what differs between a GLB and the sheets of a blueprint whose copies are written out."""
    if not 0 <= angle < 90:
        raise ValueError("angle tolerance must be in [0, 90) degrees")
    tolerance = blueprint.get("tolerance", 0.01)
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("tolerance must be positive and finite")
    doc, blob = read_glb(glb)
    objects = defaultdict(list)
    for instance in root_instances(doc, blueprint.get("root", "ROOT")):
        objects[instance["name"]].append(instance)
    problems = []
    for section, spec in blueprint["parts"].items():
        for item in filter(is_panels, spec["items"]):
            name = f"{section}__{item['id']}"
            if len(objects[name]) != 1:
                problems.append(f"{name}: expected one mesh object, found {len(objects[name])}")
                continue
            try:
                soup = triangle_soup(doc, blob, objects[name][0])
                messages = compare_sheet(item, soup, tolerance, angle)
                problems.extend(f"{name}: {message}" for message in messages)
            except ValueError as error:
                problems.append(f"{name}: {error}")
    return problems


def self_test():
    from bake_vertex_data import write_glb_atomic
    from measure_mesh_seams import _write_test_glb

    fixture = Path(__file__).parent / "fixtures" / "tent" / "parts.json"
    blueprint = json.loads(fixture.read_text())
    item, = blueprint["parts"]["10_cover"]["items"]
    other = dict(copy.deepcopy(item), id="lining")
    blueprint["parts"]["10_cover"]["items"].append(other)
    coords = dict(item["vertices"])
    front = [("a", "notch", "west"), ("notch", "b", "east"), ("notch", "east", "west")]
    ends = [("b", "c", "east"), ("d", "a", "west")]
    rear = [("c", "d", "west"), ("west", "east", "c")]
    alternate = [("c", "d", "east"), ("d", "west", "east")]

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "tent.glb"

        def check(faces):
            xyz = np.array([coords[n] for tri in faces for n in tri])
            yup = xyz[:, [0, 2, 1]] * [1, 1, -1]
            _write_test_glb(path, yup - [2, 3, 4], np.zeros((len(yup), 2)), np.arange(len(yup)))
            doc, blob = read_glb(path)
            doc["nodes"] = [
                {"name": "TENT", "translation": [6, 0, 0], "children": [1]},
                {"translation": [2, 3, 4], "children": [2, 3]},
                {"mesh": 0, "name": "10_cover__tent"}, {"mesh": 0, "name": "10_cover__lining"},
            ]
            doc["scenes"] = [{"nodes": [0]}]
            write_glb_atomic(path, doc, blob)
            return check_model(blueprint, path)

        assert not check(front + ends + rear)
        assert not check(front + ends + alternate)
        paired = copy.deepcopy(blueprint)
        paired["symmetry"] = {"back": {"normal": [0, 1, 0], "through": [0, 0, 0], "why": "made-up fact"}}
        paired["parts"]["10_cover"]["items"].append(
            dict(id="tent_back", kind="panels", mirror="10_cover.tent", across="back", why="made-up fact"))
        absent = check_model(expanded(paired), path)
        assert absent == ["10_cover__tent_back: expected one mesh object, found 0"], absent
        doc, blob = read_glb(path)
        doc["nodes"][1]["children"].append(4)
        doc["nodes"].append({"mesh": 0, "name": "10_cover__tent_back", "scale": [1, 1, -1], "translation": [0, 0, -8]})
        write_glb_atomic(path, doc, blob)
        assert not check_model(expanded(paired), path)
        doc["nodes"][4] = {"mesh": 0, "name": "10_cover__tent_back"}
        write_glb_atomic(path, doc, blob)
        unturned = check_model(expanded(paired), path)
        assert any(p.startswith("10_cover__tent_back: notch: no matching mesh corner") for p in unturned), unturned
        doc, blob = read_glb(path)
        doc["nodes"][3]["translation"] = [0, 0.5, 0]
        write_glb_atomic(path, doc, blob)
        shifted = check_model(blueprint, path)
        assert shifted and all(p.startswith("10_cover__lining:") for p in shifted), shifted
        closed = check(front + ends + rear + [("a", "d", "notch"), ("d", "c", "notch"), ("c", "b", "notch")])
        assert any("10_cover__tent" in p and "notch" in p and "hem edge is not open" in p for p in closed), closed

        outer = ["c", "d", "west", "east"]
        centre = np.mean([coords[n] for n in outer], axis=0)
        ring_faces = []
        for a, b in zip(outer, outer[1:] + outer[:1]):
            coords[a + "_ring"] = (coords[a] + centre) / 2
            ring_faces.extend([(a, b, b + "_ring"), (a, b + "_ring", a + "_ring")])
        ring_faces.extend(tuple(n + "_ring" for n in tri) for tri in rear)
        errors = check(front + ends + ring_faces)
        assert any("10_cover__tent: unexplained corner" in p and "nearest" in p for p in errors), errors
        missing = check([tri for tri in front + ends + rear if "east" not in tri])
        assert any("east: no matching mesh corner" in p for p in missing), missing
    print("[test] check_panel_mesh.py PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blueprint", nargs="?", type=Path)
    parser.add_argument("glb", nargs="?", type=Path)
    parser.add_argument("--angle-deg", type=float, default=FLAT_DEG, help="coplanar face angle tolerance in degrees")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if args.test:
        self_test()
        return 0
    if not (args.blueprint and args.glb):
        parser.error("supply parts.json and the exported GLB")
    try:
        problems = check_model(expanded(json.loads(args.blueprint.read_text())), args.glb, args.angle_deg)
    except (KeyError, TypeError, IndexError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print("\n".join(problems) if problems else "Panel meshes PASS")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
