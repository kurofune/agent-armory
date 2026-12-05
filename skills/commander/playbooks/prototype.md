# Playbook: Prototype

The prototype is a throwaway instrument to settle a design or empirical fork cheaply. Speed over polish — no tests, no abstractions, no production integration.

1. **Scope the decision.** State the exact question the prototype settles (layout, interaction, timing, feasibility, or API behavior). No open decision means no prototype — route to `feature.md`.
2. **Isolate outside the repo.** Build in a scratch directory outside the git tree (`/tmp/<repo>-<slug>/`) so scratch files can never accidentally land on `main`.
3. **Build the cheapest instrument.**
   - **Feasibility / timing fork:** build one decisive probe that exercises the real question.
   - **Competing UX / design choices:** read `~/.agents/principles/exhaust-the-design-space.md` and build 2–3 labeled variants behind one switcher (buttons or keypress) using the lightest stack that renders it.
4. **Observe on the real surface.** Drive the interaction and inspect screenshots (visual) or capture logs/timings (behavioral). Observation is the test here.
5. **Recommend and hand off.** Present variants/evidence, tradeoffs, your recommendation, and the scratch path. State plainly that the prototype is throwaway; once chosen, build the real thing via `feature.md`.
