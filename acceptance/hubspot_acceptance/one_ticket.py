"""One ticket in an emulator of its own, and the adapter that reads it: to check a reply to it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from saf_adapter_hs.adapter import HubSpotAdapter
from saf_adapter_hs.client import HubSpotClient
from saf_adapter_hs.config import parse_settings

from .emulator_run import EMAIL_CHANNEL
from .reply_settings import HOLD_PROPERTY, NO_HOLD, SENDER, customer_replies


def store(emulator: Any, email: str, subject: str, body: str) -> str:
    """The ticket with its contact, as the acceptance run creates them."""
    contact = emulator.create("contacts", {"email": email})
    props = {"subject": subject, "content": body, HOLD_PROPERTY: NO_HOLD}
    return str(emulator.create("tickets", props, [("contacts", contact)]))


def open_thread(emulator: Any, ticket_id: str, body: str) -> str:
    """The customer's e-mail conversation of the ticket."""
    return str(emulator.conversations.open_thread(ticket_id, body, EMAIL_CHANNEL))


def we_replied(emulator: Any, thread_id: str, email: str, text: str) -> None:
    """A reply of ours that already reached the customer."""
    to = {"type": "HS_EMAIL_ADDRESS", "value": email}
    emulator.conversations.receive(
        thread_id,
        text,
        direction="OUTGOING",
        senders=[{"actorId": SENDER}],
        recipients=[{"deliveryIdentifiers": [to]}],
        status={"statusType": "SENT"},
    )


def adapter(emulator: Any, recipient: str, knowledge: Path) -> HubSpotAdapter:
    """An adapter with customer replies on, for this address only."""
    settings = parse_settings(
        {
            "emulator": {},
            "knowledge_file": str(knowledge),
            "customer_replies": customer_replies([recipient]),
        }
    )
    http = httpx.AsyncClient(transport=emulator.transport(), base_url="https://emulator.test")
    return HubSpotAdapter(settings, HubSpotClient(http))
