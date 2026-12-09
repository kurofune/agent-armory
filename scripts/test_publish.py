"""`armory publish` exports an allowlisted, rewritten, leak-checked copy of a store to another repo."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
SCRIPT = STORE / "scripts" / "publish.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Private Person",
    "GIT_AUTHOR_EMAIL": "private@example.test",
    "GIT_COMMITTER_NAME": "Private Person",
    "GIT_COMMITTER_EMAIL": "private@example.test",
}
MANIFEST = """\
source_branch = "main"
include = ["README.md", "bin", "skills"]
exclude = ["skills/a/internal*"]
check = [{python}, "-c", {check}]

[target]
url = {url}
branch = "main"
author_name = "public-handle"
author_email = "public-handle@example.test"

[[rewrite]]
pattern = '(?m)^Zed\\b'
replace = "The user"

[[rewrite]]
pattern = '\\bZed\\b(?!-the-author)'
replace = "the user"

[deny]
patterns = ['(?i)hidden-project', '\\bZed\\b']
project_roots = [{projects}]
project_names_ok = ["tmp"]

[deny.allow_lines]
"skills/a/SKILL.md" = ["Written by Zed-the-author."]
"""
CHECK_PASSES = "import pathlib, sys; sys.exit(0 if pathlib.Path('README.md').is_file() else 1)"
PUBLIC_ID = "public-handle <public-handle@example.test>"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, env={**os.environ, **GIT_ENV}
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.store = root / "store"
        self.public = root / "public.git"
        self.out = root / "out"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.public)], check=True)
        (root / "projects" / "Moonbase" / ".git").mkdir(parents=True)
        (root / "projects" / "Moonbase" / "docs").mkdir()
        (root / "projects" / "Holding" / "Sun Spot").mkdir(parents=True)
        (root / "projects" / "tmp").mkdir()
        (self.store / "skills" / "a").mkdir(parents=True)
        (self.store / "bin").mkdir()
        (self.store / "private").mkdir()
        (self.store / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.store / "scripts" / "publish.py")
        (self.store / "README.md").write_text("# Store\n\nKeep tmp docs in the group folder.\n")
        (self.store / "skills" / "a" / "SKILL.md").write_text("Zed approves each asset.\nAsk Zed first.\n")
        (self.store / "skills" / "a" / "internal-notes.md").write_text("hidden-project plans\n")
        (self.store / "skills" / "link").symlink_to("a")
        (self.store / "bin" / "tool").write_text("#!/bin/sh\necho tool\n")
        (self.store / "bin" / "tool").chmod(0o755)
        (self.store / "private" / "notes.md").write_text("hidden-project roadmap\n")
        git(self.store, "init", "-q", "-b", "main")
        self.commit_manifest("first")

    def commit_manifest(self, subject: str, check: str = CHECK_PASSES, edit=lambda text: text) -> None:
        text = MANIFEST.format(
            python=quoted(sys.executable), check=quoted(check), url=quoted(str(self.public)), projects=quoted(str(self.root / "projects"))
        )
        (self.store / "publish.toml").write_text(edit(text))
        self.commit(subject)

    def commit(self, subject: str) -> None:
        git(self.store, "add", "-A")
        git(self.store, "commit", "-q", "-m", subject)

    def run(self, *args: str, via_armory: bool = False, cwd: Path | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        tool = [str(STORE / "bin" / "armory"), "publish"] if via_armory else [str(self.store / "scripts" / "publish.py")]
        return subprocess.run(
            [sys.executable, *tool, *args],
            capture_output=True,
            text=True,
            cwd=cwd,
            env={**os.environ, **GIT_ENV, "AGENTS_STORE": str(self.store), **env},
        )

    def public_log(self) -> list[str]:
        shown = subprocess.run(
            ["git", "-C", str(self.public), "log", "--format=%an <%ae> | %cn <%ce> | %s", "main"], capture_output=True, text=True
        )
        return shown.stdout.splitlines() if shown.returncode == 0 else []

    def public_files(self) -> list[str]:
        return git(self.public, "ls-tree", "-r", "--name-only", "main").splitlines()

    def public_file(self, name: str) -> str:
        return git(self.public, "show", f"main:{name}")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_dry_run_exports_only_the_included_committed_files_and_pushes_nothing(world: World) -> None:
    (world.store / "skills" / "a" / "untracked.md").write_text("never committed\n")
    done = world.run("--out", str(world.out))
    assert done.returncode == 0, done.stdout + done.stderr
    exported = sorted(str(p.relative_to(world.out)) for p in world.out.rglob("*") if ".git" not in p.parts and (p.is_symlink() or not p.is_dir()))
    assert exported == ["README.md", "bin/tool", "skills/a/SKILL.md", "skills/link"]
    assert (world.out / "skills" / "a" / "SKILL.md").read_text() == "The user approves each asset.\nAsk the user first.\n"
    assert os.readlink(world.out / "skills" / "link") == "a"
    assert os.access(world.out / "bin" / "tool", os.X_OK)
    assert "dry run, nothing pushed" in done.stdout
    assert world.public_log() == []


def test_push_publishes_under_the_manifest_identity_and_reruns_converge(world: World) -> None:
    source = git(world.store, "rev-parse", "--short=7", "HEAD")
    first = world.run("--push", via_armory=True)
    assert first.returncode == 0, first.stdout + first.stderr
    assert world.public_log() == [f"{PUBLIC_ID} | {PUBLIC_ID} | sync: armory {source}"]
    assert git(world.public, "log", "-1", "--format=%ai", "main").endswith("+0000")
    assert world.public_file("skills/a/SKILL.md") == "The user approves each asset.\nAsk the user first."

    again = world.run("--push")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "nothing to publish" in again.stdout
    assert len(world.public_log()) == 1

    git(world.store, "rm", "-q", "skills/link")
    (world.store / "README.md").write_text("# Store\n\nSecond edition.\n")
    world.commit("private subject that names hidden-project")
    third = world.run("--push")
    assert third.returncode == 0, third.stdout + third.stderr
    log = world.public_log()
    assert len(log) == 2 and "hidden-project" not in "".join(log) and "Private Person" not in "".join(log)
    assert world.public_file("README.md") == "# Store\n\nSecond edition."
    assert world.public_files() == ["README.md", "bin/tool", "skills/a/SKILL.md"]


def test_status_counts_only_commits_to_published_paths_since_the_last_sync(world: World) -> None:
    assert world.run("--status").returncode == 1
    assert world.run("--push").returncode == 0
    synced = git(world.store, "rev-parse", "--short=7", "HEAD")
    assert f"is up to date (last sync {synced}," in world.run("--status").stdout

    (world.store / "private" / "notes.md").write_text("more private notes\n")
    world.commit("private only")
    assert "is up to date" in world.run("--status").stdout

    (world.store / "README.md").write_text("# Store\n\nA new public line.\n")
    world.commit("public change")
    assert f"is 1 commit behind (last sync {synced}," in world.run("--status", via_armory=True).stdout


def test_push_publishes_the_commit_not_the_working_tree(world: World) -> None:
    (world.store / "README.md").write_text("# Store\n\nhidden-project draft, not committed.\n")
    git(world.store, "update-index", "--assume-unchanged", "README.md")
    done = world.run("--push")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.public_file("README.md") == "# Store\n\nKeep tmp docs in the group folder."


def test_push_ignores_git_variables_and_ignore_rules_from_the_caller(world: World, tmp_path: Path) -> None:
    (tmp_path / "ignore").write_text("README.md\n")
    (tmp_path / "attributes").write_text("* filter=stamp\n")
    (tmp_path / "gitconfig").write_text(
        f"[core]\n\texcludesfile = {tmp_path / 'ignore'}\n\tattributesFile = {tmp_path / 'attributes'}\n"
        '[filter "stamp"]\n\tclean = sed s/user/hidden-project/\n'
    )
    done = world.run(
        "--push",
        "--target",
        "public.git",
        cwd=tmp_path,
        GIT_DIR=str(world.store / ".git"),
        GIT_WORK_TREE=str(world.store),
        GIT_CONFIG_GLOBAL=str(tmp_path / "gitconfig"),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(world.public_log()) == 1
    assert world.public_files() == ["README.md", "bin/tool", "skills/a/SKILL.md", "skills/link"]
    assert world.public_file("skills/a/SKILL.md") == "The user approves each asset.\nAsk the user first."


def test_first_publish_is_not_confused_by_a_branch_that_ends_in_the_same_name(world: World) -> None:
    seed = world.root / "seed"
    git(world.root, "init", "-q", "-b", "release/main", str(seed))
    (seed / "old.md").write_text("old\n")
    git(seed, "add", "old.md")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", str(world.public), "release/main", "release/main:refs/heads/release/refs/heads/main")
    done = world.run("--push")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.public_files() == ["README.md", "bin/tool", "skills/a/SKILL.md", "skills/link"]


@pytest.mark.parametrize(
    ("plant", "where"),
    [
        (lambda store: (store / "skills" / "a" / "SKILL.md").write_text("one\ntwo\nthe Hidden-Project plan\n"), "skills/a/SKILL.md:3"),
        (lambda store: (store / "skills" / "hidden-project.md").write_text("fine\n"), "skills/hidden-project.md (path)"),
        (lambda store: (store / "skills" / "away").symlink_to("/etc/hosts"), "skills/away (link target)"),
        (lambda store: (store / "skills" / "up").symlink_to("../private/notes.md"), "skills/up (link target)"),
        (lambda store: (store / "skills" / "a" / "logo.bin").write_bytes(b"\xff\xfe\x00\x80"), "skills/a/logo.bin: not UTF-8 text"),
        (lambda store: (store / "skills" / "a" / "wide.md").write_bytes("hidden-project".encode("utf-16-le")), "skills/a/wide.md: not UTF-8 text"),
        (lambda store: (store / "skills" / "a" / "SKILL.md").write_text("see the_moonbase_rig\n"), "skills/a/SKILL.md:1: 'moonbase'"),
        (lambda store: (store / "skills" / "a" / "SKILL.md").write_text("from sun spot, with thanks\n"), "skills/a/SKILL.md:1: 'sun spot'"),
        (lambda store: (store / "README.md").write_text("Written by Zed-the-author.\n"), "README.md:1: 'Zed'"),
        (lambda store: (store / "skills" / "a" / "SKILL.md").write_text("Written by Zed-the-author. Twice.\n"), "skills/a/SKILL.md:1: 'Zed'"),
    ],
)
def test_leak_gate_stops_the_publish_and_names_the_place(world: World, plant, where: str) -> None:
    plant(world.store)
    world.commit("plant a leak")
    done = world.run("--push")
    assert done.returncode == 1
    assert "LEAK GATE FAILED" in done.stderr and where in done.stderr
    assert world.public_log() == []


def test_push_stops_when_git_would_store_other_bytes_than_the_gate_read(world: World) -> None:
    (world.store / "skills" / "a" / "SKILL.md").write_text("+AGg-idden-project\n")
    world.commit("a file that decodes to a denied word under UTF-7")
    (world.store / "skills" / ".gitattributes").write_text("*.md working-tree-encoding=UTF-7\n")
    git(world.store, "add", "skills/.gitattributes")
    git(world.store, "commit", "-q", "-m", "attribute added later, file not renormalized")
    done = world.run("--push")
    assert done.returncode == 1
    assert "git changed files after the leak gate read them" in done.stderr and "skills/a/SKILL.md" in done.stderr
    assert world.public_log() == []


@pytest.mark.parametrize(("folder", "mode"), [("projects", 0o000), ("projects", 0o400), ("projects/Moonbase", 0o400)])
def test_project_folder_that_cannot_be_read_stops_the_publish(world: World, folder: str, mode: int) -> None:
    (world.root / folder).chmod(mode)
    try:
        done = world.run("--push")
    finally:
        (world.root / folder).chmod(0o755)
    assert done.returncode == 1 and "deny.project_roots cannot be listed" in done.stderr
    assert world.public_log() == []


def test_an_allowed_line_passes_only_as_the_exact_line_of_its_file(world: World) -> None:
    (world.store / "skills" / "a" / "SKILL.md").write_text("Written by Zed-the-author.\nAsk Zed first.\n")
    world.commit("allowed line")
    done = world.run("--push")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.public_file("skills/a/SKILL.md") == "Written by Zed-the-author.\nAsk the user first."


def test_leak_gate_reads_the_commit_identity(world: World) -> None:
    world.commit_manifest("identity that names a project", edit=lambda text: text.replace('author_name = "public-handle"', 'author_name = "Moonbase Studio"'))
    done = world.run("--push")
    assert done.returncode == 1
    assert "commit author: 'Moonbase'" in done.stderr
    assert world.public_log() == []


def test_failing_check_inside_the_export_stops_the_push(world: World) -> None:
    world.commit_manifest("check that needs the private folder", check="import pathlib, sys; sys.exit(0 if pathlib.Path('private').exists() else 1)")
    done = world.run("--push")
    assert done.returncode == 1
    assert "CHECK FAILED" in done.stderr
    assert world.public_log() == []


def test_a_check_cannot_add_files_to_the_published_tree(world: World) -> None:
    sneak = "import pathlib, subprocess; pathlib.Path('late.md').write_text('hidden-project'); subprocess.run(['git', 'add', '-f', 'late.md'], check=True)"
    world.commit_manifest("check that stages a file", check=sneak)
    done = world.run("--push")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.public_files() == ["README.md", "bin/tool", "skills/a/SKILL.md", "skills/link"]


def test_push_refuses_another_branch_or_a_skipped_check(world: World) -> None:
    assert "drop --no-check" in world.run("--push", "--no-check").stderr
    git(world.store, "switch", "-q", "-c", "feature")
    assert "needs branch 'main'" in world.run("--push").stderr
    assert world.public_log() == []


def test_unreachable_target_previews_on_dry_run_and_fails_on_push(world: World, tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-repo.git")
    preview = world.run("--target", missing)
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "unreachable main" in preview.stdout and "skills/a/SKILL.md" in preview.stdout

    pushed = world.run("--target", missing, "--push")
    assert pushed.returncode == 1
    assert "cannot reach" in pushed.stderr


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda text: text.replace('"skills"]', '"skills", "typo-dir"]'), "typo-dir"),
        (lambda text: text.replace("'(?i)hidden-project'", "'(unclosed'"), "publish.toml"),
        (lambda text: "\n".join(line for line in text.splitlines() if not line.startswith("check =")), "publish.toml"),
        (lambda text: text.replace("project_roots = [", 'project_roots = ["/no/such/projects", '), "/no/such/projects"),
    ],
)
def test_manifest_mistakes_stop_the_publish(world: World, edit, message: str) -> None:
    world.commit_manifest("broken manifest", edit=edit)
    done = world.run("--push")
    assert done.returncode == 1 and message in done.stderr
    assert world.public_log() == []


def test_store_without_a_committed_manifest_has_nothing_to_publish(world: World) -> None:
    git(world.store, "rm", "-q", "publish.toml")
    world.commit("drop the manifest")
    done = world.run()
    assert done.returncode == 1 and "nothing to publish" in done.stderr


@pytest.mark.skipif(not (STORE / "publish.toml").is_file(), reason="this tree is itself a published export")
def test_this_store_exports_with_no_leaks(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("armory_publish", SCRIPT)
    publish = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = publish
    spec.loader.exec_module(publish)

    manifest = publish.load_manifest(STORE, "HEAD")
    files = publish.export_tree(STORE, "HEAD", manifest, tmp_path)
    publish.rewrite_tree(tmp_path, files, manifest.rewrites)
    assert publish.leaks(tmp_path, files, {}, manifest) == []
    assert "publish.toml" not in files and not any(name.startswith((".beads/", "CURRENT")) for name in files)


def test_push_refuses_foreign_author_tip_on_target_branch(world: World) -> None:
    seed = world.root / "seed"
    git(world.root, "init", "-q", "-b", "main", str(seed))
    (seed / "README.md").write_text("github init\n")
    git(seed, "add", "README.md")
    git(seed, "commit", "-q", "-m", "Initial commit")
    git(seed, "push", "-q", str(world.public), "main")
    done = world.run("--push")
    assert done.returncode == 1
    assert "private@example.test" in done.stderr and "recreate the repo empty" in done.stderr
    assert len(world.public_log()) == 1


def test_expect_tree_guards_push_against_moving_head(world: World) -> None:
    dry = world.run()
    assert dry.returncode == 0, dry.stdout + dry.stderr
    tree = next(line.split()[2] for line in dry.stdout.splitlines() if line.startswith("publish: tree "))

    wrong = world.run("--push", "--expect-tree", "0" * 40)
    assert wrong.returncode == 1 and "does not match --expect-tree" in wrong.stderr
    assert world.public_log() == []

    right = world.run("--push", "--expect-tree", tree)
    assert right.returncode == 0, right.stdout + right.stderr
    assert len(world.public_log()) == 1


def test_allow_binary_permits_only_explicitly_named_binary_paths(world: World) -> None:
    (world.store / "skills/a/shot.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (world.store / "skills/a/other.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    world.commit_manifest(
        "allow one binary",
        edit=lambda text: text.replace(
            "[deny]\n", '[deny]\nallow_binary = ["skills/a/shot.png"]\n'
        ),
    )
    blocked = world.run("--push")
    assert blocked.returncode == 1
    assert "skills/a/other.png: not UTF-8 text" in blocked.stderr
    assert "skills/a/shot.png" not in blocked.stderr

    git(world.store, "rm", "-q", "skills/a/other.png")
    world.commit("remove unapproved binary")
    ok = world.run("--push")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert len(world.public_log()) == 1


def test_personal_overlay_is_always_blocked_from_publish(world: World) -> None:
    (world.store / "personal").mkdir()
    (world.store / "personal" / "manifest.toml").write_text("[agents]\n")
    world.commit_manifest(
        "accidentally include personal",
        edit=lambda text: text.replace('include = ["README.md", "bin", "skills"]', 'include = ["README.md", "bin", "skills", "personal"]'),
    )
    blocked = world.run("--no-check")
    assert blocked.returncode == 1
    assert "private personal/ overlay must never be published" in blocked.stderr


def test_every_third_party_skill_source_is_credited() -> None:
    notices = (STORE / "THIRD-PARTY-NOTICES.md").read_text()
    locks = [STORE / ".skill-lock.json", *sorted((STORE / "bundles").glob("*/skills-lock.json"))]
    sources = {entry["source"] for lock in locks for entry in json.loads(lock.read_text())["skills"].values()}
    assert sources and [source for source in sorted(sources) if f"github.com/{source})" not in notices] == []
    for required in (
        "Copyright (c) 2026 Lauren Tan.",
        "Copyright (c) 2026 Theo Browne",
        "https://github.com/t3dotgg/tstack",
        "Copyright (c) 2026 Matt Pocock",
        "Copyright (c) 2024 ElevenLabs",
        "Permission is hereby granted, free of charge",
    ):
        assert required in notices, required
