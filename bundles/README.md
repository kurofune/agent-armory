# Skill bundles

A bundle is a set of skills and MCP servers that only some repos need. Each
bundle lives here, in one place. Repos link to it, so an edit here reaches
every repo that uses the bundle.

Bundles are kept out of `~/.agents/skills/` because Codex loads every skill in
that folder in every session, wherever you work.

| Bundle | Skills | MCP servers |
|---|---|---|
| `gamedev` | Art: asset-pipeline, art-review (each repo's facts in its `docs/asset-pipeline.md`); tripo; ElevenLabs: music, sound-effects, speech-to-text, text-to-speech, voice-changer; Runpod: 16 skills | fal-ai |

## Hook up a new repo

```sh
mkdir my-game && cd my-game && git init
armory bundle gamedev
git add .agents .claude .codex .mcp.json && git commit -m "chore: hook up gamedev bundle"
```

- Run it from anywhere inside the repo. It works on the repo root.
- Commit the result. Worktrees and clones on this machine then get the bundle
  with no extra step. (The links are absolute paths into `~/.agents`.)
- Codex reads the repo's `.codex/config.toml` only when it trusts the repo. Say
  yes the first time Codex asks.
- `armory bundle` with no argument lists the bundles.

## Add, update or remove a skill

`armory update` updates every bundle, with everything else. The commands below
work on one bundle by hand.

The `npx skills` CLI manages the bundle. Run it from the bundle folder, without
`-g`:

```sh
cd ~/.agents/bundles/gamedev
npx -y skills@1.7.0 add elevenlabs/skills --skill music -a claude-code -a codex -y
npx -y skills@1.7.0 update -p
npx -y skills@1.7.0 remove music -y
```

`skills-lock.json` in the bundle folder records what npx installed. A skill you
write yourself (like `tripo`) goes straight into `.agents/skills/<name>/`.

After an add or a remove, run `armory bundle gamedev` again in each repo that
uses the bundle, and commit. A rerun also drops links to skills that left the
bundle. An update needs no rerun, because the links point at the bundle.

## Add an MCP server

Add a table to the bundle's `mcp.toml`, then rerun `armory bundle`:

```toml
[fal-ai]
url = "https://mcp.fal.ai/mcp"
bearer_token_env_var = "FAL_KEY"
```

The script writes it into `.mcp.json` (Claude Code, pre-approved in
`.claude/settings.json`) and `.codex/config.toml` (Codex). The key stays in your
environment, never in the repo.

## Make a new bundle

```sh
mkdir -p ~/.agents/bundles/<name>/.agents/skills
```

Then add skills as above. `armory bundle <name>` finds it.
