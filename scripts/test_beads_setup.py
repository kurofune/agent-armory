"""End-to-end tests for `armory beads team|local|prime-hook` using real `bd` and a disposable git origin."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
ARMORY = STORE / "bin" / "armory"
REAL_BD = shutil.which("bd", path="/opt/homebrew/bin:/usr/local/bin") or shutil.which("bd")
needs_bd = pytest.mark.skipif(REAL_BD is None, reason="requires real bd installed")


def run_git(repo: Path, *args: str, env: dict | None = None) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout
    return res.stdout


def make_repo_with_origin(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    origin = tmp_path / "origin.git"
    repo = tmp_path / "workrepo"
    env = {
        **os.environ,
        "HOME": str(fake_home),
        "ARMORY_HOME": str(fake_home),
        "GIT_CONFIG_GLOBAL": str(fake_home / ".gitconfig"),
        "BD_REAL": REAL_BD or "bd",
    }
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], env=env, check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], env=env, check=True)
    run_git(repo, "config", "user.email", "dev@example.test", env=env)
    run_git(repo, "config", "user.name", "Dev", env=env)
    (repo / "README.md").write_text("# Work Repo\n", encoding="utf-8")
    run_git(repo, "add", "README.md", env=env)
    run_git(repo, "commit", "-q", "-m", "feat: initial", env=env)
    run_git(repo, "push", "-q", "-u", "origin", "main", env=env)
    return repo, origin, env


def run_armory(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ARMORY), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


def test_beads_requires_explicit_mode(tmp_path):
    res = subprocess.run([sys.executable, str(ARMORY), "beads"], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 1
    assert "armory beads team" in res.stdout
    assert "armory beads local" in res.stdout


@needs_bd
def test_local_mode_leaves_git_global_config_and_seeded_origin_ref_completely_untouched(tmp_path):
    repo, origin, env = make_repo_with_origin(tmp_path)
    head_before = run_git(repo, "rev-parse", "HEAD", env=env).strip()
    run_git(origin, "update-ref", "refs/dolt/data", head_before, env=env)
    refs_before = run_git(origin, "for-each-ref", env=env).strip()
    assert "refs/dolt/data" in refs_before

    first = run_armory(repo, env, "beads", "local", "--prefix", "loc")
    assert first.returncode == 0, first.stdout + first.stderr

    assert run_git(repo, "rev-parse", "HEAD", env=env).strip() == head_before
    assert run_git(repo, "status", "--porcelain", env=env).strip() == ""
    assert not (Path(env["HOME"]) / ".gitconfig").exists()

    local_prime = (repo / ".beads" / "PRIME.md").read_text(encoding="utf-8")
    assert "NEVER" in local_prime and "bd dolt push" in local_prime
    assert (repo / ".claude" / "settings.local.json").is_file()
    assert (repo / ".agents" / "hooks.json").is_file()

    assert subprocess.run(
        [REAL_BD, "create", "--title", "private note", "--type", "task", "--priority", "2"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    ).returncode == 0

    for sync_cmd in ([REAL_BD, "dolt", "push", "--yes"], [REAL_BD, "sync", "--yes"]):
        out = subprocess.run(sync_cmd, cwd=repo, env=env, capture_output=True, text=True)
        assert "dolt.local-only=true" in out.stdout + out.stderr

    second = run_armory(repo, env, "beads", "local", "--prefix", "loc")
    assert second.returncode == 0, second.stdout + second.stderr
    assert run_git(origin, "for-each-ref", env=env).strip() == refs_before
    assert run_git(repo, "status", "--porcelain", env=env).strip() == ""


@needs_bd
def test_local_mode_refuses_to_convert_existing_tracked_team_beads(tmp_path):
    repo, _, env = make_repo_with_origin(tmp_path)
    (repo / ".beads").mkdir()
    (repo / ".beads" / "config.yaml").write_text("issue-prefix: team\n", encoding="utf-8")
    run_git(repo, "add", ".beads/config.yaml", env=env)
    run_git(repo, "commit", "-q", "-m", "chore: team beads", env=env)

    res = run_armory(repo, env, "beads", "local")
    assert res.returncode == 1
    assert "refusing to convert" in res.stderr


@needs_bd
def test_team_mode_preflights_dirty_files_preserves_foreign_hooks_and_defaults_to_per_user_hooks(tmp_path):
    repo, _, env = make_repo_with_origin(tmp_path)
    (repo / "AGENTS.md").write_text("# Team\n", encoding="utf-8")
    run_git(repo, "add", "AGENTS.md", env=env)
    run_git(repo, "commit", "-q", "-m", "docs: agents", env=env)

    (repo / "AGENTS.md").write_text("# Team dirty\n", encoding="utf-8")
    dirty_res = run_armory(repo, env, "beads", "team", "--prefix", "tm")
    assert dirty_res.returncode == 1
    assert "uncommitted or untracked" in dirty_res.stderr
    assert not (repo / ".beads").exists()

    run_git(repo, "checkout", "--", "AGENTS.md", env=env)
    (repo / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    untracked_res = run_armory(repo, env, "beads", "team", "--prefix", "tm")
    assert untracked_res.returncode == 1
    assert ".gitignore" in untracked_res.stderr
    assert not (repo / ".beads").exists()
    (repo / ".gitignore").unlink()
    run_git(repo, "config", "core.hooksPath", ".husky", env=env)

    ok = run_armory(repo, env, "beads", "team", "--prefix", "tm")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "preserving" in ok.stdout or "--skip-hooks" in ok.stdout
    assert run_git(repo, "config", "--get", "core.hooksPath", env=env).strip() == ".husky"
    assert not (repo / ".claude" / "settings.json").exists()
    assert run_git(repo, "ls-files", ".agents/hooks.json", env=env).strip() == ""
    assert run_git(repo, "status", "--porcelain", env=env).strip() == ""
    assert run_git(repo, "log", "-1", "--format=%s", env=env).startswith("chore(beads): adopt team beads (tm-")

    promote = run_armory(repo, env, "beads", "team", "--prefix", "tm", "--commit-hooks")
    assert promote.returncode == 0, promote.stdout + promote.stderr
    assert run_git(repo, "ls-files", ".agents/hooks.json", env=env).strip() == ".agents/hooks.json"


@needs_bd
def test_team_mode_commit_hooks_wires_all_three_harnesses_and_keeps_existing_entries(tmp_path):
    repo, _, env = make_repo_with_origin(tmp_path)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(json.dumps({"outputStyle": "x"}) + "\n", encoding="utf-8")
    (repo / ".agents").mkdir()
    (repo / ".agents" / "hooks.json").write_text(json.dumps({"lint": {"PostToolUse": []}}) + "\n", encoding="utf-8")
    run_git(repo, "add", ".claude/settings.json", ".agents/hooks.json", env=env)
    run_git(repo, "commit", "-q", "-m", "chore: existing hooks", env=env)

    res = run_armory(repo, env, "beads", "team", "--prefix", "tm", "--commit-hooks")
    assert res.returncode == 0, res.stdout + res.stderr

    claude = json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert claude["outputStyle"] == "x"
    assert claude["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "bd prime --hook-json"
    codex = json.loads((repo / ".codex" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(codex) == {"SessionStart", "UserPromptSubmit", "PreCompact", "PostCompact"}
    agy = json.loads((repo / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert agy["lint"] == {"PostToolUse": []}
    assert agy["beads-prime"]["SessionStart"][0]["command"] == "armory beads prime-hook"


def test_prime_hook_injects_only_root_conversations_and_handles_missing_bd(tmp_path):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    fake_bd = fakebin / ("bd.cmd" if sys.platform.startswith("win") else "bd")
    if sys.platform.startswith("win"):
        fake_bd.write_text("@echo CONTEXT FROM PRIME\r\n", encoding="utf-8")
    else:
        fake_bd.write_text("#!/bin/sh\necho 'CONTEXT FROM PRIME'\n", encoding="utf-8")
        fake_bd.chmod(0o755)

    env_with_bd = {**os.environ, "BD_REAL": str(fake_bd)}
    root_res = subprocess.run(
        [sys.executable, str(ARMORY), "beads", "prime-hook"],
        input=json.dumps({"conversationId": "c1", "rootConversationId": "c1"}),
        env=env_with_bd,
        capture_output=True,
        text=True,
    )
    assert root_res.returncode == 0, root_res.stderr
    assert json.loads(root_res.stdout) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "CONTEXT FROM PRIME\n"}}]
    }

    child_res = subprocess.run(
        [sys.executable, str(ARMORY), "beads", "prime-hook"],
        input=json.dumps({"conversationId": "c2", "rootConversationId": "c1"}),
        env=env_with_bd,
        capture_output=True,
        text=True,
    )
    assert child_res.returncode == 0
    assert json.loads(child_res.stdout) == {}

    env_no_bd = {"PATH": str(tmp_path / "empty"), "HOME": str(tmp_path), "BD_REAL": ""}
    missing_res = subprocess.run(
        [sys.executable, str(ARMORY), "beads", "prime-hook"],
        input=json.dumps({"conversationId": "c1"}),
        cwd=tmp_path,
        env=env_no_bd,
        capture_output=True,
        text=True,
    )
    assert missing_res.returncode == 0
    assert json.loads(missing_res.stdout) == {}
