#!/usr/bin/env python3
"""Tell a renamed upstream skill from a deleted one, and fail loudly on either.

The `npx skills` CLI reports a skill whose path is gone upstream as "deleted
upstream" and exits 0, even when upstream only renamed its folder. This script
checks every github lock entry's skillPath against the upstream tree at HEAD.
For a missing path it reads the last commit that touched the old folder: a file
whose previous_filename is the old SKILL.md with status "renamed" means a
rename; anything else is a deletion.

Requires the `gh` CLI, authenticated.

Usage:
  upstream_paths.py              the global lock and every bundle lock
  upstream_paths.py <lock>...    the named lock files (either format)

Exit 1 when any entry is RENAMED, DELETED or MISSING, 0 otherwise.
"""

import json
import os
import posixpath
import subprocess
import sys
from pathlib import Path

STORE = Path(os.environ.get("AGENTS_STORE", Path.home() / ".agents"))


def die(msg):
    print(f"upstream-paths: {msg}", file=sys.stderr)
    sys.exit(2)


def gh(*args):
    proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        die(f"gh {' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def default_locks():
    locks = [STORE / ".skill-lock.json"]
    locks += sorted((STORE / "bundles").glob("*/skills-lock.json"))
    return [p for p in locks if p.is_file()]


def github_entries(lock):
    skills = json.loads(Path(lock).read_text()).get("skills", {})
    for name, entry in sorted(skills.items()):
        if entry.get("sourceType") == "github" and entry.get("skillPath"):
            yield name, entry["source"], entry["skillPath"]


def upstream_files(repo, cache):
    if repo not in cache:
        data = gh("api", f"repos/{repo}/git/trees/HEAD?recursive=1")
        if data.get("truncated"):
            print(f"upstream-paths: warning: {repo} tree listing is truncated", file=sys.stderr)
        cache[repo] = {e["path"] for e in data.get("tree", []) if e.get("type") == "blob"}
    return cache[repo]


def diagnose(repo, skill_path):
    """(kind, detail) for a skillPath missing at HEAD."""
    old_dir = posixpath.dirname(skill_path)
    commits = gh("api", f"repos/{repo}/commits?path={old_dir or skill_path}&per_page=1")
    if not commits:
        return "MISSING", f"{old_dir or '.'}  (no history found)"
    sha = commits[0]["sha"]
    commit = gh("api", f"repos/{repo}/commits/{sha}")
    stamp = f"({sha[:7]} {commit['commit']['committer']['date'][:10]})"
    for f in commit.get("files", []):
        if f.get("status") == "renamed" and f.get("previous_filename") == skill_path:
            new_dir = posixpath.dirname(f["filename"])
            hint = (f"    reinstall under the new name: npx skills add {repo} "
                    f"-s {posixpath.basename(new_dir) or new_dir}, then remove the old one")
            return "RENAMED", f"{old_dir} -> {new_dir}  {stamp}\n{hint}"
    return "DELETED", f"{old_dir or '.'}  {stamp}"


def main(argv):
    locks = [Path(a) for a in argv] or default_locks()
    cache, ok, findings = {}, 0, 0
    for lock in locks:
        if not lock.is_file():
            die(f"no such lock file: {lock}")
        header_printed = False
        for name, repo, skill_path in github_entries(lock):
            if skill_path in upstream_files(repo, cache):
                ok += 1
                continue
            kind, detail = diagnose(repo, skill_path)
            if not header_printed:
                print(f"{lock}:")
                header_printed = True
            print(f"{kind}  {name}  {detail}")
            findings += 1
    print(f"upstream-paths: {ok} ok, {findings} moved or gone")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
