"""Unit tests for HumanInputService — the in-memory pause/resume registry."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from langflow.services.human_input.service import (
    HumanInputAlreadySubmittedError,
    HumanInputOwnerMismatchError,
    HumanInputService,
    HumanInputTokenExpiredError,
    HumanInputTokenNotFoundError,
    PendingHumanInput,
)


@pytest.fixture
def svc():
    return HumanInputService()


def _kwargs(owner=None, *, timeout_seconds=5):
    return {
        "owner_user_id": owner or uuid4(),
        "flow_id": "flow-x",
        "run_id": "run-y",
        "vertex_id": "HumanInput-Z",
        "prompt": "?",
        "response_kind": "text",
        "timeout_seconds": timeout_seconds,
    }


class TestRegistration:
    async def test_register_returns_entry_with_unique_token(self, svc: HumanInputService):
        owner = uuid4()
        e1 = await svc.register_pending(**_kwargs(owner))
        e2 = await svc.register_pending(**_kwargs(owner))

        assert isinstance(e1, PendingHumanInput)
        assert e1.token != e2.token
        assert len(e1.token) == 21  # nanoid default length

    async def test_register_sets_expires_at_in_future(self, svc: HumanInputService):
        entry = await svc.register_pending(**_kwargs(timeout_seconds=10))
        assert entry.expires_at > entry.created_at
        assert (entry.expires_at - entry.created_at).total_seconds() == pytest.approx(10, abs=0.5)

    async def test_register_event_starts_unset(self, svc: HumanInputService):
        entry = await svc.register_pending(**_kwargs())
        assert not entry.event.is_set()


class TestSubmit:
    async def test_submit_happy_path(self, svc: HumanInputService):
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner))

        result = await svc.submit(entry.token, "approved", submitting_user_id=owner)

        assert result.value == "approved"
        assert result.submitted is True
        assert result.submitting_user_id == owner
        assert entry.event.is_set()

    async def test_submit_is_single_use(self, svc: HumanInputService):
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner))
        await svc.submit(entry.token, "first", submitting_user_id=owner)

        # Token gone after first submit, so second is "not found" not "already submitted"
        with pytest.raises(HumanInputTokenNotFoundError):
            await svc.submit(entry.token, "second", submitting_user_id=owner)
        assert await svc.get_pending(entry.token) is None

    async def test_submit_unknown_token_raises(self, svc: HumanInputService):
        with pytest.raises(HumanInputTokenNotFoundError):
            await svc.submit("does-not-exist", "x", submitting_user_id=uuid4())

    async def test_submit_owner_mismatch_raises_and_keeps_entry(self, svc: HumanInputService):
        owner = uuid4()
        other = uuid4()
        entry = await svc.register_pending(**_kwargs(owner))

        with pytest.raises(HumanInputOwnerMismatchError):
            await svc.submit(entry.token, "x", submitting_user_id=other)

        # Rejection must NOT consume the entry — the rightful owner can still submit.
        assert await svc.get_pending(entry.token) is not None
        result = await svc.submit(entry.token, "ok", submitting_user_id=owner)
        assert result.value == "ok"

    async def test_submit_expired_raises(self, svc: HumanInputService):
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner, timeout_seconds=0.05))
        await asyncio.sleep(0.1)

        with pytest.raises(HumanInputTokenExpiredError):
            await svc.submit(entry.token, "late", submitting_user_id=owner)
        # Expired entries are also popped on the failed submit (saves cleanup work).
        assert await svc.get_pending(entry.token) is None

    async def test_submit_event_unblocks_waiter(self, svc: HumanInputService):
        """The asyncio.Event is the whole point — verify a waiter actually unblocks."""
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner))

        waiter = asyncio.create_task(entry.event.wait())
        await asyncio.sleep(0.01)
        assert not waiter.done()

        await svc.submit(entry.token, "go", submitting_user_id=owner)
        await asyncio.wait_for(waiter, timeout=1)


class TestUnregisterAndCleanup:
    async def test_unregister_is_idempotent(self, svc: HumanInputService):
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner))

        await svc.unregister(entry.token)
        await svc.unregister(entry.token)         # second call is a no-op
        await svc.unregister("never-existed")     # missing token is a no-op

    async def test_cleanup_expired_removes_only_expired(self, svc: HumanInputService):
        owner = uuid4()
        e_short = await svc.register_pending(**_kwargs(owner, timeout_seconds=0.05))
        e_long = await svc.register_pending(**_kwargs(owner, timeout_seconds=10))
        await asyncio.sleep(0.1)

        swept = await svc.cleanup_expired()

        assert swept == 1
        assert await svc.get_pending(e_short.token) is None
        assert await svc.get_pending(e_long.token) is not None

    async def test_cleanup_does_not_set_events(self, svc: HumanInputService):
        """Cleanup must not fire events — components handle their own timeouts."""
        owner = uuid4()
        entry = await svc.register_pending(**_kwargs(owner, timeout_seconds=0.05))
        await asyncio.sleep(0.1)
        await svc.cleanup_expired()
        assert not entry.event.is_set()

    async def test_teardown_clears_registry(self, svc: HumanInputService):
        owner = uuid4()
        await svc.register_pending(**_kwargs(owner))
        await svc.register_pending(**_kwargs(owner))

        await svc.teardown()

        # _pending is private but inspecting it here is intentional — we want
        # to confirm teardown actually drops everything.
        assert len(svc._pending) == 0  # noqa: SLF001
