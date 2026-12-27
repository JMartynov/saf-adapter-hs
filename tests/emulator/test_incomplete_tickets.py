"""Issue #48: a ticket that was not read completely says so, and a person decides."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import Wired, wire
from saf_adapter_sdk import CanonicalTicketBundle, ReplyNotPossibleError, TransientNetworkError
from saf_adapter_sdk.conformance import ConformanceTarget, run_check
from saf_core.guardrails.rule_text import for_rules
from saf_core.guardrails.text_rules import TICKET_INCOMPLETE

from saf_adapter_hs.emulator.conversations import LIVE_CHAT

TICKET = "mini_02_plain"
REPLIES: dict[str, Any] = {
    "customer_replies": {"sender_actor_id": "A-3001", "hold_property": "support_hold"}
}
#: Both ways to read a thread: with customer replies, and from the configured property.
WAYS: list[dict[str, Any]] = [REPLIES, {"conversations_enabled": True}]
LONG = "This long message ends with a refund request"
BODIES = {"emails": "hs_email_text", "notes": "hs_note_body"}


@pytest.fixture(params=WAYS, ids=["replies on", "thread property"])
def chat(request: pytest.FixtureRequest) -> tuple[Wired, str, str]:
    wired = wire(**request.param)
    ticket = wired.ticket(TICKET)
    thread = wired.emulator.conversations.open_thread(ticket, "It does not start.", LIVE_CHAT)
    name = wired.adapter.settings.conversation_thread_property
    wired.emulator.update(int(ticket), {name: str(thread)}, "CRM_UI")
    return wired, ticket, str(thread)


def _bundle(wired: Wired, ticket: str) -> CanonicalTicketBundle:
    return asyncio.run(wired.adapter.get_ticket_bundle(ticket))


def _says(bundle: CanonicalTicketBundle, incomplete: bool) -> None:
    whole = bundle.untrimmed or bundle
    assert (bundle.is_source_incomplete, whole.is_source_incomplete) == (incomplete, incomplete)
    assert for_rules(bundle)[1] == (TICKET_INCOMPLETE if incomplete else None)


def _bodies(bundle: CanonicalTicketBundle) -> str:
    return "\n".join(e.body for e in (bundle.untrimmed or bundle).entries)


def _add(wired: Wired, ticket: str, kind: str, count: int) -> None:
    known = len(asyncio.run(wired.adapter.associated_ids(ticket, kind)))
    for number in range(known + 1, count + 1):
        text = {BODIES[kind]: f"text {number}.", "hs_timestamp": "2026-09-01T10:00:00Z"}
        text |= {"hs_email_direction": "INCOMING_EMAIL"} if kind == "emails" else {}
        wired.emulator.create(kind, text, [("tickets", int(ticket))])


# ------------------------------------------------------------------ e-mails and notes


@pytest.mark.parametrize("kind", BODIES)
def test_more_than_200_are_reported(kind: str) -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, kind, 200)
    _says(_bundle(wired, ticket), incomplete=False)
    _add(wired, ticket, kind, 201)
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=True)
    assert "text 201." in _bodies(bundle)  # the newest are read


def test_conformance_of_a_ticket_above_the_limit() -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, "emails", 201)
    target = ConformanceTarget(
        factory=lambda _: wired.adapter, config={}, ticket_id=ticket, incomplete_ticket_id=ticket
    )
    result = asyncio.run(run_check("CONF-05", target))
    assert result.status == "passed", result.detail


@pytest.mark.parametrize("kind", BODIES)
def test_an_object_that_hubspot_does_not_return_is_reported(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, kind, 3)
    read = wired.adapter.client.read

    async def one_less(method: str, path: str, **more: Any) -> Any:
        data = await read(method, path, **more)
        return {"results": data["results"][1:]} if path.endswith(f"{kind}/batch/read") else data

    monkeypatch.setattr(wired.adapter.client, "read", one_less)
    _says(_bundle(wired, ticket), incomplete=True)


@pytest.mark.parametrize("kind", BODIES)
def test_an_email_or_a_note_without_any_text_is_reported(kind: str) -> None:
    """HubSpot may keep a text back when a permission is missing."""
    wired = wire()
    ticket = wired.ticket(TICKET)
    file = {"hs_attachment_ids": "1"}
    wired.emulator.create(kind, {BODIES[kind]: None, **file}, [("tickets", int(ticket))])
    _says(_bundle(wired, ticket), incomplete=False)
    wired.emulator.create(kind, {BODIES[kind]: " "}, [("tickets", int(ticket))])
    _says(_bundle(wired, ticket), incomplete=True)


@pytest.mark.parametrize("blank", ["", " \n", "\u200b", "&nbsp;", "\ufeff \u00ad"])
def test_the_html_text_counts_when_the_plain_text_is_blank(blank: str) -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    text = {"hs_email_text": blank, "hs_email_html": "<p>please refund</p>"}
    wired.emulator.create("emails", text, [("tickets", int(ticket))])
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=False)
    assert "please refund" in _bodies(bundle)


@pytest.mark.parametrize("kind", BODIES)
def test_a_reply_is_refused_when_an_object_is_missing(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired = wire(**REPLIES)
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, kind, 3)
    assert len(asyncio.run(wired.adapter.crm_entries(ticket))) == 3
    read = wired.adapter.client.read

    async def one_less(method: str, path: str, **more: Any) -> Any:
        data = await read(method, path, **more)
        return {"results": data["results"][1:]} if path.endswith(f"{kind}/batch/read") else data

    monkeypatch.setattr(wired.adapter.client, "read", one_less)
    with pytest.raises(ReplyNotPossibleError, match="message_not_readable"):
        asyncio.run(wired.adapter.crm_entries(ticket))


def _changed_ticket(
    wired: Wired, monkeypatch: pytest.MonkeyPatch, change: Callable[[dict[str, Any]], None]
) -> None:
    load = wired.adapter._ticket

    async def changed(ticket_id: str, **more: Any) -> dict[str, Any]:
        ticket = await load(ticket_id, **more)
        change(ticket["associations"]["notes"])
        return ticket

    monkeypatch.setattr(wired.adapter, "_ticket", changed)


def test_further_pages_of_associations_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, "notes", 5)

    def first_page(notes: dict[str, Any]) -> None:
        notes.update(results=notes["results"][:2], paging={"next": {"after": "2"}})

    _changed_ticket(wired, monkeypatch, first_page)
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=False)
    assert "text 5." in _bodies(bundle)


def test_an_object_that_is_named_twice_is_not_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """HubSpot names an object once for each kind of association; the limit counts it once."""
    monkeypatch.setattr("saf_adapter_hs.adapter.MAX_TIMELINE_OBJECTS", 3)
    wired = wire()
    ticket = wired.ticket(TICKET)
    _add(wired, ticket, "notes", 3)
    _changed_ticket(wired, monkeypatch, lambda notes: notes.update(results=notes["results"] * 2))
    _says(_bundle(wired, ticket), incomplete=False)


# ------------------------------------------------------------------ messages of a thread


def test_a_message_that_hubspot_cut_is_read_in_full(chat: tuple[Wired, str, str]) -> None:
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, LONG, truncationStatus="TRUNCATED")
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=False)
    assert LONG in _bodies(bundle)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"text": None}),
        *(httpx.Response(c, json={}) for c in (400, 403, 404)),
    ],
    ids=["empty", "refused", "no permission", "not found"],
)
def test_a_cut_message_without_its_full_text_is_reported(
    chat: tuple[Wired, str, str], answer: httpx.Response, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, LONG, truncationStatus="TRUNCATED")
    inbox = type(wired.emulator.conversations)
    monkeypatch.setattr(inbox, "original_content", lambda *_args: answer)
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=True)
    assert LONG[:20].strip() in _bodies(bundle)  # what is there is still shown and checked


def test_a_passing_error_is_raised(
    chat: tuple[Wired, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next try can read everything, so the ticket is not given to a person for it."""
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, LONG, truncationStatus="TRUNCATED")
    inbox = type(wired.emulator.conversations)
    failed = httpx.Response(503, json={})
    monkeypatch.setattr(inbox, "original_content", lambda *_args: failed)
    with pytest.raises(TransientNetworkError):
        _bundle(wired, ticket)


def test_a_message_with_only_formatted_text_is_reported(chat: tuple[Wired, str, str]) -> None:
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, "", richText="<p>I want a refund</p>")
    _says(_bundle(wired, ticket), incomplete=True)


def test_a_message_without_any_text_is_reported(chat: tuple[Wired, str, str]) -> None:
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, "", attachments=[{"type": "FILE", "fileId": "1"}])
    _says(_bundle(wired, ticket), incomplete=False)
    wired.emulator.conversations.receive(thread, "")
    _says(_bundle(wired, ticket), incomplete=True)


@pytest.mark.parametrize("html", ["<div><br></div>", '<img src="cid:1">', "<p>&nbsp;\u200b</p>"])
def test_an_email_whose_html_gives_no_text_is_reported(html: str) -> None:
    wired = wire()
    ticket = wired.ticket(TICKET)
    wired.emulator.create("emails", {"hs_email_html": html}, [("tickets", int(ticket))])
    _says(_bundle(wired, ticket), incomplete=True)


def test_a_thread_that_no_longer_exists_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other threads are still read."""
    wired = wire(conversations_enabled=True)
    ticket = wired.ticket(TICKET)
    inbox = wired.emulator.conversations
    inbox.open_thread(ticket, "It does not start.", LIVE_CHAT)
    name = wired.adapter.settings.conversation_thread_property
    wired.emulator.update(int(ticket), {name: "999"}, "CRM_UI")
    listed = type(inbox).list_messages

    def or_404(self: Any, request: httpx.Request, thread_id: str) -> httpx.Response:
        return httpx.Response(404) if thread_id == "999" else listed(self, request, thread_id)

    monkeypatch.setattr(type(inbox), "list_messages", or_404)
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=True)
    assert "It does not start." in _bodies(bundle)


@pytest.mark.parametrize("text", ["", "\u200b", "&nbsp;"])
def test_a_reply_is_refused_after_a_message_without_text(text: str) -> None:
    wired = wire(**REPLIES)
    ticket = wired.ticket(TICKET)
    inbox = wired.emulator.conversations
    thread = str(inbox.open_thread(ticket, "It does not start.", LIVE_CHAT))
    replies = wired.adapter._replies
    assert len(asyncio.run(replies.messages(thread))) == 1
    inbox.receive(thread, text)
    with pytest.raises(ReplyNotPossibleError, match="message_not_readable"):
        asyncio.run(replies.messages(thread))


def test_a_comment_does_not_make_a_ticket_incomplete(chat: tuple[Wired, str, str]) -> None:
    """Comments of a thread are left out on purpose."""
    wired, ticket, thread = chat
    wired.emulator.conversations.receive(thread, "", type="COMMENT", richText="<p>Look</p>")
    _says(_bundle(wired, ticket), incomplete=False)


def test_all_threads_of_a_ticket_are_read(chat: tuple[Wired, str, str]) -> None:
    wired, ticket, _ = chat
    wired.emulator.conversations.open_thread(ticket, "please refund", LIVE_CHAT)
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=False)
    bodies = _bodies(bundle)
    assert bodies.count("please refund") == bodies.count("It does not start.") == 1


def test_all_pages_of_a_thread_are_read_up_to_the_limit(
    chat: tuple[Wired, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("saf_adapter_hs.replies.MESSAGE_PAGE", 2)
    monkeypatch.setattr("saf_adapter_hs.replies.MAX_PAGES", 3)
    wired, ticket, thread = chat
    for number in range(2, 7):
        wired.emulator.conversations.receive(thread, f"message {number}.")
    bundle = _bundle(wired, ticket)
    _says(bundle, incomplete=False)
    assert "message 6." in _bodies(bundle)
    wired.emulator.conversations.receive(thread, "message 7.")
    _says(_bundle(wired, ticket), incomplete=True)


@pytest.mark.parametrize("way", WAYS, ids=["replies on", "thread property"])
def test_more_threads_than_one_page_are_reported(
    way: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    wired = wire(**way)
    ticket = wired.ticket(TICKET)
    inbox = wired.emulator.conversations
    inbox.open_thread(ticket, "It does not start.", LIVE_CHAT)
    _says(_bundle(wired, ticket), incomplete=False)
    listed = type(inbox).list_threads

    def first_page(self: Any, request: httpx.Request) -> httpx.Response:
        paging = {"paging": {"next": {"after": "1"}}}
        return httpx.Response(200, json={**listed(self, request).json(), **paging})

    monkeypatch.setattr(type(inbox), "list_threads", first_page)
    _says(_bundle(wired, ticket), incomplete=True)
