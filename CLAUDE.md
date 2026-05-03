# CLAUDE.md

See [AGENTS.md](./AGENTS.md) for project instructions.

This project uses [AGENTS.md](https://agents.md/) as the standard for providing context to AI coding agents. The AGENTS.md file contains all the information needed to understand and contribute to this codebase.

## Internals reference

Personal study notes on how langflow actually works, organized as 8 modules.
Read these before making non-trivial changes — they document the lfx/langflow-base
split, the component/graph internals, and the safe-to-touch boundaries.

- [internals/README.md](./internals/README.md) — index and learning path
- [01-bootstrap.md](./internals/01-bootstrap.md) — entrypoints, lifespan, gunicorn/uvicorn
- [02-services.md](./internals/02-services.md) — service registry, DI, plugin discovery
- [03-components.md](./internals/03-components.md) — Component framework, inputs/outputs
- [04-graph.md](./internals/04-graph.md) — Graph engine, scheduler, vertex types
- [05-api.md](./internals/05-api.md) — REST/SSE surface, EventManager
- [06-persistence.md](./internals/06-persistence.md) — SQLModel tables, Alembic
- [07-frontend.md](./internals/07-frontend.md) — React, Zustand, xyflow, build flow
- [08-lfx.md](./internals/08-lfx.md) — lfx CLI, serve, run, plugin contract
- [09-connection-rules.md](./internals/09-connection-rules.md) — type compatibility on edges; what can connect, what's illegal
- [10-api-versions.md](./internals/10-api-versions.md) — v1 vs v2 API differences; when to use which

## Workdocs

Forward-looking notes (questions, design analysis, feature
investigations) — distinct from the reference docs above.

- [workdocs/README.md](./workdocs/README.md) — index and conventions
- [workdocs/hitl.md](./workdocs/hitl.md) — Human-in-the-Loop analysis: why no HITL component, achievable patterns today, what real HITL would require
- [workdocs/hitl-user-at-canvas.md](./workdocs/hitl-user-at-canvas.md) — implementation plan for a HumanInput component scoped to "user at canvas" (phased, with file inventory)
- [workdocs/hitl-phase1-checklist.md](./workdocs/hitl-phase1-checklist.md) — Phase 1 checklist (shipped)
- [workdocs/hitl-onboarding.md](./workdocs/hitl-onboarding.md) — postmortem & lessons from the Phase 1 build (issues hit, root causes, what to do differently)
