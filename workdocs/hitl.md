# Human-in-the-Loop (HITL)

**Status:** analysis
**Last updated:** 2026-05-03

## Question

> Why didn't the langflow team implement a Human-in-the-Loop component,
> or is HITL achievable using the existing components?

## Short answer

**No HITL component exists**, and the omission is **architectural, not
oversight**. Real HITL needs durable pause + resume; langflow's graph
engine is single-shot and request-scoped. About 90% of practical HITL
use cases can be approximated with existing components (chat sessions,
webhooks, conditional routing). The remaining 10% — long-lived
interrupts that survive process restarts — require a checkpointer the
codebase doesn't ship.

## Findings

### 1. There is no HITL component

Searched `src/lfx/src/lfx/components/` and `src/backend/base/langflow/components/`
for any of: `human.in.the.loop`, `HumanIn`, `HITL`, `interrupt`,
`approval`, `pause`, `resume`, `wait_for`. The only matches are in
unrelated component descriptions (e.g. AssemblyAI Lemur uses the
phrase "human-in-the-loop" in its docstring as a marketing term). No
component class implements pause-and-resume semantics.

The closest existing primitives in the components catalog:

| Component | File | What it does |
|---|---|---|
| `ChatInput` | `lfx/components/input_output/chat.py` | Reads the user's input from the Playground at the start of a run |
| `ChatOutput` | `lfx/components/input_output/chat_output.py` | Writes a message to the Playground (streaming-aware) |
| `Webhook` | `lfx/components/input_output/webhook.py` | Receives an HTTP POST body as input on a separate run |
| `Listen` / `Notify` | `lfx/components/flow_controls/{listen,notify}.py` | Pub/sub via `graph.context` — but **only within one run** |
| `Conditional Router` | `lfx/components/flow_controls/conditional_router.py` | Routes execution by a runtime value |
| `Loop` | `lfx/components/flow_controls/loop.py` | Iterates over a list of items |

### 2. The architectural reason

See [`internals/04-graph.md`](../internals/04-graph.md). The graph
execution model is:

```text
HTTP request arrives
  → load flow_id
  → Graph.from_payload(flow.data)
  → graph.async_start()
       prepare()                              # topo-sort
       loop:
           astep() → process()                # layer-by-layer
              build_vertex() per vertex in parallel
                  vertex.build() → Component.run() → output method()
           yield result
       Finish
  → return response (or close SSE stream)
HTTP request ends
  → Graph object is garbage-collected
```

Two facts make HITL hard:

1. **A vertex's `build()` must complete or raise.** There is no
   "yield until later" mechanic in the engine. Module 4's
   `RunnableVerticesManager` knows about three states — `pending`,
   `being_run`, `completed` — and **no concept of `paused`**.

2. **The `Graph` instance has no durable form.** When the FastAPI
   request that triggered `async_start` ends, the graph is dropped.
   The `vertex_build` table caches *results* (Module 6) but not
   suspended *state* (in-flight inputs, partial output streams,
   awaited futures, the `RunnableVerticesManager` state).

A durable HITL would require all four of:

- **Checkpointing** — serialize per-vertex state to a durable store
  at well-defined pause points.
- **Resumption** — reconstruct the graph and continue from the paused
  vertex with prior state restored.
- **Run identity** — a stable handle ("this paused run, here's the
  approval") addressable from outside.
- **Wake signal** — an HTTP/poll/socket path that unblocks the
  awaiting vertex.

None of these exist in lfx today.

### 3. Why the team probably didn't add it

(Inference from the architecture, not from a public statement.)

- **Mismatch with positioning**: langflow markets as a *visual flow
  builder*, not a stateful agent runtime. The execution model
  ("flow as function") matches that positioning.
- **LangGraph already exists**: the LangChain ecosystem ships
  LangGraph specifically for stateful agent loops with first-class
  `interrupt()` and `Checkpointer`. Building a parallel system in
  langflow would be duplicate effort.
- **Frontend complexity**: SSE event stream would need a `paused`
  state, persistent across page reloads, with direct-link
  resumption from notifications. Module 5's event model is built
  for "stream until done," not "stream until paused, possibly resume."
- **State storage gap**: where would paused state live? `vertex_build`
  is per-result, not per-paused-run. A new table + service would be
  needed (Module 6).
- **Existing patterns cover most needs**: chat sessions + webhooks
  + memory cover the common cases without engine changes.

## What's achievable today (three patterns)

### Pattern A — Multi-turn chat approval

**Use when:** approval is conversational and the user is sitting at
the chat UI.

```
ChatInput → ... → Agent → ... → ChatOutput
                   ↑                     ↓
                   └── Message Memory ───┘
```

Each user message is a separate graph run, glued by the same
`session_id`. The agent's instructions tell it to ask "approve?"
before destructive actions. The user's "yes/no" reply is just the
next message.

**Pros:** uses existing components, no engine changes, real-time UX.
**Cons:** requires the user to be present and connected; blocks for
the request duration.

### Pattern B — Webhook callback

**Use when:** approval is asynchronous, possibly hours later, by
someone away from the canvas.

```
Run #1: ChatInput → Draft Result → Email/Slack with approve URL → end
                       ↓
                       (state stored in DB by session_id /
                        custom Variable / external system)

Run #2 (triggered by clicking the approve URL):
   Webhook → load state by session_id → resume work → ChatOutput
```

Two runs, glued by an external system (the email/Slack reminder + the
recipient's click). Each run is short-lived. State persistence is
*your* responsibility — not the engine's.

**Pros:** durable across hours/days; works for offline approvers.
**Cons:** logically two flows, not one — your saved langflow has to
explicitly handle both; "state" is whatever you carry through Variables
or an external DB.

### Pattern C — Conditional routing on user input

**Use when:** approval is a literal yes/no value and the rest of the
flow can branch on it.

```
ChatInput → Conditional Router → [approved branch] → ...
                              └─→ [denied branch] → ...
```

Trivial; mostly useful when combined with A or B for the input
collection.

## The "in-process pause" hack

You *can* write a component whose output method awaits an external
signal:

```python
import asyncio
from lfx.custom import Component
from lfx.io import Output, MessageTextInput
from lfx.schema.message import Message

# Module-level registry: run_id -> asyncio.Event + value
_pending: dict[str, tuple[asyncio.Event, str]] = {}

class HumanInputComponent(Component):
    display_name = "Human Input (in-process)"
    inputs = [
        MessageTextInput(name="prompt", display_name="Prompt to user"),
    ]
    outputs = [Output(name="response", display_name="Response", method="ask")]

    async def ask(self) -> Message:
        run_id = self.graph.flow_id + ":" + self._id
        event = asyncio.Event()
        _pending[run_id] = (event, "")
        # ... emit a notification (Slack/UI) with run_id ...
        await event.wait()                          # blocks the request!
        _, value = _pending.pop(run_id)
        return Message(text=value)
```

Plus an API endpoint:

```python
@router.post("/resume/{run_id}")
async def resume(run_id: str, value: str):
    event, _ = _pending[run_id]
    _pending[run_id] = (event, value)
    event.set()
```

**This works** — for the lifetime of the original HTTP request.

**Why it's not real HITL:**

- Worker timeout (default 30 min for gunicorn) kills the awaited task
  → response never arrives.
- Module 1's lifespan teardown drops the registry on restart →
  in-flight pauses lost.
- A second gunicorn worker can't resolve the pause (registry is
  process-local) — would need Redis pub/sub at minimum.
- The frontend's SSE stream stays open the whole time, eating a
  connection slot.

Useful for **short approval windows (seconds to a few minutes)**.
Don't use it for "approve overnight" workflows.

## What real HITL would require

Sketched as a project, not a component:

1. **A `CheckpointService`** in `services/` (Module 2). Persists
   vertex state — inputs resolved, outputs computed-so-far, the
   `RunnableVerticesManager` snapshot — keyed by `(flow_id, run_id)`.
2. **A pause primitive in the engine** (Module 4). `Component.pause(token)`
   raises a `PauseExecution` exception; `Graph.process` catches it,
   checkpoints, and returns control to the caller with a
   "run_id paused, awaiting <token>" envelope.
3. **A resume API** (Module 5). `POST /api/v1/runs/{run_id}/resume`
   loads the checkpoint, injects the human's value as the paused
   vertex's output, and continues `process()` from the next layer.
4. **A new SSE event type** (`run_paused`) and frontend state for
   it (Module 7). The canvas would show a "Paused, waiting on …"
   badge; the Playground would render approve/deny buttons that
   call the resume endpoint.
5. **A persistence layer for in-flight vertex outputs** (Module 6).
   New table or extension of `vertex_build`. Includes Postgres
   notify/listen for cross-worker wake-up.

That's **5 of the 8 internals modules touched**. Not a small change.

## Recommendation

- **For most use cases**: stick with **Pattern A or B**. Multi-turn
  chat covers the common case; webhooks cover async approval.
- **For short in-process pauses (< 5 min)**: write a component using
  the `asyncio.Event` hack above + a custom resume endpoint via the
  plugin route system (Module 5's `load_plugin_routes`). Document
  the limits clearly.
- **For genuine durable interrupts**: don't fight the engine. Build a
  langflow component that **calls into LangGraph** for the stateful
  agent subsystem. LangGraph has first-class `Checkpointer` +
  `interrupt()`. Use langflow for orchestration around the LangGraph
  subgraph, not as a replacement for it.
- **If I were to build it natively in this fork**: the project sketch
  above is the path. ~2-3 weeks of focused work; needs schema
  migration, an engine change, an API addition, and frontend state.
  Worth doing only if HITL is a core feature for my use case.

## Open questions for me

- Do my actual flows need *durable* HITL, or is "user is at the
  canvas" sufficient? (If the latter, Pattern A is fine.)
- How long are realistic approval windows? (< 5 min → in-process hack;
  hours → Pattern B; days → durable HITL.)
- Is using LangGraph as a sub-runtime acceptable, or do I want
  everything visual in the canvas?

Answers determine whether to ship Pattern A/B docs, the in-process
hack as a custom component, or a full HITL subsystem.

## References

- [`../internals/04-graph.md`](../internals/04-graph.md) — engine
  execution model, why pause is hard.
- [`../internals/02-services.md`](../internals/02-services.md) — where
  a `CheckpointService` would live.
- [`../internals/05-api.md`](../internals/05-api.md) — where a
  `resume` endpoint would mount.
- [`../internals/06-persistence.md`](../internals/06-persistence.md) —
  where checkpoint state would persist.
- LangGraph docs: `interrupt()` and `Checkpointer` are the primitives
  to compare against.
