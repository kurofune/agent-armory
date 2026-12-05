"""Tests for the harness config symlinks chezmoi deploys.

Every `symlink_` file under `home/` holds one line: the link target chezmoi
writes into `~/.claude` or `~/.codex` (CLAUDE.md, the statusline, hooks, an
output style, the Codex config, and local bin wrappers).

Nothing checked them until now. `bootstrap.sh` counts skill links only, so a
rename in `harness/` would ship a dangling link to the next fresh machine while
bootstrap printed ok — the silent failure the symlink law exists to prevent.

These tests read the real store, because the store's own data is what they are
about. They need no `$HOME` and no chezmoi: a relative link target is resolved
by joining it to the directory the link sits in, and that is arithmetic.
"""

from __future__ import annotations

import posixpath
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
SOURCE = STORE / "home"


def deployed_dir(src: Path) -> str:
    """Where under `$HOME` chezmoi puts this link, as a POSIX path.

    `home/dot_claude/hooks/symlink_allow-sleep.sh` deploys to
    `~/.claude/hooks/allow-sleep.sh`, so its directory is `.claude/hooks`.
    Only a whole path component named `dot_x` becomes `.x`.
    """
    parts = src.relative_to(SOURCE).parent.parts
    return posixpath.join(*(
        "." + p[len("dot_"):] if p.startswith("dot_") else p for p in parts
    )) if parts else ""


def links() -> list[Path]:
    return sorted(SOURCE.rglob("symlink_*"))


def ids(paths: list[Path]) -> list[str]:
    return [str(p.relative_to(SOURCE)) for p in paths]


ALL = links()


def test_the_store_has_config_links_to_check():
    # Guards the three tests below. An rglob that matches nothing makes a
    # parametrised test vacuously green, which reads as "checked, all fine".
    assert len(ALL) >= 11


@pytest.mark.parametrize("src", ALL, ids=ids(ALL))
def test_the_target_is_relative(src: Path):
    # An absolute link breaks under any other $HOME, and un-versions its target
    # when committed. (README, "Symlink law")
    target = src.read_text(encoding="utf-8").strip()
    assert target
    assert not target.startswith("/"), target
    assert "~" not in target, target


@pytest.mark.parametrize("src", ALL, ids=ids(ALL))
def test_the_target_resolves_inside_the_store(src: Path):
    # A link that leaves the store is a pointer at machine state, which is the
    # thing this repo exists to stop carrying.
    target = src.read_text(encoding="utf-8").strip()
    resolved = posixpath.normpath(posixpath.join(deployed_dir(src), target))
    assert resolved.startswith(".agents/"), resolved


@pytest.mark.parametrize("src", ALL, ids=ids(ALL))
def test_the_target_exists(src: Path):
    # The one that catches a rename in harness/.
    target = src.read_text(encoding="utf-8").strip()
    resolved = posixpath.normpath(posixpath.join(deployed_dir(src), target))
    assert (STORE / resolved[len(".agents/"):]).exists(), resolved


# ------------------------------------------------------------- the arithmetic

def test_deployed_dir_turns_a_dot_prefix_into_a_dot():
    assert deployed_dir(SOURCE / "dot_claude" / "symlink_CLAUDE.md") == ".claude"


def test_deployed_dir_handles_a_nested_directory():
    src = SOURCE / "dot_claude" / "hooks" / "symlink_allow-sleep.sh"
    assert deployed_dir(src) == ".claude/hooks"


def test_deployed_dir_only_rewrites_a_whole_component():
    # `s/dot_/./g` would mangle a file whose name contains dot_. None do today,
    # and this is what keeps that true.
    src = SOURCE / "dot_codex" / "rules" / "symlink_default.rules"
    assert deployed_dir(src) == ".codex/rules"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
