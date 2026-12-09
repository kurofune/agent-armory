"""Tests for home_audit.py: one home per hand-authored config file."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import home_audit  # noqa: E402


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / ".agents/harness/claude/hooks").mkdir(parents=True)
    (tmp_path / ".agents/skills/grilling").mkdir(parents=True)
    (tmp_path / ".claude/hooks").mkdir(parents=True)
    (tmp_path / ".claude/skills").mkdir(parents=True)
    (tmp_path / ".codex").mkdir()
    return tmp_path


def _audit(home: Path, managed: set[Path] = frozenset()) -> list[str]:
    return home_audit.audit(home, home / ".agents", set(managed))


def test_real_hook_file_outside_the_store_is_flagged(home: Path) -> None:
    (home / ".claude/hooks/herdr-pane-label.py").write_text("x\n")

    assert _audit(home) == [
        "unmanaged: ~/.claude/hooks/herdr-pane-label.py (move it into the store and run `armory apply`, or list its owner)"
    ]


def test_link_into_the_store_passes(home: Path) -> None:
    target = home / ".agents/harness/claude/hooks/herdr-pane-label.py"
    target.write_text("x\n")
    (home / ".claude/hooks/herdr-pane-label.py").symlink_to("../../.agents/harness/claude/hooks/herdr-pane-label.py")

    assert _audit(home) == []


def test_link_out_of_the_store_is_flagged(home: Path) -> None:
    (home / "elsewhere.sh").write_text("x\n")
    (home / ".claude/hooks/x.sh").symlink_to(home / "elsewhere.sh")

    assert _audit(home)[0].startswith("unmanaged: ~/.claude/hooks/x.sh")


def test_armory_managed_copied_file_passes(home: Path) -> None:
    copied = home / ".claude/hooks/playwright-stray-cleanup.sh"
    copied.write_text("x\n")

    assert _audit(home, {copied}) == []


def test_file_another_tool_owns_passes(home: Path) -> None:
    (home / ".claude/hooks/herdr-agent-state.sh").write_text("x\n")
    (home / ".codex/skills/.system").mkdir(parents=True)

    assert _audit(home) == []


def test_app_state_outside_the_surface_is_ignored(home: Path) -> None:
    (home / ".claude/history.jsonl").write_text("{}\n")
    (home / ".codex/config.toml").write_text("x = 1\n")

    assert _audit(home) == []


def test_a_global_antigravity_hooks_file_outside_the_store_is_flagged(home: Path) -> None:
    (home / ".gemini/config/rules").mkdir(parents=True)
    (home / ".gemini/config/hooks.json").write_text("{}\n")
    (home / ".gemini/config/rules/style.md").write_text("x\n")
    (home / ".gemini/config/mcp_config.json").write_text("{}\n")

    assert _audit(home) == [
        "unmanaged: ~/.gemini/config/hooks.json (move it into the store and run `armory apply`, or list its owner)",
        "unmanaged: ~/.gemini/config/rules/style.md (move it into the store and run `armory apply`, or list its owner)",
    ]


def test_skill_in_skills_and_a_bundle_is_a_duplicate(home: Path) -> None:
    (home / ".agents/bundles/gamedev/.agents/skills/grilling").mkdir(parents=True)
    (home / ".agents/bundles/gamedev/.agents/skills/runpod").mkdir(parents=True)

    assert _audit(home) == ["duplicate: skill grilling is in skills/ and in bundles/gamedev"]
