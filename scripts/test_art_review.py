"""Tests for the shared blind art-review tool in bundles/gamedev/.agents/skills/art-review/scripts/review.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
REVIEW_SCRIPT = STORE / "bundles" / "gamedev" / ".agents" / "skills" / "art-review" / "scripts" / "review.py"


def _load_review():
    spec = importlib.util.spec_from_file_location("shared_art_review", REVIEW_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _material_rubric_dict() -> dict:
    return {
        "game": "Craft Game",
        "style": "Handcrafted woodblock storybook 3D.",
        "sheets_description": "- `sheet-b.png`: game size\n- `sheet-a-front.png`: reference vs render",
        "first": {
            "key": "made_of",
            "question": "what is it made of?",
            "answers": ["woodblock", "low-poly", "clay", "other"],
            "target": "woodblock",
        },
        "lines": [
            {"key": "craft", "label": "Material test", "description": "Reads as carved wood", "min": 3},
            {"key": "planes", "label": "Planes", "description": "Crisp carved bevels", "min": 3},
            {"key": "silhouette", "label": "Silhouette", "description": "Matches reference", "min": 2},
            {"key": "surface", "label": "Surface", "description": "Matte grain and pigment", "min": 2},
            {"key": "motion", "label": "Motion", "description": "Articulated motion", "min": 2, "only_if_animated": True},
            {"key": "fidelity", "label": "Fidelity", "description": "Design marks", "min": None},
            {"key": "game_size", "label": "Game size", "description": "Reads at game scale", "min": None},
            {"key": "appeal", "label": "Appeal", "description": "Charm and craft", "min": None},
        ],
        "reviewers": ["fable-5.2", "astra-6.2"],
        "substitutes": {"opus-5.5": ["fable-5.2"], "sol-6.2": ["astra-6.2"]},
        "advisors": ["sonnet-5.5", "sol-6.2", "neon"],
    }


def _stylized_rubric_dict() -> dict:
    return {
        "game": "Action Game",
        "style": "High-contrast stylized 3D.",
        "sheets_description": "- `board_wide_compare.png`: plate vs engine wide",
        "first": {
            "key": "first",
            "question": "From the game-size view alone, what visual style does this render read as?",
            "answers": [
                "stylized ink 3D",
                "flat plastic toon / cel 3D",
                "muddy unlit / low-contrast grey 3D",
                "generic realistic PBR game",
            ],
            "target": "stylized ink 3D",
        },
        "lines": [
            {"key": "silhouette_and_motion", "label": "Silhouette & motion", "description": "Clear action silhouettes", "min": 3},
            {"key": "shadow_and_light", "label": "Shadow & light", "description": "Strong directional shadows", "min": 3},
            {"key": "ink_contours", "label": "Ink contours", "description": "Clean contour separation", "min": 3},
            {"key": "palette_and_surface", "label": "Palette & surface", "description": "Cohesive restricted palette", "min": 2},
            {"key": "camera_readability", "label": "Camera readability", "description": "Readable at gameplay distance", "min": 2},
        ],
        "reviewers": ["fable-5.2", "astra-6.2"],
        "substitutes": {"opus-5.5": ["fable-5.2"], "sol-6.2": ["astra-6.2"]},
        "advisors": ["neon"],
    }


def test_review_self_tests_pass() -> None:
    res = subprocess.run([sys.executable, str(REVIEW_SCRIPT), "--test"], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "PASS" in res.stdout


def test_material_rubric_substitute_pair_and_canary_void(tmp_path: Path) -> None:
    rev = _load_review()
    rubric_path = tmp_path / "art/reviews/rubric.json"
    rubric_path.parent.mkdir(parents=True)
    rubric_path.write_text(json.dumps(_material_rubric_dict()))
    rubric = rev.load_rubric(rubric_path)

    wolf_dir = tmp_path / "sheets/wolf"
    canary_dir = tmp_path / "sheets/wolf-bad"
    wolf_dir.mkdir(parents=True)
    canary_dir.mkdir(parents=True)
    (wolf_dir / "sheet-b.png").write_bytes(b"wolf-b")
    (canary_dir / "sheet-b.png").write_bytes(b"bad-b")

    rev.freeze_canary(rubric, "creature.wolf-bad", canary_dir, "art/references/wolf", "clay canary", root=tmp_path)

    class PairProvider(rev.DirectoryProvider):
        def render_pair(self, asset_id: str, code: str, packet_dir: Path):
            (packet_dir / "pair.png").write_bytes(b"pair-img")
            return {"new": "X", "for": code, "prompt": f"Pick X or Y for {code}."}

    provider = PairProvider(
        {"creature.wolf": wolf_dir},
        root=tmp_path,
        subject_map={"creature.wolf": "art/references/wolf"},
        canaries=rev.load_canaries(rubric, tmp_path),
    )
    packet_dir, key_path = rev.create_packet(rubric, ["creature.wolf"], root=tmp_path, provider=provider, canary_mode=True, seed=42)
    prompt = (packet_dir / "prompt.md").read_text()
    assert '"made_of": "woodblock"' in prompt
    assert "Pick X or Y" in prompt

    key = json.loads(key_path.read_text())
    wolf_c = next(c for c, a in key["candidates"].items() if a == "creature.wolf")
    bad_c = next(c for c, a in key["candidates"].items() if a == "creature.wolf-bad")

    passing = {
        "made_of": "woodblock",
        "scores": {"craft": 3, "planes": 3, "silhouette": 2, "surface": 2, "motion": None, "fidelity": 2, "game_size": 3, "appeal": 2},
        "betrays": ["a", "b", "c"],
        "findings": [],
    }
    failing = {
        "made_of": "clay",
        "scores": {"craft": 1, "planes": 1, "silhouette": 2, "surface": 1, "motion": None, "fidelity": 1, "game_size": 2, "appeal": 1},
        "betrays": ["a", "b", "c"],
        "findings": [{"line": "craft", "sheet": "B", "view": "game", "what": "clay", "to_clear": "carve", "severity": "blocking"}],
    }

    opus_v = tmp_path / "opus-5.5.json"
    astra_v = tmp_path / "astra-6.2.json"
    opus_v.write_text(json.dumps({"candidates": {wolf_c: passing, bad_c: failing}, "pair": "X"}))
    astra_v.write_text(json.dumps({"candidates": {wolf_c: passing, bad_c: failing}, "pair": "Y"}))

    records = rev.record_round(rubric, str(packet_dir), [opus_v, astra_v], root=tmp_path)
    assert records[0]["result"] == "block"
    assert records[0]["blocking"] == ["astra-6.2"]


def test_stylized_cli_end_to_end_and_rejects_malformed_verdict(tmp_path: Path) -> None:
    rubric_path = tmp_path / "art/reviews/rubric.json"
    rubric_path.parent.mkdir(parents=True)
    rubric_path.write_text(json.dumps(_stylized_rubric_dict()))

    sheets = tmp_path / "captures/courtyard"
    sheets.mkdir(parents=True)
    (sheets / "board_wide_compare.png").write_bytes(b"wide")
    settled = tmp_path / "art/plates/courtyard/settled.md"
    settled.parent.mkdir(parents=True)
    settled.write_text("- Keep roofline silhouettes unobstructed.\n")

    pkt = subprocess.run(
        [
            sys.executable,
            str(REVIEW_SCRIPT),
            "packet",
            "--rubric",
            str(rubric_path),
            "--root",
            str(tmp_path),
            "--candidate",
            f"courtyard_study={sheets}",
            "--subject",
            "art/plates/courtyard",
            "--seed",
            "7",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert pkt.returncode == 0, pkt.stdout + pkt.stderr
    packet_dir = Path(pkt.stdout.strip())
    assert "Keep roofline silhouettes unobstructed." in (packet_dir / "prompt.md").read_text()

    key = json.loads(packet_dir.with_name(f"{packet_dir.name}.key.json").read_text())
    code = next(iter(key["candidates"]))

    bad_v = tmp_path / "fable-5.2.json"
    bad_v.write_text(json.dumps({"candidates": {code: {"first": "wrong", "scores": {}, "betrays": ["only-one"], "findings": []}}}))
    bad_run = subprocess.run(
        [sys.executable, str(REVIEW_SCRIPT), "record", "--rubric", str(rubric_path), "--root", str(tmp_path), key["packet"], str(bad_v)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bad_run.returncode != 0
    assert "verdicts do not fit the rubric" in bad_run.stderr

    good_entry = {
        "first": "stylized ink 3D",
        "scores": {
            "silhouette_and_motion": 3,
            "shadow_and_light": 3,
            "ink_contours": 3,
            "palette_and_surface": 2,
            "camera_readability": 3,
        },
        "betrays": ["a", "b", "c"],
        "findings": [],
    }
    fable = tmp_path / "fable-5.2.json"
    astra = tmp_path / "astra-6.2.json"
    fable.write_text(json.dumps({"candidates": {code: good_entry}}))
    astra.write_text(json.dumps({"candidates": {code: good_entry}}))

    rec = subprocess.run(
        [
            sys.executable,
            str(REVIEW_SCRIPT),
            "record",
            "--rubric",
            str(rubric_path),
            "--root",
            str(tmp_path),
            key["packet"],
            str(fable),
            str(astra),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert rec.returncode == 0, rec.stdout + rec.stderr
    assert "round 1 of courtyard_study: pass" in rec.stdout

    st = subprocess.run(
        [sys.executable, str(REVIEW_SCRIPT), "status", "--rubric", str(rubric_path), "--root", str(tmp_path), "courtyard_study"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert st.returncode == 0 and "round 1: pass" in st.stdout


def test_canary_fingerprint_drift_fails_packet(tmp_path: Path) -> None:
    rev = _load_review()
    rubric_path = tmp_path / "art/reviews/rubric.json"
    rubric_path.parent.mkdir(parents=True)
    rubric_path.write_text(json.dumps(_stylized_rubric_dict()))
    rubric = rev.load_rubric(rubric_path)

    good_dir = tmp_path / "s/good"
    bad_dir = tmp_path / "s/bad"
    good_dir.mkdir(parents=True)
    bad_dir.mkdir(parents=True)
    (good_dir / "a.png").write_bytes(b"good")
    (bad_dir / "a.png").write_bytes(b"bad-v1")

    rev.freeze_canary(rubric, "bad", bad_dir, "subj", "known bad", root=tmp_path)
    (bad_dir / "a.png").write_bytes(b"bad-tampered")

    provider = rev.DirectoryProvider({"good": good_dir}, root=tmp_path, subject_map={"good": "subj"}, canaries=rev.load_canaries(rubric, tmp_path))
    with pytest.raises(SystemExit, match="changed since it was frozen"):
        rev.create_packet(rubric, ["good"], root=tmp_path, provider=provider, canary_mode=True)
