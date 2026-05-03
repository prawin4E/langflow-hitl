# Module 5 — API layer

The HTTP/SSE surface that the React frontend (and any external client)
talks to. Builds on Modules 1, 2, 4 — the routes are mounted by the
FastAPI app from Module 1, they pull services via Module 2's DI, and
they ultimately drive the graph engine from Module 4.

## TL;DR

- Two router prefixes: **`/api/v1`** (the bulk of langflow's surface,
  ~30 sub-routers) and **`/api/v2`** (newer, simpler — workflow,
  files, MCP, registration).
- The two most important runtime endpoints are:
  - **`POST /api/v1/run/{flow_id_or_name}`** — fire-and-forget run
    (with optional response streaming).
  - **`POST /api/v1/build/{flow_id}/flow`** — the **canvas's "Play"
    button**. Returns a `job_id`; vertex-level events are streamed via
    `GET /api/v1/build/{job_id}/events`.
- Live updates are **Server-Sent Events** (`text/event-stream`), driven
  by a per-request **`EventManager`** (lfx) that pushes JSON-encoded
  events through an `asyncio.Queue`.
- Auth: **`CurrentActiveUser`** dependency for cookie/JWT-authenticated
  routes; **`api_key_security`** for `X-API-KEY` header on `/run` and
  `/webhook`. Public flows bypass user check but still validate
  payloads.
- "Where does my saved flow turn into a graph?" → `simple_run_flow`
  (`endpoints.py:153`) — calls `Graph.from_payload` on `flow.data`.

## File map

```text
src/backend/base/langflow/api/
├── router.py                 98  — assembles /api, mounts v1+v2 sub-routers
├── build.py                 615  — start_flow_build, generate_flow_events, vertex build orchestration
├── disconnect.py                 — DisconnectHandlerStreamingResponse helper
├── limited_background_tasks.py   — bounded BackgroundTasks for vertex builds
├── health_check_router.py    65  — /health and /health_check
├── log_router.py            109  — /logs SSE
├── schemas.py                13  — top-level request/response models
├── utils/                        — DI shortcuts, graph helpers, telemetry helpers
├── v1/                           — all the v1 routers (see table below)
└── v2/                           — workflow / files / mcp / registration

src/backend/base/langflow/events/event_manager.py
   shim → re-exports lfx.events.event_manager
```

`langflow.events.event_manager` is a 19-line shim that re-exports from
**`src/lfx/src/lfx/events/event_manager.py`** — same pattern as
Modules 3 and 4. The real `EventManager` lives in lfx.

## How `router.py` assembles the surface

`api/router.py:36`. Three nested `APIRouter`s:

```python
router_v1 = APIRouter(prefix="/v1")
router_v2 = APIRouter(prefix="/v2")
router    = APIRouter(prefix="/api")

router_v1.include_router(chat_router)           # /api/v1/build/...
router_v1.include_router(endpoints_router)      # /api/v1/run, /webhook, /custom_component
router_v1.include_router(flows_router)          # /api/v1/flows
... (and ~25 more)

router_v2.include_router(workflow_router_v2)    # /api/v2/workflows
router_v2.include_router(files_router_v2)       # /api/v2/files
...

router.include_router(router_v1)
router.include_router(router_v2)
```

`main.create_app()` (Module 1) eventually calls `app.include_router(router)`
plus `health_check_router` and `log_router` outside the `/api` prefix.

`include_deployment_router` (line 45) is gated on the `wxo_deployments`
feature flag — **feature flags are how langflow ships disabled-by-default
routes**. Look in `lfx/services/settings/feature_flags.py` if you wonder
"why isn't this endpoint mounted in my build."

## The v1 surface — what's where

Ranked by importance for understanding the system:

| Router | File | LOC | What it covers |
|---|---|---:|---|
| `chat_router` | `v1/chat.py` | 806 | **The build endpoint** — `POST /build/{flow_id}/flow` (canvas "Play"), `GET /build/{job_id}/events` (SSE), `POST /build/{job_id}/cancel`. Plus `build_public_tmp/*` for unauthenticated public flows. |
| `endpoints_router` | `v1/endpoints.py` | 1227 | **The run endpoints** — `/run/{flow_id_or_name}`, `/webhook/{flow_id_or_name}`, `/process` (deprecated), `/custom_component`, `/upload`. The "REST surface for executing flows." |
| `flows_router` | `v1/flows.py` | 590 | CRUD for flows: list/get/create/update/delete, batch ops, upload/download, examples. |
| `chat_router` (continued) | | | Per-vertex `build` (deprecated), per-vertex stream — used during interactive canvas runs. |
| `auth + login` | `v1/login.py`, `users.py`, `api_key.py` | 88+242+169 | Cookie/JWT login, refresh, logout, whoami, user CRUD, API keys. |
| `monitor_router` | `v1/monitor.py` | 492 | Vertex-build history, transactions, message logs. |
| `mcp_router` / `mcp_projects_router` | `mcp.py` (293) / `mcp_projects.py` (1566) | | MCP server surface for projects to expose tools over the Model Context Protocol. |
| `voice_mode_router` | `v1/voice_mode.py` | 1375 | WebRTC + ElevenLabs/OpenAI realtime audio integration. |
| `models_router` | `v1/models.py` | 870 | Model browsing/configuration metadata. |
| `openai_responses_router` | `v1/openai_responses.py` | 709 | OpenAI Responses API compatibility shim. |
| `knowledge_bases_router` | `v1/knowledge_bases.py` | 761 | Vector store / KB integration endpoints. |
| `files_router` | `v1/files.py` | 297 | v1 file upload/download (per-flow). |
| `projects_router` | `v1/projects.py` | 520 | Multi-flow projects (the workspace concept). |
| `folders_router` | `v1/folders.py` | 95 | Folder organization for flows. |
| `variables_router` | `v1/variable.py` | 344 | Per-user encrypted secrets surfaced as `$VAR` in components. |
| `traces_router` | `v1/traces.py` | 196 | Trace inspection (used by the trace viewer in the UI). |
| `flow_events_router` | `v1/flow_events.py` | 74 | Webhook-style SSE events for an in-progress flow. |
| `flow_version_router` | `v1/flow_version.py` | 310 | Flow versioning (snapshot history). |
| `starter_projects_router` | `v1/starter_projects.py` | 75 | Reset / restore the seeded examples. |
| `validate_router` | `v1/validate.py` | 51 | Validate component code on the fly. |
| `model_options_router` | `v1/model_options.py` | 22 | Provider-specific model option metadata. |
| `store_router` | `v1/store.py` | 180 | Langflow Store integration (user-shared flows). |

## The v2 surface

`v2/` is much smaller and more focused. It's the **public, stable** API
surface that langflow expects external integrators to write against.

| Router | File | What it covers |
|---|---|---|
| `workflow_router_v2` | `v2/workflow.py` | `POST /api/v2/workflows` — programmatic workflow execution. Gated by `check_developer_api_enabled`. |
| `files_router_v2` | `v2/files.py` | User-level file storage (not flow-scoped). CRUD, batch ops, upload/download. |
| `mcp_router_v2` | `v2/mcp.py` | MCP v2 surface. |
| `registration_router_v2` | `v2/registration.py` | OAuth-style registration flow. |

If you ever expose langflow to a third-party integration, **prefer
calling v2 endpoints**. v1 is full of `include_in_schema=False` routes
that should not be relied upon.

## The two execution entry points

### A. `POST /api/v1/run/{flow_id_or_name}` — single-shot

`v1/endpoints.py:582` (with API key auth) and `:640` (with session auth).

Both wrap **`_run_flow_internal`** (`endpoints.py:442`):

```python
async def _run_flow_internal(*, flow, input_request, stream, ...):
    await check_flow_user_permission(flow, api_key_user)
    ...
    if stream:
        asyncio_queue = asyncio.Queue()
        event_manager = create_stream_tokens_event_manager(queue=asyncio_queue)
        main_task = asyncio.create_task(run_flow_generator(...))
        return StreamingResponse(consume_and_yield(...),
                                 background=on_disconnect,
                                 media_type="text/event-stream")
    ...
    result = await simple_run_flow(flow, input_request, stream=False, ...)
    return RunResponse(outputs=task_result, session_id=session_id)
```

`simple_run_flow` (`endpoints.py:153`) is the **bridge from API to
graph engine**:

```python
graph_data = process_tweaks(flow.data, input_request.tweaks, stream=stream)
graph = Graph.from_payload(graph_data, flow_id=str(flow.id),
                           user_id=str(user_id), flow_name=flow.name,
                           context=context)
graph.set_run_id(run_id)
inputs = [InputValueRequest(input_value=..., type=input_request.input_type)]
outputs = [v.id for v in graph.vertices if v.is_output]   # auto-detect
task_result, session_id = await run_graph_internal(
    graph=graph, flow_id=..., session_id=...,
    inputs=inputs, outputs=outputs,
    stream=stream, event_manager=event_manager,
)
return RunResponse(outputs=task_result, session_id=session_id)
```

So one HTTP call → load flow JSON from DB → `Graph.from_payload` → run
the graph → return outputs. Streaming mode replaces the awaited result
with an SSE stream wired through `EventManager`.

**`process_tweaks`** is how the API lets callers patch component
parameters per-request without modifying the saved flow. The frontend
uses this for input values; integrators use it for runtime overrides.

### B. `POST /api/v1/build/{flow_id}/flow` — canvas "Play"

`v1/chat.py:163`. The interactive build endpoint used by the React
canvas. **Different shape** from `/run`: it returns a `job_id`
immediately and the client subscribes to events separately.

```text
POST /api/v1/build/{flow_id}/flow
   verify flow ownership / public access
   validate_flow_for_current_settings(flow.data)
   job_id = await start_flow_build(...)            # api/build.py:59
   queue_service.register_job_owner(job_id, current_user.id)
   return {"job_id": job_id}

GET /api/v1/build/{job_id}/events
   queue_service.get_queue_data(job_id) → (queue, em, event_task, _)
   stream events from queue as text/event-stream

POST /api/v1/build/{job_id}/cancel
   queue_service.cancel_job(job_id)
```

The job queue (`JobQueueService`, langflow-only — Module 2) is what
decouples "start a build" from "stream its progress." This matters
because:

1. Frontend POSTs and immediately gets a job_id.
2. Frontend opens an EventSource on `/build/{job_id}/events`.
3. The graph runs in a background task, dispatching events into a queue
   keyed by job_id.
4. The events endpoint reads from that queue and emits them as SSE.

`start_flow_build` (`api/build.py:59`) creates the queue and kicks off
**`generate_flow_events`** as the job task. That coroutine builds the
graph from `flow.data` (or `data` override), runs it via
`graph.async_start(...)` (Module 4), and forwards each event into the
job queue.

The mirrored `build_public_tmp/{flow_id}/flow` endpoints (line 640) do
the same thing without authentication, for public-shared flows. They use
a virtual `flow_id` per browser session so concurrent public viewers
don't share state.

## EventManager — how events get to the client

`src/lfx/src/lfx/events/event_manager.py:29`. Three things to know:

### 1. It's a queue + a callback registry

```python
class EventManager:
    def __init__(self, queue: asyncio.Queue):
        self.queue = queue
        self.events: dict[str, PartialEventCallback] = {}
        self._loop = asyncio.get_running_loop_or_none()
```

- **`register_event(name, event_type, callback=None)`** binds a
  callback name (must start with `on_`) to an event type string. If no
  callback is provided, the default just calls `send_event(event_type=...)`.
- **`__getattr__`** (line 108) means the `EventManager` exposes every
  registered event as a **direct method**: after
  `register_event("on_token", "token")`, you can call
  `manager.on_token(data={...})` and it pushes a `{"event": "token",
  "data": {...}}` payload onto the queue.

### 2. It's safe across the sync/async boundary

`send_event` (line 71) detects three contexts:

- Inside the running loop → `queue.put_nowait(item)`.
- Other thread, loop is alive → `loop.call_soon_threadsafe(queue.put_nowait, item)`.
- No loop at all (tests) → `queue.put_nowait(item)`.

This matters because component output methods can be `def` (run in a
worker thread via `asyncio.to_thread` — see Module 3) and still emit
events to the same SSE stream.

### 3. Events are JSON + double-newline framed

```python
json_data = {"event": event_type, "data": jsonable_data}
str_data = json.dumps(json_data) + "\n\n"
queue.put_nowait((event_id, str_data.encode("utf-8"), time.time()))
```

So when the client reads the SSE stream, each chunk is
`{"event":"token","data":{...}}\n\n`. Standard SSE format extended with
event IDs and timestamps for replay/recovery.

### Two pre-baked managers

`event_manager.py:112`:

| Factory | Events registered |
|---|---|
| `create_default_event_manager(queue)` | `on_token`, `on_vertices_sorted`, `on_error`, `on_end`, `on_message`, `on_remove_message`, `on_end_vertex`, `on_build_start`, `on_build_end`, `on_log` |
| `create_stream_tokens_event_manager(queue)` | `on_message`, `on_token`, `on_end`, `on_end_vertex`, `on_error`, `on_build_start`, `on_build_end`, `on_log` |

The "default" one is for the `/build/{job_id}/events` flow (canvas);
"stream tokens" is for the `/run` streaming flow (single-shot LLM
response stream).

When a `Component` calls `self._event_manager.on_token(data=chunk)`
during streaming, that's the path it takes to reach the browser.

## Auth — three flavors

### `CurrentActiveUser` — cookie/JWT

`api/utils/__init__.py` re-exports it from `lfx/services/auth`. Used by
canvas-facing endpoints (build, flows CRUD, projects). Cookie is set by
`POST /api/v1/login`. Auto-login mode bypasses entirely (Module 1's
`AUTO_LOGIN` setting).

### `api_key_security` — `X-API-KEY` header / Bearer token

Used by `/run`, `/webhook` so external integrators can invoke flows
without a session. API keys are issued via `POST /api/v1/api_key/`.

### Public flows — `flow.access_type == AccessTypeEnum.PUBLIC`

A flow can be marked public; `_read_flow` and `build_flow` extend their
ownership check with `(Flow.user_id == user.id) | (Flow.access_type == PUBLIC)`.
The `build_public_tmp/*` endpoints skip auth entirely for the same reason
but use synthetic flow IDs to isolate sessions.

## Webhooks — the "third" run path

`POST /api/v1/webhook/{flow_id_or_name}` (`endpoints.py:767`). Like
`/run` but:

- Returns `202 Accepted` immediately and runs the flow in a background
  task (`simple_run_flow_task`, `endpoints.py:223`).
- The flow must contain a `Webhook` component, whose `data` input is
  populated from the request body.
- Per-flow SSE replay endpoint at
  `GET /api/v1/webhook-events/{flow_id_or_name}` lets external
  observers watch.

## `request_variables` — header-driven secrets

`endpoints.py:486`:

```python
request_variables = extract_global_variables_from_headers(http_request.headers)
if request_variables:
    context = {"request_variables": request_variables, **(context or {})}
```

Headers prefixed with **`X-LANGFLOW-GLOBAL-VAR-`** are collected into
the per-request `context` dict and made available to components as if
they were global variables. Useful for per-tenant API keys you don't
want to bake into the flow.

## Deprecated / `include_in_schema=False`

A lot of v1 endpoints carry `include_in_schema=False`. Examples:

- `/process` (`endpoints.py:976`) — old single-call run endpoint, the
  `process` function inside is a `pass`/`NotImplementedError` placeholder.
- `/task/{task_id}` (`endpoints.py:998`) — Celery polling that doesn't
  do anything.
- `/build/{flow_id}/vertices/{vertex_id}` (`chat.py:321`) — single-vertex
  build, replaced by the layered build flow.

These routes are **kept for backward compatibility** but excluded from
the OpenAPI doc so they don't tempt new integrators. Don't build new
features on them.

## What's safe to touch

### Safe

- **Adding a new endpoint to an existing router**: pick the closest
  v1 file, add a `@router.<method>(...)` handler, use `CurrentActiveUser`
  for auth, return Pydantic models. Tests live next to the router.
- **Adding a new sub-router**: create `v1/your_thing.py` with
  `router = APIRouter(prefix="/your_thing", tags=["YourThing"])`,
  expose it from `v1/__init__.py`, and `include_router(your_router)` in
  `api/router.py`.
- **Adding events to the EventManager**: `manager.register_event(
  "on_my_event", "my_event")` from inside a component or from
  `create_default_event_manager`. The frontend just needs to handle
  the new event type string.

### Risky

| Change | Why |
|---|---|
| Renaming or removing v1 endpoints | Frontend, public flows, and integrators reference them by path. |
| Editing `EventManager.send_event` | Used by every streaming response. The thread-safety logic is subtle. |
| Editing `simple_run_flow` | All v1 run paths (run, webhook, build streaming) eventually go through it. |
| Changing `process_tweaks` semantics | Tweaks are how the canvas passes parameter overrides at run time. |
| Adding non-`/api`-prefixed routes | They're not behind the auth/CORS pipeline; you're effectively exposing a new top-level endpoint. |

### Footgun — `eval_str=True` and TYPE_CHECKING

FastAPI evaluates type annotations on dependencies (`Depends(...)`)
**at module load time**. This means types like `BaseAuthService` and
`SettingsService` that are annotation-only **cannot** be imported under
`if TYPE_CHECKING:` if they appear as parameter annotations. See
`langflow/services/deps.py:23-32`:

```python
# These imports MUST be outside TYPE_CHECKING because FastAPI uses eval_str=True
# to evaluate type annotations, and these types are used as return types for
# dependency functions that FastAPI evaluates at module load time.
from lfx.services.auth.base import BaseAuthService  # noqa: TC002
from lfx.services.settings.service import SettingsService  # noqa: TC002
```

If you add a new service type that's used as a `Depends` return
annotation, **import it eagerly**. Otherwise you'll get cryptic
`NameError`s during route registration.

### Footgun — `Annotated[X, Body(embed=True)]` parameter ordering

Several handlers use `inputs: Annotated[InputValueRequest | None,
Body(embed=True)] = None`. If you add a new keyword-only param after a
defaulted one, FastAPI will silently accept the request body but pass
None. Always pass `embed=True` explicitly when multiple body params are
expected.

## Reading guide

1. `api/router.py` (98 lines) — the table of contents.
2. `api/v1/endpoints.py:153` (`simple_run_flow`) — the canonical
   API-to-graph bridge. Read top-to-bottom from `_run_flow_internal`
   through `simple_run_flow` and `run_graph_internal`.
3. `lfx/events/event_manager.py` (~140 lines) — small enough to read
   end-to-end. The trick is the `__getattr__` dispatching to registered
   event names.
4. `api/v1/chat.py:163` (`build_flow`) and `api/build.py:59`
   (`start_flow_build`) — the canvas-side flow.
5. One small router end-to-end:
   `api/v1/health_check_router.py` (65 lines) is perfect to see the
   typical handler shape: `Depends(DbSession)`, Pydantic response,
   raise `HTTPException` for failure.

After that, the rest of v1 is variations on the theme.
