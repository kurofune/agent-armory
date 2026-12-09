# Conventions & Publishing

Internal operating conventions for maintaining an Armory store, plus the one-way publish pipeline for mirroring a private store to a public repository.

## Store conventions

- **Edit here, never in `~/.claude`, `~/.codex`, or `~/.gemini`.** Run `armory apply` after edits to sync copies and verify parity via SHA-256 manifest; app-rewritten files (`~/.claude/settings.json`, `~/.codex/config.toml`) are seeded once and drift-checked rather than clobbered.
- **Private workstation config lives under `personal/`.** Everything in `personal/` (`personal/manifest.toml`, OS-filtered hooks, settings seeds, personal `AGENTS.md` addendum, `Brewfile`) stays strictly private and is rejected by `scripts/publish.py` if ever included.
- **Secrets live outside git** in `~/.config/agents/secrets.env` (mode `600`), sourced by `~/.zshenv` for shells and optionally loaded for macOS GUI apps via `armory secrets-gui enable`.

## Publishing a public copy

`armory publish` sends an allowlisted, sanitized copy of a private store to a separate public repo. The flow is strictly one-way: the private store is the source, and the public repo is only written by this command. A store with no committed `publish.toml` has nothing to publish.

`publish.toml` at the store root holds the whole policy and stays private because it names what must not leak.

1. **Allowlist.** Only tracked files under `include` paths go out. Any new top-level file stays private until explicitly listed, and `scripts/publish.py` explicitly rejects any `personal/` path.
2. **Rewrites.** Ordered regex replacements run on every UTF-8 text file (e.g., personal names become `"the user"`, private clone URLs become public ones).
3. **Leak gate.** Every exported path, link target, and line — plus commit author and subject — is matched against `deny.patterns` after rewrites. Project folder names under `deny.project_roots` are denied automatically so new private repos are covered without editing the manifest. Any non-UTF-8 file fails the gate unless its exact path is listed in `deny.allow_binary`. One hit aborts the publish and prints `file:line`.
4. **Check.** The `check` command runs inside the exported tree and must pass its own test suite. The check cannot modify what is published.
5. **Sync.** The result is staged on top of the target branch, and the full file stat is printed. Without `--push`, nothing leaves the machine.

### Commands

```sh
# Dry run: export, rewrite, leak gate, run tests inside the export, print tree hash & diff
armory publish

# One line: how many commits to the published paths the public copy is behind
armory publish --status

# Push the exact tree hash you just reviewed
armory publish --push --expect-tree <tree-hash>

# Inspect the exported tree on disk
armory publish --out /tmp/armory-export

# Rehearse against a local bare repo
armory publish --target /tmp/test-public.git --push
```

### Guarantees

- The export reads the committed `HEAD` only — uncommitted work never leaves the machine.
- `--push` requires `source_branch` to be checked out and always runs the check command.
- Public commits carry the manifest's `author_name` / `author_email`, UTC timestamps, and generated subjects (`sync: armory <short sha>`), keeping private commit history and personal email addresses out of the public repo.
- If the target branch already has a commit authored by a different email (e.g., a GitHub web-UI initial commit), `--push` refuses to build on top of it.
- To accept a pull request from the public repo, apply the change in the private store; the next publish carries it out.
