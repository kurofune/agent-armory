"""Tests for bootstrap.sh, the fresh-machine entry point.

bootstrap.sh is shell, and the parts worth testing are its branches, not a pure
function — so each test runs the real script inside a throwaway `$HOME` with a
stub `chezmoi` (and `brew`) first on `$PATH`. Nothing here can reach the real
chezmoi, the real Homebrew, or the real store.

`$PATH` is deliberately narrow (the stub directory plus the system bins). The
real chezmoi lives in /opt/homebrew/bin, so leaving that off is what makes
"chezmoi is absent" a testable state.

The store path is not a parameter: bootstrap.sh resolves `${HOME}/.agents` on
purpose, and every .chezmoiscript and symlink downstream does the same. So the
sandbox moves `$HOME`, and the store follows it.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

BOOTSTRAP = Path(__file__).resolve().parent / "bootstrap.sh"

# Enough of a chezmoi to exercise every call bootstrap.sh makes: --version,
# source-path, apply. `source-path` answers from $STUB_SOURCE_PATH so a test can
# say "this machine's config points at someone else's tree".
CHEZMOI_STUB = """#!/bin/sh
printf 'chezmoi %s\\n' "$*" >> "$STUB_LOG"
case "$1" in
  --version) echo "chezmoi version v2.52.0 (stub)" ;;
  source-path)
    if [ -n "${STUB_SOURCE_PATH:-}" ]; then printf '%s\\n' "$STUB_SOURCE_PATH"
    else exit 1; fi ;;
esac
exit 0
"""

# `brew install chezmoi` has to leave a chezmoi on $PATH, or the version check
# right after it would fail for the wrong reason.
BREW_STUB = """#!/bin/sh
printf 'brew %s\\n' "$*" >> "$STUB_LOG"
if [ "$1" = "install" ]; then
  cp "$STUB_CHEZMOI_TEMPLATE" "$STUB_BIN/chezmoi"
  chmod +x "$STUB_BIN/chezmoi"
fi
exit 0
"""

def _write_exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@dataclass
class Sandbox:
    root: Path
    home: Path
    bin: Path
    script: Path
    log: Path

    @property
    def store(self) -> Path:
        return self.home / ".agents"

    @property
    def config(self) -> Path:
        return self.home / ".config" / "chezmoi" / "chezmoi.toml"

    def remove_stub(self, name: str) -> None:
        (self.bin / name).unlink()

    def add_brew(self) -> None:
        _write_exe(self.bin / "brew", BREW_STUB)

    def add_skill_links(self, harness: str, *, targets: int, dangling: int = 0) -> None:
        """Give `$HOME/.<harness>/skills` some links, like a real apply would."""
        skills = self.home / f".{harness}" / "skills"
        skills.mkdir(parents=True)
        for i in range(targets):
            real = self.store / "skills" / f"good-{i}"
            real.mkdir(parents=True, exist_ok=True)
            (skills / f"good-{i}").symlink_to(real)
        for i in range(dangling):
            (skills / f"gone-{i}").symlink_to(self.store / "skills" / f"gone-{i}")

    def add_harnesses_toml(self, text: str) -> None:
        """Give the store a harness registry, and the python3 parity needs.

        The narrow $PATH finds /usr/bin/python3 (3.9, no tomllib), which is
        useless for reading the registry. Linking the test interpreter into
        the stub bin — first on $PATH — models a machine where the Brewfile
        python is installed, which the real apply guarantees before verify.
        """
        (self.store / "harnesses.toml").write_text(text, encoding="utf-8")
        link = self.bin / "python3"
        if not link.exists():
            link.symlink_to(sys.executable)

    def add_config_link(self, rel: str, target: str = "../.agents/x") -> None:
        """Add a `symlink_` source under the store's home/, as chezmoi reads it."""
        p = self.store / "home" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(target + "\n", encoding="utf-8")

    def deploy(self, rel: str, *, dangling: bool = False) -> None:
        """Place under $HOME what a real apply would have placed at `rel`."""
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if dangling:
            p.symlink_to(self.store / "gone")
        else:
            target = self.store / "deployed" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n", encoding="utf-8")
            p.symlink_to(target)

    def run(self, *args: str, source_path: str | None = None) -> subprocess.CompletedProcess:
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "STUB_LOG": str(self.log),
            "STUB_BIN": str(self.bin),
            "STUB_CHEZMOI_TEMPLATE": str(self.root / "chezmoi.template"),
        }
        if source_path is not None:
            env["STUB_SOURCE_PATH"] = source_path
        return subprocess.run(
            [str(self.script), *args], env=env, capture_output=True, text=True, timeout=60
        )

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    """A machine that is ready to bootstrap: store present, chezmoi installed.

    Tests subtract from this (delete the store, remove the chezmoi stub) to
    describe the machine they mean.
    """
    home = tmp_path / "home"
    binv = tmp_path / "bin"
    store = home / ".agents"
    (store / "scripts").mkdir(parents=True)
    binv.mkdir()

    (store / ".chezmoiroot").write_text("home\n", encoding="utf-8")

    # The script under test lives outside the store, so a test can delete the
    # store and still have something to run.
    script = tmp_path / "bootstrap.sh"
    shutil.copy2(BOOTSTRAP, script)

    (tmp_path / "chezmoi.template").write_text(CHEZMOI_STUB, encoding="utf-8")
    _write_exe(binv / "chezmoi", CHEZMOI_STUB)

    return Sandbox(root=tmp_path, home=home, bin=binv, script=script,
                   log=tmp_path / "calls.log")


# ------------------------------------------------------------------ the store

def test_absent_store_exits_one_with_the_clone_command(sandbox: Sandbox):
    # The only recoverable state here is "you have not cloned it yet", so the
    # error has to carry the command that fixes it.
    shutil.rmtree(sandbox.store)

    r = sandbox.run()

    assert r.returncode == 1
    assert str(sandbox.store) in r.stderr
    assert "git clone https://github.com/kurofune/agent-armory.git" in r.stderr


def test_store_without_chezmoiroot_exits_one(sandbox: Sandbox):
    # A directory named .agents is not the store. Without .chezmoiroot chezmoi
    # would apply the repo root instead of home/, so stop before apply.
    (sandbox.store / ".chezmoiroot").unlink()

    r = sandbox.run()

    assert r.returncode == 1
    assert ".chezmoiroot missing" in r.stderr
    assert "chezmoi apply" not in sandbox.calls()


# ---------------------------------------------------------------- 2. chezmoi

def test_no_chezmoi_and_no_brew_exits_one_pointing_at_brew(sandbox: Sandbox):
    sandbox.remove_stub("chezmoi")

    r = sandbox.run()

    assert r.returncode == 1
    assert "https://brew.sh" in r.stderr


def test_no_chezmoi_but_brew_present_installs_it_and_continues(sandbox: Sandbox):
    sandbox.remove_stub("chezmoi")
    sandbox.add_brew()

    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    assert "brew install chezmoi" in sandbox.calls()
    assert "chezmoi apply" in sandbox.calls()


# --------------------------------------------------------------- 3. sourceDir

def test_absent_config_is_written_with_the_store_as_sourcedir(sandbox: Sandbox):
    # The whole reason the script exists: `chezmoi init --source=` does not
    # persist sourceDir, and an unset sourceDir applies an empty source as if
    # it had succeeded.
    assert not sandbox.config.exists()

    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    assert f'sourceDir = "{sandbox.store}"' in sandbox.config.read_text()


def test_config_resolving_to_the_source_root_is_left_alone(sandbox: Sandbox):
    sandbox.config.parent.mkdir(parents=True)
    sandbox.config.write_text("# hand-written\n", encoding="utf-8")

    r = sandbox.run(source_path=str(sandbox.store / "home"))

    assert r.returncode == 0, r.stderr
    assert sandbox.config.read_text() == "# hand-written\n"
    assert "already points at" in r.stdout


def test_config_resolving_to_the_store_itself_is_also_accepted(sandbox: Sandbox):
    # Before the first apply chezmoi reports the store, not store/home.
    sandbox.config.parent.mkdir(parents=True)
    sandbox.config.write_text("# hand-written\n", encoding="utf-8")

    r = sandbox.run(source_path=str(sandbox.store))

    assert r.returncode == 0, r.stderr
    assert "already points at" in r.stdout


def test_config_resolving_elsewhere_refuses_and_does_not_overwrite(sandbox: Sandbox):
    # Someone else's dotfiles. Overwriting would point their chezmoi at this
    # store and apply it over their home directory.
    sandbox.config.parent.mkdir(parents=True)
    sandbox.config.write_text('sourceDir = "/Users/someone/dotfiles"\n', encoding="utf-8")

    r = sandbox.run(source_path="/Users/someone/dotfiles")

    assert r.returncode == 1
    assert sandbox.config.read_text() == 'sourceDir = "/Users/someone/dotfiles"\n'
    assert "chezmoi apply" not in sandbox.calls()
    assert "/Users/someone/dotfiles" in r.stdout


# --------------------------------------------------------- 5. Claude app state

def test_chrome_default_is_turned_off_in_a_fresh_claude_json(sandbox: Sandbox):
    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    state = json.loads((sandbox.home / ".claude.json").read_text())
    assert state == {"claudeInChromeDefaultEnabled": False}


def test_chrome_default_off_keeps_the_other_app_state(sandbox: Sandbox):
    (sandbox.home / ".claude.json").write_text(
        json.dumps({"claudeInChromeDefaultEnabled": True, "theme": "dark"}))

    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    state = json.loads((sandbox.home / ".claude.json").read_text())
    assert state == {"claudeInChromeDefaultEnabled": False, "theme": "dark"}


# --------------------------------------------------------- 4 & 6. apply, verify

def test_happy_path_applies(sandbox: Sandbox):
    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    assert "chezmoi apply" in sandbox.calls()


def test_verify_counts_the_skill_links_of_each_harness(sandbox: Sandbox):
    sandbox.add_skill_links("claude", targets=3)
    sandbox.add_skill_links("codex", targets=2)

    r = sandbox.run()

    assert "claude: 3 skill links, all resolve" in r.stdout
    assert "codex: 2 skill links, all resolve" in r.stdout


def test_verify_reports_broken_skill_links(sandbox: Sandbox):
    # A dangling link is the silent-failure mode this whole store guards
    # against, so verify has to name it rather than count it as a link.
    sandbox.add_skill_links("claude", targets=2, dangling=1)

    r = sandbox.run()

    assert "claude: 1 broken skill links" in r.stdout
    assert "all resolve" not in r.stdout
    # Verification warns; it does not fail the run. Bootstrap is read by a
    # human who still has five manual steps to do after it.
    assert r.returncode == 0, r.stderr


def test_verify_warns_when_a_harness_has_no_skills_directory(sandbox: Sandbox):
    r = sandbox.run()

    assert "claude: no skills dir" in r.stdout
    assert "codex: no skills dir" in r.stdout


def test_verify_counts_the_deployed_config_links(sandbox: Sandbox):
    # The skill links were counted; these eleven never were. A rename in
    # harness/ would ship a dangling CLAUDE.md and bootstrap would print ok.
    sandbox.add_config_link("dot_claude/symlink_CLAUDE.md")
    sandbox.add_config_link("dot_codex/rules/symlink_default.rules")
    sandbox.deploy(".claude/CLAUDE.md")
    sandbox.deploy(".codex/rules/default.rules")

    r = sandbox.run()

    assert "config: 2 links, all resolve" in r.stdout


def test_verify_names_a_config_link_that_never_landed(sandbox: Sandbox):
    sandbox.add_config_link("dot_claude/symlink_CLAUDE.md")

    r = sandbox.run()

    assert f"{sandbox.home}/.claude/CLAUDE.md" in r.stdout
    assert "all resolve" not in r.stdout


def test_verify_names_a_dangling_config_link(sandbox: Sandbox):
    # Placed, but pointing at nothing. This is the state a rename produces, and
    # it is invisible to anything that only asks whether the link exists.
    sandbox.add_config_link("dot_claude/symlink_CLAUDE.md")
    sandbox.deploy(".claude/CLAUDE.md", dangling=True)

    r = sandbox.run()

    assert f"{sandbox.home}/.claude/CLAUDE.md" in r.stdout


def test_verify_maps_only_a_whole_dot_component(sandbox: Sandbox):
    # A blanket dot_ -> . rewrite would mangle a file whose name contains it,
    # and then report the wrong path as broken.
    sandbox.add_config_link("dot_claude/symlink_my_dot_file.md")
    sandbox.deploy(".claude/my_dot_file.md")

    r = sandbox.run()

    assert "config: 1 links, all resolve" in r.stdout


def test_verify_says_so_when_the_store_deploys_no_config_links(sandbox: Sandbox):
    r = sandbox.run()

    assert "config: no links to place" in r.stdout


# ------------------------------------------------------------ 6. skill parity

TWO_HARNESS_TOML = """\
[claude]
home       = "~/.claude"
skills_dir = "skills"
skills     = "*"
enabled    = true

[codex]
home       = "~/.codex"
skills_dir = "skills"
skills     = "*"
enabled    = true
"""


def test_parity_names_the_skills_a_harness_is_missing(sandbox: Sandbox):
    # The live bug this section exists for: claude at N links, codex at N-2,
    # and the per-harness count loop calls both healthy. Parity compares each
    # enabled harness to the store's set and names the gap.
    sandbox.add_skill_links("claude", targets=3)
    sandbox.add_skill_links("codex", targets=2)
    sandbox.add_harnesses_toml(TWO_HARNESS_TOML)

    r = sandbox.run()

    assert "parity: codex: missing good-2" in r.stdout
    assert "verification found problems" in r.stdout
    assert r.returncode == 0, r.stderr


def test_parity_passes_when_every_enabled_harness_matches_the_store(sandbox: Sandbox):
    sandbox.add_skill_links("claude", targets=3)
    sandbox.add_skill_links("codex", targets=3)
    sandbox.add_harnesses_toml(TWO_HARNESS_TOML)

    r = sandbox.run()

    assert "parity: claude: matches the store (3 skills)" in r.stdout
    assert "parity: codex: matches the store (3 skills)" in r.stdout
    assert "verification found problems" not in r.stdout


def test_parity_ignores_disabled_harnesses(sandbox: Sandbox):
    # gemini is registered but disabled; a machine without it is not drifted.
    sandbox.add_skill_links("claude", targets=2)
    sandbox.add_harnesses_toml("""\
[claude]
home       = "~/.claude"
skills_dir = "skills"
skills     = "*"
enabled    = true

[gemini]
home       = "~/.gemini/config"
skills_dir = "skills"
skills     = "*"
enabled    = false
""")

    r = sandbox.run()

    assert "parity: claude: matches the store (2 skills)" in r.stdout
    assert "gemini" not in r.stdout
    assert "verification found problems" not in r.stdout


def test_parity_respects_an_explicit_skills_list(sandbox: Sandbox):
    # A harness that opts into a subset is at parity when it carries exactly
    # that subset, however many skills the store holds.
    sandbox.add_skill_links("claude", targets=3)
    sandbox.add_skill_links("codex", targets=1)
    sandbox.add_harnesses_toml(TWO_HARNESS_TOML.replace(
        '[codex]\nhome       = "~/.codex"\nskills_dir = "skills"\nskills     = "*"',
        '[codex]\nhome       = "~/.codex"\nskills_dir = "skills"\nskills     = ["good-0"]',
    ))

    r = sandbox.run()

    assert "parity: codex: matches the store (1 skills)" in r.stdout
    assert "verification found problems" not in r.stdout


def test_parity_warns_when_an_enabled_harness_has_no_skills_dir(sandbox: Sandbox):
    # Harness enabled in the registry but not present on this machine. Verify
    # warns and moves on — bootstrap must survive a half-installed machine.
    sandbox.add_skill_links("claude", targets=2)
    sandbox.add_harnesses_toml(TWO_HARNESS_TOML)

    r = sandbox.run()

    assert "parity: codex: no skills dir to compare" in r.stdout
    assert "verification found problems" not in r.stdout


def test_parity_is_skipped_without_a_harness_registry(sandbox: Sandbox):
    # No harnesses.toml means nothing defines "enabled". Say so rather than
    # print nothing — silence is how the original gap survived.
    r = sandbox.run()

    assert "parity: skipped" in r.stdout


def test_parity_flags_a_store_owned_link_the_set_does_not_want(sandbox: Sandbox):
    # A leftover link into the store — the skill was removed from the store's
    # set but the link survived. Same-set means both directions.
    sandbox.add_skill_links("claude", targets=2)
    sandbox.add_skill_links("codex", targets=2)
    extra = sandbox.home / ".codex" / "skills" / "gone-0"
    extra.symlink_to(sandbox.store / "skills" / "gone-0")
    sandbox.add_harnesses_toml(TWO_HARNESS_TOML)

    r = sandbox.run()

    assert "parity: codex: not in the wanted set: gone-0" in r.stdout
    assert "verification found problems" in r.stdout


def test_second_run_on_a_configured_machine_changes_nothing(sandbox: Sandbox):
    first = sandbox.run()
    assert first.returncode == 0, first.stderr
    written = sandbox.config.read_text()

    second = sandbox.run(source_path=str(sandbox.store / "home"))

    assert second.returncode == 0, second.stderr
    assert sandbox.config.read_text() == written


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ------------------------------------------------------------------ 5. beads

BD_STUB = """#!/bin/sh
printf 'bd %s @%s\\n' "$*" "$PWD" >> "$STUB_LOG"
exit ${STUB_BD_EXIT:-0}
"""


def _beads_store(sandbox: Sandbox) -> None:
    (sandbox.store / ".beads").mkdir()
    subprocess.run(["git", "init", "-q", str(sandbox.store)], check=True)


def _hooks_path(sandbox: Sandbox) -> str:
    return subprocess.run(
        ["git", "-C", str(sandbox.store), "config", "--get", "core.hooksPath"],
        capture_output=True, text=True).stdout.strip()


def test_beads_are_restored_in_the_store_after_apply(sandbox: Sandbox):
    # A fresh clone has .beads/ config but no database; without this step bd
    # shows an empty tracker and the bd git hooks never run.
    _beads_store(sandbox)
    _write_exe(sandbox.bin / "bd", BD_STUB)

    r = sandbox.run()

    assert r.returncode == 0, r.stderr
    calls = sandbox.calls()
    assert f"bd bootstrap --yes @{sandbox.store}" in calls
    assert calls.index("chezmoi apply") < calls.index(f"bd bootstrap --yes @{sandbox.store}")
    assert _hooks_path(sandbox) == ".beads/hooks"
    assert "verification found problems" not in r.stdout


def test_an_existing_hooks_path_is_kept(sandbox: Sandbox):
    _beads_store(sandbox)
    _write_exe(sandbox.bin / "bd", BD_STUB)
    subprocess.run(["git", "-C", str(sandbox.store), "config", "core.hooksPath", "custom"],
                   check=True)

    sandbox.run()

    assert _hooks_path(sandbox) == "custom"


def test_no_bd_warns_and_fails_verification(sandbox: Sandbox):
    _beads_store(sandbox)

    r = sandbox.run()

    assert "no bd on PATH" in r.stdout
    assert "verification found problems" in r.stdout


def test_a_failed_bd_bootstrap_fails_verification(sandbox: Sandbox):
    _beads_store(sandbox)
    _write_exe(sandbox.bin / "bd", BD_STUB.replace("${STUB_BD_EXIT:-0}", "1"))

    r = sandbox.run()

    assert "bd bootstrap failed" in r.stdout
    assert "verification found problems" in r.stdout


def test_preexisting_harness_config_stops_without_yes_and_backs_up_with_yes(sandbox: Sandbox):
    claude_settings = sandbox.home / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    claude_settings.write_text('{"custom": true}\n', encoding="utf-8")

    refused = sandbox.run()
    assert refused.returncode == 1
    assert "existing harness files would be overwritten" in refused.stderr
    assert "chezmoi apply" not in sandbox.calls()
    assert not sandbox.config.exists()

    accepted = sandbox.run("--yes")
    assert accepted.returncode == 0, accepted.stderr
    backups = sorted(sandbox.home.glob(".agents-backup-*"))
    assert len(backups) == 1
    assert (backups[0] / ".claude" / "settings.json").read_text(encoding="utf-8") == '{"custom": true}\n'
    assert "chezmoi apply" in sandbox.calls()
