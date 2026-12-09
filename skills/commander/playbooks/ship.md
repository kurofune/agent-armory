# Playbook: Ship

Sole landing engine called at the end of every build playbook. `full-send` and `full-stop` wrap this playbook and add only the walk-away autonomy grant and stop point.

## 1. Detect landing policy (check before first edit too)

- **Repo mode:** honor explicit landing rules in the repo's `AGENTS.md`. Otherwise check default-branch protection / team-PR convention: unprotected solo repo → **trunk**; protected/team repo → **PR**.
- **Target state:**
  - **Solo trunk + land (when authorized by repo `AGENTS.md` / `full-send`):** commit on `main`, push `main` (+ `bd sync` / `bd dolt push` when `.beads/` uses a remote).
  - **Solo trunk + hold (`full-stop` / "hold"):** create local `review/<slug>` branch before the first commit; leave unpushed and bead `in_progress` so a later session never pushes unreviewed commits to `main`.
  - **PR repo + land (when authorized by repo `AGENTS.md` / `full-send`):** feature branch → open ready PR → watch CI/reviews → merge when green.
  - **PR repo + hold (`full-stop` / "hold"):** feature branch → open ready PR with auto-merge disabled → leave open after checks pass.
  - **Epic runs (hold / PR):** use one branch for the epic (`review/<epic-slug>` on hold, or one feature branch + one PR on PR repos unless separate PRs were requested); close each child bead at its verified commit so `bd ready` advances, and keep the epic `in_progress` until the branch lands.

## 2. Pre-landing gates (carry forward if diff did not change)

1. **Proof:** confirm recorded real-surface verification + green repo tests/gates cover the current diff. Never land a guess.
2. **Stage by path:** run `git status --short` and stage only intended files (`git add <paths>`, never `git add .`). Leave scratch files and `decisions.tsv` out of git unless explicitly requested.
3. **Comment hygiene:** inspect the full landing diff against its base (`git diff --cached <base>`, covering earlier branch commits, staged edits, and new files) for added comment lines or suppressions. If any were added, run `~/.agents/skills/no-comments/SKILL.md` once before committing. If none were added, note `no-comments: n/a (0 added comments)`.
4. **State:** if the repo has `CURRENT.md` and this work moved project state, update it now and stage it, so the update lands in this commit.
5. **Commit:** Conventional Commit subject (`type(scope): subject`, including bead ID in shared `.beads/` repos; omit bead IDs in local-only beads repos).

## 3. Push or PR flow

- **Trunk land:** `git push`; once push succeeds, close the standalone bead (or epic) and run `bd sync` (or `bd dolt push`) when `.beads/` uses a Dolt remote.
- **Trunk hold:** confirm `HEAD` is on `review/<slug>` (or `review/<epic-slug>`), working tree clean, nothing pushed, and standalone bead or epic still `in_progress` (epic children closed at commit per §1).
- **PR flow:** push branch, open a ready (never draft) PR with `pull_request_create` (in T3 Code) or `gh pr create` — concise problem-first title & body (≤40 lines, include 1-line proof). Wait via `watch_pull_request` (T3 Code) or `gh pr checks --watch` (terminal), fix real CI/review findings, confirm not `BEHIND`/`DIRTY` before merge, close the standalone bead (or epic) after merge succeeds (+ `bd sync` / `bd dolt push` when `.beads/` uses a Dolt remote), and call `unwatch_pull_request` before handing back if stopping before merge.

**Reply:** landing target (branch/commit/PR link), proof summary, review/comment check result, and any open follow-ups.
