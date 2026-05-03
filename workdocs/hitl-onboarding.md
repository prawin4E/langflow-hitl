# HITL onboarding — postmortem & lessons

**Status:** shipped (Phase 1)
**Last updated:** 2026-05-03
**Scope of this doc:** the *experience* of adding HumanInput to this fork —
what we built, what bit us, what we'd do differently next time.

## TL;DR

- **Shipped a working "user-at-canvas" HumanInput component.** A flow can
  pause mid-execution, surface an amber prompt card in the Playground, and
  resume when the user clicks Approve / Deny or types a response.
- **17 work items, ~1 day of focused build.** 16 went smoothly; 1 silent
  bug cost ~30 minutes of production debugging.
- **The single most useful thing we wrote** was the `internals/` reference —
  every module-touch decision pointed back to it.
- **The single most expensive miss** was a third `EventManager` registry
  that bypasses the two we updated in B3. Symptom: build hangs forever.
  Cause: `EventManager.__getattr__` falls through to `noop` for
  unregistered events instead of raising.

## What we built

| Layer | Files touched / created |
|---|---|
| `ServiceType` enum (lfx + langflow) | 2 edits |
| `HumanInputService` + factory + registration | 3 new files, 1 edit |
| Event manager registrations (3 sites!) | 3 edits |
| `HumanInputComponent` + `_dynamic_imports` | 2 new files, 1 edit |
| API endpoint (`POST /api/v1/human_input/{token}`) + GET diagnostics | 1 new file, 2 edits |
| Lifespan cleanup task | 1 edit |
| Backend tests (30 passing, 1.39s) | 4 new test files |
| Frontend `BuildStatus.WAITING_FOR_USER` | 1 edit |
| flowStore slice (`pendingHumanInputs`) | 2 edits |
| react-query mutation hook | 2 new files, 1 edit |
| `buildUtils.ts` SSE event handlers | 1 edit |
| Playground prompt card UI (text + approve_deny) | 1 new file, 1 edit |
| Vertex amber badge + tooltip + border | 4 edits |
| Playwright E2E spec (3 tests, fixme'd pending asset) | 1 new file |

Roughly **9 new source files, 19 edits, 1 new test directory.**

## Timeline

The work proceeded in five compressed phases:

1. **Question → analysis** ([hitl.md](./hitl.md)). User asked "why no
   HITL?" — we mapped the architectural reason (single-shot graph
   engine, no checkpointer), then surveyed achievable patterns
   (multi-turn chat, webhook callback, conditional routing).

2. **Scope → plan** ([hitl-user-at-canvas.md](./hitl-user-at-canvas.md)).
   Picked the "user at canvas" subset — synchronous pause/resume within
   one HTTP request, durable HITL deferred to a Phase 3. Sketched the
   8-module impact.

3. **Decisions → checklist** ([hitl-phase1-checklist.md](./hitl-phase1-checklist.md)).
   17 work items with explicit dependencies. Defaults: text +
   approve_deny, 300s timeout, in-memory storage, public-flow rejected.

4. **Implementation.** D0 → B1 → B2 → B3 → B4 → B5 → B6 → B7 → F1 → F2
   → F3 → F4 → F5 → F6 → F7. Each task small, smoke-testable, and
   passed before moving on.

5. **Production debug → fix.** First end-to-end test in the live
   canvas hung silently. Traced via DevTools EventStream view → SSE
   cuts off after `end_vertex` for ChatInput. Root cause: missed third
   `EventManager` registry. Fix landed as task B3-fix (#25).

## Issues we hit (in order)

### 1. Component not appearing in the sidebar

**Symptom.** Restarted backend, hard-reloaded frontend. New "Human Input"
card not in the **Inputs/Outputs** sidebar group.

**Cause.** Production mode loads components from a prebuilt index file
(`lfx/_assets/component_index.json`). New components are picked up *only*
when running `LFX_DEV=1 make backend` (live walks `lfx.components`) or
when the prebuilt index is regenerated.

**Fix (two paths).**
- Dev: `LFX_DEV=1 make backend` — fastest.
- Production: `uv run python scripts/build_component_index.py` to
  regenerate the index, then plain `make backend` works.

**Cost.** ~10 min. Minor friction, easy fix.

**Why we missed it.** The dev/prod component-discovery distinction is
documented in `AGENTS.md` ("For component development, enable dynamic
loading"), but we forgot during the build phase. Now mentioned in the
B4 row of [hitl-phase1-checklist.md](./hitl-phase1-checklist.md).

### 2. The Prompt input was "locked"

**Symptom.** After connecting `Chat Input.Chat Message → Human Input.Prompt`,
the Prompt field showed a 🔒 icon and "Receiving input" placeholder.
User asked: why is it locked?

**Cause.** Not a bug. Standard langflow behavior: when a handle has an
incoming edge, the literal-value editor is disabled because the value
will come from upstream at run time.

**Cost.** ~5 min of explanation. Documented in the demo recipe.

**Why this surprised us.** The lock icon is unintuitive on first
encounter. Doesn't say "wired up — value will come from the
connection"; it just shows a lock. Worth a UX nit but not in scope.

### 3. **The big one — build hangs forever after ChatInput** ⚠️

**Symptom.** First end-to-end test on the canvas:
- ChatInput ran, emitted `add_message`, fired `end_vertex`.
- HumanInput's per-vertex `build_start` never appeared.
- No error event. SSE stream just stopped flowing.
- User saw "Running... 7.8s" forever; no prompt card.

**Diagnostic path.**
1. Hard-reloaded frontend, cleared Vite cache. No change.
2. Asked user to paste the SSE event stream from DevTools — that's what
   pinpointed the root cause. Events stopped *exactly* after
   `end_vertex(ChatInput)`. No traceback, no `error` event, no
   per-vertex events for HumanInput.
3. Hypothesized: component running but `event_manager.on_human_input_required`
   silently no-op'd, then `await event.wait()` hung.
4. Grep confirmed three `EventManager`-construction sites:
   - `lfx.events.event_manager.create_default_event_manager` ✓ updated in B3
   - `lfx.events.event_manager.create_stream_tokens_event_manager` ✓ updated in B3
   - `langflow.services.job_queue.service:_create_default_event_manager` ✗ **missed in B3**
5. The build endpoint (`/api/v1/build/{flow_id}/flow`) goes through
   `JobQueueService.create_queue` (api/build.py:97), which uses the
   third constructor. **None of B3's registrations applied.**

**Root cause.** `EventManager.__getattr__` returns `self.events.get(name, self.noop)`.
For an unregistered event name, calling `manager.on_my_event(data=...)`
silently runs the `noop` callback. **No exception, no log.** The
component then proceeded to `await asyncio.wait_for(entry.event.wait(), timeout=300)`
and would have eventually raised `TimeoutError` after 5 minutes — which
the user (correctly) didn't wait around for.

**Fix.** Added the two events to the third registry list with a
`# MUST stay in sync with` comment cross-referencing the lfx side, and
mirrored the comment back into the lfx file. ([service.py:362](../src/backend/base/langflow/services/job_queue/service.py))

**Cost.** ~30 minutes of debug + chat round-trips. Saved as a
[memory note](/Users/pravinkumar/.claude/projects/-Users-pravinkumar-Documents-res-langflow/memory/feedback_eventmanager_three_registries.md)
so future me doesn't repeat it.

**Why we missed it in tests.** Backend test B7 mocked the event manager
directly using `create_default_event_manager`, which had been correctly
updated. **An integration test that drove `/api/v1/build/{flow_id}/flow`
with a real flow would have caught this on the first run.** The
workdoc explicitly deferred that integration test (workdoc §"What's
deliberately deferred"). With hindsight that was the wrong call —
defer the *Playwright* tests, but not the build-endpoint integration
tests.

### 4. Read-tracker friction (tooling only)

**Symptom.** Several `Edit` tool calls failed with "File has not been
read yet" — even though I'd just read the file in the same turn or a
recent turn.

**Cost.** A few extra Read calls per turn. Negligible.

**Why it happened.** The tool's read-tracker resets between turns. Any
file edited mid-turn gets remembered, but a stale tracker on turn
boundary failed harmlessly.

**Lesson.** When making multiple edits to the same file across turns,
re-Read at the top of the turn before edits. Cheap insurance.

## Lessons (ranked by leverage)

### 1. **For any multi-registry concept, grep ALL sites before editing.**

The big bug came from updating 2 of 3 places. **Concrete heuristic:**
when adding to a registry-style data structure (a list of event names,
a `_dynamic_imports` dict, a service factory list), run

```bash
grep -rln "register_event\|EventManager(" src/
grep -rln "_create_default_event_manager\|_dynamic_imports" src/
```

…to find every site that builds the same kind of registry. The 3-second
cost prevents the 30-minute debug.

### 2. **`EventManager.__getattr__` noop fallback is a silent-failure footgun.**

Calling `manager.on_unregistered_event(...)` no-ops with no warning. For
a debugging convenience it's cheap; for production correctness it's
dangerous. If we ever own this code path, an opt-in `strict_events=True`
constructor flag that raises on unknown events would catch this kind of
bug at first use. (Not worth a fork; mention to upstream.)

### 3. **Integration tests at the canvas-build layer are non-optional.**

The 30 unit tests in B7 confirmed the component, service, and endpoint
worked in isolation. They could not have caught the registry bug — that
bug only manifested in the path `/build → JobQueueService → EventManager
→ component`. Going forward: any feature that touches SSE events should
include at least one test that drives the build endpoint with a real
flow JSON and asserts the expected event shape on the wire.

### 4. **Read-time `internals/` was the highest-leverage doc.**

Every "where does X live?" question during implementation was answered
by `internals/`. The 8 module docs + 2 reference docs paid for themselves
several times over. Worth keeping current as the codebase evolves.

### 5. **Dev mode (`LFX_DEV=1`) vs production index needs prominence.**

The first thing that surprised us was the new component not appearing
in the sidebar. The dev/prod distinction is mentioned in `AGENTS.md`
but easy to forget. Adding a one-liner to the project README ("dev
mode for new components") would save the next person 10 minutes.

### 6. **`test.fixme` is the right marker for "harness ready, prereq missing."**

F7 is fixme'd because it needs a flow JSON asset that can only be
exported from a running canvas. Marking it `skip` would have hidden
the gap; `fixme` keeps it visible in test reports. Same pattern works
for any "blocked on external prerequisite" test.

## What's still open

| Item | Why it's deferred |
|---|---|
| Phase 1 Docs (#24) — partly. User guide at `docs/components/human-input.md`. | Low priority; the demo recipe in [hitl.md](./hitl.md) covers the basics. |
| F7 Playwright tests — flip from `fixme` to `test`. | Need a saved `human_input_flow.json` asset; build it in the canvas + export. ~5 min when ready. |
| Backend integration test driving `/build/{flow_id}/flow`. | Would have caught the registry bug. Worth adding. |
| Phase 2: Redis-backed `HumanInputService`. | Needed for multi-worker prod. Currently `--workers 1` only. ~3-5 days of work. |
| Phase 3: durable cross-restart pause. | Out of scope for HITL-as-component; needs engine-level checkpointer. ~2-3 weeks. |
| Cancellation/cleanup E2E test (close tab, assert sweep). | Slow + flaky in Playwright; B7 unit test covers the invariant deterministically. |

## How to verify Phase 1 still works (one-shot)

```bash
# Backend tests
uv run pytest \
  src/backend/tests/unit/services/human_input/test_service.py \
  src/backend/tests/unit/components/inputs/test_human_input_component.py \
  src/backend/tests/unit/api/v1/test_human_input.py \
  -v
# Expect: 30 passed in ~1.5s

# Manual end-to-end on the canvas
LFX_DEV=1 LANGFLOW_WORKERS=1 make backend   # one terminal
make frontend                                # another
# Open http://localhost:3000
# Build: ChatInput → HumanInput (response_kind=approve_deny) → ChatOutput
# Send "I need a refund of $200" in Playground
# Click Approve in the amber prompt card
# Expect: ChatOutput renders "approved"; HumanInput vertex flips to BUILT
```

## Decision log (snapshot)

| Decision | Choice | Reasoning |
|---|---|---|
| Component name | `HumanInput` (not `HumanInTheLoop`) | HITL is a *pattern*; this is one *primitive*. Reserve "Human in the Loop" for a future composite. Industry vocabulary uses `human_input` for the primitive (LangChain). |
| Response kinds in v1 | `text` + `approve_deny` only | `choice` adds UI surface for v1 without much new value. |
| Default timeout | 300s (5 min) | Matches typical "user at canvas" attention span; well below default gunicorn worker timeout. |
| Storage | In-memory, single-worker | Keep Phase 1 simple. Redis swap is Phase 2. |
| Public flows | Reject submissions (403) | Trust boundary clarity; revisit when there's a real public-HITL use case. |
| Token format | Random nanoid (21 chars) | Forgery-resistant; entry stores all routing info — no need to encode it in the token. |
| Owner check location | Inside `service.submit()` | Atomic with state mutation; endpoint catches and translates to 403. |
| Cleanup | 30s periodic sweep + per-component on cancel | Components own their own timeouts; sweep is a safety net for crashes. |

## References

- [internals/03-components.md](../internals/03-components.md) — Component framework
- [internals/04-graph.md](../internals/04-graph.md) — Graph engine, vertex lifecycle
- [internals/05-api.md](../internals/05-api.md) — REST/SSE surface, EventManager
- [internals/02-services.md](../internals/02-services.md) — Service registry
- [hitl.md](./hitl.md) — analysis of why no HITL component existed upstream
- [hitl-user-at-canvas.md](./hitl-user-at-canvas.md) — the design proposal
- [hitl-phase1-checklist.md](./hitl-phase1-checklist.md) — the work plan

## Closing note

This was a textbook example of *the bug not in the code you changed*.
B1–B7 + F1–F7 were each individually tested and individually correct.
The system-level failure came from a **registration list I didn't know
existed**. The fix took two minutes; finding it took twenty.

Two takeaways:

1. **Code search first, edit second.** Even when you "know" where a
   thing lives, grep for adjacent definitions. The third `EventManager`
   list would have shown up in a 5-second search.
2. **Silent fallbacks are technical debt.** Every codebase eventually
   pays for a `__getattr__` that returns `noop` instead of raising.
   When you see one, leave a comment about the failure mode.

Phase 1 ships. Phase 2 (Redis) is the natural next step when multi-
worker deployment matters. Phase 3 (durable HITL) is a separate
project that's worth scoping properly before starting.
