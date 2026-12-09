#!/usr/bin/env python3
"""Every hand-authored agent config file has one home: this store.

Flags two kinds of drift:
  unmanaged: a real file in a harness config location that is neither tracked
             in armory's manifest nor a link into the store.
  duplicate: one skill name in `skills/` and in a bundle's `.agents/skills/`.

    scripts/home_audit.py          # print findings; exit 1 when any
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

STORE_SRC = Path(__file__).resolve().parent.parent / "src"
if str(STORE_SRC) not in sys.path:
    sys.path.insert(0, str(STORE_SRC))

from armory.deploy import load_manifest

SURFACE = {
    ".claude": ["CLAUDE.md", "statusline.py", "statusline-command.sh", "hooks/*", "skills/*", "agents/*",
                "commands/*", "rules/*", "output-styles/*"],
    ".codex": ["AGENTS.md", "hooks.json", "rules/*", "prompts/*", "skills/*"],
    ".gemini": ["GEMINI.md", "config/skills/*", "config/skills.json", "config/hooks.json",
                "config/rules/*", "config/rules.json"],
}
OWNED_ELSEWHERE = {
    ".claude/hooks/herdr-agent-state.sh",
    ".codex/herdr-agent-state.sh",
    ".codex/skills/.system",
    ".claude/skills/.trash",
}


def armory_targets(home: Path | None = None) -> set[Path]:
    resolved_home = home or Path.home()
    manifest = load_manifest(resolved_home)
    targets: set[Path] = set()
    for p_str in manifest.get("files", {}):
        p = Path(p_str)
        targets.add(p)
        for parent in p.parents:
            if parent == resolved_home:
                break
            targets.add(parent)
    for p_str in manifest.get("marked_blocks", {}):
        targets.add(Path(p_str))
    for p_str in manifest.get("links", {}):
        targets.add(Path(p_str))
    for p_str in manifest.get("seeds", []):
        targets.add(Path(p_str))
    return targets


def surface_entries(home: Path):
    for harness, patterns in SURFACE.items():
        root = home / harness
        for pattern in patterns:
            yield from sorted(root.glob(pattern)) if "*" in pattern else (
                [root / pattern] if (root / pattern).exists() or (root / pattern).is_symlink() else [])


def links_into(path: Path, store: Path) -> bool:
    if not path.is_symlink():
        return False
    try:
        path.resolve().relative_to(store.resolve())
        return True
    except ValueError:
        return False


def unmanaged(home: Path, store: Path, managed: set[Path]) -> list[str]:
    found = []
    for entry in surface_entries(home):
        rel = entry.relative_to(home).as_posix()
        if rel in OWNED_ELSEWHERE or links_into(entry, store) or entry in managed:
            continue
        found.append(f"unmanaged: ~/{rel} (move it into the store and run `armory apply`, or list its owner)")
    return found


def duplicates(store: Path) -> list[str]:
    local = {p.name for p in (store / "skills").iterdir() if p.is_dir()} if (store / "skills").is_dir() else set()
    found = []
    for bundle in sorted((store / "bundles").glob("*/.agents/skills")):
        for name in sorted(p.name for p in bundle.iterdir() if p.is_dir() and p.name in local):
            found.append(f"duplicate: skill {name} is in skills/ and in bundles/{bundle.parts[-3]}")
    return found


def audit(home: Path, store: Path, managed: set[Path]) -> list[str]:
    return unmanaged(home, store, managed) + duplicates(store)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    home = Path.home()
    findings = audit(home, home / ".agents", armory_targets(home))
    for line in findings:
        print(line)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
