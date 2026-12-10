"""Cross-platform CLI entry point for Agent Armory."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from armory.beads import cmd_beads
from armory.bundle import cmd_bundle, cmd_unbundle
from armory.deploy import apply_store, uninstall_store
from armory.doctor import run_doctor
from armory.migrate import migrate_backup
from armory.paths import current_os, expand_home, resolve_home, resolve_store
from armory.personal import load_personal_manifest

USAGE_BASE = """Manage ~/.agents — cross-platform agent rules, skills, bundles, and harness configs.

    armory apply [flags]       Deploy rules, skills, and Beads PRIME.md to installed harnesses
    armory diff [flags]        Preview what `armory apply` would change
    armory uninstall [flags]   Remove Armory-managed blocks and unmodified managed files
    armory migrate <backup>    Restore non-conflicting skills from a previous ~/.agents backup
    armory doctor              Check tools, store layout, and harness parity (read-only)
    armory beads team|local    Initialize shared team or private local-only Beads in a repo
    armory update [--system]   Update Armory skills and bundles (--system also runs brew/npm)
    armory bundle [name]       Attach a bundle's skills and MCP servers to the current git repo
    armory unbundle <name>     Remove a bundle's skills and MCP servers from the current git repo
    armory exec <script> [...] Run a Python script using Armory's own Python interpreter
    armory test [args...]      Run the ~/.agents pytest suite via uv
    armory publish [--push]    Export allowlisted public mirror (dry run without --push)"""

SKILLS_CLI = "skills@1.7.0"


def _parse_deploy_args(prog: str, argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog=prog)
    ap.add_argument("--harness", action="append", dest="harnesses", help="deploy to a specific harness (repeatable)")
    ap.add_argument("--all-harnesses", action="store_true", help="deploy to all enabled harnesses in harnesses.toml")
    ap.add_argument("--force", action="store_true", help="back up and replace modified/unmanaged files or seeds")
    ap.add_argument("--no-personal", action="store_true", help="skip private personal/ overlay even when present")
    ap.add_argument("--no-actions", action="store_true", help="skip post-apply actions (brewfile, marketplaces, bd)")
    return ap.parse_args(argv)


def _print_report(prefix: str, report) -> int:
    for line in report.changes:
        print(f"{prefix}: {line}")
    for line in report.warnings:
        print(f"{prefix}: {line}")
    for line in report.errors:
        print(f"{prefix}: ERROR: {line}", file=sys.stderr)
    if not report.changes and not report.warnings and not report.errors:
        print(f"{prefix}: up to date")
    return 1 if report.errors else 0


def cmd_apply(store: Path, argv: list[str], *, dry_run: bool = False) -> int:
    prog = "armory diff" if dry_run else "armory apply"
    args = _parse_deploy_args(prog, argv)
    report = apply_store(
        store,
        resolve_home(),
        dry_run=dry_run,
        force=args.force,
        harnesses_filter=args.harnesses,
        all_harnesses=args.all_harnesses,
        include_personal=not args.no_personal,
        run_actions=not args.no_actions,
    )
    return _print_report(prog, report)


def cmd_uninstall(store: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="armory uninstall")
    ap.add_argument("--dry-run", "-n", action="store_true", help="preview removals without changing files")
    ap.add_argument("--force", action="store_true", help="remove managed files even if edited")
    args = ap.parse_args(argv)
    report = uninstall_store(resolve_home(), dry_run=args.dry_run, force=args.force)
    return _print_report("armory uninstall", report)


def cmd_migrate(store: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="armory migrate",
        description="Copy non-conflicting skills from a previous ~/.agents backup into the Armory store.",
    )
    ap.add_argument("backup", help="path to the backed-up ~/.agents directory (e.g. ~/.agents.bak)")
    ap.add_argument("--dry-run", "-n", action="store_true", help="preview migration without copying files")
    args = ap.parse_args(argv)
    backup = expand_home(args.backup, resolve_home())
    report = migrate_backup(backup, store, dry_run=args.dry_run)
    for err in report.errors:
        print(f"armory migrate: ERROR: {err}", file=sys.stderr)
    if report.errors:
        return 1
    for name in report.restored:
        print(f"armory migrate: + restored skill {name} (excluded from git)")
    for name in report.collided:
        print(f"armory migrate: ! kept existing skill {name} (backup remains at {backup / 'skills' / name})")
    if report.left_in_backup:
        print(f"armory migrate: left in {backup}: {', '.join(report.left_in_backup)}")
    if not report.restored and not report.collided and not report.left_in_backup:
        print(f"armory migrate: nothing to migrate from {backup}")
    elif not report.collided and not report.left_in_backup:
        print(f"armory migrate: all skills migrated; you can remove {backup} once verified")
    return 0


def cmd_doctor(store: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="armory doctor")
    ap.add_argument("--harness", action="append", dest="harnesses", help="check specific harness(es)")
    ap.add_argument("--no-personal", action="store_true", help="ignore private personal/ overlay when checking")
    args = ap.parse_args(argv)
    oks, warnings, errors = run_doctor(
        store,
        resolve_home(),
        harnesses_filter=args.harnesses,
        include_personal=False if args.no_personal else None,
    )
    for line in oks:
        print(f"  ok   {line}")
    for line in warnings:
        print(f"  warn {line}")
    for line in errors:
        print(f"  FAIL {line}", file=sys.stderr)
    return 1 if errors else 0


def cmd_exec(store: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print("Run a Python script with Armory's interpreter.\n\n    armory exec <script> [args...]")
        return 0 if argv else 1
    script = expand_home(argv[0], resolve_home())
    if not script.is_file():
        print(f"armory exec: script not found: {script}", file=sys.stderr)
        return 1
    return subprocess.run([sys.executable, str(script), *argv[1:]]).returncode


def _bin(name: str) -> str:
    return shutil.which(name) or name


def update_steps(store: Path, include_system: bool = False) -> list[tuple[str, list[str], Path]]:
    plan: list[tuple[str, list[str], Path]] = [
        ("global skills", [sys.executable, str(store / "scripts" / "update-skills.py")], store)
    ]
    bundles = store / "bundles"
    if bundles.is_dir():
        npx = _bin("npx")
        for bundle in sorted(p for p in bundles.iterdir() if (p / "skills-lock.json").is_file()):
            plan.append((f"bundle {bundle.name}", [npx, "-y", SKILLS_CLI, "update", "-p", "-y"], bundle))
    plan.append(("upstream paths", [sys.executable, str(store / "scripts" / "upstream_paths.py")], store))
    if include_system:
        brew = _bin("brew")
        npm = _bin("npm")
        plan += [
            ("brew update", [brew, "update"], store),
            ("brew upgrade", [brew, "upgrade"], store),
            ("npm global", [npm, "update", "-g"], store),
        ]
    return plan


def cmd_update(store: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="armory update",
        description="Update Armory skills and locked bundles (pass --system to also upgrade Homebrew and global npm).",
    )
    ap.add_argument("--system", action="store_true", help="also run brew update/upgrade and npm update -g")
    args = ap.parse_args(argv)
    failed = []
    for label, cmd, cwd in update_steps(store, include_system=args.system):
        print(f"armory update: {label}: {' '.join(cmd)}", flush=True)
        if subprocess.run(cmd, cwd=cwd).returncode != 0:
            failed.append(label)
    if failed:
        print(f"armory update: FAILED: {', '.join(failed)}.")
        return 1
    print("armory update: done. Review `git -C ~/.agents status`, run `armory test`, commit.")
    return 0


def cmd_test(store: Path, argv: list[str]) -> int:
    cmd = [_bin("uv"), "run", "--no-project", "--with", "pytest", "python", "-m", "pytest", "scripts/", "skills/", "-q", *argv]
    return subprocess.run(cmd, cwd=store).returncode


def cmd_publish(store: Path, argv: list[str]) -> int:
    return subprocess.run([sys.executable, str(store / "scripts" / "publish.py"), *argv]).returncode


def _secrets_template(store: Path) -> Path | None:
    personal = load_personal_manifest(store)
    if personal:
        rel = personal.get("actions", {}).get("secrets_gui_plist")
        if rel:
            candidate = store / "personal" / rel
            if candidate.is_file():
                return candidate
    return None


def cmd_secrets_gui(store: Path, argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(
            "Manage the optional macOS LaunchAgent that loads ~/.config/agents/secrets.env for GUI apps.\n\n"
            "    armory secrets-gui enable|disable|status"
        )
        return 0 if argv and argv[0] in ("-h", "--help") else 1
    action = argv[0]
    if action not in ("enable", "disable", "status"):
        print(f"armory secrets-gui: expected enable, disable, or status; got {action!r}", file=sys.stderr)
        return 1
    home = resolve_home()
    plist = home / "Library" / "LaunchAgents" / "com.agents.secrets-env.plist"
    secrets_file = home / ".config" / "agents" / "secrets.env"
    if action == "status":
        state = "enabled" if plist.is_file() else "disabled"
        has_file = "present" if secrets_file.is_file() else "absent"
        print(f"armory secrets-gui: {state} ({plist}); {secrets_file} is {has_file}")
        return 0
    if current_os() != "darwin" and not os.environ.get("ARMORY_ALLOW_NON_DARWIN"):
        print("armory secrets-gui: macOS LaunchAgents are only supported on macOS.", file=sys.stderr)
        return 1
    if action == "enable":
        template = _secrets_template(store)
        if template is None:
            print("armory secrets-gui: no secrets_gui_plist configured in personal/manifest.toml", file=sys.stderr)
            return 1
        plist.parent.mkdir(parents=True, exist_ok=True)
        rendered = template.read_text(encoding="utf-8").replace("{{ homeDir }}", str(home))
        plist.write_text(rendered, encoding="utf-8", newline="\n")
        if not os.environ.get("ARMORY_SKIP_LAUNCHCTL"):
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
            loaded = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True, text=True)
            if loaded.returncode != 0:
                subprocess.run(["launchctl", "load", "-w", str(plist)], capture_output=True, text=True)
        print(f"armory secrets-gui: enabled ({plist}). GUI apps launched from the Dock will read {secrets_file}.")
        return 0
    if plist.exists():
        if not os.environ.get("ARMORY_SKIP_LAUNCHCTL"):
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
        plist.unlink()
        print(f"armory secrets-gui: disabled (removed {plist}).")
    else:
        print("armory secrets-gui: already disabled.")
    return 0


COMMANDS = {
    "apply": lambda store, argv: cmd_apply(store, argv, dry_run=False),
    "diff": lambda store, argv: cmd_apply(store, argv, dry_run=True),
    "uninstall": cmd_uninstall,
    "migrate": cmd_migrate,
    "doctor": cmd_doctor,
    "beads": cmd_beads,
    "update": cmd_update,
    "bundle": cmd_bundle,
    "unbundle": cmd_unbundle,
    "exec": cmd_exec,
    "test": cmd_test,
    "publish": cmd_publish,
    "secrets-gui": cmd_secrets_gui,
}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    store = resolve_store()
    if not args or args[0] in ("-h", "--help"):
        usage = USAGE_BASE
        if _secrets_template(store) is not None:
            usage += "\n    armory secrets-gui <cmd>   macOS opt-in LaunchAgent for ~/.config/agents/secrets.env"
        print(usage)
        return 0 if args else 1
    sub, rest = args[0], args[1:]
    handler = COMMANDS.get(sub)
    if handler is None:
        print(f"armory: unknown command {sub!r}; expected one of: {', '.join(COMMANDS)}", file=sys.stderr)
        return 1
    return handler(store, rest)


if __name__ == "__main__":
    raise SystemExit(main())
