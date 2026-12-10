# Agent Armory

**One git-tracked store at `~/.agents` for Claude Code, Codex, and Antigravity (`agy` / T3 Code).**  
Shared rules, a playbook router, 28 skills, 24 engineering principles, and opt-in project bundles — deployed across macOS, Linux, and Windows by a single stdlib-Python `armory` CLI via `uv`.

[![Interactive Field Manual](https://img.shields.io/badge/Field_Manual-Live_Reference-1E4E8C?style=flat-square)](https://kurofune.github.io/agent-armory/REFERENCE.html)
[![Harnesses](https://img.shields.io/badge/Harnesses-Claude_Code_%C2%B7_Codex_%C2%B7_Antigravity-2A3746?style=flat-square)](#whats-inside)
[![Platform](https://img.shields.io/badge/Platform-macOS_%C2%B7_Linux_%C2%B7_Windows-2A3746?style=flat-square)](#install)
[![License: MIT](https://img.shields.io/badge/License-MIT-8C560B?style=flat-square)](LICENSE)

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
  <img alt="Agent Armory architecture: ~/.agents deploys globally to ~/.claude, ~/.codex, and ~/.gemini via armory apply, and attaches opt-in bundles per repository." src="docs/assets/architecture-dark.svg" width="100%">
</picture>

---

## Interactive Field Manual

Browse all **9 playbooks**, **28 skills**, **24 principles**, and the interactive *"What are you doing right now?"* workflow picker in the live Field Manual (or open `REFERENCE.html` locally):

<a href="https://kurofune.github.io/agent-armory/REFERENCE.html">
  <img alt="Armory Field Manual preview — click to open the interactive reference" src="docs/assets/reference-preview.png" width="100%">
</a>

---

## What's inside

| Layer | What you get | How it loads |
|---|---|---|
| **Global rules** ([`AGENTS.md`](AGENTS.md)) | Shared working contract: verify before claiming, cite `file:line`, Conventional Commits, visual proof on UI/art work | Merged into `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md` via marked `<!-- armory:begin/end -->` blocks (your existing rules stay intact) |
| **Commander** ([`skills/commander/`](skills/commander/SKILL.md)) | Task router that dispatches engineering work to **9 playbooks** (`bug-fix`, `feature`, `refactoring`, `investigation`, `perf`, `prototype`, `multi-phase-plan`, `figure-it-out`, `ship`) | Automatic pointer in `AGENTS.md`; playbooks load on demand |
| **28 global skills** ([`skills/`](skills/)) | Standout workflows: `council` (multi-model review), `review-loop`, `full-send`, `full-stop`, `grilling`, `handoff`, `blast-radius`, `arena`, `no-comments`, `playwright-cli`, `frontend-design` | One live source in `~/.agents/skills/`: Codex reads it natively; Claude Code and Antigravity link per-skill directories (POSIX symlinks on macOS/Linux, NTFS junctions via `mklink /J` on Windows — no Developer Mode required, automatic copy fallback on non-NTFS) |
| **24 principles** ([`principles/`](principles/INDEX.md)) | Focused engineering notes + TypeScript guide cited directly by playbooks (`prove-it-works`, `root-cause-fixes`, `model-the-domain`, `separate-before-serializing-shared-state`, …) | Plain markdown; zero idle prompt cost until referenced |
| **Opt-in bundles** ([`bundles/`](bundles/README.md)) | Domain kits attached per repo so they never bloat everyday sessions: **`gamedev`**, **`elevenlabs`**, **`fal`**, and **`runpod`** | Opt-in per project via `armory bundle <name>` |

---

## Install (macOS, Linux, Windows)

**Prerequisite:** `git` (no Homebrew, no `chezmoi`, no admin rights or Windows Developer Mode required).

### macOS & Linux

```sh
curl -fsSL https://raw.githubusercontent.com/kurofune/agent-armory/main/install.sh | sh
```

### Windows (PowerShell)

```powershell
irm https://raw.githubusercontent.com/kurofune/agent-armory/main/install.ps1 | iex
```

The installer installs [`uv`](https://docs.astral.sh/uv/getting-started/installation/) if missing, safely moves any pre-existing `~/.agents` to `~/.agents.bak` and restores your non-conflicting skills into `~/.agents/skills/` (excluded from git so `git pull` stays clean), installs `armory`, and runs `armory apply` + `armory doctor`.

> [!NOTE]
> **Safe by default:** `armory apply` only deploys to harnesses already installed on your machine (pass `--all-harnesses` or `--harness claude` to force one), leaves your `~/.claude/settings.json` and `~/.codex/config.toml` untouched, preserves any existing rules in `CLAUDE.md`/`AGENTS.md`/`GEMINI.md`, and removes only Armory-owned content on `armory uninstall`.
>
> **Windows note:** Core installation (`uv tool install`, `armory apply`, rules merging, NTFS directory junctions for skills, `armory doctor`, `armory uninstall`) needs no Admin rights or Developer Mode (and falls back to copies automatically on non-NTFS volumes). `armory bundle` still creates directory symlinks (requiring Developer Mode on Windows until the follow-up bundle redesign), real-`bd` setup tests run where `bd` is installed, and some third-party skill helper scripts still assume POSIX shells.
>
> **Uninstall note:** `armory uninstall` removes Armory rule blocks, skill links, and unmodified managed files without touching `~/.agents/`. Codex will continue discovering skills natively if `~/.agents/skills/` stays on disk; move or delete `~/.agents` to disable Codex discovery too.

<details>
<summary>Manual install (without piping a script)</summary>

**macOS & Linux** (install [`uv`](https://docs.astral.sh/uv/getting-started/installation/) first if needed, e.g. `curl -LsSf https://astral.sh/uv/install.sh | sh` or `brew install uv`):

```sh
# If ~/.agents already exists, move it aside first: mv ~/.agents ~/.agents.bak
git clone https://github.com/kurofune/agent-armory.git ~/.agents \
  && uv tool install --editable ~/.agents \
  && uv tool update-shell \
  && export PATH="$HOME/.local/bin:$PATH" \
  && armory apply \
  && armory doctor
# If you moved an old ~/.agents aside, restore non-conflicting skills: armory migrate ~/.agents.bak && armory apply
```

**Windows (PowerShell)**:

```powershell
# If $HOME\.agents already exists, move it aside first: Move-Item $HOME\.agents $HOME\.agents.bak
git clone https://github.com/kurofune/agent-armory.git $HOME\.agents
uv tool install --editable $HOME\.agents
uv tool update-shell
$env:Path = "$HOME\.local\bin;$env:Path"
armory apply
armory doctor
# If you moved an old $HOME\.agents aside, restore non-conflicting skills: armory migrate $HOME\.agents.bak; armory apply
```

</details>

---

## Beads (`bd`) — optional persistent task tracking & memory

The Armory works without Beads. When you want persistent graph task tracking and cross-session memory (`bd remember`), install `bd` once per machine:

- **macOS:** `brew install beads`
- **Linux:** `curl -fsSL https://raw.githubusercontent.com/steveyegge/beads/main/scripts/install.sh | bash`
- **Windows (PowerShell):** `irm https://raw.githubusercontent.com/steveyegge/beads/main/install.ps1 | iex` *(or `npm install -g @beads/bd`)*

Then pick one of two explicit per-repo modes (everyday work uses plain `bd`):

| Mode | Command | What it does |
|---|---|---|
| **Shared team repo** | `armory beads team` | Runs `bd init --skip-agents --role maintainer --non-interactive`, disables drifting JSONL export, activates hooks per-user/per-clone so teammates without `bd` never see hook errors. Teammates on fresh clones run `bd bootstrap --yes` and sync with `bd sync`. |
| **Private local-only on a shared repo** | `armory beads local` | Runs `bd init --stealth --skip-agents --skip-hooks --role maintainer --non-interactive --remote=`, sets `dolt.local-only=true` (disabling `bd dolt push`/`bd sync`), writes an untracked `.beads/PRIME.md` forbidding pushes and bead IDs in commits, and leaves `git status` 100% clean. |

---

## Everyday CLI

| Command | What it does |
|---|---|
| `armory diff` / `armory apply` | Preview and deploy rules, skills, and Beads `PRIME.md` to detected harnesses |
| `armory migrate <backup>` | Restore non-conflicting skills from a previous `~/.agents.bak` (excluded from git) |
| `armory doctor` | Read-only check of tools, store layout, `bd` version, and harness parity |
| `armory uninstall` | Strip Armory rule blocks and remove unmodified Armory-managed files |
| `armory beads team` / `local` | Initialize shared team or private local-only Beads in the current git repo |
| `armory bundle <name>` / `unbundle` | Attach or remove a repo-scoped skill + MCP bundle |
| `armory update` | Update Armory global skills and locked bundles (`--system` also updates brew/npm) |
| `armory test` | Run the pytest suite via `uv` |
| `armory publish` | Dry-run (or `--push`) an allowlisted, leak-gated public mirror — see [`docs/publishing.md`](docs/publishing.md) |

---

## Personal workstation overlay (optional)

If you maintain a private fork of Agent Armory and want your own workstation preferences (settings seeds, OS-filtered hooks, Brewfile, personal `AGENTS.md` addendum) restored across your own machines without ever leaking to a public mirror, place a `personal/manifest.toml` at the store root. `armory apply` layers it automatically when present, filters entries by `os` (`darwin`, `linux`, `windows`), and `armory publish` refuses to export `personal/`.

---

## Repository layout

| Path | Role |
|---|---|
| `AGENTS.md` | Cross-harness global operating rules |
| `pyproject.toml` · `src/armory/` | Stdlib-Python cross-platform `armory` CLI |
| `skills/` · `.skill-lock.json` | 28 global skills + Commander router and 9 playbooks |
| `principles/` | 24 engineering principles + 1 TypeScript note |
| `bundles/` | Repo-scoped opt-in skill & MCP bundles ([`bundles/README.md`](bundles/README.md)) |
| `harness/` | Shared global Beads `PRIME.md` template and `ste-concise` output style |
| `harnesses.toml` | Data-only harness registry (Claude Code, Codex, Antigravity) |
| `scripts/` | Skill updaters, audits, `publish.py`, and pytest suites |
| `docs/` | Maintainer conventions, publishing guide ([`docs/publishing.md`](docs/publishing.md)), and README assets |

---

## License & credits

Original work in this repository is licensed under the [MIT License](LICENSE). Commander, the engineering principles, and several standalone skills are adapted from Lauren Tan's (`@poteto`) MIT-licensed `pstack`; `council`, `review-loop`, `full-send`, and `full-stop` are adapted from Theo Browne's MIT-licensed [`t3dotgg/tstack`](https://github.com/t3dotgg/tstack). Vendored third-party skills retain their upstream licenses — see [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md) for full credits and embedded upstream MIT notices.
