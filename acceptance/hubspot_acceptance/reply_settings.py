"""The connector's settings for customer replies on the emulator."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

SENDER = "A-3001"  # the emulator's agent user
HOLD_PROPERTY = "support_hold"
NO_HOLD = "false"


def customer_replies(recipients: Sequence[str]) -> dict[str, Any]:
    """``adapter.settings.customer_replies`` of ``saf.yaml``, for these test addresses only."""
    return {
        "sender_actor_id": SENDER,
        "hold_property": HOLD_PROPERTY,
        "test_recipients": list(recipients),
    }
