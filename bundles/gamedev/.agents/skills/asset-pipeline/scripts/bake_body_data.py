#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Bake linear body maps from a single UV-unwrapped GLB mesh in its bind pose.

  Blender --background --factory-startup --python-exit-code 1 --python bake_body_data.py -- model.glb out/body
  uv run bake_body_data.py --test

Outputs _data.png (RGB: AO visibility, concavity, normalized height) and _noise.png
(RGBA: broad, fine, two vertically stretched fields). Import as linear data with
mipmaps enabled and alpha-border processing disabled. Blender world Z is up.
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
import zlib
from pathlib import Path

import numpy as np


def normalize(vectors):
    return vectors / np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-12)


def weld_positions(positions, triangles):
    _, representatives, lookup = np.unique(
        np.rint(positions * 1e6).astype(np.int64), axis=0,
        return_index=True, return_inverse=True,
    )
    return positions[representatives], lookup[triangles], lookup


def surface_geometry(positions, triangles):
    points = positions[triangles]
    face_area = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    normals = np.zeros_like(positions)
    for corner in triangles.T:
        np.add.at(normals, corner, face_area)
    normals = normalize(normals)
    face_normals = normalize(face_area)

    edges = np.sort(np.stack((triangles, np.roll(triangles, -1, axis=1)), axis=-1), axis=-1)
    edges = edges.reshape(-1, 2)
    order = np.lexsort(edges.T)
    _, starts, counts = np.unique(edges[order], axis=0, return_index=True, return_counts=True)
    pairs = starts[counts == 2]
    first, second = order[pairs], order[pairs + 1]
    endpoints = edges[first]
    lengths = np.linalg.norm(positions[endpoints[:, 1]] - positions[endpoints[:, 0]], axis=1)
    from_edge = points[second // 3, (second % 3 + 2) % 3] - positions[endpoints[:, 0]]
    concave = np.einsum("ij,ij->i", face_normals[first // 3], from_edge) > 1e-7
    angle = np.arccos(np.clip(np.einsum("ij,ij->i", face_normals[first // 3], face_normals[second // 3]), -1, 1))
    angle_sum = np.zeros(len(positions))
    edge_sum = np.zeros(len(positions))
    for endpoint in endpoints.T:
        np.add.at(angle_sum, endpoint, angle * concave * lengths)
        np.add.at(edge_sum, endpoint, lengths)
    cavity = np.clip(6.0 * angle_sum / np.maximum(edge_sum, 1e-12), 0, 1)
    return normals, cavity


def ambient_visibility(positions, triangles, normals, radius, samples):
    from mathutils.bvhtree import BVHTree

    tree = BVHTree.FromPolygons(positions.tolist(), triangles.tolist(), all_triangles=True)
    sample_index = np.arange(samples)
    radial = np.sqrt((sample_index + 0.5) / samples)
    angle = sample_index * math.pi * (3.0 - math.sqrt(5.0))
    hemisphere = np.column_stack((radial * np.cos(angle), radial * np.sin(angle), np.sqrt(1 - radial**2)))
    reference = np.eye(3)[np.argmin(np.abs(normals), axis=1)]
    tangent = normalize(np.cross(normals, reference))
    bitangent = np.cross(normals, tangent)
    frames = np.stack((tangent, bitangent, normals), axis=1)
    visibility = np.ones(len(positions))
    for index, (point, frame) in enumerate(zip(positions, frames)):
        origin = (point + normals[index] * 0.0005).tolist()
        occlusion = 0.0
        for direction in hemisphere @ frame:
            _, _, _, distance = tree.ray_cast(origin, direction.tolist(), radius)
            if distance is not None:
                occlusion += 1.0 - distance / radius
        visibility[index] -= occlusion / samples
    return visibility


def rasterize(uvs, attributes, size):
    image = np.zeros((size, size, attributes.shape[-1]), dtype=np.float32)
    covered = np.zeros((size, size), dtype=bool)
    for uv, values in zip(uvs * size - 0.5, attributes):
        a, b, c = uv
        ab, ac = b - a, c - a
        det = ab[0] * ac[1] - ab[1] * ac[0]
        if abs(det) < 1e-10:
            continue
        lo = np.maximum(np.ceil(uv.min(axis=0)).astype(int), 0)
        hi = np.minimum(np.floor(uv.max(axis=0)).astype(int) + 1, size)
        xs = np.arange(lo[0], hi[0])[None, :] - a[0]
        ys = np.arange(lo[1], hi[1])[:, None] - a[1]
        u = (xs * ac[1] - ys * ac[0]) / det
        v = (ab[0] * ys - ab[1] * xs) / det
        inside = (u >= -1e-7) & (v >= -1e-7) & (u + v <= 1 + 1e-7)
        y, x = np.nonzero(inside)
        barycentric = np.column_stack((1 - u[inside] - v[inside], u[inside], v[inside]))
        image[y + lo[1], x + lo[0]] = barycentric @ values
        covered[y + lo[1], x + lo[0]] = True
    return image, covered


def value_noise(points, seed):
    cells = np.floor(points).astype(np.int32)
    weights = points - cells
    weights = weights * weights * (3.0 - 2.0 * weights)
    field = np.zeros(len(points))
    for x, y, z in np.ndindex(2, 2, 2):
        lattice = (cells + [x, y, z]).astype(np.uint32)
        h = lattice[:, 0] * 0x9E3779B1 ^ lattice[:, 1] * 0x85EBCA77 ^ lattice[:, 2] * 0xC2B2AE3D ^ seed
        h = (h ^ (h >> 16)) * 0x7FEB352D
        h = (h ^ (h >> 15)) * 0x846CA68B
        h ^= h >> 16
        weight = np.where([x, y, z], weights, 1.0 - weights).prod(axis=1)
        field += h * (1.0 / 4294967295.0) * weight
    return field


def noise_channels(points):
    broad = value_noise(points * 11.0, 1261)
    fine = value_noise(points * 47.0, 3209)
    drips = points * [88.0, 88.0, 8.0]
    return np.column_stack((broad, fine, value_noise(drips, 4099), value_noise(drips, 5107)))


def dilate(image, covered, padding):
    offsets = ((-1, 0), (0, -1), (0, 1), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1))
    source = covered.copy()
    for _ in range(padding):
        filled = source.copy()
        for dy, dx in offsets:
            src = (slice(max(0, -dy), source.shape[0] - max(0, dy)),
                   slice(max(0, -dx), source.shape[1] - max(0, dx)))
            dst = (slice(max(0, dy), source.shape[0] - max(0, -dy)),
                   slice(max(0, dx), source.shape[1] - max(0, -dx)))
            new = source[src] & ~filled[dst]
            image[dst][new] = image[src][new]
            filled[dst] |= new
        source = filled


def save_png(path, image):
    height, width, channels = image.shape
    pixels = np.rint(np.clip(image[::-1], 0, 1) * 255).astype(np.uint8)
    delta = pixels.copy()
    delta[:, 1:] -= pixels[:, :-1]
    rows = b"".join(b"\x01" + row.tobytes() for row in delta)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6 if channels == 4 else 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def read_body(path):
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(path), disable_bone_shape=True)
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if len(meshes) != 1 or meshes[0].data.uv_layers.active is None:
        raise ValueError("Expected one mesh with an active UV map")
    obj = meshes[0]
    mesh = obj.data
    mesh.calc_loop_triangles()
    positions = np.array([obj.matrix_world @ vertex.co for vertex in mesh.vertices])
    triangles = np.array([tri.vertices[:] for tri in mesh.loop_triangles])
    uv = np.array([loop.uv[:] for loop in mesh.uv_layers.active.data])
    loops = np.array([tri.loops[:] for tri in mesh.loop_triangles])
    return positions, triangles, uv[loops]


def bake(path, output, size, padding, samples):
    positions, triangles, uvs = read_body(path)
    bottom = positions.min(axis=0)
    top = positions.max(axis=0)
    height = top[2] - bottom[2]
    if height <= 0 or not np.all((uvs >= -1e-6) & (uvs <= 1 + 1e-6)):
        raise ValueError("Expected positive body height and UVs in the unit tile")
    origin = (bottom + top) * 0.5
    origin[2] = bottom[2]
    positions = (positions - origin) / height
    welded, welded_triangles, lookup = weld_positions(positions, triangles)
    normals, cavity = surface_geometry(welded, welded_triangles)
    visibility = ambient_visibility(welded, welded_triangles, normals, 0.13, samples)
    attributes = np.column_stack((positions, visibility[lookup], cavity[lookup]))
    atlas, covered = rasterize(uvs, attributes[triangles], size)
    if not covered.any():
        raise ValueError("No UV texel centers were covered")
    geom = np.broadcast_to([1.0, 0.0, 0.5], (size, size, 3)).copy().astype(np.float32)
    geom[covered] = atlas[covered][:, [3, 4, 2]]
    noise = np.full((size, size, 4), 0.5, dtype=np.float32)
    noise[covered] = noise_channels(atlas[covered][:, :3])
    dilate(geom, covered, padding)
    dilate(noise, covered, padding)
    output.parent.mkdir(parents=True, exist_ok=True)
    save_png(output.with_name(output.name + "_data.png"), geom)
    save_png(output.with_name(output.name + "_noise.png"), noise)
    print(f"BODY_DATA {size}x{size} coverage={covered.mean():.1%} gutter={padding}px samples={samples}")


def self_test():
    positions = np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., -1., 1.], [0., 0., 0.]])
    triangles = np.array([[0, 1, 2], [1, 4, 3]])
    welded, mesh, lookup = weld_positions(positions, triangles)
    assert len(welded) == 4 and lookup[0] == lookup[4]
    normals, concavity = surface_geometry(welded, mesh)
    np.testing.assert_allclose(np.linalg.norm(normals, axis=1), 1)
    assert concavity[lookup[0]] > 0.5 and concavity[lookup[2]] == 0
    assert np.allclose(surface_geometry(welded * [1, 1, -1], mesh)[1], 0)

    uvs = np.array([[[0., 0.], [0.5, 0.], [0., 0.5]], [[0.5, 0.5], [1., 0.5], [0.5, 1.]]])
    attrs = np.broadcast_to(np.array([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]), (2, 3, 3))
    image, mask = rasterize(uvs, attrs, 8)
    np.testing.assert_array_equal(image[:4, :4], image[4:, 4:])
    np.testing.assert_allclose(image[0, 0], [0.125, 0.125, 0.0])
    first = noise_channels(image[:4, :4].reshape(-1, 3))
    second = noise_channels(image[4:, 4:].reshape(-1, 3))
    np.testing.assert_array_equal(first, second)
    assert np.all((first >= 0) & (first <= 1)) and len(np.unique(first[:, 0])) > 3

    fill = np.zeros((5, 5, 1))
    fill[:1, :1] = 0.8
    dilate(fill, fill[:, :, 0] > 0, 1)
    np.testing.assert_array_equal(fill[:2, :2, 0], np.full((2, 2), 0.8))
    assert np.count_nonzero(fill) == 4
    print("BODY_DATA TEST PASS")


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glb", type=Path, nargs="?")
    parser.add_argument("output_prefix", type=Path, nargs="?")
    parser.add_argument("--size", type=int, default=2048)
    parser.add_argument("--padding", type=int, default=16)
    parser.add_argument("--samples", type=int, default=48)
    parser.add_argument("--test", action="store_true")
    options = parser.parse_args(args)
    if options.test:
        self_test()
    elif options.glb is None or options.output_prefix is None or min(options.size, options.padding, options.samples) < 1:
        parser.error("Provide a GLB, an output prefix, and positive size, padding and sample counts")
    else:
        bake(options.glb.resolve(), options.output_prefix, options.size, options.padding, options.samples)
