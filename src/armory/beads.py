"""Simple, safe Beads repo setup (`armory beads team|local`) and cross-platform Antigravity prime hook."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from armory.paths import current_os, resolve_home

LOCAL_PRIME_MD = """\
# Beads (Local-Only Mode)

Beads (`bd`) tracks your personal work locally in this repo; TodoWrite, TaskCreate and markdown checklists are not used.

- **STRICT LOCAL-ONLY RULES:**
  - **NEVER** run `bd dolt push` or `bd sync` (`dolt.local-only=true` is set; beads stay strictly local).
  - **NEVER** include local bead IDs in git commit messages, branch names, or PR descriptions.
  - **NEVER** `git add` `.beads/` or local hook files.
- **Find work:** `bd ready`, `bd list --status=in_progress`, `bd show <id>`.
- **Start:** claim before editing with `bd update <id> --claim`. With no bead yet:
  `bd create --title="…" --description="…" --type=task|bug|feature --priority=2` (0 critical to 4 backlog).
- **Finish:** verify, commit by path (omit bead IDs from commit subjects), then `bd close <id>`.
- **Facts:** keep shared repo facts in docs beside code; use `bd remember --key <key> "…"` for personal session notes.
- **Edit a bead** with `bd update <id> --title/--description/--notes`; `bd edit` opens an editor and hangs.
- Anything else: `bd <command> --help`.
"""

CLAUDE_HOOK = {"matcher": "", "hooks": [{"type": "command", "command": "bd prime --hook-json"}]}
CODEX_HOOKS = {
    "SessionStart": {
        "matcher": "startup|resume|clear",
        "hooks": [{"type": "command", "command": "bd codex-hook SessionStart", "statusMessage": "Loading Beads context"}],
    },
    "UserPromptSubmit": {
        "hooks": [{"type": "command", "command": "bd codex-hook UserPromptSubmit", "statusMessage": "Refreshing Beads context"}],
    },
    "PreCompact": {
        "matcher": "manual|auto",
        "hooks": [{"type": "command", "command": "bd codex-hook PreCompact", "statusMessage": "Checking Beads context"}],
    },
    "PostCompact": {
        "matcher": "manual|auto",
        "hooks": [{"type": "command", "command": "bd codex-hook PostCompact", "statusMessage": "Scheduling Beads context refresh"}],
    },
}
ANTIGRAVITY_HOOK_NAME = "beads-prime"
ANTIGRAVITY_HOOK = {"SessionStart": [{"type": "command", "command": "armory beads prime-hook", "timeout": 10}]}
PREFLIGHT_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/settings.json",
    ".codex",
    ".agents",
    ".cursor",
    ".gitignore",
)


def _find_bd() -> str | None:
    if "BD_REAL" in os.environ:
        val = os.environ["BD_REAL"].strip()
        return val if val and Path(val).exists() else None
    found = shutil.which("bd")
    if found:
        return found
    if current_os() != "windows":
        extra = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin")])
        return shutil.which("bd", path=extra)
    return None


def _run(*cmd: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and out.returncode != 0:
        raise RuntimeError(f"`{' '.join(cmd)}` failed:\n{out.stderr.strip() or out.stdout.strip()}")
    return out


def _repo_root() -> Path:
    res = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError("not inside a git repo; run `git init` first")
    return Path(res.stdout.strip())


def _git_common_dir(repo: Path) -> Path:
    raw = _run("git", "rev-parse", "--git-common-dir", cwd=repo).stdout.strip()
    p = Path(raw)
    return p if p.is_absolute() else (repo / p).resolve()


def _head(repo: Path) -> str | None:
    res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True)
    return res.stdout.strip() if res.returncode == 0 else None


def _is_tracked(repo: Path, rel: str) -> bool:
    return bool(_run("git", "ls-files", rel, cwd=repo).stdout.strip())


def _ensure_exclude(repo: Path, patterns: list[str]) -> None:
    exclude = _git_common_dir(repo) / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    missing = [p for p in patterns if p not in lines]
    if missing:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(["# Added by armory beads", *missing])
        exclude.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _remove_exclude(repo: Path, patterns: set[str]) -> None:
    exclude = _git_common_dir(repo) / "info" / "exclude"
    if not exclude.is_file():
        return
    lines = exclude.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if line.strip() not in patterns]
    if kept != lines:
        exclude.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8", newline="\n")


def _has_command(hooks: dict, event: str, prefix: str) -> bool:
    return any(
        h.get("command", "").startswith(prefix)
        for group in hooks.get(event, [])
        for h in group.get("hooks", [])
    )


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def _add_claude_hook(path: Path) -> bool:
    data = _read_json(path)
    hooks = data.setdefault("hooks", {})
    if _has_command(hooks, "SessionStart", "bd prime"):
        return False
    hooks.setdefault("SessionStart", []).append(CLAUDE_HOOK)
    _write_json(path, data)
    return True


def _add_codex_hooks(path: Path) -> bool:
    data = _read_json(path)
    hooks = data.setdefault("hooks", {})
    added = False
    for event, group in CODEX_HOOKS.items():
        if not _has_command(hooks, event, "bd "):
            hooks.setdefault(event, []).append(group)
            added = True
    if added:
        _write_json(path, data)
    return added


def _add_antigravity_hook(path: Path) -> bool:
    data = _read_json(path)
    other_primes = any(
        ("bd prime" in h.get("command", "") or "armory beads prime-hook" in h.get("command", ""))
        for name, spec in data.items()
        if name != ANTIGRAVITY_HOOK_NAME and isinstance(spec, dict) and spec.get("enabled", True)
        for h in spec.get("SessionStart", [])
    )
    ours = data.get(ANTIGRAVITY_HOOK_NAME, {})
    if other_primes or ours.get("SessionStart") == ANTIGRAVITY_HOOK["SessionStart"]:
        return False
    data[ANTIGRAVITY_HOOK_NAME] = {**ours, **ANTIGRAVITY_HOOK}
    _write_json(path, data)
    return True


def _disable_jsonl_export(bd: str, repo: Path) -> bool:
    changed = False
    if _run(bd, "config", "get", "export.auto", cwd=repo, check=False).stdout.strip() != "false":
        _run(bd, "config", "set", "export.auto", "false", cwd=repo)
        changed = True
    ignore = repo / ".beads" / ".gitignore"
    if ignore.parent.is_dir():
        lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.is_file() else []
        missing = [p for p in ("issues.jsonl", "export-state.json") if p not in lines]
        if missing:
            ignore.write_text(
                "\n".join(lines + ["# JSONL export drifts from Dolt; Dolt remote is the backup", *missing]) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            changed = True
    if _is_tracked(repo, ".beads/issues.jsonl"):
        _run("git", "rm", "-q", "--cached", ".beads/issues.jsonl", cwd=repo)
        changed = True
    return changed


def _team_preflight(repo: Path) -> tuple[list[str], str | None]:
    errors: list[str] = []
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode != 0:
        errors.append("staged git changes present; commit or unstage them before `armory beads team`")
    status_lines = _run("git", "status", "--porcelain", "--untracked-files=all", "--", *PREFLIGHT_PATHS, cwd=repo).stdout.splitlines()
    if status_lines:
        paths = [line[3:].strip() for line in status_lines]
        errors.append(f"uncommitted or untracked files `bd init` may touch or stage: {', '.join(paths)}")
    if (repo / ".beads").is_dir():
        beads_status = _run("git", "status", "--porcelain", "--untracked-files=all", "--", ".beads", cwd=repo).stdout.splitlines()
        if beads_status:
            paths = [line[3:].strip() for line in beads_status]
            errors.append(f"uncommitted edits in `.beads/`: {', '.join(paths)}")
    hooks_path = _run("git", "config", "--get", "core.hooksPath", cwd=repo, check=False).stdout.strip()
    foreign_hooks = hooks_path if hooks_path and hooks_path != ".beads/hooks" else None
    return errors, foreign_hooks


def cmd_beads_team(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="armory beads team", description="Initialize shared team Beads in this git repo.")
    ap.add_argument("-p", "--prefix", help="issue prefix (default: folder name)")
    ap.add_argument("--commit-hooks", action="store_true", help="commit per-repo Claude/Codex/Antigravity hooks")
    ap.add_argument("--no-commit", action="store_true", help="leave changes uncommitted for manual review")
    args = ap.parse_args(argv)

    bd = _find_bd()
    if not bd:
        print("armory beads team: `bd` not found on PATH (run `armory doctor` for install command)", file=sys.stderr)
        return 1

    try:
        repo = _repo_root()
    except RuntimeError as exc:
        print(f"armory beads team: {exc}", file=sys.stderr)
        return 1

    errors, foreign_hooks = _team_preflight(repo)
    if errors:
        for err in errors:
            print(f"armory beads team: {err}", file=sys.stderr)
        return 1

    before = _head(repo)
    if (repo / ".beads").is_dir():
        print("beads: already initialized")
    else:
        init_cmd = [bd, "init", "--skip-agents", "--role", "maintainer", "--non-interactive"]
        if args.prefix:
            init_cmd += ["--prefix", args.prefix]
        if foreign_hooks:
            print(f"warning: core.hooksPath is already {foreign_hooks!r}; passing --skip-hooks to preserve it")
            init_cmd.append("--skip-hooks")
        try:
            _run(*init_cmd, cwd=repo)
        except RuntimeError as exc:
            print(f"armory beads team: {exc}", file=sys.stderr)
            return 1
        print("beads: initialized (maintainer, non-interactive, no AGENTS.md boilerplate)")

    init_commit = _head(repo) if _head(repo) != before else None
    print("jsonl export: " + ("disabled" if _disable_jsonl_export(bd, repo) else "already disabled"))

    if args.commit_hooks:
        _remove_exclude(repo, {".agents/hooks.json"})
        print("claude repo hook: " + ("added" if _add_claude_hook(repo / ".claude" / "settings.json") else "already present"))
        print("codex repo hooks: " + ("added" if _add_codex_hooks(repo / ".codex" / "hooks.json") else "already present"))
        print("antigravity repo hook: " + ("added" if _add_antigravity_hook(repo / ".agents" / "hooks.json") else "already present"))
    else:
        home = resolve_home()
        if (home / ".claude").is_dir():
            print("claude global hook: " + ("added" if _add_claude_hook(home / ".claude" / "settings.json") else "already present"))
        if (home / ".codex").is_dir():
            print("codex global hooks: " + ("added" if _add_codex_hooks(home / ".codex" / "hooks.json") else "already present"))
        if not _is_tracked(repo, ".agents/hooks.json"):
            _ensure_exclude(repo, [".agents/hooks.json"])
            print("antigravity local hook: " + ("added (excluded via .git/info/exclude)" if _add_antigravity_hook(repo / ".agents" / "hooks.json") else "already present"))
        else:
            print("antigravity hook: .agents/hooks.json is tracked; pass --commit-hooks to update it")

    if not args.no_commit:
        stage = [".beads/config.yaml", ".beads/.gitignore", ".gitignore"]
        if args.commit_hooks:
            stage += [".claude/settings.json", ".codex/hooks.json", ".agents/hooks.json"]
        existing = [p for p in stage if (repo / p).exists() and subprocess.run(["git", "check-ignore", "-q", p], cwd=repo).returncode != 0]
        if existing:
            _run("git", "add", "--", *existing, cwd=repo)
        staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode != 0
        if staged or init_commit:
            bead = json.loads(
                _run(
                    bd,
                    "create",
                    "Adopt beads for team workflow",
                    "-t",
                    "chore",
                    "-p",
                    "3",
                    "--description",
                    "Initialized shared team Beads via `armory beads team`.",
                    "--json",
                    cwd=repo,
                ).stdout
            )["id"]
            _run(bd, "update", bead, "--claim", "--status=in_progress", cwd=repo)
            msg = f"chore(beads): adopt team beads ({bead})"
            commit_cmd = ["git", "commit", "-q", "-m", msg]
            if init_commit:
                commit_cmd.insert(2, "--amend")
            _run(*commit_cmd, cwd=repo)
            _run(bd, "close", bead, "--reason", f"committed {(_head(repo) or '')[:8]}", cwd=repo)
            print(f"commit: {msg}")
        else:
            print("commit: nothing to commit")

    print("\nTeam onboarding: teammates cloning this repo run `bd bootstrap --yes` once, and sync with `bd sync`.")
    return 0


def cmd_beads_local(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="armory beads local",
        description="Initialize strictly local-only private Beads in a shared repo (zero git changes).",
    )
    ap.add_argument("-p", "--prefix", help="issue prefix (default: folder name)")
    args = ap.parse_args(argv)

    bd = _find_bd()
    if not bd:
        print("armory beads local: `bd` not found on PATH (run `armory doctor` for install command)", file=sys.stderr)
        return 1

    try:
        repo = _repo_root()
    except RuntimeError as exc:
        print(f"armory beads local: {exc}", file=sys.stderr)
        return 1

    if _is_tracked(repo, ".beads/"):
        print(
            "armory beads local: refusing to convert an existing tracked team `.beads/` repo to local-only.\n"
            "Use `bd bootstrap --yes` to join the team's Beads database instead.",
            file=sys.stderr,
        )
        return 1

    if (repo / ".beads").is_dir():
        print("beads: local .beads/ already exists; refreshing local-only guards")
    else:
        init_cmd = [
            bd,
            "init",
            "--stealth",
            "--skip-agents",
            "--skip-hooks",
            "--role",
            "maintainer",
            "--non-interactive",
            "--remote=",
        ]
        if args.prefix:
            init_cmd += ["--prefix", args.prefix]
        try:
            _run(*init_cmd, cwd=repo)
        except RuntimeError as exc:
            print(f"armory beads local: {exc}", file=sys.stderr)
            return 1
        print("beads: initialized in stealth mode (zero tracked files touched)")

    _run(bd, "config", "set", "dolt.local-only", "true", cwd=repo)
    _disable_jsonl_export(bd, repo)

    local_prime = repo / ".beads" / "PRIME.md"
    local_prime.write_text(LOCAL_PRIME_MD, encoding="utf-8", newline="\n")
    print("local prime: wrote .beads/PRIME.md (blocks pushes and private bead IDs in commits)")

    exclude_patterns = [".beads/", ".claude/settings.local.json"]
    if not _is_tracked(repo, ".agents/hooks.json"):
        exclude_patterns.append(".agents/hooks.json")
    _ensure_exclude(repo, exclude_patterns)

    if not _is_tracked(repo, ".claude/settings.local.json"):
        print("claude local hook: " + ("added" if _add_claude_hook(repo / ".claude" / "settings.local.json") else "already present"))
    home = resolve_home()
    if (home / ".codex").is_dir():
        print("codex global hooks: " + ("added" if _add_codex_hooks(home / ".codex" / "hooks.json") else "already present"))
    if not _is_tracked(repo, ".agents/hooks.json"):
        print("antigravity local hook: " + ("added" if _add_antigravity_hook(repo / ".agents" / "hooks.json") else "already present"))
    else:
        print("antigravity local hook: skipped (.agents/hooks.json is tracked in git; keeping git status clean)")

    print("\nLocal-only Beads ready. `git status` is untouched and `bd dolt push` / `bd sync` are disabled.")
    return 0


def cmd_beads_prime_hook(argv: list[str]) -> int:
    raw = sys.stdin.read().strip()
    event = json.loads(raw) if raw else {}
    root = event.get("rootConversationId") in (None, event.get("conversationId"))
    bd = _find_bd()
    text = ""
    if root and bd:
        res = subprocess.run([bd, "prime"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            text = res.stdout
    payload = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text.strip() else {}
    print(json.dumps(payload))
    return 0


def cmd_beads(store: Path, argv: list[str]) -> int:
    usage = (
        "Initialize Beads in the current git repo without interactive quizzes.\n\n"
        "    armory beads team [--prefix X] [--commit-hooks]   Shared repo + shared team Beads\n"
        "    armory beads local [--prefix X]                   Shared repo + private local-only Beads\n"
        "    armory beads prime-hook                           Cross-platform Antigravity SessionStart hook"
    )
    if not argv or argv[0] in ("-h", "--help"):
        print(usage)
        return 0 if argv else 1
    sub, rest = argv[0], argv[1:]
    if sub == "team":
        return cmd_beads_team(rest)
    if sub == "local":
        return cmd_beads_local(rest)
    if sub == "prime-hook":
        return cmd_beads_prime_hook(rest)
    print(f"armory beads: unknown subcommand {sub!r}; expected team, local, or prime-hook", file=sys.stderr)
    return 1
