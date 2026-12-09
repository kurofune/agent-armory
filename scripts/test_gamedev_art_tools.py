"""Tests for the shared gamedev art-pipeline scripts in bundles/gamedev/.agents/skills/asset-pipeline/scripts/."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
GAMEDEV_SKILLS = STORE / "bundles" / "gamedev" / ".agents" / "skills"
ART_SCRIPTS = GAMEDEV_SKILLS / "asset-pipeline" / "scripts"
TOOLS_MD = GAMEDEV_SKILLS / "asset-pipeline" / "references" / "tools.md"
HUB_AND_JUDGE_SKILLS = {"asset-pipeline", "art-review"}
CROSS_ROUTE_NAME_PREFIXES = (
    "bake_trim",
    "bake_ao",
    "bake_vertex",
    "bake_body",
    "print_albedo",
    "build_board",
    "sample_patches",
    "measure_plate",
    "decal",
)
SCOPE_RE = re.compile(r"^#\s*tool-scope:\s*stage=(\d+)\s+route=([a-z0-9-]+)\s*$")
CROSS_SKILL_SCRIPT_REF_RE = re.compile(r"skills/([a-z0-9-]+)/scripts/([a-zA-Z0-9_]+\.py)")

SELF_TEST_SCRIPTS = [
    "measure_mesh_seams.py",
    "measure_limb_clearance.py",
    "measure_plate.py",
    "check_plate_landmarks.py",
    "lift_plate_corners.py",
    "compare_plate_lines.py",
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


def _stage3_art_route_skills() -> list[Path]:
    non_art = HUB_AND_JUDGE_SKILLS | {
        "music",
        "sound-effects",
        "speech-to-text",
        "text-to-speech",
        "voice-changer",
    }
    routes: list[Path] = []
    for child in sorted(GAMEDEV_SKILLS.iterdir()):
        if not child.is_dir() or child.name in non_art:
            continue
        if (child / "scripts").is_dir():
            routes.append(child)
    return routes


def test_asset_pipeline_tools_md_matches_scripts_on_disk() -> None:
    on_disk = {p.name for p in ART_SCRIPTS.glob("*.py")}
    registered = set(re.findall(r"\|\s*`([a-zA-Z0-9_]+\.py)`\s*\|", TOOLS_MD.read_text(encoding="utf-8")))
    missing_from_doc = sorted(on_disk - registered)
    missing_from_disk = sorted(registered - on_disk)
    assert not missing_from_doc, f"Scripts in asset-pipeline/scripts/ missing from tools.md: {missing_from_doc}"
    assert not missing_from_disk, f"Scripts listed in tools.md missing from asset-pipeline/scripts/: {missing_from_disk}"


def test_stage3_route_scripts_have_valid_scope_and_no_cross_route_tools() -> None:
    route_skills = _stage3_art_route_skills()
    assert route_skills, "expected at least one Stage-3 art route skill with scripts/"
    violations: list[str] = []
    for skill_dir in route_skills:
        skill = skill_dir.name
        for script in sorted((skill_dir / "scripts").glob("*.py")):
            if any(script.name.startswith(prefix) for prefix in CROSS_ROUTE_NAME_PREFIXES):
                violations.append(
                    f"{skill}/scripts/{script.name}: cross-route Stage 4/5/6 tool belongs in asset-pipeline/scripts/"
                )
            head = script.read_text(encoding="utf-8").splitlines()[:10]
            matches = [m for line in head if (m := SCOPE_RE.match(line.strip()))]
            if not matches:
                violations.append(
                    f"{skill}/scripts/{script.name}: missing `# tool-scope: stage=3 route={skill}` header in top 10 lines"
                )
                continue
            stage, declared_route = matches[0].groups()
            if stage != "3" or declared_route != skill:
                violations.append(
                    f"{skill}/scripts/{script.name}: declared stage={stage} route={declared_route}; "
                    f"non-Stage-3 or shared tools must live in asset-pipeline/scripts/"
                )
    assert not violations, "Bundle layer-placement violations:\n" + "\n".join(violations)


def test_no_second_caller_into_stage3_route_scripts() -> None:
    route_names = {d.name for d in _stage3_art_route_skills()}
    violations: list[str] = []
    for skill_dir in sorted(GAMEDEV_SKILLS.iterdir()):
        if not skill_dir.is_dir():
            continue
        caller = skill_dir.name
        for doc in list(skill_dir.rglob("*.md")) + list(skill_dir.rglob("*.py")):
            text = doc.read_text(encoding="utf-8", errors="ignore")
            for target_skill, script_name in CROSS_SKILL_SCRIPT_REF_RE.findall(text):
                if target_skill in route_names and target_skill != caller:
                    rel = doc.relative_to(GAMEDEV_SKILLS)
                    violations.append(
                        f"{rel} references `{target_skill}/scripts/{script_name}` — "
                        "hoist shared scripts referenced by a second skill into asset-pipeline/scripts/"
                    )
    assert not violations, "Cross-skill reference violations (second-caller hoist rule):\n" + "\n".join(violations)


@pytest.mark.parametrize("script_name", ["check_parts.py", "check_panel_mesh.py"])
def test_blueprint_plain_python_self_tests_pass(script_name: str) -> None:
    script = GAMEDEV_SKILLS / "blueprint-3d" / "scripts" / script_name
    result = subprocess.run(["uv", "run", "-q", str(script), "--test"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


def _find_blender() -> str | None:
    found = shutil.which("blender")
    if found:
        return found
    mac_bin = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    return str(mac_bin) if mac_bin.is_file() else None


@pytest.mark.skipif(_find_blender() is None, reason="needs blender for headless Blender self-tests")
@pytest.mark.parametrize(
    "rel_script",
    [
        "asset-pipeline/scripts/bake_plate_projection.py",
        "asset-pipeline/scripts/bake_trim_sheet.py",
        "asset-pipeline/scripts/bake_vertex_data.py",
        "asset-pipeline/scripts/bake_light_basis.py",
        "asset-pipeline/scripts/carve_clearance.py",
        "asset-pipeline/scripts/displace_relief.py",
        "blueprint-3d/scripts/blueprint_kit.py",
        "blueprint-3d/scripts/check_assembly.py",
        "blueprint-3d/scripts/build_glb.py",
    ],
)
def test_blender_art_script_self_tests_pass(rel_script: str) -> None:
    blender = _find_blender()
    assert blender is not None
    script = GAMEDEV_SKILLS / rel_script
    result = subprocess.run(
        [blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(script), "--", "--test"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
