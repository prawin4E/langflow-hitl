"""HumanInputService — pause-and-wait registry for the HumanInput component.

In-memory only (Phase 1). One worker can hold a pending entry; resume calls
must hit the same worker. Phase 2 adds Redis-backed storage to support
multi-worker deployments.

Tokens are random nanoid strings. Submission validates the token still exists,
hasn't expired, hasn't been consumed, and belongs to the user attempting to
submit. Single-use — submit consumes the entry.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

import nanoid

from langflow.services.base import Service

if TYPE_CHECKING:
    pass


# Public exception types --------------------------------------------------------

class HumanInputError(Exception):
    """Base class for HumanInputService errors."""


class HumanInputTokenNotFoundError(HumanInputError):
    """Token does not exist (or was already consumed)."""


class HumanInputTokenExpiredError(HumanInputError):
    """Token exists but its expires_at has passed."""


class HumanInputOwnerMismatchError(HumanInputError):
    """The submitting user is not the owner of the run that issued the token."""


class HumanInputAlreadySubmittedError(HumanInputError):
    """The token has already received a value."""


# Pending-entry record ----------------------------------------------------------

@dataclass
class PendingHumanInput:
    """One pending human-input pause.

    `event` is the asyncio.Event the awaiting component blocks on. `value` and
    `submitted` are populated by `HumanInputService.submit`. The component
    inspects `submitted` to distinguish a real submission from a cleanup-side
    set (e.g. on shutdown).
    """

    token: str
    owner_user_id: UUID
    flow_id: str
    run_id: str
    vertex_id: str
    prompt: str
    response_kind: str
    created_at: datetime
    expires_at: datetime
    event: asyncio.Event = field(default_factory=asyncio.Event)
    submitted: bool = False
    value: Any | None = None
    submitting_user_id: UUID | None = None

    @property
    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) >= self.expires_at


# Service -----------------------------------------------------------------------

class HumanInputService(Service):
    """Process-local registry of pending human-input pauses (Phase 1).

    Thread/coroutine-safety: state mutations are guarded by a single
    asyncio.Lock. The dict is never exposed; callers must use the public
    methods.
    """

    name = "human_input_service"

    def __init__(self) -> None:
        self._pending: dict[str, PendingHumanInput] = {}
        self._lock = asyncio.Lock()
        self.set_ready()

    # ----- registration / submission ------------------------------------------

    async def register_pending(
        self,
        *,
        owner_user_id: UUID,
        flow_id: str,
        run_id: str,
        vertex_id: str,
        prompt: str,
        response_kind: str,
        timeout_seconds: float,
    ) -> PendingHumanInput:
        """Register a new pending pause and return the entry (with its event).

        The component awaits ``entry.event.wait()`` (typically wrapped in
        ``asyncio.wait_for(..., timeout=timeout_seconds)``).

        Token format: a random 21-char nanoid. Tokens are server-generated and
        never derived from caller input — preventing forgery.
        """
        token = nanoid.generate()
        now = datetime.now(timezone.utc)
        entry = PendingHumanInput(
            token=token,
            owner_user_id=owner_user_id,
            flow_id=flow_id,
            run_id=run_id,
            vertex_id=vertex_id,
            prompt=prompt,
            response_kind=response_kind,
            created_at=now,
            expires_at=now + timedelta(seconds=timeout_seconds),
        )
        async with self._lock:
            self._pending[token] = entry
        return entry

    async def submit(
        self,
        token: str,
        value: Any,
        *,
        submitting_user_id: UUID,
    ) -> PendingHumanInput:
        """Submit a value for a pending token.

        Pops the entry from the registry (single-use), sets its event so the
        awaiting component can read the value, and returns the entry for the
        caller's records. Raises one of the typed errors above for invalid
        states.
        """
        async with self._lock:
            entry = self._pending.get(token)
            if entry is None:
                raise HumanInputTokenNotFoundError(f"Token {token!r} not found")
            if entry.submitted:
                raise HumanInputAlreadySubmittedError(f"Token {token!r} already submitted")
            if entry.is_expired:
                # Pop the expired entry so cleanup doesn't have to.
                self._pending.pop(token, None)
                raise HumanInputTokenExpiredError(f"Token {token!r} expired")
            if entry.owner_user_id != submitting_user_id:
                raise HumanInputOwnerMismatchError(
                    f"Token {token!r} owned by {entry.owner_user_id}, not {submitting_user_id}"
                )

            entry.value = value
            entry.submitted = True
            entry.submitting_user_id = submitting_user_id
            # Single-use: pop now so a subsequent submit hits "not found".
            self._pending.pop(token, None)
            entry.event.set()
            return entry

    # ----- introspection / cleanup --------------------------------------------

    async def get_pending(self, token: str) -> PendingHumanInput | None:
        """Return the entry for ``token`` if still pending, else None.

        Used by the GET diagnostics endpoint and by tests.
        """
        async with self._lock:
            return self._pending.get(token)

    async def unregister(self, token: str) -> None:
        """Remove a token without triggering its event.

        Called by the component on cancel/timeout to keep the registry clean.
        Idempotent: missing tokens are silently ignored.
        """
        async with self._lock:
            self._pending.pop(token, None)

    async def cleanup_expired(self) -> int:
        """Remove any entries whose ``expires_at`` has passed.

        Returns the number of entries swept. Called by the periodic lifespan
        task. Does NOT set events — the awaiting components handle their own
        timeouts via ``asyncio.wait_for``; this is a safety net for entries
        whose component crashed before it could unregister.
        """
        now = datetime.now(timezone.utc)
        async with self._lock:
            expired_tokens = [t for t, e in self._pending.items() if e.expires_at <= now]
            for token in expired_tokens:
                self._pending.pop(token, None)
        return len(expired_tokens)

    # ----- lifecycle -----------------------------------------------------------

    async def teardown(self) -> None:
        """Service teardown: clear the registry.

        Awaiting components will see their wait_for timeout fire (or the
        cancellation propagated through the cancelled task).
        """
        async with self._lock:
            self._pending.clear()
