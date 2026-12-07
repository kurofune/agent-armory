"""End-to-end: the real bootstrap.sh, the real chezmoi, a throwaway $HOME.

Every other suite here stubs chezmoi, so nothing checked the store's central
claim — clone it, run bootstrap, done. That claim rested on one hand-run
recorded in README.md. This makes it repeatable.

What is real: chezmoi, python3, the store's own tree, all five .chezmoiscripts,
and bootstrap.sh itself. What is stubbed: `brew` and `claude`, the two commands
that would reach outside the sandbox. The store is copied without .git.

$PATH is deliberately narrow — the stub directory plus the system bins, with
chezmoi and python3 linked into the stub directory rather than the whole of
/opt/homebrew added. That is what makes the real brew unreachable.

The apply is done once per module and then asserted many times, because an
apply costs a few seconds and the assertions cost nothing. `test_second_apply_*`
gets its own sandbox, since it is about what a second apply does.

It costs about 5 seconds, so it runs with the rest of the suite rather than
behind a flag. On a machine without chezmoi every test here skips.

    uv run --no-project --with pytest python -m pytest scripts/test_apply.py -q
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from test_harness_links import deployed_dir

STORE = Path(__file__).resolve().parent.parent
SOURCE = STORE / "home"
CONFIG_LINKS = sorted(SOURCE.rglob("symlink_*"))
SKILLS = sorted(d.name for d in (STORE / "skills").iterdir()
                if d.is_dir() and not d.name.startswith("."))

pytestmark = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="needs a real chezmoi"
)

BREW_STUB = """#!/bin/sh
printf 'brew %s\\n' "$*" >> "$STUB_LOG"
exit 0
"""

# `marketplace list` prints nothing, so every entry in marketplaces.list looks
# unregistered and the script takes its `add` branch — the one worth checking.
CLAUDE_STUB = """#!/bin/sh
printf 'claude %s\\n' "$*" >> "$STUB_LOG"
exit 0
"""


def _write_exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@dataclass
class Applied:
    home: Path
    store: Path
    log: Path
    env: dict
    result: subprocess.CompletedProcess | None = None
    _read: int = 0

    def apply(self) -> subprocess.CompletedProcess:
        self.result = subprocess.run(
            [str(self.store / "scripts" / "bootstrap.sh")],
            env=self.env, capture_output=True, text=True, timeout=300,
        )
        return self.result

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def calls_since(self) -> list[str]:
        """Stub calls made since the last time this was asked. Cursor, not diff."""
        seen = self.calls()
        fresh = seen[self._read:]
        self._read = len(seen)
        return fresh

    def links(self, harness: str) -> list[Path]:
        rel = ".gemini/config/skills" if harness == "gemini" else f".{harness}/skills"
        d = self.home / rel
        return sorted(d.iterdir()) if d.is_dir() else []


def _sandbox(tmp: Path) -> Applied:
    home = tmp / "home"
    binv = tmp / "bin"
    home.mkdir()
    binv.mkdir()

    # The store path is not configurable — every .chezmoiscript resolves
    # ${HOME}/.agents — so the sandbox moves $HOME and the store follows it.
    shutil.copytree(
        STORE, home / ".agents", symlinks=True,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"),
    )

    _write_exe(binv / "brew", BREW_STUB)
    _write_exe(binv / "claude", CLAUDE_STUB)
    (binv / "chezmoi").symlink_to(shutil.which("chezmoi"))
    (binv / "python3").symlink_to(sys.executable)

    log = tmp / "calls.log"
    env = {
        "HOME": str(home),
        "PATH": f"{binv}:/usr/bin:/bin:/usr/sbin:/sbin",
        "STUB_LOG": str(log),
    }
    return Applied(home=home, store=home / ".agents", log=log, env=env)


def _run(tmp: Path) -> Applied:
    box = _sandbox(tmp)
    box.apply()
    return box


@pytest.fixture(scope="module")
def applied(tmp_path_factory) -> Applied:
    return _run(tmp_path_factory.mktemp("apply"))


# ------------------------------------------------------------------ the apply

def test_bootstrap_succeeds_on_a_fresh_machine(applied: Applied):
    assert applied.result.returncode == 0, applied.result.stderr + applied.result.stdout


def test_it_writes_the_chezmoi_config_before_applying(applied: Applied):
    # The trap the whole script exists for: without this file chezmoi applies an
    # empty source and reports success.
    cfg = applied.home / ".config" / "chezmoi" / "chezmoi.toml"
    assert f'sourceDir = "{applied.store}"' in cfg.read_text(encoding="utf-8")


# ------------------------------------------------------------------- skills

@pytest.mark.parametrize("harness", ["claude", "codex", "gemini"])
def test_every_skill_is_linked_in_one_pass(applied: Applied, harness: str):
    # The run_after_ ordering test, and the reason this file exists. With a
    # plain run_ prefix the script runs before chezmoi creates ~/.claude, takes
    # its "harness absent, skipping" branch, and the apply exits 0 having linked
    # NOTHING. One pass has to be enough.
    assert [p.name for p in applied.links(harness)] == SKILLS


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini"])
def test_every_skill_link_resolves(applied: Applied, harness: str):
    broken = [p.name for p in applied.links(harness) if not p.exists()]
    assert broken == []


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini"])
def test_every_skill_link_is_relative(applied: Applied, harness: str):
    # An absolute link would work here and break under any other $HOME. This is
    # the assertion a sandbox is uniquely able to make honestly.
    absolute = [p.name for p in applied.links(harness) if os.readlink(p).startswith("/")]
    assert absolute == []


@pytest.mark.parametrize("harness,prefix", [
    ("claude", "../../.agents/skills/"),
    ("codex", "../../.agents/skills/"),
    ("gemini", "../../../.agents/skills/"),
])
def test_the_skill_links_point_at_the_store(applied: Applied, harness: str, prefix: str):
    for p in applied.links(harness):
        assert os.readlink(p) == f"{prefix}{p.name}"


# ------------------------------------------------------------- config links

def test_the_store_has_config_links_to_place():
    assert len(CONFIG_LINKS) >= 11


@pytest.mark.parametrize("src", CONFIG_LINKS,
                         ids=[str(p.relative_to(SOURCE)) for p in CONFIG_LINKS])
def test_each_config_link_lands_and_resolves(applied: Applied, src: Path):
    deployed = applied.home / deployed_dir(src) / src.name[len("symlink_"):]
    assert deployed.is_symlink(), f"{deployed} is not a symlink"
    assert not os.readlink(deployed).startswith("/"), os.readlink(deployed)
    assert deployed.exists(), f"{deployed} dangles"


def test_settings_json_is_copied_not_linked(applied: Applied):
    # Claude Code writes settings.json itself. A symlink would send the app's
    # writes into the repo.
    settings = applied.home / ".claude" / "settings.json"
    assert settings.is_file()
    assert not settings.is_symlink()


def test_the_bd_prime_template_is_linked_where_bd_reads_it(applied: Applied):
    config = "Library/Application Support" if sys.platform == "darwin" else ".config"
    link = applied.home / config / "beads/PRIME.md"
    assert link.is_symlink(), f"{link} is not a symlink"
    assert not os.readlink(link).startswith("/"), os.readlink(link)
    assert link.resolve() == (applied.store / "harness/beads/PRIME.md").resolve()


def test_a_hand_written_global_prime_template_is_kept_aside(tmp_path: Path):
    home = tmp_path / "home"
    template = home / ".agents/harness/beads/PRIME.md"
    template.parent.mkdir(parents=True)
    template.write_text("# Store\n")
    config = home / ("Library/Application Support" if sys.platform == "darwin" else ".config") / "beads"
    config.mkdir(parents=True)
    (config / "PRIME.md").write_text("# Mine\n")

    script = SOURCE / ".chezmoiscripts/run_after_25-link-beads-prime.sh"
    for _ in range(2):
        subprocess.run([str(script)], env={"HOME": str(home), "PATH": os.environ["PATH"]}, check=True, capture_output=True)

    assert (config / "PRIME.md.before-armory").read_text() == "# Mine\n"
    assert (config / "PRIME.md").read_text() == "# Store\n"


# ------------------------------------------------------ the run_once scripts

def test_it_installs_the_brewfile(applied: Applied):
    assert any(
        c.startswith("brew bundle") and "Brewfile" in c for c in applied.calls()
    ), applied.calls()


def test_it_seeds_the_codex_config(applied: Applied):
    live = applied.home / ".codex" / "config.toml"
    seed = applied.store / "harness" / "codex" / "config.seed.toml"
    assert live.read_text(encoding="utf-8") == seed.read_text(encoding="utf-8")
    assert not live.is_symlink()


def test_the_codex_config_is_private(applied: Applied):
    mode = (applied.home / ".codex" / "config.toml").stat().st_mode
    assert stat.S_IMODE(mode) == 0o600


def test_it_replays_every_marketplace(applied: Applied):
    listed = (applied.store / "harness" / "claude" / "marketplaces.list")
    wanted = [
        ln.strip() for ln in listed.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    added = [c for c in applied.calls() if c.startswith("claude plugin marketplace add")]
    assert len(added) == len(wanted), applied.calls()
    for source in wanted:
        assert any(source in c for c in added), source


# -------------------------------------------------------------- second apply

def test_second_apply_changes_nothing(tmp_path: Path):
    # Idempotence is what makes bootstrap safe to re-run, which is the whole
    # recovery story: delete ~/.claude, apply, the config half is back.
    box = _run(tmp_path)
    assert box.result.returncode == 0, box.result.stderr + box.result.stdout
    before = _snapshot(box.home)

    box.apply()

    assert box.result.returncode == 0, box.result.stderr + box.result.stdout
    assert _snapshot(box.home) == before


# ----------------------------------------------- data files the scripts read

# Two scripts read a file that is NOT part of their own content: 10-deps reads
# Brewfile, 40-claude-plugins reads marketplaces.list. chezmoi keys a script on
# its rendered content, so `run_once_` there means "add a formula and no machine
# that already applied ever installs it". Each script hashes its data file into
# a comment, which is what makes the rendered content change with the data.

@pytest.fixture(scope="module")
def reruns(tmp_path_factory) -> dict[str, list[str]]:
    """Four applies. Returns the stub calls each one made."""
    box = _sandbox(tmp_path_factory.mktemp("rerun"))
    phases = {}

    box.apply()
    phases["first"] = box.calls_since()

    box.apply()
    phases["unchanged"] = box.calls_since()

    brewfile = box.store / "Brewfile"
    brewfile.write_text(brewfile.read_text(encoding="utf-8") + 'brew "tree"\n',
                        encoding="utf-8")
    box.apply()
    phases["brewfile-edited"] = box.calls_since()

    listed = box.store / "harness" / "claude" / "marketplaces.list"
    listed.write_text(listed.read_text(encoding="utf-8") + "example/added\n",
                      encoding="utf-8")
    box.apply()
    phases["marketplaces-edited"] = box.calls_since()

    return phases


def _brew(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("brew bundle")]


def _plugins(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("claude plugin marketplace add")]


def test_the_first_apply_runs_both_data_driven_scripts(reruns):
    assert _brew(reruns["first"])
    assert _plugins(reruns["first"])


def test_an_apply_with_nothing_changed_runs_neither(reruns):
    # The reason these are not plain `run_` scripts. brew bundle on every apply
    # is slow enough that you stop running apply.
    assert _brew(reruns["unchanged"]) == []
    assert _plugins(reruns["unchanged"]) == []


def test_editing_the_brewfile_reinstalls_the_deps(reruns):
    assert _brew(reruns["brewfile-edited"])


def test_editing_the_brewfile_does_not_replay_the_marketplaces(reruns):
    # Keyed on its own data file, not on "something changed somewhere".
    assert _plugins(reruns["brewfile-edited"]) == []


def test_editing_the_marketplaces_replays_them(reruns):
    assert any("example/added" in c for c in _plugins(reruns["marketplaces-edited"]))


def test_editing_the_marketplaces_does_not_reinstall_the_deps(reruns):
    assert _brew(reruns["marketplaces-edited"]) == []


def _snapshot(home: Path) -> dict[str, str]:
    """Every path under the harness homes, and what each one is."""
    out: dict[str, str] = {}
    for harness in (".claude", ".codex", ".gemini"):
        root = home / harness
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            key = str(p.relative_to(home))
            if p.is_symlink():
                out[key] = f"link -> {os.readlink(p)}"
            elif p.is_dir():
                out[key] = "dir"
            else:
                out[key] = f"file {p.stat().st_size}"
    return out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
