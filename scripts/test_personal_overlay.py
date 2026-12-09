"""Validate the private personal/ manifest and cross-platform Python statusline."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
PERSONAL = STORE / "personal"

pytestmark = pytest.mark.skipif(
    not PERSONAL.is_dir(),
    reason="personal/ overlay absent (public export)",
)


def test_personal_manifest_paths_exist():
    manifest = tomllib.loads((PERSONAL / "manifest.toml").read_text(encoding="utf-8"))
    addendum = manifest.get("agents", {}).get("addendum")
    if addendum:
        assert (PERSONAL / addendum).is_file(), addendum
    for section in ("copy", "json_seed", "json_patch", "toml_seed"):
        for item in manifest.get(section, []):
            assert (PERSONAL / item["src"]).is_file(), item["src"]
            for ov in item.get("overlays", []):
                assert (PERSONAL / ov["src"]).is_file(), ov["src"]
    actions = manifest.get("actions", {})
    for key in ("brewfile", "claude_marketplaces"):
        if key in actions:
            assert (PERSONAL / actions[key]["path"]).is_file(), key
    for key in ("secrets_gui_plist", "secrets_gui_script"):
        if key in actions:
            assert (PERSONAL / actions[key]).is_file(), key


def test_personal_excluded_from_publish_allowlist():
    pub = tomllib.loads((STORE / "publish.toml").read_text(encoding="utf-8"))
    assert "personal" not in pub.get("include", [])


def test_python_statusline_renders_cleanly(tmp_path):
    payload = {
        "workspace": {"current_dir": str(tmp_path), "project_dir": str(tmp_path)},
        "model": {"display_name": "Fable 5.2"},
        "context_window": {"context_window_size": 200000, "used_percentage": 42.5},
        "rate_limits": {"five_hour": {"used_percentage": 19.6}, "seven_day": {"used_percentage": 55.2}},
    }
    res = subprocess.run(
        [sys.executable, str(PERSONAL / "claude/statusline.py")],
        input=json.dumps(payload).encode("utf-8"),
        env={**__import__("os").environ, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", errors="replace")
    out = res.stdout.decode("utf-8")
    assert "Fable 5.2" in out
    assert "42%" in out
    assert "85.0K / 200.0K" in out
    assert "5h: 20%" in out
    assert "7d: 55%" in out
    assert tmp_path.name in out
