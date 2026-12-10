"""Cross-platform tests for armory apply/diff/uninstall/doctor/exec and personal/ overlay."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parent.parent
SRC = STORE / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from armory.cli import main as armory_main
from armory.deploy import (
    BEGIN_MARKER,
    END_MARKER,
    apply_store,
    is_dir_link,
    load_manifest,
    manifest_path,
    remove_dir_link,
    save_manifest,
    sha256_file,
    uninstall_store,
)
from armory.doctor import run_doctor
from armory.paths import beads_config_dir, current_os


def make_public_store(root: Path) -> Path:
    store = root / "store"
    (store / "skills" / "alpha").mkdir(parents=True)
    (store / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\nalpha skill\n", encoding="utf-8")
    (store / "skills" / "beta" / "refs").mkdir(parents=True)
    (store / "skills" / "beta" / "SKILL.md").write_text("---\nname: beta\n---\nbeta skill\n", encoding="utf-8")
    (store / "skills" / "beta" / "refs" / "note.md").write_text("ref note\n", encoding="utf-8")
    (store / "AGENTS.md").write_text("# Global Agent Rules\n\nShared rule line.\n", encoding="utf-8")
    (store / "harness" / "beads").mkdir(parents=True)
    (store / "harness" / "beads" / "PRIME.md").write_text("# Beads\nGlobal prime.\n", encoding="utf-8")
    (store / "harness" / "claude" / "output-styles").mkdir(parents=True)
    (store / "harness" / "claude" / "output-styles" / "ste-concise.md").write_text("ste style\n", encoding="utf-8")
    (store / "harnesses.toml").write_text(
        '[claude]\nhome = "~/.claude"\nrules_file = "CLAUDE.md"\nskills_dir = "skills"\n'
        'skills_mode = "link"\noutput_styles_dir = "output-styles"\nskills = "*"\nenabled = true\n\n'
        '[codex]\nhome = "~/.codex"\nrules_file = "AGENTS.md"\nskills_dir = "skills"\n'
        'skills_mode = "native"\nskills = "*"\nenabled = true\n\n'
        '[gemini]\nhome = "~/.gemini"\nrules_file = "GEMINI.md"\nskills_dir = "config/skills"\n'
        'skills_mode = "link"\nskills = "*"\nenabled = true\n',
        encoding="utf-8",
    )
    return store


def add_personal_overlay(store: Path) -> None:
    p = store / "personal"
    (p / "claude" / "hooks").mkdir(parents=True)
    (p / "codex").mkdir(parents=True)
    (p / "AGENTS.md").write_text("### Personal rules\nAuto-push on green.\n", encoding="utf-8")
    (p / "claude" / "statusline.py").write_text("import sys; print('ok-status')\n", encoding="utf-8")
    (p / "claude" / "hooks" / "allow-sleep.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (p / "claude" / "hooks" / "cleanup.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (p / "claude" / "settings.json").write_text(
        json.dumps({"autoMemoryEnabled": False, "model": "fable"}) + "\n", encoding="utf-8"
    )
    (p / "claude" / "hooks.darwin.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "allow-sleep.sh"}]}]}}) + "\n",
        encoding="utf-8",
    )
    (p / "claude" / "hooks.posix.json").write_text(
        json.dumps({"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "cleanup.sh"}]}]}}) + "\n",
        encoding="utf-8",
    )
    (p / "claude" / "patch.json").write_text(json.dumps({"claudeInChromeDefaultEnabled": False}) + "\n", encoding="utf-8")
    (p / "codex" / "config.seed.toml").write_text('model = "gpt-6-astra"\n[features]\nmemories = false\n', encoding="utf-8")
    (p / "manifest.toml").write_text(
        '[agents]\naddendum = "AGENTS.md"\n\n'
        '[[copy]]\nsrc = "claude/statusline.py"\ndest = "~/.claude/statusline.py"\nmode = "0755"\n\n'
        '[[copy]]\nsrc = "claude/hooks/allow-sleep.sh"\ndest = "~/.claude/hooks/allow-sleep.sh"\n'
        'mode = "0755"\nos = ["darwin"]\n\n'
        '[[copy]]\nsrc = "claude/hooks/cleanup.sh"\ndest = "~/.claude/hooks/cleanup.sh"\n'
        'mode = "0755"\nos = ["darwin", "linux"]\n\n'
        '[[json_seed]]\nsrc = "claude/settings.json"\ndest = "~/.claude/settings.json"\nmode = "0600"\n'
        'overlays = [\n'
        '  { src = "claude/hooks.darwin.json", os = ["darwin"] },\n'
        '  { src = "claude/hooks.posix.json", os = ["darwin", "linux"] },\n'
        ']\n\n'
        '[[json_patch]]\nsrc = "claude/patch.json"\ndest = "~/.claude.json"\n\n'
        '[[toml_seed]]\nsrc = "codex/config.seed.toml"\ndest = "~/.codex/config.toml"\nmode = "0600"\n',
        encoding="utf-8",
    )


def test_public_install_preserves_user_rules_settings_foreign_skills_and_uninstalls_cleanly(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("# My Work Rules\nKeep tests green.\n", encoding="utf-8")
    (home / ".claude" / "settings.json").write_text('{"model": "custom-work"}\n', encoding="utf-8")
    foreign = home / ".claude" / "skills" / "work-only"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("my private work skill\n", encoding="utf-8")

    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)

    plat = current_os()
    r1 = apply_store(store, home, os_name=plat, run_actions=False)
    assert not r1.errors
    assert r1.changes
    assert not (home / ".codex").exists()
    assert not (home / ".gemini").exists()

    claude_md = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "# My Work Rules\nKeep tests green." in claude_md
    assert BEGIN_MARKER in claude_md and END_MARKER in claude_md
    assert "Shared rule line." in claude_md
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == '{"model": "custom-work"}\n'
    alpha_dest = home / ".claude" / "skills" / "alpha"
    assert (alpha_dest / "SKILL.md").is_file()
    assert is_dir_link(alpha_dest)
    assert (foreign / "SKILL.md").read_text(encoding="utf-8") == "my private work skill\n"
    assert (home / ".claude" / "output-styles" / "ste-concise.md").is_file()
    assert (beads_config_dir(home, plat) / "PRIME.md").is_file()

    (alpha_dest / "SKILL.md").write_text("---\nname: alpha\n---\nedited through link\n", encoding="utf-8")
    assert "edited through link" in (store / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8")

    r2 = apply_store(store, home, os_name=plat, run_actions=False)
    assert not r2.errors
    assert not r2.changes

    shutil.rmtree(store / "skills" / "beta")
    r3 = apply_store(store, home, os_name=plat, run_actions=False)
    assert not r3.errors
    assert not (home / ".claude" / "skills" / "beta").exists()

    u = uninstall_store(home, os_name=plat)
    assert not u.errors
    assert (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "# My Work Rules\nKeep tests green.\n"
    assert not alpha_dest.exists() and not is_dir_link(alpha_dest)
    assert "edited through link" in (store / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert (foreign / "SKILL.md").read_text(encoding="utf-8") == "my private work skill\n"
    assert not manifest_path(home, plat).exists()


@pytest.mark.parametrize(
    ("os_name", "expect_sleep", "expect_cleanup", "expected_prime_parts"),
    [
        ("darwin", True, True, ("Library", "Application Support", "beads", "PRIME.md")),
        ("linux", False, True, (".config", "beads", "PRIME.md")),
        ("windows", False, False, ("AppData", "Roaming", "beads", "PRIME.md")),
    ],
)
def test_personal_overlay_filters_by_os(tmp_path, monkeypatch, os_name, expect_sleep, expect_cleanup, expected_prime_parts):
    store = make_public_store(tmp_path)
    add_personal_overlay(store)
    home = tmp_path / f"home-{os_name}"
    home.mkdir()
    monkeypatch.setenv("ARMORY_HOME", str(home))

    r = apply_store(store, home, os_name=os_name, run_actions=False)
    assert not r.errors

    assert "Auto-push on green." in (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert (home / ".claude" / "statusline.py").is_file()
    assert (home / ".claude" / "hooks" / "allow-sleep.sh").exists() is expect_sleep
    assert (home / ".claude" / "hooks" / "cleanup.sh").exists() is expect_cleanup

    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["autoMemoryEnabled"] is False
    hooks = settings.get("hooks", {})
    assert ("Stop" in hooks) is expect_sleep
    assert ("SessionEnd" in hooks) is expect_cleanup
    assert json.loads((home / ".claude.json").read_text(encoding="utf-8"))["claudeInChromeDefaultEnabled"] is False
    assert (home / ".codex" / "config.toml").is_file()
    assert home.joinpath(*expected_prime_parts).is_file()


def test_seed_once_reports_drift_without_clobbering_app_state(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    add_personal_overlay(store)
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text('model = "other"\n[projects."/work"]\ntrust_level = "trusted"\n', encoding="utf-8")
    monkeypatch.setenv("ARMORY_HOME", str(home))

    r = apply_store(store, home, os_name="linux", run_actions=False)
    assert not r.errors
    assert any("seed drift" in w for w in r.warnings)
    live = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert 'trust_level = "trusted"' in live
    assert 'model = "other"' in live


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX symlink migration test")
def test_migrates_legacy_chezmoi_symlinks_cleanly(tmp_path, monkeypatch):
    home = tmp_path / "home"
    store = home / ".agents"
    make_public_store(tmp_path)
    shutil.move(str(tmp_path / "store"), str(store))

    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").symlink_to("../.agents/AGENTS.md")
    (home / ".claude" / "skills" / "alpha").symlink_to("../../.agents/skills/alpha")
    (home / ".claude" / "skills" / "removed-old").symlink_to("../../.agents/skills/removed-old")
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "bd").symlink_to("../../.agents/bin/bd")

    monkeypatch.setenv("ARMORY_HOME", str(home))
    r = apply_store(store, home, all_harnesses=True, os_name="linux", run_actions=False)
    assert not r.errors
    assert not (home / ".claude" / "CLAUDE.md").is_symlink()
    assert BEGIN_MARKER in (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert (home / ".claude" / "skills" / "alpha").is_symlink()
    assert (home / ".claude" / "skills" / "alpha" / "SKILL.md").is_file()
    assert not (home / ".claude" / "skills" / "removed-old").exists()
    assert not (home / ".codex" / "skills" / "alpha").exists()

    _, warnings, _ = run_doctor(store, home, os_name="linux")
    assert any("legacy symlink" in w and "bd" in w for w in warnings)


def test_doctor_fails_nonzero_on_missing_skill_and_passes_when_healthy(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setenv("AGENTS_STORE", str(store))
    monkeypatch.setenv("ARMORY_OS", "linux")

    plat = current_os()
    apply_store(store, home, harnesses_filter=["claude"], os_name=plat, run_actions=False)
    _, _, errors_ok = run_doctor(store, home, os_name=plat)
    assert not errors_ok

    remove_dir_link(home / ".claude" / "skills" / "alpha")
    _, _, errors_bad = run_doctor(store, home, os_name=plat)
    assert any("missing" in e for e in errors_bad)


def test_armory_exec_runs_script_with_tilde_expansion(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    script = home / "hello.py"
    script.write_text("import sys; print('ran:' + ','.join(sys.argv[1:]))\n", encoding="utf-8")
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setenv("AGENTS_STORE", str(STORE))

    rc = armory_main(["exec", "~/hello.py", "a", "b"])
    assert rc == 0


def test_uv_tool_install_editable_works_in_isolated_tool_dir(tmp_path):
    tool_dir = tmp_path / "uv-tools"
    bin_dir = tmp_path / "uv-bin"
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
    }
    install = subprocess.run(
        ["uv", "tool", "install", "--editable", str(STORE)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    exe = bin_dir / ("armory.exe" if sys.platform.startswith("win") else "armory")
    assert exe.exists()
    res = subprocess.run([str(exe), "--help"], env=env, capture_output=True, text=True)
    assert res.returncode == 0
    assert "armory apply" in res.stdout


def test_stray_file_inside_old_copy_skill_dir_is_preserved_during_link_migration(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    alpha_copy = home / ".claude" / "skills" / "alpha"
    alpha_copy.mkdir(parents=True)
    skill_md = alpha_copy / "SKILL.md"
    skill_md.write_bytes((store / "skills" / "alpha" / "SKILL.md").read_bytes())
    stray = alpha_copy / "notes.md"
    stray.write_text("user local note\n", encoding="utf-8")

    plat = current_os()
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    save_manifest(
        home,
        {
            "version": 1,
            "store": str(store),
            "files": {str(skill_md): {"sha256": sha256_file(skill_md), "kind": "skill:claude"}},
            "links": {},
            "marked_blocks": {},
        },
        plat,
    )

    r = apply_store(store, home, os_name=plat, run_actions=False)
    assert not r.errors
    assert any("keep copy" in w for w in r.warnings)
    assert skill_md.is_file()
    assert stray.read_text(encoding="utf-8") == "user local note\n"


def test_prime_md_preserves_foreign_symlink_target_and_requires_force(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)

    prime_dir = beads_config_dir(home, "linux")
    prime_dir.mkdir(parents=True)
    prime_dest = prime_dir / "PRIME.md"
    if not sys.platform.startswith("win"):
        external = tmp_path / "user-dotfiles-prime.md"
        external.write_text("my custom prime\n", encoding="utf-8")
        prime_dest.symlink_to(external)
        r1 = apply_store(store, home, os_name="linux", run_actions=False)
        assert any("drift" in w for w in r1.warnings)
        assert external.read_text(encoding="utf-8") == "my custom prime\n"
        r2 = apply_store(store, home, os_name="linux", run_actions=False, force=True)
        assert not r2.errors
        assert not prime_dest.is_symlink()
        assert external.read_text(encoding="utf-8") == "my custom prime\n"
    else:
        prime_dest.write_text("my custom prime\n", encoding="utf-8")
        r1 = apply_store(store, home, os_name="linux", run_actions=False)
        assert any("drift" in w for w in r1.warnings)
        assert prime_dest.read_text(encoding="utf-8") == "my custom prime\n"


def test_doctor_respects_no_personal_manifest_even_when_personal_dir_exists(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    add_personal_overlay(store)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/fake" if cmd in ("git", "uv") else None)

    r = apply_store(store, home, os_name="linux", include_personal=False, run_actions=False)
    assert not r.errors
    assert not (home / ".codex").exists()

    _, _, errors = run_doctor(store, home, os_name="linux")
    assert not errors


def test_marked_block_preserves_markdown_hard_break_and_crlf(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    original = b"# User Rules  \r\nKeep hard break  \r\n"
    claude_md = home / ".claude" / "CLAUDE.md"
    claude_md.write_bytes(original)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)

    r = apply_store(store, home, os_name="windows", run_actions=False)
    assert not r.errors
    merged = claude_md.read_bytes()
    assert merged.startswith(b"# User Rules  \r\nKeep hard break  \r\n\r\n<!-- armory:begin -->\r\n")

    u = uninstall_store(home, os_name="windows")
    assert not u.errors
    assert claude_md.read_bytes() == original


def test_no_personal_preserves_previously_installed_personal_files(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    add_personal_overlay(store)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ARMORY_HOME", str(home))

    r1 = apply_store(store, home, os_name="linux", run_actions=False)
    assert not r1.errors
    assert (home / ".claude" / "statusline.py").is_file()

    r2 = apply_store(store, home, os_name="linux", include_personal=False, run_actions=False)
    assert not r2.errors
    assert (home / ".claude" / "statusline.py").is_file()


def test_filtered_apply_keeps_existing_harnesses_and_doctor_handles_unknown_harness(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/fake" if cmd in ("git", "uv") else None)

    plat = current_os()
    apply_store(store, home, all_harnesses=True, os_name=plat, run_actions=False)
    apply_store(store, home, harnesses_filter=["claude"], os_name=plat, run_actions=False)
    remove_dir_link(home / ".codex" / "skills" / "alpha")
    _, _, errors = run_doctor(store, home, os_name=plat)
    assert any("codex: missing" in e for e in errors)

    _, _, bad_errors = run_doctor(store, home, os_name=plat, harnesses_filter=["bogus"])
    assert any("unknown harness" in e for e in bad_errors)


def test_codex_native_mode_prunes_old_copies_and_avoids_duplicates(tmp_path, monkeypatch):
    home = tmp_path / "home"
    store = home / ".agents"
    make_public_store(tmp_path)
    shutil.move(str(tmp_path / "store"), str(store))
    (home / ".codex" / "skills" / ".system").mkdir(parents=True)
    (home / ".codex" / "skills" / ".system" / "keep.md").write_text("codex system\n", encoding="utf-8")
    old_copy = home / ".codex" / "skills" / "alpha" / "SKILL.md"
    old_copy.parent.mkdir(parents=True)
    old_copy.write_bytes((store / "skills" / "alpha" / "SKILL.md").read_bytes())

    plat = current_os()
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/fake" if cmd in ("git", "uv") else None)
    save_manifest(
        home,
        {
            "version": 1,
            "store": str(store),
            "files": {str(old_copy): {"sha256": sha256_file(old_copy), "kind": "skill:codex"}},
            "links": {},
            "marked_blocks": {},
        },
        plat,
    )

    r = apply_store(store, home, harnesses_filter=["codex"], os_name=plat, run_actions=False)
    assert not r.errors
    assert not old_copy.exists()
    assert (home / ".codex" / "skills" / ".system" / "keep.md").is_file()
    assert (store / "skills" / "alpha" / "SKILL.md").is_file()

    oks, warnings, errors = run_doctor(store, home, os_name=plat)
    assert not errors
    assert any("native ~/.agents/skills" in line for line in oks)
    assert not any("duplicate" in w for w in warnings)


def test_copy_to_link_migration_and_corrupt_manifest_never_delete_store_files(tmp_path, monkeypatch):
    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    old_copy = home / ".claude" / "skills" / "alpha" / "SKILL.md"
    old_copy.parent.mkdir(parents=True)
    old_copy.write_bytes((store / "skills" / "alpha" / "SKILL.md").read_bytes())

    plat = current_os()
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    save_manifest(
        home,
        {
            "version": 1,
            "store": str(store),
            "files": {str(old_copy): {"sha256": sha256_file(old_copy), "kind": "skill:claude"}},
            "links": {},
            "marked_blocks": {},
        },
        plat,
    )

    r = apply_store(store, home, harnesses_filter=["claude"], os_name=plat, run_actions=False)
    assert not r.errors
    assert is_dir_link(home / ".claude" / "skills" / "alpha")
    manifest = load_manifest(home, plat)
    assert str(old_copy) not in manifest["files"]

    manifest["files"][str(old_copy)] = {"sha256": sha256_file(store / "skills" / "alpha" / "SKILL.md"), "kind": "skill:claude"}
    save_manifest(home, manifest, plat)

    u = uninstall_store(home, os_name=plat)
    assert not u.errors
    assert not is_dir_link(home / ".claude" / "skills" / "alpha")
    assert (store / "skills" / "alpha" / "SKILL.md").is_file()


def test_link_failure_falls_back_cleanly_to_copy(tmp_path, monkeypatch):
    import armory.deploy as deploy_mod

    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    monkeypatch.setattr(deploy_mod, "create_skill_link", lambda *a, **kw: (_ for _ in ()).throw(OSError("no reparse")))

    r = apply_store(store, home, harnesses_filter=["claude"], os_name="linux", run_actions=False)
    assert not r.errors
    assert any("falling back to copy" in w for w in r.warnings)
    assert (home / ".claude" / "skills" / "alpha" / "SKILL.md").is_file()
    assert not is_dir_link(home / ".claude" / "skills" / "alpha")


def test_strip_marked_text_preserves_paragraph_separation():
    from armory.deploy import strip_marked_text

    middle = "A\n\n<!-- armory:begin -->\nbody\n<!-- armory:end -->\n\nB\n"
    assert strip_marked_text(middle) == "A\n\nB\n"
    leading = "<!-- armory:begin -->\nbody\n<!-- armory:end -->\n\nB\n"
    assert strip_marked_text(leading) == "B\n"


def test_broken_foreign_skill_link_is_replaced_and_force_replaces_live_foreign_skills(tmp_path, monkeypatch):
    if sys.platform.startswith("win"):
        pytest.skip("POSIX symlink test")

    store = make_public_store(tmp_path)
    home = tmp_path / "home"
    skills_dir = home / ".claude" / "skills"
    skills_dir.mkdir(parents=True)

    (skills_dir / "alpha").symlink_to(tmp_path / "deleted-old-target" / "alpha")

    live_foreign_target = tmp_path / "live-foreign-beta"
    live_foreign_target.mkdir()
    (live_foreign_target / "SKILL.md").write_text("custom live foreign beta\n", encoding="utf-8")
    (skills_dir / "beta").symlink_to(live_foreign_target)

    monkeypatch.setenv("ARMORY_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda cmd: None)

    r1 = apply_store(store, home, harnesses_filter=["claude"], os_name="linux", run_actions=False)
    assert not r1.errors, f"expected broken link to be replaced without verify errors, got: {r1.errors}"
    assert (skills_dir / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: alpha\n---\nalpha skill\n"
    assert (skills_dir / "beta" / "SKILL.md").read_text(encoding="utf-8") == "custom live foreign beta\n"
    assert any("foreign link" in w and "--force" in w for w in r1.warnings)

    shutil.rmtree(home / ".claude" / "skills" / "alpha") if not (skills_dir / "alpha").is_symlink() else (skills_dir / "alpha").unlink()
    (skills_dir / "alpha").mkdir()
    (skills_dir / "alpha" / "SKILL.md").write_text("foreign dir alpha\n", encoding="utf-8")

    r2 = apply_store(store, home, harnesses_filter=["claude"], os_name="linux", run_actions=False)
    assert not r2.errors
    assert (skills_dir / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "foreign dir alpha\n"
    assert any("foreign skill directory" in w and "--force" in w for w in r2.warnings)

    r3 = apply_store(store, home, harnesses_filter=["claude"], force=True, os_name="linux", run_actions=False)
    assert not r3.errors
    assert is_dir_link(skills_dir / "alpha")
    assert is_dir_link(skills_dir / "beta")
    assert (skills_dir / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: alpha\n---\nalpha skill\n"
    assert (skills_dir / "beta" / "SKILL.md").read_text(encoding="utf-8") == "---\nname: beta\n---\nbeta skill\n"

    backups = list(home.glob(".armory-backup-*"))
    assert backups
    assert (backups[0] / ".claude" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "foreign dir alpha\n"
    assert str(live_foreign_target) in (backups[0] / ".claude" / "skills" / "beta").read_text(encoding="utf-8")
