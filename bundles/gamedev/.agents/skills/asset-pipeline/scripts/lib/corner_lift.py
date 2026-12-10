"""Meet each corner's line of sight with its depth rules.

The camera is a 2 x 4 matrix taking a root-space point to a pixel with no perspective, so a pixel mark is a
line of sight. Corners tied by links are one unknown point. Its plane rules hold exactly and its marks are then
fitted as closely as the rules allow. A direction that neither fixes is never worked out: it stays where the
file has it, and it is a failure when a rule or a pair of marks was there to fix it.
"""
from collections import defaultdict
import math
from typing import NamedTuple

import numpy as np

from .depth_rules import finite_vector, miss, named, panel_items, plan, read_depth
from .panel_contacts import missed_contacts, told

MARK_PX, UNCERTAIN_PX = 1.5, 4.0
SHALLOW_DEG = 30.0
WEAK_DEG = 5.0
SOURCES = ("fixed", "chosen", "unstated")
_FREE_FLOOR = 1e-9


class Mark(NamedTuple):
    """One pixel reading of a corner and its reading error in pixels."""
    pixel: np.ndarray
    error: float


class Source(NamedTuple):
    """How one corner's depth is known, and where the rules put it.

    `spread_mm` is one standard error along the line of sight, None when the depth is unstated. `moved_mm` is
    the distance from the file's point to `point`. `shallow_deg` is set when the line of sight meets the rules
    at less than SHALLOW_DEG. `weak_deg` is set when the marks' reading errors swing a plane or line that a
    rule on this point is drawn through by more than WEAK_DEG. `off_rule_mm` is the worst distance of the
    file's point from a rule stated on the corner. `off_face_mm` and `off_edge_mm` are set when a plane or line
    rule on the corner is drawn through another item's corners and `point` lies that far from the item's
    surface, or from the edge between the line's two corners. `copy` marks a corner of an item stated as a copy:
    `source` is then its source corner's, which the table counts once, on the original.
    """
    corner: str
    source: str
    marked: bool
    rules: str
    point: np.ndarray
    spread_mm: float | None
    moved_mm: float | None
    shallow_deg: float | None
    weak_deg: float | None
    off_rule_mm: float
    off_face_mm: float | None = None
    off_edge_mm: float | None = None
    copy: bool = False


class Lifted(NamedTuple):
    """The outcome for a whole blueprint.

    `sources` covers every marked corner and every corner a rule places. `failures` are faults that make
    the lifted points unusable. `disobeyed` lists filed corners that sit off a stated rule. `weak` lists the
    rules a reading error swings by more than WEAK_DEG. `silent` counts corners with neither a mark nor a
    rule. `ruled` says whether the blueprint states any depth rule. `off_face` lists the plane and line rules
    whose lifted corner lies off the item they are drawn through.
    """
    sources: tuple
    failures: tuple
    disobeyed: tuple
    weak: tuple
    silent: int
    ruled: bool
    off_face: tuple = ()


class _Placed(NamedTuple):
    points: dict
    free: np.ndarray
    gain: dict
    faults: tuple


def read_marks(view, corners):
    """Return (marks, problems): the view file's observed pixels by corner, each with its reading error.

    An observation is a problem when it names no corner, when its pixel is not two finite numbers, or when
    its `uncertain` is not true or false.
    """
    observed = view.get("observed", {})
    if not isinstance(observed, dict):
        return {}, ["observed: expected an object of named observations"]
    marks, problems = {}, []
    for name, seen in observed.items():
        if name not in corners:
            problems.append(f"{name}: observation names no declared vertex (pixel error unavailable)")
        elif not (isinstance(seen, dict) and finite_vector(seen.get("pixel"), 2)):
            problems.append(f"{name}: expected 2 finite coordinates")
        elif not isinstance(seen.get("uncertain", False), bool):
            problems.append(f"{name}: uncertain must be true or false")
        else:
            marks[name] = Mark(np.array(seen["pixel"], float), UNCERTAIN_PX if seen.get("uncertain") else MARK_PX)
    return marks, problems


def _solve(rows, values, floor):
    left, sizes, right = np.linalg.svd(rows)
    rank = int((sizes > floor).sum())
    return right[:rank].T @ ((left[:, :rank].T @ values) / sizes[:rank]), right[rank:].T


class Lifter:
    """Places every group of a blueprint's corners for a camera and a set of marks."""

    def __init__(self, depth, groups, steps, marks, tolerance):
        self.filed = {name: np.array(point, float) for name, point in depth.corners.items()}
        self.items, self.groups, self.marks, self.tolerance = depth.items, groups, marks, tolerance
        self.maps = [{member: (np.array(matrix), np.array(shift)) for member, (matrix, shift) in group.maps.items()}
                     for group in groups]
        self.closing = [[(link, np.array(rows), np.array(values)) for link, rows, values in group.closing]
                        for group in groups]
        self.home = {member: index for index, group in enumerate(groups) for member in group.members}
        self.steps = [step for step in steps if groups[step.group].constraints or groups[step.group].links]
        self.after = {}
        for first, step in enumerate(self.steps):
            if not step.final:
                continue
            touched, chain = {step.group}, [first]
            for later in range(first + 1, len(self.steps)):
                reads = {self.home[name] for c in self.steps[later].constraints for name, _ in c.reads}
                if self.steps[later].group in touched or reads & touched:
                    touched.add(self.steps[later].group)
                    chain.append(later)
            self.after[step.group] = chain

    def _rules(self, step, points):
        maps = self.maps[step.group]
        rows, values, owners, faults = [], [], [], []
        for constraint in step.constraints:
            turn, move = maps[constraint.corner]
            try:
                planes = constraint.planes(points.__getitem__)
            except ValueError as error:
                faults.append(f"{named(constraint)}: {error}")
                continue
            for normal, offset in planes:
                rows.append(np.array(normal) @ turn)
                values.append(offset - np.dot(normal, move))
                owners.append(constraint)
        for link, block, target in self.closing[step.group]:
            rows.extend(block)
            values.extend(target)
            owners.extend([link] * 3)
        point, free = np.zeros(3), np.eye(3)
        if rows:
            rows, values = np.array(rows), np.array(values)
            point, free = _solve(rows, values, 1e-6)
            off = np.abs(rows @ point - values)
            clashing = [owner for owner, size in zip(owners, off) if size > self.tolerance]
            if clashing:
                faults.append(f"{clashing[0].corner}: rules clash by {1000 * off.max():.1f} mm: "
                              + ", ".join(dict.fromkeys(map(named, clashing))))
        return point, free, owners, faults

    def _place(self, step, points, camera, marks):
        group, maps = self.groups[step.group], self.maps[step.group]
        view, origin = camera[:, :3], camera[:, 3]
        point, free, owners, faults = self._rules(step, points)
        ruled = free
        seen = [(member, marks[member]) for member in group.members if member in marks] if step.final else []
        if seen and free.shape[1]:
            sight = np.vstack([view @ maps[member][0] for member, _ in seen])
            target = np.concatenate([mark.pixel - origin - view @ maps[member][1] for member, mark in seen])
            weight = np.repeat([1 / mark.error for _, mark in seen], 2)
            nudge, still = _solve((sight @ free) * weight[:, None], (target - sight @ point) * weight,
                                  1e-7 * np.linalg.norm(view[0]) * weight.max())
            point, free = point + free @ nudge, free @ still
        gain = dict.fromkeys(group.members)
        if free.shape[1]:
            anchors = [member for member, _ in seen] or group.members
            kept = np.mean([maps[member][0].T @ (self.filed[member] - maps[member][1]) for member in anchors], axis=0)
            unruled = ruled.shape[1] == 3
            paired = any(not np.allclose(maps[member][0], maps[seen[0][0]][0]) for member, _ in seen[1:])
            if seen and (paired or not unruled):
                stated = dict.fromkeys(named(owner) for owner in (*owners, *(group.links if paired else ())))
                faults.append(f"{', '.join(sorted(member for member, _ in seen))}: nothing fixes the depth: "
                              f"{', '.join(stated)} leave{'s' * (len(stated) == 1)} the line of sight free")
            if seen and unruled:
                point, free = kept, np.eye(3)
            else:
                point = point + free @ (free.T @ (kept - point))
        elif seen and ruled.shape[1]:
            forward = np.cross(view[0], view[1])
            lever = ruled @ np.linalg.pinv(sight @ ruled / np.linalg.norm(view[0]))
            gain = {member: float(np.linalg.norm(forward / np.linalg.norm(forward) @ maps[member][0] @ lever))
                    for member in group.members}
        else:
            gain = dict.fromkeys(group.members, 0.0)
        placed = {member: turn @ point + move for member, (turn, move) in maps.items()}
        return _Placed(placed, free, gain, tuple(faults))

    def lift(self, camera, marks, start=None, only=None):
        """Return (points, placed groups by index); `only` runs those steps again over the points in `start`."""
        points, placed = dict(self.filed if start is None else start), {}
        for index in range(len(self.steps)) if only is None else only:
            step = self.steps[index]
            result = self._place(step, points, camera, marks)
            points.update(result.points)
            if step.final:
                placed[step.group] = result
        return points, placed

    def spread(self, camera, points, camera_modes):
        """Return ({corner: standard error in millimetres along the line of sight}, {corner: reach in metres}).

        Each mark is moved by its reading error and each camera mode is applied, both ways; the corners that
        depend on it are placed again. The larger of the two moves along the line of sight counts, so two
        large moves the same way cannot cancel, and the counts add in quadrature. A corner's reach is how far
        the marks' reading errors alone move it, in any direction, counted the same way.
        """
        forward = np.cross(camera[0, :3], camera[1, :3])
        forward /= np.linalg.norm(forward)
        along, around = dict.fromkeys(points, 0.0), dict.fromkeys(points, 0.0)

        def add(moved, groups, totals):
            for index in groups:
                for name in self.groups[index].members:
                    shifts = [side[name] - points[name] for side in moved]
                    for total, sizes in zip(totals, ([forward @ shift for shift in shifts], shifts)):
                        total[name] += max(np.dot(size, size) for size in sizes)

        for index, chain in self.after.items():
            for member in self.groups[index].members:
                mark = self.marks.get(member)
                for step in np.eye(2) * mark.error if mark else ():
                    add([self.lift(camera, {**self.marks, member: mark._replace(pixel=mark.pixel + sign * step)},
                                   points, chain)[0] for sign in (1, -1)],
                        {self.steps[i].group for i in chain}, (along, around))
        for mode in camera_modes:
            add([self.lift(camera + sign * mode, self.marks)[0] for sign in (1, -1)], self.after, (along,))
        return ({name: 1000 * math.sqrt(value) for name, value in along.items()},
                {name: math.sqrt(value) for name, value in around.items()})

    def weak_rules(self, points, reach):
        """Return (rule, corner, degrees) for each plane or line drawn through corners too close together.

        A rule swings by atan(reach / arm) when a corner it is drawn through moves by its reach. The corner
        is the one that swings the rule most, and the rule is listed when that swing passes WEAK_DEG.
        """
        found = []
        for step in self.steps:
            for constraint in step.constraints if step.final else ():
                swings = [(math.degrees(math.atan2(reach[name], arm)), name)
                          for name, arm in constraint.arms(points.__getitem__)]
                if swings and max(swings)[0] > WEAK_DEG:
                    found.append((constraint, max(swings)[1], max(swings)[0]))
        return found

    def _trail(self, index, member):
        found, parents = set(), self.groups[index].parents
        while member in parents:
            member, link = parents[member]
            found.add(link)
        return found

    def describe(self, placed):
        """Return ({corner: source index into SOURCES}, {corner: the rules that fix it, as text}).

        A rule that reads one coordinate of a corner takes the source of that coordinate: unstated when
        nothing fixes it there, even if the rest of that corner is fixed, and the reverse.
        """
        level = dict.fromkeys(self.filed, 2)
        own, text, loose, base, holding = defaultdict(list), {}, {}, {}, {}
        for index, result in placed.items():
            group = self.groups[index]
            for stated in (*group.constraints, *group.links):
                own[stated.corner].append(stated)
            for member in group.members:
                loose[member] = self.maps[index][member][0] @ result.free
            ruled = {constraint.corner for constraint in group.constraints}
            holders = [member for member in group.members if member in ruled or member in self.marks]
            first = self._trail(index, holders[0]) if holders else set()
            carried = {link for holder in holders for link in self._trail(index, holder) ^ first}
            holding[index] = (holders, first)
            base[index] = int(max([c.rule.chosen for c in group.constraints]
                                  + [link.rule.chosen for link, _, _ in group.closing]
                                  + [link.rule.chosen for link in carried], default=0))

        def read(name, axes):
            if name not in loose or (np.abs(loose[name][list(axes)]) > _FREE_FLOOR).any():
                return 2
            return base[self.home[name]]

        rising = True
        while rising:
            rising = False
            for index in placed:
                worst = max([base[index], *(read(*r) for c in self.groups[index].constraints for r in c.reads)])
                rising |= worst > base[index]
                base[index] = worst
        for index, result in placed.items():
            holders, first = holding[index]
            for member in self.groups[index].members:
                text[member] = "; ".join(stated.label + (" (chosen)" if stated.rule.chosen else "")
                                         for stated in own[member])
                if not result.free.shape[1]:
                    others = [holder for holder in holders if holder != member]
                    text[member] = text[member] or "tied to " + ", ".join(
                        other.removeprefix(self.items[member] + ".") for other in others)
                    joining = self._trail(index, member) ^ first
                    level[member] = max([base[index], *(link.rule.chosen for link in joining)])
        return level, text


def lift_blueprint(blueprint, view, camera, camera_modes=()):
    """Place every ruled corner of a blueprint from one view's marks and report each corner's depth source.

    Every mark is checked before anything is solved: a bad mark, like a bad rule, comes back as a failure with
    no corner placed. `camera_modes` are 2 x 4 changes to the camera, one per independent direction of its fit
    error; an empty sequence leaves the camera's own error out of each corner's spread.
    """
    depth = read_depth(blueprint)
    marks, unread = read_marks(view, depth.corners)
    tolerance = blueprint.get("tolerance", 0.01)
    ruled = bool(depth.constraints or depth.links)
    groups, steps, cycles = plan(depth) if ruled and not depth.problems else ([], [], [])
    failures = [*depth.problems, *unread, *cycles]
    copied = {link.corner for link in depth.links if link.rule.copied}
    if failures or not ruled:
        sources = tuple(Source(name, SOURCES[2], True, "", np.array(depth.corners[name], float), None, None, None,
                               None, 0.0, copy=name in copied) for name in depth.corners if name in marks)
        return Lifted(sources, tuple(failures), (), (), len(depth.corners) - len(sources), ruled)
    lifter = Lifter(depth, groups, steps, marks, tolerance)
    points, placed = lifter.lift(camera, marks)
    failures = [fault for result in placed.values() for fault in result.faults]
    level, text = lifter.describe(placed)
    spread, reach = lifter.spread(camera, points, camera_modes)
    weak, swing = [], defaultdict(float)
    for constraint, read, degrees in lifter.weak_rules(points, reach):
        weak.append(f"{constraint.corner}: {named(constraint)} is weak: the reading error on {read} "
                    f"swings it {degrees:.0f}°")
        swing[lifter.home[constraint.corner]] = max(swing[lifter.home[constraint.corner]], degrees)
    off, disobeyed = defaultdict(float), []
    for stated in (*depth.constraints, *depth.links):
        try:
            size = miss(depth, stated)
        except ValueError:
            continue
        off[stated.corner] = max(off[stated.corner], size)
        if size > tolerance:
            disobeyed.append(f"{stated.corner}: {1000 * size:.1f} mm off {named(stated)}")
    missed = [(found.constraint.corner, found.kind, 1000 * found.metres, told(found)) for found in missed_contacts(
        blueprint, depth, tolerance, lambda name: tuple(map(float, points[name])))]

    def worst(corner, kind):
        return max((size for name, shape, size, _ in missed if (name, shape) == (corner, kind)), default=None)

    sources = []
    for index, group in enumerate(groups):
        result = placed.get(index)
        for member in group.members:
            if result is None and member not in marks:
                continue
            stated = level[member] < 2
            shallow = stated and result.gain[member] and math.degrees(math.atan2(1, result.gain[member]))
            sources.append(Source(
                member, SOURCES[level[member]], member in marks, text.get(member, ""), points[member],
                spread[member] if stated else None,
                None if result is None else 1000 * float(np.linalg.norm(points[member] - lifter.filed[member])),
                shallow if shallow and shallow < SHALLOW_DEG else None, swing.get(index), 1000 * off[member],
                worst(member, "face"), worst(member, "edge"), member in copied))
    order = {name: i for i, name in enumerate(depth.corners)}
    sources.sort(key=lambda source: order[source.corner])
    return Lifted(tuple(sources), tuple(failures), tuple(disobeyed), tuple(weak), len(depth.corners) - len(sources),
                  True, tuple(line for *_, line in missed))


def place_corners(blueprint, lifted):
    """Write the lifted points into the blueprint's vertices, to 8 decimals. Return how many corners changed."""
    def rounded(point):
        return [round(float(x), 8) + 0.0 for x in point]

    lifted_to = {source.corner: rounded(source.point) for source in lifted.sources if source.moved_mm is not None}
    changed = 0
    for prefix, item in panel_items(blueprint):
        for vertex, point in item["vertices"].items():
            new = lifted_to.get(f"{prefix}.{vertex}")
            if new is not None and new != rounded(point):
                item["vertices"][vertex] = new
                changed += 1
    return changed


def depth_report(blueprint, view, camera, camera_modes, require_sources=False):
    """Return (lines, failures): the depth-source table of one view, and what fails the check.

    `camera_modes` is None when the camera fit's own error could not be worked out; the table then says so.
    A corner of a copy reads `copy` and is counted as one, so `fixed` and `chosen` count the originals alone.
    `require_sources` also fails every measured corner with no depth source, every weak rule and every plane
    or line rule whose corner lies off the item it is drawn through.
    """
    lifted = lift_blueprint(blueprint, view, camera, camera_modes or ())
    measured = [source for source in lifted.sources if source.marked]
    unseen = [source for source in lifted.sources if not source.marked]

    def count(rows, extra=0):
        sizes = [sum(source.source == kind and not source.copy for source in rows) for kind in SOURCES]
        sizes[2] += extra
        copies = sum(source.copy for source in rows)
        return ", ".join(f"{size} {kind}" for size, kind in zip(sizes, SOURCES)) + (
            f", {copies} cop{'y' if copies == 1 else 'ies'}" if copies else "")

    def corners(size, kind=""):
        return f"{size} {kind}corner" + "s" * (size != 1)

    tally = f"Depth: {corners(len(measured), 'measured ')}: {count(measured)}"
    failures = [*lifted.failures, *lifted.disobeyed]
    if require_sources:
        failures += [f"{source.corner}: measured corner with no depth source"
                     for source in measured if source.source == SOURCES[2]]
        failures += lifted.weak
        failures += lifted.off_face
    if not lifted.ruled:
        return [tally + " (the blueprint states no depth rules)"], failures
    shallow = sum(source.shallow_deg is not None for source in lifted.sources)
    weak = sum(source.weak_deg is not None for source in lifted.sources)
    off = {"face": sum(source.off_face_mm is not None for source in lifted.sources),
           "edge": sum(source.off_edge_mm is not None for source in lifted.sources)}
    missed = "".join(f", {size} off {kind}" for kind, size in off.items() if size)
    lines = [f"{tally}; {shallow} shallow, {weak} weak{missed}. {corners(len(unseen) + lifted.silent)} not in the "
             f"picture: {count(unseen, lifted.silent)}."]
    if lifted.failures and not lifted.sources:
        return lines, failures
    camera_note = ("and the camera fit's own error" if camera_modes else
                   "without the camera fit's own error, which its fit landmarks leave open")
    lines.append(f"± mm is one standard error along the line of sight: each mark's reading error "
                 f"({MARK_PX:g} px, {UNCERTAIN_PX:g} px when uncertain) {camera_note}.")
    limit = 1000 * blueprint.get("tolerance", 0.01)

    def flags(source):
        found = [f"off rule {source.off_rule_mm:.1f}"] if source.off_rule_mm > limit else []
        found += [f"off face {source.off_face_mm:.1f} mm"] if source.off_face_mm is not None else []
        found += [f"off edge {source.off_edge_mm:.1f} mm"] if source.off_edge_mm is not None else []
        found += [f"weak {source.weak_deg:.0f}°"] if source.weak_deg is not None else []
        found += [f"shallow {source.shallow_deg:.0f}°"] if source.shallow_deg is not None else []
        return ", ".join(found)

    def number(value):
        return f"{'—':>8}" if value is None else f"{value:8.1f}"

    width = max(len(source.corner) for source in lifted.sources)
    wide = max(len(flags(source)) for source in lifted.sources)
    lines.append(f"{'corner':{width}}  mark  source      ± mm  moved mm  {'flag':{max(wide, 14)}}  rule")
    for source in lifted.sources:
        still = source.spread_mm is None and (source.moved_mm or 0) < 0.05
        lines.append(f"{source.corner:{width}}  {'yes' if source.marked else 'no':4}  "
                     f"{'copy' if source.copy else source.source:8}"
                     f"{number(source.spread_mm)}  {number(None if still else source.moved_mm)}  "
                     f"{flags(source):{max(wide, 14)}}  {source.rules}".rstrip())
    return lines, failures
