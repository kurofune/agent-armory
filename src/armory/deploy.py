"""Cross-platform copy-with-manifest deployment engine for Agent Armory."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from armory.paths import beads_config_dir, current_os, expand_home, state_dir

BEGIN_MARKER = "<!-- armory:begin -->"
END_MARKER = "<!-- armory:end -->"
SKIP_NAMES = frozenset({"__pycache__", ".DS_Store", ".pytest_cache"})
IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


@dataclass
class DeployReport:
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def manifest_path(home: Path, os_name: str | None = None) -> Path:
    return state_dir(home, os_name) / "manifest.json"


def load_manifest(home: Path, os_name: str | None = None) -> dict:
    path = manifest_path(home, os_name)
    if not path.is_file():
        return {"version": 1, "store": "", "files": {}, "links": {}, "marked_blocks": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("files", {})
    data.setdefault("links", {})
    data.setdefault("marked_blocks", {})
    return data


def save_manifest(home: Path, data: dict, os_name: str | None = None) -> None:
    path = manifest_path(home, os_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def is_junction(path: Path) -> bool:
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_reparse_tag", 0) == IO_REPARSE_TAG_MOUNT_POINT)


def is_dir_link(path: Path) -> bool:
    return path.is_symlink() or is_junction(path)


def read_link_target(path: Path) -> Path | None:
    try:
        raw = os.readlink(path)
    except OSError:
        return None
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    target = Path(raw)
    return target if target.is_absolute() else (path.parent / target)


def is_store_link(path: Path, store: Path) -> bool:
    if not is_dir_link(path):
        return False
    candidate = read_link_target(path)
    if candidate is None:
        return False
    try:
        candidate.resolve(strict=False).relative_to(store.resolve())
        return True
    except ValueError:
        return False


def is_legacy_store_link(path: Path, store: Path) -> bool:
    return is_store_link(path, store)


def has_linked_ancestor(path: Path, stop_at: Path) -> bool:
    for parent in path.parents:
        if parent == stop_at:
            break
        if is_dir_link(parent):
            return True
    return False


def remove_dir_link(path: Path) -> None:
    if is_junction(path):
        os.rmdir(path)
    else:
        path.unlink()


def create_skill_link(dest: Path, src: Path, os_name: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if os_name == "windows":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dest), str(src.resolve())],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    else:
        rel = os.path.relpath(src.resolve(), dest.parent.resolve())
        dest.symlink_to(rel, target_is_directory=True)


def effective_skills_mode(cfg: dict, store: Path, home: Path) -> str:
    mode = cfg.get("skills_mode", "link")
    if mode == "native":
        if store.resolve() == (home / ".agents").resolve() and cfg.get("skills", "*") == "*":
            return "native"
        return "link"
    return mode


def load_harnesses(store: Path) -> dict[str, dict]:
    registry = store / "harnesses.toml"
    if not registry.is_file():
        return {}
    return tomllib.loads(registry.read_text(encoding="utf-8"))


def available_skills(store: Path) -> list[str]:
    skills_root = store / "skills"
    if not skills_root.is_dir():
        return []
    return sorted(
        p.name
        for p in skills_root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (p / "SKILL.md").is_file()
    )


def select_harnesses(
    harnesses: dict[str, dict],
    home: Path,
    requested: list[str] | None = None,
    all_harnesses: bool = False,
    personal_active: bool = False,
) -> dict[str, dict]:
    enabled = {name: cfg for name, cfg in harnesses.items() if cfg.get("enabled", False)}
    if requested:
        unknown = [name for name in requested if name not in harnesses]
        if unknown:
            raise ValueError(f"unknown harness(es): {', '.join(unknown)}")
        return {name: harnesses[name] for name in requested}
    if all_harnesses or personal_active:
        return enabled
    detected: dict[str, dict] = {}
    for name, cfg in enabled.items():
        h_home = expand_home(cfg["home"], home)
        detect_cmd = cfg.get("detect_cmd")
        if h_home.is_dir() or (detect_cmd and shutil.which(detect_cmd)):
            detected[name] = cfg
    return detected


def compose_agents_md(store: Path, personal_addendum: Path | None = None) -> str:
    parts: list[str] = []
    shared = store / "AGENTS.md"
    if shared.is_file():
        parts.append(shared.read_text(encoding="utf-8").strip())
    if personal_addendum and personal_addendum.is_file():
        parts.append(personal_addendum.read_text(encoding="utf-8").strip())
    return "\n\n".join(p for p in parts if p)


def format_marked_block(body: str) -> str:
    return f"{BEGIN_MARKER}\n{body.strip()}\n{END_MARKER}"


def merge_marked_text(existing: str | None, body: str) -> str:
    nl = "\r\n" if (existing and "\r\n" in existing) else "\n"
    block = format_marked_block(body).replace("\n", nl)
    if not existing:
        return block + nl
    start = existing.find(BEGIN_MARKER)
    end = existing.find(END_MARKER)
    if start != -1 and end != -1 and end >= start:
        after_end = end + len(END_MARKER)
        updated = existing[:start] + block + existing[after_end:]
        return updated if updated.endswith(nl) else updated + nl
    trimmed = existing.rstrip("\r\n")
    if not trimmed.strip():
        return block + nl
    return f"{trimmed}{nl}{nl}{block}{nl}"


def strip_marked_text(existing: str) -> str | None:
    start = existing.find(BEGIN_MARKER)
    end = existing.find(END_MARKER)
    if start == -1 or end == -1 or end < start:
        return existing
    nl = "\r\n" if "\r\n" in existing else "\n"
    after_end = end + len(END_MARKER)
    before = existing[:start]
    after = existing[after_end:]
    if before and after:
        if before.endswith(nl + nl):
            before = before[:-len(nl)]
        if after.startswith(nl + nl):
            after = after[len(nl):]
        elif after.startswith(nl):
            after = after[len(nl):]
        result = before + after
        return result if result.endswith(nl) else result + nl
    if before:
        if before.endswith(nl + nl):
            before = before[:-2 * len(nl)]
        elif before.endswith(nl):
            before = before[:-len(nl)]
        if not before.strip():
            return None
        return before if before.endswith(nl) else before + nl
    if after.startswith(nl + nl):
        after = after[2 * len(nl):]
    elif after.startswith(nl):
        after = after[len(nl):]
    if not after.strip():
        return None
    return after if after.endswith(nl) else after + nl


def backup_file(dest: Path, home: Path, backup_root: Path) -> Path:
    try:
        rel = dest.relative_to(home)
    except ValueError:
        rel = Path(dest.name)
    target = backup_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if is_dir_link(dest):
        target.write_text(os.readlink(dest) + "\n", encoding="utf-8")
    elif dest.is_dir():
        shutil.copytree(dest, target, symlinks=True)
    else:
        shutil.copy2(dest, target)
    return target


def set_posix_mode(path: Path, mode_str: str | None, os_name: str) -> None:
    if not mode_str or os_name == "windows":
        return
    os.chmod(path, int(mode_str, 8))


def deploy_managed_file(
    dest: Path,
    content: bytes,
    kind: str,
    store: Path,
    home: Path,
    manifest: dict,
    report: DeployReport,
    *,
    dry_run: bool = False,
    force: bool = False,
    backup_root: Path | None = None,
    mode_str: str | None = None,
    os_name: str = "linux",
) -> bool:
    key = str(dest)
    desired_sha = sha256_bytes(content)
    prev = manifest["files"].get(key)
    exists_or_link = dest.exists() or dest.is_symlink()

    if is_legacy_store_link(dest, store):
        report.changes.append(f"~ adopt {dest}")
        if not dry_run:
            dest.unlink()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            set_posix_mode(dest, mode_str, os_name)
            manifest["files"][key] = {"sha256": desired_sha, "kind": kind}
        return True

    if exists_or_link:
        if dest.is_dir() and not dest.is_symlink():
            report.warnings.append(f"! skip {dest}: existing directory is not armory-owned")
            return False
        current_sha = sha256_file(dest) if not dest.is_symlink() else None
        if current_sha == desired_sha:
            if not dry_run:
                set_posix_mode(dest, mode_str, os_name)
                manifest["files"][key] = {"sha256": desired_sha, "kind": kind}
            return True
        owned_unchanged = prev is not None and current_sha == prev.get("sha256")
        if not owned_unchanged:
            if not force:
                report.warnings.append(
                    f"! drift {dest}: modified or unmanaged (re-run with --force to back up and replace)"
                )
                return False
            report.changes.append(f"~ replace {dest} (backed up)")
            if not dry_run:
                if backup_root is not None:
                    backup_file(dest, home, backup_root)
                if dest.is_symlink():
                    dest.unlink()
                dest.write_bytes(content)
                set_posix_mode(dest, mode_str, os_name)
                manifest["files"][key] = {"sha256": desired_sha, "kind": kind}
            return True
        report.changes.append(f"~ update {dest}")
        if not dry_run:
            dest.write_bytes(content)
            set_posix_mode(dest, mode_str, os_name)
            manifest["files"][key] = {"sha256": desired_sha, "kind": kind}
        return True

    report.changes.append(f"+ add {dest}")
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        set_posix_mode(dest, mode_str, os_name)
        manifest["files"][key] = {"sha256": desired_sha, "kind": kind}
    return True


def deploy_marked_file(
    dest: Path,
    body: str,
    store: Path,
    manifest: dict,
    report: DeployReport,
    *,
    dry_run: bool = False,
) -> None:
    key = str(dest)
    legacy = is_legacy_store_link(dest, store)
    existing = None if legacy or not dest.is_file() else dest.read_bytes().decode("utf-8")
    desired = merge_marked_text(existing, body)
    desired_bytes = desired.encode("utf-8")

    if legacy:
        report.changes.append(f"~ adopt {dest}")
    elif not dest.exists():
        report.changes.append(f"+ add {dest}")
    elif dest.read_bytes() != desired_bytes:
        report.changes.append(f"~ merge {dest}")
    else:
        if not dry_run:
            manifest["marked_blocks"][key] = {"sha256": sha256_bytes(format_marked_block(body).encode("utf-8"))}
        return

    if not dry_run:
        if legacy:
            dest.unlink()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(desired_bytes)
        manifest["marked_blocks"][key] = {"sha256": sha256_bytes(format_marked_block(body).encode("utf-8"))}


def iter_skill_files(skill_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(skill_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_NAMES)
        for fname in sorted(filenames):
            if fname in SKIP_NAMES or fname.endswith(".pyc"):
                continue
            files.append(Path(root) / fname)
    return files


def is_foreign_skill_dir(dest_dir: Path, manifest: dict) -> bool:
    if not dest_dir.is_dir() or is_dir_link(dest_dir):
        return False
    tracked = set(manifest["files"].keys())
    existing_files = iter_skill_files(dest_dir)
    if not existing_files:
        return False
    return not any(str(f) in tracked for f in existing_files)


def prune_empty_dirs(start: Path, stop_at: Path) -> None:
    cur = start
    while cur != stop_at and stop_at in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _retire_child_manifest_keys(dest_dir: Path, manifest: dict) -> None:
    prefix = str(dest_dir) + os.sep
    for k in list(manifest["files"].keys()):
        if k == str(dest_dir) or k.startswith(prefix):
            manifest["files"].pop(k, None)


def _can_migrate_copy_dir_to_link(dest_dir: Path, manifest: dict) -> tuple[bool, list[str]]:
    conflicts: list[str] = []
    for f in iter_skill_files(dest_dir):
        meta = manifest["files"].get(str(f))
        if meta is None or sha256_file(f) != meta.get("sha256"):
            conflicts.append(str(f))
    return (len(conflicts) == 0), conflicts


def _remove_tracked_copy_dir(dest_dir: Path, link_dir: Path, manifest: dict) -> None:
    for f in iter_skill_files(dest_dir):
        if not has_linked_ancestor(f, link_dir):
            f.unlink()
        manifest["files"].pop(str(f), None)
    for root, dirs, _ in os.walk(dest_dir, topdown=False):
        for d in dirs:
            Path(root, d).rmdir()
    dest_dir.rmdir()


def _copy_skill_dir(
    harness_name: str,
    src_dir: Path,
    dest_dir: Path,
    store: Path,
    home: Path,
    manifest: dict,
    report: DeployReport,
    *,
    dry_run: bool,
    force: bool,
    backup_root: Path | None,
    os_name: str,
) -> set[str]:
    desired: set[str] = set()
    for src_file in iter_skill_files(src_dir):
        rel = src_file.relative_to(src_dir)
        dest_file = dest_dir / rel
        desired.add(str(dest_file))
        mode_str = "0755" if (src_file.stat().st_mode & stat.S_IXUSR) else None
        deploy_managed_file(
            dest_file,
            src_file.read_bytes(),
            f"skill:{harness_name}",
            store,
            home,
            manifest,
            report,
            dry_run=dry_run,
            force=force,
            backup_root=backup_root,
            mode_str=mode_str,
            os_name=os_name,
        )
    return desired


def deploy_harness_skills(
    harness_name: str,
    cfg: dict,
    store: Path,
    home: Path,
    all_skills: list[str],
    manifest: dict,
    report: DeployReport,
    *,
    dry_run: bool = False,
    force: bool = False,
    backup_root: Path | None = None,
    os_name: str = "linux",
) -> set[str]:
    wanted = all_skills if cfg.get("skills", "*") == "*" else list(cfg["skills"])
    missing = [s for s in wanted if s not in all_skills]
    if missing:
        report.errors.append(f"harness {harness_name}: skills not in store: {', '.join(missing)}")
        return set()

    mode = effective_skills_mode(cfg, store, home)
    link_dir = expand_home(cfg["home"], home) / cfg.get("skills_dir", "skills")
    desired_file_keys: set[str] = set()
    desired_link_keys: set[str] = set()
    kind = f"skill:{harness_name}"

    if mode == "link":
        for skill in wanted:
            src_dir = (store / "skills" / skill).resolve()
            dest_dir = link_dir / skill
            if is_store_link(dest_dir, store):
                current_target = read_link_target(dest_dir)
                if current_target is not None and current_target.resolve(strict=False) == src_dir:
                    desired_link_keys.add(str(dest_dir))
                    if not dry_run:
                        _retire_child_manifest_keys(dest_dir, manifest)
                        manifest["links"][str(dest_dir)] = {"target": str(src_dir), "kind": kind}
                    continue
                report.changes.append(f"~ repoint skill link {dest_dir}")
                if not dry_run:
                    remove_dir_link(dest_dir)
            elif is_dir_link(dest_dir):
                if not dest_dir.exists():
                    report.changes.append(f"~ replace broken link {dest_dir} -> {src_dir}")
                    if not dry_run:
                        remove_dir_link(dest_dir)
                elif force:
                    report.changes.append(f"~ replace foreign link {dest_dir} -> {src_dir} (backed up)")
                    if not dry_run:
                        if backup_root is not None:
                            backup_file(dest_dir, home, backup_root)
                        remove_dir_link(dest_dir)
                else:
                    report.warnings.append(
                        f"! skip {dest_dir}: foreign link (re-run with --force to back up and replace)"
                    )
                    continue
            elif dest_dir.is_dir():
                if is_foreign_skill_dir(dest_dir, manifest):
                    if force:
                        report.changes.append(
                            f"~ replace foreign skill directory {dest_dir} -> {src_dir} (backed up)"
                        )
                        if not dry_run:
                            if backup_root is not None:
                                backup_file(dest_dir, home, backup_root)
                            shutil.rmtree(dest_dir)
                    else:
                        report.warnings.append(
                            f"! skip {dest_dir}: foreign skill directory (re-run with --force to back up and replace)"
                        )
                        continue
                else:
                    ok_migrate, conflicts = _can_migrate_copy_dir_to_link(dest_dir, manifest)
                    if not ok_migrate:
                        report.warnings.append(
                            f"! keep copy {dest_dir}: local edits/extra files block link migration ({', '.join(conflicts[:3])})"
                        )
                        desired_file_keys.update(
                            _copy_skill_dir(
                                harness_name, src_dir, dest_dir, store, home, manifest, report,
                                dry_run=dry_run, force=force, backup_root=backup_root, os_name=os_name,
                            )
                        )
                        continue
                    report.changes.append(f"~ migrate copy -> link {dest_dir}")
                    if not dry_run:
                        _remove_tracked_copy_dir(dest_dir, link_dir, manifest)
            elif dest_dir.exists():
                if force:
                    report.changes.append(f"~ replace existing file {dest_dir} -> {src_dir} (backed up)")
                    if not dry_run:
                        if backup_root is not None:
                            backup_file(dest_dir, home, backup_root)
                        dest_dir.unlink()
                else:
                    report.warnings.append(
                        f"! skip {dest_dir}: existing file is not armory-owned (re-run with --force to back up and replace)"
                    )
                    continue
            else:
                report.changes.append(f"+ link {dest_dir} -> {src_dir}")

            desired_link_keys.add(str(dest_dir))
            if not dry_run:
                _retire_child_manifest_keys(dest_dir, manifest)
                try:
                    create_skill_link(dest_dir, src_dir, os_name)
                    manifest["links"][str(dest_dir)] = {"target": str(src_dir), "kind": kind}
                except (OSError, subprocess.CalledProcessError) as exc:
                    desired_link_keys.discard(str(dest_dir))
                    report.warnings.append(f"! link failed for {dest_dir} ({exc}); falling back to copy")
                    desired_file_keys.update(
                        _copy_skill_dir(
                            harness_name, src_dir, dest_dir, store, home, manifest, report,
                            dry_run=dry_run, force=force, backup_root=backup_root, os_name=os_name,
                        )
                    )

    if link_dir.is_dir():
        for entry in sorted(link_dir.iterdir()):
            if is_store_link(entry, store) and str(entry) not in desired_link_keys:
                report.changes.append(f"- prune link {entry}")
                if not dry_run:
                    remove_dir_link(entry)
                    manifest["links"].pop(str(entry), None)

    for k, meta in list(manifest["links"].items()):
        if meta.get("kind") != kind or k in desired_link_keys:
            continue
        p = Path(k)
        if not p.exists() and not is_dir_link(p):
            if not dry_run:
                manifest["links"].pop(k, None)
            continue
        if is_store_link(p, store):
            report.changes.append(f"- prune link {p}")
            if not dry_run:
                remove_dir_link(p)
                manifest["links"].pop(k, None)
        else:
            if not dry_run:
                manifest["links"].pop(k, None)

    stale = [
        k
        for k, meta in list(manifest["files"].items())
        if meta.get("kind") == kind and k not in desired_file_keys
    ]
    for k in stale:
        p = Path(k)
        if has_linked_ancestor(p, home):
            if not dry_run:
                manifest["files"].pop(k, None)
            continue
        if not p.exists() and not p.is_symlink():
            if not dry_run:
                manifest["files"].pop(k, None)
            continue
        if p.is_file() and sha256_file(p) == manifest["files"][k].get("sha256"):
            report.changes.append(f"- prune {p}")
            if not dry_run:
                p.unlink()
                prune_empty_dirs(p.parent, link_dir)
                manifest["files"].pop(k, None)
        else:
            report.warnings.append(f"! keep modified stale file {p}")
            if not dry_run:
                manifest["files"].pop(k, None)

    return desired_file_keys | desired_link_keys


def verify_deployed(
    store: Path,
    home: Path,
    selected: dict[str, dict],
    all_skills: list[str],
    manifest: dict,
) -> list[str]:
    errors: list[str] = []
    for name, cfg in selected.items():
        h_home = expand_home(cfg["home"], home)
        rules_file = cfg.get("rules_file")
        if rules_file:
            rf = h_home / rules_file
            if not rf.is_file() or BEGIN_MARKER not in rf.read_text(encoding="utf-8"):
                errors.append(f"verify: {name}: missing armory block in {rf}")
        wanted = all_skills if cfg.get("skills", "*") == "*" else list(cfg["skills"])
        mode = effective_skills_mode(cfg, store, home)
        sdir = (store / "skills") if mode == "native" else (h_home / cfg.get("skills_dir", "skills"))
        for skill in wanted:
            skill_md = sdir / skill / "SKILL.md"
            if not skill_md.is_file():
                errors.append(f"verify: {name}: missing skill {skill} ({skill_md})")
    for path_str in manifest.get("files", {}):
        if not Path(path_str).exists():
            errors.append(f"verify: missing managed file {path_str}")
    for path_str in manifest.get("links", {}):
        p = Path(path_str)
        if not is_dir_link(p) or not p.exists():
            errors.append(f"verify: missing or broken link {path_str}")
    return errors


def apply_store(
    store: Path,
    home: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    harnesses_filter: list[str] | None = None,
    all_harnesses: bool = False,
    include_personal: bool = True,
    run_actions: bool = True,
    os_name: str | None = None,
) -> DeployReport:
    from armory.personal import apply_personal_overlay, load_personal_manifest

    plat = os_name or current_os()
    report = DeployReport()
    manifest = load_manifest(home, plat)
    manifest["store"] = str(store)

    personal_cfg = load_personal_manifest(store) if include_personal else None
    personal_addendum = None
    if personal_cfg and personal_cfg.get("agents", {}).get("addendum"):
        personal_addendum = store / "personal" / personal_cfg["agents"]["addendum"]

    harnesses = load_harnesses(store)
    try:
        selected = select_harnesses(
            harnesses,
            home,
            requested=harnesses_filter,
            all_harnesses=all_harnesses,
            personal_active=personal_cfg is not None,
        )
    except ValueError as exc:
        report.errors.append(str(exc))
        return report

    backup_root = home / f".armory-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    skills = available_skills(store)
    agents_body = compose_agents_md(store, personal_addendum)

    if not selected:
        report.warnings.append(
            "no installed harnesses detected; pass --harness <name> or --all-harnesses to deploy"
        )

    for name, cfg in selected.items():
        h_home = expand_home(cfg["home"], home)
        rules_file = cfg.get("rules_file")
        if rules_file and agents_body:
            deploy_marked_file(h_home / rules_file, agents_body, store, manifest, report, dry_run=dry_run)

        deploy_harness_skills(
            name,
            cfg,
            store,
            home,
            skills,
            manifest,
            report,
            dry_run=dry_run,
            force=force,
            backup_root=backup_root,
            os_name=plat,
        )

        styles_dir_name = cfg.get("output_styles_dir")
        styles_src = store / "harness" / name / "output-styles"
        if styles_dir_name and styles_src.is_dir():
            dest_styles = h_home / styles_dir_name
            for md in sorted(styles_src.glob("*.md")):
                deploy_managed_file(
                    dest_styles / md.name,
                    md.read_bytes(),
                    f"style:{name}",
                    store,
                    home,
                    manifest,
                    report,
                    dry_run=dry_run,
                    force=force,
                    backup_root=backup_root,
                    os_name=plat,
                )

    prime_src = store / "harness" / "beads" / "PRIME.md"
    if prime_src.is_file():
        prime_dest = beads_config_dir(home, plat) / "PRIME.md"
        deploy_managed_file(
            prime_dest,
            prime_src.read_bytes(),
            "prime",
            store,
            home,
            manifest,
            report,
            dry_run=dry_run,
            force=force,
            backup_root=backup_root,
            os_name=plat,
        )

    if personal_cfg is not None:
        personal_desired, seed_keys = apply_personal_overlay(
            store,
            home,
            personal_cfg,
            manifest,
            report,
            dry_run=dry_run,
            force=force,
            backup_root=backup_root,
            run_actions=run_actions,
            os_name=plat,
        )
        protected = personal_desired | seed_keys
        stale_personal = [
            k
            for k, meta in list(manifest["files"].items())
            if meta.get("kind") == "personal" and k not in protected
        ]
        for k in stale_personal:
            p = Path(k)
            if not p.exists() and not p.is_symlink():
                if not dry_run:
                    manifest["files"].pop(k, None)
                continue
            if p.is_file() and sha256_file(p) == manifest["files"][k].get("sha256"):
                report.changes.append(f"- prune {p}")
                if not dry_run:
                    p.unlink()
                    prune_empty_dirs(p.parent, home)
                    manifest["files"].pop(k, None)
            else:
                report.warnings.append(f"! keep modified stale personal file {p}")
                if not dry_run:
                    manifest["files"].pop(k, None)

    if not dry_run:
        prev_harnesses = set(manifest.get("harnesses", [])) if harnesses_filter else set()
        manifest["harnesses"] = sorted(prev_harnesses | set(selected.keys()))
        manifest["personal"] = personal_cfg is not None
        save_manifest(home, manifest, plat)
        report.errors.extend(verify_deployed(store, home, selected, skills, manifest))

    return report


def uninstall_store(
    home: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    os_name: str | None = None,
) -> DeployReport:
    plat = os_name or current_os()
    report = DeployReport()
    mpath = manifest_path(home, plat)
    if not mpath.is_file():
        report.warnings.append("nothing to uninstall (no armory manifest found)")
        return report

    manifest = load_manifest(home, plat)

    for path_str in list(manifest.get("marked_blocks", {})):
        p = Path(path_str)
        if not p.is_file():
            if not dry_run:
                manifest["marked_blocks"].pop(path_str, None)
            continue
        cleaned = strip_marked_text(p.read_bytes().decode("utf-8"))
        if cleaned is None:
            report.changes.append(f"- remove {p}")
            if not dry_run:
                p.unlink()
                manifest["marked_blocks"].pop(path_str, None)
        else:
            report.changes.append(f"~ strip armory block from {p}")
            if not dry_run:
                p.write_bytes(cleaned.encode("utf-8"))
                manifest["marked_blocks"].pop(path_str, None)

    store_path = Path(manifest["store"]) if manifest.get("store") else (home / ".agents")
    for path_str, meta in list(manifest.get("links", {}).items()):
        p = Path(path_str)
        if not p.exists() and not is_dir_link(p):
            if not dry_run:
                manifest["links"].pop(path_str, None)
            continue
        expected = Path(meta["target"]).resolve() if meta.get("target") else None
        actual = read_link_target(p)
        matches = is_dir_link(p) and (
            (expected is not None and actual is not None and actual.resolve(strict=False) == expected)
            or is_store_link(p, store_path)
        )
        if matches:
            report.changes.append(f"- remove link {p}")
            if not dry_run:
                remove_dir_link(p)
                prune_empty_dirs(p.parent, home)
                manifest["links"].pop(path_str, None)
        else:
            report.warnings.append(f"! keep modified or foreign link {p}")

    for path_str, meta in list(manifest.get("files", {}).items()):
        p = Path(path_str)
        if has_linked_ancestor(p, home):
            if not dry_run:
                manifest["files"].pop(path_str, None)
            continue
        if not p.exists() and not p.is_symlink():
            if not dry_run:
                manifest["files"].pop(path_str, None)
            continue
        if p.is_file() and (force or sha256_file(p) == meta.get("sha256")):
            report.changes.append(f"- remove {p}")
            if not dry_run:
                p.unlink()
                prune_empty_dirs(p.parent, home)
                manifest["files"].pop(path_str, None)
        else:
            report.warnings.append(f"! keep modified file {p} (pass --force to remove)")

    if not dry_run:
        if not manifest["files"] and not manifest["links"] and not manifest["marked_blocks"]:
            mpath.unlink(missing_ok=True)
        else:
            save_manifest(home, manifest, plat)

    return report
