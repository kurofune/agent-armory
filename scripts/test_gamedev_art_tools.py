"""Tests for the shared gamedev art-pipeline scripts in bundles/gamedev/.agents/skills/asset-pipeline/scripts/."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
ART_SCRIPTS = STORE / "bundles" / "gamedev" / ".agents" / "skills" / "asset-pipeline" / "scripts"

SELF_TEST_SCRIPTS = [
    "measure_mesh_seams.py",
    "measure_limb_clearance.py",
    "measure_plate.py",
    "sample_patches.py",
    "build_board.py",
    "mesh_prep.py",
]

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to run PEP 723 art scripts")


@pytest.mark.parametrize("script_name", SELF_TEST_SCRIPTS)
def test_art_script_self_tests_pass(script_name: str) -> None:
    script = ART_SCRIPTS / script_name
    assert script.is_file(), f"missing shared art script: {script}"
    result = subprocess.run(
        ["uv", "run", "-q", str(script), "--test"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


def test_measure_plate_and_sample_patches_cli_roundtrip(tmp_path: Path) -> None:
    img_path = tmp_path / "split.png"
    targets_path = tmp_path / "targets.json"
    patches_path = tmp_path / "patches.json"

    make_img = subprocess.run(
        [
            "uv",
            "run",
            "-q",
            "--with",
            "pillow",
            "python",
            "-c",
            (
                "from PIL import Image, ImageDraw; "
                "im = Image.new('RGB', (100, 100), (0, 0, 0)); "
                "d = ImageDraw.Draw(im); "
                "d.rectangle([0, 40, 99, 99], fill=(210, 165, 110)); "
                "d.rectangle([20, 70, 39, 79], fill=(130, 20, 18)); "
                f"im.save({str(img_path)!r})"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert make_img.returncode == 0, make_img.stderr

    targets_path.write_text(
        json.dumps(
            {
                "custom_metrics": {
                    "upper_dark": {"type": "band_dark_pct", "y0": 0.0, "y1": 0.35, "luma_lt": 55.0},
                    "crimson": {
                        "type": "rgb_ratio_pct",
                        "channel": "r",
                        "min": 70.0,
                        "over_other_ratio": 1.8,
                        "luma_lt": 140.0,
                    },
                },
                "wide": {
                    "crushed_black_pct": {"min": 30.0, "max": 50.0},
                    "upper_dark": {"min": 90.0, "max": 100.0},
                    "crimson": {"min": 1.0, "max": 10.0},
                },
            }
        )
    )
    check = subprocess.run(
        ["uv", "run", "-q", str(ART_SCRIPTS / "measure_plate.py"), "--check", str(targets_path), "wide", str(img_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    assert "[PASS] crimson:" in check.stdout

    patches_path.write_text(json.dumps({"p": {"dark": [0.0, 0.0, 1.0, 0.3], "lit": [0.5, 0.5, 0.9, 0.9]}}))
    sample = subprocess.run(
        [
            "uv",
            "run",
            "-q",
            str(ART_SCRIPTS / "sample_patches.py"),
            "--sample",
            str(patches_path),
            "p",
            str(img_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert sample.returncode == 0, sample.stdout + sample.stderr
    data = json.loads(sample.stdout)
    assert data["dark"]["mean_rgb"] == [0, 0, 0]
    assert data["lit"]["hex"] == "#d2a56e"
