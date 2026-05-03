# v1 vs v2 — what's the difference

A focused reference complementing [`05-api.md`](./05-api.md). Use this
when you need to answer "which API should I call?" or "which version
should my new endpoint go in?"

## Different audiences, different shapes

**v1 = what the React canvas needs.** ~30 sub-routers, many flagged
`include_in_schema=False`, schemas shaped around the canvas's internal
data model. Built by accretion as the UI grew. No stability guarantee
— it evolves with the frontend.

**v2 = what an external integrator should target.** Four routers
(`workflows`, `files`, `mcp`, `registration`). Designed once,
deliberately stable, OpenAPI-documented, with proper error contracts.

## Side-by-side

| Concern | v1 | v2 |
|---|---|---|
| **Routers** | ~30 (chat, endpoints, flows, folders, projects, monitor, traces, voice, models, mcp_projects, …) | 4 (workflows, files, mcp, registration) |
| **Naming** | "flows", "endpoints" | "workflows" — chosen as the public-facing term |
| **Auth** | mixed: cookie/JWT for canvas routes, API key for `/run`, public for some | API key only (`api_key_security`) — service-to-service mindset |
| **Feature gating** | mostly always-on | `/workflows` gated by `developer_api_enabled` setting → 403 with structured error if off; opt-in for production |
| **Execution modes** | `/run` (single-shot) and `/build/{id}/flow` (canvas, returns job_id) — different shapes | `/workflows` POST with explicit `sync` / `stream` / `background` flags — one shape, three modes |
| **Job persistence** | `JobQueueService` (in-memory, langflow-only) | `JobService` (DB-backed via `job` table, Module 6) — survives restarts; job status queryable later |
| **Schemas** | frontend-shaped: returns canvas-internal data | dedicated Pydantic models — `WorkflowExecutionRequest`, `WorkflowExecutionResponse`, `WorkflowJobResponse`, `WorkflowStopResponse` |
| **Errors** | `HTTPException` with raw `detail` strings | structured envelopes — `{"error": "...", "code": "DEVELOPER_API_DISABLED", "message": "..."}` — `code` is programmatic-handler-friendly |
| **Timeout** | per-worker (gunicorn) | explicit `EXECUTION_TIMEOUT = 300s` constant + dedicated `WorkflowTimeoutError` exception class |
| **OpenAPI** | many routes hidden via `include_in_schema=False` | all in schema (registration is the exception) |
| **Stability** | breaks freely with frontend changes | intended-stable surface |

## File map

```text
src/backend/base/langflow/api/
├── v1/
│   ├── chat.py            806   # /build/{id}/flow, /build/{job_id}/events
│   ├── endpoints.py      1227   # /run, /webhook, /process (deprecated), /custom_component
│   ├── flows.py           590   # CRUD for flows
│   ├── ... ~25 more sub-routers
└── v2/
    ├── workflow.py             # POST /workflows  (sync/stream/background)
    │                           # GET  /workflows  (job status)
    │                           # POST /workflows/stop
    ├── files.py                # /files CRUD (user-scoped, not flow-scoped)
    ├── mcp.py                  # /mcp/servers/* MCP server management
    ├── registration.py         # OAuth-style registration (include_in_schema=False)
    ├── converters.py           # v1 ↔ v2 response converters
    ├── workflow_reconstruction.py
    └── schemas.py              # v2-specific Pydantic models
```

## Practical guidance

- **Calling from the canvas / frontend** → use v1. The frontend
  already does.
- **Calling from another service / script / curl / third-party
  integration** → use v2 (`POST /api/v2/workflows`). Structured
  errors, stable schema, durable jobs, proper timeout handling.
  Enable `developer_api_enabled` in settings first.
- **Adding a new endpoint** → if it's UI-facing, v1; if it's
  externally consumable, v2. Not both.
- **The `/run` endpoint in v1 is *not* deprecated** but it's the
  legacy of the v2-style API — prefer v2 `/workflows` for new
  integrations.

## Concrete example — same intent, different shapes

### v1 — `POST /api/v1/run/{flow_id}`

```json
// request
{
  "input_value": "hello",
  "tweaks": {"OpenAIModel-AbCd1": {"temperature": 0.0}},
  "session_id": "session-123"
}
```

Returns `RunResponse` (or an SSE stream when `?stream=true`). Errors
are HTTP 400/404/500 with a string `detail`:

```json
// 400 Bad Request
{ "detail": "Flow with id ... not found" }
```

### v2 — `POST /api/v2/workflows`

```json
// request
{
  "flow_id": "...",
  "inputs": {"input_value": "hello"},
  "tweaks": {"OpenAIModel-AbCd1": {"temperature": 0.0}},
  "session_id": "session-123",
  "background": false,
  "stream": false
}
```

Returns `WorkflowExecutionResponse` with structured fields, or a
`WorkflowJobResponse` with a `job_id` (when `background=true`) you
can poll later via `GET /api/v2/workflows?job_id=...`. Errors come
as structured envelopes:

```json
// 403 with code
{
  "error": "Developer API disabled",
  "code": "DEVELOPER_API_DISABLED",
  "message": "Developer API is not enabled. Contact administrator to enable this feature."
}
```

The `code` field is what makes v2 errors actually programmable —
clients can `switch (error.code)` instead of regexing the message.

## Why both exist

Two simultaneous needs:

1. The frontend has been calling v1 for years. Breaking it would
   require lockstep frontend changes for every backend tweak.
2. Increasing demand from integrators for a stable, documented,
   service-to-service API.

Rather than overhaul v1 in place (which would shatter the frontend),
the team froze v1 as the "internal-but-public" API and started v2 as
the **clean public surface**. The two coexist; v2 will gradually
absorb the externally-relevant pieces of v1, but v1 itself isn't going
anywhere because the canvas depends on it.

## Reading guide

1. `src/backend/base/langflow/api/router.py` (98 lines) — see how
   both prefixes are mounted side-by-side.
2. `src/backend/base/langflow/api/v2/workflow.py:98-120` — read the
   router definition, the `check_developer_api_enabled` dependency,
   and the `execute_workflow` handler. Compare to
   `api/v1/endpoints.py:582` (`simplified_run_flow`) — same intent,
   different shape.
3. `lfx/schema/workflow.py` — the v2 Pydantic models.
4. `langflow/api/v2/converters.py` — `run_response_to_workflow_response`
   shows how v1's `RunResponse` is mapped into v2's structured shape.
   Useful when you need to add a new v2 endpoint that wraps existing
   v1 internals.
