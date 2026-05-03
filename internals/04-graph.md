# Module 4 — Graph engine

How a saved flow becomes something that runs. This is the bridge between
"a JSON blob the canvas drew" and "Python coroutines awaiting each
other."

## TL;DR

- Real code lives in **`src/lfx/src/lfx/graph/`**. `langflow.graph` is a
  6-line re-export shim (same pattern as Module 3).
- Three core classes: **`Graph`**, **`Vertex`**, **`Edge`** (with
  `CycleEdge` for cycle-aware variants).
- Construction goes **flow JSON → vertices → component instances → DAG**.
- Execution is a **layered async scheduler**: topological sort produces a
  first layer; each layer runs in parallel via `asyncio.gather`; finished
  vertices unlock successors via the **`RunnableVerticesManager`**.
- A vertex's `build()` is mostly orchestration — the actual user code
  invocation is `Component.run()` (Module 3).

## File map

```text
src/lfx/src/lfx/graph/
├── graph/
│   ├── base.py                    2462 lines — the Graph class
│   ├── runnable_vertices_manager.py  133  — the scheduler
│   ├── constants.py                63  — Finish sentinel + VertexTypesDict
│   ├── schema.py                   53  — TypedDicts (GraphData, GraphDump, ViewPort)
│   ├── ascii.py                   202  — ASCII art renderer (debug)
│   ├── state_model.py              66  — Pydantic state model from a graph
│   └── utils.py                  1043  — sort_vertices, helpers
├── vertex/
│   ├── base.py                    950  — Vertex class
│   ├── vertex_types.py            486  — Vertex subclasses
│   ├── param_handler.py           361  — input/param resolution
│   └── schema.py                   26  — NodeData TypedDict
├── edge/
│   ├── base.py                    337  — Edge + CycleEdge
│   └── schema.py                  119  — handle TypedDicts/models
├── flow_builder/                       — programmatic flow construction
├── state/                              — state vertex helpers
├── schema.py                           — CHAT_COMPONENTS, ResultData, RunOutputs
└── utils.py                            — log_vertex_build, rewrite_file_path...
```

## The three core classes

### `Graph`

`src/lfx/src/lfx/graph/graph/base.py:63`

A `Graph` is the runtime container for a flow. It owns:

| Attribute | What it holds |
|---|---|
| `vertices: list[Vertex]` | All vertices in topological-friendly order |
| `vertex_map: dict[str, Vertex]` | Fast lookup by vertex ID |
| `edges: list[CycleEdge]` | All edges (after cycle detection) |
| `predecessor_map`, `successor_map` | Adjacency (vertex_id → list of IDs) |
| `in_degree_map` | For topo sort |
| `cycle_vertices: set[str]` | Vertices participating in a cycle |
| `run_manager: RunnableVerticesManager` | The scheduler — see below |
| `vertices_layers: list[list[str]]` | Topo-sorted layers (after `sort_vertices`) |
| `_first_layer: list[str]` | The first runnable layer |
| `_run_queue: deque[str]` | What's left to schedule |
| `flow_id`, `flow_name`, `user_id`, `session_id` | Identity |
| `_context: dotdict` | Per-run shared dict accessible to components via `self.ctx` |
| `_tracing_service: TracingService \| None` | Lazy — set on first access |

### `Vertex`

`src/lfx/src/lfx/graph/vertex/base.py:49`

A `Vertex` is the runtime wrapper around a Component instance inside a
graph. It has both **graph-shaped** state (id, edges, predecessors,
state) and **execution** state (built, built_object, artifacts, result,
logs).

Important attributes:

| Attribute | Meaning |
|---|---|
| `id: str` | Unique within the graph (`"ComponentName-XXXXX"`) |
| `custom_component: Component \| None` | The actual Component instance — set by `add_component_instance` (line 140) |
| `params: dict` | Raw parameter values, possibly containing references to other vertices |
| `outputs: list[dict]` | Output specs from the saved node data |
| `built: bool` | Has this vertex's `build()` finished? |
| `built_object: Any` | The primary output value (or `UnbuiltObject` sentinel) |
| `result: ResultData \| None` | Wrapped result returned by `finalize_build` |
| `state: VertexStates` | ACTIVE / INACTIVE / ERROR (line 41) |
| `frozen: bool` | If True and built, reuse cached result instead of re-running |
| `is_input`, `is_output` | Detected from class name against `INPUT_COMPONENTS` / `OUTPUT_COMPONENTS` |
| `is_loop` | True if any output has `allows_loop=True` |
| `is_state` | True if the component is a state vertex |
| `steps: list[Callable]` | Build steps to run; default `[self._build]` |

### `Edge`

`src/lfx/src/lfx/graph/edge/base.py:44`

Each edge has a **source handle** (output of source vertex) and a
**target handle** (input of target vertex). Validation happens at
construction time (line 87) and asserts the types are compatible.

Key bits:

- `source_id`, `target_id`: vertex IDs.
- `target_param: str | None`: the **input field name** on the target —
  this is how the engine knows which input to write to.
- `source_handle: SourceHandle` / `target_handle: TargetHandle` —
  Pydantic models with `output_types` and `input_types`.
- `is_cycle: bool` — set during cycle detection. `CycleEdge` adds the
  bookkeeping to safely break cycles at runtime.
- `TYPE_MIGRATIONS` (line 14): maps legacy type names — `Data → JSON`,
  `DataFrame → Table` — so old flow JSON still validates against the
  new type system. Why this matters: if you ever rename a `field_typing`
  type, you'll add an entry here rather than break old saved flows.

## Vertex subclasses

`src/lfx/src/lfx/graph/vertex/vertex_types.py`

| Class | When it's used | Notable |
|---|---|---|
| `ComponentVertex` | All new-style `Component`-based components | The default. Has `get_input`/`get_output` proxies to the component (line 45). `_update_built_object_and_artifacts` handles a 3-tuple result `(component, built_object, artifacts)` for cases where the component re-binds itself (line 67). |
| `CustomComponentVertex` | Legacy "code component" feature (user-authored Python in the UI) | `base_type="custom_components"` |
| `InterfaceVertex` | Chat-shaped components (ChatInput, ChatOutput, etc.). Membership in `CHAT_COMPONENTS` enum drives this | Special handling for streaming, `built_result` text extraction |
| `StateVertex` | Components that read/write graph state | Marked `is_state=True`; handled separately in cycle/scheduling |

The mapping from `vertex_type` (string from flow JSON) to vertex class
lives in `VertexTypesDict` (`graph/graph/constants.py:29`):

```python
{
    "CustomComponent": CustomComponentVertex,
    "Component":       ComponentVertex,
    **{name: InterfaceVertex for name in CHAT_COMPONENTS},
}
```

`Graph._create_vertex` (`graph/graph/base.py:2133`) reads the node's
`type` and `node.template._type` and dispatches to the right class.

## Construction — three paths in

### 1. From flow JSON (production)

`Graph.from_payload(payload, flow_id, flow_name, user_id, context)`
— `graph/graph/base.py:1160`.

```text
Graph.from_payload(payload)
  validate_flow_for_current_settings(payload)          # security: reject blocked components
  graph = Graph(flow_id=..., flow_name=..., ...)
  graph.add_nodes_and_edges(payload["nodes"], payload["edges"])
       └─ stores raw_graph_data, builds vertex objects, sets predecessor/successor maps
```

The `validate_flow_for_current_settings` call is **defense-in-depth** —
even if an API endpoint forgets to validate first, the graph constructor
re-checks. The comment at line 1184 calls this out: an oversight in API
land could mean arbitrary code execution, so they belt-and-suspender it.

A constructed-but-not-prepared graph is inert. To run it you call
`prepare()` (or it's called for you by `async_start`).

### 2. From Component objects (tests + lfx)

```python
chat_in = ChatInput()
prompt = Prompt(template="Say hi to {name}").set(name=chat_in.text)
chat_out = ChatOutput().set(input_value=prompt.text)

graph = Graph(start=chat_in, end=chat_out)
async for result in graph.async_start(inputs=[{"input_value": "world"}]):
    print(result)
```

`Component.set(**kwargs)` (Module 3, `component.py:445`) handles the
wiring — kwargs that match input names become connections (when the
value is another component's output method) or parameter values (when
the value is a literal).

`Graph.__init__` with both `start` and `end` calls `prepare()`
automatically (line 142).

This path is heavily used in `src/backend/tests/unit/components/`.

### 3. Programmatic via `add_component`

`Graph.add_component(component, component_id=None)`
(`graph/graph/base.py:273`) and `add_component_edge(source_id,
(output_name, input_name), target_id)` (line 306) build a graph
imperatively. Used by `flow_builder/`.

## Execution lifecycle

The user-facing entry points:

| Method | Use when |
|---|---|
| `graph.async_start(...)` | Async generator. Yields per-vertex results. **Preferred** for new code. |
| `graph.arun(...)` | Async, returns the full result list. Higher level. |
| `graph.start(...)` | Sync wrapper. Spins up a thread + event loop and yields results. |

### The path from `async_start` to your component method

```text
async_start(inputs, max_iterations, config, event_manager, ...)
  prepare(start_component_id)              # idempotent; topo-sorts; builds run_map
  initialize_run()                         # spans up tracing
  while should_continue(...):
      result = await astep(event_manager=..., inputs=...)
        process(...)                       # runs the next layer
        OR pulls from _run_queue
      yield result
      if isinstance(result, Finish):
          return
```

`process` (`graph/graph/base.py:1678`) is the layered scheduler:

```text
process(start_component_id)
  first_layer = sort_vertices(start_component_id)
  to_process = deque(first_layer)
  while to_process:
      tasks = [
          asyncio.create_task(build_vertex(vertex_id, ...))
          for vertex_id in to_process
      ]
      next_runnable = await _execute_tasks(tasks, ...)
      to_process = next_runnable
```

For each vertex in the current layer, **`build_vertex`** is called —
they all run in parallel, awaited together. When all finish,
`_execute_tasks` consults `RunnableVerticesManager` to find newly-unlocked successors and feeds them into the next iteration.

### `Graph.build_vertex` — the per-vertex orchestrator

`graph/graph/base.py:1540`. Responsibilities:

1. Mark vertex as "being run" in the manager.
2. Decide if a build is needed:
   - Loop components: **always** build (even if frozen).
   - Frozen + cached: try `chat_service.get_cache(vertex.id)`. On hit,
     restore vertex state from cached dict and call `finalize_build`.
   - Otherwise: build.
3. If building: call `vertex.build(...)`, then write result to cache.
4. Wrap result in `VertexBuildResult` NamedTuple and return.

### `Vertex.build` — the per-vertex execution

`graph/vertex/base.py:782`:

1. **Lazy load** the component module if `lazy_load_components` setting
   is on (line 793).
2. Acquire `self.lock` to make the build re-entry-safe.
3. **Short-circuit if INACTIVE**: returns `None` (the branch was
   deactivated by `Component.stop()`).
4. **Frozen-and-built**: return the requester's portion of the cached
   result via `get_requester_result(requester)`.
5. Inject `session_id` into params if relevant.
6. **For ChatInput**: merge in user-provided `inputs` (the chat message
   the API call carried) + any uploaded files into `raw_params`.
7. Run each step in `self.steps`. Default is just `[self._build]`.
8. `finalize_build()` — wrap into `ResultData`.
9. Log a transaction (success).
10. Return `get_requester_result(requester)` — what the *consumer* of
    this vertex needs.

### `Vertex._build` — what the default step does

`graph/vertex/base.py:388`:

1. **Recursively build all predecessors** via
   `_build_each_vertex_in_params_dict()`. This is where the DAG actually
   gets traversed: each input parameter that is a reference to another
   vertex triggers a build of that vertex first. Cycles are handled
   specially via `CycleEdge`.
2. **Instantiate the component** via
   `initialize.loading.instantiate_class(user_id, vertex, event_manager)`.
   This produces the live `Component` instance and sets it on the
   vertex.
3. Call `_build_results(...)` — which **invokes `Component.run()`**
   (Module 3).
4. `_validate_built_object` — sanity-check the result.
5. `self.built = True`.

So the shortest possible answer to "where does my component code get
called from?" is:

```text
Graph.process → build_vertex → Vertex.build → Vertex._build →
  Vertex._build_results → Component.run → _run → build_results →
    _build_results → method() per output
```

Eight stack frames between the scheduler and your `def combine_texts(self) -> Message:`.

## The scheduler — `RunnableVerticesManager`

`src/lfx/src/lfx/graph/graph/runnable_vertices_manager.py` (133 lines —
small, worth reading end-to-end).

State it tracks:

| Attribute | Role |
|---|---|
| `run_predecessors[v]` | List of predecessors v is still waiting on |
| `run_map[v]` | Successors of v (built from predecessor_map) |
| `vertices_to_run` | Set of vertices that should eventually run |
| `vertices_being_run` | Currently-executing vertices |
| `cycle_vertices` | Vertices in a cycle |
| `ran_at_least_once` | Cycle vertices that have completed at least once |

The decision function is **`is_vertex_runnable(v, is_active, is_loop)`**
(line 56):

```python
return (
    is_active
    and v not in vertices_being_run
    and v in vertices_to_run
    and are_all_predecessors_fulfilled(v, is_loop=is_loop)
)
```

`are_all_predecessors_fulfilled` (line 67) has cycle special-casing:

- **Non-cycle vertex**: just needs an empty `run_predecessors[v]`.
- **Cycle vertex, first run**: must be a loop AND every pending pred
  must be a cycle vertex (you can't have an ordinary upstream still
  pending).
- **Cycle vertex, has run before**: strict — wait until nothing pending
  AND nothing else from the cycle is mid-run.

The reason this matters: cycles in langflow are how iteration works
(loop, agentic loops). The scheduler has to be careful not to deadlock
or over-eagerly fire cycle vertices.

When a vertex finishes, `remove_from_predecessors(v)` peels v off the
pending list of every successor (line 102), which is what unblocks them.

## Topological sort and layers

`Graph.sort_vertices` (`graph/graph/base.py:2231`) → `get_sorted_vertices`
(`graph/graph/utils.py`). Returns `(first_layer, remaining_layers)`.
Layers are built so that within a layer, no two vertices have an edge
between them — i.e. layer N depends only on layers `< N`. That's why
`process` can launch a whole layer in parallel.

Two reordering passes are available:

- `sort_interface_components_first(layers)` — chat I/O components first
  (line 2263).
- `sort_by_avg_build_time(layers)` — slowest-first within a layer to
  improve overall wall time (line 2278).

## Vertex states and conditional routing

Two **separate** mechanisms can stop a vertex from running:

1. **`VertexStates`** (ACTIVE / INACTIVE / ERROR). `Component.stop()`
   marks a branch INACTIVE; INACTIVE vertices return `None` and don't
   propagate. Used for things like conditional outputs (a component with
   two outputs picks one path).

2. **`conditionally_excluded_vertices`** (`Graph.__init__`, line 109). A
   newer routing system, kept distinct from ACTIVE/INACTIVE specifically
   to avoid interaction with the cycle/scheduler logic. Used by explicit
   conditional-router components.

Both are checked by `is_vertex_runnable` (line 2291).

## Cycles and `CycleEdge`

Detected during `_build_graph()` (`base.py:1338`). A normal `Edge`
becomes a `CycleEdge` if the edge participates in a cycle —
`CycleEdge.get_result_from_source` knows to break the cycle by
returning the previously-cached value rather than recursing.

`Graph._set_cache_to_vertices_in_cycle()` (line 1348) pre-marks every
vertex in a cycle as cacheable so the second iteration of the loop can
read prior outputs.

## Result objects

Two important shapes returned from a build:

- **`VertexBuildResult`** (`graph/graph/schema.py:36`): `(result_dict,
  params, valid, artifacts, vertex)`. What `build_vertex` returns to
  callers / yields from `async_start`.
- **`ResultData`** (`graph/schema.py`): the inner result dict containing
  `results`, `artifacts`, `outputs`, `logs`, `messages`,
  `component_display_name`, `component_id`, `token_usage`. Constructed
  by `Vertex.finalize_build` (`vertex/base.py:525`).

## What's safe to touch

### Safe

- Adding an integration component (Module 3 covers this) — no graph
  changes needed.
- Reading graph state in your component via `self.graph`,
  `self.graph.context`, `self.graph.session_id`. Don't mutate fields
  you don't own.
- Using `Component.stop(output_name)` / `Component.start(output_name)`
  to deactivate branches.

### Risky

| Change | Why it's risky |
|---|---|
| Editing `RunnableVerticesManager` | Affects every flow's scheduling. Cycle logic is subtle; a bug here causes deadlocks or duplicate runs. |
| Editing `Vertex.build` or `Vertex._build` | Same blast radius; also where the lazy-loading hook lives. |
| Adding a new vertex type | You must register it in `VertexTypesDict._build_dict` AND `_create_vertex` must dispatch correctly. Easy to break old flow JSON. |
| Changing `Edge` type validation | Old flow JSON may not satisfy stricter rules. Use `TYPE_MIGRATIONS` to keep back-compat. |
| Changing the `ResultData` shape | Frontend reads this over the API. Module 5 territory. |

### Footgun — flow JSON schema

Vertex `id`s look like `"ComponentName-ABCDE"` (5-char nanoid suffix).
The prefix matches `Component.__class__.__name__`. Renaming a class
makes old saved flows fail to load. Same as Module 3's warning, just
with the consequence visible from this side: the graph engine searches
for the component by name when instantiating.

## How a flow runs end-to-end (quick map)

```text
HTTP POST /run/{flow_id}        # Module 5
   │
   ▼
load flow from DB               # Module 6
   │
   ▼
Graph.from_payload(flow_json)
   ├─ from_payload         base.py:1160
   ├─ add_nodes_and_edges  base.py:257
   └─ _build_graph         base.py:1338
        ├─ _build_vertices  → Vertex(...) per node, dispatched by VertexTypesDict
        ├─ _build_edges     → CycleEdge(...) per edge, with type validation
        └─ _instantiate_components_in_vertices

graph.async_start(inputs)
   ├─ prepare(start_component_id)
   │    ├─ initialize() → _build_graph
   │    ├─ sort_vertices() → first_layer, layers
   │    └─ run_manager.build_run_map()
   ├─ initialize_run() → tracing spans
   └─ loop:
        astep() → process()
           layer-by-layer:
              tasks = [build_vertex(v) for v in layer]
              await _execute_tasks(tasks)
              new_runnable = run_manager.next…
        yield VertexBuildResult per vertex
        on Finish, return
```

That's the whole engine. Everything else is helpers, ASCII rendering,
state-model generation, and tracing wiring.

## Reading guide

If you're going to touch graph code, read in this order:

1. `runnable_vertices_manager.py` (133 lines) — the scheduling brain.
2. `graph/edge/base.py:Edge` (~150 lines for the class itself) —
   handle/type model.
3. `graph/vertex/base.py:Vertex.__init__` and `Vertex.build` /
   `Vertex._build` — what one vertex does.
4. `graph/graph/base.py:Graph.__init__`, `from_payload`, `prepare`,
   `process`, `build_vertex` — the orchestrator.
5. `vertex_types.py` — when each subclass kicks in.

Then trace a single test from `src/backend/tests/unit/graph/` end-to-end
with breakpoints. After that you'll have a working mental model.
