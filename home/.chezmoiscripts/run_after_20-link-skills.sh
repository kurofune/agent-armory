#!/usr/bin/env bash
# Reconcile every enabled harness's skills directory against ~/.agents/skills.
#
# Deliberately `run_` (every apply) rather than `run_onchange_`: the inputs
# (harnesses.toml, the skills directory listing) live OUTSIDE chezmoi's source
# root, so the usual "hash the inputs into a comment" trick does not apply.
# The reconcile is a few dozen lstat calls and is idempotent, so always running
# it is cheaper than the plumbing needed to decide whether to.
#
# `run_after_`, NOT plain `run_`, and that prefix is load-bearing. `.chezmoiscripts`
# sorts before `dot_claude`/`dot_codex`, so a plain `run_` script executes before
# chezmoi has created those directories. On a fresh machine both harness homes are
# still absent at that point, the loop below takes its "harness absent, skipping"
# branch for every harness, and apply exits 0 having linked NOTHING. It took two
# applies to get any skills, and the first one reported success — a silent failure
# of exactly the kind the symlink law warns about.
set -euo pipefail

STORE="${HOME}/.agents"
REGISTRY="${STORE}/harnesses.toml"

[ -f "${REGISTRY}" ] || { echo "link-skills: no ${REGISTRY}; nothing to do"; exit 0; }

python3 - "${STORE}" "${REGISTRY}" <<'PY'
import os, sys, tomllib

store, registry = sys.argv[1], sys.argv[2]
skills_root = os.path.join(store, "skills")

with open(registry, "rb") as fh:
    harnesses = tomllib.load(fh)

available = sorted(
    d for d in os.listdir(skills_root)
    if os.path.isdir(os.path.join(skills_root, d)) and not d.startswith(".")
)

for name, cfg in harnesses.items():
    if not cfg.get("enabled", False):
        continue

    home = os.path.expanduser(cfg["home"])
    if not os.path.isdir(home):
        print(f"link-skills: {name}: {home} absent, skipping")
        continue

    link_dir = os.path.join(home, cfg.get("skills_dir", "skills"))
    os.makedirs(link_dir, exist_ok=True)

    wanted = available if cfg.get("skills", "*") == "*" else list(cfg["skills"])
    missing = [s for s in wanted if s not in available]
    if missing:
        sys.exit(f"link-skills: {name}: not in store: {', '.join(missing)}")

    created = relinked = pruned = 0

    for skill in wanted:
        link = os.path.join(link_dir, skill)
        # Relative, computed from actual depth — this is what makes adding a
        # harness at any nesting level a data-only change.
        target = os.path.relpath(os.path.join(skills_root, skill), link_dir)

        if os.path.islink(link):
            if os.readlink(link) == target:
                continue
            os.unlink(link)
            relinked += 1
        elif os.path.exists(link):
            # A real directory here is someone's committed skill, not ours.
            print(f"link-skills: {name}: {link} is a real path, leaving alone")
            continue
        else:
            created += 1
        os.symlink(target, link)

    # Prune only links that point into our store and no longer resolve —
    # never touch links belonging to something else.
    for entry in os.listdir(link_dir):
        link = os.path.join(link_dir, entry)
        if not os.path.islink(link):
            continue
        resolved = os.path.realpath(link)
        if resolved.startswith(skills_root + os.sep) and not os.path.exists(resolved):
            os.unlink(link)
            pruned += 1

    print(f"link-skills: {name}: {len(wanted)} skills "
          f"(+{created} new, ~{relinked} repointed, -{pruned} stale)")
PY
