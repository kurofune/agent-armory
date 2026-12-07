"""Tests for bin/bd (the bd wrapper) and bin/bd-adopt.

The wrapper tests copy bin/bd beside a fake bd-adopt and point BD_REAL at a
fake bd, so each test sees which one ran. The bd-adopt tests run the real bd in
a throwaway git repo.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import foundation_check

BIN = Path(__file__).resolve().parent.parent / "bin"


def fake(path: Path, word: str) -> Path:
    path.write_text(f'#!/usr/bin/env bash\necho "{word} $*"\n')
    path.chmod(0o755)
    return path


@pytest.fixture
def wrapper(tmp_path):
    wbin = tmp_path / "wbin"
    wbin.mkdir()
    shutil.copy(BIN / "bd", wbin / "bd")
    fake(wbin / "bd-adopt", "ADOPT")
    rbin = tmp_path / "rbin"
    rbin.mkdir()
    fake(rbin / "bd", "REAL")
    home = tmp_path / "home"
    (home / "Projects/game").mkdir(parents=True)

    def run(*args, cwd=None, env=None):
        e = {"PATH": f"{wbin}:{rbin}:/usr/bin:/bin", "HOME": str(home), **(env or {})}
        out = subprocess.run([str(wbin / "bd"), *args], cwd=cwd or home / "Projects/game",
                             env=e, capture_output=True, text=True)
        return out.stdout.strip()

    run.home = home
    run.tmp = tmp_path
    return run


def test_plain_init_in_a_project_adopts(wrapper):
    assert wrapper("init") == "ADOPT"


@pytest.mark.parametrize("args", [["--prefix", "x"], ["-p", "x"], ["--prefix=x"]])
def test_init_with_a_prefix_adopts(wrapper, args):
    assert wrapper("init", *args) == "ADOPT " + " ".join(args)


def test_init_with_other_flags_passes_through(wrapper):
    assert wrapper("init", "--prefix=x", "--server") == "REAL init --prefix=x --server"


def test_init_outside_projects_passes_through(wrapper):
    outside = wrapper.tmp / "scratch"
    outside.mkdir()
    assert wrapper("init", cwd=outside) == "REAL init"


def test_off_switch_passes_through(wrapper):
    assert wrapper("init", env={"BD_WRAPPER": "off"}) == "REAL init"


def test_other_commands_pass_through(wrapper):
    assert wrapper("list", "--json") == "REAL list --json"


def test_the_real_bd_is_found_on_path_past_the_wrapper(wrapper):
    link = wrapper.tmp / "linkbin"
    link.mkdir()
    (link / "bd").symlink_to(wrapper.tmp / "wbin/bd")
    rbin = wrapper.tmp / "rbin"
    out = subprocess.run([str(link / "bd"), "list"], cwd=wrapper.home, capture_output=True, text=True,
                         env={"PATH": f"{link}:{wrapper.tmp / 'wbin'}:{rbin}:/usr/bin:/bin", "HOME": str(wrapper.home)})
    assert out.stdout.strip() == "REAL list"


REAL_BD = shutil.which("bd", path="/opt/homebrew/bin:/usr/local/bin")
needs_bd = pytest.mark.skipif(REAL_BD is None, reason="no real bd installed")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def adopt(repo, *args):
    env = {**os.environ, "BD_REAL": REAL_BD}
    return subprocess.run([str(BIN / "bd-adopt"), *args], cwd=repo, env=env, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "game"
    r.mkdir()
    git(r, "init", "-q")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "feat: start")
    (r / ".claude").mkdir()
    (r / ".claude/settings.json").write_text(json.dumps({"outputStyle": "x"}))
    (r / ".agents").mkdir()
    (r / ".agents/hooks.json").write_text(json.dumps({"lint": {"PostToolUse": []}}))
    return r


@needs_bd
def test_adopt_sets_up_the_house_way(repo):
    out = adopt(repo, "--prefix", "gm")
    assert out.returncode == 0, out.stderr
    for absent in ("AGENTS.md", "CLAUDE.md", ".cursor"):
        assert not (repo / absent).exists(), absent
    settings = json.loads((repo / ".claude/settings.json").read_text())
    assert settings["outputStyle"] == "x"
    assert settings["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "bd prime --hook-json"
    codex = json.loads((repo / ".codex/hooks.json").read_text())["hooks"]
    assert set(codex) == {"SessionStart", "UserPromptSubmit", "PreCompact", "PostCompact"}
    antigravity = json.loads((repo / ".agents/hooks.json").read_text())
    assert antigravity["lint"] == {"PostToolUse": []}
    assert foundation_check.antigravity_runs_bd_prime(repo)
    config = (repo / ".beads/config.yaml").read_text()
    assert "profile: team-maintainer" in config and "no-git-ops: false" in config
    log = git(repo, "log", "--format=%s").splitlines()
    assert len(log) == 2 and log[1] == "feat: start"
    assert log[0].startswith("chore(beads): adopt beads") and "(gm-" in log[0]
    assert git(repo, "status", "--porcelain", "--", ".beads/config.yaml", ".claude", ".codex", ".agents") == ""


def antigravity_hook(repo, event, path):
    command = json.loads((repo / ".agents/hooks.json").read_text())["beads-prime"]["SessionStart"][0]["command"]
    out = subprocess.run(["sh", "-c", command], cwd=repo / ".agents", input=json.dumps(event), text=True,
                         capture_output=True, env={"PATH": path, "HOME": str(repo / "nohome")})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_bd
def test_the_antigravity_hook_injects_bd_prime_into_a_root_conversation_only(repo, tmp_path):
    assert adopt(repo, "--prefix", "gm").returncode == 0
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    fake(fakebin / "bd", "CONTEXT FROM")
    (fakebin / "python3").symlink_to(shutil.which("python3"))
    path = f"{fakebin}:/usr/bin:/bin"
    injected = {"injectSteps": [{"systemMessage": {"systemMessage": "CONTEXT FROM prime\n"}}]}

    assert antigravity_hook(repo, {"conversationId": "a", "rootConversationId": "a"}, path) == injected
    assert antigravity_hook(repo, {"conversationId": "a"}, path) == injected
    assert antigravity_hook(repo, {"conversationId": "b", "rootConversationId": "a"}, path) == {}


@needs_bd
def test_adopt_keeps_a_hand_written_antigravity_bd_prime_hook(repo):
    (repo / ".agents/hooks.json").write_text(json.dumps({"mine": {"SessionStart": [{"command": "bd prime | wrap"}]}}))
    assert adopt(repo, "--prefix", "gm").returncode == 0
    assert list(json.loads((repo / ".agents/hooks.json").read_text())) == ["mine"]


@needs_bd
def test_adopt_refreshes_its_own_hook_and_adds_one_beside_a_disabled_hand_written_hook(repo):
    (repo / ".agents/hooks.json").write_text(json.dumps({
        "mine": {"enabled": False, "SessionStart": [{"command": "bd prime | wrap"}]},
        "beads-prime": {"SessionStart": [{"command": "old"}], "Stop": [{"command": "./notify.sh"}]},
    }))
    assert adopt(repo, "--prefix", "gm").returncode == 0
    hooks = json.loads((repo / ".agents/hooks.json").read_text())
    assert hooks["beads-prime"]["Stop"] == [{"command": "./notify.sh"}]
    assert foundation_check.antigravity_runs_bd_prime(repo)


@needs_bd
def test_a_second_adopt_changes_nothing(repo):
    assert adopt(repo, "--prefix", "gm").returncode == 0
    before = git(repo, "rev-parse", "HEAD")
    out = adopt(repo)
    assert out.returncode == 0, out.stderr
    assert "nothing to commit" in out.stdout
    assert git(repo, "rev-parse", "HEAD") == before


def test_adopt_outside_a_git_repo_refuses(tmp_path):
    out = adopt(tmp_path) if REAL_BD else subprocess.run([str(BIN / "bd-adopt")], cwd=tmp_path, capture_output=True, text=True)
    assert out.returncode != 0
    assert "not in a git repo" in out.stderr


def test_adopt_refuses_when_unrelated_changes_are_staged(repo):
    (repo / "work.txt").write_text("in progress\n")
    git(repo, "add", "work.txt")
    before = git(repo, "rev-parse", "HEAD")
    out = adopt(repo, "--prefix", "gm") if REAL_BD else subprocess.run([str(BIN / "bd-adopt"), "--prefix", "gm"], cwd=repo, capture_output=True, text=True)
    assert out.returncode != 0
    assert "staged git changes" in out.stderr
    assert git(repo, "rev-parse", "HEAD") == before
    assert not (repo / ".beads").exists()


@needs_bd
def test_adopt_takes_the_jsonl_export_out_of_git(repo):
    assert adopt(repo, "--prefix", "gm").returncode == 0
    subprocess.run([REAL_BD, "config", "set", "export.auto", "true"], cwd=repo, check=True, capture_output=True)
    (repo / ".beads/issues.jsonl").write_text("{}\n")
    git(repo, "add", "-f", ".beads/issues.jsonl", ".beads/config.yaml")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--no-verify", "-m", "chore: export")
    out = adopt(repo)
    assert out.returncode == 0, out.stderr
    assert git(repo, "ls-files", ".beads/issues.jsonl") == ""
    assert subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", ".beads/issues.jsonl"]).returncode == 0
    get = subprocess.run([REAL_BD, "config", "get", "export.auto"], cwd=repo, capture_output=True, text=True)
    assert get.stdout.strip() == "false"
    assert git(repo, "status", "--porcelain", "--", ".beads/config.yaml", ".beads/.gitignore") == ""
