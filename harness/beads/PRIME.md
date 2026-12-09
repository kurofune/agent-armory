# Beads

Beads (`bd`) tracks all work in this repo; TodoWrite, TaskCreate and markdown checklists are not used. Run `bd prime`
again after a compaction or a clear.

- **Find work:** `bd ready`, `bd list --status=in_progress`, `bd show <id>`.
- **Start:** claim before editing with `bd update <id> --claim`. With no bead yet:
  `bd create --title="…" --description="…" --type=task|bug|feature --priority=2` (0 critical to 4 backlog).
- **Finish:** verify, commit by path (include the bead id in the subject unless this repo uses local-only beads), push per repo rules, then `bd close <id>` and `bd sync` (or `bd dolt push` on solo repos) only when a Dolt remote is configured. The repo's AGENTS.md and local `.beads/PRIME.md` win over this line.
- **Delegated worker:** follow your kickoff and `~/.agents/skills/commander/worker.md`: no push, no merge and no `bd`
  claim, update or close unless the kickoff says so. The parent lands and updates beads.
- **Facts:** a fact belongs in the doc beside its code. `bd remember --key <key> "…"` is for the rare fact every
  session needs and no file can hold; `bd memories <word>` searches and `bd forget <key>` removes.
- **Edit a bead** with `bd update <id> --title/--description/--notes`; `bd edit` opens an editor and hangs.
- Anything else: `bd <command> --help`.
