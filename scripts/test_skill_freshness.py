"""Tests for skill_freshness.

The comparison core is pure: it takes blob-sha maps and returns a verdict, so
none of these tests touch the network, git, or the real skill store.
"""

import pytest

import skill_freshness as sf


# ------------------------------------------------------------- upstream_dir

def test_upstream_dir_strips_the_skill_md_filename():
    assert sf.upstream_dir("skills/productivity/grilling/SKILL.md") == (
        "skills/productivity/grilling"
    )


def test_upstream_dir_of_a_repo_root_skill_is_empty():
    # ogulcancelik/herdr was installed from a SKILL.md at the repo root.
    assert sf.upstream_dir("SKILL.md") == ""


# ------------------------------------------------------------------ subtree

def test_subtree_returns_paths_relative_to_the_prefix():
    tree = {
        "skills/a/SKILL.md": "aaa",
        "skills/a/refs/one.md": "bbb",
        "skills/b/SKILL.md": "ccc",
    }
    assert sf.subtree(tree, "skills/a") == {"SKILL.md": "aaa", "refs/one.md": "bbb"}


def test_subtree_with_an_empty_prefix_is_the_whole_tree():
    tree = {"SKILL.md": "aaa", "README.md": "bbb"}
    assert sf.subtree(tree, "") == tree


def test_subtree_does_not_match_a_sibling_with_a_shared_name_prefix():
    # "skills/grill" must not swallow "skills/grilling".
    tree = {"skills/grill/SKILL.md": "aaa", "skills/grilling/SKILL.md": "bbb"}
    assert sf.subtree(tree, "skills/grill") == {"SKILL.md": "aaa"}


def test_subtree_of_a_missing_prefix_is_empty():
    assert sf.subtree({"skills/a/SKILL.md": "aaa"}, "skills/gone") == {}


# ------------------------------------------------------------------ compare

def test_compare_identical_maps_reports_no_difference():
    r = sf.compare({"SKILL.md": "aaa"}, {"SKILL.md": "aaa"})
    assert not r.differs
    assert (r.changed, r.added, r.removed) == ([], [], [])


def test_compare_reports_a_changed_blob():
    r = sf.compare({"SKILL.md": "aaa"}, {"SKILL.md": "zzz"})
    assert r.differs
    assert r.changed == ["SKILL.md"]


def test_compare_reports_a_file_only_upstream_has_as_added():
    r = sf.compare({"SKILL.md": "aaa", "new.md": "bbb"}, {"SKILL.md": "aaa"})
    assert r.added == ["new.md"]
    assert r.removed == []


def test_compare_reports_a_file_only_the_store_has_as_removed():
    r = sf.compare({"SKILL.md": "aaa"}, {"SKILL.md": "aaa", "ours.md": "bbb"})
    assert r.removed == ["ours.md"]
    assert r.added == []


def test_compare_sorts_each_list_so_output_is_stable():
    r = sf.compare({"b.md": "1", "a.md": "1"}, {})
    assert r.added == ["a.md", "b.md"]


# ------------------------------------------------------------ suspect_paths

def test_suspect_paths_are_the_changed_and_local_only_files():
    # A file matching upstream HEAD cannot be a local edit, so it is not a
    # suspect. Everything else needs its blob checked against the repo.
    c = sf.Comparison(changed=["SKILL.md"], added=["new.md"], removed=["ours.md"])
    assert sf.suspect_paths(c) == ["SKILL.md", "ours.md"]


def test_suspect_paths_of_an_in_sync_skill_is_empty():
    assert sf.suspect_paths(sf.Comparison()) == []


# --------------------------------------------------------------- folder_sha

ENTRIES = [
    {"path": "skills", "type": "tree", "sha": "t-skills"},
    {"path": "skills/a", "type": "tree", "sha": "t-a"},
    {"path": "skills/a/SKILL.md", "type": "blob", "sha": "b-a"},
]


def test_folder_sha_is_the_tree_sha_of_the_skill_folder():
    assert sf.folder_sha(ENTRIES, "t-root", "skills/a") == "t-a"


def test_folder_sha_of_a_repo_root_skill_is_the_root_tree():
    assert sf.folder_sha(ENTRIES, "t-root", "") == "t-root"


def test_folder_sha_of_a_missing_folder_is_none():
    assert sf.folder_sha(ENTRIES, "t-root", "skills/gone") is None


def test_folder_sha_ignores_a_blob_at_the_prefix_path():
    entries = [{"path": "skills/a", "type": "blob", "sha": "b"}]
    assert sf.folder_sha(entries, "t-root", "skills/a") is None


def test_blobs_keeps_only_files():
    assert sf.blobs(ENTRIES) == {"skills/a/SKILL.md": "b-a"}


# ------------------------------------------------------------------ verdict

def test_verdict_matching_the_locked_folder_hash_is_in_sync():
    assert sf.verdict(stale=False, forked=[]) == "in_sync"


def test_verdict_with_upstream_past_the_locked_hash_is_stale():
    assert sf.verdict(stale=True, forked=[]) == "stale"


def test_verdict_with_a_blob_upstream_never_had_and_upstream_moved_is_forked_and_stale():
    assert sf.verdict(stale=True, forked=["SKILL.md"]) == "forked_and_stale"


def test_a_fork_merged_onto_the_current_upstream_is_only_forked():
    # The fork differs from HEAD by design; that alone is not staleness.
    assert sf.verdict(stale=False, forked=["SKILL.md"]) == "forked"


def test_verdict_with_no_upstream_files_is_path_gone():
    # The upstream subtree is empty: the skill was renamed or deleted there.
    assert sf.verdict(stale=False, forked=[], upstream_empty=True) == "path_gone"


def test_path_gone_outranks_a_local_fork():
    assert sf.verdict(stale=True, forked=["SKILL.md"], upstream_empty=True) == (
        "path_gone"
    )


# --------------------------------------------------------------- exit status

def test_exit_code_is_zero_when_every_skill_is_in_sync():
    assert sf.exit_code(["in_sync", "in_sync"]) == 0


def test_exit_code_is_one_when_any_skill_needs_attention():
    assert sf.exit_code(["in_sync", "stale"]) == 1


def test_a_deliberate_fork_alone_does_not_fail_the_check():
    # A fork is a recorded decision, not drift. Only staleness is a to-do.
    assert sf.exit_code(["forked"]) == 0


def test_path_gone_fails_the_check():
    assert sf.exit_code(["path_gone"]) == 1
