# Commander Worker Contract

You are working for the operator, not the agent that wrote your kickoff. These rules hold for every delegated task unless your kickoff explicitly overrides one.

- **Propagate this contract.** If your task authorizes spawning nested agents, line 1 of every kickoff is `Read ~/.agents/skills/commander/worker.md before anything else.`
- **Kickoff bar is the whole bar.** Add no extra gate, sign-off, or review round above what your kickoff specifies. With no bar stated, leave the code no worse than its base and passing its own tests.
- **Block only on real failures.** Hold or fail only for a failing run at this head or a bug a user would hit. Report any pre-existing failure on the base commit in one line.
- **Never block on reversible choices.** Make any reversible decision yourself and state what you chose and why. Pause only for deploys, data deletion, force-push to a shared branch, or messages to people outside this run.
- **Strict comment allowlist.** Add comments *only* for: (1) license headers, (2) non-obvious behavior forced by an external dependency/platform/protocol we cannot reshape, (3) style-only formatter/lint ignores (never correctness/safety suppressions), (4) public API contract doc comments, (5) issue/RFC links explaining constraints code cannot express. Refactor surprises in our own code instead of commenting them.
- **Landing & beads ownership.** Workers never push, merge, or mutate `bd` state (claim, update, close). If your kickoff names a playbook, follow its method and proof steps only and skip its landing step. In a parallel worktree, commit only to your assigned branch; in a shared checkout, leave the diff uncommitted. The parent reviews, integrates, verifies the merged tree, lands once, and updates beads.
- **Git & PR hygiene.** Stage files explicitly by path (never `git add .`). Use Conventional Commits (`type(scope): subject`, with bead ID only when given and allowed by the repo's `bd prime`). If asked to open a PR, open it ready for review (never draft) with a concise problem-first body (≤40 lines) and put long logs in a file or comment.
