"""Human-input resume endpoint.

The HumanInput component (lfx/components/input_output/human_input.py) parks a
running flow on an asyncio.Event keyed by a token issued by HumanInputService.
This router lets the canvas (or any authorized client) POST the user's value
back, releasing the awaiting vertex so the graph can continue.

Endpoints:
    POST /api/v1/human_input/{token}   submit a value (single-use)
    GET  /api/v1/human_input/{token}   diagnostic status (owner only)

Auth:
    CurrentActiveUser. The submitting user must match the run's owner — the
    service enforces this. Public flows (AccessTypeEnum.PUBLIC) are rejected
    in v1 to keep the trust boundary tight; we'll revisit when Phase 2 adds a
    public-flow human-input policy.
"""

from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from lfx.log.logger import logger
from pydantic import BaseModel, Field
from sqlmodel import select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.services.database.models.flow.model import AccessTypeEnum, Flow
from langflow.services.deps import get_human_input_service
from langflow.services.human_input.service import (
    HumanInputAlreadySubmittedError,
    HumanInputOwnerMismatchError,
    HumanInputTokenExpiredError,
    HumanInputTokenNotFoundError,
)

router = APIRouter(tags=["Human Input"], prefix="/human_input")


# --- request / response models ------------------------------------------------


class HumanInputSubmitRequest(BaseModel):
    value: str = Field(..., description="The user's response to the prompt.")
    # `files` reserved for Phase 2 (file uploads alongside the response).
    # Accepting it now means clients don't need to change their request shape later.
    files: list[str] | None = Field(default=None, description="Reserved; ignored in v1.")


class HumanInputSubmitResponse(BaseModel):
    token: str
    vertex_id: str
    submitted_at: datetime


class HumanInputStatusResponse(BaseModel):
    token: str
    pending: bool
    prompt: str | None = None
    response_kind: str | None = None
    vertex_id: str | None = None
    expires_at: datetime | None = None


# --- helpers ------------------------------------------------------------------


async def _reject_if_public_flow(session, flow_id_str: str) -> None:
    """v1 policy: human input is not allowed on public flows.

    Raises HTTPException(403) if the flow exists and is PUBLIC. A non-UUID
    flow_id (e.g. virtual public-tmp build id) is also treated as public.
    """
    if not flow_id_str:
        return
    try:
        flow_id = UUID(flow_id_str)
    except ValueError:
        # Virtual / non-UUID flow ids are used by build_public_tmp endpoints.
        # Treat them as untrusted.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Human input is not available for this run.",
        ) from None

    stmt = select(Flow).where(Flow.id == flow_id)
    flow = (await session.exec(stmt)).first()
    if flow is not None and flow.access_type == AccessTypeEnum.PUBLIC:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Human input is not available on public flows.",
        )


def _service_or_503():
    service = get_human_input_service()
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Human input service is not registered.",
        )
    return service


# --- endpoints ----------------------------------------------------------------


@router.post(
    "/{token}",
    response_model=HumanInputSubmitResponse,
    status_code=HTTPStatus.OK,
    summary="Submit a response to a paused HumanInput vertex",
)
async def submit_human_input(
    token: str,
    request: HumanInputSubmitRequest,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> HumanInputSubmitResponse:
    service = _service_or_503()

    # Peek first so we can evaluate the public-flow policy with no info-leak
    # beyond "token exists or not." Submission still validates owner+expiry+
    # consumption atomically below.
    entry = await service.get_pending(token)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Token not found, expired, or already used.",
        )

    await _reject_if_public_flow(session, entry.flow_id)

    try:
        result = await service.submit(
            token,
            request.value,
            submitting_user_id=current_user.id,
        )
    except HumanInputOwnerMismatchError as exc:
        # Don't leak the real owner; just say forbidden.
        await logger.awarning(
            "Human input submission rejected: owner mismatch for token=%s submitter=%s",
            token, current_user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to submit this human input.",
        ) from exc
    except (
        HumanInputTokenNotFoundError,
        HumanInputTokenExpiredError,
        HumanInputAlreadySubmittedError,
    ) as exc:
        # Collapse all "token unusable" cases to 404 — same reason as the
        # initial peek, kept consistent so a client can switch on status.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Token not found, expired, or already used.",
        ) from exc

    return HumanInputSubmitResponse(
        token=result.token,
        vertex_id=result.vertex_id,
        submitted_at=datetime.now().astimezone(),
    )


@router.get(
    "/{token}",
    response_model=HumanInputStatusResponse,
    summary="Diagnostic status of a pending human input token",
)
async def get_human_input_status(
    token: str,
    current_user: CurrentActiveUser,
) -> HumanInputStatusResponse:
    service = _service_or_503()
    entry = await service.get_pending(token)
    if entry is None:
        return HumanInputStatusResponse(token=token, pending=False)

    if entry.owner_user_id != current_user.id:
        # Don't reveal that someone else has a pending entry under this token —
        # collapse to "not found" to match the unauthenticated-probe response.
        return HumanInputStatusResponse(token=token, pending=False)

    return HumanInputStatusResponse(
        token=entry.token,
        pending=True,
        prompt=entry.prompt,
        response_kind=entry.response_kind,
        vertex_id=entry.vertex_id,
        expires_at=entry.expires_at,
    )
