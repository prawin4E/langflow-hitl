"""HumanInput component — pause the flow and wait for the user's response.

Flow:
    1. Register a pending entry with HumanInputService (gets a unique token).
    2. Emit a `human_input_required` SSE event so the canvas can render a prompt.
    3. Await the entry's asyncio.Event with the configured timeout.
    4. On submit:   emit `human_input_received`, return Message(text=value).
    5. On timeout:  emit `human_input_received` with timed_out=True, return the
                    default value if configured, else raise TimeoutError.
    6. On cancel:   unregister and re-raise (e.g. when the user closes the tab
                    and the build task is cancelled by RequestCancelledMiddleware).

Requires the langflow canvas runtime (HUMAN_INPUT_SERVICE registered + an
EventManager wired). Raises a clear RuntimeError when run in lfx-standalone
mode rather than blocking forever.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

from lfx.custom.custom_component.component import Component
from lfx.io import (
    DropdownInput,
    FloatInput,
    MultilineInput,
    Output,
    StrInput,
)
from lfx.schema.message import Message
from lfx.services.deps import get_human_input_service

DEFAULT_TIMEOUT_SECONDS = 300.0
RESPONSE_KINDS = ["text", "approve_deny"]


def _coerce_user_id(value) -> UUID | None:
    """Best-effort conversion of graph.user_id (str | UUID | None) to UUID."""
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def _coerce_prompt_text(value) -> str:
    """Extract a plain string from the prompt input (Message or scalar)."""
    if isinstance(value, Message):
        return value.text or ""
    if value is None:
        return ""
    return str(value)


class HumanInputComponent(Component):
    display_name = "Human Input"
    description = "Pause the flow and wait for the user's response from the canvas."
    icon = "user-check"
    name = "HumanInput"

    inputs = [
        MultilineInput(
            name="prompt",
            display_name="Prompt",
            required=True,
            info="The question or instruction shown to the user.",
        ),
        DropdownInput(
            name="response_kind",
            display_name="Response Kind",
            options=RESPONSE_KINDS,
            value="text",
            info='"text" for free-form input; "approve_deny" for yes/no buttons.',
        ),
        FloatInput(
            name="timeout_seconds",
            display_name="Timeout (seconds)",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
            info="How long to wait before timing out. Must be < worker timeout.",
        ),
        StrInput(
            name="default_on_timeout",
            display_name="Default on Timeout",
            value="",
            advanced=True,
            info=(
                "If set, this value is returned when the timeout fires. "
                "If empty, the vertex errors instead."
            ),
        ),
    ]

    outputs = [
        Output(name="response", display_name="Response", method="ask"),
    ]

    async def ask(self) -> Message:
        # 1. Runtime preconditions ------------------------------------------------
        service = get_human_input_service()
        if service is None:
            msg = (
                "HumanInput requires the langflow canvas runtime with "
                "HUMAN_INPUT_SERVICE registered. It is not available in "
                "lfx-standalone mode."
            )
            raise RuntimeError(msg)

        event_manager = self.get_event_manager()
        if event_manager is None:
            msg = (
                "HumanInput requires an EventManager to deliver the prompt "
                "to the user. The current run has none — wire one before "
                "invoking this component."
            )
            raise RuntimeError(msg)

        owner_user_id = _coerce_user_id(self.user_id)
        if owner_user_id is None:
            msg = (
                "HumanInput requires an authenticated user (graph.user_id "
                "is unset)."
            )
            raise RuntimeError(msg)

        # 2. Resolve identity from the graph -------------------------------------
        graph = self.graph
        flow_id = str(getattr(graph, "flow_id", None) or "")
        run_id = str(
            getattr(graph, "_run_id", None) or getattr(graph, "session_id", "") or ""
        )
        vertex_id = self._id

        # 3. Normalize input values ----------------------------------------------
        prompt_text = _coerce_prompt_text(self.prompt)
        response_kind = self.response_kind if self.response_kind in RESPONSE_KINDS else "text"
        timeout = float(self.timeout_seconds or DEFAULT_TIMEOUT_SECONDS)
        if timeout <= 0:
            timeout = DEFAULT_TIMEOUT_SECONDS

        # 4. Register, announce, await --------------------------------------------
        entry = await service.register_pending(
            owner_user_id=owner_user_id,
            flow_id=flow_id,
            run_id=run_id,
            vertex_id=vertex_id,
            prompt=prompt_text,
            response_kind=response_kind,
            timeout_seconds=timeout,
        )

        try:
            event_manager.on_human_input_required(
                data={
                    "token": entry.token,
                    "flow_id": entry.flow_id,
                    "run_id": entry.run_id,
                    "vertex_id": entry.vertex_id,
                    "prompt": entry.prompt,
                    "response_kind": entry.response_kind,
                    "expires_at": entry.expires_at.isoformat(),
                }
            )

            try:
                await asyncio.wait_for(entry.event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                # Best-effort sweep so the cleanup task has less to do.
                await service.unregister(entry.token)

                if self.default_on_timeout:
                    self.status = (
                        f"Timed out after {timeout:.0f}s — using default value."
                    )
                    event_manager.on_human_input_received(
                        data={
                            "token": entry.token,
                            "vertex_id": entry.vertex_id,
                            "value": self.default_on_timeout,
                            "timed_out": True,
                        }
                    )
                    return Message(text=self.default_on_timeout)

                msg = (
                    f"HumanInput timed out after {timeout:.0f}s and no "
                    "default_on_timeout was configured."
                )
                raise TimeoutError(msg)

            # 5. Submitted normally. Emit follow-up event + return.
            value = entry.value if entry.value is not None else ""
            value_str = str(value)
            event_manager.on_human_input_received(
                data={
                    "token": entry.token,
                    "vertex_id": entry.vertex_id,
                    "value": value_str,
                    "timed_out": False,
                }
            )
            self.status = value_str
            return Message(text=value_str)

        except asyncio.CancelledError:
            # Tab close / build cancellation. Clean up our entry and re-raise so
            # the engine sees the cancellation propagate normally.
            await service.unregister(entry.token)
            raise
