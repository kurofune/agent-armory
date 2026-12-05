#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow"]
# ///
"""Build labelled look-dev comparison, studio turnaround, and A/B boards from captured frames.

Provides reusable Pillow grid composers (`make_grid`, `make_row_board`, `figure_box`,
`closeup_box`) and three CLI subcommands:
  - `grid`: compose tiles from `--tile "LABEL=PATH"` flags or a JSON spec file.
  - `studio`: build one per-asset concept/game/plain/sun board from a studio catalog JSON.
  - `ab`: build a side-by-side concept + asset A + asset B board with auto-cropped close-ups.

  uv run build_board.py --test
  uv run build_board.py grid --cols 2 --tile "PLATE=plate.png" --tile "ENGINE=frame.png" --out board.png
  uv run build_board.py grid --spec board_spec.json --out board.png
  uv run build_board.py studio --catalog studio_assets.json --capture-dir capture_01 [--root .]
  uv run build_board.py ab --catalog studio_assets.json --capture-dir capture_01 --a id_a --b id_b --out ab.png [--suns 90,0]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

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

    if title:
        draw.text((pad, 10), title, fill=palette["text"], font=ImageFont.load_default(size=18))

    for idx, (label, source) in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        x = pad + c * (tile_w + pad)
        y = title_h + pad + r * (tile_h + header + pad)
        draw.rectangle([x, y, x + tile_w, y + header], fill=palette["header_bg"])
        draw.text((x + 8, y + 7), label, fill=palette["text"])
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
    title_font = ImageFont.load_default(size=22)
    cell_font = ImageFont.load_default(size=17)

    if title:
        draw.text((10, 10), title, fill=palette["text"], font=title_font)

    for i, (row_name, cells) in enumerate(rows):
        y = head + (tile_h + strip) * i
        for k, line in enumerate(row_name.split("\n")):
            draw.text((8, y + strip + 6 + 23 * k), line, fill=palette["text"], font=cell_font)
        for j, (label, source) in enumerate(cells):
            x = side_w + tile_w * j
            draw.text((x + 6, y + 7), label, fill=palette["text"], font=cell_font)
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


def studio_board_tiles(
    asset: dict,
    asset_dir: Path,
    concept_root: Path,
    views: list[str] = DEFAULT_STUDIO_VIEWS,
    suns: list[int] = DEFAULT_SUNS,
) -> list[tuple[str, Path | None]]:
    """Build tile list for one studio asset: concept row, game-look row, plain-grey row, optional suns."""
    tiles: list[tuple[str, Path | None]] = []
    for view in views:
        rel = asset.get("concept", {}).get(view)
        path = concept_root / rel if rel else None
        tiles.append((f"{view.upper()} - concept", path if path and path.exists() else None))
    for surface, name in (("game", "game look"), ("plain", "plain grey")):
        for n, view in enumerate(views, start=1):
            tiles.append((f"{view.upper()} - {name}", asset_dir / f"{surface}_{n}_{view}.png"))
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
        tiles = studio_board_tiles(asset, asset_dir, concept_root, views=views, suns=suns)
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
) -> list[tuple[str, Path | None]]:
    """Build 3-column tile list (concept, asset A, asset B) across views, close-ups, and sun angles."""
    def concept(view: str) -> Path | None:
        rel = a.get("concept", {}).get(view)
        return concept_root / rel if rel and (concept_root / rel).exists() else None

    def row(name: str, concept_path: Path | None, frame: str) -> list[tuple[str, Path | None]]:
        return [
            (f"{name} - concept (lit sheet)", concept_path),
            (f"{name} - {a.get('label', a['id'])}", capture_dir / a["id"] / frame),
            (f"{name} - {b.get('label', b['id'])}", capture_dir / b["id"] / frame),
        ]

    tiles: list[tuple[str, Path | None]] = []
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
) -> Path:
    """Build and save a 3-column A/B comparison board for two catalog assets."""
    catalog = json.loads(catalog_path.read_text())
    base = root if root is not None else catalog_path.parent
    concept_root = base / catalog.get("concept_root", ".")
    assets = {asset["id"]: asset for asset in catalog["assets"]}
    with tempfile.TemporaryDirectory() as tmp:
        tiles = ab_board_tiles(assets[id_a], assets[id_b], capture_dir, concept_root, Path(tmp), suns, fov_deg=fov_deg)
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


def build_grid_from_spec(spec_path: Path, out: Path) -> Path:
    """Build a grid board from a JSON spec (`{cols, tile_w, tile_h, theme, title, base_dir, tiles: [{label, path}]}`)."""
    spec = json.loads(spec_path.read_text())
    base = Path(spec["base_dir"]) if "base_dir" in spec else spec_path.parent
    tiles: list[tuple[str, Path | None]] = []
    for entry in spec["tiles"]:
        p = Path(entry["path"]) if entry.get("path") else None
        if p is not None and not p.is_absolute():
            p = base / p
        tiles.append((entry["label"], p))
    board = make_grid(
        tiles,
        cols=int(spec.get("cols", 2)),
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
        assert ab_tiles[15][1] is not None and ab_tiles[15][1].name == "concept_close_face.png"
        assert ab_tiles[18][1] is None
        assert Image.open(ab_tiles[15][1]).size[0] == Image.open(ab_tiles[15][1]).size[1]

    print("build_board.py self-tests PASS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run synthetic Pillow unit tests")
    sub = parser.add_subparsers(dest="cmd")

    p_grid = sub.add_parser("grid", help="Compose a labelled tile grid from --spec or --tile flags")
    p_grid.add_argument("--spec", type=Path, help="JSON board specification")
    p_grid.add_argument("--tile", action="append", default=[], help="Tile as 'LABEL=PATH' (repeatable)")
    p_grid.add_argument("--cols", type=int, default=2)
    p_grid.add_argument("--tile-w", type=int, default=800)
    p_grid.add_argument("--tile-h", type=int, default=450)
    p_grid.add_argument("--theme", choices=tuple(THEMES), default="dark")
    p_grid.add_argument("--title")
    p_grid.add_argument("--out", type=Path, required=True)

    p_studio = sub.add_parser("studio", help="Build per-asset studio turnaround boards from a catalog JSON")
    p_studio.add_argument("--catalog", type=Path, required=True)
    p_studio.add_argument("--capture-dir", type=Path, required=True)
    p_studio.add_argument("--root", type=Path, help="Base directory for catalog concept_root (default: catalog dir)")
    p_studio.add_argument("--tile", type=int, default=340)
    p_studio.add_argument("--theme", choices=tuple(THEMES), default="dark")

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

    args = parser.parse_args(argv)
    if args.test:
        run_self_tests()
        return 0
    if args.cmd == "grid":
        if args.spec:
            build_grid_from_spec(args.spec, args.out)
            return 0
        if not args.tile:
            p_grid.error("provide either --spec or at least one --tile LABEL=PATH")
        tiles = []
        for item in args.tile:
            label, sep, path = item.partition("=")
            if not sep:
                p_grid.error(f"--tile must be LABEL=PATH, got {item!r}")
            tiles.append((label, Path(path)))
        board = make_grid(tiles, cols=args.cols, tile_w=args.tile_w, tile_h=args.tile_h, theme=args.theme, title=args.title)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        board.save(args.out)
        print(f"BOARD {args.out}")
        return 0
    if args.cmd == "studio":
        return 0 if build_studio_boards(args.catalog, args.capture_dir, root=args.root, tile=args.tile, theme=args.theme) else 1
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
        )
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
