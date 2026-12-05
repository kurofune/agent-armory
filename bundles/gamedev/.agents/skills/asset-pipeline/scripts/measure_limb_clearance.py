#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy"]
# ///
"""Measure how far a rigged humanoid's arms sink into its torso across every frame of every clip.

A limb vertex is an arm, forearm, hand or finger vertex that stands clear of the torso at rest;
it counts as inside when, in a posed frame, it lies more than 1 cm under the torso's surface.
The torso is read in each frame as a stack of star-shaped sections, one per spine bone, from the
posed trunk vertices (see LimbProbe). The score of a clip is its worst frame's share of limb
vertices inside. A character passes when every clip stays at or under `--max-share`.

Self-tests (numpy only):
  uv run measure_limb_clearance.py --test
Measure or check character GLBs (runs inside Blender, which poses the skinned mesh):
  Blender --background --python measure_limb_clearance.py -- <glb...> [--max-share 0.01] [--frame-step 2]
"""

from __future__ import annotations

import argparse
import sys

import numpy as np

sys.dont_write_bytecode = True

LIMB_BONES = ("Arm", "ForeArm", "Hand")
SPINE_CHAIN = ("Hips", "Spine", "Spine1", "Spine2", "Neck")
TORSO_BONES = ("Hips", "Spine", "Spine1", "Spine2", "LeftShoulder", "RightShoulder")
Y_BINS = 4
THETA_BINS = 16
MIN_BIN_SAMPLES = 3
REST_MARGIN = 0.03
INSIDE_DEPTH = 0.01
MAX_SHARE = 0.01
FRAME_STEP = 2


def is_limb_bone(name: str) -> bool:
    """Return True for Mixamo-style left/right arm, forearm, hand, or finger bone names."""
    short = name.split(":")[-1]
    for side in ("Left", "Right"):
        if short.startswith(side):
            rest = short[len(side) :]
            if rest in LIMB_BONES or rest.startswith("Hand"):
                return True
    return False


def is_torso_bone(name: str) -> bool:
    """Return True for trunk and clavicle bones that bound the torso volume."""
    return name.split(":")[-1] in TORSO_BONES


def limb_side(name: str) -> str:
    """Return 'Left' or 'Right' for a sided Mixamo bone name."""
    short = name.split(":")[-1]
    return "Left" if short.startswith("Left") else "Right"


def polar(local: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Height along the bone (its Y), angle and radius around it, for bone-space points."""
    return local[:, 1], np.arctan2(local[:, 2], local[:, 0]), np.hypot(local[:, 0], local[:, 2])


class Section:
    """One stretch of torso around one spine bone, as a star-shaped profile in that bone's space.

    The surface radius of each height-and-angle bin is the median radius of the torso samples in
    it, so stray clothing, rings, or folded normals cannot move it; sparse bins claim nothing.
    """

    def __init__(self, local: np.ndarray, y_range: tuple[float, float]) -> None:
        self.y0, self.y1 = y_range
        y, theta, r = polar(local)
        yb, tb = self._bins(y, theta)
        self.radius = np.full((Y_BINS, THETA_BINS), np.nan)
        for i in range(Y_BINS):
            for j in range(THETA_BINS):
                sel = (yb == i) & (tb == j)
                if sel.sum() >= MIN_BIN_SAMPLES:
                    self.radius[i, j] = np.median(r[sel])

    def _bins(self, y: np.ndarray, theta: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        span = max(self.y1 - self.y0, 1e-6)
        yb = np.floor((y - self.y0) / span * Y_BINS).astype(np.int64)
        tb = np.floor((theta + np.pi) / (2 * np.pi) * THETA_BINS).astype(np.int64) % THETA_BINS
        return yb, tb

    def clearance(self, local: np.ndarray) -> np.ndarray:
        """Radius minus the surface radius at each point's bin; +inf off the section."""
        y, theta, r = polar(local)
        yb, tb = self._bins(y, theta)
        out = np.full(len(local), np.inf)
        on = (yb >= 0) & (yb < Y_BINS)
        surface = self.radius[yb[on], tb[on]]
        known = ~np.isnan(surface)
        idx = np.flatnonzero(on)[known]
        out[idx] = r[idx] - surface[known]
        return out


def torso_clearance(
    points: np.ndarray,
    frames: list[np.ndarray],
    samples: list[np.ndarray],
    ranges: list[tuple[float, float]],
) -> tuple[np.ndarray, np.ndarray]:
    """Clearance of each point from the torso, and the world direction out of it.

    `frames` are the 4x4 world matrices of the spine bones in this pose, `samples` the torso points
    of each stretch in this pose, and `ranges` each stretch's height span along its bone.
    """
    best = np.full(len(points), np.inf)
    way = np.zeros_like(points)
    for mat, pts, y_range in zip(frames, samples, ranges):
        inv = np.linalg.inv(mat)
        section = Section(pts @ inv[:3, :3].T + inv[:3, 3], y_range)
        local = points @ inv[:3, :3].T + inv[:3, 3]
        clear = section.clearance(local)
        better = clear < best
        radial = local * np.array([1.0, 0.0, 1.0])
        radial /= np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1e-9)
        way[better] = radial[better] @ mat[:3, :3].T
        best[better] = clear[better]
    return best, way


def run_self_tests() -> None:
    rng = np.random.default_rng(7)
    n = 6000
    ang = rng.uniform(-np.pi, np.pi, n)
    h = rng.uniform(0.0, 0.6, n)
    radius = 0.3 + 0.05 * np.cos(ang)
    torso = np.stack([radius * np.cos(ang), h, radius * np.sin(ang)], axis=1)
    outlier = np.stack([rng.uniform(-0.02, 0.02, 40), rng.uniform(0.1, 0.5, 40), np.full(40, 0.45)], axis=1)
    samples = np.vstack([torso, outlier])
    eye = np.eye(4)

    pts = np.array([
        [0.0, 0.3, 0.0],
        [0.2, 0.3, 0.0],
        [0.0, 0.3, 0.4],
        [0.6, 0.3, 0.0],
        [0.0, 0.9, 0.0],
    ])
    clear, way = torso_clearance(pts, [eye], [samples], [(0.0, 0.6)])
    assert clear[0] < -0.25 and clear[1] < -0.1, clear
    assert clear[2] > 0.05 and clear[3] > 0.2 and np.isinf(clear[4]), clear
    assert way[1][0] > 0.99, way

    turn = np.eye(4)
    turn[:3, :3] = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    turn[:3, 3] = [1.0, 0.0, 0.0]
    moved = samples @ turn[:3, :3].T + turn[:3, 3]
    clear2, _ = torso_clearance(pts @ turn[:3, :3].T + turn[:3, 3], [turn], [moved], [(0.0, 0.6)])
    assert np.allclose(clear[:4], clear2[:4]) and np.isinf(clear2[4]), (clear, clear2)

    sparse = Section(np.array([[0.3, 0.1, 0.0], [0.3, 0.2, 0.0]]), (0.0, 0.6))
    assert np.isinf(sparse.clearance(np.array([[0.0, 0.15, 0.0]]))).all()

    assert is_limb_bone("mixamorig:RightForeArm") and is_limb_bone("mixamorig:LeftHandIndex2")
    assert is_limb_bone("mixamorig:LeftArm") and not is_limb_bone("mixamorig:LeftShoulder")
    assert not is_limb_bone("mixamorig:RightUpLeg") and not is_limb_bone("mixamorig:Spine2")
    assert is_torso_bone("mixamorig:Hips") and is_torso_bone("mixamorig:LeftShoulder")
    assert not is_torso_bone("mixamorig:Head") and not is_torso_bone("mixamorig:LeftUpLeg")
    assert limb_side("mixamorig:LeftHandPinky1") == "Left" and limb_side("mixamorig:RightArm") == "Right"
    print("measure_limb_clearance.py self-tests PASS")


class LimbProbe:
    """Measures one skinned humanoid in Blender: how many of its clear-at-rest limb vertices sit
    inside its torso in the current pose.

    Build it in the rest pose. Torso samples are the trunk and collarbone vertices between the
    hip and neck joints, each assigned at rest to the stretch of spine (Hips, Spine, Spine1, Spine2)
    whose height it lies at, whatever bone its skin weights favour.
    """

    def __init__(self, mesh_objs, arm_obj) -> None:
        self.mesh_objs = list(mesh_objs) if isinstance(mesh_objs, (list, tuple)) else [mesh_objs]
        self.mesh_obj = self.mesh_objs[0]
        self.arm_obj = arm_obj
        dominant: list[str] = []
        for mesh_obj in self.mesh_objs:
            names = {g.index: g.name for g in mesh_obj.vertex_groups}
            for v in mesh_obj.data.vertices:
                best = max(v.groups, key=lambda g: g.weight, default=None)
                dominant.append(names.get(best.group, "") if best else "")
        prefix = next(b.name for b in arm_obj.data.bones if b.name.endswith("Hips"))[: -len("Hips")]
        self.chain = [prefix + b for b in SPINE_CHAIN]
        co = self.posed()
        frames = self.frames()
        heads = [f[:3, 3] for f in frames] + [self._head(self.chain[-1])]
        lo, hi = heads[0][2], heads[-1][2]
        trunk = np.array(
            [i for i, n in enumerate(dominant) if is_torso_bone(n) and lo <= co[i, 2] <= hi],
            dtype=np.int64,
        )
        self.samples: list[np.ndarray] = []
        self.ranges: list[tuple[float, float]] = []
        for k in range(len(frames)):
            sel = trunk[(co[trunk, 2] >= heads[k][2]) & (co[trunk, 2] < heads[k + 1][2])]
            inv = np.linalg.inv(frames[k])
            y = (co[sel] @ inv[:3, :3].T + inv[:3, 3])[:, 1]
            self.samples.append(sel)
            self.ranges.append((float(y.min()), float(y.max())) if len(y) else (0.0, 0.0))
        limb = np.array([i for i, n in enumerate(dominant) if is_limb_bone(n)], dtype=np.int64)
        clear, _ = self.clearance(co, limb)
        keep = limb[clear > REST_MARGIN]
        self.keep = {
            side: np.array([i for i in keep if limb_side(dominant[i]) == side], dtype=np.int64)
            for side in ("Left", "Right")
        }
        self.torso_count = len(trunk)

    def _head(self, bone: str) -> np.ndarray:
        return np.array(self.arm_obj.matrix_world @ self.arm_obj.pose.bones[bone].head)

    def frames(self) -> list[np.ndarray]:
        world = np.array(self.arm_obj.matrix_world)
        return [world @ np.array(self.arm_obj.pose.bones[b].matrix) for b in self.chain[:-1]]

    def posed(self) -> np.ndarray:
        import bpy

        bpy.context.view_layer.update()
        deps = bpy.context.evaluated_depsgraph_get()
        parts: list[np.ndarray] = []
        for mesh_obj in self.mesh_objs:
            ev = mesh_obj.evaluated_get(deps)
            me = ev.to_mesh()
            co = np.empty(len(me.vertices) * 3)
            me.vertices.foreach_get("co", co)
            ev.to_mesh_clear()
            mat = np.array(mesh_obj.matrix_world)
            parts.append(co.reshape(-1, 3) @ mat[:3, :3].T + mat[:3, 3])
        return np.vstack(parts) if len(parts) > 1 else parts[0]

    def clearance(self, co: np.ndarray, idx: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return torso_clearance(co[idx], self.frames(), [co[s] for s in self.samples], self.ranges)

    def read(self) -> tuple[dict[str, float], dict[str, np.ndarray | None]]:
        """Per side: share of limb vertices inside the torso, and the mean way out of it."""
        co = self.posed()
        shares: dict[str, float] = {}
        ways: dict[str, np.ndarray | None] = {}
        inside_total = 0
        for side, idx in self.keep.items():
            clear, way = self.clearance(co, idx)
            inside = clear < -INSIDE_DEPTH
            shares[side] = float(inside.mean()) if len(idx) else 0.0
            inside_total += int(inside.sum())
            mean = way[inside].sum(axis=0) if inside.any() else None
            ways[side] = mean / np.linalg.norm(mean) if mean is not None and np.linalg.norm(mean) > 1e-9 else None
        shares["all"] = inside_total / max(sum(len(i) for i in self.keep.values()), 1)
        return shares, ways


def measure_glb(glb: str, max_share: float = MAX_SHARE, frame_step: int = FRAME_STEP) -> int:
    """Load a rigged GLB in Blender, check every action clip, and return 0 iff all stay <= `max_share`."""
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb)
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    skinned = [
        o
        for o in bpy.data.objects
        if o.type == "MESH"
        and "icosphere" not in o.name.lower()
        and any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)
    ]
    mesh_objs = skinned or [max((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: len(o.data.vertices))]

    actions = sorted(bpy.data.actions, key=lambda a: a.name)
    if arm.animation_data is None:
        arm.animation_data_create()
    arm.animation_data.action = None
    for track in list(arm.animation_data.nla_tracks):
        arm.animation_data.nla_tracks.remove(track)
    for pb in arm.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    probe = LimbProbe(mesh_objs, arm)
    n_keep = sum(len(i) for i in probe.keep.values())
    print(f"LIMB {glb}: {n_keep} limb vertices clear of {probe.torso_count} torso vertices at rest")

    worst_all = 0.0
    for act in actions:
        arm.animation_data.action = act
        f0, f1 = (int(round(x)) for x in act.frame_range)
        worst, worst_f = 0.0, f0
        for f in range(f0, f1 + 1, frame_step):
            bpy.context.scene.frame_set(f)
            share = probe.read()[0]["all"]
            if share > worst:
                worst, worst_f = share, f
        worst_all = max(worst_all, worst)
        print(f"LIMB clip={act.name} frames={f0}..{f1} worst_inside_share={worst:.4f} at frame {worst_f}")
    verdict = "PASS" if worst_all <= max_share else "FAIL"
    print(f"LIMB {verdict} {glb} worst_inside_share={worst_all:.4f} limit={max_share}")
    return 0 if verdict == "PASS" else 1


def main(argv: list[str] | None = None) -> int:
    raw = argv if argv is not None else (sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic numpy unit tests")
    parser.add_argument("--max-share", type=float, default=MAX_SHARE, help=f"Max inside share (default {MAX_SHARE})")
    parser.add_argument("--frame-step", type=int, default=FRAME_STEP, help=f"Frame sample stride (default {FRAME_STEP})")
    parser.add_argument("glbs", nargs="*", help="Character GLB files to check inside Blender")
    args = parser.parse_args(raw)

    if args.test:
        run_self_tests()
        return 0
    if not args.glbs:
        parser.print_help()
        return 2
    return max(measure_glb(g, args.max_share, args.frame_step) for g in args.glbs)


if __name__ == "__main__":
    raise SystemExit(main())
