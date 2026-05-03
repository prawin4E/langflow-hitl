"""Unit tests for HumanInputComponent.

These exercise the component in isolation — no graph engine, no full server
— by stubbing the vertex (so `self.graph` resolves) and the event manager.
End-to-end behavior with a real graph is covered by the integration tests.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from lfx.components.input_output import HumanInputComponent
from lfx.events.event_manager import create_default_event_manager
from lfx.schema.message import Message


# Shared helpers ---------------------------------------------------------------

@pytest.fixture
def factories_registered():
    """Register HumanInputServiceFactory once per test module session."""
    from langflow.services.utils import register_all_service_factories

    register_all_service_factories()


@pytest.fixture
def event_manager_with_queue():
    queue: asyncio.Queue = asyncio.Queue()
    em = create_default_event_manager(queue=queue)
    return em, queue


def _stub_graph(user_id):
    g = MagicMock()
    g.flow_id = "flow-x"
    g._run_id = "run-y"
    g.user_id = str(user_id)
    g.session_id = "session-z"
    return g


def _wire(component, event_manager, user_id):
    """Mimic Vertex._build wiring: set event_manager + a vertex with a graph."""
    component.set_event_manager(event_manager)
    component._vertex = MagicMock(graph=_stub_graph(user_id), outputs=[])


async def _read_event(queue: asyncio.Queue, timeout: float = 2.0) -> dict:
    _, body, _ = await asyncio.wait_for(queue.get(), timeout=timeout)
    return json.loads(body)


# Preconditions ----------------------------------------------------------------

class TestPreconditions:
    async def test_no_service_raises_runtime_error(self, event_manager_with_queue):
        # NOTE: factories_registered fixture intentionally NOT requested.
        em, _ = event_manager_with_queue
        user = uuid4()
        comp = HumanInputComponent(prompt="Approve?", _user_id=str(user))
        _wire(comp, em, user)

        with pytest.raises(RuntimeError, match="HUMAN_INPUT_SERVICE"):
            await comp.ask()

    async def test_no_event_manager_raises_runtime_error(self, factories_registered):
        user = uuid4()
        comp = HumanInputComponent(prompt="?", _user_id=str(user))
        # vertex wired but event manager intentionally NOT
        comp._vertex = MagicMock(graph=_stub_graph(user), outputs=[])

        with pytest.raises(RuntimeError, match="EventManager"):
            await comp.ask()

    async def test_missing_user_raises_runtime_error(
        self, factories_registered, event_manager_with_queue
    ):
        em, _ = event_manager_with_queue
        comp = HumanInputComponent(prompt="?")
        comp.set_event_manager(em)
        comp._vertex = MagicMock(graph=_stub_graph(""), outputs=[])  # blank user_id

        with pytest.raises(RuntimeError, match="authenticated user"):
            await comp.ask()


# Happy paths ------------------------------------------------------------------

class TestHappyPath:
    async def test_text_response(self, factories_registered, event_manager_with_queue):
        em, queue = event_manager_with_queue
        from langflow.services.deps import get_human_input_service

        svc = get_human_input_service()
        user = uuid4()
        comp = HumanInputComponent(prompt="Type an answer", timeout_seconds=5,
                                   _user_id=str(user))
        _wire(comp, em, user)

        ask_task = asyncio.create_task(comp.ask())
        required = await _read_event(queue)
        assert required["event"] == "human_input_required"
        assert required["data"]["response_kind"] == "text"
        assert required["data"]["prompt"] == "Type an answer"

        await svc.submit(required["data"]["token"], "hello world",
                         submitting_user_id=user)
        msg = await asyncio.wait_for(ask_task, timeout=2)

        assert isinstance(msg, Message)
        assert msg.text == "hello world"

        received = await _read_event(queue)
        assert received["event"] == "human_input_received"
        assert received["data"]["timed_out"] is False
        assert received["data"]["value"] == "hello world"

    async def test_approve_deny_response_kind_propagates(
        self, factories_registered, event_manager_with_queue
    ):
        em, queue = event_manager_with_queue
        from langflow.services.deps import get_human_input_service

        svc = get_human_input_service()
        user = uuid4()
        comp = HumanInputComponent(prompt="Approve?", response_kind="approve_deny",
                                   timeout_seconds=5, _user_id=str(user))
        _wire(comp, em, user)

        ask_task = asyncio.create_task(comp.ask())
        required = await _read_event(queue)
        assert required["data"]["response_kind"] == "approve_deny"

        await svc.submit(required["data"]["token"], "approved",
                         submitting_user_id=user)
        msg = await asyncio.wait_for(ask_task, timeout=2)
        assert msg.text == "approved"


# Timeouts ---------------------------------------------------------------------

class TestTimeout:
    async def test_timeout_with_default_returns_default_message(
        self, factories_registered, event_manager_with_queue
    ):
        em, queue = event_manager_with_queue
        user = uuid4()
        comp = HumanInputComponent(prompt="?", timeout_seconds=0.1,
                                   default_on_timeout="auto-deny",
                                   _user_id=str(user))
        _wire(comp, em, user)

        msg = await asyncio.wait_for(comp.ask(), timeout=2)
        assert msg.text == "auto-deny"

        # Both events must have fired: required + received(timed_out=True).
        await _read_event(queue)  # human_input_required
        received = await _read_event(queue)
        assert received["event"] == "human_input_received"
        assert received["data"]["timed_out"] is True

    async def test_timeout_without_default_raises(
        self, factories_registered, event_manager_with_queue
    ):
        em, _ = event_manager_with_queue
        user = uuid4()
        comp = HumanInputComponent(prompt="?", timeout_seconds=0.1,
                                   _user_id=str(user))
        _wire(comp, em, user)

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(comp.ask(), timeout=2)


# Cancellation -----------------------------------------------------------------

class TestCancellation:
    async def test_cancellation_unregisters_entry(
        self, factories_registered, event_manager_with_queue
    ):
        """Tab close (RequestCancelledMiddleware → task.cancel()) must clean up."""
        em, queue = event_manager_with_queue
        from langflow.services.deps import get_human_input_service

        svc = get_human_input_service()
        user = uuid4()
        comp = HumanInputComponent(prompt="?", timeout_seconds=10,
                                   _user_id=str(user))
        _wire(comp, em, user)

        before = len(svc._pending)  # noqa: SLF001
        ask_task = asyncio.create_task(comp.ask())
        await _read_event(queue)  # ensure the task is mid-await
        during = len(svc._pending)  # noqa: SLF001

        ask_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await ask_task

        after = len(svc._pending)  # noqa: SLF001
        assert during == before + 1
        assert after == before
