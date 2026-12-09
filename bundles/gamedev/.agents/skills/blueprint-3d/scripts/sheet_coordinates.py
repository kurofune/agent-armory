# tool-scope: stage=3 route=blueprint-3d
"""Build metre-scale sheet coordinates on the blueprint's evaluated triangle topology."""
from collections import defaultdict
from heapq import heappop, heappush

import numpy as np


def unfold_triangles(positions, triangles, polygons):
    """Return three complex (u + iv) metre coordinates per triangle in winding order.

    Cross polygon diagonals first so every triangle writing a polygon corner agrees.
    Then cross coplanar edges before folds. Each hinge fixes both endpoints of the
    next triangle. Its third corner lies across the hinge at its original height.
    Incompatible edges outside the spanning tree become cuts.
    """
    points = positions[triangles]
    edges = np.roll(points, -1, axis=1) - points
    lengths = np.linalg.norm(edges, axis=2)
    area2 = np.cross(edges[:, 0], -edges[:, 2])
    magnitudes = np.linalg.norm(area2, axis=1)
    normals = area2 / np.where(magnitudes != 0, magnitudes, 1)[:, None]
    safe_lengths = np.where(lengths != 0, lengths, 1)
    along = np.sum(edges * -np.roll(edges, 1, axis=1), axis=2) / safe_lengths
    height = magnitudes[:, None] / safe_lengths

    owners = defaultdict(list)
    for face, corners in enumerate(triangles):
        for k in range(3):
            a, b = corners[k], corners[(k + 1) % 3]
            owners[min(a, b), max(a, b)].append((face, k))
    adjacent = [[] for _ in triangles]
    for uses in owners.values():
        if len(uses) != 2:
            continue
        (a, i), (b, j) = uses
        if lengths[a, i] == 0 or a == b:
            continue
        alignment = np.dot(normals[a], normals[b])
        if triangles[a, i] == triangles[b, j]:
            alignment = -alignment
        if polygons[a] == polygons[b]:
            priority = 0
        elif alignment > 1 - 1e-10:
            priority = 1
        else:
            priority = 2
        adjacent[a].append((priority, b, j, i))
        adjacent[b].append((priority, a, i, j))

    uv = np.zeros(triangles.shape, dtype=np.complex128)
    winding = np.zeros(len(triangles), dtype=int)
    for seed in range(len(triangles)):
        if winding[seed]:
            continue
        queue = [(0, seed, int(np.argmax(lengths[seed])), -1, -1)]
        while queue:
            _, face, k, parent, side = heappop(queue)
            if winding[face]:
                continue
            if parent == -1:
                a, b, sign = 0j, complex(lengths[face, k]), 1
            else:
                a, b = uv[parent, side], uv[parent, (side + 1) % 3]
                if triangles[face, k] == triangles[parent, side]:
                    sign = -winding[parent]
                else:
                    a, b, sign = b, a, winding[parent]
            axis = (b - a) / abs(b - a) if a != b else 1 + 0j
            c = a + axis * complex(along[face, k], sign * height[face, k])
            uv[face, [k, (k + 1) % 3, (k + 2) % 3]] = a, b, c
            winding[face] = sign
            for rank, neighbor, next_side, this_side in adjacent[face]:
                if not winding[neighbor]:
                    heappush(queue, (rank, neighbor, next_side, face, this_side))
    return uv


def write_sheet_layer(mesh, linear_transform):
    """Write TEXCOORD_2 on face corners, reserving TEXCOORD_1 for lightmaps."""
    mesh.calc_loop_triangles()
    positions = np.array([tuple(v.co) for v in mesh.vertices], dtype=float).reshape(-1, 3)
    triangles = np.array([tuple(t.vertices) for t in mesh.loop_triangles], dtype=int).reshape(-1, 3)
    polygons = [t.polygon_index for t in mesh.loop_triangles]
    uv = unfold_triangles(positions @ np.asarray(linear_transform).T, triangles, polygons)
    loops = np.array([tuple(t.loops) for t in mesh.loop_triangles], dtype=int).reshape(-1, 3)
    coords = np.zeros((len(mesh.loops), 2), dtype=np.float32)
    coords[loops, 0] = uv.real
    coords[loops, 1] = uv.imag
    if not mesh.uv_layers:
        mesh.uv_layers.new(name="UVMap").uv.foreach_set("vector", coords.ravel())
    if len(mesh.uv_layers) == 1:
        mesh.uv_layers.new(name="Lightmap", do_init=False)
    if len(mesh.uv_layers) == 2:
        mesh.uv_layers.new(name="SheetMetres", do_init=False)
    mesh.uv_layers[2].uv.foreach_set("vector", coords.ravel())
