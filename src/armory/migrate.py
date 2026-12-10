"""Migrate user skills from a pre-existing ~/.agents backup into an Armory store."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

IGNORED_NAMES = frozenset({".DS_Store", "Thumbs.db"})


@dataclass
class MigrationReport:
    restored: list[str] = field(default_factory=list)
    collided: list[str] = field(default_factory=list)
    left_in_backup: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _git_exclude_path(store: Path) -> Path | None:
    git_entry = store / ".git"
    if git_entry.is_dir():
        return git_entry / "info" / "exclude"
    return None


def _add_git_excludes(store: Path, patterns: list[str]) -> None:
    if not patterns:
        return
    exclude_file = _git_exclude_path(store)
    if exclude_file is None:
        return
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    existing_lines = {line.strip() for line in existing.splitlines()}
    to_add = [p for p in patterns if p not in existing_lines]
    if not to_add:
        return
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    exclude_file.write_text(existing + prefix + "\n".join(to_add) + "\n", encoding="utf-8", newline="\n")


def migrate_backup(backup: Path, store: Path, *, dry_run: bool = False) -> MigrationReport:
    report = MigrationReport()
    if not backup.is_dir():
        report.errors.append(f"backup directory not found: {backup}")
        return report
    if not store.is_dir():
        report.errors.append(f"store directory not found: {store}")
        return report
    if backup.resolve() == store.resolve():
        report.errors.append(f"backup and store refer to the same directory: {store}")
        return report

    skills_dest = store / "skills"
    exclude_patterns: list[str] = []

    for entry in sorted(backup.iterdir(), key=lambda p: p.name):
        if entry.name in IGNORED_NAMES:
            continue
        if entry.name != "skills" or not entry.is_dir():
            report.left_in_backup.append(entry.name)
            continue

        for skill_entry in sorted(entry.iterdir(), key=lambda p: p.name):
            if skill_entry.name in IGNORED_NAMES:
                continue
            is_skill_dir = skill_entry.is_dir() and not skill_entry.name.startswith(".") and (skill_entry / "SKILL.md").is_file()
            if not is_skill_dir:
                report.left_in_backup.append(f"skills/{skill_entry.name}")
                continue
            dest = skills_dest / skill_entry.name
            if dest.exists() or dest.is_symlink():
                report.collided.append(skill_entry.name)
                continue
            report.restored.append(skill_entry.name)
            exclude_patterns.append(f"skills/{skill_entry.name}/")
            if not dry_run:
                skills_dest.mkdir(parents=True, exist_ok=True)
                shutil.copytree(skill_entry.resolve(), dest, symlinks=False)

    if not dry_run:
        _add_git_excludes(store, exclude_patterns)

    return report
