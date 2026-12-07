#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow", "numpy"]
# ///
"""Build labelled look-dev comparison, studio turnaround, A/B, and diagnostic diff boards.

Provides reusable Pillow/NumPy composers (`make_grid`, `make_row_board`, `figure_box`,
`closeup_box`, `diff_tiles`) and four CLI subcommands:
  - `grid`: compose tiles from `--tile "LABEL=PATH"` flags or a JSON spec file (optional `--diff`).
  - `diff`: build a plate-vs-engine diagnostic board (REF, TEST, EDGES, LUMA Δ, CHROMA Δ).
  - `studio`: build one per-asset concept/game/plain/sun board from a studio catalog JSON (optional `--diff`).
  - `ab`: build a side-by-side concept + asset A + asset B board with auto-cropped close-ups (optional `--diff`).

  uv run build_board.py --test
  uv run build_board.py diff --ref plate.png --test frame.png --out diff_board.png [--metrics-out m.json]
  uv run build_board.py grid --cols 2 --tile "PLATE=plate.png" --tile "ENGINE=frame.png" --diff --out board.png
  uv run build_board.py grid --spec board_spec.json --out board.png
  uv run build_board.py studio --catalog studio_assets.json --capture-dir capture_01 [--diff] [--root .]
  uv run build_board.py ab --catalog studio_assets.json --capture-dir capture_01 --a id_a --b id_b --out ab.png [--diff] [--suns 90,0]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from lib.image_pixels import foreground_mask

sys.dont_write_bytecode = True

DEFAULT_STUDIO_VIEWS = ["front", "left", "back", "right", "three_quarter", "above", "below"]
DEFAULT_AB_VIEWS = ["front", "left", "back", "right", "three_quarter"]
DEFAULT_SUNS = [0, 90, 180, 270]

THEMES = {
    "dark": {
        "bg": (14, 11, 10),
        "header_bg": (28, 22, 19),
        "placeholder_bg": (28, 22, 19),
        "text": (216, 206, 188),
        "muted": (120, 110, 100),
    },
    "light": {
        "bg": (255, 255, 255),
        "header_bg": (244, 239, 231),
        "placeholder_bg": (236, 236, 236),
        "text": (32, 28, 24),
        "muted": (110, 106, 102),
    },
}


_FONT_CANDIDATES = (
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _load_font(size: int) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, bool]:
    """Return `(font, supports_unicode)` preferring system TTFs before Pillow's default font."""
    for path in _FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size), True
            except OSError:
                continue
    return ImageFont.load_default(size=size), False


def _draw_text_safe(text: str, supports_unicode: bool) -> str:
    if supports_unicode:
        return text
    return text.replace("\u2014", "-").replace("\u2013", "-").replace("\u00b1", "+/-").replace("\u0394", "d")


def _srgb_to_lab(rgb_u8: np.ndarray) -> np.ndarray:
    """Convert uint8 sRGB (H, W, 3) to CIE L*a*b* float32 (D65)."""
    srgb = rgb_u8.astype(np.float32) / 255.0
    lin = np.where(srgb <= 0.04045, srgb / 12.92, np.power((srgb + 0.055) / 1.055, 2.4))
    r, g, b = lin[:, :, 0], lin[:, :, 1], lin[:, :, 2]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def f(t: np.ndarray) -> np.ndarray:
        return np.where(t > eps, np.cbrt(np.maximum(t, 0.0)), (kappa * t + 16.0) / 116.0)

    fx, fy, fz = f(x), f(y), f(z)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_ch = 200.0 * (fy - fz)
    return np.stack((L, a, b_ch), axis=-1)


def _lab_to_srgb_u8(lab: np.ndarray) -> np.ndarray:
    """Convert CIE L*a*b* float32 (H, W, 3) to uint8 sRGB (D65)."""
    L, a, b_ch = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b_ch / 200.0

    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def finv(t: np.ndarray) -> np.ndarray:
        t3 = t * t * t
        return np.where(t3 > eps, t3, (116.0 * t - 16.0) / kappa)

    x = finv(fx) * 0.95047
    y = finv(fy)
    z = finv(fz) * 1.08883

    r = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    g = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    b = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z
    lin = np.clip(np.stack((r, g, b), axis=-1), 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)
    return np.rint(np.clip(srgb, 0.0, 1.0) * 255.0).astype(np.uint8)


def _sobel_edges(luma: np.ndarray, percentile: float = 85.0) -> tuple[np.ndarray, np.ndarray]:
    """Return `(edge_mask, magnitude)` using exposure-invariant per-image percentile thresholding."""
    p = np.pad(luma.astype(np.float32), 1, mode="edge")
    gx = (
        (p[:-2, 2:] + 2.0 * p[1:-1, 2:] + p[2:, 2:])
        - (p[:-2, :-2] + 2.0 * p[1:-1, :-2] + p[2:, :-2])
    )
    gy = (
        (p[2:, :-2] + 2.0 * p[2:, 1:-1] + p[2:, 2:])
        - (p[:-2, :-2] + 2.0 * p[:-2, 1:-1] + p[:-2, 2:])
    )
    mag = np.hypot(gx, gy)
    nonzero = mag[mag > 2.0]
    if nonzero.size == 0:
        return np.zeros_like(mag, dtype=bool), mag
    thresh = max(6.0, float(np.percentile(nonzero, percentile)))
    return mag >= thresh, mag


def _parse_grid_spec(spec: str | None) -> tuple[int, int] | None:
    """Parse '4x4' or '6x6' into `(cols, rows)`. Enforces readable 2..8 bounds."""
    if not spec or spec.lower() in ("none", "off", "0"):
        return None
    parts = spec.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"--grid must be COLSxROWS (e.g. 4x4 or 6x6), got {spec!r}")
    c, r = int(parts[0]), int(parts[1])
    if not (2 <= c <= 8 and 2 <= r <= 8):
        raise ValueError(f"--grid dimensions must be between 2 and 8, got {c}x{r}")
    return (c, r)


def _cell_name(col: int, row: int) -> str:
    return f"{chr(ord('A') + col)}{row + 1}"


def _align_uniform_iou(ref_rgb: Image.Image, test_rgb: Image.Image) -> tuple[Image.Image, dict]:
    """Register `test_rgb` to `ref_rgb` by uniform scale + translation maximizing Sobel-edge IoU.

    Unlike non-uniform bbox stretching, uniform scale preserves width-vs-height proportion errors.
    """
    rw, rh = ref_rgb.size
    # Work at coarse 160px resolution for fast, deterministic search
    scale_c = min(1.0, 160.0 / float(max(rw, rh)))
    cw, ch = max(24, int(round(rw * scale_c))), max(24, int(round(rh * scale_c)))
    r_small = np.asarray(ref_rgb.resize((cw, ch), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(1.0)), dtype=np.uint8)
    r_luma = _srgb_to_lab(r_small)[:, :, 0]
    r_edge, _ = _sobel_edges(r_luma)
    # Dilate reference edges by 1px for smoother coarse convergence
    r_pad = np.pad(r_edge, 1, mode="constant")
    r_dil = r_pad[:-2, 1:-1] | r_pad[2:, 1:-1] | r_pad[1:-1, :-2] | r_pad[1:-1, 2:] | r_edge

    # First fit test into ref frame with UNIFORM aspect-preserving scale, replicating border pixels
    # so scaling < 1.0 never introduces artificial rectangular padding edges into Sobel/Canny diffs.
    tw, th = test_rgb.size
    base_s = min(rw / float(tw), rh / float(th))

    def _place(img: Image.Image, rel_scale: float, dx_frac: float, dy_frac: float, out_w: int, out_h: int) -> Image.Image:
        s = base_s * rel_scale * (out_w / float(rw))
        nw = max(4, int(round(tw * s)))
        nh = max(4, int(round(th * s)))
        resized = img.resize((nw, nh), Image.Resampling.LANCZOS if out_w == rw else Image.Resampling.BILINEAR)
        src = np.asarray(resized, dtype=np.uint8)
        ox = int(round((out_w - nw) * 0.5 + dx_frac * out_w))
        oy = int(round((out_h - nh) * 0.5 + dy_frac * out_h))
        # Clamp coordinates to nearest border pixel (exact edge-replication across all four margins)
        xs = np.clip(np.arange(out_w, dtype=np.int32) - ox, 0, nw - 1)
        ys = np.clip(np.arange(out_h, dtype=np.int32) - oy, 0, nh - 1)
        out_arr = src[np.ix_(ys, xs)]
        return Image.fromarray(out_arr, mode="RGB")

    best = (-1.0, 1.0, 0.0, 0.0)
    def _eval_grid(rel_scales: tuple[float, ...], cx_frac: float, cy_frac: float, rad_px: int, step_px: int, gw: int, gh: int) -> tuple[float, float, float, float]:
        r_s = np.asarray(ref_rgb.resize((gw, gh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(1.0)), dtype=np.uint8)
        re, _ = _sobel_edges(_srgb_to_lab(r_s)[:, :, 0])
        rp = np.pad(re, 1, mode="constant")
        rd = rp[:-2, 1:-1] | rp[2:, 1:-1] | rp[1:-1, :-2] | rp[1:-1, 2:] | re
        loc_best = (-1.0, rel_scales[0], cx_frac, cy_frac)
        base_dx = int(round(cx_frac * gw))
        base_dy = int(round(cy_frac * gh))
        for rel_s in rel_scales:
            placed = _place(test_rgb, rel_s, 0.0, 0.0, gw, gh)
            t_arr = np.asarray(placed.filter(ImageFilter.GaussianBlur(1.0)), dtype=np.uint8)
            te, _ = _sobel_edges(_srgb_to_lab(t_arr)[:, :, 0])
            for dy in range(base_dy - rad_px, base_dy + rad_px + 1, step_px):
                for dx in range(base_dx - rad_px, base_dx + rad_px + 1, step_px):
                    shifted = np.roll(np.roll(te, dy, axis=0), dx, axis=1)
                    if dy > 0:
                        shifted[:dy, :] = False
                    elif dy < 0:
                        shifted[dy:, :] = False
                    if dx > 0:
                        shifted[:, :dx] = False
                    elif dx < 0:
                        shifted[:, dx:] = False
                    inter = int((rd & shifted).sum())
                    uni = int((re | shifted).sum())
                    iou = inter / float(max(1, uni))
                    if iou > loc_best[0]:
                        loc_best = (iou, rel_s, dx / float(gw), dy / float(gh))
        return loc_best

    # Coarse pass at ~160px (wide uniform scale range 0.75..1.35 handles camera-distance mismatch without distorting aspect), then fine refinement at ~320px
    max_shift = max(4, int(round(0.14 * min(cw, ch))))
    best = _eval_grid((0.75, 0.85, 0.95, 1.05, 1.15, 1.25, 1.35), 0.0, 0.0, max_shift, max(1, max_shift // 5), cw, ch)
    scale_f = min(1.0, 320.0 / float(max(rw, rh)))
    fw, fh = max(32, int(round(rw * scale_f))), max(32, int(round(rh * scale_f)))
    s0 = best[1]
    best = _eval_grid((s0 - 0.04, s0 - 0.02, s0, s0 + 0.02, s0 + 0.04), best[2], best[3], 5, 1, fw, fh)

    aligned = _place(test_rgb, best[1], best[2], best[3], rw, rh)
    return aligned, {"mode": "iou", "uniform_scale": round(best[1], 3), "dx_frac": round(best[2], 4), "dy_frac": round(best[3], 4)}


def overlay_coordinate_grid(img: Image.Image, cols: int, rows: int, *, margin: int = 24, theme: str = "dark") -> Image.Image:
    """Draw a subtle coordinate grid (`A1..`) AFTER diffing, with readable outer margin labels."""
    palette = THEMES[theme]
    w, h = img.size
    canvas = Image.new("RGB", (w + margin, h + margin), palette["header_bg"])
    canvas.paste(img.convert("RGB"), (margin, margin))
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    font, _ = _load_font(13)
    label_fill = (232, 236, 245, 255) if theme == "dark" else (48, 44, 40, 255)
    tick_fill = (220, 226, 238, 220) if theme == "dark" else (96, 92, 88, 220)

    for c in range(cols):
        x0 = margin + int(round(c * w / cols))
        x1 = margin + int(round((c + 1) * w / cols))
        if c > 0:
            odraw.line([(x0, margin), (x0, margin + h)], fill=(255, 255, 255, 92), width=1)
        odraw.line([(x0, margin - 5), (x0, margin)], fill=tick_fill, width=1)
        odraw.text(((x0 + x1) // 2 - 4, 5), chr(ord("A") + c), fill=label_fill, font=font)

    for r in range(rows):
        y0 = margin + int(round(r * h / rows))
        y1 = margin + int(round((r + 1) * h / rows))
        if r > 0:
            odraw.line([(margin, y0), (margin + w, y0)], fill=(255, 255, 255, 92), width=1)
        odraw.line([(margin - 5, y0), (margin, y0)], fill=tick_fill, width=1)
        odraw.text((6, (y0 + y1) // 2 - 7), str(r + 1), fill=label_fill, font=font)

    odraw.rectangle([margin, margin, margin + w - 1, margin + h - 1], outline=(255, 255, 255, 130), width=1)
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def _cell_crop_pair(
    ref_img: Image.Image,
    test_img: Image.Image,
    col: int,
    row: int,
    cols: int,
    rows: int,
    *,
    pad_frac: float = 0.18,
) -> Image.Image:
    """Return side-by-side zoomed `(REF | TEST)` crop for cell `(col, row)` with neighboring context."""
    rw, rh = ref_img.size
    if test_img.size != ref_img.size:
        test_img = test_img.resize(ref_img.size, Image.Resampling.LANCZOS)
    cw, ch = rw / float(cols), rh / float(rows)
    x0 = max(0, int(round((col - pad_frac) * cw)))
    y0 = max(0, int(round((row - pad_frac) * ch)))
    x1 = min(rw, int(round((col + 1 + pad_frac) * cw)))
    y1 = min(rh, int(round((row + 1 + pad_frac) * ch)))
    rc = ref_img.crop((x0, y0, x1, y1))
    tc = test_img.crop((x0, y0, x1, y1))
    # Draw thin inner box marking the exact cell inside the padded context crop
    ix0 = int(round(col * cw)) - x0
    iy0 = int(round(row * ch)) - y0
    ix1 = int(round((col + 1) * cw)) - x0
    iy1 = int(round((row + 1) * ch)) - y0
    for im in (rc, tc):
        ImageDraw.Draw(im).rectangle([ix0, iy0, ix1, iy1], outline=(245, 210, 96), width=2)
    gap = 4
    out = Image.new("RGB", (rc.width * 2 + gap, rc.height), (28, 30, 36))
    out.paste(rc, (0, 0))
    out.paste(tc, (rc.width + gap, 0))
    return out


def diff_tiles(
    ref: Image.Image,
    test: Image.Image,
    *,
    align: str = "none",
    max_dim: int = 1024,
    grid: tuple[int, int] | None = None,
) -> tuple[list[tuple[str, Image.Image]], dict]:
    """Compute fixed-scale diagnostic comparison tiles and metrics for a matched `(ref, test)` pair.

    Returns `(tiles, metrics)` where `tiles` holds three labelled PIL images:
      1. Silhouette / edge overlay (cyan=ref, red=test, white=overlap)
      2. Signed Luma ΔL* heatmap (fixed ±30 L* scale, grey within ±3, with L* histogram strip)
      3. Chroma Δ(a*, b*) shift map (fixed 0..30 magnitude scale; flat orange wash reads orange)
    """
    ref_rgb = ref.convert("RGB")
    test_rgb = test.convert("RGB")
    align_info: dict = {"mode": align}

    subject = Image.fromarray(foreground_mask(np.asarray(ref.convert("RGBA")))) if grid is not None else None
    if align == "bbox":
        rb = figure_box(ref_rgb)
        tb = figure_box(test_rgb)
        if subject is not None:
            subject = subject.crop(rb)
        ref_rgb = ref_rgb.crop(rb)
        test_rgb = test_rgb.crop(tb)
    elif align == "iou":
        test_rgb, align_info = _align_uniform_iou(ref_rgb, test_rgb)

    if test_rgb.size != ref_rgb.size:
        test_rgb = test_rgb.resize(ref_rgb.size, Image.Resampling.LANCZOS)

    w, h = ref_rgb.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        w = max(16, int(round(w * scale)))
        h = max(16, int(round(h * scale)))
        ref_work = ref_rgb.resize((w, h), Image.Resampling.LANCZOS)
        test_work = test_rgb.resize((w, h), Image.Resampling.LANCZOS)
    else:
        ref_work = ref_rgb
        test_work = test_rgb

    ref_blur = np.asarray(ref_work.filter(ImageFilter.GaussianBlur(radius=1.1)), dtype=np.uint8)
    test_blur = np.asarray(test_work.filter(ImageFilter.GaussianBlur(radius=1.1)), dtype=np.uint8)
    ref_lab = _srgb_to_lab(ref_blur)
    test_lab = _srgb_to_lab(test_blur)

    # 1. Edge / silhouette overlay
    ref_edge, _ = _sobel_edges(ref_lab[:, :, 0])
    test_edge, _ = _sobel_edges(test_lab[:, :, 0])
    overlap = ref_edge & test_edge
    union = ref_edge | test_edge
    edge_iou = 1.0 if not np.any(union) else float(overlap.sum()) / float(union.sum())

    def _edge_centroid(mask: np.ndarray) -> tuple[float, float]:
        ys, xs = np.nonzero(mask)
        if xs.size == 0:
            return (w * 0.5, h * 0.5)
        return (float(xs.mean()), float(ys.mean()))

    rcx, rcy = _edge_centroid(ref_edge)
    tcx, tcy = _edge_centroid(test_edge)
    shift_px = math.hypot(tcx - rcx, tcy - rcy)

    base_grey = np.clip(ref_lab[:, :, 0] * 0.9, 10.0, 95.0).astype(np.uint8)
    edge_canvas = np.stack((base_grey, base_grey, base_grey), axis=-1)
    edge_canvas[ref_edge & ~test_edge] = (48, 224, 240)   # Cyan = ref only
    edge_canvas[test_edge & ~ref_edge] = (242, 72, 72)    # Red = test only
    edge_canvas[overlap] = (255, 255, 255)                # White = agreement
    edge_img = Image.fromarray(edge_canvas, mode="RGB")

    # 2. Signed Luma ΔL* heatmap (fixed ±30 L*, grey inside ±3) + bottom L* histogram strip
    dl = test_lab[:, :, 0] - ref_lab[:, :, 0]
    norm_dl = np.clip(dl / 30.0, -1.0, 1.0)
    luma_rgb = np.full((h, w, 3), 124.0, dtype=np.float32)
    pos = np.clip((norm_dl - 0.1) / 0.9, 0.0, 1.0)
    neg = np.clip((-norm_dl - 0.1) / 0.9, 0.0, 1.0)
    # Brighter than ref -> warm amber/red; darker than ref -> deep blue
    luma_rgb[:, :, 0] += pos * 131.0 - neg * 88.0
    luma_rgb[:, :, 1] += pos * 34.0 - neg * 52.0
    luma_rgb[:, :, 2] += -pos * 98.0 + neg * 124.0
    luma_img = Image.fromarray(np.clip(luma_rgb, 0, 255).astype(np.uint8), mode="RGB")

    strip_h = max(22, h // 10)
    draw_l = ImageDraw.Draw(luma_img)
    draw_l.rectangle([0, h - strip_h, w, h], fill=(18, 18, 22))
    bins = 64
    ref_hist, _ = np.histogram(ref_lab[:, :, 0], bins=bins, range=(0.0, 100.0))
    test_hist, _ = np.histogram(test_lab[:, :, 0], bins=bins, range=(0.0, 100.0))
    peak = max(float(ref_hist.max()), float(test_hist.max()), 1.0)
    ref_pts = [(int(i * (w - 1) / (bins - 1)), h - 2 - int((ref_hist[i] / peak) * (strip_h - 4))) for i in range(bins)]
    test_pts = [(int(i * (w - 1) / (bins - 1)), h - 2 - int((test_hist[i] / peak) * (strip_h - 4))) for i in range(bins)]
    draw_l.line(ref_pts, fill=(64, 224, 240), width=2)
    draw_l.line(test_pts, fill=(250, 168, 56), width=2)

    p5_ref, p50_ref, p95_ref = (float(v) for v in np.percentile(ref_lab[:, :, 0], [5, 50, 95]))
    p5_test, p50_test, p95_test = (float(v) for v in np.percentile(test_lab[:, :, 0], [5, 50, 95]))

    # 3. Chroma Δ(a*, b*) shift map (fixed 0..30 magnitude mapped around neutral L*=54)
    da = test_lab[:, :, 1] - ref_lab[:, :, 1]
    db = test_lab[:, :, 2] - ref_lab[:, :, 2]
    mean_da = float(da.mean())
    mean_db = float(db.mean())
    residual_de = float(np.hypot(da - mean_da, db - mean_db).mean())
    mag_ab = np.hypot(da, db)
    scale_ab = np.where(mag_ab > 1e-4, np.minimum(mag_ab, 30.0) / np.maximum(mag_ab, 1e-4), 0.0)
    vis_lab = np.empty((h, w, 3), dtype=np.float32)
    vis_lab[:, :, 0] = 54.0 + np.clip(mag_ab / 30.0, 0.0, 1.0) * 14.0
    vis_lab[:, :, 1] = da * scale_ab * 2.8
    vis_lab[:, :, 2] = db * scale_ab * 2.8
    chroma_img = Image.fromarray(_lab_to_srgb_u8(vis_lab), mode="RGB")

    metrics = {
        "align": align_info,
        "edge_iou": round(edge_iou, 4),
        "bbox_shift_px": round(shift_px, 2),
        "mean_dl": round(float(dl.mean()), 2),
        "median_dl": round(float(np.median(dl)), 2),
        "mean_da": round(mean_da, 2),
        "mean_db": round(mean_db, 2),
        "chroma_residual": round(residual_de, 2),
        "ref_l_pct": [round(p5_ref, 1), round(p50_ref, 1), round(p95_ref, 1)],
        "test_l_pct": [round(p5_test, 1), round(p50_test, 1), round(p95_test, 1)],
    }

    if grid is not None:
        gcols, grows = grid
        coverage = np.asarray(subject.resize((w, h), Image.Resampling.NEAREST))
        cells = []
        for r in range(grows):
            y0 = int(round(r * h / grows))
            y1 = max(y0 + 1, int(round((r + 1) * h / grows)))
            for c in range(gcols):
                x0 = int(round(c * w / gcols))
                x1 = max(x0 + 1, int(round((c + 1) * w / gcols)))
                mask = coverage[y0:y1, x0:x1]
                subject_fraction = float(mask.sum()) / max(1, mask.size)
                re_c = ref_edge[y0:y1, x0:x1] & mask
                te_c = test_edge[y0:y1, x0:x1] & mask
                u_c = int((re_c | te_c).sum())
                o_c = int((re_c & te_c).sum())
                c_iou = 1.0 if u_c == 0 else (o_c / float(u_c))
                cell_dl = dl[y0:y1, x0:x1][mask]
                cell_de = mag_ab[y0:y1, x0:x1][mask]
                c_dl = float(cell_dl.mean()) if cell_dl.size else 0.0
                c_de = float(cell_de.mean()) if cell_de.size else 0.0
                luma_error = float(np.abs(cell_dl).mean()) if cell_dl.size else 0.0
                score = ((1.0 - c_iou) * 60.0 + (luma_error + c_de) * 0.8) * subject_fraction
                cells.append(
                    {
                        "cell": _cell_name(c, r),
                        "col": c,
                        "row": r,
                        "edge_iou": round(c_iou, 4),
                        "edge_px": u_c,
                        "subject_fraction": round(subject_fraction, 4),
                        "mean_dl": round(c_dl, 2),
                        "mean_de_ab": round(c_de, 2),
                        "error_score": round(score, 2),
                    }
                )
        cells.sort(key=lambda item: (-item["error_score"], item["cell"]))
        metrics["grid"] = f"{gcols}x{grows}"
        metrics["cells"] = cells

    tiles: list[tuple[str, Image.Image]] = [
        (f"EDGES (cyan=ref red=test) IoU={edge_iou:.2f} shift={shift_px:.1f}px", edge_img),
        (f"LUMA dL* (±30) med={metrics['median_dl']:+.1f} p5={p5_ref:.0f}->{p5_test:.0f}", luma_img),
        (f"CHROMA dab (0-30) da={mean_da:+.1f} db={mean_db:+.1f} res={residual_de:.1f}", chroma_img),
    ]
    return tiles, metrics


def _load_image(source: Path | Image.Image | None, tile_w: int, tile_h: int, theme: dict, fallback: str) -> Image.Image:
    if isinstance(source, Image.Image):
        return source.convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
    if isinstance(source, Path) and source.exists():
        return Image.open(source).convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
    img = Image.new("RGB", (tile_w, tile_h), theme["placeholder_bg"])
    ImageDraw.Draw(img).text((16, tile_h // 2 - 6), fallback, fill=theme["muted"])
    return img


def make_grid(
    tiles: list[tuple[str, Path | Image.Image | None]],
    cols: int = 2,
    tile_w: int = 800,
    tile_h: int = 450,
    theme: str = "dark",
    title: str | None = None,
    missing_text: str = "missing frame",
) -> Image.Image:
    """Arrange labelled tiles into a fixed-column grid with optional title banner."""
    palette = THEMES[theme]
    rows = max(1, (len(tiles) + cols - 1) // cols)
    header = 28
    pad = 10
    title_h = 36 if title else 0
    canvas_w = cols * tile_w + (cols + 1) * pad
    canvas_h = title_h + rows * (tile_h + header) + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), palette["bg"])
    draw = ImageDraw.Draw(canvas)

    title_font, title_uni = _load_font(18)
    label_font, label_uni = _load_font(14)
    if title:
        draw.text((pad, 8), _draw_text_safe(title, title_uni), fill=palette["text"], font=title_font)

    for idx, (label, source) in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        x = pad + c * (tile_w + pad)
        y = title_h + pad + r * (tile_h + header + pad)
        draw.rectangle([x, y, x + tile_w, y + header], fill=palette["header_bg"])
        draw.text((x + 8, y + 6), _draw_text_safe(label, label_uni), fill=palette["text"], font=label_font)
        tile_img = _load_image(source, tile_w, tile_h, palette, missing_text)
        canvas.paste(tile_img, (x, y + header))

    return canvas


def make_row_board(
    rows: list[tuple[str, list[tuple[str, Path | Image.Image | None]]]],
    tile_w: int = 512,
    tile_h: int = 512,
    title: str | None = None,
    theme: str = "light",
    side_w: int = 210,
) -> Image.Image:
    """Build a row-labelled comparison matrix (row title in left gutter, per-cell captions above tiles)."""
    palette = THEMES[theme]
    head = 48 if title else 12
    strip = 34
    cols = max((len(cells) for _, cells in rows), default=1)
    canvas = Image.new("RGB", (side_w + tile_w * cols, head + (tile_h + strip) * len(rows)), palette["bg"])
    draw = ImageDraw.Draw(canvas)
    title_font, title_uni = _load_font(22)
    cell_font, cell_uni = _load_font(17)

    if title:
        draw.text((10, 10), _draw_text_safe(title, title_uni), fill=palette["text"], font=title_font)

    for i, (row_name, cells) in enumerate(rows):
        y = head + (tile_h + strip) * i
        for k, line in enumerate(row_name.split("\n")):
            draw.text((8, y + strip + 6 + 23 * k), _draw_text_safe(line, cell_uni), fill=palette["text"], font=cell_font)
        for j, (label, source) in enumerate(cells):
            x = side_w + tile_w * j
            draw.text((x + 6, y + 7), _draw_text_safe(label, cell_uni), fill=palette["text"], font=cell_font)
            tile_img = _load_image(source, tile_w, tile_h, palette, label)
            canvas.paste(tile_img, (x, y + strip))

    return canvas


def figure_box(img: Image.Image, figure_below: int = 235) -> tuple[int, int, int, int]:
    """Return the bounding box of a dark figure drawn on a white concept-sheet ground."""
    dark = img.convert("RGB").point(lambda v: 255 if v < figure_below else 0).convert("L")
    return dark.getbbox() or (0, 0, img.width, img.height)


def closeup_box(
    figure: tuple[int, int, int, int],
    height: float,
    span: float,
    fov_deg: float = 28.0,
) -> tuple[int, int, int, int]:
    """Square concept-sheet crop matching a perspective studio close-up at `height` and `span`."""
    left, top, right, bottom = figure
    tall = bottom - top
    side = span * tall / math.cos(math.radians(fov_deg * 0.5))
    cx = (left + right) * 0.5
    cy = bottom - height * tall
    return (round(cx - side * 0.5), round(cy - side * 0.5), round(cx + side * 0.5), round(cy + side * 0.5))


def _resolve_pil(src: Path | Image.Image | None) -> Image.Image | None:
    if isinstance(src, Image.Image):
        return src.convert("RGB")
    if isinstance(src, Path) and src.exists():
        return Image.open(src).convert("RGB")
    return None


def studio_board_tiles(
    asset: dict,
    asset_dir: Path,
    concept_root: Path,
    views: list[str] = DEFAULT_STUDIO_VIEWS,
    suns: list[int] = DEFAULT_SUNS,
    include_diff: bool = False,
) -> list[tuple[str, Path | Image.Image | None]]:
    """Build tile list for one studio asset: concept row, game-look row, plain-grey row, optional diff & suns."""
    tiles: list[tuple[str, Path | Image.Image | None]] = []
    concept_paths: list[Path | None] = []
    game_paths: list[Path] = []
    for view in views:
        rel = asset.get("concept", {}).get(view)
        path = concept_root / rel if rel else None
        resolved = path if path and path.exists() else None
        concept_paths.append(resolved)
        tiles.append((f"{view.upper()} - concept", resolved))
    for surface, name in (("game", "game look"), ("plain", "plain grey")):
        for n, view in enumerate(views, start=1):
            p = asset_dir / f"{surface}_{n}_{view}.png"
            if surface == "game":
                game_paths.append(p)
            tiles.append((f"{view.upper()} - {name}", p))
    if include_diff:
        for view, cpath, gpath in zip(views, concept_paths, game_paths):
            c_img = _resolve_pil(cpath)
            g_img = _resolve_pil(gpath)
            if c_img is not None and g_img is not None:
                dtiles, _ = diff_tiles(c_img, g_img, align="bbox")
                tiles.append((f"{view.upper()} - {dtiles[0][0]}", dtiles[0][1]))
            else:
                tiles.append((f"{view.upper()} - diff", None))
    if asset.get("kind") == "character":
        for deg in suns:
            tiles.append((f"SUN {deg} deg - front, game look", asset_dir / f"sun_{deg:03d}.png"))
    return tiles


def build_studio_boards(
    catalog_path: Path,
    capture_dir: Path,
    root: Path | None = None,
    tile: int = 340,
    theme: str = "dark",
    views: list[str] = DEFAULT_STUDIO_VIEWS,
    suns: list[int] = DEFAULT_SUNS,
    include_diff: bool = False,
) -> list[Path]:
    """Write `board_<asset_id>.png` for every asset present in `capture_dir`."""
    catalog = json.loads(catalog_path.read_text())
    base = root if root is not None else catalog_path.parent
    concept_root = base / catalog.get("concept_root", ".")
    boards: list[Path] = []
    for asset in catalog["assets"]:
        asset_dir = capture_dir / asset["id"]
        if not asset_dir.is_dir():
            print(f"skip {asset['id']}: no frames in {asset_dir}")
            continue
        tiles = studio_board_tiles(asset, asset_dir, concept_root, views=views, suns=suns, include_diff=include_diff)
        board = make_grid(
            tiles,
            cols=len(views),
            tile_w=tile,
            tile_h=tile,
            theme=theme,
            missing_text="no concept view at this angle",
        )
        out = capture_dir / f"board_{asset['id']}.png"
        board.save(out)
        boards.append(out)
        print(f"BOARD {out}")
    return boards


def ab_board_tiles(
    a: dict,
    b: dict,
    capture_dir: Path,
    concept_root: Path,
    work: Path,
    suns: list[int],
    views: list[str] = DEFAULT_AB_VIEWS,
    fov_deg: float = 28.0,
    include_diff: bool = False,
) -> list[tuple[str, Path | Image.Image | None]]:
    """Build 3-column tile list (concept, asset A, asset B) across views, close-ups, and sun angles."""
    def concept(view: str) -> Path | None:
        rel = a.get("concept", {}).get(view)
        return concept_root / rel if rel and (concept_root / rel).exists() else None

    def row(name: str, concept_path: Path | None, frame: str) -> list[tuple[str, Path | Image.Image | None]]:
        p_a = capture_dir / a["id"] / frame
        p_b = capture_dir / b["id"] / frame
        out: list[tuple[str, Path | Image.Image | None]] = [
            (f"{name} - concept (lit sheet)", concept_path),
            (f"{name} - {a.get('label', a['id'])}", p_a),
            (f"{name} - {b.get('label', b['id'])}", p_b),
        ]
        if include_diff:
            img_a = _resolve_pil(p_a)
            img_b = _resolve_pil(p_b)
            if img_a is not None and img_b is not None:
                dtiles, _ = diff_tiles(img_a, img_b)
                out.extend((f"{name} A->B {lbl}", img) for lbl, img in dtiles)
        return out

    tiles: list[tuple[str, Path | Image.Image | None]] = []
    for n, view in enumerate(views, start=1):
        tiles += row(view.upper(), concept(view), f"game_{n}_{view}.png")
    for close in a.get("closeups", []):
        source = concept(close["view"]) if "view" in close else None
        crop = None
        if source:
            img = Image.open(source).convert("RGB")
            crop = work / f"concept_close_{close['id']}.png"
            img.crop(closeup_box(figure_box(img), float(close["height"]), float(close["span"]), fov_deg=fov_deg)).save(crop)
        sun = f", sun {close['sun']:g} deg" if "sun" in close else ""
        tiles += row(f"CLOSE {close['id'].upper()}{sun}", crop, f"close_{close['id']}.png")
    for deg in suns:
        tiles += row(f"SUN {deg} deg, FRONT", concept("front"), f"sun_{deg:03d}.png")
    return tiles


def build_ab_board(
    catalog_path: Path,
    capture_dir: Path,
    id_a: str,
    id_b: str,
    out: Path,
    suns: list[int],
    root: Path | None = None,
    tile: int = 560,
    fov_deg: float = 28.0,
    theme: str = "dark",
    include_diff: bool = False,
) -> Path:
    """Build and save a 3-column A/B comparison board for two catalog assets."""
    catalog = json.loads(catalog_path.read_text())
    base = root if root is not None else catalog_path.parent
    concept_root = base / catalog.get("concept_root", ".")
    assets = {asset["id"]: asset for asset in catalog["assets"]}
    with tempfile.TemporaryDirectory() as tmp:
        tiles = ab_board_tiles(
            assets[id_a],
            assets[id_b],
            capture_dir,
            concept_root,
            Path(tmp),
            suns,
            fov_deg=fov_deg,
            include_diff=include_diff,
        )
        board = make_grid(
            tiles,
            cols=3,
            tile_w=tile,
            tile_h=tile,
            theme=theme,
            missing_text="no concept view at this angle",
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    board.save(out)
    print(f"BOARD {out}")
    return out


def build_diff_board(
    ref_path: Path,
    test_path: Path,
    out: Path,
    *,
    ref_label: str = "PLATE / REF",
    test_label: str = "ENGINE / TEST",
    align: str = "none",
    grid: str | None = None,
    worst_crops: int = 0,
    max_dim: int = 1024,
    tile_w: int = 640,
    tile_h: int = 360,
    theme: str = "dark",
    title: str | None = None,
    metrics_out: Path | None = None,
) -> dict:
    """Compose a diagnostic comparison board (PAIR, DIFF, and optional coordinate-grid + worst-cell crops)."""
    ref_img = Image.open(ref_path).convert("RGBA")
    test_img = Image.open(test_path).convert("RGB")
    grid_dims = _parse_grid_spec(grid)
    dtiles, metrics = diff_tiles(ref_img, test_img, align=align, max_dim=max_dim, grid=grid_dims)

    pair_ref = ref_img.convert("RGB")
    pair_test = test_img
    if align == "iou":
        pair_test, _ = _align_uniform_iou(pair_ref, test_img)
    elif align == "bbox":
        pair_ref = pair_ref.crop(figure_box(pair_ref))
        pair_test = test_img.crop(figure_box(test_img))

    if grid_dims is not None:
        gcols, grows = grid_dims
        pair_ref_disp = overlay_coordinate_grid(pair_ref.resize((tile_w, tile_h), Image.Resampling.LANCZOS), gcols, grows, theme=theme)
        pair_test_disp = overlay_coordinate_grid(pair_test.resize((tile_w, tile_h), Image.Resampling.LANCZOS), gcols, grows, theme=theme)
        diff_row = [
            (lbl, overlay_coordinate_grid(img.resize((tile_w, tile_h), Image.Resampling.LANCZOS), gcols, grows, theme=theme))
            for lbl, img in dtiles
        ]
    else:
        pair_ref_disp = pair_ref
        pair_test_disp = pair_test
        diff_row = [(lbl, img) for lbl, img in dtiles]

    rows: list[tuple[str, list[tuple[str, Path | Image.Image | None]]]] = [
        ("PAIR", [(ref_label, pair_ref_disp), (test_label, pair_test_disp)]),
        ("DIFF", diff_row),
    ]

    if grid_dims is not None and worst_crops > 0 and metrics.get("cells"):
        gcols, grows = grid_dims
        top_cells = metrics["cells"][: min(worst_crops, 3)]
        crop_row: list[tuple[str, Path | Image.Image | None]] = []
        for item in top_cells:
            crop_img = _cell_crop_pair(pair_ref, pair_test, item["col"], item["row"], gcols, grows)
            lbl = f"CELL {item['cell']} (REF|TEST) IoU={item['edge_iou']:.2f} dL={item['mean_dl']:+.0f}"
            crop_row.append((lbl, crop_img))
        rows.append(("WORST\nCELLS", crop_row))

    board = make_row_board(rows, tile_w=tile_w, tile_h=tile_h, title=title or f"DIFF: {ref_path.name} vs {test_path.name}", theme=theme, side_w=96)
    out.parent.mkdir(parents=True, exist_ok=True)
    board.save(out)
    if metrics_out is not None:
        metrics_out.parent.mkdir(parents=True, exist_ok=True)
        metrics_out.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    top_str = f" worst={metrics['cells'][0]['cell']}" if metrics.get("cells") else ""
    print(f"BOARD {out} IoU={metrics['edge_iou']:.2f} dL={metrics['median_dl']:+.1f} da={metrics['mean_da']:+.1f} db={metrics['mean_db']:+.1f}{top_str}")
    return metrics


def build_grid_from_spec(spec_path: Path, out: Path, include_diff: bool = False) -> Path:
    """Build a grid board from a JSON spec (`{cols, tile_w, tile_h, theme, title, base_dir, tiles, diff}`)."""
    spec = json.loads(spec_path.read_text())
    base = Path(spec["base_dir"]) if "base_dir" in spec else spec_path.parent
    tiles: list[tuple[str, Path | Image.Image | None]] = []
    by_label: dict[str, Path | None] = {}
    for entry in spec["tiles"]:
        p = Path(entry["path"]) if entry.get("path") else None
        if p is not None and not p.is_absolute():
            p = base / p
        tiles.append((entry["label"], p))
        by_label[entry["label"]] = p

    diff_spec = spec.get("diff")
    diff_pairs: list[dict] = []
    if isinstance(diff_spec, dict):
        diff_pairs = [diff_spec]
    elif isinstance(diff_spec, list):
        diff_pairs = [d for d in diff_spec if isinstance(d, dict)]
    elif include_diff and len(tiles) >= 2:
        diff_pairs = [{"ref": tiles[0][0], "test": tiles[1][0]}]

    cols = int(spec.get("cols", 2))
    if diff_pairs:
        cols = max(cols, 3)
        for pair in diff_pairs:
            r_src = by_label.get(pair["ref"]) if pair["ref"] in by_label else (base / pair["ref"])
            t_src = by_label.get(pair["test"]) if pair["test"] in by_label else (base / pair["test"])
            r_img = _resolve_pil(r_src)
            t_img = _resolve_pil(t_src)
            if r_img is not None and t_img is not None:
                dtiles, _ = diff_tiles(r_img, t_img, align=str(pair.get("align", "none")))
                tiles.extend(dtiles)

    board = make_grid(
        tiles,
        cols=cols,
        tile_w=int(spec.get("tile_w", 800)),
        tile_h=int(spec.get("tile_h", 450)),
        theme=spec.get("theme", "dark"),
        title=spec.get("title"),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    board.save(out)
    print(f"BOARD {out}")
    return out


def run_self_tests() -> None:
    assert closeup_box((100, 0, 300, 1000), 0.5, 0.2)[1::2] == (397, 603)
    box = closeup_box((100, 0, 300, 1000), 0.9, 0.2)
    assert box[2] - box[0] == box[3] - box[1] and (box[0] + box[2]) // 2 == 200

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        a = d / "a.png"
        b = d / "b.png"
        Image.new("RGB", (160, 90), (200, 120, 60)).save(a)
        Image.new("RGB", (160, 90), (20, 20, 20)).save(b)
        grid = make_grid([("A", a), ("B", b)], cols=2, tile_w=160, tile_h=90)
        assert grid.size == (2 * 160 + 30, 90 + 28 + 20)

        row_board = make_row_board([("row 1", [("A", a), ("missing", None)])], tile_w=128, tile_h=128, title="Test")
        assert row_board.size == (210 + 256, 48 + 128 + 34)

        sheet = Image.new("RGB", (64, 64), (255, 255, 255))
        ImageDraw.Draw(sheet).rectangle([20, 8, 43, 55], fill=(90, 60, 40))
        sheet.save(d / "front.png")
        assert figure_box(sheet) == (20, 8, 44, 56)

        # Diff self-tests: identical, orange wash, shifted silhouette
        ref_scene = Image.new("RGB", (160, 90), (45, 55, 70))
        ImageDraw.Draw(ref_scene).rectangle([40, 20, 115, 72], fill=(130, 128, 122))
        dt_same, m_same = diff_tiles(ref_scene, ref_scene)
        assert len(dt_same) == 3
        assert m_same["edge_iou"] == 1.0 and abs(m_same["mean_dl"]) < 0.01 and abs(m_same["mean_db"]) < 0.01

        orange_scene = Image.new("RGB", (160, 90), (100, 58, 28))
        ImageDraw.Draw(orange_scene).rectangle([40, 20, 115, 72], fill=(185, 118, 62))
        _, m_orange = diff_tiles(ref_scene, orange_scene)
        assert m_orange["mean_da"] > 8.0 and m_orange["mean_db"] > 15.0, f"Orange wash missed: {m_orange}"

        shifted_scene = Image.new("RGB", (160, 90), (45, 55, 70))
        ImageDraw.Draw(shifted_scene).rectangle([60, 24, 135, 76], fill=(130, 128, 122))
        _, m_shift = diff_tiles(ref_scene, shifted_scene)
        assert m_shift["edge_iou"] < 0.6 and m_shift["bbox_shift_px"] > 10.0, f"Shift missed: {m_shift}"

        ref_p, test_p = d / "ref.png", d / "test.png"
        ref_scene.save(ref_p)
        orange_scene.save(test_p)
        diff_out = d / "diff.png"
        metrics_out = d / "metrics.json"
        rc = main(["diff", "--ref", str(ref_p), "--test", str(test_p), "--out", str(diff_out), "--tile-w", "160", "--tile-h", "90", "--metrics-out", str(metrics_out)])
        assert rc == 0, f"CLI diff subcommand returned {rc}"
        assert diff_out.is_file() and metrics_out.is_file()
        assert json.loads(metrics_out.read_text())["mean_db"] > 15.0

        # Coordinate grid + worst-cell localization + uniform-IoU alignment tests
        local_err = ref_scene.copy()
        ImageDraw.Draw(local_err).rectangle([88, 22, 114, 42], fill=(220, 60, 40))  # planted defect inside cell C2 (4x4)
        local_p = d / "local_err.png"
        local_err.save(local_p)
        grid_out = d / "diff_grid.png"
        grid_metrics_p = d / "grid_metrics.json"
        rc2 = main([
            "diff",
            "--ref", str(ref_p),
            "--test", str(local_p),
            "--out", str(grid_out),
            "--align", "iou",
            "--grid", "4x4",
            "--worst-crops", "2",
            "--tile-w", "160",
            "--tile-h", "90",
            "--metrics-out", str(grid_metrics_p),
        ])
        assert rc2 == 0 and grid_out.is_file() and grid_metrics_p.is_file()
        gm = json.loads(grid_metrics_p.read_text())
        assert gm["grid"] == "4x4" and len(gm["cells"]) == 16
        assert gm["cells"][0]["cell"] == "C2", f"Expected planted defect localized to C2, got {gm['cells'][:3]}"

        # Verify uniform-IoU alignment with mismatched backdrop does not let empty border cells outrank foreground cells
        dark_bg_test = Image.new("RGB", (160, 90), (15, 18, 22))
        ImageDraw.Draw(dark_bg_test).rectangle([40, 20, 115, 72], fill=(130, 128, 122))
        ImageDraw.Draw(dark_bg_test).rectangle([88, 22, 114, 42], fill=(220, 60, 40))
        _, m_bg = diff_tiles(ref_scene, dark_bg_test, align="iou", grid=(4, 4))
        assert m_bg["cells"][0]["cell"] == "C2", f"Empty background cell outranked foreground: {m_bg['cells'][:3]}"

        flat_ref = Image.new("RGB", (288, 192), (90, 90, 90))
        ImageDraw.Draw(flat_ref).rectangle((16, 16, 220, 174), fill=(140, 140, 140))
        flat_test = flat_ref.copy()
        ImageDraw.Draw(flat_test).rectangle((42, 42, 102, 102), fill=(217, 86, 151))
        for x in range(151, 183, 8):
            ImageDraw.Draw(flat_ref).line((x, 57, x, 89), fill="whitesmoke", width=3)
            ImageDraw.Draw(flat_test).line((x + 1, 57, x + 1, 89), fill="whitesmoke", width=3)
        ImageDraw.Draw(flat_test).rectangle((240, 0, 287, 191), fill=(60, 30, 80))
        _, ranked = diff_tiles(flat_ref, flat_test, grid=(6, 4))
        cells = ranked["cells"]
        assert cells[0]["cell"] == "B2" and cells[0]["edge_px"] == 0, cells[:2]
        assert all(cell["error_score"] == 0 for cell in cells if cell["col"] == 5)

        asset_a = {
            "id": "a",
            "label": "A",
            "kind": "character",
            "concept": {"front": "front.png"},
            "closeups": [
                {"id": "face", "view": "front", "height": 0.9, "span": 0.25},
                {"id": "side", "yaw": -45.0, "pitch": 8.0, "height": 0.8, "span": 0.3, "sun": 315.0},
            ],
        }
        asset_b = {"id": "b", "label": "B", "kind": "character"}

        s_tiles = studio_board_tiles(asset_a, d, d)
        assert len(s_tiles) == 3 * len(DEFAULT_STUDIO_VIEWS) + len(DEFAULT_SUNS)
        assert s_tiles[0][1] == d / "front.png" and s_tiles[1][1] is None

        ab_tiles = ab_board_tiles(asset_a, asset_b, d, d, d, [90])
        assert len(ab_tiles) == 3 * (len(DEFAULT_AB_VIEWS) + 2 + 1)
        assert ab_tiles[15][1] is not None and isinstance(ab_tiles[15][1], Path) and ab_tiles[15][1].name == "concept_close_face.png"
        assert ab_tiles[18][1] is None
        assert Image.open(ab_tiles[15][1]).size[0] == Image.open(ab_tiles[15][1]).size[1]

    print("build_board.py self-tests PASS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic Pillow/NumPy unit tests")
    sub = parser.add_subparsers(dest="cmd")

    p_grid = sub.add_parser("grid", help="Compose a labelled tile grid from --spec or --tile flags")
    p_grid.add_argument("--spec", type=Path, help="JSON board specification")
    p_grid.add_argument("--tile", action="append", default=[], help="Tile as 'LABEL=PATH' (repeatable)")
    p_grid.add_argument("--diff", action="store_true", help="Append EDGES / LUMA Δ / CHROMA Δ diagnostic row for first pair or spec.diff")
    p_grid.add_argument("--align", choices=("none", "bbox"), default="none", help="Diff alignment mode (default none)")
    p_grid.add_argument("--cols", type=int, default=2)
    p_grid.add_argument("--tile-w", type=int, default=800)
    p_grid.add_argument("--tile-h", type=int, default=450)
    p_grid.add_argument("--theme", choices=tuple(THEMES), default="dark")
    p_grid.add_argument("--title")
    p_grid.add_argument("--out", type=Path, required=True)

    p_diff = sub.add_parser("diff", help="Build a plate-vs-engine diagnostic board (REF, TEST, EDGES, LUMA Δ, CHROMA Δ)")
    p_diff.add_argument("--ref", type=Path, required=True, help="Reference plate image")
    p_diff.add_argument("--test", dest="test_img", type=Path, required=True, help="Engine render image to compare against --ref")
    p_diff.add_argument("--ref-label", default="PLATE / REF")
    p_diff.add_argument("--test-label", default="ENGINE / TEST")
    p_diff.add_argument("--align", choices=("none", "bbox", "iou"), default="none")
    p_diff.add_argument("--grid", default="", help="Optional coordinate grid overlay drawn AFTER diff (e.g. '4x4' or '6x6'; never on blind game-size sheet)")
    p_diff.add_argument("--worst-crops", type=int, default=0, help="Append zoomed side-by-side REF|TEST crops for the top K worst grid cells (1-3)")
    p_diff.add_argument("--max-dim", type=int, default=1024, help="Working resolution for offline diff computation (default 1024; zero runtime impact)")
    p_diff.add_argument("--metrics-out", type=Path, help="Optional JSON path for numeric diff & per-cell metrics")
    p_diff.add_argument("--tile-w", type=int, default=640)
    p_diff.add_argument("--tile-h", type=int, default=360)
    p_diff.add_argument("--theme", choices=tuple(THEMES), default="dark")
    p_diff.add_argument("--title")
    p_diff.add_argument("--out", type=Path, required=True)

    p_studio = sub.add_parser("studio", help="Build per-asset studio turnaround boards from a catalog JSON")
    p_studio.add_argument("--catalog", type=Path, required=True)
    p_studio.add_argument("--capture-dir", type=Path, required=True)
    p_studio.add_argument("--root", type=Path, help="Base directory for catalog concept_root (default: catalog dir)")
    p_studio.add_argument("--tile", type=int, default=340)
    p_studio.add_argument("--theme", choices=tuple(THEMES), default="dark")
    p_studio.add_argument("--diff", action="store_true", help="Include concept-vs-game silhouette diff row")

    p_ab = sub.add_parser("ab", help="Build a side-by-side concept + A + B studio comparison board")
    p_ab.add_argument("--catalog", type=Path, required=True)
    p_ab.add_argument("--capture-dir", type=Path, required=True)
    p_ab.add_argument("--a", required=True, help="First asset id in catalog")
    p_ab.add_argument("--b", required=True, help="Second asset id in catalog")
    p_ab.add_argument("--out", type=Path, required=True)
    p_ab.add_argument("--suns", default="90", help="Comma-separated sun angles in degrees (empty for none)")
    p_ab.add_argument("--root", type=Path, help="Base directory for catalog concept_root (default: catalog dir)")
    p_ab.add_argument("--tile", type=int, default=560)
    p_ab.add_argument("--fov", type=float, default=28.0)
    p_ab.add_argument("--theme", choices=tuple(THEMES), default="dark")
    p_ab.add_argument("--diff", action="store_true", help="Include A-vs-B diagnostic diff rows")

    args = parser.parse_args(argv)
    if args.cmd is None and args.test:
        run_self_tests()
        return 0
    if args.cmd == "diff":
        build_diff_board(
            args.ref,
            args.test_img,
            args.out,
            ref_label=args.ref_label,
            test_label=args.test_label,
            align=args.align,
            grid=args.grid or None,
            worst_crops=args.worst_crops,
            max_dim=args.max_dim,
            tile_w=args.tile_w,
            tile_h=args.tile_h,
            theme=args.theme,
            title=args.title,
            metrics_out=args.metrics_out,
        )
        return 0
    if args.cmd == "grid":
        if args.spec:
            build_grid_from_spec(args.spec, args.out, include_diff=args.diff)
            return 0
        if not args.tile:
            p_grid.error("provide either --spec or at least one --tile LABEL=PATH")
        tiles: list[tuple[str, Path | Image.Image | None]] = []
        for item in args.tile:
            label, sep, path = item.partition("=")
            if not sep:
                p_grid.error(f"--tile must be LABEL=PATH, got {item!r}")
            tiles.append((label, Path(path)))
        cols = args.cols
        if args.diff and len(tiles) >= 2:
            r_img = _resolve_pil(tiles[0][1])
            t_img = _resolve_pil(tiles[1][1])
            if r_img is not None and t_img is not None:
                dtiles, _ = diff_tiles(r_img, t_img, align=args.align)
                tiles.extend(dtiles)
                cols = max(cols, 3)
        board = make_grid(tiles, cols=cols, tile_w=args.tile_w, tile_h=args.tile_h, theme=args.theme, title=args.title)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        board.save(args.out)
        print(f"BOARD {args.out}")
        return 0
    if args.cmd == "studio":
        return (
            0
            if build_studio_boards(
                args.catalog,
                args.capture_dir,
                root=args.root,
                tile=args.tile,
                theme=args.theme,
                include_diff=args.diff,
            )
            else 1
        )
    if args.cmd == "ab":
        suns = [int(v) for v in args.suns.split(",") if v.strip()]
        build_ab_board(
            args.catalog,
            args.capture_dir,
            args.a,
            args.b,
            args.out,
            suns=suns,
            root=args.root,
            tile=args.tile,
            fov_deg=args.fov,
            theme=args.theme,
            include_diff=args.diff,
        )
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
