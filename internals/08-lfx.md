# Module 8 — lfx executor

The lightweight standalone runtime. If Modules 1-7 describe "the
langflow server," this module describes the **smaller package that
ships the same component framework, graph engine, and service layer
without the FastAPI app, the React frontend, or the database**. It's
both: (a) what you import for langflow's internals, and (b) a usable
CLI on its own.

If you've read Modules 3 and 4, you've already read most of lfx —
the real `Component` and `Graph` classes live there. This module is
about the parts of lfx you *haven't* seen yet: the CLI surface, the
load/run helpers, and the architectural posture.

## TL;DR

- **`lfx` is a separate Python package** (own `pyproject.toml`,
  PyPI-installable as `lfx` or `lfx-nightly`). When langflow OSS ≥ 1.6
  is installed, lfx is included.
- **Two CLI commands** matter most:
  - **`lfx serve <flow.json>`** — boots a small FastAPI app that
    serves the flow at `POST /flows/{flow_id}/run`. In-memory only.
  - **`lfx run <flow.json>`** — executes the flow once and prints the
    result to stdout. Useful for scripting / CI.
- **No persistent state** — lfx uses `NoopSession` (Module 6) for any
  DB-shaped operations. No users, no flow CRUD, no message history
  across restarts.
- **Dependencies are slim** by design — no SQLModel, no Alembic, no
  React. The aim is "smaller install, faster cold start" so you can
  drop a flow JSON into a container and serve it.
- **The whole pluggable-services architecture (Module 2) lives here**.
  langflow-base extends it with its own service implementations.

## Package layout

```text
src/lfx/
├── pyproject.toml              122   — dependencies, console scripts
├── README.md                   513   — user docs (lfx serve / lfx run examples)
├── PLUGGABLE_SERVICES.md       491   — service / adapter plugin contract
├── lfx.toml.example                  — template for service overrides
├── docker/                            — minimal container image
└── src/lfx/
    ├── __init__.py             0     — empty
    ├── __main__.py             53    — Typer app; entry: lfx.cli.commands
    ├── cli/                          — the CLI surface (run, serve, init, push, pull, ...)
    ├── components/                   — the actual integrations (OpenAI, Anthropic, vector stores, ...)
    ├── custom/                       — Component, BaseComponent (Module 3 — real code)
    ├── inputs/, io/, template/       — Input/Output framework (Module 3 — real code)
    ├── graph/                        — Graph, Vertex, Edge (Module 4 — real code)
    ├── services/                     — Service registry, base, deps (Module 2 — real code)
    ├── events/                       — EventManager (Module 5 — real code)
    ├── schema/                       — Message, Data, DataFrame, Log, Source, Usage, ...
    ├── field_typing/                 — type helpers (Text, Tool, RangeSpec)
    ├── load/                         — load.py: aload_flow_from_json, run helpers
    ├── run/                          — base.py: run_flow public API
    ├── processing/                   — process_tweaks, run_graph
    ├── interface/                    — components.py: lazy component loader
    ├── memory/                       — astore_message, aupdate_messages, delete_message
    ├── mcp/                          — Model Context Protocol client/server
    ├── log/, logging/                — loguru setup, InterceptHandler
    ├── helpers/, utils/              — small helpers
    ├── settings.py                   — DEV flag mirror of langflow.settings
    ├── _assets/                      — non-code resources
    ├── templates/                    — built-in flow templates for `lfx create`
    ├── testing/                      — pytest plugin (entry-point: lfx)
    └── tests/                        — lfx-internal tests
```

## Console scripts

`pyproject.toml`:

```toml
[project.scripts]
lfx     = "lfx.__main__:main"
lfx-mcp = "lfx.mcp.__main__:main"

[project.entry-points.pytest11]
lfx = "lfx.testing"
```

So three things ship to your `$PATH` when you install lfx:

- **`lfx`** — the main CLI (Typer app).
- **`lfx-mcp`** — a separate MCP-server entry point that exposes flows
  to MCP clients without serving them as HTTP.
- A **pytest plugin** (`lfx`) — loaded automatically by pytest if lfx
  is installed in the test env. Provides fixtures and helpers for
  testing components.

Langflow's own `__main__.py` mounts lfx as a sub-app
(`langflow.__main__:53`):

```python
lfx_app = typer.Typer(name="lfx", help="Langflow Executor commands")
lfx_app.command(name="serve")(serve_command)
lfx_app.command(name="run")(lfx_run)
app.add_typer(lfx_app, name="lfx")
```

So `langflow lfx serve flow.json` and `lfx serve flow.json` are
equivalent — when you have the full langflow installed, the lfx
command group is reachable through both entry points.

## The CLI command groups

`lfx/__main__.py:40` registers four groups:

| Group | Source | Commands |
|---|---|---|
| **Setup** | `_setup_commands.py` | `init`, `login` |
| **Authoring** | `_authoring_commands.py` | `create`, `export`, `validate` |
| **Running** | `_running_commands.py` | `run`, `serve` |
| **Remote** | `_remote_commands.py` | `push`, `pull`, `status` (+ deploy/connect) |

The `--rich-help-panel` argument groups them visually in `lfx --help`.

### `lfx run` — fire-and-forget

`cli/_running_commands.py:9` registers the wrapper. The wrapper
imports `lfx.cli.run.run` lazily (line 75) — that's a deliberate
import-cost optimization so `lfx --help` doesn't pull in the full
graph engine.

`cli/run.py:51` is `run`, decorated `@partial(syncify, raise_sync_error=False)`
so the async implementation is callable from Typer's sync handler.
It delegates to **`lfx.run.base.run_flow`** (`run/base.py:58`):

```python
async def run_flow(
    script_path: Path | None = None,
    input_value: str | None = None,
    output_format: str = "json",
    flow_json: str | None = None,
    *,
    stdin: bool = False,
    check_variables: bool = True,
    verbose: bool = False,
    timing: bool = False,
    global_variables: dict[str, str] | None = None,
    session_id: str | None = None,
    event_manager: "EventManager | None" = None,
) -> dict:
```

What it does (paraphrased):

1. **Resolve the input source** — `script_path` (`.py` or `.json`),
   `flow_json` (inline string), or stdin. `script_path` ending in
   `.py` triggers `find_graph_variable` which loads the script and
   pulls a `Graph` (or `Component`) variable from the module
   namespace. `.json` is loaded as a flow payload.
2. **Validate global variables** if `check_variables=True` — checks
   that every `$VAR_NAME` referenced in the flow is set in the
   environment.
3. **Build the graph** — `Graph.from_payload(flow_data)` for JSON,
   or use the variable for scripts.
4. **Run** — `await graph.async_start(inputs=[InputValueRequest(...)])`
   (Module 4) and collect the final outputs.
5. **Format** — `--format json|text|message|result` controls how the
   result is printed to stdout. `text` extracts the message body;
   `result` returns the raw dict; `message` returns the Message
   object's text.

### `lfx serve` — small FastAPI server

`cli/serve_app.py` (555 lines). Builds a minimal FastAPI app with
just enough routes to serve a flow:

- `POST /flows/{flow_id}/run` — runs the flow once with the request
  body as input.
- `GET /flows` — lists the flows currently loaded in memory.
- `GET /health` — readiness check.

Auth: a single `LANGFLOW_API_KEY` environment variable. Every request
must carry it as a Bearer token. Without persistent users / API keys
this is the simplest workable model.

The flow payload is **read once at startup** and held in memory as a
`Graph` instance. Each request constructs a fresh per-run context
(session_id, inputs) and calls `graph.arun(...)` (Module 4). Because
there's no DB, there's no `vertex_build` cache across requests —
every run is cold for the graph.

Two options worth knowing:

- **`--script` flag**: serve a Python `Graph`-defining script instead
  of a JSON flow. The script can declare a `graph = Graph(start, end)`
  variable that the server picks up.
- **`--reload` flag**: dev mode; uvicorn watches the script for
  changes and reboots.

### `lfx init` / `lfx create` / `lfx validate`

These are authoring helpers:

- **`lfx init`** scaffolds a "Flow DevOps" project — a directory with
  flow JSON files, a `.env`, and a `pyproject.toml` for managing
  components.
- **`lfx create`** generates a new flow from a built-in template (in
  `templates/`).
- **`lfx validate`** runs schema and type checks against one or more
  flow JSON files.

### `lfx push / pull / status`

`cli/_remote_commands.py`. These talk to a langflow server (URL
configured via `lfx login`) to upload/download flows. Useful in CI
pipelines that promote flows from dev → prod environments without
touching the UI.

## The `load` and `run` modules

`lfx/load/load.py:22` exports **`aload_flow_from_json`** and
**`load_flow_from_json`** — the public-API functions for embedding a
flow inside another Python program:

```python
from lfx.load import aload_flow_from_json

graph = await aload_flow_from_json(
    "my_flow.json",
    tweaks={"OpenAIModel-Abc12": {"temperature": 0.0}},
    env_file=".env",
)
result = await graph.arun([{"input_value": "hello"}])
```

This is the **library-mode entry**. Anyone embedding langflow in a
larger app should import here, not call the CLI.

`lfx/processing/process.py` has `run_graph` and `process_tweaks` —
shared by the API layer (Module 5) and the CLI.

## Pluggable services in lfx

Already covered in Module 2, but the lfx-specific perspective:
**lfx ships with minimal/noop default implementations** of every
service it depends on, so that even with zero configuration it
functions. langflow-base then registers richer implementations on top:

| ServiceType | Default in lfx | Override in langflow-base |
|---|---|---|
| `SETTINGS_SERVICE` | `lfx.services.settings.service:SettingsService` | (same — never overridden) |
| `DATABASE_SERVICE` | `NoopDatabaseService` (no real DB) | `langflow.services.database.service:DatabaseService` |
| `STORAGE_SERVICE` | local filesystem | local filesystem (extended) |
| `AUTH_SERVICE` | minimal token verification | full user/JWT/cookie auth |
| `VARIABLE_SERVICE` | env-var only | DB-backed encrypted variables |
| `CACHE_SERVICE` | in-memory | in-memory / Redis / disk |
| `CHAT_SERVICE` | in-memory | in-memory + DB |
| `TELEMETRY_SERVICE` | noop | full PostHog/Sentry pipeline |
| `TRACING_SERVICE` | noop | OpenTelemetry, Langfuse, Phoenix... |
| `MCP_COMPOSER_SERVICE` | basic | full version |

The override happens via two routes (Module 2):

1. langflow-base's `register_all_service_factories` registers its
   factories during `initialize_services` (lifespan, Module 1).
2. Or via config: `lfx.toml` / `pyproject.toml` `[tool.lfx.services]`
   sections, picked up by `ServiceManager.discover_plugins`.

This is what lets a tiny `pip install lfx + flow.json` work: lfx
falls back to noop everywhere, and the flow runs.

## What lfx is NOT

- **Not a different graph engine.** Same `Graph` class as the full
  app. Same `Component` base class. Module 3 and Module 4 apply
  unchanged.
- **Not a different component catalog.** All built-in components
  live under `lfx/components/`. The langflow-base `langflow/components/`
  directory is a re-export shim (each file forwards to its lfx peer).
- **Not auto-saving.** A flow served via `lfx serve` won't notice
  edits in the JSON file unless you use `--reload`. Production
  deploys should rebuild the container.
- **Not a feature-flag system.** The frontend's
  `customization/feature-flags` (Module 7) and the backend's
  `lfx/services/settings/feature_flags.py` are runtime/build-time
  flags, not lfx vs langflow.

## When to use lfx instead of full langflow

| Use case | Use lfx | Use full langflow |
|---|:---:|:---:|
| Run a flow once in CI / a script | ✓ | |
| Serve a single flow as a tiny REST endpoint | ✓ | |
| Embed a flow inside a larger Python app (`aload_flow_from_json`) | ✓ | |
| Deploy a public website where users build their own flows | | ✓ |
| Persist flow versions, message history, users | | ✓ |
| Need the canvas / Playground UI | | ✓ |
| Want SQLModel / Alembic / store / job queue | | ✓ |

A common pattern is **build flows in full langflow → export to JSON →
deploy with `lfx serve`** in a small container. You get the dev UX of
the full app and the production footprint of lfx.

## What's safe to touch

### Safe

- **Add a CLI command** in `cli/` — register it via one of the
  `register(app)` functions in the four `_*_commands.py` files.
  Match the rich-help-panel grouping.
- **Add a flow template** under `templates/` — `lfx create` will
  pick it up.
- **Override a service via config**:
  ```toml
  # lfx.toml
  [services]
  database_service = "my_pkg.db.service:CustomDatabaseService"
  ```
  No code changes to lfx itself.

### Risky

| Change | Why |
|---|---|
| Editing `lfx/custom/`, `lfx/graph/`, `lfx/inputs/`, `lfx/template/` | Same blast radius as Modules 3 and 4 — every component, every flow. |
| Adding a heavy dependency to `pyproject.toml` | The whole point of lfx is small footprint. Each new dep weakens that. |
| Changing `aload_flow_from_json` signature | Public API; embedded users will break. |
| Changing default Noop service behavior | Breaks "lfx works with zero config." |

### Footgun — version skew between lfx and langflow

When you `pip install langflow`, it pulls in a specific lfx version.
If you separately `pip install lfx` (or `lfx-nightly`) at a different
version in the same env, **imports become non-deterministic**:
`from langflow.custom import Component` resolves through the
compatibility shim (Module 1) which re-imports lfx — possibly the
wrong one.

Symptom: silent behavior changes after an unrelated `pip install`.
Fix: pin both packages or only install one.

## Reading guide

1. `lfx/__main__.py` (53 lines) — the CLI entry.
2. `lfx/run/base.py:run_flow` (~150 lines) — the fire-and-forget
   path; reads cleanly because there's no FastAPI/DB plumbing.
3. `lfx/cli/serve_app.py` (555 lines) — the smaller cousin of
   `langflow/main.py`. Comparing the two is the cleanest way to see
   what langflow-base adds on top.
4. `lfx/load/load.py` (~200 lines) — the library-mode entry.
5. `PLUGGABLE_SERVICES.md` (491 lines) — the contract for
   third-party plugin authors. If you ever ship a langflow plugin,
   this document defines the surface.

## Closing the loop

You've now seen all eight modules:

| # | Module | What you can do |
|---|---|---|
| 1 | Bootstrap | Trace any startup question to a specific lifespan step. |
| 2 | Service layer | Add or override services confidently. |
| 3 | Component framework | Add components without breaking other code. |
| 4 | Graph engine | Predict how a flow runs from looking at its JSON. |
| 5 | API layer | Add endpoints; understand what the frontend calls. |
| 6 | Persistence | Add columns, write migrations, query safely. |
| 7 | Frontend | Find the right store / hook / page for any UI change. |
| 8 | lfx executor | Choose the right runtime; ship slim deployments. |

The `internals/README.md` index links them all. From here, the path
is to actually do something — pick a feature you want, sketch where
each piece would land in these modules, and start writing.
