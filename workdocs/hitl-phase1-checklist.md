# HITL Phase 1 — implementation checklist

**Status:** shipped (Phase 1) — see [hitl-onboarding.md](./hitl-onboarding.md) for the postmortem
**Last updated:** 2026-05-03
**Plan:** [hitl-user-at-canvas.md](./hitl-user-at-canvas.md)

Persistent copy of the task list (in-conversation tasks expire). Tick
items as you finish; keep the conversation `TaskList` in sync.

## Decisions (settle before coding)

- [ ] **D1** Response kinds: `text` + `approve_deny` (skip `choice`).
- [ ] **D2** Default timeout: `300s`. Confirm gunicorn `--timeout` ≥ 300.
- [ ] **D3** Storage backend: in-memory dict. Document `--workers 1` requirement.
- [ ] **D4** Public flow policy: reject human input on `AccessTypeEnum.PUBLIC`.

## Backend

### Services & schema

- [ ] **B1** Add `HUMAN_INPUT_SERVICE` to `ServiceType` (both `lfx/services/schema.py` and `langflow/services/schema.py`).
- [ ] **B1** Add `get_human_input_service()` to `langflow/services/deps.py`.
- [ ] **B2** Create `services/human_input/{__init__.py, service.py, factory.py}`.
- [ ] **B2** Implement `HumanInputService.register_pending(token, ...)` — returns `asyncio.Event`.
- [ ] **B2** Implement `HumanInputService.submit(token, value, submitting_user_id)` — validates owner, sets event.
- [ ] **B2** Implement `HumanInputService.cleanup_expired()` — sweeps stale entries.
- [ ] **B2** Implement `HumanInputService.get_pending(token)` — diagnostics.

### Events

- [ ] **B3** Register `on_human_input_required` (event type `"human_input_required"`) in **both** pre-baked managers in `lfx/events/event_manager.py`.
- [ ] **B3** Register `on_human_input_received` (event type `"human_input_received"`) in **both** pre-baked managers.

### Component

- [ ] **B4** Create `lfx/components/input_output/human_input.py` with `HumanInputComponent(Component)`.
- [ ] **B4** Inputs: `prompt` (required), `response_kind` (`text|approve_deny`), `timeout_seconds` (default 300), `default_on_timeout`.
- [ ] **B4** Output: `response: Message` via method `ask`.
- [ ] **B4** `ask()`: register pending, emit `on_human_input_required`, await event, return `Message(text=value)`.
- [ ] **B4** Handle `asyncio.CancelledError` → unregister cleanly + re-raise.
- [ ] **B4** Handle `asyncio.TimeoutError` → return default or raise per config.
- [ ] **B4** Add to `lfx/components/input_output/__init__.py` alphabetically.
- [ ] **B4** Rebuild the prebuilt component index so production mode picks it up:
      `uv run python scripts/build_component_index.py`. (Dev mode `LFX_DEV=1
      make backend` finds new components without this; plain `make backend`
      reads from `lfx/_assets/component_index.json`.)

### API

- [ ] **B5** Create `api/v1/human_input.py` with router (prefix `/human_input`).
- [ ] **B5** `POST /{token}` body `{value, files?}`, auth `CurrentActiveUser`, owner check, public-flow rejection.
- [ ] **B5** Resolve target run's `EventManager`; call `on_human_input_received`.
- [ ] **B5** `GET /{token}` for diagnostics (pending status, expires_at).
- [ ] **B5** Errors: 404 on unknown/consumed/expired, 403 on owner mismatch.
- [ ] **B5** Wire into `api/v1/__init__.py` exports + `api/router.py` `include_router`.

### Lifespan

- [ ] **B6** Add periodic `cleanup_expired()` task to `main.py:lifespan` (every 30s).
- [ ] **B6** Cancel + await in the `finally:` shutdown block.

### Tests

- [ ] **B7** Unit: token generation; register/submit happy path; timeout returns default; cancellation unregisters; owner mismatch raises.
- [ ] **B7** Integration: drive `/api/v1/build/{flow_id}/flow` with a flow containing HumanInput, fire parallel `POST /api/v1/human_input/{token}`, assert SSE event order: `build_start` → `human_input_required` → `human_input_received` → `end_vertex` → `end`.

## Frontend

### Types & store

- [ ] **F1** Add `BuildStatus.WAITING_FOR_USER` in `constants/enums.ts`.
- [ ] **F2** Add `pendingHumanInputs: Record<string, HumanInputPrompt>` slice to `flowStore.ts`.
- [ ] **F2** Add `setPendingHumanInput`, `clearPendingHumanInput`, `submitHumanInput(token, value)` actions.

### API

- [ ] **F3** Create `controllers/API/queries/human-input/use-post-human-input.ts` (mutation).
- [ ] **F3** On success → `clearPendingHumanInput`. On 404 → alert.
- [ ] **F3** Add `index.ts` re-export.

### Event handling

- [ ] **F4** In `buildUtils.ts`, handle `human_input_required` → `setPendingHumanInput` + vertex status `WAITING_FOR_USER` + push chat-view message.
- [ ] **F4** Handle `human_input_received` → `clearPendingHumanInput` + replace prompt message with user answer.
- [ ] **F4** **Do not** add either to `BATCHABLE_EVENTS` — they're interactive.

### UI

- [ ] **F5** New chat-view message kind `human_input_prompt` in `components/core/playgroundComponent/chat-view/`.
- [ ] **F5** Render prompt label + text input + Send (response_kind `text`).
- [ ] **F5** Render prompt label + Approve/Deny buttons (response_kind `approve_deny`).
- [ ] **F5** Disable controls during pending mutation; surface mutation errors.
- [ ] **F5** Optional: countdown when `expires_at` is near.
- [ ] **F6** `useBuildStatus` recognizes `WAITING_FOR_USER`.
- [ ] **F6** Render amber pulsing badge + "user-check" icon + "Waiting on user" tooltip on vertex.

### E2E

- [ ] **F7** Playwright: minimal flow `ChatInput → HumanInput → ChatOutput`, run, respond via text input, assert completion.
- [ ] **F7** Playwright: same flow with `approve_deny`, click Approve, assert completion.
- [ ] **F7** Playwright: tab close during pause → assert backend cleanup within 30s.

## Docs

- [ ] **Docs** Add HumanInput component page under `docs/` (when to use, response kinds, timeout, single-worker caveat).
- [ ] **Docs** Update `workdocs/hitl-user-at-canvas.md` status → `shipped` with merge commit link.
- [ ] **Docs** Update `workdocs/hitl.md` to add Pattern A.5 (in-process pause, real component) referencing the new component.

## Done definition

- All checkboxes above ticked.
- `make format && make lint && make unit_tests` clean.
- `make tests_frontend` clean.
- A demo flow (ChatInput → HumanInput → ChatOutput) runs end-to-end on
  the canvas with a single gunicorn worker and produces the expected
  ChatOutput message after the user responds.
- Docs page is published.
- Telemetry sanity check: a build-with-pause shows up in the trace
  viewer with the right vertex states.
