"""Every skill that another skill loads through the Skill tool must exist and stay model-invocable.

`disable-model-invocation: true` makes a skill slash-only, and the Skill tool
then refuses it, so a caller that names it breaks without any error at edit time.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
SKILLS = STORE / "skills"

QUOTED_NAME = re.compile(r'"([a-z0-9]+(?:-[a-z0-9]+)*)"')
SLASH_ONLY = re.compile(r"^disable-model-invocation:\s*true\s*$", re.M)


def frontmatter(skill_md: Path) -> str:
    text = skill_md.read_text()
    if not text.startswith("---\n"):
        return ""
    return text[4 : text.find("\n---", 4)]


def skill_tool_calls() -> list[tuple[str, int, str]]:
    calls = []
    for skill_md in sorted(SKILLS.glob("*/SKILL.md")):
        for lineno, line in enumerate(skill_md.read_text().splitlines(), 1):
            if "Skill tool" not in line:
                continue
            for name in QUOTED_NAME.findall(line):
                calls.append((f"{skill_md.parent.name}:{lineno}", name, line))
    return calls


def test_callees_exist_and_are_model_invocable():
    for caller, callee, _line in skill_tool_calls():
        skill_md = SKILLS / callee / "SKILL.md"
        assert skill_md.exists(), f"{caller} loads skill {callee!r}, which is not in the store"
        assert not SLASH_ONLY.search(frontmatter(skill_md)), (
            f"{caller} loads skill {callee!r} through the Skill tool, but it is slash-only"
        )


SLASH_REF = re.compile(r"(?<![\w/.~-])/([a-z0-9]+(?:-[a-z0-9]+)*)\b(?![/.])")


def slash_only_skills() -> set[str]:
    return {
        skill_md.parent.name
        for skill_md in SKILLS.glob("*/SKILL.md")
        if SLASH_ONLY.search(frontmatter(skill_md))
    }


def agent_read_files() -> list[Path]:
    return [STORE / "AGENTS.md", *sorted(SKILLS.glob("*/SKILL.md"))]


def slash_refs_to_slash_only() -> list[str]:
    reserved = slash_only_skills()
    hits = []
    for path in agent_read_files():
        owner = path.parent.name if path.name == "SKILL.md" else None
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for name in SLASH_REF.findall(line):
                if name in reserved and name != owner:
                    hits.append(f"{path.relative_to(STORE)}:{lineno} names /{name}")
    return hits


def test_agent_read_files_never_send_agents_to_a_slash_only_skill():
    """An agent told to run /X calls the Skill tool, which refuses a slash-only X."""
    assert not slash_refs_to_slash_only(), "\n".join(slash_refs_to_slash_only())
