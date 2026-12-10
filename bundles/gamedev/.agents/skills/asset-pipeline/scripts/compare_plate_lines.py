#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Compare the edges of a blueprint's panels with the lines a picture shows, through one measured view.

Advisory: it names the file edges that have no picture line under them and the picture lines that have
no file edge near them, and marks both on an overlay. It never fails a build, and its percentages are
not a pass mark: a true shape scores well under 100% against a painting of itself, and one moved fold
barely moves them.
"""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import NamedTuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import fft
from scipy.ndimage import binary_dilation, binary_opening, find_objects, gaussian_filter, label, map_coordinates, maximum_filter
from scipy.spatial import ConvexHull, cKDTree

from check_plate_landmarks import ProjectedPanels, fit_camera, named_sheets
from lib.panel_copies import expanded
from lib.panel_geometry import face_normal, panel_creases

ORIENTATIONS = 12
STEP_SCALE = 1.5
RIDGE_SCALES = (1.2, 3.0)
ALONG = 3.0
STEP_PEAK = 0.399
RIDGE_PEAK = 0.33
LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)

GRAIN_FACTOR = {"step": 2.5, "ridge": 3.0}
LEAST = 0.6 / 255
SHORT_LINE = 12.0
STRAIGHT = 1.2
BEND = 3.0
FLANK = round(3 * max(RIDGE_SCALES))

REACH = 12.0
NEAR = 5.0
TURN = math.radians(15)
SLIP = 2.0
SUPPORTED = 0.5
MIN_EDGE = 40.0
END_GAP = 4.0
EDGE_SPACING = 2.0
FLAT_FOLD = 1.0

BACKDROP_SPREAD = 24.0 / 255
BACKDROP_MATCH = 14.0 / 255
OUTLINE_MARGIN = 2
UNSEGMENTED_MARGIN = 4
SHADE_REACHES = (3, 6, 10)
SHADE_STEP = 2.0 / 255

COLOURS = {"supported": (0, 110, 230), "unsupported": (225, 0, 40), "line": (0, 0, 0), "shadow": (130, 130, 130)}


class Maps(NamedTuple):
    strength: np.ndarray
    orientation: np.ndarray
    crest: np.ndarray
    bright: np.ndarray


class Segment(NamedTuple):
    start: np.ndarray
    end: np.ndarray
    kind: str

    @property
    def length(self):
        return float(np.linalg.norm(self.end - self.start))

    @property
    def angle(self):
        return math.atan2(*(self.end - self.start)[::-1]) % math.pi

    def points(self, spacing):
        steps = max(int(self.length / spacing), 1)
        return self.start + np.linspace(0, 1, steps + 1)[:, None] * (self.end - self.start)


class FileEdge(NamedTuple):
    name: str
    kind: str
    ends: np.ndarray
    samples: np.ndarray

    @property
    def angle(self):
        return math.atan2(*(self.ends[1] - self.ends[0])[::-1]) % math.pi

    @property
    def visible(self):
        return EDGE_SPACING * len(self.samples)


class EdgeSupport(NamedTuple):
    edge: FileEdge
    share: float
    distance: float


class PictureLine(NamedTuple):
    segment: Segment
    outside: bool
    shadow: bool


class Report(NamedTuple):
    size: tuple
    limits: dict
    subject_share: float | None
    shadows: bool
    edges: list
    lines: list
    line_length: float

    @property
    def unsupported(self):
        return sorted((e for e in self.edges if e.share < SUPPORTED), key=lambda e: (e.share, -e.edge.visible))

    @property
    def far(self):
        return sorted((e for e in self.edges if e.share >= SUPPORTED and e.distance >= NEAR), key=lambda e: -e.distance)


def _normal_footprint(angle):
    footprint = np.zeros((5, 5), dtype=bool)
    for reach in range(-2, 3):
        footprint[round(2 + reach * math.cos(angle)), round(2 - reach * math.sin(angle))] = True
    return footprint


def line_maps(rgb):
    """Return {"step": Maps, "ridge": Maps}: at each pixel the strongest response over a fan of oriented filters.

    Each filter averages along its direction, so a long straight line gains over paper grain. A step is a
    tone change across the line; a ridge is a narrow band lighter or darker than both its sides. A step also
    answers as a weaker ridge on each side of itself, which `picture_segments` sets aside.
    """
    height, width = rgb.shape[:2]
    pad = math.ceil(3 * ALONG * max(STEP_SCALE, *RIDGE_SCALES))
    padded = np.pad(rgb.astype(np.float32), ((pad, pad), (pad, pad), (0, 0)), mode="reflect")
    size = [fft.next_fast_len(n, real=True) for n in padded.shape[:2]]
    spectrum = fft.rfft2(padded, s=size, axes=(0, 1))
    luma = spectrum @ LUMA
    wy = (2 * np.pi * fft.fftfreq(size[0]))[:, None].astype(np.float32)
    wx = (2 * np.pi * fft.rfftfreq(size[1]))[None, :].astype(np.float32)
    best = {kind: Maps(np.zeros((height, width), np.float32), np.zeros((height, width), np.int8),
                       np.zeros((height, width), bool), np.zeros((height, width), bool))
            for kind in ("step", "ridge")}

    def back(values):
        return fft.irfft2(values, s=size, axes=(0, 1))[pad:pad + height, pad:pad + width]

    def keep(kind, k, response, bright=None):
        maps = best[kind]
        crest = response >= maximum_filter(response, footprint=_normal_footprint(k * math.pi / ORIENTATIONS))
        better = response > maps.strength
        maps.strength[better] = response[better]
        maps.orientation[better] = k
        maps.crest[better] = crest[better]
        if bright is not None:
            maps.bright[better] = bright[better]

    for k in range(ORIENTATIONS):
        angle = k * math.pi / ORIENTATIONS
        along = wx * math.cos(angle) + wy * math.sin(angle)
        across = wy * math.cos(angle) - wx * math.sin(angle)

        def window(scale):
            return np.exp(-0.5 * ((ALONG * scale * along) ** 2 + (scale * across) ** 2))

        slope = back(spectrum * (1j * STEP_SCALE * across * window(STEP_SCALE))[..., None])
        keep("step", k, np.sqrt(np.mean(slope ** 2, axis=2)))
        for scale in RIDGE_SCALES:
            curve = back(luma * (-(scale * across) ** 2 * window(scale)))
            keep("ridge", k, np.abs(curve), curve < 0)
    return best


class LineCloud:
    """Points along lines, each carrying its line's direction."""

    def __init__(self, lines):
        """Take (points, angle) pairs, one per line."""
        lines = [(np.asarray(points, dtype=float).reshape(-1, 2), angle) for points, angle in lines]
        self.points = np.concatenate([points for points, _ in lines]) if lines else np.zeros((0, 2))
        self.angles = np.concatenate([np.full(len(points), angle) for points, angle in lines]) if lines else np.zeros(0)
        self.tree = cKDTree(self.points) if len(self.points) else None

    def across(self, points, angle, reach):
        """Return each point's least distance across its own line to a cloud point of like direction, or inf."""
        out = np.full(len(points), np.inf)
        if self.tree is None:
            return out
        direction = np.array([math.cos(angle), math.sin(angle)])
        normal = np.array([-direction[1], direction[0]])
        for i, near in enumerate(self.tree.query_ball_point(points, math.hypot(reach, SLIP))):
            if not near:
                continue
            delta = self.points[near] - points[i]
            turn = np.abs((self.angles[near] - angle + math.pi / 2) % math.pi - math.pi / 2)
            off = np.abs(delta @ normal)
            fits = (turn <= TURN) & (np.abs(delta @ direction) <= SLIP) & (off <= reach)
            if fits.any():
                out[i] = off[fits].min()
        return out


def _straight_runs(pixels):
    pending = [pixels]
    while pending:
        run = pending.pop()
        if len(run) < 0.6 * SHORT_LINE:
            continue
        centre = run.mean(axis=0)
        axes = np.linalg.svd(run - centre, full_matrices=False)[2]
        along, off = (run - centre) @ axes[0], (run - centre) @ axes[1]
        if math.sqrt(np.mean(off ** 2)) > STRAIGHT or np.abs(off).max() > BEND:
            first, chord = run[np.argmin(along)], run[np.argmax(along)] - run[np.argmin(along)]
            cut = along[np.argmax(np.abs((run - first) @ [-chord[1], chord[0]]))]
            pending += [run[along < cut], run[along > cut]]
            continue
        length = along.max() - along.min()
        if length >= SHORT_LINE and len(run) >= 0.6 * length:
            yield length, centre + along.min() * axes[0], centre + along.max() * axes[0], run.astype(int)


def _layer_segments(kind, layer, limit):
    lit = layer.crest & (layer.strength > limit)
    found = []
    for k in range(ORIENTATIONS):
        fan = lit & ((layer.orientation == k) | (layer.orientation == (k + 1) % ORIENTATIONS))
        labels = label(fan, structure=np.ones((3, 3)))[0]
        for i, box in enumerate(find_objects(labels), 1):
            ys, xs = np.nonzero(labels[box] == i)
            pixels = np.column_stack([xs + box[1].start, ys + box[0].start]).astype(float)
            for length, start, end, cells in _straight_runs(pixels):
                name = kind
                if kind == "ridge":
                    name = "bright ridge" if layer.bright[cells[:, 1], cells[:, 0]].mean() >= 0.5 else "dark ridge"
                found.append((length, Segment(start, end, name), cells))
    height, width = layer.strength.shape
    taken = np.zeros((ORIENTATIONS, height + 4, width + 4), dtype=bool)
    spread = np.array([(dx, dy) for dx in range(5) for dy in range(5)])
    kept = []
    for _, segment, cells in sorted(found, key=lambda entry: -entry[0]):
        turns = (round(segment.angle * ORIENTATIONS / math.pi) + np.array([-1, 0, 1])) % ORIENTATIONS
        if taken[turns][:, cells[:, 1] + 2, cells[:, 0] + 2].any(axis=0).mean() >= 0.5:
            continue
        around = (cells[:, None, :] + spread[None, :, :]).reshape(-1, 2)
        taken[turns[1], around[:, 1], around[:, 0]] = True
        kept.append((segment, cells[:, 1], cells[:, 0]))
    return kept


def picture_segments(maps, limits):
    """Return the straight line segments of a picture, longest first.

    A line found again within 2 px in a like direction is kept once. Of a ridge and the step lines beside it
    only the stronger is a line: a ridge beside a stronger step is that step's highlight, halo or sliver of a
    face, and a step beside a stronger ridge is that ridge's own flank.
    """
    step, ridge = maps["step"].strength, maps["ridge"].strength
    steps = _layer_segments("step", maps["step"], limits["step"])
    ridges = _layer_segments("ridge", maps["ridge"], limits["ridge"])
    beside = maximum_filter(np.where(maps["step"].crest & (step > limits["step"]), step, 0), size=2 * FLANK + 1)
    ridges = [(segment, ys, xs) for segment, ys, xs in ridges if np.median(ridge[ys, xs]) > np.median(beside[ys, xs])]
    core = np.zeros_like(ridge)
    for _, ys, xs in ridges:
        core[ys, xs] = ridge[ys, xs]
    core = maximum_filter(core, size=7)
    steps = [(segment, ys, xs) for segment, ys, xs in steps if np.median(step[ys, xs]) >= np.median(core[ys, xs])]
    return sorted((segment for segment, _, _ in steps + ridges), key=lambda segment: -segment.length)


def subject_mask(rgb, step):
    """Return the mask of everything but a flat backdrop that reaches the picture's border, or None without one."""
    height, width = rgb.shape[:2]
    ring = max(3, round(0.01 * min(height, width)))
    border = np.ones((height, width), dtype=bool)
    border[ring:-ring, ring:-ring] = False
    away = np.linalg.norm(rgb - np.median(rgb[border], axis=0), axis=2)
    spread = np.percentile(away[border], 90)
    if spread > BACKDROP_SPREAD:
        return None
    wall = step > max(LEAST, 4 * np.median(step[border]))
    labels = label((away <= max(BACKDROP_MATCH, 3 * spread)) & ~wall)[0]
    reached = np.unique(labels[border])
    backdrop = binary_dilation(np.isin(labels, reached[reached > 0]), iterations=3)
    subject = binary_opening(~backdrop, iterations=2)
    return subject if subject.mean() >= 0.02 else None


def file_edges(sheets, camera, depth):
    """Yield every edge of the panels that the view shows, with the pixels along its visible stretches.

    A crease flatter than FLAT_FOLD degrees is a seam inside one flat face, and is not an edge.
    """
    right, down = camera[:, :3]
    forward = np.cross(right, down)
    forward *= np.linalg.norm(right) / np.linalg.norm(forward)
    height, width = depth.shape
    far = maximum_filter(np.where(np.isfinite(depth), depth, -np.inf), size=5)
    for name, item in sheets:
        vertices = {n: np.array(p, dtype=float) for n, p in item["vertices"].items()}
        facing = [np.dot(face_normal([vertices[n] for n in face]), forward) for face in item["faces"]]
        creases = {crease.edge: crease for crease in panel_creases(item)}
        edges = {tuple(sorted(pair)) for face in item["faces"] for pair in zip(face, face[1:] + face[:1])}
        for edge in sorted(edges):
            crease = creases.get(edge)
            if crease is None:
                kind = "free edge"
            elif crease.angle < FLAT_FOLD:
                continue
            else:
                kind = f"{crease.kind} fold {crease.angle:.0f}°"
                if facing[crease.faces[0]] * facing[crease.faces[1]] < 0:
                    kind = f"outline ({kind})"
            a, b = (vertices[n] for n in edge)
            ends = np.array([camera @ [*a, 1], camera @ [*b, 1]])
            length = np.linalg.norm(ends[1] - ends[0])
            if length <= 2 * END_GAP:
                continue
            along = np.arange(END_GAP, length - END_GAP + 1e-9, EDGE_SPACING) / length
            pixels = ends[0] + along[:, None] * (ends[1] - ends[0])
            depths = forward @ a + along * (forward @ (b - a))
            cells = np.round(pixels).astype(int)
            visible = (cells[:, 0] >= 0) & (cells[:, 0] < width) & (cells[:, 1] >= 0) & (cells[:, 1] < height)
            visible[visible] = far[cells[visible, 1], cells[visible, 0]] >= depths[visible] - 2.0
            if visible.any():
                yield FileEdge(f"{name} {'–'.join(edge)}", kind, ends, pixels[visible])


def shade_mask(sheets, camera, depth, owner, key):
    """Return the mask of view pixels the panels themselves shade from a far light in direction `key`."""
    key = np.asarray(key, dtype=float)
    key = key / np.linalg.norm(key)
    right, down = camera[:, :3]
    scale = np.linalg.norm(right)
    forward = np.cross(right, down) / scale
    side = np.cross(key, [0.0, 0.0, 1.0] if abs(key[2]) < 0.9 else [1.0, 0.0, 0.0])
    side *= scale / np.linalg.norm(side)
    up = np.cross(-key, side)
    corners = np.array([p for _, item in sheets for p in item["vertices"].values()], dtype=float)
    flat = corners @ np.array([side, up]).T
    light = np.column_stack([[side, up], 4 - flat.min(axis=0)])
    width, height = (np.ceil(flat.max(axis=0) - flat.min(axis=0)) + 8).astype(int)
    light_depth, light_owner = ProjectedPanels(sheets, light).front_surface(width, height)

    rows, cols = np.nonzero(owner >= 0)
    face = owner[rows, cols]
    pixel = np.column_stack([cols - camera[0, 3], rows - camera[1, 3], depth[rows, cols]])
    points = pixel @ np.linalg.inv(np.array([right, down, forward])).T
    lx, ly = (points @ light[:, :3].T + light[:, 3]).round().astype(int).T
    lx, ly = lx.clip(0, width - 1), ly.clip(0, height - 1)
    cast = (light_owner[ly, lx] != face) & (points @ (-key * scale) - light_depth[ly, lx] > 1.5)

    turned = []
    for _, item in sheets:
        for loop in item["faces"]:
            normal = np.array(face_normal([item["vertices"][n] for n in loop]))
            turned.append((normal @ forward) * (normal @ key) > 0)
    shade = np.zeros(owner.shape, dtype=bool)
    shade[rows, cols] = cast | np.array(turned)[face]
    return shade


def along_shade_edge(segment, shade, owner, luma):
    """Say whether a picture line lies along the edge of predicted shade on one face, darker on the shaded side."""
    points = segment.points(2.0)
    normal = np.array([-math.sin(segment.angle), math.cos(segment.angle)])
    tones = [map_coordinates(luma, (points + sign * 3 * normal).T[::-1], order=1, mode="nearest") for sign in (1, -1)]
    darker = [tones[0] < tones[1] - SHADE_STEP, tones[1] < tones[0] - SHADE_STEP]
    height, width = owner.shape
    agrees = np.zeros(len(points), dtype=bool)
    for reach in SHADE_REACHES:
        cells = [np.round(points + sign * reach * normal).astype(int) for sign in (1, -1)]
        inside = np.all([(c >= 0).all(axis=1) & (c[:, 0] < width) & (c[:, 1] < height) for c in cells], axis=0)
        (ax, ay), (bx, by) = (c[inside].T for c in cells)
        one_face = (owner[ay, ax] >= 0) & (owner[ay, ax] == owner[by, bx])
        shade_a, shade_b = shade[ay, ax], shade[by, bx]
        agrees[inside] |= one_face & ((shade_a & ~shade_b & darker[0][inside]) | (shade_b & ~shade_a & darker[1][inside]))
    return bool(agrees.mean() >= 0.5)


def compare_lines(blueprint, view, image, min_line=40.0):
    """Return the Report for one blueprint seen through one measured view of a picture."""
    sheets = list(named_sheets(blueprint["parts"]))
    if not sheets:
        raise ValueError("blueprint has no panels items")
    camera = fit_camera(view["landmarks"])
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255
    height, width = rgb.shape[:2]
    depth, owner = ProjectedPanels(sheets, camera).front_surface(width, height)
    outline = owner >= 0
    if not outline.any():
        raise ValueError("no panels item falls inside the picture through this view")

    maps = line_maps(rgb)
    subject = subject_mask(rgb, maps["step"].strength)
    texture = outline if subject is None else subject
    limits = {kind: max(LEAST, GRAIN_FACTOR[kind] * float(np.median(layer.strength[texture & layer.crest])))
              for kind, layer in maps.items()}
    segments = picture_segments(maps, limits)

    picture = LineCloud([(segment.points(1.0), segment.angle) for segment in segments])
    shown = list(file_edges(sheets, camera, depth))
    edges = []
    for edge in shown:
        if edge.visible < MIN_EDGE:
            continue
        off = picture.across(edge.samples, edge.angle, REACH)
        found = np.isfinite(off)
        edges.append(EdgeSupport(edge, float(found.mean()), float(np.median(off[found])) if found.any() else math.inf))

    file_cloud = LineCloud([(edge.samples, edge.angle) for edge in shown])
    region = binary_dilation(outline, iterations=UNSEGMENTED_MARGIN) if subject is None else binary_dilation(subject, iterations=3)
    near_outline = binary_dilation(outline, iterations=OUTLINE_MARGIN)
    key = blueprint.get("preview_key")
    shade = None if key is None else shade_mask(sheets, camera, depth, owner, key)
    luma = gaussian_filter(rgb @ LUMA, 1.0)
    lines = []
    line_length = 0.0
    for segment in segments:
        if segment.length < min_line:
            continue
        points = segment.points(2.0)
        cells = np.round(points).astype(int).clip(0, [width - 1, height - 1])
        if region[cells[:, 1], cells[:, 0]].mean() < 0.8:
            continue
        line_length += segment.length
        if np.isfinite(file_cloud.across(points, segment.angle, NEAR)).mean() >= SUPPORTED:
            continue
        outside = bool((~near_outline[cells[:, 1], cells[:, 0]]).mean() >= 0.5)
        shadow = shade is not None and not outside and along_shade_edge(segment, shade, owner, luma)
        lines.append(PictureLine(segment, outside, shadow))
    return Report((width, height), limits, None if subject is None else float(subject.mean()), shade is not None,
                  edges, lines, line_length)


def report_lines(report, min_line=40.0):
    """Return the printable lines of a Report, the advisory sentence first."""
    out = ["Advisory only: this report never fails a build and its percentages are not a pass mark; "
           "read the named lists and the overlay.",
           f"Picture {report.size[0]} x {report.size[1]}. A line is a tone step of about "
           f"{255 * report.limits['step'] / STEP_PEAK:.0f} levels (of 255) or more, or a ridge: a line some 1.5 px "
           f"wide about {255 * report.limits['ridge'] / RIDGE_PEAK:.0f} levels lighter or darker than both its "
           "sides. The picture's own grain sets both limits, so a fold fainter than the grain reads as no line."]
    if report.subject_share is None:
        out.append(f"Subject: no flat backdrop reaches the picture's border, so picture lines are looked for only "
                   f"within {UNSEGMENTED_MARGIN} px of the file's outline. A part the file leaves out is not seen.")
    else:
        out.append(f"Subject: everything that is not the flat backdrop, {100 * report.subject_share:.0f}% of the "
                   "picture. A shadow on the backdrop counts as subject.")
    if report.shadows:
        out.append(f"Cast shadows: a picture line is labelled likely shadow when the file's own shape, lit from "
                   f"preview_key, shades one side of it on one face within {SHADE_REACHES[-1]} px and the picture is "
                   "darker on that side. A shadow from a part the file lacks, under another light, or on the "
                   "backdrop is not labelled.")
    else:
        out.append("Cast shadows: not labelled. The blueprint has no preview_key, and a picture alone does not tell "
                   "a shadow's edge from a fold. A listed picture line may be a cast shadow.")

    edges = report.edges
    total = sum(e.edge.visible for e in edges)
    held = sum(e.edge.visible * e.share for e in edges)
    distances = [e.distance for e in edges if math.isfinite(e.distance)]
    typical = f"{np.median(distances):.1f} px" if distances else "none"
    out += ["", f"File edges: {len(edges)} with {MIN_EDGE:.0f} px or more in view, {total:.0f} px in all. A picture "
                f"line lies within {REACH:.0f} px under {100 * held / max(total, 1):.0f}% of that length; typical "
                f"distance {typical}."]
    unsupported = report.unsupported
    out.append(f"File edges with a picture line under less than {100 * SUPPORTED:.0f}% of their length in view: "
               f"{len(unsupported)}" + (":" if unsupported else "."))
    for i, e in enumerate(unsupported, 1):
        out.append(f"  E{i}  {e.edge.name}  {e.edge.kind}  {100 * e.share:.0f}% of {e.edge.visible:.0f} px")
    if report.far:
        out.append(f"File edges {NEAR:.0f} px or more from the picture line under them:")
        for e in report.far:
            out.append(f"  {e.edge.name}  {e.edge.kind}  {e.distance:.1f} px")

    lines = report.lines
    lost = sum(line.segment.length for line in lines)
    out += ["", f"Picture lines: {report.line_length:.0f} px of straight lines of {min_line:.0f} px or more on the "
                f"subject. With no file edge within {NEAR:.0f} px and {math.degrees(TURN):.0f}°: {len(lines)} lines, "
                f"{lost:.0f} px ({100 * lost / max(report.line_length, 1):.0f}%)" + (":" if lines else ".")]
    for i, line in enumerate(lines, 1):
        (x0, y0), (x1, y1) = line.segment.start, line.segment.end
        where = "outside the file's outline" if line.outside else "inside the file's outline"
        out.append(f"  L{i}  {line.segment.length:.0f} px  ({x0:.0f},{y0:.0f}) to ({x1:.0f},{y1:.0f})  "
                   f"{line.segment.kind}  {where}" + ("  likely shadow" if line.shadow else ""))
    if report.subject_share is not None and lines:
        out.append(f"{sum(line.outside for line in lines)} of these lie outside the file's outline: look there for "
                   "a part the file leaves out.")
    return out


def _font(size):
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def draw_overlay(image, report):
    """Return the picture, lightened, with the file's edges and the unmatched picture lines marked and numbered."""
    canvas = Image.blend(image.convert("RGB"), Image.new("RGB", image.size, "white"), 0.45)
    draw = ImageDraw.Draw(canvas)
    scale = max(1, round(max(image.size) / 1500))
    font = _font(12 * scale)

    def tag(point, text, colour):
        box = draw.textbbox(tuple(point), text, font=font)
        draw.rectangle([box[0] - 2, box[1] - 1, box[2] + 2, box[3] + 1], fill="white", outline=colour)
        draw.text(tuple(point), text, fill=colour, font=font)

    def stretches(samples):
        breaks = np.nonzero(np.linalg.norm(np.diff(samples, axis=0), axis=1) > 1.5 * EDGE_SPACING)[0] + 1
        return np.split(samples, breaks)

    unsupported = report.unsupported
    for e in sorted(report.edges, key=lambda e: e.share < SUPPORTED):
        missing = e.share < SUPPORTED
        for run in stretches(e.edge.samples):
            draw.line([tuple(run[0]), tuple(run[-1])], fill=COLOURS["unsupported" if missing else "supported"],
                      width=(2 if missing else 1) * scale)
    for line in report.lines:
        draw.line([tuple(line.segment.start), tuple(line.segment.end)],
                  fill=COLOURS["shadow" if line.shadow else "line"], width=2 * scale)
    for i, e in enumerate(unsupported, 1):
        tag(e.edge.samples[len(e.edge.samples) // 2] + [4, -6 * scale], f"E{i}", COLOURS["unsupported"])
    for i, line in enumerate(report.lines, 1):
        tag((line.segment.start + line.segment.end) / 2 + [4, 4], f"L{i}", COLOURS["shadow" if line.shadow else "line"])

    legend = [("supported", "file edge with a picture line under it"),
              ("unsupported", "file edge with none (E numbers)"),
              ("line", "picture line with no file edge (L numbers)")]
    if report.shadows:
        legend.append(("shadow", "picture line with no file edge, likely a cast shadow"))
    row = 16 * scale
    wide = max(draw.textlength(text, font=font) for _, text in legend) + 34 * scale
    tall = 4 + row * len(legend)
    marks = np.concatenate([e.edge.samples for e in report.edges] + [line.segment.points(2.0) for line in report.lines]
                           + [np.zeros((0, 2))])
    corners = [(4, 4), (image.width - wide - 4, 4), (4, image.height - tall - 4), (image.width - wide - 4, image.height - tall - 4)]
    left, top = min(corners, key=lambda c: np.all((marks >= c) & (marks <= (c[0] + wide, c[1] + tall)), axis=1).sum())
    draw.rectangle([left, top, left + wide, top + tall], fill="white", outline=(90, 90, 90))
    for i, (name, text) in enumerate(legend):
        y = top + 2 + row * i + row // 2
        draw.line([left + 6, y, left + 6 + 16 * scale, y], fill=COLOURS[name], width=2 * scale)
        draw.text((left + 6 + 22 * scale, y - 7 * scale), text, fill=(30, 30, 30), font=font)
    return canvas


def compare_files(parts_path, view_path, overlay_path, min_line=40.0):
    """Compare a blueprint with one measured view, save the overlay, and return the Report."""
    view = json.loads(view_path.read_text())
    blueprint = expanded(json.loads(parts_path.read_text()))
    with Image.open(view_path.parent / view["image"]) as image:
        report = compare_lines(blueprint, view, image, min_line)
        draw_overlay(image, report).save(overlay_path, format="PNG")
    return report


_TEST_FLOOR = {"sw": (-1.0, -1.0, 0), "se": (2.1, -1.0, 0), "ne": (2.1, 1.5, 0), "nw": (-1.0, 1.5, 0)}
_TEST_CARD = [(-1.9, -0.3, 0), (-1.4, -0.3, 0), (-1.4, -0.3, 0.9), (-1.9, -0.3, 0.9)]
_TEST_KEY = (-0.7, -0.5, 0.8)


def _test_block(fold_x=0.1, bulge=0.12):
    wall_lean = bulge * 0.08 / (0.5 - fold_x)
    rise = 0.08
    vertices = {
        "foot_a": (-0.5, -0.4, 0), "foot_fold": (fold_x, -0.48, 0), "foot_c": (0.5, -0.4, 0),
        "foot_d": (0.5, 0.4, 0), "foot_e": (-0.5, 0.4, 0),
        "top_a": (-0.5, -0.4, 1), "top_fold": (fold_x, -0.48, 1 - 0.2 * rise), "top_c": (0.5, -0.4, 1),
        "top_d": (0.5, 0.4, 1), "top_e": (-0.5, 0.4, 1),
        "ridge_left": (-0.5, 0, 1 + rise), "ridge_right": (0.5 - 2 * bulge * rise, 0, 1 + rise),
        "waist_front": (0.5 + bulge, -0.4 + wall_lean, 0.5), "waist_back": (0.5 + bulge, 0.4, 0.5),
    }
    faces = {
        "front_left": ["foot_a", "foot_fold", "top_fold", "top_a"],
        "front_right": ["foot_fold", "foot_c", "waist_front", "top_c", "top_fold"],
        "side_low": ["foot_c", "foot_d", "waist_back", "waist_front"],
        "side_high": ["waist_front", "waist_back", "top_d", "ridge_right", "top_c"],
        "back": ["foot_d", "foot_e", "top_e", "top_d", "waist_back"],
        "left": ["foot_e", "foot_a", "top_a", "ridge_left", "top_e"],
        "lid_front": ["top_a", "top_fold", "top_c", "ridge_right", "ridge_left"],
        "lid_back": ["ridge_left", "ridge_right", "top_d", "top_e"],
    }
    if not bulge:
        del vertices["waist_front"], vertices["waist_back"]
        faces["side_low"] = ["foot_c", "foot_d", "top_d", "ridge_right", "top_c"]
        del faces["side_high"]
        faces = {name: [n for n in loop if not n.startswith("waist")] for name, loop in faces.items()}
    centre = np.mean(list(vertices.values()), axis=0)
    for name, loop in faces.items():
        points = np.array([vertices[n] for n in loop], dtype=float)
        if np.dot(face_normal(points.tolist()), points.mean(axis=0) - centre) < 0:
            faces[name] = loop[::-1]
    return vertices, faces


def _test_blueprint(key, **shape):
    vertices, faces = _test_block(**shape)
    blueprint = {"parts": {
        "10_block": {"items": [dict(id="shell", kind="panels", vertices=vertices, faces=list(faces.values()))]},
        "20_ground": {"items": [dict(id="floor", kind="panels", vertices=_TEST_FLOOR, faces=[list(_TEST_FLOOR)])]}}}
    if key is not None:
        blueprint["preview_key"] = list(key)
    return blueprint


def _test_camera():
    forward = np.array([-0.45, 0.65, -0.61]) / np.linalg.norm([-0.45, 0.65, -0.61])
    right = np.cross(forward, [0, 0, 1]) / np.linalg.norm(np.cross(forward, [0, 0, 1]))
    axes = 140 * np.array([right, np.cross(forward, right)])
    flat = np.array([*_TEST_FLOOR.values(), *_TEST_CARD, *_test_block()[0].values()]) @ axes.T
    return np.column_stack([axes, 40 - flat.min(axis=0)]), tuple(int(n) for n in np.ptp(flat, axis=0) + 80)


def _test_picture(camera, size, glint=True, flat_backdrop=True):
    vertices, faces = _test_block()
    tones = {"front_left": 205, "front_right": 150, "side_low": 95, "side_high": 130, "back": 80, "left": 80,
             "lid_front": 235, "lid_back": 235}
    grow = 3
    canvas = Image.new("RGB", (size[0] * grow, size[1] * grow), (60, 84, 110))
    draw = ImageDraw.Draw(canvas)
    if not flat_backdrop:
        for x in range(canvas.width):
            draw.line([x, 0, x, canvas.height], fill=(60 + 120 * x // canvas.width, 84, 110))

    def pixel(point):
        return tuple(grow * (camera @ [*point, 1]))

    forward = np.cross(camera[0, :3], camera[1, :3])
    draw.polygon([pixel(p) for p in _TEST_FLOOR.values()], fill=(225, 228, 235))
    key = np.array(_TEST_KEY)
    fallen = np.array([np.array(p) - key * p[2] / key[2] for p in vertices.values()])
    draw.polygon([pixel(fallen[i]) for i in ConvexHull(fallen[:, :2]).vertices], fill=(140, 141, 146))
    draw.polygon([pixel(p) for p in _TEST_CARD], fill=(190, 60, 60))
    shown = [(name, [vertices[n] for n in loop]) for name, loop in faces.items()]
    for name, loop in sorted(shown, key=lambda face: -np.mean(face[1], axis=0) @ forward):
        if np.dot(face_normal(loop), forward) < 0:
            draw.polygon([pixel(p) for p in loop], fill=(tones[name], round(0.8 * tones[name]), round(0.5 * tones[name])))
    if glint:
        draw.line([pixel(vertices["ridge_left"]), pixel(vertices["ridge_right"])], fill=(255, 212, 142), width=5)
    clean = np.asarray(canvas.resize(size, Image.LANCZOS), dtype=float)
    grain = gaussian_filter(np.random.default_rng(7).normal(0, 6, clean.shape[:2]), 0.6)
    return Image.fromarray(np.clip(clean + grain[..., None], 0, 255).astype(np.uint8))


def self_test():
    camera, size = _test_camera()
    key = _TEST_KEY
    true_shape = _test_block()[0]
    marks = {n: dict(point=list(p), pixel=(camera @ [*p, 1]).tolist(), use="fit")
             for n, p in true_shape.items() if n in ("foot_a", "foot_c", "foot_d", "top_a", "top_c", "ridge_left")}
    view = dict(image="plate.png", tolerance_px=2, uncertain_tolerance_px=6, landmarks=marks)
    picture = _test_picture(camera, size)
    shell = "10_block.shell "

    def middle(a, b):
        return (camera @ [*true_shape[a], 1] + camera @ [*true_shape[b], 1]) / 2

    def lines_at(report, a, b):
        return [line for line in report.lines
                if np.linalg.norm((line.segment.start + line.segment.end) / 2 - middle(a, b)) < 12]

    true = compare_lines(_test_blueprint(key), view, picture)
    assert not true.unsupported, [e.edge.name for e in true.unsupported]
    assert true.subject_share is not None and true.shadows
    inside = [line for line in true.lines if not line.outside]
    assert inside and all(line.shadow for line in inside), report_lines(true)
    card = [line for line in true.lines if line.outside]
    assert len(card) >= 3 and not any(line.shadow for line in card), report_lines(true)
    card_centre = camera @ [*np.mean(_TEST_CARD, axis=0), 1]
    assert all(np.abs((line.segment.start + line.segment.end) / 2 - card_centre).max() < 75 for line in card)

    glints = [segment for segment in picture_segments(line_maps(np.asarray(picture, dtype=np.float32) / 255), true.limits)
              if np.linalg.norm((segment.start + segment.end) / 2 - middle("ridge_left", "ridge_right")) < 12]
    assert [segment.kind for segment in glints] == ["bright ridge"], glints

    dull = compare_lines(_test_blueprint(key), view, _test_picture(camera, size, glint=False))
    assert [e.edge.name for e in dull.unsupported] == [shell + "ridge_left–ridge_right"], report_lines(dull)

    wrong = compare_lines(_test_blueprint(key, fold_x=0.35, bulge=0), view, picture)
    assert shell + "foot_fold–top_fold" in [e.edge.name for e in wrong.unsupported], report_lines(wrong)
    for a, b in (("foot_fold", "top_fold"), ("waist_front", "waist_back")):
        found = lines_at(wrong, a, b)
        assert found and not any(line.outside or line.shadow for line in found), (a, b, report_lines(wrong))
        assert not lines_at(true, a, b)
    assert sum(line.outside for line in wrong.lines) == len(card)

    unlit = compare_lines(_test_blueprint(None), view, picture)
    assert not unlit.shadows and not any(line.shadow for line in unlit.lines)
    assert len([line for line in unlit.lines if not line.outside]) == len(inside)
    assert any(line.startswith("Cast shadows: not labelled") for line in report_lines(unlit))

    busy = compare_lines(_test_blueprint(key), view, _test_picture(camera, size, flat_backdrop=False))
    assert busy.subject_share is None and not any(line.outside for line in busy.lines), report_lines(busy)
    assert any("no flat backdrop" in line for line in report_lines(busy))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        picture.save(root / "plate.png")
        (root / "view.json").write_text(json.dumps(view))
        (root / "parts.json").write_text(json.dumps(_test_blueprint(key, fold_x=0.35, bulge=0)))
        command = [sys.executable, __file__, str(root / "parts.json"), str(root / "view.json")]
        result = subprocess.run(command + ["--overlay", str(root / "marked.png")], capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.startswith("Advisory only: "), result
        assert f"  E1  {shell}" in result.stdout and "outside the file's outline" in result.stdout, result.stdout
        with Image.open(root / "marked.png") as marked:
            assert marked.size == size
            seen = {colour for _, colour in marked.convert("RGB").getcolors(marked.width * marked.height)}
        assert {COLOURS[name] for name in COLOURS} <= seen
        turned = _test_blueprint(key)
        turned["symmetry"] = {"centre": {"axis": [0.55, 0.25], "why": "made-up fact"}}
        turned["parts"]["20_ground"]["items"].append(
            dict(id="floor_turned", kind="panels", turn="20_ground.floor", deg=180, about="centre", why="made-up fact"))
        (root / "turned.json").write_text(json.dumps(turned))
        edges = [e.edge.name for e in compare_files(root / "turned.json", root / "view.json", root / "turned.png").edges]
        floor = sorted(name.removeprefix("20_ground.floor ") for name in edges if name.startswith("20_ground.floor "))
        assert floor and floor == sorted(name.removeprefix("20_ground.floor_turned ") for name in edges
                                         if name.startswith("20_ground.floor_turned ")), edges
        del view["landmarks"]["ridge_left"], view["landmarks"]["top_a"], view["landmarks"]["top_c"]
        (root / "view.json").write_text(json.dumps(view))
        assert subprocess.run(command, capture_output=True, text=True).returncode == 1
    print("[test] compare_plate_lines.py PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blueprint", nargs="?", type=Path)
    parser.add_argument("view", nargs="?", type=Path)
    parser.add_argument("--overlay", type=Path, help="output PNG (default: <view-stem>.lines.png beside view)")
    parser.add_argument("--min-line", type=float, default=40.0,
                        help="shortest picture line listed when no file edge is near it, in px (default 40)")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if args.test:
        self_test()
        return 0
    if not (args.blueprint and args.view):
        parser.error("supply parts.json and view.json")
    output = args.overlay or args.view.with_suffix(".lines.png")
    try:
        report = compare_files(args.blueprint, args.view, output, args.min_line)
    except (KeyError, OSError, ValueError, TypeError) as error:
        parser.exit(1, f"compare_plate_lines: {type(error).__name__}: {error}\n")
    print("\n".join(report_lines(report, args.min_line)))
    print(f"Overlay: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
