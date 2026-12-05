#!/usr/bin/env python3
"""Report which CLI-installed skills are stale, forked, or orphaned upstream.

The `npx skills` CLI installs and updates, but never tells you whether an
update is due, and `update` overwrites without warning. This script answers the
two questions that come before running it:

  stale   upstream moved since we installed: the skill folder's tree sha at
          HEAD is not the lock's skillFolderHash
  forked  our copy differs from what upstream had at install time; an update
          would discard those edits

It separates the two with the blob API. A file that differs from upstream HEAD
is only OUR edit if its content never existed upstream at all; ask GitHub
whether the blob is in the repo and a 404 proves we wrote it. Install-time
timestamps cannot decide this — the CLI can install content older than the
commit that was on main when it wrote the lock.

Comparison is over git blob SHAs, so it is exact and catches added and deleted
files, not just edits. Local originals — skills with no lock entry — are listed
and skipped; this repo is their home and there is nothing to compare.

Requires the `gh` CLI, authenticated.

Usage:
  skill_freshness.py                 report every locked skill
  skill_freshness.py <name>...       report the named skills only
  skill_freshness.py --verbose       also list the differing files

Exit 1 when any skill is stale or its upstream path is gone, 0 otherwise. A
fork on its own exits 0: it is a decision you already made, not a to-do.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

STORE = Path(__file__).resolve().parent.parent
SKILLS = STORE / "skills"
LOCK = STORE / ".skill-lock.json"

SKIP_FILES = {".DS_Store"}
SKIP_DIRS = {".git", "__pycache__", "node_modules"}


def die(msg):
    print(f"skill-freshness: {msg}", file=sys.stderr)
    sys.exit(2)


# ------------------------------------------------------------------ pure core


@dataclass
class Comparison:
    changed: list = field(default_factory=list)
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)

    @property
    def differs(self):
        return bool(self.changed or self.added or self.removed)


def upstream_dir(skill_path):
    """The directory holding a skill, from the lock's path to its SKILL.md."""
    return os.path.dirname(skill_path)


def subtree(tree, prefix):
    """Blobs under prefix, rekeyed relative to it. Empty prefix means all."""
    if not prefix:
        return dict(tree)
    head = prefix + "/"
    return {p[len(head):]: sha for p, sha in tree.items() if p.startswith(head)}


def compare(upstream, local):
    """Compare two path -> blob-sha maps. Added means upstream-only."""
    return Comparison(
        changed=sorted(p for p in upstream.keys() & local.keys()
                       if upstream[p] != local[p]),
        added=sorted(upstream.keys() - local.keys()),
        removed=sorted(local.keys() - upstream.keys()),
    )


def suspect_paths(comparison):
    """Local files that might be our own edits, so need their blob checked.

    A file whose blob matches upstream HEAD cannot be a local edit. Everything
    else — changed, or present only here — is a candidate.
    """
    return sorted(set(comparison.changed) | set(comparison.removed))


def folder_sha(entries, root_sha, prefix):
    """The tree sha of a skill folder in a recursive tree listing.

    This is what the lock records as skillFolderHash at install time, so a
    different sha at HEAD means upstream moved. Empty prefix is the root.
    """
    if not prefix:
        return root_sha
    for e in entries:
        if e["path"] == prefix and e["type"] == "tree":
            return e["sha"]
    return None


def blobs(entries):
    """A recursive tree listing as path -> blob sha, files only."""
    return {e["path"]: e["sha"] for e in entries if e["type"] == "blob"}


def verdict(stale, forked, upstream_empty=False):
    """One word for a skill's state. A gone path outranks everything else.

    Stale means upstream moved past the locked folder hash, not that we
    differ from HEAD: a fork always differs from HEAD.
    """
    if upstream_empty:
        return "path_gone"
    if forked:
        return "forked_and_stale" if stale else "forked"
    return "stale" if stale else "in_sync"


def exit_code(verdicts):
    """Stale and orphaned skills are work to do. A fork on its own is not."""
    return 1 if any(v in ("stale", "forked_and_stale", "path_gone")
                    for v in verdicts) else 0


# ------------------------------------------------------------------ io layer


def gh(*args):
    proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        die(f"gh {' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return proc.stdout


def fetch_tree(repo, ref):
    """A recursive tree listing at a ref (commit or tree sha): (sha, entries)."""
    data = json.loads(gh("api", f"repos/{repo}/git/trees/{ref}?recursive=1"))
    if data.get("truncated"):
        die(f"{repo} tree at {ref} is truncated; comparison would be wrong")
    return data["sha"], data.get("tree", [])


def tree_at(repo, ref):
    """Every blob in a repo at a ref, as path -> blob sha."""
    return blobs(fetch_tree(repo, ref)[1])


def blob_exists(repo, sha):
    """Whether this exact content is anywhere in the repo's object store.

    True means upstream authored it, whatever version it is. False means the
    bytes are ours, and `npx skills update` would discard them.
    """
    proc = subprocess.run(["gh", "api", f"repos/{repo}/git/blobs/{sha}",
                           "--silent"], capture_output=True, text=True)
    return proc.returncode == 0


def local_tree(directory):
    """Every file under a store skill, as relative path -> git blob sha."""
    blobs = {}
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name in SKIP_FILES:
                continue
            path = Path(root) / name
            sha = subprocess.run(["git", "hash-object", str(path)],
                                 capture_output=True, text=True).stdout.strip()
            blobs[str(path.relative_to(directory))] = sha
    return blobs


# -------------------------------------------------------------------- report


LABEL = {
    "in_sync": "in sync",
    "stale": "STALE",
    "forked": "forked",
    "forked_and_stale": "FORKED + STALE",
    "path_gone": "PATH GONE",
}


@dataclass
class SkillState:
    """One locked skill, classified against its upstream HEAD."""
    name: str
    repo: str
    prefix: str
    verdict: str
    forked: list
    vs_head: Comparison


def load_lock():
    """The lock's skills map, name -> entry."""
    if not LOCK.exists():
        die(f"no lock file at {LOCK}")
    return json.loads(LOCK.read_text())["skills"]


def classify(names, lock):
    """Yield a SkillState per name, in order. One tree fetch per repo."""
    heads = {}
    for name in names:
        entry = lock[name]
        repo, prefix = entry["source"], upstream_dir(entry["skillPath"])

        if repo not in heads:
            heads[repo] = fetch_tree(repo, "HEAD")
        root_sha, entries = heads[repo]

        head = subtree(blobs(entries), prefix)
        local = local_tree(SKILLS / name)

        vs_head = compare(head, local)
        forked = [p for p in suspect_paths(vs_head)
                  if not blob_exists(repo, local[p])]
        stale = folder_sha(entries, root_sha, prefix) != entry["skillFolderHash"]
        state = verdict(stale, forked, upstream_empty=not head)
        yield SkillState(name, repo, prefix, state, forked, vs_head)


def report(names, verbose):
    lock = load_lock()

    unknown = [n for n in names if n not in lock]
    if unknown:
        die(f"not in the lock file: {', '.join(unknown)}")
    selected = names or sorted(lock)

    verdicts = []
    for s in classify(selected, lock):
        name, repo, prefix, state = s.name, s.repo, s.prefix, s.verdict
        verdicts.append(state)

        print(f"{LABEL[state]:>15}  {name:32} {repo}")
        if not prefix:
            print(f"{'':17}lock path is the repo root; upstream has since "
                  f"moved this skill into a subdirectory")
        if state == "path_gone":
            print(f"{'':17}upstream no longer has {prefix or '(repo root)'}")
        for path in s.forked:
            print(f"{'':17}  our edit, not upstream: {path}")
        if verbose:
            for path in s.vs_head.changed:
                print(f"{'':17}  upstream changed: {path}")
            for path in s.vs_head.added:
                print(f"{'':17}  upstream added:   {path}")
            for path in s.vs_head.removed:
                print(f"{'':17}  not upstream:     {path}")

    if not names:
        locals_ = sorted(d.name for d in SKILLS.iterdir()
                         if d.is_dir() and d.name not in lock)
        print(f"\n{len(locals_)} local originals, no upstream to check: "
              f"{', '.join(locals_)}")

    stale = [v for v in verdicts if v in ("stale", "forked_and_stale")]
    if stale:
        print(f"\n{len(stale)} of {len(selected)} skills have upstream updates."
              "\nUpdate them with scripts/update-skills.py "
              "(--dry-run first to see the plan)."
              "\nThen review with `git diff` before committing.")
    return exit_code(verdicts)


def main():
    args = [a for a in sys.argv[1:] if a != "--verbose"]
    verbose = "--verbose" in sys.argv[1:]
    if any(a.startswith("-") for a in args):
        die(f"unknown option: {next(a for a in args if a.startswith('-'))}")
    sys.exit(report(args, verbose))


if __name__ == "__main__":
    main()
