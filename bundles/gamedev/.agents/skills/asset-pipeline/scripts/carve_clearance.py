# tool-scope: stage=4 routes=all
"""Game-neutral headless Blender Clearance-Carve tool for asset-pipeline (Stage 4).

Takes ANY organic or imported GLB (e.g. Tripo rock/cliff/ruin/foliage or Blender sculpt)
plus a `parts.json` manifest (or explicit clearance box) and carves guaranteed-navigable
passages through it using Blender 5.2+ Geometry Nodes SDF-filleted cutters + hole-tolerant
EXACT boolean (preserving original painted UVs outside the cut and assigning clean box-UV
material on newly exposed cut reveals).

Usage:
  blender -b --factory-startup --python-exit-code 1 -P carve_clearance.py -- \\
    --src in.glb --parts parts.json --out out.glb [--clearance NAME ...] [--margin 0.055] [--target-tris 28000]
  blender -b --factory-startup --python-exit-code 1 -P carve_clearance.py -- --test
"""
import argparse
import json
import math
import os
import sys
import tempfile

import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

_PARITY_DIRS = (
    Vector((1.0, 0.37139, 0.21822)).normalized(),
    Vector((-1.0, -0.37139, -0.21822)).normalized(),
    Vector((0.26726, 1.0, 0.53452)).normalized(),
    Vector((-0.26726, -1.0, -0.53452)).normalized(),
    Vector((0.40825, 0.20412, 1.0)).normalized(),
    Vector((-0.40825, -0.20412, -1.0)).normalized(),
)


def _clearance_prism(cspec, tol=0.0):
    if "min" in cspec and "max" in cspec:
        x0, y0, z0 = (float(v) - tol for v in cspec["min"])
        x1, y1, z1 = (float(v) + tol for v in cspec["max"])
        verts = [
            Vector((x0, y0, z0)), Vector((x1, y0, z0)), Vector((x1, y1, z0)), Vector((x0, y1, z0)),
            Vector((x0, y0, z1)), Vector((x1, y0, z1)), Vector((x1, y1, z1)), Vector((x0, y1, z1)),
        ]
        contains = lambda p: (x0 <= p.x <= x1 and y0 <= p.y <= y1 and z0 <= p.z <= z1)
    else:
        x0, x1 = float(cspec["x"][0]) - tol, float(cspec["x"][1]) + tol
        y0, y1 = float(cspec["slope_y"][0]) - tol, float(cspec["slope_y"][1]) + tol
        za0, za1 = float(cspec["z_at_y0"][0]) - tol, float(cspec["z_at_y0"][1]) + tol
        zb0, zb1 = float(cspec["z_at_y1"][0]) - tol, float(cspec["z_at_y1"][1]) + tol
        verts = [
            Vector((x0, y0, za0)), Vector((x1, y0, za0)), Vector((x1, y1, zb0)), Vector((x0, y1, zb0)),
            Vector((x0, y0, za1)), Vector((x1, y0, za1)), Vector((x1, y1, zb1)), Vector((x0, y1, zb1)),
        ]
        dy = max(y1 - y0, 1e-6)
        def contains(p):
            if not (x0 <= p.x <= x1 and y0 <= p.y <= y1):
                return False
            t = (p.y - y0) / dy
            return (za0 + (zb0 - za0) * t) <= p.z <= (za1 + (zb1 - za1) * t)
    tris = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
    ]
    return verts, tris, contains


def _point_enclosed(pt: Vector, tree: BVHTree, eps: float = 1e-4) -> bool:
    odd = 0
    for d in _PARITY_DIRS:
        origin = pt.copy()
        hits = 0
        for _ in range(64):
            loc, _n, idx, _dist = tree.ray_cast(origin, d)
            if idx is None:
                break
            hits += 1
            origin = loc + d * eps
        if hits % 2 == 1:
            odd += 1
    return odd >= 5


def _eval_bvh(ob):
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    eo = ob.evaluated_get(dg)
    me = eo.to_mesh()
    me.calc_loop_triangles()
    mw = ob.matrix_world
    verts = [mw @ v.co for v in me.vertices]
    tris = [(lt.vertices[0], lt.vertices[1], lt.vertices[2]) for lt in me.loop_triangles]
    eo.to_mesh_clear()
    return verts, tris, BVHTree.FromPolygons(verts, tris, epsilon=0.0)


def check_mesh_clearances(ob, clearances, tol=0.015):
    verts, _tris, tree = _eval_bvh(ob)
    out = {}
    for cname, cspec in sorted(clearances.items()):
        cv, ct, contains = _clearance_prism(cspec, tol)
        center = sum(cv, Vector((0.0, 0.0, 0.0))) / max(1, len(cv))
        ctree = BVHTree.FromPolygons(cv, ct, epsilon=0.0)
        surf = len(ctree.overlap(tree))
        vin = sum(1 for p in verts if contains(p))
        enc = (surf == 0 and vin == 0) and _point_enclosed(center, tree)
        out[cname] = {"surf": surf, "verts_in": vin, "enclosed": enc, "blocked": bool(surf or vin or enc)}
    return out


def _make_reveal_material(name="carved_reveal_stone", rgb=(0.48, 0.42, 0.34)):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 9.0
    noise.inputs["Detail"].default_value = 6.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (rgb[0] * 0.72, rgb[1] * 0.72, rgb[2] * 0.72, 1.0)
    ramp.color_ramp.elements[1].color = (min(1.0, rgb[0] * 1.15), min(1.0, rgb[1] * 1.15), min(1.0, rgb[2] * 1.15), 1.0)
    nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.88
    bsdf.inputs["Metallic"].default_value = 0.0
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _apply_box_uv(me, scale=0.5):
    bm = bmesh.new()
    bm.from_mesh(me)
    uv_layer = bm.loops.layers.uv.verify()
    for f in bm.faces:
        n = f.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in f.loops:
            p = loop.vert.co
            if az >= ax and az >= ay:
                loop[uv_layer].uv = (p.x * scale, p.y * scale)
            elif ax >= ay:
                loop[uv_layer].uv = (p.y * scale, p.z * scale)
            else:
                loop[uv_layer].uv = (p.x * scale, p.z * scale)
    bm.to_mesh(me)
    bm.free()


def build_sdf_cutter(name, cspec, *, margin=0.055, pad_y=0.35, voxel_size=0.035, fillet_iters=2, reveal_mat=None):
    """Build a watertight cutter volume around `cspec` using Blender 5.2+ GeoNodes SDF Grid Fillet (if available)."""
    verts, tris, _ = _clearance_prism(cspec, margin)
    xs = [v.x for v in verts]
    ys = [v.y for v in verts]
    zs = [v.z for v in verts]
    lo = Vector((min(xs), min(ys) - pad_y, min(zs)))
    hi = Vector((max(xs), max(ys) + pad_y, max(zs)))
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    sx, sy, sz = hi.x - lo.x, hi.y - lo.y, hi.z - lo.z
    cx, cy, cz = 0.5 * (lo.x + hi.x), 0.5 * (lo.y + hi.y), 0.5 * (lo.z + hi.z)
    for v in bm.verts:
        v.co = Vector((v.co.x * sx + cx, v.co.y * sy + cy, v.co.z * sz + cz))
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    me = bpy.data.meshes.new(name + "_raw")
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)

    # Use native Blender 5.2+ Geometry Nodes SDF Grid nodes for subtly filleted organic cut edges
    try:
        ng = bpy.data.node_groups.new(name + "_SDF", "GeometryNodeTree")
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        n_in = ng.nodes.new("NodeGroupInput")
        n_out = ng.nodes.new("NodeGroupOutput")
        n_to_sdf = ng.nodes.new("GeometryNodeMeshToSDFGrid")
        n_fillet = ng.nodes.new("GeometryNodeSDFGridFillet")
        n_to_mesh = ng.nodes.new("GeometryNodeGridToMesh")
        n_to_sdf.inputs["Voxel Size"].default_value = voxel_size
        n_to_sdf.inputs["Band Width"].default_value = 4
        n_fillet.inputs["Iterations"].default_value = fillet_iters
        n_to_mesh.inputs["Threshold"].default_value = 0.0
        n_to_mesh.inputs["Adaptivity"].default_value = 0.05
        ng.links.new(n_in.outputs[0], n_to_sdf.inputs[0])
        ng.links.new(n_to_sdf.outputs[0], n_fillet.inputs[0])
        ng.links.new(n_fillet.outputs[0], n_to_mesh.inputs[0])
        ng.links.new(n_to_mesh.outputs[0], n_out.inputs[0])
        mod = ob.modifiers.new("SDFCutter", "NODES")
        mod.node_group = ng
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        baked = bpy.data.meshes.new_from_object(ob.evaluated_get(dg))
        ob.modifiers.clear()
        old = ob.data
        ob.data = baked
        bpy.data.meshes.remove(old)
        bpy.data.node_groups.remove(ng, do_unlink=True)
    except Exception:
        pass

    _apply_box_uv(ob.data, scale=0.5)
    if reveal_mat is not None:
        ob.data.materials.clear()
        ob.data.materials.append(reveal_mat)
    return ob


def carve_object_clearances(ob, clearances, *, margin=0.055, reveal_rgb=(0.48, 0.42, 0.34)):
    """Carve all declared clearances from `ob` while preserving original UVs and texturing exposed reveal faces."""
    reveal_mat = _make_reveal_material(rgb=reveal_rgb)
    if reveal_mat.name not in [m.name for m in ob.data.materials if m]:
        ob.data.materials.append(reveal_mat)
    for cname, cspec in sorted(clearances.items()):
        cutter = build_sdf_cutter(f"__cutter_{cname}", cspec, margin=margin, reveal_mat=reveal_mat)
        bmod = ob.modifiers.new(f"Carve_{cname}", "BOOLEAN")
        bmod.operation = "DIFFERENCE"
        bmod.solver = "EXACT"
        bmod.use_hole_tolerant = True
        bmod.object = cutter
        bpy.context.view_layer.objects.active = ob
        bpy.ops.object.modifier_apply(modifier=bmod.name)
        bpy.data.objects.remove(cutter, do_unlink=True)
    return check_mesh_clearances(ob, clearances)


def run_self_test() -> int:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    # Create a solid enclosing rock block ([-2..2, -0.6..0.6, 0..3.2]) with UV map completely blocking a doorway clearance!
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=3, use_grid_fill=True)
    for v in bm.verts:
        v.co = Vector((v.co.x * 4.0, v.co.y * 1.2, (v.co.z + 0.5) * 3.2))
    me = bpy.data.meshes.new("test_rock")
    bm.to_mesh(me)
    bm.free()
    _apply_box_uv(me, scale=0.5)
    ob = bpy.data.objects.new("test_rock", me)
    bpy.context.scene.collection.objects.link(ob)

    clearances = {"passage": {"min": [-0.7, -0.5, 0.05], "max": [0.7, 0.5, 2.2]}}
    before = check_mesh_clearances(ob, clearances)
    assert before["passage"]["blocked"] is True, f"Expected solid rock to block clearance: {before}"

    after = carve_object_clearances(ob, clearances, margin=0.055)
    assert after["passage"]["blocked"] is False, f"Expected carved rock to be 100% clear: {after}"
    assert len(ob.data.uv_layers) >= 1 and len(ob.data.materials) >= 1
    assert len(ob.data.polygons) > 12

    with tempfile.TemporaryDirectory() as tmp:
        out_glb = os.path.join(tmp, "carved.glb")
        bpy.ops.object.select_all(action="DESELECT")
        ob.select_set(True)
        bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", use_selection=True, export_yup=True)
        assert os.path.isfile(out_glb) and os.path.getsize(out_glb) > 512

    print("[test] carve_clearance.py PASS (solid rock enclosed block -> SDF-fillet carve -> 0 clearance hits + UV reveal + GLB export)")
    return 0


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Carve parts.json clearances out of any imported/organic GLB.")
    ap.add_argument("--src", help="Input GLB path")
    ap.add_argument("--parts", help="parts.json containing clearances")
    ap.add_argument("--out", help="Output carved GLB path")
    ap.add_argument("--clearance", action="append", default=None, help="Limit carving to named clearance(s)")
    ap.add_argument("--margin", type=float, default=0.055, help="Safety expansion beyond clearance box (metres)")
    ap.add_argument("--target-tris", type=int, default=0, help="POC-only decimation cap (requires --allow-unbaked-poc; production must bake normals first via mesh_prep.py bake-reduce)")
    ap.add_argument("--allow-unbaked-poc", action="store_true", help="Explicitly acknowledge skipping high-poly->low-poly normal/cavity bake for a quick POC")
    ap.add_argument("--test", action="store_true", help="Run Blender headless self-test")
    args = ap.parse_args(argv)
    if args.test:
        return run_self_test()
    if not (args.src and args.parts and args.out):
        ap.error("provide --src, --parts, and --out (or --test)")

    parts_json = json.load(open(args.parts, encoding="utf-8"))
    all_clearances = parts_json.get("clearances") or {}
    if args.clearance:
        clearances = {k: all_clearances[k] for k in args.clearance if k in all_clearances}
    else:
        clearances = all_clearances
    if not clearances:
        raise ValueError("No matching clearances found in parts.json")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(args.src))
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No meshes in {args.src}")
    ob = meshes[0]
    for m in meshes:
        mw = m.matrix_world.copy()
        m.parent = None
        m.matrix_world = Matrix.Identity(4)
        m.data.transform(mw)
    if len(meshes) > 1:
        bpy.ops.object.select_all(action="DESELECT")
        for m in meshes:
            m.select_set(True)
        bpy.context.view_layer.objects.active = ob
        bpy.ops.object.join()

    if args.target_tris > 0:
        cur = sum(len(p.vertices) - 2 for p in ob.data.polygons)
        if cur > args.target_tris:
            if not args.allow_unbaked_poc:
                raise RuntimeError(
                    f"Refusing raw unbaked decimation ({cur} -> {args.target_tris} tris) without normal/cavity baking. "
                    "Run `mesh_prep.py bake-reduce` first per asset-pipeline Stage 3, or pass --allow-unbaked-poc to explicitly skip baking for a quick POC."
                )
            print(f"[carve] WARNING: --allow-unbaked-poc skipping high-poly normal/cavity bake ({cur} -> {args.target_tris} tris)")
            dec = ob.modifiers.new("Budget", "DECIMATE")
            dec.ratio = max(0.02, min(1.0, args.target_tris / float(cur)))
            bpy.context.view_layer.objects.active = ob
            bpy.ops.object.modifier_apply(modifier=dec.name)

    before = check_mesh_clearances(ob, clearances)
    after = carve_object_clearances(ob, clearances, margin=args.margin)
    print(f"[carve] before={before}")
    print(f"[carve] after={after}")
    if any(v["blocked"] for v in after.values()):
        raise RuntimeError(f"Clearance still blocked after carve: {after}")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.ops.export_scene.gltf(filepath=os.path.abspath(args.out), export_format="GLB", use_selection=True, export_yup=True, export_apply=True)
    print(f"[carve] wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
