"""Issue #51: a ticket with a conversation that is not read says so, and a person decides."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_adapter_sdk import CanonicalTicketBundle, TransientNetworkError
from saf_core.guardrails.rule_text import for_rules
from saf_core.guardrails.text_rules import TICKET_INCOMPLETE

from saf_adapter_hs.emulator.conversations import LIVE_CHAT
from saf_adapter_hs.unread import (
    MORE_IS_MISSING,
    UNKNOWN_CONVERSATION,
    UNREAD_CONVERSATION,
)

TICKET = "mini_02_plain"
REFUND = "I want a refund for my order."
REPLIES = {"customer_replies": {"sender_actor_id": "A-3001", "hold_property": "support_hold"}}


def _read(wired: Wired, ticket: str) -> CanonicalTicketBundle:
    return asyncio.run(wired.adapter.get_ticket_bundle(ticket))


def _is_reported(bundle: CanonicalTicketBundle, note: str) -> None:
    assert bundle.unread_note == note
    assert for_rules(bundle)[1] == TICKET_INCOMPLETE


def test_the_association_is_enough() -> None:
    """Also a conversation that was added later: the property does not name it."""
    wired = wire()
    ticket = wired.ticket(TICKET)
    before = _read(wired, ticket)
    assert before.unread_note is None and for_rules(before)[1] is None
    wired.emulator.conversations.open_thread(ticket, REFUND, LIVE_CHAT)
    bundle = _read(wired, ticket)
    _is_reported(bundle, UNREAD_CONVERSATION)
    assert REFUND not in bundle.model_dump_json()


def _add_notes(wired: Wired, ticket: str, count: int, text: str) -> None:
    for number in range(count):
        note = {"hs_note_body": f"{number} {text}", "hs_timestamp": "2026-09-01T10:00:00Z"}
        wired.emulator.create("notes", note, [("tickets", int(ticket))])


def test_a_long_ticket_says_it_in_both_copies() -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add_notes(wired, ticket, 10, "word " * 400)
    wired.emulator.conversations.open_thread(ticket, REFUND, LIVE_CHAT)
    bundle = _read(wired, ticket)
    assert bundle.untrimmed is not None
    _is_reported(bundle, UNREAD_CONVERSATION)
    _is_reported(bundle.untrimmed, UNREAD_CONVERSATION)


def test_a_second_gap_is_named_too() -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add_notes(wired, ticket, 201, "note")
    wired.emulator.conversations.open_thread(ticket, REFUND, LIVE_CHAT)
    _is_reported(_read(wired, ticket), UNREAD_CONVERSATION + MORE_IS_MISSING)


def test_the_property_is_enough() -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    name = wired.adapter.settings.conversation_thread_property
    wired.emulator.update(int(ticket), {name: "7000001"}, "CRM_UI")
    _is_reported(_read(wired, ticket), UNREAD_CONVERSATION)


@pytest.mark.parametrize("way", [REPLIES, {"conversations_enabled": True}])
def test_a_conversation_that_is_read_is_not_reported(way: dict[str, Any]) -> None:
    wired = wire(**way)
    ticket = wired.ticket(TICKET)
    wired.emulator.conversations.open_thread(ticket, REFUND, LIVE_CHAT)
    bundle = _read(wired, ticket)
    assert bundle.unread_note is None and for_rules(bundle)[1] is None
    assert REFUND in bundle.model_dump_json()


def _answer(wired: Wired, status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    def associated(self: Any, ticket_id: str) -> httpx.Response:
        return httpx.Response(status, json={"status": "error", "message": "TEST"})

    monkeypatch.setattr(type(wired.emulator.conversations), "associated", associated)


@pytest.mark.parametrize("status", [400, 403])
def test_a_refusal_counts_as_not_read(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    wired = wire()
    _answer(wired, status, monkeypatch)
    _is_reported(_read(wired, wired.ticket(TICKET)), UNKNOWN_CONVERSATION)


def test_a_passing_error_is_not_a_result(monkeypatch: pytest.MonkeyPatch) -> None:
    wired = wire()
    _answer(wired, 503, monkeypatch)
    with pytest.raises(TransientNetworkError):
        _read(wired, wired.ticket(TICKET))
