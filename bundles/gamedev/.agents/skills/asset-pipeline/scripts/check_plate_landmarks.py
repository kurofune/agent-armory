#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Fit a rigid camera to measured landmarks and compare named 3D corners with a reference image.

The camera is a scaled orthographic view (a rotation, one scale and an image offset). It cannot
skew or stretch one axis, so a landmark whose 3D position is wrong shows as a miss instead of
bending the view to fit.
"""
import argparse
from pathlib import Path
import json
import math
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import maximum_filter, minimum_filter
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from lib.corner_lift import MARK_PX, depth_report
from lib.panel_copies import expanded
from lib.panel_geometry import panel_creases, triangulate_loop


MARKER_COLOURS = {"anchor": "yellow", "witness": "blue"}


def vector(values, size, label):
    point = np.asarray(values, dtype=float)
    if point.shape != (size,) or not np.all(np.isfinite(point)):
        raise ValueError(f"{label}: expected {size} finite coordinates")
    return point


def pixel_limit(view, key):
    value = view[key]
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{key}: expected a finite nonnegative pixel distance")
    return value


def _camera(params):
    rows = Rotation.from_rotvec(params[:3]).as_matrix()[:2]
    return np.column_stack([params[3] * rows, params[4:6]])


def _params(rows, scale, offset):
    rotation = np.vstack([rows, np.cross(rows[0], rows[1])])
    return np.array([*Rotation.from_matrix(rotation).as_rotvec(), scale, *offset])


def _residual(params, points, pixels):
    matrix = _camera(params)
    return (points @ matrix[:, :3].T + matrix[:, 3] - pixels).ravel()


def _refine(rows, scale, points, pixels):
    start = _params(rows, scale, pixels.mean(axis=0) - scale * rows @ points.mean(axis=0))
    return _camera(least_squares(_residual, start, x_scale="jac", args=(points, pixels)).x)


def fit_camera(landmarks):
    """Return the 2 x 4 matrix of the scaled orthographic camera that best fits the fit landmarks."""
    fit, hold = [], []
    for name, landmark in landmarks.items():
        pair = (vector(landmark["point"], 3, name), vector(landmark["pixel"], 2, name))
        if landmark["use"] == "fit":
            fit.append(pair)
        elif landmark["use"] == "hold":
            hold.append(pair)
        else:
            raise ValueError(f"{name}: use must be fit or hold")
    if len(fit) < 3:
        raise ValueError("camera needs at least three fit landmarks that are not in one line")
    if len(fit) + len(hold) < 4:
        raise ValueError("camera fit is untested: add a hold landmark or a fourth fit landmark")
    points = np.array([p for p, _ in fit])
    pixels = np.array([u for _, u in fit])
    centred = points - points.mean(axis=0)
    spread = np.linalg.svd(centred, compute_uv=False)
    flat = 1e-9 * spread[0]
    if spread[1] <= flat:
        raise ValueError("camera needs at least three fit landmarks that are not in one line")
    linear = np.linalg.lstsq(centred, pixels - pixels.mean(axis=0), rcond=None)[0].T
    if spread[2] > flat:
        u, sizes, vt = np.linalg.svd(linear, full_matrices=False)
        return _refine(u @ vt, sizes.mean(), points, pixels)

    axes = np.linalg.svd(centred)[2]
    u, sizes, wt = np.linalg.svd(linear @ axes[:2].T)
    if sizes[0] <= 0:
        raise ValueError("fit landmarks share one pixel")
    in_plane = wt @ axes[:2]
    tilt = min(sizes[1] / sizes[0], 1.0)
    lean = math.sqrt(1 - tilt * tilt)
    candidates = [_refine(u @ np.array([in_plane[0], tilt * in_plane[1] + sign * lean * axes[2]]),
                          sizes[0], points, pixels) for sign in (1, -1)]
    off_plane = [(p, px) for p, px in hold if abs((p - points.mean(axis=0)) @ axes[2]) > flat]
    if not off_plane or lean == 0:
        if lean == 0:
            return candidates[0]
        raise ValueError("fit landmarks lie in one plane, which two mirrored cameras fit equally: "
                         "add a landmark off that plane")
    return min(candidates, key=lambda m: sum(math.dist(m @ [*p, 1], px) for p, px in off_plane))


def camera_spread(landmarks, camera, pixel_error):
    """Return six 2 x 4 changes to a fitted camera, one per independent direction of its fit error.

    Each is one standard error when every fit landmark's pixel is read to `pixel_error`, widened by the
    landmarks' own misfit when they disagree by more than that. Returns None when the fit landmarks leave a
    direction of the camera untested.
    """
    fit = [mark for mark in landmarks.values() if mark["use"] == "fit"]
    points = np.array([mark["point"] for mark in fit], dtype=float)
    pixels = np.array([mark["pixel"] for mark in fit], dtype=float)
    scale = np.linalg.norm(camera[0, :3])
    params = _params(camera[:, :3] / scale, scale, camera[:, 3])
    slope = np.array([(_residual(params + step, points, pixels) - _residual(params - step, points, pixels)) / 2e-6
                      for step in 1e-6 * np.eye(6)]).T
    sizes = np.linalg.norm(slope, axis=0)
    if sizes.min() <= 1e-9 * sizes.max():
        return None
    strength, directions = np.linalg.eigh((slope / sizes).T @ (slope / sizes))
    if strength[0] < 1e-9:
        return None
    miss = _residual(params, points, pixels)
    spare = miss.size - 6
    excess = max(1.0, miss @ miss / (spare * pixel_error**2)) if spare else 1.0
    modes = (directions / np.sqrt(strength)).T / sizes * pixel_error * math.sqrt(excess)
    return [(_camera(params + mode) - _camera(params - mode)) / 2 for mode in modes]


def named_sheets(parts):
    """Read the named sheet geometry supplied by a parts.json blueprint."""
    for section, spec in parts.items():
        for item in spec["items"]:
            if isinstance(item, dict) and item.get("kind") == "panels":
                yield f"{section}.{item['id']}", item


class ProjectedTriangle:
    def __init__(self, points, face):
        self.origin, b, c = points
        self.face = face
        self.minimum = np.min(points[:, :2], axis=0)
        self.maximum = np.max(points[:, :2], axis=0)
        self.ab = b - self.origin
        self.ac = c - self.origin
        self.area = self.ab[0]*self.ac[1] - self.ab[1]*self.ac[0]

    def depth_at(self, x, y):
        """Intersect orthographic rays at image coordinates with either side of the triangle."""
        x, y = x - self.origin[0], y - self.origin[1]
        b = (x*self.ac[1] - y*self.ac[0]) / self.area
        c = (y*self.ab[0] - x*self.ab[1]) / self.area
        inside = (b >= -1e-10) & (c >= -1e-10) & (b + c <= 1 + 1e-10)
        return np.where(inside, self.origin[2] + b*self.ab[2] + c*self.ac[2], np.inf)


class ProjectedPanels:
    def __init__(self, sheets, camera):
        right, down = camera[:, :3]
        forward = np.cross(right, down)
        forward *= np.linalg.norm(right) / np.linalg.norm(forward)
        self.triangles = []
        self.faces = []
        for name, item in sheets:
            vertices = item["vertices"]
            projected = {n: [*(camera @ [*p, 1]), forward @ p] for n, p in vertices.items()}
            for i, loop in enumerate(item["faces"]):
                face = len(self.faces)
                self.faces.append((name, i))
                try:
                    triangles = triangulate_loop([vertices[n] for n in loop])
                except ValueError as error:
                    raise ValueError(f"{name} face {i}: {error}") from error
                for indices in triangles:
                    points = np.array([projected[loop[k]] for k in indices])
                    triangle = ProjectedTriangle(points, face)
                    scale = np.linalg.norm(triangle.ab) * np.linalg.norm(triangle.ac)
                    if abs(triangle.area) > 1e-14 * scale:
                        self.triangles.append(triangle)

    def front_face(self, pixel):
        """Return (item name, face index) of the nearest surface at a pixel, or (None, None)."""
        nearest, owner = np.inf, (None, None)
        for triangle in self.triangles:
            depth = triangle.depth_at(*pixel)
            if depth < nearest:
                nearest = depth
                owner = self.faces[triangle.face]
        return owner

    def front_surface(self, width, height):
        """Return per-pixel (depth, face index) of the nearest surface; depth is inf and the index -1 where none is."""
        nearest = np.full((height, width), np.inf)
        owner = np.full((height, width), -1, dtype=np.int32)
        for tri in self.triangles:
            x0, y0 = np.maximum(0, np.ceil(tri.minimum)).astype(int)
            x1, y1 = np.minimum([width, height], np.floor(tri.maximum) + 1).astype(int)
            if x1 <= x0 or y1 <= y0:
                continue
            for top in range(y0, y1, 128):
                bottom = min(top + 128, y1)
                region = np.s_[top:bottom, x0:x1]
                y, x = np.ogrid[top:bottom, x0:x1]
                depth = tri.depth_at(x, y)
                front = depth < nearest[region]
                nearest[region][front] = depth[front]
                owner[region][front] = tri.face
        return nearest, owner

    def face_tones(self, image):
        owner = self.front_surface(*image.size)[1]
        low = minimum_filter(owner, size=7, mode="constant", cval=-1)
        high = maximum_filter(owner, size=7, mode="constant", cval=-1)
        safe = (low >= 0) & (low == high)
        ids = owner[safe]
        counts = np.bincount(ids, minlength=len(self.faces))
        rgb = np.asarray(image.convert("RGB"))[safe]
        luma = rgb @ [0.2126, 0.7152, 0.0722]
        totals = np.bincount(ids, weights=luma, minlength=len(self.faces))
        return {face: total/count for face, total, count in zip(self.faces, totals, counts) if count >= 4}


def report_tones(sheets, scene, image):
    creases = [(name, crease) for name, item in sheets for crease in panel_creases(item)]
    if not creases:
        return []
    tones = scene.face_tones(image)
    lines = ["Crease tones (picture luma 0–255)   face A   face B   |difference|"]
    for name, crease in creases:
        values = [tones.get((name, i)) for i in crease.faces]
        sides = [f"face {i} " + ("hidden" if v is None else f"{v:.1f}") for i, v in zip(crease.faces, values)]
        difference = "—" if None in values else f"{abs(values[0] - values[1]):.1f}"
        lines.append(f"{name} {crease.name} {crease.angle:.1f}° {crease.kind}   "
                     f"{sides[0]}   {sides[1]}   {difference}")
    return lines


def report_witness(rows):
    """Return the departure table of (corner, painted pixel, projected pixel, gap, why) rows, in the order given."""
    def at(pixel):
        return f"({pixel[0]:.1f}, {pixel[1]:.1f})"

    width = max(len(name) for name, *_ in rows)
    lines = [f"Witness marks: {len(rows)} compared, largest gap {max(gap for *_, gap, _ in rows):.1f} px. "
             "A gap is recorded, never failed, and no witness places a corner.",
             f"{'corner':{width}}  {'painted px':16}  {'projected px':16}  gap px  why"]
    lines += [f"{name:{width}}  {at(painted):16}  {at(projected):16}  {gap:6.1f}  {why}".rstrip()
              for name, painted, projected, gap, why in rows]
    return lines


def compare_view(sheets, view, image, tones=None, witness=None):
    """Project (qualified name, sheet geometry) pairs through one measured view.

    `tones` and `witness` are lists that receive the printable crease-tone and witness-mark lines when given.
    """
    tolerance = pixel_limit(view, "tolerance_px")
    uncertain_limit = pixel_limit(view, "uncertain_tolerance_px")
    overlay = image.convert("RGB")
    draw = ImageDraw.Draw(overlay)
    misses = []
    markers = []
    landmarks = view["landmarks"]
    observed = view.get("observed", {})
    try:
        camera = fit_camera(landmarks)
    except ValueError as error:
        misses.append(str(error))
        camera = None

    def measure(name, projected, pixel, limit):
        error = math.dist(projected, pixel)
        if error > limit + 1e-9:
            misses.append(f"{name}: {error:.3f} px from observation (limit {limit:g} px)")
            draw.line([tuple(projected), tuple(pixel)], fill="red", width=2)
            markers.append((projected, "miss"))
            return "miss"
        return "match"

    sheets = list(sheets)
    declared = {}
    for sheet_name, item in sheets:
        prefix = sheet_name + "."
        measured = any(key.startswith(prefix) for key in observed)
        inferred = set(item.get("inferred", []))
        vertices = {}
        for vertex, point in item["vertices"].items():
            name = prefix + vertex
            if name in declared:
                raise ValueError(f"{name}: ambiguous observation name")
            projected = camera @ [*vector(point, 3, name), 1] if camera is not None else None
            declared[name] = vertices[vertex] = projected
            if measured and vertex not in inferred and name not in observed:
                misses.append(f"{name}: missing observation (pixel error unavailable)")
                if projected is not None:
                    markers.append((projected, "miss"))
        if camera is not None:
            for face in item["faces"]:
                loop = [tuple(vertices[n]) for n in face]
                draw.line(loop + loop[:1], fill="cyan", width=1)

    for name, landmark in landmarks.items():
        pixel = vector(landmark["pixel"], 2, name)
        kind = "miss"
        if camera is not None:
            kind = measure(f"{landmark['use']} landmark {name}", camera @ [*landmark["point"], 1], pixel, tolerance)
        markers.append((pixel, "anchor" if kind == "match" else kind))
    for name, observation in observed.items():
        pixel = vector(observation["pixel"], 2, name)
        uncertain = observation.get("uncertain", False)
        if not isinstance(uncertain, bool):
            raise ValueError(f"{name}: uncertain must be true or false")
        kind = "miss"
        if name not in declared:
            misses.append(f"{name}: observation names no declared vertex (pixel error unavailable)")
        elif camera is not None:
            kind = measure(name, declared[name], pixel, uncertain_limit if uncertain else tolerance)
        markers.append((pixel, kind))
    painted = view.get("witness", {})
    if not isinstance(painted, dict):
        raise ValueError("witness must map corner names to a pixel")
    departures = []
    for name, mark in painted.items():
        pixel = vector(mark["pixel"], 2, name)
        if name not in declared:
            misses.append(f"{name}: witness names no declared vertex (gap unavailable)")
            markers.append((pixel, "miss"))
        elif camera is not None:
            draw.line([tuple(declared[name]), tuple(pixel)], fill=MARKER_COLOURS["witness"], width=2)
            markers.append((pixel, "witness"))
            departures.append((name, pixel, declared[name], math.dist(declared[name], pixel), mark.get("why", "")))
    if witness is not None and departures:
        witness.extend(report_witness(departures))
    shows = view.get("shows", {})
    if not isinstance(shows, dict):
        raise ValueError("shows must map sample names to pixel and item")
    items = dict(sheets)
    item_names = set(items)
    scene = ProjectedPanels(sheets, camera) if camera is not None and (shows or tones is not None) else None
    for name, sample in shows.items():
        pixel = vector(sample["pixel"], 2, name)
        expected = sample["item"]
        kind = "miss"
        if expected is not None and (not isinstance(expected, str) or expected not in item_names):
            misses.append(f"{name}: no declared panels item {expected!r}")
        elif not (0 <= pixel[0] < image.width and 0 <= pixel[1] < image.height):
            misses.append(f"{name}: sample pixel outside picture")
        elif scene is not None:
            actual, index = scene.front_face(pixel)
            corners = sample.get("face")
            if actual != expected:
                misses.append(f"{name}: shows {actual or 'nothing'}, the picture shows {expected or 'nothing'}")
            elif corners is None or expected is None:
                kind = "shows"
            elif not isinstance(corners, list) or sorted(corners) not in map(sorted, items[expected]["faces"]):
                misses.append(f"{name}: {expected} has no face with corners {corners!r}")
            elif sorted(corners) != sorted(items[expected]["faces"][index]):
                seen = ", ".join(items[expected]["faces"][index])
                misses.append(f"{name}: shows {expected} face ({seen}), the picture shows its face ({', '.join(corners)})")
            else:
                kind = "shows"
        markers.append((pixel, kind))
    if scene is not None and tones is not None:
        tones.extend(report_tones(sheets, scene, image))
    for (x, y), kind in sorted(markers, key=lambda marker: marker[1] == "miss"):
        if kind == "miss":
            draw.line([x-4, y-4, x+4, y+4], fill="red", width=2)
            draw.line([x-4, y+4, x+4, y-4], fill="red", width=2)
        elif kind == "shows":
            draw.rectangle([x-3, y-3, x+3, y+3], outline="magenta", width=2)
        else:
            draw.ellipse([x-3, y-3, x+3, y+3], outline=MARKER_COLOURS.get(kind, "lime"), width=2)
    return overlay, misses


def depth_sources(blueprint, view, camera, require_sources=False):
    """Return (lines, failures) for the blueprint's depth rules as one view's marks and fitted camera place them."""
    return depth_report(blueprint, view, camera, camera_spread(view["landmarks"], camera, MARK_PX), require_sources)


def check_files(parts_path, view_path, overlay_path, tones=None, depth=None, require_sources=False, witness=None):
    """Check a blueprint against one measured view, save the overlay, and return every miss.

    The depth rules are always checked. `tones`, `depth` and `witness` are lists that receive the printable
    crease-tone, depth-source and witness-mark lines when given.
    """
    view = json.loads(view_path.read_text())
    blueprint = expanded(json.loads(parts_path.read_text()))
    with Image.open(view_path.parent / view["image"]) as image:
        overlay, misses = compare_view(named_sheets(blueprint["parts"]), view, image, tones, witness)
    overlay.save(overlay_path, format="PNG")
    try:
        camera = fit_camera(view["landmarks"])
    except ValueError:
        return misses
    lines, failures = depth_sources(blueprint, view, camera, require_sources)
    if depth is not None:
        depth.extend(lines)
    misses.extend(failure for failure in failures if failure not in misses)
    return misses


def _test_view(axes, scale=60):
    points = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}
    landmarks = {n: dict(point=p, pixel=(np.array(axes) @ p * scale + [100, 100]).tolist(), use="fit")
                 for n, p in points.items()}
    return dict(tolerance_px=1, uncertain_tolerance_px=5, landmarks=landmarks)


def _test_openings(item):
    view = _test_view([[1, 0, 0], [0, 0, -1]])
    block = dict(id="block", kind="panels",
                 vertices={"a": [-0.5, 0, 0], "b": [0.5, 0, 0], "c": [0.5, 0, 0.5], "d": [-0.5, 0, 0.5]},
                 faces=[["d", "c", "b", "a"]])
    sheets = [("10_cover.tent", item), ("20_base.block", block)]
    view["shows"] = {
        "through_notch": dict(pixel=[100.25, 92.5], item="20_base.block"),
        "front_wall": dict(pixel=[117, 78], item="10_cover.tent"),
        "sky_gap": dict(pixel=[95, 25], item=None),
    }
    image = Image.new("RGB", (200, 200))
    overlay, misses = compare_view(sheets, view, image)
    assert not misses, misses
    assert overlay.getpixel((97, 89)) == (255, 0, 255)
    for p in block["vertices"].values():
        p[2] -= 1
    misses = compare_view(sheets, view, image)[1]
    assert misses == ["through_notch: shows 10_cover.tent, the picture shows 20_base.block"], misses
    view["shows"]["through_notch"]["pixel"] = [20, 20]
    view["shows"]["sky_gap"]["pixel"] = [117, 78]
    view["shows"]["unknown"] = dict(pixel=[20, 40], item="20_base.missing")
    overlay, misses = compare_view(sheets, view, image)
    assert "through_notch: shows nothing, the picture shows 20_base.block" in misses, misses
    assert "sky_gap: shows 10_cover.tent, the picture shows nothing" in misses, misses
    assert any("unknown: no declared panels item" in m for m in misses)
    assert overlay.getpixel((117, 78)) == (255, 0, 0)
    lid = dict(id="lid", kind="panels",
               vertices={"a": [0, 0, 0], "b": [1, 0, 0], "c": [1, 0, 1], "d": [0, 0, 1], "e": [1, 1, 1], "f": [0, 1, 1]},
               faces=[["a", "b", "c", "d"], ["d", "c", "e", "f"]])
    axes = np.array([[1, 0, 0], [0, -0.6, -0.8]])
    view = _test_view(axes)
    wall, top = (compare_view([("10_box.lid", lid)], dict(view, shows={
        "s": dict(pixel=(axes @ p * 60 + 100).tolist(), item="10_box.lid", face=["a", "b", "c", "d"])}), image)[1]
                 for p in ([0.5, 0, 0.5], [0.5, 0.5, 1]))
    assert not wall, wall
    assert top == ["s: shows 10_box.lid face (d, c, e, f), the picture shows its face (a, b, c, d)"], top
    absent = compare_view([("10_box.lid", lid)], dict(view, shows={"s": dict(pixel=[100, 100], item="10_box.lid", face=["a", "b", "e"])}), image)[1]
    assert any("has no face with corners" in m for m in absent), absent


def _test_tones(root):
    import subprocess

    roof = dict(id="roof", kind="panels",
                vertices={"a": [0, -1, 1], "b": [0, 1, 1], "w": [-1, 0, 0], "e": [1, 0, 0]},
                faces=[["a", "b", "w"], ["b", "a", "e"]])
    lower = dict(roof, id="lower", vertices={n: [x, y, z-3] for n, (x, y, z) in roof["vertices"].items()})
    view = _test_view([[1, 0, 0], [0, -1, 0]])
    view.update(image="tones.png", shows={"nearest": dict(pixel=[90, 100], item="10_fold.roof")})
    image = Image.new("RGB", (200, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.polygon([(100, 160), (100, 40), (40, 100)], fill=(80,)*3)
    draw.polygon([(100, 160), (100, 40), (160, 100)], fill=(102,)*3)
    draw.line([(100, 160), (100, 40)], fill="white", width=3)
    image.save(root / "tones.png")
    (root / "tones.json").write_text(json.dumps(view))
    parts = root / "folds.json"
    parts.write_text(json.dumps({"parts": {"10_fold": {"items": [lower, roof]}}}))
    command = [sys.executable, __file__, str(parts), str(root / "tones.json")]
    report = subprocess.check_output(command, text=True)
    row = "10_fold.roof a–b 90.0° mountain   face 0 80.0   face 1 102.0   22.0"
    assert row in report and report.index("PASS") < report.index(row), report
    assert "10_fold.lower a–b 90.0° mountain   face 0 hidden   face 1 hidden" in report, report
    count = "Depth: 0 measured corners: 0 fixed, 0 chosen, 0 unstated (the blueprint states no depth rules)\n"
    assert report.index("Overlay: ") < report.index(count) < report.index("Crease tones"), report
    quiet = subprocess.check_output(command + ["--no-tones"], text=True)
    assert "PASS" in quiet and "Crease tones" not in quiet and quiet.endswith(count), quiet
    view["shows"]["nearest"]["item"] = "10_fold.lower"
    (root / "tones.json").write_text(json.dumps(view))
    result = subprocess.run(command, capture_output=True, text=True)
    miss = "nearest: shows 10_fold.roof, the picture shows 10_fold.lower"
    assert result.returncode == 1 and result.stdout.index(miss) < result.stdout.index(row), result


def _test_depth(blueprint, item, check, prefix):
    lines = []
    assert not check(depth=lines, require_sources=False)
    assert lines == ["Depth: 5 measured corners: 0 fixed, 0 chosen, 5 unstated (the blueprint states no depth rules)"]
    assert sum("measured corner with no depth source" in miss for miss in check(depth=[], require_sources=True)) == 5
    blueprint["symmetry"] = {"middle": {"normal": [1, 0, 0], "through": [0, 0, 0], "why": "the tent repeats sideways"}}
    item["depth"] = [{"z": 0, "corners": ["a", "b", "c"], "why": "pegged to the ground"},
                     {"mirror": {"d": "c"}, "across": "middle", "why": "the hidden corner repeats its twin"},
                     {"y": 0, "corners": ["apex"], "chosen": "set over the middle"}]
    lines = []
    misses = check(depth=lines)
    assert not misses, misses
    assert lines[0] == ("Depth: 5 measured corners: 3 fixed, 1 chosen, 1 unstated; 4 shallow, 0 weak. "
                        "1 corner not in the picture: 1 fixed, 0 chosen, 0 unstated."), lines[0]
    rows = {line.split()[0]: line.split()[1:] for line in lines[3:]}
    assert rows[prefix + "d"][:2] == ["no", "fixed"] and rows[prefix + "apex"][:2] == ["yes", "chosen"], rows
    assert rows[prefix + "notch"] == ["yes", "unstated", "—", "—"], rows[prefix + "notch"]
    assert check(depth=[], require_sources=True) == [prefix + "notch: measured corner with no depth source"]
    item["vertices"]["a"][2] = 0.05
    misses = check(depth=[])
    assert prefix + "a: 50.0 mm off 10_cover.tent.depth[0] (z = 0)" in misses, misses
    item["vertices"]["a"][2] = 0
    del item["depth"], blueprint["symmetry"]


def _test_always_checked(root):
    axes = np.array([[1, 0, 0], [0, -0.6, -0.8]])
    view = _test_view(axes)
    sheet = dict(id="sheet", kind="panels", vertices={"a": [0, 0, 0.1], "b": [1, 0, 0], "c": [0, 1, 0]},
                 faces=[["a", "b", "c"]])
    view.update(image="flat.png", observed={f"10_flat.sheet.{n}": {"pixel": (axes @ p * 60 + 100).tolist()}
                                            for n, p in sheet["vertices"].items()})
    Image.new("RGB", (200, 200)).save(root / "flat.png")
    blueprint = {"tolerance": 0.001, "parts": {"10_flat": {"items": [sheet]}}}

    def check(**options):
        (root / "flat-view.json").write_text(json.dumps(view))
        (root / "flat.json").write_text(json.dumps(blueprint))
        return check_files(root / "flat.json", root / "flat-view.json", root / "flat-overlay.png", **options)

    blueprint.update(symmetry="bilateral", stations=3)
    lines = []
    assert check() == check(depth=lines) == [], lines
    assert lines == ["Depth: 3 measured corners: 0 fixed, 0 chosen, 3 unstated (the blueprint states no depth rules)"]
    stray = {"10_flat.sheet.aa": view["observed"]["10_flat.sheet.a"]}
    view["observed"].update(stray)
    assert check() == ["10_flat.sheet.aa: observation names no declared vertex (pixel error unavailable)"], check()
    del blueprint["symmetry"], blueprint["stations"], view["observed"]["10_flat.sheet.aa"]

    sheet["depth"] = [{"z": 0, "corners": ["a", "b"], "why": "lies on the table"}]
    off_rule = "10_flat.sheet.a: 100.0 mm off 10_flat.sheet.depth[0] (z = 0)"
    assert check() == check(depth=[]) == [off_rule], check()
    assert check(require_sources=True) == [off_rule, "10_flat.sheet.c: measured corner with no depth source"]
    view["observed"].update(stray)
    assert check().count("10_flat.sheet.aa: observation names no declared vertex (pixel error unavailable)") == 1


def _test_copies_and_witness(root):
    import subprocess

    axes = np.array([[1, 0, 0], [0, -0.6, -0.8]])
    why = "made-up fact"
    sheet = dict(id="sheet", kind="panels", vertices={"a": [0.2, 0, 0], "b": [1, 0, 0], "c": [0.2, 1, 0.5]},
                 faces=[["a", "b", "c"]])
    twin = dict(id="twin", kind="panels", mirror="10_flat.sheet", across="middle", why=why)
    blueprint = {"tolerance": 0.001, "parts": {"10_flat": {"items": [twin, sheet]}},
                 "symmetry": {"middle": {"normal": [0, 1, 0], "through": [0, -0.5, 0], "why": why}}}

    def pixel(point):
        return (axes @ point * 60 + 100).tolist()

    painted = [pixel([1, -1, 0])[0] + 30, pixel([1, -1, 0])[1] + 40]
    view = _test_view(axes)
    view.update(image="twin.png",
                observed={**{f"10_flat.sheet.{n}": {"pixel": pixel(p)} for n, p in sheet["vertices"].items()},
                          "10_flat.twin.c": {"pixel": pixel([0.2, -2, 0.5])}},
                witness={"10_flat.twin.b": {"pixel": painted, "why": "painted from a lower eye line"},
                         "10_flat.sheet.a": {"pixel": pixel([0.2, 0, 0])}},
                shows={"far_side": dict(pixel=pixel(np.mean([[0.2, -1, 0], [1, -1, 0], [0.2, -2, 0.5]], axis=0)),
                                        item="10_flat.twin")})
    Image.new("RGB", (200, 200)).save(root / "twin.png")
    paths = root / "twin.json", root / "twin-view.json", root / "twin-overlay.png"

    def check(**options):
        paths[0].write_text(json.dumps(blueprint))
        paths[1].write_text(json.dumps(view))
        return check_files(*paths, **options)

    depth, witness = [], []
    assert check(depth=depth, witness=witness) == [], check()
    assert check(require_sources=True) == [f"10_flat.sheet.{n}: measured corner with no depth source" for n in "ab"]
    assert depth[0].startswith("Depth: 4 measured corners: 1 fixed, 0 chosen, 2 unstated, 1 copy; "), depth[0]
    assert witness[0] == ("Witness marks: 2 compared, largest gap 50.0 px. A gap is recorded, never failed, and "
                          "no witness places a corner."), witness[0]
    assert [line.split()[0] for line in witness[1:]] == ["corner", "10_flat.twin.b", "10_flat.sheet.a"], witness
    assert [" ".join(line.split()) for line in witness[2:]] == [
        "10_flat.twin.b (190.0, 176.0) (160.0, 136.0) 50.0 painted from a lower eye line",
        "10_flat.sheet.a (112.0, 100.0) (112.0, 100.0) 0.0"], witness
    with Image.open(paths[2]) as overlay:
        assert overlay.convert("RGB").getpixel((175, 156)) == (0, 0, 255)
    report = subprocess.run([sys.executable, __file__, *map(str, paths[:2]), "--overlay", str(paths[2])],
                            capture_output=True, text=True)
    assert report.returncode == 0 and "Plate landmarks PASS" in report.stdout, report
    assert report.stdout.index("Depth: ") < report.stdout.index(witness[0]) < report.stdout.index(witness[2])

    view["witness"]["10_flat.twin.d"] = {"pixel": [20, 20]}
    assert check() == ["10_flat.twin.d: witness names no declared vertex (gap unavailable)"], check()
    del view["witness"]
    unwitnessed = []
    assert check(depth=unwitnessed) == [] and unwitnessed == depth, "a witness moves no corner"
    view["observed"]["10_flat.twin.b"] = {"pixel": painted}
    assert check() == ["10_flat.twin.b: 50.000 px from observation (limit 1 px)"], check()
    twin["across"] = "seam"
    try:
        check()
    except ValueError as error:
        assert str(error).startswith("parts.10_flat.twin: across names 'seam', which is no mirror plane"), error
    else:
        raise AssertionError("a copy across an unknown plane must stop the check")


def self_test():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        image = Image.new("RGB", (200, 200), "#444444")
        vertices = {"a": [-1, -1, 0], "b": [1, -1, 0], "c": [1, 1, 0], "d": [-1, 1, 0],
                    "apex": [0, 0, 1], "notch": [0, -0.75, 0.25]}
        faces = [["a", "notch", "b", "apex"], ["b", "c", "apex"], ["c", "d", "apex"], ["d", "a", "apex"]]
        item = dict(kind="panels", id="tent", vertices=vertices, faces=faces, inferred=["d"])
        _test_openings(item)
        _test_tones(root)
        _test_always_checked(root)
        _test_copies_and_witness(root)
        parts = {"10_cover": {"items": [item]}}
        prefix = "10_cover.tent."
        true_camera = _camera(np.array([*Rotation.from_euler("xz", [62, 28], degrees=True).as_rotvec(), 44, 100, 110]))

        def pixel(p):
            x, y, z = p
            return (true_camera @ [x, y, z, 1]).tolist()

        for face in faces:
            loop = [tuple(pixel(vertices[n])) for n in face]
            ImageDraw.Draw(image).line(loop + loop[:1], fill="white", width=3)
        image.save(root / "plate.png")
        anchors = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1], "held": [1, -1, 1]}
        landmarks = {n: dict(point=p, pixel=pixel(p), use="hold" if n == "held" else "fit") for n, p in anchors.items()}
        observed = {prefix+n: {"pixel": pixel(p)} for n, p in vertices.items() if n != "d"}
        view = dict(image="plate.png", tolerance_px=1, uncertain_tolerance_px=5, landmarks=landmarks, observed=observed)

        blueprint = {"tolerance": 0.001, "parts": parts}

        def check(**options):
            (root / "view.json").write_text(json.dumps(view))
            (root / "parts.json").write_text(json.dumps(blueprint))
            return check_files(root / "parts.json", root / "view.json", root / "overlay.png", **options)

        assert not check()
        _test_depth(blueprint, item, check, prefix)
        spread = camera_spread(landmarks, true_camera, 1.5)
        doubled = camera_spread(landmarks, true_camera, 3)
        assert len(spread) == 6 and np.allclose(doubled, 2 * np.array(spread), rtol=0.02)
        flat = {f"{x}{y}": dict(point=[x, y, 0], pixel=[100 + 50*x, 100 - 50*y], use="fit")
                for x in (0, 1) for y in (0, 1)}
        assert camera_spread(flat, fit_camera(flat), 1.5) is None
        vertices["apex"] = [0.25, 0, 1]
        assert any(prefix + "apex: " in p and "px" in p for p in check())
        vertices["apex"] = [0, 0, 1]
        del vertices["notch"]
        faces[0].remove("notch")
        assert any(prefix + "notch: observation names no declared vertex" in p for p in check())
        observed.pop(prefix + "notch")
        landmarks["held"]["pixel"][0] += 10
        assert any("hold landmark held: 10.000 px" in p for p in check())
        landmarks["held"]["pixel"][0] -= 10
        observed[prefix+"apex"]["pixel"][0] += 3
        assert any(prefix+"apex: 3.000 px" in p for p in check())
        observed[prefix+"apex"]["uncertain"] = True
        assert not check()
        observed.pop(prefix+"apex")
        assert any(prefix+"apex: missing observation" in p for p in check())
        observed[prefix+"apex"] = {"pixel": pixel(vertices["apex"])}
        landmarks["held"]["use"] = "fit"
        landmarks["held"]["pixel"][0] += 30
        assert any("fit landmark" in p and "px" in p for p in check())
        del landmarks["held"]
        landmarks["z"]["point"] = [0, 0, 1.5]
        assert sum("fit landmark" in p for p in check()) >= 2
        z = landmarks.pop("z")
        assert any("untested" in p for p in check())
        landmarks["corner"] = dict(point=[1, 1, 0], pixel=pixel([1, 1, 0]), use="fit")
        assert any("mirrored" in p for p in check())
        landmarks["z"] = dict(z, point=[0, 0, 1], use="hold")
        assert not check()
        del landmarks["y"], landmarks["corner"]
        landmarks["far"] = dict(point=[2, 0, 0], pixel=pixel([2, 0, 0]), use="fit")
        assert any("one line" in p for p in check())
        assert (root / "overlay.png").is_file()
    print("[test] check_plate_landmarks.py PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blueprint", nargs="?", type=Path)
    parser.add_argument("view", nargs="?", type=Path)
    parser.add_argument("--overlay", type=Path, help="output PNG (default: <view-stem>.overlay.png beside view)")
    parser.add_argument("--no-tones", action="store_true", help="Skip the per-crease picture tone report")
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
    output = args.overlay or args.view.with_suffix(".overlay.png")
    try:
        tones, depth, witness = [], [], []
        misses = check_files(args.blueprint, args.view, output, None if args.no_tones else tones,
                             depth, args.require_sources, witness)
    except (KeyError, OSError, ValueError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print("\n".join(misses) if misses else "Plate landmarks PASS")
    print(f"Overlay: {output}")
    for line in depth + witness + tones:
        print(line)
    return int(bool(misses))


if __name__ == "__main__":
    sys.exit(main())
