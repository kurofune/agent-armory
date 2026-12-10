"""Tests for armory migrate, doctor uv warning, and end-to-end install.sh / install.ps1."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
SRC = STORE / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from armory.cli import main as armory_main
from armory.deploy import BEGIN_MARKER, apply_store
from armory.doctor import run_doctor
from armory.migrate import migrate_backup
from armory.paths import current_os


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, f"git {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}"
    return res


def _make_git_armory_repo(dest: Path) -> Path:
    dest.mkdir(parents=True)
    shutil.copy2(STORE / "pyproject.toml", dest / "pyproject.toml")
    shutil.copy2(STORE / ".gitignore", dest / ".gitignore")
    shutil.copytree(
        STORE / "src",
        dest / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (dest / "AGENTS.md").write_text("# Global Agent Rules\n\nShared rule.\n", encoding="utf-8")
    (dest / "README.md").write_text("# Agent Armory\n", encoding="utf-8")
    (dest / ".skill-lock.json").write_text('{"version": 1, "skills": {}}\n', encoding="utf-8")
    (dest / "skills" / "alpha").mkdir(parents=True)
    (dest / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\narmory alpha\n", encoding="utf-8")
    (dest / "harness" / "beads").mkdir(parents=True)
    (dest / "harness" / "beads" / "PRIME.md").write_text("# Beads\nGlobal prime.\n", encoding="utf-8")
    (dest / "harnesses.toml").write_text(
        '[claude]\nhome = "~/.claude"\nrules_file = "CLAUDE.md"\nskills_dir = "skills"\n'
        'skills_mode = "link"\nskills = "*"\nenabled = true\n\n'
        '[codex]\nhome = "~/.codex"\nrules_file = "AGENTS.md"\nskills_dir = "skills"\n'
        'skills_mode = "native"\nskills = "*"\nenabled = true\n',
        encoding="utf-8",
    )
    _git(dest, "init")
    _git(dest, "add", ".")
    _git(dest, "commit", "-m", "init test armory")
    return dest


def test_migrate_backup_restores_non_conflicting_skills_and_keeps_git_clean(tmp_path):
    store = _make_git_armory_repo(tmp_path / "store")
    backup = tmp_path / "agents.bak"
    (backup / "skills" / "work-helper" / "refs").mkdir(parents=True)
    (backup / "skills" / "work-helper" / "SKILL.md").write_text("work helper skill\n", encoding="utf-8")
    (backup / "skills" / "work-helper" / "refs" / "guide.md").write_text("guide\n", encoding="utf-8")
    (backup / "skills" / "alpha").mkdir(parents=True)
    (backup / "skills" / "alpha" / "SKILL.md").write_text("user old alpha\n", encoding="utf-8")
    (backup / ".skill-lock.json").write_text('{"old": true}\n', encoding="utf-8")
    (backup / "custom.txt").write_text("keep me\n", encoding="utf-8")
    (backup / ".DS_Store").write_bytes(b"junk")

    preview = migrate_backup(backup, store, dry_run=True)
    assert not preview.errors
    assert preview.restored == ["work-helper"]
    assert preview.collided == ["alpha"]
    assert preview.left_in_backup == [".skill-lock.json", "custom.txt"]
    assert not (store / "skills" / "work-helper").exists()

    report = migrate_backup(backup, store, dry_run=False)
    assert not report.errors
    assert report.restored == ["work-helper"]
    assert report.collided == ["alpha"]
    assert report.left_in_backup == [".skill-lock.json", "custom.txt"]

    assert (store / "skills" / "work-helper" / "SKILL.md").read_text(encoding="utf-8") == "work helper skill\n"
    assert (store / "skills" / "work-helper" / "refs" / "guide.md").read_text(encoding="utf-8") == "guide\n"
    assert (store / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: alpha\n---\narmory alpha\n"
    assert (store / ".skill-lock.json").read_text(encoding="utf-8") == '{"version": 1, "skills": {}}\n'

    exclude_text = (store / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "skills/work-helper/" in exclude_text.splitlines()
    assert _git(store, "status", "--porcelain").stdout.strip() == ""

    second = migrate_backup(backup, store, dry_run=False)
    assert not second.errors
    assert second.restored == []
    assert sorted(second.collided) == ["alpha", "work-helper"]
    exclude_lines = (store / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude_lines.count("skills/work-helper/") == 1


def test_migrate_cli_prints_summary_and_rejects_missing_dir(tmp_path, monkeypatch, capsys):
    store = _make_git_armory_repo(tmp_path / "store")
    backup = tmp_path / "agents.bak"
    (backup / "skills" / "only-skill").mkdir(parents=True)
    (backup / "skills" / "only-skill" / "SKILL.md").write_text("solo\n", encoding="utf-8")

    monkeypatch.setenv("ARMORY_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTS_STORE", str(store))

    rc = armory_main(["migrate", str(backup)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "+ restored skill only-skill" in out
    assert "you can remove" in out

    bad_rc = armory_main(["migrate", str(tmp_path / "does-not-exist")])
    assert bad_rc == 1


def test_doctor_treats_missing_uv_as_warning_not_error(tmp_path, monkeypatch):
    store = _make_git_armory_repo(tmp_path / "store")
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/git" if cmd == "git" else None)

    plat = current_os()
    r = apply_store(store, home, harnesses_filter=["claude"], os_name=plat, run_actions=False)
    assert not r.errors

    _, warnings, errors = run_doctor(store, home, os_name=plat)
    assert not errors
    assert any("uv: not installed" in w for w in warnings)


def test_installer_end_to_end_migrates_existing_agents_and_is_idempotent(tmp_path):
    if not shutil.which("uv") or not shutil.which("git"):
        pytest.skip("uv and git are required for end-to-end installer test")

    upstream = _make_git_armory_repo(tmp_path / "upstream")
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("# My Work Rules\n", encoding="utf-8")

    old_agents = home / ".agents"
    (old_agents / "skills" / "work-helper").mkdir(parents=True)
    (old_agents / "skills" / "work-helper" / "SKILL.md").write_text("work helper\n", encoding="utf-8")
    (old_agents / "skills" / "alpha").mkdir(parents=True)
    (old_agents / "skills" / "alpha" / "SKILL.md").write_text("old user alpha\n", encoding="utf-8")
    (old_agents / ".skill-lock.json").write_text('{"old": true}\n', encoding="utf-8")

    if not sys.platform.startswith("win"):
        (home / ".claude" / "skills" / "work-helper").symlink_to("../../.agents/skills/work-helper")

    tool_dir = tmp_path / "uv-tools"
    bin_dir = tmp_path / "uv-bin"
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "ARMORY_HOME": str(home),
        "ARMORY_REPO": str(upstream),
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
    }
    if not sys.platform.startswith("win") and "UV_CACHE_DIR" not in env:
        env["UV_CACHE_DIR"] = str(Path.home() / ".cache" / "uv")
    env.pop("AGENTS_STORE", None)

    if sys.platform.startswith("win"):
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STORE / "install.ps1")]
    else:
        cmd = ["sh", str(STORE / "install.sh")]

    first = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert first.returncode == 0, f"first install failed:\n{first.stdout}\n{first.stderr}"

    assert (home / ".agents.bak" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "old user alpha\n"
    assert (home / ".agents" / "skills" / "work-helper" / "SKILL.md").read_text(encoding="utf-8") == "work helper\n"
    assert (home / ".agents" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: alpha\n---\narmory alpha\n"
    assert _git(home / ".agents", "status", "--porcelain").stdout.strip() == ""

    claude_md = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "# My Work Rules" in claude_md
    assert BEGIN_MARKER in claude_md
    assert (home / ".claude" / "skills" / "work-helper" / "SKILL.md").read_text(encoding="utf-8") == "work helper\n"
    assert (home / ".claude" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: alpha\n---\narmory alpha\n"

    second = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert second.returncode == 0, f"second install failed:\n{second.stdout}\n{second.stderr}"
    assert "using existing Agent Armory checkout" in second.stdout
    assert len(list(home.glob(".agents.bak*"))) == 1
