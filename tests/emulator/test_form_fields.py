"""Core issue #141: only the properties that the settings name count as the customer's text."""

from __future__ import annotations

import asyncio

import pytest
from conftest import wire
from pydantic import ValidationError
from test_customer_replies import HOLD, REPLIES

from saf_adapter_hs.config import HubSpotSettings
from saf_adapter_hs.emulator.conversations import LIVE_CHAT

LABELS = {"hs_ticket_category": "Category", "program_version": "Version", "order_no": "Order"}
FILLED = [("Category", "PRODUCT_ISSUE"), ("Version", "2026.1")]
VALUES = {
    "hs_ticket_category": "PRODUCT_ISSUE",
    "program_version": "2026.1",
    "remark": "for staff",
    HOLD: "false",
}


def test_the_ticket_and_the_reply_have_the_named_properties() -> None:
    w = wire(customer_replies=REPLIES, customer_fields=LABELS)
    ticket = w.ticket("mini_01_basic")
    w.emulator.update(int(ticket), VALUES, "FORM")
    w.emulator.conversations.open_thread(ticket, "It does not start.", LIVE_CHAT)
    bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))
    assert bundle.customer_fields() == FILLED
    assert "for staff" not in repr(bundle)
    context = asyncio.run(w.adapter.get_reply_context(ticket))
    assert context.customer_fields == FILLED


def test_nothing_is_shown_by_default() -> None:
    w = wire()
    ticket = w.ticket("mini_01_basic")
    w.emulator.update(int(ticket), VALUES, "FORM")
    bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))
    assert bundle.customer_fields() == [] and bundle.custom_fields == {}


@pytest.mark.parametrize(
    "name", ["scope", "thread", HOLD, "hubspot_owner_id", "hs_pipeline", "hs_pipeline_stage"]
)
def test_an_internal_property_is_no_customer_field(name: str) -> None:
    settings = {
        "acl_scope_property": "scope",
        "conversation_thread_property": "thread",
        "customer_replies": REPLIES,
    }
    HubSpotSettings.model_validate({**settings, "customer_fields": LABELS})
    with pytest.raises(ValidationError, match="customer_fields"):
        HubSpotSettings.model_validate({**settings, "customer_fields": {name: "Name"}})


@pytest.mark.parametrize("fields", [{"Bad name": "x"}, {"a,b": "x"}, {"version": "a: b"}])
def test_names_and_labels_are_plain(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        HubSpotSettings.model_validate({"customer_fields": fields})
