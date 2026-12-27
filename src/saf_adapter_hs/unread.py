"""What to tell the engineer about a conversation that this connector does not read (issue #51).
The right to read tickets is enough to notice one."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from saf_adapter_sdk import AuthError, ValidationAdapterError

UNREAD_CONVERSATION = "This ticket has a conversation (inbox, form or chat) that was not read."
UNKNOWN_CONVERSATION = (
    "HubSpot refused to say whether this ticket has a conversation, so none was read."
)
MORE_IS_MISSING = " Other messages are missing too."


async def unread_conversation(
    ticket: Mapping[str, Any],
    thread_property: str,
    associated_ids: Callable[[str, str], Awaitable[list[str]]],
) -> str | None:
    """The hint for one ticket; ``None`` when it has no conversation."""
    if (ticket.get("properties") or {}).get(thread_property):
        return UNREAD_CONVERSATION
    try:
        found = await associated_ids(str(ticket["id"]), "conversations")
    except (AuthError, ValidationAdapterError):
        return UNKNOWN_CONVERSATION
    return UNREAD_CONVERSATION if found else None
