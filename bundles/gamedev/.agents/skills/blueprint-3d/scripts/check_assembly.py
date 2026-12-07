# tool-scope: stage=3 route=blueprint-3d
"""Evaluated-mesh BVH assembly verifier for blueprint-3d assets (runs inside Blender).

Checks:
  [part]       manifest-driven section inventory, root-space envelope bounds, triangle budget
  [uv]         finite, non-collapsed UV coverage across all textured mesh objects
  [overlap]    BVH triangle-pair overlaps between every pair of sections
  [zfight]     same-facing coplanar overlapping triangles between any two objects (intra- and inter-section)
  [attach]     every declared "attaches_to" pair actually touches within tolerance
  [clearance]  every declared navigable box or sloped prism has ZERO intruding triangles
  [float]      graph-connected BFS support from declared ground_levels (catches airborne clusters!)
  [socket]     every declared socket sits within tolerance of its exact declared host_section

Self-test:
  blender -b --factory-startup --python-exit-code 1 -P check_assembly.py -- --test
"""
import argparse
import collections
import math
import sys

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def _world_mesh(ob, dg, inv_root=None):
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    me.calc_loop_triangles()
    mw = (inv_root @ ev.matrix_world) if inv_root is not None else ev.matrix_world
    verts = [mw @ v.co for v in me.vertices]
    tris = [tuple(lt.vertices) for lt in me.loop_triangles]
    mat_slots = [m.name if m else "" for m in me.materials]
    tri_mats = [
        mat_slots[lt.material_index] if lt.material_index < len(mat_slots) else ""
        for lt in me.loop_triangles
    ]
    uv_status = "ok"
    if len(me.uv_layers) == 0:
        uv_status = "missing"
    elif me.uv_layers.active and len(me.loops) > 0:
        uv_data = me.uv_layers.active.data
        u_min = v_min = float("inf")
        u_max = v_max = float("-inf")
        non_finite = False
        for loop_uv in uv_data:
            u, v = loop_uv.uv.x, loop_uv.uv.y
            if not (math.isfinite(u) and math.isfinite(v)):
                non_finite = True
                break
            if u < u_min: u_min = u
            if u > u_max: u_max = u
            if v < v_min: v_min = v
            if v > v_max: v_max = v
        if non_finite:
            uv_status = "non_finite"
        elif (u_max - u_min) * (v_max - v_min) < 1e-9 and len(tris) > 0:
            uv_status = "collapsed"
    ev.to_mesh_clear()
    return verts, tris, tri_mats, uv_status


def _tri_overlap_area_2d(p0, p1, p2, q0, q1, q2, normal):
    """Return 2D intersection area of two coplanar triangles projected onto `normal`'s plane."""
    ax = Vector((1.0, 0.0, 0.0)) if abs(normal.x) < 0.8 else Vector((0.0, 1.0, 0.0))
    u = normal.cross(ax).normalized()
    v = normal.cross(u).normalized()
    poly_p = [(p.dot(u), p.dot(v)) for p in (p0, p1, p2)]
    poly_q = [(q.dot(u), q.dot(v)) for q in (q0, q1, q2)]

    def area2(poly):
        a = 0.0
        m = len(poly)
        for k in range(m):
            x1, y1 = poly[k]
            x2, y2 = poly[(k + 1) % m]
            a += x1 * y2 - x2 * y1
        return a

    if area2(poly_q) < 0.0:
        poly_q = poly_q[::-1]
    if area2(poly_p) < 0.0:
        poly_p = poly_p[::-1]

    poly = list(poly_p)
    for k in range(3):
        ax1, ay1 = poly_q[k]
        ax2, ay2 = poly_q[(k + 1) % 3]
        ex, ey = ax2 - ax1, ay2 - ay1

        def inside(pt):
            return ex * (pt[1] - ay1) - ey * (pt[0] - ax1) >= -1e-7

        def intersect(s, e):
            sx, sy = s
            dx, dy = e[0] - sx, e[1] - sy
            denom = ex * dy - ey * dx
            if abs(denom) < 1e-12:
                return s
            t = ((sx - ax1) * ey - (sy - ay1) * ex) / denom
            return (sx + t * dx, sy + t * dy)

        out = []
        if not poly:
            return 0.0
        prev = poly[-1]
        for curr in poly:
            if inside(curr):
                if not inside(prev):
                    out.append(intersect(prev, curr))
                out.append(curr)
            elif inside(prev):
                out.append(intersect(prev, curr))
            prev = curr
        poly = out
    return abs(area2(poly)) * 0.5


def _detect_coplanar_zfighting(
    objs,
    ground_levels,
    tol=0.01,
    plane_tol=0.004,
    normal_dot_min=0.995,
    diff_mat_area_min=0.02,
    same_mat_area_min=0.25,
):
    """Detect visible same-facing coplanar triangle overlaps across all object pairs.

    Uses BVHTree.find_nearest_range (not BVHTree.overlap, which skips exact zero-distance
    coplanar triangles) to catch both intra-section and inter-section z-fighting.
    Returns (hard_hits, soft_hits) where each entry is a dict with object names, materials,
    triangle pair count, overlap area in m^2, sample point, and surface normal.
    """
    if len(objs) < 2:
        return [], []

    pre = {}
    boxes = {}
    pad = Vector((plane_tol + 0.001,) * 3)
    for name, (sec, verts, tris, mats) in objs.items():
        tri_info = []
        for idx, (i0, i1, i2) in enumerate(tris):
            v0, v1, v2 = verts[i0], verts[i1], verts[i2]
            cr = (v1 - v0).cross(v2 - v0)
            if cr.length < 1e-6:
                continue
            n = cr.normalized()
            c = (v0 + v1 + v2) / 3.0
            tri_info.append((i0, i1, i2, n, c, mats[idx] if idx < len(mats) else ""))
        if not tri_info:
            continue
        pre[name] = (sec, verts, tri_info)
        boxes[name] = (
            Vector((min(p.x for p in verts), min(p.y for p in verts), min(p.z for p in verts))) - pad,
            Vector((max(p.x for p in verts), max(p.y for p in verts), max(p.z for p in verts))) + pad,
        )

    names = sorted(pre)
    trees = {}

    def get_tree(n):
        t = trees.get(n)
        if t is None:
            _, v, ti = pre[n]
            t = BVHTree.FromPolygons(v, [(x[0], x[1], x[2]) for x in ti], epsilon=0.0)
            trees[n] = t
        return t

    hard_hits = []
    soft_hits = []
    ground_tol = max(tol * 2.0, 0.02)

    for idx_a, na in enumerate(names):
        loa, hia = boxes[na]
        sec_a, va, ta = pre[na]
        for nb in names[idx_a + 1:]:
            lob, hib = boxes[nb]
            if not (lob.x <= hia.x and hib.x >= loa.x and lob.y <= hia.y and hib.y >= loa.y and lob.z <= hia.z and hib.z >= loa.z):
                continue
            sec_b, vb, tb = pre[nb]
            tree_a = get_tree(na)
            tree_b = get_tree(nb)
            checked = set()
            diff_area = 0.0
            diff_tris = 0
            same_area = 0.0
            same_tris = 0
            sample_diff = None
            sample_same = None

            for src_v, src_t, dst_v, dst_t, dst_tree, flip in (
                (va, ta, vb, tb, tree_b, False),
                (vb, tb, va, ta, tree_a, True),
            ):
                for si, (i0, i1, i2, sn, sc, sm) in enumerate(src_t):
                    # Skip downward bottom caps buried on a declared ground plane
                    if sn.z < -0.9 and any(abs(sc.z - gz) <= ground_tol for gz in ground_levels):
                        continue
                    p0, p1, p2 = src_v[i0], src_v[i1], src_v[i2]
                    cands = set()
                    for pt in (sc, (p0 + p1) * 0.5, (p1 + p2) * 0.5, (p2 + p0) * 0.5):
                        for _, _, di, _ in dst_tree.find_nearest_range(pt, plane_tol):
                            cands.add(di)
                    for di in cands:
                        pk = (di, si) if flip else (si, di)
                        if pk in checked:
                            continue
                        checked.add(pk)
                        di0, di1, di2, dn, _dc, dm = dst_t[di]
                        if sn.dot(dn) < normal_dot_min:
                            continue
                        q0, q1, q2 = dst_v[di0], dst_v[di1], dst_v[di2]
                        dmax = max(
                            max(abs(sn.dot(q - p0)) for q in (q0, q1, q2)),
                            max(abs(dn.dot(p - q0)) for p in (p0, p1, p2)),
                        )
                        if dmax > plane_tol:
                            continue
                        oa = _tri_overlap_area_2d(p0, p1, p2, q0, q1, q2, sn)
                        if oa < 1e-4:
                            continue
                        ma, mb = (dm, sm) if flip else (sm, dm)
                        if ma != mb:
                            diff_area += oa
                            diff_tris += 1
                            if sample_diff is None:
                                sample_diff = (sc, sn, ma, mb)
                        else:
                            same_area += oa
                            same_tris += 1
                            if sample_same is None:
                                sample_same = (sc, sn, ma, mb)

            if diff_area >= diff_mat_area_min and sample_diff is not None:
                sc, sn, ma, mb = sample_diff
                hard_hits.append({
                    "a": na, "b": nb, "sec_a": sec_a, "sec_b": sec_b,
                    "mat_a": ma or "default", "mat_b": mb or "default",
                    "tris": diff_tris, "area": diff_area, "spot": sc, "normal": sn,
                    "same_material": False,
                })
            elif same_area >= same_mat_area_min and sample_same is not None:
                sc, sn, ma, mb = sample_same
                soft_hits.append({
                    "a": na, "b": nb, "sec_a": sec_a, "sec_b": sec_b,
                    "mat_a": ma or "default", "mat_b": mb or "default",
                    "tris": same_tris, "area": same_area, "spot": sc, "normal": sn,
                    "same_material": True,
                })

    hard_hits.sort(key=lambda h: (-h["area"], h["a"], h["b"]))
    soft_hits.sort(key=lambda h: (-h["area"], h["a"], h["b"]))
    return hard_hits, soft_hits


def _prism_verts_tris(cspec, tol):
    if "slope_y" in cspec:
        x0, x1 = float(cspec["x"][0]) + tol, float(cspec["x"][1]) - tol
        y0, y1 = float(cspec["slope_y"][0]) + tol, float(cspec["slope_y"][1]) - tol
        z0_lo, z0_hi = float(cspec["z_at_y0"][0]) + tol, float(cspec["z_at_y0"][1]) - tol
        z1_lo, z1_hi = float(cspec["z_at_y1"][0]) + tol, float(cspec["z_at_y1"][1]) - tol
        def contains(p):
            if not (x0 < p.x < x1 and y0 < p.y < y1):
                return False
            ty = (p.y - y0) / max(y1 - y0, 1e-6)
            return (z0_lo + ty * (z1_lo - z0_lo)) < p.z < (z0_hi + ty * (z1_hi - z0_hi))
    else:
        x0, y0, z0_lo = [float(v) + tol for v in cspec["min"]]
        x1, y1, z0_hi = [float(v) - tol for v in cspec["max"]]
        z1_lo, z1_hi = z0_lo, z0_hi
        def contains(p):
            return x0 < p.x < x1 and y0 < p.y < y1 and z0_lo < p.z < z0_hi

    verts = [
        Vector((x0, y0, z0_lo)), Vector((x1, y0, z0_lo)),
        Vector((x1, y1, z1_lo)), Vector((x0, y1, z1_lo)),
        Vector((x0, y0, z0_hi)), Vector((x1, y0, z0_hi)),
        Vector((x1, y1, z1_hi)), Vector((x0, y1, z1_hi)),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7),
    ]
    return verts, tris, contains


def _min_gap(va, tree_b, cap=12000):
    step = max(1, len(va) // cap)
    best = 1e9
    for p in va[::step]:
        hit = tree_b.find_nearest(p)
        if hit[0] is not None:
            best = min(best, hit[3])
    return best


def _attached(parts_spec, a, b):
    for x, y in ((a, b), (b, a)):
        att = (parts_spec.get(x) or {}).get("attaches_to") or []
        names = [str(s).split(":")[0].strip() for s in ([att] if isinstance(att, str) else att)]
        if y in names:
            return True
    return False


_PARITY_DIRS = (
    Vector((1.0, 0.37139, 0.21822)).normalized(),
    Vector((-1.0, -0.37139, -0.21822)).normalized(),
    Vector((0.26726, 1.0, 0.53452)).normalized(),
    Vector((-0.26726, -1.0, -0.53452)).normalized(),
    Vector((0.40825, 0.20412, 1.0)).normalized(),
    Vector((-0.40825, -0.20412, -1.0)).normalized(),
)


def _point_enclosed_in_bvh(pt: Vector, tree: BVHTree, eps: float = 1e-4) -> bool:
    """Return True iff `pt` lies strictly inside a closed solid represented by `tree`."""
    odd_dirs = 0
    for d in _PARITY_DIRS:
        origin = pt.copy()
        hits = 0
        for _ in range(64):
            loc, _norm, idx, _dist = tree.ray_cast(origin, d)
            if idx is None:
                break
            hits += 1
            origin = loc + d * eps
        if hits % 2 == 1:
            odd_dirs += 1
    return odd_dirs >= 5


def run_assembly_check(parts_json, max_spots=8, check_floating=True, only_sections=None, check_zfight=True):
    tol = float(parts_json.get("tolerance", 0.01))
    parts_spec = parts_json.get("parts") or {}
    clearances = parts_json.get("clearances") or {}
    root = bpy.data.objects.get(parts_json.get("root", "ROOT"))
    inv = root.matrix_world.inverted() if root else None

    declared = sorted(parts_spec.keys())
    if only_sections is not None:
        sections = [s for s in declared if s in only_sections]
    else:
        sections = declared

    # Flag undeclared numeric section collections (10..79) so stray geometry never slips past
    undeclared = []
    if only_sections is None:
        for c in bpy.data.collections:
            if len(c.name) >= 3 and c.name[:2].isdigit() and 10 <= int(c.name[:2]) < 80 and c.name not in parts_spec:
                if any(o.type == "MESH" and not o.hide_render for o in c.all_objects):
                    undeclared.append(c.name)

    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()

    objs = {}
    bad_uv = []
    missing_sections = 0
    for sec in sections:
        col = bpy.data.collections.get(sec)
        if col is None:
            continue
        for ob in col.all_objects:
            if ob.type == "MESH" and not ob.hide_render:
                v, t, m, uv_status = _world_mesh(ob, dg, inv)
                if t:
                    objs[ob.name] = (sec, v, t, m)
                    if uv_status != "ok":
                        bad_uv.append(f"{sec}/{ob.name}({uv_status})")

    data = {s: ([], []) for s in sections}
    for sec, v, t, _m in objs.values():
        V, T = data[sec]
        base = len(V)
        V.extend(v)
        T.extend(tuple(base + i for i in tri) for tri in t)

    print("=== sections ===")
    out_env = 0
    over_budget = 0
    total_tris = 0
    for sec in sections:
        v, t = data[sec]
        if not v:
            missing_sections += 1
            print(f"[part] {sec}: MISSING/EMPTY")
            continue
        total_tris += len(t)
        ext = {
            "min": [round(min(p[i] for p in v), 4) for i in range(3)],
            "max": [round(max(p[i] for p in v), 4) for i in range(3)],
        }
        sec_spec = parts_spec.get(sec) or {}
        spec = sec_spec.get("envelope")
        bad = []
        for i, ax in enumerate("xyz"):
            if spec and "min" in spec and ext["min"][i] < float(spec["min"][i]) - tol:
                bad.append(f"{ax} min {ext['min'][i]} < {spec['min'][i]}")
            if spec and "max" in spec and ext["max"][i] > float(spec["max"][i]) + tol:
                bad.append(f"{ax} max {ext['max'][i]} > {spec['max'][i]}")
        if bad:
            out_env += 1
        budget = sec_spec.get("triangle_budget")
        budget_str = ""
        if budget is not None:
            if len(t) > int(budget):
                over_budget += 1
                budget_str = f"  OVER_BUDGET({len(t)}>{budget})"
            else:
                budget_str = f"  budget {len(t)}/{budget}"
        n_obj = sum(1 for s, _, _, _ in objs.values() if s == sec)
        env_str = "none given" if not spec else ("OK" if not bad else "OUT: " + "; ".join(bad))
        print(
            f"[part] {sec}: min {ext['min']} max {ext['max']}  tris {len(t)}  "
            f"objects {n_obj}{budget_str}  envelope {env_str}"
        )

    for u in undeclared:
        print(f"[part] {u}: UNDECLARED section collection has meshes")

    if bad_uv:
        print(f"[uv] BAD UVs on {len(bad_uv)} objects: {', '.join(bad_uv)}")
    else:
        print(f"[uv] OK (all {len(objs)} mesh objects have finite non-collapsed UVs)")

    print("=== section against section ===")
    trees = {n: BVHTree.FromPolygons(v, t, epsilon=0.0) for n, (v, t) in data.items() if t}
    bmin = Vector(parts_json["bounds"]["min"])
    bmax = Vector(parts_json["bounds"]["max"])
    q = max((bmax - bmin).length, 1e-6) * 0.05

    unexpected = 0
    found_overlap = False
    t_names = sorted(trees)
    for i, a in enumerate(t_names):
        for b in t_names[i + 1:]:
            pairs = trees[a].overlap(trees[b])
            if not pairs:
                continue
            found_overlap = True
            va, ta = data[a]
            vb, tb = data[b]
            spots = collections.Counter()
            for ia, ib in pairs:
                pa = [va[k] for k in ta[ia]]
                pb = [vb[k] for k in tb[ib]]
                sa = max((pa[0] - pa[1]).length, (pa[1] - pa[2]).length, (pa[2] - pa[0]).length)
                sb = max((pb[0] - pb[1]).length, (pb[1] - pb[2]).length, (pb[2] - pb[0]).length)
                tri = pa if sa <= sb else pb
                c = (tri[0] + tri[1] + tri[2]) / 3.0
                spots[(round(c.x / q) * q, round(c.y / q) * q, round(c.z / q) * q)] += 1
            top = ", ".join(
                f"({x:.2f},{y:.2f},{z:.2f}) x{cnt}" for (x, y, z), cnt in spots.most_common(max_spots)
            )
            ok = _attached(parts_spec, a, b)
            if not ok:
                unexpected += 1
            status = "they attach: expected" if ok else "NOT attached in parts.json: explain or fix"
            print(f"[overlap] {a} x {b}: {len(pairs)} tri pairs in {len(spots)} spots ({status}); most: {top}")
    if not found_overlap:
        print("[overlap] none")

    zfight_hard = 0
    zfight_soft = 0
    if check_zfight and len(objs) >= 2:
        print("=== coplanar z-fighting ===")
        ground_levels_zf = [float(g) for g in parts_json.get("ground_levels", [parts_json.get("origin_height", 0.0)])]
        hard_hits, soft_hits = _detect_coplanar_zfighting(objs, ground_levels_zf, tol=tol)
        zfight_hard = len(hard_hits)
        zfight_soft = len(soft_hits)
        for h in hard_hits:
            sp, n = h["spot"], h["normal"]
            scope = "intra" if h["sec_a"] == h["sec_b"] else "inter"
            print(
                f"[zfight] {h['a']}({h['mat_a']}) x {h['b']}({h['mat_b']}) [{scope}]: "
                f"{h['tris']} tris, {h['area']:.3f} m2 @ ({sp.x:.2f},{sp.y:.2f},{sp.z:.2f}) "
                f"n=({n.x:.2f},{n.y:.2f},{n.z:.2f})"
            )
        for h in soft_hits:
            sp, n = h["spot"], h["normal"]
            scope = "intra" if h["sec_a"] == h["sec_b"] else "inter"
            print(
                f"[zfight-warn] {h['a']} x {h['b']} (same mat '{h['mat_a']}', {scope}): "
                f"{h['tris']} tris, {h['area']:.3f} m2 @ ({sp.x:.2f},{sp.y:.2f},{sp.z:.2f}) "
                f"n=({n.x:.2f},{n.y:.2f},{n.z:.2f})"
            )
        if not hard_hits and not soft_hits:
            print("[zfight] none")

    print("=== attachments ===")
    open_att = 0
    if only_sections is None:
        for a in sections:
            att = (parts_spec.get(a) or {}).get("attaches_to") or []
            for b in ([att] if isinstance(att, str) else att):
                b = str(b).split(":")[0].strip()
                if a not in trees or b not in trees:
                    print(f"[attach] {a} -> {b}: one of them is not built")
                    open_att += 1
                    continue
                if trees[a].overlap(trees[b]):
                    print(f"[attach] {a} -> {b}: touching (meshes meet)")
                    continue
                g = min(_min_gap(data[a][0], trees[b]), _min_gap(data[b][0], trees[a]))
                if g <= tol:
                    print(f"[attach] {a} -> {b}: touching (gap {g:.4f} m <= tol {tol} m)")
                else:
                    print(f"[attach] {a} -> {b}: OPEN, gap {g:.4f} m")
                    open_att += 1

    print("=== navigable clearances ===")
    clearance_hits = 0
    for cname, cspec in sorted(clearances.items()):
        cv, ct, contains_fn = _prism_verts_tris(cspec, tol)
        c_center = sum(cv, Vector((0.0, 0.0, 0.0))) / max(1, len(cv))
        ctree = BVHTree.FromPolygons(cv, ct, epsilon=0.0)
        intruders = []
        for sec, stree in sorted(trees.items()):
            surf_pairs = ctree.overlap(stree)
            inside_verts = sum(1 for p in data[sec][0] if contains_fn(p))
            enclosed = (not surf_pairs and inside_verts == 0) and _point_enclosed_in_bvh(c_center, stree)
            if surf_pairs or inside_verts or enclosed:
                tag = f"surf={len(surf_pairs)}, verts_in={inside_verts}" + (", enclosed=1" if enclosed else "")
                intruders.append(f"{sec} ({tag})")
        if intruders:
            clearance_hits += 1
            print(f"[clearance] {cname}: BLOCKED by {', '.join(intruders)}")
        else:
            print(f"[clearance] {cname}: CLEAR")

    # Graph-connected BFS floating check from declared ground_levels!
    floating = 0
    if check_floating and only_sections is None and objs:
        print("=== floating objects ===")
        ground_levels = [float(g) for g in parts_json.get("ground_levels", [parts_json.get("origin_height", 0.0)])]
        onames = sorted(objs)
        boxes, otrees = {}, {}
        for n in onames:
            _, v, _, _ = objs[n]
            boxes[n] = (
                Vector((min(p.x for p in v), min(p.y for p in v), min(p.z for p in v))) - Vector((tol,) * 3),
                Vector((max(p.x for p in v), max(p.y for p in v), max(p.z for p in v))) + Vector((tol,) * 3),
            )

        grounded = set()
        for n in onames:
            _, v, _, _ = objs[n]
            min_z = min(p.z for p in v)
            if any(abs(min_z - gz) <= tol for gz in ground_levels):
                grounded.add(n)

        adj = {n: set() for n in onames}
        for i, n in enumerate(onames):
            lo, hi = boxes[n]
            for m in onames[i + 1:]:
                if not all(boxes[m][0][k] <= hi[k] and boxes[m][1][k] >= lo[k] for k in range(3)):
                    continue
                for k in (n, m):
                    if k not in otrees:
                        otrees[k] = BVHTree.FromPolygons(objs[k][1], objs[k][2], epsilon=tol * 0.5)
                if otrees[n].overlap(otrees[m]):
                    adj[n].add(m)
                    adj[m].add(n)
                    continue
                best = min(
                    _min_gap(objs[n][1], otrees[m], cap=2000),
                    _min_gap(objs[m][1], otrees[n], cap=2000),
                )
                if best <= tol:
                    adj[n].add(m)
                    adj[m].add(n)

        supported = set(grounded)
        q_bfs = collections.deque(grounded)
        while q_bfs:
            cur = q_bfs.popleft()
            for nb in adj[cur]:
                if nb not in supported:
                    supported.add(nb)
                    q_bfs.append(nb)

        for n in onames:
            if n not in supported:
                floating += 1
                sec = objs[n][0]
                reason = "disconnected airborne cluster" if adj[n] else "touches nothing"
                print(f"[float] {n} ({sec}): {reason} (not connected to ground_levels {ground_levels})")
        if not floating:
            print("[float] none")

    sockets_bad = 0
    sockets = parts_json.get("sockets") or {}
    if sockets:
        print("=== sockets ===")
        for sname, sspec in sorted(sockets.items()):
            pos = Vector(sspec["position"])
            host = sspec.get("host_section", "")
            if only_sections is not None and host and host not in only_sections:
                continue
            sock_tol = float(sspec.get("tolerance", max(tol * 6.0, 0.05)))
            if not host or host not in trees:
                sockets_bad += 1
                print(f"[socket] {sname}: UNKNOWN/UNBUILT host_section '{host}'")
                continue
            hit = trees[host].find_nearest(pos)
            dist = hit[3] if hit[0] is not None else 1e9
            if dist <= sock_tol:
                print(f"[socket] {sname}: OK (host={host}, surface_gap={dist:.4f}m <= {sock_tol:.3f}m)")
            else:
                sockets_bad += 1
                print(f"[socket] {sname}: UNSEATED (host={host}, surface_gap={dist:.4f}m > {sock_tol:.3f}m)")

    summary = {
        "sections": len(sections),
        "total_tris": total_tris,
        "missing_sections": missing_sections,
        "undeclared_sections": len(undeclared),
        "outside_envelope": out_env,
        "over_budget": over_budget,
        "missing_uv": len(bad_uv),
        "unexpected_overlaps": unexpected,
        "zfight_pairs": zfight_hard,
        "zfight_warnings": zfight_soft,
        "open_attachments": open_att,
        "clearance_hits": clearance_hits,
        "floating": floating,
        "bad_sockets": sockets_bad,
    }
    print(
        f"[check] sections {summary['sections']}; tris {summary['total_tris']}; "
        f"missing_sections {missing_sections}; undeclared_sections {len(undeclared)}; "
        f"outside_envelope {out_env}; over_budget {over_budget}; missing_uv {len(bad_uv)}; "
        f"unexpected_overlaps {unexpected}; zfight_pairs {zfight_hard}; zfight_warnings {zfight_soft}; "
        f"open_attachments {open_att}; clearance_hits {clearance_hits}; floating {floating}; bad_sockets {sockets_bad}"
    )
    return summary


def total_findings(summary: dict) -> int:
    return sum(
        int(summary.get(k, 0))
        for k in (
            "missing_sections",
            "undeclared_sections",
            "outside_envelope",
            "over_budget",
            "missing_uv",
            "unexpected_overlaps",
            "zfight_pairs",
            "open_attachments",
            "clearance_hits",
            "floating",
            "bad_sockets",
        )
    )


def _add_test_box(col_name, name, lo, hi, collapsed_uv=False, mat_name=None):
    col = bpy.data.collections.get(col_name) or bpy.data.collections.new(col_name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    sx, sy, sz = hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]
    cx, cy, cz = 0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2])
    for v in bm.verts:
        v.co = Vector((v.co.x * sx + cx, v.co.y * sy + cy, v.co.z * sz + cz))
    uv_layer = bm.loops.layers.uv.verify()
    for f in bm.faces:
        for l in f.loops:
            l[uv_layer].uv = (0.5, 0.5) if collapsed_uv else (l.vert.co.x + l.vert.co.z, l.vert.co.y + l.vert.co.z)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    if mat_name:
        mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
        me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    return ob


def run_self_test() -> int:
    def reset_base():
        bpy.ops.wm.read_factory_settings(use_empty=True)
        root = bpy.data.objects.new("TEST_ROOT", None)
        bpy.context.scene.collection.objects.link(root)
        p = {
            "root": "TEST_ROOT",
            "tolerance": 0.01,
            "ground_levels": [0.0],
            "bounds": {"min": [-3.0, -3.0, 0.0], "max": [3.0, 3.0, 4.0]},
            "clearances": {"walk": {"min": [1.0, -0.5, 0.2], "max": [2.0, 0.5, 2.0]}},
            "sockets": {"sock_top": {"position": [0.0, 0.0, 2.0], "host_section": "20_top", "tolerance": 0.05}},
            "parts": {
                "10_base": {"envelope": {"min": [-1.0, -1.0, 0.0], "max": [1.0, 1.0, 1.0]}, "triangle_budget": 100, "items": [{"id": "b"}]},
                "20_top": {"attaches_to": ["10_base"], "envelope": {"min": [-0.5, -0.5, 1.0], "max": [0.5, 0.5, 2.0]}, "triangle_budget": 100, "items": [{"id": "t"}]},
            },
        }
        _add_test_box("10_base", "base_box", (-0.5, -0.5, 0.0), (0.5, 0.5, 1.0))
        _add_test_box("20_top", "top_box", (-0.4, -0.4, 1.0), (0.4, 0.4, 2.0))
        return p

    # 1. Clean baseline
    s = run_assembly_check(reset_base())
    assert total_findings(s) == 0, f"Baseline failed: {s}"

    # 2. Airborne 2-object cluster touching each other (must fail floating=2!)
    p = reset_base()
    _add_test_box("20_top", "air_a", (-0.4, -0.4, 1.4), (-0.1, -0.1, 1.7))
    bpy.data.objects.remove(bpy.data.objects["top_box"], do_unlink=True)
    _add_test_box("20_top", "air_b", (-0.1, -0.4, 1.4), (0.2, -0.1, 1.7))
    s = run_assembly_check(p)
    assert s["floating"] == 2 and s["open_attachments"] == 1, f"Airborne cluster missed: {s}"

    # 3. Collapsed UVs
    p = reset_base()
    bpy.data.objects.remove(bpy.data.objects["top_box"], do_unlink=True)
    _add_test_box("20_top", "bad_uv_box", (-0.4, -0.4, 1.0), (0.4, 0.4, 2.0), collapsed_uv=True)
    s = run_assembly_check(p)
    assert s["missing_uv"] == 1, f"Collapsed UV missed: {s}"

    # 4. Misspelled socket host
    p = reset_base()
    p["sockets"]["sock_top"]["host_section"] = "20_typo"
    s = run_assembly_check(p)
    assert s["bad_sockets"] == 1, f"Bad socket host missed: {s}"

    # 5. Missing declared section
    p = reset_base()
    bpy.data.objects.remove(bpy.data.objects["top_box"], do_unlink=True)
    s = run_assembly_check(p)
    assert s["missing_sections"] == 1, f"Missing section missed: {s}"

    # 6. Blocked clearance (overlapping box)
    p = reset_base()
    _add_test_box("10_base", "blocker", (0.5, -0.3, 0.0), (1.4, 0.3, 1.0))
    p["parts"]["10_base"]["envelope"]["max"][0] = 2.0
    s = run_assembly_check(p)
    assert s["clearance_hits"] == 1, f"Blocked clearance missed: {s}"

    # 7. Solid volume completely enclosing the entire clearance (zero boundary intersections, zero verts inside!)
    p = reset_base()
    _add_test_box("10_base", "enclosing_rock", (0.6, -1.0, 0.0), (2.4, 1.0, 2.5))
    p["parts"]["10_base"]["envelope"]["max"] = [2.5, 1.5, 2.6]
    s = run_assembly_check(p)
    assert s["clearance_hits"] == 1, f"Enclosed clearance blind spot missed: {s}"

    # 8. Intra-section coplanar z-fighting (different materials sharing exact top face z=1.0)
    p = reset_base()
    _add_test_box("10_base", "coplanar_slab_a", (-0.5, -0.5, 0.0), (0.5, 0.5, 1.0), mat_name="stone_a")
    bpy.data.objects.remove(bpy.data.objects["base_box"], do_unlink=True)
    _add_test_box("10_base", "coplanar_slab_b", (-0.3, -0.3, 0.2), (0.3, 0.3, 1.0), mat_name="stone_b")
    s = run_assembly_check(p)
    assert s["zfight_pairs"] == 1, f"Intra-section coplanar z-fighting missed: {s}"

    # 9. Same-material large coplanar overlap produces warning (not hard error)
    p = reset_base()
    _add_test_box("10_base", "same_mat_a", (-0.5, -0.5, 0.0), (0.5, 0.5, 1.0), mat_name="stone_a")
    bpy.data.objects.remove(bpy.data.objects["base_box"], do_unlink=True)
    _add_test_box("10_base", "same_mat_b", (-0.4, -0.4, 0.2), (0.4, 0.4, 1.0), mat_name="stone_a")
    s = run_assembly_check(p)
    assert s["zfight_pairs"] == 0 and s["zfight_warnings"] == 1, f"Same-material z-fight warning failed: {s}"

    print("[test] check_assembly.py PASS (baseline + 8 negative BVH/z-fight tests incl. enclosed clearance & coplanar faces)")
    return 0


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="BVH assembly verifier for blueprint-3d (run inside Blender).")
    ap.add_argument("--test", action="store_true", help="Run Blender in-memory BVH self-test suite")
    args = ap.parse_args(argv)
    if args.test:
        sys.exit(run_self_test())
    ap.print_help()
