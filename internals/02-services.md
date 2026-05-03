# Module 2 — Service layer & DI

This is the spine. Every backend feature — auth, database, cache, file
storage, telemetry, tracing, chat history, vector caches, job queues — is
implemented as a **Service** registered with a singleton **ServiceManager**.
Once you grok this, the rest of the backend reads in straight lines.

## TL;DR

- One global `ServiceManager`. Lazy. Thread-safe. Holds `dict[ServiceType,
  Service]`.
- Services are **not** instantiated at startup — only on first `get()`
  call. Dependencies recurse.
- Registration has **two parallel systems**: factory-based (older) and
  class-based with `@register_service` decorator (newer pluggable).
- Discovery sources, in precedence order: **config files > decorators >
  entry points > built-in factory auto-discovery**.
- Component code reaches services via **`from lfx.services.deps import
  get_*_service`** functions. Never instantiate services directly.
- DB sessions: always use `async with session_scope():` — never
  `Depends(get_session)` (it's deprecated and raises).

## File map (the split between lfx and langflow-base)

Unlike Modules 3 and 4, **services are not pure shims**. lfx provides the
core registry + a minimal/standalone subset; langflow-base extends it
with services the full app needs.

| Concern | lfx (`src/lfx/src/lfx/services/`) | langflow-base (`src/backend/base/langflow/services/`) |
|---|---|---|
| `Service` ABC | `base.py` (28 lines, abstract `name`/`teardown`) | `base.py` (28 lines, slightly different interface, adds `get_schema()`) |
| `ServiceFactory` ABC | `factory.py` (19 lines, minimal) | `factory.py` (103 lines, auto-dependency-inference from type hints) |
| `ServiceManager` | `manager.py` (474 lines) — **the real one** | `manager.py` (26 lines) — re-exports |
| `ServiceType` enum | `schema.py` (17 entries) | `schema.py` (18 entries — superset) |
| `deps.py` | `deps.py` (270 lines) | `deps.py` (271 lines, uses lfx as backend) |
| `@register_service` | `registry.py` | — |
| Plugin discovery | `manager.discover_plugins()` | — |
| Adapters | `adapters/` (deployment adapter registry) | `adapters/` |

**lfx-only services**: auth (minimal), cache, settings, storage, tracing,
chat, variable, transaction, telemetry, mcp_composer, shared_component_cache.

**langflow-only services**: `flow`, `flow_events`, `job_queue`, `jobs`,
`session`, `state`, `store`, `task`, plus the full `auth`, `database`,
`telemetry`, `tracing` implementations that override the lfx defaults.

The split is essentially: **lfx = "I just want to run a flow"**;
**langflow-base = "I want the full server with users, persistence, store,
job queues."**

## The `Service` base class

Two slightly-different ABCs that you'll encounter:

```python
# src/lfx/src/lfx/services/base.py
class Service(ABC):
    def __init__(self): self._ready = False
    @property @abstractmethod
    def name(self) -> str: ...
    def set_ready(self) -> None: self._ready = True
    @property
    def ready(self) -> bool: return self._ready
    @abstractmethod
    async def teardown(self) -> None: ...
```

```python
# src/backend/base/langflow/services/base.py
class Service(ABC):
    name: str
    ready: bool = False
    def get_schema(self): ...           # introspect public methods
    async def teardown(self) -> None: return
    def set_ready(self) -> None: self.ready = True
```

These coexist for backwards-compat reasons (the langflow-base one
predates the lfx split). New services should subclass the **lfx** one.
Both share the contract `(name: str, ready: bool, teardown)` so they
function interchangeably with the manager.

## The `ServiceManager` — the central registry

`src/lfx/src/lfx/services/manager.py:43`. Singleton accessed via
`get_service_manager()` (line 460) which is lazy and double-checked-locked.

State it owns:

| Attribute | Purpose |
|---|---|
| `services: dict[str, Service]` | The cache of created service instances. |
| `factories: dict[str, ServiceFactory]` | Old-style registration. |
| `service_classes: dict[ServiceType, type[Service]]` | New-style direct class registration. |
| `_lock: threading.RLock` | Plugin-discovery atomicity. |
| `keyed_lock: KeyedMemoryLockManager` | Per-service-name lock for concurrent `get()`. |
| `factory_registered: bool` | Has `register_factories(...)` been called? |
| `_plugins_discovered: bool` | Has plugin auto-discovery run? |

### The three things a manager does

1. **Register** — accept service classes / factories from various
   sources.
2. **Resolve** — given a `ServiceType`, return the singleton instance,
   creating it (and its dependencies) on demand.
3. **Tear down** — at shutdown, call each service's `teardown()` (sync
   or async), then drop the registry.

## How services get registered (4 paths in)

### 1. The decorator (`@register_service`) — newest, preferred

`src/lfx/src/lfx/services/registry.py`:

```python
from lfx.services.registry import register_service
from lfx.services.schema import ServiceType
from lfx.services.base import Service

@register_service(ServiceType.MY_SERVICE)
class MyService(Service):
    name = "my_service"
    def __init__(self, settings_service: SettingsService): ...
    async def teardown(self) -> None: ...
```

Registration happens **at import time** — the decorator calls
`service_manager.register_service_class(...)` immediately. Whether the
class is actually used depends on whether anything imports the module.

### 2. Entry points

Distribute services from a separate Python package by declaring an entry
point in your `pyproject.toml`:

```toml
[project.entry-points."lfx.services"]
my_service = "my_pkg.my_module:MyService"
```

`ServiceManager._discover_from_entry_points` (`manager.py:380`) walks
`entry_points(group="lfx.services")`, validates the entry-point name
against `ServiceType`, and registers with `override=False` (so a
decorator-registered service wins).

### 3. Config files (`lfx.toml` / `pyproject.toml`)

`manager.py:405`. Looks in:

- `lfx.toml` under `[services]`
- `pyproject.toml` under `[tool.lfx.services]`

```toml
[services]
database_service = "my_pkg.db.service:CustomDatabaseService"
```

Registered with `override=True`. **Highest precedence** — beats the
decorator and entry points.

### 4. Factory auto-discovery (the original path)

`ServiceManager.get_factories()` (`manager.py:310`) walks
`lfx.services.{name}.factory` for every name derived from `ServiceType`,
imports each module, and instantiates any `ServiceFactory` subclass it
finds.

Most of langflow's first-party services use this path — there's a
`langflow/services/<name>/factory.py` for each.

### Effective precedence

> **config files > decorators > entry points > built-in factory**

Settings service is special-cased and **cannot** be overridden via any
plugin path (line 98). It's always built by `SettingsServiceFactory`.

## How services get created — `get(service_type)`

`ServiceManager.get(service_type, default)` (`manager.py:121`):

```text
get(SERVICE_TYPE)
  with keyed_lock(SERVICE_TYPE):                # per-service serialization
    if SERVICE_TYPE not in self.services:
      _create_service(SERVICE_TYPE)
    return self.services[SERVICE_TYPE]
```

Inside `_create_service` (`manager.py:128`):

```text
_create_service(SERVICE_TYPE)
  if SERVICE_TYPE is SETTINGS:                  # special path
    _create_service_from_factory(...)
    return
  if not _plugins_discovered:
    discover_plugins(config_dir)                # one-shot, lazy
  if SERVICE_TYPE in service_classes:           # new system
    _create_service_from_class(SERVICE_TYPE)
  else:
    _create_service_from_factory(SERVICE_TYPE)  # old system
```

### Dependency resolution

The manager auto-resolves dependencies by introspection.

**For class-based services** (`_create_service_from_class`, `manager.py:156`):

```python
class MyService(Service):
    def __init__(self, settings_service: SettingsService, db_service: DatabaseService): ...
```

The manager inspects `__init__`'s signature, and for each parameter:

1. Try to resolve a `ServiceType` from the **type annotation** (e.g.
   `SettingsService` → `SETTINGS_SERVICE`).
2. Fall back to the **parameter name** (`db_service` → `DATABASE_SERVICE`
   via `ServiceType("db_service")`).
3. Recursively `_create_service` for any unresolved dependency.
4. Detect circular dependencies (`if dependency_type == service_name`)
   and raise.

Then `service_class(**dependencies)` instantiates it.

**For factory-based services** (`_create_service_from_factory`,
`manager.py:240`):

```python
class DatabaseServiceFactory(ServiceFactory):
    def __init__(self) -> None: super().__init__(DatabaseService)
    def create(self, settings_service: SettingsService): ...
```

`ServiceFactory.__init__` (langflow-base, `factory.py:21`) calls
`infer_service_types(self, ...)` to read type hints on `create()` and
populate `self.dependencies: list[ServiceType]`. The manager builds each
dependency first, then calls `factory.create(**deps)` and
`service.set_ready()`.

The langflow-base factory also has a memoized
`import_all_services_into_a_dict()` that imports every
`langflow.services.<name>.service` module so type hints can resolve.

## The `deps.py` module — what component code uses

Two `deps.py` files (lfx and langflow-base). They expose accessor
functions: **`get_settings_service()`, `get_db_service()`,
`get_chat_service()`, etc.** Each is a thin wrapper around
`get_service_manager().get(...)` with a sensible default factory.

The **lfx version** is what your component code should import:

```python
from lfx.services.deps import (
    get_settings_service, get_storage_service, get_variable_service,
    get_chat_service, get_tracing_service, get_db_service,
    session_scope, session_scope_readonly,
)
```

The **langflow-base version** wraps lfx and adds langflow-only services:

```python
from langflow.services.deps import (
    get_telemetry_service, get_state_service, get_session_service,
    get_task_service, get_store_service, get_queue_service,
    get_job_service, get_flow_events_service,
)
```

### Notable accessor: `get_db_service()`

In **lfx** (`deps.py:67`), if no real database service is registered, this
returns a `NoopDatabaseService`. So `session_scope()` works even in
standalone CLI mode without a configured DB. The langflow-base version
always returns the real `DatabaseService`.

### Notable accessor: `get_settings_service()`

There's also `is_settings_service_initialized()`
(`langflow/services/deps.py:115`) for callers that want to peek without
triggering creation. Used during tricky bootstrap sequences.

## Database sessions — `session_scope`

`src/lfx/src/lfx/services/deps.py:206`:

```python
@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    db_service = get_db_service()
    async with db_service._with_session() as session:
        try:
            yield session
            await session.commit()             # auto-commit on success
        except HTTPException:                  # control flow, not error
            if session.is_active:
                await session.rollback()
            raise
        except Exception:
            logger.aexception(...)
            if session.is_active:
                await session.rollback()
            raise
```

And `session_scope_readonly()` (line 256) — same shape, no commit.

**Use this everywhere** instead of `Depends(get_session)` (which is
explicitly deprecated and raises `NotImplementedError`).

The HTTPException special-case is interesting: in FastAPI, raising
HTTPException is normal control flow for returning 4xx/5xx — it's not an
error condition, so we don't log it. We just roll back any uncommitted
state and re-raise so FastAPI's exception handler does its job.

## The `ServiceType` enum — and why there are two of them

| Enum value | lfx? | langflow-base? |
|---|:---:|:---:|
| `AUTH_SERVICE` | ✓ | ✓ |
| `CACHE_SERVICE` | ✓ | ✓ |
| `SHARED_COMPONENT_CACHE_SERVICE` | ✓ | ✓ |
| `SETTINGS_SERVICE` | ✓ | ✓ |
| `DATABASE_SERVICE` | ✓ | ✓ |
| `CHAT_SERVICE` | ✓ | ✓ |
| `VARIABLE_SERVICE` | ✓ | ✓ |
| `STORAGE_SERVICE` | ✓ | ✓ |
| `TRACING_SERVICE` | ✓ | ✓ |
| `TELEMETRY_SERVICE` | ✓ | ✓ |
| `MCP_COMPOSER_SERVICE` | ✓ | ✓ |
| `FLOW_EVENTS_SERVICE` | ✓ | ✓ |
| `TRANSACTION_SERVICE` | ✓ | — |
| `STATE_SERVICE` | ✓ (lfx adds it) | ✓ |
| `SESSION_SERVICE` | ✓ (lfx adds it) | ✓ |
| `TASK_SERVICE` | ✓ (lfx adds it) | ✓ |
| `STORE_SERVICE` | ✓ (lfx adds it) | ✓ |
| `JOB_QUEUE_SERVICE` | ✓ | ✓ |
| `JOB_SERVICE` (`"jobs_service"`) | — | ✓ |

The langflow-base enum is *almost* a superset, with one quirk:
`JOB_SERVICE = "jobs_service"` — note the value is `jobs_service` (with
the s) while the enum name is `JOB_SERVICE`. This trips up name-based
resolution in `_create_service_from_class`.

Practical consequence: when you `from langflow.services.schema import
ServiceType`, you get a different enum object than `from lfx.services.schema
import ServiceType`. They share most values but **comparison across the two
enums fails**. Stick to one: prefer the langflow-base one inside the full
backend, the lfx one inside `lfx/`.

## Service folder convention

Every first-party service follows the same shape:

```text
services/<name>/
├── __init__.py
├── service.py              # the Service subclass
├── factory.py              # the ServiceFactory subclass (older path)
├── (optional) base.py      # interface/abstract base class
├── (optional) models/      # SQLModel/Pydantic schemas (database, store, ...)
├── (optional) utils.py
└── (optional) constants.py
```

A minimal example —
`src/backend/base/langflow/services/database/factory.py`:

```python
class DatabaseServiceFactory(ServiceFactory):
    def __init__(self) -> None:
        super().__init__(DatabaseService)

    def create(self, settings_service: SettingsService):
        if not settings_service.settings.database_url:
            raise ValueError("No database URL provided")
        return DatabaseService(settings_service)
```

Just three things: subclass `ServiceFactory`, pass the service class to
`super().__init__`, define `create(self, *deps)` with type hints.
Everything else (registration, dependency resolution, instance caching)
is automatic.

## Lifespan — when does any of this actually start?

Short answer: **lazily, on first `get()`**.

Long answer (covered fully in Module 1):

1. FastAPI app starts. Its lifespan calls `initialize_services()` (or
   similar bootstrap hook) — see `lfx/services/initialize.py`.
2. That registers `SettingsServiceFactory` so `get_settings_service()`
   works.
3. As code paths run, other services are created on demand.
4. On shutdown, FastAPI lifespan calls
   `service_manager.teardown()` — iterates each service, awaits
   `teardown()`, drops the registry.

`ServiceManager.teardown` (`manager.py:286`) also tears down adapter
registries (deployment adapters, etc.) — those hold their own singletons
and need explicit cleanup.

## Pluggable adapters — sibling concept

`src/lfx/src/lfx/services/adapters/`. Adapters are similar to services
but with a different lifecycle: they're keyed by string and resolved
through an `AdapterRegistry`. Currently used for **deployment adapters**
(line 147 in `deps.py`). If you ever see `get_deployment_adapter("local")`,
that's the adapter system — not the service system.

Mostly orthogonal to services; mention it so you don't conflate them.

## What's safe to touch

### Safe — adding a new service

1. Create `src/backend/base/langflow/services/<your_name>/`.
2. Add `service.py` with `class YourService(Service)`. Set `name`,
   implement `__init__(self, *deps_with_type_hints)` and any methods.
3. Add `factory.py` with `class YourServiceFactory(ServiceFactory)`.
4. Add `YOUR_SERVICE = "your_service"` to
   `langflow/services/schema.py:ServiceType` (and `lfx/services/schema.py`
   if it should be available standalone).
5. Add a `get_your_service()` accessor in `langflow/services/deps.py`.
6. Use it: `your_svc = get_your_service()`.

You can also use `@register_service(ServiceType.YOUR_SERVICE)` on the
class — skip the factory entirely.

### Safe — using services from a Component

```python
from lfx.services.deps import get_storage_service, session_scope

class MyComponent(Component):
    async def my_output(self) -> Message:
        storage = get_storage_service()
        async with session_scope() as db:
            ...
```

### Risky

| Change | Why |
|---|---|
| Editing `ServiceManager` | Affects every service's creation. Concurrent locks here are subtle. |
| Re-ordering plugin discovery precedence | Will silently change which service implementation runs. |
| Adding a new `ServiceType` value | Two enums to keep in sync; easy to miss one. |
| Modifying `session_scope` | Used by every DB read/write in the codebase. |

### Footgun — circular dependency

The class-based path detects `dependency_type == service_name` and
raises (`manager.py:189`). The factory-based path does **not** — it just
recurses forever. If you wire `A → B → A` via factories, you'll get a
RecursionError at first `get()`. Type-hint-based circularity is easier
to spot in code review than in a stack trace.

### Footgun — `ready` flag inconsistency

The factory path calls `service.set_ready()` after creation
(`manager.py:269`). The class-based path does **not** — it leaves
`ready` to whatever the service sets itself. If you have code that
checks `service.ready`, the class-based registration won't trip it
unless you call `set_ready()` in `__init__`.

## Reading guide

1. `src/lfx/src/lfx/services/manager.py` end-to-end (474 lines, but
   plenty of docstrings).
2. `src/lfx/src/lfx/services/deps.py` — every function here is a
   one-liner; this is the public surface.
3. Pick one factory:
   `src/backend/base/langflow/services/database/factory.py` (22 lines)
   for the simple case,
   `src/backend/base/langflow/services/cache/factory.py` (45 lines) for
   one that branches on settings.
4. Skim `src/lfx/src/lfx/services/registry.py` (53 lines) — the
   `@register_service` decorator.

After that, "X is a service" or "wire X up via DI" should read as plain
English in any file in this codebase.
