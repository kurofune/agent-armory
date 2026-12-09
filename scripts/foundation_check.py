#!/usr/bin/env python3
"""Check every active repo against the agent foundation; print each gap.

A repo is active when it has a commit in the last 60 days. Repos under an
`_Archive` folder, linked worktrees (`.git` is a file) and repos nested
inside another repo's tree (third-party clones) are skipped. For each active repo:

    beads     `.beads/` exists
    profile   bd `agent.profile` is team-maintainer and `no-git-ops` is false
    claude    `.claude/settings.json` runs `bd prime` at SessionStart
    codex     `.codex/hooks.json` runs a bd hook at SessionStart, and Codex
              trusts every handler in it (the trusted_hash in
              ~/.codex/config.toml matches the handler, at this path)
    antigravity `.agents/hooks.json` runs `bd prime` at SessionStart (the app,
              T3 Code and `agy` read it; T3 Code ignores the global hooks file)
    remote    git has a remote; bd has a Dolt remote
    memory    no Claude memory files for the repo (bd is the memory bank)
    rules     every `.claude/rules/*.md` is path-scoped (`paths:`)
    export    `.beads/issues.jsonl` is not tracked in git and bd `export.auto` is
              off: the JSONL export drifts from Dolt; the Dolt remote is the backup
    leftovers what plain `bd init` writes: a CLAUDE.md beyond `@AGENTS.md`, a bd
              block in AGENTS.md, bd's Cursor files (`bd init` runs bd-adopt now)
    store     ~/.agents only: home_audit.py's unmanaged harness files and
              duplicate skills
    prime     ~/.agents only: `bd prime` prints harness/beads/PRIME.md (the
              global template every repo without its own .beads/PRIME.md gets)

    scripts/foundation_check.py            # ~/Projects and ~/.agents
    scripts/foundation_check.py --all      # print passing repos too

Exits 1 when any active repo has a gap.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import home_audit

ACTIVE_DAYS = 60
CODEX_EVENTS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "SessionStart": "session_start",
    "UserPromptSubmit": "user_prompt_submit",
    "Stop": "stop",
    "PreCompact": "pre_compact",
    "PostCompact": "post_compact",
}


def find_repos(home):
    """Git repos at ~/.agents, ~/Projects/* and ~/Projects/*/*, minus archives and nested clones."""
    found = [home / ".agents"] if (home / ".agents/.git").exists() else []
    projects = home / "Projects"
    for pattern in ("*/.git", "*/*/.git"):
        for git in sorted(projects.glob(pattern)):
            if not git.is_dir():
                continue
            repo = git.parent
            if "_Archive" in repo.relative_to(projects).parts:
                continue
            if any((p / ".git").exists() for p in repo.parents if p != projects and projects in p.parents):
                continue
            found.append(repo)
    return found


def last_commit_age_days(repo):
    out = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct"], capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return (time.time() - int(out.stdout.strip())) / 86400


def bd_config(repo):
    """agent.profile and no-git-ops from .beads/config.yaml (flat two-level YAML)."""
    text = (repo / ".beads/config.yaml").read_text() if (repo / ".beads/config.yaml").exists() else ""
    profile = re.search(r"^agent:\s*\n(?:\s+.*\n)*?\s+profile:\s*\"?([\w-]+)", text, re.M)
    no_git_ops = re.search(r"^no-git-ops:\s*\"?(\w+)", text, re.M)
    return (profile.group(1) if profile else None, no_git_ops.group(1) if no_git_ops else None)


def beads_export_gaps(repo):
    """The JSONL export kept in git or switched on; Dolt and its remote hold the issues."""
    gaps = []
    tracked = subprocess.run(["git", "-C", str(repo), "ls-files", ".beads/issues.jsonl"],
                             capture_output=True, text=True).stdout.strip()
    if tracked:
        gaps.append("export: .beads/issues.jsonl is tracked in git (it drifts from Dolt; fix: `bd init` here)")
    text = (repo / ".beads/config.yaml").read_text() if (repo / ".beads/config.yaml").exists() else ""
    if re.search(r"^export:[ \t]*\n(?:[ \t]+.*\n)*?[ \t]+auto:[ \t]*\"?true|^export\.auto:[ \t]*\"?true", text, re.M):
        gaps.append("export: export.auto is on (fix: `bd init` here)")
    return gaps


def load_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def commands(hooks, event):
    for group in hooks.get(event, []):
        for h in group.get("hooks", []):
            yield h.get("command", "")


def claude_runs_bd_prime(repo, home=None):
    hooks = load_json(repo / ".claude/settings.json").get("hooks", {})
    if any(c.startswith("bd prime") for c in commands(hooks, "SessionStart")):
        return True
    local_hooks = load_json(repo / ".claude/settings.local.json").get("hooks", {})
    if any(c.startswith("bd prime") for c in commands(local_hooks, "SessionStart")):
        return True
    if home is not None:
        global_hooks = load_json(home / ".claude/settings.json").get("hooks", {})
        if any(c.startswith("bd prime") for c in commands(global_hooks, "SessionStart")):
            return True
    return False


def is_local_only_beads(repo):
    text = (repo / ".beads/config.yaml").read_text() if (repo / ".beads/config.yaml").exists() else ""
    return bool(re.search(r"^dolt:[ \t]*\n(?:[ \t]+.*\n)*?[ \t]+local-only:[ \t]*\"?true|^dolt\.local-only:[ \t]*\"?true", text, re.M))


def antigravity_runs_bd_prime(repo):
    """Antigravity names each hook and lists SessionStart handlers flat, with no matcher group."""
    specs = load_json(repo / ".agents/hooks.json").values()
    return any(
        ("bd prime" in h.get("command", "") or "armory beads prime-hook" in h.get("command", ""))
        for spec in specs
        if spec.get("enabled", True)
        for h in spec.get("SessionStart", [])
    )


def codex_hook_hash(event, group, handler):
    """Codex's trusted_hash: sha256 of compact key-sorted {event_name, matcher?, hooks: [handler]}."""
    h = {"type": "command", "command": handler.get("command", ""),
         "timeout": max(handler.get("timeout", 600), 1), "async": handler.get("async", False)}
    if "statusMessage" in handler:
        h["statusMessage"] = handler["statusMessage"]
    limit = handler.get("additionalContextLimit")
    if limit is not None and limit != 2500:
        h["additionalContextLimit"] = limit
    ident = {"event_name": event, "hooks": [h]}
    if "matcher" in group:
        ident["matcher"] = group["matcher"]
    blob = json.dumps(ident, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


def codex_untrusted(hooks_path, state):
    """Handlers in hooks_path whose trusted_hash is missing or stale; [] when all are trusted."""
    hooks = load_json(hooks_path).get("hooks", {})
    bad = []
    for event, groups in hooks.items():
        snake = CODEX_EVENTS.get(event, event)
        for gi, group in enumerate(groups):
            for hi, handler in enumerate(group.get("hooks", [])):
                key = f"{hooks_path}:{snake}:{gi}:{hi}"
                if state.get(key, {}).get("trusted_hash") != codex_hook_hash(snake, group, handler):
                    bad.append(f"{event}[{gi}]")
    return bad


def dolt_remotes(repo):
    out = subprocess.run(["bd", "dolt", "remote", "list"], cwd=repo, capture_output=True, text=True, timeout=60)
    return out.returncode == 0 and "No remotes" not in out.stdout and bool(out.stdout.strip())


def memory_dir(home, repo):
    return home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo)) / "memory"


def unscoped_rules(repo):
    bad = []
    for rule in sorted((repo / ".claude/rules").glob("*.md")):
        head = rule.read_text().split("\n---", 1)[0]
        if not (rule.read_text().startswith("---") and re.search(r"^paths:", head, re.M)):
            bad.append(rule.name)
    return bad


def plain_init_leftovers(repo):
    """What a plain `bd init` or `bd setup` writes that bd-adopt does not: bd prime already carries it."""
    gaps = []
    claude_md = repo / "CLAUDE.md"
    if claude_md.exists() and claude_md.read_text().strip() != "@AGENTS.md":
        gaps.append("claude-md: CLAUDE.md is more than `@AGENTS.md`")
    agents_md = repo / "AGENTS.md"
    if agents_md.exists() and "<!-- BEGIN BEADS" in agents_md.read_text():
        gaps.append("agents-md: AGENTS.md carries a bd-generated block (bd prime loads it already)")
    cursor = [p.name for p in (repo / ".cursor/rules/beads.mdc", repo / ".cursor/hooks.json") if p.exists()]
    if cursor:
        gaps.append(f"cursor: bd-generated Cursor files: {', '.join(cursor)}")
    return gaps


def bd_prime_text(store):
    return subprocess.run(["bd", "prime", "--no-memories"], cwd=store, capture_output=True, text=True, timeout=60).stdout


def prime_gaps(store, prime_text=bd_prime_text):
    template = store / "harness/beads/PRIME.md"
    if not template.exists():
        return ["prime: no harness/beads/PRIME.md in the store"]
    if prime_text(store) != template.read_text():
        return ["prime: `bd prime` does not print harness/beads/PRIME.md (fix: `armory apply`)"]
    return []


def check(repo, home, codex_state, has_dolt_remote=dolt_remotes, managed=home_audit.armory_targets,
          prime_text=bd_prime_text):
    """Gaps for one repo, as short strings."""
    gaps = []
    beads = (repo / ".beads").is_dir()
    if not beads:
        gaps.append("beads: no .beads/")
    else:
        profile, no_git_ops = bd_config(repo)
        if profile != "team-maintainer" or no_git_ops != "false":
            gaps.append(f"profile: agent.profile={profile} no-git-ops={no_git_ops}")
        if not claude_runs_bd_prime(repo, home):
            gaps.append("claude: no `bd prime` SessionStart hook")
        hooks_path = repo / ".codex/hooks.json"
        codex_cmds = list(commands(load_json(hooks_path).get("hooks", {}), "SessionStart"))
        global_codex_cmds = list(commands(load_json(home / ".codex/hooks.json").get("hooks", {}), "SessionStart"))
        if any(c.startswith("bd ") for c in codex_cmds):
            bad = codex_untrusted(hooks_path, codex_state)
            if bad:
                gaps.append(f"codex: untrusted {', '.join(bad)} (run /hooks in Codex here)")
        elif not any(c.startswith("bd ") for c in global_codex_cmds):
            gaps.append("codex: no bd SessionStart hook")
        if not antigravity_runs_bd_prime(repo):
            gaps.append("antigravity: no `bd prime` SessionStart hook in .agents/hooks.json (fix: `armory beads team` here)")
        if not is_local_only_beads(repo) and not has_dolt_remote(repo):
            gaps.append("remote: no Dolt remote")
        gaps.extend(beads_export_gaps(repo))
    if not subprocess.run(["git", "-C", str(repo), "remote"], capture_output=True, text=True).stdout.strip():
        gaps.append("remote: no git remote")
    mem = memory_dir(home, repo)
    if mem.is_dir() and any(mem.iterdir()):
        gaps.append(f"memory: {len(list(mem.iterdir()))} Claude memory files in {mem}")
    gaps.extend(plain_init_leftovers(repo))
    bad_rules = unscoped_rules(repo)
    if bad_rules:
        gaps.append(f"rules: not path-scoped: {', '.join(bad_rules)}")
    if repo == home / ".agents":
        gaps.extend(home_audit.audit(home, repo, managed()))
        gaps.extend(prime_gaps(repo, prime_text))
    return gaps


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--home", type=Path, default=Path.home())
    ap.add_argument("--all", action="store_true", help="print passing and inactive repos too")
    args = ap.parse_args(argv)

    try:
        codex_state = tomllib.loads((args.home / ".codex/config.toml").read_text()).get("hooks", {}).get("state", {})
    except (OSError, tomllib.TOMLDecodeError):
        codex_state = {}

    failed = 0
    for repo in find_repos(args.home):
        age = last_commit_age_days(repo)
        if age is None or age > ACTIVE_DAYS:
            if args.all:
                print(f"--   {repo}  (inactive)")
            continue
        gaps = check(repo, args.home, codex_state)
        if gaps:
            failed += 1
            print(f"GAP  {repo}")
            for g in gaps:
                print(f"       {g}")
        elif args.all:
            print(f"ok   {repo}")
    print(f"\n{failed} active repo(s) with gaps")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
