# HITL — "user at canvas" implementation plan

**Status:** shipped (Phase 1)
**Last updated:** 2026-05-03
**Related:** [hitl.md](./hitl.md) (the broader analysis), [hitl-onboarding.md](./hitl-onboarding.md) (postmortem)

## Scope

A **HumanInput component** that pauses a flow mid-run and waits for the
user's response from the canvas/Playground. Pause duration: seconds to
~5 minutes. The user is **assumed to be at the canvas** with the SSE
stream open.

### In scope

- Synchronous "ask the user a question" mid-flow.
- Inline prompt UI in the Playground (text or choice).
- Vertex shows a "waiting on user" badge on the canvas.
- Tab-close cancels the awaiting vertex cleanly.
- Single-flow, single-run, single-user.

### Out of scope

- Durable pause across worker restart / overnight approval (see
  [hitl.md](./hitl.md) §"What real HITL would require").
- Multi-user approval (one user runs, another approves).
- Resume by someone other than the run's owner.
- Background/email/Slack notifications.

## Architecture choice

The component blocks inside an `asyncio.Event.wait()` for the duration
of a single HTTP request (the `/build/{flow_id}/flow` build, or the
`/run/{flow_id}` SSE stream). A new API endpoint sets the event with
the user's value. **Process-local registry** for phase 1; **Redis-
backed** for phase 2.

```text
canvas             backend                              graph engine
──────             ───────                              ────────────
[Run]
  POST /build/{flow_id}/flow ────►
                                  graph.async_start()
                                    layer N runs, vertex X = HumanInput
                                                     │
                                       Component.run() awaits Event ◄──── registry[token] = (Event, None)
                                       sends SSE { event: "human_input_required", token, prompt }
  ◄── SSE event ───────────────
[Inline prompt renders]
  POST /api/v1/human_input/{token} { value } ─►
                                                  registry[token].set(value)
                                                  ◄────── Event fires; vertex returns Message(text=value)
                                                  layer N+1 runs, ...
                                  ◄──── more SSE events
[chat updates as normal]
                                  end_vertex / end events
```

## Foreseen changes — by module

### Module 3 (component framework) — new component, no framework changes

New file: `src/lfx/src/lfx/components/input_output/human_input.py`

```python
class HumanInputComponent(Component):
    display_name = "Human Input"
    description = "Pause the flow and wait for the user's response from the canvas."
    icon = "user-check"
    name = "HumanInput"

    inputs = [
        MessageTextInput(name="prompt", display_name="Prompt", required=True),
        DropdownInput(
            name="response_kind",
            display_name="Response kind",
            options=["text", "approve_deny", "choice"],
            value="text",
        ),
        StrInput(name="choices", display_name="Choices (comma-separated)", advanced=True, is_list=True),
        FloatInput(name="timeout_seconds", display_name="Timeout (s)", value=300, advanced=True),
        StrInput(name="default_on_timeout", display_name="Default value on timeout", advanced=True),
    ]
    outputs = [Output(name="response", display_name="Response", method="ask")]

    async def ask(self) -> Message: ...
```

The method awaits the registry's event; on timeout returns the default
value (or raises). Type system unchanged — output is plain `Message`.

### Module 5 (API layer) — one new endpoint, one new event

**New event type** in `lfx/events/event_manager.py`:

```python
manager.register_event("on_human_input_required", "human_input_required")
manager.register_event("on_human_input_received", "human_input_received")  # for canvas to clear the prompt
```

Payload:

```json
{
  "event": "human_input_required",
  "data": {
    "token": "<run_id>:<vertex_id>:<nanoid>",
    "flow_id": "...",
    "vertex_id": "HumanInput-AbCd1",
    "prompt": "Approve sending email?",
    "response_kind": "approve_deny",
    "choices": null,
    "timeout_seconds": 300
  }
}
```

Add the new event to **both** pre-baked managers
(`create_default_event_manager` and `create_stream_tokens_event_manager`)
so it works for canvas builds *and* `/run` streaming.

**New endpoint** in `api/v1/`:

```
POST /api/v1/human_input/{token}
   body: { "value": "...", "files": [...]? }
   auth: CurrentActiveUser, must own the run
   200 ─► registry sets the event, vertex unblocks
   404 ─► token unknown / already consumed / expired
   403 ─► token belongs to a different user's run
```

Plus a tiny GET for diagnostics:

```
GET /api/v1/human_input/{token}
   200 ─► { pending: bool, prompt: str, expires_at: iso }
```

Wire it up in `api/router.py` next to the other v1 routers.

### Module 2 (services) — new tiny service

Add `services/human_input/` (langflow-only, since the canvas is
langflow-only):

```text
services/human_input/
├── service.py     — HumanInputService(Service)
└── factory.py     — HumanInputServiceFactory
```

Phase-1 service interface:

```python
class HumanInputService(Service):
    name = "human_input_service"

    async def register_pending(self, token: str, *, owner_user_id: UUID,
                                prompt: str, response_kind: str,
                                timeout_seconds: float) -> asyncio.Event: ...

    async def submit(self, token: str, value: str, *,
                      submitting_user_id: UUID) -> None:
        # validates token exists, owner matches, sets the event

    async def cleanup_expired(self) -> None: ...   # background task, every 30s
```

Storage:

- **Phase 1**: `dict[str, _PendingEntry]` in the service instance.
  Process-local. Document: dev/single-worker only.
- **Phase 2**: Redis-backed via the existing cache service abstraction
  + Redis pub/sub for cross-worker wake-up.

Add `HUMAN_INPUT_SERVICE` to `services/schema.py:ServiceType`.
Add `get_human_input_service()` to `services/deps.py`.

### Module 4 (graph engine) — no engine changes needed

The component awaits inside its `ask()` method like any other async
component. The graph engine doesn't know it's "paused" — to the engine
it's just a slow vertex.

Caveat: the `RunnableVerticesManager` keeps the vertex in
`vertices_being_run` for the entire wait. That's fine — it just means
no successor can start until the human responds, which is correct.

### Module 6 (persistence) — no schema changes

Phase 1 is in-memory. Phase 2 uses Redis. Neither touches Postgres.

Optionally, add a row to `transaction` (Module 6) when a human input
is received so the trace viewer can show "user said: X at 12:34:56".
Reuses existing `TransactionTable` shape.

### Module 7 (frontend) — biggest change

**New events handled in `utils/buildUtils.ts`**:

```ts
case "human_input_required":
  useFlowStore.getState().setPendingHumanInput(data);
  // also surface in messagesStore so the Playground renders the prompt
  break;
case "human_input_received":
  useFlowStore.getState().clearPendingHumanInput(data.token);
  break;
```

**New flowStore slice**:

```ts
pendingHumanInputs: Record<string, HumanInputPrompt>;  // by token
setPendingHumanInput: (p: HumanInputPrompt) => void;
clearPendingHumanInput: (token: string) => void;
submitHumanInput: (token: string, value: string) => Promise<void>;
```

**Playground prompt UI** in `components/core/playgroundComponent/`:

- A new chat-view message kind: `"human_input_prompt"`.
- Renders a prompt label + (text field | yes/no buttons | radio
  group) depending on `response_kind`.
- Calls `submitHumanInput(token, value)` → react-query mutation
  `usePostHumanInput(token)`.
- On success the prompt is replaced with the user's value as a normal
  user message in the chat.

**Vertex badge** in `CustomNodes/GenericNode/`:

- Add a new `BuildStatus.WAITING_FOR_USER` to `constants/enums.ts`.
- `useBuildStatus` hook recognizes it and renders an amber pulse +
  "waiting" tooltip.
- `end_vertex` event sets `BUILT`; `human_input_required` for vertex
  X sets it to `WAITING_FOR_USER`.

**Cancel UX**:

- The existing `RequestCancelledMiddleware` cancels the build task
  when `request.is_disconnected()` returns true. That triggers
  `asyncio.CancelledError` in the awaited `Event.wait()`, which the
  HumanInput component catches and translates to a clean error.
- The component's `__cancelled__` path also wakes the registry so it
  can drop the entry (avoid leaks).

### Module 1 (bootstrap) — one new lifespan task

Add a periodic cleanup task in the lifespan to call
`human_input_service.cleanup_expired()` every 30s:

```python
human_input_cleanup_task = asyncio.create_task(_periodic_cleanup(...))
# in finally:
human_input_cleanup_task.cancel()
```

Same pattern as `sync_flows_from_fs_task`.

## Risks & open questions

| Risk | Mitigation |
|---|---|
| **Multi-worker resume**: build runs on worker 1, resume hits worker 2 → registry miss. | Phase 1: document "use --workers 1 in dev." Phase 2: Redis pub/sub. |
| **Worker timeout** (gunicorn `--timeout`) kills the await before the user responds. | Set `timeout_seconds` on the component to be < worker timeout. Document. |
| **Tab close** during pause leaves a stranded entry. | `RequestCancelledMiddleware` already cancels the task. The component must handle `CancelledError` and unregister. Cleanup task sweeps anything that escapes. |
| **Multiple HumanInput vertices** in the same flow run concurrently. | Tokens are unique per call (`run_id:vertex_id:nanoid`). Each has its own Event. |
| **Token replay / forgery**. | Token is server-generated and bound to `(flow_id, run_id, vertex_id, owner_user_id)`. Submit endpoint checks user. Single-use. |
| **Frontend race**: user submits twice quickly. | Mutation hook guards against double-submit. Backend returns 404 on second attempt. |
| **Streaming output components after HumanInput**: events should resume normally once the vertex unblocks. | Verify with a flow that has Agent → HumanInput → ChatOutput streaming. |

## Phasing

### Phase 1 — single-worker MVP (1 week)

1. `HumanInputComponent`.
2. `HumanInputService` with in-memory registry.
3. New event types in `EventManager`.
4. `POST /api/v1/human_input/{token}` endpoint.
5. flowStore slice + Playground prompt UI for "text" and
   "approve_deny" response kinds.
6. Vertex `WAITING_FOR_USER` badge.
7. Lifespan cleanup task.

Documentation note: requires single gunicorn worker
(`--workers 1`) for dev. Production deploys must wait for Phase 2.

### Phase 2 — Redis-backed for multi-worker (3-5 days after Phase 1)

1. Swap `HumanInputService` storage to Redis (key = token, value = JSON of pending entry).
2. Redis pub/sub for wake-up: subscriber on each worker; submit
   publishes; subscriber sets the local Event.
3. Settings flag: `human_input_backend = "memory" | "redis"` in
   `lfx/services/settings/`. Defaults to `memory`.
4. Update Phase 1 docs to remove the worker caveat.

### Phase 3 — beyond user-at-canvas (separate proposal)

Durable cross-restart pause via real checkpointing. Not part of this
plan; see [hitl.md](./hitl.md) §"What real HITL would require."

## Testing plan

- **Unit**: `HumanInputComponent` with a mocked `HumanInputService`;
  token generation; timeout path; cancellation path.
- **Integration**: a minimal flow `ChatInput → HumanInput → ChatOutput`,
  driven by the build endpoint, with the resume call coming from a
  parallel request to `/api/v1/human_input/{token}`. Verify SSE event
  ordering: build_start → human_input_required → resume call →
  end_vertex → end.
- **E2E (Playwright)**: open a flow with HumanInput, click Run, verify
  the prompt appears in the Playground, type/click response, verify
  flow completes.
- **Cancel**: open flow, click Run, close tab during pause, verify the
  registry entry is cleaned up within 30s.
- **Timeout**: set `timeout_seconds=2`, run, don't respond, verify
  default value flows or error surfaces.

## Files this will touch (rough inventory)

```
NEW   src/lfx/src/lfx/components/input_output/human_input.py
NEW   src/backend/base/langflow/services/human_input/__init__.py
NEW   src/backend/base/langflow/services/human_input/service.py
NEW   src/backend/base/langflow/services/human_input/factory.py
EDIT  src/backend/base/langflow/services/schema.py                 (+ HUMAN_INPUT_SERVICE)
EDIT  src/backend/base/langflow/services/deps.py                   (+ get_human_input_service)
EDIT  src/lfx/src/lfx/events/event_manager.py                       (+ events)
NEW   src/backend/base/langflow/api/v1/human_input.py               (router)
EDIT  src/backend/base/langflow/api/v1/__init__.py                  (export router)
EDIT  src/backend/base/langflow/api/router.py                       (mount)
EDIT  src/backend/base/langflow/main.py                              (+ cleanup task in lifespan)
EDIT  src/frontend/src/utils/buildUtils.ts                           (+ event handlers)
EDIT  src/frontend/src/stores/flowStore.ts                            (+ slice)
NEW   src/frontend/src/controllers/API/queries/human-input/use-post-human-input.ts
EDIT  src/frontend/src/components/core/playgroundComponent/chat-view (+ prompt message)
EDIT  src/frontend/src/CustomNodes/GenericNode/hooks/use-get-build-status.ts (+ status)
EDIT  src/frontend/src/constants/enums.ts                             (+ BuildStatus)
NEW   src/backend/tests/unit/components/test_human_input.py
NEW   src/backend/tests/integration/test_human_input_e2e.py
```

About **8 new files, 9 edits**. Concentrated impact, no engine
changes — fits the "user at canvas" scope cleanly.

## Decision points before starting

1. **Response kind v1**: text only, or text + approve_deny + choice?
   (Recommend text + approve_deny for v1, choice in a follow-up.)
2. **Timeout default**: 300s feels right for "user at canvas." Need
   to confirm against gunicorn's `--timeout` default in our deploy.
3. **Storage in v1**: confirm in-memory + worker-1 caveat is
   acceptable, or push to Redis from the start.
4. **Auth**: only the run's owner can submit. Public flows
   (`AccessTypeEnum.PUBLIC`) — what's the policy? Recommend rejecting
   human input on public flows in v1.

Once these are answered, this plan converts into a checklist and the
work begins.
