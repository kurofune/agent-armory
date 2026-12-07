# Agent Armory

**One git-tracked store at `~/.agents` for Claude Code, Codex, and Gemini/Antigravity.**  
Shared rules, a playbook router, 28 skills, 24 engineering principles, and opt-in project bundles — deployed via `chezmoi` so harness directories stay disposable.

[![Interactive Field Manual](https://img.shields.io/badge/Field_Manual-Live_Reference-1E4E8C?style=flat-square)](https://kurofune.github.io/agent-armory/REFERENCE.html)
[![Harnesses](https://img.shields.io/badge/Harnesses-Claude_Code_%C2%B7_Codex_%C2%B7_Gemini-2A3746?style=flat-square)](#whats-inside)
[![Platform](https://img.shields.io/badge/Platform-macOS_%2B_Homebrew-2A3746?style=flat-square)](#install)
[![License: MIT](https://img.shields.io/badge/License-MIT-8C560B?style=flat-square)](LICENSE)

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
  <img alt="Agent Armory architecture: ~/.agents deploys globally to ~/.claude, ~/.codex, and ~/.gemini via chezmoi, and attaches opt-in bundles per repository." src="docs/assets/architecture-dark.svg" width="100%">
</picture>

---

## Interactive Field Manual

Browse all **9 playbooks**, **28 skills**, **24 principles**, and the interactive *"What are you doing right now?"* workflow picker in the live Field Manual (or locally with `open ~/.agents/REFERENCE.html`):

<a href="https://kurofune.github.io/agent-armory/REFERENCE.html">
  <img alt="Armory Field Manual preview — click to open the interactive reference" src="docs/assets/reference-preview.png" width="100%">
</a>

---

## What's inside

| Layer | What you get | How it loads |
|---|---|---|
| **Global rules** ([`AGENTS.md`](AGENTS.md)) | Shared working contract: verify before claiming, cite `file:line`, Conventional Commits, visual proof on UI/art work | Linked to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md` |
| **Commander** ([`skills/commander/`](skills/commander/SKILL.md)) | Task router that dispatches engineering work to **9 playbooks** (`bug-fix`, `feature`, `refactoring`, `investigation`, `perf`, `prototype`, `multi-phase-plan`, `figure-it-out`, `ship`) | Automatic pointer in `AGENTS.md`; playbooks load on demand |
| **28 global skills** ([`skills/`](skills/)) | Standout workflows: `council` (multi-model review), `review-loop`, `full-send`, `full-stop`, `grilling`, `handoff`, `blast-radius`, `arena`, `no-comments`, `playwright-cli`, `frontend-design` | Symlinked into every enabled harness in [`harnesses.toml`](harnesses.toml) |
| **24 principles** ([`principles/`](principles/INDEX.md)) | Focused engineering notes + TypeScript guide cited directly by playbooks (`prove-it-works`, `root-cause-fixes`, `model-the-domain`, `separate-before-serializing-shared-state`, …) | Plain markdown; zero idle prompt cost until referenced |
| **Opt-in bundles** ([`bundles/`](bundles/README.md)) | Domain kits attached per repo so they never bloat everyday sessions. Ships with **`gamedev`** (3D/2D `asset-pipeline`, blind `art-review`, `blueprint-3d`, Tripo), **`elevenlabs`** (audio skills), **`fal`** (the `fal-ai` MCP server) and **`runpod`** (GPU and serverless skills) | Opt-in per project via `armory bundle <name>` |

---

## Install

> [!WARNING]
> **Read before running `bootstrap.sh`:**
> - **Platform:** macOS with Homebrew is supported today (Linux hooks are guarded via [`.chezmoiignore`](home/.chezmoiignore); ensure `~/.local/bin` is on `PATH`).
> - **Replaces harness configs (with backup & prompt):** `chezmoi apply` deploys `~/.claude/settings.json`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, hooks, and skills. Any pre-existing unmanaged files are listed, backed up to `~/.agents-backup-<timestamp>/`, and confirmed before replacing (pass `--yes` for unattended runs).
> - **Opinionated defaults:** [`AGENTS.md`](AGENTS.md) instructs agents to commit, push, and enable auto-merge once gates are green (unless told to hold), and [`home/dot_claude/private_settings.json`](home/dot_claude/private_settings.json) enables `defaultMode: "auto"`, `skipDangerousModePermissionPrompt: true`, and `remoteControlAtStartup: true`. `bootstrap.sh` also runs `brew bundle` from [`Brewfile`](Brewfile) and disables Claude-in-Chrome in `~/.claude.json`. **Edit those files first if you want different defaults.**
> - **Fixed store path & opt-in GUI secrets:** The store must live at `~/.agents`. No macOS login LaunchAgent is installed by default; run `armory secrets-gui enable` later if you want Dock-launched GUI apps to inherit `~/.config/agents/secrets.env`.

```sh
git clone https://github.com/kurofune/agent-armory.git ~/.agents
~/.agents/scripts/bootstrap.sh
```

---

## Everyday CLI

| Command | What it does |
|---|---|
| `armory diff` / `armory apply` | Preview and deploy edits made inside `~/.agents` |
| `armory bundle gamedev` | Attach a repo-scoped skill + MCP bundle to the current git repo |
| `armory unbundle fal` | Take a bundle's skill links and MCP servers out of the current git repo |
| `armory update` | Update global skills, bundle skills, Homebrew, and global npm (commits nothing) |
| `armory test` | Run the full pytest suite covering bootstrap, apply, bundles, and publish |
| `armory secrets-gui enable` | *(macOS, opt-in)* Install LaunchAgent so GUI apps inherit `~/.config/agents/secrets.env` |
| `armory publish` | Dry-run (or `--push`) an allowlisted, leak-gated public mirror — see [`docs/publishing.md`](docs/publishing.md) |

---

## Repository layout

| Path | Role |
|---|---|
| `AGENTS.md` | Cross-harness global operating rules |
| `skills/` · `.skill-lock.json` | 28 global skills + Commander router and 9 playbooks |
| `principles/` | 24 engineering principles + 1 TypeScript note |
| `bundles/` | Repo-scoped opt-in skill & MCP bundles ([`bundles/README.md`](bundles/README.md)) |
| `harness/` | Per-harness hooks, statusline, output styles, Codex rules, the global `bd prime` template, opt-in macOS secrets template |
| `home/` | `chezmoi` source root (`.chezmoiroot`) deploying settings, symlinks, and bootstrap scripts |
| `bin/` | CLI wrappers linked into `~/.local/bin` (`armory`, `bd`, `bd-adopt`) |
| `scripts/` | `bootstrap.sh`, skill updaters, audits, `publish.py`, and pytest suites |
| `docs/` | Maintainer conventions, publishing guide ([`docs/publishing.md`](docs/publishing.md)), and README assets |

---

## License & credits

Original work in this repository is licensed under the [MIT License](LICENSE). Commander, the engineering principles, and several standalone skills are adapted from Lauren Tan's (`@poteto`) MIT-licensed `pstack`; `council`, `review-loop`, `full-send`, and `full-stop` are adapted from Theo Browne's MIT-licensed [`t3dotgg/tstack`](https://github.com/t3dotgg/tstack). Vendored third-party skills retain their upstream licenses — see [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md) for full credits and embedded upstream MIT notices.
