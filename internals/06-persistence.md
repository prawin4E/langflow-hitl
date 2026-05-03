# Module 6 — Persistence

How langflow stores state. This is a fairly conventional **SQLModel +
SQLAlchemy + Alembic** stack — the interesting bits are the choices
around schema, async sessions, and the relationship between persisted
state and the runtime graph engine.

## TL;DR

- **One database service** (`DatabaseService`, langflow-only) wraps a
  single `AsyncEngine` + `async_sessionmaker`.
- **SQLModel** is used everywhere — same class is both a Pydantic
  model (for validation/API I/O) and a SQLAlchemy ORM mapping (for
  the table). Tables are flagged with `table=True`.
- **Migrations live at `src/backend/base/langflow/alembic/`** with ~69
  versions. Auto-run at startup via `initialize_database`.
- **PostgreSQL ≥ 15 required** (the schema uses `UNIQUE NULLS DISTINCT`).
  Pre-flight check fails fast at startup.
- **The `Flow` table is the hub**: its `data` column is a JSON blob
  holding the entire flow graph (nodes + edges). Everything in Module 4
  starts from `flow.data`.
- **`session_scope()` is the only entry point** — never call
  `_with_session()` or instantiate sessions directly.

## File map

```text
src/backend/base/langflow/services/database/
├── service.py            594  — DatabaseService: engine, sessions, migrations
├── factory.py             22  — DatabaseServiceFactory
├── session.py             65  — NoopSession (for use_noop_database mode)
├── utils.py              151  — Result, TableResults, helpers
├── constants.py                — MIN_POSTGRESQL_MAJOR_VERSION = 15
└── models/
    ├── base.py            17  — orjson_dumps helper
    ├── api_key/                — table: api_key
    ├── auth/                   — SSOConfig, SSOUserProfile
    ├── deployment/             — table: deployment
    ├── deployment_provider_account/  — table: deployment_provider_account
    ├── file/                   — table: file (per-flow uploads)
    ├── flow/             283   — table: flow (THE central table)
    ├── flow_version/           — table: flow_version (snapshot history)
    ├── flow_version_deployment_attachment/
    ├── folder/                 — table: folder
    ├── jobs/                   — table: job
    ├── message/                — table: message (chat history)
    ├── traces/                 — tables: trace, span
    ├── transactions/           — table: transaction (per-vertex execution log)
    ├── user/                   — table: user
    ├── variable/               — table: variable (encrypted secrets)
    └── vertex_builds/          — table: vertex_build (cached vertex results)

src/backend/base/langflow/alembic/
├── env.py                161  — async migration runner with PG advisory lock
├── script.py.mako              — template for new migration files
├── migration_validator.py
└── versions/             69 files — actual migration history

src/backend/base/langflow/alembic.ini   — Alembic config (URL injected at runtime)

src/backend/base/langflow/services/store/  — NOT the DB — see "Store" section
```

## The stack

| Layer | Library | Notes |
|---|---|---|
| ORM / schema | **SQLModel** | Same class is Pydantic + SQLAlchemy. Models inherit `SQLModel` and add `table=True` to become tables. |
| Driver (Postgres) | **psycopg (v3) async** | URL `postgresql+psycopg://...`. The `postgres://` legacy form is normalized to `postgresql://` at startup. |
| Driver (SQLite) | **aiosqlite** | URL `sqlite+aiosqlite://...`. Default for development. |
| Pool | SQLAlchemy default + opt-in `db_connection_settings` | `pool_size`, `max_overflow` are deprecated direct settings. |
| Session | **`SQLModelAsyncSession`** (note: not `sqlalchemy.ext.asyncio.AsyncSession`) | Required for `session.exec(stmt)` API used everywhere. |
| Migrations | **Alembic** | `command.upgrade(cfg, "head")` runs at startup. |
| JSON columns | **orjson** via `orjson_dumps` | Faster + handles UUID/datetime natively. |

## `DatabaseService` — what it owns

`services/database/service.py:90`. Constructor (line 93):

```python
def __init__(self, settings_service: SettingsService):
    self.settings_service = settings_service
    self.database_url = settings_service.settings.database_url
    self._sanitize_database_url()                     # normalize postgres → postgresql+psycopg
    self.script_location  = <pkg>/alembic
    self.alembic_cfg_path = <pkg>/alembic.ini
    event.listen(Engine, "connect", self.on_connection)  # SQLite PRAGMAs
    self.engine = self._create_engine_with_retry()       # tenacity retry
    self.async_session_maker = async_sessionmaker(
        self.engine,
        class_=SQLModelAsyncSession,                     # SQLModel's, not SQLAlchemy's
        expire_on_commit=False,                          # critical for async usage
    )
```

Three things worth flagging:

### 1. `_sanitize_database_url` (line 159)

Forces async drivers:

```text
sqlite://...        → sqlite+aiosqlite://...
postgres://...      → postgresql+psycopg://...      (deprecation warning)
postgresql://...    → postgresql+psycopg://...
```

So you can configure with the simple URL form and the service rewrites
it to use the right async driver. `check_postgresql_version_sync`
(line 61) does the inverse for the pre-flight check — strips
`+asyncpg`/`+aiosqlite` so it can use a sync engine for one query.

### 2. SQLite PRAGMAs via `on_connection`

SQLite doesn't allow concurrent writes by default. langflow registers
an event listener on every new connection that:

- Sets `journal_mode=WAL` (better concurrency).
- Sets a long `busy_timeout` so we don't trip on transient lock
  contention between gunicorn workers.
- Enables foreign keys (`PRAGMA foreign_keys=ON`) — they're off by
  default in SQLite, which silently breaks cascade deletes.

`alembic/env.py:78` adds `PRAGMA busy_timeout = 60000` and `BEGIN
EXCLUSIVE` for migration time specifically.

### 3. `expire_on_commit=False`

Standard async ORM gotcha: SQLAlchemy's default is to expire all
attributes after commit so the next read re-fetches. In an async
context that means **lazy-loading raises** because expired attrs
can't be fetched without re-entering the event loop. Setting it to
`False` is the canonical fix — combine with explicit `await
session.refresh(obj)` when you actually want fresh data.

## `session_scope` revisited

Already covered in Module 2, but the module-6 perspective: `_with_session`
(`service.py:263`) is the **only** place sessions are minted. Two paths:

```python
async def _with_session(self):
    if self.settings_service.settings.use_noop_database:
        yield NoopSession()                    # when DB persistence is disabled
    else:
        async with self.async_session_maker() as session:
            yield session
```

`NoopSession` (`session.py`) is a stub that satisfies the API (`add`,
`commit`, `exec`, etc.) without writing anything. Used when running lfx
or langflow with `use_noop_database=True`. Tests run against a real
SQLite by default — noop mode is for "I just want the engine running."

`session_scope()` (Module 2) wraps `_with_session` with auto-commit /
auto-rollback semantics. **Always use it** instead of the private
method.

## The model conventions

Every domain model follows the same 4-class pattern. Take `Flow` as
the canonical example:

```text
FlowBase (SQLModel)         the schema + validators (no table=True)
   ├── name, description, icon, data, ...
   └── @field_validator for name/icon/data/etc.

Flow (FlowBase, table=True)  the actual table
   id: UUID = Field(primary_key=True, ...)
   data: dict | None = Field(sa_column=Column(JSON))
   user_id: UUID = Field(foreign_key="user.id")
   user: "User" = Relationship(back_populates="flows")
   __table_args__ = (UniqueConstraint("user_id", "name"), ...)

FlowCreate (FlowBase)        what the API accepts on POST
FlowRead   (FlowBase)        what the API returns on GET
FlowUpdate (SQLModel)        what PATCH accepts (all fields optional)
```

The Pydantic-side validation (e.g. icon must be an emoji or lucide
name; endpoint name must be `[a-zA-Z0-9_-]+`) lives on `FlowBase` so
both API requests and DB inserts go through it.

`FlowHeader` is an extra response shape used by list endpoints to
return flow metadata without the (potentially huge) `data` JSON.

`__mapper_args__ = {"confirm_deleted_rows": False}` (line 51) silences
SQLAlchemy warnings during cascade deletes that span async sessions.

## The 17 tables

Exposed from `services/database/models/__init__.py`:

| Table | Purpose | Notable |
|---|---|---|
| `user` | Auth principals | username unique, password hash, `is_superuser`, `optins` JSON for UI dismissals |
| `flow` | The flows | `data` is JSON (the graph), unique `(user_id, name)` |
| `flow_version` | Flow history snapshots | One row per saved version |
| `folder` | Hierarchy for flows | `(user_id, name)` unique, default `STARTER_FOLDER_NAME` per user |
| `file` | Per-flow file uploads | Storage path + metadata |
| `variable` | Per-user encrypted secrets | `value` is encrypted; `VariableRead` redacts for `CREDENTIAL_TYPE` |
| `api_key` | Bearer tokens for `/run` etc. | One-to-many with `user`, cascade delete |
| `message` | Chat session history | Used by ChatInput/ChatOutput components |
| `transaction` | Per-vertex execution log | Source/target IDs, status, outputs — for the trace viewer |
| `vertex_build` | Cached vertex results | Lets a re-run skip already-computed branches |
| `trace` / `span` | OpenTelemetry-shaped tracing | Populated by `services/tracing/` |
| `job` | Background job records | Used by `services/jobs/`, `flow_events_service` |
| `deployment` | Saved deployments | Wxo deployment feature, gated behind feature flag |
| `deployment_provider_account` | Per-user provider creds | Cascade-delete with user |
| `flow_version_deployment_attachment` | Many-to-many between deployments and flow versions | Stable references |
| `sso_config` / `sso_user_profile` | SSO integration | Optional, usually empty |

The hub is `flow`. Trace it through:

```text
user (1) ──┬── flows ─┬── flow.data (JSON: nodes + edges)
           │          ├── flow_version (snapshots)
           │          └── flow_version_deployment_attachment ─── deployment
           ├── api_keys
           ├── variables
           ├── files
           ├── folders ── flows
           ├── deployments
           └── deployment_provider_accounts
```

`Flow.data` is the entire saved graph — when `Graph.from_payload(flow.data)`
runs (Module 4), it deserializes that blob.

## The `data` JSON column — schema-by-convention

The shape inside `flow.data`:

```jsonc
{
  "nodes": [
    {
      "id": "ChatInput-AbCd1",
      "type": "genericNode",
      "position": {"x": ..., "y": ...},
      "data": {
        "id": "ChatInput-AbCd1",
        "type": "ChatInput",
        "node": {
          "template": { ... },          // serialized inputs
          "outputs": [ ... ],
          "base_classes": [ ... ],
          "display_name": "Chat Input",
          ...
        }
      }
    },
    ...
  ],
  "edges": [
    {
      "source": "ChatInput-AbCd1",
      "target": "Prompt-XyZ23",
      "data": {
        "sourceHandle": {"id": "...", "name": "message", "output_types": ["Message"]},
        "targetHandle": {"id": "...", "fieldName": "input", "inputTypes": ["Message"]}
      }
    }
  ],
  "viewport": {"x": 0, "y": 0, "zoom": 1.0}
}
```

This JSON is **never** validated against a DB-side schema — it's
validated by:

1. **`FlowBase.validate_json`** (`flow/model.py:149`) — only checks
   that `nodes` and `edges` keys exist and `data` is a dict.
2. **`Graph.from_payload`** at run time (Module 4) — deeper validation
   when constructing vertices/edges.
3. **`validate_flow_for_current_settings`** (`lfx/utils/flow_validation.py`)
   — security check that no blocked component types are present.

A flow can persist with garbage in `data` and only fail when someone
tries to run it.

## Variables — encryption at rest

`models/variable/model.py:25`:

- `value` column literally says "Encrypted value of the variable" —
  encryption is done by `services/variable/service.py` before write,
  decrypted on read.
- The encryption key comes from `auth_settings.SECRET_KEY` (or
  derived). Rotating the key invalidates all stored variables.
- `VariableRead.validate_value` (line 65): if `type == CREDENTIAL_TYPE`,
  the API response **always returns `None` for `value`** so credentials
  can't be exfiltrated through the variables list endpoint.

Variables are how components get values like `OPENAI_API_KEY` —
the user sets one in the UI, and a component referring to `$OPENAI_API_KEY`
in an input dereferences it through `VariableService` at run time.

## Migrations

### Where they live

`src/backend/base/langflow/alembic/versions/*.py` — 69 versions as of
this read.

### How they run at startup

`langflow/services/utils.py:initialize_database` (called from the
lifespan in Module 1) eventually calls `DatabaseService.run_migrations`
(`service.py:465`):

```python
async def run_migrations(self, *, fix=False) -> None:
    should_initialize_alembic = False
    async with session_scope() as session:
        try:
            await session.exec(text("SELECT * FROM alembic_version"))
        except Exception:
            should_initialize_alembic = True
    await asyncio.to_thread(self._run_migrations, should_initialize_alembic, fix)
```

`_run_migrations` (synchronous) calls `command.upgrade(cfg, "head")`.
The `--fix` flag (from `langflow migration --fix`) triggers
`try_downgrade_upgrade_until_success` (line 477) which downgrades 1, 2,
3 versions then re-upgrades, useful when a botched migration leaves
the DB in a half-applied state.

### Why offline + online modes (`alembic/env.py`)

- **Offline** (`run_migrations_offline`) — emits SQL to stdout without
  connecting. Used for `alembic upgrade head --sql` to generate
  scripts.
- **Online** (`run_migrations_online`) — actually executes against the
  DB. This is the path that runs at startup.

Online mode is wrapped in `asyncio.run(_run_async_migrations())`
because Alembic's context is sync but our drivers are async — the
bridge is `connection.run_sync(_do_run_migrations)`.

### Postgres advisory lock for concurrent workers

`env.py:106`:

```python
if connection.dialect.name == "postgresql":
    namespace = os.getenv("LANGFLOW_MIGRATION_LOCK_NAMESPACE")
    lock_key = sha256(namespace).hex_int_truncated_to_63_bits if namespace else 11223344
    connection.execute(text("SET LOCAL lock_timeout = '180s';"))
    connection.execute(text(f"SELECT pg_advisory_xact_lock({lock_key});"))
    context.run_migrations()
```

Why: gunicorn starts N worker processes simultaneously, each running
the lifespan, each calling `run_migrations`. Without a lock, you'd
race on `alembic_version` updates. The advisory xact lock means only
one worker's `command.upgrade` actually runs the DDL; the others wait
until they can acquire and find nothing to do.

`LANGFLOW_MIGRATION_LOCK_NAMESPACE` lets you scope the lock per-tenant
if you have multiple langflow instances sharing a Postgres cluster.

### SQLite during migrations

`env.py:78`:

```python
def _sqlite_do_connect(...):
    dbapi_connection.isolation_level = None         # disable pysqlite auto-BEGIN
def _sqlite_do_begin(conn):
    conn.exec_driver_sql("PRAGMA busy_timeout = 60000")
    conn.exec_driver_sql("BEGIN EXCLUSIVE")          # serialize migration access
```

This pattern follows the SQLAlchemy doc on
"serializable isolation, savepoints, transactional DDL" — without it,
SQLite's auto-commit-on-DDL semantics break Alembic.

### Naming convention for constraints

`env.py:28`:

```python
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
target_metadata.naming_convention = NAMING_CONVENTION
```

This is critical for **batch migrations on SQLite** — SQLite doesn't
support `ALTER TABLE` for many operations, so Alembic emulates them by
copying the table. Without explicit constraint names, the "drop
constraint X / add constraint Y" pattern fails because constraint
names get auto-generated and don't match.

If you write a new migration that adds a constraint, **don't name it
yourself** — let SQLAlchemy generate one from this convention.

## Generating a new migration

```bash
make alembic-revision message="Add foo column to flow"
# generates src/backend/base/langflow/alembic/versions/xxxxx_add_foo_column_to_flow.py
# from the diff between current models and the live DB

make alembic-upgrade        # apply
make alembic-downgrade      # rollback one step
```

Behind the scenes, that runs `alembic revision --autogenerate`, which:

1. Loads `target_metadata = SQLModel.metadata` (every model imported
   in `models/__init__.py` is registered).
2. Inspects the current DB schema.
3. Produces an `upgrade()` / `downgrade()` pair.

**Always read the generated file before committing.** Autogenerate
misses:

- Type changes (`Integer → BigInteger`).
- `server_default` values.
- Operations on JSON columns.
- Indexes you added in `__table_args__` if the convention name
  differs.

## The store service is NOT the database

`services/store/` is **not** about persistence. It's a langflow client
for the **Langflow Store** — a remote SaaS for browsing/sharing
community flows and components. It uses `httpx` to call
`store_service.base_url`, with `user_data_var` (a `ContextVar`)
holding the authenticated user for the duration of an API request.

If you see `services/store/`, mentally tag it as "outbound HTTP," not
"inbound DB." Truly orthogonal to the rest of this module.

## What's safe to touch

### Safe

- **Adding a column to an existing table**: edit the SQLModel,
  `make alembic-revision message="..."`, review the generated
  migration, run it.
- **Adding a new table**: create `models/<name>/model.py`, define
  `<Name>Base`, `<Name>(table=True)`, and CRUD variants. Add to
  `models/__init__.py`. Generate migration. Add a `<Name>` to the
  `User` `Relationship(...)` if it's user-scoped (cascade-delete is
  almost always what you want).
- **Adding a CRUD endpoint**: model already exists, just add a router
  in `api/v1/<name>.py` (Module 5).

### Risky

| Change | Why |
|---|---|
| Editing existing migration files | Alembic identifies migrations by hash; editing in place may cause drift between environments. |
| Removing a column with data in production | Two-phase: nullable → null-out → remove. |
| Changing `Flow.data` shape expectations | Existing flows in DBs around the world have arbitrary content. Use forward-compatible reads. |
| Renaming a model class | `__tablename__` defaults to lowercase class name; renaming silently produces a new empty table. Set `__tablename__` explicitly when renaming. |
| Editing `services/database/utils.py` | Used by health checks and test setup. |

### Footgun — `expire_on_commit=False` means "after commit, attributes are stale"

If you do this:

```python
async with session_scope() as session:
    user = await session.get(User, user_id)
    user.is_superuser = True
    await session.commit()         # writes
# session closed
user.flows                          # stale relationship — won't lazy-load
```

The fix:

```python
async with session_scope() as session:
    user = await session.get(User, user_id)
    user.is_superuser = True
    # do everything you need with user.* before exiting the scope
    flows = list(user.flows)
```

Or `await session.refresh(user, ["flows"])` if you really need fresh
state across calls.

### Footgun — `unique_flow_name` and `unique_flow_endpoint_name`

Both are `(user_id, name)` pairs. So two users *can* have a flow named
"My Flow" — but one user can't have two. Importing flows from another
user's export, you may need to rename to avoid the unique constraint.
The flow upload endpoint (`flows.py:406`) handles this by appending
suffixes.

## Reading guide

1. `services/database/service.py:DatabaseService.__init__` and
   `_with_session` — the engine/session story.
2. `services/database/models/flow/model.py` — exemplar of the 4-class
   model pattern + the JSON `data` column.
3. `services/database/models/__init__.py` — table-of-contents for the
   whole schema.
4. `alembic/env.py` end-to-end — short, dense, shows the async +
   advisory-lock pattern.
5. Browse `alembic/versions/` chronologically (filenames sort by hash,
   not date — but the migration headers have parent links). Reading
   the last 5–10 migrations gives you a sense of recent schema drift.

After this, "where's that data stored?" → "which table?" → "which
column?" should be answerable in under a minute.
