# Skill bundles

A bundle is a set of skills and MCP servers that only some repos need. Each
bundle lives here, in one place. Repos link to it, so an edit here reaches
every repo that uses the bundle.

Bundles are kept out of `~/.agents/skills/` because Codex loads every skill in
that folder in every session, wherever you work.

| Bundle | Skills | MCP servers |
|---|---|---|
| `gamedev` | House game-art craft: asset-pipeline, art-review (each repo's facts in its `docs/asset-pipeline.md`), blueprint-3d, tripo | none |
| `elevenlabs` | ElevenLabs audio: music, sound-effects, speech-to-text, text-to-speech, voice-changer | none |
| `fal` | none | fal-ai (video and motion references; asset-pipeline uses it only when motion-ref work starts) |
| `runpod` | Runpod: the `runpod` router, `runpodctl` and 16 `runpod-*` skills, for repos that run GPU or serverless work | none |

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
- A repo can use more than one bundle: run `armory bundle` once for each.

## Take a bundle out of a repo

```sh
armory unbundle fal
git add .agents .claude .codex .mcp.json && git commit -m "chore: drop the fal bundle"
```

It removes the links that point into that bundle and the bundle's MCP servers
from `.mcp.json`, `.claude/settings.json` and `.codex/config.toml`. The repo's
own skills and other servers stay.

## Add, update or remove a skill

`armory update` updates every bundle that has a `skills-lock.json`, with
everything else. The commands below work on one bundle by hand.

The `npx skills` CLI manages the bundle. Run it from the bundle folder, without
`-g`:

```sh
cd ~/.agents/bundles/elevenlabs
npx -y skills@1.7.0 add elevenlabs/skills --skill music -a codex -y
npx -y skills@1.7.0 update -p
npx -y skills@1.7.0 remove music -y
```

Keep only `.agents/skills/` inside each bundle (do not commit `.claude/skills/` symlinks inside bundles; `armory bundle` reads `.agents/skills/` directly).

`skills-lock.json` in the bundle folder records what npx installed. A skill you
write yourself (like `tripo`) goes straight into `.agents/skills/<name>/`.

After an add or a remove, run `armory bundle <name>` again in each repo that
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

Then add skills as above. `armory bundle <name>` finds it. A bundle can also be
MCP servers only: a folder with just an `mcp.toml` (like `fal`).
