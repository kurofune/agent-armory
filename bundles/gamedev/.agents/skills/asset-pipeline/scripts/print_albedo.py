#!/usr/bin/env python3
"""Print a character's albedo from unlit concept views registered to its mesh.

For each view (front, left, back, right) the tool fits an orthographic camera to the mesh in its
rest pose so the rendered silhouette lands on the view's silhouette, then bakes a new albedo in
the mesh's UV space: every texel takes the view that sees it most head-on, depth-tested so hidden
surfaces take no paint, blended across the seams between views and faded out near silhouette and
occlusion edges. Texels no view sees keep the fallback albedo, tone-matched to the print.

Self-tests (made-up mesh and views):
  uv run -q --with numpy --with pillow python3 .agents/skills/asset-pipeline/scripts/print_albedo.py --test
Print:
  uv run -q --with numpy --with pillow python3 .agents/skills/asset-pipeline/scripts/print_albedo.py \
    --glb client/assets/characters/hero.glb \
    --views art/candidates/hero/unlit_views \
    --fallback client/assets/textures/hero_albedo.png \
    --out client/assets/textures/hero_albedo_print.png \
    --record art/reviews/hero/print
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

VIEW_YAW = {"front": 0.0, "left": 90.0, "back": 180.0, "right": -90.0}
VIEW_COLOUR = {"front": (200, 60, 50), "left": (60, 150, 70), "back": (60, 100, 200), "right": (215, 180, 50)}
FALLBACK_COLOUR = (70, 70, 70)
EMPTY_COLOUR = (0, 0, 0)
SILHOUETTE_BELOW = 235

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


@dataclass(frozen=True)
class Mesh:
    positions: np.ndarray
    normals: np.ndarray
    uvs: np.ndarray
    tris: np.ndarray


@dataclass(frozen=True)
class Camera:
    """Orthographic camera on a square canvas. The model faces +Z; yaw 0 looks at its front and
    yaw 90 stands on its left. `scale` is canvas pixels per model unit and (cx, cy) is where the
    model origin lands, both at the canvas size the camera was fitted on."""

    yaw: float
    pitch: float
    roll: float
    scale: float
    cx: float
    cy: float
    canvas: int

    def axes(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        y, p, r = np.radians([self.yaw, self.pitch, self.roll])
        toward = np.array([np.sin(y) * np.cos(p), np.sin(p), np.cos(y) * np.cos(p)])
        right = np.array([np.cos(y), 0.0, -np.sin(y)])
        up = np.cross(toward, right)
        return right * np.cos(r) + up * np.sin(r), up * np.cos(r) - right * np.sin(r), toward

    def project(self, points: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
        """Pixel coordinates on a `size` canvas and depth toward the camera (larger is nearer)."""
        right, up, toward = self.axes()
        k = size / self.canvas
        xy = np.stack([self.cx + self.scale * (points @ right), self.cy - self.scale * (points @ up)], axis=1) * k
        return xy, points @ toward


@dataclass(frozen=True)
class Options:
    depth_size: int = 2048
    cos_min: float = 0.22
    cos_fade: float = 0.18
    sharpness: float = 10.0
    feather_px: float = 5.0
    occluder_px: float = 0.0
    depth_tol: float = 0.012
    depth_edge: float = 0.04
    pinhole_px: int = 2
    normal_radius: float = 0.02
    pad_texels: int = 8


# --- Mesh ------------------------------------------------------------------------------------

def _accessor(gltf: dict, blob: bytes, index: int) -> np.ndarray:
    acc = gltf["accessors"][index]
    view = gltf["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(COMPONENT[acc["componentType"]])
    width = WIDTH[acc["type"]]
    item = dtype.itemsize * width
    stride = view.get("byteStride") or item
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    rows = np.arange(acc["count"])[:, None] * stride + np.arange(item)[None, :] + start
    data = np.frombuffer(blob, np.uint8)[rows].copy().view(dtype).reshape(acc["count"], width)
    if acc.get("normalized"):
        return data.astype(np.float64) / np.iinfo(dtype).max
    return data


def _node_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], np.float64).reshape(4, 4).T
    m = np.eye(4)
    x, y, z, w = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    m[:3, :3] = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]) * np.array(node.get("scale", [1.0, 1.0, 1.0]))[None, :]
    m[:3, 3] = node.get("translation", [0.0, 0.0, 0.0])
    return m


def _world_matrices(gltf: dict) -> list[np.ndarray]:
    nodes = gltf["nodes"]
    world: list[np.ndarray | None] = [None] * len(nodes)

    def visit(index: int, parent: np.ndarray) -> None:
        world[index] = parent @ _node_matrix(nodes[index])
        for child in nodes[index].get("children", []):
            visit(child, world[index])

    for scene in gltf["scenes"]:
        for root in scene["nodes"]:
            visit(root, np.eye(4))
    return world


def skin_rest(positions: np.ndarray, normals: np.ndarray, joints: np.ndarray, weights: np.ndarray,
              joint_world: np.ndarray, inverse_bind: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vertex positions and normals of a skinned mesh with every joint at its rest transform."""
    palette = joint_world @ inverse_bind
    blend = np.einsum("vj,vjab->vab", weights, palette[joints])
    homog = np.concatenate([positions, np.ones((len(positions), 1))], axis=1)
    out_p = np.einsum("vab,vb->va", blend, homog)[:, :3]
    out_n = np.einsum("vab,vb->va", blend[:, :3, :3], normals)
    return out_p, out_n / np.maximum(np.linalg.norm(out_n, axis=1, keepdims=True), 1e-12)


def read_glb(path: Path) -> Mesh:
    """The first mesh of a GLB, all its primitives joined, posed at the file's rest transforms."""
    raw = path.read_bytes()
    _, _, length = struct.unpack("<4sII", raw[:12])
    offset, chunks = 12, []
    while offset < length:
        size, _ = struct.unpack("<I4s", raw[offset:offset + 8])
        chunks.append(raw[offset + 8:offset + 8 + size])
        offset += 8 + size
    gltf, blob = json.loads(chunks[0]), chunks[1]
    world = _world_matrices(gltf)
    node_index = next(i for i, n in enumerate(gltf["nodes"]) if "mesh" in n)
    node = gltf["nodes"][node_index]

    parts: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    base = 0
    for prim in gltf["meshes"][node["mesh"]]["primitives"]:
        attrs = prim["attributes"]
        pos = _accessor(gltf, blob, attrs["POSITION"]).astype(np.float64)
        nrm = _accessor(gltf, blob, attrs["NORMAL"]).astype(np.float64)
        uv = _accessor(gltf, blob, attrs["TEXCOORD_0"]).astype(np.float64)
        if "skin" in node:
            skin = gltf["skins"][node["skin"]]
            inverse_bind = _accessor(gltf, blob, skin["inverseBindMatrices"]).astype(np.float64)
            inverse_bind = inverse_bind.reshape(-1, 4, 4).transpose(0, 2, 1)
            joint_world = np.stack([world[j] for j in skin["joints"]])
            weights = _accessor(gltf, blob, attrs["WEIGHTS_0"]).astype(np.float64)
            weights /= np.maximum(weights.sum(axis=1, keepdims=True), 1e-12)
            joints = _accessor(gltf, blob, attrs["JOINTS_0"]).astype(np.int64)
            pos, nrm = skin_rest(pos, nrm, joints, weights, joint_world, inverse_bind)
        else:
            m = world[node_index]
            pos = pos @ m[:3, :3].T + m[:3, 3]
            nrm = nrm @ np.linalg.inv(m[:3, :3])
            nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
        tris = _accessor(gltf, blob, prim["indices"]).astype(np.int64).reshape(-1, 3) + base
        base += len(pos)
        parts.append((pos, nrm, uv, tris))
    return Mesh(*(np.concatenate([p[i] for p in parts]) for i in range(4)))


def smooth_normals(positions: np.ndarray, normals: np.ndarray, radius: float) -> np.ndarray:
    """Each vertex normal averaged with the normals of the vertices within `radius` that face the
    same side, so pieces of a mesh that meet at a border agree on which way the border faces."""
    if radius <= 0.0:
        return normals
    cells = np.floor(positions / radius).astype(np.int64)
    cells -= cells.min(axis=0) - 1
    dims = cells.max(axis=0) + 2

    def key(c: np.ndarray) -> np.ndarray:
        return (c[:, 0] * dims[1] + c[:, 1]) * dims[2] + c[:, 2]

    keys = key(cells)
    order = np.argsort(keys, kind="stable")
    ordered = keys[order]
    total = np.zeros_like(normals)
    count = len(positions)
    for offset in np.stack(np.meshgrid(*[[-1, 0, 1]] * 3, indexing="ij"), axis=-1).reshape(-1, 3):
        near = key(cells + offset)
        first = np.searchsorted(ordered, near, side="left")
        sizes = np.searchsorted(ordered, near, side="right") - first
        src = np.repeat(np.arange(count), sizes)
        dst = order[np.repeat(first, sizes) + np.arange(sizes.sum()) - np.repeat(np.cumsum(sizes) - sizes, sizes)]
        gap = np.linalg.norm(positions[src] - positions[dst], axis=1)
        keep = (gap <= radius) & (np.einsum("ij,ij->i", normals[src], normals[dst]) > 0.0)
        np.add.at(total, src[keep], normals[dst[keep]] * (1.0 - gap[keep] / radius)[:, None])
    return total / np.maximum(np.linalg.norm(total, axis=1, keepdims=True), 1e-12)


# --- Raster ----------------------------------------------------------------------------------

def rasterize(xy: np.ndarray, tris: np.ndarray, size: int, depth: np.ndarray | None = None
              ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Triangle index (-1 where empty), barycentric weights and depth per pixel of a square image.
    With `depth` (per vertex, larger is nearer) the nearest triangle wins each pixel."""
    tri_id = np.full((size, size), -1, np.int32)
    bary = np.zeros((size, size, 3), np.float32)
    zbuf = np.full((size, size), -np.inf, np.float32)
    p = xy[tris]
    d = depth[tris] if depth is not None else np.zeros((len(tris), 3))
    area = (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1]) - (p[:, 1, 1] - p[:, 0, 1]) * (p[:, 2, 0] - p[:, 0, 0])
    lo = np.clip(np.floor(p.min(axis=1) - 0.5).astype(np.int64), 0, size - 1)
    hi = np.clip(np.ceil(p.max(axis=1) - 0.5).astype(np.int64), 0, size - 1)
    for t in np.nonzero(np.abs(area) > 1e-12)[0]:
        x0, y0 = lo[t]
        x1, y1 = hi[t]
        gx = np.arange(x0, x1 + 1)[None, :] + 0.5
        gy = np.arange(y0, y1 + 1)[:, None] + 0.5
        (ax, ay), (bx, by), (cx, cy) = p[t]
        w0 = ((bx - gx) * (cy - gy) - (by - gy) * (cx - gx)) / area[t]
        w1 = ((cx - gx) * (ay - gy) - (cy - gy) * (ax - gx)) / area[t]
        w2 = 1.0 - w0 - w1
        z = w0 * d[t, 0] + w1 * d[t, 1] + w2 * d[t, 2]
        window = (slice(y0, y1 + 1), slice(x0, x1 + 1))
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if depth is not None:
            inside &= z > zbuf[window]
        if not inside.any():
            continue
        tri_id[window][inside] = t
        zbuf[window][inside] = z[inside]
        bary[window][inside] = np.stack([w0, w1, w2], axis=-1)[inside]
    return tri_id, bary, zbuf


def interpolate(values: np.ndarray, tris: np.ndarray, tri_id: np.ndarray, bary: np.ndarray) -> np.ndarray:
    """Per-vertex values at the pixels listed by `tri_id` and `bary` (both already flattened to hits)."""
    return np.einsum("nk,nkc->nc", bary, values[tris[tri_id]])


def silhouette(xy: np.ndarray, tris: np.ndarray, size: int) -> np.ndarray:
    img = Image.new("1", (size, size), 0)
    draw = ImageDraw.Draw(img)
    for tri in xy[tris]:
        draw.polygon([tuple(v) for v in tri], fill=1, outline=1)
    return np.asarray(img, bool)


def sample(image: np.ndarray, xy: np.ndarray) -> np.ndarray:
    """Bilinear sample of an (H, W[, C]) image at pixel coordinates, clamped at the border."""
    h, w = image.shape[:2]
    x = np.clip(xy[:, 0] - 0.5, 0.0, w - 1.0)
    y = np.clip(xy[:, 1] - 0.5, 0.0, h - 1.0)
    x0 = np.minimum(x.astype(np.int64), w - 2) if w > 1 else np.zeros(len(x), np.int64)
    y0 = np.minimum(y.astype(np.int64), h - 2) if h > 1 else np.zeros(len(y), np.int64)
    fx, fy = x - x0, y - y0
    if image.ndim == 3:
        fx, fy = fx[:, None], fy[:, None]
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    top = image[y0, x0] * (1 - fx) + image[y0, x1] * fx
    bottom = image[y1, x0] * (1 - fx) + image[y1, x1] * fx
    return top * (1 - fy) + bottom * fy


def render_unlit(mesh: Mesh, camera: Camera, texture: np.ndarray, size: int,
                 background: tuple[int, int, int] = (255, 255, 255)) -> np.ndarray:
    """The mesh drawn with `texture` and no lighting, as the camera sees it."""
    xy, depth = camera.project(mesh.positions, size)
    tri_id, bary, _ = rasterize(xy, mesh.tris, size, depth)
    hit = tri_id >= 0
    uv = interpolate(mesh.uvs, mesh.tris, tri_id[hit], bary[hit])
    out = np.empty((size, size, 3), np.float64)
    out[:] = background
    out[hit] = sample(texture.astype(np.float64), uv * np.array([texture.shape[1], texture.shape[0]]))
    return out


# --- Register --------------------------------------------------------------------------------

def reference_mask(image: np.ndarray) -> np.ndarray:
    """Figure pixels of a view on a white ground: any channel below 235 (the sheet's measure)."""
    return (image[..., :3] < SILHOUETTE_BELOW).any(axis=-1)


def iou(a: np.ndarray, b: np.ndarray) -> float:
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def fit_camera(mesh: Mesh, target: np.ndarray, yaw: float) -> tuple[Camera, float]:
    """The orthographic camera near `yaw` whose silhouette of the mesh best overlaps `target`.

    Starts from the two bounding boxes, then walks scale, position and small turns of the camera
    by pattern search on silhouette IoU.
    """
    size = target.shape[0]
    ys, xs = np.nonzero(target)
    start = Camera(yaw, 0.0, 0.0, 1.0, 0.0, 0.0, size)
    xy, _ = start.project(mesh.positions, size)
    span = xy.max(axis=0) - xy.min(axis=0)
    scale = float(np.sqrt((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1) / (span[0] * span[1])))
    mid = (xy.max(axis=0) + xy.min(axis=0)) * 0.5 * scale
    camera = replace(start, scale=scale, cx=float((xs.max() + xs.min() + 1) * 0.5 - mid[0]),
                     cy=float((ys.max() + ys.min() + 1) * 0.5 - mid[1]))

    def score(cam: Camera) -> float:
        return iou(silhouette(cam.project(mesh.positions, size)[0], mesh.tris, size), target)

    steps = {"scale": scale * 0.02, "cx": size * 0.01, "cy": size * 0.01, "yaw": 3.0, "pitch": 2.0, "roll": 1.0}
    best = score(camera)
    for _ in range(9):
        moved = True
        while moved:
            moved = False
            for name, step in steps.items():
                for sign in (1.0, -1.0):
                    trial = replace(camera, **{name: getattr(camera, name) + sign * step})
                    value = score(trial)
                    if value > best + 1e-6:
                        camera, best, moved = trial, value, True
        steps = {name: step * 0.5 for name, step in steps.items()}
    return camera, best


# --- Print -----------------------------------------------------------------------------------

def feather(valid: np.ndarray, radius: float) -> np.ndarray:
    """Confidence in 0..1 that falls to zero at the edge of `valid` and reaches one about
    `radius` pixels inside it."""
    blurred = np.asarray(Image.fromarray((valid * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius / 2.0)), np.float64) / 255.0
    return np.clip((blurred - 0.5) * 2.0, 0.0, 1.0) * valid


def grow(mask: np.ndarray, radius: float) -> np.ndarray:
    """`mask` widened by `radius` pixels."""
    reach = int(round(radius))
    if reach <= 0:
        return mask
    return np.asarray(Image.fromarray(mask).filter(ImageFilter.MaxFilter(2 * reach + 1)), bool)


def close_pinholes(zbuf: np.ndarray, reach: int) -> np.ndarray:
    """The depth image with gaps up to twice `reach` pixels wide filled from their nearer sides,
    so a hairline crack between two pieces of a mesh does not read as an occluder's edge."""
    if reach <= 0:
        return zbuf
    size = 2 * reach + 1
    floor = float(zbuf[np.isfinite(zbuf)].min()) - 1.0 if np.isfinite(zbuf).any() else 0.0
    img = Image.fromarray(np.where(np.isfinite(zbuf), zbuf, floor).astype(np.float32), mode="F")
    closed = np.asarray(img.filter(ImageFilter.MaxFilter(size)).filter(ImageFilter.MinFilter(size)), np.float32)
    return np.where(closed > floor + 0.5, closed, -np.inf).astype(np.float32)


def depth_edges(zbuf: np.ndarray, hit: np.ndarray, jump: float) -> np.ndarray:
    """Pixels where the depth steps by more than `jump` to a neighbour: the edges of occluders."""
    filled = np.where(hit, zbuf, np.nan)
    edge = np.zeros(zbuf.shape, bool)
    for axis in (0, 1):
        step = np.abs(np.diff(filled, axis=axis)) > jump
        near = [slice(None)] * 2
        far = [slice(None)] * 2
        near[axis], far[axis] = slice(0, -1), slice(1, None)
        edge[tuple(near)] |= step
        edge[tuple(far)] |= step
    return edge


def tone_curves(source: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Per-channel 256-entry curves that carry the colour distribution of `source` onto `target`
    (two lists of the same texels, painted two ways)."""
    curves = np.empty((3, 256))
    quantiles = np.linspace(0.0, 1.0, 257)
    for c in range(3):
        src = np.quantile(source[:, c], quantiles)
        dst = np.quantile(target[:, c], quantiles)
        src = np.maximum.accumulate(src + np.arange(257) * 1e-6)
        curves[c] = np.interp(np.arange(256), src, dst)
    return curves


def apply_curves(image: np.ndarray, curves: np.ndarray) -> np.ndarray:
    index = np.clip(np.rint(image), 0, 255).astype(np.int64)
    return np.stack([curves[c][index[..., c]] for c in range(3)], axis=-1)


def pad_islands(image: np.ndarray, filled: np.ndarray, texels: int) -> np.ndarray:
    """Spreads the colours of `filled` texels `texels` steps into their unfilled neighbours."""
    image, filled = image.copy(), filled.copy()
    for _ in range(texels):
        total = np.zeros_like(image)
        count = np.zeros(filled.shape, np.float64)
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            shifted = np.roll(filled, (dy, dx), axis=(0, 1))
            if dy:
                shifted[0 if dy > 0 else -1, :] = False
            if dx:
                shifted[:, 0 if dx > 0 else -1] = False
            total += np.roll(image, (dy, dx), axis=(0, 1)) * shifted[..., None]
            count += shifted
        grow = ~filled & (count > 0)
        image[grow] = total[grow] / count[grow][:, None]
        filled |= grow
    return image


@dataclass(frozen=True)
class Print:
    albedo: np.ndarray
    coverage: np.ndarray
    shares: dict[str, float]


def bake(mesh: Mesh, views: list[tuple[str, Camera, np.ndarray]], fallback: np.ndarray, opts: Options = Options()) -> Print:
    """The printed albedo at the fallback's size, the map of which view painted each texel, and
    each view's share of the mesh's texels."""
    size = fallback.shape[0]
    tri_id, bary, _ = rasterize(mesh.uvs * size, mesh.tris, size)
    texel = tri_id >= 0
    ids, weights3 = tri_id[texel], bary[texel].astype(np.float64)
    points = interpolate(mesh.positions, mesh.tris, ids, weights3)
    facing_normals = smooth_normals(mesh.positions, mesh.normals, opts.normal_radius)
    normals = interpolate(facing_normals, mesh.tris, ids, weights3)
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)

    count = len(points)
    paint = np.zeros((count, 3))
    weight_sum = np.zeros(count)
    alpha = np.zeros(count)
    best_weight = np.zeros(count)
    winner = np.full(count, -1, np.int64)
    tint = np.zeros((count, 3))

    for index, (name, camera, image) in enumerate(views):
        dsize = opts.depth_size
        xy, depth = camera.project(mesh.positions, dsize)
        zbuf = close_pinholes(rasterize(xy, mesh.tris, dsize, depth)[2], opts.pinhole_px)
        hit = np.isfinite(zbuf)
        figure = np.asarray(Image.fromarray(reference_mask(image)).resize((dsize, dsize), Image.Resampling.NEAREST), bool)
        per_canvas_px = dsize / camera.canvas
        occluders = grow(depth_edges(zbuf, hit, opts.depth_edge), opts.occluder_px * per_canvas_px)
        confidence = feather(hit & figure & ~occluders, opts.feather_px * per_canvas_px)

        txy, tdepth = camera.project(points, dsize)
        cosine = normals @ camera.axes()[2]
        col = np.clip(txy[:, 0].astype(np.int64), 0, dsize - 1)
        row = np.clip(txy[:, 1].astype(np.int64), 0, dsize - 1)
        tolerance = opts.depth_tol / np.clip(cosine, 0.2, 1.0)
        seen = (tdepth >= zbuf[row, col] - tolerance) & (cosine > opts.cos_min)
        facing = np.clip((cosine - opts.cos_min) / opts.cos_fade, 0.0, 1.0)
        reach = sample(confidence, txy) * facing * seen
        weight = reach * np.clip(cosine, 0.0, 1.0) ** opts.sharpness
        colour = sample(image[..., :3].astype(np.float64), txy * (image.shape[0] / dsize))

        paint += colour * weight[:, None]
        weight_sum += weight
        alpha = np.maximum(alpha, reach)
        tint += np.array(VIEW_COLOUR.get(name, (255, 255, 255)), np.float64) * weight[:, None]
        take = weight > best_weight
        winner[take] = index
        best_weight[take] = weight[take]

    printed = weight_sum > 1e-9
    paint[printed] /= weight_sum[printed, None]
    tint[printed] /= weight_sum[printed, None]
    alpha = np.where(printed, alpha, 0.0)

    base = fallback[..., :3].astype(np.float64)
    solid = alpha > 0.99
    if solid.sum() >= 256:
        base = apply_curves(base, tone_curves(base[texel][solid], paint[solid]))
    albedo = base.copy()
    albedo[texel] = paint * alpha[:, None] + base[texel] * (1.0 - alpha[:, None])
    albedo = pad_islands(albedo, texel, opts.pad_texels)

    coverage = np.zeros((size, size, 3))
    coverage[:] = EMPTY_COLOUR
    coverage[texel] = tint * alpha[:, None] + np.array(FALLBACK_COLOUR, np.float64) * (1.0 - alpha[:, None])

    shares = {name: float(((winner == i) & (alpha > 0.5)).sum() / count) for i, (name, _, _) in enumerate(views)}
    shares["fallback"] = float((alpha <= 0.5).sum() / count)
    return Print(np.clip(np.rint(albedo), 0, 255).astype(np.uint8), np.clip(np.rint(coverage), 0, 255).astype(np.uint8), shares)


def overlay(mesh: Mesh, camera: Camera, image: np.ndarray) -> np.ndarray:
    """The view with the mesh silhouette laid over it: mesh only in red, view only in blue."""
    size = image.shape[0]
    mine = silhouette(camera.project(mesh.positions, size)[0], mesh.tris, size)
    theirs = reference_mask(image)
    out = image[..., :3].astype(np.float64) * 0.55 + 255 * 0.45
    out[mine & ~theirs] = (220, 40, 40)
    out[theirs & ~mine] = (40, 80, 220)
    return out.astype(np.uint8)


# --- Self-tests ------------------------------------------------------------------------------

def _test_mesh() -> Mesh:
    """A lopsided ellipsoid, plus a small plate inside it that faces the front and that no view
    can see. The ellipsoid takes the left 80% of the UV square and the plate the right strip."""
    rings, segments = 24, 48
    lat = np.linspace(0.0, np.pi, rings + 1)
    lon = np.linspace(0.0, 2.0 * np.pi, segments + 1)
    radii = np.array([0.45, 1.0, 0.3])
    unit = np.stack([
        np.sin(lat)[:, None] * np.sin(lon)[None, :],
        np.cos(lat)[:, None] * np.ones_like(lon)[None, :],
        np.sin(lat)[:, None] * np.cos(lon)[None, :],
    ], axis=-1).reshape(-1, 3)
    positions = unit * radii + np.array([0.0, 1.0, 0.0])
    positions[:, 0] += 0.12 * (positions[:, 1] - 1.0) ** 2
    normals = unit / radii
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    uvs = np.stack([
        np.tile(lon / (2.0 * np.pi) * 0.8, rings + 1),
        np.repeat(lat / np.pi, segments + 1),
    ], axis=1)
    tris = []
    for r in range(rings):
        for s in range(segments):
            a = r * (segments + 1) + s
            b, c, d = a + 1, a + segments + 1, a + segments + 2
            tris += [[a, c, b], [b, c, d]]
    plate_p = np.array([[-0.1, 0.9, 0.0], [0.1, 0.9, 0.0], [0.1, 1.1, 0.0], [-0.1, 1.1, 0.0]])
    plate_n = np.tile([0.0, 0.0, 1.0], (4, 1))
    plate_uv = np.array([[0.85, 0.6], [0.95, 0.6], [0.95, 0.4], [0.85, 0.4]])
    base = len(positions)
    tris += [[base, base + 1, base + 2], [base, base + 2, base + 3]]
    return Mesh(np.concatenate([positions, plate_p]), np.concatenate([normals, plate_n]),
                np.concatenate([uvs, plate_uv]), np.array(tris, np.int64))


def _test_texture(size: int) -> np.ndarray:
    v, u = np.mgrid[0:size, 0:size] / size
    return np.stack([
        120 + 90 * np.sin(u / 0.8 * 2 * np.pi * 2),
        110 + 80 * np.cos(v * np.pi * 3),
        100 + 70 * np.sin((u / 0.8 + v) * 2 * np.pi),
    ], axis=-1)


def run_self_tests() -> None:
    base = np.full((8, 8, 3), 180, np.uint8)
    mk = base.copy()
    mk[2:4, 2:4] = (90, 20, 20)
    lay = layer_from_prints(mk, base)
    assert lay[3, 3, 3] == 255 and lay[6, 6, 3] == 0 and tuple(lay[3, 3, :3]) == (90, 20, 20)
    mesh = _test_mesh()

    tri_id, bary, _ = rasterize(np.array([[2.0, 2.0], [30.0, 2.0], [2.0, 30.0]]), np.array([[0, 1, 2]]), 32)
    assert tri_id[4, 4] == 0 and tri_id[28, 28] == -1, "rasterize: wrong pixels covered"
    assert abs(float(bary[4, 4].sum()) - 1.0) < 1e-5, "rasterize: barycentrics do not sum to one"
    near_far = rasterize(np.array([[0.0, 0.0], [16.0, 0.0], [0.0, 16.0]] * 2), np.array([[0, 1, 2], [3, 4, 5]]), 16,
                         np.array([1.0, 1.0, 1.0, 5.0, 5.0, 5.0]))
    assert near_far[0][2, 2] == 1, "rasterize: the nearer triangle must win"

    rest = skin_rest(np.array([[1.0, 0.0, 0.0]]), np.array([[0.0, 1.0, 0.0]]), np.array([[0, 1, 0, 0]]),
                     np.array([[0.5, 0.5, 0.0, 0.0]]),
                     np.stack([np.eye(4), np.array([[1.0, 0, 0, 2], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])]),
                     np.stack([np.eye(4), np.eye(4)]))
    assert np.allclose(rest[0], [[2.0, 0.0, 0.0]]) and np.allclose(rest[1], [[0.0, 1.0, 0.0]]), "skin_rest: wrong blend"

    border = smooth_normals(
        np.array([[0.0, 0.0, 0.0], [0.001, 0.0, 0.0], [0.0, 0.0, -0.005], [1.0, 0.0, 0.0]]),
        np.array([[0.6, 0.0, 0.8], [-0.6, 0.0, 0.8], [0.0, 0.0, -1.0], [1.0, 0.0, 0.0]]), 0.02)
    assert np.allclose(border[0], border[1], atol=0.05) and border[0][2] > 0.99, "smooth_normals: border vertices must agree"
    assert np.allclose(border[2], [0.0, 0.0, -1.0]) and np.allclose(border[3], [1.0, 0.0, 0.0]), \
        "smooth_normals: the far side of a thin part and a distant vertex must keep their normals"

    left = Camera(90.0, 0.0, 0.0, 100.0, 128.0, 228.0, 256)
    xy, depth = left.project(np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0]]), 256)
    assert xy[0, 0] < 128.0 and depth[1] > depth[0], "camera: the left view must face the model to image left"

    canvas = 256
    texture = _test_texture(512)
    truth = {name: Camera(yaw, 0.0, 0.0, 104.0, 131.0 + 3.0 * i, 236.0 - 2.0 * i, canvas) for i, (name, yaw) in enumerate(VIEW_YAW.items())}
    views = []
    for name, camera in truth.items():
        image = render_unlit(mesh, camera, texture, canvas)
        fitted, score = fit_camera(mesh, reference_mask(image), VIEW_YAW[name])
        assert score > 0.985, f"fit {name}: IoU {score:.4f}"
        assert abs(fitted.scale - camera.scale) < 1.5 and abs(fitted.cx - camera.cx) < 1.5 and abs(fitted.cy - camera.cy) < 1.5, \
            f"fit {name}: camera {fitted} is not {camera}"
        views.append((name, fitted, image))

    opts = Options(depth_size=512, pad_texels=2)
    result = bake(mesh, views, texture * 0.5, opts)

    size = 512
    uv_id, uv_bary, _ = rasterize(mesh.uvs * size, mesh.tris, size)
    texel = uv_id >= 0
    normals = interpolate(mesh.normals, mesh.tris, uv_id[texel], uv_bary[texel].astype(np.float64))
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    got = result.albedo[texel].astype(np.float64)
    want = texture[texel]
    plate = uv_id[texel] >= len(mesh.tris) - 2
    error = np.abs(got - want).mean(axis=1)

    facing_side = (np.abs(normals[:, 1]) < 0.5) & ~plate
    assert np.median(error[facing_side]) < 6.0, f"bake: median error {np.median(error[facing_side]):.2f} on texels a view faces"
    assert np.quantile(error[facing_side], 0.95) < 30.0, f"bake: 95th percentile error {np.quantile(error[facing_side], 0.95):.2f}"
    assert error[plate].max() < 6.0, "bake: a hidden surface took paint, or its fallback was not tone-matched to the print"

    coverage = result.coverage[texel].astype(np.float64)
    cap = (normals[:, 1] > 0.985) & ~plate
    assert cap.any() and np.abs(coverage[cap] - np.array(FALLBACK_COLOUR)).max() < 2.0, "coverage: texels facing straight up must be marked fallback"
    for name, axis in (("front", [0.0, 0.0, 1.0]), ("left", [1.0, 0.0, 0.0]), ("back", [0.0, 0.0, -1.0]), ("right", [-1.0, 0.0, 0.0])):
        pick = (normals @ np.array(axis) > 0.95) & ~plate
        assert pick.any() and np.abs(coverage[pick] - np.array(VIEW_COLOUR[name])).max() < 12.0, f"coverage: {name} texels are not marked {name}"
    assert np.abs(coverage[plate] - np.array(FALLBACK_COLOUR)).max() < 2.0, "coverage: the hidden plate must be marked fallback"
    assert abs(sum(result.shares.values()) - 1.0) < 1e-9 and result.shares["fallback"] > 0.0, "shares must add to one"

    dark = np.random.default_rng(7).uniform(20.0, 120.0, (4000, 3))
    curves = tone_curves(dark, dark * 1.5 + 10.0)
    assert np.abs(apply_curves(np.array([[60.0, 60.0, 60.0]]), curves) - 100.0).max() < 3.0, "tone_curves: wrong mapping"

    valid = np.zeros((64, 64), bool)
    valid[16:48, 16:48] = True
    soft = feather(valid, 6.0)
    assert soft[32, 32] > 0.99 and soft[16, 32] < 0.2 and soft[10, 32] == 0.0, "feather: wrong falloff"
    step = np.zeros((8, 8), np.float32)
    step[:, 4:] = 1.0
    edges = depth_edges(step, np.ones((8, 8), bool), 0.5)
    assert edges[:, 3:5].all() and not edges[:, :3].any() and not edges[:, 5:].any(), "depth_edges: wrong pixels"
    cracked = np.full((16, 16), 3.0, np.float32)
    cracked[:, 7:9] = -np.inf
    cracked[:, 12:] = -np.inf
    closed = close_pinholes(cracked, 2)
    assert (closed[:, :12] == 3.0).all() and np.isinf(closed[:, 13:]).all(), "close_pinholes: must fill the crack and keep the open edge"
    wide = grow(edges, 1.0)
    assert wide[:, 2:6].all() and not wide[:, :2].any() and not wide[:, 6:].any(), "grow: wrong reach"

    grown = pad_islands(np.where(valid[..., None], 200.0, 0.0), valid, 2)
    assert grown[14, 32, 0] == 200.0 and grown[13, 32, 0] == 0.0, "pad_islands: wrong reach"

    print("print_albedo.py self-tests PASS")


def layer_from_prints(marked: np.ndarray, clean: np.ndarray, lo: float = 0.10, hi: float = 0.25) -> np.ndarray:
    """RGBA overlay layer in UV space: the marked print's colour where it differs from the clean print.
    Both prints come from the same cameras over the same body, so only the painted marks differ."""
    diff = np.abs(marked.astype(np.float32) - clean.astype(np.float32)).max(axis=2) / 255.0
    t = np.clip((diff - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    alpha = t * t * (3.0 - 2.0 * t)
    return np.dstack([marked, (alpha * 255.0 + 0.5).astype(np.uint8)])


# --- Command line ----------------------------------------------------------------------------

def load_rgb(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--glb", type=Path)
    parser.add_argument("--views", type=Path, help="folder holding front.png, left.png, back.png, right.png")
    parser.add_argument("--fallback", type=Path, help="the albedo unseen texels keep")
    parser.add_argument("--out", type=Path, help="the printed albedo")
    parser.add_argument("--record", type=Path, help="folder for the coverage map, the overlays and print.json")
    parser.add_argument("--clean-views", type=Path,
                        help="the same views without the marks: also write --layer-out, an RGBA runtime overlay layer")
    parser.add_argument("--layer-out", type=Path, help="RGBA layer (marks only) for --clean-views")
    for name, value in asdict(Options()).items():
        parser.add_argument(f"--{name.replace('_', '-')}", type=type(value), default=value)
    args = parser.parse_args()
    if args.test:
        run_self_tests()
        return 0
    if not (args.glb and args.views and args.fallback and args.out and args.record):
        parser.print_help()
        return 2

    opts = Options(**{name: getattr(args, name) for name in asdict(Options())})
    mesh = read_glb(args.glb)
    args.record.mkdir(parents=True, exist_ok=True)
    views, fits = [], {}
    for name, yaw in VIEW_YAW.items():
        image = load_rgb(args.views / f"{name}.png")
        camera, score = fit_camera(mesh, reference_mask(image), yaw)
        print(f"FIT {name}: silhouette IoU {score:.4f}  {camera}")
        Image.fromarray(overlay(mesh, camera, image)).save(args.record / f"fit_{name}.png")
        views.append((name, camera, image))
        fits[name] = {"iou": round(score, 4), "camera": asdict(camera)}

    result = bake(mesh, views, load_rgb(args.fallback), opts)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(result.albedo).save(args.out)
    Image.fromarray(result.coverage).save(args.record / "coverage.png")
    record = {
        "glb": str(args.glb), "views": str(args.views), "fallback": str(args.fallback), "out": str(args.out),
        "options": asdict(opts), "fits": fits, "texel_shares": {k: round(v, 4) for k, v in result.shares.items()},
        "coverage_key": {**{k: list(v) for k, v in VIEW_COLOUR.items()}, "fallback": list(FALLBACK_COLOUR)},
    }
    (args.record / "print.json").write_text(json.dumps(record, indent=2) + "\n")
    print("SHARES " + "  ".join(f"{k} {v:.3f}" for k, v in result.shares.items()))
    print(f"PRINT {args.out}")
    if args.clean_views and args.layer_out:
        clean_views = [(name, camera, load_rgb(args.clean_views / f"{name}.png")) for name, camera, _ in views]
        clean = bake(mesh, clean_views, load_rgb(args.fallback), opts)
        layer = layer_from_prints(result.albedo, clean.albedo)
        args.layer_out.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(layer, "RGBA").save(args.layer_out)
        print(f"LAYER {args.layer_out} coverage {float((layer[..., 3] > 128).mean()):.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
