# Langflow Internals — Learning Notes

A personal study guide to the langflow codebase. Written in module-sized
chunks so each section can be read in one sitting and revisited later.

> Scope: this is **not** user/contributor documentation — it's a map of how
> the system actually works, written for someone who wants to extend it
> safely (e.g. add custom components without breaking the rest of the app).

## The big picture

Langflow is **three Python packages in one repo plus a React frontend**:

| Package | Path | Role |
|---|---|---|
| `langflow-base` | `src/backend/base/langflow/` | The framework: graph engine, services, API, component base classes |
| `langflow` | top-level `pyproject.toml` | Bundles `langflow-base` + all built-in component integrations |
| `lfx` | `src/lfx/` | Lightweight CLI executor — runs flows without the full server |
| frontend | `src/frontend/` | React 19 + Vite + `@xyflow/react` canvas + Zustand state |

The backend is **FastAPI**. Persistence is **SQLAlchemy + Alembic**. Flows are
stored as JSON (graph of components) and compiled into an async DAG at run
time.

## Learning path

| # | Module | Primary code | What you'll learn |
|---|---|---|---|
| 1 | [Bootstrap & entrypoints](./01-bootstrap.md) | `main.py`, `server.py`, `__main__.py`, `cli/`, `langflow_launcher.py` | How the app starts, CLI → FastAPI wiring, lifespan hooks |
| 2 | [Service layer & DI](./02-services.md) | `services/` (factory, manager, deps) | Every backend feature is a service — this is the spine |
| 3 | [Component framework](./03-components.md) | `custom/`, `inputs/`, `io/`, `template/`, `field_typing/` | Anatomy of `Component`, how inputs/outputs are typed and serialized |
| 4 | [Graph engine](./04-graph.md) | `graph/` | Flow JSON → runnable async DAG; vertices, edges, build order |
| 5 | [API layer](./05-api.md) | `api/v1/`, `api/v2/`, `events/` | REST + SSE surface; how the frontend talks to the backend |
| 6 | [Persistence](./06-persistence.md) | `services/database/`, `alembic/`, `services/store/` | Models, migrations, flow storage |
| 7 | [Frontend](./07-frontend.md) | `src/frontend/src/` (CustomNodes, stores, pages) | Canvas rendering, node-edge model, state sync |
| 8 | [lfx executor](./08-lfx.md) | `src/lfx/` | The minimal runtime — graph execution stripped of all extras |

### Reference docs (cross-cutting)

| Doc | What it covers |
|---|---|
| [Connection rules](./09-connection-rules.md) | The type compatibility system on edges — what can connect to what, what's illegal, the type catalog, special cases (tool mode, loops, multi-input). Read alongside Module 3 + 4. |
| [v1 vs v2 API](./10-api-versions.md) | Side-by-side comparison of the v1 and v2 API surfaces — when to use which, schema/auth/error/job differences, why both exist. Read alongside Module 5. |

## Recommended order

1. **Module 3 first** if your immediate goal is writing components without
   regressions — it tells you exactly what is and isn't safe to touch.
2. **Module 4 next** to understand how your component is actually invoked.
3. The rest can be read in any order. **Module 2 (services)** is the
   highest-leverage if you plan to do anything beyond components.

## Conventions used in these notes

- File references use `path/to/file.py:LINE` so they're clickable.
- "Flow JSON" = the saved representation of a graph (vertices + edges).
- "Vertex" = a runtime instance of a component inside a graph.
- "Component" = the Python class definition (the template).

## Out of scope (for now)

- Deployment / Docker / Kubernetes specifics — see `deploy/`, `docker/`.
- Telemetry & tracing internals — see `services/tracing/`.
- The agentic system (`agentic/`) — covered briefly in Module 4.

---

_Maintained as I read through the code. Each module gets filled in as we
cover it — see the empty links above for what's still pending._