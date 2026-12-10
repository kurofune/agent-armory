"""Copies of a folded sheet.

A part that repeats is stated once. A panels item that holds `mirror` or `turn` in place of corners of its own is
a copy: it names the sheet it repeats and the symmetry that carries that sheet onto it. This module writes every
copy out as the full sheet a builder would otherwise restate, so each tool reads sheets and none reads copies.
It needs no third-party package.
"""
import copy
import math
from typing import NamedTuple

from .depth_rules import COPY_OF, finite_vector, mirror_map, one_line, read_symmetry, turn_map
from .panel_geometry import dot

COPY_KEYS = {"mirror": ("across",), "turn": ("deg", "about")}


class _Declared(NamedTuple):
    label: str
    item: dict


def _is_panels(item):
    return isinstance(item, dict) and item.get("kind") == "panels"


def is_copy(item):
    """Return whether an item of a blueprint as filed is a copy of another sheet."""
    return _is_panels(item) and any(kind in item for kind in COPY_KEYS)


def _point(value):
    return isinstance(value, (list, tuple)) and len(value) == 3 and all(
        type(x) in (int, float) and math.isfinite(x) for x in value)


def _one_of(names):
    return f"name one of {', '.join(sorted(names))}" if names else ""


def _choices(*offers):
    offers = [offer for offer in offers if offer]
    return ", ".join(offers[:-1]) + ("" if len(offers) == 1 else " or " if len(offers) == 2 else ", or ") + offers[-1]


class _Expansion:
    def __init__(self, blueprint, parts):
        self.sheets, self.copies, self.problems = {}, {}, []
        for section, spec in parts.items():
            items = spec.get("items") if isinstance(spec, dict) else None
            for index, item in enumerate(items if isinstance(items, list) else ()):
                name = item.get("id") if _is_panels(item) else None
                named = isinstance(name, str) and bool(name)
                if is_copy(item) and named:
                    self.copies.setdefault(f"{section}.{name}", _Declared(f"parts.{section}.{name}", item))
                elif is_copy(item):
                    self.problems.append(f"parts.{section}.items[{index}]: a copy needs an id of its own")
                elif named:
                    self.sheets.setdefault(f"{section}.{name}", item)
                    if COPY_OF in item:
                        self.problems.append(f"parts.{section}.{name}: {COPY_OF} is written by the tools: remove "
                                             "it, and declare a copy with mirror or turn")
        self.planes, self.axes = read_symmetry(blueprint, []) if self.copies else ({}, {})

    def sheet(self, name, trail=()):
        """Return the full sheet of one named panels item, or None for a copy that cannot be written out."""
        if name in self.sheets:
            return self.sheets[name]
        if name in trail:
            loop = trail[trail.index(name):]
            self.problems.append(f"{self.copies[name].label}: copies form a loop ({' → '.join((*loop, name))}): "
                                 "one of them must state its own vertices and faces")
            self.sheets.update(dict.fromkeys(loop))
            return None
        try:
            found = self._written(name, self.copies[name].item, trail)
        except ValueError as error:
            self.problems.append(f"{self.copies[name].label}: {error}")
            found = None
        return self.sheets.setdefault(name, found)

    def _map(self, kind, item):
        if kind == "mirror":
            across = item.get("across")
            if not isinstance(across, str) or across not in self.planes:
                raise ValueError(f"across names {across!r}, which is no mirror plane: " + _choices(
                    "add it to symmetry (normal, through, why)", _one_of(self.planes)))
            return mirror_map(*self.planes[across])
        degrees, about = item.get("deg"), item.get("about")
        if type(degrees) not in (int, float) or not math.isfinite(degrees):
            raise ValueError("deg must be the turn in degrees, counter-clockwise seen from above")
        if isinstance(about, str) and about in self.axes:
            return turn_map(degrees, *self.axes[about])
        if finite_vector(about, 2):
            return turn_map(degrees, *about)
        raise ValueError(f"about names {about!r}, which is no turning axis: " + _choices(
            "add it to symmetry (axis: [x, y], why)", _one_of(self.axes), "give [x, y]"))

    def _written(self, name, item, trail):
        kinds = [kind for kind in COPY_KEYS if kind in item]
        if len(kinds) != 1:
            raise ValueError("a copy states one of mirror or turn, not both")
        kind, = kinds
        source = item[kind]
        if not isinstance(source, str) or (source not in self.sheets and source not in self.copies):
            raise ValueError(f"{kind} names {source!r}, which is no panels item: name the sheet it copies as "
                             "<section>.<item id>")
        if source == name:
            raise ValueError("copies itself: name the sheet it repeats")
        extra = sorted(set(item) - {"id", "kind", kind, *COPY_KEYS[kind], "why"})
        if extra:
            raise ValueError(f"a copy takes everything but its id from {source}: remove {', '.join(extra)}, or "
                             f"drop {kind} and state the sheet in full")
        if not one_line(item.get("why")):
            raise ValueError("a copy needs a one-line why saying what makes the part repeat")
        matrix, shift = self._map(kind, item)
        found = self.sheet(source, (*trail, name))
        if found is None:
            if name in self.sheets:
                return None
            raise ValueError(f"its source {source} does not expand: fix that copy first")
        vertices = found.get("vertices")
        if not isinstance(vertices, dict) or not all(map(_point, vertices.values())):
            raise ValueError(f"its source {source} has no usable vertices: fix that sheet first")
        sheet = copy.deepcopy(found)
        sheet.update(
            id=item["id"], inferred=list(vertices),
            vertices={corner: [dot(row, point) + move for row, move in zip(matrix, shift)]
                      for corner, point in vertices.items()},
            depth=[{kind: {corner: f"{source}.{corner}" for corner in vertices},
                    **{key: item[key] for key in COPY_KEYS[kind]}, "why": item["why"]}])
        sheet[COPY_OF] = source
        if kind == "mirror" and isinstance(sheet.get("faces"), list):
            sheet["faces"] = [loop[::-1] if isinstance(loop, list) else loop for loop in sheet["faces"]]
        return sheet


def expand_copies(blueprint):
    """Return (blueprint, problems) with every copy written out as a full panels item.

    A copy is its source's item whole: the corners moved by the symmetry, the face loops reversed by a mirror
    so each still winds counter-clockwise from outside, and every other field as the source has it. All its
    corners are `inferred`, since their place comes from the source and no mark is owed. It holds one depth rule
    tying each corner to the source's, and `copy_of` naming the source. A copy that cannot be written out is a
    problem saying what to change, and is left out. The blueprint passed in is not changed; one that states no
    copy comes back as it is.
    """
    parts = blueprint.get("parts") if isinstance(blueprint, dict) else None
    if not isinstance(parts, dict):
        return blueprint, []
    expansion = _Expansion(blueprint, parts)
    if not expansion.copies and not expansion.problems:
        return blueprint, []
    written = {}
    for section, spec in parts.items():
        items = spec.get("items") if isinstance(spec, dict) else None
        if not isinstance(items, list) or not any(map(is_copy, items)):
            written[section] = spec
            continue
        named = [(item, f"{section}.{item.get('id')}" if is_copy(item) else None) for item in items]
        sheets = [(expansion.sheet(name) if name in expansion.copies else None) if name else item
                  for item, name in named]
        written[section] = {**spec, "items": [sheet for sheet in sheets if sheet is not None]}
    return {**blueprint, "parts": written}, expansion.problems


def expanded(blueprint):
    """Return the blueprint with every copy written out. A copy that cannot be is a ValueError saying what to change."""
    sheets, problems = expand_copies(blueprint)
    if problems:
        raise ValueError("\n".join(problems))
    return sheets
