#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""Long matted hair as opaque tapered locks on spring chains, grown over a rigged body in REST pose.

The construction `references/lowpoly-fidelity.md` section 7 asks for (never a decimated hair sculpt): roots are
cast onto the skull above a hairline, each lock's guide leaves its root along the scalp, bends toward gravity and
is draped over the body like a rope (wearable_fit's `drape_polyline`), and a flattened tube that tapers to a point
is swept along it. A scalp cap (the body's own skull faces, lifted) hides the scalp between roots. Locks are grouped
by azimuth into spring chains (`acc_<name>_<chain>_<bone>`): the part of a lock that lies on the head rides the
head bone, the free part follows its group's chain, and no vertex blends across groups, so locks part instead of
stretching into sheets.

Recipe (JSON, coordinates in Blender world: Z up, -Y front, metres):
  body, out (GLB), name (chain prefix), seed
  cranium_center [x,y,z], head_bone ("Head"), on_head_radius (m: guide points nearer the cranium centre than this
      ride the head bone)
  anchor: "head" (default: the scalp cap and the on-head part of every lock ride the head bone, every chain roots
      on it) or "skin" (they ride the bones of the body skin under them, as cloth takes the weights of the skin it
      lies on, and each chain roots on the bone carrying the skin under its first joint, so hair lying on the nape
      and back moves with the neck and back instead of cutting through them when the head turns or the back bends)
  hairline: {"back_deg", "front_deg"} lowest root elevation (deg above horizontal, seen from the cranium centre)
      at the back and at the front, blended by azimuth; "side_deg" raises it over the ears (full at the sides);
      "front_cut_deg": no roots within this many degrees of straight ahead; "profile": [[|azimuth|, min elevation],
      ...] (deg, azimuth 0 at the back) replaces that blend with a piecewise-linear hairline (a high forehead, low
      nape, roots kept off the ears)
  locks: {"count" (0 builds the braids alone), "length": [min, max], "width": [root min, root max], "thickness", "tip_share", "sides",
      "rings", "fall_behind" (m behind the cranium centre where a lock starts to fall), "fall_below" (m under the cranium centre where a lock
      combed down the side of the head starts to fall instead), "converge" (pull toward
      the midline behind the head, 0 none; gathers the mass behind the neck), "bend_len" (travel
      of arc past that line over which it turns from its scalp flow to straight down),
      "flow_back" (how far a root's flow leans back vs down, 0..1), "wave_amp", "wave_cycles", "twist_deg",
      "clearance" (cord surface to skin), "hug" (m: a guide floating less than this beyond its clearance is
      pulled back onto the body, so locks lie on the scalp and back), "smooth" (passes smoothing each draped guide,
      then draped again; removes kinks where the nearest skin switches surface), "normal_smooth" (guide points each
      side averaged into a lock's facing, so its flat section does not flip), "max_side" / "max_forward" (m: a lock ends where it strays this far from the
      midline or in front of its root, never under a third of its length), "max_turn_deg" (no guide segment past
      the root turns more than this from the one before, applied after the drape: a lock bends, never folds back), "layer_depth" (extra clearance for the highest roots), "uv_tile_m",
      "converge_behind" (converge only behind the cranium centre), "taper_from" (share held at full width before
      the taper), "root_share" / "root_len" (width share at the root and the m over which it widens: fine roots),
      "belly" (width swell mid-lock), "rise_len" (m over which a lock lifts from the scalp to its clearance),
      "body_pad" (m more room from skin that does not ride the head, by the skin's head weight), "fold_cut_deg"
      (a lock ends before its first turn past this), "climb_cut" (m: a lock ends where, past its highest point, it
      climbs back more than this; hair never curls back up), "fine_edge": {"share", "band_deg"} (width share of
      locks rooted within band_deg of the hairline), "envelope": {"drop_centre", "drop_side", "half_width",
      "jitter"} (m below the highest root where a lock ends, centre to side: a V-tapered back), "lanes":
      {"half_width", "pull", "jitter", "mix", "below", "behind"} (locks hanging below and behind the cranium centre
      are steered toward their own lane across the back, so the mass spreads instead of pooling in the spine),
      "wisps": {"per_lock", "start", "overshoot", "spread", "width", "sides", "rings", "points"} (stray strands
      peeling off a lock's lower length), "tones": {"columns", "under_bias", "cap_column", "cap_v"} (each lock
      takes one tone column of an atlas made by `textures --columns`, lower layers biased darker)}
  cap: {"offset", "max_radius", "inner_offset" (m under the skin for the hidden closing layer, default 0.002),
      "hairline_pad_deg" (deg the cap stops short of the hairline, default 4)} or null
  chains: {"count", "bones", "root_band", "joint_clearance" (m off the skin for each chain joint, default 0.03),
      "group": "azimuth" (default: neighbours by root azimuth) or "path" (neighbours along their whole free length,
      so no lock rides far off its chain's axis when several share one chain), "anchor_blend" (m, with anchor
      "skin": an anchored lock or braid vertex takes the skin weights averaged along its guide over this arc either
      side, not the nearest body vertex's, so a lock lying where the head's skin meets the neck's does not shear)}
  braids: [{"azimuth_deg", "elevation_deg" (root direction from the cranium centre, as the hairline's), "length",
      "width", "cuff": [share, share] (along the braid), "pitch" (m of arc per plait turn, default 0.05), "lean"
      (forward lean of the hang, default 0.1), "leave" (m over which it turns from the scalp normal to the hang),
      "clearance", "hug", "bones" (chain `acc_<name>_b<k>_<bone>`, default 4), "tuft_locks", "cuff_gap",
      "cuff_thickness", "cuff_sides", "sides", "ring_step", "spread" (m the hang leans outward), "cuff_band" /
      "cuff_band_share" (raised end bands on the cuff), "rivets" / "rivet_rows" / "rivet_size", "tuft_round",
      "tuft_width", "tuft_thickness", "tuft_splay", "tuft_sides", "tone_column"}] (optional): three-strand plaits in
      the locks' mesh and material, each with a metal cuff in a second mesh `<name>_cuffs`, then a loose tuft

  Blender --background --python-exit-code 1 --python hair_locks.py -- build <recipe.json>
  uv run hair_locks.py textures --out <prefix> --base "#8a7a63" [--size 512 1024] [--seed 7]
      (tileable strand albedo / normal / cavity for the locks' UVs: u around a lock, v along it)
  uv run hair_locks.py textures --out <prefix> --base "#8a7a63" --columns 8 [--root-dark --spread --cool --under]
      (a lock atlas instead: tone columns darkest to lightest, darker roots, lighter crest, darker underside)
  uv run hair_locks.py --test
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from wearable_fit import drape_polyline, line_chain_weights_t, polyline_at, polyline_param, smooth_polyline  # noqa: E402


# --- pure numpy -------------------------------------------------------------------------------------

def fibonacci_dirs(n: int) -> np.ndarray:
    i = np.arange(n) + 0.5
    z = 1.0 - 2.0 * i / n
    r = np.sqrt(1.0 - z * z)
    phi = i * math.pi * (3.0 - math.sqrt(5.0))
    return np.c_[r * np.cos(phi), r * np.sin(phi), z]


def azimuth_deg(d: np.ndarray) -> np.ndarray:
    """0 at the back (+Y), +-180 at the front (-Y), positive toward +X."""
    return np.degrees(np.arctan2(d[..., 0], d[..., 1]))


def elevation_deg(d: np.ndarray) -> np.ndarray:
    return np.degrees(np.arctan2(d[..., 2], np.linalg.norm(d[..., :2], axis=-1)))


def hairline_min_deg(az: np.ndarray, back_deg: float, front_deg: float, side_deg: float = 0.0,
                     profile=None) -> np.ndarray:
    """Lowest root elevation at azimuth `az`: the back-to-front blend lifted over the ears by `side_deg`, or, with
    `profile` ([[|azimuth| deg, elevation deg], ...], |azimuth| 0 at the back to 180 at the front, mirrored), that
    curve, which can draw a hairline that runs high across the forehead, recedes at the temples and drops in front
    of the ears."""
    az = np.asarray(az, dtype=np.float64)
    if profile:
        p = np.asarray(profile, dtype=np.float64)
        return np.interp(np.abs(az), p[:, 0], p[:, 1])
    blend = (1.0 - np.cos(np.radians(az))) * 0.5
    return back_deg + (front_deg - back_deg) * blend + side_deg * np.sin(np.radians(az)) ** 2


def scalp_mask(dirs: np.ndarray, back_deg: float, front_deg: float, front_cut_deg: float,
               side_deg: float = 0.0, profile=None) -> np.ndarray:
    az = azimuth_deg(dirs)
    el_min = hairline_min_deg(az, back_deg, front_deg, side_deg, profile)
    return (elevation_deg(dirs) >= el_min) & (np.abs(az) <= 180.0 - front_cut_deg)


def comb_dir(normal: np.ndarray, flow_back: float, x_off: float, converge: float) -> np.ndarray:
    """The comb's direction on the scalp where the outward normal is `normal`: back and a little down, drawn toward
    the midline by `converge` (per 10 cm of `x_off`, the point's side offset), laid flat on the scalp. Where the
    scalp faces the comb (the back of the skull) there is no "back along the scalp", so it combs down the scalp."""
    want = np.array([-converge * float(np.clip(x_off / 0.1, -1.0, 1.0)), flow_back, -(1.0 - flow_back)])
    flow = want - normal * float(want @ normal)
    if float(want @ normal) > 0.0 and np.linalg.norm(flow) < 0.6:
        down = np.array([0.0, 0.0, -1.0])
        flow = down - normal * float(down @ normal)
        if np.linalg.norm(flow) < 1e-6:
            flow = down
    return flow / max(float(np.linalg.norm(flow)), 1e-12)


def flow_prior(root: np.ndarray, normal: np.ndarray, length: float, n: int, bend_len: float,
               flow_back: float, fall_y: float, surface=None, centre_x: float = 0.0, converge: float = 0.0,
               fall_z: float = -math.inf, converge_y: float = -math.inf) -> np.ndarray:
    """A lock's undraped guide: combed along the scalp (`comb_dir`; a forehead root sweeps up and back over the
    skull) until it passes the fall line y = `fall_y` (behind the skull) or drops below z = `fall_z` (a side lock
    reaching the jaw), then turns to fall over `bend_len` of arc
    past it, still drawn toward the midline by half of `converge`. Locks rooted behind the fall line start falling at
    once. With `surface` (q -> (signed distance, outward normal) or (None, None)) the comb follows the scalp under
    each step; without it, the root's normal holds for the whole stretch on the head."""
    step = length / (n - 1)
    pts = [root]
    crossed = None
    for i in range(1, n):
        p = pts[-1]
        if crossed is None and (p[1] >= fall_y or p[2] <= fall_z):
            crossed = step * (i - 1)
        w = 0.0 if crossed is None else min((step * i - crossed) / max(bend_len, 1e-6), 1.0)
        w = w * w * (3.0 - 2.0 * w)
        nrm = normal
        if surface is not None and w < 1.0:
            sd, sn = surface(p)
            if sd is not None and sd < 0.06:
                nrm = np.asarray(sn, dtype=np.float64)
        x_off = float(p[0] - centre_x)
        # In front of `converge_y` the comb runs straight back (no midline pull), so forehead locks do not gather
        # into a knot over the brow.
        flow = comb_dir(nrm, flow_back, x_off, converge if p[1] >= converge_y else 0.0)
        down = np.array([-0.5 * converge * float(np.clip(x_off / 0.1, -1.0, 1.0)), 0.0, -1.0])
        d = flow * (1.0 - w) + down / np.linalg.norm(down) * w
        pts.append(p + step * d / np.linalg.norm(d))
    return np.array(pts)


def smooth_guide(guide: np.ndarray, iters: int) -> np.ndarray:
    """Smoothed copy of a guide with its root held (a drape can leave a kink where the nearest skin switches from
    one surface to another, such as skull to shoulder), re-walked from the root so every segment keeps its length."""
    if iters <= 0:
        return guide
    sm = smooth_polyline(guide, iters)
    out = [guide[0]]
    for i in range(1, len(guide)):
        length = float(np.linalg.norm(guide[i] - guide[i - 1]))
        d = sm[i] - sm[i - 1]
        out.append(out[-1] + length * d / max(float(np.linalg.norm(d)), 1e-12))
    return np.array(out)


def limit_turn(guide: np.ndarray, max_deg: float, keep: int = 2) -> np.ndarray:
    """A guide re-walked from the root so no segment past the first `keep` turns more than `max_deg` from the one
    before it (each keeps its length): a lock can bend, never fold back on itself."""
    seg = np.diff(guide, axis=0)
    lens = np.linalg.norm(seg, axis=1)
    dirs = seg / np.maximum(lens[:, None], 1e-12)
    lim = math.radians(max_deg)
    for i in range(keep, len(dirs)):
        prev, d = dirs[i - 1], dirs[i]
        ang = math.acos(float(np.clip(prev @ d, -1.0, 1.0)))
        if ang <= lim:
            continue
        axis = d - prev * float(prev @ d)
        if np.linalg.norm(axis) < 1e-9:
            axis = np.cross(prev, [1.0, 0.0, 0.0] if abs(prev[0]) < 0.9 else [0.0, 1.0, 0.0])
        axis /= np.linalg.norm(axis)
        dirs[i] = prev * math.cos(lim) + axis * math.sin(lim)
    return np.r_[guide[:1], guide[0] + np.cumsum(dirs * lens[:, None], axis=0)]


def clip_to_reach(guide: np.ndarray, centre_x: float, max_side: float, max_forward: float, min_share: float = 0.35
                  ) -> np.ndarray:
    """The guide cut where it first strays more than `max_side` from the midline x = `centre_x` or more than
    `max_forward` in front of (-Y) its root, resampled to the same point count: a lock that would wander out over
    a shoulder or forward across the chest ends there instead. Never shorter than `min_share` of the guide."""
    out = (np.abs(guide[:, 0] - centre_x) > max_side) | (guide[:, 1] < guide[0, 1] - max_forward)
    k = int(np.argmax(out)) if out.any() else len(guide) - 1
    k = max(k, int(math.ceil(min_share * (len(guide) - 1))))
    if k >= len(guide) - 1:
        return guide
    return polyline_at(guide[: k + 1], np.linspace(0.0, 1.0, len(guide)))


def clip_to_envelope(guide: np.ndarray, centre_x: float, top_z: float, drop_centre: float, drop_side: float,
                     half_width: float, min_share: float = 0.35) -> np.ndarray:
    """The guide cut where it first falls below the mass's lower edge, `top_z - drop`, where the drop runs from
    `drop_centre` on the midline x = `centre_x` to `drop_side` at `half_width` and beyond (quadratic in between),
    resampled to the same point count: the outer locks end higher than the central ones, so the mass tapers to the
    middle. Never shorter than `min_share` of the guide."""
    dx = np.clip(np.abs(guide[:, 0] - centre_x) / max(half_width, 1e-9), 0.0, 1.0)
    floor = top_z - (drop_centre + (drop_side - drop_centre) * dx * dx)
    out = guide[:, 2] < floor
    k = int(np.argmax(out)) if out.any() else len(guide) - 1
    k = max(k, int(math.ceil(min_share * (len(guide) - 1))))
    if k >= len(guide) - 1:
        return guide
    return polyline_at(guide[: k + 1], np.linspace(0.0, 1.0, len(guide)))


def cut_at_fold(guide: np.ndarray, max_deg: float, keep: int = 3) -> np.ndarray:
    """The guide ended just before its first segment (past the first `keep`) that turns more than `max_deg` from the
    one before, resampled to the same point count: a lock the drape folded back on itself (a hook or loop standing
    off the head) ends where it still hangs cleanly instead."""
    seg = np.diff(guide, axis=0)
    seg = seg / np.maximum(np.linalg.norm(seg, axis=1, keepdims=True), 1e-12)
    turn = np.degrees(np.arccos(np.clip(np.sum(seg[1:] * seg[:-1], axis=1), -1.0, 1.0)))
    bad = np.nonzero(turn[keep - 1:] > max_deg)[0]
    if len(bad) == 0:
        return guide
    k = int(bad[0]) + keep  # last point kept: the joint where the fold starts
    return polyline_at(guide[: k + 1], np.linspace(0.0, 1.0, len(guide)))


def cut_at_climb(guide: np.ndarray, climb: float, keep: int = 3) -> np.ndarray:
    """The guide ended where, past its highest point, it climbs more than `climb` m back above the lowest point it
    has fallen to, resampled to the same point count: hair may rise over the crown, but once falling it never
    curls back up (a lock the drape swung under and up again, a hanging U-hook)."""
    z = guide[:, 2]
    top = max(int(np.argmax(z)), keep)
    low = np.minimum.accumulate(z[top:])
    bad = np.nonzero(z[top:] - low > climb)[0]
    if len(bad) == 0:
        return guide
    k = max(top + int(np.argmin(z[top: top + int(bad[0]) + 1])), keep)  # its lowest point before the climb
    return polyline_at(guide[: k + 1], np.linspace(0.0, 1.0, len(guide)))


def settle_root(guide: np.ndarray, surface, clear: float, root_clear: float, rise_len: float) -> np.ndarray:
    """A guide whose first `rise_len` metres of arc lie closer to the skin, easing from `root_clear` at the root to
    `clear` (smoothstep): a lock leaves the scalp at a shallow angle instead of jumping straight to its draped
    height, so a hairline reads as hair growing out of skin rather than a ledge. `surface(q)` returns (signed
    distance, outward normal) or (None, None); points already nearer the skin than the ramp stay put."""
    if rise_len <= 0.0:
        return guide
    arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(guide, axis=0), axis=1))]
    out = guide.copy()
    for i in range(1, len(guide)):
        if arc[i] >= rise_len:
            break
        s = arc[i] / rise_len
        want = root_clear + (clear - root_clear) * s * s * (3.0 - 2.0 * s)
        sd, nrm = surface(out[i])
        if sd is not None and sd > want:
            out[i] = out[i] - np.asarray(nrm) * (sd - want)
    return out


def smooth_rows(v: np.ndarray, half: int) -> np.ndarray:
    """Moving average of unit vectors along a guide (`half` points each side), renormalised."""
    if half <= 0:
        return v
    out = np.array([v[max(i - half, 0):i + half + 1].mean(axis=0) for i in range(len(v))])
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


def lock_tube(guide: np.ndarray, outward: np.ndarray, width: float, thickness: float, tip_share: float, sides: int,
              rings: int, wave_amp: float, wave_cycles: float, wave_phase: float, twist_deg: float, uv_tile: float,
              taper_from: float | None = None, root_share: float = 1.0, root_len: float = 0.12,
              uv_column: tuple[int, int] | None = None, belly: float = 0.0
              ) -> tuple[np.ndarray, list[tuple[int, ...]], np.ndarray, np.ndarray]:
    """Flattened tube along `guide`, wide across the body and thin away from it (`outward` per guide point),
    tapering to one tip vertex. Without `taper_from` the section narrows from the root as t^1.4 to `tip_share`;
    with it, the section holds full size to arc share `taper_from` and then narrows (t^1.2) to `tip_share`, a
    pointed tip. `root_share` < 1 starts the lock that much finer at the root and grows it to full size over
    `root_len` of its arc. `uv_column` = (k, n) maps the lock into column k of n across u and spreads v once over
    its whole length (0 root, 1 tip) instead of tiling every `uv_tile` metres, so a strand atlas can give each lock
    its own tone and darken its root. `belly` widens (not thickens) the middle of the lock by that share (sin
    over the arc), as a clump fans out below its root before it gathers to its tip. Returns verts, faces (quads/tris), per-face-corner UVs and each vertex's arc
    share along the lock (0 root, 1 tip)."""
    t_rings = np.linspace(0.0, 1.0, rings) ** 1.15
    c = polyline_at(guide, t_rings)
    tg = np.gradient(c, axis=0)
    tg /= np.maximum(np.linalg.norm(tg, axis=1, keepdims=True), 1e-12)
    out_n = np.array([np.interp(t_rings, np.linspace(0, 1, len(guide)), outward[:, k]) for k in range(3)]).T
    length = float(np.linalg.norm(np.diff(guide, axis=0), axis=1).sum())
    verts, shares = [], []
    for i, t in enumerate(t_rings[:-1]):
        n = out_n[i] - tg[i] * float(out_n[i] @ tg[i])
        n /= max(float(np.linalg.norm(n)), 1e-12)
        b = np.cross(tg[i], n)
        ang = math.radians(twist_deg) * t
        n, b = n * math.cos(ang) + b * math.sin(ang), -n * math.sin(ang) + b * math.cos(ang)
        if taper_from is None:
            taper = 1.0 - (1.0 - tip_share) * t ** 1.4
        else:
            s = min(max((t - taper_from) / max(1.0 - taper_from, 1e-6), 0.0), 1.0)
            taper = 1.0 - (1.0 - tip_share) * s ** 1.2
        if root_share < 1.0:
            g = min(t / max(root_len, 1e-6), 1.0)
            taper *= root_share + (1.0 - root_share) * g * g * (3.0 - 2.0 * g)
        centre = c[i] + b * wave_amp * math.sin(2.0 * math.pi * wave_cycles * t + wave_phase) * min(t * 4.0, 1.0)
        for k in range(sides):
            a = 2.0 * math.pi * k / sides
            wide = 1.0 + belly * math.sin(math.pi * t)
            verts.append(centre + b * (0.5 * width * wide * taper * math.cos(a)) + n * (0.5 * thickness * taper * math.sin(a)))
            shares.append(t)
    tip = len(verts)
    verts.append(c[-1])
    shares.append(1.0)
    if uv_column is None:
        u_of = lambda x: x  # noqa: E731
        v_of = lambda t: t * length / uv_tile  # noqa: E731
    else:
        col, n_col = uv_column
        u_of = lambda x: (col + 0.04 + 0.92 * x) / n_col  # noqa: E731
        v_of = lambda t: 0.002 + 0.996 * t  # noqa: E731
    faces, uvs = [], []
    for i in range(rings - 2):
        for k in range(sides):
            k1 = (k + 1) % sides
            faces.append((i * sides + k, i * sides + k1, (i + 1) * sides + k1, (i + 1) * sides + k))
            v0, v1 = v_of(t_rings[i]), v_of(t_rings[i + 1])
            u0, u1 = u_of(k / sides), u_of((k + 1) / sides)
            uvs.append([(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
    last = (rings - 2) * sides
    for k in range(sides):
        k1 = (k + 1) % sides
        faces.append((last + k, last + k1, tip))
        v0, v1 = v_of(t_rings[-2]), v_of(1.0)
        uvs.append([(u_of(k / sides), v0), (u_of((k + 1) / sides), v0), (u_of((k + 0.5) / sides), v1)])
    faces.append(tuple(range(sides - 1, -1, -1)))
    uvs.append([(u_of(0.5 + 0.4 * math.cos(2 * math.pi * k / sides)), v_of(0.0)) for k in range(sides - 1, -1, -1)])
    return np.array(verts), faces, uvs, np.array(shares)


def guide_frames(guide: np.ndarray, outward: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Points, tangents, outward normals (made square to the tangent) and binormals at arc shares `t`."""
    c = polyline_at(guide, t)
    tg = np.gradient(c, axis=0)
    tg /= np.maximum(np.linalg.norm(tg, axis=1, keepdims=True), 1e-12)
    n = np.array([np.interp(t, np.linspace(0, 1, len(guide)), outward[:, k]) for k in range(3)]).T
    n = n - tg * np.sum(n * tg, axis=1, keepdims=True)
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    return c, tg, n, np.cross(tg, n)


def wisp_guide(guide: np.ndarray, outward: np.ndarray, start: float, overshoot: float, side: float, spread: float,
               n: int = 10) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A stray wisp peeling off a lock: it follows `guide` from arc share `start`, drifts sideways (along the
    binormal, `side` in -1..1) by up to `spread` metres toward its end, and runs `overshoot` (share of the lock's
    arc) past the lock's tip along its last direction, so the lock ends in a ragged fan instead of one point.
    Returns the wisp's guide, its outward normals and each point's arc share along the parent lock (may pass 1)."""
    t = np.linspace(start, 1.0, n)
    c, tg, nrm, b = guide_frames(guide, outward, t)
    length = float(np.linalg.norm(np.diff(guide, axis=0), axis=1).sum())
    s = np.linspace(0.0, 1.0, n)
    extra = overshoot * length * s[:, None] * s[:, None]
    pts = c + b * (side * spread * s * s)[:, None] + tg[-1] * extra
    shares = t + overshoot * s * s
    return pts, nrm, shares


def braid_strands(guide: np.ndarray, outward: np.ndarray, width: float, pitch: float, share_end: float, sides: int,
                  ring_step: float, uv_tile: float, uv_column: tuple[int, int] | None = None
                  ) -> tuple[np.ndarray, list[tuple[int, ...]], list, np.ndarray]:
    """A three-strand plait along `guide` from its root to arc share `share_end`: three round tubes, each swinging
    across the plait's width (`width`, along the binormal) once per `pitch` metres of arc and over/under its
    neighbours (along the outward normal) twice per pitch, a third of a turn apart. The plait narrows a little
    toward its end and starts thin at the root, where it leaves the scalp. Returns verts, faces, per-face-corner
    UVs (u around a strand, v along it, as the locks; with `uv_column` = (k, n), u in column k of n and v across
    the atlas's mid-length band, as `lock_tube`) and each vertex's arc share along the guide."""
    length = float(np.linalg.norm(np.diff(guide, axis=0), axis=1).sum())
    rings = max(int(length * share_end / ring_step), 4) + 1
    t = np.linspace(0.0, share_end, rings)
    c, _, n, b = guide_frames(guide, outward, t)
    r = width * 0.27
    verts, faces, uvs, shares = [], [], [], []
    for k in range(3):
        base = len(verts)
        for i, ti in enumerate(t):
            u = ti / max(share_end, 1e-9)
            scale = (0.85 + 0.15 * min(u * 12.0, 1.0)) * (1.0 - 0.15 * u)
            phi = 2.0 * math.pi * (ti * length / pitch) + 2.0 * math.pi * k / 3.0
            centre = c[i] + b[i] * (0.5 * width - r) * scale * math.sin(phi) + n[i] * 0.5 * r * scale * math.sin(2.0 * phi)
            for s in range(sides):
                a = 2.0 * math.pi * s / sides
                verts.append(centre + (b[i] * math.cos(a) + n[i] * math.sin(a)) * r * scale)
                shares.append(ti)
        if uv_column is None:
            u_of = lambda x: x  # noqa: E731
            v_of = lambda ti: ti * length / uv_tile  # noqa: E731
        else:
            u_of = lambda x: (uv_column[0] + 0.04 + 0.92 * x) / uv_column[1]  # noqa: E731
            v_of = lambda ti: 0.3 + 0.4 * ti / max(share_end, 1e-9)  # noqa: E731
        for i in range(rings - 1):
            v0, v1 = v_of(t[i]), v_of(t[i + 1])
            for s in range(sides):
                s1 = (s + 1) % sides
                faces.append((base + i * sides + s, base + i * sides + s1, base + (i + 1) * sides + s1, base + (i + 1) * sides + s))
                uvs.append([(u_of(s / sides), v0), (u_of((s + 1) / sides), v0), (u_of((s + 1) / sides), v1), (u_of(s / sides), v1)])
        for ring, rev in ((0, True), (rings - 1, False)):
            ids = [base + ring * sides + s for s in range(sides)]
            faces.append(tuple(reversed(ids)) if rev else tuple(ids))
            uvs.append([(u_of(0.5), v_of(0.0))] * sides)
    return np.array(verts), faces, uvs, np.array(shares)


def cuff_shell(guide: np.ndarray, outward: np.ndarray, share_a: float, share_b: float, radius: float, thickness: float,
               sides: int, band: float = 0.0, band_share: float = 0.2, rivets: int = 0, rivet_rows: int = 2,
               rivet_size: float = 0.0) -> tuple[np.ndarray, list[tuple[int, ...]], list, np.ndarray]:
    """A closed metal sleeve round `guide` between arc shares `share_a` and `share_b`: outer and inner wall and two
    end rims, `thickness` thick. `band` > 0 raises a rolled band that much proud at each end, `band_share` of the
    sleeve's length tall; `rivets` > 0 sets that many round-headed rivets (closed octahedra of `rivet_size`,
    half sunk) round the sleeve in `rivet_rows` rows between the bands. Returns verts, faces, per-face-corner UVs
    and each vertex's arc share."""
    if band > 0.0:
        bs = min(max(band_share, 0.02), 0.45)
        prof = [(0.0, radius + band), (bs, radius + band), (bs + 0.02, radius), (1.0 - bs - 0.02, radius),
                (1.0 - bs, radius + band), (1.0, radius + band)]
    else:
        prof = [(0.0, radius), (1.0, radius)]
    u_prof = np.array([p[0] for p in prof])
    t = share_a + (share_b - share_a) * u_prof
    c, _, n, b = guide_frames(guide, outward, np.linspace(share_a, share_b, 9))
    c, n, b = (np.array([np.interp(u_prof, np.linspace(0, 1, 9), arr[:, k]) for k in range(3)]).T for arr in (c, n, b))
    m = len(prof)
    verts, shares = [], []
    for wall in range(2):
        for i in range(m):
            rad = prof[i][1] if wall == 0 else radius - thickness
            for s in range(sides):
                a = 2.0 * math.pi * s / sides
                verts.append(c[i] + (b[i] * math.cos(a) + n[i] * math.sin(a)) * rad)
                shares.append(t[i])

    def vid(wall: int, ring: int, s: int) -> int:
        return wall * m * sides + ring * sides + (s % sides)

    faces, uvs = [], []
    for s in range(sides):
        u0, u1 = s / sides, (s + 1) / sides
        for i in range(m - 1):
            v0, v1 = float(u_prof[i]), float(u_prof[i + 1])
            faces.append((vid(0, i, s), vid(0, i, s + 1), vid(0, i + 1, s + 1), vid(0, i + 1, s)))
            uvs.append([(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
            faces.append((vid(1, i, s + 1), vid(1, i, s), vid(1, i + 1, s), vid(1, i + 1, s + 1)))
            uvs.append([(u1, v0), (u0, v0), (u0, v1), (u1, v1)])
        faces.append((vid(1, 0, s), vid(1, 0, s + 1), vid(0, 0, s + 1), vid(0, 0, s)))
        faces.append((vid(0, m - 1, s), vid(0, m - 1, s + 1), vid(1, m - 1, s + 1), vid(1, m - 1, s)))
        uvs.extend([[(u0, 0.0), (u1, 0.0), (u1, 1.0), (u0, 1.0)]] * 2)
    if rivets > 0 and rivet_size > 0.0:
        rows = max(int(rivet_rows), 1)
        lo, hi = (prof[2][0], prof[3][0]) if band > 0.0 else (0.15, 0.85)
        per_row = max(rivets // rows, 1)
        for r_i in range(rows):
            u = lo + (hi - lo) * (r_i + 0.5) / rows
            cc_, _, nn, bb = guide_frames(guide, outward, np.array([share_a + (share_b - share_a) * u] * 2))
            tg = np.cross(nn[0], bb[0])
            for j in range(per_row):
                a = 2.0 * math.pi * (j + 0.5 * (r_i % 2)) / per_row
                radial = bb[0] * math.cos(a) + nn[0] * math.sin(a)
                ctr = cc_[0] + radial * radius
                side = np.cross(tg, radial)
                base = len(verts)
                for d in (radial, -radial, side, -side, tg, -tg):
                    verts.append(ctr + d * rivet_size)
                    shares.append(share_a + (share_b - share_a) * u)
                # Octahedron: +r 0, -r 1, +s 2, -s 3, +t 4, -t 5 (outward winding).
                for a_, b_, c_ in ((0, 2, 4), (0, 4, 3), (0, 3, 5), (0, 5, 2), (1, 4, 2), (1, 3, 4), (1, 5, 3), (1, 2, 5)):
                    faces.append((base + a_, base + b_, base + c_))
                    uvs.append([(0.5, 0.5), (0.55, 0.5), (0.5, 0.55)])
    return np.array(verts), faces, uvs, np.array(shares)


def group_by_azimuth(az: np.ndarray, count: int) -> np.ndarray:
    """Contiguous azimuth groups of near-equal size, numbered from -X side to +X side."""
    order = np.argsort(az)
    groups = np.empty(len(az), dtype=int)
    for rank, idx in enumerate(order):
        groups[idx] = min(rank * count // len(az), count - 1)
    return groups


def group_by_path(paths: np.ndarray, count: int, seed: int = 0, iters: int = 30) -> np.ndarray:
    """Locks grouped into `count` chains by where their whole free length runs (k-means on the flattened, resampled
    paths, seeded by farthest-point picks), so every chain's locks lie together root to tip and none rides far off
    its chain's axis. Groups are renumbered by mean azimuth order of their members' first points (x vs y), -X first."""
    n = len(paths)
    count = min(count, n)
    flat = paths.reshape(n, -1)
    rng = np.random.default_rng(seed)
    centres = [flat[int(rng.integers(n))]]
    for _ in range(1, count):
        d = np.min([np.sum((flat - c) ** 2, axis=1) for c in centres], axis=0)
        centres.append(flat[int(np.argmax(d))])
    centres = np.array(centres)
    labels = np.zeros(n, dtype=int)
    for _ in range(iters):
        dist = np.sum((flat[:, None, :] - centres[None, :, :]) ** 2, axis=2)
        new = np.argmin(dist, axis=1)
        for g in range(count):
            if not np.any(new == g):
                far = int(np.argmax(np.min(dist, axis=1)))
                new[far] = g
        if np.array_equal(new, labels) and _ > 0:
            break
        labels = new
        centres = np.array([flat[labels == g].mean(axis=0) for g in range(count)])
    first = paths[:, 0, :]
    order = np.argsort([np.mean(np.arctan2(first[labels == g, 0], first[labels == g, 1])) for g in range(count)])
    remap = np.empty(count, dtype=int)
    remap[order] = np.arange(count)
    return remap[labels]


def lock_weights(shares: np.ndarray, t_free: float, n_bones: int, root_band: float) -> tuple[np.ndarray, np.ndarray]:
    """Head weight for the part of a lock that lies on the head, chain weights (root -> tip) for the rest."""
    u = np.clip((shares - t_free) / max(1.0 - t_free, 1e-6), 0.0, 1.0)
    w, root = line_chain_weights_t(u, n_bones, root_band)
    root = np.where(shares <= t_free, 1.0, root)
    w[shares <= t_free] = 0.0
    return w, root


def skin_share(root_w: np.ndarray, skin: list[dict[str, float]]) -> list[dict[str, float]]:
    """Split each vertex's anchored weight `root_w` over the skin bones under it, in the skin's proportions."""
    out = []
    for w, groups in zip(root_w, skin):
        total = sum(groups.values())
        out.append({b: float(w) * g / total for b, g in groups.items()} if total > 0 and w > 0 else {})
    return out


def strand_maps(w: int, h: int, base_rgb: np.ndarray, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Tileable strand height field (strands run along v) as albedo, tangent normal (+Y green) and cavity."""
    rng = np.random.default_rng(seed)
    x = np.arange(w)[None, :] / w
    y = np.arange(h)[:, None] / h
    height = np.zeros((h, w))
    for _ in range(int(w / 5)):
        cx = rng.uniform(0, 1)
        width = rng.uniform(0.004, 0.014)
        drift = rng.uniform(0.004, 0.02) * np.sin(2 * math.pi * (y * rng.integers(1, 4) + rng.uniform(0, 1)))
        d = np.abs(((x - cx - drift + 0.5) % 1.0) - 0.5)
        height = np.maximum(height, rng.uniform(0.5, 1.0) * np.clip(1.0 - d / width, 0.0, 1.0) ** 0.7)
    clump = 0.5 + 0.5 * np.sin(2 * math.pi * (x * 3 + 0.15 * np.sin(2 * math.pi * y * 2)))
    height = 0.75 * height + 0.25 * clump
    gy, gx = np.gradient(height * 6.0)
    nrm = np.dstack([-gx, gy, np.ones_like(height)])
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    blur = (height + np.roll(height, 2, 1) + np.roll(height, -2, 1) + np.roll(height, 3, 0) + np.roll(height, -3, 0)) / 5
    cavity = np.clip(0.35 + 0.9 * blur, 0.0, 1.0)
    tint = 0.72 + 0.4 * height + 0.08 * rng.standard_normal((1, w))
    albedo = np.clip(base_rgb[None, None, :] * tint[..., None], 0.0, 1.0)
    return albedo, nrm * 0.5 + 0.5, cavity


def lock_atlas(w: int, h: int, base_rgb: np.ndarray, seed: int, columns: int, root_dark: float = 0.5,
               spread: float = 0.3, cool: float = 0.1, under: float = 0.45) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Strand atlas for locks mapped with `lock_tube(uv_column=...)`: `columns` tone columns across u, darkest
    (column 0) to lightest, each `spread` apart in value, the darker ones cooled by `cool` (the shadowed under-layer
    reads grey-brown, the crests warm); v runs root (0) to tip (1), darkened by `root_dark` at the root and easing
    out over the first 15%. Within a column, u runs once round the lock: the underside (u 0.75, facing the body)
    is darkened by `under` and the crest (u 0.25) lifted, so each lock carries its own shadow line where it overlaps
    the next instead of uniform stripes. A few soft strands run along v. Returns albedo, tangent normal, cavity."""
    rng = np.random.default_rng(seed)
    x = np.arange(w)[None, :] / w
    y = np.arange(h)[:, None] / h
    col = np.minimum((x * columns).astype(int), columns - 1)
    local = np.clip((x * columns - col - 0.04) / 0.92, 0.0, 1.0)
    height = np.zeros((h, w))
    for _ in range(int(w / 10)):
        cx = rng.uniform(0, 1)
        width = rng.uniform(0.003, 0.008)
        drift = rng.uniform(0.002, 0.008) * np.sin(2 * math.pi * (y * rng.integers(1, 3) + rng.uniform(0, 1)))
        d = np.abs(((x - cx - drift + 0.5) % 1.0) - 0.5)
        height = np.maximum(height, rng.uniform(0.3, 0.7) * np.clip(1.0 - d / width, 0.0, 1.0) ** 0.8)
    crest = np.cos(2.0 * math.pi * (local - 0.25))  # +1 on the crest, -1 on the underside
    shade = 1.0 + 0.18 * np.clip(crest, 0.0, 1.0) - under * np.clip(-crest, 0.0, 1.0) ** 1.5
    tone = 1.0 - spread * 0.5 + spread * col / max(columns - 1, 1)
    root = 1.0 - root_dark * (1.0 - np.clip(y / 0.15, 0.0, 1.0)) ** 2
    tip = 1.0 + 0.08 * np.clip((y - 0.75) / 0.25, 0.0, 1.0)
    value = tone * shade * root * tip * (0.9 + 0.18 * height)
    cooled = base_rgb[None, None, :] * (1.0 - cool * (1.0 - col / max(columns - 1, 1)))[..., None] \
        + cool * (1.0 - col / max(columns - 1, 1))[..., None] * base_rgb.mean() * np.ones(3)[None, None, :]
    albedo = np.clip(cooled * value[..., None], 0.0, 1.0)
    gy, gx = np.gradient(height * 3.0)
    nrm = np.dstack([-gx, gy, np.ones_like(height)])
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    cavity = np.clip(0.55 + 0.45 * shade - 0.25 * (1.0 - root) + 0.1 * height, 0.0, 1.0)
    return albedo, nrm * 0.5 + 0.5, cavity


def _self_test() -> int:
    d = fibonacci_dirs(400)
    assert np.allclose(np.linalg.norm(d, axis=1), 1.0) and abs(d[:, 2].mean()) < 0.01
    assert abs(azimuth_deg(np.array([0.0, 1.0, 0.0]))) < 1e-9 and abs(abs(azimuth_deg(np.array([0.0, -1.0, 0.0]))) - 180) < 1e-9
    m = scalp_mask(d, -30.0, 30.0, 40.0)
    back_low = np.array([0.0, 0.9, -0.4]) / np.linalg.norm([0.0, 0.9, -0.4])
    front_low = np.array([0.0, -0.9, 0.2]) / np.linalg.norm([0.0, -0.9, 0.2])
    assert scalp_mask(back_low[None], -30, 30, 40)[0] and not scalp_mask(front_low[None], -30, 30, 40)[0]
    assert 0.2 < m.mean() < 0.6, m.mean()
    ear = np.array([[1.0, 0.0, 0.1]]) / np.linalg.norm([1.0, 0.0, 0.1])
    assert scalp_mask(ear, -30, 30, 40)[0] and not scalp_mask(ear, -30, 30, 40, 15.0)[0]
    g = flow_prior(np.zeros(3), np.array([0.0, 0.0, 1.0]), 0.5, 21, 0.1, 0.8, 0.15)
    assert np.allclose(np.linalg.norm(np.diff(g, axis=0), axis=1), 0.025)
    assert g[1, 1] > 0 and np.allclose((g[-1] - g[-2]) / 0.025, [0, 0, -1], atol=1e-9)
    assert g[:, 1].max() > 0.15 and np.all(g[g[:, 1] < 0.1][:, 2] > -0.05)
    front = comb_dir(np.array([0.0, -0.8, 0.6]), 0.95, 0.0, 0.0)
    assert front[1] > 0.3 and front[2] > 0.3, front
    side = comb_dir(np.array([1.0, 0.0, 0.0]), 0.95, 0.12, 0.5)
    assert side[0] == 0.0 and side[1] > 0.9
    behind = comb_dir(np.array([0.3, 0.6, 0.0]) / np.linalg.norm([0.3, 0.6, 0.0]), 0.95, 0.12, 0.5)
    assert behind[0] < 0.0, behind

    def ball(q):
        return float(np.linalg.norm(q)) - 0.1, q / max(float(np.linalg.norm(q)), 1e-12)

    fore = np.array([0.0, -0.08, 0.06])
    g_fore = flow_prior(fore, fore / 0.1, 0.25, 26, 0.05, 0.95, 0.06, surface=ball)
    on_head = g_fore[g_fore[:, 1] < 0.04]
    assert g_fore[:, 2].max() > 0.09 and np.abs(np.linalg.norm(on_head, axis=1) - 0.1).max() < 0.02, g_fore
    g_side = flow_prior(np.array([0.1, 0.0, 0.0]), np.array([1.0, 0.0, 0.0]), 0.3, 31, 0.02, 0.0, 1.0, fall_z=-0.05)
    assert np.allclose(np.diff(g_side[-5:], axis=0) / 0.01, [0, 0, -1], atol=1e-9) and g_side[:, 1].max() < 1e-9
    g_back = flow_prior(np.zeros(3), np.array([0.0, 1.0, 0.0]), 0.2, 9, 0.1, 0.95, 0.5)
    assert abs(g_back[1, 0]) < 1e-9 and g_back[1, 2] < 0, g_back[1]
    guide = np.c_[np.zeros(11), np.zeros(11), np.linspace(1, 0, 11)]
    v, f, uv, sh = lock_tube(guide, np.tile([0.0, -1.0, 0.0], (11, 1)), 0.06, 0.02, 0.1, 6, 8, 0.0, 1.0, 0.0, 0.0, 0.25)
    assert len(v) == 6 * 7 + 1 and len(f) == 6 * 6 + 6 + 1 and len(uv) == len(f)
    ring0 = v[:6] - guide[0]
    assert abs(np.abs(ring0[:, 0]).max() - 0.03) < 1e-6 and 0.008 < np.abs(ring0[:, 1]).max() <= 0.01 + 1e-9
    assert sh[0] == 0.0 and sh[-1] == 1.0 and np.allclose(v[-1], [0, 0, 0])
    assert max(max(len(x) for x in f), 3) == 6
    grp = group_by_azimuth(np.array([50.0, -90.0, 10.0, 170.0, -10.0, 90.0]), 3)
    assert list(grp) == [1, 0, 1, 2, 0, 2], grp
    a = np.c_[np.zeros(5), np.zeros(5), -np.linspace(0, 0.4, 5)]
    paths = np.array([a + [0.0, 0.0, 0.0], a + [0.01, 0.0, 0.0], a + [0.3, 0.0, 0.0], a + [0.31, 0.0, 0.0],
                      a + [0.15, 0.2, 0.0], a + [0.16, 0.2, 0.0]])
    gp = group_by_path(paths, 3)
    assert gp[0] == gp[1] and gp[2] == gp[3] and gp[4] == gp[5] and len(set(gp)) == 3, gp
    w, root = lock_weights(np.linspace(0, 1, 11), 0.35, 3, 0.1)
    assert np.all(root[:4] == 1.0) and np.allclose(w.sum(1) + root, 1.0) and w[-1, 2] > 0.99
    sh = skin_share(np.array([1.0, 0.5, 0.0]), [{"Head": 3.0, "Neck": 1.0}, {"Neck": 2.0}, {"Head": 1.0}])
    assert sh[0] == {"Head": 0.75, "Neck": 0.25} and sh[1] == {"Neck": 0.5} and sh[2] == {}
    line = np.c_[np.zeros(41), np.zeros(41), np.linspace(1.0, 0.6, 41)]
    out_y = np.tile([0.0, -1.0, 0.0], (41, 1))
    v, f, uv, sh = braid_strands(line, out_y, 0.04, 0.05, 0.75, 6, 0.005, 0.25)
    assert len(uv) == len(f) and sh.max() <= 0.75 + 1e-9 and sh.min() == 0.0
    lateral = np.abs(v[:, 0]).max()
    assert 0.015 < lateral <= 0.021, lateral
    assert np.abs(v[:, 1]).max() < 0.0165 and v[:, 2].min() > 1.0 - 0.75 * 0.4 - 0.012
    centres = v.reshape(3, -1, 6, 3).mean(axis=2)
    assert np.linalg.norm(centres[0, 10] - centres[1, 10]) > 0.005
    v, f, uv, sh = cuff_shell(line, out_y, 0.7, 0.8, 0.026, 0.004, 12)
    assert len(v) == 48 and len(f) == 48 and set(np.round(sh, 6)) == {0.7, 0.8}
    rad = np.linalg.norm(v[:, :2], axis=1)
    assert np.isclose(rad.max(), 0.026) and np.isclose(rad.min(), 0.022)
    edges: dict[tuple[int, int], int] = {}
    for face in f:
        for a, b2 in zip(face, face[1:] + face[:1]):
            edges[(min(a, b2), max(a, b2))] = edges.get((min(a, b2), max(a, b2)), 0) + 1
    assert set(edges.values()) == {2}, "cuff shell must be closed"
    zig = np.c_[np.zeros(21), np.where(np.arange(21) % 2, 0.02, 0.0), -np.linspace(0, 0.4, 21)]
    sm = smooth_guide(zig, 4)
    turn = lambda g: np.degrees(np.arccos(np.clip(np.sum(np.diff(g, axis=0)[1:] * np.diff(g, axis=0)[:-1], axis=1) / (
        np.linalg.norm(np.diff(g, axis=0)[1:], axis=1) * np.linalg.norm(np.diff(g, axis=0)[:-1], axis=1)), -1, 1))).max()
    assert np.allclose(sm[0], zig[0]) and turn(sm) < 0.5 * turn(zig), (turn(sm), turn(zig))
    assert np.allclose(np.linalg.norm(np.diff(sm, axis=0), axis=1), np.linalg.norm(np.diff(zig, axis=0), axis=1))
    fold = np.array([[0, 0, 0], [0, 0, -0.1], [0, 0, -0.2], [0, 0, -0.3], [0, 0.001, -0.2], [0, 0.002, -0.1]], float)
    lt = limit_turn(fold, 45.0)
    st = np.diff(lt, axis=0) / np.linalg.norm(np.diff(lt, axis=0), axis=1, keepdims=True)
    assert np.allclose(np.linalg.norm(np.diff(lt, axis=0), axis=1), np.linalg.norm(np.diff(fold, axis=0), axis=1))
    assert np.degrees(np.arccos(np.clip(np.sum(st[1:] * st[:-1], axis=1), -1, 1))).max() <= 45.0 + 1e-6
    wander = np.c_[np.linspace(0, 0.4, 41), np.zeros(41), -np.linspace(0, 0.4, 41)]
    cl = clip_to_reach(wander, 0.0, 0.2, 1.0)
    assert len(cl) == 41 and np.isclose(cl[-1, 0], 0.21, atol=0.011) and np.allclose(cl[0], 0)
    assert np.allclose(clip_to_reach(wander, 0.0, 1.0, 1.0), wander)
    assert np.isclose(clip_to_reach(wander, 0.0, 0.01, 1.0)[-1, 0], 0.14, atol=0.011)
    flip = np.tile([0.0, 1.0, 0.0], (9, 1))
    flip[4] = [1.0, 0.0, 0.0]
    assert smooth_rows(flip, 2)[4, 1] > 0.9
    alb, nrm, cav = strand_maps(64, 128, np.array([0.5, 0.4, 0.3]), 1)
    assert alb.shape == (128, 64, 3) and nrm.shape == (128, 64, 3) and cav.shape == (128, 64)
    assert 0.0 <= alb.min() and alb.max() <= 1.0 and nrm[..., 2].min() > 0.5
    alb, nrm, cav = lock_atlas(64, 128, np.array([0.6, 0.5, 0.4]), 1, 4)
    assert alb.shape == (128, 64, 3) and cav.shape == (128, 64) and 0.0 <= alb.min() and alb.max() <= 1.0
    lum = alb.mean(axis=2)
    assert lum[60:70, 0:16].mean() < lum[60:70, 48:64].mean(), "column 0 must be the darkest tone"
    assert lum[0:4].mean() < lum[60:70].mean(), "roots must be darker than mid-length"
    assert lum[60:70, 2:6].mean() > lum[60:70, 10:14].mean(), "crest (u 0.25) lighter than underside (u 0.75)"
    v, f, uv, sh = lock_tube(guide, np.tile([0.0, -1.0, 0.0], (11, 1)), 0.06, 0.02, 0.1, 6, 8, 0.0, 1.0, 0.0, 0.0,
                             0.25, 0.4, 0.5, 0.2, (2, 4))
    us = np.array([p[0] for face in uv for p in face])
    vs = np.array([p[1] for face in uv for p in face])
    assert us.min() >= 0.5 and us.max() <= 0.75 and vs.min() >= 0.0 and vs.max() <= 1.0
    hook = np.r_[np.c_[np.zeros(6), np.zeros(6), -np.linspace(0, 0.25, 6)], [[0.0, 0.05, -0.2], [0.0, 0.08, -0.12]]]
    cut = cut_at_fold(hook, 60.0)
    assert len(cut) == len(hook) and cut[:, 2].max() <= 1e-9 and cut[-1, 2] <= -0.2 and np.abs(cut[:, 1]).max() < 1e-9
    assert np.allclose(cut_at_fold(wander, 60.0), wander)
    u_hook = np.c_[np.zeros(9), np.linspace(0.0, 0.8, 9), [0.0, -0.1, -0.2, -0.28, -0.32, -0.31, -0.24, -0.16, -0.08]]
    climbed = cut_at_climb(u_hook, 0.02)
    assert len(climbed) == 9 and climbed[-1, 2] <= -0.319 and np.all(np.diff(climbed[:, 2]) <= 1e-9), climbed
    crown = np.c_[np.zeros(6), np.linspace(0.0, 0.5, 6), [0.0, 0.05, 0.08, 0.02, -0.1, -0.2]]
    assert np.allclose(cut_at_climb(crown, 0.02), crown)
    print("HAIR_LOCKS TEST PASS")
    return 0


# --- Blender side ------------------------------------------------------------------------------------

def _dominant_bone_lookup(body):
    """Callable: world point -> name of the bone carrying most weight at the nearest body vertex."""
    from mathutils import Vector
    from mathutils.kdtree import KDTree

    obj = body.obj
    kd = KDTree(len(body.pts))
    for i, p in enumerate(body.pts):
        kd.insert(Vector(p), i)
    kd.balance()
    names = {g.index: g.name.split(":")[-1] for g in obj.vertex_groups}
    dom = []
    for v in obj.data.vertices:
        best = max(v.groups, key=lambda g: g.weight, default=None)
        dom.append(names.get(best.group, "") if best else "")

    def lookup(q):
        _, i, _ = kd.find(Vector(q))
        return dom[i]

    return lookup


def build(recipe_path: Path) -> int:
    import bmesh
    import bpy
    from mathutils import Vector

    from wearable_fit import Body, _edit_bones, _signed_to_skin, export_bound, skin_weights_lookup

    r = json.loads(recipe_path.read_text())
    root_dir = Path(r.get("root", "."))
    body = Body((root_dir / r["body"]).resolve())
    rng = np.random.default_rng(int(r.get("seed", 7)))
    cc = np.array(r["cranium_center"], dtype=np.float64)
    hl, L, ch = r["hairline"], r["locks"], r["chains"]
    head_name = r.get("head_bone", "Head")
    bone_at = _dominant_bone_lookup(body)
    on_skin = r.get("anchor", "head") == "skin"
    skin_at = skin_weights_lookup(body) if on_skin else None

    def signed(q):
        return _signed_to_skin(body.bvh, q, 0.4)

    # "body_pad": locks keep that much more room from skin that does not ride the head (neck, shoulders, back),
    # blended by the skin's head weight, so hair crossing the nape and the shoulders clears them when the head
    # turns against them, while it still lies close on the skull.
    pad = float(L.get("body_pad", 0.0))
    if pad > 0.0:
        weights_at = skin_at or skin_weights_lookup(body)
        head_group = body.prefix + head_name

        def lock_signed(q):
            sd, nrm = signed(q)
            if sd is None:
                return sd, nrm
            w = weights_at(q)
            total = sum(w.values())
            head_w = w.get(head_group, 0.0) / total if total > 0 else 1.0
            return sd - pad * (1.0 - head_w), nrm
    else:
        lock_signed = signed

    # Roots: rays from outside the skull toward the cranium centre, kept where they land on the head bone.
    roots, normals, dirs = [], [], []
    cand = fibonacci_dirs(int(L["count"]) * 12)
    profile = hl.get("profile")

    def hairline_at(az_deg, pad: float = 0.0):
        prof = [[a, e + pad] for a, e in profile] if profile else None
        return hairline_min_deg(az_deg, hl.get("back_deg", 0.0) + pad, hl.get("front_deg", 0.0) + pad,
                                hl.get("side_deg", 0.0), prof)

    def on_scalp(dd, pad: float = 0.0):
        return (elevation_deg(dd) >= hairline_at(azimuth_deg(dd), pad)) & (
            np.abs(azimuth_deg(dd)) <= 180.0 - hl.get("front_cut_deg", 35.0))

    cand = cand[on_scalp(cand)]
    for d in cand:
        start = cc + d * 0.45
        loc, nrm, _, _ = body.bvh.ray_cast(Vector(start), Vector(-d), 0.45)
        if loc is None:
            continue
        p = np.array(loc)
        if bone_at(p) != head_name:
            continue
        roots.append(p)
        normals.append(np.array(nrm))
        dirs.append(d)
    roots, normals, dirs = (np.array(a, dtype=np.float64).reshape(-1, 3) for a in (roots, normals, dirs))
    pick = np.linspace(0, len(roots) - 1, min(int(L["count"]), len(roots))).round().astype(int)
    roots, normals, dirs = roots[pick], normals[pick], dirs[pick]
    n_locks = len(roots)
    el = elevation_deg(dirs)
    rank = (el - el.min()) / max(float(el.max() - el.min()), 1e-6) if n_locks else el
    print(f"HAIR_LOCKS roots={n_locks}" + (f" elevation {el.min():.0f}..{el.max():.0f} deg" if n_locks else " (braids only)"))
    # Height of each root above the hairline under it: roots near the edge are finer ("fine_edge").
    above = el - hairline_at(azimuth_deg(dirs))
    fe = L.get("fine_edge")
    env = L.get("envelope")
    wisp = L.get("wisps")
    tone = L.get("tones")
    rng_tone = np.random.default_rng(int(r.get("seed", 7)) + 1)  # own stream: tones never move the geometry
    lanes = L.get("lanes")
    root_half = max(float(np.abs(roots[:, 0] - cc[0]).max()), 1e-6) if n_locks else 1.0
    root_top = float(cc[2] + np.linalg.norm(roots - cc, axis=1).max()) if n_locks else float(cc[2])

    me_verts, me_faces, me_uvs, me_lock, me_share = [], [], [], [], []
    guides, t_free, kinks = [], [], []
    n_pts = 32
    for i in range(n_locks):
        length = float(rng.uniform(*L["length"]))
        width = float(rng.uniform(*L["width"]))
        thick = float(L["thickness"]) * float(rng.uniform(0.8, 1.2))
        if fe:
            g = min(max(float(above[i]) / max(float(fe.get("band_deg", 20.0)), 1e-6), 0.0), 1.0)
            fine = float(fe.get("share", 0.6)) + (1.0 - float(fe.get("share", 0.6))) * g * g * (3.0 - 2.0 * g)
            width, thick = width * fine, thick * fine
        clear = 0.5 * thick + float(L["clearance"]) + float(L.get("layer_depth", 0.0)) * float(rank[i])
        start = roots[i] - normals[i] * 0.004
        prior = flow_prior(start, normals[i], length, n_pts, float(L["bend_len"]) * float(rng.uniform(0.8, 1.2)),
                           float(L["flow_back"]), float(cc[1] + L["fall_behind"]), surface=signed, centre_x=float(cc[0]),
                           converge=float(L.get("converge", 0.0)), fall_z=float(cc[2] - L.get("fall_below", math.inf)),
                           converge_y=float(cc[1]) if L.get("converge_behind") else -math.inf)
        steer = None
        if lanes:
            # Lane: where this lock hangs across the back, its root's side offset spread to the lane width (plus
            # jitter). Below the steer line the walk is pulled toward it, so the mass covers the back evenly
            # instead of every lock sliding into the same valley of the body.
            mix = float(lanes.get("mix", 0.0))
            side_x = (1.0 - mix) * float(np.clip((roots[i, 0] - cc[0]) / root_half, -1.0, 1.0)) + mix * float(rng.uniform(-1.0, 1.0))
            lane_x = float(cc[0]) + side_x * float(lanes["half_width"]) + float(lanes.get("jitter", 0.0)) * float(rng.uniform(-1.0, 1.0))
            pull, steer_z = float(lanes.get("pull", 3.0)), float(cc[2] - lanes.get("below", 0.05))
            steer_y = float(cc[1] + lanes.get("behind", -math.inf))

            def steer(prev, d, lane_x=lane_x, pull=pull, steer_z=steer_z, steer_y=steer_y):
                if prev[2] > steer_z or prev[1] < steer_y:
                    return d
                return d + np.array([pull * (lane_x - prev[0]), 0.0, 0.0])

        def drape(g):
            return np.r_[g[:1], drape_polyline(g, lock_signed, clear, hug=float(L.get("hug", 0.0)), steer=steer)[1:]]

        guide = drape(prior)
        if int(L.get("smooth", 0)) > 0:
            guide = smooth_guide(guide, int(L["smooth"]))
            guide = drape(guide)
        if float(L.get("max_turn_deg", 0.0)) > 0.0:
            for _ in range(3):
                guide = limit_turn(guide, float(L["max_turn_deg"]))
                guide = drape(guide)
            # The drape can fold a lock where it slides into a crease; the last word is the bend limit.
            guide = limit_turn(guide, float(L["max_turn_deg"]))
            guide = limit_turn(smooth_guide(guide, 2), float(L["max_turn_deg"]))
        if "max_side" in L:
            guide = clip_to_reach(guide, float(cc[0]), float(L["max_side"]), float(L.get("max_forward", math.inf)))
        if env:
            jit = 1.0 + float(env.get("jitter", 0.0)) * float(rng.uniform(-1.0, 1.0))
            guide = clip_to_envelope(guide, float(cc[0]), root_top, float(env["drop_centre"]) * jit,
                                     float(env["drop_side"]) * jit, float(env["half_width"]))
        if float(L.get("rise_len", 0.0)) > 0.0:
            guide = settle_root(guide, signed, clear, 0.5 * thick * float(L.get("root_share", 1.0)) + 0.001,
                                float(L["rise_len"]))
        if float(L.get("fold_cut_deg", 0.0)) > 0.0:
            guide = cut_at_fold(guide, float(L["fold_cut_deg"]))
        if float(L.get("climb_cut", 0.0)) > 0.0:
            guide = cut_at_climb(guide, float(L["climb_cut"]))
        outward = smooth_rows(np.array([signed(q)[1] if signed(q)[1] is not None else normals[i] for q in guide]),
                              int(L.get("normal_smooth", 0)))
        off_head = np.linalg.norm(guide - cc, axis=1) > float(r["on_head_radius"])
        tf = float(np.argmax(off_head)) / (n_pts - 1) if off_head.any() else 1.0
        seg = np.diff(guide, axis=0)
        seg /= np.maximum(np.linalg.norm(seg, axis=1, keepdims=True), 1e-12)
        kinks.append(float(np.degrees(np.arccos(np.clip(np.sum(seg[3:] * seg[2:-1], axis=1), -1, 1))).max()))
        guides.append(guide)
        t_free.append(tf)
        column = None
        if tone:
            # Tone column: under-layer roots (low on the head) draw from the darker columns of the strand atlas.
            n_col = int(tone["columns"])
            lift = float(tone.get("under_bias", 0.0)) * (1.0 - float(rank[i]))
            column = (int(min(max(rng_tone.uniform(0.0, 1.0) - lift, 0.0), 0.999) * n_col), n_col)
        wave_c = float(L["wave_cycles"]) * float(rng.uniform(0.7, 1.3))
        wave_p = float(rng.uniform(0, 2 * math.pi))
        v, f, uv, sh = lock_tube(guide, outward, width, thick, float(L["tip_share"]), int(L["sides"]), int(L["rings"]),
                                 float(L["wave_amp"]), wave_c, wave_p, float(rng.uniform(-1, 1)) * float(L["twist_deg"]),
                                 float(L["uv_tile_m"]), L.get("taper_from"), float(L.get("root_share", 1.0)),
                                 float(L.get("root_len", 0.12)), column, float(L.get("belly", 0.0)))
        base = len(me_verts)
        me_verts.extend(v.tolist())
        me_faces.extend([tuple(base + k for k in face) for face in f])
        me_uvs.extend(uv)
        me_lock.extend([i] * len(v))
        me_share.extend(sh.tolist())
        n_wisp = 0
        if wisp:
            per = float(wisp.get("per_lock", 0.0))
            n_wisp = int(per) + int(float(rng.uniform(0.0, 1.0)) < per - int(per))
        for j in range(n_wisp):
            side = float(rng.choice([-1.0, 1.0])) * float(rng.uniform(0.4, 1.0))
            wg, wn, wsh = wisp_guide(guide, outward, float(wisp.get("start", 0.6)) * float(rng.uniform(0.85, 1.1)),
                                     float(wisp.get("overshoot", 0.08)) * float(rng.uniform(0.5, 1.2)), side,
                                     float(wisp.get("spread", 0.02)) + 0.5 * width, int(wisp.get("points", 10)))
            ww = float(wisp.get("width", 0.25)) * width
            v, f, uv, sh = lock_tube(wg, wn, ww, ww * 0.6, 0.05, int(wisp.get("sides", 3)), int(wisp.get("rings", 8)),
                                     0.4 * float(L["wave_amp"]), wave_c * 0.5, wave_p, 0.0, float(L["uv_tile_m"]),
                                     0.3, 1.0, 0.12, column)
            base = len(me_verts)
            me_verts.extend(v.tolist())
            me_faces.extend([tuple(base + k for k in face) for face in f])
            me_uvs.extend(uv)
            me_lock.extend([i] * len(v))
            me_share.extend(np.minimum(wsh[0] + (wsh[-1] - wsh[0]) * sh, 1.0).tolist())

    # Braids: a root cast onto the skull like a lock's, a guide that leaves the scalp and hangs, draped over the
    # body, plaited to a cuff, then a loose tuft. Plait and tuft join the locks' mesh (one hair material); the cuffs
    # are their own mesh (`<name>_cuffs`) for a metal material.
    cuff_verts, cuff_faces, cuff_uvs, cuff_share, cuff_of = [], [], [], [], []
    braid_guides, braid_free = [], []
    for k, bd in enumerate(r.get("braids", [])):
        az_r, el_r = math.radians(float(bd["azimuth_deg"])), math.radians(float(bd["elevation_deg"]))
        d = np.array([math.sin(az_r) * math.cos(el_r), math.cos(az_r) * math.cos(el_r), math.sin(el_r)])
        loc, nrm, _, _ = body.bvh.ray_cast(Vector(cc + d * 0.45), Vector(-d), 0.45)
        if loc is None:
            raise SystemExit(f"braid {k}: no skull under azimuth {bd['azimuth_deg']} elevation {bd['elevation_deg']}")
        root, normal = np.array(loc), np.array(nrm)
        width, length = float(bd["width"]), float(bd["length"])
        n_bp = 40
        step = length / (n_bp - 1)
        # "spread" leans the hang outward (away from the midline), so the two braids fall apart down the chest.
        out_x = math.copysign(float(bd.get("spread", 0.0)), float(root[0] - cc[0]))
        hang = np.array([out_x, -float(bd.get("lean", 0.1)), -1.0])
        hang /= np.linalg.norm(hang)
        pts = [root - normal * 0.004]
        for i in range(1, n_bp):
            w = min(step * i / max(float(bd.get("leave", 0.06)), 1e-6), 1.0)
            dirn = normal * (1.0 - w) + hang * (0.5 + w)
            pts.append(pts[-1] + step * dirn / np.linalg.norm(dirn))
        clear = 0.5 * width + float(bd.get("clearance", 0.008))
        guide = np.r_[np.array(pts[:1]), drape_polyline(np.array(pts), signed, clear, hug=float(bd.get("hug", 0.02)))[1:]]
        outward = np.array([signed(q)[1] if signed(q)[1] is not None else normal for q in guide])
        off_head = np.linalg.norm(guide - cc, axis=1) > float(r["on_head_radius"])
        tf = float(np.argmax(off_head)) / (n_bp - 1) if off_head.any() else 1.0
        braid_guides.append(guide)
        braid_free.append(tf)
        bid = n_locks + k
        ca, cb = (float(x) for x in bd["cuff"])

        def add(v, f, uv, sh):
            base = len(me_verts)
            me_verts.extend(v.tolist())
            me_faces.extend([tuple(base + j for j in face) for face in f])
            me_uvs.extend(uv)
            me_lock.extend([bid] * len(v))
            me_share.extend(sh.tolist())

        braid_col = (int(bd.get("tone_column", int(tone["columns"]) // 2)), int(tone["columns"])) if tone else None
        add(*braid_strands(guide, outward, width, float(bd.get("pitch", 0.05)), 0.5 * (ca + cb), int(bd.get("sides", 6)),
                           float(bd.get("ring_step", 0.005)), float(L["uv_tile_m"]), braid_col))
        tuft = polyline_at(guide, np.linspace(0.5 * (ca + cb), 1.0, 12))
        tuft_out = np.array([signed(q)[1] if signed(q)[1] is not None else normal for q in tuft])
        _, tg_t, n_t, b_t = guide_frames(tuft, tuft_out, np.linspace(0.0, 1.0, 12))
        n_tuft = int(bd.get("tuft_locks", 3))
        # The tuft fans out round the braid's axis (a brush, not a row of prongs): each lock leaves at its own angle
        # round the axis, splays by up to `tuft_splay` widths at its tip, and varies in length.
        splay = float(bd.get("tuft_splay", 0.25))
        t_w, t_th = float(bd.get("tuft_width", 0.5)), float(bd.get("tuft_thickness", 0.4))
        for j in range(n_tuft):
            if bd.get("tuft_round"):
                ang = 2.0 * math.pi * (j + float(rng.uniform(-0.3, 0.3))) / n_tuft
                radial = b_t * math.cos(ang) + n_t * 0.6 * math.sin(ang)
                ramp = np.linspace(0.3, 1.0, 12) ** 1.5
                cut = float(rng.uniform(0.6, 1.0))
                path = polyline_at(tuft + radial * (splay * width) * ramp[:, None], np.linspace(0.0, cut, 12))
            else:
                side = (j - 0.5 * (n_tuft - 1)) / max(0.5 * (n_tuft - 1), 1.0)
                path = tuft + b_t * (side * splay * width) * np.linspace(0.6, 1.6, 12)[:, None]
            v, f, uv, sh = lock_tube(path, tuft_out, t_w * width, t_th * width, 0.1 if not bd.get("tuft_round") else 0.04,
                                     int(bd.get("tuft_sides", 5)), 8, 0.002, 1.0,
                                     float(rng.uniform(0, 2 * math.pi)), float(rng.uniform(-20, 20)), float(L["uv_tile_m"]),
                                     uv_column=braid_col)
            add(v, f, uv, 0.5 * (ca + cb) + (1.0 - 0.5 * (ca + cb)) * sh)
        v, f, uv, sh = cuff_shell(guide, outward, ca, cb, 0.5 * width + float(bd.get("cuff_gap", 0.003)),
                                  float(bd.get("cuff_thickness", 0.004)), int(bd.get("cuff_sides", 12)),
                                  float(bd.get("cuff_band", 0.0)), float(bd.get("cuff_band_share", 0.2)),
                                  int(bd.get("rivets", 0)), int(bd.get("rivet_rows", 2)), float(bd.get("rivet_size", 0.0)))
        base = len(cuff_verts)
        cuff_verts.extend(v.tolist())
        cuff_faces.extend([tuple(base + j for j in face) for face in f])
        cuff_uvs.extend(uv)
        cuff_share.extend(sh.tolist())
        cuff_of.extend([k] * len(v))
    n_braids = len(braid_guides)

    # Scalp cap: the body's own skull faces above the hairline, lifted off the skin, closed into a thin shell (a
    # hidden layer just under the skin and a rim between the two) so the part stays watertight for the seam gate.
    cap = r.get("cap")
    if cap:
        bm = bmesh.new()
        bm.from_mesh(body.obj.data)
        bm.transform(body.obj.matrix_world)
        bm.normal_update()
        chosen = []
        for face in bm.faces:
            c = np.array(face.calc_center_median())
            d = c - cc
            dist = float(np.linalg.norm(d))
            if dist > float(cap["max_radius"]):
                continue
            if not on_scalp((d / dist)[None], float(cap.get("hairline_pad_deg", 4.0)))[0]:
                continue
            if bone_at(c) != head_name:
                continue
            chosen.append(face)
        outer, inner, uv_of = {}, {}, {}
        for face in chosen:
            for v in face.verts:
                if v.index in outer:
                    continue
                co, nrm = np.array(v.co), np.array(v.normal)
                for table, off in ((outer, float(cap["offset"])), (inner, -float(cap.get("inner_offset", 0.002)))):
                    table[v.index] = len(me_verts)
                    me_verts.append((co + nrm * off).tolist())
                    me_lock.append(-1)
                    me_share.append(0.0)
                dv = (co - cc) / np.linalg.norm(co - cc)
                uv_of[v.index] = (float(azimuth_deg(dv)) / 30.0, float(elevation_deg(dv)) / 30.0)
                if tone:
                    # With a tone atlas the cap takes one tone of it ("cap_column", "cap_v"; default the darkest
                    # root tone), so the scalp between roots reads as hair underneath.
                    uv_of[v.index] = ((int(tone.get("cap_column", 0)) + 0.04 + 0.92 * (uv_of[v.index][0] % 1.0))
                                      / int(tone["columns"]), float(tone.get("cap_v", 0.02)))
        edge_use: dict[tuple[int, int], int] = {}
        for face in chosen:
            ids = [v.index for v in face.verts]
            me_faces.append(tuple(outer[i] for i in ids))
            me_uvs.append([uv_of[i] for i in ids])
            me_faces.append(tuple(inner[i] for i in reversed(ids)))
            me_uvs.append([uv_of[i] for i in reversed(ids)])
            for a, b in zip(ids, ids[1:] + ids[:1]):
                key = (min(a, b), max(a, b))
                edge_use[key] = edge_use.get(key, 0) + 1
        for face in chosen:
            ids = [v.index for v in face.verts]
            for a, b in zip(ids, ids[1:] + ids[:1]):
                if edge_use[(min(a, b), max(a, b))] == 1:
                    me_faces.append((outer[b], outer[a], inner[a], inner[b]))
                    ua, ub = uv_of[a], uv_of[b]
                    dv_rim = 0.0 if tone else 0.05
                    me_uvs.append([ub, ua, (ua[0], ua[1] - dv_rim), (ub[0], ub[1] - dv_rim)])
        bm.free()

    mesh = bpy.data.meshes.new(r["name"])
    mesh.from_pydata(me_verts, [], me_faces)
    mesh.update()
    uvl = mesh.uv_layers.new(name="UVMap")
    for poly, uv in zip(mesh.polygons, me_uvs):
        for li, (u, v) in zip(poly.loop_indices, uv):
            uvl.data[li].uv = (u, v)
    for poly in mesh.polygons:
        poly.use_smooth = True
    part = bpy.data.objects.new(r["name"], mesh)
    bpy.context.scene.collection.objects.link(part)
    bpy.context.view_layer.objects.active = part
    part.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")
    cuffs = None
    if cuff_verts:
        cmesh = bpy.data.meshes.new(f"{r['name']}_cuffs")
        cmesh.from_pydata(cuff_verts, [], cuff_faces)
        cmesh.update()
        cuv = cmesh.uv_layers.new(name="UVMap")
        for poly, uv in zip(cmesh.polygons, cuff_uvs):
            for li, (u, v) in zip(poly.loop_indices, uv):
                cuv.data[li].uv = (u, v)
        cuffs = bpy.data.objects.new(f"{r['name']}_cuffs", cmesh)
        bpy.context.scene.collection.objects.link(cuffs)

    # Chains: one per azimuth group, joints averaged over the group's free (off-head) guide segments.
    n_chains = int(ch["count"]) if n_locks else 0
    az = azimuth_deg(roots - cc)
    if not n_locks:
        groups = np.zeros(0, dtype=int)
    elif ch.get("group", "azimuth") == "path":
        paths = np.array([polyline_at(guides[m], t_free[m] + (1.0 - t_free[m]) * np.linspace(0.0, 1.0, 8))
                          for m in range(n_locks)])
        groups = group_by_path(paths, int(ch["count"]), int(r.get("seed", 7)))
    else:
        groups = group_by_azimuth(az, int(ch["count"]))
    n_b = int(ch["bones"])
    eb, to_arm = _edit_bones(body)
    head_full = body.prefix + head_name
    names = []
    for gi in range(n_chains):
        members = np.nonzero(groups == gi)[0]
        shares = np.linspace(0.0, 1.0, n_b + 1)
        joints = np.mean([polyline_at(guides[m], t_free[m] + (1.0 - t_free[m]) * shares) for m in members], axis=0)
        # An average of locks lying on a curved surface cuts a chord through it; lift each joint back out (by the
        # locks' own distance, so with "body_pad" a joint over the neck or back keeps that extra room too).
        for j in range(1, len(joints)):
            sd, nrm = lock_signed(joints[j])
            if sd is not None and sd < float(ch.get("joint_clearance", 0.03)):
                joints[j] = joints[j] + nrm * (float(ch.get("joint_clearance", 0.03)) - sd)
        parent = eb[head_full]
        if on_skin:
            under = skin_at(joints[0])
            parent = eb[max(under, key=under.get)] if under else parent
        for b in range(n_b):
            bone = eb.new(f"acc_{r['name']}_{gi}_{b}")
            bone.head, bone.tail = to_arm(joints[b]), to_arm(joints[b + 1])
            bone.parent = parent
            bone.use_connect = b > 0
            parent = bone
            names.append(bone.name)
    braid_bones = []
    for k in range(n_braids):
        nb = int(r["braids"][k].get("bones", 4))
        joints = polyline_at(braid_guides[k], braid_free[k] + (1.0 - braid_free[k]) * np.linspace(0.0, 1.0, nb + 1))
        parent = eb[head_full]
        if on_skin:
            under = skin_at(joints[0])
            parent = eb[max(under, key=under.get)] if under else parent
        chain = []
        for b in range(nb):
            bone = eb.new(f"acc_{r['name']}_b{k}_{b}")
            bone.head, bone.tail = to_arm(joints[b]), to_arm(joints[b + 1])
            bone.parent = parent
            bone.use_connect = b > 0
            parent = bone
            chain.append(bone.name)
        braid_bones.append(chain)
    bpy.ops.object.mode_set(mode="OBJECT")

    vg_head = part.vertex_groups.new(name=head_full)
    vgs = [part.vertex_groups.new(name=n) for n in names]
    lock_arr, share_arr = np.array(me_lock), np.array(me_share)
    verts_world = np.array(me_verts, dtype=np.float64)

    # "anchor_blend" (m): an anchored lock or braid vertex takes the skin weights averaged along its guide over
    # that arc either side of its own place, rather than those of the body vertex nearest it. Neighbours on one
    # ring then share their weights and the weights change smoothly down the lock, so a lock lying where the
    # head's skin meets the neck's does not shear apart when the head turns. 0 keeps the nearest vertex's.
    blend = float(ch.get("anchor_blend", 0.0))
    guide_skin_cache: dict = {}

    def guide_skin(guide: np.ndarray, key, share: float) -> dict[str, float]:
        ck = (key, round(float(share), 4))
        if ck not in guide_skin_cache:
            arc = float(np.linalg.norm(np.diff(guide, axis=0), axis=1).sum())
            ts = np.clip(float(share) + np.linspace(-1.0, 1.0, 7) * blend / max(arc, 1e-9), 0.0, 1.0)
            acc: dict[str, float] = {}
            for q in polyline_at(guide, ts):
                under = skin_at(q)
                total = sum(under.values())
                for b, g in under.items():
                    acc[b] = acc.get(b, 0.0) + g / max(total, 1e-12) / len(ts)
            guide_skin_cache[ck] = acc
        return guide_skin_cache[ck]

    def anchor(vi: int, weight: float, under: dict[str, float] | None = None) -> None:
        if not on_skin:
            vg_head.add([vi], weight, "REPLACE")
            return
        for bone_name, bw in skin_share(np.array([weight]), [under or skin_at(verts_world[vi])])[0].items():
            vg = part.vertex_groups.get(bone_name) or part.vertex_groups.new(name=bone_name)
            vg.add([vi], bw, "REPLACE")

    for vi in np.nonzero(lock_arr < 0)[0]:
        anchor(int(vi), 1.0)
    for i in range(n_locks):
        idx = np.nonzero(lock_arr == i)[0]
        w, root_w = lock_weights(share_arr[idx], t_free[i], n_b, float(ch["root_band"]))
        g = int(groups[i])
        for row, vi in enumerate(idx):
            if root_w[row] > 1e-4:
                under = guide_skin(guides[i], ("l", i), share_arr[vi]) if on_skin and blend > 0.0 else None
                anchor(int(vi), float(root_w[row]), under)
            for b in range(n_b):
                if w[row, b] > 1e-4:
                    vgs[g * n_b + b].add([int(vi)], float(w[row, b]), "REPLACE")

    def bind_braid(obj, k: int, idx: np.ndarray, shares: np.ndarray, pos: np.ndarray) -> None:
        chain = braid_bones[k]
        w, root_w = lock_weights(shares, braid_free[k], len(chain), float(ch["root_band"]))
        groups_b = [obj.vertex_groups.get(n) or obj.vertex_groups.new(name=n) for n in chain]
        for row, vi in enumerate(idx):
            if root_w[row] > 1e-4:
                if not on_skin:
                    under = {head_full: 1.0}
                elif blend > 0.0:
                    under = guide_skin(braid_guides[k], ("b", k), shares[row])
                else:
                    under = skin_at(pos[row])
                for bone_name, bw in skin_share(np.array([root_w[row]]), [under])[0].items():
                    vg = obj.vertex_groups.get(bone_name) or obj.vertex_groups.new(name=bone_name)
                    vg.add([int(vi)], bw, "REPLACE")
            for b in range(len(chain)):
                if w[row, b] > 1e-4:
                    groups_b[b].add([int(vi)], float(w[row, b]), "REPLACE")

    for k in range(n_braids):
        idx = np.nonzero(lock_arr == n_locks + k)[0]
        bind_braid(part, k, idx, share_arr[idx], verts_world[idx])
    for obj in (part, cuffs):
        if obj is None:
            continue
        if obj is cuffs:
            of, csh, cpos = np.array(cuff_of), np.array(cuff_share), np.array(cuff_verts)
            for k in range(n_braids):
                idx = np.nonzero(of == k)[0]
                bind_braid(cuffs, k, idx, csh[idx], cpos[idx])
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)

    out = (root_dir / r["out"]).resolve()
    tris = export_bound(body, part, out, extras=[cuffs] if cuffs is not None else None)
    print(f"HAIR_LOCKS {out.name}: locks={n_locks} braids={n_braids} tris={tris} chains={n_chains}x{n_b} "
          f"free_from={np.round(np.median(t_free), 2) if t_free else 0.0} worst_turn={max(kinks, default=0.0):.0f}deg past the roots, "
          f"locks_over_60deg={sum(k > 60.0 for k in kinks)} ({out.stat().st_size / 1024:.0f} KB)")
    return 0


def _textures_cli(argv: list[str]) -> int:
    from PIL import Image

    ap = argparse.ArgumentParser(prog="hair_locks.py textures")
    ap.add_argument("--out", required=True, help="Path prefix: writes <prefix>_albedo.png, _normal.png, _cavity.png")
    ap.add_argument("--base", required=True, help="Base hair colour #rrggbb")
    ap.add_argument("--size", nargs=2, type=int, default=[512, 1024])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--columns", type=int, default=0,
                    help="Write a lock atlas with this many tone columns (for a recipe with locks.tones) instead of tiling strands")
    ap.add_argument("--root-dark", type=float, default=0.5)
    ap.add_argument("--spread", type=float, default=0.3)
    ap.add_argument("--cool", type=float, default=0.1)
    ap.add_argument("--under", type=float, default=0.45)
    a = ap.parse_args(argv)
    rgb = np.array([int(a.base[i : i + 2], 16) / 255.0 for i in (1, 3, 5)])
    if a.columns > 0:
        alb, nrm, cav = lock_atlas(a.size[0], a.size[1], rgb, a.seed, a.columns, a.root_dark, a.spread, a.cool, a.under)
    else:
        alb, nrm, cav = strand_maps(a.size[0], a.size[1], rgb, a.seed)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((alb * 255).round().astype(np.uint8)).save(f"{a.out}_albedo.png")
    Image.fromarray((nrm * 255).round().astype(np.uint8)).save(f"{a.out}_normal.png")
    Image.fromarray((cav * 255).round().astype(np.uint8)).save(f"{a.out}_cavity.png")
    print(f"HAIR_LOCKS textures -> {a.out}_{{albedo,normal,cavity}}.png")
    return 0


if __name__ == "__main__":
    if "--" in sys.argv:
        argv = sys.argv[sys.argv.index("--") + 1 :]
        if argv and argv[0] == "build":
            raise SystemExit(build(Path(argv[1])))
        raise SystemExit("usage: Blender ... --python hair_locks.py -- build <recipe.json>")
    if "--test" in sys.argv:
        raise SystemExit(_self_test())
    if len(sys.argv) > 1 and sys.argv[1] == "textures":
        raise SystemExit(_textures_cli(sys.argv[2:]))
    print(__doc__)
