"""Memory policy for the private personal/ overlay: bd is the one memory bank, so harness memory stays off."""

import json
import tomllib
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
PERSONAL = STORE / "personal"

pytestmark = pytest.mark.skipif(
    not PERSONAL.is_dir(),
    reason="personal/ overlay absent (public export)",
)


def test_claude_auto_memory_is_off():
    settings = json.loads((PERSONAL / "claude/settings.json").read_text(encoding="utf-8"))
    assert settings.get("autoMemoryEnabled") is False


def test_codex_memories_are_off():
    seed = tomllib.loads((PERSONAL / "codex/config.seed.toml").read_text(encoding="utf-8"))
    assert seed.get("features", {}).get("memories") is False
