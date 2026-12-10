# tool-scope: stage=3 route=blueprint-3d
"""Headless Blender builder, BVH verifier, clay previewer, nav/kit exporter, and atomic GLB exporter for blueprint-3d.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P build_glb.py -- <project_dir> \\
    [--only SECTION ...] [--check] [--no-fail] [--export out.glb] [--no-embed-images] \\
    [--export-nav out.nav.json] [--export-kit kit_dir] \\
    [--clay previews/clay] [--preview previews/studio] [--cutaway-preview SECTION] [--save out.blend]
  blender -b --factory-startup --python-exit-code 1 -P build_glb.py -- --test
"""
import argparse
from contextlib import ExitStack, contextmanager
import copy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import time

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Vector
from mathutils.bvhtree import BVHTree

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

HUB_SCRIPTS = Path(__file__).resolve().parents[2] / "asset-pipeline" / "scripts"
sys.path.insert(0, str(HUB_SCRIPTS))
from lib.image_pixels import normalize_normal_rgb
from lib.panel_copies import expanded

from bake_vertex_data import _collect_mesh_instances, read_accessor, read_glb, write_glb_atomic
from check_parts import is_panels, needs_builder, panel_problems, paper_problems
from sheet_coordinates import write_sheet_layer
from blueprint_kit import BlueprintKit  # noqa: E402
from check_assembly import run_assembly_check, total_findings  # noqa: E402


class BuildCtx:
    def __init__(self, scene, kit, parts_json):
        self.scene = scene
        self.kit = kit
        self.P = parts_json
        self.part = ""

    def col(self, name=None):
        return self.kit.col(name or self.part)


def _blender_to_gltf_pos(p):
    """Convert Blender Z-up (x, y, z) to glTF Y-up (x, z, -y)."""
    return [round(float(p[0]), 5), round(float(p[2]), 5), round(-float(p[1]), 5)]


def _blender_aabb_to_gltf(lo, hi):
    """Convert Blender Z-up AABB to glTF Y-up AABB with sorted min/max."""
    return {
        "min": [round(float(lo[0]), 5), round(float(lo[2]), 5), round(-float(hi[1]), 5)],
        "max": [round(float(hi[0]), 5), round(float(hi[2]), 5), round(-float(lo[1]), 5)],
    }


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path, payload):
    abs_out = os.path.abspath(path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)
    tmp_out = f"{abs_out}.tmp.{os.getpid()}.json"
    try:
        with open(tmp_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
        os.replace(tmp_out, abs_out)
    finally:
        if os.path.exists(tmp_out):
            os.remove(tmp_out)


def _parse_preview_bg(bg_spec):
    """Resolve --preview-bg preset ('dark', 'light') or RGB ('#RRGGBB' / 'r,g,b') into camera-visible world and ground colours."""
    if not bg_spec or str(bg_spec).lower() == "dark":
        return (0.08, 0.085, 0.095), (0.16, 0.16, 0.16)
    s = str(bg_spec).strip()
    if s.lower() == "light":
        return (0.94, 0.91, 0.87), (0.90, 0.87, 0.82)
    if s.startswith("#") and len(s) == 7:
        r = int(s[1:3], 16) / 255.0
        g = int(s[3:5], 16) / 255.0
        b = int(s[5:7], 16) / 255.0
        lin = tuple((c / 12.92) if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b))
        gnd = tuple(max(0.0, c * 0.92) for c in lin)
        return lin, gnd
    parts = [float(v) for v in s.split(",")]
    if len(parts) == 3:
        lin = tuple(max(0.0, min(1.0, v)) for v in parts)
        gnd = tuple(max(0.0, c * 0.92) for c in lin)
        return lin, gnd
    raise ValueError(f"Unsupported --preview-bg value: {bg_spec!r} (use 'dark', 'light', '#RRGGBB', or 'r,g,b')")


def _camera_backdrop_color(tree, color_input, lighting_rgb, camera_rgb):
    ray = tree.nodes.new("ShaderNodeLightPath")
    mix = tree.nodes.new("ShaderNodeMixRGB")
    mix.inputs[1].default_value = (*lighting_rgb, 1.0)
    mix.inputs[2].default_value = (*camera_rgb, 1.0)
    tree.links.new(ray.outputs["Is Camera Ray"], mix.inputs[0])
    tree.links.new(mix.outputs[0], color_input)


def setup_neutral_studio(scene, bounds, res=960, samples=32, preview_bg="dark", key=None):
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    try:
        cp = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("METAL", "OPTIX", "CUDA"):
            try:
                cp.compute_device_type = kind
                cp.get_devices()
                if any(d.type == kind for d in cp.devices):
                    for d in cp.devices:
                        d.use = d.type == kind
                    scene.cycles.device = "GPU"
                    break
            except Exception:
                continue
    except Exception:
        pass

    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = res
    scene.render.resolution_y = int(res * 0.68)
    scene.render.resolution_percentage = 100
    scene.view_settings.view_transform = "AgX"

    world_rgb, ground_rgb = _parse_preview_bg(preview_bg)
    ambient_rgb, bounce_rgb = _parse_preview_bg("dark")
    world = bpy.data.worlds.new("NeutralStudioWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        _camera_backdrop_color(world.node_tree, bg.inputs["Color"], ambient_rgb, world_rgb)
        bg.inputs["Strength"].default_value = 0.70

    bmin = Vector(bounds["min"])
    bmax = Vector(bounds["max"])
    center = (bmin + bmax) * 0.5
    diag = max((bmax - bmin).length, 1.0)

    key_data = bpy.data.lights.new("NeutralKey", type="SUN")
    key_data.energy = 3.4
    key_data.color = (1.0, 0.97, 0.92)
    key_data.angle = math.radians(4.5)
    key_ob = bpy.data.objects.new("NeutralKey", key_data)
    scene.collection.objects.link(key_ob)
    toward_key = Vector((-0.8, -0.9, 1.1))
    if key is not None:
        if len(key) != 3 or not all(math.isfinite(x) for x in key) or not any(key):
            raise ValueError("preview_key must be a nonzero [x, y, z] direction toward the key light")
        toward_key = Vector(key).normalized() * toward_key.length
    key_ob.location = center + toward_key * diag
    key_ob.rotation_euler = (center - key_ob.location).to_track_quat("-Z", "Y").to_euler()

    fill_data = bpy.data.lights.new("NeutralFill", type="AREA")
    fill_data.energy = diag * diag * 2.2
    fill_data.size = diag * 0.9
    fill_data.color = (0.82, 0.88, 0.98)
    fill_ob = bpy.data.objects.new("NeutralFill", fill_data)
    scene.collection.objects.link(fill_ob)
    fill_ob.location = center + Vector((diag * 0.95, -diag * 0.55, diag * 0.65))
    if key is not None and toward_key.x > 0:
        fill_ob.location.x = center.x - diag * 0.95
    fill_ob.rotation_euler = (center - fill_ob.location).to_track_quat("-Z", "Y").to_euler()

    bpy.ops.mesh.primitive_plane_add(size=diag * 3.0, location=(center.x, center.y, bmin.z - 0.002))
    ground = bpy.context.active_object
    ground.name = "__studio_ground"
    gm = bpy.data.materials.new("__studio_ground_mat")
    gm.use_nodes = True
    bsdf = gm.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        _camera_backdrop_color(gm.node_tree, bsdf.inputs["Base Color"], bounce_rgb, ground_rgb)
        bsdf.inputs["Roughness"].default_value = 0.92
    ground.data.materials.append(gm)

    cam_data = bpy.data.cameras.new("NeutralCam")
    cam_data.lens = 42.0
    cam_ob = bpy.data.objects.new("NeutralCam", cam_data)
    scene.collection.objects.link(cam_ob)
    scene.camera = cam_ob
    return cam_ob, center, diag


def parse_camera_spec(camera_arg, project_dir, parts_json=None):
    """Resolve optional plate-matched preview camera definitions.

    Supports:
      - JSON file path or inline JSON dict (`{"views": {...}}` or `{"eye": [...], "target": [...]}`)
      - Compact CLI shorthand: `ex,ey,ez:tx,ty,tz[:lens_mm]`
      - Fallback to `parts_json["preview_cameras"]` if declared
    Returns dict `{view_name: {"eye": Vector, "target": Vector, "lens": float, "ortho_scale": float|None, "res": (w,h)|None}}`.
    """
    raw = None
    if camera_arg:
        cand = camera_arg if os.path.isabs(camera_arg) else os.path.join(project_dir, camera_arg)
        if os.path.isfile(cand):
            with open(cand, encoding="utf-8") as f:
                raw = json.load(f)
        elif camera_arg.strip().startswith("{"):
            raw = json.loads(camera_arg)
        else:
            parts = camera_arg.split(":")
            if len(parts) not in (2, 3):
                raise ValueError(f"--camera must be JSON path/object or 'ex,ey,ez:tx,ty,tz[:lens]', got {camera_arg!r}")
            eye = [float(v) for v in parts[0].split(",")]
            target = [float(v) for v in parts[1].split(",")]
            lens = float(parts[2]) if len(parts) == 3 else 42.0
            if len(eye) != 3 or len(target) != 3:
                raise ValueError(f"--camera eye/target must each have 3 floats, got {camera_arg!r}")
            raw = {"plate_match": {"eye": eye, "target": target, "lens": lens}}
    elif isinstance(parts_json, dict) and isinstance(parts_json.get("preview_cameras"), dict):
        raw = parts_json["preview_cameras"]

    if not raw:
        return {}
    if "views" in raw and isinstance(raw["views"], dict):
        raw = raw["views"]
    elif "eye" in raw and "target" in raw:
        raw = {"plate_match": raw}

    out = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict) or "eye" not in spec or "target" not in spec:
            raise ValueError(f"Camera view '{name}' requires 'eye' and 'target' 3-vectors")
        res = spec.get("res")
        out[str(name)] = {
            "eye": Vector(tuple(float(v) for v in spec["eye"])),
            "target": Vector(tuple(float(v) for v in spec["target"])),
            "lens": float(spec.get("lens", 42.0)),
            "ortho_scale": float(spec["ortho_scale"]) if spec.get("ortho_scale") is not None else None,
            "res": (int(res[0]), int(res[1])) if isinstance(res, (list, tuple)) and len(res) == 2 else None,
        }
    return out


def render_previews(scene, bounds, out_dir, clay=False, hide_section=None, camera_views=None, preview_bg="dark", key=None):
    os.makedirs(out_dir, exist_ok=True)
    cam_ob, center, diag = setup_neutral_studio(scene, bounds, preview_bg=preview_bg, key=key)

    saved_mats = []
    if clay:
        clay_mat = bpy.data.materials.new("__neutral_clay")
        clay_mat.use_nodes = True
        bsdf = clay_mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.58, 0.58, 0.58, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.78
            bsdf.inputs["Metallic"].default_value = 0.0
        for ob in bpy.data.objects:
            if ob.type == "MESH" and ob.name != "__studio_ground":
                saved_mats.append((ob, list(ob.data.materials)))
                ob.data.materials.clear()
                ob.data.materials.append(clay_mat)

    default_views = {
        "quarter_front": {"eye": center + Vector((0.68, -1.05, 0.58)).normalized() * (diag * 1.15), "target": center, "lens": 42.0, "ortho_scale": None, "res": None},
        "high_overview": {"eye": center + Vector((0.35, -0.82, 1.12)).normalized() * (diag * 1.25), "target": center, "lens": 42.0, "ortho_scale": None, "res": None},
        "side_profile": {"eye": center + Vector((1.0, 0.0, 0.18)).normalized() * (diag * 1.18), "target": center, "lens": 42.0, "ortho_scale": None, "res": None},
    }
    views = camera_views if camera_views else default_views
    prefix = "clay_" if clay else ""
    orig_res = (scene.render.resolution_x, scene.render.resolution_y)
    for name, vspec in views.items():
        cam_ob.location = vspec["eye"]
        cam_ob.rotation_euler = (vspec["target"] - cam_ob.location).to_track_quat("-Z", "Y").to_euler()
        if vspec.get("ortho_scale") is not None:
            cam_ob.data.type = "ORTHO"
            cam_ob.data.ortho_scale = float(vspec["ortho_scale"])
        else:
            cam_ob.data.type = "PERSP"
            cam_ob.data.lens = float(vspec.get("lens", 42.0))
        if vspec.get("res"):
            scene.render.resolution_x, scene.render.resolution_y = vspec["res"]
        else:
            scene.render.resolution_x, scene.render.resolution_y = orig_res
        scene.render.filepath = os.path.join(out_dir, f"{prefix}{name}.png")
        t0 = time.time()
        bpy.ops.render.render(write_still=True)
        print(f"[preview] {prefix}{name}.png rendered in {time.time() - t0:.1f}s")
    scene.render.resolution_x, scene.render.resolution_y = orig_res

    if hide_section and hide_section in bpy.data.collections:
        col = bpy.data.collections[hide_section]
        for ob in col.all_objects:
            ob.hide_render = True
        hv = default_views["high_overview"]
        cam_ob.data.type = "PERSP"
        cam_ob.data.lens = 42.0
        cam_ob.location = hv["eye"]
        cam_ob.rotation_euler = (hv["target"] - cam_ob.location).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = os.path.join(out_dir, f"{prefix}cutaway_{hide_section}.png")
        bpy.ops.render.render(write_still=True)
        for ob in col.all_objects:
            ob.hide_render = False

    for ob, mats in saved_mats:
        ob.data.materials.clear()
        for m in mats:
            ob.data.materials.append(m)


def _read_glb_json(glb_path):
    with open(glb_path, "rb") as f:
        header = f.read(12)
        magic, _ver, _length = struct.unpack("<4sII", header)
        if magic != b"glTF":
            raise ValueError(f"Invalid GLB magic in {glb_path}")
        chunk_len, chunk_type = struct.unpack("<I4s", f.read(8))
        if chunk_type != b"JSON":
            raise ValueError(f"First chunk is not JSON in {glb_path}")
        return json.loads(f.read(chunk_len).decode("utf-8"))


def _checked_export_doc(path, parts_json):
    if "papers" not in parts_json:
        return _read_glb_json(path)
    doc, blob = read_glb(Path(path))
    for instance in _collect_mesh_instances(doc):
        mesh = doc["meshes"][instance["mesh_idx"]]
        transform = instance["world_mat"][:3, :3]
        for index, prim in enumerate(mesh["primitives"]):
            label = f"{instance['name']} primitive {index}"
            attributes = prim["attributes"]
            if "TEXCOORD_2" not in attributes:
                raise ValueError(f"{label}: missing TEXCOORD_2")
            pos = read_accessor(doc, blob, attributes["POSITION"]).astype(float)
            uv = read_accessor(doc, blob, attributes["TEXCOORD_2"]).astype(float)
            if uv.shape != (len(pos), 2) or not np.isfinite(uv).all():
                raise ValueError(f"{label}: expected a finite TEXCOORD_2 pair per position")
            if prim.get("mode", 4) != 4:
                raise ValueError(f"{label}: expected triangles")
            indices = read_accessor(doc, blob, prim["indices"]) if "indices" in prim else np.arange(len(pos))
            tris = indices.reshape(-1, 3)
            p, q, r = pos[tris].transpose(1, 0, 2)
            area2 = np.linalg.norm(np.cross((q - p) @ transform.T, (r - p) @ transform.T), axis=1)
            a, b, c = uv[tris].transpose(1, 0, 2)
            u, v = b - a, c - a
            uv_area2 = np.abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0])
            bad = np.flatnonzero(~np.isclose(uv_area2, area2, rtol=0.01, atol=0))
            if len(bad):
                i = bad[0]
                raise ValueError(f"{label}, triangle {i}: sheet area {uv_area2[i]/2:g} vs 3D area {area2[i]/2:g} m²")
    return doc


def _resize_export_copy(image, source, cap, is_normal):
    w, h = source.size
    if is_normal:
        image.colorspace_settings.name = "Non-Color"
    # Blender's Image.copy() does not carry unsaved size or pixel edits.
    if tuple(image.size) != (w, h):
        image.scale(w, h)
    pixels = np.empty(w * h * 4, dtype=np.float32)
    source.pixels.foreach_get(pixels)
    image.pixels.foreach_set(pixels)
    scale = cap / max(w, h)
    image.scale(max(1, round(w * scale)), max(1, round(h * scale)))
    if is_normal:
        pixels = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(pixels)
        rgb = pixels.reshape(-1, 4)[:, :3]
        rgb[:] = normalize_normal_rgb(rgb)
        image.pixels.foreach_set(pixels)
    image.pack()


def _normal_texture_node(socket, groups):
    while socket and socket.is_linked and socket.links[0].is_valid:
        link = socket.links[0]
        node = link.from_node
        if node.type == "REROUTE":
            socket = node.inputs[0]
            continue
        if node.type == "GROUP" and node.node_tree:
            output = next((n for n in node.node_tree.nodes if n.type == "GROUP_OUTPUT" and n.is_active_output), None)
            sockets = output.inputs if output else ()
            groups = (*groups, node)
        elif node.type == "GROUP_INPUT" and groups:
            sockets = groups[-1].inputs
            groups = groups[:-1]
        else:
            return node if node.type == "TEX_IMAGE" and link.from_socket.name == "Color" else None
        socket = next((s for s in sockets if s.identifier == link.from_socket.identifier), None)
    return None


def _export_texture_nodes():
    materials = {slot.material for ob in bpy.context.selected_objects for slot in ob.material_slots if slot.material}
    pending = [(mat.node_tree, ()) for mat in materials if mat.node_tree]
    textures, normals = set(), set()
    while pending:
        tree, groups = pending.pop()
        for node in tree.nodes:
            if node.type == "GROUP" and node.node_tree:
                pending.append((node.node_tree, (*groups, node)))
            elif node.type == "TEX_IMAGE" and node.image:
                textures.add(node)
            elif node.type == "NORMAL_MAP":
                normals.add(_normal_texture_node(node.inputs["Color"], groups))
    return textures, normals


@contextmanager
def _downscaled_export_images(max_tex_size):
    if not max_tex_size or max_tex_size <= 0:
        yield
        return

    textures, normals = _export_texture_nodes()
    with ExitStack() as cleanup:
        copies = {}
        for node in textures:
            source = node.image
            w, h = source.size
            if not min(w, h) or max(w, h) <= max_tex_size:
                continue
            is_normal = node in normals
            key = (source, is_normal)
            if key not in copies:
                image = source.copy()
                cleanup.callback(bpy.data.images.remove, image)
                _resize_export_copy(image, source, max_tex_size, is_normal)
                copies[key] = image
            cleanup.callback(setattr, node, "image", source)
            node.image = copies[key]
        yield


def _gltf_export_kwargs(filepath, image_format, jpeg_quality=90):
    props = set(bpy.ops.export_scene.gltf.get_rna_type().properties.keys())
    kw = dict(
        filepath=filepath,
        export_format="GLB",
        use_selection=True,
        export_extras=True,
        export_yup=True,
        export_apply=True,
        export_attributes=False,
        export_image_format=image_format,
        export_image_quality=int(jpeg_quality),
        export_normals=True,
        export_texcoords=True,
        export_materials="EXPORT",
        export_animations=False,
        export_lights=False,
        export_cameras=False,
    )
    return {k: v for k, v in kw.items() if k in props or k == "filepath"}


def _export_selected_glb(path, parts_json, image_format, jpeg_quality, max_tex_size):
    if "papers" in parts_json:
        for ob in bpy.context.selected_objects:
            if ob.type == "MESH":
                write_sheet_layer(ob.data, ob.matrix_world.to_3x3())
    with _downscaled_export_images(max_tex_size):
        bpy.ops.export_scene.gltf(**_gltf_export_kwargs(str(path), image_format, jpeg_quality))
    return _checked_export_doc(path, parts_json)


def _build_scene_nav_bvh(parts_json, only_sections=None):
    """Build a world-space Blender Z-up BVH over all non-cutaway section meshes, tracking triangle owners."""
    parts_spec = parts_json.get("parts") or {}
    sections = sorted(parts_spec.keys())
    if only_sections is not None:
        sections = [s for s in sections if s in only_sections]

    deps = bpy.context.evaluated_depsgraph_get()
    verts = []
    polys = []
    tri_owners = []
    sec_aabbs = {}
    sec_tris = {}

    for sec in sections:
        spec = parts_spec.get(sec) or {}
        col = bpy.data.collections.get(sec)
        if col is None:
            continue
        is_cutaway = bool(spec.get("cutaway"))
        s_min = [math.inf, math.inf, math.inf]
        s_max = [-math.inf, -math.inf, -math.inf]
        tri_count = 0

        for ob in col.all_objects:
            if ob.type != "MESH" or ob.hide_render:
                continue
            eval_ob = ob.evaluated_get(deps)
            me = eval_ob.to_mesh()
            if me is None:
                continue
            try:
                me.calc_loop_triangles()
                mat = eval_ob.matrix_world
                base_v = len(verts)
                local_v = [mat @ v.co for v in me.vertices]
                for p in local_v:
                    for k in range(3):
                        if p[k] < s_min[k]:
                            s_min[k] = p[k]
                        if p[k] > s_max[k]:
                            s_max[k] = p[k]
                tri_count += len(me.loop_triangles)
                if not is_cutaway and local_v and me.loop_triangles:
                    verts.extend(local_v)
                    for lt in me.loop_triangles:
                        i0, i1, i2 = lt.vertices
                        polys.append((base_v + i0, base_v + i1, base_v + i2))
                        tri_owners.append((sec, ob))
            finally:
                eval_ob.to_mesh_clear()

        if math.isfinite(s_min[0]):
            sec_aabbs[sec] = (s_min, s_max)
            sec_tris[sec] = tri_count

    bvh = BVHTree.FromPolygons(verts, polys, all_triangles=True) if polys else None
    return bvh, tri_owners, sec_aabbs, sec_tris


def _in_region_2d(bx, by, spec, pad=0.0):
    if "circle" in spec:
        cx, cy, r = (float(v) for v in spec["circle"])
        return math.hypot(bx - cx, by - cy) <= (r + pad)
    if "rect" in spec:
        x0, y0, x1, y1 = (float(v) for v in spec["rect"])
        return (x0 - pad) <= bx <= (x1 + pad) and (y0 - pad) <= by <= (y1 + pad)
    return False


def measure_nav_data(parts_json, only_sections=None):
    """Measure walkable layered heightfields via BVH raycast (glTF Y-up) and tag hit floor objects `walkable=True`."""
    bvh, tri_owners, sec_aabbs, _sec_tris = _build_scene_nav_bvh(parts_json, only_sections=only_sections)
    bounds = parts_json["bounds"]
    parts_spec = parts_json.get("parts") or {}
    nav_cfg = parts_json.get("nav")

    if isinstance(nav_cfg, dict):
        agent_raw = nav_cfg.get("agent") or {}
        agent = {
            "radius": float(agent_raw.get("radius", 0.30)),
            "height": float(agent_raw.get("height", 1.75)),
            "max_step": float(agent_raw.get("max_step", 0.35)),
        }
        cell = float(nav_cfg.get("cell", 0.25))
        layer_specs = nav_cfg.get("layers") or {}
        hazard_specs = nav_cfg.get("hazards") or {}
        obstacle_specs = nav_cfg.get("obstacles") or {}
    else:
        # Synthesize baseline layers from declared clearances so --export-nav works even without a nav block
        agent = {"radius": 0.30, "height": 1.75, "max_step": 0.35}
        cell = 0.25
        layer_specs = {}
        hazard_specs = {}
        obstacle_specs = {}
        for cname, cspec in sorted((parts_json.get("clearances") or {}).items()):
            if "slope_y" in cspec:
                x0, x1 = float(cspec["x"][0]), float(cspec["x"][1])
                y0, y1 = float(cspec["slope_y"][0]), float(cspec["slope_y"][1])
                zlo = min(float(cspec["z_at_y0"][0]), float(cspec["z_at_y1"][0])) - 0.5
                zhi = max(float(cspec["z_at_y0"][0]), float(cspec["z_at_y1"][0])) + 0.5
                layer_specs[cname] = {"zone": cname, "rect": [x0, y0, x1, y1], "z_band": [zlo, zhi]}
            elif "min" in cspec and "max" in cspec:
                lo, hi = cspec["min"], cspec["max"]
                layer_specs[cname] = {
                    "zone": cname,
                    "rect": [float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])],
                    "z_band": [float(lo[2]) - 0.6, float(lo[2]) + 0.6],
                }

    down = Vector((0.0, 0.0, -1.0))
    up = Vector((0.0, 0.0, 1.0))
    layers_out = []
    tagged_walkable = 0

    for lid, lspec in sorted(layer_specs.items()):
        x0, y0, x1, y1 = (float(v) for v in lspec["rect"])
        z_band = lspec.get("z_band")
        if z_band:
            z_lo, z_hi = float(z_band[0]), float(z_band[1])
        else:
            z_lo, z_hi = float(bounds["min"][2]) - 0.2, float(bounds["max"][2]) + 0.2

        # glTF Y-up: x stays x0..x1, z becomes -y1..-y0
        gz0, gz1 = -y1, -y0
        cols = max(1, int(math.ceil((x1 - x0) / cell)))
        rows = max(1, int(math.ceil((gz1 - gz0) / cell)))
        y_base = round(z_lo, 4)

        y_mm = [0] * (cols * rows)
        flags = [0] * (cols * rows)

        layer_hazards = [
            (hid, hspec) for hid, hspec in hazard_specs.items()
            if hspec.get("layer") in (None, lid)
        ]
        layer_obstacles = [
            (oid, ospec) for oid, ospec in obstacle_specs.items()
            if ospec.get("layer") in (None, lid)
        ]

        for r in range(rows):
            gz = gz0 + (r + 0.5) * cell
            by = -gz
            for c in range(cols):
                idx = r * cols + c
                gx = x0 + (c + 0.5) * cell
                bx = gx

                if any(_in_region_2d(bx, by, hspec, pad=0.0) and hspec.get("blocks_walk", True) for _, hspec in layer_hazards):
                    flags[idx] = 2
                    continue
                if any(_in_region_2d(bx, by, ospec, pad=0.0) for _, ospec in layer_obstacles):
                    flags[idx] = 4
                    continue
                if bvh is None:
                    flags[idx] = 0
                    continue

                # Raycast down through z_band to find highest upward-facing walkable surface
                probe_z = z_hi
                hit_z = None
                hit_ob = None
                for _step in range(8):
                    span = probe_z - z_lo
                    if span <= 1e-4:
                        break
                    loc, normal, fidx, dist = bvh.ray_cast(Vector((bx, by, probe_z)), down, span)
                    if loc is None or dist is None:
                        break
                    if normal is not None and normal.z > 0.55:
                        hit_z = float(loc.z)
                        hit_ob = tri_owners[fidx][1]
                        break
                    probe_z = float(loc.z) - 0.02

                if hit_z is None:
                    flags[idx] = 0
                    continue

                # Check vertical headroom clearance against non-cutaway obstacles
                head_dist = max(0.2, agent["height"] - 0.25)
                hloc, _hnrm, _hfidx, hdist = bvh.ray_cast(Vector((bx, by, hit_z + 0.18)), up, head_dist)
                if hloc is not None and hdist is not None and hdist < head_dist:
                    flags[idx] = 4
                    y_mm[idx] = int(round((hit_z - y_base) * 1000.0))
                    continue

                flags[idx] = 1
                y_mm[idx] = int(round((hit_z - y_base) * 1000.0))
                if hit_ob is not None and not hit_ob.get("walkable"):
                    hit_ob["walkable"] = True
                    tagged_walkable += 1

        layers_out.append(
            {
                "id": lid,
                "zone": str(lspec.get("zone", lid)),
                "origin_xz": [round(x0, 5), round(gz0, 5)],
                "cell": round(cell, 5),
                "cols": cols,
                "rows": rows,
                "y_base": y_base,
                "y_mm": y_mm,
                "flags": flags,
            }
        )

    hazards_out = []
    for hid, hspec in sorted(hazard_specs.items()):
        entry = {
            "id": hid,
            "kind": str(hspec.get("kind", "hazard")),
            "layer": str(hspec.get("layer", "")),
            "blocks_walk": bool(hspec.get("blocks_walk", True)),
        }
        if "circle" in hspec:
            cx, cy, rad = (float(v) for v in hspec["circle"])
            entry["center_xz"] = [round(cx, 5), round(-cy, 5)]
            entry["radius"] = round(rad, 5)
            floor_y = float(bounds["min"][2])
            if bvh is not None:
                loc, _n, _fi, _d = bvh.ray_cast(Vector((cx, cy, float(bounds["max"][2]) + 0.1)), down, float(bounds["max"][2] - bounds["min"][2]) + 1.0)
                if loc is not None:
                    floor_y = float(loc.z)
            entry["floor_y"] = round(floor_y, 4)
        elif "rect" in hspec:
            rx0, ry0, rx1, ry1 = (float(v) for v in hspec["rect"])
            entry["min_xz"] = [round(rx0, 5), round(-ry1, 5)]
            entry["max_xz"] = [round(rx1, 5), round(-ry0, 5)]
        hazards_out.append(entry)

    obstacles_out = []
    for oid, ospec in sorted(obstacle_specs.items()):
        entry = {
            "id": oid,
            "kind": str(ospec.get("kind", "obstacle")),
            "layer": str(ospec.get("layer", "")),
        }
        if "circle" in ospec:
            cx, cy, rad = (float(v) for v in ospec["circle"])
            entry["center_xz"] = [round(cx, 5), round(-cy, 5)]
            entry["radius"] = round(rad, 5)
        elif "rect" in ospec:
            rx0, ry0, rx1, ry1 = (float(v) for v in ospec["rect"])
            entry["min_xz"] = [round(rx0, 5), round(-ry1, 5)]
            entry["max_xz"] = [round(rx1, 5), round(-ry0, 5)]
        obstacles_out.append(entry)

    sections_out = []
    colliders_out = []
    for sec, (smin, smax) in sorted(sec_aabbs.items()):
        is_cut = bool((parts_spec.get(sec) or {}).get("cutaway"))
        aabb = _blender_aabb_to_gltf(smin, smax)
        sections_out.append({"id": sec, "cutaway": is_cut, "bounds": aabb})
        if not is_cut:
            colliders_out.append({"id": f"{sec}_bounds", "section": sec, "kind": "box", **aabb})

    sockets_out = []
    for sname, sspec in sorted((parts_json.get("sockets") or {}).items()):
        host = str(sspec.get("host_section", ""))
        if only_sections is not None and host and host not in only_sections:
            continue
        node_name = sname if sname.startswith("socket_") else f"socket_{sname}"
        rot_deg = sspec.get("rotation_deg", [0.0, 0.0, 0.0])
        q = Euler(tuple(math.radians(float(a)) for a in rot_deg), "XYZ").to_quaternion()
        # Convert Blender Z-up quaternion to glTF Y-up: (qx, qz, -qy, qw)
        sockets_out.append(
            {
                "name": sname,
                "node": node_name,
                "host_section": host,
                "accepts": str(sspec.get("accepts", "")),
                "position": _blender_to_gltf_pos(sspec["position"]),
                "rotation_quat": [round(q.x, 6), round(q.z, 6), round(-q.y, 6), round(q.w, 6)],
            }
        )

    nav_doc = {
        "schema": "blueprint-nav/1",
        "coordinate_space": "gltf_yup",
        "units": "m",
        "source": {},
        "agent": agent,
        "cell": round(cell, 5),
        "bounds": _blender_aabb_to_gltf(bounds["min"], bounds["max"]),
        "layers": layers_out,
        "hazards": hazards_out,
        "obstacles": obstacles_out,
        "colliders": colliders_out,
        "sockets": sockets_out,
        "sections": sections_out,
    }
    print(
        f"[nav] measured {len(layers_out)} layer(s), {len(hazards_out)} hazard(s), "
        f"{len(obstacles_out)} obstacle(s), tagged {tagged_walkable} walkable mesh(es)"
    )
    return nav_doc


def write_nav_json(nav_doc, out_path, parts_path=None, glb_path=None):
    doc = copy.deepcopy(nav_doc)
    if parts_path and os.path.isfile(parts_path):
        doc["source"]["parts_sha256"] = _sha256_file(parts_path)
    if glb_path and os.path.isfile(glb_path):
        doc["source"]["glb_sha256"] = _sha256_file(glb_path)
    _atomic_write_json(out_path, doc)
    print(f"[nav] wrote {os.path.abspath(out_path)}")
    return doc


def build_lights_rig(parts_json):
    """Export declared parts.json `lights` block into glTF Y-up (`blueprint-lights-rig/1`) without any Cycles coupling."""
    lights_cfg = parts_json.get("lights") or {}
    groups_out = {}
    for gid, gspec in sorted((lights_cfg.get("groups") or {}).items()):
        kind = str(gspec.get("kind", "emitters"))
        if kind == "sky":
            entry = {
                "kind": "sky",
                "color": [round(float(v), 5) for v in gspec.get("color", [0.6, 0.72, 0.9])],
                "strength": round(float(gspec.get("strength", 1.0)), 5),
            }
            if "sun_dir" in gspec:
                entry["sun_dir"] = _blender_to_gltf_pos(gspec["sun_dir"])
                entry["sun_color"] = [round(float(v), 5) for v in gspec.get("sun_color", [1.0, 0.92, 0.8])]
                entry["sun_strength"] = round(float(gspec.get("sun_strength", 3.0)), 5)
                entry["sun_angle_deg"] = round(float(gspec.get("sun_angle_deg", 2.0)), 4)
            groups_out[gid] = entry
        else:
            emitters_out = []
            for em in gspec.get("emitters") or []:
                e_out = {
                    "kind": str(em.get("kind", "point")),
                    "position": _blender_to_gltf_pos(em["position"]),
                    "color": [round(float(v), 5) for v in em.get("color", [1.0, 0.85, 0.65])],
                    "energy": round(float(em.get("energy", 50.0)), 5),
                }
                if "radius" in em:
                    e_out["radius"] = round(float(em["radius"]), 5)
                if "size" in em:
                    sz = em["size"]
                    e_out["size"] = [round(float(sz[0]), 5), round(float(sz[1]), 5)] if isinstance(sz, list) else [round(float(sz), 5), round(float(sz), 5)]
                if "normal" in em:
                    e_out["normal"] = _blender_to_gltf_pos(em["normal"])
                if "spot_deg" in em:
                    e_out["spot_deg"] = round(float(em["spot_deg"]), 4)
                emitters_out.append(e_out)
            groups_out[gid] = {"kind": "emitters", "emitters": emitters_out}

    apertures_out = []
    for ap in lights_cfg.get("apertures") or []:
        apertures_out.append(
            {
                "id": str(ap.get("id", "aperture")),
                "group": str(ap.get("group", "")),
                "center": _blender_to_gltf_pos(ap["center"]),
                "normal": _blender_to_gltf_pos(ap["normal"]),
                "size": [round(float(v), 5) for v in ap.get("size", [2.0, 2.0])],
                "length": round(float(ap.get("length", 5.0)), 5),
            }
        )

    return {
        "schema": "blueprint-lights-rig/1",
        "coordinate_space": "gltf_yup",
        "units": "m",
        "source": {},
        "probe_spacing": round(float(lights_cfg.get("probe_spacing", 1.5)), 4),
        "groups": groups_out,
        "apertures": apertures_out,
    }


def write_lights_json(lights_doc, out_path, parts_path=None, glb_path=None):
    doc = copy.deepcopy(lights_doc)
    if parts_path and os.path.isfile(parts_path):
        doc["source"]["parts_sha256"] = _sha256_file(parts_path)
    if glb_path and os.path.isfile(glb_path):
        doc["source"]["glb_sha256"] = _sha256_file(glb_path)
    _atomic_write_json(out_path, doc)
    print(f"[lights] wrote {os.path.abspath(out_path)} ({len(doc['groups'])} group(s), {len(doc['apertures'])} aperture(s))")
    return doc


def _create_socket_empty(sname, sspec, sock_col, parent, offset_blender=Vector((0.0, 0.0, 0.0))):
    node_name = sname if sname.startswith("socket_") else f"socket_{sname}"
    se = bpy.data.objects.new(node_name, None)
    se.empty_display_type = "ARROWS"
    se.empty_display_size = 0.25
    pos = Vector(tuple(float(v) for v in sspec["position"])) - offset_blender
    se.location = (pos.x, pos.y, pos.z)
    rot_deg = sspec.get("rotation_deg", [0.0, 0.0, 0.0])
    se.rotation_euler = tuple(math.radians(float(a)) for a in rot_deg)
    se["socket_name"] = sname
    host = sspec.get("host_section", "")
    if host:
        se["host_section"] = str(host)
    if "accepts" in sspec:
        se["accepts"] = str(sspec["accepts"])
    sock_col.objects.link(se)
    se.parent = parent
    return se, node_name


def export_sectioned_glb(parts_json, out_path, only_sections=None, image_format="AUTO", jpeg_quality=90, max_tex_size=0):
    """Reparent each declared section under a named section Empty + export sockets, verify GLB, atomic replace, restore scene."""
    root = bpy.data.objects.get(parts_json.get("root", "ROOT"))
    parts_spec = parts_json.get("parts") or {}
    sections = sorted(parts_spec.keys())
    if only_sections is not None:
        sections = [s for s in sections if s in only_sections]

    export_objs = [root]
    expected_nodes = {root.name}
    temp_empties = []
    temp_cols = []
    saved_parents = []

    try:
        for sec in sections:
            col = bpy.data.collections.get(sec)
            if col is None:
                continue
            meshes = [o for o in col.all_objects if o.type == "MESH" and not o.hide_render]
            if not meshes:
                continue
            sec_empty = bpy.data.objects.new(sec, None)
            col.objects.link(sec_empty)
            sec_empty.parent = root
            sec_spec = parts_spec.get(sec) or {}
            if sec_spec.get("cutaway"):
                sec_empty["cutaway"] = True
            temp_empties.append(sec_empty)
            export_objs.append(sec_empty)
            expected_nodes.add(sec)
            for ob in meshes:
                saved_parents.append((ob, ob.parent, ob.matrix_parent_inverse.copy()))
                ob.parent = sec_empty
                export_objs.append(ob)

        sockets = parts_json.get("sockets") or {}
        if sockets:
            sock_col = bpy.data.collections.new("90_sockets")
            bpy.context.scene.collection.children.link(sock_col)
            temp_cols.append(sock_col)
            for sname, sspec in sorted(sockets.items()):
                host = sspec.get("host_section", "")
                if only_sections is not None and host and host not in only_sections:
                    continue
                se, node_name = _create_socket_empty(sname, sspec, sock_col, root)
                temp_empties.append(se)
                export_objs.append(se)
                expected_nodes.add(node_name)

        bpy.context.view_layer.update()
        for o in bpy.context.view_layer.objects:
            o.select_set(False)
        for o in export_objs:
            o.select_set(True)

        abs_out = os.path.abspath(out_path)
        os.makedirs(os.path.dirname(abs_out), exist_ok=True)
        tmp_out = f"{abs_out}.tmp.{os.getpid()}.glb"

        try:
            doc = _export_selected_glb(tmp_out, parts_json, image_format, jpeg_quality, max_tex_size)
            exported_names = {n.get("name") for n in doc.get("nodes", [])}
            missing = sorted(expected_nodes - exported_names)
            if missing:
                raise RuntimeError(f"Exported GLB missing expected nodes: {missing}")
            os.replace(tmp_out, abs_out)
        finally:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)

        size_kb = os.path.getsize(abs_out) / 1024.0
        print(f"[export] wrote {abs_out} ({size_kb:.1f} KB, {len(sections)} sections, {len(sockets)} sockets)")
        return doc
    finally:
        for ob, old_parent, old_inv in saved_parents:
            ob.parent = old_parent
            ob.matrix_parent_inverse = old_inv
        for emp in temp_empties:
            bpy.data.objects.remove(emp, do_unlink=True)
        for c in temp_cols:
            bpy.data.collections.remove(c)
        bpy.context.view_layer.update()


def export_kit_sections(parts_json, out_dir, only_sections=None, image_format="AUTO", parts_path=None, jpeg_quality=90, max_tex_size=0):
    """Export each declared section as an independently loadable GLB + atomic `kit_manifest.json`."""
    parts_spec = parts_json.get("parts") or {}
    sections = sorted(parts_spec.keys())
    if only_sections is not None:
        sections = [s for s in sections if s in only_sections]

    _, _, sec_aabbs, sec_tris = _build_scene_nav_bvh(parts_json, only_sections=only_sections)
    abs_dir = os.path.abspath(out_dir)
    os.makedirs(os.path.dirname(abs_dir), exist_ok=True)
    stage_dir = f"{abs_dir}.tmp.{os.getpid()}"
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir)
    os.makedirs(stage_dir, exist_ok=True)

    sockets_all = parts_json.get("sockets") or {}
    manifest_sections = []

    try:
        for sec in sections:
            col = bpy.data.collections.get(sec)
            if col is None:
                continue
            meshes = [o for o in col.all_objects if o.type == "MESH" and not o.hide_render]
            if not meshes or sec not in sec_aabbs:
                continue

            smin, smax = sec_aabbs[sec]
            pivot_bl = Vector((0.5 * (smin[0] + smax[0]), 0.5 * (smin[1] + smax[1]), smin[2]))
            sec_spec = parts_spec.get(sec) or {}

            sec_empty = bpy.data.objects.new(sec, None)
            col.objects.link(sec_empty)
            if sec_spec.get("cutaway"):
                sec_empty["cutaway"] = True

            saved_state = []
            temp_empties = [sec_empty]
            temp_cols = []
            export_objs = [sec_empty]
            expected_nodes = {sec}
            sec_socket_names = []

            try:
                for ob in meshes:
                    saved_state.append((ob, ob.parent, ob.matrix_parent_inverse.copy(), ob.location.copy()))
                    ob.location = ob.location - pivot_bl
                    ob.parent = sec_empty
                    export_objs.append(ob)

                hosted_sockets = [
                    (sn, ss) for sn, ss in sorted(sockets_all.items()) if ss.get("host_section") == sec
                ]
                if hosted_sockets:
                    scol = bpy.data.collections.new(f"__kit_sockets_{sec}")
                    bpy.context.scene.collection.children.link(scol)
                    temp_cols.append(scol)
                    for sn, ss in hosted_sockets:
                        se, node_name = _create_socket_empty(sn, ss, scol, sec_empty, offset_blender=pivot_bl)
                        temp_empties.append(se)
                        export_objs.append(se)
                        expected_nodes.add(node_name)
                        sec_socket_names.append(node_name)

                bpy.context.view_layer.update()
                for o in bpy.context.view_layer.objects:
                    o.select_set(False)
                for o in export_objs:
                    o.select_set(True)

                sec_file = f"{sec}.glb"
                sec_path = os.path.join(stage_dir, sec_file)
                doc = _export_selected_glb(sec_path, parts_json, image_format, jpeg_quality, max_tex_size)
                exported_names = {n.get("name") for n in doc.get("nodes", [])}
                missing = sorted(expected_nodes - exported_names)
                if missing:
                    raise RuntimeError(f"Kit section {sec} missing expected nodes: {missing}")

                local_min = [smin[k] - pivot_bl[k] for k in range(3)]
                local_max = [smax[k] - pivot_bl[k] for k in range(3)]
                att = sec_spec.get("attaches_to") or []
                att_list = [att] if isinstance(att, str) else list(att)
                manifest_sections.append(
                    {
                        "id": sec,
                        "file": sec_file,
                        "sha256": _sha256_file(sec_path),
                        "assembly_translation": _blender_to_gltf_pos(pivot_bl),
                        "bounds_local": _blender_aabb_to_gltf(local_min, local_max),
                        "bounds_world": _blender_aabb_to_gltf(smin, smax),
                        "triangles": int(sec_tris.get(sec, 0)),
                        "cutaway": bool(sec_spec.get("cutaway")),
                        "attaches_to": att_list,
                        "sockets": sec_socket_names,
                    }
                )
            finally:
                for ob, old_p, old_inv, old_loc in saved_state:
                    ob.parent = old_p
                    ob.matrix_parent_inverse = old_inv
                    ob.location = old_loc
                for emp in temp_empties:
                    bpy.data.objects.remove(emp, do_unlink=True)
                for c in temp_cols:
                    bpy.data.collections.remove(c)
                bpy.context.view_layer.update()

        manifest = {
            "schema": "blueprint-kit/1",
            "coordinate_space": "gltf_yup",
            "units": "m",
            "source": {"parts_sha256": _sha256_file(parts_path)} if (parts_path and os.path.isfile(parts_path)) else {},
            "sections": manifest_sections,
        }
        _atomic_write_json(os.path.join(stage_dir, "kit_manifest.json"), manifest)

        # Swap stage_dir into abs_dir cleanly
        backup_dir = f"{abs_dir}.old.{os.getpid()}"
        if os.path.exists(abs_dir):
            os.replace(abs_dir, backup_dir)
        try:
            os.replace(stage_dir, abs_dir)
        except Exception:
            if os.path.exists(backup_dir) and not os.path.exists(abs_dir):
                os.replace(backup_dir, abs_dir)
            raise
        finally:
            if os.path.exists(backup_dir):
                shutil.rmtree(backup_dir, ignore_errors=True)

        print(f"[kit] wrote {len(manifest_sections)} section GLB(s) + kit_manifest.json to {abs_dir}")
        return manifest
    finally:
        if os.path.exists(stage_dir):
            shutil.rmtree(stage_dir, ignore_errors=True)


def _finish_paper_sections(kit, sections):
    deps = bpy.context.evaluated_depsgraph_get()
    for sec in sections:
        spec = kit.P["parts"][sec]
        overrides = spec.get("paper_overrides", {})
        col = bpy.data.collections.get(sec)
        meshes = [o for o in col.all_objects if o.type == "MESH" and not o.hide_render] if col else []
        unknown = overrides.keys() - {ob.name for ob in meshes}
        if unknown:
            raise ValueError(f"{sec}.paper_overrides: unknown mesh names {sorted(unknown)}")
        for ob in meshes:
            if ob.modifiers:
                evaluated = ob.evaluated_get(deps)
                mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=deps)
                ob.modifiers.clear()
                ob.data = mesh
            elif ob.data.users > 1:
                ob.data = ob.data.copy()
            name = overrides.get(ob.name, spec["paper"])
            material = kit.mat(name)
            if material.name != name:
                raise ValueError(f"{sec}/{ob.name}: expected material {name!r}, got {material.name!r}")
            ob.data.materials.clear()
            ob.data.materials.append(material)
            if not ob.data.uv_layers:
                write_sheet_layer(ob.data, ob.matrix_world.to_3x3())


def _build_panel(ctx, section, item):
    name = f"{ctx.part}__{item['id']}"
    env = section["envelope"]
    problems = panel_problems(item, (env["min"], env["max"]), ctx.P.get("tolerance", 0.01),
                              ctx.P.get("min_fold_deg", 10))
    if problems:
        raise ValueError(f"{name}: " + "; ".join(problems))
    bm = bmesh.new()
    try:
        vertices = {key: bm.verts.new(point) for key, point in item["vertices"].items()}
        faces = [bm.faces.new([vertices[key] for key in loop]) for loop in item["faces"]]
        bm.normal_update()  # triangulate projects each face along its normal, which a new face lacks
        bmesh.ops.triangulate(bm, faces=faces)
        bm.normal_update()
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
    finally:
        bm.free()
    obj = bpy.data.objects.new(name, mesh)
    if obj.name != name:
        raise ValueError(f"{name}: Blender assigned {obj.name!r}; use a unique, shorter object name")
    ctx.kit.finalize_object(obj, ctx.part, section.get("material"), smooth_angle_deg=0)


def build_project(project_dir, only_sections=None):
    project_dir = os.path.abspath(project_dir)
    parts_path = os.path.join(project_dir, "parts.json")
    with open(parts_path, encoding="utf-8") as f:
        parts_json = expanded(json.load(f))

    problems = paper_problems(parts_json, parts_json.get("parts") or {})
    if problems:
        raise ValueError("\n".join(problems))
    t0 = time.time()
    kit = BlueprintKit(project_dir, parts_json)
    scene = kit.new_scene()
    for name in parts_json.get("papers", {}):
        kit.mat(name)
    kit.ensure_root()
    ctx = BuildCtx(scene, kit, parts_json)

    parts_dir = os.path.join(project_dir, "parts")
    added_sys_path = False
    if parts_dir not in sys.path:
        sys.path.insert(0, parts_dir)
        added_sys_path = True

    try:
        declared = sorted((parts_json.get("parts") or {}).keys())
        if only_sections is not None:
            unknown = sorted(set(only_sections) - set(declared))
            if unknown:
                raise KeyError(f"--only named undeclared section(s): {unknown}")
            targets = [s for s in declared if s in only_sections]
        else:
            targets = declared

        for sec in targets:
            sec_path = os.path.join(parts_dir, f"{sec}.py")
            section = parts_json["parts"][sec]
            items = section.get("items", [])
            ctx.part = sec
            t1 = time.time()
            if os.path.isfile(sec_path):
                spec = importlib.util.spec_from_file_location(sec, sec_path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mod.build(ctx)
            elif needs_builder(items):
                raise FileNotFoundError(f"Declared section '{sec}' missing builder file {sec_path}")
            for item in items:
                if is_panels(item):
                    _build_panel(ctx, section, item)
            print(f"[build] {sec}: {time.time() - t1:.2f}s")
    finally:
        if added_sys_path and parts_dir in sys.path:
            sys.path.remove(parts_dir)

    if "papers" in parts_json:
        _finish_paper_sections(kit, targets)
    print(f"[build] built {len(targets)} section(s) in {time.time() - t0:.2f}s")
    return scene, parts_json


def _test_preview_backdrops(bounds):
    lighting = []
    for preset in ("dark", "light"):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        setup_neutral_studio(scene, bounds, preview_bg=preset)
        ground = bpy.data.objects["__studio_ground"].data.materials[0]
        bg = scene.world.node_tree.nodes["Background"]
        bsdf = ground.node_tree.nodes["Principled BSDF"]
        values = [bg.inputs["Strength"].default_value]
        for socket, camera_rgb in zip((bg.inputs["Color"], bsdf.inputs["Base Color"]), _parse_preview_bg(preset)):
            mix = socket.links[0].from_node
            assert mix.inputs[0].links[0].from_socket.name == "Is Camera Ray"
            np.testing.assert_allclose(mix.inputs[2].default_value[:3], camera_rgb)
            values.extend(mix.inputs[1].default_value[:3])
        lighting.append(values)
    assert lighting[0] == lighting[1]
    assert _parse_preview_bg("light")[0][0] > _parse_preview_bg("dark")[0][0]
    assert _parse_preview_bg("#f0eadc")[0][0] > 0.80


def _test_texture_exports(parts_json, tmp):
    mesh = next(o for o in bpy.data.collections["10_base"].objects if o.type == "MESH")
    tree = mesh.data.materials[0].node_tree
    bsdf = tree.nodes.get("Principled BSDF")
    tex = tree.nodes.new("ShaderNodeTexImage")
    image = bpy.data.images.new("pattern", 128, 128, alpha=False)
    tex.image = image
    pattern = np.random.default_rng(321).random((128, 128, 4), dtype=np.float32)
    pattern[..., 3] = 1
    image.pixels.foreach_set(pattern.ravel())
    image.pack()
    tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    jpeg_sizes = []
    for quality in (10, 95):
        path = os.path.join(tmp, f"quality-{quality}.glb")
        doc = export_sectioned_glb(parts_json, path, image_format="JPEG", jpeg_quality=quality)
        embedded = next(img for img in doc["images"] if img["mimeType"] == "image/jpeg")
        jpeg_sizes.append(doc["bufferViews"][embedded["bufferView"]]["byteLength"])
    assert jpeg_sizes[0] < jpeg_sizes[1], jpeg_sizes

    normal_tex = tree.nodes.new("ShaderNodeTexImage")
    normal = bpy.data.images.new("directions", 8, 8, alpha=False)
    normal.colorspace_settings.name = "Non-Color"
    normal_tex.image = normal
    pixels = np.ones((8, 8, 4), dtype=np.float32)
    pixels[::2, :, :3] = (0.5, 0.5, 1)
    pixels[1::2, :, :3] = (1, 0.5, 0.5)
    normal.pixels.foreach_set(pixels.ravel())
    original = normal.pixels[:]
    nm = tree.nodes.new("ShaderNodeNormalMap")
    group = bpy.data.node_groups.new("normal colour", "ShaderNodeTree")
    group.interface.new_socket(name="RGB", in_out="INPUT", socket_type="NodeSocketColor")
    group.interface.new_socket(name="RGB", in_out="OUTPUT", socket_type="NodeSocketColor")
    entry = group.nodes.new("NodeGroupInput")
    out = group.nodes.new("NodeGroupOutput")
    group.links.new(entry.outputs[0], out.inputs[0])
    relay = tree.nodes.new("ShaderNodeGroup")
    relay.node_tree = group
    tree.links.new(normal_tex.outputs["Color"], relay.inputs[0])
    tree.links.new(relay.outputs[0], nm.inputs["Color"])
    tree.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    with _downscaled_export_images(4):
        resized = normal_tex.image
        assert resized != normal and tuple(resized.size) == (4, 4), (resized.name, tuple(resized.size), normal.name)
        vectors = np.array(resized.pixels[:]).reshape(-1, 4)[:, :3] * 2 - 1
        np.testing.assert_allclose(np.linalg.norm(vectors, axis=-1), 1, atol=0.007)
        np.testing.assert_allclose(vectors[:, (0, 2)], math.sqrt(0.5), atol=0.01)
    path = Path(tmp) / "resized.glb"
    doc = export_sectioned_glb(parts_json, str(path), max_tex_size=4)
    material = next(mat for mat in doc["materials"] if "normalTexture" in mat)
    texture = doc["textures"][material["normalTexture"]["index"]]
    embedded = doc["images"][texture["source"]]
    assert embedded["mimeType"] == "image/png"
    view = doc["bufferViews"][embedded["bufferView"]]
    raw = path.read_bytes()
    bin_offset = 28 + struct.unpack_from("<I", raw, 12)[0]
    start = bin_offset + view.get("byteOffset", 0)
    png = Path(tmp) / "exported-normal.png"
    png.write_bytes(raw[start : start + view["byteLength"]])
    exported = bpy.data.images.load(str(png), check_existing=False)
    exported.colorspace_settings.name = "Non-Color"
    assert tuple(exported.size) == (4, 4)
    actual = np.array(exported.pixels[:]).reshape(-1, 4)[:, :3] * 2 - 1
    np.testing.assert_allclose(actual, vectors, atol=0.008)
    assert normal_tex.image == normal and tuple(normal.size) == (8, 8) and normal.pixels[:] == original
    assert tex.image == image and tuple(image.size) == (128, 128)
    print(f"[test] embedded JPEG bytes at qualities 10 and 95: {jpeg_sizes}")


def _test_paper_export(fixture, tmp):
    _, parts = build_project(fixture, only_sections={"10_base"})
    parts["papers"] = {"kraft": {"base_color": [0.6, 0.3, 0.1]}, "linen": {"base_color": [0.8, 0.85, 0.9]}}
    parts["parts"]["10_base"].update(paper="kraft", paper_overrides={"strip": "linen"})
    kit = BlueprintKit(fixture, parts)
    kit.add_box("10_base", "box", (0, 0, 0), (2, 3, 4), "kraft", bevel=0)
    mesh = bpy.data.meshes.new("strip")
    mesh.from_pydata([(x, y, z) for y, z in ((0, 0), (1, 0), (1, 2)) for x in (0, 1)],
                     [], [(0, 1, 3), (0, 3, 2), (2, 3, 5, 4)])
    strip = bpy.data.objects.new("strip", mesh)
    kit.col("10_base").objects.link(strip)
    strip.scale = (2, 3, 4)
    parent = bpy.data.objects.new("construction_frame", None)
    kit.col("10_base").objects.link(parent)
    parent.scale = (2, 1, 1)
    strip.parent = parent
    _finish_paper_sections(kit, ["10_base"])
    path = Path(tmp) / "paper.glb"
    export_sectioned_glb(parts, path, only_sections={"10_base"})
    doc, blob = read_glb(path)
    assert not doc.get("images") and not doc.get("textures")
    materials = doc["materials"]
    assert {m["name"] for m in materials} == set(parts["papers"])
    for m in materials:
        colour = m["pbrMetallicRoughness"]["baseColorFactor"]
        assert np.allclose(colour[:3], parts["papers"][m["name"]]["base_color"])
    for inst in _collect_mesh_instances(doc):
        prim, = doc["meshes"][inst["mesh_idx"]]["primitives"]
        name = inst["name"]
        assert materials[prim["material"]]["name"] == ("linen" if name == "strip" else "kraft")
        attrs = prim["attributes"]
        pos = read_accessor(doc, blob, attrs["POSITION"]) @ inst["world_mat"][:3, :3].T
        uv = read_accessor(doc, blob, attrs["TEXCOORD_2"]).astype(float)
        if name == "strip":
            flat = np.column_stack((pos[:, 0], pos[:, 1] - pos[:, 2]))
            assert np.allclose(np.linalg.norm(uv[:, None] - uv, axis=2),
                               np.linalg.norm(flat[:, None] - flat, axis=2), atol=1e-6)
        if name == "box":
            indices = read_accessor(doc, blob, prim["indices"]).reshape(-1, 3)
            assert len(indices) == 12
            for i, j, k in indices:
                for a, b in ((i, j), (j, k), (k, i)):
                    assert np.isclose(np.linalg.norm(uv[b] - uv[a]), np.linalg.norm(pos[b] - pos[a]))
            assert len(np.unique(np.round(uv, 5), axis=0)) > 8

    broken = Path(tmp) / "invalid-sheet.glb"
    for invalid in ("distorted", "nonfinite", "missing"):
        doc, blob = read_glb(path)
        strip_node = next(n for n in doc["nodes"] if n["name"] == "strip")
        attrs = doc["meshes"][strip_node["mesh"]]["primitives"][0]["attributes"]
        if invalid == "missing":
            del attrs["TEXCOORD_2"]
        else:
            acc = doc["accessors"][attrs["TEXCOORD_2"]]
            view = doc["bufferViews"][acc["bufferView"]]
            for i in range(acc["count"]):
                offset = view.get("byteOffset", 0) + acc.get("byteOffset", 0) + i * view.get("byteStride", 8)
                struct.pack_into("<2f", blob, offset, 0, 0 if invalid == "distorted" else math.nan)
        write_glb_atomic(broken, doc, blob)
        try:
            _checked_export_doc(broken, parts)
        except ValueError as error:
            assert "strip primitive" in str(error), str(error)
        else:
            raise AssertionError(f"Export accepted {invalid} sheet coordinates")


def _test_panel_export(tmp):
    from check_panel_mesh import check_model

    project = Path(tmp) / "tent"
    shutil.copytree(Path(TOOLS_DIR) / "fixtures" / "tent", project)
    _, blueprint = build_project(project)
    obj = bpy.data.objects["10_cover__tent"]
    assert len(obj.data.vertices) == 7 and len(obj.data.polygons) == 7
    assert all(len(p.vertices) == 3 and not p.use_smooth for p in obj.data.polygons)
    assert total_findings(run_assembly_check(blueprint)) == 0
    glb = project / "tent.glb"
    doc = export_sectioned_glb(blueprint, glb)
    prim, = doc["meshes"][0]["primitives"]
    assert "TEXCOORD_2" in prim["attributes"]
    assert doc["materials"][prim["material"]]["name"] == "canvas"
    assert not check_model(blueprint, glb)

    wall = Path(tmp) / "wall"
    wall.mkdir()
    reflex = json.loads(json.dumps(blueprint))
    reflex["parts"]["10_cover"]["items"] = [{
        "id": "skirt", "kind": "panels",
        "vertices": {"a": [0, -0.3, 1.0], "b": [0, -0.16, 0.8], "c": [0, -0.1, 0.78], "d": [0, 0.03, 0.9], "e": [0, 0.3, 0.97]},
        "faces": [["a", "b", "c", "d", "e"]],
        "free_edges": [["a", "b"], ["b", "c"], ["c", "d"], ["d", "e"], ["e", "a"]],
    }]
    (wall / "parts.json").write_text(json.dumps(reflex))
    build_project(wall)
    export_sectioned_glb(reflex, wall / "wall.glb")
    assert not check_model(reflex, wall / "wall.glb"), "a reflex corner must not fold a triangle back over its face"

    blueprint["min_fold_deg"] = 100
    (project / "parts.json").write_text(json.dumps(blueprint))
    try:
        build_project(project)
    except ValueError as error:
        assert "(minimum 100°)" in str(error), error
    else:
        raise AssertionError("builder missed blueprint fold minimum")
    section = blueprint["parts"]["10_cover"]
    section["items"][0]["min_fold_deg"] = 0
    section.update(material="canvas")
    del section["paper"]
    blueprint["materials"] = blueprint.pop("papers")
    section["items"].append({"id": "pole"})
    (project / "parts.json").write_text(json.dumps(blueprint))
    (project / "parts").mkdir()
    (project / "parts" / "10_cover.py").write_text(
        'def build(ctx):\n    ctx.kit.add_box(ctx.part, "pole", (-.01,-.01,0), (.01,.01,1), "canvas", bevel=0)\n'
    )
    build_project(project)
    doc = export_sectioned_glb(blueprint, glb)
    assert {i["name"] for i in _collect_mesh_instances(doc)} == {"10_cover__tent", "pole"}
    assert bpy.data.objects["10_cover__tent"].data.materials[0].name == "canvas"
    assert not check_model(blueprint, glb)


def _test_panel_copies(tmp):
    from check_panel_mesh import check_model

    project = Path(tmp) / "pair"
    shutil.copytree(Path(TOOLS_DIR) / "fixtures" / "tent", project)
    filed = json.loads((project / "parts.json").read_text())
    section = filed["parts"]["10_cover"]
    filed["symmetry"] = {"back": {"normal": [0, 1, 0], "through": [0, 1.5, 0], "why": "made-up fact"}}
    filed["bounds"]["max"][1] = section["envelope"]["max"][1] = 4
    section["triangle_budget"] = 24
    section["items"].append(dict(id="tent_back", kind="panels", mirror="10_cover.tent", across="back", why="made-up fact"))
    (project / "parts.json").write_text(json.dumps(filed))
    _, blueprint = build_project(project)

    def facing(name, turn):
        obj = bpy.data.objects[name]
        return {tuple(round(x * sign, 4) for x, sign in zip(obj.matrix_world.to_3x3() @ p.normal, turn))
                for p in obj.data.polygons}

    assert len(bpy.data.objects["10_cover__tent_back"].data.polygons) == 7
    assert facing("10_cover__tent_back", (1, -1, 1)) == facing("10_cover__tent", (1, 1, 1)), "a mirrored copy faces out"
    assert max(v.co.y for v in bpy.data.objects["10_cover__tent_back"].data.vertices) == 4
    export_sectioned_glb(blueprint, project / "pair.glb")
    assert not check_model(blueprint, project / "pair.glb")


def run_self_test() -> int:
    fixture = os.path.join(TOOLS_DIR, "fixtures", "example")
    with tempfile.TemporaryDirectory() as tmp:
        out_glb = os.path.join(tmp, "example.glb")
        out_nav = os.path.join(tmp, "example.nav.json")
        out_kit = os.path.join(tmp, "kit")

        scene, parts_json = build_project(fixture)
        summary = run_assembly_check(parts_json)
        assert total_findings(summary) == 0, f"Fixture check failed: {summary}"

        # Measure nav BEFORE export so extras.walkable=true is written into the GLB
        nav_measured = measure_nav_data(parts_json)
        doc = export_sectioned_glb(parts_json, out_glb)
        assert all("TEXCOORD_2" not in p["attributes"] for m in doc["meshes"] for p in m["primitives"])
        nav_written = write_nav_json(nav_measured, out_nav, parts_path=os.path.join(fixture, "parts.json"), glb_path=out_glb)

        node_map = {n.get("name"): n for n in doc.get("nodes", [])}
        assert "10_base" in node_map and "20_arch" in node_map
        assert node_map["20_arch"].get("extras", {}).get("cutaway") is True
        assert "socket_keystone_emblem" in node_map and "socket_threshold_center" in node_map
        assert any(n.get("extras", {}).get("walkable") is True for n in doc.get("nodes", [])), "Expected walkable extra on floor mesh"

        assert nav_written["schema"] == "blueprint-nav/1"
        assert nav_written["coordinate_space"] == "gltf_yup"
        assert nav_written["layers"] and any(f == 1 for f in nav_written["layers"][0]["flags"])
        assert len(nav_written["sockets"]) == 2
        good_bytes = open(out_glb, "rb").read()

        # Run --export-kit on the exact same built scene (verifies non-mutating export hierarchy!)
        manifest = export_kit_sections(parts_json, out_kit, parts_path=os.path.join(fixture, "parts.json"))
        assert manifest["schema"] == "blueprint-kit/1"
        assert len(manifest["sections"]) == 2
        for sec in manifest["sections"]:
            assert os.path.isfile(os.path.join(out_kit, sec["file"]))
            t = sec["assembly_translation"]
            for k in range(3):
                assert abs((sec["bounds_local"]["min"][k] + t[k]) - sec["bounds_world"]["min"][k]) < 1e-3
                assert abs((sec["bounds_local"]["max"][k] + t[k]) - sec["bounds_world"]["max"][k]) < 1e-3

        # Test --only single section and plate-matched --camera parsing
        _, _ = build_project(fixture, only_sections={"10_base"})
        parsed_cam = parse_camera_spec("0,-5.5,1.6:0,0,1.4:50", fixture, parts_json)
        assert "plate_match" in parsed_cam and abs(parsed_cam["plate_match"]["lens"] - 50.0) < 1e-6
        assert abs(parsed_cam["plate_match"]["eye"].y - (-5.5)) < 1e-6

        _test_texture_exports(parts_json, tmp)
        _test_preview_backdrops(parts_json["bounds"])
        _test_paper_export(fixture, tmp)
        _test_panel_export(tmp)
        _test_panel_copies(tmp)

        # Atomic protection: a broken build must NOT overwrite an existing valid GLB
        bad_proj = os.path.join(tmp, "bad_proj")
        shutil.copytree(fixture, bad_proj)
        with open(os.path.join(bad_proj, "parts", "20_arch.py"), "w", encoding="utf-8") as f:
            f.write('def build(ctx):\n    ctx.kit.add_box(ctx.part, "floating_junk", (-0.2, -0.2, 3.2), (0.2, 0.2, 3.6), "arch_trim")\n')
        _, bad_parts = build_project(bad_proj)
        bad_summary = run_assembly_check(bad_parts)
        assert total_findings(bad_summary) > 0, "Expected broken build to fail check"
        assert open(out_glb, "rb").read() == good_bytes, "Existing GLB should remain untouched"

    print("[test] build_glb.py PASS (fixture build, cutaway+socket+walkable GLB, --export-nav, --export-kit reassembly, --only, paper strip and box, atomic failure guard)")
    return 0


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Build, BVH-check, preview, and export a blueprint-3d project in headless Blender.")
    ap.add_argument("project_dir", nargs="?", help="Directory containing parts.json and parts/*.py")
    ap.add_argument("--only", action="append", default=None, help="Build/check only the named section ID (repeatable)")
    ap.add_argument("--check", action="store_true", help="Check the BVH assembly and, for paper builds, the exported sheet coordinates")
    ap.add_argument("--fail-on-check", action="store_true", help="Backwards-compatible alias (already default when --check is set)")
    ap.add_argument("--no-fail", action="store_true", help="Report --check findings without aborting export or exiting non-zero")
    ap.add_argument("--export", default="", help="Output GLB path (relative to project_dir or absolute)")
    ap.add_argument("--export-nav", default="", help="Output walkable/collider/socket nav JSON path (glTF Y-up)")
    ap.add_argument("--export-lights", default="", help="Output lighting rig JSON path (`blueprint-lights-rig/1`, glTF Y-up)")
    ap.add_argument("--export-kit", default="", help="Output directory for per-section modular GLBs + kit_manifest.json")
    ap.add_argument("--no-embed-images", action="store_true", help="Alias for --image-format NONE (for shared external trim sheets)")
    ap.add_argument("--image-format", choices=("AUTO", "JPEG", "NONE"), default="AUTO", help="glTF embedded image format (default AUTO: lossless PNG normals/ORM, JPEG albedo)")
    ap.add_argument("--jpeg-quality", type=int, default=90, help="JPEG quality (1-100) for glTF embedded albedo images")
    ap.add_argument("--max-tex-size", type=int, default=0, help="Optional max embedded texture edge in pixels (0 = unchanged)")
    ap.add_argument("--clay", default="", help="Output directory for neutral clay construction renders")
    ap.add_argument("--preview", default="", help="Output directory for neutral-lit textured renders")
    ap.add_argument("--preview-bg", default="dark", help="Preview backdrop: 'dark', 'light', '#RRGGBB', or 'r,g,b'")
    ap.add_argument("--camera", default="", help="Plate-matched camera JSON path/object or 'ex,ey,ez:tx,ty,tz[:lens]' for --clay/--preview")
    ap.add_argument("--cutaway-preview", default="", help="Optional section ID to hide in an extra cutaway render")
    ap.add_argument("--save", default="", help="Optional .blend output path for inspection")
    ap.add_argument("--test", action="store_true", help="Run Blender self-test suite against fixtures/example")
    args = ap.parse_args(argv)

    if args.test:
        sys.exit(run_self_test())
    if not args.project_dir:
        ap.error("provide project_dir (or --test)")

    only = set(args.only) if args.only else None
    scene, parts_json = build_project(args.project_dir, only_sections=only)
    project_dir = os.path.abspath(args.project_dir)
    parts_path = os.path.join(project_dir, "parts.json")

    if args.check or args.fail_on_check:
        check_summary = run_assembly_check(parts_json, only_sections=only)
        fails = total_findings(check_summary)
        if fails > 0 and not args.no_fail:
            sys.exit(f"Assembly check failed with {fails} total finding(s) — export aborted to protect existing GLB")

        if "papers" in parts_json and not (args.export or args.export_kit):
            with tempfile.TemporaryDirectory() as tmp:
                export_sectioned_glb(parts_json, os.path.join(tmp, "check.glb"), only_sections=only)

    nav_measured = None
    if args.export_nav:
        nav_measured = measure_nav_data(parts_json, only_sections=only)

    if args.save:
        save_path = args.save if os.path.isabs(args.save) else os.path.join(project_dir, args.save)
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=save_path)
        print(f"[save] {save_path}")

    exp_path = ""
    img_fmt = "NONE" if args.no_embed_images else args.image_format
    if args.export:
        exp_path = args.export if os.path.isabs(args.export) else os.path.join(project_dir, args.export)
        export_sectioned_glb(parts_json, exp_path, only_sections=only, image_format=img_fmt, jpeg_quality=args.jpeg_quality, max_tex_size=args.max_tex_size)

    if args.export_nav and nav_measured is not None:
        nav_path = args.export_nav if os.path.isabs(args.export_nav) else os.path.join(project_dir, args.export_nav)
        write_nav_json(nav_measured, nav_path, parts_path=parts_path, glb_path=exp_path or None)

    if args.export_lights:
        lights_path = args.export_lights if os.path.isabs(args.export_lights) else os.path.join(project_dir, args.export_lights)
        lights_doc = build_lights_rig(parts_json)
        write_lights_json(lights_doc, lights_path, parts_path=parts_path, glb_path=exp_path or None)

    if args.export_kit:
        kit_dir = args.export_kit if os.path.isabs(args.export_kit) else os.path.join(project_dir, args.export_kit)
        export_kit_sections(parts_json, kit_dir, only_sections=only, image_format=img_fmt, parts_path=parts_path, jpeg_quality=args.jpeg_quality, max_tex_size=args.max_tex_size)

    camera_views = parse_camera_spec(args.camera, project_dir, parts_json) if (args.clay or args.preview) else {}

    if args.clay:
        clay_dir = args.clay if os.path.isabs(args.clay) else os.path.join(project_dir, args.clay)
        render_previews(scene, parts_json["bounds"], clay_dir, clay=True, hide_section=args.cutaway_preview or None, camera_views=camera_views or None, preview_bg=args.preview_bg, key=parts_json.get("preview_key"))

    if args.preview:
        prev_dir = args.preview if os.path.isabs(args.preview) else os.path.join(project_dir, args.preview)
        render_previews(scene, parts_json["bounds"], prev_dir, clay=False, hide_section=args.cutaway_preview or None, camera_views=camera_views or None, preview_bg=args.preview_bg, key=parts_json.get("preview_key"))


if __name__ == "__main__":
    main()
