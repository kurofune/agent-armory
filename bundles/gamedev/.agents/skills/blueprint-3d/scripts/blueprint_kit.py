# tool-scope: stage=3 route=blueprint-3d
"""Game-neutral headless Blender geometry kit for blueprint-3d section builders.

Supports orthogonal, curved, radial, and double-curved assemblies:
  - Beveled boxes, tapered blocks, arbitrary 2D profile extrusions, sloped slabs
  - Radial voussoir arches (round or pointed), transverse vault ribs, fluted/smooth columns
  - Circular masonry rings with polar/arc trim UVs and slabs with circular cutouts
  - Double-curved lofted quad meshes with clean parametric (u, v) UVs
  - Tapered circular or elliptical tubes swept along 3D polylines
  - Lathed revolution solids and non-destructive registration for modifier-built meshes
  - Automatic Sobel tangent-space Normal & Roughness derivation and shared trim-sheet PBR

Self-test:
  blender -b --factory-startup --python-exit-code 1 -P blueprint_kit.py -- --test
"""
import argparse
import hashlib
import json
import math
import os
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

TRIM_FILENAMES = {
    "albedo": "trim_albedo.jpg",
    "normal": "trim_normal.png",
    "orm": "trim_orm.png",
    "roughness": "trim_roughness.png",
    "metallic": "trim_metallic.png",
}


def _stable_jitter(x, y, z, amp):
    """Deterministic micro-displacement so weathered geometry breaks CAD uniformity."""
    if amp <= 0.0:
        return (0.0, 0.0, 0.0)
    h = hashlib.md5(f"{x:.3f},{y:.3f},{z:.3f}".encode()).digest()
    dx = ((h[0] / 255.0) * 2.0 - 1.0) * amp
    dy = ((h[1] / 255.0) * 2.0 - 1.0) * amp
    dz = ((h[2] / 255.0) * 2.0 - 1.0) * amp
    return (dx, dy, dz)


class BlueprintKit:
    def __init__(self, project_dir, parts_json):
        self.project_dir = os.path.abspath(project_dir)
        self.P = parts_json
        self._mats = {}
        self._cols = {}
        self._derived_maps = {}
        self._trim_cfg = None
        self._trim_dir = None
        shading_cfg = parts_json.get("shading") or {}
        self._weighted_normals_default = bool(shading_cfg.get("weighted_normals", False))

        trim_spec = parts_json.get("trim_sheet")
        if isinstance(trim_spec, dict) and trim_spec.get("trim_json"):
            tj = trim_spec["trim_json"]
            tp = tj if os.path.isabs(tj) else os.path.normpath(os.path.join(self.project_dir, tj))
            if not os.path.isfile(tp):
                raise FileNotFoundError(f"trim_sheet.trim_json not found: {tp}")
            with open(tp, encoding="utf-8") as f:
                self._trim_cfg = json.load(f)
            self._trim_dir = os.path.dirname(tp)

    def new_scene(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        sc = bpy.context.scene
        sc.unit_settings.system = "METRIC"
        sc.unit_settings.scale_length = 1.0
        return sc

    def ensure_root(self):
        name = self.P.get("root", "ROOT")
        ob = bpy.data.objects.get(name)
        if ob is None:
            ob = bpy.data.objects.new(name, None)
            bpy.context.scene.collection.objects.link(ob)
        return ob

    def col(self, name):
        if name in self._cols:
            return self._cols[name]
        c = bpy.data.collections.get(name)
        if c is None:
            c = bpy.data.collections.new(name)
            bpy.context.scene.collection.children.link(c)
        self._cols[name] = c
        return c

    def _derive_normal_roughness(self, src_img, normal_strength=2.2, base_rough=0.82):
        """Derive deterministic Sobel tangent-space Normal + Roughness maps from an albedo image."""
        key = (src_img.name, round(normal_strength, 2), round(base_rough, 2))
        if key in self._derived_maps:
            return self._derived_maps[key]

        w, h = src_img.size[0], src_img.size[1]
        px = np.empty(w * h * 4, dtype=np.float32)
        src_img.pixels.foreach_get(px)
        arr = px.reshape((h, w, 4))
        lum = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]

        step = max(1, max(w, h) // 512)
        if step > 1:
            lum = lum[::step, ::step]
        sh, sw = lum.shape

        gx = np.roll(lum, -1, axis=1) - np.roll(lum, 1, axis=1)
        gy = np.roll(lum, -1, axis=0) - np.roll(lum, 1, axis=0)
        nx = -gx * normal_strength
        ny = -gy * normal_strength
        nz = np.ones_like(nx)
        inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-8)

        n_rgba = np.ones((sh, sw, 4), dtype=np.float32)
        n_rgba[:, :, 0] = (nx * inv_len) * 0.5 + 0.5
        n_rgba[:, :, 1] = (ny * inv_len) * 0.5 + 0.5
        n_rgba[:, :, 2] = (nz * inv_len) * 0.5 + 0.5
        n_img = bpy.data.images.new(f"{src_img.name}_nrm_{sw}", sw, sh, alpha=False)
        n_img.colorspace_settings.name = "Non-Color"
        n_img.pixels.foreach_set(n_rgba.ravel())
        n_img.pack()

        r_val = np.clip(base_rough + (0.45 - lum) * 0.36, 0.35, 0.98)
        r_rgba = np.ones((sh, sw, 4), dtype=np.float32)
        r_rgba[:, :, 0] = r_val
        r_rgba[:, :, 1] = r_val
        r_rgba[:, :, 2] = r_val
        r_img = bpy.data.images.new(f"{src_img.name}_rgh_{sw}", sw, sh, alpha=False)
        r_img.colorspace_settings.name = "Non-Color"
        r_img.pixels.foreach_set(r_rgba.ravel())
        r_img.pack()

        self._derived_maps[key] = (n_img, r_img)
        return n_img, r_img

    def trim_mat(self):
        """Return the single shared PBR material for the project's baked trim sheet."""
        if "trim_sheet" in self._mats:
            return self._mats["trim_sheet"]
        if not self._trim_dir:
            raise RuntimeError("trim_mat() requested without trim_sheet.trim_json declared in parts.json")
        m = bpy.data.materials.new("trim_sheet")
        m.use_nodes = True
        nt = m.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

        alb_p = os.path.join(self._trim_dir, TRIM_FILENAMES["albedo"])
        nrm_p = os.path.join(self._trim_dir, TRIM_FILENAMES["normal"])
        orm_p = os.path.join(self._trim_dir, TRIM_FILENAMES["orm"])
        rgh_p = os.path.join(self._trim_dir, TRIM_FILENAMES["roughness"])
        met_p = os.path.join(self._trim_dir, TRIM_FILENAMES["metallic"])

        if not os.path.isfile(alb_p):
            raise FileNotFoundError(f"Trim albedo map missing: {alb_p}")
        im = bpy.data.images.load(alb_p, check_existing=True)
        im.colorspace_settings.name = "sRGB"
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = im
        nt.links.new(t.outputs["Color"], bsdf.inputs["Base Color"])

        if os.path.isfile(nrm_p):
            im = bpy.data.images.load(nrm_p, check_existing=True)
            im.colorspace_settings.name = "Non-Color"
            t = nt.nodes.new("ShaderNodeTexImage")
            t.image = im
            nm = nt.nodes.new("ShaderNodeNormalMap")
            nm.inputs["Strength"].default_value = 1.15
            nt.links.new(t.outputs["Color"], nm.inputs["Color"])
            nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])

        if os.path.isfile(orm_p):
            im = bpy.data.images.load(orm_p, check_existing=True)
            im.colorspace_settings.name = "Non-Color"
            t = nt.nodes.new("ShaderNodeTexImage")
            t.image = im
            sep = nt.nodes.new("ShaderNodeSeparateColor")
            nt.links.new(t.outputs["Color"], sep.inputs["Color"])
            nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
            nt.links.new(sep.outputs["Blue"], bsdf.inputs["Metallic"])
        else:
            if os.path.isfile(rgh_p):
                im = bpy.data.images.load(rgh_p, check_existing=True)
                im.colorspace_settings.name = "Non-Color"
                t = nt.nodes.new("ShaderNodeTexImage")
                t.image = im
                nt.links.new(t.outputs["Color"], bsdf.inputs["Roughness"])
            if os.path.isfile(met_p):
                im = bpy.data.images.load(met_p, check_existing=True)
                im.colorspace_settings.name = "Non-Color"
                t = nt.nodes.new("ShaderNodeTexImage")
                t.image = im
                nt.links.new(t.outputs["Color"], bsdf.inputs["Metallic"])

        self._mats["trim_sheet"] = m
        return m

    def _require_trim_band(self, band_name):
        if not self._trim_cfg:
            raise RuntimeError(f"Trim band '{band_name}' requested without trim_sheet configured in parts.json")
        bands = self._trim_cfg.get("bands") or {}
        if band_name not in bands:
            raise KeyError(f"Unknown trim band '{band_name}' (available: {sorted(bands.keys())})")
        band = bands[band_name]
        pad = float(self._trim_cfg.get("padding_v", 0.008))
        va = float(band["v"][0]) + pad
        vb = float(band["v"][1]) - pad
        u_scale = 1.0 / float(self._trim_cfg.get("world_width_m", 2.0))
        return va, vb, u_scale

    def apply_trim_uv(self, mesh, band_name, repeat_u_per_m=None):
        """Map a mesh onto one named horizontal strip in trim.json with world-meter U tiling."""
        va, vb, default_u_scale = self._require_trim_band(band_name)
        u_scale = repeat_u_per_m if repeat_u_per_m is not None else default_u_scale

        bm = bmesh.new()
        bm.from_mesh(mesh)
        if not bm.verts:
            bm.free()
            return
        xs = [v.co.x for v in bm.verts]
        ys = [v.co.y for v in bm.verts]
        zs = [v.co.z for v in bm.verts]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        z0, z1 = min(zs), max(zs)
        dx, dy, dz = max(x1 - x0, 1e-5), max(y1 - y0, 1e-5), max(z1 - z0, 1e-5)

        uv_layer = bm.loops.layers.uv.verify()
        for face in bm.faces:
            n = face.normal
            ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
            for loop in face.loops:
                co = loop.vert.co
                if az >= ax and az >= ay:
                    if dx >= dy:
                        u, tv = co.x * u_scale, (co.y - y0) / dy
                    else:
                        u, tv = co.y * u_scale, (co.x - x0) / dx
                elif ax >= ay:
                    u, tv = co.y * u_scale, (co.z - z0) / dz
                else:
                    u, tv = co.x * u_scale, (co.z - z0) / dz
                loop[uv_layer].uv = (u, va + max(0.0, min(1.0, tv)) * (vb - va))
        bm.to_mesh(mesh)
        bm.free()

    def apply_polar_trim_uv(self, mesh, center_xy, r_inner, r_outer, z_bottom, z_top, band_name, repeat_u_per_m=None):
        """Map a circular/radial ring mesh tangentially along a trim strip (U = arc length, V = radial or vertical)."""
        va, vb, default_u_scale = self._require_trim_band(band_name)
        u_scale = repeat_u_per_m if repeat_u_per_m is not None else default_u_scale
        cx, cy = center_xy
        r_mid = 0.5 * (r_inner + r_outer)
        dr = max(r_outer - r_inner, 1e-5)
        dz = max(z_top - z_bottom, 1e-5)

        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv_layer = bm.loops.layers.uv.verify()
        for face in bm.faces:
            fc = face.calc_center_median()
            a_ref = math.atan2(fc.y - cy, fc.x - cx)
            is_horiz = abs(face.normal.z) >= 0.55
            for loop in face.loops:
                co = loop.vert.co
                ang = math.atan2(co.y - cy, co.x - cx)
                da = ang - a_ref
                while da > math.pi:
                    da -= math.tau
                while da < -math.pi:
                    da += math.tau
                u = (a_ref + da) * r_mid * u_scale
                if is_horiz:
                    r = math.hypot(co.x - cx, co.y - cy)
                    tv = (r - r_inner) / dr
                else:
                    tv = (co.z - z_bottom) / dz
                loop[uv_layer].uv = (u, va + max(0.0, min(1.0, tv)) * (vb - va))
        bm.to_mesh(mesh)
        bm.free()

    def mat(self, name):
        if name in self._mats:
            return self._mats[name]
        materials_cfg = self.P.get("materials") or {}
        papers = self.P.get("papers") or {}
        if name in papers:
            spec = {"base_color": papers[name]["base_color"], "roughness": 0.9, "metallic": 0.0}
        elif name in materials_cfg:
            spec = materials_cfg[name] or {}
        else:
            raise KeyError(f"Unknown material '{name}' (declared: {sorted(materials_cfg.keys() | papers.keys())})")
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        nt = m.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

        tint = spec.get("base_color", [0.62, 0.62, 0.62])
        rough = float(spec.get("roughness", 0.80))
        metal = float(spec.get("metallic", 0.02))
        nrm_strength = float(spec.get("normal_strength", 0.0))
        bsdf.inputs["Roughness"].default_value = rough
        bsdf.inputs["Metallic"].default_value = metal

        tex_rel = spec.get("albedo_image")
        if tex_rel:
            tex_path = tex_rel if os.path.isabs(tex_rel) else os.path.normpath(os.path.join(self.project_dir, tex_rel))
            if not os.path.isfile(tex_path):
                raise FileNotFoundError(f"Material '{name}' albedo_image not found: {tex_path}")
            img = bpy.data.images.load(tex_path, check_existing=True)
            img.colorspace_settings.name = "sRGB"
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = img
            if tint != [1.0, 1.0, 1.0]:
                mix = nt.nodes.new("ShaderNodeMix")
                mix.data_type = "RGBA"
                mix.blend_type = "MULTIPLY"
                mix.inputs["Factor"].default_value = 1.0
                mix.inputs[7].default_value = (tint[0], tint[1], tint[2], 1.0)
                nt.links.new(tex.outputs["Color"], mix.inputs[6])
                nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
            else:
                nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])

            if nrm_strength > 0.0:
                n_img, r_img = self._derive_normal_roughness(
                    img, normal_strength=nrm_strength * 2.6, base_rough=rough
                )
                ntex = nt.nodes.new("ShaderNodeTexImage")
                ntex.image = n_img
                nmap = nt.nodes.new("ShaderNodeNormalMap")
                nmap.inputs["Strength"].default_value = min(1.5, nrm_strength)
                nt.links.new(ntex.outputs["Color"], nmap.inputs["Color"])
                nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

                rtex = nt.nodes.new("ShaderNodeTexImage")
                rtex.image = r_img
                nt.links.new(rtex.outputs["Color"], bsdf.inputs["Roughness"])
        else:
            bsdf.inputs["Base Color"].default_value = (tint[0], tint[1], tint[2], 1.0)

        self._mats[name] = m
        return m

    def apply_world_box_uv(self, mesh, scale=0.5, uv_offset=(0.0, 0.0)):
        """Project tri-planar box UVs in world metres."""
        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv_layer = bm.loops.layers.uv.verify()
        ox, oy = uv_offset
        for face in bm.faces:
            n = face.normal
            ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
            for loop in face.loops:
                co = loop.vert.co
                if az >= ax and az >= ay:
                    u, v = co.x * scale + ox, co.y * scale + oy
                elif ax >= ay and ax >= az:
                    u, v = co.y * scale + ox, co.z * scale + oy
                else:
                    u, v = co.x * scale + ox, co.z * scale + oy
                loop[uv_layer].uv = (u, v)
        bm.to_mesh(mesh)
        bm.free()

    def apply_planar_panel_uv(self, mesh, axis="Y", bounds_u=(0.0, 1.0), bounds_v=(0.0, 1.0), uv_rect=(0.0, 0.0, 1.0, 1.0)):
        """Map a panel face onto a normalized UV rectangle (e.g. a mural, sign, or banner bay)."""
        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv_layer = bm.loops.layers.uv.verify()
        u0, u1 = bounds_u
        v0, v1 = bounds_v
        ru0, rv0, ru1, rv1 = uv_rect
        du = max(u1 - u0, 1e-6)
        dv = max(v1 - v0, 1e-6)
        for face in bm.faces:
            for loop in face.loops:
                co = loop.vert.co
                if axis == "Y":
                    tu, tv = (co.x - u0) / du, (co.z - v0) / dv
                elif axis == "X":
                    tu, tv = (co.y - u0) / du, (co.z - v0) / dv
                else:
                    tu, tv = (co.x - u0) / du, (co.y - v0) / dv
                tu = max(0.0, min(1.0, tu))
                tv = max(0.0, min(1.0, tv))
                loop[uv_layer].uv = (ru0 + tu * (ru1 - ru0), rv0 + tv * (rv1 - rv0))
        bm.to_mesh(mesh)
        bm.free()

    def apply_weighted_normals(self, ob, sharp_angle_deg=60.0):
        """Attach a live face-area WeightedNormal modifier preserving flat faces and bevel strength."""
        if ob.type != "MESH" or ob.data is None:
            return ob
        me = ob.data
        if getattr(me, "has_custom_normals", False):
            return ob
        for poly in me.polygons:
            poly.use_smooth = True
        if hasattr(me, "set_sharp_from_angle") and sharp_angle_deg > 0.0:
            me.set_sharp_from_angle(angle=math.radians(sharp_angle_deg))
        mod = ob.modifiers.get("WeightedNormal") or ob.modifiers.new("WeightedNormal", "WEIGHTED_NORMAL")
        mod.mode = "FACE_AREA"
        mod.weight = 50
        mod.keep_sharp = True
        mod.use_face_influence = True
        return ob

    def _finish_mesh(self, name, bm, col_name, mat_name, uv_scale=0.5, uv_offset=(0.0, 0.0), smooth_angle_deg=0.0, trim_band=None, preserve_uvs=False, weighted_normals=False):
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        if trim_band:
            self.apply_trim_uv(me, trim_band)
        elif not preserve_uvs or len(me.uv_layers) == 0:
            self.apply_world_box_uv(me, scale=uv_scale, uv_offset=uv_offset)
        if "papers" not in self.P:
            me.materials.append(self.trim_mat() if trim_band else self.mat(mat_name))
        if smooth_angle_deg > 0:
            for poly in me.polygons:
                poly.use_smooth = True
            if hasattr(me, "set_sharp_from_angle"):
                me.set_sharp_from_angle(angle=math.radians(smooth_angle_deg))
        ob = bpy.data.objects.new(name, me)
        self.col(col_name).objects.link(ob)
        if weighted_normals:
            self.apply_weighted_normals(ob)
        return ob

    def add_box(self, col_name, name, lo, hi, mat_name, bevel=0.015, uv_scale=0.5, uv_offset=(0.0, 0.0), jitter=0.0, trim_band=None, weighted_normals=None):
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        sx, sy, sz = x1 - x0, y1 - y0, z1 - z0
        cx, cy, cz = 0.5 * (x0 + x1), 0.5 * (y0 + y1), 0.5 * (z0 + z1)
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts:
            p = Vector((v.co.x * sx + cx, v.co.y * sy + cy, v.co.z * sz + cz))
            if jitter > 0.0:
                jx, jy, jz = _stable_jitter(p.x, p.y, p.z, jitter)
                p.x += jx
                p.y += jy
                p.z += jz
            v.co = p
        beveled = False
        if bevel > 0.0:
            b = min(bevel, min(abs(sx), abs(sy), abs(sz)) * 0.28)
            if b > 1e-4:
                bmesh.ops.bevel(
                    bm,
                    geom=list(bm.edges),
                    offset=b,
                    segments=1,
                    affect="EDGES",
                    clamp_overlap=True,
                    face_strength_mode="AFFECTED",
                )
                beveled = True
        use_wn = beveled and (self._weighted_normals_default if weighted_normals is None else bool(weighted_normals))
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale, uv_offset=uv_offset, trim_band=trim_band, weighted_normals=use_wn)

    def add_tapered_block(self, col_name, name, lo, hi, mat_name, inset_x_top=0.0, inset_y_top=0.0, bevel=0.015, uv_scale=0.5, trim_band=None, weighted_normals=None):
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        bm = bmesh.new()
        v0 = bm.verts.new((x0, y0, z0))
        v1 = bm.verts.new((x1, y0, z0))
        v2 = bm.verts.new((x1, y1, z0))
        v3 = bm.verts.new((x0, y1, z0))
        v4 = bm.verts.new((x0 + inset_x_top, y0 + inset_y_top, z1))
        v5 = bm.verts.new((x1 - inset_x_top, y0 + inset_y_top, z1))
        v6 = bm.verts.new((x1 - inset_x_top, y1 - inset_y_top, z1))
        v7 = bm.verts.new((x0 + inset_x_top, y1 - inset_y_top, z1))
        bm.faces.new((v0, v3, v2, v1))
        bm.faces.new((v4, v5, v6, v7))
        bm.faces.new((v0, v1, v5, v4))
        bm.faces.new((v1, v2, v6, v5))
        bm.faces.new((v2, v3, v7, v6))
        bm.faces.new((v3, v0, v4, v7))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        beveled = False
        if bevel > 0.0:
            b = min(bevel, min(abs(x1 - x0), abs(y1 - y0), abs(z1 - z0)) * 0.28)
            if b > 1e-4:
                bmesh.ops.bevel(
                    bm,
                    geom=list(bm.edges),
                    offset=b,
                    segments=1,
                    affect="EDGES",
                    clamp_overlap=True,
                    face_strength_mode="AFFECTED",
                )
                beveled = True
        use_wn = beveled and (self._weighted_normals_default if weighted_normals is None else bool(weighted_normals))
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale, trim_band=trim_band, weighted_normals=use_wn)

    def add_prism_extrude(self, col_name, name, profile_2d, span_min, span_max, axis, mat_name, bevel=0.014, uv_scale=0.5, smooth_angle_deg=0.0, trim_band=None, weighted_normals=None):
        """Extrude any convex/concave 2D polygon profile along axis X, Y, or Z."""
        bm = bmesh.new()
        ring0, ring1 = [], []
        for u, v in profile_2d:
            if axis == "Y":
                p0, p1 = (u, span_min, v), (u, span_max, v)
            elif axis == "X":
                p0, p1 = (span_min, u, v), (span_max, u, v)
            else:
                p0, p1 = (u, v, span_min), (u, v, span_max)
            ring0.append(bm.verts.new(p0))
            ring1.append(bm.verts.new(p1))
        n = len(profile_2d)
        bm.faces.new(list(reversed(ring0)))
        bm.faces.new(ring1)
        for i in range(n):
            j = (i + 1) % n
            bm.faces.new((ring0[i], ring0[j], ring1[j], ring1[i]))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        beveled = False
        if bevel > 0.0:
            min_edge = min(
                (math.hypot(profile_2d[(i + 1) % n][0] - profile_2d[i][0], profile_2d[(i + 1) % n][1] - profile_2d[i][1]) for i in range(n)),
                default=bevel,
            )
            b = min(bevel, abs(span_max - span_min) * 0.28, min_edge * 0.28)
            if b > 1e-4:
                bmesh.ops.bevel(
                    bm,
                    geom=list(bm.edges),
                    offset=b,
                    segments=1,
                    affect="EDGES",
                    clamp_overlap=True,
                    face_strength_mode="AFFECTED",
                )
                beveled = True
        use_wn = beveled and (self._weighted_normals_default if weighted_normals is None else bool(weighted_normals))
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale, smooth_angle_deg=smooth_angle_deg, trim_band=trim_band, weighted_normals=use_wn)

    def add_arch_voussoirs(
        self, col_name, prefix, center_u, spring_z, inner_radius, arch_thick, span_min, span_max,
        axis, mat_name, voussoirs=9, pointed=0.0, keystone_proud=0.03, bevel=0.014, uv_scale=0.45, trim_band=None,
    ):
        """Build a radial voussoir arch (semicircular when pointed=0, pointed when pointed>0)."""
        created = []
        mid_idx = voussoirs // 2

        def arc_pt(angle, r):
            c, s = math.cos(angle), math.sin(angle)
            u = center_u + c * r
            z = spring_z + s * r + pointed * r * (1.0 - abs(c))
            return (u, z)

        for i in range(voussoirs):
            a0 = math.pi * (1.0 - i / voussoirs)
            a1 = math.pi * (1.0 - (i + 1) / voussoirs)
            r_out = inner_radius + arch_thick + (keystone_proud if i == mid_idx else 0.0)
            s_lo = span_min - (keystone_proud * 0.5 if i == mid_idx else 0.0)
            s_hi = span_max + (keystone_proud * 0.5 if i == mid_idx else 0.0)
            prof = [arc_pt(a0, inner_radius), arc_pt(a1, inner_radius), arc_pt(a1, r_out), arc_pt(a0, r_out)]
            ob = self.add_prism_extrude(
                col_name, f"{prefix}_v{i}", prof, s_lo, s_hi, axis, mat_name, bevel=bevel, uv_scale=uv_scale, trim_band=trim_band
            )
            created.append(ob)
        return created

    def add_corbel_vault_rib(
        self, col_name, prefix, x_center, y_min, y_max, z_spring, z_crown, half_span, rib_depth,
        mat_name, steps=7, pointed=0.22, bevel=0.016, uv_scale=0.44, trim_band=None,
    ):
        """Build a pointed/corbelled transverse vault rib spanning [-half_span, +half_span] in X."""
        created = []
        rise = z_crown - z_spring
        r_x_out = half_span + rib_depth * 0.45
        for i in range(steps):
            a0 = math.pi * (1.0 - i / steps)
            a1 = math.pi * (1.0 - (i + 1) / steps)

            def intrados(ang):
                c, s = math.cos(ang), math.sin(ang)
                return x_center + c * half_span, z_spring + rise * (s * (1.0 - pointed) + (1.0 - abs(c)) * pointed)

            def extrados(ang):
                c, s = math.cos(ang), math.sin(ang)
                return (
                    x_center + c * r_x_out,
                    min(z_crown + rib_depth, z_spring + (rise + rib_depth) * (s * (1.0 - pointed) + (1.0 - abs(c)) * pointed)),
                )

            prof = [intrados(a0), intrados(a1), extrados(a1), extrados(a0)]
            ob = self.add_prism_extrude(
                col_name, f"{prefix}_seg{i}", prof, y_min, y_max, "Y", mat_name, bevel=bevel, uv_scale=uv_scale, trim_band=trim_band
            )
            created.append(ob)
        return created

    def add_fluted_column(
        self, col_name, prefix, center_xy, z_bottom, z_top, radius_bottom, radius_top,
        mat_shaft, mat_trim, flutes=12, drums=4, plinth_trim_band=None, cap_trim_band=None,
    ):
        """Build a multi-drum tapered column (flutes=0 gives a smooth classical column)."""
        cx, cy = center_xy
        h = z_top - z_bottom
        plinth_h = min(0.48, h * 0.08)
        torus_h = min(0.24, h * 0.04)
        cap_h = min(0.72, h * 0.12)
        shaft_z0 = z_bottom + plinth_h + torus_h
        shaft_z1 = z_top - cap_h

        pb = radius_bottom * 1.32
        self.add_box(col_name, f"{prefix}_plinth", (cx - pb, cy - pb, z_bottom), (cx + pb, cy + pb, z_bottom + plinth_h), mat_trim, bevel=0.022, trim_band=plinth_trim_band)
        self.add_lathe(
            col_name, f"{prefix}_torus", (cx, cy),
            [
                (radius_bottom * 1.18, z_bottom + plinth_h),
                (radius_bottom * 1.24, z_bottom + plinth_h + torus_h * 0.45),
                (radius_bottom * 1.12, z_bottom + plinth_h + torus_h * 0.85),
                (radius_bottom * 1.02, shaft_z0),
            ],
            mat_trim, segments=16,
        )

        drum_h = (shaft_z1 - shaft_z0) / drums
        pts = max(16, flutes * 2) if flutes > 0 else 20
        for d in range(drums):
            dz0, dz1 = shaft_z0 + d * drum_h, shaft_z0 + (d + 1) * drum_h
            t0, t1 = d / drums, (d + 1) / drums
            r0 = radius_bottom + (radius_top - radius_bottom) * t0 + math.sin(t0 * math.pi) * (radius_bottom * 0.04)
            r1 = radius_bottom + (radius_top - radius_bottom) * t1 + math.sin(t1 * math.pi) * (radius_bottom * 0.04)
            bm = bmesh.new()
            ring_b, ring_t = [], []
            for k in range(pts):
                ang = (math.tau * k) / pts
                flute_mul = (1.0 if k % 2 == 0 else 0.91) if flutes > 0 else 1.0
                ring_b.append(bm.verts.new((cx + math.cos(ang) * r0 * flute_mul, cy + math.sin(ang) * r0 * flute_mul, dz0)))
                ring_t.append(bm.verts.new((cx + math.cos(ang) * r1 * flute_mul, cy + math.sin(ang) * r1 * flute_mul, dz1)))
            for k in range(pts):
                kn = (k + 1) % pts
                bm.faces.new((ring_b[k], ring_b[kn], ring_t[kn], ring_t[k]))
            bm.faces.new(list(reversed(ring_b)))
            bm.faces.new(ring_t)
            self._finish_mesh(f"{prefix}_drum_{d}", bm, col_name, mat_shaft, uv_scale=0.48, smooth_angle_deg=45.0)

        abacus_h = cap_h * 0.36
        self.add_lathe(
            col_name, f"{prefix}_bell_cap", (cx, cy),
            [
                (radius_top * 0.98, shaft_z1),
                (radius_top * 1.12, shaft_z1 + cap_h * 0.16),
                (radius_top * 1.04, shaft_z1 + cap_h * 0.24),
                (radius_top * 1.38, z_top - abacus_h),
            ],
            mat_trim, segments=16,
        )
        ab = radius_top * 1.44
        self.add_box(col_name, f"{prefix}_abacus", (cx - ab, cy - ab, z_top - abacus_h), (cx + ab, cy + ab, z_top), mat_trim, bevel=0.020, trim_band=cap_trim_band)

    def add_ring_masonry(
        self, col_name, prefix, center_xy, r_inner, r_outer, z_bottom, z_top,
        mat_name, segments=16, bevel=0.014, uv_scale=0.46, trim_band=None,
    ):
        """Build a circular/polygonal ring of beveled radial blocks with polar/arc trim UVs."""
        cx, cy = center_xy
        created = []
        for i in range(segments):
            a0 = (math.tau * i) / segments
            a1 = (math.tau * (i + 1)) / segments
            prof = [
                (cx + math.cos(a0) * r_inner, cy + math.sin(a0) * r_inner),
                (cx + math.cos(a0) * r_outer, cy + math.sin(a0) * r_outer),
                (cx + math.cos(a1) * r_outer, cy + math.sin(a1) * r_outer),
                (cx + math.cos(a1) * r_inner, cy + math.sin(a1) * r_inner),
            ]
            ob = self.add_prism_extrude(
                col_name, f"{prefix}_seg{i}", prof, z_bottom, z_top, "Z", mat_name, bevel=bevel, uv_scale=uv_scale, trim_band=trim_band
            )
            if trim_band:
                self.apply_polar_trim_uv(ob.data, center_xy, r_inner, r_outer, z_bottom, z_top, trim_band)
            created.append(ob)
        return created

    def add_slab_with_circular_hole(self, col_name, name, x0, x1, y0, y1, z0, z1, hole_xy, hole_radius, mat_name, segments=16, uv_scale=0.34):
        """Build one seamless rectangular slab with a clean circular cutout, explicitly preserving all 4 rectangle corners."""
        hx, hy = hole_xy
        # Combine uniform ring angles with exact angles to all 4 rectangle corners so off-center holes never clip corners
        raw_angles = [(math.tau * i) / segments for i in range(segments)]
        for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            ang = math.atan2(cy - hy, cx - hx)
            if ang < 0.0:
                ang += math.tau
            raw_angles.append(ang)
        raw_angles.sort()
        angles = []
        for a in raw_angles:
            if not angles or abs(a - angles[-1]) > 1e-4:
                angles.append(a)
        if len(angles) > 1 and (math.tau - angles[-1] + angles[0]) < 1e-4:
            angles.pop()

        bm = bmesh.new()
        inner_b, inner_t, outer_b, outer_t = [], [], [], []
        for ang in angles:
            dx, dy = math.cos(ang), math.sin(ang)
            ix, iy = hx + dx * hole_radius, hy + dy * hole_radius
            ts = []
            if abs(dx) > 1e-6:
                t = (x1 - hx) / dx if dx > 0 else (x0 - hx) / dx
                if t > 0: ts.append(t)
            if abs(dy) > 1e-6:
                t = (y1 - hy) / dy if dy > 0 else (y0 - hy) / dy
                if t > 0: ts.append(t)
            t_hit = min(ts)
            ox = max(x0, min(x1, hx + dx * t_hit))
            oy = max(y0, min(y1, hy + dy * t_hit))
            inner_b.append(bm.verts.new((ix, iy, z0)))
            inner_t.append(bm.verts.new((ix, iy, z1)))
            outer_b.append(bm.verts.new((ox, oy, z0)))
            outer_t.append(bm.verts.new((ox, oy, z1)))
        n = len(angles)
        for i in range(n):
            inext = (i + 1) % n
            bm.faces.new((inner_t[i], outer_t[i], outer_t[inext], inner_t[inext]))
            bm.faces.new((inner_b[inext], outer_b[inext], outer_b[i], inner_b[i]))
            bm.faces.new((inner_b[i], inner_t[i], inner_t[inext], inner_b[inext]))
            bm.faces.new((outer_b[inext], outer_t[inext], outer_t[i], outer_b[i]))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale)

    def add_sloped_slab(self, col_name, name, x0, x1, y0, z0, y1, z1, thickness, mat_name, bevel=0.014, uv_scale=0.45, trim_band=None):
        """Create an angled/pitched slab sloping from (y0, z0) to (y1, z1) with vertical thickness."""
        prof = [(y0, z0), (y1, z1), (y1, z1 + thickness), (y0, z0 + thickness)]
        return self.add_prism_extrude(col_name, name, prof, x0, x1, "X", mat_name, bevel=bevel, uv_scale=uv_scale, trim_band=trim_band)

    def add_sloped_slab_x(self, col_name, name, y0, y1, x0, z0, x1, z1, thickness, mat_name, bevel=0.014, uv_scale=0.45, trim_band=None):
        """Create a pitched slab sloping in X from (x0, z0) to (x1, z1) across Y in [y0, y1]."""
        prof = [(x0, z0), (x1, z1), (x1, z1 + thickness), (x0, z0 + thickness)]
        return self.add_prism_extrude(col_name, name, prof, y0, y1, "Y", mat_name, bevel=bevel, uv_scale=uv_scale, trim_band=trim_band)

    def add_lofted_surface(
        self, col_name, name, rings, mat_name, closed_ring=False, closed_length=False,
        cap_ends=False, smooth_angle_deg=55.0, uv_scale=0.5, trim_band=None, double_sided_thickness=0.0,
    ):
        """Loft a double-curved quad mesh across cross-section rings with parametric (u, v) UVs."""
        n_rings = len(rings)
        if n_rings < 2:
            raise ValueError(f"add_lofted_surface '{name}' needs >= 2 rings")
        n_pts = len(rings[0])
        if n_pts < 2 or any(len(r) != n_pts for r in rings):
            raise ValueError(f"add_lofted_surface '{name}': all rings must have identical point count >= 2")

        # Compute cumulative arc-length parametric U (along rings) and V (around ring)
        u_coords = [0.0]
        for i in range(1, n_rings):
            c_prev = sum((Vector(p) for p in rings[i - 1]), Vector()) / n_pts
            c_cur = sum((Vector(p) for p in rings[i]), Vector()) / n_pts
            u_coords.append(u_coords[-1] + (c_cur - c_prev).length)
        v_coords = [0.0]
        mid_ring = rings[n_rings // 2]
        for j in range(1, n_pts):
            v_coords.append(v_coords[-1] + (Vector(mid_ring[j]) - Vector(mid_ring[j - 1])).length)
        v_total = max(v_coords[-1], 1e-5)

        bm = bmesh.new()
        uv_layer = bm.loops.layers.uv.verify()
        grid = [[bm.verts.new(tuple(p)) for p in ring] for ring in rings]

        ring_pairs = list(range(n_rings - 1)) + ([n_rings - 1] if closed_length else [])
        pt_pairs = list(range(n_pts - 1)) + ([n_pts - 1] if closed_ring else [])

        for i in ring_pairs:
            inext = (i + 1) % n_rings
            u0 = u_coords[i] * uv_scale
            u1 = (u_coords[inext] if inext > i else u_coords[-1] + (u_coords[1] - u_coords[0])) * uv_scale
            for j in pt_pairs:
                jnext = (j + 1) % n_pts
                v0 = v_coords[j] / v_total
                v1 = (v_coords[jnext] / v_total) if jnext > j else 1.0
                verts = (grid[i][j], grid[inext][j], grid[inext][jnext], grid[i][jnext])
                if len(set(verts)) < 4:
                    continue
                f = bm.faces.new(verts)
                uvs = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
                for loop, uv in zip(f.loops, uvs):
                    loop[uv_layer].uv = uv

        if cap_ends and closed_ring and not closed_length:
            for ring_verts, flip in ((grid[0], True), (grid[-1], False)):
                verts = list(reversed(ring_verts)) if flip else list(ring_verts)
                if len(set(verts)) >= 3:
                    f = bm.faces.new(verts)
                    for loop in f.loops:
                        loop[uv_layer].uv = (loop.vert.co.x * uv_scale, loop.vert.co.y * uv_scale)

        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        ob = self._finish_mesh(
            name, bm, col_name, mat_name, uv_scale=uv_scale, smooth_angle_deg=smooth_angle_deg,
            trim_band=trim_band, preserve_uvs=True,
        )
        if double_sided_thickness > 0.0:
            mod = ob.modifiers.new("Solidify", "SOLIDIFY")
            mod.thickness = double_sided_thickness
            mod.offset = 0.0
            bpy.context.view_layer.objects.active = ob
            bpy.ops.object.modifier_apply(modifier=mod.name)
            if trim_band:
                self.apply_trim_uv(ob.data, trim_band)
        return ob

    def add_curved_tube(
        self, col_name, name, points, radii, mat_name, sides=10, cap_ends=True,
        smooth_angle_deg=60.0, uv_scale=0.5, trim_band=None,
    ):
        """Sweep a tapered circular or elliptical tube along a 3D polyline.

        `radii` may be a scalar `r`, a `(rx, ry)` tuple, or a per-point list of scalars / `(rx, ry)` tuples.
        """
        pts = [Vector(p) for p in points]
        n = len(pts)
        if n < 2:
            raise ValueError(f"add_curved_tube '{name}' needs >= 2 points")

        def _pair(item):
            if isinstance(item, (tuple, list)) and len(item) == 2:
                return (max(float(item[0]), 0.002), max(float(item[1]), 0.002))
            r = max(float(item), 0.002)
            return (r, r)

        if isinstance(radii, (int, float)) or (isinstance(radii, tuple) and len(radii) == 2 and all(isinstance(v, (int, float)) for v in radii)):
            rads = [_pair(radii)] * n
        else:
            rads = [_pair(r) for r in radii]

        rings = []
        prev_u = None
        for i, p in enumerate(pts):
            if i == 0:
                tang = (pts[1] - pts[0]).normalized()
            elif i == n - 1:
                tang = (pts[-1] - pts[-2]).normalized()
            else:
                tang = (pts[i + 1] - pts[i - 1]).normalized()
            if tang.length < 1e-6:
                tang = Vector((0.0, 0.0, 1.0))
            if prev_u is None:
                ref = Vector((0.0, 0.0, 1.0)) if abs(tang.z) < 0.9 else Vector((1.0, 0.0, 0.0))
                u_vec = tang.cross(ref).normalized()
            else:
                u_vec = prev_u - tang * prev_u.dot(tang)
                if u_vec.length < 1e-5:
                    ref = Vector((0.0, 0.0, 1.0)) if abs(tang.z) < 0.9 else Vector((1.0, 0.0, 0.0))
                    u_vec = tang.cross(ref)
                u_vec.normalize()
            v_vec = tang.cross(u_vec).normalized()
            prev_u = u_vec
            rx, ry = rads[i]
            ring = [p + (u_vec * (math.cos(math.tau * k / sides) * rx) + v_vec * (math.sin(math.tau * k / sides) * ry)) for k in range(sides)]
            rings.append(ring)

        return self.add_lofted_surface(
            col_name, name, rings, mat_name, closed_ring=True, cap_ends=cap_ends,
            smooth_angle_deg=smooth_angle_deg, uv_scale=uv_scale, trim_band=trim_band,
        )

    def add_lathe(self, col_name, name, center_xy, profile_rz, mat_name, segments=16, cap_bottom=True, cap_top=True, uv_scale=1.0):
        cx, cy = center_xy
        bm = bmesh.new()
        rings = []
        for r, z in profile_rz:
            ring = []
            for s in range(segments):
                ang = (math.tau * s) / segments
                ring.append(bm.verts.new((cx + math.cos(ang) * r, cy + math.sin(ang) * r, z)))
            rings.append(ring)
        for i in range(len(rings) - 1):
            r0, r1 = rings[i], rings[i + 1]
            for s in range(segments):
                sn = (s + 1) % segments
                bm.faces.new((r0[s], r0[sn], r1[sn], r1[s]))
        if cap_bottom and profile_rz[0][0] > 1e-4:
            bm.faces.new(list(reversed(rings[0])))
        if cap_top and profile_rz[-1][0] > 1e-4:
            bm.faces.new(rings[-1])
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale, smooth_angle_deg=55.0)

    def add_cylinder(
        self, col_name, name, center, radius_bottom, radius_top, height, mat_name,
        segments=16, axis="Z", uv_scale=0.8, smooth_angle_deg=55.0,
    ):
        bm = bmesh.new()
        bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=segments,
            radius1=radius_bottom, radius2=radius_top, depth=height,
        )
        if axis == "X":
            bmesh.ops.rotate(bm, cent=(0, 0, 0), matrix=Matrix.Rotation(math.pi * 0.5, 3, "Y"), verts=bm.verts[:])
        elif axis == "Y":
            bmesh.ops.rotate(bm, cent=(0, 0, 0), matrix=Matrix.Rotation(math.pi * 0.5, 3, "X"), verts=bm.verts[:])
        bmesh.ops.translate(bm, vec=center, verts=bm.verts[:])
        return self._finish_mesh(name, bm, col_name, mat_name, uv_scale=uv_scale, smooth_angle_deg=smooth_angle_deg)

    def add_strut(self, col_name, name, p0, p1, radius, mat_name, segments=8):
        return self.add_curved_tube(col_name, name, [p0, p1], radius, mat_name, sides=segments, cap_ends=True)

    def add_ashlar_wall_courses(
        self, col_name, prefix, lo, hi, mat_name, along="X", courses=None, blocks_per_course=None,
        course_h=0.45, block_len=0.85, mortar_inset=0.008, bevel=0.014, jitter=0.004, stagger=True, uv_scale=0.5, axis=None,
    ):
        """Build a coursed running-bond block wall."""
        ax = axis or along
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        total_h = z1 - z0
        n_courses = max(1, int(courses)) if courses is not None else max(1, int(round(total_h / course_h)))
        ch = total_h / n_courses
        span_lo, span_hi = (x0, x1) if ax == "X" else (y0, y1)
        total_len = span_hi - span_lo
        n_blocks = max(1, int(blocks_per_course)) if blocks_per_course is not None else max(1, int(round(total_len / block_len)))
        bl = total_len / n_blocks
        created = []
        for ci in range(n_courses):
            cz0, cz1 = z0 + ci * ch, z0 + (ci + 1) * ch
            row_stagger = (bl * 0.5) if (stagger and ci % 2 == 1 and n_blocks > 1) else 0.0
            cur = span_lo
            bi = 0
            while cur < span_hi - 1e-4:
                step = (bl - row_stagger) if (bi == 0 and row_stagger > 0.0) else bl
                nxt = min(span_hi, cur + step)
                u0 = cur + (mortar_inset * 0.5 if cur > span_lo + 1e-4 else 0.0)
                u1 = nxt - (mortar_inset * 0.5 if nxt < span_hi - 1e-4 else 0.0)
                if u1 - u0 > 0.04:
                    blo, bhi = ((u0, y0, cz0), (u1, y1, cz1)) if ax == "X" else ((x0, u0, cz0), (x1, u1, cz1))
                    ob = self.add_box(
                        col_name, f"{prefix}_c{ci}_b{bi}", blo, bhi, mat_name,
                        bevel=bevel, uv_scale=uv_scale, uv_offset=((bi * 0.37 + ci * 0.19) % 1.0, (ci * 0.29) % 1.0), jitter=jitter,
                    )
                    created.append(ob)
                cur = nxt
                bi += 1
        return created

    def finalize_object(
        self, ob, col_name, mat_name=None, uv_scale=0.5, smooth_angle_deg=45.0,
        trim_band=None, preserve_uvs=False, preserve_materials=False, weighted_normals=False,
    ):
        """Register any procedural/modifier-built Blender mesh into a section without destroying authored UVs/materials."""
        col = self.col(col_name)
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        col.objects.link(ob)
        me = ob.data
        if trim_band:
            self.apply_trim_uv(me, trim_band)
        elif not preserve_uvs or len(me.uv_layers) == 0:
            self.apply_world_box_uv(me, scale=uv_scale)
        if "papers" not in self.P and (trim_band or (not preserve_materials and mat_name is not None)):
            me.materials.clear()
            me.materials.append(self.trim_mat() if trim_band else self.mat(mat_name))
        if smooth_angle_deg > 0:
            for poly in me.polygons:
                poly.use_smooth = True
            if hasattr(me, "set_sharp_from_angle"):
                me.set_sharp_from_angle(angle=math.radians(smooth_angle_deg))
        if weighted_normals:
            self.apply_weighted_normals(ob)
        return ob


# Alias retained for smooth migration of existing scripts
ArchKit = BlueprintKit


def run_self_test() -> int:
    parts = {
        "root": "KIT_TEST",
        "materials": {
            "mat_a": {"base_color": [0.5, 0.5, 0.5], "roughness": 0.8, "metallic": 0.0},
            "mat_b": {"base_color": [0.8, 0.6, 0.4], "roughness": 0.4, "metallic": 0.8},
        },
        "parts": {},
    }
    kit = BlueprintKit("/tmp", parts)
    kit.new_scene()

    # 1. Curved loft retains parametric UVs
    rings = [[(x, y, 0.2 * math.sin(x)) for x in (-1.0, 0.0, 1.0)] for y in (0.0, 1.0, 2.0)]
    loft = kit.add_lofted_surface("10_test", "loft_mesh", rings, "mat_a")
    assert len(loft.data.uv_layers) == 1 and len(loft.data.polygons) == 4

    # 2. Elliptical tube sweep
    tube = kit.add_curved_tube("10_test", "ellip_tube", [(0, 0, 0), (0, 1, 0.5), (0, 2, 0.8)], (0.20, 0.08), "mat_b", sides=10)
    assert len(tube.data.polygons) > 10

    # 3. finalize_object preserves authored multi-material slots and UVs
    m_a, m_b = kit.mat("mat_a"), kit.mat("mat_b")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    uv = bm.loops.layers.uv.verify()
    for f in bm.faces:
        f.material_index = 1 if f.normal.z > 0.5 else 0
        for l in f.loops:
            l[uv].uv = (0.25, 0.75)
    me = bpy.data.meshes.new("custom_multi")
    bm.to_mesh(me)
    bm.free()
    me.materials.append(m_a)
    me.materials.append(m_b)
    ob = bpy.data.objects.new("custom_multi", me)
    bpy.context.scene.collection.objects.link(ob)
    kit.finalize_object(ob, "10_test", preserve_uvs=True, preserve_materials=True)
    assert len(ob.data.materials) == 2
    assert abs(ob.data.uv_layers.active.data[0].uv.x - 0.25) < 1e-5

    # 4. Fail fast on unknown material or unconfigured trim band
    for fn, exc_type in (
        (lambda: kit.mat("nonexistent"), KeyError),
        (lambda: kit.apply_trim_uv(loft.data, "missing_band"), RuntimeError),
    ):
        raised = False
        try:
            fn()
        except exc_type:
            raised = True
        assert raised, f"Expected {exc_type.__name__}"

    # 5. Off-center circular-hole slab preserves all 4 rectangle corners exactly
    slab = kit.add_slab_with_circular_hole("10_test", "offcenter_slab", -5.0, 5.0, 0.0, 10.0, 0.0, 0.2, (0.0, 2.5), 1.0, "mat_a", segments=16)
    xs = [v.co.x for v in slab.data.vertices]
    ys = [v.co.y for v in slab.data.vertices]
    assert abs(min(xs) - (-5.0)) < 1e-4 and abs(max(xs) - 5.0) < 1e-4
    assert abs(min(ys) - 0.0) < 1e-4 and abs(max(ys) - 10.0) < 1e-4
    corners = {(round(v.co.x, 3), round(v.co.y, 3)) for v in slab.data.vertices}
    for c in ((-5.0, 0.0), (5.0, 0.0), (5.0, 10.0), (-5.0, 10.0)):
        assert c in corners, f"Missing corner {c}"

    # 6. WeightedNormal on thin beveled slab preserves exact flat broad faces (dot >= 0.9999)
    thin = kit.add_box("10_test", "thin_slab", (-1.5, -1.5, 0.0), (1.5, 1.5, 0.04), "mat_a", bevel=0.01, weighted_normals=True)
    assert any(m.type == "WEIGHTED_NORMAL" and m.keep_sharp and m.use_face_influence for m in thin.modifiers)
    deps = bpy.context.evaluated_depsgraph_get()
    eval_me = thin.evaluated_get(deps).to_mesh()
    top_dots = [
        eval_me.corner_normals[li].vector.dot(Vector((0.0, 0.0, 1.0)))
        for poly in eval_me.polygons
        if poly.normal.z > 0.99 and poly.area > 1.0
        for li in poly.loop_indices
    ]
    thin.evaluated_get(deps).to_mesh_clear()
    assert top_dots and min(top_dots) >= 0.9999, f"Thin slab top face tilted: min dot={min(top_dots) if top_dots else None}"

    # 7. Unbeveled box does NOT attach WeightedNormal even if requested (prevents pillowing)
    unbev = kit.add_box("10_test", "sharp_box", (0, 0, 0), (1, 1, 1), "mat_a", bevel=0.0, weighted_normals=True)
    assert not any(m.type == "WEIGHTED_NORMAL" for m in unbev.modifiers)

    # 8. Cylinder caps stay flat via set_sharp_from_angle
    cyl = kit.add_cylinder("10_test", "sharp_cyl", (0, 0, 0.5), 0.5, 0.5, 1.0, "mat_a", segments=16)
    cap_dots = [
        cyl.data.corner_normals[li].vector.dot(Vector((0.0, 0.0, 1.0)))
        for poly in cyl.data.polygons
        if poly.normal.z > 0.99
        for li in poly.loop_indices
    ]
    assert cap_dots and min(cap_dots) >= 0.999, f"Cylinder cap pillowed: min dot={min(cap_dots) if cap_dots else None}"

    print("[test] blueprint_kit.py PASS (loft parametric UVs, elliptical tube, preserve multi-mat/UV, fail-fast, off-center hole corners, WeightedNormal thin slab + sharp cylinder caps)")
    return 0


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Game-neutral Blender geometry kit for blueprint-3d.")
    ap.add_argument("--test", action="store_true", help="Run Blender in-memory kit self-test suite")
    args = ap.parse_args(argv)
    if args.test:
        sys.exit(run_self_test())
    ap.print_help()
