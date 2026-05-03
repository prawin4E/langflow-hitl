# Workdocs

Working notes, design analysis, and feature investigations for this
fork of langflow.

Distinct from [`internals/`](../internals/), which is reference
documentation about how the upstream codebase is structured. This
folder is forward-looking: questions, options, sketches, and the
reasoning behind decisions specific to my fork.

## Index

| Doc | Status | Topic |
|---|---|---|
| [hitl.md](./hitl.md) | analysis | Why there's no Human-in-the-Loop component, what's achievable today, what a real HITL would require |
| [hitl-user-at-canvas.md](./hitl-user-at-canvas.md) | proposal | Implementation plan for a HumanInput component scoped to "user at canvas" — phased, with file inventory and decision points |
| [hitl-phase1-checklist.md](./hitl-phase1-checklist.md) | shipped | Tickable Phase 1 checklist derived from the proposal — decisions, backend, frontend, tests, docs |
| [hitl-onboarding.md](./hitl-onboarding.md) | shipped | **Postmortem & lessons** from the Phase 1 build: what we shipped, what bit us, what to do differently. The 3-`EventManager`-registries bug is the headline. |

## Conventions

- One file per topic. File name is the feature/question short-name.
- Top of each file: **Status** (`question`, `analysis`, `proposal`,
  `in-progress`, `shipped`, `abandoned`), **Last updated** date.
- Reference internals docs by relative link
  (`../internals/04-graph.md`) so future-me knows where the claim
  came from.
- When a workdoc results in code, leave a "→ shipped in commit X" or
  "→ see PR #N" pointer at the top and stop updating the doc.
