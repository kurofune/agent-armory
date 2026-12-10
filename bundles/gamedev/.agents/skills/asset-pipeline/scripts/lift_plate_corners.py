#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Turn one picture's pixel marks into 3D corners through a blueprint's depth rules.

A picture drawn with no perspective gives each marked corner a line of sight. The blueprint's `depth` rules say
what fixes the corner along it. This tool fits the view file's camera, meets each line of sight with its rules
in dependency order, and either checks the corners the blueprint holds or writes the lifted ones into it.

  uv run lift_plate_corners.py parts.json view.json            check: one row per corner, exit 1 on a fault
  uv run lift_plate_corners.py parts.json view.json --write    write the lifted corners when the check passes
"""
import argparse
import copy
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation

from check_plate_landmarks import _camera, camera_spread, depth_sources, fit_camera
from lib.corner_lift import lift_blueprint, place_corners
from lib.panel_copies import expanded


def dump_blueprint(value, depth=0):
    """Serialize a blueprint with two-space indents, keeping each list of plain values on one line."""
    pad = "  " * depth
    if isinstance(value, dict) and value:
        body = ",\n".join(f"{pad}  {json.dumps(key, ensure_ascii=False)}: {dump_blueprint(item, depth + 1)}"
                          for key, item in value.items())
        return f"{{\n{body}\n{pad}}}"
    if isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
        body = ",\n".join(f"{pad}  {dump_blueprint(item, depth + 1)}" for item in value)
        return f"[\n{body}\n{pad}]"
    return json.dumps(value, ensure_ascii=False)


def run(blueprint_path, view_path, out_path=None, require_sources=False):
    """Check a blueprint against one view; with `out_path`, check the lifted corners and write them there.

    Everything is read, lifted and checked before the file is touched, and it is replaced whole only when the
    check passes. A copy stays the one line the file states: only the sheets that hold corners are written, and
    the copies follow them. Returns the lines to print and whether the check failed.
    """
    filed = json.loads(blueprint_path.read_text())
    view = json.loads(view_path.read_text())
    camera = fit_camera(view["landmarks"])
    if not out_path:
        table, failures = depth_sources(expanded(filed), view, camera, require_sources)
        return [*table, *failures], bool(failures)
    lifted = lift_blueprint(expanded(filed), view, camera)
    if lifted.failures:
        return [*lifted.failures, "Nothing written."], True
    changed = place_corners(filed, lifted)
    table, failures = depth_sources(expanded(filed), view, camera, require_sources)
    if failures:
        return [*table, *failures, "Nothing written."], True
    scratch = out_path.with_name(out_path.name + ".tmp")
    scratch.write_text(dump_blueprint(filed) + "\n")
    os.replace(scratch, out_path)
    return [f"Wrote {changed} changed corners to {out_path}", *table], False


MISFILED = 0.05
TOP, TILTED = [[1, 0, 0], [0, 1, 0]], [[0.8, -0.6, 0], [0.36, 0.48, -0.8]]


def _test_kiosk():
    truth = {
        "10_base.plinth": {"a": [-0.5, -0.4, 0], "b": [0.5, -0.4, 0], "c": [0.5, 0.4, 0], "d": [-0.5, 0.4, 0],
                           "a1": [-0.4, -0.3, 0.6], "b1": [0.4, -0.3, 0.6], "c1": [0.4, 0.3, 0.6],
                           "d1": [-0.4, 0.3, 0.6]},
        "20_roof.roof": {"eave_a": [-0.4, -0.3, 0.6], "eave_b": [0.4, -0.3, 0.6], "eave_c": [0.4, 0.3, 0.6],
                         "eave_d": [-0.4, 0.3, 0.6], "ridge_l": [-0.4, 0, 1], "ridge_r": [0.4, 0, 1],
                         "finial": [0.2, 0, 1], "flag": [0.1, -0.2, 1.2], "pennant": [0.3, -0.1, 1.2],
                         "loose": [0.3, 0.2, 0.9], "hang": [0.1, 0.25, 0.9], "horn_l": [-0.2, 0.1, 1.1],
                         "horn_r": [0.2, 0.1, 1.1], "vane": [-0.1, 0.2, 1.1]},
    }
    hidden = {"10_base.plinth.d", "10_base.plinth.d1", "20_roof.roof.eave_d", "20_roof.roof.vane"}
    why = "made-up fact"
    depth = {
        "10_base.plinth": [
            {"z": "floor", "corners": ["a", "b"], "why": why},
            {"x": 0.5, "corners": ["c"], "why": why},
            {"mirror": {"d": "c"}, "across": "middle", "why": why},
            {"y": -0.3, "corners": ["a1"], "why": why},
            {"same_z": "a1", "corners": ["b1"], "why": why},
            {"on_plane": ["a1", "b1", [0, 0, 0.6]], "corners": ["c1"], "why": why},
            {"turn": {"d1": "b1"}, "deg": 180, "about": [0, 0], "why": why},
        ],
        "20_roof.roof": [
            {"joins": {f"eave_{n}": f"10_base.plinth.{n}1" for n in "abcd"}, "why": why},
            {"on_plane": "middle", "offset": 0.4, "corners": ["ridge_r"], "why": why},
            {"mirror": {"ridge_l": "ridge_r"}, "across": "middle", "why": why},
            {"on_line": ["ridge_l", "ridge_r"], "corners": ["finial"], "why": why},
            {"y": -0.2, "corners": ["flag"], "chosen": "hangs free: set over the eave"},
            {"same_z": "flag", "corners": ["pennant"], "why": why},
            {"same_z": "loose", "corners": ["hang"], "why": why},
            {"mirror": {"horn_l": "horn_r"}, "across": "middle", "why": why},
            {"turn": {"vane": "horn_r"}, "deg": 90, "about": "mast", "why": why},
        ],
    }
    unruled = {"loose"}
    blueprint = {
        "tolerance": 0.001,
        "stations": {"floor": {"z": 0, "why": why}},
        "symmetry": {"middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": why},
                     "mast": {"axis": [0, 0], "why": why}},
        "parts": {},
    }
    for name, corners in truth.items():
        section, item = name.split(".")
        vertices = {n: list(p) if n in unruled else [x + MISFILED for x in p] for n, p in corners.items()}
        blueprint["parts"][section] = {"items": [dict(id=item, kind="panels", vertices=vertices, faces=[list(corners)],
                                                     depth=depth[name])]}
    camera = _camera(np.array([*Rotation.from_euler("zx", [35, 65], degrees=True).as_rotvec(), 300, 400, 500]))
    anchors = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1], "far": [1, -1, 1]}
    view = {
        "image": "plate.png", "tolerance_px": 3, "uncertain_tolerance_px": 9,
        "landmarks": {n: dict(point=p, pixel=(camera @ [*p, 1]).tolist(), use="fit") for n, p in anchors.items()},
        "observed": {f"{name}.{n}": {"pixel": (camera @ [*p, 1]).tolist()}
                     for name, corners in truth.items() for n, p in corners.items() if f"{name}.{n}" not in hidden},
    }
    view["observed"]["20_roof.roof.flag"]["uncertain"] = True
    flat = {f"{name}.{n}": np.array(p, float) for name, corners in truth.items() for n, p in corners.items()}
    return blueprint, view, camera, flat


def _test_rules(blueprint, view, camera, truth):
    lifted = lift_blueprint(blueprint, view, camera)
    assert not lifted.failures and not lifted.weak, (lifted.failures, lifted.weak)
    found = {source.corner: source for source in lifted.sources}
    for name, source in found.items():
        expected = np.array(blueprint["parts"]["20_roof"]["items"][0]["vertices"]["loose"]) if name.endswith(
            ".loose") else truth[name]
        assert np.allclose(source.point, expected, atol=1e-9), (name, source.point, expected)
    kinds = {name.split(".")[2]: source.source for name, source in found.items()}
    assert {kinds[n] for n in ("a", "c", "d", "d1", "eave_d", "finial", "ridge_l", "horn_l", "vane")} == {"fixed"}
    assert kinds["flag"] == kinds["pennant"] == "chosen" and kinds["loose"] == kinds["hang"] == "unstated", kinds
    assert not found["10_base.plinth.d"].marked and "mirror of c" in found["10_base.plinth.d"].rules
    assert found["20_roof.roof.horn_r"].rules == "tied to horn_l", found["20_roof.roof.horn_r"]

    forward = np.cross(camera[0, :3], camera[1, :3])
    forward /= np.linalg.norm(forward)
    floor = found["10_base.plinth.a"]
    tilt = abs(forward[2]) / math.hypot(*forward[:2])
    assert math.isclose(floor.spread_mm, 1000 * 1.5 / (300 * tilt), rel_tol=1e-6), floor
    assert math.isclose(floor.shallow_deg, math.degrees(math.atan(tilt)), rel_tol=1e-9) and floor.shallow_deg < 30
    assert found["20_roof.roof.flag"].spread_mm > found["20_roof.roof.finial"].spread_mm > 0
    assert found["10_base.plinth.b1"].spread_mm > found["10_base.plinth.a1"].spread_mm
    return lifted, floor


def _test_sight(blueprint, view, camera, truth, floor):
    forward = np.cross(camera[0, :3], camera[1, :3])
    forward /= np.linalg.norm(forward)
    across = np.cross(forward, [0, 0, 1])
    across /= np.linalg.norm(across)
    spot = truth["20_roof.roof.loose"]
    for lean, expected in ((10, "shallow 10°"), (0, "20_roof.roof.loose: nothing fixes the depth: ")):
        normal = np.cross(across, forward) * math.cos(math.radians(lean)) + forward * math.sin(math.radians(lean))
        plane = [(spot + step).tolist() for step in (0 * across, across, np.cross(normal, across))]
        sample = copy.deepcopy(blueprint)
        sample["parts"]["20_roof"]["items"][0]["depth"].append({"on_plane": plane, "corners": ["loose"], "why": "x"})
        lines, failures = depth_sources(sample, view, camera)
        assert any(expected in line for line in lines + failures), (expected, lines, failures)
        assert bool(failures) == (lean == 0), failures

    modes = camera_spread(view["landmarks"], camera, 1.5)
    reported = next(s for s in lift_blueprint(blueprint, view, camera, modes).sources if s.corner == floor.corner)
    random = np.random.default_rng(7)
    errors = []
    for _ in range(200):
        noisy = copy.deepcopy(view)
        for mark in (*noisy["landmarks"].values(), *noisy["observed"].values()):
            mark["pixel"] = (np.array(mark["pixel"]) + random.normal(0, 1.5, 2)).tolist()
        again = lift_blueprint(blueprint, noisy, fit_camera(noisy["landmarks"])).sources
        errors.append(forward @ (next(s for s in again if s.corner == floor.corner).point - truth[floor.corner]))
    assert 0.75 < 1000 * np.std(errors) / reported.spread_mm < 1.25, (np.std(errors), reported.spread_mm)
    assert reported.spread_mm > floor.spread_mm


def _test_faults(blueprint, view, camera):
    def faults(change):
        sample = copy.deepcopy(blueprint)
        change(sample, sample["parts"]["10_base"]["items"][0], sample["parts"]["20_roof"]["items"][0])
        return depth_sources(sample, view, camera)[1]

    clash = faults(lambda b, base, roof: base["depth"].append({"z": 0.3, "corners": ["a"], "why": "x"}))
    assert clash == ["10_base.plinth.a: rules clash by 150.0 mm: 10_base.plinth.depth[0] (z = floor), "
                     "10_base.plinth.depth[7] (z = 0.3)",
                     "10_base.plinth.a: 300.0 mm off 10_base.plinth.depth[7] (z = 0.3)"], clash
    cycle = faults(lambda b, base, roof: base["depth"].append({"same_z": "b1", "corners": ["a1"], "why": "x"}))
    assert len(cycle) == 1 and "form a cycle" in cycle[0] and "depth[4]" in cycle[0] and "depth[7]" in cycle[0], cycle
    tied = faults(lambda b, base, roof: base["depth"].append({"same_z": "d", "corners": ["c"], "why": "x"}))
    assert "which 10_base.plinth.c is tied to" in tied[0], tied

    def mirror_twice(b, base, roof):
        b["symmetry"]["offside"] = {"normal": [1, 0, 0], "through": [0.1, 0, 0], "why": "x"}
        roof["depth"].append({"mirror": {"horn_l": "horn_r"}, "across": "offside", "why": "x"})

    twice = faults(mirror_twice)
    assert any("rules clash by 200.0 mm: 20_roof.roof.depth[9] (mirror of horn_r across offside)" in fault
               for fault in twice), twice
    line = faults(lambda b, base, roof: roof["depth"].append({"on_line": ["loose", "loose"], "corners": ["hang"],
                                                              "why": "x"}))
    assert any("its two points coincide" in fault for fault in line), line
    for change, message in (
        (lambda b, base, roof: base["depth"][0].update(corners=["absent"]), "unknown corner 'absent'"),
        (lambda b, base, roof: base["depth"][0].update(z="attic"), "unknown station 'attic'"),
        (lambda b, base, roof: base["depth"][2].update(across="edge"), "across must name a symmetry plane"),
        (lambda b, base, roof: base["depth"][0].pop("why"), "needs a one-line why"),
        (lambda b, base, roof: b["stations"]["floor"].update(x=1), "stations.floor"),
    ):
        found = faults(change)
        assert message in found[0], (message, found)


def _test_files(blueprint, view, truth):
    with tempfile.TemporaryDirectory() as tmp:
        parts, marks = Path(tmp) / "parts.json", Path(tmp) / "view.json"
        parts.write_text(json.dumps(blueprint))
        marks.write_text(json.dumps(view))
        command = [sys.executable, __file__, str(parts), str(marks)]
        before = subprocess.run(command, capture_output=True, text=True)
        assert before.returncode == 1 and "10_base.plinth.a: 50.0 mm off 10_base.plinth.depth[0] (z = floor)" in \
            before.stdout, before.stdout
        wrote = subprocess.run(command + ["--write"], capture_output=True, text=True)
        assert wrote.returncode == 0 and "Wrote 21 changed corners" in wrote.stdout, wrote.stdout + wrote.stderr
        assert "Depth: 18 measured corners: 14 fixed, 2 chosen, 2 unstated; " in wrote.stdout, wrote.stdout
        assert "4 corners not in the picture: 4 fixed, 0 chosen, 0 unstated." in wrote.stdout, wrote.stdout
        written = json.loads(parts.read_text())
        assert written == json.loads(dump_blueprint(written)) and '"a": [-0.5, -0.4, 0.0]' in parts.read_text()
        for name, point in truth.items():
            section, item, corner = name.split(".")
            filed = written["parts"][section]["items"][0]["vertices"][corner]
            assert corner == "loose" or np.allclose(filed, point, atol=1e-8), (name, filed)
        again = subprocess.run(command + ["--write"], capture_output=True, text=True)
        assert again.returncode == 0 and "Wrote 0 changed corners" in again.stdout, again.stdout
        strict = subprocess.run(command + ["--require-sources"], capture_output=True, text=True)
        assert strict.returncode == 1 and strict.stdout.count("measured corner with no depth source") == 2
        written["parts"]["10_base"]["items"][0]["depth"].append({"z": 0.3, "corners": ["a"], "why": "x"})
        parts.write_text(json.dumps(written))
        refused = subprocess.run(command + ["--write"], capture_output=True, text=True)
        assert refused.returncode == 1 and "Nothing written." in refused.stdout, refused.stdout
        assert json.loads(parts.read_text()) == written
        del written["parts"]["10_base"]["items"][0]["depth"][-1]
        written["parts"]["10_base"]["items"][0]["vertices"]["a"][2] = MISFILED
        parts.write_text(json.dumps(written))
        unsourced = subprocess.run(command + ["--write", "--require-sources"], capture_output=True, text=True)
        assert unsourced.returncode == 1 and unsourced.stdout.endswith("Nothing written.\n"), unsourced.stdout
        assert unsourced.stdout.count("measured corner with no depth source") == 2, unsourced.stdout
        assert json.loads(parts.read_text()) == written and set(Path(tmp).iterdir()) == {parts, marks}
        written["parts"]["10_base"]["items"][0]["vertices"]["a"][2] = 0.0
        for item in (i for spec in written["parts"].values() for i in spec["items"]):
            del item["depth"]
        parts.write_text(json.dumps(written))
        plain = subprocess.run(command, capture_output=True, text=True)
        assert plain.returncode == 0 and plain.stdout == (
            "Depth: 18 measured corners: 0 fixed, 0 chosen, 18 unstated (the blueprint states no depth rules)\n")


def _sheet(vertices, depth):
    why = "made-up fact"
    return {"tolerance": 0.001,
            "symmetry": {"middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": why},
                         "mast": {"axis": [0, 0], "why": why}},
            "parts": {"10_body": {"items": [dict(id="sheet", kind="panels", vertices=vertices, faces=[],
                                                depth=[dict(rule, why=why) for rule in depth])]}}}


def _seen(blueprint, axes, hidden=(), truth=None, prefix="10_body.sheet"):
    camera = np.column_stack([200 * np.array(axes, float), [400, 400]])
    corners = truth or blueprint["parts"]["10_body"]["items"][0]["vertices"]
    cube = [[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    view = {"image": "plate.png", "tolerance_px": 3, "uncertain_tolerance_px": 9,
            "landmarks": {f"cube{i}": dict(point=p, pixel=(camera @ [*p, 1]).tolist(), use="fit")
                          for i, p in enumerate(cube)},
            "observed": {f"{prefix}.{n}": {"pixel": (camera @ [*p, 1]).tolist()}
                         for n, p in corners.items() if n not in hidden}}
    return view, camera


def _by_corner(lifted):
    return {source.corner.removeprefix("10_body.sheet."): source for source in lifted.sources}


def _reversed_keys(value):
    if isinstance(value, dict):
        return {key: _reversed_keys(item) for key, item in reversed(value.items())}
    return value


def _test_free_depth():
    mirror = [{"mirror": {"m": "s"}, "across": "middle"}]
    filed = {"m": [-1, 1, 0.9], "s": [1, 1, 0.3]}
    view, camera = _seen(_sheet(filed, mirror), TOP)
    for blueprint, marks in ((_sheet(filed, mirror), view), (_reversed_keys(_sheet(filed, mirror)), view),
                             (_sheet(filed, mirror), _reversed_keys(view))):
        lifted = lift_blueprint(blueprint, marks, camera)
        assert lifted.failures == (
            "10_body.sheet.m, 10_body.sheet.s: nothing fixes the depth: 10_body.sheet.depth[0] "
            "(mirror of s across middle) leaves the line of sight free",), lifted.failures
    level = {"m": [-1, 1, 0.5], "s": [1, 1, 0.5]}
    pair = _by_corner(lift_blueprint(_sheet(filed, mirror), *_seen(_sheet(filed, mirror), TILTED, truth=level)))
    assert all(pair[n].source == "fixed" and np.allclose(pair[n].point, level[n], atol=1e-9) for n in level), pair
    for blueprint in (_sheet(filed, mirror), _reversed_keys(_sheet(filed, mirror))):
        alone = lift_blueprint(blueprint, *_seen(blueprint, TOP, hidden="m"))
        found = _by_corner(alone)
        assert not alone.failures and {source.source for source in alone.sources} == {"unstated"}, alone
        assert np.allclose(found["s"].point, filed["s"]) and np.allclose(found["m"].point, [-1, 1, 0.3]), found
    joined = _sheet({"p": [0.2, 0.1, 0.4], "q": [0.2, 0.1, 0.4]}, [{"joins": {"q": "p"}}])
    same = lift_blueprint(joined, *_seen(joined, TOP))
    assert not same.failures and all(s.source == "unstated" and s.moved_mm == 0 for s in same.sources), same

    blueprint, marks, camera, _ = _test_kiosk()
    plain = {s.corner: s for s in lift_blueprint(blueprint, marks, camera).sources}
    turned = {s.corner: s for s in lift_blueprint(_reversed_keys(blueprint), _reversed_keys(marks), camera).sources}
    assert list(plain) != list(turned) and set(plain) == set(turned)
    for name, source in plain.items():
        other = turned[name]
        assert (source.source, source.rules) == (other.source, other.rules), (source, other)
        assert np.allclose(source.point, other.point, atol=1e-9) and (source.spread_mm is None) == (
            other.spread_mm is None), (source, other)
        assert source.spread_mm is None or math.isclose(source.spread_mm, other.spread_mm, rel_tol=1e-6), name


def _test_error_bars():
    off, reading = 0.000005, 1.5 / 200
    flat = _sheet({"c": [0.5, off, 0], "target": [0, 1, 0]},
                  [{"on_plane": [[0, off, 0], [1, off, 0], [0, 1 + off, 1]], "corners": ["c"]},
                   {"on_plane": [[0, 0, 0], [1, 0, 0], "c"], "corners": ["target"]}])
    view, camera = _seen(flat, TOP)
    lifted = lift_blueprint(flat, view, camera)
    target = _by_corner(lifted)["target"]
    assert math.isclose(target.spread_mm, 1000 * reading / (reading - off), rel_tol=1e-6), target
    reach = reading * math.sqrt(3)
    assert math.isclose(target.weak_deg, math.degrees(math.atan2(reach, off)), rel_tol=1e-6), target
    weak = ("10_body.sheet.target: 10_body.sheet.depth[1] (on plane (0, 0, 0), (1, 0, 0), c) is weak: "
            "the reading error on 10_body.sheet.c swings it 90°")
    assert lifted.weak == (weak,), lifted.weak
    lines, failures = depth_sources(flat, view, camera)
    assert not failures and "0 shallow, 1 weak." in lines[0] and any("  weak 90°  " in line for line in lines), lines
    assert depth_sources(flat, view, camera, require_sources=True)[1] == [weak]

    typed = {"p": [0, 0, 0], "p1": [0, 0, 0.5], "q1": [0.002, 0, 0.5]}
    short = _sheet({**typed, "q": [0.002, 0, 0], "r": [1, 0, 0], "far": [0, 0.5, 0], "s": [0, 0.25, 0],
                    "r1": [1, 0, 0.5]},
                   [*({axis: number, "corners": [name]} for name, point in typed.items()
                      for axis, number in zip("xyz", point)),
                    {"z": 0, "corners": ["q", "far"]}, {"on_line": ["p", "q"], "corners": ["r"]},
                    {"on_line": ["p", "far"], "corners": ["s"]}, {"on_line": ["p1", "q1"], "corners": ["r1"]}])
    found = lift_blueprint(short, *_seen(short, TILTED))
    reach = math.hypot(math.hypot(0.006, 0.0045), math.hypot(0.0075, 0.01))
    assert found.weak == ("10_body.sheet.r: 10_body.sheet.depth[10] (on line p, q) is weak: the reading error on "
                          f"10_body.sheet.q swings it {math.degrees(math.atan2(reach, 0.002)):.0f}°",), found.weak
    assert [_by_corner(found)[n].weak_deg is None for n in ("r", "s", "r1")] == [False, True, True], found


def _test_marks():
    blueprint = _sheet({"a": [0.3, 0.2, MISFILED], "b": [0.1, 0.4, 0]}, [{"z": 0, "corners": ["a", "b"]}])
    view, camera = _seen(blueprint, TOP)
    a = "10_body.sheet.a"
    with tempfile.TemporaryDirectory() as tmp:
        parts, marks = Path(tmp) / "parts.json", Path(tmp) / "view.json"
        parts.write_text(json.dumps(blueprint))
        for change, problem in (
            (lambda seen: seen[a].update(pixel=[410]), f"{a}: expected 2 finite coordinates"),
            (lambda seen: seen[a].update(pixel=[400, "NaN"]), f"{a}: expected 2 finite coordinates"),
            (lambda seen: seen[a].update(pixel=[400, math.nan]), f"{a}: expected 2 finite coordinates"),
            (lambda seen: seen[a].update(uncertain="yes"), f"{a}: uncertain must be true or false"),
            (lambda seen: seen.update({a + "a": seen.pop(a)}),
             f"{a}a: observation names no declared vertex (pixel error unavailable)"),
        ):
            bad = copy.deepcopy(view)
            change(bad["observed"])
            lifted = lift_blueprint(blueprint, bad, camera)
            assert lifted.failures == (problem,), (problem, lifted.failures)
            assert all(source.moved_mm is None for source in lifted.sources), lifted.sources
            marks.write_text(json.dumps(bad))
            refused = subprocess.run([sys.executable, __file__, str(parts), str(marks), "--write", "--require-sources"],
                                     capture_output=True, text=True)
            assert refused.returncode == 1 and refused.stdout == f"{problem}\nNothing written.\n", refused
            assert parts.read_text() == json.dumps(blueprint)


def _test_coordinate_reads():
    partly = _sheet({"a": [0.3, 0.2, 0], "d": [-0.4, 0.5, 0], "e": [-0.4, 0.1, 0.2]},
                    [{"z": 0, "corners": ["d"]}, {"same_z": "d", "corners": ["a"]}, {"same_x": "d", "corners": ["e"]}])
    view, camera = _seen(partly, TILTED, hidden="d")
    lifted = lift_blueprint(partly, view, camera)
    found = _by_corner(lifted)
    assert not lifted.failures and {n: s.source for n, s in found.items()} == {
        "a": "fixed", "d": "unstated", "e": "unstated"}, lifted
    assert depth_sources(partly, view, camera, require_sources=True)[1] == [
        "10_body.sheet.e: measured corner with no depth source"]

    truth = {"a": [0.5, 0.2, 0.7], "b": [0.5, -0.3, 0.7]}
    crossed = _sheet({n: [x + MISFILED for x in p] for n, p in truth.items()}, [
        {"x": 0.5, "corners": ["a"]}, {"same_z": "b", "corners": ["a"]}, {"same_x": "a", "corners": ["b"]}])
    lifted = lift_blueprint(crossed, *_seen(crossed, TILTED, truth=truth))
    assert not lifted.failures, lifted.failures
    for name, source in _by_corner(lifted).items():
        assert source.source == "fixed" and np.allclose(source.point, truth[name], atol=1e-9), source


def _test_unstated_rows():
    chain = _sheet({"loose": [1, 1, 0], "child": [0, 0, 0], "grand": [0.5, 0.5, 0]},
                   [{"same_z": "loose", "corners": ["child"]}, {"same_z": "child", "corners": ["grand"]}])
    view, camera = _seen(chain, TILTED)
    lifted = lift_blueprint(chain, view, camera)
    assert [(source.source, source.spread_mm) for source in lifted.sources] == [("unstated", None)] * 3, lifted
    rows = [line.split()[:4] for line in depth_sources(chain, view, camera)[0][3:]]
    assert [row[1:] for row in rows] == [["yes", "unstated", "—"]] * 3, rows


def _test_dotted_names():
    truth = {"cut.notch": [0.2, 0.1, 0.3], "cut.twin": [-0.2, 0.1, 0.3], "cut.edge": [0.2, 0.5, 0.3]}
    blueprint = _sheet({n: [x + MISFILED for x in p] for n, p in truth.items()},
                       [{"z": 0.3, "corners": ["cut.notch"]}, {"mirror": {"cut.twin": "cut.notch"}, "across": "middle"},
                        {"joins": {"cut.edge": "10_body.sheet.cut.notch"}}])
    truth["cut.edge"] = truth["cut.notch"]
    lifted = lift_blueprint(blueprint, *_seen(blueprint, TILTED, hidden=("cut.twin", "cut.notch"), truth=truth))
    assert _by_corner(lifted)["cut.edge"].rules == "joins 10_body.sheet.cut.notch", lifted
    assert not lifted.failures and place_corners(blueprint, lifted) == 3
    for name, point in blueprint["parts"]["10_body"]["items"][0]["vertices"].items():
        assert np.allclose(point, truth[name], atol=1e-8), (name, point)


def _test_link_loops():
    truth = {"l": [-0.3, 0.2, 0.4], "r": [0.3, 0.2, 0.4]}
    both = _sheet({n: [x + MISFILED for x in p] for n, p in truth.items()},
                  [{"mirror": {"l": "r", "r": "l"}, "across": "middle"}])
    lifted = lift_blueprint(both, *_seen(both, TILTED, truth=truth))
    assert not lifted.failures, lifted.failures
    for name, source in _by_corner(lifted).items():
        assert source.source == "fixed" and np.allclose(source.point, truth[name], atol=1e-9), source
    quarters = _sheet({"p": [0.3, 0, 0.5], "q": [0, 0.3, 0.5], "seen": [0.1, 0.1, 0]},
                      [{"turn": {"p": "q", "q": "p"}, "deg": 90, "about": "mast"}, {"z": 0, "corners": ["seen"]}])
    lifted = lift_blueprint(quarters, *_seen(quarters, TILTED, hidden="pq"))
    found = _by_corner(lifted)
    assert not lifted.failures and all(np.allclose(found[n].point, [0, 0, 0.5]) for n in "pq"), lifted
    assert lifted.disobeyed == ("10_body.sheet.p: 600.0 mm off 10_body.sheet.depth[0] (q turned 90° about mast)",)
    hinge = {"p": [0, 0, 0.6], "q": [0, 0, 0.6], "e": [0, 0.2, 0.6]}
    read = _sheet({"p": [0.3, 0, 0.5], "q": [0, 0.3, 0.5], "e": [0.3, 0.2, 0.9]},
                  [{"turn": {"p": "q", "q": "p"}, "deg": 90, "about": "mast"}, {"same_x": "p", "corners": ["e"]},
                   {"same_z": "e", "corners": ["p"]}])
    lifted = lift_blueprint(read, *_seen(read, TILTED, hidden="pq", truth=hinge))
    assert not lifted.failures, lifted.failures
    for name, source in _by_corner(lifted).items():
        assert source.source == "fixed" and np.allclose(source.point, hinge[name], atol=1e-9), source


def _test_off_face():
    why = "made-up fact"
    top = {"a": [0, 0, 1], "b": [1, 0, 1], "c": [1, 1, 1], "d": [0, 1, 1]}
    typed = [{axis: number, "corners": [name], "why": why}
             for name, point in top.items() for axis, number in zip("xyz", point)]
    face = [f"10_table.top.{name}" for name in "abc"]

    def report(rule, hem, **options):
        cloth = {"hem": [0.5, 0, 1], "p": [1.03, 0.2, 0.6], "q": [1.03, 0.8, 0.6]}
        stall = {"tolerance": 0.001, "parts": {
            "10_table": {"items": [dict(id="top", kind="panels", vertices=top, faces=[list(top)], depth=typed)]},
            "20_cloth": {"items": [dict(id="cloth", kind="panels", vertices=cloth, faces=[list(cloth)],
                                        depth=[dict(rule, corners=["hem"], why=why)])]}}}
        view, camera = _seen(stall, TILTED, truth={"hem": hem}, prefix="20_cloth.cloth")
        lifted = lift_blueprint(stall, view, camera)
        return lifted, lifted.sources[-1], *depth_sources(stall, view, camera, **options)

    told = ("20_cloth.cloth.hem: 20_cloth.cloth.depth[0] (on plane 10_table.top.a, 10_table.top.b, 10_table.top.c) "
            "is off face: the corner lies 30.0 mm from the surface of 10_table.top; name the face it lands on, "
            "or change the rule")
    lifted, hem, lines, failures = report({"on_plane": face}, [1.03, 0.5, 1])
    assert math.isclose(hem.off_face_mm, 30, abs_tol=1e-6) and hem.off_edge_mm is None, hem
    assert lifted.off_face == (told,) and not failures, (lifted.off_face, failures)
    assert "; 0 shallow, 0 weak, 1 off face. " in lines[0] and any("  off face 30.0 mm  " in line for line in lines[3:])
    assert report({"on_plane": face}, [1.03, 0.5, 1], require_sources=True)[3] == [told]
    lifted, hem, lines, failures = report({"on_plane": face}, [0.97, 0.5, 1], require_sources=True)
    assert not failures and not lifted.off_face and hem.off_face_mm is None, (failures, hem)
    assert "; 0 shallow, 0 weak. " in lines[0] and "off face" not in "\n".join(lines), lines
    lifted, hem, lines, failures = report({"on_line": face[:2]}, [1.04, 0, 1], require_sources=True)
    assert failures == [
        "20_cloth.cloth.hem: 20_cloth.cloth.depth[0] (on line 10_table.top.a, 10_table.top.b) is off edge: the "
        "corner lies 40.0 mm from the edge between those corners of 10_table.top; name the edge it lands on, "
        "or change the rule"], failures
    assert math.isclose(hem.off_edge_mm, 40, abs_tol=1e-6) and hem.off_face_mm is None, hem
    assert "; 0 shallow, 0 weak, 1 off edge. " in lines[0] and any("  off edge 40.0 mm  " in line for line in lines[3:])


def _test_copies():
    why = "made-up fact"
    truth = {"p": [0.3, 0.2, 0.4], "q": [0.5, 0.1, 0.2], "r": [0.4, 0.6, 0.3], "u": [0.2, 0.5, 0.1],
             "w": [0.6, 0.3, 0.5]}
    misfiled = ("p", "q", "r")
    blueprint = _sheet({n: [x + MISFILED * (n in misfiled) for x in point] for n, point in truth.items()},
                       [{"z": 0.4, "corners": ["p"]}])
    items = blueprint["parts"]["10_body"]["items"]
    items[0]["depth"].append({"y": 0.1, "corners": ["q"], "chosen": "set by eye"})
    twin = {"id": "twin", "kind": "panels", "mirror": "10_body.sheet", "across": "middle", "why": why}
    items.insert(0, twin)
    view, camera = _seen(blueprint, TILTED, hidden=("w",), truth=truth)
    mirrored = {n: [-truth[n][0], *truth[n][1:]] for n in ("r", "w")}
    view["observed"].update({f"10_body.twin.{n}": {"pixel": (camera @ [*point, 1]).tolist()}
                             for n, point in mirrored.items()})

    lifted = lift_blueprint(expanded(blueprint), view, camera)
    assert not lifted.failures, lifted.failures
    found = {source.corner.removeprefix("10_body."): source for source in lifted.sources}
    assert {name: source.source for name, source in found.items() if not source.copy} == {
        "sheet.p": "fixed", "sheet.q": "chosen", "sheet.r": "fixed", "sheet.u": "unstated", "sheet.w": "unstated"}
    assert {name for name, source in found.items() if source.copy} == {f"twin.{n}" for n in truth}, found
    assert found["twin.q"].source == "chosen" and found["twin.w"].source == "unstated"
    assert found["twin.q"].rules == "mirror of 10_body.sheet.q across middle", found["twin.q"]
    for name in misfiled:
        assert np.allclose(found[f"sheet.{name}"].point, truth[name], atol=1e-9), found[f"sheet.{name}"]
    assert np.allclose(found["twin.r"].point, mirrored["r"], atol=1e-9), found["twin.r"]

    filed = copy.deepcopy(blueprint)
    assert place_corners(blueprint, lifted) == 3 and items[0] == twin
    lines, failures = depth_sources(expanded(blueprint), view, camera)
    assert not failures, failures
    assert lines[0].startswith("Depth: 6 measured corners: 2 fixed, 1 chosen, 1 unstated, 2 copies; "), lines[0]
    assert lines[0].endswith(" 4 corners not in the picture: 0 fixed, 0 chosen, 1 unstated, 3 copies."), lines[0]
    rows = {line.split()[0].removeprefix("10_body."): line.split()[1:3] for line in lines[3:]}
    assert rows["twin.q"] == ["no", "copy"] and rows["twin.w"] == ["yes", "copy"] and rows["sheet.q"] == [
        "yes", "chosen"], rows
    assert depth_sources(expanded(blueprint), view, camera, require_sources=True)[1] == [
        "10_body.twin.w: measured corner with no depth source",
        "10_body.sheet.u: measured corner with no depth source"]

    with tempfile.TemporaryDirectory() as tmp:
        parts, marks = Path(tmp) / "parts.json", Path(tmp) / "view.json"
        parts.write_text(json.dumps(filed))
        marks.write_text(json.dumps(view))
        command = [sys.executable, __file__, str(parts), str(marks)]
        wrote = subprocess.run(command + ["--write"], capture_output=True, text=True)
        assert wrote.returncode == 0 and "Wrote 3 changed corners" in wrote.stdout, wrote.stdout + wrote.stderr
        written = json.loads(parts.read_text())
        assert written == blueprint and "copy_of" not in parts.read_text(), written
        written["parts"]["10_body"]["items"][0]["mirror"] = "10_body.shet"
        parts.write_text(json.dumps(written))
        lost = subprocess.run(command + ["--write"], capture_output=True, text=True)
        assert lost.returncode == 1 and lost.stderr == (
            "parts.10_body.twin: mirror names '10_body.shet', which is no panels item: name the sheet it copies "
            "as <section>.<item id>\n"), lost
        assert json.loads(parts.read_text()) == written


def self_test():
    blueprint, view, camera, truth = _test_kiosk()
    assert np.allclose(fit_camera(view["landmarks"]), camera)
    lifted, floor = _test_rules(blueprint, view, camera, truth)
    _test_files(blueprint, view, truth)
    assert place_corners(blueprint, lifted) == 21
    _test_sight(blueprint, view, camera, truth, floor)
    _test_faults(blueprint, view, camera)
    _test_free_depth()
    _test_error_bars()
    _test_marks()
    _test_coordinate_reads()
    _test_unstated_rows()
    _test_dotted_names()
    _test_link_loops()
    _test_off_face()
    _test_copies()
    print("[test] lift_plate_corners.py PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("blueprint", nargs="?", type=Path)
    parser.add_argument("view", nargs="?", type=Path)
    parser.add_argument("--write", action="store_true", help="Write the lifted corners into the blueprint")
    parser.add_argument("--out", type=Path, help="Write the lifted blueprint here and leave the input untouched")
    parser.add_argument("--require-sources", action="store_true",
                        help="Fail when a measured corner has no depth source, a depth rule is weak, or a corner "
                             "lies off the item its plane or line rule names")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if args.test:
        self_test()
        return 0
    if not (args.blueprint and args.view):
        parser.error("supply parts.json and view.json")
    try:
        lines, failed = run(args.blueprint, args.view, args.out or (args.blueprint if args.write else None),
                            args.require_sources)
    except (KeyError, OSError, ValueError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print("\n".join(lines))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
