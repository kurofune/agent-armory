"""Tests for update-skills.py.

The planning, merge-base, merge-outcome and postflight logic is pure: it takes
classifications, git output and exit codes as data, so none of these tests
touch the network, git, npx, or the real skill store.
"""

import importlib.util
from pathlib import Path

import pytest

import skill_freshness as sf

_SPEC = importlib.util.spec_from_file_location(
    "update_skills", Path(__file__).resolve().parent / "update-skills.py")
us = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(us)


def state(name, verdict, forked=()):
    return sf.SkillState(name=name, repo="o/r", prefix=f"skills/{name}",
                         verdict=verdict, forked=list(forked),
                         vs_head=sf.Comparison())


# -------------------------------------------------------------- cli_command

def test_cli_command_names_every_skill_and_runs_global():
    cmd = us.cli_command(["grilling", "triage"])
    assert cmd[:2] == ["npx", "-y"]
    assert cmd[2] == us.SKILLS_CLI
    assert cmd[3:] == ["update", "-g", "grilling", "triage"]


def test_cli_command_refuses_an_empty_name_list():
    # `update -g` with no names updates everything, forks included.
    with pytest.raises(ValueError):
        us.cli_command([])


# --------------------------------------------------------------------- plan

def test_plan_updates_only_stale_and_forked_and_stale_skills():
    p = us.make_plan([state("a", "stale"), state("b", "in_sync"),
                      state("c", "forked"), state("d", "forked_and_stale",
                                                  ["SKILL.md"])])
    assert p.update == ["a", "d"]


def test_plan_records_forked_files_of_skills_it_will_update():
    p = us.make_plan([state("d", "forked_and_stale", ["SKILL.md", "x.md"])])
    assert p.forks == {"d": ["SKILL.md", "x.md"]}


def test_plan_never_updates_a_path_gone_skill_and_flags_it_for_a_decision():
    p = us.make_plan([state("gone", "path_gone", ["SKILL.md"])])
    assert p.update == []
    assert p.decisions == ["gone"]
    assert p.forks == {}


def test_plan_leaves_in_sync_and_plain_forks_alone():
    p = us.make_plan([state("a", "in_sync"), state("b", "forked", ["SKILL.md"])])
    assert (p.update, p.forks, p.decisions) == ([], {}, [])


# --------------------------------------------------------------- base_blob

def test_the_merge_base_is_the_file_in_the_locked_upstream_tree():
    assert us.base_blob({"SKILL.md": "locked", "x.md": "y"}, "SKILL.md") == (
        "locked")


def test_a_file_the_locked_tree_lacks_has_no_merge_base():
    assert us.base_blob({"SKILL.md": "locked"}, "ours-only.md") is None


# --------------------------------------------------------------- resolve_fork

def test_clean_merge_reports_the_fork_reapplied():
    r = us.resolve_fork("h", "SKILL.md", base_found=True,
                        upstream_present=True, merge_rc=0)
    assert r.status == "reapplied"
    assert r.path == "skills/h/SKILL.md"
    assert not r.needs_operator


def test_a_conflicted_merge_needs_the_operator():
    r = us.resolve_fork("h", "SKILL.md", base_found=True,
                        upstream_present=True, merge_rc=2)
    assert r.status == "conflict"
    assert r.needs_operator


def test_a_merge_file_error_needs_the_operator():
    r = us.resolve_fork("h", "SKILL.md", base_found=True,
                        upstream_present=True, merge_rc=255)
    assert r.status == "error"
    assert r.needs_operator


def test_no_base_keeps_upstream_and_saves_ours_beside_it():
    r = us.resolve_fork("h", "SKILL.md", base_found=False,
                        upstream_present=True, merge_rc=None)
    assert r.status == "ours_saved"
    assert r.saved == "skills/h/SKILL.md.ours"
    assert r.needs_operator


def test_a_file_upstream_does_not_have_is_kept_as_ours():
    # A local-only file has nothing to merge with; dropping it would lose it.
    r = us.resolve_fork("h", "notes.md", base_found=False,
                        upstream_present=False, merge_rc=None)
    assert r.status == "kept_ours"
    assert not r.needs_operator


# ------------------------------------------------------------ porcelain parse

def test_parse_porcelain_reads_nul_separated_entries_with_their_status():
    out = "?? skills/a/new.md\0 M .skill-lock.json\0"
    assert us.parse_porcelain(out) == {"skills/a/new.md": "??",
                                       ".skill-lock.json": " M"}


def test_parse_porcelain_of_a_clean_tree_is_empty():
    assert us.parse_porcelain("") == {}


# -------------------------------------------------------------- new_untracked

def test_only_untracked_paths_are_new():
    after = {"skills/a/SKILL.md": " M", "skills/a/refs/new.md": "??",
             "skills/b/gone.md": " D"}
    assert us.new_untracked({}, after) == ["skills/a/refs/new.md"]


def test_an_untracked_path_that_was_already_there_is_not_new():
    assert us.new_untracked({"plugin/x": "??"}, {"plugin/x": "??"}) == []


# ------------------------------------------------------------ nested_install

def test_new_paths_outside_skills_are_a_nested_install():
    before = {"plugin/x.toml": "??"}
    after = {"plugin/x.toml": "??", "skills-lock.json": "??",
             ".claude/skills/a/SKILL.md": "??", "skills/a/SKILL.md": " M",
             ".skill-lock.json": " M"}
    assert us.nested_install(before, after) == [".claude/skills/a/SKILL.md",
                                                "skills-lock.json"]


def test_preexisting_untracked_paths_are_not_a_nested_install():
    assert us.nested_install({"plugin/x": "??"}, {"plugin/x": "??"}) == []


# --------------------------------------------------------------- violations

def test_touched_skills_names_each_skill_dir_with_a_change():
    paths = {"skills/a/SKILL.md", "skills/a/refs/x.md", "skills/b/SKILL.md",
             ".skill-lock.json"}
    assert us.touched_skills(paths) == {"a", "b"}


def test_a_protected_skill_that_changed_is_a_violation():
    v = us.violations(touched={"handoff"}, update=["grilling"],
                      protected={"handoff": "local original"})
    assert v == {"handoff": "local original"}


def test_an_unlisted_skill_that_changed_is_a_violation():
    v = us.violations(touched={"grilling", "teach"}, update=["grilling"],
                      protected={})
    assert v == {"teach": "not in the update list"}


def test_updated_skills_may_change():
    assert us.violations(touched={"grilling"}, update=["grilling"],
                         protected={}) == {}


# ---------------------------------------------------------------- lock_drift

def test_lock_drift_ignores_entries_of_updated_skills():
    before = {"a": {"h": 1}, "b": {"h": 1}}
    after = {"a": {"h": 2}, "b": {"h": 1}}
    assert us.lock_drift(before, after, update=["a"]) == []


def test_lock_drift_names_changed_added_and_removed_other_entries():
    before = {"a": {"h": 1}, "b": {"h": 1}, "c": {"h": 1}}
    after = {"a": {"h": 1}, "b": {"h": 2}, "new": {"h": 1}}
    assert us.lock_drift(before, after, update=["a"]) == ["b", "c", "new"]


# ------------------------------------------------------- unexpected_verdicts

def test_in_sync_and_forked_are_the_expected_results_of_an_update():
    states = [state("a", "in_sync"), state("b", "forked"),
              state("c", "stale"), state("d", "path_gone")]
    assert us.unexpected_verdicts(states) == {"c": "stale", "d": "path_gone"}


# --------------------------------------------------------------- final_exit

def test_final_exit_is_zero_when_nothing_needs_the_operator():
    assert us.final_exit(problems=[]) == 0


def test_final_exit_is_one_when_anything_needs_the_operator():
    assert us.final_exit(problems=["conflict in skills/h/SKILL.md"]) == 1
