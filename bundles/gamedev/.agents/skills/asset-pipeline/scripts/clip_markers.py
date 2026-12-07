#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Clip markers: bake, offline, where and when each animation clip of a rigged character does what a player needs
to stage it against another body: the moment its weapon meets a target line, where the weapon is then, when each
foot is planted, and which stance the clip starts and ends in.

The engine samples the clips as it plays them and writes clip tracks (schema `clip_tracks.v1`); this tool reads
those tracks and writes markers (schema `clip_markers.v1`). It never opens a model, so any engine can feed it.

Tracks (JSON): {"format": "clip_tracks.v1", "hz": 60, "digest": "<the engine's digest of the samples>",
  "rigs": {"<rig>": {
    "strike_clips": ["attack_a", ...],            clips that deliver a blow (contacts are baked for these)
    "lines": {"high": 1.55, "mid": 1.2, ...},     heights (m, rig frame) a blow may be aimed at
    "clips": {"<clip>": {"len_s": 1.2, "loops": false,
      "frames": [{"t": 0.0, "points": {"weapon": [x, y, z], "foot_l": [...], "foot_r": [...], ...}}, ...]}}}}}
Points are in the rig's own frame: feet at the origin, x to its right, y up, z ahead. `weapon` is the point of the
striking edge that should meet the target; `foot_l` / `foot_r` (and optional `toe_l` / `toe_r`) are the feet.

Markers per clip:
  contacts   (strike clips) per line: {t, point, speed, height_error}: inside the strike window (`--window`, a
             share of the clip at each end is never the blow), among frames where the weapon moves at least
             `--min-speed` of its top speed, the frame that reaches furthest ahead at the line's height
             (score: z - `--height-weight` * |y - line|). `reach` is the point's horizontal distance from the
             rig's origin then.
  planted    per foot: [[t0, t1], ...] intervals where the foot (its toe, when tracked, as well) moves slower than
             `--plant-speed` m/s and sits within `--plant-lift` m of the clip's lowest height for it, at least
             `--plant-min` s long.
  stance_in / stance_out
             "left_lead" / "right_lead" (that foot further ahead by more than `--square` m) or "square", on the
             first and last frame.
  lead_feet  the lead foot's z on the first and last frame (how far ahead of the origin the stance reaches).

Output: {"format": "clip_markers.v1", "source_digest": <tracks digest>, "rigs": {rig: {"clips": {clip: {...}}}}},
numbers rounded to the millimetre / millisecond, keys sorted, so a re-bake of the same tracks is byte-identical.

  uv run clip_markers.py bake <tracks.json> --out <markers.json> [--window 0.12] [--min-speed 0.3] ...
  uv run clip_markers.py --test
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import unittest

FORMAT_IN = "clip_tracks.v1"
FORMAT_OUT = "clip_markers.v1"
FEET = ("foot_l", "foot_r")
TOES = {"foot_l": "toe_l", "foot_r": "toe_r"}


def _r(x: float, q: float = 0.001) -> float:
    return round(round(x / q) * q, 6)


def _pt(v: list[float]) -> list[float]:
    return [_r(float(c)) for c in v]


def _speeds(frames: list[dict], key: str, hz: float) -> list[float]:
    out = [0.0]
    for i in range(1, len(frames)):
        a, b = frames[i - 1]["points"].get(key), frames[i]["points"].get(key)
        out.append(math.dist(a, b) * hz if a is not None and b is not None else 0.0)
    if len(out) > 1:
        out[0] = out[1]
    return out


def contacts(clip: dict, lines: dict[str, float], hz: float, window: float, min_speed: float,
             height_weight: float, point: str = "weapon") -> dict:
    frames = clip["frames"]
    length = float(clip["len_s"])
    sp = _speeds(frames, point, hz)
    top = max(sp) if sp else 0.0
    out = {}
    for name, h in sorted(lines.items()):
        best = None
        for i, f in enumerate(frames):
            t = float(f["t"])
            if t < length * window or t > length * (1.0 - window) or sp[i] < top * min_speed:
                continue
            w = f["points"][point]
            score = w[2] - height_weight * abs(w[1] - h)
            if best is None or score > best[0]:
                best = (score, i)
        if best is None:
            continue
        f = frames[best[1]]
        w = f["points"][point]
        out[name] = {"t": _r(float(f["t"])), "point": _pt(w), "speed": _r(sp[best[1]], 0.01),
                     "height_error": _r(w[1] - h), "reach": _r(math.hypot(w[0], w[2]))}
    return out


def planted(clip: dict, hz: float, speed: float, lift: float, min_s: float) -> dict:
    frames = clip["frames"]
    out = {}
    for foot in FEET:
        if foot not in frames[0]["points"]:
            continue
        keys = [foot] + ([TOES[foot]] if TOES[foot] in frames[0]["points"] else [])
        speeds = [_speeds(frames, k, hz) for k in keys]
        floors = [min(f["points"][k][1] for f in frames) for k in keys]
        down = []
        for i, f in enumerate(frames):
            low = all(f["points"][k][1] <= floors[j] + lift for j, k in enumerate(keys))
            still = all(speeds[j][i] <= speed for j in range(len(keys)))
            down.append(low and still)
        spans = []
        i = 0
        while i < len(frames):
            if not down[i]:
                i += 1
                continue
            j = i
            while j + 1 < len(frames) and down[j + 1]:
                j += 1
            t0, t1 = float(frames[i]["t"]), float(frames[j]["t"])
            if t1 - t0 + 1.0 / hz >= min_s:
                spans.append([_r(t0), _r(t1)])
            i = j + 1
        out[foot] = spans
    return out


def stance(points: dict, square: float) -> str:
    if "foot_l" not in points or "foot_r" not in points:
        return "square"
    dz = points["foot_l"][2] - points["foot_r"][2]
    if dz > square:
        return "left_lead"
    if dz < -square:
        return "right_lead"
    return "square"


def bake(tracks: dict, window: float = 0.12, min_speed: float = 0.3, height_weight: float = 1.5,
         plant_speed: float = 0.35, plant_lift: float = 0.05, plant_min: float = 0.1, square: float = 0.12) -> dict:
    if tracks.get("format") != FORMAT_IN:
        raise ValueError(f"tracks format {tracks.get('format')!r}, want {FORMAT_IN}")
    hz = float(tracks["hz"])
    rigs = {}
    for rig, r in sorted(tracks["rigs"].items()):
        strikes = set(r.get("strike_clips", []))
        lines = {k: float(v) for k, v in r.get("lines", {}).items()}
        clips = {}
        for name, c in sorted(r["clips"].items()):
            first, last = c["frames"][0]["points"], c["frames"][-1]["points"]
            m = {"len_s": _r(float(c["len_s"])), "loops": bool(c.get("loops", False)),
                 "planted": planted(c, hz, plant_speed, plant_lift, plant_min),
                 "stance_in": stance(first, square), "stance_out": stance(last, square)}
            if "foot_l" in first and "foot_r" in first:
                m["lead_feet"] = [_r(max(first["foot_l"][2], first["foot_r"][2])), _r(max(last["foot_l"][2], last["foot_r"][2]))]
            if name in strikes and "weapon" in first:
                m["contacts"] = contacts(c, lines, hz, window, min_speed, height_weight)
            clips[name] = m
        rigs[rig] = {"clips": clips, "lines": {k: _r(v) for k, v in sorted(lines.items())}}
    return {"format": FORMAT_OUT, "source_digest": tracks.get("digest", ""), "rigs": rigs}


def main(argv: list[str]) -> int:
    if "--test" in argv:
        sys.argv = [sys.argv[0]]
        return 0 if unittest.main(exit=False, argv=[sys.argv[0]]).result.wasSuccessful() else 1
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bake", help="tracks JSON -> markers JSON")
    b.add_argument("tracks")
    b.add_argument("--out", required=True)
    b.add_argument("--window", type=float, default=0.12)
    b.add_argument("--min-speed", type=float, default=0.3)
    b.add_argument("--height-weight", type=float, default=1.5)
    b.add_argument("--plant-speed", type=float, default=0.35)
    b.add_argument("--plant-lift", type=float, default=0.05)
    b.add_argument("--plant-min", type=float, default=0.1)
    b.add_argument("--square", type=float, default=0.12)
    a = p.parse_args(argv)
    with open(a.tracks) as fh:
        tracks = json.load(fh)
    out = bake(tracks, a.window, a.min_speed, a.height_weight, a.plant_speed, a.plant_lift, a.plant_min, a.square)
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
        fh.write("\n")
    n = sum(len(r["clips"]) for r in out["rigs"].values())
    print(f"CLIP_MARKERS written {a.out} rigs={len(out['rigs'])} clips={n} source_digest={out['source_digest']}")
    return 0


def _swing_clip(hz: int = 60) -> dict:
    """A 1 s overhead swing: the weapon arcs from behind the head to the ground ahead; the lead foot steps at
    0.3-0.5 s, the back foot stays down."""
    frames = []
    n = hz + 1
    for k in range(n):
        t = k / hz
        a = math.pi * min(max((t - 0.2) / 0.6, 0.0), 1.0)
        weapon = [0.0, 1.15 + 0.9 * math.cos(a), -0.4 + 1.6 * math.sin(a / 2)]
        step = min(max((t - 0.3) / 0.2, 0.0), 1.0)
        lift = 0.1 * math.sin(math.pi * step) if 0.0 < step < 1.0 else 0.0
        frames.append({"t": round(t, 4), "points": {"weapon": weapon, "foot_l": [0.2, 0.08 + lift, 0.1 + 0.3 * step],
                                                     "foot_r": [-0.2, 0.08, -0.3]}})
    return {"len_s": 1.0, "loops": False, "frames": frames}


class Test(unittest.TestCase):
    def tracks(self) -> dict:
        return {"format": FORMAT_IN, "hz": 60, "digest": "abc",
                "rigs": {"r": {"strike_clips": ["swing"], "lines": {"high": 1.6, "low": 0.6},
                               "clips": {"swing": _swing_clip(), "idle": {"len_s": 0.5, "loops": True, "frames": [
                                   {"t": k / 60, "points": {"foot_l": [0.2, 0.08, 0.1], "foot_r": [-0.2, 0.08, 0.1]}} for k in range(31)]}}}}}

    def test_contact_meets_each_line_furthest_ahead(self):
        m = bake(self.tracks())["rigs"]["r"]["clips"]["swing"]
        hi, lo = m["contacts"]["high"], m["contacts"]["low"]
        self.assertLess(abs(hi["height_error"]), 0.1)
        self.assertLess(abs(lo["height_error"]), 0.35)
        self.assertLess(hi["t"], lo["t"])
        self.assertGreater(lo["point"][2], 0.5)

    def test_planted_feet_and_stance(self):
        m = bake(self.tracks())["rigs"]["r"]["clips"]["swing"]
        back = m["planted"]["foot_r"]
        self.assertEqual(len(back), 1)
        self.assertAlmostEqual(back[0][1] - back[0][0], 1.0, places=2)
        lead = m["planted"]["foot_l"]
        self.assertEqual(len(lead), 2)
        self.assertLessEqual(lead[0][1], 0.32)
        self.assertGreaterEqual(lead[1][0], 0.48)
        self.assertEqual(m["stance_in"], "left_lead")
        self.assertEqual(m["stance_out"], "left_lead")
        idle = bake(self.tracks())["rigs"]["r"]["clips"]["idle"]
        self.assertEqual(idle["stance_in"], "square")
        self.assertNotIn("contacts", idle)

    def test_deterministic_and_digest_carried(self):
        a = json.dumps(bake(self.tracks()), sort_keys=True)
        b = json.dumps(bake(self.tracks()), sort_keys=True)
        self.assertEqual(a, b)
        self.assertEqual(bake(self.tracks())["source_digest"], "abc")

    def test_rejects_other_formats(self):
        with self.assertRaises(ValueError):
            bake({"format": "x", "hz": 60, "rigs": {}})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
