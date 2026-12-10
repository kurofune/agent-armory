"""Where the folded sheets of a blueprint touch and where they pass through one another.

A depth rule that puts a corner on a plane or line drawn through another item's corners says the corner touches
that item. The plane and the line run on past the sheet they are drawn from, so the rule can hold while the
corner touches nothing. This module measures each such corner against the item's own surface, and lists the
pairs of sheets whose edges pass through each other's faces. It needs no camera and no third-party package.
"""
import math
from typing import NamedTuple

from .depth_rules import finite_vector, named, panel_items
from .panel_geometry import cross, dot, sub, triangulate_loop

_SLACK = 1e-9


class _Triangle(NamedTuple):
    corners: tuple
    ab: tuple
    ac: tuple
    normal: tuple
    grid: tuple
    low: tuple
    high: tuple

    def height(self, point):
        return dot(self.normal, sub(point, self.corners[0]))

    def over(self, point):
        """Return whether the point's foot on the triangle's plane lies in the triangle."""
        offset = sub(point, self.corners[0])
        along_b, along_c = dot(offset, self.ab), dot(offset, self.ac)
        bb, bc, cc, scale = self.grid
        v, w = (cc * along_b - bc * along_c) * scale, (bb * along_c - bc * along_b) * scale
        return v >= -_SLACK and w >= -_SLACK and v + w <= 1 + _SLACK

    def distance(self, point):
        if self.over(point):
            return abs(self.height(point))
        a, b, c = self.corners
        return min(_segment_distance(point, *side) for side in ((a, b), (b, c), (c, a)))


class Sheet(NamedTuple):
    """One panels item as points: its face triangles, its distinct face edges by corner name, and its box."""
    triangles: tuple
    edges: tuple
    low: tuple
    high: tuple


class Miss(NamedTuple):
    """A plane or line rule whose corner lies `metres` from the item the rule is drawn through."""
    constraint: object
    item: str
    metres: float

    @property
    def kind(self):
        return "face" if len(self.constraint.through) == 3 else "edge"


class Crossing(NamedTuple):
    """Two sheets whose edges pass through each other's faces.

    `items` names the sheet that owns the deepest crossing edge first and `edge` names that edge's two corners.
    `deepest` is how far that edge runs on past the face it crosses, in metres square to the face, before it ends
    or passes through the other sheet again. A sheet has no inside, so the shorter of the two ways counts.
    """
    items: tuple
    count: int
    deepest: float
    edge: tuple


def _segment_distance(point, a, b):
    along = sub(b, a)
    length = dot(along, along)
    share = min(1.0, max(0.0, dot(sub(point, a), along) / length)) if length else 0.0
    return math.dist(point, [x + share * step for x, step in zip(a, along)])


def _box(points):
    return tuple(map(min, zip(*points))), tuple(map(max, zip(*points)))


def _apart(low, high, other_low, other_high):
    return any(a > d or c > b for a, b, c, d in zip(low, high, other_low, other_high))


def _triangle(a, b, c):
    ab, ac = sub(b, a), sub(c, a)
    normal = cross(ab, ac)
    area = math.hypot(*normal)
    bb, bc, cc = dot(ab, ab), dot(ab, ac), dot(ac, ac)
    if area <= _SLACK * math.sqrt(bb * cc):
        return None
    return _Triangle((a, b, c), ab, ac, tuple(x / area for x in normal), (bb, bc, cc, 1 / (area * area)),
                     *_box((a, b, c)))


def read_sheets(blueprint, point_of=None, only=None):
    """Return {`section.item`: Sheet} for the blueprint's panels items, or for those named in `only`.

    `point_of` gives a corner's point by its `section.item.corner` name; without it the filed vertices are used.
    A face that is not a loop of the item's corners or cannot be cut into triangles is left out, and so is an
    item with no face left.
    """
    sheets = {}
    for prefix, item in panel_items(blueprint):
        if only is not None and prefix not in only:
            continue
        points = {name: tuple(point_of(f"{prefix}.{name}") if point_of else point)
                  for name, point in item["vertices"].items() if finite_vector(point, 3)}
        faces = item.get("faces")
        triangles, edges = [], {}
        for loop in faces if isinstance(faces, list) else ():
            if not (isinstance(loop, list) and all(isinstance(name, str) and name in points for name in loop)
                    and len(set(loop)) == len(loop) >= 3):
                continue
            try:
                cut = triangulate_loop([points[name] for name in loop])
            except ValueError:
                continue
            triangles += filter(None, (_triangle(*(points[loop[index]] for index in triple)) for triple in cut))
            for pair in zip(loop, loop[1:] + loop[:1]):
                edges.setdefault(frozenset(pair), (pair, (points[pair[0]], points[pair[1]])))
        if triangles:
            sheets[prefix] = Sheet(tuple(triangles), tuple(edges.values()),
                                   *_box([end for _, ends in edges.values() for end in ends]))
    return sheets


def contact_claim(depth, constraint):
    """Return the `section.item` a plane or line rule says its corner touches, or None when it says no such thing.

    The rule says so when every point its plane or line is drawn through is a corner of one item other than its
    own. A symmetry plane, a typed point, corners of the rule's own item and corners of two items claim no contact.
    """
    if not constraint.through or not all(isinstance(ref, str) for ref in constraint.through):
        return None
    owners = {depth.items[ref] for ref in constraint.through}
    return None if len(owners) > 1 or depth.items[constraint.corner] in owners else owners.pop()


def missed_contacts(blueprint, depth, tolerance, point_of=None):
    """Return a Miss for each contact claim whose corner lies more than `tolerance` metres from the item it names.

    A plane rule is measured from the corner, less the rule's stated offset, to the item's triangles. A line rule
    is measured to the segment between its two corners. `point_of` gives each corner's point by name; without
    it the filed vertices are used.
    """
    at = point_of or depth.corners.__getitem__
    claims = [(constraint, contact_claim(depth, constraint)) for constraint in depth.constraints]
    sheets = read_sheets(blueprint, at, {item for constraint, item in claims if len(constraint.through) == 3})
    found = []
    for constraint, item in claims:
        point = at(constraint.corner)
        if item and len(constraint.through) == 2:
            gap = _segment_distance(point, *map(at, constraint.through))
        elif item in sheets:
            try:
                (normal, _), = constraint.planes(at)
            except ValueError:
                continue
            foot = tuple(x - constraint.offset * step for x, step in zip(point, normal))
            gap = min(triangle.distance(foot) for triangle in sheets[item].triangles)
        else:
            continue
        if gap > tolerance:
            found.append(Miss(constraint, item, gap))
    return found


def told(miss):
    """Return the fault line for one missed contact: the corner, its rule, the distance and what to do."""
    reach = (f"the surface of {miss.item}; name the face it lands on" if miss.kind == "face" else
             f"the edge between those corners of {miss.item}; name the edge it lands on")
    return (f"{miss.constraint.corner}: {named(miss.constraint)} is off {miss.kind}: the corner lies "
            f"{1000 * miss.metres:.1f} mm from {reach}, or change the rule")


def _pierced(sheet, other, tolerance):
    for names, (start, end) in sheet.edges:
        low, high = _box((start, end))
        if _apart(low, high, other.low, other.high):
            continue
        along = sub(end, start)
        hits = []
        for triangle in other.triangles:
            if _apart(low, high, triangle.low, triangle.high):
                continue
            before, after = triangle.height(start), triangle.height(end)
            if before * after >= 0:
                continue
            share = before / (before - after)
            if triangle.over(tuple(x + share * step for x, step in zip(start, along))):
                hits.append((share, abs(before - after)))
        hits.sort()
        cuts, last = [], None
        for share, rise in hits:
            if last is not None and share - last <= _SLACK:
                cuts[-1] = (cuts[-1][0], max(cuts[-1][1], rise))
            else:
                cuts.append((share, rise))
            last = share
        shares = [0.0, *(share for share, _ in cuts), 1.0]
        for index, (share, rise) in enumerate(cuts, 1):
            depth = rise * min(share - shares[index - 1], shares[index + 1] - share)
            if depth > tolerance:
                yield names, depth


def crossings(sheets, tolerance):
    """Return a Crossing for each pair of sheets where an edge of one passes through a face of the other, deepest first.

    An edge crosses a face when it meets the face's plane inside the face and runs on more than `tolerance`
    metres past it both ways. A shared corner and an edge lying in a face are therefore contacts. One place
    where an edge meets two triangles of the other sheet counts once. Pairs whose boxes do not meet are skipped.
    """
    names = list(sheets)
    found = []
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            if _apart(sheets[first].low, sheets[first].high, sheets[second].low, sheets[second].high):
                continue
            hits = [(depth, (owner, other), edge) for owner, other in ((first, second), (second, first))
                    for edge, depth in _pierced(sheets[owner], sheets[other], tolerance)]
            if hits:
                depth, items, edge = max(hits, key=lambda hit: hit[0])
                found.append(Crossing(items, len(hits), depth, edge))
    return sorted(found, key=lambda crossing: -crossing.deepest)
