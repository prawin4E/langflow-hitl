# Connection rules — what can connect to what

A focused reference on the **type compatibility system on edges**.
Use this when you're designing a new component or debugging "why
won't this edge connect?"

## The one-line rule

> An edge from output `A` to input `B` is **valid iff
> `set(A.types) ∩ set(B.input_types) ≠ ∅`**, after applying
> `TYPE_MIGRATIONS` aliases.

That's it. Everything below is mechanics, exceptions, and the type
catalog.

## Where the types come from

### `output.types` — auto-derived from the Python return annotation

```python
class MyComp(Component):
    outputs = [Output(name="result", method="process")]

    def process(self) -> Message:        # ← this annotation
        return Message(text="hi")
```

`Component._get_method_return_type` (`component.py:1021`) reads the
annotation via `get_type_hints`, runs it through
`format_type` (`lfx.helpers.custom`) which returns a list of
strings. `_set_output_types` (called in `__init__`) writes those
strings onto `output.types`.

So `-> Message` gives `types = ["Message"]`.
`-> list[Data]` gives `types = ["Data"]`.
`-> Message | Data` gives `types = ["Message", "Data"]`.

**Rule**: **always annotate output methods**. No annotation = empty
`types` list = nothing can connect to this output.

### `input.input_types` — declared on the input class

```python
class MessageInput(StrInput, InputTraceMixin):
    input_types: list[str] = ["Message"]
```

It's a class-level constant on each `*Input` type. The few inputs
that take a runtime override (mainly `HandleInput`) leave it as
`Field(default_factory=list)` and you set it per-instance.

## Handle vs no-handle inputs

This is the most-confusing part for new component authors:

> **An input only draws a handle on the canvas if `input_types` is a
> non-empty list (or the special "loop" / `HandleInput` case).
> If `input_types` is `None` or `[]`, the field is scalar-only —
> users type a value, no edge can connect to it.**

`BaseInputMixin.input_types` defaults to `None`. Each subclass either
leaves it (scalar only) or overrides it.

### Scalar-only inputs (no handle)

These are pure form fields. Users enter values; you cannot connect
anything to them at the canvas level.

| Input class | `field_type` | UI widget |
|---|---|---|
| `StrInput` | `TEXT` | text field |
| `IntInput` | `INTEGER` | number field |
| `FloatInput` | `FLOAT` | number field |
| `BoolInput` | `BOOLEAN` | toggle |
| `DropdownInput` | `OTHER` | select dropdown |
| `MultiselectInput` | `OTHER` | multi-select |
| `SecretStrInput` | `PASSWORD` | masked field |
| `FileInput` | `FILE` | file upload |
| `SliderInput` | `SLIDER` | slider |
| `TabInput` | `TAB` | tab picker |
| `LinkInput` | `LINK` | URL field |
| `McpInput` | `MCP` | MCP picker |
| `AuthInput` | `AUTH` | auth widget |
| `ConnectionInput` | `CONNECTION` | connection picker |
| `SortableListInput` | `SORTABLE_LIST` | sortable list |
| `CodeInput` | `CODE` | code editor |
| `PromptInput` | `PROMPT` | prompt editor |
| `MultilineInput` | `TEXT` (multiline) | textarea |
| `MultilineSecretInput` | `PASSWORD` (multiline) | masked textarea |
| `DictInput` | `DICT` | key-value editor |
| `NestedDictInput` | `NESTED_DICT` | nested editor |
| `TableInput` | `TABLE` | table editor (yes — see note) |

> **Note on `TableInput`**: it's listed as scalar-only because the
> primary UI is the table editor, but it *also* sets
> `input_types = ["DataFrame", "Table"]`, so it accepts a connection.
> See "hybrid inputs" below.

### Handle-bearing (connectable) inputs

These draw a handle. Connections must satisfy
`types_compatible(output.types, input.input_types)`.

| Input class | Default `input_types` | What an output must produce to connect |
|---|---|---|
| `MessageInput` | `["Message"]` | A `Message` (or convertible — see runtime conversion below) |
| `MessageTextInput` | `["Message"]` | Same — but also editable as text in the UI |
| `JSONInput` (alias `DataInput`) | `["Data", "JSON"]` | A `Data` or `JSON` |
| `DataFrameInput` | `["DataFrame", "Table"]` | A `DataFrame` or `Table` |
| `TableInput` | `["DataFrame", "Table"]` | Same (hybrid — also literal-editable) |
| `ToolsInput` | `[]` (special — see "tool mode") | Any output marked `tool_mode=True` |
| `HandleInput` | `[]` by default; you set it | Whatever you put in `input_types` |
| `ModelInput` (`model_type="language"`) | `["LanguageModel"]` | A model output |
| `ModelInput` (`model_type="embedding"`) | `["Embeddings"]` | An embeddings output |
| `QueryInput` | `["Message"]` (via `MessageTextInput`) | A `Message` |
| `DefaultPromptField` | (special — see Prompt component) | Used by Prompt |

### Hybrid inputs — connection OR literal

A handful of inputs can be either filled with a literal value **or**
connected to an upstream output:

- **`MessageTextInput`** — type a string (it's wrapped to `Message`)
  OR connect a `Message` source.
- **`MessageInput`** — same shape.
- **`TableInput`** — type/edit table rows OR connect a `DataFrame`/`Table`.
- **`PromptInput`** — paste a prompt OR (rarely) connect.
- **`HandleInput`** with non-empty `input_types` — fully configurable.

When connected, the literal value is replaced by the upstream
result. When disconnected, the literal is used.

## The type catalog

These are the type-name strings that show up in `output.types` and
`input_types`. Source: `lfx/field_typing/constants.py` and
`lfx/schema/`.

### Langflow-native types

| Type name | Python class | Used for |
|---|---|---|
| `Text` | `str` (via `lfx.field_typing.Text`) | Plain string |
| `Message` | `lfx.schema.message.Message` | A chat message (text + sender + metadata) |
| `Data` | `lfx.schema.data.Data` | Generic record (dict-like with `.text` and `.data`) |
| `DataFrame` | `lfx.schema.dataframe.DataFrame` | Tabular data (pandas DataFrame subclass) |
| `JSON` | alias for `Data` | Same Python class — naming alias |
| `Table` | alias for `DataFrame` | Same Python class — naming alias |
| `Tool` | `langchain_core.tools.BaseTool` | A langchain Tool |
| `Object` | anything | Escape hatch for "any value" |

### Langchain types (passed through)

| Type name | Class | Used by |
|---|---|---|
| `LanguageModel` | `BaseLanguageModel \| BaseLLM \| BaseChatModel` | Chat/LLM components, agents |
| `Embeddings` | `Embeddings` | Vector store components |
| `Memory` | `BaseChatMessageHistory` | Memory components |
| `Retriever` | `BaseRetriever` | RAG/retriever components |
| `VectorStore` | `VectorStore` | Vector store components |
| `Document` | `Document` | Document loaders |
| `BasePromptTemplate` / `PromptTemplate` / `ChatPromptTemplate` | langchain prompt templates | Prompt components |
| `BaseOutputParser` | `BaseOutputParser` | Parser components |
| `BaseDocumentCompressor` | `BaseDocumentCompressor` | Re-ranker components |
| `BaseLoader` | `BaseLoader` | Document loaders |
| `TextSplitter` | `TextSplitter` | Splitter components |
| `Chain` | `Chain` | Legacy langchain chains |
| `AgentExecutor` | `AgentExecutor` | Agent components |
| `Code` | `str` (just code text) | Code strings |
| `Callable` | `Callable` | Callable values |
| `NestedDict` | `dict` | Nested dict shape |

## `TYPE_MIGRATIONS` — aliasing

`graph/edge/base.py:14`:

```python
TYPE_MIGRATIONS = {
    "Data": "JSON",
    "DataFrame": "Table",
}
```

`types_compatible(output_types, input_types)` (line 20):

```python
for output_type in output_types:
    migrated_output = TYPE_MIGRATIONS.get(output_type, output_type)
    for input_type in input_types:
        migrated_input = TYPE_MIGRATIONS.get(input_type, input_type)
        if input_type in {output_type, migrated_output} or migrated_input in {output_type, migrated_output}:
            return True
return False
```

Practical effect:

- An output typed `"Data"` connects to an input expecting `"JSON"`.
- An output typed `"DataFrame"` connects to an input expecting `"Table"`.
- And vice-versa.

This is purely a **rename-without-breaking-old-flows** mechanism. If
you add a new langflow type and later rename it, add an entry here.

## The validation function — `Edge.validate_handles`

`graph/edge/base.py:108`. Runs at edge construction time inside
`Edge.__init__` (line 87). Two paths:

### Modern (`_validate_handles`, line 114)

```text
if target.input_types is None:
    # legacy flow — fall back to target.type (the field_type)
    valid = types_compatible(source.output_types, [target.type])

elif target.type is None:
    # loop edge — only requires source.output_types non-empty
    # AND (target.input_types empty OR types_compatible)
    valid = bool(source.output_types) and (
        not target.input_types
        or types_compatible(source.output_types, target.input_types)
    )

else:
    # normal: try input_types first, fall back to type
    valid = types_compatible(source.output_types, target.input_types) \
            or types_compatible(source.output_types, [target.type])
```

### Legacy (`_legacy_validate_handles`, line 146)

For older flow JSON where the source handle has `base_classes`
instead of `output_types`. Same logic, different field name.

If `valid_handles` is `False` after running, the constructor **raises
`ValueError`** with the message:

```
Edge between {source.display_name} and {target.display_name} has invalid handles
```

This is what you see when an "illegal" edge gets through the UI's
client-side check (which uses the same logic in JS) — at runtime the
backend rejects the flow before even building it.

## Runtime type coercion (a separate layer)

The edge check is at **graph construction**. Once the edge is valid,
the actual value flowing through goes through **input-side
validators** at run time:

- `MessageInput._validate_value` (`inputs.py:310`):
  - dict → `Message(**v)`
  - `Message` instance → kept (or re-converted across module boundaries)
  - `str` / iterator → `Message(text=v)`
  - anything else → raises ValueError.

- `MessageTextInput._validate_value`: warns if value type isn't in
  `input_types` but doesn't raise — soft validation.

- `TableInput.validate_value` (`inputs.py:43`):
  - dict / `Data` → wrapped in `[v]`
  - `DataFrame` → `.to_dict(orient="records")`
  - list → must be list of dict / `Data`, else raises.

- `JSONInput` (`HandleInput` lineage): no validator beyond
  Pydantic.

So the rule is:

> The edge check guarantees **structural compatibility**. The runtime
> validator handles **value coercion** — converting compatible-but-
> different shapes (dict ↔ Message, DataFrame ↔ list-of-dict) into the
> input's expected Python type.

## Special cases

### Tool mode — `ToolsInput` accepts almost anything

`ToolsInput` (`inputs.py:91`):

```python
class ToolsInput(BaseInputMixin, ListableInputMixin, MetadataTraceMixin, ToolModeMixin):
    field_type: SerializableFieldTypes = FieldTypes.TOOLS
    value: list[dict] = Field(default_factory=list)
    is_list: bool = True
    real_time_refresh: bool = True
```

The `tool_mode=True` flag on an `Output` (default — see
`template/field/base.py:220`) AND `ToolModeMixin` on inputs together
mean: **any component with at least one `tool_mode=True` output can
be connected to a `ToolsInput`**, regardless of declared types. The
graph engine wraps it in a `StructuredTool` automatically
(`Component._handle_tool_mode` / `_append_tool_to_outputs_map`,
`component.py:1212`).

This is how arbitrary components get used as agent tools. The
"connection" doesn't follow the type rules — it's a meta-connection.

### Loop handles — `allows_loop=True`

An `Output` with `allows_loop=True` can be the source of an edge that
forms a cycle. The target handle of a loop edge has `type=None`
(special-cased in `_validate_handles` line 120). At runtime the
`RunnableVerticesManager` (Module 4) treats cycle vertices specially.

You'll see this on `Loop` components and explicit iteration patterns.

### `is_list=True` — multi-input handles

If an input has `is_list=True`, a single handle can accept **multiple
incoming edges**. The values are collected into a list. UI draws a
visually different handle (multi-port). Used by:

- `TableInput` (always multi).
- `ToolsInput` (always multi).
- `HandleInput` instances explicitly set to `is_list=True`.
- Any input where a component author needs to gather N upstream
  outputs.

### `HandleInput` with empty `input_types`

`HandleInput(input_types=[])` means "I have a handle, but I accept
anything." The validation falls through to a permissive branch
(`_validate_handles` line 127 — for loop edges, but the empty-list
case lands in the same path). Used sparingly; a typed handle is
almost always better.

### Group nodes

When `source_handle.dataType == "GroupNode"` (a saved sub-flow),
`SourceHandle.validate_name` (`graph/edge/schema.py:109`) strips a
prefix off the name. This is purely a name-resolution detail; the
type compatibility rules are identical.

## What's illegal — the explicit list

| Situation | What happens | Where |
|---|---|---|
| Output `types` is empty AND target requires types | Edge rejected as invalid handles | `validate_handles` → ValueError |
| Output `types` and input `input_types` have no overlap (post-migration) | Edge rejected as invalid handles | `validate_handles` → ValueError |
| Connection to a scalar-only input (`input_types=None`) | UI doesn't draw a handle; backend has no `input_types` to match against, falls back to `target.type` (the FieldTypes enum value), almost never matches | Edge rejected |
| Self-edge without `allows_loop=True` on the source output | Graph build flags as cycle but no cycle handler | Cycle detection raises or vertex never runs |
| Connecting a component on the blocked-component list | `validate_flow_for_current_settings` raises before edge construction | API layer / `Graph.from_payload` |
| Connection survives validation but value is wrong shape at runtime | Input-side validator raises (e.g. `MessageInput` with bad dict) | Component init / `set_input_value` |

## What's safe — the explicit list

| Situation | Why it's fine |
|---|---|
| `Data` output → `JSON` input | TYPE_MIGRATIONS aliases them. |
| `DataFrame` output → `Table` input | Same. |
| `Message` output → `MessageTextInput` | Direct match `["Message"]`. |
| `str` output → `MessageTextInput` | At runtime `_validate_value` wraps str → `Message(text=str)`. |
| Multiple outputs into a `is_list=True` input | List collection is the design. |
| Any `tool_mode=True` output → `ToolsInput` | Tool mode bypass. |
| `BaseChatModel` output → `LanguageModel` input | `LanguageModel` is a TypeVar over `(BaseLanguageModel, BaseLLM, BaseChatModel)`. The langchain inheritance does the work. |

## Designing your component for predictable connections

Five rules:

1. **Always annotate output methods** with the exact type:
   `-> Message`, `-> Data`, `-> list[Data]`, `-> LanguageModel`.
   Don't use `-> Any` — it produces an unhelpful `["Any"]`
   that connects to almost nothing.

2. **Pick the most specific input type that fits**. If your input
   takes text, use `MessageTextInput`, not `StrInput` — users can
   either type or connect, and downstream `Message`-aware components
   work transparently.

3. **Use `HandleInput` for novel types** rather than inventing new
   strings. If you need to accept a new external type, define it in
   `field_typing/constants.py` first and document it.

4. **Don't repurpose existing type names**. If your component's
   "Data" means something different from `lfx.schema.Data`, you'll
   confuse every other component author and get spurious connections.

5. **Output `tool_mode=True` only if the component truly works as a
   tool** (i.e. its outputs are LLM-friendly text/JSON, not opaque
   Python objects). Otherwise the agent will try to wrap it and
   fail at run time.

## Reading guide

1. `src/lfx/src/lfx/graph/edge/base.py:20` — `types_compatible` and
   `TYPE_MIGRATIONS`. 30 lines.
2. `src/lfx/src/lfx/inputs/inputs.py` — scan top-to-bottom; each
   `class XInput` you see, note its `input_types`.
3. `src/lfx/src/lfx/field_typing/constants.py` — the type catalog.
4. `src/lfx/src/lfx/template/field/base.py:181` (`Output`) and `:34`
   (`Input`) — the Pydantic-side schema both ends speak.

After this, you should be able to look at any component and predict
which other components it can plug into without running the app.
