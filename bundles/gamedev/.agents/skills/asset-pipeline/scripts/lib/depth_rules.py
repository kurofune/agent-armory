"""Depth rules of a folded-sheet blueprint.

One picture gives a marked corner a line of sight and no depth. A panels item's `depth` list states what fixes
it: each rule puts corners on planes, or makes a corner the rigid copy of another corner. Top-level `stations`
name shared coordinates, and `symmetry` names mirror planes and vertical turning axes. This module reads those
fields, orders the solving so each rule follows the coordinates it reads, and measures the file's own
coordinates against the rules. It needs no camera and no third-party package.
"""
from collections import defaultdict
import math
from typing import Callable, NamedTuple

from .panel_geometry import cross, dot, sub

AXES = {"x": 0, "y": 1, "z": 2}
_ALONG = {axis: tuple(float(i == index) for i in range(3)) for axis, index in AXES.items()}
_IDENTITY = tuple(_ALONG.values())
_WHOLE = tuple(AXES.values())
_ORIGIN = (0.0, 0.0, 0.0)
_SPAN_FLOOR = 1e-9
COPY_OF = "copy_of"


class Rule(NamedTuple):
    """One statement that fixes corners: its path in the file, and whether its number is the builder's choice.

    `copied` marks the tie between a copy's corners and its source's, which the item states once for them all.
    """
    name: str
    chosen: bool
    copied: bool = False


def _no_arms(point_of):
    return ()


class Constraint(NamedTuple):
    """Planes one corner lies on.

    `reads` pairs each corner the planes are built from with the axis indices of it they use.
    `planes(point_of)` returns (unit normal, offset) pairs. `normals` holds those normals when no corner's
    position changes them. `arms(point_of)` returns (corner, metres) pairs for a plane or line drawn through
    corners: moving that corner by d across it swings it by atan(d / metres). `through` holds the corners or
    points such a plane (three) or line (two) is drawn through, and `offset` the plane's stated distance from
    them along its normal.
    """
    rule: Rule
    label: str
    corner: str
    reads: tuple
    planes: Callable
    normals: tuple = ()
    arms: Callable = _no_arms
    through: tuple = ()
    offset: float = 0.0


class Link(NamedTuple):
    """One corner as the rigid copy of another: corner = matrix @ source + shift."""
    rule: Rule
    label: str
    corner: str
    source: str
    matrix: tuple
    shift: tuple


class Depth(NamedTuple):
    """Every panels corner by `section.item.corner` name with the file's point, and the rules stated on them.

    `items` gives each corner the `section.item` it belongs to.
    """
    corners: dict
    items: dict
    constraints: tuple
    links: tuple
    problems: tuple


class Group(NamedTuple):
    """Corners that links tie into one unknown point, with those links and the plane rules on its members.

    `maps` gives each member as (matrix, shift): the member is matrix @ point + shift, where point is the first
    member. `parents` gives every other member the (neighbour, link) that leads back to the first. `closing`
    holds each link the others already imply, as the (link, rows, values) the point must satisfy for it to hold.
    """
    members: tuple
    links: tuple
    constraints: tuple
    maps: dict
    parents: dict
    closing: tuple


class Step(NamedTuple):
    """One solve of the group at index `group` with the plane rules whose reads are settled by then.

    A `final` step places the group for good. An earlier step settles only what those rules fix on their own,
    so that a rule elsewhere can read that coordinate before the group is placed.
    """
    group: int
    constraints: tuple
    final: bool


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def finite_vector(value, size):
    """Return whether a value is a list of `size` finite numbers."""
    return isinstance(value, list) and len(value) == size and all(map(_number, value))


def panel_items(blueprint):
    """Yield (`section.item`, item) for every panels item that has an id and named vertices."""
    parts = blueprint.get("parts")
    for section, spec in parts.items() if isinstance(parts, dict) else ():
        items = spec.get("items") if isinstance(spec, dict) else None
        for item in items if isinstance(items, list) else ():
            if (isinstance(item, dict) and item.get("kind") == "panels"
                    and isinstance(item.get("id"), str) and isinstance(item.get("vertices"), dict)):
                yield f"{section}.{item['id']}", item


def one_line(value):
    """Return whether a value is a reason: text on one line, not blank."""
    return isinstance(value, str) and bool(value.strip()) and value.splitlines() == [value]


def _unit(vector, problem):
    length = math.hypot(*vector)
    if length <= 1e-12:
        raise ValueError(problem)
    return tuple(x / length for x in vector)


def mirror_map(normal, through):
    """Return (matrix, shift) of the reflection in the plane through a point with a unit normal."""
    matrix = tuple(tuple((i == j) - 2 * normal[i] * normal[j] for j in range(3)) for i in range(3))
    return matrix, tuple(2 * dot(normal, through) * x for x in normal)


def turn_map(degrees, x, y):
    """Return (matrix, shift) of a turn about the vertical axis at (x, y), counter-clockwise seen from above."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0)), (x - c * x + s * y, y - s * x - c * y, 0.0)


def _reasoned(blueprint, key, problems):
    table = blueprint.get(key, {})
    if not isinstance(table, dict):
        problems.append(f"{key}: expected an object of named entries")
        return
    for name, entry in table.items():
        if isinstance(entry, dict) and one_line(entry.get("why")):
            yield name, entry
        else:
            problems.append(f"{key}.{name}: expected an object with a one-line why")


def read_symmetry(blueprint, problems):
    """Return (planes, axes) of the `symmetry` table: each plane as (unit normal, point), each axis as (x, y)."""
    planes, axes = {}, {}
    for name, entry in _reasoned(blueprint, "symmetry", problems):
        if (set(entry) == {"normal", "through", "why"} and finite_vector(entry["normal"], 3)
                and finite_vector(entry["through"], 3) and any(entry["normal"])):
            planes[name] = (_unit(entry["normal"], ""), tuple(entry["through"]))
        elif set(entry) == {"axis", "why"} and finite_vector(entry["axis"], 2):
            axes[name] = tuple(entry["axis"])
        else:
            problems.append(f"symmetry.{name}: expected a mirror plane (normal, through) or "
                            "a vertical axis (axis: [x, y]), and why")
    return planes, axes


class _Names:
    def __init__(self, blueprint, problems):
        self.items = list(panel_items(blueprint))
        self.corners, self.homes = {}, {}
        self.stations, self.planes, self.axes = {}, {}, {}
        shared = []
        for prefix, item in self.items:
            for name, point in item["vertices"].items():
                if finite_vector(point, 3):
                    full = f"{prefix}.{name}"
                    if full in self.corners:
                        shared.append(f"{full}: two corners share this name")
                    self.corners[full], self.homes[full] = tuple(point), prefix
        if not any("depth" in item for _, item in self.items):
            return
        problems.extend(shared)
        for name, entry in _reasoned(blueprint, "stations", problems):
            axes = [axis for axis in AXES if axis in entry]
            if len(axes) == 1 and len(entry) == 2 and _number(entry[axes[0]]):
                self.stations[name] = (axes[0], entry[axes[0]])
            else:
                problems.append(f"stations.{name}: expected one of x, y or z as a number, and why")
        self.planes, self.axes = read_symmetry(blueprint, problems)

    def own(self, prefix, name):
        if not isinstance(name, str) or f"{prefix}.{name}" not in self.corners:
            raise ValueError(f"unknown corner {name!r}")
        return f"{prefix}.{name}"

    def corner(self, prefix, name):
        for full in (f"{prefix}.{name}", name):
            if isinstance(name, str) and full in self.corners:
                return full
        raise ValueError(f"unknown corner {name!r}")

    def points(self, prefix, refs, count, problem):
        if not isinstance(refs, list) or len(refs) != count:
            raise ValueError(problem)
        return [tuple(ref) if finite_vector(ref, 3) else self.corner(prefix, ref) for ref in refs]

    def targets(self, prefix, entry):
        names = entry.get("corners")
        if not isinstance(names, list) or not names:
            raise ValueError("corners must list the corners this rule fixes")
        return [self.own(prefix, name) for name in names]

    def pairs(self, prefix, pairs):
        if not isinstance(pairs, dict) or not pairs:
            raise ValueError("expected an object pairing each corner with the corner it copies")
        found = [(self.own(prefix, corner), source, self.corner(prefix, source)) for corner, source in pairs.items()]
        for corner, source, full in found:
            if corner == full:
                raise ValueError(f"corner {source!r} cannot copy itself")
        return found


def _at(point_of, ref):
    return ref if isinstance(ref, tuple) else point_of(ref)


def _shown(ref):
    return ref if isinstance(ref, str) else "(" + ", ".join(f"{x:g}" for x in ref) + ")"


def _reads(refs):
    return tuple((ref, _WHOLE) for ref in refs if isinstance(ref, str))


def _steady(planes, refs):
    return () if _reads(refs) else tuple(normal for normal, _ in planes(None))


def _coordinate(names, prefix, rule, kind, entry):
    value = entry[kind]
    if isinstance(value, str):
        if value not in names.stations:
            raise ValueError(f"unknown station {value!r}")
        axis, number = names.stations[value]
        if axis != kind:
            raise ValueError(f"station {value!r} is a {axis} coordinate, not {kind}")
    elif _number(value):
        number = value
    else:
        raise ValueError(f"{kind} must be a number or a station name")
    planes = [(_ALONG[kind], number)]
    return [Constraint(rule, f"{kind} = {value}", corner, (), lambda point_of: planes, (_ALONG[kind],))
            for corner in names.targets(prefix, entry)]


def _shared(names, prefix, rule, kind, entry):
    axis = kind[-1]
    other = names.corner(prefix, entry[kind])
    return [Constraint(rule, f"same {axis} as {entry[kind]}", corner, ((other, (AXES[axis],)),),
                       lambda point_of: [(_ALONG[axis], point_of(other)[AXES[axis]])], (_ALONG[axis],))
            for corner in names.targets(prefix, entry)]


def _on_plane(names, prefix, rule, kind, entry):
    spec, offset = entry[kind], entry.get("offset", 0)
    if not _number(offset):
        raise ValueError("offset must be a distance in metres")
    if isinstance(spec, str):
        if spec not in names.planes:
            raise ValueError(f"unknown symmetry plane {spec!r}")
        normal, through = names.planes[spec]
        fixed = [(normal, dot(normal, through) + offset)]
        refs, text = [], spec

        def planes(point_of):
            return fixed
    else:
        refs = names.points(prefix, spec, 3, "on_plane takes a symmetry plane's name or three corners")
        text = ", ".join(map(_shown, spec))

        def planes(point_of):
            a, b, c = (_at(point_of, ref) for ref in refs)
            normal = _unit(cross(sub(b, a), sub(c, a)), "its three points lie in one line")
            return [(normal, dot(normal, a) + offset)]

    def arms(point_of):
        points = [_at(point_of, ref) for ref in refs]
        found = []
        for index, ref in enumerate(refs):
            if isinstance(ref, str):
                a, b, c = points[index], points[index - 1], points[index - 2]
                base = math.dist(b, c)
                found.append((ref, math.hypot(*cross(sub(b, a), sub(c, a))) / base if base else 0.0))
        return found
    label = f"on plane {text}" + (f" offset {offset:g} m" if offset else "")
    return [Constraint(rule, label, corner, _reads(refs), planes, _steady(planes, refs), arms, tuple(refs), offset)
            for corner in names.targets(prefix, entry)]


def _on_line(names, prefix, rule, kind, entry):
    refs = names.points(prefix, entry[kind], 2, "on_line takes two corners")

    def planes(point_of):
        a, b = (_at(point_of, ref) for ref in refs)
        along = _unit(sub(b, a), "its two points coincide")
        least = min(AXES, key=lambda axis: abs(along[AXES[axis]]))
        first = _unit(cross(along, _ALONG[least]), "")
        second = cross(along, first)
        return [(first, dot(first, a)), (second, dot(second, a))]

    def arms(point_of):
        length = math.dist(*(_at(point_of, ref) for ref in refs))
        return [(ref, length) for ref in refs if isinstance(ref, str)]
    label = "on line " + ", ".join(map(_shown, entry[kind]))
    return [Constraint(rule, label, corner, _reads(refs), planes, _steady(planes, refs), arms, tuple(refs))
            for corner in names.targets(prefix, entry)]


def _mirror(names, prefix, rule, kind, entry):
    name = entry.get("across")
    if not isinstance(name, str) or name not in names.planes:
        raise ValueError(f"across must name a symmetry plane, got {name!r}")
    matrix, shift = mirror_map(*names.planes[name])
    return [Link(rule, f"mirror of {source} across {name}", corner, full, matrix, shift)
            for corner, source, full in names.pairs(prefix, entry[kind])]


def _turn(names, prefix, rule, kind, entry):
    degrees, about = entry.get("deg"), entry.get("about")
    if not _number(degrees):
        raise ValueError("deg must be the turn in degrees, counter-clockwise seen from above")
    if isinstance(about, str) and about in names.axes:
        x, y = names.axes[about]
    elif finite_vector(about, 2):
        x, y = about
    else:
        raise ValueError(f"about must name a symmetry axis or give [x, y], got {about!r}")
    matrix, shift = turn_map(degrees, x, y)
    return [Link(rule, f"{source} turned {degrees:g}° about {_shown(about)}", corner, full, matrix, shift)
            for corner, source, full in names.pairs(prefix, entry[kind])]


def _joins(names, prefix, rule, kind, entry):
    return [Link(rule, f"joins {source}", corner, full, _IDENTITY, _ORIGIN)
            for corner, source, full in names.pairs(prefix, entry[kind])]


KINDS = {
    **dict.fromkeys(AXES, (_coordinate, {"corners"})),
    **{f"same_{axis}": (_shared, {"corners"}) for axis in AXES},
    "on_plane": (_on_plane, {"corners", "offset"}),
    "on_line": (_on_line, {"corners"}),
    "mirror": (_mirror, {"across"}),
    "turn": (_turn, {"deg", "about"}),
    "joins": (_joins, set()),
}


def _stated(names, prefix, name, entry, copied):
    if not isinstance(entry, dict):
        raise ValueError("expected an object")
    kinds = [key for key in entry if key in KINDS]
    if len(kinds) != 1:
        raise ValueError(f"expected exactly one of {', '.join(KINDS)}")
    reasons = [key for key in ("why", "chosen") if key in entry]
    if len(reasons) != 1 or not one_line(entry[reasons[0]]):
        raise ValueError("needs a one-line why, or chosen in its place when the number is the builder's choice")
    parse, options = KINDS[kinds[0]]
    unknown = sorted(set(entry) - {kinds[0], reasons[0]} - options)
    if unknown:
        raise ValueError(f"unknown keys {unknown}")
    return parse(names, prefix, Rule(name, reasons[0] == "chosen", copied), kinds[0], entry)


def read_depth(blueprint):
    """Parse the depth rules of a blueprint. Malformed rules and unknown names come back as problems.

    `stations` and `symmetry` are read only when some panels item carries a `depth` list. The blueprint is one
    whose copies are written out (`panel_copies`): a copy's one rule is named by the item that states it.
    """
    problems = []
    names = _Names(blueprint, problems)
    constraints, links = [], []
    for prefix, item in names.items:
        rules = item.get("depth", [])
        if not isinstance(rules, list):
            problems.append(f"{prefix}.depth: expected a list of rules")
            continue
        copied = COPY_OF in item
        for index, entry in enumerate(rules):
            name = prefix if copied else f"{prefix}.depth[{index}]"
            try:
                for stated in _stated(names, prefix, name, entry, copied):
                    (links if isinstance(stated, Link) else constraints).append(stated)
            except ValueError as error:
                problems.append(f"{name}: {error}")
    return Depth(names.corners, names.homes, tuple(constraints), tuple(links), tuple(problems))


def named(stated):
    """Return a rule's path in the file with what it says about one corner."""
    return f"{stated.rule.name} ({stated.label})"


def _apply(matrix, vector):
    return tuple(dot(row, vector) for row in matrix)


def _transposed(matrix):
    return tuple(zip(*matrix))


def _matmul(a, b):
    return _transposed(tuple(_apply(a, column) for column in zip(*b)))


def _add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def _group(members, links, constraints):
    maps, parents, used, queue = {members[0]: (_IDENTITY, _ORIGIN)}, {}, set(), [members[0]]
    for corner in queue:
        matrix, shift = maps[corner]
        for index, link in enumerate(links):
            if link.source == corner and link.corner not in maps:
                other = link.corner
                maps[other] = (_matmul(link.matrix, matrix), _add(_apply(link.matrix, shift), link.shift))
            elif link.corner == corner and link.source not in maps:
                other, back = link.source, _transposed(link.matrix)
                maps[other] = (_matmul(back, matrix), _apply(back, sub(shift, link.shift)))
            else:
                continue
            parents[other] = (corner, link)
            used.add(index)
            queue.append(other)
    closing = []
    for index, link in enumerate(links):
        if index not in used:
            (matrix, shift), (from_matrix, from_shift) = maps[link.corner], maps[link.source]
            turned = _matmul(link.matrix, from_matrix)
            closing.append((link, tuple(sub(row, other) for row, other in zip(matrix, turned)),
                            sub(_add(_apply(link.matrix, from_shift), link.shift), shift)))
    return Group(tuple(members), tuple(links), tuple(constraints), maps, parents, tuple(closing))


def _outside(span, vector):
    for held in span:
        vector = sub(vector, tuple(dot(held, vector) * x for x in held))
    return vector


def _widen(span, vector):
    rest = _outside(span, vector)
    length = math.hypot(*rest)
    if length > _SPAN_FLOOR:
        span.append(tuple(x / length for x in rest))
    return length > _SPAN_FLOOR


def plan(depth):
    """Return (groups, steps, problems): the groups in file order and the order to solve them in.

    A rule reads single coordinates of other corners. A read is settled once its corner's group is placed, or
    once rules already settled fix that coordinate on their own. A group is placed when every read of its rules
    is settled. Rules that can never be settled form a cycle, which is a problem.
    """
    lead = {name: name for name in depth.corners}

    def find(name):
        while lead[name] != name:
            name = lead[name]
        return name

    for link in depth.links:
        lead[find(link.corner)] = find(link.source)
    members, links, constraints = (defaultdict(list) for _ in range(3))
    problems = []
    for name in depth.corners:
        members[find(name)].append(name)
    for link in depth.links:
        links[find(link.corner)].append(link)
    for constraint in depth.constraints:
        tied = [name for name, _ in constraint.reads if find(name) == find(constraint.corner)]
        problems += [f"{named(constraint)}: reads {name}, which {constraint.corner} is tied to" for name in tied]
        if not tied:
            constraints[find(constraint.corner)].append(constraint)
    groups = [_group(members[home], links[home], constraints[home]) for home in members]
    home = {name: index for index, group in enumerate(groups) for name in group.members}
    spans = [[] for _ in groups]
    for span, group in zip(spans, groups):
        for _, rows, _ in group.closing:
            for row in rows:
                _widen(span, row)

    def inward(corner, direction):
        return _apply(_transposed(groups[home[corner]].maps[corner][0]), direction)

    placed, early, steps, waiting = set(), defaultdict(list), [], list(range(len(groups)))
    solved = [0] * len(groups)

    def settled(read):
        corner, axes = read
        return home[corner] in placed or all(
            math.hypot(*_outside(spans[home[corner]], inward(corner, _IDENTITY[axis]))) <= _SPAN_FLOOR for axis in axes)

    moved = True
    while moved:
        moved = False
        for index in list(waiting):
            ready = [c for c in groups[index].constraints if all(map(settled, c.reads))]
            if len(ready) == len(groups[index].constraints):
                steps.append(Step(index, groups[index].constraints, True))
                placed.add(index)
                waiting.remove(index)
                moved = True
                continue
            fresh = [c for c in ready if c.normals and c not in early[index]]
            early[index] += fresh
            for constraint in fresh:
                for normal in constraint.normals:
                    _widen(spans[index], inward(constraint.corner, normal))
            if len(spans[index]) > solved[index]:
                steps.append(Step(index, tuple(early[index]), False))
                solved[index] = len(spans[index])
                moved = True

    def blocked(index):
        return [(c, {home[read[0]] for read in c.reads if not settled(read)}) for c in groups[index].constraints]

    stuck = set(waiting)
    while stuck:
        needed = {other for index in stuck for _, others in blocked(index) for other in others} & stuck
        if needed == stuck:
            break
        stuck = needed
    if stuck:
        circle = sorted({named(c) for index in stuck for c, others in blocked(index) if others & stuck})
        problems.append("depth rules form a cycle: " + ", ".join(circle))
    return groups, steps, problems


def miss(depth, stated):
    """Return how far, in metres, the file's own coordinates sit from one stated rule."""
    at = depth.corners.__getitem__
    point = at(stated.corner)
    if isinstance(stated, Link):
        return math.dist(point, [dot(row, at(stated.source)) + move for row, move in zip(stated.matrix, stated.shift)])
    return math.hypot(*(dot(normal, point) - offset for normal, offset in stated.planes(at)))


def depth_problems(blueprint, tolerance):
    """Return every fault the file alone shows in its depth fields.

    That is a malformed rule, an unknown corner, station or symmetry name, a cycle, and a corner whose filed
    coordinates sit more than `tolerance` metres off a rule stated on it.
    """
    depth = read_depth(blueprint)
    problems = list(depth.problems)
    if not problems:
        problems += plan(depth)[2]
    for stated in (*depth.constraints, *depth.links):
        try:
            off = miss(depth, stated)
        except ValueError as error:
            problems.append(f"{named(stated)}: {error}")
            continue
        if off > tolerance:
            problems.append(f"{stated.corner}: {1000 * off:.1f} mm off {named(stated)}")
    return problems
