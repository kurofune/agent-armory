# Agent Armory

One store for global coding-agent config: rules, skills, engineering principles, and harness settings for Claude Code, Codex, and Gemini/Antigravity. The store lives at `~/.agents`. The `armory` CLI deploys it into `~/.claude`, `~/.codex`, `~/.gemini`, and `~/.local/bin` through chezmoi, so those harness directories stay disposable.

For a visual guide to the philosophy, the 9 playbooks, 28 skills, 24 principles (+ TypeScript note), and dual transport rules, open [`REFERENCE.html`](REFERENCE.html) in a browser (`open ~/.agents/REFERENCE.html`).

## Before you install

- **Platform:** **macOS with Homebrew** is the supported platform today (Linux support is planned; `.chezmoiignore` guards macOS-only hooks). Ensure `~/.local/bin` is on your `PATH` for `armory` and `bd`.
- **Replaces harness config (with backup & prompt):** `bootstrap.sh` runs `chezmoi apply`, which writes `~/.claude/settings.json` and links `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md`, hooks, and skills. Any pre-existing unmanaged files are listed, backed up to `~/.agents-backup-<timestamp>/`, and confirmed before replacing (pass `--yes` for unattended runs).
- **Opinionated defaults — read before applying:** `AGENTS.md` instructs agents to commit, push, and enable auto-merge once gates are green (unless told to hold), and `home/dot_claude/private_settings.json` enables `defaultMode: "auto"`, `skipDangerousModePermissionPrompt: true`, and `remoteControlAtStartup: true`. `bootstrap.sh` also turns off Claude-in-Chrome by default in `~/.claude.json` and runs `brew bundle` from `Brewfile`. Edit those files to your taste before applying.
- **Fixed store path:** the store must live at `~/.agents`.
- **Opt-in macOS GUI secrets:** no login LaunchAgent is installed by default; run `armory secrets-gui enable` later if you want Dock-launched GUI apps on macOS to inherit `~/.config/agents/secrets.env`.

## Install

```sh
git clone https://github.com/kurofune/agent-armory.git ~/.agents
~/.agents/scripts/bootstrap.sh
```

## Layout

- `AGENTS.md` — global cross-harness rules (Claude loads via `~/.claude/CLAUDE.md`, Codex via `~/.codex/AGENTS.md`, Gemini/Antigravity via `~/.gemini/GEMINI.md`).
- `skills/` + `.skill-lock.json` — global skills linked into every enabled harness listed in `harnesses.toml`. `skills/commander/` is the router: it matches an engineering task to one of 9 playbooks.
- `principles/` — 24 engineering principles + 1 TypeScript note that the playbooks cite.
- `bundles/` — repo-scoped skill and MCP bundles (e.g., `gamedev`); attach to a repo with `armory bundle <name>`.
- `harness/` — per-harness config (`claude/` hooks, statusline, `ste-concise` output style; `codex/` config seed, hooks, rules; `secrets/setenv-gui.sh`).
- `home/` — chezmoi source root (`.chezmoiroot`). `home/dot_claude/private_settings.json` deploys to `~/.claude/settings.json`; `home/.chezmoiscripts/` runs Brewfile deps, skill symlink reconciliation, Codex one-time seed, and Claude plugins.
- `bin/` — CLI helpers linked into `~/.local/bin` (`armory`, `bd`, `bd-adopt`).
- `scripts/` — `bootstrap.sh`, skill updaters, `foundation_check.py`, `home_audit.py`, `publish.py`, and pytest suites.

## Common commands

```sh
# Fresh machine setup (installs chezmoi via Homebrew, applies home/, verifies links)
~/.agents/scripts/bootstrap.sh

# Preview and apply edits made in ~/.agents
armory diff
armory apply

# Update global skills, bundle skills, Homebrew, and global npm (commits nothing)
armory update

# Attach a repo-scoped bundle (e.g., gamedev)
armory bundle gamedev

# Run the test suite
armory test

# Preview, then publish, a public copy of the store
armory publish
armory publish --push

# macOS: opt-in LaunchAgent to expose ~/.config/agents/secrets.env to GUI apps
armory secrets-gui enable
```

## Conventions

- **Edit here, never in `~/.claude` or `~/.codex`.** `~/.claude/settings.json` is copied (not symlinked) because Claude Code writes to it; `~/.codex/config.toml` is seeded once.
- **Relative symlinks only.** Every `symlink_` entry under `home/` resolves inside `~/.agents` so clones stay portable.
- **Secrets live outside git** in `~/.config/agents/secrets.env` (mode 600), sourced by `~/.zshenv` for shells and optionally loaded for macOS GUI apps via `armory secrets-gui enable`.

## Publish a public copy

`armory publish` sends a copy of a private store to a separate public repo. The flow is one way: the private store is the source, and the public repo is only written by this command. A store with no `publish.toml` has nothing to publish.

`publish.toml` at the store root holds the whole policy. It stays private because it names what must not leak.

1. **Allowlist.** Only tracked files under the `include` paths go out. A new top-level file stays private until you list it.
2. **Rewrites.** Ordered regex replacements run on every text file (a personal name becomes "the user", the private clone URL becomes the public one).
3. **Leak gate.** Every exported path, link target, and line, plus the commit author and subject, is matched against `deny.patterns` after the rewrites. The name of each project folder under `deny.project_roots` is denied too, so a new private project is covered without an edit. A file that is not UTF-8 text fails, because the gate cannot read it. One hit stops the publish and prints `file:line`.
4. **Check.** The `check` command runs inside the exported tree. The export must pass its own test suite. The check cannot change what is published.
5. **Sync.** The result is staged on top of the public repo's branch, and the diff is shown. Without `--push`, nothing leaves the machine.

The export is the committed `HEAD`, so uncommitted work never goes out. `--push` needs the `source_branch` checked out. Each public commit carries the author from `publish.toml` and the subject `sync: armory <short sha>`, so private commit messages and identities stay private. `armory publish --out DIR` keeps the exported tree for inspection, and `--target PATH` rehearses against a local bare repo.

If the public repo gets a pull request you want, apply the change in the private store. The next publish then carries it.

## Licence and third-party skills

The original work in this repo is under the MIT licence (`LICENSE`). Commander, the engineering principles, and several standalone skills are adapted from Lauren Tan's (`@poteto`) MIT-licensed `pstack`. Skills installed from other projects keep the licences of their sources. [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md) credits each one and includes upstream MIT notices.
