"""Unit tests for the human-input REST endpoints.

Exercises the handler functions directly with stubbed FastAPI dependencies
(CurrentActiveUser, DbSession). End-to-end behavior with a real DB and the
SSE event manager is covered by integration tests.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from langflow.api.v1.human_input import (
    HumanInputSubmitRequest,
    get_human_input_status,
    submit_human_input,
)
from langflow.services.database.models.flow.model import AccessTypeEnum, Flow


# Fixtures ---------------------------------------------------------------------

@pytest.fixture
def svc():
    """The shared HumanInputService instance after factory registration."""
    from langflow.services.deps import get_human_input_service
    from langflow.services.utils import register_all_service_factories

    register_all_service_factories()
    return get_human_input_service()


def _user(id_=None):
    u = MagicMock()
    u.id = id_ or uuid4()
    return u


def _session_returning(flow=None):
    """Build a stub DbSession whose .exec(stmt).first() returns ``flow``."""
    s = MagicMock()
    s.exec = AsyncMock(return_value=MagicMock(first=MagicMock(return_value=flow)))
    return s


def _public_flow():
    flow = MagicMock(spec=Flow)
    flow.access_type = AccessTypeEnum.PUBLIC
    return flow


async def _register(svc, owner, *, flow_id=None, timeout=60):
    return await svc.register_pending(
        owner_user_id=owner,
        flow_id=flow_id or str(uuid4()),
        run_id="run-x",
        vertex_id="HumanInput-T",
        prompt="?",
        response_kind="text",
        timeout_seconds=timeout,
    )


# POST /human_input/{token} ---------------------------------------------------

class TestSubmitEndpoint:
    async def test_unknown_token_returns_404(self, svc):
        with pytest.raises(HTTPException) as exc:
            await submit_human_input(
                "no-such-token",
                HumanInputSubmitRequest(value="x"),
                _user(),
                _session_returning(),
            )
        assert exc.value.status_code == 404

    async def test_happy_path(self, svc):
        user = uuid4()
        entry = await _register(svc, user)

        resp = await submit_human_input(
            entry.token,
            HumanInputSubmitRequest(value="approved"),
            _user(user),
            _session_returning(),
        )

        assert resp.token == entry.token
        assert resp.vertex_id == entry.vertex_id
        assert entry.value == "approved"
        assert entry.event.is_set()

    async def test_owner_mismatch_returns_403(self, svc):
        user = uuid4()
        entry = await _register(svc, user)

        with pytest.raises(HTTPException) as exc:
            await submit_human_input(
                entry.token,
                HumanInputSubmitRequest(value="x"),
                _user(),  # different user
                _session_returning(),
            )
        assert exc.value.status_code == 403

        # Cleanup since rejection didn't consume.
        await svc.unregister(entry.token)

    async def test_public_flow_returns_403(self, svc):
        user = uuid4()
        entry = await _register(svc, user)

        with pytest.raises(HTTPException) as exc:
            await submit_human_input(
                entry.token,
                HumanInputSubmitRequest(value="x"),
                _user(user),
                _session_returning(_public_flow()),
            )
        assert exc.value.status_code == 403
        assert "public flow" in exc.value.detail.lower()

        await svc.unregister(entry.token)

    async def test_non_uuid_flow_id_treated_as_untrusted(self, svc):
        """build_public_tmp uses virtual flow_ids — those should also be rejected."""
        user = uuid4()
        entry = await _register(svc, user, flow_id="virtual-public-tmp-abc")

        with pytest.raises(HTTPException) as exc:
            await submit_human_input(
                entry.token,
                HumanInputSubmitRequest(value="x"),
                _user(user),
                _session_returning(),
            )
        assert exc.value.status_code == 403

        await svc.unregister(entry.token)

    async def test_double_submit_returns_404(self, svc):
        user = uuid4()
        entry = await _register(svc, user)

        # First submit succeeds
        await submit_human_input(
            entry.token, HumanInputSubmitRequest(value="first"),
            _user(user), _session_returning(),
        )
        # Second submit: token gone, 404
        with pytest.raises(HTTPException) as exc:
            await submit_human_input(
                entry.token, HumanInputSubmitRequest(value="second"),
                _user(user), _session_returning(),
            )
        assert exc.value.status_code == 404


# GET /human_input/{token} ----------------------------------------------------

class TestStatusEndpoint:
    async def test_owner_sees_pending_details(self, svc):
        user = uuid4()
        entry = await _register(svc, user)

        status = await get_human_input_status(entry.token, _user(user))

        assert status.pending is True
        assert status.token == entry.token
        assert status.prompt == entry.prompt
        assert status.response_kind == entry.response_kind
        assert status.vertex_id == entry.vertex_id
        assert status.expires_at == entry.expires_at

        await svc.unregister(entry.token)

    async def test_non_owner_sees_pending_false(self, svc):
        """Info-leak prevention: probing another user's pending tokens reveals nothing."""
        user = uuid4()
        entry = await _register(svc, user)

        status = await get_human_input_status(entry.token, _user())  # different user

        assert status.pending is False
        assert status.prompt is None
        assert status.expires_at is None

        await svc.unregister(entry.token)

    async def test_unknown_token_returns_pending_false(self, svc):
        status = await get_human_input_status("does-not-exist", _user())
        assert status.pending is False
