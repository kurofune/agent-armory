"""Opt-in repo bundle attachment and removal."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

SKILL_DIRS = (".agents/skills", ".claude/skills")


def _die(message: str) -> None:
    sys.exit(f"armory bundle: {message}")


def bundle_names(store: Path) -> list[str]:
    bundles = store / "bundles"
    if not bundles.is_dir():
        return []
    return sorted(
        p.name
        for p in bundles.iterdir()
        if (p / ".agents" / "skills").is_dir() or (p / "mcp.toml").is_file()
    )


def repo_root() -> Path:
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if found.returncode != 0:
        _die("not inside a git repo; run `git init` first")
    return Path(found.stdout.strip())


def link_skills(bundle: Path, repo: Path) -> list[str]:
    source = bundle / ".agents" / "skills"
    if not source.is_dir():
        return []
    skills = sorted(p.name for p in source.iterdir() if (p / "SKILL.md").is_file())
    notes = []
    for skill_dir in SKILL_DIRS:
        target_dir = repo / skill_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for skill in skills:
            link = target_dir / skill
            wanted = source / skill
            if link.is_symlink():
                if Path(os.readlink(link)) == wanted:
                    continue
                link.unlink()
            elif link.exists():
                notes.append(f"{skill_dir}/{skill} is the repo's own skill, left alone")
                continue
            link.symlink_to(wanted, target_is_directory=True)
        for link in target_dir.iterdir():
            if link.is_symlink() and not link.exists():
                if Path(os.readlink(link)).is_relative_to(source):
                    link.unlink()
    notes.append(f"{len(skills)} skills linked into {', '.join(SKILL_DIRS)}")
    return notes


def unlink_skills(bundle: Path, repo: Path) -> list[str]:
    source = bundle / ".agents" / "skills"
    removed = 0
    for skill_dir in SKILL_DIRS:
        target_dir = repo / skill_dir
        for link in target_dir.iterdir() if target_dir.is_dir() else ():
            if link.is_symlink() and Path(os.readlink(link)).is_relative_to(source):
                link.unlink()
                removed += 1
    return [f"{removed} skill links removed from {', '.join(SKILL_DIRS)}"] if removed else []


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def _claude_server(server: dict) -> dict:
    entry = {"type": "http", "url": server["url"]}
    if "bearer_token_env_var" in server:
        entry["headers"] = {"Authorization": f"Bearer ${{{server['bearer_token_env_var']}}}"}
    return entry


def _codex_section(name: str, server: dict) -> str:
    lines = [f'[mcp_servers."{name}"]']
    lines += [f"{key} = {json.dumps(value)}" for key, value in server.items()]
    return "\n".join(lines) + "\n"


def add_mcp_servers(bundle: Path, repo: Path) -> list[str]:
    manifest = bundle / "mcp.toml"
    if not manifest.exists():
        return []
    servers = tomllib.loads(manifest.read_text(encoding="utf-8"))

    mcp_json = repo / ".mcp.json"
    data = _read_json(mcp_json)
    data.setdefault("mcpServers", {}).update({name: _claude_server(s) for name, s in servers.items()})
    _write_json(mcp_json, data)

    settings_path = repo / ".claude" / "settings.json"
    settings = _read_json(settings_path)
    approved = settings.setdefault("enabledMcpjsonServers", [])
    approved += [name for name in servers if name not in approved]
    _write_json(settings_path, settings)

    codex_path = repo / ".codex" / "config.toml"
    text = codex_path.read_text(encoding="utf-8") if codex_path.exists() else ""
    present = tomllib.loads(text).get("mcp_servers", {})
    missing = [name for name in servers if name not in present]
    if missing:
        codex_path.parent.mkdir(parents=True, exist_ok=True)
        sections = "\n".join(_codex_section(name, servers[name]) for name in missing)
        separator = "\n" if text and not text.endswith("\n\n") else ""
        codex_path.write_text(text + separator + sections, encoding="utf-8", newline="\n")

    return [f"MCP servers {', '.join(servers)} in .mcp.json and .codex/config.toml"]


def without_codex_servers(text: str, names: list[str]) -> str:
    headers = tuple(f"[mcp_servers.{form}" for name in names for form in (f'"{name}"', name))
    kept, cutting = [], False
    for line in text.splitlines(keepends=True):
        if line.startswith("["):
            cutting = any(line.startswith(header + end) for header in headers for end in ("]", "."))
        if not cutting:
            kept.append(line)
    rest = "".join(kept)
    return rest.rstrip("\n") + "\n" if rest.strip() else ""


def remove_mcp_servers(bundle: Path, repo: Path) -> list[str]:
    manifest = bundle / "mcp.toml"
    if not manifest.exists():
        return []
    names = list(tomllib.loads(manifest.read_text(encoding="utf-8")))

    mcp_json = repo / ".mcp.json"
    data = _read_json(mcp_json)
    if any(data.get("mcpServers", {}).pop(name, None) for name in names):
        _write_json(mcp_json, data)

    settings_path = repo / ".claude" / "settings.json"
    settings = _read_json(settings_path)
    approved = settings.get("enabledMcpjsonServers", [])
    if any(name in approved for name in names):
        settings["enabledMcpjsonServers"] = [name for name in approved if name not in names]
        _write_json(settings_path, settings)

    codex_path = repo / ".codex" / "config.toml"
    if codex_path.exists():
        text = codex_path.read_text(encoding="utf-8")
        trimmed = without_codex_servers(text, names)
        if trimmed != text:
            codex_path.write_text(trimmed, encoding="utf-8", newline="\n")

    return [f"MCP servers {', '.join(names)} out of .mcp.json, .claude/settings.json and .codex/config.toml"]


def _resolve_bundle(store: Path, verb: str, summary: str, argv: list[str]) -> Path | None:
    names = bundle_names(store)
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(f"{summary}\n\n    armory {verb} <name>\n\nbundles: {', '.join(names) or 'none'}")
        return None
    if argv[0] not in names:
        _die(f"no bundle {argv[0]!r}; bundles: {', '.join(names) or 'none'}")
    return store / "bundles" / argv[0]


def cmd_bundle(store: Path, argv: list[str]) -> int:
    bundle = _resolve_bundle(store, "bundle", "Hook a bundle from ~/.agents/bundles into the current git repo.", argv)
    if bundle is None:
        return 0 if argv and argv[0] in ("-h", "--help") else 1
    repo = repo_root()
    for note in link_skills(bundle, repo) + add_mcp_servers(bundle, repo):
        print(f"armory bundle: {note}")
    print(f"armory bundle: {bundle.name} hooked into {repo}; commit .agents .claude .codex .mcp.json")
    return 0


def cmd_unbundle(store: Path, argv: list[str]) -> int:
    bundle = _resolve_bundle(
        store, "unbundle", "Take a bundle's skill links and MCP servers out of the current git repo.", argv
    )
    if bundle is None:
        return 0 if argv and argv[0] in ("-h", "--help") else 1
    repo = repo_root()
    for note in unlink_skills(bundle, repo) + remove_mcp_servers(bundle, repo):
        print(f"armory unbundle: {note}")
    print(f"armory unbundle: {bundle.name} taken out of {repo}; commit .agents .claude .codex .mcp.json")
    return 0
