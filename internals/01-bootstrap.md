# Module 1 — Bootstrap & entrypoints

How `langflow run` becomes a serving process. This module ties together
Modules 2–4: the CLI parses flags, the lifespan wires up services, the
FastAPI app gets mounted, workers spin up, the graph engine waits for
requests. Once the server is up, every request flows through pre-warmed
services to the API layer (Module 5).

## TL;DR

- The CLI is a **Typer app** declared in `langflow/__main__.py`.
  `langflow` on your shell runs `langflow_launcher.main` which delegates
  to `langflow.__main__.main` which dispatches Typer commands.
- The HTTP server is **Gunicorn + a custom `LangflowUvicornWorker`** on
  Linux/macOS, plain **Uvicorn** on Windows (multiprocessing semantics
  differ).
- The FastAPI app is built by `main.create_app()`. Its **lifespan**
  context manager is the canonical "what happens at startup / shutdown."
- Service initialization is **lazy at import time, eager during
  lifespan**: `initialize_services` registers every factory and forces
  creation of services that need to exist before the first request.
- macOS has a special launcher path (`os.execv`) to set
  `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` **before** Python starts —
  too late if you set it from Python.

## Entry points

`pyproject.toml` declares:

```toml
[project.scripts]
langflow = "langflow.langflow_launcher:main"
# (and in src/backend/base/pyproject.toml)
langflow-base = "langflow.langflow_launcher:main"
```

So the `langflow` command on your shell is one function:
`langflow.langflow_launcher.main`.

### `langflow_launcher.py` (63 lines)

`src/backend/base/langflow/langflow_launcher.py:19`:

```python
def main():
    if platform.system() == "Darwin":
        _launch_with_exec()    # set ObjC env var, then os.execv self
    else:
        from langflow.__main__ import main as langflow_main
        langflow_main()
```

The macOS branch (`_launch_with_exec`, line 35) sets
`OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` and `no_proxy=*` in the
environment, then **replaces the current process** with
`os.execv(sys.executable, ["python", "-m", "langflow.__main__", *argv])`.

Why: Objective-C classes are initialized during Python startup,
*before* any of your code runs. Setting that env var from Python is
too late; gunicorn fork would crash. So the launcher is a tiny
short-lived parent that just configures the environment and re-execs
itself as the real langflow.

The launcher also calls `configure_windows_postgres_event_loop` for
psycopg compatibility on Windows.

### `__main__.py` (991 lines)

`langflow.__main__` is a `typer.Typer` app (`__main__.py:43`). Commands:

| Command | Purpose | Line |
|---|---|---|
| `langflow run` | Start the server | 187 |
| `langflow superuser` | Create a superuser | 678 |
| `langflow copy-db` | Copy the DB to a new location | 817 |
| `langflow migration` | Run Alembic migrations (with `--fix` to repair) | 859 |
| `langflow api-key` | Issue an API key | 877 |
| `langflow lfx serve` / `lfx run` | Mounted from the lfx CLI as a sub-app (line 53) | — |

`main()` at line 980 just calls the Typer app inside a
`warnings.catch_warnings()` block:

```python
def main() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        app()
```

## The `langflow run` command flow

`__main__.py:187`. It walks through 7 progress steps:

```text
Step 0  Initializing Langflow
   - load .env (must precede settings service init)
   - normalize log level
   - configure() → loguru
   - set_var_for_macos_issue() (last-chance ObjC hack)
   - get_settings_service()                   # lazy create

Step 1  Checking Environment
   - copy LANGFLOW_* env vars onto auth_settings
   - copy CLI flags into settings_service
   - resolve final host/port/workers/log_level/etc.

Step 2  Starting Core Services
   - app = setup_app(static_files_dir, backend_only)   # main.py
       → create_app() builds FastAPI with lifespan + middleware + routers
       → setup_static_files() mounts the React build at "/"

Step 3  Connecting Database
   - check_postgresql_version_sync() pre-flight
   - is_port_in_use(port) → get_free_port if needed
   - record runtime_port; pick http vs https

Step 4-5  Components / Starter projects
   - placeholders; actual loading happens inside lifespan

Step 6  Launching the server
   - Windows  → uvicorn.run(app, ...)               # blocking
   - others   → LangflowApplication(app, opts)       # gunicorn
                process_manager.webapp_process = Process(target=server.run)
                process_manager.webapp_process.start()
                wait_for_server_ready(host, port, protocol)
                process_manager.webapp_process.join()
```

So **the steps before `setup_app` only configure settings**. Heavy work
(DB migrations, type cache, starter projects, MCP) happens **inside the
lifespan** when uvicorn/gunicorn actually spawns the workers.

## The HTTP server — `server.py`

`src/backend/base/langflow/server.py` (91 lines). Three classes:

### `LangflowUvicornWorker`

`server.py:11`. Subclass of `UvicornWorker`. Two reasons it exists:

1. Pin the loop to `asyncio` (`CONFIG_KWARGS = {"loop": "asyncio"}`).
2. Install custom SIGINT/SIGTERM handlers to silence noisy
   `"Worker (pid:XXXX) was sent SIGINT"` log lines from gunicorn — a
   known interop issue between gunicorn and uvicorn.

### `Logger`

`server.py:37`. Replaces gunicorn's stdlib-logging handlers with
`InterceptHandler` so gunicorn's logs route through loguru like
everything else. Also filters SIGSEGV log spam to debug level (common
on macOS multiprocessing).

### `LangflowApplication`

`server.py:64`. Subclass of `gunicorn.app.base.BaseApplication`. Hard-codes
`worker_class = "langflow.server.LangflowUvicornWorker"` so end users can't
accidentally override it. Reads `GUNICORN_CMD_ARGS` env var, then applies
programmatic options on top.

## The FastAPI app — `main.py`

`src/backend/base/langflow/main.py` (677 lines). Three top-level
functions worth knowing:

| Function | Returns | Used by |
|---|---|---|
| `get_lifespan(*, fix_migration, version)` | `lifespan` async context manager | `create_app` |
| `create_app()` | `FastAPI` instance with middleware, routers, exception handlers | `setup_app`, also `if __name__ == "__main__"` for uvicorn reload |
| `setup_app(static_files_dir, *, backend_only)` | `FastAPI` with static files mounted | `__main__.run` |

### `create_app()` does these things in order

`main.py:429`:

1. `configure()` for loguru.
2. Build `lifespan = get_lifespan(version=version)`.
3. `app = FastAPI(title="Langflow", version=..., lifespan=lifespan, root_path=...)`.
4. **Middleware stack** (added bottom-up, runs top-down at request time):
   - `ContentSizeLimitMiddleware` — enforces `max_file_size_upload` from settings (`middleware.py:13`).
   - Sentry ASGI middleware — only if `sentry_dsn` configured.
   - `CORSMiddleware` — origins/credentials/methods/headers from settings.
   - `JavaScriptMIMETypeMiddleware` — fixes `.js` MIME type for Vite-built assets.
   - `check_boundary` — validates multipart uploads on `/api/v1/files/upload` to reject bad clients.
   - `forwarded_prefix_middleware` — propagates `X-Forwarded-Prefix` into `scope.root_path` for reverse proxy support.
   - `flatten_query_string_lists` — re-encodes comma-separated query params into multiple repeated keys.
5. Optional Prometheus exporter (`start_http_server(port)`).
6. Optional MCP server router.
7. **Routers**:
   - `router` — the main API (Module 5 covers this)
   - `health_check_router`, `log_router`
   - `load_plugin_routes(app)` — third-party routers via the
     `langflow.plugins` entry-point group.
8. **Exception handlers**:
   - `DeploymentGuardError` → 409 Conflict.
   - Generic `Exception` handler — logs, sends to telemetry, returns 500.
9. `FastAPIInstrumentor.instrument_app(app)` — OpenTelemetry tracing on
   every request.
10. `add_pagination(app)` — `fastapi-pagination`.

### The lifespan — what really runs at startup

`main.py:150`. The structure is:

```python
def get_lifespan(*, fix_migration, version):
    initialize_settings_service()           # eager: settings before everything
    telemetry_service = get_telemetry_service()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configure()                          # logger
        try:
            await initialize_services(fix_migration=fix_migration)
            setup_llm_caching()              # langchain LLM result cache
            await copy_profile_pictures()
            if AUTO_LOGIN: await initialize_auto_login_default_superuser()
            await initialize_auto_login_default_superuser()           # also called unconditionally
            temp_dirs, paths = await load_bundles_with_error_handling()
            settings.components_path.extend(paths)
            all_types_dict = await get_and_cache_all_types_dict(...)  # cache every component type
            with FileLock("/tmp/langflow_starter_projects.lock"):
                await create_or_update_starter_projects(all_types_dict)
            if agentic_experience: await initialize_agentic_global_variables(session)
            telemetry_service.start()
            await mcp_composer_service.start()
            if agentic_experience: await auto_configure_agentic_mcp_server(session)
            await load_flows_from_directory()
            sync_flows_from_fs_task = asyncio.create_task(sync_flows_from_fs())
            queue_service.start()
            mcp_init_task = asyncio.create_task(delayed_init_mcp_servers())  # +10s delay
            await start_streamable_http_manager()
            await start_project_task_group()
            yield                            # ← server now serves traffic
        except UnsupportedPostgreSQLVersionError:
            os.kill(os.getppid(), SIGTERM); os._exit(3)
        except Exception:
            ...; raise
        finally:
            await cleanup_mcp_sessions()
            # 5 shutdown steps with progress UI:
            #   0 stop server
            #   1 cancel background tasks (sync_flows, mcp_init)
            #   2 teardown_services (30s timeout)
            #   3 clean up temp dirs (10s timeout)
            #   4 finalize
```

A few non-obvious bits:

- **`initialize_settings_service()` is called outside the
  `@asynccontextmanager`**, at `get_lifespan` evaluation time. So
  settings is available before any app code runs — which matters
  because `get_telemetry_service()` is called immediately afterward and
  that pulls from settings.
- **The starter-projects file lock**
  (`/tmp/langflow_starter_projects.lock`) prevents multiple gunicorn
  workers from racing to seed the DB. The task is idempotent so even
  with a race the worst case is duplicate work.
- **MCP server init is delayed by 10 seconds** in a background task so
  starter projects finish first.
- **Postgres version check**: if it raises, we don't just exit — we
  signal the parent (gunicorn master) with `SIGTERM` and call
  `os._exit(3)` to force the reloader to give up.

## Service initialization — `services/utils.py`

`langflow/services/utils.py:309`:

```python
async def initialize_services(*, fix_migration=False):
    configure_windows_postgres_event_loop(...)
    register_all_service_factories()         # walks lfx.services.*.factory and langflow.services.*.factory
    register_builtin_adapters()
    register_builtin_deployment_mappers()

    cache_service = get_service(CACHE_SERVICE, default=CacheServiceFactory())
    if isinstance(cache_service, ExternalAsyncBaseCacheService):
        if not await cache_service.is_connected():
            raise ConnectionError("...")

    await initialize_database(fix_migration=fix_migration)   # alembic migrate
    db = get_db_service()
    await db.initialize_alembic_log_file()
    async with session_scope() as session:
        await setup_superuser(get_settings_service(), session)
    await db.assign_orphaned_flows_to_superuser()
    async with session_scope() as session:
        await clean_transactions(...)        # delete old txn rows
        await clean_vertex_builds(...)       # delete old vertex_build rows
```

This is the **only** place where service initialization is *forced
eager*. Module 2's lazy `get_service_manager().get(...)` machinery
handles everything else, but the cache, database, and superuser must
exist before any request is served.

`teardown_services` (line 132) does the inverse: removes the auto-login
default superuser if `AUTO_LOGIN=False` (so we don't leak credentials),
then calls `service_manager.teardown()` to teardown every service.

## Static files — `setup_static_files`

`main.py:609`. Mounts the built React app at `/` via FastAPI's
`StaticFiles(directory=..., html=True)`. The 404 handler (line 622) is
asymmetric:

- API paths (`/api/...`) → JSON 404 with `detail`.
- Anything else → return `index.html` (so React Router can handle the
  route client-side).

`get_static_files_dir()` (line 641) returns `<langflow_pkg>/frontend`.
The frontend build is copied here at package-build time.

When `--backend_only` is passed, this step is skipped — useful for
running the frontend separately on Vite for development.

## The `langflow/__init__.py` shim

`__init__.py` (220 lines) does *not* re-export normal Python objects.
It builds a **`LangflowCompatibilityModule`** (line 19) that replaces
selected `langflow.*` submodules with proxies that lazy-import from the
corresponding `lfx.*` submodule.

So `import langflow.custom` (which we discussed in Module 3 as a 24-line
re-export file) is one path. The `__init__.py` covers the more
ergonomic case where someone does `import langflow.something_unexpected`
and falls through to `lfx.something_unexpected`. Result: the langflow
package surface is a near-superset of lfx, with explicit overrides
where langflow-base wants different behavior.

You don't need to think about this when adding code, but if you ever
get an `AttributeError: module 'langflow' has no attribute 'X'` and
the file you wrote actually exists, the compatibility module's
`__getattr__` fall-through may be in play.

## `worker.py` — Celery is mostly vestigial

`worker.py` (37 lines) registers two Celery tasks against
`langflow.core.celery_app`:

- `test_celery(word)` — test task.
- `build_vertex(vertex)` — wraps `vertex.build()` with `async_to_sync`
  and a 30-second soft time limit + 3 retries.
- `process_graph_cached_task` — raises `NotImplementedError`.

In practice, the production execution path runs `vertex.build()` directly
inside the FastAPI request (Module 4); Celery is left in for distributed
execution scenarios that aren't fully wired up. Don't expect to find a
running Celery worker by default.

## What's safe to touch

### Safe

- Adding a new Typer command in `__main__.py`. Add `@app.command()`,
  match the existing log-progress pattern.
- Adding middleware in `create_app()`. Add it before
  `app.include_router(router)` so it sees every API request.
- Adding a new lifespan step. Put it inside the `try:` block, time it
  with `asyncio.get_event_loop().time()` for parity with the existing
  steps, and wire teardown in the `finally:` if it allocates resources.
- Adding a router via the `langflow.plugins` entry-point group rather
  than editing `create_app()` directly.

### Risky

| Change | Why |
|---|---|
| Re-ordering items in the lifespan | Many depend on prior steps (services → DB → starter projects → MCP). |
| Editing `_launch_with_exec` | macOS won't fork-safely; gunicorn workers crash on cold start. |
| Removing `FileLock` around starter projects | Workers race to insert duplicates; idempotent but noisy. |
| Editing `LangflowUvicornWorker` signal handlers | Shutdown timing issues; CTRL-C may stop logging cleanly. |
| Changing the Settings env-var → settings translation | Silently drops user-provided overrides if attribute names drift. |

### Footgun — env var must precede settings

`run` checks `is_settings_service_initialized()` at the top: if
`SettingsService` was created during import (e.g. someone imported a
module that calls `get_settings_service()` at module top level), then
`load_dotenv(env_file)` is too late. The fix has been to make every
import lazy with `if TYPE_CHECKING:` and lazy-import inside functions.
If you accidentally pull a settings-using module up to the top of a
file, expect a `ValueError: Settings service is already initialized` at
runtime.

## Reading guide

1. `langflow/langflow_launcher.py` (63 lines) — entry point.
2. `langflow/__main__.py:run` (~250 lines for the function alone) —
   the CLI flow, top to bottom.
3. `langflow/main.py:create_app` (~160 lines) — middleware + routers.
4. `langflow/main.py:get_lifespan` — start with the structure, then
   chase one step (e.g. `create_or_update_starter_projects`) into
   `initial_setup/setup.py`.
5. `langflow/services/utils.py:initialize_services` — service eager init.
6. `langflow/server.py` — gunicorn glue.

After that you can answer "what runs before my route handler?" precisely.
