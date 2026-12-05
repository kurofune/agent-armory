#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""Stage 1 plate and render measurement tool: universal value/contrast/edge metrics + JSON target checks.

Per-game targets live in a repo's `targets.json` as named profiles mapping metric names to
`{"min": lo, "max": hi}`. Game-specific region or accent-colour metrics can be declared as data
in an optional `"custom_metrics"` block (either at the top level or inside a profile):

  - `{"type": "band_dark_pct", "y0": 0.0, "y1": 0.35, "luma_lt": 55.0}`
  - `{"type": "luma_range_pct", "min": 0.0, "max": 28.0}`
  - `{"type": "rgb_ratio_pct", "channel": "r", "min": 70.0, "over_other_ratio": 1.8, "luma_lt": 140.0}`

  uv run measure_plate.py --test
  uv run measure_plate.py --measure plate.png [frame.png ...]
  uv run measure_plate.py --check targets.json <profile> <image.png>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.dont_write_bytecode = True

CHANNEL_INDEX = {"r": 0, "g": 1, "b": 2}
META_KEYS = {"about", "custom_metrics"}


def eval_custom_metric(rgb: np.ndarray, luma: np.ndarray, spec: dict) -> float:
    """Evaluate one data-driven custom metric definition against float32 RGB and luma arrays."""
    kind = spec["type"]
    if kind == "band_dark_pct":
        h = rgb.shape[0]
        y0 = int(round(h * float(spec.get("y0", 0.0))))
        y1 = max(y0 + 1, int(round(h * float(spec.get("y1", 1.0)))))
        band = luma[y0:y1, :]
        return round(float(np.mean(band < float(spec["luma_lt"])) * 100.0), 2)
    if kind == "luma_range_pct":
        lo = float(spec.get("min", 0.0))
        hi = float(spec.get("max", 255.0))
        return round(float(np.mean((luma >= lo) & (luma <= hi)) * 100.0), 2)
    if kind == "rgb_ratio_pct":
        ch = CHANNEL_INDEX[spec["channel"]]
        others = [i for i in range(3) if i != ch]
        ratio = float(spec.get("over_other_ratio", 1.5))
        mask = rgb[:, :, ch] > float(spec.get("min", 0.0))
        for o in others:
            mask &= rgb[:, :, ch] > rgb[:, :, o] * ratio
        if "luma_lt" in spec:
            mask &= luma < float(spec["luma_lt"])
        if "luma_gt" in spec:
            mask &= luma > float(spec["luma_gt"])
        return round(float(np.mean(mask) * 100.0), 2)
    raise ValueError(f"unknown custom metric type: {kind!r}")


def measure_image_array(rgb: np.ndarray, custom_metrics: dict[str, dict] | None = None) -> dict[str, float]:
    """Compute objective value, contrast, warmth, and edge metrics from an HxWx3 uint8 array."""
    arr = rgb.astype(np.float32)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b

    crushed_black_pct = float(np.mean(luma < 28.0) * 100.0)
    deep_shadow_pct = float(np.mean(luma < 60.0) * 100.0)
    bright_highlight_pct = float(np.mean(luma > 180.0) * 100.0)

    p10 = float(np.percentile(luma, 10))
    p50 = float(np.percentile(luma, 50))
    p95 = float(np.percentile(luma, 95))
    contrast_span = p95 - p10

    warm_mid_mask = (luma >= 75.0) & (luma <= 220.0)
    warm_bias = float(np.mean(r[warm_mid_mask] - b[warm_mid_mask])) if np.any(warm_mid_mask) else 0.0

    gx = np.abs(np.diff(luma, axis=1))
    gy = np.abs(np.diff(luma, axis=0))
    edge_density_pct = float(0.5 * (np.mean(gx > 28.0) + np.mean(gy > 28.0)) * 100.0)

    metrics = {
        "crushed_black_pct": round(crushed_black_pct, 2),
        "deep_shadow_pct": round(deep_shadow_pct, 2),
        "bright_highlight_pct": round(bright_highlight_pct, 2),
        "luma_p10": round(p10, 2),
        "luma_p50": round(p50, 2),
        "luma_p95": round(p95, 2),
        "contrast_span_p95_p10": round(contrast_span, 2),
        "lit_warm_bias_r_minus_b": round(warm_bias, 2),
        "strong_edge_density_pct": round(edge_density_pct, 2),
    }
    for name, spec in (custom_metrics or {}).items():
        metrics[name] = eval_custom_metric(arr, luma, spec)
    return metrics


def measure_file(path: Path, custom_metrics: dict[str, dict] | None = None) -> dict[str, float]:
    """Load an image file as RGB and compute its metrics."""
    img = Image.open(path).convert("RGB")
    return measure_image_array(np.asarray(img), custom_metrics=custom_metrics)


def check_targets(
    metrics: dict[str, float],
    targets: dict[str, dict[str, float]],
) -> tuple[bool, list[str]]:
    """Compare measured metrics against `min..max` target bounds."""
    lines: list[str] = []
    all_ok = True
    for key, bounds in targets.items():
        if key in META_KEYS:
            continue
        if key not in metrics:
            all_ok = False
            lines.append(f"  [FAIL] {key}: missing metric (declare in custom_metrics or use built-in)")
            continue
        val = metrics[key]
        lo = bounds["min"]
        hi = bounds["max"]
        ok = lo <= val <= hi
        if not ok:
            all_ok = False
        tag = "PASS" if ok else "FAIL"
        lines.append(f"  [{tag}] {key}: {val} (target {lo}..{hi})")
    return all_ok, lines


def run_self_tests() -> None:
    black = np.zeros((64, 64, 3), dtype=np.uint8)
    m_black = measure_image_array(black)
    assert m_black["crushed_black_pct"] == 100.0
    assert m_black["contrast_span_p95_p10"] == 0.0

    custom = {
        "upper_band_dark_pct": {"type": "band_dark_pct", "y0": 0.0, "y1": 0.35, "luma_lt": 55.0},
        "crimson_pct": {"type": "rgb_ratio_pct", "channel": "r", "min": 70.0, "over_other_ratio": 1.8, "luma_lt": 140.0},
    }
    split = np.zeros((100, 100, 3), dtype=np.uint8)
    split[40:, :] = [210, 165, 110]
    split[70:80, 20:40] = [130, 20, 18]
    m_split = measure_image_array(split, custom_metrics=custom)
    assert m_split["crushed_black_pct"] == 40.0
    assert m_split["upper_band_dark_pct"] == 100.0
    assert m_split["crimson_pct"] > 1.5
    assert m_split["lit_warm_bias_r_minus_b"] > 80.0
    assert m_split["contrast_span_p95_p10"] > 150.0

    flat_grey = np.full((64, 64, 3), 120, dtype=np.uint8)
    m_grey = measure_image_array(flat_grey, custom_metrics=custom)
    targets = {
        "crushed_black_pct": {"min": 20.0, "max": 75.0},
        "contrast_span_p95_p10": {"min": 120.0, "max": 255.0},
        "crimson_pct": {"min": 1.0, "max": 10.0},
    }
    ok_good, _ = check_targets(m_split, targets)
    ok_bad, _ = check_targets(m_grey, targets)
    assert ok_good is True
    assert ok_bad is False
    print("measure_plate.py self-tests PASS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic unit tests")
    parser.add_argument("--measure", nargs="+", metavar="IMAGE", help="Measure one or more image files")
    parser.add_argument("--custom-metrics", type=Path, help="JSON file containing a custom_metrics dict for --measure")
    parser.add_argument("--check", nargs=3, metavar=("TARGETS_JSON", "PROFILE", "IMAGE"))
    args = parser.parse_args(argv)

    if args.test:
        run_self_tests()
        return 0

    if args.measure:
        custom = json.loads(args.custom_metrics.read_text()) if args.custom_metrics else None
        if custom and "custom_metrics" in custom:
            custom = custom["custom_metrics"]
        out = {p: measure_file(Path(p), custom_metrics=custom) for p in args.measure}
        print(json.dumps(out, indent=2))
        return 0

    if args.check:
        targets_path, profile_name, image_path = args.check
        data = json.loads(Path(targets_path).read_text())
        profile = data[profile_name]
        custom = {**data.get("custom_metrics", {}), **profile.get("custom_metrics", {})}
        metrics = measure_file(Path(image_path), custom_metrics=custom)
        ok, lines = check_targets(metrics, profile)
        print(f"Target check ({profile_name}) on {image_path}:")
        print("\n".join(lines))
        return 0 if ok else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
