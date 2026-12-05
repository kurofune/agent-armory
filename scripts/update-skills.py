#!/usr/bin/env python3
"""Update the CLI-managed skills in .skill-lock.json without the CLI's traps.

Wraps `npx skills update` so that a run is the same from any directory:

  - the CLI always runs from ~ with -g and explicit names, so it can never do
    a nested project-level install into the store
  - only skills that skill_freshness.py classifies stale or forked_and_stale
    are passed to it; never a blind update of everything
  - our edits to a forked skill are three-way merged back onto the new
    upstream (base = the file in the locked skillFolderHash tree); a
    conflict leaves markers in the file, and with no base our copy is saved
    beside upstream's as <file>.ours
  - a skill whose upstream path is gone is never passed to the CLI; it needs
    a decision: keep it as a local original (drop its lock entry) or delete it
  - afterwards, any change to a skill that was not being updated — local
    original or just not on the list — is restored from HEAD and fails
    the run, as does any new path outside skills/ (a nested install) or any
    change to another skill's lock entry

The store's skills/ and .skill-lock.json must be clean before a run, so HEAD
is always a safe restore point. Nothing is committed: review, then commit.

Requires `gh` (authenticated), `git`, and `npx`.

Usage:
  update-skills.py                   update every stale locked skill
  update-skills.py <name>...         consider the named skills only
  update-skills.py --dry-run [...]   print the plan and the exact command;
                                     change nothing

Exit 0 when everything updated cleanly with nothing left to decide; 1 when
operator action is needed (merge conflicts, saved .ours files, path_gone
skills, unexpected verdicts, restored or stray changes, a CLI failure); 2 for
usage and preflight errors.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_freshness as sf  # noqa: E402

SKILLS_CLI = "skills@1.7.0"
STORE = sf.STORE
SKILLS = sf.SKILLS
LOCK = sf.LOCK
EXPECTED_AFTER = ("in_sync", "forked")


def die(msg):
    print(f"update-skills: {msg}", file=sys.stderr)
    sys.exit(2)


# ------------------------------------------------------------------ pure core


def cli_command(names):
    """The one CLI invocation. No names would mean update everything."""
    if not names:
        raise ValueError("refusing to run `skills update` with no names")
    return ["npx", "-y", SKILLS_CLI, "update", "-g", *names]


@dataclass
class Plan:
    update: list = field(default_factory=list)
    forks: dict = field(default_factory=dict)
    decisions: list = field(default_factory=list)


def make_plan(states):
    """Which skills go to the CLI, whose edits to re-apply, which need a call."""
    plan = Plan()
    for s in states:
        if s.verdict in ("stale", "forked_and_stale"):
            plan.update.append(s.name)
            if s.verdict == "forked_and_stale":
                plan.forks[s.name] = list(s.forked)
        elif s.verdict == "path_gone":
            plan.decisions.append(s.name)
    return plan


def base_blob(locked_tree, file):
    """A forked file's merge base: its blob in the upstream folder we locked.

    The lock's skillFolderHash is the tree upstream had when we last
    installed, so it holds exactly the version our edits started from.
    """
    return locked_tree.get(file)


@dataclass
class ForkResult:
    skill: str
    file: str
    status: str  # reapplied | conflict | error | ours_saved | kept_ours

    @property
    def path(self):
        return f"skills/{self.skill}/{self.file}"

    @property
    def saved(self):
        return self.path + ".ours" if self.status == "ours_saved" else None

    @property
    def needs_operator(self):
        return self.status in ("conflict", "error", "ours_saved")

    def describe(self):
        return {
            "reapplied": f"fork re-applied: {self.path}",
            "conflict": f"MERGE CONFLICT, markers left in {self.path}",
            "error": f"git merge-file failed on {self.path}; ours left as is",
            "ours_saved": f"no merge base; upstream kept in {self.path}, "
                          f"ours saved as {self.saved}",
            "kept_ours": f"upstream has no {self.file}; kept ours at "
                         f"{self.path}",
        }[self.status]


def resolve_fork(skill, file, base_found, upstream_present, merge_rc):
    """What happened to one forked file, from the facts of the merge."""
    if not upstream_present:
        status = "kept_ours"
    elif not base_found:
        status = "ours_saved"
    elif merge_rc == 0:
        status = "reapplied"
    elif merge_rc is not None and 0 < merge_rc < 128:
        status = "conflict"
    else:
        status = "error"
    return ForkResult(skill, file, status)


def parse_porcelain(out):
    """`git status --porcelain -z --no-renames` -> path -> XY status."""
    return {entry[3:]: entry[:2] for entry in out.split("\0")
            if len(entry) > 3}


def nested_install(before, after):
    """New paths outside skills/ and the lock: the CLI installed into the store."""
    return sorted(p for p in after.keys() - before.keys()
                  if not p.startswith("skills/") and p != ".skill-lock.json")


def new_untracked(before, after):
    """Untracked paths that were not there before. Modified files are not new."""
    return sorted(p for p, xy in after.items()
                  if xy == "??" and p not in before)


def touched_skills(paths):
    return {p.split("/")[1] for p in paths
            if p.startswith("skills/") and p.count("/") >= 2}


def violations(touched, update, protected):
    """Skills that changed but must not have: name -> why."""
    out = {}
    for name in sorted(touched - set(update)):
        out[name] = protected.get(name, "not in the update list")
    return out


def lock_drift(before, after, update):
    """Lock entries other than the updated skills' that changed at all."""
    names = (before.keys() | after.keys()) - set(update)
    return sorted(n for n in names if before.get(n) != after.get(n))


def unexpected_verdicts(states):
    return {s.name: s.verdict for s in states
            if s.verdict not in EXPECTED_AFTER}


def final_exit(problems):
    return 1 if problems else 0


# ------------------------------------------------------------------ io layer


def run(*args, cwd=STORE, check=True):
    proc = subprocess.run(list(args), cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        die(f"{' '.join(args[:3])} failed: {proc.stderr.strip()}")
    return proc


def git(*args, check=True):
    return run("git", *args, check=check)


def porcelain(*paths):
    out = git("status", "--porcelain", "-z", "--no-renames", "-uall",
              "--", *paths).stdout
    return parse_porcelain(out)


def preflight():
    if not shutil.which("npx"):
        die("npx not found on PATH")
    if git("rev-parse", "--show-toplevel", check=False).returncode != 0:
        die(f"{STORE} is not a git repository")
    dirty = porcelain("skills", ".skill-lock.json")
    if dirty:
        die("skills/ or .skill-lock.json has uncommitted changes; commit or "
            "stash them first so HEAD is a safe restore point:\n  "
            + "\n  ".join(sorted(dirty)))
    if run("gh", "auth", "status", check=False).returncode != 0:
        die("`gh auth status` failed; run `gh auth login`")


def protected_skills(lock):
    """Store skills the CLI must never touch: name -> why."""
    return {
        d.name: "local original"
        for d in sorted(SKILLS.iterdir())
        if d.is_dir() and d.name not in lock
    }


def find_bases(plan, states, lock):
    """skill -> file -> merge-base blob or None, for every forked file to update.

    Reads the locked upstream tree, so it must run before the CLI rewrites
    the lock.
    """
    repos = {s.name: s.repo for s in states}
    bases = {}
    for skill, files in plan.forks.items():
        locked = sf.tree_at(repos[skill], lock[skill]["skillFolderHash"])
        bases[skill] = {f: base_blob(locked, f) for f in files}
    return bases


def fetch_blob(repo, sha):
    """Raw bytes of an upstream blob; it need not be in our object store."""
    proc = subprocess.run(["gh", "api", f"repos/{repo}/git/blobs/{sha}",
                           "-H", "Accept: application/vnd.github.raw"],
                          capture_output=True)
    if proc.returncode != 0:
        die(f"could not fetch upstream blob {sha} from {repo}: "
            f"{proc.stderr.decode().strip()}")
    return proc.stdout


def snapshot(plan, states, bases, tmp):
    """Before the CLI runs: copy ours aside and fetch each merge base."""
    repos = {s.name: s.repo for s in states}
    for skill, files in plan.forks.items():
        for f in files:
            dst = tmp / "ours" / skill / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SKILLS / skill / f, dst)
            if bases[skill][f] is not None:
                base = tmp / "base" / skill / f
                base.parent.mkdir(parents=True, exist_ok=True)
                base.write_bytes(fetch_blob(repos[skill], bases[skill][f]))


def reapply(plan, bases, tmp):
    results = []
    for skill, files in plan.forks.items():
        for f in files:
            ours = tmp / "ours" / skill / f
            target = SKILLS / skill / f
            base = bases[skill][f]
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ours, target)
                results.append(resolve_fork(skill, f, base is not None,
                                            False, None))
                continue
            if base is None:
                shutil.copy2(ours, target.with_name(target.name + ".ours"))
                results.append(resolve_fork(skill, f, False, True, None))
                continue
            base_copy = tmp / "base" / skill / f
            merged = subprocess.run(
                ["git", "merge-file", "-p", "-L", "ours", "-L", "base",
                 "-L", "upstream", str(ours), str(base_copy), str(target)],
                cwd=STORE, capture_output=True)
            result = resolve_fork(skill, f, True, True, merged.returncode)
            if result.status in ("reapplied", "conflict"):
                target.write_bytes(merged.stdout)
            else:
                shutil.copy2(ours, target)
            results.append(result)
    return results


def restore(name):
    """Put a skill dir back exactly as HEAD has it. Safe: preflight was clean."""
    git("checkout", "HEAD", "--", f"skills/{name}", check=False)
    git("clean", "-fdq", "--", f"skills/{name}", check=False)


# ---------------------------------------------------------------------- main


def print_plan(plan, states, bases, lock):
    for s in states:
        if s.name in plan.update:
            action = "update"
        elif s.verdict == "path_gone":
            action = "DECIDE"
        else:
            action = "skip"
        print(f"{action:>8}  {s.name:32} {sf.LABEL[s.verdict]}")
        if s.verdict == "path_gone":
            print(f"{'':10}upstream no longer has {s.prefix or '(repo root)'}; "
                  f"never passed to the CLI. Keep as a local original "
                  f"(drop its lock entry) or delete it")
        for f in plan.forks.get(s.name, []):
            base = bases[s.name][f]
            if base:
                print(f"{'':10}fork {f}: merge base blob {base[:10]} in locked "
                      f"tree {lock[s.name]['skillFolderHash'][:10]}; "
                      f"re-applied by 3-way merge")
            else:
                print(f"{'':10}fork {f}: no merge base; ours will be saved "
                      f"as {f}.ours beside upstream's")


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    names = [a for a in args if a != "--dry-run"]
    bad = [a for a in names if a.startswith("-")]
    if bad:
        die(f"unknown option: {bad[0]}\nusage: update-skills.py "
            "[--dry-run] [names...]")

    preflight()
    lock_before = sf.load_lock()
    unknown = [n for n in names if n not in lock_before]
    if unknown:
        die(f"not in the lock file: {', '.join(unknown)}")
    selected = names or sorted(lock_before)

    print(f"classifying {len(selected)} skills against upstream...")
    states = list(sf.classify(selected, lock_before))
    plan = make_plan(states)
    bases = find_bases(plan, states, lock_before)

    print()
    print_plan(plan, states, bases, lock_before)
    print()
    if plan.update:
        print("command (cwd ~):  " + " ".join(cli_command(plan.update)))
    else:
        print("nothing to update")

    problems = [f"path_gone, needs a decision: {n}" for n in plan.decisions]
    if dry or not plan.update:
        if dry:
            print("\ndry run: nothing changed")
        for p in problems:
            print(f"  ! {p}")
        sys.exit(final_exit(problems))

    protected = protected_skills(lock_before)
    before = porcelain()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        snapshot(plan, states, bases, tmp)
        print()
        cli = subprocess.run(cli_command(plan.update), cwd=Path.home(),
                             stdin=subprocess.DEVNULL)
        if cli.returncode != 0:
            problems.append(f"`{SKILLS_CLI} update` exited {cli.returncode}")
        forks = reapply(plan, bases, tmp)

    print("\n--- postflight")
    for r in forks:
        print(f"  {r.describe()}")
        if r.needs_operator:
            problems.append(r.describe())

    after = porcelain()
    for p in nested_install(before, after):
        problems.append(f"nested install? new path outside skills/: {p}")

    for name, why in violations(touched_skills(after), plan.update,
                                protected).items():
        restore(name)
        problems.append(f"{name} ({why}) changed; restored from HEAD")

    lock_after = sf.load_lock()
    for name in lock_drift(lock_before, lock_after, plan.update):
        problems.append(f"lock entry for {name} changed though it was not "
                        "updated; review .skill-lock.json")

    recheck = [n for n in plan.update if n in lock_after]
    gone = [n for n in plan.update if n not in lock_after]
    for n in gone:
        problems.append(f"{n} vanished from the lock during the update")
    for name, v in unexpected_verdicts(
            list(sf.classify(recheck, lock_after))).items():
        problems.append(f"{name} is {v} after updating; expected "
                        "in sync or forked")

    print()
    print(git("diff", "--stat", "--", "skills", ".skill-lock.json").stdout)
    for p in new_untracked(before, after):
        print(f"  new: {p}")

    if problems:
        print("\nneeds you:")
        for p in problems:
            print(f"  ! {p}")
    print("\nReview with `git diff -- skills .skill-lock.json`, then commit.")
    sys.exit(final_exit(problems))


if __name__ == "__main__":
    main()
