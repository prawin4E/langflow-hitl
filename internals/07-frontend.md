# Module 7 — Frontend

The React app that draws the canvas, manages local edit state, and
talks to the API from Module 5. It's a fairly big app (~800 source
files in `src/frontend/src/`), but most of it falls into a small
number of patterns once you see them.

## TL;DR

- **React 19 + Vite + TypeScript**, with **`@xyflow/react`** for the
  canvas and **Zustand** for global state.
- **`flowStore`** (1344 lines) is the heart: it owns
  `nodes`, `edges`, runs `buildFlow`, consumes the SSE event stream,
  and propagates per-vertex updates back into the canvas.
- **`typesStore`** holds the component-type catalog the backend cached
  during startup (`get_and_cache_all_types_dict` from Module 1).
- **API access** is layered: a single configured `axios` instance,
  thin "controller" wrappers, and per-endpoint **react-query**
  hooks under `controllers/API/queries/<resource>/use-*`.
- **The "Run" path** is `flowStore.buildFlow → buildFlowVertices →
  fetch /api/v1/build/{id}/flow → consume /api/v1/build/{job_id}/events`,
  with one event handler per backend event type.
- **Customization layer** (`src/frontend/src/customization/`) is a set
  of overridable hooks/constants meant for white-labeled forks. If you
  see `custom-X` files, that's the override system.

## Stack & layout

```text
src/frontend/
├── package.json                  React 19, @xyflow/react, Zustand, Tailwind, axios, react-query, ...
├── vite.config.mts          78   Vite config
└── src/
    ├── index.tsx            27   Entry: i18n.load → ReactDOM.render(<App/>)
    ├── App.tsx              22   <Suspense><RouterProvider router={router}/></Suspense>
    ├── routes.tsx          228   All routes — nested, guarded, lazy admin
    ├── pages/                    — top-level page components (one per route)
    │   ├── FlowPage/             — the canvas page (the editor)
    │   ├── MainPage/             — the dashboard (flows/components/folders)
    │   ├── Playground/           — embedded chat preview (lazy)
    │   ├── SettingsPage/         — user / global vars / API keys / shortcuts / MCP
    │   ├── LoginPage / SignUpPage / AdminPage / ViewPage / ...
    ├── stores/                   — Zustand stores (one global slice per concern)
    │   ├── flowStore.ts    1344  — THE canvas state (nodes, edges, run, events)
    │   ├── flowsManagerStore.ts  — list of flows (loaded, current, save state)
    │   ├── typesStore.ts    41   — component type catalog from backend
    │   ├── messagesStore.ts      — chat messages (Playground)
    │   ├── authStore.ts    53    — auth state (token, user data)
    │   ├── alertStore.ts         — toast notifications
    │   ├── darkStore.ts          — dark mode toggle
    │   ├── tweaksStore.ts        — per-run parameter tweaks
    │   ├── globalVariablesStore  — user secrets surfaced in pickers
    │   ├── ... (assistantManager, duration, playground, session, voice, etc.)
    ├── CustomNodes/              — visual rendering of each node type
    │   ├── GenericNode/    708   — the default node (any Component)
    │   └── NoteNode/             — annotation/comment nodes
    ├── CustomEdges/              — edge styling/handles
    ├── controllers/
    │   ├── API/api.tsx           — configured axios instance + interceptors
    │   ├── API/queries/          — react-query hooks, grouped by resource
    │   └── utils/                — query helpers
    ├── components/               — shared UI components (buttons, modals, forms, ...)
    ├── modals/                   — overlay/dialog components
    ├── icons/                    — custom icons (registered for component .icon)
    ├── customization/            — override layer (see below)
    ├── contexts/                 — small provider components
    ├── hooks/                    — generic reusable hooks
    ├── utils/                    — pure utilities
    │   ├── buildUtils.ts         — the run/build/SSE consumer
    │   ├── reactflowUtils.ts     — graph helpers, type generators
    │   └── ...
    ├── i18n.ts / locales/        — i18next + per-language JSON
    ├── constants/                — enums (BuildStatus, EventDeliveryType, ...)
    └── style/                    — Tailwind CSS layers
```

## App entry

`src/index.tsx` (27 lines):

```tsx
loadLanguage(detectedLang).then(() => {
  ReactDOM.createRoot(document.getElementById("root")).render(<App />);
  reportWebVitals();
});
```

`src/App.tsx` (22 lines) just provides the router and toggles a `dark`
class on `<body>` based on `darkStore`.

The real entry point of any feature is **`src/routes.tsx`**.

## Routes

`src/routes.tsx:53`. A `createBrowserRouter` with deeply-nested
`<Route>`s. Two top-level branches:

1. **`/playground/:id/`** — public Playground for a flow. Auth-gated
   per-flow via `<PlaygroundAuthGate>`.
2. **Everything else** — wrapped in `<ContextWrapper>` (provider
   composition), then `<AppInitPage>` → `<AppWrapperPage>` →
   `<ProtectedRoute>` → `<AppAuthenticatedPage>` → ...

Inside the authenticated tree:

| Route | Page |
|---|---|
| `/` (default) | redirects to `/flows` |
| `/flows`, `/components`, `/all`, `/mcp` | `<HomePage type="..." />` (the dashboard) |
| `/flow/:id` | `<FlowPage />` — **the canvas editor** |
| `/flow/:id/view` | `<ViewPage />` — read-only view of a flow |
| `/settings/...` | nested settings pages |
| `/admin` | `<AdminPage />` (lazy, superuser-gated) |
| `/login`, `/signup`, `/login/admin` | login forms (`<ProtectedLoginRoute>` redirects authed users away) |

### The auth guards

- **`<ProtectedRoute>`** — requires authenticated; redirects to `/login`.
- **`<ProtectedLoginRoute>`** — requires *not* authenticated;
  redirects to `/` if already logged in.
- **`<ProtectedAdminRoute>`** — requires `isAdmin`.
- **`<AuthSettingsGuard>`** — gates settings tabs that require fresh
  auth.
- **`<PlaygroundAuthGate>`** — auth or public-flow access.

All of these read from `authStore` (Zustand).

### Feature flags + customization

`src/customization/feature-flags.ts` exports booleans like
`ENABLE_FILE_MANAGEMENT`, `ENABLE_KNOWLEDGE_BASES`, `ENABLE_CUSTOM_PARAM`.
These are **build-time** flags (compiled into the bundle), distinct
from the backend's runtime `FEATURE_FLAGS`. They're how you ship a
white-labeled fork that hides certain features in the UI.

`src/customization/utils/custom-routes-store.tsx` and
`custom-routes-store-pages.tsx` are extension points where a fork can
inject extra routes without forking `routes.tsx`.

## State — the Zustand stores

Zustand is a tiny store library. Each store is a `create<Type>(set,
get) => state)` call with both state and actions in one object.
Components subscribe via selectors:

```tsx
const nodes = useFlowStore((state) => state.nodes);
const setNodes = useFlowStore((state) => state.setNodes);
```

Selectors are picked one-at-a-time so React only re-renders when *that
slice* changes. This pattern is everywhere in the app.

### `flowStore.ts` — 1344 lines, the canvas brain

The largest single store. Owns:

| Slice | What it holds |
|---|---|
| `nodes`, `edges` | The xyflow graph being edited (in canvas coordinates). |
| `currentFlow`, `currentFlowId` | The open flow's metadata. |
| `isBuilding`, `buildController`, `flowBuildStatus` | Run state. |
| `inputs`, `outputs` | Detected I/O components for the current flow. |
| `dismissedNodes`, `dismissedNodesLegacy` | "Don't show again" persistence (localStorage-backed). |
| `reactFlowInstance` | Reference to xyflow's API for fitView/etc. |
| Build event side-effects: `setNode(...)`, validation flags, brokenEdges. |

Key actions:

- **`onNodesChange(changes)` / `onEdgesChange(changes)`** — wires xyflow's
  built-in change handlers. Just delegates to xyflow's
  `applyNodeChanges` and writes the new array back.
- **`onConnect(connection)`** — when a user drags an edge from one
  handle to another. Validates type compatibility, then writes the new
  edge.
- **`setNodes(change)` / `setEdges(change)`** — accept either an array
  or an updater function (Zustand pattern). Both call `cleanEdges` to
  drop edges whose source/target no longer exists.
- **`buildFlow({ ... })`** — the run trigger; covered below.
- **`stopBuilding()`** — aborts an in-flight build via
  `buildController.abort()`.

`updateCurrentFlow({ nodes, edges })` is called on every persistent
change to keep `flowsManagerStore` in sync; that store is what knows
"this flow has unsaved changes" and triggers auto-save.

### `flowsManagerStore.ts` — flow CRUD

Smaller (147 lines). Knows the **list** of flows you have, which one
is current, autosave debouncing, and the recent-flows list. Talks to
the backend via the `flows` query group.

### `typesStore.ts` — the component type catalog

Tiny (41 lines). On app init, the frontend hits
`GET /api/v1/all` (`endpoints.py:104`) and the backend returns
**every component's serialized template** (the same dict that
`Component.to_frontend_node()` produces in Module 3, batched for all
known types). The store flattens that into:

- `data: { category: { ComponentName: NodeTemplate, ... }, ... }` —
  the raw catalog.
- `types: { ComponentName: "category", ... }` — flat lookup.
- `templates: { ComponentName: NodeTemplate, ... }` — flat templates.
- `ComponentFields` — set of field names that are credentials/secrets.

Every node on the canvas reads its base template from `typesStore` to
know what handles to draw.

### `authStore.ts` — login state

53 lines. Holds `isAuthenticated`, `isAdmin`, `accessToken`,
`userData`, `apiKey`, `autoLogin`. State is **not** initialized from a
cookie read because cookies are HttpOnly — you have to call
`/api/v1/users/whoami` to learn whether you're logged in. The
`logout` action wipes localStorage tokens and clears the store.

The complementary cookie names (`LANGFLOW_ACCESS_TOKEN`,
`LANGFLOW_REFRESH_TOKEN`, `LANGFLOW_API_TOKEN`) are constants from
`constants/constants.ts`.

### Other stores worth knowing

- **`messagesStore`** — Playground chat messages, organized by session.
- **`alertStore`** — toast notifications. Most error paths call
  `useAlertStore.getState().setErrorData(...)`.
- **`darkStore`** — dark mode toggle, persisted in localStorage.
- **`tweaksStore`** — per-run parameter overrides surfaced in the
  Playground for "let me tweak this without saving."
- **`globalVariablesStore`** — fetched user secrets, surfaced in
  variable pickers.
- **`utilityStore`, `versionPreviewStore`, `assistantManagerStore`,
  `voiceStore`, `playgroundStore`, `sessionManagerStore`** — feature-
  specific state islands, each maps cleanly to one feature.

## API access

### Layer 1: the configured axios instance

`controllers/API/api.tsx:25`:

```tsx
const api: AxiosInstance = axios.create({
  baseURL: baseURL,                    // from customization/constants
  withCredentials: getAxiosWithCredentials(),
});
```

Two interceptors:

- **Response interceptor** — handles 401/403, attempts token refresh,
  redirects to login if refresh fails. Tracks `authenticationErrorCount`
  in `authStore` to detect refresh loops.
- **Request interceptor** — injects `X-API-KEY` if the user has set
  one, plus correlation headers.

This is the **only** axios instance in the app. Using it ensures every
request goes through auth handling.

### Layer 2: react-query hooks

`controllers/API/queries/<resource>/use-<verb>-<entity>.ts`. Resources:

```text
agentic, api-keys, assistant, auth, _builds, config,
deployment-provider-accounts, deployments, file-management,
files, flow-version, flows, folders, health, knowledge-bases,
mcp, messages, models, nodes, registration, store, traces,
transactions, variables, version, vertex, voice
```

Each file is a small wrapper around `useQuery` or `useMutation` that
calls `api.get/post/...` with the right path and types. Components
import these hooks directly:

```tsx
const { data: flows, isLoading } = useGetFlows();
const createFlowMutation = usePostAddFlow();
```

This is the right place to look for "what API call does the
'duplicate flow' button make?" — find the mutation hook used by the
button, follow it to the URL.

### Layer 3: streaming requests

The `/api/v1/build/{job_id}/events` endpoint (Module 5) is SSE, not
JSON, so axios isn't a good fit. The frontend uses
**`performStreamingRequest`** (`controllers/API/api.tsx`) — a
fetch-based helper that returns an `AbortController` and a callback
chain you wire to event types.

`utils/buildUtils.ts:295` and `:390` are where this is invoked:

```tsx
return performStreamingRequest({
  method: "GET",
  url: customEventsUrl(jobId),
  onMessage: (event) => { ... handleEvent(event) ... },
  onError: ...,
  signal: abortController.signal,
});
```

## The canvas — `<FlowPage>`

`src/pages/FlowPage/index.tsx`. A wrapper around xyflow's `<ReactFlow>`
that:

1. Reads `nodes` and `edges` from `flowStore` and passes them to
   `<ReactFlow>`.
2. Wires `onNodesChange`, `onEdgesChange`, `onConnect` to flowStore
   actions.
3. Defines `nodeTypes={{ genericNode: GenericNode, ... }}` and
   `edgeTypes` so xyflow knows how to render each type.
4. Mounts side panels: sidebar (`<FlowSidebarComponent>`), header
   toolbar, message panel, etc.

The xyflow config is in `flow_constants.tsx`.

### `<GenericNode>` — how a component is drawn

`src/CustomNodes/GenericNode/index.tsx` (708 lines). Every component
on the canvas is rendered through this one component (special node
types like notes use their own).

Responsibilities:

- Render header (name, icon, status badge, toolbar).
- Render input handles (`<RenderInputParameters>`) — one per input,
  drawn from the component's template (typesStore) merged with
  current values (flowStore).
- Render output handles (`<NodeOutputs>`) — one per output, with type
  info for connection compatibility.
- Show validation state (`useBuildStatus` hook) — green if successfully
  built, red if errored, etc.
- Wire the toolbar (`<NodeToolbarComponent>`) for duplicate, delete,
  save-as-component, edit-code, etc.
- Modal triggers — update component, edit code, view logs.

The 700-line size is mostly UI plumbing; the actual data flow is
**typesStore.templates[type] (the template) + flowStore.nodes[id].data
(the current values) → form fields → flowStore.setNodes on change**.

### `processNodeAdvancedFields` and friends

Components have advanced/dynamic inputs that react to other inputs
(e.g. selecting a model in a dropdown changes which params show up).
`processNodeAdvancedFields` (`CustomNodes/helpers/`) re-derives the
visible fields whenever values change. The backend's
`real_time_refresh: true` flag on an input (Module 3) is what triggers
a server round-trip via
`POST /api/v1/custom_component/update` to recompute the template.

## How "Run" actually works on the canvas

The user clicks Play. Here's the trace:

1. **`flowStore.buildFlow(params)`** is called from
   `<FlowToolbar>`. It:
   - Sets `isBuilding = true`, `flowBuildStatus = "BUILDING"`.
   - Persists pending changes (auto-save).
   - Calls **`buildFlowVerticesWithFallback`** in `utils/buildUtils.ts`.

2. **`buildFlowVerticesWithFallback`** picks an event-delivery
   strategy from `EventDeliveryType` (`STREAMING` / `POLLING` /
   `DIRECT`) and calls the backend:

   - `POST /api/v1/build/{flow_id}/flow` with `{inputs, data, files,
     stop_component_id, start_component_id, event_delivery}` →
     returns `{job_id}`.
   - Then either:
     - **STREAMING**: `performStreamingRequest({url:
       /api/v1/build/{job_id}/events})` and consume SSE.
     - **POLLING**: `customPollBuildEvents` repeatedly hits the events
       endpoint with `event_delivery=POLLING`.
     - **DIRECT**: piggyback events on the original POST response.

3. **Per-event handling** — each backend event (`build_start`,
   `end_vertex`, `add_message`, `token`, `end`, `error`,
   `build_end`, ...) maps to a state mutation:

   - `build_start` → mark vertex `BUILDING`.
   - `end_vertex` → store its `VertexBuildTypeAPI` result into
     `flowStore.flowBuildResults`, mark `BUILT` or `ERROR`, fire
     `onBuildUpdate`.
   - `add_message` → push to `messagesStore`.
   - `token` → append to the streaming chat message
     (`messagesStore.appendStreamingToken`).
   - `end` → `flowBuildStatus = "BUILT"`, `isBuilding = false`.
   - `error` → propagate through `onBuildError`, alert.

   The handlers live in
   `components/core/playgroundComponent/chat-view/utils/message-event-handler.ts`
   for chat events and inline in `buildUtils.ts` for vertex events.

4. **Batching** (`BATCHABLE_EVENTS` set, `BATCH_YIELD_MS = 50`):
   `end_vertex`, `build_start`, `build_end` are batched together so
   React 18 commits all their Zustand updates in one render. Without
   this, a 50-vertex flow would re-render 150+ times during a build.

The canvas reflects each event in real time — vertex pulses, edge
glows, output value badges update, chat tokens stream into the
Playground.

## Custom icons — how a component's `icon` value is resolved

(Frontmatter from `AGENTS.md`.)

In a Component (Module 3), you set `icon = "MyIcon"`. The frontend's
icon registry (`src/icons/`) is:

```text
src/frontend/src/icons/
├── lazyIconImports.ts        — keyed dict of dynamic imports
├── MyIcon/
│   ├── index.ts              — exports a forwardRef'd SVG component
│   └── MyIcon.tsx
└── ...
```

`lazyIconImports.ts` is what `<NodeIcon>` consults:

```tsx
const ImportedIcon = lazy(lazyIconImports[iconName]);
```

If a name doesn't match anything in the registry, it falls back to a
**Lucide icon** of the same name. So `icon = "merge"` works without
any frontend change because Lucide ships a `Merge` icon.

To add a custom icon:

1. Create `src/frontend/src/icons/<Name>/<Name>.tsx`,
   `forwardRef`, accept `isDark` prop.
2. Re-export from `index.ts`.
3. Add an entry to `lazyIconImports.ts`.
4. Reference `icon = "<Name>"` from the Python component.

## i18n

`src/i18n.ts` configures i18next, `src/locales/*` has per-language
JSON files. `loadLanguage` (called from `index.tsx`) lazy-loads the
right namespace before the React tree mounts. Use
`const { t } = useTranslation()` then `t("path.to.key")` in any
component.

## The customization layer

`src/customization/` is the override system. Three patterns:

### Constants

`src/customization/constants.ts` exports `baseURL`,
`HEADER_TITLE`, etc. Forks override these to point to a different
backend or rebrand.

### Component overrides

`src/customization/components/custom-X.tsx` — every customizable
component is imported via `customization`, so a fork can swap the
implementation. `index.tsx` even imports `App` itself from
`customization/custom-App.tsx`.

### Utility overrides

`src/customization/utils/custom-buildUtils.ts`, etc. — small
functions a fork might need to override (URLs, error transforms,
fetch credentials).

For internal work, **don't add new code under `customization/`**
unless you really do mean "this is overridable." It's an extension
mechanism, not a junk drawer.

## Build & dev

```bash
make frontend           # vite dev server on :3000 (proxies /api to :7860)
make test_frontend      # jest unit tests
make tests_frontend     # playwright e2e tests
make format_frontend    # biome format
```

`vite.config.mts` sets up the dev proxy and bundle splitting. The
build artifact is copied into the langflow Python package so
`setup_static_files` (Module 1) can mount it at `/`.

## What's safe to touch

### Safe

- Adding a custom icon.
- Adding a new react-query hook for an existing endpoint.
- Adding a new Zustand store for an isolated feature.
- Adding a route under `/settings/`.
- Adding a UI affordance in `<GenericNode>` — wrap it in a feature
  flag so forks can disable it.

### Risky

| Change | Why |
|---|---|
| Editing `flowStore` directly | Many components subscribe to its slices; every action is consumed somewhere. Profile re-renders before/after. |
| Editing `buildUtils.ts` event handling | Race conditions hide here — out-of-order events, abort during stream. |
| Changing the shape of `NodeDataType` | typesStore + GenericNode + every input renderer assume it. |
| Renaming Zustand actions | Hard to find all subscribers — TypeScript helps but there are dynamic paths. |
| Bypassing `customization/` for things that *should* be overridable | Forks have to re-fork; merge conflicts compound. |

### Footgun — Zustand selector identity

```tsx
const { nodes, edges } = useFlowStore(state => ({
  nodes: state.nodes,
  edges: state.edges,
}));
```

This re-renders on **every** flowStore update because the object
literal is a new reference. Use `useShallow` (already in use across
the codebase) or pick slices one at a time:

```tsx
const nodes = useFlowStore((s) => s.nodes);
const edges = useFlowStore((s) => s.edges);
// or
const { nodes, edges } = useFlowStore(useShallow(s => ({ nodes: s.nodes, edges: s.edges })));
```

### Footgun — `onNodesChange` vs `setNodes`

xyflow's `applyNodeChanges` only handles xyflow-shaped changes
(position, selection, dimensions). If you mutate `nodes[i].data`
directly through the store, xyflow won't see it. Use `setNodes` for
data mutations, `onNodesChange` only as the xyflow callback.

### Footgun — feature flags in `customization/`

These are **build-time** booleans baked into the bundle. Setting one
to `false` doesn't disable the route on a running server — you have
to rebuild the frontend. The backend's runtime FEATURE_FLAGS (Module
5) are different.

## Reading guide

1. `src/routes.tsx` end-to-end — the table of contents.
2. `src/stores/flowStore.ts` — start at the state slice, then read
   `buildFlow`, then `onConnect`, then the rest. ~30 minutes.
3. `src/utils/buildUtils.ts` (especially `buildFlowVerticesWithFallback`)
   — the one place that owns the run lifecycle on the FE side.
4. `src/CustomNodes/GenericNode/index.tsx` — how a component is drawn.
   Skip the toolbar plumbing; focus on how it consumes typesStore +
   flowStore.
5. `src/controllers/API/api.tsx` — the axios setup and interceptors.

After this, "where in the FE does X live?" should point you to a
store, a route, a query hook, or `<GenericNode>` — and that's almost
always enough.
