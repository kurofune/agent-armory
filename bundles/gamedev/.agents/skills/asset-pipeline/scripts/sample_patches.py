#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""Sample named rectangular patches from plates and engine frames for colour and light comparison.

Supports both fractional `[x0, y0, x1, y1]` boxes (0..1 of image size) and pixel boxes.
Provides three workflows proven across two game repos:
  1. `--sample`: per-patch mean/median RGB, `#rrggbb`, linear Y, and sRGB luma p10/p50/p90.
  2. `--plate-light`: plate vs albedo-twin linear light ratio per patch and group median.
  3. `--plate-inks`: recover each group's base ink from a plate alone using a known white patch.

  uv run sample_patches.py --test
  uv run sample_patches.py --sample patches.json <profile> <image.png> [--coords auto|frac|px] [--json]
  uv run sample_patches.py --plate-light groups.json <plate.png> <twin.png> [--coords auto|frac|px]
  uv run sample_patches.py --plate-inks groups.json <plate.png> [--white "white paper"] [--coords auto|frac|px]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.dont_write_bytecode = True

LUMA_WEIGHTS = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)


def linear(rgb: np.ndarray | list[float]) -> np.ndarray:
    """Convert 8-bit sRGB values (0..255) into linear light (0..1)."""
    a = np.asarray(rgb, dtype=np.float64) / 255.0
    return np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)


def hexed(lin: np.ndarray | list[float]) -> str:
    """Convert linear light (0..1) RGB triplet into `#rrggbb` sRGB hex."""
    a = np.clip(np.asarray(lin, dtype=np.float64), 0.0, 1.0)
    srgb = np.where(a <= 0.0031308, a * 12.92, 1.055 * (a ** (1.0 / 2.4)) - 0.055)
    return "#%02x%02x%02x" % tuple(int(round(255.0 * v)) for v in srgb)


def tone(pixels: np.ndarray) -> tuple[str, float]:
    """Return a patch's median sRGB `#rrggbb` and linear luminance Y."""
    median = np.median(np.asarray(pixels, dtype=np.float64).reshape(-1, 3), axis=0)
    return "#%02x%02x%02x" % tuple(int(round(v)) for v in median), float(linear(median) @ LUMA_WEIGHTS)


def _resolve_coords(boxes: list[list[float]], coords: str) -> str:
    if coords in ("frac", "px"):
        return coords
    return "px" if any(float(v) > 1.0 for box in boxes for v in box) else "frac"


def _slice_box(rgb: np.ndarray, box: list[float], mode: str) -> np.ndarray:
    height, width = rgb.shape[:2]
    x0, y0, x1, y1 = box
    if mode == "frac":
        ix0, iy0 = int(x0 * width), int(y0 * height)
        ix1, iy1 = max(int(x1 * width), ix0 + 1), max(int(y1 * height), iy0 + 1)
    else:
        ix0, iy0 = int(round(x0)), int(round(y0))
        ix1, iy1 = max(int(round(x1)), ix0 + 1), max(int(round(y1)), iy0 + 1)
    ix0 = max(0, min(ix0, width - 1))
    iy0 = max(0, min(iy0, height - 1))
    ix1 = max(ix0 + 1, min(ix1, width))
    iy1 = max(iy0 + 1, min(iy1, height))
    return rgb[iy0:iy1, ix0:ix1]


def sample_patches(
    rgb: np.ndarray,
    patches: dict[str, list[float]],
    coords: str = "auto",
) -> dict[str, dict[str, object]]:
    """Measure mean/median RGB, hex, linear Y, and sRGB luma percentiles per named patch."""
    mode = _resolve_coords(list(patches.values()), coords)
    out: dict[str, dict[str, object]] = {}
    for name, box in patches.items():
        block = _slice_box(rgb, box, mode)
        pixels = block.reshape(-1, 3).astype(np.float64)
        luma = pixels @ LUMA_WEIGHTS
        med_hex, lin_y = tone(pixels)
        out[name] = {
            "mean_rgb": [int(round(v)) for v in pixels.mean(axis=0)],
            "median_rgb": [int(round(v)) for v in np.median(pixels, axis=0)],
            "hex": med_hex,
            "linear_Y": round(lin_y, 4),
            "luma_p10": round(float(np.percentile(luma, 10)), 1),
            "luma_p50": round(float(np.percentile(luma, 50)), 1),
            "luma_p90": round(float(np.percentile(luma, 90)), 1),
        }
    return out


def plate_light(
    plate: np.ndarray,
    twin: np.ndarray,
    marked: dict[str, dict[str, list[float]]],
    coords: str = "auto",
) -> dict[str, dict[str, object]]:
    """Measure linear light ratio (`plate Y / twin Y`) per grouped patch and group median."""
    all_boxes = [box for k, group in marked.items() if k != "about" and isinstance(group, dict) for box in group.values()]
    mode = _resolve_coords(all_boxes, coords)
    groups: dict[str, dict[str, object]] = {}
    for group, boxes in marked.items():
        if group == "about" or not isinstance(boxes, dict):
            continue
        rows = []
        for name, box in boxes.items():
            (on_plate, y), (on_twin, y_twin) = (
                tone(_slice_box(plate, box, mode)),
                tone(_slice_box(twin, box, mode)),
            )
            rows.append(
                {
                    "patch": name,
                    "plate": on_plate,
                    "twin": on_twin,
                    "Y": round(y, 3),
                    "twinY": round(y_twin, 3),
                    "light": round(y / max(y_twin, 1e-9), 3),
                }
            )
        groups[group] = {
            "patches": rows,
            **{key: round(float(np.median([r[key] for r in rows])), 3) for key in ("Y", "twinY", "light")},
        }
    return groups


def plate_inks(
    plate: np.ndarray,
    marked: dict[str, object],
    white: str = "white paper",
    coords: str = "auto",
) -> dict[str, object]:
    """Recover each patch group's base ink from a plate alone using a reference white group."""
    all_boxes = [
        box
        for k, group in marked.items()
        if k not in ("about", "white ink") and isinstance(group, dict)
        for box in group.values()
    ]
    mode = _resolve_coords(all_boxes, coords)
    white_hex = str(marked["white ink"])
    white_rgb = [int(white_hex[i : i + 2], 16) for i in (1, 3, 5)]

    def group_median_linear(boxes: dict[str, list[float]]) -> np.ndarray:
        return np.median(
            [np.median(linear(_slice_box(plate, box, mode)).reshape(-1, 3), axis=0) for box in boxes.values()],
            axis=0,
        )

    lit = group_median_linear(marked[white]) / linear(white_rgb)
    inks: dict[str, object] = {"light": {"rgb": [round(float(v), 3) for v in lit]}}
    for group, boxes in marked.items():
        if group in ("about", "white ink", white) or not isinstance(boxes, dict):
            continue
        each = [
            np.median(linear(_slice_box(plate, box, mode)).reshape(-1, 3), axis=0) / lit
            for box in boxes.values()
        ]
        ink = np.median(each, axis=0)
        ys = [float(e @ LUMA_WEIGHTS) for e in each]
        inks[group] = {
            "ink": hexed(ink),
            "Y": round(float(ink @ LUMA_WEIGHTS), 3),
            "patches": [hexed(e) for e in each],
            "spread": round(max(ys) / max(min(ys), 1e-9), 2),
        }
    return inks


def run_self_tests() -> None:
    img = np.zeros((100, 200, 3), dtype=np.uint8)
    img[:, :100] = [200, 100, 50]
    img[50:, 100:] = [10, 10, 10]
    got = sample_patches(
        img,
        {"left": [0.0, 0.0, 0.5, 1.0], "corner": [0.5, 0.5, 1.0, 1.0], "top_right": [0.5, 0.0, 1.0, 0.5]},
    )
    assert got["left"]["mean_rgb"] == [200, 100, 50]
    assert got["left"]["hex"] == "#c86432"
    assert got["corner"]["mean_rgb"] == [10, 10, 10]
    assert got["top_right"]["luma_p90"] == 0.0
    assert abs(got["left"]["luma_p50"] - (0.2126 * 200 + 0.7152 * 100 + 0.0722 * 50)) < 0.2
    thin = sample_patches(img, {"sliver": [0.25, 0.25, 0.25, 0.25]})
    assert thin["sliver"]["mean_rgb"] == [200, 100, 50]

    got_px = sample_patches(img, {"left": [0, 0, 100, 100], "corner": [100, 50, 200, 100]})
    assert got_px["left"]["mean_rgb"] == [200, 100, 50]
    assert got_px["corner"]["mean_rgb"] == [10, 10, 10]

    plate = np.full((40, 40, 3), 188, dtype=np.uint8)
    twin = np.full((40, 40, 3), 255, dtype=np.uint8)
    pl = plate_light(plate, twin, {"wall": {"p1": [4, 4, 20, 20]}})
    assert abs(pl["wall"]["light"] - 0.5) < 0.02, pl

    lit_white = np.zeros((40, 80, 3), dtype=np.uint8)
    lit_white[:, :40] = [188, 188, 188]
    lit_white[:, 40:] = [188, 0, 0]
    inks = plate_inks(
        lit_white,
        {"white ink": "#ffffff", "white paper": {"w": [4, 4, 36, 36]}, "red": {"r": [44, 4, 76, 36]}},
    )
    assert inks["red"]["ink"] == "#ff0000", inks
    print("sample_patches.py self-tests PASS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic unit tests")
    parser.add_argument("--coords", choices=("auto", "frac", "px"), default="auto")
    parser.add_argument("--json", action="store_true", help="Emit JSON for --sample")
    parser.add_argument("--sample", nargs=3, metavar=("PATCHES_JSON", "PROFILE", "IMAGE"))
    parser.add_argument("--plate-light", nargs=3, metavar=("GROUPS_JSON", "PLATE", "TWIN"))
    parser.add_argument("--plate-inks", nargs=2, metavar=("GROUPS_JSON", "PLATE"))
    parser.add_argument("--white", default="white paper", help="Reference white group name for --plate-inks")
    args = parser.parse_args(argv)

    if args.test:
        run_self_tests()
        return 0
    if args.sample:
        patches_path, profile, image_path = args.sample
        patches = json.loads(Path(patches_path).read_text())[profile]
        rgb = np.asarray(Image.open(image_path).convert("RGB"))
        result = sample_patches(rgb, patches, coords=args.coords)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"Patches ({profile}) on {image_path}:")
            for name, row in result.items():
                print(
                    f"  {name:22s} {row['hex']} rgb {str(row['mean_rgb']):16s} "
                    f"Y={row['linear_Y']:.3f} luma p10/p50/p90 {row['luma_p10']}/{row['luma_p50']}/{row['luma_p90']}"
                )
        return 0
    if args.plate_light:
        groups_path, plate_path, twin_path = args.plate_light
        marked = json.loads(Path(groups_path).read_text())
        plate_rgb = np.asarray(Image.open(plate_path).convert("RGB"))
        twin_rgb = np.asarray(Image.open(twin_path).convert("RGB"))
        print(json.dumps(plate_light(plate_rgb, twin_rgb, marked, coords=args.coords), indent=2))
        return 0
    if args.plate_inks:
        groups_path, plate_path = args.plate_inks
        marked = json.loads(Path(groups_path).read_text())
        plate_rgb = np.asarray(Image.open(plate_path).convert("RGB"))
        print(json.dumps(plate_inks(plate_rgb, marked, white=args.white, coords=args.coords), indent=2))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
