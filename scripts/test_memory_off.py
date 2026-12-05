"""Memory policy (AGENTS.md § Landing, tests, and repo conventions): bd is the one memory bank, so harness memory stays off."""
import json
import tomllib
from pathlib import Path

STORE = Path(__file__).resolve().parent.parent


def test_claude_auto_memory_is_off():
    settings = json.loads((STORE / "home/dot_claude/private_settings.json").read_text())
    assert settings.get("autoMemoryEnabled") is False


def test_codex_memories_are_off():
    seed = tomllib.loads((STORE / "harness/codex/config.seed.toml").read_text())
    assert seed.get("features", {}).get("memories") is False
