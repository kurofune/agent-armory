#!/usr/bin/env python3
# tool-scope: stage=3 route=blueprint-3d
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Pre-build manifest & spatial-contract validator for blueprint-3d parts.json files.

Runs in plain Python (no Blender required):
  uv run check_parts.py <path/to/parts.json> [--json] [--skip-files]
  uv run check_parts.py --example
  uv run check_parts.py --test
"""
from collections import Counter
import argparse
import copy
import json
import math
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "asset-pipeline" / "scripts"))
from lib.depth_rules import depth_problems, read_depth
from lib.panel_copies import expand_copies
from lib.panel_contacts import crossings, missed_contacts, read_sheets, told
from lib.panel_geometry import FLAT_DEG, face_normal, loop_twist, panel_creases, triangulate_loop

SECTION_RE = re.compile(r"^[1-7][0-9]_[a-z0-9_]+$")


def is_valid_section_id(name: str) -> bool:
    return bool(SECTION_RE.match(name))


def _is_finite_vec3(v) -> bool:
    return (
        isinstance(v, list)
        and len(v) == 3
        and all(isinstance(x, (int, float)) and math.isfinite(float(x)) for x in v)
    )


def _check_box(label: str, box, problems: list[str]):
    if not isinstance(box, dict):
        problems.append(f"{label}: expected object with 'min' and 'max'")
        return None
    lo, hi = box.get("min"), box.get("max")
    if not (_is_finite_vec3(lo) and _is_finite_vec3(hi)):
        problems.append(f"{label}: 'min' and 'max' must be finite 3-element numeric arrays")
        return None
    lo_f = [float(x) for x in lo]
    hi_f = [float(x) for x in hi]
    for i, ax in enumerate("xyz"):
        if lo_f[i] > hi_f[i]:
            problems.append(f"{label}: inverted {ax} bounds ({lo_f[i]} > {hi_f[i]})")
            return None
    return (lo_f, hi_f)


def _box_gap(a, b) -> float:
    return max(max(a[0][i] - b[1][i], b[0][i] - a[1][i], 0.0) for i in range(3))


def _box_overlap_depth(a, b) -> float:
    return min(min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]) for i in range(3))


def paper_problems(data, parts):
    problems = []
    if "papers" not in data:
        for sec, spec in parts.items():
            if isinstance(spec, dict) and ("paper" in spec or "paper_overrides" in spec):
                problems.append(f"parts.{sec}: paper assignments require a papers declaration")
        return problems

    papers = data["papers"]
    if not isinstance(papers, dict) or not papers:
        return ["papers: expected a non-empty object mapping paper names to base colours"]
    for name, paper in papers.items():
        rgb = paper.get("base_color") if isinstance(paper, dict) else None
        if not name.strip():
            problems.append("papers: paper name must be non-empty")
        if not (_is_finite_vec3(rgb) and all(type(c) in (int, float) and 0 <= c <= 1 for c in rgb)):
            problems.append(f"papers.{name}.base_color: expected three linear RGB numbers in [0, 1]")

    for sec, spec in parts.items():
        if not isinstance(spec, dict):
            continue
        default = spec.get("paper")
        if not isinstance(default, str) or default not in papers:
            problems.append(f"parts.{sec}.paper: expected a declared paper name, got {default!r}")
        overrides = spec.get("paper_overrides", {})
        if not isinstance(overrides, dict):
            problems.append(f"parts.{sec}.paper_overrides: expected a mesh name to paper name mapping")
            continue
        for mesh, name in overrides.items():
            if not mesh.strip() or not isinstance(name, str) or name not in papers:
                problems.append(f"parts.{sec}.paper_overrides.{mesh}: expected a mesh name and a declared paper")
    return problems


def is_panels(item):
    return isinstance(item, dict) and item.get("kind") == "panels"


def needs_builder(items):
    return not items or not all(is_panels(item) for item in items)


def loop_edges(loop):
    return [tuple(sorted(pair)) for pair in zip(loop, loop[1:] + loop[:1])]


def _face_geometry(points, tolerance):
    offsets = [tuple(x - origin for x, origin in zip(p, points[0])) for p in points]
    normal = face_normal(points)
    length = math.hypot(*normal)
    span = max(math.hypot(*p) for p in offsets)
    if length <= math.ulp(span * span) * len(points):
        return "has no area"
    if len(points) > 3:
        heights = [math.fsum(n * x for n, x in zip(normal, p)) / length for p in offsets]
        centre = math.fsum(heights) / len(heights)
        distances = [abs(h - centre) for h in heights]
        if max(distances) > tolerance:
            return f"is not planar (deviation {max(distances):.6g} m)"
        try:
            twist = loop_twist(points, tolerance)
        except ValueError:
            return None
        if twist > FLAT_DEG:
            return (f"is twisted {twist:.2f}° (a flat face holds within {FLAT_DEG:g}°, and the build splits one "
                    "that does not): put its last corner on the plane of the others, or declare the fold")
    return None


def valid_fold_minimum(value):
    return type(value) in (int, float) and 0 <= value < 180


def panel_problems(item, box, tolerance, min_fold_deg=10, folds=None):
    problems = []
    vertices = item.get("vertices")
    if not isinstance(vertices, dict) or not vertices:
        return ["vertices must map names to root-space points"]
    for name, point in vertices.items():
        if not name or not _is_finite_vec3(point):
            return [f"{name!r}: expected a named finite 3D vertex"]
        if box and any(x < lo - tolerance or x > hi + tolerance
                       for x, lo, hi in zip(point, *box)):
            problems.append(f"{name}: vertex outside section envelope")

    faces = item.get("faces")
    if not isinstance(faces, list) or not faces:
        return problems + ["faces must contain at least one loop"]
    used = set()
    edge_uses = Counter()
    before_faces = len(problems)
    for i, loop in enumerate(faces):
        if not isinstance(loop, list) or not all(isinstance(n, str) for n in loop):
            problems.append(f"face {i}: expected a loop of names")
            continue
        names = set(loop)
        used.update(names)
        if names - vertices.keys():
            problems.append(f"face {i}: undeclared vertices {sorted(names - vertices.keys())}")
            continue
        if len(names) < 3:
            problems.append(f"face {i}: fewer than three distinct vertices")
            continue
        if len(names) != len(loop):
            problems.append(f"face {i}: repeated corner in {loop}")
            continue
        points = [vertices[n] for n in loop]
        try:
            triangulate_loop(points)
        except ValueError as error:
            problems.append(f"face {i}: {error}")
        else:
            geometry = _face_geometry(points, tolerance)
            if geometry:
                problems.append(f"face {i} {loop}: {geometry}")
        edge_uses.update(loop_edges(loop))
    for edge, count in edge_uses.items():
        if count > 2:
            problems.append(f"{edge}: used by {count} faces")
    measurable = len(problems) == before_faces
    for name in sorted(vertices.keys() - used):
        problems.append(f"{name}: unused vertex")

    free = item.get("free_edges", [])
    if isinstance(free, list) and all(isinstance(e, list) and len(e) == 2
                                      and all(isinstance(n, str) for n in e) for e in free):
        declared = {tuple(sorted(e)) for e in free}
        open_edges = {e for e, count in edge_uses.items() if count == 1}
        for edge in sorted(open_edges - declared):
            problems.append(f"{edge}: open edge missing from free_edges")
        for edge in sorted(declared - open_edges):
            problems.append(f"{edge}: declared free edge is not open")
    else:
        problems.append("free_edges must be an array of vertex pairs")
    inferred = item.get("inferred", [])
    if not isinstance(inferred, list) or not all(isinstance(n, str) for n in inferred):
        problems.append("inferred must be an array of vertex names")
    else:
        for name in sorted(set(inferred) - vertices.keys()):
            problems.append(f"inferred: undeclared vertex {name!r}")
    thickness = item.get("thickness", 0)
    if type(thickness) not in (int, float) or not math.isfinite(thickness) or thickness < 0:
        problems.append("thickness must be a finite nonnegative length in metres")
    minimum = item.get("min_fold_deg", min_fold_deg)
    if not valid_fold_minimum(minimum):
        problems.append("min_fold_deg must be a finite number in [0, 180)")
    elif measurable:
        try:
            for crease in panel_creases(item):
                if folds is not None:
                    folds.append(f"{crease.name} {crease.angle:.1f}° {crease.kind}")
                if crease.angle < minimum and not math.isclose(crease.angle, minimum, rel_tol=1e-14):
                    problems.append(f"crease {crease.name} folds only {crease.angle:.1f}° "
                                    f"(minimum {minimum:g}°): fold it or merge the two faces")
        except ValueError as error:
            problems.append(str(error))
    return problems


def contact_notes(data, tolerance):
    """Return the advisory lines of `--contacts`: corners off the item their rule names, then the sheets that cross."""
    notes = [f"[off-face] {told(miss)}" for miss in missed_contacts(data, read_depth(data), tolerance)]
    for found in crossings(read_sheets(data), tolerance):
        notes.append(f"[crossing] {' x '.join(found.items)}: {found.count} crossing{'s' * (found.count != 1)}, "
                     f"deepest {1000 * found.deepest:.1f} mm on edge {'–'.join(found.edge)}")
    return notes


def validate_parts(data: dict, project_dir: str | None = None, check_files: bool = True, report_folds=False,
                   report_contacts=False) -> dict:
    problems: list[str] = []
    notes: list[str] = []

    if not isinstance(data, dict):
        return {"ok": False, "problems": ["parts.json root must be a JSON object"], "notes": [], "stats": {}}
    data, uncopied = expand_copies(data)
    problems.extend(uncopied)

    tol = data.get("tolerance", 0.01)
    if not isinstance(tol, (int, float)) or not math.isfinite(float(tol)) or float(tol) <= 0.0:
        problems.append(f"tolerance: must be a positive finite number, got {tol!r}")
        tol = 0.01
    else:
        tol = float(tol)

    minimum = data.get("min_fold_deg", 10)
    if not valid_fold_minimum(minimum):
        problems.append("min_fold_deg must be a finite number in [0, 180)")
        minimum = 10
    bounds_box = _check_box("bounds", data.get("bounds"), problems)

    ground_levels = data.get("ground_levels")
    if ground_levels is not None:
        if not isinstance(ground_levels, list) or not ground_levels or not all(
            isinstance(g, (int, float)) and math.isfinite(float(g)) for g in ground_levels
        ):
            problems.append("ground_levels: must be a non-empty list of finite numbers")

    parts = data.get("parts")
    if not isinstance(parts, dict) or not parts:
        problems.append("parts: must be a non-empty object mapping section IDs (10..79_*) to specs")
        parts = {}

    problems.extend(paper_problems(data, parts))
    envs: dict[str, tuple[list[float], list[float]]] = {}
    for sec, spec in sorted(parts.items()):
        if not is_valid_section_id(sec):
            problems.append(f"parts.{sec}: invalid section ID (expected 10..79_<lowercase_snake>)")
        if not isinstance(spec, dict):
            problems.append(f"parts.{sec}: section spec must be an object")
            continue

        box = _check_box(f"parts.{sec}.envelope", spec.get("envelope"), problems)
        if box is not None:
            envs[sec] = box
            if bounds_box is not None:
                for i, ax in enumerate("xyz"):
                    if box[0][i] < bounds_box[0][i] - tol:
                        problems.append(f"parts.{sec}.envelope: {ax} min {box[0][i]} < bounds min {bounds_box[0][i]}")
                    if box[1][i] > bounds_box[1][i] + tol:
                        problems.append(f"parts.{sec}.envelope: {ax} max {box[1][i]} > bounds max {bounds_box[1][i]}")

        budget = spec.get("triangle_budget")
        if not isinstance(budget, (int, float)) or isinstance(budget, bool) or int(budget) <= 0:
            problems.append(f"parts.{sec}.triangle_budget: must be a positive integer")

        items = spec.get("items")
        if not isinstance(items, list) or not items:
            problems.append(f"parts.{sec}.items: must be a non-empty list")

        if isinstance(items, list):
            ids = Counter(i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str))
            for idx, item in enumerate(items):
                if isinstance(item, dict) and item.get("kind", "panels") != "panels":
                    problems.append(f"parts.{sec}.items[{idx}]: unknown kind {item['kind']!r}")
                if is_panels(item):
                    name = item.get("id")
                    if not isinstance(name, str) or not name or ids[name] != 1:
                        problems.append(f"parts.{sec}.items[{idx}]: panels item needs a unique id")
                    folds = [] if report_folds else None
                    messages = panel_problems(item, box, tol, minimum, folds)
                    problems.extend(f"parts.{sec}.{name}: {msg}" for msg in messages)
                    if folds:
                        notes.extend(f"[fold] {sec}.{name}: {fold}" for fold in folds)

        if check_files and project_dir is not None and needs_builder(items if isinstance(items, list) else []):
            sec_file = os.path.join(project_dir, "parts", f"{sec}.py")
            if not os.path.isfile(sec_file):
                problems.append(f"parts.{sec}: missing builder script parts/{sec}.py")

    problems.extend(depth_problems(data, tol))

    # Attachments & envelope-sharing leads
    sec_names = sorted(envs)
    shared_pairs = 0
    for i, a in enumerate(sec_names):
        for b in sec_names[i + 1:]:
            d = _box_overlap_depth(envs[a], envs[b])
            if d > tol:
                shared_pairs += 1
                notes.append(f"[overlap-lead] {a} x {b}: envelopes overlap ({d:.4f}m tightest axis)")

    for sec, spec in sorted(parts.items()):
        if not isinstance(spec, dict):
            continue
        att = spec.get("attaches_to") or []
        att_list = [att] if isinstance(att, str) else list(att)
        if not att_list:
            notes.append(f"[base] {sec}: attaches to nothing (expected for grounded base sections)")
        for raw_target in att_list:
            target = str(raw_target).split(":")[0].strip()
            if target not in parts:
                problems.append(f"parts.{sec}.attaches_to: unknown target section '{target}'")
                continue
            if sec in envs and target in envs:
                gap = _box_gap(envs[sec], envs[target])
                if gap > tol:
                    problems.append(
                        f"parts.{sec}.attaches_to.{target}: envelopes do not meet (gap {gap:.4f}m > tol {tol}m)"
                    )

    # Clearances (box or sloped prism)
    clearances = data.get("clearances") or {}
    if not isinstance(clearances, dict):
        problems.append("clearances: must be an object")
        clearances = {}
    for cname, cspec in sorted(clearances.items()):
        if not isinstance(cspec, dict):
            problems.append(f"clearances.{cname}: must be an object")
            continue
        if "slope_y" in cspec:
            for key in ("x", "slope_y", "z_at_y0", "z_at_y1"):
                pair = cspec.get(key)
                if (
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in pair)
                ):
                    problems.append(f"clearances.{cname}.{key}: must be a 2-element finite array")
                elif float(pair[0]) >= float(pair[1]):
                    problems.append(f"clearances.{cname}.{key}: inverted range ({pair[0]} >= {pair[1]})")
        else:
            cbox = _check_box(f"clearances.{cname}", cspec, problems)
            if cbox is not None:
                intruders = []
                for sec, ebox in sorted(envs.items()):
                    d = _box_overlap_depth(cbox, ebox)
                    if d > tol:
                        intruders.append(f"{sec} ({d:.3f}m)")
                if intruders:
                    notes.append(f"[clearance-lead] {cname}: envelopes entering box: {', '.join(intruders)}")

    # Sockets
    sockets = data.get("sockets") or {}
    if not isinstance(sockets, dict):
        problems.append("sockets: must be an object")
        sockets = {}
    for sname, sspec in sorted(sockets.items()):
        if not isinstance(sspec, dict):
            problems.append(f"sockets.{sname}: must be an object")
            continue
        if not _is_finite_vec3(sspec.get("position")):
            problems.append(f"sockets.{sname}.position: must be a finite 3-element array")
        if "rotation_deg" in sspec and not _is_finite_vec3(sspec.get("rotation_deg")):
            problems.append(f"sockets.{sname}.rotation_deg: must be a finite 3-element array")
        host = sspec.get("host_section")
        if not host or host not in parts:
            problems.append(f"sockets.{sname}.host_section: must name a declared section (got {host!r})")

    # Optional shading defaults (e.g. {"weighted_normals": true})
    shading_cfg = data.get("shading")
    if shading_cfg is not None:
        if not isinstance(shading_cfg, dict):
            problems.append("shading: must be an object")
        elif "weighted_normals" in shading_cfg and not isinstance(shading_cfg["weighted_normals"], bool):
            problems.append("shading.weighted_normals: must be a boolean")

    # Optional nav authoring block (footprints + hazards/obstacles; heights measured by BVH raycast)
    nav_cfg = data.get("nav")
    if nav_cfg is not None:
        if not isinstance(nav_cfg, dict):
            problems.append("nav: must be an object")
        else:
            cell = nav_cfg.get("cell", 0.25)
            if not isinstance(cell, (int, float)) or isinstance(cell, bool) or not math.isfinite(float(cell)) or float(cell) <= 0.0:
                problems.append(f"nav.cell: must be a positive finite number, got {cell!r}")
            agent = nav_cfg.get("agent")
            if agent is not None:
                if not isinstance(agent, dict):
                    problems.append("nav.agent: must be an object")
                else:
                    for key in ("radius", "height", "max_step"):
                        if key in agent:
                            val = agent[key]
                            if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)) or float(val) <= 0.0:
                                problems.append(f"nav.agent.{key}: must be a positive finite number")
            layers = nav_cfg.get("layers")
            layer_ids: set[str] = set()
            if not isinstance(layers, dict) or not layers:
                problems.append("nav.layers: must be a non-empty object")
            else:
                for lid, lspec in sorted(layers.items()):
                    layer_ids.add(lid)
                    if not isinstance(lspec, dict):
                        problems.append(f"nav.layers.{lid}: must be an object")
                        continue
                    rect = lspec.get("rect")
                    if (
                        not isinstance(rect, list)
                        or len(rect) != 4
                        or not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in rect)
                    ):
                        problems.append(f"nav.layers.{lid}.rect: must be [x0, y0, x1, y1]")
                    elif float(rect[0]) >= float(rect[2]) or float(rect[1]) >= float(rect[3]):
                        problems.append(f"nav.layers.{lid}.rect: inverted bounds {rect}")
                    z_band = lspec.get("z_band")
                    if z_band is not None:
                        if (
                            not isinstance(z_band, list)
                            or len(z_band) != 2
                            or not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in z_band)
                            or float(z_band[0]) >= float(z_band[1])
                        ):
                            problems.append(f"nav.layers.{lid}.z_band: must be [z_min, z_max] with z_min < z_max")
            for group_name in ("hazards", "obstacles"):
                grp = nav_cfg.get(group_name)
                if grp is None:
                    continue
                if not isinstance(grp, dict):
                    problems.append(f"nav.{group_name}: must be an object")
                    continue
                for gid, gspec in sorted(grp.items()):
                    if not isinstance(gspec, dict):
                        problems.append(f"nav.{group_name}.{gid}: must be an object")
                        continue
                    layer_ref = gspec.get("layer")
                    if layer_ref is not None and layer_ref not in layer_ids:
                        problems.append(f"nav.{group_name}.{gid}.layer: unknown layer '{layer_ref}'")
                    has_circle = "circle" in gspec
                    has_rect = "rect" in gspec
                    if not has_circle and not has_rect:
                        problems.append(f"nav.{group_name}.{gid}: must define 'circle' [cx, cy, r] or 'rect' [x0, y0, x1, y1]")
                    if has_circle:
                        circ = gspec["circle"]
                        if (
                            not isinstance(circ, list)
                            or len(circ) != 3
                            or not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in circ)
                            or float(circ[2]) <= 0.0
                        ):
                            problems.append(f"nav.{group_name}.{gid}.circle: must be [cx, cy, radius>0]")
                    if has_rect:
                        rect = gspec["rect"]
                        if (
                            not isinstance(rect, list)
                            or len(rect) != 4
                            or not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in rect)
                            or float(rect[0]) >= float(rect[2])
                            or float(rect[1]) >= float(rect[3])
                        ):
                            problems.append(f"nav.{group_name}.{gid}.rect: must be [x0, y0, x1, y1] with x0<x1, y0<y1")

    # Optional lights rig block (exported via build_glb.py --export-lights for Stage-4 light-basis baking)
    lights_cfg = data.get("lights")
    if lights_cfg is not None:
        if not isinstance(lights_cfg, dict):
            problems.append("lights: must be an object")
        else:
            ps = lights_cfg.get("probe_spacing", 1.5)
            if not isinstance(ps, (int, float)) or isinstance(ps, bool) or not math.isfinite(float(ps)) or float(ps) <= 0.0:
                problems.append(f"lights.probe_spacing: must be a positive finite number, got {ps!r}")
            groups = lights_cfg.get("groups")
            group_ids: set[str] = set()
            if not isinstance(groups, dict) or not groups:
                problems.append("lights.groups: must be a non-empty object")
            else:
                for gid, gspec in sorted(groups.items()):
                    group_ids.add(gid)
                    if not isinstance(gspec, dict):
                        problems.append(f"lights.groups.{gid}: must be an object")
                        continue
                    kind = gspec.get("kind", "emitters")
                    if kind not in ("sky", "emitters"):
                        problems.append(f"lights.groups.{gid}.kind: must be 'sky' or 'emitters', got {kind!r}")
                    if kind == "sky":
                        if "color" in gspec and not _is_finite_vec3(gspec["color"]):
                            problems.append(f"lights.groups.{gid}.color: must be finite [r, g, b]")
                        if "sun_dir" in gspec and not _is_finite_vec3(gspec["sun_dir"]):
                            problems.append(f"lights.groups.{gid}.sun_dir: must be finite [x, y, z]")
                    else:
                        emitters = gspec.get("emitters")
                        if not isinstance(emitters, list) or not emitters:
                            problems.append(f"lights.groups.{gid}.emitters: must be a non-empty array")
                        else:
                            for idx, em in enumerate(emitters):
                                if not isinstance(em, dict):
                                    problems.append(f"lights.groups.{gid}.emitters[{idx}]: must be an object")
                                    continue
                                ek = em.get("kind", "point")
                                if ek not in ("point", "area", "spot"):
                                    problems.append(f"lights.groups.{gid}.emitters[{idx}].kind: invalid {ek!r}")
                                if not _is_finite_vec3(em.get("position")):
                                    problems.append(f"lights.groups.{gid}.emitters[{idx}].position: must be finite [x, y, z]")
                                if not _is_finite_vec3(em.get("color")):
                                    problems.append(f"lights.groups.{gid}.emitters[{idx}].color: must be finite [r, g, b]")
                                en = em.get("energy")
                                if not isinstance(en, (int, float)) or isinstance(en, bool) or float(en) <= 0.0:
                                    problems.append(f"lights.groups.{gid}.emitters[{idx}].energy: must be > 0")
            apertures = lights_cfg.get("apertures")
            if apertures is not None:
                if not isinstance(apertures, list):
                    problems.append("lights.apertures: must be an array")
                else:
                    for idx, ap in enumerate(apertures):
                        if not isinstance(ap, dict):
                            problems.append(f"lights.apertures[{idx}]: must be an object")
                            continue
                        ap_grp = ap.get("group")
                        if not isinstance(ap_grp, str) or not ap_grp:
                            problems.append(f"lights.apertures[{idx}].group: must be a non-empty group name")
                        elif ap_grp not in group_ids:
                            problems.append(f"lights.apertures[{idx}].group: unknown group '{ap_grp}'")
                        if not _is_finite_vec3(ap.get("center")):
                            problems.append(f"lights.apertures[{idx}].center: must be finite [x, y, z]")
                        if not _is_finite_vec3(ap.get("normal")):
                            problems.append(f"lights.apertures[{idx}].normal: must be finite [x, y, z]")

    # Trim sheet reference check if declared
    trim_cfg = data.get("trim_sheet")
    if isinstance(trim_cfg, dict) and trim_cfg.get("trim_json") and check_files and project_dir is not None:
        tj = trim_cfg["trim_json"]
        tp = tj if os.path.isabs(tj) else os.path.normpath(os.path.join(project_dir, tj))
        if not os.path.isfile(tp):
            problems.append(f"trim_sheet.trim_json: file not found at {tp}")

    if report_contacts:
        notes.extend(contact_notes(data, tol))

    stats = {
        "sections": len(parts),
        "shared_envelope_pairs": shared_pairs,
        "clearances": len(clearances),
        "sockets": len(sockets),
        "problems": len(problems),
    }
    return {"ok": len(problems) == 0, "problems": problems, "notes": notes, "stats": stats}


def _fixture_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "example", "parts.json")


def _test_panel_geometry(tent, tent_dir):
    import subprocess

    path = os.path.join(tent_dir, "parts.json")
    output = subprocess.check_output([sys.executable, __file__, path, "--folds"], text=True)
    lines = [line for line in output.splitlines() if line.startswith("[fold]")]
    assert len(lines) == 5 and "[fold] 10_cover.tent: east–west 90.0° mountain" in lines, lines

    sample = copy.deepcopy(tent)
    item, = sample["parts"]["10_cover"]["items"]
    height = math.tan(math.radians(0.25))
    item.update(vertices={"a": [-1, 0, height], "b": [1, 0, height],
                          "left": [0, 1, 0], "right": [0, -1, 0]},
                faces=[["a", "b", "left"], ["b", "a", "right"]],
                free_edges=[["b", "left"], ["left", "a"], ["a", "right"], ["right", "b"]], inferred=[])
    def problems():
        return validate_parts(sample, tent_dir)["problems"]

    assert problems() == ["parts.10_cover.tent: crease a–b folds only 0.5° (minimum 10°): "
                          "fold it or merge the two faces"]
    peak, = panel_creases(item)
    assert peak.kind == "mountain" and math.isclose(peak.angle, 0.5)
    for point in item["vertices"].values():
        point[2] = height - point[2]
    gutter, = panel_creases(item)
    assert gutter.kind == "valley" and math.isclose(gutter.angle, 0.5)
    sample["min_fold_deg"] = 0
    assert not problems()
    item["min_fold_deg"] = 1
    assert "(minimum 1°)" in problems()[0]
    item["min_fold_deg"], sample["min_fold_deg"] = 0, 10
    assert not problems()
    for level in (item, sample):
        for invalid in (True, "0", None, -1, 180, float("nan"), float("inf")):
            level["min_fold_deg"] = invalid
            assert any("min_fold_deg" in p for p in problems())
        level["min_fold_deg"] = 0

    for outline in ([(0, 0), (4, 0), (4, 3), (2, 1), (0, 3)],
                    [(0, 0), (2, 0), (4, 0), (4, 3), (0, 3)]):
        points = [(0, y, z) for y, z in outline]
        for loop in (points, points[::-1]):
            triangles = triangulate_loop(loop)
            assert len(triangles) == len(loop) - 2
            signed = [face_normal([loop[i] for i in tri])[0] for tri in triangles]
            assert all(area * signed[0] > 0 for area in signed)
            assert sum(signed) == face_normal(loop)[0]
    item.update(vertices={"a": [-1, -1, 0], "b": [1, 1, 0], "c": [-1, 1, 0], "d": [1, -1, 0]},
                faces=[["a", "b", "c", "d"]], free_edges=[["a", "b"], ["b", "c"], ["c", "d"], ["d", "a"]])
    assert problems() == ["parts.10_cover.tent: face 0: loop crosses itself"]


def _ruled_tent(tent):
    ruled = copy.deepcopy(tent)
    ruled["stations"] = {"floor": {"z": 0, "why": "the tent stands on the ground"},
                         "ridge": {"z": 1, "why": "told ridge height"}}
    ruled["symmetry"] = {"middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": "the tent repeats left to right"},
                         "pole": {"axis": [0, 0], "why": "the centre pole"}}
    ruled["parts"]["10_cover"]["items"][0]["depth"] = [
        {"z": "floor", "corners": ["a", "b"], "why": "pegged to the ground"},
        {"y": -1, "corners": ["a", "b"], "why": "the front edge lies on the plot line"},
        {"turn": {"c": "a"}, "deg": 180, "about": "pole", "why": "the far corner repeats the near one"},
        {"mirror": {"d": "c"}, "across": "middle", "why": "hidden corner repeats its twin"},
        {"z": "ridge", "corners": ["east"], "why": "told ridge height"},
        {"same_z": "10_cover.tent.east", "corners": ["west"], "why": "the ridge is level"},
        {"on_plane": ["a", "b", "east"], "corners": ["notch"], "chosen": "the notch is cut in the front panel"},
        {"on_line": ["a", [0, -0.7, 0.3]], "corners": ["notch"], "why": "the cut runs from the near corner"},
    ]
    return ruled


def _test_depth_rules(tent, tent_dir):
    ruled = _ruled_tent(tent)
    assert validate_parts(ruled, tent_dir)["ok"], validate_parts(ruled, tent_dir)["problems"]

    def rules(sample):
        return sample["parts"]["10_cover"]["items"][0]["depth"]

    for mutate, message in (
        (lambda s: rules(s)[0].update(corners=["a", "absent"]), "depth[0]: unknown corner 'absent'"),
        (lambda s: rules(s)[5].update(same_z="20_poles.pole.top"), "depth[5]: unknown corner '20_poles.pole.top'"),
        (lambda s: rules(s)[0].update(z="attic"), "depth[0]: unknown station 'attic'"),
        (lambda s: rules(s)[0].update(z=None), "depth[0]: z must be a number or a station name"),
        (lambda s: rules(s)[3].update(across="seam"), "depth[3]: across must name a symmetry plane"),
        (lambda s: rules(s)[2].update(about="seam"), "depth[2]: about must name a symmetry axis"),
        (lambda s: rules(s)[0].pop("why"), "depth[0]: needs a one-line why, or chosen"),
        (lambda s: rules(s)[0].update(chosen="also chosen"), "depth[0]: needs a one-line why, or chosen"),
        (lambda s: rules(s)[6].update(offest=0.1), "depth[6]: unknown keys ['offest']"),
        (lambda s: rules(s)[0].update(x=1), "depth[0]: expected exactly one of"),
        (lambda s: rules(s)[7].update(on_line=["a"]), "depth[7]: on_line takes two corners"),
        (lambda s: rules(s)[3].update(mirror={"d": "d"}), "depth[3]: corner 'd' cannot copy itself"),
        (lambda s: rules(s).append({"same_x": "c", "corners": ["d"], "why": "x"}), "which 10_cover.tent.d is tied to"),
        (lambda s: s["stations"]["floor"].update(z=0.004), "10_cover.tent.a: 4.0 mm off 10_cover.tent.depth[0]"),
        (lambda s: s["stations"].update(eave={"y": 1}), "stations.eave: expected an object with a one-line why"),
        (lambda s: s["symmetry"].update(seam={"normal": [0, 0, 0], "through": [0, 0, 0], "why": "x"}),
         "symmetry.seam: expected a mirror plane"),
        (lambda s: rules(s)[7].update(on_line=["a", "a"]), "depth[7] (on line a, a): its two points coincide"),
    ):
        bad = copy.deepcopy(ruled)
        mutate(bad)
        errors = validate_parts(bad, tent_dir)["problems"]
        assert errors and message in errors[0], (message, errors)
    wrong_axis = copy.deepcopy(ruled)
    rules(wrong_axis)[0].update(z="ridge")
    assert sum("mm off 10_cover.tent.depth[0] (z = ridge)" in e for e in validate_parts(wrong_axis, tent_dir)["problems"]) == 2
    del rules(wrong_axis)[0]["z"]
    rules(wrong_axis)[0]["x"] = "ridge"
    assert "station 'ridge' is a z coordinate, not x" in validate_parts(wrong_axis, tent_dir)["problems"][0]


def _test_depth_reads(tent, tent_dir):
    def problems(*added):
        sample = _ruled_tent(tent)
        sample["parts"]["10_cover"]["items"][0]["depth"] += [dict(rule, why="made-up fact") for rule in added]
        return validate_parts(sample, tent_dir)["problems"]

    assert not problems({"same_z": "west", "corners": ["east"]})
    assert not problems({"y": 0, "corners": ["west"]}, {"same_y": "west", "corners": ["east"]})
    cycle = problems({"same_y": "west", "corners": ["east"]}, {"same_y": "east", "corners": ["west"]})
    assert len(cycle) == 1 and "form a cycle" in cycle[0] and "depth[8]" in cycle[0] and "depth[9]" in cycle[0], cycle
    assert not problems({"mirror": {"c": "d"}, "across": "middle"})


def _test_depth_old_files(tent, tent_dir):
    old = copy.deepcopy(tent)
    old.update(symmetry="bilateral", stations=3)
    assert validate_parts(old, tent_dir)["ok"], validate_parts(old, tent_dir)["problems"]
    old["parts"]["10_cover"]["items"][0]["depth"] = []
    assert validate_parts(old, tent_dir)["problems"] == [
        "stations: expected an object of named entries", "symmetry: expected an object of named entries"]


def _test_depth_one_line(tent, tent_dir):
    for change, message in (
        (lambda s, rules: rules[0].update(why="first\nsecond"), "depth[0]: needs a one-line why"),
        (lambda s, rules: rules[6].update(chosen="first\rsecond"), "depth[6]: needs a one-line why"),
        (lambda s, rules: rules[0].update(why="ends with a break\n"), "depth[0]: needs a one-line why"),
        (lambda s, rules: s["stations"]["floor"].update(why="first\nsecond"),
         "stations.floor: expected an object with a one-line why"),
        (lambda s, rules: s["symmetry"]["pole"].update(why="first\u2028second"),
         "symmetry.pole: expected an object with a one-line why"),
    ):
        bad = _ruled_tent(tent)
        change(bad, bad["parts"]["10_cover"]["items"][0]["depth"])
        errors = validate_parts(bad, tent_dir)["problems"]
        assert errors and message in errors[0], (message, errors)


def _stall(**sheets):
    """Return a made-up blueprint with one section for each named single-face sheet, given as (corners, rules)."""
    box = {"min": [-1, -1, 0], "max": [3, 3, 3]}
    parts = {}
    for name, (corners, rules) in sheets.items():
        loop = list(corners)
        item = dict(id=name, kind="panels", vertices=corners, faces=[loop],
                    free_edges=[list(edge) for edge in zip(loop, loop[1:] + loop[:1])])
        if rules:
            item["depth"] = [dict(rule, why="made-up fact") for rule in rules]
        parts[f"{len(parts) + 1}0_{name}"] = {"envelope": box, "triangle_budget": 8, "items": [item]}
    middle = {"normal": [0, 1, 0], "through": [0, 0.5, 0], "why": "the stall repeats front to back"}
    return {"tolerance": 0.001, "bounds": box, "symmetry": {"middle": middle}, "parts": parts}


TABLE_TOP = {"a": [0, 0, 1], "b": [1, 0, 1], "c": [1, 1, 1], "d": [0, 1, 1]}
TABLE_FACE = ["10_top.top.a", "10_top.top.b", "10_top.top.c"]


def _clothed(hem, **rule):
    cloth = {"hem": hem, "p": [1.03, 0.2, 0.6], "q": [1.03, 0.8, 0.6]}
    return _stall(top=(TABLE_TOP, ()), cloth=(cloth, [dict(rule, corners=["hem"])]))


def _test_off_face():
    def misses(hem, **rule):
        stall = _clothed(hem, **rule)
        assert validate_parts(stall)["ok"], validate_parts(stall)["problems"]
        return [(miss.item, miss.kind, round(1000 * miss.metres, 6))
                for miss in missed_contacts(stall, read_depth(stall), stall["tolerance"])]

    assert misses([1.03, 0.5, 1], on_plane=TABLE_FACE) == [("10_top.top", "face", 30.0)]
    assert misses([1.03, 1.04, 1], on_plane=TABLE_FACE) == [("10_top.top", "face", 50.0)]
    assert misses([0.97, 0.5, 1], on_plane=TABLE_FACE) == []
    assert misses([1.0005, 0.5, 1], on_plane=TABLE_FACE) == []
    assert misses([1.03, 0.5, 1.02], on_plane=TABLE_FACE, offset=0.02) == [("10_top.top", "face", 30.0)]
    assert misses([0.5, 0.5, 1.02], on_plane=TABLE_FACE, offset=0.02) == []
    assert misses([1.04, 0, 1], on_line=TABLE_FACE[:2]) == [("10_top.top", "edge", 40.0)]
    assert misses([0.5, 0, 1], on_line=TABLE_FACE[:2]) == []
    assert misses([1.03, 0.5, 1], on_plane="middle") == []
    assert misses([1.03, 0.5, 1], on_plane=["p", "q", [1.03, 0.5, 0]]) == []
    assert misses([1.03, 0.5, 1], on_plane=[*TABLE_FACE[:2], [1, 1, 1]]) == []


PEG = {"low_l": [0.5, 0.5, 0.95], "low_r": [0.7, 0.5, 0.93], "high_r": [0.7, 0.5, 1.3], "high_l": [0.5, 0.5, 1.3]}
WALL = {"w1": [0.5, -0.5, 0.5], "w2": [0.5, 1.5, 0.5], "w3": [0.5, 1.5, 1.5], "w4": [0.5, -0.5, 1.5]}


def _test_crossings():
    def crossed(**sheets):
        stall = _stall(top=(TABLE_TOP, ()), **{name: (corners, ()) for name, corners in sheets.items()})
        assert validate_parts(stall)["ok"], validate_parts(stall)["problems"]
        return [(found.items, found.count, round(1000 * found.deepest, 6), found.edge)
                for found in crossings(read_sheets(stall), stall["tolerance"])]

    through_table = (("20_peg.peg", "10_top.top"), 2, 70.0, ("low_r", "high_r"))
    assert crossed(peg=PEG) == [through_table], crossed(peg=PEG)
    assert crossed(peg=PEG, wall=WALL) == [(("10_top.top", "30_wall.wall"), 2, 500.0, ("a", "b")), through_table]
    resting = {name: [x, y, max(z, 0.9995)] for name, (x, y, z) in PEG.items()}
    skirt = {"s1": [1, 0, 1], "s2": [1, 1, 1], "s3": [1, 1, 0.5], "s4": [1, 0, 0.5]}
    patch = {"p1": [0.2, 0.2, 1.0005], "p2": [0.4, 0.2, 1.0005], "p3": [0.3, 0.4, 0.9995]}
    far = {"f1": [2, 2, 0.5], "f2": [2.5, 2, 0.5], "f3": [2.5, 2, 2]}
    assert crossed(peg=resting, skirt=skirt, patch=patch, far=far) == []

    walls = {"a1": [0, 0, 0], "a2": [0, 1, 0], "a3": [0, 1, 1], "a4": [0, 0, 1],
             "b1": [0.08, 0, 0], "b2": [0.08, 1, 0], "b3": [0.08, 1, 1], "b4": [0.08, 0, 1]}
    channel = dict(id="channel", kind="panels", vertices=walls,
                   faces=[["a1", "a2", "a3", "a4"], ["a2", "a1", "b1", "b2"], ["b2", "b1", "b4", "b3"]])
    rod = {"r1": [-0.3, 0.5, 0.5], "r2": [0.38, 0.5, 0.5], "r3": [0.38, 0.6, 0.9]}
    pierced = _stall(rod=(rod, ()))
    pierced["parts"]["20_channel"] = {"items": [channel]}
    found, = crossings(read_sheets(pierced), pierced["tolerance"])
    assert (found.items, found.count, found.edge) == (("10_rod.rod", "20_channel.channel"), 4, ("r1", "r2")), found
    assert math.isclose(found.deepest, 0.08), found

    slopes = {"l1": [-1, 0, 0], "l2": [-1, 1, 0], "t1": [0, 0, 1], "t2": [0, 1, 1], "r1": [1, 0, 0.5], "r2": [1, 1, 0.5]}
    steep, shallow = ["l1", "t1", "t2", "l2"], ["t1", "r1", "r2", "t2"]
    lance = {"r1": [-0.2, 0.5, 1.6], "r2": [0.2, 0.5, 0.4], "r3": [0.2, 0.6, 0.4]}
    depths = []
    for faces in ([steep, shallow], [shallow, steep]):
        through = _stall(rod=(lance, ()))
        through["parts"]["20_ridge"] = {"items": [dict(id="ridge", kind="panels", vertices=slopes, faces=faces)]}
        found, = crossings(read_sheets(through), through["tolerance"])
        depths.append(found.deepest)
    assert math.isclose(depths[0], depths[1]) and math.isclose(depths[0], 0.8 / math.sqrt(2)), depths


def _test_contact_notes():
    import subprocess
    import tempfile

    stall = _clothed([1.03, 0.5, 1], on_plane=TABLE_FACE)
    stall["parts"]["30_peg"] = _stall(peg=(PEG, ()))["parts"]["10_peg"]
    listed = ["[off-face] 20_cloth.cloth.hem: 20_cloth.cloth.depth[0] (on plane 10_top.top.a, 10_top.top.b, "
              "10_top.top.c) is off face: the corner lies 30.0 mm from the surface of 10_top.top; name the face it "
              "lands on, or change the rule",
              "[crossing] 30_peg.peg x 10_top.top: 2 crossings, deepest 70.0 mm on edge low_r–high_r"]
    assert validate_parts(stall, report_contacts=True)["notes"][-2:] == listed
    assert validate_parts(stall, report_contacts=True)["ok"]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "parts.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(stall, f)
        plain = subprocess.run([sys.executable, __file__, path], capture_output=True, text=True)
        told = subprocess.run([sys.executable, __file__, path, "--contacts"], capture_output=True, text=True)
    assert plain.returncode == told.returncode == 0 and "[crossing]" not in plain.stdout
    assert "[off-face]" not in plain.stdout, plain.stdout
    assert told.stdout.splitlines() == [*plain.stdout.splitlines()[:-1], *listed, plain.stdout.splitlines()[-1]]


def _test_flat_faces():
    def problems(lift):
        top = {"a": [0, 0, 1], "b": [0.2, 0, 1], "c": [0.2, 0.2, 1], "d": [0, 0.2, 1 + lift]}
        return validate_parts(_stall(top=(top, ())), check_files=False)["problems"]

    assert not problems(0.0001), problems(0.0001)
    twisted = problems(0.0009)
    assert len(twisted) == 1 and "is twisted 0.36°" in twisted[0], twisted


def _rack():
    """Return a made-up blueprint: one folded bracket and the copies that repeat it around a mast."""
    box = {"min": [-1, -1, 0], "max": [1, 1, 1]}
    why = "made-up fact"
    bracket = dict(id="bracket", kind="panels",
                   vertices={"a": [0.2, 0.1, 0], "b": [0.6, 0.1, 0], "c": [0.6, 0.1, 0.5], "d": [0.2, 0.1, 0.5],
                             "e": [0.6, 0.4, 0.5]},
                   faces=[["a", "b", "c", "d"], ["d", "c", "e"]],
                   free_edges=[["a", "b"], ["b", "c"], ["c", "e"], ["e", "d"], ["d", "a"]], thickness=0.002)
    copies = [dict(id="right_back", kind="panels", mirror="10_frame.right", across="cross", why=why),
              dict(id="right", kind="panels", mirror="10_frame.bracket", across="middle", why=why),
              *(dict(id=f"quarter_{turns}", kind="panels", turn=f"10_frame.{source}", deg=90, about="mast", why=why)
                for turns, source in enumerate(("bracket", "quarter_1", "quarter_2", "quarter_3"), 1))]
    return {"tolerance": 0.001, "bounds": box,
            "symmetry": {"middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": why},
                         "cross": {"normal": [0, 1, 0], "through": [0, 0, 0], "why": why},
                         "mast": {"axis": [0, 0], "why": why}},
            "parts": {"10_frame": {"envelope": box, "triangle_budget": 32, "items": [*copies, bracket]}}}


def _test_copies():
    rack = _rack()
    filed = copy.deepcopy(rack)
    result = validate_parts(rack, report_folds=True)
    assert result["ok"] and rack == filed, result["problems"]
    folds = dict(note.removeprefix("[fold] 10_frame.").split(": ") for note in result["notes"] if "[fold]" in note)
    assert len(folds) == 7 and set(folds.values()) == {"c–d 90.0° mountain"}, folds

    sheets, problems = expand_copies(rack)
    found = {item["id"]: item for item in sheets["parts"]["10_frame"]["items"]}
    bracket, right, right_back = found["bracket"], found["right"], found["right_back"]
    assert not problems and list(found) == [item["id"] for item in rack["parts"]["10_frame"]["items"]]
    assert right["faces"] == [loop[::-1] for loop in bracket["faces"]] and right_back["faces"] == bracket["faces"]
    assert right["vertices"]["e"] == [-0.6, 0.4, 0.5] and right_back["vertices"]["e"] == [-0.6, -0.4, 0.5]
    assert face_normal([right["vertices"][n] for n in right["faces"][0]])[1] < 0, "the wall still faces outward"
    assert right["free_edges"] == bracket["free_edges"] and right["thickness"] == 0.002
    assert right["inferred"] == list("abcde") and right["copy_of"] == "10_frame.bracket"

    def apart(first, second):
        return max(math.dist(found[first]["vertices"][n], found[second]["vertices"][n]) for n in "abcde")

    assert apart("quarter_2", "right_back") < 1e-12 and found["quarter_2"]["faces"] == right_back["faces"]
    assert apart("quarter_4", "bracket") < 1e-12 and found["quarter_4"]["faces"] == bracket["faces"]
    assert 0.5 < apart("quarter_1", "bracket") and 0.5 < apart("quarter_3", "quarter_1")

    depth = read_depth(sheets)
    assert not depth.problems and len(depth.links) == 30 and all(link.rule.copied for link in depth.links)
    tie = next(link for link in depth.links if link.corner == "10_frame.right_back.e")
    assert (tie.source, tie.rule.name, tie.label) == (
        "10_frame.right.e", "10_frame.right_back", "mirror of 10_frame.right.e across cross"), tie
    assert len(read_sheets(sheets)) == 7

    def problems(change, item="right"):
        bad = copy.deepcopy(rack)
        change(next(i for i in bad["parts"]["10_frame"]["items"] if i["id"] == item), bad)
        return validate_parts(bad)["problems"]

    right_is = "parts.10_frame.right: "
    for change, message in (
        (lambda i, b: i.update(mirror="10_frame.braket"),
         right_is + "mirror names '10_frame.braket', which is no panels item: name the sheet it copies as "
                    "<section>.<item id>"),
        (lambda i, b: i.update(across="seam"),
         right_is + "across names 'seam', which is no mirror plane: add it to symmetry (normal, through, why) or "
                    "name one of cross, middle"),
        (lambda i, b: i.update(vertices={"a": [0, 0, 0]}, faces=[]),
         right_is + "a copy takes everything but its id from 10_frame.bracket: remove faces, vertices, or drop "
                    "mirror and state the sheet in full"),
        (lambda i, b: i.update(depth=[{"z": 0, "corners": ["a"], "why": "x"}]),
         right_is + "a copy takes everything but its id from 10_frame.bracket: remove depth"),
        (lambda i, b: i.update(thickness=0.004, inferred=["a"]),
         right_is + "a copy takes everything but its id from 10_frame.bracket: remove inferred, thickness"),
        (lambda i, b: i.update(turn="10_frame.bracket", deg=90, about="mast"),
         right_is + "a copy states one of mirror or turn, not both"),
        (lambda i, b: i.pop("why"), right_is + "a copy needs a one-line why saying what makes the part repeat"),
        (lambda i, b: i.pop("across"), right_is + "across names None, which is no mirror plane"),
        (lambda i, b: i.update(mirror="10_frame.right"), right_is + "copies itself"),
    ):
        found_problems = problems(change)
        assert found_problems and found_problems[0].startswith(message), (message, found_problems)
    lost = problems(lambda i, b: i.update(mirror="10_frame.braket"))
    assert lost[1] == ("parts.10_frame.right_back: its source 10_frame.right does not expand: fix that copy "
                       "first"), lost
    for change, message in (
        (lambda i, b: i.update(about="seam"), "about names 'seam', which is no turning axis: add it to symmetry "
                                              "(axis: [x, y], why), name one of mast, or give [x, y]"),
        (lambda i, b: i.update(deg="quarter"), "deg must be the turn in degrees, counter-clockwise seen from above"),
    ):
        turned = problems(change, "quarter_1")
        assert turned[0] == "parts.10_frame.quarter_1: " + message, turned
    assert not problems(lambda i, b: i.update(about=[0, 0]), "quarter_1")
    loop = problems(lambda i, b: i.update(turn="10_frame.quarter_4"), "quarter_1")
    assert loop == ["parts.10_frame.quarter_1: copies form a loop (10_frame.quarter_1 → 10_frame.quarter_4 → "
                    "10_frame.quarter_3 → 10_frame.quarter_2 → 10_frame.quarter_1): one of them must state its own "
                    "vertices and faces"], loop
    forged = problems(lambda i, b: i.update(copy_of="10_frame.right"), "bracket")
    assert forged[0] == ("parts.10_frame.bracket: copy_of is written by the tools: remove it, and declare a copy "
                         "with mirror or turn"), forged
    nameless = problems(lambda i, b: i.pop("id"))
    assert nameless[0] == "parts.10_frame.items[1]: a copy needs an id of its own", nameless
    outside = problems(lambda i, b: b["parts"]["10_frame"]["envelope"].update(min=[0, -1, 0]))
    assert "parts.10_frame.right: a: vertex outside section envelope" in outside, outside
    plain = copy.deepcopy(rack)
    plain.update(symmetry="bilateral")
    plain["parts"]["10_frame"]["items"] = [bracket]
    assert expand_copies(plain) == (plain, []) and validate_parts(plain)["ok"]


def run_self_test() -> int:
    fp = _fixture_path()
    with open(fp, encoding="utf-8") as f:
        good = json.load(f)
    res = validate_parts(good, os.path.dirname(fp), check_files=True)
    assert res["ok"], f"Fixture should pass, got: {res['problems']}"

    tent_dir = os.path.join(os.path.dirname(fp), "..", "tent")
    with open(os.path.join(tent_dir, "parts.json"), encoding="utf-8") as f:
        tent = json.load(f)
    assert validate_parts(tent, tent_dir)["ok"]
    _test_panel_geometry(tent, tent_dir)
    _test_depth_rules(tent, tent_dir)
    _test_depth_reads(tent, tent_dir)
    _test_depth_old_files(tent, tent_dir)
    _test_depth_one_line(tent, tent_dir)
    _test_flat_faces()
    _test_off_face()
    _test_crossings()
    _test_contact_notes()
    _test_copies()

    def add_third_face(panel):
        panel["faces"].append(["b", "east", "d"])
        panel["free_edges"].extend([["east", "d"], ["d", "b"]])

    def flatten_triangle(panel):
        panel.update(vertices={"a": [0, 0, 0], "b": [0, 0, 0.5], "c": [0, 0, 1]},
                     faces=[["a", "b", "c"]], free_edges=[["a", "b"], ["b", "c"], ["c", "a"]], inferred=[])

    for mutate, message in (
        (lambda p: p["faces"].append(["a", "b", "absent"]), "undeclared vertices"),
        (lambda p: p["faces"].append(["a", "b", "a"]), "fewer than three"),
        (flatten_triangle, "no area"),
        (lambda p: p["vertices"].update(notch=[0, -0.6, 0.3]), "not planar"),
        (add_third_face, "used by 3 faces"),
        (lambda p: p["free_edges"].pop(), "open edge missing"),
        (lambda p: p["free_edges"].append(["b", "east"]), "declared free edge is not open"),
        (lambda p: p["vertices"].update(spare=[0, 0, 0]), "spare: unused"),
        (lambda p: p["vertices"].update(west=[-1.01, 0, 1]), "west: vertex outside"),
        (lambda p: p["inferred"].append("absent"), "inferred: undeclared vertex"),
    ):
        bad = copy.deepcopy(tent)
        mutate(bad["parts"]["10_cover"]["items"][0])
        errors = validate_parts(bad, tent_dir)["problems"]
        assert len(errors) == 1 and message in errors[0], (message, errors)
    misspelt = copy.deepcopy(tent)
    misspelt["parts"]["10_cover"]["items"][0]["kind"] = "panel"
    assert any("unknown kind 'panel'" in e for e in validate_parts(misspelt, tent_dir)["problems"])
    mixed = copy.deepcopy(tent)
    mixed["parts"]["10_cover"]["items"].append({"id": "poles"})
    assert any("missing builder" in e for e in validate_parts(mixed, tent_dir)["problems"])

    # Negative tests: every contract rule must fire explicitly
    cases = []

    c = copy.deepcopy(good)
    c["parts"] = {}
    cases.append(("empty_parts", c, "parts"))

    c = copy.deepcopy(good)
    del c["parts"]["10_base"]["triangle_budget"]
    cases.append(("missing_budget", c, "triangle_budget"))

    c = copy.deepcopy(good)
    c["parts"]["99_bad"] = c["parts"].pop("20_arch")
    cases.append(("invalid_section_id", c, "invalid section ID"))

    c = copy.deepcopy(good)
    c["sockets"]["socket_keystone_emblem"]["host_section"] = "20_missing"
    cases.append(("unknown_socket_host", c, "host_section"))

    c = copy.deepcopy(good)
    c["parts"]["20_arch"]["envelope"]["min"][2] = 3.0
    cases.append(("attachment_gap", c, "envelopes do not meet"))

    c = copy.deepcopy(good)
    c["clearances"]["bad_slope"] = {"x": [0.0, 1.0], "slope_y": [2.0, 1.0], "z_at_y0": [0.0, 2.0], "z_at_y1": [0.0, 2.0]}
    cases.append(("inverted_slope", c, "inverted range"))

    c = copy.deepcopy(good)
    c["shading"] = {"weighted_normals": "yes"}
    cases.append(("bad_shading_flag", c, "shading.weighted_normals"))

    c = copy.deepcopy(good)
    c["nav"] = {
        "cell": 0.25,
        "layers": {"floor": {"zone": "main", "rect": [-1.0, -1.0, 1.0, 1.0]}},
        "hazards": {"pit": {"kind": "pit", "layer": "missing_layer", "circle": [0.0, 0.0, 0.5]}},
    }
    cases.append(("bad_nav_hazard_layer", c, "unknown layer"))

    paper_manifest = copy.deepcopy(good)
    paper_manifest["papers"] = {"linen": {"base_color": [0.1, 0.5, 1]}}
    for spec in paper_manifest["parts"].values():
        spec.update(paper="linen", paper_overrides={"inset": "linen"})
    assert validate_parts(paper_manifest, check_files=False)["ok"]
    for key, invalid in (
        ("papers", {}), ("papers", {"linen": {"base_color": [True, 0, 0]}}),
        ("papers", {"linen": {"base_color": [1.1, 0, 0]}}), ("papers", {"linen": {}}),
        ("paper", "missing"), ("paper_overrides", []), ("paper_overrides", {"inset": "missing"}),
    ):
        c = copy.deepcopy(paper_manifest)
        (c if key == "papers" else c["parts"]["10_base"])[key] = invalid
        cases.append((f"invalid_{key}", c, key))
    c = copy.deepcopy(paper_manifest)
    del c["papers"]
    cases.append(("undeclared_papers", c, "require a papers declaration"))

    # Positive test with valid shading + nav
    valid_nav = copy.deepcopy(good)
    valid_nav["shading"] = {"weighted_normals": True}
    valid_nav["nav"] = {
        "agent": {"radius": 0.3, "height": 1.75, "max_step": 0.35},
        "cell": 0.25,
        "layers": {"threshold": {"zone": "gate", "rect": [-1.0, -0.5, 1.0, 0.5], "z_band": [-0.2, 1.0]}},
        "hazards": {},
        "obstacles": {},
    }
    r_nav = validate_parts(valid_nav, project_dir=None, check_files=False)
    assert r_nav["ok"], f"Valid nav manifest failed: {r_nav['problems']}"

    for name, payload, expected_substr in cases:
        r = validate_parts(payload, project_dir=None, check_files=False)
        assert not r["ok"], f"Case {name} unexpectedly passed"
        joined = " | ".join(r["problems"])
        assert expected_substr in joined, f"Case {name} missing '{expected_substr}' in: {joined}"

    print(f"[test] check_parts.py PASS (legacy, panel and depth-rule preflight, {len(cases)} legacy negative cases)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a blueprint-3d parts.json manifest before building in Blender.")
    ap.add_argument("parts_json", nargs="?", help="Path to parts.json (or project directory containing parts.json)")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--skip-files", action="store_true", help="Validate JSON schema only without checking parts/*.py files")
    ap.add_argument("--folds", action="store_true", help="Report the angle and direction of every crease")
    ap.add_argument("--contacts", action="store_true",
                    help="List corners that lie off the item their plane or line rule names, and the sheets whose "
                         "edges pass through one another, deepest first (advisory: never fails)")
    ap.add_argument("--example", action="store_true", help="Print the minimal valid example parts.json and validate it")
    ap.add_argument("--test", action="store_true", help="Run offline self-test suite")
    args = ap.parse_args()

    if args.test:
        return run_self_test()

    if args.example:
        fp = _fixture_path()
        text = open(fp, encoding="utf-8").read()
        res = validate_parts(json.loads(text), os.path.dirname(fp), check_files=True)
        assert res["ok"], f"Example fixture invalid: {res['problems']}"
        print(text)
        return 0

    if not args.parts_json:
        ap.error("provide a path to parts.json (or --example / --test)")

    path = os.path.abspath(args.parts_json)
    if os.path.isdir(path):
        path = os.path.join(path, "parts.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    res = validate_parts(data, os.path.dirname(path), check_files=not args.skip_files, report_folds=args.folds,
                         report_contacts=args.contacts)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        for n in res["notes"]:
            print(n)
        for p in res["problems"]:
            print(f"[problem] {p}")
        st = res["stats"]
        print(
            f"[check_parts] sections {st['sections']}; shared_envelopes {st['shared_envelope_pairs']}; "
            f"clearances {st['clearances']}; sockets {st['sockets']}; problems {st['problems']}"
        )
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
