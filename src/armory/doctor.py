"""Read-only health check and per-OS install guidance for Agent Armory."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

from armory.deploy import (
    BEGIN_MARKER,
    available_skills,
    effective_skills_mode,
    is_dir_link,
    is_legacy_store_link,
    load_harnesses,
    load_manifest,
    select_harnesses,
)
from armory.paths import beads_config_dir, current_os, expand_home

MIN_BD_VERSION = (1, 3, 0)

INSTALL_HINTS = {
    "git": {
        "darwin": "brew install git",
        "linux": "sudo apt install git   # or your distro package manager",
        "windows": "winget install Git.Git",
    },
    "uv": {
        "darwin": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        "linux": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        "windows": 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"',
    },
    "bd": {
        "darwin": "brew install beads",
        "linux": "curl -fsSL https://raw.githubusercontent.com/steveyegge/beads/main/scripts/install.sh | bash",
        "windows": "irm https://raw.githubusercontent.com/steveyegge/beads/main/install.ps1 | iex   # or: npm install -g @beads/bd",
    },
}


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def run_doctor(
    store: Path,
    home: Path,
    *,
    os_name: str | None = None,
    harnesses_filter: list[str] | None = None,
    include_personal: bool | None = None,
) -> tuple[list[str], list[str], list[str]]:
    plat = os_name or current_os()
    oks: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []

    if (store / "harnesses.toml").is_file() and (store / "skills").is_dir():
        oks.append(f"store: {store}")
    else:
        errors.append(
            f"store: {store} is missing harnesses.toml or skills/. "
            f"If ~/.agents already held skills from another tool, move it aside first:\n"
            f"  mv ~/.agents ~/.agents.bak && git clone https://github.com/kurofune/agent-armory.git ~/.agents"
        )

    if sys.version_info >= (3, 11):
        oks.append(f"python: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    else:
        errors.append(f"python: need >= 3.11, found {sys.version_info.major}.{sys.version_info.minor}")

    git_path = shutil.which("git")
    if git_path:
        oks.append(f"git: {git_path}")
    else:
        errors.append(f"git: missing — install with: {INSTALL_HINTS['git'][plat]}")

    uv_path = shutil.which("uv")
    if uv_path:
        oks.append(f"uv: {uv_path}")
    else:
        warnings.append(f"uv: not installed (optional, needed for `armory test`) — {INSTALL_HINTS['uv'][plat]}")

    bd_path = shutil.which("bd")
    if not bd_path:
        warnings.append(f"bd: not installed (optional, for Beads task tracking) — {INSTALL_HINTS['bd'][plat]}")
    else:
        if is_legacy_store_link(Path(bd_path), store):
            warnings.append(f"bd: {bd_path} is a legacy armory wrapper symlink; remove it so upstream bd runs directly")
        out = subprocess.run([bd_path, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        ver = parse_version(out.stdout + out.stderr)
        if ver is None:
            warnings.append(f"bd: found at {bd_path}, could not parse version")
        elif ver < MIN_BD_VERSION:
            min_str = ".".join(map(str, MIN_BD_VERSION))
            ver_str = ".".join(map(str, ver))
            warnings.append(f"bd: {ver_str} at {bd_path} is older than recommended {min_str}")
        else:
            oks.append(f"bd: {'.'.join(map(str, ver))} ({bd_path})")

    for legacy_name in ("bd", "bd-adopt"):
        legacy = home / ".local" / "bin" / legacy_name
        if is_legacy_store_link(legacy, store):
            warnings.append(f"legacy symlink: {legacy} points into {store}; remove with `rm {legacy}`")

    prime = beads_config_dir(home, plat) / "PRIME.md"
    if prime.is_file():
        oks.append(f"beads PRIME.md: {prime}")
    else:
        warnings.append(f"beads PRIME.md: absent at {prime} (run `armory apply`)")

    harnesses = load_harnesses(store)
    manifest = load_manifest(home, plat)
    if include_personal is None:
        personal_active = manifest.get("personal", (store / "personal" / "manifest.toml").is_file())
    else:
        personal_active = include_personal and (store / "personal" / "manifest.toml").is_file()
    recorded_harnesses = manifest.get("harnesses")
    if harnesses_filter:
        try:
            selected = select_harnesses(harnesses, home, requested=harnesses_filter)
        except ValueError as exc:
            errors.append(str(exc))
            return oks, warnings, errors
    elif isinstance(recorded_harnesses, list):
        selected = {name: harnesses[name] for name in recorded_harnesses if name in harnesses}
    else:
        selected = select_harnesses(harnesses, home, personal_active=personal_active)
    skills = available_skills(store)

    if not selected:
        warnings.append("harnesses: none detected (install Claude Code, Codex, or Antigravity, or pass --harness)")
    for name, cfg in selected.items():
        h_home = expand_home(cfg["home"], home)
        rules_file = cfg.get("rules_file")
        if rules_file:
            rf = h_home / rules_file
            if rf.is_file() and BEGIN_MARKER in rf.read_text(encoding="utf-8"):
                oks.append(f"{name}: rules block present in {rf}")
            else:
                errors.append(f"{name}: missing armory rules block in {rf} (run `armory apply`)")
        wanted = skills if cfg.get("skills", "*") == "*" else list(cfg["skills"])
        mode = effective_skills_mode(cfg, store, home)
        sdir = (store / "skills") if mode == "native" else (h_home / cfg.get("skills_dir", "skills"))
        missing = [s for s in wanted if not (sdir / s / "SKILL.md").is_file()]
        if missing:
            errors.append(f"{name}: missing {len(missing)} skill(s) ({', '.join(missing[:5])})")
        else:
            suffix = "native ~/.agents/skills" if mode == "native" else "installed"
            oks.append(f"{name}: {len(wanted)} skills ({suffix})")
        if mode == "native":
            dup_dir = h_home / cfg.get("skills_dir", "skills")
            if dup_dir.is_dir():
                dups = [s for s in wanted if (dup_dir / s).exists() or is_dir_link(dup_dir / s)]
                if dups:
                    warnings.append(
                        f"{name}: {len(dups)} duplicate skill(s) in {dup_dir} shadow native ~/.agents/skills (run `armory apply`)"
                    )

    missing_manifest = [p for p in manifest.get("files", {}) if not Path(p).exists()]
    if missing_manifest:
        errors.append(f"manifest: {len(missing_manifest)} tracked file(s) missing on disk (run `armory apply`)")
    broken_links = [p for p in manifest.get("links", {}) if not is_dir_link(Path(p)) or not Path(p).exists()]
    if broken_links:
        errors.append(f"manifest: {len(broken_links)} tracked skill link(s) missing or broken (run `armory apply`)")

    return oks, warnings, errors
