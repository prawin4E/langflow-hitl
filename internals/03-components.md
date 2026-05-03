# Module 3 — Component framework

This is what you'll touch most often if you're extending langflow. Get this
right and adding components becomes mechanical; get it wrong and you'll
break unrelated things.

## TL;DR

- A **Component** is a Python class with `inputs`, `outputs`, and methods
  named in those outputs. The class is the template; at run time each
  vertex in a flow gets its own instance.
- The **real implementation lives in `lfx`**, not in `langflow-base`.
  `langflow.custom`, `langflow.inputs`, `langflow.io` are thin re-export
  shims for backwards compatibility.
- The component is **double-faced**: one face for Python (typed mixins),
  one face for the frontend (a Pydantic `Input` model serialized to JSON
  the React canvas understands). The two are kept in sync by a
  `to_frontend_node()` step.

## The single most important architectural fact

You may search `src/backend/base/langflow/custom/custom_component/component.py` and find
24 lines. That file is just an import shim:

```text
src/backend/base/langflow/custom/custom_component/component.py:6
    from lfx.custom.custom_component.component import (
        BACKWARDS_COMPATIBLE_ATTRIBUTES, CONFIG_ATTRIBUTES, Component, ...
    )
```

The real `Component` class is **2015 lines** at:

```text
src/lfx/src/lfx/custom/custom_component/component.py
```

Same story for inputs and io:

| Public path you import from | Real source |
|---|---|
| `langflow.custom.Component` | `src/lfx/src/lfx/custom/custom_component/component.py` |
| `langflow.io.*Input` / `Output` | `src/lfx/src/lfx/inputs/inputs.py`, `src/lfx/src/lfx/template/field/base.py` |
| `langflow.inputs.*Input` | `src/lfx/src/lfx/inputs/inputs.py` |

**Implication:** if you edit `src/backend/base/langflow/custom/...` you'll
change nothing observable. If you edit `src/lfx/src/lfx/custom/...` you'll
change behavior **for every component in the system**. Don't edit lfx
component framework files unless you know what you're doing — that's the
single biggest cause of "I added a component and it broke other things."

## Class hierarchy

```text
BaseComponent          src/lfx/src/lfx/custom/custom_component/base_component.py:27
   ├── code parsing, function entrypoint, template_config building
   └── owns ._code, ._user_id, .field_config, a TTLCache

CustomComponent(BaseComponent)   src/lfx/src/lfx/custom/custom_component/custom_component.py:43
   ├── adds Langflow-specific runtime state: _vertex, status, _logs,
   │   _tracing_service, _flows_data, _artifacts
   ├── flow helpers: load_flow, list_flows, run_flow
   └── start()/stop() for branch control

Component(CustomComponent)       src/lfx/src/lfx/custom/custom_component/component.py:113
   ├── adds typed `inputs: list[InputTypes]` and `outputs: list[Output]`
   ├── adds the `_run` / `build_results` / `_build_results` execution path
   ├── adds `__getattr__` magic so `self.<input_name>` returns the value
   └── this is what user components subclass
```

You almost always subclass **`Component`**. `CustomComponent` exists for
historical reasons (the older "code component" feature where users
authored components as code in the UI). `BaseComponent` you'll likely
never touch.

## What a component looks like

The shortest real component in the codebase
(`src/lfx/src/lfx/components/processing/combine_text.py`):

```python
from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class CombineTextComponent(Component):
    display_name = "Combine Text"
    description = "Concatenate two text sources into a single text chunk..."
    icon = "merge"
    name = "CombineText"            # stable identifier — never rename
    legacy: bool = True              # marks as deprecated in UI
    replacement = ["processing.DataOperations"]

    inputs = [
        MessageTextInput(name="text1", display_name="First Text", info="..."),
        MessageTextInput(name="text2", display_name="Second Text", info="..."),
        MessageTextInput(name="delimiter", display_name="Delimiter", value=" "),
    ]

    outputs = [
        Output(display_name="Combined Text", name="combined_text", method="combine_texts"),
    ]

    def combine_texts(self) -> Message:
        combined = self.delimiter.join([self.text1, self.text2])
        self.status = combined
        return Message(text=combined)
```

Every concept worth understanding in this module is visible here. The
rest of this doc unpacks each piece.

### Class attributes

| Attribute | Required | Notes |
|---|---|---|
| `display_name` | yes (effectively) | What the user sees in the canvas |
| `description` | recommended | Tooltip text |
| `icon` | recommended | Lucide icon name OR custom icon registered in frontend |
| `name` | **stable identifier** | Used to match saved flows back to this class. **Renaming is a breaking change.** See `AGENTS.md`. |
| `legacy` | optional | If `True`, UI marks it deprecated |
| `replacement` | optional | List of `category.ComponentName` strings the UI suggests |
| `priority` | optional | Lower = appears earlier in category list (`CustomComponent.priority`, `custom_component.py:72`) |
| `inputs` | usually yes | List of `*Input` instances — see below |
| `outputs` | usually yes | List of `Output` instances |

`set_class_code()` (`component.py:429`) auto-captures the source code of
your class via `inspect.getsource(module)` so the frontend can show / edit
the source. You don't have to do anything for this.

## Inputs — two parallel hierarchies

This is where the codebase gets confusing the first time you read it.
There are **two different "input" classes**:

### 1. The Pydantic `Input` (frontend-facing)

`src/lfx/src/lfx/template/field/base.py:34`

A general-purpose Pydantic model that describes a form field as the
frontend wants it: `field_type`, `display_name`, `placeholder`, `value`,
`required`, `is_list`, `password`, `options`, `dynamic`,
`real_time_refresh`, `range_spec`, etc.

`Input.to_dict()` returns the JSON the canvas renders.

### 2. The mixin-based `*Input` classes (Python-facing)

`src/lfx/src/lfx/inputs/input_mixin.py` + `src/lfx/src/lfx/inputs/inputs.py`

These are what you actually use in `inputs = [...]`. Each is built from a
chain of mixins:

```text
BaseInputMixin            input_mixin.py:57   — name, value, required, show, advanced...
+ ListableInputMixin                          — is_list flag
+ DropDownMixin                               — options list
+ MultilineMixin                              — opens text editor
+ FileMixin                                   — file upload
+ RangeMixin / SliderMixin                    — numeric ranges
+ TableMixin / SortableListMixin              — structured rows
+ ToolModeMixin                               — exposes input as agent tool
+ MetadataTraceMixin / InputTraceMixin        — telemetry hooks
+ DatabaseLoadMixin                           — load_from_db
```

Concrete classes compose these. `inputs.py:38` defines `TableInput` from
`(BaseInputMixin, MetadataTraceMixin, TableMixin, ListableInputMixin,
ToolModeMixin)`. `inputs.py:106` defines `JSONInput` (aliased to
`DataInput` for back-compat).

### Why two hierarchies?

The `Input` Pydantic model in `template/field/base.py` is what the
**frontend understands** — when the backend exports a flow's structure
over the API, every input is serialized through that schema.

The mixin-based `*Input` classes give Python authors a **typed,
constraint-bearing** way to declare inputs. When the component is
serialized to a frontend node (next section), the mixin-based input is
flattened down to the Pydantic `Input` shape.

You only ever construct mixin-based inputs in your `inputs = [...]`. You
rarely instantiate the bare `Input` directly — except in
`to_frontend_node` itself, which adds a synthetic `code` field
(`component.py:1052`).

### The `FieldTypes` enum

`input_mixin.py:18` lists every field type: `str`, `int`, `float`,
`bool`, `dict`, `NestedDict`, `code`, `prompt`, `file`, `table`, `slider`,
`tab`, `query`, `tools`, `mcp`, `model`, `auth`, `connect`,
`sortableList`, `link`, `other`. Each `*Input` class hard-codes its
`field_type`.

`SENSITIVE_FIELD_TYPES` (`input_mixin.py:47`) — password, auth, file,
connection, mcp — are auto-excluded from telemetry.

## Outputs

`src/lfx/src/lfx/template/field/base.py:181`

```python
class Output(BaseModel):
    name: str
    display_name: str | None
    method: str | None              # method on the component to call
    types: list[str]                # populated from method's return type hint
    value: Any | UNDEFINED
    cache: bool = True              # cache result during a single run
    required_inputs: list[str] | None
    allows_loop: bool = False
    group_outputs: bool = False
    options: OutputOptions | None   # e.g. data filter
    tool_mode: bool = True
```

`method` is critical: it must name a method on your component class. The
graph engine calls `getattr(component, output.method)()` to produce the
output value (`component.py:1273`).

The `types` field is auto-derived from the method's return type
annotation by `_get_method_return_type` (`component.py:1021` →
`format_type` from `lfx.helpers.custom`). That's why `def combine_texts(self) -> Message:`
makes the output show `Message` as its type in the UI handle.

## The `__init__` lifecycle

`component.py:119` (read in this order, it's important):

1. **Overlap check** — input and output names must be disjoint
   (`_there_is_overlap_in_inputs_and_outputs`, line 277). Raises if not.
2. Initialize private dicts: `_inputs`, `_outputs_map`, `_results`,
   `_attributes`, `_edges`, `_components`, `_logs`, `_output_logs`,
   `_metadata`, `_ctx`.
3. **Split kwargs into inputs vs config**:
   - keys starting with `_` → config
   - keys matching `CONFIG_ATTRIBUTES` (`_display_name`, `_description`,
     `_icon`, `_name`, `_metadata`) → config (with `_` stripped)
   - everything else → inputs
4. `set_attributes(self._parameters)` — overridable hook (default no-op).
5. Generate `_id` if missing: `f"{ClassName}-{nanoid(5)}"`.
6. Call `super().__init__(**config)` (CustomComponent → BaseComponent).
7. `reset_all_output_values()` — every output's `.value` reset to
   `UNDEFINED`.
8. `map_inputs(self.inputs)` — deep-copy class-level input declarations
   into instance-level `_inputs[name]`.
9. `map_outputs()` — same for outputs, but with a twist: if a `_vertex`
   was already attached, the vertex's persisted output overrides take
   precedence over the class declarations (`component.py:550`).
10. `_set_output_types(...)` — fill in each output's `types` from its
    method's return annotation.
11. `set_class_code()` — capture source.

The deep-copy in steps 8–9 is what stops one vertex from clobbering
another vertex's input values when both run the same Component class.

## Reading inputs — the `__getattr__` trick

`component.py:948`:

```python
def __getattr__(self, name: str) -> Any:
    if name in self._attributes:           # explicitly set attribute
        return self._attributes[name]
    if name in self._inputs:               # input value
        return self._inputs[name].value
    if name in self._outputs_map:          # output object
        return self._outputs_map[name]
    ...
```

That's why your component method can write `self.delimiter` to get the
value of the input named `delimiter`. There is no boilerplate to "extract
inputs" — Python's attribute lookup falls through to `_inputs[name].value`.

It also means: **if you assign to `self.delimiter` directly in
`__init__`, you shadow the input** (because `__getattr__` is only called
when normal lookup fails). This is occasionally a footgun.

## The execution path

When the graph engine wants a vertex's output, it calls
`Component.run()`:

```text
Component.run()                       component.py:469
  → _run()                            component.py:936
       resolve callable inputs (await coroutines, run sync in to_thread)
       set_attributes({})
       → build_results()              component.py:1163
            chooses _build_with_tracing or _build_without_tracing
            → _build_results()        component.py:1192
                 _pre_run_setup_if_needed()
                 _handle_tool_mode()
                 for output in _get_outputs_to_process():
                     result = await _get_output_result(output)
                     results[output.name] = result
                     artifacts[output.name] = _build_artifact(result)
                     _log_output(output)
                 _finalize_results(results, artifacts)
                 return (results, artifacts)
```

A few details worth knowing:

- **Output filtering** (`_should_process_output`, `component.py:1218`):
  if the vertex has outgoing edges, only outputs whose names match an
  edge source are computed. Outputs with no consumers are skipped.
- **Output caching** (`component.py:1266`): if `output.cache=True` and
  the output already has a non-`UNDEFINED` value, return that without
  re-invoking the method.
- **Sync vs async methods** (`component.py:1273-1275`): if your output
  method is `async def`, it's awaited directly; if it's `def`, it's run
  in a worker thread via `asyncio.to_thread`. **Don't** put blocking I/O
  in an `async def` method without `await`-ing it.
- **Errors are routed through `send_error`** (`component.py:1184`) so
  the SSE event stream tells the UI what failed.

## Frontend serialization — `to_frontend_node`

`component.py:1035`. Path that produces the JSON the React canvas
renders:

```text
to_frontend_node()
  field_config = get_template_config(self)        # display_name, description, icon, ...
  frontend_node = ComponentFrontendNode.from_inputs(**field_config)
  _map_parameters_on_frontend_node(frontend_node) # current input values into template
  frontend_node_dict = frontend_node.to_dict(keep_name=False)
  frontend_node_dict = _update_template(frontend_node_dict)  # subclass hook
  _map_parameters_on_template(frontend_node_dict["template"])
  frontend_node = ComponentFrontendNode.from_dict(frontend_node_dict)
  add a synthetic "code" field with self._code
  return frontend_node
```

Two things worth flagging:

1. **`_update_template(frontend_node)`** is a per-subclass override
   point. If a component needs to dynamically tweak its template (add /
   hide / re-order fields based on other inputs), this is where it
   happens. Most components don't override it.
2. **The `code` field is always added** as `dynamic=True, advanced=True`
   so the UI can show the source code editor on the component panel.

`ComponentFrontendNode` lives at `src/lfx/src/lfx/template/frontend_node/`
— that's the schema the API surfaces to the frontend.

## `set_attributes` — the override point

`component.py:1105`. The default for `Component` actually does meaningful
work: it iterates `_parameters` and writes each into either `_inputs` or
`_attributes` depending on whether it matches a declared input. Most user
components do not override this.

If you need eager input processing (e.g. resolving a connection ID into a
client object once at construction time), override `set_attributes` and
do it there. **Don't** do that work in `__init__` — you'll fight the
order-of-operations.

## `_pre_run_setup` — the other override point

`component.py:349` (default no-op). Called once per `_build_results` run,
before output methods execute. Use this if you have setup that depends on
all inputs being resolved (e.g. callable inputs awaited) but should
happen only once even if multiple outputs are computed.

Example: opening a database connection once and using it for every
output method. Putting that in `__init__` is too early; putting it in
each output method runs it N times.

## `PlaceholderGraph` — running components without a graph

`component.py:76`. Five-tuple NamedTuple: `(flow_id, user_id, session_id,
context, flow_name)`. When code reads `self.graph` and no vertex is
attached, `__getattr__` returns a `PlaceholderGraph` instead of raising
(`component.py:960`).

This is what makes components testable in isolation — you can construct
a `Component(...)`, call `await c.run()`, and not need a real graph.
Tests in `src/backend/tests/unit/components/` rely on this.

## What's safe to touch (and what isn't)

### Safe — adding a component

1. New file under `src/lfx/src/lfx/components/<category>/<my_component>.py`.
   (Or `src/backend/base/langflow/components/...`, but the canonical
   location is lfx.)
2. Subclass `Component`. Set `display_name`, `description`, `icon`,
   `name`, `inputs`, `outputs`. Implement the method named in each
   `Output.method`.
3. Add an alphabetically-ordered entry to the category's `__init__.py`.
4. Optionally add a frontend icon (Module 7) if you reference a custom
   one.
5. Add a test under `src/backend/tests/unit/components/` using
   `ComponentTestBaseWithoutClient` if pure logic, else `WithClient`.

If you stay inside this lane, **you cannot regress other components**.

### Risky — touching shared types

| File | What breaks if you change it |
|---|---|
| `src/lfx/src/lfx/custom/custom_component/component.py` | Every component, every flow. |
| `src/lfx/src/lfx/custom/custom_component/custom_component.py` | Same. |
| `src/lfx/src/lfx/custom/custom_component/base_component.py` | Code-parsing path; affects "code component" feature. |
| `src/lfx/src/lfx/template/field/base.py` (`Input`, `Output`) | Frontend serialization for everything. Schema migration territory. |
| `src/lfx/src/lfx/inputs/input_mixin.py` | Every typed input. |
| `src/lfx/src/lfx/inputs/inputs.py` | Adding a new mixin-based input class here is fine; **modifying** existing ones touches every component using them. |
| `src/lfx/src/lfx/field_typing/` | Affects how Python types map to UI handle types. |

### Footgun — never rename

- A component class's `name` attribute (and to a lesser extent the class
  name itself) — saved flows reference it.
- An input's `name` — saved flows reference parameter names.
- An output's `name` — saved edges reference target/source names.

If you must rename, you're now writing a migration, not a feature. The
project has alembic for DB schema; flow-content migrations are ad-hoc.

## What we haven't covered

- **Tool mode** (`_handle_tool_mode`, `_append_tool_to_outputs_map`):
  components can expose themselves as agent tools. The `tool_mode` flag
  on `Output` and `ToolModeMixin` on inputs drive this. Covered in the
  agentic chapter (Module 4 sidebar, eventually).
- **Streaming outputs** (`StreamingError`, `Iterator`, `AsyncIterator`
  return types): output methods can return iterators that the API surface
  streams as SSE. See `_stream_handling` paths around
  `component.py:1280`+ when we cover Module 5.
- **Tracing** (`_build_with_tracing`, `_build_without_tracing`): the
  tracing service wraps each output method invocation in a span. Covered
  in Module 2.

## Reading guide

If you read just one file end-to-end, make it
`src/lfx/src/lfx/custom/custom_component/component.py`. It's 2015 lines
but well-organized: helpers up top, lifecycle in the middle, execution
near the end.

After that, skim `src/lfx/src/lfx/inputs/input_mixin.py` and pick one
input class in `inputs.py` (e.g. `MessageTextInput` around line 350+) to
see how mixins compose.

Then read one real component end-to-end —
`src/lfx/src/lfx/components/processing/combine_text.py` is the smallest;
`src/lfx/src/lfx/components/input_output/chat_output.py` is a more
realistic one with streaming and message handling.
