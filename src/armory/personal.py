"""Data-driven private personal/ overlay engine."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

from armory.deploy import (
    DeployReport,
    backup_file,
    deploy_managed_file,
    is_legacy_store_link,
    set_posix_mode,
)
from armory.paths import expand_home


def load_personal_manifest(store: Path) -> dict | None:
    manifest = store / "personal" / "manifest.toml"
    if not manifest.is_file():
        return None
    return tomllib.loads(manifest.read_text(encoding="utf-8"))


def os_matches(entry: dict, os_name: str) -> bool:
    allowed = entry.get("os")
    return not allowed or os_name in allowed


def merge_json_overlay(base: dict, overlay: dict) -> dict:
    merged = json.loads(json.dumps(base))
    for key, val in overlay.items():
        if key == "hooks" and isinstance(val, dict) and isinstance(merged.get("hooks"), dict):
            hooks = merged["hooks"]
            for event, groups in val.items():
                hooks.setdefault(event, []).extend(groups)
        elif isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_json_overlay(merged[key], val)
        else:
            merged[key] = val
    return merged


def build_json_seed(personal_dir: Path, entry: dict, os_name: str) -> dict:
    data = json.loads((personal_dir / entry["src"]).read_text(encoding="utf-8"))
    for ov in entry.get("overlays", []):
        if os_matches(ov, os_name):
            ov_data = json.loads((personal_dir / ov["src"]).read_text(encoding="utf-8"))
            data = merge_json_overlay(data, ov_data)
    return data


def _hooks_contain(live_hooks: dict, desired_hooks: dict) -> bool:
    for event, groups in desired_hooks.items():
        live_groups = live_hooks.get(event)
        if not isinstance(live_groups, list):
            return False
        live_cmds = {
            h.get("command")
            for g in live_groups
            if isinstance(g, dict)
            for h in g.get("hooks", [])
            if isinstance(h, dict)
        }
        for g in groups:
            for h in g.get("hooks", []):
                if h.get("command") not in live_cmds:
                    return False
    return True


def json_seed_drift(desired: dict, live: dict) -> list[str]:
    drift: list[str] = []
    for key, want in desired.items():
        if key not in live:
            drift.append(f"  missing key {key!r}")
        elif key == "hooks" and isinstance(want, dict) and isinstance(live.get(key), dict):
            if not _hooks_contain(live[key], want):
                drift.append("  hooks: missing desired hook(s)")
        elif live[key] != want:
            drift.append(f"  {key}: differs from seed")
    return drift


def toml_seed_drift(desired: dict, live: dict) -> list[str]:
    drift: list[str] = []
    for key, want in desired.items():
        if isinstance(want, dict):
            have = live.get(key, {})
            if not isinstance(have, dict):
                drift.append(f"  {key} = {want!r} (live: {have!r})")
                continue
            for sub, val in want.items():
                if have.get(sub) != val:
                    drift.append(f"  {key}.{sub} = {val!r} (live: {have.get(sub)!r})")
        elif live.get(key) != want:
            drift.append(f"  {key} = {want!r} (live: {live.get(key)!r})")
    return drift


def apply_personal_overlay(
    store: Path,
    home: Path,
    cfg: dict,
    manifest: dict,
    report: DeployReport,
    *,
    dry_run: bool = False,
    force: bool = False,
    backup_root: Path | None = None,
    run_actions: bool = True,
    os_name: str = "linux",
) -> tuple[set[str], set[str]]:
    personal_dir = store / "personal"
    desired_copy_keys: set[str] = set()

    for entry in cfg.get("copy", []):
        if not os_matches(entry, os_name):
            continue
        src = personal_dir / entry["src"]
        dest = expand_home(entry["dest"], home)
        desired_copy_keys.add(str(dest))
        deploy_managed_file(
            dest,
            src.read_bytes(),
            "personal",
            store,
            home,
            manifest,
            report,
            dry_run=dry_run,
            force=force,
            backup_root=backup_root,
            mode_str=entry.get("mode"),
            os_name=os_name,
        )

    seeds: set[str] = set()
    for entry in cfg.get("json_seed", []):
        if not os_matches(entry, os_name):
            continue
        dest = expand_home(entry["dest"], home)
        seeds.add(str(dest))
        if not dry_run:
            manifest["files"].pop(str(dest), None)
        desired = build_json_seed(personal_dir, entry, os_name)
        rendered = json.dumps(desired, indent=2) + "\n"
        if not dest.exists() or is_legacy_store_link(dest, store):
            report.changes.append(f"+ seed {dest}")
            if not dry_run:
                if dest.is_symlink():
                    dest.unlink()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(rendered, encoding="utf-8", newline="\n")
                set_posix_mode(dest, entry.get("mode"), os_name)
        else:
            try:
                live = json.loads(dest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                live = {}
            drift = json_seed_drift(desired, live)
            if drift and force:
                report.changes.append(f"~ replace seed {dest} (backed up)")
                if not dry_run:
                    if backup_root is not None:
                        backup_file(dest, home, backup_root)
                    dest.write_text(rendered, encoding="utf-8", newline="\n")
                    set_posix_mode(dest, entry.get("mode"), os_name)
            elif drift:
                report.warnings.append(
                    f"! seed drift in {dest} (app-owned; pass --force to replace):\n" + "\n".join(drift)
                )

    for entry in cfg.get("json_patch", []):
        if not os_matches(entry, os_name):
            continue
        dest = expand_home(entry["dest"], home)
        patch = json.loads((personal_dir / entry["src"]).read_text(encoding="utf-8"))
        if dest.is_file():
            try:
                live = json.loads(dest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report.warnings.append(f"! skip patch {dest}: invalid JSON")
                continue
        else:
            live = {}
        if any(live.get(k) != v for k, v in patch.items()):
            report.changes.append(f"~ patch {dest}")
            if not dry_run:
                existing_mode = stat.S_IMODE(dest.stat().st_mode) if (dest.is_file() and os_name != "windows") else None
                live.update(patch)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".armory.tmp")
                tmp.write_text(json.dumps(live, indent=2) + "\n", encoding="utf-8", newline="\n")
                if os_name != "windows":
                    os.chmod(tmp, existing_mode if existing_mode is not None else 0o600)
                os.replace(tmp, dest)

    for entry in cfg.get("toml_seed", []):
        if not os_matches(entry, os_name):
            continue
        src = personal_dir / entry["src"]
        dest = expand_home(entry["dest"], home)
        seeds.add(str(dest))
        if not dry_run:
            manifest["files"].pop(str(dest), None)
        desired = tomllib.loads(src.read_text(encoding="utf-8"))
        if not dest.exists() or is_legacy_store_link(dest, store):
            report.changes.append(f"+ seed {dest}")
            if not dry_run:
                if dest.is_symlink():
                    dest.unlink()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src.read_bytes())
                set_posix_mode(dest, entry.get("mode"), os_name)
        else:
            try:
                live = tomllib.loads(dest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                live = {}
            drift = toml_seed_drift(desired, live)
            if drift and force:
                report.changes.append(f"~ replace seed {dest} (backed up)")
                if not dry_run:
                    if backup_root is not None:
                        backup_file(dest, home, backup_root)
                    dest.write_bytes(src.read_bytes())
                    set_posix_mode(dest, entry.get("mode"), os_name)
            elif drift:
                report.warnings.append(
                    f"! seed drift in {dest} (reconcile by hand or pass --force):\n" + "\n".join(drift)
                )

    if not dry_run:
        manifest["seeds"] = sorted(seeds)
    if run_actions and not dry_run:
        run_personal_actions(store, cfg.get("actions", {}), report, os_name)
    return desired_copy_keys, seeds


def run_personal_actions(store: Path, actions: dict, report: DeployReport, os_name: str) -> None:
    personal_dir = store / "personal"

    brew_cfg = actions.get("brewfile")
    brew_bin = shutil.which("brew")
    if isinstance(brew_cfg, dict) and os_matches(brew_cfg, os_name) and brew_bin:
        brewfile = personal_dir / brew_cfg["path"]
        if brewfile.is_file():
            env = {**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1"}
            res = subprocess.run(
                [brew_bin, "bundle", "--no-upgrade", f"--file={brewfile}"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if res.returncode != 0:
                report.warnings.append(f"! brew bundle failed: {res.stderr.strip() or res.stdout.strip()}")

    mkt_cfg = actions.get("claude_marketplaces")
    claude_bin = shutil.which("claude")
    if isinstance(mkt_cfg, dict) and os_matches(mkt_cfg, os_name) and claude_bin:
        mkt_file = personal_dir / mkt_cfg["path"]
        if mkt_file.is_file():
            listed = subprocess.run(
                [claude_bin, "plugin", "marketplace", "list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            ).stdout
            for line in mkt_file.read_text(encoding="utf-8").splitlines():
                src = line.strip()
                if not src or src.startswith("#") or src in listed:
                    continue
                res = subprocess.run(
                    [claude_bin, "plugin", "marketplace", "add", src],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if res.returncode != 0:
                    report.warnings.append(f"! claude marketplace add {src} failed")

    bd_bin = shutil.which("bd")
    if actions.get("store_beads_bootstrap") and (store / ".beads").is_dir() and bd_bin:
        if not (store / ".beads" / "dolt").exists():
            res = subprocess.run(
                [bd_bin, "bootstrap", "--yes"],
                cwd=store,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if res.returncode != 0:
                report.warnings.append(f"! store bd bootstrap failed: {res.stderr.strip()}")
        hooks = subprocess.run(
            ["git", "-C", str(store), "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stdout.strip()
        if not hooks:
            subprocess.run(["git", "-C", str(store), "config", "core.hooksPath", ".beads/hooks"], check=False)
