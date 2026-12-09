#!/usr/bin/env python3
"""Publish an allowlisted copy of this store to a separate public repo. One way only.

    armory publish                 Dry run: export, rewrite, leak gate, tests, then show the diff
    armory publish --push          The same, then commit and push to the target
    armory publish --out DIR       Keep the exported tree in DIR (an empty or absent folder)
    armory publish --target URL    Publish to another repo (a local bare repo for a rehearsal)
    armory publish --expect-tree H Refuse to push unless the exported git tree matches H
    armory publish --no-check      Skip the manifest's check command (not allowed with --push)

`publish.toml` in the store decides everything:

    source_branch = "main"                  --push needs this branch checked out
    include = ["skills", "README.md"]       paths that go out; all else stays private
    exclude = ["scripts/private_*"]         git pathspecs kept back from the included paths
    check = ["uv", "run", "..."]            runs inside the exported tree; must exit 0

    [target]
    url = "https://github.com/you/public.git"
    branch = "main"
    author_name = "you"
    author_email = "you@users.noreply.github.com"

    [[rewrite]]                             applied in order to every exported file
    pattern = '\\bAlice\\b'
    replace = "the user"

    [deny]                                  any match after the rewrites stops the publish
    patterns = ['(?i)secret-project']
    project_roots = ["~/Projects"]          the name of each project folder in here is denied too
    project_names_ok = ["tmp"]              project folder names that are plain words, not private
    allow_binary = ["docs/assets/shot.png"] exact paths allowed to be non-UTF-8 binary files

    [deny.allow_lines]                      exact lines the gate lets through, in the named file only
    LICENSE = ["Copyright (c) 2026 Alice"]

The export is the committed HEAD: the manifest and every file are read from that one commit, so
uncommitted work never goes out. Each file must be UTF-8 text (unless named in `deny.allow_binary`),
because the gate cannot read anything else. Public commits carry the manifest's author and a
generated subject, so no private commit text or identity leaves the store.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

STORE = Path(__file__).resolve().parent.parent
MANIFEST = "publish.toml"


class PublishError(Exception):
    pass


@dataclass(frozen=True)
class Target:
    url: str
    branch: str
    author_name: str
    author_email: str


@dataclass(frozen=True)
class Manifest:
    source_branch: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    check: tuple[str, ...]
    target: Target
    rewrites: tuple[tuple[re.Pattern[str], str], ...]
    deny: tuple[re.Pattern[str], ...]
    allow_lines: dict[str, frozenset[str]]
    allow_binary: frozenset[str] = frozenset()


def clean_env() -> dict[str, str]:
    """The environment without the variables that point git at another repository."""
    local = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True)
    return {key: value for key, value in os.environ.items() if key not in local.stdout.split()}


ENV = clean_env()


def git(cwd: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env or ENV)
    if check and done.returncode != 0:
        raise PublishError(f"git {' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
    return done


def entry_names(folder: Path) -> list[str]:
    try:
        return [entry.name for entry in folder.iterdir()]
    except (NotADirectoryError, FileNotFoundError):
        return []


def project_name_patterns(roots: list[str], ok: list[str]) -> list[re.Pattern[str]]:
    """Deny patterns for each entry in the roots, and for the entries inside those that are not git repos."""
    names: set[str] = set()
    try:
        for root in roots:
            for child in Path(root).expanduser().iterdir():
                names.add(child.name)
                try:
                    os.stat(child / ".git")
                except (NotADirectoryError, FileNotFoundError):
                    names.update(entry_names(child))
    except OSError as error:
        raise PublishError(f"{MANIFEST}: deny.project_roots cannot be listed: {error}") from error
    return [re.compile(rf"(?i)(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])") for name in sorted(names - set(ok))]


def load_manifest(store: Path, commit: str) -> Manifest:
    shown = git(store, "show", f"{commit}:{MANIFEST}", check=False)
    if shown.returncode != 0:
        raise PublishError(f"no committed {MANIFEST} in {store}; this store has nothing to publish")
    try:
        data = tomllib.loads(shown.stdout)
        target, deny = data["target"], data["deny"]
        manifest = Manifest(
            source_branch=data["source_branch"],
            include=tuple(data["include"]),
            exclude=tuple(data.get("exclude", [])),
            check=tuple(data["check"]),
            target=Target(target["url"], target["branch"], target["author_name"], target["author_email"]),
            rewrites=tuple((re.compile(r["pattern"]), r["replace"]) for r in data.get("rewrite", [])),
            deny=(
                *(re.compile(p) for p in deny["patterns"]),
                *project_name_patterns(deny.get("project_roots", []), deny.get("project_names_ok", [])),
            ),
            allow_lines={path: frozenset(lines) for path, lines in deny.get("allow_lines", {}).items()},
            allow_binary=frozenset(deny.get("allow_binary", [])),
        )
    except (KeyError, TypeError, AttributeError, tomllib.TOMLDecodeError, re.error) as error:
        raise PublishError(f"{MANIFEST}: {type(error).__name__}: {error}") from error
    if not (manifest.include and manifest.deny and manifest.check):
        raise PublishError(f"{MANIFEST}: `include`, `check` and `deny.patterns` must each name at least one entry")
    return manifest


def export_tree(store: Path, commit: str, manifest: Manifest, out: Path) -> list[str]:
    specs = [*manifest.include, *(f":(exclude){pattern}" for pattern in manifest.exclude)]
    archive = subprocess.run(
        ["git", "-C", str(store), "archive", "--format=tar", commit, "--", *specs], capture_output=True, env=ENV
    )
    if archive.returncode != 0:
        raise PublishError(f"{MANIFEST} include/exclude: {archive.stderr.decode().strip()}")
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        files = [member.name for member in tar.getmembers() if member.isfile() or member.issym()]
        tar.extractall(out, filter="tar")
    return files


def rewrite_tree(out: Path, files: list[str], rewrites: tuple[tuple[re.Pattern[str], str], ...]) -> int:
    changed = 0
    for name in files:
        path = out / name
        if path.is_symlink():
            continue
        try:
            before = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        after = before
        for pattern, replace in rewrites:
            after = pattern.sub(replace, after)
        if after != before:
            path.write_bytes(after.encode("utf-8"))
            changed += 1
    return changed


def leaks(out: Path, files: list[str], metadata: dict[str, str], manifest: Manifest) -> list[str]:
    root = out.resolve()
    found: list[str] = []

    def scan(where: str, text: str) -> None:
        for pattern in manifest.deny:
            hit = pattern.search(text)
            if hit:
                found.append(f"{where}: {hit.group(0)!r} matches /{pattern.pattern}/")

    for where, text in metadata.items():
        scan(where, text)
    for name in files:
        if name == "personal" or name.startswith("personal/"):
            found.append(f"{name} (path): private personal/ overlay must never be published")
        path = out / name
        scan(f"{name} (path)", name)
        if path.is_symlink():
            link = os.readlink(path)
            scan(f"{name} (link target)", link)
            if os.path.isabs(link) or not (path.parent / link).resolve().is_relative_to(root):
                found.append(f"{name} (link target): {link!r} leaves the exported tree")
            elif not path.exists():
                found.append(f"{name} (link target): {link!r} is not in the exported tree")
            continue
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text:
            if name not in manifest.allow_binary:
                found.append(f"{name}: not UTF-8 text, so the gate cannot read it")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if line not in manifest.allow_lines.get(name, ()):
                scan(f"{name}:{number}", line)
    return found


def stage_against_target(out: Path, files: list[str], target: Target, url: str) -> tuple[str, str | None, str]:
    """Make `out` a git repo; return the target's state, its tip, and the tree of the export."""
    git(out, "init", "-q", "-b", target.branch)
    (out / ".git" / "info" / "attributes").write_text("* -filter -text -ident\n")
    ref = f"refs/heads/{target.branch}"
    remote = git(out, "ls-remote", url, ref, check=False)
    parent = None
    if remote.returncode != 0:
        state = "unreachable"
    elif ref not in (line.partition("\t")[2] for line in remote.stdout.splitlines()):
        state = "empty"
    else:
        git(out, "fetch", "-q", "--depth", "1", url, ref)
        parent = git(out, "rev-parse", "FETCH_HEAD").stdout.strip()
        tip_email = git(out, "log", "-1", "--format=%ae", parent).stdout.strip()
        if tip_email != target.author_email:
            raise PublishError(
                f"{url} {target.branch} tip ({parent[:7]}) was authored by {tip_email!r}, "
                f"not {target.author_email!r}; recreate the repo empty or clean its branch first"
            )
        state = "existing"
    git(out, "add", "-A", "-f")
    plain = [name for name in files if not (out / name).is_symlink()]
    scanned = subprocess.run(
        ["git", "-C", str(out), "hash-object", "--no-filters", "--stdin-paths"],
        input="\n".join(plain), capture_output=True, text=True, env=ENV, check=True,
    ).stdout.split()
    staged = dict(line.split("\t")[::-1] for line in git(out, "ls-files", "-s", "-z").stdout.split("\0") if line)
    altered = [name for name, blob in zip(plain, scanned, strict=True) if staged.get(name, "").split()[1:2] != [blob]]
    if altered:
        raise PublishError(f"git changed files after the leak gate read them (attributes or filters): {', '.join(altered)}")
    return state, parent, git(out, "write-tree").stdout.strip()


def publish(out: Path, url: str | None, push: bool, check: bool, expect_tree: str | None = None) -> int:
    store = STORE
    source = git(store, "rev-parse", "HEAD").stdout.strip()
    manifest = load_manifest(store, source)
    target = manifest.target
    if url and Path(url).exists():
        url = str(Path(url).resolve())
    url = url or target.url
    if push:
        if not check:
            raise PublishError("--push always runs the check; drop --no-check")
        branch = git(store, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != manifest.source_branch:
            raise PublishError(f"--push needs branch {manifest.source_branch!r}; the store is on {branch!r}")
    subject = f"sync: armory {source[:7]}"
    metadata = {"commit author": f"{target.author_name} <{target.author_email}>", "commit subject": subject}

    files = export_tree(store, source, manifest, out)
    print(f"publish: exported {len(files)} files from commit {source[:7]} to {out}")
    if git(store, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        print("publish: note: uncommitted changes in the store are not part of this export")
    print(f"publish: rewrote {rewrite_tree(out, files, manifest.rewrites)} files")

    found = leaks(out, files, metadata, manifest)
    if found:
        print(f"publish: LEAK GATE FAILED, {len(found)} hits. Nothing was published.", file=sys.stderr)
        for line in found:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"publish: leak gate clean ({len(manifest.deny)} deny patterns)")

    state, parent, tree = stage_against_target(out, files, target, url)
    print(f"publish: tree {tree}")
    if expect_tree and tree != expect_tree:
        raise PublishError(f"exported tree {tree} does not match --expect-tree {expect_tree}")
    if state == "unreachable" and push:
        raise PublishError(f"cannot reach {url}; create the repo, or check your access, then rerun")

    if check:
        print(f"publish: check: {' '.join(manifest.check)}", flush=True)
        if subprocess.run(list(manifest.check), cwd=out, env=ENV).returncode != 0:
            print("publish: CHECK FAILED inside the exported tree. Nothing was published.", file=sys.stderr)
            return 1

    base = parent or git(out, "hash-object", "-t", "tree", os.devnull).stdout.strip()
    if git(out, "rev-parse", f"{base}^{{tree}}").stdout.strip() == tree:
        print(f"publish: {url} already matches {source[:7]}; nothing to publish")
        return 0
    print(f"publish: changes against {url} ({state} {target.branch}):")
    print(git(out, "diff", "--stat=100", base, tree).stdout.rstrip())

    if not push:
        print(f"publish: dry run, nothing pushed. Run `armory publish --push --expect-tree {tree}` to publish.")
        return 0
    identity = {
        "GIT_AUTHOR_NAME": target.author_name,
        "GIT_AUTHOR_EMAIL": target.author_email,
        "GIT_COMMITTER_NAME": target.author_name,
        "GIT_COMMITTER_EMAIL": target.author_email,
        "TZ": "UTC",
    }
    parents = ("-p", parent) if parent else ()
    commit = git(out, "commit-tree", tree, *parents, "-m", subject, env={**ENV, **identity}).stdout.strip()
    git(out, "push", "-q", url, f"{commit}:refs/heads/{target.branch}")
    print(f"publish: pushed {commit[:7]} to {url} {target.branch}")
    return 0


def status(url: str | None) -> int:
    """Print one line: how many commits to the published paths the public copy is behind the store's HEAD."""
    manifest = load_manifest(STORE, "HEAD")
    url = url or manifest.target.url
    with tempfile.TemporaryDirectory(prefix="armory-status-") as tmp:
        probe = Path(tmp)
        git(probe, "init", "-q")
        if git(probe, "fetch", "-q", "--depth", "1", url, f"refs/heads/{manifest.target.branch}", check=False).returncode != 0:
            print(f"mirror: {url} has no {manifest.target.branch} to read; nothing is published yet, or it cannot be reached")
            return 1
        subject, when = git(probe, "log", "-1", "--format=%s%n%cs", "FETCH_HEAD").stdout.splitlines()
    synced = subject.removeprefix("sync: armory ")
    if synced == subject or git(STORE, "cat-file", "-e", f"{synced}^{{commit}}", check=False).returncode != 0:
        raise PublishError(f"the tip of {url} ({subject!r}) names no commit of this store")
    behind = int(git(STORE, "rev-list", "--count", f"{synced}..HEAD", "--", *manifest.include).stdout)
    if behind:
        print(f"mirror: {url} is {behind} commit{'s'[:behind != 1]} behind (last sync {synced}, {when}); `armory publish` shows what would go out")
    else:
        print(f"mirror: {url} is up to date (last sync {synced}, {when})")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="armory publish", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--status", action="store_true", help="say how far the public copy is behind; export nothing")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--no-check", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--target")
    parser.add_argument("--expect-tree")
    args = parser.parse_args(argv)
    try:
        if args.status:
            return status(args.target)
        if args.out is None:
            with tempfile.TemporaryDirectory(prefix="armory-publish-") as tmp:
                return publish(Path(tmp), args.target, args.push, not args.no_check, args.expect_tree)
        if args.out.exists() and any(args.out.iterdir()):
            raise PublishError(f"--out {args.out} is not empty")
        args.out.mkdir(parents=True, exist_ok=True)
        return publish(args.out.resolve(), args.target, args.push, not args.no_check, args.expect_tree)
    except PublishError as error:
        print(f"publish: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
