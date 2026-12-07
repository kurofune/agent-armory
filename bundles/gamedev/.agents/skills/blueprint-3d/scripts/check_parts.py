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
import argparse
import copy
import json
import math
import os
import re
import sys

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


def validate_parts(data: dict, project_dir: str | None = None, check_files: bool = True) -> dict:
    problems: list[str] = []
    notes: list[str] = []

    if not isinstance(data, dict):
        return {"ok": False, "problems": ["parts.json root must be a JSON object"], "notes": [], "stats": {}}

    tol = data.get("tolerance", 0.01)
    if not isinstance(tol, (int, float)) or not math.isfinite(float(tol)) or float(tol) <= 0.0:
        problems.append(f"tolerance: must be a positive finite number, got {tol!r}")
        tol = 0.01
    else:
        tol = float(tol)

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

        if check_files and project_dir is not None:
            sec_file = os.path.join(project_dir, "parts", f"{sec}.py")
            if not os.path.isfile(sec_file):
                problems.append(f"parts.{sec}: missing builder script parts/{sec}.py")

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


def run_self_test() -> int:
    fp = _fixture_path()
    with open(fp, encoding="utf-8") as f:
        good = json.load(f)
    res = validate_parts(good, os.path.dirname(fp), check_files=True)
    assert res["ok"], f"Fixture should pass, got: {res['problems']}"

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

    print(f"[test] check_parts.py PASS (1 positive fixture + {len(cases)} negative cases)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a blueprint-3d parts.json manifest before building in Blender.")
    ap.add_argument("parts_json", nargs="?", help="Path to parts.json (or project directory containing parts.json)")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--skip-files", action="store_true", help="Validate JSON schema only without checking parts/*.py files")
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

    res = validate_parts(data, os.path.dirname(path), check_files=not args.skip_files)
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
