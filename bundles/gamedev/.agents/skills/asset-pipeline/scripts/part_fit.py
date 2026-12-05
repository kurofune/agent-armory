#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Fit a generated wearable part onto a canonical archetype body FROM ITS ON-BODY CONCEPT, then bind it.

The on-body concept sheet is painted over orthographic renders of the real base body (same cameras), so
every concept pixel maps to a known world position. This tool:

  1. reads each view's part mask = pixels where the concept differs from the bare base render, inside the
     window around the part's anchor bone;
  2. projects the part's own vertices through the same orthographic cameras (z-buffered against the
     body, so parts hidden behind the body in a view are not counted);
  3. searches uniform scale, translation and quarter-turn yaw to maximise the mean mask IoU over the views;
  4. pushes any part vertex left inside the body out along the body normal;
  5. binds it (rigid to one bone, skinned by nearest body weights, or a spring chain) and exports a GLB
     against the archetype skeleton, plus a fit report and an overlay board for review.

No mesh reduction happens here: the part ships at the generator's full detail (see mesh_prep's reduction guard).

Pure numpy self-tests (no Blender):  uv run part_fit.py --test
Blender:  Blender --background --python part_fit.py -- fit --body canonical_rig.glb --part raw.glb \\
            --base-views base_views/ --concept on_body/ --anchor Head --bind rigid:Head --out part.glb \\
            [--views front,left,back,right] [--height 2.08] [--ortho-scale-k 1.12] [--report-dir dir]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True

VIEWS = ("front", "left", "back", "right")
MASK_RES = 256
DIFF_THRESHOLD = 0.16


# --- Pure numpy core ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class OrthoCam:
    """An orthographic camera looking at the origin column from one side (Blender Z-up, model faces -Y)."""

    view: str
    scale: float
    centre_z: float

    def project(self, pts: np.ndarray, res: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """World points -> (col, row, depth). Row 0 is the image top. Depth grows away from the camera."""
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        if self.view == "front":
            u, d = x, y
        elif self.view == "back":
            u, d = -x, -y
        elif self.view == "left":
            u, d = y, -x
        elif self.view == "right":
            u, d = -y, x
        else:
            raise ValueError(self.view)
        px = res / self.scale
        col = (u * px + res / 2).astype(np.int64)
        row = ((self.centre_z - z) * px + res / 2).astype(np.int64)
        return col, row, d


def splat(cam: OrthoCam, pts: np.ndarray, res: int, radius: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Rasterise points as a coverage mask plus a nearest-depth buffer (inf where empty)."""
    col, row, d = cam.project(pts, res)
    depth = np.full((res, res), np.inf)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            c, r = col + dx, row + dy
            ok = (c >= 0) & (c < res) & (r >= 0) & (r < res)
            np.minimum.at(depth, (r[ok], c[ok]), d[ok])
    return np.isfinite(depth), depth


def visible_part_mask(cam: OrthoCam, part: np.ndarray, body_depth: np.ndarray, res: int) -> np.ndarray:
    m, dp = splat(cam, part, res)
    return m & (dp <= body_depth + 0.01)


def iou(a: np.ndarray, b: np.ndarray) -> float:
    u = (a | b).sum()
    return float((a & b).sum() / u) if u else 0.0


def concept_part_mask(base_rgb: np.ndarray, concept_rgb: np.ndarray, window: np.ndarray, thr: float = DIFF_THRESHOLD) -> np.ndarray:
    """Pixels the concept painted differently from the bare base render, inside the anchor window."""
    diff = np.abs(concept_rgb.astype(np.float32) - base_rgb.astype(np.float32)).max(axis=2) / 255.0
    base_bg = base_rgb.min(axis=2) > 235
    concept_bg = concept_rgb.min(axis=2) > 235
    painted = (diff > thr) & ~(base_bg & concept_bg)
    return painted & window


def axis_rotation(axis: np.ndarray, angle: float) -> np.ndarray:
    k = np.asarray(axis, float) / np.linalg.norm(axis)
    kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(angle) * kx + (1 - np.cos(angle)) * (kx @ kx)


def align_rotation(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Smallest rotation taking direction `src` onto `dst`."""
    a, b = src / np.linalg.norm(src), dst / np.linalg.norm(dst)
    v, c = np.cross(a, b), float(a @ b)
    if np.linalg.norm(v) < 1e-9:
        if c > 0:
            return np.eye(3)
        perp = np.cross(a, [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 1.0, 0.0])
        return axis_rotation(perp, np.pi)
    return axis_rotation(v, float(np.arctan2(np.linalg.norm(v), c)))


def principal_axis(pts: np.ndarray) -> np.ndarray:
    c = pts - pts.mean(0)
    _, _, vt = np.linalg.svd(c[:: max(1, len(c) // 20000)], full_matrices=False)
    return vt[0]


TURN_AXIS = np.array([0.0, 0.0, 1.0])


def transform(pts: np.ndarray, s: float, t: np.ndarray, quarter_turns: int, pivot: np.ndarray,
              axis: np.ndarray | None = None, radial: float = 1.0) -> np.ndarray:
    r = axis_rotation(TURN_AXIS if axis is None else axis, quarter_turns * np.pi / 2)
    out = ((pts - pivot) @ r.T) * s
    out[:, :2] *= radial
    return out + pivot + t


def fit_score(params: np.ndarray, k: int, pts: np.ndarray, pivot: np.ndarray, cams: list[OrthoCam],
              targets: list[np.ndarray], body_depths: list[np.ndarray], res: int, axis: np.ndarray | None = None) -> float:
    s, tx, ty, tz = params[:4]
    radial = float(params[4]) if len(params) > 4 else 1.0
    if s <= 0 or radial <= 0:
        return 0.0
    moved = transform(pts, float(s), np.array([tx, ty, tz]), k, pivot, axis, radial)
    scores = [iou(visible_part_mask(c, moved, bd, res), tm) for c, bd, tm in zip(cams, body_depths, targets) if tm.any()]
    return float(np.mean(scores)) if scores else 0.0


def search_fit(pts: np.ndarray, pivot: np.ndarray, cams: list[OrthoCam], targets: list[np.ndarray],
               body_depths: list[np.ndarray], res: int, s0: float, t0: np.ndarray,
               turns: tuple[int, ...] = (0, 1, 2, 3), iters: int = 60,
               axis: np.ndarray | None = None, radial: bool = False) -> tuple[float, int, np.ndarray]:
    """Coordinate pattern search over (scale, tx, ty, tz[, horizontal scale]) for each quarter turn;
    returns (score, turns, params)."""
    p0 = [s0, *t0] + ([1.0] if radial else [])
    best = (-1.0, 0, np.array(p0))
    for k in turns:
        p = np.array(p0, dtype=np.float64)
        f = fit_score(p, k, pts, pivot, cams, targets, body_depths, res, axis)
        steps = np.array([0.08 * s0, 0.04, 0.04, 0.04] + ([0.08] if radial else []))
        for _ in range(iters):
            improved = False
            for i in range(len(p)):
                for sign in (1.0, -1.0):
                    q = p.copy()
                    q[i] += sign * steps[i]
                    g = fit_score(q, k, pts, pivot, cams, targets, body_depths, res, axis)
                    if g > f + 1e-6:
                        p, f, improved = q, g, True
            if not improved:
                steps *= 0.5
                if steps[1] < 0.0015:
                    break
        if f > best[0]:
            best = (f, k, p)
    return best


def mask_line_endpoints(cams: list[OrthoCam], targets: list[np.ndarray], res: int) -> tuple[np.ndarray, np.ndarray] | None:
    """Top and bottom world points of a hanging line-like part (braid, tail, strap) from its concept masks:
    front/back give x and z, left/right give y and z."""
    tops, bots, xs, ys = [], [], {}, {}
    for cam, tm in zip(cams, targets):
        rows, cols = np.nonzero(tm)
        if len(rows) < 8:
            continue
        r0, r1 = np.percentile(rows, 1), np.percentile(rows, 99)
        top_u = cols[rows <= r0 + 2].mean()
        bot_u = cols[rows >= r1 - 2].mean()
        px = cam.scale / res
        tops.append(cam.centre_z - (r0 - res / 2) * px)
        bots.append(cam.centre_z - (r1 - res / 2) * px)
        u_top, u_bot = (top_u - res / 2) * px, (bot_u - res / 2) * px
        if cam.view == "front":
            xs.setdefault("top", []).append(u_top)
            xs.setdefault("bot", []).append(u_bot)
        elif cam.view == "back":
            xs.setdefault("top", []).append(-u_top)
            xs.setdefault("bot", []).append(-u_bot)
        elif cam.view == "left":
            ys.setdefault("top", []).append(u_top)
            ys.setdefault("bot", []).append(u_bot)
        elif cam.view == "right":
            ys.setdefault("top", []).append(-u_top)
            ys.setdefault("bot", []).append(-u_bot)
    if not tops or "top" not in xs:
        return None
    y_top = float(np.mean(ys["top"])) if "top" in ys else 0.0
    y_bot = float(np.mean(ys["bot"])) if "bot" in ys else y_top
    top = np.array([np.mean(xs["top"]), y_top, np.mean(tops)])
    bot = np.array([np.mean(xs["bot"]), y_bot, np.mean(bots)])
    return top, bot


def end_heaviness(values: np.ndarray, spread: np.ndarray) -> float:
    """Positive when the high end of `values` (along an axis) is wider than the low end: compares the mean
    spread of the top and bottom 15% of samples."""
    lo, hi = np.percentile(values, 15), np.percentile(values, 85)
    return float(spread[values >= hi].mean() - spread[values <= lo].mean())


def concept_bottom_heavier(cams: list[OrthoCam], targets: list[np.ndarray]) -> bool | None:
    """Is the concept part wider at its bottom than its top (front/back views)?"""
    votes = []
    for cam, tm in zip(cams, targets):
        if cam.view not in ("front", "back"):
            continue
        rows, cols = np.nonzero(tm)
        if len(rows) < 20:
            continue
        widths = {}
        for r in np.unique(rows):
            c = cols[rows == r]
            widths[r] = c.max() - c.min() + 1
        rr = np.array(sorted(widths))
        ww = np.array([widths[r] for r in rr], float)
        n = max(1, len(rr) * 15 // 100)
        votes.append(bool(ww[-n:].mean() > ww[:n].mean()))
    return None if not votes else sum(votes) * 2 > len(votes)


def ring_chain_weights(pts: np.ndarray, centre_xy: np.ndarray, n_chains: int, z_top: float, z_hem: float,
                       n_bones: int, root_band: float = 0.15) -> tuple[np.ndarray, np.ndarray]:
    """Skirt/cape skinning: weights (V, n_chains*n_bones) for chain bones and (V,) for the root bone.

    Vertices blend between the two nearest chains by angle around the vertical axis, and between a chain's
    bones by height (top -> hem); the top `root_band` of the garment stays on the root bone (waistband).
    """
    rel = pts[:, :2] - centre_xy
    ang = np.mod(np.arctan2(rel[:, 1], rel[:, 0]), 2 * np.pi) / (2 * np.pi) * n_chains
    i0 = np.floor(ang).astype(int) % n_chains
    i1 = (i0 + 1) % n_chains
    fa = ang - np.floor(ang)
    t = np.clip((z_top - pts[:, 2]) / max(z_top - z_hem, 1e-6), 0.0, 1.0)
    root = 1.0 - np.clip(t / max(root_band, 1e-6), 0.0, 1.0)
    seg = np.clip(t * n_bones - 0.5, 0.0, n_bones - 1.0)
    b0 = np.floor(seg).astype(int)
    b1 = np.minimum(b0 + 1, n_bones - 1)
    fb = seg - b0
    w = np.zeros((len(pts), n_chains * n_bones))
    rows = np.arange(len(pts))
    for ci, cw in ((i0, 1.0 - fa), (i1, fa)):
        for bi, bw in ((b0, 1.0 - fb), (b1, fb)):
            np.add.at(w, (rows, ci * n_bones + bi), cw * bw * (1.0 - root))
    return w, root


def line_chain_weights(pts: np.ndarray, top: np.ndarray, bottom: np.ndarray, n_bones: int,
                       root_band: float = 0.08) -> tuple[np.ndarray, np.ndarray]:
    """Braid/tail skinning along one chain from `top` to `bottom`."""
    axis = bottom - top
    t = np.clip((pts - top) @ axis / max(float(axis @ axis), 1e-9), 0.0, 1.0)
    root = 1.0 - np.clip(t / max(root_band, 1e-6), 0.0, 1.0)
    seg = np.clip(t * n_bones - 0.5, 0.0, n_bones - 1.0)
    b0 = np.floor(seg).astype(int)
    b1 = np.minimum(b0 + 1, n_bones - 1)
    fb = seg - b0
    w = np.zeros((len(pts), n_bones))
    rows = np.arange(len(pts))
    np.add.at(w, (rows, b0), (1.0 - fb) * (1.0 - root))
    np.add.at(w, (rows, b1), fb * (1.0 - root))
    return w, root


def _self_test() -> int:
    res = 128
    cams = [OrthoCam(v, 2.0, 1.0) for v in VIEWS]
    rng = np.random.default_rng(0)
    # A "body" column and a "part" box sitting on its +X side at head height.
    body = np.c_[rng.uniform(-0.2, 0.2, 4000), rng.uniform(-0.15, 0.15, 4000), rng.uniform(0.0, 1.8, 4000)]
    box = np.c_[rng.uniform(-0.1, 0.1, 3000), rng.uniform(-0.05, 0.05, 3000), rng.uniform(-0.08, 0.08, 3000)]
    truth_s, truth_t, truth_k = 1.3, np.array([0.30, 0.0, 1.55]), 1
    placed = transform(box, truth_s, truth_t, truth_k, np.zeros(3))
    depths = [splat(c, body, res)[1] for c in cams]
    targets = [visible_part_mask(c, placed, d, res) for c, d in zip(cams, depths)]
    score, k, p = search_fit(box, np.zeros(3), cams, targets, depths, res, s0=1.0, t0=np.array([0.2, 0.05, 1.45]))
    assert score > 0.8, score
    assert abs(p[0] - truth_s) < 0.15 and np.allclose(p[1:], truth_t, atol=0.04), (k, p)
    r = align_rotation(np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, -1.0]))
    assert np.allclose(r @ np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, -1.0]) / np.sqrt(2))
    assert np.allclose(align_rotation(np.array([0, 0, 1.0]), np.array([0, 0, -1.0])) @ [0, 0, 1.0], [0, 0, -1.0])
    lc = [OrthoCam("front", 2.0, 1.0), OrthoCam("left", 2.0, 1.0)]
    seg = np.c_[np.full(400, 0.3), np.full(400, -0.1), np.linspace(1.2, 1.6, 400)]
    lt = [splat(c, seg, 128)[0] for c in lc]
    ends = mask_line_endpoints(lc, lt, 128)
    assert ends is not None and np.allclose(ends[0], [0.3, -0.1, 1.6], atol=0.04) and np.allclose(ends[1], [0.3, -0.1, 1.2], atol=0.04), ends
    v = np.linspace(0, 1, 200)
    assert end_heaviness(v, v) > 0 and end_heaviness(v, 1 - v) < 0
    cone = np.zeros((40, 40), bool)
    for r in range(40):
        cone[r, 20 - r // 4: 21 + r // 4] = True
    assert concept_bottom_heavier([OrthoCam("front", 2.0, 1.0)], [cone]) is True
    # Concept mask picks up only painted pixels inside the window.
    base = np.full((8, 8, 3), 255, np.uint8)
    base[2:6, 2:6] = 150
    concept = base.copy()
    concept[3:5, 3:5] = 40
    concept[0, 0] = 10
    win = np.zeros((8, 8), bool)
    win[1:7, 1:7] = True
    m = concept_part_mask(base, concept, win)
    assert m.sum() == 4 and not m[0, 0]
    # Projection: +X is screen right in the front view, screen left in the back view.
    c, _, _ = OrthoCam("front", 2.0, 1.0).project(np.array([[0.5, 0, 1.0]]), 100)
    cb, _, _ = OrthoCam("back", 2.0, 1.0).project(np.array([[0.5, 0, 1.0]]), 100)
    assert c[0] > 50 > cb[0]
    # Chain weights: partition of unity with the root; a hem vertex at a chain's angle sits on that chain only.
    pts = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.5], [-1.0, 0.0, 1.0]])
    w, root = ring_chain_weights(pts, np.zeros(2), 4, 1.0, 0.0, 3)
    assert np.allclose(w.sum(1) + root, 1.0)
    assert root[2] == 1.0 and w[0, :3].sum() > 0.99
    lw, lroot = line_chain_weights(np.array([[0, 0, 0.5], [0, 0, 0.0]]), np.array([0, 0, 1.0]), np.zeros(3), 3)
    assert np.allclose(lw.sum(1) + lroot, 1.0) and lw[1, 2] > 0.99
    print("PART_FIT TEST PASS")
    return 0


# --- Blender side -----------------------------------------------------------------------------------

def _blender_main(argv: list[str]) -> int:
    import bpy
    from mathutils.bvhtree import BVHTree

    def load_rgb(path: Path, res: int) -> np.ndarray:
        img = bpy.data.images.load(str(path))
        img.scale(res, res)
        px = np.array(img.pixels[:], np.float32).reshape(res, res, 4)[::-1, :, :3]
        bpy.data.images.remove(img)
        return (px * 255.0 + 0.5).astype(np.uint8)

    def save_rgb(arr: np.ndarray, path: Path) -> None:
        h, w = arr.shape[:2]
        img = bpy.data.images.new(path.stem, w, h)
        rgba = np.ones((h, w, 4), np.float32)
        rgba[:, :, :3] = arr[::-1].astype(np.float32) / 255.0
        img.pixels.foreach_set(rgba.ravel())
        img.filepath_raw = str(path)
        img.file_format = "PNG"
        img.save()
        bpy.data.images.remove(img)

    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("--body", required=True)
    f.add_argument("--part", required=True)
    f.add_argument("--base-views", required=True, type=Path)
    f.add_argument("--concept", required=True, type=Path)
    f.add_argument("--anchor", required=True, help="Bone short name, e.g. Head, Hips, LeftForeArm")
    f.add_argument("--window", type=float, default=0.45, help="Half-size (m) of the concept window around the anchor")
    f.add_argument("--window-size", help="sx,sy,sz half-extents (m) of the concept window per world axis "
                   "(overrides --window; keeps neighbouring instances out)")
    f.add_argument("--mask-res", type=int, default=MASK_RES, help="Silhouette resolution (raise for thin parts)")
    f.add_argument("--radial-scale", action="store_true",
                   help="Also fit a separate horizontal scale (garments whose width/length differs from the sculpt)")
    f.add_argument("--fit-line", action="store_true",
                   help="Line-like part (braid, tail, strap): run its long axis from the concept's top to bottom "
                   "point at that length, then search only twist and a small offset")
    f.add_argument("--align-bone", action="store_true",
                   help="Align the part's long axis with the anchor bone and turn about that axis (cuffs on slanted limbs)")
    f.add_argument("--window-centre", help="x,y,z world point to centre the concept window on instead of the anchor "
                   "bone (instances that sit off-bone: braids, piercings)")
    f.add_argument("--bind", required=True, help="rigid:<bone> | skin[:bone,bone...] | spring:<bone>:<n>")
    f.add_argument("--out", required=True, type=Path)
    f.add_argument("--views", default=",".join(VIEWS))
    f.add_argument("--height", type=float, default=2.08)
    f.add_argument("--ortho-scale-k", type=float, default=1.12)
    f.add_argument("--clearance", type=float, default=0.004)
    f.add_argument("--mirror-x", action="store_true", help="Mirror the part across X after fitting (left->right)")
    f.add_argument("--report-dir", type=Path)
    f.add_argument("--bake-reduce", action="store_true",
                   help="Ship the smallest budget whose low mesh + baked normal map renders like the full sculpt "
                   "(mesh_prep.reduce_with_bake; board in --report-dir). Default: full mesh.")
    f.add_argument("--tex-dir", type=Path, help="Write the part's textures here (source resolution)")
    f.add_argument("--embed-textures", action="store_true",
                   help="Embed images in the GLB (default: none; engine materials load the separate textures, so "
                   "instanced parts do not each carry a copy)")
    f.add_argument("--tex-prefix", help="Texture file prefix (default: output name)")
    f.add_argument(
        "--chains",
        help="Spring chains baked into the part's skeleton: ring:<name>:<chains>:<bones> (skirt/cape around the "
        "root bone) or line:<name>:<bones> (braid/tail); bones are acc_<name>_<chain>_<bone> under the bind root",
    )
    a = ap.parse_args(argv)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(Path(a.body).resolve()))
    added = [o for o in bpy.data.objects if o not in before]
    arm = next(o for o in added if o.type == "ARMATURE")
    arm.data.pose_position = "REST"
    body = max((o for o in added if o.type == "MESH"), key=lambda o: len(o.data.vertices))
    for o in added:
        if o.type == "MESH" and o is not body:
            bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.update()
    prefix = next(b.name for b in arm.data.bones if b.name.endswith("Hips"))[: -len("Hips")]

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(Path(a.part).resolve()))
    parts = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for o in parts:
        o.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    if len(parts) > 1:
        bpy.ops.object.join()
    part = bpy.context.view_layer.objects.active
    for o in [o for o in bpy.data.objects if o not in before and o is not part and o.type != "MESH"]:
        bpy.data.objects.remove(o, do_unlink=True)
    part.parent = None
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import mesh_prep

    reduction = None
    baked_normal = None
    if a.bake_reduce:
        reduction = mesh_prep.reduce_with_bake(part, board_dir=a.report_dir)
        baked_normal = reduction.pop("normal_image", None)
    if a.tex_dir is not None:
        mesh_prep.write_part_textures(part, a.tex_dir, a.tex_prefix or a.out.stem, baked_normal)

    def world(o) -> np.ndarray:
        deps = bpy.context.evaluated_depsgraph_get()
        ev = o.evaluated_get(deps)
        me = ev.to_mesh()
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        ev.to_mesh_clear()
        m = np.array(o.matrix_world)
        return co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]

    bpts = world(body)
    ppts = world(part)
    rng = np.random.default_rng(0)
    sample = ppts[rng.choice(len(ppts), size=min(len(ppts), 60000), replace=False)]
    pivot = (sample.min(0) + sample.max(0)) / 2
    sample = sample - pivot
    pivot0 = np.zeros(3)

    anchor = arm.data.bones[prefix + a.anchor]
    anchor_mid = np.array(arm.matrix_world @ ((anchor.head_local + anchor.tail_local) / 2))
    if a.window_centre:
        anchor_mid = np.array([float(v) for v in a.window_centre.split(",")])
    scale = a.height * a.ortho_scale_k
    views = a.views.split(",")
    cams = [OrthoCam(v, scale, a.height / 2) for v in views]
    res = a.mask_res
    wsize = np.array([float(v) for v in a.window_size.split(",")]) if a.window_size else np.full(3, a.window)
    images = [(load_rgb(a.base_views / f"{c.view}.png", res), load_rgb(a.concept / f"{c.view}.png", res)) for c in cams]
    depths = [splat(cam, bpts, res)[1] for cam in cams]

    def build(centre: np.ndarray, size: np.ndarray) -> tuple[list[np.ndarray], list[np.ndarray]]:
        tg, wn = [], []
        for cam, (base, concept) in zip(cams, images):
            c, r, _ = cam.project(centre[None, :], res)
            hu = int((size[0] if cam.view in ("front", "back") else size[1]) * res / scale)
            hv = int(size[2] * res / scale)
            win = np.zeros((res, res), bool)
            win[max(0, r[0] - hv): r[0] + hv, max(0, c[0] - hu): c[0] + hu] = True
            tg.append(concept_part_mask(base, concept, win))
            wn.append(win)
        return tg, wn

    # Two passes: a bone's midpoint is not where its part sits (a head bone runs past the skull), so find
    # the painted part near the anchor first, then centre the window on it.
    targets, windows = build(anchor_mid, wsize * 1.6)
    if not a.window_centre:
        px = scale / res
        xs, ys, zs = [], [], []
        for cam, tm in zip(cams, targets):
            rows, cols = np.nonzero(tm)
            if len(rows) < 8:
                continue
            u = (cols.mean() - res / 2) * px
            zs.append(cam.centre_z - (rows.mean() - res / 2) * px)
            {"front": xs, "back": xs, "left": ys, "right": ys}[cam.view].append(
                u if cam.view in ("front", "left") else -u)
        if zs:
            anchor_mid = np.array([np.mean(xs) if xs else anchor_mid[0], np.mean(ys) if ys else anchor_mid[1],
                                   float(np.mean(zs))])
            print(f"FIT window centred on concept part at {np.round(anchor_mid, 3).tolist()}")
    targets, windows = build(anchor_mid, wsize)

    # Initial guess: part sized to the concept mask's extent, centred on the anchor.
    ext = []
    for cam, tm in zip(cams, targets):
        rows, cols = np.nonzero(tm)
        if len(rows):
            ext.append(max(np.ptp(rows), np.ptp(cols)) * scale / res)
    size0 = float(np.max(sample.max(0) - sample.min(0)))
    s0 = (float(np.median(ext)) / size0) if ext else 1.0
    turn_axis = None
    pre = np.eye(3)
    line = mask_line_endpoints(cams, targets, res) if a.fit_line else None
    if line is not None:
        top, bot = line
        axis = bot - top
        turn_axis = axis / np.linalg.norm(axis)
        r0 = align_rotation(principal_axis(sample), turn_axis)
        rotated = sample @ r0.T
        proj = rotated @ turn_axis
        s_line = float(np.linalg.norm(axis) / max(np.ptp(proj), 1e-6))
        # Up/down comes from shape, not silhouette overlap (a braid fits as well upside down): put the part's
        # wider end where the concept is wider (frayed tip, cuffed end, hem).
        bottom_heavy = concept_bottom_heavier(cams, targets)
        options = []
        for flip in (False, True):
            rf = align_rotation(principal_axis(sample), -turn_axis) if flip else r0
            pts_f = sample @ rf.T
            along = pts_f @ turn_axis
            radial_d = np.linalg.norm(pts_f - np.outer(along, turn_axis), axis=1)
            part_bottom_heavy = end_heaviness(along, radial_d) > 0
            options.append((flip, rf, part_bottom_heavy))
        if bottom_heavy is not None:
            options = [o for o in options if o[2] == bottom_heavy] or options
        best = None
        for flip, rf, _ in options:
            cand = search_fit(sample @ rf.T, pivot0, cams, targets, depths, res, s0=s_line, t0=(top + bot) / 2,
                              axis=turn_axis, iters=20)
            if best is None or cand[0] > best[0][0]:
                best = (cand, rf)
        (score, k, p), pre = best
        print(f"FIT line top={np.round(top, 3).tolist()} bottom={np.round(bot, 3).tolist()} length={np.linalg.norm(axis):.3f}")
    elif a.align_bone:
        bone_dir = np.array(arm.matrix_world.to_3x3() @ (anchor.tail_local - anchor.head_local))
        turn_axis = bone_dir / np.linalg.norm(bone_dir)
        best = None
        for flip in (False, True):
            r0 = align_rotation(principal_axis(sample), -turn_axis if flip else turn_axis)
            cand = search_fit(sample @ r0.T, pivot0, cams, targets, depths, res, s0=s0, t0=anchor_mid, axis=turn_axis)
            if best is None or cand[0] > best[0][0]:
                best = (cand, r0)
        (score, k, p), pre = best
    else:
        score, k, p = search_fit(sample, pivot0, cams, targets, depths, res, s0=s0, t0=anchor_mid,
                                 radial=a.radial_scale)
    print(f"FIT score={score:.3f} turns={k} scale={p[0]:.4f} t={np.round(p[1:4], 4).tolist()}"
          + (f" radial={p[4]:.3f}" if len(p) > 4 else ""))

    # Apply the fit to the full mesh.
    full = transform((ppts - pivot) @ pre.T, float(p[0]), p[1:4], k, pivot0, turn_axis,
                     float(p[4]) if len(p) > 4 else 1.0)
    me = part.data
    inv = np.linalg.inv(np.array(part.matrix_world))
    local = full @ inv[:3, :3].T + inv[:3, 3]
    me.vertices.foreach_set("co", local.astype(np.float32).ravel())
    me.update()
    if a.mirror_x:
        part.scale = (-1.0, 1.0, 1.0)
        bpy.ops.object.select_all(action="DESELECT")
        part.select_set(True)
        bpy.context.view_layer.objects.active = part
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.flip_normals()
        bpy.ops.object.mode_set(mode="OBJECT")

    # Push out of the body.
    deps = bpy.context.evaluated_depsgraph_get()
    bvh = BVHTree.FromObject(body, deps)
    bm_inv = body.matrix_world.inverted()
    nmat = body.matrix_world.to_3x3().inverted().transposed()
    pushed = 0
    for v in me.vertices:
        pw = part.matrix_world @ v.co
        loc, nrm, _, dist = bvh.find_nearest(bm_inv @ pw)
        if loc is None or dist > 0.08:
            continue
        hw = body.matrix_world @ loc
        nw = (nmat @ nrm).normalized()
        signed = (pw - hw).dot(nw)
        if signed < a.clearance:
            v.co = part.matrix_world.inverted() @ (pw + nw * (a.clearance - signed))
            pushed += 1
    me.update()

    # Bind.
    for vg in list(part.vertex_groups):
        part.vertex_groups.remove(vg)
    kind, _, rest = a.bind.partition(":")
    if kind == "rigid":
        g = part.vertex_groups.new(name=prefix + rest)
        g.add(list(range(len(me.vertices))), 1.0, "REPLACE")
    elif kind == "skin":
        allowed = {prefix + b for b in rest.split(",")} if rest else None
        dt = part.modifiers.new("w", "DATA_TRANSFER")
        dt.object = body
        dt.use_vert_data = True
        dt.data_types_verts = {"VGROUP_WEIGHTS"}
        dt.vert_mapping = "POLYINTERP_NEAREST"
        dt.layers_vgroup_select_src = "ALL"
        dt.layers_vgroup_select_dst = "NAME"
        bpy.context.view_layer.objects.active = part
        bpy.ops.object.datalayout_transfer(modifier=dt.name)
        bpy.ops.object.modifier_apply(modifier=dt.name)
        if allowed is not None:
            for vg in list(part.vertex_groups):
                if vg.name not in allowed:
                    part.vertex_groups.remove(vg)
            # Vertices whose nearest body weights were all outside the allowed set would export unweighted
            # (glTF adds a static 'neutral_bone' and they stop following the body): give them the first bone.
            first = prefix + rest.split(",")[0]
            fg = part.vertex_groups.get(first) or part.vertex_groups.new(name=first)
            orphans = [v.index for v in me.vertices if sum(g.weight for g in v.groups) <= 1e-6]
            if orphans:
                fg.add(orphans, 1.0, "REPLACE")
                print(f"FIT bound {len(orphans)} unweighted vertices to {first}")
        bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    else:
        raise SystemExit(f"unsupported bind {a.bind} (spring chains: bind skinned, then add chains in the engine kit)")
    chain_bones: list[str] = []
    if a.chains:
        spec = a.chains.split(":")
        root_name = prefix + (rest.split(",")[0] if rest else a.anchor)
        pts_now = world(part)
        bpy.context.view_layer.objects.active = arm
        bpy.ops.object.mode_set(mode="EDIT")
        eb = arm.data.edit_bones
        inv_arm = np.linalg.inv(np.array(arm.matrix_world))

        def to_arm(p: np.ndarray):
            return tuple((inv_arm[:3, :3] @ p) + inv_arm[:3, 3])

        if spec[0] == "ring":
            name, n_ch, n_b = spec[1], int(spec[2]), int(spec[3])
            centre = pts_now[:, :2].mean(0)
            z_top, z_hem = float(np.percentile(pts_now[:, 2], 99)), float(np.percentile(pts_now[:, 2], 1))
            w, root_w = ring_chain_weights(pts_now, centre, n_ch, z_top, z_hem, n_b)
            rel = pts_now[:, :2] - centre
            ang = np.arctan2(rel[:, 1], rel[:, 0])
            for c in range(n_ch):
                th = 2 * np.pi * c / n_ch
                sector = np.abs(np.angle(np.exp(1j * (ang - th)))) < np.pi / n_ch
                parent = eb[root_name]
                for b in range(n_b):
                    t0, t1 = (b + 0.0) / n_b, (b + 1.0) / n_b
                    joints = []
                    for t in (t0, t1):
                        z = z_top - t * (z_top - z_hem)
                        band = sector & (np.abs(pts_now[:, 2] - z) < 0.04)
                        r = float(np.percentile(np.linalg.norm(rel[band], axis=1), 80)) if band.sum() > 8 else 0.0
                        joints.append(np.array([centre[0] + r * np.cos(th), centre[1] + r * np.sin(th), z]))
                    bone = eb.new(f"acc_{name}_{c}_{b}")
                    bone.head, bone.tail = to_arm(joints[0]), to_arm(joints[1])
                    bone.parent = parent
                    bone.use_connect = b > 0
                    parent = bone
                    chain_bones.append(bone.name)
        elif spec[0] == "line":
            name, n_b = spec[1], int(spec[2])
            root_head = np.array(arm.matrix_world @ arm.data.bones[root_name].head_local)
            d = np.linalg.norm(pts_now - root_head, axis=1)
            top = pts_now[d <= np.percentile(d, 2)].mean(0)
            bottom = pts_now[d >= np.percentile(d, 98)].mean(0)
            w, root_w = line_chain_weights(pts_now, top, bottom, n_b)
            parent = eb[root_name]
            for b in range(n_b):
                bone = eb.new(f"acc_{name}_0_{b}")
                bone.head = to_arm(top + (bottom - top) * b / n_b)
                bone.tail = to_arm(top + (bottom - top) * (b + 1) / n_b)
                bone.parent = parent
                bone.use_connect = b > 0
                parent = bone
                chain_bones.append(bone.name)
        else:
            raise SystemExit(f"unknown chain spec {a.chains}")
        bpy.ops.object.mode_set(mode="OBJECT")
        for vg in list(part.vertex_groups):
            part.vertex_groups.remove(vg)
        groups = [part.vertex_groups.new(name=bn) for bn in chain_bones]
        rg = part.vertex_groups.new(name=root_name)
        for vi in range(len(pts_now)):
            if root_w[vi] > 1e-4:
                rg.add([vi], float(root_w[vi]), "REPLACE")
            for gi in np.nonzero(w[vi] > 1e-4)[0]:
                groups[gi].add([vi], float(w[vi, gi]), "REPLACE")
        bpy.context.view_layer.objects.active = part
        bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)

    mod = part.modifiers.new("Armature", "ARMATURE")
    mod.object = arm
    part.parent = arm

    a.out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    part.select_set(True)
    arm.select_set(True)
    bpy.ops.export_scene.gltf(
        filepath=str(a.out),
        export_format="GLB",
        export_tangents=True,
        use_selection=True,
        export_yup=True,
        export_skins=True,
        export_animations=False,
        export_image_format="AUTO" if a.embed_textures else "NONE",
    )

    report = {
        "part": a.part,
        "out": str(a.out),
        "fit_iou": round(score, 4),
        "quarter_turns": k,
        "scale": float(p[0]),
        "translation": [float(x) for x in p[1:4]],
        "radial_scale": float(p[4]) if len(p) > 4 else 1.0,
        "pushed_verts": pushed,
        "verts": len(me.vertices),
        "tris": sum(len(poly.vertices) - 2 for poly in me.polygons),
        "bind": a.bind,
        "chains": a.chains,
        "reduction": reduction,
        "chain_bones": chain_bones,
    }
    if a.report_dir is not None:
        a.report_dir.mkdir(parents=True, exist_ok=True)
        full_now = world(part)
        tiles = []
        for cam, tm, bd in zip(cams, targets, depths):
            got = visible_part_mask(cam, full_now, bd, res)
            tile = np.full((res, res, 3), 255, np.uint8)
            tile[tm & ~got] = (220, 60, 50)
            tile[got & ~tm] = (60, 110, 220)
            tile[tm & got] = (40, 40, 40)
            tiles.append(tile)
        crops = []
        for tile, win in zip(tiles, windows):
            rows, cols = np.nonzero(win)
            crop = tile[rows.min(): rows.max() + 1, cols.min(): cols.max() + 1]
            k_up = max(1, 320 // max(crop.shape[:2]))
            crop = crop.repeat(k_up, axis=0).repeat(k_up, axis=1)
            pad = np.full((320, 320, 3), 255, np.uint8)
            pad[: min(320, crop.shape[0]), : min(320, crop.shape[1])] = crop[:320, :320]
            crops.append(pad)
        board = np.concatenate(crops, axis=1)  # dark = both, red = concept only, blue = part only
        # Second row: the concept itself with the fitted part's outline (cyan), for a reviewer's eye.
        over = []
        for cam, win, bd in zip(cams, windows, depths):
            concept_img = load_rgb(a.concept / f"{cam.view}.png", res).copy()
            got = visible_part_mask(cam, full_now, bd, res)
            edge = got & ~(np.roll(got, 1, 0) & np.roll(got, -1, 0) & np.roll(got, 1, 1) & np.roll(got, -1, 1))
            concept_img[edge] = (0, 230, 255)
            rows, cols = np.nonzero(win)
            crop = concept_img[rows.min(): rows.max() + 1, cols.min(): cols.max() + 1]
            k_up = max(1, 320 // max(crop.shape[:2]))
            crop = crop.repeat(k_up, axis=0).repeat(k_up, axis=1)
            pad = np.full((320, 320, 3), 255, np.uint8)
            pad[: min(320, crop.shape[0]), : min(320, crop.shape[1])] = crop[:320, :320]
            over.append(pad)
        board = np.concatenate([board, np.concatenate(over, axis=1)], axis=0)
        save_rgb(board, a.report_dir / f"{a.out.stem}_fit.png")
        (a.report_dir / f"{a.out.stem}_fit.json").write_text(json.dumps(report, indent=1))
    print("PART_FIT " + json.dumps(report))
    return 0


if __name__ == "__main__":
    if "--" in sys.argv:
        raise SystemExit(_blender_main(sys.argv[sys.argv.index("--") + 1 :]))
    if "--test" in sys.argv:
        raise SystemExit(_self_test())
    print(__doc__)
