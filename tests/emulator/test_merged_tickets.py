"""Core issue #159: merged tickets, and how many people get a public reply."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from conftest import wire
from saf_adapter_sdk import CanonicalTicketBundle

from saf_adapter_hs import mapper
from saf_adapter_hs.emulator.conversations import EMAIL, FORM, LIVE_CHAT


def read(*channels: str, merged: str = "", **settings: Any) -> CanonicalTicketBundle:
    w = wire(**{"conversations_enabled": True, **settings})
    ticket = w.ticket("mini_01_basic")
    if merged:
        w.emulator.update(int(ticket), {"hs_merged_object_ids": merged}, "CRM_UI")
    for channel in channels:
        w.emulator.conversations.open_thread(ticket, "It does not start.", channel)
    return asyncio.run(w.adapter.get_ticket_bundle(ticket))


def test_merged_tickets() -> None:
    found = read(merged="12;34").related
    assert [(r.ticket_id, r.relation) for r in found] == [
        ("12", "merged_from"),
        ("34", "merged_from"),
    ]
    alone = read()
    assert alone.related == [] and alone.is_merge_known


def test_a_portal_without_the_property_cannot_tell() -> None:
    now = "2026-12-25T10:00:00Z"
    raw = {"id": "1", "properties": {"createdate": now, "hs_lastmodifieddate": now}}
    assert mapper.ticket_bundle(raw, ()).is_merge_known is False


@pytest.mark.parametrize(
    ("channels", "people"),
    [
        ((LIVE_CHAT,), 1),
        ((FORM,), 1),
        ((EMAIL,), None),
        ((LIVE_CHAT, FORM), None),
        ((), None),
    ],
)
def test_people_who_get_a_reply(channels: tuple[str, ...], people: int | None) -> None:
    assert read(*channels).reply_recipients == people


def test_without_conversations_nobody_can_tell() -> None:
    assert read(LIVE_CHAT, conversations_enabled=False).reply_recipients is None
