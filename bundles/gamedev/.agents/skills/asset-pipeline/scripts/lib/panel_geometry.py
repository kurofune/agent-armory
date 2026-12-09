"""Geometry shared by the blueprint preflight and measured plate view."""
from collections import defaultdict
import math
from typing import NamedTuple


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))


def face_normal(points):
    """Return the directed area normal of an ordered 3D loop (twice its area)."""
    offsets = [sub(p, points[0]) for p in points]
    return tuple(map(math.fsum, zip(*(cross(a, b) for a, b in zip(offsets, offsets[1:])))))


def _turn(a, b, c):
    return (b[0]-a[0]) * (c[1]-a[1]) - (b[1]-a[1]) * (c[0]-a[0])


def _intersects(a, b, c, d):
    if any(max(p[i], q[i]) < min(r[i], s[i]) for i in (0, 1)
           for p, q, r, s in ((a, b, c, d), (c, d, a, b))):
        return False
    return (_turn(a, b, c) * _turn(a, b, d) <= 0 and
            _turn(c, d, a) * _turn(c, d, b) <= 0)


def triangulate_loop(points):
    """Return winding-preserving triples of corner indices for a simple planar 3D loop."""
    offsets = [sub(p, points[0]) for p in points]
    normal = max((cross(a, b) for a, b in zip(offsets, offsets[1:])), key=lambda n: math.hypot(*n))
    if not any(normal):
        raise ValueError("has no area")
    drop = max(range(3), key=lambda i: abs(normal[i]))
    plane = [tuple(x for i, x in enumerate(p) if i != drop) for p in offsets]
    corners = list(range(len(plane)))
    edges = list(zip(corners, corners[1:] + corners[:1]))
    for i, (a, b) in enumerate(edges):
        for c, d in edges[i+1:]:
            if b != c and a != d and _intersects(plane[a], plane[b], plane[c], plane[d]):
                raise ValueError("loop crosses itself")
    area = math.fsum(_turn((0, 0), plane[a], plane[b]) for a, b in edges)
    if area == 0:
        raise ValueError("has no area")
    winding = 1 if area > 0 else -1
    triangles = []
    while len(corners) > 3:
        for i, b in enumerate(corners):
            a, c = corners[i-1], corners[(i+1) % len(corners)]
            if winding * _turn(plane[a], plane[b], plane[c]) <= 0:
                continue
            if any(all(winding * _turn(plane[u], plane[v], plane[p]) >= 0
                       for u, v in ((a, b), (b, c), (c, a)))
                   for p in corners if p not in (a, b, c)):
                continue
            triangles.append((a, b, c))
            corners.pop(i)
            break
        else:
            raise ValueError("cannot triangulate loop")
    return triangles + [tuple(corners)]


FLAT_DEG = 0.1


def loop_twist(points, tolerance):
    """Return the widest angle in degrees between the triangles a declared flat loop is built from.

    A triangle thinner than the tolerance (a corner on the line between its neighbours) has no direction to compare.
    """
    normals = []
    for triple in triangulate_loop(points):
        a, b, c = (points[i] for i in triple)
        normal = cross(sub(b, a), sub(c, a))
        length = math.hypot(*normal)
        longest = max(math.dist(p, q) for p, q in ((a, b), (b, c), (c, a)))
        if length > tolerance * longest:
            normals.append(tuple(x / length for x in normal))
    return max((math.degrees(math.atan2(math.hypot(*cross(m, n)), dot(m, n)))
                for i, m in enumerate(normals) for n in normals[i+1:]), default=0.0)


class Crease(NamedTuple):
    edge: tuple
    faces: tuple
    angle: float
    kind: str

    @property
    def name(self):
        return "–".join(self.edge)


def panel_creases(item):
    """Yield each shared edge, its incident face indices and its fold seen from outside."""
    owners = defaultdict(list)
    normals = []
    vertices = item["vertices"]
    for i, face in enumerate(item["faces"]):
        normals.append(face_normal([vertices[n] for n in face]))
        for a, b in zip(face, face[1:] + face[:1]):
            owners[tuple(sorted((a, b)))].append((i, a, b))
    for edge, uses in owners.items():
        if len(uses) != 2:
            continue
        (i, a, b), (j, c, _) = uses
        if a == c:
            raise ValueError(f"crease {'–'.join(edge)}: faces must wind in opposite directions along the edge")
        hinge = cross(normals[i], normals[j])
        angle = math.degrees(math.atan2(math.hypot(*hinge), dot(normals[i], normals[j])))
        signed = dot(sub(vertices[b], vertices[a]), hinge)
        kind = "flat" if angle == 0 else "mountain" if signed >= 0 else "valley"
        yield Crease(edge, (i, j), angle, kind)
