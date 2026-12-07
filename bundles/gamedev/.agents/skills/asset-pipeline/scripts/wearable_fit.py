#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Recipe-driven, thickness-preserving fitting of solo wearables onto a rigged canonical body in REST pose.

A game repo keeps one JSON recipe per fighter (body GLB, solo-wearable folder, output folder, and one entry
per fitted part); this tool owns the fitting primitives and the binding, so a second fighter is a data file.

A part may name its own "solo_dir" (reusing another character's solo part).

Fit kinds (each part's "fit": {"kind": ...}):
  affine    centre on the bbox, then ordered ops: rot_x / rot_y / rot_z (deg), scale [x,y,z],
            fit_extent [x,y,z] (scale each axis to that size), translate [x,y,z], top_at [x,y,z_top],
            squash_below [frac, factor] (compress z below `frac` of the height by `factor`, e.g. a tail).
            Any other kind also accepts "pre_ops" (the same ops) applied to the solo part before it fits.
            Optional "clearance": {"kind": "radial"|"normal", "min": m, "max_dist": m} afterwards.
            Optional "drape": {"clearance": m, "samples": n} for a cord (braid, tail, strap): its straight
            top->bottom centreline is laid over the body like a rope (segment lengths kept, held `clearance`
            off the skin at the cord's surface, its radius measured), the mesh is re-bent along it with its cross-section intact, and a "line" chain
            follows the bend.
  cylinder  sleeve / cuff / band on a limb bone: measures the limb's curved flesh centreline and polar skin
            radius r_skin(s, theta), splits each vertex into inner wall + sculpted thickness, and wraps the
            inner wall to r_skin + clearance (lips tucked) between t_start..t_end of the bone.
  waist     belt / sash band: polar wrap around the measured waist contour; the part's lowest region at
            one azimuth (buckle ring, knot tail) stays rigid and is carried in front of the band.
  scalp     hair cap / headwrap: spherical wrap of the inner cavity onto the measured skull, hairline rim
            tucked, optional back drape over the upper back with outward-ray clearance.
  mane      generated hair sculpt with a hanging mass: placed by ops (optional "scalp" conform of the cap), then
            its hanging part is cut into azimuth sectors round a vertical "axis" below "root_z", each sector's
            centreline is laid over the body like a rope (lengths kept, held off the skin by the sector's own
            inner thickness; with "land" [y, z] it first heads for its lane on the back, the sectors
            unrolled across "max_side"; with "land_ring" [toward the shoulders, toward the back] each sector
            instead lands on the body at its own azimuth, squeezed into "ring_deg" either side of straight
            back, then falls back by "fall_back" with its lanes closing by "taper", so the side sectors lie
            over the shoulders), and every vertex is re-bent along its two nearest centrelines. "length"
            [middle, outermost] stretches the draped sectors, "front_length" the ones left as sculpted;
            "underlay" {"take", "put", "turn_deg", "thickness"} lays a flattened copy of the dense part of
            the mass behind its gappy tips. Bind it with {"kind": "mane", "root": bone, "name": n}: one
            chain per sector along the draped centreline, weights blended across neighbours so the mass
            moves without tearing; "body_reach" / "body_lean" keep hair resting between a head and high
            shoulders on the shoulder, "smooth" / "smooth_edge" relax the finished weights over a distance.
  ring      rigid hoop placed by an outside-in raycast onto the skin, oriented, and embedded by a target
            share of its vertices inside the skin.

Binds (each part's "bind"): "rigid:<Bone>", "skin:<Bone>,<Bone>" (nearest body weights, limited to those
bones), {"kind": "stripe", ...} (rigid cap + vertical stripe spring chains, e.g. headwrap tails), or
{"kind": "mane", ...} (the chains of a "mane" fit).
Spring chains ("chains"): "ring:<name>:<chains>:<bones>" (skirt panels round the root bone),
"line:<name>:<bones>" (whole part top->bottom), or {"kind": "line", "name", "bones", "top_frac"} (tail that
hangs below `top_frac` of the part's height; everything above stays on the root bone).
Bones are named acc_<name>_<chain>_<bone> and parented under the bind's first bone. With a "skin:" bind the
part's root share (what does not follow a chain) keeps the body weights under it rather than the first bone
alone, so a skirt's waistband moves with the hips and thighs it lies on.
A skirt of separate panels is {"kind": "panels", "name", "seams": [azimuth, ...], "snap": deg or [deg, ...],
"columns", "bones", "root_band", "joint_pct", "top", "centre"}: the mesh is cut along a vertical seam at each
azimuth (degrees from the front toward +X, round the vertical axis through "centre" [x, y], by default the
part's own middle: a skirt's ring, or a cape's fan from an axis in front of it; each moved up to its `snap` to
where the cut crosses the least material, a break the garment already has), each panel gets its own copy of the vertices on a cut and the cut face of a
thick shell is capped, and every panel hangs from `columns` chains of `bones` bones. A vertex follows only its
own panel's columns, so panels part instead of stretching. With "top" (a height) the mesh above it stays one
band on the root and each panel's top `root_band` of height blends onto it; without "top" the panels are cut
to the very top, and with `root_band` 0 their top edge rides their top bones alone (posed in the engine from the
limb under them, see panel_pose.py). Joints sit at the `joint_pct` percentile of their column's radius.

Every conformed part prints a FIT_AUDIT line (inner-wall gap p50/p90 in mm vs skin, skin poke-through share)
and every chain a CHAIN_AUDIT line (root->tip weight monotonicity); `--audit out.json` writes them all.

Pure numpy self-tests:   uv run wearable_fit.py --test
Compare two GLB sets:    uv run wearable_fit.py compare <dir_a> <dir_b> [--max-mm 0.1]
Fit (Blender 5.x):       Blender --background --python-exit-code 1 --python wearable_fit.py -- \\
                           fit <recipe.json> [--only name ...] [--out-dir dir] [--audit audit.json]
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))


# --- Pure numpy core ---------------------------------------------------------------------------------

def rot_x(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def rot_y(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def rot_z(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def center_zero(pts: np.ndarray) -> np.ndarray:
    return pts - 0.5 * (pts.min(0) + pts.max(0))


def apply_ops(pts: np.ndarray, ops: list[dict]) -> np.ndarray:
    """Centre on the bbox, then apply each op in order (see the module docstring)."""
    p = center_zero(pts)
    for op in ops:
        (key, val), = op.items()
        if key == "rot_x":
            p = p @ rot_x(float(val)).T
        elif key == "rot_y":
            p = p @ rot_y(float(val)).T
        elif key == "rot_z":
            p = p @ rot_z(float(val)).T
        elif key == "scale":
            v = [float(val)] * 3 if np.isscalar(val) else [float(x) for x in val]
            p = np.column_stack([p[:, 0] * v[0], p[:, 1] * v[1], p[:, 2] * v[2]])
        elif key == "fit_extent":
            s = [float(val[i]) / max(float(p[:, i].max() - p[:, i].min()), 1e-4) for i in range(3)]
            p = np.column_stack([p[:, 0] * s[0], p[:, 1] * s[1], p[:, 2] * s[2]])
        elif key == "translate":
            p = p + np.array(val, dtype=np.float64)
        elif key == "top_at":
            z_top_now = float(p[:, 2].max())
            p = p + np.array([float(val[0]), float(val[1]), float(val[2]) - z_top_now])
        elif key == "squash_below":
            z0 = float(p[:, 2].min())
            z_cut = z0 + float(val[0]) * (float(p[:, 2].max()) - z0)
            low = p[:, 2] < z_cut
            p[low, 2] = z_cut - (z_cut - p[low, 2]) * float(val[1])
        else:
            raise ValueError(f"unknown affine op {key!r}")
    return p


def smooth_grid_2d(grid: np.ndarray, iters: int = 2, periodic_cols: bool = True) -> np.ndarray:
    """Separable 3x3 binomial smoothing (periodic in azimuth columns, clamped in height rows)."""
    g = grid.copy()
    for _ in range(iters):
        r_prev = np.vstack([g[0:1], g[:-1]])
        r_next = np.vstack([g[1:], g[-1:]])
        g = 0.25 * r_prev + 0.50 * g + 0.25 * r_next
        if periodic_cols:
            c_prev = np.roll(g, 1, axis=1)
            c_next = np.roll(g, -1, axis=1)
        else:
            c_prev = np.hstack([g[:, 0:1], g[:, :-1]])
            c_next = np.hstack([g[:, 1:], g[:, -1:]])
        g = 0.25 * c_prev + 0.50 * g + 0.25 * c_next
    return g


def sample_grid_bilinear(grid: np.ndarray, s_norm: np.ndarray, th: np.ndarray, periodic_cols: bool = True) -> np.ndarray:
    """Bilinear sample grid[n_s, n_th] at s_norm in [0, 1], th in [-pi, pi]."""
    ns, nt = grid.shape
    u = np.clip(s_norm, 0.0, 1.0) * (ns - 1)
    i0 = np.floor(u).astype(np.int64)
    i1 = np.minimum(i0 + 1, ns - 1)
    fu = u - i0
    if periodic_cols:
        v = ((th + math.pi) / (2.0 * math.pi)) * nt
        j0 = np.floor(v).astype(np.int64) % nt
        j1 = (j0 + 1) % nt
        fv = v - np.floor(v)
    else:
        v = np.clip((th + math.pi) / (2.0 * math.pi), 0.0, 1.0) * (nt - 1)
        j0 = np.floor(v).astype(np.int64)
        j1 = np.minimum(j0 + 1, nt - 1)
        fv = v - j0
    g00, g01, g10, g11 = grid[i0, j0], grid[i0, j1], grid[i1, j0], grid[i1, j1]
    return (1.0 - fu) * ((1.0 - fv) * g00 + fv * g01) + fu * ((1.0 - fv) * g10 + fv * g11)


def fill_grid(grid: np.ndarray, fallback: float, rounds: int = 12) -> np.ndarray:
    """Fill NaN cells from the mean of finite 8-neighbours (periodic columns), then the fallback."""
    n_s, n_th = grid.shape
    for _ in range(rounds):
        missing = ~np.isfinite(grid)
        if not missing.any():
            break
        nxt = grid.copy()
        for i in range(n_s):
            for j in range(n_th):
                if not missing[i, j]:
                    continue
                vals = []
                for di in (-1, 0, 1):
                    ii = i + di
                    if 0 <= ii < n_s:
                        for dj in (-1, 0, 1):
                            jj = (j + dj) % n_th
                            if np.isfinite(grid[ii, jj]):
                                vals.append(grid[ii, jj])
                if vals:
                    nxt[i, j] = float(np.mean(vals))
        grid = nxt
    return np.where(np.isfinite(grid), grid, fallback)


def inner_radius_grid(s_norm: np.ndarray, th: np.ndarray, r: np.ndarray, n_s: int, n_th: int,
                      pct: float = 12.0, smooth_iters: int = 2) -> np.ndarray:
    """Smooth inner-wall radius r_inner(s, theta) of a shell: the `pct` percentile of r per (s, theta) cell."""
    grid = np.full((n_s, n_th), np.nan, dtype=np.float64)
    si = np.clip((s_norm * n_s).astype(np.int64), 0, n_s - 1)
    ti = (np.floor(((th + math.pi) / (2.0 * math.pi)) * n_th).astype(np.int64)) % n_th
    for i in range(n_s):
        for j in range(n_th):
            m = (si == i) & (ti == j)
            if m.sum() >= 3:
                grid[i, j] = float(np.percentile(r[m], pct))
    fallback = float(np.nanpercentile(grid, 25)) if np.isfinite(grid).any() else float(np.percentile(r, pct))
    return smooth_grid_2d(fill_grid(grid, fallback), iters=smooth_iters, periodic_cols=True)


def smooth_polyline(c: np.ndarray, iters: int = 3) -> np.ndarray:
    for _ in range(iters):
        c_prev = np.vstack([c[0:1], c[:-1]])
        c_next = np.vstack([c[1:], c[-1:]])
        c = 0.25 * c_prev + 0.50 * c + 0.25 * c_next
    return c


def limb_frame(u: np.ndarray, fwd_ref: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic orthonormal (e1, e2) around a bone axis `u`; e2 points away from `fwd_ref` (body front)."""
    fwd_ref = np.array([0.0, -1.0, 0.0]) if fwd_ref is None else fwd_ref
    e2 = -(fwd_ref - u * float(fwd_ref @ u))
    if np.linalg.norm(e2) < 1e-4:
        e2 = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        e2 = e2 - u * float(e2 @ u)
    e2 /= np.linalg.norm(e2)
    e1 = np.cross(e2, u)
    e1 /= np.linalg.norm(e1)
    return e1, e2


def lerp_polyline(centers: np.ndarray, s_norm: np.ndarray) -> np.ndarray:
    n_s = len(centers)
    sf = s_norm * (n_s - 1)
    i0 = np.floor(sf).astype(np.int64)
    i1 = np.minimum(i0 + 1, n_s - 1)
    frac = (sf - i0)[:, None]
    return centers[i0] * (1.0 - frac) + centers[i1] * frac


def ring_chain_weights(pts: np.ndarray, centre_xy: np.ndarray, n_chains: int, z_top: float, z_hem: float,
                       n_bones: int, root_band: float = 0.15) -> tuple[np.ndarray, np.ndarray]:
    from part_fit import ring_chain_weights as _rcw

    return _rcw(pts, centre_xy, n_chains, z_top, z_hem, n_bones, root_band)


def line_chain_weights(pts: np.ndarray, top: np.ndarray, bottom: np.ndarray, n_bones: int,
                       root_band: float = 0.08) -> tuple[np.ndarray, np.ndarray]:
    from part_fit import line_chain_weights as _lcw

    return _lcw(pts, top, bottom, n_bones, root_band)


def line_chain_weights_t(t: np.ndarray, n_bones: int, root_band: float = 0.08) -> tuple[np.ndarray, np.ndarray]:
    """Line-chain skinning from each vertex's share `t` along the chain (0 root, 1 tip)."""
    from part_fit import line_chain_weights as _lcw

    return _lcw(np.c_[np.zeros(len(t)), np.zeros(len(t)), -t], np.zeros(3), np.array([0.0, 0.0, -1.0]), n_bones, root_band)


def azimuth_deg(pts: np.ndarray, centre_xy: np.ndarray) -> np.ndarray:
    """Degrees round the vertical axis through `centre_xy`, from the front (-Y) toward +X, in (-180, 180]."""
    rel = pts[:, :2] - centre_xy
    return np.degrees(np.arctan2(rel[:, 0], -rel[:, 1]))


def _wrap_deg(a):
    return (np.asarray(a, dtype=np.float64) + 180.0) % 360.0 - 180.0


def snap_seams(face_lo: np.ndarray, face_hi: np.ndarray, face_height: np.ndarray, seams: list[float],
               snap: list[float], step: float = 1.0) -> list[float]:
    """Each nominal seam azimuth moved, by at most its `snap` degrees, to where a vertical cut crosses the least
    material: the summed height of the faces whose azimuth span [face_lo, face_hi] holds it (a span may run past
    180). A cut so follows a break the garment already has; ties keep the angle nearest the nominal one."""
    out = []
    for seam, reach in zip(seams, snap):
        offsets = np.arange(-float(reach), float(reach) + 1e-9, step) if reach > 0 else np.zeros(1)
        offsets = offsets[np.argsort(np.abs(offsets), kind="stable")]
        best, best_cost = float(seam), math.inf
        for off in offsets:
            a = float(seam) + float(off)
            rel = (a - face_lo) % 360.0
            cost = float(face_height[rel <= (face_hi - face_lo)].sum())
            if cost < best_cost - 1e-9:
                best, best_cost = a, cost
        out.append(float(_wrap_deg(best)))
    return out


def panel_spans(seams: list[float]) -> list[tuple[float, float]]:
    """(start azimuth, width) of each panel between consecutive seams, ascending; the last wraps to the first."""
    s = sorted(float(_wrap_deg(a)) for a in seams)
    return [(a, (s[(k + 1) % len(s)] - a) % 360.0 or 360.0) for k, a in enumerate(s)]


def panel_of(az: np.ndarray, seams: list[float]) -> np.ndarray:
    """Index of the panel (see `panel_spans`) that holds each azimuth."""
    s = np.array(sorted(float(_wrap_deg(a)) for a in seams))
    return (np.searchsorted(s, _wrap_deg(az), side="right") - 1) % len(s)


def panel_columns(seams: list[float], columns: int) -> np.ndarray:
    """Azimuth of every column's chain, panel by panel: `columns` evenly spaced inside each panel."""
    return np.array([float(_wrap_deg(a + (c + 0.5) / columns * width)) for a, width in panel_spans(seams)
                     for c in range(columns)])


def panel_chain_weights(az: np.ndarray, z: np.ndarray, panel: np.ndarray, seams: list[float], columns: int,
                        z_top: float, z_hem: float, n_bones: int, root_band: float = 0.15
                        ) -> tuple[np.ndarray, np.ndarray]:
    """Skinning of a skirt cut into panels: weights (V, panels * columns * n_bones) and each vertex's root share.
    A vertex follows only the columns of its own panel (`panel`, -1 for an uncut band, which stays on the root):
    it blends its panel's two nearest columns by azimuth, and takes the outermost column alone past it, so a flap
    that reaches beyond its seam under the next panel rides with its own panel. Along a column the bones blend
    by height as in `ring_chain_weights`; with `root_band` 0 a panel carries no root share at all, so its top
    edge moves with its top bones."""
    spans = panel_spans(seams)
    n = len(az)
    t = np.clip((z_top - z) / max(z_top - z_hem, 1e-6), 0.0, 1.0)
    root = 1.0 - np.clip(t / root_band, 0.0, 1.0) if root_band > 0.0 else np.zeros(n)
    root[panel < 0] = 1.0
    seg = np.clip(t * n_bones - 0.5, 0.0, n_bones - 1.0)
    b0 = np.floor(seg).astype(int)
    b1 = np.minimum(b0 + 1, n_bones - 1)
    fb = seg - b0
    w = np.zeros((n, len(spans) * columns * n_bones))
    for k, (start, width) in enumerate(spans):
        rows = np.nonzero(panel == k)[0]
        if not len(rows):
            continue
        rel = _wrap_deg(az[rows] - (start + width / 2.0)) + width / 2.0
        u = np.clip(rel / width * columns - 0.5, 0.0, columns - 1.0)
        c0 = np.floor(u).astype(int)
        c1 = np.minimum(c0 + 1, columns - 1)
        fc = u - c0
        for ci, cw in ((c0, 1.0 - fc), (c1, fc)):
            for bi, bw in ((b0[rows], 1.0 - fb[rows]), (b1[rows], fb[rows])):
                np.add.at(w, (rows, (k * columns + ci) * n_bones + bi), cw * bw * (1.0 - root[rows]))
    return w, root


def _rotation_between(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Smallest rotation taking unit vector a onto unit vector b."""
    v = np.cross(a, b)
    c = float(a @ b)
    if c < -0.999999:
        axis = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(axis) < 1e-6:
            axis = np.cross(a, [0.0, 1.0, 0.0])
        axis /= np.linalg.norm(axis)
        return 2.0 * np.outer(axis, axis) - np.eye(3)
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]], dtype=np.float64)
    return np.eye(3) + k + k @ k / (1.0 + c)


def polyline_param(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Arc-length share (0 at poly[0], 1 at poly[-1]) of each point's nearest place on the polyline."""
    seg = poly[1:] - poly[:-1]
    seg_len = np.linalg.norm(seg, axis=1)
    cum = np.r_[0.0, np.cumsum(seg_len)]
    best_d = np.full(len(pts), np.inf)
    best_t = np.zeros(len(pts))
    for i in range(len(seg)):
        u = np.clip((pts - poly[i]) @ seg[i] / max(float(seg[i] @ seg[i]), 1e-12), 0.0, 1.0)
        d = np.linalg.norm(pts - (poly[i] + u[:, None] * seg[i]), axis=1)
        closer = d < best_d
        best_d[closer] = d[closer]
        best_t[closer] = (cum[i] + u[closer] * seg_len[i]) / max(cum[-1], 1e-12)
    return best_t


def polyline_at(poly: np.ndarray, t: np.ndarray) -> np.ndarray:
    seg_len = np.linalg.norm(poly[1:] - poly[:-1], axis=1)
    cum = np.r_[0.0, np.cumsum(seg_len)] / max(float(seg_len.sum()), 1e-12)
    return np.c_[[np.interp(t, cum, poly[:, k]) for k in range(3)]].T


def drape_polyline(poly: np.ndarray, signed_fn, clear: float, passes: int = 4, hug: float = 0.0, steer=None) -> np.ndarray:
    """Lay a cord's centreline over a body like a rope: the root stays put, every segment keeps its length and
    its designed direction unless that would put it nearer the skin than `clear`, in which case it swings
    out along the skin normal. With `hug` > 0 a point that floats less than `hug` beyond `clear` is pulled
    back in to it (hair lying on a scalp or back rather than leaving it at a tangent).
    `signed_fn(q)` returns (signed distance, outward normal) or (None, None). `steer(prev_point, d)`, if given,
    returns the direction to walk from the point already laid (a cord held to a lane as it slides over the body,
    instead of following the surface into every valley). `clear` may be one distance per point."""
    out = poly.copy()
    clears = np.broadcast_to(np.asarray(clear, dtype=np.float64), (len(poly),))
    for i in range(1, len(poly)):
        clear = float(clears[i])
        length = float(np.linalg.norm(poly[i] - poly[i - 1]))
        d = (poly[i] - poly[i - 1]) / max(length, 1e-12)
        if steer is not None:
            d = np.asarray(steer(out[i - 1], d), dtype=np.float64)
            d = d / max(float(np.linalg.norm(d)), 1e-12)
        cand = out[i - 1] + length * d
        for _ in range(passes):
            sd, nrm = signed_fn(cand)
            if sd is None or clear - 1e-5 <= sd <= clear + 1e-5 or sd > clear + hug:
                break
            cand = cand + nrm * (clear - sd)
            step = cand - out[i - 1]
            cand = out[i - 1] + length * step / max(float(np.linalg.norm(step)), 1e-12)
        out[i] = cand
    return out


def stretch_polyline(poly: np.ndarray, factor: float) -> np.ndarray:
    """The polyline with every segment `factor` times as long, its first point and every direction kept."""
    return np.vstack([poly[:1], poly[0] + np.cumsum(np.diff(poly, axis=0) * float(factor), axis=0)])


def ring_landing(theta: float, land_span: float, ring_span: float, radii, axis) -> np.ndarray:
    """Where the sector at azimuth `theta` (0 straight back, toward +X positive) lands on a ring round `axis`:
    the outermost draped sector (`land_span`) lands at azimuth `ring_span`, the others in proportion, on an
    ellipse of `radii` (toward the shoulders, toward the back). Returns [x, y]."""
    phi = float(theta) / max(float(land_span), 1e-9) * float(ring_span)
    return np.array([float(axis[0]) + float(radii[0]) * math.sin(phi), float(axis[1]) + float(radii[1]) * math.cos(phi)])


def lane_steer(target: np.ndarray, landed, steps: int, pull: float, fall_back: float = 0.0, taper: float = 0.0,
               centre_x: float = 0.0, turn_steps: int = 0):
    """A `drape_polyline` steer for one strand of a mass: head straight for `target` until `landed(point)`,
    then fall, held to a lane at the x it landed on (`pull`), never forward of `fall_back` (the least
    backward share of each step, so a strand landed on a shoulder goes down the back of it), the lane
    closing on `centre_x` by `taper` of its offset between landing and tip (a mass that narrows to a point).
    `steps` is the number of segments the polyline has; over `turn_steps` of them past the landing it turns
    from the way it arrived to the fall (a thick mass bent round a sharp corner folds on the inside)."""
    target = np.asarray(target, dtype=np.float64)
    state = {"landed": False, "step": 0, "at": 0, "came": np.array([0.0, 0.0, -1.0])}

    def unit(v):
        return v / max(float(np.linalg.norm(v)), 1e-12)

    def steer(prev, d):
        state["step"] += 1
        if not state["landed"]:
            if not landed(prev):
                state["came"] = unit(target - prev)
                return target - prev
            state["landed"], state["at"] = True, state["step"]
        u = (state["step"] - state["at"]) / max(int(steps) - state["at"], 1)
        lane_x = centre_x + (target[0] - centre_x) * (1.0 - float(taper) * u)
        d = np.asarray(d, dtype=np.float64)
        fall = unit(np.array([float(pull) * (lane_x - prev[0]), max(d[1], float(fall_back)), min(d[2], -0.5)]))
        w = min((state["step"] - state["at"] + 1) / (int(turn_steps) + 1), 1.0)
        return (1.0 - w) * state["came"] + w * fall

    return steer


def rebend_cord(pts: np.ndarray, poly_old: np.ndarray, poly_new: np.ndarray) -> np.ndarray:
    """Carry every vertex from its place around `poly_old` to the same place around `poly_new`: same arc share,
    same offset, the offset turned with the centreline's tangent, so the cross-section keeps its shape."""
    t = polyline_param(pts, poly_old)
    base_old = polyline_at(poly_old, t)

    def tangents(poly):
        tg = np.gradient(poly, axis=0)
        return tg / np.maximum(np.linalg.norm(tg, axis=1, keepdims=True), 1e-12)

    seg_len = np.linalg.norm(poly_old[1:] - poly_old[:-1], axis=1)
    cum = np.r_[0.0, np.cumsum(seg_len)] / max(float(seg_len.sum()), 1e-12)
    t_old, t_new = tangents(poly_old), tangents(poly_new)
    out = np.empty_like(pts)
    for vi in range(len(pts)):
        a = np.array([np.interp(t[vi], cum, t_old[:, k]) for k in range(3)])
        b = np.array([np.interp(t[vi], cum, t_new[:, k]) for k in range(3)])
        r = _rotation_between(a / np.linalg.norm(a), b / np.linalg.norm(b))
        out[vi] = polyline_at(poly_new, np.array([t[vi]]))[0] + r @ (pts[vi] - base_old[vi])
    return out


def cord_centreline(pts: np.ndarray, samples: int) -> np.ndarray:
    """Straight centreline from the mean of the top 2.5% of vertices (by z) to the mean of the bottom 2.5%."""
    k = max(12, len(pts) // 40)
    order = np.argsort(pts[:, 2])
    top, bottom = pts[order[-k:]].mean(0), pts[order[:k]].mean(0)
    return top + np.linspace(0.0, 1.0, samples)[:, None] * (bottom - top)


def hat_weights(theta: np.ndarray, centres: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Each angle's two bracketing centres (ascending) and its linear share of each; clamped past the ends.
    Returns (i0, i1, w0, w1) with w0 + w1 = 1, so neighbouring sectors blend without a seam."""
    c = np.asarray(centres, dtype=np.float64)
    th = np.clip(theta, c[0], c[-1])
    i1 = np.clip(np.searchsorted(c, th, side="right"), 1, len(c) - 1)
    i0 = i1 - 1
    f = (th - c[i0]) / np.maximum(c[i1] - c[i0], 1e-12)
    return i0, i1, 1.0 - f, f


def sector_polylines(pts: np.ndarray, theta: np.ndarray, centres: np.ndarray, root_z: float, samples: int,
                     low_pct: float = 3.0, min_pts: int = 8) -> list[np.ndarray]:
    """Centreline of each azimuth sector of a hanging mass: the centroid of the sector's points per height band,
    from `root_z` down to the sector's low percentile, smoothed between its ends. A band too thin to trust keeps the offset of
    the band above it."""
    c = np.asarray(centres, dtype=np.float64)
    half = float(np.min(np.diff(c))) if len(c) > 1 else math.pi
    out = []
    for th_c in c:
        sel = (np.abs(theta - th_c) <= half) & (pts[:, 2] < root_z)
        sp = pts[sel]
        if len(sp) < min_pts:
            raise ValueError(f"mane sector at {math.degrees(th_c):.0f} deg holds {len(sp)} points below root_z")
        z_lo = float(np.percentile(sp[:, 2], low_pct))
        levels = np.linspace(root_z, z_lo, samples)
        band = 0.75 * abs(levels[1] - levels[0])
        poly = np.zeros((samples, 3))
        last = None
        for i, z in enumerate(levels):
            near = sp[np.abs(sp[:, 2] - z) <= band]
            if len(near) >= min_pts:
                last = near[:, :2].mean(0)
            elif last is None:
                last = sp[np.argsort(np.abs(sp[:, 2] - z))[:min_pts], :2].mean(0)
            poly[i] = [last[0], last[1], z]
        smooth = smooth_polyline(poly, 2)
        smooth[0], smooth[-1] = poly[0], poly[-1]
        out.append(smooth)
    return out


def rebend_along(pts: np.ndarray, t: np.ndarray, poly_old: np.ndarray, poly_new: np.ndarray,
                 t_new: np.ndarray | None = None) -> np.ndarray:
    """`rebend_cord` for points whose arc share `t` on `poly_old` is already known, all at once. With `t_new`
    each point is set down at that share of `poly_new` instead of its own (slid along the cord)."""
    def tangents(poly):
        tg = np.gradient(poly, axis=0)
        return tg / np.maximum(np.linalg.norm(tg, axis=1, keepdims=True), 1e-12)

    def at(poly, share):
        seg_len = np.linalg.norm(poly[1:] - poly[:-1], axis=1)
        cum = np.r_[0.0, np.cumsum(seg_len)] / max(float(seg_len.sum()), 1e-12)
        tg = tangents(poly)
        v = np.c_[[np.interp(share, cum, tg[:, k]) for k in range(3)]].T
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

    t_to = t if t_new is None else t_new
    a, b = at(poly_old, t), at(poly_new, t_to)
    x = pts - polyline_at(poly_old, t)
    v = np.cross(a, b)
    c = np.sum(a * b, axis=1, keepdims=True)
    turned = x + np.cross(v, x) + np.cross(v, np.cross(v, x)) / np.maximum(1.0 + c, 1e-6)
    return polyline_at(poly_new, t_to) + turned


def sector_shares(p: np.ndarray, axis: np.ndarray, centres: np.ndarray, polys: list[np.ndarray]) -> dict:
    """Each point's azimuth round `axis` (0 straight back, toward +X positive), its two bracketing sectors with
    their `hat_weights`, and its arc share on each of those sectors' centrelines."""
    theta = np.arctan2(p[:, 0] - axis[0], p[:, 1] - axis[1])
    i0, i1, w0, w1 = hat_weights(theta, centres)
    t0, t1 = np.zeros(len(p)), np.zeros(len(p))
    for c in range(len(centres)):
        for idx, t in ((i0, t0), (i1, t1)):
            sel = idx == c
            if sel.any():
                t[sel] = polyline_param(p[sel], polys[c])
    return {"theta": theta, "i0": i0, "i1": i1, "w0": w0, "w1": w1, "t0": t0, "t1": t1}


def rebend_mass(p: np.ndarray, sh: dict, g0: np.ndarray, g1: np.ndarray, olds: list, news: list, thick: float,
                moving: list, put0: np.ndarray | None = None, put1: np.ndarray | None = None) -> np.ndarray:
    """Carry a mass of points from its sectors' old centrelines to their new ones: each point follows its two
    sectors by shares `g0`, `g1` (`sector_shares` weights times a gate), its depth about a moving sector's
    centreline scaled by `thick`, optionally set down at arc shares `put0`, `put1` instead of its own."""
    out = p.copy()
    for c in range(len(olds)):
        for idx, t, g, put in ((sh["i0"], sh["t0"], g0, put0), (sh["i1"], sh["t1"], g1, put1)):
            sel = (idx == c) & (g > 1e-6)
            if sel.any():
                spine = polyline_at(olds[c], t[sel])
                lean = spine + thick * (p[sel] - spine) if moving[c] else p[sel]
                out[sel] += g[sel, None] * (rebend_along(lean, t[sel], olds[c], news[c], None if put is None else put[sel]) - p[sel])
    return out


def mane_underlay(carry: dict, src: np.ndarray, prm: dict) -> tuple[np.ndarray, dict]:
    """A second layer of a draped mane, for a mass whose tips hang apart and show the body between them: the
    vertices `src` (a copy of the mass between arc shares `take` [from, to]) are turned `turn_deg` round the
    axis so their locks fall between the top layer's, flattened to `thickness` of their depth, and set down
    along the draped centrelines between shares `put` [from, to], behind the thin part. Returns the copies'
    points and the fit's carry extended with them (their shares are where they now lie, so they follow the
    chains there)."""
    fit = carry["fit"]
    take, put = [float(x) for x in prm["take"]], [float(x) for x in prm["put"]]
    turn = math.radians(float(prm.get("turn_deg", 0.0)))
    ax = np.asarray(fit["axis"], dtype=np.float64)
    q = fit["placed"][src].copy()
    rel = q[:, :2] - ax
    q[:, 0] = ax[0] + rel[:, 0] * math.cos(turn) + rel[:, 1] * math.sin(turn)
    q[:, 1] = ax[1] - rel[:, 0] * math.sin(turn) + rel[:, 1] * math.cos(turn)
    sh = sector_shares(q, ax, fit["centres"], fit["olds"])
    gate = [mane_gate(sh[k], sh["theta"], fit["band"], fit["span"], fit["fade"]) for k in ("t0", "t1")]

    def slid(t):
        return put[0] + (np.clip(t, take[0], take[1]) - take[0]) / max(take[1] - take[0], 1e-9) * (put[1] - put[0])

    put0, put1 = slid(sh["t0"]), slid(sh["t1"])
    pts = rebend_mass(q, sh, sh["w0"] * gate[0], sh["w1"] * gate[1], fit["olds"], carry["polys"],
                      fit["thick"] * float(prm.get("thickness", 1.0)), carry["moving"], put0, put1)
    edge = mane_gate(np.ones(len(q)), sh["theta"], 1.0, fit["span"], fit["fade"])
    more = {"i0": sh["i0"], "i1": sh["i1"], "w0": sh["w0"], "w1": sh["w1"], "t0": put0, "t1": put1, "edge": edge,
            "owner": np.where(sh["w0"] >= sh["w1"], sh["i0"], sh["i1"])}
    out = {**carry, **{k: np.concatenate([carry[k], v]) for k, v in more.items()}}
    return pts, out


def ease_within(dist: float, reach: float) -> float:
    """1 at no distance, 0 at `reach` and beyond, eased between."""
    u = min(max(1.0 - float(dist) / max(float(reach), 1e-9), 0.0), 1.0)
    return u * u * (3.0 - 2.0 * u)


def nearer_share(dist: float, other: float, reach: float, lean: float) -> float:
    """How much a point belongs to a surface `dist` away rather than one `other` away: nothing beyond `reach`
    of it, and within that all of it unless the other surface is the nearer, none where the other's share of
    the two distances is `lean` or less, eased. With no `lean` the other surface is not weighed."""
    if lean <= 0.0:
        return ease_within(dist, reach)
    u = min(max((float(other) / max(float(dist) + float(other), 1e-9) - lean) / max(0.5 - lean, 1e-9), 0.0), 1.0)
    return ease_within(dist, reach) * u * u * (3.0 - 2.0 * u)


def mane_gate(t: np.ndarray, theta: np.ndarray, root_band: float, span: float, edge_fade: float) -> np.ndarray:
    """How much of a vertex follows its chains: nothing at a chain's root, all of it past `root_band` of the
    chain, fading back to nothing over `edge_fade` radians beyond the outermost chains (hair in front of the
    last sector stays with the cap)."""
    u = np.clip(t / max(root_band, 1e-6), 0.0, 1.0)
    e = np.clip((np.abs(theta) - span) / max(edge_fade, 1e-6), 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u) * (1.0 - e * e * (3.0 - 2.0 * e))


def mane_weights(par: dict, n_bones: int, root_band: float) -> tuple[np.ndarray, np.ndarray]:
    """Skin weights of a mane over its chains' bones from the fit's own parameters (`par`: i0, i1, w0, w1,
    t0, t1, edge, chains, and optionally moving[chains]): each vertex blends its two bracketing chains by
    `hat_weights` and runs root-to-tip along each by arc share. A chain marked not `moving` has no bones; its
    share stays on the root. Returns (W[V, moving chains * n_bones], root share[V]); every row sums to one."""
    n = len(par["i0"])
    moving = np.asarray(par.get("moving", np.ones(int(par["chains"]), dtype=bool)), dtype=bool)
    col = np.cumsum(moving) - 1
    w = np.zeros((n, int(moving.sum()) * n_bones))
    root = np.zeros(n)
    for idx, share, t in ((par["i0"], par["w0"], par["t0"]), (par["i1"], par["w1"], par["t1"])):
        lw, lroot = line_chain_weights_t(t, n_bones, root_band)
        on = moving[idx]
        follow = share * par["edge"] * on
        rows = np.nonzero(on)[0]
        for b in range(n_bones):
            np.add.at(w, (rows, col[idx[rows]] * n_bones + b), follow[rows] * lw[rows, b])
        root += follow * lroot + share - follow
    return w, root


def blend_groups(parts: list[tuple[float, dict[str, float]]]) -> dict[str, float]:
    """Weighted mean of skin-weight dicts, each normalised first; {} when nothing carries weight."""
    acc: dict[str, float] = {}
    for share, groups in parts:
        total = sum(groups.values())
        if share <= 0.0 or total <= 0.0:
            continue
        for b, g in groups.items():
            acc[b] = acc.get(b, 0.0) + share * g / total
    return acc


def weld_map(points: np.ndarray, tol: float = 1e-5) -> np.ndarray:
    """For each point, the index of the group of points that share its place (to `tol`): the copies a mesh keeps
    of one vertex along its UV seams."""
    keys = np.round(np.asarray(points, dtype=np.float64) / tol).astype(np.int64)
    return np.unique(keys, axis=0, return_inverse=True)[1].reshape(-1)


def edge_pull(points: np.ndarray, edges: np.ndarray, reach: float) -> np.ndarray:
    """How hard each edge pulls in `smooth_groups`: 1 up to `reach` long, falling with the square of the
    length beyond it, so a relaxation spreads over a distance and not over a count of edges."""
    length = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
    return np.minimum(1.0, (float(reach) / np.maximum(length, 1e-9)) ** 2)


def closed_loops(pairs: np.ndarray) -> list[list[tuple[int, int]]]:
    """The closed loops among undirected edges `pairs` (N x 2 point ids): each loop a list of (point, edge
    index) in walking order, the edge being the one that leaves that point. Only points that exactly two
    edges meet are walked through, so a border that branches or ends is left out."""
    meets: dict[int, list[int]] = {}
    for i, (a, b) in enumerate(np.asarray(pairs).tolist()):
        if a != b:
            meets.setdefault(a, []).append(i)
            meets.setdefault(b, []).append(i)
    used: set[int] = set()
    loops = []
    for start in range(len(pairs)):
        a, b = (int(x) for x in pairs[start])
        if start in used or a == b:
            continue
        loop, at, edge = [], a, start
        while edge not in used and len(meets[at]) == 2:
            used.add(edge)
            loop.append((at, edge))
            p, q = (int(x) for x in pairs[edge])
            at = q if at == p else p
            if at == a:
                loops.append(loop)
                break
            edge = next((e for e in meets.get(at, []) if e != edge), edge)
    return loops


def smooth_groups(groups: list[dict[str, float]], edges: np.ndarray, passes: int,
                  same: np.ndarray | None = None, pull: np.ndarray | None = None) -> list[dict[str, float]]:
    """Relax per-vertex weight dicts over mesh edges: each pass moves a vertex halfway to its neighbours'
    mean, so a jump in the weights between two joined vertices spreads over the mesh round it. `same`
    (`weld_map`) makes vertices that share a place one vertex: they start from their mean and end alike, so
    a seam's two sides do not part. `pull` (`edge_pull`, one per edge) weakens the long edges: on a mesh of
    uneven density a few long edges otherwise carry weights several times further than the short ones do."""
    names = sorted({b for g in groups for b in g})
    if not names or (passes <= 0 and same is None) or len(edges) == 0:
        return groups
    col = {b: i for i, b in enumerate(names)}
    a = np.zeros((len(groups), len(names)))
    for vi, g in enumerate(groups):
        total = sum(g.values())
        for b, x in g.items():
            a[vi, col[b]] = x / total if total > 0 else 0.0
    if same is not None:
        count = np.bincount(same).astype(np.float64)
        merged = np.zeros((len(count), len(names)))
        np.add.at(merged, same, a)
        a = merged / count[:, None]
        edges, first = np.unique(np.sort(same[edges], axis=1), axis=0, return_index=True)
        pull = None if pull is None else np.asarray(pull)[first]
        keep = edges[:, 0] != edges[:, 1]
        edges, pull = edges[keep], None if pull is None else pull[keep]
    e0, e1 = edges[:, 0], edges[:, 1]
    k = np.ones(len(edges)) if pull is None else np.asarray(pull, dtype=np.float64)
    deg = np.zeros(len(a))
    np.add.at(deg, e0, 1.0)
    np.add.at(deg, e1, 1.0)
    for _ in range(passes):
        acc = np.zeros_like(a)
        np.add.at(acc, e0, (a[e1] - a[e0]) * k[:, None])
        np.add.at(acc, e1, (a[e0] - a[e1]) * k[:, None])
        a = a + 0.5 * acc / np.maximum(deg[:, None], 1.0)
    if same is not None:
        a = a[same]
    return [{names[j]: float(row[j]) for j in np.nonzero(row > 1e-4)[0]} for row in a]


def stripe_chain_weights(pts: np.ndarray, chain_joints: list[np.ndarray], x_centers: np.ndarray, p: dict
                         ) -> tuple[np.ndarray, np.ndarray, list[list[int]]]:
    """Weights for vertical stripe chains under one rigid cap bone (mane, headwrap tails).

    Returns (W[V, n_chains*n_bones], root[V], per-vertex column order of assignment). A vertex inside the lock region stays on the root; others
    blend across the two nearest stripes (Gaussian in x) and ramp from root to bone 0 over `root_fade` of
    the chain, then across bones monotonically by projection along each stripe's polyline.
    """
    n_chains, n_bones = len(chain_joints), len(chain_joints[0]) - 1
    w = np.zeros((len(pts), n_chains * n_bones))
    root = np.zeros(len(pts))
    order: list[list[int]] = [[] for _ in range(len(pts))]
    lock, sigma = p["lock"], float(p.get("sigma", 0.13))
    for vi in range(len(pts)):
        q = pts[vi]
        if q[1] <= lock["y_max"] or (q[2] > lock["crown_z"] and q[1] < lock["crown_y_max"]):
            root[vi] = 1.0
            continue
        dx = x_centers - q[0]
        cw = np.exp(-0.5 * (dx / sigma) ** 2)
        top2 = np.argsort(cw)[-2:]
        cw_sum = float(cw[top2].sum())
        if cw_sum <= 1e-9:
            root[vi] = 1.0
            continue
        s_vals = []
        for ci in top2:
            j_pts = chain_joints[int(ci)]
            axis = j_pts[-1] - j_pts[0]
            s_vals.append(float(np.clip((q - j_pts[0]) @ axis / max(float(axis @ axis), 1e-9), 0.0, 1.0)))
        s_avg = sum(float(cw[ci] / cw_sum) * sv for ci, sv in zip(top2, s_vals))
        gate_y = float(np.clip((q[1] - p["gate_y0"]) / p["gate_y_span"], 0.0, 1.0))
        tm = float(np.clip(s_avg / p["root_fade"], 0.0, 1.0)) * gate_y
        if tm <= 1e-3:
            root[vi] = 1.0
            continue
        w_head = 1.0 - tm
        if w_head > 1e-4:
            root[vi] = w_head
        for ci, s_c in zip(top2, s_vals):
            c_weight = float(cw[ci] / cw_sum) * tm
            if c_weight <= 1e-4:
                continue
            seg = float(np.clip((s_c - p["seg0"]) / p["seg_span"] * (n_bones - 1), 0.0, n_bones - 1.0))
            b0 = int(math.floor(seg))
            b1 = min(b0 + 1, n_bones - 1)
            fb = seg - b0
            base = int(ci) * n_bones
            if b0 == b1:
                w[vi, base + b0] = c_weight
                order[vi].append(base + b0)
            else:
                if (1.0 - fb) * c_weight > 1e-4:
                    w[vi, base + b0] = (1.0 - fb) * c_weight
                    order[vi].append(base + b0)
                if fb * c_weight > 1e-4:
                    w[vi, base + b1] = fb * c_weight
                    order[vi].append(base + b1)
    return w, root, order


def chain_monotonic(t: np.ndarray, w_chain: np.ndarray, root: np.ndarray, bins: int = 10) -> dict:
    """Root->tip monotonicity of one chain's skinning: the weight-centroid bone index (root = -1) per bin of
    `t` (0 at the chain root, 1 at the tip) must never decrease. Returns {"ok", "levels", "worst_drop"}."""
    n_b = w_chain.shape[1]
    idx = np.arange(n_b, dtype=np.float64)
    tot = w_chain.sum(1) + root
    level = (w_chain @ idx - root) / np.maximum(tot, 1e-9)
    involved = w_chain.sum(1) > 1e-3
    levels = []
    for b in range(bins):
        m = involved & (t >= b / bins) & (t < (b + 1) / bins if b < bins - 1 else t <= 1.0)
        if m.sum() >= 3:
            levels.append(float(np.mean(level[m])))
    drops = [levels[i] - levels[i + 1] for i in range(len(levels) - 1)]
    worst = max(drops) if drops else 0.0
    return {"ok": worst <= 0.05, "levels": [round(x, 3) for x in levels], "worst_drop": round(worst, 4)}


def gap_poke_metrics(inner_gaps_mm: np.ndarray, poke_pct: float) -> dict:
    g = inner_gaps_mm if len(inner_gaps_mm) else np.array([0.0])
    return {
        "inner_gap_p50_mm": float(np.percentile(g, 50)),
        "inner_gap_p90_mm": float(np.percentile(g, 90)),
        "skin_poke_pct": float(poke_pct),
    }


# --- GLB reading (pure python) -----------------------------------------------------------------------

_COMP = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def read_glb(path: Path) -> tuple[dict, bytes]:
    b = Path(path).read_bytes()
    jlen = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20 : 20 + jlen])
    off = 20 + jlen
    blen = struct.unpack("<I", b[off : off + 4])[0] if off + 8 <= len(b) else 0
    return j, b[off + 8 : off + 8 + blen]


def glb_accessor(j: dict, binary: bytes, idx: int) -> np.ndarray:
    a = j["accessors"][idx]
    bv = j["bufferViews"][a["bufferView"]]
    fmt, size = _COMP[a["componentType"]]
    n = _NCOMP[a["type"]]
    stride = bv.get("byteStride", size * n)
    base = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    dt = np.dtype("<" + fmt)
    if stride == size * n:
        arr = np.frombuffer(binary, dt, a["count"] * n, base).reshape(a["count"], n)
    else:
        rows = [np.frombuffer(binary, dt, n, base + i * stride) for i in range(a["count"])]
        arr = np.array(rows)
    return arr.astype(np.float64)


def glb_summary(path: Path) -> dict:
    """Positions per primitive, joint names, and node count of a GLB."""
    j, binary = read_glb(path)
    pos = [glb_accessor(j, binary, p["attributes"]["POSITION"]) for m in j.get("meshes", []) for p in m["primitives"]]
    joints = [j["nodes"][i]["name"] for s in j.get("skins", []) for i in s["joints"]]
    tris = sum(j["accessors"][p["indices"]]["count"] // 3 for m in j.get("meshes", []) for p in m["primitives"])
    return {"positions": pos, "joints": joints, "tris": tris}


def compare_glbs(a: Path, b: Path) -> dict:
    sa, sb = glb_summary(a), glb_summary(b)
    if len(sa["positions"]) != len(sb["positions"]) or any(
        x.shape != y.shape for x, y in zip(sa["positions"], sb["positions"])
    ):
        return {"same_topology": False, "max_mm": float("inf"), "same_joints": sa["joints"] == sb["joints"]}
    d = max((float(np.abs(x - y).max()) if len(x) else 0.0) for x, y in zip(sa["positions"], sb["positions"]))
    return {"same_topology": True, "max_mm": d * 1000.0, "same_joints": sa["joints"] == sb["joints"],
            "tris": sa["tris"]}


def _compare_cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="wearable_fit.py compare", description="Max vertex delta between same-named GLBs")
    ap.add_argument("dir_a", type=Path)
    ap.add_argument("dir_b", type=Path)
    ap.add_argument("--max-mm", type=float, default=0.1)
    a = ap.parse_args(argv)
    names = sorted(p.name for p in a.dir_a.glob("*.glb"))
    bad = 0
    for n in names:
        other = a.dir_b / n
        if not other.exists():
            print(f"COMPARE {n:22s} MISSING in {a.dir_b}")
            bad += 1
            continue
        r = compare_glbs(a.dir_a / n, other)
        ok = r["same_topology"] and r["same_joints"] and r["max_mm"] < a.max_mm
        bad += 0 if ok else 1
        print(f"COMPARE {n:22s} max_delta={r['max_mm']:.6f}mm topology={'same' if r['same_topology'] else 'DIFF'} "
              f"joints={'same' if r['same_joints'] else 'DIFF'} -> {'OK' if ok else 'FAIL'}")
    print(f"COMPARE {'PASS' if bad == 0 else 'FAIL'}: {len(names) - bad}/{len(names)} within {a.max_mm} mm")
    return 0 if bad == 0 else 1


# --- Self-test ---------------------------------------------------------------------------------------

def _self_test() -> int:
    rng = np.random.default_rng(3)
    sr = split_root(np.array([1.0, 0.5, 0.0, 0.4]), "Hips", [{"Hips": 3.0, "LeftUpLeg": 1.0}, {"Hips": 1.0}, {"Hips": 1.0}, {}])
    assert sr == [{"Hips": 0.75, "LeftUpLeg": 0.25}, {"Hips": 0.5}, {}, {"Hips": 0.4}], sr
    assert split_root(np.array([0.6]), "Hips", None) == [{"Hips": 0.6}]
    # Ops: centre, quarter-turn, scale, top placement.
    box = np.c_[rng.uniform(0, 2, 500), rng.uniform(0, 1, 500), rng.uniform(5, 6, 500)]
    out = apply_ops(box, [{"rot_z": 90}, {"fit_extent": [0.5, 0.4, 0.3]}, {"top_at": [0.0, 0.1, 1.2]}])
    ext = out.max(0) - out.min(0)
    assert np.allclose(ext, [0.5, 0.4, 0.3], atol=1e-9) and abs(out[:, 2].max() - 1.2) < 1e-12, ext
    assert np.allclose(rot_x(90) @ [0, 1, 0], [0, 0, 1]) and np.allclose(rot_y(90) @ [0, 0, 1], [1, 0, 0])
    sq = apply_ops(box, [{"squash_below": [0.5, 0.5]}])
    assert abs(sq[:, 2].min() - (-0.25)) < 1e-2 and abs(sq[:, 2].max() - 0.5) < 1e-2, (sq[:, 2].min(), sq[:, 2].max())
    # Polar grids: a cylinder of radius 0.05 with a 3 mm shell reads back its inner wall.
    n = 6000
    th = rng.uniform(-math.pi, math.pi, n)
    s = rng.uniform(0, 1, n)
    r = 0.05 + rng.uniform(0.0, 0.003, n)
    g = inner_radius_grid(s, th, r, 8, 16, pct=5.0)
    assert np.all(np.abs(g - 0.05) < 0.0006), g.min()
    gs = sample_grid_bilinear(np.arange(12.0).reshape(3, 4), np.array([0.5]), np.array([-math.pi]))
    assert abs(gs[0] - 4.0) < 1e-9, gs
    holes = np.full((4, 6), 1.0)
    holes[1, 2] = np.nan
    assert np.isfinite(fill_grid(holes, 9.0)).all() and fill_grid(holes, 9.0)[1, 2] == 1.0
    sm = smooth_grid_2d(np.eye(5), iters=1)
    assert abs(sm.sum() - 5.0) < 1e-9
    e1, e2 = limb_frame(np.array([0.0, 0.0, -1.0]))
    assert abs(e1 @ e2) < 1e-12 and np.allclose(e2, [0, 1, 0])
    assert np.allclose(lerp_polyline(np.array([[0, 0, 0], [0, 0, 2.0]]), np.array([0.25])), [[0, 0, 0.5]])
    # Stripe chains: lock region on root, tips on the last bone, partition of unity.
    joints = [np.array([[x, 0.05, 1.0], [x, 0.10, 0.9], [x, 0.15, 0.8], [x, 0.20, 0.7]]) for x in (-0.05, 0.05)]
    pts = np.array([[0.0, -0.05, 1.0], [-0.05, 0.20, 0.7], [0.05, 0.12, 0.85]])
    prm = {"lock": {"y_max": 0.0, "crown_z": 9.0, "crown_y_max": 0.0}, "sigma": 0.05, "gate_y0": 0.0,
           "gate_y_span": 0.05, "root_fade": 0.2, "seg0": 0.1, "seg_span": 0.8}
    w, root, order = stripe_chain_weights(pts, joints, np.array([-0.05, 0.05]), prm)
    assert order[0] == [] and set(order[1]) == set(np.nonzero(w[1] > 1e-4)[0])
    assert root[0] == 1.0 and np.allclose(w.sum(1) + root, 1.0, atol=1e-3), (w.sum(1) + root)
    assert w[1, 2] > 0.5, w[1]
    # Monotonicity: a clean root->tip ramp passes, a reversed one fails.
    t = np.linspace(0, 1, 300)
    lw, lroot = line_chain_weights(np.c_[np.zeros(300), np.zeros(300), 1 - t], np.array([0, 0, 1.0]), np.zeros(3), 3)
    assert chain_monotonic(t, lw, lroot)["ok"]
    assert not chain_monotonic(t, lw[:, ::-1], lroot)["ok"]
    # Panels: seams snap to the break a skirt already has, and a vertex follows only its own panel's columns.
    assert np.allclose(azimuth_deg(np.array([[0, -1, 0], [1, 0, 0], [0, 1, 0], [-1, 0, 0.0]]), np.zeros(2)), [0, 90, 180, -90])
    lo_az = np.arange(-180.0, 180.0, 2.0)
    keep = ~((lo_az >= 68.0) & (lo_az < 74.0)) & ~((lo_az >= -112.0) & (lo_az < -108.0))
    seams = snap_seams(lo_az[keep], lo_az[keep] + 2.0, np.ones(int(keep.sum())), [-90.0, 0.0, 90.0, 180.0], [30.0, 0.0, 30.0, 0.0])
    assert 68.0 <= seams[2] <= 74.0 and -112.0 <= seams[0] <= -108.0 and seams[1] == 0.0 and seams[3] in (180.0, -180.0), seams
    spans = panel_spans([-60.0, 0.0, 60.0, 180.0])
    assert spans == [(-180.0, 120.0), (-60.0, 60.0), (0.0, 60.0), (60.0, 120.0)], spans
    assert panel_of(np.array([-170.0, -61.0, -59.0, 1.0, 59.0, 61.0, 179.0]), [-60.0, 0.0, 60.0, 180.0]).tolist() == [0, 0, 1, 2, 2, 3, 3]
    assert np.allclose(panel_columns([-60.0, 0.0, 60.0, 180.0], 3)[3:6], [-50.0, -30.0, -10.0])
    paz = np.array([-59.0, -30.0, -1.0, 5.0, 30.0, 30.0])
    pz = np.array([1.0, 0.5, 0.0, 1.0, 1.0, 0.99])
    pw, proot = panel_chain_weights(paz, pz, np.array([1, 1, 1, 1, -1, 2]), [-60.0, 0.0, 60.0, 180.0], 3, 1.0, 0.0, 3, 0.0)
    own = pw.reshape(len(paz), 4, 9).sum(2)
    assert np.allclose(own[:4, 1], 1.0) and np.allclose(own[5, 2], 1.0) and np.allclose(pw[4], 0.0), own
    assert proot.tolist() == [0.0, 0.0, 0.0, 0.0, 1.0, 0.0]
    assert abs(pw[0, 9] - 1.0) < 1e-9 and abs(pw[2, 9 + 8] - 1.0) < 1e-9 and abs(pw[1, 9 + 4] - 1.0) < 1e-9, pw[:3, 9:18]
    assert abs(pw[3, 9 + 6] - 1.0) < 1e-9, "a flap past its seam rides its own panel's outermost column"
    _, banded = panel_chain_weights(paz, pz, np.array([1, 1, 1, 1, -1, 2]), [-60.0, 0.0, 60.0, 180.0], 3, 1.0, 0.0, 3, 0.2)
    assert banded[0] == 1.0 and banded[1] == 0.0 and abs(banded[5] - 0.95) < 1e-9, banded
    rings = edge_rings([("a", "b"), ("c", "a"), ("b", "c"), ("x", "y"), ("y", "z"), ("p", "q"), ("q", "r"), ("r", "s"), ("s", "p")])
    assert sorted(sorted(r) for r in rings) == [[0, 1, 2], [5, 6, 7, 8]], rings
    # Cord drape: a straight vertical cord hanging into a sphere "chest" swings out over it, keeps its length,
    # and a vertex keeps its offset from the centreline.
    chest_c, chest_r = np.array([0.0, -0.2, 0.5]), 0.25

    def sphere_sd(q):
        d = q - chest_c
        n = float(np.linalg.norm(d))
        return n - chest_r, d / n

    straight = np.c_[np.zeros(21), np.full(21, -0.3), np.linspace(1.0, 0.2, 21)]
    draped = drape_polyline(straight, sphere_sd, 0.02)
    assert np.allclose(draped[0], straight[0])
    assert all(sphere_sd(q)[0] >= 0.02 - 1e-4 for q in draped), min(sphere_sd(q)[0] for q in draped)
    lens = lambda p: np.linalg.norm(p[1:] - p[:-1], axis=1)
    assert np.allclose(lens(draped), lens(straight), atol=1e-9)
    # Hug: a cord leaving a sphere at a tangent is pulled back onto it while it floats within reach.
    tangent = np.c_[np.linspace(0.0, 0.3, 13), np.full(13, -0.2), np.full(13, 0.5 + chest_r + 0.02)]
    hugged = drape_polyline(tangent, sphere_sd, 0.02, hug=0.05)
    gaps = np.array([sphere_sd(q)[0] for q in hugged])
    assert np.all(np.abs(gaps - 0.02) < 2e-3), gaps
    free = np.array([sphere_sd(q)[0] for q in drape_polyline(tangent, sphere_sd, 0.02)])
    assert free[-1] > 0.1 and np.allclose(lens(hugged), lens(tangent), atol=1e-9), free
    tube = np.r_[straight + [0.01, 0.0, 0.0], straight - [0.01, 0.0, 0.0]]
    bent = rebend_cord(tube, straight, draped)
    centre = polyline_at(draped, polyline_param(tube, straight))
    assert np.allclose(np.linalg.norm(bent - centre, axis=1), 0.01, atol=1e-6)
    assert np.allclose(polyline_param(straight, straight), np.linspace(0, 1, 21), atol=1e-9)
    # Mane: sectors blend without a seam, centrelines follow the mass, a re-bend keeps offsets, weights sum to one.
    cs = np.radians([-90.0, 0.0, 90.0])
    i0, i1, w0, w1 = hat_weights(np.radians([-120.0, -45.0, 0.0, 30.0, 200.0]), cs)
    assert np.allclose(w0 + w1, 1.0) and list(i0) == [0, 0, 1, 1, 1] and np.allclose(w0, [1.0, 0.5, 1.0, 2 / 3, 0.0])
    zz = rng.uniform(0.0, 1.0, 9000)
    aa = rng.uniform(-math.pi / 2, math.pi / 2, 9000)
    rr = 0.2 + 0.1 * (1.0 - zz) + rng.uniform(-0.01, 0.01, 9000)
    bell = np.c_[rr * np.sin(aa), rr * np.cos(aa), zz]
    polys = sector_polylines(bell, aa, np.radians([-45.0, 0.0, 45.0]), 1.0, 12)
    assert abs(polys[1][0, 2] - 1.0) < 1e-9 and polys[1][-1, 2] < 0.1 and np.all(np.abs(polys[1][:, 0]) < 0.02)
    assert polys[1][-1, 1] > polys[1][0, 1] + 0.05 and polys[2][-1, 0] > 0.1, polys[1]
    tt = polyline_param(tube, straight)
    assert np.allclose(rebend_along(tube, tt, straight, draped), bent, atol=1e-9)
    assert np.allclose(rebend_along(tube, tt, straight, straight), tube, atol=1e-12)
    long = stretch_polyline(np.array([[0.0, 0.0, 0.0], [0.0, 0.0, -1.0], [1.0, 0.0, -1.0]]), 1.5)
    assert np.allclose(long, [[0.0, 0.0, 0.0], [0.0, 0.0, -1.5], [1.5, 0.0, -1.5]]), long
    assert np.allclose(ring_landing(0.0, math.radians(90), math.radians(60), [0.3, 0.4], [0.0, -0.1]), [0.0, 0.3])
    side = ring_landing(math.radians(90), math.radians(90), math.radians(60), [0.3, 0.4], [0.0, -0.1])
    assert np.allclose(side, [0.3 * math.sin(math.radians(60)), -0.1 + 0.4 * 0.5]), side

    def table_sd(q):
        return float(q[2]), np.array([0.0, 0.0, 1.0])

    strand = np.c_[np.zeros(21), np.zeros(21), np.linspace(0.5, -0.5, 21)]
    goal = np.array([0.3, 0.1, 0.02])
    laid = drape_polyline(strand, table_sd, 0.02, steer=lane_steer(
        goal, lambda q: q[0] >= goal[0] or q[2] <= goal[2], 20, 2.0, fall_back=1.0, taper=0.5))
    assert np.allclose(np.linalg.norm(np.diff(laid, axis=0), axis=1), 0.05), "a steered strand keeps its length"
    assert laid[:, 2].min() > 0.02 - 1e-4 and abs(laid[-1, 2] - 0.02) < 1e-3, laid[-1]
    assert laid[-1, 1] > 0.3 and np.all(np.diff(laid[8:, 1]) > 0.0), "past its landing it runs back along the table"
    assert 0.12 < laid[-1, 0] < 0.3 and laid[:, 0].max() > 0.27, ("its lane closes on the middle", laid[-1], laid[:, 0].max())
    drop = np.c_[np.zeros(11), np.full(11, 0.2), np.linspace(1.0, 0.0, 11)]
    swung = np.c_[np.zeros(11), 0.2 + np.linspace(0.0, 1.0, 11), np.ones(11)]
    moved = rebend_along(np.array([[0.05, 0.2, 0.75]]), np.array([0.25]), drop, swung, np.array([0.5]))
    assert np.allclose(moved, [[0.05, 0.7, 1.0]], atol=1e-6), ("slid along the cord, its offset across it kept", moved)
    cs2 = np.radians([-45.0, 0.0, 45.0])
    olds2 = [np.c_[np.full(11, 0.2 * math.sin(a)), np.full(11, 0.2 * math.cos(a)), np.linspace(1.0, 0.0, 11)] for a in cs2]
    news2 = [o + np.array([0.0, 0.3, 0.0]) for o in olds2]
    mass = np.array([[0.0, 0.25, 0.9], [0.0, 0.25, 0.6], [0.02, 0.22, 0.3]])
    msh = sector_shares(mass, np.zeros(2), cs2, olds2)
    assert np.allclose(msh["t0"][:2], [0.1, 0.4]) or np.allclose(msh["t1"][:2], [0.1, 0.4]), msh
    ones = np.ones(3)
    assert np.allclose(rebend_mass(mass, msh, msh["w0"], msh["w1"], olds2, news2, 1.0, [True] * 3), mass + [0.0, 0.3, 0.0])
    carry2 = {"polys": news2, "moving": [True] * 3, **{key: msh[key] for key in ("i0", "i1", "w0", "w1", "t0", "t1")},
              "edge": ones, "owner": np.where(msh["w0"] >= msh["w1"], msh["i0"], msh["i1"]),
              "fit": {"placed": mass, "olds": olds2, "centres": cs2, "axis": np.zeros(2), "span": math.radians(45),
                      "band": 0.05, "fade": math.radians(15), "thick": 1.0}}
    under_pts, carry3 = mane_underlay(carry2, np.array([0, 1]), {"take": [0.1, 0.4], "put": [0.5, 0.8], "thickness": 0.5})
    assert np.allclose(under_pts[:, 2], [0.5, 0.2]) and np.allclose(under_pts[:, 1], 0.2 + 0.3 + 0.025), ("laid lower and flatter", under_pts)
    assert len(carry3["t0"]) == 5 and np.allclose(sorted(set(np.round(np.r_[carry3["t0"][3:], carry3["t1"][3:]], 6)))[-2:], [0.5, 0.8]), carry3["t0"]
    seam = weld_map(np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]]))
    assert seam[1] == seam[2] and len(set(seam.tolist())) == 3
    sewn = smooth_groups([{"a": 1.0}, {"a": 1.0}, {"b": 1.0}, {"b": 1.0}], np.array([[0, 1], [2, 3]]), 1, seam)
    assert sewn[1] == sewn[2] and abs(sewn[1]["a"] - 0.5) < 1e-9 and sewn[0]["a"] > sewn[3].get("a", 0.0) > 0.0, sewn
    assert nearer_share(0.01, 0.05, 0.08, 0.25) == ease_within(0.01, 0.08) and nearer_share(0.05, 0.01, 0.08, 0.25) == 0.0
    assert nearer_share(0.09, 0.2, 0.08, 0.25) == 0.0 and nearer_share(0.02, 0.02, 0.08, 0.25) == ease_within(0.02, 0.08)
    assert 0.0 < nearer_share(0.03, 0.02, 0.08, 0.25) < ease_within(0.03, 0.08) == nearer_share(0.03, 0.02, 0.08, 0.0)
    assert ease_within(0.0, 0.05) == 1.0 and ease_within(0.05, 0.05) == 0.0 and abs(ease_within(0.025, 0.05) - 0.5) < 1e-9
    g = mane_gate(np.array([0.0, 0.05, 0.5, 0.5]), np.radians([0.0, 0.0, 0.0, 170.0]), 0.1, math.radians(150), math.radians(15))
    assert g[0] == 0.0 and 0.0 < g[1] < 1.0 and g[2] == 1.0 and g[3] == 0.0, g
    par = {"chains": 3, "i0": i0, "i1": i1, "w0": w0, "w1": w1, "t0": np.array([0.0, 0.5, 1.0, 0.3, 0.9]),
           "t1": np.array([0.0, 0.5, 1.0, 0.3, 0.9]), "edge": np.array([1.0, 1.0, 1.0, 1.0, 0.0])}
    mix = blend_groups([(0.75, {"a": 2.0}), (0.25, {"a": 1.0, "b": 1.0}), (0.0, {"c": 1.0}), (1.0, {})])
    assert abs(mix["a"] - 0.875) < 1e-12 and abs(mix["b"] - 0.125) < 1e-12 and "c" not in mix, mix
    relaxed = smooth_groups([{"a": 1.0}, {"a": 1.0}, {"b": 1.0}, {"b": 1.0}, {"b": 1.0}], np.array([[0, 1], [1, 2], [2, 3]]), 40)
    ring = closed_loops(np.array([[0, 1], [1, 2], [2, 0], [5, 6], [6, 7], [8, 9], [9, 10], [10, 8], [10, 11]]))
    assert len(ring) == 1 and [k for k, _ in ring[0]] == [0, 1, 2] and [e for _, e in ring[0]] == [0, 1, 2]
    line = np.array([[0.0, 0, 0], [0.005, 0, 0], [0.055, 0, 0], [0.06, 0, 0]])
    link = np.array([[0, 1], [1, 2], [2, 3]])
    assert np.allclose(edge_pull(line, link, 0.005), [1.0, 0.01, 1.0])
    far = smooth_groups([{"a": 1.0}, {"a": 1.0}, {"b": 1.0}, {"b": 1.0}], link, 20, None, edge_pull(line, link, 0.005))
    near = smooth_groups([{"a": 1.0}, {"a": 1.0}, {"b": 1.0}, {"b": 1.0}], link, 20)
    assert far[1].get("b", 0.0) < 0.1 < 0.4 < near[1]["b"] and abs(sum(far[1].values()) - 1.0) < 1e-9
    assert abs(relaxed[1]["a"] - relaxed[2]["a"]) < 0.05 and relaxed[4] == {"b": 1.0}, relaxed
    assert all(abs(sum(g.values()) - 1.0) < 1e-6 for g in relaxed)
    still = mane_weights({**par, "moving": [True] * (int(par["chains"]) - 1) + [False]}, 4, 0.1)
    assert still[0].shape[1] == (int(par["chains"]) - 1) * 4 and np.allclose(still[0].sum(1) + still[1], 1.0)
    assert np.all(still[1][(par["i0"] == int(par["chains"]) - 1) & (par["w0"] > 0.999)] > 0.999)
    mw, mroot = mane_weights(par, 4, 0.1)
    assert np.allclose(mw.sum(1) + mroot, 1.0) and mroot[0] == 1.0 and mroot[4] == 1.0 and mroot[2] == 0.0
    assert mw[2, 4 + 3] == 1.0 and np.count_nonzero(mw[1]) == 4, mw[1]
    m = gap_poke_metrics(np.array([1.0, 2.0, 3.0]), 0.5)
    assert m["inner_gap_p50_mm"] == 2.0 and m["skin_poke_pct"] == 0.5
    # GLB reader round-trip on a hand-made two-vertex buffer.
    import tempfile

    pos = np.array([[0, 0, 0], [1, 2, 3]], np.float32).tobytes() + np.array([0, 1, 1], np.uint16).tobytes() + b"\0\0"
    gj = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": len(pos)}],
          "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 24}, {"buffer": 0, "byteOffset": 24, "byteLength": 6}],
          "accessors": [{"bufferView": 0, "componentType": 5126, "count": 2, "type": "VEC3"},
                        {"bufferView": 1, "componentType": 5123, "count": 3, "type": "SCALAR"}],
          "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}], "nodes": []}
    js = json.dumps(gj).encode()
    js += b" " * (-len(js) % 4)
    glb = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(pos))
    glb += struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(pos), 0x004E4942) + pos
    with tempfile.TemporaryDirectory() as td:
        fa, fb = Path(td) / "a.glb", Path(td) / "b.glb"
        fa.write_bytes(glb)
        fb.write_bytes(glb)
        sm2 = glb_summary(fa)
        assert np.allclose(sm2["positions"][0][1], [1, 2, 3]) and sm2["tris"] == 1
        assert compare_glbs(fa, fb)["max_mm"] == 0.0
    print("WEARABLE_FIT TEST PASS")
    return 0


# --- Blender side ------------------------------------------------------------------------------------

class Body:
    """The canonical body in exact REST pose: armature, mesh, bone prefix, world bone heads/tails, BVH."""

    def __init__(self, path: Path):
        import bpy
        from mathutils.bvhtree import BVHTree

        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(path))
        arm = [o for o in bpy.data.objects if o.type == "ARMATURE"][0]
        # glTF imports with an active action at frame 1; force the bind pose.
        arm.data.pose_position = "REST"
        if arm.animation_data:
            arm.animation_data.action = None
        bpy.context.view_layer.update()
        body = max(
            [o for o in bpy.data.objects if o.type == "MESH" and "icosphere" not in o.name.lower()],
            key=lambda o: len(o.data.polygons),
        )
        prefix = ""
        for b in arm.data.bones:
            if ":" in b.name:
                prefix = b.name.split(":")[0] + ":"
                break
        self.arm, self.obj, self.prefix = arm, body, prefix
        self.bones = {
            b.name.split(":")[-1]: (
                np.array(arm.matrix_world @ b.head_local, dtype=np.float64),
                np.array(arm.matrix_world @ b.tail_local, dtype=np.float64),
            )
            for b in arm.data.bones
        }
        deps = bpy.context.evaluated_depsgraph_get()
        ev = body.evaluated_get(deps)
        me = ev.to_mesh()
        mat = ev.matrix_world
        verts = [mat @ v.co for v in me.vertices]
        polys = [tuple(p.vertices) for p in me.polygons]
        self.pts = np.array([[v.x, v.y, v.z] for v in verts], dtype=np.float64)
        self.bvh = BVHTree.FromPolygons(verts, polys)
        ev.to_mesh_clear()


def import_solo(path: Path):
    import bpy

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(path))
    added = [o for o in bpy.data.objects if o not in before]
    mesh = max([o for o in added if o.type == "MESH"], key=lambda o: len(o.data.polygons))
    for o in added:
        if o != mesh:
            bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return mesh


def part_pts(obj) -> np.ndarray:
    return np.array([obj.matrix_world @ v.co for v in obj.data.vertices], dtype=np.float64)


def set_world_pts(obj, pts: np.ndarray) -> None:
    inv = np.linalg.inv(np.array(obj.matrix_world, dtype=np.float64))
    local = pts @ inv[:3, :3].T + inv[:3, 3]
    obj.data.vertices.foreach_set("co", local.astype(np.float32).ravel())
    obj.data.update()


def duplicate_faces(obj, keep: np.ndarray) -> np.ndarray:
    """Copy every face of `obj` whose vertices are all in the mask `keep` (UVs and all), the copies' vertices
    appended after the existing ones; returns the source vertex index of each new vertex. Where the mask cut
    a closed shell open, the copy's cut is capped with triangles (each cap corner takes the UV its vertex already has), so
    the copy adds no open border to a watertight mesh. A cut edge is one no other copied edge shares its two
    places with: a mesh split along its UV seams has a twin for every seam edge that is not a cut."""
    import bmesh

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    n0 = len(bm.verts)
    faces = [f for f in bm.faces if all(keep[v.index] for v in f.verts)]
    made = bmesh.ops.duplicate(bm, geom=faces)
    bm.verts.index_update()
    src = np.full(len(bm.verts) - n0, -1, dtype=int)
    for a, b in made["vert_map"].items():
        if a.index < n0 <= b.index:
            src[b.index - n0] = a.index
    if (src < 0).any():
        raise RuntimeError("duplicate_faces: a copied vertex has no source")
    cut = [e for e in bm.edges if len(e.link_faces) == 1 and all(v.index >= n0 for v in e.verts)]
    if cut:
        pairs = weld_map(np.array([v.co[:] for e in cut for v in e.verts])).reshape(-1, 2)
        _, back, count = np.unique(np.sort(pairs, axis=1), axis=0, return_inverse=True, return_counts=True)
        lone = count[back.reshape(-1)] == 1
        cut, pairs = [e for e, keep_e in zip(cut, lone) if keep_e], pairs[lone]
        uv = bm.loops.layers.uv.active
        caps = []
        for loop in closed_loops(pairs):
            corners = []
            for k, e_i in loop:
                e = cut[e_i]
                corners.append(e.verts[0] if pairs[e_i, 0] == k else e.verts[1])
            first = cut[loop[0][1]]
            beside = first.link_faces[0]
            along = next(l for l in beside.loops if l.edge == first)
            if along.vert == corners[0]:
                corners.reverse()
            if len(set(corners)) < 3:
                continue
            try:
                cap = bm.faces.new(corners)
            except ValueError:
                continue
            cap.material_index, cap.smooth = beside.material_index, beside.smooth
            for l in cap.loops:
                own = next((o for o in l.vert.link_loops if o.face != cap), None)
                if uv is not None and own is not None:
                    l[uv].uv = own[uv].uv
            caps.append(cap)
        if caps:
            bmesh.ops.triangulate(bm, faces=caps)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return src


def skin_polar_grid(bvh, centers: np.ndarray, e1: np.ndarray, e2: np.ndarray, n_th: int, max_r: float,
                    smooth_iters: int = 2, min_r: float = 0.015) -> np.ndarray:
    """Outer skin radius r_skin(s, theta) around each centreline point, by inward raycasts from max_r."""
    from mathutils import Vector

    n_s = len(centers)
    grid = np.full((n_s, n_th), np.nan, dtype=np.float64)
    angles = np.linspace(-math.pi, math.pi, n_th, endpoint=False) + (math.pi / n_th)
    for i in range(n_s):
        c = centers[i]
        for j, a in enumerate(angles):
            d_out = math.cos(a) * e1 + math.sin(a) * e2
            loc, _, _, dist = bvh.ray_cast(Vector(c + d_out * max_r), Vector(-d_out), max_r * 0.96)
            if loc is not None:
                r_hit = max_r - float(dist)
                if min_r < r_hit < max_r * 0.96:
                    grid[i, j] = r_hit
    fallback = float(np.nanmedian(grid)) if np.isfinite(grid).any() else 0.12
    return smooth_grid_2d(fill_grid(grid, fallback), iters=smooth_iters, periodic_cols=True)


def _signed_to_skin(bvh, q: np.ndarray, max_dist: float):
    from mathutils import Vector

    pw = Vector(q)
    loc, nrm, _, dist = bvh.find_nearest(pw)
    if loc is None or dist > max_dist:
        return None, None
    return float((pw - loc).dot(nrm)), np.array([nrm.x, nrm.y, nrm.z])


def wrap_cylinder(pts: np.ndarray, body: Body, bone: str, t_start: float, t_end: float, clearance: float = 0.003,
                  lip_tuck: float = -0.002, max_limb_r: float = 0.175, yaw_around_bone_deg: float = 0.0,
                  lip_frac: float = 0.08, flip: str = "auto") -> tuple[np.ndarray, dict]:
    """Thickness-preserving polar wrap of a solo sleeve (axis on local Z) onto a curved limb segment."""
    bvh, body_pts = body.bvh, body.pts
    head, tail = body.bones[bone]
    p = pts - pts.mean(0)
    # Wider end goes proximal (head = -Z in the sleeve frame, distal = +Z).
    r_top = np.percentile(np.linalg.norm(p[p[:, 2] > p[:, 2].max() * 0.50, :2], axis=1), 80)
    r_bot = np.percentile(np.linalg.norm(p[p[:, 2] < p[:, 2].min() * 0.50, :2], axis=1), 80)
    if (flip == "auto" and r_top > r_bot) or flip == "yes":
        p = p @ rot_x(180.0).T
    p = p @ rot_z(yaw_around_bone_deg).T

    axis = tail - head
    L = float(np.linalg.norm(axis))
    u = axis / L
    e1, e2 = limb_frame(u)

    n_s, n_th = 24, 48
    s_grid = np.linspace(t_start, t_end, n_s)
    rel_b = body_pts - head
    proj_b = rel_b @ u
    perp_b = rel_b - np.outer(proj_b, u)
    perp_r = np.linalg.norm(perp_b, axis=1)
    centers = np.zeros((n_s, 3), dtype=np.float64)
    slice_half = 0.5 * (t_end - t_start) * L / max(n_s - 1, 1) * 1.8
    for i, ts in enumerate(s_grid):
        z_c = ts * L
        m = (np.abs(proj_b - z_c) <= max(slice_half, 0.025)) & (perp_r < max_limb_r)
        if m.sum() >= 8:
            centers[i] = head + u * z_c + e1 * float(np.median(perp_b[m] @ e1)) + e2 * float(np.median(perp_b[m] @ e2))
        else:
            centers[i] = head + u * z_c
    centers = smooth_polyline(centers, 3)
    # One smoothing pass keeps sharp shin-crest / tendon ridges (no poke-through).
    r_skin_grid = skin_polar_grid(bvh, centers, e1, e2, n_th=n_th, max_r=max_limb_r, smooth_iters=1)

    z_min, z_max = float(p[:, 2].min()), float(p[:, 2].max())
    s_norm = np.clip((p[:, 2] - z_min) / max(z_max - z_min, 1e-4), 0.0, 1.0)
    th = np.arctan2(p[:, 1], p[:, 0])
    r_local = np.linalg.norm(p[:, :2], axis=1)
    thick_scale = float(np.median(r_skin_grid)) / max(float(np.percentile(r_local, 35)), 1e-4)
    r_inner_v = sample_grid_bilinear(inner_radius_grid(s_norm, th, r_local, 18, 36, 12.0, 2), s_norm, th)
    thickness_world = np.maximum(r_local - r_inner_v, 0.0) * thick_scale

    r_skin_v = sample_grid_bilinear(r_skin_grid, s_norm, th)
    edge_dist = np.minimum(s_norm, 1.0 - s_norm)
    lip_blend = np.clip((lip_frac - edge_dist) / lip_frac, 0.0, 1.0)
    local_clear = clearance * (1.0 - lip_blend) + lip_tuck * lip_blend
    r_new = r_skin_v + local_clear + thickness_world
    c_v = lerp_polyline(centers, s_norm)
    out = c_v + np.outer(r_new * np.cos(th), e1) + np.outer(r_new * np.sin(th), e2)

    # Exact-skin floor along each vertex's radial direction (residual bone-ridge pokes).
    for vi in range(len(out)):
        signed, _ = _signed_to_skin(bvh, out[vi], 0.08)
        if signed is None:
            continue
        min_c = max(clearance * 0.65, 0.006) if edge_dist[vi] > 0.06 else max(lip_tuck, 0.002)
        if signed < min_c:
            out[vi] += (np.cos(th[vi]) * e1 + np.sin(th[vi]) * e2) * (min_c - signed)
            r_new[vi] += min_c - signed

    is_inner = (r_local - r_inner_v) < np.percentile(r_local - r_inner_v, 25)
    inner_gaps_mm = (r_new[is_inner] - r_skin_v[is_inner]) * 1000.0
    r_outer_grid = inner_radius_grid(s_norm, th, r_new, 18, 36, 92.0, 1)
    b_in = (proj_b >= (t_start + 0.05) * L) & (proj_b <= (t_end - 0.05) * L) & (perp_r < max_limb_r)
    poke_pct = 0.0
    if b_in.any():
        bs = np.clip((proj_b[b_in] / L - t_start) / max(t_end - t_start, 1e-4), 0.0, 1.0)
        bd = body_pts[b_in] - lerp_polyline(centers, bs)
        b_th = np.arctan2(bd @ e2, bd @ e1)
        b_r = np.sqrt((bd @ e1) ** 2 + (bd @ e2) ** 2)
        poke_pct = float((b_r > sample_grid_bilinear(r_outer_grid, bs, b_th) + 0.002).mean() * 100.0)
    return out, gap_poke_metrics(inner_gaps_mm, poke_pct)


def wrap_waist(pts: np.ndarray, body: Body, z_center: float, height: float, clearance: float = 0.005,
               rigid_low_pct: float = 4.0, band_low_pct: float = 14.0, rigid_azimuth_deg: float = -90.0,
               rigid_half_angle_deg: float = 32.0, rigid_offset: float = 0.046, slice_half_x: float = 0.42,
               floor: float = 0.005, rigid_yaw_deg: float = 0.0, ray_max_r: float = 0.45) -> tuple[np.ndarray, dict]:
    """Polar wrap of a band round the measured waist; the lowest region (buckle ring, knot, tail) is turned to
    `rigid_azimuth_deg` (-90 = body front, -Y) and carried rigidly in front of the band. Skin rays start
    `ray_max_r` out; keep it inside the arms when they hang beside the band (A-pose forearms at waist height)."""
    bvh, body_pts = body.bvh, body.pts
    p = center_zero(pts)
    low_pts = p[p[:, 2] < np.percentile(p[:, 2], rigid_low_pct)]
    b_dir = low_pts[:, :2].mean(0)
    cur_ang = math.degrees(math.atan2(b_dir[1], b_dir[0]))
    p = p @ rot_z(rigid_azimuth_deg - cur_ang + rigid_yaw_deg).T
    az = math.radians(rigid_azimuth_deg)

    strap_mask = p[:, 2] > np.percentile(p[:, 2], band_low_pct)
    strap_z_min = float(np.percentile(p[strap_mask, 2], 2))
    strap_z_max = float(np.percentile(p[strap_mask, 2], 98))
    scale_z = height / max(strap_z_max - strap_z_min, 1e-4)
    z_strap_mid = 0.5 * (strap_z_min + strap_z_max)
    z_world = (p[:, 2] - z_strap_mid) * scale_z + z_center

    n_s, n_th = 20, 64
    z_lo, z_hi = z_center - 0.65 * height, z_center + 0.65 * height
    centers = np.zeros((n_s, 3), dtype=np.float64)
    for i, z in enumerate(np.linspace(z_lo, z_hi, n_s)):
        m = (np.abs(body_pts[:, 2] - z) < 0.025) & (np.abs(body_pts[:, 0]) < slice_half_x)
        if m.sum() >= 12:
            centers[i] = [0.5 * (float(body_pts[m, 0].min()) + float(body_pts[m, 0].max())),
                          0.5 * (float(body_pts[m, 1].min()) + float(body_pts[m, 1].max())), z]
        else:
            centers[i] = [0.0, 0.035, z]
    centers = smooth_polyline(centers, 3)
    e1, e2 = np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
    r_skin_grid = skin_polar_grid(bvh, centers, e1, e2, n_th=n_th, max_r=ray_max_r, smooth_iters=1)

    s_norm = np.clip((z_world - z_lo) / max(z_hi - z_lo, 1e-4), 0.0, 1.0)
    th = np.arctan2(p[:, 1], p[:, 0])
    r_local = np.linalg.norm(p[:, :2], axis=1)
    thick_scale = float(np.median(r_skin_grid)) / max(float(np.percentile(r_local[strap_mask], 20)), 1e-4)
    r_inner_grid = inner_radius_grid(s_norm[strap_mask], th[strap_mask], r_local[strap_mask], 12, 48, 12.0, 2)
    r_inner_v = sample_grid_bilinear(r_inner_grid, s_norm, th)
    thickness_world = np.maximum(r_local - r_inner_v, 0.0) * thick_scale
    r_skin_v = sample_grid_bilinear(r_skin_grid, s_norm, th)
    r_new = r_skin_v + clearance + thickness_world
    c_v = lerp_polyline(centers, s_norm)
    out = np.column_stack([c_v[:, 0] + r_new * np.cos(th), c_v[:, 1] + r_new * np.sin(th), z_world])

    ang_from = np.abs(np.angle(np.exp(1j * (th - az))))
    strap_h = strap_z_max - strap_z_min
    is_rigid = (p[:, 2] < strap_z_min + 0.06 * strap_h) & (ang_from < math.radians(rigid_half_angle_deg))
    if is_rigid.any():
        skin_r = float(sample_grid_bilinear(r_skin_grid, np.array([0.45]), np.array([az]))[0])
        c_mid = centers[n_s // 2]
        ring_p = p[is_rigid] * thick_scale
        ring_p[:, 2] = z_world[is_rigid]
        if rigid_azimuth_deg == -90.0:
            ring_p[:, 1] += (c_mid[1] - (skin_r + clearance + rigid_offset)) - float(np.percentile(ring_p[:, 1], 50))
        else:
            d = np.array([math.cos(az), math.sin(az)])
            target = float(c_mid[:2] @ d) + skin_r + clearance + rigid_offset
            ring_p[:, :2] += d * (target - float(np.percentile(ring_p[:, :2] @ d, 50)))
        t_ring = np.clip((strap_z_min + 0.06 * strap_h - p[is_rigid, 2]) / (0.08 * strap_h), 0.0, 1.0)
        out[is_rigid] = out[is_rigid] * (1.0 - t_ring[:, None]) + ring_p * t_ring[:, None]

    for vi in range(len(out)):
        if is_rigid[vi]:
            continue
        signed, _ = _signed_to_skin(bvh, out[vi], 0.08)
        if signed is not None and signed < floor:
            out[vi, 0] += math.cos(th[vi]) * (floor - signed)
            out[vi, 1] += math.sin(th[vi]) * (floor - signed)
            r_new[vi] += floor - signed

    is_inner = strap_mask & ((r_local - r_inner_v) < np.percentile(r_local[strap_mask] - r_inner_v[strap_mask], 25))
    inner_gaps_mm = (r_new[is_inner] - r_skin_v[is_inner]) * 1000.0
    r_outer_grid = inner_radius_grid(s_norm[strap_mask], th[strap_mask], r_new[strap_mask], 12, 48, 92.0, 1)
    b_in = ((body_pts[:, 2] >= z_center - 0.42 * height) & (body_pts[:, 2] <= z_center + 0.42 * height)
            & (np.abs(body_pts[:, 0]) < slice_half_x))
    poke_pct = 0.0
    if b_in.any():
        bs = np.clip((body_pts[b_in, 2] - z_lo) / max(z_hi - z_lo, 1e-4), 0.0, 1.0)
        bd = body_pts[b_in] - lerp_polyline(centers, bs)
        outer_lim = sample_grid_bilinear(r_outer_grid, bs, np.arctan2(bd[:, 1], bd[:, 0]))
        poke_pct = float((np.hypot(bd[:, 0], bd[:, 1]) > outer_lim + 0.002).mean() * 100.0)
    m = gap_poke_metrics(inner_gaps_mm, poke_pct)
    m["rigid_verts"] = int(is_rigid.sum())
    return out, m


SCALP_DEFAULTS = {
    "n_el": 20, "n_az": 48, "el_lo": -0.35, "max_r": 0.28, "hit_min": 0.04, "hit_max": 0.24, "fallback_r": 0.135,
    "cap_y_max": 0.08, "inner_pct": 10.0, "lock_thick_min": -0.005,
    "crown_y0": 0.06, "crown_y_span": 0.14, "crown_z_span": 0.12,
    "rim_deg": 78.0, "rim_ramp_deg": 35.0, "rim_el0": 0.55, "rim_el_span": 0.45,
    "scalp_clear": 0.002, "rim_tuck": -0.012, "rim_drop": 0.005, "rim_forward": 0.006,
    "drape_top": 0.10, "drape_back_y0": -0.04, "drape_back_span": 0.12,
    "drape_y": 0.29, "drape_y_exp": 1.10, "drape_y_bias": 0.022, "drape_z": 0.11, "drape_z_exp": 1.08, "drape_z_bias": 0.026,
    "trap_max_d": 0.65, "trap_clear_back": 0.026, "trap_clear_side": 0.012, "trap_back_y": 0.02, "trap_skip_y": -0.02,
    "floor_max_dist": 0.25, "floor_back": 0.022, "floor_side": 0.005, "rim_skip": 0.35,
}


def wrap_scalp(pts: np.ndarray, body: Body, prm: dict) -> tuple[np.ndarray, dict]:
    """Spherical wrap of a hair cap / headwrap's inner cavity onto the measured skull around `cranium_center`.

    Required keys: place (affine ops after centring), cranium_center [x,y,z], crown_z. Optional back drape
    (drape_* > 0) over the upper back with outward-ray clearance from `trap_origin`; see SCALP_DEFAULTS.
    """
    from mathutils import Vector

    k = {**SCALP_DEFAULTS, **prm}
    bvh = body.bvh
    p = apply_ops(pts, k["place"])
    H = np.array(k["cranium_center"], dtype=np.float64)
    rel = p - H
    r_v = np.linalg.norm(rel, axis=1)
    az = np.arctan2(rel[:, 1], rel[:, 0])
    el = np.arcsin(np.clip(rel[:, 2] / np.maximum(r_v, 1e-6), -1.0, 1.0))

    n_el, n_az = int(k["n_el"]), int(k["n_az"])
    el_lo, el_hi = float(k["el_lo"]), 0.5 * math.pi
    az_grid = np.linspace(-math.pi, math.pi, n_az, endpoint=False) + (math.pi / n_az)
    skull = np.full((n_el, n_az), np.nan, dtype=np.float64)
    max_r = float(k["max_r"])
    for i, ev in enumerate(np.linspace(el_lo, el_hi, n_el)):
        ce, se = math.cos(ev), math.sin(ev)
        for j, av in enumerate(az_grid):
            d = np.array([ce * math.cos(av), ce * math.sin(av), se], dtype=np.float64)
            loc, _, _, dist = bvh.ray_cast(Vector(H + d * max_r), Vector(-d), max_r * 0.94)
            if loc is not None:
                rh = max_r - float(dist)
                if k["hit_min"] < rh < k["hit_max"]:
                    skull[i, j] = rh
    fallback = float(np.nanmedian(skull)) if np.isfinite(skull).any() else float(k["fallback_r"])
    skull = smooth_grid_2d(fill_grid(skull, fallback), iters=2, periodic_cols=True)

    el_norm = np.clip((el - el_lo) / max(el_hi - el_lo, 1e-4), 0.0, 1.0)
    in_cap = (el >= el_lo) & (p[:, 1] < k["cap_y_max"])
    r_inner_v = sample_grid_bilinear(
        inner_radius_grid(el_norm[in_cap], az[in_cap], r_v[in_cap], 14, 36, float(k["inner_pct"]), 2), el_norm, az)
    r_skull_v = sample_grid_bilinear(skull, el_norm, az)
    lock_thick = np.maximum(r_v - r_inner_v, float(k["lock_thick_min"]))

    w_front_crown = (np.clip((k["crown_y0"] - p[:, 1]) / k["crown_y_span"], 0.0, 1.0)
                     * np.clip((p[:, 2] - k["crown_z"]) / k["crown_z_span"], 0.0, 1.0))
    ang_front = np.abs(np.angle(np.exp(1j * (az - (-0.5 * math.pi)))))
    rim = (np.clip((math.radians(k["rim_deg"]) - ang_front) / math.radians(k["rim_ramp_deg"]), 0.0, 1.0)
           * np.clip((k["rim_el0"] - el) / k["rim_el_span"], 0.0, 1.0))
    scalp_clear = k["scalp_clear"] * (1.0 - rim) + k["rim_tuck"] * rim
    r_target = r_skull_v + scalp_clear + lock_thick
    r_final = r_v * (1.0 - w_front_crown) + r_target * w_front_crown
    out = H + (rel / np.maximum(r_v[:, None], 1e-6)) * r_final[:, None]
    out[:, 2] -= rim * k["rim_drop"]
    out[:, 1] -= rim * k["rim_forward"]

    z_min, z_max = out[:, 2].min(), out[:, 2].max()
    t_down = np.clip((z_max - k["drape_top"] - out[:, 2]) / max(z_max - z_min - k["drape_top"], 1e-4), 0.0, 1.0)
    is_back = np.clip((out[:, 1] - k["drape_back_y0"]) / k["drape_back_span"], 0.0, 1.0)
    out[:, 1] += (t_down ** k["drape_y_exp"]) * is_back * k["drape_y"] + is_back * k["drape_y_bias"]
    out[:, 2] += (t_down ** k["drape_z_exp"]) * is_back * k["drape_z"] + is_back * k["drape_z_bias"]

    if k.get("trap_origin") is not None:
        origin = np.array(k["trap_origin"], dtype=np.float64)
        max_d = float(k["trap_max_d"])
        for i in range(len(out)):
            if rim[i] > k["rim_skip"] or out[i, 1] < k["trap_skip_y"]:
                continue
            ray = out[i] - origin
            r_cur = float(np.linalg.norm(ray))
            if r_cur < 1e-4:
                continue
            ray_u = ray / r_cur
            loc, _, _, dist = bvh.ray_cast(Vector(origin + ray_u * max_d), Vector(-ray_u), max_d * 0.96)
            if loc is not None:
                min_r = max_d - float(dist) + (k["trap_clear_back"] if out[i, 1] > k["trap_back_y"] else k["trap_clear_side"])
                if r_cur < min_r:
                    out[i] = origin + ray_u * min_r

    for i in range(len(out)):
        if rim[i] > k["rim_skip"]:
            continue
        signed, nrm = _signed_to_skin(bvh, out[i], float(k["floor_max_dist"]))
        if signed is None:
            continue
        min_c = k["floor_back"] if is_back[i] > 0.20 else k["floor_side"]
        if signed < min_c:
            out[i] += nrm * (min_c - signed)

    inner = in_cap & (rim > 0.3) & ((r_v - r_inner_v) < np.percentile(r_v[in_cap] - r_inner_v[in_cap], 25))
    gaps = (np.linalg.norm(out[inner] - H, axis=1) - r_skull_v[inner]) * 1000.0 if inner.any() else np.array([0.0])
    return out, gap_poke_metrics(gaps, 0.0)


MANE_DEFAULTS = {
    "span_deg": 150.0, "chains": 11, "samples": 18, "bones": 5, "root_band": 0.12, "edge_fade_deg": 15.0,
    "clearance": 0.008, "bury": 0.0, "hug": 0.04, "passes": 3, "max_dist": 0.3, "clear_extra_max": 0.05,
    "land": None, "land_span_deg": 100.0, "max_side": 0.22, "lane_pull": 2.0,
    "land_ring": None, "ring_deg": 70.0, "fall_back": 0.0, "taper": 0.0, "length": 1.0, "front_length": 1.0,
    "turn_steps": 0,
    "floor": 0.003, "floor_cap": 0.02, "thickness": 1.0,
}
SCALP_CAP_ONLY = {"drape_y": 0.0, "drape_z": 0.0, "drape_y_bias": 0.0, "drape_z_bias": 0.0, "floor_max_dist": 0.0,
                  "trap_origin": None}


def wrap_mane(pts: np.ndarray, body: Body, prm: dict) -> tuple[np.ndarray, dict, dict]:
    """Place a generated hair sculpt on the head and lay its hanging mass over the body.

    Required keys: place (affine ops), axis [x, y] (the vertical line the sectors turn about: the middle of
    the head), root_z (hair below it hangs; hair above it is the cap). Optional "scalp": `wrap_scalp` keys
    for the cap. Optional "land" [y, z]: where the mass meets the back; each centreline within
    `land_span_deg` of straight back heads from its root to that line at its own lane across the back
    (those sectors unrolled over `max_side` either side of the spine), then hangs; the others stay as
    sculpted (hair framing the face). With "land_ring" [toward the shoulders, toward the back] instead, each
    of those sectors lands on the body at its own azimuth on that ellipse round the axis (the outermost at
    `ring_deg`), at the height of the body there, so the side sectors lie over the shoulders instead of
    being gathered onto the back; from there each falls no further forward than `fall_back` and its lane
    closes on the axis by `taper` (the mass narrows to a point), turning into the fall over `turn_steps`
    samples. `length` (one factor, or [middle, outermost])
    stretches the draped sectors along their centrelines, `front_length` the ones left as sculpted (below 1,
    locks framing the face end higher, clear of shoulders that rise to them). "underlay" {"take": [from, to], "put": [from, to],
    "turn_deg", "thickness"} adds a second layer behind the thin part of the mass (`mane_underlay`; the fit
    copies those faces). `bury` is the share of a sector's inner thickness left inside the
    body where it lies on it (a thick sculpted mass on a short neck would otherwise stand off the back by
    its whole depth); with it the per-vertex `floor` push is off. `thickness` scales a draped sector's
    depth about its centreline (hair lying on a back packs flatter than hair sculpted hanging free).
    Azimuth 0 points straight back (+Y), positive toward +X. See MANE_DEFAULTS.
    Returns (points, audit, carry); `carry` holds the draped centrelines and each vertex's place on them
    for a {"kind": "mane"} bind."""
    k = {**MANE_DEFAULTS, **prm}
    if k.get("scalp") is not None:
        p, _ = wrap_scalp(pts, body, {**k["scalp"], **SCALP_CAP_ONLY, "place": k["place"]})
    else:
        p = apply_ops(pts, k["place"])
    ax = np.array(k["axis"], dtype=np.float64)
    theta = np.arctan2(p[:, 0] - ax[0], p[:, 1] - ax[1])
    span = math.radians(float(k["span_deg"]))
    n_ch = int(k["chains"])
    centres = np.linspace(-span, span, n_ch)
    olds = sector_polylines(p, theta, centres, float(k["root_z"]), int(k["samples"]))
    sh = sector_shares(p, ax, centres, olds)
    i0, i1, w0, w1, t0, t1 = (sh[key] for key in ("i0", "i1", "w0", "w1", "t0", "t1"))
    edge = mane_gate(np.ones(len(p)), theta, 1.0, span, math.radians(float(k["edge_fade_deg"])))
    band = float(k["root_band"])
    g0 = w0 * mane_gate(t0, theta, band, span, math.radians(float(k["edge_fade_deg"])))
    g1 = w1 * mane_gate(t1, theta, band, span, math.radians(float(k["edge_fade_deg"])))
    owner = np.where(w0 >= w1, i0, i1)
    hanging = (g0 + g1) > 0.5

    def signed(q):
        return _signed_to_skin(body.bvh, q, float(k["max_dist"]))

    land, ring = k.get("land"), k.get("land_ring")
    max_side, land_span = float(k["max_side"]), math.radians(float(k["land_span_deg"]))
    draped = [(land is not None or ring is not None) and abs(centres[c]) <= land_span + 1e-9 for c in range(n_ch)]
    stretch = np.broadcast_to(np.asarray(k["length"], dtype=np.float64), (2,)) if np.ndim(k["length"]) else np.full(2, float(k["length"]))
    ring_xy = {}
    if ring is not None:
        from mathutils import Vector

        for c in range(n_ch):
            if draped[c]:
                xy = ring_landing(centres[c], land_span, math.radians(float(k["ring_deg"])), ring, ax)
                hit = body.bvh.ray_cast(Vector((xy[0], xy[1], float(k["root_z"]) + 0.5)), Vector((0.0, 0.0, -1.0)), 3.0)[0]
                if hit is None:
                    raise ValueError(f"mane sector at {math.degrees(centres[c]):.0f} deg lands off the body at {np.round(xy, 3)}")
                ring_xy[c] = np.array([xy[0], xy[1], float(hit.z)])

    def steer_for(c: int, clear_c: float = 0.0):
        if not draped[c]:
            return None
        common = {"steps": int(k["samples"]) - 1, "pull": float(k["lane_pull"]), "fall_back": float(k["fall_back"]),
                  "taper": float(k["taper"]), "centre_x": float(ax[0]), "turn_steps": int(k["turn_steps"])}
        if ring is not None:
            target = ring_xy[c] + np.array([0.0, 0.0, clear_c])
            out_xy = target[:2] - ax
            reach = float(np.linalg.norm(out_xy))
            out_xy = out_xy / max(reach, 1e-9)
            return lane_steer(target, lambda q: (q[:2] - ax) @ out_xy >= reach or q[2] <= target[2], **common)
        target = np.array([max_side * centres[c] / land_span, float(land[0]), float(land[1])])
        return lane_steer(target, lambda q: not (q[1] < target[1] and q[2] > target[2]), **common)

    inner = np.zeros(n_ch)
    for c in range(n_ch):
        sel = hanging & (owner == c)
        if sel.sum() >= 8:
            t_own = np.where(i0[sel] == c, t0[sel], t1[sel])
            toward_axis = -np.array([math.sin(centres[c]), math.cos(centres[c]), 0.0])
            inner[c] = max(float(np.percentile((p[sel] - polyline_at(olds[c], t_own)) @ toward_axis, 90)), 0.0)
    thick = float(k["thickness"])
    moving = [(land is None and ring is None) or draped[c] for c in range(n_ch)]
    longs = [stretch_polyline(olds[c], stretch[0] + (stretch[1] - stretch[0]) * min(abs(centres[c]) / land_span, 1.0))
             if draped[c] else stretch_polyline(olds[c], float(k["front_length"])) for c in range(n_ch)]
    inner *= thick * (1.0 - float(k["bury"]))
    clear = inner + float(k["clearance"])
    out, news = p, olds
    for _ in range(int(k["passes"])):
        news = [longs[c] if not draped[c] else
                drape_polyline(longs[c], signed, float(clear[c]), hug=float(k["hug"]), steer=steer_for(c, float(clear[c])))
                for c in range(n_ch)]
        out = rebend_mass(p, sh, g0, g1, olds, news, thick, moving)
        sd = np.full(len(p), np.inf)
        for vi in np.nonzero(hanging)[0]:
            d, _ = signed(out[vi])
            if d is not None:
                sd[vi] = d
        worst = 0.0
        for c in range(n_ch):
            sel = hanging & (owner == c) & np.isfinite(sd)
            if sel.sum() >= 8 and draped[c] and float(k["bury"]) <= 0.0:
                need = float(k["clearance"]) - float(np.percentile(sd[sel], 2))
                room = inner[c] + float(k["clearance"]) + float(k["clear_extra_max"]) - clear[c]
                if need > 0.001 and room > 0.001:
                    clear[c] += min(need, room)
                    worst = max(worst, min(need, room))
        if worst <= 0.001:
            break
    floor, cap = float(k["floor"]), float(k["floor_cap"])
    poke = 0
    for vi in np.nonzero(hanging)[0]:
        d, nrm = signed(out[vi])
        if d is not None and d < floor:
            poke += d < 0.0
            if float(k["bury"]) <= 0.0:
                out[vi] += nrm * min(floor - d, cap)
    audit = {"chains": n_ch, "clear_mm": [round(float(x) * 1000.0, 1) for x in clear],
             "length_mm": [round(float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) * 1000.0) for q in news],
             "poke_pct": 100.0 * poke / max(int(hanging.sum()), 1), "hanging_pct": 100.0 * float(hanging.mean()),
             "half_width_mm": round(float(np.percentile(np.abs(out[hanging, 0]), 99)) * 1000.0)}
    carry = {"chains": n_ch, "polys": news, "i0": i0, "i1": i1, "w0": w0, "w1": w1, "t0": t0, "t1": t1, "edge": edge,
             "owner": owner, "bones": int(k["bones"]), "root_band": band,
             "moving": moving, "hanging": hanging,
             "fit": {"placed": p, "olds": olds, "centres": centres, "axis": ax, "span": span, "band": band,
                     "fade": math.radians(float(k["edge_fade_deg"])), "thick": thick}}
    return out, audit, carry


def bind_mane(body: Body, part, prm: dict, carry: dict) -> tuple[list[str], list[dict]]:
    """One chain per draped sector of a "mane" fit (acc_<name>_<c>_<b>, numbered across the back), jointed
    along its draped centreline from arc share `free_from` (0) to its tip, the part skinned by
    `mane_weights`; sectors the fit left as sculpted, and each chain's stretch above `free_from`, stay on the
    anchor. `anchor` "root" (default) is the bone `root`. "skin" is the body skin under the hair: a vertex
    takes the skin weights under its two sectors' centrelines at its own arc share, averaged over
    `anchor_blend` m of arc either side (so hair lying where the head's skin meets the neck's and the
    shoulders' bends with them instead of shearing), eased in over the first `anchor_ramp` of the arc from
    the skin nearest the vertex itself (on the cap, where sectors meet round the axis; a sector the fit left
    as sculpted keeps that nearest skin all along, and so does hair lying half or more in one: it sits
    nearer where it was sculpted than where its draped sector's centreline runs), relaxed over the
    mesh `anchor_smooth` times (a head beside high shoulders has skin of both a few millimetres apart), limited to `anchor_bones` when given, and every chain
    roots on `chain_root`, or on the one bone carrying most of the skin under all their first joints (chains
    rooted on different bones part when those bones do, and stretch the hair between them); `chain_root`
    "under" roots each chain on the bone under its own first joint instead (a sector lying over a shoulder
    rises with that shoulder, where a chain held to the spine would be left inside it). `body_reach` (m): hair
    within that distance of skin the `root` bone does not lead takes that skin's weights for the share it does
    not give its chains (hair resting in the crease between a head and high shoulders stays on the shoulder
    when it rises or the head turns, instead of being carried into it). `body_lean` (0 to 0.5) leaves out hair
    that rests on the root bone's own skin: none of it where that skin's share of the two distances is the
    lean or less, all of it where the other skin is as near or nearer (hair lying on a brow a few centimetres
    above a neck stays on the head). `weld` makes
    both relaxations treat the copies of a vertex along a UV seam as one; `smooth_edge` (m) makes both spread
    over that distance a pass and not over one edge of any length (`edge_pull`: a sculpt's few long edges
    otherwise carry a shoulder's weights up a lock to the temple). `smooth` relaxes
    the finished weights, chains and anchors together, that many times over the mesh (two joined vertices a
    few millimetres apart whose shares along a chain differ pull apart when the chain bends). `influences`
    (4, or 8) is the most bones one vertex keeps: where skin anchors and two chains meet a vertex can carry
    nine, and cutting neighbours down to different fours tears them apart when those bones part."""
    import bpy

    for vg in list(part.vertex_groups):
        part.vertex_groups.remove(vg)
    root_name = body.prefix + prm["root"]
    n_b = int(prm.get("bones", carry["bones"]))
    free = float(prm.get("free_from", 0.0))
    on_skin = prm.get("anchor", "root") == "skin"
    allowed = {body.prefix + b for b in prm["anchor_bones"]} if prm.get("anchor_bones") else None
    skin_at = skin_weights_lookup(body) if on_skin else None
    blend = float(prm.get("anchor_blend", 0.06))
    polys = carry["polys"]
    arcs = [float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) for q in polys]

    reach = float(prm.get("body_reach", 0.0))
    off_root = skin_weights_lookup(body, root_name) if on_skin and reach > 0.0 else None
    on_root = skin_weights_lookup(body, on_bone=root_name) if off_root is not None else None

    lean = float(prm.get("body_lean", 0.0))

    def under(q) -> dict[str, float]:
        groups = {b: g for b, g in skin_at(q).items() if allowed is None or b in allowed}
        if off_root is not None:
            beside, dist = off_root(q)
            share = nearer_share(dist, on_root(q)[1], reach, lean)
            if share > 0.0:
                groups = blend_groups([(1.0 - share, groups),
                                       (share, {b: g for b, g in beside.items() if allowed is None or b in allowed})])
        return groups

    guide_cache: dict = {}

    def guide_skin(c: int, step: int) -> dict[str, float]:
        if (c, step) not in guide_cache:
            ts = np.clip(step / 200.0 + np.linspace(-1.0, 1.0, 7) * blend / max(arcs[c], 1e-9), 0.0, 1.0)
            guide_cache[(c, step)] = blend_groups([(1.0, under(q)) for q in polyline_at(polys[c], ts)])
        return guide_cache[(c, step)]

    eb, to_arm = _edit_bones(body)
    added: list[str] = []
    moving = [c for c in range(int(carry["chains"])) if carry["moving"][c]]
    parent_name = root_name
    own_root = on_skin and prm.get("chain_root") == "under"
    if prm.get("chain_root") and not own_root:
        parent_name = body.prefix + prm["chain_root"]
    elif on_skin:
        first = blend_groups([(1.0, under(polyline_at(polys[c], np.array([free]))[0])) for c in moving])
        parent_name = max(first, key=first.get) if first else root_name
    parents = []
    for c in moving:
        mine = guide_skin(c, int(round(free * 200.0))) if own_root else {}
        parents.append(max(mine, key=mine.get) if mine else parent_name)
    print(f"  MANE_BIND chains root on {', '.join(parents) if own_root else parent_name}")
    for k, c in enumerate(moving):
        joints = polyline_at(polys[c], np.linspace(free, 1.0, n_b + 1))
        parent = eb[parents[k]]
        for b in range(n_b):
            bone = eb.new(f"acc_{prm['name']}_{k}_{b}")
            bone.head, bone.tail = to_arm(joints[b]), to_arm(joints[b + 1])
            bone.parent = parent
            bone.use_connect = b > 0
            parent = bone
            added.append(bone.name)
    bpy.ops.object.mode_set(mode="OBJECT")
    span = max(1.0 - free, 1e-6)
    par = {**carry, "t0": np.clip((carry["t0"] - free) / span, 0.0, 1.0), "t1": np.clip((carry["t1"] - free) / span, 0.0, 1.0)}
    w, root = mane_weights(par, n_b, float(prm.get("root_band", carry["root_band"])))
    skin = None
    if on_skin:
        s0, s1 = np.rint(carry["t0"] * 200.0).astype(int), np.rint(carry["t1"] * 200.0).astype(int)
        ramp = max(float(prm.get("anchor_ramp", 0.15)), 1e-6)
        r0, r1 = (np.clip(t / ramp, 0.0, 1.0) ** 2 * (3.0 - 2.0 * np.clip(t / ramp, 0.0, 1.0)) for t in (carry["t0"], carry["t1"]))
        draped = np.asarray(carry["moving"], dtype=bool)
        mostly = np.clip((carry["w0"] * draped[carry["i0"]] + carry["w1"] * draped[carry["i1"]]) * 2.0 - 1.0, 0.0, 1.0)
        mostly = mostly * mostly * (3.0 - 2.0 * mostly)
        r0, r1 = r0 * draped[carry["i0"]] * mostly, r1 * draped[carry["i1"]] * mostly
        world = part.matrix_world
        own = [under(world @ v.co) for v in part.data.vertices]
        skin = [blend_groups([(float(carry["w0"][v] * (1.0 - r0[v]) + carry["w1"][v] * (1.0 - r1[v])), own[v]),
                              (float(carry["w0"][v] * r0[v]), guide_skin(int(carry["i0"][v]), int(s0[v]))),
                              (float(carry["w1"][v] * r1[v]), guide_skin(int(carry["i1"][v]), int(s1[v])))])
                for v in range(len(root))]
        edges = np.array([e.vertices[:] for e in part.data.edges], dtype=int).reshape(-1, 2)
        at = np.array([world @ v.co for v in part.data.vertices])
        same = weld_map(at) if prm.get("weld") else None
        pull = edge_pull(at, edges, float(prm["smooth_edge"])) if prm.get("smooth_edge") else None
        skin = smooth_groups(skin, edges, int(prm.get("anchor_smooth", 0)), same, pull)
    if int(prm.get("smooth", 0)) > 0 or off_root is not None:
        whole = [{**shares, **{added[j]: float(w[v, j]) for j in np.nonzero(w[v] > 1e-4)[0]}}
                 for v, shares in enumerate(split_root(root, root_name, skin))]
        if skin is None:
            edges = np.array([e.vertices[:] for e in part.data.edges], dtype=int).reshape(-1, 2)
            at = np.array([part.matrix_world @ v.co for v in part.data.vertices])
            same = weld_map(at) if prm.get("weld") else None
            pull = edge_pull(at, edges, float(prm["smooth_edge"])) if prm.get("smooth_edge") else None
        whole = smooth_groups(whole, edges, int(prm.get("smooth", 0)), same, pull)
        col = {b: j for j, b in enumerate(added)}
        if off_root is not None:
            world = part.matrix_world
            for v, vert in enumerate(part.data.vertices):
                beside, dist = off_root(world @ vert.co)
                share = nearer_share(dist, on_root(world @ vert.co)[1], reach, lean)
                held = {b: g for b, g in whole[v].items() if b not in col}
                if share > 0.0 and held:
                    kept = blend_groups([(1.0 - share, held),
                                         (share, {b: g for b, g in beside.items() if allowed is None or b in allowed})])
                    scale = sum(held.values()) / max(sum(kept.values()), 1e-9)
                    whole[v] = {**{b: g for b, g in whole[v].items() if b in col}, **{b: g * scale for b, g in kept.items()}}
        w = np.zeros_like(w)
        skin = []
        for v, groups in enumerate(whole):
            for b, g in groups.items():
                if b in col:
                    w[v, col[b]] = g
            skin.append({b: g for b, g in groups.items() if b not in col})
        root = np.array([sum(g.values()) for g in skin])
    _write_groups(part, added, w, root_name, root, skin, int(prm.get("influences", 4)))
    audits = []
    for k, c in enumerate(moving):
        sel = carry["owner"] == c
        t = np.where(par["i0"][sel] == c, par["t0"][sel], par["t1"][sel])
        audits.append({"chain": f"acc_{prm['name']}_{k}", **chain_monotonic(t, w[sel][:, k * n_b : (k + 1) * n_b], root[sel])})
    return added, audits


def fit_ring(pts: np.ndarray, body: Body, ray_origin, ray_target, diameter: float, pierce_depth: float = 0.020,
             yaw_deg: float = 0.0, embed_lo: float = 0.14, embed_hi: float = 0.28, hang: float = 0.42,
             step: float = 0.004) -> tuple[np.ndarray, float]:
    """Raycast onto the outer skin, orient the hoop (plane = outward x up, turned `yaw_deg` about up), and slide
    it in/out until `embed_lo..embed_hi` of its vertices sit inside the skin (top arc pierced, rest hangs)."""
    from mathutils import Vector

    bvh = body.bvh
    ray_origin, ray_target = np.asarray(ray_origin, float), np.asarray(ray_target, float)
    p = pts - pts.mean(0)
    cur_d = float(max(p[:, 1].max() - p[:, 1].min(), p[:, 2].max() - p[:, 2].min()))
    p = p * (diameter / max(cur_d, 1e-4))
    r = 0.5 * diameter
    ray_dir = ray_target - ray_origin
    ray_len = float(np.linalg.norm(ray_dir))
    ray_u = ray_dir / max(ray_len, 1e-6)
    loc, _, _, _ = bvh.ray_cast(Vector(ray_origin), Vector(ray_u), ray_len * 1.5)
    if loc is None:
        loc, _, _, _ = bvh.find_nearest(Vector(ray_target))
    surf_p = np.array([loc.x, loc.y, loc.z], dtype=np.float64)
    out_h = np.array([-ray_u[0], -ray_u[1], 0.0], dtype=np.float64)
    if np.linalg.norm(out_h) < 1e-4:
        out_h = np.array([0.0, -1.0, 0.0], dtype=np.float64)
    out_h /= np.linalg.norm(out_h)
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    hoop_y = rot_z(yaw_deg) @ out_h
    hoop_y /= np.linalg.norm(hoop_y)
    ring_x = np.cross(hoop_y, up)
    ring_x /= np.linalg.norm(ring_x)
    basis = np.column_stack([ring_x, hoop_y, up])
    shift = r * 0.55 - pierce_depth
    cand = p @ basis.T + surf_p
    pct_in = 0.0
    for _ in range(16):
        cand = p @ basis.T + (surf_p + out_h * shift - up * (r * hang))
        inside = 0
        for vi in range(len(cand)):
            q = Vector(cand[vi])
            nl, nn, _, _ = bvh.find_nearest(q)
            if nl is not None and (q - nl).dot(nn) < 0.0:
                inside += 1
        pct_in = inside / max(len(cand), 1)
        if embed_lo <= pct_in <= embed_hi:
            return cand, pct_in
        shift += -step if pct_in < embed_lo else step
    return cand, pct_in


def clearance_pass(pts: np.ndarray, body: Body, kind: str, min_clear: float, max_dist: float = 0.12) -> np.ndarray:
    """Push vertices nearer than `min_clear` to the skin outward: horizontally from the part's centroid
    ("radial", skirts) or along the skin normal ("normal", cords and drapes)."""
    out = pts.copy()
    cx, cy = float(out[:, 0].mean()), float(out[:, 1].mean())
    for i in range(len(out)):
        signed, nrm = _signed_to_skin(body.bvh, out[i], max_dist)
        if signed is None or signed >= min_clear:
            continue
        if kind == "radial":
            rad = np.array([out[i, 0] - cx, out[i, 1] - cy, 0.0], dtype=np.float64)
            rn = float(np.linalg.norm(rad))
            if rn > 1e-4:
                out[i] += (rad / rn) * (min_clear - signed)
        else:
            out[i] += nrm * (min_clear - signed)
    return out


def _parse_chain(spec) -> dict:
    if isinstance(spec, dict):
        return spec
    parts = spec.split(":")
    if parts[0] == "ring":
        return {"kind": "ring", "name": parts[1], "chains": int(parts[2]), "bones": int(parts[3])}
    return {"kind": "line", "name": parts[1], "bones": int(parts[2])}


def _edit_bones(body: Body):
    import bpy

    bpy.context.view_layer.objects.active = body.arm
    bpy.ops.object.mode_set(mode="EDIT")
    inv = np.linalg.inv(np.array(body.arm.matrix_world, dtype=np.float64))
    return body.arm.data.edit_bones, (lambda q: tuple((inv[:3, :3] @ q) + inv[:3, 3]))


def split_root(root: np.ndarray, root_name: str, skin: list[dict[str, float]] | None) -> list[dict[str, float]]:
    """Each vertex's root share on `root_name`, or spread over the skin weights under it in their proportions."""
    out = []
    for vi, share in enumerate(root):
        groups = skin[vi] if skin is not None else {}
        total = sum(groups.values())
        if share <= 1e-4:
            out.append({})
        elif total > 1e-6:
            out.append({b: float(share) * g / total for b, g in groups.items()})
        else:
            out.append({root_name: float(share)})
    return out


def skin_weights_lookup(body, off_bone: str | None = None, on_bone: str | None = None):
    """Callable: world point -> {bone group name: weight} of the body vertex nearest it. With `off_bone` (a
    group name) the callable returns (weights, distance) of the nearest body vertex that bone does not lead;
    with `on_bone`, of the nearest one it does lead."""
    from mathutils import Vector
    from mathutils.kdtree import KDTree

    obj = body.obj
    names = {g.index: g.name for g in obj.vertex_groups}
    groups = [{names[g.group]: g.weight for g in v.groups if g.weight > 1e-4 and g.group in names} for v in obj.data.vertices]
    lead = [max(g, key=g.get) if g else None for g in groups]
    keep = [i for i in range(len(groups)) if (off_bone is None or (lead[i] and lead[i] != off_bone))
            and (on_bone is None or lead[i] == on_bone)]
    kd = KDTree(len(keep))
    for i in keep:
        kd.insert(Vector(body.pts[i]), i)
    kd.balance()

    def lookup(q):
        _, i, dist = kd.find(Vector(q))
        return groups[i] if off_bone is None and on_bone is None else (groups[i], float(dist))

    return lookup


def _vertex_weights(part) -> list[dict[str, float]]:
    names = {g.index: g.name for g in part.vertex_groups}
    return [{names[g.group]: g.weight for g in v.groups if g.weight > 1e-4} for v in part.data.vertices]


def _write_groups(part, names: list[str], w: np.ndarray, root_name: str, root: np.ndarray,
                  skin: list[dict[str, float]] | None = None, limit: int = 4) -> None:
    import bpy

    for vg in list(part.vertex_groups):
        part.vertex_groups.remove(vg)
    groups = [part.vertex_groups.new(name=bn) for bn in names]
    for vi, shares in enumerate(split_root(root, root_name, skin)):
        for bone_name, share in shares.items():
            rg = part.vertex_groups.get(bone_name) or part.vertex_groups.new(name=bone_name)
            rg.add([vi], share, "REPLACE")
        for gi in np.nonzero(w[vi] > 1e-4)[0]:
            groups[gi].add([vi], float(w[vi, gi]), "REPLACE")
    bpy.context.view_layer.objects.active = part
    bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=limit)
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)


def cut_panels(part, centre_xy: np.ndarray, z_top: float, seams: list[float], snap: list[float]
               ) -> tuple[list[float], np.ndarray, int, int]:
    """Cuts a skirt's mesh below `z_top` (all of it when `z_top` is infinite) into panels along vertical seams,
    each snapped to the least material near its nominal azimuth (`snap_seams`), and duplicates the vertices along
    every cut, so neighbouring panels part instead of stretching; a band above `z_top` stays whole. A mesh that
    was closed is closed again: each cut face of a thick shell is capped (`_cap_open_loops`). Returns the snapped
    seams, each vertex's panel (-1 on the band), the cap faces added and the open edges the cut left."""
    import bmesh

    bm = bmesh.new()
    bm.from_mesh(part.data)
    bm.verts.ensure_lookup_table()
    mw = np.array(part.matrix_world, dtype=np.float64)
    co = np.array([v.co[:] for v in bm.verts], dtype=np.float64) @ mw[:3, :3].T + mw[:3, 3]
    az = azimuth_deg(co, centre_xy)
    n_f = len(bm.faces)
    mid, lo, hi, height, z_mid = np.zeros(n_f), np.zeros(n_f), np.zeros(n_f), np.zeros(n_f), np.zeros(n_f)
    for f in bm.faces:
        idx = [v.index for v in f.verts]
        centroid = co[idx].mean(0)
        mid[f.index] = azimuth_deg(centroid[None], centre_xy)[0]
        rel = _wrap_deg(az[idx] - mid[f.index])
        lo[f.index], hi[f.index] = mid[f.index] + rel.min(), mid[f.index] + rel.max()
        height[f.index] = float(np.ptp(co[idx, 2]))
        z_mid[f.index] = centroid[2]
    below = z_mid < z_top
    snapped = snap_seams(lo[below], hi[below], height[below], seams, snap)
    group = np.where(below, panel_of(mid, snapped), -1)
    layer = bm.faces.layers.int.new("panel_cut")
    for f in bm.faces:
        f[layer] = int(group[f.index]) + 1
    welded: dict = {}
    for e in bm.edges:
        welded.setdefault(_edge_key(e), []).append(e)
    cut_keys = {k for k, es in welded.items() if len({f[layer] for e in es for f in e.link_faces} - {0}) > 1}
    was_open = sum(1 for es in welded.values() if sum(len(e.link_faces) for e in es) == 1)
    _part_panels(bm, layer)
    caps =_cap_cuts(bm, layer, cut_keys, centre_xy, mw)
    bm.verts.index_update()
    panel = np.full(len(bm.verts), -1, dtype=int)
    for v in bm.verts:
        mine = {f[layer] - 1 for f in v.link_faces} - {-1}
        if mine:
            panel[v.index] = min(mine)
    welded = {}
    for e in bm.edges:
        welded[_edge_key(e)] = welded.get(_edge_key(e), 0) + len(e.link_faces)
    left_open = sum(1 for n in welded.values() if n == 1) - was_open
    bm.faces.layers.int.remove(layer)
    bm.to_mesh(part.data)
    bm.free()
    part.data.update()
    return snapped, panel, caps, left_open


def _part_panels(bm, layer) -> None:
    """Gives every panel its own copy of each vertex its faces share with another panel (a face's panel is its
    `layer` value, 0 for the uncut band, which keeps the vertex with the lowest panel there). Cutting by vertex
    rather than by edge also parts panels that meet at a single vertex, or along a UV seam, where the mesh
    already has two edges."""
    import bmesh

    for v in list(bm.verts):
        groups: dict[int, list] = {}
        for f in v.link_faces:
            if f[layer]:
                groups.setdefault(f[layer], []).append(f)
        for value in sorted(groups)[1:]:
            copies = [bmesh.utils.face_vert_separate(f, v) for f in groups[value]]
            copies = [c for c in copies if c is not None and c is not v]
            if len(copies) > 1:
                bmesh.ops.weld_verts(bm, targetmap={c: copies[0] for c in copies[1:]})


def _vert_key(v) -> tuple[float, float, float]:
    return (round(v.co.x, 5), round(v.co.y, 5), round(v.co.z, 5))


def _edge_key(e) -> frozenset:
    return frozenset((_vert_key(e.verts[0]), _vert_key(e.verts[1])))


def edge_rings(edges: list[tuple]) -> list[list[int]]:
    """Closed rings among undirected edges (pairs of hashable ends): each ring as the indices of its edges in
    walking order. An edge that leads nowhere ends its walk, and that walk is dropped."""
    at: dict = {}
    for i, (a, b) in enumerate(edges):
        at.setdefault(a, []).append(i)
        at.setdefault(b, []).append(i)
    used = [False] * len(edges)
    rings = []
    for start in range(len(edges)):
        if used[start]:
            continue
        ring, here = [start], edges[start][1]
        used[start] = True
        while here != edges[start][0]:
            nxt = next((i for i in at[here] if not used[i]), None)
            if nxt is None:
                ring = []
                break
            used[nxt] = True
            ring.append(nxt)
            here = edges[nxt][0] if edges[nxt][1] == here else edges[nxt][1]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _cap_cuts(bm, layer, cut_keys: set, centre_xy: np.ndarray, world: np.ndarray) -> int:
    """Closes the cross-section a cut through a thick shell leaves on each panel: every ring of that panel's
    cut edges (met by position, so a UV split along the ring does not break it) is filled with triangles between
    the ring's own vertices, facing as the wall they join, with the wall's UV at each corner and its material.
    Returns how many faces it added."""
    from mathutils import Vector
    from mathutils.geometry import tessellate_polygon

    by_panel: dict[int, list] = {}
    for e in bm.edges:
        if len(e.link_faces) == 1 and _edge_key(e) in cut_keys:
            by_panel.setdefault(e.link_faces[0][layer], []).append(e)
    uv = bm.loops.layers.uv.active
    added = 0
    for value, edges in by_panel.items():
        ends = [(_vert_key(e.verts[0]), _vert_key(e.verts[1])) for e in edges]
        for ring in edge_rings(ends):
            verts, here = [], None
            for n, i in enumerate(ring):
                a, b = ends[i]
                if n == 0:
                    nxt = ends[ring[1]]
                    here = a if b in nxt else b
                verts.append(edges[i].verts[0] if _vert_key(edges[i].verts[0]) == here else edges[i].verts[1])
                here = b if here == a else a
            flat = []
            for v in verts:
                p = world[:3, :3] @ np.array(v.co[:]) + world[:3, 3]
                flat.append(Vector((float(np.hypot(p[0] - centre_xy[0], p[1] - centre_xy[1])), float(p[2]), 0.0)))
            wall = edges[ring[0]].link_faces[0]
            first = next(lp for lp in wall.loops if lp.edge is edges[ring[0]])
            along_wall = first.vert is verts[0]
            made = []
            for tri in tessellate_polygon([flat]):
                corners = [verts[k] for k in tri]
                if len({id(c) for c in corners}) < 3:
                    continue
                try:
                    made.append((bm.faces.new(corners), tri))
                except ValueError:
                    continue
            def turn(idx) -> float:
                return sum(flat[i].x * flat[j].y - flat[j].x * flat[i].y for i, j in zip(idx, list(idx[1:]) + [idx[0]]))

            ring_turn = turn(list(range(len(flat))))
            for f, tri in made:
                if (turn(list(tri)) * ring_turn > 0.0) == along_wall:
                    f.normal_flip()
                f[layer] = value
                f.material_index = wall.material_index
                f.smooth = False
                if uv is not None:
                    for lp in f.loops:
                        other = next((o for o in lp.vert.link_loops if o.face is not f and o.face[layer] == value
                                      and all(o.face is not g for g, _ in made)), None)
                        if other is not None:
                            lp[uv].uv = other[uv].uv
            added += len(made)
    return added


def bind_chains(body: Body, part, root_bone: str, spec, cord: np.ndarray | None = None,
                skin: list[dict[str, float]] | None = None) -> tuple[list[str], list[dict]]:
    """Add acc_* spring bones for one chain spec under `root_bone` and skin the part to them. A draped cord's
    centreline (`cord`, root first) places a whole-part line chain along the bend instead of a straight line.
    With `skin` (each vertex's body weights from a skin bind) the root share rides those bones instead of
    `root_bone` alone, so a waistband follows the hips and thighs it lies on."""
    import bpy

    c = _parse_chain(spec)
    root_name = body.prefix + root_bone
    pts_now = part_pts(part)
    if c["kind"] == "panels":
        centre = np.array(c["centre"], dtype=np.float64) if "centre" in c else pts_now[:, :2].mean(0)
        z_top = float(c.get("top", np.percentile(pts_now[:, 2], 99)))
        nominal = [float(a) for a in c["seams"]]
        reach = c.get("snap", 0.0)
        seams, panel, caps, left_open = cut_panels(
            part, centre, z_top if "top" in c else math.inf, nominal,
            [float(r) for r in reach] if isinstance(reach, list) else [float(reach)] * len(nominal))
        pts_now = part_pts(part)
        if skin is not None:
            skin = _vertex_weights(part)
    eb, to_arm = _edit_bones(body)
    added: list[str] = []
    audits: list[dict] = []
    if c["kind"] == "panels":
        cname, n_col, n_b = c["name"], int(c.get("columns", 3)), int(c["bones"])
        z_hem = float(np.percentile(pts_now[:, 2], 1))
        az = azimuth_deg(pts_now, centre)
        w, root_w = panel_chain_weights(az, pts_now[:, 2], panel, seams, n_col, z_top, z_hem, n_b,
                                        float(c.get("root_band", 0.15)))
        radial = np.linalg.norm(pts_now[:, :2] - centre, axis=1)
        spans = panel_spans(seams)
        pct = float(c.get("joint_pct", 80.0))
        for ci, th in enumerate(panel_columns(seams, n_col)):
            k = ci // n_col
            sector = (panel == k) & (np.abs(_wrap_deg(az - th)) < spans[k][1] / n_col / 2.0)
            r = float(np.percentile(radial[sector], pct)) if sector.sum() > 8 else 0.28
            joints = []
            for b in range(n_b + 1):
                z = z_top - float(b) / n_b * (z_top - z_hem)
                band = sector & (np.abs(pts_now[:, 2] - z) < 0.05)
                if band.sum() > 8:
                    r = float(np.percentile(radial[band], pct))
                a = math.radians(th)
                joints.append(np.array([centre[0] + r * math.sin(a), centre[1] - r * math.cos(a), z]))
            parent = eb[root_name]
            for b in range(n_b):
                bone = eb.new(f"acc_{cname}_{ci}_{b}")
                bone.head, bone.tail = to_arm(joints[b]), to_arm(joints[b + 1])
                bone.parent = parent
                bone.use_connect = b > 0
                parent = bone
                added.append(bone.name)
        t = np.clip((z_top - pts_now[:, 2]) / max(z_top - z_hem, 1e-6), 0.0, 1.0)
        for ci in range(len(spans) * n_col):
            audits.append({"chain": f"acc_{cname}_{ci}", **chain_monotonic(t, w[:, ci * n_b : (ci + 1) * n_b], root_w)})
        print(f"  PANEL_CUT {cname}: seams {[round(a, 1) for a in seams]} deg (asked {nominal}), hung from z={z_top:.3f}, "
              f"vertices per panel {[int((panel == k).sum()) for k in range(len(spans))]}, band {int((panel < 0).sum())}, "
              f"{caps} cap faces, {left_open} open edges left")
    elif c["kind"] == "ring":
        cname, n_ch, n_b = c["name"], int(c["chains"]), int(c["bones"])
        centre = pts_now[:, :2].mean(0)
        z_top = float(np.percentile(pts_now[:, 2], 99))
        z_hem = float(np.percentile(pts_now[:, 2], 1))
        w, root_w = ring_chain_weights(pts_now, centre, n_ch, z_top, z_hem, n_b)
        rel = pts_now[:, :2] - centre
        ang = np.arctan2(rel[:, 1], rel[:, 0])
        for ci in range(n_ch):
            th = 2.0 * math.pi * ci / n_ch
            sector = np.abs(np.angle(np.exp(1j * (ang - th)))) < math.pi / n_ch
            parent = eb[root_name]
            for b in range(n_b):
                joints = []
                for t in (float(b) / n_b, float(b + 1) / n_b):
                    z = z_top - t * (z_top - z_hem)
                    band = sector & (np.abs(pts_now[:, 2] - z) < 0.05)
                    r = float(np.percentile(np.linalg.norm(rel[band], axis=1), 80)) if band.sum() > 8 else 0.28
                    joints.append(np.array([centre[0] + r * math.cos(th), centre[1] + r * math.sin(th), z]))
                bone = eb.new(f"acc_{cname}_{ci}_{b}")
                bone.head, bone.tail = to_arm(joints[0]), to_arm(joints[1])
                bone.parent = parent
                bone.use_connect = b > 0
                parent = bone
                added.append(bone.name)
        t = np.clip((z_top - pts_now[:, 2]) / max(z_top - z_hem, 1e-6), 0.0, 1.0)
        for ci in range(n_ch):
            audits.append({"chain": f"acc_{cname}_{ci}", **chain_monotonic(t, w[:, ci * n_b : (ci + 1) * n_b], root_w)})
    else:
        cname, n_b = c["name"], int(c["bones"])
        if "top_frac" in c:
            z0, z1 = float(pts_now[:, 2].min()), float(pts_now[:, 2].max())
            low = np.argsort(pts_now[:, 2])[: max(12, len(pts_now) // 40)]
            bottom = pts_now[low].mean(0)
            top_z = z0 + float(c["top_frac"]) * (z1 - z0)
            near = (np.abs(pts_now[:, 2] - top_z) < 0.02) & (
                np.linalg.norm(pts_now[:, :2] - bottom[:2], axis=1) < float(c.get("reach", 0.12)))
            top = pts_now[near].mean(0) if near.sum() >= 3 else np.array([bottom[0], bottom[1], top_z])
        else:
            top = pts_now[np.argsort(pts_now[:, 2])[-max(12, len(pts_now) // 40) :]].mean(0)
            bottom = pts_now[np.argsort(pts_now[:, 2])[: max(12, len(pts_now) // 40)]].mean(0)
        path = cord if cord is not None and "top_frac" not in c else np.array([top, bottom])
        t = polyline_param(pts_now, path)
        w, root_w = line_chain_weights_t(t, n_b, float(c.get("root_band", 0.08)))
        joints = polyline_at(path, np.linspace(0.0, 1.0, n_b + 1))
        parent = eb[root_name]
        for b in range(n_b):
            bone = eb.new(f"acc_{cname}_0_{b}")
            bone.head = to_arm(joints[b])
            bone.tail = to_arm(joints[b + 1])
            bone.parent = parent
            bone.use_connect = b > 0
            parent = bone
            added.append(bone.name)
        audits.append({"chain": f"acc_{cname}_0", **chain_monotonic(t, w, root_w)})
    bpy.ops.object.mode_set(mode="OBJECT")
    _write_groups(part, added, w, root_name, root_w, skin)
    return added, audits


STRIPE_DEFAULTS = {"stripe_half": 0.095, "stripe_half_wide": 0.16, "min_stripe": 40, "proj_lo": 8.0, "proj_hi": 94.0,
                   "band_frac": 0.15, "band_min": 0.03, "x_pull": 0.70, "sigma": 0.13, "gate_y_span": 0.10,
                   "root_fade": 0.28, "seg0": 0.20, "seg_span": 0.72}


def bind_stripes(body: Body, part, prm: dict) -> tuple[list[str], list[dict]]:
    """Rigid cap on `root` plus vertical stripe chains (acc_<name>_<c>_<b>) through the region
    y > region_y_min & z < region_z_max, each following `flow_dir` (e.g. a mane or two headwrap tails)."""
    import bpy

    k = {**STRIPE_DEFAULTS, **prm}
    for vg in list(part.vertex_groups):
        part.vertex_groups.remove(vg)
    pts = part_pts(part)
    root_name = body.prefix + k["root"]
    n_bones = int(k["bones"])
    x_centers = np.array(k["x_centers"], dtype=np.float64)
    flow = np.array(k["flow_dir"], dtype=np.float64)
    flow /= np.linalg.norm(flow)
    region = (pts[:, 1] > k["region_y_min"]) & (pts[:, 2] < k["region_z_max"])
    chain_joints: list[np.ndarray] = []
    for xc in x_centers:
        stripe = region & (np.abs(pts[:, 0] - xc) < k["stripe_half"])
        if stripe.sum() < k["min_stripe"]:
            stripe = region & (np.abs(pts[:, 0] - xc) < k["stripe_half_wide"])
        spts = pts[stripe]
        proj = spts @ flow
        p_lo, p_hi = float(np.percentile(proj, k["proj_lo"])), float(np.percentile(proj, k["proj_hi"]))
        j_pts = []
        for i in range(n_bones + 1):
            target = p_lo + float(i) / n_bones * (p_hi - p_lo)
            band = np.abs(proj - target) <= max((p_hi - p_lo) * k["band_frac"], k["band_min"])
            c = np.median(spts[band], axis=0) if band.sum() >= 6 else spts[np.argmin(np.abs(proj - target))].copy()
            c[0] = k["x_pull"] * xc + (1.0 - k["x_pull"]) * c[0]
            j_pts.append(c)
        chain_joints.append(np.array(j_pts, dtype=np.float64))

    eb, to_arm = _edit_bones(body)
    added: list[str] = []
    for ci in range(len(x_centers)):
        parent = eb[root_name]
        for b in range(n_bones):
            bone = eb.new(f"acc_{k['name']}_{ci}_{b}")
            bone.head, bone.tail = to_arm(chain_joints[ci][b]), to_arm(chain_joints[ci][b + 1])
            bone.parent = parent
            bone.use_connect = b > 0
            parent = bone
            added.append(bone.name)
    bpy.ops.object.mode_set(mode="OBJECT")

    lock = k["lock"]
    wprm = {"lock": lock, "sigma": k["sigma"], "gate_y0": k.get("gate_y0", lock["y_max"]), "gate_y_span": k["gate_y_span"],
            "root_fade": k["root_fade"], "seg0": k["seg0"], "seg_span": k["seg_span"]}
    w, root, order = stripe_chain_weights(pts, chain_joints, x_centers, wprm)
    # Group creation and per-vertex assignment order (root, then chains as weighed) fix the joint palette
    # and the float summation order of the normalisation, so re-fits are byte-identical.
    vg_root = part.vertex_groups.new(name=root_name)
    vgs = [part.vertex_groups.new(name=bn) for bn in added]
    for vi in range(len(pts)):
        if root[vi] > 1e-4:
            vg_root.add([vi], float(root[vi]), "REPLACE")
        for gi in order[vi]:
            vgs[gi].add([vi], float(w[vi, gi]), "REPLACE")
    bpy.context.view_layer.objects.active = part
    bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    audits = []
    for ci in range(len(x_centers)):
        axis = chain_joints[ci][-1] - chain_joints[ci][0]
        t = np.clip((pts - chain_joints[ci][0]) @ axis / max(float(axis @ axis), 1e-9), 0.0, 1.0)
        sel = np.abs(pts[:, 0] - x_centers[ci]) < k["stripe_half"]
        cw = w[:, ci * n_bones : (ci + 1) * n_bones]
        audits.append({"chain": f"acc_{k['name']}_{ci}", **chain_monotonic(t[sel], cw[sel], root[sel])})
    return added, audits


def bind_and_export(body: Body, part, out_glb: Path, bind, chains=None, cord: np.ndarray | None = None,
                    carry: dict | None = None) -> dict:
    """Rigid / skinned / stripe / mane bind, optional spring chains, then export the part with the armature."""
    import bpy

    me = part.data
    added: list[str] = []
    audits: list[dict] = []
    if isinstance(bind, dict) and bind.get("kind") == "mane":
        if carry is None:
            raise ValueError("a mane bind needs a mane fit")
        added, audits = bind_mane(body, part, bind, carry)
    elif isinstance(bind, dict):
        added, audits = bind_stripes(body, part, bind)
    else:
        for vg in list(part.vertex_groups):
            part.vertex_groups.remove(vg)
        kind, _, rest = bind.partition(":")
        if kind == "rigid":
            g = part.vertex_groups.new(name=body.prefix + rest)
            g.add(list(range(len(me.vertices))), 1.0, "REPLACE")
        elif kind == "skin":
            allowed = {body.prefix + b for b in rest.split(",")} if rest else None
            dt = part.modifiers.new("w", "DATA_TRANSFER")
            dt.object = body.obj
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
                first = body.prefix + rest.split(",")[0]
                fg = part.vertex_groups.get(first) or part.vertex_groups.new(name=first)
                orphans = [v.index for v in me.vertices if sum(g.weight for g in v.groups) <= 1e-6]
                if orphans:
                    fg.add(orphans, 1.0, "REPLACE")
            bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
            bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        else:
            raise ValueError(f"unknown bind {bind!r}")
        if chains:
            skin = _vertex_weights(part) if kind == "skin" else None
            added, audits = bind_chains(body, part, rest.split(",")[0] if rest else "Hips", chains, cord, skin)

    tris = export_bound(body, part, out_glb, all_influences=isinstance(bind, dict) and int(bind.get("influences", 4)) > 4)
    print(f"FITTED {out_glb.stem:16s}: tris={tris:5d} chains={len(added):2d} ({out_glb.stat().st_size / 1024:.0f} KB)")
    for a in audits:
        print(f"  CHAIN_AUDIT {a['chain']:18s}: monotonic={'yes' if a['ok'] else 'NO'} worst_drop={a['worst_drop']:.3f} "
              f"levels={a['levels']}")
    return {"tris": tris, "bones": added, "chains": audits}


def export_bound(body: Body, part, out_glb: Path, extras: list | None = None, all_influences: bool = False) -> int:
    """Parent a weighted part to the body's armature and export it (with the armature, no materials); returns tris.
    `extras` are further weighted meshes exported beside it under their own names (a second material's mesh).
    `all_influences` writes every bone a vertex carries (a second joint set past four) instead of its top four."""
    import bpy

    part.name = out_glb.stem
    objs = [part, *(extras or [])]
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objs:
        mod = obj.modifiers.new("Armature", "ARMATURE")
        mod.object = body.arm
        obj.parent = body.arm
        obj.data.materials.clear()
        obj.select_set(True)
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    body.arm.select_set(True)
    bpy.ops.export_scene.gltf(filepath=str(out_glb), export_format="GLB", export_tangents=True, use_selection=True,
                              export_yup=True, export_skins=True, export_materials="NONE", export_animations=False,
                              export_all_influences=all_influences)
    return sum(max(len(p.vertices) - 2, 1) for obj in objs for p in obj.data.polygons)


def fit_part(recipe_dir: Path, recipe: dict, part: dict, out_dir: Path) -> dict:
    root = Path(recipe.get("root", "."))
    body = Body((root / recipe["body"]).resolve())
    solo = import_solo((root / part.get("solo_dir", recipe["solo_dir"]) / f"{part['solo']}.glb").resolve())
    pts = part_pts(solo)
    fit = dict(part["fit"])
    kind = fit.pop("kind")
    if "pre_ops" in fit:
        pts = apply_ops(pts, fit.pop("pre_ops"))
    rec: dict = {"out": part["out"], "fit": kind}
    cord = carry = None
    if kind == "affine":
        new = apply_ops(pts, fit["ops"])
        if fit.get("clearance"):
            c = fit["clearance"]
            new = clearance_pass(new, body, c.get("kind", "radial"), float(c["min"]), float(c.get("max_dist", 0.12)))
        if fit.get("drape"):
            d = fit["drape"]
            straight = cord_centreline(new, int(d.get("samples", 24)))
            radius = float(np.percentile(np.linalg.norm(new - polyline_at(straight, polyline_param(new, straight)), axis=1), 90))
            cord = drape_polyline(straight, lambda q: _signed_to_skin(body.bvh, q, float(d.get("max_dist", 0.3))),
                                  radius + float(d["clearance"]))
            new = rebend_cord(new, straight, cord)
            moved = float(np.linalg.norm(cord - straight, axis=1).max())
            print(f"  DRAPE {part['out']:16s}: cord radius {radius * 1000:.0f} mm, swung out up to {moved * 1000:.0f} mm")
    elif kind == "cylinder":
        new, m = wrap_cylinder(pts, body, fit.pop("bone"), **fit)
        rec["audit"] = m
    elif kind == "waist":
        new, m = wrap_waist(pts, body, **fit)
        rec["audit"] = m
    elif kind == "scalp":
        new, m = wrap_scalp(pts, body, fit)
        rec["audit"] = m
    elif kind == "mane":
        new, rec["mane"], carry = wrap_mane(pts, body, fit)
        if fit.get("underlay"):
            under = fit["underlay"]
            t_own = np.where(carry["w0"] >= carry["w1"], carry["t0"], carry["t1"])
            src = duplicate_faces(solo, carry["hanging"] & (t_own >= float(under["take"][0])) & (t_own <= float(under["take"][1])))
            more, carry = mane_underlay(carry, src, under)
            new = np.vstack([new, more])
            rec["mane"]["underlay_vertices"] = int(len(src))
        print(f"  MANE_AUDIT {part['out']:16s}: " + json.dumps(rec["mane"]))
    elif kind == "ring":
        new, pct = fit_ring(pts, body, **fit)
        rec["embedded_pct"] = pct * 100.0
        print(f"  RING_FIT {part['out']:16s}: center={np.round(new.mean(0), 3)} embedded={pct * 100:.1f}%")
    else:
        raise ValueError(f"unknown fit kind {kind!r}")
    if "audit" in rec:
        m = rec["audit"]
        print(f"  FIT_AUDIT {part['out']:16s}: gap_p50={m['inner_gap_p50_mm']:+.1f}mm gap_p90={m['inner_gap_p90_mm']:+.1f}mm "
              f"poke={m['skin_poke_pct']:.2f}%")
    set_world_pts(solo, new)
    rec.update(bind_and_export(body, solo, out_dir / f"{part['out']}.glb", part["bind"], part.get("chains"), cord, carry))
    return rec


def _blender_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="wearable_fit.py -- fit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit", help="Fit every part of a recipe (or --only some) and export bound GLBs")
    f.add_argument("recipe", type=Path)
    f.add_argument("--only", nargs="*", default=None, help="Output names to fit (default: all)")
    f.add_argument("--out-dir", type=Path, help="Override the recipe's out_dir (e.g. a scratch dir for regression)")
    f.add_argument("--audit", type=Path, help="Write every FIT_AUDIT / CHAIN_AUDIT as JSON here")
    a = ap.parse_args(argv)
    recipe = json.loads(a.recipe.read_text())
    root = Path(recipe.get("root", "."))
    out_dir = a.out_dir or (root / recipe["out_dir"])
    records = []
    for part in recipe["parts"]:
        if a.only and part["out"] not in a.only:
            continue
        records.append(fit_part(a.recipe.parent, recipe, part, out_dir))
    if a.audit:
        a.audit.parent.mkdir(parents=True, exist_ok=True)
        a.audit.write_text(json.dumps(records, indent=1))
    bad = [r["out"] for r in records for c in r.get("chains", []) if not c["ok"]]
    print(f"WEARABLE_FIT DONE: {len(records)} parts -> {out_dir}" + (f" (non-monotonic chains: {bad})" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    if "--" in sys.argv:
        raise SystemExit(_blender_main(sys.argv[sys.argv.index("--") + 1 :]))
    if "--test" in sys.argv:
        raise SystemExit(_self_test())
    if len(sys.argv) > 1 and sys.argv[1] == "compare":
        raise SystemExit(_compare_cli(sys.argv[2:]))
    print(__doc__)
