"""Tests for foundation_check.

Each test builds a fake $HOME with git repos in tmp_path.
"""

import json
import subprocess

import foundation_check as fc

CLAUDE_HOOK = {"hooks": {"SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "bd prime --hook-json"}]}]}}
CODEX_HOOK = {"hooks": {"SessionStart": [{"matcher": "startup|resume|clear", "hooks": [
    {"type": "command", "command": "bd codex-hook SessionStart", "statusMessage": "Loading Beads context"}]}]}}
ANTIGRAVITY_HOOK = {"beads-prime": {"SessionStart": [{"type": "command", "command": "bd prime | wrap"}]}}
PROFILE = 'agent:\n    profile: team-maintainer\nno-git-ops: false\n'


def git_repo(path, remote=True):
    path.mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)
    run("init", "-q")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")
    if remote:
        run("remote", "add", "origin", "https://example.com/x.git")
    return path


def good_repo(home, name="repo"):
    repo = git_repo(home / "Projects" / name)
    (repo / ".beads").mkdir()
    (repo / ".beads/config.yaml").write_text(PROFILE)
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.json").write_text(json.dumps(CLAUDE_HOOK))
    (repo / ".codex").mkdir()
    (repo / ".codex/hooks.json").write_text(json.dumps(CODEX_HOOK))
    (repo / ".agents").mkdir()
    (repo / ".agents/hooks.json").write_text(json.dumps(ANTIGRAVITY_HOOK))
    return repo


def trusted(repo):
    group = CODEX_HOOK["hooks"]["SessionStart"][0]
    key = f"{repo / '.codex/hooks.json'}:session_start:0:0"
    return {key: {"trusted_hash": fc.codex_hook_hash("session_start", group, group["hooks"][0])}}


def has_remote(_repo):
    return True


def test_a_complete_repo_has_no_gaps(tmp_path):
    repo = good_repo(tmp_path)
    assert fc.check(repo, tmp_path, trusted(repo), has_remote) == []


def test_hash_matches_a_real_codex_trust_entry():
    group = {"matcher": "startup|resume|clear", "hooks": [
        {"command": "bd codex-hook SessionStart", "statusMessage": "Loading Beads context", "type": "command"}]}
    assert fc.codex_hook_hash("session_start", group, group["hooks"][0]) == \
        "sha256:392a61a090ba7d6aab6ab0fb0f82f3df3d6a380ee81f60f00af3bd42025d51a9"


def test_untrusted_codex_hook_is_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    gaps = fc.check(repo, tmp_path, {}, has_remote)
    assert any(g.startswith("codex: untrusted SessionStart[0]") for g in gaps)


def test_trust_for_an_edited_hook_is_stale(tmp_path):
    repo = good_repo(tmp_path)
    state = trusted(repo)
    edited = json.loads(json.dumps(CODEX_HOOK))
    edited["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "bd prime --hook-json"
    (repo / ".codex/hooks.json").write_text(json.dumps(edited))
    assert any(g.startswith("codex: untrusted") for g in fc.check(repo, tmp_path, state, has_remote))


def test_trust_recorded_at_an_old_path_does_not_count(tmp_path):
    repo = good_repo(tmp_path)
    state = {k.replace(str(repo), str(tmp_path / "Old" / "repo")): v for k, v in trusted(repo).items()}
    assert any(g.startswith("codex: untrusted") for g in fc.check(repo, tmp_path, state, has_remote))


def test_missing_beads_is_a_gap(tmp_path):
    repo = git_repo(tmp_path / "Projects/repo")
    assert fc.check(repo, tmp_path, {}, has_remote) == ["beads: no .beads/"]


def test_wrong_profile_is_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    (repo / ".beads/config.yaml").write_text("dolt:\n    auto-commit: on\n")
    assert "profile: agent.profile=None no-git-ops=None" in fc.check(repo, tmp_path, trusted(repo), has_remote)


def test_missing_claude_hook_is_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    (repo / ".claude/settings.json").write_text("{}")
    assert "claude: no `bd prime` SessionStart hook" in fc.check(repo, tmp_path, trusted(repo), has_remote)


def test_missing_or_disabled_antigravity_hook_is_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    gap = "antigravity: no `bd prime` SessionStart hook in .agents/hooks.json (fix: `armory beads team` here)"
    disabled = {"beads-prime": {**ANTIGRAVITY_HOOK["beads-prime"], "enabled": False}}
    for hooks in ({}, {"lint": {"PostToolUse": [{"matcher": "", "hooks": [{"command": "bd prime"}]}]}}, disabled):
        (repo / ".agents/hooks.json").write_text(json.dumps(hooks))
        assert gap in fc.check(repo, tmp_path, trusted(repo), has_remote), hooks
    (repo / ".agents/hooks.json").unlink()
    assert gap in fc.check(repo, tmp_path, trusted(repo), has_remote)


def test_no_remotes_are_gaps(tmp_path):
    repo = good_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "remote", "remove", "origin"], check=True)
    gaps = fc.check(repo, tmp_path, trusted(repo), lambda _r: False)
    assert "remote: no git remote" in gaps and "remote: no Dolt remote" in gaps


def test_claude_memory_files_are_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    mem = fc.memory_dir(tmp_path, repo)
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- x")
    assert any(g.startswith("memory: 1 Claude memory files") for g in fc.check(repo, tmp_path, trusted(repo), has_remote))


def test_memory_dir_slug_matches_claude_code():
    assert fc.memory_dir(fc.Path("/h"), fc.Path("/Users/n/.agents")).parent.name == "-Users-n--agents"


def test_unscoped_rules_are_a_gap_and_scoped_pass(tmp_path):
    repo = good_repo(tmp_path)
    (repo / ".claude/rules").mkdir()
    (repo / ".claude/rules/go.md").write_text("---\npaths:\n  - \"**/*.go\"\n---\nUse gopls.\n")
    (repo / ".claude/rules/beads.md").write_text("# Beads\nClaim first.\n")
    assert "rules: not path-scoped: beads.md" in fc.check(repo, tmp_path, trusted(repo), has_remote)


def test_find_repos_skips_archives_worktrees_and_nested_clones(tmp_path):
    keep = git_repo(tmp_path / "Projects/Group/game")
    git_repo(tmp_path / "Projects/_Archive/old")
    shop = git_repo(tmp_path / "Projects/shop")
    git_repo(shop / "clone")
    wt = tmp_path / "Projects/Group/game-wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    assert sorted(fc.find_repos(tmp_path)) == sorted([shop, keep])


def test_plain_init_leftovers_are_gaps(tmp_path):
    repo = good_repo(tmp_path)
    (repo / "CLAUDE.md").write_text("# Project Instructions\n<!-- BEGIN BEADS INTEGRATION -->\n")
    (repo / "AGENTS.md").write_text("# Rules\n<!-- BEGIN BEADS INTEGRATION v:1 -->\nbd ready\n<!-- END BEADS INTEGRATION -->\n")
    (repo / ".cursor/rules").mkdir(parents=True)
    (repo / ".cursor/rules/beads.mdc").write_text("x")
    gaps = fc.check(repo, tmp_path, trusted(repo), has_remote)
    assert "claude-md: CLAUDE.md is more than `@AGENTS.md`" in gaps
    assert any(g.startswith("agents-md:") for g in gaps)
    assert "cursor: bd-generated Cursor files: beads.mdc" in gaps


def test_house_claude_and_agents_md_pass(tmp_path):
    repo = good_repo(tmp_path)
    (repo / "CLAUDE.md").write_text("@AGENTS.md\n")
    (repo / "AGENTS.md").write_text("# Rules\n- Beads: prefix `x`.\n")
    assert fc.check(repo, tmp_path, trusted(repo), has_remote) == []


def test_tracked_beads_jsonl_is_a_gap(tmp_path):
    repo = good_repo(tmp_path)
    (repo / ".beads/issues.jsonl").write_text("{}\n")
    subprocess.run(["git", "-C", str(repo), "add", ".beads/issues.jsonl"], check=True)
    assert any(g.startswith("export: .beads/issues.jsonl is tracked") for g in fc.check(repo, tmp_path, trusted(repo), has_remote))


def test_beads_auto_export_on_is_a_gap_in_either_yaml_shape(tmp_path):
    repo = good_repo(tmp_path)
    for on in ("export:\n    auto: true\n", 'export.auto: "true"\n'):
        (repo / ".beads/config.yaml").write_text(PROFILE + on)
        assert any(g.startswith("export: export.auto is on") for g in fc.check(repo, tmp_path, trusted(repo), has_remote)), on


def test_beads_auto_export_off_passes(tmp_path):
    repo = good_repo(tmp_path)
    (repo / ".beads/config.yaml").write_text(PROFILE + "export:\n    auto: false\n\nbackup:\n    auto: true\n")
    (repo / ".beads/issues.jsonl").write_text("{}\n")
    assert fc.check(repo, tmp_path, trusted(repo), has_remote) == []


def test_store_reports_an_unmanaged_harness_file(tmp_path):
    store = good_repo(tmp_path)
    store = store.rename(tmp_path / ".agents")
    (tmp_path / ".claude/hooks").mkdir(parents=True)
    (tmp_path / ".claude/hooks/stray.py").write_text("x\n")
    gaps = fc.check(store, tmp_path, trusted(store), has_remote, managed=set)
    assert "unmanaged: ~/.claude/hooks/stray.py (move it into the store and run `armory apply`, or list its owner)" in gaps


def test_other_repos_skip_the_store_audit(tmp_path):
    repo = good_repo(tmp_path)
    (tmp_path / ".claude/hooks").mkdir(parents=True)
    (tmp_path / ".claude/hooks/stray.py").write_text("x\n")
    assert not any(g.startswith("unmanaged:") for g in fc.check(repo, tmp_path, trusted(repo), has_remote, managed=set))


def test_store_passes_when_bd_prime_prints_the_store_template(tmp_path):
    store = good_repo(tmp_path).rename(tmp_path / ".agents")
    (store / "harness/beads").mkdir(parents=True)
    (store / "harness/beads/PRIME.md").write_text("# Beads\n")
    assert fc.check(store, tmp_path, trusted(store), has_remote, managed=set, prime_text=lambda _s: "# Beads\n") == []


def test_store_reports_bd_prime_printing_other_text(tmp_path):
    store = good_repo(tmp_path).rename(tmp_path / ".agents")
    (store / "harness/beads").mkdir(parents=True)
    (store / "harness/beads/PRIME.md").write_text("# Beads\n")
    gaps = fc.check(store, tmp_path, trusted(store), has_remote, managed=set, prime_text=lambda _s: "# Default\n")
    assert gaps == ["prime: `bd prime` does not print harness/beads/PRIME.md (fix: `armory apply`)"]


def test_store_reports_a_missing_prime_template(tmp_path):
    store = good_repo(tmp_path).rename(tmp_path / ".agents")
    gaps = fc.check(store, tmp_path, trusted(store), has_remote, managed=set)
    assert gaps == ["prime: no harness/beads/PRIME.md in the store"]
