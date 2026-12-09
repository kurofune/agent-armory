"""`bin/armory` manages updates, bundles, chezmoi apply/diff, and the test suite."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
TOOL = STORE / "bin" / "armory"


# --------------------------------------------------------------------- update

@pytest.fixture
def update_world(tmp_path):
    store = tmp_path / "store"
    (store / "scripts").mkdir(parents=True)
    log = tmp_path / "calls.log"
    for script in ("update-skills", "upstream_paths"):
        (store / "scripts" / f"{script}.py").write_text(
            f"import sys\nopen({str(log)!r}, 'a').write('{script}\\n')\n"
        )
    for name in ("gamedev", "art", "house"):
        (store / "bundles" / name / ".agents" / "skills").mkdir(parents=True)
    for name in ("gamedev", "art"):
        (store / "bundles" / name / "skills-lock.json").write_text('{"version": 1, "skills": {}}\n')
    (store / "bundles" / "fal").mkdir()
    (store / "bundles" / "fal" / "mcp.toml").write_text('[fal-ai]\nurl = "https://mcp.fal.ai/mcp"\n')
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for cmd in ("npx", "brew", "npm"):
        stub = bindir / cmd
        stub.write_text(
            "#!/bin/sh\n"
            f'echo "{cmd} $* @ $(pwd)" >> {log}\n'
            f'[ "$FAIL" = "{cmd}" ] && exit 1\n'
            "exit 0\n"
        )
        stub.chmod(0o755)
    return {"store": store, "log": log, "bin": bindir, "tmp": tmp_path}


def run_update(world, *args, **env):
    full = {
        **os.environ,
        "AGENTS_STORE": str(world["store"]),
        "PATH": f"{world['bin']}:{os.environ['PATH']}",
        **env,
    }
    return subprocess.run(["python3", str(TOOL), "update", *args], env=full, capture_output=True, text=True)


def calls(world):
    return world["log"].read_text().splitlines()


def test_updates_global_skills_then_every_locked_bundle_then_checks_upstream_paths(update_world):
    result = run_update(update_world)
    assert result.returncode == 0, result.stderr
    log = calls(update_world)
    assert log[0] == "update-skills"
    bundles = [line for line in log if line.startswith("npx")]
    assert [line.rsplit("/", 1)[-1] for line in bundles] == ["art", "gamedev"]
    assert all(" update -p -y " in line for line in bundles)
    assert log[3] == "upstream_paths"
    assert len(log) == 4


def test_update_with_system_flag_also_runs_brew_and_npm(update_world):
    result = run_update(update_world, "--system")
    assert result.returncode == 0, result.stderr
    log = calls(update_world)
    assert [line.split(" @ ")[0] for line in log[4:]] == ["brew update", "brew upgrade", "npm update -g"]


def test_a_failed_update_step_still_runs_the_rest(update_world):
    result = run_update(update_world, "--system", FAIL="brew")
    assert result.returncode != 0
    assert "brew" in result.stdout + result.stderr
    assert any(line.startswith("npm update -g") for line in calls(update_world))


# --------------------------------------------------------------------- bundle

@pytest.fixture
def bundle_store(tmp_path):
    root = tmp_path / "store"
    bundle = root / "bundles" / "gamedev"
    for skill in ("music", "tripo"):
        (bundle / ".agents" / "skills" / skill).mkdir(parents=True)
        (bundle / ".agents" / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\n---\n")
    (bundle / "mcp.toml").write_text(
        '[fal-ai]\nurl = "https://mcp.fal.ai/mcp"\nbearer_token_env_var = "FAL_KEY"\n'
    )
    return root


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "game"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def run_bundle(store, cwd, *args, verb="bundle"):
    env = {**os.environ, "AGENTS_STORE": str(store)}
    return subprocess.run(
        ["python3", str(TOOL), verb, *args], cwd=cwd, env=env, capture_output=True, text=True
    )


def bundle_skill(store, skill):
    return store / "bundles" / "gamedev" / ".agents" / "skills" / skill


def test_links_every_bundle_skill_for_codex_and_claude(bundle_store, repo):
    result = run_bundle(bundle_store, repo, "gamedev")
    assert result.returncode == 0, result.stderr
    for harness_dir in (".agents/skills", ".claude/skills"):
        for skill in ("music", "tripo"):
            link = repo / harness_dir / skill
            assert link.is_symlink()
            assert Path(os.readlink(link)) == bundle_skill(bundle_store, skill)


def test_runs_bundle_from_a_subdirectory_against_the_repo_root(bundle_store, repo):
    sub = repo / "client" / "src"
    sub.mkdir(parents=True)
    assert run_bundle(bundle_store, sub, "gamedev").returncode == 0
    assert (repo / ".claude" / "skills" / "music").is_symlink()
    assert not (sub / ".claude").exists()


def test_second_bundle_run_changes_nothing(bundle_store, repo):
    run_bundle(bundle_store, repo, "gamedev")
    before = {p: p.read_bytes() if p.is_file() and not p.is_symlink() else os.readlink(p) if p.is_symlink() else None
              for p in repo.rglob("*") if ".git" not in p.parts}
    run_bundle(bundle_store, repo, "gamedev")
    after = {p: p.read_bytes() if p.is_file() and not p.is_symlink() else os.readlink(p) if p.is_symlink() else None
             for p in repo.rglob("*") if ".git" not in p.parts}
    assert before == after


def test_leaves_a_repo_owned_skill_directory_alone(bundle_store, repo):
    own = repo / ".agents" / "skills" / "music"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("mine")
    result = run_bundle(bundle_store, repo, "gamedev")
    assert result.returncode == 0
    assert not own.is_symlink()
    assert (own / "SKILL.md").read_text() == "mine"
    assert "music" in result.stdout


def test_prunes_links_to_a_skill_that_left_the_bundle(bundle_store, repo):
    run_bundle(bundle_store, repo, "gamedev")
    shutil.rmtree(bundle_skill(bundle_store, "tripo"))
    run_bundle(bundle_store, repo, "gamedev")
    assert not os.path.lexists(repo / ".claude" / "skills" / "tripo")
    assert not os.path.lexists(repo / ".agents" / "skills" / "tripo")
    assert (repo / ".claude" / "skills" / "music").is_symlink()


def test_adds_mcp_servers_for_claude_and_keeps_existing_ones(bundle_store, repo):
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"type": "stdio", "command": "x"}}}))
    run_bundle(bundle_store, repo, "gamedev")
    servers = json.loads((repo / ".mcp.json").read_text())["mcpServers"]
    assert servers["other"] == {"type": "stdio", "command": "x"}
    assert servers["fal-ai"] == {
        "type": "http",
        "url": "https://mcp.fal.ai/mcp",
        "headers": {"Authorization": "Bearer ${FAL_KEY}"},
    }


def test_approves_the_bundle_servers_in_claude_project_settings(bundle_store, repo):
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"x": []}}))
    run_bundle(bundle_store, repo, "gamedev")
    settings = json.loads((repo / ".claude" / "settings.json").read_text())
    assert settings["hooks"] == {"x": []}
    assert settings["enabledMcpjsonServers"] == ["fal-ai"]


def test_adds_mcp_servers_for_codex_and_keeps_existing_config(bundle_store, repo):
    (repo / ".codex").mkdir()
    (repo / ".codex" / "config.toml").write_text("[features]\nhooks = true\n")
    run_bundle(bundle_store, repo, "gamedev")
    config = tomllib.loads((repo / ".codex" / "config.toml").read_text())
    assert config["features"] == {"hooks": True}
    assert config["mcp_servers"]["fal-ai"] == {
        "url": "https://mcp.fal.ai/mcp",
        "bearer_token_env_var": "FAL_KEY",
    }


def test_a_bundle_with_only_mcp_servers_wires_them_and_links_no_skills(bundle_store, repo):
    fal = bundle_store / "bundles" / "fal"
    fal.mkdir()
    (fal / "mcp.toml").write_text('[fal-ai]\nurl = "https://mcp.fal.ai/mcp"\nbearer_token_env_var = "FAL_KEY"\n')
    result = run_bundle(bundle_store, repo, "fal")
    assert result.returncode == 0, result.stderr
    assert "fal-ai" in json.loads((repo / ".mcp.json").read_text())["mcpServers"]
    assert not (repo / ".agents").exists()
    assert "fal, gamedev" in run_bundle(bundle_store, repo).stdout


def test_unbundle_takes_out_the_bundle_links_and_servers_and_nothing_else(bundle_store, repo):
    own = repo / ".agents" / "skills" / "mine"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("mine")
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"type": "stdio", "command": "x"}}}))
    (repo / ".codex").mkdir()
    (repo / ".codex" / "config.toml").write_text(
        '[features]\nhooks = true\n\n[mcp_servers."fal-ai".env]\nA = "b"\n\n[mcp_servers.other]\nurl = "https://x"\n'
    )
    run_bundle(bundle_store, repo, "gamedev")

    result = run_bundle(bundle_store, repo, "gamedev", verb="unbundle")

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (repo / ".agents" / "skills").iterdir()) == ["mine"]
    assert list((repo / ".claude" / "skills").iterdir()) == []
    assert json.loads((repo / ".mcp.json").read_text())["mcpServers"] == {"other": {"type": "stdio", "command": "x"}}
    assert json.loads((repo / ".claude" / "settings.json").read_text())["enabledMcpjsonServers"] == []
    config = tomllib.loads((repo / ".codex" / "config.toml").read_text())
    assert config == {"features": {"hooks": True}, "mcp_servers": {"other": {"url": "https://x"}}}


def test_unbundle_in_a_repo_that_never_had_the_bundle_writes_nothing(bundle_store, repo):
    result = run_bundle(bundle_store, repo, "gamedev", verb="unbundle")
    assert result.returncode == 0, result.stderr
    assert [p.name for p in repo.iterdir()] == [".git"]


def test_unknown_bundle_fails_and_names_the_bundles_that_exist(bundle_store, repo):
    result = run_bundle(bundle_store, repo, "nope")
    assert result.returncode != 0
    assert "gamedev" in result.stderr
    assert not (repo / ".claude").exists()


def test_refuses_bundle_outside_a_git_repo(bundle_store, tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir()
    result = run_bundle(bundle_store, loose, "gamedev")
    assert result.returncode != 0
    assert "git init" in result.stderr


# ----------------------------------------------------------- apply/diff/test

def test_test_delegates_to_uv(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    stub = bindir / "uv"
    stub.write_text(f'#!/bin/sh\necho "uv $* @ $(pwd)" >> {log}\nexit 0\n')
    stub.chmod(0o755)
    env = {**os.environ, "AGENTS_STORE": str(store), "PATH": f"{bindir}:{os.environ['PATH']}"}

    r = subprocess.run(["python3", str(TOOL), "test", "-k", "smoke"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

    lines = log.read_text().splitlines()
    assert lines == [f"uv run --no-project --with pytest python -m pytest scripts/ skills/ -q -k smoke @ {store}"]


def test_help_and_unknown_command():
    help_res = subprocess.run(["python3", str(TOOL), "--help"], capture_output=True, text=True)
    assert help_res.returncode == 0
    assert "armory update" in help_res.stdout

    bad_res = subprocess.run(["python3", str(TOOL), "nope"], capture_output=True, text=True)
    assert bad_res.returncode == 1
    assert "unknown command" in bad_res.stderr


def test_secrets_gui_enable_status_disable(tmp_path):
    store = tmp_path / "store"
    tmpl = store / "personal" / "secrets" / "com.agents.secrets-env.plist.tmpl"
    tmpl.parent.mkdir(parents=True)
    tmpl.write_text("<string>{{ homeDir }}/.agents/personal/secrets/setenv-gui.sh</string>\n")
    (store / "personal" / "manifest.toml").write_text(
        '[actions]\nsecrets_gui_plist = "secrets/com.agents.secrets-env.plist.tmpl"\n'
    )
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "ARMORY_HOME": str(home),
        "AGENTS_STORE": str(store),
        "ARMORY_ALLOW_NON_DARWIN": "1",
        "ARMORY_SKIP_LAUNCHCTL": "1",
    }

    st0 = subprocess.run(["python3", str(TOOL), "secrets-gui", "status"], env=env, capture_output=True, text=True)
    assert st0.returncode == 0 and "disabled" in st0.stdout

    en = subprocess.run(["python3", str(TOOL), "secrets-gui", "enable"], env=env, capture_output=True, text=True)
    assert en.returncode == 0, en.stderr
    plist = home / "Library" / "LaunchAgents" / "com.agents.secrets-env.plist"
    assert plist.is_file()
    assert f"{home}/.agents/personal/secrets/setenv-gui.sh" in plist.read_text()

    st1 = subprocess.run(["python3", str(TOOL), "secrets-gui", "status"], env=env, capture_output=True, text=True)
    assert st1.returncode == 0 and "enabled" in st1.stdout

    dis = subprocess.run(["python3", str(TOOL), "secrets-gui", "disable"], env=env, capture_output=True, text=True)
    assert dis.returncode == 0 and not plist.exists()
