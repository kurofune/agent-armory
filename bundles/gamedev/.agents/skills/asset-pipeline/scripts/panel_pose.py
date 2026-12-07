#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "scipy"]
# ///
"""Pose-driven garment panels: solve, offline, how each panel of a hanging garment must move so it stays clear of
the limb under it, for every way that limb can point, and write the answers as a table the engine blends at run
time (a skirt panel that rides up over a raised leg, a cape panel carried back by an arm, instead of being cut by
it).

A panel garment (`wearable_fit.py`, chain kind "panels") hangs from columns of bones under one parent bone. The
top bones of a panel's columns are "driven" together, as one stiff piece: a limb next to the panel (the driver)
decides where they sit. Everything about the driver is data: its bone, the `reference` bone its pose is measured
against (one of its ancestors, its parent unless named: a leg against the pelvis, an arm against the chest
rather than the collarbone), and `forward`, the world direction that splits its swing into two angles. The
driver's pose is read as its swing: the way its bone points in the reference's frame, measured from the rest
direction as degrees toward `forward` (x) and degrees away from the reference's vertical axis (y). Twist about
the bone is ignored. The table samples swings on a polar grid: `directions` (degrees round the rest direction,
0 toward forward, 90 outward) by `reach` (degrees from rest, starting at 0). A hinge joint (an elbow, a knee)
has one direction: list just that one, and the table is keyed by its bend alone.

Along each direction, from rest outward, the tool
  1. poses the body with the driver swung there (everything below it follows rigidly) and skins it;
  2. adds the posed body to the solid the limb has swept through since rest, kept as grid cells: a winding
     number per cell from one ray per cell column (skin that passes through itself still reads as inside), then
     a distance transform. Measuring against the swept solid keeps a panel on the side of the limb it started
     on: without it the least motion at a high raise is to hang under the limb, through it;
  3. finds each panel's least motion, a swing about its hinge (the line through its top bones' heads) and, where
     the limb swallows the hinge itself, a lift of the hinge outward and up, that brings the vertices the panel
     carries (the first `span` bones of each column, moved stiffly) back to their rest clearance (capped at
     `clearance`), or as near as any motion gets (`slack`).
A panel hangs: its hinge is level, and "outward" is the level direction from its parent bone to the hinge. A
garment that does not hang from its top edge (a sleeve along an arm) needs a hinge named some other way.

The table (schema `panel_pose.v1`) holds, per driver: its bone and reference, the bone-local `axis` that points
along it, the rest direction and the two swing axes in the reference's frame, the grid, the driven bones and, per
grid point and bone, a rotation vector (radians, in the bone's own rest frame, applied after its rest rotation)
and an offset of its head (metres, in its parent's frame). Run time: the driver's rotation relative to the
reference is the product of the local rotations from just below the reference down to the driver; swing =
`swing_of(that rotation * axis)`; then blend the four surrounding grid points.

Recipe (JSON, paths relative to the recipe's "root", default the working directory):
  {"schema": "panel_pose.recipe.v1", "body": "body.glb", "part": "cape.glb", "out": "cape.pose.json",
   "clearance": 0.012, "cell": 0.008, "span": 3, "max_deg": 130, "step_deg": 2, "max_lift": 0.2,
   "step_lift": 0.02, "deg_per_m": 600, "slack": 0.01, "sweep_deg": 7.5,
   "drivers": [{"bone": "UpperArm.L", "reference": "Chest", "forward": [0, 0, 1],
                "directions": [-150, ..., 180], "reach": [0, 15, ...],
                "panels": [["acc_cape_3_0", "acc_cape_4_0"], ["acc_cape_5_0", "acc_cape_6_0"]]}]}
Coordinates are glTF's (Y up). Both GLBs carry the same skeleton; the part's adds the panel bones. A bone is
named as the GLB names it, or as an engine respells it with "_" for ":" and "/".

  uv run panel_pose.py --test
  uv run panel_pose.py solve <recipe.json> [--report] [--jobs N]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True

_COMP = {5120: ("i1", 127.0), 5121: ("u1", 255.0), 5122: ("i2", 32767.0), 5123: ("u2", 65535.0), 5125: ("u4", 1.0),
         5126: ("f4", 1.0)}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
RAY_JITTER = 0.137


# --- Skeleton and skin -------------------------------------------------------------------------------

class Rig:
    """A skeleton: per node its name, parent and rest local matrix, and a skin (joint nodes and inverse binds)."""

    def __init__(self, names: list[str], parents: list[int], local: np.ndarray, joints: list[int], ibm: np.ndarray):
        self.names, self.parents, self.local = names, parents, np.asarray(local, dtype=np.float64)
        self.joints, self.ibm = np.asarray(joints, dtype=int), np.asarray(ibm, dtype=np.float64)
        self.index = {n: i for i, n in enumerate(names)}
        for i, n in enumerate(names):
            self.index.setdefault(n.replace(":", "_").replace("/", "_"), i)
        self.children: list[list[int]] = [[] for _ in names]
        for i, p in enumerate(parents):
            if p >= 0:
                self.children[p].append(i)
        self.order: list[int] = []
        stack = [i for i, p in enumerate(parents) if p < 0][::-1]
        while stack:
            i = stack.pop()
            self.order.append(i)
            stack.extend(self.children[i][::-1])
        self.joint_of = {int(n): k for k, n in enumerate(self.joints)}

    def globals(self, override: dict[int, np.ndarray] | None = None) -> np.ndarray:
        """Every node's global matrix, with some nodes' local matrices replaced."""
        g = np.empty_like(self.local)
        for i in self.order:
            loc = override[i] if override and i in override else self.local[i]
            g[i] = loc if self.parents[i] < 0 else g[self.parents[i]] @ loc
        return g

    def skin_mats(self, g: np.ndarray) -> np.ndarray:
        return g[self.joints] @ self.ibm

    def chain(self, node: int) -> list[int]:
        """`node` and the bones below it while each has one child."""
        out = [node]
        while len(self.children[out[-1]]) == 1:
            out.append(self.children[out[-1]][0])
        return out

    def subtree(self, node: int) -> list[int]:
        out, stack = [], [node]
        while stack:
            i = stack.pop()
            out.append(i)
            stack.extend(self.children[i])
        return out


@dataclass
class Skin:
    """A skinned mesh: rest positions, per vertex up to `k` joints (skin indices) and weights, and triangles."""

    pos: np.ndarray
    joints: np.ndarray
    weights: np.ndarray
    tris: np.ndarray

    def posed(self, mats: np.ndarray, rows: np.ndarray | None = None) -> np.ndarray:
        pos = self.pos if rows is None else self.pos[rows]
        joints = self.joints if rows is None else self.joints[rows]
        weights = self.weights if rows is None else self.weights[rows]
        m = mats[joints]
        moved = np.einsum("nkij,nj->nki", m[:, :, :3, :3], pos) + m[:, :, :3, 3]
        return np.einsum("nk,nki->ni", weights, moved)


def _accessor(j: dict, binary: bytes, idx: int) -> np.ndarray:
    a = j["accessors"][idx]
    bv = j["bufferViews"][a["bufferView"]]
    code, scale = _COMP[a["componentType"]]
    n = _NCOMP[a["type"]]
    dt = np.dtype("<" + code)
    stride = bv.get("byteStride", dt.itemsize * n)
    base = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    if stride == dt.itemsize * n:
        arr = np.frombuffer(binary, dt, a["count"] * n, base).reshape(a["count"], n)
    else:
        arr = np.array([np.frombuffer(binary, dt, n, base + i * stride) for i in range(a["count"])])
    out = arr.astype(np.float64)
    return out / scale if a.get("normalized") else out


def _node_local(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
    m = np.eye(4)
    m[:3, :3] = quat_matrix(np.array(node.get("rotation", [0.0, 0.0, 0.0, 1.0]))) * np.array(node.get("scale", [1.0, 1.0, 1.0]))
    m[:3, 3] = node.get("translation", [0.0, 0.0, 0.0])
    return m


def load_glb(path: Path) -> tuple[Rig, Skin]:
    """The first skin of a GLB and every primitive skinned to it, as one mesh."""
    b = Path(path).read_bytes()
    jlen = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20 : 20 + jlen])
    off = 20 + jlen
    binary = b[off + 8 : off + 8 + struct.unpack("<I", b[off : off + 4])[0]]
    nodes = j["nodes"]
    parents = [-1] * len(nodes)
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            parents[c] = i
    skin = j["skins"][0]
    ibm = _accessor(j, binary, skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
    rig = Rig([n.get("name", f"node{i}") for i, n in enumerate(nodes)], parents,
              np.array([_node_local(n) for n in nodes]), skin["joints"], ibm)
    pos, joints, weights, tris = [], [], [], []
    base = 0
    for n in nodes:
        if n.get("skin") != 0 or "mesh" not in n:
            continue
        for prim in j["meshes"][n["mesh"]]["primitives"]:
            at = prim["attributes"]
            p = _accessor(j, binary, at["POSITION"])
            pos.append(p)
            joints.append(_accessor(j, binary, at["JOINTS_0"]).astype(int))
            w = _accessor(j, binary, at["WEIGHTS_0"])
            weights.append(w / np.maximum(w.sum(1, keepdims=True), 1e-12))
            idx = _accessor(j, binary, prim["indices"]).astype(int).reshape(-1, 3) if "indices" in prim \
                else np.arange(len(p)).reshape(-1, 3)
            tris.append(idx + base)
            base += len(p)
    if not pos:
        raise ValueError(f"{path}: no mesh skinned to its first skin")
    return rig, Skin(np.concatenate(pos), np.concatenate(joints), np.concatenate(weights), np.concatenate(tris))


# --- Rotations ---------------------------------------------------------------------------------------

def quat_matrix(q: np.ndarray) -> np.ndarray:
    x, y, z, w = q / np.linalg.norm(q)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def rotvec_matrix(v: np.ndarray) -> np.ndarray:
    """Rotation by |v| radians about v."""
    angle = float(np.linalg.norm(v))
    if angle < 1e-12:
        return np.eye(3)
    k = np.asarray(v, dtype=np.float64) / angle
    kx = np.array([[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]])
    return np.eye(3) + math.sin(angle) * kx + (1.0 - math.cos(angle)) * (kx @ kx)


def _unit(v: np.ndarray) -> np.ndarray:
    return np.asarray(v, dtype=np.float64) / max(float(np.linalg.norm(v)), 1e-12)


def swing_frame(rest_dir: np.ndarray, forward: np.ndarray, outward: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The rest direction and the two axes a swing is measured along, all unit and at right angles: `ex` leans
    from the rest direction toward `forward`, `ey` toward `outward`."""
    r = _unit(rest_dir)
    ex = _unit(forward - r * float(forward @ r))
    ey = np.cross(r, ex)
    if float(ey @ outward) < 0.0:
        ey = -ey
    return r, ex, ey


def swing_of(direction: np.ndarray, frame: tuple[np.ndarray, np.ndarray, np.ndarray]) -> np.ndarray:
    """Where a bone points, as degrees swung from rest toward `ex` and toward `ey` (the angle between rest and
    `direction`, split along the way it leans)."""
    r, ex, ey = frame
    d = _unit(direction)
    side = d - r * float(d @ r)
    lean = float(np.linalg.norm(side))
    if lean < 1e-9:
        return np.zeros(2)
    angle = math.degrees(math.atan2(lean, float(d @ r)))
    return angle * np.array([float(side @ ex), float(side @ ey)]) / lean


def swing_rotation(swing_deg: np.ndarray, frame: tuple[np.ndarray, np.ndarray, np.ndarray]) -> np.ndarray:
    """The least rotation (no twist) that takes the rest direction to the one `swing_deg` names."""
    r, ex, ey = frame
    angle = math.radians(float(np.hypot(swing_deg[0], swing_deg[1])))
    if angle < 1e-12:
        return np.eye(3)
    lean = (swing_deg[0] * ex + swing_deg[1] * ey) / math.degrees(angle)
    return rotvec_matrix(np.cross(r, lean) * angle)


# --- Signed distance to a posed skin -----------------------------------------------------------------

def winding_grid(verts: np.ndarray, tris: np.ndarray, origin: np.ndarray, shape: tuple[int, int, int], cell: float
                 ) -> np.ndarray:
    """Winding number of a closed triangle mesh at every cell centre of a grid (`origin` its low corner): one ray
    up +Y per cell column, each crossing counted with the side it leaves by, so a cell inside two overlapping
    parts of the skin reads 2, not 0."""
    nx, ny, nz = shape
    g = (verts[tris] - origin) / cell - 0.5 - RAY_JITTER
    x, y, z = g[:, :, 0], g[:, :, 1], g[:, :, 2]
    up = (z[:, 1] - z[:, 0]) * (x[:, 2] - x[:, 0]) - (x[:, 1] - x[:, 0]) * (z[:, 2] - z[:, 0])
    i0 = np.maximum(np.ceil(x.min(1)), 0).astype(int)
    i1 = np.minimum(np.floor(x.max(1)), nx - 1).astype(int)
    k0 = np.maximum(np.ceil(z.min(1)), 0).astype(int)
    k1 = np.minimum(np.floor(z.max(1)), nz - 1).astype(int)
    keep = (np.abs(up) > 1e-12) & (i1 >= i0) & (k1 >= k0)
    x, y, z, up, i0, i1, k0, k1 = x[keep], y[keep], z[keep], up[keep], i0[keep], i1[keep], k0[keep], k1[keep]
    events = np.zeros((nx, ny + 1, nz), dtype=np.int32)
    for di in range(int((i1 - i0).max()) + 1 if len(up) else 0):
        col = i1 - i0 >= di
        for dk in range(int((k1[col] - k0[col]).max()) + 1):
            sel = np.nonzero(col & (k1 - k0 >= dk))[0]
            px, pz = (i0[sel] + di).astype(np.float64), (k0[sel] + dk).astype(np.float64)
            xs, zs = x[sel], z[sel]
            b0 = ((zs[:, 1] - zs[:, 2]) * (px - xs[:, 2]) + (xs[:, 2] - xs[:, 1]) * (pz - zs[:, 2])) / -up[sel]
            b1 = ((zs[:, 2] - zs[:, 0]) * (px - xs[:, 2]) + (xs[:, 0] - xs[:, 2]) * (pz - zs[:, 2])) / -up[sel]
            b2 = 1.0 - b0 - b1
            hit = (b0 >= 0.0) & (b1 >= 0.0) & (b2 >= 0.0)
            height = b0[hit] * y[sel][hit, 0] + b1[hit] * y[sel][hit, 1] + b2[hit] * y[sel][hit, 2]
            above = np.clip(np.ceil(height), 0, ny).astype(int)
            np.add.at(events, ((i0[sel] + di)[hit], above, (k0[sel] + dk)[hit]), np.where(up[sel][hit] > 0.0, 1, -1))
    total = events.sum(1, keepdims=True)
    return (total - np.cumsum(events, axis=1))[:, :ny, :]


def inside_mask(verts: np.ndarray, tris: np.ndarray, origin: np.ndarray, shape: tuple[int, int, int], cell: float
                ) -> np.ndarray:
    """The grid cells whose centres lie inside a closed skin, whichever way its triangles wind."""
    winding = winding_grid(verts, tris, origin, shape, cell)
    return (winding if int(winding.sum()) >= 0 else -winding) > 0


def grid_shape(lo: np.ndarray, hi: np.ndarray, cell: float) -> tuple[int, int, int]:
    return tuple(int(n) for n in np.maximum(np.ceil((np.asarray(hi) - np.asarray(lo)) / cell), 2))


class DistanceGrid:
    """Signed distance to a solid given as the grid cells inside it (negative inside), read back between cells."""

    def __init__(self, inside: np.ndarray, origin: np.ndarray, cell: float):
        from scipy.ndimage import distance_transform_edt

        self.origin, self.cell = np.asarray(origin, dtype=np.float64), float(cell)
        out = distance_transform_edt(~inside) - 0.5
        self.sd = np.where(inside, -(distance_transform_edt(inside) - 0.5), out) * cell

    @classmethod
    def of_mesh(cls, verts: np.ndarray, tris: np.ndarray, lo: np.ndarray, hi: np.ndarray, cell: float) -> "DistanceGrid":
        return cls(inside_mask(verts, tris, np.asarray(lo, dtype=np.float64), grid_shape(lo, hi, cell), cell), lo, cell)

    def at(self, pts: np.ndarray) -> np.ndarray:
        from scipy.ndimage import map_coordinates

        return map_coordinates(self.sd, ((pts - self.origin) / self.cell - 0.5).T, order=1, mode="nearest")


# --- The solve ---------------------------------------------------------------------------------------

@dataclass
class Panel:
    """Bones that move as one stiff piece: their nodes, a sample of the vertices they carry, and, in world space
    at rest, the hinge point (the mean of their heads), the hinge axis (a positive swing about it carries the
    panel's hem away from the parent's vertical axis) and the way the hinge may lift (outward and up in equal
    parts)."""

    nodes: list[int]
    rows: np.ndarray
    hinge: np.ndarray
    axis: np.ndarray
    lift: np.ndarray


def panel_of_bones(rig: Rig, part: Skin, bones: list[str], span: int, max_rows: int, min_weight: float = 0.05) -> Panel:
    """The panel hung from `bones` (one per column) and a sample of the vertices that the first `span` bones of
    each column's chain carry."""
    nodes = [rig.index[b] for b in bones]
    rest = rig.globals()
    carried = [rig.joint_of[n] for node in nodes for n in rig.chain(node)[:span] if n in rig.joint_of]
    share = np.isin(part.joints, carried) * part.weights
    rows = np.nonzero(share.sum(1) >= min_weight)[0]
    if len(rows) > max_rows:
        rows = rows[np.linspace(0, len(rows) - 1, max_rows).astype(int)]
    hinge = np.mean([rest[n][:3, 3] for n in nodes], axis=0)
    parent = rest[rig.parents[nodes[0]]] if rig.parents[nodes[0]] >= 0 else np.eye(4)
    out = _unit(np.array([hinge[0] - parent[0, 3], 0.0, hinge[2] - parent[2, 3]]))
    up = np.array([0.0, 1.0, 0.0])
    return Panel(nodes, rows, hinge, np.cross(out, up), _unit(out + up))


def panel_motion(panel: Panel, swing_deg: float, lift_m: float) -> np.ndarray:
    """The world transform that swings a panel about its hinge and lifts the hinge."""
    m = np.eye(4)
    m[:3, :3] = rotvec_matrix(panel.axis * math.radians(swing_deg))
    m[:3, 3] = panel.hinge - m[:3, :3] @ panel.hinge + panel.lift * lift_m
    return m


def moved_locals(rig: Rig, rest: np.ndarray, panel: Panel, swing_deg: float, lift_m: float) -> dict[int, np.ndarray]:
    """Each panel bone's local matrix once the panel has moved (the bones' parent stays where it is at rest)."""
    motion = panel_motion(panel, swing_deg, lift_m)
    return {n: np.linalg.inv(rest[rig.parents[n]]) @ motion @ rest[n] for n in panel.nodes}


def bone_delta(rig: Rig, rest: np.ndarray, node: int, moved: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A moved local matrix as the table stores it: the rotation vector applied after the bone's rest rotation
    (in the bone's own frame) and the head's offset in its parent's frame."""
    basis = rig.local[node][:3, :3]
    basis = basis / np.linalg.norm(basis, axis=0, keepdims=True)
    turned = moved[:3, :3] / np.linalg.norm(moved[:3, :3], axis=0, keepdims=True)
    r = basis.T @ turned
    angle = math.acos(float(np.clip((np.trace(r) - 1.0) / 2.0, -1.0, 1.0)))
    axis = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]])
    rotvec = _unit(axis) * angle if float(np.linalg.norm(axis)) > 1e-9 else np.zeros(3)
    return rotvec, moved[:3, 3] - rig.local[node][:3, 3]


def depth_of(sd: np.ndarray, margin: np.ndarray) -> np.ndarray:
    """How far each vertex sits short of the clearance it is owed."""
    return np.maximum(margin - sd, 0.0)


def solve_pose(rig: Rig, part: Skin, panels: list[Panel], pose: dict[int, np.ndarray], grid: DistanceGrid,
               margin: list[np.ndarray], swings: np.ndarray, lifts: np.ndarray, slack: float, passes: int = 3,
               deg_per_m: float = 600.0) -> tuple[np.ndarray, np.ndarray, float]:
    """The least motion of each panel that clears the vertices it carries of `grid`: a swing (one of `swings`,
    degrees) about its hinge and a lift of the hinge (one of `lifts`, metres), panel by panel with the others held
    where they were last put, for up to `passes` rounds. A panel takes the smallest motion (a metre of lift
    counting as `deg_per_m` degrees) whose mean depth comes within `slack` of the most that panel can gain, so
    one stray vertex does not buy a large swing. Returns each panel's swing and lift, and the deepest vertex left
    (metres)."""
    swing, lift = np.zeros(len(panels)), np.zeros(len(panels))
    ss, ll = np.meshgrid(np.asarray(swings, dtype=np.float64), np.asarray(lifts, dtype=np.float64), indexing="ij")
    motion = ss + ll * deg_per_m
    rest = rig.globals()

    def depth(pi: int, s: float, lf: float) -> np.ndarray:
        override = dict(pose)
        for k, panel in enumerate(panels):
            a, b = (s, lf) if k == pi else (swing[k], lift[k])
            if a or b:
                override.update(moved_locals(rig, rest, panel, a, b))
        pts = part.posed(rig.skin_mats(rig.globals(override)), panels[pi].rows)
        return depth_of(grid.at(pts), margin[pi])

    for _ in range(passes):
        before = (swing.copy(), lift.copy())
        for pi, panel in enumerate(panels):
            if not len(panel.rows):
                continue
            mean = np.array([[float(depth(pi, s, lf).mean()) for lf in lifts] for s in swings])
            allowed = mean.min() + slack * (mean[0, 0] - mean.min()) + 1e-5
            pick = np.unravel_index(int(np.argmin(np.where(mean <= allowed, motion, np.inf))), motion.shape)
            swing[pi], lift[pi] = ss[pick], ll[pick]
        if np.array_equal(before[0], swing) and np.array_equal(before[1], lift):
            break
    worst = max((float(depth(pi, swing[pi], lift[pi]).max()) for pi, panel in enumerate(panels) if len(panel.rows)),
                default=0.0)
    return swing, lift, worst


def driver_frame(rig: Rig, bone: str, forward: np.ndarray, reference: str | None = None) -> dict:
    """A driver bone's swing frame in the frame of `reference` (one of its ancestors; its parent when none is
    named), the bone-local axis that points along it, and the rotation that takes the reference's frame to the
    driver's parent's."""
    node = rig.index[bone]
    if not rig.children[node]:
        raise ValueError(f"driver {bone} has no child bone to point at")
    ref = rig.index[reference] if reference else rig.parents[node]
    above, up = [], rig.parents[node]
    while up >= 0:
        above.append(up)
        up = rig.parents[up]
    if ref >= 0 and ref not in above:
        raise ValueError(f"reference {reference} is not above driver {bone}")
    rest = rig.globals()

    def turn(n: int) -> np.ndarray:
        m = rest[n][:3, :3] if n >= 0 else np.eye(3)
        return m / np.linalg.norm(m, axis=0, keepdims=True)

    to_ref = turn(ref).T
    child = rig.children[node][0]
    along = _unit(rest[child][:3, 3] - rest[node][:3, 3])
    side = rest[node][:3, 3] - (rest[ref][:3, 3] if ref >= 0 else np.zeros(3))
    outward = np.array([side[0], 0.0, side[2]])
    if float(np.linalg.norm(outward)) < 1e-6:
        outward = np.cross(along, forward)
    r, ex, ey = swing_frame(to_ref @ along, to_ref @ _unit(forward), to_ref @ _unit(outward))
    return {"node": node, "frame": (r, ex, ey), "axis": _unit(turn(node).T @ along),
            "reference": rig.names[ref] if ref >= 0 else "", "to_parent": turn(rig.parents[node]).T @ turn(ref)}


def posed_driver(rig: Rig, driver: dict, swing_deg: np.ndarray) -> dict[int, np.ndarray]:
    """The driver's local matrix once it has swung (the bones between it and its reference stay at rest)."""
    node = driver["node"]
    local = rig.local[node].copy()
    p = driver["to_parent"]
    local[:3, :3] = p @ swing_rotation(swing_deg, driver["frame"]) @ p.T @ local[:3, :3]
    return {node: local}


def body_region(body_rig: Rig, body: Skin, part: Skin, pad: float) -> np.ndarray:
    """The body vertices that can reach the part: those below its top at rest, plus `pad`."""
    posed = body.posed(body_rig.skin_mats(body_rig.globals()))
    return np.nonzero(posed[:, 1] <= float(part.pos[:, 1].max()) + pad)[0]


def swing_at(direction_deg: float, reach_deg: float) -> np.ndarray:
    a = math.radians(direction_deg)
    return reach_deg * np.array([math.cos(a), math.sin(a)])


_SETUPS: dict = {}


def _setup(recipe: dict, root: Path) -> dict:
    """What every direction of a recipe's solve shares: the two GLBs, the body at rest and each driver's panels."""
    key = (json.dumps(recipe, sort_keys=True), str(root))
    if key in _SETUPS:
        return _SETUPS[key]
    body_rig, body = load_glb(root / recipe["body"])
    part_rig, part = load_glb(root / recipe["part"])
    clearance, cell = float(recipe.get("clearance", 0.012)), float(recipe.get("cell", 0.008))
    pad = max(4.0 * cell, clearance + 2.0 * cell)
    region = body_region(body_rig, body, part, 0.3)
    rest_body = body.posed(body_rig.skin_mats(body_rig.globals()))
    rest_grid = DistanceGrid.of_mesh(rest_body, body.tris, rest_body[region].min(0) - pad, rest_body[region].max(0) + pad, cell)
    part_rest = part_rig.globals()
    rest_sd = rest_grid.at(part.posed(part_rig.skin_mats(part_rest)))
    drivers = []
    for d in recipe["drivers"]:
        forward = np.array(d.get("forward", [0.0, 0.0, 1.0]), dtype=np.float64)
        panels = [panel_of_bones(part_rig, part, bones, int(recipe.get("span", 3)), int(recipe.get("max_rows", 800)))
                  for bones in d["panels"]]
        reach = [float(v) for v in d["reach"]]
        if reach[0] != 0.0:
            raise ValueError("a driver's reach starts at 0 (the rest pose)")
        drivers.append({"body": driver_frame(body_rig, d["bone"], forward, d.get("reference")),
                        "part": driver_frame(part_rig, d["bone"], forward, d.get("reference")),
                        "panels": panels, "margin": [np.minimum(rest_sd[panel.rows], clearance) for panel in panels],
                        "directions": [float(v) for v in d["directions"]], "reach": reach,
                        "bones": [b for group in d["panels"] for b in group]})
    _SETUPS[key] = {"body_rig": body_rig, "body": body, "part_rig": part_rig, "part": part, "cell": cell, "pad": pad,
                    "region": region, "rest_body": rest_body, "part_rest": part_rest, "drivers": drivers}
    return _SETUPS[key]


def solve_direction(recipe: dict, root: Path, driver_index: int, direction_index: int) -> dict:
    """One direction of one driver, from rest out along its reach: per reach and driven bone the rotation vector
    and offset, per reach and panel the swing (degrees) and lift (metres), and per reach the deepest vertex left
    (metres)."""
    c = _setup(recipe, root)
    d = c["drivers"][driver_index]
    body_rig, body, part_rig, part, cell, pad = c["body_rig"], c["body"], c["part_rig"], c["part"], c["cell"], c["pad"]
    direction, reach, panels = d["directions"][direction_index], d["reach"], d["panels"]
    swings = np.arange(0.0, float(recipe.get("max_deg", 130.0)) + 1e-9, float(recipe.get("step_deg", 2.0)))
    lifts = np.arange(0.0, float(recipe.get("max_lift", 0.0)) + 1e-9, float(recipe.get("step_lift", 0.02)))
    sweep, reach_box = float(recipe.get("sweep_deg", 7.5)), float(recipe.get("box", 0.5))
    out = {"rotvec": np.zeros((len(reach), len(d["bones"]), 3)), "offset": np.zeros((len(reach), len(d["bones"]), 3)),
           "swing": np.zeros((len(reach), len(panels))), "lift": np.zeros((len(reach), len(panels))),
           "residual": np.zeros(len(reach))}

    def body_at(swing: np.ndarray) -> np.ndarray:
        return body.posed(body_rig.skin_mats(body_rig.globals(posed_driver(body_rig, d["body"], swing))))

    ends = [body_at(swing_at(direction, r))[c["region"]] for r in reach]
    lo = np.maximum(np.min([e.min(0) for e in ends], axis=0) - pad, part.pos.min(0) - reach_box)
    hi = np.minimum(np.max([e.max(0) for e in ends], axis=0) + pad, part.pos.max(0) + reach_box)
    shape = grid_shape(lo, hi, cell)
    swept = inside_mask(c["rest_body"], body.tris, lo, shape, cell)
    for ri in range(1, len(reach)):
        steps = max(1, int(math.ceil((reach[ri] - reach[ri - 1]) / sweep)))
        for k in range(1, steps + 1):
            at = reach[ri - 1] + (reach[ri] - reach[ri - 1]) * k / steps
            swept |= inside_mask(body_at(swing_at(direction, at)), body.tris, lo, shape, cell)
        pose = posed_driver(part_rig, d["part"], swing_at(direction, reach[ri]))
        s, lf, worst = solve_pose(part_rig, part, panels, pose, DistanceGrid(swept, lo, cell), d["margin"], swings, lifts,
                                  float(recipe.get("slack", 0.01)), deg_per_m=float(recipe.get("deg_per_m", 600.0)))
        out["swing"][ri], out["lift"][ri], out["residual"][ri] = s, lf, worst
        bi = 0
        for pi, panel in enumerate(panels):
            for node, local in moved_locals(part_rig, c["part_rest"], panel, s[pi], lf[pi]).items():
                out["rotvec"][ri, bi], out["offset"][ri, bi] = bone_delta(part_rig, c["part_rest"], node, local)
                bi += 1
    return out


def _solve_task(task: tuple) -> dict:
    return solve_direction(*task)


def solve_table(recipe: dict, root: Path, report: bool = False, jobs: int = 1) -> dict:
    """Every driver's table. Directions are solved independently, `jobs` at a time."""
    setup = _setup(recipe, root)
    tasks = [(recipe, root, di, k) for di, d in enumerate(setup["drivers"]) for k in range(len(d["directions"]))]
    if jobs > 1:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=jobs) as pool:
            solved = list(pool.map(_solve_task, tasks))
    else:
        solved = [_solve_task(t) for t in tasks]
    drivers = []
    for di, (spec, d) in enumerate(zip(recipe["drivers"], setup["drivers"])):
        mine = [r for t, r in zip(tasks, solved) if t[2] == di]
        swing, lift = np.array([r["swing"] for r in mine]), np.array([r["lift"] for r in mine])
        residual = np.array([r["residual"] for r in mine])
        if report:
            for k, direction in enumerate(d["directions"]):
                for ri in range(1, len(d["reach"])):
                    print(f"  {spec['bone']} direction {direction:6.1f} reach {d['reach'][ri]:5.1f}: swing "
                          f"{np.round(swing[k, ri]).astype(int).tolist()} deg, lift {np.round(lift[k, ri] * 100).astype(int).tolist()} cm, "
                          f"deepest left {residual[k, ri] * 1000:.0f} mm")
        r, ex, ey = d["part"]["frame"]
        drivers.append({"bone": spec["bone"], "reference": spec.get("reference", d["part"]["reference"]),
                        "axis": d["part"]["axis"].round(6).tolist(), "rest_dir": r.round(6).tolist(),
                        "ex": ex.round(6).tolist(), "ey": ey.round(6).tolist(), "directions": d["directions"],
                        "reach": d["reach"], "bones": d["bones"],
                        "rotvec": np.array([m["rotvec"] for m in mine]).round(5).tolist(),
                        "offset": np.array([m["offset"] for m in mine]).round(5).tolist(),
                        "swing_deg": swing.round(1).tolist(), "lift_m": lift.round(3).tolist(),
                        "residual_mm": (residual * 1000.0).round(1).tolist()})
        print(f"PANEL_POSE {spec['bone']}: {len(d['directions'])} directions x {len(d['reach'])} reaches, {len(d['panels'])} "
              f"panels, {len(d['bones'])} bones, swing up to {swing.max():.0f} deg, lift up to {lift.max() * 100:.0f} cm, deepest "
              f"left {residual.max() * 1000:.0f} mm (median {np.median(residual) * 1000:.0f} mm)")
    return {"schema": "panel_pose.v1", "body": recipe["body"], "part": recipe["part"],
            "clearance": float(recipe.get("clearance", 0.012)), "drivers": drivers}


# --- Self-test ---------------------------------------------------------------------------------------

def _capsule(a: np.ndarray, b: np.ndarray, radius: float, rings: int = 14, sides: int = 20) -> tuple[np.ndarray, np.ndarray]:
    """A closed capsule from `a` to `b`, outward-facing triangles."""
    axis = _unit(b - a)
    e1 = _unit(np.cross(axis, [1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.cross(axis, [0.0, 1.0, 0.0]))
    e2 = np.cross(axis, e1)
    length = float(np.linalg.norm(b - a))
    stations = [(-radius * math.cos(t), radius * math.sin(t)) for t in np.linspace(0.0, math.pi / 2, 5)[1:]]
    stations += [(length * s, radius) for s in np.linspace(0.0, 1.0, rings)[1:]]
    stations += [(length + radius * math.sin(t), radius * math.cos(t)) for t in np.linspace(0.0, math.pi / 2, 5)[1:-1]]
    verts = [a - axis * radius]
    for along, r in stations:
        for s in range(sides):
            ang = 2.0 * math.pi * s / sides
            verts.append(a + axis * along + r * (math.cos(ang) * e1 + math.sin(ang) * e2))
    verts.append(b + axis * radius)
    tris = []
    for s in range(sides):
        tris.append([0, 1 + (s + 1) % sides, 1 + s])
    for ring in range(len(stations) - 1):
        for s in range(sides):
            p, q = 1 + ring * sides + s, 1 + ring * sides + (s + 1) % sides
            tris += [[p, q, p + sides], [q, q + sides, p + sides]]
    last = 1 + (len(stations) - 1) * sides
    for s in range(sides):
        tris.append([last + s, last + (s + 1) % sides, len(verts) - 1])
    return np.array(verts), np.array(tris)


def _self_test() -> int:
    # Swings: a round trip through direction and back, and the rotation carries rest onto that direction.
    frame = swing_frame(np.array([0.15, -0.98, 0.05]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]))
    assert abs(frame[0] @ frame[1]) < 1e-12 and abs(frame[1] @ frame[2]) < 1e-12 and frame[2][0] > 0.9
    for swing in ([0.0, 0.0], [40.0, 0.0], [-30.0, 25.0], [110.0, 60.0], [5.0, -20.0]):
        rot = swing_rotation(np.array(swing), frame)
        assert np.allclose(rot @ rot.T, np.eye(3), atol=1e-12)
        assert np.allclose(swing_of(rot @ frame[0], frame), swing, atol=1e-9), swing
    assert swing_of(swing_rotation(np.array([90.0, 0.0]), frame) @ frame[0], frame)[0] > 89.9
    assert np.allclose(rotvec_matrix(np.array([0.0, 0.0, math.pi / 2])) @ [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    assert np.allclose(quat_matrix(np.array([0.0, 0.0, math.sin(math.pi / 4), math.cos(math.pi / 4)])) @ [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    # Distance: a capsule reads its own radius, and two overlapping capsules read inside where they overlap.
    cv, ct = _capsule(np.array([0.0, 0.0, 0.0]), np.array([0.0, -0.5, 0.0]), 0.12)
    grid = DistanceGrid.of_mesh(cv, ct, cv.min(0) - 0.06, cv.max(0) + 0.06, 0.008)
    probes = np.array([[0.0, -0.25, 0.0], [0.15, -0.25, 0.0], [0.0, -0.25, 0.10], [0.0, 0.14, 0.0], [0.0, -0.64, 0.0]])
    want = np.array([-0.12, 0.03, -0.02, 0.02, 0.02])
    assert np.allclose(grid.at(probes), want, atol=0.008), grid.at(probes)
    c2v, c2t = _capsule(np.array([0.0, -0.1, 0.0]), np.array([0.0, -0.1, 0.4]), 0.1)
    both = DistanceGrid.of_mesh(np.r_[cv, c2v], np.r_[ct, c2t + len(cv)], cv.min(0) - 0.06,
                                np.maximum(cv.max(0), c2v.max(0)) + 0.06, 0.008)
    assert both.at(np.array([[0.0, -0.1, 0.02]]))[0] < -0.05 and both.at(np.array([[0.0, -0.1, 0.3]]))[0] < -0.05
    assert both.at(np.array([[0.0, 0.05, 0.3]]))[0] > 0.02
    flipped = DistanceGrid.of_mesh(cv, ct[:, ::-1], cv.min(0) - 0.06, cv.max(0) + 0.06, 0.008)
    assert np.allclose(flipped.at(probes), want, atol=0.008)
    # A limb that hangs from a root bone and a panel hung in front of it from two two-bone columns.
    names = ["hips", "thigh", "knee", "a_0", "a_1", "b_0", "b_1"]
    parents = [-1, 0, 1, 0, 3, 0, 5]
    local = np.array([np.eye(4) for _ in names])
    local[0][:3, 3] = [0.0, 1.0, 0.0]
    local[1][:3, 3] = [0.0, -0.05, 0.0]
    local[2][:3, 3] = [0.0, -0.5, 0.0]
    local[3][:3, 3] = [-0.1, 0.0, 0.2]
    local[5][:3, 3] = [0.1, 0.0, 0.2]
    local[4][:3, 3] = local[6][:3, 3] = [0.0, -0.25, 0.0]
    rig = Rig(names, parents, local, list(range(7)), np.linalg.inv(Rig(names, parents, local, [], np.zeros((0, 4, 4))).globals()))
    tv, tt = _capsule(np.array([0.0, 0.95, 0.0]), np.array([0.0, 0.45, 0.0]), 0.12)
    hv, ht = _capsule(np.array([-0.2, 1.0, 0.0]), np.array([0.2, 1.0, 0.0]), 0.13)
    body = Skin(np.r_[tv, hv], np.r_[np.full((len(tv), 1), 1), np.full((len(hv), 1), 0)], np.ones((len(tv) + len(hv), 1)),
                np.r_[tt, ht + len(tv)])
    px, py = np.meshgrid(np.linspace(-0.1, 0.1, 9), np.linspace(1.0, 0.5, 21))
    cloth = np.c_[px.ravel(), py.ravel(), np.full(px.size, 0.2)]
    down = np.clip((1.0 - cloth[:, 1]) / 0.5, 0.0, 1.0)[:, None]
    side = ((cloth[:, 0] + 0.1) / 0.2)[:, None]
    part = Skin(cloth, np.tile([3, 4, 5, 6], (len(cloth), 1)),
                np.c_[(1 - side) * (1 - down), (1 - side) * down, side * (1 - down), side * down], np.zeros((0, 3), dtype=int))
    panel = panel_of_bones(rig, part, ["a_0", "b_0"], 2, 500)
    assert len(panel.rows) == len(cloth) and np.allclose(panel.hinge, [0.0, 1.0, 0.2]) and np.allclose(panel.axis, [-1.0, 0.0, 0.0])
    assert np.allclose(panel.lift, _unit(np.array([0.0, 1.0, 1.0])))
    driver = driver_frame(rig, "thigh", np.array([0.0, 0.0, 1.0]))
    assert np.allclose(driver["frame"][0], [0.0, -1.0, 0.0]) and np.allclose(driver["frame"][1], [0.0, 0.0, 1.0])
    assert np.allclose(driver["axis"], [0.0, -1.0, 0.0])
    rest = rig.globals()
    # A moved panel stays stiff, and what the table stores rebuilds each bone's moved matrix.
    moved = moved_locals(rig, rest, panel, 40.0, 0.03)
    stiff = part.posed(rig.skin_mats(rig.globals(moved)))
    motion = panel_motion(panel, 40.0, 0.03)
    assert np.allclose(stiff, cloth @ motion[:3, :3].T + motion[:3, 3], atol=1e-9)
    for node, mat in moved.items():
        rotvec, offset = bone_delta(rig, rest, node, mat)
        assert np.allclose(rig.local[node][:3, :3] @ rotvec_matrix(rotvec), mat[:3, :3], atol=1e-9)
        assert np.allclose(rig.local[node][:3, 3] + offset, mat[:3, 3], atol=1e-12)
        assert abs(float(np.linalg.norm(rotvec)) - math.radians(40.0)) < 1e-9
    rest_body = body.posed(rig.skin_mats(rest))
    lo, hi = np.array([-0.5, 0.2, -0.3]), np.array([0.5, 1.4, 0.9])
    shape = grid_shape(lo, hi, 0.008)
    swept = inside_mask(rest_body, body.tris, lo, shape, 0.008)
    margin = [np.minimum(DistanceGrid(swept, lo, 0.008).at(cloth[panel.rows]), 0.015)]
    swings, solved = np.arange(0.0, 130.1, 1.0), {0.0: 0.0}
    for flex in (15.0, 30.0, 45.0, 60.0):
        pose = posed_driver(rig, driver, np.array([flex, 0.0]))
        posed = body.posed(rig.skin_mats(rig.globals(pose)))
        swept |= inside_mask(posed, body.tris, lo, shape, 0.008)
        dist = DistanceGrid(swept, lo, 0.008)
        swing, lift, worst = solve_pose(rig, part, [panel], pose, dist, margin, swings, np.zeros(1), 0.0)
        solved[flex] = float(swing[0])
        clear = dist.at(part.posed(rig.skin_mats(rig.globals({**pose, **moved_locals(rig, rest, panel, swing[0], 0.0)}))))
        assert worst < 0.004 and clear.min() > 0.015 - 0.008, (flex, swing, worst, clear.min())
        less = dist.at(part.posed(rig.skin_mats(rig.globals({**pose, **moved_locals(rig, rest, panel, swing[0] - 8.0, 0.0)}))))
        assert solved[flex] == 0.0 or less.min() < 0.015 - 0.004, flex
    # The panel is carried ahead of the thigh's front, a little less far round than the thigh has swung.
    order = sorted(solved)
    assert all(solved[a] < solved[b] <= b for a, b in zip(order, order[1:])), solved
    assert solved[60.0] > 45.0, solved
    # At 90 degrees the thigh has swallowed the hinge itself: no swing clears the panel, a lift of the hinge
    # does, and the panel ends over the thigh instead of hanging through it.
    for flex in (67.5, 75.0, 82.5, 90.0):
        pose = posed_driver(rig, driver, np.array([flex, 0.0]))
        swept |= inside_mask(body.posed(rig.skin_mats(rig.globals(pose))), body.tris, lo, shape, 0.008)
    dist = DistanceGrid(swept, lo, 0.008)
    _, _, stuck = solve_pose(rig, part, [panel], pose, dist, margin, swings, np.zeros(1), 0.0)
    swing, lift, freed = solve_pose(rig, part, [panel], pose, dist, margin, swings, np.arange(0.0, 0.31, 0.02), 0.0)
    assert stuck > 0.02 and freed < 0.008 and lift[0] > 0.0 and swing[0] > 70.0, (stuck, freed, swing, lift)
    _cape_test()
    print("panel_pose self-test OK")
    return 0


def _cape_test() -> None:
    """A driver that is not a leg: an arm that points sideways from a collarbone, read against the chest two
    bones above it, and a cape panel that hangs down the back behind it."""
    names = ["chest", "collar", "arm", "elbow", "c_0", "c_1", "d_0", "d_1"]
    parents = [-1, 0, 1, 2, 0, 4, 0, 6]
    local = np.array([np.eye(4) for _ in names])
    local[0][:3, 3] = [0.0, 1.4, 0.0]
    local[1][:3, :3] = rotvec_matrix(np.array([0.0, 0.0, 0.3]))
    local[1][:3, 3] = [0.1, 0.05, 0.0]
    local[2][:3, :3] = rotvec_matrix(np.array([0.0, 0.0, -0.3]))
    local[2][:3, 3] = [0.15, 0.0, 0.0]
    local[3][:3, 3] = [0.4, 0.0, 0.0]
    local[4][:3, 3] = [0.2, 0.1, -0.2]
    local[6][:3, 3] = [0.5, 0.1, -0.2]
    local[5][:3, 3] = local[7][:3, 3] = [0.0, -0.3, 0.0]
    rig = Rig(names, parents, local, list(range(8)), np.linalg.inv(Rig(names, parents, local, [], np.zeros((0, 4, 4))).globals()))
    rest = rig.globals()
    shoulder, elbow = rest[2][:3, 3], rest[3][:3, 3]
    av, at = _capsule(shoulder, elbow, 0.07)
    body = Skin(av, np.full((len(av), 1), 2), np.ones((len(av), 1)), at)
    px, py = np.meshgrid(np.linspace(0.2, 0.5, 9), np.linspace(1.5, 0.9, 21))
    cloth = np.c_[px.ravel(), py.ravel(), np.full(px.size, -0.2)]
    down = np.clip((1.5 - cloth[:, 1]) / 0.6, 0.0, 1.0)[:, None]
    side = ((cloth[:, 0] - 0.2) / 0.3)[:, None]
    part = Skin(cloth, np.tile([4, 5, 6, 7], (len(cloth), 1)),
                np.c_[(1 - side) * (1 - down), (1 - side) * down, side * (1 - down), side * down], np.zeros((0, 3), dtype=int))
    panel = panel_of_bones(rig, part, ["c_0", "d_0"], 2, 500)
    assert np.allclose(panel.hinge, [0.35, 1.5, -0.2]) and panel.lift[1] > 0.0 and panel.lift[2] < 0.0, (panel.hinge, panel.lift)
    back = np.array([0.0, 0.0, -1.0])
    driver = driver_frame(rig, "arm", back, "chest")
    assert driver["reference"] == "chest" and np.allclose(driver["frame"][0], [1.0, 0.0, 0.0], atol=1e-9)
    assert np.allclose(driver["frame"][1], back, atol=1e-9)
    by_parent = driver_frame(rig, "arm", back)
    assert by_parent["reference"] == "collar" and not np.allclose(by_parent["frame"][0], driver["frame"][0])
    try:
        driver_frame(rig, "arm", back, "c_0")
        raise AssertionError("a reference that is not above the driver must be refused")
    except ValueError:
        pass
    # Swung 50 degrees back, the arm points there in the chest's frame whatever the collarbone's own turn, and
    # the swing reads back from the pose.
    pose = posed_driver(rig, driver, np.array([50.0, 0.0]))
    posed = rig.globals(pose)
    pointing = _unit(posed[3][:3, 3] - posed[2][:3, 3])
    assert np.allclose(pointing, [math.cos(math.radians(50.0)), 0.0, -math.sin(math.radians(50.0))], atol=1e-9), pointing
    relative = rest[0][:3, :3].T @ posed[2][:3, :3]
    assert np.allclose(swing_of(relative @ driver["axis"], driver["frame"]), [50.0, 0.0], atol=1e-6)
    # The arm sweeps back into the cape; the panel is carried back, clear of it.
    lo, hi = np.array([-0.2, 0.6, -0.9]), np.array([0.9, 1.8, 0.3])
    shape = grid_shape(lo, hi, 0.01)
    rest_body = body.posed(rig.skin_mats(rest))
    swept = inside_mask(rest_body, body.tris, lo, shape, 0.01)
    margin = [np.minimum(DistanceGrid(swept, lo, 0.01).at(cloth[panel.rows]), 0.015)]
    for back_deg in (12.5, 25.0, 37.5, 50.0):
        swept |= inside_mask(body.posed(rig.skin_mats(rig.globals(posed_driver(rig, driver, np.array([back_deg, 0.0]))))),
                             body.tris, lo, shape, 0.01)
    dist = DistanceGrid(swept, lo, 0.01)
    hanging = dist.at(part.posed(rig.skin_mats(rig.globals(pose))))
    swing, lift, worst = solve_pose(rig, part, [panel], pose, dist, margin, np.arange(0.0, 130.1, 2.0), np.arange(0.0, 0.21, 0.02), 0.0)
    assert hanging.min() < -0.03 and worst < 0.01 and (swing[0] > 0.0 or lift[0] > 0.0), (hanging.min(), swing, lift, worst)
    moved = part.posed(rig.skin_mats(rig.globals({**pose, **moved_locals(rig, rest, panel, swing[0], lift[0])})))
    assert moved[:, 2].min() < cloth[:, 2].min() - 0.02, "the panel moves back, away from the chest"


# --- CLI ---------------------------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    if "--test" in argv:
        return _self_test()
    ap = argparse.ArgumentParser(prog="panel_pose.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("solve", help="Solve a recipe's swing table and write it")
    s.add_argument("recipe", type=Path)
    s.add_argument("--report", action="store_true", help="Print every grid point's swing, lift and deepest vertex left")
    s.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2), help="Directions solved at a time")
    a = ap.parse_args(argv)
    recipe = json.loads(a.recipe.read_text())
    root = Path(recipe.get("root", "."))
    table = solve_table(recipe, root, a.report, a.jobs)
    out = root / recipe["out"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(table, separators=(",", ":")) + "\n")
    print(f"PANEL_POSE DONE: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
